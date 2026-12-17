"""The snapshot table every model and backtest works on.

One row = one market seen at one moment: the YES price at ``snapshot_ts`` and the
outcome that was revealed later.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

SNAPSHOT_COLUMNS = [
    "market_id", "event_id", "question", "category", "snapshot_ts",
    "end_ts", "close_ts", "p_market", "outcome", "volume",
]
# Each market's official taker-fee schedule from Gamma, when it was listed.
FEE_COLUMNS = ["fees_enabled", "fee_rate", "fee_exponent"]
REQUIRED_COLUMNS = ["market_id", "snapshot_ts", "close_ts", "p_market", "outcome"]
ID_DTYPES = {"market_id": str, "event_id": str, "token_id": str}


def load_snapshots(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=ID_DTYPES)
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Kolom wajib tidak ada di {path}: {', '.join(missing)}")
    return clean_snapshots(df)


def clean_snapshots(df: pd.DataFrame) -> pd.DataFrame:
    """Normalise types, fill optional columns, drop unusable rows, sort by time."""
    df = df.copy()
    df["market_id"] = df["market_id"].astype(str)
    if "event_id" not in df.columns:
        df["event_id"] = df["market_id"]
    df["event_id"] = df["event_id"].fillna(df["market_id"]).astype(str)
    for col in ("question", "category"):
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].fillna("").astype(str)
    if "volume" not in df.columns:
        df["volume"] = np.nan
    for col in ("snapshot_ts", "end_ts", "close_ts", "p_market", "outcome", "volume", *FEE_COLUMNS):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df["end_ts"] = df["end_ts"].fillna(df["close_ts"]) if "end_ts" in df.columns else df["close_ts"]
    usable = (
        df["snapshot_ts"].notna()
        & df["close_ts"].notna()
        & df["p_market"].between(0, 1)
        & df["outcome"].isin([0, 1])
        & (df["snapshot_ts"] < df["close_ts"])
    )
    df = df[usable].copy()
    for col in ("snapshot_ts", "end_ts", "close_ts"):
        df[col] = df[col].astype("int64")
    df["outcome"] = df["outcome"].astype(int)
    return df.sort_values(["snapshot_ts", "market_id"], kind="stable").reset_index(drop=True)


def build_snapshots(markets: pd.DataFrame, prices: pd.DataFrame, horizon_hours: float,
                    max_staleness_hours: float = 12.0) -> tuple[pd.DataFrame, Counter]:
    """Each market's last price ``horizon_hours`` before its *scheduled* end.

    The scheduled end is known in advance, so picking the moment from it leaks
    nothing. The actual close time is only used to drop markets that had already
    closed at that moment, because nobody could have traded them then.
    Returns (snapshots, skip_counts).
    """
    skips: Counter = Counter()
    m = markets.copy()
    m["market_id"] = m["market_id"].astype(str)
    m = m[m["end_ts"].notna()].copy()
    m["close_ts"] = m["close_ts"].fillna(m["end_ts"])
    m["snapshot_ts"] = (m["end_ts"] - horizon_hours * 3600).round().astype("int64")
    closed = m["snapshot_ts"] >= m["close_ts"]
    skips["sudah_tutup_saat_snapshot"] = int(closed.sum())
    m = m[~closed].sort_values("snapshot_ts")

    pr = prices[["market_id", "t", "p"]].copy()
    pr["market_id"] = pr["market_id"].astype(str)
    pr["t"] = pr["t"].astype("int64")
    pr = pr.sort_values("t")
    merged = pd.merge_asof(m, pr, left_on="snapshot_ts", right_on="t", by="market_id", direction="backward")
    no_price = merged["t"].isna()
    stale = ~no_price & ((merged["snapshot_ts"] - merged["t"]) > max_staleness_hours * 3600)
    skips["tanpa_harga_sebelum_snapshot"] = int(no_price.sum())
    skips["harga_basi"] = int(stale.sum())

    out = merged[~no_price & ~stale].rename(columns={"p": "p_market"})
    out = out[[c for c in SNAPSHOT_COLUMNS + FEE_COLUMNS if c in out.columns]].copy()
    out["horizon_hours"] = horizon_hours
    return clean_snapshots(out), skips
