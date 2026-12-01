"""Up/Down hedge-arbitrage bot for OmenX-style prediction markets."""

from .arb import HedgePlan, break_even_price_sum, edge_ratio, plan_hedge
from .bot import ArbBot, BotConfig
from .fees import NO_FEES, OMENX_FEES, FeeModel

__all__ = [
    "ArbBot", "BotConfig", "FeeModel", "HedgePlan", "NO_FEES", "OMENX_FEES",
    "break_even_price_sum", "edge_ratio", "plan_hedge",
]
