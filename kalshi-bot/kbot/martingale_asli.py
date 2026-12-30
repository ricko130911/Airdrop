"""Martingale BTC 15 menit dengan uang asli: `kbot asli martingale`.

Aturannya sama dengan simulasinya (martingale.py). Bedanya, tiap pembelian
menjadi order sungguhan: bisa terisi sebagian, tidak terisi, ditolak, atau
jawabannya hilang di jalan. Karena itu:

- Satu order dalam satu waktu. Yang berikutnya menunggu nasib yang sebelumnya
  terbaca di catatan Kalshi.
- Tiap order dicatat SEBELUM dikirim, beserta modal terbesarnya. Selama nasibnya
  belum jelas, modal itu dihitung hilang.
- Semua angka dihitung dari catatan itu, jadi bot boleh mati kapan saja.
- Order yang bisa membuat rugi ronde itu lebih besar dari sisa batas ruginya
  tidak dikirim, dan ronde yang tidak terbayar sampai berbalik tidak dimulai.
- Sesudah sisa batas ruginya kurang dari itu, atau untung yang dituju tercapai,
  tidak ada ronde baru sampai pemiliknya menjalankan perintah itu lagi.
"""
import logging
import math
import uuid

from .kalshi import NET, KalshiError, fee, price_for
from .martingale import (EARLY, EPS, FIRST, FLIP, LAST, LATE, MOST, SIDES, TOP,
                         Martingale, gain, only, take)

log = logging.getLogger("bot")
SLIP = 0.01  # harga batas order: paling banyak segini di atas yang terlihat
SHUT = 5  # detik terakhir ronde: tidak mengirim order lagi
SURE = 600  # detik sesudah dikirim, catatan Kalshi dianggap sudah lengkap
HOLD = {"hari": "jeda: sisa batas rugi hari ini kurang",
        "saldo": "jeda: saldo di bursa kripto kurang"}


def opposite(side):
    return SIDES[side == "yes"]


class Real(Martingale):
    """`on` = False: hanya membereskan order yang nasibnya belum jelas."""
    near = 0.05  # tidak mengirim order lagi hanya untuk beberapa sen
    back = round(FLIP + SLIP, 2)  # harga batas ordernya

    def __init__(self, db, api, cfg, rate, now):
        self.api, self.on, self.stop = api, cfg.flips, cfg.martingale_stop
        self.started = cfg.martingale_from
        self.wait = None      # order yang nasibnya belum terbaca
        self.rest = 0.0       # tidak mengirim order sebelum detik ini
        self.round = None     # ronde order terakhir,
        self.fails = 0        # dan berapa kali berturut-turut tidak terisi
        self.hold = None      # kenapa sedang jeda (kunci HOLD)
        self.refused = None   # alasan order terakhir ditolak
        self.broken = False   # ada kesalahan: tidak mengirim apa pun lagi
        super().__init__(db, cfg.martingale_usd if self.on else 0.0,
                         cfg.martingale, rate, now)
        # Ronde yang masih berjalan dari pengaturan sebelumnya tidak disentuh.
        self.skip = {r[0] for r in db.q(
            "SELECT DISTINCT ticker FROM flips_asli JOIN markets USING(ticker) "
            "WHERE result IS NULL AND ts<?", self.since)}
        self.wait = self.pending(now)
        self.show()

    # --- catatan ---
    def begin(self, now):
        return self.started

    def rows(self):
        return self.db.q(
            "SELECT ticker, ts, 1 AS run, side, count, price, cost, close_ts, "
            "result FROM flips_asli JOIN markets USING(ticker) "
            "WHERE ts>=? AND count>0 ORDER BY ts, flips_asli.rowid", self.since)

    def pending(self, now):
        """Order yang belum dicocokkan, juga dari sebelum bot menyala."""
        for r in self.db.q("SELECT * FROM flips_asli WHERE status IN "
                           "('kirim','jawab') ORDER BY ts LIMIT 1"):
            n, price, said = r["count"], r["price"], None
            if r["status"] == "jawab":
                said = (n, price, r["cost"] - n * price) if n else (0.0,) * 3
            return {"id": r["id"], "ticker": r["ticker"], "side": r["side"],
                    "said": said, "sent": r["ts"], "due": now, "tries": 1}
        return None

    # --- keadaan ---
    def risk(self):
        """Rugi terburuk ronde yang sedang berjalan."""
        return max(0.0, -min(map(self.net, SIDES)))

    def extra(self, deal):
        """Tambahan rugi terburuk kalau order ini terisi."""
        side, _, _, cost = deal
        return max(0.0, cost - self.net(opposite(side)) - self.risk())

    def cash(self, deal):
        """Saldo yang terpakai: sepasang UP dan DOWN langsung kembali $1."""
        side, n, _, cost = deal
        return cost - min(n, max(0, self.have[opposite(side)] - self.have[side]))

    def over(self):
        """Kenapa tidak ada ronde baru lagi; None: masih boleh."""
        if self.stop and self.balance - self.start >= self.stop - EPS:
            return "untung"
        return "habis" if self.least() > self.balance else None

    def state(self):
        """(kode, penjelasan) untuk dasbor."""
        if self.broken:
            return "salah", "berhenti: ada kesalahan (kbot ulang)"
        if self.wait and self.wait["tries"] > 3:
            return "cek", "menunggu kepastian order dari Kalshi"
        over = None if self.deals else self.over()
        if over:
            return over, ("berhenti: sisa batas rugi tidak cukup"
                          if over == "habis" else
                          f"berhenti: untung ${self.stop:g} tercapai")
        return ("jeda", HOLD[self.hold]) if self.hold else ("aktif", "aktif")

    def fail(self):
        """Kesalahan yang tidak terduga: berhenti mengirim order."""
        self.broken = True
        real = self.view["now"].get("real")
        if real:
            real["state"], real["why"] = self.state()

    def pause(self, now, base):
        """Makin sering tidak terisi, makin lama jedanya; paling lama semenit."""
        self.fails += 1
        self.rest = now + min(60, base * 2 ** (self.fails - 1))

    def block(self, why, now):
        """Order ini belum boleh dikirim: dilihat lagi 10 detik kemudian."""
        self.rest = now + 10
        if self.hold != why:
            log.warning("Martingale asli %s", HOLD[why])
            self.hold = why
            self.show()

    # --- order ---
    def pay(self, price, n):
        return n * price + fee(price, n, self.rate)

    def order(self, side, levels, top, more, snap):
        """Beli paling mahal `top`. -> (arah, jumlah, harga batas, modal terbesar)

        Jumlahnya dihitung di harga batasnya, jadi tetap cukup walau harganya
        naik sedikit selama ordernya di jalan. None kalau penjualnya kurang.
        """
        levels = [x for x in levels if x[0] <= top]
        got = take(levels, self.rate, more)
        if not got:
            return None
        limit = snap(side, min(top, price_for(levels, got[0]) + SLIP))
        n = more(0, 0, limit + self.rate * limit * (1 - limit))
        return side, n, limit, self.pay(limit, n)

    def lock(self, side, levels, snap):
        """Beli selisihnya, kalau sesudah itu untung ke arah mana pun."""
        other = opposite(side)
        gap = math.ceil(self.have[other] - self.have[side] - EPS)
        if gap <= 0 or not take(levels, self.rate, only(gap)):
            return None
        for slip in (SLIP, 0):
            limit = snap(side, price_for(levels, gap) + slip)
            cost = self.pay(limit, gap)
            if limit < 1 and self.net(other) - cost >= self.target - EPS:
                return side, gap, limit, cost
        return None

    def next_order(self, p, book, left, snap):
        """Order yang perlu dikirim sekarang, atau None.

        p: peluang UP menurut bot, untuk memilih arah yang pertama. left: sisa
        detik ronde ini. snap: Market.snap, supaya harga batasnya sah.
        """
        asks = dict(zip(SIDES, (book.yes_asks, book.no_asks)))
        clear = book.mid is not None and book.spread <= 0.10
        if not self.deals:
            if (not clear or p is None or not LATE <= left <= EARLY
                    or self.over()):
                return None
            side = "yes" if p >= 0.5 else "no"
            return self.order(side, asks[side], TOP, only(FIRST), snap)
        if left < SHUT:
            return None
        first = self.deals[0]["side"]
        for side in SIDES:
            if self.net(side) >= self.target - self.near:
                continue
            deal = self.lock(side, asks[side], snap)
            if deal:
                return deal
            # Berbalik hanya sekali: sisi yang pertama tidak pernah ditambah.
            # Sisi lainnya boleh dilengkapi kalau baru terisi sebagian.
            if (side != first and clear and left >= LAST
                    and asks[side][0][0] >= FLIP):
                deal = self.order(side, asks[side], MOST,
                                  gain(self.target - self.net(side)), snap)
                # Rugi terburuknya, kalau kena gocek, harus terbayar.
                if deal and deal[3] - self.net(first) <= self.balance:
                    return deal
        return None

    def buy(self, m, now, deal):
        """Kirim satu order. deal: dari next_order(). Pasarnya sudah tercatat."""
        side, n, limit, cost = deal
        tid, first = uuid.uuid4().hex, not self.deals
        if m.ticker != self.round:
            self.round, self.fails = m.ticker, 0
        # Dicatat SEBELUM dikirim, supaya crash/timeout tak bikin order ganda.
        self.db.q("INSERT INTO flips_asli VALUES(?,?,?,?,?,?,0,?,?,'kirim')",
                  tid, m.ticker, now, side, n, limit, limit, cost)
        said = self.hold = None
        try:
            said = self.api.buy(m.ticker, side, n, limit, tid, m.exchange_index)
        except Exception as e:
            if isinstance(e, KalshiError) and e.refused:
                log.error("Order martingale ditolak: %s", e)
                self.refused = e.reason
                self.db.q("UPDATE flips_asli SET cost=0,status='tolak' "
                          "WHERE id=?", tid)
                self.pause(now, 10)
                if first:  # ronde ini dilewati
                    self.skip.add(m.ticker)
                return self.load()
            log.error("Hasil order martingale tak jelas: %s", e)
        else:
            self.refused = None
            log.info("MARTINGALE ASLI %s %s %d di paling mahal %.3f: terisi %g "
                     "@%.3f", m.ticker, side, n, limit, *said[:2])
            if said[0] > 0:
                self.write(tid, said, "jawab")
            else:  # modalnya dihitung terpakai sampai dicocokkan
                self.db.q("UPDATE flips_asli SET status='jawab' WHERE id=?", tid)
        self.wait = {"id": tid, "ticker": m.ticker, "side": side, "said": said,
                     "sent": now, "due": now + 1, "tries": 1}
        self.load()

    def write(self, tid, found, status):
        n, price, fees = found
        self.db.q("UPDATE flips_asli SET count=?,price=?,cost=?,status=? "
                  "WHERE id=?", n, price, n * price + fees, status, tid)

    def check(self, now):
        """Cocokkan order terakhir dengan catatan Kalshi.

        Catatannya menyusul beberapa saat: bisa belum ada, atau isinya masih
        kurang dari jawaban ordernya. Sebelum sama, tidak ada order baru, supaya
        jawaban yang keliru atau hilang tidak berubah jadi pembelian ganda.
        Kalau rondenya sudah selesai dan sesudah 10 menit pun tidak tercatat,
        ordernya memang tidak pernah sampai.
        """
        w = self.wait
        if now < w["due"]:
            return
        real, said, lost = None, w["said"], False
        try:
            real = self.api.outcome(w["ticker"], w["side"], w["id"])
        except NET as e:
            log.warning("Cek order martingale gagal: %s", e)
            lost = True
        early = real is None or said and real[0] < said[0] - EPS
        if lost or early and (now - w["sent"] < SURE or not self.db.one(
                "SELECT result FROM markets WHERE ticker=?", w["ticker"])):
            w["due"] = now + (2 if w["tries"] < 5 else 20)
            w["tries"] += 1
            return self.show()
        status = "hilang"
        if real:
            status = "susulan"  # jawabannya hilang, nasibnya terbaca di catatan
            if said:
                near = 2e-4 * max(1.0, real[0])
                same = all(abs(a - b) < near for a, b in zip(real, said))
                status = "cocok" if same else "beda"
        if status in ("hilang", "beda"):
            log.error("Order martingale %s: jawaban %s, catatan %s",
                      w["ticker"], said, real)
        found = real or said or (0.0,) * 3
        self.write(w["id"], found, status)
        if found[0] > 0:
            self.fails = 0
        else:
            self.pause(now, 1)
        self.wait = self.pending(now)
        self.load()

    def follow(self, now, done):
        """Catat hasil ronde dan nasib order. -> boleh mengirim order baru?"""
        if self.deals and self.deals[0]["ticker"] in done:
            self.load()
            log.info("HASIL martingale asli: $%+.2f, sejak mulai $%+.2f",
                     self.last[0]["pnl"], self.balance - self.start)
        if self.wait:
            self.check(now)
        return self.on and not self.wait and now >= self.rest

    # --- tampilan ---
    def show(self):
        super().show()
        if not self.on:
            return
        sent, filled, checked, same = self.db.q(
            "SELECT COUNT(*), COALESCE(SUM(count>0),0), "
            "COALESCE(SUM(status IN ('cocok','beda')),0), "
            "COALESCE(SUM(status='cocok'),0) FROM flips_asli "
            "WHERE ts>=? AND status!='tolak'", self.since)[0]
        state, why = self.state()
        self.view["now"]["real"] = {
            "state": state, "why": why, "stop": self.stop, "sent": sent,
            "filled": filled, "checked": checked, "same": same,
            "refused": self.refused}
