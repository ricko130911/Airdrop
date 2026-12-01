"""SQLite storage for leaderboard snapshots, trader stats and every recorded trade."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS traders (
    wallet   TEXT PRIMARY KEY,
    name     TEXT,
    added_at INTEGER,
    source   TEXT            -- manual | auto:<leaderboard>
);
CREATE TABLE IF NOT EXISTS leaderboard (
    snap_ts INTEGER, period TEXT, category TEXT, order_by TEXT,
    rank INTEGER, wallet TEXT, name TEXT, pnl REAL, volume REAL,
    PRIMARY KEY (snap_ts, period, category, order_by, rank)
);
CREATE TABLE IF NOT EXISTS trader_stats (
    snap_ts INTEGER, wallet TEXT, period TEXT,
    pnl REAL, volume REAL, rank_pnl INTEGER, rank_volume INTEGER,
    PRIMARY KEY (snap_ts, wallet, period)
);
CREATE TABLE IF NOT EXISTS portfolio (
    snap_ts INTEGER, wallet TEXT, value REAL, open_positions INTEGER,
    PRIMARY KEY (snap_ts, wallet)
);
CREATE TABLE IF NOT EXISTS activity (
    wallet TEXT, ts INTEGER, type TEXT, side TEXT,
    outcome TEXT, outcome_index INTEGER, price REAL, size REAL, usdc_size REAL,
    condition_id TEXT, token_id TEXT, slug TEXT, event_slug TEXT, title TEXT,
    tx_hash TEXT, recorded_at INTEGER,
    UNIQUE (wallet, tx_hash, token_id, type, side, price, size, ts)
);
CREATE INDEX IF NOT EXISTS activity_wallet_ts ON activity (wallet, ts);
CREATE INDEX IF NOT EXISTS activity_wallet_slug ON activity (wallet, slug);
CREATE TABLE IF NOT EXISTS markets (
    slug TEXT PRIMARY KEY, outcomes TEXT, winner TEXT, closed INTEGER, checked_at INTEGER
);
CREATE TABLE IF NOT EXISTS prices (
    symbol TEXT, ts INTEGER, open REAL, close REAL, PRIMARY KEY (symbol, ts)
);
"""

ACTIVITY_COLS = ("wallet", "ts", "type", "side", "outcome", "outcome_index", "price", "size", "usdc_size",
                 "condition_id", "token_id", "slug", "event_slug", "title", "tx_hash", "recorded_at")


class Store:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- traders -------------------------------------------------------------------
    def add_trader(self, wallet: str, name: str | None, now: int, source: str = "manual") -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO traders VALUES (?,?,?,?) ON CONFLICT(wallet) DO UPDATE SET name=excluded.name",
                (wallet.lower(), name, now, source))

    def remove_trader(self, wallet: str) -> bool:
        with self.db:
            return self.db.execute("DELETE FROM traders WHERE wallet=?", (wallet.lower(),)).rowcount > 0

    def traders(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM traders ORDER BY added_at").fetchall()

    def trader_by_name(self, name: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM traders WHERE lower(name)=lower(?)", (name,)).fetchone()

    # -- activity ------------------------------------------------------------------
    def latest_activity_ts(self, wallet: str) -> int | None:
        return self.db.execute("SELECT max(ts) FROM activity WHERE wallet=?", (wallet.lower(),)).fetchone()[0]

    def insert_activity(self, wallet: str, items: Iterable[dict], now: int) -> int:
        rows = [(
            wallet.lower(), int(it["timestamp"]), it.get("type", "TRADE"), it.get("side") or "",
            it.get("outcome"), it.get("outcome_index"), it.get("price"), it.get("size"), it.get("usdc_size"),
            it.get("condition_id"), it.get("token_id") or "", it.get("slug"), it.get("event_slug"),
            it.get("title"), it.get("transaction_hash") or "", now,
        ) for it in items]
        with self.db:
            before = self.db.total_changes
            self.db.executemany(
                f"INSERT OR IGNORE INTO activity ({','.join(ACTIVITY_COLS)}) VALUES ({','.join('?' * len(ACTIVITY_COLS))})",
                rows)
            return self.db.total_changes - before

    def activity(self, wallet: str, since_ts: int | None = None) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM activity WHERE wallet=? AND ts>=? ORDER BY ts",
            (wallet.lower(), since_ts or 0)).fetchall()

    def activity_count(self, wallet: str) -> int:
        return self.db.execute("SELECT count(*) FROM activity WHERE wallet=?", (wallet.lower(),)).fetchone()[0]

    # -- snapshots -----------------------------------------------------------------
    def save_leaderboard(self, snap_ts: int, period: str, category: str, order_by: str, rows: list[dict]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO leaderboard VALUES (?,?,?,?,?,?,?,?,?)",
                [(snap_ts, period, category, order_by, r.get("rank"), (r.get("user_id") or "").lower(),
                  r.get("user_name"), r.get("pnl"), r.get("volume")) for r in rows])

    def save_trader_stats(self, snap_ts: int, wallet: str, period: str, stats: dict) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO trader_stats VALUES (?,?,?,?,?,?,?)",
                (snap_ts, wallet.lower(), period, stats.get("pnl"), stats.get("volume"),
                 stats.get("rank_pnl"), stats.get("rank_volume")))

    def save_portfolio(self, snap_ts: int, wallet: str, value: float | None, open_positions: int | None) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO portfolio VALUES (?,?,?,?)",
                            (snap_ts, wallet.lower(), value, open_positions))

    def stats_history(self, wallet: str, period: str = "ALL") -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT s.*, p.value FROM trader_stats s LEFT JOIN portfolio p "
            "ON p.wallet=s.wallet AND p.snap_ts=s.snap_ts WHERE s.wallet=? AND s.period=? ORDER BY s.snap_ts",
            (wallet.lower(), period)).fetchall()

    # -- market resolution cache ---------------------------------------------------
    def market(self, slug: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()

    def save_market(self, slug: str, outcomes: str | None, winner: str | None, closed: bool, now: int) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO markets VALUES (?,?,?,?,?)",
                            (slug, outcomes, winner, int(closed), now))

    # -- spot price cache ----------------------------------------------------------
    def price_count(self, symbol: str, start: int, end: int) -> int:
        return self.db.execute("SELECT count(*) FROM prices WHERE symbol=? AND ts BETWEEN ? AND ?",
                               (symbol, start, end)).fetchone()[0]

    def save_prices(self, symbol: str, rows: list[tuple[int, float, float]]) -> None:
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?,?)",
                                [(symbol, ts, o, c) for ts, o, c in rows])

    def prices(self, symbol: str, start: int, end: int) -> dict[int, tuple[float, float]]:
        return {r[0]: (r[1], r[2]) for r in self.db.execute(
            "SELECT ts, open, close FROM prices WHERE symbol=? AND ts BETWEEN ? AND ?", (symbol, start, end))}
