"""Kejar-Balik (paper): the strategy rules, Polymarket's fee, the shared order book,
settlement, restarts, the live runner against local websocket servers, the web
dashboard, the Termux screen and the commands. No test touches the network."""
from __future__ import annotations

import asyncio
import http.client
import io
import json
import math
import random
import re
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import asdict
from pathlib import Path

import pytest
import requests
from rich.console import Console

from probbot import kejar_cli, kejar_ui, kejar_web, service
from probbot import kejar_live as klive
from probbot.files import RunLock, read_json
from probbot.kejar import (
    DOWN, UP, AccountConfig, Crossing, Engine, KejarConfig, KejarError, PriceHub, ask_surge, fill_buy, normal_cdf,
    projection, size_for, twap_sd,
)

START = 1_766_000_100  # a multiple of 300
END = START + 300
UPT, DNT = "tok-up", "tok-down"
REPO = Path(__file__).resolve().parents[1]


def market(start=START, ref=None, mode="titik", market_id="m1", fee_rate=0.07, fee_exp=1.0, fees_enabled=1,
           taker_delay_s=0.0, min_size=5.0, up=UPT, down=DNT):
    return {"market_id": market_id, "condition_id": "0xcond", "slug": f"btc-updown-5m-{start}",
            "title": "Bitcoin Up or Down - December 18, 6:25AM-6:30AM ET", "start_ts": start, "end_ts": start + 300,
            "up_token": up, "down_token": down, "min_size": min_size, "mode": mode, "fee_rate": fee_rate,
            "fee_exp": fee_exp, "fees_enabled": fees_enabled, "taker_delay_s": taker_delay_s, "tick": 0.01,
            "ref": ref}


def books(engine, now, up_asks=((0.55, 100),), down_asks=((0.47, 100),), source="ws"):
    engine.book(UPT).replace([(0.50, 100)], list(up_asks), now, source)
    engine.book(DNT).replace([(0.45, 100)], list(down_asks), now, source)


def ready_engine(cfg=None, ref=100_000.0, boot=START - 30, mode="titik", **mk):
    """An engine that booted before the market, with the market open and its official reference."""
    cfg = cfg or KejarConfig()
    e = Engine(cfg, now=boot)
    e.ws_ok = True
    e.set_market(market(ref=ref, mode=mode, **mk), boot)
    return e


def run_ticks(e, t0, t1, price_at, dt=0.2, book_fn=None):
    t = t0
    while t < t1 - 1e-9:
        if book_fn:
            book_fn(e, t)
        p = price_at(t)
        e.tick(t, p, "chainlink", p is not None)
        t = round(t + dt, 6)
    return t


# --- Polymarket's fee and the order book ---------------------------------------------------------

def test_taker_fee_is_polymarkets_formula():
    """polymarket-client 0.24 (orders/market.py): effective_rate = rate * (p*(1-p))**exponent,
    platform_fee = (amount/price) * effective_rate, i.e. per share rate * (p(1-p))**exp."""
    for p, rate, exp in ((0.6, 0.07, 1.0), (0.5, 0.07, 1.0), (0.93, 0.25, 2.0), (0.02, 0.07, 1.0)):
        amount = 12.34  # USDC spent at price p
        official = (amount / p) * (rate * (p * (1 - p)) ** exp)
        got, avg, cost, fee, levels = fill_buy([(p, 1_000.0)], amount / p, rate, exp)
        assert fee == pytest.approx(official, abs=1e-6)
        assert cost == pytest.approx(amount) and avg == pytest.approx(p)
    assert fill_buy([(0.6, 10)], 10, 0.07)[3] == pytest.approx(10 * 0.07 * 0.24)


def test_fill_sweeps_levels_up_to_the_price_cap():
    asks = [(0.62, 3.0), (0.60, 4.0), (0.70, 50.0), (0.61, 2.0)]
    got, avg, cost, fee, levels = fill_buy(asks, 15, 0.07, 1.0, max_price=0.65)
    assert got == pytest.approx(9.0)  # 4 + 2 + 3; 0.70 is above the cap
    assert levels == [(0.60, 4.0), (0.61, 2.0), (0.62, 3.0)]
    assert cost == pytest.approx(4 * 0.60 + 2 * 0.61 + 3 * 0.62)
    assert avg == pytest.approx(cost / 9)
    assert fill_buy([(0.95, 10)], 5, 0.07, 1.0, max_price=0.60)[0] == 0
    assert fill_buy([], 5, 0.07)[1] is None


def test_sizes_after_the_sequence():
    sizes = [5, 7, 9]
    assert [size_for(i, sizes, "stop") for i in range(4)] == [5, 7, 9, None]
    assert size_for(5, sizes, "ulang_terakhir") == 9
    assert [size_for(i, sizes, "dari_awal") for i in range(3, 6)] == [5, 7, 9]


def test_crossing_has_a_dead_band_and_up_wins_ties():
    c = Crossing(0.5, 0.0)
    assert c.update(0, 100_000.3, 100_000) is None  # inside the band
    assert c.update(1, 100_000.5, 100_000) == UP  # exactly the band: counts
    assert c.update(2, 99_999.8, 100_000) is None  # back inside: still UP
    assert c.update(3, 99_999.4, 100_000) == DOWN
    assert Crossing(0.0, 0.0).raw(100_000.0, 100_000.0) == UP  # a tie goes to UP
    slow = Crossing(0.5, 2.0)
    assert slow.update(0, 100_001, 100_000) is None and slow.update(1.9, 100_001, 100_000) is None
    assert slow.update(2.0, 100_001, 100_000) == UP
    back = Crossing.load(0.5, 2.0, slow.dump())
    assert back.side == UP


def test_projection_point_and_twap():
    p = projection("titik", 100_010, 100_000, 2.0, 0.0, 25.0)
    assert p["proj"] == 100_010 and p["sd"] == pytest.approx(10.0)
    assert p["pu"] == pytest.approx(normal_cdf(1.0))
    # TWAP: 40 seconds already averaged at 100_020, 20 to come at 100_000 now
    past = [100_020.0] * 40
    t = projection("twap", 100_000, 100_010, 2.0, 0.0, 20.0, past)
    assert t["proj"] == pytest.approx((40 * 100_020 + 20 * 100_000) / 60)
    assert t["need"] == pytest.approx((60 * 100_010 - 40 * 100_020) / 20 - 100_000)
    assert t["sd"] == pytest.approx(twap_sd(2.0, 20))
    assert t["pu"] > 0.5
    assert projection("twap", None, 1, 1, 0, 10) is None
    done = projection("twap", 100_000, 100_010, 2.0, 0.0, 0.0, [100_020.0] * 60)
    assert done["pu"] == 1.0 and done["need"] is None


def test_ask_surge_needs_a_jump_without_a_price_move():
    asks = [(0.0, 0.50), (1.0, 0.54), (2.0, 0.60)]
    still = [(0.0, 100_000.0), (1.0, 100_000.5), (2.0, 100_001.0)]
    assert ask_surge(asks, still, UP, 2.0, 2.0, 0.08, 2.0) == pytest.approx(0.10)
    moving = [(0.0, 100_000.0), (2.0, 100_005.0)]
    assert ask_surge(asks, moving, UP, 2.0, 2.0, 0.08, 2.0) is None  # the price explains it
    assert ask_surge(asks, moving, DOWN, 2.0, 2.0, 0.08, 2.0) == pytest.approx(0.10)
    assert ask_surge([(0.0, 0.5), (2.0, 0.55)], still, UP, 2.0, 2.0, 0.08, 2.0) is None


# --- the live price ---------------------------------------------------------------------------

def test_price_hub_prefers_chainlink_and_learns_the_offset():
    hub = PriceHub(chainlink_age=5.0)
    hub.update("chainlink", 100_000.0, 0.0)
    hub.update("coinbase-ws", 99_990.0, 0.0)
    price, source, fresh = hub.composite(0.0)
    assert (price, fresh) == (100_000.0, True) and source == "chainlink+coinbase"
    hub.update("coinbase-ws", 99_995.0, 1.0)  # the exchange moved +5 since Chainlink's last point
    assert hub.composite(1.0)[0] == pytest.approx(100_005.0)
    for t in range(0, 400):
        hub.update("chainlink", 100_000.0 + t * 0.01, t)
        hub.update("coinbase-ws", 99_990.0 + t * 0.01, t)
        hub.learn(t)
    assert hub.off["coinbase-ws"] == pytest.approx(10.0, abs=0.05)
    # Chainlink goes quiet: the exchange plus the learned offset
    hub.update("coinbase-ws", 99_990.0 + 410 * 0.01, 410.0)
    price, source, fresh = hub.composite(410.0)
    assert fresh and price == pytest.approx(100_000.0 + 410 * 0.01, abs=0.1) and "≈chainlink" in source


def test_price_hub_drops_outliers_frozen_and_stale_feeds():
    hub = PriceHub()
    hub.update("coinbase", 100_000.0, 0.0)
    hub.update("kraken", 100_010.0, 0.0)
    hub.update("bitstamp", 120_000.0, 0.0)  # broken quote
    price, source, fresh = hub.composite(0.0)
    assert price == pytest.approx(100_005.0) and source == "REST (lambat)"
    frozen = PriceHub(frozen_s=30.0)
    for t in range(0, 40):
        frozen.update("coinbase-ws", 100_000.0, t)  # same price for 40 s
    assert not frozen.ok("coinbase-ws", 39.0)
    stale = PriceHub()
    stale.update("coinbase-ws", 100_000.0, 0.0)
    price, source, fresh = stale.composite(60.0)
    assert price == 100_000.0 and not fresh  # only an old price
    assert PriceHub().composite(0.0) == (None, "", False)
    hub.update("kraken", float("nan"), 1.0)  # ignored
    assert hub.quotes["kraken"][0] == 100_010.0


# --- account 1 (DASAR) ---------------------------------------------------------------------

def test_dasar_buys_the_leading_side_then_each_crossing_with_the_next_size():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]))
    a = e.accounts[0]
    path = {START + 1: 100_010.0, START + 20: 99_990.0, START + 40: 100_010.0}

    def price_at(t):
        keys = [k for k in path if k <= t]
        return path[max(keys)] if keys else 100_000.0

    run_ticks(e, START, START + 60, price_at, book_fn=lambda en, t: books(en, t))
    r = a.s["rounds"][str(START)]
    assert [b["side"] for b in r["buys"]] == [UP, DOWN, UP]
    assert [b["want"] for b in r["buys"]] == [5, 7, 9] and r["crosses"] == 2
    assert all(b["lat"] == pytest.approx(0.4, abs=0.21) for b in r["buys"])  # 0.3 s latency, 0.2 s ticks
    fee_up = 0.07 * 0.55 * 0.45
    assert r["buys"][0]["fee"] == pytest.approx(5 * fee_up, abs=1e-6)
    assert r["up_sh"] == pytest.approx(14) and r["dn_sh"] == pytest.approx(7)
    spent = sum(b["cost"] + b["fee"] for b in r["buys"])
    assert r["spent"] == pytest.approx(spent) and a.s["cash"] == pytest.approx(200 - spent)
    assert a.badge == "up"


def test_no_buy_in_the_last_seconds_and_retry_when_the_ask_is_too_high():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig(first_max_price=0.60))]))
    a = e.accounts[0]
    expensive = lambda en, t: books(en, t, up_asks=((0.75, 100),))  # noqa: E731
    run_ticks(e, START, START + 5, lambda t: 100_010.0, book_fn=expensive)
    r = a.s["rounds"][str(START)]
    assert not r["buys"] and r["retry"] == UP and r["skips"]["harga"] == 1  # counted once, retries are quiet
    run_ticks(e, START + 5, START + 8, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    assert len(r["buys"]) == 1 and r["buys"][0]["retry"] and r["buys"][0]["avg"] == pytest.approx(0.55)
    # a crossing with 8 s left is counted but not bought
    late = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]))
    run_ticks(late, START, END - 8, lambda t: 100_010.0 if t < END - 9 else 99_990.0,
              book_fn=lambda en, t: books(en, t))
    lr = late.accounts[0].s["rounds"][str(START)]
    assert [b["side"] for b in lr["buys"]] == [UP]
    assert lr["crosses"] == 1 and lr["crosses_late"] == 1 and lr["skips"]["akhir"] == 1


def test_waits_for_a_usable_book_and_a_reference():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig(allow_estimated_ref=False))]), ref=None)
    a = e.accounts[0]
    run_ticks(e, START, START + 3, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    assert a.badge == "patokan" and not a.s["rounds"][str(START)]["buys"]
    e.set_official_ref(100_000.0, START + 3)
    e.ws_ok = False
    stale_books = lambda en, t: books(en, START - 100, source="rest")  # noqa: E731 - 100 s old
    run_ticks(e, START + 3, START + 6, lambda t: 100_010.0, book_fn=stale_books)
    r = a.s["rounds"][str(START)]
    assert not r["buys"] and r["skips"]["book"] == 1 and r["retry"] == UP
    run_ticks(e, START + 6, START + 8, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t, source="rest"))
    assert len(r["buys"]) == 1


def test_dead_price_stops_buying():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]))
    run_ticks(e, START, START + 3, lambda t: None, book_fn=lambda en, t: books(en, t))
    a = e.accounts[0]
    assert a.badge == "harga_mati" and not a.s["rounds"][str(START)]["buys"]


def test_twap_market_decides_on_the_running_average_in_the_last_minute():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]), mode="twap")
    a = e.accounts[0]
    # well above the reference for most of the round, then a short dip below it at the very end:
    # the live price crosses, the 60-second average does not
    price_at = lambda t: 100_030.0 if t < END - 15 else 99_995.0  # noqa: E731
    run_ticks(e, START, END - 11, price_at, book_fn=lambda en, t: books(en, t))
    r = a.s["rounds"][str(START)]
    assert [b["side"] for b in r["buys"]] == [UP] and r["crosses"] == 0


def test_two_accounts_share_the_book_depth():
    two = KejarConfig(accounts=[asdict(AccountConfig()), asdict(AccountConfig(tag="B1", name="B"))])
    e = ready_engine(two)
    thin = lambda en, t: books(en, t, up_asks=((0.55, 6), (0.58, 100)))  # noqa: E731 - only 6 at 55¢
    run_ticks(e, START, START + 2, lambda t: 100_010.0, book_fn=thin)
    first, second = (acct.s["rounds"][str(START)]["buys"][0] for acct in e.accounts)
    assert first["avg"] == pytest.approx(0.55)
    assert second["avg"] == pytest.approx((1 * 0.55 + 4 * 0.58) / 5)  # the other account took 5 of the 6


def test_fees_off_and_the_taker_delay():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]), fees_enabled=0, taker_delay_s=1.0)
    assert e.fee_terms() == (0.0, 1.0) and e.latency() == pytest.approx(1.3)
    run_ticks(e, START, START + 3, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    b = e.accounts[0].s["rounds"][str(START)]["buys"][0]
    assert b["fee"] == 0 and b["lat"] >= 1.3 - 1e-6
    fallback = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]), fee_rate=None)
    assert fallback.fee_terms() == (0.07, 1.0)


def test_below_the_market_minimum():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig(sizes=[2, 7]))]), min_size=5.0)
    path = lambda t: 100_010.0 if t < START + 10 else 99_990.0  # noqa: E731
    run_ticks(e, START, START + 20, path, book_fn=lambda en, t: books(en, t))
    r = e.accounts[0].s["rounds"][str(START)]
    assert r["skips"]["minimum"] == 1 and [b["want"] for b in r["buys"]] == [7]
    up = ready_engine(KejarConfig(accounts=[asdict(AccountConfig(sizes=[2], below_min="naikkan"))]))
    run_ticks(up, START, START + 3, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    assert up.accounts[0].s["rounds"][str(START)]["buys"][0]["got"] == 5


def test_not_enough_cash_and_broke():
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig(bankroll=2.0))]))
    run_ticks(e, START, START + 3, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    a = e.accounts[0]
    r = a.s["rounds"][str(START)]
    assert not r["buys"] and r["skips"]["saldo"] == 1 and a.s["first_cash_fail"]["butuh"] > 2
    run_ticks(e, START + 3, END + 1, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    e.settle("m1", 1.0, END + 30)
    assert a.s["broke_at"] is not None  # $2 < half of the first size (5 shares): broke
    assert kejar_ui.report_text({"live": {"accounts": [a.view(END + 30)]}}).count("MODAL HABIS") == 1


# --- account 2 (PROYEKSI) -----------------------------------------------------------------------

def test_proyeksi_waits_for_its_start_and_caps_the_first_price():
    e = ready_engine()  # the default pair: A1 dasar, A2 proyeksi (from 180 s left, first buy at most 60¢)
    a1, a2 = e.accounts
    expensive = lambda en, t: books(en, t, up_asks=((0.65, 100),))  # noqa: E731
    run_ticks(e, START, START + 30, lambda t: 100_010.0, book_fn=expensive)
    assert len(a1.s["rounds"][str(START)]["buys"]) == 1  # A1 pays 65¢
    assert a2.badge == "mulai" and not a2.s["rounds"][str(START)]["buys"]
    run_ticks(e, START + 30, END - 175, lambda t: 100_010.0, book_fn=expensive)
    r2 = a2.s["rounds"][str(START)]
    assert not r2["buys"] and r2["retry"] == UP and r2["skips"]["harga"] == 1  # 65¢ > 60¢ cap
    run_ticks(e, END - 175, END - 170, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    assert r2["buys"][0]["avg"] == pytest.approx(0.55) and r2["buys"][0]["left"] <= 180


def test_proyeksi_last_minute_buys_only_a_likely_winner():
    """A2 holds DOWN going into the last minute; the price then climbs past the
    reference. A1 buys UP on the crossing itself; A2 only once the projection gives
    UP at least 80%, and marks it as a projection buy."""
    random.seed(3)
    e = ready_engine(boot=START - 1000)
    walk, p = {}, 99_990.0
    for k in range(START - 1000, START):
        p += random.gauss(0, 1.0)
        walk[k] = p
    climb_at = END - 60

    def price_at(t):
        if t < START:
            return walk[int(t)] - walk[START - 1] + 99_990.0
        if t < climb_at:
            return 99_990.0 + 0.3 * math.sin(t)  # $10 under the reference: DOWN
        return 99_990.0 + (t - climb_at) * 1.5  # crosses the reference about 53 s before the end

    t = run_ticks(e, START - 1000, START, price_at, dt=1.0)
    run_ticks(e, t, END - 12, price_at, book_fn=lambda en, tt: books(en, tt))
    a1, a2 = e.accounts
    r1, r2 = (a.s["rounds"][str(START)] for a in e.accounts)
    assert r2["buys"][0]["side"] == DOWN and 170 <= r2["buys"][0]["left"] <= 180
    late2 = [b for b in r2["buys"] if b["left"] <= 60]
    assert [b["side"] for b in late2] == [UP] and late2[0]["src"] == "proyeksi"
    up1 = [b for b in r1["buys"] if b["side"] == UP and b["left"] <= 60]
    assert up1 and up1[0]["src"] == "live"
    # A1 bought at the crossing; A2 waited for a clear lead ($5+ with this volatility)
    assert late2[0]["left"] < up1[0]["left"] - 1.0
    lead = price_at(END - late2[0]["left"]) - 100_000.0
    assert lead > 4.0


def test_proyeksi_alarm_both_sides_jumping_is_noise():
    e = ready_engine()
    a2 = e.accounts[1]
    run_ticks(e, START, START + 1, lambda t: 100_000.0, book_fn=lambda en, t: books(en, t))

    def jump(en, t):
        books(en, t, up_asks=((0.70, 100),), down_asks=((0.62, 100),))
    run_ticks(e, START + 1, START + 2, lambda t: 100_000.0, book_fn=jump)
    assert a2.surge is None and a2.noise_until > START + 1
    solo = ready_engine()
    run_ticks(solo, START, START + 1, lambda t: 100_000.0, book_fn=lambda en, t: books(en, t))
    run_ticks(solo, START + 1, START + 2, lambda t: 100_000.0,
              book_fn=lambda en, t: books(en, t, up_asks=((0.70, 100),)))
    assert solo.accounts[1].surge and solo.accounts[1].surge["side"] == UP


# --- results, the reference, restarts -------------------------------------------------------------

def played_engine(cfg=None):
    e = ready_engine(cfg or KejarConfig(accounts=[asdict(AccountConfig())]))
    path = lambda t: 100_010.0 if t < START + 20 else 99_990.0  # noqa: E731 - UP 5, then DOWN 7
    run_ticks(e, START, END + 0.4, path, book_fn=lambda en, t: books(en, t))
    return e


@pytest.mark.parametrize("payout, winner", [(1.0, "UP"), (0.0, "DOWN"), (0.5, "50-50")])
def test_settle_pays_from_polymarkets_result(payout, winner):
    e = played_engine()
    a = e.accounts[0]
    r = a.s["rounds"][str(START)]
    assert r["status"] == "tunggu" and e.due_for_result(END + 1)[0]["market_id"] == "m1"
    settled = []
    e.on_settled = lambda tag, rr: settled.append((tag, rr["pnl"]))
    spent = r["spent"]
    e.settle("m1", payout, END + 30)
    expect = 5 * payout + 7 * (1 - payout)
    assert r["payout"] == pytest.approx(expect) and r["pnl"] == pytest.approx(expect - spent)
    assert r["winner"] == winner and settled == [("A1", pytest.approx(expect - spent))]
    assert a.s["cash"] == pytest.approx(200 - spent + expect) and not e.state["unsettled"]
    st = a.s["stats"]
    assert st["rounds_played"] == 1 and st["pnl_total"] == pytest.approx(expect - spent)
    assert st["results"][r["win_src"]] == 1
    assert a.s["cash"] == pytest.approx(a.s["bankroll"] + st["pnl_total"] - a.locked())


def test_no_result_in_24_hours_refunds():
    e = played_engine()
    a = e.accounts[0]
    r = a.s["rounds"][str(START)]
    spent = r["spent"]
    assert not e.expired(END + 3600) and e.expired(END + 24 * 3600)
    e.settle("m1", None, END + 24 * 3600, expired=True)
    assert r["win_src"] == "kedaluwarsa" and r["pnl"] == 0 and a.s["cash"] == pytest.approx(200.0)
    assert spent > 0


def test_estimated_reference_and_calibration_pick_the_better_estimator():
    cfg = KejarConfig(accounts=[asdict(AccountConfig())])
    e = Engine(cfg, now=START - 3000)
    e.ws_ok = True
    # official reference = our price at the start + 12 (rounds 1-6); the 60 s average is noisier
    t = START - 3000
    random.seed(5)
    for i in range(6):
        st = START - 1800 + i * 300
        while t < st + 2:
            noise = 8 * math.sin(t / 7.0)
            e.tick(t, 100_000.0 + noise, "chainlink", True)
            t += 1
        e.set_market(market(start=st, market_id=f"c{i}"), st)
        e.tick(st + 1.0, 100_000.0 + 8 * math.sin((st + 1) / 7.0), "chainlink", True)
        point = e.tape.at(st, 3)
        e.set_official_ref(point + 12.0, st + 2)
    info = e.basis_info("titik")
    assert info["method"] == "point" and info["basis"] == pytest.approx(12.0) and info["n"] == 6
    assert "twap" in info["by_method"]
    # a new market without the official reference yet: our estimate = point + 12
    st = START
    while t < st + 2:
        e.tick(t, 100_000.0 + 8 * math.sin(t / 7.0), "chainlink", True)
        t += 1
    e.set_market(market(start=st, market_id="new"), st)
    e.tick(st + 1.5, 100_000.0, "chainlink", True)
    assert e.window["est"] == pytest.approx(e.window["point_raw"] + 12.0)
    assert e.ctx.ptb_src == "estimasi"


def test_restart_drops_orders_in_flight_and_waits_for_results(tmp_path):
    e = ready_engine(KejarConfig(accounts=[asdict(AccountConfig())]))
    run_ticks(e, START, START + 2.1, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    r = e.accounts[0].s["rounds"][str(START)]
    r["pending"].append({"side": DOWN, "t": START + 2, "src": "live"})
    state = json.loads(json.dumps(e.state))  # what was on disk
    later = Engine(KejarConfig.from_dict(state["config"]), state, now=END + 60)
    r2 = later.accounts[0].s["rounds"][str(START)]
    assert r2["pending"] == [] and r2["status"] == "tunggu"
    assert later.window is None and later.state["unsettled"][0]["market_id"] == "m1"
    assert later.accounts[0].s["cash"] == pytest.approx(e.accounts[0].s["cash"])
    # booting in the middle of a round: that round is not played
    mid = Engine(KejarConfig(accounts=[asdict(AccountConfig())]), now=START + 100)
    mid.ws_ok = True
    mid.set_market(market(ref=100_000.0), START + 100)
    run_ticks(mid, START + 100, START + 103, lambda t: 100_010.0, book_fn=lambda en, t: books(en, t))
    assert str(START) not in mid.accounts[0].s["rounds"] and mid.accounts[0].badge == "tunggu"


def test_config_validation():
    with pytest.raises(KejarError):
        KejarConfig(web_port=80).validate()
    with pytest.raises(KejarError):
        KejarConfig(accounts=[asdict(AccountConfig()), asdict(AccountConfig())]).validate()
    with pytest.raises(KejarError):
        AccountConfig(strategy="acak").validate()
    with pytest.raises(KejarError):
        AccountConfig(max_price=1.5).validate()
    with pytest.raises(KejarError):
        AccountConfig(sizes=[]).validate()
    cfg = KejarConfig.from_dict({"web_port": "8090", "unknown": 1}).validate()
    assert cfg.web_port == 8090 and [a["tag"] for a in cfg.accounts] == ["A1", "A2"]


def test_an_hour_of_rounds_keeps_the_books_straight():
    """Twelve rounds of a random walk, a TWAP market whose reference sits $7 above our
    feed: money is conserved, sizes follow the sequence, nothing is bought in the last
    10 seconds, A2 never pays over 60¢ for a first buy, and the $7 is learned."""
    random.seed(11)
    t0 = START
    path, p = {}, 100_000.0
    for k in range(t0 - 1200, t0 + 3600 + 400):
        p += random.gauss(0, 2.0)
        path[k] = p
    e = Engine(KejarConfig(), now=t0 - 900)
    refs = {}
    t = float(t0 - 900)
    while t < t0 + 3600 + 120:
        cur = int(t) // 300 * 300
        w = e.window
        if (not w or w["start_ts"] != cur) and t >= cur:
            refs[cur] = sum(path[k] for k in range(cur - 60, cur)) / 60 + 7.0
            e.set_market(market(start=cur, mode="twap", market_id=f"h{cur}", up=f"{cur}U", down=f"{cur}D"), t)
        if e.window and t >= cur + 6:
            e.set_official_ref(refs[cur], t)
        if e.window:
            left = max(1.0, cur + 300 - t)
            pu = normal_cdf((path[int(t)] - refs[cur]) / (2.0 * math.sqrt(left)))
            for tok, pr in ((f"{cur}U", pu), (f"{cur}D", 1 - pu)):
                ask = min(0.99, max(0.01, round(pr + 0.01, 2)))
                e.book(tok).replace([(max(0.01, ask - 0.01), 100)], [(ask, 50), (min(0.99, ask + 0.01), 500)], t,
                                    "ws")
        e.ws_ok = True
        e.tick(t, path[int(t)] - 7.0, "chainlink", True)
        for u in e.due_for_result(t):
            if t >= u["end_ts"] + 30:
                st = u["start_ts"]
                final = sum(path[k] for k in range(st + 240, st + 300)) / 60
                e.settle(u["market_id"], 1.0 if final >= refs[st] else 0.0, t)
        t = round(t + 0.25, 6)
    assert e.basis_now["method"] == "twap" and e.basis_now["basis"] == pytest.approx(14.0, abs=0.01)  # -7 feed, +7 ref
    for a in e.accounts:
        st = a.s["stats"]
        assert st["rounds_seen"] >= 10
        assert a.s["cash"] == pytest.approx(a.s["bankroll"] + st["pnl_total"] - a.locked(), abs=1e-6)
        for r in a.s["recent"]:
            wants = [b["want"] for b in r["buys"]]
            assert wants == a.cfg.sizes[:len(wants)]
            assert all(b["left"] >= a.cfg.stop_last_s for b in r["buys"])
            if a.cfg.strategy == "proyeksi" and r["buys"]:
                assert r["buys"][0]["avg"] <= 0.60 + 1e-9 and r["buys"][0]["left"] <= 180
        view = a.view(t)
        json.dumps(view, allow_nan=False)
    assert sum(a.s["stats"]["buys"] for a in e.accounts) > 20


# --- the live runner against local servers ---------------------------------------------------------

class Servers:
    """Local stand-ins for the CLOB market websocket, Polymarket's Chainlink stream and
    the Coinbase, Kraken and Bitstamp trade streams."""

    def __init__(self, price: float):
        self.price = price
        self.subs: dict[str, list] = {"clob": [], "rtds": [], "coinbase": [], "kraken": [], "bitstamp": []}
        self.ready = threading.Event()

    async def _pongs(self, ws, seconds: float = 30.0):
        end = time.time() + seconds
        while time.time() < end:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=0.2)
            except asyncio.TimeoutError:
                continue
            if message == "PING":
                await ws.send("PONG")

    async def clob(self, ws):
        self.subs["clob"].append(json.loads(await ws.recv()))
        await ws.send(json.dumps([
            {"event_type": "book", "asset_id": UPT, "bids": [{"price": "0.50", "size": "100"}],
             "asks": [{"price": "0.56", "size": "200"}, {"price": "0.57", "size": "300"}]},
            {"event_type": "book", "asset_id": DNT, "bids": [{"price": "0.43", "size": "100"}],
             "asks": [{"price": "0.46", "size": "200"}]},
            # in the same message, so that no buy can come between the two
            {"event_type": "price_change", "market": "0xcond", "price_changes": [
                {"asset_id": UPT, "price": "0.55", "size": "40", "side": "SELL"}]},
        ]))
        await self._pongs(ws)

    async def rtds(self, ws):
        self.subs["rtds"].append(await ws.recv())
        while True:
            stamp = int(time.time() * 1000)
            await ws.send(json.dumps({"topic": "crypto_prices_chainlink", "type": "update",
                                      "payload": {"symbol": "btc/usd", "timestamp": stamp, "value": self.price}}))
            await asyncio.sleep(0.25)

    async def coinbase(self, ws):
        self.subs["coinbase"].append(json.loads(await ws.recv()))
        while True:
            await ws.send(json.dumps({"type": "ticker", "price": str(self.price - 10)}))
            await asyncio.sleep(0.1)

    async def kraken(self, ws):
        self.subs["kraken"].append(json.loads(await ws.recv()))
        await ws.send(json.dumps({"channel": "trade", "type": "snapshot", "data": [{"price": 1.0}]}))
        while True:
            await ws.send(json.dumps({"channel": "trade", "type": "update",
                                      "data": [{"symbol": "BTC/USD", "price": self.price - 9}]}))
            await asyncio.sleep(0.2)

    async def bitstamp(self, ws):
        self.subs["bitstamp"].append(json.loads(await ws.recv()))
        while True:
            await ws.send(json.dumps({"event": "trade", "channel": "live_trades_btcusd",
                                      "data": {"price": self.price - 11}}))
            await asyncio.sleep(0.3)

    def run(self):
        from websockets.asyncio.server import serve

        async def main():
            self.stop = asyncio.get_running_loop().create_future()
            names = ("clob", "rtds", "coinbase", "kraken", "bitstamp")
            servers = [await serve(getattr(self, n), "127.0.0.1", 0).__aenter__() for n in names]
            self.urls = {n: f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}" for n, s in zip(names, servers)}
            self.loop = asyncio.get_running_loop()
            self.ready.set()
            await self.stop
            for s in servers:
                s.close()

        asyncio.run(main())

    def close(self):
        self.loop.call_soon_threadsafe(self.stop.set_result, None)


class FakeGamma:
    """Gamma for the market that starts at START: found by its slug, official reference
    after a moment, fee schedule and taker delay; nothing for any other window."""

    def __init__(self, *a, **k):
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append(url)
        slug = f"btc-updown-5m-{START}"
        if url.endswith(f"/events/slug/{slug}"):
            raw = {"id": "m1", "conditionId": "0xcond", "slug": slug,
                   "question": "Bitcoin Up or Down - December 18, 6:25AM-6:30AM ET",
                   "outcomes": json.dumps(["Up", "Down"]), "clobTokenIds": json.dumps([UPT, DNT]),
                   "eventStartTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(START)),
                   "endDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(END)),
                   "orderPriceMinTickSize": 0.01, "orderMinSize": 5, "closed": False, "acceptingOrders": True,
                   "feesEnabled": True, "feeSchedule": {"rate": 0.072, "exponent": 1, "takerOnly": True},
                   "takerDelayMs": 250,
                   "description": "This market will resolve to \"Up\" if the price ... is greater than or equal to"}
            return {"slug": slug, "title": raw["question"], "markets": [raw],
                    "eventMetadata": {"priceToBeat": 100_000.0}}
        if "/events/slug/" in url:
            resp = requests.Response()
            resp.status_code = 404
            raise requests.HTTPError(response=resp)
        if "/markets" in url:
            return {"data": [], "next_cursor": None} if url.endswith("keyset") else []
        raise AssertionError(url)


class NoNetwork:
    def __init__(self):
        self.headers = {}

    def get(self, *a, **k):
        raise requests.ConnectionError("tidak ada jaringan di tes")


def test_live_runner_end_to_end(tmp_path, monkeypatch):
    """Real loops, local streams: the market is found through Gamma's slug with its fee
    and delay, the official reference arrives, all five streams feed the price and the
    book, account 1 buys UP at the streamed ask, the files are written, and the
    official result settles it."""
    servers = Servers(price=100_150.0)
    thread = threading.Thread(target=servers.run, daemon=True)
    thread.start()
    assert servers.ready.wait(5)
    t0 = time.time()
    clock = lambda: START - 1.0 + (time.time() - t0)  # noqa: E731 - 1 s before the market opens
    monkeypatch.setattr(klive, "Client", FakeGamma)
    monkeypatch.setattr(klive, "fetch_book", lambda client, token: {"bids": [], "asks": []})
    monkeypatch.setattr(klive.requests, "Session", NoNetwork)
    runner = klive.KejarRunner(tmp_path, KejarConfig(), clock=clock, urls=servers.urls)

    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(8.0, stop.set)  # room for a slow 1-vCPU VPS
        await runner.run(stop)

    try:
        asyncio.run(go())
    finally:
        servers.close()
    e = runner.engine
    w = e.window
    assert w and w["market_id"] == "m1" and w["ref_source"] == "resmi" and w["ref"] == 100_000.0
    assert e.fee_terms() == (0.072, 1.0) and e.latency() == pytest.approx(0.55)
    sub = json.loads(servers.subs["rtds"][0])
    assert sub["subscriptions"][0]["topic"] == "crypto_prices_chainlink"
    assert sub["subscriptions"][0]["filters"] == '{"symbol":"btc/usd"}'  # compact, as Polymarket wants it
    assert servers.subs["clob"][0]["assets_ids"][:2] == [UPT, DNT] and servers.subs["clob"][0]["type"] == "market"
    assert servers.subs["kraken"][0]["params"]["symbol"] == ["BTC/USD"]
    assert servers.subs["bitstamp"][0]["data"]["channel"] == "live_trades_btcusd"
    a1 = e.accounts[0]
    r = a1.s["rounds"][str(START)]
    assert r["buys"] and r["buys"][0]["side"] == UP and r["buys"][0]["want"] == 5
    assert r["buys"][0]["avg"] == pytest.approx(0.55)  # the price_change level from the stream
    assert r["buys"][0]["fee"] == pytest.approx(5 * 0.072 * 0.55 * 0.45, abs=1e-6)
    live_json = read_json(tmp_path / "kejar" / "live.json")
    assert live_json["market"]["ref_source"] == "resmi"
    for name in ("chainlink", "coinbase-ws", "kraken-ws", "bitstamp-ws", "clob"):
        assert live_json["feeds"][name]["ok"], name
    assert live_json["feeds"]["coinbase-ws"]["off"] == pytest.approx(10.0, abs=0.5)
    assert live_json["price"]["source"].startswith("chainlink") and live_json["books"]["up"]["source"] == "ws"
    assert live_json["accounts"][0]["round"]["buys"] and len(live_json["chart"]) >= 3
    json.dumps(kejar_web.finite(live_json), allow_nan=False)
    assert read_json(tmp_path / "kejar" / "state.json")["accounts"]["A1"]["rounds"][str(START)]["buys"]
    assert "BELI" in (tmp_path / "kejar" / "kejar.log").read_text()

    # the market ends; Polymarket's result settles it and the round goes to the CSV
    e.tick(END + 1, 100_150.0, "chainlink", True)
    runner.clock = lambda: END + 30
    raw = {"id": "m1", "outcomes": json.dumps(["Down", "Up"]), "outcomePrices": json.dumps(["0", "1"]),
           "closed": True, "umaResolutionStatus": "resolved"}
    monkeypatch.setattr(klive, "fetch_markets_by_id", lambda client, ids: {"m1": raw})
    spent = r["spent"]
    asyncio.run(runner.step_settle(None))
    assert r["winner"] == "UP" and r["pnl"] == pytest.approx(r["up_sh"] - spent)
    rows = (tmp_path / "kejar" / "riwayat_A1.csv").read_text().splitlines()
    assert rows[0].startswith("mulai_wib,") and ",UP,resmi," in rows[1]


def test_book_events_both_shapes():
    e = Engine(KejarConfig(), now=START)
    klive.apply_book_event(e, {"event_type": "book", "asset_id": UPT, "buys": [{"price": "0.4", "size": "5"}],
                               "sells": [{"price": "0.6", "size": "7"}]}, START)
    assert e.book(UPT).best_ask() == 0.6 and e.book(UPT).source == "ws"
    klive.apply_book_event(e, {"event_type": "price_change", "asset_id": UPT,
                               "changes": [{"price": "0.58", "size": "3", "side": "SELL"}]}, START + 1)
    assert e.book(UPT).best_ask() == 0.58
    klive.apply_book_event(e, {"event_type": "price_change", "price_changes": [
        {"asset_id": UPT, "price": "0.58", "size": "0", "side": "SELL"}, {"asset_id": UPT, "price": "x"}]}, START + 2)
    assert e.book(UPT).best_ask() == 0.6
    assert klive.kraken_value(json.dumps({"channel": "trade", "type": "snapshot", "data": [{"price": 5}]})) is None
    assert klive.kraken_value(json.dumps({"channel": "trade", "type": "update", "data": [{"price": 7}]})) == 7
    assert klive.bitstamp_value(json.dumps({"event": "trade", "data": {"price": "86000.5"}})) == 86_000.5
    assert klive.bitstamp_value(json.dumps({"event": "bts:subscription_succeeded", "data": {}})) is None


def test_serve_writes_problem_and_reset_keeps_settings_and_key(tmp_path):
    folder = tmp_path / "kejar"
    folder.mkdir()
    (folder / "state.json").write_text(json.dumps({"version": 99}))
    assert klive.serve(tmp_path, wait_on_error=0, web=False) == 1
    assert "versi lain" in read_json(folder / "galat.json")["error"]
    view = klive.load_view(tmp_path)
    assert view["problem"] and not view["alive"]
    klive.save_config(tmp_path, KejarConfig(web_port=8091))
    token = kejar_web.ensure_token(tmp_path)
    with RunLock(folder / "kejar.lock", "jalan"):
        with pytest.raises(Exception, match="masih berjalan"):
            klive.reset(tmp_path)
    moved = klive.reset(tmp_path, stamp="x")
    assert moved.name == "kejar.lama-x" and (moved / "state.json").exists()
    assert klive.load_config(tmp_path).web_port == 8091 and not (folder / "state.json").exists()
    assert kejar_web.ensure_token(tmp_path) == token
    assert (folder / "web_token.txt").stat().st_mode & 0o777 == 0o600


# --- the web dashboard ----------------------------------------------------------------------------

def http_get(port, path, cookie=None, method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Cookie": cookie} if cookie else {}
    conn.request(method, path, headers=headers)
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), body


@pytest.fixture
def web(tmp_path):
    (tmp_path / "kejar").mkdir()
    live_view = {"pid": 0, "heartbeat": time.time(), "price": {"value": float("nan"), "fresh": True},
                 "accounts": [], "chart": [[1, float("inf")]]}
    (tmp_path / "kejar" / "live.json").write_text(json.dumps(live_view))
    server = kejar_web.start_server(tmp_path, 0, host="127.0.0.1")
    yield tmp_path, server.server_address[1], kejar_web.ensure_token(tmp_path)
    server.shutdown()
    server.server_close()


def test_web_needs_the_key_and_keeps_it_in_a_cookie(web):
    base, port, token = web
    assert http_get(port, "/health")[0] == 200
    status, headers, body = http_get(port, "/")
    assert status == 401 and b"probbot kejar web" in body
    assert http_get(port, "/api/status")[0] == 401
    assert http_get(port, "/?k=salah")[0] == 401
    status, headers, _ = http_get(port, f"/?k={token}")
    assert status == 303 and headers["Location"] == "/"
    cookie = headers["Set-Cookie"].split(";")[0]
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]
    status, headers, page = http_get(port, "/", cookie=cookie)
    assert status == 200 and b"KEJAR" in page and headers["X-Frame-Options"] == "DENY"
    assert "default-src 'none'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
    status, _, body = http_get(port, "/api/status", cookie=cookie)
    data = json.loads(body)  # NaN and infinity arrive as null: valid JSON for the browser
    assert status == 200 and data["live"]["price"]["value"] is None and data["live"]["chart"] == [[1, None]]
    assert data["alive"] is False
    assert http_get(port, f"/api/status?k={token}")[0] == 200
    assert http_get(port, "/api/status", cookie="pk=salah")[0] == 401
    assert http_get(port, "/nope", cookie=cookie)[0] == 404
    assert http_get(port, "/api/status", cookie=cookie, method="POST")[0] == 405
    assert http_get(port, "/", cookie=cookie, method="HEAD")[0] == 200


def test_web_helpers(tmp_path, monkeypatch):
    t1 = kejar_web.ensure_token(tmp_path)
    assert len(t1) >= 20 and kejar_web.ensure_token(tmp_path) == t1
    assert kejar_web.new_token(tmp_path) != t1
    assert kejar_web.dashboard_url("203.0.113.7", 8080, "abc") == "http://203.0.113.7:8080/?k=abc"
    assert kejar_web.is_private("192.168.1.5") and kejar_web.is_private("10.0.0.1") and kejar_web.is_private(None)
    assert not kejar_web.is_private("203.0.113.7") and not kejar_web.is_private("bukan.ip")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert not kejar_web.port_free(s.getsockname()[1], host="127.0.0.1")

    class Done:
        def __init__(self, out="", code=0):
            self.stdout, self.stderr, self.returncode = out, "", code

    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        if argv[1] == "status":
            return Done("Status: active\n\nTo                         Action      From\n22/tcp  ALLOW  Anywhere\n")
        return Done("Rule added")

    monkeypatch.setattr(kejar_web.os, "geteuid", lambda: 0)
    monkeypatch.setattr(kejar_web.shutil, "which", lambda name: "/usr/sbin/ufw")
    assert "dibuka" in kejar_web.open_firewall(8080, run=fake_run) and calls[-1] == ["ufw", "allow", "8080/tcp"]
    already = lambda argv, **kw: Done("Status: active\n8080/tcp                   ALLOW       Anywhere\n")  # noqa: E731
    assert "sudah" in kejar_web.open_firewall(8080, run=already)
    off = lambda argv, **kw: Done("Status: inactive\n")  # noqa: E731
    assert "tidak aktif" in kejar_web.open_firewall(8080, run=off)
    monkeypatch.setattr(kejar_web.os, "geteuid", lambda: 1000)
    assert "tidak diubah" in kejar_web.open_firewall(8080, run=fake_run)


def test_page_script_is_safe_and_valid(tmp_path):
    page = kejar_web.PAGE.read_text()
    script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert bad not in script, bad
    assert not re.search(r"(src|href)=[\"']https?://", page)  # nothing loaded from elsewhere
    assert "/api/status" in script and "textContent" in script
    node = shutil.which("node")
    if node:
        js = tmp_path / "page.js"
        js.write_text(script)
        result = subprocess.run([node, "--check", str(js)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


# --- the Termux screen and the commands --------------------------------------------------------

def sample_view():
    e = played_engine(KejarConfig())
    e.settle("m1", 0.0, END + 30)
    e.set_market(market(start=END, market_id="m2", up="u2", down="d2", ref=100_020.0), END + 31)
    e.ws_ok = True
    e.book("u2").replace([(0.4, 10)], [(0.42, 30), (0.43, 50)], END + 40, "ws")
    e.book("d2").replace([(0.55, 10)], [(0.58, 30)], END + 40, "ws")
    e.tick(END + 40, 100_030.0, "chainlink", True)
    accounts = [a.view(END + 40) for a in e.accounts]
    live_view = {"pid": 1, "heartbeat": END + 40, "asset": "btc", "minutes": 5, "web_port": 8080,
                 "price": {"value": 100_030.0, "raw": 100_030.0, "source": "chainlink", "fresh": True},
                 "basis": e.basis_now, "market": {k: e.window.get(k) for k in (
                     "market_id", "slug", "title", "start_ts", "end_ts", "min_size", "mode", "taker_delay_s", "ref",
                     "ref_source", "est", "est_method")},
                 "signal": {"px": 100_030.0, "fresh": True, "ptb": 100_020.0, "ptb_src": "resmi", "left": 260,
                            "proj": None, "sigma": 1.5, "margin": 10.0, "mode": "titik"},
                 "books": {"up": {"bid": 0.4, "ask": 0.42, "asks": [[0.42, 30]], "bids": [[0.4, 10]], "age": 0.5,
                                  "source": "ws", "ok": True}},
                 "fee": {"rate": 0.07, "exp": 1.0, "latency": 0.3}, "chart": [], "accounts": accounts,
                 "feeds": {"chainlink": {"label": "Chainlink", "ok": True}, "kraken-ws": {"label": "kraken-ws"}},
                 "events": e.state["events"][-15:], "market_error": None, "errors": {}, "unsettled": 0}
    return {"live": live_view, "alive": True, "stale": False, "now": END + 40, "problem": None, "has_state": True}


@pytest.mark.parametrize("width", [40, 46, 62])
def test_dashboard_fits_the_phone(width):
    view = sample_view()
    console = Console(file=io.StringIO(), width=width, height=300, color_system="truecolor", force_terminal=True)
    console.print(kejar_ui.render(view, console, now=END + 40))
    plain = io.StringIO()
    Console(file=plain, width=width, height=300, color_system=None).print(
        kejar_ui.render(view, Console(file=io.StringIO(), width=width, height=300), now=END + 40))
    lines = plain.getvalue().splitlines()
    assert all(len(line) <= width for line in lines)
    joined = plain.getvalue()
    for word in ("KEJAR·BALIK", "PAPER", "LIVE", "PASAR", "AKUN 1", "AKUN 2", "ORDER BOOK", "RIWAYAT", "FEED",
                 "KEJADIAN", "RESMI", "Menang/kalah", "DOWN"):
        assert word in joined, word
    assert re.search(r"\$\d", joined)


def test_dashboard_short_screen_never_started_and_menu_line(tmp_path):
    view = sample_view()
    plain = io.StringIO()
    console = Console(file=plain, width=46, height=34, color_system=None)
    console.print(kejar_ui.render(view, console, now=END + 40))
    joined = plain.getvalue()
    assert "KEJAR·BALIK" in joined and "PASAR" in joined and "UANG VIRTUAL" in joined and "KEJADIAN" not in joined
    empty = klive.load_view(tmp_path)
    plain = io.StringIO()
    console = Console(file=plain, width=40, height=40, color_system=None)
    console.print(kejar_ui.render(empty, console))
    assert "Belum pernah dijalankan" in plain.getvalue()
    assert "belum dinyalakan" in kejar_ui.brief(empty).plain
    line = kejar_ui.brief(view).plain
    assert "jalan" in line and "A1" in line and "A2" in line
    report = kejar_ui.report_text(view)
    assert "AKUN 1" in report and "AKUN 2" in report and "Uang virtual" in report


def run_cli(argv, base):
    from probbot import __main__ as cli

    out = io.StringIO()
    console = Console(file=out, width=70, color_system=None)
    args = cli.build_parser().parse_args(argv)
    code = args.func(args, console, base)
    return code, out.getvalue()


@pytest.fixture
def no_services(monkeypatch):
    """Nothing here may start, stop or open anything on the machine running the tests."""
    calls = {"start": [], "stop": [], "firewall": []}
    monkeypatch.setattr(service, "start", lambda svc, base: calls["start"].append(svc.name) or "systemd")
    monkeypatch.setattr(service, "stop", lambda svc, base, wait=15.0: calls["stop"].append(svc.name) or True)
    monkeypatch.setattr(service, "active", lambda svc, base: False)
    monkeypatch.setattr(service, "restart_if_active", lambda svc, base: False)
    monkeypatch.setattr(kejar_cli, "open_firewall", lambda port: calls["firewall"].append(port) or "tes")
    monkeypatch.setattr(kejar_cli, "local_ip", lambda: "203.0.113.9")
    return calls


def test_cli_status_log_report_before_first_start(tmp_path, no_services):
    code, out = run_cli(["kejar", "status"], tmp_path)
    assert code == 0 and "Belum pernah dijalankan" in out
    assert "kosong" in run_cli(["kejar", "log"], tmp_path)[1]
    assert "Belum ada data" in run_cli(["kejar", "laporan"], tmp_path)[1]


def test_cli_on_saves_settings_opens_the_port_and_refuses_new_money_without_reset(tmp_path, no_services):
    code, out = run_cli(["kejar", "on", "--modal", "300", "--port", "8095"], tmp_path)
    assert code == 0 and "menyala" in out and no_services["start"] == ["probbot-kejar"]
    assert no_services["firewall"] == [8095]
    cfg = klive.load_config(tmp_path)
    assert cfg.web_port == 8095 and [a["bankroll"] for a in cfg.accounts] == [300, 300]
    assert (tmp_path / "kejar" / "web_token.txt").exists()
    e = Engine(cfg, now=START)
    (tmp_path / "kejar" / "state.json").write_text(json.dumps(e.state))
    code, out = run_cli(["kejar", "on", "--modal", "100"], tmp_path)
    assert code == 1 and "reset" in out and len(no_services["start"]) == 1
    code, out = run_cli(["kejar", "on", "--port", "8096"], tmp_path)  # only the port: no reset needed
    assert code == 0 and read_json(tmp_path / "kejar" / "state.json")["config"]["web_port"] == 8096
    assert klive.load_config(tmp_path).web_port == 8096


def test_cli_on_stops_polybid_first(tmp_path, no_services, monkeypatch):
    monkeypatch.setattr(service, "active", lambda svc, base: svc.name == "probbot-polybid")
    code, out = run_cli(["kejar", "on"], tmp_path)
    assert code == 0 and no_services["stop"] == ["probbot-polybid"] and "Polybid" in out


def test_cli_web_prints_a_copyable_address(tmp_path, no_services):
    code, out = run_cli(["kejar", "web"], tmp_path)
    token = (tmp_path / "kejar" / "web_token.txt").read_text().strip()
    assert code == 0 and f"http://203.0.113.9:8080/?k={token}" in out.replace("\n", "")
    url_line = next(line for line in out.splitlines() if line.startswith("http://"))
    assert "│" not in url_line and "belum menyala" in out
    code, out = run_cli(["kejar", "web", "--token-baru"], tmp_path)
    assert (tmp_path / "kejar" / "web_token.txt").read_text().strip() != token and "Kunci baru" in out


def test_cli_reset_with_yes(tmp_path, no_services):
    klive.save_config(tmp_path, KejarConfig())
    (tmp_path / "kejar" / "state.json").write_text("{}")
    code, out = run_cli(["kejar", "reset", "--ya"], tmp_path)
    assert code == 0 and "kejar.lama-" in out.replace("\n", "")


def test_menu_lists_kejar_and_polybid():
    from probbot import ui

    keys = {k: label for k, _, label in ui.MENU}
    assert "Kejar" in keys["9"] and "Polybid" in keys["10"]


def test_unit_file_and_background_engine_with_web(tmp_path, monkeypatch):
    text = service.unit_text(service.KEJAR, tmp_path, python="/opt/venv/bin/python", repo=Path("/root/Airdrop"))
    assert 'ExecStart="/opt/venv/bin/python" -m probbot kejar jalan' in text and "MemoryMax=350M" in text
    monkeypatch.setattr(service, "use_systemd", lambda: False)
    monkeypatch.setattr(service, "systemd_available", lambda: False)
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # a dead port: the engine reaches nothing outside
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    klive.save_config(tmp_path, KejarConfig(web_port=port))
    token = kejar_web.ensure_token(tmp_path)
    assert "latar belakang" in service.start(service.KEJAR, tmp_path)
    try:
        deadline = time.time() + 25
        while time.time() < deadline and not (tmp_path / "kejar" / "live.json").exists():
            time.sleep(0.2)
        assert (tmp_path / "kejar" / "live.json").exists(), (tmp_path / "kejar" / "layanan.log").read_text()
        assert service.active(service.KEJAR, tmp_path) and klive.load_view(tmp_path)["alive"]
        status = None
        while time.time() < deadline and status != 200:
            try:
                status, _, body = http_get(port, f"/api/status?k={token}")
            except OSError:
                time.sleep(0.2)
        assert status == 200 and json.loads(body)["alive"] is True
    finally:
        assert service.stop(service.KEJAR, tmp_path, wait=20)
    assert not service.active(service.KEJAR, tmp_path)
    assert "kejar-balik berhenti" in (tmp_path / "kejar" / "kejar.log").read_text()


def test_no_order_sending_code():
    """Kejar-Balik only reads: no signing, no keys, no order endpoint."""
    root = REPO / "probbot"
    text = "".join(p.read_text() for p in root.glob("kejar*.py")) + (root / "web" / "kejar.html").read_text()
    for word in ("private_key", "post_order", "/order", "create_order", "eth_account", "sign(", "PRIVATE_KEY",
                 "polymarket.env", "relayer"):
        assert word not in text, word
