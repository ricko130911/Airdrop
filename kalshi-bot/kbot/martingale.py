"""Simulasi martingale di BTC 15 menit, dengan uang mainan.

Di tiap ronde bot membeli 2 kontrak di arah yang dijagokannya, kalau harganya
tidak mahal. Kalau arahnya berbalik dan sudah kuat, sisi lainnya dibeli.
Jumlahnya dihitung dari harga saat itu: sisi itu harus menutup semua modal ronde
itu dan masih untung paling sedikit `target`, sesudah biaya. Begitu harganya
memungkinkan, untung itu dikunci: sisi lain dibeli sebanyak selisihnya, jadi
hasilnya untung ke arah mana pun.

Berbalik paling banyak sekali per ronde. Kalau sesudah itu arahnya berbalik lagi
(gocek), rondenya dibiarkan selesai: ruginya sebatas ronde itu, tidak dikejar
dengan pembelian yang makin besar.

Tiap ronde dihitung sendiri. Ronde hanya dimulai kalau saldonya cukup sampai
berbalik; kalau tidak, percobaan baru dimulai dengan saldo baru.

Bagian ini tidak mengenal API Kalshi, jadi tidak bisa mengirim order. Catatannya
di tabel sendiri: tidak ikut dihitung di simulasi bot, bukti untung, maupun batas
rugi. Yang memakai uang asli ada di martingale_asli.py.
"""
import math

from .learner import Score

SERIES = "KXBTC15M"
FIRST = 2  # kontrak di pembelian pertama
TOP = 0.52  # pembelian pertama paling mahal segini,
EARLY, LATE = 840, 300  # antara sisa 14:00 dan sisa 5:00
# Berbalik: sisi lain dibeli di harga 80-85 sen, paling lambat di sisa 0:30. Di 65
# sen satu dari tiga balikan ternyata hanya gocekan, di 80 sen satu dari lima.
FLIP, MOST, LAST = 0.80, 0.85, 30
RULES = 2  # naikkan kalau aturan membelinya berubah (lihat begin)
VOID = 86400  # sehari tanpa hasil: pasarnya dianggap batal
EPS = 1e-6
SIDES = ("yes", "no")


def take(levels, rate, more):
    """Beli dari harga termurah. more(jumlah, modal, harga + biaya) -> sisanya.

    -> (jumlah, harga rata-rata, modal termasuk biaya); None kalau penjualnya
    kurang, atau tidak ada yang perlu dibeli.
    """
    n = paid = cost = 0
    for price, qty in levels:
        unit = price + rate * price * (1 - price)
        want = max(0, more(n, cost, unit))
        got = min(int(qty), want)
        n += got
        paid += got * price
        cost += got * unit
        if got == want:
            return (n, paid / n, cost) if n else None
    return None


def gain(need):
    """Kontrak paling sedikit yang kalau benar untungnya >= `need`."""
    return lambda n, cost, unit: math.ceil(
        (need - (n - cost)) / (1 - unit) - 1e-9)


def only(count):
    """Tepat sebanyak `count` kontrak."""
    return lambda n, cost, unit: count - n


class Martingale:
    """`view` = isi website, dibuat ulang tiap ada pembelian atau hasil."""
    near = EPS  # kurang segini dari `target` sudah dianggap cukup
    back = FLIP  # perkiraan balikannya dihitung di harga ini

    def __init__(self, db, start, target, rate, now):
        self.db, self.start, self.target, self.rate = db, start, target, rate
        self.born = now
        self.since = self.begin(now)
        self.load()

    def begin(self, now):
        """Percobaan ini dihitung sejak kapan.

        Saldo, target, atau aturan yang baru berarti mulai dari awal: hasil cara
        membeli yang lama tidak dicampur dengan yang sekarang.
        """
        now_on = {"start": self.start, "target": self.target, "rules": RULES}
        kept = self.db.get("martingale") or {}
        if {k: kept.get(k) for k in now_on} != now_on:
            kept = {**now_on, "since": now}
            self.db.put("martingale", kept)
        return kept["since"]

    # --- keadaan ---
    def rows(self):
        """Semua pembelian, urut."""
        return self.db.q("SELECT f.*, close_ts, result FROM flips f "
                         "JOIN markets USING(ticker) WHERE ts>=? "
                         "ORDER BY ts, n", self.since)

    def load(self):
        """Hitung semuanya dari catatan pembelian."""
        self.runs = []  # tiap percobaan: [mulai, jumlah ronde selesai]
        self.last = []  # ronde terakhir, terbaru dulu
        self.n = self.win = self.longest = 0
        self.total = self.worst = 0.0
        self.fresh()
        self.clear()
        result = None
        for r in self.rows():
            if self.deals and self.deals[0]["ticker"] != r["ticker"]:
                self.settle(result)
            self.add(dict(r))
            result = r["result"]
        if self.deals and result:
            self.settle(result)
        self.show()

    def fresh(self):
        self.balance, self.score = self.start, Score()

    def clear(self):
        """Ronde ini belum punya pembelian."""
        self.deals, self.have, self.cost = [], dict.fromkeys(SIDES, 0), 0.0

    def add(self, r):
        if r["run"] > len(self.runs):  # percobaan baru
            self.runs.append([r["ts"], 0])
            self.fresh()
        self.deals.append(r)
        self.have[r["side"]] += r["count"]
        self.cost += r["cost"]
        self.longest = max(self.longest, len(self.deals))

    def settle(self, result):
        """Ronde ini selesai: sisi yang benar dibayar $1 per kontrak."""
        pnl = self.have[result] - self.cost
        self.balance += pnl
        self.score.add(pnl)
        self.runs[-1][1] += 1
        self.n += 1
        self.win += pnl > 0
        self.total += pnl
        self.worst = min(self.worst, pnl)
        self.last = [{"ts": self.deals[0]["ts"], "buys": len(self.deals),
                      "result": result, "pnl": round(pnl, 2)}] + self.last[:11]
        self.clear()

    def finish(self):
        """Hasil resmi ronde yang ditunggu sudah tercatat."""
        self.settle(self.db.one("SELECT result FROM markets WHERE ticker=?",
                                self.open["ticker"]))
        self.show()

    def cancel(self, now):
        """Pasar yang tak kunjung diberi hasil: modalnya kembali.

        Dihitung sejak bot menyala, karena hasil lama perlu diambil dulu.
        """
        if now - max(self.born, self.open["close"]) > VOID:
            self.db.q("DELETE FROM flips WHERE ticker=?", self.open["ticker"])
            self.load()

    # --- pembelian ---
    def net(self, side):
        """Untung ronde ini kalau `side` benar."""
        return self.have[side] - self.cost

    def short(self):
        """Arah yang belum untung `target`; None: sudah untung dua-duanya."""
        side = min(SIDES, key=self.net)
        return side if self.net(side) < self.target - self.near else None

    def turned(self):
        """Ronde ini sudah berbalik, atau sudah dikunci?"""
        return all(self.have.values())

    def worth(self, book):
        """PnL ronde ini di harga sekarang, seandainya posisinya dijual.

        Sepasang UP dan DOWN bernilai $1. Sisanya dinilai di harga pembelinya:
        menjual UP di 80 sen sama dengan membeli DOWN di 20 sen. Yang tidak ada
        pembelinya bernilai nol. Tanpa biaya jual, karena bot tidak pernah
        menjual: posisinya ditahan sampai rondenya selesai.
        """
        side = max(SIDES, key=self.have.get)
        value = min(self.have.values())
        left = self.have[side] - value
        for price, qty in book.no_asks if side == "yes" else book.yes_asks:
            n = min(left, qty)
            value += n * (1 - price)
            left -= n
        return value - self.cost

    def pay(self, price, n):
        """Modal `n` kontrak, termasuk biayanya."""
        return n * (price + self.rate * price * (1 - price))

    def whole(self, price):
        """Rugi satu ronde yang berbalik di harga `price`, lalu kena gocek."""
        first = self.pay(TOP, FIRST)
        n = gain(self.target + first)(0, 0, self.pay(price, 1))
        return first + self.pay(price, n) - FIRST

    def least(self):
        """Saldo paling sedikit untuk memulai satu ronde."""
        return self.whole(self.back)

    def plan(self, p, book, left):
        """Pembelian yang perlu sekarang, atau None.

        p: peluang UP menurut bot, None kalau belum jelas. Hanya untuk memilih
        arah yang pertama. left: sisa detik ronde ini.
        -> (percobaan, arah, jumlah, harga rata-rata, modal)
        """
        asks, run = dict(zip(SIDES, (book.yes_asks, book.no_asks))), len(self.runs)
        clear = book.mid is not None and book.spread <= 0.10
        if not self.deals:  # arah yang dijagokan, kalau tidak mahal
            if not clear or p is None or not LATE <= left <= EARLY:
                return None
            side = "yes" if p >= 0.5 else "no"
            got = take([x for x in asks[side] if x[0] <= TOP], self.rate,
                       only(FIRST))
            if not got or self.least() > max(self.balance, self.start):
                return None
            # Saldonya tidak cukup lagi: percobaan baru.
            return max(1, run + (self.least() > self.balance)), side, *got
        side = self.short()
        if not side:
            return None
        other = SIDES[side == "yes"]
        gap = self.have[other] - self.have[side]
        got = take(asks[side], self.rate, only(gap))
        if got and self.net(other) - got[2] >= self.target - EPS:
            return run, side, *got  # untung ke arah mana pun
        if (self.turned() or not clear or left < LAST
                or asks[side][0][0] < FLIP):
            return None
        got = take([x for x in asks[side] if x[0] <= MOST], self.rate,
                   gain(self.target - self.net(side)))
        # Rugi terburuknya, kalau kena gocek, harus terbayar.
        if got and got[2] - self.net(other) <= self.balance:
            return run, side, *got
        return None

    def buy(self, m, now, deal):
        """deal: dari plan()."""
        n = len(self.deals) + 1
        # REPLACE: ronde ini bisa sudah dibeli dengan target yang lama.
        self.db.q("INSERT OR REPLACE INTO flips VALUES(?,?,?,?,?,?,?,?)",
                  m.ticker, n, now, *deal)
        self.add(dict(zip(("run", "side", "count", "price", "cost"), deal),
                      ticker=m.ticker, n=n, ts=now, close_ts=m.close_ts))
        self.show()

    # --- tampilan ---
    def path(self):
        """Perkiraan pembelian berikutnya: yang pertama, lalu balikannya.

        -> [[arah, jumlah, modal, untung kalau benar, terbayar?]]
        Arah None: ronde ini belum dibeli, belum tentu arahnya.
        """
        side = self.short()
        if not side or self.turned():
            return []
        out, cost, held = [], self.cost, sum(self.have.values())
        if not self.deals:
            side, cost, held = None, self.pay(TOP, FIRST), FIRST
            cash = self.least() <= self.balance
            out.append([side, held, round(cost, 2), round(held - cost, 2), cash])
            if not cash:
                return out
        n = gain(self.target + cost)(0, 0, self.pay(self.back, 1))
        more = self.pay(self.back, n)
        out.append([side, n, round(more, 2), round(n - cost - more, 2),
                    cost + more - held <= self.balance])
        return out

    def show(self):
        """Isi website dan dasbor; `open` juga dipakai mesin utama."""
        self.open = {
            "ticker": self.deals[0]["ticker"], "close": self.deals[0]["close_ts"],
            "have": {s: round(n, 2) for s, n in self.have.items()},
            "cost": round(self.cost, 2), "up": round(self.net("yes"), 2),
            "down": round(self.net("no"), 2), "locked": not self.short(),
            "deals": [{k: d[k] for k in ("ts", "side", "count", "price", "cost")}
                      for d in self.deals]} if self.deals else None
        self.view = {
            "now": {"start": self.start, "target": self.target,
                    "balance": round(self.balance, 2), "n": self.n,
                    "win": self.win, "empty": max(0, len(self.runs) - 1),
                    "open": self.open, "next": self.path(),
                    "rule": {"top": TOP, "early": EARLY, "late": LATE,
                             "flip": FLIP, "most": MOST, "last": LAST,
                             "least": math.ceil(100 * self.least()) / 100,
                             "worst": round(self.whole(MOST), 2)}},
            "total": round(self.total, 2), "worst": round(self.worst, 2),
            "longest": self.longest, "last": self.last,
            "runs": [list(r) for r in self.runs[-6:]],
            "score": self.score.state()}
