"""Pengaturan bawaan bot."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Settings:
    symbol: str = "BTCUSDT"
    round_seconds: int = 300

    # --- aturan tembakan ---
    min_prob: float = 0.97      # hanya tembak bila peluang sisi terkuat >= ini
    window_start: float = 20.0  # mulai cari tembakan saat sisa waktu <= detik ini
    window_end: float = 3.0     # jangan tembak bila sisa waktu < detik ini (order bisa telat)

    # --- model ---
    df: float = 4.0             # ekor tebal Student-t; makin kecil makin hati-hati
    half_life_fast: float = 60.0
    half_life_slow: float = 900.0
    vol_floor: float = 2e-6

    # --- biaya & margin keamanan ---
    fee: float = 0.0            # biaya per kemenangan (proporsi), mis. 0.02 = 2%
    margin: float = 0.01        # margin keamanan saat menghitung harga maksimal
