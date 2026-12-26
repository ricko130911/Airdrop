"""Pembagian waktu ronde 5 menit (sejajar jam: :00, :05, :10, ... UTC)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

ROUND_SECONDS = 300
# Durasi market yang didukung (ronde sejajar jam UTC: 5m di :00/:05/..., 15m di :00/:15/..., 1h tiap jam).
DURATIONS = {"5m": 300, "15m": 900, "1h": 3600}
DURATION_LABEL = {"5m": "5 Menit", "15m": "15 Menit", "1h": "1 Jam"}
CANDLE_SECONDS = 3600


def is_candle(seconds: int) -> bool:
    """Market 1 jam memakai CANDLE 1 jam Binance: target = harga buka, hasil = harga tutup, dan harga sama = NAIK
    (tidak ada seri). Market 5m/15m: harga tengah order book, harga sama = SERI. Dicek ke hasil resmi 654 ronde
    1 jam (BTC, ETH, BNB; 15-25 Des 2026): semuanya cocok, termasuk 4 ronde BNB yang harga buka = tutup."""
    return int(seconds) >= CANDLE_SECONDS


def round_result(strike: float, final: float, seconds: int = ROUND_SECONDS) -> str:
    """Hasil ronde menurut aturan market: "NAIK", "TURUN", atau "SERI" (kedua sisi dibayar separuh)."""
    if final == strike:
        return "NAIK" if is_candle(seconds) else "SERI"
    return "NAIK" if final > strike else "TURUN"


def tf_of(seconds: int) -> str:
    """300 -> '5m', 900 -> '15m', 3600 -> '1h' (lainnya: '<n>s')."""
    for name, sec in DURATIONS.items():
        if sec == int(seconds):
            return name
    return f"{int(seconds)}s"


def tf_label(seconds: int) -> str:
    """300 -> '5 Menit', 3600 -> '1 Jam'."""
    return DURATION_LABEL.get(tf_of(seconds), f"{int(seconds) // 60} Menit")


def parse_durations(text: str | None, fallback: str = "5m") -> list[str]:
    """'5m, 15m,1H,60m' -> ['5m', '15m', '1h'] (urutan dipertahankan, tanpa duplikat)."""
    alias = {"5": "5m", "5m": "5m", "5min": "5m", "15": "15m", "15m": "15m", "15min": "15m",
             "1h": "1h", "60": "1h", "60m": "1h", "1j": "1h", "1jam": "1h", "60min": "1h"}
    out: list[str] = []
    for part in (text or "").replace(" ", ",").split(","):
        key = part.strip().lower()
        if not key:
            continue
        if key not in alias:
            raise ValueError(f"durasi {part.strip()} belum didukung (pilihan: 5m, 15m, 1h)")
        if alias[key] not in out:
            out.append(alias[key])
    return out or [fallback]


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
