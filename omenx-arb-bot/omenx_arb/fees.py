"""OmenX fee and payout model.

Source: public coverage of OmenX's 30-second BTC Up/Down markets (Nov 2026):
  * 0.4% entry fee on the stake,
  * payout = (stake - entry fee) / price, rounded down to the cent,
  * 5% of the profit (payout - stake) is deducted on a winning call.

Published worked example: $50.00 on Up at 53.0c -> $0.20 fee, $49.80 / 0.53
= $93.96 payout, $43.96 profit, $2.20 deducted -> $91.76 net.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
ZERO = Decimal("0")
ONE = Decimal("1")


def D(value) -> Decimal:
    """Convert to Decimal without float artefacts (0.1 -> Decimal('0.1'))."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def cents_floor(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_FLOOR)


def cents_round(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FeeModel:
    entry_fee: Decimal = Decimal("0.004")
    win_commission: Decimal = Decimal("0.05")

    def gross_payout(self, stake, price) -> Decimal:
        """Payout of a winning position before the profit commission."""
        stake, price = D(stake), D(price)
        if not ZERO < price < ONE:
            raise ValueError(f"price must be between 0 and 1, got {price}")
        return cents_floor(stake * (ONE - self.entry_fee) / price)

    def commission(self, stake, price) -> Decimal:
        profit = self.gross_payout(stake, price) - D(stake)
        return cents_round(profit * self.win_commission) if profit > 0 else ZERO

    def net_payout(self, stake, price) -> Decimal:
        """What lands in the wallet if this side wins. A losing side pays 0."""
        return self.gross_payout(stake, price) - self.commission(stake, price)

    def payout_multiplier(self, price) -> Decimal:
        """Net payout per $1 staked if this side wins (ignoring cent rounding)."""
        gross = (ONE - self.entry_fee) / D(price)
        if gross <= ONE:
            return gross
        return gross - (gross - ONE) * self.win_commission


OMENX_FEES = FeeModel()
NO_FEES = FeeModel(entry_fee=ZERO, win_commission=ZERO)
