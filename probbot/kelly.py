"""Fractional Kelly sizing for a binary contract that pays 1 USDC if it wins."""
from __future__ import annotations


def kelly_fraction(prob_win: float, cost_per_share: float) -> float:
    """Full-Kelly fraction of bankroll to spend on a contract that costs
    ``cost_per_share`` (price + fee) and pays 1 with probability ``prob_win``.

    With net odds b = (1 - c) / c, Kelly's (b*p - q) / b simplifies to (p - c) / (1 - c).
    """
    if not 0.0 < cost_per_share < 1.0:
        return 0.0
    return max(0.0, (prob_win - cost_per_share) / (1.0 - cost_per_share))


def stake_size(
    bankroll: float,
    prob_win: float,
    cost_per_share: float,
    fraction: float = 0.25,
    max_fraction: float = 0.05,
) -> float:
    """USDC to spend: ``fraction`` of full Kelly, capped at ``max_fraction`` of bankroll."""
    if bankroll <= 0:
        return 0.0
    return bankroll * min(fraction * kelly_fraction(prob_win, cost_per_share), max_fraction)
