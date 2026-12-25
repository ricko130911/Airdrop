"""Harga BTC per detik dari API publik resmi. Tidak butuh akun atau API key."""
from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.parse
import urllib.request

TIMEOUT = 5
KEEP = 900  # simpan 15 menit harga per detik
SWITCH_AFTER = 4  # gagal sekian kali berturut-turut -> cari sumber lain


class FeedError(Exception):
    pass


class Http:
    """GET JSON lewat satu koneksi yang dipakai ulang, agar hemat kuota dan cepat."""

    def __init__(self, base: str):
        self.base = urllib.parse.urlsplit(base)
        self.connection = None

    def _connect(self):
        host, secure = self.base.netloc, self.base.scheme == "https"
        proxy = urllib.request.getproxies().get(self.base.scheme)
        if proxy and secure and not urllib.request.proxy_bypass(self.base.hostname):
            via = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
            connection = http.client.HTTPSConnection(via.hostname, via.port or 8080, timeout=TIMEOUT)
            connection.set_tunnel(self.base.hostname, self.base.port or 443)
            return connection
        kind = http.client.HTTPSConnection if secure else http.client.HTTPConnection
        return kind(host, timeout=TIMEOUT)

    def get(self, path: str, **params):
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        target = path + ("?" + query if query else "")
        for attempt in (1, 2):  # server boleh menutup koneksi lama; coba sekali lagi
            fresh = self.connection is None
            try:
                if fresh:
                    self.connection = self._connect()
                self.connection.request("GET", target, headers={"User-Agent": "updown-bot"})
                reply = self.connection.getresponse()
                body = reply.read()
            except (OSError, http.client.HTTPException) as error:
                self.close()
                if fresh or attempt == 2:
                    raise FeedError(f"{self.base.hostname}: {error or type(error).__name__}") from None
                continue
            if reply.status != 200:
                raise FeedError(f"{self.base.hostname}: HTTP {reply.status}")
            try:
                return json.loads(body)
            except ValueError:
                raise FeedError(f"{self.base.hostname}: jawaban bukan JSON") from None

    def close(self):
        if self.connection:
            self.connection.close()
        self.connection = None


class Binance:
    """Candle 1 detik BTC/USDT Binance: paling lengkap, riwayat langsung tersedia."""

    name = "Binance"
    hosts = ("https://data-api.binance.vision", "https://api.binance.com")

    def __init__(self, host: str):
        self.http = Http(host)

    def server_time(self) -> float:
        return self.http.get("/api/v3/time")["serverTime"] / 1000

    def seconds(self, start: int, end: int) -> dict[int, float]:
        """Harga penutupan untuk tiap detik dalam [start, end)."""
        closes = {}
        while start < end:
            rows = self.http.get("/api/v3/klines", symbol="BTCUSDT", interval="1s",
                                 startTime=start * 1000, endTime=end * 1000 - 1, limit=1000)
            if not rows:
                break
            closes.update((row[0] // 1000, float(row[4])) for row in rows)
            start = rows[-1][0] // 1000 + 1
            if len(rows) < 1000:
                break
        return closes

    def minutes(self, count: int) -> dict[int, tuple]:
        rows = self.http.get("/api/v3/klines", symbol="BTCUSDT", interval="1m", limit=count + 1)
        return {row[0] // 1000: tuple(float(x) for x in row[1:5]) for row in rows}


class Mexc(Binance):
    """Transaksi spot BTC/USDT MEXC. Dipakai bila Binance tidak bisa dijangkau."""

    name = "MEXC"
    hosts = ("https://api.mexc.com",)

    def seconds(self, start: int, end: int) -> dict[int, float]:
        """MEXC tidak punya candle 1 detik, jadi disusun dari daftar transaksi."""
        last = {}  # detik -> (waktu ms, harga) transaksi terakhir pada detik itu
        since = (start - 30) * 1000  # sedikit lebih awal: harga sebelum transaksi pertama
        until = end * 1000 - 1
        while since <= until:
            trades = self.http.get("/api/v3/aggTrades", symbol="BTCUSDT",
                                   startTime=since, endTime=until, limit=1000)
            if not trades:
                break
            for trade in trades:
                stamp = trade["T"]
                if stamp >= last.get(stamp // 1000, (0,))[0]:
                    last[stamp // 1000] = (stamp, float(trade["p"]))
            if len(trades) < 1000:
                break
            # MEXC boleh mengurutkan dari yang terbaru: lanjutkan ke bagian yang belum terambil.
            newest, oldest = max(t["T"] for t in trades), min(t["T"] for t in trades)
            if trades[0]["T"] >= trades[-1]["T"] and oldest > since:
                until = oldest - 1
            else:
                since = newest + 1
        closes, price = {}, None
        for second in range(start - 30, end):
            price = last[second][1] if second in last else price
            if second >= start and price is not None:
                closes[second] = price
        return closes


def choose(name: str = "auto"):
    """Pilih sumber pertama yang bisa dijangkau."""
    kinds = {"auto": (Binance, Mexc), "binance": (Binance,), "mexc": (Mexc,)}[name]
    for kind in kinds:
        for host in kind.hosts:
            source = kind(host)
            try:
                source.server_time()
                return source
            except (FeedError, KeyError, TypeError):
                source.http.close()
    names = " dan ".join(kind.name for kind in kinds)
    raise FeedError(f"{names} tidak bisa dijangkau. Cek koneksi internet.")


class Feed:
    """Menjaga harga per detik tetap terbaru di latar belakang."""

    def __init__(self, pick, clock=time.time):
        self.pick, self.clock = pick, clock  # pick() mengembalikan sumber harga yang hidup
        self.source = None
        self.error = ""
        self.offset = 0.0  # jam bursa - jam perangkat
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reset()

    def _reset(self) -> None:
        # Selisih harga antarbursa bisa puluhan dolar, jadi data dua sumber tidak boleh tercampur.
        with self._lock:
            self.closes: dict[int, float] = {}
            self.minutes: dict[int, tuple] = {}
        self._synced = self._minute = 0

    @property
    def name(self) -> str:
        source = self.source  # bisa diganti thread lain di antara dua pembacaan
        return source.name if source else "-"

    def now(self) -> float:
        """Jam bursa. Jam HP sering meleset beberapa detik, dan itu penting di sini."""
        return self.clock() + self.offset

    def refresh(self) -> None:
        if self.source is None:
            self.source = self.pick()
            self._reset()
        if self.clock() - self._synced > 600:
            before = self.clock()
            server = self.source.server_time()
            self.offset = server - (before + self.clock()) / 2
            self._synced = self.clock()
        now = int(self.now())
        minute = now // 60 * 60
        candles = self.source.minutes(60) if minute != self._minute else {}
        newest = max(self.closes, default=0)
        # Detik yang sedang berjalan bisa berubah, jadi beberapa detik terakhir diambil ulang.
        start = max(newest - 3, now - KEEP) if newest else now - KEEP + 60
        fresh = self.source.seconds(start, now + 1)
        with self._lock:
            self.closes.update(fresh)
            for second in [s for s in self.closes if s < now - KEEP]:
                del self.closes[second]
            if candles:
                self.minutes = candles
                self._minute = minute

    def data(self) -> tuple[dict, dict]:
        with self._lock:
            return dict(self.closes), dict(self.minutes)

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                self.refresh()
                failures, self.error = 0, ""
            except FeedError as error:
                failures, self.error = failures + 1, str(error)
            except (KeyError, IndexError, TypeError, ValueError):
                failures, self.error = failures + 1, f"{self.name}: format data tidak dikenal"
            if failures >= SWITCH_AFTER and self.source:
                self.source.http.close()
                self.source = None
            pause = min(2.0 ** failures, 30) if failures else 1 - (time.monotonic() - began)
            self._stop.wait(max(0.2, pause))
