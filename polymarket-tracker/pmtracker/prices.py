"""Spot prices from Binance 1-second klines (public market-data mirror).

Polymarket's crypto Up/Down markets settle on Chainlink data, not Binance, so
everything here is an approximation of what the trader could see.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request

from .store import Store

log = logging.getLogger("pmtracker")

BINANCE_KLINES = "https://data-api.binance.vision/api/v3/klines"
SYMBOLS = {"btc": "BTCUSDT", "eth": "ETHUSDT", "sol": "SOLUSDT", "xrp": "XRPUSDT",
           "doge": "DOGEUSDT", "bnb": "BNBUSDT"}
BLOCK = 1000  # seconds per request (Binance max 1000 klines)


class BinanceFeed:
    def __init__(self, store: Store, min_interval: float = 0.2, fetch=None):
        self.store, self.min_interval = store, min_interval
        self._fetch = fetch or self._http
        self._last = 0.0

    def _http(self, symbol: str, start: int, count: int) -> list:
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        url = f"{BINANCE_KLINES}?symbol={symbol}&interval=1s&startTime={start * 1000}&limit={count}"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "pmtracker/0.1"}),
                                    timeout=30) as resp:
            return json.load(resp)

    def load(self, symbol: str, start: int, end: int) -> dict[int, tuple[float, float]]:
        """{second: (open, close)} for [start, end], cached in SQLite."""
        first = start - start % BLOCK
        for block in range(first, end + 1, BLOCK):
            if self.store.price_count(symbol, block, block + BLOCK - 1) >= 0.9 * BLOCK:
                continue
            try:
                rows = self._fetch(symbol, block, BLOCK)
            except Exception as exc:  # network trouble: analyse with what we have
                log.warning("Binance %s @%s failed: %s", symbol, block, exc)
                continue
            self.store.save_prices(symbol, [(int(r[0]) // 1000, float(r[1]), float(r[4])) for r in rows])
        return self.store.prices(symbol, start, end)


def price_at(series: dict[int, tuple[float, float]], ts: int, field: int = 1) -> float | None:
    for back in range(0, 15):  # tolerate seconds without trades
        if (ts - back) in series:
            return series[ts - back][field]
    return None

