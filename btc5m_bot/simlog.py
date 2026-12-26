"""Riwayat & hasil taruhan SIMULASI semua market: perintah `sim` (btc5m-sim) dan kartu di dashboard.

`btc5m-sim` membaca langsung ``data/simulasi*/taruhan.csv``; dashboard memakai pembukuan simulasi tiap
engine lewat ``sim_report`` yang sama. Tidak pernah mengubah catatan, API, atau uang asli.
Lebar baris teks dijaga <= 44 kolom supaya terbaca di Termux (HP).
"""

from __future__ import annotations

import csv
import glob
import os

from .ledger import CLOSED, OPEN, _parse_row, is_trial
from .routine import is_routine
from .rounds import tf_of
from .status import _clock, _money

# Patokan sebelum memakai uang asli: cukup banyak ronde, untung, dan menang di atas harga beli.
NEED_ROUNDS, NEED_ROI = 20, 0.05
MAIN = ("BTC", "ETH")            # calon uang asli; market lain diringkas terpisah


def read_sim_bets(data_dir: str) -> list[dict]:
    """Semua taruhan simulasi (semua market), urut waktu beli. Baris rusak dilewati."""
    return _read_bets(glob.glob(os.path.join(data_dir, "simulasi*", "taruhan.csv")))


def read_real_bets(data_dir: str) -> list[dict]:
    """Semua taruhan uang asli, urut waktu beli (hanya dibaca)."""
    return _read_bets(glob.glob(os.path.join(data_dir, "taruhan.csv")))


def _read_bets(paths: list[str]) -> list[dict]:
    bets = []
    for path in sorted(paths):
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
                               "jumlah": 0.0, "bayar": 0.0, "pnl": 0.0, "terbuka": False, "uji": False,
                               "rutin": is_routine(b)})
        r["jumlah"] += b["jumlah"]
        r["bayar"] += b["untuk_dimenangkan"]
        r["pnl"] = round(r["pnl"] + (b["pnl"] or 0.0), 2)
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


def sim_report(bets: list[dict], now: float, hours: float = 24.0, main: tuple[str, ...] = MAIN,
               rows: int = 30) -> dict:
    """Ringkasan simulasi untuk btc5m-sim dan dashboard (angka yang sama di keduanya).

    ``hours`` 0 = semua; ``rows`` 0 = semua riwayat. Riwayat urut terbaru di atas."""
    since = now - hours * 3600 if hours > 0 else 0.0
    rounds = by_round([b for b in bets if b["waktu"] >= since and b["status"] in (*CLOSED, OPEN)])
    # Mode Rutin (taruhan kecil hampir tiap ronde) dihitung sendiri: patokan di bawah untuk Edge scan.
    scan = [r for r in rounds if not r["rutin"]]
    mine, others = ([r for r in scan if (r["aset"] in main) is want] for want in (True, False))
    t = totals(mine)
    markets: dict[tuple, list[dict]] = {}
    for r in rounds:
        markets.setdefault((r["aset"], r["durasi"], r["rutin"]), []).append(r)
    rank = {a: i for i, a in enumerate(main)}
    order = sorted(markets, key=lambda k: (rank.get(k[0], len(rank)), k))
    newest = rounds[::-1]
    return {
        "hours": hours,
        "main": list(main),
        "total": t,
        "others": totals(others),
        "routine": totals([r for r in rounds if r["rutin"]]),
        "criteria": [
            {"text": f"minimal {NEED_ROUNDS} ronde", "ok": t["rounds"] >= NEED_ROUNDS},
            {"text": f"ROI minimal {NEED_ROI:+.0%}", "ok": (t["roi"] or 0.0) >= NEED_ROI},
            {"text": "menang % di atas harga beli", "ok": t["rounds"] > 0 and t["win_rate"] > t["price"]},
        ],
        "markets": [{"label": f"{a} {tf_of(d)}" + (" rutin" if rut else ""), **totals(markets[a, d, rut])}
                    for a, d, rut in order],
        "count": len(rounds),
        "rounds": newest[:rows] if rows > 0 else newest,
    }


def _block(title: str, t: dict) -> list[str]:
    lines = [title, f"  {t['rounds']} ronde: {t['wins']} menang / {t['losses']} kalah"
             + (f" (⏳{t['open']})" if t["open"] else "")]
    if t["rounds"]:
        lines += [f"  hasil {_money(t['pnl'], True)} · ROI {t['roi']:+.1%}",
                  f"  menang {t['win_rate']:.0%} · harga beli {t['price']:.0%}"]
    return lines


def format_sim(bets: list[dict], now: float, zone: int | None, hours: float = 24.0,
               main: tuple[str, ...] = MAIN, rows: int = 30) -> str:
    rep = sim_report(bets, now, hours, main, rows)
    period = f"{hours:g} jam terakhir" if hours > 0 else "semua"
    lines = [f"🧪 SIMULASI (tanpa uang) · {period}", f"dibaca {_clock(now, zone, '%d-%m %H:%M')}", ""]
    if not rep["count"]:
        return "\n".join(lines + ["Belum ada taruhan simulasi di periode ini."])
    if rep["routine"]["rounds"] or rep["routine"]["open"]:
        lines += _block("🔁 Mode Rutin (rinci: btc5m-rutin)", rep["routine"]) + [""]
    lines += _block(" + ".join(main) + " (calon uang asli)", rep["total"])
    lines += [f"  {'✓' if c['ok'] else '✗'} {c['text']}" for c in rep["criteria"]]
    if rep["others"]["rounds"] or rep["others"]["open"]:
        lines += [""] + _block("Market lain", rep["others"])
    lines += ["", "Per market (menang/kalah):"]
    for m in rep["markets"]:
        lines.append(f"  {m['label']:<12} {m['wins']}/{m['losses']}  {_money(m['pnl'], True)}"
                     + (f"  ⏳{m['open']}" if m["open"] else ""))
    lines += ["", f"Riwayat ({len(rep['rounds'])} dari {rep['count']}, terbaru di atas):"]
    for r in rep["rounds"]:
        res = "⏳ terbuka" if r["terbuka"] else f"{'✓' if r['pnl'] > 0 else '✗'} {_money(r['pnl'], True)}"
        lines.append(f"{_clock(r['waktu'], zone, '%d-%m %H:%M')} {r['aset']} {tf_of(r['durasi'])} "
                     f"{'▲' if r['sisi'] == 'NAIK' else '▼'} ${r['jumlah']:.0f}@{r['jumlah'] / r['bayar']:.0%} {res}"
                     + (" uji" if r["uji"] else " rutin" if r["rutin"] else ""))
    return "\n".join(lines)
