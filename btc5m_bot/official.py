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
        positions, complete = self._positions(wallet, min(bet_end(b) for b in todo), now)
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
