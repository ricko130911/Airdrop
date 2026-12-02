"""Akses data harga publik Binance (tanpa API key).

Target ronde ("Harga yang Perlu Dikalahkan") = harga transaksi terakhir BTCUSDT
spot sebelum ronde dimulai, yaitu harga close candle 1 detik yang dimulai
1 detik sebelum awal ronde. Ini sudah dicocokkan dengan angka di aplikasi.
"""

from __future__ import annotations

import json
import threading
import time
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


class PriceFeed:
    """Harga real-time: WebSocket Binance (cepat) dengan cadangan REST (polling)."""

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
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- WebSocket ----
    def start(self) -> None:
        if not self.use_ws:
            return
        try:
            import websocket  # noqa: F401  (paket websocket-client)
        except ImportError:
            self.log("[info] paket 'websocket-client' tidak terpasang; memakai REST polling.")
            return
        self._thread = threading.Thread(target=self._run_ws, name="binance-ws", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run_ws(self) -> None:
        import websocket

        stream = f"{self.symbol.lower()}@aggTrade"
        failures = 0
        while not self._stop.is_set():
            for base in self.ws_bases:
                if self._stop.is_set():
                    return
                url = f"{base}/{stream}"
                app = websocket.WebSocketApp(url, on_message=self._on_message)
                try:
                    app.run_forever(ping_interval=20, ping_timeout=10)
                except Exception as exc:  # pragma: no cover - tergantung jaringan
                    self.log(f"[info] WebSocket {base} error: {exc}")
                failures += 1
                if failures == len(self.ws_bases) * 2:
                    self.log("[info] WebSocket belum tersambung; sementara memakai REST polling.")
                time.sleep(min(30.0, 1.0 * failures))

    def _on_message(self, _ws: object, message: str) -> None:
        try:
            data = json.loads(message)
            price = float(data["p"])
        except (ValueError, KeyError, TypeError):
            return
        with self._lock:
            self._price = price
            self._recv_time = time.time()
            self._source = "ws"

    # ---- akses harga ----
    def price(self, max_age: float = 1.5) -> tuple[float, str]:
        """Harga terbaru. Bila data WebSocket basi, ambil lewat REST."""
        with self._lock:
            price, age, source = self._price, time.time() - self._recv_time, self._source
        if price is not None and age <= max_age:
            return price, source
        fresh = self.rest.last_price(self.symbol)
        with self._lock:
            if time.time() - self._recv_time > max_age:
                self._price = fresh
                self._recv_time = time.time()
                self._source = "rest"
        return fresh, "rest"
