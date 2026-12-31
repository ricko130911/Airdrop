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
                  martingale_asli as ma, saldo, ui, web)
from kbot.config import Config
from kbot.kalshi import Book, KalshiError, fee
from kbot.martingale import EARLY, FLIP, LAST, LATE, MOST, SIDES, TOP
from kbot.store import Store
from test_asli import hp, past  # noqa: F401
from test_bot import T0, accepted, clock, make, play, prove  # noqa: F401
from test_lima import (BTC, ETH, FIVE, Rounds, cmd, fresh, lima,  # noqa: F401
                       narrow, running, tickers, write)
from test_martingale import (BACK, EVEN, YAKIN, by_hand, deals, steady, turn,
                             unit)

FLIPPED = Book([(BACK, 1000)], [(FLIP, 1000)])  # berbalik ke DOWN
NEXT = {"yes": "no", "no": "yes"}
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

    def f(book=EVEN, p=.6, **kw):
        e = steady(lima(book, **{
            "only": "BTC", "trial_usd": 0, "trial_five": 0, "martingale": 1.0,
            "martingale_usd": 20., "martingale_from": T0, **kw}), p)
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

    def see(self, left, up, down=None, p=None, shift=0.0):
        """Bot melihat harga ini. shift: harganya naik segini sebelum ordernya
        tiba."""
        down = round(1.01 - up, 3) if down is None else down
        clock[0], e = self.m.close_ts - left, self.e
        e.books[self.m.ticker] = clock[0], Book([(up, 1e6)], [(down, 1e6)])
        self.api.book = Book([(up + shift, 1e6)], [(down + shift, 1e6)])
        e.rows[self.m.ticker] = {
            "bot": (.6 if up > down else .4) if p is None else p}
        e.cash[2] = self.api.money
        before = len(self.api.orders)
        e.wager(self.m, clock[0], self.done)
        self.done = []
        return self.api.orders[before:]

    def end(self, result):
        """Rondenya selesai, dan hasilnya diumumkan."""
        t = self.m.ticker
        clock[0] = self.m.close_ts + 3
        self.api.settle(t, result)
        if self.e.db.one("SELECT 1 FROM markets WHERE ticker=?", t):
            self.e.finish(self.api.mk(BTC, self.k))
            self.done = [t]
        self.e.wager(None, clock[0], self.done)
        self.done = []

    def walk(self, r, step=10):
        """Satu ronde dengan harga acak -> [(sisa, UP, DOWN)], yang benar"""
        z, prices = 0.0, []
        for left in range(890, 0, -step):
            z += r.gauss(0, .16 * (step / 10) ** .5)
            up = min(.99, max(.01, math.ceil(
                (.5 + .49 * math.tanh(z)) * 100) / 100))
            prices.append((left, up, round(1.01 - up, 2)))
        return prices, "yes" if z > 0 else "no"


# --- yang dibeli ---
def test_first_order_is_always_two_contracts(flips):
    e = flips()
    play(e, T0 + 1, 59)
    assert e.api.orders == []
    play(e, T0 + 60, 200)
    # Terlihat 51 sen, batas ordernya satu sen di atasnya.
    assert e.api.orders == [(f"{BTC}-1", "yes", 2, .52)]
    assert bought(e) == [("yes", 2, "cocok")]
    r = e.db.q("SELECT * FROM flips_asli")[0]
    assert (r["ts"], r["price"], r["want"], r["top"]) == (T0 + 60, .51, 2, .52)
    assert r["cost"] == pytest.approx(2 * .51 + fee(.51, 2))
    # Tidak bercampur dengan simulasinya maupun jalur lain.
    assert deals(e) == [] == e.db.q("SELECT * FROM trades WHERE mode='live'")
    assert e.waiting.count(f"{BTC}-1") == 1
    now = e.summary(clock[0])["martingale"]["now"]
    assert now["open"]["have"] == {"yes": 2, "no": 0}
    assert now["real"] == {"state": "aktif", "why": "aktif", "stop": 0,
                           "sent": 1, "filled": 1, "checked": 1, "same": 1,
                           "refused": None}


@pytest.mark.parametrize("ask,limit", [
    (TOP, TOP), (TOP - .01, TOP), (.45, .46), (.095, .10), (.005, .015),
    (TOP + .01, None)])
def test_first_order_never_pays_more_than_the_rule(flips, ask, limit):
    t = Meja(flips)
    t.next()
    assert [x[2:] for x in t.see(700, ask, 1 - ask, .6)] == (
        [(2, limit)] * bool(limit))


@pytest.mark.parametrize("ask,limit", [
    (FLIP - .01, None), (FLIP, FLIP + .01), (MOST - .01, MOST), (MOST, MOST),
    (MOST + .01, None)])
def test_flip_never_pays_more_than_the_rule(flips, ask, limit):
    t = Meja(flips)
    t.next()
    t.see(700, .51)
    got = t.see(600, round(1.01 - ask, 2), ask)
    assert [x[3] for x in got] == [limit] * bool(limit)


@pytest.mark.parametrize("result", SIDES)
def test_flips_once_and_the_money_adds_up(flips, result):
    """Saldo di bursa berubah persis sebesar hasil yang ditampilkan."""
    e = flips()
    play(e, T0 + 57, 8)
    turn(e, 200, BACK, 5)
    turn(e, 205, BACK, 30)  # tetap di situ: tidak dibeli lagi
    for at, up in ((300, FLIP), (400, .50), (500, MOST), (600, BACK),
                   (869, FLIP), (890, BACK)):
        turn(e, at, up, 9)  # gocek, berapa kali pun: tidak dikejar
    # Jumlahnya cukup walau dibayar satu sen lebih mahal.
    n = math.ceil((1 + 2 * unit(.51)) / (1 - unit(FLIP + .01)) - 1e-9)
    assert e.api.orders == [(f"{BTC}-1", "yes", 2, .52),
                            (f"{BTC}-1", "no", n, .81)]
    assert bought(e) == [("yes", 2, "cocok"), ("no", n, "cocok")]
    cost = 2 * unit(.51) + n * unit(FLIP)
    o = e.real.open
    assert o["have"] == {"yes": 2, "no": n} and o["cost"] == round(cost, 2)
    assert e.db.flip_risk() == pytest.approx(cost - 2, abs=.01)
    assert not o["locked"] and o["down"] == round(n - cost, 2) >= 1
    e.api.win = result
    play(e, T0 + 900, 8)
    e.api.settle(f"{BTC}-1", result)
    gain = {"yes": 2, "no": n}[result] - cost
    now = e.real.view["now"]
    assert (now["n"], now["win"], now["open"]) == (1, gain > 0, None)
    assert now["balance"] == pytest.approx(20 + gain, abs=.006)
    assert e.db.flipped(T0) == pytest.approx(gain, abs=.001)
    assert e.api.money - 1000 == pytest.approx(e.db.flipped(T0))
    assert e.db.flip_risk() == 0
    e.api.book = EVEN
    play(e, T0 + 957, 8)  # ronde berikutnya mulai lagi dari 2
    assert e.api.orders[2:] == [(f"{BTC}-2", "yes", 2, .52)]


@pytest.mark.parametrize("usd,goal", [(20., 1.), (10., .5), (30., 1.5),
                                      (100., 1.), (40., 2.)])
def test_same_purchases_as_the_simulation(flips, monkeypatch, usd, goal):
    """Selama semua order terisi di harga yang terlihat, aturannya sama."""
    monkeypatch.setattr(ma, "SLIP", 0)
    monkeypatch.setattr(ma.Real, "back", FLIP)
    r, t, cash, most = random.Random(usd), None, usd, 0
    t = Meja(flips, martingale=goal, martingale_usd=usd, daily_loss_usd=1e9)
    for _ in range(150):
        t.next()
        prices, y = t.walk(r)
        have, seen, net = by_hand(prices, cash, cash, goal)
        got = [x for p in prices for x in t.see(*p)]
        assert [x[1:3] for x in got] == seen
        t.end(y)
        cash += net[y] if seen else 0
        most = max(most, len(seen))
        assert t.e.real.balance == pytest.approx(cash, abs=1e-3 * (t.k + 1))
        cash = t.e.real.balance
        if t.e.real.over():
            break
    assert most >= 2 and t.e.real.view["now"]["n"] >= 4
    assert t.api.money == pytest.approx(1000 + cash - usd)


def test_enough_even_when_the_price_slips(flips):
    """Harganya naik satu sen selama order di jalan: tetap untung."""
    r = random.Random(8)
    t = Meja(flips, martingale_usd=100., daily_loss_usd=1e9)
    checked = missed = 0
    for _ in range(120):
        t.next()
        prices, y = t.walk(r)
        for left, up, down in prices:
            if t.see(left, up, down, shift=.01):
                t.see(left - 2, up, down, shift=.01)  # dicocokkan
                g = t.e.real
                _, side, _, limit = t.api.orders[-1]
                assert {x[2] for x in bought(t.e)} == {"cocok"}
                if not bought(t.e)[-1][1]:
                    # Batas ordernya tidak bisa lebih tinggi: sudah di harga
                    # termahalnya, atau mengunci hanya untung di harga itu.
                    missed += 1
                    assert limit <= (up if side == "yes" else down) + 1e-9
                elif len(g.deals) > 1:
                    checked += 1
                    assert g.net(side) >= 1 - 1e-3
                assert g.risk() <= g.balance
        t.end(y)
        if t.e.real.over():
            break
    assert checked > 20 and missed


def test_profit_is_locked_on_both_sides(flips):
    t = Meja(flips, martingale=.5)
    t.next()
    t.see(700, .51)
    # 2 kontrak: untungnya $0,95 kalau benar, jadi DOWN paling mahal 21 sen.
    assert not t.see(610, .76, .24)
    assert t.see(600, .80, .20)[0][1:] == ("no", 2, .21)
    t.see(590, .80, .20)
    o = t.e.real.open
    assert o["locked"] and min(o["up"], o["down"]) >= .5
    for left in range(580, 10, -10):
        assert not t.see(left, .3 if left % 20 else .7)
    assert t.e.db.flip_risk() == 0
    # Dengan $1 per ronde tidak akan cukup ke dua arah, semurah apa pun.
    assert 2 - 2 * unit(.51) < 1


def test_partly_filled_flip_is_completed_but_the_first_never(flips):
    t = Meja(flips, martingale_usd=30.)
    t.next()
    t.api.fates = ["sebagian"]
    t.see(700, .51)  # 0,74 dari 2 kontrak
    for left in range(690, 640, -5):
        assert not t.see(left, .51)
    g = t.e.real
    assert g.have == {"yes": pytest.approx(.74), "no": 0}
    t.api.fates = ["sebagian"]
    assert t.see(600, BACK)
    n = g.have["no"]
    assert n != int(n) and g.net("no") < 1
    assert not t.see(590, .50)  # selisih harganya kembali: ditunggu
    more = t.see(580, BACK)
    t.see(578, BACK)
    assert more[0][1] == "no" and g.net("no") >= 1
    assert not t.see(570, BACK)
    t.end("no")
    assert t.api.money - 1000 == pytest.approx(g.balance - 30)


def test_flip_reaches_every_seller_it_counts_on(flips):
    t = Meja(flips, martingale_usd=30.)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    clock[0] = t.m.close_ts - 600
    t.api.book = Book([(BACK, 999)], [(FLIP, 5), (.82, 999), (.86, 999)])
    t.e.books[t.m.ticker] = clock[0], t.api.book
    t.e.wager(t.m, clock[0], [])
    _, side, n, limit = t.api.orders[-1]
    assert (side, limit) == ("no", .83) and t.e.real.have["no"] == n > 5
    assert t.e.real.net("no") >= 1


def test_a_few_cents_short_is_left_alone(flips, monkeypatch):
    monkeypatch.setitem(FATES, "hampir", (.95, True))
    t = Meja(flips)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.api.fates = ["hampir"]
    assert t.see(600, BACK, shift=.01)
    t.see(598, BACK)
    assert 0 < 1 - t.e.real.net("no") < t.e.real.near == .05
    assert not t.see(590, BACK)


def test_lock_needs_enough_sellers_and_settles_for_a_cent(flips):
    t = Meja(flips, martingale=.5)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    for left, depth, buys in ((600, 1.9, 0), (590, 2, 1)):
        clock[0] = t.m.close_ts - left
        t.e.books[t.m.ticker] = clock[0], Book([(.82, 99)], [(.19, depth)])
        t.e.wager(t.m, clock[0], [])
        assert len(t.api.orders) == 1 + buys
    # Satu sen lebih mahal sudah tidak untung: harga batasnya pas di situ.
    t.end("yes")
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    assert not t.see(610, .79, .22)
    assert t.see(600, .80, .21)[0][1:] == ("no", 2, .21)


def test_lock_covers_a_fraction_with_a_whole_contract(flips):
    t = Meja(flips, martingale_usd=30.)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.api.fates = ["sebagian"]
    t.see(600, BACK)
    t.see(590, BACK)
    t.see(588, BACK)
    g = t.e.real
    gap = g.have["no"] - 2
    assert g.net("no") >= 1 and gap != int(gap)
    assert t.see(100, .001, .999)[0][1:3] == ("yes", math.ceil(gap))
    t.see(98, .001, .999)
    assert g.net("yes") >= g.net("no") >= 1 and g.open["locked"]


def test_the_smallest_limit_in_the_dialog_pays_for_any_round(flips):
    """$12 dengan untung minimal $1, juga di harga-harga yang termahal."""
    t = Meja(flips, martingale_usd=12.)
    t.next()
    t.see(700, TOP, .49)
    t.see(690, TOP, .49)
    assert t.see(600, .16, MOST)[0][1] == "no"
    t.see(590, .16, MOST)
    t.end("yes")
    assert 11.9 < t.api.loss() <= 12 and state(t.e) == "habis"


def test_numbers_used_for_the_orders():
    assert (ma.SLIP, ma.SHUT, ma.SURE, ma.Real.near, ma.Real.back) == (
        .01, 5, 600, .05, .81)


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
    play(e, T0 + 57, 20)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 2, "susulan")]
    assert e.real.view["now"]["real"]["refused"] is None


def test_answer_is_still_checked_after_a_restart(flips):
    e = flips()
    e.api.late = 40
    play(e, T0 + 57, 5)
    assert bought(e) == [("yes", 2, "jawab")]
    e = flips(FLIPPED)
    play(e, T0 + 63, 30)
    assert len(e.api.orders) == 1  # belum cocok, jadi belum berbalik
    e.api.late = 0
    play(e, T0 + 93, 30)
    assert [x[2] for x in bought(e)] == ["cocok"] * 2


def test_records_are_not_asked_for_too_often(flips, monkeypatch):
    t, at = Meja(flips), []
    t.api.late, real = 1e9, t.api.outcome
    monkeypatch.setattr(t.api, "outcome",
                        lambda *a: at.append(clock[0]) or real(*a))
    t.next()
    for left in range(700, 580, -1):
        t.see(left, .51)
    assert [round(b - a) for a, b in zip([t.m.close_ts - 700, *at], at)] == [
        1, 2, 2, 2, 2, 20, 20, 20, 20, 20]


def test_order_is_not_written_off_while_the_records_are_unreachable(flips):
    """Rondenya sudah selesai, sudah lewat 10 menit, tapi Kalshi diam."""
    e = flips()
    e.api.fates, e.api.deaf = ["hilang"], True
    play(e, T0 + 57, 8)
    play(e, T0 + 900, 30)
    play(e, T0 + 1500, 60)
    assert bought(e) == [("yes", 0, "kirim")] and len(e.api.orders) == 1
    e.api.deaf = False
    play(e, T0 + 1560, 25)
    assert bought(e)[0] == ("yes", 2, "susulan")


def test_answer_counts_when_the_record_never_comes(flips):
    e = flips()
    e.api.late, e.api.win = 1e9, "no"
    play(e, T0 + 57, 8)
    play(e, T0 + 900, 30)
    play(e, T0 + 1500, 60)
    assert bought(e)[0] == ("yes", 2, "hilang")
    assert e.real.balance == pytest.approx(20 - 2 * unit(.51), abs=1e-3)


@pytest.mark.parametrize("record,status", [
    ((2.0, .51, .0351), "cocok"), ((2.0, .50, .0350), "beda"),
    ((2.0, .51, .0450), "beda"), ((3.0, .51, .0525), "beda")])
def test_the_record_decides_what_was_paid(flips, record, status):
    e = flips()
    e.api.late = 5
    play(e, T0 + 57, 5)
    e.api.notes[next(iter(e.api.notes))] = 0, record
    play(e, T0 + 62, 8)
    assert bought(e) == [("yes", record[0], status)]
    n, price, fees = record
    assert e.db.flip_risk() == pytest.approx(n * price + fees)


def test_every_unclear_order_is_looked_up(flips):
    """Walau biasanya hanya satu: jangan ada yang tertinggal."""
    e = flips()
    play(e, T0 + 1, 2)
    e.track(e.api.mk(BTC))
    for i in range(3):
        e.db.q("INSERT INTO flips_asli VALUES(?,?,?,'yes',2,.52,0,.52,1.07,"
               "'kirim')", f"x{i}", f"{BTC}-1", T0 + 1 + i)
        e.api.notes[f"x{i}"] = 0, (1.0, .5, .0175)
    e = flips()
    play(e, T0 + 10, 20)
    assert bought(e) == [("yes", 1, "susulan")] * 3


@pytest.mark.parametrize("fate,got", [("hilang", 2), ("hilang kosong", 0)])
def test_lost_answer_is_looked_up_not_resent(flips, fate, got):
    e = flips()
    e.api.fates, e.api.late = [fate], 6
    play(e, T0 + 57, 6)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 0, "kirim")]
    # Selama belum jelas, modal terbesarnya dihitung hilang.
    assert e.db.flip_risk() == pytest.approx(2 * .52 + fee(.52, 2))
    assert e.real.open is None
    play(e, T0 + 63, 20)
    assert bought(e)[0] == ("yes", got, "susulan")
    assert len(e.api.orders) == (1 if got else 2)
    if got:
        assert e.real.open["have"] == {"yes": 2, "no": 0}


def test_order_that_never_arrived_waits_for_the_result(flips, caplog):
    """Tidak ada di catatan: bisa saja terlambat, jadi tidak dibeli lagi."""
    e = flips()
    e.api.fates = ["hampa"]
    play(e, T0 + 57, 30)
    assert state(e) == "cek" and "menunggu kepastian" in shown(e)
    play(e, T0 + 100, 790)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 0, "kirim")]
    assert e.db.flip_risk() > 1
    play(e, T0 + 900, 30)
    assert bought(e)[0] == ("yes", 0, "hilang") and e.db.flip_risk() == 0
    assert e.real.balance == 20 and state(e) == "aktif"
    assert "order martingale" in caplog.text.lower()
    play(e, T0 + 957, 9)
    assert e.api.orders[1:] == [(f"{BTC}-2", "yes", 2, .52)]


@pytest.mark.parametrize("late", [120, 590])
def test_lost_answer_at_the_end_of_the_round(flips, late):
    """Catatannya baru terbaca sesudah rondenya selesai: tetap dihitung."""
    t = Meja(flips)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.api.fates, t.api.late = ["hilang"], late
    n = t.see(40, BACK)[0][2]
    t.end("yes")
    t.next()
    before = len(t.api.orders)
    seen = [left for left in range(EARLY, LATE, -5) if t.see(left, .51)]
    assert bought(t.e)[1] == ("no", n, "susulan")
    assert t.e.real.balance < 20 - n * FLIP + 1
    # Ronde berikutnya baru mulai sesudah order tadi jelas.
    assert len(t.api.orders) > before and 940 - seen[0] >= late
    assert t.api.loss() <= 20


def test_answer_says_nothing_but_the_record_says_bought(flips):
    """Satu jawaban keliru tidak boleh membuat bot membeli berkali-kali."""
    e = flips()
    e.api.fates, e.api.late = ["kosong"], 1e9
    play(e, T0 + 57, 60)
    assert len(e.api.orders) == 1
    cid = next(iter(e.api.notes))
    e.api.notes[cid], e.api.late = (0, (2.0, .5, .035)), 0
    play(e, T0 + 120, 60)
    assert bought(e) == [("yes", 2, "beda")] and len(e.api.orders) == 1
    r = e.db.q("SELECT price, cost FROM flips_asli")[0]
    assert tuple(r) == (.5, pytest.approx(1.035))
    real = e.real.view["now"]["real"]
    assert (real["checked"], real["same"]) == (1, 0)
    assert "cocok dengan catatan Kalshi: 0/1" in shown(e)


def test_record_that_lags_behind_the_answer_is_not_believed_yet(flips):
    e = flips()
    play(e, T0 + 57, 4)  # terisi 2
    cid = next(iter(e.api.notes))
    whole = e.api.notes[cid]
    e.api.notes[cid] = 0, (0.0, 0.0, 0.0)  # catatannya masih yang lama
    e.api.book = FLIPPED
    play(e, T0 + 61, 60)
    assert len(e.api.orders) == 1 and e.real.open["have"]["yes"] == 2
    e.api.notes[cid] = whole
    play(e, T0 + 121, 25)
    assert [x[1] for x in e.api.orders] == ["yes", "no"]
    assert [x[2] for x in bought(e)] == ["cocok"] * 2
    # Kalau sampai hasilnya keluar pun tetap begitu, catatannya yang dipakai.
    e.api.settle(f"{BTC}-1", "no")
    fresh(e)
    e.db.q("DELETE FROM flips_asli")
    e = flips(martingale_from=T0 + 900)
    play(e, T0 + 957, 4)
    e.api.notes[list(e.api.notes)[-1]] = 0, (0.0, 0.0, 0.0)
    play(e, T0 + 961, 60)
    assert len(e.api.orders) == 3
    play(e, T0 + 1800, 30)
    assert bought(e)[0] == ("yes", 0, "beda") and e.real.balance == 20


def test_unreachable_records_stop_new_orders(flips):
    e = flips()
    e.api.deaf = True
    play(e, T0 + 57, 8)
    e.api.book = FLIPPED
    play(e, T0 + 65, 200)
    assert len(e.api.orders) == 1 and state(e) == "cek"
    e.api.deaf = False
    play(e, T0 + 265, 25)
    assert [x[1] for x in e.api.orders] == ["yes", "no"]
    assert state(e) == "aktif"


def test_refused_first_order_skips_the_round(flips):
    e = flips()
    e.api.fates = ["tolak"]
    play(e, T0 + 57, 300)
    assert len(e.api.orders) == 1 and bought(e) == [("yes", 0, "tolak")]
    assert e.db.flip_risk() == 0 and e.real.balance == 20
    real = e.real.view["now"]["real"]
    assert real["sent"] == 0 and real["refused"]
    assert "ditolak" in shown(e)
    play(e, T0 + 957, 8)
    assert len(e.api.orders) == 2 and bought(e)[1][1:] == (2, "cocok")
    assert e.real.view["now"]["real"]["refused"] is None


def test_refused_flip_is_tried_again_but_not_hammered(flips):
    e = flips()
    play(e, T0 + 57, 8)
    e.api.book, e.api.fates = FLIPPED, ["tolak"] * 99
    play(e, T0 + 100, 300)
    at = [t for t, in e.db.q("SELECT ts FROM flips_asli WHERE status='tolak'")]
    assert [round(b - a) for a, b in zip(at, at[1:])] == [10, 20, 40, 60, 60,
                                                          60][:len(at) - 1]
    assert len(at) >= 6
    e.api.fates = []
    play(e, T0 + 400, 70)
    assert bought(e)[-1][0] == "no" and bought(e)[-1][2] == "cocok"


def test_unfilled_orders_are_retried_ever_more_slowly(flips):
    t = Meja(flips)
    t.next()
    t.api.fates = ["kosong"] * 99
    at = [left for left in range(EARLY, LATE - 1, -1) if t.see(left, .51)]
    # Satu detik untuk mencocokkan, lalu jeda 1, 2, 4, ... paling lama 60.
    assert [a - b for a, b in zip(at, at[1:])] == (
        [2, 3, 5, 9, 17, 33] + [61] * 9)[:len(at) - 1]
    assert len(at) >= 13 and {x[1:] for x in bought(t.e)} == {(0, "cocok")}
    assert t.e.db.flip_risk() == 0 and t.api.money == 1000
    t.next()  # ronde baru: hitungannya mulai lagi dari awal
    assert [left for left in range(EARLY, EARLY - 9, -1) if t.see(left, .51)
            ] == [EARLY, EARLY - 2, EARLY - 5]
    t.api.fates = []
    assert t.see(700, .51)
    t.see(698, .51)
    t.api.fates = ["kosong"] * 2  # begitu juga sesudah ada yang terisi
    assert [left for left in range(600, 590, -1) if t.see(left, BACK)] == [
        600, 598, 595]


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
        play(e, T0 + 57, 8)
    assert bought(e) == [("yes", 0, "kirim")]
    monkeypatch.setattr(e.api, "buy", real)
    e = flips()
    assert e.real.wait and e.db.flip_risk() > 1
    play(e, T0 + 70, 200)
    n = {"isi": 1, "hilang": 1, "kosong": 2, "hampa": 1}[part]
    assert len(e.api.orders) == n
    assert sum(x[1] for x in bought(e)) == (0 if part == "hampa" else 2)
    assert f"{BTC}-1" in e.waiting


def test_restart_continues_the_round(flips):
    e = flips()
    play(e, T0 + 57, 8)
    before = json.loads(json.dumps(e.real.view))
    e = flips()
    play(e, T0 + 80, 10)
    assert e.real.view == before and len(e.api.orders) == 1
    turn(e, 100, BACK, 5)  # berbalik sesudah dinyalakan ulang
    before = json.loads(json.dumps(e.real.view))
    e = flips(FLIPPED)
    play(e, T0 + 110, 30)
    turn(e, 150, FLIP, 30)  # dan yang kedua kali tidak dikejar
    assert e.real.view == before
    assert [x[1] for x in e.api.orders] == ["yes", "no"]
    clock[0] = T0 + 5 * 86400 + 700  # hasilnya keluar selama bot mati
    e = flips()
    e.api.win = "no"
    assert e.waiting == [f"{BTC}-1"]  # berapa lama pun
    play(e, clock[0], 8)
    assert e.real.view["now"]["win"] == 1


# --- batas ---
def test_never_loses_more_than_its_own_limit(flips):
    t = Meja(flips, martingale_usd=10.)
    t.next()
    assert t.see(700, .51) and not t.see(690, .51)
    assert not t.see(600, .16, MOST)  # rugi terburuknya $12
    assert t.see(590, BACK)[0][1:3] == ("no", 12)  # di sini $8,7
    assert not t.see(580, BACK) and 8 < t.api.loss() <= 10
    t.end("yes")
    assert t.e.real.balance == pytest.approx(10 - t.api.loss())


@pytest.mark.parametrize("usd,rounds", [(8.9, 0), (9., 1), (12., 3), (20., 11)])
def test_stops_for_good_when_a_round_is_not_affordable(flips, usd, rounds):
    """Satu ronde: paling sedikit $8,93. Tiap pembelian pertama rugi $1,05."""
    t = Meja(flips, martingale_usd=usd)
    t.next()
    while t.see(700, .51):
        t.see(690, .51)
        t.end("no")
        t.next()
    assert len(t.api.orders) == rounds == t.e.real.view["now"]["n"]
    assert state(t.e) == "habis" and t.api.loss() <= usd
    assert "berhenti: sisa batas rugi tidak cukup" in shown(t.e)
    for _ in range(3):
        t.on()  # juga sesudah dinyalakan ulang
        t.see(700, .51)
        t.next()
    assert len(t.api.orders) == rounds and state(t.e) == "habis"
    # Perintahnya dijalankan lagi: mulai dari nol.
    t.kw.update(martingale_from=clock[0], martingale_usd=12.)
    t.on()
    t.next()
    assert t.see(700, .51) and t.e.real.balance == 12


def test_stops_after_the_chosen_profit(flips):
    t = Meja(flips, martingale_stop=2.)
    t.next()
    for i in range(3):
        assert state(t.e) == "aktif"
        assert t.see(700, .51)
        t.see(690, .51)
        t.end("yes")
        t.next()
    assert t.e.real.balance - 20 == pytest.approx(3 * (2 - 2 * unit(.51)),
                                                  abs=.001)
    assert state(t.e) == "untung" and not t.see(700, .51)
    assert "berhenti: untung $2 tercapai" in shown(t.e)
    t.on()
    assert not t.see(690, .51)


def test_open_round_is_finished_after_reaching_the_goal(flips):
    """Berhenti berarti tidak ada ronde baru, bukan meninggalkan yang jalan."""
    t = Meja(flips, martingale_stop=.5)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    assert state(t.e) == "aktif"
    assert t.see(600, BACK)  # berbalik: tetap dilanjutkan
    t.see(590, BACK)
    t.end("no")
    t.next()
    assert state(t.e) == "untung" and not t.see(700, .51)
    # Begitu juga kalau batasnya baru diganti di tengah ronde.
    t.kw.update(martingale_stop=0)
    t.on()
    assert t.see(690, .51)
    t.see(680, .51)
    t.kw.update(martingale_stop=.5)
    t.on()
    t.see(610, .51)
    assert state(t.e) == "aktif" and t.see(600, BACK)
    t.see(590, BACK)
    t.end("no")
    assert state(t.e) == "untung"


def test_daily_limit_covers_everything(flips):
    """Rugi di jalur lain hari ini ikut dihitung, dan sebaliknya."""
    t = Meja(flips)
    past(t.e, -29.5)
    t.next()
    assert not t.see(700, .51) and state(t.e) == "jeda"
    assert "jeda: sisa batas rugi hari ini kurang" in shown(t.e)
    t.e.db.q("DELETE FROM trades")
    past(t.e, -21.1)  # sisanya $8,90: tidak cukup untuk satu ronde penuh
    assert not t.see(690, .51)
    t.e.db.q("DELETE FROM trades")
    assert not t.see(685, .51)  # dilihat lagi 10 detik kemudian
    assert t.see(680, .51) and state(t.e) == "aktif"
    t.see(670, .51)
    left = 30 - 2 * unit(.51)
    assert t.e.day_left("live", clock[0]) == pytest.approx(left, abs=1e-3)
    n = 12  # berbalik menambah rugi terburuknya sebesar ini, tidak lebih
    more = n * unit(FLIP + .01) - 2
    past(t.e, -(left - more + .01))
    assert not t.see(620, BACK)
    t.e.db.q("DELETE FROM trades")
    past(t.e, -(left - more - .01))
    assert t.e.day_left("live", clock[0]) == pytest.approx(more + .01, abs=1e-3)
    t.api.fates = ["kosong"]
    assert t.see(600, BACK)[0][1:3] == ("no", n)
    t.see(598, BACK)
    t.e.db.q("DELETE FROM trades")
    past(t.e, -27)
    assert not t.see(590, BACK)
    t.end("no")
    assert t.e.day_left("live", clock[0]) == pytest.approx(left - 27, abs=1e-3)
    assert t.e.day_left("live", clock[0] + 86400) == 30


def test_order_that_lowers_the_risk_is_always_allowed(flips):
    t = Meja(flips, martingale=.5)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    past(t.e, -40)
    assert t.e.day_left("live", clock[0]) < 0
    assert not t.see(600, BACK) and state(t.e) == "jeda"
    assert t.see(580, .80, .19)[0][1:3] == ("no", 2)  # mengunci untung


def test_waits_when_the_balance_is_too_small(flips):
    t = Meja(flips)
    t.api.money = 1.0
    t.next()
    assert not t.see(700, .51) and state(t.e) == "jeda"
    assert "saldo di bursa kripto kurang" in shown(t.e)
    t.api.money = 8.9  # kurang sedikit untuk satu ronde penuh
    assert not t.see(680, .51)
    t.api.money = 8.93
    assert t.see(660, .51)
    t.see(650, .51)
    # 2 dari kontrak DOWN itu langsung dibayar $1 bersama pasangannya.
    before = t.api.money
    n = t.see(600, BACK)[0][2]
    assert n * unit(FLIP + .01) > before >= n * unit(FLIP + .01) - 2
    assert t.api.money >= 0


def test_balance_is_prepared_in_the_background(flips):
    e = flips()
    e.cash.clear()
    play(e, T0 + 57, 8)
    assert e.api.orders == []  # saldonya belum diketahui
    assert state(e) == "aktif"
    e.do_cash()
    assert e.cash == {2: 1000}
    play(e, T0 + 65, 20)
    assert len(e.api.orders) == 1
    assert e.cash[2] < 1000


@pytest.mark.parametrize("spoil", ["tua", "lebar", "kosong", "tebakan"])
@pytest.mark.parametrize("held", [0, 1])
def test_unclear_data_is_not_used(flips, spoil, held):
    t = Meja(flips)
    t.next()
    if held:
        t.see(700, .51)
        t.see(690, .51)
    up, down = (BACK, FLIP) if held else (.51, .50)
    e, tick = t.e, t.m.ticker
    clock[0] = t.m.close_ts - 600
    e.books[tick] = clock[0] - (1.5 if spoil == "tua" else 0), (
        Book([(up + .01, 999)], [(round(1.10 - up, 2), 999)])
        if spoil == "lebar" else
        Book([], [(down, 999)]) if spoil == "kosong" else
        Book([(up, 999)], [(down, 999)]))
    e.rows[tick] = {"bot": None if spoil == "tebakan" else .6}
    e.wager(t.m, clock[0], [])
    # Arah pertama perlu tebakan bot; berbalik cukup dengan harganya.
    assert len(t.api.orders) == held + (held and spoil == "tebakan")


def test_a_wide_book_is_not_used(flips):
    """Selisih harga jual UP dan DOWN lebih dari 10 sen: belum jelas."""
    for wide, buys in ((.10, 1), (.11, 0)):
        t = Meja(flips, martingale_from=T0 + 900 * buys)
        t.k = buys  # ronde sendiri untuk masing-masing
        t.next()
        assert bool(t.see(700, .52, round(.48 + wide, 2), .6)) == buys
        t.see(690, .51, p=.6)
        assert bool(t.see(600, round(1 - FLIP + wide, 2), FLIP)) == buys


def test_first_order_has_its_own_window(flips):
    t = Meja(flips)
    t.next()
    for left in (899, EARLY + .1, LATE - .1, 20):
        assert not t.see(left, .51)
    assert t.see(EARLY, .51)
    t.see(EARLY - 9, .51)
    assert not t.see(LAST - .1, BACK) and t.see(LAST, BACK)
    t = Meja(flips, martingale=.5, martingale_from=T0 + 900)
    t.k = 0
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    assert not t.see(ma.SHUT - .1, .80, .19) and t.see(ma.SHUT, .80, .19)


def test_round_of_an_earlier_setting_is_left_alone(flips):
    """Dimulai lagi di tengah ronde yang sudah punya pembelian."""
    e = flips()
    play(e, T0 + 57, 8)
    e.api.book = FLIPPED
    e = flips(FLIPPED, martingale_from=T0 + 100)
    play(e, T0 + 101, 300)
    assert len(e.api.orders) == 1 and e.real.open is None
    assert e.db.flip_risk() > 1  # tetapi modalnya masih dihitung
    e.api.book = EVEN
    play(e, T0 + 500, 50)
    assert len(e.api.orders) == 1
    e.api.win = "no"
    play(e, T0 + 900, 65)
    assert e.api.orders[1:] == [(f"{BTC}-2", "yes", 2, .52)]
    assert e.real.balance == 20 and e.db.flipped() < 0 == e.db.flipped(T0 + 100)


def test_waits_for_the_result_of_the_round_before(flips):
    e = flips()
    play(e, T0 + 57, 8)
    e.api.win = ""
    play(e, T0 + 950, 100)
    e.api.book = FLIPPED  # ini harga ronde yang baru, bukan balikannya
    play(e, T0 + 1050, 100)
    assert len(e.api.orders) == 1
    e.api.win, e.api.book = "yes", EVEN
    play(e, T0 + 1150, 8)
    assert len(e.api.orders) == 2 and e.real.view["now"]["win"] == 1


# --- gangguan acak ---
@pytest.mark.parametrize("seed", range(10))
def test_random_trouble_never_breaks_the_rules(flips, seed):
    """Order gagal, jawaban hilang, catatan terlambat, dan bot yang mati."""
    r = random.Random(seed)
    usd, goal = [(10., .5), (12., 1.), (20., 1.), (30., 2.), (20., .5)][seed % 5]
    t = Meja(flips, martingale=goal, martingale_usd=usd,
             martingale_stop=r.choice([0, 5.]))
    api, restarts, trouble = t.api, 0, 0
    for _ in range(70):
        t.next()
        prices, y = t.walk(r, step=3)
        api.late = r.choice([0, 0, 0, 2, 20, 200])
        mine, stopped = len(api.sent), t.e.real.over()
        lost = usd - t.e.real.balance
        for left, up, down in prices:
            if not api.fates and r.random() < .5:
                api.fates = [r.choice(list(FATES))]
                trouble += api.fates != ["isi"]
            api.deaf = r.random() < .1
            # Order yang ditolak bursa tidak masuk `sent`.
            earlier = api.sent[mine:]
            held = any(x[5] for x in earlier)
            got = t.see(left - r.random() * 2, up, down,
                        shift=r.choice([0, 0, .01, .03]))
            assert len(got) <= 1
            # Menurut bursa sendiri, rugi terburuknya tidak pernah lewat, dan
            # satu ronde tidak lebih mahal dari yang dijanjikan.
            assert api.loss() <= usd + 1e-9
            assert api.loss() - lost <= t.e.real.whole(MOST) + .9
            for _, side, count, limit in got:
                assert limit <= MOST
                if not held:  # belum ada yang terisi di ronde ini
                    assert count == 2 and limit <= TOP and not stopped
                    continue
                own, first = dict.fromkeys(SIDES, 0), None
                for *_, s, _, _, n, _ in earlier:
                    own[s] += n
                    first = first or n and s
                if side == first:  # hanya untuk menyamakan jumlahnya
                    assert count < own[NEXT[side]] - own[side] + 1
            if r.random() < .004:
                t.on()
                restarts += 1
        api.deaf = False
        t.end(y)
        for k in range(25):  # sampai semua order jelas
            clock[0] += 30
            t.e.wager(None, clock[0], [])
        assert not t.e.real.wait and not t.e.db.flip_risk()
        # Catatan bot sama dengan uang di bursa.
        assert t.e.db.flipped() == pytest.approx(api.money - 1000, abs=1e-6)
        assert t.e.real.balance == pytest.approx(usd + api.money - 1000,
                                                 abs=1e-6)
    assert t.e.real.over() or t.k == 69
    assert restarts > 3 and trouble > 20 and len(api.sent) > 10
    again = json.loads(json.dumps(t.e.real.view))
    t.on()  # dihitung ulang dari catatannya
    for view in (again, t.e.real.view):
        for k in ("state", "why", "refused"):  # hanya selama bot menyala
            del view["now"]["real"][k]
    assert t.e.real.view == again


# --- yang lain tidak tersentuh ---
def test_other_lanes_buy_exactly_as_before(lima, monkeypatch):  # noqa: F811
    """Mode yakin dan pasar 5 menit: order, saldo, dan hitungannya sama."""
    monkeypatch.setattr(ma, "TOP", .99)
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
            for a, n in ((0, 8), (57, 8), (165, 20), (750, 35)):
                play(e, T0 + 900 * k + a, n)
                e.do_cash()
        play(e, T0 + 2700, 8)
        e.publish(clock[0])
        mine = [x for x in e.api.orders if x[0].startswith(BTC)]
        assert len(mine) == (3 if usd else 0) and all(n == 2 for _, _, n, _
                                                      in mine)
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
    play(e, T0 + 57, 8)
    assert deals(e)  # uang mainannya jalan


def test_switched_off_still_clears_up_the_last_order(flips):
    """Sesudah `kbot simulasi martingale`, tanpa order baru."""
    e = flips()
    e.api.fates, e.api.late = ["hilang"], 60
    play(e, T0 + 57, 10)
    assert bought(e) == [("yes", 0, "kirim")]
    e = flips(martingale_usd=0, mode="paper")
    assert e.real and not e.real.on
    play(e, T0 + 70, 80)
    assert bought(e) == [("yes", 2, "susulan")] and len(e.api.orders) == 1
    assert e.db.flip_risk() == pytest.approx(2 * unit(.51), abs=1e-3)
    now = e.summary(clock[0])["martingale"]["now"]
    assert "real" not in now and "UANG MAINAN" in shown(e)
    e.api.win = "yes"
    play(e, T0 + 900, 8)
    assert e.db.flipped() > 0 and e.db.flip_risk() == 0
    e = flips(martingale_usd=0, mode="paper")
    assert e.real is None  # tidak ada lagi yang perlu dibereskan


def test_switched_off_means_no_order_at_all(flips):
    """Juga bukan untuk mengunci untung ronde yang masih berjalan."""
    e = flips(martingale=.5)
    play(e, T0 + 57, 8)
    e.api.book, e.api.fates, e.api.late = FLIPPED, ["hilang"], 30
    play(e, T0 + 100, 4)
    assert [x[2] for x in bought(e)] == ["cocok", "kirim"]
    cheap = Book([(.001, 999)], [(.999, 999)])
    e = flips(cheap, martingale=.5, martingale_usd=0, mode="paper")
    play(e, T0 + 105, 60)
    assert e.real and not e.real.on and len(e.api.orders) == 2
    assert bought(e)[1][2] == "susulan"
    e = flips(cheap, martingale=.5)  # kalau tetap menyala: dikunci
    play(e, T0 + 170, 4)
    assert len(e.api.orders) == 3


def test_a_fault_stops_only_the_martingale(lima, monkeypatch,  # noqa: F811
                                           caplog):
    e = steady(lima(**YAKIN, martingale_usd=20., martingale_from=T0), .96)
    e.cash[2] = 1000.0
    monkeypatch.setattr(ma.Real, "next_order", lambda *a: 1 / 0)
    play(e, T0 + 57, 20)
    assert caplog.text.count("Martingale berhenti") == 1
    assert state(e) == "salah" and "ada kesalahan" in shown(e)
    play(e, T0 + 750, 35)
    assert f"{ETH}-1" in tickers(e) and f"{BTC}-1" not in tickers(e)


# --- tampilan ---
def test_page_and_terminal_show_the_position(flips):
    e = flips()
    play(e, T0 + 57, 8)
    text = shown(e)
    assert "MARTINGALE BTC · UANG ASLI" in text
    assert "HASIL +$0.00 · batas rugi $20" in text
    assert "POSISI 2 kontrak · modal $1.05" in text
    assert "UP   2 kontrak: +$0.95 kalau benar" in text
    assert "DOWN 0 kontrak: -$1.05 kalau benar" in text
    assert "order terkirim 1, terisi 1" in text
    e.api.book = FLIPPED
    play(e, T0 + 100, 5)
    n = e.api.orders[-1][2]
    text, o = shown(e), e.real.open
    assert f"POSISI {n + 2} kontrak · modal ${o['cost']:.2f}" in text
    assert f"DOWN {n} kontrak: +${o['down']:.2f} kalau benar" in text
    snap = json.loads(e.snap)["stats"]
    assert snap["martingale"]["now"]["open"]["have"] == {"yes": 2, "no": n}
    assert snap["full"] is False and snap["trial"] is None


def test_every_state_fits_the_phone(flips):
    e = flips()
    play(e, T0 + 57, 8)
    e.publish(clock[0])
    clock[0] += 2
    e.publish(clock[0])
    view = e.db.get("view")
    game = view["martingale"]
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
                    "n": 12345, "win": 12000, "real": real}})
                for cols, w in ((44, 44), (120, 87)):
                    text = ui.render(e.cfg, e.db, clock[0], cols)
                    assert not [x for x in text.split("\n") if ui.width(x) != w]
                    text = ui.ANSI.sub("", text)
                    assert "hari ini -$12,346 " in text
                    assert ("PNL LIVE -$1,235 " in text) == bool(o)
                    if why != "aktif":
                        assert why in text


def test_balance_command_counts_the_open_round(flips, monkeypatch, capsys):
    e = flips()
    play(e, T0 + 57, 8)
    e.api.wallet = lambda: (100.0, {2: 70.0})
    monkeypatch.setattr(saldo, "Kalshi", lambda *a: e.api)
    e.api.key, e.cfg.data_dir = object(), str(Path(e.cfg.data_dir))
    Store(f"{e.cfg.data_dir}/kbot.db").db.close()
    monkeypatch.setattr(saldo, "Store", lambda path: e.db)
    saldo.look(e.cfg)
    assert "posisi berjalan: $1.05" in capsys.readouterr().out


# --- perintah `kbot asli martingale` ---
def test_command_starts_it_next_to_the_rest(cmd, capsys):  # noqa: F811
    """Yang sudah menyala tidak berubah sedikit pun."""
    running(cmd.env, trial_five=10, martingale=1)
    old = config.load(cmd.env)
    c = cmd.five("", "", " Setuju ", call=asli.flips)
    assert c == replace(old, martingale_usd=20.0, martingale_stop=10.0,
                        martingale_from=c.martingale_from)
    assert abs(c.martingale_from - asli.time.time()) < 5
    assert c.flips and not c.full
    assert cmd.api.orders == [("KXBTC15M-2", "no", 1, .01, 2)]
    assert len(cmd.restarts) == 1 and "MARTINGALE_USD=20" in cmd.restarts[0]
    text = narrow(capsys)
    assert "UANG ASLI: MARTINGALE BTC 15 MENIT" in text and "@@" not in text
    assert "Untung minimal per ronde: $1\n" in text
    assert "Kalau berbalik: 12-15 kontrak\n" in text
    assert "Rugi terburuk satu ronde: $11.96\n" in text and "12-30" in text
    assert "Rugi maksimum $30 sehari tetap dihitung" in text
    assert "Rugi paling banyak $20.00, lalu berhenti" in text
    assert "Berhenti juga sesudah untung $10.00" in text
    assert "kbot simulasi martingale" in text
    assert max(map(len, asli.FLIPS.split("\n"))) <= 42


def test_command_from_simulation_only(cmd, capsys):  # noqa: F811
    c = cmd.five("9", "10", "0", "SETUJU", call=asli.flips)
    assert (c.mode, c.trial_usd, c.martingale_usd, c.martingale_stop) == (
        "live", 0, 10, 0)
    assert c.flips and not c.full and c.martingale == .5
    text = narrow(capsys)
    assert "sesudah untung" not in text.split("lalu berhenti")[1]
    assert "MODE=live" not in text


@pytest.mark.parametrize("kw,said", [
    ({"martingale": 0}, "ronde: $0.5\n"), ({"martingale": 2}, "ronde: $2\n"),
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
    ({"cash": 9.9}, (), "Butuh batas rugi $10"),
    ({"martingale": 20}, (), "Butuh batas rugi $128"),
    ({"martingale": 1e9}, (), "Butuh batas rugi $6088"),
    ({}, ("4", "31", "x"), "Dibatalkan"), ({}, ("", "", "ya"), "Dibatalkan"),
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
    write(cmd.env, daily_loss_usd=12)
    with pytest.raises(SystemExit, match="Dibatalkan"):
        cmd.five("13", "20", "SETUJU", call=asli.flips)  # semuanya ditolak
    assert not config.load(cmd.env).flips
    assert cmd.five("12", "", "SETUJU", call=asli.flips).martingale_usd == 12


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


@pytest.mark.parametrize("goal", [.01, .5, 1., 1.5, 2.])
def test_the_dialog_promises_what_is_really_bought(flips, goal):
    """Jumlah kontrak dan rugi terburuk satu ronde, di kedua ujung harganya."""
    for k, (ask, limit) in enumerate(((FLIP, ma.Real.back), (MOST, MOST))):
        n, worst = asli.flip_round(goal, limit)
        t = Meja(flips, martingale=goal, martingale_usd=20.,
                 martingale_from=T0 + 900 * k, daily_loss_usd=99.)
        t.k, before = k - 1, t.api.money
        t.next()
        t.see(700, TOP)
        assert t.see(600, round(1.01 - ask, 2), ask)[0][2:] == (n, limit)
        for left in range(590, 0, -10):
            assert not t.see(left, FLIP) and not t.see(left - 5, BACK)
        t.end("yes")
        lost = before - t.api.money
        assert worst - .01 * n - .01 < lost <= worst + 1e-3


def test_numbers_in_the_dialog_and_on_the_page_are_the_same():
    js = (Path(web.__file__).parent / "static/martingale.js").read_text()
    text = re.search(r"const REAL = (\[.+?\]\]);", js, re.S)[1]
    rows = {tuple(r[:2]): r[2:] for r in
            json.loads(re.sub(r"(?<!\d)\.", "0.", text))}
    # Batas rugi terkecil yang diterima perintahnya, lalu $20 dan $30.
    assert set(rows) == {
        (g, u) for g in (.5, 1, 1.5)
        for u in (math.ceil(asli.flip_round(g, MOST)[1]), 20, 30)}
    win, plus, minus, gone, half = rows[1, 20]
    said = " ".join(asli.FLIPS.split())
    assert (f"100 ronde: {win} untung, jumlahnya +${plus}; {100 - win} rugi, "
            f"jumlahnya -${-minus}.") in said
    assert (f"batas rugi $20, {gone} dari 100 percobaan berhenti karena rugi "
            "dalam sehari") in said
    assert all(20 <= r[4] < 45 for r in rows.values())  # "paling banyak 4 dari 10"
    assert all(r[1] + r[2] < 0 for r in rows.values())   # semuanya rugi
    readme = (config.BASE / "README.md").read_text()
    goal = {.5: "$0,50", 1: "$1", 1.5: "$1,50"}
    for (g, usd), (win, plus, minus, gone, half) in rows.items():
        assert (f"| {goal[g]} | ${usd} | {win} | ${plus} | −${-minus} | {gone} | "
                f"{half} |\n") in readme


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
    assert mg.FIRST == 2
