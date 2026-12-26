"""Mesin utama: semua pasar 15 menit Kalshi sekaligus.

Thread jaringan (harga, buku order, TWAP, daftar pasar) hanya memperbarui
memori. Keputusan, belajar, dan SQLite hanya di thread utama (`step`).
"""
import datetime as dt
import json
import logging
import math
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

from . import strategy as st, web
from .feed import Asset, Binance
from .kalshi import Kalshi, KalshiError, fee
from .learner import Learner, features
from .model import AVG, clamp, fair_prob, logloss
from .store import Store

log = logging.getLogger("bot")
NET = (requests.RequestException, KalshiError, KeyError, ValueError, IndexError)


def day_start(now):
    d = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class Engine:
    def __init__(self, cfg, api=None, prices=None, store=None, seeds=None):
        self.cfg = cfg
        self.api = api or Kalshi(cfg.key_id, cfg.key_path)
        self.prices = prices or Binance()
        self.db = store or Store(f"{cfg.data_dir}/kbot.db")
        self.seeds = seeds or {}
        self.series = {}        # ticker seri -> info
        self.assets = {}        # ticker seri -> Asset
        self.learners = {}
        self.returns = {}       # seri -> laba sinyal bayangan
        self.markets = {}       # ticker pasar aktif -> Market
        self.books = {}         # ticker -> (waktu, Book)
        self.results = {}       # ticker -> Market yang sudah selesai
        self.waiting = []       # ticker yang ditunggu hasilnya
        self.live_at = {}       # ticker -> kapan TWAP terakhir diambil
        self.scan_at = {}       # seri -> kapan pasar dicari lagi
        self.sampled = {}       # ticker -> menit catatan terakhir
        self.traded = set()     # ticker yang sudah punya sinyal
        self.rows = {}          # ticker -> baris dasbor
        self.cash = {}
        self.pool = ThreadPoolExecutor(6)
        self.snap = "{}"        # JSON siap kirim untuk website
        self.stats = {}
        self.stop = threading.Event()

    # --- persiapan ---
    def start(self):
        try:
            found = self.api.series_15m()
            self.db.put("series", found)
        except NET as e:
            found = self.db.get("series")
            if not found:
                raise
            log.warning("Daftar seri gagal (%s); pakai yang tersimpan", e)
        only = {x.strip().upper() for x in self.cfg.only.split(",") if x.strip()}
        for s in found:
            t = s["ticker"]
            if only and s["coin"] not in only:
                continue
            self.series[t] = s
            self.assets[t] = Asset(s["avg60"])
            state = self.db.get(f"learner:{t}")
            if state is None and t == "KXBTC15M":
                state = self.db.get("learner")  # dari versi satu pasar
            self.learners[t] = Learner(state or self.seeds.get(t))
            self.returns[t] = self.db.returns(t)
        for t, s in self.series.items():
            if not s["avg60"] or s["coin"].startswith("CRYPTO"):
                continue
            try:
                closes = self.prices.closes(s["coin"])
            except NET as e:
                log.warning("Riwayat %s gagal: %s", s["coin"], e)
                continue
            if closes and time.time() / 60 - closes[-1][0] < 5:
                self.assets[t].seed(closes)
        self.traded = {r[0] for r in self.db.q(
            "SELECT ticker FROM signals WHERE ts>?", time.time() - 7200)}
        self.waiting = self.db.pending(time.time() + 900)
        for r in self.db.q("SELECT * FROM trades WHERE status='sent'"):
            self.reconcile(r["id"], r["ticker"], r["side"], r["price"])
        log.info("Mulai. mode=%s, %d seri, %d dengan harga cepat, "
                 "%d pasar dipelajari", self.cfg.mode, len(self.series),
                 sum(a.fast for a in self.assets.values()),
                 sum(x.n for x in self.learners.values()))

    # --- pekerjaan jaringan (thread) ---
    def do_ticks(self):
        fast = {self.series[t]["coin"]: a for t, a in self.assets.items()
                if a.fast}
        if not fast:
            return
        px = self.prices.prices(list(fast))
        now = time.time()
        for coin, p in px.items():
            fast[coin].on_tick(p, now)

    def open_markets(self, now):
        return [m for m in list(self.markets.values())
                if m.open_ts <= now < m.close_ts]

    def do_books(self):
        now = time.time()
        ts = [m.ticker for m in self.open_markets(now)]
        for i in range(0, len(ts), 100):
            for t, b in self.api.books(ts[i:i + 100]).items():
                self.books[t] = (time.time(), b)

    def do_live(self):
        """Ambil TWAP Kalshi; lebih sering di menit terakhir."""
        now = time.time()
        due = []
        for m in self.open_markets(now):
            if m.strike is None:
                continue
            every = 3.0 if m.close_ts - now < 75 else self.cfg.live_every
            if now - self.live_at.get(m.ticker, 0) >= every:
                due.append((self.live_at.get(m.ticker, 0), m))
        due.sort(key=lambda x: x[0])
        for _, m in due[:4]:
            self.live_at[m.ticker] = now
        list(self.pool.map(self._live_one, [m for _, m in due[:4]]))

    def _live_one(self, m):
        try:
            self.assets[m.series].on_live(self.api.live(m.event))
        except NET as e:
            log.debug("TWAP %s gagal: %s", m.ticker, e)

    def do_markets(self):
        """Cari pasar baru, lengkapi target, ambil hasil."""
        now = time.time()
        active = {m.series for m in self.open_markets(now)}
        due = [t for t in self.series if t not in active
               and now >= self.scan_at.get(t, 0)]
        due = due[:12]
        for t, ms in zip(due, self.pool.map(self._scan, due)):
            if ms is None:
                continue
            fresh = [m for m in ms if m.open_ts <= now < m.close_ts]
            for m in fresh:
                self.markets[m.ticker] = m
            # Baru saja aktif -> cek cepat; tutup (akhir pekan) -> jarang,
            # tapi selalu dicek lagi tepat setelah pergantian 15 menit.
            recent = any(k.startswith(t + "-") for k in list(self.markets))
            edge = (now // 900 + 1) * 900 + 5
            wait = 2 if now % 900 < 60 else 20
            self.scan_at[t] = now + wait if recent else min(now + 300, edge)
        blank = [m.ticker for m in self.open_markets(now)
                 if m.strike is None and "CRYPTO" not in m.series]
        if blank:
            for m in self.api.by_tickers(blank):
                self.markets[m.ticker] = m
        wait = [t for t in list(self.waiting) if t not in self.results][:50]
        closed = [t for t in wait if t not in self.markets
                  or self.markets[t].close_ts < now]
        if closed and now >= self.scan_at.get("hasil", 0):
            self.scan_at["hasil"] = now + 5
            for m in self.api.by_tickers(closed):
                if m.result in ("yes", "no"):
                    self.results[m.ticker] = m
        for t, m in list(self.markets.items()):
            if now > m.close_ts + 1200:
                for d in (self.markets, self.books, self.live_at,
                          self.sampled, self.rows):
                    d.pop(t, None)

    def _scan(self, series):
        try:
            return self.api.markets(series, "open", 20)[0]
        except NET as e:
            log.debug("Cari %s gagal: %s", series, e)
            return None

    # --- keputusan (thread utama) ---
    def step(self, now=None):
        now = now or time.time()
        for t in list(self.results):
            self.finish(self.results.pop(t))
        for m in self.open_markets(now):
            try:
                self.evaluate(m, now)
            except NET as e:
                log.warning("%s: %s", m.ticker, e)

    def evaluate(self, m, now):
        info = self.series[m.series]
        a = self.assets[m.series]
        left = m.close_ts - now
        spot, twap = a.spot(now), a.twap60(now)
        at, book = self.books.get(m.ticker, (0, None))
        fresh = book is not None and now - at < 5
        row = {"coin": info["coin"], "name": m.name, "close": m.close_ts,
               "strike": m.strike, "digits": m.digits, "spot": spot,
               "twap": twap, "avg60": a.avg60,
               "up": book.yes_asks[0][0] if fresh and book.yes_asks else None,
               "down": book.no_asks[0][0] if fresh and book.no_asks else None,
               "traded": m.ticker in self.traded}
        self.rows[m.ticker] = row
        sigma = a.vol.sigma
        if not (fresh and m.strike and spot and sigma) or book.mid is None \
                or book.spread > 0.10:
            return
        avg = None
        if a.avg60 and left < AVG:
            avg = a.mean(m.close_ts - AVG, now, now)
        model = clamp(fair_prob(spot, m.strike, sigma, left, avg, a.avg60))
        x = features(book.mid, model, a.momentum(now), left)
        p, sd = self.learners[m.series].predict(x)
        row.update(market=book.mid, model=model, bot=p)
        minute = int(left // 60)
        if minute != self.sampled.get(m.ticker) \
                and 30 <= left <= self.cfg.max_left:
            self.sampled[m.ticker] = minute
            self.track(m)
            self.db.q("INSERT INTO samples VALUES(?,?,?,?,?,?)", m.ticker, now,
                      json.dumps(x), book.mid, model, p)
        if self.cfg.min_left <= left <= self.cfg.max_left \
                and m.ticker not in self.traded:
            self.maybe_trade(m, book, p, sd, now, info["rate"])

    def track(self, m):
        self.db.add_market(m)
        if m.ticker not in self.waiting:
            self.waiting.append(m.ticker)

    # --- transaksi ---
    def paper_cash(self):
        return (self.cfg.paper_balance + self.db.total("paper")
                - self.db.open_risk("paper"))

    def room(self, mode, now):
        """Sisa batas rugi hari ini, posisi terbuka dihitung rugi penuh."""
        return (self.cfg.daily_loss_usd + self.db.total(mode, day_start(now))
                - self.db.open_risk(mode))

    def maybe_trade(self, m, book, p, sd, now, rate):
        s = st.decide(book, p, sd, self.cfg, rate, max(self.paper_cash(), 100.0))
        if not s:
            return
        ok, why = st.gate(self.returns[m.series], self.cfg)
        self.track(m)
        self.traded.add(m.ticker)
        self.db.q("INSERT INTO signals VALUES(?,?,?,?,?,NULL)", m.ticker, now,
                  s.side, s.avg, s.p)
        log.info("SINYAL %s %s @%.3f p=%.3f edge=%.3f | gerbang: %s", m.ticker,
                 s.side, s.avg, s.p, s.edge, why)
        cost = s.count * s.avg + fee(s.avg, s.count, rate)
        if cost <= self.room("paper", now):
            self.db.q("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                      uuid.uuid4().hex, m.ticker, now, "paper", s.side, s.count,
                      s.avg, fee(s.avg, s.count, rate), s.p, "filled")
        if self.cfg.mode == "live" and ok:
            self.live_buy(m, book, p, sd, now, rate)

    def live_buy(self, m, book, p, sd, now, rate):
        cash = self.api.balance(m.exchange_index)
        s = st.decide(book, p, sd, self.cfg, rate, cash)
        if not s:
            log.warning("Saldo live kurang di shard %d ($%.2f)",
                        m.exchange_index, cash)
            return
        unit = s.price + rate * s.price * (1 - s.price)
        n = min(s.count, int(self.room("live", now) / unit))
        if n < 1:
            log.warning("Batas rugi harian tercapai; tidak masuk")
            return
        tid = uuid.uuid4().hex
        # Dicatat SEBELUM dikirim, supaya crash/timeout tak bikin order ganda.
        self.db.q("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,NULL)", tid,
                  m.ticker, now, "live", s.side, n, s.price,
                  fee(s.price, n, rate), s.p, "sent")
        try:
            got, price, fees = self.api.buy(m.ticker, s.side, n, s.price, tid)
        except Exception as e:
            if isinstance(e, KalshiError) and 400 <= e.status < 500:
                log.error("Order ditolak: %s", e)
                self.close_empty(tid)
            else:
                log.error("Hasil order tak jelas: %s", e)
                self.reconcile(tid, m.ticker, s.side, s.price)
            return
        if got <= 0:
            log.info("Order live tidak terisi")
            self.close_empty(tid)
            return
        self.db.q("UPDATE trades SET count=?,price=?,fees=?,status='filled' "
                  "WHERE id=?", got, price, fees, tid)
        log.info("ORDER LIVE %s %s %.0f @%.3f", m.ticker, s.side, got, price)

    def close_empty(self, tid):
        self.db.q("UPDATE trades SET count=0,fees=0,pnl=0,status='empty' "
                  "WHERE id=?", tid)

    def reconcile(self, tid, ticker, side, price):
        """Tanya bursa posisi sebenarnya. Tak pasti -> anggap terisi penuh."""
        for i in range(4):
            time.sleep(1 + i)
            try:
                pos = self.api.position(ticker)
                n = pos if side == "yes" else -pos
                if n > 0:
                    self.db.q("UPDATE trades SET count=?,fees=?,"
                              "status='filled' WHERE id=?", n,
                              fee(price, n), tid)
                    return
                if i == 3 and self.api.market(ticker).status in ("active",
                                                                 "open"):
                    self.close_empty(tid)
                    return
            except NET as e:
                log.warning("Cek posisi gagal: %s", e)
        self.db.q("UPDATE trades SET status='unsure' WHERE id=?", tid)
        log.error("Posisi %s belum pasti; cek manual di Kalshi", ticker)

    # --- hasil & belajar ---
    def finish(self, m):
        t = m.ticker
        if self.db.one("SELECT result FROM markets WHERE ticker=?", t):
            return
        y = 1 if m.result == "yes" else 0
        rows = self.db.q("SELECT * FROM samples WHERE ticker=? ORDER BY ts", t)
        learner = self.learners.get(m.series)
        if learner and rows:
            learner.learn_market([json.loads(r["x"]) for r in rows], y)
        n = len(rows)
        lm = sum(logloss(r["p_market"], y) for r in rows) / n if n else None
        lb = sum(logloss(r["p_bot"], y) for r in rows) / n if n else None
        rate = self.series.get(m.series, {}).get("rate", 0.07)
        self.db.q("BEGIN")
        if learner:
            self.db.put(f"learner:{m.series}", learner.state())
        self.db.q("UPDATE markets SET result=?,ll_market=?,ll_bot=? "
                  "WHERE ticker=?", m.result, lm, lb, t)
        for s in self.db.q("SELECT * FROM signals WHERE ticker=?", t):
            ret = st.shadow_return(s["price"], rate, s["side"] == m.result)
            self.db.q("UPDATE signals SET ret=? WHERE ticker=?", ret, t)
            self.returns.setdefault(m.series, []).append(ret)
        for r in self.db.q("SELECT * FROM trades WHERE ticker=? AND pnl IS NULL",
                           t):
            v = st.pnl(r["side"], r["count"], r["price"], r["fees"], m.result)
            self.db.q("UPDATE trades SET pnl=? WHERE id=?", v, r["id"])
            log.info("HASIL %s %s %s: $%+.2f", r["mode"], t, m.result, v)
        self.db.q("COMMIT")
        if t in self.waiting:
            self.waiting.remove(t)

    # --- dasbor ---
    def publish(self, now):
        live = {m.ticker for m in self.open_markets(now)}
        smart = {}
        for t, x in self.learners.items():
            smart[self.series[t]["coin"]] = {
                "n": x.n, "gate": st.gate(self.returns[t], self.cfg)[0],
                "sig": len(self.returns[t])}
        ages = [now - at for t, (at, _) in list(self.books.items())
                if t in live]
        view = {"ts": now, "smart": smart, "series": len(self.series),
                "rows": [r for t, r in self.rows.items() if t in live],
                "lag": max(ages) if ages else None}
        self.db.put("view", view)
        if now - self.stats.get("at", 0) >= 2:
            self.stats = self.summary(now)
        rows = []
        for t, r in self.rows.items():
            if t not in live:
                continue
            at, b = self.books.get(t, (0, None))
            ok = b is not None and now - at < 5
            rows.append({**r, "ticker": t,
                         "asks": b.yes_asks[:6] if ok else [],
                         "nos": b.no_asks[:6] if ok else [],
                         "depth": [round(sum(q for _, q in b.yes_asks)),
                                   round(sum(q for _, q in b.no_asks))]
                         if ok else [0, 0]})
        self.snap = json.dumps({**view, "rows": rows, "stats": self.stats},
                               separators=(",", ":"))

    def summary(self, now):
        """Angka hasil & kecerdasan untuk website."""
        q = self.db.q
        money = {}
        for mode in ("live", "paper"):
            n, win = q("SELECT COUNT(*),COALESCE(SUM(pnl>0),0) FROM trades "
                       "WHERE mode=? AND count>0 AND pnl IS NOT NULL", mode)[0]
            money[mode] = {"n": n, "win": win, "total": self.db.total(mode),
                           "today": self.db.total(mode, day_start(now))}
        diffs = [r[0] for r in q(
            "SELECT ll_market-ll_bot FROM markets WHERE ll_bot IS NOT NULL "
            "ORDER BY close_ts DESC LIMIT 2000")]
        return {"at": now, "mode": self.cfg.mode, "money": money,
                "tested": len(diffs), "t": st.tstat(diffs),
                "trades": [dict(r) for r in q(
                    "SELECT ticker,ts,mode,side,count,price,pnl FROM trades "
                    "WHERE count>0 ORDER BY ts DESC LIMIT 8")]}

    def history(self):
        """Riwayat grafik semua pasar aktif (dipanggil thread website)."""
        now = time.time()
        return {m.ticker: self.assets[m.series].history(m.open_ts, now)
                for m in self.open_markets(now) if m.strike}

    # --- jalan terus ---
    def _loop(self, name, fn, every):
        delay = every
        while not self.stop.is_set():
            t0 = time.time()
            try:
                fn()
                delay = every
            except NET as e:
                delay = min(20.0, max(delay, 0.5) * 1.6)
                log.warning("%s: %s", name, str(e)[:120])
            except Exception:
                delay = 5.0
                log.exception("Kesalahan di %s", name)
            self.stop.wait(max(0.05, delay - (time.time() - t0)))

    def run(self):
        if self.cfg.web_port:
            try:
                web.serve(self, self.cfg.web_port, web.token(self.db))
                log.info("Website aktif di port %d", self.cfg.web_port)
            except OSError as e:
                log.error("Website gagal: %s", e)  # bot tetap jalan
        while True:
            try:
                self.start()
                break
            except NET as e:
                log.error("Gagal mulai: %s (coba lagi)", e)
                time.sleep(10)
        for name, fn, every in (("harga", self.do_ticks, 0.5),
                                ("buku", self.do_books, 0.7),
                                ("twap", self.do_live, 0.5),
                                ("pasar", self.do_markets, 1.0)):
            threading.Thread(target=self._loop, args=(name, fn, every),
                             name=name, daemon=True).start()
        while True:
            t0 = time.time()
            self.step()
            self.publish(time.time())
            time.sleep(max(0.05, 0.4 - (time.time() - t0)))
