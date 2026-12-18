"""Plain-text report (Indonesian), result files, and loading them back."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd

from .backtest import BacktestResult


def fmt_date(ts: int) -> str:
    return pd.to_datetime(ts, unit="s", utc=True).strftime("%Y-%m-%d")


def fmt_pct(x: float | None, signed: bool = False, digits: int = 1) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"


def fmt_money(x: float | None, signed: bool = False) -> str:
    """Dollars the Indonesian way: $1.023,45, with +/- in front when ``signed``."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    cents_total = round(abs(x) * 100)
    sign = "-" if x < 0 and cents_total else ("+" if signed else "")
    whole, cents = divmod(cents_total, 100)
    return f"{sign}${whole:,}".replace(",", ".") + f",{cents:02d}"


def fmt_signed(x: float | None, digits: int = 4) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    value = round(x, digits)
    return f"{value if value != 0 else 0.0:+.{digits}f}"  # avoid printing "-0.0000"


def _calibration_rows(summary: dict) -> list[dict]:
    calib = summary.get("calibration")
    if isinstance(calib, pd.DataFrame):
        return calib.to_dict("records")
    return list(calib or [])


def format_report(summary: dict, title: str = "HASIL BACKTEST") -> str:
    s, cfg, out = summary, summary.get("config", {}), []
    out.append(f"=== {title} (out-of-sample, walk-forward) ===")
    model = f"Model: {s.get('model', '?')}"
    if s.get("horizon_hours"):
        model += f" | snapshot {s['horizon_hours']:g} jam sebelum endDate"
    out.append(model)
    if not s["n_eval"]:
        out.append("Tidak ada data uji: datanya terlalu sedikit atau semua masih di periode warm-up.")
        out.append(f"\nVERDICT: {s['verdict']}")
        return "\n".join(out)
    out.append(f"Pasar diuji: {s['n_eval']} | periode {fmt_date(s['period_start'])} s/d {fmt_date(s['period_end'])}")

    lo, hi = s["brier_diff_ci"]
    out += [
        "",
        "-- Akurasi probabilitas (makin kecil makin baik) --",
        f"Brier harga pasar : {s['brier_market']:.4f}",
        f"Brier model       : {s['brier_model']:.4f}   selisih {fmt_signed(s['brier_diff'])} "
        f"(CI 95%: {fmt_signed(lo)} s/d {fmt_signed(hi)})",
        f"Log loss pasar / model: {s['logloss_market']:.4f} / {s['logloss_model']:.4f}",
        "",
        "-- Kalibrasi per rentang harga pasar: harga vs model vs kejadian nyata --",
        f"{'Harga':>8} {'n':>6} {'pasar':>8} {'model':>8} {'nyata':>8}",
    ]
    for row in _calibration_rows(s):
        if row["n"]:
            out.append(f"{row['bin']:>8} {row['n']:>6} {fmt_pct(row['mean_market']):>8} "
                       f"{fmt_pct(row['mean_model']):>8} {fmt_pct(row['hit_rate']):>8}")

    out += [
        "",
        "-- Simulasi trading --",
        f"Aturan: {cfg.get('kelly_fraction', 0):g} x Kelly, maks {cfg.get('max_position', 0):.0%} modal per posisi, "
        f"maks {cfg.get('max_exposure', 0):.0%} terkunci, slippage {cfg.get('slippage', 0) * 100:.1f}c, "
        f"margin {cfg.get('safety_margin', 0) * 100:.1f}c",
        f"Fee taker (rumus resmi rate x (p(1-p))^eksponen): jadwal resmi pasar di "
        f"{s.get('fee_official_rows', 0)} snapshot, cadangan (rate {cfg.get('fee_default', 0):g}, "
        f"eksponen {cfg.get('fee_exponent', 1):g}) di {s.get('fee_default_rows', 0)} snapshot",
    ]
    if not s["n_trades"]:
        out.append("Tidak ada peluang yang lolos syarat edge (fee + slippage + margin).")
    else:
        rlo, rhi = s["roi_ci"]
        out += [
            f"Jumlah trade: {s['n_trades']} (YES {s['n_yes']}, NO {s['n_no']}) | menang {fmt_pct(s['win_rate'])}",
            f"Modal: ${s['bankroll']:,.2f} -> ${s['final_equity']:,.2f} ({fmt_pct(s['return_pct'], True)}) | "
            f"max drawdown {fmt_pct(s['max_drawdown'])}",
            f"Profit per $1 yang dipertaruhkan: {fmt_pct(s['roi'], True, 2)} "
            f"(CI 95%: {fmt_pct(rlo, True, 2)} s/d {fmt_pct(rhi, True, 2)})",
            f"Profit nyata vs harapan model: ${s['total_profit']:,.2f} vs ${s['expected_profit']:,.2f}",
        ]
    out += ["", f"VERDICT: {s['verdict']}"]
    out += [f"  - {reason}" for reason in s["verdict_reasons"]]
    if s["verdict"] == "LULUS":
        out.append("  Langkah berikutnya: paper trading beberapa minggu sebelum memakai uang sungguhan.")
    return "\n".join(out)


def brief(name: str, summary: dict) -> dict:
    """The few numbers the results list and dashboard show for one run."""
    return {
        "name": name,
        "model": summary.get("model"),
        "horizon_hours": summary.get("horizon_hours"),
        "n_eval": summary.get("n_eval", 0),
        "n_trades": summary.get("n_trades", 0),
        "roi": summary.get("roi"),
        "roi_ci": list(summary.get("roi_ci", [math.nan, math.nan])),
        "brier_diff": summary.get("brier_diff"),
        "brier_diff_ci": list(summary.get("brier_diff_ci", [math.nan, math.nan])),
        "verdict": summary.get("verdict", "?"),
    }


def save_outputs(result: BacktestResult, report_text: str, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    result.predictions.to_csv(out / "predictions.csv", index=False)
    result.trades.to_csv(out / "trades.csv", index=False)
    result.equity.to_csv(out / "equity.csv", index=False)
    (out / "laporan.txt").write_text(report_text + "\n", encoding="utf-8")
    plain = {k: (v.to_dict("records") if isinstance(v, pd.DataFrame) else v) for k, v in result.summary.items()}
    (out / "ringkasan.json").write_text(json.dumps(plain, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def load_result(folder: str | Path) -> tuple[dict, pd.DataFrame | None]:
    """Read back what save_outputs wrote: (summary, equity curve or None)."""
    folder = Path(folder)
    summary = json.loads((folder / "ringkasan.json").read_text(encoding="utf-8"))
    if isinstance(summary.get("calibration"), list):
        summary["calibration"] = pd.DataFrame(summary["calibration"])
    equity_path = folder / "equity.csv"
    equity = pd.read_csv(equity_path) if equity_path.exists() else None
    return summary, equity
