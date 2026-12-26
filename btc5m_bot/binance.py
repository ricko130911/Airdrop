"""Akses data harga publik Binance (tanpa API key).

"Harga yang Perlu Dikalahkan" dan harga akhir di aplikasi = harga TENGAH antara BID (beli tertinggi) dan ASK
(jual termurah) di spot Binance, dipotong ke 2 desimal (``mid_price``):
  * BTC (langkah harga 1 sen): tengahnya setengah sen, setelah dipotong = BID. Cocok dengan 3 angka di aplikasi
    (2 Des 2026): 60,055.86, 59,938.99 dan 59,863.01.
  * BNB (langkah harga 10 sen sejak 17 Des 2026): BID 464.30, ASK 464.40 -> 464.35. Memakai BID di sini membuat
    BNB selalu terlihat 5 sen di bawah target, jadi bot condong ke TURUN.
Dicek ke hasil resmi 2.067 ronde BNB 5m (15-24 Des, blockchain): naik/turun/seri-nya cocok 99,8% saat langkahnya
masih 1 sen dan 96,4% sesudahnya, dengan harga dari transaksi terakhir (order book lebih teliti).

Market 1 jam berbeda: target = harga BUKA candle 1 jam Binance (transaksi pertama jam itu), harga akhir = harga
TUTUP-nya (transaksi terakhir), lihat ``rounds.is_candle``.

Saat live, BID dan ASK dibaca langsung dari stream order book (bookTicker). Untuk data masa lalu diperkirakan dari
transaksi terakhir: jual agresif terjadi di BID, beli agresif di ASK, dan sisi satunya selangkah harga di sebelahnya.
"""

from __future__ import annotations

import importlib.util
import json
import math
import threading
import time
from collections import deque
from typing import Callable

import requests

from .rounds import CANDLE_SECONDS, ROUND_SECONDS, is_candle

REST_BASES = ("https://data-api.binance.vision", "https://api.binance.com")
WS_BASES = ("wss://data-stream.binance.vision", "wss://stream.binance.com:9443")
KLINE_LIMIT = 1000
TICK = 0.01                              # langkah harga BTC, ETH dan token saham; dipakai bila tidak bisa dibaca
TICK_TTL = 3600.0                        # langkah harga dibaca ulang tiap jam (Binance bisa mengubahnya)


def mid_price(bid: float, ask: float) -> float:
    """Harga tengah order book, dipotong ke 2 desimal seperti harga resmi di aplikasi."""
    return math.floor((bid + ask) / 2 * 100 + 1e-6) / 100


class BinanceError(RuntimeError):
    pass


class BinanceRest:
    def __init__(self, bases: tuple[str, ...] | list[str] = REST_BASES, timeout: float = 5.0,
                 session: requests.Session | None = None) -> None:
        self.bases = list(bases)
        self.timeout = timeout
        self.session = session or requests.Session()
        self._lock = threading.Lock()
        self._price_cache: dict[tuple[str, int], float] = {}
        self._ticks: dict[str, tuple[float, float]] = {}      # simbol -> (langkah harga, waktu dibaca)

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

    def tick(self, symbol: str) -> float:
        """Langkah harga terkecil simbol ini (BNB 0.10, lainnya 0.01)."""
        known, read = self._ticks.get(symbol, (TICK, 0.0))
        if time.time() - read < TICK_TTL:
            return known
        try:
            data = self._get("/api/v3/exchangeInfo", {"symbol": symbol})
            known = next(float(f["tickSize"]) for f in data["symbols"][0]["filters"]     # type: ignore[index]
                         if f["filterType"] == "PRICE_FILTER") or known
        except (BinanceError, LookupError, StopIteration, TypeError, ValueError):
            read = time.time() - TICK_TTL + 60.0         # coba lagi semenit lagi
        else:
            read = time.time()
        self._ticks[symbol] = (known, read)
        return known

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

    @staticmethod
    def mid_of_trade(row: dict, tick: float) -> float:
        """Harga tengah saat transaksi ``row`` (dict aggTrade) terjadi: jual agresif di BID, beli agresif di ASK."""
        price = float(row["p"])
        return mid_price(price, price + tick) if row["m"] else mid_price(price - tick, price)

    def price_at_boundary(self, symbol: str, boundary_s: int) -> float | None:
        """Perkiraan harga tengah tepat sebelum detik ``boundary_s`` dari transaksi terakhir."""
        key = (symbol, boundary_s)
        if key in self._price_cache:
            return self._price_cache[key]
        row = self.last_trade_before(symbol, boundary_s)
        if row is None:
            return None
        price = self.mid_of_trade(row, self.tick(symbol))
        if boundary_s < time.time() - 30:
            self._price_cache[key] = price
        return price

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

    def mids_1s(self, symbol: str, start_s: int, end_s: int) -> list[tuple[int, float]]:
        """Harga tengah di akhir tiap detik [start_s, end_s): ``klines_1s`` tanpa lompatan BID-ASK. Harga transaksi
        BNB melompat 10 sen tiap kali pembeli dan penjual bergantian; volatilitasnya jadi terlihat ±1,6 kali lipat."""
        tick = self.tick(symbol)
        if tick <= TICK:
            return self.klines_1s(symbol, start_s, end_s)        # lompatannya terlalu kecil untuk berarti
        last = {int(r["T"]) // 1000: self.mid_of_trade(r, tick)
                for r in self.agg_trades_raw(symbol, start_s * 1000, end_s * 1000 - 1)}
        out, price = [], None
        for second in range(start_s, end_s if last else start_s):
            price = last.get(second, price)
            if price is not None:
                out.append((second, price))
        return out

    def klines_1m(self, symbol: str, limit: int = KLINE_LIMIT) -> list[tuple[int, float]]:
        """Candle 1 menit terakhir yang sudah selesai. Hasil: [(detik_buka, harga_close), ...]."""
        data = self._get("/api/v3/klines", {"symbol": symbol, "interval": "1m", "limit": limit})
        return [(int(row[0]) // 1000, float(row[4])) for row in data[:-1]]  # type: ignore[index]

    def close_at(self, symbol: str, second: int) -> float | None:
        """Harga close candle 1 detik yang dibuka pada ``second`` (None bila belum ada)."""
        rows = self.klines_1s(symbol, second, second + 1)
        return rows[0][1] if rows else None

    def candles_1h(self, symbol: str, start_s: int, count: int = 1) -> dict[int, tuple[float, float]]:
        """{detik buka: (harga buka, harga tutup)} candle 1 jam. Harga tutup jam yang masih berjalan = harga terakhir."""
        data = self._get("/api/v3/klines", {"symbol": symbol, "interval": "1h", "startTime": start_s * 1000,
                                            "limit": count})
        return {int(r[0]) // 1000: (float(r[1]), float(r[4])) for r in data or []}  # type: ignore[union-attr]

    def strike_for_round(self, symbol: str, round_start: int, length: int = ROUND_SECONDS) -> float | None:
        """Harga yang perlu dikalahkan: harga tengah saat ronde mulai (diperkirakan dari transaksi), atau harga
        buka candle untuk market 1 jam."""
        if is_candle(length):
            return self.candles_1h(symbol, round_start).get(round_start, (None, None))[0]
        return self.price_at_boundary(symbol, round_start)

    def final_for_round(self, symbol: str, round_end: int, length: int = ROUND_SECONDS) -> float | None:
        """Harga akhir ronde: harga tengah (diperkirakan dari transaksi), atau harga tutup candle untuk market 1 jam."""
        if is_candle(length):
            start = round_end - CANDLE_SECONDS
            return self.candles_1h(symbol, start).get(start, (None, None))[1]
        return self.price_at_boundary(symbol, round_end)

    def boundary_prices(self, symbol: str, boundaries: list[int]) -> dict[int, float]:
        """Harga tengah di setiap detik batas ronde."""
        out: dict[int, float] = {}
        for b in boundaries:
            price = self.price_at_boundary(symbol, b)
            if price is not None:
                out[b] = price
        return out


class PriceFeed:
    """Harga real-time dari WebSocket Binance (order book + transaksi), cadangan REST.

    Kripto: harga tengah (``mid_price``), sama seperti harga resmi di aplikasi. Token saham/emas (``quiet``): BID;
    yang dipakai hanya gerak relatifnya, dan tengahnya ikut bergeser bila jarak jual-belinya melebar sesaat.

    Feed menyimpan perubahan harga beberapa detik terakhir lengkap dengan perkiraan waktu
    server, supaya harga tepat di detik awal ronde bisa diambil.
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
        # Selama WebSocket tersambung, harga terakhir tetap berlaku (stream hanya mengirim perubahan),
        # dan cadangan REST dibatasi paling sering tiap 5 detik supaya tidak membebani Binance.
        self.quiet = quiet
        self.ws_max_age = 120.0 if quiet else 10.0
        self.rest_min_interval = 5.0 if quiet else 0.0
        self._last_rest = 0.0
        self.clock_offset = 0.0          # diisi engine: jam server - jam perangkat (detik)
        self._lock = threading.Lock()
        self._price: float | None = None
        self._recv_time = 0.0
        self._source = "-"
        self._connected = False
        self._connected_since_ms = 0     # waktu server
        self._last_quote_ms = 0          # waktu server perkiraan
        self._latency_ms = 0.0           # perkiraan jeda stream (dari waktu event transaksi)
        self._quotes: deque[tuple[float, float]] = deque(maxlen=50000)  # (waktu server ms, harga)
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

    def _level(self, bid: float, ask: float) -> float:
        return bid if self.quiet else mid_price(bid, ask)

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
                price = self._level(float(data["b"]), float(data["a"]))
            except (TypeError, ValueError):
                return
            with self._lock:
                est_ms = recv_ms - self._latency_ms
                self._price = price
                self._recv_time = time.time()
                self._source = "ws"
                self._last_quote_ms = max(self._last_quote_ms, int(est_ms))
                if not self._quotes or self._quotes[-1][1] != price:
                    self._quotes.append((est_ms, price))

    def price_before(self, boundary_ms: int) -> float | None:
        """Harga terakhir sebelum ``boundary_ms`` (waktu server) menurut order book live.

        Hanya dikembalikan bila WebSocket tersambung tanpa putus sejak sebelum batas itu
        dan sudah menerima data sesudah batas, sehingga tidak ada perubahan yang terlewat.
        """
        with self._lock:
            if not self._connected or self._connected_since_ms > boundary_ms - 2000:
                return None
            if self._last_quote_ms < boundary_ms:
                # Order book sepi: tidak ada perubahan sejak batas. Setelah 3 detik tanpa perubahan,
                # harga terakhir sebelum batas dianggap harga saat batas (stream mengirim setiap perubahan).
                if not (self.quiet and self._server_ms() >= boundary_ms + 3000):
                    return None
            for est_ms, price in reversed(self._quotes):
                if est_ms < boundary_ms:
                    return price
            return None

    # ---- akses harga ----
    def price(self, max_age: float = 1.5) -> tuple[float, str]:
        """Harga terbaru. Bila WebSocket putus atau datanya basi, ambil lewat REST."""
        with self._lock:
            price, age, source = self._price, time.time() - self._recv_time, self._source
            ws_alive = self._connected and source == "ws"
        if price is not None and (age <= max_age or (ws_alive and age <= self.ws_max_age)):
            return price, source
        if price is not None and time.time() - self._last_rest < self.rest_min_interval:
            return price, source
        self._last_rest = time.time()
        price = self._level(*self.rest.book_ticker(self.symbol))
        with self._lock:
            if time.time() - self._recv_time > max_age:
                self._price = price
                self._recv_time = time.time()
                self._source = "rest"
        return price, "rest"
