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
    guard_ratio: float | None = None   # jarak ke target / lonjakan terbesar (>= faktor = aman)


def fmt_prob(prob: float) -> str:
    """Format peluang tanpa membulatkan menjadi 100% (yang menyesatkan)."""
    if 0.99995 <= prob < 1.0:
        return ">99.99%"
    return f"{prob:.2%}"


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


def decide(p_up: float, secs_left: float, cfg: Settings, distance: float | None = None,
           max_move: float | None = None) -> Decision:
    """Putuskan TEMBAK / TUNGGU / LEWATI.

    ``distance`` = |ln(harga / target)|; ``max_move`` = gerakan log terbesar dalam durasi
    sisa waktu selama ``cfg.guard_lookback`` detik terakhir (lihat PriceHistory.max_move).
    """
    side = NAIK if p_up >= 0.5 else TURUN
    prob = p_up if side == NAIK else 1.0 - p_up
    max_price = max_fair_price(prob, cfg.fee, cfg.margin)
    ratio = None
    if distance is not None and max_move:
        ratio = distance / max_move

    def make(action: str, reason: str) -> Decision:
        return Decision(action, side, prob, p_up, max_price, reason, ratio)

    if secs_left > cfg.window_start:
        return make(TUNGGU, f"menunggu sisa waktu <= {cfg.window_start:.0f} detik")
    if secs_left < cfg.window_end:
        return make(LEWATI, f"terlalu mepet (< {cfg.window_end:.0f} detik), order bisa tidak masuk")
    if prob < cfg.min_prob:
        return make(LEWATI, f"peluang {fmt_prob(prob)} < batas {cfg.min_prob:.2%}")
    if cfg.guard_factor > 0:
        if distance is None or max_move is None:
            return make(LEWATI, "data lonjakan 30 menit terakhir belum cukup")
        if distance < cfg.guard_factor * max_move:
            return make(LEWATI, f"jarak ke target baru {ratio:.0%} dari lonjakan {int(secs_left + 0.999)} "
                                f"detik terbesar dalam {cfg.guard_lookback // 60} menit terakhir "
                                f"(butuh >= {cfg.guard_factor:.0%})")
    return make(TEMBAK, f"peluang {fmt_prob(prob)} >= {cfg.min_prob:.2%}"
                + (f", jarak {ratio:.0%} dari lonjakan terbesar" if ratio is not None else ""))
