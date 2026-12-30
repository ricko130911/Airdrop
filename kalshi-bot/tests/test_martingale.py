"""Simulasi martingale: uang mainan, terpisah total dari uang asli."""
import json
import math
import random
import re
from pathlib import Path

import pytest

from kbot import config, martingale as mg, strategy as st, ui, web
from kbot.kalshi import Book, Market, fee
from kbot.martingale import FLIP, LAST, LATE, MOST, TOP, Martingale, gain, take
from kbot.store import Store
from test_bot import T0, clock, make, play  # noqa: F401
from test_lima import BTC, ETH, FIVE, fresh, lima, tickers  # noqa: F401

RATE = .07
EVEN = Book([(.51, 1000)], [(.50, 1000)])
DEAR = Book([(.57, 1000)], [(.44, 1000)])
YAKIN = {"trial_usd": 40, "trial_bet": 10., "trial_sure": st.OFTEN,
         "trial_now": 1, "trial_five": 10.}
OTHER = {"yes": "no", "no": "yes"}
BACK = round(1.01 - FLIP, 2)  # harga UP waktu DOWN tepat di batas berbalik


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
    for price in (.3, .45, .51, .6, .77):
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

    def see(self, up, left=700, down=None, p=None, depth=1e9):
        """Bot melihat harga ini di sisa `left`. -> (arah, jumlah) kalau beli"""
        down = round(1.01 - up, 3) if down is None else down
        deal = self.g.plan(up - .005 if p is None else p,
                           Book([(up, depth)], [(down, depth)]), left)
        if deal:
            self.g.buy(self.m, self.m.close_ts - left, deal)
            self.same()
            return deal[1:3]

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


def test_first_purchase_is_the_side_the_bot_prefers_when_not_dear():
    for p, up, down, want in (
            (.5, TOP, .49, ("yes", 2)), (.499, TOP, .49, ("no", 2)),
            (.9, TOP, .30, ("yes", 2)), (.6, .45, .56, ("yes", 1)),
            # Sisi satunya murah, tapi bukan itu yang dijagokan bot.
            (.6, TOP + .001, .30, None), (.4, .30, TOP + .01, None)):
        assert Table().see(up, 700, down, p) == want


def test_first_purchase_has_its_own_window():
    for left, buys in ((900, 0), (840.1, 0), (840, 1), (300, 1), (299.9, 0)):
        assert bool(Table().see(.51, left)) == buys


def test_flips_back_and_forth_inside_one_round():
    t = Table()
    assert t.see(.51) == ("yes", 2)
    cost, have = 2 * unit(.51), {"yes": 2, "no": 0}
    for side, left in (("no", 600), ("yes", 500), ("no", 400), ("yes", 290),
                       ("no", LAST)):
        # Belum berbalik: tidak membeli apa pun, juga di arah yang sudah punya.
        for up in (.50, .45, .55, .52):
            assert t.see(up, left + 1) is None
        up = FLIP if side == "yes" else BACK
        got = t.see(up, left)
        n = got[1]
        assert got[0] == side
        cost += n * unit(FLIP)
        have[side] += n
        # Cukup untuk menutup semuanya, dan satu lebih sedikit tidak cukup.
        assert have[side] - cost >= .5 - 1e-9 > (
            have[side] - cost - 1 + unit(FLIP))
        assert t.see(up, left) is None  # arah yang sama tidak ditambah
    o = t.g.open
    assert [d["side"] for d in o["deals"]] == ["yes", "no"] * 3
    assert (o["up"], o["down"]) == (round(have["yes"] - cost, 2),
                                    round(have["no"] - cost, 2))
    assert t.end("no") == pytest.approx(100 + have["no"] - cost)
    assert t.last == {"ts": 900 + 200, "buys": 6, "result": "no",
                      "pnl": round(have["no"] - cost, 2)}
    assert t.g.view["longest"] == 6 and t.see(.51) == ("yes", 2)


def test_flip_waits_for_a_real_turn_but_not_a_dear_price():
    for price, buys in ((FLIP - .01, 0), (FLIP, 1), (MOST, 1), (MOST + .01, 0)):
        t = Table()
        t.see(.51)
        assert bool(t.see(round(1.01 - price, 2), 600, price)) == buys
    for left, buys in ((LAST, 1), (LAST - .1, 0)):
        t = Table()
        t.see(.51)
        assert bool(t.see(BACK, left, FLIP)) == buys


def test_flip_uses_only_sellers_that_are_not_dear():
    t = Table()
    t.see(.51)
    need = math.ceil((.5 + 2 * unit(.51)) / (1 - unit(FLIP)))

    def plan(*asks):
        return t.g.plan(.4, Book([(BACK, 9)], list(asks)), 600)
    assert plan((FLIP, need - .1), (MOST + .01, 1e9)) is None is plan()
    got = plan((FLIP, need - 1), (FLIP + .05, 99), (MOST + .01, 1e9))
    assert got[1:3] == ("no", need) and got[4] == pytest.approx(
        (need - 1) * unit(FLIP) + unit(FLIP + .05))
    assert len(t.g.deals) == 1  # menimbang saja tidak membeli


def test_profit_is_locked_as_soon_as_the_other_side_is_cheap():
    t = Table()
    t.see(.51)  # 2 kontrak: untung $0,95. Dikunci kalau sisanya >= $0,50.
    top = max(c / 100 for c in range(1, 50)
              if 2 - 2 * unit(.51) - 2 * unit(c / 100) >= .5)
    assert t.see(round(1 - top, 2), 600, round(top + .01, 2)) is None
    # Berlaku sampai detik terakhir, juga sesudah batas berbalik.
    assert t.see(round(1.01 - top, 2), 5, top) == ("no", 2)
    o = t.g.open
    assert o["locked"] and o["up"] == o["down"] >= .5
    for up in (.05, .30, .45, .60, .97):  # sudah pasti: tidak membeli lagi
        assert t.see(up, 400) is None
    assert t.g.view["now"]["next"] == []
    t.end("no")
    assert t.last["pnl"] == o["up"] and t.last["buys"] == 2


def test_lock_after_a_flip_buys_only_the_difference():
    t = Table()
    t.see(.51)
    side, n = t.see(BACK, 600)
    cost = 2 * unit(.51) + n * unit(FLIP)
    assert t.see(.05, 100) == ("yes", n - 2) if (
        n - cost - (n - 2) * unit(.05) >= .5) else True
    assert t.see(.01, 100) in (None, ("yes", n - 2))
    o = t.g.open
    assert o["locked"] and min(o["up"], o["down"]) >= .5
    # Penjualnya kurang: belum dikunci.
    t = Table()
    t.see(.51)
    assert t.see(.96, 100, .05, depth=1.9) is None
    assert t.see(.96, 100, .05, depth=2) == ("no", 2)
    # Dari beberapa penjual sekaligus, dan walau UP sudah tidak ada yang jual.
    t = Table()
    t.see(.51)
    got = t.g.plan(None, Book([], [(.02, 1), (.03, 9)]), 3)
    assert got[1:4] == ("no", 2, .025)


def test_without_enough_balance_the_round_is_left_alone():
    """Rugi terburuk satu ronde tidak pernah lebih besar dari saldonya."""
    t = Table(start=5.0)
    seen = [t.see(.51)]
    for left in range(690, 100, -10):
        seen.append(t.see(BACK if len(seen) % 2 else FLIP, left))
        o = t.g.open
        assert min(o["up"], o["down"]) >= -5
        if not seen[-1]:
            break
    assert seen == [("yes", 2), ("no", 5), None]
    assert not t.g.view["now"]["next"][0][4]
    before = t.g.view["now"]["open"]
    worst = min(before["up"], before["down"])
    # Yang murah masih boleh dibeli untuk mengunci untungnya.
    lose = "no" if before["down"] == worst else "yes"
    t.end(lose)
    assert t.last["pnl"] == worst == t.g.view["worst"]
    assert t.g.balance == pytest.approx(5 + worst, abs=.006) and t.g.balance > 0


def test_empty_balance_starts_a_new_attempt():
    t = Table(start=1.5)
    t.see(.51)
    assert t.end("no") == pytest.approx(1.5 - 2 * unit(.51))
    now = t.g.view["now"]
    assert now["next"] == [[None, 2, 1.07, .93, False]] and now["empty"] == 0
    assert t.see(.51) == ("yes", 2) and t.g.balance == 1.5
    v = t.g.view
    assert v["now"]["empty"] == 1 and [n for _, n in v["runs"]] == [1, 0]
    assert v["score"]["n"] == 0 and v["now"]["n"] == 1
    t.end("yes")
    assert t.g.balance == pytest.approx(3.5 - 2 * unit(.51))
    assert t.g.view["total"] == round(2 - 4 * unit(.51), 2)


def test_never_spends_more_than_a_fresh_balance():
    t = Table(start=1.0)
    assert t.see(.51) is None  # butuh 2 kontrak: $1,05
    assert t.see(.45, p=.6) == ("yes", 1)  # di 45 sen cukup 1: $0,47
    assert t.end("no") == pytest.approx(1 - unit(.45))
    assert t.see(.45, p=.6) == ("yes", 1) and t.end("no") < .1
    assert t.see(.51) is None and len(t.g.runs) == 1
    assert t.see(.45, p=.6) == ("yes", 1) and len(t.g.runs) == 2
    assert t.end("yes") == pytest.approx(2 - unit(.45))
    assert t.see(.51) == ("yes", 2)  # terbayar dari untungnya


def test_a_purchase_in_the_very_first_second_counts():
    t = Table()
    g = Martingale(t.db, 100.0, .5, RATE, 1000)
    g.buy(t.m, 1000, g.plan(.6, EVEN, 800))
    assert Martingale(t.db, 100.0, .5, RATE, 1001).view == g.view
    assert g.open["deals"][0]["ts"] == 1000


def by_hand(prices, cash, start, target):
    """Satu ronde, dihitung dengan cara lain. prices: [(sisa, UP, DOWN)]"""
    def cost(n, q):
        return n * (q + .07 * q * (1 - q))
    own, paid, seen, last = {"yes": 0, "no": 0}, 0.0, [], None
    for left, up, down in prices:
        ask = {"yes": up, "no": down}
        if last is None:
            side = "yes" if up > down else "no"
            if not 300 <= left <= 840 or ask[side] > .52:
                continue
            n = 1
            while n - cost(n, ask[side]) < target - 1e-9:
                n += 1
            if cost(n, ask[side]) > cash:
                cash = start
            if cost(n, ask[side]) > cash:
                continue
        else:
            side, q = OTHER[last], ask[OTHER[last]]
            if own[side] - paid >= target - 1e-6:
                continue
            n = own[last] - own[side]
            if own[last] - paid - cost(n, q) < target - 1e-6:
                if left < LAST or not FLIP <= q <= MOST:
                    continue
                n = 1
                while own[side] + n - paid - cost(n, q) < target - 1e-9:
                    n += 1
                if paid + cost(n, q) - own[last] > cash:
                    continue
        own[side] += n
        paid += cost(n, ask[side])
        seen.append((side, n))
        last = side
    return cash, seen, {s: own[s] - paid for s in own}


@pytest.mark.parametrize("start,target", [(100., .5), (12., 1.), (4., 1.5)])
def test_matches_a_separate_calculation(start, target):
    r, t = random.Random(start), Table(start, target)
    cash, most, broke, lost, runs, pnl = start, 0, 0, 0, [0], [0]
    for _ in range(400):
        z, prices = 0.0, []
        for left in range(890, 0, -10):
            z += r.gauss(0, .16)
            mid = .5 + .49 * math.tanh(z)
            up = min(.99, max(.01, math.ceil(mid * 100) / 100))
            prices.append((left, up, round(1.01 - up, 2)))
        have, seen, net = by_hand(prices, cash, start, target)
        if have > cash:
            broke, runs = broke + 1, runs + [0]
        got = [t.see(up, left, down, .6 if up > down else .4)
               for left, up, down in prices]
        assert [x for x in got if x] == seen
        y = "yes" if z > 0 else "no"
        t.end(y)
        cash = have + net[y] if seen else cash
        runs[-1] += bool(seen)
        pnl += [net[y]] if seen else []
        assert t.g.balance == pytest.approx(cash, abs=1e-6) and cash >= 0
        most, lost = max(most, len(seen)), lost + (net[y] < 0 and bool(seen))
        if seen and net[y] > 0:
            assert net[y] >= target - 1e-6
    v = t.g.view
    assert v["longest"] == most > 3 and v["now"]["empty"] == broke
    assert v["now"]["n"] - v["now"]["win"] == lost > 5
    assert (broke > 6) == (start < 100)
    assert [n for _, n in v["runs"]] == runs[-6:]
    assert (v["worst"], v["total"]) == (round(min(pnl), 2), round(sum(pnl), 2))
    # Grafiknya: saldo percobaan yang sekarang.
    assert v["score"]["n"] == runs[-1] and v["score"]["total"] == (
        pytest.approx(cash - start, abs=1e-3))


def test_the_path_ahead_agrees_with_what_is_really_bought():
    t = Table(start=30.0)
    ahead = t.g.view["now"]["next"]
    assert [x[0] for x in ahead] == [None] * len(ahead)
    assert [x[4] for x in ahead] == [True] * (len(ahead) - 1) + [False]
    assert ahead[0][1:4] == [2, 1.07, .93]
    left, done = 700, []
    for i, (_, n, cost, won, enough) in enumerate(ahead):
        up = TOP if not i else BACK if i % 2 else FLIP
        got = t.see(up, left - i)
        assert bool(got) == enough
        if not got:
            break
        done.append(got)
        d, o = t.g.open["deals"][-1], t.g.open
        assert (got, round(d["cost"], 2)) == (
            (["yes", "no"][i % 2], n), pytest.approx(cost, abs=.0101))
        assert o["down" if i % 2 else "up"] == pytest.approx(won, abs=.0101)
        rest = t.g.view["now"]["next"]
        assert [x[1:3] for x in rest] == [x[1:3] for x in ahead[i + 1:]]
        assert [x[0] for x in rest] == [
            ["yes", "no"][(i + 1 + k) % 2] for k in range(len(rest))]
    assert len(done) == len(ahead) - 1 >= 4


# --- di dalam mesin ---
def rounds(e, first, *results):
    """Awal beberapa ronde 15 menit, dan hasilnya."""
    for k, result in enumerate(results, first):
        play(e, T0 + 900 * k + 57, 8)
        e.api.win = result
        play(e, T0 + 900 * k + 900, 8)


def deals(e):
    return [(r["ticker"], r["n"], r["side"], r["count"]) for r in
            e.db.q("SELECT * FROM flips ORDER BY ts")]


def turn(e, at, up, n=3):
    """Harga UP jadi `up` di detik ke-`at` ronde pertama."""
    e.api.book = Book([(up, 1000)], [(round(1.01 - up, 2), 1000)])
    play(e, T0 + at, n)


def steady(e, p=.6):
    for b in e.brains.values():
        b.predict = lambda x: (p, 0)
    return e


@pytest.fixture
def game(lima):  # noqa: F811
    def f(book=EVEN, p=.6, **kw):
        return steady(lima(book, **{"only": "BTC", "mode": "paper",
                                    "trial_usd": 0, "trial_five": 0, **kw}), p)
    return f


@pytest.fixture
def loose(monkeypatch):
    """Tanpa batas harga, supaya ikut membeli di buku yang hampir pasti."""
    monkeypatch.setattr(mg, "TOP", .99)


def test_first_purchase_comes_a_minute_after_the_round_opens(game):
    e = game()
    play(e, T0 + 1, 59)
    assert deals(e) == [] and e.martingale.open is None
    play(e, T0 + 60, 240)
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 2)]
    assert e.db.one("SELECT ts FROM flips") == T0 + 60
    assert e.waiting.count(f"{BTC}-1") == 1


def test_flips_in_the_same_round_and_starts_small_in_the_next(game):
    e = game()
    play(e, T0 + 57, 8)
    turn(e, 200, BACK)
    turn(e, 201 + 3, BACK, 60)  # tetap di situ: tidak dibeli lagi
    turn(e, 300, .50)
    turn(e, 310, FLIP)
    turn(e, 899 - LAST, BACK, 1)
    turn(e, 901 - LAST, FLIP, 20)  # terlambat
    got = deals(e)
    assert [x[:3] for x in got] == [(f"{BTC}-1", i + 1, s) for i, s in
                                    enumerate(("yes", "no", "yes", "no"))]
    assert e.db.q("SELECT ts FROM flips ORDER BY n")[1]["ts"] == T0 + 200
    up, down = (sum(x[3] for x in got if x[2] == s) for s in ("yes", "no"))
    cost = 2 * unit(.51) + (up - 2 + down) * unit(FLIP)
    e.api.win = "no"
    play(e, T0 + 900, 8)
    now = e.martingale.view["now"]
    assert now["balance"] == round(100 + down - cost, 2) >= 100.5
    assert (now["n"], now["win"], now["open"]) == (1, 1, None)
    e.api.book = EVEN
    rounds(e, 1, "no", "yes")  # yang salah tidak dibawa ke ronde berikutnya
    assert deals(e)[4:] == [(f"{BTC}-2", 1, "yes", 2), (f"{BTC}-3", 1, "yes", 2)]
    assert e.api.orders == []  # tidak pernah menjadi order


def test_buys_at_the_price_being_asked(game):
    e = game(Book([(.56, 1000)], [(.45, 1), (.47, 1000)]), p=.4)
    play(e, T0 + 57, 8)
    e.martingale.target = 5
    a = e.db.q("SELECT * FROM flips")[0]
    assert (a["side"], a["count"], a["price"], a["cost"]) == (
        "no", 1, .45, pytest.approx(unit(.45)))
    e.api.book = Book([(FLIP, 3), (.62, 1000)], [(.42, 1000)])
    play(e, T0 + 100, 2)
    b = e.db.q("SELECT * FROM flips ORDER BY n")[1]
    n = b["count"]
    assert b["cost"] == pytest.approx(3 * unit(FLIP) + (n - 3) * unit(.62))
    assert b["price"] == pytest.approx((3 * FLIP + (n - 3) * .62) / n)
    assert n - b["cost"] - unit(.45) >= 5


def test_waits_inside_the_round_until_the_price_is_low(game):
    e = game(DEAR, max_left=300)
    play(e, T0 + 57, 243)
    assert deals(e) == [] and e.martingale.open is None
    # Selama menunggu tidak ada yang ditulis ke database.
    assert f"{BTC}-1" not in e.waiting and not e.db.q(
        "SELECT * FROM markets WHERE ticker=?", f"{BTC}-1")
    turn(e, 300, .53)
    assert deals(e) == []
    turn(e, 305, .52)
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 2)]
    r = e.db.q("SELECT * FROM flips")[0]
    assert (r["ts"], r["price"]) == (T0 + 305, .52)


def test_an_expensive_round_is_skipped(game):
    e = game(DEAR)
    play(e, T0 + 57, 5)
    play(e, T0 + 598, 4)  # sampai sisa 5:00 dan sesudahnya
    e.api.book = EVEN
    play(e, T0 + 602, 60)  # sudah murah, tapi terlambat
    e.api.win = "no"
    play(e, T0 + 900, 8)
    assert deals(e) == [] and e.martingale.open is None
    rounds(e, 1, "yes")
    assert deals(e) == [(f"{BTC}-2", 1, "yes", 2)]


def test_waits_for_the_result_of_the_round_before(game):
    e = game()
    play(e, T0 + 57, 8)
    e.api.win = ""  # Kalshi terlambat mengumumkan
    play(e, T0 + 900 + 50, 100)
    assert len(deals(e)) == 1 and e.martingale.open["ticker"] == f"{BTC}-1"
    e.api.win = "no"
    play(e, T0 + 900 + 595, 6)  # masih sempat: sisa 5:00 belum lewat
    assert deals(e)[1:] == [(f"{BTC}-2", 1, "yes", 2)]
    assert e.martingale.view["last"][0]["ts"] == T0 + 60


@pytest.mark.parametrize("held", [0, 1])
@pytest.mark.parametrize("spoil", ["tua", "lebar", "kosong", "tebakan"])
def test_unclear_data_is_not_used(game, spoil, held):
    e = game()
    good, fetch = EVEN, e.do_books
    play(e, T0 + 55, 8 if held else 4)
    if held:  # sudah punya UP, dan sekarang seharusnya berbalik
        e.api.book = good = Book([(BACK, 1000)], [(FLIP, 1000)])
    if spoil == "tua":  # harga dua detik yang lalu
        e.do_books = lambda: e.books.update({f"{BTC}-1": (clock[0] - 2, good)})
    elif spoil == "tebakan":
        e.assets[BTC].spot = lambda now: None
    elif spoil == "lebar":
        e.api.book = Book([(FLIP - .1, 9)], [(FLIP + .02, 9)])
    else:
        e.api.book = Book([], [(FLIP, 9)]) if held else Book([(.51, 9)], [])
    play(e, T0 + 70, 10)
    # Tebakan bot hanya perlu untuk memilih arah pertama; berbalik cukup dengan
    # harga di order book.
    assert len(deals(e)) == held + (held and spoil == "tebakan")
    assert e.martingale is not False
    if spoil != "tebakan":  # begitu jelas lagi, langsung membeli
        e.api.book, e.do_books = good, fetch
        play(e, T0 + 80, 3)
        assert len(deals(e)) == held + 1


def test_works_when_the_bot_itself_starts_later(game):
    """MAX_LEFT kecil: mesin baru mencatat pasarnya di tengah ronde."""
    e = game(max_left=300)
    play(e, T0 + 57, 8)
    assert len(deals(e)) == 1 and e.martingale.open
    assert not e.db.q("SELECT * FROM samples WHERE ticker=?", f"{BTC}-1")
    e.api.win = "yes"
    play(e, T0 + 900, 8)
    assert e.martingale.view["now"]["win"] == 1


def test_restart_continues_the_same_round(game):
    e = game()
    rounds(e, 0, "no", "yes")
    play(e, T0 + 1857, 8)
    e.api.book = Book([(BACK, 1000)], [(FLIP, 1000)])
    play(e, T0 + 1900, 3)
    before = json.loads(json.dumps(e.martingale.view))
    e = game(Book([(BACK, 1000)], [(FLIP, 1000)]))
    play(e, T0 + 1910, 30)
    assert e.martingale.view == before
    assert len(deals(e)) == 4 and e.waiting.count(f"{BTC}-3") == 1
    e.api.book = Book([(FLIP, 1000)], [(BACK, 1000)])
    play(e, T0 + 1950, 3)  # berbalik lagi sesudah dinyalakan ulang
    assert [x[1:3] for x in deals(e)[2:]] == [(1, "yes"), (2, "no"), (3, "yes")]
    e.api.win = "yes"
    play(e, T0 + 2700, 8)
    assert e.martingale.view["now"]["win"] == 2 and not e.martingale.open


def test_result_from_a_long_break_is_still_fetched(game):
    e = game()
    play(e, T0 + 57, 8)
    clock[0] = T0 + 5 * 86400 + 700  # lima hari mati, di akhir ronde
    e = game()
    assert f"{BTC}-1" not in e.waiting  # daftar biasa hanya tiga hari
    e.api.win = "no"
    play(e, T0 + 5 * 86400 + 700, 8)
    assert e.martingale.open is None
    assert e.martingale.view["now"]["n"] == 1
    rounds(e, 481, "yes")
    assert deals(e)[1:] == [(f"{BTC}-482", 1, "yes", 2)]


def test_market_without_a_result_is_refunded_after_a_day(game):
    e = game()
    rounds(e, 0, "no")
    play(e, T0 + 957, 8)
    e.api.book = Book([(BACK, 1000)], [(FLIP, 1000)])
    play(e, T0 + 1000, 3)
    e.api.win, e.api.book = "", EVEN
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
    assert deals(e)[1:] == [(f"{BTC}-{k + 1}", 1, "yes", 2)]


def test_refund_does_not_wait_for_a_new_round(game):
    """Juga kalau Kalshi berhenti membuka ronde BTC 15 menit."""
    e = game()
    play(e, T0 + 57, 8)
    assert e.martingale.open
    e.api.win, e.open_markets = "", lambda now: []
    play(e, T0 + 900 + 86395, 5)
    assert e.martingale.open
    play(e, T0 + 900 + 86401, 5)
    assert not e.martingale.open and not deals(e)


def test_new_settings_start_over_even_inside_a_round(game, caplog):
    e = game()
    rounds(e, 0, "no")
    play(e, T0 + 957, 8)
    e.api.book = Book([(BACK, 1000)], [(FLIP, 1000)])
    play(e, T0 + 1000, 3)
    assert [x[1] for x in deals(e)] == [1, 1, 2]
    e = game(martingale=2.0)
    play(e, T0 + 1010, 5)
    assert e.martingale.open["deals"][0]["count"] == 5
    assert len(e.martingale.open["deals"]) == 1  # yang lama tidak ikut
    now = e.martingale.view["now"]
    assert (now["n"], now["balance"], now["target"]) == (0, 100, 2)
    e.api.book = Book([(BACK, 1000)], [(FLIP, 1000)])
    play(e, T0 + 1100, 3)
    assert [d["side"] for d in e.martingale.open["deals"]] == ["yes", "no"]
    kept = Martingale(e.db, 100, 2.0, RATE, clock[0])
    assert kept.view == e.martingale.view  # dan tercatat
    e.api.win = "no"
    play(e, T0 + 1800, 8)
    assert "martingale" not in caplog.text and e.martingale.view["now"]["win"] == 1
    e = game(martingale=2.0, paper_balance=50)
    play(e, T0 + 2770, 3)
    assert e.martingale.view["now"]["balance"] == 50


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
def everything(e):
    """Semua yang dihasilkan bot, kecuali simulasi martingale."""
    out = {t: [tuple(r)[t == "trades":] for r in e.db.q(
        f"SELECT * FROM {t} ORDER BY ts, ticker" if t != "markets" else
        "SELECT * FROM markets ORDER BY ticker")]
        for t in ("trades", "signals", "samples", "markets")}
    kv = {r["k"]: json.loads(r["v"]) for r in e.db.q("SELECT * FROM kv")}
    kv.pop("martingale", None)
    kv["view"].pop("martingale")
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
        e = steady(lima(martingale=on, **kw), .96)
        fresh(e)
        e.db.q("DELETE FROM flips")
        e = steady(lima(martingale=on, **kw), .96)
        for k, result in enumerate(("yes", "no", "yes")):
            e.api.win = result
            for a, n in ((0, 8), (57, 8), (165, 20), (750, 35)):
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
    e = steady(lima(**YAKIN), .96)
    play(e, T0 + 57, 8)
    assert [d[0] for d in deals(e)] == [f"{BTC}-1"]
    e = steady(lima(**YAKIN), .96)
    assert e.traded == set() == e.used
    play(e, T0 + 750, 35)
    assert f"{ETH}-1" in tickers(e) and f"{BTC}-1" not in tickers(e)
    assert e.db.open_risk("live") == pytest.approx(sum(
        n * .93 + fee(.93, n) for _, _, n, _ in e.api.orders))


def test_a_fault_here_never_stops_the_bot(lima, monkeypatch, caplog):  # noqa: F811
    e = steady(lima(**YAKIN), .96)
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
    assert "trades" not in code and "api" not in code.replace("API", "")


# --- tampilan ---
def test_website_gets_it_and_the_terminal_a_short_version(game):
    e = game()
    rounds(e, 0, "no", "yes")
    play(e, T0 + 1857, 8)
    e.api.book = Book([(BACK, 1000)], [(FLIP, 1000)])
    play(e, T0 + 1900, 3)
    for _ in range(2):
        e.publish(clock[0])
        clock[0] += 2
    v = json.loads(e.snap)["stats"]["martingale"]
    assert v == json.loads(json.dumps(e.martingale.view))
    assert [(d["buys"], d["result"], d["pnl"]) for d in v["last"]] == [
        (1, "yes", .95), (1, "no", -1.05)]
    o = v["now"]["open"]
    assert (o["ticker"], o["close"], o["locked"]) == (
        f"{BTC}-3", T0 + 2700, False)
    assert [(d["side"], d["price"]) for d in o["deals"]] == [
        ("yes", .51), ("no", pytest.approx(FLIP))]
    assert e.db.get("view")["martingale"] == v["now"]
    assert v["now"]["rule"] == {"top": TOP, "early": 840, "late": LATE,
                                "flip": FLIP, "most": MOST, "last": LAST}
    assert "/martingale.js" in web.FILES
    text = ui.render(e.cfg, e.db, clock[0])
    assert "MARTINGALE BTC · UANG MAINAN" in text and "SALDO $99.89" in text
    view = e.db.get("view")
    e.db.put("view", {**view, "ts": clock[0] - 60})
    assert "MARTINGALE" not in ui.render(e.cfg, e.db, clock[0])  # bot mati
    old = {"start": 100.0, "target": 1.0, "balance": 99.0, "n": 2, "win": 1,
           "empty": 0, "open": None, "steps": [[3, 1.61, "nanti"]]}
    e.db.put("view", {**view, "martingale": old})  # dari bot versi lama
    assert "MARTINGALE" not in ui.render(e.cfg, e.db, clock[0])


def test_page_and_readme_tell_the_same_rule():
    """Angka di tulisan tetap sama dengan aturan yang dipakai bot."""
    page = (Path(web.__file__).parent / "static/index.html").read_text()
    top, flip, most = (ui.cents(x) for x in (TOP, FLIP, MOST))
    assert f"paling mahal {top}" in page and f"{flip}–{most}" in page
    text = " ".join((config.BASE / "README.md").read_text().split())
    part = text[text.index("### Martingale BTC"):text.index("## Uang asli")]
    top, flip, most = (f"{x * 100:.0f}" for x in (TOP, FLIP, MOST))
    assert f"{top} sen atau kurang" in part and f"{flip} sampai {most} sen" in part
    assert f"sisa {LAST // 60}:{LAST % 60:02d}" in part


def test_page_and_readme_show_the_same_results():
    """Hasil uji di website sama dengan di README, untuk ketiga pilihan."""
    js = (Path(web.__file__).parent / "static/martingale.js").read_text()
    past = re.search(r"const PAST = (\[.+\]);", js)[1]
    past = json.loads(re.sub(r"(?<!\d)\.", "0.", past))
    assert [r[0] for r in past] == [.5, 1, 1.5]
    text = (config.BASE / "README.md").read_text()
    text = text[text.index("### Martingale BTC"):text.index("## Uang asli")]

    def money(v):
        v, sign = abs(v), "−" if v < 0 else ""
        return sign + ("$" + (f"{v:.2f}" if v < 10 else str(v))).replace(".", ",")
    rows = [("Ronde untung, dari 100", lambda r: str(r[1])),
            ("Jumlah untungnya", lambda r: money(r[2])),
            ("Jumlah ruginya", lambda r: money(r[3])),
            ("Hasil akhir 100 ronde", lambda r: money(r[2] + r[3])),
            ("Saldo $100 sesudah 1 hari", lambda r: money(r[4])),
            ("Saldo $100 sesudah 3 hari", lambda r: money(r[5])),
            ("Saldo $100 sesudah 7 hari", lambda r: money(r[6]))]
    for name, cell in rows:
        assert f"| {name} | {' | '.join(map(cell, past))} |\n" in text


def test_only_the_last_twelve_rounds_are_sent():
    t = Table()
    for _ in range(40):
        t.see(.51)
        t.end("yes")
    assert [d["ts"] for d in t.g.view["last"]] == [
        900 * i + 200 for i in range(40, 28, -1)]
    assert t.g.view["now"]["n"] == 40


def test_terminal_says_what_is_going_on():
    def lines():
        return [re.sub("\x1b\\[[0-9;]*m", "", x).strip()
                for x in ui.martingale(t.g.view["now"])]
    t = Table(start=9.0)
    assert lines() == ["SALDO $9.00 dari $9",
                       "pertama: 2 kontrak ≤52¢ (±$1.07)",
                       "0 ronde · untung — · habis 0×"]
    t.see(.51)
    assert lines()[1:3] == ["1× beli di ronde ini, modal $1.05",
                            "kalau UP +$0.95 · DOWN -$1.05"]
    t.see(.99, down=.02)
    assert lines()[1:] == ["2× beli, untung dikunci +$0.90",
                           "0 ronde · untung — · habis 0×"]
    t.end("no")
    for _ in range(8):
        t.see(.51)
        t.end("no")
    assert lines() == ["SALDO $1.46 dari $9",
                       "pertama: 2 kontrak ≤52¢ (±$1.07)",
                       "9 ronde · untung 11% · habis 0×"]
    t.see(.51)
    t.end("no")
    assert lines()[:2] == ["SALDO $0.41 dari $9",
                           "saldo habis, mulai lagi dari awal"]
    t.see(.51)
    assert lines()[::3] == ["SALDO $9.00 dari $9",
                            "10 ronde · untung 10% · habis 1×"]


@pytest.mark.parametrize("cols", [44, 120])
def test_terminal_lines_fit(game, cols):
    e = game()
    play(e, n=2)
    e.publish(clock[0])
    view = e.db.get("view")
    big = {"cost": 6424.57, "up": 1234.56, "down": -4321.09, "locked": False,
           "deals": [0] * 14}
    for o, rows, ahead in (
            (None, 3, [None, 12345, 6424.57, 1.5, True]),
            (None, 3, [None, 12345, 6424.57, 1.5, False]),
            (big, 4, ["yes", 1, 1., 1., True]),
            ({**big, "down": 1234.56, "locked": True}, 3, None)):
        e.db.put("view", {**view, "martingale": {
            "start": 10000., "target": 1., "balance": 123456.78, "empty": 88,
            "n": 35040, "win": 21000, "open": o, "next": [ahead],
            "rule": {"top": TOP}}})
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
