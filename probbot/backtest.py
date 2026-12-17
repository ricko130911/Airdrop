"""Walk-forward backtest: fit on the past, predict the next fold, simulate trades.

No look-ahead: a fold that starts at t0 is predicted by a model trained only on
markets whose outcome was public before t0 (close time + resolution lag).
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .edge import CostModel, evaluate
from .fees import FeeSchedule, fee_terms
from .kelly import stake_size
from .metrics import bootstrap_ratio_ci, brier, calibration_compare, log_loss

DAY = 86_400
TRADE_COLUMNS = [
    "open_ts", "settle_ts", "market_id", "event_id", "question", "category", "side",
    "p_market", "p_model", "buy_price", "fee_per_share", "fee_source", "edge", "stake", "shares",
    "win", "payout", "profit", "equity_before",
]


@dataclass
class BacktestConfig:
    costs: CostModel = field(default_factory=CostModel)
    fees: FeeSchedule = field(default_factory=FeeSchedule)
    kelly_fraction: float = 0.25
    max_position: float = 0.05  # max share of equity in one trade
    max_exposure: float = 0.50  # max share of equity locked in open trades
    bankroll: float = 1_000.0
    min_stake: float = 1.0
    fold_days: float = 30.0
    warmup_days: float = 90.0
    resolution_lag_hours: float = 48.0  # time from close until the payout is usable
    min_trades: int = 100
    n_boot: int = 2_000
    seed: int = 0


@dataclass
class BacktestResult:
    predictions: pd.DataFrame
    trades: pd.DataFrame
    equity: pd.DataFrame
    summary: dict


def walk_forward(snaps: pd.DataFrame, model, cfg: BacktestConfig) -> pd.DataFrame:
    """Out-of-sample P(YES) for every snapshot after the warm-up period."""
    if snaps.empty:
        return snaps.assign(p_model=np.nan, n_train=0, ready=False, fold_start=0)
    lag, step = int(cfg.resolution_lag_hours * 3600), int(cfg.fold_days * DAY)
    t0 = int(snaps["snapshot_ts"].min() + cfg.warmup_days * DAY)
    last = int(snaps["snapshot_ts"].max())
    parts = []
    while t0 <= last:
        test = snaps[(snaps["snapshot_ts"] >= t0) & (snaps["snapshot_ts"] < t0 + step)]
        if not test.empty:
            train = snaps[snaps["close_ts"] + lag <= t0]
            model.fit(train)
            parts.append(test.assign(
                p_model=np.clip(model.predict(test), 0.0, 1.0),
                n_train=len(train), ready=bool(model.ready), fold_start=t0,
            ))
        t0 += step
    if not parts:
        return snaps.iloc[0:0].assign(p_model=np.nan, n_train=0, ready=False, fold_start=0)
    return pd.concat(parts, ignore_index=True)


def row_fees(rows: pd.DataFrame, fees: FeeSchedule) -> list[tuple[float, float, bool]]:
    """(rate, exponent, is_official) per row: the market's own schedule when Gamma
    listed one with fees enabled, otherwise the fallback schedule."""
    n = len(rows)

    def col(name):
        return rows[name].tolist() if name in rows.columns else [None] * n

    return [fee_terms(fees, cat, enabled, rate, exponent) for cat, enabled, rate, exponent
            in zip(col("category"), col("fees_enabled"), col("fee_rate"), col("fee_exponent"), strict=True)]


def simulate(preds: pd.DataFrame, cfg: BacktestConfig) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Replay signals in time order with a shared bankroll.

    Stakes are fractional Kelly on current equity (open trades valued at cost),
    capped per trade and in total; money returns only after resolution.
    """
    lag = int(cfg.resolution_lag_hours * 3600)
    cash, exposure = cfg.bankroll, 0.0
    trades: list[dict] = []
    pending: list[tuple[int, int]] = []  # (settle_ts, trade index)
    first_ts = int(preds["snapshot_ts"].min()) if len(preds) else 0
    equity = [(first_ts, cfg.bankroll)]

    def settle_until(ts: float) -> None:
        nonlocal cash, exposure
        while pending and pending[0][0] <= ts:
            settle_ts, i = heapq.heappop(pending)
            cash += trades[i]["payout"]
            exposure -= trades[i]["stake"]
            equity.append((settle_ts, cash + exposure))

    rows = zip(preds.itertuples(index=False), row_fees(preds, cfg.fees), strict=True)
    for row, (fee_rate, fee_exponent, official) in rows:
        settle_until(row.snapshot_ts)
        signal = evaluate(row.p_model, row.p_market, fee_rate, cfg.costs, fee_exponent)
        if signal is None:
            continue
        total = cash + exposure
        stake = min(
            stake_size(total, signal.prob_win, signal.cost_per_share, cfg.kelly_fraction, cfg.max_position),
            cash,
            cfg.max_exposure * total - exposure,
        )
        if stake < cfg.min_stake:
            continue
        shares = stake / signal.cost_per_share
        win = (row.outcome == 1) == (signal.side == "YES")
        payout = shares if win else 0.0
        cash -= stake
        exposure += stake
        settle_ts = int(row.close_ts) + lag
        trades.append({
            "open_ts": int(row.snapshot_ts), "settle_ts": settle_ts, "market_id": row.market_id,
            "event_id": row.event_id, "question": row.question, "category": row.category,
            "side": signal.side, "p_market": row.p_market, "p_model": row.p_model,
            "buy_price": signal.buy_price, "fee_per_share": signal.fee_per_share,
            "fee_source": "resmi" if official else "default", "edge": signal.edge,
            "stake": stake, "shares": shares, "win": bool(win), "payout": payout,
            "profit": payout - stake, "equity_before": total,
        })
        heapq.heappush(pending, (settle_ts, len(trades) - 1))
    settle_until(float("inf"))
    return (pd.DataFrame(trades, columns=TRADE_COLUMNS),
            pd.DataFrame(equity, columns=["ts", "equity"]))


def summarize(evaluated: pd.DataFrame, trades: pd.DataFrame, equity: pd.DataFrame,
              cfg: BacktestConfig) -> dict:
    s: dict = {"n_eval": len(evaluated), "n_trades": len(trades), "bankroll": cfg.bankroll}
    official = sum(1 for _, _, is_official in row_fees(evaluated, cfg.fees) if is_official)
    s["fee_official_rows"], s["fee_default_rows"] = official, len(evaluated) - official
    nan_ci = (float("nan"), float("nan"))
    s["brier_diff_ci"], s["roi_ci"] = nan_ci, nan_ci
    if len(evaluated):
        y = evaluated["outcome"].to_numpy(dtype=float)
        pm = evaluated["p_market"].to_numpy(dtype=float)
        pmod = evaluated["p_model"].to_numpy(dtype=float)
        diff = (pmod - y) ** 2 - (pm - y) ** 2
        s.update(
            period_start=int(evaluated["snapshot_ts"].min()),
            period_end=int(evaluated["snapshot_ts"].max()),
            brier_market=brier(pm, y), brier_model=brier(pmod, y), brier_diff=float(diff.mean()),
            brier_diff_ci=bootstrap_ratio_ci(diff, np.ones_like(diff), evaluated["event_id"],
                                             cfg.n_boot, seed=cfg.seed),
            logloss_market=log_loss(pm, y), logloss_model=log_loss(pmod, y),
            calibration=calibration_compare(pm, pmod, y),
        )
    if len(trades):
        staked, profit = float(trades["stake"].sum()), float(trades["profit"].sum())
        s.update(
            n_yes=int((trades["side"] == "YES").sum()), n_no=int((trades["side"] == "NO").sum()),
            win_rate=float(trades["win"].mean()), total_staked=staked, total_profit=profit,
            roi=profit / staked,
            roi_ci=bootstrap_ratio_ci(trades["profit"], trades["stake"], trades["event_id"],
                                      cfg.n_boot, seed=cfg.seed),
            expected_profit=float((trades["edge"] * trades["shares"]).sum()),
            avg_edge=float(trades["edge"].mean()),
        )
    curve = equity["equity"].to_numpy(dtype=float)
    s["final_equity"] = float(curve[-1]) if len(curve) else cfg.bankroll
    s["return_pct"] = s["final_equity"] / cfg.bankroll - 1
    s["max_drawdown"] = float((curve / np.maximum.accumulate(curve) - 1).min()) if len(curve) else 0.0

    reasons = []
    if s["n_trades"] < cfg.min_trades:
        reasons.append(f"baru {s['n_trades']} trade, minimal {cfg.min_trades} agar bisa dinilai")
    if not s["brier_diff_ci"][1] < 0:
        reasons.append("model belum terbukti lebih akurat dari harga pasar (CI selisih Brier masih menyentuh 0)")
    if not s["roi_ci"][0] > 0:
        reasons.append("batas bawah CI profit belum di atas 0")
    s["verdict"] = "BELUM TERBUKTI" if reasons else "LULUS"
    s["verdict_reasons"] = reasons
    return s


def run_backtest(snaps: pd.DataFrame, model, cfg: BacktestConfig | None = None) -> BacktestResult:
    cfg = cfg or BacktestConfig()
    preds = walk_forward(snaps, model, cfg)
    evaluated = preds[preds["ready"]].reset_index(drop=True)
    trades, equity = simulate(evaluated, cfg)
    summary = summarize(evaluated, trades, equity, cfg)
    summary["model"] = model.name
    if "horizon_hours" in snaps.columns and snaps["horizon_hours"].nunique() == 1:
        summary["horizon_hours"] = float(snaps["horizon_hours"].iloc[0])
    summary["config"] = {
        "slippage": cfg.costs.slippage, "safety_margin": cfg.costs.safety_margin,
        "kelly_fraction": cfg.kelly_fraction, "max_position": cfg.max_position,
        "max_exposure": cfg.max_exposure, "bankroll": cfg.bankroll,
        "fee_default": cfg.fees.default, "fee_categories": dict(cfg.fees.categories),
        "fee_exponent": cfg.fees.exponent,
        "fold_days": cfg.fold_days, "warmup_days": cfg.warmup_days,
        "resolution_lag_hours": cfg.resolution_lag_hours, "min_trades": cfg.min_trades,
    }
    return BacktestResult(preds, trades, equity, summary)
