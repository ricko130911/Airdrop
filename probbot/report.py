"""Human-readable report (Indonesian) and result files."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd

from .backtest import BacktestConfig, BacktestResult


def _date(ts: int) -> str:
    return pd.to_datetime(ts, unit="s", utc=True).strftime("%Y-%m-%d")


def _pct(x: float | None, signed: bool = False, digits: int = 1) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"


def _signed(x: float, digits: int = 4) -> str:
    value = round(x, digits)
    return f"{value if value != 0 else 0.0:+.{digits}f}"  # avoid printing "-0.0000"


def format_report(summary: dict, cfg: BacktestConfig, title: str = "HASIL BACKTEST") -> str:
    s, out = summary, []
    out.append(f"=== {title} (out-of-sample, walk-forward) ===")
    out.append(f"Model: {s.get('model', '?')}")
    if not s["n_eval"]:
        out.append("Tidak ada data uji: datanya terlalu sedikit atau semua masih di periode warm-up.")
        out.append(f"\nVERDICT: {s['verdict']}")
        return "\n".join(out)
    out.append(f"Pasar diuji: {s['n_eval']} | periode {_date(s['period_start'])} s/d {_date(s['period_end'])}")

    lo, hi = s["brier_diff_ci"]
    out += [
        "",
        "-- Akurasi probabilitas (makin kecil makin baik) --",
        f"Brier harga pasar : {s['brier_market']:.4f}",
        f"Brier model       : {s['brier_model']:.4f}   selisih {_signed(s['brier_diff'])} "
        f"(CI 95%: {_signed(lo)} s/d {_signed(hi)})",
        f"Log loss pasar / model: {s['logloss_market']:.4f} / {s['logloss_model']:.4f}",
        "",
        "-- Kalibrasi per rentang harga pasar: harga vs model vs kejadian nyata --",
        f"{'Harga':>8} {'n':>6} {'pasar':>8} {'model':>8} {'nyata':>8}",
    ]
    for _, row in s["calibration"].iterrows():
        if row["n"]:
            out.append(f"{row['bin']:>8} {row['n']:>6} {_pct(row['mean_market']):>8} "
                       f"{_pct(row['mean_model']):>8} {_pct(row['hit_rate']):>8}")

    c = cfg.costs
    out += [
        "",
        "-- Simulasi trading --",
        f"Aturan: {cfg.kelly_fraction:g} x Kelly, maks {cfg.max_position:.0%} modal per posisi, "
        f"maks {cfg.max_exposure:.0%} terkunci, slippage {c.slippage * 100:.1f}c, margin {c.safety_margin * 100:.1f}c, "
        f"fee default {cfg.fees.default:g}",
    ]
    if not s["n_trades"]:
        out.append("Tidak ada peluang yang lolos syarat edge (fee + slippage + margin).")
    else:
        rlo, rhi = s["roi_ci"]
        out += [
            f"Jumlah trade: {s['n_trades']} (YES {s['n_yes']}, NO {s['n_no']}) | menang {_pct(s['win_rate'])}",
            f"Modal: ${s['bankroll']:,.2f} -> ${s['final_equity']:,.2f} ({_pct(s['return_pct'], True)}) | "
            f"max drawdown {_pct(s['max_drawdown'])}",
            f"Profit per $1 yang dipertaruhkan: {_pct(s['roi'], True, 2)} (CI 95%: {_pct(rlo, True, 2)} s/d {_pct(rhi, True, 2)})",
            f"Profit nyata vs harapan model: ${s['total_profit']:,.2f} vs ${s['expected_profit']:,.2f}",
        ]
    out += ["", f"VERDICT: {s['verdict']}"]
    out += [f"  - {reason}" for reason in s["verdict_reasons"]]
    if s["verdict"] == "LULUS":
        out.append("  Langkah berikutnya: paper trading beberapa minggu sebelum memakai uang sungguhan.")
    return "\n".join(out)


def save_outputs(result: BacktestResult, report_text: str, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    result.predictions.to_csv(out / "predictions.csv", index=False)
    result.trades.to_csv(out / "trades.csv", index=False)
    result.equity.to_csv(out / "equity.csv", index=False)
    (out / "laporan.txt").write_text(report_text + "\n", encoding="utf-8")
    plain = {k: v for k, v in result.summary.items() if not isinstance(v, pd.DataFrame)}
    (out / "ringkasan.json").write_text(json.dumps(plain, indent=2, ensure_ascii=False), encoding="utf-8")
    return out
