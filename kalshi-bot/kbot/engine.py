"""Mesin utama: semua pasar 15 menit dan 5 menit Kalshi sekaligus.

Thread jaringan (harga, buku order, TWAP, daftar pasar) hanya memperbarui
memori lalu membangunkan thread utama. Keputusan, belajar, dan SQLite hanya di
thread utama (`step`).
"""
import datetime as dt
import faulthandler
import json
import logging
import math
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

from . import martingale, strategy as st, telegram, web
from .feed import Asset, Binance, index_name
from .kalshi import NET, Kalshi, KalshiError, fee, is_five, price_for
from .learner import NORMAL, Learner, Score, features
from .martingale_asli import Real
from .model import (AVG, clamp, eff_seconds, fair_prob, logloss, logit,
                    norm_cdf, outlook, sigmoid)
from .store import Store
from .stream import Stream

log = logging.getLogger("bot")
RULE = 2  # cara memilih saat membeli; naikkan kalau berubah (lihat open_account)
STUCK = 300  # detik tanpa satu putaran pun = bagian bot itu macet
LIMA = "lima"  # kelompok pasar 5 menit: otak, syarat, modal, bukti sendiri
TENGAH = "tengah"  # mode tengah: pasar dan otak kripto, selebihnya sendiri


def day_start(now, tz):
    """Awal hari ini menurut jam setempat."""
    d = dt.datetime.fromtimestamp(now, ZoneInfo(tz))
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class Engine:
    def __init__(self, cfg, api=None, prices=None, store=None, seeds=None):
        # Modal selama uji uang asli: 0 = satu kontrak; None = tanpa uji. Kalau
        # modalnya tumbuh, ini modal awalnya; yang dipakai adalah bet().
        # Mode yakin tetap disimulasikan walau uang aslinya (trial_main) hanya
        # di pasar 5 menit.
        trial = cfg.mode == "live" and cfg.trial_usd > 0
        self.stake = (cfg.trial_bet if trial and (cfg.trial_main
                                                  or cfg.trial_bet) else None)
        self.cfg = st.sure(cfg) if self.stake else cfg
        # Pasar 5 menit dan mode tengah: syarat dan modalnya sendiri, juga
        # selama simulasi.
        self.quick, self.mid = st.quick(cfg), st.middle(cfg)
        self.quick_bet = (cfg.trial_five if trial else 0) or st.QUICK
        self.mid_bet = (cfg.trial_mid if trial else 0) or st.QUICK
        self.learn_left = cfg.max_left  # belajar tetap sepanjang ronde
        self.api = api or Kalshi(cfg.key_id, cfg.key_path)
        self.prices = prices or Binance()
        self.db = store or Store(f"{cfg.data_dir}/kbot.db")
        self.seeds = seeds or {}
        self.learned = self.seeds.get("until", 0)  # bekalnya belajar s.d. sini
        self.series = {}        # ticker seri -> info
        self.assets = {}        # ticker seri -> Asset
        self.feeds = {}         # koin -> Asset; dipakai semua serinya
        self.brains = {}        # kelompok -> Learner, dipakai bersama
        self.scores = {}        # seri -> Score lawan harga pasar
        self.trained = {}       # seri -> jumlah pasar latihan sebelum langsung
        self.returns = {}       # seri -> [(ronde, laba)] sinyal simulasi
        self.mids = {}          # ticker yang dibeli mode tengah -> tutupnya
        self.proof = {}         # kelompok -> [jumlah, rata-rata, t]
        self.ready = ("tunggu", "menunggu simulasi")  # syarat uji uang asli
        self.ready5 = ("aktif", "aktif")  # begitu juga di pasar 5 menit
        self.sent = {}          # hitungan order asli selama uji
        self.checks = {}        # ticker -> order asli yang belum dicocokkan
        self.refused = None     # alasan order asli terakhir ditolak
        self.gates = {}         # seri -> (boleh uang asli, alasan)
        self.sim = {"since": 0, "proof": 0, "proof5": 0}
        self.purse = Score()    # laba simulasi, transaksi demi transaksi
        self.tries = [0, 0]     # order simulasi: dicoba, terisi
        self.markets = {}       # ticker pasar aktif -> Market
        self.books = {}         # ticker -> (waktu, Book) dari REST
        self.stream = None      # sambungan WebSocket; None = tanpa API key
        self.index = {}         # nama harga resmi -> Asset
        self.check_at = 0       # kapan buku REST dicocokkan lagi
        self.results = {}       # ticker -> Market yang sudah selesai
        self.waiting = []       # ticker yang ditunggu hasilnya
        self.martingale = None  # simulasi martingale; False = tidak dipakai
        self.real = None        # martingale dengan uang asli,
        self.purse_at = 0       # kapan modalnya dicek lagi
        self.live_at = {}       # ticker -> kapan TWAP terakhir diambil
        self.scan_at = {}       # seri -> kapan pasar dicari lagi
        self.more = set()       # seri yang dibuka Kalshi sesudah bot menyala
        self.sampled = {}       # ticker -> menit catatan terakhir
        self.notes = {}         # ticker -> isi catatan terakhir
        self.changed = set()    # kelompok yang otaknya belum disimpan
        self.traded = set()     # ticker yang sudah punya sinyal
        self.used = set()       # (5 menit?, ronde) yang dibeli sebelum menyala
        self.looked = {}        # ticker -> {jalur: saat terakhir ditimbang}
        self.missed = {}        # ticker -> (sampai kapan, kenapa batal membeli)
        self.guesses = 0        # tebakan yang dihitung sejak bot menyala
        self.rows = {}          # ticker -> baris dasbor
        self.held = set()       # ticker yang sedang dipegang dengan uang asli
        self.cash = {}          # shard -> saldo uang asli
        self.wallet = None      # saldo asli semua bursa: (kapan, total, isi)
        self.banks = set()      # shard tempat pasar kripto
        self.pool = ThreadPoolExecutor(6)
        self.snap = "{}"        # JSON siap kirim untuk website
        self.saved = 0
        self.stats = {}
        self.brain = "{}"       # JSON isi otak, berubah tiap ada pelajaran
        self.brain_at = 0
        self.beats = {}         # bagian bot -> kapan terakhir kali bekerja
        self.stop = threading.Event()
        self.wake = threading.Event()  # ada data baru: segera hitung ulang

    # --- persiapan ---
    def group(self, series):
        """Kripto berbagi satu otak; komoditas, indeks, forex satu otak lain.

        Pasar 5 menit terpisah: pelajarannya tidak mengubah yang 15 menit.
        """
        info = self.series[series]
        if info["mins"] == 5:
            return LIMA
        return "kripto" if info["avg60"] else "lain"

    def lanes(self, m):
        """Jalur membeli di pasar ini, yang waktunya lebih awal didahulukan.

        Namanya sama dengan kelompoknya. Di lima koin besar ada satu lagi.
        """
        g = self.group(m.series)
        if self.series[m.series]["coin"] in st.MID_COINS:
            return TENGAH, g
        return (g,)

    def rules(self, g):
        """Syarat membeli di satu jalur."""
        return {LIMA: self.quick, TENGAH: self.mid}.get(g, self.cfg)

    def since(self, g):
        """Sinyal sejak kapan yang membuktikan cara membeli sekarang."""
        return self.sim["proof5" if g == LIMA else "proof"]

    def wanted(self, found):
        """Seri yang diikuti menurut ONLY; `BTC` berarti 15 dan 5 menit."""
        only = {x.strip().upper() for x in self.cfg.only.split(",") if x.strip()}
        # Daftar simpanan versi lama belum mengenal pasar 5 menit.
        found = [{"src": s["coin"], "mins": 15, **s} for s in found]
        return [s for s in found
                if not only or only & {s["coin"].upper(), s["src"]}]

    def start(self):
        try:
            found = self.api.short_series()
            self.db.put("series", found)
        except NET as e:
            found = self.db.get("series")
            if not found:
                raise
            log.warning("Daftar seri gagal (%s); pakai yang tersimpan", e)
        for s in self.wanted(found):
            t, coin = s["ticker"], s["src"]
            self.series[t] = s
            if coin not in self.feeds:
                self.feeds[coin] = Asset(s["avg60"], coin)
            self.assets[t] = self.feeds[coin]
            if s["avg60"]:
                self.index[index_name(coin)] = self.assets[t]
            self.scores[t] = Score(self.seeds.get("scores", {}).get(t))
            self.trained[t] = self.scores[t].n
            self.returns[t] = []
        # Bekal yang lebih baru di repo menggantikan otak lama. Yang dipelajari
        # bot ini sesudah bekal itu dibuat, diulang dari catatannya sendiri.
        edition = self.seeds.get("edition", 0)
        newer = edition > (self.db.get("edition") or 0)
        for g in {self.group(t) for t in self.series}:
            seed = self.seeds.get("brains", {}).get("kripto" if g == LIMA else g)
            if seed and g == LIMA:
                # Salinan otak kripto. Ronde 5 menit tidak ada di bekal itu,
                # jadi hitungannya dari nol dan semua catatannya diulang.
                seed = {**seed, "n": 0, "steps": 0}
            state = None if newer and seed else self.db.get(f"brain:{g}")
            self.brains[g] = Learner(state or seed)
            if not state:
                self.relearn(g, self.learned if seed and g != LIMA else 0)
                self.db.put(f"brain:{g}", self.brains[g].state())
        self.db.put("edition", edition)
        for coin, a in self.feeds.items():
            if not a.avg60 or coin.startswith("CRYPTO"):
                continue
            self.beats["utama"] = time.monotonic()  # Binance diam: bukan macet
            try:
                closes = self.prices.closes(coin)
            except NET as e:
                log.warning("Riwayat %s gagal: %s", coin, e)
                continue
            if closes and time.time() / 60 - closes[-1][0] < 5:
                a.seed(closes)
        for t, end, d in self.db.q(
                "SELECT ticker, close_ts, ll_market-ll_bot FROM markets "
                "WHERE ll_bot IS NOT NULL ORDER BY close_ts"):
            t = t.split("-")[0]
            # Ronde yang sudah ada di bekal tidak dihitung dua kali.
            if t in self.scores and (end > self.learned or not self.trained[t]):
                self.scores[t].add(100 * d)
        self.open_account()
        quiet = time.time() - (self.db.one("SELECT MAX(ts) FROM samples") or 0)
        if STUCK < quiet < 1e9:
            log.warning("Bot sempat tidak bekerja %d menit", quiet / 60)
        for g in self.brains:
            for t, o, v in self.db.proof(self.since(g)):
                t = t.split("-")[0]
                if t in self.returns and self.group(t) == g:
                    self.returns[t].append((o, v))
        self.judge()
        self.think()
        # Termasuk order yang sudah dikirim tapi bot keburu mati.
        self.traded = {r[0] for table in ("signals", "trades")
                       for r in self.db.q(f"SELECT ticker FROM {table} "
                                          "WHERE ts>?", time.time() - 7200)}
        self.mids = {t: end for t, end in self.db.q(
            "SELECT ticker, close_ts FROM lanes JOIN markets USING(ticker) "
            "WHERE lane=? AND close_ts>?", TENGAH, time.time() - 7200)}
        self.used = {(is_five(t), r[0]) for t in self.traded - set(self.mids)
                     for r in self.db.q("SELECT close_ts FROM markets "
                                        "WHERE ticker=?", t)}
        self.waiting = self.db.pending(time.time() + 900)
        self.open_martingale()
        for r in self.db.q("SELECT * FROM trades WHERE pnl IS NULL AND "
                           "status IN ('sent','unsure')"):
            self.reconcile(r["id"], r["ticker"], r["side"])
        log.info("Mulai. mode=%s, %d seri, %d dengan harga cepat, "
                 "%d pasar dipelajari", self.cfg.mode, len(self.series),
                 sum(a.fast for a in self.feeds.values()),
                 sum(x.n for x in self.brains.values()))

    def open_martingale(self):
        """Uang mainan atau uang asli, menurut pengaturannya.

        Order asli yang nasibnya belum jelas tetap dibereskan, juga sesudah
        uang aslinya dimatikan.
        """
        c, btc = self.cfg, self.series.get(martingale.SERIES)
        if not btc or c.martingale <= 0:
            self.martingale = False
        if btc and (c.flips or self.db.one(
                "SELECT 1 FROM flips_asli WHERE status IN ('kirim','jawab')")):
            self.real = Real(self.db, self.api, c, btc["rate"], time.time())
        # Hasil ronde uang asli ditunggu berapa lama pun.
        self.waiting += [r[0] for r in self.db.q(
            "SELECT DISTINCT ticker FROM flips_asli JOIN markets USING(ticker) "
            "WHERE result IS NULL") if r[0] not in self.waiting]

    def open_account(self):
        """Saldo simulasi mulai baru kalau PAPER_BALANCE diganti.

        Bukti untung tetap berlaku, kecuali cara membelinya berubah: hasil
        cara lama tidak membuktikan apa pun tentang cara baru.
        """
        sim, now = self.db.get("sim") or {}, time.time()
        if sim.get("start") != self.cfg.paper_balance:
            sim.update(start=self.cfg.paper_balance, since=now)
        c = self.cfg
        rule = (f"{RULE} yakin {c.min_sure} {c.max_left} tiap {st.LOOK} tenang "
                f"{st.CALM} {st.JUMP} tanpa {' '.join(st.SKIP)}"
                if self.stake else RULE)
        if sim.get("rule") != rule:
            sim.update(rule=rule, proof=now)
        q = self.quick
        rule = (f"{RULE} 5 menit {q.min_sure} {q.max_left} tiap {st.LOOK} "
                f"tenang {st.CALM} {st.JUMP}")
        if sim.get("rule5") != rule:
            sim.update(rule5=rule, proof5=now)
        self.db.put("sim", sim)
        self.sim = sim
        self.purse, self.tries = Score(), self.db.get("tries", [0, 0])
        self.sent = self.db.get("sent", {})
        if self.sent.get("from") != self.cfg.trial_from:
            self.sent = {"from": self.cfg.trial_from, "sent": 0, "filled": 0,
                         "checked": 0, "same": 0}
        for r in self.db.q("SELECT pnl FROM trades WHERE mode='paper' AND "
                           "pnl IS NOT NULL AND ts>=? ORDER BY ts",
                           sim["since"]):
            self.purse.add(r[0])

    def judge(self):
        """Nilai ulang: sudah terbukti untung? pasar mana boleh uang asli?"""
        for g in self.brains:
            ts = [t for t in self.series if self.group(t) == g]
            pairs = sorted((r for t in ts for r in self.returns[t]),
                           key=lambda r: r[0])
            n = len(pairs)
            self.proof[g] = [n, sum(v for _, v in pairs) / max(n, 1),
                             st.evidence(pairs)]
            if g == "kripto":
                self.ready = st.trial_gate(pairs, self.cfg)
            elif g == LIMA:
                self.ready5 = st.quick_gate(pairs)
            for t in ts:
                self.gates[t] = st.gate(
                    pairs, [v for _, v in self.returns[t]], self.cfg)

    def relearn(self, g, since=0):
        """Ulangi semua pelajaran di database dari ronde sesudah `since`."""
        brain = self.brains[g]
        done = [r for r in self.db.q(
            "SELECT ticker, close_ts, result FROM markets "
            "WHERE result IN ('yes','no') AND close_ts>? ORDER BY close_ts",
            since)
            if r["ticker"].split("-")[0] in self.series
            and self.group(r["ticker"].split("-")[0]) == g]
        size = Counter(r["close_ts"] for r in done)
        for r in done:
            self.beats["utama"] = time.monotonic()
            notes = []
            for s in self.db.q("SELECT * FROM samples WHERE ticker=? "
                               "ORDER BY ts", r["ticker"]):
                x, p, left = json.loads(s["x"]), s["p_model"], r["close_ts"] - s["ts"]
                if len(x) == 5:  # catatan versi lama: tanpa skala dan arus
                    p = clamp(norm_cdf(NORMAL.inv_cdf(clamp(p)) * brain.scale))
                    x = features(s["p_market"], p, x[2], left)
                notes.append((x, self.secs(g, left), p))
            for a, b in zip(notes, notes[1:]):
                brain.learn_move(a[:2], b[:2], size[r["close_ts"]])
            brain.learn_end([n[0] for n in notes], [n[2] for n in notes],
                            int(r["result"] == "yes"), size[r["close_ts"]])
        self.changed.add(g)

    @staticmethod
    def secs(g, left):
        """Detik gerak acak yang masih menentukan hasil."""
        return max(0.0, left) if g == "lain" else eff_seconds(left)

    # --- pekerjaan jaringan (thread) ---
    def do_ticks(self):
        fast = {coin: a for coin, a in self.feeds.items() if a.fast}
        if not fast:
            return
        px = self.prices.prices(list(fast))
        now = time.time()
        for coin, p in px.items():
            fast[coin].on_tick(p, now)
        self.wake.set()

    def do_flow(self):
        """Arus beli/jual di Binance: siapa yang lebih agresif 2 menit ini."""
        for coin, a in list(self.feeds.items()):
            if a.fast:
                try:
                    a.flow = time.time(), self.prices.flow(coin)
                except NET as e:
                    log.debug("Arus %s gagal: %s", coin, e)

    def do_cash(self):
        """Saldo uang asli disiapkan di latar supaya order tak menunggu.

        Hanya bursa yang pasarnya boleh dibeli: yang lain bisa saja kosong,
        dan Kalshi membatasi pertanyaan saldo satu kali per detik.
        """
        if self.cfg.mode == "live":
            for i in {m.exchange_index for m in self.open_markets(time.time())
                      if any(self.permit(m, g)[0] for g in self.lanes(m))
                      or self.cfg.flips and m.series == martingale.SERIES}:
                self.cash[i] = self.api.balance(i)

    def do_wallet(self):
        """Saldo asli untuk dilihat pemiliknya; order memakai `cash`."""
        if self.api.key:
            self.wallet = (time.time(), *self.api.wallet())

    def open_markets(self, now):
        return [m for m in list(self.markets.values())
                if m.open_ts <= now < m.close_ts]

    def on_index(self, name, *tick):
        """Harga resmi dari WebSocket."""
        if name in self.index:
            self.index[name].on_index(*tick)

    def book(self, ticker):
        """(kapan, Book) terbaru: WebSocket kalau sehat, kalau tidak REST."""
        live = self.stream and self.stream.book(ticker)
        return live or self.books.get(ticker, (0, None))

    def do_books(self):
        """Buku order lewat REST. Yang sudah datang lewat WebSocket cukup
        dicocokkan tiap 5 detik."""
        now, ws = time.time(), self.stream
        ts = [m.ticker for m in self.open_markets(now)]
        if ws:
            ws.want = frozenset(ts)
            need = [t for t in ts if not ws.steady(t)]
            if now < self.check_at:
                ts = need
            else:
                self.check_at = now + 5
            if not ts:
                return
        for i in range(0, len(ts), 100):
            asked = time.time()
            for t, b in self.api.books(ts[i:i + 100]).items():
                self.books[t] = (time.time(), b)
                if ws:
                    ws.check(t, b, asked)
        self.wake.set()

    def do_live(self):
        """Ambil TWAP Kalshi; lebih sering di menit terakhir.

        Pasar 15 dan 5 menit dari koin yang sama mendapat jawaban yang sama,
        jadi cukup ditanyakan sekali, lewat yang ronde terpanjang.
        """
        now, coins, due = time.time(), {}, []
        for m in self.open_markets(now):
            if m.strike is not None:
                coins.setdefault(self.series[m.series]["src"], []).append(m)
        for ms in coins.values():
            m = max(ms, key=lambda m: m.close_ts - m.open_ts)
            if self.assets[m.series].solid(now):
                every = 300.0  # harga resminya sudah datang lewat WebSocket
            elif min(x.close_ts for x in ms) - now < 75:
                every = 3.0
            else:
                every = self.cfg.live_every
            if now - self.live_at.get(m.ticker, 0) >= every:
                due.append((self.live_at.get(m.ticker, 0), m))
        due.sort(key=lambda x: x[0])
        for _, m in due[:4]:
            self.live_at[m.ticker] = now
        list(self.pool.map(self._live_one, [m for _, m in due[:4]]))

    def _live_one(self, m):
        a = self.assets[m.series]
        before = a.sure
        try:
            a.on_live(self.api.live(m.event))
        except NET as e:
            log.debug("TWAP %s gagal: %s", m.ticker, e)
        if a.sure != before:
            log.info("Harga resmi %s dari WebSocket %s (beda %.3f bp, geser %d)",
                     self.series[m.series]["src"], "cocok; dipakai" if a.sure
                     else "tidak cocok lagi; kembali ke REST", a.off * 1e4,
                     a.shift)

    def do_markets(self):
        """Cari pasar baru, lengkapi target, ambil hasil."""
        now = time.time()
        active = {m.series for m in self.open_markets(now)}
        seen = {m.series for m in list(self.markets.values())}
        due = sorted((t for t in self.series if t not in active
                      and now >= self.scan_at.get(t, 0)),
                     key=lambda t: self.series[t]["mins"])
        # Yang rondenya baru berganti didahulukan; yang libur bisa menunggu.
        due = ([t for t in due if t in seen] or due)[:12]
        for t, ms in zip(due, self.pool.map(self._scan, due)):
            if ms is None:
                self.scan_at[t] = now + 2
                continue
            fresh = [m for m in ms if m.open_ts <= now < m.close_ts]
            for m in fresh:
                self.markets[m.ticker] = m
            # Baru saja aktif -> cek cepat; tutup (akhir pekan) -> jarang: tepat
            # setelah pergantian ronde, dan di tengah ronde 5 menit supaya tak
            # berebut dengan awal dan akhirnya. Kripto tidak pernah libur: kalau
            # kosong, ronde barunya hanya belum tampil di daftar Kalshi. Itu
            # biasa saat bot dinyalakan tepat di pergantian ronde.
            quick = fresh or t in seen or self.series[t]["avg60"]
            span = 60 * self.series[t]["mins"]
            edge = (now // span + 1) * span  # ronde berikutnya dibuka
            wait = 2 if now % span < 60 else 20
            self.scan_at[t] = (min(now + wait, edge) if quick else min(
                ((now - 90) // 300 + 1) * 300 + 90, edge + 5))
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
                for d in (self.markets, self.books, self.live_at, self.notes,
                          self.sampled, self.rows, self.looked, self.missed,
                          self.mids):
                    d.pop(t, None)

    def do_series(self):
        """Tiap jam: apakah Kalshi membuka seri baru, misalnya ETH 5 menit?"""
        now = time.time()
        if now < self.scan_at.setdefault("seri", now + 3600):
            return
        self.scan_at["seri"] = now + 3600
        self.api.cats.clear()
        self.more = {s["ticker"] for s in self.wanted(self.api.short_series())
                     } - set(self.series)

    def _scan(self, series):
        try:  # sekali saja, supaya tak menahan yang lain; diulang 2 detik lagi
            return self.api.markets(series, "open", 20, "", 1)[0]
        except NET as e:
            log.debug("Cari %s gagal: %s", series, e)
            return None

    # --- keputusan (thread utama) ---
    def step(self, at=None):
        now = at or time.time()
        done = list(self.results)
        for t in done:
            self.finish(self.results.pop(t))
        if done:
            self.judge()
            self.think()
        if self.checks:
            self.recheck(now)
        for m in self.open_markets(now):
            try:
                # Order di pasar sebelumnya bisa makan waktu satu detik.
                self.evaluate(m, at or time.time())
            except NET as e:
                log.warning("%s: %s", m.ticker, e)
        if self.martingale is not False or self.real:
            try:
                self.gamble(at or time.time(), done)
            except Exception:  # tak boleh menghentikan pembelian yang lain
                log.exception("Martingale berhenti")
                self.martingale = False
                if self.real:
                    self.real.fail()
        if self.changed and now - self.brain_at > 5:
            for g in self.changed:
                self.db.put(f"brain:{g}", self.brains[g].state())
            self.changed.clear()
            self.think()

    def peers(self, m):
        """Banyak pasar sekelompok yang dipelajari di ronde yang sama."""
        near = [r[0].split("-")[0] for r in self.db.q(
            "SELECT ticker FROM markets WHERE close_ts=?", m.close_ts)]
        g = self.group(m.series)
        return max(1, sum(self.group(s) == g for s in near if s in self.series))

    def evaluate(self, m, now):
        info = self.series[m.series]
        a = self.assets[m.series]
        g = self.group(m.series)
        c = self.rules(g)
        left = m.close_ts - now
        spot, twap = a.spot(now), a.twap60(now)
        at, book = self.book(m.ticker)
        fresh = book is not None and now - at < 5
        # Yang ditampilkan harga resmi apa adanya; yang dihitung (`spot`) sudah
        # memperkirakan geraknya sejak itu.
        exact = a.direct(now)
        row = {"coin": info["coin"], "mins": info["mins"], "name": m.name,
               "close": m.close_ts, "strike": m.strike, "digits": m.digits,
               "spot": a.index[1] if exact else spot, "exact": exact,
               "twap": twap, "avg60": a.avg60,
               "up": book.yes_asks[0][0] if fresh and book.yes_asks else None,
               "down": book.no_asks[0][0] if fresh and book.no_asks else None,
               "traded": m.ticker in self.traded,
               "why": "data" if m.strike else "target"}
        mid = TENGAH in self.lanes(m)
        if mid:
            row["mid"] = row["why"]
        self.rows[m.ticker] = row
        sigma = a.vol.sigma
        lean = book.lean if fresh else None
        if lean is None or not (m.strike and spot and sigma):
            return
        avg, rest = None, left
        if a.avg60:  # hasilnya rata-rata detik ke-60 s.d. ke-1 sebelum tutup
            rest = left - 1
            if rest < AVG:
                avg = a.mean(m.close_ts - 1 - AVG, now, now)
        brain = self.brains[g]
        calm = sigma / brain.scale  # volatilitas yang sudah dikoreksi pengalaman
        model = clamp(fair_prob(spot, m.strike, calm, rest, avg, a.avg60))
        mom, push = a.momentum(now), a.push(now)
        x = features(lean, model, mom, left, push)
        p, sd = brain.predict(x)
        self.guesses += 1
        if g == "kripto":  # buka 24 jam: selalu ada yang bisa ditebak
            self.beats["tebakan kripto"] = time.monotonic()
        mean, move = outlook(spot, calm, rest, avg, a.avg60)
        bets = {s: [round(w, 4), round(unit, 4)] for s, w, unit, _ in
                st.options(book, p, sd, c, info["rate"])}
        row.update(
            market=lean, model=round(model, 4), bot=round(p, 4),
            push=[round(v, 4) for v in brain.explain(x)],
            doubt=round(abs(p - sigmoid(logit(p) - sd)), 4),
            gap=round(mean - m.strike, m.digits + 1),
            move=round(move, m.digits + 1), flow=round(push, 3),
            mom=round(mom * sigma * math.sqrt(300) * 100, 4),
            bets=[bets.get("yes"), bets.get("no")],
            why=self.reason(m, book, left, bets, now, g))
        if mid:
            row["mid"] = self.reason(m, book, left, bets, now, TENGAH)
        if book.mid is None or book.spread > 0.10:
            return  # harga pasar tak jelas: jangan dipelajari atau dibeli
        minute = int(left // 60)
        early = 285 if info["mins"] == 5 else self.learn_left
        if minute != self.sampled.get(m.ticker) and 30 <= left <= early:
            self.sampled[m.ticker] = minute
            self.track(m)
            self.db.q("INSERT INTO samples VALUES(?,?,?,?,?,?)", m.ticker, now,
                      json.dumps([round(v, 6) for v in x]), book.mid, model, p)
            note, last = (x, self.secs(g, left)), self.notes.get(m.ticker)
            self.notes[m.ticker] = note
            if last:
                brain.learn_move(last, note, self.peers(m))
                self.changed.add(g)
        # Satu kesempatan per menit (mode yakin: per 30 detik), tepat setelah
        # waktunya berganti: begitulah cara membeli ini diuji. Kalau ditimbang
        # tiap detik, bot membeli 3-5 kali lebih sering karena getaran sesaat,
        # dan tiap pembelian ada ongkosnya. Datanya harus baru: keunggulannya
        # hilang dalam 1-2 detik.
        if now - at > 1 or a.fast and now - a.tick_at > 1:
            return
        seen = self.looked.setdefault(m.ticker, {})
        for g in self.lanes(m):
            c = self.rules(g)
            step = st.LOOK if self.strict(g) else 60
            slot, rest = divmod(left, step)
            if rest > step - 5 and slot != seen.get(g) \
                    and c.min_left <= left <= c.max_left \
                    and m.ticker not in self.traded and not self.closed(m, g):
                seen[g] = slot
                self.maybe_trade(m, book, p, sd, now, info["rate"], g)

    def strict(self, g):
        """Jalur ini membeli dengan cara mode yakin?"""
        return g == LIMA or bool(self.stake) and g != TENGAH

    def gamble(self, now, done):
        """Martingale di BTC 15 menit. done: pasar yang hasilnya baru keluar.

        Dijalankan sesudah semua pasar ditimbang, jadi yang lain didahulukan.
        """
        g, btc = self.martingale, martingale.SERIES
        m = next((m for m in self.open_markets(now) if m.series == btc), None)
        at, book = self.book(m.ticker) if m else (0, None)
        if now - at > 1:
            book = None  # harganya sudah lama: coba lagi sebentar lagi
        if self.real:
            self.wager(m, book, now, done)
            if self.real.on:
                return  # uang mainannya menunggu
        if g is False:
            return
        if not g:
            g = self.martingale = martingale.Martingale(
                self.db, self.cfg.paper_balance, self.cfg.martingale,
                self.series[btc]["rate"], now)
            # Hasil yang tertunda tetap ditunggu walau bot lama tidak menyala.
            if g.open and g.open["ticker"] not in self.waiting:
                self.waiting.append(g.open["ticker"])
        elif g.open and g.open["ticker"] in done:
            g.finish()
        if book:
            g.look(m.ticker, book, now)
        if g.open and (not m or m.ticker != g.open["ticker"]):
            return g.cancel(now)  # ronde sebelumnya belum ada hasilnya
        deal = book and g.plan(book, m.close_ts - now)
        if deal:
            self.track(m)
            g.buy(m, now, deal)

    def wager(self, m, book, now, done):
        """Martingale dengan uang asli: batas rugi hari ini dan saldonya di sini,
        aturan membelinya di martingale_asli.py."""
        g = self.real
        if g.broken:
            return
        if book:  # dilihat terus, juga selama menunggu nasib order
            g.look(m.ticker, book, now)
        if not g.follow(now, done) or not book or m.ticker in g.skip:
            return
        if g.deals and g.deals[0]["ticker"] != m.ticker:
            return  # ronde sebelumnya belum ada hasilnya
        cash = self.cash.get(m.exchange_index)
        if not g.deals:
            if cash is None:
                return
            if now >= self.purse_at:  # tiap 10 detik: masih terbayar?
                self.purse_at, need = now + 10, g.least()
                g.halt("hari" if need > self.day_left("live", now) else
                       "saldo" if need > cash else None)
        # Flip pengaman hanya mengurangi rugi: boleh walau batas hari ini sudah
        # tercapai, atau saldonya sedang tidak terbaca.
        deal = g.next_order(book, m.close_ts - now, m.snap,
                            lambda: min(cash or 0, self.day_left("live", now)))
        if deal:
            self.track(m)
            if cash is not None:
                self.cash[m.exchange_index] = cash - max(0.0, g.cash(deal))
            g.buy(m, now, deal)

    def closed(self, m, g):
        """Mode yakin: satu pasar per ronde. -> alasan tidak boleh

        Ronde 5 menit dan 15 menit yang tutup bersamaan tidak saling menutup,
        begitu juga mode tengah, yang punya batasnya sendiri.
        """
        if g == TENGAH:
            n = sum(end == m.close_ts and (t in self.traded or t in self.checks)
                    for t, end in list(self.mids.items()))
            return "ronde" if n >= st.PER_ROUND else None
        if not self.strict(g):
            return None
        if g == "lain":
            return "kripto"
        if self.series[m.series]["coin"] in st.SKIP:
            return "ramai"
        taken = (g == LIMA, m.close_ts) in self.used or any(
            x.close_ts == m.close_ts and self.group(x.series) == g
            and (t in self.traded or t in self.checks) and t not in self.mids
            for t, x in list(self.markets.items()))
        return "ronde" if taken else None

    def reason(self, m, book, left, bets, now, g):
        """Kenapa bot masuk atau tidak saat ini (kode untuk website)."""
        c = self.rules(g)
        if m.ticker in self.traded:
            return "masuk"
        if self.closed(m, g):
            return self.closed(m, g)
        until, why = self.missed.get(m.ticker, (0, ""))
        if now < until:
            return why
        if left > c.max_left:
            return "awal"
        if left < c.min_left:
            return "akhir"
        if book.mid is None:
            return "tipis"
        if book.spread > c.max_spread:
            return "lebar"
        bets = {s: b for s, b in bets.items() if b[0] >= c.min_sure}
        if not bets:
            return "ragu"
        asks = {"yes": book.yes_asks, "no": book.no_asks}
        good = [price_for(asks[s], 1) for s, (w, unit) in bets.items()
                if w - unit >= c.min_edge]
        if not good:
            return "kurang"
        inside = any(c.min_price <= x <= c.max_price for x in good)
        return "siap" if inside else "batas"

    def track(self, m):
        self.db.add_market(m)
        if m.ticker not in self.waiting:
            self.waiting.append(m.ticker)

    # --- transaksi ---
    def paper_cash(self):
        since = self.sim["since"]
        return (self.cfg.paper_balance + self.db.total("paper", since)
                - self.db.open_risk("paper", since))

    def day_left(self, mode, now):
        """Sisa batas rugi hari ini, posisi terbuka dihitung rugi penuh.

        Batas ini untuk semua uang asli bersama, termasuk martingale.
        """
        since = self.sim["since"] if mode == "paper" else 0
        today = max(since, day_start(now, self.cfg.tz))
        left = (self.cfg.daily_loss_usd + self.db.total(mode, today)
                - self.db.open_risk(mode, since))
        if mode == "live":
            left += self.db.flipped(today) - self.db.flip_risk()
        return left

    def room(self, mode, now):
        """Yang masih boleh hilang di pembelian berikutnya."""
        left = self.day_left(mode, now)
        if mode == "live" and self.cfg.trial_usd > 0:
            left = min(left, self.trial_left())
        return left

    def trial_left(self):
        """Sisa batas rugi uji uang asli. Order baru tak pernah melewatinya."""
        return (self.cfg.trial_usd + self.db.total("live", self.cfg.trial_from)
                - self.db.open_risk("live"))

    def bet(self, g="kripto"):
        """Modal untuk ronde ini selama uji uang asli; None = tanpa uji.

        Pasar 5 menit dan mode tengah selalu memakai modal tetapnya sendiri.
        Modal tumbuh: bagian tetap dari sisa batas rugi. Naik sesudah untung,
        turun sesudah rugi. Yang ditambahkan hanya untung yang sudah didapat,
        jadi uang sendiri yang bisa hilang tetap sebesar batas rugi awal.
        """
        if g in (LIMA, TENGAH):
            return self.quick_bet if g == LIMA else self.mid_bet
        if not (self.stake and self.cfg.trial_grow):
            return self.stake
        return min(st.GROW * max(0.0, self.trial_left()),
                   self.cfg.daily_loss_usd)

    def permit(self, m, g):
        """Boleh memakai uang asli di jalur ini? -> (boleh, alasan)"""
        c = self.cfg
        on = {LIMA: c.trial_five, TENGAH: c.trial_mid}.get(g, c.trial_main)
        if c.trial_usd <= 0:
            if g != TENGAH and not c.martingale_usd:
                return self.gates[m.series]
            on = 0  # hanya lewat perintah `kbot asli`, dengan batas rugi
        if g == "lain":
            return False, "uji uang asli hanya untuk kripto"
        if not on:
            return False, "uang asli tidak dinyalakan di jalur ini"
        if g == TENGAH:
            return True, "aktif"  # remnya batas rugi
        state, why = self.ready5 if g == LIMA else self.ready
        return state == "aktif", why

    def maybe_trade(self, m, book, p, sd, now, rate, g):
        if m.ticker in self.checks:
            return  # order asli sebelumnya di pasar ini belum dicocokkan
        # Bukti tetap dikumpulkan walau saldo simulasi hampir habis. Selama uji
        # uang asli, simulasi membeli dengan modal yang sama.
        real = self.cfg.mode == "live"
        s = st.decide(book, p, sd, self.rules(g), rate,
                      max(self.paper_cash(), 50.0), self.bet(g), m.snap)
        if not s or self.strict(g) and self.jumpy(m, book, s.side, now):
            return
        ok, why = self.permit(m, g)
        self.track(m)
        self.db.q("INSERT OR REPLACE INTO lanes VALUES(?,?)", m.ticker, g)
        self.mids.pop(m.ticker, None)
        if g == TENGAH:
            self.mids[m.ticker] = m.close_ts
        got = (self.live_buy(m, book, p, sd, now, rate, g) if real and ok
               else None)
        if got is None:
            # Simulasi jujur: tanya buku TERBARU. Harga sudah pergi = lolos.
            # Permintaan ini selama order sungguhan di jalan, dan harganya harus
            # masih ada sesudahnya di buku WebSocket. Dipilih yang terburuk.
            late = self.api.books([m.ticker]).get(m.ticker)
            live = self.stream and self.stream.book(m.ticker)
            fills = [st.fill(b, s) for b in (late, live and live[1]) if b]
            got = (min(fills, key=lambda f: (f[0], -f[1])) if late
                   else (0, 0.0))
        n, avg = got  # yang terbeli dengan uang asli ditiru persis
        self.tries = [self.tries[0] + 1, self.tries[1] + (n > 0)]
        self.db.put("tries", self.tries)
        if not n:
            log.info("LOLOS %s %s @%.3f", m.ticker, s.side, s.price)
            self.missed[m.ticker] = now + 3, "lolos"
            return
        self.traded.add(m.ticker)
        self.db.q("INSERT INTO signals VALUES(?,?,?,?,?,NULL)", m.ticker, now,
                  s.side, avg, s.p)
        log.info("SINYAL %s %s @%.3f p=%.3f untung=%.3f | gerbang: %s",
                 m.ticker, s.side, avg, s.p, s.edge, why)
        fees = fee(avg, n, rate)
        if n * avg + fees <= min(self.room("paper", now), self.paper_cash()):
            self.db.q("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                      uuid.uuid4().hex, m.ticker, now, "paper", s.side, n,
                      avg, fees, s.p, "filled")

    def jumpy(self, m, book, side, now):
        """Mode yakin: lewati kalau harga belinya baru saja melonjak.

        Harga sekarang dibandingkan dengan pembelian pertama (siapa pun) di
        sisi yang sama selama `CALM` detik terakhir. Kalau catatannya gagal
        diambil, permintaannya memunculkan kesalahan jaringan dan bot tidak
        membeli di menit ini.
        """
        price = (book.yes_asks if side == "yes" else book.no_asks)[0][0]
        paid = self.api.prints(m.ticker, side, now - st.CALM)
        gain = price - paid[0] if paid else 0.0
        if gain > st.JUMP - 1e-6:
            log.info("DILEWATI %s %s @%.3f: harganya baru naik %.1f sen",
                     m.ticker, side, price, gain * 100)
            self.missed[m.ticker] = now + 20, "naik"
        elif time.time() - now > 1:  # jawabannya lama: harganya sudah basi
            self.missed[m.ticker] = now + 3, "lolos"
        else:
            return False
        return True

    def live_buy(self, m, book, p, sd, now, rate, g):
        """Kirim order asli -> (jumlah, harga rata-rata) yang terbeli.

        Jumlah 0 = tidak terisi, coba lagi. None = tidak ada order asli (saldo,
        batas rugi, atau ditolak), jadi hasilnya dinilai lewat simulasi.
        """
        i = m.exchange_index
        cash = self.cash.get(i)
        if cash is None:
            cash = self.api.balance(i)
        s = st.decide(book, p, sd, self.rules(g), rate, cash, self.bet(g),
                      m.snap)
        if not s:
            log.warning("Saldo live kurang di shard %d ($%.2f)", i, cash)
            return None
        unit = s.price + rate * s.price * (1 - s.price)
        room = self.room("live", now)
        n = min(s.count, int(min(room, cash) / unit))
        if n < 1:
            log.warning("Order asli dilewati: saldo $%.2f, sisa batas rugi "
                        "$%.2f, perlu $%.2f", cash, room, unit)
            return None
        self.cash[i] = cash - n * unit
        self.traded.add(m.ticker)
        tid = uuid.uuid4().hex
        # Dicatat SEBELUM dikirim, supaya crash/timeout tak bikin order ganda.
        self.db.q("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,NULL)", tid,
                  m.ticker, now, "live", s.side, n, s.price,
                  fee(s.price, n, rate), s.p, "sent")
        try:
            got, price, fees = self.api.buy(m.ticker, s.side, n, s.price, tid,
                                            i)
        except Exception as e:
            if isinstance(e, KalshiError) and e.refused:
                log.error("Order ditolak: %s", e)
                self.refused = e.reason
                self.close_empty(tid)
                return None
            log.error("Hasil order tak jelas: %s", e)
            filled = self.reconcile(tid, m.ticker, s.side)
            self.count(sent=1, filled=filled)
            return tuple(self.db.q("SELECT count, price FROM trades WHERE id=?",
                                   tid)[0]) if filled else None
        self.refused = None
        self.count(sent=1, filled=got > 0)
        self.checks[m.ticker] = (now + 1, tid, s.side, (got, price, fees), 1)
        if got <= 0:  # boleh dicoba lagi, setelah dicocokkan
            log.info("Order live tidak terisi")
            self.traded.discard(m.ticker)
            self.cash[i] = cash
            return 0, 0.0
        self.db.q("UPDATE trades SET count=?,price=?,fees=?,status='filled' "
                  "WHERE id=?", got, price, fees, tid)
        log.info("ORDER LIVE %s %s %g @%.3f", m.ticker, s.side, got, price)
        return got, price

    def count(self, **more):
        for k, v in more.items():
            self.sent[k] += v
        self.db.put("sent", self.sent)

    def recheck(self, now):
        """Cocokkan order asli dengan catatan transaksi Kalshi.

        Order berikutnya di pasar yang sama menunggu ini. Tanpanya, satu
        jawaban "tidak terisi" yang keliru membuat bot membeli terus. Selama
        belum jelas, modalnya tetap dihitung terpakai.
        """
        for t, (due, tid, side, said, tries) in list(self.checks.items()):
            if now < due:
                continue
            try:
                real, clear = self.api.outcome(t, side, tid), tries >= 5
            except NET as e:
                log.warning("Cek order gagal: %s", e)
                real, clear = None, False
            if real is None and not clear:  # belum tercatat, atau tak terbaca
                self.checks[t] = (now + (2 if tries < 5 else 20), tid, side,
                                  said, tries + 1)
                continue
            del self.checks[t]
            if real is None:
                log.warning("Order %s tidak ada di catatan Kalshi", t)
                self.traded.add(t)  # jangan menumpuk order yang tak terbaca
            else:
                # Jawaban order hanya memuat rata-rata per kontrak.
                near = 2e-4 * max(1.0, real[0])
                same = all(abs(a - b) < near for a, b in zip(real, said))
                self.count(checked=1, same=same,
                           filled=(real[0] > 0) - (said[0] > 0))
                if not same:
                    log.error("Order %s: jawaban %s, catatan %s", t, said, real)
            n, price, fees = real or said
            if n > 0:
                self.traded.add(t)
                self.db.q("UPDATE trades SET count=?,price=?,fees=?,"
                          "status='filled' WHERE id=?", n, price, fees, tid)
            else:
                self.db.q("DELETE FROM trades WHERE id=?", tid)

    def close_empty(self, tid):
        self.db.q("UPDATE trades SET count=0,fees=0,pnl=0,status='empty' "
                  "WHERE id=?", tid)

    def reconcile(self, tid, ticker, side):
        """Jawaban order hilang: tanya bursa. -> True kalau (mungkin) terisi.

        Yang dicari order itu sendiri, bukan posisi pasarnya: pengguna bisa
        saja punya posisi sendiri di pasar yang sama.
        """
        for i in range(4):
            time.sleep(1 + i)
            try:
                found = self.api.outcome(ticker, side, tid)
            except NET as e:
                log.warning("Cek order gagal: %s", e)
                continue
            if found and found[0] > 0:
                self.db.q("UPDATE trades SET count=?,price=?,fees=?,"
                          "status='filled' WHERE id=?", *found, tid)
                return True
            # Belum tercatat? Daftar order Kalshi bisa terlambat sebentar.
            if found or i == 3:
                self.close_empty(tid)
                return False
        self.db.q("UPDATE trades SET status='unsure' WHERE id=?", tid)
        log.error("Order %s belum pasti; cek manual di Kalshi", ticker)
        return True

    # --- hasil & belajar ---
    def finish(self, m):
        t = m.ticker
        self.checks.pop(t, None)
        if self.db.one("SELECT result FROM markets WHERE ticker=?", t):
            return
        y = 1 if m.result == "yes" else 0
        rows = self.db.q("SELECT * FROM samples WHERE ticker=? ORDER BY ts", t)
        brain = None
        if m.series in self.series:
            g = self.group(m.series)
            brain = self.brains[g]
            brain.learn_end([json.loads(r["x"]) for r in rows],
                            [r["p_model"] for r in rows], y, self.peers(m))
        n = len(rows)
        lm = sum(logloss(r["p_market"], y) for r in rows) / n if n else None
        lb = sum(logloss(r["p_bot"], y) for r in rows) / n if n else None
        if n and m.series in self.scores:
            self.scores[m.series].add(100 * (lm - lb))
        rate = self.series.get(m.series, {}).get("rate", 0.07)
        self.db.q("BEGIN")
        if brain:
            self.db.put(f"brain:{g}", brain.state())
        self.db.q("UPDATE markets SET result=?,ll_market=?,ll_bot=? "
                  "WHERE ticker=?", m.result, lm, lb, t)
        for s in self.db.q("SELECT * FROM signals WHERE ticker=?", t):
            ret = st.shadow_return(s["price"], rate, s["side"] == m.result)
            self.db.q("UPDATE signals SET ret=? WHERE ticker=?", ret, t)
            lane = self.db.one("SELECT lane FROM lanes WHERE ticker=?", t)
            if brain and lane != TENGAH and s["ts"] >= self.since(g):
                self.returns[m.series].append((m.close_ts, ret))
        for r in self.db.q("SELECT * FROM trades WHERE ticker=? AND pnl IS NULL",
                           t):
            v = st.pnl(r["side"], r["count"], r["price"], r["fees"], m.result)
            self.db.q("UPDATE trades SET pnl=? WHERE id=?", v, r["id"])
            if r["mode"] == "paper" and r["ts"] >= self.sim["since"]:
                self.purse.add(v)
            log.info("HASIL %s %s %s: $%+.2f", r["mode"], t, m.result, v)
        self.db.q("COMMIT")
        if t in self.waiting:
            self.waiting.remove(t)

    # --- dasbor ---
    def think(self):
        """Isi otak untuk website: koreksi, skor, rapor, pelajaran terakhir."""
        brains = {g: {
            "n": x.n, "steps": x.steps, "scale": round(x.scale, 3),
            "beliefs": {k: [round(v, 4) for v in b]
                        for k, b in x.beliefs().items()}}
            for g, x in self.brains.items()}
        coins = {self.series[t]["coin"]: {
            "group": self.group(t), "trained": self.trained[t],
            "score": {**s.state(), "t": round(s.t, 2)},
            "gate": self.gates[t]} for t, s in self.scores.items()}
        recent = [dict(r) for r in self.db.q(
            "SELECT ticker, close_ts, result, ll_market, ll_bot FROM markets "
            "WHERE ll_bot IS NOT NULL ORDER BY close_ts DESC, ticker LIMIT 18")]
        self.brain_at = time.time()
        self.brain = json.dumps(
            {"brains": brains, "coins": coins, "recent": recent,
             "proof": self.proof, "days": self.report(), "tries": self.tries,
             "purse": {"start": self.cfg.paper_balance, **self.purse.state()}},
            separators=(",", ":"))

    def report(self):
        """Rapor harian (waktu setempat): pasar, skor, transaksi, laba.

        Selama uang asli menyala, transaksi dan labanya yang uang asli.
        """
        now, real = time.time(), self.cfg.real
        zone = dt.datetime.fromtimestamp(now, ZoneInfo(self.cfg.tz))
        shift = zone.utcoffset().total_seconds()
        days = {}
        for d, n, v in self.db.q(
                "SELECT CAST((close_ts+?)/86400 AS INT), COUNT(*), "
                "SUM(ll_market-ll_bot) FROM markets WHERE ll_bot IS NOT NULL "
                "AND close_ts>? GROUP BY 1", shift, now - 14 * 86400):
            days[d] = [n, round(100 * v, 1), 0, 0.0]
        for d, n, v in self.db.daily(real, shift, max(
                0 if real else self.sim["since"], now - 14 * 86400)):
            days.setdefault(d, [0, 0.0, 0, 0.0])[2:] = [n, round(v, 2)]
        return [[d * 86400, *days[d]] for d in sorted(days, reverse=True)]

    def publish(self, now):
        live = {m.ticker for m in self.open_markets(now)}
        rows = {t: r for t, r in list(self.rows.items()) if t in live}
        if self.cfg.real:  # tanda "sudah masuk" hanya untuk uang asli
            for t, r in rows.items():
                r["traded"] = t in self.held
        smart = {self.series[t]["coin"]: {
            "gate": self.gates[t][0], "sig": len(r)}
            for t, r in self.returns.items() if t in self.series}
        books = {t: self.book(t) for t in live}
        ages = [now - at for at, b in books.values() if b]
        view = {"ts": now, "smart": smart, "series": len(self.series),
                "learned": sum(x.n for x in self.brains.values()),
                "steps": sum(x.steps for x in self.brains.values()),
                "guesses": self.guesses, "rows": list(rows.values()),
                "lag": max(ages) if ages else None,
                "ws": self.stream.info() if self.stream else None,
                "pnl": self.floating(books, now),
                "trial": self.stats.get("trial")}
        if now - self.saved >= 1:  # untuk dasbor terminal; hemat tulis disk
            self.saved = now
            game = self.stats.get("martingale")
            self.db.put("view", {**view, "wallet": self.owned(),
                                 "martingale": game and game["now"]})
        if now - self.stats.get("at", 0) >= 2:
            self.stats = self.summary(now)
        full = []
        for t, r in rows.items():
            at, b = books[t]
            ok = b is not None and now - at < 5
            full.append({**r, "ticker": t,
                         "asks": b.yes_asks[:6] if ok else [],
                         "nos": b.no_asks[:6] if ok else [],
                         "depth": [round(sum(q for _, q in b.yes_asks)),
                                   round(sum(q for _, q in b.no_asks))]
                         if ok else [0, 0]})
        snap = {**view, "rows": full, "stats": self.stats}
        if self.cfg.web_saldo:  # website terbuka untuk umum
            snap["wallet"] = self.owned()
        self.snap = json.dumps(snap, separators=(",", ":"))

    def owned(self):
        """Saldo asli untuk dasbor: seluruhnya, dan yang di bursa kripto."""
        if not self.wallet:
            return None
        at, total, each = self.wallet
        self.banks = {m.exchange_index for m in list(self.markets.values())
                      if self.group(m.series) != "lain"} or self.banks
        here = [each[i] for i in self.banks if i in each]
        return {"at": at, "total": total, "here": sum(here) if here else None}

    def flips(self):
        """Martingale yang ditampilkan: uang asli kalau menyala.

        Yang uang mainan hanya kalau tidak ada uang asli sama sekali.
        """
        c = self.cfg
        return (self.real if c.flips else not c.real and self.martingale) or None

    def floating(self, books, now):
        """PnL live martingale: ronde yang berjalan, di harga sekarang.

        None: tidak ada posisi, atau harganya tidak terbaca.
        """
        g = self.flips()
        if not g or not g.open:
            return None
        at, book = books.get(g.open["ticker"], (0, None))
        if book is None or now - at >= 5 or book.lean is None:
            return None
        return round(g.worth(book), 2)

    def trial(self):
        """Keadaan uji uang asli untuk dasbor; None kalau tidak dinyalakan."""
        c = self.cfg
        if c.mode != "live" or c.trial_usd <= 0:
            return None
        left, held = self.trial_left(), self.db.open_risk("live")

        def stage(state, why, least):
            if state != "aktif" or left >= least:
                return state, why
            if left + held >= least:
                return "penuh", "batas rugi terpakai posisi terbuka"
            return "habis", "berhenti: batas rugi tercapai"

        def side(g, usd, ready):
            if usd <= 0:
                return None
            s, w = stage(*ready, self.rules(g).min_price)
            n, win = self.db.tally("live", c.trial_from, g)
            return {"state": s, "why": w, "bet": usd, "n": n, "win": win,
                    "total": self.db.total("live", c.trial_from, g)}
        five = side(LIMA, c.trial_five, self.ready5)
        mid = side(TENGAH, c.trial_mid, ("aktif", "aktif"))
        state, why = stage(*self.ready, c.min_price)
        if not c.trial_main:
            state, why = min(((x["state"], x["why"]) for x in (five, mid) if x),
                             key=lambda x: x[0] != "aktif", default=(state, why))
        n, win = self.db.tally("live", c.trial_from)
        grow = st.GROW if c.trial_main and self.stake and c.trial_grow else 0
        return {"state": state, "why": why, "usd": c.trial_usd,
                "main": bool(c.trial_main), "five": five, "mid": mid,
                "bet": self.bet() if c.trial_main else 0, "grow": grow,
                "sure": c.min_sure, "late": c.max_left,
                # Modal tetap: saat untung, sisa batas ruginya tetap penuh.
                "left": left if grow else min(left, c.trial_usd),
                "total": self.db.total("live", c.trial_from), "n": n,
                "today": self.db.total("live", max(
                    c.trial_from, day_start(time.time(), c.tz))),
                "win": win, **self.sent, "refused": self.refused}

    def summary(self, now):
        """Angka hasil & kecerdasan untuk website."""
        game, day = self.flips(), day_start(now, self.cfg.tz)
        self.held = {r[0] for r in self.db.q(
            "SELECT ticker FROM trades WHERE mode='live' AND pnl IS NULL")}
        if game:
            # Uang asli: semua ronde hari ini, juga sebelum dimulai ulang.
            today = (self.db.flipped(day) if self.cfg.flips else
                     self.db.flipped(max(game.since, day), "flips"))
            game = {**game.view, "today": round(today, 2),
                    "firm": game.watch.firm(now)}
        diffs, money = self.db.diffs(), {}
        c = self.cfg

        def result(mode, since):
            if mode == "live" and c.full:  # martingale yang dulu ikut dihitung
                return self.db.earned(since)
            return *self.db.tally(mode, since), self.db.total(mode, since)
        for mode, since in (("live", 0), ("paper", self.sim["since"])):
            n, win, total = result(mode, since)
            money[mode] = {"n": n, "win": win, "total": total,
                           "today": result(mode, max(since, day))[2]}

        def rules(c):
            return {k: getattr(c, k) for k in (
                "min_edge", "max_spread", "min_price", "max_price", "min_left",
                "max_left", "min_sure", "gate_trades", "gate_t")}
        return {"at": now, "real": c.real, "full": c.full, "money": money,
                "trial": self.trial(), "martingale": game,
                "start": c.paper_balance, "brain": self.brain_at,
                "rules": rules(c), "quick": rules(self.quick),
                "middle": {**rules(self.mid), **self.middle()},
                "tested": len(diffs), "t": st.strength(diffs),
                "trades": [dict(r) for r in self.db.latest(
                    8, math.inf if c.real else self.sim["since"], c.alone)]}

    def middle(self):
        """Hasil simulasi mode tengah, untuk dasbor."""
        since = self.sim["since"]
        n, win = self.db.tally("paper", since, TENGAH)
        return {"n": n, "win": win, "bet": self.mid_bet,
                "most": st.PER_ROUND,
                "total": self.db.total("paper", since, TENGAH)}

    def history(self):
        """Riwayat grafik semua pasar aktif (dipanggil thread website)."""
        now = time.time()
        return {m.ticker: self.assets[m.series].history(m.open_ts, now)
                for m in self.open_markets(now) if m.strike}

    # --- jalan terus ---
    def _loop(self, name, fn, every, after=0.0):
        self.stop.wait(after)
        delay = every
        while not self.stop.is_set():
            t0 = time.time()
            self.beats[name] = time.monotonic()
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
                web.serve(self, self.cfg.web_port)
                log.info("Website aktif di port %d", self.cfg.web_port)
            except OSError as e:
                log.error("Website gagal: %s", e)  # bot tetap jalan
        self.beats["utama"] = time.monotonic()
        threading.Thread(target=self.guard, name="penjaga", daemon=True).start()
        while True:
            self.beats["utama"] = time.monotonic()
            try:
                self.start()
                break
            except NET as e:
                log.error("Gagal mulai: %s (coba lagi)", e)
                time.sleep(10)
        for part in (("harga", self.do_ticks, 0.1),
                     ("buku", self.do_books, 0.2),
                     ("arus", self.do_flow, 3.0),
                     ("twap", self.do_live, 0.5),
                     ("pasar", self.do_markets, 1.0),
                     ("seri", self.do_series, 60.0),
                     ("saldo", self.do_cash, 5.0),
                     # Di sela pertanyaan saldo di atas: batasnya 1 per detik.
                     ("dompet", self.do_wallet, 30.0, 2.5)):
            threading.Thread(target=self._loop, args=part, name=part[0],
                             daemon=True).start()
        # Di luar `beats`: Telegram yang macet bukan alasan menyalakan ulang bot.
        telegram.start(self.cfg, self.db, self.stop)
        self.link()
        if "kripto" in self.brains:
            self.beats["tebakan kripto"] = time.monotonic()
        shown = 0.0
        while True:
            self.beats["utama"] = time.monotonic()
            self.wake.wait(0.25)
            self.wake.clear()
            now = time.time()
            self.step()
            # Di awal ronde, sebelum ada yang perlu dibeli. Dinyalakan lagi oleh
            # systemd, lalu melanjutkan dari database.
            if self.more and 20 < now % 300 < 60 and not self.checks:
                log.info("Seri baru di Kalshi: %s. Bot dinyalakan ulang",
                         ", ".join(sorted(self.more)))
                return
            if now - shown >= 0.4:
                shown = now
                self.publish(now)
            # WebSocket bisa mengirim ratusan kabar per detik: hitung ulang
            # paling sering 25 kali per detik supaya VPS kecil tetap ringan.
            time.sleep(max(0.0, 0.04 - (time.time() - now)))

    def guard(self):
        """Ada bagian yang macet? Catat di baris mana, lalu matikan prosesnya.

        systemd menyalakannya lagi, dan bot melanjutkan dari database. Kalau
        tidak diperpanjang di sini, faulthandler mencatat posisi semua thread
        lalu mematikan proses, walau Python-nya sendiri sudah tak bergerak.
        """
        while True:
            now = time.monotonic()
            late = [n for n, at in list(self.beats.items()) if now - at > STUCK]
            if late:
                log.critical("Macet: %s. Bot dinyalakan ulang", ", ".join(late))
                self.stop.wait(60)
            else:
                faulthandler.dump_traceback_later(60, exit=True)
            if self.stop.wait(10):
                faulthandler.cancel_dump_traceback_later()
                return

    def link(self):
        """Nyalakan WebSocket kalau ada API key."""
        if self.cfg.stream and self.api.key:
            self.stream = Stream(self.api, self.on_index, self.wake).start()
        elif self.cfg.stream:
            log.info("Tanpa WebSocket: %s. Pasang dengan: kbot kunci",
                     self.api.key_error)
