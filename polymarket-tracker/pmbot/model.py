"""P(the side currently leading wins) for crypto Up/Down windows, with a conservative lower bound.

State at second t of a window that opened at price `ref`:
    x = ln(spot / ref)            signed move since the open
    sigma = std of 1s log returns over the last 300s
    z = |x| / sqrt(sigma^2 * seconds_left + basis^2)
The leading side is Up when x > 0. A logistic regression maps z to P(lead wins).
`basis` is a fixed noise floor: the market settles on Chainlink, not on the Binance
price we see, so in the last seconds a few bp of difference can flip the result.
It is chosen by cross-validated log-loss.

Because a 1% error in P is the whole edge at 97-99c, the bot trades on p_low, the
minimum of
  * the `quantile` of predictions from models refit on bootstrap resamples of markets, and
  * a one-sided 95% Wilson lower bound of the out-of-fold win rate in the matching
    probability bin, counting each market once (samples inside a market are correlated).
Bins with too few markets return 0, so the bot never trades where history is thin.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

VOL_LOOKBACK = 300
BASIS_GRID_BPS = [0, 1, 2, 3, 4, 5, 6, 8, 10, 12]
BIN_EDGES = [0.0, 0.8, 0.9, 0.95, 0.97, 0.98, 0.99, 0.995, 1.0000001]
MIN_BIN_MARKETS = 30
WILSON_Z = 1.645  # one-sided 95%


class SpotSeries:
    """Per-second Binance prices with forward fill and O(1) rolling volatility."""

    def __init__(self, prices: dict[int, tuple[float, float]]):
        if not prices:
            raise ValueError("no prices")
        self.t0 = min(prices)
        n = max(prices) - self.t0 + 1
        close = np.full(n, np.nan)
        opens = np.full(n, np.nan)
        for ts, (o, c) in prices.items():
            opens[ts - self.t0], close[ts - self.t0] = o, c
        self.has = ~np.isnan(close)
        close = _ffill(close)
        self.close = close
        self.open = np.where(np.isnan(opens), np.r_[close[0], close[:-1]], opens)
        r = np.diff(np.log(close), prepend=np.log(close[0]))
        r[np.isnan(r)] = 0.0
        self._c1, self._c2 = np.cumsum(r), np.cumsum(r * r)

    def _i(self, ts: int) -> int | None:
        i = ts - self.t0
        return i if 0 <= i < len(self.close) and not math.isnan(self.close[i]) else None

    def close_at(self, ts: int) -> float | None:
        i = self._i(ts)
        return None if i is None else float(self.close[i])

    def open_at(self, ts: int) -> float | None:
        i = self._i(ts)
        return None if i is None or not self.has[i] else float(self.open[i])

    def sigma(self, ts: int, lookback: int = VOL_LOOKBACK) -> float | None:
        i = self._i(ts)
        if i is None or i < lookback:
            return None
        s1 = self._c1[i] - self._c1[i - lookback]
        s2 = self._c2[i] - self._c2[i - lookback]
        var = s2 / lookback - (s1 / lookback) ** 2
        return math.sqrt(var) if var > 0 else None


def _ffill(a: np.ndarray) -> np.ndarray:
    idx = np.where(~np.isnan(a), np.arange(len(a)), 0)
    np.maximum.accumulate(idx, out=idx)
    return a[idx]


@dataclass(frozen=True)
class State:
    ref: float
    spot: float
    sigma: float
    seconds_left: float

    @property
    def move(self) -> float:
        return math.log(self.spot / self.ref)

    @property
    def lead(self) -> str | None:
        return "Up" if self.spot > self.ref else "Down" if self.spot < self.ref else None

    @property
    def move_bps(self) -> float:
        return abs(self.move) * 1e4

    def z(self, basis: float = 0.0) -> float:
        return zscore(abs(self.move), self.sigma, self.seconds_left, basis)


def zscore(move, sigma, seconds_left, basis: float = 0.0):
    """|move| / sqrt(sigma^2 * t + basis^2); works on floats and numpy arrays."""
    return move / np.sqrt(sigma ** 2 * np.maximum(seconds_left, 1.0) + basis ** 2)


def _design(z: np.ndarray) -> np.ndarray:
    return np.c_[np.ones(len(z)), z]


def _sigmoid(v):
    return 1.0 / (1.0 + np.exp(-np.clip(v, -40, 40)))


def fit_logistic(z: np.ndarray, y: np.ndarray, l2: float = 1e-3, iters: int = 40) -> np.ndarray:
    a = _design(z)
    w = np.zeros(a.shape[1])
    for _ in range(iters):
        p = _sigmoid(a @ w)
        h = a.T @ (a * (p * (1 - p))[:, None]) + l2 * np.eye(len(w))
        step = np.linalg.solve(h, a.T @ (y - p) - l2 * w)
        w += step
        if np.abs(step).max() < 1e-8:
            break
    return w


def wilson_lower(p_hat: float, n: float, z: float = WILSON_Z) -> float:
    if n <= 0:
        return 0.0
    denom = 1 + z * z / n
    centre = p_hat + z * z / (2 * n)
    margin = z * math.sqrt(p_hat * (1 - p_hat) / n + z * z / (4 * n * n))
    return max(0.0, (centre - margin) / denom)


@dataclass
class Dataset:
    move: np.ndarray  # |ln(spot / ref)|
    sigma: np.ndarray
    seconds_left: np.ndarray
    y: np.ndarray  # 1 if the leading side won
    group: np.ndarray  # market index

    @property
    def move_bps(self) -> np.ndarray:
        return self.move * 1e4

    def z(self, basis: float = 0.0) -> np.ndarray:
        return zscore(self.move, self.sigma, self.seconds_left, basis)


def build_dataset(markets, spot: SpotSeries, step: int = 5, max_left: int = 300, min_left: int = 1) -> Dataset:
    """Sample (state, outcome) pairs every `step` seconds of each closed market."""
    mv, sg, ls, ys, gs = [], [], [], [], []
    for g, m in enumerate(markets):
        start, window, winner = m["start"], m["window"], m["winner"]
        ref = spot.open_at(start)
        if ref is None or winner not in ("Up", "Down"):
            continue
        end = start + window
        for t in range(max(start + 1, end - max_left), end - min_left + 1, step):
            price, sigma = spot.close_at(t - 1), spot.sigma(t - 1)
            if price is None or sigma is None or price == ref:
                continue
            st = State(ref, price, sigma, end - t)
            mv.append(abs(st.move))
            sg.append(sigma)
            ls.append(end - t)
            ys.append(1.0 if st.lead == winner else 0.0)
            gs.append(g)
    return Dataset(np.array(mv), np.array(sg), np.array(ls, float), np.array(ys), np.array(gs))


@dataclass
class LeadModel:
    coef: list[float]
    boot: list[list[float]]
    bins: list[dict]  # lo, hi, markets, samples, win_rate, lower
    meta: dict = field(default_factory=dict)

    @property
    def basis(self) -> float:
        return self.meta.get("basis", 0.0)

    def z(self, state: State) -> float:
        return state.z(self.basis)

    def p(self, z: float) -> float:
        return float(_sigmoid(np.array(self.coef) @ np.array([1.0, z])))

    def p_low(self, z: float, quantile: float = 0.10) -> float:
        p_point = self.p(z)
        boot = _sigmoid(np.array(self.boot) @ np.array([1.0, z])) if self.boot else np.array([p_point])
        lower = float(np.quantile(boot, quantile))
        b = next((b for b in self.bins if b["lo"] <= p_point < b["hi"]), None)
        if b is None or b["markets"] < MIN_BIN_MARKETS:
            return 0.0
        return min(lower, b["lower"])

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps({"coef": self.coef, "boot": self.boot, "bins": self.bins, "meta": self.meta}))

    @classmethod
    def load(cls, path: str | Path) -> "LeadModel":
        d = json.loads(Path(path).read_text())
        return cls(d["coef"], d["boot"], d["bins"], d.get("meta", {}))


def train(ds: Dataset, n_boot: int = 200, folds: int = 5, seed: int = 0) -> LeadModel:
    if len(ds.y) == 0:
        raise ValueError("empty dataset: collect data first")
    rng = np.random.default_rng(seed)
    groups = np.unique(ds.group)
    fold_of = dict(zip(rng.permutation(groups), np.arange(len(groups)) % folds))
    fold = np.array([fold_of[g] for g in ds.group])

    def out_of_fold(z):
        oof = np.zeros(len(ds.y))
        for k in range(folds):
            w = fit_logistic(z[fold != k], ds.y[fold != k])
            oof[fold == k] = _sigmoid(_design(z[fold == k]) @ w)
        return oof

    def logloss(p):
        p = np.clip(p, 1e-6, 1 - 1e-6)
        return float(-np.mean(ds.y * np.log(p) + (1 - ds.y) * np.log(1 - p)))

    # Pick the basis noise floor with the best out-of-fold log-loss.
    scores = {b: logloss(out_of_fold(ds.z(b / 1e4))) for b in BASIS_GRID_BPS}
    basis_bps = min(scores, key=scores.get)
    z = ds.z(basis_bps / 1e4)
    oof = out_of_fold(z)  # honest predictions for the calibration bins
    bins = []
    for lo, hi in zip(BIN_EDGES, BIN_EDGES[1:]):
        sel = (oof >= lo) & (oof < hi)
        markets = len(np.unique(ds.group[sel]))
        rate = float(ds.y[sel].mean()) if sel.any() else 0.0
        bins.append({"lo": lo, "hi": hi, "markets": markets, "samples": int(sel.sum()),
                     "win_rate": rate, "pred": float(oof[sel].mean()) if sel.any() else 0.0,
                     "lower": wilson_lower(rate, markets)})

    # Bootstrap over markets for parameter uncertainty.
    members = {g: np.where(ds.group == g)[0] for g in groups}
    boot = []
    for _ in range(n_boot):
        idx = np.concatenate([members[g] for g in rng.choice(groups, len(groups))])
        boot.append(fit_logistic(z[idx], ds.y[idx]).tolist())

    coef = fit_logistic(z, ds.y).tolist()
    meta = {"samples": int(len(ds.y)), "markets": int(len(groups)), "oof_logloss": logloss(oof),
            "basis": basis_bps / 1e4, "basis_bps": basis_bps,
            "basis_scores": {str(k): round(v, 5) for k, v in scores.items()}}
    return LeadModel(coef, boot, bins, meta)
