"""CLI: python -m pmtracker <command>"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import signal
import sys
import threading
import time

from .analyze import fingerprint
from .api import ApiError, PolymarketAPI
from .prices import BinanceFeed
from .report import format_fingerprint, format_record, money, short, utc
from .store import ACTIVITY_COLS, Store
from .tracker import BoardSpec, Tracker, TrackerConfig

WALLET_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def resolve(arg: str, api: PolymarketAPI, store: Store) -> tuple[str, str | None]:
    """Name or wallet -> (wallet, name)."""
    if WALLET_RE.match(arg):
        row = store.db.execute("SELECT name FROM traders WHERE wallet=?", (arg.lower(),)).fetchone()
        return arg.lower(), row["name"] if row else None
    row = store.trader_by_name(arg)
    if row:
        return row["wallet"], row["name"]
    profiles = api.search_profiles(arg)
    exact = [p for p in profiles if (p.get("name") or "").lower() == arg.lower()]
    if exact:
        return exact[0]["proxyWallet"].lower(), exact[0]["name"]
    hint = ", ".join(f"{p.get('name')} ({p.get('proxyWallet')})" for p in profiles[:5]) or "tidak ada"
    raise SystemExit(f"Trader '{arg}' tidak ditemukan persis. Kandidat: {hint}")


def cmd_find(args, api, store):
    for p in api.search_profiles(args.query, args.limit):
        print(f"{p.get('name') or p.get('pseudonym'):<30} {p.get('proxyWallet')}")


def cmd_leaderboard(args, api, store):
    rows = api.leaderboard(args.period, args.by, args.category, args.limit)
    print(f"Leaderboard {args.category} / {args.period} / {args.by}")
    print(f"{'#':>4}  {'Trader':<28}{'PnL':>14}{'Volume':>16}  Wallet")
    for r in rows:
        print(f"{r['rank']:>4}  {(r.get('user_name') or '')[:27]:<28}{money(r['pnl'], True):>14}"
              f"{money(r['volume']):>16}  {r['user_id']}")
    if args.save:
        store.save_leaderboard(int(time.time()), args.period, args.category, args.by, rows)
        print(f"Tersimpan ke {args.db}")


def cmd_follow(args, api, store):
    for target in args.traders:
        wallet, name = resolve(target, api, store)
        store.add_trader(wallet, name, int(time.time()))
        print(f"Diikuti: {name or '?'} ({wallet})")


def cmd_unfollow(args, api, store):
    for target in args.traders:
        wallet, name = resolve(target, api, store)
        print(("Berhenti mengikuti: " if store.remove_trader(wallet) else "Tidak sedang diikuti: ") + (name or wallet))


def cmd_list(args, api, store):
    traders = store.traders()
    if not traders:
        print("Belum ada trader yang diikuti. Pakai: python -m pmtracker follow <nama atau wallet>")
        return
    print(f"{'Trader':<28}{'Wallet':<16}{'Sumber':<22}{'Baris':>10}  Data terakhir (UTC)")
    for t in traders:
        print(f"{(t['name'] or '?')[:27]:<28}{short(t['wallet']):<16}{t['source']:<22}"
              f"{store.activity_count(t['wallet']):>10,}  {utc(store.latest_activity_ts(t['wallet']))}")


def make_tracker(args, api, store) -> Tracker:
    boards = [BoardSpec(p, args.board_by, args.category) for p in args.boards.split(",")]
    cfg = TrackerConfig(boards=boards, board_size=args.board_size, follow_top=args.follow_top,
                        backfill_hours=args.backfill_hours, activity_interval=args.interval,
                        snapshot_interval=args.snapshot_every)
    return Tracker(api, store, cfg)


def cmd_sync(args, api, store):
    tracker = make_tracker(args, api, store)
    tracker.snapshot_all()
    added = tracker.sync_all()
    print(f"Snapshot leaderboard + statistik selesai, {added:,} baris aktivitas baru.")
    cmd_list(args, api, store)


def cmd_run(args, api, store):
    tracker = make_tracker(args, api, store)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    logging.getLogger("pmtracker").info(
        "Merekam %d trader setiap %ss, snapshot leaderboard setiap %ss. Ctrl+C untuk berhenti.",
        len(store.traders()), args.interval, args.snapshot_every)
    tracker.run(cycles=args.cycles, stop=stop)


def cmd_analyze(args, api, store):
    wallet, name = resolve(args.trader, api, store)
    since = int(time.time() - args.hours * 3600) if args.hours else None
    feed = None if args.no_spot else BinanceFeed(store)
    fp = fingerprint(store, wallet, since, None if args.no_resolve else api, int(time.time()), feed)
    if fp is None:
        raise SystemExit("Belum ada data trade untuk trader ini. Jalankan `follow` lalu `sync` dulu.")
    print(format_fingerprint(fp, name))


def cmd_record(args, api, store):
    wallet, name = resolve(args.trader, api, store)
    print(format_record(store, wallet, name, args.limit))


def cmd_export(args, api, store):
    wallet, name = resolve(args.trader, api, store)
    rows = store.activity(wallet)
    with open(args.out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(ACTIVITY_COLS)
        w.writerows([tuple(r[c] for c in ACTIVITY_COLS) for r in rows])
    print(f"{len(rows):,} baris {name or wallet} -> {args.out}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pmtracker", description="Perekam & analis trader leaderboard Polymarket")
    ap.add_argument("--db", default="data/pmtracker.db", help="file SQLite (default: data/pmtracker.db)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("find", help="cari trader berdasarkan nama")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("leaderboard", help="tampilkan leaderboard")
    p.add_argument("--period", default="DAY", choices=["DAY", "WEEK", "MONTH", "ALL"])
    p.add_argument("--by", default="PNL", choices=["PNL", "VOLUME"])
    p.add_argument("--category", default="OVERALL", help="OVERALL, CRYPTO, SPORTS, POLITICS, ...")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--save", action="store_true", help="simpan snapshot ke database")
    p.set_defaults(func=cmd_leaderboard)

    for name, func, helptext in (("follow", cmd_follow, "ikuti trader (nama atau wallet)"),
                                 ("unfollow", cmd_unfollow, "berhenti mengikuti trader")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("traders", nargs="+")
        p.set_defaults(func=func)

    sub.add_parser("list", help="daftar trader yang diikuti").set_defaults(func=cmd_list)

    for name, func, helptext in (("sync", cmd_sync, "satu kali: snapshot + ambil trade baru"),
                                 ("run", cmd_run, "rekam terus-menerus")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--interval", type=float, default=30, help="detik antar pengambilan trade")
        p.add_argument("--snapshot-every", type=float, default=900, help="detik antar snapshot leaderboard")
        p.add_argument("--boards", default="DAY,WEEK,MONTH,ALL", help="periode leaderboard yang direkam")
        p.add_argument("--board-by", default="PNL", choices=["PNL", "VOLUME"])
        p.add_argument("--category", default="OVERALL")
        p.add_argument("--board-size", type=int, default=100)
        p.add_argument("--follow-top", type=int, default=0, help="otomatis ikuti N teratas leaderboard pertama")
        p.add_argument("--backfill-hours", type=float, default=24, help="riwayat yang diambil saat pertama kali")
        p.add_argument("--cycles", type=int, default=None, help="berhenti setelah N siklus (untuk tes)")
        p.set_defaults(func=func)

    p = sub.add_parser("analyze", help="analisis pola trading (strategy fingerprint)")
    p.add_argument("trader")
    p.add_argument("--hours", type=float, default=None, help="hanya N jam terakhir")
    p.add_argument("--no-resolve", action="store_true", help="jangan tanya Gamma API siapa pemenang pasar")
    p.add_argument("--no-spot", action="store_true", help="lewati analisis harga spot Binance")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("record", help="rekam jejak PnL & ranking dari snapshot")
    p.add_argument("trader")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("export", help="ekspor semua trade ke CSV")
    p.add_argument("trader")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_export)

    args = ap.parse_args(argv)
    level = logging.DEBUG if args.verbose else logging.INFO if args.cmd in ("run", "sync") else logging.WARNING
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s")
    store = Store(args.db)
    try:
        args.func(args, PolymarketAPI(), store)
    except ApiError as exc:
        print(f"Gagal menghubungi Polymarket: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
