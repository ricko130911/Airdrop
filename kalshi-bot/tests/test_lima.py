"""Pasar 5 menit: jalurnya sendiri di samping pasar 15 menit."""
import datetime as dt
import json
from dataclasses import replace

import pytest
import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kbot import __main__ as cli, asli, config, engine, strategy as st, ui
from kbot.config import Config
from kbot.engine import LIMA
from kbot.kalshi import (Book, Kalshi, KalshiError, Market, coin_of, fee,
                         is_five)
from kbot.learner import Learner
from kbot.store import Store
from test_asli import CLEAR, LOSS, WIN, hp, past, twins  # noqa: F401
from test_bot import (FINE, FIVE, SER, T0, FakeApi, accepted,  # noqa: F401
                      clock, grid, live_trades, make, play, span)

BTC, ETH = "KXBTC15M", "KXETH15M"
UNIT = .93 + .07 * .93 * .07  # harga satu kontrak di buku CLEAR


class Rounds(FakeApi):
    """Ronde berganti menurut jam, dan hasilnya langsung ada."""
    win, key, key_error = "yes", None, "belum diisi"

    def __init__(self):
        super().__init__()
        self.answers = {}  # nasib tiap order menurut nomornya sendiri

    def buy(self, *order):
        self.answers[order[4]] = super().buy(*order)
        return self.answers[order[4]]

    def outcome(self, t, side, cid):
        return self.answers[cid]

    def mk(self, s, k=None):
        n = span(s)
        k = int((clock[0] - T0) // n) if k is None else k
        end = T0 + (k + 1) * n
        done = clock[0] >= end
        t = f"{s}-{k + 1}"
        return Market(t, t, end - n, end, 100.0,
                      "finalized" if done else "active",
                      self.win if done else "", 2, 2, "BTC", *grid(s))

    def market(self, t):
        s, k = t.split("-")
        return self.mk(s, int(k) - 1)


@pytest.fixture
def lima(make, monkeypatch):  # noqa: F811
    """BTC dan ETH 15 menit, BTC 5 menit; semuanya hampir pasti naik."""
    monkeypatch.setitem(SER, FIVE, ("BTC", True))
    monkeypatch.setitem(SER, ETH, ("ETH", True))

    def f(book=CLEAR, **kw):
        e = make(**{"only": "BTC,ETH", "mode": "live", "key_id": "k",
                    "key_path": "p", "trial_usd": 14, "trial_from": T0,
                    "trial_five": 2.0, **kw})
        e.api = Rounds()
        e.api.book = book
        return e
    return f


def fresh(e):
    """Kosongkan catatan uji sebelumnya di database yang sama."""
    for table in ("trades", "signals", "samples", "markets", "kv"):
        e.db.q(f"DELETE FROM {table}")


def paper(e, *a):
    return [r[0] for r in e.db.q("SELECT ticker FROM trades WHERE mode='paper' "
                                 "ORDER BY ts, ticker")]


def tickers(e):
    return [t for t, *_ in e.api.orders]


# --- mengenali serinya ---
@pytest.mark.parametrize("series,coin,five", [
    ("KXBTC15M", "BTC", False), ("KXBTC5M", "BTC5m", True),
    ("KXCRYPTOLEAD15M", "CRYPTOLEAD", False), ("KXETH5M", "ETH5m", True),
    ("KXUSDJPY15M", "USDJPY", False), ("KXBTCD", "BTCD", False)])
def test_series_names(series, coin, five):
    assert coin_of(series) == coin
    assert is_five(f"{series}-26DEC290920-20") is five


def test_finds_five_and_fifteen_minute_series(monkeypatch):
    def s(ticker, freq, source="CF Benchmarks", fees="quadratic"):
        return {"ticker": ticker, "frequency": freq, "fee_type": fees,
                "fee_multiplier": 1, "settlement_sources": [{"name": source}]}
    found = {
        "Crypto": [s("KXBTC15M", "fifteen_min"), s("KXBTC5M", "five_min"),
                   s("KXBTC5MTEST", "five_min"), s("KXBTCD", "hourly"),
                   s("KXETH5M", "five_min", fees="flat")],
        "Commodities": [s("KXGOLD15M", "fifteen_min", "Pyth"),
                        s("KXGOLD5M", "five_min", "Pyth")],
        "Financials": None}
    k, asked = Kalshi(), []

    def call(method, path, params=None, **kw):
        asked.append(params["category"])
        return {"series": found[params["category"]]}
    monkeypatch.setattr(k, "_call", call)
    base = {"rate": .07, "avg60": True, "src": "BTC"}
    assert k.short_series() == [
        {**base, "ticker": "KXBTC15M", "coin": "BTC", "mins": 15},
        {**base, "ticker": "KXBTC5M", "coin": "BTC5m", "mins": 5},
        {"ticker": "KXGOLD15M", "coin": "GOLD", "src": "GOLD", "rate": .07,
         "mins": 15, "avg60": False}]
    assert asked == list(found)


# --- harga yang diterima Kalshi ---
def bands(*steps):
    """price_ranges seperti jawaban Kalshi: (dari, sampai, kelipatan)."""
    return [{"start": f"{a:.4f}", "end": f"{b:.4f}", "step": f"{c:.4f}"}
            for a, b, c in steps]


GRIDS = {
    "linear_cent": bands((0, 1, .01)),
    "deci_cent": bands((0, 1, .001)),
    "tapered_deci_cent": bands((0, .1, .001), (.1, .9, .01), (.9, 1, .001)),
    "center_half_edge_quint_cent": bands((0, .1, .002), (.1, .9, .005),
                                         (.9, 1, .002)),
    "center_deci_edge_centi_cent": bands((0, .01, .0001), (.01, .99, .001),
                                         (.99, 1, .0001)),
    "hanya halus di atas 50 sen": bands((0, .5, .01), (.5, 1, .001)),
    "tidak disebut": []}


def market(ranges, ticker="KXBTC5M-26DEC291000-00"):
    return Market.parse({
        "ticker": ticker, "event_ticker": "E", "status": "active",
        "open_time": "2026-12-29T14:55:00Z", "price_ranges": ranges,
        "close_time": "2026-12-29T15:00:00Z", "exchange_index": 2})


@pytest.mark.parametrize("name", GRIDS)
def test_price_is_rounded_to_one_the_exchange_accepts(name):
    """Yang tertinggi di antara semua harga sah yang tidak lebih mahal."""
    m = market(GRIDS[name])
    valid = {round(float(b["start"]) + i * float(b["step"]), 4)
             for b in GRIDS[name] or bands((0, 1, .01))
             for i in range(round((float(b["end"]) - float(b["start"]))
                                  / float(b["step"])) + 1)}
    for i in range(10001):
        price = i / 10000
        assert m.snap("yes", price) == max(x for x in valid if x <= price)
        no = m.snap("no", price)
        assert round(1 - no, 4) == min(x for x in valid
                                       if x >= round(1 - price, 4))
    assert m.snap("yes", .1 + .2) == m.snap("no", .1 + .2) == .3


@pytest.mark.parametrize("p,limit", [(.951, .947), (.049, .94)])
def test_each_side_is_rounded_on_its_own(p, limit):
    """NO 94,7 sen = YES 5,3 sen, yang di sini tidak sah."""
    m = market(GRIDS["hanya halus di atas 50 sen"])
    asks = [[(.93, 1000)], [(.08, 1000)]]
    s = st.decide(Book(*asks if p > .5 else asks[::-1]), p, 0,
                  Config(**st.SURE), .07, 100, 10, m.snap)
    assert s.price == limit


@pytest.mark.parametrize("p,ask,five,eth", [
    (.951, .93, .94, .947), (.953, .94, .94, .949), (.96, .93, .95, .95)])
@pytest.mark.parametrize("up", [True, False])
def test_order_price_is_valid_in_both_markets(lima, up, p, ask, five, eth):
    """Kalshi menolak 94,7 sen di pasar 5 menit, tapi menerimanya di ETH."""
    asks = [[(ask, 1000)], [(round(1.01 - ask, 2), 1000)]]
    side = "yes" if up else "no"
    e = lima(Book(*asks if up else asks[::-1]), trial_bet=10., trial_now=1)
    e.api.win = side
    for b in e.brains.values():
        b.predict = lambda x: (p if up else 1 - p, 0)
    play(e, T0 + 750, 80)
    assert sorted((t, s, price) for t, s, _, price in e.api.orders) == [
        (f"{FIVE}-3", side, five), (f"{ETH}-1", side, eth)]
    assert e.refused is None and e.sent["filled"] == 2


@pytest.mark.parametrize("on", [True, False])
def test_simulation_buys_as_many_as_real_money(lima, on):
    """$1,9 cukup untuk dua kontrak di batas 94 sen, tapi tidak di 94,7."""
    e = lima(only="BTC5M", trial_five=1.9)
    e.brains[LIMA].predict = lambda x: (.951, 0)
    e.permit = lambda m, g: (on, "diuji")
    play(e, T0 + 178, 8)
    assert len(e.api.orders) == on
    assert [(r["mode"], r["count"]) for r in e.db.q(
        "SELECT * FROM trades ORDER BY mode")] == [("live", 2)] * on + [
        ("paper", 2)]


@pytest.mark.parametrize("ask,got", [(.94, .94), (.95, None), (.92, .92)])
def test_small_move_while_the_order_is_on_its_way(lima, ask, got):
    """Batasnya 94 sen: naik ke situ masih dibeli, lebih dari itu tidak."""
    e = lima(only="BTC5M")
    e.brains[LIMA].predict = lambda x: (.951, 0)
    buy = e.api.buy

    def moved(*order):
        e.api.book = Book([(ask, 1000)], [(round(1.01 - ask, 2), 1000)])
        return buy(*order)
    e.api.buy = moved
    play(e, T0 + 178, 8)
    real, fake = twins(e)
    assert real == fake
    assert [r[3] for r in real] == pytest.approx([got] if got else [])


@pytest.mark.parametrize("only,want", [
    ("BTC", {BTC, FIVE}), ("btc5m", {FIVE}), ("ETH", {ETH}),
    (" eth , BTC5M ", {ETH, FIVE}),
    ("", {BTC, ETH, FIVE, "KXGOLD15M", "KXCRYPTOLEAD15M"})])
def test_only_picks_series(lima, only, want):
    e = lima(only=only)
    assert set(e.series) == want
    assert set(e.brains) == {e.group(t) for t in want}


def test_list_saved_by_an_older_version_still_works(lima):
    """Daftar simpanan lama tidak punya kolom `src` dan `mins`."""
    old = [{"ticker": t, "rate": .07, "coin": c, "avg60": a}
           for t, c, a in ((BTC, "BTC", True), ("KXGOLD15M", "GOLD", False))]
    e = lima(only="BTC")
    (s,) = e.wanted(old)
    assert (s["ticker"], s["src"], s["mins"]) == (BTC, "BTC", 15)
    e.db.put("series", old)
    down = engine.Engine(e.cfg, FakeApi(), e.prices, e.db, e.seeds)

    def broken():
        raise requests.ConnectionError
    down.api.short_series = broken
    down.start()
    assert set(down.series) == {BTC} and down.group(BTC) == "kripto"


# --- harga dan data dipakai bersama ---
def test_one_price_source_per_coin(lima):
    e, asked = lima(), []
    assert e.assets[BTC] is e.assets[FIVE] is not e.assets[ETH]
    assert set(e.index.values()) == {e.assets[BTC], e.assets[ETH]}
    px, flow = e.prices.prices, e.prices.flow
    e.prices.prices = lambda coins: asked.append(sorted(coins)) or px(coins)
    e.prices.flow = lambda coin: asked.append(coin) or flow(coin)
    e.do_ticks()
    e.do_flow()
    assert asked == [["BTC", "ETH"], "BTC", "ETH"]


def test_history_is_fetched_once_per_coin(lima, monkeypatch):
    seen = []
    closes = lima().prices.closes
    monkeypatch.setattr("test_bot.FakePrices.closes",
                        lambda self, coin: seen.append(coin) or closes(coin))
    lima()
    assert sorted(seen) == ["BTC", "ETH"]


@pytest.mark.parametrize("at,every", [
    (100, 15), (240, 3), (320, 15), (550, 3), (640, 15), (850, 3)])
def test_official_average_is_asked_once_per_coin(lima, at, every):
    """Lebih sering di menit terakhir ronde 5 menit maupun 15 menit."""
    e, asked = lima(only="BTC"), []
    live = e.api.live
    e.api.live = lambda event: asked.append(event) or live(event)
    play(e, T0 + at, 1)
    asked.clear()
    e.live_at.clear()
    play(e, T0 + at, 31)
    assert asked == [f"{BTC}-1"] * (30 // every + 1)  # yang masih lama buka


def test_new_rounds_are_found_every_five_minutes(lima):
    e, seen = lima(only="BTC"), []
    for i in range(3):
        play(e, T0 + 300 * i + 1, 8)
        seen.append(sorted(e.rows)[-1])
        assert {m.ticker for m in e.open_markets(clock[0])} == {
            f"{BTC}-1", f"{FIVE}-{i + 1}"}
    assert seen == [f"{FIVE}-{i}" for i in (1, 2, 3)]


def test_missing_five_minute_market_is_looked_for_all_the_time(lima):
    """Tiap 2 detik di menit pertama, sesudah itu tiap 20 detik."""
    e, asked = lima(only="BTC5M"), []
    e.api.closed, scan = {FIVE}, e.api.markets
    e.api.markets = lambda s, *a: asked.append(clock[0] - T0) or scan(s, *a)
    play(e, T0 + 10, 600)
    assert asked == [*range(10, 60, 2), *range(60, 300, 20),
                     *range(300, 360, 2), *range(360, 600, 20),
                     *range(600, 610, 2)]


# --- otak sendiri ---
def test_own_brain_starts_as_a_copy_of_the_crypto_brain(lima):
    wise = Learner()
    wise.n, wise.steps, wise.scale, wise.w[1] = 5000, 60000, 1.1, .2
    e = lima()
    fresh(e)
    e = lima(seeds={"edition": 1, "until": T0 - 900, "scores": {},
                    "brains": {"kripto": wise.state()}})
    a, b = e.brains["kripto"].state(), e.brains[LIMA].state()
    assert (a["n"], a["steps"], b["n"], b["steps"]) == (5000, 60000, 0, 0)
    for k in ("w", "P", "A", "B", "b", "scale", "scale_var"):
        assert a[k] == b[k], k
    assert e.trained[FIVE] == 0 and e.group(FIVE) == LIMA


def test_brains_learn_separately_and_survive_a_restart(lima):
    e = lima(book=Book([(.60, 1000)], [(.41, 1000)]))
    before = e.brains["kripto"].state()
    play(e, T0 - 20, 330)
    five, main = e.brains[LIMA], e.brains["kripto"]
    assert (five.n, five.steps) == (1, 4) and five.w != before["w"]
    assert main.n == 0 and main.w == before["w"]  # belum ada ronde yang tutup
    assert e.scores[FIVE].n == 1 and e.scores[BTC].n == 0
    noted = e.db.q("SELECT ts FROM samples WHERE ticker=?", f"{FIVE}-1")
    assert [round(T0 + 300 - r["ts"]) for r in noted] == [285, 239, 179, 119, 59]
    again = lima()
    assert again.brains[LIMA].state() == five.state()
    assert again.scores[FIVE].n == 1


def test_all_five_minute_rounds_are_learned_again_with_a_new_seed(lima):
    """Bekal di repo tidak memuat ronde 5 menit, setua apa pun rondenya."""
    e = lima(book=Book([(.60, 1000)], [(.41, 1000)]))
    play(e, T0 + 1, 310)
    e = lima(seeds={"edition": 9, "until": T0 + 9e5, "scores": {},
                    "brains": {"kripto": Learner().state()}})
    assert (e.brains[LIMA].n, e.brains["kripto"].n) == (1, 0)
    assert e.db.get(f"brain:{LIMA}")["n"] == 1


# --- cara membeli ---
def test_buys_like_the_sure_mode_with_its_own_stake(lima):
    e = lima(only="BTC")
    play(e, T0 + 100, 80)
    assert e.api.orders == [] and e.rows[f"{FIVE}-1"]["why"] == "awal"
    play(e, T0 + 180, 60)
    assert e.api.orders == [(f"{FIVE}-1", "yes", 2, .95)]
    assert e.rows[f"{FIVE}-1"]["why"] == "masuk"
    real, sim = twins(e)
    assert real == [t for t in sim if t[0].startswith(FIVE)]
    play(e, T0 + 301, 5)
    assert e.db.total("live") == pytest.approx(2 - 2 * .93 - fee(.93, 2))
    t = e.trial()["five"]
    assert (t["n"], t["win"], t["bet"], t["state"]) == (1, 1, 2, "aktif")
    assert t["total"] == e.db.total("live") == e.trial()["total"]


@pytest.mark.parametrize("book,why", [
    (Book([(.85, 1000)], [(.16, 1000)]), "batas"),
    (Book([(.93, 1000)], [(.12, 1000)]), "lebar"),
    (Book([(.05, 1000)], [(.96, 1000)]), "ragu")])
def test_same_limits_as_the_sure_mode(lima, book, why):
    e = lima(book, only="BTC5M")
    play(e, T0 + 170, 80)
    assert e.api.orders == [] and e.rows[f"{FIVE}-1"]["why"] == why


def test_skips_a_price_that_just_jumped(lima):
    e = lima(only="BTC5M")
    e.api.tape = [.92]
    play(e, T0 + 150, 45)
    assert e.api.orders == [] and e.rows[f"{FIVE}-1"]["why"] == "naik"
    e.api.tape = [.93]
    play(e, T0 + 205, 10)
    assert tickers(e) == [f"{FIVE}-1"]


@pytest.mark.parametrize("sure", [0, st.OFTEN, .95])
def test_rules_do_not_follow_the_15_minute_choice(lima, sure):
    e = lima(trial_bet=10., trial_sure=sure, trial_now=1)
    assert {k: getattr(e.quick, k) for k in st.SURE} == st.SURE
    assert e.rules(LIMA) is e.quick and e.rules("kripto") is e.cfg
    assert e.cfg.min_sure == (sure or .95)


@pytest.mark.parametrize("kw", [
    {"mode": "paper", "trial_usd": 0, "trial_five": 0}, {"trial_five": 0},
    {"trial_five": 0, "trial_bet": 10., "trial_now": 1}])
def test_only_simulated_until_it_is_switched_on(lima, kw):
    """Sesudah `kbot perbarui` saja, uang aslinya tetap seperti sebelumnya."""
    e = lima(**kw)
    play(e, T0 + 150, 100)
    assert not any(is_five(t) for t in tickers(e))
    (r,) = e.db.q("SELECT * FROM trades WHERE ticker=?", f"{FIVE}-1")
    assert (r["mode"], r["count"]) == ("paper", 2)
    if e.trial():
        assert e.trial()["five"] is None
        assert e.permit(e.api.mk(FIVE), LIMA) == (
            False, "uang asli tidak dinyalakan di jalur ini")
    if kw.get("trial_bet"):  # yang 15 menit tidak berubah
        play(e, T0 + 760, 40)
        assert e.api.orders == [(f"{ETH}-1", "yes", 10, .95)]


def test_both_lanes_buy_in_rounds_that_close_together(lima):
    """Ronde 5 menit ketiga tutup bersama ronde 15 menit."""
    e = lima(trial_bet=10., trial_now=1)
    play(e, T0 + 750, 80)
    assert sorted(e.api.orders) == [(f"{FIVE}-3", "yes", 2, .95),
                                    (f"{ETH}-1", "yes", 10, .95)]
    assert e.rows[f"{BTC}-1"]["why"] == "ramai"
    e = lima(trial_bet=10., trial_now=1)  # menyala lagi: tidak membeli dua kali
    assert e.used == {(True, T0 + 900), (False, T0 + 900)}
    e.traded.clear()
    play(e, T0 + 832, 20)
    assert e.api.orders == []


@pytest.mark.parametrize("bought,blocked", [(FIVE, FIVE), (ETH, ETH)])
def test_restart_remembers_the_lane(lima, bought, blocked):
    e = lima(trial_bet=10., trial_now=1)
    e.used = {(is_five(bought), T0 + 900)}
    clock[0] = T0 + 700
    shut = {s for s in (FIVE, ETH)
            if e.closed(e.api.mk(s), e.group(s)) == "ronde"}
    assert shut == {blocked}


def test_one_purchase_per_round_when_more_coins_open(lima, monkeypatch):
    """Kalau Kalshi membuka ETH 5 menit, modalnya tidak jadi dua kali."""
    monkeypatch.setitem(SER, "KXETH5M", ("ETH", True))
    e = lima(only="BTC5M,ETH5M")
    play(e, T0 + 170, 80)
    assert len(e.api.orders) == 1
    assert {r["why"] for r in e.rows.values()} == {"masuk", "ronde"}


# --- uang asli: batas rugi, jeda, dan pasar 15 menit ---
@pytest.mark.parametrize("group,state", [
    ([], "aktif"), ([WIN], "aktif"), ([LOSS], "jeda"),
    ([WIN] * 18 + [LOSS], "jeda"), ([WIN] * 20 + [LOSS], "aktif"),
    ([LOSS] + [WIN] * 18, "jeda"), ([LOSS] + [WIN] * 20, "aktif"),
    ([LOSS] * 9 + [WIN] * 30, "aktif")])
def test_brake(group, state):
    got, why = st.quick_gate(list(enumerate(group)))
    assert got == state
    assert why == ("aktif" if state == "aktif" else
                   f"jeda: {len(group)} pembelian terakhir rugi")


def test_pauses_after_a_loss_and_continues_by_itself(lima):
    e = lima(only="BTC")
    e.api.win = "no"
    play(e, T0 + 170, 140)
    assert e.db.total("live") == pytest.approx(-2 * UNIT, abs=1e-3)
    assert e.ready5 == ("jeda", "jeda: 1 pembelian terakhir rugi")
    assert e.trial()["five"]["state"] == "jeda"
    e.api.win = "yes"
    play(e, T0 + 470, 140)
    assert tickers(e) == [f"{FIVE}-1"]  # ronde kedua hanya simulasi
    assert paper(e)[-1] == f"{FIVE}-2"
    e.returns[FIVE] += [(T0 + 700, WIN)] * 25
    e.judge()
    play(e, T0 + 770, 60)
    assert tickers(e) == [f"{FIVE}-1", f"{FIVE}-3"]
    assert e.ready5[0] == "aktif"


def test_brake_does_not_touch_the_15_minute_lane(lima):
    e = lima(trial_bet=10., trial_now=1)
    e.returns[FIVE] = [(1, LOSS)]
    e.returns[ETH] = [(1, WIN)]
    e.judge()
    assert (e.ready5[0], e.ready[0]) == ("jeda", "aktif")
    play(e, T0 + 750, 80)
    assert tickers(e) == [f"{ETH}-1"]
    assert e.trial()["state"] == "aktif"


def test_results_of_the_15_minute_lane_do_not_pause_it(lima):
    e = lima(trial_bet=10., trial_now=0)
    e.returns[ETH] = [(i, LOSS) for i in range(40)]
    e.judge()
    assert (e.ready5[0], e.ready[0]) == ("aktif", "jeda")
    play(e, T0 + 750, 80)
    assert tickers(e) == [f"{FIVE}-3"]


@pytest.mark.parametrize("lost,count", [(0, 2), (12.2, 1), (13.2, 0)])
def test_loss_limit_is_shared(lima, lost, count):
    """Rugi di pasar mana pun mengurangi batas yang sama."""
    e = lima()
    if lost:
        past(e, -lost)
    play(e, T0 + 170, 60)
    assert [n for _, _, n, _ in e.api.orders] == ([count] if count else [])
    assert e.db.total("live", T0) - e.db.open_risk("live") >= -14
    if not count:
        assert e.trial()["five"]["why"] == "berhenti: batas rugi tercapai"


@pytest.mark.parametrize("usd", [3, 11, 14])
def test_two_lanes_together_never_pass_the_limit(lima, usd):
    e = lima(trial_usd=usd, trial_bet=10., trial_now=1)
    e.api.win = "no"
    for i in range(6):
        e.returns = {t: [] for t in e.returns}  # rem dilepas: hanya batas rugi
        e.judge()
        play(e, T0 + 900 * i + 750, 60)
        assert e.db.total("live", T0) - e.db.open_risk("live") >= -usd
        play(e, T0 + 900 * i + 901, 4)
    assert e.db.total("live") >= -usd
    assert {is_five(t) for t in tickers(e)} == {True, False}


def test_only_the_five_minute_lane_can_use_real_money(lima):
    """TRIAL_MAIN=0 tanpa mode yakin: pasar 15 menit simulasi biasa."""
    e = lima(trial_main=0)
    assert e.stake is None and e.cfg.min_sure == 0
    e.returns[BTC] = list(enumerate([.5, -.3] * 110))
    e.judge()
    assert e.gates[BTC][0] and not e.permit(e.api.mk(BTC), "kripto")[0]
    play(e, T0 + 170, 60)
    e.api.book = Book([(.50, 1000)], [(.51, 1000)])
    play(e, T0 + 300, 130)
    assert tickers(e) == [f"{FIVE}-1"]
    assert any(t.startswith(BTC) for t in paper(e))
    t = e.trial()
    assert not t["main"] and t["state"] == t["five"]["state"]


@pytest.mark.parametrize("grow,count", [(0, 10), (1, 2)])
def test_sure_mode_is_still_simulated_without_real_money(lima, grow, count):
    """Uang aslinya pindah ke 5 menit; cara di 15 menit dan buktinya tetap."""
    first = lima(trial_bet=10., trial_now=1, trial_grow=grow).sim
    clock[0] = T0 + 50
    e = lima(trial_main=0, trial_bet=10., trial_now=1, trial_grow=grow)
    assert e.sim == first and e.cfg.min_sure == .95
    play(e, T0 + 750, 80)
    assert tickers(e) == [f"{FIVE}-3"]
    assert {r["ticker"]: r["count"] for r in e.db.q(
        "SELECT * FROM trades WHERE mode='paper'")} == {
            f"{FIVE}-3": 2, f"{ETH}-1": count}
    assert e.rows[f"{BTC}-1"]["why"] == "ramai"
    # Dasbornya hanya menyebut yang memakai uang asli.
    past(e, 3.0, T0 + 5)
    t = e.trial()
    assert (t["main"], t["bet"], t["grow"], t["n"]) == (False, 0, 0, 1)
    assert t["left"] == 14
    assert "mode yakin" not in "".join(ui.trial(t))


def test_stopping_sure_mode_from_the_command(lima, cmd):
    """`kbot simulasi yakin`: dari .env sampai ke order sungguhan."""
    def engine():
        c = config.load(cmd.env)
        return lima(**{k: getattr(c, k) for k in vars(c)
                       if k.startswith(("trial", "martingale")) or k == "mode"})
    running(cmd.env, trial_five=2)
    e = engine()
    e.api.win = "no"
    play(e, T0 + 750, 60)
    assert set(tickers(e)) == {f"{ETH}-1", f"{FIVE}-3"}
    cmd.five(call=asli.stop_sure)
    clock[0] = T0 + 820
    e = engine()  # posisi yang sudah terbeli tetap diselesaikan
    e.api.win = "no"
    play(e, T0 + 830, 80)
    assert e.api.orders == []
    lost = {r["ticker"]: r["pnl"] for r in e.db.q(
        "SELECT * FROM trades WHERE mode='live'")}
    assert set(lost) == {f"{ETH}-1", f"{FIVE}-3"} and max(lost.values()) < -1
    e.returns = {t: [] for t in e.returns}  # rem simulasi di 5 menit dilepas
    e.judge()
    e.api.win = "yes"
    play(e, T0 + 910, 900)
    assert tickers(e) and all(is_five(t) for t in tickers(e))
    sims = {r["ticker"]: r["count"] for r in e.db.q(
        "SELECT * FROM trades WHERE mode='paper'")}
    assert sims[f"{ETH}-1"] == sims[f"{ETH}-2"] == 10  # uang mainannya tetap


@pytest.mark.parametrize("main,old,five,line", [
    (0, 0, 0, None), (0, 0, 2, None), (1, 0, 0, "5 menit: belum ada yang selesai"),
    (0, 4, 0, "5 menit: belum ada yang selesai"),
    (0, 4, 2, "5 menit 2 selesai, 1 menang -$1.41"),
    (1, 4, 2, "5 menit 2 selesai, 1 menang -$1.41")])
def test_results_of_the_lane_are_not_mixed_with_the_others(
        lima, main, old, five, line):
    """Jumlah di bawahnya menghitung semua pasar selama uji ini."""
    e = lima(trial_main=main, trial_bet=10., trial_now=1)
    for i in range(old):
        past(e, .49 + i / 1000)
    for v in (.5, -1.91)[:five]:
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',2,.94,0,.96,"
               "'filled',?)", str(v), f"{FIVE}-{v}", T0 + 9, v)
    text = [ui.ANSI.sub("", x).strip() for x in ui.trial(e.trial())]
    assert [x for x in text if x.startswith("5 menit")] == [line] * bool(line)
    assert all(len(x) <= ui.W - 3 for x in text)


def test_proof_of_each_lane_is_separate(lima):
    """Mengganti cara membeli di 15 menit tidak menghapus bukti di 5 menit."""
    e = lima()
    first = dict(e.sim)
    clock[0] = T0 + 50
    e = lima(trial_bet=10.)
    assert e.sim["proof5"] == first["proof5"] and e.sim["proof"] == T0 + 50
    e.db.put("sim", {**e.sim, "rule5": "lama"})
    clock[0] = T0 + 60
    e = lima(trial_bet=10.)
    assert (e.sim["proof"], e.sim["proof5"]) == (T0 + 50, T0 + 60)
    for t in (f"{FIVE}-1", f"{ETH}-1"):
        for ts, ret in ((T0 + 55, WIN), (T0 + 65, LOSS)):
            e.db.q("INSERT INTO markets(ticker,close_ts,result) "
                   "VALUES(?,?,'yes')", f"{t}{ts}", ts)
            e.db.q("INSERT INTO signals VALUES(?,?,'yes',.9,.95,?)", f"{t}{ts}",
                   ts, ret)
    e = lima(trial_bet=10.)
    assert [v for _, v in e.returns[FIVE]] == [LOSS]
    assert [v for _, v in e.returns[ETH]] == [WIN, LOSS]


@pytest.mark.parametrize("proof,proof5,counted", [
    (T0 + 250, T0, True), (T0, T0 + 250, False)])
def test_result_counts_for_its_own_proof(lima, proof, proof5, counted):
    """Dibeli sebelum buktinya mulai lagi, selesai sesudahnya."""
    e = lima(only="BTC5M")
    play(e, T0 + 150, 60)
    e.sim.update(proof=proof, proof5=proof5)
    play(e, T0 + 300, 5)
    assert e.db.tally("live") == (1, 1)
    assert len(e.returns[FIVE]) == counted


def scans(e, monkeypatch, start, secs, late=0):
    """Pasar yang dicari tiap detik: [(detik, seri)]. Kalshi baru menampilkan
    ronde baru `late` detik sesudah dibuka."""
    asked, real = [], e.api.markets

    def markets(series, *a):
        asked.append((clock[0] - T0, series))
        if series in e.api.closed or clock[0] % span(series) < late:
            return [], ""
        return real(series, *a)
    monkeypatch.setattr(e.api, "markets", markets)
    for t in range(secs):
        clock[0] = start + t
        e.do_markets()
    return asked


def closed_markets(monkeypatch, n=40):
    rest = [f"KXLIBUR{i}15M" for i in range(n)]
    for t in rest:
        monkeypatch.setitem(SER, t, (t, False))
    return rest


@pytest.mark.parametrize("late", [0, 6, 20])
def test_new_round_is_found_before_closed_markets(lima, monkeypatch, late):
    rest = closed_markets(monkeypatch)
    e = lima(only="")
    e.api.closed = set(rest)
    scans(e, monkeypatch, T0 + 200, 100)
    e.scan_at.update(dict.fromkeys(rest, 0))  # semuanya minta giliran juga
    asked = scans(e, monkeypatch, T0 + 300, late + 5, late)
    at = [t for t, x in asked if x == FIVE]
    assert at[0] == 300 and at[-1] <= 300 + late + 1
    # Tidak menunggu jawaban pasar yang libur.
    assert [x for t, x in asked if t == 300] == [FIVE]
    assert any(m.ticker == f"{FIVE}-2" for m in e.open_markets(clock[0]))
    # Yang libur tetap kebagian giliran di sela-selanya.
    assert {x for t, x in asked} >= set(rest[:12]) or late == 0


def test_shortest_round_is_found_first(lima, monkeypatch):
    """Semua pasar berganti ronde bersamaan, 12 dicari sekali jalan."""
    closed_markets(monkeypatch)
    monkeypatch.delitem(SER, FIVE)
    monkeypatch.setitem(SER, FIVE, ("BTC", True))  # terakhir di daftar Kalshi
    e = lima(only="")
    scans(e, monkeypatch, T0 + 880, 20)
    asked = scans(e, monkeypatch, T0 + 900, 6)
    # Kedua belasnya berangkat serentak, jadi urutan di antaranya acak.
    assert (900, FIVE) in asked[:12] and len(asked) == len(e.series) > 12


def test_closed_markets_wait_for_the_quiet_part_of_a_round(lima, monkeypatch):
    """Dicari di awal ronde 15 menit dan di tengah ronde 5 menit saja."""
    rest = closed_markets(monkeypatch)
    e = lima(only="")
    e.api.closed = set(rest)
    asked = scans(e, monkeypatch, T0 + 10, 1800)
    for x in rest:
        at = [t for t, y in asked if y == x][1:]
        assert len(at) == 8 and all(
            90 <= t % 300 < 100 or 5 <= t % 900 < 12 for t in at), at


@pytest.mark.parametrize("start,late", [
    (0, 1), (0, 3), (2, 6), (5, 8), (300, 1), (301, 9), (400, 0),
    (-1, 2), (-15, 4), (-40, 1)])
def test_restart_at_the_change_of_a_round_finds_every_market(
        lima, monkeypatch, start, late):
    """Bot dinyalakan sebelum Kalshi menampilkan ronde barunya: pasar kripto
    muncul paling lambat 2 detik sesudahnya, bukan 6 menit kemudian."""
    e, found = lima(only=""), {}
    scans(e, monkeypatch, T0 + 900 + start, 0, late)
    for t in range(start, start + 120):
        clock[0] = T0 + 900 + t
        e.do_markets()
        for m in e.open_markets(clock[0]):
            if m.open_ts >= T0 + 900:  # bukan ronde yang lama
                found.setdefault(m.series, t)
    slow, half = max(start, late) + 2, max(start, 0) // 300 * 300
    crypto = {s for s in e.series if e.series[s]["avg60"]}
    assert crypto > {BTC, ETH, FIVE} and set(found) == set(e.series)
    # 5 menit: tiap ronde baru muncul `late` detik sesudah dibuka.
    assert all(found[s] <= slow for s in crypto if s != FIVE), found
    assert found[FIVE] <= max(start, half + late) + 2
    # Emas dan lainnya: paling lambat di detik ke-90.
    assert all(found[s] <= max(slow, 95) for s in e.series if s != FIVE), found


def test_market_lists_are_asked_at_a_new_address(monkeypatch):
    """Alamat yang sama dijawab Kalshi dengan jawaban yang lama."""
    k, asked = Kalshi(), []
    monkeypatch.setattr(engine.time, "time", lambda: clock[0])
    monkeypatch.setattr(k, "_call", lambda method, path, q, **kw: asked.append(
        (path, q.pop("limit"), str(q))) or {"markets": []})
    for t in range(1800):
        clock[0] = T0 + t
        k.markets(BTC, "open", 20)
        k.by_tickers(["a", "b"])
    for least, got in (20, asked[::2]), (2, asked[1::2]):
        n = [x for _, x, _ in got]
        assert min(n) == least and max(n) <= 1000  # batas dari Kalshi
        assert len({(path, q) for path, _, q in got}) == 1
        assert all(len(set(n[i:i + 60])) == 60 for i in range(0, 1800, 60))


@pytest.mark.parametrize("start", [-600, 0, 1, 3])
@pytest.mark.parametrize("late", [2, 4])
def test_new_round_is_found_although_kalshi_keeps_old_answers(
        lima, monkeypatch, start, late):
    """Jawaban /markets disimpan 15 detik per alamat, seperti aslinya: bot
    yang terus menyala dan yang baru dinyalakan sama cepatnya."""
    e, k, kept, found = lima(only="BTC,ETH,BTC5M"), Kalshi(), {}, {}

    def call(method, path, q, **kw):
        at, answer = kept.get(str(q), (0, None))
        if clock[0] - at >= 15:
            n = span(q["series_ticker"])
            start = (clock[0] - late) // n * n
            answer = {"markets": [{
                "ticker": f"{q['series_ticker']}-{start:.0f}",
                "event_ticker": "x", "floor_strike": 100, "status": "active",
                "strike_type": "greater_or_equal",
                **{x: dt.datetime.fromtimestamp(t, dt.UTC).isoformat()
                   for x, t in (("open_time", start),
                                ("close_time", start + n))}}]}
            kept[str(q)] = clock[0], answer
        return answer
    monkeypatch.setattr(k, "_call", call)
    monkeypatch.setattr(e.api, "markets", k.markets)
    for t in range(start, 40):
        clock[0] = T0 + 900 + t
        e.do_markets()
        for m in e.open_markets(clock[0]):
            if m.open_ts == T0 + 900:
                found.setdefault(m.series, t)
    assert set(found) == {BTC, ETH, FIVE}
    assert max(found.values()) <= max(start, late) + 2, found


def test_refused_search_is_not_waited_for(lima, monkeypatch):
    """Terlalu banyak permintaan: pasar lain tidak ikut menunggu. Yang ditolak
    dicari lagi 2 detik kemudian, atau langsung dengan kuota akun sendiri."""
    e, k, sent = lima(), Kalshi(), []

    def request(method, url, headers=None, **kw):
        sent.append(bool(headers))
        assert kw["params"]["limit"] >= 20  # satu seri bisa berisi 10 pasar
        r = requests.Response()
        r.status_code, r._content = (200, b'{"markets":[]}') if headers else (
            429, b"too_many_requests")
        return r
    monkeypatch.setattr(engine.time, "sleep", lambda s: pytest.fail("menunggu"))
    monkeypatch.setattr(k.http, "request", request)
    monkeypatch.setattr(e.api, "markets", k.markets)
    assert e._scan(BTC) is None and sent == [False]
    k.key_id, k.key = "k", Ed25519PrivateKey.generate()
    assert e._scan(BTC) == [] and sent == [False, False, True]


def test_dead_crypto_market_does_not_block_the_others(lima, monkeypatch):
    """Seri kripto yang tidak pernah punya pasar tidak memakan semua giliran."""
    rest = [f"KXMATI{i}15M" for i in range(10)]
    for t in rest:
        monkeypatch.setitem(SER, t, (t, True))
    e = lima(only="")
    e.api.closed = set(rest)
    asked = scans(e, monkeypatch, T0 + 900, 10)
    assert {m.series for m in e.open_markets(clock[0])} == set(e.series) - set(
        rest) and {BTC, ETH, FIVE, "KXGOLD15M"} <= {x for t, x in asked}


def test_failing_market_does_not_block_the_others(lima, monkeypatch):
    e = lima(only="")
    e.do_markets()
    asked, real = [], e.api.markets

    def markets(series, *a):
        asked.append(series)
        if series == FIVE:
            raise KalshiError(503, "x")
        return real(series, *a)
    monkeypatch.setattr(e.api, "markets", markets)
    e.api.closed = {"KXGOLD15M"}
    e.scan_at["KXGOLD15M"] = 0
    e.markets.pop("KXGOLD15M-1")
    clock[0] = T0 + 301
    for _ in range(4):
        e.do_markets()
        clock[0] += 1
    assert asked == [FIVE, "KXGOLD15M", FIVE]


def test_wallet_shows_the_crypto_shard_of_the_lane(lima):
    e = lima(only="BTC5M")
    play(e, T0 + 100, 2)
    e.wallet = (clock[0], 84.14, {0: 69.96, 2: 14.18})
    assert e.owned()["here"] == 14.18


def test_money_in_the_five_minute_lane_is_counted_by_name(tmp_path):
    db = Store(tmp_path / "x.db")
    for i, (t, pnl) in enumerate((("KXBTC5M-1", .1), ("KXBTC5M-2", -1.9),
                                  ("KXBTC15M-5M-1", 5), ("KXETH15M-1", 7),
                                  ("KXBTC5M-3", None))):
        db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',2,.9,0,.9,'filled',"
             "?)", str(i), t, i, pnl)
    assert db.total("live", 0, LIMA) == pytest.approx(-1.8)
    assert db.tally("live", 0, LIMA) == (2, 1) and db.tally("live") == (4, 3)
    assert db.total("live") == pytest.approx(10.2)
    assert db.tally("live", 1, LIMA) == (1, 0)


# --- seri baru dan bagian lain ---
def test_new_series_are_noticed_within_an_hour(lima, monkeypatch):
    e, asked = lima(only="BTC,ETH"), []
    look = e.api.short_series
    e.api.short_series = lambda: asked.append(clock[0] - T0) or look()
    e.api.cats = {"Crypto": ["lama"]}
    start = clock[0] - T0
    for s in range(0, 3 * 3600, 60):
        clock[0] = T0 + start + s
        if s == 4000 // 60 * 60:
            monkeypatch.setitem(SER, "KXETH5M", ("ETH", True))
            monkeypatch.setitem(SER, "KXSOL5M", ("SOL", True))
        e.do_series()
    assert [round(a - start) for a in asked] == [3600, 7200]
    assert e.api.cats == {} and e.more == {"KXETH5M"}  # SOL tidak dipilih


@pytest.mark.parametrize("more,at,checks,ends", [
    ({"KXETH5M"}, 330, {}, True), ({"KXETH5M"}, 310, {}, False),
    ({"KXETH5M"}, 470, {}, False), (set(), 330, {}, False),
    ({"KXETH5M"}, 330, {"x": 1}, False)])
def test_restarts_for_a_new_series_between_purchases(lima, monkeypatch, more,
                                                     at, checks, ends):
    e, steps = lima(web_port=0), []

    class Quiet:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            e.more, e.checks, clock[0] = more, checks, T0 + at

    def step():
        steps.append(1)
        if len(steps) > 3:
            raise KeyboardInterrupt
    monkeypatch.setattr("kbot.engine.threading.Thread", Quiet)
    e.wake.wait, e.step, e.publish = lambda s: None, step, lambda now: None
    if ends:
        assert e.run() is None and len(steps) == 1
    else:
        with pytest.raises(KeyboardInterrupt):
            e.run()


def test_every_market_is_judged_at_its_own_moment(lima):
    """Order di pasar pertama makan waktu; pasar kedua memakai jam terbaru."""
    e, seen = lima(), []
    play(e, T0 + 100, 2)

    def evaluate(m, now):
        seen.append(now)
        clock[0] += 1
    e.evaluate = evaluate
    start = clock[0]
    e.step()
    assert seen == [start, start + 1, start + 2]
    seen.clear()
    e.step(T0 + 100)
    assert seen == [T0 + 100] * 3


def test_five_minute_guesses_do_not_hide_blind_15_minute_markets(lima):
    e = lima(only="BTC")
    read = e.api.books
    e.api.books = lambda ts: {t: b if is_five(t) else Book([], [])
                              for t, b in read(ts).items()}
    play(e, T0 + 100, 5)
    assert e.guesses and "tebakan kripto" not in e.beats


# --- tampilan ---
@pytest.mark.parametrize("kw,first,second", [
    ({}, "aktif", None), ({"trial_bet": 10., "trial_now": 1}, "aktif", None),
    ({"trial_bet": 10., "trial_now": 0}, "tunggu", "aktif"),
    ({"trial_main": 0}, "aktif", None)])
def test_dashboards_show_the_lane(lima, kw, first, second):
    e = lima(only="", **kw)
    if not kw:
        e.returns[BTC] = [(i, .3) for i in range(100)]
        e.judge()
    play(e, T0 + 170, 140)
    e.publish(clock[0] + 9)
    d = json.loads(e.snap)
    t = d["stats"]["trial"]
    assert t["state"] == first and t["five"]["state"] == (second or first)
    assert d["stats"]["quick"]["min_sure"] == .95
    rows = {r["coin"]: r for r in d["rows"]}
    assert (rows["BTC5m"]["mins"], rows["BTC"]["mins"]) == (5, 15)
    assert rows["BTC5m"]["ticker"] == f"{FIVE}-2"
    assert rows["BTC5m"]["spot"] == rows["BTC"]["spot"]
    e.publish(clock[0] + 10)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 10, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert "KALSHI 15/5 MENIT" in text and "KRIPTO 15 MENIT (2)" in text
        assert "KOMODITAS·INDEKS·FOREX (1)" in text
        left = 300 - (clock[0] + 10 - T0) % 300
        assert f"5 MENIT · SISA 0{int(left // 60)}:{int(left % 60):02d}" in text
        only = "hanya " if kw.get("trial_main") == 0 else ""
        assert f"m {only}pasar 5 menit: $2 per pembelian" in text
        assert ("5 menit 1 selesai, 1 menang" in text) == (not only)
        assert "BTC5m" in text and ("5 menit aktif" in text) is bool(second)


def test_dashboard_says_why_the_lane_is_paused(lima):
    e = lima(only="BTC", trial_bet=10., trial_now=1, trial_five=2.5)
    e.returns[FIVE] = [(1, LOSS)]
    e.judge()
    play(e, T0 + 100, 3)
    e.publish(clock[0])
    e.publish(clock[0] + 1)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 1, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert "5 menit jeda: 1 pembelian terakhir rugi" in text
        assert "pasar 5 menit: $2.50 per pembelian" in text


def test_website_gets_the_brain_of_the_lane(lima):
    e = lima(only="")
    play(e, T0 + 170, 140)
    k = json.loads(e.brain)
    assert set(k["brains"]) == set(k["proof"]) == {"kripto", "lain", LIMA}
    assert k["coins"]["BTC5m"]["group"] == LIMA
    assert k["coins"]["BTC"]["group"] == "kripto"
    assert k["proof"][LIMA][0] == 1 and k["proof"]["kripto"][0] == 0
    assert set(e.history()) == {f"{BTC}-1", f"{ETH}-1", f"{FIVE}-2",
                                "KXGOLD15M-1", "KXCRYPTOLEAD15M-1"}


# --- perintah `kbot asli 5` ---
@pytest.fixture
def cmd(hp, monkeypatch):  # noqa: F811
    """Jalankan `kbot asli 5` dengan jawaban yang diketik pengguna."""
    db = Store(hp.dir / "kbot.db")

    def run(*typed, call=asli.five):
        hp.api.rounds, answers = 0, iter(typed)

        def answer(prompt=""):
            print(prompt)
            return next(answers)
        monkeypatch.setattr("builtins.input", answer)
        call(config.load(hp.env), hp.env)
        assert next(answers, None) is None  # semua jawaban terpakai
        return config.load(hp.env)
    hp.five, hp.db = run, db
    return hp


def write(env, **kw):
    env.write_text(env.read_text() + "".join(
        f"{k.upper()}={v}\n" for k, v in kw.items()))


def running(env, **kw):
    """Pengaturan sesudah `kbot asli yakin` dengan modal tetap $10."""
    write(env, **{"mode": "live", "trial_usd": 14, "trial_from": T0,
                  "trial_now": 1, "trial_bet": 10, "trial_sure": .95,
                  "trial_grow": 0, **kw})


def money(db, *pnls):
    for i, pnl in enumerate(pnls):
        db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',10,.95,0,.96,"
             "'filled',?)", f"m{i}{pnl}", f"KXETH15M-{i}", T0 + 9 + i, pnl)


def narrow(capsys):
    text = capsys.readouterr().out
    assert max(map(len, text.split("\n"))) <= 44
    return text


@pytest.mark.parametrize("empty,shown", [(1, 0), (2, 1), (15, 1)])
def test_command_waits_for_the_next_round(cmd, monkeypatch, capsys, empty,
                                          shown):
    """Ronde lama hampir tutup dan yang baru baru muncul 20 detik lagi."""
    real, slept, left = cmd.api.markets, [], [empty]

    def markets(series, *a):
        if left[0]:
            left[0] -= 1
            return [], ""
        return real(series, *a)
    monkeypatch.setattr(cmd.api, "markets", markets)
    monkeypatch.setattr("kbot.kunci.time.sleep", slept.append)
    c = cmd.five("", "", "SETUJU")
    assert c.trial_five == 2 and slept.count(2) == empty
    assert narrow(capsys).count("Menunggu ronde baru") == shown


def test_joins_a_running_trial(cmd, capsys):
    """Yang sudah menyala tetap jalan, dan batas ruginya tidak mulai lagi."""
    running(cmd.env)
    money(cmd.db, .5)
    cmd.db.q("INSERT INTO trades VALUES('u','KXETH15M-u',?,'live','yes',10,.95,"
             "0,.96,'filled',-9.5)", T0 - 5)  # sebelum uji ini dimulai
    cmd.api.cash = 14.18
    old = config.load(cmd.env)
    c = cmd.five("", "", "setuju")
    assert c == replace(old, trial_five=2.0, trial_main=1)
    assert cmd.api.orders == [("KXBTC5M-2", "no", 1, .01, 2)]
    assert len(cmd.restarts) == 1 and "TRIAL_FIVE=2" in cmd.restarts[0]
    text = narrow(capsys)
    assert ("sisa $14.00 dari $14.00, ditambah untung\n$0.50 selama uji ini"
            in text)
    assert "Modal per pembelian dalam dolar, 1-10\n(Enter = 2)" in text
    assert "Batas rugi total" not in text
    assert "$2: benar +$0.09, salah -$1.91" in text
    assert "$10: benar +$0.47, salah -$9.53" in text
    assert ("banyak $14.50 bersama pasar 15 menit\n(termasuk untung $0.50 "
            "tadi)." in text)
    assert "mulai sekarang" in text and "tetap seperti biasa" in text


def test_can_replace_the_15_minute_lane(cmd, capsys):
    running(cmd.env)
    c = cmd.five("2", "5", "SETUJU")
    assert (c.trial_five, c.trial_main, c.trial_bet) == (5, 0, 10)
    text = narrow(capsys)
    assert ("Pasar 15 menit hanya simulasi.\n  Menyalakannya lagi: "
            "kbot asli yakin\n") in text
    assert "sisa $14.00 dari $14.00\n" in text and "untung $" not in text
    assert "banyak $14.00.\n" in text
    # Lain kali tidak ditanya lagi, dan hentinya menghentikan semuanya.
    c = cmd.five("", "SETUJU")
    assert (c.trial_five, c.trial_main, c.mode) == (2, 0, "live")
    c = cmd.five(call=asli.stop_five)
    assert (c.mode, c.trial_five, c.trial_main, c.trial_usd) == (
        "paper", 0, 1, 0)


def test_starts_a_new_trial_from_simulation(cmd, capsys):
    write(cmd.env, trial_bet=10, trial_now=1, trial_sure=.945, trial_grow=1)
    c = cmd.five("", "", "SETUJU")
    assert (c.mode, c.trial_five, c.trial_main, c.trial_usd) == (
        "live", 2, 0, 10)
    assert c.trial_bet == c.trial_now == c.trial_sure == c.trial_grow == 0
    assert abs(c.trial_from - asli.time.time()) < 5
    text = narrow(capsys)
    assert "Batas rugi total dalam dolar, 2-30\n(Enter = 10)" in text
    assert "sedang berjalan?" not in text
    cmd.five("", "SETUJU")  # mode yakin belum pernah menyala di uji ini
    assert "Menyalakannya lagi" not in text + narrow(capsys)


def test_asks_for_a_new_limit_when_the_old_one_is_used_up(cmd, capsys):
    running(cmd.env)
    money(cmd.db, -9.5, -4)
    cmd.api.cash = 20.7
    c = cmd.five("", "3", "", "SETUJU")
    assert (c.trial_five, c.trial_usd, c.trial_main) == (3, 15, 1)
    assert (c.trial_bet, c.trial_now, c.trial_sure) == (10, 1, .95)
    assert c.trial_from > T0 + 100
    text = narrow(capsys)
    assert "Batas rugi yang lama sudah habis" in text
    assert "dalam dolar, 3-20\n(Enter = 15)" in text


@pytest.mark.parametrize("pnls,cash,most", [
    ((-9.5,), 4.6, 4),       # sisa batas rugi 4,5
    ((-9.5,), 30, 4),        # saldo banyak pun tidak menambah batasnya
    ((None,), 4.7, 10),      # posisi berjalan 9,5 sebentar lagi kembali
    ((3,), 8.2, 8)])         # saldonya lebih kecil dari sisa batas rugi
def test_stake_fits_what_is_left(cmd, capsys, pnls, cash, most):
    running(cmd.env)
    money(cmd.db, *pnls)
    cmd.api.cash = cash
    cmd.five("", "", "SETUJU")
    assert f"dalam dolar, 1-{most}\n(Enter = 2)" in narrow(capsys)


def test_profit_next_to_an_open_position(cmd, capsys):
    running(cmd.env)
    money(cmd.db, .5, None)
    held = cmd.db.open_risk("live")
    cmd.five("", "", "SETUJU")
    text = narrow(capsys)
    assert f"sisa ${14 - held:.2f} dari $14.00, ditambah untung\n$0.50" in text
    assert f"banyak ${14.5 - held:.2f} bersama" in text


def test_waits_for_an_open_position(cmd):
    running(cmd.env, trial_usd=10)
    money(cmd.db, None)
    before = cmd.env.read_text()
    with pytest.raises(SystemExit, match="posisi yang\n  berjalan"):
        cmd.five()
    assert cmd.env.read_text() == before and not cmd.api.orders


def test_one_dollar_is_enough(cmd, capsys):
    cmd.api.cash = 1.2
    c = cmd.five("", "", "SETUJU")
    assert (c.trial_five, c.trial_usd) == (1, 1)
    text = narrow(capsys)
    assert "$1: benar +$0.05, salah -$0.95" in text and "$2:" not in text


@pytest.mark.parametrize("typed", [
    ("", "", ""), ("", "", "ya"), ("3", "0", "x"), ("", "11", "0,5", "abc")])
def test_nothing_changes_without_consent(cmd, typed):
    running(cmd.env)
    before = cmd.env.read_text()
    with pytest.raises(SystemExit, match="Dibatalkan"):
        cmd.five(*typed)
    assert cmd.env.read_text() == before and not cmd.api.orders + cmd.restarts


@pytest.mark.parametrize("change,text", [
    ({"scopes": {"read"}}, "hanya boleh membaca"), ({"cash": .4}, "Pindahkan"),
    ({"key": None}, "kbot kunci"),
    ({"markets": lambda *a: ([], "")}, "Pasar BTC 5 menit sedang tidak buka"),
    ({"fail": KalshiError(403, '{"error":{"code":"permission_denied"}}')},
     "tidak boleh membeli"),
    ({"fail": requests.ConnectionError("putus")}, "tidak menjawab")])
def test_problems_are_explained_and_change_nothing(cmd, change, text):
    running(cmd.env)
    before = cmd.env.read_text()
    vars(cmd.api).update(change)
    with pytest.raises(SystemExit, match=text):
        cmd.five("", "", "SETUJU")
    assert cmd.env.read_text() == before and not cmd.restarts


def test_tells_when_the_simulation_is_losing(cmd, capsys):
    running(cmd.env)
    cmd.db.put("series", [
        {"ticker": FIVE, "avg60": True, "mins": 5},
        {"ticker": ETH, "avg60": True, "mins": 15}, {"ticker": BTC,
                                                     "avg60": True}])
    cmd.db.put("sim", {"proof": 0, "proof5": 5})
    for i, (t, v) in enumerate(((FIVE, 9), (FIVE, WIN), (FIVE, LOSS), (ETH, 9),
                                (BTC, 9))):
        at = 1 if v == 9 and t == FIVE else 10 + i  # sebelum buktinya mulai
        cmd.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')",
                 f"{t}-{i}", at)
        cmd.db.q("INSERT INTO signals VALUES(?,?,'yes',.9,.9,?)", f"{t}-{i}",
                 at, v)
    c = config.load(cmd.env)
    assert [v for _, v in asli.practice(c, 5)] == [WIN, LOSS]
    assert [v for _, v in asli.practice(c)] == [9, 9]
    cmd.five("", "", "SETUJU")
    text = narrow(capsys)
    assert "Simulasi 5 menit: 2 pembelian,\n  1 benar" in text
    assert "Sekarang jeda: 2 pembelian terakhir rugi" in text
    assert "mulai sekarang" not in text


def test_stops_only_this_lane(cmd, capsys):
    running(cmd.env)
    old = config.load(cmd.env)
    cmd.five("", "", "SETUJU")
    c = cmd.five(call=asli.stop_five)
    assert c == replace(old, trial_five=0) and len(cmd.restarts) == 2
    assert "Pasar 5 menit kembali ke simulasi" in narrow(capsys)
    cmd.five("", "", "SETUJU")
    c = cmd.five(call=asli.stop)
    assert (c.mode, c.trial_five, c.trial_usd, c.trial_bet) == ("paper", 0, 0, 0)


@pytest.mark.parametrize("kw,typed", [
    ({"sure": True}, ("", "2", "2", "", "14", "SETUJU")),
    ({"now": True}, ("14", "SETUJU")), ({}, ("", "SETUJU"))])
def test_starting_another_trial_keeps_this_lane(cmd, capsys, kw, typed):
    """`kbot asli yakin` lagi: pasar 5 menit tetap menyala dan disebut."""
    running(cmd.env, trial_five=2.5, trial_main=0)
    c = cmd.five(*typed, call=lambda c, env: asli.main(c, env, **kw))
    assert (c.trial_five, c.trial_main, c.mode) == (2.5, 1, "live")
    text = narrow(capsys)
    assert "Pasar 5 menit ikut memakai batas itu,\n  $2.5 per" in text


@pytest.mark.parametrize("typed,want", [
    ("asli 5", "five"), ("asli 5 menit", "five"), ("simulasi 5", "stop_five"),
    ("simulasi 5 menit", "stop_five"), ("asli", "main"), ("simulasi", "stop"),
    ("asli 5 yakin", None), ("saldo 5", None), ("asli 15", None),
    ("simulasi menit", None)])
def test_words(monkeypatch, typed, want):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    for name in ("five", "stop_five", "main", "stop"):
        monkeypatch.setattr(asli, name, lambda *a, _n=name, **kw:
                            seen.append(_n))
    if want:
        cli.main()
        assert seen == [want]
    else:
        with pytest.raises(SystemExit, match="tidak mengenal"):
            cli.main()
        assert not seen


@pytest.mark.parametrize("bet", [1, 2, 5, 10])
def test_promised_amounts_are_real(lima, bet):
    """Angka di "Contoh modal" dicoba di bot dengan harga termahal, 95 sen."""
    unit = .95 + fee(.95, 1)
    n = int(bet / unit)
    for win, want in (("yes", n * (1 - unit)), ("no", -n * unit)):
        e = lima(Book([(.95, 1000)], [(.06, 1000)]), only="BTC5M",
                 trial_five=float(bet))
        fresh(e)
        e.traded.clear()
        e.used.clear()
        e.api.win = win
        play(e, T0 + 170, 140)
        assert [o[2] for o in e.api.orders] == [n]
        assert e.db.total("live") == pytest.approx(want, abs=.005)


def test_default_settings_do_not_touch_this_market():
    c = Config()
    assert (c.trial_five, c.trial_main) == (0, 1) and c.mode == "paper"
