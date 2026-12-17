"""Taker fee model.

Third-party write-ups of Polymarket's schedule (reset on 2026-11-20) describe the
taker fee as ``shares * fee_rate * p * (1 - p)``: highest at 50c, near zero at the
extremes, and makers pay nothing. The per-category rates are NOT verified against
the official docs, so they are configurable and the defaults are conservative.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_FEE_RATE = 0.05


@dataclass
class FeeSchedule:
    default: float = DEFAULT_FEE_RATE
    categories: dict[str, float] = field(default_factory=lambda: {"geopolitics": 0.0})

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
        return cls(default=float(raw.get("default", DEFAULT_FEE_RATE)), categories=categories)


def taker_fee_per_share(price: float, fee_rate: float) -> float:
    """Fee in USDC for buying one share at ``price`` as a taker."""
    if not 0.0 <= price <= 1.0:
        raise ValueError(f"price must be in [0, 1], got {price}")
    return fee_rate * price * (1.0 - price)
