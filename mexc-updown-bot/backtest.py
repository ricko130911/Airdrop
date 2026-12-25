#!/usr/bin/env python3
"""Uji model dengan data BTC per detik yang asli.

    python backtest.py              uji 7 hari terakhir
    python backtest.py --hari 30    uji 30 hari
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

from updown import history, model

LEFT = (285, 240, 180, 120, 90, 60, 45, 30, 20)
FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "riwayat")


def rounds(paths, table=None, noise=model.SOURCE_NOISE):
    """Hasil untuk hari terakhir di `paths`: [(sisa, peluang_up, up_menang, spot_di_atas_target)]."""
    closes, minutes = {}, {}
    for path in paths:
        c, m = history.read(path)
        closes.update(c)
        minutes.update(m)
    day_start = max(closes) // 86400 * 86400
    rows = []
    for start in range(day_start, day_start + 86400 - model.ROUND + 1, model.ROUND):
        target, final = model.twap(closes, start), model.twap(closes, start + model.ROUND)
        if target is None or final is None:
            continue
        for left in LEFT:
            e = model.estimate(closes, minutes, start, start + model.ROUND - left, table, noise)
            if e:
                rows.append((left, e.p_up, final >= target, e.price >= target))
    return rows


def _job(args):
    return rounds(*args)


def collect(days: int, last: dt.date, table=None, noise=model.SOURCE_NOISE):
    paths = []
    for back in range(days, -1, -1):  # satu hari ekstra sebagai riwayat awal
        day = last - dt.timedelta(days=back)
        path = history.fetch(day, FOLDER)
        if path is None:
            print(f"  {day}: belum tersedia, dilewati")
        paths.append(path)
    jobs = [((a, b), table, noise) for a, b in zip(paths, paths[1:]) if a and b]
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Uji model Up/Down BTC 5 menit dengan data asli.")
    parser.add_argument("--hari", type=int, default=7, help="jumlah hari yang diuji (default 7)")
    parser.add_argument("--sampai", type=dt.date.fromisoformat, help="hari terakhir, format YYYY-MM-DD")
    parser.add_argument("--cocokkan", action="store_true", help="cari ulang tabel SCALE")
    args = parser.parse_args()
    # Arsip harian terbit beberapa jam setelah hari UTC berakhir.
    last = args.sampai or (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1, hours=4)).date()
    print(f"Data BTC/USDT per detik, {args.hari} hari sampai {last}")

    if args.cocokkan:
        best = {left: (math.inf, 1.0) for left in LEFT}
        for step in range(10, 29):  # 0,50 sampai 1,40
            value = step / 20
            rows = collect(args.hari, last, ((0, value), (300, value)), 0.0)
            for left in LEFT:
                best[left] = min(best[left], (log_loss([r for r in rows if r[0] == left]), value))
        print("SCALE =", tuple((left, best[left][1]) for left in sorted(LEFT)))
        return
    report(collect(args.hari, last))


if __name__ == "__main__":
    main()
