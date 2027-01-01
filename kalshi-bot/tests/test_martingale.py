"""Simulasi martingale: uang mainan, terpisah total dari uang asli."""
import json
import math
import random
import re
from pathlib import Path

import pytest

from kbot import config, martingale as mg, strategy as st, ui, web
from kbot.kalshi import Book, Market, fee
from kbot.martingale import (ABOUT, BREAK, CALM, EARLY, FIRM, GAP, HELD, LAST, LATE,
                             LOW, MOST, PART, PAST, TOP, Martingale, Watch, gain,
                             only, past, take)
from kbot.store import Store
from test_bot import T0, clock, make, play  # noqa: F401
from test_lima import BTC, ETH, FIVE, fresh, lima, tickers  # noqa: F401

RATE = .07
STRONG = Book([(.95, 1000)], [(.06, 1000)])  # UP sudah kuat
EVEN = Book([(.51, 1000)], [(.50, 1000)])
BROKEN = Book([(.46, 1000)], [(.55, 1000)])  # UP patah
YAKIN = {"trial_usd": 40, "trial_bet": 10., "trial_sure": st.OFTEN,
         "trial_now": 1, "trial_five": 10.}
OTHER = {"yes": "no", "no": "yes"}


def unit(price):
    return price + RATE * price * (1 - price)


# --- jumlah kontrak ---
def test_every_purchase_earns_at_least_the_target():
    """Berapa pun modal sebelumnya, harganya, dan isi order booknya."""
    r = random.Random(3)
    for _ in range(4000):
        lost = r.choice([0, r.uniform(0, 60)])
        price = round(r.uniform(.05, .93), 2)
        levels = [(price + .01 * i, r.uniform(1, 40)) for i in range(4)]
        n, _, cost = take([*levels, (price + .05, 1e9)], RATE, gain(lost + .5))
        # Cukup, dan satu kontrak lebih sedikit tidak cukup.
        assert .5 - 1e-6 <= n - cost - lost < 1.5


def test_an_exact_fit_is_not_rounded_up():
    for price in (.3, .45, .51, .6, .77, .95):
        won = 1 - unit(price)
        for n in range(1, 400):  # pecahan komputer tidak menambah kontrak
            assert take([(price, 1e9)], RATE, gain(n * won))[0] == n


def test_bigger_orders_walk_up_the_book():
    levels = [(.50, 3), (.52, 2.9), (.60, 100)]
    assert take(levels, RATE, gain(.01))[0] == 1
    n, avg, cost = take(levels, RATE, gain(1.4))  # 3 kontrak: untung $1,44
    assert (n, avg, cost) == (3, pytest.approx(.5), pytest.approx(3 * unit(.5)))
    n, avg, cost = take(levels, RATE, gain(5))
    spent = 3 * unit(.50) + 2 * unit(.52) + (n - 5) * unit(.60)
    assert cost == pytest.approx(spent) and n - cost >= 5 > n - 1 - (
        cost - unit(.60))
    assert avg == pytest.approx((1.5 + 1.04 + (n - 5) * .6) / n)
    # Kurang penjual, atau tidak ada satu kontrak utuh pun.
    assert take(levels, RATE, gain(60)) is None is take([], RATE, gain(.3))
    assert take([(.5, .9)], RATE, gain(.3)) is None
    assert take([(.5, .9), (.6, 2)], RATE, gain(.3))[:2] == (1, .6)
    # Jumlah yang tepat, tidak kurang dan tidak lebih.
    assert take(levels, RATE, only(5))[0] == 5 == int(2.9) + 3
    assert take(levels, RATE, only(105))[0] == 105
    assert take(levels, RATE, only(106)) is None


def test_nothing_to_buy_is_not_a_mistake():
    """Juga di order book yang kosong."""
    for need in (only(0), gain(0), gain(-3)):
        assert take([(.5, 9)], RATE, need) is None is take([], RATE, need)


# --- satu ronde ---
class Table:
    """Modulnya saja, tanpa mesin. Harga UP + DOWN = 1,01 kalau tidak disebut."""

    def __init__(self, start=100.0, target=0.5):
        self.db, self.n, self.make = Store(":memory:"), 0, (start, target)
        self.g = Martingale(self.db, *self.make, RATE, 0)
        self.open()

    def open(self):
        self.n += 1
        t, at = f"{BTC}-{self.n}", 900 * self.n
        self.m = Market(t, t, at, at + 900, 1.0, "active", "", 2)
        self.db.add_market(self.m)

    def show(self, book, left):
        """Bot melihat buku ini di sisa `left`. -> (arah, jumlah) kalau beli"""
        now = self.m.close_ts - left
        self.g.look(self.m.ticker, book, now)
        deal = self.g.plan(book, left)
        if deal:
            self.g.buy(self.m, now, deal)
            self.same()
            return deal[1:3]

    def see(self, up, left, down=None, depth=1e9):
        down = round(1.01 - up, 3) if down is None else down
        return self.show(Book([(up, depth)], [(down, depth)]), left)

    def stay(self, up, since, until, down=None):
        """Harga ini tiap detik dari sisa `since` sampai `until` -> pembelian."""
        seen = (self.see(up, left, down) for left in range(since, until - 1, -1))
        return [x for x in seen if x]

    def rise(self, side="yes", until=651):
        """Arah ini kuat lebih dari semenit, tapi belum di harga yang dibeli."""
        up = .93 if side == "yes" else round(1.01 - .93, 2)
        assert self.stay(up, 720, until) == []
        return self

    def bought(self, price=.95, side="yes", left=650):
        """Sudah membeli arah ini di harga ini."""
        self.rise(side, left + 1)
        up = price if side == "yes" else round(1.01 - price, 3)
        got = self.see(up, left, None if side == "yes" else price)
        assert got and got[0] == side
        return got[1]

    def fall(self, left, other=.55, side="yes"):
        """Arah yang dibeli patah mulai sisa `left`, bertahan CALM detik."""
        up = round(1.01 - other, 3) if side == "yes" else other
        down = other if side == "yes" else None
        return self.stay(up, left, left - CALM, down)

    def end(self, result):
        self.db.q("UPDATE markets SET result=? WHERE ticker=?", result,
                  self.m.ticker)
        if self.g.open:
            self.g.finish()
        self.same()
        self.open()
        return self.g.balance

    def same(self):
        """Dihitung sambil jalan = dihitung ulang dari catatannya."""
        again = Martingale(self.db, *self.make, RATE, self.n)
        assert again.view == self.g.view and again.balance == self.g.balance

    @property
    def last(self):
        return self.g.view["last"][0]


@pytest.mark.parametrize("side", ["yes", "no"])
@pytest.mark.parametrize("price,buys", [
    (.949, 0), (.95, 1), (.956, 1), (.96, 1), (.97, 1), (.971, 0), (.99, 0)])
def test_buys_only_the_strong_side_at_95_to_97(side, price, buys):
    t = Table().rise(side)
    up = price if side == "yes" else round(1.01 - price, 3)
    got = t.see(up, 650, None if side == "yes" else price)
    assert (got and got[0]) == (side if buys else None)
    assert (LOW, TOP) == (.95, .97)


@pytest.mark.parametrize("left,buys", [
    (661, 0), (660.1, 0), (660, 1), (540, 1), (420, 1), (419.9, 0), (300, 0)])
def test_first_purchase_has_its_own_window(left, buys):
    t = Table()
    for ago in range(70, 0, -1):
        assert t.see(.93, left + ago) is None
    assert bool(t.see(.95, left)) == buys


@pytest.mark.parametrize("ago,buys", [(59, 0), (60, 1), (200, 1)])
def test_the_side_must_be_strong_for_a_whole_minute(ago, buys):
    t = Table()
    t.stay(.89, 600 + ago + 30, 600 + ago + 1)  # belum 90 sen
    assert t.stay(.90, 600 + ago, 601) == []
    assert bool(t.see(.95, 600)) == buys


def test_a_dip_starts_the_minute_again():
    t = Table().rise(until=652)
    assert t.see(.899, 651) is None  # sedetik di bawah 90 sen
    assert t.stay(.95, 650, 591) == []
    assert t.see(.95, 590) == ("yes", 11)


@pytest.mark.parametrize("gap,buys", [(GAP, 1), (GAP + .1, 0)])
def test_a_minute_with_holes_does_not_count(gap, buys):
    """Harganya sempat tidak terbaca: tidak diketahui apakah tetap kuat."""
    t = Table()
    t.stay(.93, 720, 640)
    assert bool(t.see(.95, 640 - gap)) == buys
    if not buys:
        assert t.stay(.95, 634, 575) == [] and t.see(.95, 574) == ("yes", 11)


def test_the_round_before_does_not_count():
    t = Table()
    t.stay(.95, 60, 0)
    t.open()
    w = Watch()
    w.see("A", (.95, .06), 100)
    w.see("A", (.95, .06), 104)
    assert w.held("yes", FIRM) == 4 and w.held("no", FIRM) == 0
    w.see("B", (.95, .06), 105)
    assert w.held("yes", FIRM) == 0
    w.see("B", (.95, .06), 103)  # jam mundur
    assert w.held("yes", FIRM) == 0 and w.firm(103) == ["B", 103, None]
    assert w.firm(103 + GAP + 1) == ["B", None, None]


@pytest.mark.parametrize("down,buys", [(.05, 1), (.08, 1), (.09, 0), (.30, 0)])
def test_a_wide_book_is_not_used(down, buys):
    """Selisih harga beli dan jual lebih dari 3 sen: harganya belum jelas."""
    assert bool(Table().rise().see(.95, 650, down)) == buys


def test_a_book_without_sellers():
    """Yang hampir pasti menang sering tidak dijual: harga pembelinya dipakai."""
    t = Table()
    for left in range(720, 650, -1):
        assert t.show(Book([], [(.07, 99)]), left) is None
    assert t.show(Book([(.95, 99)], [(.06, 99)]), 650) == ("yes", 11)
    t = Table()  # kosong sama sekali: sesudah 5 detik dihitung dari awal
    t.rise()
    for left in range(650, 644, -1):
        assert t.show(Book([], []), left) is None
    assert t.see(.95, 644) is None


@pytest.mark.parametrize("side", ["yes", "no"])
def test_a_side_nobody_sells_is_not_strong_by_itself(side):
    """Yang dilihat tetap harga pembelinya: ditawar 70 sen berarti belum kuat."""
    def show(mine, other, left):
        sides = (mine, other) if side == "yes" else (other, mine)
        return t.show(Book(*sides), left)
    t = Table()
    for left in range(720, 650, -1):
        assert show([], [(.30, 99)], left) is None
    for left in range(650, 590, -1):
        assert show([(.95, 99)], [(.06, 99)], left) is None
    assert show([(.95, 99)], [(.06, 99)], 590) == (side, 11)
    # Begitu juga patahnya: sisi lain yang kosong tidak berarti $1.
    for left in range(589, 580, -1):
        assert show([(.60, 99)], [], left) is None
    for left in range(580, 575, -1):
        assert show([(.50, 99)], [(.52, 99)], left) is None
    assert show([(.50, 99)], [(.52, 99)], 575) == (OTHER[side], 11)


@pytest.mark.parametrize("price,few,many", [
    (.95, 11, 22), (.96, 14, 27), (.97, 18, 36)])
def test_how_many_contracts(price, few, many):
    """Untung paling sedikit $0,50; sampai $1 kalau separuh saldonya cukup."""
    for start, target, want in (
            (100, .5, few), (100, 1, many), (few * unit(price) + .01, 1, few),
            (many * unit(price) / PART + .01, 1, many),
            (many * unit(price) / PART - .01, 1, many - 1)):
        t = Table(start, target).rise()
        assert t.see(price, 650) == ("yes", want)
        o = t.g.open
        assert o["up"] >= .5 and o["cost"] == round(want * unit(price), 2)
    assert few - 1 - (few - 1) * unit(price) < .5
    assert many - 1 - (many - 1) * unit(price) < 1
    t = Table(few * unit(price) - .01, 1).rise()
    assert t.see(price, 650) is None and not t.g.runs


def test_size_follows_the_rule_everywhere():
    r, sizes = random.Random(5), set()
    for _ in range(3000):
        start, target = r.uniform(5, 200), r.choice([.01, .3, .5, 1, 1.5, 3])
        price = round(r.uniform(LOW, TOP), 3)
        g = Martingale(Store(":memory:"), start, target, RATE, 0)
        depth = r.choice([5, 15, 40, 1e9])
        n, u, goal = g.size([(price, depth)], price, start), unit(price), g.goal
        few = math.ceil(goal / (1 - u) - 1e-9)
        sizes.add(n > few)
        if not n:  # tidak terbayar, atau penjualnya kurang
            assert few * u > start or depth < few
            continue
        assert few <= n <= depth and n * u <= start + 1e-6
        assert goal - 1e-9 <= n * (1 - u) < target + 1 - u + 1e-9
        assert n == few or n * u <= PART * start + 1e-6
        assert g.whole(start) >= n * u - 1e-6
        # Uang yang boleh dipakai hari ini lebih sedikit dari saldonya.
        less = g.size([(price, depth)], price, start, n * u - .01)
        assert less == (n - 1 if n > few else 0)
    assert sizes == {True, False}


def test_buys_only_once_per_round():
    t = Table()
    n = t.bought()
    for up in (.95, .96, .97, .93, .90, .95):
        assert t.stay(up, 640, 420) == []
    assert [(d["side"], d["count"]) for d in t.g.deals] == [("yes", n)]


@pytest.mark.parametrize("side", ["yes", "no"])
@pytest.mark.parametrize("price", [.95, .97])
def test_a_broken_side_is_closed_with_as_many_of_the_other(side, price):
    t = Table(1e5)  # saldonya cukup untuk apa pun
    n = t.bought(price, side)
    full = t.g.net(OTHER[side])
    assert t.fall(600, .58, side) == [(OTHER[side], n)]
    o = t.g.open
    assert o["have"] == {"yes": n, "no": n} and o["locked"]
    lost = n - n * unit(price) - n * unit(.58)
    assert o["up"] == o["down"] == round(lost, 2)
    assert full < .65 * full < lost < 0  # ruginya terpotong banyak
    # Sesudah itu tidak membeli apa pun lagi, ke mana pun harganya.
    for up in (.95, .05, .50, .55, .96):
        assert t.stay(up, 590, 420) == []
    assert t.g.view["now"]["next"] == []
    assert t.end("yes") == pytest.approx(1e5 + lost)
    assert t.last == {"ts": 900 + 250, "buys": 2, "side": side, "flip": True,
                      "result": "yes", "pnl": round(lost, 2)}


def test_holding_to_the_end_without_a_break():
    t = Table()
    n = t.bought()
    assert t.stay(.52, 640, 200, .49) == []  # sempat turun, tapi tidak patah
    assert not t.g.open["locked"]
    assert t.end("yes") == pytest.approx(100 + n - n * unit(.95))
    assert t.last["pnl"] == .51 and not t.last["flip"]
    n = t.bought()
    assert t.stay(.99, 640, 1) == [] and t.end("no") == pytest.approx(
        100 + n - 2 * n * unit(.95))
    assert t.last["pnl"] == t.g.view["worst"] == round(-n * unit(.95), 2)


def test_a_break_must_last_five_seconds():
    t = Table()
    n = t.bought()
    for _ in range(3):
        assert t.stay(.51, 600, 600 - CALM + 1, BREAK) == []
        assert t.see(.52, 600 - CALM, BREAK - .01) is None  # pulih sedetik
    assert t.stay(.51, 590, 590 - CALM + 1, BREAK) == []
    assert t.see(.51, 590 - CALM, BREAK) == ("no", n)


@pytest.mark.parametrize("left,buys", [(LAST, 1), (LAST - .1, 0), (30, 0)])
def test_the_last_three_minutes_are_too_late_to_flip(left, buys):
    t = Table()
    t.bought()
    for ago in range(CALM, 0, -1):
        assert t.see(.40, left + ago, .61) is None
    assert bool(t.see(.40, left, .61)) == buys


def test_a_flip_is_never_dear():
    for price, buys in ((MOST, 1), (MOST + .01, 0), (.97, 0)):
        t = Table()
        n = t.bought()
        assert t.fall(600, price) == [("no", n)] * buys
        # Masih patah, dan harganya jadi wajar lagi.
        assert t.see(.30, 590, .71) == (None if buys else ("no", n))


def test_a_wide_book_is_not_used_to_flip():
    for wide, buys in ((.10, 1), (.11, 0)):
        t = Table()
        n = t.bought()
        got = t.stay(round(1 + wide - .60, 2), 600, 590, .60)
        assert got == [("no", n)] * buys


def test_flip_walks_up_the_book_but_waits_for_enough_sellers():
    t = Table()
    n = t.bought()
    t.fall(600, .99)  # patah, terlalu mahal
    dear = (MOST + .01, 1e9)
    assert t.show(Book([(.40, 99)], [(.61, n - .1)]), 590) is None
    # Harga pasarnya dilihat untuk 20 kontrak, bukan dari sisa yang murah.
    assert t.show(Book([(.40, 99)], [(.61, 5), (.63, 14), dear]), 589) is None
    assert t.show(Book([(.40, 99)], [(.61, 5), (.63, 15), dear]), 588) == (
        "no", n)
    d = t.g.deals[-1]
    assert d["cost"] == pytest.approx(5 * unit(.61) + (n - 5) * unit(.63))
    assert d["price"] == pytest.approx((5 * .61 + (n - 5) * .63) / n)
    t = Table(target=1)  # 20 kontrak masih wajar, sisanya sudah terlalu mahal
    assert t.bought() == 22
    for left in range(600, 590, -1):
        assert t.show(Book([(.40, 99)], [(.61, 20), dear]), left) is None
    assert t.show(Book([(.40, 99)], [(.61, 22), dear]), 590) == ("no", 22)


def test_planning_alone_buys_nothing():
    t = Table().rise()
    book = Book([(.95, 99)], [(.06, 99)])
    t.g.look(t.m.ticker, book, t.m.close_ts - 650)
    assert t.g.plan(book, 650) == t.g.plan(book, 650) != None  # noqa: E711
    assert not t.g.deals and not t.g.runs


def test_a_round_starts_only_when_it_is_affordable():
    """Kalau tidak cukup lagi, percobaan baru dimulai dengan saldo baru."""
    t = Table(start=15.0)
    n = t.bought()
    left = 15 - n * unit(.95)
    assert t.end("no") == pytest.approx(left) and 4 < left < t.g.least()
    now = t.g.view["now"]
    assert now["next"] == [[None, 11, 10.49, .51, False]] and now["empty"] == 0
    assert t.bought() == n and t.g.balance == 15
    v = t.g.view
    assert v["now"]["empty"] == 1 and [k for _, k in v["runs"]] == [1, 0]
    assert v["score"]["n"] == 0 and v["now"]["n"] == 1
    t.end("yes")
    assert t.g.balance == pytest.approx(15 + n - n * unit(.95))
    assert t.g.view["total"] == round(n - 2 * n * unit(.95), 2)


def test_a_dear_round_waits_for_a_price_it_can_pay():
    t = Table(start=12.0, target=1).rise()
    for up in (.97, .96, .962):  # 14 kontrak atau lebih: $13,48 ke atas
        assert t.see(up, 650) is None
    assert t.see(.95, 649) == ("yes", 11) and not t.g.view["now"]["next"][0][0] is None
    t = Table(start=12.0)
    assert t.g.view["now"]["rule"]["worst"] == 12  # bukan $17,50
    t = Table(start=10.48).rise()  # untuk yang termurah pun kurang
    assert t.see(.95, 650) is None and not t.g.runs
    assert not t.g.view["now"]["next"][0][4]


def test_a_purchase_in_the_very_first_second_counts():
    t = Table().rise()
    book = Book([(.95, 1e9)], [(.06, 1e9)])
    g = Martingale(t.db, 100.0, .5, RATE, 1000)
    g.watch = t.g.watch
    g.look(t.m.ticker, book, t.m.close_ts - 650)
    g.buy(t.m, 1000, g.plan(book, 650))
    assert Martingale(t.db, 100.0, .5, RATE, 1001).view == g.view
    assert g.open["deals"][0]["ts"] == 1000


def by_hand(prices, cash, start, target):
    """Satu ronde, dihitung dengan cara lain. prices: [(sisa, UP, DOWN)]"""
    def cost(n, q):
        return n * (q + .07 * q * (1 - q))

    def count(want, q):
        n = 1
        while n - cost(n, q) < want - 1e-9:
            n += 1
        return n
    own, paid, seen, firm, weak = {"yes": 0, "no": 0}, 0.0, [], {}, None
    for left, up, down in prices:
        ask = {"yes": up, "no": down}
        for s in ask:
            firm[s] = firm.get(s) or left if ask[s] >= .90 else None
        if seen:
            first, n = seen[0]
            q = ask[OTHER[first]]
            weak = (weak or left) if q >= .50 else None
            if len(seen) < 2 and weak and weak - left >= 5 and (
                    left >= 180 and q <= .85):
                seen.append((OTHER[first], n))
                own[OTHER[first]], paid = n, paid + cost(n, q)
            continue
        for s, q in ask.items():
            if not (420 <= left <= 660 and .95 <= q <= .97 and firm[s]
                    and firm[s] - left >= 60):
                continue
            purse = cash if cost(count(min(.5, target), .95), .95) <= cash else start
            few, n = count(min(.5, target), q), count(target, q)
            while n > few and cost(n, q) > purse / 2:
                n -= 1
            if cost(n, q) > purse:
                continue
            cash, weak = purse, None
            own[s], paid = n, cost(n, q)
            seen.append((s, n))
    return cash, seen, {s: own[s] - paid for s in own}


@pytest.mark.parametrize("start,target", [(1000., .5), (100., 1.), (16., 1.)])
def test_matches_a_separate_calculation(start, target):
    r, t = random.Random(start), Table(start, target)
    cash, most, broke, lost, flips, runs, pnl = start, 0, 0, 0, 0, [0], [0]
    for _ in range(900):
        z, prices = 0.0, []
        for left in range(895, 0, -5):
            z += r.gauss(0, .15)
            mid = .5 + .49 * math.tanh(z)
            up = min(.99, max(.01, math.ceil(mid * 100) / 100))
            prices.append((left, up, round(1.01 - up, 2)))
        have, seen, net = by_hand(prices, cash, start, target)
        if have > cash:
            broke, runs = broke + 1, runs + [0]
        got = [t.see(up, left, down) for left, up, down in prices]
        assert [x for x in got if x] == seen
        y = "yes" if z > 0 else "no"
        t.end(y)
        cash = have + net[y] if seen else cash
        runs[-1] += bool(seen)
        pnl += [net[y]] if seen else []
        assert t.g.balance == pytest.approx(cash, abs=1e-6) and cash >= 0
        most, lost = max(most, len(seen)), lost + (net[y] < 0 and bool(seen))
        flips += len(seen) > 1
        if len(seen) == 1 and net[y] > 0:
            assert net[y] >= .5 - 1e-6
    v = t.g.view
    assert v["longest"] == most == 2 and v["now"]["empty"] == broke and flips > 5
    assert v["now"]["n"] - v["now"]["win"] == lost > 5
    assert (broke > 2) == (start < 1000)
    assert [n for _, n in v["runs"]] == runs[-6:]
    assert (v["worst"], v["total"]) == (round(min(pnl), 2), round(sum(pnl), 2))
    # Grafiknya: saldo percobaan yang sekarang.
    assert v["score"]["n"] == runs[-1] and v["score"]["total"] == (
        pytest.approx(cash - start, abs=1e-3))


@pytest.mark.parametrize("start,target", [(100, .5), (100, 1.), (30, 2.)])
def test_the_path_ahead_agrees_with_what_is_really_bought(start, target):
    t = Table(start, target)
    (side, n, cost, won, enough), = t.g.view["now"]["next"]
    assert side is None and enough and t.bought() == n
    o = t.g.open
    assert (o["cost"], o["up"]) == (cost, won)
    (side, more, pay, after, enough), = t.g.view["now"]["next"]
    assert (side, more, enough) == ("no", n, True)
    assert t.fall(600, ABOUT) == [("no", n)]
    assert t.g.deals[-1]["cost"] == pytest.approx(pay, abs=.0051)
    assert t.g.open["down"] == after and t.g.view["now"]["next"] == []


# --- di dalam mesin ---
def rounds(e, first, *results):
    """Beberapa ronde 15 menit dengan UP yang kuat, dan hasilnya."""
    for k, result in enumerate(results, first):
        play(e, T0 + 900 * k + 176, 70)
        e.api.win = result
        play(e, T0 + 900 * k + 900, 8)


def deals(e):
    return [(r["ticker"], r["n"], r["side"], r["count"]) for r in
            e.db.q("SELECT * FROM flips ORDER BY ts")]


def turn(e, at, book, n=CALM + 2):
    """Order booknya jadi ini di detik ke-`at` sejak ronde pertama dibuka."""
    e.api.book = book
    play(e, T0 + at, n)


@pytest.fixture
def game(lima):  # noqa: F811
    def f(book=STRONG, **kw):
        return lima(book, **{"only": "BTC", "mode": "paper", "trial_usd": 0,
                             "trial_five": 0, **kw})
    return f


@pytest.fixture
def loose(monkeypatch):
    """Ikut membeli di buku yang dipakai tes mode yakin (93 sen)."""
    monkeypatch.setattr(mg, "LOW", .90)


def test_first_purchase_comes_four_minutes_after_the_round_opens(game):
    e = game()
    play(e, T0 + 1, 239)
    assert deals(e) == [] and e.martingale.open is None
    play(e, T0 + 240, 240)
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 11)]
    assert e.db.one("SELECT ts FROM flips") == T0 + 240 == T0 + 900 - EARLY
    assert e.waiting.count(f"{BTC}-1") == 1


def test_waits_until_a_side_has_been_strong_for_a_minute(game):
    e = game(EVEN, max_left=100)
    play(e, T0 + 200, 100)
    assert deals(e) == [] and e.martingale.open is None
    # Selama menunggu tidak ada yang ditulis ke database.
    assert f"{BTC}-1" not in e.waiting and not e.db.q(
        "SELECT * FROM flips WHERE ticker=?", f"{BTC}-1")
    turn(e, 300, STRONG, HELD)
    assert deals(e) == []
    turn(e, 300 + HELD, STRONG, 1)
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 11)]
    r = e.db.q("SELECT * FROM flips")[0]
    assert (r["ts"], r["price"]) == (T0 + 300 + HELD, .95)


def test_a_late_rise_is_skipped(game):
    e = game(EVEN)
    play(e, T0 + 400, 21)
    turn(e, 421, STRONG, 479)  # semenitnya penuh di sisa 6:59
    e.api.win = "no"
    play(e, T0 + 900, 8)
    assert deals(e) == [] and e.martingale.open is None
    rounds(e, 1, "yes")
    assert deals(e) == [(f"{BTC}-2", 1, "yes", 11)]


def test_flips_once_and_starts_again_in_the_next_round(game):
    e = game()
    play(e, T0 + 176, 70)
    turn(e, 300, BROKEN, 60)
    got = deals(e)
    assert got == [(f"{BTC}-1", 1, "yes", 11), (f"{BTC}-1", 2, "no", 11)]
    assert e.db.q("SELECT ts FROM flips ORDER BY n")[1]["ts"] == T0 + 300 + CALM
    turn(e, 360, STRONG, 120)  # naik lagi: tidak dikejar
    turn(e, 480, BROKEN, 60)
    assert deals(e) == got
    e.api.win = "no"
    play(e, T0 + 900, 8)
    now = e.martingale.view["now"]
    assert now["balance"] == round(
        100 + 11 - 11 * unit(.95) - 11 * unit(.55), 2) < 95
    assert (now["n"], now["win"], now["open"]) == (1, 0, None)
    e.api.book = STRONG
    rounds(e, 1, "no", "yes")  # yang salah tidak dibawa ke ronde berikutnya
    assert deals(e)[2:] == [(f"{BTC}-2", 1, "yes", 11), (f"{BTC}-3", 1, "yes", 11)]
    assert e.api.orders == []  # tidak pernah menjadi order


@pytest.mark.parametrize("left,buys", [(LAST, 2), (LAST - 1, 1)])
def test_no_flip_in_the_last_three_minutes(game, left, buys):
    e = game()
    play(e, T0 + 176, 70)
    turn(e, 250, Book([(.60, 1000)], [(.41, 1000)]), 900 - left - CALM - 250)
    turn(e, 900 - left - CALM, BROKEN, left + CALM)
    assert len(deals(e)) == buys


def test_buys_at_the_price_being_asked(game):
    e = game(Book([(.95, 3), (.96, 1000)], [(.05, 1000)]))
    play(e, T0 + 176, 70)
    a = e.db.q("SELECT * FROM flips")[0]
    assert (a["side"], a["count"], a["price"], a["cost"]) == (
        "yes", 14, pytest.approx((3 * .95 + 11 * .96) / 14),
        pytest.approx(3 * unit(.95) + 11 * unit(.96)))
    turn(e, 300, Book([(.40, 1000)], [(.61, 5), (.63, 1000)]))
    b = e.db.q("SELECT * FROM flips ORDER BY n")[1]
    assert (b["side"], b["count"]) == ("no", 14)
    assert b["cost"] == pytest.approx(5 * unit(.61) + 9 * unit(.63))


def test_waits_for_the_result_of_the_round_before(game):
    e = game()
    play(e, T0 + 176, 70)
    e.api.win = ""  # Kalshi terlambat mengumumkan
    play(e, T0 + 900 + 176, 200)
    assert len(deals(e)) == 1 and e.martingale.open["ticker"] == f"{BTC}-1"
    e.api.win = "no"
    play(e, T0 + 900 + 376, 6)  # masih sempat, dan semenitnya tetap dihitung
    assert deals(e)[1:] == [(f"{BTC}-2", 1, "yes", 11)]
    assert e.martingale.view["last"][0]["ts"] == T0 + 240


@pytest.mark.parametrize("held", [0, 1])
@pytest.mark.parametrize("spoil", ["tua", "lebar", "kosong"])
def test_unclear_data_is_not_used(game, spoil, held):
    e, fetch = game(), None
    play(e, T0 + 176, 70 if held else 60)
    good = BROKEN if held else STRONG
    if spoil == "tua":  # harga dua detik yang lalu
        fetch = e.do_books
        e.do_books = lambda: e.books.update({f"{BTC}-1": (clock[0] - 2, good)})
    elif spoil == "lebar":
        e.api.book = Book([(.50, 99)], [(.61, 99)]) if held else Book(
            [(.95, 99)], [(.09, 99)])
    else:
        e.api.book = Book([], good.no_asks) if held else Book(good.yes_asks, [])
    play(e, T0 + 250 if held else T0 + 236, 30)
    assert len(deals(e)) == held and e.martingale is not False
    e.api.book, e.do_books = good, fetch or e.do_books
    # Begitu jelas lagi, langsung membeli; kecuali harganya sempat tidak terbaca:
    # bertahannya dihitung dari awal.
    play(e, T0 + 280 if held else T0 + 266, 2)
    assert len(deals(e)) == held + (spoil != "tua")
    play(e, T0 + 282 if held else T0 + 268, HELD)
    assert len(deals(e)) == held + 1


def test_the_guess_of_the_bot_is_not_needed(game):
    """Harga Bitcoin-nya tidak terbaca: order booknya sudah cukup."""
    e = game()
    e.assets[BTC].spot = lambda now: None
    play(e, T0 + 176, 70)
    turn(e, 300, BROKEN)
    assert [d[2] for d in deals(e)] == ["yes", "no"]


def test_works_when_the_bot_itself_starts_later(game):
    """MAX_LEFT kecil: mesin baru mencatat pasarnya di tengah ronde."""
    e = game(max_left=300)
    play(e, T0 + 176, 70)
    assert len(deals(e)) == 1 and e.martingale.open
    assert not e.db.q("SELECT * FROM samples WHERE ticker=?", f"{BTC}-1")
    e.api.win = "yes"
    play(e, T0 + 900, 8)
    assert e.martingale.view["now"]["win"] == 1


def test_restart_continues_the_same_round(game):
    e = game()
    rounds(e, 0, "no", "yes")
    play(e, T0 + 1800 + 176, 70)
    before = json.loads(json.dumps(e.martingale.view))
    e = game()
    play(e, T0 + 2050, 10)
    assert e.martingale.view == before and len(deals(e)) == 3
    turn(e, 2060, BROKEN)  # patah sesudah dinyalakan ulang
    before = json.loads(json.dumps(e.martingale.view))
    e = game(BROKEN)
    play(e, T0 + 2070, 30)
    turn(e, 2100, STRONG, 100)  # dan tidak dibeli lagi
    assert e.martingale.view == before and e.waiting.count(f"{BTC}-3") == 1
    assert [x[1:3] for x in deals(e)[2:]] == [(1, "yes"), (2, "no")]
    e.api.win = "no"
    play(e, T0 + 2700, 8)
    now = e.martingale.view["now"]
    assert (now["n"], now["win"]) == (3, 1) and not e.martingale.open


def test_result_from_a_long_break_is_still_fetched(game):
    e = game()
    play(e, T0 + 176, 70)
    clock[0] = T0 + 5 * 86400 + 700  # lima hari mati, di akhir ronde
    e = game()
    assert f"{BTC}-1" not in e.waiting  # daftar biasa hanya tiga hari
    e.api.win = "no"
    play(e, T0 + 5 * 86400 + 700, 8)
    assert e.martingale.open is None
    assert e.martingale.view["now"]["n"] == 1
    rounds(e, 481, "yes")
    assert deals(e)[1:] == [(f"{BTC}-482", 1, "yes", 11)]


def test_market_without_a_result_is_refunded_after_a_day(game):
    e = game()
    rounds(e, 0, "yes")
    play(e, T0 + 900 + 176, 70)
    turn(e, 1200, BROKEN)
    e.api.win, e.api.book = "", STRONG
    end, cash = T0 + 1800, e.martingale.balance
    play(e, end + 86395, 5)
    assert len(deals(e)) == 3 and e.martingale.open
    e = game()  # sesudah dinyalakan lagi: hasilnya dicari dulu
    e.api.win = ""
    play(e, end + 86401, 5)
    assert len(deals(e)) == 3
    play(e, end + 2 * 86400 + 1, 2)
    assert len(deals(e)) == 1 and e.martingale.balance == cash
    k = 2 * 86400 // 900 + 3
    rounds(e, k, "yes")
    assert deals(e)[1:] == [(f"{BTC}-{k + 1}", 1, "yes", 11)]


def test_refund_does_not_wait_for_a_new_round(game):
    """Juga kalau Kalshi berhenti membuka ronde BTC 15 menit."""
    e = game()
    play(e, T0 + 176, 70)
    assert e.martingale.open
    e.api.win, e.open_markets = "", lambda now: []
    play(e, T0 + 900 + 86395, 5)
    assert e.martingale.open
    play(e, T0 + 900 + 86401, 5)
    assert not e.martingale.open and not deals(e)


def test_new_settings_start_over_even_inside_a_round(game, caplog):
    e = game()
    rounds(e, 0, "no")
    play(e, T0 + 900 + 176, 70)
    turn(e, 1150, BROKEN)
    assert [x[1] for x in deals(e)] == [1, 1, 2]
    e = game(martingale=2.0)
    play(e, T0 + 1160, HELD + 5)
    assert e.martingale.open["deals"][0]["count"] == 43
    assert len(e.martingale.open["deals"]) == 1  # yang lama tidak ikut
    now = e.martingale.view["now"]
    assert (now["n"], now["balance"], now["target"]) == (0, 100, 2)
    turn(e, 1300, BROKEN)
    assert [d["side"] for d in e.martingale.open["deals"]] == ["yes", "no"]
    kept = Martingale(e.db, 100, 2.0, RATE, clock[0])
    assert kept.view == e.martingale.view  # dan tercatat
    e.api.win = "no"
    play(e, T0 + 1800, 8)
    assert "martingale" not in caplog.text and e.martingale.view["now"]["n"] == 1
    e = game(martingale=2.0, paper_balance=50)
    play(e, T0 + 2770, 3)
    assert e.martingale.view["now"]["balance"] == 50


def test_a_new_rule_starts_over_too(game, monkeypatch):
    """Hasil cara membeli yang lama tidak dicampur dengan yang sekarang."""
    e = game()
    play(e, T0 + 1, 2)
    t, since = f"{BTC}-0", e.db.get("martingale")["since"]
    e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')", t,
           T0 + 1)
    # Ronde versi lama: 2 kontrak, lalu berbalik di 80 sen dan rugi besar.
    for i, (side, n, price, cost) in enumerate((("yes", 2, .51, 1.05),
                                                ("no", 12, .8, 9.73))):
        e.db.q("INSERT INTO flips VALUES(?,?,?,1,?,?,?,?)", t, i + 1,
               since + i / 10, side, n, price, cost)
    e.db.put("martingale", {"start": 100.0, "target": .5, "since": since,
                            "rules": 2})
    e = game()
    play(e, T0 + 30, 2)
    now = e.martingale.view["now"]
    assert (now["n"], now["balance"], e.martingale.view["worst"]) == (0, 100, 0)
    assert len(deals(e)) == 2  # catatannya sendiri tidak dihapus
    rounds(e, 0, "yes")
    play(e, T0 + 910, 5)
    kept = e.martingale.view
    assert kept["now"]["n"] == 1 and kept["now"]["win"] == 1
    for more, n in ((0, 1), (1, 0)):  # aturan sama: lanjut seperti biasa
        monkeypatch.setattr(mg, "RULES", mg.RULES + more)
        e = game()
        play(e, T0 + 920 + more, 1)
        assert e.martingale.view["now"]["n"] == n
        assert (e.martingale.view == kept) == (not more)


@pytest.mark.parametrize("kw", [{"martingale": 0}, {"only": "ETH"},
                                {"only": "BTC5M"}])
def test_switched_off_or_without_btc(game, kw, caplog):
    e = game(**kw)
    rounds(e, 0, "no", "yes")
    e.publish(clock[0])
    assert e.martingale is False and deals(e) == []
    assert e.stats["martingale"] is None and "berhenti" not in caplog.text
    assert "MARTINGALE" not in ui.render(e.cfg, e.db, clock[0])


# --- uang asli dan simulasi yang lain tidak berubah ---
def steady(e, p=.96):
    for b in e.brains.values():
        b.predict = lambda x: (p, 0)
    return e


def everything(e):
    """Semua yang dihasilkan bot, kecuali simulasi martingale."""
    out = {t: [tuple(r)[t == "trades":] for r in e.db.q(
        f"SELECT * FROM {t} ORDER BY ts, ticker" if t != "markets" else
        "SELECT * FROM markets ORDER BY ticker")]
        for t in ("trades", "signals", "samples", "markets")}
    kv = {r["k"]: json.loads(r["v"]) for r in e.db.q("SELECT * FROM kv")}
    kv.pop("martingale", None)
    kv["view"].pop("martingale")
    kv["view"].pop("pnl")
    stats = {**e.summary(clock[0])}
    stats.pop("martingale")
    # Nomor order acak; jam menyala tidak ikut dibandingkan.
    return out, kv, stats, e.api.orders, e.brain, sorted(e.waiting), sorted(
        e.traded), e.looked, e.cash


@pytest.mark.parametrize("kw", [{**YAKIN, "mode": "live"}, {"mode": "live"}, {
    "mode": "paper", "trial_usd": 0, "trial_five": 0}])
def test_nothing_else_changes(lima, loose, kw):  # noqa: F811
    """Dengan dan tanpa martingale: order, saldo, batas rugi, otak sama."""
    seen = []
    for on in (0, 1):
        clock[0] = T0 + 1
        e = steady(lima(martingale=on, **kw))
        fresh(e)
        e.db.q("DELETE FROM flips")
        e = steady(lima(martingale=on, **kw))
        for k, result in enumerate(("yes", "no", "yes")):
            e.api.win = result
            for a, n in ((0, 8), (57, 8), (176, 70), (750, 35)):
                play(e, T0 + 900 * k + a, n)
        play(e, T0 + 2700, 8)
        e.publish(clock[0])
        seen.append(everything(e))
        assert len(deals(e)) == 3 * on
    assert seen[0] == seen[1]
    bought = {t.split("-")[0] for t, *_ in seen[0][3]}  # bukan BTC 15 menit
    assert bought == ({ETH, FIVE} if kw.get("trial_bet") else
                      {FIVE} if kw["mode"] == "live" else set())
    assert {r[2] for r in seen[0][0]["trades"]} == (
        {"paper", "live"} if kw["mode"] == "live" else {"paper"})


def test_never_blocks_a_real_purchase_after_a_restart(lima, loose):  # noqa: F811
    """Ronde BTC-nya sama dengan ronde ETH yang dibeli mode yakin."""
    e = steady(lima(**YAKIN))
    play(e, T0 + 176, 70)
    assert [d[0] for d in deals(e)] == [f"{BTC}-1"]
    e = steady(lima(**YAKIN))
    assert e.traded == {f"{FIVE}-1"} and e.used == {(True, T0 + 300)}
    play(e, T0 + 750, 35)
    assert f"{ETH}-1" in tickers(e) and f"{BTC}-1" not in tickers(e)
    assert e.db.open_risk("live") == pytest.approx(sum(
        n * .93 + fee(.93, n) for _, _, n, _ in e.api.orders))


def test_a_fault_here_never_stops_the_bot(lima, monkeypatch, caplog):  # noqa: F811
    e = steady(lima(**YAKIN))
    monkeypatch.setattr(Martingale, "plan", lambda *a: 1 / 0)
    play(e, T0 + 57, 8)
    assert e.martingale is False and caplog.text.count("berhenti") == 1
    play(e, T0 + 750, 35)
    assert f"{ETH}-1" in tickers(e)
    e.publish(clock[0])
    assert e.stats["martingale"] is None and json.loads(e.snap)["rows"]


def test_it_cannot_reach_kalshi():
    """Tidak ada jalan dari modul ini ke order, saldo asli, atau jaringan."""
    code = Path(mg.__file__).read_text()
    assert re.findall(r"^(?:from|import) .*", code, re.M) == [
        "import math", "from .learner import Score"]
    assert not re.search(r"\b(trades|api|cash\[|cfg)\b", code)


# --- tampilan ---
def test_website_gets_it_and_the_terminal_a_short_version(game):
    e = game()
    rounds(e, 0, "no", "yes")
    play(e, T0 + 1800 + 176, 70)
    turn(e, 2100, BROKEN)
    for _ in range(2):
        e.publish(clock[0])
        clock[0] += 2
    v = json.loads(e.snap)["stats"]["martingale"]
    assert v == json.loads(json.dumps({
        **e.martingale.view, "today": -9.97, "firm": [f"{BTC}-3", None, None]}))
    assert [(d["side"], d["flip"], d["result"], d["pnl"]) for d in v["last"]] == [
        ("yes", False, "yes", .51), ("yes", False, "no", -10.49)]
    o = v["now"]["open"]
    assert (o["ticker"], o["close"], o["side"], o["locked"]) == (
        f"{BTC}-3", T0 + 2700, "yes", True)
    assert [(d["side"], d["count"], d["price"]) for d in o["deals"]] == [
        ("yes", 11, .95), ("no", 11, .55)]
    assert o["have"] == {"yes": 11, "no": 11}  # posisi aktif
    assert e.db.get("view")["martingale"] == v["now"]
    assert v["now"]["rule"] == {
        "low": LOW, "top": TOP, "early": EARLY, "late": LATE, "firm": FIRM,
        "held": HELD, "goal": .5, "flip": BREAK, "last": LAST, "least": 10.49,
        "worst": 17.5}
    assert tuple(v["past"]) == past(.5, 100) in PAST
    assert "/martingale.js" in web.FILES
    text = ui.render(e.cfg, e.db, clock[0])
    assert "MARTINGALE BTC · UANG MAINAN" in text and "SALDO $90.03" in text
    assert f"22 kontrak · modal ${o['cost']:.2f}" in text
    live = 11 - o["cost"]  # tiap pasang bernilai $1
    assert json.loads(e.snap)["pnl"] == pytest.approx(live, abs=.0051)
    assert f"PNL LIVE\x1b[0m {ui.usd(round(live, 2))} " in text and (
        "hari ini" not in text[text.index("MARTINGALE"):])
    view = e.db.get("view")
    e.db.put("view", {**view, "ts": clock[0] - 60})
    assert "MARTINGALE" not in ui.render(e.cfg, e.db, clock[0])  # bot mati
    old = {**v["now"], "rule": {"top": .52, "early": 840, "late": 300,
                                "flip": .8, "most": .85, "last": 30,
                                "least": 6.38, "worst": 9.38}}
    e.db.put("view", {**view, "martingale": old})  # dari bot versi lama
    assert "MARTINGALE" not in ui.render(e.cfg, e.db, clock[0])


def test_website_knows_since_when_a_side_is_strong(game):
    """Supaya syaratnya bisa dihitung mundur di halaman, tanpa menunggu."""
    e = game(EVEN)

    def firm():
        e.stats = {}
        e.publish(clock[0])
        return json.loads(e.snap)["stats"]["martingale"]["firm"]
    play(e, T0 + 100, 5)
    assert firm() == [f"{BTC}-1", None, None]
    turn(e, 105, STRONG, 30)
    assert firm() == [f"{BTC}-1", T0 + 105, None]
    clock[0] += GAP + 1  # harganya berhenti terbaca
    assert firm() == [f"{BTC}-1", None, None]
    turn(e, 145, Book([(.05, 99)], [(.96, 99)]), 30)
    assert firm() == [f"{BTC}-1", None, T0 + 145]


def test_page_and_readme_tell_the_same_rule():
    """Angka di tulisan tetap sama dengan aturan yang dipakai bot."""
    text = " ".join((config.BASE / "README.md").read_text().split())
    part = text[text.index("### Martingale BTC"):text.index("## Uang asli")]

    def left(t):
        return f"sisa {t // 60}:{t % 60:02d}"
    for words in (f"{LOW * 100:.0f} sampai {TOP * 100:.0f} sen",
                  f"{left(EARLY)} sampai {left(LATE)[5:]}",
                  f"{FIRM * 100:.0f} sen ke atas selama {HELD} detik",
                  f"{BREAK * 100:.0f} sen atau kurang selama {CALM} detik",
                  left(LAST), f"paling mahal {MOST * 100:.0f} sen"):
        assert words in part, words


def test_page_and_readme_show_the_same_results():
    """Hasil uji di README sama dengan yang dikirim bot ke website."""
    text = (config.BASE / "README.md").read_text()
    text = text[text.index("### Martingale BTC"):text.index("## Uang asli")]
    page = (Path(web.__file__).parent / "static/index.html").read_text()
    flat = " ".join(text.split())
    for words in (mg.TRIED + " ronde BTC asli", mg.SPAN):
        assert words in flat and words in page

    def money(v):
        return ("−" if v < 0 else "+") + f"${abs(v)}"
    assert len(PAST) == len({r[:2] for r in PAST})
    for target, start, win, plus, minus, broke, middle in PAST:
        assert win <= 100 and plus > 0 > minus and 0 <= broke <= 100
        cells = (f"${target:g}".replace(".", ","), f"${start}", str(win),
                 money(plus), money(minus), money(plus + minus), str(broke),
                 money(middle))
        assert f"| {' | '.join(cells)} |\n" in text
        assert past(target, start) == past(target + .01, start + 1) == (
            target, start, win, plus, minus, broke, middle)


def test_only_the_last_twelve_rounds_are_sent():
    t = Table()
    for _ in range(40):
        t.bought()
        t.end("yes")
    assert [d["ts"] for d in t.g.view["last"]] == [
        900 * i + 250 for i in range(40, 28, -1)]
    assert t.g.view["now"]["n"] == 40


def test_terminal_says_what_is_going_on():
    def lines():
        return [re.sub("\x1b\\[[0-9;]*m", "", x).strip()
                for x in ui.martingale(t.g.view["now"])]
    t = Table(start=40.0)
    assert lines() == ["SALDO $40.00 dari $40",
                       "beli arah kuat 95¢–97¢, mulai $10.49",
                       "0 ronde · untung — · habis 0×"]
    t.bought()
    assert lines()[1:] == ["POSISI 11 kontrak · modal $10.49",
                           "UP   11 kontrak: +$0.51 kalau benar",
                           "DOWN 0 kontrak: -$10.49 kalau benar",
                           "flip: 11 DOWN kalau UP ≤50¢ (-$5.95)",
                           "0 ronde · untung — · habis 0×"]
    t.fall(600, .60)
    assert lines()[1:] == ["POSISI 22 kontrak · modal $17.27",
                           "UP   11 kontrak: -$6.27 kalau benar",
                           "DOWN 11 kontrak: -$6.27 kalau benar",
                           "0 ronde · untung — · habis 0×"]
    t.end("no")
    t.bought(side="no")
    assert lines()[4] == "flip: 11 UP kalau DOWN ≤50¢ (-$5.95)"
    t.end("no")
    assert lines()[::2] == ["SALDO $34.24 dari $40",
                            "2 ronde · untung 50% · habis 0×"]
    for _ in range(3):
        t.bought()
        t.end("no")
    assert lines()[:2] == ["SALDO $2.78 dari $40",
                           "sisa kurang: mulai lagi dari awal"]
    t.bought()
    assert lines()[::5] == ["SALDO $40.00 dari $40",
                            "5 ronde · untung 20% · habis 1×"]
    t = Table(start=5.0)  # terlalu kecil untuk satu ronde pun
    assert lines()[1] == "saldo terlalu kecil: perlu $10.49"


@pytest.mark.parametrize("cols", [44, 120])
def test_terminal_lines_fit(game, cols):
    e = game()
    play(e, n=2)
    for _ in range(2):
        e.publish(clock[0])
        clock[0] += 2
    view = e.db.get("view")
    rule = view["martingale"]["rule"]
    big = {"cost": 6424.57, "up": 1234.56, "down": -4321.09, "locked": False,
           "have": {"yes": 12345, "no": 54321}, "deals": [0] * 14}
    for o, live, rows, ahead in (
            (None, None, 3, [[None, 12345, 6424.57, 1.5, True]]),
            (None, None, 3, [[None, 12345, 6424.57, 1.5, False]]),
            (big, None, 6, [["yes", 1234, 1., -1234.56, True]]),
            (big, -12345.67, 7, [["yes", 1234, 1., -1234.56, True]]),
            ({**big, "down": 1234.56, "locked": True}, 1234.56, 6, [])):
        e.db.put("view", {**view, "pnl": live, "martingale": {
            "start": 10000., "target": 1., "balance": 123456.78, "empty": 88,
            "n": 35040, "win": 21000, "open": o, "next": ahead,
            "rule": {**rule, "least": 1234.56}}})
        lines = ui.render(e.cfg, e.db, clock[0], cols).split("\n")
        assert {ui.width(x) for x in lines} == {44 if cols == 44 else 87}
        mine = [i for i, x in enumerate(lines) if "MARTINGALE" in x]
        assert len(mine) == 1 and "OTAK BOT" in lines[mine[0] + rows + 1]


def test_setting_in_the_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MODE=paper\n")
    assert config.load(env).martingale == .5
    env.write_text("MODE=paper\nMARTINGALE=0.5\nMARTINGALE=0\n")
    assert config.load(env).martingale == 0
    env.write_text("MODE=paper\nMARTINGALE=1.5\n")
    assert config.load(env).martingale == 1.5
    example = (config.BASE / ".env.example").read_text()
    assert re.search(r"^MARTINGALE=0\.5$", example, re.M)
