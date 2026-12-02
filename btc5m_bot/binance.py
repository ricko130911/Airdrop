"""Akses data harga publik Binance (tanpa API key).

Target ronde ("Harga yang Perlu Dikalahkan") = harga transaksi terakhir BTCUSDT
spot sebelum ronde dimulai, yaitu harga close candle 1 detik yang dimulai
1 detik sebelum awal ronde. Ini sudah dicocokkan dengan angka di aplikasi.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from collections import deque
from typing import Callable

import requests

REST_BASES = ("https://data-api.binance.vision", "https://api.binance.com")
WS_BASES = ("wss://data-stream.binance.vision/ws", "wss://stream.binance.com:9443/ws")
KLINE_LIMIT = 1000


class BinanceError(RuntimeError):
    pass


class BinanceRest:
    def __init__(self, bases: tuple[str, ...] | list[str] = REST_BASES, timeout: float = 5.0,
                 session: requests.Session | None = None) -> None:
        self.bases = list(bases)
        self.timeout = timeout
        self.session = session or requests.Session()
        self._lock = threading.Lock()

    def _get(self, path: str, params: dict) -> object:
        errors = []
        for base in list(self.bases):
            try:
                resp = self.session.get(base + path, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                errors.append(f"{base}: {exc.__class__.__name__}: {exc}")
                continue
            if resp.status_code == 200:
                with self._lock:
                    if self.bases[0] != base and base in self.bases:
                        self.bases.remove(base)
                        self.bases.insert(0, base)
                return resp.json()
            errors.append(f"{base}: HTTP {resp.status_code} {resp.text[:150]}")
        raise BinanceError("; ".join(errors))

    def last_price(self, symbol: str) -> float:
        data = self._get("/api/v3/ticker/price", {"symbol": symbol})
        return float(data["price"])  # type: ignore[index]

    def server_time_offset(self, samples: int = 5) -> tuple[float, float]:
        """Selisih jam server Binance - jam komputer (detik), dan waktu tempuh request terbaik.

        Diambil dari request dengan waktu tempuh terpendek supaya paling akurat.
        """
        best: tuple[float, float] | None = None
        for _ in range(samples):
            t_send = time.time()
            data = self._get("/api/v3/time", {})
            t_recv = time.time()
            rtt = t_recv - t_send
            offset = int(data["serverTime"]) / 1000.0 - (t_send + t_recv) / 2.0  # type: ignore[index]
            if best is None or rtt < best[1]:
                best = (offset, rtt)
        assert best is not None
        return best

    def agg_trades(self, symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
        """Semua transaksi (aggTrade) dengan waktu di [start_ms, end_ms]. Hasil: [(waktu_ms, harga)]."""
        out: list[tuple[int, float]] = []
        params: dict = {"symbol": symbol, "startTime": start_ms, "endTime": end_ms, "limit": 1000}
        while True:
            data = self._get("/api/v3/aggTrades", params)
            if not data:
                break
            for row in data:  # type: ignore[union-attr]
                if int(row["T"]) > end_ms:
                    return out
                out.append((int(row["T"]), float(row["p"])))
            if len(data) < 1000:  # type: ignore[arg-type]
                break
            params = {"symbol": symbol, "fromId": int(data[-1]["a"]) + 1, "limit": 1000}  # type: ignore[index]
        return out

    def trades_around(self, symbol: str, boundary_s: int,
                      window_ms: int = 5000) -> tuple[tuple[int, float] | None, tuple[int, float] | None]:
        """Transaksi terakhir SEBELUM ``boundary_s`` dan transaksi pertama SESUDAHNYA (ms, harga)."""
        b = boundary_s * 1000
        before = self.agg_trades(symbol, b - window_ms, b - 1)
        after = self.agg_trades(symbol, b, b + window_ms)
        return (before[-1] if before else None), (after[0] if after else None)

    def klines_1s(self, symbol: str, start_s: int, end_s: int) -> list[tuple[int, float]]:
        """Candle 1 detik untuk detik [start_s, end_s). Hasil: [(detik_buka, harga_close), ...]."""
        out: list[tuple[int, float]] = []
        cursor = start_s
        while cursor < end_s:
            data = self._get("/api/v3/klines", {
                "symbol": symbol,
                "interval": "1s",
                "startTime": cursor * 1000,
                "endTime": end_s * 1000 - 1,
                "limit": KLINE_LIMIT,
            })
            if not data:
                break
            for row in data:  # type: ignore[union-attr]
                second = int(row[0]) // 1000
                if start_s <= second < end_s:
                    out.append((second, float(row[4])))
            last_second = int(data[-1][0]) // 1000  # type: ignore[index]
            if last_second < cursor:
                break
            cursor = last_second + 1
        return out

    def close_at(self, symbol: str, second: int) -> float | None:
        """Harga close candle 1 detik yang dibuka pada ``second`` (None bila belum ada)."""
        rows = self.klines_1s(symbol, second, second + 1)
        return rows[0][1] if rows else None

    def strike_for_round(self, symbol: str, round_start: int) -> float | None:
        """Harga yang perlu dikalahkan untuk ronde yang dimulai pada ``round_start``."""
        return self.close_at(symbol, round_start - 1)

    def final_for_round(self, symbol: str, round_end: int) -> float | None:
        """Harga penutupan ronde yang berakhir pada ``round_end``."""
        return self.close_at(symbol, round_end - 1)

    def boundary_prices(self, symbol: str, boundaries: list[int]) -> dict[int, float]:
        """Harga transaksi terakhir sebelum setiap detik batas (hemat request untuk banyak ronde)."""
        if not boundaries:
            return {}
        lo, hi = min(boundaries) - 1, max(boundaries)
        closes = dict(self.klines_1s(symbol, lo, hi))
        return {b: closes[b - 1] for b in boundaries if (b - 1) in closes}


class PriceFeed:
    """Harga real-time: WebSocket Binance (cepat) dengan cadangan REST (polling).

    Feed juga menyimpan transaksi beberapa detik terakhir (waktu server, ms) supaya
    harga target bisa diambil tepat di batas detik awal ronde.
    """

    def __init__(self, symbol: str, rest: BinanceRest, use_ws: bool = True,
                 ws_bases: tuple[str, ...] = WS_BASES,
                 log: Callable[[str], None] = print) -> None:
        self.symbol = symbol.upper()
        self.rest = rest
        self.use_ws = use_ws
        self.ws_bases = ws_bases
        self.log = log
        self._lock = threading.Lock()
        self._price: float | None = None
        self._recv_time = 0.0
        self._source = "-"
        self._connected = False
        self._connected_since_ms = 0
        self._last_trade_ms = 0
        self._trades: deque[tuple[int, float]] = deque(maxlen=20000)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- WebSocket ----
    def start(self) -> None:
        if not self.use_ws:
            return
        if importlib.util.find_spec("websocket") is None:  # paket websocket-client
            self.log("[info] paket 'websocket-client' tidak terpasang; memakai REST polling.")
            return
        self._thread = threading.Thread(target=self._run_ws, name="binance-ws", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def connected(self) -> bool:
        return self._connected

    def _run_ws(self) -> None:
        import websocket

        stream = f"{self.symbol.lower()}@aggTrade"
        failures = 0
        warned = False
        while not self._stop.is_set():
            for base in self.ws_bases:
                if self._stop.is_set():
                    return
                app = websocket.WebSocketApp(
                    f"{base}/{stream}", on_open=self._on_open,
                    on_message=self._on_message, on_close=self._on_close,
                )
                try:
                    app.run_forever(ping_interval=20, ping_timeout=10)
                except Exception as exc:  # pragma: no cover - tergantung jaringan
                    self.log(f"[info] WebSocket {base} error: {exc}")
                was_connected = self._connected_since_ms > 0
                self._on_close()
                failures = 0 if was_connected else failures + 1
                self._connected_since_ms = 0
                if failures >= len(self.ws_bases) * 2 and not warned:
                    warned = True
                    self.log("[info] WebSocket belum tersambung; sementara memakai REST polling.")
                time.sleep(min(30.0, 1.0 + failures))

    def _on_open(self, _ws: object = None) -> None:
        with self._lock:
            self._connected = True
            self._connected_since_ms = int(time.time() * 1000)
            self._trades.clear()

    def _on_close(self, *_args: object) -> None:
        with self._lock:
            self._connected = False

    def _on_message(self, _ws: object, message: str) -> None:
        try:
            data = json.loads(message)
            price = float(data["p"])
            trade_ms = int(data["T"])
        except (ValueError, KeyError, TypeError):
            return
        with self._lock:
            self._price = price
            self._recv_time = time.time()
            self._source = "ws"
            self._last_trade_ms = max(self._last_trade_ms, trade_ms)
            self._trades.append((trade_ms, price))

    def last_trade_before(self, boundary_ms: int, clock_offset: float = 0.0) -> float | None:
        """Harga transaksi terakhir sebelum ``boundary_ms`` (waktu server) menurut WebSocket.

        Hanya dikembalikan bila WebSocket tersambung tanpa putus sejak sebelum batas itu
        dan sudah menerima transaksi sesudah batas, sehingga tidak ada transaksi yang terlewat.
        """
        with self._lock:
            since_server_ms = self._connected_since_ms + clock_offset * 1000
            if not self._connected or since_server_ms > boundary_ms - 2000:
                return None
            if self._last_trade_ms < boundary_ms:
                return None
            best = None
            for trade_ms, price in reversed(self._trades):
                if trade_ms < boundary_ms:
                    best = price
                    break
            return best

    # ---- akses harga ----
    def price(self, max_age: float = 1.5) -> tuple[float, str]:
        """Harga terbaru. Bila WebSocket putus atau datanya basi, ambil lewat REST."""
        with self._lock:
            price, age, source = self._price, time.time() - self._recv_time, self._source
            ws_alive = self._connected and source == "ws"
        # Saat WebSocket tersambung, detik tanpa transaksi berarti harga memang tidak berubah.
        if price is not None and (age <= max_age or (ws_alive and age <= 10.0)):
            return price, source
        fresh = self.rest.last_price(self.symbol)
        with self._lock:
            if time.time() - self._recv_time > max_age:
                self._price = fresh
                self._recv_time = time.time()
                self._source = "rest"
        return fresh, "rest"
