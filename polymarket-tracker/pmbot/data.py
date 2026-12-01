"""Historical data for training and backtesting: market metadata + winners, spot prices, market trades."""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from pmtracker.api import ApiError, PolymarketAPI
from pmtracker.prices import BLOCK, SYMBOLS, BinanceFeed
from pmtracker.store import Store

log = logging.getLogger("pmbot")

SCHEMA = """
CREATE TABLE IF NOT EXISTS updown_markets (
    slug TEXT PRIMARY KEY, asset TEXT, start INTEGER, window INTEGER, condition_id TEXT,
    up_token TEXT, down_token TEXT, winner TEXT, closed INTEGER, checked_at INTEGER
);
CREATE INDEX IF NOT EXISTS updown_markets_start ON updown_markets (asset, window, start);
CREATE TABLE IF NOT EXISTS market_trades (
    condition_id TEXT, ts INTEGER, outcome TEXT, side TEXT, price REAL, size REAL, tx_hash TEXT,
    UNIQUE (condition_id, tx_hash, outcome, side, price, size, ts)
);
CREATE INDEX IF NOT EXISTS market_trades_cid_ts ON market_trades (condition_id, ts);
CREATE TABLE IF NOT EXISTS market_trades_done (condition_id TEXT PRIMARY KEY, n INTEGER);
"""


def ensure_schema(store: Store) -> None:
    store.db.executescript(SCHEMA)


def slug_for(asset: str, window_min: int, start: int) -> str:
    return f"{asset}-updown-{window_min}m-{start}"


def parse_market(slug: str, asset: str, window: int, market: dict) -> dict:
    outcomes = json.loads(market.get("outcomes") or "[]")
    tokens = json.loads(market.get("clobTokenIds") or "[]")
    prices = [float(p) for p in json.loads(market.get("outcomePrices") or "[]")]
    by_name = dict(zip(outcomes, tokens))
    winner = next((o for o, p in zip(outcomes, prices) if p >= 0.99), None)
    closed = bool(market.get("closed")) and winner is not None
    return {"slug": slug, "asset": asset, "start": int(slug.rsplit("-", 1)[1]), "window": window,
            "condition_id": market.get("conditionId"), "up_token": by_name.get("Up"),
            "down_token": by_name.get("Down"), "winner": winner if closed else None, "closed": int(closed)}


def save_market(store: Store, m: dict, now: int) -> None:
    with store.db:
        store.db.execute(
            "INSERT OR REPLACE INTO updown_markets VALUES (?,?,?,?,?,?,?,?,?,?)",
            (m["slug"], m["asset"], m["start"], m["window"], m["condition_id"], m["up_token"],
             m["down_token"], m["winner"], m["closed"], now))


def closed_markets(store: Store, asset: str = "btc", window: int = 300, since: int = 0, until: int | None = None):
    return store.db.execute(
        "SELECT * FROM updown_markets WHERE asset=? AND window=? AND closed=1 AND start>=? AND start<=? ORDER BY start",
        (asset, window, since, until or 10**12)).fetchall()


def market_trades(store: Store, condition_id: str) -> list:
    return store.db.execute("SELECT ts, outcome, side, price, size FROM market_trades WHERE condition_id=? ORDER BY ts",
                            (condition_id,)).fetchall()


def collect(store: Store, asset: str = "btc", window_min: int = 5, days: float = 3, trades: bool = True,
            workers: int = 4, now: int | None = None) -> dict:
    """Fill metadata/winners, spot prices and (optionally) all market trades for the last `days`."""
    ensure_schema(store)
    now = now or int(time.time())
    window = window_min * 60
    last = (now - window - 180) // window * window
    starts = list(range(last - int(days * 86400) // window * window, last + 1, window))
    stats = {"markets": len(starts)}

    # 1. Market metadata and winners (Gamma).
    known = {r["slug"] for r in store.db.execute("SELECT slug FROM updown_markets WHERE closed=1")}
    todo = [slug_for(asset, window_min, s) for s in starts if slug_for(asset, window_min, s) not in known]
    log.info("metadata: %d markets to fetch", len(todo))
    apis = [PolymarketAPI(min_interval=0.25) for _ in range(workers)]
    with ThreadPoolExecutor(workers) as pool:
        futs = {pool.submit(apis[i % workers].market_by_slug, slug): slug for i, slug in enumerate(todo)}
        for fut in as_completed(futs):
            try:
                market = fut.result()
            except ApiError as exc:
                log.warning("gamma %s: %s", futs[fut], exc)
                continue
            if market:
                save_market(store, parse_market(futs[fut], asset, window, market), now)
    stats["closed"] = len(closed_markets(store, asset, window, starts[0], starts[-1]))

    # 2. Spot prices (Binance 1s), blocks fetched in parallel.
    symbol = SYMBOLS[asset]
    lo, hi = starts[0] - 600, starts[-1] + window
    blocks = [b for b in range(lo - lo % BLOCK, hi + 1, BLOCK) if store.price_count(symbol, b, b + BLOCK - 1) < 0.9 * BLOCK]
    log.info("spot: %d blocks of %ds to fetch", len(blocks), BLOCK)
    feeds = [BinanceFeed(store, min_interval=0.1) for _ in range(workers)]
    with ThreadPoolExecutor(workers) as pool:
        futs = {pool.submit(feeds[i % workers]._http, symbol, b, BLOCK): b for i, b in enumerate(blocks)}
        for fut in as_completed(futs):
            try:
                rows = fut.result()
            except Exception as exc:
                log.warning("binance block %s: %s", futs[fut], exc)
                continue
            store.save_prices(symbol, [(int(r[0]) // 1000, float(r[1]), float(r[4])) for r in rows])

    # 3. All trades of each closed market (for backtests).
    if trades:
        done = {r[0] for r in store.db.execute("SELECT condition_id FROM market_trades_done")}
        cids = [m["condition_id"] for m in closed_markets(store, asset, window, starts[0], starts[-1])
                if m["condition_id"] and m["condition_id"] not in done]
        log.info("trades: %d markets to fetch", len(cids))
        with ThreadPoolExecutor(workers) as pool:
            futs = {pool.submit(apis[i % workers].market_trades, cid): cid for i, cid in enumerate(cids)}
            for k, fut in enumerate(as_completed(futs), 1):
                cid = futs[fut]
                try:
                    rows = fut.result()
                except ApiError as exc:
                    log.warning("trades %s: %s", cid, exc)
                    continue
                with store.db:
                    store.db.executemany(
                        "INSERT OR IGNORE INTO market_trades VALUES (?,?,?,?,?,?,?)",
                        [(cid, int(r["timestamp"]), r.get("outcome"), r.get("side"), r.get("price"), r.get("size"),
                          r.get("transaction_hash")) for r in rows])
                    store.db.execute("INSERT OR REPLACE INTO market_trades_done VALUES (?,?)", (cid, len(rows)))
                if k % 100 == 0:
                    log.info("trades: %d/%d markets", k, len(cids))
        stats["with_trades"] = store.db.execute("SELECT count(*) FROM market_trades_done").fetchone()[0]
    return stats
