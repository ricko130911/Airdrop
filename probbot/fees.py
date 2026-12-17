"""Taker fee model, matching Polymarket's official client.

The official TypeScript client (``@polymarket/client``, ``adjustBuyAmountForFees``)
charges a taker who buys ``shares`` at ``price``::

    fee = shares * rate * (price * (1 - price)) ** exponent

``rate`` and ``exponent`` come per market: Gamma lists them as
``feeSchedule = {rate, exponent, takerOnly, rebateRate}`` next to ``feesEnabled``.
Makers pay nothing. The backtest uses a market's own schedule when Gamma lists
one with fees enabled, and falls back to the conservative category defaults
below otherwise (old markets were fee-free, new ones of the same kind may not be).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_FEE_RATE = 0.05
DEFAULT_FEE_EXPONENT = 1.0  # p(1-p) <= 0.25, so exponent 1 is the costlier assumption
MAX_PLAUSIBLE_RATE = 1.0
MAX_PLAUSIBLE_EXPONENT = 10.0


@dataclass
class FeeSchedule:
    """Fallback fee coefficients for markets without an official schedule."""

    default: float = DEFAULT_FEE_RATE
    categories: dict[str, float] = field(default_factory=lambda: {"geopolitics": 0.0})
    exponent: float = DEFAULT_FEE_EXPONENT

    def rate_for(self, category: str | None) -> float:
        if category:
            key = str(category).strip().lower()
            if key in self.categories:
                return self.categories[key]
        return self.default

    @classmethod
    def from_json(cls, path: str | Path) -> "FeeSchedule":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        categories = {
            str(name).strip().lower(): float(rate)
            for name, rate in raw.get("categories", {}).items()
        }
        return cls(default=float(raw.get("default", DEFAULT_FEE_RATE)), categories=categories,
                   exponent=float(raw.get("exponent", DEFAULT_FEE_EXPONENT)))


def taker_fee_per_share(price: float, fee_rate: float, exponent: float = DEFAULT_FEE_EXPONENT) -> float:
    """Fee in USDC for buying one share at ``price`` as a taker."""
    if not 0.0 <= price <= 1.0:
        raise ValueError(f"price must be in [0, 1], got {price}")
    return fee_rate * (price * (1.0 - price)) ** exponent


def _number(value) -> float | None:
    """Gamma sends decimals as numbers or decimal strings; anything else is None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def official_schedule(rate, exponent) -> tuple[float, float] | None:
    """(rate, exponent) when both look like a real schedule, else None."""
    rate, exponent = _number(rate), _number(exponent)
    if rate is None:
        return None
    if exponent is None:
        exponent = DEFAULT_FEE_EXPONENT
    if not (0.0 <= rate <= MAX_PLAUSIBLE_RATE and 0.0 <= exponent <= MAX_PLAUSIBLE_EXPONENT):
        return None
    return rate, exponent


def fee_terms(fallback: FeeSchedule, category: str | None, fees_enabled=None,
              rate=None, exponent=None) -> tuple[float, float, bool]:
    """(rate, exponent, is_official) to price one market's taker fee.

    The market's own schedule wins only when Gamma says fees are enabled for it.
    """
    enabled = float(fees_enabled) if isinstance(fees_enabled, bool) else _number(fees_enabled)
    if enabled is not None and enabled >= 0.5:
        schedule = official_schedule(rate, exponent)
        if schedule is not None:
            return schedule[0], schedule[1], True
    return fallback.rate_for(category), fallback.exponent, False
