from decimal import Decimal

import pytest

from omenx_arb.arb import break_even_price_sum, edge_ratio, plan_hedge
from omenx_arb.fees import NO_FEES, OMENX_FEES

D = Decimal


def test_published_worked_example():
    # $50.00 on Up at 53.0c -> $93.96 gross, $2.20 deducted, $91.76 net.
    assert OMENX_FEES.gross_payout(50, "0.53") == D("93.96")
    assert OMENX_FEES.commission(50, "0.53") == D("2.20")
    assert OMENX_FEES.net_payout(50, "0.53") == D("91.76")


@pytest.mark.parametrize("cents", range(40, 61))
def test_model_priced_hedge_always_loses(cents):
    up = D(cents) / 100
    plan = plan_hedge(up, 1 - up, 100)
    assert plan is not None
    assert not plan.profitable
    assert plan.roi < D("-0.025")  # at least ~2.5% guaranteed loss
    assert edge_ratio(up, 1 - up) > 1


def test_without_fees_hedge_is_break_even_at_best():
    plan = plan_hedge("0.5", "0.5", 100, NO_FEES)
    assert plan.guaranteed_profit == 0


def test_dislocated_prices_are_profitable():
    plan = plan_hedge("0.45", "0.47", 100)  # sum 92c
    assert plan.profitable
    assert plan.guaranteed_profit == min(plan.payout_if_up, plan.payout_if_down) - plan.cost
    assert edge_ratio("0.45", "0.47") < 1


def test_break_even_sum():
    be = break_even_price_sum()
    assert D("0.970") < be < D("0.971")
    x = be / 2
    assert not plan_hedge(x + D("0.002"), x + D("0.002"), 100).profitable
    assert plan_hedge(x - D("0.005"), x - D("0.005"), 100).profitable


def test_stake_limits_and_liquidity():
    plan = plan_hedge("0.45", "0.47", 1000)
    assert plan.up_stake <= 50 and plan.down_stake <= 50
    plan = plan_hedge("0.45", "0.47", 1000, up_liquidity=10)
    assert plan.up_stake <= 10
    assert plan_hedge("0.45", "0.47", 3) is None  # can't fund two $2 legs
