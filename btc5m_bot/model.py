"""Model peluang: seberapa mungkin harga akhir ronde >= target.

Inti idenya:
  * jarak harga sekarang ke target diukur dalam satuan "gerak wajar" yang masih
    mungkin terjadi di sisa waktu (volatilitas x akar sisa detik);
  * volatilitas diukur dari return per detik dengan dua EWMA (cepat & lambat)
    dan diambil yang LEBIH BESAR, supaya bot tetap waspada saat pasar tiba-tiba
    liar maupun sesaat setelah pasar liar mereda;
  * ekor distribusi dibuat tebal (Student-t) karena BTC sering melompat
    lebih jauh daripada yang diperkirakan distribusi normal;
  * di ronde 5 menit kripto volatilitasnya dikoreksi menurut sisa waktu dan
    menurut sepi/liarnya pasar dibanding biasanya (``calibrated_sigma``).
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


class MinuteVol:
    """Volatilitas "biasanya" (paruh 6 jam) dari return per menit, dalam satuan per detik.

    ``VolEstimator`` hanya melihat ±15 menit terakhir. Pembanding ini menjawab: pasar sekarang lebih
    sepi atau lebih liar daripada biasanya? (dipakai ``calibrated_sigma``)"""

    def __init__(self, half_life_minutes: float = 360.0, min_samples: int = 120) -> None:
        self._lam = 0.5 ** (1.0 / half_life_minutes)
        self.min_samples = min_samples
        self.samples = 0
        self._sum = self._w = 0.0
        self._minute: int | None = None              # menit berjalan dan harga terakhirnya
        self._price = 0.0
        self._closed: tuple[int, float] | None = None    # menit terakhir yang selesai, harga penutupnya

    def update(self, ts: float, price: float) -> None:
        """Masukkan harga pada detik ``ts``; satu sampel dihitung tiap menit selesai."""
        minute = int(ts) // 60
        if price <= 0 or (self._minute is not None and minute < self._minute):
            return
        if self._minute is not None and minute > self._minute:
            if self._closed is not None:
                span = self._minute - self._closed[0]
                r = math.log(self._price / self._closed[1])
                lam = self._lam ** span
                self._sum = lam * self._sum + (1.0 - lam) * r * r / (60.0 * span)
                self._w = lam * self._w + (1.0 - lam)
                self.samples += span
            self._closed = (self._minute, self._price)
        self._minute, self._price = minute, price

    def sigma(self) -> float | None:
        """None selama datanya belum cukup."""
        if self.samples < self.min_samples or self._sum <= 0:
            return None
        return math.sqrt(self._sum / self._w)


# Koreksi volatilitas ronde 5 & 15 menit kripto: konstanta, ln(sisa detik / 60), ln(volatilitas / biasanya).
# Dari 45 hari data per detik BTC & ETH (25.892 ronde). Tanpa koreksi model terlalu yakin di awal jendela
# dan saat pasar sepi (nyata 2-3 poin lebih rendah), kurang yakin di 30 detik terakhir dan saat liar.
# Dilatih di satu koin/30 hari, diuji di koin lain/15 hari sisanya: selisih model vs nyata tinggal < 1 poin.
# Angka yang sama juga memperbaiki ronde 15 menit di data uji, tetapi memperburuk ronde 1 jam (tidak dipakai).
CALIBRATION = (0.05, -0.10, 0.22)


def calibrated_sigma(sigma: float, usual: float | None, secs_left: float) -> float:
    """Volatilitas yang dipakai model di ronde 5 & 15 menit kripto. ``usual``: ``MinuteVol.sigma()``;
    selama belum siap volatilitasnya tidak diubah."""
    if not usual or sigma <= 0 or secs_left <= 0:
        return sigma
    a, b, c = CALIBRATION
    left = min(max(secs_left, 10.0), 300.0)          # di bawah 10 detik tidak diuji
    factor = math.exp(a + b * math.log(left / 60.0) + c * math.log(sigma / usual))
    return sigma / min(max(factor, 0.6), 1.7)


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
