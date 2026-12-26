"""Unduh riwayat Kalshi + Coinbase, uji jujur, lalu simpan bekal belajar.

Setiap pasar ditebak DULU sebelum hasilnya dipelajari, jadi angka laporan
bukan hasil mencontek. Unduhan bisa dilanjutkan kalau terputus.
"""
import json
import math
import os
import time

import requests

from . import strategy as st
from .config import BASE
from .engine import logloss
from .feed import CB
from .kalshi import Kalshi, KalshiError
from .learner import NAMES, Learner, features
from .model import Vol, clamp, fair_prob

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
                                and e.status not in (400, 429)
                                and e.status < 500):
                raise
            time.sleep(5 * (attempt + 1))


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
    todo = [rows[i:i + GROUP] for i in range(0, len(rows), GROUP)]
    todo = [g for g in todo if any("q" not in m for m in g)]
    for i, g in enumerate(todo):
        got = patient(api.candles, [m["t"] for m in g], g[0]["o"], g[-1]["c"])
        for m in g:
            m["q"] = {str((c["end_period_ts"] - m["o"]) // 60): [
                float(c["yes_bid"]["close_dollars"] or 0),
                float(c["yes_ask"]["close_dollars"] or 0)]
                for c in got.get(m["t"], [])}
        save(path, rows)
        print(f"\rKalshi {i + 1}/{len(todo)}  ", end="", flush=True)
        time.sleep(3)
    print()
    return rows


def fetch_coinbase(start, end):
    out, http = {}, requests.Session()
    for a in range(start // 60 * 60, end, 18000):
        for attempt in range(5):
            r = http.get(CB + "/candles", params={
                "granularity": 60, "start": a, "end": a + 299 * 60}, timeout=15)
            if r.ok:
                break
            time.sleep(2 * (attempt + 1))
        r.raise_for_status()
        out.update({c[0]: c[1:5] for c in r.json()})
        time.sleep(0.12)
    return out


def replay(rows, coin, cfg, rate=0.07):
    vol, sig = Vol(), {}
    for t in sorted(coin):
        vol.add_close(coin[t][3])
        sig[t + 60] = vol.sigma
    learner = Learner()
    diffs, rets, sums, n = [], [], {"pasar": 0, "model": 0, "bot": 0}, 0
    for m in rows:
        o, strike = m["o"], m["k"]
        if m["r"] not in ("yes", "no") or not strike or o - 60 not in coin:
            continue
        y = 1 if m["r"] == "yes" else 0
        basis = strike - sum(coin[o - 60]) / 4
        xs, d, traded = [], [], False
        for j in range(1, 15):
            t, q = o + 60 * j, m.get("q", {}).get(str(j))
            if not q or t - 60 not in coin or t - 360 not in coin:
                continue
            bid, ask = q[:2]
            if not 0 < bid < ask < 1 or ask - bid > 0.10:
                continue
            left, price, s = 900 - 60 * j, coin[t - 60][3], sig[t]
            mid = (bid + ask) / 2
            model = clamp(fair_prob(price + basis, strike, s, left))
            mom = math.log(price / coin[t - 360][3]) / (s * math.sqrt(300))
            x = features(mid, model, mom, left)
            p, sd = learner.predict(x)
            xs.append(x)
            n += 1
            for k, v in (("pasar", mid), ("model", model), ("bot", p)):
                sums[k] += logloss(v, y)
            d.append(logloss(mid, y) - logloss(p, y))
            if traded or ask - bid > cfg.max_spread or left < cfg.min_left:
                continue
            for won, cost, pw in zip((y, 1 - y), (ask, round(1 - bid, 4)),
                                     st.safe_probs(p, sd, cfg.doubt)):
                edge = pw - cost - rate * cost * (1 - cost)
                if (edge >= cfg.min_edge and not traded
                        and cfg.min_price <= cost <= cfg.max_price):
                    rets.append(st.shadow_return(cost, rate, won))
                    traded = True
        if xs:
            diffs.append(sum(d) / len(d))
            learner.learn_market(xs, y)
    return learner, diffs, rets, {k: v / max(1, n) for k, v in sums.items()}


def main(cfg, days=44):
    api = Kalshi()
    os.makedirs(cfg.data_dir, exist_ok=True)
    rows = fetch_markets(api, cfg.series, f"{cfg.data_dir}/riwayat.json", days)
    print("Mengunduh harga Coinbase...")
    coin = fetch_coinbase(rows[0]["o"] - 12 * 3600, rows[-1]["c"])
    learner, diffs, rets, ll = replay(rows, coin, cfg,
                                      api.fee_rate(cfg.series))
    print(f"\n{len(diffs)} pasar diuji. Kesalahan tebakan (kecil = bagus):")
    for k, v in ll.items():
        print(f"  {k:<6}{v:.4f}")
    print(f"Bot vs pasar: t={st.tstat(diffs):.2f} (>2 berarti lebih pintar)")
    if rets:
        print(f"Transaksi: {len(rets)}, laba/kontrak "
              f"${sum(rets) / len(rets):+.4f}, t={st.tstat(rets):.2f}")
    else:
        print("Transaksi: 0 (tidak ada peluang yang menutup biaya)")
    print("Bobot:", {k: round(w, 3) for k, w in zip(NAMES, learner.w)})
    save(str(BASE / "seed.json"), learner.state())
    print("Bekal belajar disimpan ke seed.json")
