"""Command line. Without a command it opens the interactive menu.

    python -m probbot                 # menu
    python -m probbot cek|jalan|pantau|hasil|status|stop|update|demo|jadwal
    python -m probbot kejar [lihat|on|off|status|web|cek|log|laporan|reset]
    python -m probbot polybid [pantau|on|off|status|cek|log|reset]
    python -m probbot fetch|snapshots|backtest ...
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from rich.console import Console
from rich.text import Text

from . import app, kejar_cli, polybid_cli, runner, ui
from .backtest import BacktestConfig, run_backtest
from .data import ID_DTYPES, build_snapshots, load_snapshots
from .edge import CostModel
from .fees import FeeSchedule
from .models import make_model
from .report import format_report, save_outputs


def cmd_menu(args, console, base) -> int:
    return app.menu(console, base)


def cmd_demo(args, console, base) -> int:
    console.print(ui.banner())
    app.show_demo(console, full=args.lengkap, n=args.n, seed=args.seed)
    return 0


def cmd_fetch(args, console, base) -> int:
    from .polymarket import run_fetch

    run_fetch(args.out or base / "data", args.since, args.until, min_volume=args.min_volume,
              max_markets=args.max_markets, min_duration_hours=args.min_duration_hours,
              lookback_days=args.lookback_days, fidelity=args.fidelity)
    return 0


def cmd_snapshots(args, console, base) -> int:
    data = Path(args.data) if args.data else base / "data"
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


def cmd_backtest(args, console, base) -> int:
    snaps = load_snapshots(args.snapshots)
    if args.min_volume:
        snaps = snaps[snaps["volume"].fillna(0) >= args.min_volume].reset_index(drop=True)
    cfg = build_config(args)
    result = run_backtest(snaps, make_model(args.model), cfg)
    if args.out:
        out = Path(args.out)
    else:
        tag = Path(args.snapshots).stem.replace("snapshots_", "")
        out = base / "results" / f"{args.model.replace(':', '-')}_{tag}"
    save_outputs(result, format_report(result.summary), out)
    console.print(ui.render_report(result.summary, result.equity, width=console.width))
    console.print(Text(f"File hasil: {out}/ (laporan.txt, trades.csv, predictions.csv, equity.csv, ringkasan.json)",
                       style="dim"))
    return 0


def cmd_jalan(args, console, base) -> int:
    ok = app.start(console, base, args.since, args.until or app.yesterday(), max_markets=args.max_markets,
                   min_volume=args.min_volume, horizons=args.horizons, models=args.models,
                   watch_after=args.pantau)
    if ok and not args.pantau:
        console.print(Text("Pantau progres: probbot pantau", style="dim"))
    return 0 if ok else 1


def cmd_pipeline(args, console, base) -> int:
    try:
        runner.run_pipeline(base, args.since, args.until or app.yesterday(), horizons=args.horizons,
                            models=args.models, max_markets=args.max_markets, min_volume=args.min_volume,
                            fees=args.fees, synthetic=args.synthetic, log_path=args.log_path)
    except runner.PipelineStop as exc:
        print(exc)
        return 2
    return 0


def cmd_pantau(args, console, base) -> int:
    app.watch(console, base, forever=args.terus)
    return 0


def cmd_cek(args, console, base) -> int:
    return 0 if app.check(console, args.since, args.until, args.min_volume) else 1


def cmd_jadwal(args, console, base) -> int:
    return 0 if app.show_schedule(console, base, args.aksi, args.jam) else 1


def cmd_status(args, console, base) -> int:
    app.show_status(console, base)
    return 0


def cmd_hasil(args, console, base) -> int:
    app.show_results(console, base, name=args.nama)
    return 0


def cmd_stop(args, console, base) -> int:
    app.stop(console, base)
    return 0


def cmd_update(args, console, base) -> int:
    app.update(console, base)
    return 0


def _add_run_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--since", default=app.DEFAULT_SINCE, help=f"tanggal akhir pasar paling awal (default: {app.DEFAULT_SINCE})")
    p.add_argument("--until", default=None, help="tanggal akhir pasar paling akhir (default: kemarin)")
    p.add_argument("--max-markets", type=int, default=3000, help="jumlah pasar maksimal (default: 3000)")
    p.add_argument("--min-volume", type=float, default=10_000, help="volume minimal per pasar, USD (default: 10000)")
    p.add_argument("--horizons", type=float, nargs="+", default=[24.0, 72.0],
                   help="jam sebelum endDate untuk snapshot (default: 24 72)")
    p.add_argument("--models", nargs="+", default=["recalib", "binned"], help="model yang diuji (default: recalib binned)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="probbot",
        description="Riset & backtest bot model probabilitas. Hanya membaca data, tidak pernah mengirim order. "
                    "Tanpa perintah: buka menu.",
    )
    sub = parser.add_subparsers(dest="command", metavar="PERINTAH")

    sub.add_parser("menu", help="menu interaktif (default)").set_defaults(func=cmd_menu)

    p = sub.add_parser("jalan", help="unduh data + backtest semua model di latar belakang")
    _add_run_options(p)
    p.add_argument("--pantau", action="store_true", help="langsung buka pantauan live")
    p.set_defaults(func=cmd_jalan)

    p = sub.add_parser("pantau", help="pantau progres secara live")
    p.add_argument("--terus", action="store_true",
                   help="jangan pernah keluar: tunggu dan tampilkan riset berikutnya (untuk layar 24 jam)")
    p.set_defaults(func=cmd_pantau)

    p = sub.add_parser("cek", help="cek API Polymarket sungguhan sebelum riset (hanya membaca)")
    p.add_argument("--since", default=app.DEFAULT_SINCE, help=f"sama seperti 'jalan' (default: {app.DEFAULT_SINCE})")
    p.add_argument("--until", default=None, help="sama seperti 'jalan' (default: kemarin)")
    p.add_argument("--min-volume", type=float, default=10_000, help="sama seperti 'jalan' (default: 10000)")
    p.set_defaults(func=cmd_cek)

    p = sub.add_parser("jadwal", help="riset otomatis tiap hari di VPS (cron): on, off, status")
    p.add_argument("aksi", nargs="?", choices=["on", "off", "status"], default="status")
    p.add_argument("--jam", default=None, help="jam WIB untuk 'on', format JJ:MM (default: 03:00)")
    p.set_defaults(func=cmd_jadwal)
    sub.add_parser("status", help="ringkasan status proses").set_defaults(func=cmd_status)

    p = sub.add_parser("hasil", help="daftar hasil backtest, atau detail satu hasil")
    p.add_argument("nama", nargs="?", help="nama folder hasil, mis. recalib_24h")
    p.set_defaults(func=cmd_hasil)

    kejar_cli.add_parser(sub)
    polybid_cli.add_parser(sub)

    sub.add_parser("stop", help="hentikan proses latar belakang").set_defaults(func=cmd_stop)
    sub.add_parser("update", help="ambil versi terbaru dari GitHub").set_defaults(func=cmd_update)

    p = sub.add_parser("demo", help="uji mesin dengan data SINTETIS (bukan bukti strategi)")
    p.add_argument("--lengkap", action="store_true", help="tampilkan laporan lengkap tiap skenario")
    p.add_argument("--n", type=int, default=6000, help="jumlah pasar sintetis (default: 6000)")
    p.add_argument("--seed", type=int, default=0)
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("fetch", help="unduh pasar yang sudah resolve + riwayat harganya (API publik Polymarket)")
    p.add_argument("--since", required=True, help="tanggal akhir pasar paling awal, YYYY-MM-DD")
    p.add_argument("--until", required=True, help="tanggal akhir pasar paling akhir, YYYY-MM-DD")
    p.add_argument("--out", default=None, help="folder output (default: data/ di folder repo)")
    p.add_argument("--min-volume", type=float, default=10_000, help="volume minimal per pasar, USD (default: 10000)")
    p.add_argument("--max-markets", type=int, default=3000, help="jumlah pasar maksimal (default: 3000)")
    p.add_argument("--min-duration-hours", type=float, default=48,
                   help="buang pasar yang lebih pendek dari ini, mis. crypto 5/15 menit (default: 48)")
    p.add_argument("--lookback-days", type=float, default=10,
                   help="berapa hari riwayat harga sebelum endDate yang diunduh (default: 10)")
    p.add_argument("--fidelity", type=int, default=60, help="resolusi riwayat harga dalam menit (default: 60)")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("snapshots", help="buat dataset: harga tiap pasar X jam sebelum endDate")
    p.add_argument("--data", default=None, help="folder berisi markets.csv dan prices.csv (default: data/)")
    p.add_argument("--horizon-hours", type=float, default=24, help="berapa jam sebelum endDate (default: 24)")
    p.add_argument("--max-staleness-hours", type=float, default=12,
                   help="harga terakhir paling lama berapa jam sebelum snapshot (default: 12)")
    p.add_argument("--out", default=None, help="file output (default: <data>/snapshots_<h>h.csv)")
    p.set_defaults(func=cmd_snapshots)

    p = sub.add_parser("backtest", help="uji satu model secara walk-forward dan simulasikan trading")
    p.add_argument("--snapshots", required=True, help="file CSV snapshot")
    p.add_argument("--model", default="recalib", help="market | recalib | binned | column:<nama_kolom> (default: recalib)")
    p.add_argument("--fees", default=None, help="file JSON koefisien fee per kategori (lihat fees.example.json)")
    p.add_argument("--slippage", type=float, default=0.01, help="biaya spread/slippage per share (default: 0.01 = 1c)")
    p.add_argument("--margin", type=float, default=0.02, help="cadangan aman: edge minimal setelah biaya (default: 0.02)")
    p.add_argument("--kelly", type=float, default=0.25, help="pecahan Kelly (default: 0.25)")
    p.add_argument("--max-position", type=float, default=0.05, help="maks porsi modal per posisi (default: 0.05)")
    p.add_argument("--max-exposure", type=float, default=0.5, help="maks porsi modal terkunci (default: 0.5)")
    p.add_argument("--bankroll", type=float, default=1000, help="modal awal simulasi, USD (default: 1000)")
    p.add_argument("--fold-days", type=float, default=30, help="panjang tiap fold walk-forward, hari (default: 30)")
    p.add_argument("--warmup-days", type=float, default=90, help="periode awal yang hanya dipakai latihan (default: 90)")
    p.add_argument("--resolution-lag-hours", type=float, default=48,
                   help="jeda dari pasar tutup sampai hasil resmi/dana cair (default: 48)")
    p.add_argument("--min-volume", type=float, default=0, help="saring snapshot dengan volume di bawah ini")
    p.add_argument("--min-trades", type=int, default=100, help="trade minimal agar verdict bisa LULUS (default: 100)")
    p.add_argument("--out", default=None, help="folder hasil (default: results/<model>_<horizon>)")
    p.set_defaults(func=cmd_backtest)

    # Internal: what `jalan` starts in the background. Not listed in --help.
    p = sub.add_parser("pipeline")
    _add_run_options(p)
    p.add_argument("--fees", default=None)
    p.add_argument("--log-path", default=None)
    p.add_argument("--synthetic", action="store_true")
    p.set_defaults(func=cmd_pipeline)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    console = Console(highlight=False, emoji=False)
    func = getattr(args, "func", cmd_menu)
    try:
        return func(args, console, runner.home()) or 0
    except KeyboardInterrupt:
        console.print(Text("\nDibatalkan.", style="dim"))
        return 130


if __name__ == "__main__":
    sys.exit(main())
