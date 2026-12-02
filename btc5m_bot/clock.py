"""Jam yang disinkronkan dengan server Binance.

Batas ronde, sisa waktu dan harga target dihitung memakai jam server Binance,
bukan jam HP/komputer, karena jam perangkat bisa meleset beberapa detik.
"""

from __future__ import annotations

import time

from .binance import BinanceError, BinanceRest


class ServerClock:
    def __init__(self, rest: BinanceRest | None = None, resync_every: float = 600.0) -> None:
        self.rest = rest
        self.offset = 0.0          # jam server - jam perangkat (detik)
        self.rtt: float | None = None
        self.synced = False
        self.resync_every = resync_every
        self._last_sync = 0.0

    def now(self) -> float:
        return time.time() + self.offset

    def sync(self) -> bool:
        if self.rest is None:
            return False
        try:
            offset, rtt = self.rest.server_time_offset()
        except BinanceError:
            self._last_sync = time.time()
            return False
        self.offset, self.rtt, self.synced = offset, rtt, True
        self._last_sync = time.time()
        return True

    def maybe_resync(self) -> None:
        if time.time() - self._last_sync >= self.resync_every:
            self.sync()
