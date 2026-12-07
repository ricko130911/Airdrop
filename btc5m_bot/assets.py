"""Daftar aset yang bisa dipantau bot: kripto, saham dan komoditas.

Setiap aset punya simbol Binance spot sebagai sumber harga live (WebSocket order book):
  * kripto: pasangan USDT biasa (BTCUSDT, ...). Harga resmi market (Chainlink / Binance) praktis
    sama dengan BID Binance, jadi model membandingkan harga langsung dengan target resmi;
  * saham & komoditas: harga resmi market = Chainlink (NVDAUSDT, XAUUSDT, ...), yang tidak bisa dibaca
    langsung. Sumber live: token Binance yang mengikuti harga saham/emas (NVDABUSDT, PAXGUSDT, ...).
    Harga token bisa selisih (premi, kurs, jam pasar) dari harga resmi market, jadi model memakai
    mode RELATIF: gerak token sejak awal ronde dikalikan ke target resmi
    (harga resmi perkiraan = harga token x target resmi / harga token di awal ronde).

Saham lain bisa ditambahkan lewat BOT_SAHAM (mis. TSLA, AAPL): simbolnya otomatis <TICKER>BUSDT,
atau diatur sendiri dengan BOT_SIMBOL_<TICKER>=XXXUSDT.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

CRYPTO, STOCK, COMMODITY = "kripto", "saham", "komoditas"
GROUP_ORDER = (CRYPTO, STOCK, COMMODITY)


@dataclass(frozen=True)
class AssetInfo:
    name: str                       # kunci aset, mis. 'NVDA'
    group: str                      # kripto | saham | komoditas
    symbol: str                     # simbol Binance spot sumber harga live
    words: tuple[str, ...]          # kata di judul/slug topik market (kata utuh)
    queries: tuple[str, ...]        # kata kunci pencarian API prediksi (tanpa spasi)
    title: str = ""                 # nama panjang untuk tampilan
    relative: bool = False          # model memakai gerak relatif sejak awal ronde

    @property
    def label(self) -> str:
        return self.title or self.name


def _stock(name: str, symbol: str, title: str, *extra: str) -> AssetInfo:
    return AssetInfo(name, STOCK, symbol, (name.lower(),) + extra, (name,), title, True)


KNOWN: dict[str, AssetInfo] = {a.name: a for a in (
    AssetInfo("BTC", CRYPTO, "BTCUSDT", ("btc", "bitcoin"), ("BTC", "Bitcoin"), "Bitcoin"),
    AssetInfo("ETH", CRYPTO, "ETHUSDT", ("eth", "ethereum", "ether"), ("ETH", "Ethereum"), "Ethereum"),
    AssetInfo("BNB", CRYPTO, "BNBUSDT", ("bnb",), ("BNB",), "BNB"),
    # Saham 15 menit di app (Des 2026). Sumber harga live: token saham Binance (<TICKER>B/USDT).
    _stock("QQQ", "QQQBUSDT", "Nasdaq 100 ETF"),
    _stock("SPY", "SPYBUSDT", "S&P 500 ETF"),
    _stock("NVDA", "NVDABUSDT", "NVIDIA", "nvidia"),
    _stock("AMZN", "AMZNBUSDT", "Amazon", "amazon"),
    _stock("META", "METABUSDT", "Meta"),
    _stock("TSM", "TSMBUSDT", "TSMC", "tsmc"),
    _stock("MSFT", "MSFTBUSDT", "Microsoft", "microsoft"),
    _stock("SNDK", "SNDKBUSDT", "SanDisk", "sandisk"),
    _stock("GOOGL", "GOOGLBUSDT", "Alphabet", "google", "alphabet"),
    _stock("AVGO", "AVGOBUSDT", "Broadcom", "broadcom"),
    _stock("MU", "MUBUSDT", "Micron", "micron"),
    _stock("SPCX", "SPCXBUSDT", "SPCX"),
    _stock("SKHYNIX", "SKHYBUSDT", "SK Hynix", "hynix"),
    _stock("TSLA", "TSLABUSDT", "Tesla", "tesla"),
    _stock("AAPL", "AAPLBUSDT", "Apple", "apple"),
    AssetInfo("XAU", COMMODITY, "PAXGUSDT", ("xau", "gold", "emas"), ("XAU", "Gold"), "Emas", True),
)}

# Daftar bawaan BOT_SAHAM: saham 15 menit yang terlihat di app (TSLA/AAPL hanya bila diminta).
DEFAULT_STOCKS = ("QQQ", "SPY", "NVDA", "AMZN", "META", "TSM", "MSFT", "SNDK", "GOOGL", "AVGO", "MU",
                  "SPCX", "SKHYNIX", "XAU")
# Tanpa token di Binance spot: tidak bisa dihitung modelnya.
NO_SOURCE = {"CL": "minyak mentah (CL) tidak punya token di Binance spot"}

_TICKER = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")


def info(name: str) -> AssetInfo:
    """Data aset (kunci tidak peka huruf besar/kecil). Saham baru: simbol <TICKER>BUSDT."""
    key = (name or "").strip().upper()
    if key in KNOWN:
        found = KNOWN[key]
        custom = os.environ.get(f"BOT_SIMBOL_{key}", "").strip().upper()
        if custom:
            return AssetInfo(found.name, found.group, custom, found.words, found.queries, found.title,
                             found.relative)
        return found
    if not _TICKER.match(key):
        raise ValueError(f"nama aset tidak valid: {name!r}")
    if key in NO_SOURCE:
        raise ValueError(f"{key}: {NO_SOURCE[key]}")
    symbol = os.environ.get(f"BOT_SIMBOL_{key}", "").strip().upper() or f"{key}BUSDT"
    return AssetInfo(key, STOCK, symbol, (key.lower(),), (key,), key, True)


def words(name: str) -> tuple[str, ...]:
    try:
        return info(name).words
    except ValueError:
        return (name.lower(),)


def queries(name: str) -> tuple[str, ...]:
    try:
        return info(name).queries
    except ValueError:
        return (name,)


def group(name: str) -> str:
    try:
        return info(name).group
    except ValueError:
        return STOCK


def is_relative(name: str) -> bool:
    try:
        return info(name).relative
    except ValueError:
        return True


def asset_for_symbol(symbol: str) -> str | None:
    """'NVDABUSDT' -> 'NVDA' (hanya aset yang dikenal); None bila tidak dikenal."""
    sym = (symbol or "").upper()
    for a in KNOWN.values():
        if a.symbol == sym:
            return a.name
    for key, value in os.environ.items():
        if key.startswith("BOT_SIMBOL_") and value.strip().upper() == sym:
            return key[len("BOT_SIMBOL_"):]
    return None


def parse_list(text: str | None, allow_new: bool = False) -> list[str]:
    """'nvda, qqq SPY' -> ['NVDA', 'QQQ', 'SPY'] (urutan dipertahankan, tanpa duplikat).

    ``allow_new``: terima ticker saham yang belum ada di daftar (sumber harga <TICKER>BUSDT).
    Melempar ValueError untuk nama yang tidak valid / tidak dikenal atau aset tanpa sumber harga."""
    out: list[str] = []
    for part in (text or "").replace(" ", ",").split(","):
        name = part.strip().upper()
        if not name:
            continue
        info(name)                       # validasi
        if name not in KNOWN and not allow_new:
            raise ValueError(f"{name} belum dikenal (pilihan: {', '.join(KNOWN)}; saham lain lewat BOT_SAHAM)")
        if name not in out:
            out.append(name)
    return out
