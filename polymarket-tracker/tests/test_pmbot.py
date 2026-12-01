import math

import numpy as np
import pytest

from pmbot.backtest import run as run_backtest
from pmbot.live import LiveBot
from pmbot.model import Dataset, LeadModel, SpotSeries, State, train, wilson_lower
from pmbot.strategy import (RiskConfig, RiskManager, Signal, StrategyConfig, evaluate, fee_per_share,
                            plan_order)
from pmtracker.store import Store

START = 1_796_095_200


def confident_model(p=0.999, markets=100, basis=0.0):
    """A model that says p for every z, with bins wide enough to be used."""
    logit = math.log(p / (1 - p))
    return LeadModel([logit, 0.0], [], [{"lo": 0.0, "hi": 1.0000001, "markets": markets, "lower": p}],
                     {"basis": basis})


def test_spot_series_sigma_and_fill():
    rng = np.random.default_rng(1)
    closes = 100 * np.exp(np.cumsum(rng.normal(0, 1e-4, 1000)))
    prices = {1000 + i: (c, c) for i, c in enumerate(closes) if i != 500}  # one missing second
    s = SpotSeries(prices)
    assert s.close_at(1500) == pytest.approx(closes[499])  # forward filled
    assert s.open_at(1500) is None and s.open_at(1501) == pytest.approx(closes[501])
    r = np.diff(np.log(np.r_[closes[:500], closes[499], closes[501:]]))
    assert s.sigma(1999) == pytest.approx(r[-300:].std(), rel=1e-6)
    assert s.sigma(1100) is None  # not enough history


def test_state_and_basis():
    st = State(ref=100.0, spot=100.1, sigma=1e-4, seconds_left=4)
    assert st.lead == "Up" and st.move_bps == pytest.approx(9.995, rel=1e-3)
    assert st.z(0.0) > st.z(2e-4)  # basis noise lowers confidence near the end


def test_train_recovers_logistic_and_is_conservative():
    rng = np.random.default_rng(0)
    n_markets, per = 600, 40
    move = rng.uniform(0, 3e-3, n_markets * per)
    sigma = np.full_like(move, 1e-4)
    left = rng.uniform(1, 300, len(move))
    z = move / np.sqrt(sigma ** 2 * left)
    y = (rng.random(len(z)) < 1 / (1 + np.exp(-(0.2 + 1.5 * z)))).astype(float)
    ds = Dataset(move, sigma, left, y, np.repeat(np.arange(n_markets), per))
    model = train(ds, n_boot=20)
    assert model.coef[1] == pytest.approx(1.5, abs=0.15)
    assert model.meta["basis_bps"] == 0
    for zz in (0.5, 2.0, 4.0):
        assert model.p_low(zz) <= model.p(zz)
    model.bins = [dict(b, markets=5) for b in model.bins]
    assert model.p_low(4.0) == 0.0  # thin history -> never trade


def test_wilson_lower():
    assert wilson_lower(0.99, 1000) == pytest.approx(0.9827, abs=1e-3)
    assert wilson_lower(1.0, 0) == 0.0


def test_evaluate_filters():
    cfg = StrategyConfig()
    model = confident_model()
    sig, _ = evaluate(State(100, 100.1, 1e-4, 30), model, cfg)
    assert sig and sig.side == "Up"
    assert evaluate(State(100, 100.1, 1e-4, 200), model, cfg)[0] is None  # too early
    assert evaluate(State(100, 100.01, 1e-4, 30), model, cfg)[0] is None  # 1bp < min move
    assert evaluate(State(100, 99.9, 1e-4, 30), model, cfg)[0].side == "Down"
    assert evaluate(State(100, 100.1, 1e-4, 30), confident_model(0.8), cfg)[0] is None  # no room above min price


def test_plan_order_walks_book_until_edge_runs_out():
    cfg = StrategyConfig(min_edge=0.004, max_stake_per_order=1000, max_stake_per_market=1000, kelly_fraction=1)
    sig = Signal("Up", 0.995, 0.99, 5.0, 10.0, 20.0)
    asks = [(0.99, 100), (0.97, 40), (0.98, 60)]
    plan, _ = plan_order(sig, asks, bankroll=10_000, spent_in_market=0, cfg=cfg)
    # 0.97 and 0.98 clear 0.4c edge after fee, 0.99 does not; half of displayed size each
    assert plan.limit_price == 0.98
    assert plan.shares == pytest.approx(20 + 30)
    assert plan.fee == pytest.approx(20 * fee_per_share(0.97, cfg) + 30 * fee_per_share(0.98, cfg))
    assert plan.edge >= cfg.min_edge
    assert plan_order(sig, [(0.99, 100)], 10_000, 0, cfg)[0] is None


def test_plan_order_respects_caps_and_minimum():
    cfg = StrategyConfig(max_stake_per_order=50, max_stake_per_market=60, kelly_fraction=1)
    sig = Signal("Down", 0.999, 0.995, 5.0, 10.0, 20.0)
    plan, _ = plan_order(sig, [(0.95, 1000)], 10_000, 0, cfg)
    assert plan.cost + plan.fee == pytest.approx(50)
    plan, _ = plan_order(sig, [(0.95, 1000)], 10_000, 55, cfg)
    assert plan.cost + plan.fee == pytest.approx(5) or plan is None
    assert plan_order(sig, [(0.95, 6)], 10_000, 0, cfg)[0] is None  # 3 shares < 5 minimum


def test_risk_manager():
    rm = RiskManager(RiskConfig(bankroll=100, daily_loss_limit=10, max_consecutive_losses=2, pause_sec=60))
    assert rm.can_trade(0, 5)[0]
    rm.opened(5)
    rm.settled(10, 5, -5)
    rm.opened(5)
    rm.settled(20, 5, -5)
    assert rm.equity == 90
    assert not rm.can_trade(30)[0]  # paused after 2 losses / daily limit
    assert not rm.can_trade(100)[0]  # pause over but daily limit hit
    assert rm.can_trade(86_400 + 100)[0]  # new day


def flat_then_up_spot(start, up_from=200, bps=10):
    prices = {}
    for t in range(start - 400, start + 301):
        c = 100.0 * (1 + (bps / 1e4 if t >= start + up_from else 0)) * (1 + 1e-5 * ((t % 2) - 0.5))
        prices[t] = (c, c)
    prices[start] = (100.0, 100.0)
    return prices


def test_backtest_trades_and_settles():
    market = {"slug": f"btc-updown-5m-{START}", "start": START, "window": 300, "winner": "Up", "condition_id": "c"}
    trades = [(START + 250, "Up", "BUY", 0.95, 200.0), (START + 260, "Down", "SELL", 0.04, 200.0)]
    res = run_backtest([market], lambda cid: trades, SpotSeries(flat_then_up_spot(START)),
                       confident_model(), StrategyConfig(), RiskConfig())
    assert res.markets_traded == 1 and all(f.side == "Up" for f in res.fills)
    assert {round(f.avg_price, 2) for f in res.fills} <= {0.96, 0.97}  # trade price + 1c slippage
    assert res.pnl > 0 and res.equity[-1] == pytest.approx(1000 + res.pnl)


class FakeSpot:
    def __init__(self, prices):
        self.prices = prices

    def refresh(self):
        pass

    @property
    def newest(self):
        return max(self.prices)


class FakeClob:
    def asks(self, token):
        return [(0.95, 500.0)]


class FakeGamma:
    closed = False

    def market_by_slug(self, slug):
        return {"conditionId": "c", "clobTokenIds": '["up", "down"]', "outcomes": '["Up", "Down"]',
                "outcomePrices": '["1", "0"]' if self.closed else '["0.9", "0.1"]', "closed": self.closed}


def test_live_bot_buys_then_settles():
    store = Store(":memory:")
    now = [START + 250.5]
    gamma = FakeGamma()
    bot = LiveBot(store, confident_model(), StrategyConfig(), RiskConfig(), api=gamma,
                  spot=FakeSpot(flat_then_up_spot(START)), clob=FakeClob(), clock=lambda: now[0])
    assert bot.tick() == "beli"
    fills = store.db.execute("SELECT * FROM bot_fills").fetchall()
    assert len(fills) == 1 and fills[0]["side"] == "Up"
    assert bot.tick() == "cooldown"
    now[0] = START + 330
    gamma.closed = True
    bot.settle_due(now[0])
    s = store.db.execute("SELECT * FROM bot_settlements").fetchone()
    assert s["winner"] == "Up" and s["pnl"] > 0
    assert bot.risk.equity == pytest.approx(1000 + s["pnl"])
    # restart restores equity from the journal
    bot2 = LiveBot(store, confident_model(), StrategyConfig(), RiskConfig(), api=gamma,
                   spot=FakeSpot({}), clob=FakeClob(), clock=lambda: now[0])
    assert bot2.risk.equity == pytest.approx(bot.risk.equity) and not bot2.positions


def test_heartbeat_export_and_restore(tmp_path):
    from pmbot.report import export, restore, snapshot

    store = Store(":memory:")
    now = [START + 250.5]
    gamma = FakeGamma()
    bot = LiveBot(store, confident_model(), StrategyConfig(), RiskConfig(), api=gamma,
                  spot=FakeSpot(flat_then_up_spot(START)), clob=FakeClob(), clock=lambda: now[0])
    bot.tick()
    now[0] = START + 330
    gamma.closed = True
    bot.settle_due(now[0])
    hb = store.db.execute("SELECT * FROM bot_status").fetchone()
    assert hb["slug"] == f"btc-updown-5m-{START}" and hb["reason"] == "beli"

    assert snapshot(store, now=START + 260)["status"][0]["state"] == "HIDUP"
    snap = snapshot(store, now=now[0])
    assert snap["status"][0]["state"] == "MATI"  # last heartbeat is 80s old
    assert snap["summary"][0]["markets_settled"] == 1 and snap["summary"][0]["orders"] == 1
    export(store, tmp_path)

    fresh = Store(":memory:")
    assert restore(fresh, tmp_path) == (1, 1)
    assert restore(fresh, tmp_path) == (0, 0)  # never overwrites a journal that has data
    again = snapshot(fresh, now=now[0])
    assert again["summary"][0]["equity"] == snap["summary"][0]["equity"]
    assert again["markets"][0]["pnl"] == snap["markets"][0]["pnl"]


def test_web_server_token_and_quiet_errors(tmp_path, capsys):
    import json
    import socket
    import struct
    import threading
    import time
    import urllib.error
    import urllib.request

    from pmbot.web import make_server

    db = str(tmp_path / "paper.db")
    Store(db).close()
    server = make_server(db, "127.0.0.1", 0, token="rahasia")
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        body = json.load(opener.open(f"http://127.0.0.1:{port}/api/data?token=rahasia", timeout=5))
        assert body["summary"][0]["equity"] == 1000.0
        for bad in ("salah", "%C3%A9"):  # wrong token, non-ASCII token
            try:
                opener.open(f"http://127.0.0.1:{port}/?token={bad}", timeout=5)
                raise AssertionError("expected 403")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403
        # a client that connects and resets must not print a traceback
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(b"GET /api/data?token=rahasia HTTP/1.1\r\nHost: x\r\n")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        s.close()
        time.sleep(0.3)
    finally:
        server.shutdown()
        server.server_close()
    assert "Traceback" not in capsys.readouterr().err


def test_price_to_beat_and_live_panel(tmp_path):
    import json
    import threading
    import urllib.request

    from pmbot.ptb import PriceToBeat, mean_close
    from pmbot.web import make_server

    def binance(url):  # every past window: Binance averages exactly 100 before its start
        start = int(url.split("startTime=")[1].split("&")[0]) // 1000
        return [[(start + i) * 1000, "100", "0", "0", "100"] for i in range(60)]

    class Events:
        def event_by_slug(self, slug):
            return {"eventMetadata": {"priceToBeat": 40.0}}  # official = Binance - 60

    ptb = PriceToBeat(Events(), binance, "BTCUSDT")
    ptb.refresh(START + 7200, max_fetch=5)
    assert ptb.offset() == -60 and len(ptb.samples) == 5
    assert ptb.latest()[1:] == (40.0, 40.0)

    class Books(FakeClob):
        def top(self, token):
            return (0.94, 0.95) if token == "up" else (0.05, 0.06)

    db = str(tmp_path / "paper.db")
    store = Store(db)
    prices = flat_then_up_spot(START)
    bot = LiveBot(store, confident_model(), StrategyConfig(), RiskConfig(), api=FakeGamma(),
                  spot=FakeSpot(prices), clob=Books(), clock=lambda: START + 250.5, quotes_every=1, ptb=ptb)
    bot.tick()
    live = json.loads(store.db.execute("SELECT data FROM bot_live").fetchone()[0])
    assert live["price_to_beat"] == pytest.approx(mean_close(prices, START - 60, START) - 60)
    assert live["lead"] == "Up" and live["diff"] > 0
    assert live["settle_average"] == pytest.approx(mean_close(prices, START + 240, START + 250, 1) - 60)
    assert (live["up_ask"], live["down_bid"]) == (0.95, 0.05)

    server = make_server(db, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        got = json.load(opener.open(f"http://127.0.0.1:{server.server_address[1]}/api/live", timeout=5))
        assert got["slug"] == live["slug"] and got["up_ask"] == 0.95
    finally:
        server.shutdown()
        server.server_close()
