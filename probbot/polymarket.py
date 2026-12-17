"""Read-only client for Polymarket's public data APIs: no keys, no orders.

Follows the official TypeScript SDK (github.com/Polymarket/ts-sdk:
``@polymarket/client`` 0.24 and ``@polymarket/bindings`` 0.22, December 2026):

* markets: Gamma ``GET /markets/keyset`` with snake_case filters, paged by
  ``after_cursor`` until ``next_cursor`` is gone. The legacy offset endpoint
  ``GET /markets`` is the fallback.
* price history: Data API ``GET /v2/prices-history`` with ``token_id`` and
  ``start``/``end`` in epoch seconds (at most 15 days per request), paged by
  ``cursor``. The CLOB ``GET /prices-history`` that ``@polymarket/clob-client``
  still calls is the fallback.
* fees: each market's ``feesEnabled`` and ``feeSchedule {rate, exponent}``.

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
    429: "terlalu banyak permintaan",
}


def _host(exc: BaseException) -> str:
    url = getattr(getattr(exc, "request", None), "url", None) or ""
    return urlparse(url).hostname or "server Polymarket"


def describe_error(exc: BaseException) -> str:
    """Short Indonesian description of a failed request that keeps the technical cause."""
    status = http_status(exc)
    if status is not None:
        hint = STATUS_HINTS.get(status) or ("server sedang bermasalah" if status >= 500 else "")
        body = (getattr(exc.response, "text", "") or "").strip()
        text = f"HTTP {status}" + (f" ({hint})" if hint else "")
        return text + (f": {body[:120]}" if body and not body.startswith("<") else "")  # skip HTML pages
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
    schedule_raw = raw.get("feeSchedule")
    if isinstance(schedule_raw, dict):
        schedule = official_schedule(schedule_raw.get("rate"), schedule_raw.get("exponent"))
    else:  # legacy raw fields, superseded by feeSchedule
        schedule = official_schedule(raw.get("feeRate"), raw.get("feeExponent"))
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


def parse_price_history(payload) -> list[tuple[int, float]]:
    """(epoch seconds, price) pairs from either price-history shape.

    Data API: ``{"data": [{"timestamp", "price", "resolution_seconds"}], "pagination"}``
    with the price as a decimal string; legacy CLOB: ``{"history": [{"t", "p"}]}``.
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
        out.append((t, p))
    return sorted(out)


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
    variants, then the legacy offset endpoint. A variant that errors or comes back
    empty on its first page hands over to the next; once one has delivered a page
    it is used to the end, so sources are never mixed. Raises the last error when
    every variant was refused.
    """
    log = log or (lambda msg: None)
    variants = listing_variants(since, until, min_volume, page_size)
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


def data_api_history(client: Client, token_id: str, start_ts: int, end_ts: int) -> list[tuple[int, float]]:
    """Official Data API price history, in windows of at most 14 days."""
    points: dict[int, float] = {}
    lo = max(1, int(start_ts))
    while lo <= end_ts:
        hi = min(int(end_ts), lo + HISTORY_WINDOW)
        cursor, used = None, set()
        for _ in range(100):  # 100 pages x 10,000 points is far beyond a 14-day window
            params = {"token_id": token_id, "start": lo, "end": hi, "limit": HISTORY_LIMIT}
            if cursor:
                params["cursor"] = cursor
            payload = client.get_json(f"{DATA_URL}/v2/prices-history", params)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise UnexpectedResponse("data-api /v2/prices-history: jawaban tanpa daftar 'data'")
            points.update(parse_price_history(payload))
            page = payload.get("pagination") or {}
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor or cursor in used:
                break
            used.add(cursor)
        lo = hi + 1
    return sorted((t, p) for t, p in points.items() if start_ts <= t <= end_ts)


def clob_history(client: Client, token_id: str, start_ts: int, end_ts: int,
                 fidelity: int = 60) -> tuple[list[tuple[int, float]], str]:
    """Legacy CLOB price history: the window first, then the full series filtered."""
    try:
        payload = client.get_json(f"{CLOB_URL}/prices-history", {
            "market": token_id, "startTs": start_ts, "endTs": end_ts, "fidelity": fidelity,
        })
        history = parse_price_history(payload)
    except requests.HTTPError:
        history = []
    if history:
        return history, "clob"
    payload = client.get_json(f"{CLOB_URL}/prices-history", {
        "market": token_id, "interval": "max", "fidelity": fidelity,
    })
    return [(t, p) for t, p in parse_price_history(payload) if start_ts <= t <= end_ts], "clob-max"


class HistoryFetcher:
    """Price history from the Data API, with the CLOB endpoint as fallback.

    Stops calling the Data API for the rest of a run once it is clearly not
    working (endpoint missing, or five failures before any success), and counts
    which source delivered each market's history.
    """

    def __init__(self, client: Client, fidelity: int = 60, log: Log | None = None):
        self.client, self.fidelity = client, fidelity
        self.log = log or (lambda msg: None)
        self.use_data_api = True
        self.data_api_failures = 0
        self.sources: Counter = Counter()

    def _stop_data_api(self, why: str) -> None:
        self.use_data_api = False
        self.log(f"  data-api tidak dipakai lagi ({why}); lanjut lewat CLOB /prices-history")

    def fetch(self, token_id: str, start_ts: int, end_ts: int) -> list[tuple[int, float]]:
        if start_ts >= end_ts:  # closed before the window began: nothing to ask for
            self.sources["jendela_kosong"] += 1
            return []
        if self.use_data_api:
            try:
                history = data_api_history(self.client, token_id, start_ts, end_ts)
            except (requests.RequestException, UnexpectedResponse) as exc:
                self.data_api_failures += 1
                if http_status(exc) in GONE:
                    self._stop_data_api(describe_error(exc))
                elif self.data_api_failures >= 5 and not self.sources["data-api"]:
                    self._stop_data_api(f"5x gagal, terakhir {describe_error(exc)}")
            else:
                if history:
                    self.sources["data-api"] += 1
                    return history
        history, source = clob_history(self.client, token_id, start_ts, end_ts, self.fidelity)
        self.sources[source if history else "kosong"] += 1
        return history


def fetch_price_history(client: Client, token_id: str, start_ts: int, end_ts: int,
                        fidelity: int = 60) -> list[tuple[int, float]]:
    """Price points of one outcome token between start_ts and end_ts."""
    return HistoryFetcher(client, fidelity).fetch(token_id, start_ts, end_ts)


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
              max_markets: int = 3000, min_duration_hours: float = 48, lookback_days: float = 10,
              fidelity: int = 60, client: Client | None = None,
              log: Log = print,
              progress: Callable[[str, int, int | None], None] | None = None) -> dict:
    """Download resolved binary markets and their price history into ``out_dir``.

    Writes markets.csv, prices.csv (market_id, t, p) and fetched.txt. Re-running the
    same command resumes the price downloads where it stopped. ``progress`` is called
    as progress(phase, done, total) with phase "markets" or "prices".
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

    prices_path, done_path = out / "prices.csv", out / "fetched.txt"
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
    return {"markets": len(markets), "fetched": fetched, "empty": empty, "failed": failed,
            "skips": dict(skips), "sources": dict(fetcher.sources), "fees": dict(fees),
            "versions": dict(versions)}
