"""Dari peluang menjadi order: sisi, harga limit, jumlah share, dan batas rugi."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import Config

UP, DOWN = "UP", "DOWN"


@dataclass(frozen=True)
class Order:
    side: str       # UP atau DOWN
    price: float    # harga limit, dolar per share
    shares: int
    cost: float     # bayar paling banyak, termasuk biaya
    p: float        # peluang sisi ini saat order disusun


def cents(price: float) -> str:
    return f"{price * 100:.1f}¢"


def fee(config: Config) -> float:
    return 1 + config.biaya_taker / 100


def max_price(p: float, config: Config) -> float:
    """Harga tertinggi yang masih layak untuk sisi berpeluang `p`. 0 berarti jangan beli."""
    price = (p - config.margin / 100) / fee(config)
    price = min(math.floor(price * 1000 + 1e-9) / 1000, config.harga_maks / 100)  # kelipatan 0,1 sen
    return price if price >= config.harga_min / 100 else 0.0


def size(p: float, price: float, balance: float, config: Config) -> int:
    """Jumlah share menurut Kelly sebagian, dibatasi persentase saldo."""
    cost = price * fee(config)
    if not 0 < cost < 1 or p <= cost:
        return 0
    fraction = min(config.kelly * (p - cost) / (1 - cost), config.maks_persen / 100)
    return min(int(balance * fraction / cost + 1e-9), 10_000)


def plan(p_up: float, balance: float, today: float, config: Config) -> tuple[Order | None, str]:
    """Order untuk sisi yang diunggulkan, atau None beserta alasannya."""
    if today <= -config.modal * config.rugi_harian / 100:
        return None, "Batas rugi harian tercapai, sinyal berhenti sampai besok"
    side, p = (UP, p_up) if p_up >= 0.5 else (DOWN, 1 - p_up)
    price = max_price(p, config)
    if not price:
        return None, f"{side} tidak layak dibeli di harga berapa pun"
    shares = size(p, price, balance, config)
    if shares < 1:
        return None, f"Saldo ${balance:.2f} terlalu kecil untuk 1 share"
    return Order(side, price, shares, shares * price * fee(config), p), ""


def worth(order: Order, p: float, config: Config) -> bool:
    """Apakah membeli di harga limit masih menguntungkan bila peluang sisi itu kini `p`?"""
    return p > order.price * fee(config)
