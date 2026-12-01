"""Run the bot against a paper exchange and settle every position."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal

from .bot import ArbBot, BotConfig, BotStats, TradeRecord
from .fees import OMENX_FEES, ZERO, FeeModel
from .paper import PaperExchange


@dataclass
class SimResult:
    stats: BotStats
    records: list[TradeRecord] = field(default_factory=list)
    realized_pnl: Decimal = ZERO
    both_lost: int = 0  # strike mismatch: price ended between the two opens
    both_won: int = 0
    halted: bool = False

    @property
    def settled(self) -> list[TradeRecord]:
        return [r for r in self.records if r.payout is not None]


def simulate(exchange: PaperExchange, config: BotConfig, steps: int, fees: FeeModel = OMENX_FEES) -> SimResult:
    bot = ArbBot(exchange, fees, replace(config, dry_run=False))
    result = SimResult(bot.stats)
    try:
        for _ in range(steps):
            if bot.halted:
                break
            for rec in bot.step():
                if not rec.fills:
                    continue
                rec.payout = exchange.settle(rec.fills, fees)
                result.realized_pnl += rec.payout - rec.cost
                result.records.append(rec)
                if rec.status == "hedged":
                    if rec.payout == 0:
                        result.both_lost += 1
                    elif rec.payout > max(rec.plan.payout_if_up, rec.plan.payout_if_down):
                        result.both_won += 1
    finally:
        bot.close()
    result.halted = bot.halted
    return result
