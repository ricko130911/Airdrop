"""The arbitrage bot: scan quotes, trade only fee-adjusted risk-free hedges."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal

from .arb import HedgePlan, plan_hedge
from .exchange import Exchange, Fill, OrderRejected, Quote, Side
from .fees import OMENX_FEES, ZERO, FeeModel

log = logging.getLogger("omenx_arb")


@dataclass
class BotConfig:
    budget_per_trade: Decimal = Decimal("100")  # total over both legs
    min_stake: Decimal = Decimal("2")  # OmenX chips: $2-$50 per order
    max_stake: Decimal = Decimal("50")
    min_profit: Decimal = Decimal("0.05")  # guaranteed USD per hedge
    min_roi: Decimal = Decimal("0.002")
    max_trades: int | None = None
    dry_run: bool = True  # log plans, send no orders
    halt_on_unhedged: bool = True  # stop if only one leg filled
    require_profit: bool = True  # False = naive "always buy both" (demo only)


@dataclass
class TradeRecord:
    market_id: str
    plan: HedgePlan
    status: str  # hedged | unhedged | rejected | dry_run
    fills: list[Fill] = field(default_factory=list)
    strike_mismatch: bool = False
    payout: Decimal | None = None  # set once settled

    @property
    def cost(self) -> Decimal:
        return sum((f.stake for f in self.fills), ZERO)


@dataclass
class BotStats:
    quotes_seen: int = 0
    opportunities: int = 0
    hedged: int = 0
    rejected: int = 0
    unhedged: int = 0
    strike_mismatches: int = 0
    capital_deployed: Decimal = ZERO
    expected_profit: Decimal = ZERO  # sum of guaranteed profit of hedged trades


class ArbBot:
    def __init__(self, exchange: Exchange, fees: FeeModel = OMENX_FEES, config: BotConfig | None = None):
        self.exchange, self.fees = exchange, fees
        self.config = config or BotConfig()
        self.stats = BotStats()
        self.halted = False
        self._pool = ThreadPoolExecutor(max_workers=2)

    def evaluate(self, quote: Quote) -> HedgePlan | None:
        cfg = self.config
        plan = plan_hedge(
            quote.up_price, quote.down_price, cfg.budget_per_trade, self.fees,
            cfg.min_stake, cfg.max_stake, quote.up_liquidity, quote.down_liquidity,
        )
        if plan is None:
            return None
        if cfg.require_profit and (plan.guaranteed_profit < cfg.min_profit or plan.roi < cfg.min_roi):
            return None
        return plan

    def execute(self, market_id: str, plan: HedgePlan) -> TradeRecord:
        if self.config.dry_run:
            log.info("[DRY RUN] %s: would stake %s Up @ %s + %s Down @ %s, guaranteed %+.2f",
                     market_id, plan.up_stake, plan.up_price, plan.down_stake, plan.down_price,
                     plan.guaranteed_profit)
            return TradeRecord(market_id, plan, "dry_run")

        # Fire both legs at once to keep the gap between them (and strike drift) small.
        futures = {
            Side.UP: self._pool.submit(self.exchange.buy, market_id, Side.UP, plan.up_stake, plan.up_price),
            Side.DOWN: self._pool.submit(self.exchange.buy, market_id, Side.DOWN, plan.down_stake, plan.down_price),
        }
        fills, errors = [], []
        for side, fut in futures.items():
            try:
                fills.append(fut.result())
            except OrderRejected as exc:
                errors.append(f"{side.value}: {exc}")

        if not fills:
            self.stats.rejected += 1
            log.warning("%s: both legs rejected (%s)", market_id, "; ".join(errors))
            return TradeRecord(market_id, plan, "rejected")

        self.stats.capital_deployed += sum(f.stake for f in fills)
        if len(fills) == 1:
            self.stats.unhedged += 1
            log.error("%s: UNHEDGED - only %s filled (%s)", market_id, fills[0].side.value, "; ".join(errors))
            if self.config.halt_on_unhedged:
                self.halted = True
                log.error("Bot halted: resolve the open leg manually before restarting.")
            return TradeRecord(market_id, plan, "unhedged", fills)

        opens = {f.open_index for f in fills}
        mismatch = None not in opens and len(opens) > 1
        if mismatch:
            self.stats.strike_mismatches += 1
            log.warning("%s: legs opened at different index values %s - not a clean hedge",
                        market_id, sorted(opens))
        self.stats.hedged += 1
        self.stats.expected_profit += plan.guaranteed_profit
        log.info("%s: hedged %s Up @ %s + %s Down @ %s, guaranteed %+.2f (%.2f%%)",
                 market_id, plan.up_stake, plan.up_price, plan.down_stake, plan.down_price,
                 plan.guaranteed_profit, plan.roi * 100)
        return TradeRecord(market_id, plan, "hedged", fills, mismatch)

    def step(self) -> list[TradeRecord]:
        records = []
        for market_id in self.exchange.market_ids():
            if self.halted or self._trade_limit_reached():
                break
            quote = self.exchange.quote(market_id)
            self.stats.quotes_seen += 1
            plan = self.evaluate(quote)
            if plan is None:
                continue
            self.stats.opportunities += 1
            records.append(self.execute(market_id, plan))
        return records

    def run(self, iterations: int | None = None, interval: float = 1.0) -> None:
        n = 0
        while not self.halted and not self._trade_limit_reached() and (iterations is None or n < iterations):
            self.step()
            n += 1
            time.sleep(interval)

    def close(self) -> None:
        self._pool.shutdown(wait=True)

    def _trade_limit_reached(self) -> bool:
        cap = self.config.max_trades
        return cap is not None and self.stats.hedged + self.stats.unhedged >= cap
