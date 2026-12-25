"""Peluang UP untuk ronde 5 menit yang diselesaikan dengan rata-rata 60 detik (TWAP).

Aturan market: UP menang bila TWAP di akhir ronde >= TWAP di awal ronde. Yang
menentukan hasil adalah rata-rata 60 detik terakhir, bukan harga pada detik akhir.
Jadi di menit terakhir sebagian hasil sudah "terkunci" dan bisa dihitung.

Konvensi data: closes[s] = harga terakhir selama detik s (epoch, bilangan bulat),
minutes[m] = (open, high, low, close) untuk menit yang dimulai pada detik m.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

ROUND = 300  # panjang ronde (detik)
TWAP = 60    # panjang jendela rata-rata (detik)

DOF = 6              # ekor tebal: harga BTC sering melompat
SHORT_WINDOW = 300   # volatilitas pendek: return 5 detik selama 5 menit
SHORT_STEP = 5
LONG_WINDOW = 60     # volatilitas panjang: 60 candle 1 menit
SHORT_WEIGHT = 0.3
MIN_VARIANCE = 1e-11  # lantai agar pasar yang diam tidak menghasilkan peluang 0% / 100%

# Harga acuan bot (Binance/MEXC) tidak persis sama dengan feed Chainlink yang
# dipakai untuk penyelesaian. Selisih perubahannya dianggap bersimpangan 0,6 bps.
SOURCE_NOISE = 0.6e-4

# Pengali simpangan baku per sisa detik. Dicocokkan dengan `backtest.py --cocokkan`
# pada 21 Nov - 12 Des 2026, lalu diuji pada 13 - 24 Des 2026 (hasilnya di README).
SCALE = ((20, 0.65), (30, 0.75), (45, 0.75), (60, 0.8), (90, 0.85),
         (120, 0.85), (180, 0.95), (240, 1.05), (285, 1.05))


@dataclass(frozen=True)
class Estimate:
    target: float    # TWAP di awal ronde ("To Beat")
    price: float     # harga detik terakhir
    twap: float      # TWAP 60 detik saat ini
    expected: float  # perkiraan TWAP di akhir ronde
    left: int        # sisa detik
    p_up: float


def round_start(now: float) -> int:
    return int(now) // ROUND * ROUND


def twap(closes, end: int) -> float | None:
    """Rata-rata 60 detik yang berakhir tepat pada `end`, atau None bila ada detik kosong."""
    total = 0.0
    for second in range(end - TWAP, end):
        price = closes.get(second)
        if price is None:
            return None
        total += price
    return total / TWAP


def t_cdf(x: float, dof: int = DOF) -> float:
    """Distribusi kumulatif Student-t (derajat bebas genap)."""
    cos2 = dof / (dof + x * x)
    term = series = 1.0
    for k in range(1, dof // 2):
        term *= (2 * k - 1) / (2 * k) * cos2
        series += term
    return 0.5 + 0.5 * x / math.sqrt(dof + x * x) * series


def horizon(left: int) -> float:
    """Berapa 'detik gerak acak' yang masih memengaruhi TWAP akhir."""
    n = min(left, TWAP)
    return max(left - TWAP, 0) + n * (n + 1) * (2 * n + 1) / 6 / TWAP**2


def scale(left: int, table=None) -> float:
    table = table or SCALE
    if left <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if left <= x1:
            return y0 + (y1 - y0) * (left - x0) / (x1 - x0)
    return table[-1][1]


def variance(closes, minutes, now: int) -> float | None:
    """Varians return per detik: campuran 5 menit terakhir dan 60 menit terakhir."""
    total = 0.0
    for second in range(now - SHORT_WINDOW, now):
        a, b = closes.get(second - SHORT_STEP), closes.get(second)
        if a is None or b is None:
            return None
        total += math.log(b / a) ** 2
    short = total / SHORT_WINDOW / SHORT_STEP

    total = count = 0
    last = now // 60 * 60
    for minute in range(last - LONG_WINDOW * 60, last, 60):
        candle = minutes.get(minute)
        if candle:  # Garman-Klass: memakai high/low, jadi cukup 60 candle
            o, h, l, c = candle
            total += 0.5 * math.log(h / l) ** 2 - (2 * math.log(2) - 1) * math.log(c / o) ** 2
            count += 1
    if count < LONG_WINDOW // 2:
        return None
    long = total / count / 60
    return max(SHORT_WEIGHT * short + (1 - SHORT_WEIGHT) * long, MIN_VARIANCE)


def estimate(closes, minutes, start: int, now: int, table=None, noise=SOURCE_NOISE) -> Estimate | None:
    """Peluang UP untuk ronde yang dimulai pada `start`, dilihat pada detik `now`.

    Hanya memakai data sebelum `now`. None berarti datanya belum lengkap.
    """
    left = start + ROUND - now
    if not 0 <= left <= ROUND:
        return None
    target, current, price = twap(closes, start), twap(closes, now), closes.get(now - 1)
    per_second = variance(closes, minutes, now)
    if None in (target, current, price, per_second):
        return None

    if left >= TWAP:
        expected = price
    else:  # sebagian jendela penyelesaian sudah lewat, nilainya pasti
        locked = sum(closes[s] for s in range(start + ROUND - TWAP, now))
        expected = (locked + left * price) / TWAP

    sd = math.sqrt(per_second * horizon(left) * scale(left, table) ** 2 + noise**2)
    return Estimate(target, price, current, expected, left, t_cdf(math.log(expected / target) / sd))
