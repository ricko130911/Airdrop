"""Simulasi martingale: uang mainan, terpisah total dari uang asli."""
import json
import math
import random
import re
from pathlib import Path

import pytest

from kbot import config, martingale as mg, strategy as st, ui, web
from kbot.kalshi import Book, Market, fee
from kbot.martingale import (FIRST, FLIP, LAST, LATE, MOST, TOP, Martingale, gain,
                             only, take)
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
    # Jumlah yang tepat, tidak kurang dan tidak lebih.
    assert take(levels, RATE, only(5))[0] == 5 == int(2.9) + 3
    assert take(levels, RATE, only(105))[0] == 105
    assert take(levels, RATE, only(106)) is None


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
            (.9, TOP, .30, ("yes", 2)), (.6, .45, .56, ("yes", 2)),
            (.9, .05, .96, ("yes", 2)),
            # Sisi satunya murah, tapi bukan itu yang dijagokan bot.
            (.6, TOP + .001, .30, None), (.4, .30, TOP + .01, None)):
        assert Table().see(up, 700, down, p) == want


@pytest.mark.parametrize("target", [.01, .5, 1., 2., 25.])
def test_first_purchase_is_always_two_contracts(target):
    """Berapa pun harganya dan untung minimalnya, dan tidak pernah ditambah."""
    assert FIRST == 2
    for up in (.01, .10, .33, .49, .51, TOP):
        t = Table(1e4, target)
        assert t.see(up, p=.6) == ("yes", 2)
        # Makin murah atau makin mahal, sebelum dan sesudah berbalik.
        for more, down in ((.01, .60), (.30, .60), (.60, .60), (BACK, FLIP),
                           (.50, .51), (FLIP, BACK), (MOST, .16)):
            assert t.see(more, 600, down) is None or t.g.deals[-1]["side"] == "no"
        assert [d["count"] for d in t.g.deals if d["side"] == "yes"] == [2]
    t = Table(1e4, target)  # hanya ada satu yang jual: ditunggu
    assert t.see(.50, depth=1.9, p=.6) is None
    assert t.see(.50, depth=2, p=.6) == ("yes", 2)


def test_nothing_to_buy_is_not_a_mistake():
    """Juga di order book yang kosong."""
    for need in (only(0), gain(0), gain(-3)):
        assert take([(.5, 9)], RATE, need) is None is take([], RATE, need)


def test_the_path_ahead_does_not_depend_on_the_number_of_sellers():
    """Dialog `kbot asli martingale` memakainya dengan saldo sebesar apa pun."""
    for target in (.01, .5, 9, 1e6):
        g = Martingale(Store(":memory:"), 1e12, target, RATE, 0)
        first, back = g.view["now"]["next"]
        assert first == [None, 2, 1.07, .93, True] and back[4]
        assert target - .005 <= back[3] < target + 1
        # Rugi terburuknya persis yang harus terbayar untuk mulai.
        assert g.least() == pytest.approx(first[2] + back[2] - 2, abs=.02)


@pytest.mark.parametrize("target,least,worst", [
    (.5, 6.38, 9.38), (1., 8.00, 11.96), (1.5, 10.43, 15.39), (2., 12.87, 17.97)])
def test_the_worst_round_costs_what_we_say(target, least, worst):
    """Berbalik di harga termahal, lalu kena gocek."""
    for price, lost in ((FLIP, least), (MOST, worst)):
        t = Table(target=target)
        t.see(TOP, down=.49)
        assert t.see(round(1.01 - price, 2), 600, price)[0] == "no"
        assert t.end("yes") == pytest.approx(100 - lost, abs=.006)
        assert t.g.whole(price) == pytest.approx(lost, abs=.006)
    assert t.g.view["now"]["rule"]["worst"] == worst


def test_a_wide_book_is_not_used():
    """Selisih harga jual UP dan DOWN lebih dari 10 sen: belum jelas."""
    for wide, buys in ((.10, 1), (.11, 0), (.30, 0)):
        assert bool(Table().see(.52, down=.48 + wide, p=.6)) == buys
        t = Table()
        t.see(.51)
        assert bool(t.see(round(1 - FLIP + wide, 2), 600, FLIP)) == buys


def test_a_small_loss_is_still_a_loss():
    t = Table()
    assert t.see(.48, p=.6) == ("yes", 2)
    t.end("no")
    assert -1 < t.last["pnl"] < 0 and t.g.view["now"]["win"] == 0


def test_first_purchase_has_its_own_window():
    for left, buys in ((900, 0), (840.1, 0), (840, 1), (300, 1), (299.9, 0)):
        assert bool(Table().see(.51, left)) == buys


@pytest.mark.parametrize("target", [.5, 1., 1.5])
def test_flips_only_once_inside_one_round(target):
    t = Table(target=target)
    assert t.see(.51) == ("yes", 2)
    # Belum berbalik: tidak membeli apa pun, juga di arah yang sudah punya.
    for up in (.50, .45, .55, .52, .70):
        assert t.see(up, 650) is None
    side, n = t.see(BACK, 600)
    cost = 2 * unit(.51) + n * unit(FLIP)
    # Cukup untuk menutup semuanya, dan satu lebih sedikit tidak cukup.
    assert side == "no" and n - cost >= target - 1e-9 > n - 1 - cost + unit(FLIP)
    # Gocek: berapa kali pun berbalik lagi, tidak dikejar.
    for left in range(590, LAST, -20):
        for up in (.50, FLIP, .83, MOST, .92, BACK, .16):
            assert t.see(up, left) is None
    o = t.g.open
    assert [d["side"] for d in o["deals"]] == ["yes", "no"]
    assert (o["up"], o["down"]) == (round(2 - cost, 2), round(n - cost, 2))
    assert t.g.view["now"]["next"] == []
    lose = Table(target=target)
    lose.see(.51), lose.see(BACK, 600)
    assert t.end("no") == pytest.approx(100 + n - cost)
    assert lose.end("yes") == pytest.approx(102 - cost)
    assert t.last == {"ts": 900 + 200, "buys": 2, "result": "no",
                      "pnl": round(n - cost, 2)}
    assert t.see(.51) == ("yes", 2) and t.g.view["longest"] == 2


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
    # Penjual termahalnya memberi untung lebih sedikit: perlu satu lagi.
    got = plan((FLIP, need - 1), (MOST, 99), (MOST + .01, 1e9))
    more = got[2] - need + 1
    assert got[1] == "no" and more in (1, 2) and got[4] == pytest.approx(
        (need - 1) * unit(FLIP) + more * unit(MOST))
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
    t = Table(start=7.0)
    assert t.see(.51) == ("yes", 2)
    assert t.see(.16, 600, MOST) is None  # rugi terburuknya $9: tidak terbayar
    assert not t.g.deals[1:] and t.g.view["now"]["next"][0][4]
    assert t.see(BACK, 590) == ("no", 9)  # di harga ini terbayar
    o = t.g.open
    assert -7 <= o["up"] < 0 < o["down"]
    assert t.end("yes") == pytest.approx(7 + o["up"], abs=.006)
    assert t.last["pnl"] == o["up"] == t.g.view["worst"] and t.g.balance > 0


def test_a_round_starts_only_when_a_flip_is_affordable():
    """Kalau tidak cukup sampai berbalik, percobaan baru dimulai."""
    t = Table(start=7.0)
    t.see(.51)
    left = 7 - 2 * unit(.51)
    assert t.end("no") == pytest.approx(left) and 2 < left < t.g.least()
    now = t.g.view["now"]
    assert now["next"] == [[None, 2, 1.07, .93, False]] and now["empty"] == 0
    assert t.see(.51) == ("yes", 2) and t.g.balance == 7
    v = t.g.view
    assert v["now"]["empty"] == 1 and [n for _, n in v["runs"]] == [1, 0]
    assert v["score"]["n"] == 0 and v["now"]["n"] == 1
    t.end("yes")
    assert t.g.balance == pytest.approx(9 - 2 * unit(.51))
    assert t.g.view["total"] == round(2 - 4 * unit(.51), 2)


def test_never_spends_more_than_a_fresh_balance():
    t = Table(start=6.37)  # satu ronde bisa rugi $6,38
    for up in (.51, .45, .01):
        assert t.see(up, p=.6) is None
    assert t.g.runs == [] and not t.g.view["now"]["next"][0][4]
    t = Table(start=6.39)
    assert t.see(.51) == ("yes", 2) and t.see(BACK, 600) == ("no", 9)
    assert t.end("yes") >= 0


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

    def cover(paid, own, q):
        n = 1
        while own + n - paid - cost(n, q) < target - 1e-9:
            n += 1
        return n
    full = cost(2, .52) - 2 + cost(cover(cost(2, .52), 0, .80), .80)
    own, paid, seen, last = {"yes": 0, "no": 0}, 0.0, [], None
    for left, up, down in prices:
        ask = {"yes": up, "no": down}
        if last is None:
            side = "yes" if up > down else "no"
            if not 300 <= left <= 840 or ask[side] > .52:
                continue
            n = 2
            if full > cash:
                cash = start
            if full > cash:
                continue
        else:
            side, q = OTHER[last], ask[OTHER[last]]
            if own[side] - paid >= target - 1e-6:
                continue
            n = own[last] - own[side]
            if own[last] - paid - cost(n, q) < target - 1e-6:
                if len(seen) > 1 or left < 30 or not .80 <= q <= .85:
                    continue
                n = cover(paid, own[side], q)
                if paid + cost(n, q) - own[last] > cash:
                    continue
        own[side] += n
        paid += cost(n, ask[side])
        seen.append((side, n))
        last = side
    return cash, seen, {s: own[s] - paid for s in own}


@pytest.mark.parametrize("start,target", [(100., .5), (12., 1.), (11., 1.5)])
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
        if len(seen) > 1 and net[y] > 0:
            assert net[y] >= target - 1e-6
    v = t.g.view
    assert v["longest"] == most >= 2 and v["now"]["empty"] == broke
    assert v["now"]["n"] - v["now"]["win"] == lost > 5
    assert (broke > 6) == (start < 100)
    assert [n for _, n in v["runs"]] == runs[-6:]
    assert (v["worst"], v["total"]) == (round(min(pnl), 2), round(sum(pnl), 2))
    # Grafiknya: saldo percobaan yang sekarang.
    assert v["score"]["n"] == runs[-1] and v["score"]["total"] == (
        pytest.approx(cash - start, abs=1e-3))


@pytest.mark.parametrize("target", [.5, 1., 1.5, 2.])
def test_the_path_ahead_agrees_with_what_is_really_bought(target):
    t = Table(start=30.0, target=target)
    first, back = t.g.view["now"]["next"]
    assert first == [None, 2, 1.07, .93, True] and back[0] is None and back[4]
    assert t.see(TOP) == ("yes", 2)
    (side, *rest), = t.g.view["now"]["next"]
    assert side == "no" and rest == back[1:]
    assert t.see(BACK, 600) == ("no", back[1])
    assert t.g.deals[-1]["cost"] == pytest.approx(back[2], abs=.0051)
    assert t.g.open["down"] == back[3] and t.g.view["now"]["next"] == []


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


def test_flips_once_and_starts_small_in_the_next_round(game):
    e = game()
    play(e, T0 + 57, 8)
    turn(e, 200, BACK)
    turn(e, 204, BACK, 60)  # tetap di situ: tidak dibeli lagi
    turn(e, 300, .50)
    turn(e, 310, FLIP, 60)  # gocek: tidak dikejar
    turn(e, 400, BACK, 60)
    got = deals(e)
    n = got[1][3]
    assert got == [(f"{BTC}-1", 1, "yes", 2), (f"{BTC}-1", 2, "no", n)]
    assert e.db.q("SELECT ts FROM flips ORDER BY n")[1]["ts"] == T0 + 200
    e.api.win = "no"
    play(e, T0 + 900, 8)
    now = e.martingale.view["now"]
    assert now["balance"] == round(
        100 + n - 2 * unit(.51) - n * unit(FLIP), 2) >= 100.5
    assert (now["n"], now["win"], now["open"]) == (1, 1, None)
    e.api.book = EVEN
    rounds(e, 1, "no", "yes")  # yang salah tidak dibawa ke ronde berikutnya
    assert deals(e)[2:] == [(f"{BTC}-2", 1, "yes", 2), (f"{BTC}-3", 1, "yes", 2)]
    assert e.api.orders == []  # tidak pernah menjadi order


@pytest.mark.parametrize("left,buys", [(LAST + 1, 2), (LAST - 1, 1)])
def test_the_last_half_minute_is_too_late_to_flip(game, left, buys):
    e = game()
    play(e, T0 + 57, 8)
    turn(e, 900 - left, BACK, left)
    assert len(deals(e)) == buys


def test_buys_at_the_price_being_asked(game):
    e = game(Book([(.56, 1000)], [(.45, 1), (.47, 1000)]), p=.4)
    play(e, T0 + 57, 8)
    e.martingale.target = 5
    a = e.db.q("SELECT * FROM flips")[0]
    assert (a["side"], a["count"], a["price"], a["cost"]) == (
        "no", 2, pytest.approx(.46), pytest.approx(unit(.45) + unit(.47)))
    e.api.book = Book([(FLIP, 3), (.83, 1000)], [(BACK, 1000)])
    play(e, T0 + 100, 2)
    b = e.db.q("SELECT * FROM flips ORDER BY n")[1]
    n = b["count"]
    assert b["cost"] == pytest.approx(3 * unit(FLIP) + (n - 3) * unit(.83))
    assert b["price"] == pytest.approx((3 * FLIP + (n - 3) * .83) / n)
    assert n - b["cost"] - a["cost"] >= 5 > n - 1 - (
        b["cost"] - unit(.83)) - a["cost"]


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
    before = json.loads(json.dumps(e.martingale.view))
    e = game()
    play(e, T0 + 1880, 10)
    assert e.martingale.view == before and len(deals(e)) == 3
    turn(e, 1900, BACK)  # berbalik sesudah dinyalakan ulang
    before = json.loads(json.dumps(e.martingale.view))
    e = game(Book([(BACK, 1000)], [(FLIP, 1000)]))
    play(e, T0 + 1910, 30)
    turn(e, 1950, FLIP, 30)  # dan yang kedua kali tidak dikejar
    assert e.martingale.view == before and e.waiting.count(f"{BTC}-3") == 1
    assert [x[1:3] for x in deals(e)[2:]] == [(1, "yes"), (2, "no")]
    e.api.win = "no"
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
    assert e.martingale.open["deals"][0]["count"] == 2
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


def test_a_new_rule_starts_over_too(game, monkeypatch):
    """Hasil cara membeli yang lama tidak dicampur dengan yang sekarang."""
    e = game()
    play(e, T0 + 1, 2)
    t, since = f"{BTC}-0", e.db.get("martingale")["since"]
    e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')", t,
           T0 + 1)
    # Ronde versi lama: enam kali membeli, rugi besar. Catatannya belum menyebut
    # aturan mana yang dipakai.
    for i in range(6):
        e.db.q("INSERT INTO flips VALUES(?,?,?,1,'no',20,.6,12)", t, i + 1,
               since + i / 10)
    e.db.put("martingale", {"start": 100.0, "target": .5, "since": since})
    e = game()
    play(e, T0 + 30, 2)
    now = e.martingale.view["now"]
    assert (now["n"], now["balance"], e.martingale.view["worst"]) == (0, 100, 0)
    assert len(deals(e)) == 6  # catatannya sendiri tidak dihapus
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
    assert v == json.loads(json.dumps({**e.martingale.view, "today": -.11}))
    assert [(d["buys"], d["result"], d["pnl"]) for d in v["last"]] == [
        (1, "yes", .95), (1, "no", -1.05)]
    o = v["now"]["open"]
    assert (o["ticker"], o["close"], o["locked"]) == (
        f"{BTC}-3", T0 + 2700, False)
    assert [(d["side"], d["price"]) for d in o["deals"]] == [
        ("yes", .51), ("no", pytest.approx(FLIP))]
    n = o["deals"][1]["count"]
    assert n > 2 and o["have"] == {"yes": 2, "no": n}  # posisi aktif
    assert e.db.get("view")["martingale"] == v["now"]
    assert v["now"]["rule"] == {"top": TOP, "early": 840, "late": LATE,
                                "flip": FLIP, "most": MOST, "last": LAST,
                                "least": 6.38, "worst": 9.38}
    assert "/martingale.js" in web.FILES
    text = ui.render(e.cfg, e.db, clock[0])
    assert "MARTINGALE BTC · UANG MAINAN" in text and "SALDO $99.89" in text
    assert f"{n + 2} kontrak · modal ${o['cost']:.2f}" in text
    # Dua pasang bernilai $1; sisanya dibeli orang di 1 - harga UP.
    live = 2 + (n - 2) * (1 - BACK) - o["cost"]
    assert json.loads(e.snap)["pnl"] == pytest.approx(live, abs=.0051)
    assert f"PNL LIVE\x1b[0m {ui.usd(live)} " in text and "hari ini" not in (
        text[text.index("MARTINGALE"):])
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
    assert lines()[1:] == ["POSISI 2 kontrak · modal $1.05",
                           "UP   2 kontrak: +$0.95 kalau benar",
                           "DOWN 0 kontrak: -$1.05 kalau benar",
                           "0 ronde · untung — · habis 0×"]
    # Dari bot versi lama: belum ada jumlah kontraknya.
    old = t.g.view["now"]
    old = {**old, "open": {k: v for k, v in old["open"].items() if k != "have"}}
    assert len(ui.martingale(old)) == 2
    t.see(.99, down=.02)
    assert lines()[1:] == ["POSISI 4 kontrak · modal $1.10",
                           "UP   2 kontrak: +$0.90 kalau benar",
                           "DOWN 2 kontrak: +$0.90 kalau benar",
                           "0 ronde · untung — · habis 0×"]
    t.end("no")
    for _ in range(3):
        t.see(.51)
        t.end("no")
    assert lines() == ["SALDO $6.74 dari $9",
                       "pertama: 2 kontrak ≤52¢ (±$1.07)",
                       "4 ronde · untung 25% · habis 0×"]
    t.see(.51)
    t.end("no")
    assert lines()[:2] == ["SALDO $5.68 dari $9",
                           "sisa kurang: mulai lagi dari awal"]
    t.see(.51)
    assert lines()[::4] == ["SALDO $9.00 dari $9",
                            "5 ronde · untung 20% · habis 1×"]
    t = Table(start=5.0)  # terlalu kecil untuk satu ronde pun
    assert lines()[1] == "saldo terlalu kecil: perlu $6.38"


@pytest.mark.parametrize("cols", [44, 120])
def test_terminal_lines_fit(game, cols):
    e = game()
    play(e, n=2)
    e.publish(clock[0])
    view = e.db.get("view")
    big = {"cost": 6424.57, "up": 1234.56, "down": -4321.09, "locked": False,
           "have": {"yes": 12345, "no": 54321}, "deals": [0] * 14}
    for o, live, rows, ahead in (
            (None, None, 3, [None, 12345, 6424.57, 1.5, True]),
            (None, None, 3, [None, 12345, 6424.57, 1.5, False]),
            (big, None, 5, ["yes", 1, 1., 1., True]),
            (big, -12345.67, 6, ["yes", 1, 1., 1., True]),
            ({**big, "down": 1234.56, "locked": True}, 1234.56, 6, None)):
        e.db.put("view", {**view, "pnl": live, "martingale": {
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
