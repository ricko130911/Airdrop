"""Up/Down hedge maths: is buying both sides a risk-free profit?

Stake s_up on Up at price p_up and s_down on Down at price p_down. Exactly one
side wins, so the payout is s_up * m_up (Up wins) or s_down * m_down (Down
wins), where m is FeeModel.payout_multiplier. Equalising both outcomes gives a
guaranteed payout per $1 of capital of

    1 / (1/m_up + 1/m_down)

so a fee-adjusted risk-free hedge exists only when 1/m_up + 1/m_down < 1.
With OmenX fees and Up + Down = 1.00 that sum is about 1.03: every hedge
loses roughly 2.8% no matter what the prices are.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .fees import CENT, OMENX_FEES, ONE, D, FeeModel, cents_floor


@dataclass(frozen=True)
class HedgePlan:
    up_price: Decimal
    down_price: Decimal
    up_stake: Decimal
    down_stake: Decimal
    payout_if_up: Decimal
    payout_if_down: Decimal

    @property
    def cost(self) -> Decimal:
        return self.up_stake + self.down_stake

    @property
    def guaranteed_payout(self) -> Decimal:
        return min(self.payout_if_up, self.payout_if_down)

    @property
    def guaranteed_profit(self) -> Decimal:
        return self.guaranteed_payout - self.cost

    @property
    def roi(self) -> Decimal:
        return self.guaranteed_profit / self.cost

    @property
    def profitable(self) -> bool:
        return self.guaranteed_profit > 0


def edge_ratio(up_price, down_price, fees: FeeModel = OMENX_FEES) -> Decimal:
    """1/m_up + 1/m_down. Below 1 = arbitrage exists; the gap is the max ROI."""
    return ONE / fees.payout_multiplier(up_price) + ONE / fees.payout_multiplier(down_price)


def break_even_price_sum(fees: FeeModel = OMENX_FEES) -> Decimal:
    """Largest Up + Down (equal prices) that still leaves a risk-free profit."""
    c, f = fees.win_commission, fees.entry_fee
    return 2 * (ONE - c) * (ONE - f) / (2 - c)


def plan_hedge(
    up_price,
    down_price,
    budget,
    fees: FeeModel = OMENX_FEES,
    min_stake=Decimal("2"),
    max_stake=Decimal("50"),
    up_liquidity=None,
    down_liquidity=None,
) -> HedgePlan | None:
    """Best whole-cent split of `budget` across both sides.

    Each leg must be within [min_stake, max_stake] (OmenX chips are $2-$50)
    and within the liquidity available at the quoted price. Returns the plan
    with the highest guaranteed profit (or smallest loss), or None when no
    valid split exists.
    """
    up_price, down_price, budget = D(up_price), D(down_price), D(budget)
    min_stake, max_stake = D(min_stake), D(max_stake)
    cap_up = min(max_stake, D(up_liquidity)) if up_liquidity is not None else max_stake
    cap_down = min(max_stake, D(down_liquidity)) if down_liquidity is not None else max_stake

    m_up, m_down = fees.payout_multiplier(up_price), fees.payout_multiplier(down_price)
    w_up = m_down / (m_up + m_down)  # share of capital on Up that equalises outcomes
    w_down = ONE - w_up
    total = min(budget, cap_up / w_up, cap_down / w_down)
    base_up, base_down = cents_floor(total * w_up), cents_floor(total * w_down)

    best: HedgePlan | None = None
    for du in range(-3, 4):
        for dd in range(-3, 4):
            s_up, s_down = base_up + du * CENT, base_down + dd * CENT
            if not (min_stake <= s_up <= cap_up and min_stake <= s_down <= cap_down):
                continue
            if s_up + s_down > budget:
                continue
            plan = HedgePlan(
                up_price=up_price,
                down_price=down_price,
                up_stake=s_up,
                down_stake=s_down,
                payout_if_up=fees.net_payout(s_up, up_price),
                payout_if_down=fees.net_payout(s_down, down_price),
            )
            if best is None or (plan.guaranteed_profit, -plan.cost) > (best.guaranteed_profit, -best.cost):
                best = plan
    return best
