import json
import math
import random

import pytest
import requests

from kbot import strategy as st, ui
from kbot.config import Config
from kbot.engine import STUCK, Engine, day_start
from kbot.feed import Asset, flow, unroll
from kbot.kalshi import Book, Kalshi, KalshiError, Market, coin_of, fee
from kbot.learner import Learner, Score, features
from kbot.model import eff_seconds, fair_prob, logit, norm_cdf, sigmoid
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


def test_spread_is_exact():
    """Selisih tepat 2 atau 3 sen tidak boleh dianggap lebih lebar."""
    for cents in range(1, 100):
        for wide in (1, 2, 3):
            b = Book([(cents / 100, 9)], [((100 + wide - cents) / 100, 9)])
            assert b.spread == wide / 100


def test_learner_starts_at_market_and_learns_only_real_bias():
    x = features(0.4, 0.6, 0, 600)
    assert Learner().predict(x)[0] == pytest.approx(0.4)
    rng = random.Random(3)
    model_right, market_right = Learner(), Learner()
    for _ in range(4000):
        z = rng.gauss(0, 1)
        mk, md = sigmoid(z), sigmoid(z + rng.gauss(0, 0.6))
        f = features(mk, md, 0, 450)
        model_right.learn_end([f], [md], rng.random() < md)
        market_right.learn_end([f], [md], rng.random() < mk)
    x = features(0.4, 0.6, 0, 450)
    assert model_right.predict(x)[0] > 0.47
    assert market_right.predict(x)[0] == pytest.approx(0.4, abs=0.03)


def test_learner_learns_from_minute_moves_alone():
    """Pasar yang pelan-pelan menyusul model memberi pelajaran tiap menit."""
    rng, slow, fair = random.Random(4), Learner(), Learner()
    for _ in range(1500):
        now = rng.uniform(-1, 1)
        gap = rng.choice([-0.6, 0.6])
        for brain, catch in ((slow, 0.3), (fair, 0.0)):
            nxt = now + catch * gap + rng.gauss(0, 0.15)
            a = features(sigmoid(now), sigmoid(now + gap), 0, 480)
            b = features(sigmoid(nxt), sigmoid(nxt), 0, 420)
            brain.learn_move((a, 440.0), (b, 380.0))
    x = features(0.5, 0.65, 0, 480)
    assert slow.steps == 1500 and slow.n == 0
    assert slow.predict(x)[0] > 0.52
    assert fair.predict(x)[0] == pytest.approx(0.5, abs=0.01)


def test_learner_corrects_price_swing():
    rng, brain = random.Random(5), Learner()
    for _ in range(8000):
        z = rng.gauss(0, 1)
        p = norm_cdf(z * brain.scale)
        y = rng.random() < norm_cdf(1.3 * z)
        brain._learn_scale([p], y, 1.0, 0.0)
    assert brain.scale == pytest.approx(1.3, abs=0.1)


def test_explanation_adds_up_and_state_survives():
    rng, brain = random.Random(6), Learner()
    assert all(v == 0 for v, _ in brain.beliefs().values())
    for i in range(300):
        xs = [features(rng.uniform(.2, .8), rng.uniform(.1, .9), rng.gauss(0, 1),
                       600 - 60 * j, rng.uniform(-1, 1)) for j in range(3)]
        brain.learn_move((xs[0], 560.0), (xs[1], 500.0), 9)
        brain.learn_end(xs, [0.5] * 3, i % 3 > 0, 9)
    x = features(0.3, 0.45, 1.2, 500, 0.4)
    p, sd = brain.predict(x)
    push = brain.explain(x)
    assert len(push) == 5 and any(abs(v) > 1e-4 for v in push)
    assert sum(push) == pytest.approx(p - 0.3, abs=1e-12) and sd > 0
    again = Learner(json.loads(json.dumps(brain.state())))
    assert again.predict(x) == brain.predict(x)


def test_score_matches_tstat_and_stays_small():
    rng, score = random.Random(7), Score()
    vals = [rng.gauss(0.1, 2) for _ in range(5000)]
    for v in vals:
        score.add(v)
    assert score.t == pytest.approx(st.tstat(vals))
    assert len(score.pts) <= Score.MAX
    assert score.pts[-1] == pytest.approx(
        sum(vals[:len(score.pts) * score.step]), abs=0.01)


def test_flow_is_a_rolling_two_minute_window():
    mins = [(100, 100), (50, 0), (50, 50)]
    assert flow(mins, 1.0) == pytest.approx(0.0)      # menit pertama habis
    assert flow(mins, 0.5) == pytest.approx(1 / 3)    # 50 dari menit pertama
    assert flow([(0, 0)] * 3, 0.5) == 0.0


def test_decide_sides_limits_and_no_edge():
    cfg = Config(min_edge=0.02, doubt=1.0)
    b = Book([(0.50, 1000)], [(0.51, 1000)])
    assert st.decide(b, 0.505, 0, cfg, 0.07, 1000) is None
    up = st.decide(b, 0.65, 0, cfg, 0.07, 1000)
    down = st.decide(b, 0.35, 0, cfg, 0.07, 1000)
    assert (up.side, down.side) == ("yes", "no")
    assert up.count * up.avg + fee(up.avg, up.count) <= 10
    assert st.decide(b, 0.65, 1.0, cfg, 0.07, 1000) is None  # terlalu ragu


def test_small_balance_buys_one_contract_within_limit():
    b = Book([(0.50, 1000)], [(0.51, 1000)])
    assert st.decide(b, 0.53, 0, Config(), 0.07, 60).count == 1
    assert st.decide(b, 0.54, 0, Config(), 0.07, 20) is None  # 1 > 2% saldo


def test_fill_only_at_prices_still_there():
    s = st.decide(Book([(0.50, 1000)], [(0.51, 1000)]), 0.65, 0, Config(),
                  0.07, 1000)
    assert st.fill(Book([(0.53, 1000)], [(0.48, 1000)]), s) == (0, 0.0)
    assert st.fill(Book([(0.48, 5), (0.50, 3)], []), s) == (
        8, pytest.approx((5 * 0.48 + 3 * 0.50) / 8))


def test_gate_needs_proof_across_rounds():
    cfg = Config()

    def opened(vals, per=1, own=(1.0,)):
        return st.gate([(i // per, v) for i, v in enumerate(vals)], own, cfg)[0]
    good = [0.5, -0.3] * 110
    assert opened(good)
    assert not opened(good[:98])                       # kurang sinyal
    assert not opened([0.5, -0.5] * 100)               # tidak untung
    assert not opened([0.5] * 500 + [-0.3] * 100)      # belakangan merugi
    # Harga 95 sen: salah 1 dari 121 masih bisa kebetulan.
    assert not opened([.05] * 60 + [-.95] + [.05] * 60)
    assert not opened(good, own=[-0.1]) and not opened(good, own=[])
    # 9 koin yang untung bersama di 12 ronde bukan 108 bukti terpisah.
    herd = [v for v in [0.5, -0.4] * 6 for _ in range(9)]
    assert st.tstat(herd) > st.strength(
        [(i // 9, v) for i, v in enumerate(herd)])


def test_evidence_waits_for_the_rare_big_loss():
    """Harga 95 sen: menang terus belum bukti, karena kalahnya memang jarang."""
    def t(wins, losses):
        vals = [.05] * wins + [-.95] * losses
        return st.evidence([(i, v + i % 2 * 1e-4) for i, v in enumerate(vals)])
    assert st.strength([(i, .05 + i % 2 * 1e-4) for i in range(12)]) > 100
    assert t(12, 0) == pytest.approx(.6 / (12 * .0475) ** .5, abs=.02)
    # 1 salah dari 100, padahal wajarnya 5: peluang kebetulannya 1 dari 27.
    assert t(99, 1) == pytest.approx(4 / 4.75 ** .5, abs=.02)
    assert t(841, 14) > 4
    assert t(19, 1) == pytest.approx(0, abs=.02) and -2 < t(15, 3) < -1
    assert st.evidence([]) == 0
    # Koin yang untung bersama di ronde yang sama tetap satu bukti.
    herd = [(i // 9, v) for i, v in enumerate(
        v for v in [0.5, -0.4] * 60 for _ in range(9))]
    assert st.evidence(herd) == st.strength(herd) > 0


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
FIVE = "KXBTC5M"
# Harga yang diterima Kalshi di pasar kripto 15 menit; di 5 menit tiap 1 sen.
FINE = ((0.0, 0.1, 0.001), (0.1, 0.9, 0.01), (0.9, 1.0, 0.001))


def span(s):
    """Panjang ronde seri tiruan, dalam detik."""
    return 900 if s.endswith("15M") else 300


def grid(s):
    """Seperti `price_ranges` Kalshi; yang per 1 sen dibiarkan bawaan."""
    return () if span(s) == 300 else (FINE,)


def accepted(ticker, side, price):
    """Harga ordernya ada di daftar harga yang sah?"""
    yes = round(100 * (price if side == "yes" else 1 - price), 6)
    if span(ticker.split("-")[0]) == 900 and not 10 <= yes <= 90:
        yes = round(10 * yes, 5)
    return 0 < yes and yes == int(yes)


class FakeApi:
    def __init__(self):
        self.result, self.status, self.orders = "", "active", []
        self.mode, self.found, self.closed = "fill", "sama", set()
        self.said = None
        self.book = Book([(0.50, 1000)], [(0.51, 1000)])
        self.tape = []  # harga YES di transaksi beberapa detik terakhir
        self.cats = {}

    def short_series(self):
        return [{"ticker": t, "rate": 0.07, "coin": coin_of(t), "src": c,
                 "mins": span(t) // 60, "avg60": a}
                for t, (c, a) in SER.items()]

    def mk(self, s):
        return Market(f"{s}-1", s, T0, T0 + span(s),
                      None if "LEAD" in s else 100.0, self.status,
                      self.result, 2, 2, "BTC", *grid(s))

    def markets(self, s, *a):
        return ([] if s in self.closed or s not in SER else [self.mk(s)]), ""

    def market(self, t):
        return self.mk(t.split("-")[0])

    def by_tickers(self, ts):
        return [self.market(t) for t in ts]

    def books(self, ts):
        return {t: self.book for t in ts}

    def prints(self, t, side, since):
        assert side in ("yes", "no") and since == clock[0] - st.CALM
        self.watched = side
        if isinstance(self.tape, Exception):
            raise self.tape
        return self.tape

    def live(self, event):
        now = int(clock[0])
        return [(now - 600 + i, 100.3 if i % 2 else 100.31) for i in range(601)]

    def balance(self, i):
        return 1000.0

    def outcome(self, t, side, cid):
        """Catatan transaksi Kalshi; biasanya sama dengan jawaban order."""
        if self.found == "gagal":
            raise KalshiError(503, "x")
        return self.said if self.found == "sama" else self.found

    def buy(self, *order):
        self.said = self.answer(*order)
        return self.said

    def answer(self, ticker, side, count, price, cid, shard):
        self.orders.append((ticker, side, count, price))
        assert shard == 2  # bursa pasar itu, supaya Kalshi tak perlu mencari
        assert accepted(ticker, side, price), (ticker, side, price)
        if self.mode == "timeout":
            raise ConnectionError("timeout")
        if self.mode == "408":
            raise KalshiError(408, '{"error":{"code":"context_canceled"}}')
        if self.mode == "part":
            return 0.4, price, fee(price, 0.4)
        if self.mode == "reject":
            raise KalshiError(400, "x")
        if self.mode == "crash":
            raise SystemExit
        if self.mode == "miss":
            return 0.0, 0.0, 0.0
        n, avg = st.fill(self.book, st.Signal(side, price, price, count, 0, 0))
        return float(n), avg, fee(avg, n)


class FakePrices:
    def closes(self, coin):
        r = random.Random(5)
        return [(T0 // 60 - 300 + i, 100 * math.exp(r.gauss(0, 5e-4)))
                for i in range(300)]

    def prices(self, coins):
        return {c: 100.2 for c in coins}

    def flow(self, coin):
        return 0.25


clock = [T0]


@pytest.fixture
def make(tmp_path, monkeypatch):
    clock[0] = T0 + 1
    monkeypatch.setattr("kbot.engine.time.sleep", lambda s: None)
    monkeypatch.setattr("kbot.engine.time.time", lambda: clock[0])
    # Otak yang percaya model, supaya ada sinyal.
    seed = Learner().state()
    seed["w"] = [0, 1.6, 0, 0, 0, 0]

    def f(seeds=None, **kw):
        cfg = Config(**{"data_dir": str(tmp_path), "only": "BTC", **kw})
        e = Engine(cfg, FakeApi(), FakePrices(), Store(tmp_path / "a.db"),
                   seeds or {"brains": {"kripto": seed}})
        e.start()
        return e
    return f


def play(e, start=T0 + 100, n=30):
    for i in range(n):
        clock[0] = start + i
        e.do_ticks()
        e.do_flow()
        e.do_markets()
        e.do_live()
        e.do_books()
        e.step(clock[0])


def prove(e):
    e.returns["KXBTC15M"] = [(i, v) for i, v in enumerate([0.5, -0.3] * 110)]
    e.judge()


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
    assert e.db.get("brain:kripto")["n"] == 1
    assert len(e.returns["KXBTC15M"]) == len(e.db.proof(0)) == 1
    assert e.returns["KXBTC15M"] == [tuple(e.db.proof(0)[0])[1:]]
    assert e.proof["kripto"][0] == 1 and not e.gates["KXBTC15M"][0]


def test_no_fill_when_price_already_moved(make):
    e, seen = make(), Book([(0.50, 1000)], [(0.51, 1000)])
    e.do_books = lambda: e.books.update({"KXBTC15M-1": (clock[0], seen)})
    e.api.book = Book([(0.58, 1000)], [(0.43, 1000)])
    play(e, T0 + 118, 6)
    assert e.db.q("SELECT * FROM trades") == e.db.q("SELECT * FROM signals") == []
    assert e.rows["KXBTC15M-1"]["why"] == "lolos" and e.tries == [1, 0]
    e.api.book = seen
    play(e, T0 + 124, 57)  # dicoba lagi baru di menit berikutnya
    assert e.tries == [1, 0] and e.rows["KXBTC15M-1"]["why"] == "siap"
    play(e, T0 + 181, 3)
    assert len(e.db.q("SELECT * FROM trades")) == 1 and e.tries == [2, 1]


def test_buys_only_when_the_minute_turns(make):
    """Sama dengan cara ujinya: satu kesempatan per menit, bukan tiap detik."""
    e = make()
    good, poor = e.api.book, Book([(0.52, 1000)], [(0.52, 1000)])
    for start, n, book, bought in (
            (100, 20, good, 0),   # menarik, tapi menitnya belum berganti
            (120, 4, poor, 0),    # saat berganti: selisihnya terlalu lebar
            (124, 56, good, 0),   # menarik lagi di tengah menit
            (180, 1, good, 0), (181, 1, good, 1)):
        e.api.book = book
        play(e, T0 + start, n)
        assert len(e.db.q("SELECT * FROM signals")) == bought, start


def test_stale_data_waits_a_few_seconds_at_most(make):
    """Data telat tepat di pergantian menit: ditunggu, tapi tidak lama."""
    for late, bought in ((3, 1), (9, 0)):
        e = make()
        e.db.q("DELETE FROM signals"), e.traded.clear()
        play(e, T0 + 119, 1)
        e.do_books, fetch = (lambda: None), e.do_books
        play(e, T0 + 121, late)
        e.do_books = fetch
        play(e, T0 + 121 + late, 5)
        assert len(e.db.q("SELECT * FROM signals")) == bought


def test_last_minute_averages_the_same_seconds_as_kalshi(make):
    """Hasil = rata-rata detik ke-60 sampai ke-1 sebelum tutup."""
    e = make()
    play(e, n=3)
    a, m = e.assets["KXBTC15M"], e.markets["KXBTC15M-1"]
    end = int(m.close_ts)
    now = clock[0] = end - 0.5
    a.on_tick(99.6, now)
    a.basis, a.last_ref = 0.0, end - 1
    e.books[m.ticker] = (now, e.api.book)
    for spike, up in ((end - 61, False), (end - 60, True), (end - 1, True)):
        a.ref = {t: 99.6 for t in range(end - 300, end)}
        a.ref[spike] = 130.0  # satu detik ini cukup untuk melewati target
        e.evaluate(m, now)
        assert (e.rows[m.ticker]["model"] > 0.99) is up


def test_dashboard_shows_the_official_price_as_it_is(make):
    e = make()
    play(e, n=3)
    a, m, now = e.assets["KXBTC15M"], e.markets["KXBTC15M-1"], clock[0]
    assert not e.rows[m.ticker]["exact"]
    a.sure, a.index, a.basis = True, (now - 0.4, 100.05, 100.2), 0.0
    seen = []
    for binance in (100.2, 100.4):  # Binance bergerak, harga resmi belum
        a.on_tick(binance, now)
        e.evaluate(m, now)
        seen.append(e.rows[m.ticker])
    assert [r["spot"] for r in seen] == [100.05, 100.05] and seen[0]["exact"]
    assert seen[1]["model"] > seen[0]["model"]


def test_crumbs_are_not_the_market_price():
    """Dari data asli: harga terbaik kadang hanya berisi 0,01 kontrak."""
    b = Book([(.39, .3), (.40, .4), (.45, 500)], [(.62, 800)])
    assert b.top == (.39, .62)  # yang ditampilkan tetap sama dengan Kalshi
    assert b.mid == b.lean == pytest.approx((.45 + .38) / 2)
    assert b.spread == pytest.approx(.07)
    (_, _, unit, _), _ = st.options(b, .5, 0, Config(), .07)
    assert unit == pytest.approx(.45 + .07 * .45 * .55)
    # Pasar yang seluruhnya tipis dan sisi yang kosong: seperti sebelumnya.
    assert Book([(.40, 9)], [(.61, 9)]).mid == pytest.approx(.395)
    assert Book([], [(.02, 9)]).mid is None
    assert Book([], [(.02, 9)]).lean == pytest.approx(.99)
    assert Book([], []).lean is None


def test_learns_every_minute_and_restores_brain(make):
    e = make()
    play(e, T0 + 100, 300)
    assert len(e.db.q("SELECT * FROM samples")) == 6
    assert e.brains["kripto"].steps == 5 and e.brains["kripto"].n == 0
    e2 = make()
    assert e2.brains["kripto"].state() == e.db.get("brain:kripto")


def test_empty_side_still_shows_guess_but_never_buys_or_learns(make):
    e = make()
    e.api.book = Book([], [(0.02, 1000)])
    play(e, T0 + 100, 5)
    row = e.rows["KXBTC15M-1"]
    assert row["bot"] > 0.9 and row["why"] == "tipis" and row["up"] is None
    assert e.db.q("SELECT * FROM samples") == e.db.q("SELECT * FROM trades") == []


def test_old_lessons_are_kept_after_update(make):
    e = make()
    old = [[logit(0.45), 0.3, 0.1, 1.0, 0.3 * (300 - 60 * i) / 900]
           for i in range(3)]
    for k in range(4):
        t, end = f"KXBTC15M-old{k}", T0 - 900 * (k + 1)
        e.db.q("INSERT INTO markets VALUES(?,?,100,'yes',0.8,0.7)", t, end)
        for i, x in enumerate(old):
            e.db.q("INSERT INTO samples VALUES(?,?,?,0.45,0.52,0.45)", t,
                   end - 300 + 60 * i, json.dumps(x))
    e.db.q("DELETE FROM kv WHERE k='brain:kripto'")
    e2 = make()
    assert (e2.brains["kripto"].n, e2.brains["kripto"].steps) == (4, 8)
    assert e2.scores["KXBTC15M"].n == 4
    days = json.loads(e2.brain)["days"]
    assert sum(d[1] for d in days) == 4 and sum(d[2] for d in days) == 40


def test_newer_seed_replaces_the_brain_once(make):
    """Bekal baru dipakai; hanya pelajaran sesudah bekal itu yang diulang."""
    e = make()
    x = [logit(0.45), 0.3, 0.1, 1.0, 0.1, 0.0]
    for k in range(4):
        t, end = f"KXBTC15M-old{k}", T0 - 900 * (k + 1)
        e.db.q("INSERT INTO markets VALUES(?,?,100,'yes',0.8,0.7)", t, end)
        for i in range(3):
            e.db.q("INSERT INTO samples VALUES(?,?,?,0.45,0.52,0.45)", t,
                   end - 300 + 60 * i, json.dumps(x))
    wise = Learner()
    wise.n, wise.steps, wise.w[1] = 5000, 60000, 0.2
    new = {"edition": 2, "until": T0 - 900 * 3, "scores": {
        "KXBTC15M": {"n": 700, "total": 9.0, "sq": 1.0, "pts": [9.0]}},
        "brains": {"kripto": wise.state()}}
    e = make(new)
    first = e.brains["kripto"].state()
    assert (first["n"], first["steps"]) == (5002, 60004)
    assert (e.trained["KXBTC15M"], e.scores["KXBTC15M"].n) == (700, 702)
    # Pasar yang tidak ada di bekal: semua skornya sendiri tetap dihitung.
    assert make({**new, "scores": {}}).scores["KXBTC15M"].n == 4
    # Langsung tersimpan, dan tidak diganti lagi saat menyala berikutnya.
    assert e.db.get("brain:kripto") == first and e.db.get("edition") == 2
    e.brains["kripto"].n += 1
    e.db.put("brain:kripto", e.brains["kripto"].state())
    assert make(new).brains["kripto"].n == 5003


def test_simulation_starts_at_new_balance_and_keeps_proof(make):
    e = make()
    # Peninggalan versi lama: rugi besar dari saldo $1000 dan sinyalnya.
    t, end = "KXBTC15M-old", T0 - 900
    e.db.q("DELETE FROM kv WHERE k='sim'")
    e.db.q("INSERT INTO markets VALUES(?,?,100,'no',NULL,NULL)", t, end)
    e.db.q("INSERT INTO signals VALUES(?,?,'yes',0.5,0.6,-0.52)", t, end - 300)
    e.db.q("INSERT INTO trades VALUES('a',?,?,'paper','yes',40,0.5,0.7,0.6,"
           "'filled',-20.7)", t, end - 300)
    e = make()
    e.publish(clock[0])
    paper = e.stats["money"]["paper"]
    assert e.paper_cash() == 100 and e.stats["start"] == 100
    assert paper == {"n": 0, "win": 0, "total": 0, "today": 0}
    assert e.stats["trades"] == [] and e.proof["kripto"][0] == 0
    assert "SALDO SIMULASI $100.00" in ui.render(e.cfg, e.db, clock[0], 44)
    # Transaksi baru dihitung, termasuk sesudah bot dimuat ulang.
    play(e)
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 3)
    cash = e.paper_cash()
    assert cash > 100 and e.tries == [1, 1]
    e = make()
    assert e.paper_cash() == cash and e.proof["kripto"][0] == 1
    purse = json.loads(e.brain)["purse"]
    assert purse["n"] == 1 and purse["start"] == 100 and e.tries == [1, 1]
    assert purse["total"] == pytest.approx(cash - 100, abs=1e-4)
    # Saldo awal diganti: simulasi baru, bukti untung tetap.
    e = make(paper_balance=250)
    assert e.paper_cash() == 250 and e.proof["kripto"][0] == 1
    # Cara membeli berubah: buktinya mulai dari nol, saldonya tidak.
    now = clock[0] = clock[0] + 1
    e.db.put("sim", {k: v for k, v in e.sim.items() if k != "rule"})
    for _ in range(2):  # hanya sekali, bukan tiap dimuat ulang
        e = make(paper_balance=250)
        assert e.proof["kripto"][0] == 0 and e.paper_cash() == 250
        assert e.sim["since"] < e.sim["proof"] == now
        clock[0] += 1


def test_day_starts_at_local_midnight():
    # 26 Des 2026 18:00 UTC = 27 Des 01:00 WIB.
    now = 1798308000
    assert now - day_start(now, "Asia/Jakarta") == 3600
    assert now - day_start(now, "UTC") == 18 * 3600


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


@pytest.mark.parametrize("mode", ["timeout", "408"])
@pytest.mark.parametrize("found,status,count", [
    ((7.0, .49, 0.12), "filled", 7), ((0.0, 0.0, 0.0), "empty", 0),
    (None, "empty", 0),
    ("gagal", "unsure", 19)])
def test_live_timeout_is_reconciled_not_resent(make, mode, found, status,
                                               count):
    """Jawaban hilang bukan berarti ditolak: tanyakan nasib order itu."""
    e = live(make)
    prove(e)
    e.api.mode, e.api.found = mode, found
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


def test_live_unfilled_order_is_retried_like_simulation(make):
    e = live(make)
    prove(e)
    e.api.mode = "miss"
    play(e, T0 + 119, 3)
    assert len(e.api.orders) == 1 and not e.db.q("SELECT * FROM signals")
    e.api.mode = "fill"
    e.recheck(T0 + 129)  # baru dihapus setelah dicocokkan
    assert not live_trades(e) and not e.checks
    play(e, T0 + 122, 70)
    assert len(e.api.orders) == 2 and len(live_trades(e)) == 1
    assert e.db.one("SELECT price FROM signals") == live_trades(e)[0]["price"]


@pytest.mark.parametrize("mode,record,row", [
    ("miss", (3.0, .5, .06), (3, .5, .06)),    # jawaban salah: ternyata terisi
    ("fill", (19.0, .49, .3), (19, .49, .3)),  # harga dan biaya sebenarnya
    ("fill", (0.0, 0.0, 0.0), None),           # ternyata tidak terisi
    ("fill", None, (19, .5, fee(.5, 19)))])    # catatannya tak pernah muncul
def test_kalshi_records_win_over_the_order_reply(make, mode, record, row):
    """Satu jawaban keliru tidak boleh membuat bot membeli berkali-kali."""
    e = live(make)
    prove(e)
    e.api.mode, e.api.found = mode, record
    play(e, T0 + 119, 3)
    assert len(e.api.orders) == 1
    play(e, T0 + 122)
    got = live_trades(e)
    assert [(r["count"], r["price"], r["fees"]) for r in got] == [
        row] * bool(row) and len(e.api.orders) == 1 and not e.checks
    assert (e.sent["checked"], e.sent["same"]) == (record is not None, 0)
    assert e.sent["filled"] == bool(row)


def test_missing_record_stops_retries_in_that_market(make):
    """Nasib order tak terbaca: satu order saja, bukan satu per detik."""
    e = live(make)
    prove(e)
    e.api.mode, e.api.found = "miss", None
    play(e, n=200)
    assert len(e.api.orders) == 1 and not live_trades(e) and not e.checks


def test_unreadable_record_keeps_the_money_reserved(make):
    """Kalshi tak terjangkau: tunggu, jangan anggap ordernya kosong."""
    e = live(make)
    prove(e)
    e.api.mode, e.api.found = "miss", "gagal"
    play(e, n=200)
    assert len(e.api.orders) == 1 and e.checks
    assert e.db.open_risk("live") == pytest.approx(19 * .5 + fee(.5, 19))
    e.api.found = (19.0, .5, .3)  # ternyata terisi
    play(e, T0 + 300)
    assert live_trades(e)[0]["fees"] == .3 and not e.checks
    e.api.found = "gagal"
    e.checks["KXBTC15M-1"] = (0, "x", "yes", (0.0, 0.0, 0.0), 1)
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 9)
    assert not e.checks and e.db.total("live") == pytest.approx(19 * .5 - .3)


def test_matching_records_are_counted(make):
    e = live(make)
    prove(e)
    play(e)
    assert e.sent == {"from": 0, "sent": 1, "filled": 1, "checked": 1, "same": 1}
    assert e.db.get("sent") == e.sent


def test_balance_is_only_asked_where_money_may_be_used(make):
    e = live(make, only="")
    asked = []
    e.api.balance = lambda i: asked.append(i) or 50.0
    play(e, n=2)
    e.do_cash()
    assert asked == [] and e.cash == {}
    prove(e)
    e.do_cash()
    assert asked == [2] and e.cash == {2: 50.0}


def test_crash_right_after_sending_never_orders_twice(make):
    e = live(make)
    prove(e)
    e.api.mode = "crash"
    with pytest.raises(SystemExit):
        play(e)
    assert len(e.api.orders) == 1 and live_trades(e)[0]["status"] == "sent"
    e = live(make)
    prove(e)
    play(e, T0 + 140)
    assert e.api.orders == [] and live_trades(e)[0]["status"] == "empty"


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
    n, price, fees = k.buy("T", "no", 3, 0.61, "id", 2)
    # Beli NO @0.61 = jual YES @0.39; terisi di YES 0.40 = NO 0.60.
    assert sent["side"] == "ask" and sent["price"] == "0.3900"
    assert sent["tries"] == 1 and sent["time_in_force"] == "immediate_or_cancel"
    assert sent["exchange_index"] == 2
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
    s = web.serve(e, 0, "127.0.0.1")
    yield f"http://127.0.0.1:{s.server_address[1]}", e
    e.stop.set()
    s.shutdown()
    s.server_close()


def test_website_opens_without_key_and_only_reads(site):
    url, _ = site
    home = requests.get(url, timeout=5)
    assert home.status_code == 200 and "Otak bot" in home.text
    for p in ("/app.js", "/brain.js", "/util.js", "/app.css", "/hist", "/brain"):
        assert requests.get(url + p, timeout=5).status_code == 200, p
    for p in ("/.env", "/web.py", "/%2e%2e/web.py", "/static/app.js", "/data"):
        assert requests.get(url + p, timeout=5).status_code == 404, p
    for method in ("POST", "PUT", "DELETE"):
        assert requests.request(method, url, timeout=5).status_code == 501


def first_event(url, **headers):
    with requests.get(url + "/stream", stream=True, timeout=5,
                      headers=headers) as r:
        line = next(r.iter_lines(chunk_size=1)).decode()
        return r.headers.get("Content-Encoding"), json.loads(line[6:])


def test_website_streams_complete_rows(site):
    url, _ = site
    kind, d = first_event(url, **{"Accept-Encoding": "identity"})
    assert kind is None
    assert first_event(url, **{"Accept-Encoding": "gzip"}) == ("gzip", d)
    btc = next(x for x in d["rows"] if x["coin"] == "BTC")
    assert btc["strike"] == 100.0 and btc["spot"] and btc["twap"]
    assert btc["asks"] == [[0.5, 1000]] and btc["depth"] == [1000, 1000]
    assert 0 < btc["bot"] < 1 and btc["flow"] == 0.25 and len(btc["push"]) == 5
    assert d["stats"]["money"]["paper"]["n"] == 0
    assert d["stats"]["start"] == 100 and d["guesses"] > 0
    assert set(requests.get(url + "/hist", timeout=5).json()) == {
        "KXBTC15M-1", "KXGOLD15M-1"}
    k = requests.get(url + "/brain", timeout=5).json()
    assert set(k["brains"]) == {"kripto", "lain"}
    assert k["coins"]["BTC"]["group"] == "kripto"


def test_chart_history_matches_twap():
    a, xs = Asset(), path(1500)
    pts = twap_points(xs, T0)
    a.on_live(pts)
    h = a.history(T0 + 600, T0 + 1499)
    exact = dict(pts)
    assert len(h) == 300
    assert max(abs(v - exact[t]) for t, _, v in h) < 0.05


def test_log_tells_how_long_the_bot_was_away(make, caplog):
    play(make())
    make()
    assert "tidak bekerja" not in caplog.text
    clock[0] += 34 * 60
    make()
    assert caplog.text.count("Bot sempat tidak bekerja 34 menit") == 1


# --- penjaga ---
class Alarm:
    """faulthandler tiruan: mencatat kapan alarmnya diperpanjang."""

    def __init__(self):
        self.armed, self.off = [], 0

    def dump_traceback_later(self, wait, exit):
        assert exit
        self.armed.append(wait)

    def cancel_dump_traceback_later(self):
        self.off += 1


@pytest.mark.parametrize("name", ["utama", "pasar"])
def test_guard_stops_a_stuck_bot(make, monkeypatch, caplog, name):
    e, alarm, now, waits = make(), Alarm(), [1000.0], []
    monkeypatch.setattr("kbot.engine.faulthandler", alarm)
    monkeypatch.setattr("kbot.engine.time.monotonic", lambda: now[0])
    e.beats = {"utama": 1000.0, "pasar": 1000.0}

    def wait(seconds):
        """Waktu berjalan; hanya bagian `name` yang tak pernah selesai lagi."""
        waits.append(seconds)
        now[0] += seconds
        e.beats = {k: at if k == name else now[0] for k, at in e.beats.items()}
        return now[0] > 1000 + STUCK + 60
    monkeypatch.setattr(e.stop, "wait", wait)
    e.guard()
    # Diperpanjang selama masih wajar, lalu dibiarkan habis.
    assert len(alarm.armed) == STUCK // 10 + 1
    assert max(alarm.armed) <= 60 == waits[-2] and alarm.off == 1
    assert caplog.text.count(f"Macet: {name}.") == 1


def test_every_part_reports_to_the_guard(make):
    e, runs = make(), []

    def broken():
        runs.append(e.beats.pop("uji", None))
        if len(runs) == 3:
            e.stop.set()
        raise ValueError("Kalshi sedang bermasalah")
    e.stop.wait = lambda s: None  # gagal terus pun bukan macet
    e._loop("uji", broken, 1.0)
    assert len(runs) == 3 and all(runs)


def test_slow_start_is_not_stuck(make, monkeypatch):
    """Binance yang diam atau pelajaran yang panjang memperlambat awal. Kalau
    itu dianggap macet, bot dinyalakan ulang terus dan tak pernah bekerja."""
    monkeypatch.setitem(SER, "KXETH15M", ("ETH", True))
    e, seen = make(only="BTC,ETH"), []
    play(e)
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 3)
    e.db.q("DELETE FROM kv WHERE k='brain:kripto'")

    def silent(coin):
        seen.append(e.beats.pop("utama", None))
        raise requests.ConnectTimeout
    e.prices.closes = silent
    monkeypatch.setattr(Learner, "learn_end", lambda *a: seen.append(
        e.beats.pop("utama", None)))
    e.start()
    assert len(seen) == 4 and all(seen)  # 2 pasar diulang, 2 koin ditanya


@pytest.mark.parametrize("only,works", [("BTC", True), ("GOLD", False)])
def test_a_blind_bot_counts_as_stuck(make, only, works):
    """Kripto buka terus, jadi tanpa satu tebakan pun pasti ada yang salah.
    Pasar lain tutup berjam-jam; diam di sana wajar."""
    e = make(only=only)
    e.api.book = Book([], [])  # buku kosong: tak ada yang bisa ditebak
    play(e)
    assert "tebakan kripto" not in e.beats
    e.api.book = Book([(0.50, 1000)], [(0.51, 1000)])
    play(e, T0 + 130)
    assert e.guesses and ("tebakan kripto" in e.beats) == works
