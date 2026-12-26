"""Unduh riwayat Kalshi + Binance, uji jujur, lalu simpan bekal belajar.

Setiap pasar ditebak DULU sebelum hasilnya dipelajari, jadi angka laporan
bukan hasil mencontek. Unduhan bisa dilanjutkan kalau terputus.
"""
import json
import math
import os
import time

import requests

from . import strategy as st
from .feed import BIN
from .kalshi import Kalshi, KalshiError
from .learner import Learner, features
from .model import Vol, clamp, fair_prob, logloss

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
    """Lilin 1 menit Binance: {detik: [low, high, open, close]}."""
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
        out.update({k[0] // 1000: [float(k[i]) for i in (3, 2, 1, 4)]
                    for k in r.json()})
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


def main(cfg, days=30, only=None):
    api = Kalshi()
    os.makedirs(cfg.data_dir, exist_ok=True)
    seed_path = f"{cfg.data_dir}/seed.json"
    seeds = {}
    if os.path.exists(seed_path):
        with open(seed_path) as f:
            seeds = json.load(f)
    print(f"{'ASET':<6}{'PASAR':>6}{'t-PINTAR':>9}{'TRADE':>6}{'¢/KTRK':>8}{'t':>5}")
    for s in patient(api.series_15m):
        coin = s["coin"]
        if not s["avg60"] or (only and coin not in only):
            continue
        rows = fetch_markets(api, s["ticker"],
                             f"{cfg.data_dir}/riwayat-{coin}.json", days)
        rows = [m for m in rows if m["k"]]
        if len(rows) < 100:
            continue
        try:
            px = fetch_prices(coin, rows[0]["o"] - 12 * 3600, rows[-1]["c"])
        except requests.RequestException:
            print(f"{coin}: tidak ada data harga")
            continue
        learner, diffs, rets, _ = replay(rows, px, cfg, s["rate"])
        avg = sum(rets) / len(rets) * 100 if rets else 0
        print(f"{coin:<6}{len(diffs):>6}{st.tstat(diffs):>9.2f}"
              f"{len(rets):>6}{avg:>+8.2f}{st.tstat(rets):>5.1f}", flush=True)
        seeds[s["ticker"]] = learner.state()
        save(seed_path, seeds)
    print("t-PINTAR > 2 = bot menebak lebih baik dari harga pasar")
