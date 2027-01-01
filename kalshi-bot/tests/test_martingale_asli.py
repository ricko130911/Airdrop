"""Martingale dengan uang asli: order, catatan Kalshi, batas rugi, perintah."""
import json
import math
import random
import re
from dataclasses import replace
from pathlib import Path

import pytest
import requests

from kbot import (__main__ as cli, asli, config, martingale as mg,
                  martingale_asli as ma, saldo, ui)
from kbot.config import Config
from kbot.kalshi import Book, KalshiError, fee
from kbot.martingale import (BREAK, CALM, EARLY, LAST, LATE, LOW, MOST, PART,
                             SIDES, TOP)
from kbot.store import Store
from test_asli import hp, past  # noqa: F401
from test_bot import T0, accepted, clock, make, play, prove  # noqa: F401
from test_lima import (BTC, ETH, FIVE, Rounds, cmd, fresh, lima,  # noqa: F401
                       narrow, running, tickers, write)
from test_martingale import (BROKEN, EVEN, OTHER, STRONG, YAKIN, by_hand, deals,
                             steady, turn, unit)


def enough(goal, limit):
    """Kontrak paling sedikit yang untungnya `goal` di harga batas ini."""
    return math.ceil(goal / (1 - unit(limit)) - 1e-9)


N = enough(.5, .955)  # pembelian di buku STRONG: paling mahal $11,50
PAID = N * .95 + fee(.95, N)
# Nasib satu order: (bagian yang terisi, jawabannya sampai?). "hampa" tidak
# pernah sampai ke Kalshi, jadi catatannya juga tidak ada.
FATES = {"isi": (1, True), "sebagian": (.37, True), "kosong": (0, True),
         "hilang": (1, False), "hilang sebagian": (.37, False),
         "hilang kosong": (0, False), "hampa": (None, False), "tolak": None}


class Bursa(Rounds):
    """Akun Kalshi tiruan yang menghitung uangnya sendiri.

    fates: nasib order-order berikutnya; sesudah habis, semua terisi penuh.
    late: catatannya baru terbaca sekian detik sesudah ordernya.
    """

    def __init__(self):
        super().__init__()
        self.money, self.own, self.wins = 1000.0, {}, {}
        self.fates, self.late, self.deaf = [], 0, False
        self.notes = {}   # nomor order -> (kapan, jawabannya)
        self.sent = []    # (kapan, pasar, arah, jumlah, batas, terisi, modal)
        self.open = {}    # nomor order yang catatannya belum dibaca -> pasar

    def balance(self, i):
        return self.money

    def mk(self, s, k=None):
        m = super().mk(s, k)
        return replace(m, result=m.result and self.wins.get(m.ticker, m.result))

    def buy(self, ticker, side, count, price, cid, shard):
        m = self.market(ticker)
        assert m.open_ts <= clock[0] < m.close_ts and shard == 2
        assert count == int(count) >= 1 and cid not in self.notes
        assert accepted(ticker, side, price), (side, price)
        # Satu order dalam satu waktu, sampai rondenya selesai.
        assert not [t for t in self.open.values() if t == ticker]
        self.orders.append((ticker, side, count, price))
        fate = FATES[self.fates.pop(0) if self.fates else "isi"]
        if not fate:
            raise KalshiError(400, '{"error":{"code":"insufficient_balance"}}')
        (part, heard), got, paid = fate, 0.0, 0.0
        for p, q in self.book.yes_asks if side == "yes" else self.book.no_asks:
            n = (min(q, round(count * (part or 0), 2) - got)
                 if p <= price + 1e-9 else 0)
            got, paid = got + n, paid + n * p
        price = paid / got if got else 0.0
        fees = fee(price, got) if got else 0.0
        own = self.own.setdefault(ticker, dict.fromkeys(SIDES, 0.0))
        own[side] += got
        pair = min(own.values())  # sepasang UP dan DOWN langsung dibayar $1
        self.own[ticker] = {s: n - pair for s, n in own.items()}
        self.money += pair - paid - fees
        self.sent.append((clock[0], ticker, side, count, price, got,
                          paid + fees))
        self.open[cid] = ticker
        if part is not None:
            self.notes[cid] = clock[0], (got, price, fees)
        if not heard:
            raise requests.ReadTimeout("x")
        return got, price, fees

    def outcome(self, t, side, cid):
        if self.deaf:
            raise KalshiError(503, "x")
        at, answer = self.notes.get(cid, (math.inf, None))
        if clock[0] < at + self.late:
            return None
        self.open.pop(cid, None)
        return answer

    def settle(self, ticker, result):
        """Ronde selesai: sisi yang benar dibayar."""
        self.wins[ticker] = result
        self.money += self.own.pop(ticker, {}).get(result, 0)
        self.open = {c: t for c, t in self.open.items() if t != ticker}

    def loss(self):
        """Rugi terburuk sejak awal, menurut bursa sendiri."""
        spent = {}
        for _, t, side, _, _, got, cost in self.sent:
            r = spent.setdefault(t, {"yes": 0.0, "no": 0.0, "cost": 0.0})
            r[side] += got
            r["cost"] += cost
        return -sum((r[self.wins[t]] if t in self.wins else
                     min(r["yes"], r["no"])) - r["cost"]
                    for t, r in spent.items())


@pytest.fixture
def flips(lima):  # noqa: F811
    """Mesinnya, dengan martingale uang asli saja. Akunnya tetap yang sama
    sesudah bot dinyalakan ulang."""
    api = Bursa()

    def f(book=STRONG, **kw):
        e = steady(lima(book, **{
            "only": "BTC", "trial_usd": 0, "trial_five": 0, "martingale": 1.0,
            "martingale_usd": 20., "martingale_from": T0, **kw}), .6)
        e.api = api
        api.book = book
        if e.real:
            e.real.api = api
        e.cash[2] = api.money
        return e
    return f


def bought(e):
    """[(arah, jumlah terisi, status)] semua order martingale asli."""
    return [(r["side"], r["count"], r["status"]) for r in e.db.q(
        "SELECT * FROM flips_asli ORDER BY rowid")]


def state(e):
    return e.real.view["now"]["real"]["state"]


def shown(e, cols=44):
    """Isi dasbor terminal, tanpa warna."""
    e.publish(clock[0])
    clock[0] += 2
    e.publish(clock[0])
    text = ui.render(e.cfg, e.db, clock[0], cols)
    assert {ui.width(x) for x in text.split("\n")} == {44 if cols < 87 else 87}
    return ui.ANSI.sub("", text)


class Meja:
    """Mesin yang asli, tapi hanya martingalenya, dengan harga yang diatur."""

    def __init__(self, flips, **kw):
        self.make, self.kw, self.k = flips, kw, -1
        self.on()

    def on(self):
        """Nyalakan (lagi)."""
        self.e, self.done = self.make(**self.kw), []
        self.api = self.e.api

    def next(self):
        self.k += 1
        self.m = self.api.mk(BTC, self.k)

    def show(self, left, book, real=None):
        """Bot melihat order book ini -> order yang dikirim.

        real: isinya waktu ordernya tiba, kalau berbeda.
        """
        clock[0], e = self.m.close_ts - left, self.e
        self.api.book = real or book
        e.cash[2] = self.api.money
        before = len(self.api.orders)
        e.wager(self.m, book, clock[0], self.done)
        self.done = []
        return self.api.orders[before:]

    def see(self, left, up, down=None, shift=0.0):
        """shift: harganya naik segini sebelum ordernya tiba."""
        down = round(1.01 - up, 3) if down is None else down
        return self.show(left, *(Book([(up + x, 1e6)], [(down + x, 1e6)])
                                 for x in (0, shift)))

    def stay(self, since, until, up, down=None):
        """Harga ini tiap detik, dari sisa `since` sampai `until`."""
        return [x for left in range(since, until - 1, -1)
                for x in self.see(left, up, down)]

    def rise(self, until=651, side="yes"):
        """Arah ini kuat lebih dari semenit, tapi belum di harga yang dibeli."""
        assert not self.stay(until + 62, until, *pair(side, .93))

    def bought(self, price=LOW, left=650, side="yes"):
        """Membeli arah ini, lalu ordernya dicocokkan -> jumlah kontrak"""
        self.rise(left + 1, side)
        (order,) = self.see(left, *pair(side, price))
        assert order[1] == side and not self.see(left - 2, *pair(side, price))
        return order[2]

    def fall(self, left, other=.55, side="yes", **kw):
        """Arah yang dibeli patah mulai sisa `left` -> ordernya sesudah CALM"""
        now = pair(OTHER[side], other)
        assert not self.stay(left, left - CALM + 1, *now)
        return self.see(left - CALM, *now, **kw)

    def end(self, result):
        """Rondenya selesai, dan hasilnya diumumkan."""
        t = self.m.ticker
        clock[0] = self.m.close_ts + 3
        self.api.settle(t, result)
        if self.e.db.one("SELECT 1 FROM markets WHERE ticker=?", t):
            self.e.finish(self.api.mk(BTC, self.k))
            self.done = [t]
        self.e.wager(None, None, clock[0], self.done)
        self.done = []

    def walk(self, r, step=5):
        """Satu ronde yang naik ke satu arah, dan kadang patah di tengahnya.
        -> [(sisa, UP, DOWN)], yang benar"""
        z, prices, aim = 0.0, [], r.choice([-1, 1]) * r.uniform(1.4, 1.9)
        broken = r.choice([0, 0, r.uniform(100, 640)])
        for left in range(895, 0, -step):
            if left < broken:
                aim, broken = -aim * r.uniform(0, 1), 0
            z += (aim - z) * .012 * step + r.gauss(0, .03 * step ** .5)
            up = min(.99, max(.01, math.ceil(
                (.5 + .49 * math.tanh(z)) * 100) / 100))
            prices.append((left, up, round(1.01 - up, 2)))
        return prices, "yes" if z > 0 else "no"


def pair(side, price):
    """Harga UP dan DOWN, kalau arah ini harganya segini."""
    both = price, round(1.01 - price, 3)
    return both if side == "yes" else both[::-1]


# --- yang dibeli ---
def test_buys_the_strong_side_with_one_order(flips):
    e = flips()
    play(e, T0 + 176, 64)
    assert e.api.orders == []
    play(e, T0 + 240, 240)
    # Terlihat 95 sen, batas ordernya setengah sen di atasnya.
    assert e.api.orders == [(f"{BTC}-1", "yes", 12, .955)] and N == 12
    assert bought(e) == [("yes", N, "cocok")]
    r = e.db.q("SELECT * FROM flips_asli")[0]
    assert (r["ts"], round(r["price"], 6), r["want"], r["top"]) == (
        T0 + 240, .95, N, .955)
    assert r["cost"] == pytest.approx(PAID)
    # Tidak bercampur dengan simulasinya maupun jalur lain.
    assert deals(e) == [] == e.db.q("SELECT * FROM trades WHERE mode='live'")
    assert e.waiting.count(f"{BTC}-1") == 1
    now = e.summary(clock[0])["martingale"]["now"]
    assert now["open"]["have"] == {"yes": N, "no": 0}
    assert now["real"] == {"state": "aktif", "why": "aktif", "stop": 0,
                           "sent": 1, "filled": 1, "checked": 1, "same": 1,
                           "refused": None}


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("ask,limit", [
    (LOW - .001, None), (LOW, LOW + .005), (.964, .969), (.966, TOP), (TOP, TOP),
    (TOP + .001, None)])
def test_first_order_never_pays_more_than_the_rule(flips, side, ask, limit):
    t = Meja(flips)
    t.next()
    t.rise(side=side)
    got = t.see(650, *pair(side, ask))
    assert [x[1:] for x in got] == (
        [(side, enough(.5, limit), limit)] if limit else [])


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("ask,limit", [
    (BREAK - .01, None), (BREAK, .53), (.80, .83), (.83, MOST), (MOST, MOST),
    (MOST + .01, None)])
def test_flip_never_pays_more_than_the_rule(flips, side, ask, limit):
    t = Meja(flips)
    t.next()
    n = t.bought(side=side)
    assert [x[1:] for x in t.fall(600, ask, side)] == (
        [(OTHER[side], n, limit)] * bool(limit))


@pytest.mark.parametrize("usd,goal,counts", [
    (20., 1., (12, 16, 18)), (18., 1., (12, 16, 18)), (100., .5, (12, 16, 18)),
    (40., 1., (20, 20, 20)), (100., 1., (24, 31, 36)), (1000., 2., (48, 62, 72))])
def test_how_many_contracts(flips, usd, goal, counts):
    """Paling sedikit untung $0,50; lebih dari itu hanya dari separuh saldonya."""
    for price, n in zip((.95, .96, .97), counts):
        t = Meja(flips, martingale=goal, martingale_usd=usd, daily_loss_usd=1e9)
        t.e.db.q("DELETE FROM flips_asli")
        t.on()
        t.next()
        assert t.bought(price) == n
        g, limit = t.e.real, min(TOP, round(price + .005, 3))
        assert .5 <= n * (1 - unit(limit)) <= g.net("yes") + 1e-4
        assert n == enough(.5, limit) or n * unit(limit) <= PART * usd


@pytest.mark.parametrize("result", SIDES)
@pytest.mark.parametrize("flip", [0, 1])
def test_the_money_adds_up(flips, result, flip):
    """Saldo di bursa berubah persis sebesar hasil yang ditampilkan."""
    e = flips()
    play(e, T0 + 176, 70)
    if flip:
        turn(e, 300, BROKEN, CALM)
        assert len(e.api.orders) == 1
        turn(e, 300 + CALM, BROKEN, 30)  # tetap di situ: tidak dibeli lagi
        for at, book in ((335, STRONG), (480, BROKEN), (560, EVEN), (650, STRONG)):
            turn(e, at, book, 70)  # gocek, berapa kali pun: tidak dikejar
    assert e.api.orders == [(f"{BTC}-1", "yes", N, .955),
                            (f"{BTC}-1", "no", N, .58)][:1 + flip]
    assert {x[2] for x in bought(e)} == {"cocok"}
    cost = PAID + flip * (N * .55 + fee(.55, N))
    o = e.real.open
    assert o["have"] == {"yes": N, "no": N * flip} and o["locked"] == bool(flip)
    assert (o["cost"], o["up"], o["down"]) == tuple(
        round(x, 2) for x in (cost, N - cost, N * flip - cost))
    assert e.db.flip_risk() == pytest.approx(cost - N * flip)
    e.api.win = result
    play(e, T0 + 900, 8)
    e.api.settle(f"{BTC}-1", result)
    gain = (N if flip or result == "yes" else 0) - cost
    now = e.real.view["now"]
    assert (now["n"], now["win"], now["open"]) == (1, gain > 0, None)
    assert now["balance"] == round(20 + gain, 2)
    assert e.real.view["last"][0]["flip"] == bool(flip)
    assert e.db.flipped(T0) == pytest.approx(gain)
    assert e.api.money - 1000 == pytest.approx(gain) and e.db.flip_risk() == 0
    e.api.book = STRONG
    play(e, T0 + 1076, 70)  # ronde berikutnya: tidak dibesarkan karena rugi
    assert [x[2] for x in e.api.orders[1 + flip:]] == (
        [] if gain < -9 else [N])


@pytest.mark.parametrize("usd,goal", [(20., 1.), (30., .5), (100., 1.),
                                      (40., 2.), (1000., 1.5)])
def test_same_purchases_as_the_simulation(flips, monkeypatch, usd, goal):
    """Selama semua order terisi di harga yang terlihat, aturannya sama."""
    monkeypatch.setattr(ma, "SLIP", 0)
    monkeypatch.setattr(ma.Real, "slip", 0)
    r, cash, seen_flips = random.Random(usd), usd, 0
    t = Meja(flips, martingale=goal, martingale_usd=usd, daily_loss_usd=1e9)
    for _ in range(150):
        t.next()
        prices, y = t.walk(r)
        have, seen, net = by_hand(prices, cash, cash, goal)
        got = [x for p in prices for x in t.see(*p)]
        assert [x[1:3] for x in got] == seen
        t.end(y)
        cash += net[y] if seen else 0
        seen_flips += len(seen) > 1
        assert t.e.real.balance == pytest.approx(cash, abs=1e-3 * (t.k + 1))
        cash = t.e.real.balance
        if t.e.real.over():
            break
    assert seen_flips and t.e.real.view["now"]["n"] >= 4
    assert t.api.money == pytest.approx(1000 + cash - usd)


def test_enough_even_when_the_price_slips(flips):
    """Harganya naik selama order di jalan: untungnya tetap paling sedikit $0,50,
    dan flipnya tetap sama banyak."""
    r = random.Random(8)
    t = Meja(flips, martingale=.5, martingale_usd=1000., daily_loss_usd=1e9)
    got = {"cukup": 0, "lewat": 0, "flip": 0}
    for _ in range(150):
        t.next()
        prices, y = t.walk(r)
        for left, up, down in prices:
            g = t.e.real
            shift = .03 if g.deals else .005
            if not t.see(left, up, down, shift=shift):
                continue
            t.see(left - 2, up, down, shift=shift)  # dicocokkan
            _, side, n, limit = t.api.orders[-1]
            assert {x[2] for x in bought(t.e)} == {"cocok"}
            if not bought(t.e)[-1][1]:  # sudah di harga termahalnya
                got["lewat"] += 1
                assert limit == (MOST if g.deals else TOP)
            elif side == g.first:
                got["cukup"] += 1
                assert .5 - 1e-3 <= g.net(side) < .55
            else:
                got["flip"] += 1
                assert g.have == dict.fromkeys(SIDES, n)
        t.end(y)
    assert min(got.values()) > 3, got


def test_partly_filled_orders_are_completed(flips):
    t = Meja(flips, martingale_usd=30.)
    t.next()
    t.rise()
    t.api.fates = ["sebagian"]
    assert t.see(650, .95)[0][1:3] == ("yes", 15)  # separuh dari $30
    g, first = t.e.real, round(.37 * 15, 2)
    assert not t.stay(648, 645, .98)  # di luar 95-97 sen: ditunggu
    assert g.have == {"yes": pytest.approx(first), "no": 0}
    assert g.net("yes") < .3
    most = int((15 - g.cost) / unit(.955))  # sampai separuh saldonya lagi
    (more,) = t.see(644, .95)
    assert more[1:3] == ("yes", most) and most > 5
    t.see(643, .95)
    assert g.net("yes") >= .5 and not t.stay(642, 610, .95)
    have = g.have["yes"]
    assert have == pytest.approx(first + more[2]) and have != int(have)
    t.api.fates = ["sebagian"]
    (one,) = t.fall(600)
    assert one[1:] == ("no", int(have + .5), .58)
    assert not t.stay(594, 590, .52)  # pulih sebentar: ditunggu
    assert g.gap() > 5 and not g.open["locked"]
    (two,) = t.fall(589)
    t.see(583, .46, .55)
    assert two[1:3] == ("no", int(have - round(.37 * one[2], 2) + .5))
    assert abs(g.have["yes"] - g.have["no"]) < .5 and g.open["locked"]
    assert not t.stay(582, 420, .46, .55) and not t.stay(419, 181, .95)
    t.end("no")
    assert t.api.money - 1000 == pytest.approx(g.balance - 30)


def test_completing_stays_within_the_limit(flips):
    """Harganya naik sebelum lengkap: sisanya tidak dipaksakan."""
    t = Meja(flips, martingale_usd=12.)
    t.next()
    t.rise()
    t.api.fates = ["sebagian"]
    assert t.see(650, .95)[0][2] == N
    assert not t.stay(649, 640, TOP)  # $4,23 + 11 kontrak = $14,93
    assert t.see(639, .95)[0][2] == 7
    t.end("no")
    assert 10.8 < t.api.loss() <= 12 and state(t.e) == "habis"
    last = t.e.real.last[0]  # dua order ke arah yang sama bukan flip
    assert last["buys"] == 2 and not last["flip"]


def test_a_partly_filled_flip_ends_the_buying(flips):
    """Sesudah mulai flip, arah yang pertama tidak pernah ditambah lagi,
    walau uangnya cukup."""
    t = Meja(flips, martingale=.5, martingale_usd=1e4, daily_loss_usd=1e5)
    t.next()
    t.rise()
    t.api.fates = ["sebagian", "sebagian"]
    t.see(650, .95)
    assert t.fall(649)[0][1:3] == ("no", 4)
    t.see(643, .95)
    assert t.e.real.have["no"] == pytest.approx(round(.37 * 4, 2))
    assert not t.stay(642, 420, .95) and len(t.api.orders) == 2


@pytest.mark.parametrize("fate", ["isi", "sebagian"])
def test_a_jump_over_the_flip_buys_nothing(flips, fate):
    """Sisi lain yang tiba-tiba kuat bukan pembelian pertama yang kedua."""
    t = Meja(flips, martingale_usd=1e4, daily_loss_usd=1e5)
    t.next()
    t.rise()
    t.api.fates = [fate]
    assert t.see(650, .95)
    assert not t.stay(649, 420, *pair("no", .95)) and len(t.api.orders) == 1


def test_orders_reach_every_seller_they_count_on(flips):
    t = Meja(flips)
    t.next()
    t.rise()
    down = [(.06, 99)]
    assert not t.show(650, Book([(.95, N - 1)], down))  # penjualnya kurang
    assert t.show(649, Book([(.95, 3), (.953, N - 3)], down))[0][2:] == (N, .955)
    t.show(648, Book([(.95, 99)], down))
    assert t.e.real.have["yes"] == N
    # Flip: sebanyak yang dijual, sisanya menyusul.
    book = Book([(.46, 99)], [(.55, 5)])
    got = [x[2:] for left in range(600, 590, -1) for x in t.show(left, book)]
    assert got == [(5, .58), (5, .58), (2, .58)]
    assert t.e.real.open["locked"]
    t.end("yes")
    t.next()
    t.bought()
    book = Book([(.46, 99)], [(.55, 5), (.60, 20), (MOST + .01, 99)])
    got = [x[2:] for left in range(600, 590, -1) for x in t.show(left, book)]
    assert got == [(N, .63)] and t.e.real.open["locked"]


def test_a_big_flip_takes_only_what_is_cheap_enough(flips):
    """Harga batasnya sampai ke penjual ke-22; yang di atas 85 sen tidak ikut."""
    t = Meja(flips, martingale_usd=100.)
    t.next()
    assert t.bought() == 24
    book = Book([(.42, 99)], [(.60, 20), (.70, 2), (MOST + .01, 1e6)])
    got = [x[2:] for left in range(600, 590, -1) for x in t.show(left, book)]
    assert got == [(22, .73), (2, .63)] and t.e.real.open["locked"]


def test_the_rounded_fee_counts_too(flips):
    """18 kontrak di 97 sen: $17,496666, dan yang ditagih $17,4967."""
    for usd, buys in ((17.49668, 0), (17.4967, 1)):
        t = Meja(flips, martingale_usd=usd)
        t.next()
        t.rise()
        assert len(t.see(650, TOP)) == buys


def test_what_is_left_for_the_other_lanes(flips):
    """Sesudah order, sebelum saldonya dibaca lagi. Flip tidak memakai saldo:
    sepasang UP dan DOWN langsung dibayar $1."""
    t = Meja(flips)
    t.next()
    t.rise()
    t.see(650, .95)
    assert t.e.cash[2] == pytest.approx(1000 - t.e.real.pay(.955, N))
    before = t.api.money
    assert t.fall(600) and t.e.cash[2] == before < t.api.money


@pytest.mark.parametrize("part,more", [(.95, 0), (.93, 0), (.85, 2)])
def test_a_few_cents_short_is_left_alone(flips, monkeypatch, part, more):
    monkeypatch.setitem(FATES, "hampir", (part, True))
    t = Meja(flips)
    t.next()
    t.rise()
    t.api.fates = ["hampir"]
    assert t.see(650, .95, shift=.005)
    assert .4 < t.e.real.net("yes") < .5
    got = t.stay(649, 640, .95)
    assert [x[2] for x in got] == [more] * bool(more)
    assert t.e.real.net("yes") > .5 - t.e.real.near


def test_the_smallest_limit_in_the_dialog_pays_for_any_round(flips):
    """$18 dengan untung sampai $1, juga di harga yang termahal."""
    t = Meja(flips, martingale_usd=18.)
    t.next()
    assert t.bought(TOP) == 18
    t.end("no")
    assert 17.4 < t.api.loss() <= 17.5 and state(t.e) == "habis"


def test_numbers_used_for_the_orders():
    assert (ma.SLIP, ma.HURRY, ma.SURE, ma.Real.near, ma.Real.slip) == (
        .005, .03, 600, .05, .005)


# --- jawaban dan catatan Kalshi ---
@pytest.mark.parametrize("status,code", [
    (503, ""), (500, ""), (408, ""), (409, "order_in_progress"),
    (409, "order_already_exists")])
def test_unclear_refusal_is_not_a_refusal(flips, monkeypatch, status, code):
    """Ordernya mungkin tetap diproses: dicari di catatan, tidak dikirim lagi."""
    e = flips()
    real = e.api.buy

    def buy(*a):
        real(*a)
        raise KalshiError(status, f'{{"error":{{"code":"{code}"}}}}')
    monkeypatch.setattr(e.api, "buy", buy)
    play(e, T0 + 176, 90)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", N, "susulan")]
    assert e.real.view["now"]["real"]["refused"] is None


def test_answer_is_still_checked_after_a_restart(flips):
    e = flips()
    e.api.late = 40
    play(e, T0 + 176, 69)
    assert bought(e) == [("yes", N, "jawab")]
    e = flips(BROKEN)
    play(e, T0 + 250, 25)
    assert len(e.api.orders) == 1  # belum cocok, jadi belum flip
    e.api.late = 0
    play(e, T0 + 275, 30)
    assert [x[2] for x in bought(e)] == ["cocok"] * 2


def test_records_are_not_asked_for_too_often(flips, monkeypatch):
    t, at = Meja(flips), []
    t.api.late, real = 1e9, t.api.outcome
    monkeypatch.setattr(t.api, "outcome",
                        lambda *a: at.append(clock[0]) or real(*a))
    t.next()
    t.rise()
    assert len(t.stay(650, 531, .95)) == 1
    assert [round(b - a) for a, b in zip([t.m.close_ts - 650, *at], at)] == [
        1, 2, 2, 2, 2, 20, 20, 20, 20, 20]


def test_order_is_not_written_off_while_the_records_are_unreachable(flips):
    """Rondenya sudah selesai, sudah lewat 10 menit, tapi Kalshi diam."""
    e = flips()
    e.api.fates, e.api.deaf = ["hilang"], True
    play(e, T0 + 176, 70)
    play(e, T0 + 900, 30)
    play(e, T0 + 1500, 60)
    assert bought(e) == [("yes", 0, "kirim")] and len(e.api.orders) == 1
    e.api.deaf = False
    play(e, T0 + 1560, 25)
    assert bought(e)[0] == ("yes", N, "susulan")


def test_answer_counts_when_the_record_never_comes(flips):
    e = flips()
    e.api.late, e.api.win = 1e9, "no"
    play(e, T0 + 176, 70)
    play(e, T0 + 900, 30)
    play(e, T0 + 1500, 60)
    assert bought(e)[0] == ("yes", N, "hilang")
    assert e.real.balance == pytest.approx(20 - PAID)


@pytest.mark.parametrize("record,status", [
    ((12.0, .95, .0399), "cocok"), ((12.0, .94, .0474), "beda"),
    ((12.0, .95, .0499), "beda"), ((13.0, .95, .0433), "beda")])
def test_the_record_decides_what_was_paid(flips, record, status):
    e = flips()
    e.api.late = 5
    play(e, T0 + 176, 68)
    e.api.notes[next(iter(e.api.notes))] = 0, record
    play(e, T0 + 244, 10)
    assert bought(e) == [("yes", record[0], status)]
    n, price, fees = record
    assert e.db.flip_risk() == pytest.approx(n * price + fees)


def test_every_unclear_order_is_looked_up(flips):
    """Walau biasanya hanya satu: jangan ada yang tertinggal."""
    e = flips()
    play(e, T0 + 1, 2)
    e.track(e.api.mk(BTC))
    for i in range(3):
        e.db.q("INSERT INTO flips_asli VALUES(?,?,?,'yes',2,.955,0,.955,1.92,"
               "'kirim')", f"x{i}", f"{BTC}-1", T0 + 1 + i)
        e.api.notes[f"x{i}"] = 0, (1.0, .95, .0034)
    e = flips()
    play(e, T0 + 10, 20)
    assert bought(e) == [("yes", 1, "susulan")] * 3


@pytest.mark.parametrize("fate,got", [("hilang", N), ("hilang kosong", 0)])
def test_lost_answer_is_looked_up_not_resent(flips, fate, got):
    e = flips()
    e.api.fates, e.api.late = [fate], 6
    play(e, T0 + 176, 69)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 0, "kirim")]
    # Selama belum jelas, modal terbesarnya dihitung hilang.
    assert e.db.flip_risk() == pytest.approx(N * .955 + fee(.955, N))
    assert e.real.open is None
    play(e, T0 + 245, 20)
    assert bought(e)[0] == ("yes", got, "susulan")
    assert len(e.api.orders) == (1 if got else 2)
    assert e.real.open["have"] == {"yes": N, "no": 0}


def test_order_that_never_arrived_waits_for_the_result(flips, caplog):
    """Tidak ada di catatan: bisa saja terlambat, jadi tidak dibeli lagi."""
    e = flips()
    e.api.fates = ["hampa"]
    play(e, T0 + 176, 94)
    assert state(e) == "cek" and "menunggu kepastian" in shown(e)
    play(e, T0 + 280, 610)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 0, "kirim")]
    assert e.db.flip_risk() > 1
    play(e, T0 + 900, 30)
    assert bought(e)[0] == ("yes", 0, "hilang") and e.db.flip_risk() == 0
    assert e.real.balance == 20 and state(e) == "aktif"
    assert "order martingale" in caplog.text.lower()
    play(e, T0 + 1076, 70)
    assert e.api.orders[1:] == [(f"{BTC}-2", "yes", N, .955)]


@pytest.mark.parametrize("late", [300, 590])
def test_lost_answer_at_the_end_of_the_round(flips, late):
    """Catatannya baru terbaca sesudah rondenya selesai: tetap dihitung."""
    t = Meja(flips, martingale=.5, martingale_usd=40.)
    t.next()
    n = t.bought()
    t.api.fates, t.api.late = ["hilang"], late
    assert t.fall(LAST + CALM)[0][1:3] == ("no", n)
    t.end("yes")
    t.next()
    before = len(t.api.orders)
    seen = [left for left in range(890, LATE - 1, -5) if t.see(left, .95)]
    assert bought(t.e)[1] == ("no", n, "susulan")
    assert t.e.real.balance == pytest.approx(
        40 + n - PAID - n * .55 - fee(.55, n))
    # Ronde berikutnya baru mulai sesudah order tadi jelas.
    assert len(t.api.orders) > before and 900 - seen[0] + LAST >= late
    assert seen[0] == 660 if late == 300 else LATE <= seen[0] <= 490


def test_answer_says_nothing_but_the_record_says_bought(flips):
    """Satu jawaban keliru tidak boleh membuat bot membeli berkali-kali."""
    e = flips()
    e.api.fates, e.api.late = ["kosong"], 1e9
    play(e, T0 + 176, 130)
    assert len(e.api.orders) == 1
    cid = next(iter(e.api.notes))
    e.api.notes[cid], e.api.late = (0, (12.0, .94, .0474)), 0
    play(e, T0 + 306, 60)
    assert bought(e) == [("yes", N, "beda")] and len(e.api.orders) == 1
    r = e.db.q("SELECT price, cost FROM flips_asli")[0]
    assert tuple(r) == (.94, pytest.approx(12 * .94 + .0474))
    real = e.real.view["now"]["real"]
    assert (real["checked"], real["same"]) == (1, 0)
    assert "cocok dengan catatan Kalshi: 0/1" in shown(e)


def test_record_that_lags_behind_the_answer_is_not_believed_yet(flips):
    e = flips()
    play(e, T0 + 176, 65)  # terisi
    cid = next(iter(e.api.notes))
    whole = e.api.notes[cid]
    e.api.notes[cid] = 0, (0.0, 0.0, 0.0)  # catatannya masih yang lama
    e.api.book = BROKEN
    play(e, T0 + 241, 60)
    assert len(e.api.orders) == 1 and e.real.open["have"]["yes"] == N
    e.api.notes[cid] = whole
    play(e, T0 + 301, 25)
    assert [x[1] for x in e.api.orders] == ["yes", "no"]
    assert [x[2] for x in bought(e)] == ["cocok"] * 2
    # Kalau sampai hasilnya keluar pun tetap begitu, catatannya yang dipakai.
    e.api.settle(f"{BTC}-1", "no")
    fresh(e)
    e.db.q("DELETE FROM flips_asli")
    e = flips(martingale_from=T0 + 900)
    play(e, T0 + 1076, 65)
    e.api.notes[list(e.api.notes)[-1]] = 0, (0.0, 0.0, 0.0)
    play(e, T0 + 1141, 60)
    assert len(e.api.orders) == 3
    play(e, T0 + 1800, 30)
    assert bought(e)[0] == ("yes", 0, "beda") and e.real.balance == 20


def test_unreachable_records_stop_new_orders(flips):
    e = flips()
    e.api.deaf = True
    play(e, T0 + 176, 70)
    e.api.book = BROKEN
    play(e, T0 + 246, 200)
    assert len(e.api.orders) == 1 and state(e) == "cek"
    e.api.deaf = False
    play(e, T0 + 446, 25)
    assert [x[1] for x in e.api.orders] == ["yes", "no"]
    assert state(e) == "aktif"


def test_refused_first_order_skips_the_round(flips):
    e = flips()
    e.api.fates = ["tolak"]
    play(e, T0 + 176, 300)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 0, "tolak")]
    assert e.db.flip_risk() == 0 and e.real.balance == 20
    real = e.real.view["now"]["real"]
    assert real["sent"] == 0 and real["refused"]
    assert "ditolak" in shown(e)
    play(e, T0 + 1076, 70)
    assert len(e.api.orders) == 2 and bought(e)[1][1:] == (N, "cocok")
    assert e.real.view["now"]["real"]["refused"] is None


def test_refused_flip_is_tried_again_but_not_hammered(flips):
    e = flips()
    play(e, T0 + 176, 70)
    e.api.book, e.api.fates = BROKEN, ["tolak"] * 99
    play(e, T0 + 300, 300)
    at = [t for t, in e.db.q("SELECT ts FROM flips_asli WHERE status='tolak'")]
    assert [round(b - a) for a, b in zip(at, at[1:])] == [10, 20, 40, 60, 60,
                                                          60][:len(at) - 1]
    assert len(at) >= 6
    e.api.fates = []
    play(e, T0 + 600, 70)
    assert bought(e)[-1] == ("no", N, "cocok")


def test_unfilled_orders_are_retried_ever_more_slowly(flips):
    t = Meja(flips)
    t.next()
    t.rise(EARLY + 1)
    t.api.fates = ["kosong"] * 99
    at = [left for left in range(EARLY, LATE - 1, -1) if t.see(left, .95)]
    # Satu detik untuk mencocokkan, lalu jeda 1, 2, 4, ... paling lama 60.
    assert [a - b for a, b in zip(at, at[1:])] == [2, 3, 5, 9, 17, 33, 61, 61]
    assert {x[1:] for x in bought(t.e)} == {(0, "cocok")}
    assert t.e.db.flip_risk() == 0 and t.api.money == 1000
    t.next()  # ronde baru: hitungannya mulai lagi dari awal
    t.rise(EARLY + 1)
    assert [left for left in range(EARLY, EARLY - 9, -1) if t.see(left, .95)
            ] == [EARLY, EARLY - 2, EARLY - 5]
    t.api.fates = []
    assert len(t.stay(EARLY - 9, 640, .95)) == 1
    t.api.fates = ["kosong"] * 2  # begitu juga sesudah ada yang terisi
    assert [left for left in range(600, 585, -1) if t.see(left, .46, .55)] == [
        595, 593, 590]


# --- mati di tengah jalan ---
@pytest.mark.parametrize("part", ["isi", "hilang", "kosong", "hampa"])
def test_restart_right_after_sending(flips, monkeypatch, part):
    """Bot mati tepat sesudah ordernya dikirim, sebelum jawabannya dicatat."""
    e = flips()
    e.api.fates, real = [part], e.api.buy

    def crash(*a):
        try:
            real(*a)
        except requests.RequestException:
            pass
        raise SystemExit
    monkeypatch.setattr(e.api, "buy", crash)
    with pytest.raises(SystemExit):
        play(e, T0 + 176, 70)
    assert bought(e) == [("yes", 0, "kirim")]
    monkeypatch.setattr(e.api, "buy", real)
    e = flips()
    assert e.real.wait and e.db.flip_risk() > 1
    play(e, T0 + 250, 200)
    n = {"isi": 1, "hilang": 1, "kosong": 2, "hampa": 1}[part]
    assert len(e.api.orders) == n
    assert sum(x[1] for x in bought(e)) == (0 if part == "hampa" else N)
    assert f"{BTC}-1" in e.waiting


def test_restart_continues_the_round(flips):
    e = flips()
    play(e, T0 + 176, 70)
    before = json.loads(json.dumps(e.real.view))
    e = flips()
    play(e, T0 + 250, 10)
    assert e.real.view == before and len(e.api.orders) == 1
    turn(e, 270, BROKEN, CALM + 4)  # patah sesudah dinyalakan ulang
    before = json.loads(json.dumps(e.real.view))
    e = flips(BROKEN)
    play(e, T0 + 290, 30)
    turn(e, 320, STRONG, 120)  # dan tidak ada yang dibeli lagi
    assert e.real.view == before
    assert [x[1] for x in e.api.orders] == ["yes", "no"]
    clock[0] = T0 + 5 * 86400 + 700  # hasilnya keluar selama bot mati
    e = flips()
    e.api.win = "no"
    assert e.waiting == [f"{BTC}-1"]  # berapa lama pun
    play(e, clock[0], 8)
    assert (e.real.view["now"]["n"], e.real.open) == (1, None)


def test_a_round_of_the_old_rule_is_left_to_finish(flips):
    """kbot perbarui di tengah ronde: 2 kontrak yang dulu tidak di-flip, dan
    saldonya diteruskan."""
    e = flips()
    play(e, T0 + 1, 2)
    e.track(e.api.mk(BTC))
    e.db.q("INSERT INTO flips_asli VALUES('x',?,?,'yes',2,.52,2,.51,1.055,"
           "'cocok')", f"{BTC}-1", T0 + 60)
    e = flips()
    play(e, T0 + 176, 70)
    turn(e, 300, BROKEN, 60)
    assert e.api.orders == [] and e.real.open["have"] == {"yes": 2, "no": 0}
    assert e.real.view["now"]["next"] == [] and "POSISI 2 kontrak" in shown(e)
    e.api.win = "no"
    play(e, T0 + 900, 8)
    assert e.real.balance == pytest.approx(20 - 1.055)
    e.api.book = STRONG
    play(e, T0 + 1076, 70)
    assert e.api.orders == [(f"{BTC}-2", "yes", N, .955)]
    assert len(e.real.view["now"]["next"]) == 1


# --- batas ---
def test_never_loses_more_than_its_own_limit(flips):
    t = Meja(flips, martingale_usd=15.)
    t.next()
    t.rise()
    assert not t.see(650, .96)  # untung $0,50 butuh $15,48
    assert t.see(649, .95)[0][2] == N  # di sini $11,50
    t.end("no")
    assert t.e.real.balance == pytest.approx(15 - t.api.loss())
    assert 11 < t.api.loss() <= 11.5 and state(t.e) == "habis"


@pytest.mark.parametrize("usd,rounds", [
    (11.49, 0), (11.5, 1), (22.93, 1), (22.95, 2), (46., 3), (80., 4)])
def test_stops_for_good_when_a_round_is_not_affordable(flips, usd, rounds):
    """Satu ronde: paling sedikit $11,50, dan paling banyak separuh saldonya."""
    t = Meja(flips, martingale_usd=usd, daily_loss_usd=99.)
    t.next()
    while not t.e.real.over():
        t.bought()
        t.end("no")
        t.next()
    assert len(t.api.orders) == rounds == t.e.real.view["now"]["n"]
    assert state(t.e) == "habis" and t.api.loss() <= usd
    assert "berhenti: sisa batas rugi tidak cukup" in shown(t.e)
    for _ in range(3):
        t.on()  # juga sesudah dinyalakan ulang
        t.rise()
        assert not t.stay(650, 420, .95)
        t.next()
    assert len(t.api.orders) == rounds and state(t.e) == "habis"
    # Perintahnya dijalankan lagi: mulai dari nol.
    t.kw.update(martingale_from=clock[0], martingale_usd=12.)
    t.on()
    t.next()
    assert t.bought() == N and t.e.real.start == 12


def test_stops_after_the_chosen_profit(flips):
    t = Meja(flips, martingale_stop=1.)
    t.next()
    for i in range(2):
        assert state(t.e) == "aktif"
        t.bought()
        t.end("yes")
        t.next()
    assert t.e.real.balance - 20 == pytest.approx(2 * (N - PAID))
    t.rise()
    assert state(t.e) == "untung" and not t.stay(650, 600, .95)
    assert "berhenti: untung $1 tercapai" in shown(t.e)
    t.on()
    assert not t.stay(590, 420, .95)


def test_open_round_is_finished_after_reaching_the_goal(flips):
    """Berhenti berarti tidak ada ronde baru, bukan meninggalkan yang jalan."""
    t = Meja(flips, martingale_usd=40., martingale=.5)
    t.next()
    t.bought()
    t.end("yes")
    t.next()
    n = t.bought()
    t.kw.update(martingale_stop=.5)  # baru dipasang, di tengah ronde
    t.on()
    t.see(640, .95)
    assert t.e.real.over() == "untung" and state(t.e) == "aktif"
    assert t.fall(600)[0][1:3] == ("no", n)
    t.end("no")
    assert state(t.e) == "aktif"  # untungnya tidak sampai segitu lagi


def test_daily_limit_covers_everything(flips):
    """Rugi di jalur lain hari ini ikut dihitung, dan sebaliknya."""
    t = Meja(flips)
    least = t.e.real.least()
    past(t.e, -29.5)
    t.next()
    t.rise()
    assert not t.see(650, .95) and state(t.e) == "jeda"
    assert "jeda: batas rugi hari ini, sampai 00.00" in shown(t.e)
    t.rise(639)
    t.e.db.q("DELETE FROM trades")
    past(t.e, -(30 - least + .01))  # sisanya kurang sesen untuk satu ronde
    assert not t.stay(638, 620, .95) and state(t.e) == "jeda"
    t.e.db.q("DELETE FROM trades")
    past(t.e, -(30 - least - .01))
    got = t.stay(619, 600, .96)  # dilihat lagi tiap 10 detik
    assert not got and state(t.e) == "aktif"  # di 96 sen belum cukup
    assert [x[2] for x in t.stay(599, 590, .95)] == [N]
    left = least + .01 - PAID
    assert t.e.day_left("live", clock[0]) == pytest.approx(left, abs=1e-3)
    # Flip hanya mengurangi rugi: tetap jalan walau batasnya sudah lewat.
    past(t.e, -40)
    assert t.e.day_left("live", clock[0]) < 0
    assert t.fall(580)[0][1:3] == ("no", N)
    t.end("no")
    lost = PAID + N * .55 + fee(.55, N) - N
    assert t.e.day_left("live", clock[0]) == pytest.approx(
        least + .01 - 40 - lost, abs=1e-3)
    assert t.e.day_left("live", clock[0] + 86400) == 30


def test_the_pause_ends_at_midnight(flips):
    """T0 jam 21.00: ronde ke-13 dibuka tepat tengah malam."""
    t = Meja(flips)
    past(t.e, -29.5)
    for k in (0, 11):
        t.k = k - 1
        t.next()
        t.rise()
        assert not t.stay(650, 420, .95) and state(t.e) == "jeda"
    t.next()
    assert t.bought() == N and state(t.e) == "aktif"


def test_waits_when_the_balance_is_too_small(flips):
    t = Meja(flips)
    t.api.money = 11.49
    t.next()
    t.rise()
    assert not t.see(650, .95) and state(t.e) == "jeda"
    assert "saldo di bursa kripto kurang" in shown(t.e)
    t.rise(639)
    t.api.money = 11.5
    assert not t.stay(638, 620, .96) and state(t.e) == "aktif"
    assert [x[2] for x in t.stay(619, 610, .95)] == [N]
    assert 0 <= t.api.money < .07


def test_buys_as_soon_as_the_money_is_there(flips):
    """Tidak menunggu pemeriksaan berikutnya, dan tidak lagi tertulis jeda."""
    t = Meja(flips)
    t.api.money = 11.49
    t.next()
    t.rise()
    assert not t.see(650, .95) and state(t.e) == "jeda"
    t.api.money = 12.
    assert t.see(649, .95) and state(t.e) == "aktif"


def test_balance_is_prepared_in_the_background(flips):
    e = flips()
    e.cash.clear()
    play(e, T0 + 176, 70)
    assert e.api.orders == []  # saldonya belum diketahui
    assert state(e) == "aktif"
    e.do_cash()
    assert e.cash == {2: 1000}
    play(e, T0 + 246, 20)
    assert len(e.api.orders) == 1
    assert e.cash[2] < 1000
    e.cash.clear()  # flip pengaman tidak menunggu saldonya terbaca
    turn(e, 300, BROKEN)
    assert [x[1:3] for x in e.api.orders] == [("yes", N), ("no", N)]
    assert e.cash == {}


@pytest.mark.parametrize("held", [0, 1])
@pytest.mark.parametrize("spoil", ["tua", "lebar", "kosong"])
def test_unclear_data_is_not_used(flips, spoil, held):
    e = flips()
    play(e, T0 + 176, 70 if held else 60)
    good, fetch = BROKEN if held else STRONG, e.do_books
    if spoil == "tua":  # harga dua detik yang lalu
        e.do_books = lambda: e.books.update({f"{BTC}-1": (clock[0] - 2, good)})
    elif spoil == "lebar":
        e.api.book = Book([(.50, 99)], [(.61, 99)]) if held else Book(
            [(.95, 99)], [(.09, 99)])
    else:
        e.api.book = Book([], good.no_asks) if held else Book(good.yes_asks, [])
    play(e, T0 + 250 if held else T0 + 236, 30)
    assert len(e.api.orders) == held and not e.real.broken
    e.api.book, e.do_books = good, fetch
    play(e, T0 + 280, 65)
    assert len(e.api.orders) == held + 1


@pytest.mark.parametrize("wide,held,buys", [
    (.03, 0, 1), (.04, 0, 0), (.10, 1, 1), (.11, 1, 0)])
def test_a_wide_book_is_not_used(flips, wide, held, buys):
    """Selisih harga jual UP dan DOWN yang lebar: harganya belum jelas."""
    t = Meja(flips)
    t.next()
    if held:
        t.bought()
        got = t.stay(600, 590, round(1 + wide - .60, 2), .60)
    else:
        t.rise()
        got = t.stay(650, 640, .95, round(wide + .05, 2))
    assert len(got) == buys


@pytest.mark.parametrize("left,buys", [
    (EARLY + 1, 0), (EARLY, 1), (LATE, 1), (LATE - 1, 0)])
def test_first_order_has_its_own_window(flips, left, buys):
    t = Meja(flips)
    t.next()
    t.rise(left + 1)
    assert len(t.see(left, .95)) == buys


@pytest.mark.parametrize("left,buys", [(LAST, 1), (LAST - 1, 0)])
def test_no_flip_in_the_last_three_minutes(flips, left, buys):
    t = Meja(flips)
    t.next()
    t.bought()
    assert len(t.fall(left + CALM)) == buys
    assert not t.stay(left - 1, 1, .46, .55)


def test_round_of_an_earlier_setting_is_left_alone(flips):
    """Dimulai lagi di tengah ronde yang sudah punya pembelian."""
    e = flips()
    play(e, T0 + 176, 70)
    e = flips(martingale_from=T0 + 250)
    play(e, T0 + 251, 200)
    turn(e, 460, BROKEN, 60)
    assert len(e.api.orders) == 1 and e.real.open is None
    assert e.db.flip_risk() > 1  # tetapi modalnya masih dihitung
    e.api.win, e.api.book = "no", STRONG
    play(e, T0 + 900, 8)
    play(e, T0 + 1076, 70)
    assert e.api.orders[1:] == [(f"{BTC}-2", "yes", N, .955)]
    assert e.real.balance == 20 and e.db.flipped() < 0 == e.db.flipped(T0 + 250)


def test_waits_for_the_result_of_the_round_before(flips):
    e = flips()
    play(e, T0 + 176, 70)
    e.api.win = ""
    play(e, T0 + 1076, 100)
    e.api.book = BROKEN  # ini harga ronde yang baru, bukan yang dibeli
    play(e, T0 + 1176, 50)
    e.api.book = STRONG
    play(e, T0 + 1226, 70)
    assert len(e.api.orders) == 1
    e.api.win = "yes"
    play(e, T0 + 1296, 8)
    assert len(e.api.orders) == 2 and e.real.view["now"]["win"] == 1


# --- gangguan acak ---
@pytest.mark.parametrize("seed", range(10))
def test_random_trouble_never_breaks_the_rules(flips, seed):
    """Order gagal, jawaban hilang, catatan terlambat, dan bot yang mati."""
    r = random.Random(seed)
    usd, goal = [(18., 1.), (60., .5), (300., 1.), (500., 2.), (150., 1.5)][
        seed % 5]
    t = Meja(flips, martingale=goal, martingale_usd=usd,
             martingale_stop=r.choice([0, 9.]) if usd > 100 else 0,
             daily_loss_usd=1e9 if usd > 20 else 30.)
    api, restarts, trouble, closed = t.api, 0, 0, 0
    for _ in range(70):
        t.next()
        prices, y = t.walk(r, step=3)
        api.late = r.choice([0, 0, 0, 2, 20, 200])
        mine, stopped = len(api.sent), t.e.real.over()
        lost = usd - t.e.real.balance
        most = t.e.real.whole(t.e.real.balance)
        for left, up, down in prices:
            if not api.fates and r.random() < .5:
                api.fates = [r.choice(list(FATES))]
                trouble += api.fates != ["isi"]
            api.deaf = r.random() < .1
            earlier = api.sent[mine:]  # yang ditolak bursa tidak masuk `sent`
            left -= r.random() * 2
            got = t.see(left, up, down, shift=r.choice([0, 0, .005, .03]))
            assert len(got) <= 1
            # Menurut bursa sendiri, rugi terburuknya tidak pernah lewat, dan
            # satu ronde tidak lebih mahal dari yang dijanjikan (tiap kali
            # melengkapi, jumlahnya dibulatkan ke atas).
            assert api.loss() <= usd + 1e-9
            assert api.loss() - lost <= most + len(earlier) + 1e-9
            own, first = dict.fromkeys(SIDES, 0), None
            for *_, s, _, _, n, _ in earlier:
                own[s] += n
                first = first or n and s
            for _, side, count, limit in got:
                if first in (0, None, side):
                    assert LATE <= left <= EARLY and not own[OTHER[side]]
                    assert LOW < limit <= TOP and not stopped
                    assert max(up, down) == (up if side == "yes" else down)
                else:  # flip: paling banyak sama dengan yang dipegang
                    assert left >= LAST and limit <= MOST
                    assert count <= own[first] - own[side] + .5
                    closed += 1
            if r.random() < .004:
                t.on()
                restarts += 1
        api.deaf = False
        t.end(y)
        for k in range(25):  # sampai semua order jelas
            clock[0] += 30
            t.e.wager(None, None, clock[0], [])
        assert not t.e.real.wait and not t.e.db.flip_risk()
        # Catatan bot sama dengan uang di bursa.
        assert t.e.db.flipped() == pytest.approx(api.money - 1000, abs=1e-6)
        assert t.e.real.balance == pytest.approx(usd + api.money - 1000,
                                                 abs=1e-6)
    if usd > 20:  # $18 cepat habis
        assert restarts > 3 and trouble > 20 and len(api.sent) > 9 and closed
    again = json.loads(json.dumps(t.e.real.view))
    t.on()  # dihitung ulang dari catatannya
    for view in (again, t.e.real.view):
        for k in ("state", "why", "refused"):  # hanya selama bot menyala
            del view["now"]["real"][k]
    assert t.e.real.view == again


# --- yang lain tidak tersentuh ---
def test_other_lanes_buy_exactly_as_before(lima, monkeypatch):  # noqa: F811
    """Mode yakin dan pasar 5 menit: order, saldo, dan hitungannya sama."""
    monkeypatch.setattr(mg, "LOW", .90)  # supaya ikut membeli di 93 sen
    seen = []
    for usd in (0, 20.):
        clock[0] = T0 + 1
        kw = {**YAKIN, "martingale_usd": usd, "martingale_from": T0,
              "daily_loss_usd": 500.}
        e = steady(lima(**kw), .96)
        fresh(e)
        e.db.q("DELETE FROM flips_asli")
        e = steady(lima(**kw), .96)
        e.api = Bursa()
        e.api.book = Book([(.93, 1000)], [(.08, 1000)])
        if e.real:
            e.real.api = e.api
        for k, result in enumerate(("yes", "no", "yes")):
            e.api.win = result
            for a, n in ((0, 8), (57, 8), (176, 70), (750, 35)):
                play(e, T0 + 900 * k + a, n)
                e.do_cash()
        play(e, T0 + 2700, 8)
        e.publish(clock[0])
        mine = [x for x in e.api.orders if x[0].startswith(BTC)]
        assert [x[2:] for x in mine] == [(enough(.5, .935), .935)] * (
            3 if usd else 0)
        stats = e.summary(clock[0])
        for x in ("martingale", "at", "brain"):
            stats.pop(x)
        # Di daftar transaksi, rondenya ditambahkan; sisanya dibandingkan utuh.
        shown = stats.pop("trades")
        assert any(x["up"] for x in shown) == bool(usd)
        seen.append(([x for x in e.api.orders if x not in mine], e.trial(),
                     stats, e.sent, [tuple(x)[1:] for x in e.db.q(
                         "SELECT * FROM trades ORDER BY ts, ticker, mode")]))
        assert {x[0].split("-")[0] for x in seen[-1][0]} == {ETH, FIVE}
    assert seen[0] == seen[1]


def test_only_the_martingale_uses_real_money(flips):
    """MODE=live demi martingale tidak membuka uang asli di jalur lain."""
    e = flips(only="BTC,ETH")
    prove(e)
    e.judge()
    assert not e.cfg.full and e.cfg.flips
    m = e.api.mk(ETH, 0)
    for lane in e.lanes(m):
        assert e.permit(m, lane) == (
            False, "uang asli tidak dinyalakan di jalur ini")
    e.gates = {s: (True, "x") for s in e.gates}
    assert not any(e.permit(m, lane)[0] for lane in e.lanes(m))
    assert "Uang asli penuh" in shown(e)


def test_full_mode_still_works_without_it(flips):
    e = flips(martingale_usd=0)
    assert e.cfg.full and not e.real
    prove(e)
    assert e.permit(e.api.mk(BTC, 0), "kripto")[0]
    play(e, T0 + 176, 70)
    assert deals(e)  # uang mainannya jalan


def test_switched_off_still_clears_up_the_last_order(flips):
    """Sesudah `kbot simulasi martingale`, tanpa order baru."""
    e = flips()
    e.api.fates, e.api.late = ["hilang"], 60
    play(e, T0 + 176, 75)
    assert bought(e) == [("yes", 0, "kirim")]
    e = flips(martingale_usd=0, mode="paper")
    assert e.real and not e.real.on
    play(e, T0 + 251, 80)
    assert bought(e) == [("yes", N, "susulan")] and len(e.api.orders) == 1
    assert e.db.flip_risk() == pytest.approx(PAID)
    now = e.summary(clock[0])["martingale"]["now"]
    assert "real" not in now and "UANG MAINAN" in shown(e)
    e.api.win = "yes"
    play(e, T0 + 900, 8)
    assert e.db.flipped() > 0 and e.db.flip_risk() == 0
    e = flips(martingale_usd=0, mode="paper")
    assert e.real is None  # tidak ada lagi yang perlu dibereskan


def test_switched_off_means_no_order_at_all(flips):
    """Juga bukan flip pengaman untuk ronde yang masih berjalan."""
    e = flips()
    e.api.fates = ["isi", "hilang sebagian"]
    play(e, T0 + 176, 70)
    e.api.book, e.api.late = BROKEN, 30
    play(e, T0 + 300, 10)
    assert [x[2] for x in bought(e)] == ["cocok", "kirim"]
    e = flips(BROKEN, martingale_usd=0, mode="paper")
    play(e, T0 + 310, 60)
    assert e.real and not e.real.on and len(e.api.orders) == 2
    assert bought(e)[1] == ("no", round(.37 * N, 2), "susulan")
    e = flips(BROKEN)  # kalau tetap menyala: dilengkapi
    play(e, T0 + 370, 10)
    assert [x[2] for x in e.api.orders] == [N, N, 8]


def test_a_fault_stops_only_the_martingale(lima, monkeypatch,  # noqa: F811
                                           caplog):
    e = steady(lima(**YAKIN, martingale_usd=20., martingale_from=T0), .96)
    e.cash[2] = 1000.0
    monkeypatch.setattr(ma.Real, "next_order", lambda *a: 1 / 0)
    play(e, T0 + 176, 70)
    assert caplog.text.count("Martingale berhenti") == 1
    assert state(e) == "salah" and "ada kesalahan" in shown(e)
    play(e, T0 + 750, 35)
    assert f"{ETH}-1" in tickers(e) and f"{BTC}-1" not in tickers(e)


# --- tampilan ---
def test_page_and_terminal_show_the_position(flips):
    e = flips()
    play(e, T0 + 100, 8)
    text = shown(e)
    assert "MARTINGALE BTC · UANG ASLI" in text
    assert "HASIL +$0.00 · batas rugi $20" in text
    assert "beli arah kuat 95¢–97¢, mulai $11.50" in text
    play(e, T0 + 176, 70)
    text = shown(e)
    assert "POSISI 12 kontrak · modal $11.44" in text
    assert "UP   12 kontrak: +$0.56 kalau benar" in text
    assert "DOWN 0 kontrak: -$11.44 kalau benar" in text
    assert "flip: 12 DOWN kalau UP ≤50¢ (-$6.49)" in text
    assert "order terkirim 1, terisi 1" in text
    snap = json.loads(e.snap)["stats"]["martingale"]
    assert snap["firm"] == [f"{BTC}-1", T0 + 176, None]
    turn(e, 300, BROKEN)
    text = shown(e)
    assert "POSISI 24 kontrak · modal $18.25" in text
    for side in ("UP  ", "DOWN"):
        assert f"{side} 12 kontrak: -$6.25 kalau benar" in text
    assert "flip:" not in text
    snap = json.loads(e.snap)["stats"]
    assert snap["martingale"]["now"]["open"]["have"] == {"yes": N, "no": N}
    assert snap["martingale"]["now"]["open"]["locked"]
    assert snap["full"] is False and snap["trial"] is None


def test_every_state_fits_the_phone(flips):
    e = flips()
    play(e, T0 + 176, 70)
    shown(e)
    view = e.db.get("view")
    game = view["martingale"]
    flip = [["no", 1234, 1234.56, -1234.56, True]]
    big = {**game["open"], "have": {"yes": 1234.56, "no": 1234.56},
           "cost": 1234.56, "up": -1234.56, "down": -1234.56}
    # Hasil hari ini yang besar juga harus muat.
    e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES('X',1,'no')")
    e.db.q("INSERT INTO flips_asli VALUES('x','X',?,'yes',9,1,1234.56,1,"
           "12345.67,'cocok')", clock[0])
    texts = [*ma.HOLD.values(), "menunggu kepastian order dari Kalshi",
             "berhenti: ada kesalahan (kbot ulang)", "aktif",
             "berhenti: sisa batas rugi tidak cukup",
             "berhenti: untung $1000 tercapai"]
    for why in texts:
        for o in (None, big):
            for refused in (None, "KALSHI MENOLAK " * 20):
                real = {**game["real"], "why": why, "refused": refused,
                        "state": "aktif" if why == "aktif" else "x",
                        "sent": 12345, "filled": 12345, "checked": 12345,
                        "same": 12344}
                e.db.put("view", {**view, "pnl": o and -1234.56, "martingale": {
                    **game, "open": o, "start": 1000, "balance": 2000,
                    "n": 12345, "win": 12000, "real": real, "next":
                    flip if o else [[None, 1, 1., 1., True]]}})
                for cols, w in ((44, 44), (120, 87)):
                    text = ui.render(e.cfg, e.db, clock[0], cols)
                    assert not [x for x in text.split("\n") if ui.width(x) != w]
                    text = ui.ANSI.sub("", text)
                    assert "hari ini -$12,346 " in text
                    assert ("PNL LIVE -$1,235 " in text) == bool(o)
                    assert ("flip: 1234 DOWN" in text) == bool(o)
                    if why != "aktif":
                        assert why in text


def test_balance_command_counts_the_open_round(flips, monkeypatch, capsys):
    e = flips()
    play(e, T0 + 176, 70)
    e.api.wallet = lambda: (100.0, {2: 70.0})
    monkeypatch.setattr(saldo, "Kalshi", lambda *a: e.api)
    e.api.key, e.cfg.data_dir = object(), str(Path(e.cfg.data_dir))
    Store(f"{e.cfg.data_dir}/kbot.db").db.close()
    monkeypatch.setattr(saldo, "Store", lambda path: e.db)
    saldo.look(e.cfg)
    assert "posisi berjalan: $11.44" in capsys.readouterr().out


# --- perintah `kbot asli martingale` ---
def test_command_starts_it_next_to_the_rest(cmd, capsys):  # noqa: F811
    """Yang sudah menyala tidak berubah sedikit pun."""
    running(cmd.env, trial_five=10, martingale=1)
    old = config.load(cmd.env)
    c = cmd.five("", "", " Setuju ", call=asli.flips)
    assert c == replace(old, martingale_usd=20.0, martingale_stop=0.0,
                        martingale_from=c.martingale_from)
    assert abs(c.martingale_from - asli.time.time()) < 5
    assert c.flips and not c.full
    assert cmd.api.orders == [("KXBTC15M-2", "no", 1, .01, 2)]
    assert len(cmd.restarts) == 1 and "MARTINGALE_USD=20" in cmd.restarts[0]
    text = narrow(capsys)
    assert "UANG ASLI: MARTINGALE BTC 15 MENIT" in text
    assert "Untung per ronde: $0.50 sampai $1.00\n" in text
    assert "Modal per ronde: $11.50-17.50, lebih\n" in text
    assert "dalam dolar, 18-30" in text
    assert "Rugi maksimum $30 sehari tetap dihitung" in text
    assert "Rugi paling banyak $20.00, lalu berhenti" in text
    assert "sesudah untung" not in text.split("lalu berhenti")[1]
    assert "kbot simulasi martingale" in text
    assert max(map(len, asli.FLIPS.split("\n"))) <= 42


@pytest.mark.parametrize("usd,goal", [(20, 1), (30, 1), (20, .5), (30, .5)])
def test_the_dialog_shows_what_happened_in_the_old_data(  # noqa: F811
        cmd, capsys, usd, goal):
    """Baris yang dipakai website dan README, termasuk yang tidak enak."""
    write(cmd.env, martingale=goal)
    cmd.five(str(usd), "", "SETUJU", call=asli.flips)
    row = mg.past(goal, usd)
    assert row[:2] == (goal, usd)
    _, _, win, plus, minus, broke, middle = row
    text = narrow(capsys)
    assert (f"dari 100 pembelian:\n  {win} untung, jumlahnya +${plus}\n"
            f"  {100 - win} rugi, jumlahnya -${-minus}\n"
            f"Dengan batas ${usd}, dalam 30 hari:\n"
            f"  {broke} dari 100 percobaan habis\n"
            f"  hasil yang di tengah {'-' if middle < 0 else '+'}"
            f"${abs(middle)}\n") in text


def test_command_from_simulation_only(cmd, capsys):  # noqa: F811
    c = cmd.five("17", "19", "5", "SETUJU", call=asli.flips)
    assert (c.mode, c.trial_usd, c.martingale_usd, c.martingale_stop) == (
        "live", 0, 19, 5)
    assert c.flips and not c.full and c.martingale == .5
    text = narrow(capsys)
    assert "Berhenti juga sesudah untung $5.00" in text
    assert "Modal per ronde: $11.50-17.50\n" in text  # tidak lebih dari itu
    assert "MODE=live" not in text


@pytest.mark.parametrize("kw,said", [
    ({"martingale": 0}, "ronde: $0.50\n"),
    ({"martingale": 2}, "ronde: $0.50 sampai $2.00\n"),
    ({"martingale": .3}, "ronde: $0.30\n"),
    ({"mode": "live"}, "Uang asli penuh"),
    ({"mode": "live", "martingale_usd": 9, "martingale_from": T0},
     "Sudah menyala, hasilnya +$0.00")])
def test_command_explains_what_is_different(cmd, capsys, kw,  # noqa: F811
                                            said):
    write(cmd.env, **kw)
    c = cmd.five("", "", "SETUJU", call=asli.flips)
    assert said in narrow(capsys)
    assert c.martingale == (kw.get("martingale") or .5) and c.flips


@pytest.mark.parametrize("spoil,typed,said", [
    ({"only": "ETH"}, (), "BTC tidak diikuti"),
    ({"cash": 17.9}, (), "Butuh batas rugi $18"),
    ({"daily_loss_usd": 17}, (), "bisa dipakai hanya $17"),
    ({}, ("17", "31", "x"), "Dibatalkan"), ({}, ("", "", "ya"), "Dibatalkan"),
    ({}, ("", "-1", "1e9", "nan"), "Dibatalkan"),
    ({"fail": KalshiError(403, '{"error":{"code":"x"}}')}, ("", "", "SETUJU"),
     "Order uji ditolak"),
    ({"scopes": {"read"}}, (), "hanya boleh membaca")])
def test_command_changes_nothing_when_it_cannot_start(  # noqa: F811
        cmd, spoil, typed, said):
    for k, v in spoil.items():
        if hasattr(cmd.api, k):
            setattr(cmd.api, k, v)
        else:
            write(cmd.env, **{k: v})
    before = cmd.env.read_text()
    with pytest.raises(SystemExit, match=re.escape(said)):
        cmd.five(*typed, call=asli.flips)
    assert cmd.env.read_text() == before and not cmd.restarts


def test_limit_never_passes_the_daily_limit(cmd):  # noqa: F811
    write(cmd.env, daily_loss_usd=19)
    with pytest.raises(SystemExit, match="Dibatalkan"):
        cmd.five("20", "30", "SETUJU", call=asli.flips)  # semuanya ditolak
    assert not config.load(cmd.env).flips
    assert cmd.five("19", "", "SETUJU", call=asli.flips).martingale_usd == 19


@pytest.mark.parametrize("kw,mode", [({}, "paper"), ({"trial_usd": 14}, "live")])
def test_stopping_it_leaves_the_rest(cmd, capsys, kw, mode):  # noqa: F811
    running(cmd.env, martingale_usd=20, **{"trial_usd": 0, **kw})
    old = config.load(cmd.env)
    c = cmd.five(call=asli.stop_flips)
    assert (c.mode, c.martingale_usd, c.trial_usd) == (
        mode, 0, kw.get("trial_usd", 0))
    if kw:
        assert c == replace(old, martingale_usd=0.0)
    assert ("Martingale kembali" in narrow(capsys)) == bool(kw)


@pytest.mark.parametrize("stop,way", [(asli.stop_five, "trial_five"),
                                      (asli.stop_middle, "trial_mid")])
def test_stopping_another_lane_leaves_it_on(cmd, stop, way):  # noqa: F811
    running(cmd.env, trial_main=0, martingale_usd=20, **{way: 2})
    c = cmd.five(call=stop)
    assert c.flips and not c.full and c.martingale_usd == 20
    assert (c.mode, c.trial_usd, getattr(c, way)) == ("live", 0, 0)


def test_everything_stops_together(cmd):  # noqa: F811
    running(cmd.env, martingale_usd=20, trial_five=2)
    c = cmd.five(call=asli.stop)
    assert (c.mode, c.martingale_usd, c.flips) == ("paper", 0, False)


@pytest.mark.parametrize("typed,call", [
    (("", "SETUJU"), lambda c, env: asli.main(c, env, now=True)),
    (("", "", "SETUJU"), asli.middle), (("", "", "SETUJU"), asli.five)])
def test_starting_another_lane_keeps_it_on(cmd, capsys, typed,  # noqa: F811
                                           call):
    write(cmd.env, mode="live", martingale_usd=20, martingale_from=T0,
          martingale_stop=5)
    c = cmd.five(*typed, call=call)
    assert c.flips and (c.martingale_usd, c.martingale_from,
                        c.martingale_stop) == (20, T0, 5)
    assert c.trial_usd > 0 and "artingale" in narrow(capsys)


@pytest.mark.parametrize("typed,want", [
    ("asli martingale", "flips"), ("simulasi martingale", "stop_flips"),
    ("asli martingale 5", None), ("saldo martingale", None),
    ("asli martingel", None)])
def test_words(monkeypatch, typed, want):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    for name in ("five", "stop_five", "middle", "stop_middle", "flips",
                 "stop_flips", "main", "stop"):
        monkeypatch.setattr(asli, name, lambda *a, _n=name, **kw:
                            seen.append(_n))
    if want:
        cli.main()
        assert seen == [want]
    else:
        with pytest.raises(SystemExit, match="tidak mengenal"):
            cli.main()
        assert not seen


@pytest.mark.parametrize("goal", [.01, .3, .5, 1., 2.])
def test_the_dialog_promises_what_is_really_bought(flips, goal):
    """Modal satu ronde di kedua ujung harganya, selama saldonya pas-pasan."""
    for k, price in enumerate((LOW, TOP)):
        cost = asli.flip_cost(goal, min(TOP, price + ma.SLIP))
        t = Meja(flips, martingale=goal, martingale_usd=cost + .01,
                 martingale_from=T0 + 900 * k, daily_loss_usd=99.)
        t.k, before = k - 1, t.api.money
        t.next()
        t.bought(price)
        t.end("no")
        lost = before - t.api.money
        assert cost - .07 < lost <= cost + 1e-3


def test_default_settings_do_not_use_real_money():
    c = Config()
    assert c.martingale_usd == 0 and not c.flips and not c.full
    assert replace(c, mode="live").full
    c = replace(c, mode="live", martingale_usd=5.)
    assert c.flips and not c.full
    assert not replace(c, mode="paper").flips
    # MARTINGALE=0 mematikan pembeliannya, tapi tidak membuka uang asli penuh.
    c = replace(c, martingale=0.)
    assert not c.flips and not c.full
