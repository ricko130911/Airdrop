"""Live estimate of Polymarket's "price to beat" for crypto Up/Down windows.

The markets resolve on Chainlink's BTC/USD TWAP-60s stream: Up wins when the
60-second average at the end of the window is >= the one at its start. The
official start value (eventMetadata.priceToBeat) is only published about ten
minutes after the window opens. Measured on past windows it equals the average
of Binance 1-second closes over the 60 seconds before the start plus a nearly
constant offset (USDT vs USD, about -$62 with ~$3 spread), so:

    price_to_beat ~= mean(Binance closes, [start - 60, start)) + offset

where the offset is the median over recently resolved windows.
"""

from __future__ import annotations

import logging
import statistics as st

from pmtracker.prices import BINANCE_KLINES

from .data import slug_for

log = logging.getLogger("pmbot")


def mean_close(prices: dict[int, tuple[float, float]], start: int, end: int, min_points: int = 20) -> float | None:
    """Average 1-second close over [start, end), or None when too few seconds are known."""
    closes = [prices[t][1] for t in range(start, end) if t in prices]
    return sum(closes) / len(closes) if len(closes) >= min_points else None


class PriceToBeat:
    def __init__(self, api, get, symbol: str, asset: str = "btc", window_min: int = 5, keep: int = 12):
        self.api, self.get, self.symbol = api, get, symbol
        self.asset, self.window_min, self.window = asset, window_min, window_min * 60
        self.keep = keep
        self.samples: dict[int, tuple[float, float]] = {}  # window start -> (official, binance 60s average)
        self._tried: dict[int, float] = {}

    def offset(self) -> float | None:
        diffs = [official - binance for official, binance in self.samples.values()]
        return st.median(diffs) if diffs else None

    def official(self, start: int) -> float | None:
        sample = self.samples.get(start)
        return sample[0] if sample else None

    def latest(self) -> tuple[int, float, float] | None:
        """(start, official, estimate) of the newest resolved window, to show how close estimates are."""
        if not self.samples:
            return None
        start = max(self.samples)
        official, binance = self.samples[start]
        others = [o - b for s, (o, b) in self.samples.items() if s != start]
        off = st.median(others) if others else official - binance
        return start, official, binance + off

    def _binance_average_before(self, start: int) -> float | None:
        rows = self.get(f"{BINANCE_KLINES}?symbol={self.symbol}&interval=1s&startTime={(start - 60) * 1000}&limit=60")
        prices = {int(r[0]) // 1000: (float(r[1]), float(r[4])) for r in rows}
        return mean_close(prices, start - 60, start, min_points=30)

    def refresh(self, now: float, max_fetch: int = 2) -> None:
        """Learn the offset from windows old enough to have an official value (fetches a little at a time)."""
        current = int(now) // self.window * self.window
        fetched = 0
        for k in range(3, 3 + self.keep + 6):
            start = current - k * self.window
            if start in self.samples or now - self._tried.get(start, -1e9) < 300:
                continue
            if fetched >= max_fetch:
                break
            self._tried[start] = now
            fetched += 1
            try:
                event = self.api.event_by_slug(slug_for(self.asset, self.window_min, start)) or {}
                official = (event.get("eventMetadata") or {}).get("priceToBeat")
                if official is None:
                    continue
                binance = self._binance_average_before(start)
                if binance is not None:
                    self.samples[start] = (float(official), binance)
            except Exception as exc:  # display helper only: never disturb trading
                log.debug("price to beat %s: %s", start, exc)
        for start in sorted(self.samples)[: -self.keep]:
            del self.samples[start]
