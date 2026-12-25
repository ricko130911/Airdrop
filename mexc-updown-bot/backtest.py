#!/usr/bin/env python3
"""Uji model dengan data BTC per detik yang asli.

    python backtest.py              uji 7 hari terakhir
    python backtest.py --hari 30    uji 30 hari
    python backtest.py --sinyal     uji sinyal beli dan pembatalannya, detik demi detik
    python backtest.py --cocokkan   cari ulang tabel SCALE untuk updown/model.py

Yang diuji adalah ketepatan PELUANG, bukan keuntungan. Harga Up/Down MEXC di masa
lalu tidak tersedia, jadi laba tidak bisa dihitung dari sini.
"""
from __future__ import annotations

import argparse
import datetime as dt
import math
import os
from concurrent.futures import ProcessPoolExecutor

from updown import history, model, strategy
from updown.config import Config
from updown.engine import RETRY, TYPING

LEFT = (285, 240, 180, 120, 90, 60, 45, 30, 20)
HOLD = 30  # kira-kira lamanya orang mengetik order (detik)
FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "riwayat")


def load(paths):
    """Harga dan daftar (awal ronde, target, up_menang) untuk hari terakhir di `paths`."""
    closes, minutes, played = {}, {}, []
    for path in paths:
        c, m = history.read(path)
        closes.update(c)
        minutes.update(m)
    day_start = max(closes) // 86400 * 86400
    for start in range(day_start, day_start + 86400 - model.ROUND + 1, model.ROUND):
        target, final = model.twap(closes, start), model.twap(closes, start + model.ROUND)
        if target is not None and final is not None:
            played.append((start, target, final >= target))
    return closes, minutes, played


def rounds(paths, table=None, noise=model.SOURCE_NOISE):
    """[(sisa, peluang_up, up_menang, spot_di_atas_target)] pada beberapa sisa waktu."""
    closes, minutes, played = load(paths)
    rows = []
    for start, target, up in played:
        for left in LEFT:
            e = model.estimate(closes, minutes, start, start + model.ROUND - left, table, noise)
            if e:
                rows.append((left, e.p_up, up, e.price >= target))
    return rows


def signals(paths):
    """Semua sinyal dengan aturan yang sama seperti bot, satu daftar per ronde."""
    closes, minutes, played = load(paths)
    config, rows = Config(), []
    for start, _, up in played:
        order, begin, sent = None, model.ROUND - 1, []
        for left in range(model.ROUND - 1, config.sisa_min - 1, -1):
            e = model.estimate(closes, minutes, start, start + model.ROUND - left)
            if order:
                p = e.p_up if order.side == strategy.UP else 1 - e.p_up
                if not strategy.worth(order, p, config):
                    sent[-1]["batal"] = (begin - left, p)
                    order, begin = None, left - RETRY
                elif begin - left == HOLD:
                    sent[-1]["bertahan"] = p
            elif left >= config.sisa_min + TYPING and left <= begin and e and max(e.p_up, 1 - e.p_up) >= config.alarm / 100:
                order, begin = strategy.plan(e.p_up, config.modal, 0, config)[0], left
                sent.append({"p": order.p, "impas": order.price * strategy.fee(config),
                             "menang": (order.side == strategy.UP) == up})
        rows.append(sent)
    return rows


def _job(args):
    work, *rest = args
    return work(*rest)


def collect(days: int, last: dt.date, work=rounds, *extra):
    paths = []
    for back in range(days, -1, -1):  # satu hari ekstra sebagai riwayat awal
        day = last - dt.timedelta(days=back)
        path = history.fetch(day, FOLDER)
        if path is None:
            print(f"  {day}: belum tersedia, dilewati")
        paths.append(path)
    jobs = [(work, (a, b), *extra) for a, b in zip(paths, paths[1:]) if a and b]
    with ProcessPoolExecutor(min(os.cpu_count() or 1, 4)) as pool:
        return [row for part in pool.map(_job, jobs) for row in part]


def log_loss(rows) -> float:
    return -sum(math.log(min(max(p if up else 1 - p, 1e-4), 1)) for _, p, up, _ in rows) / len(rows)


def report(rows) -> None:
    print("\nKETEPATAN ARAH PER SISA WAKTU")
    print(" sisa   bot    tebak*  log-loss  ronde")
    for left in LEFT:
        part = [r for r in rows if r[0] == left]
        bot = sum((p >= 0.5) == up for _, p, up, _ in part) / len(part)
        naive = sum(spot == up for _, _, up, spot in part) / len(part)
        print(f" {left:>3}s  {bot:6.1%}  {naive:6.1%}   {log_loss(part):.3f}   {len(part):>5}")
    print(" *tebak = harga sekarang di atas target -> UP")

    print("\nKEJUJURAN PELUANG (sisi yang diunggulkan bot)")
    print(" peluang bot   menang nyata   sampel")
    edges = (0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 0.98, 1.0001)
    best = [(max(p, 1 - p), (p >= 0.5) == up) for _, p, up, _ in rows]
    for lo, hi in zip(edges, edges[1:]):
        part = [r for r in best if lo <= r[0] < hi]
        if part:
            said = sum(p for p, _ in part) / len(part)
            real = sum(win for _, win in part) / len(part)
            print(f"   {said:6.1%}        {real:6.1%}      {len(part):>5}")


def report_signals(rows) -> None:
    def line(label, part, said):
        average = lambda value: sum(map(value, part)) / len(part)
        print(f" {label:<30} {len(part):>6} {average(said):8.1%} {average(lambda r: r['menang']):7.1%} "
              f"{average(lambda r: r['impas']):7.1%}")

    sent = [r for part in rows for r in part]
    cancelled = [r for r in sent if "batal" in r]
    print(f"\nSINYAL BELI ({len(sent) / len(rows):.1f} sinyal dan {len(cancelled) / len(rows):.1f} pembatalan per ronde)")
    print(f" {'':<30} {'jumlah':>6} {'kata bot':>8} {'menang':>7} {'impas':>7}")
    line("saat dikirim", sent, lambda r: r["p"])
    line(f"masih berlaku setelah {HOLD} detik", [r for r in sent if "bertahan" in r], lambda r: r["bertahan"])
    line("saat dibatalkan", cancelled, lambda r: r["batal"][1])
    print(f" ronde dengan sinyal yang berlaku {HOLD} detik atau lebih: "
          f"{sum(any('bertahan' in r for r in part) for part in rows) / len(rows):.0%}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Uji model Up/Down BTC 5 menit dengan data asli.")
    parser.add_argument("--hari", type=int, default=7, help="jumlah hari yang diuji (default 7)")
    parser.add_argument("--sampai", type=dt.date.fromisoformat, help="hari terakhir, format YYYY-MM-DD")
    parser.add_argument("--sinyal", action="store_true", help="uji sinyal beli dan pembatalannya")
    parser.add_argument("--cocokkan", action="store_true", help="cari ulang tabel SCALE")
    args = parser.parse_args()
    # Arsip harian terbit beberapa jam setelah hari UTC berakhir.
    last = args.sampai or (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1, hours=4)).date()
    print(f"Data BTC/USDT per detik, {args.hari} hari sampai {last}")

    if args.cocokkan:
        best = {left: (math.inf, 1.0) for left in LEFT}
        for step in range(10, 29):  # 0,50 sampai 1,40
            value = step / 20
            rows = collect(args.hari, last, rounds, ((0, value), (300, value)), 0.0)
            for left in LEFT:
                best[left] = min(best[left], (log_loss([r for r in rows if r[0] == left]), value))
        print("SCALE =", tuple((left, best[left][1]) for left in sorted(LEFT)))
        return
    if args.sinyal:
        report_signals(collect(args.hari, last, signals))
    else:
        report(collect(args.hari, last))


if __name__ == "__main__":
    main()
