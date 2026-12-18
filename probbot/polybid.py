"""Polybid 99¢ (paper): a maker bid at 99¢ on the side that leads near the end of
Polymarket's 5-minute BTC Up/Down markets, simulated with virtual money.

This module is the logic only (no network), so every rule can be tested:

* the model: where BTC will settle against the market's reference price ("price
  to beat"), from the live price, its volatility and the time left, as a
  reversal probability with fat tails (Student-t, 4 degrees of freedom);
* the order: placed only inside the bid zone (the last 90 seconds) when the
  safety margin and the reversal probability allow it, cancelled when they no
  longer do, and refused when it would cross the book (post-only);
* the fill: only real Polymarket trades fill it, after the size that was already
  waiting at 99¢ when it was placed (price-time priority). A trade on the other
  outcome counts in mirror image (buying DOWN at 1¢ is selling UP at 99¢), and a
  match reported on both outcomes is counted once;
* the money: settled with Polymarket's own result (Gamma), never with our guess.

Nothing here sends an order. ``polybid_live`` feeds it real data.
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7), "WIB")
EPS = 1e-9
STATE_VERSION = 1
MAX_HISTORY = 30
MAX_EVENTS = 30
MAX_CURVE = 500
TRADE_KEYS_KEPT = 5_000


class PolybidError(RuntimeError):
    """A planned stop whose message is meant for the user as it is."""


@dataclass
class PolybidConfig:
    asset: str = "btc"
    minutes: int = 5  # market length: 5 or 15
    bid_price: float = 0.99
    shares: float = 500.0
    bankroll: float = 500.0
    bid_zone_s: float = 90.0  # orders only in the last this-many seconds
    min_left_s: float = 2.0  # no new order this close to the end
    z_place: float = 3.0
    z_cancel: float = 2.5
    max_p_rev: float = 0.005  # place only when the reversal chance is below this
    cancel_p_rev: float = 0.008
    momentum_s: float = 3.0
    momentum_limit: float = 10.0  # USD against the leader within momentum_s
    tail_df: int = 4
    vol_floor: float = 0.5  # USD per sqrt(second)
    vol_window_s: int = 300
    basis_floor: float = 3.0  # USD: our feed vs the official one, at least this unsure
    ref_unknown_sd: float = 10.0  # USD: extra doubt when the reference is our own estimate
    twap_seconds: float = 60.0
    stale_s: float = 5.0  # a price older than this is not used for decisions
    expire_hours: float = 24.0  # no result after this long: the fill is refunded
    latency_s: float = 0.3  # an order reaches the book, and a cancel takes effect, this long after we decide

    def validate(self) -> "PolybidConfig":
        if self.minutes not in (5, 15):
            raise PolybidError("Panjang pasar harus 5 atau 15 menit")
        if not 0.5 < self.bid_price < 1.0:
            raise PolybidError("Harga bid harus di antara 0,50 dan 0,99")
        if not self.shares > 0 or not self.bankroll > 0:
            raise PolybidError("Jumlah share dan modal harus lebih dari 0")
        if not 0 < self.bid_zone_s <= self.minutes * 60:
            raise PolybidError("Zona bid harus di dalam panjang pasar")
        if not self.z_cancel <= self.z_place:
            raise PolybidError("z batal harus <= z pasang")
        if not 0 <= self.latency_s <= 5:
            raise PolybidError("Latensi harus 0 sampai 5 detik")
        return self

    @classmethod
    def from_dict(cls, raw: dict | None) -> "PolybidConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (raw or {}).items() if k in known})


def wib(ts: float, fmt: str = "%H:%M") -> str:
    return datetime.fromtimestamp(ts, WIB).strftime(fmt)


def wib_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, WIB).strftime("%Y-%m-%d")


# --- prices ----------------------------------------------------------------------------

class PriceTape:
    """One price per second (the last one seen in that second), for volatility,
    momentum and averages. Gaps are filled with the price before them."""

    def __init__(self, keep_s: int = 1_800):
        self.keep_s = keep_s
        self.samples: dict[int, float] = {}
        self.sources: dict[int, str] = {}

    def add(self, ts: float, price: float, source: str = "") -> None:
        sec = int(ts)
        self.samples[sec] = float(price)
        self.sources[sec] = source
        if len(self.samples) > self.keep_s + 120:
            cutoff = sec - self.keep_s
            for k in [k for k in self.samples if k < cutoff]:
                del self.samples[k]
                self.sources.pop(k, None)

    def at(self, ts: float, max_back: int = 10) -> float | None:
        """The price at second ``ts``, or the last one up to ``max_back`` seconds before."""
        sec = int(ts)
        for k in range(sec, sec - max_back - 1, -1):
            if k in self.samples:
                return self.samples[k]
        return None

    def series(self, start: float, end: float) -> list[float]:
        """Forward-filled prices for each second in [start, end)."""
        out, last = [], self.at(start - 1, max_back=60)
        for sec in range(int(start), int(end)):
            last = self.samples.get(sec, last)
            if last is not None:
                out.append(last)
        return out

    def observed(self, start: float, end: float) -> int:
        """Seconds in [start, end) with a price of their own."""
        return sum(1 for sec in range(int(start), int(end)) if sec in self.samples)

    def vol(self, now: float, window_s: int, floor: float) -> float:
        """Volatility in USD per sqrt(second) from the 1-second moves of the last
        ``window_s`` seconds (root mean square), never below ``floor``."""
        prices = self.series(now - window_s, now + 1)
        if len(prices) < 30:
            return max(floor, 0.0)
        moves = [b - a for a, b in zip(prices, prices[1:])]
        return max(floor, math.sqrt(sum(m * m for m in moves) / len(moves)))


# --- the model ---------------------------------------------------------------------------

def student_t_cdf4(t: float) -> float:
    """CDF of Student's t with 4 degrees of freedom (closed form)."""
    x = t / math.sqrt(4.0 + t * t)
    return 0.5 + 0.5 * x * (1.0 + 0.5 * (1.0 - x * x))


def reversal_probability(z: float, df: int = 4) -> float:
    """Chance that a lead of ``z`` standard deviations is lost by the end, with fat
    tails: a Student-t scaled to the same standard deviation (df 4), or normal."""
    z = abs(z)
    if not math.isfinite(z):
        return 0.0
    if df == 4:
        return max(0.0, 1.0 - student_t_cdf4(z * math.sqrt(2.0)))
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def resolution_mode(description: str | None) -> str:
    """'twap' when the market's rules settle on an average price, else 'titik'."""
    text = (description or "").lower()
    if "twap" in text or "time-weighted" in text or "time weighted" in text or "average price" in text:
        return "twap"
    return "titik"


@dataclass
class Signal:
    ok: bool  # enough data to decide
    reason: str = ""
    price: float | None = None  # our live price, basis applied
    source: str = ""
    ref: float | None = None
    projection: float | None = None
    margin: float | None = None  # projection - reference, USD
    margin_bp: float | None = None
    sd: float | None = None
    z: float | None = None
    lead: str | None = None  # "UP" or "DOWN"
    p_rev: float | None = None
    momentum: float = 0.0  # adverse move within momentum_s, USD (>= 0)
    vol: float | None = None
    twap_seen: int = 0
    twap_total: int = 0


def make_signal(cfg: PolybidConfig, tape: PriceTape, now: float, price: float | None, source: str,
                fresh: bool, ref: float | None, ref_sd: float, basis: float, basis_sd: float,
                start_ts: float, end_ts: float, mode: str) -> Signal:
    """The model's view at ``now``: projected settlement value, its uncertainty, the
    leader and the chance that the leader loses."""
    if price is None or not fresh:
        return Signal(False, "feed harga mati")
    if ref is None:
        return Signal(False, "tanpa patokan", price=price + basis, source=source)
    vol = tape.vol(now, cfg.vol_window_s, cfg.vol_floor)
    left = max(0.0, end_ts - now)
    live = price + basis
    seen = total = 0
    if mode == "twap":
        width = cfg.twap_seconds
        a = end_ts - width
        if now <= a:
            projection = live
            var = vol * vol * ((a - now) + width / 3.0)
        else:
            past = [p + basis for p in tape.series(a, now)]
            seen, total = tape.observed(a, now), int(now - a)
            done = len(past)
            mean_past = sum(past) / done if done else live
            projection = (done * mean_past + left * live) / max(done + left, EPS)
            var = vol * vol * left ** 3 / (3.0 * width * width)
    else:
        projection = live
        var = vol * vol * left
    sd = math.sqrt(var + ref_sd * ref_sd + basis_sd * basis_sd)
    margin = projection - ref
    lead = "UP" if margin >= 0 else "DOWN"  # Up wins ties: "greater than or equal"
    z = abs(margin) / sd if sd > 0 else math.inf
    back = tape.at(now - cfg.momentum_s)
    momentum = 0.0
    if back is not None:
        move = price - back
        momentum = max(0.0, -move if lead == "UP" else move)
    return Signal(True, "", price=live, source=source, ref=ref, projection=projection, margin=margin,
                  margin_bp=margin / ref * 1e4 if ref else None, sd=sd, z=z, lead=lead,
                  p_rev=reversal_probability(z, cfg.tail_df), momentum=momentum, vol=vol,
                  twap_seen=seen, twap_total=total)


# --- the order book ------------------------------------------------------------------------

class Book:
    """One outcome's order book: price -> size, bids and asks."""

    def __init__(self):
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.updated: float = 0.0
        self.source: str = ""

    @staticmethod
    def _key(price: float) -> float:
        return round(float(price), 4)

    def replace(self, bids, asks, now: float, source: str) -> None:
        self.bids = {self._key(p): float(s) for p, s in bids if float(s) > 0}
        self.asks = {self._key(p): float(s) for p, s in asks if float(s) > 0}
        self.updated, self.source = now, source

    def set_level(self, side: str, price: float, size: float, now: float) -> None:
        levels = self.bids if side == "BUY" else self.asks
        key = self._key(price)
        if size > 0:
            levels[key] = float(size)
        else:
            levels.pop(key, None)
        self.updated = now

    def best_bid(self) -> float | None:
        return max(self.bids) if self.bids else None

    def best_ask(self) -> float | None:
        return min(self.asks) if self.asks else None

    def bid_size(self, price: float) -> float:
        return self.bids.get(self._key(price), 0.0)

    def ask_size(self, price: float) -> float:
        return self.asks.get(self._key(price), 0.0)

    def bids_at_or_above(self, price: float) -> float:
        return sum(s for p, s in self.bids.items() if p >= price - EPS)

    def summary(self) -> dict:
        return {"bid": self.best_bid(), "ask": self.best_ask(), "updated": self.updated, "source": self.source}


def level_queue(own: Book, other: Book, price: float) -> float:
    """Size already waiting at ``price`` to buy this outcome. Polymarket shows both
    outcomes as mirrors of one book (a bid for UP at 99¢ is an ask for DOWN at 1¢),
    so the larger of the two views is taken rather than their sum."""
    return max(own.bid_size(price), other.ask_size(round(1.0 - price, 4)))


def would_cross(own: Book, other: Book, price: float) -> bool:
    """A post-only bid at ``price`` is refused when it could trade at once: an ask
    for this outcome at or below it, or a bid for the other outcome at or above the
    mirror price."""
    ask, other_bid = own.best_ask(), other.best_bid()
    return (ask is not None and ask <= price + EPS) or (other_bid is not None and other_bid >= 1.0 - price - EPS)


# --- the simulation -----------------------------------------------------------------------

def new_state(cfg: PolybidConfig, now: float) -> dict:
    return {
        "version": STATE_VERSION, "created_at": now, "config": asdict(cfg),
        "cash": float(cfg.bankroll),
        "window": None,  # the market being watched now
        "unsettled": [],  # finished windows waiting for Polymarket's result
        "history": [],  # settled windows, newest last
        "stats": {"wins": 0, "losses": 0, "no_fill": 0, "not_placed": 0, "skipped": 0, "cancels": 0,
                  "placed": 0, "pnl_total": 0.0, "pnl_day": {}, "fills": 0, "expired": 0,
                  "signals": 0, "signal_p_rev": 0.0, "signal_reversals": 0},
        "basis": [],  # recent (official reference - our price at the start)
        "events": [], "curve": [[now, float(cfg.bankroll)]],
    }


def new_window(market: dict, cfg: PolybidConfig) -> dict:
    return {
        "slug": market.get("slug"), "market_id": market["market_id"], "condition_id": market.get("condition_id"),
        "title": market.get("title") or market.get("question") or "", "start_ts": market["start_ts"],
        "end_ts": market["end_ts"], "up_token": market["up_token"], "down_token": market["down_token"],
        "up_label": market.get("up_label", "Up"), "down_label": market.get("down_label", "Down"),
        "tick": market.get("tick"), "min_size": market.get("min_size") or 0.0,
        "mode": market.get("mode", "titik"), "ref": None, "ref_source": None, "start_price": None,
        "order": None, "side": None, "filled": 0.0, "cost": 0.0, "placed": 0, "cancels": 0,
        "signal": None, "decision": "tunggu", "reason": "memantau", "status": "memantau",
        "result": None, "payout": None, "pnl": None, "winner": None,
    }


class Polybid:
    """The paper trader. Feed it prices, books, trades and results; it keeps the
    state dict that the dashboard shows and that is saved to disk."""

    def __init__(self, cfg: PolybidConfig, state: dict | None = None, now: float | None = None,
                 log=None):
        self.cfg = cfg.validate()
        self.state = state or new_state(cfg, time.time() if now is None else now)
        self.log = log or (lambda msg: None)
        self.books: dict[str, Book] = {}
        self.tape = PriceTape()
        self.signal: Signal = Signal(False, "mulai")
        self._now = 0.0
        self._trade_keys: deque = deque(maxlen=TRADE_KEYS_KEPT)
        self._trade_set: set = set()
        w = self.state.get("window")
        if w and w.get("order") and w["order"]["status"] == "terbuka":
            w["order"]["status"] = "batal"  # the process stopped: the order was not watched
            w["order"]["reason"] = "proses mulai ulang"

    # -- helpers --

    @property
    def window(self) -> dict | None:
        return self.state.get("window")

    def book(self, token: str) -> Book:
        return self.books.setdefault(token, Book())

    def event(self, now: float, kind: str, text: str) -> None:
        events = self.state["events"]
        events.append({"ts": now, "kind": kind, "text": text})
        del events[:-MAX_EVENTS]
        self.log(f"[{kind}] {text}")

    def reserved(self) -> float:
        """Cash promised to the open order (what is still unfilled)."""
        w = self.window
        order = (w or {}).get("order")
        if order and order["status"] == "terbuka":
            return max(0.0, order["shares"] - order["filled"]) * order["price"]
        return 0.0

    def locked(self) -> float:
        """Reserved for the open order plus fills waiting for their result."""
        waiting = sum(w["cost"] for w in self.state["unsettled"])
        current = (self.window or {}).get("cost", 0.0) if self.window else 0.0
        return self.reserved() + waiting + current

    def free_cash(self) -> float:
        return float(self.state["cash"]) - self.reserved()

    def equity(self) -> float:
        return float(self.state["cash"]) + sum(w["cost"] for w in self.state["unsettled"]) + \
            ((self.window or {}).get("cost", 0.0) if self.window else 0.0)

    def basis(self) -> tuple[float, float, int]:
        """(mean, spread, n) of (official reference - our price at the start)."""
        values = self.state["basis"]
        if not values:
            return 0.0, 0.0, 0
        mean = sum(values) / len(values)
        spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values)) if len(values) > 1 else 0.0
        return mean, spread, len(values)

    # -- the market --

    def start_window(self, market: dict, now: float) -> None:
        """Watch a new market. The previous one, if any, goes to settlement."""
        old = self.window
        if old and old["market_id"] == market["market_id"]:
            return
        if old:
            self.finish_window(now)
        self.state["window"] = new_window(market, self.cfg)
        self.signal = Signal(False, "mulai")
        self.event(now, "info", f"pasar baru {wib(market['start_ts'])}-{wib(market['end_ts'])} WIB")

    def set_reference(self, ref: float | None, source: str, now: float, our_start: float | None = None) -> None:
        w = self.window
        if not w or ref is None:
            return
        if w["ref_source"] == "resmi" and source != "resmi":
            return  # the official value is never replaced by an estimate
        if w["ref"] == ref and w["ref_source"] == source:
            return
        w["ref"], w["ref_source"] = float(ref), source
        if source == "resmi" and our_start is not None:
            basis = self.state["basis"]
            basis.append(float(ref) - float(our_start))
            del basis[:-30]

    def note_start_price(self, price: float | None) -> None:
        w = self.window
        if w and w["start_price"] is None and price is not None:
            w["start_price"] = float(price)

    # -- every tick --

    def tick(self, now: float, price: float | None, source: str, fresh: bool) -> None:
        """Update the model and the order. Call a few times a second."""
        w = self.window
        if not w:
            return
        if now >= w["end_ts"]:
            self.finish_window(now)
            return
        cfg = self.cfg
        basis_mean, basis_sd, n_basis = self.basis()
        official_feed = source == "chainlink"
        basis = 0.0 if official_feed or n_basis < 5 else basis_mean
        basis_sd = 1.0 if official_feed else max(cfg.basis_floor, basis_sd)
        ref_sd = 0.0 if w["ref_source"] in ("resmi", "chainlink") else cfg.ref_unknown_sd
        self.signal = sig = make_signal(cfg, self.tape, now, price, source, fresh, w["ref"], ref_sd, basis,
                                        basis_sd, w["start_ts"], w["end_ts"], w["mode"])
        left = w["end_ts"] - now
        self._now = now
        order = w["order"] if w["order"] and w["order"]["status"] == "terbuka" else None
        if order and order.get("cancel_at") is not None:
            if now >= order["cancel_at"]:  # the cancel has reached Polymarket
                order["status"], order["closed_at"] = "batal", order["cancel_at"]
                w["decision"], w["reason"] = "batal", order["reason"]
            else:
                w["decision"], w["reason"] = "membatalkan", f"batal dikirim: {order['reason']}"
            return
        if order:
            why = self._cancel_reason(sig, order)
            if why:
                self._cancel(order, now, why, safety=True)
            else:
                w["decision"], w["reason"] = "terpasang", self._order_line(order)
            return
        if w["filled"] >= self.cfg.shares - EPS:
            w["decision"], w["reason"] = "terisi", "order penuh terisi; menunggu hasil"
            return
        decision, reason = self._place_check(sig, left)
        w["decision"], w["reason"] = decision, reason
        if decision == "pasang":
            self._place(now, sig)

    def _place_check(self, sig: Signal, left: float) -> tuple[str, str]:
        cfg, w = self.cfg, self.window
        if left > cfg.bid_zone_s:
            return "tunggu", f"memantau; pasang bid hanya di {cfg.bid_zone_s:g}s terakhir"
        if left < cfg.min_left_s:
            return "tunggu", "terlalu dekat penutupan"
        if not sig.ok:
            return "tunggu", sig.reason
        if w["side"] and sig.lead != w["side"]:
            return "tunggu", f"sudah terisi di {w['side']}; tidak pindah sisi"
        if w["mode"] == "twap" and sig.twap_total and sig.twap_seen < sig.twap_total - 2:
            return "tunggu", f"data TWAP kurang ({sig.twap_seen}/{sig.twap_total} detik)"
        if sig.z < cfg.z_place:
            return "tunggu", f"margin belum aman (z {sig.z:.2f} < {cfg.z_place:g})"
        if sig.p_rev > cfg.max_p_rev:
            return "tunggu", f"peluang balik {sig.p_rev:.2%} > batas {cfg.max_p_rev:.2%}"
        if sig.momentum > cfg.momentum_limit:
            return "tunggu", f"momentum lawan ${sig.momentum:.0f} > ${cfg.momentum_limit:g}"
        if w["signal"] is None:  # the model says "safe": remembered to check the model later
            w["signal"] = {"ts": self._now, "lead": sig.lead, "z": sig.z, "p_rev": sig.p_rev,
                           "margin": sig.margin}
        own, other = self._books_for(sig.lead)
        if not own.updated:
            return "tunggu", "order book belum ada"
        if would_cross(own, other, cfg.bid_price):
            return "tunggu", f"post-only ditolak: ada ask ≤ {cfg.bid_price * 100:g}¢"
        shares = self._affordable()
        if shares < max(w["min_size"] or 0.0, 1.0):
            return "tunggu", "modal virtual tidak cukup"
        return "pasang", "syarat aman terpenuhi"

    def _affordable(self) -> float:
        w = self.window
        want = self.cfg.shares - w["filled"]  # a new order after a partial fill buys the rest
        return max(0.0, math.floor(min(want, self.free_cash() / self.cfg.bid_price) * 100) / 100)

    def _books_for(self, side: str) -> tuple[Book, Book]:
        w = self.window
        up, down = self.book(w["up_token"]), self.book(w["down_token"])
        return (up, down) if side == "UP" else (down, up)

    def _place(self, now: float, sig: Signal) -> None:
        w, cfg = self.window, self.cfg
        own, other = self._books_for(sig.lead)
        shares = self._affordable()
        queue = level_queue(own, other, cfg.bid_price)
        w["order"] = {"side": sig.lead, "token": w["up_token"] if sig.lead == "UP" else w["down_token"],
                      "price": cfg.bid_price, "shares": shares, "filled": 0.0, "queue_ahead": queue,
                      "queue_start": queue, "placed_at": now, "active_at": now + cfg.latency_s,
                      "cancel_at": None, "status": "terbuka", "reason": ""}
        w["side"] = sig.lead
        w["placed"] += 1
        self.state["stats"]["placed"] += 1
        w["decision"], w["reason"] = "terpasang", self._order_line(w["order"])
        self.event(now, "pasang", f"PASANG bid {cfg.bid_price * 100:g}¢ × {shares:g} {sig.lead} · antrean di "
                                  f"depan {queue:,.0f} · z {sig.z:.1f} · balik {sig.p_rev:.2%}")

    def _order_line(self, order: dict) -> str:
        left = order["shares"] - order["filled"]
        return (f"bid {order['price'] * 100:g}¢ {order['side']} · terisi {order['filled']:g}/{order['shares']:g}"
                f" · antrean {order['queue_ahead']:,.0f}" if left > EPS else "order penuh terisi")

    def _cancel_reason(self, sig: Signal, order: dict) -> str:
        cfg = self.cfg
        if not sig.ok:
            return sig.reason
        if sig.lead != order["side"]:
            return "pemimpin berganti"
        if sig.z < cfg.z_cancel:
            return f"z turun ke {sig.z:.2f} (< {cfg.z_cancel:g})"
        if sig.p_rev > cfg.cancel_p_rev:
            return f"peluang balik naik ke {sig.p_rev:.2%}"
        if sig.momentum > cfg.momentum_limit:
            return f"momentum lawan ${sig.momentum:.0f}"
        return ""

    def _cancel(self, order: dict, now: float, why: str, safety: bool) -> None:
        """A safety cancel takes ``latency_s`` to reach Polymarket: trades in that
        time can still fill the order, as they would for real. At the market's end
        the order is simply closed."""
        w = self.window
        order["reason"] = why
        if safety:
            order["cancel_at"] = now + self.cfg.latency_s
            w["decision"], w["reason"] = "membatalkan", f"batal dikirim: {why}"
            w["cancels"] += 1
            self.state["stats"]["cancels"] += 1
            self.event(now, "batal", f"BATAL aman: {why} (terisi {order['filled']:g})")
        else:
            order["status"], order["closed_at"] = "batal", now
            w["decision"], w["reason"] = "batal", why

    # -- fills --

    def on_trade(self, token: str, price: float, size: float, side: str, now: float,
                 key: str | None = None, trade_ts: float | None = None) -> float:
        """A real trade reported by Polymarket. ``side`` is the taker's side. Returns
        the shares it filled of our order (0 when it did not reach us)."""
        w = self.window
        order = (w or {}).get("order")
        when = now if trade_ts is None else trade_ts
        if not w or not order or order["status"] != "terbuka" or when >= w["end_ts"]:
            return 0.0
        if when < order.get("active_at", order["placed_at"]):
            return 0.0  # it happened before our order reached the book
        if order.get("cancel_at") is not None and when >= order["cancel_at"]:
            return 0.0  # our cancel had already gone through
        if token == order["token"]:
            q, taker = float(price), side
        elif token in (w["up_token"], w["down_token"]):
            q, taker = round(1.0 - float(price), 4), "SELL" if side == "BUY" else "BUY"
        else:
            return 0.0
        dedupe = (key or f"{trade_ts or now:.3f}", round(q, 4), round(float(size), 4))
        if dedupe in self._trade_set:
            return 0.0
        if len(self._trade_keys) == self._trade_keys.maxlen:
            self._trade_set.discard(self._trade_keys[0])
        self._trade_keys.append(dedupe)
        self._trade_set.add(dedupe)
        if taker != "SELL" or q > order["price"] + EPS:
            return 0.0
        remaining = order["shares"] - order["filled"]
        if q < order["price"] - EPS:  # a trade below our price: our level was swept first
            filled = remaining
            order["queue_ahead"] = 0.0
        else:
            consumed = float(size)
            ahead = order["queue_ahead"]
            if consumed <= ahead:
                order["queue_ahead"] = ahead - consumed
                return 0.0
            order["queue_ahead"] = 0.0
            filled = min(remaining, consumed - ahead)
        if filled <= EPS:
            return 0.0
        cost = filled * order["price"]  # makers pay no fee
        order["filled"] += filled
        w["filled"] += filled
        w["cost"] += cost
        self.state["cash"] -= cost
        self.event(now, "isi", f"TERISI {filled:g} share {order['side']} @ {order['price'] * 100:g}¢ "
                               f"(${cost:,.2f}) · total {order['filled']:g}/{order['shares']:g}")
        if order["filled"] >= order["shares"] - EPS:
            order["status"], order["closed_at"] = "terisi", now
            w["decision"], w["reason"] = "terisi", "order penuh terisi; menunggu hasil"
        elif order.get("cancel_at") is not None:
            self.event(now, "info", "terisi sebagian saat batal masih di jalan")
        return filled

    def on_book_change(self, token: str) -> None:
        """Cancellations ahead of us move us up: the queue ahead can never be larger
        than what is still waiting at our price."""
        w = self.window
        order = (w or {}).get("order")
        if not w or not order or order["status"] != "terbuka":
            return
        if token not in (w["up_token"], w["down_token"]):
            return
        own, other = self._books_for(order["side"])
        order["queue_ahead"] = min(order["queue_ahead"], level_queue(own, other, order["price"]))

    # -- the end of a market --

    def finish_window(self, now: float) -> None:
        """The market ended: cancel what is unfilled and wait for the result."""
        w = self.window
        if not w:
            return
        order = w.get("order")
        if order and order["status"] == "terbuka":
            self._cancel(order, now, "pasar tutup", safety=False)
        stats = self.state["stats"]
        if w["signal"] is not None:
            stats["signals"] += 1
            stats["signal_p_rev"] += float(w["signal"]["p_rev"])
        if w["filled"] > EPS:
            w["status"] = "menunggu hasil"
        elif w["placed"]:
            w["status"], w["result"] = "menunggu hasil", "tanpa_fill"
        else:
            w["status"], w["result"] = "menunggu hasil", ("tidak_pasang" if w["ref"] is not None else "dilewati")
        w["finished_at"] = now
        self.state["unsettled"].append(w)
        self.state["window"] = None

    def settle(self, market_id: str, payout_up: float | None, now: float, expired: bool = False) -> dict | None:
        """Close a finished window with Polymarket's result (payout per UP share:
        1, 0 or 0.5); with ``expired`` the fill is refunded instead."""
        waiting = self.state["unsettled"]
        w = next((x for x in waiting if x["market_id"] == market_id), None)
        if w is None:
            return None
        stats = self.state["stats"]
        w["winner"] = None if payout_up is None else ("UP" if payout_up > 0.5 else "DOWN" if payout_up < 0.5 else "50-50")
        if w["signal"] is not None and w["winner"] in ("UP", "DOWN") and w["signal"]["lead"] != w["winner"]:
            stats["signal_reversals"] += 1
        if w["filled"] > EPS:
            if expired:
                payout, w["result"] = w["cost"], "kedaluwarsa"
                stats["expired"] += 1
            else:
                per_share = payout_up if w["side"] == "UP" else 1.0 - payout_up
                payout = w["filled"] * per_share
                w["result"] = "menang" if per_share > 0.5 else ("balik" if per_share < 0.5 else "50-50")
                stats["fills"] += 1
                if w["result"] == "menang":
                    stats["wins"] += 1
                elif w["result"] == "balik":
                    stats["losses"] += 1
            pnl = payout - w["cost"]
            self.state["cash"] += payout
            w["payout"], w["pnl"] = payout, pnl
            stats["pnl_total"] += pnl
            day = wib_date(w["end_ts"])
            stats["pnl_day"][day] = stats["pnl_day"].get(day, 0.0) + pnl
            for old in sorted(stats["pnl_day"])[:-14]:
                del stats["pnl_day"][old]
            kind = {"menang": "menang", "balik": "kalah"}.get(w["result"], "info")
            self.event(now, kind, f"{w['result'].upper()} {w['side']} {w['filled']:g} sh · PnL {pnl:+,.2f}"
                                  f" · {wib(w['start_ts'])}-{wib(w['end_ts'])}")
        else:
            w["pnl"] = 0.0
            if w["result"] == "tanpa_fill":
                stats["no_fill"] += 1
            elif w["result"] == "tidak_pasang":
                stats["not_placed"] += 1
            else:
                stats["skipped"] += 1
        w["status"], w["settled_at"] = "beres", now
        waiting.remove(w)
        if w["filled"] > EPS:
            curve = self.state["curve"]
            curve.append([now, self.equity()])
            del curve[:-MAX_CURVE]
        history = self.state["history"]
        history.append(_slim(w))
        del history[:-MAX_HISTORY]
        return w

    def due_for_result(self, now: float) -> list[dict]:
        return [w for w in self.state["unsettled"] if now >= w["end_ts"]]

    def expired(self, now: float) -> list[dict]:
        return [w for w in self.state["unsettled"] if now >= w["end_ts"] + self.cfg.expire_hours * 3600]


def _slim(w: dict) -> dict:
    keep = ("market_id", "title", "start_ts", "end_ts", "side", "filled", "cost", "placed", "cancels",
            "result", "payout", "pnl", "winner", "ref", "ref_source", "signal")
    return {k: w.get(k) for k in keep}


# --- figures for the dashboard ---------------------------------------------------------------

def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval for a win rate."""
    if n <= 0:
        return math.nan, math.nan
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def summary(state: dict, cfg: PolybidConfig, now: float) -> dict:
    stats = state["stats"]
    filled = stats["wins"] + stats["losses"]
    lo, hi = wilson_interval(stats["wins"], filled)
    breakeven = cfg.bid_price  # a win pays 1 - price, a loss costs price
    return {
        "filled": filled, "win_rate": stats["wins"] / filled if filled else math.nan, "win_lo": lo, "win_hi": hi,
        "breakeven": breakeven, "proven": bool(filled and lo > breakeven),
        "pnl_today": stats["pnl_day"].get(wib_date(now), 0.0),
        "loss_wipes": (cfg.bid_price / (1 - cfg.bid_price)) if cfg.bid_price < 1 else math.inf,
    }
