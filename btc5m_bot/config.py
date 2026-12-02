"""Pengaturan bawaan bot."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class Settings:
    symbol: str = "BTCUSDT"
    round_seconds: int = 300

    # --- aturan tembakan ---
    min_prob: float = 0.97      # hanya tembak bila peluang sisi terkuat >= ini
    window_start: float = 20.0  # mulai cari tembakan saat sisa waktu <= detik ini
    window_end: float = 3.0     # jangan tembak bila sisa waktu < detik ini (order bisa telat)

    # --- penjaga lonjakan (jump guard) ---
    # Tembak hanya bila jarak harga ke target > guard_factor x gerakan TERBESAR yang pernah
    # terjadi dalam durasi yang sama (= sisa waktu) selama guard_lookback detik terakhir.
    # Backtest 14 hari: 0 kekalahan dari 1.883 sinyal (tanpa penjaga: 22 kalah dari 3.536).
    guard_factor: float = 1.0   # 0 = penjaga mati
    guard_lookback: int = 1800

    # --- setelah sinyal ---
    cancel_prob: float = 0.90   # peringatan BATAL bila peluang sisi sinyal turun di bawah ini

    # --- model ---
    df: float = 4.0             # ekor tebal Student-t; makin kecil makin hati-hati
    half_life_fast: float = 60.0
    half_life_slow: float = 900.0
    vol_floor: float = 2e-6

    # --- biaya & margin keamanan ---
    fee: float = 0.0            # biaya per kemenangan (proporsi), mis. 0.02 = 2%
    margin: float = 0.01        # margin keamanan saat menghitung harga maksimal

    def to_dict(self) -> dict:
        data = asdict(self)
        data["df"] = "normal" if data["df"] == float("inf") else data["df"]
        return data
