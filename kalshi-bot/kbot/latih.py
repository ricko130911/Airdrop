"""Unduh riwayat Kalshi + Binance, lalu uji otak bot dengan jujur.

Setiap pasar ditebak DULU sebelum hasilnya dipelajari, jadi angka laporan
bukan hasil mencontek. Unduhan bisa dilanjutkan kalau terputus. Bot yang
sedang jalan tidak terpengaruh; hasilnya disimpan di latihan.json. Berkas
seed.json di repo dibuat dengan cara yang sama, tapi harga acuannya harga resmi
Kalshi per detik. `edition` di berkas itu naik setiap isinya diganti.
"""
import json
import math
import os
import time

import requests

from . import strategy as st
from .feed import BIN, flow
from .kalshi import Book, Kalshi, KalshiError
from .learner import Learner, Score, features
from .model import Vol, clamp, eff_seconds, fair_prob, logloss

GROUP = 25


def save(path, data):
    with open(path + ".tmp", "w") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


def patient(fn, *a):
    """Ulangi pelan-pelan saat kena batas kecepatan API."""
    for attempt in range(8):
        try:
            return fn(*a)
        except (KalshiError, requests.RequestException) as e:
            if attempt == 7 or (isinstance(e, KalshiError)
                                and e.status != 429
                                and e.status < 500):
                raise
            time.sleep(5 * (attempt + 1))


def groups(rows, limit=9500):
    """Kelompokkan pasar; Kalshi membatasi pasar x menit <= 10.000."""
    out, g = [], []
    for m in rows:
        if g and (len(g) >= GROUP
                  or (len(g) + 1) * (m["c"] - g[0]["o"]) / 60 > limit):
            out.append(g)
            g = []
        g.append(m)
    return out + ([g] if g else [])


def fetch_markets(api, series, path, days):
    since = time.time() - days * 86400
    old = {}
    if os.path.exists(path):
        with open(path) as f:
            old = {m["t"]: m for m in json.load(f)}
    cur, ms = "", []
    while True:
        page, cur = patient(api.markets, series, "settled", 1000, cur)
        ms += [m for m in page if m.open_ts >= since]
        if not cur or page[-1].open_ts < since:
            break
    rows = sorted((old.get(m.ticker) or
                   {"t": m.ticker, "o": int(m.open_ts), "c": int(m.close_ts),
                    "k": m.strike, "r": m.result} for m in ms),
                  key=lambda m: m["o"])
    todo = groups(rows)
    todo = [g for g in todo if any("q" not in m for m in g)]
    for i, g in enumerate(todo):
        got = patient(api.candles, [m["t"] for m in g], g[0]["o"], g[-1]["c"])
        for m in g:
            m["q"] = {str((c["end_period_ts"] - m["o"]) // 60): [
                float(c["yes_bid"]["close_dollars"] or 0),
                float(c["yes_ask"]["close_dollars"] or 0)]
                for c in got.get(m["t"], [])}
        save(path, rows)
        time.sleep(1)
    return rows


def fetch_prices(coin, start, end):
    """Lilin 1 menit Binance: {detik: [low, high, open, close, volume, beli]}."""
    out, http = {}, requests.Session()
    for a in range(start // 60 * 60, end, 60000):
        for attempt in range(5):
            r = http.get(BIN + "/klines", timeout=15, params={
                "symbol": coin + "USDT", "interval": "1m", "limit": 1000,
                "startTime": a * 1000, "endTime": (a + 59940) * 1000})
            if r.ok:
                break
            time.sleep(2 * (attempt + 1))
        r.raise_for_status()
        out.update({k[0] // 1000: [float(k[i]) for i in (3, 2, 1, 4, 5, 9)]
                    for k in r.json()})
    return out


def replay(coins, cfg):
    """Putar ulang riwayat semua koin bersama, menit demi menit, urut waktu.

    coins: {seri: (pasar, harga, tarif biaya)}. Satu otak untuk semuanya.
    Hasil: otak, lalu {seri: [(ronde, skor)]} dan {seri: [(ronde, laba)]}.
    """
    brain, rounds, sig = Learner(), {}, {}
    diffs, rets = {t: [] for t in coins}, {t: [] for t in coins}
    for t, (rows, px, _) in coins.items():
        vol, sig[t] = Vol(), {}
        for sec in sorted(px):
            vol.add_close(px[sec][3])
            sig[t][sec + 60] = vol.sigma
        for m in rows:
            if m["r"] in ("yes", "no") and m["k"] and m["o"] - 60 in px:
                rounds.setdefault(m["o"], []).append((t, m))
    for o in sorted(rounds):
        game = rounds[o]
        notes = {t: [] for t, _ in game}
        bought = set()
        for j in range(1, 15):
            now, left = o + 60 * j, 900 - 60 * j
            for t, m in game:
                px, q = coins[t][1], m.get("q", {}).get(str(j))
                if not q or now - 60 not in px or now - 360 not in px:
                    continue
                bid, ask = q[:2]
                if not 0 < bid < ask < 1 or ask - bid > 0.10:
                    continue
                mid, s, price = (bid + ask) / 2, sig[t][now], px[now - 60][3]
                basis = m["k"] - sum(px[o - 60][:4]) / 4
                model = clamp(fair_prob(price + basis, m["k"],
                                        s / brain.scale, left))
                mom = math.log(price / px[now - 360][3]) / (s * math.sqrt(300))
                push = flow([px.get(now - 60 * i, [0] * 6)[4:]
                             for i in (3, 2, 1)], 1.0)
                x = features(mid, model, mom, left, push)
                p, sd = brain.predict(x)
                if notes[t]:
                    last = notes[t][-1]
                    brain.learn_move(last[:2], (x, eff_seconds(left)), len(game))
                notes[t].append((x, eff_seconds(left), mid, model, p))
                if t in bought or not cfg.min_left <= left <= cfg.max_left:
                    continue
                book = Book([(ask, 1e6)], [(round(1 - bid, 4), 1e6)])
                buy = st.decide(book, p, sd, cfg, coins[t][2], cfg.paper_balance)
                if buy:
                    bought.add(t)
                    rets[t].append((o, st.shadow_return(
                        buy.avg, coins[t][2], buy.side == m["r"])))
        for t, m in game:
            if notes[t]:
                y = int(m["r"] == "yes")
                xs, _, mids, models, ps = zip(*notes[t])
                diffs[t].append((o, 100 * sum(
                    logloss(a, y) - logloss(b, y)
                    for a, b in zip(mids, ps)) / len(ps)))
                brain.learn_end(xs, models, y, len(game))
    return brain, diffs, rets


def main(cfg, days=30, only=None):
    api, coins = Kalshi(), {}
    os.makedirs(cfg.data_dir, exist_ok=True)
    for s in patient(api.series_15m):
        coin = s["coin"]
        if not s["avg60"] or (only and coin not in only):
            continue
        print(f"Mengunduh riwayat {coin}...", flush=True)
        rows = fetch_markets(api, s["ticker"],
                             f"{cfg.data_dir}/riwayat-{coin}.json", days)
        rows = [m for m in rows if m["k"]]
        if len(rows) < 100:
            continue
        try:
            px = fetch_prices(coin, rows[0]["o"] - 24 * 3600, rows[-1]["c"])
        except requests.RequestException:
            print(f"{coin}: tidak ada data harga")
            continue
        coins[s["ticker"]] = (rows, px, s["rate"])
    report(cfg, coins, f"{cfg.data_dir}/latihan.json")


def report(cfg, coins, path):
    """Uji, cetak hasilnya per koin, dan simpan otaknya sebagai bekal."""
    brain, diffs, rets = replay(coins, cfg)
    print(f"{'ASET':<6}{'PASAR':>6}{'SKOR':>8}{'t':>6}{'TRADE':>7}"
          f"{'¢/KTRK':>8}{'t':>6}")
    scores = {}
    for t in coins:
        score = Score()
        for _, d in diffs[t]:
            score.add(d)
        scores[t] = score.state()
        show(t.removeprefix("KX").removesuffix("15M"), diffs[t], rets[t])
    show("SEMUA", sum(diffs.values(), []), sum(rets.values(), []))
    print("SKOR > 0: tebakan lebih dekat ke hasil daripada harga pasar.")
    print("t > 3 baru boleh disebut terbukti; di bawah itu bisa kebetulan.")
    save(path, {"brains": {"kripto": brain.state()}, "scores": scores})


def show(name, diffs, rets):
    avg = sum(r for _, r in rets) / len(rets) * 100 if rets else 0
    print(f"{name:<6}{len(diffs):>6}{sum(d for _, d in diffs):>+8.1f}"
          f"{st.strength(diffs):>6.2f}{len(rets):>7}{avg:>+8.2f}"
          f"{st.evidence(rets):>6.2f}", flush=True)
