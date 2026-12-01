"""Exchange interface the bot trades through, plus the (not yet possible) live OmenX adapter."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class Side(str, Enum):
    UP = "UP"
    DOWN = "DOWN"


@dataclass(frozen=True)
class Quote:
    market_id: str
    up_price: Decimal
    down_price: Decimal
    # Max stake (USD) fillable at the quoted price; None = house-priced, no depth limit.
    up_liquidity: Decimal | None = None
    down_liquidity: Decimal | None = None


@dataclass(frozen=True)
class Fill:
    market_id: str
    side: Side
    stake: Decimal
    price: Decimal
    order_id: str
    # Index value the position is measured from. On OmenX every order is timed
    # from its own placement, so two legs can end up with different strikes.
    open_index: Decimal | None = None


class OrderRejected(Exception):
    pass


class Exchange(ABC):
    name = "exchange"

    @abstractmethod
    def market_ids(self) -> list[str]: ...

    @abstractmethod
    def quote(self, market_id: str) -> Quote: ...

    @abstractmethod
    def buy(self, market_id: str, side: Side, stake: Decimal, limit_price: Decimal) -> Fill:
        """Stake `stake` USD on `side`. Must raise OrderRejected rather than fill above limit_price."""


class OmenXLiveExchange(Exchange):
    """Placeholder for real trading on OmenX.

    As of Dec 2026 OmenX publishes no trading API, SDK or contract addresses,
    so there is nothing reliable to code against. Filling this in needs:
      * the quote endpoint for a market (Up/Down price, ideally depth),
      * the order endpoint and its auth (API key or wallet/EIP-712 signature),
      * how each fill reports its opening index and settlement.
    Implement market_ids/quote/buy with those and the bot runs unchanged.
    """

    name = "omenx-live"

    def __init__(self, *args, **kwargs):
        raise NotImplementedError(
            "OmenX has no public trading API yet. Provide the API docs (or captured "
            "requests from the web app) to implement OmenXLiveExchange."
        )

    def market_ids(self) -> list[str]:  # pragma: no cover
        raise NotImplementedError

    def quote(self, market_id: str) -> Quote:  # pragma: no cover
        raise NotImplementedError

    def buy(self, market_id, side, stake, limit_price) -> Fill:  # pragma: no cover
        raise NotImplementedError
