"""Penyimpanan SQLite: pasar, catatan belajar, sinyal, transaksi, keadaan."""
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples(
  ticker TEXT, ts REAL, x TEXT, p_market REAL, p_model REAL, p_bot REAL);
CREATE INDEX IF NOT EXISTS i_samples ON samples(ticker);
CREATE TABLE IF NOT EXISTS markets(
  ticker TEXT PRIMARY KEY, close_ts REAL, strike REAL, result TEXT,
  ll_market REAL, ll_bot REAL);
CREATE TABLE IF NOT EXISTS signals(
  ticker TEXT PRIMARY KEY, ts REAL, side TEXT, price REAL, p REAL, ret REAL);
CREATE TABLE IF NOT EXISTS trades(
  id TEXT PRIMARY KEY, ticker TEXT, ts REAL, mode TEXT, side TEXT,
  count REAL, price REAL, fees REAL, p REAL, status TEXT, pnl REAL,
  UNIQUE(ticker, mode));
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    def q(self, sql, *a):
        return self.db.execute(sql, a).fetchall()

    def one(self, sql, *a):
        r = self.db.execute(sql, a).fetchone()
        return r[0] if r else None

    def get(self, k, default=None):
        v = self.one("SELECT v FROM kv WHERE k=?", k)
        return default if v is None else json.loads(v)

    def put(self, k, v):
        self.q("INSERT OR REPLACE INTO kv VALUES(?,?)", k, json.dumps(v))

    def add_market(self, m):
        self.q("INSERT OR IGNORE INTO markets(ticker,close_ts,strike) "
               "VALUES(?,?,?)", m.ticker, m.close_ts, m.strike)

    def pending(self, now):
        return [r[0] for r in self.q(
            "SELECT ticker FROM markets WHERE result IS NULL AND close_ts<? "
            "AND close_ts>? ORDER BY close_ts", now, now - 3 * 86400)]

    def returns(self, series):
        return [r[0] for r in self.q(
            "SELECT ret FROM signals WHERE ret IS NOT NULL AND ticker LIKE ? "
            "ORDER BY ts", series + "-%")]

    def total(self, mode, since=0):
        return self.one("SELECT COALESCE(SUM(pnl),0) FROM trades "
                        "WHERE mode=? AND ts>=?", mode, since)

    def open_risk(self, mode):
        return self.one("SELECT COALESCE(SUM(count*price+fees),0) FROM trades "
                        "WHERE mode=? AND pnl IS NULL", mode)
