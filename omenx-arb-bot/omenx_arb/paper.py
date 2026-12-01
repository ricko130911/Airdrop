"""Paper (simulated) exchanges for testing the bot without real money."""

from __future__ import annotations

import itertools
import random
import threading
from decimal import Decimal

from .exchange import Exchange, Fill, OrderRejected, Quote, Side
from .fees import ONE, ZERO, D, FeeModel


def _price(x: float) -> Decimal:
    return Decimal(str(round(x, 3)))


class PaperExchange(Exchange):
    def __init__(self, seed: int | None = None):
        self.rng = random.Random(seed)
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    def _order_id(self) -> str:
        return f"{self.name}-{next(self._ids)}"

    def settle(self, fills: list[Fill], fees: FeeModel) -> Decimal:
        """Resolve one hedge's legs and return the total net payout."""
        raise NotImplementedError


class PaperModelExchange(PaperExchange):
    """Imitates OmenX on-demand BTC Up/Down.

    * House-priced: Up + Down = 1.00, each side clamped to 40-60c.
    * Unlimited size at the quoted price.
    * Each order is measured from the index at its own placement, so with
      probability `tick_prob` the index moves before a leg is stamped and
      the two legs end up with different opening prices.
    """

    name = "paper-omenx"

    def __init__(self, seed=None, tick_prob=0.15, tick_std=3.0, settle_std=45.0, start_index=95_000.0):
        super().__init__(seed)
        self.tick_prob, self.tick_std, self.settle_std = tick_prob, tick_std, settle_std
        self.index = start_index
        self.up_price = Decimal("0.5")

    def market_ids(self) -> list[str]:
        return ["BTC-30s"]

    def quote(self, market_id: str) -> Quote:
        with self._lock:
            self.index += self.rng.gauss(0, self.tick_std)
            self.up_price = _price(min(0.60, max(0.40, 0.5 + self.rng.gauss(0, 0.03))))
            return Quote(market_id, self.up_price, ONE - self.up_price)

    def buy(self, market_id, side, stake, limit_price) -> Fill:
        with self._lock:
            if self.rng.random() < self.tick_prob:
                self.index += self.rng.gauss(0, self.tick_std)
            price = self.up_price if side is Side.UP else ONE - self.up_price
            if price > D(limit_price):
                raise OrderRejected(f"{side.value} price {price} above limit {limit_price}")
            open_index = Decimal(str(round(self.index, 2)))
            return Fill(market_id, side, D(stake), price, self._order_id(), open_index)

    def settle(self, fills, fees) -> Decimal:
        # All legs were opened together with the same duration -> one shared close.
        close = fills[0].open_index + Decimal(str(round(self.rng.gauss(0, self.settle_std), 2)))
        total = ZERO
        for f in fills:
            won = close > f.open_index if f.side is Side.UP else close < f.open_index
            # Tie (close == open) rule is not published; treated as a loss here.
            if won:
                total += fees.net_payout(f.stake, f.price)
        return total


class PaperOrderbookExchange(PaperExchange):
    """HYPOTHETICAL venue where Up and Down asks come from different sellers.

    Normally Up ask + Down ask is 1.00-1.04 (spread). With probability
    `dislocation_prob` the asks dislocate and sum to 0.92-0.99. This exists to
    exercise the bot's profitable path; it says nothing about whether such
    prices ever appear on OmenX.
    """

    name = "paper-orderbook"

    def __init__(self, seed=None, dislocation_prob=0.03, reject_prob=0.02,
                 markets=("BTC-UPDOWN-15m", "ETH-UPDOWN-15m", "SOL-UPDOWN-15m")):
        super().__init__(seed)
        self.dislocation_prob, self.reject_prob = dislocation_prob, reject_prob
        self._markets = list(markets)
        self._fair: dict[str, float] = {}
        self._quotes: dict[str, Quote] = {}

    def market_ids(self) -> list[str]:
        return list(self._markets)

    def quote(self, market_id: str) -> Quote:
        with self._lock:
            fair = self.rng.uniform(0.3, 0.7)
            if self.rng.random() < self.dislocation_prob:
                total = self.rng.uniform(0.92, 0.99)
            else:
                total = self.rng.uniform(1.00, 1.04)
            half_gap = (total - 1) / 2
            q = Quote(
                market_id,
                _price(fair + half_gap),
                _price(1 - fair + half_gap),
                Decimal(str(round(self.rng.uniform(5, 120), 2))),
                Decimal(str(round(self.rng.uniform(5, 120), 2))),
            )
            self._fair[market_id], self._quotes[market_id] = fair, q
            return q

    def buy(self, market_id, side, stake, limit_price) -> Fill:
        with self._lock:
            q = self._quotes[market_id]
            price, depth = (q.up_price, q.up_liquidity) if side is Side.UP else (q.down_price, q.down_liquidity)
            if self.rng.random() < self.reject_prob:
                raise OrderRejected(f"{side.value} ask moved before fill")
            if price > D(limit_price) or D(stake) > depth:
                raise OrderRejected(f"{side.value} not fillable at {limit_price}")
            return Fill(market_id, side, D(stake), price, self._order_id())

    def settle(self, fills, fees) -> Decimal:
        up_wins = self.rng.random() < self._fair[fills[0].market_id]
        total = ZERO
        for f in fills:
            if (f.side is Side.UP) == up_wins:
                total += fees.net_payout(f.stake, f.price)
        return total
