import json
import math
import random

import pytest
import requests

from kbot import strategy as st, ui
from kbot.config import Config
from kbot.engine import Engine
from kbot.feed import Asset, unroll
from kbot.kalshi import Book, Kalshi, KalshiError, Market, fee
from kbot.learner import Learner, features
from kbot.model import eff_seconds, fair_prob, sigmoid
from kbot.store import Store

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
    good = [0.5, -0.3] * 100
    assert not st.gate(good[:50], cfg)[0]
    assert st.gate(good, cfg)[0]
    assert not st.gate([0.5, -0.5] * 100, cfg)[0]
    assert not st.gate([0.5] * 500 + [-0.3] * 100, cfg)[0]


def path(n, sigma=0.8, seed=4):
    r, x, out = random.Random(seed), 1000.0, []
    for _ in range(n):
        x += r.gauss(0, sigma)
        out.append(x)
    return out


def twap_points(xs, start):
    return [(start + i, sum(xs[i - 59:i + 1]) / 60) for i in range(59, len(xs))]


def test_unroll_recovers_price_from_twap():
    xs = path(1500)
    got = unroll([v for _, v in twap_points(xs, 0)])
    err = [abs(a - b) for a, b in zip(got[60:], xs[59 + 60:])]
    # Beda rata-rata < 1 langkah detik; TWAP mentah melesetnya jauh lebih besar.
    assert sum(err) / len(err) < 0.8


def test_asset_spot_twap_and_staleness():
    a, xs = Asset(), path(1500)
    a.seed([(T0 // 60 - 100 + i, 1000 + i % 3) for i in range(75)])
    for i, x in enumerate(xs):
        a.on_tick(x - 5, T0 + i + 0.2)  # Binance lebih rendah $5
    now = T0 + len(xs) - 0.5
    assert a.spot(now) is None
    pts = twap_points(xs[:-10], T0)     # data Kalshi telat 10 detik
    a.on_live(pts)
    assert a.spot(now) == pytest.approx(xs[-1], abs=1.0)
    assert a.twap60(now) == pytest.approx(sum(xs[-60:]) / 60, abs=0.5)
    a.on_live(twap_points(xs, T0))
    assert a.twap60(now) == twap_points(xs, T0)[-1][1]  # persis Kalshi
    assert a.spot(now + 30) is None


def test_asset_without_average_uses_last_price():
    a = Asset(avg60=False)
    a.on_live([(T0 + i, 10 + i / 1000) for i in range(3600)])
    assert a.spot(T0 + 3600) == pytest.approx(13.599)
    assert a.vol.sigma > 0


def test_close_price_markets_have_more_variance():
    assert fair_prob(101, 100, 1e-3, 60, avg60=False) < fair_prob(
        101, 100, 1e-3, 60)


def test_exact_strike_beats_rounded():
    m = Market.parse({
        "ticker": "KXDOGE15M-X-15", "event_ticker": "E",
        "open_time": "2026-12-26T14:00:00Z",
        "close_time": "2026-12-26T14:15:00Z", "floor_strike": 0.04926,
        "strike_type": "greater_or_equal", "status": "active",
        "custom_strike": {"floor_strike": "0.0492606", "round_digits": "7"}})
    assert (m.strike, m.digits, m.series) == (0.0492606, 7, "KXDOGE15M")


SER = {"KXBTC15M": ("BTC", True), "KXGOLD15M": ("GOLD", False),
       "KXCRYPTOLEAD15M": ("CRYPTOLEAD", True)}


class FakeApi:
    def __init__(self):
        self.result, self.status, self.orders = "", "active", []
        self.mode, self.pos, self.closed = "fill", 0.0, set()

    def series_15m(self):
        return [{"ticker": t, "rate": 0.07, "coin": c, "avg60": a}
                for t, (c, a) in SER.items()]

    def mk(self, s):
        return Market(f"{s}-1", s, T0, T0 + 900,
                      None if "LEAD" in s else 100.0, self.status,
                      self.result, 2, 2, "BTC")

    def markets(self, s, *a):
        return ([] if s in self.closed else [self.mk(s)]), ""

    def market(self, t):
        return self.mk(t.split("-")[0])

    def by_tickers(self, ts):
        return [self.market(t) for t in ts]

    def books(self, ts):
        return {t: Book([(0.50, 1000)], [(0.51, 1000)]) for t in ts}

    def live(self, event):
        now = int(clock[0])
        return [(now - 600 + i, 100.3 if i % 2 else 100.31) for i in range(601)]

    def balance(self, i):
        return 1000.0

    def position(self, t):
        return self.pos

    def buy(self, ticker, side, count, price, cid):
        self.orders.append((ticker, side, count, price))
        if self.mode == "timeout":
            raise ConnectionError("timeout")
        if self.mode == "reject":
            raise KalshiError(400, "x")
        return count, price, fee(price, count)


class FakePrices:
    def closes(self, coin):
        r = random.Random(5)
        return [(T0 // 60 - 300 + i, 100 * math.exp(r.gauss(0, 5e-4)))
                for i in range(300)]

    def prices(self, coins):
        return {c: 100.2 for c in coins}


clock = [T0]


@pytest.fixture
def make(tmp_path, monkeypatch):
    clock[0] = T0 + 1
    monkeypatch.setattr("kbot.engine.time.sleep", lambda s: None)
    monkeypatch.setattr("kbot.engine.time.time", lambda: clock[0])
    # Pembelajar yang percaya model, supaya ada sinyal.
    seed = Learner().state()
    seed["w"] = [1.0, 0.8, 0, 0, 0]
    seed["P"] = [[0.0] * 5 for _ in range(5)]

    def f(**kw):
        cfg = Config(**{"data_dir": str(tmp_path), "only": "BTC", **kw})
        e = Engine(cfg, FakeApi(), FakePrices(), Store(tmp_path / "a.db"),
                   {"KXBTC15M": seed})
        e.start()
        return e
    return f


def play(e, start=T0 + 100, n=30):
    for i in range(n):
        clock[0] = start + i
        e.do_ticks()
        e.do_markets()
        e.do_live()
        e.do_books()
        e.step(clock[0])


def prove(e):
    e.returns["KXBTC15M"] = [0.5, -0.3] * 100


def test_paper_full_cycle(make):
    e = make()
    play(e)
    ts = e.db.q("SELECT * FROM trades")
    assert len(ts) == 1 and ts[0]["mode"] == "paper" and ts[0]["side"] == "yes"
    assert e.api.orders == []
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 3)
    assert e.db.total("paper") > 0
    assert e.waiting == [] and e.db.pending(T0 + 2000) == []
    assert e.db.get("learner:KXBTC15M")["n"] == 1
    assert len(e.returns["KXBTC15M"]) == len(e.db.returns("KXBTC15M")) == 1


def test_restart_resumes_and_does_not_reenter(make):
    e = make()
    play(e)
    e2 = make()
    assert "KXBTC15M-1" in e2.traded and "KXBTC15M-1" in e2.waiting
    play(e2, T0 + 140)
    assert len(e2.db.q("SELECT * FROM trades")) == 1


def test_all_series_shown_and_layout_fits(make):
    e = make(only="")
    play(e)
    e.publish(clock[0])
    rows = {r["coin"]: r for r in e.db.get("view")["rows"]}
    assert set(rows) == {"BTC", "GOLD", "CRYPTOLEAD"}
    assert rows["CRYPTOLEAD"].get("bot") is None
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0], cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}


def test_weekend_closed_series_are_scanned_rarely(make):
    e = make(only="")
    e.api.closed = {"KXGOLD15M"}
    calls = []
    orig = e.api.markets
    e.api.markets = lambda s, *a: (calls.append(s), orig(s, *a))[1]
    play(e, n=60)
    assert calls.count("KXGOLD15M") <= 1


def live(make, **kw):
    return make(mode="live", key_id="k", key_path="p", **kw)


def live_trades(e):
    return e.db.q("SELECT * FROM trades WHERE mode='live'")


def test_live_needs_gate(make):
    e = live(make)
    play(e)
    assert e.api.orders == []


def test_live_one_order_per_market(make):
    e = live(make)
    prove(e)
    play(e)
    assert len(e.api.orders) == 1
    r = live_trades(e)
    assert len(r) == 1 and r[0]["status"] == "filled"


@pytest.mark.parametrize("pos,status,count", [(7.0, "filled", 7), (0, "empty", 0)])
def test_live_timeout_is_reconciled_not_resent(make, pos, status, count):
    e = live(make)
    prove(e)
    e.api.mode, e.api.pos = "timeout", pos
    play(e)
    assert len(e.api.orders) == 1
    r = live_trades(e)[0]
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


def test_history_groups_respect_candle_limit():
    from kbot.latih import groups
    rows = [{"o": T0 + i * 900 + (30000 if i > 40 else 0)} for i in range(100)]
    for r in rows:
        r["c"] = r["o"] + 900
    gs = groups(rows)
    assert sum(gs, []) == rows
    assert all(len(g) * (g[-1]["c"] - g[0]["o"]) / 60 <= 9500 for g in gs)


@pytest.fixture
def site(make):
    from kbot import web
    e = make(only="")
    play(e)
    e.publish(clock[0])
    s = web.serve(e, 0, "rahasia", "127.0.0.1")
    yield f"http://127.0.0.1:{s.server_address[1]}", e
    e.stop.set()
    s.shutdown()
    s.server_close()


def test_website_is_locked_without_key(site):
    url, _ = site
    for p in ("/", "/app.js", "/hist", "/stream", "/?k=salah", "/%2e%2e/web.py"):
        assert requests.get(url + p, timeout=5).status_code == 403
    r = requests.get(url, cookies={"kbot": "sal\u00e4h".encode().decode("latin1")},
                     timeout=5)
    assert r.status_code == 403


def test_website_streams_complete_rows(site):
    url, e = site
    s = requests.Session()
    r = s.get(url + "/?k=rahasia", timeout=5)
    assert r.status_code == 200 and "k=" not in r.url
    assert s.get(url + "/../config.py", timeout=5).status_code == 404
    with s.get(url + "/stream", stream=True, timeout=5) as r:
        line = next(r.iter_lines(chunk_size=1)).decode()
    d = json.loads(line.removeprefix("data: "))
    btc = next(x for x in d["rows"] if x["coin"] == "BTC")
    assert btc["strike"] == 100.0 and btc["spot"] and btc["twap"]
    assert btc["asks"] == [[0.5, 1000]] and btc["depth"] == [1000, 1000]
    assert 0 < btc["bot"] < 1
    assert d["stats"]["money"]["paper"]["n"] == 0
    assert "rahasia" not in line
    assert set(s.get(url + "/hist", timeout=5).json()) == {
        "KXBTC15M-1", "KXGOLD15M-1"}


def test_chart_history_matches_twap():
    a, xs = Asset(), path(1500)
    pts = twap_points(xs, T0)
    a.on_live(pts)
    h = a.history(T0 + 600, T0 + 1499)
    exact = dict(pts)
    assert len(h) == 300
    assert max(abs(v - exact[t]) for t, _, v in h) < 0.05
