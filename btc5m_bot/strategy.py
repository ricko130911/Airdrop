"""Aturan kapan bot memberi sinyal TEMBAK."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings

NAIK = "NAIK"
TURUN = "TURUN"

TEMBAK = "TEMBAK"   # sinyal masuk
TUNGGU = "TUNGGU"   # belum masuk jendela tembak
LEWATI = "LEWATI"   # tidak cukup yakin / sudah terlalu mepet


@dataclass(frozen=True)
class Decision:
    action: str
    side: str
    prob: float        # peluang menang untuk ``side``
    p_up: float
    max_price: float   # harga/peluang maksimal di app yang masih layak dibeli (0..1)
    reason: str


def max_fair_price(prob: float, fee: float, margin: float) -> float:
    """Harga maksimal yang masih menguntungkan.

    Membeli 1 lembar di harga ``q`` memberi $1 bila menang. Nilai harapan per
    lembar = prob x (1 - fee) - q. Jadi beli hanya bila q < prob x (1 - fee) - margin.
    """
    return max(0.0, prob * (1.0 - fee) - margin)


def expected_profit(prob: float, price: float, fee: float = 0.0) -> float:
    """Keuntungan harapan per $1 modal bila membeli di harga ``price`` (0..1)."""
    if price <= 0:
        raise ValueError("harga harus > 0")
    return prob * (1.0 - fee) / price - 1.0


def decide(p_up: float, secs_left: float, cfg: Settings) -> Decision:
    side = NAIK if p_up >= 0.5 else TURUN
    prob = p_up if side == NAIK else 1.0 - p_up
    max_price = max_fair_price(prob, cfg.fee, cfg.margin)

    if secs_left > cfg.window_start:
        return Decision(TUNGGU, side, prob, p_up, max_price,
                        f"menunggu sisa waktu <= {cfg.window_start:.0f} detik")
    if secs_left < cfg.window_end:
        return Decision(LEWATI, side, prob, p_up, max_price,
                        f"terlalu mepet (< {cfg.window_end:.0f} detik), order bisa tidak masuk")
    if prob >= cfg.min_prob:
        return Decision(TEMBAK, side, prob, p_up, max_price,
                        f"peluang {prob:.2%} >= batas {cfg.min_prob:.2%}")
    return Decision(LEWATI, side, prob, p_up, max_price,
                    f"peluang {prob:.2%} < batas {cfg.min_prob:.2%}")
