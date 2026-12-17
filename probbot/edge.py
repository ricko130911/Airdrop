"""Turn a model probability and a market price into a trade decision."""
from __future__ import annotations

from dataclasses import dataclass

from .fees import DEFAULT_FEE_EXPONENT, taker_fee_per_share

MAX_BUY_PRICE = 0.99  # above this there is nothing left to win


@dataclass(frozen=True)
class CostModel:
    slippage: float = 0.01  # added to the quoted price: half the spread plus impact
    safety_margin: float = 0.02  # minimum expected profit per share after all costs


@dataclass(frozen=True)
class Signal:
    side: str  # "YES" or "NO"
    prob_win: float  # model probability that this side wins
    buy_price: float  # price per share incl. slippage, excl. fee
    fee_per_share: float
    edge: float  # prob_win - cost_per_share = expected profit per share

    @property
    def cost_per_share(self) -> float:
        return self.buy_price + self.fee_per_share


def _side(side: str, prob_win: float, quoted: float, fee_rate: float, fee_exponent: float,
          costs: CostModel) -> Signal | None:
    buy = quoted + costs.slippage
    if not 0.0 < buy <= MAX_BUY_PRICE:
        return None
    fee = taker_fee_per_share(buy, fee_rate, fee_exponent)
    return Signal(side, prob_win, buy, fee, prob_win - (buy + fee))


def evaluate(p_model: float, p_market: float, fee_rate: float, costs: CostModel = CostModel(),
             fee_exponent: float = DEFAULT_FEE_EXPONENT) -> Signal | None:
    """Best side to buy, or None when neither side clears the safety margin.

    Both probabilities are for the YES outcome. Buying NO at the complementary price
    stands in for selling YES. The fee is the official taker formula
    ``rate * (p * (1 - p)) ** exponent`` per share, at the price paid.
    """
    candidates = (
        _side("YES", p_model, p_market, fee_rate, fee_exponent, costs),
        _side("NO", 1.0 - p_model, 1.0 - p_market, fee_rate, fee_exponent, costs),
    )
    best = max((c for c in candidates if c is not None), key=lambda s: s.edge, default=None)
    if best is None or best.edge <= costs.safety_margin:
        return None
    return best
