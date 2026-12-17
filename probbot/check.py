"""``probbot cek``: call each Polymarket endpoint the research uses, for real and
with the same parameters, and say plainly what works before a long run starts.

Read-only and small: about 20 requests, typically under half a minute. Besides
"does it answer", it checks the things that would silently spoil a backtest:
that the first outcome's token really is YES (prices near the close should sit
on the winning side), that timestamps line up into snapshots, and which fee
schedule each market carries.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import islice
from typing import Callable

import pandas as pd
import requests

from .polymarket import (
    CLOB_URL, HISTORY_BUCKET, LOOKBACK_DAYS, PAGE_SIZE, Client, HistoryFetcher, UnexpectedResponse,
    describe_error, describe_resolutions, fee_summary, iter_closed_markets, listing_variants, parse_market,
)

PASS, WARN, FAIL = "lulus", "peringatan", "gagal"
DEFAULT_HORIZONS = (24.0, 72.0)  # the research's default snapshot horizons, in hours


@dataclass
class Check:
    name: str
    state: str  # PASS, WARN or FAIL
    detail: str
    critical: bool = True  # a critical FAIL means the research must not start


def ready(checks: list[Check]) -> bool:
    return bool(checks) and all(c.state != FAIL for c in checks if c.critical)


def first_problem(checks: list[Check]) -> str:
    bad = next((c for c in checks if c.critical and c.state == FAIL), None)
    return f"{bad.name}: {bad.detail}" if bad else ""


def _sample(client: Client, since: str, until: str, min_volume: float, n: int):
    notes: list[str] = []
    raws = list(islice(iter_closed_markets(client, since, until, min_volume, page_size=PAGE_SIZE,
                                           log=notes.append), n))
    source = next((line.split("Gamma ", 1)[1] for line in notes if line.startswith("Daftar pasar: Gamma ")), None)
    refusals = [line.strip().removeprefix("Gamma ").removesuffix("; coba cara berikutnya")
                for line in notes if not line.startswith("Daftar pasar")]
    return raws, source, refusals


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def run_checks(client: Client | None = None, since: str = "2025-06-01", until: str | None = None,
               min_volume: float = 10_000, sample: int = 40, history_markets: int = 8,
               horizons: tuple[float, ...] = DEFAULT_HORIZONS,
               on_check: Callable[[Check], None] | None = None) -> list[Check]:
    client = client or Client(retries=2)
    until = until or (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    on_check = on_check or (lambda check: None)
    checks: list[Check] = []

    def add(check: Check) -> Check:
        checks.append(check)
        on_check(check)
        return check

    try:
        if datetime.strptime(since, "%Y-%m-%d") > datetime.strptime(until, "%Y-%m-%d"):
            raise ValueError
    except ValueError:
        add(Check("Tanggal", FAIL, f"tidak valid: {since} s/d {until} (pakai YYYY-MM-DD, mulai sebelum akhir)"))
        return checks

    # 1. market list, exactly as `jalan` asks for it
    try:
        raws, source, refusals = _sample(client, since, until, min_volume, sample)
    except (requests.RequestException, UnexpectedResponse) as exc:
        add(Check("Daftar pasar (Gamma)", FAIL, describe_error(exc)))
        return checks
    if not raws:
        add(Check("Daftar pasar (Gamma)", FAIL,
                  f"tidak ada pasar tertutup {since} s/d {until} dengan volume ≥ ${min_volume:,.0f}"))
        return checks
    official = listing_variants(since, until, min_volume)[0][0]
    if source == official:
        add(Check("Daftar pasar (Gamma)", PASS, f"{len(raws)} pasar lewat /markets/{source} (cara resmi SDK)"))
    else:
        why = f"; ditolak: {refusals[0]}" if refusals else ""
        add(Check("Daftar pasar (Gamma)", WARN, f"{len(raws)} pasar lewat cadangan '{source}'{why}"))

    # 2. parsing, and whether the server applied the filters
    lo = pd.Timestamp(f"{since}T00:00:00Z").timestamp()
    hi = pd.Timestamp(f"{until}T23:59:59Z").timestamp()
    parsed, skips = [], Counter()
    for raw in raws:
        rec, reason = parse_market(raw)
        if rec is None:
            skips[reason] += 1
        else:
            parsed.append((raw, rec))
    if not parsed:
        add(Check("Baca data pasar", FAIL, f"tidak ada pasar biner yang sudah resolve; dilewati {dict(skips)}"))
        return checks
    recs = [rec for _, rec in parsed]
    in_range = sum(lo <= r["end_ts"] <= hi for r in recs)
    volumes = [r["volume"] for r in recs]
    notes = [f"{len(parsed)}/{len(raws)} biner & resolve",
             "versi " + ", ".join(f"{v or '?'}:{n}" for v, n in Counter(r["version"] for r in recs).items())]
    if skips:
        notes.append("lewati " + ", ".join(f"{k}:{n}" for k, n in skips.most_common(3)))
    state = PASS
    if in_range < len(recs):
        state = WARN
        notes.append(f"{len(recs) - in_range} di luar rentang tanggal (akan disaring)")
    if volumes != sorted(volumes, reverse=True) and source == official:
        notes.append("tidak urut volume")
    add(Check("Baca data pasar", state, "; ".join(notes)))

    # 3. fee schedules, from recent markets where fees are most likely enabled
    recent_since = max(since, (pd.Timestamp(until) - pd.Timedelta(days=30)).strftime("%Y-%m-%d"))
    try:
        recent_raw, _, _ = _sample(client, recent_since, until, min_volume, sample)
    except (requests.RequestException, UnexpectedResponse):
        recent_raw = []
    recent = [(raw, rec) for raw, rec in ((raw, parse_market(raw)[0]) for raw in recent_raw) if rec]
    label = "pasar 30 hari terakhir"
    if not recent:
        recent, label = parsed, "pasar contoh"
    fees = fee_summary([rec for _, rec in recent])
    pairs = Counter((rec["fee_rate"], rec["fee_exponent"]) for _, rec in recent
                    if rec["fees_enabled"] == 1 and rec["fee_rate"] is not None)
    detail = (f"{len(recent)} {label}: resmi {fees['resmi']}, nonaktif {fees['fee_nonaktif']}, "
              f"tanpa info {fees['tanpa_info']}")
    if pairs:
        detail += "; rate^eks: " + ", ".join(f"{r:g}^{e:g}" for (r, e), _ in pairs.most_common(3))
    add(Check("Jadwal fee per pasar", PASS if fees["resmi"] else WARN,
              detail + ("" if fees["resmi"] else "; semua pakai fee cadangan (konservatif)"), critical=False))

    # 4. Gamma fee schedule vs the one the CLOB applies to orders
    with_fee = [(raw, rec) for raw, rec in recent if rec["fees_enabled"] == 1 and rec["fee_rate"] is not None
                and raw.get("conditionId")][:2]
    if with_fee:
        same, notes = 0, []
        for raw, rec in with_fee:
            try:
                info = client.get_json(f"{CLOB_URL}/clob-markets/{raw['conditionId']}")
            except (requests.RequestException, UnexpectedResponse) as exc:
                notes.append(describe_error(exc))
                continue
            fd = info.get("fd") if isinstance(info, dict) else None
            r, e = (_float(fd.get("r")), _float(fd.get("e"))) if isinstance(fd, dict) else (0.0, 0.0)
            if abs(r - rec["fee_rate"]) < 1e-9 and abs(e - rec["fee_exponent"]) < 1e-9:
                same += 1
            else:
                notes.append(f"Gamma {rec['fee_rate']:g}^{rec['fee_exponent']:g} vs CLOB {r:g}^{e:g}")
        add(Check("Fee Gamma = fee order CLOB", PASS if same == len(with_fee) else WARN,
                  f"{same}/{len(with_fee)} sama" + (f"; {notes[0]}" if notes else ""), critical=False))

    # 5. price history, downloaded exactly as the research does: the same 10-day window,
    #    hourly buckets (server's own resolution where those are missing), CLOB only as fallback
    lookback = int(LOOKBACK_DAYS * 86_400)
    open_long_enough = [r for r in recs if min(r["end_ts"], r["close_ts"]) > r["end_ts"] - lookback]
    targets = (open_long_enough or recs)[:history_markets]
    fetcher = HistoryFetcher(client, fidelity=HISTORY_BUCKET // 60)
    histories: dict[str, list[tuple[int, float]]] = {}
    errors: list[str] = []
    for rec in targets:
        try:
            history = fetcher.fetch(rec["token_id"], rec["end_ts"] - lookback, min(rec["end_ts"], rec["close_ts"]))
        except (requests.RequestException, UnexpectedResponse) as exc:
            errors.append(describe_error(exc))
            continue
        if history:
            histories[rec["market_id"]] = history
    got = len(histories)
    coarse = sum(n for res, n in fetcher.resolutions.items() if res > fetcher.bucket)
    from_clob = fetcher.sources["clob"] + fetcher.sources["clob-max"]
    notes = [f"{got}/{len(targets)} pasar ada data"]
    if fetcher.resolutions:
        notes.append("resolusi " + describe_resolutions(fetcher.resolutions, fetcher.bucket))
    if fetcher.sources["kosong"]:
        notes.append(f"{fetcher.sources['kosong']} kosong (tanpa transaksi {LOOKBACK_DAYS:g} hari sebelum endDate)")
    if from_clob:
        notes.append(f"{from_clob} lewat cadangan CLOB")
    if errors:
        notes.append(f"error: {errors[0]}")
        if not fetcher.use_clob:
            notes.append("cadangan CLOB sudah dipensiunkan Polymarket")
    if coarse:
        notes.append("harga snapshot bisa lebih tua; yang basi tidak dipakai")
    if not got:
        state = FAIL
    elif coarse or from_clob or got < 0.75 * len(targets):
        state = WARN
    else:
        state = PASS
    add(Check("Riwayat harga (Data API, resmi)", state, "; ".join(notes), critical=not got))
    if not got:  # no price history at all: the research cannot run
        return checks

    # 6. the first outcome's token is YES: near the close it trades on the winning side
    seen = [(rec, histories[rec["market_id"]]) for rec in targets if rec["market_id"] in histories]
    agree = sum((history[-1][1] > 0.5) == (rec["outcome"] == 1) for rec, history in seen)
    n = len(seen)
    share = agree / n if n else 0.0
    if n < 2:
        state, why = WARN, "terlalu sedikit pasar untuk dinilai"
    elif share >= 0.75:
        state, why = PASS, "harga dekat penutupan ada di sisi pemenang"
    elif share > 0.4:
        state, why = WARN, "sebagian pasar belum jelas saat endDate (wajar untuk resolusi tertunda)"
    else:
        state, why = FAIL, "harga terbalik: token YES kemungkinan tertukar"
    add(Check("Token YES cocok dengan hasil", state, f"{agree}/{n} cocok; {why}"))

    # 7. the pieces fit together into snapshots, at every horizon the research uses
    from .data import build_snapshots

    markets = pd.DataFrame([rec for rec in targets if rec["market_id"] in histories])
    prices = pd.DataFrame([(mid, t, p) for mid, h in histories.items() for t, p in h],
                          columns=["market_id", "t", "p"])
    counts, parts = [], []
    for horizon in horizons:
        snaps, snap_skips = build_snapshots(markets, prices, horizon_hours=horizon)
        counts.append(len(snaps))
        why = ", ".join(f"{k} {v}" for k, v in snap_skips.most_common() if v)
        parts.append(f"{horizon:g} jam: {len(snaps)}/{len(markets)}" + (f" (dilewati: {why})" if why else ""))
    if all(counts):
        state = PASS
    elif any(counts) or len(markets) < 3:
        state = WARN
    else:
        state = FAIL
    add(Check("Snapshot " + " & ".join(f"{h:g}" for h in horizons) + " jam", state, "; ".join(parts)))
    return checks
