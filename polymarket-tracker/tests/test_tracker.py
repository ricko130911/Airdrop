import pytest

from pmtracker.analyze import build_markets, fingerprint, parse_updown_slug, resolve_winners
from pmtracker.prices import BinanceFeed
from pmtracker.store import Store
from pmtracker.tracker import BoardSpec, Tracker, TrackerConfig

W = "0x" + "ab" * 20
START = 1_796_095_200  # btc-updown-5m window start
SLUG = f"btc-updown-5m-{START}"


def trade(ts, outcome, price, size, fee=0.0, slug=SLUG, tx=None):
    return {"timestamp": ts, "type": "TRADE", "side": "BUY", "outcome": outcome, "price": price, "size": size,
            "usdc_size": size * price + fee, "slug": slug, "condition_id": "c-" + slug,
            "token_id": f"tok-{slug}-{outcome}", "transaction_hash": tx or f"tx{ts}{outcome}{size}"}


def redeem(ts, outcome, shares, slug=SLUG):
    return {"timestamp": ts, "type": "REDEEM", "side": "", "outcome": outcome, "price": 0, "size": shares,
            "usdc_size": shares, "slug": slug, "condition_id": "c-" + slug,
            "token_id": f"tok-{slug}-{outcome}", "transaction_hash": f"r{ts}"}


class FakeAPI:
    def __init__(self, activity=()):
        self.activity = list(activity)  # newest first, like the real API
        self.calls = 0

    def iter_activity(self, wallet, page_size=500):
        for item in self.activity:
            self.calls += 1
            yield item

    def leaderboard(self, period, order_by, category, limit):
        return [{"rank": i + 1, "user_id": f"0x{i:040x}", "user_name": f"user{i}", "pnl": 100 - i, "volume": 1000}
                for i in range(limit)]

    def user_stats(self, wallet, period):
        return {"pnl": 5.0, "volume": 50.0, "rank_pnl": 7, "rank_volume": 9}

    def portfolio_value(self, wallet):
        return 123.0

    def positions(self, wallet, max_items=1000):
        return [{}, {}]

    def market_by_slug(self, slug):
        return {"closed": True, "outcomes": '["Up", "Down"]', "outcomePrices": '["0", "1"]'}


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def test_parse_slug():
    assert parse_updown_slug("btc-updown-5m-1796095200") == ("btc-5m", 1796095200, 300)
    assert parse_updown_slug("eth-updown-15m-1796095200") == ("eth-15m", 1796095200, 900)
    assert parse_updown_slug("will-x-happen") is None


def test_sync_backfills_then_only_adds_new(store):
    now = START + 10_000
    old = [trade(now - h * 3600, "Up", 0.5, 10) for h in (1, 2, 30)]  # 30h ago is outside backfill
    api = FakeAPI(old)
    tr = Tracker(api, store, TrackerConfig(backfill_hours=24), clock=lambda: now)
    assert tr.sync_wallet(W) == 2

    api.activity = [trade(now + 5, "Down", 0.4, 7)] + old
    assert tr.sync_wallet(W) == 1  # overlap re-reads the newest stored row but does not duplicate it
    assert store.activity_count(W) == 3
    assert api.calls < 10  # stopped paging once it reached known history


def test_snapshots_and_follow_top(store):
    tr = Tracker(FakeAPI(), store, TrackerConfig(boards=[BoardSpec("DAY")], board_size=5, follow_top=2,
                                              activity_interval=0),
                 clock=lambda: 1000)
    tr.snapshot_all()
    assert store.db.execute("SELECT count(*) FROM leaderboard").fetchone()[0] == 5
    assert [t["name"] for t in store.traders()] == ["user0", "user1"]
    assert store.stats_history("0x" + "0" * 40, "ALL")[0]["rank_pnl"] == 7
    tr.run(cycles=2)  # loop terminates


def test_market_pnl_fees_and_pair_cost(store):
    rows = [trade(START + 10, "Up", 0.6, 100, fee=1.2), trade(START + 20, "Down", 0.35, 100),
            redeem(START + 400, "Up", 100)]
    store.insert_activity(W, rows, 0)
    mk = build_markets(store.activity(W))[SLUG]
    assert mk.winner == "Up"
    assert mk.fees == pytest.approx(1.2)
    assert mk.pair_cost == pytest.approx(0.95)
    assert mk.pnl == pytest.approx(100 - 60 - 1.2 - 35)


def test_winner_from_gamma_when_no_redeem(store):
    store.insert_activity(W, [trade(START + 10, "Down", 0.5, 10)], 0)
    markets = build_markets(store.activity(W))
    assert resolve_winners(markets, FakeAPI(), store, now=START + 1000) == 1
    assert markets[SLUG].winner == "Down"
    markets = build_markets(store.activity(W))
    assert resolve_winners(markets, None, store, now=START + 1000) == 0  # served from cache
    assert markets[SLUG].winner == "Down"


def test_fingerprint(store):
    rows = [trade(START + 30, "Up", 0.98, 100), trade(START + 60, "Up", 0.55, 50, fee=0.6),
            trade(START + 90, "Down", 0.2, 50, fee=0.4), redeem(START + 400, "Up", 150),
            {"timestamp": START + 500, "type": "TAKER_REBATE", "usdc_size": 3.0, "slug": "", "condition_id": ""}]
    store.insert_activity(W, rows, 0)

    def fetch(symbol, start, count):  # spot rises 0.1% after the open
        return [[(start + i) * 1000, "100", "0", "0", "100" if start + i <= START else "100.1"] for i in range(count)]

    fp = fingerprint(store, W, feed=BinanceFeed(store, fetch=fetch), now=START + 1000)
    assert fp.n_trades == 3 and fp.n_markets == 1 and fp.resolved == 1
    assert fp.taker_pct == pytest.approx(100 * 2 / 3)
    assert fp.resolved_pnl == pytest.approx(150 - (98 + 27.5 + 10) - 1.0)
    assert fp.income == {"TAKER_REBATE": 3.0}
    by = {b.label: b for b in fp.buckets}
    assert by["≥95¢"].won == 1.0 and by["<30¢"].won == 0.0
    assert by["≥95¢"].leading_pct == 100 and by["<30¢"].leading_pct == 0
    assert fp.leading_pct == pytest.approx(100 * (98 + 27.5) / (98 + 27.5 + 10))
