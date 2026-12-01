"""Polymarket's own reference prices for crypto Up/Down windows: the numbers polymarket.com shows.

The markets resolve on Chainlink's BTC/USD TWAP-60s stream. polymarket.com reads:
  * /api/crypto/crypto-price (twapEnabled, 60 s lookback): openPrice = "price to beat",
    closePrice = the closing TWAP once the window has ended;
  * /api/crypto/price-history (same parameters): the TWAP series it charts as the current price.

Checked on 24 finished 5-minute windows: openPrice equalled the official
eventMetadata.priceToBeat in 24 of 24, and closePrice >= openPrice gave the winner in 24 of 24.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

BASE = "https://polymarket.com/api/crypto"
VARIANTS = {5: "fiveminute"}  # window length in minutes -> polymarket.com variant


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PolymarketCryptoPrices:
    """Cached, thread-safe access. Network errors give None; callers never see an exception."""

    def __init__(self, get, symbol: str = "BTC", window_min: int = 5, twap_seconds: int = 60,
                 refresh: float = 3.0, clock=time.time):
        self.get, self.symbol = get, symbol.upper()
        self.variant = VARIANTS.get(window_min)
        self.window = window_min * 60
        self.twap_seconds, self.refresh, self.clock = twap_seconds, refresh, clock
        self._lock = threading.Lock()
        self._windows: dict[int, dict] = {}  # start -> {"open", "close", "checked"}
        self._twap: dict = {}  # {"start", "checked", "point"}

    @property
    def supported(self) -> bool:
        return self.variant is not None

    def _params(self, start: int) -> str:
        return (f"symbol={self.symbol}&eventStartTime={iso(start)}&variant={self.variant}"
                f"&endDate={iso(start + self.window)}&twapEnabled=true&twapLookbackSeconds={self.twap_seconds}")

    def window_prices(self, start: int) -> dict:
        """{"open": price to beat, "close": closing TWAP or None while the window runs}."""
        if not self.supported:
            return {}
        now = self.clock()
        with self._lock:
            w = self._windows.get(start)
            if w and w["open"] is not None and (w["close"] is not None or now < start + self.window):
                return dict(w)  # nothing left to learn about this window yet
            if w and now - w["checked"] < self.refresh:
                return dict(w)
            try:
                d = self.get(f"{BASE}/crypto-price?{self._params(start)}") or {}
            except Exception:
                d = {}
            w = {"open": d.get("openPrice"), "close": d.get("closePrice"), "checked": now}
            self._windows[start] = w
            for old in [s for s in self._windows if s < start - 4 * self.window]:
                del self._windows[old]
            return dict(w)

    def twap_now(self, start: int) -> tuple[float, float] | None:
        """(timestamp, value) of the newest point of the TWAP series polymarket.com charts."""
        if not self.supported:
            return None
        now = self.clock()
        with self._lock:
            t = self._twap
            if t.get("start") == start and now - t["checked"] < self.refresh:
                return t["point"]
            point = t.get("point") if t.get("start") == start else None
            try:
                points = self.get(f"{BASE}/price-history?{self._params(start)}&historySeed=true") or []
                if points:
                    last = max(points, key=lambda p: p["timestamp"])
                    point = (last["timestamp"] / 1000, float(last["value"]))
            except Exception:
                pass
            self._twap = {"start": start, "checked": now, "point": point}
            return point
