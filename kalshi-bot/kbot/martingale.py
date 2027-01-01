"""Simulasi martingale di BTC 15 menit, dengan uang mainan.

Aturan "flip pintar", dipilih dari belasan ribu ronde BTC asli. Membeli di harga
tengah, dan berbalik di harga 80 sen, ternyata rata-rata rugi sesudah biaya. Yang
untung hanya arah yang sudah kuat di tengah ronde:

- Beli arah yang kuat: harganya 95-97 sen di antara sisa 11:00 dan 7:00, dan sudah
  90 sen ke atas selama semenit penuh. Sekali per ronde. Jumlahnya cukup untuk
  untung paling sedikit $0,50 sesudah biaya, dan sampai `target` selama modalnya
  paling banyak separuh saldo.
- Flip pengaman: kalau arah itu patah, yaitu harga jualnya tinggal 50 sen atau
  kurang selama 5 detik, sisi lainnya dibeli sama banyak. Sepasang UP dan DOWN
  pasti bernilai $1, jadi ruginya terkunci di sekitar separuh modalnya, ke arah
  mana pun rondenya selesai. Di 3 menit terakhir tidak lagi, karena di sana
  menutup rata-rata lebih rugi daripada menahan.

Tidak pernah ada pembelian yang makin besar untuk mengejar rugi. Tiap ronde
dihitung sendiri, dan ronde hanya dimulai kalau modalnya terbayar.

Bagian ini tidak mengenal API Kalshi, jadi tidak bisa mengirim order. Catatannya
di tabel sendiri: tidak ikut dihitung di simulasi bot, bukti untung, maupun batas
rugi. Yang memakai uang asli ada di martingale_asli.py.
"""
import math

from .learner import Score

SERIES = "KXBTC15M"
LOW, TOP = 0.95, 0.97  # yang dibeli: arah yang harganya segini,
EARLY, LATE = 660, 420  # antara sisa 11:00 dan sisa 7:00,
FIRM, HELD = 0.90, 60  # yang sudah segini ke atas selama semenit penuh
LEAST = 0.50  # untung paling sedikit per ronde. Lebih dari itu, sampai `target`,
PART = 0.5  # hanya selama modalnya paling banyak sebagian saldo ini
BREAK, CALM = 0.50, 5  # patah: harga jualnya segini atau kurang selama 5 detik
MOST, LAST = 0.85, 180  # flip paling mahal segini, paling lambat di sisa 3:00
ABOUT = 0.57  # perkiraan harga flipnya: rata-rata di data lama
WIDE, ROUGH = 0.03, 0.10  # selisih harga paling lebar untuk membeli, dan flip
GAP = 5  # harganya tidak terbaca selama ini: hitungan bertahannya diulang
RULES = 3  # naikkan kalau aturan membelinya berubah (lihat begin)
VOID = 86400  # sehari tanpa hasil: pasarnya dianggap batal
# Hasil aturan ini di data lama: untung yang dituju, saldo (batas rugi) awal, lalu
# dari 100 pembelian: yang untung, jumlah untungnya, jumlah ruginya. Sesudah 30
# hari: saldonya habis di berapa dari 100 percobaan, dan hasil yang di tengah.
TRIED, SPAN = "13.222", "13 Agustus 2026 sampai 1 Januari 2027"
PAST = (
    (0.5, 20, 98, 52, -26, 26, 57),
    (0.5, 30, 98, 52, -26, 9, 62),
    (0.5, 50, 98, 52, -26, 1, 63),
    (0.5, 100, 98, 52, -26, 0, 63),
    (1, 20, 98, 83, -41, 30, 80),
    (1, 30, 98, 89, -44, 15, 103),
    (1, 50, 98, 97, -48, 4, 118),
    (1, 100, 98, 102, -50, 0, 123),
    (1.5, 20, 98, 102, -50, 31, 82),
    (1.5, 30, 98, 113, -56, 15, 125),
    (1.5, 50, 98, 131, -65, 5, 159),
    (1.5, 100, 98, 150, -74, 1, 183),
    (2, 20, 98, 114, -57, 31, 74),
    (2, 30, 98, 129, -64, 16, 133),
    (2, 50, 98, 156, -78, 6, 186),
    (2, 100, 98, 191, -94, 1, 235),
)
EPS = 1e-6
SIDES = ("yes", "no")


def opposite(side):
    return SIDES[side == "yes"]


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


def past(target, cash):
    """Baris PAST yang paling dekat dengan pengaturan ini."""
    return min(PAST, key=lambda r: (abs(r[1] - cash), abs(r[0] - target)))


class Watch:
    """Sejak kapan harga tiap arah sudah segini ke atas, tanpa putus."""

    def __init__(self):
        self.ticker, self.at, self.since = None, 0.0, {}

    def see(self, ticker, asks, now):
        """asks: Book.asks, tiap kali harganya terbaca."""
        if ticker != self.ticker or not 0 <= now - self.at <= GAP:
            self.ticker, self.since = ticker, {}
        self.at = now
        for side, price in zip(SIDES, asks):
            for level in (FIRM, BREAK):
                if price >= level - EPS:
                    self.since.setdefault((side, level), now)
                else:
                    self.since.pop((side, level), None)

    def held(self, side, level):
        """Sudah bertahan berapa detik; 0 kalau sekarang di bawahnya."""
        return self.at - self.since.get((side, level), self.at)

    def firm(self, now):
        """Untuk website: pasarnya, dan sejak kapan UP dan DOWN sudah kuat."""
        live = self.since if now - self.at <= GAP else {}
        return [self.ticker, *(live.get((s, FIRM)) for s in SIDES)]


class Martingale:
    """`view` = isi website, dibuat ulang tiap ada pembelian atau hasil."""
    near = EPS  # kurang segini dari untung paling sedikit sudah dianggap cukup
    slip = 0.0  # harga batasnya segini di atas harga yang terlihat
    old = False  # ronde ini dibeli dengan aturan lama: dibiarkan selesai

    def __init__(self, db, start, target, rate, now):
        self.db, self.start, self.target, self.rate = db, start, target, rate
        self.goal = min(LEAST, target)
        self.born, self.watch = now, Watch()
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
                      "side": self.first, "flip": all(self.have.values()),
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

    # --- posisi ronde ini ---
    @property
    def first(self):
        """Arah yang dibeli di ronde ini; None: belum membeli."""
        return self.deals[0]["side"] if self.deals else None

    def net(self, side):
        """Untung ronde ini kalau `side` benar."""
        return self.have[side] - self.cost

    def gap(self):
        """Kontrak yang belum berpasangan: sebanyak ini flip pengamannya."""
        return int(self.have[self.first] - self.have[opposite(self.first)] + .5)

    def worth(self, book):
        """PnL ronde ini di harga sekarang, seandainya posisinya dijual.

        Sepasang UP dan DOWN bernilai $1. Sisanya dinilai di harga pembelinya:
        menjual UP di 80 sen sama dengan membeli DOWN di 20 sen. Yang tidak ada
        pembelinya bernilai nol. Tanpa biaya jual.
        """
        side = max(SIDES, key=self.have.get)
        value = min(self.have.values())
        left = self.have[side] - value
        for price, qty in book.no_asks if side == "yes" else book.yes_asks:
            n = min(left, qty)
            value += n * (1 - price)
            left -= n
        return value - self.cost

    # --- jumlah dan modal ---
    def unit(self, price):
        """Harga satu kontrak, termasuk biayanya."""
        return price + self.rate * price * (1 - price)

    def pay(self, price, n):
        """Modal `n` kontrak, termasuk biayanya."""
        return n * self.unit(price)

    def least(self, price=None):
        """Modal paling sedikit untuk satu ronde; bawaannya di harga termurah."""
        price = price or LOW + self.slip
        return self.pay(price, gain(self.goal)(0, 0, self.unit(price)))

    def whole(self, cash):
        """Modal terbesar satu ronde dengan saldo segini = rugi terburuknya."""
        most = self.pay(TOP, gain(self.target)(0, 0, self.unit(TOP)))
        return min(cash, max(self.least(TOP), min(most, PART * cash)))

    def size(self, levels, limit, cash, room=math.inf):
        """Jumlah kontrak paling mahal `limit`; 0: tidak jadi membeli.

        cash: saldonya. room: uang yang boleh dipakai sekarang. Pembelian yang
        baru terisi sebagian dilengkapi, selama syaratnya masih terpenuhi.
        """
        unit, won = self.unit(limit), self.net(self.first) if self.deals else 0.0
        if self.deals and won >= self.goal - self.near:
            return 0
        few, most = (gain(x - won)(0, 0, unit) for x in (self.goal, self.target))
        n = max(few, min(most, int((PART * cash - self.cost) / unit + EPS)))
        n = min(n, int(sum(q for price, q in levels if price <= limit + EPS)))
        money = min(cash - self.cost, room)
        n = min(n, int(money / unit + EPS))
        n -= n > 0 and self.pay(limit, n) > money + EPS  # biayanya dibulatkan
        return n if n >= few else 0

    # --- pembelian ---
    def look(self, ticker, book, now):
        """Dipanggil tiap kali harga pasar ini terbaca, sebelum plan()."""
        if book.asks:
            self.watch.see(ticker, book.asks, now)

    def wants(self, book, left):
        """Arah yang perlu dibeli sekarang, atau None. left: sisa detiknya."""
        if book.mid is None or self.old:
            return None
        asks, first = dict(zip(SIDES, book.asks)), self.first
        if first:
            other = opposite(first)
            if (self.gap() > 0 and left >= LAST and book.spread <= ROUGH
                    and asks[other] <= MOST + EPS
                    and self.watch.held(other, BREAK) >= CALM):
                return other
            if self.have[other]:
                return None  # sudah flip: tidak membeli apa pun lagi
        if not LATE <= left <= EARLY or book.spread > WIDE:
            return None
        for side in (first,) if first else SIDES:
            if (LOW - EPS <= asks[side] <= TOP + EPS
                    and self.watch.held(side, FIRM) >= HELD):
                return side
        return None

    def plan(self, book, left):
        """Pembelian yang perlu sekarang, atau None.

        -> (percobaan, arah, jumlah, harga rata-rata, modal)
        """
        side, run, cash = self.wants(book, left), len(self.runs), self.balance
        if not side:
            return None
        levels = book.yes_asks if side == "yes" else book.no_asks
        if self.first not in (None, side):  # flip pengaman
            got = take([x for x in levels if x[0] <= MOST + EPS], self.rate,
                       only(self.gap()))
            return (run, side, *got) if got else None
        if not self.deals and self.least() > cash:
            run, cash = run + 1, self.start  # saldonya kurang: percobaan baru
        price = dict(zip(SIDES, book.asks))[side]
        got = take(levels, self.rate, only(self.size(levels, price, cash)))
        return (max(1, run), side, *got) if got else None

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
        """Perkiraan pembelian berikutnya: [[arah, jumlah, modal, hasil, bisa?]]

        Belum membeli: arahnya None, di harga termurah, dan hasilnya kalau benar.
        Sudah membeli: flip pengamannya, dan hasil ronde itu sesudahnya.
        """
        if self.deals:
            gap = self.gap()
            if gap <= 0 or self.old:
                return []
            other, more = opposite(self.first), self.pay(ABOUT, gap)
            return [[other, gap, round(more, 2), round(min(
                self.net(self.first), self.net(other) + gap) - more, 2), True]]
        price = LOW + self.slip
        n = self.size([(0, 1e9)], price, max(self.balance, self.least()))
        cost = self.pay(price, n)
        return [[None, n, round(cost, 2), round(n - cost, 2),
                 self.least() <= self.balance]]

    def show(self):
        """Isi website dan dasbor; `open` juga dipakai mesin utama."""
        self.open = {
            "ticker": self.deals[0]["ticker"], "close": self.deals[0]["close_ts"],
            "have": {s: round(n, 2) for s, n in self.have.items()},
            "cost": round(self.cost, 2), "up": round(self.net("yes"), 2),
            "down": round(self.net("no"), 2), "side": self.first,
            # Sudah berpasangan semua: hasilnya sama ke arah mana pun.
            "locked": abs(self.have["yes"] - self.have["no"]) < 0.5,
            "deals": [{k: d[k] for k in ("ts", "side", "count", "price", "cost")}
                      for d in self.deals]} if self.deals else None
        self.view = {
            "now": {"start": self.start, "target": self.target,
                    "balance": round(self.balance, 2), "n": self.n,
                    "win": self.win, "empty": max(0, len(self.runs) - 1),
                    "open": self.open, "next": self.path(),
                    "rule": {"low": LOW, "top": TOP, "early": EARLY,
                             "late": LATE, "firm": FIRM, "held": HELD,
                             "goal": self.goal, "flip": BREAK, "last": LAST,
                             "least": math.ceil(100 * self.least()) / 100,
                             "worst": round(self.whole(
                                 max(self.balance, self.least())), 2)}},
            "total": round(self.total, 2), "worst": round(self.worst, 2),
            "longest": self.longest, "last": self.last,
            "past": list(past(self.target, self.start)),
            "runs": [list(r) for r in self.runs[-6:]],
            "score": self.score.state()}
