"""Mesin utama: berjalan terus, satu pasar 15 menit demi satu pasar."""
import datetime as dt
import json
import logging
import math
import time
import uuid

import requests

from . import strategy as st
from .feed import Feed
from .kalshi import Kalshi, KalshiError, fee
from .learner import Learner, features
from .model import AVG, Vol, clamp, fair_prob
from .store import Store

log = logging.getLogger("bot")
NET = (requests.RequestException, KalshiError, KeyError, ValueError)


def day_start(now):
    d = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def logloss(p, y):
    return -math.log(clamp(p if y else 1 - p))


class Engine:
    def __init__(self, cfg, api=None, feed=None, store=None, seed=None):
        self.cfg = cfg
        self.api = api or Kalshi(cfg.key_id, cfg.key_path)
        self.feed = feed or Feed()
        self.db = store or Store(f"{cfg.data_dir}/kbot.db")
        self.learner = Learner(self.db.get("learner") or seed)
        self.vol = Vol()
        self.vol_min = 0
        self.mkt = None
        self.rate = 0.07
        self.next = {}          # jadwal tugas berkala
        self.sample_min = None
        self.view = {}
        self.cash = None        # saldo live terakhir

    # --- bantu ---
    def due(self, name, every, now):
        if now < self.next.get(name, 0):
            return False
        self.next[name] = now + every
        return True

    def start(self):
        self.rate = self.api.fee_rate(self.cfg.series)
        for t, close in self.feed.candles():
            if t // 60 >= time.time() // 60:
                break  # menit ini belum selesai
            self.vol.add_close(close)
            self.vol_min = t // 60
        for r in self.db.q("SELECT * FROM trades WHERE status='sent'"):
            self.reconcile(r["id"], r["ticker"], r["side"], r["price"])
        log.info("Mulai. mode=%s biaya=%.3f pasar dipelajari=%d",
                 self.cfg.mode, self.rate, self.learner.n)

    # --- satu putaran ---
    def tick(self, now=None):
        now = now or time.time()
        self.feed.poll(now)
        self.roll_vol(now)
        if self.mkt is None or now >= self.mkt.close_ts:
            self.find_market(now)
        elif self.mkt.strike is None and self.due("strike", 3, now):
            self.mkt = self.api.market(self.mkt.ticker)
        m = self.mkt
        if m and self.due("basis", 10, now):
            try:
                self.feed.update_basis(self.api.brti_avg(m.event), now)
            except NET as e:
                log.warning("Data BRTI gagal: %s", e)
        if self.due("settle", 10, now):
            self.settle(now)
        if m and m.strike and now < m.close_ts:
            self.evaluate(m, now)
        self.db.put("view", {**self.view, "ts": now})

    def roll_vol(self, now):
        minute = int(now // 60)
        if minute > self.vol_min + 1:
            ps = [p for t, p in self.feed.ticks if t // 60 == minute - 1]
            if ps:
                if minute - 1 > self.vol_min + 1:
                    self.vol.last = None  # ada lubang data; jangan dihitung
                self.vol.add_close(ps[-1])
                self.vol_min = minute - 1

    def find_market(self, now):
        if not self.due("find", 3, now):
            return
        ms, _ = self.api.markets(self.cfg.series)
        ms = [m for m in ms if m.open_ts <= now < m.close_ts]
        self.mkt = min(ms, key=lambda m: m.close_ts) if ms else None
        self.sample_min = None
        if self.mkt:
            log.info("Pasar baru %s target=%s", self.mkt.ticker, self.mkt.strike)

    def evaluate(self, m, now):
        left = m.close_ts - now
        spot = self.feed.spot(now)
        self.view = {"ticker": m.ticker, "close": m.close_ts,
                     "strike": m.strike, "spot": spot}
        if spot is None or self.vol.sigma is None:
            self.view["note"] = "menunggu data harga (±1 menit)"
            return
        avg = None
        if left < AVG:
            avg = self.feed.avg_since(m.close_ts - AVG, now)
            if avg is None and left < AVG - 5:
                return
        book = self.api.book(m.ticker)
        if book.mid is None or book.spread > 0.10:
            self.view["note"] = "buku order kosong / spread lebar"
            return
        model = clamp(fair_prob(spot, m.strike, self.vol.sigma, left, avg))
        mom = self.feed.change(300, now) / (self.vol.sigma * math.sqrt(300))
        x = features(book.mid, model, mom, left)
        p, sd = self.learner.predict(x)
        self.view.update(market=book.mid, model=model, bot=p,
                         note="memantau")
        minute = int(left // 60)
        if minute != self.sample_min and 30 <= left <= self.cfg.max_left:
            self.sample_min = minute
            self.db.add_market(m)
            self.db.q("INSERT INTO samples VALUES(?,?,?,?,?,?)", m.ticker, now,
                      json.dumps(x), book.mid, model, p)
        if self.cfg.min_left <= left <= self.cfg.max_left:
            self.maybe_trade(m, book, p, sd, now)

    # --- transaksi ---
    def bankroll(self, mode, m, now):
        if mode == "paper":
            return (self.cfg.paper_balance + self.db.total("paper")
                    - self.db.open_risk("paper"))
        self.cash = self.api.balance(m.exchange_index)
        return self.cash

    def loss_hit(self, mode, now):
        lost = -self.db.total(mode, day_start(now)) + self.db.open_risk(mode)
        return lost >= self.cfg.daily_loss_usd

    def maybe_trade(self, m, book, p, sd, now):
        if self.db.one("SELECT 1 FROM signals WHERE ticker=?", m.ticker):
            self.view["note"] = "sudah masuk di pasar ini"
            return
        # Sinyal diuji dengan saldo kertas agar bukti terkumpul di semua mode.
        roll = max(self.bankroll("paper", m, now), 100.0)
        s = st.decide(book, p, sd, self.cfg, self.rate, roll)
        if not s:
            return
        ok, why = st.gate(self.db.returns(), self.cfg)
        self.db.add_market(m)
        self.db.q("INSERT INTO signals VALUES(?,?,?,?,?,NULL)", m.ticker, now,
                  s.side, s.avg, s.p)
        log.info("SINYAL %s %s @%.3f p=%.3f edge=%.3f | gerbang: %s", m.ticker,
                 s.side, s.avg, s.p, s.edge, why)
        if not self.loss_hit("paper", now):
            self.db.q("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                      uuid.uuid4().hex, m.ticker, now, "paper", s.side, s.count,
                      s.avg, fee(s.avg, s.count, self.rate), s.p, "filled")
        if self.cfg.mode == "live" and ok:
            self.live_buy(m, book, p, sd, now)

    def live_buy(self, m, book, p, sd, now):
        if self.loss_hit("live", now):
            log.warning("Batas rugi harian tercapai; tidak masuk")
            return
        s = st.decide(book, p, sd, self.cfg, self.rate,
                      self.bankroll("live", m, now))
        if not s:
            log.warning("Saldo live kurang di shard %d ($%.2f)",
                        m.exchange_index, self.cash or 0)
            return
        # Jangan sampai satu posisi melewati sisa batas rugi harian.
        room = (self.cfg.daily_loss_usd - self.db.open_risk("live")
                + self.db.total("live", day_start(now)))
        unit = s.price + self.rate * s.price * (1 - s.price)
        n = min(s.count, int(room / unit))
        if n < 1:
            return
        tid = uuid.uuid4().hex
        # Dicatat SEBELUM dikirim, supaya crash/timeout tak bikin order ganda.
        self.db.q("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,NULL)", tid,
                  m.ticker, now, "live", s.side, n, s.price,
                  fee(s.price, n, self.rate), s.p, "sent")
        try:
            got, price, fees = self.api.buy(m.ticker, s.side, n, s.price, tid)
        except KalshiError as e:
            if 400 <= e.status < 500:
                log.error("Order ditolak: %s", e)
                self.close_empty(tid)
            else:
                log.error("Hasil order tak jelas: %s", e)
                self.reconcile(tid, m.ticker, s.side, s.price)
            return
        except Exception as e:
            log.error("Hasil order tak jelas: %s", e)
            self.reconcile(tid, m.ticker, s.side, s.price)
            return
        if got <= 0:
            log.info("Order live tidak terisi")
            self.close_empty(tid)
            return
        self.db.q("UPDATE trades SET count=?,price=?,fees=?,status='filled' "
                  "WHERE id=?", got, price, fees, tid)
        log.info("ORDER LIVE %s %.0f @%.3f", s.side, got, price)

    def close_empty(self, tid):
        self.db.q("UPDATE trades SET count=0,fees=0,pnl=0,status='empty' "
                  "WHERE id=?", tid)

    def reconcile(self, tid, ticker, side, price):
        """Tanya bursa posisi sebenarnya. Gagal -> anggap terisi penuh."""
        for i in range(4):
            time.sleep(1 + i)
            try:
                pos = self.api.position(ticker)
            except NET as e:
                log.warning("Cek posisi gagal: %s", e)
                continue
            n = pos if side == "yes" else -pos
            if n > 0:
                self.db.q("UPDATE trades SET count=?,fees=?,status='filled' "
                          "WHERE id=?", n, fee(price, n, self.rate), tid)
                return
            if i == 3:
                # Bisa berarti tak terisi, atau pasar sudah selesai (restart).
                m = self.api.market(ticker)
                if m.status in ("active", "open"):
                    self.close_empty(tid)
                    return
        self.db.q("UPDATE trades SET status='unsure' WHERE id=?", tid)
        log.error("Posisi %s belum pasti; cek manual di Kalshi", ticker)

    # --- hasil & belajar ---
    def settle(self, now):
        for ticker in self.db.pending(now)[:5]:
            m = self.api.market(ticker)
            if m.result not in ("yes", "no"):
                continue
            y = 1 if m.result == "yes" else 0
            rows = self.db.q("SELECT * FROM samples WHERE ticker=? ORDER BY ts",
                             ticker)
            n = len(rows) or 1
            lm = sum(logloss(r["p_market"], y) for r in rows) / n
            lb = sum(logloss(r["p_bot"], y) for r in rows) / n
            self.learner.learn_market([json.loads(r["x"]) for r in rows], y)
            self.db.q("BEGIN")
            self.db.put("learner", self.learner.state())
            self.db.q("UPDATE markets SET result=?,ll_market=?,ll_bot=? "
                      "WHERE ticker=?", m.result, lm if rows else None,
                      lb if rows else None, ticker)
            for s in self.db.q("SELECT * FROM signals WHERE ticker=?", ticker):
                self.db.q("UPDATE signals SET ret=? WHERE ticker=?",
                          st.shadow_return(s["price"], self.rate,
                                           s["side"] == m.result), ticker)
            for t in self.db.q("SELECT * FROM trades WHERE ticker=? AND pnl "
                               "IS NULL", ticker):
                v = st.pnl(t["side"], t["count"], t["price"], t["fees"],
                           m.result)
                self.db.q("UPDATE trades SET pnl=? WHERE id=?", v, t["id"])
                log.info("HASIL %s %s %s: $%+.2f", t["mode"], ticker,
                         m.result, v)
            self.db.q("COMMIT")

    def run(self):
        delay = 2.0
        while True:
            try:
                self.start()
                break
            except NET as e:
                log.error("Gagal mulai: %s (coba lagi)", e)
                time.sleep(10)
        while True:
            t0 = time.time()
            try:
                self.tick()
                delay = 2.0
            except NET as e:
                log.warning("Gangguan: %s", e)
                delay = min(30.0, delay * 1.5)
            time.sleep(max(0.2, delay - (time.time() - t0)))
