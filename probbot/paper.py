"""Live simulation (paper trading): the model decides on real, open Polymarket
markets in real time, with virtual money.

Read-only like the rest of probbot: it lists open markets (Gamma), reads their
live order books (CLOB ``/book``) and later their results (Gamma). It never
places an order and needs no key or wallet.

The rules are the backtest's. The models are fitted on the research snapshots
(``data/snapshots_24h.csv``) and fitted again when the daily research rewrites
them. Each market is judged once, when it is about ``horizon_hours`` from its
scheduled end, like a backtest snapshot. A side is bought only when the model's
probability beats the price plus the official taker fee by the safety margin,
with fractional Kelly stakes under the same caps. The one difference is the
price: instead of a historical price plus a fixed slippage, it walks the real
asks, so a bigger order pays the dearer levels it would really take, and it buys
nothing at a level that no longer clears the margin.

Files in ``<base>/paper``: config.json (settings for a new simulation),
state.json (cash, open positions, markets waiting for their result, recent
events; rewritten atomically), trades.csv (settled trades) and penilaian.csv
(every judged market once its result is known: the forward accuracy test). A row
is appended before the state that drops it is saved, so a crash can repeat a row
but never lose one; readers drop the repeats.
"""
from __future__ import annotations

import csv
import fcntl
import json
import math
import os
import time
import traceback
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import requests

from .data import load_snapshots
from .edge import MAX_BUY_PRICE
from .fees import DEFAULT_FEE_EXPONENT, FeeSchedule, taker_fee_per_share
from .kelly import stake_size
from .metrics import bootstrap_ratio_ci, brier
from .models import make_model
from .polymarket import (
    Client, UnexpectedResponse, describe_error, fetch_book, fetch_markets_by_id, http_status, iter_open_markets,
    parse_open_market, parse_resolution,
)
from .report import fmt_money

LIVE_MODELS = ("binned", "recalib")
STATE_VERSION = 1
MIN_TRADES = 100  # as the backtest: fewer settled trades cannot pass
MAX_EVENTS = 40
MAX_CURVE = 1_000
SETTLE_ALL_EVERY = 1_800  # seconds; markets can resolve before their scheduled end
HEARTBEAT_EVERY = 30
LOG_MAX_BYTES = 1_000_000
WIB = timezone(timedelta(hours=7), "WIB")

TRADE_COLUMNS = [
    "id", "market_id", "event_id", "question", "side", "label", "token_id", "opened_at", "end_ts",
    "shares", "cost", "price", "fee", "levels", "best_ask", "p_market", "p_model", "prob_win", "edge",
    "fee_source", "settled_at", "outcome", "payout", "profit", "status",
]
EVAL_COLUMNS = [
    "market_id", "event_id", "question", "category", "judged_at", "end_ts", "p_market", "price_source",
    "yes_bid", "yes_ask", "no_bid", "no_ask", "p_binned", "p_recalib", "model", "p_model", "decision",
    "reason", "edge", "fee_rate", "fee_source", "position", "outcome", "resolved_at",
]
REASONS = {
    "beli": "beli",
    "edge_kecil": "edge kecil",
    "tanpa_penjual": "tak ada penjual",
    "modal_tidak_cukup": "modal virtual habis/terkunci",
    "likuiditas_tipis": "penjual terlalu sedikit",
    "di_bawah_order_minimum": "di bawah order minimum",
    "tanpa_harga": "tanpa harga",
    "tanpa_order_book": "tanpa order book",
    "durasi_pendek": "pasar terlalu singkat",
}


class SimError(RuntimeError):
    """A planned stop whose message is meant for the user as it is."""


@dataclass
class PaperConfig:
    model: str = "binned"
    horizon_hours: float = 24.0  # judge a market this long before its scheduled end
    window_hours: float = 6.0  # ...or up to this much later, after a restart
    interval_minutes: float = 5.0
    bankroll: float = 1_000.0
    min_volume: float = 10_000.0
    min_duration_hours: float = 48.0
    kelly_fraction: float = 0.25
    max_position: float = 0.05
    max_exposure: float = 0.50
    safety_margin: float = 0.02
    min_stake: float = 1.0
    resolution_lag_hours: float = 48.0  # a snapshot trains the models once its outcome was public
    expire_days: float = 60.0  # give up on a market that has no result this long after its end

    def validate(self) -> "PaperConfig":
        if self.model not in LIVE_MODELS:
            raise SimError(f"Model simulasi harus salah satu dari: {', '.join(LIVE_MODELS)}")
        if not self.bankroll > 0:
            raise SimError("Modal virtual harus lebih dari 0")
        if not 0 < self.window_hours <= self.horizon_hours:
            raise SimError("Jendela penilaian harus lebih dari 0 dan tidak melebihi horizon")
        if not self.interval_minutes >= 1:
            raise SimError("Jeda pindai minimal 1 menit")
        return self

    @classmethod
    def from_dict(cls, raw: dict | None) -> "PaperConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (raw or {}).items() if k in known})


@dataclass
class Paths:
    dir: Path
    config: Path = field(init=False)
    state: Path = field(init=False)
    trades: Path = field(init=False)
    evals: Path = field(init=False)
    log: Path = field(init=False)
    lock: Path = field(init=False)
    pid: Path = field(init=False)
    problem: Path = field(init=False)

    def __post_init__(self):
        self.config = self.dir / "config.json"
        self.state = self.dir / "state.json"
        self.trades = self.dir / "trades.csv"
        self.evals = self.dir / "penilaian.csv"
        self.log = self.dir / "simulasi.log"
        self.lock = self.dir / "simulasi.lock"
        self.pid = self.dir / "simulasi.pid"
        self.problem = self.dir / "galat.json"


def paths(base: Path) -> Paths:
    return Paths(Path(base) / "paper")


# --- files ---------------------------------------------------------------------------

def write_json(path: Path, data) -> None:
    """Write JSON atomically: readers see the old file or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    """The file's JSON, or None when it is missing or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def append_row(path: Path, columns: list[str], row: dict) -> None:
    """Append one CSV row, header first in a new file, and flush it to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a+", newline="", encoding="utf-8") as fh:
        if not new:  # a crash in the middle of a row must not glue the next row to it
            fh.seek(0, os.SEEK_END)
            fh.seek(fh.tell() - 1)
            if fh.read(1) != "\n":
                fh.write("\n")
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow({k: _csv_value(row.get(k)) for k in columns})
        fh.flush()
        os.fsync(fh.fileno())


def _csv_value(value):
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    return "" if value is None else value


def read_rows(path: Path, columns: list[str], key: str) -> pd.DataFrame:
    """The CSV's rows, the last copy of each ``key`` only (a crash can repeat a row)."""
    try:
        df = pd.read_csv(path, dtype={"id": str, "market_id": str, "event_id": str, "position": str},
                         on_bad_lines="skip")
    except (FileNotFoundError, pd.errors.EmptyDataError):
        return pd.DataFrame(columns=columns)
    if key not in df.columns:
        return pd.DataFrame(columns=columns)
    return df.dropna(subset=[key]).drop_duplicates(subset=key, keep="last").reset_index(drop=True)


def read_trades(p: Paths) -> pd.DataFrame:
    return read_rows(p.trades, TRADE_COLUMNS, "id")


def read_evals(p: Paths) -> pd.DataFrame:
    return read_rows(p.evals, EVAL_COLUMNS, "market_id")


def load_config(base: Path) -> PaperConfig:
    return PaperConfig.from_dict(read_json(paths(base).config))


def save_config(base: Path, cfg: PaperConfig) -> None:
    write_json(paths(base).config, asdict(cfg.validate()))


def read_state(base: Path) -> dict | None:
    return read_json(paths(base).state)


class SimLog:
    """Append-only log in WIB time, rotated at about 1 MB (one old copy kept)."""

    def __init__(self, path: Path, echo: Callable[[str], None] | None = None):
        self.path, self.echo = path, echo

    def __call__(self, message: str) -> None:
        stamp = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
        try:
            if self.path.exists() and self.path.stat().st_size > LOG_MAX_BYTES:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp} {message}\n")
        except OSError:
            pass  # a full disk must not stop the simulation; the state file says what happens
        if self.echo:
            self.echo(message)


class RunLock:
    """Only one simulation process at a time may write the paper folder."""

    def __init__(self, path: Path):
        self.path, self.fh = path, None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fh.close()
            raise SimError("Simulasi sudah berjalan di proses lain. Lihat: probbot simulasi") from None
        return self

    def __exit__(self, *exc) -> None:
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


# --- models --------------------------------------------------------------------------

class ModelBox:
    """The live models, fitted on the research snapshots and fitted again when the
    daily research rewrites the snapshot file."""

    def __init__(self, base: Path, cfg: PaperConfig):
        self.path = Path(base) / "data" / f"snapshots_{cfg.horizon_hours:g}h.csv"
        self.lag = cfg.resolution_lag_hours * 3600
        self.models: dict = {}
        self.mtime: float | None = None
        self.info: dict = {}

    def refresh(self, now: float, settle_seconds: float = 60.0) -> bool:
        """Fit the models if the snapshot file is new or changed. Returns True when it
        fitted. Keeps the models it has when the file is missing, still being written,
        unreadable or suspiciously short; raises SimError when it has none."""
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            if self.models:
                return False
            raise SimError(f"Belum ada data riset ({self.path.name}). Jalankan riset dulu: probbot jalan") from None
        if mtime == self.mtime or (self.models and now - mtime < settle_seconds):
            return False
        try:
            snaps = load_snapshots(self.path)
        except (OSError, ValueError, pd.errors.ParserError) as exc:
            if self.models:
                return False
            raise SimError(f"Data riset {self.path.name} tidak bisa dibaca: {exc}") from None
        train = snaps[snaps["close_ts"] + self.lag <= now]
        if self.models and len(train) < 0.5 * self.info.get("n_train", 0):
            return False
        fitted = {name: make_model(name).fit(train) for name in LIVE_MODELS}
        if not all(model.ready for model in fitted.values()):
            if self.models:
                return False
            raise SimError(f"Data riset terlalu sedikit untuk melatih model ({len(train)} snapshot, minimal 200). "
                           "Jalankan riset penuh: probbot jalan")
        self.models, self.mtime = fitted, mtime
        self.info = {"n_train": int(len(train)), "data_until": int(train["close_ts"].max()),
                     "file_time": float(mtime), "fitted_at": float(now)}
        return True

    def predict(self, p_market: float) -> dict[str, float]:
        row = pd.DataFrame({"p_market": [float(p_market)]})
        return {name: float(np.clip(model.predict(row)[0], 0.0, 1.0)) for name, model in self.models.items()}


# --- prices, fees and decisions --------------------------------------------------------

def best_bid(book: dict) -> float | None:
    return book["bids"][0][0] if book["bids"] else None


def best_ask(book: dict) -> float | None:
    return book["asks"][0][0] if book["asks"] else None


def display_price(book: dict, fallback_last: float | None = None) -> tuple[float | None, str]:
    """The probability Polymarket shows for an outcome: the middle of the best bid and
    ask, or the last trade when that spread is wider than 10 cents."""
    bid, ask = best_bid(book), best_ask(book)
    if bid is not None and ask is not None and bid <= ask and ask - bid <= 0.10 + 1e-9:
        return (bid + ask) / 2, "tengah"
    last = book.get("last_trade_price")
    if last is None:
        last = fallback_last
    if last is not None and 0.0 < last < 1.0:
        return float(last), "transaksi terakhir"
    return None, "tanpa_harga"


def live_fee(rec: dict, fallback: FeeSchedule) -> tuple[float, float, str]:
    """(rate, exponent, source) of this market's taker fee now: Gamma's own schedule
    when fees are on, nothing when Gamma says they are off, else the conservative
    fallback the backtest uses for markets without information."""
    if rec.get("fees_enabled") == 1 and rec.get("fee_rate") is not None:
        exponent = rec.get("fee_exponent")
        return float(rec["fee_rate"]), float(DEFAULT_FEE_EXPONENT if exponent is None else exponent), "resmi"
    if rec.get("fees_enabled") == 0:
        return 0.0, DEFAULT_FEE_EXPONENT, "nonaktif"
    return fallback.rate_for(rec.get("category")), fallback.exponent, "cadangan"


@dataclass(frozen=True)
class Fill:
    shares: float = 0.0
    cost: float = 0.0  # USDC paid, fees included
    fee: float = 0.0
    levels: int = 0

    @property
    def price(self) -> float:
        """Average price per share, without the fee."""
        return (self.cost - self.fee) / self.shares if self.shares else math.nan

    @property
    def unit_cost(self) -> float:
        return self.cost / self.shares if self.shares else math.nan


def walk_asks(asks, prob_win: float, budget: float, fee_rate: float, fee_exponent: float,
              margin: float) -> Fill:
    """Buy from the cheapest ask up with at most ``budget`` USDC (fees included),
    only at prices whose expected profit per share after the fee beats ``margin``."""
    shares = cost = fee = 0.0
    levels = 0
    for price, size in asks:
        if price > MAX_BUY_PRICE:
            break
        fee_per_share = taker_fee_per_share(price, fee_rate, fee_exponent)
        unit = price + fee_per_share
        room = budget - cost
        if prob_win - unit <= margin or room <= 1e-9:
            break
        take = min(size, room / unit)
        shares += take
        cost += take * unit
        fee += take * fee_per_share
        levels += 1
        if take < size:
            break
    return Fill(shares, cost, fee, levels)


@dataclass(frozen=True)
class Decision:
    action: str  # "YES", "NO" or "lewati"
    reason: str
    prob_win: float = math.nan
    edge: float = math.nan  # expected profit per share; at the real average cost when bought
    fill: Fill = Fill()


def decide(p_model: float, yes_book: dict, no_book: dict, fee_rate: float, fee_exponent: float,
           cash: float, exposure: float, cfg: PaperConfig) -> Decision:
    """The backtest's rule on real order books: the side whose best ask leaves the
    bigger expected profit after the fee, if that clears the safety margin, staked
    by fractional Kelly under the position and exposure caps."""
    best = None
    for side, prob, book in (("YES", p_model, yes_book), ("NO", 1.0 - p_model, no_book)):
        ask = best_ask(book)
        if ask is None or ask > MAX_BUY_PRICE:
            continue
        unit = ask + taker_fee_per_share(ask, fee_rate, fee_exponent)
        if best is None or prob - unit > best[3]:
            best = (side, prob, book, prob - unit, unit)
    if best is None:
        return Decision("lewati", "tanpa_penjual")
    side, prob, book, edge, unit = best
    if edge <= cfg.safety_margin:
        return Decision("lewati", "edge_kecil", prob, edge)
    total = cash + exposure
    budget = min(stake_size(total, prob, unit, cfg.kelly_fraction, cfg.max_position), cash,
                 cfg.max_exposure * total - exposure)
    if budget < cfg.min_stake:
        return Decision("lewati", "modal_tidak_cukup", prob, edge)
    fill = walk_asks(book["asks"], prob, budget, fee_rate, fee_exponent, cfg.safety_margin)
    if fill.cost < cfg.min_stake:
        return Decision("lewati", "likuiditas_tipis", prob, edge, fill)
    if fill.shares < book.get("min_order_size", 0.0):
        return Decision("lewati", "di_bawah_order_minimum", prob, edge, fill)
    return Decision(side, "beli", prob, prob - fill.unit_cost, fill)


def short(text: str, n: int = 44) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def side_label(side: str, label: str | None) -> str:
    """'YES'/'NO', or the outcome's own name (a team, say) when it is not Yes/No."""
    label = (label or "").strip()
    return side if not label or label.lower() in ("yes", "no") else f"{side} ({short(label, 18)})"


def _finite(x):
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(x) else None
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (list, tuple)):
        return [_finite(v) for v in x]
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    return x


# --- statistics ------------------------------------------------------------------------

def compute_stats(state: dict, trades: pd.DataFrame, evals: pd.DataFrame, cfg: PaperConfig,
                  n_boot: int = 1_000) -> dict:
    """Figures for the dashboard, and the forward verdict with the backtest's three
    tests: enough settled trades, a Brier CI below zero, a profit CI above zero."""
    positions = list(state["positions"].values())
    exposure = float(sum(p["cost"] for p in positions))
    equity = float(state["cash"]) + exposure
    counts = state.get("counts", {})
    s: dict = {
        "bankroll": cfg.bankroll, "cash": float(state["cash"]), "exposure": exposure, "n_open": len(positions),
        "equity": equity, "return_pct": equity / cfg.bankroll - 1, "judged": counts.get("judged", 0),
        "bought": counts.get("bought", 0), "waiting": len(state["pending"]),
        "roi_ci": [math.nan, math.nan], "brier_diff_ci": [math.nan, math.nan],
    }
    real = trades[trades["status"] != "kedaluwarsa"] if len(trades) else trades
    s["n_closed"] = int(len(real))
    if len(real):
        cost = pd.to_numeric(real["cost"], errors="coerce").fillna(0.0)
        profit = pd.to_numeric(real["profit"], errors="coerce").fillna(0.0)
        s.update(wins=int((real["status"] == "menang").sum()), profit=float(profit.sum()),
                 staked=float(cost.sum()))
        s["win_rate"] = s["wins"] / len(real)
        s["roi"] = s["profit"] / s["staked"] if s["staked"] else math.nan
        if len(real) >= 10:
            s["roi_ci"] = list(bootstrap_ratio_ci(profit, cost, real["event_id"], n_boot))
    curve = np.array([float(v) for _, v in state.get("curve", [])] + [equity])
    s["max_drawdown"] = float((curve / np.maximum.accumulate(curve) - 1).min()) if len(curve) else 0.0
    model_col = f"p_{cfg.model}"
    if len(evals) and model_col in evals.columns:
        y = pd.to_numeric(evals["outcome"], errors="coerce")
        keep = y.isin([0.0, 1.0])
        y = y[keep].to_numpy(dtype=float)
        pm = pd.to_numeric(evals.loc[keep, "p_market"], errors="coerce").to_numpy(dtype=float)
        pmod = pd.to_numeric(evals.loc[keep, model_col], errors="coerce").to_numpy(dtype=float)
        ok = np.isfinite(pm) & np.isfinite(pmod)
        y, pm, pmod = y[ok], pm[ok], pmod[ok]
        groups = evals.loc[keep, "event_id"].to_numpy()[ok]
        s["n_resolved"] = int(len(y))
        if len(y):
            diff = (pmod - y) ** 2 - (pm - y) ** 2
            s.update(brier_market=brier(pm, y), brier_model=brier(pmod, y), brier_diff=float(diff.mean()))
            others = {}
            for name in LIVE_MODELS:
                col = f"p_{name}"
                if name != cfg.model and col in evals.columns:
                    other = pd.to_numeric(evals.loc[keep, col], errors="coerce").to_numpy(dtype=float)[ok]
                    if np.isfinite(other).all():
                        others[name] = brier(other, y)
            s["brier_other"] = others
            if len(y) >= 30:
                s["brier_diff_ci"] = list(bootstrap_ratio_ci(diff, np.ones_like(diff), groups, n_boot))
    else:
        s["n_resolved"] = 0
    reasons = []
    if s["n_closed"] < MIN_TRADES:
        reasons.append(f"baru {s['n_closed']} trade selesai, minimal {MIN_TRADES} agar bisa dinilai")
    hi = s["brier_diff_ci"][1]
    if not (hi is not None and math.isfinite(hi) and hi < 0):
        reasons.append("model belum terbukti lebih akurat dari harga pasar")
    lo = s["roi_ci"][0]
    if not (lo is not None and math.isfinite(lo) and lo > 0):
        reasons.append("batas bawah CI profit belum di atas 0")
    s["verdict"] = "BELUM TERBUKTI" if reasons else "LULUS"
    s["verdict_reasons"] = reasons
    return _finite(s)


def new_state(cfg: PaperConfig, now: float) -> dict:
    return {
        "version": STATE_VERSION, "created_at": now, "config": asdict(cfg),
        "cash": float(cfg.bankroll), "positions": {}, "pending": {}, "seen": {},
        "counts": {"judged": 0, "bought": 0, "skipped": {}, "scans": 0, "errors": 0},
        "events": [], "curve": [[now, float(cfg.bankroll)]],
        "scan": {"phase": "mulai", "started_at": None, "finished_at": None, "next_at": None,
                 "done": 0, "total": 0, "errors": 0, "last_error": None, "error_at": None},
        "models": {}, "stats": {}, "heartbeat": now, "pid": os.getpid(), "last_full_settle": 0.0,
    }


# --- the trader --------------------------------------------------------------------------

class PaperTrader:
    """Runs the simulation: one ``run_once`` per cycle, or ``run_forever``."""

    def __init__(self, base: Path, client: Client | None = None, clock: Callable[[], float] = time.time,
                 echo: Callable[[str], None] | None = None, cfg: PaperConfig | None = None):
        self.base = Path(base)
        self.paths = paths(self.base)
        self.paths.dir.mkdir(parents=True, exist_ok=True)
        self.client = client or Client(pause=0.2, retries=3, timeout=20.0)
        self.clock = clock
        self.log = SimLog(self.paths.log, echo)
        self.state = self._load_state(cfg)
        self.cfg = PaperConfig.from_dict(self.state["config"]).validate()
        self.models = ModelBox(self.base, self.cfg)
        self.fallback_fees = self._fallback_fees()
        self.should_stop: Callable[[], bool] = lambda: False
        self._problems: list[str] = []
        self._saved_at = 0.0

    def _load_state(self, cfg: PaperConfig | None) -> dict:
        if self.paths.state.exists():
            state = read_json(self.paths.state)
            if state is None:
                raise SimError(f"File {self.paths.state} rusak. Mulai ulang simulasi: probbot simulasi reset")
            if state.get("version") != STATE_VERSION:
                raise SimError("Simulasi tersimpan dari versi lain. Mulai ulang: probbot simulasi reset")
            return state
        cfg = (cfg or load_config(self.base)).validate()
        return new_state(cfg, self.clock())

    def _fallback_fees(self) -> FeeSchedule:
        fee_file = self.base / "fees.json"
        if not fee_file.exists():
            return FeeSchedule()
        try:
            return FeeSchedule.from_json(fee_file)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.log(f"fees.json tidak bisa dibaca ({exc}); pakai fee cadangan bawaan")
            return FeeSchedule()

    # -- bookkeeping --

    def save(self) -> None:
        self.state["heartbeat"] = self.clock()
        self.state["pid"] = os.getpid()
        write_json(self.paths.state, _finite(self.state))
        self._saved_at = self.clock()

    def _save_now_and_then(self, every: float = 1.0) -> None:
        if self.clock() - self._saved_at >= every:
            self.save()

    def event(self, kind: str, text: str) -> None:
        events = self.state["events"]
        events.append({"ts": self.clock(), "kind": kind, "text": text})
        del events[:-MAX_EVENTS]
        self.log(f"[{kind}] {text}")

    def exposure(self) -> float:
        return float(sum(p["cost"] for p in self.state["positions"].values()))

    def _curve_point(self, now: float) -> None:
        curve = self.state["curve"]
        curve.append([now, float(self.state["cash"]) + self.exposure()])
        del curve[:-MAX_CURVE]

    # -- one cycle --

    def run_once(self) -> None:
        """Refresh the models, settle markets that resolved, then judge new ones."""
        now = self.clock()
        scan = self.state["scan"]
        scan.update(phase="memindai", started_at=now, done=0, total=0)
        self._problems = []
        self.save()
        models_ok = True
        try:
            if self.models.refresh(now):
                self.state["models"] = {**self.models.info, "trading": self.cfg.model}
                self.event("info", f"model dilatih dari {self.models.info['n_train']} snapshot riset")
        except SimError as exc:
            models_ok = bool(self.models.models)
            self._problems.append(str(exc))
        steps = [self.settle] + ([self.scan] if models_ok else [])
        for step in steps:
            if self.should_stop():
                break
            try:
                step(now)
            except (requests.RequestException, UnexpectedResponse) as exc:
                self._problems.append(describe_error(exc))
        self._prune(now)
        self.state["counts"]["scans"] += 1
        if self._problems:
            self.state["counts"]["errors"] += len(self._problems)
            self.event("galat", self._problems[-1])
        scan.update(phase="tidur", finished_at=self.clock(), errors=len(self._problems),
                    last_error=self._problems[-1] if self._problems else None,
                    error_at=self.clock() if self._problems else scan.get("error_at"))
        self.state["stats"] = compute_stats(self.state, read_trades(self.paths), read_evals(self.paths), self.cfg)
        self.save()

    def run_forever(self, should_stop: Callable[[], bool] = lambda: False,
                    sleep: Callable[[float], None] = time.sleep) -> None:
        """Cycle every ``interval_minutes`` until ``should_stop()``. An unexpected error
        is logged with its traceback and the next cycle runs anyway."""
        self.should_stop = should_stop
        self.event("info", f"simulasi jalan (PID {os.getpid()}) · model {self.cfg.model} · "
                           f"modal virtual {fmt_money(self.cfg.bankroll)}")
        self.save()
        while not should_stop():
            started = self.clock()
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 - a 24-hour run must survive its own bugs
                self.log(traceback.format_exc())
                message = f"{type(exc).__name__}: {exc}"
                self.state["counts"]["errors"] += 1
                self.state["scan"].update(phase="tidur", last_error=message, error_at=self.clock())
                self.event("galat", message)
            self.state["scan"]["next_at"] = started + self.cfg.interval_minutes * 60
            self.save()
            while not should_stop() and self.clock() < self.state["scan"]["next_at"]:
                sleep(min(1.0, max(0.0, self.state["scan"]["next_at"] - self.clock())))
                if self.clock() - self._saved_at >= HEARTBEAT_EVERY:
                    self.save()
        self.state["scan"]["phase"] = "berhenti"
        self.event("info", "simulasi berhenti")
        self.save()

    # -- settling --

    def settle(self, now: float) -> int:
        """Close every waiting market whose result is final. Ended markets are asked
        about on every cycle, the others every half hour (some resolve early)."""
        pending = self.state["pending"]
        if not pending:
            return 0
        full = now - float(self.state.get("last_full_settle") or 0) >= SETTLE_ALL_EVERY
        due = [mid for mid, rec in pending.items() if full or rec["end_ts"] <= now]
        if not due:
            return 0
        self.state["scan"]["phase"] = "cek hasil"
        raws = fetch_markets_by_id(self.client, due)
        if full:
            self.state["last_full_settle"] = now
        settled = 0
        for mid in due:
            rec = pending[mid]
            payout_yes = parse_resolution(raws[mid])[0] if mid in raws else None
            if payout_yes is not None:
                self._resolve(mid, payout_yes, now)
                settled += 1
            elif now > rec["end_ts"] + self.cfg.expire_days * 86_400:
                self._expire(mid, now)
        return settled

    def _resolve(self, market_id: str, payout_yes: float, now: float) -> None:
        rec = self.state["pending"][market_id]
        pos = self.state["positions"].get(rec.get("position") or "")
        if pos is not None:
            per_share = payout_yes if pos["side"] == "YES" else 1.0 - payout_yes
            payout = pos["shares"] * per_share
            profit = payout - pos["cost"]
            status = "50-50" if payout_yes == 0.5 else ("menang" if per_share > 0.5 else "kalah")
            append_row(self.paths.trades, TRADE_COLUMNS,
                       {**pos, "settled_at": now, "outcome": payout_yes, "payout": payout, "profit": profit,
                        "status": status})
        if payout_yes in (0.0, 1.0):  # 50-50 results stay out of the accuracy test, as in the research
            append_row(self.paths.evals, EVAL_COLUMNS, {**rec, "outcome": payout_yes, "resolved_at": now})
        if pos is not None:  # the rows are on disk; now the state may forget the position
            del self.state["positions"][pos["id"]]
            self.state["cash"] += payout
            self._curve_point(now)
            kind = {"menang": "menang", "kalah": "kalah"}.get(status, "seri")
            self.event(kind, f"{status.upper()} {fmt_money(profit, True)} · {side_label(pos['side'], pos.get('label'))}"
                             f" · {short(pos['question'])}")
        del self.state["pending"][market_id]

    def _expire(self, market_id: str, now: float) -> None:
        rec = self.state["pending"][market_id]
        pos = self.state["positions"].get(rec.get("position") or "")
        if pos is not None:  # no result after so long: give the virtual money back
            append_row(self.paths.trades, TRADE_COLUMNS,
                       {**pos, "settled_at": now, "outcome": None, "payout": pos["cost"], "profit": 0.0,
                        "status": "kedaluwarsa"})
            del self.state["positions"][pos["id"]]
            self.state["cash"] += pos["cost"]
        del self.state["pending"][market_id]
        self.event("info", f"tanpa hasil {self.cfg.expire_days:g} hari setelah selesai, dibatalkan · "
                           f"{short(rec['question'])}")

    # -- judging --

    def window(self, now: float) -> tuple[float, float]:
        """Scheduled ends that are due for judging now, as (earliest, latest)."""
        return (now + (self.cfg.horizon_hours - self.cfg.window_hours) * 3600,
                now + self.cfg.horizon_hours * 3600)

    def candidates(self, now: float) -> list[dict]:
        lo, hi = self.window(now)
        seen, pending, out = self.state["seen"], self.state["pending"], []
        for raw in iter_open_markets(self.client, lo, hi, self.cfg.min_volume):
            rec, _ = parse_open_market(raw)
            if rec is None or rec["market_id"] in seen or rec["market_id"] in pending:
                continue
            if not lo <= rec["end_ts"] <= hi or rec["volume"] < self.cfg.min_volume:
                continue  # not due yet, or still too small: maybe on a later cycle
            if rec["start_ts"] and rec["end_ts"] - rec["start_ts"] < self.cfg.min_duration_hours * 3600:
                self._skip(rec, "durasi_pendek")  # the research leaves such markets out too
                continue
            out.append(rec)
        return out

    def scan(self, now: float) -> int:
        """Judge every market that has come due since the last cycle."""
        scan = self.state["scan"]
        scan["phase"] = "memindai"
        todo = self.candidates(now)
        scan.update(total=len(todo), done=0)
        self.save()
        for i, rec in enumerate(todo, 1):
            if self.should_stop():
                break
            self.judge(rec, self.clock())
            scan["done"] = i
            self._save_now_and_then()
        return len(todo)

    def _skip(self, rec: dict, reason: str) -> None:
        self.state["seen"][rec["market_id"]] = rec["end_ts"]
        skipped = self.state["counts"]["skipped"]
        skipped[reason] = skipped.get(reason, 0) + 1
        self.event("lewati", f"lewati ({REASONS.get(reason, reason)}) · {short(rec['question'])}")

    def judge(self, rec: dict, now: float) -> Decision | None:
        """Read both order books, decide, and record the decision."""
        try:
            yes_book = fetch_book(self.client, rec["yes_token"])
            no_book = fetch_book(self.client, rec["no_token"])
        except requests.HTTPError as exc:
            if http_status(exc) == 404:  # the CLOB has no book for this token
                self._skip(rec, "tanpa_order_book")
                return None
            self._problems.append(f"order book: {describe_error(exc)}")
            return None  # not marked as seen: tried again on the next cycle
        except (requests.RequestException, UnexpectedResponse) as exc:
            self._problems.append(f"order book: {describe_error(exc)}")
            return None
        p_market, source = display_price(yes_book, rec.get("last_trade_price"))
        if p_market is None:
            self._skip(rec, "tanpa_harga")
            return None
        preds = self.models.predict(p_market)
        p_model = preds[self.cfg.model]
        rate, exponent, fee_source = live_fee(rec, self.fallback_fees)
        d = decide(p_model, yes_book, no_book, rate, exponent, float(self.state["cash"]), self.exposure(), self.cfg)
        mid = rec["market_id"]
        evaluation = {
            "market_id": mid, "event_id": rec["event_id"], "question": rec["question"],
            "category": rec["category"], "judged_at": now, "end_ts": rec["end_ts"], "p_market": p_market,
            "price_source": source, "yes_bid": best_bid(yes_book), "yes_ask": best_ask(yes_book),
            "no_bid": best_bid(no_book), "no_ask": best_ask(no_book),
            **{f"p_{name}": p for name, p in preds.items()},
            "model": self.cfg.model, "p_model": p_model, "decision": d.action, "reason": d.reason,
            "edge": d.edge, "fee_rate": rate, "fee_source": fee_source, "position": "",
        }
        counts = self.state["counts"]
        counts["judged"] += 1
        if d.action in ("YES", "NO"):
            book = yes_book if d.action == "YES" else no_book
            label = rec["yes_label"] if d.action == "YES" else rec["no_label"]
            pos_id = f"{mid}-{d.action}-{int(now)}"
            self.state["positions"][pos_id] = {
                "id": pos_id, "market_id": mid, "event_id": rec["event_id"], "question": rec["question"],
                "side": d.action, "label": label,
                "token_id": rec["yes_token"] if d.action == "YES" else rec["no_token"],
                "opened_at": now, "end_ts": rec["end_ts"], "shares": d.fill.shares, "cost": d.fill.cost,
                "price": d.fill.price, "fee": d.fill.fee, "levels": d.fill.levels, "best_ask": best_ask(book),
                "p_market": p_market, "p_model": p_model, "prob_win": d.prob_win, "edge": d.edge,
                "fee_source": fee_source,
            }
            self.state["cash"] -= d.fill.cost
            evaluation["position"] = pos_id
            counts["bought"] += 1
            self.event("beli", f"BELI {side_label(d.action, label)} {d.fill.shares:.1f} sh @ "
                               f"{d.fill.price * 100:.1f}¢ = {fmt_money(d.fill.cost)} · model {p_model:.0%} "
                               f"vs pasar {p_market:.0%} · {short(rec['question'])}")
        else:
            skipped = counts["skipped"]
            skipped[d.reason] = skipped.get(d.reason, 0) + 1
            self.event("lewati", f"lewati ({REASONS.get(d.reason, d.reason)}) · pasar {p_market:.0%} "
                                 f"model {p_model:.0%} · {short(rec['question'])}")
        self.state["pending"][mid] = evaluation
        self.state["seen"][mid] = rec["end_ts"]
        self.save()
        return d

    def _prune(self, now: float) -> None:
        """Forget markets that can no longer come due (their end is long past)."""
        seen = self.state["seen"]
        for mid in [m for m, end_ts in seen.items() if end_ts < now - 2 * 86_400]:
            del seen[mid]


# --- running it ------------------------------------------------------------------------------

def serve(base: Path, should_stop: Callable[[], bool], sleep: Callable[[float], None] = time.sleep,
          client: Client | None = None) -> int:
    """The service's main loop (``probbot simulasi jalan``). A problem that stops it
    before the first cycle (no research data, a damaged state file) is written to
    galat.json for the dashboard, and the process waits 5 minutes before it exits so
    the service manager does not restart it in a tight loop."""
    p = paths(base)
    try:
        with RunLock(p.lock):
            trader = PaperTrader(base, client=client)
            p.problem.unlink(missing_ok=True)
            trader.run_forever(should_stop, sleep)
    except SimError as exc:
        write_json(p.problem, {"ts": time.time(), "error": str(exc)})
        SimLog(p.log)(f"[galat] {exc}")
        waited = 0.0
        while waited < 300 and not should_stop():
            sleep(1.0)
            waited += 1.0
        return 1
    return 0


def run_one_cycle(base: Path, client: Client | None = None, echo: Callable[[str], None] | None = None) -> dict:
    """One cycle in the foreground (``probbot simulasi sekali``); returns the state."""
    with RunLock(paths(base).lock):
        trader = PaperTrader(base, client=client, echo=echo)
        trader.run_once()
        return trader.state


def reset(base: Path) -> Path | None:
    """Move the current simulation aside (paper.lama-<time>); returns where, or None."""
    p = paths(base)
    if not p.dir.exists():
        return None
    target = p.dir.with_name(f"paper.lama-{time.strftime('%Y%m%d-%H%M%S')}")
    os.replace(p.dir, target)
    config = read_json(target / "config.json")
    if config:
        write_json(p.config, config)
    return target


def preflight(base: Path, cfg: PaperConfig, client: Client | None = None,
              clock: Callable[[], float] = time.time) -> list:
    """Check, for real, everything the simulation needs before it is switched on:
    the models train, Gamma lists the open markets, the CLOB answers with an order
    book, and Gamma reports a known result the way the research recorded it."""
    from .check import FAIL, PASS, WARN, Check

    checks: list[Check] = []
    box = ModelBox(base, cfg)
    try:
        box.refresh(clock(), settle_seconds=0)
        until = datetime.fromtimestamp(box.info["data_until"], WIB).strftime("%d/%m/%Y")
        checks.append(Check("Model dari data riset", PASS,
                            f"{cfg.model}: dilatih dari {box.info['n_train']} snapshot (pasar sampai {until})"))
    except SimError as exc:
        checks.append(Check("Model dari data riset", FAIL, str(exc)))
    client = client or Client(pause=0.2, retries=2, timeout=20.0)
    now = clock()
    lo = now + (cfg.horizon_hours - cfg.window_hours) * 3600
    hi = now + cfg.horizon_hours * 3600
    name = "Pasar yang masih buka (Gamma)"
    try:
        recs = [r for r, _ in map(parse_open_market, islice(iter_open_markets(client, lo, hi, cfg.min_volume), 300))
                if r is not None]
    except (requests.RequestException, UnexpectedResponse) as exc:
        checks.append(Check(name, FAIL, describe_error(exc)))
        return checks
    inside = [r for r in recs if lo <= r["end_ts"] <= hi]
    detail = (f"{len(inside)} pasar selesai dalam {cfg.horizon_hours - cfg.window_hours:g}-"
              f"{cfg.horizon_hours:g} jam lagi (volume ≥ {fmt_money(cfg.min_volume)})")
    if len(inside) < len(recs):
        detail += f"; {len(recs) - len(inside)} di luar jendela itu (disaring sendiri)"
    checks.append(Check(name, PASS if inside or not recs else WARN, detail))

    sample = inside[0] if inside else None
    if sample is None:
        try:
            wider = islice(iter_open_markets(client, now, now + 7 * 86_400, cfg.min_volume), 20)
            sample = next((r for r, _ in map(parse_open_market, wider) if r is not None), None)
        except (requests.RequestException, UnexpectedResponse) as exc:
            checks.append(Check("Order book (CLOB)", FAIL, f"tidak ada pasar untuk dicoba: {describe_error(exc)}"))
            return checks
    name = "Order book (CLOB)"
    if sample is None:
        checks.append(Check(name, WARN, "belum ada pasar buka untuk dicoba; dicoba lagi saat simulasi jalan",
                            critical=False))
    else:
        try:
            book = fetch_book(client, sample["yes_token"])
            price, source = display_price(book, sample.get("last_trade_price"))
            bid, ask = best_bid(book), best_ask(book)
            quote = (f"bid {bid * 100:.1f}¢" if bid is not None else "tanpa bid") + " / " + \
                    (f"ask {ask * 100:.1f}¢" if ask is not None else "tanpa ask")
            shown = f"harga tampil {price:.0%} ({source})" if price is not None else "tanpa harga"
            checks.append(Check(name, PASS, f"{quote} · {shown} · {short(sample['question'], 36)}"))
        except requests.HTTPError as exc:
            state = WARN if http_status(exc) == 404 else FAIL
            checks.append(Check(name, state, describe_error(exc), critical=state == FAIL))
        except (requests.RequestException, UnexpectedResponse) as exc:
            checks.append(Check(name, FAIL, describe_error(exc)))

    checks.append(_result_check(base, client))
    return checks


def _result_check(base: Path, client: Client):
    """Ask Gamma for a market the research saw resolve and compare the answers."""
    from .check import FAIL, PASS, WARN, Check

    name = "Hasil pasar (Gamma per id)"
    try:
        markets = pd.read_csv(Path(base) / "data" / "markets.csv", dtype={"market_id": str},
                              usecols=["market_id", "end_ts", "outcome"])
    except (OSError, ValueError, pd.errors.ParserError):
        return Check(name, WARN, "belum ada data riset untuk dibandingkan", critical=False)
    if markets.empty:
        return Check(name, WARN, "belum ada data riset untuk dibandingkan", critical=False)
    sample = markets.sort_values("end_ts").tail(3)
    try:
        raws = fetch_markets_by_id(client, list(sample["market_id"]))
    except (requests.RequestException, UnexpectedResponse) as exc:
        return Check(name, FAIL, describe_error(exc))
    same = differ = unknown = 0
    for row in sample.itertuples(index=False):
        payout = parse_resolution(raws[row.market_id])[0] if row.market_id in raws else None
        if payout is None:
            unknown += 1
        elif payout == float(row.outcome):
            same += 1
        else:
            differ += 1
    detail = f"{same}/{len(sample)} sama dengan data riset"
    if differ:
        detail += f"; {differ} beda"
    if unknown:
        detail += f"; {unknown} tidak terbaca"
    return Check(name, PASS if same and not differ else (FAIL if differ else WARN), detail,
                 critical=bool(differ))


def problem(base: Path) -> str | None:
    """The startup problem the service last wrote, if it is newer than the state."""
    p = paths(base)
    data = read_json(p.problem)
    if not data:
        return None
    state = read_json(p.state) or {}
    if float(state.get("heartbeat") or 0) > float(data.get("ts") or 0):
        return None
    return str(data.get("error") or "")


def heartbeat_age(state: dict | None, now: float | None = None) -> float | None:
    if not state or not state.get("heartbeat"):
        return None
    return (now or time.time()) - float(state["heartbeat"])


def skipped_summary(state: dict, n: int = 3) -> str:
    skipped = Counter(state.get("counts", {}).get("skipped", {}))
    return ", ".join(f"{REASONS.get(k, k)} {v}" for k, v in skipped.most_common(n))
