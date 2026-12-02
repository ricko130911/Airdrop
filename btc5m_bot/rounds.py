"""Pembagian waktu ronde 5 menit (sejajar jam: :00, :05, :10, ... UTC)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

ROUND_SECONDS = 300


def round_bounds(ts: float, length: int = ROUND_SECONDS) -> tuple[int, int]:
    """Kembalikan (awal, akhir) ronde yang sedang berjalan pada waktu ``ts`` (detik epoch)."""
    start = int(math.floor(ts / length) * length)
    return start, start + length


def seconds_left(ts: float, length: int = ROUND_SECONDS) -> float:
    _, end = round_bounds(ts, length)
    return end - ts


def parse_zone(text: str | None) -> timezone | None:
    """Ubah teks seperti "+7", "+07:00", "-3" menjadi timezone. None = zona waktu sistem."""
    if text is None or text.strip() == "":
        return None
    raw = text.strip().upper().replace("UTC", "").replace("GMT", "")
    if raw in ("", "Z"):
        return timezone.utc
    sign = -1 if raw.startswith("-") else 1
    raw = raw.lstrip("+-")
    if ":" in raw:
        hours, minutes = raw.split(":", 1)
    else:
        hours, minutes = raw, "0"
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    return timezone(sign * offset)


def fmt_time(ts: float, zone: timezone | None = None, with_date: bool = False) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(zone)
    return dt.strftime("%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S")


def fmt_time_ms(ts_ms: int, zone: timezone | None = None) -> str:
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(zone)
    return dt.strftime("%H:%M:%S.") + f"{ts_ms % 1000:03d}"


def fmt_countdown(seconds: float) -> str:
    seconds = max(0, int(math.ceil(seconds)))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"
