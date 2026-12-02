"""Model peluang: seberapa mungkin harga akhir ronde >= target.

Inti idenya:
  * jarak harga sekarang ke target diukur dalam satuan "gerak wajar" yang masih
    mungkin terjadi di sisa waktu (volatilitas x akar sisa detik);
  * volatilitas diukur dari return per detik dengan dua EWMA (cepat & lambat)
    dan diambil yang LEBIH BESAR, supaya bot tetap waspada saat pasar tiba-tiba
    liar maupun sesaat setelah pasar liar mereda;
  * ekor distribusi dibuat tebal (Student-t) karena BTC sering melompat
    lebih jauh daripada yang diperkirakan distribusi normal.
"""

from __future__ import annotations

import math
from collections import deque
from itertools import islice

from .stats import student_t_cdf


class VolEstimator:
    """Estimasi volatilitas log-return per detik (EWMA ganda, bias-corrected)."""

    def __init__(self, half_life_fast: float = 60.0, half_life_slow: float = 900.0,
                 floor: float = 2e-6) -> None:
        if half_life_fast <= 0 or half_life_slow <= 0:
            raise ValueError("half-life harus > 0")
        self._lam_fast = 0.5 ** (1.0 / half_life_fast)
        self._lam_slow = 0.5 ** (1.0 / half_life_slow)
        self.floor = floor
        self._sum_fast = self._w_fast = 0.0
        self._sum_slow = self._w_slow = 0.0
        self.samples = 0
        self.last_price: float | None = None
        self.last_ts: int | None = None

    def update_return(self, log_return: float, dt: float = 1.0) -> None:
        if dt <= 0:
            return
        sample = log_return * log_return / dt
        lf = self._lam_fast ** dt
        ls = self._lam_slow ** dt
        self._sum_fast = lf * self._sum_fast + (1.0 - lf) * sample
        self._w_fast = lf * self._w_fast + (1.0 - lf)
        self._sum_slow = ls * self._sum_slow + (1.0 - ls) * sample
        self._w_slow = ls * self._w_slow + (1.0 - ls)
        self.samples += 1

    def update(self, ts: int, price: float) -> None:
        """Masukkan harga sampel per detik. ``ts`` adalah detik epoch (bilangan bulat)."""
        if price <= 0:
            return
        if self.last_price is not None and self.last_ts is not None and ts > self.last_ts:
            self.update_return(math.log(price / self.last_price), ts - self.last_ts)
        if self.last_ts is None or ts > self.last_ts:
            self.last_price = price
            self.last_ts = ts

    def sigma_fast(self) -> float:
        return math.sqrt(self._sum_fast / self._w_fast) if self._w_fast > 0 else 0.0

    def sigma_slow(self) -> float:
        return math.sqrt(self._sum_slow / self._w_slow) if self._w_slow > 0 else 0.0

    def sigma(self) -> float:
        """Volatilitas per detik (log-return) yang dipakai model: max(cepat, lambat, floor)."""
        return max(self.sigma_fast(), self.sigma_slow(), self.floor)

    @property
    def ready(self) -> bool:
        return self.samples >= 60


def prob_up(price: float, strike: float, secs_left: float, sigma_per_sec: float,
            df: float = 4.0) -> float:
    """Peluang harga akhir > target.

    ``df`` = derajat kebebasan Student-t (harus > 2). ``math.inf`` = distribusi normal.
    """
    if price <= 0 or strike <= 0:
        raise ValueError("harga harus > 0")
    if secs_left <= 0 or sigma_per_sec <= 0:
        if price > strike:
            return 1.0
        if price < strike:
            return 0.0
        return 0.5
    spread = sigma_per_sec * math.sqrt(secs_left)
    distance = math.log(price / strike)
    if math.isinf(df):
        scale = spread
    else:
        if df <= 2:
            raise ValueError("df harus > 2 (atau inf)")
        # Skala t disesuaikan supaya variansnya sama dengan spread^2.
        scale = spread * math.sqrt((df - 2.0) / df)
    return student_t_cdf(distance / scale, df)


def expected_move_usd(price: float, sigma_per_sec: float, secs_left: float) -> float:
    """Gerak harga wajar (1 standar deviasi) dalam USD untuk sisa waktu."""
    return price * sigma_per_sec * math.sqrt(max(secs_left, 0.0))


class PriceHistory:
    """Harga per detik (log) untuk penjaga lonjakan.

    Setiap detik menyimpan harga TERAKHIR pada detik itu (sama seperti close candle 1 detik).
    Detik yang terlewat diisi harga sebelumnya.
    """

    def __init__(self, capacity: int = 4000) -> None:
        self._logp: deque[float] = deque(maxlen=capacity)
        self.last_ts: int | None = None

    def __len__(self) -> int:
        return len(self._logp)

    def add(self, ts: int, price: float) -> None:
        if price <= 0:
            return
        value = math.log(price)
        if self.last_ts is None:
            self._logp.append(value)
            self.last_ts = ts
            return
        if ts < self.last_ts:
            return
        if ts == self.last_ts:
            self._logp[-1] = value
            return
        gap = min(ts - self.last_ts - 1, self._logp.maxlen or 0)
        last = self._logp[-1]
        for _ in range(gap):
            self._logp.append(last)
        self._logp.append(value)
        self.last_ts = ts

    def change(self, seconds: int) -> float | None:
        """Perubahan log-harga selama ``seconds`` detik terakhir."""
        if len(self._logp) <= seconds:
            return None
        return self._logp[-1] - self._logp[-1 - seconds]

    def max_move(self, tau: float, lookback: int) -> float | None:
        """Gerakan log-harga terbesar dalam ``tau`` detik selama ``lookback`` detik terakhir.

        None bila data belum cukup (butuh minimal seperempat lookback).
        """
        return max_move(list(islice(self._logp, max(0, len(self._logp) - lookback - 1), None)),
                        tau, min_points=max(60, lookback // 4))


def max_move(logp: list[float], tau: float, min_points: int = 60) -> float | None:
    """Nilai maksimum |logp[i] - logp[i - tau]| pada daftar ``logp`` (per detik)."""
    step = max(1, int(math.ceil(tau)))
    if len(logp) < step + min_points:
        return None
    return max(abs(a - b) for a, b in zip(islice(logp, step, None), logp))
