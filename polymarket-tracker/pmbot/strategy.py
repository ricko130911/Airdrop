"""Decision logic shared by the backtest and the live (paper) bot."""

from __future__ import annotations

from dataclasses import dataclass

from .model import LeadModel, State


@dataclass
class StrategyConfig:
    min_seconds_left: float = 3  # skip the very last seconds (fill + settlement risk)
    max_seconds_left: float = 120
    min_move_bps: float = 3.0  # Binance vs Chainlink basis guard
    min_edge: float = 0.004  # required (p_low - price - fee) per share, in dollars
    quantile: float = 0.10  # bootstrap quantile used for p_low
    fee_coef: float = 0.05  # taker fee per share = fee_coef * p * (1 - p)
    min_price: float = 0.80  # only buy when the market agrees it is likely (avoids adverse selection)
    max_price: float = 0.995
    kelly_fraction: float = 0.25
    max_stake_per_order: float = 50.0
    max_stake_per_market: float = 100.0
    min_order_shares: float = 5.0  # Polymarket orderMinSize
    cooldown_sec: float = 5.0  # between entries in the same market
    book_share: float = 0.5  # assume we only get this share of displayed size (latency)


def fee_per_share(price: float, cfg: StrategyConfig) -> float:
    return cfg.fee_coef * price * (1 - price)


@dataclass(frozen=True)
class Signal:
    side: str
    p: float
    p_low: float
    z: float
    move_bps: float
    seconds_left: float


@dataclass(frozen=True)
class OrderPlan:
    side: str
    limit_price: float  # worst price we accept (fill-and-kill)
    shares: float
    cost: float  # notional, excluding fee
    fee: float
    p_low: float

    @property
    def avg_price(self) -> float:
        return self.cost / self.shares

    @property
    def edge(self) -> float:
        """Expected profit per share at p_low, after fee."""
        return self.p_low - (self.cost + self.fee) / self.shares


def evaluate(state: State, model: LeadModel, cfg: StrategyConfig) -> tuple[Signal | None, str]:
    """Is there a side worth buying at all? Returns (signal, reason)."""
    if not cfg.min_seconds_left <= state.seconds_left <= cfg.max_seconds_left:
        return None, "di luar jendela waktu"
    if state.lead is None:
        return None, "harga sama dengan pembuka"
    if state.move_bps < cfg.min_move_bps:
        return None, f"gerak {state.move_bps:.1f}bp < {cfg.min_move_bps}bp"
    z = model.z(state)
    p_low = model.p_low(z, cfg.quantile)
    if p_low - cfg.min_price - fee_per_share(cfg.min_price, cfg) < cfg.min_edge:
        return None, f"p_low {p_low:.3f} terlalu rendah"
    return Signal(state.lead, model.p(z), p_low, z, state.move_bps, state.seconds_left), "ok"


def plan_order(signal: Signal, asks: list[tuple[float, float]], bankroll: float, spent_in_market: float,
               cfg: StrategyConfig) -> tuple[OrderPlan | None, str]:
    """Walk the ask side and take every level that still clears `min_edge`, within size limits."""
    asks = sorted((p, s) for p, s in asks if s > 0)
    if not asks:
        return None, "orderbook kosong"
    best = asks[0][0]
    unit = best + fee_per_share(best, cfg)
    kelly = max(0.0, (signal.p_low - unit) / (1 - unit)) if unit < 1 else 0.0
    budget = min(cfg.max_stake_per_order, cfg.max_stake_per_market - spent_in_market,
                 cfg.kelly_fraction * kelly * bankroll)
    if budget <= 0:
        return None, "budget/kelly nol"
    shares = cost = fee = 0.0
    limit = None
    for price, size in asks:
        if not cfg.min_price <= price <= cfg.max_price:
            if price > cfg.max_price:
                break
            continue
        fps = fee_per_share(price, cfg)
        if signal.p_low - price - fps < cfg.min_edge:
            break
        take = min(size * cfg.book_share, (budget - cost - fee) / (price + fps))
        if take <= 0:
            break
        shares, cost, fee, limit = shares + take, cost + take * price, fee + take * fps, price
    if limit is None:
        return None, f"ask {best:.3f} terlalu mahal untuk p_low {signal.p_low:.3f}"
    if shares < cfg.min_order_shares:
        return None, f"ukuran {shares:.1f} < minimum {cfg.min_order_shares}"
    return OrderPlan(signal.side, limit, shares, cost, fee, signal.p_low), "ok"


@dataclass
class RiskConfig:
    bankroll: float = 1000.0
    daily_loss_limit: float = 100.0
    max_open_exposure: float = 300.0
    max_consecutive_losses: int = 3
    pause_sec: float = 3600.0


class RiskManager:
    """Daily stop-loss, exposure cap and a pause after a losing streak."""

    def __init__(self, cfg: RiskConfig):
        self.cfg = cfg
        self.equity = cfg.bankroll
        self.open_exposure = 0.0
        self.day = None
        self.day_pnl = 0.0
        self.losing_streak = 0
        self.paused_until = 0.0

    def _roll(self, now: float) -> None:
        day = int(now // 86400)
        if day != self.day:
            self.day, self.day_pnl = day, 0.0

    def can_trade(self, now: float, cost: float = 0.0) -> tuple[bool, str]:
        self._roll(now)
        if now < self.paused_until:
            return False, f"jeda setelah {self.cfg.max_consecutive_losses} kali kalah beruntun"
        if self.day_pnl <= -self.cfg.daily_loss_limit:
            return False, "batas rugi harian tercapai"
        if self.open_exposure + cost > self.cfg.max_open_exposure:
            return False, "batas eksposur terbuka tercapai"
        return True, "ok"

    def opened(self, cost: float) -> None:
        self.open_exposure += cost

    def settled(self, now: float, cost: float, pnl: float) -> None:
        self._roll(now)
        self.open_exposure = max(0.0, self.open_exposure - cost)
        self.equity += pnl
        self.day_pnl += pnl
        self.losing_streak = self.losing_streak + 1 if pnl < 0 else 0
        if self.losing_streak >= self.cfg.max_consecutive_losses:
            self.paused_until = now + self.cfg.pause_sec
            self.losing_streak = 0
