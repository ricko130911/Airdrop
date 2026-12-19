"""Polybid 99¢ (paper): model, order rules, fills from real trades, settlement,
the live runner against local websocket servers, the dashboard and the commands.
No test touches the network."""
from __future__ import annotations

import asyncio
import io
import json
import math
import threading
import time
from pathlib import Path

import pytest
import requests
from rich.console import Console

from probbot import polybid_live as live
from probbot import polybid_ui as pui
from probbot import service
from probbot.files import RunLock, read_json
from probbot.polybid import (
    Book, Polybid, PolybidConfig, PolybidError, PriceTape, Signal, level_queue, make_signal, resolution_mode,
    reversal_probability, student_t_cdf4, summary, wilson_interval, would_cross,
)

START = 1_766_000_100  # a multiple of 300
END = START + 300
UP, DOWN = "tok-up", "tok-down"


def market(start=START, ref=None, mode="titik", market_id="m1"):
    return {"market_id": market_id, "condition_id": "0xcond", "slug": f"btc-updown-5m-{start}",
            "title": "Bitcoin Up or Down - December 18, 6:25AM-6:30AM ET", "start_ts": start, "end_ts": start + 300,
            "up_token": UP, "down_token": DOWN, "up_label": "Up", "down_label": "Down", "tick": 0.01,
            "min_size": 5.0, "mode": mode, "rule": "", "ref": ref}


def ready_bot(cfg=None, price=100_100.0, ref=100_000.0, now=END - 60, up_bid99=1_000.0, **book):
    """A bot in the bid zone with a clear UP lead and a book without crossing asks."""
    cfg = cfg or PolybidConfig()
    bot = Polybid(cfg, now=START)
    bot.start_window(market(), START)
    bot.set_reference(ref, "resmi", START)
    for t in range(int(now) - 40, int(now)):
        bot.tape.add(t, price)
    up_bids = book.get("up_bids", [(0.99, up_bid99), (0.98, 500.0)])
    bot.book(UP).replace(up_bids, book.get("up_asks", []), now, "ws")
    bot.book(DOWN).replace(book.get("down_bids", []), book.get("down_asks", [(0.01, up_bid99)]), now, "ws")
    return bot


# --- the model ------------------------------------------------------------------------------

def test_student_t_cdf_matches_known_values():
    assert student_t_cdf4(0.0) == pytest.approx(0.5)
    assert student_t_cdf4(2.776) == pytest.approx(0.975, abs=5e-4)  # t table, df 4
    assert student_t_cdf4(-1.5) == pytest.approx(1 - student_t_cdf4(1.5))


def test_reversal_probability_is_fat_tailed_and_monotonic():
    normal = 0.5 * math.erfc(3 / math.sqrt(2))
    assert reversal_probability(3.0) > normal  # fatter than the normal tail
    assert reversal_probability(3.0, df=0) == pytest.approx(normal)
    values = [reversal_probability(z) for z in (0, 1, 2, 3, 4, 6)]
    assert values == sorted(values, reverse=True)
    assert reversal_probability(0) == pytest.approx(0.5)
    assert reversal_probability(math.inf) == 0.0


def test_resolution_mode_reads_the_rules():
    assert resolution_mode("resolves Up if the TWAP over the last 60 seconds ...") == "twap"
    assert resolution_mode("the Chainlink BTC/USD price at the end of the window is greater than or equal") == "titik"
    assert resolution_mode(None) == "titik"


def test_price_tape_fills_gaps_and_measures_volatility():
    tape = PriceTape()
    tape.add(100, 10.0)
    tape.add(103, 13.0)
    assert tape.series(100, 105) == [10.0, 10.0, 10.0, 13.0, 13.0]
    assert tape.observed(100, 105) == 2
    assert tape.at(102) == 10.0 and tape.at(150, max_back=5) is None
    for t in range(200, 260):
        tape.add(t, 1000.0 + (2.0 if t % 2 else 0.0))
    assert tape.vol(259, 50, 0.5) == pytest.approx(2.0)
    assert tape.vol(259, 50, 5.0) == 5.0  # the floor


def test_signal_point_mode():
    cfg = PolybidConfig()
    tape = PriceTape()
    for t in range(END - 100, END - 30):
        tape.add(t, 100_050.0)
    sig = make_signal(cfg, tape, END - 31, 100_050.0, "coinbase-ws", True, 100_000.0, 0.0, 0.0, 3.0,
                      START, END, "titik")
    assert sig.ok and sig.lead == "UP" and sig.margin == pytest.approx(50.0)
    assert sig.sd == pytest.approx(math.sqrt(0.5 ** 2 * 31 + 9))
    assert sig.z == pytest.approx(50 / sig.sd)
    tie = make_signal(cfg, tape, END - 31, 100_000.0, "x", True, 100_000.0, 0.0, 0.0, 3.0, START, END, "titik")
    assert tie.lead == "UP"  # "greater than or equal": Up wins ties
    assert not make_signal(cfg, tape, END - 31, None, "", False, 1.0, 0, 0, 1, START, END, "titik").ok
    assert make_signal(cfg, tape, END - 31, 1.0, "x", True, None, 0, 0, 1, START, END, "titik").reason == \
        "tanpa patokan"


def test_signal_twap_mode_averages_the_window():
    cfg = PolybidConfig()
    tape = PriceTape()
    for t in range(END - 200, END - 30):
        tape.add(t, 100_000.0 if t < END - 60 else 100_090.0)
    now = END - 30
    sig = make_signal(cfg, tape, now, 100_090.0, "x", True, 100_000.0, 0.0, 0.0, 3.0, START, END, "twap")
    assert sig.twap_total == 30 and sig.twap_seen == 30
    assert sig.projection == pytest.approx(100_090.0)
    # inside the window only the seconds still to come are uncertain: var = vol²·left³/(3W²)
    vol = tape.vol(now, cfg.vol_window_s, cfg.vol_floor)
    assert sig.vol == pytest.approx(vol)
    assert sig.sd == pytest.approx(math.sqrt(vol ** 2 * 30 ** 3 / (3 * 60 * 60) + 9))
    # before it: the path to the window's start, then a third of the window's variance
    early_vol = tape.vol(END - 120, cfg.vol_window_s, cfg.vol_floor)
    early = make_signal(cfg, tape, END - 120, 100_090.0, "x", True, 100_000.0, 0.0, 0.0, 0.0, START, END, "twap")
    assert early.sd == pytest.approx(early_vol * math.sqrt(60 + 20))


def test_momentum_against_the_leader():
    cfg = PolybidConfig()
    tape = PriceTape()
    for t in range(END - 60, END - 10):
        tape.add(t, 100_100.0)
    tape.add(END - 10, 100_080.0)
    sig = make_signal(cfg, tape, END - 10, 100_080.0, "x", True, 100_000.0, 0.0, 0.0, 3.0, START, END, "titik")
    assert sig.momentum == pytest.approx(20.0)


# --- books and placing ----------------------------------------------------------------------

def test_book_queue_and_post_only_cross():
    up, down = Book(), Book()
    up.replace([(0.99, 300.0)], [], 1, "ws")
    down.replace([], [(0.01, 450.0)], 1, "ws")
    assert level_queue(up, down, 0.99) == 450.0  # mirrors of one book: the larger view, not the sum
    assert not would_cross(up, down, 0.99)
    up.set_level("SELL", 0.99, 10, 2)
    assert would_cross(up, down, 0.99)
    up.set_level("SELL", 0.99, 0, 3)
    down.set_level("BUY", 0.01, 5, 3)
    assert would_cross(up, down, 0.99)


def test_places_in_the_bid_zone_only_when_safe():
    bot = ready_bot(now=END - 120)
    bot.tick(END - 120, 100_100.0, "coinbase-ws", True)
    assert bot.window["order"] is None and "90s terakhir" in bot.window["reason"]
    bot = ready_bot()
    bot.tick(END - 60, 100_100.0, "coinbase-ws", True)
    order = bot.window["order"]
    assert order and order["side"] == "UP" and order["token"] == UP and order["price"] == 0.99
    assert order["shares"] == 500 and order["queue_ahead"] == 1_000.0
    assert order["active_at"] == pytest.approx(END - 60 + 0.3)
    assert bot.free_cash() == pytest.approx(500 - 495)
    assert bot.state["stats"]["placed"] == 1
    assert bot.window["signal"]["lead"] == "UP"


@pytest.mark.parametrize("price,fresh,expect", [
    (100_010.0, True, "margin belum aman"),
    (100_100.0, False, "feed harga mati"),
])
def test_does_not_place_when_unsafe(price, fresh, expect):
    bot = ready_bot(price=price)
    bot.tick(END - 60, price, "coinbase-ws", fresh)
    assert bot.window["order"] is None and expect in bot.window["reason"]


def test_does_not_place_against_momentum_or_a_crossing_ask():
    bot = ready_bot(price=100_200.0)
    bot.tape.add(END - 63, 100_215.0)  # fell $15 in 3 seconds
    bot.tick(END - 60, 100_200.0, "coinbase-ws", True)
    assert bot.window["order"] is None and "momentum" in bot.window["reason"]
    bot = ready_bot(up_asks=[(0.99, 20.0)])
    bot.tick(END - 60, 100_100.0, "coinbase-ws", True)
    assert bot.window["order"] is None and "post-only" in bot.window["reason"]


def test_shares_are_limited_by_virtual_cash():
    bot = ready_bot(cfg=PolybidConfig(bankroll=100.0))
    bot.tick(END - 60, 100_100.0, "coinbase-ws", True)
    assert bot.window["order"]["shares"] == pytest.approx(101.01)


# --- fills ---------------------------------------------------------------------------------

def placed(**kw):
    bot = ready_bot(**kw)
    bot.tick(END - 60, 100_100.0, "coinbase-ws", True)
    return bot, bot.window["order"]


def test_fill_waits_for_the_queue_ahead():
    bot, order = placed()
    t = END - 59
    assert bot.on_trade(UP, 0.99, 600, "SELL", t, key="a", trade_ts=t) == 0.0
    assert order["queue_ahead"] == pytest.approx(400)
    assert bot.on_trade(UP, 0.99, 600, "SELL", t, key="b", trade_ts=t) == pytest.approx(200)
    assert order["filled"] == 200 and order["queue_ahead"] == 0
    assert bot.state["cash"] == pytest.approx(500 - 198)
    assert bot.on_trade(UP, 0.99, 900, "SELL", t, key="c", trade_ts=t) == pytest.approx(300)
    assert order["status"] == "terisi" and bot.window["filled"] == 500


def test_only_taker_sells_at_or_below_our_price_fill():
    bot, order = placed(up_bid99=0.0, up_bids=[(0.98, 10.0)], down_asks=[])
    t = END - 59
    assert bot.on_trade(UP, 0.99, 100, "BUY", t, key="buy", trade_ts=t) == 0.0  # a taker buying
    assert bot.on_trade(UP, 0.995, 100, "SELL", t, key="hi", trade_ts=t) == 0.0  # above our bid
    assert bot.on_trade(UP, 0.98, 1, "SELL", t, key="low", trade_ts=t) == pytest.approx(500)  # swept through us


def test_trades_before_the_order_reached_the_book_do_not_count():
    bot, order = placed(up_bid99=0.0, up_bids=[], down_asks=[])
    assert bot.on_trade(UP, 0.99, 100, "SELL", END - 59.9, key="early", trade_ts=END - 59.9) == 0.0
    assert bot.on_trade(UP, 0.99, 100, "SELL", END - 59, key="late", trade_ts=END - 59) == pytest.approx(100)


def test_mirror_trade_and_double_report_count_once():
    bot, order = placed(up_bid99=0.0, up_bids=[], down_asks=[])
    t = END - 59
    # a taker buying DOWN at 1¢ is matched with bids for UP at 99¢; the same match on the UP feed
    assert bot.on_trade(DOWN, 0.01, 50, "BUY", t, key="0xtx", trade_ts=t) == pytest.approx(50)
    assert bot.on_trade(UP, 0.99, 50, "SELL", t, key="0xtx", trade_ts=t) == 0.0
    assert bot.on_trade("other-token", 0.99, 50, "SELL", t, key="z", trade_ts=t) == 0.0
    assert order["filled"] == 50


def test_cancellations_ahead_move_us_up():
    bot, order = placed()
    bot.book(UP).set_level("BUY", 0.99, 300, END - 59)
    bot.book(DOWN).set_level("SELL", 0.01, 300, END - 59)
    bot.on_book_change(UP)
    assert order["queue_ahead"] == 300
    bot.book(UP).set_level("BUY", 0.99, 2_000, END - 58)  # newcomers join behind us
    bot.book(DOWN).set_level("SELL", 0.01, 2_000, END - 58)
    bot.on_book_change(UP)
    assert order["queue_ahead"] == 300


def test_safety_cancel_takes_latency_and_can_still_fill():
    bot, order = placed(up_bid99=0.0, up_bids=[], down_asks=[])
    t = END - 55
    bot.tape.add(t, 100_100.0)
    bot.tick(t, 100_002.0, "coinbase-ws", True)  # the lead nearly gone
    assert bot.window["decision"] == "membatalkan" and order["status"] == "terbuka"
    assert order["cancel_at"] == pytest.approx(t + 0.3)
    assert bot.state["stats"]["cancels"] == 1
    # a seller hits us while the cancel is on its way: that fill is real
    assert bot.on_trade(UP, 0.99, 40, "SELL", t + 0.1, key="x1", trade_ts=t + 0.1) == pytest.approx(40)
    bot.tick(t + 0.5, 100_002.0, "coinbase-ws", True)
    assert order["status"] == "batal" and bot.window["decision"] == "batal"
    assert bot.on_trade(UP, 0.99, 40, "SELL", t + 0.6, key="x2", trade_ts=t + 0.6) == 0.0
    assert bot.window["filled"] == 40


def test_does_not_switch_sides_after_a_fill():
    bot, order = placed(up_bid99=0.0, up_bids=[], down_asks=[])
    bot.on_trade(UP, 0.99, 100, "SELL", END - 59, key="f", trade_ts=END - 59)
    bot.tick(END - 50, 99_000.0, "coinbase-ws", True)  # DOWN leads now: cancel sent
    bot.tick(END - 49, 99_000.0, "coinbase-ws", True)  # cancel done
    assert order["status"] == "batal" and bot.window["reason"] == "pemimpin berganti"
    bot.tick(END - 48, 99_000.0, "coinbase-ws", True)
    assert bot.window["order"]["side"] == "UP" and "tidak pindah sisi" in bot.window["reason"]


# --- the end of a market ----------------------------------------------------------------------

def finished(fill=500.0, side_trade=(UP, 0.99, "SELL")):
    bot, order = placed(up_bid99=0.0, up_bids=[], down_asks=[])
    if fill:
        token, price, side = side_trade
        bot.on_trade(token, price, fill, side, END - 59, key="f", trade_ts=END - 59)
    bot.tick(END + 1, 100_100.0, "coinbase-ws", True)
    return bot


def test_win_pays_one_cent_per_share():
    bot = finished()
    assert bot.window is None and bot.state["unsettled"][0]["status"] == "menunggu hasil"
    assert bot.locked() == pytest.approx(495)
    w = bot.settle("m1", 1.0, END + 60)
    assert w["result"] == "menang" and w["pnl"] == pytest.approx(5.0)
    assert bot.state["cash"] == pytest.approx(505.0)
    stats = bot.state["stats"]
    assert stats["wins"] == 1 and stats["pnl_total"] == pytest.approx(5.0)
    assert stats["signals"] == 1 and stats["signal_reversals"] == 0
    assert bot.state["history"][-1]["result"] == "menang"


def test_reversal_loses_everything_and_is_counted():
    bot = finished()
    w = bot.settle("m1", 0.0, END + 60)
    assert w["result"] == "balik" and w["pnl"] == pytest.approx(-495.0)
    assert bot.state["cash"] == pytest.approx(5.0)
    assert bot.state["stats"]["losses"] == 1 and bot.state["stats"]["signal_reversals"] == 1
    s = summary(bot.state, bot.cfg, END + 60)
    assert s["filled"] == 1 and not s["proven"] and s["loss_wipes"] == pytest.approx(99)


def test_no_fill_and_expiry():
    bot = finished(fill=0.0)
    w = bot.settle("m1", 1.0, END + 60)
    assert w["result"] == "tanpa_fill" and bot.state["stats"]["no_fill"] == 1 and bot.state["cash"] == 500
    bot = finished(fill=100.0)
    assert bot.expired(END + 3600) == []
    w = bot.settle("m1", None, END + 25 * 3600, expired=True)
    assert w["result"] == "kedaluwarsa" and bot.state["cash"] == pytest.approx(500)


def test_restart_does_not_trust_an_unwatched_order():
    bot, order = placed()
    again = Polybid(bot.cfg, json.loads(json.dumps(bot.state)), now=END - 50)
    assert again.window["order"]["status"] == "batal"
    assert again.window["order"]["reason"] == "proses mulai ulang"


def test_wilson_interval():
    lo, hi = wilson_interval(8, 8)
    assert 0.6 < lo < 0.7 and hi == 1.0
    assert all(math.isnan(x) for x in wilson_interval(0, 0))


def test_config_validation():
    with pytest.raises(PolybidError):
        PolybidConfig(bid_price=1.0).validate()
    with pytest.raises(PolybidError):
        PolybidConfig(minutes=7).validate()
    assert PolybidConfig.from_dict({"shares": 100, "unknown": 1}).shares == 100


# --- markets from Gamma -----------------------------------------------------------------------

def gamma_market(start=START, outcomes=("Up", "Down"), meta=None, **extra):
    raw = {"id": "m1", "conditionId": "0xcond", "slug": f"btc-updown-5m-{start}",
           "question": "Bitcoin Up or Down - December 18, 6:25AM-6:30AM ET",
           "outcomes": json.dumps(list(outcomes)), "clobTokenIds": json.dumps([UP, DOWN]),
           "eventStartTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start)),
           "endDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start + 300)),
           "orderPriceMinTickSize": 0.01, "orderMinSize": 5, "closed": False, "acceptingOrders": True,
           "description": "This market will resolve to \"Up\" if the price ... is greater than or equal to ..."}
    if meta is not None:
        raw["eventMetadata"] = meta
    raw.update(extra)
    return raw


class GammaClient:
    def __init__(self, events=None, listing=None, status=404):
        self.events, self.listing, self.status, self.calls = events or {}, listing or [], status, []

    def get_json(self, url, params=None):
        self.calls.append((url, params))
        if "/events/slug/" in url:
            slug = url.rsplit("/", 1)[1]
            if slug in self.events:
                return self.events[slug]
            resp = requests.Response()
            resp.status_code = self.status
            raise requests.HTTPError(response=resp)
        if url.endswith("/markets/keyset") or url.endswith("/markets"):
            return {"data": self.listing, "next_cursor": None} if url.endswith("keyset") else self.listing
        raise AssertionError(url)


def test_parse_updown_maps_tokens_and_reference():
    rec, why = live.parse_updown(gamma_market(outcomes=("Down", "Up"), meta={"priceToBeat": 86_000.5}),
                                 None, 5)
    assert why == "ok" and rec["up_token"] == DOWN and rec["down_token"] == UP and rec["up_index"] == 1
    assert rec["start_ts"] == START and rec["end_ts"] == END and rec["ref"] == 86_000.5
    assert live.parse_updown(gamma_market(outcomes=("Yes", "No")), None, 5) == (None, "bukan_up_down")
    assert live.price_to_beat({"eventMetadata": json.dumps({"priceToBeat": "1.5"})}) == 1.5


def test_find_market_by_slug_then_listing():
    slug = f"btc-updown-5m-{START}"
    client = GammaClient(events={slug: {"slug": slug, "title": "Bitcoin Up or Down", "markets": [gamma_market()]}})
    rec = live.find_market(client, "btc", 5, START)
    assert rec["market_id"] == "m1" and "/events/slug/" + slug in client.calls[0][0]
    client = GammaClient(listing=[gamma_market(start=START + 300, id="other"), gamma_market()])
    rec = live.find_market(client, "btc", 5, START)
    assert rec and rec["market_id"] == "m1"
    assert live.find_market(GammaClient(), "btc", 5, START) is None


def test_payout_up_follows_outcome_order():
    raw = gamma_market(closed=True, outcomePrices=json.dumps(["1", "0"]), umaResolutionStatus="resolved")
    assert live.payout_up(raw) == 1.0
    raw = gamma_market(outcomes=("Down", "Up"), closed=True, outcomePrices=json.dumps(["1", "0"]),
                       umaResolutionStatus="resolved")
    assert live.payout_up(raw) == 0.0
    assert live.payout_up(gamma_market()) is None


# --- websocket messages ---------------------------------------------------------------------

def test_apply_clob_events():
    bot, order = placed(up_bid99=0.0, up_bids=[], down_asks=[])
    t = END - 59
    book = {"event_type": "book", "asset_id": UP, "bids": [{"price": "0.99", "size": "120"}],
            "asks": [{"price": "0.995", "size": "10"}]}
    assert live.apply_clob_event(bot, book, t) == "book"
    assert bot.book(UP).bid_size(0.99) == 120 and order["queue_ahead"] == 0  # we were first in line
    change = {"event_type": "price_change", "price_changes": [
        {"asset_id": DOWN, "price": "0.01", "size": "75", "side": "SELL"}]}
    live.apply_clob_event(bot, change, t)
    assert bot.book(DOWN).ask_size(0.01) == 75
    trade = {"event_type": "last_trade_price", "asset_id": UP, "price": "0.99", "size": "30", "side": "SELL",
             "timestamp": str(int(t * 1000)), "transaction_hash": "0xabc"}
    live.apply_clob_event(bot, trade, t)
    assert order["filled"] == 30
    hints = {}
    live.apply_clob_event(bot, {"event_type": "market_resolved", "market": "0xcond", "winning_asset_id": UP},
                          t, hints)
    assert hints == {"0xcond": UP}
    assert live.clob_events("PONG") == [] and len(live.clob_events(json.dumps([book, change]))) == 2


def test_price_parsers():
    msg = json.dumps({"topic": "crypto_prices_chainlink", "payload": {"symbol": "btc/usd", "timestamp": 1_766_000_000_000,
                                                                      "value": 86_123.45}})
    assert live.chainlink_value(msg, "btc/usd") == (1_766_000_000.0, 86_123.45)
    assert live.chainlink_value(msg, "eth/usd") is None
    # a snapshot listed newest first: the newest point wins, not the last one in the list
    snap = json.dumps({"topic": "crypto_prices_chainlink", "payload": {"symbol": "btc/usd", "data": [
        {"timestamp": 1_766_000_060_000, "value": 86_200.0}, {"timestamp": 1_766_000_000_000, "value": 85_000.0}]}})
    assert live.chainlink_value(snap, "btc/usd") == (1_766_000_060.0, 86_200.0)
    assert live.chainlink_fresh((1_766_000_060.0, 1.0), 1_766_000_070.0, 15) is True
    assert live.chainlink_fresh((1_766_000_000.0, 1.0), 1_766_000_070.0, 15) is False  # an old point is not live
    assert live.chainlink_fresh(None, 0.0, 15) is False
    sub = json.loads(live.chainlink_subscription("btc/usd"))
    assert sub["subscriptions"][0]["filters"] == '{"symbol":"btc/usd"}'
    assert live.coinbase_value(json.dumps({"type": "ticker", "price": "86000.1"})) == 86_000.1
    assert live.coinbase_value(json.dumps({"type": "subscriptions"})) is None
    assert live.parse_rest_price("kraken", {"result": {"XXBTZUSD": {"c": ["86001.0", "0.1"]}}}) == 86_001.0
    assert live.parse_rest_price("bitstamp", {"last": "86002"}) == 86_002.0
    assert live.parse_rest_price("coinbase", {"price": "86003"}) == 86_003.0


# --- the live runner against local servers ------------------------------------------------------

class Servers:
    """Local stand-ins for the CLOB market websocket and Coinbase's ticker."""

    def __init__(self, price: float, trade_after: float, clock=time.time):
        self.price, self.trade_after, self.clock = price, trade_after, clock
        self.subscriptions: list = []
        self.ready = threading.Event()
        self.stop = None

    async def clob(self, ws):
        sub = json.loads(await ws.recv())
        self.subscriptions.append(sub)
        await ws.send(json.dumps([
            {"event_type": "book", "asset_id": UP, "bids": [{"price": "0.99", "size": "100"}], "asks": []},
            {"event_type": "book", "asset_id": DOWN, "bids": [], "asks": [{"price": "0.01", "size": "100"}]},
        ]))
        opened = time.time()
        sent = False
        while True:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=0.2)
                if message == "PING":
                    await ws.send("PONG")
            except asyncio.TimeoutError:
                pass
            if not sent and time.time() - opened > self.trade_after:
                sent = True
                stamp = int(self.clock() * 1000)  # Polymarket's match time
                await ws.send(json.dumps({"event_type": "last_trade_price", "asset_id": DOWN, "price": "0.01",
                                          "size": "400", "side": "BUY", "timestamp": str(stamp),
                                          "transaction_hash": "0xfill"}))

    async def coinbase(self, ws):
        await ws.recv()
        while True:
            await ws.send(json.dumps({"type": "ticker", "price": str(self.price)}))
            await asyncio.sleep(0.1)

    def run(self):
        from websockets.asyncio.server import serve

        async def main():
            self.stop = asyncio.get_running_loop().create_future()
            async with serve(self.clob, "127.0.0.1", 0) as a, serve(self.coinbase, "127.0.0.1", 0) as b:
                self.urls = {"clob": f"ws://127.0.0.1:{a.sockets[0].getsockname()[1]}",
                             "coinbase": f"ws://127.0.0.1:{b.sockets[0].getsockname()[1]}"}
                self.loop = asyncio.get_running_loop()
                self.ready.set()
                await self.stop

        asyncio.run(main())

    def close(self):
        self.loop.call_soon_threadsafe(self.stop.set_result, None)


class NoNetwork:
    def __init__(self):
        self.headers = {}

    def get(self, *a, **k):
        raise requests.ConnectionError("tidak ada jaringan di tes")


def test_live_runner_places_and_fills_from_streamed_trades(tmp_path, monkeypatch):
    t0 = time.time()
    clock = lambda: END - 60 + (time.time() - t0)  # noqa: E731 - starts 60 s before the market ends
    servers = Servers(price=100_100.0, trade_after=1.5, clock=clock)
    thread = threading.Thread(target=servers.run, daemon=True)
    thread.start()
    assert servers.ready.wait(5)
    calls = []

    def fake_find(client, asset, minutes, start):
        calls.append(start)
        return market(ref=100_000.0) if start == START else None

    monkeypatch.setattr(live, "find_market", fake_find)
    monkeypatch.setattr(live, "fetch_book", lambda client, token: {"bids": [], "asks": []})
    monkeypatch.setattr(live.requests, "Session", NoNetwork)
    runner = live.LiveRunner(tmp_path, PolybidConfig(), clock=clock, chainlink=False, urls=servers.urls)

    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(4.0, stop.set)
        await runner.run(stop)

    try:
        asyncio.run(go())
    finally:
        servers.close()
    w = runner.bot.window
    assert START in calls and w and w["market_id"] == "m1" and w["ref_source"] == "resmi"
    assert servers.subscriptions[0]["assets_ids"] == [UP, DOWN] and servers.subscriptions[0]["type"] == "market"
    order = w["order"]
    assert order and order["side"] == "UP" and order["queue_start"] == 100
    assert w["filled"] == pytest.approx(300)  # 400 sold into 99¢: 100 ahead of us, 300 to us
    state = read_json(tmp_path / "polybid" / "state.json")
    view = read_json(tmp_path / "polybid" / "live.json")
    assert state["window"]["filled"] == pytest.approx(300)
    assert view["feeds"]["coinbase-ws"]["ok"] and view["price"]["source"] == "coinbase-ws"
    assert "TERISI" in (tmp_path / "polybid" / "polybid.log").read_text()


def test_settle_step_uses_official_result(tmp_path, monkeypatch):
    runner = live.LiveRunner(tmp_path, PolybidConfig(), clock=lambda: END + 60, chainlink=False)
    bot = finished()
    runner.bot = bot
    raw = gamma_market(closed=True, outcomePrices=json.dumps(["0", "1"]), umaResolutionStatus="resolved")
    monkeypatch.setattr(live, "fetch_markets_by_id", lambda client, ids: {"m1": raw})
    asyncio.run(runner.step_settle(None))
    assert bot.state["history"][-1]["result"] == "balik"
    rows = (tmp_path / "polybid" / "riwayat.csv").read_text().splitlines()
    assert rows[0].startswith("mulai_wib,") and ",balik,DOWN," in rows[1]


def test_serve_writes_problem_for_the_dashboard(tmp_path):
    folder = tmp_path / "polybid"
    folder.mkdir()
    (folder / "state.json").write_text(json.dumps({"version": 99}))
    assert live.serve(tmp_path, wait_on_error=0) == 1
    assert "versi lain" in read_json(folder / "galat.json")["error"]
    view = live.load_view(tmp_path)
    assert view["problem"] and not view["alive"]


def test_reset_keeps_settings_and_refuses_while_running(tmp_path):
    live.save_config(tmp_path, PolybidConfig(shares=100))
    (tmp_path / "polybid" / "state.json").write_text("{}")
    with RunLock(tmp_path / "polybid" / "polybid.lock", "jalan"):
        with pytest.raises(Exception, match="masih berjalan"):
            live.reset(tmp_path)
    moved = live.reset(tmp_path, stamp="x")
    assert moved.name == "polybid.lama-x" and (moved / "state.json").exists()
    assert live.load_config(tmp_path).shares == 100 and not (tmp_path / "polybid" / "state.json").exists()


def test_check_live_reports_each_source(monkeypatch):
    servers = Servers(price=86_000.0, trade_after=0.1)
    thread = threading.Thread(target=servers.run, daemon=True)
    thread.start()
    assert servers.ready.wait(5)
    slug = f"btc-updown-5m-{START}"
    old = f"btc-updown-5m-{START - 600}"
    client = GammaClient(events={
        slug: {"slug": slug, "title": "Bitcoin Up or Down", "markets": [gamma_market()]},
        old: {"slug": old, "markets": [gamma_market(start=START - 600, id="m0")]},
    })
    client_get = client.get_json

    def get_json(url, params=None):
        if url.endswith("/book"):
            return {"bids": [{"price": "0.5", "size": "10"}], "asks": [{"price": "0.51", "size": "10"}]}
        if url.endswith("/trades"):
            return [{"side": "BUY", "price": 0.5, "size": 3, "asset": UP}]
        return client_get(url, params)

    client.get_json = get_json
    monkeypatch.setattr(live, "fetch_markets_by_id", lambda c, ids: {"m0": gamma_market(
        start=START - 600, id="m0", closed=True, outcomePrices=json.dumps(["1", "0"]), umaResolutionStatus="resolved")})
    monkeypatch.setattr(live.requests, "get", NoNetwork().get)
    monkeypatch.setattr(live.requests, "Session", NoNetwork)
    got = []
    try:
        checks = live.check_live(PolybidConfig(), client=client, on_check=got.append, clock=lambda: START + 30,
                                 urls={**servers.urls, "rtds": servers.urls["coinbase"]}, listen=1.0,
                                 chainlink_wait=1.0)
    finally:
        servers.close()
    by_name = {c.name: c for c in checks}
    assert got == checks
    assert by_name["Pasar sekarang (Gamma)"].state == "lulus"
    assert by_name["Order book (CLOB REST)"].state == "lulus"
    assert by_name["Websocket CLOB (book + transaksi)"].state == "lulus"
    assert "book 2" in by_name["Websocket CLOB (book + transaksi)"].detail
    assert "last_trade_price 1" in by_name["Websocket CLOB (book + transaksi)"].detail
    assert by_name["Harga Coinbase (websocket)"].state == "lulus"
    assert by_name["Harga kraken (REST)"].state == "peringatan"
    assert by_name["Sumber harga"].state == "lulus"
    assert by_name["Stream Chainlink Polymarket"].state == "peringatan"
    assert by_name["Hasil pasar sebelumnya"].state == "lulus" and "UP menang" in by_name["Hasil pasar sebelumnya"].detail


# --- the 24-hour service ---------------------------------------------------------------------

def test_unit_file(tmp_path):
    text = service.unit_text(service.POLYBID, tmp_path / "50%", python="/opt/venv/bin/python",
                             repo=Path("/root/Airdrop"))
    assert 'ExecStart="/opt/venv/bin/python" -m probbot polybid jalan' in text
    assert f'Environment="PROBBOT_HOME={tmp_path}/50%%"' in text
    assert "Restart=always" in text and "WantedBy=multi-user.target" in text


def test_fallback_process_starts_and_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "use_systemd", lambda: False)
    monkeypatch.setattr(service, "systemd_available", lambda: False)
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # a dead port: the engine reaches nothing outside
    how = service.start(service.POLYBID, tmp_path)
    assert "latar belakang" in how
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not (tmp_path / "polybid" / "live.json").exists():
            time.sleep(0.2)
        assert (tmp_path / "polybid" / "live.json").exists(), (tmp_path / "polybid" / "layanan.log").read_text()
        assert service.active(service.POLYBID, tmp_path)
        assert live.load_view(tmp_path)["alive"]
        assert service.start(service.POLYBID, tmp_path).startswith("sudah jalan")
    finally:
        assert service.stop(service.POLYBID, tmp_path, wait=20)
    assert not service.active(service.POLYBID, tmp_path)
    assert "polybid berhenti" in (tmp_path / "polybid" / "polybid.log").read_text()


# --- the dashboard -------------------------------------------------------------------------

def sample_view():
    bot, order = placed()
    bot.on_trade(UP, 0.99, 1_200, "SELL", END - 59, key="f", trade_ts=END - 59)
    old = finished()
    old.settle("m1", 1.0, END + 60)
    bot.state["history"] = old.state["history"]
    bot.state["stats"] = old.state["stats"]
    sig = Signal(True, price=100_100.0, source="coinbase-ws", ref=100_000.0, projection=100_100.0, margin=100.0,
                 margin_bp=10.0, sd=5.0, z=20.0, lead="UP", p_rev=0.0001, momentum=1.0, vol=0.6)
    from dataclasses import asdict
    live_view = {"pid": 1, "heartbeat": END - 50, "price": {"value": 100_100.0, "source": "coinbase-ws", "fresh": True},
                 "signal": asdict(sig), "books": {"up": {"bid": 0.99, "ask": None, "wall": 1000, "source": "ws"},
                                                  "down": {"bid": None, "ask": 0.01, "wall": 0, "source": "ws"}},
                 "feeds": {k: {"label": k, "ok": k != "kraken"} for k in ("coinbase-ws", "coinbase", "kraken", "clob")},
                 "cash": {"free": bot.free_cash(), "locked": bot.locked(), "equity": bot.equity()},
                 "basis": {"mean": -12.3, "sd": 2.0, "n": 7}}
    return {"state": bot.state, "live": live_view, "alive": True, "stale": False, "now": END - 50,
            "config": bot.cfg, "problem": None}


@pytest.mark.parametrize("width", [40, 46, 62])
def test_dashboard_fits_the_phone(width):
    view = sample_view()
    out = io.StringIO()
    console = Console(file=out, width=width, height=200, color_system="truecolor", force_terminal=True)
    console.print(pui.render(view, console, now=END - 50))  # colours render without errors
    plain = io.StringIO()
    Console(file=plain, width=width, height=200, color_system=None).print(pui.render(view, console, now=END - 50))
    lines = plain.getvalue().splitlines()
    assert all(len(line) <= width for line in lines)
    joined = plain.getvalue()
    for word in ("POLYBID", "PAPER", "LIVE", "BID TERPASANG", "Peluang balik", "ORDER BOOK", "STATISTIK", "RIWAYAT",
                 "Order:", "TERPASANG", "harga dari coinbase-ws", "Menang (CI 95%)", "fee 0%"):
        assert word in joined, word


def test_dashboard_drops_low_panels_on_short_screens():
    view = sample_view()
    plain = io.StringIO()
    console = Console(file=plain, width=46, height=30, color_system=None)
    console.print(pui.render(view, console, now=END - 50))
    joined = plain.getvalue()
    assert "POLYBID" in joined and "KEPUTUSAN" in joined and "UANG VIRTUAL" in joined
    assert "RIWAYAT" not in joined


def test_dashboard_when_never_started_and_menu_line(tmp_path):
    view = live.load_view(tmp_path)
    plain = io.StringIO()
    console = Console(file=plain, width=40, height=40, color_system=None)
    console.print(pui.render(view, console))
    assert "Belum pernah dijalankan" in plain.getvalue()
    assert "belum dinyalakan" in pui.brief(view).plain
    assert "jalan" in pui.brief(sample_view()).plain


# --- the commands ----------------------------------------------------------------------------

def run_cli(argv, base):
    from probbot import __main__ as cli

    out = io.StringIO()
    console = Console(file=out, width=60, color_system=None)
    args = cli.build_parser().parse_args(argv)
    code = args.func(args, console, base)
    return code, out.getvalue()


def test_cli_status_and_log_before_first_start(tmp_path):
    code, out = run_cli(["polybid", "status"], tmp_path)
    assert code == 0 and "Belum pernah dijalankan" in out
    code, out = run_cli(["polybid", "log"], tmp_path)
    assert "kosong" in out


def test_cli_on_saves_settings_and_refuses_changes_without_reset(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(service, "start", lambda svc, base: started.append(base) or "systemd")
    code, out = run_cli(["polybid", "on", "--harga", "98", "--share", "100", "--modal", "200"], tmp_path)
    assert code == 0 and started and "menyala" in out
    cfg = live.load_config(tmp_path)
    assert (cfg.bid_price, cfg.shares, cfg.bankroll) == (0.98, 100, 200)
    bot = Polybid(cfg, now=START)
    (tmp_path / "polybid" / "state.json").write_text(json.dumps(bot.state))
    code, out = run_cli(["polybid", "on", "--share", "50"], tmp_path)
    assert code == 1 and "reset" in out and len(started) == 1
    code, out = run_cli(["polybid", "on"], tmp_path)
    assert code == 0 and len(started) == 2


def test_cli_reset_with_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "active", lambda svc, base: False)
    live.save_config(tmp_path, PolybidConfig())
    (tmp_path / "polybid" / "state.json").write_text("{}")
    code, out = run_cli(["polybid", "reset", "--ya"], tmp_path)
    assert code == 0 and "polybid.lama-" in out.replace("\n", "")


def test_no_order_sending_code():
    """Polybid only reads: no signing, no keys, no order endpoint."""
    root = Path(__file__).resolve().parents[1] / "probbot"
    text = "".join(p.read_text() for p in root.glob("polybid*.py"))
    for word in ("private_key", "post_order", "/order", "create_order", "eth_account", "sign("):
        assert word not in text, word
