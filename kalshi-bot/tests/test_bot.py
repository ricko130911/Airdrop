import math
import random

import pytest

from kbot import strategy as st
from kbot.config import Config
from kbot.engine import Engine
from kbot.feed import Feed
from kbot.kalshi import Book, Kalshi, KalshiError, Market, fee
from kbot.learner import Learner, features
from kbot.model import eff_seconds, fair_prob, sigmoid
from kbot.store import Store
from kbot.ui import render

T0 = 1_790_000_000 // 900 * 900


def test_effective_variance_matches_simulation():
    rng = random.Random(1)
    for left in (120, 30):
        ends = []
        for _ in range(4000):
            x, path = 0.0, []
            for _ in range(left):
                x += rng.gauss(0, 1)
                path.append(x)
            ends.append(sum(path[-60:]) / 60)
        var = sum(e * e for e in ends) / len(ends)
        assert var == pytest.approx(eff_seconds(left), rel=0.1)


def test_fair_prob():
    assert fair_prob(100, 100, 1e-4, 600) == pytest.approx(0.5)
    assert fair_prob(101, 100, 1e-4, 600) > 0.99
    # 1 detik tersisa: rata-rata berjalan yang menentukan, bukan harga akhir.
    assert fair_prob(101, 100, 1e-5, 1, avg_so_far=99) < 0.01


def test_fee():
    assert fee(0.5, 100) == pytest.approx(1.75)
    assert fee(0.5, 1) == pytest.approx(0.0175)
    assert fee(0.33, 1) == pytest.approx(0.0155)  # 0.015477 dibulatkan naik


def test_book_flips_bids_into_asks():
    b = Book.parse({"orderbook_fp": {
        "yes_dollars": [["0.4000", "5"], ["0.4400", "7"]],
        "no_dollars": [["0.5000", "9"], ["0.5500", "3"]]}})
    assert b.yes_asks[0] == (0.45, 3) and b.no_asks[0] == (0.56, 7)
    assert b.mid == pytest.approx(0.445)
    assert b.spread == pytest.approx(0.01)


def test_learner_starts_at_market_and_learns_only_real_bias():
    x = features(0.4, 0.6, 0, 600)
    assert Learner().predict(x)[0] == pytest.approx(0.4)
    rng = random.Random(3)
    model_right, market_right = Learner(), Learner()
    for _ in range(3000):
        z = rng.gauss(0, 1)
        mk, md = sigmoid(z), sigmoid(z + rng.gauss(0, 0.6))
        f = features(mk, md, 0, 450)
        model_right.learn_market([f], rng.random() < md)
        market_right.learn_market([f], rng.random() < mk)
    x = features(0.4, 0.6, 0, 450)
    assert model_right.predict(x)[0] > 0.53
    assert market_right.predict(x)[0] == pytest.approx(0.4, abs=0.04)


def test_decide_sides_limits_and_no_edge():
    cfg = Config()
    b = Book([(0.50, 1000)], [(0.51, 1000)])
    assert st.decide(b, 0.505, 0, cfg, 0.07, 1000) is None
    up = st.decide(b, 0.65, 0, cfg, 0.07, 1000)
    down = st.decide(b, 0.35, 0, cfg, 0.07, 1000)
    assert (up.side, down.side) == ("yes", "no")
    assert up.count * up.avg + fee(up.avg, up.count) <= 10
    assert st.decide(b, 0.65, 1.0, cfg, 0.07, 1000) is None  # terlalu ragu


def test_gate():
    cfg = Config()
    good = [0.5, -0.3] * 60
    assert not st.gate(good[:50], cfg)[0]
    assert st.gate(good, cfg)[0]
    assert not st.gate([0.5, -0.5] * 100, cfg)[0]
    assert not st.gate([0.5] * 500 + [-0.3] * 100, cfg)[0]


def test_feed_basis_and_staleness():
    f = Feed()
    for i in range(200):
        f.add(100.0, T0 + i)
    now = T0 + 199
    assert f.spot(now) is None
    f.update_basis([(T0 + i, 103.0) for i in range(150, 199)], now)
    assert f.spot(now) == pytest.approx(103)
    assert f.avg_since(now - 30, now) == pytest.approx(103)
    assert f.spot(now + 30) is None


class FakeApi:
    def __init__(self):
        self.result, self.status, self.orders = "", "active", []
        self.mode, self.pos = "fill", 0.0

    def mk(self):
        return Market("T", "E", T0, T0 + 900, 100.0, self.status,
                      self.result, 2)

    def markets(self, *a, **k):
        return [self.mk()], ""

    def market(self, t):
        return self.mk()

    def book(self, t):
        return Book([(0.50, 1000)], [(0.51, 1000)])

    def brti_avg(self, e):
        return []

    def fee_rate(self, s):
        return 0.07

    def balance(self, i):
        return 1000.0

    def position(self, t):
        return self.pos

    def buy(self, ticker, side, count, price, cid):
        self.orders.append((side, count, price))
        if self.mode == "timeout":
            raise ConnectionError("timeout")
        if self.mode == "reject":
            raise KalshiError(400, "x")
        return count, price, fee(price, count)


class FakeFeed(Feed):
    price = 100.5

    def candles(self):
        r = random.Random(5)
        return [(T0 - 60 * (300 - i), 100 * math.exp(r.gauss(0, 5e-4)))
                for i in range(299)]

    def poll(self, now=None):
        self.add(self.price, now)

    def update_basis(self, series, now=None):
        self.basis_ok, self.basis_ts = True, now


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr("kbot.engine.time.sleep", lambda s: None)
    # Pembelajar yang percaya model, supaya ada sinyal.
    seed = Learner().state()
    seed["w"] = [1.0, 0.8, 0, 0, 0]
    seed["P"] = [[0.0] * 5 for _ in range(5)]

    def f(**kw):
        cfg = Config(data_dir=str(tmp_path), **kw)
        e = Engine(cfg, FakeApi(), FakeFeed(), Store(tmp_path / "a.db"), seed)
        e.start()
        return e
    return f


def play(e, start=T0 + 100, n=30):
    for i in range(n):
        e.tick(start + 2 * i)


def prove(e):
    for i in range(120):
        e.db.q("INSERT INTO signals VALUES(?,?,?,?,?,?)", f"old{i}", i, "yes",
               0.5, 0.6, 0.5 if i % 2 else -0.3)


def test_paper_full_cycle(make):
    e = make()
    play(e)
    ts = e.db.q("SELECT * FROM trades")
    assert len(ts) == 1 and ts[0]["mode"] == "paper" and ts[0]["side"] == "yes"
    assert e.api.orders == []
    e.api.result, e.api.status = "yes", "finalized"
    e.tick(T0 + 920)
    assert e.db.total("paper") > 0
    assert e.db.pending(T0 + 2000) == []
    assert e.learner.n == 1 and e.db.get("learner")["n"] == 1
    assert len(e.db.returns()) == 1
    assert max(map(len, render(e.cfg, e.db, T0 + 921).split("\n"))) <= 46


def live(make, **kw):
    return make(mode="live", key_id="k", key_path="p", **kw)


def test_live_needs_gate(make):
    e = live(make)
    play(e)
    assert e.api.orders == []


def test_live_one_order_per_market(make):
    e = live(make)
    prove(e)
    play(e)
    assert len(e.api.orders) == 1
    r = e.db.q("SELECT * FROM trades WHERE mode='live'")
    assert len(r) == 1 and r[0]["status"] == "filled"


@pytest.mark.parametrize("pos,status,count", [(7.0, "filled", 7), (0, "empty", 0)])
def test_live_timeout_is_reconciled_not_resent(make, pos, status, count):
    e = live(make)
    prove(e)
    e.api.mode, e.api.pos = "timeout", pos
    play(e)
    assert len(e.api.orders) == 1
    r = e.db.q("SELECT * FROM trades WHERE mode='live'")[0]
    assert (r["status"], r["count"]) == (status, count)


def test_live_rejected(make):
    e = live(make)
    prove(e)
    e.api.mode = "reject"
    play(e)
    assert len(e.api.orders) == 1
    assert e.db.open_risk("live") == 0


def test_daily_loss_blocks_live(make):
    e = live(make)
    prove(e)
    e.db.q("INSERT INTO trades VALUES('x','old',?,'live','yes',60,0.5,0,0.6,"
           "'filled',-30)", T0 + 1)
    play(e)
    assert e.api.orders == []


def test_order_payload(monkeypatch):
    k, sent = Kalshi(), {}

    def call(method, path, params=None, body=None, auth=False, tries=3):
        sent.update(body, path=path, tries=tries)
        return {"fill_count": "3.00", "average_fill_price": "0.4000",
                "average_fee_paid": "0.0168"}
    monkeypatch.setattr(k, "_call", call)
    n, price, fees = k.buy("T", "no", 3, 0.61, "id")
    # Beli NO @0.61 = jual YES @0.39; terisi di YES 0.40 = NO 0.60.
    assert sent["side"] == "ask" and sent["price"] == "0.3900"
    assert sent["tries"] == 1 and sent["time_in_force"] == "immediate_or_cancel"
    assert (n, round(price, 4), round(fees, 4)) == (3, 0.6, 0.0504)
