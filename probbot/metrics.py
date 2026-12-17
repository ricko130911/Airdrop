"""Accuracy metrics and bootstrap confidence intervals."""
from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_BINS = (0.0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0)


def brier(p, y) -> float:
    p, y = np.asarray(p, dtype=float), np.asarray(y, dtype=float)
    return float(np.mean((p - y) ** 2))


def log_loss(p, y, eps: float = 1e-6) -> float:
    p = np.clip(np.asarray(p, dtype=float), eps, 1 - eps)
    y = np.asarray(y, dtype=float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def bin_index(p, edges=DEFAULT_BINS) -> np.ndarray:
    edges = np.asarray(edges, dtype=float)
    idx = np.searchsorted(edges, np.asarray(p, dtype=float), side="right") - 1
    return np.clip(idx, 0, len(edges) - 2)


def calibration_table(p, y, edges=DEFAULT_BINS) -> pd.DataFrame:
    """Per probability bucket: how many rows, average prediction, realised YES rate."""
    p, y = np.asarray(p, dtype=float), np.asarray(y, dtype=float)
    idx = bin_index(p, edges)
    rows = []
    for b in range(len(edges) - 1):
        mask = idx == b
        n = int(mask.sum())
        rows.append({
            "bin": f"{edges[b] * 100:.0f}-{edges[b + 1] * 100:.0f}%",
            "n": n,
            "mean_pred": float(p[mask].mean()) if n else np.nan,
            "hit_rate": float(y[mask].mean()) if n else np.nan,
        })
    return pd.DataFrame(rows)


def calibration_compare(p_market, p_model, y, edges=DEFAULT_BINS) -> pd.DataFrame:
    """Rows bucketed by market price: average price, average model prediction and
    the realised YES rate, all over the same rows."""
    pm, pmod, y = (np.asarray(a, dtype=float) for a in (p_market, p_model, y))
    idx = bin_index(pm, edges)
    rows = []
    for b in range(len(edges) - 1):
        mask = idx == b
        n = int(mask.sum())
        rows.append({
            "bin": f"{edges[b] * 100:.0f}-{edges[b + 1] * 100:.0f}%",
            "n": n,
            "mean_market": float(pm[mask].mean()) if n else np.nan,
            "mean_model": float(pmod[mask].mean()) if n else np.nan,
            "hit_rate": float(y[mask].mean()) if n else np.nan,
        })
    return pd.DataFrame(rows)


def bootstrap_ratio_ci(num, den, groups=None, n_boot: int = 2000, alpha: float = 0.05,
                       seed: int = 0, batch: int = 100) -> tuple[float, float]:
    """Percentile CI for sum(num) / sum(den), resampling whole groups.

    Rows in the same group (for example outcomes of one event, where only one can
    win) are not independent, so they are drawn together. With den = 1 this is a CI
    for the mean of num.
    """
    num, den = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    if len(num) == 0:
        return float("nan"), float("nan")
    if groups is None:
        codes = np.arange(len(num))
    else:
        labels = pd.Series(groups).reset_index(drop=True).astype(object)
        missing = labels.isna()
        labels[missing] = [f"__row{i}" for i in np.flatnonzero(missing)]
        codes, _ = pd.factorize(labels)
    k = int(codes.max()) + 1
    group_num = np.bincount(codes, weights=num, minlength=k)
    group_den = np.bincount(codes, weights=den, minlength=k)
    rng = np.random.default_rng(seed)
    stats = []
    for start in range(0, n_boot, batch):
        idx = rng.integers(0, k, size=(min(batch, n_boot - start), k))
        stats.append(group_num[idx].sum(axis=1) / group_den[idx].sum(axis=1))
    lo, hi = np.quantile(np.concatenate(stats), [alpha / 2, 1 - alpha / 2])
    return float(lo), float(hi)
