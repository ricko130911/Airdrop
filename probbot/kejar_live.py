"""The live engine (Dua-Sisi or Kejar-Balik): real data in, virtual money only.

Everything it reads is public and needs no key or wallet:

* Gamma ``GET /events/slug/btc-updown-5m-{start}``: each market (tokens, times,
  rules, fee schedule, taker delay), its official reference price once Polymarket
  publishes it (``eventMetadata.priceToBeat``), and later its result;
* the CLOB market websocket: the live order book and every trade (``GET /book`` and
  the Data API ``/trades`` stand in while it is down);
* BTC's price: Polymarket's Chainlink stream (the settlement source), Coinbase,
  Kraken and Bitstamp over websockets, and the same three over REST.

It never places, signs or sends an order.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import time
import traceback
from pathlib import Path
from typing import Callable

import requests

from .files import AlreadyRunning, Log, RunLock, append_row, pid_matches, read_json, write_json
from .kejar import EPS, SET_TITLE, SIDE, STATE_VERSION, Engine, KejarConfig, KejarError, PriceHub
from .polybid import wib
from .polybid_live import (
    ASSETS, CLOB_WS, COINBASE_WS, RTDS_WS, Feed, _connect, _levels, chainlink_fresh, chainlink_subscription,
    chainlink_value, clob_events, coinbase_value, find_market, parse_rest_price, payout_up, price_to_beat,
    rest_price_url, slug_for, window_start,
)
from .polymarket import (
    DATA_URL, GAMMA_URL, Client, UnexpectedResponse, _number, describe_error, fetch_book, fetch_markets_by_id,
    http_status,
)

KRAKEN_WS = "wss://ws.kraken.com/v2"
BITSTAMP_WS = "wss://ws.bitstamp.net"
KRAKEN_SYMBOL = {"btc": "BTC/USD", "eth": "ETH/USD"}
HISTORY_COLUMNS = ["mulai_wib", "selesai_wib", "market_id", "pemenang", "sumber_hasil", "menyeberang", "beli",
                   "saham_up", "saham_down", "biaya", "fee", "terima", "pnl", "saldo", "patokan", "sumber_patokan"]
PAIR_HISTORY_COLUMNS = ["mulai_wib", "selesai_wib", "market_id", "pemenang", "sumber_hasil", "beli", "saham_up",
                        "saham_down", "pasangan", "tanpa_pasangan", "biaya_up", "biaya_down", "biaya", "fee",
                        "biaya_per_pasang", "terima", "pnl", "saldo"]
CHART_S = 300


def home_dir(base: Path) -> Path:
    return Path(base) / "kejar"


class Paths:
    def __init__(self, base: Path):
        self.dir = home_dir(base)
        self.config = self.dir / "config.json"
        self.state = self.dir / "state.json"
        self.live = self.dir / "live.json"
        self.log = self.dir / "kejar.log"
        self.lock = self.dir / "kejar.lock"
        self.problem = self.dir / "galat.json"
        self.service_log = self.dir / "layanan.log"
        self.token = self.dir / "web_token.txt"

    def history(self, tag: str) -> Path:
        return self.dir / f"riwayat_{tag}.csv"


def load_config(base: Path) -> KejarConfig:
    return KejarConfig.from_dict(read_json(Paths(base).config)).validate()


def save_config(base: Path, cfg: KejarConfig) -> None:
    from dataclasses import asdict

    write_json(Paths(base).config, asdict(cfg.validate()))


# --- websocket messages -------------------------------------------------------------------------

def kraken_value(message) -> float | None:
    """The last trade price in a Kraken v2 trade update (the snapshot of old trades
    on subscribing is skipped)."""
    for data in clob_events(message):
        if data.get("channel") == "trade" and data.get("type") == "update" and isinstance(data.get("data"), list):
            for trade in reversed(data["data"]):
                value = _number(trade.get("price")) if isinstance(trade, dict) else None
                if value and value > 0:
                    return value
    return None


def bitstamp_value(message) -> float | None:
    for data in clob_events(message):
        if data.get("event") == "trade" and isinstance(data.get("data"), dict):
            value = _number(data["data"].get("price"))
            if value and value > 0:
                return value
    return None


def apply_book_event(engine: Engine, event: dict, now: float) -> str:
    """Apply one CLOB market event to the books (and a trade to the resting bids).
    Returns its type."""
    kind = event.get("event_type") or ""
    if kind == "book":
        token = str(event.get("asset_id") or "")
        bids, asks = event.get("bids", event.get("buys")), event.get("asks", event.get("sells"))
        if token and isinstance(bids, list) and isinstance(asks, list):
            engine.book(token).replace(_levels(bids), _levels(asks), now, "ws")
            engine.on_book_change(token)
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
            if token and price is not None and size is not None and side in ("BUY", "SELL") and 0 < price < 1:
                book = engine.book(token)
                book.set_level(side, price, size, now)
                book.source = "ws"
                engine.on_book_change(token)
    elif kind == "last_trade_price":
        price, size = _number(event.get("price")), _number(event.get("size"))
        side = str(event.get("side") or "").upper()
        stamp = _number(event.get("timestamp"))
        if price is not None and 0 < price < 1 and size and side in ("BUY", "SELL"):
            engine.on_trade(str(event.get("asset_id") or ""), price, size, side, now,
                            key=event.get("transaction_hash") or None,
                            trade_ts=stamp / 1000 if stamp and stamp > 1e11 else stamp)
    elif kind == "tick_size_change":
        w = engine.window
        if w and str(event.get("asset_id")) in (w["up_token"], w["down_token"]):
            w["tick"] = _number(event.get("new_tick_size")) or w["tick"]
    return kind


# --- the runner ------------------------------------------------------------------------------------

class KejarRunner:
    """Runs the accounts (Dua-Sisi or Kejar-Balik) on live data until ``stop`` is set."""

    def __init__(self, base: Path, cfg: KejarConfig | None = None, clock: Callable[[], float] = time.time,
                 echo: Callable[[str], None] | None = None, chainlink: bool = True, urls: dict | None = None,
                 exchanges_ws: bool = True):
        self.base = Path(base)
        self.paths = Paths(self.base)
        self.paths.dir.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.log = Log(self.paths.log, echo)
        state = read_json(self.paths.state)
        if state is not None and state.get("version") != STATE_VERSION:
            raise KejarError("State tersimpan dari versi lain. Mulai baru: probbot kejar reset")
        cfg = KejarConfig.from_dict(state["config"]) if state else (cfg or load_config(self.base))
        self.cfg = cfg.validate()
        self.engine = Engine(self.cfg, state, now=clock(), log=self.log, on_settled=self.record)
        self.hub = PriceHub(chainlink_age=self.cfg.stale_s)
        self.urls = {"clob": CLOB_WS, "rtds": RTDS_WS, "coinbase": COINBASE_WS, "kraken": KRAKEN_WS,
                     "bitstamp": BITSTAMP_WS, **(urls or {})}
        self.use_chainlink, self.use_exchange_ws = chainlink, exchanges_ws
        self.feeds = {
            "chainlink": Feed("Chainlink", self.cfg.stale_s),
            "coinbase-ws": Feed("coinbase-ws", self.cfg.stale_s),
            "kraken-ws": Feed("kraken-ws", 15.0),
            "bitstamp-ws": Feed("bitstamp-ws", 30.0),
            "coinbase": Feed("coinbase", 10.0),
            "kraken": Feed("kraken", 10.0),
            "bitstamp": Feed("bitstamp", 10.0),
            "clob": Feed("CLOB ws", 15.0),
            "gamma": Feed("Gamma", self.cfg.minutes * 60 + 120.0),
        }
        self.markets: dict[int, dict] = {}
        self.market_error: str | None = None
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
        if self._errors.get(where) != text:  # each new problem once, not every retry
            self._errors[where] = text
            self.log(f"[galat] {where}: {text}")

    def clear_error(self, where: str) -> None:
        if self._errors.pop(where, None):
            self.log(f"[info] {where} pulih")

    def price_seen(self, name: str, price: float | None) -> None:
        now = self.clock()
        if price is not None and price > 0:
            self.feeds[name].seen(now, price)
            self.hub.update(name, price, now)

    def wanted_tokens(self) -> tuple[str, ...]:
        """The books to follow: this market, and the next one in the last 30 seconds so
        that its book is there the moment it opens."""
        w = self.engine.window
        if not w:
            return ()
        tokens = [w["up_token"], w["down_token"]]
        now = self.clock()
        nxt = self.markets.get(int(w["start_ts"]) + self.cfg.minutes * 60)
        if nxt and w["end_ts"] - now <= 30:
            tokens += [nxt["up_token"], nxt["down_token"]]
        return tuple(dict.fromkeys(tokens))

    # -- tasks --

    async def run(self, stop: asyncio.Event) -> None:
        self.stop = stop
        tags = ", ".join(f"{a.cfg.tag} {a.cfg.strategy}" for a in self.engine.accounts)
        self.log(f"[info] {self.cfg.set_name} jalan (PID {os.getpid()}) · {self.cfg.asset.upper()} "
                 f"{self.cfg.minutes}m · {tags} · uang virtual")
        loops = [self.loop_markets, self.loop_strategy, self.loop_settle, self.loop_rest_prices, self.loop_coinbase_ws,
                 self.loop_clob, self.loop_book_rest, self.loop_trades_rest, self.loop_write]
        if self.use_exchange_ws:
            loops += [self.loop_kraken_ws, self.loop_bitstamp_ws]
        if self.use_chainlink:
            loops.append(self.loop_chainlink)
        tasks = [asyncio.create_task(self.supervise(loop)) for loop in loops]
        await stop.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.save()
        self.log(f"[info] {self.cfg.set_name} berhenti")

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
        w = self.engine.window
        if (not w or w["start_ts"] != start) and now >= self._next_lookup:
            market = self.markets.get(start)
            if market is None:
                try:
                    market = await asyncio.to_thread(find_market, client, self.cfg.asset, self.cfg.minutes, start)
                    self.feeds["gamma"].seen(self.clock())
                except (requests.RequestException, UnexpectedResponse) as exc:
                    self.feeds["gamma"].fail(describe_error(exc))
                    self._next_lookup = now + 3
                    raise
            if market is None:
                self.market_error = f"pasar {slug_for(self.cfg.asset, self.cfg.minutes, start)} belum ditemukan"
                self._next_lookup = now + 3
                return
            self.market_error = None
            self.markets = {k: v for k, v in self.markets.items() if k >= start - period}
            self.markets[start] = market
            self.engine.set_market(market, self.clock())
        w = self.engine.window
        if not w:
            return
        if w["ref_source"] != "resmi" and now >= w["start_ts"] and now - self._ref_polled >= 2:
            self._ref_polled = now
            event = await asyncio.to_thread(self._fetch_event, client, w)
            ref = price_to_beat(event, *((event or {}).get("markets") or []))
            if ref:
                self.engine.set_official_ref(ref, self.clock())
        if start + period not in self.markets and now - start > 5:  # the next market, ready before it opens
            try:
                nxt = await asyncio.to_thread(find_market, client, self.cfg.asset, self.cfg.minutes, start + period)
                if nxt:
                    self.markets[start + period] = nxt
            except (requests.RequestException, UnexpectedResponse) as exc:
                self.note_error("pasar berikut", exc)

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
            self.hub.learn(now)
            price, source, fresh = self.hub.composite(now)
            self.engine.ws_ok = self.feeds["clob"].fresh(now)
            self.engine.tick(now, price, source, fresh)
        await self.guarded("strategi", step, 0.2)

    async def loop_settle(self) -> None:
        client = Client(pause=0.0, retries=1, timeout=10.0)
        await self.guarded("hasil", lambda: self.step_settle(client), 5.0)

    async def step_settle(self, client: Client) -> None:
        now = self.clock()
        for u in self.engine.expired(now):
            self.engine.settle(u["market_id"], None, now, expired=True)
        due = [u for u in self.engine.due_for_result(now) if now >= u["end_ts"] + 10]
        if not due or now - self._last_settle < 10:
            return
        self._last_settle = now
        raws = await asyncio.to_thread(fetch_markets_by_id, client, [u["market_id"] for u in due])
        self.feeds["gamma"].seen(self.clock())
        for u in due:
            raw = raws.get(u["market_id"])
            payout = payout_up(raw) if raw else None
            if payout is not None:
                self.engine.settle(u["market_id"], payout, self.clock())

    def record(self, tag: str, r: dict) -> None:
        """One settled round, appended to that account's CSV."""
        if "cost_up" in r:
            return self.record_pair(tag, r)
        try:
            append_row(self.paths.history(tag), HISTORY_COLUMNS, {
                "mulai_wib": wib(r["start"], "%Y-%m-%d %H:%M"), "selesai_wib": wib(r["end"], "%H:%M"),
                "market_id": r["market_id"], "pemenang": r.get("winner") or "", "sumber_hasil": r.get("win_src") or "",
                "menyeberang": r["crosses"], "beli": len(r["buys"]), "saham_up": round(r["up_sh"], 4),
                "saham_down": round(r["dn_sh"], 4), "biaya": round(r["spent"], 4), "fee": round(r["fees"], 4),
                "terima": round(r["payout"], 4), "pnl": round(r["pnl"], 4), "saldo": round(r["cash_after"], 4),
                "patokan": r.get("ptb"), "sumber_patokan": r.get("ptb_src") or "",
            })
        except OSError as exc:
            self.note_error("riwayat", exc)

    def record_pair(self, tag: str, r: dict) -> None:
        pairs = min(r["up_sh"], r["dn_sh"])
        balanced = abs(r["up_sh"] - r["dn_sh"]) <= EPS
        try:
            append_row(self.paths.history(tag), PAIR_HISTORY_COLUMNS, {
                "mulai_wib": wib(r["start"], "%Y-%m-%d %H:%M"), "selesai_wib": wib(r["end"], "%H:%M"),
                "market_id": r["market_id"], "pemenang": r.get("winner") or "", "sumber_hasil": r.get("win_src") or "",
                "beli": len(r["buys"]), "saham_up": round(r["up_sh"], 4), "saham_down": round(r["dn_sh"], 4),
                "pasangan": round(pairs, 4), "tanpa_pasangan": round(abs(r["up_sh"] - r["dn_sh"]), 4),
                "biaya_up": round(r["cost_up"], 4), "biaya_down": round(r["cost_dn"], 4),
                "biaya": round(r["spent"], 4), "fee": round(r["fees"], 4),
                "biaya_per_pasang": round(r["spent"] / pairs, 4) if balanced and pairs > EPS else "",
                "terima": round(r["payout"], 4), "pnl": round(r["pnl"], 4), "saldo": round(r["cash_after"], 4),
            })
        except OSError as exc:
            self.note_error("riwayat", exc)

    async def loop_rest_prices(self) -> None:
        sessions = {name: requests.Session() for name in ("coinbase", "kraken", "bitstamp")}

        def fetch(name: str) -> float | None:
            url, params = rest_price_url(name, self.cfg.asset)
            resp = sessions[name].get(url, params=params, timeout=4, headers={"User-Agent": "probbot-kejar/1.0"})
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
                    self.price_seen(name, price)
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

    async def _price_session(self, ws, name: str, first, parse: Callable, silent_s: float = 60.0,
                             ping: tuple[str, float] | None = None) -> None:
        for message in (first if isinstance(first, list) else [first]):
            await ws.send(message if isinstance(message, str) else json.dumps(message))
        feed = self.feeds[name]
        opened = last_ping = self.clock()
        while not self.stopping:
            message = await self.recv(ws)
            now = self.clock()
            if ping and now - last_ping >= ping[1]:
                await ws.send(ping[0])
                last_ping = now
            value = parse(message) if message is not None else None
            if value:
                self.price_seen(name, value)
                self.clear_error(feed.label)
            elif now - max(feed.last, opened) > silent_s:
                return  # silent too long: reconnect

    async def loop_coinbase_ws(self) -> None:
        sub = {"type": "subscribe", "product_ids": [ASSETS[self.cfg.asset]["coinbase"]], "channels": ["ticker"]}
        await self.ws_forever("coinbase-ws", self.urls["coinbase"],
                              lambda ws: self._price_session(ws, "coinbase-ws", sub, coinbase_value))

    async def loop_kraken_ws(self) -> None:
        sub = {"method": "subscribe", "params": {"channel": "trade", "symbol": [KRAKEN_SYMBOL[self.cfg.asset]]}}
        await self.ws_forever("kraken-ws", self.urls["kraken"],
                              lambda ws: self._price_session(ws, "kraken-ws", sub, kraken_value, silent_s=90.0,
                                                             ping=('{"method":"ping"}', 30.0)), retry_max=60.0)

    async def loop_bitstamp_ws(self) -> None:
        sub = {"event": "bts:subscribe", "data": {"channel": f"live_trades_{ASSETS[self.cfg.asset]['bitstamp']}"}}
        await self.ws_forever("bitstamp-ws", self.urls["bitstamp"],
                              lambda ws: self._price_session(ws, "bitstamp-ws", sub, bitstamp_value, silent_s=120.0,
                                                             ping=('{"event":"bts:heartbeat"}', 20.0)),
                              retry_max=60.0)

    async def loop_chainlink(self) -> None:
        symbol = ASSETS[self.cfg.asset]["chainlink"]
        max_age = max(15.0, self.cfg.stale_s * 3)

        def parse(message):
            point = chainlink_value(message, symbol)
            return point[1] if chainlink_fresh(point, self.clock(), max_age) else None

        async def session(ws):
            await self._price_session(ws, "chainlink", chainlink_subscription(symbol), parse, silent_s=20.0,
                                      ping=("PING", 5.0))
            self.feeds["chainlink"].fail("tanpa data")
        await self.ws_forever("chainlink", self.urls["rtds"], session, retry_max=120.0)

    async def loop_clob(self) -> None:
        async def session(ws):
            tokens = self.wanted_tokens()
            while not tokens and not self.stopping:
                await self.sleep(0.5)
                tokens = self.wanted_tokens()
            await ws.send(json.dumps({"assets_ids": list(tokens), "type": "market", "custom_feature_enabled": True}))
            self.subscribed = tokens
            feed = self.feeds["clob"]
            opened = last_ping = self.clock()
            while not self.stopping:
                message = await self.recv(ws)
                now = self.clock()
                if now - last_ping >= 10:
                    await ws.send("PING")
                    last_ping = now
                if message is not None:
                    events = clob_events(message)
                    for event in events:
                        apply_book_event(self.engine, event, now)
                    if events or message in ("PONG", b"PONG"):
                        feed.seen(now)
                elif now - max(feed.last, opened) > 30:
                    return  # nothing, not even a PONG, for 30 s: reconnect
                if set(self.wanted_tokens()) - set(self.subscribed):
                    return  # a market to add: resubscribe (the books already held stay)
        await self.ws_forever("clob", self.urls["clob"], session)

    async def loop_book_rest(self) -> None:
        client = Client(pause=0.0, retries=0, timeout=5.0)

        async def step():
            w = self.engine.window
            if not w:
                return
            now = self.clock()
            ws_ok = self.feeds["clob"].fresh(now)
            for token in (w["up_token"], w["down_token"]):
                book = self.engine.book(token)
                if not book.updated or (not ws_ok and now - book.updated > 3):
                    parsed = await asyncio.to_thread(fetch_book, client, token)
                    book.replace(parsed["bids"], parsed["asks"], self.clock(), "rest")
                    self.engine.on_book_change(token)
        await self.guarded("order book REST", step, 1.0)

    async def loop_trades_rest(self) -> None:
        """While the CLOB websocket is down and a bid rests: the market's trades from the
        Data API (each trade is counted once, whichever way it came)."""
        client = Client(pause=0.0, retries=0, timeout=5.0)

        async def step():
            w = self.engine.window
            now = self.clock()
            if not w or not w.get("condition_id") or not self.engine.resting() or self.feeds["clob"].fresh(now):
                return
            rows = await asyncio.to_thread(client.get_json, f"{DATA_URL}/trades",
                                           {"market": w["condition_id"], "limit": 200, "takerOnly": "true"})
            for row in reversed(rows if isinstance(rows, list) else []):
                if not isinstance(row, dict):
                    continue
                price, size, stamp = _number(row.get("price")), _number(row.get("size")), _number(row.get("timestamp"))
                side = str(row.get("side") or "").upper()
                if price is not None and 0 < price < 1 and size and side in ("BUY", "SELL") and stamp:
                    self.engine.on_trade(str(row.get("asset") or ""), price, size, side, self.clock(),
                                         key=row.get("transactionHash") or None,
                                         trade_ts=stamp / 1000 if stamp > 1e11 else stamp)
        await self.guarded("transaksi REST", step, 2.0)

    async def loop_write(self) -> None:
        await self.guarded("simpan", self.save, 1.0)

    # -- files --

    def chart(self, now: float, basis: float) -> list:
        """The last minutes of our live price, one point per second (basis applied)."""
        samples = self.engine.tape.samples
        out, last = [], None
        first = int(now) - CHART_S + 1
        for sec in range(first - 30, int(now) + 1):
            last = samples.get(sec, last)
            if sec >= first and last is not None:
                out.append([sec, round(last + basis, 2)])
        return out

    def live_view(self) -> dict:
        now = self.clock()
        e = self.engine
        price, source, fresh = self.hub.composite(now)
        w, c, b = e.window, e.ctx, e.basis_now
        books = {}
        if w:
            for name, token in (("up", w["up_token"]), ("down", w["down_token"])):
                book = e.books.get(token)
                if book:
                    asks = sorted(book.asks.items())[:4]
                    bids = sorted(book.bids.items(), reverse=True)[:4]
                    books[name] = {"bid": book.best_bid(), "ask": book.best_ask(), "asks": asks, "bids": bids,
                                   "age": round(now - book.updated, 1) if book.updated else None,
                                   "source": book.source, "ok": e.book_ok(token, now)}
        market = None
        if w:
            market = {k: w.get(k) for k in ("market_id", "slug", "title", "start_ts", "end_ts", "min_size", "mode",
                                            "taker_delay_s", "ref", "ref_source", "est", "est_method")}
        signal_view = None
        if c:
            signal_view = {"px": c.px, "fresh": c.fresh, "ptb": c.ptb, "ptb_src": c.ptb_src, "left": c.left,
                           "twap": c.twap, "twap_n": c.twap_n, "proj": c.proj, "sigma": c.sigma, "mode": c.mode,
                           "margin": (c.px - c.ptb) if (c.px is not None and c.ptb is not None) else None}
        rate, exp = e.fee_terms()
        feeds = {k: f.view(now) for k, f in self.feeds.items()
                 if (k != "chainlink" or self.use_chainlink)
                 and (k not in ("kraken-ws", "bitstamp-ws") or self.use_exchange_ws)}
        for name, info in self.hub.view(now).items():
            if name in feeds:
                feeds[name]["off"] = info["off"]
        pair_quote = None
        if w and "up" in books and "down" in books:
            up, dn = books["up"], books["down"]
            ask_sum = up["ask"] + dn["ask"] if up["ask"] is not None and dn["ask"] is not None else None
            bid_sum = up["bid"] + dn["bid"] if up["bid"] is not None and dn["bid"] is not None else None
            fee = None
            if ask_sum is not None:
                from .fees import taker_fee_per_share

                fee = taker_fee_per_share(up["ask"], rate, exp) + taker_fee_per_share(dn["ask"], rate, exp)
            pair_quote = {"ask_sum": ask_sum, "bid_sum": bid_sum, "fee": fee,
                          "total": ask_sum + fee if ask_sum is not None else None}
        return {
            "version": 1, "pid": os.getpid(), "heartbeat": now, "started_at": self.started_at,
            "asset": self.cfg.asset, "minutes": self.cfg.minutes, "web_port": self.cfg.web_port,
            "strategy_set": self.cfg.strategy_set, "title": SET_TITLE.get(self.cfg.strategy_set, ""),
            "pair_quote": pair_quote,
            "price": {"value": price + b["basis"] if price is not None else None, "raw": price, "source": source,
                      "fresh": fresh},
            "basis": b, "market": market, "signal": signal_view, "books": books,
            "fee": {"rate": rate, "exp": exp, "latency": e.latency()},
            "chart": self.chart(now, b["basis"]),
            "accounts": [a.view(now) for a in e.accounts],
            "feeds": feeds, "events": e.state["events"][-15:], "market_error": self.market_error,
            "errors": dict(self._errors), "unsettled": len(e.state["unsettled"]),
        }

    def save(self) -> None:
        write_json(self.paths.state, self.engine.state)
        write_json(self.paths.live, self.live_view(), sync=False)


# --- entry points ---------------------------------------------------------------------------------

def serve(base: Path, chainlink: bool = True, echo: Callable[[str], None] | None = None,
          wait_on_error: float = 300.0, web: bool | None = None) -> int:
    """``probbot kejar jalan``: run until SIGTERM/SIGINT, with the web dashboard. A
    problem that stops it at the start is written to galat.json for the dashboards,
    then it waits so the service manager does not restart it in a tight loop."""
    p = Paths(base)
    log = Log(p.log, echo)
    server = None
    try:
        with RunLock(p.lock, "Mesin sudah berjalan di proses lain. Lihat: probbot kejar"):
            runner = KejarRunner(base, echo=echo, chainlink=chainlink)
            p.problem.unlink(missing_ok=True)
            if runner.cfg.web if web is None else web:
                from .kejar_web import start_server

                try:
                    server = start_server(base, runner.cfg.web_port)
                    log(f"[info] dashboard web di port {runner.cfg.web_port} (alamat: probbot kejar web)")
                except OSError as exc:
                    log(f"[galat] dashboard web tidak bisa dibuka di port {runner.cfg.web_port}: {exc}")
            asyncio.run(_main(runner))
        return 0
    except AlreadyRunning as exc:
        log(f"[galat] {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - written down for the dashboards, then a slow retry
        message = str(exc) if isinstance(exc, KejarError) else f"{type(exc).__name__}: {exc}"
        if not isinstance(exc, KejarError):
            log(traceback.format_exc())
        log(f"[galat] {message}")
        write_json(p.problem, {"ts": time.time(), "error": message})
        time.sleep(wait_on_error)
        return 1
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


async def _main(runner: KejarRunner) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    await runner.run(stop)


def reset(base: Path, stamp: str | None = None) -> Path | None:
    """Move the current run aside (kejar.lama-<time>), keeping its settings and the
    web token."""
    p = Paths(base)
    if not p.dir.exists():
        return None
    with RunLock(p.lock, "Mesin masih berjalan. Matikan dulu: probbot kejar off"):
        pass
    target = p.dir.with_name(f"kejar.lama-{stamp or time.strftime('%Y%m%d-%H%M%S')}")
    os.replace(p.dir, target)
    config = read_json(target / "config.json")
    if config:
        write_json(p.config, config)
    old_token = target / "web_token.txt"
    if old_token.exists():
        p.dir.mkdir(parents=True, exist_ok=True)
        p.token.write_text(old_token.read_text())
        os.chmod(p.token, 0o600)
    return target


def load_view(base: Path, now: float | None = None) -> dict:
    """What the dashboards show, read from the files the engine writes."""
    now = time.time() if now is None else now
    p = Paths(base)
    live = read_json(p.live) or {}
    alive = pid_matches(live.get("pid"), "probbot", "kejar", "jalan") if live.get("pid") else False
    problem = read_json(p.problem)
    if problem and float(problem.get("ts") or 0) < float(live.get("heartbeat") or 0):
        problem = None
    beat = live.get("heartbeat")
    return {"live": live, "alive": alive, "now": now, "problem": (problem or {}).get("error"),
            "stale": bool(alive and beat and now - float(beat) > 30), "has_state": p.state.exists()}


def side_name(side) -> str:
    return SIDE.get(side, "-") if side is not None else "-"


def check_kejar(cfg: KejarConfig, client: Client | None = None, urls: dict | None = None,
                on_check: Callable | None = None, clock: Callable[[], float] = time.time,
                listen: float = 8.0, chainlink_wait: float = 12.0, web_alive: bool | None = None) -> list:
    """``probbot kejar cek``: every source Kejar-Balik reads, called for real. The
    Polymarket and price checks are Polybid's (the same sources); then the fee
    schedule and taker delay it charges, the two extra exchange streams, and the
    dashboard port. Read-only."""
    from .check import FAIL, PASS, WARN, Check
    from .polybid import PolybidConfig
    from .polybid_live import _collect, check_live

    urls = {"kraken": KRAKEN_WS, "bitstamp": BITSTAMP_WS, **(urls or {})}
    client = client or Client(pause=0.0, retries=1, timeout=10.0)
    on_check = on_check or (lambda c: None)
    checks = check_live(PolybidConfig(asset=cfg.asset, minutes=cfg.minutes), client=client, urls=urls,
                        on_check=on_check, clock=clock, listen=listen, chainlink_wait=chainlink_wait)

    def add(check):
        checks.append(check)
        on_check(check)

    if not checks or checks[0].state == FAIL:
        return checks
    try:
        market = find_market(client, cfg.asset, cfg.minutes, window_start(clock(), cfg.minutes))
    except (requests.RequestException, UnexpectedResponse) as exc:
        add(Check("Fee & jeda taker", WARN, describe_error(exc), critical=False))
        market = None
    if market:
        if market.get("fees_enabled") == 0:
            fee_text, state = "fee dimatikan di pasar ini (0)", PASS
        elif market.get("fee_rate") is not None:
            fee_text = f"rate {market['fee_rate']:g} · eksponen {market.get('fee_exp') or 1:g} (dari feeSchedule pasar)"
            state = PASS
        else:
            fee_text = f"feeSchedule tidak ada; pakai cadangan rate {cfg.fallback_fee_rate:g} eksp {cfg.fallback_fee_exp:g}"
            state = WARN
        delay = market.get("taker_delay_s") or 0.0
        add(Check("Fee & jeda taker (Gamma)", state, f"{fee_text} · jeda taker {delay:g} dtk + latensi "
                  f"{cfg.latency_s:g} dtk", critical=False))

    for name, label, sub, parse in (
            ("kraken", "Harga Kraken (websocket)",
             {"method": "subscribe", "params": {"channel": "trade", "symbol": [KRAKEN_SYMBOL[cfg.asset]]}},
             kraken_value),
            ("bitstamp", "Harga Bitstamp (websocket)",
             {"event": "bts:subscribe", "data": {"channel": f"live_trades_{ASSETS[cfg.asset]['bitstamp']}"}},
             bitstamp_value)):
        got: list[float] = []

        def on_message(message, parse=parse, got=got) -> bool:
            value = parse(message)
            if value:
                got.append(value)
            return bool(got)

        try:
            asyncio.run(_collect(urls[name], json.dumps(sub), listen, on_message))
            add(Check(label, PASS if got else WARN,
                      f"{got[-1]:,.2f}" if got else f"tersambung, tanpa transaksi dalam {listen:g} detik (tidak wajib)",
                      critical=False))
        except Exception as exc:  # noqa: BLE001 - reported as a warning: this stream is optional
            add(Check(label, WARN, f"{type(exc).__name__}: {str(exc)[:80]} (tidak wajib)", critical=False))

    from .kejar_web import port_free

    if web_alive:
        add(Check(f"Dashboard web (port {cfg.web_port})", PASS, "sedang melayani (mesin menyala)", critical=False))
    elif port_free(cfg.web_port):
        add(Check(f"Dashboard web (port {cfg.web_port})", PASS, "port bebas, siap dipakai", critical=False))
    else:
        add(Check(f"Dashboard web (port {cfg.web_port})", WARN,
                  "port dipakai program lain; ganti: probbot kejar on --port 8090", critical=False))
    return checks
