"""Perintah `sim` (btc5m-sim di VPS): riwayat & hasil taruhan SIMULASI semua market.

Dashboard hanya menampilkan uang asli, jadi riwayat simulasi dibaca langsung dari
``data/simulasi*/taruhan.csv``. Hanya membaca berkas: tidak menyentuh bot, API, atau uang asli.
Lebar baris dijaga <= 44 kolom supaya terbaca di Termux (HP).
"""

from __future__ import annotations

import csv
import glob
import os

from .ledger import DONE, OPEN, _parse_row, is_trial
from .rounds import tf_of
from .status import _clock, _money

# Patokan sebelum memakai uang asli: cukup banyak ronde, untung, dan menang di atas harga beli.
NEED_ROUNDS, NEED_ROI = 20, 0.05


def read_sim_bets(data_dir: str) -> list[dict]:
    """Semua taruhan simulasi (semua market), urut waktu beli. Baris rusak dilewati."""
    bets = []
    for path in sorted(glob.glob(os.path.join(data_dir, "simulasi*", "taruhan.csv"))):
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    bets.append(_parse_row(row))
                except (KeyError, TypeError, ValueError):
                    continue
    return sorted(bets, key=lambda b: (b["waktu"], b["id"]))


def by_round(bets: list[dict]) -> list[dict]:
    """Gabungkan taruhan di market & ronde yang sama menjadi SATU hasil (sama seperti rekor bot)."""
    rounds: dict[tuple, dict] = {}
    for b in bets:
        r = rounds.setdefault((b["aset"], b["durasi"], b["ronde_mulai_epoch"]),
                              {"aset": b["aset"], "durasi": b["durasi"], "waktu": b["waktu"], "sisi": b["sisi"],
                               "jumlah": 0.0, "bayar": 0.0, "pnl": 0.0, "terbuka": False, "uji": False})
        r["jumlah"] += b["jumlah"]
        r["bayar"] += b["untuk_dimenangkan"]
        r["pnl"] += b["pnl"] or 0.0
        r["terbuka"] = r["terbuka"] or b["status"] == OPEN
        r["uji"] = r["uji"] or is_trial(b)
    return list(rounds.values())


def totals(rounds: list[dict]) -> dict:
    done = [r for r in rounds if not r["terbuka"]]
    staked, paid = sum(r["jumlah"] for r in done), sum(r["bayar"] for r in done)
    pnl, wins = sum(r["pnl"] for r in done), sum(1 for r in done if r["pnl"] > 0)
    return {"rounds": len(done), "wins": wins, "losses": len(done) - wins, "open": len(rounds) - len(done),
            "pnl": round(pnl, 2), "roi": pnl / staked if staked else None,
            "win_rate": wins / len(done) if done else None, "price": staked / paid if paid else None}


def _block(title: str, t: dict) -> list[str]:
    lines = [title, f"  {t['rounds']} ronde: {t['wins']} menang / {t['losses']} kalah"
             + (f" (⏳{t['open']})" if t["open"] else "")]
    if t["rounds"]:
        lines += [f"  hasil {_money(t['pnl'], True)} · ROI {t['roi']:+.1%}",
                  f"  menang {t['win_rate']:.0%} · harga beli {t['price']:.0%}"]
    return lines


def format_sim(bets: list[dict], now: float, zone: int | None, hours: float = 24.0,
               main: tuple[str, ...] = ("BTC", "ETH"), rows: int = 30) -> str:
    since = now - hours * 3600 if hours > 0 else 0.0
    rounds = by_round([b for b in bets if b["waktu"] >= since and b["status"] in (*DONE, OPEN)])
    period = f"{hours:g} jam terakhir" if hours > 0 else "semua"
    lines = [f"🧪 SIMULASI (tanpa uang) · {period}", f"dibaca {_clock(now, zone, '%d-%m %H:%M')}", ""]
    if not rounds:
        return "\n".join(lines + ["Belum ada taruhan simulasi di periode ini."])
    mine = [r for r in rounds if r["aset"] in main]
    t = totals(mine)
    lines += _block(" + ".join(main) + " (calon uang asli)", t)
    ok = [t["rounds"] >= NEED_ROUNDS, (t["roi"] or 0.0) >= NEED_ROI,
          t["rounds"] > 0 and t["win_rate"] > t["price"]]
    lines += [f"  {'✓' if ok[0] else '✗'} minimal {NEED_ROUNDS} ronde",
              f"  {'✓' if ok[1] else '✗'} ROI minimal {NEED_ROI:+.0%}",
              f"  {'✓' if ok[2] else '✗'} menang % di atas harga beli"]
    others = [r for r in rounds if r["aset"] not in main]
    if others:
        lines += [""] + _block("Market lain", totals(others))
    lines += ["", "Per market (menang/kalah):"]
    markets: dict[tuple, list[dict]] = {}
    for r in rounds:
        markets.setdefault((r["aset"], r["durasi"]), []).append(r)
    rank = {a: i for i, a in enumerate(main)}
    for (asset, dur), group in sorted(markets.items(), key=lambda x: (rank.get(x[0][0], len(rank)), x[0])):
        g = totals(group)
        lines.append(f"  {asset + ' ' + tf_of(dur):<12} {g['wins']}/{g['losses']}  {_money(g['pnl'], True)}"
                     + (f"  ⏳{g['open']}" if g["open"] else ""))
    shown = rounds[::-1][:rows] if rows > 0 else rounds[::-1]
    lines += ["", f"Riwayat ({len(shown)} dari {len(rounds)}, terbaru di atas):"]
    for r in shown:
        res = "⏳ terbuka" if r["terbuka"] else f"{'✓' if r['pnl'] > 0 else '✗'} {_money(round(r['pnl'], 2), True)}"
        lines.append(f"{_clock(r['waktu'], zone, '%d-%m %H:%M')} {r['aset']} {tf_of(r['durasi'])} "
                     f"{'▲' if r['sisi'] == 'NAIK' else '▼'} ${r['jumlah']:.0f}@{r['jumlah'] / r['bayar']:.0%} {res}"
                     + (" uji" if r["uji"] else ""))
    return "\n".join(lines)
