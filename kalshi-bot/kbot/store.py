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
CREATE INDEX IF NOT EXISTS i_close ON markets(close_ts);
CREATE TABLE IF NOT EXISTS signals(
  ticker TEXT PRIMARY KEY, ts REAL, side TEXT, price REAL, p REAL, ret REAL);
CREATE TABLE IF NOT EXISTS trades(
  id TEXT PRIMARY KEY, ticker TEXT, ts REAL, mode TEXT, side TEXT,
  count REAL, price REAL, fees REAL, p REAL, status TEXT, pnl REAL,
  UNIQUE(ticker, mode));
CREATE TABLE IF NOT EXISTS lanes(ticker TEXT PRIMARY KEY, lane TEXT);
CREATE TABLE IF NOT EXISTS flips(
  ticker TEXT, n INT, ts REAL, run INT, side TEXT, count INT, price REAL,
  cost REAL, PRIMARY KEY(ticker, n));
CREATE TABLE IF NOT EXISTS flips_asli(
  id TEXT PRIMARY KEY, ticker TEXT, ts REAL, side TEXT, want INT, top REAL,
  count REAL, price REAL, cost REAL, status TEXT);
CREATE TABLE IF NOT EXISTS told(id TEXT PRIMARY KEY, ts REAL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


# Pembelian satu jalur saja. Pasar 5 menit dikenali dari nama serinya (KXBTC5M,
# bukan KXBTC15M), mode tengah dari catatan saat membeli.
ONLY = {None: "",
        "lima": " AND ticker LIKE '%5M-%' AND ticker NOT LIKE '%15M-%'",
        "tengah": " AND ticker IN (SELECT ticker FROM lanes "
                  "WHERE lane='tengah')"}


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

    def diffs(self):
        """[(ronde, logloss pasar - bot)] 2000 pasar terakhir."""
        return [tuple(r) for r in self.q(
            "SELECT close_ts, ll_market-ll_bot FROM markets "
            "WHERE ll_bot IS NOT NULL ORDER BY close_ts DESC LIMIT 2000")]

    def proof(self, since, middle=False):
        """[(ticker, ronde, laba per kontrak)] sinyal simulasi yang selesai.

        middle=True: hanya mode tengah. False: semuanya selain itu, karena
        yang dibuktikan cara membeli lain.
        """
        return self.q("SELECT ticker, close_ts, ret FROM signals "
                      "JOIN markets USING(ticker) LEFT JOIN lanes USING(ticker) "
                      "WHERE ret IS NOT NULL AND ts>=? AND (lane IS 'tengah')=? "
                      "ORDER BY close_ts", since, middle)

    def total(self, mode, since=0, lane=None):
        """Laba yang sudah pasti; lane: hanya jalur itu (lihat ONLY)."""
        return self.one("SELECT COALESCE(SUM(pnl),0) FROM trades WHERE mode=? "
                        "AND ts>=?" + ONLY[lane], mode, since)

    def open_risk(self, mode, since=0):
        return self.one("SELECT COALESCE(SUM(count*price+fees),0) FROM trades "
                        "WHERE mode=? AND pnl IS NULL AND ts>=?", mode, since)

    def flipped(self, since=0):
        """Laba martingale uang asli yang sudah pasti."""
        return self.one("SELECT COALESCE(SUM((side=result)*count-cost),0) "
                        "FROM flips_asli JOIN markets USING(ticker) "
                        "WHERE result IS NOT NULL AND ts>=?", since)

    def flip_risk(self):
        """Rugi terburuk ronde martingale uang asli yang belum selesai.

        Sepasang UP dan DOWN bernilai $1 ke arah mana pun. Order yang nasibnya
        belum jelas: modalnya dihitung, kontraknya belum.
        """
        return self.one(
            "SELECT COALESCE(SUM(MAX(0,cost-MIN(up,down))),0) FROM ("
            "SELECT SUM(cost) AS cost, SUM(count*(side='yes')) AS up, "
            "SUM(count*(side='no')) AS down FROM flips_asli "
            "JOIN markets USING(ticker) WHERE result IS NULL GROUP BY ticker)")

    def tally(self, mode, since=0, lane=None):
        """(transaksi selesai, menang); lane: hanya jalur itu."""
        return tuple(self.q(
            "SELECT COUNT(*), COALESCE(SUM(pnl>0),0) FROM trades WHERE mode=? "
            "AND count>0 AND pnl IS NOT NULL AND ts>=?" + ONLY[lane],
            mode, since)[0])
