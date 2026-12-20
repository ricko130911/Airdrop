"""The paper engine of Polymarket's 5-minute BTC Up/Down markets, with virtual money,
and its two sets of strategies (``KejarConfig.strategy_set``):

* "dua-sisi" (the default): buy UP and DOWN of the same market, so that the pair,
  which always pays $1, costs less than $1. Account D1 takes the asks when both
  together, fees included, cost at most 99 cents; account D2 rests bids on both
  sides that together cost at most 97 cents. See ``duasisi``.
* "kejar-balik": the "chase and flip" strategy of flip-sim, below.

The Kejar-Balik rules, as flip-sim plays them (two accounts side by side):

* when the market opens, buy the side the live BTC price is on, as a taker that
  sweeps the asks, once the price is at least ``band_usd`` away from the market's
  reference price ("price to beat"); before Polymarket publishes that price it is
  estimated, and replaced by the official one as soon as it appears;
* every time the price crosses to the other side by the same margin, buy that
  side, each time with the next, larger size of the sequence (5, 7, 9 ... 33);
* "DASAR" (account 1) decides on the live price, and in the last 60 seconds on the
  running average when the market settles on an average (TWAP);
* "PROYEKSI" (account 2) starts later, caps its first price, and in the last 60
  seconds buys a side only when its chance to win is high enough, helped by an
  alarm when one side's ask jumps while the price does not move.

What makes it match Polymarket, and the fixes over flip-sim:

* taker fee exactly as Polymarket's official client computes it,
  ``shares * rate * (p * (1 - p)) ** exponent``, with each market's own schedule;
* every order reaches the book ``latency_s`` (plus the market's own taker delay)
  after the signal and fills against the book of that moment; what one buy took is
  gone for the next few seconds (also for the other account);
* the live price is Chainlink-equivalent: Chainlink when it streams, exchanges in
  between, and exchanges plus a learned offset when it does not; no exchange
  history is mixed in at start-up (flip-sim's back-fill did that);
* the result is always Polymarket's own (Gamma), in whichever order the outcomes
  come, 50-50 included; never our own guess. No result in 24 hours: refunded.

Nothing here sends an order. ``kejar_live`` feeds it real data.
"""
from __future__ import annotations

import math
import statistics
import time
from collections import deque
from dataclasses import asdict, dataclass, field, fields, replace

from .fees import taker_fee_per_share
from .polybid import Book, PriceTape, wib, wib_date

EPS = 1e-9
STATE_VERSION = 1
UP, DOWN = 0, 1
SIDE = {UP: "UP", DOWN: "DOWN"}
SIZES_DEFAULT = [5.0, 7.0, 9.0, 11.0, 13.0, 15.0, 17.0, 19.0, 21.0, 23.0, 25.0, 27.0, 29.0, 31.0, 33.0]
SKIP_KINDS = ("harga", "saldo", "book", "minimum", "akhir", "urutan_habis", "harga_mati")
MAX_RECENT = 30
MAX_CURVE = 500
MAX_EVENTS = 40
TAKEN_S = 3.0  # what a virtual buy took from a level stays gone this long
CALIB_KEEP = 30
CALIB_USE = 12  # the last hour of rounds: quick to follow a change of price source

CHAINLINK = "chainlink"
FAST = ("coinbase-ws", "kraken-ws", "bitstamp-ws")
REST = ("coinbase", "kraken", "bitstamp")


class KejarError(RuntimeError):
    """A planned stop whose message is meant for the user as it is."""


# --- settings -----------------------------------------------------------------------------

@dataclass
class AccountConfig:
    tag: str = "A1"
    name: str = "AKUN 1 · DASAR"
    strategy: str = "dasar"  # "dasar" or "proyeksi"
    bankroll: float = 200.0
    sizes: list = field(default_factory=lambda: list(SIZES_DEFAULT))
    after_sizes: str = "stop"  # stop | ulang_terakhir | dari_awal
    band_usd: float = 0.5  # the price must be this far past the reference on the side bought
    confirm_s: float = 0.0  # and stay there this long (0 = at once)
    stop_last_s: float = 10.0  # no buy with less time left than this
    max_price: float = 0.99  # never pay more per share
    first_max_price: float = 0.99  # cap for the first buy of a round
    start_left_s: float = 0.0  # 0 = buy from the start; 180 = only once 180 s or less remain
    allow_estimated_ref: bool = True  # trade on our estimate before the official reference arrives
    twap_last: bool = True  # last 60 s: decide on the running average (TWAP markets only)
    twap_band_usd: float = 0.2
    p_min: float = 0.80  # PROYEKSI: last 60 s, buy a side only at this chance to win
    p_min_surge: float = 0.65  # ...or this, for the side whose ask jumps
    surge_cents: float = 0.08  # alarm: one side's ask up this much...
    surge_window_s: float = 2.0  # ...within this many seconds...
    surge_move_usd: float = 2.0  # ...while the price moved less than this toward that side
    surge_hold_s: float = 5.0
    below_min: str = "tolak"  # a size under the market minimum: tolak (skip) | naikkan (buy the minimum)
    stop_when_broke: bool = True
    # Dua-Sisi (strategy "taker" or "maker")
    pair_max: float = 0.99  # TAKER: buy a pair only when ask UP + ask DOWN + both fees is at most this
    pair_shares: float = 20.0  # TAKER: pairs per buy at most
    round_max_shares: float = 100.0  # shares of each side in one round at most
    bid_sum: float = 0.97  # MAKER: bid UP + bid DOWN together
    maker_shares: float = 10.0  # MAKER: shares per bid
    maker_stop_left_s: float = 60.0  # MAKER: no bids in the last seconds (only completing the pair)
    requote_s: float = 3.0  # MAKER: move a bid at most this often...
    requote_ticks: float = 1.0  # ...and only when its price is this many ticks off
    repair_max: float = 1.00  # buy the missing side only when the pair then costs at most this

    def validate(self) -> "AccountConfig":
        if self.strategy not in ALL_STRATEGIES:
            raise KejarError(f"Strategi {self.tag} harus salah satu dari: {', '.join(ALL_STRATEGIES)}")
        if not self.bankroll > 0:
            raise KejarError("Modal harus lebih dari 0")
        self.sizes = [float(x) for x in self.sizes]
        if not self.sizes or any(not x > 0 for x in self.sizes):
            raise KejarError("Urutan saham harus berisi angka > 0")
        if self.after_sizes not in ("stop", "ulang_terakhir", "dari_awal"):
            raise KejarError("setelah urutan habis: stop | ulang_terakhir | dari_awal")
        if self.below_min not in ("tolak", "naikkan"):
            raise KejarError("di bawah minimum: tolak | naikkan")
        if not (0.01 <= self.first_max_price <= 0.99 and 0.01 <= self.max_price <= 0.99):
            raise KejarError("Harga maksimal harus 0,01 sampai 0,99")
        if self.band_usd < 0 or self.twap_band_usd < 0 or self.confirm_s < 0 or self.stop_last_s < 0:
            raise KejarError("Ambang dan waktu tidak boleh negatif")
        if not (0.5 <= self.p_min < 1 and 0.5 <= self.p_min_surge < 1):
            raise KejarError("Peluang minimal harus 0,5 sampai di bawah 1")
        if not (0.5 <= self.pair_max <= 1.0 and 0.5 <= self.bid_sum < 1.0 and 0.5 <= self.repair_max <= 1.10):
            raise KejarError("Batas pasangan: total taker 0,5-1,00, total bid 0,5-0,99, perbaikan 0,5-1,10")
        if not (self.pair_shares >= 1 and self.maker_shares >= 1 and self.round_max_shares >= 1):
            raise KejarError("Jumlah saham Dua-Sisi minimal 1")
        if self.maker_stop_left_s < 0 or self.requote_s < 0 or self.requote_ticks < 1:
            raise KejarError("Waktu Dua-Sisi tidak boleh negatif, geser bid minimal 1 tick")
        return self

    @classmethod
    def from_dict(cls, raw: dict | None) -> "AccountConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (raw or {}).items() if k in known})


STRATEGY_SETS = {"dua-sisi": ("taker", "maker"), "kejar-balik": ("dasar", "proyeksi")}
ALL_STRATEGIES = tuple(x for v in STRATEGY_SETS.values() for x in v)
SET_NAME = {"dua-sisi": "Dua-Sisi", "kejar-balik": "Kejar-Balik"}
SET_TITLE = {"dua-sisi": "DUA·SISI", "kejar-balik": "KEJAR·BALIK"}


def default_accounts(strategy_set: str = "dua-sisi", bankroll: float | None = None) -> list[dict]:
    if strategy_set == "kejar-balik":
        accounts = [AccountConfig(),
                    AccountConfig(tag="A2", name="AKUN 2 · PROYEKSI", strategy="proyeksi", start_left_s=180.0,
                                  first_max_price=0.60)]
    else:
        accounts = [AccountConfig(tag="D1", name="AKUN 1 · TAKER", strategy="taker"),
                    AccountConfig(tag="D2", name="AKUN 2 · MAKER", strategy="maker")]
    for a in accounts:
        if bankroll:
            a.bankroll = float(bankroll)
    return [asdict(a) for a in accounts]


@dataclass
class KejarConfig:
    asset: str = "btc"
    minutes: int = 5
    latency_s: float = 0.3  # from signal to order in the book, like a real order
    fallback_fee_rate: float = 0.07  # when a market's fee schedule cannot be read
    fallback_fee_exp: float = 1.0
    stale_s: float = 5.0
    expire_hours: float = 24.0
    vol_window_s: int = 900
    web: bool = True
    web_port: int = 8080
    strategy_set: str = ""  # "dua-sisi" | "kejar-balik"; empty: that of the accounts given, else dua-sisi
    accounts: list = field(default_factory=list)  # empty: the two accounts of the set

    @property
    def set_name(self) -> str:
        return SET_NAME.get(self.strategy_set, self.strategy_set)

    def account_configs(self) -> list[AccountConfig]:
        return [AccountConfig.from_dict(a).validate() for a in self.accounts]

    def validate(self) -> "KejarConfig":
        if self.asset not in ("btc", "eth"):
            raise KejarError(f"Aset belum didukung: {self.asset}")
        if self.minutes not in (5, 15):
            raise KejarError("Panjang pasar harus 5 atau 15 menit")
        if not 0 <= self.latency_s <= 5:
            raise KejarError("Latensi harus 0 sampai 5 detik")
        if not 1024 <= int(self.web_port) <= 65535:
            raise KejarError("Port web harus 1024 sampai 65535")
        self.web_port = int(self.web_port)
        if not self.strategy_set:
            given = {(a or {}).get("strategy", "dasar") for a in self.accounts}
            self.strategy_set = "kejar-balik" if given and given <= set(STRATEGY_SETS["kejar-balik"]) else "dua-sisi"
        if self.strategy_set not in STRATEGY_SETS:
            raise KejarError(f"Strategi harus {' atau '.join(STRATEGY_SETS)}")
        if not self.accounts:
            self.accounts = default_accounts(self.strategy_set)
        accounts = self.account_configs()
        tags = [a.tag for a in accounts]
        if len(set(tags)) != len(tags):
            raise KejarError("Minimal satu akun, dengan tag berbeda")
        wrong = [a.tag for a in accounts if a.strategy not in STRATEGY_SETS[self.strategy_set]]
        if wrong:
            raise KejarError(f"Akun {', '.join(wrong)} bukan strategi {self.set_name} "
                             f"({' / '.join(STRATEGY_SETS[self.strategy_set])})")
        self.accounts = [asdict(a) for a in accounts]
        return self

    def switched(self, strategy_set: str) -> "KejarConfig":
        """The same settings with the other set of strategies (its two default accounts,
        with this bankroll)."""
        if strategy_set not in STRATEGY_SETS:
            raise KejarError(f"Strategi harus {' atau '.join(STRATEGY_SETS)}")
        self.validate()
        if strategy_set == self.strategy_set:
            return self
        bankroll = next((float(a["bankroll"]) for a in self.accounts if a.get("bankroll")), None)
        return replace(self, strategy_set=strategy_set, accounts=default_accounts(strategy_set, bankroll))

    @classmethod
    def from_dict(cls, raw: dict | None) -> "KejarConfig":
        raw = dict(raw or {})
        if "strategy_set" not in raw:
            # settings from before Dua-Sisi: Kejar-Balik's two accounts become Dua-Sisi's,
            # with the same bankroll (Dua-Sisi is the main strategy now)
            old = [a for a in raw.get("accounts") or [] if isinstance(a, dict)]
            if all(a.get("strategy", "dasar") in STRATEGY_SETS["kejar-balik"] for a in old):
                bankroll = next((a["bankroll"] for a in old if a.get("bankroll")), None)
                raw["strategy_set"], raw["accounts"] = "dua-sisi", default_accounts("dua-sisi", bankroll)
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in known})


# --- small pure helpers ---------------------------------------------------------------------

def size_for(i: int, sizes: list, mode: str) -> float | None:
    """Size of the i-th buy of a round (from 0), or None to stop."""
    if i < len(sizes):
        return float(sizes[i])
    if mode == "ulang_terakhir":
        return float(sizes[-1])
    if mode == "dari_awal":
        return float(sizes[i % len(sizes)])
    return None


def fill_buy(asks, shares: float, rate: float, exponent: float = 1.0, max_price: float = 0.99):
    """A taker buy that sweeps the asks (cheapest first) up to ``shares`` or the price
    cap: (shares got, average price, cost, fee, levels taken [(price, shares)])."""
    got = cost = fee = 0.0
    levels = []
    for price, size in sorted(asks):
        if price > max_price + EPS or got >= shares - EPS:
            break
        take = min(size, shares - got)
        if take <= EPS:
            continue
        got += take
        cost += take * price
        fee += take * taker_fee_per_share(price, rate, exponent)
        levels.append((price, take))
    return got, (cost / got if got > EPS else None), cost, round(fee, 6), levels


class Crossing:
    """Which side leads, with a dead band and an optional confirmation time, so that
    cents of jitter around the reference are not counted as crossings. UP when the
    signal is at least ``band`` above the reference (UP wins ties), DOWN when at
    least ``band`` below."""

    def __init__(self, band: float, confirm_s: float, side: int | None = None):
        self.band, self.confirm = float(band), float(confirm_s)
        self.side, self.cand, self.cand_t = side, None, None

    def raw(self, sig: float, ref: float, band: float | None = None) -> int | None:
        d = sig - ref
        band = self.band if band is None else float(band)
        if band <= 0:
            return UP if d >= 0 else DOWN
        return UP if d >= band - EPS else DOWN if d <= -band + EPS else None

    def update(self, t: float, sig: float, ref: float, band: float | None = None) -> int | None:
        """The new side once confirmed, else None."""
        r = self.raw(sig, ref, band)
        if r is None or r == self.side:
            self.cand = self.cand_t = None
            return None
        if r != self.cand:
            self.cand, self.cand_t = r, t
        if t - self.cand_t >= self.confirm - EPS:
            self.side, self.cand, self.cand_t = r, None, None
            return r
        return None

    def dump(self) -> dict:
        return {"side": self.side, "cand": self.cand, "cand_t": self.cand_t}

    @classmethod
    def load(cls, band: float, confirm_s: float, raw: dict | None) -> "Crossing":
        c = cls(band, confirm_s, (raw or {}).get("side"))
        c.cand, c.cand_t = (raw or {}).get("cand"), (raw or {}).get("cand_t")
        return c


def normal_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def twap_sd(sigma: float, m: int) -> float:
    """Standard deviation of a 60-second average when ``m`` seconds of it are still
    to come (random walk, ``sigma`` USD per sqrt second)."""
    return sigma * math.sqrt(m * (m + 1) * (2 * m + 1) / 6.0) / 60.0 if m > 0 else 0.0


def projection(mode: str, px: float | None, ref: float | None, sigma: float | None, sd_feed: float,
               left: float, past: list | None = None, width: int = 60) -> dict | None:
    """Where the market will settle, the move needed to flip it, and the chance UP
    wins. ``past``: one price per elapsed second of the averaging window (TWAP)."""
    if px is None or ref is None or sigma is None:
        return None
    left = max(0.0, left)
    if mode == "twap":
        m = min(width, max(0, int(math.ceil(left - EPS))))
        pts = list(past or [])[: width - m]
        filled = max(0, width - m - len(pts))  # seconds without a price count at the price of now
        ks = sum(pts) + px * filled
        proj = (ks + px * m) / width
        need = ((width * ref - ks) / m - px) if m > 0 else None
        sd = math.sqrt(twap_sd(sigma, m) ** 2 + sd_feed ** 2)
        move = sigma * math.sqrt(max(m, 1))
    else:
        proj, need = px, ref - px
        sd = math.sqrt(sigma * sigma * left + sd_feed ** 2)
        move = sigma * math.sqrt(max(left, 1.0))
    if sd <= 0:
        pu = 1.0 if proj >= ref else 0.0
    else:
        pu = normal_cdf((proj - ref) / sd)
    return {"proj": proj, "need": need, "pu": pu, "sd": sd, "n": len(past or []), "move": move}


def ask_surge(ask_hist, px_hist, side: int, now: float, window_s: float, cents: float,
              move_usd: float) -> float | None:
    """One side's ask jumped within ``window_s`` while the price barely moved toward
    that side (someone knows first)? The jump, else None."""
    a = [v for t, v in ask_hist if now - t <= window_s + EPS and v is not None]
    p = [v for t, v in px_hist if now - t <= window_s + EPS and v is not None]
    if len(a) < 2 or len(p) < 2:
        return None
    rise = a[-1] - min(a)
    toward = (p[-1] - min(p)) if side == UP else (max(p) - p[-1])
    return rise if rise >= cents - EPS and toward < move_usd else None


# --- the live price ---------------------------------------------------------------------------

class PriceHub:
    """A Chainlink-equivalent BTC price from every feed. Chainlink (the source the
    markets settle on) when it streams, with the move of the fastest exchange since
    its last update; without Chainlink, an exchange plus the offset to Chainlink it
    showed while both were live (learned slowly, about 30 s); without any websocket,
    the median of the REST quotes. A frozen feed (same price for 30 s) and a feed far
    from all the others are left out."""

    def __init__(self, chainlink_age: float = 5.0, ws_age: float = 3.0, rest_age: float = 10.0,
                 frozen_s: float = 30.0, alpha: float = 0.007):
        self.ages = {CHAINLINK: chainlink_age, **{n: ws_age for n in FAST}, **{n: rest_age for n in REST}}
        self.frozen_s, self.alpha = frozen_s, alpha
        self.quotes: dict[str, list] = {}  # name -> [price, last seen, last changed]
        self.off: dict[str, float] = {}  # name -> Chainlink - feed
        self.anchor = None  # (Chainlink price, its time, fast feed, fast price then)
        self.source = ""

    def update(self, name: str, price: float | None, now: float) -> None:
        if price is None or not math.isfinite(price) or price <= 0:
            return
        old = self.quotes.get(name)
        changed = now if old is None or old[0] != price else old[2]
        self.quotes[name] = [float(price), now, changed]

    def ok(self, name: str, now: float) -> bool:
        q = self.quotes.get(name)
        return bool(q) and now - q[1] <= self.ages.get(name, 5.0) and now - q[2] <= self.frozen_s

    def _live(self, now: float) -> dict[str, float]:
        """Fresh feeds on Chainlink's level, outliers removed."""
        vals = {n: self.quotes[n][0] + (0.0 if n == CHAINLINK else self.off.get(n, 0.0))
                for n in (CHAINLINK, *FAST, *REST) if self.ok(n, now)}
        if len(vals) >= 3:
            mid = statistics.median(vals.values())
            limit = max(0.004 * mid, 50.0)
            vals = {n: v for n, v in vals.items() if abs(v - mid) <= limit}
        return vals

    def learn(self, now: float) -> None:
        live = self._live(now)
        if CHAINLINK not in live:
            return
        c = self.quotes[CHAINLINK][0]
        for n in (*FAST, *REST):
            if n in live:
                d = c - self.quotes[n][0]
                self.off[n] = d if n not in self.off else self.off[n] + self.alpha * (d - self.off[n])

    def composite(self, now: float) -> tuple[float | None, str, bool]:
        """(price, source, fresh). ``fresh`` False means only an old price is known."""
        live = self._live(now)
        fast = [n for n in FAST if n in live]
        if CHAINLINK in live:
            c_price, c_seen = self.quotes[CHAINLINK][0], self.quotes[CHAINLINK][1]
            if fast:
                f = fast[0]
                if not self.anchor or self.anchor[:3] != (c_price, c_seen, f):
                    self.anchor = (c_price, c_seen, f, self.quotes[f][0])
                move = self.quotes[f][0] - self.anchor[3] if now - c_seen <= 3.0 else 0.0
                self.source = f"chainlink+{f.replace('-ws', '')}"
                return c_price + move, self.source, True
            self.source = CHAINLINK
            return c_price, self.source, True
        for f in fast:
            if f in self.off:
                self.source = f"{f.replace('-ws', '')}≈chainlink"
                return self.quotes[f][0] + self.off[f], self.source, True
        if fast:
            self.source = f"{fast[0].replace('-ws', '')} (belum disetarakan)"
            return self.quotes[fast[0]][0], self.source, True
        rest = [n for n in REST if n in live]
        if rest:
            self.source = "REST (lambat)"
            return statistics.median(live[n] for n in rest), self.source, True
        latest = max(self.quotes.items(), key=lambda kv: kv[1][1], default=None)
        if latest is None:
            return None, "", False
        name, q = latest
        return q[0] + (0.0 if name == CHAINLINK else self.off.get(name, 0.0)), name, False

    def view(self, now: float) -> dict:
        return {n: {"ok": self.ok(n, now), "price": q[0], "age": round(now - q[1], 1),
                    "off": round(self.off[n], 2) if n in self.off else None}
                for n, q in self.quotes.items()}


# --- state ------------------------------------------------------------------------------------

def new_stats() -> dict:
    return {"rounds_seen": 0, "rounds_played": 0, "wins": 0, "losses": 0, "flat": 0, "pnl_total": 0.0,
            "fees": 0.0, "worst": 0.0, "worst_ts": None, "best": 0.0, "max_cost": 0.0, "max_shares": 0.0,
            "max_buys": 0, "crosses_sum": 0, "crosses_max": 0, "last_level": 0, "buys": 0, "retry_buys": 0,
            "partial_buys": 0, "streak_loss": 0, "streak_loss_max": 0, "skips": {k: 0 for k in SKIP_KINDS},
            "src": {"live": 0, "twap": 0, "proyeksi": 0, "lonjak": 0}, "surges": 0,
            "est_n": 0, "est_diff_sum": 0.0, "est_diff_max": 0.0, "est_wrong": 0,
            "results": {"resmi": 0, "50-50": 0, "kedaluwarsa": 0}, "cross_dist": {}, "pnl_day": {}}


def new_account_state(cfg: AccountConfig, now: float) -> dict:
    return {"cash": float(cfg.bankroll), "bankroll": float(cfg.bankroll), "started": now, "broke_at": None,
            "cash_min": float(cfg.bankroll), "cash_min_ts": now, "first_cash_fail": None, "rounds": {},
            "done": [], "recent": [], "stats": new_stats(), "curve": [[now, float(cfg.bankroll)]]}


def new_state(cfg: KejarConfig, now: float) -> dict:
    return {"version": STATE_VERSION, "created_at": now, "config": asdict(cfg), "window": None,
            "unsettled": [], "calib": [], "events": [],
            "accounts": {a.tag: new_account_state(a, now) for a in cfg.account_configs()}}


def new_window(market: dict) -> dict:
    keys = ("market_id", "condition_id", "slug", "title", "start_ts", "end_ts", "up_token", "down_token",
            "min_size", "mode", "fee_rate", "fee_exp", "fees_enabled", "taker_delay_s", "tick")
    w = {k: market.get(k) for k in keys}
    w.update(mode=market.get("mode") or "titik", ref=None, ref_source=None, ref_at=None, point_raw=None,
             twap_raw=None, est=None, est_first=None, est_method=None)
    return w


def new_round(w: dict) -> dict:
    return {"start": int(w["start_ts"]), "end": int(w["end_ts"]), "market_id": w["market_id"], "slug": w.get("slug"),
            "ptb": None, "ptb_src": None, "ptb_est": None, "ptb_off": None, "ptb_wait": None, "side": None,
            "crosses": 0, "crosses_late": 0, "idx": 0, "buys": [], "up_sh": 0.0, "dn_sh": 0.0, "spent": 0.0,
            "fees": 0.0, "skips": {k: 0 for k in SKIP_KINDS}, "partial": 0, "status": "open", "winner": None,
            "win_src": None, "payout": 0.0, "pnl": 0.0, "cash_after": None, "pending": [], "retry": None,
            "surges": 0, "det": None, "logged": []}


def slim_round(r: dict) -> dict:
    keep = ("start", "end", "market_id", "ptb", "ptb_src", "ptb_off", "side", "crosses", "idx", "up_sh", "dn_sh",
            "spent", "fees", "winner", "win_src", "payout", "pnl", "cash_after", "partial", "surges", "cost_up",
            "cost_dn", "repairs", "chances")
    out = {k: r.get(k) for k in keep}
    out["buys"] = [{k: b.get(k) for k in ("left", "side", "want", "got", "avg", "cost", "fee", "src", "retry")}
                   for b in r.get("buys", [])]
    out["n_buys"] = len(r.get("buys", []))
    return out


# --- the shared engine ---------------------------------------------------------------------------

class Ctx:
    """What every account sees at one tick."""
    __slots__ = ("now", "w", "start", "end", "left", "px", "fresh", "ptb", "ptb_src", "mode", "twap", "twap_n",
                 "proj", "sigma")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))


class Engine:
    """The market, the price and the books, shared by every account. Feed it prices,
    books and results; it keeps the state dict that is saved and shown."""

    def __init__(self, cfg: KejarConfig, state: dict | None = None, now: float | None = None, log=None,
                 on_settled=None):
        now = time.time() if now is None else now
        self.cfg = cfg.validate()
        self.state = state or new_state(self.cfg, now)
        self.log = log or (lambda msg: None)
        self.on_settled = on_settled or (lambda tag, r: None)
        self.boot = now
        self.books: dict[str, Book] = {}
        self.tape = PriceTape(keep_s=max(1_800, self.cfg.vol_window_s + 120))
        self.taken: dict[tuple, list] = {}
        self.ws_ok = False  # the CLOB websocket is healthy (set by the runner)
        self.ask_hist = {UP: deque(maxlen=120), DOWN: deque(maxlen=120)}
        self.px_hist: deque = deque(maxlen=120)
        self.hist_start = None
        self.sigma: float | None = None
        self._sigma_at = -1
        self.ctx: Ctx | None = None
        self.basis_now = {"method": "point", "basis": 0.0, "sd": None, "n": 0}
        # the settings in force are saved with the state (accounts of the other set of
        # strategies keep their state, untouched, for a switch back)
        self.state["config"] = asdict(self.cfg)
        accounts = self.state.setdefault("accounts", {})
        self.accounts: list[Account] = []
        for ac in self.cfg.account_configs():
            st = accounts.setdefault(ac.tag, new_account_state(ac, now))
            if ac.strategy in STRATEGY_SETS["dua-sisi"]:
                from .duasisi import PairAccount  # here: duasisi itself builds on this module

                self.accounts.append(PairAccount(self, ac, st))
            else:
                self.accounts.append(Account(self, ac, st))
        self._recover(now)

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

    def _recover(self, now: float) -> None:
        """After a restart: orders that were on their way are gone, and rounds of a
        market that ended meanwhile wait for its result."""
        w = self.window
        for acct in self.accounts:
            for r in acct.s["rounds"].values():
                r["pending"], r["retry"] = [], None
                if r["status"] == "open" and (now >= r["end"] or not w or w["start_ts"] != r["start"]):
                    r["status"] = "tunggu"
                if r["status"] == "tunggu":  # also a round of an account back from the other set
                    self._queue_result(r["market_id"], r["start"], r["end"])
        if w and now >= w["end_ts"]:
            self.finish_window(now)

    def _queue_result(self, market_id, start, end) -> None:
        if market_id and not any(u["market_id"] == market_id for u in self.state["unsettled"]):
            self.state["unsettled"].append({"market_id": market_id, "start_ts": start, "end_ts": end})

    def fee_terms(self, w: dict | None = None) -> tuple[float, float]:
        """(rate, exponent) of the taker fee: the market's own schedule, 0 when Gamma
        says fees are off, else the conservative fallback."""
        w = w or self.window or {}
        if w.get("fees_enabled") == 0:
            return 0.0, 1.0
        if w.get("fee_rate") is not None:
            return float(w["fee_rate"]), float(w.get("fee_exp") or 1.0)
        return self.cfg.fallback_fee_rate, self.cfg.fallback_fee_exp

    def latency(self) -> float:
        return self.cfg.latency_s + float((self.window or {}).get("taker_delay_s") or 0.0)

    def book_ok(self, token: str, now: float) -> bool:
        b = self.books.get(token)
        if not b or not b.updated:
            return False
        return (b.source == "ws" and self.ws_ok) or now - b.updated <= 5.0

    def available_asks(self, token: str, now: float) -> list[tuple[float, float]]:
        book = self.books.get(token)
        if not book:
            return []
        out = []
        for price, size in sorted(book.asks.items()):
            left = size - self._taken(token, price, now)
            if left > EPS:
                out.append((price, left))
        return out

    def _taken(self, token: str, price: float, now: float) -> float:
        rows = self.taken.get((token, round(price, 4)))
        if not rows:
            return 0.0
        rows[:] = [(t, q) for t, q in rows if now - t < TAKEN_S]
        return sum(q for _, q in rows)

    def take(self, token: str, levels: list, now: float) -> None:
        for price, qty in levels:
            self.taken.setdefault((token, round(price, 4)), []).append((now, qty))
        if len(self.taken) > 200:
            self.taken = {k: v for k, v in self.taken.items() if v and now - v[-1][0] < TAKEN_S}

    def on_trade(self, token: str, price: float, size: float, side: str, now: float, key=None,
                 trade_ts: float | None = None) -> float:
        """A real Polymarket trade, for the accounts that rest bids (Dua-Sisi maker)."""
        return sum(a.on_trade(token, price, size, side, now, key=key, trade_ts=trade_ts)
                   for a in self.accounts if hasattr(a, "on_trade"))

    def on_book_change(self, token: str) -> None:
        for a in self.accounts:
            if hasattr(a, "on_book_change"):
                a.on_book_change(token)

    def resting(self) -> bool:
        """Does any account have a bid in the book (so trades matter)?"""
        return any(a.resting() for a in self.accounts if hasattr(a, "resting"))

    def fill(self, token: str, size: float, cap: float, now: float) -> dict | None:
        """A taker buy against the book of now; None when there is no usable book."""
        if not self.book_ok(token, now):
            return None
        book = self.books[token]
        if not book.asks:
            return None
        rate, exp = self.fee_terms()
        got, avg, cost, fee, levels = fill_buy(self.available_asks(token, now), size, rate, exp, cap)
        return {"got": got, "avg": avg, "cost": cost, "fee": fee, "levels": levels, "ask": book.best_ask()}

    # -- the market --

    def set_market(self, market: dict, now: float) -> None:
        w = self.window
        if w and w["market_id"] == market["market_id"]:
            if market.get("ref") and w["ref_source"] != "resmi":
                self.set_official_ref(market["ref"], now)
            return
        if w:
            self.finish_window(now)
        self.state["window"] = new_window(market)
        self.hist_start = None
        self.event(now, "info", f"pasar baru {wib(market['start_ts'])}-{wib(market['end_ts'])} WIB")
        if market.get("ref"):
            self.set_official_ref(market["ref"], now)

    def _capture_raw(self, now: float) -> None:
        """Our own price at the start (and its 60-second average before), to estimate
        the reference until Polymarket publishes it, and to calibrate later."""
        w = self.window
        start = w["start_ts"]
        if w["point_raw"] is None and now >= start + 1:
            w["point_raw"] = self.tape.at(start, max_back=3)
        if w["twap_raw"] is None and now >= start and self.tape.observed(start - 60, start) >= 48:
            prices = self.tape.series(start - 60, start)
            w["twap_raw"] = sum(prices) / len(prices) if prices else None

    def set_official_ref(self, ref: float, now: float) -> None:
        w = self.window
        if not w or not ref or w["ref_source"] == "resmi":
            return
        self._capture_raw(now)
        w["ref"], w["ref_source"], w["ref_at"] = float(ref), "resmi", now
        row = {"start": w["start_ts"], "ref": float(ref),
               "point": float(ref) - w["point_raw"] if w["point_raw"] is not None else None,
               "twap": float(ref) - w["twap_raw"] if w["twap_raw"] is not None else None}
        calib = self.state["calib"]
        if (row["point"] is not None or row["twap"] is not None) and not any(c["start"] == row["start"] for c in calib):
            calib.append(row)
            del calib[:-CALIB_KEEP]
        note = ""
        if w["est_first"] is not None:
            note = f", taksiran tadi {w['est_first']:,.2f} (selisih {ref - w['est_first']:+.2f})"
        self.event(now, "patokan", f"patokan RESMI {wib(w['start_ts'])}: {ref:,.2f}{note}")

    def basis_info(self, mode: str) -> dict:
        """The offset between the official reference and our price (median of the last
        hour), for the estimator that has matched it best."""
        rows = self.state["calib"][-CALIB_USE:]
        found = {}
        for method in ("point", "twap"):
            vals = [r[method] for r in rows if r.get(method) is not None]
            if len(vals) >= 3:
                med = statistics.median(vals)
                found[method] = (med, statistics.pstdev([v - med for v in vals]), len(vals))
        method = "twap" if mode == "twap" else "point"
        if "point" in found and "twap" in found and min(found["point"][2], found["twap"][2]) >= 5:
            method = min(found, key=lambda m: found[m][1])
        elif method not in found and found:
            method = next(iter(found))
        med, sd, n = found.get(method, (0.0, None, 0))
        return {"method": method, "basis": med, "sd": sd, "n": n,
                "by_method": {m: v[0] for m, v in found.items()}}

    def finish_window(self, now: float) -> None:
        w = self.window
        if not w:
            return
        played = False
        for acct in self.accounts:
            r = acct.s["rounds"].get(str(w["start_ts"]))
            if r:
                played = True
                if r["status"] == "open":
                    acct.close_round(r)
        if played:
            self._queue_result(w["market_id"], w["start_ts"], w["end_ts"])
        self.state["window"] = None

    # -- every tick --

    def tick(self, now: float, price: float | None, source: str, fresh: bool) -> None:
        w = self.window
        if price is not None and fresh:
            self.tape.add(now, price, source)
        if not w:
            self.ctx = None
            return
        if now >= w["end_ts"]:
            self.finish_window(now)
            self.ctx = None
            return
        self._capture_raw(now)
        b = self.basis_now = self.basis_info(w["mode"])
        px = price + b["basis"] if (price is not None and fresh) else None
        start, end = w["start_ts"], w["end_ts"]
        if w["ref_source"] == "resmi":
            ptb, ptb_src = w["ref"], "resmi"
        else:
            ptb, ptb_src = self._estimate(w, b), None
            if ptb is not None:
                ptb_src = "estimasi"
                w["est"], w["est_method"] = ptb, b["method"]
                if w["est_first"] is None:
                    w["est_first"] = ptb
        twap = twap_n = None
        past: list = []
        if now >= end - 60:
            past = [p + b["basis"] for p in self.tape.series(end - 60, min(now, end))]
            twap_n = self.tape.observed(end - 60, min(now, end))
            twap = sum(past) / len(past) if past else None
        if int(now) != self._sigma_at:
            self._sigma_at = int(now)
            self.sigma = self._vol(now)
        proj = None
        if now >= end - 60 and ptb is not None:
            sd_feed = max(b["sd"] or 0.0, 0.00003 * ptb) if b["n"] >= 3 else 0.00003 * ptb
            proj = projection(w["mode"], px, ptb, self.sigma, sd_feed, end - now, past)
        self._track_asks(now, w, px)
        self.ctx = ctx = Ctx(now=now, w=w, start=start, end=end, left=end - now, px=px, fresh=px is not None,
                             ptb=ptb, ptb_src=ptb_src, mode=w["mode"], twap=twap, twap_n=twap_n, proj=proj,
                             sigma=self.sigma)
        for acct in self.accounts:
            acct.step(ctx)

    def _estimate(self, w: dict, b: dict) -> float | None:
        """Our estimate of the reference: the best-matching estimator, else the other
        one, each moved by its own measured offset."""
        raw = {"point": w["point_raw"], "twap": w["twap_raw"]}
        for method in (b["method"], "twap" if b["method"] == "point" else "point"):
            if raw[method] is not None:
                return raw[method] + b.get("by_method", {}).get(method, 0.0)
        return None

    def _vol(self, now: float) -> float | None:
        """BTC volatility, USD per sqrt second, from the last 15 minutes."""
        window = self.cfg.vol_window_s
        if self.tape.observed(now - window, now + 1) < 60:
            return None
        return self.tape.vol(now, window, 0.5)

    def _track_asks(self, now: float, w: dict, px: float | None) -> None:
        if self.hist_start != w["start_ts"]:
            self.hist_start = w["start_ts"]
            self.px_hist.clear()
            for h in self.ask_hist.values():
                h.clear()
        for side, token in ((UP, w["up_token"]), (DOWN, w["down_token"])):
            ok = self.book_ok(token, now)
            self.ask_hist[side].append((now, self.books[token].best_ask() if ok else None))
        self.px_hist.append((now, px))

    # -- results --

    def due_for_result(self, now: float) -> list[dict]:
        return [u for u in self.state["unsettled"] if now >= u["end_ts"]]

    def expired(self, now: float) -> list[dict]:
        return [u for u in self.state["unsettled"] if now >= u["end_ts"] + self.cfg.expire_hours * 3600]

    def settle(self, market_id: str, payout_up: float | None, now: float, expired: bool = False) -> list:
        """Close every account's round of this market with Polymarket's result (the
        payout of one UP share: 1, 0 or 0.5); ``expired`` refunds instead."""
        entry = next((u for u in self.state["unsettled"] if u["market_id"] == market_id), None)
        if entry is None:
            return []
        done = []
        for acct in self.accounts:
            r = acct.s["rounds"].get(str(entry["start_ts"]))
            if r and r["market_id"] == market_id:
                acct.settle(r, payout_up, now, expired)
                done.append((acct.cfg.tag, r))
                self.on_settled(acct.cfg.tag, r)
        self.state["unsettled"].remove(entry)
        if done and not expired:
            winner = "UP" if payout_up > 0.5 else "DOWN" if payout_up < 0.5 else "50-50"
            self.event(now, "hasil", f"hasil resmi {wib(entry['start_ts'])}: {winner} menang")
        return done


# --- one account ---------------------------------------------------------------------------------

class Account:
    """One virtual account playing the Kejar-Balik rules."""

    def __init__(self, engine: Engine, cfg: AccountConfig, state: dict):
        self.e, self.cfg, self.s = engine, cfg, state
        self.det: dict[str, Crossing] = {}
        self.surge: dict | None = None
        self.noise_until = 0.0
        self.badge = "tunggu"
        self.note = ""
        for key, r in state["rounds"].items():
            self.det[key] = Crossing.load(cfg.band_usd, cfg.confirm_s, r.get("det"))

    # -- money --

    def locked(self) -> float:
        return sum(r["spent"] for r in self.s["rounds"].values())

    def equity(self) -> float:
        return self.s["cash"] + self.locked()

    def log(self, now: float, kind: str, text: str) -> None:
        self.e.event(now, kind, f"{self.cfg.tag} {text}")

    # -- every tick --

    def step(self, c: Ctx) -> None:
        cfg, s = self.cfg, self.s
        key = str(int(c.start))
        r = s["rounds"].get(key)
        if r is None and self.e.boot <= c.start + 5 and c.now < c.end and int(c.start) not in s["done"]:
            r = s["rounds"][key] = new_round(c.w)
            self.det[key] = Crossing(cfg.band_usd, cfg.confirm_s)
        if r is None:
            self.badge, self.note = "tunggu", "menunggu ronde baru (bot menyala di tengah ronde)"
            return
        if r["status"] != "open":
            return
        while r["pending"] and c.now - r["pending"][0]["t"] >= self.e.latency() - EPS:
            order = r["pending"].pop(0)
            self.buy(r, c, order["side"], order["t"], order.get("src", "live"), order.get("sig"))
        sig, band, src, ref_dec = c.px, cfg.band_usd, "live", None
        if cfg.strategy == "proyeksi":
            self._surge(c, r)
            if c.now >= c.end - 60 and c.proj is not None:
                pu, sx = c.proj["pu"], (self.surge or {}).get("side")
                up_ok = pu >= (cfg.p_min_surge if sx == UP else cfg.p_min) and sx != DOWN
                dn_ok = (1 - pu) >= (cfg.p_min_surge if sx == DOWN else cfg.p_min) and sx != UP
                sig, ref_dec, band = (1.0 if up_ok else -1.0 if dn_ok else 0.0), 0.0, 0.5
                src = "lonjak" if sx is not None and (up_ok or dn_ok) else "proyeksi"
            elif c.now >= c.end - 60:
                sig = None  # no projection yet (not enough price history): wait
        elif cfg.twap_last and c.mode == "twap" and c.now >= c.end - 60:
            sig, band, src = (c.twap if c.twap is not None else c.px), cfg.twap_band_usd, "twap"
        if not c.fresh:
            sig = None
        trade_ref = c.ptb if (c.ptb_src == "resmi" or cfg.allow_estimated_ref) else None
        waiting = cfg.start_left_s > 0 and c.left > cfg.start_left_s
        self._badge(c, r, trade_ref, waiting, sig)
        if s["broke_at"] and cfg.stop_when_broke:
            return
        if trade_ref is None or sig is None or waiting:
            r["det"] = self.det[key].dump()
            return
        if r["ptb_src"] is None and c.ptb_src == "estimasi":
            r["ptb_est"] = c.ptb
        if c.ptb_src == "resmi" and r["ptb_off"] is None:
            r["ptb_off"] = c.ptb
            if r["ptb_wait"] is None:
                r["ptb_wait"] = round(c.now - c.start, 1)
        if r["ptb_src"] != "resmi":
            r["ptb"], r["ptb_src"] = c.ptb, c.ptb_src
        det = self.det[key]
        ref = trade_ref if ref_dec is None else ref_dec
        new = det.update(c.now, sig, ref, band)
        if new is not None:
            if r["side"] is not None:
                r["crosses"] += 1
                if c.left < cfg.stop_last_s:
                    r["crosses_late"] += 1
            r["side"] = new
            r["pending"].append({"side": new, "t": c.now, "src": src, "sig": c.px if src == "live" else None})
        elif (r["retry"] is not None and not r["pending"] and det.side == r["retry"]
              and det.raw(sig, ref, band) == r["retry"]):
            r["pending"].append({"side": r["retry"], "t": c.now, "src": src, "sig": c.px if src == "live" else None})
        r["det"] = det.dump()

    def _badge(self, c: Ctx, r: dict, trade_ref, waiting: bool, sig) -> None:
        cfg = self.cfg
        if self.s["broke_at"] and cfg.stop_when_broke:
            self.badge, self.note = "habis", "modal habis: tidak beli lagi"
        elif not c.fresh:
            self.badge, self.note = "harga_mati", "harga live mati: tidak beli dulu"
        elif trade_ref is None:
            self.badge, self.note = "patokan", "menunggu patokan resmi Polymarket"
        elif waiting:
            self.badge, self.note = "mulai", f"mulai beli di sisa {cfg.start_left_s:g} detik"
        elif sig is None:
            self.badge, self.note = "proyeksi", "menunggu data volatilitas untuk proyeksi"
        elif r["side"] is None:
            self.badge, self.note = "ambang", f"di dalam ambang ±${cfg.band_usd:g}"
        else:
            held = f"pegang {SIDE[r['side']]}" if r["buys"] else f"sinyal {SIDE[r['side']]}, belum beli"
            self.badge, self.note = ("up" if r["side"] == UP else "down"), held

    def _surge(self, c: Ctx, r: dict) -> None:
        cfg, e = self.cfg, self.e
        if self.surge and (c.now > self.surge["until"] or self.surge["start"] != c.start):
            self.surge = None
        for side in (UP, DOWN):
            rise = ask_surge(e.ask_hist[side], e.px_hist, side, c.now, cfg.surge_window_s, cfg.surge_cents,
                             cfg.surge_move_usd)
            if rise is None:
                continue
            if self.surge and self.surge["side"] != side and c.now - self.surge["t"] <= cfg.surge_window_s:
                # both asks jumping together: sellers pulled their orders, not a direction
                self.surge = None
                self.noise_until = c.now + cfg.surge_hold_s
                continue
            if c.now < self.noise_until:
                continue
            if not self.surge or self.surge["side"] != side:
                self.surge = {"side": side, "rise": rise, "until": c.now + cfg.surge_hold_s, "t": c.now,
                              "start": c.start}
                r["surges"] += 1
                self.s["stats"]["surges"] += 1
                if c.now >= c.end - 60:
                    self.log(c.now, "alarm", f"ALARM ask {SIDE[side]} naik {rise * 100:.0f}¢ dalam "
                                             f"{cfg.surge_window_s:g}s tanpa harga live bergerak")
            else:
                self.surge["until"] = c.now + cfg.surge_hold_s

    # -- buying --

    def _skip(self, r: dict, kind: str, now: float, side: int, why: str, quiet: bool = False) -> None:
        """Count and log a buy that did not happen. A retry of the same wait (``quiet``)
        is not counted again, as in flip-sim."""
        if quiet:
            return
        r["skips"][kind] = r["skips"].get(kind, 0) + 1
        self.s["stats"]["skips"][kind] = self.s["stats"]["skips"].get(kind, 0) + 1
        if kind not in r["logged"]:
            r["logged"].append(kind)
            self.log(now, "lewati", f"LEWATI {wib(r['start'])} {SIDE[side]}: {why}")

    def buy(self, r: dict, c: Ctx, side: int, t_sig: float, src: str, sig_at: float | None) -> None:
        cfg, s, now = self.cfg, self.s, c.now
        left = r["end"] - t_sig
        prev = r.get("retry")
        r["retry"] = None
        size = size_for(r["idx"], cfg.sizes, cfg.after_sizes)
        if s["broke_at"] and cfg.stop_when_broke:
            return self._skip(r, "saldo", now, side, "modal sudah habis")
        if left < cfg.stop_last_s:
            return self._skip(r, "akhir", now, side, f"sisa {left:.0f} dtk < {cfg.stop_last_s:g} dtk")
        if size is None:
            return self._skip(r, "urutan_habis", now, side, "urutan saham sudah sampai akhir")
        minimum = float(c.w.get("min_size") or 5.0)
        if size < minimum - EPS:
            if cfg.below_min == "tolak":
                r["idx"] += 1
                return self._skip(r, "minimum", now, side, f"{size:g} saham di bawah minimal pasar {minimum:g}")
            size = minimum
        token = c.w["up_token"] if side == UP else c.w["down_token"]
        cap = min(cfg.max_price, cfg.first_max_price) if r["idx"] == 0 else cfg.max_price
        fill = self.e.fill(token, size, cap, now)
        if fill is None:
            r["retry"] = side
            return self._skip(r, "book", now, side, "order book belum tersedia, coba lagi", quiet=prev == side)
        if fill["got"] <= EPS:
            r["retry"] = side
            return self._skip(r, "harga", now, side, f"ask {fill['ask'] * 100:.0f}¢ di atas batas {cap * 100:.0f}¢, "
                                                     f"tunggu ask turun", quiet=prev == side)
        total = fill["cost"] + fill["fee"]
        if total > s["cash"] + EPS:
            if not s["first_cash_fail"]:
                s["first_cash_fail"] = {"t": now, "ronde": r["start"], "butuh": total, "saldo": s["cash"],
                                        "saham": size}
            return self._skip(r, "saldo", now, side, f"butuh ${total:.2f}, saldo ${s['cash']:.2f}")
        self.e.take(token, fill["levels"], now)
        got, avg = fill["got"], fill["avg"]
        partial = got < size - EPS
        s["cash"] -= total
        if s["cash"] < s["cash_min"]:
            s["cash_min"], s["cash_min_ts"] = s["cash"], now
        r["buys"].append({"t": now, "left": round(left, 1), "side": side, "want": size, "got": got, "avg": avg,
                          "ask": fill["ask"], "cost": fill["cost"], "fee": fill["fee"], "partial": partial,
                          "retry": prev == side, "src": src, "ptb_src": r.get("ptb_src"), "ptb_at": r.get("ptb"),
                          "sig_at": sig_at, "lat": round(now - t_sig, 2)})
        r["idx"] += 1
        r["spent"] += total
        r["fees"] += fill["fee"]
        r["partial"] += int(partial)
        r["up_sh" if side == UP else "dn_sh"] += got
        stats = s["stats"]
        stats["buys"] += 1
        stats["retry_buys"] += int(prev == side)
        stats["partial_buys"] += int(partial)
        stats["src"][src] = stats["src"].get(src, 0) + 1
        notes = (" [TWAP]" if src == "twap" else " [proyeksi]" if src == "proyeksi" else " [alarm]" if src == "lonjak"
                 else "") + (f" [sebagian {got:g}/{size:g}]" if partial else "") + (" [setelah ask turun]"
                                                                                    if prev == side else "")
        self.log(now, "beli", f"BELI {wib(r['start'])} {SIDE[side]} {got:g} saham @ {avg * 100:.1f}¢ biaya "
                              f"${total:.2f} (fee ${fill['fee']:.3f}) sisa {left:.0f}s saldo ${s['cash']:.2f}{notes}")

    def close_round(self, r: dict) -> None:
        r["status"], r["pending"], r["retry"] = "tunggu", [], None

    # -- results --

    def settle(self, r: dict, payout_up: float | None, now: float, expired: bool) -> None:
        s, stats = self.s, self.s["stats"]
        if expired or payout_up is None:
            payout, r["winner"], r["win_src"] = r["spent"], None, "kedaluwarsa"
        else:
            payout = r["up_sh"] * payout_up + r["dn_sh"] * (1.0 - payout_up)
            r["winner"] = "UP" if payout_up > 0.5 else "DOWN" if payout_up < 0.5 else "50-50"
            r["win_src"] = "resmi" if r["winner"] != "50-50" else "50-50"
        r["payout"], r["pnl"] = payout, payout - r["spent"]
        s["cash"] += payout
        r["cash_after"], r["status"] = s["cash"], "beres"
        stats["rounds_seen"] += 1
        stats["results"][r["win_src"]] = stats["results"].get(r["win_src"], 0) + 1
        stats["crosses_sum"] += r["crosses"]
        stats["crosses_max"] = max(stats["crosses_max"], r["crosses"])
        dist = stats["cross_dist"]
        dist[str(r["crosses"])] = dist.get(str(r["crosses"]), 0) + 1
        if r["buys"]:
            pnl = r["pnl"]
            stats["rounds_played"] += 1
            if pnl > 1e-9:
                stats["wins"] += 1
                stats["streak_loss"] = 0
            elif pnl < -1e-9:
                stats["losses"] += 1
                stats["streak_loss"] += 1
                stats["streak_loss_max"] = max(stats["streak_loss_max"], stats["streak_loss"])
            else:
                stats["flat"] += 1
            stats["pnl_total"] += pnl
            stats["fees"] += r["fees"]
            if pnl < stats["worst"]:
                stats["worst"], stats["worst_ts"] = pnl, r["start"]
            stats["best"] = max(stats["best"], pnl)
            stats["max_cost"] = max(stats["max_cost"], r["spent"])
            stats["max_shares"] = max(stats["max_shares"], r["up_sh"] + r["dn_sh"])
            stats["max_buys"] = max(stats["max_buys"], len(r["buys"]))
            stats["last_level"] += int(r["idx"] >= len(self.cfg.sizes))
            day = wib_date(r["end"])
            stats["pnl_day"][day] = stats["pnl_day"].get(day, 0.0) + pnl
            for old in sorted(stats["pnl_day"])[:-14]:
                del stats["pnl_day"][old]
            if r["ptb_est"] is not None and r["ptb_off"] is not None:
                diff = abs(r["ptb_off"] - r["ptb_est"])
                stats["est_n"] += 1
                stats["est_diff_sum"] += diff
                stats["est_diff_max"] = max(stats["est_diff_max"], diff)
                for b in r["buys"]:
                    if b.get("ptb_src") == "estimasi" and b.get("sig_at") is not None:
                        right = UP if b["sig_at"] >= r["ptb_off"] else DOWN
                        stats["est_wrong"] += int(right != b["side"])
            curve = s["curve"]
            curve.append([now, self.equity()])
            del curve[:-MAX_CURVE]
            self.log(now, "menang" if pnl > 1e-9 else "kalah" if pnl < -1e-9 else "info",
                     f"HASIL {wib(r['start'])} {r['winner'] or 'dikembalikan'} ({r['win_src']}) UP {r['up_sh']:g} / "
                     f"DOWN {r['dn_sh']:g} saham, biaya ${r['spent']:.2f}, terima ${payout:.2f}, PnL {pnl:+.2f}, "
                     f"saldo ${s['cash']:.2f}")
        key = str(r["start"])
        s["rounds"].pop(key, None)
        self.det.pop(key, None)
        s["done"].append(r["start"])
        del s["done"][:-50]
        s["recent"].append(slim_round(r))
        del s["recent"][:-MAX_RECENT]
        self.check_broke(now)

    def check_broke(self, now: float) -> None:
        s = self.s
        waiting = any(r["spent"] > 0 for r in s["rounds"].values())
        if not s["broke_at"] and not waiting and s["cash"] < self.cfg.sizes[0] * 0.5:
            s["broke_at"] = now
            hours = (now - s["started"]) / 3600
            self.log(now, "kalah", f"MODAL HABIS: saldo ${s['cash']:.2f}, bertahan {hours:.1f} jam")

    # -- for the dashboards --

    def view(self, now: float) -> dict:
        cfg, s, c = self.cfg, self.s, self.e.ctx
        r = s["rounds"].get(str(int(c.start))) if c else None
        rnd = None
        if r:
            nxt = size_for(r["idx"], cfg.sizes, cfg.after_sizes)
            rnd = {"start": r["start"], "end": r["end"], "side": r["side"], "crosses": r["crosses"], "idx": r["idx"],
                   "next_size": nxt, "up_sh": r["up_sh"], "dn_sh": r["dn_sh"], "spent": r["spent"],
                   "if_up": r["up_sh"] - r["spent"], "if_down": r["dn_sh"] - r["spent"], "fees": r["fees"],
                   "retry": r["retry"], "pending": len(r["pending"]), "ptb_src": r["ptb_src"],
                   "buys": [{k: b.get(k) for k in ("t", "left", "side", "want", "got", "avg", "cost", "fee", "src",
                                                   "partial")} for b in r["buys"][-6:]],
                   "sides": [b["side"] for b in r["buys"]], "status": r["status"]}
        st = s["stats"]
        played = st["rounds_played"]
        return {"tag": cfg.tag, "name": cfg.name, "strategy": cfg.strategy, "cash": s["cash"], "bankroll": s["bankroll"],
                "equity": self.equity(), "locked": self.locked(), "pnl": s["cash"] + self.locked() - s["bankroll"],
                "broke_at": s["broke_at"], "started": s["started"], "cash_min": s["cash_min"],
                "cash_min_ts": s["cash_min_ts"], "first_cash_fail": s["first_cash_fail"], "badge": self.badge,
                "note": self.note, "sizes": cfg.sizes, "round": rnd,
                "surge": ({"side": self.surge["side"], "rise": self.surge["rise"],
                           "left": round(self.surge["until"] - now, 1)} if self.surge else None),
                "settings": {"band_usd": cfg.band_usd, "twap_band_usd": cfg.twap_band_usd, "p_min": cfg.p_min,
                             "start_left_s": cfg.start_left_s, "first_max_price": cfg.first_max_price,
                             "max_price": cfg.max_price, "stop_last_s": cfg.stop_last_s},
                "stats": {k: st[k] for k in ("rounds_seen", "rounds_played", "wins", "losses", "flat", "pnl_total",
                                             "fees", "worst", "best", "max_cost", "streak_loss_max", "buys",
                                             "crosses_max", "last_level", "surges", "est_n", "est_wrong")}
                | {"crosses_avg": st["crosses_sum"] / st["rounds_seen"] if st["rounds_seen"] else 0.0,
                   "win_rate": st["wins"] / played if played else None,
                   "pnl_today": st["pnl_day"].get(wib_date(now), 0.0)},
                "recent": s["recent"][-10:], "curve": s["curve"][-200:]}
