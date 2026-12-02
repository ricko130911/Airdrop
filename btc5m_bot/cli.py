"""Perintah baris: live, backtest, cek."""

from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import datetime

from .binance import BinanceError, BinanceRest
from .config import Settings
from .rounds import fmt_time, parse_zone, round_bounds


def _df(text: str) -> float:
    if text.lower() in ("inf", "normal"):
        return math.inf
    value = float(text)
    if value <= 2:
        raise argparse.ArgumentTypeError("df harus > 2 atau 'normal'")
    return value


def _prob(text: str) -> float:
    value = float(text.rstrip("%"))
    if value > 1:
        value /= 100.0
    if not 0.5 <= value < 1:
        raise argparse.ArgumentTypeError("peluang harus antara 0.5 dan 1 (mis. 0.97 atau 97)")
    return value


def _add_model_args(p: argparse.ArgumentParser) -> None:
    d = Settings()
    p.add_argument("--simbol", default=d.symbol, help="pasangan Binance (bawaan BTCUSDT)")
    p.add_argument("--min-prob", type=_prob, default=d.min_prob,
                   help=f"peluang minimal untuk tembak (bawaan {d.min_prob})")
    p.add_argument("--jendela", type=float, default=d.window_start,
                   help=f"mulai cari tembakan saat sisa <= detik ini (bawaan {d.window_start:g})")
    p.add_argument("--batas-akhir", type=float, default=d.window_end,
                   help=f"jangan tembak bila sisa < detik ini (bawaan {d.window_end:g})")
    p.add_argument("--df", type=_df, default=d.df,
                   help=f"ekor tebal Student-t, > 2; 'normal' = tanpa ekor tebal (bawaan {d.df:g})")
    p.add_argument("--fee", type=float, default=d.fee,
                   help="biaya dari kemenangan, mis. 0.02 untuk 2%% (bawaan 0)")
    p.add_argument("--margin", type=float, default=d.margin,
                   help=f"margin keamanan harga maksimal (bawaan {d.margin})")
    p.add_argument("--zona", default=None, help="zona waktu tampilan, mis. +7 untuk WIB (bawaan: zona sistem)")


def _settings(args: argparse.Namespace) -> Settings:
    if args.batas_akhir > args.jendela:
        raise SystemExit("--batas-akhir harus lebih kecil dari --jendela")
    return Settings(symbol=args.simbol.upper(), min_prob=args.min_prob, window_start=args.jendela,
                    window_end=args.batas_akhir, df=args.df, fee=args.fee, margin=args.margin)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m btc5m_bot",
        description="Bot sinyal market prediksi BTC Naik/Turun 5 menit (harga spot Binance).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    live = sub.add_parser("live", help="pantau ronde berjalan dan beri sinyal tembak")
    _add_model_args(live)
    live.add_argument("--rest", action="store_true", help="pakai REST polling saja (tanpa WebSocket)")
    live.add_argument("--telegram", action="store_true",
                      help="kirim sinyal ke Telegram (isi TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID)")
    live.add_argument("--tanpa-bunyi", action="store_true", help="matikan bunyi bel saat sinyal")
    live.add_argument("--jurnal", default="data/jurnal_sinyal.csv",
                      help="file CSV catatan sinyal & hasil ('' untuk mematikan)")
    live.add_argument("--ronde", type=int, default=None, help="berhenti setelah N ronde selesai")

    bt = sub.add_parser("backtest", help="uji model & strategi pada data historis Binance")
    _add_model_args(bt)
    bt.add_argument("--hari", type=float, default=3.0, help="lama data yang diuji (bawaan 3 hari)")
    bt.add_argument("--detik", default="60,30,20,10,5,3",
                    help="sisa detik untuk tabel kalibrasi (bawaan 60,30,20,10,5,3)")
    bt.add_argument("--cache", default="data/cache", help="folder cache data ('' untuk mematikan)")
    bt.add_argument("--simulasi", action="store_true", help="pakai data tiruan (tanpa internet)")

    cek = sub.add_parser("cek", help="tampilkan harga target & harga akhir sebuah ronde dari Binance")
    cek.add_argument("--simbol", default="BTCUSDT")
    cek.add_argument("--zona", default=None, help="zona waktu, mis. +7 untuk WIB")
    cek.add_argument("--mulai", default=None,
                     help="waktu mulai ronde, format 'YYYY-MM-DD HH:MM' (zona --zona); bawaan ronde sekarang")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    zone = parse_zone(args.zona)

    if args.cmd == "live":
        from .live import run_live
        from .notify import Notifier

        cfg = _settings(args)
        run_live(cfg, zone=zone, use_ws=not args.rest,
                 notifier=Notifier(bell=not args.tanpa_bunyi, telegram=args.telegram),
                 journal_path=args.jurnal or None, max_rounds=args.ronde)
        return 0

    if args.cmd == "backtest":
        from .backtest import run_backtest

        cfg = _settings(args)
        taus = tuple(int(x) for x in args.detik.split(",") if x.strip())
        run_backtest(cfg, days=args.hari, taus=taus, zone=zone, cache_dir=args.cache or None,
                     synthetic=args.simulasi)
        return 0

    if args.cmd == "cek":
        if args.mulai:
            naive = datetime.strptime(args.mulai, "%Y-%m-%d %H:%M")
            moment = naive.replace(tzinfo=zone) if zone else naive.astimezone()
            start, end = round_bounds(moment.timestamp())
        else:
            start, end = round_bounds(time.time())
        rest = BinanceRest()
        symbol = args.simbol.upper()
        try:
            strike = rest.strike_for_round(symbol, start)
            final = rest.final_for_round(symbol, end) if time.time() >= end + 1.5 else None
        except BinanceError as exc:
            print(f"Gagal mengambil data Binance: {exc}")
            return 1
        print(f"Ronde {fmt_time(start, zone, True)} - {fmt_time(end, zone)}")
        print(f"  Harga yang perlu dikalahkan : {strike:,.2f}" if strike else "  Harga target: belum ada")
        if final is not None and strike is not None:
            outcome = "NAIK" if final > strike else "TURUN" if final < strike else "SERI"
            print(f"  Harga akhir                 : {final:,.2f}  -> {outcome}")
        else:
            print("  Harga akhir                 : ronde belum selesai")
        return 0
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
