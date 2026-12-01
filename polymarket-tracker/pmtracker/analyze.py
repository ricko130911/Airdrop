"""Turn a trader's recorded activity into a strategy fingerprint.

* `usdc_size` of a trade is what actually moved, fee included. Notional is
  size x price; the difference is the taker fee (Polymarket crypto Up/Down:
  ~5% x price x (1 - price) per share). Fills with no fee were maker fills.
* PnL per market = cash flow (-buys +sells +merges -splits) + winning shares
  still held, i.e. after fees. Rebates/rewards are reported separately.
* Winners come from the trader's own REDEEM rows, else the Gamma API (cached).
"""

from __future__ import annotations

import json
import logging
import re
import statistics as st
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .api import ApiError, PolymarketAPI
from .prices import SYMBOLS, BinanceFeed, price_at
from .store import Store

log = logging.getLogger("pmtracker")

SLUG_RE = re.compile(r"^(?P<asset>[a-z0-9]+)-updown-(?P<n>\d+)(?P<unit>[mhd])-(?P<start>\d{9,11})$")
UNIT_SEC = {"m": 60, "h": 3600, "d": 86400}
TIMING_LABELS = ["sebelum mulai", "0-20%", "20-40%", "40-60%", "60-80%", "80-100%", "setelah selesai"]
INCOME_TYPES = ("REWARD", "MAKER_REBATE", "TAKER_REBATE")
PRICE_BUCKETS = [(0.0, 0.3, "<30¢"), (0.3, 0.5, "30-50¢"), (0.5, 0.7, "50-70¢"),
                 (0.7, 0.9, "70-90¢"), (0.9, 0.95, "90-95¢"), (0.95, 1.01, "≥95¢")]
TAKER_FEE_MIN = 1e-4  # fee/notional above this = taker fill


def parse_updown_slug(slug: str | None) -> tuple[str, int, int] | None:
    """'btc-updown-5m-1796095200' -> ('btc-5m', 1796095200, 300)."""
    m = SLUG_RE.match(slug or "")
    if not m:
        return None
    return f"{m['asset']}-{m['n']}{m['unit']}", int(m["start"]), int(m["n"]) * UNIT_SEC[m["unit"]]


def family_of(slug: str | None) -> str:
    parsed = parse_updown_slug(slug)
    return parsed[0] if parsed else (slug or "?").rsplit("-", 1)[0]


def bucket_of(price: float) -> str:
    return next((label for lo, hi, label in PRICE_BUCKETS if lo <= price < hi), PRICE_BUCKETS[-1][2])


@dataclass
class Fill:
    ts: int
    outcome: str
    side: str
    price: float
    size: float
    fee: float

    @property
    def notional(self) -> float:
        return self.size * self.price


@dataclass
class Market:
    slug: str
    start: int | None = None
    window: int | None = None
    bought: dict = field(default_factory=lambda: defaultdict(lambda: [0.0, 0.0]))  # outcome -> [shares, notional]
    net: dict = field(default_factory=lambda: defaultdict(float))  # outcome -> shares held
    cash: float = 0.0  # after fees
    fees: float = 0.0
    fills: list = field(default_factory=list)
    winner: str | None = None

    @property
    def both_sides(self) -> bool:
        return sum(1 for v in self.bought.values() if v[0] > 0) >= 2

    @property
    def pair_cost(self) -> float | None:
        """Average Up price + average Down price (before fees)."""
        if not self.both_sides:
            return None
        return sum(notional / shares for shares, notional in self.bought.values() if shares > 0)

    @property
    def hedge_ratio(self) -> float | None:
        sizes = [v[0] for v in self.bought.values() if v[0] > 0]
        return min(sizes) / max(sizes) if len(sizes) >= 2 else None

    @property
    def heavier(self) -> str | None:
        return max(self.bought, key=lambda o: self.bought[o][0]) if self.bought else None

    @property
    def cost(self) -> float:
        return sum(v[1] for v in self.bought.values()) + self.fees

    @property
    def pnl(self) -> float | None:
        return None if self.winner is None else self.cash + self.net.get(self.winner, 0.0)


def build_markets(rows) -> dict[str, Market]:
    markets: dict[str, Market] = {}
    for r in rows:
        if r["type"] in INCOME_TYPES or not (r["slug"] or r["condition_id"]):
            continue
        slug = r["slug"] or r["condition_id"]
        mk = markets.get(slug)
        if mk is None:
            parsed = parse_updown_slug(slug)
            mk = markets[slug] = Market(slug, *(parsed[1:] if parsed else (None, None)))
        kind, outcome = r["type"], r["outcome"]
        size, usdc = r["size"] or 0.0, r["usdc_size"] or 0.0
        if kind == "TRADE":
            price = r["price"] or 0.0
            notional = size * price
            if r["side"] == "BUY":
                paid = usdc or notional
                fee = max(0.0, paid - notional)
                mk.bought[outcome][0] += size
                mk.bought[outcome][1] += notional
                mk.net[outcome] += size
                mk.cash -= paid
            else:
                received = usdc or notional
                fee = max(0.0, notional - received)
                mk.net[outcome] -= size
                mk.cash += received
            mk.fees += fee
            mk.fills.append(Fill(r["ts"], outcome, r["side"], price, size, fee))
        elif kind == "MERGE":  # pairs -> $1 each
            for o in list(mk.net):
                mk.net[o] -= size
            mk.cash += usdc or size
        elif kind == "SPLIT":  # $1 -> one share of each outcome
            for o in list(mk.bought):
                mk.net[o] += size
            mk.cash -= usdc or size
        elif kind == "REDEEM" and usdc > 0 and outcome:
            mk.winner = outcome
    return markets


def resolve_winners(markets: dict[str, Market], api: PolymarketAPI | None, store: Store, now: int,
                    max_lookups: int = 2000) -> int:
    """Fill Market.winner from the cache / Gamma API for markets that have ended."""
    looked = 0
    for mk in markets.values():
        if mk.winner or mk.start is None or now < mk.start + mk.window + 60:
            continue
        cached = store.market(mk.slug)
        if cached and cached["closed"]:
            mk.winner = cached["winner"]
            continue
        if api is None or looked >= max_lookups:
            continue
        looked += 1
        try:
            market = api.market_by_slug(mk.slug)
        except ApiError as exc:
            log.warning("resolve %s failed: %s", mk.slug, exc)
            continue
        if not market:
            continue
        outcomes = json.loads(market.get("outcomes") or "[]")
        prices = [float(p) for p in json.loads(market.get("outcomePrices") or "[]")]
        winner = next((o for o, p in zip(outcomes, prices) if p >= 0.99), None)
        closed = bool(market.get("closed")) and winner is not None
        store.save_market(mk.slug, json.dumps(outcomes), winner, closed, now)
        if closed:
            mk.winner = winner
    return looked


@dataclass
class BucketStats:
    label: str
    usdc_pct: float  # share of buy notional in this price range
    avg_price: float
    won: float | None  # fraction of shares that won (resolved markets)
    fee_cents: float  # average fee per share
    pnl: float | None  # after fees, resolved markets
    leading_pct: float | None = None  # % bought on the side spot was favouring
    move_bps: float | None = None  # median |spot move since market open|

    @property
    def edge_cents(self) -> float | None:
        """Realised win rate minus price paid, before fees (cents per share)."""
        return None if self.won is None else 100 * (self.won - self.avg_price)


def _pct(counter: Counter, keys=None) -> dict[str, float]:
    total = sum(counter.values()) or 1
    return {k: 100 * counter.get(k, 0) / total for k in (keys or sorted(counter))}


def _q(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def spot_context(markets: dict[str, Market], feed: BinanceFeed) -> dict[int, tuple[bool, float]]:
    """id(fill) -> (bought the side spot was favouring, |spot move since open| in bps)."""
    by_symbol: dict[str, list[Market]] = defaultdict(list)
    for mk in markets.values():
        symbol = SYMBOLS.get(mk.slug.split("-")[0]) if mk.start is not None else None
        if symbol:
            by_symbol[symbol].append(mk)
    out = {}
    for symbol, mks in by_symbol.items():
        series = feed.load(symbol, min(m.start for m in mks), max(m.start + m.window for m in mks))
        for mk in mks:
            ref = price_at(series, mk.start, field=0)
            if ref is None:
                continue
            for f in mk.fills:
                if f.side != "BUY" or f.outcome not in ("Up", "Down") or not mk.start < f.ts < mk.start + mk.window:
                    continue
                spot = price_at(series, f.ts - 1)  # what was visible before the fill's second
                if spot is not None:
                    leading = spot > ref if f.outcome == "Up" else spot < ref
                    out[id(f)] = (leading, abs(spot / ref - 1) * 1e4)
    return out


@dataclass
class Fingerprint:
    wallet: str
    first_ts: int
    last_ts: int
    n_trades: int
    n_buys: int
    buy_usdc: float
    sell_usdc: float
    fees: float
    taker_pct: float  # % of fills that paid a fee
    families: Counter
    outcome_split: dict[str, float]
    n_markets: int
    both_sides_pct: float
    pair_cost: tuple[float, float, float] | None  # p10, median, p90
    hedge_ratio_median: float | None
    usdc_per_market_median: float
    timing: dict[str, float]
    size_median: float
    size_p90: float
    buckets: list[BucketStats] = field(default_factory=list)
    resolved: int = 0
    resolved_cost: float = 0.0
    resolved_pnl: float = 0.0
    resolved_fees: float = 0.0
    win_rate: float | None = None
    heavier_won: float | None = None
    pair_cost_below_1: int = 0
    avg_win: float | None = None
    avg_loss: float | None = None
    best: float | None = None
    worst: float | None = None
    income: dict = field(default_factory=dict)  # REWARD / MAKER_REBATE / TAKER_REBATE -> USDC
    leading_pct: float | None = None  # overall, from spot context

    @property
    def roi(self) -> float | None:
        return self.resolved_pnl / self.resolved_cost if self.resolved_cost else None


def fingerprint(store: Store, wallet: str, since_ts: int | None = None, api: PolymarketAPI | None = None,
                now: int | None = None, feed: BinanceFeed | None = None) -> Fingerprint | None:
    all_rows = store.activity(wallet)
    if not all_rows:
        return None
    data_start = all_rows[0]["ts"]
    rows = [r for r in all_rows if since_ts is None or r["ts"] >= since_ts]
    markets = build_markets(rows)
    # Skip up/down markets that began before recording (or the window) started: their history is partial.
    cutoff = max(data_start, since_ts or 0)
    markets = {s: m for s, m in markets.items() if m.fills and (m.start is None or m.start >= cutoff - 60)}
    fills = sorted((f for m in markets.values() for f in m.fills), key=lambda f: f.ts)
    if not fills:
        return None
    now = now if now is not None else fills[-1].ts
    resolve_winners(markets, api, store, now)
    context = spot_context(markets, feed) if feed is not None else {}

    timing = Counter()
    for mk in markets.values():
        if mk.start is None:
            continue
        for f in mk.fills:
            off = (f.ts - mk.start) / mk.window
            timing[TIMING_LABELS[0 if off < 0 else 6 if off >= 1 else 1 + int(off * 5)]] += 1
    buys = [f for f in fills if f.side == "BUY"]
    pair_costs = [m.pair_cost for m in markets.values() if m.pair_cost is not None]
    hedges = [m.hedge_ratio for m in markets.values() if m.hedge_ratio is not None]
    resolved = [m for m in markets.values() if m.pnl is not None and m.cost > 0]

    fp = Fingerprint(
        wallet=wallet,
        first_ts=fills[0].ts,
        last_ts=fills[-1].ts,
        n_trades=len(fills),
        n_buys=len(buys),
        buy_usdc=sum(f.notional + f.fee for f in buys),
        sell_usdc=sum(f.notional - f.fee for f in fills if f.side == "SELL"),
        fees=sum(m.fees for m in markets.values()),
        taker_pct=100 * sum(f.fee > TAKER_FEE_MIN * f.notional for f in fills) / len(fills),
        families=Counter(family_of(m.slug) for m in markets.values() for _ in m.fills),
        outcome_split=_pct(Counter(f.outcome for f in buys)),
        n_markets=len(markets),
        both_sides_pct=100 * sum(m.both_sides for m in markets.values()) / len(markets),
        pair_cost=(_q(pair_costs, 0.1), st.median(pair_costs), _q(pair_costs, 0.9)) if pair_costs else None,
        hedge_ratio_median=st.median(hedges) if hedges else None,
        usdc_per_market_median=st.median([m.cost for m in markets.values()]),
        timing=_pct(timing, TIMING_LABELS) if timing else {},
        size_median=st.median(f.size for f in fills),
        size_p90=_q([f.size for f in fills], 0.9),
    )

    # Per price range: how often the shares bought there actually won, and spot context.
    total_notional = sum(f.notional for f in buys) or 1.0
    winner_of = {id(f): m.winner for m in markets.values() for f in m.fills}
    for lo, hi, label in PRICE_BUCKETS:
        sel = [f for f in buys if bucket_of(f.price) == label]
        if not sel:
            continue
        shares = sum(f.size for f in sel)
        done = [f for f in sel if winner_of[id(f)] is not None]
        done_shares = sum(f.size for f in done)
        ctx = [context[id(f)] for f in sel if id(f) in context]
        ctx_w = [(f.notional, context[id(f)][0]) for f in sel if id(f) in context]
        fp.buckets.append(BucketStats(
            label=label,
            usdc_pct=100 * sum(f.notional for f in sel) / total_notional,
            avg_price=sum(f.notional for f in sel) / shares,
            won=sum(f.size for f in done if f.outcome == winner_of[id(f)]) / done_shares if done_shares else None,
            fee_cents=100 * sum(f.fee for f in sel) / shares,
            pnl=sum(f.size * (f.outcome == winner_of[id(f)]) - f.notional - f.fee for f in done) if done else None,
            leading_pct=100 * sum(w for w, lead in ctx_w if lead) / sum(w for w, _ in ctx_w) if ctx_w else None,
            move_bps=st.median(c[1] for c in ctx) if ctx else None,
        ))
    if context:
        weights = [(f.notional, context[id(f)][0]) for f in buys if id(f) in context]
        fp.leading_pct = 100 * sum(w for w, lead in weights if lead) / sum(w for w, _ in weights)

    for r in rows:
        if r["type"] in INCOME_TYPES:
            fp.income[r["type"]] = fp.income.get(r["type"], 0.0) + (r["usdc_size"] or 0.0)
    if resolved:
        pnls = [m.pnl for m in resolved]
        wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
        fp.resolved = len(resolved)
        fp.resolved_cost = sum(m.cost for m in resolved)
        fp.resolved_pnl = sum(pnls)
        fp.resolved_fees = sum(m.fees for m in resolved)
        fp.win_rate = 100 * len(wins) / len(resolved)
        fp.heavier_won = 100 * sum(m.heavier == m.winner for m in resolved) / len(resolved)
        fp.pair_cost_below_1 = sum(1 for m in resolved if m.pair_cost is not None and m.pair_cost < 1)
        fp.avg_win = st.mean(wins) if wins else None
        fp.avg_loss = st.mean(losses) if losses else None
        fp.best, fp.worst = max(pnls), min(pnls)
    return fp
