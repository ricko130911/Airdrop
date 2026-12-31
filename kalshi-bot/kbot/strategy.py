"""Keputusan masuk, ukuran posisi, dan gerbang uang asli."""
import math
from dataclasses import dataclass, replace

from .kalshi import fee, price_for
from .model import logit, sigmoid


# Mode yakin (`kbot asli yakin`): satu pasar per ronde, di akhir ronde, hanya
# arah yang hampir pasti. Harganya hampir selalu 94-95 sen: dengan modal $10,
# menang sekitar $0,50 dan kalah sekitar $9,50.
SURE = {"min_sure": 0.95, "min_edge": 0.0, "min_price": 0.90, "max_left": 120}
OFTEN = 0.945  # pilihan "lebih sering": belinya 1,4 kali, salahnya 2,3 kali
RARE = 0.955  # pilihan "paling jarang salah": belinya 0,45 kali, salahnya 0,2
# Harga belinya naik 1 sen atau lebih dalam 3 detik terakhir = dilewati. Di
# 25.000 ronde, yang seperti itu salah 1 dari 17; yang dibeli 1 dari 61.
CALM, JUMP = 3, 0.01
LOOK = 30  # menimbang tiap sekian detik: sisa 2:00, 1:30, dan 1:00
# BTC dilewati: di 25.000 ronde salahnya di sana 1 dari 18, jadi tidak untung.
# Pasarnya paling ramai, harganya sudah memuat semua yang diketahui bot.
SKIP = ("BTC",)
GROW = 0.2  # modal tumbuh: bagian dari sisa batas rugi untuk tiap ronde
RECENT = 30  # uang asli menunggu sekian pembelian simulasi yang tidak rugi
QUICK = 2.0  # modal simulasi di pasar 5 menit dan mode tengah


# Mode tengah (`kbot asli tengah`): arah yang dijagokan pasar di tengah ronde
# dibeli saat harganya 95-99 sen. Di situ harganya sedikit terlalu murah. Itu
# hasil hitungan dari riwayat, bukan tebakan otak bot, jadi untung harapan
# menurut otak tidak disyaratkan; arahnya saja yang harus sama.
MID_COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE")  # di koin lain tidak untung
MIDDLE = {"min_sure": 0.5, "min_edge": -1.0, "min_price": 0.95,
          "max_price": 0.99, "max_spread": 0.02, "slip": 0.01,
          "min_left": 475, "max_left": 660}
PER_ROUND = 3  # paling banyak sekian pasar per ronde: salahnya sering bersamaan


def sure(cfg):
    """Pengaturan dengan syarat mode yakin."""
    return replace(cfg, **{**SURE, "min_sure": cfg.trial_sure
                           or SURE["min_sure"]})


def quick(cfg):
    """Pengaturan pasar 5 menit: selalu syarat mode yakin yang biasa."""
    return replace(cfg, **SURE)


def middle(cfg):
    """Pengaturan mode tengah."""
    return replace(cfg, **MIDDLE)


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


def options(book, p_up, sd, cfg, rate):
    """[(sisi, peluang menang aman, harga + biaya, level)] yang bisa dibeli."""
    p_yes, p_no = safe_probs(p_up, sd, cfg.doubt)
    out = []
    for side, p, levels in (("yes", p_yes, book.yes_asks),
                            ("no", p_no, book.no_asks)):
        if levels:
            price = price_for(levels, 1)  # bot hanya membeli kontrak utuh
            out.append((side, p, price + rate * price * (1 - price), levels))
    return out


def chase(p, cfg, rate):
    """Harga tertinggi (kelipatan 0,1 sen) yang masih memenuhi syarat."""
    price = cfg.max_price
    while p - price - rate * price * (1 - price) < cfg.min_edge:
        price = round(price - 0.001, 3)
    return price


def decide(book, p_up, sd, cfg, rate, bankroll, stake=None,
           snap=lambda side, price: price):
    """Sisi, harga, dan jumlah yang layak dibeli; None kalau tidak ada.

    stake: modal tetap, minimal satu kontrak, berapa pun saldonya (uji uang
    asli). None = ukuran menurut Kelly dan saldo.
    snap: membulatkan harga ke yang diterima bursa (Market.snap).
    """
    if book.mid is None or book.spread > cfg.max_spread:
        return None
    best = None
    for side, p, unit, levels in options(book, p_up, sd, cfg, rate):
        edge = p - unit
        if edge < cfg.min_edge or p < cfg.min_sure or unit >= 1:
            continue
        top = round(price_for(levels, 1) + cfg.slip, 4)
        c = replace(cfg, max_price=min(cfg.max_price, top))
        cap = min(bankroll * cfg.max_trade_pct, cfg.max_trade_usd)
        size = min(bankroll * cfg.kelly * edge / (1 - unit), cap)
        if stake is not None:
            size = max(stake, unit)
        elif size < unit <= cap:
            size = unit  # saldo kecil: minimal satu kontrak
        n, _, limit = walk(levels, p, c, rate, size)
        n = int(n + 1e-9)
        if n < 1:
            continue
        if cfg.min_sure:
            # Mode yakin: sebelum order sampai, 3 dari 10 kali harganya sudah
            # bergeser sedikit. Selama masih memenuhi syarat, tetap dibeli.
            limit = max(limit, snap(side, chase(p, c, rate)))
            n = min(n, max(1, int(size / (limit + rate * limit * (1 - limit)))))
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


def fill(book, s):
    """Isi sinyal pada buku TERBARU: (jumlah, harga rata-rata).

    Order butuh waktu sampai ke bursa. Kalau harganya sudah naik melewati
    batas, order tidak terisi, sama seperti order IOC sungguhan.
    """
    n = paid = 0.0
    for price, qty in book.yes_asks if s.side == "yes" else book.no_asks:
        if price > s.price + 1e-9 or n >= s.count:
            break
        take = min(s.count - n, int(qty))
        n += take
        paid += take * price
    return (int(n), paid / n) if n else (0, 0.0)


def pnl(side, count, price, fees, result):
    return count * ((1.0 if side == result else 0.0) - price) - fees


def tstat(xs):
    n = len(xs)
    if n < 2:
        return 0.0
    m = sum(xs) / n
    s = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / s * math.sqrt(n) if s > 0 else 0.0


def strength(pairs):
    """t-stat dari [(ronde, nilai)]; pasar di ronde yang sama = satu bukti.

    Di bawah 10 ronde nilainya 0: segelintir hasil yang kebetulan mirip bisa
    memberi angka besar tanpa arti.
    """
    rounds = {}
    for o, v in pairs:
        rounds[o] = rounds.get(o, 0.0) + v
    return tstat(list(rounds.values())) if len(rounds) >= 10 else 0.0


def evidence(pairs):
    """Kekuatan bukti untung dari [(ronde, laba per kontrak)].

    Yang terkecil dari dua ukuran: t-stat, dan jaraknya dari pasar yang
    harganya wajar (menang sesering harga belinya). Di mode yakin kalah itu
    jarang tapi besar, jadi t-stat saja sudah tinggi sebelum kalah pertama.
    """
    # Menang = 1 - harga, kalah = -harga: ragamnya harga x (1 - harga).
    fair = sum(abs(v) * (1 - abs(v)) for _, v in pairs)
    if fair <= 0:
        return 0.0
    return min(strength(pairs), sum(v for _, v in pairs) / math.sqrt(fair),
               key=abs)


def gate(group, own, cfg):
    """Boleh pakai uang asli di sebuah pasar? -> (boleh, alasan)

    group: [(ronde, laba per kontrak)] semua sinyal simulasi yang memakai otak
    yang sama, urut waktu. own: laba sinyal pasar ini saja. Dibuka hanya
    setelah terbukti untung di harga nyata; menutup sendiri kalau memburuk.
    """
    n = len(group)
    if n < cfg.gate_trades:
        return False, f"bukti {n}/{cfg.gate_trades} sinyal"
    t = evidence(group)
    if t < cfg.gate_t:
        return False, f"belum terbukti untung (t={t:.1f}/{cfg.gate_t:g})"
    if sum(v for _, v in group[-100:]) <= 0:
        return False, "100 sinyal terakhir merugi"
    if sum(own) <= 0:
        return False, "pasar ini sendiri belum untung"
    return True, f"terbukti untung (t={t:.1f})"


def trial_gate(group, cfg):
    """Boleh mulai uji uang asli? -> (keadaan, keterangan)

    Syaratnya ringan: simulasinya sudah cukup banyak dan yang terakhir tidak
    rugi. Ini bukan bukti untung, hanya tanda bahwa bot bekerja wajar.
    Pengguna boleh melewatinya; batas ruginya tetap berlaku. Mode yakin
    membeli jauh lebih jarang, jadi yang dilihat lebih sedikit: kalau 2 dari
    30 salah, sudah rugi.
    """
    if cfg.trial_now:
        return "aktif", "aktif, tanpa menunggu simulasi"
    n, least = len(group), RECENT if cfg.trial_bet > 0 else cfg.gate_trades
    if n < least:
        return "tunggu", f"menunggu simulasi {n}/{least}"
    if sum(v for _, v in group[-least:]) <= 0:
        return "jeda", f"jeda: {least} simulasi terakhir rugi"
    return "aktif", "aktif"


def quick_gate(group):
    """Uang asli di pasar 5 menit -> (keadaan, keterangan)

    Boleh langsung mulai, tapi jeda selama pembelian terakhirnya (paling banyak
    `RECENT`) rugi. Simulasinya jalan terus, jadi menyala lagi sendiri.
    """
    last = [v for _, v in group[-RECENT:]]
    if last and sum(last) <= 0:
        return "jeda", f"jeda: {len(last)} pembelian terakhir rugi"
    return "aktif", "aktif"


def shadow_return(price, rate, won):
    return (1.0 if won else 0.0) - price - fee(price, 100, rate) / 100
