"""Tampilan terminal, muat di layar HP (42 kolom)."""
import os
import sys
import time

from . import strategy as st
from .engine import day_start
from .learner import NAMES, Learner
from .store import Store

W = 42
C = {"r": "\033[31m", "g": "\033[32m", "y": "\033[33m", "c": "\033[36m",
     "b": "\033[1m", "d": "\033[2m", "0": "\033[0m"}


def paint(k, s):
    return f"{C[k]}{s}{C['0']}" if sys.stdout.isatty() else s


def usd(v):
    return paint("g" if v >= 0 else "r", f"{'+' if v >= 0 else '-'}${abs(v):.2f}")


def bar(p, w=20):
    n = round(p * w)
    return "█" * n + "░" * (w - n)


def render(cfg, db, now=None):
    now = now or time.time()
    out = []
    add = out.append
    v = db.get("view") or {}
    alive = now - v.get("ts", 0) < 60
    add(paint("b", "₿ KALSHI BTC 15 MENIT".ljust(W - 9))
        + paint("g" if alive else "r", "● AKTIF" if alive else "● MATI"))
    add("─" * W)
    if alive and v.get("strike"):
        left = max(0, int(v["close"] - now))
        add(f"Target  ${v['strike']:,.2f}   sisa {left // 60}:{left % 60:02d}")
        if v.get("spot"):
            d = v["spot"] - v["strike"]
            add(f"BRTI±   ${v['spot']:,.2f}   {d:+,.2f}")
        for name, key in (("Pasar", "market"), ("Model", "model"),
                          ("Bot", "bot")):
            if v.get(key) is not None:
                add(f"{name:<6}{bar(v[key])} UP {v[key]:.0%}")
        add(paint("d", v.get("note", "")))
    else:
        add("Menunggu pasar / data...")
    add("─" * W)
    ok, why = st.gate(db.returns(), cfg)
    modes = ("live", "paper") if cfg.mode == "live" else ("paper",)
    for mode in modes:
        n, w = db.q("SELECT COUNT(*),COALESCE(SUM(pnl>0),0) FROM trades WHERE "
                    "mode=? AND count>0 AND pnl IS NOT NULL", mode)[0]
        add(paint("c", "UANG ASLI" if mode == "live" else "SIMULASI"))
        add(f"  Hari ini {usd(db.total(mode, day_start(now)))}"
            f"   Total {usd(db.total(mode))}")
        add(f"  Transaksi {n}, menang {w / n if n else 0:.0%}")
    add("Gerbang uang asli: " + paint("g" if ok else "y",
                                      "TERBUKA" if ok else "TERTUTUP"))
    add(paint("d", "  " + why))
    add("─" * W)
    rows = db.q("SELECT ll_market m, ll_bot b FROM markets WHERE ll_bot IS NOT "
                "NULL ORDER BY close_ts DESC LIMIT 500")
    L = Learner(db.get("learner"))
    add(paint("c", "KECERDASAN") + f"  {L.n} pasar dipelajari")
    if rows:
        diff = [r["m"] - r["b"] for r in rows]
        t = st.tstat(diff)
        verdict = ("lebih pintar dari pasar" if t > 2 else
                   "kalah dari pasar" if t < -2 else "setara pasar")
        add(f"  {len(rows)} pasar terakhir: {verdict}")
        add(paint("d", f"  selisih {sum(diff) / len(diff):+.4f} (t={t:.1f})"))
    add(paint("d", "  " + "  ".join(f"{n[:5]} {w:+.2f}" for n, w in
                                    list(zip(NAMES, L.w))[:3])))
    last = db.q("SELECT * FROM trades WHERE count>0 ORDER BY ts DESC LIMIT 5")
    if last:
        add("─" * W)
    for r in last:
        res = usd(r["pnl"]) if r["pnl"] is not None else "terbuka"
        add(f"{time.strftime('%d/%m %H:%M', time.localtime(r['ts']))} "
            f"{'UP  ' if r['side'] == 'yes' else 'DOWN'} {r['count']:.0f}x"
            f"{r['price'] * 100:.0f}¢ {'$' if r['mode'] == 'live' else 's'} {res}")
    return "\n".join(out)


def show(cfg, watch=False):
    db = Store(f"{cfg.data_dir}/kbot.db")
    while True:
        text = render(cfg, db)
        if watch:
            os.system("clear")
        print(text)
        if not watch:
            return
        print(paint("d", "Ctrl+C untuk keluar (bot tetap jalan)"))
        time.sleep(2)
