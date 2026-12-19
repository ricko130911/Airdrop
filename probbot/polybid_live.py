"""Polybid 99¢ live: real data in, virtual money only.

Everything it reads is public and needs no key or wallet:

* Gamma ``GET /events/slug/{asset}-updown-{n}m-{start}``: the market of each
  window (tokens, start and end, rules, the official reference price once
  Polymarket publishes it in ``eventMetadata.priceToBeat``), and later the result;
* the CLOB market websocket (``wss://ws-subscriptions-clob.polymarket.com/ws/market``):
  the live order book and every trade; ``GET /book`` and the Data API ``/trades``
  stand in while the websocket is down;
* the asset's price: Coinbase's websocket, and Coinbase, Kraken and Bitstamp over
  REST (their median as a fallback); Polymarket's Chainlink stream
  (``crypto_prices_chainlink``) is tried too and used when it answers.

It never places, signs or sends an order.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import statistics
import time
import traceback
from dataclasses import asdict
from itertools import islice
from pathlib import Path
from typing import Callable

import requests

from .files import AlreadyRunning, Log, RunLock, append_row, read_json, write_json
from .polybid import Polybid, PolybidConfig, PolybidError, level_queue, resolution_mode, wib
from .polybid_ui import short_title
from .polymarket import (
    DATA_URL, GAMMA_URL, Client, UnexpectedResponse, _as_list, _fee_schedule, _flag, _number, _ts, describe_error,
    fetch_book, fetch_markets_by_id, http_status, iter_open_markets, parse_resolution,
)

CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
RTDS_WS = "wss://ws-live-data.polymarket.com"
COINBASE_WS = "wss://ws-feed.exchange.coinbase.com"
ASSETS = {
    "btc": {"name": "Bitcoin", "coinbase": "BTC-USD", "kraken": "XBTUSD", "bitstamp": "btcusd", "chainlink": "btc/usd"},
    "eth": {"name": "Ethereum", "coinbase": "ETH-USD", "kraken": "ETHUSD", "bitstamp": "ethusd", "chainlink": "eth/usd"},
}
HISTORY_COLUMNS = ["mulai_wib", "selesai_wib", "market_id", "sisi", "share_terisi", "biaya", "hasil", "pemenang",
                   "pnl", "patokan", "sumber_patokan", "order_dipasang", "batal_aman", "z_sinyal", "balik_sinyal"]


def home_dir(base: Path) -> Path:
    return Path(base) / "polybid"


class Paths:
    def __init__(self, base: Path):
        self.dir = home_dir(base)
        self.config = self.dir / "config.json"
        self.state = self.dir / "state.json"
        self.live = self.dir / "live.json"
        self.history = self.dir / "riwayat.csv"
        self.log = self.dir / "polybid.log"
        self.lock = self.dir / "polybid.lock"
        self.problem = self.dir / "galat.json"
        self.service_log = self.dir / "layanan.log"


def load_config(base: Path) -> PolybidConfig:
    return PolybidConfig.from_dict(read_json(Paths(base).config))


def save_config(base: Path, cfg: PolybidConfig) -> None:
    write_json(Paths(base).config, asdict(cfg.validate()))


# --- markets --------------------------------------------------------------------------

def slug_for(asset: str, minutes: int, start_ts: float) -> str:
    return f"{asset}-updown-{minutes}m-{int(start_ts)}"


def price_to_beat(*records) -> float | None:
    """The official reference price from ``eventMetadata``, once Polymarket has it."""
    for rec in records:
        if not isinstance(rec, dict):
            continue
        meta = rec.get("eventMetadata")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = None
        if isinstance(meta, dict):
            for key in ("priceToBeat", "price_to_beat"):
                value = _number(meta.get(key))
                if value is not None and value > 0:
                    return value
    return None


def parse_updown(raw: dict, event: dict | None, minutes: int) -> tuple[dict | None, str]:
    """One Up/Down market, normalised: (record, "ok") or (None, reason)."""
    event = event if isinstance(event, dict) else {}
    outcomes = [str(o).strip() for o in _as_list(raw.get("outcomes"))]
    tokens = _as_list(raw.get("clobTokenIds")) or _as_list(raw.get("positionIds"))
    if len(outcomes) != 2 or len(tokens) != 2 or not all(str(t).strip() for t in tokens):
        return None, "bukan_biner"
    low = [o.lower() for o in outcomes]
    if "up" not in low or "down" not in low:
        return None, "bukan_up_down"
    up = low.index("up")
    end_ts = _ts(raw.get("endDate") or event.get("endDate"))
    if end_ts is None:
        return None, "tanpa_end_date"
    start_ts = _ts(raw.get("eventStartTime") or event.get("startTime"))
    start_known = start_ts is not None and 0 < end_ts - start_ts <= 3 * 3600
    if not start_known:
        start_ts = end_ts - minutes * 60
    market_id = str(raw.get("id") or "")
    if not market_id:
        return None, "tanpa_id"
    description = str(raw.get("description") or event.get("description") or "")
    fee = _fee_schedule(raw)
    delay_ms = _number(raw.get("takerDelayMs"))
    if delay_ms is None and _number(raw.get("secondsDelay")) is not None:
        delay_ms = _number(raw.get("secondsDelay")) * 1000
    return {
        "market_id": market_id, "condition_id": raw.get("conditionId"),
        "slug": raw.get("slug") or event.get("slug"), "title": str(event.get("title") or raw.get("question") or ""),
        "question": str(raw.get("question") or ""), "start_ts": start_ts, "end_ts": end_ts,
        "start_known": start_known, "up_token": str(tokens[up]).strip(), "down_token": str(tokens[1 - up]).strip(),
        "up_label": outcomes[up], "down_label": outcomes[1 - up],
        "tick": _number(raw.get("orderPriceMinTickSize")), "min_size": _number(raw.get("orderMinSize")) or 0.0,
        "up_index": up, "mode": resolution_mode(description), "rule": description[:700],
        "ref": price_to_beat(raw, event),
        "closed": _flag(raw.get("closed")), "accepting": _flag(raw.get("acceptingOrders")),
        "fees_enabled": _flag(raw.get("feesEnabled")),
        "fee_rate": fee[0] if fee else None, "fee_exp": fee[1] if fee else None,
        "taker_delay_s": max(0.0, min(delay_ms or 0.0, 10_000.0)) / 1000,
    }, "ok"


def find_market(client: Client, asset: str, minutes: int, start_ts: float) -> dict | None:
    """The Up/Down market of the window that starts at ``start_ts``: by its slug
    (Gamma ``/events/slug/``), else from the list of open markets ending then."""
    end = start_ts + minutes * 60
    try:
        event = client.get_json(f"{GAMMA_URL}/events/slug/{slug_for(asset, minutes, start_ts)}")
    except requests.HTTPError as exc:
        if http_status(exc) not in (404, 400, 422):
            raise
        event = None
    if isinstance(event, dict):
        for raw in event.get("markets") or []:
            if isinstance(raw, dict):
                rec, _ = parse_updown(raw, event, minutes)
                if rec and abs(rec["end_ts"] - end) <= 60:
                    return rec
    name = ASSETS[asset]["name"].lower()
    for raw in islice(iter_open_markets(client, end - 60, end + 60, 0), 300):
        question, slug = str(raw.get("question") or "").lower(), str(raw.get("slug") or "")
        if name not in question or "up or down" not in question:
            continue
        if slug and f"-{minutes}m-" not in slug:
            continue
        rec, _ = parse_updown(raw, None, minutes)
        if rec and rec["start_known"] and abs(rec["end_ts"] - end) <= 60 and abs(rec["start_ts"] - start_ts) <= 60:
            return rec
    return None


def payout_up(raw: dict) -> float | None:
    """Polymarket's result as the payout of one UP share (1, 0 or 0.5), whatever
    the order of the outcomes in the record."""
    payout = parse_resolution(raw)[0]
    if payout is None:
        return None
    low = [str(o).strip().lower() for o in _as_list(raw.get("outcomes"))]
    return 1.0 - payout if low[:2] == ["down", "up"] else payout


def window_start(now: float, minutes: int) -> int:
    period = minutes * 60
    return int(now // period * period)


# --- websocket messages ----------------------------------------------------------------------

def clob_events(message) -> list[dict]:
    """The CLOB websocket sends one event or a list of them."""
    if isinstance(message, (bytes, bytearray)):
        message = message.decode("utf-8", "replace")
    if not isinstance(message, str) or not message.startswith(("{", "[")):
        return []  # "PONG" and other plain text
    try:
        data = json.loads(message)
    except ValueError:
        return []
    items = data if isinstance(data, list) else [data]
    return [e for e in items if isinstance(e, dict)]


def _levels(rows) -> list[tuple[float, float]]:
    out = []
    for row in rows or []:
        if isinstance(row, dict):
            price, size = _number(row.get("price")), _number(row.get("size"))
            if price is not None and size is not None and 0 < price < 1:
                out.append((price, size))
    return out


def apply_clob_event(bot: Polybid, event: dict, now: float, hints: dict | None = None) -> str:
    """Apply one CLOB market event to the books and the order. Returns its type."""
    kind = event.get("event_type") or ""
    if kind == "book":
        token = str(event.get("asset_id") or "")
        bids, asks = event.get("bids", event.get("buys")), event.get("asks", event.get("sells"))
        if token and isinstance(bids, list) and isinstance(asks, list):
            bot.book(token).replace(_levels(bids), _levels(asks), now, "ws")
            bot.on_book_change(token)
    elif kind == "price_change":
        changes = event.get("price_changes")
        if changes is None and event.get("changes") is not None:  # the older shape: one asset per event
            changes = [dict(c, asset_id=event.get("asset_id")) for c in event["changes"] if isinstance(c, dict)]
        for change in changes or []:
            if not isinstance(change, dict):
                continue
            token = str(change.get("asset_id") or "")
            price, size = _number(change.get("price")), _number(change.get("size"))
            side = str(change.get("side") or "").upper()
            if token and price is not None and size is not None and side in ("BUY", "SELL"):
                bot.book(token).set_level(side, price, size, now)
                bot.book(token).source = "ws"
                bot.on_book_change(token)
    elif kind == "last_trade_price":
        price, size = _number(event.get("price")), _number(event.get("size"))
        side = str(event.get("side") or "").upper()
        stamp = _number(event.get("timestamp"))
        if price is not None and size and side in ("BUY", "SELL"):
            bot.on_trade(str(event.get("asset_id") or ""), price, size, side, now,
                         key=event.get("transaction_hash") or None,
                         trade_ts=stamp / 1000 if stamp and stamp > 1e11 else stamp)
    elif kind == "tick_size_change":
        w = bot.window
        if w and str(event.get("asset_id")) in (w["up_token"], w["down_token"]):
            w["tick"] = _number(event.get("new_tick_size")) or w["tick"]
    elif kind == "market_resolved" and hints is not None:
        hints[str(event.get("market") or "")] = str(event.get("winning_asset_id") or "")
    return kind


def chainlink_subscription(symbol: str) -> str:
    """The live-data subscribe message. The filter goes as compact JSON, exactly as
    Polymarket's own example writes it ({"symbol":"btc/usd"})."""
    return json.dumps({"action": "subscribe", "subscriptions": [
        {"topic": "crypto_prices_chainlink", "type": "*",
         "filters": json.dumps({"symbol": symbol}, separators=(",", ":"))}]})


def chainlink_value(message, symbol: str) -> tuple[float | None, float] | None:
    """(timestamp in seconds or None, price) of the NEWEST point for ``symbol`` in a
    Polymarket live-data Chainlink message. A snapshot can list many old points, in
    any order: the one with the latest timestamp wins, never simply the last one."""
    best: tuple[float | None, float] | None = None
    for data in clob_events(message):
        if data.get("topic") != "crypto_prices_chainlink":
            continue
        payload = data.get("payload") or {}
        if not isinstance(payload, dict) or str(payload.get("symbol") or symbol).lower() != symbol:
            continue
        points = payload.get("data") if isinstance(payload.get("data"), list) else [payload]
        for point in points:
            if not isinstance(point, dict) or str(point.get("symbol") or symbol).lower() != symbol:
                continue
            value, stamp = _number(point.get("value")), _number(point.get("timestamp"))
            if not value or value <= 0:
                continue
            ts = (stamp / 1000 if stamp > 1e11 else stamp) if stamp else None
            if best is None or (ts is not None and (best[0] is None or ts >= best[0])):
                best = (ts, value)
    return best


def chainlink_fresh(point: tuple[float | None, float] | None, now: float, max_age: float) -> bool:
    """A Chainlink point counts as live only when it is recent: an old point from a
    snapshot must not pass for the price of now."""
    if point is None:
        return False
    ts = point[0]
    return ts is None or now - ts <= max_age


def coinbase_value(message) -> float | None:
    for data in clob_events(message):
        if data.get("type") == "ticker":
            value = _number(data.get("price"))
            if value and value > 0:
                return value
    return None


def parse_rest_price(name: str, payload) -> float | None:
    if not isinstance(payload, dict):
        return None
    if name == "coinbase":
        return _number(payload.get("price"))
    if name == "kraken":
        result = payload.get("result") or {}
        for ticker in result.values():
            if isinstance(ticker, dict) and isinstance(ticker.get("c"), list) and ticker["c"]:
                return _number(ticker["c"][0])
        return None
    if name == "bitstamp":
        return _number(payload.get("last"))
    return None


def rest_price_url(name: str, asset: str) -> tuple[str, dict | None]:
    a = ASSETS[asset]
    return {
        "coinbase": (f"https://api.exchange.coinbase.com/products/{a['coinbase']}/ticker", None),
        "kraken": ("https://api.kraken.com/0/public/Ticker", {"pair": a["kraken"]}),
        "bitstamp": (f"https://www.bitstamp.net/api/v2/ticker/{a['bitstamp']}/", None),
    }[name]


# --- feed status -----------------------------------------------------------------------------

class Feed:
    def __init__(self, label: str, max_age: float):
        self.label, self.max_age = label, max_age
        self.price: float | None = None
        self.last: float = 0.0
        self.connected = False
        self.error: str | None = None
        self.messages = 0

    def seen(self, now: float, price: float | None = None) -> None:
        self.connected, self.last, self.error = True, now, None
        self.messages += 1
        if price is not None:
            self.price = price

    def fail(self, error: str) -> None:
        self.connected, self.error = False, error

    def fresh(self, now: float) -> bool:
        return self.connected and now - self.last <= self.max_age

    def view(self, now: float) -> dict:
        return {"label": self.label, "ok": self.fresh(now), "age": now - self.last if self.last else None,
                "price": self.price, "error": self.error, "messages": self.messages}


def _connect(url: str):
    from websockets.asyncio.client import connect

    return connect(url, open_timeout=10, ping_interval=20, ping_timeout=20, close_timeout=2, max_size=8 * 2 ** 20)


# --- the runner ---------------------------------------------------------------------------------

class LiveRunner:
    """Runs the paper trader on live data until ``stop`` is set."""

    def __init__(self, base: Path, cfg: PolybidConfig | None = None, clock: Callable[[], float] = time.time,
                 echo: Callable[[str], None] | None = None, chainlink: bool = True,
                 urls: dict | None = None):
        self.base = Path(base)
        self.paths = Paths(self.base)
        self.paths.dir.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.log = Log(self.paths.log, echo)
        state = read_json(self.paths.state)
        if state is not None and state.get("version") != 1:
            raise PolybidError("State tersimpan dari versi lain. Mulai baru: probbot polybid reset")
        cfg = PolybidConfig.from_dict(state["config"]) if state else (cfg or load_config(self.base))
        self.cfg = cfg.validate()
        if self.cfg.asset not in ASSETS:
            raise PolybidError(f"Aset belum didukung: {self.cfg.asset}")
        self.bot = Polybid(self.cfg, state, now=clock(), log=self.log)
        self.urls = {"clob": CLOB_WS, "rtds": RTDS_WS, "coinbase": COINBASE_WS, **(urls or {})}
        self.use_chainlink = chainlink
        self.feeds = {
            "chainlink": Feed("Chainlink", self.cfg.stale_s),
            "coinbase-ws": Feed("coinbase-ws", self.cfg.stale_s),
            "coinbase": Feed("coinbase", 10.0),
            "kraken": Feed("kraken", 10.0),
            "bitstamp": Feed("bitstamp", 10.0),
            "clob": Feed("CLOB ws", 15.0),
            "gamma": Feed("Gamma", 120.0),
        }
        self.markets: dict[int, dict] = {}
        self.market_error: str | None = None
        self.hints: dict[str, str] = {}
        self.started_at = clock()
        self.stop: asyncio.Event | None = None
        self.subscribed: tuple[str, ...] = ()
        self._ref_polled = 0.0
        self._next_lookup = 0.0
        self._last_settle = 0.0
        self._errors: dict[str, str] = {}

    # -- helpers --

    @property
    def stopping(self) -> bool:
        return self.stop is not None and self.stop.is_set()

    async def sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def note_error(self, where: str, exc: BaseException) -> None:
        text = describe_error(exc) if isinstance(exc, (requests.RequestException, UnexpectedResponse)) \
            else f"{type(exc).__name__}: {exc}"
        if self._errors.get(where) != text:  # log each new problem once, not every retry
            self._errors[where] = text
            self.log(f"[galat] {where}: {text}")

    def clear_error(self, where: str) -> None:
        if self._errors.pop(where, None):
            self.log(f"[info] {where} pulih")

    def current_price(self, now: float) -> tuple[float | None, str, bool]:
        """Chainlink when it streams, else Coinbase's websocket, else the median of
        the REST quotes. The flag says whether the price is fresh enough to act on."""
        for name in ("chainlink", "coinbase-ws"):
            feed = self.feeds[name]
            if feed.price is not None and feed.fresh(now):
                return feed.price, name, True
        quotes = [self.feeds[n].price for n in ("coinbase", "kraken", "bitstamp")
                  if self.feeds[n].price is not None and self.feeds[n].fresh(now)]
        if quotes:
            return statistics.median(quotes), "median", True
        latest = max((f for f in self.feeds.values() if f.price is not None and f.label not in ("CLOB ws", "Gamma")),
                     key=lambda f: f.last, default=None)
        return (latest.price, latest.label, False) if latest else (None, "", False)

    def wanted_tokens(self) -> tuple[str, ...]:
        tokens: list[str] = []
        w = self.bot.window
        if w:
            tokens += [w["up_token"], w["down_token"]]
        now = self.clock()
        start = window_start(now, self.cfg.minutes)
        for key in (start, start + self.cfg.minutes * 60):
            market = self.markets.get(key)
            if market:
                tokens += [market["up_token"], market["down_token"]]
        return tuple(dict.fromkeys(tokens))

    # -- tasks --

    async def run(self, stop: asyncio.Event) -> None:
        self.stop = stop
        self.log(f"[info] polybid jalan (PID {os.getpid()}) · {self.cfg.asset.upper()} {self.cfg.minutes}m · "
                 f"bid {self.cfg.bid_price * 100:g}¢ × {self.cfg.shares:g} · uang virtual")
        loops = [self.loop_markets, self.loop_strategy, self.loop_settle, self.loop_rest_prices,
                 self.loop_coinbase_ws, self.loop_clob, self.loop_book_rest, self.loop_trades_rest,
                 self.loop_write, *([self.loop_chainlink] if self.use_chainlink else [])]
        tasks = [asyncio.create_task(self.supervise(loop)) for loop in loops]
        await stop.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.save()
        self.log("[info] polybid berhenti")

    async def supervise(self, loop: Callable) -> None:
        """Keep one loop alive: if it ever ends with an error, log it and start it again."""
        while not self.stopping:
            try:
                await loop()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one broken loop must not stop the others
                self.log(traceback.format_exc())
                self.note_error(loop.__name__, exc)
            await self.sleep(5.0)

    async def guarded(self, name: str, step: Callable, every: float) -> None:
        """Run ``step`` every ``every`` seconds; an error is logged and retried."""
        while not self.stopping:
            try:
                result = step()
                if asyncio.iscoroutine(result):
                    await result
                self.clear_error(name)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a 24-hour process must survive its own bugs
                if not isinstance(exc, (requests.RequestException, UnexpectedResponse)):
                    self.log(traceback.format_exc())
                self.note_error(name, exc)
            await self.sleep(every)

    async def loop_markets(self) -> None:
        client = Client(pause=0.0, retries=1, timeout=8.0)
        await self.guarded("pasar", lambda: self.step_markets(client), 1.0)

    async def step_markets(self, client: Client) -> None:
        now = self.clock()
        period = self.cfg.minutes * 60
        start = window_start(now, self.cfg.minutes)
        w = self.bot.window
        if (not w or w["start_ts"] != start) and now >= self._next_lookup:
            market = self.markets.get(start)
            if market is None:
                try:
                    market = await asyncio.to_thread(find_market, client, self.cfg.asset, self.cfg.minutes, start)
                    self.feeds["gamma"].seen(self.clock())
                except (requests.RequestException, UnexpectedResponse) as exc:
                    self.feeds["gamma"].fail(describe_error(exc))
                    self._next_lookup = now + 5
                    raise
            if market is None:
                self.market_error = f"pasar {slug_for(self.cfg.asset, self.cfg.minutes, start)} belum ditemukan"
                self._next_lookup = now + 5
                if w and now >= w["end_ts"]:
                    self.bot.finish_window(now)
                return
            self.market_error = None
            self.markets = {k: v for k, v in self.markets.items() if k >= start - period}
            self.markets[start] = market
            self.bot.start_window(market, now)
            self.bot.window["rule"] = market.get("rule", "")
            if market.get("ref"):
                self.bot.set_reference(market["ref"], "resmi", now)
        w = self.bot.window
        if not w:
            return
        if start + period not in self.markets and now - start > 5:  # the next market, for a seamless switch
            try:
                nxt = await asyncio.to_thread(find_market, client, self.cfg.asset, self.cfg.minutes, start + period)
                if nxt:
                    self.markets[start + period] = nxt
            except (requests.RequestException, UnexpectedResponse) as exc:
                self.note_error("pasar berikut", exc)
        price, source, fresh = self.current_price(now)
        if fresh and w["start_price"] is None and w["start_ts"] <= now <= w["start_ts"] + 2:
            self.bot.note_start_price(price)
            w["start_source"] = source
        if w["ref"] is None and now >= w["start_ts"] + 3 and w["start_price"] is not None:
            if w.get("start_source") == "chainlink":
                self.bot.set_reference(w["start_price"], "chainlink", now)
            else:  # our exchange price at the start, moved by the measured basis like the live price
                mean, _, n = self.bot.basis()
                self.bot.set_reference(w["start_price"] + (mean if n >= 5 else 0.0), "taksiran", now)
        if w["ref_source"] != "resmi" and now - self._ref_polled >= 10 and now >= w["start_ts"]:
            self._ref_polled = now
            event = await asyncio.to_thread(self._fetch_event, client, w)
            ref = price_to_beat(event, *((event or {}).get("markets") or []))
            if ref:
                ours = w["start_price"] if w.get("start_source") not in (None, "chainlink") else None
                self.bot.set_reference(ref, "resmi", now, our_start=ours)
                self.log(f"[info] patokan resmi {ref:,.2f}")

    def _fetch_event(self, client: Client, w: dict) -> dict | None:
        try:
            event = client.get_json(f"{GAMMA_URL}/events/slug/{w.get('slug') or ''}")
        except requests.HTTPError as exc:
            if http_status(exc) == 404:
                return None
            raise
        self.feeds["gamma"].seen(self.clock())
        return event if isinstance(event, dict) else None

    async def loop_strategy(self) -> None:
        def step():
            now = self.clock()
            price, source, fresh = self.current_price(now)
            if fresh:
                self.bot.tape.add(now, price, source)
            self.bot.tick(now, price, source, fresh)
        await self.guarded("strategi", step, 0.2)

    async def loop_settle(self) -> None:
        client = Client(pause=0.0, retries=1, timeout=10.0)
        await self.guarded("hasil", lambda: self.step_settle(client), 5.0)

    async def step_settle(self, client: Client) -> None:
        now = self.clock()
        due = [w for w in self.bot.due_for_result(now) if now >= w["end_ts"] + 10]
        if not due:
            return
        hinted = any(w.get("condition_id") in self.hints for w in due)
        if not hinted and now - self._last_settle < 10:
            return
        self._last_settle = now
        raws = await asyncio.to_thread(fetch_markets_by_id, client, [w["market_id"] for w in due])
        self.feeds["gamma"].seen(self.clock())
        for w in list(due):
            payout = payout_up(raws[w["market_id"]]) if w["market_id"] in raws else None
            if payout is not None:
                self.record(self.bot.settle(w["market_id"], payout, now))
        for w in self.bot.expired(now):
            self.record(self.bot.settle(w["market_id"], None, now, expired=True))

    def record(self, w: dict | None) -> None:
        if not w:
            return
        sig = w.get("signal") or {}
        append_row(self.paths.history, HISTORY_COLUMNS, {
            "mulai_wib": wib(w["start_ts"], "%Y-%m-%d %H:%M"), "selesai_wib": wib(w["end_ts"], "%H:%M"),
            "market_id": w["market_id"], "sisi": w.get("side") or "", "share_terisi": round(w["filled"], 4),
            "biaya": round(w["cost"], 4), "hasil": w["result"], "pemenang": w.get("winner") or "",
            "pnl": round(w.get("pnl") or 0.0, 4), "patokan": w.get("ref"), "sumber_patokan": w.get("ref_source") or "",
            "order_dipasang": w["placed"], "batal_aman": w["cancels"],
            "z_sinyal": round(sig["z"], 3) if sig.get("z") is not None else "",
            "balik_sinyal": round(sig["p_rev"], 6) if sig.get("p_rev") is not None else "",
        })
        self.save()

    async def loop_rest_prices(self) -> None:
        sessions = {name: requests.Session() for name in ("coinbase", "kraken", "bitstamp")}

        def fetch(name: str) -> float | None:
            url, params = rest_price_url(name, self.cfg.asset)
            resp = sessions[name].get(url, params=params, timeout=4, headers={"User-Agent": "probbot-polybid/1.0"})
            resp.raise_for_status()
            return parse_rest_price(name, resp.json())

        async def step():
            for name in sessions:
                try:
                    price = await asyncio.to_thread(fetch, name)
                except (requests.RequestException, ValueError) as exc:
                    self.feeds[name].fail(describe_error(exc) if isinstance(exc, requests.RequestException)
                                          else "jawaban tidak terbaca")
                    continue
                if price and price > 0:
                    self.feeds[name].seen(self.clock(), price)
                else:
                    self.feeds[name].fail("tanpa harga")
        await self.guarded("harga REST", step, 2.0)

    async def ws_forever(self, name: str, url: str, session: Callable, retry_max: float = 30.0) -> None:
        delay = 1.0
        while not self.stopping:
            try:
                async with _connect(url) as ws:
                    delay = 1.0
                    await session(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect whatever went wrong
                self.feeds[name].fail(f"{type(exc).__name__}: {str(exc)[:80]}")
                self.note_error(self.feeds[name].label, exc)
            else:
                self.feeds[name].connected = False
            await self.sleep(delay)
            delay = min(delay * 2, retry_max)

    async def recv(self, ws, timeout: float = 1.0):
        try:
            return await asyncio.wait_for(ws.recv(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def loop_coinbase_ws(self) -> None:
        product = ASSETS[self.cfg.asset]["coinbase"]

        async def session(ws):
            await ws.send(json.dumps({"type": "subscribe", "product_ids": [product], "channels": ["ticker"]}))
            feed = self.feeds["coinbase-ws"]
            opened = self.clock()
            while not self.stopping:
                message = await self.recv(ws)
                now = self.clock()
                value = coinbase_value(message) if message is not None else None
                if value:
                    feed.seen(now, value)
                    self.clear_error(feed.label)
                elif now - max(feed.last, opened) > 60:
                    return  # silent for a minute: reconnect
        await self.ws_forever("coinbase-ws", self.urls["coinbase"], session)

    async def loop_chainlink(self) -> None:
        symbol = ASSETS[self.cfg.asset]["chainlink"]

        async def session(ws):
            await ws.send(chainlink_subscription(symbol))
            feed = self.feeds["chainlink"]
            opened = last_ping = self.clock()
            while not self.stopping:
                message = await self.recv(ws)
                now = self.clock()
                if now - last_ping >= 5:
                    await ws.send("PING")
                    last_ping = now
                point = chainlink_value(message, symbol) if message is not None else None
                if chainlink_fresh(point, now, max(15.0, self.cfg.stale_s * 3)):
                    feed.seen(now, point[1])
                elif now - max(feed.last, opened) > 20:
                    feed.fail("tanpa data")
                    return
        await self.ws_forever("chainlink", self.urls["rtds"], session, retry_max=120.0)

    async def loop_clob(self) -> None:
        async def session(ws):
            tokens = self.wanted_tokens()
            while not tokens and not self.stopping:
                await self.sleep(1.0)
                tokens = self.wanted_tokens()
            await ws.send(json.dumps({"assets_ids": list(tokens), "type": "market", "custom_feature_enabled": True}))
            self.subscribed = tokens
            feed = self.feeds["clob"]
            feed.seen(self.clock())
            last_ping = self.clock()
            while not self.stopping:
                message = await self.recv(ws)
                now = self.clock()
                if now - last_ping >= 10:
                    await ws.send("PING")
                    last_ping = now
                if message is not None:
                    feed.seen(now)
                    for event in clob_events(message):
                        apply_clob_event(self.bot, event, now, self.hints)
                elif now - feed.last > 30:
                    return  # no message and no PONG for 30 s: reconnect
                wanted = self.wanted_tokens()
                w = self.bot.window
                in_zone = w is not None and w["end_ts"] - now <= self.cfg.bid_zone_s + 5
                if wanted and set(wanted) != set(self.subscribed) and (not in_zone or not
                                                                    set(self.subscribed) & set(wanted)):
                    return  # resubscribe with the new markets, never in the middle of the bid zone
        await self.ws_forever("clob", self.urls["clob"], session)

    async def loop_book_rest(self) -> None:
        client = Client(pause=0.0, retries=0, timeout=5.0)

        async def step():
            w = self.bot.window
            if not w:
                return
            now = self.clock()
            ws_ok = self.feeds["clob"].fresh(now)
            for token in (w["up_token"], w["down_token"]):
                book = self.bot.book(token)
                if not book.updated or (not ws_ok and now - book.updated > 3):
                    parsed = await asyncio.to_thread(fetch_book, client, token)
                    book.replace(parsed["bids"], parsed["asks"], self.clock(), "rest")
                    self.bot.on_book_change(token)
        await self.guarded("order book REST", step, 2.0)

    async def loop_trades_rest(self) -> None:
        client = Client(pause=0.0, retries=0, timeout=5.0)

        async def step():
            w = self.bot.window
            order = (w or {}).get("order")
            now = self.clock()
            if not w or not order or order["status"] != "terbuka" or self.feeds["clob"].fresh(now):
                return
            rows = await asyncio.to_thread(client.get_json, f"{DATA_URL}/trades",
                                           {"market": w["condition_id"], "limit": 200, "takerOnly": "true"})
            for row in reversed(rows if isinstance(rows, list) else []):
                if not isinstance(row, dict):
                    continue
                price, size, stamp = _number(row.get("price")), _number(row.get("size")), _number(row.get("timestamp"))
                side = str(row.get("side") or "").upper()
                if price is not None and size and side in ("BUY", "SELL") and stamp:
                    self.bot.on_trade(str(row.get("asset") or ""), price, size, side, self.clock(),
                                      key=row.get("transactionHash") or None,
                                      trade_ts=stamp / 1000 if stamp > 1e11 else stamp)
        await self.guarded("transaksi REST", step, 2.0)

    async def loop_write(self) -> None:
        await self.guarded("simpan", self.save, 1.0)

    # -- files --

    def live_view(self) -> dict:
        now = self.clock()
        price, source, fresh = self.current_price(now)
        w = self.bot.window
        books = {}
        if w:
            up, down = self.bot.book(w["up_token"]), self.bot.book(w["down_token"])
            price_level = self.cfg.bid_price
            books = {
                "up": {**up.summary(), "wall": level_queue(up, down, price_level)},
                "down": {**down.summary(), "wall": level_queue(down, up, price_level)},
            }
        mean, spread, n = self.bot.basis()
        return {
            "version": 1, "pid": os.getpid(), "heartbeat": now, "started_at": self.started_at,
            "price": {"value": price, "source": source, "fresh": fresh}, "signal": asdict(self.bot.signal),
            "books": books, "feeds": {k: f.view(now) for k, f in self.feeds.items()
                                      if k != "chainlink" or self.use_chainlink},
            "market_error": self.market_error, "errors": dict(self._errors),
            "cash": {"free": self.bot.free_cash(), "locked": self.bot.locked(), "equity": self.bot.equity()},
            "basis": {"mean": mean, "sd": spread, "n": n},
        }

    def save(self) -> None:
        write_json(self.paths.state, self.bot.state)
        write_json(self.paths.live, self.live_view(), sync=False)


# --- entry points ---------------------------------------------------------------------------------

def serve(base: Path, chainlink: bool = True, echo: Callable[[str], None] | None = None,
          wait_on_error: float = 300.0) -> int:
    """``probbot polybid jalan``: run until SIGTERM/SIGINT. A problem that stops it
    at the start is written to galat.json for the dashboard, then it waits before
    exiting so the service manager does not restart it in a tight loop."""
    p = Paths(base)
    log = Log(p.log, echo)
    try:
        with RunLock(p.lock, "Polybid sudah berjalan di proses lain. Lihat: probbot polybid"):
            runner = LiveRunner(base, echo=echo, chainlink=chainlink)
            p.problem.unlink(missing_ok=True)
            asyncio.run(_main(runner))
        return 0
    except AlreadyRunning as exc:
        log(f"[galat] {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - written down for the dashboard, then a slow retry
        message = str(exc) if isinstance(exc, PolybidError) else f"{type(exc).__name__}: {exc}"
        if not isinstance(exc, PolybidError):
            log(traceback.format_exc())
        log(f"[galat] {message}")
        write_json(p.problem, {"ts": time.time(), "error": message})
        time.sleep(wait_on_error)
        return 1


async def _main(runner: LiveRunner) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    await runner.run(stop)


def reset(base: Path, stamp: str | None = None) -> Path | None:
    """Move the current run aside (polybid.lama-<time>), keeping its settings."""
    p = Paths(base)
    if not p.dir.exists():
        return None
    with RunLock(p.lock, "Polybid masih berjalan. Matikan dulu: probbot polybid off"):
        pass
    target = p.dir.with_name(f"polybid.lama-{stamp or time.strftime('%Y%m%d-%H%M%S')}")
    os.replace(p.dir, target)
    config = read_json(target / "config.json")
    if config:
        write_json(p.config, config)
    return target


def load_view(base: Path, now: float | None = None) -> dict:
    """What the dashboard shows, read from the files the engine writes."""
    from .files import pid_matches

    now = time.time() if now is None else now
    p = Paths(base)
    state, live = read_json(p.state), read_json(p.live) or {}
    alive = pid_matches(live.get("pid"), "probbot", "polybid", "jalan") if live.get("pid") else False
    problem = read_json(p.problem)
    if problem and float(problem.get("ts") or 0) < float(live.get("heartbeat") or 0):
        problem = None
    cfg = PolybidConfig.from_dict((state or {}).get("config") or read_json(p.config))
    beat = live.get("heartbeat")
    return {"state": state, "live": live, "alive": alive, "now": now, "config": cfg,
            "stale": bool(alive and beat and now - float(beat) > 30), "problem": (problem or {}).get("error")}


# --- the live check ---------------------------------------------------------------------------------

async def _collect(url: str, first: str | None, seconds: float, on_message: Callable, ping: str | None = None) -> int:
    """Open a websocket, send ``first``, feed messages to ``on_message`` for
    ``seconds``; returns how many messages arrived."""
    count = 0
    async with _connect(url) as ws:
        if first:
            await ws.send(first)
        end = time.monotonic() + seconds
        last_ping = time.monotonic()
        while time.monotonic() < end:
            if ping and time.monotonic() - last_ping >= 5:
                await ws.send(ping)
                last_ping = time.monotonic()
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=max(0.1, min(1.0, end - time.monotonic())))
            except asyncio.TimeoutError:
                continue
            count += 1
            if on_message(message):
                break
    return count


def check_live(cfg: PolybidConfig, client: Client | None = None, urls: dict | None = None,
               on_check: Callable | None = None, clock: Callable[[], float] = time.time,
               listen: float = 8.0, chainlink_wait: float = 12.0) -> list:
    """``probbot polybid cek``: every source Polybid reads, called for real, with a
    plain verdict for each. Read-only; about half a minute."""
    from .check import FAIL, PASS, WARN, Check

    urls = {"clob": CLOB_WS, "rtds": RTDS_WS, "coinbase": COINBASE_WS, **(urls or {})}
    client = client or Client(pause=0.0, retries=1, timeout=10.0)
    on_check = on_check or (lambda c: None)
    checks: list = []

    def add(check):
        checks.append(check)
        on_check(check)

    def ws_error(exc: BaseException) -> str:
        return describe_error(exc) if isinstance(exc, requests.RequestException) else f"{type(exc).__name__}: {exc}"

    now = clock()
    start = window_start(now, cfg.minutes)
    slug = slug_for(cfg.asset, cfg.minutes, start)
    try:
        market = find_market(client, cfg.asset, cfg.minutes, start)
    except (requests.RequestException, UnexpectedResponse) as exc:
        add(Check("Pasar sekarang (Gamma)", FAIL, describe_error(exc)))
        return checks
    if market is None:
        add(Check("Pasar sekarang (Gamma)", FAIL, f"{slug} tidak ditemukan, lewat slug maupun daftar pasar"))
        return checks
    add(Check("Pasar sekarang (Gamma)", PASS,
              f"{short_title(market['title'])} · {wib(market['start_ts'])}-{wib(market['end_ts'])} WIB · "
              f"tick {market['tick'] or '?'} · min {market['min_size']:g} share"))
    rule = " ".join(market.get("rule", "").split())
    sentence = next((s for s in re.split(r"(?<=\.)\s+", rule) if "resolve" in s.lower()), rule[:200])
    add(Check("Aturan resolusi", PASS if rule else WARN,
              f"mode {'TWAP' if market['mode'] == 'twap' else 'harga titik'}: {sentence[:220] or '(kosong)'}",
              critical=False))

    try:
        book = fetch_book(client, market["up_token"])
        bid = book["bids"][0][0] if book["bids"] else None
        ask = book["asks"][0][0] if book["asks"] else None
        add(Check("Order book (CLOB REST)", PASS, f"UP bid {bid} / ask {ask} · {len(book['bids'])} level bid"))
    except (requests.RequestException, UnexpectedResponse) as exc:
        add(Check("Order book (CLOB REST)", FAIL, describe_error(exc)))

    kinds: dict[str, int] = {}

    def on_clob(message) -> bool:
        for event in clob_events(message):
            kind = event.get("event_type") or "?"
            kinds[kind] = kinds.get(kind, 0) + 1
        return False

    sub = json.dumps({"assets_ids": [market["up_token"], market["down_token"]], "type": "market",
                      "custom_feature_enabled": True})
    try:
        asyncio.run(_collect(urls["clob"], sub, listen, on_clob, ping="PING"))
        detail = ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) or "tersambung, tapi tanpa pesan"
        add(Check("Websocket CLOB (book + transaksi)", PASS if kinds.get("book") else WARN,
                  f"{listen:g} detik: {detail}", critical=False))
    except Exception as exc:  # noqa: BLE001 - reported as a failed check
        add(Check("Websocket CLOB (book + transaksi)", WARN, f"{ws_error(exc)}; pakai REST sebagai cadangan",
                  critical=False))

    prices: dict[str, float] = {}
    got: list[float] = []

    def on_coinbase(message) -> bool:
        value = coinbase_value(message)
        if value:
            got.append(value)
        return bool(got)

    try:
        asyncio.run(_collect(urls["coinbase"], json.dumps({"type": "subscribe", "product_ids": [
            ASSETS[cfg.asset]["coinbase"]], "channels": ["ticker"]}), listen, on_coinbase))
        if got:
            prices["coinbase-ws"] = got[-1]
        add(Check("Harga Coinbase (websocket)", PASS if got else WARN,
                  f"{got[-1]:,.2f}" if got else "tersambung, tapi tanpa harga", critical=False))
    except Exception as exc:  # noqa: BLE001
        add(Check("Harga Coinbase (websocket)", WARN, ws_error(exc), critical=False))

    for name in ("coinbase", "kraken", "bitstamp"):
        url, params = rest_price_url(name, cfg.asset)
        try:
            resp = requests.get(url, params=params, timeout=8, headers={"User-Agent": "probbot-polybid/1.0"})
            resp.raise_for_status()
            value = parse_rest_price(name, resp.json())
            if value:
                prices[name] = value
            add(Check(f"Harga {name} (REST)", PASS if value else WARN, f"{value:,.2f}" if value else "tanpa harga",
                      critical=False))
        except (requests.RequestException, ValueError) as exc:
            add(Check(f"Harga {name} (REST)", WARN, describe_error(exc) if isinstance(exc, requests.RequestException)
                      else "jawaban tidak terbaca", critical=False))
    if prices:
        spread = max(prices.values()) - min(prices.values())
        add(Check("Sumber harga", PASS, f"{len(prices)} sumber, selisih terbesar ${spread:,.2f}"))
    else:
        add(Check("Sumber harga", FAIL, "tidak ada satu pun sumber harga yang menjawab"))

    point: list = []

    def on_chainlink(message) -> bool:
        value = chainlink_value(message, ASSETS[cfg.asset]["chainlink"])
        if chainlink_fresh(value, clock(), 30.0):
            point.append(value[1])
        return bool(point)

    try:
        asyncio.run(_collect(urls["rtds"], chainlink_subscription(ASSETS[cfg.asset]["chainlink"]), chainlink_wait,
                             on_chainlink, ping="PING"))
        add(Check("Stream Chainlink Polymarket", PASS if point else WARN,
                  f"{point[-1]:,.2f} (sumber resolusi)" if point
                  else "tanpa data; bot memakai harga bursa + kalibrasi", critical=False))
    except Exception as exc:  # noqa: BLE001
        add(Check("Stream Chainlink Polymarket", WARN, f"{ws_error(exc)}; bot memakai harga bursa", critical=False))

    try:
        rows = client.get_json(f"{DATA_URL}/trades", {"market": market["condition_id"], "limit": 20,
                                                      "takerOnly": "true"})
        rows = rows if isinstance(rows, list) else []
        fields_ok = all(isinstance(r, dict) and {"side", "price", "size", "asset"} <= set(r) for r in rows)
        add(Check("Transaksi (Data API)", PASS if fields_ok else WARN,
                  f"{len(rows)} transaksi terakhir pasar ini" + ("" if fields_ok else "; bentuk data berbeda"),
                  critical=False))
    except (requests.RequestException, UnexpectedResponse) as exc:
        add(Check("Transaksi (Data API)", WARN, describe_error(exc), critical=False))

    period = cfg.minutes * 60
    try:
        old = find_market(client, cfg.asset, cfg.minutes, start - 2 * period)
        raws = fetch_markets_by_id(client, [old["market_id"]]) if old else {}
        raw = raws.get(old["market_id"]) if old else None
        payout = parse_resolution(raw)[0] if raw else None
        ref = price_to_beat(raw) if raw else None
        if payout is None:
            add(Check("Hasil pasar sebelumnya", WARN, "belum ada hasil resmi; dicek lagi saat bot jalan",
                      critical=False))
        else:
            winner = "UP" if payout > 0.5 else "DOWN" if payout < 0.5 else "50-50"
            add(Check("Hasil pasar sebelumnya", PASS,
                      f"{wib(old['start_ts'])}-{wib(old['end_ts'])} WIB: {winner} menang (hasil resmi Gamma)"))
        add(Check("Patokan resmi (priceToBeat)", PASS if (old and old.get("ref")) or market.get("ref") or ref else WARN,
                  "ada di data Gamma" if (old and old.get("ref")) or market.get("ref") or ref
                  else "tidak ada; bot menaksir patokan dari harga di awal pasar", critical=False))
    except (requests.RequestException, UnexpectedResponse) as exc:
        add(Check("Hasil pasar sebelumnya", WARN, describe_error(exc), critical=False))
    return checks
