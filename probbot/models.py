"""Probability models: fit on past snapshots, predict P(YES) for new ones.

Every model has ``name``, ``ready`` (False while it has too little data and just
echoes the market), ``fit(train)`` and ``predict(rows)``.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .metrics import DEFAULT_BINS, bin_index

EPS = 0.005  # clip probabilities before taking logits


def logit(p) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), EPS, 1 - EPS)
    return np.log(p / (1 - p))


def sigmoid(z) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.asarray(z, dtype=float)))


class MarketModel:
    """Control model: copies the market price, so it must never trade."""

    name = "market"
    ready = True

    def fit(self, train: pd.DataFrame) -> "MarketModel":
        return self

    def predict(self, rows: pd.DataFrame) -> np.ndarray:
        return rows["p_market"].to_numpy(dtype=float)


class RecalibrationModel:
    """Logistic recalibration of the price: P = sigmoid(a + b * logit(p_market)).

    The fit is penalised towards a=0, b=1 (trust the market), so with little data it
    stays near the price. b > 1 means the market is too timid (longshots overpriced,
    favourites underpriced); b < 1 means it is overconfident.
    """

    name = "recalib"

    def __init__(self, l2: float = 10.0, min_train: int = 200):
        self.l2 = l2
        self.min_train = min_train
        self.a, self.b, self.ready = 0.0, 1.0, False

    def fit(self, train: pd.DataFrame) -> "RecalibrationModel":
        self.a, self.b, self.ready = 0.0, 1.0, False
        if len(train) < self.min_train:
            return self
        x = logit(train["p_market"])
        y = train["outcome"].to_numpy(dtype=float)
        prior = np.array([0.0, 1.0])
        theta = prior.copy()
        for _ in range(100):  # Newton-Raphson on the penalised log-likelihood
            q = sigmoid(theta[0] + theta[1] * x)
            w, r = q * (1 - q), q - y
            grad = np.array([r.sum(), (r * x).sum()]) + 2 * self.l2 * (theta - prior)
            hess = np.array([[w.sum(), (w * x).sum()], [(w * x).sum(), (w * x * x).sum()]])
            step = np.linalg.solve(hess + 2 * self.l2 * np.eye(2), grad)
            theta -= step
            if np.abs(step).max() < 1e-9:
                break
        self.a, self.b, self.ready = float(theta[0]), float(theta[1]), True
        return self

    def predict(self, rows: pd.DataFrame) -> np.ndarray:
        if not self.ready:
            return rows["p_market"].to_numpy(dtype=float)
        return sigmoid(self.a + self.b * logit(rows["p_market"]))


class BinnedModel:
    """Price plus the historical bias of its price bucket, shrunk towards zero:
    p = p_market + n / (n + k) * (hit_rate - mean_price)."""

    name = "binned"

    def __init__(self, edges=DEFAULT_BINS, prior_strength: float = 50.0, min_train: int = 200):
        self.edges = tuple(edges)
        self.k = prior_strength
        self.min_train = min_train
        self.adjust = np.zeros(len(self.edges) - 1)
        self.ready = False

    def fit(self, train: pd.DataFrame) -> "BinnedModel":
        self.adjust, self.ready = np.zeros(len(self.edges) - 1), False
        if len(train) < self.min_train:
            return self
        p = train["p_market"].to_numpy(dtype=float)
        y = train["outcome"].to_numpy(dtype=float)
        idx = bin_index(p, self.edges)
        for b in range(len(self.adjust)):
            mask = idx == b
            n = int(mask.sum())
            if n:
                self.adjust[b] = n / (n + self.k) * (y[mask].mean() - p[mask].mean())
        self.ready = True
        return self

    def predict(self, rows: pd.DataFrame) -> np.ndarray:
        p = rows["p_market"].to_numpy(dtype=float)
        return np.clip(p + self.adjust[bin_index(p, self.edges)], 0.0, 1.0)


class ColumnModel:
    """Reads a P(YES) column you computed elsewhere, e.g. from weather forecasts.

    The value must use only information available at ``snapshot_ts``. Empty cells
    fall back to the market price, which means no trade.
    """

    ready = True

    def __init__(self, column: str):
        self.column = column
        self.name = f"column:{column}"

    def fit(self, train: pd.DataFrame) -> "ColumnModel":
        return self

    def predict(self, rows: pd.DataFrame) -> np.ndarray:
        if self.column not in rows.columns:
            raise KeyError(f"Kolom '{self.column}' tidak ada di data snapshot")
        values = pd.to_numeric(rows[self.column], errors="coerce").fillna(rows["p_market"])
        return np.clip(values.to_numpy(dtype=float), 0.0, 1.0)


def make_model(spec: str):
    """Build a model from a CLI name: market | recalib | binned | column:<name>."""
    if spec == "market":
        return MarketModel()
    if spec == "recalib":
        return RecalibrationModel()
    if spec == "binned":
        return BinnedModel()
    if spec.startswith("column:") and len(spec) > len("column:"):
        return ColumnModel(spec.split(":", 1)[1])
    raise ValueError(f"Model tidak dikenal: {spec!r}. Pilih market, recalib, binned, atau column:<nama_kolom>")
