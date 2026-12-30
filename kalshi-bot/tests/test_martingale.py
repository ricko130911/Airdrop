"""Simulasi martingale: uang mainan, terpisah total dari uang asli."""
import json
import math
import random
import re
from pathlib import Path

import pytest

from kbot import config, martingale as mg, strategy as st, ui, web
from kbot.kalshi import Book, Market, fee
from kbot.martingale import Martingale, take
from kbot.store import Store
from test_bot import T0, clock, make, play  # noqa: F401
from test_lima import BTC, ETH, FIVE, fresh, lima, tickers  # noqa: F401

RATE = .07
EVEN = Book([(.51, 1000)], [(.50, 1000)])
YAKIN = {"trial_usd": 40, "trial_bet": 10., "trial_sure": st.OFTEN,
         "trial_now": 1, "trial_five": 10.}


def unit(price):
    return price + RATE * price * (1 - price)


# --- jumlah kontrak ---
@pytest.mark.parametrize("target,sizes,then", [
    (.5, [1, 3, 6, 13, 27, 57], 121), (1, [1, 4, 8, 17, 36, 76], 161),
    (2, [1, 6, 13, 27, 57], 121)])
def test_size_covers_the_losses_plus_the_target(target, sizes, then):
    lost, got = 0, []
    for _ in range(len(sizes) + 1):
        n, price, cost = take([(.51, 1e9)], lost + target if lost else 0, RATE)
        assert price == pytest.approx(.51) and cost == pytest.approx(n * unit(.51))
        if lost:  # cukup, dan satu kontrak lebih sedikit tidak cukup
            gain = 1 - unit(.51)
            assert n * gain >= lost + target > (n - 1) * gain
        got.append(n)
        lost += cost
    assert got == sizes + [then]


def test_an_exact_fit_is_not_rounded_up():
    for price in (.3, .45, .51, .6, .77):
        gain = 1 - unit(price)
        for n in range(1, 400):  # pecahan komputer tidak menambah kontrak
            assert take([(price, 1e9)], n * gain, RATE)[0] == n


def test_bigger_orders_walk_up_the_book():
    levels = [(.50, 3), (.52, 2.9), (.60, 100)]
    assert take(levels, 0, RATE)[0] == 1
    n, avg, cost = take(levels, 1.4, RATE)  # 3 kontrak pertama: untung 1,44
    assert (n, avg, cost) == (3, pytest.approx(.5), pytest.approx(3 * unit(.5)))
    n, avg, cost = take(levels, 5, RATE)
    spent = 3 * unit(.50) + 2 * unit(.52) + (n - 5) * unit(.60)
    assert cost == pytest.approx(spent) and n - cost >= 5 > n - 1 - (
        cost - unit(.60))
    assert avg == pytest.approx((1.5 + 1.04 + (n - 5) * .6) / n)
    # Kurang penjual, atau tidak ada satu kontrak utuh pun.
    assert take(levels, 60, RATE) is None and take([], 0, RATE) is None
    assert take([(.5, .9)], 0, RATE) is None
    assert take([(.5, .9), (.6, 2)], 0, RATE)[:2] == (1, .6)


class Table:
    """Modulnya saja, tanpa mesin: tiap ronde langsung ada hasilnya."""

    def __init__(self, start=100.0, target=1.0):
        self.db, self.n = Store(":memory:"), 0
        self.g = Martingale(self.db, start, target, RATE, 0)

    def buy(self, p=.6, up=.51, down=.51):
        self.n += 1
        self.t, start = f"{BTC}-{self.n}", 900 * self.n
        self.db.add_market(Market(self.t, self.t, start, start + 900, 1.0,
                                  "active", "", 2))
        self.g.buy(self.t, p, Book([(up, 1e9)], [(down, 1e9)]), start + 60)
        return self.g.view["last"][0]

    def end(self, result):
        self.db.q("UPDATE markets SET result=? WHERE ticker=?", result, self.t)
        self.g.load()
        return self.g.view["now"]["balance"]


def test_back_to_one_contract_after_a_right_round():
    t, seen = Table(), []
    for result in ("no", "no", "yes", "yes", "no", "yes"):
        d = t.buy()
        seen.append((d["step"], d["count"], d["side"]))
        t.end(result)
    assert seen == [(1, 1, "yes"), (2, 4, "yes"), (3, 8, "yes"), (1, 1, "yes"),
                    (1, 1, "yes"), (2, 4, "yes")]
    wins = [8 * (1 - unit(.51)) - 5 * unit(.51), 1 - unit(.51),
            4 * (1 - unit(.51)) - unit(.51)]
    assert wins[0] >= 1 and wins[2] >= 1
    v = t.g.view
    assert v["now"]["balance"] == round(100 + sum(wins), 2)
    assert (v["now"]["n"], v["now"]["win"], v["longest"]) == (6, 3, 2)
    assert v["most"] == round(8 * unit(.51), 2) and v["broke"] == 0
    assert v["score"]["n"] == 6 and v["now"]["empty"] == 0
    assert v["score"]["total"] == pytest.approx(sum(wins), abs=1e-3)


def test_purchase_at_the_very_moment_it_starts():
    t = Table()
    t.g = Martingale(t.db, 50, 1, RATE, 960)
    assert t.buy()["ts"] == 960 == t.g.since
    assert t.g.open and t.end("yes") > 50


def test_follows_the_side_the_bot_prefers():
    t = Table()
    assert [t.buy(p, .55, .46)["side"] for p in (.5, .501) if not t.g.open
            or t.end("yes")] == ["yes", "yes"]
    t.end("yes")
    d = t.buy(.499, .55, .46)
    assert (d["side"], d["price"]) == ("no", .46)
    assert t.end("no") > 100


def test_unpaid_step_accepts_the_loss_and_starts_over():
    t, seen = Table(), []
    for _ in range(8):
        d = t.buy()
        seen.append((d["step"], d["count"]))
        assert t.g.view["now"]["open"]["count"] == d["count"]
        t.end("no")
    # Enam kali salah = $74,91. Yang ketujuh perlu $84,93, sisanya $25,09.
    assert seen == [(1, 1), (2, 4), (3, 8), (4, 17), (5, 36), (6, 76), (1, 1),
                    (2, 4)]
    lost = 142 * unit(.51)
    assert t.g.balance == pytest.approx(100 - lost - 5 * unit(.51))
    v = t.g.view
    assert (v["broke"], v["longest"], v["now"]["empty"]) == (1, 8, 0)
    assert v["most"] == round(76 * unit(.51), 2)


def test_empty_balance_starts_a_new_attempt():
    t = Table(start=2.0)
    for _ in range(3):  # $2 tidak cukup untuk langkah kedua ($2,11)
        assert t.buy()["count"] == 1
        t.end("no")
    assert t.g.balance == pytest.approx(2 - 3 * unit(.51)) and t.g.runs == 1
    assert t.g.view["now"]["steps"] == [[1, .53, "salah"], [4, 2.11, "kurang"]]
    d = t.buy()
    assert (d["step"], d["count"]) == (1, 1)
    v = t.g.view
    assert v["now"]["empty"] == 1 and v["now"]["balance"] == 2
    assert [n for _, n in v["runs"]] == [3, 0] and v["score"]["n"] == 0
    assert t.end("yes") == round(3 - unit(.51), 2)
    assert t.g.view["broke"] == 3


@pytest.mark.parametrize("start,target", [(100., 1.), (30., .5), (9., 2.)])
def test_matches_a_separate_calculation(start, target):
    """Hitungan kedua yang ditulis terpisah, di 400 ronde acak."""
    r, t = random.Random(start), Table(start, target)
    cash, lost, step, run, broke, done = start, 0.0, 0, 1, 0, [0]
    for _ in range(400):
        p, up = r.uniform(.2, .8), round(r.uniform(.3, .75), 2)
        down = round(1.01 - up, 2)
        d = t.buy(p, up, down)
        side = "yes" if p >= .5 else "no"
        u = unit(up if side == "yes" else down)
        n = math.ceil((lost + target) / (1 - u) - 1e-9) if step else 1
        if n * u > cash:
            broke += step > 0
            lost, step, n = 0.0, 0, 1
            if u > cash:
                cash, run = start, run + 1
                done.append(0)
        assert (d["side"], d["count"], d["step"]) == (side, n, step + 1)
        assert d["cost"] == pytest.approx(n * u, abs=.0051)
        right = r.random() < .5
        t.end(side if right else {"yes": "no", "no": "yes"}[side])
        if right:
            cash, lost, step = cash + n * (1 - u), 0.0, 0
        else:
            cash, lost, step = cash - n * u, lost + n * u, step + 1
        done[-1] += 1
        assert t.g.balance == pytest.approx(cash, abs=1e-6)
        assert (t.g.runs, t.g.view["broke"]) == (run, broke)
        assert [n for _, n in t.g.view["runs"]] == done[-6:]
    assert run > 1 and broke > 5


def test_ladder_shows_past_running_and_next_steps():
    t = Table()
    assert t.g.view["now"]["steps"] == [
        [1, .53, "nanti"], [4, 2.11, "nanti"], [8, 4.22, "nanti"],
        [17, 8.97, "nanti"], [36, 18.99, "nanti"], [76, 40.09, "nanti"],
        [161, 84.93, "kurang"]]
    t.buy()
    t.end("no")
    t.buy(up=.55)
    steps = t.g.view["now"]["steps"]
    assert steps[0] == [1, .53, "salah"] and steps[1][2] == "jalan"
    assert steps[1][0] == math.ceil((1 + unit(.51)) / (1 - unit(.55)))
    assert [s[2] for s in steps[2:]] == ["nanti"] * 4 + ["kurang"]
    # Tangga itu benar-benar habis di saldo yang tersisa.
    paid = sum(cost for _, cost, state in steps if state != "kurang")
    assert paid <= 100 < paid + steps[-1][1]


@pytest.mark.parametrize("extra,state,then", [
    (.01, "nanti", (4, 17)), (-.01, "kurang", (1, 1))])
def test_ladder_agrees_with_what_is_really_bought(extra, state, then):
    """Saldo yang pas-pasan untuk langkah ke-4 (1 + 4 + 8 + 17 kontrak)."""
    t = Table(start=30 * unit(.51) + extra)
    for _ in range(3):
        t.buy()  # yang sedang berjalan juga sudah dikurangi
        steps = t.g.view["now"]["steps"]
        assert [s[0] for s in steps[:4]] == [1, 4, 8, 17]
        assert steps[3][2] == state and len(steps) == 4 + (extra > 0)
        t.end("no")
    d = t.buy()
    assert (d["step"], d["count"]) == then


# --- di dalam mesin ---
def rounds(e, first, *results):
    """Awal beberapa ronde 15 menit, dan hasilnya."""
    for k, result in enumerate(results, first):
        play(e, T0 + 900 * k + 57, 8)
        e.api.win = result
        play(e, T0 + 900 * k + 900, 8)


def deals(e):
    return [(r["ticker"], r["step"], r["side"], r["count"]) for r in
            e.db.q("SELECT * FROM martingale ORDER BY ts")]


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


def test_one_purchase_per_round_a_minute_after_it_opens(game):
    e = game()
    play(e, T0 + 1, 59)
    assert deals(e) == [] and e.martingale.open is None
    play(e, T0 + 60, 240)
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 1)]
    assert e.db.one("SELECT ts FROM martingale") == T0 + 60
    e.api.win = "no"
    play(e, T0 + 900, 8)
    rounds(e, 1, "no", "yes", "yes")
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 1), (f"{BTC}-2", 2, "yes", 4),
                        (f"{BTC}-3", 3, "yes", 8), (f"{BTC}-4", 1, "yes", 1)]
    assert e.api.orders == []  # tidak pernah menjadi order
    gain = 9 * (1 - unit(.51)) - 5 * unit(.51)
    assert e.martingale.balance == pytest.approx(100 + gain)


def test_buys_at_the_price_being_asked(game):
    e = game(Book([(.56, 1000)], [(.45, 2), (.47, 1000)]), p=.4)
    rounds(e, 0, "yes", "yes")
    a, b = e.db.q("SELECT * FROM martingale ORDER BY ts")
    assert (a["side"], a["price"], a["cost"]) == (
        "no", .45, pytest.approx(unit(.45)))
    assert b["count"] == 3 and b["price"] == pytest.approx((.9 + .47) / 3)
    assert b["cost"] == pytest.approx(2 * unit(.45) + unit(.47))


def test_waits_for_the_result_of_the_round_before(game):
    """Tanpa hasil resmi belum tahu harus berapa kontrak."""
    e = game()
    play(e, T0 + 57, 8)
    e.api.win = ""  # Kalshi terlambat mengumumkan
    play(e, T0 + 900 + 50, 100)
    assert len(deals(e)) == 1 and e.martingale.open
    e.api.win = "no"
    play(e, T0 + 900 + 295, 6)  # masih sempat: sisa 10:00 belum lewat
    assert deals(e)[1:] == [(f"{BTC}-2", 2, "yes", 4)]
    e.api.win = ""
    play(e, T0 + 1800, 8)
    e.api.win = "no"
    play(e, T0 + 1800 + 301, 30)  # terlambat: ronde ini dilewati
    assert len(deals(e)) == 2 and e.martingale.open is None
    rounds(e, 3, "yes")
    assert deals(e)[2:] == [(f"{BTC}-4", 3, "yes", 8)]


@pytest.mark.parametrize("spoil", ["tua", "lebar", "kosong", "tebakan"])
def test_unclear_data_is_not_used(game, spoil):
    e = game()
    good, fetch = e.api.book, e.do_books
    play(e, T0 + 55, 4)
    if spoil == "tua":
        e.do_books = lambda: None
    elif spoil == "tebakan":
        e.assets[BTC].spot = lambda now: None
    else:
        e.api.book = (Book([(.56, 9)], [(.55, 9)]) if spoil == "lebar" else
                      Book([(.51, 9)], []))
    play(e, T0 + 60, 10)
    assert deals(e) == [] and e.martingale is not False
    if spoil != "tebakan":  # begitu jelas lagi, langsung membeli
        e.api.book, e.do_books = good, fetch
        play(e, T0 + 70, 3)
        assert len(deals(e)) == 1


def test_works_when_the_bot_itself_starts_later(game):
    """MAX_LEFT kecil: mesin baru mencatat pasarnya di tengah ronde."""
    e = game(max_left=300)
    play(e, T0 + 57, 8)
    assert len(deals(e)) == 1 and e.martingale.open
    assert not e.db.q("SELECT * FROM samples WHERE ticker=?", f"{BTC}-1")
    e.api.win = "yes"
    play(e, T0 + 900, 8)
    assert e.martingale.view["now"]["win"] == 1


def test_restart_continues_the_same_chain(game):
    e = game()
    rounds(e, 0, "no", "no")
    play(e, T0 + 1857, 8)
    before = json.dumps(e.martingale.view)
    e = game()
    play(e, T0 + 1870, 30)
    assert json.dumps(e.martingale.view) == before
    assert len(deals(e)) == 3  # ronde yang sama tidak dibeli dua kali
    assert e.waiting.count(f"{BTC}-3") == 1
    e.api.win = "yes"
    play(e, T0 + 2700, 8)
    assert e.martingale.view["now"]["balance"] > 101
    assert e.martingale.view["now"]["win"] == 1


def test_result_from_a_long_break_is_still_fetched(game):
    e = game()
    play(e, T0 + 57, 8)
    clock[0] = T0 + 5 * 86400 + 400  # lima hari mati, di tengah ronde
    e = game()
    assert f"{BTC}-1" not in e.waiting  # daftar biasa hanya tiga hari
    e.api.win = "no"
    play(e, T0 + 5 * 86400 + 400, 8)
    assert e.martingale.open is None
    assert e.martingale.view["now"]["n"] == 1
    rounds(e, 481, "yes")
    assert deals(e)[1:] == [(f"{BTC}-482", 2, "yes", 4)]


def test_market_without_a_result_is_refunded_after_a_day(game):
    e = game()
    rounds(e, 0, "no")
    play(e, T0 + 957, 8)
    e.api.win = ""
    end, cash = T0 + 1800, e.martingale.balance
    play(e, end + 86395, 5)
    assert len(deals(e)) == 2 and e.martingale.open
    e = game()  # sesudah dinyalakan lagi: hasilnya dicari dulu
    e.api.win = ""
    play(e, end + 86401, 5)
    assert len(deals(e)) == 2
    play(e, end + 2 * 86400 + 1, 2)
    assert len(deals(e)) == 1 and e.martingale.balance == cash
    assert e.martingale.view["now"]["steps"][1] == [4, 2.11, "nanti"]
    k = 2 * 86400 // 900 + 3
    rounds(e, k, "yes")
    assert deals(e)[1:] == [(f"{BTC}-{k + 1}", 2, "yes", 4)]


def test_new_settings_start_over_even_inside_a_round(game, caplog):
    e = game()
    rounds(e, 0, "no")
    play(e, T0 + 957, 8)
    assert deals(e)[-1] == (f"{BTC}-2", 2, "yes", 4)
    e = game(martingale=2.0)
    play(e, T0 + 970, 5)
    assert deals(e) == [(f"{BTC}-1", 1, "yes", 1), (f"{BTC}-2", 1, "yes", 1)]
    now = e.martingale.view["now"]
    assert (now["n"], now["balance"], now["target"]) == (0, 100, 2)
    assert "martingale" not in caplog.text
    rounds(e, 1, "no", "yes")
    assert deals(e)[-1] == (f"{BTC}-3", 2, "yes", 6)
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
def test_nothing_else_changes(lima, kw):  # noqa: F811
    """Dengan dan tanpa martingale: order, saldo, batas rugi, otak sama."""
    seen = []
    for on in (0, 1):
        clock[0] = T0 + 1
        e = steady(lima(martingale=on, **kw), .96)
        fresh(e)
        e.db.q("DELETE FROM martingale")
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


def test_never_blocks_a_real_purchase_after_a_restart(lima):  # noqa: F811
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
    monkeypatch.setattr(Martingale, "buy", lambda *a: 1 / 0)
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
    rounds(e, 0, "no", "no", "yes")
    play(e, T0 + 2757, 8)
    for _ in range(2):
        e.publish(clock[0])
        clock[0] += 2
    v = json.loads(e.snap)["stats"]["martingale"]
    assert v == json.loads(json.dumps(e.martingale.view))
    assert [d["count"] for d in v["last"]] == [1, 8, 4, 1]
    assert [d["pnl"] is None for d in v["last"]] == [True, False, False, False]
    assert v["now"]["open"]["ticker"] == f"{BTC}-4"
    assert v["now"]["open"]["close"] == T0 + 3600
    assert e.db.get("view")["martingale"] == v["now"]
    assert "/martingale.js" in web.FILES
    text = ui.render(e.cfg, e.db, clock[0])
    assert "MARTINGALE BTC · UANG MAINAN" in text and "SALDO $101" in text
    assert "langkah 1: UP 1×51¢ ($0.53)" in text.replace("\x1b[38;5;48m", "")\
        .replace("\x1b[0m", "")
    e.db.put("view", {**e.db.get("view"), "ts": clock[0] - 60})
    assert "MARTINGALE" not in ui.render(e.cfg, e.db, clock[0])  # bot mati


def test_only_the_last_twelve_purchases_are_sent():
    t = Table()
    for _ in range(40):
        t.buy()
        t.end("yes")
    assert [d["ticker"] for d in t.g.view["last"]] == [
        f"{BTC}-{i}" for i in range(40, 28, -1)]
    assert t.g.view["now"]["n"] == 40


def test_terminal_says_what_comes_next():
    def lines():
        return [re.sub("\x1b\\[[0-9;]*m", "", x).strip()
                for x in ui.martingale(t.g.view["now"])]
    t = Table(start=9.0)
    assert lines() == ["SALDO $9.00 dari $9", "berikutnya 1 kontrak (±$0.53)",
                       "0 selesai · benar — · habis 0×"]
    t.buy()
    t.end("no")
    assert lines() == ["SALDO $8.47 dari $9", "berikutnya 4 kontrak (±$2.11)",
                       "1 selesai · benar 0% · habis 0×"]
    t.buy(.4)
    assert lines()[1] == "langkah 2: DOWN 4×51¢ ($2.11)"
    t.end("yes")
    t.buy()
    assert lines()[1] == "langkah 3: UP 8×51¢ ($4.22)"
    t.end("no")
    assert lines() == ["SALDO $2.14 dari $9", "saldo kurang, mulai lagi: 1 kontrak",
                       "3 selesai · benar 0% · habis 0×"]
    for _ in range(4):
        t.buy()
        t.end("no")
    t.buy()
    assert lines() == ["SALDO $9.00 dari $9", "langkah 1: UP 1×51¢ ($0.53)",
                       "7 selesai · benar 0% · habis 1×"]


@pytest.mark.parametrize("cols", [44, 120])
def test_terminal_lines_fit(game, cols):
    e = game()
    play(e, n=2)
    e.publish(clock[0])
    view = e.db.get("view")
    deal = {"step": 14, "side": "no", "count": 12345, "price": .505,
            "cost": 6424.57}
    for now in (
            {"open": None, "n": 0, "win": 0, "steps": [[1, .53, "nanti"]]},
            {"open": None, "n": 9, "win": 4, "steps": [
                [76, 40.09, "salah"], [161, 84.93, "kurang"]]},
            {"open": deal, "n": 35040, "win": 21000, "steps": [
                [6000, 3000., "salah"], [12345, 6424.57, "jalan"]]}):
        e.db.put("view", {**view, "martingale": {
            "start": 10000., "target": 1., "balance": 123456.78, "empty": 88,
            **now}})
        lines = ui.render(e.cfg, e.db, clock[0], cols).split("\n")
        assert {ui.width(x) for x in lines} == {44 if cols == 44 else 87}
        mine = [i for i, x in enumerate(lines) if "MARTINGALE" in x]
        assert len(mine) == 1 and "OTAK BOT" in lines[mine[0] + 4]


def test_setting_in_the_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MODE=paper\n")
    assert config.load(env).martingale == 1
    env.write_text("MODE=paper\nMARTINGALE=1\nMARTINGALE=0\n")
    assert config.load(env).martingale == 0
    env.write_text("MODE=paper\nMARTINGALE=0.5\n")
    assert config.load(env).martingale == .5
    example = (config.BASE / ".env.example").read_text()
    assert re.search(r"^MARTINGALE=1$", example, re.M)
