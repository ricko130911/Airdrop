"""Dua-Sisi (paper): buy UP and DOWN of the same market so that the pair, which always
pays $1, costs less. The pair scan, the taker account, the maker account and its fills
from real trades, the switch between the two sets of strategies, the live runner
against local streams, the dashboards and the commands. No test touches the network."""
from __future__ import annotations

import asyncio
import io
import json
import threading
import time
from dataclasses import asdict

import pytest
from rich.console import Console

from probbot import kejar_cli, kejar_ui, kejar_web
from probbot import kejar_live as klive
from probbot.duasisi import PairAccount, best_prices, floor2, floor_tick, scan_pairs
from probbot.fees import taker_fee_per_share
from probbot.files import read_json
from probbot.kejar import DOWN, UP, AccountConfig, Engine, KejarConfig, KejarError
from probbot.polybid import Book
from test_kejar import FakeGamma, NoNetwork, Servers, market, run_cli

START = 1_766_000_100
END = START + 300
UPT, DNT = "tok-up", "tok-down"
FEE = 0.07  # the test market's rate, exponent 1


def fee(p: float) -> float:
    return taker_fee_per_share(p, FEE, 1.0)


def pair_engine(boot=START - 30, accounts=None, **mk) -> Engine:
    cfg = KejarConfig(accounts=accounts) if accounts else KejarConfig()
    e = Engine(cfg, now=boot)
    e.ws_ok = True
    e.set_market(market(ref=100_000.0, **mk), boot)
    return e


def only(strategy: str, **kw) -> list[dict]:
    tag = "D1" if strategy == "taker" else "D2"
    return [asdict(AccountConfig(tag=tag, name=f"AKUN · {strategy.upper()}", strategy=strategy, **kw))]


def set_books(e, t, up=((0.45, 100),), dn=((0.47, 100),), up_bids=((0.40, 100),), dn_bids=((0.42, 100),)):
    e.book(UPT).replace(list(up_bids), list(up), t, "ws")
    e.book(DNT).replace(list(dn_bids), list(dn), t, "ws")


def ticks(e, t0, t1, dt=0.2, book_fn=None):
    t = t0
    while t < t1 - 1e-9:
        if book_fn:
            book_fn(e, t)
        e.tick(t, 100_000.0, "chainlink", True)
        t = round(t + dt, 6)
    return t


def rnd(acct):
    return acct.s["rounds"][str(START)]


# --- the pure helpers ------------------------------------------------------------------------------

def test_scan_pairs_walks_both_ladders_with_fees():
    up = [(0.47, 30.0), (0.45, 12.0)]
    dn = [(0.47, 30.0), (0.55, 50.0)]
    res = scan_pairs(up, dn, FEE, 1.0, 0.99, 100)
    # 12 pairs at 45+47, then 30-12=18 at 47+47; 47+55 is far over 99¢
    assert res["n"] == pytest.approx(30)
    unit1 = 0.45 + 0.47 + fee(0.45) + fee(0.47)
    unit2 = 0.47 + 0.47 + 2 * fee(0.47)
    assert res["cost"] == pytest.approx(12 * unit1 + 18 * unit2)
    assert res["cap_up"] == 0.47 and res["cap_dn"] == 0.47
    assert res["first"]["total"] == pytest.approx(unit1) and res["first"]["ask_up"] == 0.45
    assert scan_pairs(up, dn, FEE, 1.0, 0.99, 20)["n"] == pytest.approx(20)  # the limit
    tight = scan_pairs([(0.48, 10)], [(0.48, 10)], FEE, 1.0, 0.99, 100)
    assert tight["n"] == 0 and tight["cap_up"] is None
    assert tight["first"]["total"] == pytest.approx(0.96 + 2 * fee(0.48)) and tight["first"]["total"] > 0.99
    assert scan_pairs([], dn, FEE, 1.0, 0.99, 100)["first"] is None
    free = scan_pairs([(0.495, 5)], [(0.495, 5)], 0.0, 1.0, 0.99, 100)  # no fee: 99¢ exactly is allowed
    assert free["n"] == 5


def test_tick_floors_and_mirror_prices():
    assert floor_tick(0.485, 0.01) == 0.48 and floor_tick(0.47, 0.01) == 0.47 and floor_tick(0.4999, 0.001) == 0.499
    assert floor2(10.239) == 10.23 and floor2(4.0) == 4.0
    up, dn = Book(), Book()
    up.replace([(0.40, 10)], [(0.60, 10)], 0, "ws")
    dn.replace([(0.38, 10)], [(0.55, 10)], 0, "ws")
    # a DOWN bid at 38¢ is an offer of UP at 62¢; a DOWN ask at 55¢ is a bid for UP at 45¢
    assert best_prices(up, dn) == (0.45, 0.60)
    assert best_prices(Book(), Book()) == (None, None)


# --- settings and the switch between the two sets ---------------------------------------------------

def test_default_is_dua_sisi_and_old_settings_move_over():
    cfg = KejarConfig().validate()
    assert cfg.strategy_set == "dua-sisi" and [(a["tag"], a["strategy"]) for a in cfg.accounts] == [
        ("D1", "taker"), ("D2", "maker")]
    old = {"web_port": 8090, "accounts": [asdict(AccountConfig(bankroll=300.0)),
                                          asdict(AccountConfig(tag="A2", strategy="proyeksi", bankroll=300.0))]}
    moved = KejarConfig.from_dict(old).validate()  # settings saved before Dua-Sisi existed
    assert moved.strategy_set == "dua-sisi" and moved.web_port == 8090
    assert [a["bankroll"] for a in moved.accounts] == [300.0, 300.0] and moved.accounts[0]["tag"] == "D1"
    kept = KejarConfig.from_dict({**old, "strategy_set": "kejar-balik"}).validate()
    assert [a["tag"] for a in kept.accounts] == ["A1", "A2"]
    back = moved.switched("kejar-balik")
    assert back.strategy_set == "kejar-balik" and [a["bankroll"] for a in back.accounts] == [300.0, 300.0]
    assert back.switched("dua-sisi").accounts[1]["strategy"] == "maker"
    with pytest.raises(KejarError):
        moved.switched("acak")
    for bad in (dict(pair_max=1.2), dict(bid_sum=1.0), dict(repair_max=2.0), dict(maker_shares=0),
                dict(requote_ticks=0), dict(maker_stop_left_s=-1)):
        with pytest.raises(KejarError):
            AccountConfig(strategy="maker", **bad).validate()


def test_engine_saves_the_settings_in_force_and_keeps_the_other_sets_accounts():
    old = Engine(KejarConfig(strategy_set="kejar-balik"), now=START - 30)
    old.state["config"].pop("strategy_set")  # a state from before Dua-Sisi
    state = json.loads(json.dumps(old.state))
    e = Engine(KejarConfig.from_dict(state["config"]), state, now=START - 20)
    assert [a.cfg.tag for a in e.accounts] == ["D1", "D2"] and all(isinstance(a, PairAccount) for a in e.accounts)
    assert e.state["config"]["strategy_set"] == "dua-sisi"
    assert set(e.state["accounts"]) == {"A1", "A2", "D1", "D2"}  # A1/A2 wait, untouched


def test_a_round_left_waiting_by_the_other_set_is_settled_after_switching_back():
    kb = Engine(KejarConfig(strategy_set="kejar-balik", accounts=[asdict(AccountConfig())]), now=START - 30)
    kb.ws_ok = True
    kb.set_market(market(ref=100_000.0), START - 30)
    kb.book(UPT).replace([(0.50, 100)], [(0.55, 100)], START, "ws")
    kb.book(DNT).replace([(0.45, 100)], [(0.47, 100)], START, "ws")
    ticks(kb, START, START + 2, book_fn=None)
    kb.tick(END + 1, 100_010.0, "chainlink", True)
    assert kb.state["accounts"]["A1"]["rounds"][str(START)]["status"] == "tunggu"
    # switched to Dua-Sisi: the result came while A1 slept
    ds = Engine(KejarConfig(), json.loads(json.dumps(kb.state)), now=END + 5)
    ds.settle("m1", 1.0, END + 20)
    assert ds.state["unsettled"] == []
    # back to Kejar-Balik: A1's round is asked for again and settled
    back = Engine(KejarConfig(strategy_set="kejar-balik", accounts=[asdict(AccountConfig())]),
                  json.loads(json.dumps(ds.state)), now=END + 60)
    assert [u["market_id"] for u in back.state["unsettled"]] == ["m1"]
    done = back.settle("m1", 1.0, END + 70)
    assert done and done[0][0] == "A1" and done[0][1]["winner"] == "UP"


# --- TAKER --------------------------------------------------------------------------------------------

def test_taker_waits_while_the_pair_costs_too_much():
    e = pair_engine(accounts=only("taker"))
    d1 = e.accounts[0]
    ticks(e, START, START + 5, book_fn=lambda en, t: set_books(en, t, up=((0.48, 100),), dn=((0.48, 100),)))
    assert not rnd(d1)["buys"] and d1.badge == "cari" and "99.5¢" in d1.note
    st = d1.s["stats"]
    assert st["scan_n"] == 5 and st["scan_hits"] == 0 and st["scan_min"] == pytest.approx(0.96 + 2 * fee(0.48))


def test_taker_buys_both_sides_after_the_latency_and_locks_the_profit():
    e = pair_engine(accounts=only("taker"), taker_delay_s=0.25)
    d1 = e.accounts[0]
    set_books(e, START)  # 45¢ + 47¢ + fees = 95.5¢
    e.tick(START, 100_000.0, "chainlink", True)
    r = rnd(d1)
    assert len(r["legs"]) == 2 and not r["buys"] and d1.badge == "kirim"
    e.tick(START + 0.4, 100_000.0, "chainlink", True)
    assert len(r["legs"]) == 2  # 0.3 s + 0.25 s of taker delay: not there yet
    e.tick(START + 0.6, 100_000.0, "chainlink", True)
    assert r["up_sh"] == 20 and r["dn_sh"] == 20  # pair_shares
    assert [leg["shares"] for leg in r["legs"]] == [20, 20]  # 80 more on offer: the next pair is on its way
    unit = 0.45 + 0.47 + fee(0.45) + fee(0.47)
    assert r["spent"] == pytest.approx(20 * unit)
    assert d1.s["cash"] == pytest.approx(200 - 20 * unit)
    v = d1.view(START + 0.6)["pair"]["round"]
    assert v["sure"] == pytest.approx(20 * (1 - unit)) and v["pair_cost"] == pytest.approx(unit)
    assert {b["src"] for b in r["buys"]} == {"taker"} and d1.s["stats"]["chances"] == 2


def test_taker_stops_at_the_round_maximum_and_the_last_seconds():
    e = pair_engine(accounts=only("taker", round_max_shares=30))
    d1 = e.accounts[0]
    ticks(e, START, START + 20, book_fn=lambda en, t: set_books(en, t))
    r = rnd(d1)
    assert r["up_sh"] == 30 and r["dn_sh"] == 30  # 20, then 10, then no more
    late = pair_engine(accounts=only("taker"))
    ticks(late, END - 9, END - 1, book_fn=lambda en, t: set_books(en, t))
    assert not rnd(late.accounts[0])["buys"] and late.accounts[0].badge == "akhir"


@pytest.mark.parametrize("payout", [1.0, 0.0, 0.5])
def test_a_balanced_pair_wins_the_same_whatever_the_result(payout):
    e = pair_engine(accounts=only("taker", round_max_shares=20))
    d1 = e.accounts[0]
    ticks(e, START, START + 1, book_fn=lambda en, t: set_books(en, t))
    r = rnd(d1)
    spent = r["spent"]
    e.tick(END + 1, 100_000.0, "chainlink", True)
    e.settle("m1", payout, END + 20)
    assert r["pnl"] == pytest.approx(20 - spent) and r["pnl"] > 0
    st = d1.s["stats"]
    assert st["pnl_pairs"] == pytest.approx(20 - spent) and st["pnl_unpaired"] == pytest.approx(0, abs=1e-9)
    assert st["pair_sh"] == 20 and st["lopsided"] == 0 and st["wins"] == 1


def test_taker_short_leg_is_completed_only_at_a_paying_price():
    e = pair_engine(accounts=only("taker", round_max_shares=20))
    d1 = e.accounts[0]
    set_books(e, START)
    e.tick(START, 100_000.0, "chainlink", True)
    # before the orders land, DOWN's ask runs away: only UP fills
    set_books(e, START + 0.35, dn=((0.60, 100),))
    e.tick(START + 0.35, 100_000.0, "chainlink", True)
    r = rnd(d1)
    assert r["up_sh"] == 20 and r["dn_sh"] == 0 and d1.s["stats"]["legs_short"] == 1
    ticks(e, START + 0.5, START + 3, book_fn=lambda en, t: set_books(en, t, dn=((0.60, 100),)))
    assert r["dn_sh"] == 0 and d1.badge == "timpang"  # 45¢ + 60¢ + fees > $1: not completed
    ticks(e, START + 3, START + 5, book_fn=lambda en, t: set_books(en, t, dn=((0.52, 100),)))
    assert r["dn_sh"] == 0  # 45¢ + 52¢ + both fees: $1.0048, still over $1
    ticks(e, START + 5, START + 7, book_fn=lambda en, t: set_books(en, t, dn=((0.50, 100),)))
    assert r["dn_sh"] == 20 and r["repairs"] >= 1  # 45¢ + 50¢ + fees ≤ $1
    assert any(b["src"] == "perbaikan" for b in r["buys"])
    e.tick(END + 1, 100_000.0, "chainlink", True)
    e.settle("m1", 0.0, END + 20)
    assert r["pnl"] == pytest.approx(20 - r["spent"]) and r["pnl"] >= -1e-9


def test_taker_folds_a_small_gap_into_the_next_pair():
    e = pair_engine(accounts=only("taker", round_max_shares=40))
    d1 = e.accounts[0]
    r = None
    set_books(e, START, dn=((0.47, 17),))  # DOWN has only 17: the pair fills 20 UP + 17 DOWN
    e.tick(START, 100_000.0, "chainlink", True)
    r = rnd(d1)
    assert [leg["shares"] for leg in r["legs"]] == [17, 17]
    r["legs"][0]["shares"] = 20.0  # as if UP's order had been sent bigger
    e.tick(START + 0.35, 100_000.0, "chainlink", True)
    assert r["up_sh"] == 20 and r["dn_sh"] == 17  # 3 short: under the market minimum of 5
    ticks(e, START + 3.4, START + 5, book_fn=lambda en, t: set_books(en, t))
    assert r["dn_sh"] - r["up_sh"] == pytest.approx(0)  # the next pair bought 3 more DOWN


def test_two_accounts_share_what_the_book_offers():
    e = pair_engine()
    d1, d2 = e.accounts
    set_books(e, START, up=((0.45, 20),), dn=((0.47, 20),))
    e.tick(START, 100_000.0, "chainlink", True)
    e.tick(START + 0.35, 100_000.0, "chainlink", True)
    assert rnd(d1)["up_sh"] == 20
    assert e.available_asks(UPT, START + 0.4) == []  # taken for the next few seconds, for D2 too


# --- MAKER ------------------------------------------------------------------------------------------

def maker_engine(**kw):
    e = pair_engine(accounts=only("maker", **kw))
    return e, e.accounts[0]


def books_50(en, t):
    """UP 49/51, DOWN 49/51: a fair price of 50¢ each."""
    set_books(en, t, up=((0.51, 100),), dn=((0.51, 100),), up_bids=((0.49, 100),), dn_bids=((0.49, 100),))


def test_maker_rests_two_bids_under_a_dollar_and_never_crosses():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    r = rnd(d2)
    bids = {o["side"]: o for o in r["orders"] if o["status"] == "terbuka"}
    assert bids[UP]["price"] == 0.48 and bids[DOWN]["price"] == 0.48  # 50¢ - 1.5¢, down to the tick
    assert bids[UP]["price"] + bids[DOWN]["price"] <= 0.97 + 1e-9 and bids[UP]["shares"] == 10
    assert bids[UP]["queue_ahead"] == 0  # nobody at 48¢ in this book
    assert d2.reserved(r) == pytest.approx(2 * 0.48 * 10) and d2.badge == "pasang"
    # a book where the fair price would cross the ask: the bid stays a tick under it
    tight, acct = maker_engine()
    ticks(tight, START, START + 1, book_fn=lambda en, t: set_books(en, t, up=((0.47, 100),), dn=((0.55, 100),),
                                                                       up_bids=((0.44, 100),), dn_bids=((0.30, 100),)))
    up_bid = next(o for o in rnd(acct)["orders"] if o["side"] == UP)
    assert up_bid["price"] < 0.47


def test_maker_fills_only_from_real_trades_behind_the_queue():
    e, d2 = maker_engine()
    books_50(e, START)
    e.book(UPT).set_level("BUY", 0.48, 30, START)  # 30 shares already wait at 48¢
    ticks(e, START, START + 1, book_fn=None)
    r = rnd(d2)
    up = next(o for o in r["orders"] if o["side"] == UP)
    assert up["queue_ahead"] == 30
    t = START + 1
    assert e.on_trade(UPT, 0.48, 50, "BUY", t, key="a") == 0  # a buyer took an ask: our bid is not touched
    assert e.on_trade(UPT, 0.49, 50, "SELL", t, key="b") == 0  # sold above our price
    assert e.on_trade(UPT, 0.48, 25, "SELL", t, key="c") == 0 and up["queue_ahead"] == 5
    assert e.on_trade(UPT, 0.48, 12, "SELL", t, key="d") == pytest.approx(7)  # 5 ahead, then 7 for us
    assert e.on_trade(UPT, 0.48, 12, "SELL", t, key="d") == 0  # the same trade twice counts once
    assert r["up_sh"] == 7 and r["spent"] == pytest.approx(7 * 0.48) and r["fees"] == 0  # makers pay no fee
    assert d2.s["cash"] == pytest.approx(200 - 7 * 0.48)
    assert e.on_trade(UPT, 0.40, 1, "SELL", t, key="e") == pytest.approx(3)  # sold below us: the rest fills
    assert up["status"] == "terisi" and r["up_sh"] == 10


def test_maker_mirror_trade_on_the_other_token_fills_the_bid():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    # someone BUYS DOWN at 52¢ against our UP bid at 48¢ (Polymarket mints the pair)
    assert e.on_trade(DNT, 0.52, 4, "BUY", START + 1, key="m") == pytest.approx(4)
    r = rnd(d2)
    assert r["up_sh"] == 4 and r["dn_sh"] == 0
    # the same trade reported for the other token is the same trade
    assert e.on_trade(UPT, 0.48, 4, "SELL", START + 1, key="m") == 0


def test_maker_order_needs_the_latency_and_a_cancel_still_fills_meanwhile():
    e, d2 = maker_engine()
    books_50(e, START)
    e.tick(START, 100_000.0, "chainlink", True)
    r = rnd(d2)
    up = next(o for o in r["orders"] if o["side"] == UP)
    assert e.on_trade(UPT, 0.48, 5, "SELL", START + 0.1, key="early") == 0  # not in the book yet
    assert e.on_trade(UPT, 0.48, 5, "SELL", START + 0.5, key="late") == pytest.approx(5)
    d2._cancel(up, START + 1.0)
    assert up["status"] == "terbuka" and up["cancel_at"] == pytest.approx(START + 1.3)
    assert e.on_trade(UPT, 0.48, 2, "SELL", START + 1.2, key="x") == pytest.approx(2)  # still in the book
    e.tick(START + 1.4, 100_000.0, "chainlink", True)
    assert up["status"] == "batal" and up["filled"] == 7  # kept: it filled before it left the book
    assert e.on_trade(UPT, 0.48, 2, "SELL", START + 1.5, key="y") == 0  # gone now (and UP is ahead: no new UP bid)
    assert [o["side"] for o in r["orders"] if o["status"] == "terbuka"] == [DOWN]


def test_maker_one_side_filled_keeps_only_a_paying_bid_for_the_other():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    e.on_trade(UPT, 0.40, 1, "SELL", START + 1, key="dump")  # UP's bid fills at 48¢
    r = rnd(d2)
    assert r["up_sh"] == 10 and r["dn_sh"] == 0
    ticks(e, START + 1.2, START + 6, book_fn=books_50)
    open_ = [o for o in r["orders"] if o["status"] == "terbuka" and o["cancel_at"] is None]
    assert [o["side"] for o in open_] == [DOWN]  # no more UP while UP is ahead
    assert open_[0]["price"] <= 0.97 - 0.48 + 1e-9 and open_[0]["shares"] == 10
    assert d2.badge == "timpang"
    # DOWN's ask comes down so that the pair costs at most 97¢: bought at once
    ticks(e, START + 6, START + 8, book_fn=lambda en, t: set_books(en, t, up=((0.60, 100),), dn=((0.47, 100),),
                                                                   up_bids=((0.55, 100),), dn_bids=((0.38, 100),)))
    assert r["dn_sh"] == 10 and any(b["src"] == "perbaikan" for b in r["buys"])
    unit = r["spent"] / 10
    assert unit <= 0.97 + 1e-9


def test_maker_last_minute_cancels_and_completes_only_up_to_the_repair_line():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    e.on_trade(UPT, 0.40, 1, "SELL", START + 1, key="dump")
    r = rnd(d2)
    pricey = lambda en, t: set_books(en, t, up=((0.70, 100),), dn=((0.60, 100),),  # noqa: E731
                                     up_bids=((0.65, 100),), dn_bids=((0.28, 100),))
    ticks(e, END - 61, END - 50, book_fn=pricey)
    assert not [o for o in r["orders"] if o["status"] == "terbuka" and o["cancel_at"] is None]
    assert r["dn_sh"] == 0  # 48¢ + 60¢ + fee > $1.00: the 10 UP ride to the result
    ok = lambda en, t: set_books(en, t, up=((0.55, 100),), dn=((0.50, 100),),  # noqa: E731
                                 up_bids=((0.50, 100),), dn_bids=((0.40, 100),))
    ticks(e, END - 50, END - 45, book_fn=ok)
    assert r["dn_sh"] == 10  # 48¢ + 50¢ + fee ≤ $1.00
    e.tick(END + 1, 100_000.0, "chainlink", True)
    e.settle("m1", 1.0, END + 20)
    assert d2.s["stats"]["lopsided"] == 0 and d2.s["stats"]["pair_sh"] == 10


def test_maker_unpaired_shares_ride_and_are_counted_apart():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    e.on_trade(UPT, 0.40, 1, "SELL", START + 1, key="dump")
    pricey = lambda en, t: set_books(en, t, up=((0.90, 100),), dn=((0.80, 100),),  # noqa: E731
                                     up_bids=((0.85, 100),), dn_bids=((0.08, 100),))
    ticks(e, START + 1.2, END - 1, dt=1.0, book_fn=pricey)
    r = rnd(d2)
    assert r["up_sh"] == 10 and r["dn_sh"] == 0
    e.tick(END + 1, 100_000.0, "chainlink", True)
    e.settle("m1", 0.0, END + 20)  # DOWN wins: the 10 UP lose
    st = d2.s["stats"]
    assert r["pnl"] == pytest.approx(-4.8) and st["pnl_unpaired"] == pytest.approx(-4.8)
    assert st["lopsided"] == 1 and st["unpaired_sh"] == 10 and st["losses"] == 1


def test_queue_shrinks_when_orders_ahead_are_cancelled():
    e, d2 = maker_engine()
    books_50(e, START)
    e.book(UPT).set_level("BUY", 0.48, 30, START)
    ticks(e, START, START + 1)
    up = next(o for o in rnd(d2)["orders"] if o["side"] == UP)
    e.book(UPT).set_level("BUY", 0.48, 8, START + 1)
    e.on_book_change(UPT)
    assert up["queue_ahead"] == 8
    e.book(UPT).set_level("BUY", 0.48, 50, START + 2)  # newcomers join behind us
    e.on_book_change(UPT)
    assert up["queue_ahead"] == 8


def test_restart_drops_orders_on_their_way_and_open_bids():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    state = json.loads(json.dumps(e.state))
    again = Engine(KejarConfig(accounts=only("maker")), state, now=START + 2)
    r = again.accounts[0].s["rounds"][str(START)]
    assert r["legs"] == [] and not [o for o in r.get("orders", []) if o["status"] == "terbuka"]
    assert again.resting() is False


# --- the live runner, its files and the dashboards ----------------------------------------------------

def test_trade_events_from_the_stream_reach_the_bids():
    e, d2 = maker_engine()
    ticks(e, START, START + 1, book_fn=books_50)
    assert e.resting()
    kind = klive.apply_book_event(e, {"event_type": "last_trade_price", "asset_id": UPT, "price": "0.48",
                                      "size": "6", "side": "SELL", "timestamp": str(int((START + 1) * 1000)),
                                      "transaction_hash": "0xabc"}, START + 1.1)
    assert kind == "last_trade_price" and rnd(d2)["up_sh"] == 6
    klive.apply_book_event(e, {"event_type": "tick_size_change", "asset_id": UPT, "new_tick_size": "0.001"},
                           START + 2)
    assert e.window["tick"] == 0.001


def test_trades_from_the_data_api_while_the_stream_is_down(tmp_path, monkeypatch):
    calls = []

    class Data:
        def __init__(self, *a, **k):
            pass

        def get_json(self, url, params=None):
            calls.append((url, params))
            return [{"asset": UPT, "price": 0.48, "size": 4, "side": "SELL", "timestamp": int(START + 1),
                     "transactionHash": "0xd1"},
                    {"asset": UPT, "price": "x", "size": 4, "side": "SELL", "timestamp": 1}]

    monkeypatch.setattr(klive, "Client", Data)
    clock = [START + 1.0]
    runner = klive.KejarRunner(tmp_path, KejarConfig(accounts=only("maker")), clock=lambda: clock[0])
    e = runner.engine
    e.ws_ok = True
    e.set_market(market(ref=100_000.0), START - 30)
    ticks(e, START, START + 1, book_fn=books_50)

    async def go():
        runner.stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.5, runner.stop.set)
        await runner.loop_trades_rest()

    asyncio.run(go())
    assert calls and calls[0][0].endswith("/trades") and calls[0][1]["market"] == "0xcond"
    assert rnd(e.accounts[0])["up_sh"] == 4


def live_runner(tmp_path):
    clock = [START - 30.0]
    runner = klive.KejarRunner(tmp_path, KejarConfig(), clock=lambda: clock[0])
    clock[0] = START + 40.0
    e = runner.engine
    e.ws_ok = True
    e.set_market(market(ref=100_000.0), START - 30)
    ticks(e, START, START + 2, book_fn=lambda en, t: set_books(en, t, up=((0.45, 30), (0.46, 40)),
                                                                dn=((0.47, 30),)))
    e.on_trade(UPT, 0.30, 3, "SELL", START + 2, key="t1")
    ticks(e, START + 2, START + 40, dt=1.0, book_fn=lambda en, t: set_books(en, t, up=((0.49, 30),),
                                                                           dn=((0.53, 30),)))
    return runner


def test_live_view_and_history_of_pairs(tmp_path):
    runner = live_runner(tmp_path)
    view = runner.live_view()
    assert view["strategy_set"] == "dua-sisi" and view["title"] == "DUA·SISI"
    q = view["pair_quote"]
    assert q["ask_sum"] == pytest.approx(1.02) and q["total"] == pytest.approx(1.02 + fee(0.49) + fee(0.53))
    d1, d2 = view["accounts"]
    assert d1["pair"]["strategy"] == "taker" and d1["pair"]["round"]["pairs"] == 30  # all DOWN had
    assert d2["pair"]["strategy"] == "maker" and d2["pair"]["round"]["up_sh"] == 10  # sold under its bid: all
    json.dumps(kejar_web.finite(view), allow_nan=False)
    e = runner.engine
    e.tick(END + 1, 100_000.0, "chainlink", True)
    e.settle("m1", 1.0, END + 20)
    rows = (tmp_path / "kejar" / "riwayat_D1.csv").read_text().splitlines()
    assert rows[0].startswith("mulai_wib,") and "pasangan" in rows[0] and "biaya_per_pasang" in rows[0]
    assert ",UP,resmi," in rows[1]


def dashboard_view(tmp_path):
    runner = live_runner(tmp_path)
    live = runner.live_view()
    live["accounts"][0]["recent"] = [{"start": START - 300, "winner": "DOWN", "win_src": "resmi", "up_sh": 20.0,
                                      "dn_sh": 20.0, "pnl": 0.91}]
    return {"live": live, "alive": True, "stale": False, "now": START + 40, "problem": None, "has_state": True}


@pytest.mark.parametrize("width", [40, 46, 62])
def test_pair_dashboard_fits_the_phone(tmp_path, width):
    view = dashboard_view(tmp_path)
    plain = io.StringIO()
    Console(file=plain, width=width, height=400, color_system=None).print(
        kejar_ui.render(view, Console(file=io.StringIO(), width=width, height=400), now=START + 40))
    out = plain.getvalue()
    assert all(len(line) <= width for line in out.splitlines())
    for word in ("DUA·SISI", "AKUN 1 · TAKER", "AKUN 2 · MAKER", "Pasangan", "Hasil terjamin", "ask UP+DOWN",
                 "Bid", "RIWAYAT", "Psg", "+$0.91"):
        assert word in out, word
    console = Console(file=io.StringIO(), width=width, height=400, color_system="truecolor", force_terminal=True)
    console.print(kejar_ui.render(view, console, now=START + 40))


def test_pair_report_and_menu_line(tmp_path):
    view = dashboard_view(tmp_path)
    report = kejar_ui.report_text(view)
    assert "beli kalau ask UP + ask DOWN + fee ≤ 99¢" in report and "bid UP + bid DOWN = 97¢" in report
    assert "pasangan" in report and "tanpa pasangan" in report and "selalu dibayar $1" in report
    line = kejar_ui.brief(view).plain
    assert line.startswith("⚔ Dua-Sisi") and "D1" in line and "D2" in line


def test_cli_switches_the_strategy_and_keeps_both_statistics(tmp_path, no_services):
    code, out = run_cli(["kejar", "on"], tmp_path)
    assert code == 0 and "Dua-Sisi menyala" in out and "jarang" in out
    cfg = klive.load_config(tmp_path)
    (tmp_path / "kejar").mkdir(exist_ok=True)
    (tmp_path / "kejar" / "state.json").write_text(json.dumps(Engine(cfg, now=START).state))
    code, out = run_cli(["kejar", "on", "--strategi", "kejar-balik"], tmp_path)
    assert code == 0 and "Kejar-Balik" in out and "diganti" in out
    state = read_json(tmp_path / "kejar" / "state.json")
    assert state["config"]["strategy_set"] == "kejar-balik" and [a["tag"] for a in state["config"]["accounts"]] == [
        "A1", "A2"]
    assert "D1" in state["accounts"]  # Dua-Sisi's statistics are kept
    assert klive.load_config(tmp_path).strategy_set == "kejar-balik"
    code, out = run_cli(["kejar", "on", "--strategi", "dua-sisi", "--modal", "500"], tmp_path)
    assert code == 1 and "reset" in out  # new money still needs a reset


def test_menu_switch_asks_first(tmp_path, no_services, monkeypatch):
    monkeypatch.setattr(kejar_cli.Confirm, "ask", lambda *a, **k: False)
    console = Console(file=io.StringIO(), width=60, color_system=None)
    assert kejar_cli.switch_strategy(console, tmp_path) is False and not no_services["start"]
    monkeypatch.setattr(kejar_cli.Confirm, "ask", lambda *a, **k: True)
    assert kejar_cli.switch_strategy(console, tmp_path) is True
    assert klive.load_config(tmp_path).strategy_set == "kejar-balik"


class PairServers(Servers):
    """The CLOB stream with a book whose two asks cost under $1 with fees, then a real
    trade that sells UP cheaply (it fills the maker's UP bid)."""

    async def clob(self, ws):
        self.subs["clob"].append(json.loads(await ws.recv()))
        await ws.send(json.dumps([
            {"event_type": "book", "asset_id": UPT, "bids": [{"price": "0.40", "size": "100"}],
             "asks": [{"price": "0.44", "size": "200"}]},
            {"event_type": "book", "asset_id": DNT, "bids": [{"price": "0.42", "size": "100"}],
             "asks": [{"price": "0.48", "size": "200"}]},
        ]))
        await asyncio.sleep(2.5)
        await ws.send(json.dumps({"event_type": "last_trade_price", "asset_id": UPT, "price": "0.30",
                                  "size": "50", "side": "SELL", "transaction_hash": "0xlive"}))
        await self._pongs(ws)


class QuietGamma(FakeGamma):
    def get_json(self, url, params=None):
        if url.endswith("/trades"):
            return []
        return super().get_json(url, params)


def test_live_runner_end_to_end_with_pairs(tmp_path, monkeypatch):
    servers = PairServers(price=100_150.0)
    thread = threading.Thread(target=servers.run, daemon=True)
    thread.start()
    assert servers.ready.wait(5)
    t0 = time.time()
    clock = lambda: START - 1.0 + (time.time() - t0)  # noqa: E731
    monkeypatch.setattr(klive, "Client", QuietGamma)
    monkeypatch.setattr(klive, "fetch_book", lambda client, token: {"bids": [], "asks": []})
    monkeypatch.setattr(klive.requests, "Session", NoNetwork)
    runner = klive.KejarRunner(tmp_path, KejarConfig(), clock=clock, urls=servers.urls)

    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(7.0, stop.set)
        await runner.run(stop)

    try:
        asyncio.run(go())
    finally:
        servers.close()
    d1, d2 = runner.engine.accounts
    r1 = d1.s["rounds"][str(START)]
    assert r1["up_sh"] >= 20 and r1["up_sh"] == r1["dn_sh"]  # 44¢ + 48¢ + fees: pairs bought
    assert all(b["fee"] > 0 for b in r1["buys"])
    r2 = d2.s["rounds"][str(START)]
    assert r2["up_sh"] > 0 and any(b["src"] == "maker" for b in r2["buys"])  # filled by the streamed trade
    live = read_json(tmp_path / "kejar" / "live.json")
    assert live["title"] == "DUA·SISI" and live["accounts"][0]["pair"]["round"]["pairs"] >= 20
    log = (tmp_path / "kejar" / "kejar.log").read_text()
    assert "Dua-Sisi jalan" in log and "PELUANG" in log and "TERISI" in log


def test_dua_sisi_sends_nothing():
    """Paper only: no order, signature or key anywhere in the new code."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "probbot" / "duasisi.py").read_text().lower()
    for word in ("private_key", "post_order", "/order", "sign(", "api_key", "requests", "websocket"):
        assert word not in src, word
