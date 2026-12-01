"""CLI: python -m omenx_arb {calc,table,simulate,live}"""

from __future__ import annotations

import argparse
import logging
import sys
from decimal import Decimal

from .arb import break_even_price_sum, plan_hedge
from .bot import BotConfig
from .exchange import OmenXLiveExchange
from .fees import OMENX_FEES, ONE, D
from .paper import PaperModelExchange, PaperOrderbookExchange
from .sim import simulate


def cents(p: Decimal) -> str:
    return f"{p * 100:.1f}¢"


def be_sum() -> str:
    return f"{break_even_price_sum(OMENX_FEES) * 100:.2f}¢"


def usd(x: Decimal) -> str:
    return f"-${-x:,.2f}" if x < 0 else f"${x:,.2f}"


def cmd_calc(args) -> int:
    up = D(args.up)
    down = D(args.down) if args.down is not None else ONE - up
    plan = plan_hedge(up, down, args.budget, OMENX_FEES, args.min_stake, args.max_stake)
    print(f"Harga : Up {cents(up)} + Down {cents(down)} = {cents(up + down)}")
    if plan is None:
        print("Tidak ada pembagian stake yang valid (cek budget / min-max stake).")
        return 1
    print(f"Hedge terbaik (budget {usd(D(args.budget))}, stake per order {usd(D(args.min_stake))}-{usd(D(args.max_stake))}):")
    print(f"  Up   : stake {usd(plan.up_stake):>9} -> diterima {usd(plan.payout_if_up):>9} jika UP menang")
    print(f"  Down : stake {usd(plan.down_stake):>9} -> diterima {usd(plan.payout_if_down):>9} jika DOWN menang")
    print(f"  Modal {usd(plan.cost)} | kembali minimal {usd(plan.guaranteed_payout)} | "
          f"profit terjamin {usd(plan.guaranteed_profit)} ({plan.roi * 100:+.2f}%)")
    if plan.profitable:
        print("Kesimpulan: ARBITRASE ADA - profit terjamin apa pun hasilnya.")
    else:
        print("Kesimpulan: RUGI PASTI - membeli dua sisi tidak menguntungkan.")
    print(f"Syarat untung (biaya OmenX, harga seimbang): Up + Down < {be_sum()}")
    return 0


def cmd_table(args) -> int:
    print("Hedge Up+Down di harga model OmenX (Up + Down = 100¢), budget", usd(D(args.budget)))
    print(f"{'Up':>7} {'Down':>7} {'Modal':>9} {'Kembali min':>12} {'Profit':>9} {'ROI':>8}")
    p = Decimal("0.40")
    while p <= Decimal("0.60"):
        plan = plan_hedge(p, ONE - p, args.budget, OMENX_FEES)
        if plan is None:
            print("Budget terlalu kecil untuk dua order minimal $2.")
            return 1
        print(f"{cents(p):>7} {cents(ONE - p):>7} {usd(plan.cost):>9} {usd(plan.guaranteed_payout):>12} "
              f"{usd(plan.guaranteed_profit):>9} {plan.roi * 100:>7.2f}%")
        p += Decimal("0.02")
    print(f"Semua baris negatif. Break-even butuh Up + Down < {be_sum()}.")
    return 0


def cmd_simulate(args) -> int:
    if args.venue == "omenx":
        exchange = PaperModelExchange(seed=args.seed)
    else:
        exchange = PaperOrderbookExchange(seed=args.seed, dislocation_prob=args.dislocation_prob)
    cfg = BotConfig(budget_per_trade=D(args.budget), require_profit=not args.naive)
    res = simulate(exchange, cfg, args.steps)
    s = res.stats
    mode = "NAIF (selalu beli dua sisi)" if args.naive else "AMAN (hanya profit terjamin)"
    print(f"Simulasi {exchange.name}, mode {mode}, {args.steps} langkah, seed {args.seed}")
    print(f"  Quote dipindai       : {s.quotes_seen}")
    print(f"  Peluang lolos filter : {s.opportunities}")
    print(f"  Hedge tereksekusi    : {s.hedged}  (ditolak {s.rejected}, satu kaki saja {s.unhedged})")
    print(f"  Modal terpakai       : {usd(s.capital_deployed)}")
    print(f"  Profit terjamin (rencana): {usd(s.expected_profit)}")
    print(f"  PnL terealisasi      : {usd(res.realized_pnl)}")
    if s.strike_mismatches:
        print(f"  Strike beda antar kaki: {s.strike_mismatches}x -> dua-duanya kalah {res.both_lost}x, "
              f"dua-duanya menang {res.both_won}x")
    if res.halted:
        print("  Bot BERHENTI: ada posisi satu kaki (tidak ter-hedge).")
    return 0


def cmd_live(args) -> int:
    try:
        OmenXLiveExchange()
    except NotImplementedError as exc:
        print(f"Live trading belum tersedia: {exc}", file=sys.stderr)
        return 2
    return 0  # pragma: no cover


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="omenx_arb", description="Bot arbitrase Up/Down (OmenX).")
    ap.add_argument("-v", "--verbose", action="store_true", help="log setiap trade")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("calc", help="hitung hedge Up+Down untuk satu pasang harga")
    c.add_argument("--up", required=True, help="harga Up, mis. 0.53")
    c.add_argument("--down", help="harga Down (default 1 - up, seperti di OmenX)")
    c.add_argument("--budget", default="100")
    c.add_argument("--min-stake", default="2")
    c.add_argument("--max-stake", default="50")
    c.set_defaults(func=cmd_calc)

    t = sub.add_parser("table", help="tabel rugi/untung hedge di seluruh rentang harga OmenX 40-60¢")
    t.add_argument("--budget", default="100")
    t.set_defaults(func=cmd_table)

    s = sub.add_parser("simulate", help="jalankan bot di exchange simulasi (paper)")
    s.add_argument("--venue", choices=["omenx", "orderbook"], default="omenx",
                   help="omenx = harga model (Up+Down=1); orderbook = venue hipotetis dengan dislokasi harga")
    s.add_argument("--steps", type=int, default=2000)
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--budget", default="100")
    s.add_argument("--naive", action="store_true", help="matikan filter profit (demo strategi naif)")
    s.add_argument("--dislocation-prob", type=float, default=0.03)
    s.set_defaults(func=cmd_simulate)

    sub.add_parser("live", help="trading sungguhan di OmenX (butuh API)").set_defaults(func=cmd_live)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.CRITICAL,
                        format="%(asctime)s %(levelname)s %(message)s")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
