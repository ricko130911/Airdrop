"""Akses data harga publik Binance (tanpa API key).

"Harga yang Perlu Dikalahkan" dan "Referensi" di aplikasi = harga BID terbaik
(harga beli tertinggi di order book) BTCUSDT spot Binance. Dicocokkan dengan 3
angka di aplikasi (2 Des 2026):
  * 12:45:00 WIB  app 60,055.86 = BID (transaksi terakhir: jual di 60,055.86)
  * 13:45:00 WIB  app 59,938.99 = BID (transaksi terakhir: beli di ASK 59,939.00)
  * 13:48:10 WIB  app 59,863.01 = BID (transaksi saat itu: beli di ASK 59,863.02)

Saat live, BID dibaca langsung dari stream order book (bookTicker). Untuk data
masa lalu, BID diperkirakan dari transaksi terakhir: bila transaksi itu jual
agresif harganya = BID; bila beli agresif harganya = ASK, sehingga BID = ASK - 1 tick.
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
WS_BASES = ("wss://data-stream.binance.vision", "wss://stream.binance.com:9443")
KLINE_LIMIT = 1000
TICK = 0.01  # tick harga BTCUSDT


class BinanceError(RuntimeError):
    pass


class BinanceRest:
    def __init__(self, bases: tuple[str, ...] | list[str] = REST_BASES, timeout: float = 5.0,
                 session: requests.Session | None = None) -> None:
        self.bases = list(bases)
        self.timeout = timeout
        self.session = session or requests.Session()
        self._lock = threading.Lock()
        self._bid_cache: dict[tuple[str, int], float] = {}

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

    def book_ticker(self, symbol: str) -> tuple[float, float]:
        """(BID, ASK) terbaik saat ini."""
        data = self._get("/api/v3/ticker/bookTicker", {"symbol": symbol})
        return float(data["bidPrice"]), float(data["askPrice"])  # type: ignore[index]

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

    def agg_trades_raw(self, symbol: str, start_ms: int, end_ms: int) -> list[dict]:
        """Semua aggTrade dengan waktu di [start_ms, end_ms] (dict asli Binance: T, p, q, m, a)."""
        out: list[dict] = []
        params: dict = {"symbol": symbol, "startTime": start_ms, "endTime": end_ms, "limit": 1000}
        while True:
            data = self._get("/api/v3/aggTrades", params)
            if not data:
                break
            for row in data:  # type: ignore[union-attr]
                if int(row["T"]) > end_ms:
                    return out
                out.append(row)
            if len(data) < 1000:  # type: ignore[arg-type]
                break
            params = {"symbol": symbol, "fromId": int(data[-1]["a"]) + 1, "limit": 1000}  # type: ignore[index]
        return out

    def agg_trades(self, symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
        """Transaksi di [start_ms, end_ms]. Hasil: [(waktu_ms, harga)]."""
        return [(int(r["T"]), float(r["p"])) for r in self.agg_trades_raw(symbol, start_ms, end_ms)]

    def last_trade_before(self, symbol: str, boundary_s: int) -> dict | None:
        """Transaksi terakhir sebelum detik ``boundary_s`` (dict aggTrade), dicari mundur s.d. 2 menit."""
        b = boundary_s * 1000
        for window in (5_000, 120_000):
            rows = self.agg_trades_raw(symbol, b - window, b - 1)
            if rows:
                return rows[-1]
        return None

    def bid_at_boundary(self, symbol: str, boundary_s: int, tick: float = TICK) -> float | None:
        """Perkiraan BID tepat sebelum detik ``boundary_s`` dari transaksi terakhir."""
        key = (symbol, boundary_s)
        if key in self._bid_cache:
            return self._bid_cache[key]
        row = self.last_trade_before(symbol, boundary_s)
        if row is None:
            return None
        price = float(row["p"])
        bid = price if row["m"] else round(price - tick, 8)
        if boundary_s < time.time() - 30:
            self._bid_cache[key] = bid
        return bid

    def trades_around(self, symbol: str, boundary_s: int,
                      window_ms: int = 5000) -> tuple[dict | None, dict | None]:
        """Transaksi terakhir SEBELUM ``boundary_s`` dan transaksi pertama SESUDAHNYA (dict aggTrade)."""
        b = boundary_s * 1000
        after = self.agg_trades_raw(symbol, b, b + window_ms)
        return self.last_trade_before(symbol, boundary_s), (after[0] if after else None)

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

    def klines_1m(self, symbol: str, limit: int = KLINE_LIMIT) -> list[tuple[int, float]]:
        """Candle 1 menit terakhir yang sudah selesai. Hasil: [(detik_buka, harga_close), ...]."""
        data = self._get("/api/v3/klines", {"symbol": symbol, "interval": "1m", "limit": limit})
        return [(int(row[0]) // 1000, float(row[4])) for row in data[:-1]]  # type: ignore[index]

    def close_at(self, symbol: str, second: int) -> float | None:
        """Harga close candle 1 detik yang dibuka pada ``second`` (None bila belum ada)."""
        rows = self.klines_1s(symbol, second, second + 1)
        return rows[0][1] if rows else None

    def strike_for_round(self, symbol: str, round_start: int) -> float | None:
        """Harga yang perlu dikalahkan (BID saat ronde mulai), diperkirakan dari transaksi."""
        return self.bid_at_boundary(symbol, round_start)

    def final_for_round(self, symbol: str, round_end: int) -> float | None:
        """Harga akhir ronde (BID saat ronde berakhir), diperkirakan dari transaksi."""
        return self.bid_at_boundary(symbol, round_end)

    def boundary_prices(self, symbol: str, boundaries: list[int]) -> dict[int, float]:
        """BID di setiap detik batas ronde."""
        out: dict[int, float] = {}
        for b in boundaries:
            bid = self.bid_at_boundary(symbol, b)
            if bid is not None:
                out[b] = bid
        return out


class PriceFeed:
    """Harga BID real-time dari WebSocket Binance (order book + transaksi), cadangan REST.

    Feed menyimpan perubahan BID beberapa detik terakhir lengkap dengan perkiraan waktu
    server, supaya BID tepat di detik awal ronde bisa diambil.
    """

    def __init__(self, symbol: str, rest: BinanceRest, use_ws: bool = True,
                 ws_bases: tuple[str, ...] = WS_BASES,
                 log: Callable[[str], None] = print, quiet: bool = False) -> None:
        self.symbol = symbol.upper()
        self.rest = rest
        self.use_ws = use_ws
        self.ws_bases = ws_bases
        self.log = log
        # quiet=True untuk token yang jarang berubah (saham/emas): order book bisa diam puluhan detik.
        # Selama WebSocket tersambung, BID terakhir tetap berlaku (stream hanya mengirim perubahan),
        # dan cadangan REST dibatasi paling sering tiap 5 detik supaya tidak membebani Binance.
        self.quiet = quiet
        self.ws_max_age = 120.0 if quiet else 10.0
        self.rest_min_interval = 5.0 if quiet else 0.0
        self._last_rest = 0.0
        self.clock_offset = 0.0          # diisi engine: jam server - jam perangkat (detik)
        self._lock = threading.Lock()
        self._price: float | None = None
        self._ask: float | None = None
        self._recv_time = 0.0
        self._source = "-"
        self._connected = False
        self._connected_since_ms = 0     # waktu server
        self._last_quote_ms = 0          # waktu server perkiraan
        self._latency_ms = 0.0           # perkiraan jeda stream (dari waktu event transaksi)
        self._quotes: deque[tuple[float, float]] = deque(maxlen=50000)  # (waktu server ms, bid)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- WebSocket ----
    def start(self) -> None:
        """Mulai WebSocket. Aman dipanggil berkali-kali (feed dipakai bersama beberapa durasi)."""
        if not self.use_ws or (self._thread is not None and self._thread.is_alive()):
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

    @property
    def latency_ms(self) -> float:
        return self._latency_ms

    def _server_ms(self) -> float:
        return time.time() * 1000.0 + self.clock_offset * 1000.0

    def _run_ws(self) -> None:
        import websocket

        sym = self.symbol.lower()
        path = f"/stream?streams={sym}@bookTicker/{sym}@aggTrade"
        failures = 0
        warned = False
        while not self._stop.is_set():
            for base in self.ws_bases:
                if self._stop.is_set():
                    return
                app = websocket.WebSocketApp(
                    base + path, on_open=self._on_open,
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
            self._connected_since_ms = int(self._server_ms())
            self._quotes.clear()

    def _on_close(self, *_args: object) -> None:
        with self._lock:
            self._connected = False

    def _on_message(self, _ws: object, message: str) -> None:
        recv_ms = self._server_ms()
        try:
            data = json.loads(message)
            data = data.get("data", data)
        except (ValueError, AttributeError):
            return
        if not isinstance(data, dict):
            return
        if data.get("e") == "aggTrade":
            try:
                event_ms = float(data["E"])
            except (KeyError, TypeError, ValueError):
                return
            sample = max(0.0, recv_ms - event_ms)
            with self._lock:
                self._latency_ms = sample if self._latency_ms == 0.0 else 0.9 * self._latency_ms + 0.1 * sample
            return
        if "b" in data and "a" in data:
            try:
                bid, ask = float(data["b"]), float(data["a"])
            except (TypeError, ValueError):
                return
            with self._lock:
                est_ms = recv_ms - self._latency_ms
                self._price, self._ask = bid, ask
                self._recv_time = time.time()
                self._source = "ws"
                self._last_quote_ms = max(self._last_quote_ms, int(est_ms))
                if not self._quotes or self._quotes[-1][1] != bid:
                    self._quotes.append((est_ms, bid))

    def bid_before(self, boundary_ms: int) -> float | None:
        """BID terakhir sebelum ``boundary_ms`` (waktu server) menurut order book live.

        Hanya dikembalikan bila WebSocket tersambung tanpa putus sejak sebelum batas itu
        dan sudah menerima data sesudah batas, sehingga tidak ada perubahan yang terlewat.
        """
        with self._lock:
            if not self._connected or self._connected_since_ms > boundary_ms - 2000:
                return None
            if self._last_quote_ms < boundary_ms:
                # Order book sepi: tidak ada perubahan sejak batas. Setelah 3 detik tanpa perubahan,
                # BID terakhir sebelum batas dianggap BID saat batas (stream mengirim setiap perubahan).
                if not (self.quiet and self._server_ms() >= boundary_ms + 3000):
                    return None
            for est_ms, bid in reversed(self._quotes):
                if est_ms < boundary_ms:
                    return bid
            return None

    # ---- akses harga ----
    def price(self, max_age: float = 1.5) -> tuple[float, str]:
        """BID terbaru. Bila WebSocket putus atau datanya basi, ambil lewat REST."""
        with self._lock:
            price, age, source = self._price, time.time() - self._recv_time, self._source
            ws_alive = self._connected and source == "ws"
        if price is not None and (age <= max_age or (ws_alive and age <= self.ws_max_age)):
            return price, source
        if price is not None and time.time() - self._last_rest < self.rest_min_interval:
            return price, source
        self._last_rest = time.time()
        bid, ask = self.rest.book_ticker(self.symbol)
        with self._lock:
            if time.time() - self._recv_time > max_age:
                self._price, self._ask = bid, ask
                self._recv_time = time.time()
                self._source = "rest"
        return bid, "rest"
