"""Command line: python -m probbot <fetch|snapshots|backtest|demo> ..."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .backtest import BacktestConfig, run_backtest
from .data import ID_DTYPES, build_snapshots, load_snapshots
from .edge import CostModel
from .fees import FeeSchedule
from .models import RecalibrationModel, make_model
from .report import format_report, save_outputs
from .synthetic import make_synthetic

SYNTHETIC_BANNER = (
    "!!! DATA SINTETIS: hanya untuk menguji mesin backtest. "
    "Hasil di bawah BUKAN bukti bahwa strategi ini menguntungkan di pasar nyata. !!!"
)


def cmd_fetch(args) -> int:
    from .polymarket import run_fetch  # imported here so other commands work without network libs

    run_fetch(args.out, args.since, args.until, min_volume=args.min_volume, max_markets=args.max_markets,
              min_duration_hours=args.min_duration_hours, lookback_days=args.lookback_days,
              fidelity=args.fidelity)
    return 0


def cmd_snapshots(args) -> int:
    data = Path(args.data)
    markets = pd.read_csv(data / "markets.csv", dtype=ID_DTYPES)
    prices = pd.read_csv(data / "prices.csv", dtype=ID_DTYPES)
    snaps, skips = build_snapshots(markets, prices, args.horizon_hours, args.max_staleness_hours)
    out = Path(args.out) if args.out else data / f"snapshots_{args.horizon_hours:g}h.csv"
    snaps.to_csv(out, index=False)
    print(f"{len(snaps)} snapshot ({args.horizon_hours:g} jam sebelum endDate) disimpan ke {out}")
    for reason, count in skips.most_common():
        print(f"  dilewati ({reason}): {count}")
    return 0


def build_config(args) -> BacktestConfig:
    return BacktestConfig(
        costs=CostModel(slippage=args.slippage, safety_margin=args.margin),
        fees=FeeSchedule.from_json(args.fees) if args.fees else FeeSchedule(),
        kelly_fraction=args.kelly, max_position=args.max_position, max_exposure=args.max_exposure,
        bankroll=args.bankroll, fold_days=args.fold_days, warmup_days=args.warmup_days,
        resolution_lag_hours=args.resolution_lag_hours, min_trades=args.min_trades,
    )


def cmd_backtest(args) -> int:
    snaps = load_snapshots(args.snapshots)
    if args.min_volume:
        snaps = snaps[snaps["volume"].fillna(0) >= args.min_volume].reset_index(drop=True)
    cfg = build_config(args)
    result = run_backtest(snaps, make_model(args.model), cfg)
    text = format_report(result.summary, cfg)
    print(text)
    out = save_outputs(result, text, args.out)
    print(f"\nFile hasil disimpan di {out}/ (laporan.txt, trades.csv, predictions.csv, equity.csv, ringkasan.json)")
    return 0


def cmd_demo(args) -> int:
    cfg = BacktestConfig(n_boot=500)
    scenarios = (
        ("SKENARIO A: harga sengaja dibuat sangat bias (longshot kemahalan)", 0.7),
        ("SKENARIO B: bias harga kecil, habis dimakan fee + slippage + margin", 0.9),
        ("SKENARIO C: harga terkalibrasi sempurna (tidak ada edge)", 1.0),
    )
    print(SYNTHETIC_BANNER)
    for title, bias in scenarios:
        snaps = make_synthetic(n=args.n, bias=bias, seed=args.seed)
        result = run_backtest(snaps, RecalibrationModel(), cfg)
        print()
        print(format_report(result.summary, cfg, title=title))
    print()
    print(SYNTHETIC_BANNER)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m probbot",
        description="Riset & backtest bot model probabilitas. Hanya membaca data, tidak pernah mengirim order.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    f = sub.add_parser("fetch", help="unduh pasar yang sudah resolve + riwayat harganya (API publik Polymarket)")
    f.add_argument("--since", required=True, help="tanggal akhir pasar paling awal, YYYY-MM-DD")
    f.add_argument("--until", required=True, help="tanggal akhir pasar paling akhir, YYYY-MM-DD")
    f.add_argument("--out", default="data", help="folder output (default: data)")
    f.add_argument("--min-volume", type=float, default=10_000, help="volume minimal per pasar, USD (default: 10000)")
    f.add_argument("--max-markets", type=int, default=3000, help="jumlah pasar maksimal (default: 3000)")
    f.add_argument("--min-duration-hours", type=float, default=48,
                   help="buang pasar yang lebih pendek dari ini, mis. crypto 5/15 menit (default: 48)")
    f.add_argument("--lookback-days", type=float, default=10,
                   help="berapa hari riwayat harga sebelum endDate yang diunduh (default: 10)")
    f.add_argument("--fidelity", type=int, default=60, help="resolusi riwayat harga dalam menit (default: 60)")
    f.set_defaults(func=cmd_fetch)

    s = sub.add_parser("snapshots", help="buat dataset: harga tiap pasar X jam sebelum endDate")
    s.add_argument("--data", default="data", help="folder berisi markets.csv dan prices.csv")
    s.add_argument("--horizon-hours", type=float, default=24, help="berapa jam sebelum endDate (default: 24)")
    s.add_argument("--max-staleness-hours", type=float, default=12,
                   help="harga terakhir paling lama berapa jam sebelum snapshot (default: 12)")
    s.add_argument("--out", default=None, help="file output (default: <data>/snapshots_<h>h.csv)")
    s.set_defaults(func=cmd_snapshots)

    b = sub.add_parser("backtest", help="uji model secara walk-forward dan simulasikan trading")
    b.add_argument("--snapshots", required=True, help="file CSV snapshot")
    b.add_argument("--model", default="recalib", help="market | recalib | binned | column:<nama_kolom> (default: recalib)")
    b.add_argument("--fees", default=None, help="file JSON koefisien fee per kategori (lihat fees.example.json)")
    b.add_argument("--slippage", type=float, default=0.01, help="biaya spread/slippage per share (default: 0.01 = 1c)")
    b.add_argument("--margin", type=float, default=0.02, help="cadangan aman: edge minimal setelah biaya (default: 0.02)")
    b.add_argument("--kelly", type=float, default=0.25, help="pecahan Kelly (default: 0.25)")
    b.add_argument("--max-position", type=float, default=0.05, help="maks porsi modal per posisi (default: 0.05)")
    b.add_argument("--max-exposure", type=float, default=0.5, help="maks porsi modal terkunci (default: 0.5)")
    b.add_argument("--bankroll", type=float, default=1000, help="modal awal simulasi, USD (default: 1000)")
    b.add_argument("--fold-days", type=float, default=30, help="panjang tiap fold walk-forward, hari (default: 30)")
    b.add_argument("--warmup-days", type=float, default=90, help="periode awal yang hanya dipakai latihan (default: 90)")
    b.add_argument("--resolution-lag-hours", type=float, default=48,
                   help="jeda dari pasar tutup sampai hasil resmi/dana cair (default: 48)")
    b.add_argument("--min-volume", type=float, default=0, help="saring snapshot dengan volume di bawah ini")
    b.add_argument("--min-trades", type=int, default=100, help="trade minimal agar verdict bisa LULUS (default: 100)")
    b.add_argument("--out", default="results", help="folder hasil (default: results)")
    b.set_defaults(func=cmd_backtest)

    d = sub.add_parser("demo", help="uji mesin backtest dengan data SINTETIS (bukan bukti strategi)")
    d.add_argument("--n", type=int, default=6000, help="jumlah pasar sintetis (default: 6000)")
    d.add_argument("--seed", type=int, default=0)
    d.set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
