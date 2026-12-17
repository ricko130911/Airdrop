"""Synthetic snapshots with a known truth, used only to test the backtest engine.

Results on this data say nothing about real markets.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .models import logit, sigmoid


def make_synthetic(n: int = 6000, bias: float = 0.7, seed: int = 0, days: float = 540,
                   horizon_hours: float = 24.0, start_ts: int = 1_735_689_600) -> pd.DataFrame:
    """``bias`` < 1 squeezes prices towards 50% (longshots overpriced, favourites
    underpriced); ``bias`` = 1 gives a perfectly calibrated market with no edge."""
    rng = np.random.default_rng(seed)
    true_p = np.clip(rng.beta(0.6, 0.6, n), 0.01, 0.99)
    outcome = (rng.random(n) < true_p).astype(int)
    p_market = np.round(sigmoid(bias * logit(true_p)), 3)
    snapshot_ts = np.sort(start_ts + rng.integers(0, int(days * 86_400), n))
    close_ts = snapshot_ts + int(horizon_hours * 3600)
    ids = [f"syn-{i:05d}" for i in range(n)]
    return pd.DataFrame({
        "market_id": ids,
        "event_id": ids,
        "question": [f"Pasar sintetis #{i}" for i in range(n)],
        "category": rng.choice(["sports", "politics", "crypto", "weather"], n),
        "snapshot_ts": snapshot_ts,
        "end_ts": close_ts,
        "close_ts": close_ts,
        "p_market": p_market,
        "outcome": outcome,
        "volume": 50_000.0,
    })
