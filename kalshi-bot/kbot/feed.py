"""Perkiraan harga BRTI detik ini.

Kalshi membuka rata-rata BRTI 60 detik terakhir secara publik, tapi rata-rata
itu tertinggal ~30 detik dari harga sekarang. Maka harga Coinbase dipakai untuk
detik ini, lalu dikoreksi dengan selisih (basis) terhadap BRTI.
"""
import collections
import logging
import statistics
import time

import requests

log = logging.getLogger("feed")
CB = "https://api.exchange.coinbase.com/products/BTC-USD"


class Feed:
    def __init__(self):
        self.http = requests.Session()
        self.ticks = collections.deque(maxlen=1200)  # (ts, harga Coinbase)
        self.basis = 0.0
        self.basis_ok = False
        self.basis_ts = 0.0

    def candles(self):
        """Penutupan 1 menit, lama ke baru (untuk volatilitas awal)."""
        r = self.http.get(CB + "/candles", params={"granularity": 60}, timeout=8)
        r.raise_for_status()
        return [(k[0], float(k[4])) for k in sorted(r.json())]

    def poll(self, now=None):
        r = self.http.get(CB + "/ticker", timeout=4)
        r.raise_for_status()
        d = r.json()
        self.add((float(d["bid"]) + float(d["ask"])) / 2, now or time.time())

    def add(self, price, ts):
        self.ticks.append((ts, price))

    def avg(self, start, end):
        """Rata-rata Coinbase; None kalau cakupannya bolong."""
        xs = [p for t, p in self.ticks if start < t <= end]
        if len(xs) < max(1, (end - start) / 5):
            return None
        return sum(xs) / len(xs)

    def update_basis(self, series, now=None):
        """series: [(detik, rata-rata 60 detik BRTI)] dari Kalshi."""
        now = now or time.time()
        diffs = []
        for t, v in series[-30:]:
            a = self.avg(t - 60, t)
            if a is not None and now - t < 90:
                diffs.append(v - a)
        if len(diffs) >= 5:
            self.basis = statistics.median(diffs)
            self.basis_ok, self.basis_ts = True, now

    def spot(self, now=None):
        """BRTI perkiraan, atau None kalau data basi / basis belum ada."""
        now = now or time.time()
        if not self.ticks or now - self.ticks[-1][0] > 6:
            return None
        if not self.basis_ok or now - self.basis_ts > 120:
            return None
        return self.ticks[-1][1] + self.basis

    def avg_since(self, start, now=None):
        a = self.avg(start, now or time.time())
        return None if a is None else a + self.basis

    def change(self, seconds, now=None):
        """log-return selama `seconds` terakhir (0 kalau belum cukup data)."""
        import math
        now = now or time.time()
        old = [p for t, p in self.ticks if t <= now - seconds]
        if not old or not self.ticks:
            return 0.0
        return math.log(self.ticks[-1][1] / old[-1])
