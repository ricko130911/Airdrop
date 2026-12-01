"""CLI: python -m pmbot {collect,train,backtest,paper,report}"""

from __future__ import annotations

import argparse
import logging
import statistics as st
import sys
import threading
import time
from datetime import datetime, timezone

from pmtracker.prices import SYMBOLS
from pmtracker.signals import stop_on_signals
from pmtracker.store import Store

from .backtest import BacktestConfig, run as run_backtest
from .data import closed_markets, collect, ensure_schema, market_trades
from .live import LiveBot
from .report import export, restore, snapshot
from .web import make_server
from .model import LeadModel, SpotSeries, build_dataset, train
from .strategy import RiskConfig, StrategyConfig

log = logging.getLogger("pmbot")


def day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


# Limits not given on the command line scale with the bankroll (modal).
SCALE = {"max_order": 0.05, "max_market": 0.10, "daily_loss": 0.20, "max_exposure": 0.30}


def limit(args, name: str) -> float:
    value = getattr(args, name)
    return value if value is not None else round(SCALE[name] * args.bankroll, 2)


def strategy_from(args) -> StrategyConfig:
    return StrategyConfig(min_seconds_left=args.min_left, max_seconds_left=args.max_left, min_move_bps=args.min_move,
                          min_edge=args.min_edge / 100, quantile=args.quantile, kelly_fraction=args.kelly,
                          max_stake_per_order=limit(args, "max_order"), max_stake_per_market=limit(args, "max_market"),
                          min_price=args.min_price / 100, max_price=args.max_price / 100)


def risk_from(args) -> RiskConfig:
    return RiskConfig(bankroll=args.bankroll, daily_loss_limit=limit(args, "daily_loss"),
                      max_open_exposure=limit(args, "max_exposure"))


def describe_limits(args) -> str:
    return (f"modal ${args.bankroll:,.2f} | maks ${limit(args, 'max_order'):,.2f}/order, "
            f"${limit(args, 'max_market'):,.2f}/pasar | batas rugi harian ${limit(args, 'daily_loss'):,.2f} | "
            f"eksposur maks ${limit(args, 'max_exposure'):,.2f}")


def load_markets(store, args, since=None, until=None):
    rows = closed_markets(store, args.asset, args.window * 60, since or 0, until)
    if not rows:
        raise SystemExit("Belum ada data pasar. Jalankan dulu: python -m pmbot collect --days 5")
    return rows


def spot_for(store, args, markets) -> SpotSeries:
    prices = store.prices(SYMBOLS[args.asset], markets[0]["start"] - 600, markets[-1]["start"] + args.window * 60)
    if not prices:
        raise SystemExit("Belum ada data harga spot. Jalankan dulu: python -m pmbot collect")
    return SpotSeries(prices)


def print_model(model: LeadModel) -> None:
    meta = model.meta
    print(f"Model: {meta.get('samples', 0):,} sampel dari {meta.get('markets', 0):,} pasar "
          f"({meta.get('from', '?')} → {meta.get('to', '?')} UTC), log-loss uji silang {meta.get('oof_logloss', 0):.4f}")
    a, b = model.coef
    print(f"  P(sisi unggul menang) = sigmoid({a:+.3f} {b:+.3f} × z),  z = gerak / √(σ²·sisa + basis²)")
    print(f"  Noise basis Binance↔Chainlink terpilih: {meta.get('basis_bps', 0)} bp "
          f"(log-loss per kandidat: {meta.get('basis_scores', {})})")
    print("  Kalibrasi (prediksi uji silang vs kenyataan, batas bawah Wilson 95% per pasar):")
    print(f"  {'Prediksi':<14}{'Pasar':>7}{'Sampel':>9}{'Rata pred':>11}{'Menang':>9}{'Batas bawah':>13}")
    for b_ in model.bins:
        if b_["samples"]:
            flag = "" if b_["markets"] >= 30 else "  (terlalu sedikit, tidak dipakai)"
            print(f"  {b_['lo']*100:5.1f}-{min(b_['hi'], 1)*100:5.1f}%{b_['markets']:>7}{b_['samples']:>9,}"
                  f"{b_['pred']*100:>10.2f}%{b_['win_rate']*100:>8.2f}%{b_['lower']*100:>12.2f}%{flag}")


def train_on(store, args, markets) -> LeadModel:
    spot = spot_for(store, args, markets)
    model = train(build_dataset(markets, spot, step=args.step, max_left=args.train_max_left), n_boot=args.boot)
    model.meta.update({"from": day(markets[0]["start"]), "to": day(markets[-1]["start"]),
                       "asset": args.asset, "window": args.window})
    return model


def cmd_collect(args, store):
    stats = collect(store, args.asset, args.window, args.days, trades=not args.no_trades, workers=args.workers)
    print(f"Selesai: {stats}")


def cmd_train(args, store):
    since = int(time.time() - args.days * 86400) if args.days else None
    markets = load_markets(store, args, since)
    model = train_on(store, args, markets)
    model.save(args.model)
    print_model(model)
    print(f"Model disimpan ke {args.model}")


def cmd_backtest(args, store):
    markets = load_markets(store, args)
    if args.holdout_days:  # keep the most recent days untouched (final test set)
        cut = markets[-1]["start"] - int(args.holdout_days * 86400)
        markets = [m for m in markets if m["start"] < cut]
    split = markets[-1]["start"] - int(args.test_days * 86400)
    train_set = [m for m in markets if m["start"] < split]
    test_set = [m for m in markets if m["start"] >= split]
    if len(train_set) < 100 or not test_set:
        raise SystemExit(f"Data kurang: {len(train_set)} pasar latih, {len(test_set)} pasar uji.")
    print(f"Latih: {len(train_set)} pasar ({day(train_set[0]['start'])} → {day(train_set[-1]['start'])})")
    print(f"Uji  : {len(test_set)} pasar ({day(test_set[0]['start'])} → {day(test_set[-1]['start'])}) "
          "— model TIDAK melihat data ini saat dilatih")
    model = train_on(store, args, train_set)
    print_model(model)
    spot = spot_for(store, args, markets)
    cache = {}

    def trades_of(cid):
        if cid not in cache:
            cache[cid] = [tuple(r) for r in market_trades(store, cid)]
        return cache[cid]

    res = run_backtest(test_set, trades_of, spot, model, strategy_from(args), risk_from(args),
                       BacktestConfig(slippage=args.slippage / 100))
    print_backtest(res, args.bankroll)


def print_backtest(res, bankroll: float) -> None:
    print(f"\nHasil backtest ({res.markets_seen} pasar dengan data lengkap):")
    if not res.fills:
        print("  Tidak ada trade: tidak ada kesempatan yang lolos syarat edge minimum.")
    else:
        mp = res.market_pnls
        wins = [f for f in res.fills if f.won]
        print(f"  Trade      : {len(res.fills)} order di {res.markets_traded} pasar "
              f"({100 * res.markets_traded / max(1, res.markets_seen):.1f}% pasar)")
        print(f"  Menang     : {100 * len(wins) / len(res.fills):.2f}% order, "
              f"{100 * sum(v > 0 for v in mp.values()) / len(mp):.1f}% pasar")
        print(f"  Modal putar: ${res.cost:,.2f} | PnL ${res.pnl:+,.2f} | ROI per modal {100 * res.pnl / res.cost:+.2f}%")
        print(f"  Ekuitas    : ${bankroll:,.2f} → ${res.equity[-1]:,.2f} | drawdown maks ${res.max_drawdown:,.2f}")
        print(f"  Harga rata : {st.mean(f.avg_price for f in res.fills) * 100:.2f}¢ | "
              f"p_low rata {st.mean(f.p_low for f in res.fills) * 100:.2f}% | "
              f"menang nyata {100 * len(wins) / len(res.fills):.2f}%")
        print(f"  Terbaik/terburuk per pasar: ${max(mp.values()):+,.2f} / ${min(mp.values()):+,.2f}")
        print("  Per rentang harga:")
        for lo, hi in ((0.5, 0.9), (0.9, 0.95), (0.95, 0.97), (0.97, 0.98), (0.98, 0.99), (0.99, 1.01)):
            sel = [f for f in res.fills if lo <= f.avg_price < hi]
            if sel:
                print(f"    {lo*100:.0f}-{min(hi, 1)*100:.0f}¢: {len(sel):>4} order, menang "
                      f"{100 * sum(f.won for f in sel) / len(sel):6.2f}%, PnL ${sum(f.pnl for f in sel):+,.2f}")
    if res.skipped:
        print("  Alasan dilewati: " + ", ".join(f"{k} {v:,}" for k, v in res.skipped.most_common(5)))


def cmd_paper(args, store):
    try:
        model = LeadModel.load(args.model)
    except FileNotFoundError:
        raise SystemExit(f"Model {args.model} belum ada. Jalankan dulu: python -m pmbot train")
    bot = LiveBot(store, model, strategy_from(args), risk_from(args), args.asset, args.window,
                  idle_refresh=args.idle_refresh, quotes_every=args.quotes_every)
    log.info("Batas risiko: %s", describe_limits(args))
    with stop_on_signals():
        bot.run(minutes=args.minutes)
    cmd_report(args, store)


def cmd_report(args, store):
    snap = snapshot(store, "paper", getattr(args, "bankroll", 100.0))
    st_, m = snap["status"][0], snap["summary"][0]
    print(f"\nStatus bot: {st_['state']} (heartbeat {st_['heartbeat_age_sec']} detik lalu: {st_['reason']})")
    print(f"Paper trading: {m['orders']} order, {m['markets_settled']} pasar selesai, {m['open_positions']} terbuka")
    if m["markets_settled"]:
        ci = f", interval 90% ${m['ci90_low']:+,.2f}..${m['ci90_high']:+,.2f}" if m["ci90_low"] is not None else ""
        print(f"  Menang {m['markets_won']}/{m['markets_settled']} pasar | modal ${m['capital_turned']:,.2f} | "
              f"PnL ${m['pnl']:+,.2f} ({m['roi_pct']:+.2f}%){ci} | ekuitas ${m['equity']:,.2f}")
        for r in snap["markets"][-10:]:
            print(f"  {r['time']} {r['market']}: beli {r['bought']}, pemenang {r['winner']}, "
                  f"modal ${r['cost']:.2f}, PnL ${r['pnl']:+.2f}")


def cmd_export(args, store):
    counts = export(store, args.out, "paper", args.bankroll)
    print(f"Diekspor ke {args.out}: {counts}")


def cmd_restore(args, store):
    fills, sets = restore(store, args.dir)
    print(f"Dipulihkan: {fills} order, {sets} pasar selesai" if fills or sets
          else "Jurnal tidak kosong atau tidak ada data: tidak ada yang diubah.")


def cmd_serve(args, store):
    """Bot + website in one process: the bot thread owns its own SQLite connection."""
    try:
        model = LeadModel.load(args.model)
    except FileNotFoundError:
        raise SystemExit(f"Model {args.model} belum ada. Jalankan dulu: python -m pmbot train")
    stop = threading.Event()

    def bot_thread():
        bot_store = Store(args.db)
        ensure_schema(bot_store)
        try:
            LiveBot(bot_store, model, strategy_from(args), risk_from(args), args.asset, args.window,
                    idle_refresh=args.idle_refresh, quotes_every=args.quotes_every).run(stop=stop)
        finally:
            bot_store.close()

    threading.Thread(target=bot_thread, daemon=True, name="pmbot").start()
    server = make_server(args.db, args.host, args.port, "paper", args.bankroll, args.token, args.window)
    log.info("Batas risiko: %s", describe_limits(args))
    link = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}/"
    log.info("Dashboard: %s%s", link, f"?token={args.token}" if args.token else "")
    with stop_on_signals():
        server.serve_forever()
    stop.set()  # ordinary code, not a signal handler: no lock can be held twice
    server.server_close()
    log.info("Dihentikan.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pmbot", description="Bot Up/Down Polymarket terkalibrasi (paper trading)")
    ap.add_argument("--db", default="data/pmtracker.db")
    ap.add_argument("--model", default="data/model.json")
    ap.add_argument("--asset", default="btc", choices=sorted(SYMBOLS))
    ap.add_argument("--window", type=int, default=5, help="durasi pasar dalam menit (5 atau 15)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("collect", help="unduh riwayat pasar, harga spot dan trade")
    p.add_argument("--days", type=float, default=5)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-trades", action="store_true", help="lewati trade per pasar (tidak bisa backtest)")
    p.set_defaults(func=cmd_collect)

    def model_args(p):
        p.add_argument("--step", type=int, default=5, help="jarak sampel (detik) saat melatih")
        p.add_argument("--train-max-left", type=int, default=300)
        p.add_argument("--boot", type=int, default=200, help="jumlah bootstrap")

    def strategy_args(p):
        p.add_argument("--min-left", type=float, default=3, help="jangan beli jika sisa < N detik")
        p.add_argument("--max-left", type=float, default=120, help="jangan beli jika sisa > N detik")
        p.add_argument("--min-move", type=float, default=3, help="gerak minimum (bp) dari harga pembuka")
        p.add_argument("--min-edge", type=float, default=0.4, help="edge minimum per share (sen) setelah fee")
        p.add_argument("--quantile", type=float, default=0.10, help="kuantil bootstrap untuk p_low")
        p.add_argument("--kelly", type=float, default=0.25, help="pecahan Kelly")
        p.add_argument("--min-price", type=float, default=80, help="harga minimum (sen): hanya beli saat pasar juga yakin")
        p.add_argument("--max-price", type=float, default=99.5, help="harga maksimum (sen)")
        p.add_argument("--bankroll", type=float, default=100, help="modal simulasi dalam $ (default 100)")
        p.add_argument("--max-order", type=float, default=None, help="maks $ per order (default 5%% modal)")
        p.add_argument("--max-market", type=float, default=None, help="maks $ per pasar (default 10%% modal)")
        p.add_argument("--daily-loss", type=float, default=None, help="batas rugi harian $ (default 20%% modal)")
        p.add_argument("--max-exposure", type=float, default=None, help="maks $ posisi terbuka (default 30%% modal)")

    p = sub.add_parser("train", help="latih model peluang dari data yang terkumpul")
    p.add_argument("--days", type=float, default=None, help="hanya N hari terakhir")
    model_args(p)
    p.set_defaults(func=cmd_train)

    p = sub.add_parser("backtest", help="latih di data lama, uji di data terbaru")
    p.add_argument("--test-days", type=float, default=2)
    p.add_argument("--slippage", type=float, default=1, help="slippage (sen) di atas harga trade historis")
    p.add_argument("--holdout-days", type=float, default=0,
                   help="abaikan N hari terbaru (simpan untuk uji akhir; pakai saat memilih parameter)")
    model_args(p)
    strategy_args(p)
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("paper", help="jalankan bot live dengan uang simulasi")
    p.add_argument("--minutes", type=float, default=None, help="berhenti setelah N menit")
    p.add_argument("--idle-refresh", type=float, default=10, help="detik antar ambil harga BTC di luar jendela")
    p.add_argument("--quotes-every", type=float, default=0, help="detik antar ambil harga Up/Down (0 = mati)")
    strategy_args(p)
    p.set_defaults(func=cmd_paper)

    p = sub.add_parser("serve", help="jalankan bot + website dashboard")
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 agar bisa dibuka dari perangkat lain")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--token", default=None, help="wajibkan ?token=... di URL (disarankan jika host 0.0.0.0)")
    p.add_argument("--idle-refresh", type=float, default=2, help="detik antar ambil harga BTC di luar jendela")
    p.add_argument("--quotes-every", type=float, default=2, help="detik antar ambil harga Up/Down untuk panel live")
    strategy_args(p)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("report", help="ringkasan hasil paper trading")
    p.add_argument("--bankroll", type=float, default=100)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("export", help="tulis data dashboard (JSON) ke folder")
    p.add_argument("--out", default="data/export")
    p.add_argument("--bankroll", type=float, default=100)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("restore", help="isi jurnal kosong dari folder ekspor (setelah mesin di-reset)")
    p.add_argument("--dir", default="data/export")
    p.set_defaults(func=cmd_restore)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    store = Store(args.db)
    ensure_schema(store)
    try:
        args.func(args, store)
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
