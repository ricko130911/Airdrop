"""Simulasi martingale di BTC 15 menit, dengan uang mainan.

Pembelian pertama 1 kontrak. Sesudah salah, yang berikutnya dihitung supaya satu
kali benar menutup semua rugi rentetan itu dan masih untung `target`; sesudah
benar kembali ke 1 kontrak. Kalau saldonya tidak cukup, ruginya diterima dan
mulai lagi dari 1 kontrak. Kalau 1 kontrak pun tidak terbeli, percobaan baru
dimulai dengan saldo baru.

Bagian ini tidak mengenal API Kalshi, jadi tidak bisa mengirim order. Catatannya
di tabel sendiri: tidak ikut dihitung di simulasi bot, bukti untung, maupun batas
rugi.
"""
import math

from .learner import Score

SERIES = "KXBTC15M"
EARLY, LATE = 840, 600  # membeli begitu sisa 14:00, paling lambat sisa 10:00
GUESS = 0.51  # harga untuk memperkirakan langkah yang belum dibeli
VOID = 86400  # sehari tanpa hasil: pasarnya dianggap batal


def take(levels, need, rate):
    """Kontrak paling sedikit, minimal 1, yang kalau benar untungnya >= `need`.

    -> (jumlah, harga rata-rata, modal termasuk biaya); None kalau penjualnya
    kurang.
    """
    n = paid = cost = 0
    for price, qty in levels:
        unit = price + rate * price * (1 - price)
        want = math.ceil((need - (n - cost)) / (1 - unit) - 1e-9)
        got = min(int(qty), max(want, 1))
        n += got
        paid += got * price
        cost += got * unit
        if n and n - cost > need - 1e-6:
            return n, paid / n, cost
    return None


class Martingale:
    """`view` = isi website, dihitung ulang tiap ada pembelian atau hasil."""

    def __init__(self, db, start, target, rate, now):
        self.db, self.start, self.target, self.rate = db, start, target, rate
        self.born = now
        kept = db.get("martingale") or {}
        if (kept.get("start"), kept.get("target")) != (start, target):
            kept = {"start": start, "target": target, "since": now}
            db.put("martingale", kept)
        self.since = kept["since"]
        self.load()

    def load(self):
        """Keadaan sekarang, dihitung ulang dari catatan pembeliannya."""
        balance, score = self.start, Score()  # percobaan yang sekarang
        runs = []       # tiap percobaan: [mulai, jumlah pembelian selesai]
        chain = []      # [kontrak, modal] tiap langkah sejak terakhir benar
        waiting = None  # pembelian yang menunggu hasil
        n = win = streak = longest = broke = most = 0
        last = []
        for r in self.db.q("SELECT m.*, close_ts, result FROM martingale m "
                           "JOIN markets USING(ticker) WHERE ts>=? ORDER BY ts",
                           self.since):
            if r["step"] == 1:
                broke += bool(chain)  # rentetan sebelumnya tidak terbayar
                chain = []
            if r["run"] > len(runs):
                runs.append([r["ts"], 0])
                balance, score = self.start, Score()
            chain.append([r["count"], r["cost"]])
            most = max(most, r["cost"])
            deal = {"ticker": r["ticker"], "ts": r["ts"], "step": r["step"],
                    "side": r["side"], "count": r["count"],
                    "price": round(r["price"], 4), "cost": round(r["cost"], 2),
                    "pnl": None}
            if r["result"]:
                won = r["side"] == r["result"]
                gain = won * r["count"] - r["cost"]
                deal["pnl"] = round(gain, 2)
                balance += gain
                score.add(gain)
                runs[-1][1] += 1
                n += 1
                win += won
                streak = 0 if won else streak + 1
                longest = max(longest, streak)
                if won:
                    chain = []
            else:
                waiting = {**deal, "close": r["close_ts"]}
            last = [deal] + last[:11]
        self.balance, self.chain, self.open = balance, chain, waiting
        self.runs = len(runs)
        self.view = {
            "now": {"start": self.start, "target": self.target,
                    "balance": round(balance, 2), "n": n, "win": win,
                    "empty": max(0, len(runs) - 1), "steps": self.ladder(),
                    "open": waiting},
            "longest": longest, "most": round(most, 2), "broke": broke,
            "runs": runs[-6:], "last": last, "score": score.state()}

    def ladder(self):
        """[[kontrak, modal, keadaan]] dari langkah pertama rentetan ini.

        Yang belum dibeli diperkirakan, sampai langkah yang tidak terbayar.
        """
        out = [[n, cost, "salah"] for n, cost in self.chain]
        cash, lost = self.balance, sum(cost for _, cost in self.chain)
        if self.open:
            out[-1][2] = "jalan"
            cash -= out[-1][1]
        while not out or out[-1][2] != "kurang":
            n, _, cost = take([(GUESS, 1e9)], lost + self.target if lost else 0,
                              self.rate)
            out.append([n, cost, "nanti" if cost <= cash else "kurang"])
            lost, cash = lost + cost, cash - cost
        return [[n, round(cost, 2), state] for n, cost, state in out]

    def buy(self, ticker, p, book, now):
        """Satu pembelian di arah yang dijagokan bot. p: peluang UP."""
        side, levels = (("yes", book.yes_asks) if p >= 0.5 else
                        ("no", book.no_asks))
        run, step = max(1, self.runs), len(self.chain) + 1
        lost = sum(cost for _, cost in self.chain)
        got = take(levels, lost + self.target if lost else 0, self.rate)
        if got and got[2] > self.balance:  # tidak terbayar: ruginya diterima
            step, got = 1, take(levels, 0, self.rate)
            run += got[2] > self.balance  # 1 kontrak pun tidak: saldo baru
        if got:
            # REPLACE: ronde ini bisa sudah dibeli dengan target yang lama.
            self.db.q("INSERT OR REPLACE INTO martingale "
                      "VALUES(?,?,?,?,?,?,?,?)", ticker, now, run, step, side,
                      *got)
            self.load()

    def cancel(self, now):
        """Pasar yang tak kunjung diberi hasil: modalnya kembali.

        Dihitung sejak bot menyala, karena hasil lama perlu diambil dulu.
        """
        if now - max(self.born, self.open["close"]) > VOID:
            self.db.q("DELETE FROM martingale WHERE ticker=?",
                      self.open["ticker"])
            self.load()
