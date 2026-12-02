"""Ukur ping (waktu tempuh) dari server ini ke Binance."""

from __future__ import annotations

import time

import requests

TARGETS = (
    ("data", "https://data-api.binance.vision/api/v3/ping"),   # harga & candle
    ("api", "https://api.binance.com/api/v3/ping"),            # host API order prediksi
)


def measure(url: str, tries: int = 3, timeout: float = 4.0,
            session: requests.Session | None = None) -> float | None:
    """Waktu tempuh request HTTPS tercepat (ms), memakai koneksi yang sudah terbuka (keep-alive).

    Request pertama membuka koneksi (TCP + TLS) dan tidak dihitung, sehingga hasilnya
    mendekati waktu bolak-balik jaringan seperti `ping`.
    """
    sess = session or requests.Session()
    best = None
    try:
        sess.get(url, timeout=timeout)          # pemanasan: buka koneksi
        for _ in range(tries):
            t0 = time.perf_counter()
            sess.get(url, timeout=timeout)
            ms = (time.perf_counter() - t0) * 1000.0
            best = ms if best is None else min(best, ms)
    except requests.RequestException:
        return best
    finally:
        if session is None:
            sess.close()
    return best


def measure_all(tries: int = 3) -> dict[str, float | None]:
    with requests.Session() as sess:
        return {name: measure(url, tries=tries, session=sess) for name, url in TARGETS}


def grade(ms: float | None) -> str:
    if ms is None:
        return "gagal"
    if ms < 50:
        return "sangat baik"
    if ms < 150:
        return "baik"
    if ms < 400:
        return "lambat"
    return "sangat lambat"
