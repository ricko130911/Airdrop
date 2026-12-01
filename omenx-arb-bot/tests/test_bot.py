from decimal import Decimal

from omenx_arb.bot import ArbBot, BotConfig
from omenx_arb.exchange import Exchange, Fill, OrderRejected, Quote, Side
from omenx_arb.paper import PaperModelExchange, PaperOrderbookExchange
from omenx_arb.sim import simulate

D = Decimal


def test_safe_bot_never_trades_model_priced_market():
    res = simulate(PaperModelExchange(seed=7), BotConfig(), steps=1000)
    assert res.stats.quotes_seen == 1000
    assert res.stats.hedged == 0
    assert res.realized_pnl == 0


def test_naive_bot_loses_on_model_priced_market():
    res = simulate(PaperModelExchange(seed=7), BotConfig(require_profit=False), steps=500)
    assert res.stats.hedged == 500
    assert res.realized_pnl < 0
    assert res.stats.strike_mismatches > 0


def test_safe_bot_profits_on_dislocated_orderbook():
    ex = PaperOrderbookExchange(seed=3, dislocation_prob=0.05, reject_prob=0.0)
    res = simulate(ex, BotConfig(), steps=1000)
    assert res.stats.hedged > 0
    assert res.stats.unhedged == 0
    assert res.realized_pnl > 0
    # Every settled hedge pays at least what was guaranteed.
    for rec in res.settled:
        assert rec.payout - rec.cost >= rec.plan.guaranteed_profit


class OneLegExchange(Exchange):
    name = "one-leg"

    def market_ids(self):
        return ["M1", "M2"]

    def quote(self, market_id):
        return Quote(market_id, D("0.45"), D("0.47"))

    def buy(self, market_id, side, stake, limit_price):
        if side is Side.DOWN:
            raise OrderRejected("down leg failed")
        return Fill(market_id, side, stake, limit_price, "1")


def test_dry_run_sends_no_orders():
    class Boom(OneLegExchange):
        def buy(self, *a, **k):
            raise AssertionError("order sent in dry run")

    bot = ArbBot(Boom(), config=BotConfig(dry_run=True))
    records = bot.step()
    bot.close()
    assert len(records) == 2 and all(r.status == "dry_run" for r in records)


def test_unhedged_leg_halts_bot():
    bot = ArbBot(OneLegExchange(), config=BotConfig(dry_run=False))
    records = bot.step()
    bot.close()
    assert [r.status for r in records] == ["unhedged"]  # M2 never traded
    assert bot.halted and bot.stats.unhedged == 1
