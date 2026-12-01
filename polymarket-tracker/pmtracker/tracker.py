"""Continuous recorder: leaderboard snapshots, trader stats and every trade of followed wallets."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from .api import ApiError, PolymarketAPI
from .store import Store

log = logging.getLogger("pmtracker")

PERIODS = ("DAY", "WEEK", "MONTH", "ALL")


@dataclass(frozen=True)
class BoardSpec:
    period: str = "DAY"
    order_by: str = "PNL"
    category: str = "OVERALL"

    @property
    def label(self) -> str:
        return f"{self.category}/{self.period}/{self.order_by}"


@dataclass
class TrackerConfig:
    boards: list[BoardSpec] = field(default_factory=lambda: [BoardSpec("DAY"), BoardSpec("WEEK"),
                                                            BoardSpec("MONTH"), BoardSpec("ALL")])
    board_size: int = 100  # rows saved per leaderboard snapshot
    follow_top: int = 0  # auto-follow the top N of the first board
    backfill_hours: float = 24  # history fetched the first time a wallet is synced
    overlap_sec: int = 120  # re-read this much before the newest stored trade
    max_items_per_sync: int = 200_000
    activity_interval: float = 30  # seconds between trade syncs
    snapshot_interval: float = 900  # seconds between leaderboard / stats snapshots


class Tracker:
    def __init__(self, api: PolymarketAPI, store: Store, config: TrackerConfig | None = None, clock=time.time):
        self.api, self.store = api, store
        self.config = config or TrackerConfig()
        self.clock = clock

    def now(self) -> int:
        return int(self.clock())

    # -- trades --------------------------------------------------------------------
    def sync_wallet(self, wallet: str) -> int:
        """Fetch everything newer than what is stored (or the backfill window). Returns rows added."""
        cfg = self.config
        last = self.store.latest_activity_ts(wallet)
        stop_ts = last - cfg.overlap_sec if last is not None else self.now() - int(cfg.backfill_hours * 3600)
        batch = []
        for item in self.api.iter_activity(wallet):
            if int(item["timestamp"]) < stop_ts:
                break
            batch.append(item)
            if len(batch) >= cfg.max_items_per_sync:
                log.warning("%s: hit max_items_per_sync=%d, older history skipped", wallet, cfg.max_items_per_sync)
                break
        # One transaction, so a crash mid-sync never leaves a hole behind the newest timestamp.
        return self.store.insert_activity(wallet, batch, self.now())

    # -- snapshots -----------------------------------------------------------------
    def snapshot_boards(self) -> dict[str, list[dict]]:
        ts, out = self.now(), {}
        for spec in self.config.boards:
            rows = self.api.leaderboard(spec.period, spec.order_by, spec.category, self.config.board_size)
            self.store.save_leaderboard(ts, spec.period, spec.category, spec.order_by, rows)
            out[spec.label] = rows
        if self.config.follow_top and self.config.boards:
            first = self.config.boards[0]
            for row in out[first.label][: self.config.follow_top]:
                wallet = (row.get("user_id") or "").lower()
                if wallet and not any(t["wallet"] == wallet for t in self.store.traders()):
                    self.store.add_trader(wallet, row.get("user_name"), ts, f"auto:{first.label}")
                    log.info("auto-follow %s (%s)", row.get("user_name"), wallet)
        return out

    def snapshot_trader(self, wallet: str) -> None:
        ts = self.now()
        for period in PERIODS:
            stats = self.api.user_stats(wallet, period)
            if stats:
                self.store.save_trader_stats(ts, wallet, period, stats)
        value = self.api.portfolio_value(wallet)
        open_positions = len(self.api.positions(wallet, max_items=1000))
        self.store.save_portfolio(ts, wallet, value, open_positions)

    # -- loop ----------------------------------------------------------------------
    def sync_all(self) -> int:
        total = 0
        for trader in self.store.traders():
            try:
                n = self.sync_wallet(trader["wallet"])
                total += n
                if n:
                    log.info("%s: +%d activity rows", trader["name"] or trader["wallet"], n)
            except ApiError as exc:
                log.error("sync %s failed: %s", trader["wallet"], exc)
        return total

    def snapshot_all(self) -> None:
        try:
            self.snapshot_boards()
        except ApiError as exc:
            log.error("leaderboard snapshot failed: %s", exc)
        for trader in self.store.traders():
            try:
                self.snapshot_trader(trader["wallet"])
            except ApiError as exc:
                log.error("stats snapshot %s failed: %s", trader["wallet"], exc)

    def run(self, cycles: int | None = None, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        next_snapshot, n = 0.0, 0
        while not stop.is_set() and (cycles is None or n < cycles):
            started = time.monotonic()
            if started >= next_snapshot:
                self.snapshot_all()
                next_snapshot = started + self.config.snapshot_interval
            self.sync_all()
            n += 1
            if cycles is None or n < cycles:
                stop.wait(max(0.0, self.config.activity_interval - (time.monotonic() - started)))
