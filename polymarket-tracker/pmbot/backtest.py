"""Replay closed markets second by second with the same strategy code as the live bot.

Liquidity proxy: the market trade feed lists taker fills only. A taker BUY of X at p
proves an ask of X at p existed; a taker SELL of the other side at q proves a bid
there, i.e. an ask of X at 1 - q (complementary matching). At second t the bot may
buy against such fills from [t - quote_age, t], paying `slippage` more, for at most
book_share of their size, and each fill is used once. Spot data is taken up to t - 1.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .model import LeadModel, SpotSeries, State
from .strategy import RiskConfig, RiskManager, StrategyConfig, evaluate, plan_order

OTHER = {"Up": "Down", "Down": "Up"}


@dataclass
class BacktestConfig:
    slippage: float = 0.01
    quote_age: int = 2


@dataclass
class Fill:
    slug: str
    ts: int
    side: str
    shares: float
    cost: float
    fee: float
    p: float
    p_low: float
    z: float
    move_bps: float
    seconds_left: float
    won: bool | None = None

    @property
    def avg_price(self) -> float:
        return self.cost / self.shares

    @property
    def pnl(self) -> float:
        return (self.shares if self.won else 0.0) - self.cost - self.fee


@dataclass
class BacktestResult:
    fills: list[Fill] = field(default_factory=list)
    markets_seen: int = 0
    equity: list[float] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)

    @property
    def pnl(self) -> float:
        return sum(f.pnl for f in self.fills)

    @property
    def cost(self) -> float:
        return sum(f.cost + f.fee for f in self.fills)

    @property
    def markets_traded(self) -> int:
        return len({f.slug for f in self.fills})

    @property
    def market_pnls(self) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for f in self.fills:
            out[f.slug] += f.pnl
        return out

    @property
    def max_drawdown(self) -> float:
        peak, dd = float("-inf"), 0.0
        for e in self.equity:
            peak = max(peak, e)
            dd = max(dd, peak - e)
        return dd


def asks_from_trades(trades, lo: int, side: str, t: int, used: set, cfg: BacktestConfig) -> list:
    """[(price, size, index)] evidence of asks for `side` at second t, from trades[lo:] up to t."""
    out = []
    for k in range(lo, len(trades)):
        ts, outcome, tside, price, size = trades[k]
        if ts > t:
            break
        if k in used or not price or not size:
            continue
        if outcome == side and tside == "BUY":
            ask = price
        elif outcome == OTHER.get(side) and tside == "SELL":
            ask = 1 - price
        else:
            continue
        out.append((round(ask + cfg.slippage, 4), size, k))
    return out


def run(markets, trades_of, spot: SpotSeries, model: LeadModel, strategy: StrategyConfig,
        risk: RiskConfig, bt: BacktestConfig | None = None) -> BacktestResult:
    """markets: rows with slug/start/window/winner/condition_id, oldest first.
    trades_of: condition_id -> [(ts, outcome, side, price, size)] sorted by ts."""
    bt = bt or BacktestConfig()
    rm = RiskManager(risk)
    res = BacktestResult(equity=[rm.equity])
    pending: list[tuple[int, list[Fill], float]] = []  # (settle_ts, fills, cost)

    for m in markets:
        start, end, slug = m["start"], m["start"] + m["window"], m["slug"]
        # settle everything that ended before this market starts
        for item in [p for p in pending if p[0] <= start]:
            pnl = sum(f.pnl for f in item[1])
            rm.settled(item[0], item[2], pnl)
            res.equity.append(rm.equity)
            pending.remove(item)
        ref = spot.open_at(start)
        trades = trades_of(m["condition_id"])
        if ref is None or not trades:
            res.skipped["data tidak lengkap"] += 1
            continue
        res.markets_seen += 1
        index = 0
        used: set = set()
        spent, last_entry = 0.0, -1e9
        market_fills: list[Fill] = []
        for t in range(int(end - strategy.max_seconds_left), int(end - strategy.min_seconds_left) + 1):
            while index < len(trades) and trades[index][0] < t - bt.quote_age:
                index += 1
            if t - last_entry < strategy.cooldown_sec:
                continue
            price, sigma = spot.close_at(t - 1), spot.sigma(t - 1)
            if price is None or sigma is None:
                continue
            signal, reason = evaluate(State(ref, price, sigma, end - t), model, strategy)
            if signal is None:
                continue
            asks = asks_from_trades(trades, index, signal.side, t, used, bt)
            if not asks:
                res.skipped["tidak ada likuiditas"] += 1
                continue
            plan, reason = plan_order(signal, [(p, s) for p, s, _ in asks], rm.equity, spent, strategy)
            if plan is None:
                res.skipped[reason.split(" ")[0]] += 1
                continue
            ok, why = rm.can_trade(t, plan.cost + plan.fee)
            if not ok:
                res.skipped[why] += 1
                continue
            used.update(k for p, _, k in asks if p <= plan.limit_price)  # each fill is used once
            fill = Fill(slug, t, plan.side, plan.shares, plan.cost, plan.fee, signal.p, signal.p_low, signal.z,
                        signal.move_bps, signal.seconds_left, won=plan.side == m["winner"])
            market_fills.append(fill)
            res.fills.append(fill)
            spent += plan.cost + plan.fee
            rm.opened(plan.cost + plan.fee)
            last_entry = t
        if market_fills:
            pending.append((end, market_fills, spent))
    for settle_ts, fills, cost in pending:
        rm.settled(settle_ts, cost, sum(f.pnl for f in fills))
        res.equity.append(rm.equity)
    return res
