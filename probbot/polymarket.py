"""Read-only client for Polymarket's public data APIs: no keys, no orders.

Written against the API shapes known through mid-2025 and NOT tested live from the
development environment (its network blocks polymarket.com hosts). Parsing is
defensive and every skipped market is counted, so check the skip summary it prints.
"""
from __future__ import annotations

import csv
import json
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Iterator

import pandas as pd
import requests

GAMMA_URL = "https://gamma-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"
RETRYABLE = {429, 500, 502, 503, 504}
MARKET_FIELDS = [
    "market_id", "event_id", "question", "category", "yes_label", "token_id",
    "start_ts", "end_ts", "close_ts", "outcome", "volume",
]


class Client:
    """Small JSON GET helper with polite pacing and retries."""

    def __init__(self, pause: float = 0.25, retries: int = 4, timeout: float = 20.0,
                 session: requests.Session | None = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "probbot-research/0.1")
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
                    return resp.json()
                if resp.status_code not in RETRYABLE or last:
                    resp.raise_for_status()
            time.sleep(min(30.0, 2.0 ** attempt))
        raise RuntimeError("unreachable")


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


def parse_market(raw: dict) -> tuple[dict | None, str]:
    """Normalise one Gamma market. Returns (record, "ok") or (None, skip_reason).

    The first outcome plays the role of "YES": ``outcome`` is 1 when it won and
    ``token_id`` is its CLOB token.
    """
    outcomes, prices, tokens = (_as_list(raw.get(k)) for k in ("outcomes", "outcomePrices", "clobTokenIds"))
    if not len(outcomes) == len(prices) == len(tokens) == 2:
        return None, "bukan_biner"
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
    try:
        volume = float(raw.get("volumeNum") or raw.get("volume") or 0.0)
    except (TypeError, ValueError):
        volume = 0.0
    return {
        "market_id": market_id,
        "event_id": str(event.get("id") or market_id),
        "question": str(raw.get("question") or ""),
        "category": str(raw.get("category") or event.get("category") or "").strip().lower(),
        "yes_label": str(outcomes[0]),
        "token_id": str(tokens[0]),
        "start_ts": _ts(raw.get("startDate")),
        "end_ts": end_ts,
        # Without a recorded close time, assume it closed at the scheduled end.
        "close_ts": _ts(raw.get("closedTime")) or end_ts,
        "outcome": outcome,
        "volume": volume,
    }, "ok"


def parse_price_history(payload) -> list[tuple[int, float]]:
    rows = payload.get("history", []) if isinstance(payload, dict) else (payload or [])
    out = []
    for item in rows:
        try:
            out.append((int(item["t"]), float(item["p"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out)


def iter_closed_markets(client: Client, since: str, until: str, min_volume: float,
                        page_size: int = 500, max_pages: int = 400) -> Iterator[dict]:
    """Closed markets whose scheduled end falls in [since, until], biggest volume first."""
    offset, seen = 0, set()
    for _ in range(max_pages):
        params = {
            "closed": "true", "limit": page_size, "offset": offset,
            "end_date_min": f"{since}T00:00:00Z", "end_date_max": f"{until}T23:59:59Z",
            "volume_num_min": min_volume, "order": "volumeNum", "ascending": "false",
        }
        payload = client.get_json(f"{GAMMA_URL}/markets", params)
        batch = payload.get("data", []) if isinstance(payload, dict) else (payload or [])
        fresh = [m for m in batch if str(m.get("id")) not in seen]
        if not fresh:  # empty page, or the server ignored the offset
            return
        for market in fresh:
            seen.add(str(market.get("id")))
            yield market
        offset += len(batch)


def fetch_price_history(client: Client, token_id: str, start_ts: int, end_ts: int,
                        fidelity: int = 60) -> list[tuple[int, float]]:
    """Price points of one outcome token between start_ts and end_ts."""
    try:
        payload = client.get_json(f"{CLOB_URL}/prices-history", {
            "market": token_id, "startTs": start_ts, "endTs": end_ts, "fidelity": fidelity,
        })
        history = parse_price_history(payload)
    except requests.HTTPError:
        history = []
    if history:
        return history
    payload = client.get_json(f"{CLOB_URL}/prices-history", {
        "market": token_id, "interval": "max", "fidelity": fidelity,
    })
    return [(t, p) for t, p in parse_price_history(payload) if start_ts <= t <= end_ts]


def run_fetch(out_dir: str | Path, since: str, until: str, min_volume: float = 10_000,
              max_markets: int = 3000, min_duration_hours: float = 48, lookback_days: float = 10,
              fidelity: int = 60, client: Client | None = None,
              log: Callable[[str], None] = print,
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
    for raw in iter_closed_markets(client, since, until, min_volume):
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

    prices_path, done_path = out / "prices.csv", out / "fetched.txt"
    done = set(done_path.read_text().split()) if done_path.exists() else set()
    new_file = not prices_path.exists()
    fetched = failed = empty = 0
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
                history = fetch_price_history(client, rec["token_id"], start, stop, fidelity)
            except requests.RequestException as exc:
                failed += 1
                log(f"  gagal {rec['market_id']}: {exc}")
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
    log(f"Riwayat harga: {fetched} diunduh ({empty} kosong), {failed} gagal. Jalankan ulang untuk melanjutkan yang gagal.")
    return {"markets": len(markets), "fetched": fetched, "empty": empty, "failed": failed, "skips": dict(skips)}
