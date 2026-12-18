"""Read-only client for Polymarket's public data APIs: no keys, no orders.

Follows the official TypeScript SDK (github.com/Polymarket/ts-sdk:
``@polymarket/client`` 0.24 and ``@polymarket/bindings`` 0.22, December 2026):

* markets: Gamma ``GET /markets/keyset`` with snake_case filters, paged by
  ``after_cursor`` until ``next_cursor`` is gone. The legacy offset endpoint
  ``GET /markets`` is the fallback.
* price history: Data API ``GET /v2/prices-history`` with ``token_id``,
  ``start``/``end`` in epoch seconds (at most 15 days per request) and
  ``bucket_seconds`` (60..86,400), paged by ``cursor``. Without a bucket the
  server picks a coarse resolution (12 hours on a 3-day window), so hourly
  buckets are asked for first. Each point covers an observation window of
  ``resolution_seconds``; it is placed at the end of that window, the first
  moment its price was certainly known, so a backtest never sees it early.
  The CLOB ``GET /prices-history`` answers 410 "retired" since 2026 and is only
  tried if the Data API itself fails.
* fees: each market's ``feesEnabled`` and ``feeSchedule {rate, exponent}``.
* live simulation: open markets from the same keyset list with ``closed=false``,
  live order books from CLOB ``GET /book?token_id=`` (levels as decimal strings),
  and results from the keyset list with ``id`` filters and ``closed=any``, or
  ``GET /markets/{id}``.

The development machine could not reach polymarket.com, so ``probbot cek`` calls
every endpoint for real on the server and says which ones answer.
"""
from __future__ import annotations

import csv
import json
import math
import re
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urlparse

import pandas as pd
import requests

from .fees import official_schedule

GAMMA_URL = "https://gamma-api.polymarket.com"
DATA_URL = "https://data-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"
RETRYABLE = {429, 500, 502, 503, 504}
GONE = {404, 405, 410}  # the endpoint itself is missing
PAGE_SIZE = 100
HISTORY_LIMIT = 10_000  # data API page size (default and maximum)
HISTORY_WINDOW = 14 * 86_400  # data API allows start..end of at most 15 days
HISTORY_BUCKET = 3_600  # hourly points; the SDK allows 60..86,400 seconds
LOOKBACK_DAYS = 10  # price history kept per market: the days before its scheduled end
DATA_FORMAT = "2"  # prices.csv t = end of the observation window (format 1: raw timestamp)
UNFINISHED_UMA = {"disputed", "proposed", "requested"}  # UMA states before a final answer
MARKET_FIELDS = [
    "market_id", "event_id", "question", "category", "yes_label", "token_id",
    "start_ts", "end_ts", "close_ts", "outcome", "volume",
    "version", "fees_enabled", "fee_rate", "fee_exponent",
]
Log = Callable[[str], None]


class UnexpectedResponse(ValueError):
    """The server answered 200 with a body shaped unlike the documented one."""


class Client:
    """Small JSON GET helper with polite pacing and retries."""

    def __init__(self, pause: float = 0.25, retries: int = 4, timeout: float = 20.0,
                 session: requests.Session | None = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "probbot-research/0.2")
        self.pause, self.retries, self.timeout = pause, retries, timeout

    def get_json(self, url: str, params: dict | None = None):
        for attempt in range(self.retries + 1):
            last = attempt == self.retries
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException:
                if last:
                    raise
            else:
                if resp.ok:
                    time.sleep(self.pause)
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise UnexpectedResponse(f"{url}: jawaban bukan JSON") from exc
                if resp.status_code not in RETRYABLE or last:
                    resp.raise_for_status()
            time.sleep(min(30.0, 2.0 ** attempt))
        raise RuntimeError("unreachable")


def http_status(exc: BaseException) -> int | None:
    return getattr(getattr(exc, "response", None), "status_code", None)


STATUS_HINTS = {
    400: "permintaan ditolak",
    403: "akses ditolak server",
    404: "alamat tidak ada",
    410: "sudah dipensiunkan",
    429: "terlalu banyak permintaan",
}


def _host(exc: BaseException) -> str:
    url = getattr(getattr(exc, "request", None), "url", None) or ""
    return urlparse(url).hostname or "server Polymarket"


def _body_message(body: str) -> str:
    """The message of a JSON error body ({"error": ...}), else the body's start."""
    try:
        data = json.loads(body)
    except ValueError:
        return body[:120]
    if isinstance(data, dict):
        for key in ("error", "message", "detail"):
            if isinstance(data.get(key), str) and data[key].strip():
                return data[key].strip()[:120]
    return body[:120]


def describe_error(exc: BaseException) -> str:
    """Short Indonesian description of a failed request that keeps the technical cause."""
    status = http_status(exc)
    if status is not None:
        hint = STATUS_HINTS.get(status) or ("server sedang bermasalah" if status >= 500 else "")
        body = (getattr(exc.response, "text", "") or "").strip()
        text = f"HTTP {status}" + (f" ({hint})" if hint else "")
        return text + (f": {_body_message(body)}" if body and not body.startswith("<") else "")  # no HTML
    host = _host(exc)
    found = re.search(r"Caused by (\w+)", str(exc))
    cause = found.group(1) if found else type(exc).__name__
    if isinstance(exc, requests.exceptions.SSLError):
        return f"koneksi aman (SSL) ke {host} gagal ({cause}); cek jam VPS: date"
    if isinstance(exc, requests.exceptions.Timeout):
        return f"{host} tidak menjawab tepat waktu ({cause}); coba lagi nanti"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return f"tidak bisa terhubung ke {host} ({cause}); cek internet/DNS VPS"
    return f"{type(exc).__name__}: {str(exc)[:120]}"


def _as_list(value) -> list:
    """Gamma returns some list fields as JSON-encoded strings."""
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    return list(value) if isinstance(value, (list, tuple)) else []


def _ts(value) -> int | None:
    if value is None or value == "":
        return None
    ts = pd.to_datetime(value, utc=True, errors="coerce")
    return None if pd.isna(ts) else int(ts.timestamp())


def _number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _flag(value) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return int(value.strip().lower() == "true")
    return None


def _fee_schedule(raw: dict) -> tuple[float, float] | None:
    """A market's official taker-fee schedule (rate, exponent), or None."""
    schedule_raw = raw.get("feeSchedule")
    if isinstance(schedule_raw, dict):
        return official_schedule(schedule_raw.get("rate"), schedule_raw.get("exponent"))
    return official_schedule(raw.get("feeRate"), raw.get("feeExponent"))  # legacy, superseded by feeSchedule


def parse_market(raw: dict) -> tuple[dict | None, str]:
    """Normalise one Gamma market. Returns (record, "ok") or (None, skip_reason).

    As in the official SDK, the first outcome plays the role of "YES": ``outcome``
    is 1 when it won and ``token_id`` is its asset id (the CLOB token, or the
    position id of a v2 market).
    """
    outcomes, prices = _as_list(raw.get("outcomes")), _as_list(raw.get("outcomePrices"))
    if not len(outcomes) == len(prices) == 2:
        return None, "bukan_biner"
    tokens = _as_list(raw.get("clobTokenIds"))
    if len(tokens) != 2:
        tokens = _as_list(raw.get("positionIds"))
    if len(tokens) != 2 or not all(str(t).strip() for t in tokens):
        return None, "tanpa_token"
    uma = str(raw.get("umaResolutionStatus") or "").strip().lower()
    v2_status = str(raw.get("resolutionStatus") or "").strip().lower()
    if uma in UNFINISHED_UMA or (v2_status and v2_status != "resolved"):
        return None, "resolusi_belum_final"
    try:
        final = [float(x) for x in prices]
    except (TypeError, ValueError):
        return None, "harga_akhir_tidak_valid"
    if final[0] >= 0.99 and final[1] <= 0.01:
        outcome = 1
    elif final[1] >= 0.99 and final[0] <= 0.01:
        outcome = 0
    else:
        return None, "belum_resolve_atau_50_50"
    end_ts = _ts(raw.get("endDate") or raw.get("endDateIso"))
    if end_ts is None:
        return None, "tanpa_end_date"
    market_id = str(raw.get("id") or raw.get("conditionId") or "")
    if not market_id:
        return None, "tanpa_id"
    events = raw.get("events") or []
    event = events[0] if events and isinstance(events[0], dict) else {}
    volume = _number(raw.get("volumeNum"))
    if volume is None:
        volume = _number(raw.get("volume")) or 0.0
    schedule = _fee_schedule(raw)
    return {
        "market_id": market_id,
        "event_id": str(event.get("id") or market_id),
        "question": str(raw.get("question") or ""),
        "category": str(raw.get("category") or event.get("category") or "").strip().lower(),
        "yes_label": str(outcomes[0]),
        "token_id": str(tokens[0]).strip(),
        "start_ts": _ts(raw.get("startDate")),
        "end_ts": end_ts,
        # Without a recorded close time, assume it closed at the scheduled end.
        "close_ts": _ts(raw.get("closedTime")) or end_ts,
        "outcome": outcome,
        "volume": volume,
        "version": str(raw.get("version") or ""),
        "fees_enabled": _flag(raw.get("feesEnabled")),
        "fee_rate": schedule[0] if schedule else None,
        "fee_exponent": schedule[1] if schedule else None,
    }, "ok"


def parse_price_points(payload) -> list[tuple[int, float, int | None]]:
    """(epoch seconds, price, resolution seconds) from either price-history shape.

    Data API: ``{"data": [{"timestamp", "price", "resolution_seconds"}], "pagination"}``
    with the price as a decimal string; legacy CLOB: ``{"history": [{"t", "p"}]}``,
    which has no resolution (None).
    """
    if isinstance(payload, dict):
        rows = payload.get("history")
        if rows is None:
            rows = payload.get("data")
    else:
        rows = payload
    out = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict):
            continue
        t, p = _number(item.get("t", item.get("timestamp"))), _number(item.get("p", item.get("price")))
        if t is None or p is None or not 0.0 <= p <= 1.0:
            continue
        t = int(t // 1000) if t > 100_000_000_000 else int(t)  # milliseconds, just in case
        res = _number(item.get("resolution_seconds"))
        out.append((t, p, int(res) if res is not None and res >= 0 else None))
    return sorted(out, key=lambda point: point[:2])


def parse_price_history(payload) -> list[tuple[int, float]]:
    """(moment the price was known, price): each point moved to the end of its
    observation window, so nothing is used before it existed."""
    known = {t + (res or 0): p for t, p, res in parse_price_points(payload)}
    return sorted(known.items())


# --- market listing ----------------------------------------------------------------


def _keyset_pages(client: Client, params: dict, max_pages: int) -> Iterator[list]:
    cursor, used = None, set()
    for _ in range(max_pages):
        query = dict(params, after_cursor=cursor) if cursor else params
        payload = client.get_json(f"{GAMMA_URL}/markets/keyset", query)
        if not isinstance(payload, dict) or not isinstance(payload.get("markets"), list):
            raise UnexpectedResponse("Gamma /markets/keyset: jawaban tanpa daftar 'markets'")
        yield payload["markets"]
        cursor = payload.get("next_cursor")
        if not cursor or cursor in used:  # a repeated cursor would loop forever
            return
        used.add(cursor)


def _offset_pages(client: Client, params: dict, max_pages: int) -> Iterator[list]:
    offset = 0
    for _ in range(max_pages):
        payload = client.get_json(f"{GAMMA_URL}/markets", dict(params, offset=offset))
        batch = payload.get("data", []) if isinstance(payload, dict) else payload
        if not isinstance(batch, list):
            raise UnexpectedResponse("Gamma /markets: jawaban bukan daftar")
        if not batch:
            return
        yield batch
        offset += len(batch)


def listing_variants(since: str, until: str, min_volume: float, page_size: int = PAGE_SIZE):
    """Ways to list closed markets, most complete first: (label, kind, params)."""
    base = {
        "closed": "true", "limit": page_size,
        "end_date_min": f"{since}T00:00:00Z", "end_date_max": f"{until}T23:59:59Z",
        "volume_num_min": min_volume, "order": "volumeNum", "ascending": "false",
    }
    unordered = {k: v for k, v in base.items() if k not in ("order", "ascending")}
    return [
        ("keyset v1+v2", "keyset", {**base, "version": ["v1", "v2"]}),
        ("keyset", "keyset", base),
        ("keyset tanpa urutan", "keyset", unordered),
        ("/markets lama", "offset", base),
    ]


def iter_closed_markets(client: Client, since: str, until: str, min_volume: float,
                        page_size: int = PAGE_SIZE, max_pages: int = 2000,
                        log: Log | None = None) -> Iterator[dict]:
    """Closed markets whose scheduled end falls in [since, until], biggest volume first.

    Tries the official keyset endpoint for both protocol versions, then simpler
    variants, then the legacy offset endpoint (see ``iter_variants``).
    """
    yield from iter_variants(client, listing_variants(since, until, min_volume, page_size), max_pages, log)


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))


def open_listing_variants(end_min_ts: float, end_max_ts: float, min_volume: float,
                          page_size: int = PAGE_SIZE):
    """Ways to list open markets that end in [end_min_ts, end_max_ts]: (label, kind, params)."""
    base = {
        "closed": "false", "limit": page_size,
        "end_date_min": _iso(end_min_ts), "end_date_max": _iso(end_max_ts),
        "volume_num_min": min_volume,
    }
    return [
        ("keyset v1+v2", "keyset", {**base, "version": ["v1", "v2"]}),
        ("keyset", "keyset", base),
        ("/markets lama", "offset", base),
    ]


def iter_open_markets(client: Client, end_min_ts: float, end_max_ts: float, min_volume: float,
                      page_size: int = PAGE_SIZE, max_pages: int = 10,
                      log: Log | None = None) -> Iterator[dict]:
    """Open markets whose scheduled end falls in [end_min_ts, end_max_ts] (epoch seconds).

    The SDK's market list defaults to open markets; ``closed=false`` says so
    explicitly. A quiet window is often empty, so every variant may be asked.
    """
    variants = open_listing_variants(end_min_ts, end_max_ts, min_volume, page_size)
    yield from iter_variants(client, variants, max_pages, log)


def iter_variants(client: Client, variants, max_pages: int, log: Log | None = None) -> Iterator[dict]:
    """Markets from the first listing variant that delivers.

    A variant that errors or comes back empty on its first page hands over to the
    next; once one has delivered a page it is used to the end, so sources are never
    mixed. Raises the last error when every variant was refused.
    """
    log = log or (lambda msg: None)
    errors: list[Exception] = []
    for label, kind, params in variants:
        pages = (_keyset_pages if kind == "keyset" else _offset_pages)(client, params, max_pages)
        try:
            first = next(pages, [])
        except (requests.HTTPError, UnexpectedResponse) as exc:
            errors.append(exc)
            log(f"  Gamma {label}: {describe_error(exc)}; coba cara berikutnya")
            continue
        if not first:
            log(f"  Gamma {label}: kosong; coba cara berikutnya")
            continue
        log(f"Daftar pasar: Gamma {label}")
        seen: set[str] = set()
        for batch in _chain(first, pages):
            fresh = [m for m in batch if isinstance(m, dict) and str(m.get("id")) not in seen]
            if not fresh:  # only repeats: the server ignored the paging
                return
            for market in fresh:
                seen.add(str(market.get("id")))
                yield market
        return
    if len(errors) == len(variants):
        raise errors[-1]


def _chain(first: list, rest: Iterator[list]) -> Iterator[list]:
    yield first
    yield from rest


# --- price history -------------------------------------------------------------------


def _data_api_window(client: Client, token_id: str, lo: int, hi: int,
                     bucket: int | None) -> list[tuple[int, float, int | None]]:
    """Every point of one window (at most 15 days), following the cursor."""
    points: list[tuple[int, float, int | None]] = []
    cursor, used = None, set()
    for _ in range(100):  # 100 pages x 10,000 points is far beyond a 14-day window
        params = {"token_id": token_id, "start": lo, "end": hi, "limit": HISTORY_LIMIT}
        if bucket:
            params["bucket_seconds"] = bucket
        if cursor:
            params["cursor"] = cursor
        payload = client.get_json(f"{DATA_URL}/v2/prices-history", params)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise UnexpectedResponse("data-api /v2/prices-history: jawaban tanpa daftar 'data'")
        points += parse_price_points(payload)
        page = payload.get("pagination") or {}
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor or cursor in used:
            break
        used.add(cursor)
    return points


def data_api_history(client: Client, token_id: str, start_ts: int, end_ts: int,
                     bucket_seconds: int | None = HISTORY_BUCKET) -> tuple[list[tuple[int, float]], int | None]:
    """Official Data API price history, in windows of at most 14 days.

    Asks for ``bucket_seconds`` points first. Where the server has no such
    resolution for a window (empty series) or refuses the bucket (HTTP 400), it
    asks again and lets the server choose. Points are placed at the end of their
    observation window. Returns (history, coarsest resolution in seconds), the
    resolution being None when there are no points.
    """
    known: dict[int, float] = {}
    coarsest = 0
    lo = max(1, int(start_ts))
    while lo <= end_ts:
        hi = min(int(end_ts), lo + HISTORY_WINDOW)
        window, bucket = [], bucket_seconds
        if bucket:
            try:
                window = _data_api_window(client, token_id, lo, hi, bucket)
            except requests.HTTPError as exc:
                if http_status(exc) != 400:
                    raise
        if not window:
            window, bucket = _data_api_window(client, token_id, lo, hi, None), None
        for t, p, res in window:
            if start_ts <= t <= end_ts:
                width = res if res is not None else (bucket or 0)
                known[t + width] = p
                coarsest = max(coarsest, width)
        lo = hi + 1
    return sorted(known.items()), (coarsest if known else None)


def clob_history(client: Client, token_id: str, start_ts: int, end_ts: int,
                 fidelity: int = 60) -> tuple[list[tuple[int, float]], str]:
    """Legacy CLOB price history: the window first, then the full series filtered.
    Polymarket retired this endpoint in 2026 (HTTP 410); kept only as a fallback."""
    try:
        payload = client.get_json(f"{CLOB_URL}/prices-history", {
            "market": token_id, "startTs": start_ts, "endTs": end_ts, "fidelity": fidelity,
        })
        history = parse_price_history(payload)
    except requests.HTTPError as exc:
        if http_status(exc) in GONE:  # retired: asking for the full series would only fail again
            raise
        history = []
    if history:
        return history, "clob"
    payload = client.get_json(f"{CLOB_URL}/prices-history", {
        "market": token_id, "interval": "max", "fidelity": fidelity,
    })
    return [(t, p) for t, p in parse_price_history(payload) if start_ts <= t <= end_ts], "clob-max"


class HistoryFetcher:
    """Price history from the official Data API, the way the research downloads it.

    An empty answer from the Data API is final: the token had no trades in that
    window. The legacy CLOB endpoint is tried only when the Data API itself fails,
    and is dropped for the run as soon as it answers that it is gone (Polymarket
    retired it). The Data API is dropped only while it has not answered once in
    the run: after two "gone" answers (404/405/410) or five failures of any
    kind. Counts which source delivered each market and, for the Data API, at what
    resolution.
    """

    def __init__(self, client: Client, fidelity: int = 60, log: Log | None = None):
        self.client, self.fidelity = client, fidelity
        self.bucket = min(86_400, max(60, int(fidelity) * 60))
        self.log = log or (lambda msg: None)
        self.use_data_api = True
        self.use_clob = True
        self.data_api_answered = False  # any valid answer, empty or not, proves the endpoint works
        self.data_api_failures = 0
        self.sources: Counter = Counter()
        self.resolutions: Counter = Counter()  # resolution in seconds -> markets

    def _stop_data_api(self, why: str) -> None:
        self.use_data_api = False
        self.log(f"  data-api tidak dipakai lagi ({why}); coba cadangan CLOB /prices-history")

    def _stop_clob(self, why: str) -> None:
        self.use_clob = False
        self.log(f"  cadangan CLOB tidak dipakai lagi ({why})")

    def fetch(self, token_id: str, start_ts: int, end_ts: int) -> list[tuple[int, float]]:
        if start_ts >= end_ts:  # closed before the window began: nothing to ask for
            self.sources["jendela_kosong"] += 1
            return []
        error: BaseException | None = None
        if self.use_data_api:
            try:
                history, resolution = data_api_history(self.client, token_id, start_ts, end_ts, self.bucket)
            except (requests.RequestException, UnexpectedResponse) as exc:
                error = exc
                self.data_api_failures += 1
                # Once it has answered in this run, a 404 is about one token, not the endpoint.
                if not self.data_api_answered and (
                        (http_status(exc) in GONE and self.data_api_failures >= 2) or self.data_api_failures >= 5):
                    self._stop_data_api(f"{self.data_api_failures}x gagal, terakhir {describe_error(exc)}")
            else:
                self.data_api_answered = True
                self.sources["data-api" if history else "kosong"] += 1
                if history:
                    self.resolutions[resolution] += 1
                return history
        if not self.use_clob:
            raise error or UnexpectedResponse("tidak ada sumber riwayat harga yang masih bisa dipakai")
        try:
            history, source = clob_history(self.client, token_id, start_ts, end_ts, self.fidelity)
        except (requests.RequestException, UnexpectedResponse) as exc:
            if http_status(exc) in GONE:
                self._stop_clob(describe_error(exc))
            raise (error or exc) from None
        self.sources[source if history else "kosong"] += 1
        return history


def describe_resolutions(resolutions: Counter, wanted: int = HISTORY_BUCKET) -> str:
    """'60 menit (7 pasar), 720 menit (1 pasar); 1 lebih kasar dari 60 menit'."""
    parts = [f"{res // 60 if res >= 60 else res} {'menit' if res >= 60 else 'detik'} ({n} pasar)"
             for res, n in sorted(resolutions.items())]
    coarse = sum(n for res, n in resolutions.items() if res > wanted)
    note = f"; {coarse} lebih kasar dari {wanted // 60} menit" if coarse else ""
    return ", ".join(parts) + note


def fetch_price_history(client: Client, token_id: str, start_ts: int, end_ts: int,
                        fidelity: int = 60) -> list[tuple[int, float]]:
    """Price points of one outcome token between start_ts and end_ts."""
    return HistoryFetcher(client, fidelity).fetch(token_id, start_ts, end_ts)


# --- live markets (simulation) ------------------------------------------------------

FINAL_UMA = {"resolved", "settled"}


def parse_open_market(raw: dict) -> tuple[dict | None, str]:
    """Normalise one open Gamma market for the live simulation: (record, "ok") or
    (None, skip_reason). As in ``parse_market``, the first outcome plays "YES"."""
    outcomes = _as_list(raw.get("outcomes"))
    if len(outcomes) != 2:
        return None, "bukan_biner"
    tokens = _as_list(raw.get("clobTokenIds"))
    if len(tokens) != 2:
        tokens = _as_list(raw.get("positionIds"))
    if len(tokens) != 2 or not all(str(t).strip() for t in tokens):
        return None, "tanpa_token"
    if _flag(raw.get("closed")) == 1:
        return None, "sudah_tutup"
    if _flag(raw.get("acceptingOrders")) == 0:
        return None, "tidak_menerima_order"
    if _flag(raw.get("enableOrderBook")) == 0:
        return None, "tanpa_order_book"
    end_ts = _ts(raw.get("endDate") or raw.get("endDateIso"))
    if end_ts is None:
        return None, "tanpa_end_date"
    market_id = str(raw.get("id") or "")
    if not market_id:
        return None, "tanpa_id"
    events = raw.get("events") or []
    event = events[0] if events and isinstance(events[0], dict) else {}
    volume = _number(raw.get("volumeNum"))
    if volume is None:
        volume = _number(raw.get("volume")) or 0.0
    schedule = _fee_schedule(raw)
    return {
        "market_id": market_id,
        "event_id": str(event.get("id") or market_id),
        "question": str(raw.get("question") or ""),
        "category": str(raw.get("category") or event.get("category") or "").strip().lower(),
        "yes_label": str(outcomes[0]),
        "no_label": str(outcomes[1]),
        "yes_token": str(tokens[0]).strip(),
        "no_token": str(tokens[1]).strip(),
        "start_ts": _ts(raw.get("startDate")),
        "end_ts": end_ts,
        "volume": volume,
        "last_trade_price": _number(raw.get("lastTradePrice")),
        "fees_enabled": _flag(raw.get("feesEnabled")),
        "fee_rate": schedule[0] if schedule else None,
        "fee_exponent": schedule[1] if schedule else None,
    }, "ok"


def parse_book(payload) -> dict:
    """CLOB order book with the best level first: asks from the cheapest up, bids from
    the highest down. The SDK lists asks highest first and bids lowest first; the
    levels are sorted here so the order on the wire does not matter."""
    if not isinstance(payload, dict) or not isinstance(payload.get("bids"), list) \
            or not isinstance(payload.get("asks"), list):
        raise UnexpectedResponse("CLOB /book: jawaban tanpa daftar 'bids' dan 'asks'")

    def levels(rows) -> list[tuple[float, float]]:
        out = []
        for row in rows:
            if isinstance(row, dict):
                price, size = _number(row.get("price")), _number(row.get("size"))
                if price is not None and size is not None and 0.0 < price < 1.0 and size > 0:
                    out.append((price, size))
        return out

    last = _number(payload.get("last_trade_price"))
    return {
        "bids": sorted(levels(payload["bids"]), key=lambda level: -level[0]),
        "asks": sorted(levels(payload["asks"]), key=lambda level: level[0]),
        "min_order_size": _number(payload.get("min_order_size")) or 0.0,
        "tick_size": _number(payload.get("tick_size")),
        "last_trade_price": last if last is not None and 0.0 < last < 1.0 else None,
    }


def fetch_book(client: Client, token_id: str) -> dict:
    """The live order book of one outcome token (official ``GET /book?token_id=``)."""
    return parse_book(client.get_json(f"{CLOB_URL}/book", {"token_id": token_id}))


def parse_resolution(raw: dict) -> tuple[float | None, str]:
    """(payout per first-outcome share, state) of a Gamma market: 1.0 or 0.0 once it
    resolved, 0.5 for a 50-50 resolution, None while there is no final answer.

    Stricter than ``parse_market``: the market must be closed, and its prices count
    as final only when the oracle says so (UMA resolved or settled, v2 resolved),
    or, without any oracle state, when they sit exactly on 0 and 1.
    """
    if _flag(raw.get("closed")) != 1:
        return None, "belum_tutup"
    uma = str(raw.get("umaResolutionStatus") or "").strip().lower()
    v2_status = str(raw.get("resolutionStatus") or "").strip().lower()
    if uma in UNFINISHED_UMA or (v2_status and v2_status != "resolved"):
        return None, "resolusi_belum_final"
    prices = _as_list(raw.get("outcomePrices"))
    try:
        final = [float(x) for x in prices]
    except (TypeError, ValueError):
        return None, "harga_akhir_tidak_valid"
    if len(final) != 2:
        return None, "harga_akhir_tidak_valid"
    oracle_final = uma in FINAL_UMA or v2_status == "resolved"
    tolerance = 0.01 if oracle_final else 1e-6
    if final[0] >= 1 - tolerance and final[1] <= tolerance:
        return 1.0, "ok"
    if final[1] >= 1 - tolerance and final[0] <= tolerance:
        return 0.0, "ok"
    if oracle_final and abs(final[0] - 0.5) <= 0.01 and abs(final[1] - 0.5) <= 0.01:
        return 0.5, "50_50"
    return None, "belum_resolve"


def fetch_markets_by_id(client: Client, ids: list[str], chunk: int = 50) -> dict[str, dict]:
    """Current Gamma records of these markets, open or closed: {market id: raw}.

    Asks the keyset list with repeated ``id`` filters and ``closed=any`` (the SDK
    allows that only together with an id filter), first for both protocol
    versions, then without ``version``. Any market the list did not return (the
    filter refused, or a closed market left out) is read from ``GET /markets/{id}``.
    Ids Gamma does not know are left out.
    """
    out: dict[str, dict] = {}
    wanted = [str(i).strip() for i in dict.fromkeys(ids) if str(i).strip()]
    for start in range(0, len(wanted), chunk):
        part = wanted[start:start + chunk]
        base = {"id": part, "closed": "any", "limit": len(part)}
        found: list = []
        for params in ({**base, "version": ["v1", "v2"]}, base):
            try:
                found = [m for page in _keyset_pages(client, params, 5) for m in page]
                break
            except requests.HTTPError as exc:
                if http_status(exc) not in (400, 404, 422):
                    raise
            except UnexpectedResponse:
                continue
        got = {str(m.get("id")): m for m in found if isinstance(m, dict) and str(m.get("id")) in part}
        for market_id in part:
            if market_id in got:
                continue
            try:
                raw = client.get_json(f"{GAMMA_URL}/markets/{market_id}")
            except requests.HTTPError as exc:
                if http_status(exc) == 404:
                    continue
                raise
            if isinstance(raw, dict) and str(raw.get("id") or market_id) == market_id:
                got[market_id] = raw
        out.update(got)
    return out


# --- download ------------------------------------------------------------------------


def fee_summary(markets: list[dict]) -> Counter:
    out: Counter = Counter()
    for m in markets:
        if m.get("fees_enabled") == 1 and m.get("fee_rate") is not None:
            out["resmi"] += 1
        elif m.get("fees_enabled") == 0:
            out["fee_nonaktif"] += 1
        else:
            out["tanpa_info"] += 1
    return out


def run_fetch(out_dir: str | Path, since: str, until: str, min_volume: float = 10_000,
              max_markets: int = 3000, min_duration_hours: float = 48, lookback_days: float = LOOKBACK_DAYS,
              fidelity: int = 60, client: Client | None = None,
              log: Log = print,
              progress: Callable[[str, int, int | None], None] | None = None) -> dict:
    """Download resolved binary markets and their price history into ``out_dir``.

    Writes markets.csv, prices.csv (market_id, t, p; t = the moment p was known),
    fetched.txt and format.txt. Re-running the same command resumes the price
    downloads where it stopped; files from an older data format are moved aside and
    downloaded again. ``progress`` is called as progress(phase, done, total) with
    phase "markets" or "prices".
    """
    progress = progress or (lambda phase, done, total: None)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    client = client or Client()
    lo, hi = _ts(f"{since}T00:00:00Z"), _ts(f"{until}T23:59:59Z")
    if lo is None or hi is None or lo > hi:
        raise ValueError("Tanggal tidak valid: pakai format YYYY-MM-DD dan --since sebelum --until")
    skips: Counter = Counter()
    markets: list[dict] = []

    log("Mengambil daftar pasar yang sudah resolve (hanya membaca data publik)...")
    for raw in iter_closed_markets(client, since, until, min_volume, log=log):
        rec, reason = parse_market(raw)
        if rec is None:
            skips[reason] += 1
        elif not lo <= rec["end_ts"] <= hi:
            skips["di_luar_rentang_tanggal"] += 1
        elif rec["volume"] < min_volume:
            skips["volume_kecil"] += 1
        elif rec["start_ts"] and rec["end_ts"] - rec["start_ts"] < min_duration_hours * 3600:
            skips["durasi_terlalu_pendek"] += 1
        else:
            markets.append(rec)
            progress("markets", len(markets), max_markets)
            if len(markets) >= max_markets:
                break
    pd.DataFrame(markets, columns=MARKET_FIELDS).to_csv(out / "markets.csv", index=False)
    log(f"{len(markets)} pasar disimpan ke {out / 'markets.csv'}")
    for reason, count in skips.most_common():
        log(f"  dilewati ({reason}): {count}")
    fees = fee_summary(markets)
    versions = Counter(m["version"] or "?" for m in markets)
    log(f"  versi pasar: {dict(versions)}")
    log(f"  jadwal fee: resmi {fees['resmi']}, fee nonaktif {fees['fee_nonaktif']}, "
        f"tanpa info {fees['tanpa_info']} (dua terakhir pakai fee cadangan)")

    prices_path, done_path, format_path = out / "prices.csv", out / "fetched.txt", out / "format.txt"
    data_format = format_path.read_text().strip() if format_path.exists() else None
    if data_format != DATA_FORMAT and (prices_path.exists() or done_path.exists()):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for path in (prices_path, done_path):
            if path.exists():
                path.rename(path.with_name(f"{path.stem}.lama-{stamp}{path.suffix}"))
        log("Riwayat harga dari versi lama dipindah ke *.lama-*: formatnya beda, jadi diunduh ulang.")
    format_path.write_text(DATA_FORMAT + "\n")
    done = set(done_path.read_text().split()) if done_path.exists() else set()
    new_file = not prices_path.exists()
    fetched = failed = empty = 0
    fetcher = HistoryFetcher(client, fidelity, log)
    with prices_path.open("a", newline="") as prices_fh, done_path.open("a") as done_fh:
        writer = csv.writer(prices_fh)
        if new_file:
            writer.writerow(["market_id", "t", "p"])
        todo = [m for m in markets if m["market_id"] not in done]
        log(f"Mengunduh riwayat harga untuk {len(todo)} pasar...")
        progress("prices", 0, len(todo))
        for i, rec in enumerate(todo, 1):
            start = rec["end_ts"] - int(lookback_days * 86_400)
            stop = min(rec["end_ts"], rec["close_ts"])
            try:
                history = fetcher.fetch(rec["token_id"], start, stop)
            except (requests.RequestException, UnexpectedResponse) as exc:
                failed += 1
                log(f"  gagal {rec['market_id']}: {describe_error(exc)}")
                progress("prices", i, len(todo))
                continue
            progress("prices", i, len(todo))
            writer.writerows((rec["market_id"], t, p) for t, p in history)
            done_fh.write(rec["market_id"] + "\n")
            fetched += 1
            empty += not history
            if i % 50 == 0:
                prices_fh.flush()
                done_fh.flush()
                log(f"  {i}/{len(todo)} selesai")
    log(f"Riwayat harga: {fetched} diunduh ({empty} kosong), {failed} gagal. "
        "Jalankan ulang untuk melanjutkan yang gagal.")
    if fetcher.sources:
        log(f"  sumber riwayat harga: {dict(fetcher.sources)}")
    if fetcher.resolutions:
        log("  resolusi riwayat harga: " + describe_resolutions(fetcher.resolutions, fetcher.bucket))
    return {"markets": len(markets), "fetched": fetched, "empty": empty, "failed": failed,
            "skips": dict(skips), "sources": dict(fetcher.sources), "fees": dict(fees),
            "versions": dict(versions), "resolutions": dict(fetcher.resolutions)}
