"""Harga acuan tiap aset, detik demi detik.

Kalshi membuka TWAP 60 detik per detik, tapi TWAP tertinggal dari harga
sekarang. Karena TWAP(t) - TWAP(t-1) = (x(t) - x(t-60)) / 60, harga acuan asli
x(t) bisa dihitung mundur (`unroll`). Binance dipakai untuk detik-detik setelah
data Kalshi terakhir, dikoreksi basis terhadap x(t).

Dengan API key, x(t) yang persis datang langsung lewat WebSocket (`on_index`).
"""
import math
import statistics
import threading
import time
from collections import deque

import requests

from .model import Vol

BIN = "https://data-api.binance.vision/api/v3"
# Harga resmi cenderung menyusul Binance: (bagian gerak Binance sesudah harga
# resmi terakhir, bagian beda yang memang sudah ada). Diukur per koin dari total
# 2.987 jam data per detik; hasilnya sama di paruh pertama dan kedua.
LEAD = {"BTC": (1.0, .44), "ETH": (1.0, .60), "SOL": (.77, .52),
        "XRP": (.87, .40), "DOGE": (.71, .30), "BNB": (.46, .35),
        "HYPE": (.86, .33), "ZEC": (.97, .58), "NEAR": (.66, .25)}


def index_name(coin):
    """Nama harga resmi (CF Benchmarks) satu koin di WebSocket Kalshi."""
    return "BRTI" if coin == "BTC" else coin + "USD_RTI"


def unroll(avgs):
    """TWAP 60 detik per detik -> harga acuan per detik.

    Rumus selisih menentukan x kecuali 60 nilai awal. Nilai awal dipilih yang
    membuat x paling mulus, lalu digeser agar rata-ratanya cocok lagi.
    Butuh minimal ~5 menit data; 59 nilai pertama tidak dipakai.
    """
    n = len(avgs)
    x = [0.0] * n
    for t in range(60, n):
        x[t] = x[t - 60] + 60 * (avgs[t] - avgs[t - 1])
    s, m = [0.0] * 60, [0] * 60
    for t in range(61, n):
        s[t % 60] -= x[t] - x[t - 1]
        m[t % 60] += 1
    d = [a / b for a, b in zip(s, m)]
    mean = sum(d) / 60
    c = [0.0] * 60
    for k in range(1, 60):
        c[k] = c[k - 1] + d[k] - mean
    y = [x[t] + c[t % 60] for t in range(n)]
    off = statistics.mean(avgs[t] - sum(y[t - 59:t + 1]) / 60
                          for t in range(120, n, 7))
    return [v + off for v in y]


def flow(minutes, part):
    """Arus beli/jual 2 menit terakhir: +1 = semua pembeli agresif, -1 = penjual.

    minutes: [(volume, volume beli)] tiga menit, terlama dulu. part: bagian
    menit terakhir yang sudah berjalan (0..1).
    """
    share = (1 - part, 1.0, 1.0)
    vol = sum(w * v for w, (v, _) in zip(share, minutes))
    buy = sum(w * b for w, (_, b) in zip(share, minutes))
    return 2 * buy / vol - 1 if vol > 0 else 0.0


class Asset:
    """Keadaan harga satu aset. Aman dipakai antar-thread."""

    def __init__(self, avg60=True, coin=""):
        self.avg60 = avg60
        self.lead = LEAD.get(coin, (.8, .4))
        self.lock = threading.Lock()
        self.ref = {}        # detik -> harga acuan (dari Kalshi)
        self.twap = {}       # detik -> TWAP persis dari Kalshi
        self.ticks = {}      # detik -> harga Binance
        self.tick_at = 0.0   # kapan harga Binance terakhir masuk
        self.flow = (0.0, 0.0)  # (kapan, arus beli/jual 2 menit)
        self.closes = {}     # menit -> penutupan
        self.last_ref = 0
        self.basis = None
        self.vol = Vol()
        self.fast = False    # punya harga cepat dari Binance
        # Harga resmi langsung dari WebSocket:
        self.quotes = deque(maxlen=60)  # (kapan, harga Binance) terakhir
        self.index = None    # (detik sumber, harga resmi, Binance saat itu)
        self.exact = {}      # detik -> harga resmi persis
        self.means = {}      # detik -> TWAP persis
        self.gaps = deque(maxlen=120)  # resmi - Binance, 2 menit terakhir
        self.shift = 0       # selisih penomoran detik terhadap REST
        self.off = None      # beda relatif terakhir terhadap TWAP REST
        self.sure = False    # sudah terbukti sama dengan TWAP REST

    # --- masukan ---
    def seed(self, minute_closes):
        with self.lock:
            for minute, p in minute_closes:
                self.vol.add_close(p)
                self.closes[minute] = p
            self.fast = True

    def on_tick(self, price, now):
        sec, minute = int(now), int(now // 60)
        with self.lock:
            prev = max(self.ticks) if self.ticks else None
            if prev is not None and prev // 60 < minute:
                done = prev // 60
                if done not in self.closes:
                    if done - 1 not in self.closes:
                        self.vol.last = None  # lubang data: jangan dihitung
                    self.vol.add_close(self.ticks[prev])
                    self.closes[done] = self.ticks[prev]
                for d, keep in ((self.ticks, sec - 900),
                                (self.closes, minute - 30)):
                    for k in [k for k in d if k < keep]:
                        del d[k]
            self.ticks[sec] = price
            self.tick_at = now
            self.quotes.append((now, price))

    def _quote(self, ts):
        """Harga Binance pada saat `ts`, atau None."""
        return next((p for at, p in reversed(self.quotes) if at <= ts), None)

    def on_index(self, ts, price, each=False, mean=None):
        """Harga resmi dari WebSocket pada detik sumber `ts`.

        each: dari kanal yang datang sekali per detik; hanya kanal itu yang
        menentukan hasil pasar. mean: rata-rata 60 detik SEBELUM harga ini,
        kalau sudah terkumpul penuh.
        """
        with self.lock:
            if self.index and ts - self.index[0] > 30:
                self.gaps.clear()  # sempat putus: beda lama tak berlaku lagi
            then = self._quote(ts + self.shift)
            if not self.index or ts > self.index[0]:
                self.index = (ts, price, then)
            if not each:
                return
            sec = int(ts + 0.5) + self.shift
            self.exact[sec] = price
            if mean is not None:
                self.means[sec - 1] = mean
            for d, keep in ((self.exact, 3600), (self.means, 120)):
                if len(d) > keep + 60:
                    for k in sorted(d)[:60]:
                        del d[k]
            if not self.sure:
                return
            self.ref[sec] = price
            if mean is not None:
                self.twap[sec - 1] = mean
            self._newest(sec)
            if then:
                self.gaps.append(price - then)
                if len(self.gaps) >= 5:
                    self.basis = statistics.median(self.gaps)

    def _newest(self, sec):
        """Catat detik terbaru; TWAP-nya digeser satu langkah dari sebelumnya."""
        if sec >= self.last_ref:
            self.last_ref, old = sec, self.ref.get(sec - 60)
            if old and sec - 1 in self.twap:
                step = (self.ref[sec] - old) / 60
                self.twap[sec] = self.twap[sec - 1] + step

    def _match(self, twap):
        """Cocokkan TWAP WebSocket dengan TWAP REST, angka demi angka."""
        found = {}
        for k in (0, -1, 1, -2, 2):
            d = [abs(v / twap[s + k] - 1) for s, v in self.means.items()
                 if s + k in twap]
            if len(d) >= 5:
                found[k] = statistics.median(d)
        if 0 not in found:
            return
        k = min(found, key=found.get)
        # Di detik yang benar bedanya 35 kali lebih kecil daripada di detik
        # tetangganya. Kalau tidak setegas itu, nomornya jangan diubah.
        if found[0] < 1e-7 or found[k] > 0.2 * found[0]:
            k = 0
        self.off = found[k]
        self.sure = self.off < 2e-5
        if self.sure and k:  # Kalshi menomori detiknya berbeda: ikuti REST
            self.shift += k
            self.exact = {s + k: v for s, v in self.exact.items()}
            self.means = {s + k: v for s, v in self.means.items()}

    def on_live(self, points):
        """points: [(detik, nilai)] dari Kalshi, 1 per detik."""
        if len(points) < 300:
            return
        # Ambil potongan terakhir yang tidak bolong.
        cut = len(points) - 1
        while cut > 0 and points[cut][0] - points[cut - 1][0] == 1:
            cut -= 1
        points = points[cut:]
        if len(points) < 300:
            return
        secs = [int(t) for t, _ in points]
        vals = [v for _, v in points]
        ref = unroll(vals) if self.avg60 else vals
        skip = 60 if self.avg60 else 0
        with self.lock:
            self.ref = dict(zip(secs[skip:], ref[skip:]))
            self.last_ref = secs[-1]
            if self.avg60:
                self.twap = dict(zip(secs[-120:], vals[-120:]))
                self._match(self.twap)
            if self.sure:
                self.ref.update(self.exact)
                self.twap.update(self.means)
                self._newest(max(self.exact))
            if self.fast:
                ds = [self.ref[t] - self.ticks[t] for t in secs[-120:]
                      if t in self.ticks and t in self.ref]
                # Selama WebSocket hidup, on_index menghitungnya lebih tepat.
                live = self.sure and self.index[0] > secs[-1] - 5
                if len(ds) >= 5 and not (live and len(self.gaps) >= 5):
                    self.basis = statistics.median(ds)
            else:
                v = Vol()
                for t in secs[skip:]:
                    if t % 60 == 59:
                        v.add_close(self.ref[t])
                self.vol = v

    # --- keluaran ---
    def direct(self, now):
        """Harga resminya sedang datang langsung dan sudah terbukti benar."""
        return self.sure and now - self.index[0] < 3

    def solid(self, now):
        """Harga WebSocket lengkap semenit terakhir: REST tak perlu sering."""
        with self.lock:
            return self.fast and self.direct(now) and all(
                t in self.exact for t in range(int(now) - 62, int(now) - 2))

    def _spot(self, now):
        if self.direct(now):
            _, price, then = self.index
            if not then or self.basis is None or now - self.tick_at > 2:
                return price
            move, gap = self.lead
            return (price + move * (self.quotes[-1][1] - then)
                    + gap * (then + self.basis - price))
        if self.fast and self.ticks and self.basis is not None:
            t = max(self.ticks)
            if now - t <= 4 and now - self.last_ref <= 90:
                return self.ticks[t] + self.basis
        if self.ref and now - self.last_ref <= 5:
            return self.ref[self.last_ref]
        return None

    def spot(self, now):
        """Harga acuan sekarang, atau None kalau datanya basi."""
        with self.lock:
            return self._spot(now)

    def push(self, now):
        """Arus beli/jual; 0 (netral) kalau datanya tidak ada atau basi."""
        at, v = self.flow
        return v if now - at < 20 else 0.0

    def _mean(self, start, end, now):
        """Rata-rata harga acuan pada detik (start, end]."""
        spot = self._spot(now)
        tot = n = 0
        last = None
        for t in range(int(start) + 1, int(end) + 1):
            if t in self.ref:
                last = self.ref[t]
            elif t in self.ticks and self.basis is not None:
                last = self.ticks[t] + self.basis
            elif last is None:
                last = spot
            if last is None:
                return None
            tot += last
            n += 1
        return tot / n if n else None

    def mean(self, start, end, now):
        with self.lock:
            return self._mean(start, end, now)

    def twap60(self, now):
        """TWAP 60 detik; persis dari Kalshi kalau masih segar."""
        with self.lock:
            if not self.avg60:
                return self._spot(now)
            if now - self.last_ref <= 2.5 and self.last_ref in self.twap:
                return self.twap[self.last_ref]
            if now - self.last_ref > 90:
                return None
            return self._mean(int(now) - 60, int(now), now)

    def history(self, start, now, step=3):
        """[[detik, harga, TWAP]] untuk grafik, sejak `start`."""
        with self.lock:
            out, run = [], 0.0
            first = int(start) - 59
            for t in range(first, int(now) + 1):
                run += self.ref.get(t, 0.0)
                run -= self.ref.get(t - 60, 0.0) if t - 60 >= first else 0.0
                full = t in self.ref and (not self.avg60 or t - 59 in self.ref)
                if t >= start and t % step == 0 and full:
                    out.append([t, self.ref[t],
                                run / 60 if self.avg60 else self.ref[t]])
            return out

    def momentum(self, now):
        """Return 5 menit terakhir dalam satuan simpangan baku."""
        with self.lock:
            s = self.vol.sigma
            if not s:
                return 0.0
            src = self.ticks if self.fast else self.ref
            if not src:
                return 0.0
            then = int(now) - 300
            old = next((src[t] for t in range(then, then - 10, -1)
                        if t in src), None) or self.closes.get(then // 60)
            if not old:
                return 0.0
            return math.log(src[max(src)] / old) / (s * math.sqrt(300))


class Binance:
    def __init__(self):
        self.http = requests.Session()

    def closes(self, coin, limit=600):
        """[(menit, penutupan)] atau [] kalau koin tak ada di Binance."""
        r = self.http.get(BIN + "/klines", timeout=8, params={
            "symbol": coin + "USDT", "interval": "1m", "limit": limit})
        if r.status_code == 400:
            return []
        r.raise_for_status()
        # Lilin terakhir belum selesai.
        return [(k[0] // 60000, float(k[4])) for k in r.json()[:-1]
                if float(k[5]) > 0]

    def flow(self, coin):
        """Arus beli/jual 2 menit terakhir di Binance (lihat `flow`)."""
        r = self.http.get(BIN + "/klines", timeout=4, params={
            "symbol": coin + "USDT", "interval": "1m", "limit": 3})
        r.raise_for_status()
        k = r.json()
        part = (time.time() - k[-1][0] / 1000) / 60
        return flow([(float(x[5]), float(x[9])) for x in k],
                    min(1.0, max(0.0, part)))

    def prices(self, coins):
        syms = ",".join(f'"{c}USDT"' for c in coins)
        r = self.http.get(BIN + "/ticker/bookTicker", timeout=4,
                          params={"symbols": f"[{syms}]"})
        r.raise_for_status()
        return {d["symbol"][:-4]: (float(d["bidPrice"]) + float(d["askPrice"])) / 2
                for d in r.json() if float(d["bidPrice"]) > 0}
