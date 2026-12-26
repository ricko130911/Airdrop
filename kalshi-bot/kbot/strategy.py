"""Keputusan masuk, ukuran posisi, dan gerbang uang asli."""
import math
from dataclasses import dataclass

from .kalshi import fee
from .model import logit, sigmoid


@dataclass
class Signal:
    side: str        # yes | no
    price: float     # harga batas (level terburuk yang masih layak)
    avg: float       # perkiraan harga rata-rata
    count: int
    p: float         # peluang menang menurut bot
    edge: float      # untung harapan per kontrak setelah biaya & keraguan


def safe_probs(p_up, sd, doubt):
    """Peluang menang YES dan NO yang sudah dipotong keraguan bobot."""
    z = logit(p_up)
    return sigmoid(z - doubt * sd), sigmoid(-z - doubt * sd)


def walk(levels, p, cfg, rate, budget):
    """Ambil level buku selama tiap level masih untung. -> (jumlah, biaya, batas)"""
    n = cost = 0.0
    limit = None
    for price, qty in levels:
        if not cfg.min_price <= price <= cfg.max_price:
            break
        unit = price + rate * price * (1 - price)
        if p - unit < cfg.min_edge:
            break
        take = min(qty, (budget - cost) / unit)
        if take <= 0:
            break
        n += take
        cost += take * unit
        limit = price
        if take < qty:
            break
    return n, cost, limit


def decide(book, p_up, sd, cfg, rate, bankroll):
    if book.mid is None or book.spread > cfg.max_spread:
        return None
    p_yes, p_no = safe_probs(p_up, sd, cfg.doubt)
    best = None
    for side, p, levels in (("yes", p_yes, book.yes_asks),
                            ("no", p_no, book.no_asks)):
        price = levels[0][0]
        unit = price + rate * price * (1 - price)
        edge = p - unit
        if edge < cfg.min_edge or unit >= 1:
            continue
        stake = min(bankroll * cfg.kelly * edge / (1 - unit),
                    bankroll * cfg.max_trade_pct, cfg.max_trade_usd)
        n, _, limit = walk(levels, p, cfg, rate, stake)
        n = int(n)
        if n < 1:
            continue
        # Harga rata-rata untuk n kontrak bulat.
        left, paid = n, 0.0
        for q_price, qty in levels:
            t = min(left, qty)
            paid += t * q_price
            left -= t
            if left <= 0:
                break
        s = Signal(side, limit, paid / n, n, p, edge)
        if best is None or s.edge > best.edge:
            best = s
    return best


def pnl(side, count, price, fees, result):
    return count * ((1.0 if side == result else 0.0) - price) - fees


def tstat(xs):
    n = len(xs)
    if n < 2:
        return 0.0
    m = sum(xs) / n
    s = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / s * math.sqrt(n) if s > 0 else 0.0


def gate(returns, cfg):
    """Boleh pakai uang asli? returns = laba per kontrak sinyal bayangan.

    Dibuka hanya setelah keunggulan terbukti di harga nyata; ditutup lagi
    otomatis kalau 100 sinyal terakhir merugi.
    """
    n = len(returns)
    if n < cfg.gate_trades:
        return False, f"bukti {n}/{cfg.gate_trades} sinyal"
    t = tstat(returns)
    if sum(returns) <= 0 or t < cfg.gate_t:
        return False, f"belum terbukti unggul (t={t:.1f}/{cfg.gate_t})"
    if sum(returns[-100:]) <= 0:
        return False, "100 sinyal terakhir merugi"
    return True, f"terbukti unggul (t={t:.1f})"


def shadow_return(price, rate, won):
    return (1.0 if won else 0.0) - price - fee(price, 100, rate) / 100
