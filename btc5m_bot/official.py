"""Cocokkan catatan taruhan uang asli dengan hasil RESMI Binance (yang benar-benar dibayar).

Bot menyelesaikan taruhan begitu ronde selesai, dari harga target & harga akhir. Yang dibayar Binance
bisa berbeda: market dapat diselesaikan dengan bayaran dibagi (di app "Diselesaikan (Seri)", mis. 0,5
per lembar untuk kedua sisi: NAIK $20 @ 90¢ hanya kembali ±$11) atau sumber harga resminya berbeda.

Tiap menit bot membaca posisi yang sudah selesai (``position/settled-history``), lalu detail market
tiap posisi (``outcomes[].winner`` & ``price`` = bayaran per lembar, menurut dokumentasi API resmi) dan
mengoreksi catatan taruhan bila berbeda. Taruhan yang sudah dicek ditandai di kolom ``resmi``.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Callable

from .autotrade import (AutoTradeError, is_asset_topic, looks_like_duration, outcome_side, payout_ratios,
                        position_ratio, to_seconds)
from .rounds import ROUND_SECONDS, round_result

LOOKBACK_DAYS = 30        # taruhan selesai yang dicek mundur paling jauh
GIVE_UP_AFTER = 86400     # tidak ada di riwayat posisi resmi 1 hari setelah ronde selesai: berhenti dicek
MAX_DETAILS = 15          # detail market per putaran (hemat API; sisanya putaran berikutnya)
MAX_PAGES = 10            # halaman riwayat posisi (100 per halaman) per putaran
SETTLE_DELAY = 20         # detik setelah ronde selesai sebelum mulai dicek
TOLERANCE = 5             # detik: selisih waktu mulai/selesai ronde vs market


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def bet_end(bet: dict) -> int:
    return int(bet["ronde_mulai_epoch"]) + int(bet.get("durasi") or 300)


class OfficialChecker:
    def __init__(self, api, wallet: Callable[[], str | None], ledger,
                 lookback_days: float = LOOKBACK_DAYS) -> None:
        self.api = api
        self.wallet = wallet
        self.ledger = ledger
        self.lookback = lookback_days * 86400
        self.topics: dict[int, dict] = {}   # market yang sudah resolved: {"start","end","ratios","topic"}
        self.last_error = ""
        self.last_run = 0.0
        self.dated = True                   # pakai filter tanggal; dimatikan bila server menolaknya

    def check(self, now: float | None = None) -> list[dict]:
        """Satu putaran. Mengembalikan koreksi: [{"bet", "old_status", "old_pnl"}, ...]."""
        now = now if now is not None else time.time()
        self.last_run = now
        wallet = self.wallet()
        if not wallet:
            return []
        todo = [b for b in self.ledger.unverified(since=now - self.lookback)
                if bet_end(b) <= now - SETTLE_DELAY]
        if not todo:
            return []
        oldest = min(bet_end(b) for b in todo)
        # Detail market yang tidak dibutuhkan lagi dibuang (Mode Rutin: sampai 288 market per hari).
        self.topics = {tid: t for tid, t in self.topics.items() if t["end"] >= oldest - TOLERANCE}
        positions, complete = self._positions(wallet, oldest, now)
        ends = {bet_end(b) for b in todo}
        candidates: dict[int, list[dict]] = {}
        seen_ends: list[float] = []
        for p in positions:
            end, tid = to_seconds(p.get("endDate")), p.get("marketTopicId")
            if end is None or tid in (None, ""):
                continue
            if any(abs(end - e) <= TOLERANCE for e in ends):
                candidates.setdefault(int(tid), []).append(p)
                seen_ends.append(end)
        fetched = 0
        for tid, rows in candidates.items():
            if tid in self.topics:
                continue
            if fetched >= MAX_DETAILS:
                break
            fetched += 1
            info = self._resolve(tid, rows)
            if info is not None:
                self.topics[tid] = info
        changes, matched = [], set()
        for bet in todo:
            ratio = self._ratio_for(bet)
            if ratio is None:
                continue
            matched.add(bet["id"])
            change = self.ledger.apply_official(bet["id"], ratio)
            if change:
                changes.append(change)
        if complete:
            stale = [b["id"] for b in todo if b["id"] not in matched and bet_end(b) < now - GIVE_UP_AFTER
                     and not any(abs(bet_end(b) - e) <= TOLERANCE for e in seen_ends)]
            self.ledger.mark_unverifiable(stale)
        return changes

    def _ratio_for(self, bet: dict) -> float | None:
        start, end, length = int(bet["ronde_mulai_epoch"]), bet_end(bet), int(bet.get("durasi") or 300)
        for info in self.topics.values():
            if abs(info["end"] - end) > TOLERANCE:
                continue
            if info["start"] is not None:
                if abs(info["start"] - start) > TOLERANCE:
                    continue
            elif not looks_like_duration(info["topic"], length) and any(
                    looks_like_duration(info["topic"], d) for d in (300, 900, 3600)):
                continue                       # tanpa waktu mulai: judul menyebut durasi lain
            if not is_asset_topic(info["topic"], str(bet.get("aset") or "BTC")):
                continue
            ratio = info["ratios"].get(bet["sisi"])
            if ratio is not None:
                return ratio
        return None

    def _positions(self, wallet: str, oldest_end: float, now: float) -> tuple[list[dict], bool]:
        """Riwayat posisi selesai sejak sehari sebelum ronde tertua yang belum dicek. (baris, lengkap?)"""
        rows: list[dict] = []
        offset, pages = 0, 0
        while pages < MAX_PAGES:
            dates = (_date(oldest_end - 86400), _date(now)) if self.dated else (None, None)
            try:
                page, total = self.api.settled_positions(wallet, dates[0], dates[1], offset=offset, limit=100)
            except AutoTradeError as exc:
                if self.dated:
                    self.dated = False          # coba sekali lagi tanpa filter tanggal
                    continue
                self.last_error = str(exc)
                return rows, False
            pages += 1
            rows.extend(page)
            offset += len(page)
            if not page or offset >= total:
                self.last_error = ""
                return rows, True
        return rows, False

    def _resolve(self, topic_id: int, rows: list[dict]) -> dict | None:
        """Bayaran resmi per lembar tiap sisi satu market (None = belum resolved / tidak terbaca)."""
        detail, failed = {}, False
        try:
            detail = self.api.detail(topic_id) or {}
        except AutoTradeError as exc:
            self.last_error, failed = str(exc), True
        ratios = payout_ratios(detail) if detail else None
        if ratios is None and failed:
            # cadangan bila detail market tidak bisa dibaca: dari posisi (claimAmount / shares)
            ratios = {}
            for p in rows:
                side, ratio = outcome_side(str(p.get("outcomeName") or "")), position_ratio(p)
                if side and ratio is not None:
                    ratios[side] = ratio
            ratios = ratios or None
        if ratios is None:
            return None
        first = rows[0] if rows else {}
        markets = detail.get("markets") or [{}]
        topic = {"title": " ".join(str(x) for x in (detail.get("title"), first.get("marketTopicTitle"),
                                                     first.get("marketTitle")) if x),
                 "slug": detail.get("slug") or "", "question": markets[0].get("question") or ""}
        end = to_seconds(detail.get("endDate")) or to_seconds(first.get("endDate"))
        if end is None:
            return None
        return {"start": to_seconds(detail.get("startDate")), "end": end, "ratios": ratios, "topic": topic}


# ---------------------------------------------------------------------------------- audit (btc5m-hasil)
def _amount(value) -> float | None:
    """Angka USDT/lembar dari API (desimal biasa atau wei 18 desimal)."""
    from .autotrade import from_wei, to_float

    number = to_float(value)
    if number is not None and number > 1e12:
        return from_wei(value)
    return number


def topic_asset(topic: dict) -> str | None:
    """Aset yang disebut judul market (BTC, ETH, QQQ, ...)."""
    from .assets import KNOWN

    for name in KNOWN:
        if is_asset_topic(topic, name):
            return name
    return None


def rule_side(start_price: float | None, end_price: float | None, length: int | None = None) -> str | None:
    """Hasil menurut aturan market: NAIK bila akhir > awal, TURUN bila lebih rendah, SERI bila persis sama
    (market 1 jam: persis sama = NAIK)."""
    if start_price is None or end_price is None:
        return None
    return round_result(start_price, end_price, length or ROUND_SECONDS)


STALE_GAP = 0.0005     # harga resmi beda > 0,05% dari pasar Binance (BTC ±$23)
STALE_MOVE = 0.0002    # pasar bergerak > 0,02% tetapi harga awal & akhir resmi sama persis


def stale_official(start_price: float | None, end_price: float | None,
                   spot_start: float | None, spot_end: float | None) -> bool:
    """Data harga resmi janggal/macet menurut harga pasar Binance di detik yang sama."""
    if None in (start_price, end_price, spot_start, spot_end) or not spot_start:
        return False
    if start_price == end_price and abs(spot_end - spot_start) > spot_start * STALE_MOVE:
        return True
    return max(abs(start_price - spot_start), abs(end_price - spot_end)) > spot_start * STALE_GAP


def official_side(ratios: dict[str, float] | None) -> str | None:
    if not ratios:
        return None
    paid = [side for side, r in ratios.items() if r > 0.001]
    if len(paid) > 1:
        return "SERI"
    return paid[0] if paid else None


def audit(api, wallet: str, since: float, now: float | None = None, rest=None,
          max_topics: int = 300, progress: Callable[[str], None] | None = None) -> list[dict]:
    """Semua ronde (market) tempat wallet punya posisi yang sudah selesai sejak ``since``: harga awal & akhir
    resmi (variantData), hasil menurut aturan, hasil yang dibayar, harga spot Binance (kripto), dan berapa
    yang dibayar vs seharusnya untuk tiap posisi. Hanya membaca, tidak mengubah apa pun."""
    from .assets import info as asset_info
    from .autotrade import from_wei, to_float

    now = now if now is not None else time.time()
    rows: list[dict] = []
    offset = 0
    for _ in range(MAX_PAGES * 3):
        page, total = api.settled_positions(wallet, _date(since - 86400), _date(now), offset=offset, limit=100)
        rows.extend(page)
        offset += len(page)
        if not page or offset >= total:
            break
    topics: dict[int, list[dict]] = {}
    for p in rows:
        end, tid = to_seconds(p.get("endDate")), p.get("marketTopicId")
        if tid in (None, "") or (end is not None and end < since):
            continue
        topics.setdefault(int(tid), []).append(p)
    out = []
    for n, (tid, plist) in enumerate(sorted(topics.items(), key=lambda kv: to_seconds(kv[1][0].get("endDate")) or 0)):
        if n >= max_topics:
            break
        if progress and n and n % 20 == 0:
            progress(f"  ... {n}/{min(len(topics), max_topics)} market dibaca")
        try:
            detail = api.detail(tid) or {}
        except AutoTradeError as exc:
            detail = {"_error": str(exc)}
        variant = detail.get("variantData") or {}
        first = plist[0]
        topic = {"title": " ".join(str(x) for x in (detail.get("title"), first.get("marketTopicTitle")) if x)}
        start = to_seconds(detail.get("startDate"))
        end = to_seconds(detail.get("endDate")) or to_seconds(first.get("endDate"))
        start_price, end_price = to_float(variant.get("startPrice")), to_float(variant.get("endPrice"))
        if start_price is not None and start_price > 1e12:
            start_price = from_wei(variant.get("startPrice"))
        if end_price is not None and end_price > 1e12:
            end_price = from_wei(variant.get("endPrice"))
        ratios = payout_ratios(detail) if detail else None
        if ratios is None:
            fallback = {}
            for p in plist:
                side, ratio = outcome_side(str(p.get("outcomeName") or "")), position_ratio(p)
                if side and ratio is not None:
                    fallback[side] = ratio
            ratios = fallback or None
        asset = topic_asset(topic)
        length = int(end - start) if start and end else None
        expected, paid_side = rule_side(start_price, end_price, length), official_side(ratios)
        row = {"topic_id": tid, "title": topic["title"], "asset": asset, "start": start, "end": end, "length": length,
               "start_price": start_price, "end_price": end_price, "price_feed": " ".join(
                   str(variant.get(k) or "") for k in ("priceFeedProvider", "priceFeedSymbol")).strip(),
               "rule": expected, "official": paid_side, "ratios": ratios or {},
               "status": detail.get("status"), "error": detail.get("_error"),
               "anomaly": bool(expected and paid_side and expected != paid_side),
               "spot_start": None, "spot_end": None, "spot_rule": None, "positions": []}
        if rest is not None and asset and start and end:
            try:
                meta = asset_info(asset)
                if not meta.relative:
                    row["spot_start"] = rest.strike_for_round(meta.symbol, int(start), length)
                    row["spot_end"] = rest.final_for_round(meta.symbol, int(end), length)
                    row["spot_rule"] = rule_side(row["spot_start"], row["spot_end"], length)
            except Exception:  # noqa: BLE001 - harga spot hanya pembanding
                pass
        row["stale"] = stale_official(start_price, end_price, row["spot_start"], row["spot_end"])
        market = row["spot_rule"]
        row["market_mismatch"] = bool(row["stale"] and market and paid_side and market != paid_side
                                      and not row["anomaly"])
        for p in plist:
            side = outcome_side(str(p.get("outcomeName") or ""))
            shares, cost = _amount(p.get("shares")), _amount(p.get("totalCost"))
            ratio = (ratios or {}).get(side) if side else None
            paid = shares * ratio if shares is not None and ratio is not None else _amount(p.get("claimAmount"))
            fair = None
            if shares is not None and expected and side:
                fair = shares * (1.0 if expected == side else 0.5 if expected == "SERI" else 0.0)
            fair_market = None
            if shares is not None and market and side:
                fair_market = shares * (1.0 if market == side else 0.5 if market == "SERI" else 0.0)
            row["positions"].append({"side": side, "shares": shares, "cost": cost, "paid": paid, "fair": fair,
                                     "fair_market": fair_market,
                                     "claim": _amount(p.get("claimAmount")),
                                     "final_outcome": p.get("finalOutcome"), "is_winner": p.get("isWinner"),
                                     "redeem_status": p.get("redeemStatus")})
        out.append(row)
    return out


def _usd(v: float | None, sign: bool = False) -> str:
    if v is None:
        return "–"
    text = f"${abs(v):,.2f}"
    if v < 0:
        return "−" + text
    return ("+" + text) if sign and v > 0 else text


def _price(v: float | None) -> str:
    return "–" if v is None else f"{v:,.2f}"


def format_audit(rows: list[dict], zone=None, show_all: bool = False, hours: float | None = None) -> str:
    """Laporan btc5m-hasil: ronde Seri / tidak sesuai aturan (atau semua) + ringkasan kekurangan bayar."""
    def clock(ts: float | None, fmt: str) -> str:
        if not ts:
            return "?"
        return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(zone).strftime(fmt)

    tz = ""
    if zone is not None:
        delta = zone.utcoffset(None)
        hours_off = delta.total_seconds() / 3600 if delta is not None else 0
        tz = " WIB" if hours_off == 7 else f" UTC{hours_off:+g}"
    draws = [r for r in rows if r["official"] == "SERI"]
    bad = [r for r in rows if r["anomaly"]]
    stale = [r for r in rows if r.get("market_mismatch")]
    lines = [f"HASIL RESMI BINANCE · {len(rows)} ronde dengan posisi Anda"
             + (f" ({hours:g} jam terakhir)" if hours else ""),
             "Aturan market: NAIK bila harga akhir > harga awal, TURUN bila lebih rendah, 50-50 (Seri) HANYA bila",
             "persis sama. Sumber resmi: Chainlink (mid-price order book Binance), lihat \"Aturan-aturan\" di app.", ""]
    shown = rows if show_all else [r for r in rows if r["anomaly"] or r.get("market_mismatch")
                                   or r["official"] == "SERI"]
    if not shown:
        lines.append("Tidak ada ronde Seri atau yang tidak sesuai aturan. ✓")
    short_total = 0.0
    for r in shown:
        length = r.get("length")
        tf = {300: "5m", 900: "15m", 3600: "1h"}.get(length or 0, f"{(length or 0) // 60}m")
        mark = ("⚠️ TIDAK SESUAI ATURAN" if r["anomaly"] else "⚠️ DATA RESMI MACET" if r.get("market_mismatch")
                else "½ SERI" if r["official"] == "SERI" else "✓")
        lines.append(f"{mark} · {clock(r['start'], '%d-%m %H:%M')}–{clock(r['end'], '%H:%M')}{tz} · "
                     f"{r.get('asset') or '?'} {tf} · topik {r['topic_id']}")
        if r["start_price"] is not None and r["end_price"] is not None:
            diff = r["end_price"] - r["start_price"]
            lines.append(f"   Harga resmi di Binance: awal {_price(r['start_price'])} → akhir {_price(r['end_price'])} "
                         f"({diff:+,.2f}) = menurut aturan {r['rule']}")
        else:
            lines.append("   Harga resmi di Binance: tidak ada di data market")
        if r.get("spot_rule"):
            lines.append(f"   Harga spot Binance:     awal {_price(r['spot_start'])} → akhir {_price(r['spot_end'])} "
                         f"= {r['spot_rule']}")
        if r.get("stale") and r["start_price"] is not None and r.get("spot_start") is not None:
            gap_a = r["start_price"] - r["spot_start"]
            gap_b = r["end_price"] - r["spot_end"]
            lines.append(f"   ⚠️ Data resmi janggal: beda {gap_a:+,.2f} (awal) / {gap_b:+,.2f} (akhir) dari pasar Binance"
                         + ("; awal = akhir PERSIS sama -> data harga resmi kemungkinan macet" if
                            r["start_price"] == r["end_price"] else ""))
            lines.append(f"      Aturan: bila data Chainlink tidak bisa dipakai -> konsensus sumber tepercaya "
                         f"(pasar: {r['spot_rule']})")
        ratios = " / ".join(f"{s} {v:g}" for s, v in sorted(r["ratios"].items()))
        lines.append(f"   Dibayar Binance: {r['official'] or 'belum selesai'}" + (f" ({ratios} per lembar)" if ratios else "")
                     + (f" · error: {r['error']}" if r.get("error") else ""))
        for p in r["positions"]:
            cost, paid, fair = p["cost"], p["paid"], p["fair"]
            text = (f"   Posisi Anda: {p['side'] or '?'} {p['shares'] or 0:,.2f} lembar, modal {_usd(cost)}, "
                    f"dibayar {_usd(paid)}")
            if cost is not None and paid is not None:
                text += f" ({_usd(paid - cost, True)})"
            if r["anomaly"] and fair is not None and paid is not None:
                short = fair - paid
                short_total += short
                text += f"; sesuai aturan seharusnya {_usd(fair)} -> selisih {_usd(short, True)}"
            elif r.get("market_mismatch") and p.get("fair_market") is not None and paid is not None:
                short = p["fair_market"] - paid
                short_total += short
                text += f"; sesuai harga pasar seharusnya {_usd(p['fair_market'])} -> selisih {_usd(short, True)}"
            lines.append(text)
        lines.append("")
    lines.append(f"Ringkasan: {len(rows)} ronde · {len(draws)} Seri · {len(bad)} tidak sesuai aturan · "
                 f"{len(stale)} data resmi macet"
                 + (f" · selisih bayar {_usd(short_total, True)}" if bad or stale else ""))
    if bad or stale:
        lines += ["Ronde bertanda ⚠️: dibayar berbeda dari aturan atau dari harga pasar Binance karena data harga",
                  "resmi janggal. Kirim daftar ini + screenshot market ke Customer Service Binance (chat di app) dan",
                  "minta peninjauan / kompensasi."]
    return "\n".join(lines)
