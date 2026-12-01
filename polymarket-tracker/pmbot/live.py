"""Live loop: Binance 1s spot + Polymarket orderbook -> strategy -> executor (paper by default)."""

from __future__ import annotations

import base64
import gzip
import http.client
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from pmtracker.api import ApiError, PolymarketAPI
from pmtracker.prices import BINANCE_KLINES, SYMBOLS
from pmtracker.store import Store

from .data import parse_market, slug_for
from .model import LeadModel, SpotSeries, State
from .ptb import PriceToBeat, mean_close
from .strategy import OrderPlan, RiskConfig, RiskManager, StrategyConfig, evaluate, plan_order

log = logging.getLogger("pmbot")
CLOB = "https://clob.polymarket.com"
HEADERS = {"User-Agent": "pmbot/0.1", "Accept": "application/json", "Accept-Encoding": "gzip"}

JOURNAL = """
CREATE TABLE IF NOT EXISTS bot_fills (
    id INTEGER PRIMARY KEY, mode TEXT, ts INTEGER, slug TEXT, side TEXT, shares REAL, cost REAL, fee REAL,
    limit_price REAL, p REAL, p_low REAL, z REAL, move_bps REAL, seconds_left REAL
);
CREATE TABLE IF NOT EXISTS bot_settlements (
    slug TEXT, mode TEXT, ts INTEGER, winner TEXT, cost REAL, payout REAL, pnl REAL, equity REAL,
    PRIMARY KEY (slug, mode)
);
CREATE TABLE IF NOT EXISTS bot_status (
    mode TEXT PRIMARY KEY, ts REAL, slug TEXT, seconds_left REAL, lead TEXT, move_bps REAL, p_low REAL,
    reason TEXT, equity REAL
);
CREATE TABLE IF NOT EXISTS bot_live (
    mode TEXT PRIMARY KEY, ts REAL, data TEXT
);
"""


def http_json(url: str, timeout: float = 10):
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as resp:
        body = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":  # ~4x less mobile data
            body = gzip.decompress(body)
        return json.loads(body)


class KeepAlive:
    """GET JSON over one reused HTTPS connection per host.

    The bot asks Binance for prices every second; a fresh TLS handshake each time
    costs several KB, more than the answer. Honours HTTPS_PROXY (CONNECT tunnel).
    """

    def __init__(self, timeout: float = 10):
        self.timeout = timeout
        self.conns: dict[str, http.client.HTTPSConnection] = {}
        self.ctx = ssl.create_default_context()

    def _connect(self, host: str, port: int) -> http.client.HTTPSConnection:
        proxy = urllib.request.getproxies().get("https")
        if proxy and not urllib.request.proxy_bypass(host):
            p = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
            conn = http.client.HTTPSConnection(p.hostname, p.port or 8080, timeout=self.timeout, context=self.ctx)
            headers = {}
            if p.username:
                cred = f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}"
                headers["Proxy-Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
            conn.set_tunnel(host, port, headers=headers)
            return conn
        return http.client.HTTPSConnection(host, port, timeout=self.timeout, context=self.ctx)

    def get(self, url: str):
        u = urllib.parse.urlsplit(url)
        path = u.path + ("?" + u.query if u.query else "")
        for attempt in (0, 1):  # a kept-alive connection may have been closed by the server
            conn = self.conns.get(u.netloc)
            if conn is None:
                conn = self.conns[u.netloc] = self._connect(u.hostname, u.port or 443)
            try:
                conn.request("GET", path, headers=HEADERS)
                resp = conn.getresponse()
                body = resp.read()
            except (http.client.HTTPException, OSError):
                conn.close()
                self.conns.pop(u.netloc, None)
                if attempt:
                    raise
                continue
            if resp.status >= 400:
                raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers, None)
            if resp.getheader("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return json.loads(body)
        raise OSError(f"{url}: no response")  # pragma: no cover


def hhmmss(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M:%S")


class LiveSpot:
    """Rolling window of Binance 1-second klines (same data the model was trained on)."""

    def __init__(self, symbol: str, keep_sec: int = 1500, get=None):
        self.symbol, self.keep = symbol, keep_sec
        self.get = get or KeepAlive().get
        self.prices: dict[int, tuple[float, float]] = {}

    def refresh(self) -> None:
        # Fetch only the seconds we are missing (plus a few, since the newest second is still open).
        gap = int(time.time()) - self.newest
        limit = 1000 if len(self.prices) < 600 else min(1000, max(5, gap + 3))
        rows = self.get(f"{BINANCE_KLINES}?symbol={self.symbol}&interval=1s&limit={limit}")
        for r in rows:
            self.prices[int(r[0]) // 1000] = (float(r[1]), float(r[4]))
        newest = max(self.prices)
        for ts in [t for t in self.prices if t < newest - self.keep]:
            del self.prices[ts]

    @property
    def newest(self) -> int:
        return max(self.prices) if self.prices else 0


class Clob:
    def __init__(self, get=None):
        self.get = get or KeepAlive().get

    def asks(self, token_id: str) -> list[tuple[float, float]]:
        book = self.get(f"{CLOB}/book?token_id={token_id}")
        return [(float(a["price"]), float(a["size"])) for a in book.get("asks") or []]

    def top(self, token_id: str) -> tuple[float | None, float | None]:
        """(best bid, best ask) for one outcome token."""
        book = self.get(f"{CLOB}/book?token_id={token_id}")
        bids = [float(b["price"]) for b in book.get("bids") or []]
        asks = [float(a["price"]) for a in book.get("asks") or []]
        return (max(bids) if bids else None, min(asks) if asks else None)


class PaperExecutor:
    """Fills the plan exactly as planned against the book snapshot it was built from."""

    mode = "paper"

    def buy(self, token_id: str, plan: OrderPlan) -> OrderPlan | None:
        return plan


@dataclass
class OpenPosition:
    slug: str
    end: int
    shares: dict  # side -> shares
    cost: float = 0.0  # including fees


class LiveBot:
    def __init__(self, store: Store, model: LeadModel, strategy: StrategyConfig, risk: RiskConfig,
                 asset: str = "btc", window_min: int = 5, executor=None, api: PolymarketAPI | None = None,
                 spot: LiveSpot | None = None, clob: Clob | None = None, clock=time.time,
                 idle_refresh: float = 10, quotes_every: float = 0, ptb: PriceToBeat | None = None):
        self.store, self.model, self.strategy = store, model, strategy
        self.asset, self.window_min, self.window = asset, window_min, window_min * 60
        self.executor = executor or PaperExecutor()
        self.api = api or PolymarketAPI()
        self.spot = spot or LiveSpot(SYMBOLS[asset])
        self.clob = clob or Clob()
        self.clock = clock
        # Outside the trading window spot is refreshed every `idle_refresh` s; with quotes_every > 0
        # the bot also follows both order books and the price to beat for the live dashboard.
        self.idle_refresh, self.quotes_every = idle_refresh, quotes_every
        self.ptb = ptb or (PriceToBeat(self.api, self.spot.get, SYMBOLS[asset], asset, window_min)
                           if quotes_every else None)
        self.live: dict = {}
        self._quotes: dict = {}
        self._last_quotes = 0.0
        self._last_ptb = 0.0
        self._last_reason = ""
        self.risk = RiskManager(risk)
        self.markets: dict[int, dict] = {}
        self.positions: dict[str, OpenPosition] = {}
        self.spent: dict[str, float] = defaultdict(float)
        self.last_entry: dict[str, float] = {}
        self._last_status = 0.0
        self._last_skip = 0.0
        self._last_hb = 0.0
        self._last_spot = 0.0
        self._hb: dict = {}
        store.db.executescript(JOURNAL)
        self._restore()

    # -- state -----------------------------------------------------------------------
    def _restore(self) -> None:
        """Rebuild equity and unsettled positions from the journal after a restart."""
        mode = self.executor.mode
        for (pnl,) in self.store.db.execute("SELECT pnl FROM bot_settlements WHERE mode=? ORDER BY ts", (mode,)):
            self.risk.equity += pnl
        rows = self.store.db.execute(
            "SELECT f.slug, f.side, f.shares, f.cost + f.fee AS c FROM bot_fills f LEFT JOIN bot_settlements s "
            "ON s.slug=f.slug AND s.mode=f.mode WHERE f.mode=? AND s.slug IS NULL", (mode,)).fetchall()
        for r in rows:
            pos = self.positions.setdefault(r["slug"], OpenPosition(
                r["slug"], int(r["slug"].rsplit("-", 1)[1]) + self.window, defaultdict(float)))
            pos.shares[r["side"]] += r["shares"]
            pos.cost += r["c"]
            self.spent[r["slug"]] += r["c"]
            self.risk.opened(r["c"])

    def market(self, start: int) -> dict | None:
        if start not in self.markets:
            slug = slug_for(self.asset, self.window_min, start)
            try:
                raw = self.api.market_by_slug(slug)
            except ApiError as exc:
                log.warning("gamma %s: %s", slug, exc)
                return None
            if not raw:
                return None
            self.markets = {k: v for k, v in self.markets.items() if k >= start - 3 * self.window}
            self.markets[start] = parse_market(slug, self.asset, self.window, raw)
        return self.markets[start]

    # -- settlement ------------------------------------------------------------------
    def settle_due(self, now: float) -> None:
        for slug, pos in list(self.positions.items()):
            if now < pos.end + 20:
                continue
            try:
                raw = self.api.market_by_slug(slug)
            except ApiError as exc:
                log.warning("settle %s: %s", slug, exc)
                continue
            m = parse_market(slug, self.asset, self.window, raw) if raw else None
            if not m or not m["closed"]:
                continue  # not resolved yet, try again next tick
            payout = pos.shares.get(m["winner"], 0.0)
            pnl = payout - pos.cost
            self.risk.settled(now, pos.cost, pnl)
            with self.store.db:
                self.store.db.execute("INSERT OR REPLACE INTO bot_settlements VALUES (?,?,?,?,?,?,?,?)",
                                      (slug, self.executor.mode, int(now), m["winner"], pos.cost, payout, pnl,
                                       self.risk.equity))
            del self.positions[slug]
            log.info("SELESAI %s: pemenang %s, modal $%.2f, kembali $%.2f, PnL %+.2f, ekuitas $%.2f",
                     slug, m["winner"], pos.cost, payout, pnl, self.risk.equity)

    # -- main tick -------------------------------------------------------------------
    def tick(self) -> str:
        now = self.clock()
        self._hb = {"slug": None, "seconds_left": None, "lead": None, "move_bps": None, "p_low": None}
        reason = self._tick(now)
        self._last_reason = reason
        self.heartbeat(now, reason)
        return reason

    def heartbeat(self, now: float, reason: str) -> None:
        """Latest state for dashboards ('is the bot alive and what is it seeing?')."""
        if now - self._last_hb < 5 and reason not in ("beli",):
            return
        self._last_hb = now
        hb = self._hb
        with self.store.db:
            self.store.db.execute("INSERT OR REPLACE INTO bot_status VALUES (?,?,?,?,?,?,?,?,?)",
                                  (self.executor.mode, now, hb["slug"], hb["seconds_left"], hb["lead"],
                                   hb["move_bps"], hb["p_low"], reason, self.risk.equity))

    def _tick(self, now: float) -> str:
        start = int(now) // self.window * self.window
        end = start + self.window
        left = end - now
        cfg = self.strategy
        # Every second near the end of a window, every idle_refresh s otherwise (saves data on a phone).
        if left <= cfg.max_seconds_left + 5 or now - self._last_spot >= self.idle_refresh:
            self.spot.refresh()
            self._last_spot = now
        self.settle_due(now)
        if self.quotes_every:
            try:
                self._update_live(now, start, end)
            except Exception as exc:  # the live panel must never stop trading
                log.debug("live panel: %s", exc)
        self._hb.update(slug=slug_for(self.asset, self.window_min, start), seconds_left=left)
        if not cfg.min_seconds_left <= left <= cfg.max_seconds_left:
            return "menunggu jendela"
        if self.spot.newest < int(now) - 3:
            return "data spot basi"
        m = self.market(start)
        if not m or not m["up_token"]:
            return "pasar belum ditemukan"
        series = SpotSeries(self.spot.prices)
        ref, price, sigma = series.open_at(start), series.close_at(int(now) - 1), series.sigma(int(now) - 1)
        if ref is None or price is None or sigma is None:
            return "riwayat spot kurang"
        state = State(ref, price, sigma, left)
        signal, reason = evaluate(state, self.model, cfg)
        self._hb.update(lead=state.lead, move_bps=state.move_bps,
                        p_low=self.model.p_low(self.model.z(state), cfg.quantile) if state.lead else None)
        self._status(now, m["slug"], state, signal, reason)
        if signal is None:
            return reason
        if now - self.last_entry.get(m["slug"], -1e9) < cfg.cooldown_sec:
            return "cooldown"
        token = m["up_token"] if signal.side == "Up" else m["down_token"]
        plan, reason = plan_order(signal, self.clob.asks(token), self.risk.equity, self.spent[m["slug"]], cfg)
        if plan is None:
            if now - self._last_skip >= 10:
                self._last_skip = now
                log.info("%s sisa %2.0fs %s %+.1fbp p_low %.3f: lewati (%s)",
                         hhmmss(now), left, signal.side, state.move_bps, signal.p_low, reason)
            return reason
        ok, why = self.risk.can_trade(now, plan.cost + plan.fee)
        if not ok:
            log.info("%s risiko: %s", hhmmss(now), why)
            return why
        fill = self.executor.buy(token, plan)
        if fill is None:
            return "order tidak terisi"
        self._record(now, m, signal, fill)
        return "beli"

    def _update_live(self, now: float, start: int, end: int) -> None:
        """Snapshot for the dashboard's live panel: price to beat, BTC, deciding average, Up/Down prices."""
        left = end - now
        if now - self._last_ptb >= 30:
            self._last_ptb = now
            self.ptb.refresh(now)
        prices = self.spot.prices
        offset = self.ptb.offset()
        before = mean_close(prices, start - 60, start)
        spot_raw = prices[self.spot.newest][1] if prices else None
        settle_from = end - 60
        running = mean_close(prices, settle_from, min(int(now), end), min_points=1) if now >= settle_from else None
        adj = (lambda v: v + offset if v is not None and offset is not None else None)
        ptb_est, spot, run = adj(before), adj(spot_raw), adj(running)
        ref = run if run is not None else spot
        lead = None if ptb_est is None or ref is None else ("Up" if ref >= ptb_est else "Down")

        quotes_due = self.quotes_every if left <= self.strategy.max_seconds_left + 5 else max(self.quotes_every, 5)
        m = self.market(start)
        if m and m.get("up_token") and now - self._last_quotes >= quotes_due:
            self._last_quotes = now
            up, down = self.clob.top(m["up_token"]), self.clob.top(m["down_token"])
            self._quotes = {"slug": m["slug"], "up_bid": up[0], "up_ask": up[1], "down_bid": down[0], "down_ask": down[1]}
        quotes = self._quotes if self._quotes.get("slug") == slug_for(self.asset, self.window_min, start) else {}

        p_up = None
        series = SpotSeries(prices) if prices else None
        if series is not None:
            ref_open, last, sigma = series.open_at(start), series.close_at(int(now) - 1), series.sigma(int(now) - 1)
            if None not in (ref_open, last, sigma) and last != ref_open:
                state = State(ref_open, last, sigma, max(left, 0))
                p_lead = self.model.p(self.model.z(state))
                p_up = p_lead if state.lead == "Up" else 1 - p_lead
        prev = self.ptb.latest()
        self.live = {
            "ts": now, "slug": slug_for(self.asset, self.window_min, start), "start": start, "end": end,
            "seconds_left": round(left, 1), "price_to_beat": ptb_est, "offset": offset,
            "btc": spot, "btc_binance": spot_raw, "settle_average": run, "settle_from": settle_from,
            "diff": None if ref is None or ptb_est is None else ref - ptb_est,
            "lead": lead, "model_p_up": p_up, "reason": self._last_reason,
            "prev_start": prev[0] if prev else None, "prev_official": prev[1] if prev else None,
            "prev_estimate": prev[2] if prev else None, **{k: v for k, v in quotes.items() if k != "slug"},
        }
        with self.store.db:
            self.store.db.execute("INSERT OR REPLACE INTO bot_live VALUES (?,?,?)",
                                  (self.executor.mode, now, json.dumps(self.live)))

    def _record(self, now, m, signal, fill: OrderPlan) -> None:
        slug, total = m["slug"], fill.cost + fill.fee
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO bot_fills (mode, ts, slug, side, shares, cost, fee, limit_price, p, p_low, z, move_bps, "
                "seconds_left) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.executor.mode, int(now), slug, fill.side, fill.shares, fill.cost, fill.fee, fill.limit_price,
                 signal.p, signal.p_low, signal.z, signal.move_bps, signal.seconds_left))
        pos = self.positions.setdefault(slug, OpenPosition(slug, m["start"] + m["window"], defaultdict(float)))
        pos.shares[fill.side] += fill.shares
        pos.cost += total
        self.spent[slug] += total
        self.last_entry[slug] = now
        self.risk.opened(total)
        log.info("%s BELI %s %.1f share @ %.3f (rata %.3f) biaya $%.2f + fee $%.2f | sisa %.0fs, gerak %.1fbp, "
                 "p %.3f, p_low %.3f, edge %+.2f¢/share",
                 hhmmss(now), fill.side, fill.shares, fill.limit_price, fill.avg_price, fill.cost, fill.fee,
                 signal.seconds_left, signal.move_bps, signal.p, signal.p_low, fill.edge * 100)

    def _status(self, now, slug, state: State, signal, reason) -> None:
        if now - self._last_status < 15:
            return
        self._last_status = now
        z = self.model.z(state)
        p_low = self.model.p_low(z, self.strategy.quantile) if state.lead else 0.0
        log.info("%s %s sisa %3.0fs | %s %+.1fbp z=%.2f p_low=%.3f | %s | ekuitas $%.2f",
                 hhmmss(now), slug, state.seconds_left, state.lead or "-", state.move_bps, z, p_low,
                 "SINYAL" if signal else reason, self.risk.equity)

    def run(self, minutes: float | None = None, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        deadline = self.clock() + minutes * 60 if minutes else None
        log.info("Bot %s mulai: %s %dm, ekuitas $%.2f. Ctrl+C untuk berhenti.",
                 self.executor.mode, self.asset.upper(), self.window_min, self.risk.equity)
        while not stop.is_set() and (deadline is None or self.clock() < deadline or self.positions):
            started = time.monotonic()
            try:
                if deadline is not None and self.clock() >= deadline:
                    self.spot.refresh()
                    self.settle_due(self.clock())  # wind down: only settle what is open
                    self._hb = {"slug": None, "seconds_left": None, "lead": None, "move_bps": None, "p_low": None}
                    self.heartbeat(self.clock(), "menutup posisi terbuka")
                else:
                    self.tick()
            except Exception as exc:  # network hiccups must not kill the loop
                log.warning("tick gagal: %s", exc)
            stop.wait(max(0.0, 1.0 - (time.monotonic() - started)))
