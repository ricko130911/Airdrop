"""Dari peluang menjadi keputusan: harga beli maksimum, ukuran, dan batas rugi."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import Config

UP, DOWN = "UP", "DOWN"


@dataclass(frozen=True)
class Decision:
    side: str = ""        # UP, DOWN, atau kosong bila jangan beli
    price: float = 0.0    # dolar per share
    shares: int = 0
    cost: float = 0.0     # total bayar termasuk biaya
    edge: float = 0.0     # perkiraan laba per share setelah biaya
    reason: str = ""


def cents(price: float) -> str:
    return f"{price * 100:.1f}¢"


def max_price(p: float, config: Config) -> float:
    """Harga tertinggi yang masih layak untuk sisi berpeluang `p`. 0 berarti jangan beli."""
    price = (p - config.margin / 100) / (1 + config.biaya_taker / 100)
    price = min(math.floor(price * 1000 + 1e-9) / 1000, config.harga_maks / 100)  # kelipatan 0,1 sen
    return price if price >= config.harga_min / 100 else 0.0


def size(p: float, price: float, balance: float, config: Config) -> int:
    """Jumlah share menurut Kelly sebagian, dibatasi persentase saldo."""
    cost = price * (1 + config.biaya_taker / 100)
    if not 0 < cost < 1 or p <= cost:
        return 0
    fraction = min(config.kelly * (p - cost) / (1 - cost), config.maks_persen / 100)
    return min(int(balance * fraction / cost + 1e-9), 10_000)


def decide(p_up: float, left: int, prices: dict, balance: float, today: float, config: Config) -> Decision:
    """Nilai harga yang terlihat di aplikasi, misalnya {"UP": 0.586, "DOWN": 0.43}."""
    if left < config.sisa_min:
        return Decision(reason=f"Sisa {left} dtk, terlalu mepet")
    if today <= -config.modal * config.rugi_harian / 100:
        return Decision(reason="Batas rugi harian tercapai, berhenti dulu")
    best = None
    for side, price in prices.items():
        p = p_up if side == UP else 1 - p_up
        edge = p - price * (1 + config.biaya_taker / 100)
        if best is None or edge > best[2]:
            best = (side, price, edge, p)
    if best is None:
        return Decision(reason="Belum ada harga")
    side, price, edge, p = best
    limit = max_price(p, config)
    if price > limit:
        why = f"{side} {cents(price)} kemahalan, maks {cents(limit)}" if limit else f"{side} tidak layak dibeli"
        return Decision(edge=edge, reason=why)
    if price < config.harga_min / 100:
        return Decision(edge=edge, reason=f"{side} {cents(price)} di bawah batas {config.harga_min:g}¢")
    shares = size(p, price, balance, config)
    if shares < 1:
        return Decision(edge=edge, reason="Saldo terlalu kecil untuk 1 share")
    cost = shares * price * (1 + config.biaya_taker / 100)
    return Decision(side, price, shares, cost, edge, "Harga di bawah nilai wajar")
