"""Auto-tembak lewat API resmi Binance Wallet Prediction (SDK `binance-sdk-w3w-prediction`).

Alur setiap sinyal TEMBAK:
  1. cari market ronde berjalan (BTC Naik/Turun 5 menit) dan token sisi NAIK/TURUN;
  2. minta quote MARKET BUY sebesar taruhan;
  3. hitung harga efektif terburuk = jumlah / minimal lembar yang diterima (sudah termasuk
     biaya & slippage). Beli HANYA jika harga itu <= harga maksimal yang layak dari bot;
  4. mode "simulasi": berhenti di sini dan catat hasilnya. Mode "nyata": pasang order
     MARKET FOK (terisi penuh seketika atau batal), lalu cek statusnya di riwayat order.

Jual cepat (``AutoTrader.sell``): lembar yang dibeli bot dijual lagi dengan MARKET SELL FOK sebelum ronde selesai,
tidak pernah di bawah hasil bersih minimal yang diminta mesin bot.

Selain itu modul ini membaca `variantData.startPrice` dari API = harga target resmi platform.

API key & secret dibaca dari variabel lingkungan BINANCE_API_KEY / BINANCE_API_SECRET
(di VPS: /etc/btc5m-bot.env). Kunci tidak pernah ditulis ke log, jurnal, atau dashboard.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any, Callable

from .edge import sell_net, with_fee

WEI = Decimal(10) ** 18
MODES = ("off", "simulasi", "nyata")
UP_WORDS = ("up", "naik", "higher", "above", "rise")
DOWN_WORDS = ("down", "turun", "lower", "below", "fall")
# Tanpa spasi: SDK meng-encode spasi sebagai '+' dan server menolak tanda tangannya (-1022).
DEFAULT_QUERIES = ("BTC", "Bitcoin")
# Kata judul & kata kunci pencarian per aset ada di assets.py (kripto, saham, komoditas).
FAILED_WORDS = ("FAIL", "CANCEL", "EXPIRE", "REJECT")
FILLED_WORDS = ("FILL", "SUCCESS", "DONE", "COMPLETE", "MATCH")


class AutoTradeError(RuntimeError):
    pass


def to_wei(usdt: float) -> str:
    return str(int((Decimal(str(usdt)) * WEI).to_integral_value(rounding=ROUND_DOWN)))


def from_wei(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(Decimal(str(value)) / WEI)
    except (InvalidOperation, ValueError):
        return None


def to_seconds(value: Any) -> float | None:
    """Waktu dari API (detik atau milidetik) -> detik."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v / 1000.0 if v > 1e11 else v


def to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", (text or "").lower()))


def outcome_side(name: str) -> str | None:
    words = _words(name)
    up = any(w in words for w in UP_WORDS)
    down = any(w in words for w in DOWN_WORDS)
    if up and not down:
        return "NAIK"
    if down and not up:
        return "TURUN"
    return None


DURATION_PATTERNS = {
    300: r"(^|[^0-9])5\s*(-|\s)?(m\b|min|minute|menit)",
    900: r"(^|[^0-9])15\s*(-|\s)?(m\b|min|minute|menit)",
    3600: r"(^|[^0-9])(1\s*(-|\s)?(h\b|hr\b|hour|jam)|60\s*(-|\s)?(m\b|min|minute|menit))",
}


def looks_like_duration(topic: dict, seconds: int) -> bool:
    text = " ".join(str(topic.get(k) or "") for k in ("title", "slug", "question", "symbol")).lower()
    pattern = DURATION_PATTERNS.get(int(seconds))
    return bool(pattern and re.search(pattern, text))


def looks_like_5m(topic: dict) -> bool:
    return looks_like_duration(topic, 300)


def is_asset_topic(topic: dict, asset: str) -> bool:
    """Topik menyebut aset ini (kata utuh), mis. 'eth' tidak cocok dengan 'ethena'."""
    text = " ".join(str(topic.get(k) or "") for k in ("title", "slug", "question", "symbol")).lower()
    from .assets import words

    return any(re.search(rf"(^|[^a-z]){re.escape(w)}([^a-z]|$)", text) for w in words(asset))


def looks_like_btc_5m(topic: dict) -> bool:
    return is_asset_topic(topic, "BTC") and looks_like_5m(topic)


def topic_text(topic: dict) -> str:
    return " ".join(str(topic.get(k) or "") for k in ("title", "slug", "question", "symbol")).lower()


def topic_window(topic: dict) -> tuple[float | None, float | None]:
    return to_seconds(topic.get("startDate")), to_seconds(topic.get("endDate"))


def is_btc_topic(topic: dict) -> bool:
    return is_asset_topic(topic, "BTC")


def is_duration_topic(topic: dict, seconds: int) -> bool:
    """Topik dengan durasi ronde ini (dari tanggal mulai/selesai; tanpa tanggal: dari judul)."""
    start, end = topic_window(topic)
    if start is not None and end is not None:
        return abs((end - start) - seconds) <= 10
    return looks_like_duration(topic, seconds)


def is_5m_topic(topic: dict) -> bool:
    return is_duration_topic(topic, 300)


def describe_topic(topic: dict) -> str:
    start, end = topic_window(topic)
    dur = f"{(end - start) / 60:g} mnt" if start is not None and end is not None else "?"
    return (f"id {topic.get('marketTopicId')} | {str(topic.get('title') or '')[:60]} | "
            f"durasi {dur} | status {topic.get('status') or '-'}")


def asset_queries(asset: str) -> tuple[str, ...]:
    from .assets import queries

    return queries(asset)


# Hasil pencarian & daftar market dipakai bersama semua market (puluhan engine saham/kripto mencari
# di waktu yang sama). Disimpan sebentar supaya API prediksi tidak dibanjiri permintaan yang sama.
_SHARED_TTL = 20.0
_shared_lock = threading.Lock()
_shared_cache: dict[tuple, tuple[float, Any]] = {}


def _shared(key: tuple, fetch: Callable[[], Any], ttl: float = _SHARED_TTL) -> Any:
    with _shared_lock:
        hit = _shared_cache.get(key)
        if hit is not None and time.time() - hit[0] < ttl:
            return hit[1]
        value = fetch()          # dalam kunci: permintaan yang sama dari engine lain menunggu hasil ini
        _shared_cache[key] = (time.time(), value)
        for old in [k for k, (t, _) in _shared_cache.items() if time.time() - t > ttl * 3]:
            del _shared_cache[old]
        return value


def clear_shared_cache() -> None:
    with _shared_lock:
        _shared_cache.clear()


# ---------------------------------------------------------------------------------- API
class PredictionAPI:
    """Pembungkus tipis SDK resmi. Semua request ditandatangani oleh SDK (HMAC-SHA256)."""

    def __init__(self, api_key: str, api_secret: str, base_path: str | None = None,
                 timeout_ms: int = 4000) -> None:
        try:
            from binance_common.configuration import ConfigurationRestAPI
            from binance_sdk_w3w_prediction.w3w_prediction import W3wPrediction
        except ImportError as exc:  # pragma: no cover - tergantung instalasi
            raise AutoTradeError("paket 'binance-sdk-w3w-prediction' belum terpasang "
                                 "(pip install binance-sdk-w3w-prediction)") from exc
        if not api_key or not api_secret:
            raise AutoTradeError("BINANCE_API_KEY / BINANCE_API_SECRET belum diisi")
        config = ConfigurationRestAPI(api_key=api_key, api_secret=api_secret, base_path=base_path,
                                      timeout=timeout_ms, retries=0)
        self.rest = W3wPrediction(config_rest_api=config).rest_api

    def call(self, method: str, path: str, **params: Any) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        try:
            # Fungsi inti SDK (penandatanganan & encoding sama persis dengan method SDK),
            # dipanggil langsung karena helper generik SDK `send_signed_request` gagal di Python 3.13.
            from binance_common.utils import send_request

            resp = send_request(self.rest._session, self.rest.configuration, method, path,
                                payload=params, body=None,
                                time_unit=self.rest.configuration.time_unit,
                                response_model=None, is_signed=True, signer=self.rest._signer)
            data = resp.data()
        except Exception as exc:  # noqa: BLE001 - pesan error SDK diringkas & disensor
            raise AutoTradeError(f"{path.rsplit('/', 1)[-1]}: {exc.__class__.__name__}: "
                                 f"{clean_error(str(exc))}") from exc
        if hasattr(data, "model_dump"):
            data = data.model_dump(by_alias=True)
        if isinstance(data, (bytes, str)):
            try:
                data = json.loads(data)
            except ValueError:
                pass
        if isinstance(data, dict) and "data" in data and ("code" in data or "success" in data):
            data = data["data"]
        return data

    P = "/sapi/v1/w3w/wallet/prediction"

    def _base(self) -> str:
        return str(getattr(getattr(self.rest, "configuration", None), "base_path", "") or "")

    def wallets(self) -> list[dict]:
        data = self.call("GET", f"{self.P}/wallet/list")
        return (data or {}).get("wallets") or [] if isinstance(data, dict) else list(data or [])

    def balances(self) -> list[dict]:
        data = self.call("GET", f"{self.P}/balance/payment-options")
        return (data or {}).get("items") or [] if isinstance(data, dict) else list(data or [])

    def quota(self) -> tuple[float | None, float | None]:
        """(batas transaksi harian akun ini, sisanya hari ini); None = tidak diberitahukan."""
        data = self.call("GET", f"{self.P}/quota/limit/status")
        out = []
        for key in ("dailyLimit", "remainingDailyLimit"):
            try:
                out.append(float(data[key]))
            except (KeyError, TypeError, ValueError):
                out.append(None)
        return out[0], out[1]

    def search(self, query: str, top_k: int = 20) -> list[dict]:
        data = _shared(("search", self._base(), query, top_k),
                       lambda: self.call("GET", f"{self.P}/market/search", query=query, top_k=top_k))
        if isinstance(data, dict):
            for key in ("items", "list", "marketTopics", "results"):
                if isinstance(data.get(key), list):
                    return data[key]
            return [data] if data.get("marketTopicId") else []
        return list(data or [])

    def list_markets(self, sort_by: str = "END_DATE", order_by: str = "ASC", offset: int = 0,
                     limit: int = 100, l1_category: str | None = None) -> tuple[list[dict], bool]:
        data = _shared(("list", self._base(), sort_by, order_by, offset, limit, l1_category),
                       lambda: self.call("GET", f"{self.P}/market/list", sort_by=sort_by, order_by=order_by,
                                         offset=offset, limit=limit, l1_category=l1_category))
        if isinstance(data, dict):
            topics = data.get("marketTopics") or data.get("items") or data.get("list") or []
            return list(topics), bool(data.get("hasMore"))
        return list(data or []), False

    def categories(self) -> list[dict]:
        data = self.call("GET", f"{self.P}/category/list")
        return (data or {}).get("categories") or [] if isinstance(data, dict) else list(data or [])

    def detail(self, topic_id: int) -> dict:
        data = self.call("GET", f"{self.P}/market/detail", market_topic_id=int(topic_id))
        return data if isinstance(data, dict) else {}

    def order_book(self, vendor: str | None, market_id: int | None, token_id: str) -> dict:
        data = self.call("GET", f"{self.P}/order-book", vendor=vendor, market_id=market_id,
                         token_id=str(token_id))
        return data if isinstance(data, dict) else {}

    def quote(self, wallet_address: str, token_id: str, amount_usdt: float, slippage_bps: int,
              funding_source: str, fee_rate_bps: int | None = None) -> dict:
        data = self.call("POST", f"{self.P}/trade/get-quote", wallet_address=wallet_address,
                         token_id=str(token_id), side="BUY", amount_in=to_wei(amount_usdt),
                         order_type="MARKET", slippage_bps=int(slippage_bps),
                         funding_source=funding_source,
                         fee_rate_bps=int(fee_rate_bps) if fee_rate_bps else None)
        return data if isinstance(data, dict) else {}

    def quote_sell(self, wallet_address: str, token_id: str, shares: float, slippage_bps: int,
                   funding_source: str, fee_rate_bps: int | None = None) -> dict:
        """Quote MARKET SELL: ``amountIn`` = lembar yang dijual, ``amountOut`` = USDT yang diterima."""
        data = self.call("POST", f"{self.P}/trade/get-quote", wallet_address=wallet_address,
                         token_id=str(token_id), side="SELL", amount_in=to_wei(shares),
                         order_type="MARKET", slippage_bps=int(slippage_bps),
                         funding_source=funding_source,
                         fee_rate_bps=int(fee_rate_bps) if fee_rate_bps else None)
        return data if isinstance(data, dict) else {}

    def place(self, wallet_address: str, wallet_id: str, quote_id: str, slippage_bps: int,
              account_type: str, funding_source: str) -> dict:
        data = self.call("POST", f"{self.P}/trade/place-order-bundle", wallet_address=wallet_address,
                         wallet_id=str(wallet_id), quote_id=str(quote_id), time_in_force="FOK",
                         account_type=account_type, order_type="MARKET",
                         slippage_bps=int(slippage_bps), funding_source=funding_source)
        return data if isinstance(data, dict) else {}

    def orders(self, wallet_address: str, limit: int = 20) -> list[dict]:
        data = self.call("GET", f"{self.P}/order/history", wallet_address=wallet_address, limit=limit)
        return (data or {}).get("orders") or [] if isinstance(data, dict) else list(data or [])

    def positions(self, wallet_address: str, tab: str | None = None) -> list[dict]:
        data = self.call("GET", f"{self.P}/position/list", wallet_address=wallet_address, tab=tab,
                         limit=100)
        return (data or {}).get("positions") or [] if isinstance(data, dict) else list(data or [])

    def position(self, wallet_address: str, token_id: str) -> dict:
        """Posisi wallet di satu token ({} = tidak ada)."""
        data = self.call("GET", f"{self.P}/position/token", wallet_address=wallet_address, token_id=str(token_id))
        return (data.get("position") or {}) if isinstance(data, dict) else {}

    def settled_positions(self, wallet_address: str, start_date: str | None = None,
                          end_date: str | None = None, offset: int = 0, limit: int = 100) -> tuple[list[dict], int]:
        """Posisi yang sudah selesai (market resolved): (daftar, totalCount). Tanggal format yyyy-MM-dd."""
        data = self.call("GET", f"{self.P}/position/settled-history", wallet_address=wallet_address,
                         start_date=start_date, end_date=end_date, offset=offset, limit=limit)
        if isinstance(data, dict):
            rows = data.get("positions") or []
            total = data.get("totalCount")
            return list(rows), int(total) if str(total or "").isdigit() else len(rows)
        return list(data or []), len(data or [])

    def redeem(self, wallet_address: str, wallet_id: str, token_ids: list[str]) -> dict:
        data = self.call("POST", f"{self.P}/batch-redeem", wallet_address=wallet_address,
                         wallet_id=str(wallet_id), token_ids=[str(t) for t in token_ids])
        return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------------- market
@dataclass
class RoundMarket:
    topic_id: int
    start: float
    end: float
    title: str = ""
    vendor: str | None = None
    market_id: int | None = None
    trading_status: str = ""
    start_price: float | None = None
    end_price: float | None = None
    price_feed: str = ""
    fee_rate_bps: int | None = None
    slippage_bps: int | None = None
    tokens: dict[str, str] = field(default_factory=dict)      # NAIK/TURUN -> tokenId
    outcome_names: dict[str, str] = field(default_factory=dict)
    fetched_at: float = 0.0

    def as_dict(self) -> dict:
        return {"topic_id": self.topic_id, "start": self.start, "end": self.end, "title": self.title,
                "market_id": self.market_id, "trading_status": self.trading_status,
                "start_price": self.start_price, "end_price": self.end_price,
                "price_feed": self.price_feed, "fee_rate_bps": self.fee_rate_bps,
                "slippage_bps": self.slippage_bps,
                "outcomes": dict(self.outcome_names)}


def parse_round_market(detail: dict, topic_id: int) -> RoundMarket:
    variant = detail.get("variantData") or {}
    rm = RoundMarket(
        topic_id=int(detail.get("marketTopicId") or topic_id),
        start=to_seconds(detail.get("startDate")) or 0.0,
        end=to_seconds(detail.get("endDate")) or 0.0,
        title=str(detail.get("title") or ""),
        vendor=(str(detail["vendor"]) if detail.get("vendor") else None),
        fee_rate_bps=int(detail["feeRateBps"]) if str(detail.get("feeRateBps") or "").isdigit() else None,
        slippage_bps=int(detail["slippageBps"]) if str(detail.get("slippageBps") or "").isdigit() else None,
        start_price=to_float(variant.get("startPrice")),
        end_price=to_float(variant.get("endPrice")),
        price_feed=" ".join(str(variant.get(k) or "") for k in ("priceFeedProvider", "priceFeedSymbol")).strip(),
        fetched_at=time.time(),
    )
    markets = detail.get("markets") or []
    if markets:
        m = markets[0]
        rm.market_id = m.get("marketId")
        rm.trading_status = str(m.get("tradingStatus") or "")
        for o in m.get("outcomes") or []:
            side = outcome_side(str(o.get("name") or ""))
            if side and o.get("tokenId") and side not in rm.tokens:
                rm.tokens[side] = str(o["tokenId"])
                rm.outcome_names[side] = str(o.get("name"))
    return rm


def _unit_price(value: Any) -> float | None:
    """Nilai per lembar 0..1 (terima juga wei atau persen)."""
    price = to_float(value)
    if price is None:
        return None
    if price > 1e12:
        price = from_wei(value)
    elif 1.0 < price <= 100.0:
        price = price / 100.0
    return None if price is None else min(max(price, 0.0), 1.0)


def payout_ratios(detail: dict) -> dict[str, float] | None:
    """Bayaran resmi per lembar tiap sisi setelah market selesai, mis. {'NAIK': 1.0, 'TURUN': 0.0}.

    Menurut dokumentasi API: ``outcomes[].winner`` hanya ada setelah market resolved; market bisa
    membayar LEBIH DARI SATU sisi (``winner`` true di beberapa sisi) dan ``price`` = nilai per lembar,
    mis. 0,5 untuk kedua sisi (di app: "Diselesaikan (Seri)"). None = belum selesai / tidak terbaca."""
    markets = detail.get("markets") or []
    if not markets:
        return None
    outcomes = markets[0].get("outcomes") or []
    winners = [o for o in outcomes if o.get("winner") is True]
    if not winners:
        return None
    # Satu pemenang = bayaran penuh $1 per lembar (harga diabaikan). Beberapa pemenang (dibagi): pakai
    # ``price`` bila masuk akal (0..1 dan jumlahnya ±1), selain itu dibagi rata.
    prices = [_unit_price(o.get("price")) for o in winners]
    split_ok = (len(winners) > 1 and all(p is not None and 0 < p < 1 for p in prices)
                and abs(sum(prices) - 1.0) <= 0.05)
    ratios: dict[str, float] = {}
    for o in outcomes:
        side = outcome_side(str(o.get("name") or ""))
        if side is None or side in ratios:
            continue
        if o.get("winner") is not True:
            ratios[side] = 0.0
        elif len(winners) == 1:
            ratios[side] = 1.0
        else:
            price = _unit_price(o.get("price"))
            ratios[side] = price if split_ok and price is not None else round(1.0 / len(winners), 4)
    return ratios or None


def position_ratio(position: dict) -> float | None:
    """Cadangan bila detail market tidak terbaca: bayaran per lembar = claimAmount / shares."""
    shares, claim = to_float(position.get("shares")), to_float(position.get("claimAmount"))
    if shares and shares > 1e12:
        shares = from_wei(position.get("shares"))
    if claim and claim > 1e12:
        claim = from_wei(position.get("claimAmount"))
    if shares and shares > 0 and claim and claim > 0:
        return min(max(claim / shares, 0.0), 1.0)
    if position.get("isWinner") is False:
        return 0.0
    return None                      # menang tapi jumlah klaim belum terbaca: tunggu


# ---------------------------------------------------------------------------------- trader
@dataclass
class AutoSettings:
    mode: str = "off"              # off | simulasi | nyata
    slippage_bps: int = 100        # toleransi slippage minimal 1%
    # Toleransi dinaikkan otomatis sampai harga terburuk = harga batas layak (edge tetap terjaga),
    # paling besar nilai ini. Toleransi sempit membuat order FOK sering FAILED saat order book
    # bergerak sebelum order dieksekusi; harga terburuk tetap tidak pernah melewati batas layak.
    max_slippage_bps: int = 1500
    funding_source: str = "MPC"    # MPC (dompet Binance Wallet) | CEX (saldo exchange)
    account_type: str = "SPOT"     # SPOT | FUNDING
    topic_id: int | None = None    # paksa topik (salah satu ronde dalam seri 5 menit aset ini)
    queries: tuple[str, ...] = DEFAULT_QUERIES
    asset: str = "BTC"
    round_seconds: int = 300       # 300 = 5 menit, 900 = 15 menit, 3600 = 1 jam
    auto_redeem: bool = True
    min_order: float = 1.0         # order lebih kecil dari ini tidak dikirim
    liquidity_share: float = 0.9   # pakai maks 90% likuiditas yang tersedia di <= batas harga

    @classmethod
    def from_env(cls, asset: str = "BTC", round_seconds: int = 300) -> "AutoSettings":
        from .rounds import tf_of

        asset = asset.upper()
        suffix = "" if asset == "BTC" else f"_{asset}"
        if int(round_seconds) != 300:            # mis. BINANCE_PREDICTION_TOPIC_ID_BTC_15M
            suffix = f"_{asset}_{tf_of(round_seconds).upper()}"
        mode = os.environ.get("BOT_AUTO_MODE", "off").strip().lower() or "off"
        if mode not in MODES:
            mode = "off"
        topic = os.environ.get(f"BINANCE_PREDICTION_TOPIC_ID{suffix}", "").strip()
        queries = tuple(q.strip() for q in os.environ.get(f"BINANCE_PREDICTION_QUERY{suffix}", "").split("|")
                        if q.strip()) or asset_queries(asset)
        return cls(
            mode=mode,
            slippage_bps=int(os.environ.get("BOT_SLIPPAGE_BPS", "100") or 100),
            max_slippage_bps=int(os.environ.get("BOT_SLIPPAGE_MAKS_BPS", "1500") or 1500),
            funding_source=(os.environ.get("BINANCE_FUNDING_SOURCE", "MPC").strip().upper() or "MPC"),
            account_type=(os.environ.get("BINANCE_ACCOUNT_TYPE", "SPOT").strip().upper() or "SPOT"),
            topic_id=int(topic) if topic.isdigit() else None,
            queries=queries,
            asset=asset,
            round_seconds=int(round_seconds),
            min_order=float(os.environ.get("BOT_MIN_ORDER", "1") or 1),
        )


class AutoSwitch:
    """Tombol ON/OFF auto-tembak, dipakai bersama oleh semua aset (disimpan di data/auto.json)."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path
        self.enabled = False
        self.load()

    def load(self) -> None:
        if self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    self.enabled = bool(json.load(fh).get("enabled", False))
            except (ValueError, OSError):
                self.enabled = False

    def set(self, value: bool) -> None:
        self.enabled = bool(value)
        if self.path:
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump({"enabled": self.enabled}, fh)


class AutoTrader:
    """Menjalankan order otomatis. Semua keputusan beli/tidak dicatat sebagai event."""

    def __init__(self, api: PredictionAPI, settings: AutoSettings, state_path: str | None = None,
                 log: Callable[[str, str], None] | None = None, switch: AutoSwitch | None = None) -> None:
        self.api = api
        self.settings = settings
        self.state_path = state_path
        self.log = log or (lambda kind, msg: None)
        self.lock = threading.Lock()
        self.switch = switch or AutoSwitch(state_path)   # tombol ON/OFF di dashboard (default OFF)
        self.wallet_address: str | None = None
        self.wallet_id: str | None = None
        self.series_topics: list[int] = []
        self.markets: dict[int, RoundMarket] = {}   # round_start -> market
        self.last_error = ""
        self.last_result: dict | None = None
        self.ready = False
        self.diag: list[str] = []
        self._last_discovery = 0.0
        self._discovery_misses = 0       # pencarian berturut-turut tanpa hasil (market tidak ada?)
        # Ronde yang market-nya belum/tidak ada (mis. saham di luar jam pasar): coba lagi makin jarang.
        self._not_found: dict[int, tuple[float, float]] = {}    # round_start -> (coba lagi pada, jeda)
        self._unclaimable: dict[str, float] = {}                # token yang klaimnya ditolak -> coba lagi pada

    # ------------------------------------------------------------------ status
    @property
    def enabled(self) -> bool:
        return self.switch.enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self.switch.enabled = bool(value)

    def _load_state(self) -> None:
        self.switch.load()

    def set_enabled(self, value: bool) -> None:
        self.switch.set(value)
        # "auto": ikut tercetak di log layanan, supaya kapan tombolnya ditekan selalu bisa dilacak.
        self.log("auto", f"Auto-tembak {'DINYALAKAN' if self.enabled else 'DIMATIKAN'} "
                         f"(mode {self.settings.mode}, semua aset).")

    def status(self) -> dict:
        return {
            "mode": self.settings.mode,
            "enabled": self.enabled,
            "ready": self.ready,
            "wallet": mask(self.wallet_address),
            "last_error": self.last_error,
            "last_result": self.last_result,
            "slippage_bps": self.settings.slippage_bps,
            "max_slippage_bps": self.settings.max_slippage_bps,
            "funding_source": self.settings.funding_source,
            "asset": self.settings.asset,
            "round_seconds": self.settings.round_seconds,
        }

    # ------------------------------------------------------------------ persiapan
    def setup(self) -> None:
        wallets = self.api.wallets()
        if not wallets:
            raise AutoTradeError("tidak ada Prediction Wallet. Buat Prediction Account di app Binance dulu.")
        wanted = os.environ.get("BINANCE_PREDICTION_WALLET", "").strip().lower()
        chosen = next((w for w in wallets if wanted and str(w.get("walletAddress", "")).lower() == wanted),
                      wallets[0])
        self.wallet_address = str(chosen.get("walletAddress") or "")
        self.wallet_id = str(chosen.get("walletId") or "")
        if not self.wallet_address or not self.wallet_id:
            raise AutoTradeError("data wallet tidak lengkap dari API")
        self.ready = True

    def discover_topics(self, round_start: int | None = None, round_end: int | None = None) -> list[dict]:
        """Cari topik aset & durasi ini: lewat pencarian kata kunci DAN daftar market yang paling cepat
        berakhir (tidak bergantung judul). Catatan diagnosa disimpan di ``self.diag``."""
        self.diag: list[str] = []
        seen: dict[int, dict] = {}

        def add(topics: list[dict]) -> None:
            for t in topics:
                tid = t.get("marketTopicId")
                if tid is not None and int(tid) not in seen:
                    seen[int(tid)] = t

        for q in self.settings.queries:
            try:
                found = self.api.search(q, top_k=20)
                add(found)
                self.diag.append(f"cari '{q}': {len(found)} hasil"
                                 + "".join(f"\n      - {describe_topic(t)}" for t in found[:3]))
            except AutoTradeError as exc:
                self.diag.append(f"cari '{q}': error {exc}")
        for order in ("ASC", "DESC"):
            offset, pages = 0, 0
            while pages < 4:
                try:
                    topics, more = self.api.list_markets("END_DATE", order, offset=offset, limit=100)
                except AutoTradeError as exc:
                    self.diag.append(f"daftar market (END_DATE {order}): error {exc}")
                    break
                add(topics)
                asset = self.settings.asset
                mine = [t for t in topics if is_asset_topic(t, asset)]
                self.diag.append(f"daftar market END_DATE {order} hal.{pages + 1}: {len(topics)} topik, "
                                 f"{len(mine)} {asset}" + "".join(f"\n      - {describe_topic(t)}" for t in mine[:4]))
                pages += 1
                offset += len(topics)
                if not more or not topics:
                    break
        seconds = self.settings.round_seconds
        candidates = [t for t in seen.values()
                      if is_asset_topic(t, self.settings.asset) and is_duration_topic(t, seconds)]
        if round_start is not None and round_end is not None:
            def score(t: dict) -> float:
                s0, e0 = topic_window(t)
                if s0 is None or e0 is None:
                    return 1e9
                return abs(s0 - round_start) + abs(e0 - round_end)
            candidates.sort(key=score)
        from .rounds import tf_label

        self.diag.append(f"kandidat {self.settings.asset} {tf_label(seconds).lower()}: {len(candidates)}"
                         + "".join(f"\n      - {describe_topic(t)}" for t in candidates[:5]))
        return candidates

    def market_for_round(self, round_start: int, round_end: int, refresh: bool = False) -> RoundMarket | None:
        """Market untuk ronde [round_start, round_end). Hasil disimpan; target resmi di-refresh."""
        cached = self.markets.get(round_start)
        if cached and not refresh and (cached.start_price is not None or time.time() - cached.fetched_at < 2):
            return cached
        if cached:
            rm = parse_round_market(self.api.detail(cached.topic_id), cached.topic_id)
            self.markets[round_start] = rm
            return rm
        wait = self._not_found.get(round_start)
        if wait is not None and time.time() < wait[0]:
            return None
        topic_id = self._find_topic(round_start, round_end)
        if topic_id is None:
            delay = min(30.0, (wait[1] * 2) if wait else 2.0)
            self._not_found = {k: v for k, v in self._not_found.items() if k >= round_start - 3600}
            self._not_found[round_start] = (time.time() + delay, delay)
            return None
        self._not_found.pop(round_start, None)
        rm = parse_round_market(self.api.detail(topic_id), topic_id)
        self.markets[round_start] = rm
        for old in [k for k in self.markets if k < round_start - 3600]:
            del self.markets[old]
        return rm

    def _find_topic(self, round_start: int, round_end: int) -> int | None:
        def matches(start: float | None, end: float | None) -> bool:
            return start is not None and end is not None and abs(start - round_start) < 2 \
                and abs(end - round_end) < 2

        def from_seeds(seeds: list[int]) -> int | None:
            for seed in seeds:
                detail = self.api.detail(seed)
                hit = None
                if matches(to_seconds(detail.get("startDate")), to_seconds(detail.get("endDate"))):
                    hit = seed
                for item in detail.get("timeline") or []:
                    if hit is None and matches(to_seconds(item.get("startDate")), to_seconds(item.get("endDate"))):
                        hit = int(item["marketTopicId"])
                if hit is not None:
                    self.series_topics = [seed] + [t for t in self.series_topics if t != seed][:4]
                    return hit
            return None

        # 1) murah: topik seri yang sudah dikenal (timeline)
        known = ([self.settings.topic_id] if self.settings.topic_id else []) + \
            [t for t in self.series_topics if t != self.settings.topic_id]
        hit = from_seeds(known[:3])
        if hit is not None:
            return hit
        # 2) mahal: cari ulang (paling sering tiap 15 detik; tiap 60 detik bila terus tidak ketemu,
        #    mis. market durasi ini belum ada di Binance, supaya tidak membebani API)
        wait = 15 if self._discovery_misses < 8 else 60
        if time.time() - self._last_discovery < wait:
            return None
        self._last_discovery = time.time()
        candidates = self.discover_topics(round_start, round_end)
        for t in candidates:
            if matches(*topic_window(t)):
                self.series_topics = [int(t["marketTopicId"])] + self.series_topics[:4]
                self._discovery_misses = 0
                return int(t["marketTopicId"])
        hit = from_seeds([int(t["marketTopicId"]) for t in candidates[:5]])
        self._discovery_misses = 0 if hit is not None else self._discovery_misses + 1
        return hit

    # ------------------------------------------------------------------ eksekusi
    def execute(self, side: str, stake: float, max_price: float, round_start: int,
                round_end: int, mode: str | None = None, min_stake: float | None = None,
                min_profit: float | None = None, max_stake: float | None = None,
                guard: Callable[[], str] | None = None, raw_book: Any = None) -> dict:
        """Coba beli. Selalu mengembalikan dict hasil (tidak melempar error).

        ``min_stake``: jangan pernah membeli di bawah jumlah ini (likuiditas tipis -> dilewati).
        ``min_profit``: untung bila menang (lembar - taruhan, menurut quote) minimal sebesar ini. Bila
        kurang, quote diminta sekali lagi dengan taruhan yang cukup (maks ``max_stake``), atau dilewati.
        ``guard``: dipanggil tepat sebelum order dikirim; teks alasan = batal ("" = kirim).
        ``raw_book``: order book yang baru saja dibaca. Tidak dibaca lagi dan toleransi slippage langsung
        diminta selebar ruang sampai harga batas, jadi biasanya cukup satu quote (order lebih cepat sampai)."""
        floor = max(self.settings.min_order, min_stake or 0.0)
        result = {"side": side, "stake": stake, "max_price": max_price, "round_start": round_start,
                  "status": "DILEWATI", "reason": "", "price": None, "worst_price": None,
                  "shares": None, "order_id": None, "time": time.time(),
                  "mode": mode or self.settings.mode}
        mode = mode or self.settings.mode
        try:
            if mode == "off" or not self.enabled:
                result["reason"] = "auto-tembak mati"
                return self._finish(result)
            if stake <= 0:
                result["reason"] = "saran taruhan $0 (batas rugi harian/saldo)"
                return self._finish(result)
            if not self.ready:
                self.setup()
            rm = self.market_for_round(round_start, round_end)
            if rm is None:
                result["reason"] = "market ronde ini tidak ditemukan di API"
                return self._finish(result)
            if rm.trading_status and rm.trading_status.upper() != "OPEN":
                rm = self.market_for_round(round_start, round_end, refresh=True) or rm
                if rm.trading_status.upper() != "OPEN":
                    result["reason"] = f"market tidak menerima order (status {rm.trading_status})"
                    return self._finish(result)
            token = rm.tokens.get(side)
            if set(rm.tokens) != {"NAIK", "TURUN"} or rm.tokens["NAIK"] == rm.tokens["TURUN"] or not token:
                result["reason"] = f"token sisi {side} tidak dikenali (outcome: {list(rm.outcome_names.values())})"
                return self._finish(result)
            amount = stake
            liquidity = None
            try:
                book = summarize_book(self.api.order_book(rm.vendor, rm.market_id, token)
                                      if raw_book is None else raw_book, max_price)
                result["book"] = book
                liquidity = book["depth_le"] if book["levels"] else (None if book["unknown_levels"] else 0.0)
            except AutoTradeError:
                liquidity = None          # order book tidak terbaca: andalkan coba ulang di bawah
            if liquidity is not None:
                result["liquidity"] = liquidity
                amount = min(stake, int(liquidity * self.settings.liquidity_share * 100) / 100)
                if amount < floor:
                    book = result["book"]
                    if not book["levels"]:
                        result["reason"] = f"tidak ada penjual {side} di order book saat ini"
                    elif book["best_ask"] is not None and book["best_ask"] > max_price:
                        result["reason"] = (f"harga jual termurah {side} di app {book['best_ask']:.2%} "
                                            f"(data '{book['best_ask_raw']}', ${book['best_ask_usdt']:,.2f}) "
                                            f"> batas layak {max_price:.2%}; total dijual "
                                            f"${book['depth_all']:,.2f}")
                    else:
                        result["reason"] = (f"likuiditas tipis: hanya ${liquidity:,.2f} tersedia di harga "
                                            f"<= {max_price:.2%}"
                                            + (f" (minimal ${floor:,.2f})" if floor > self.settings.min_order else ""))
                    return self._finish(result)
            q = None
            base = self.settings.slippage_bps
            # Quote "lacks enough liquidity" sering berarti order tidak bisa terisi DALAM toleransi 1%
            # (lapisan termurah order book tipis), padahal masih banyak penjual di bawah harga batas.
            # Coba lagi dengan toleransi sampai harga batas layak (dihitung dari harga jual termurah).
            best = (result.get("book") or {}).get("best_ask")
            wide0 = self.settings.max_slippage_bps
            if best:
                wide0 = min(wide0, int((1.0 - best / max_price) * 10_000) - 5)
            slack = 0
            if best and raw_book is not None:
                base = min(int((1.0 - with_fee(best, rm.fee_rate_bps) / max_price) * 10_000) - 5,
                           self.settings.max_slippage_bps)
                if base < 10:
                    result["reason"] = f"harga jual termurah {side} {best:.2%} terlalu dekat dengan batas {max_price:.2%}"
                    return self._finish(result)
                # Quote kedua hanya bila toleransinya bisa melebar > 1,5 poin: tiap quote menunda order, dan
                # di gladi harga asli per detik cara ini membeli 7% lebih banyak dengan hasil sama baik.
                slack = 150
            q_slip = base
            tries = [amount, amount / 2, amount / 4]
            for attempt in [round(a, 2) for a in tries if round(a, 2) >= floor]:
                for slip_try in ([base, wide0] if wide0 > base else [base]):
                    try:
                        q = self.api.quote(self.wallet_address or "", token, attempt, slip_try,
                                           self.settings.funding_source, fee_rate_bps=rm.fee_rate_bps)
                        amount, q_slip = attempt, slip_try
                        break
                    except AutoTradeError as exc:
                        if not is_liquidity_error(exc):
                            raise
                if q is not None:
                    break
            if q is None:
                result["reason"] = (f"likuiditas tidak cukup, bahkan untuk ${max(min(tries[-1], amount), floor):,.2f}"
                                    + (f" (tersedia ${liquidity:,.2f} di <= {max_price:.2%})" if liquidity else ""))
                return self._finish(result)
            result["stake"] = stake = amount
            shares = from_wei(q.get("amountOut"))
            min_shares = from_wei(q.get("minReceive")) or shares
            if not shares or not min_shares or not q.get("quoteId"):
                result["reason"] = "quote tidak lengkap dari API"
                return self._finish(result)
            slip = q_slip
            # Ruang dari harga quote sampai harga batas layak: pakai sebagai toleransi slippage supaya
            # order tidak gagal karena order book bergeser sedikit, tetapi tidak pernah lebih mahal
            # dari batas (edge minimal tetap terpenuhi). Toleransi berlaku pada jumlah lembar:
            # harga terburuk = harga / (1 - slippage). Dipersempit bila quote lebar melewati batas.
            room = int((1.0 - (stake / shares) / max_price) * 10_000) - 5
            wide = min(room, self.settings.max_slippage_bps)
            if wide >= 10 and (wide > slip + slack or (wide < slip and stake / min_shares > max_price)):
                try:
                    q2 = self.api.quote(self.wallet_address or "", token, stake, wide,
                                        self.settings.funding_source, fee_rate_bps=rm.fee_rate_bps)
                    s2 = from_wei(q2.get("amountOut"))
                    m2 = from_wei(q2.get("minReceive")) or s2
                    if s2 and m2 and q2.get("quoteId") and stake / m2 <= max_price:
                        q, shares, min_shares, slip = q2, s2, m2, wide
                    else:
                        result["note"] = (f"quote toleransi {wide / 100:g}% tidak dipakai: harga terburuk "
                                          f"{stake / m2:.2%} > batas" if s2 and m2 else
                                          f"quote toleransi {wide / 100:g}% tidak lengkap")
                except AutoTradeError as exc:
                    result["note"] = clean_error(f"quote toleransi {wide / 100:g}% ditolak: {exc}", 160)
            result["slippage_bps"] = slip
            result["shares"] = shares
            result["price"] = stake / shares
            result["worst_price"] = stake / min_shares
            if result["worst_price"] > max_price:
                result["reason"] = (f"harga terburuk {result['worst_price']:.2%} > batas {max_price:.2%} "
                                    f"(termasuk biaya & slippage)")
                return self._finish(result)
            if min_profit and shares - stake < min_profit - 0.005:
                need = (math.ceil(min_profit * 1.02 * stake / (shares - stake) * 100) / 100
                        if shares > stake else math.inf)
                bigger = None
                if need <= (max_stake if max_stake is not None else stake):
                    try:
                        q3 = self.api.quote(self.wallet_address or "", token, need, slip,
                                            self.settings.funding_source, fee_rate_bps=rm.fee_rate_bps)
                        s3 = from_wei(q3.get("amountOut"))
                        m3 = from_wei(q3.get("minReceive")) or s3
                        if s3 and m3 and q3.get("quoteId") and need / m3 <= max_price:
                            bigger = (q3, s3, m3)
                    except AutoTradeError:
                        pass              # likuiditas tidak cukup untuk taruhan lebih besar
                if bigger is not None and bigger[1] - need >= min_profit - 0.005:
                    q, shares, min_shares = bigger
                    result["stake"] = stake = need
                    result["shares"] = shares
                    result["price"] = stake / shares
                    result["worst_price"] = stake / min_shares
                else:
                    result["reason"] = (f"untung bila menang hanya ${shares - stake:,.2f} untuk taruhan ${stake:,.2f} "
                                        f"(harga {result['price']:.2%} termasuk biaya; minimal ${min_profit:,.2f}"
                                        + (f", butuh ±${need:,.2f}" if need < math.inf else "") + ")")
                    return self._finish(result)
            result["reason"] = guard() if guard is not None else ""
            if result["reason"]:
                return self._finish(result)
            if mode != "nyata":
                result["status"] = "SIMULASI"
                result["reason"] = f"layak di {result['price']:.2%}; mode simulasi, order tidak dikirim"
                return self._finish(result)
            order = self.api.place(self.wallet_address or "", self.wallet_id or "", str(q["quoteId"]),
                                   slip, self.settings.account_type, self.settings.funding_source)
            result["order_id"] = order.get("orderId")
            result["status"] = "TERKIRIM"
            result["reason"] = (f"order MARKET FOK terkirim di ±{result['price']:.2%} "
                                f"(terburuk {result['worst_price']:.2%}, toleransi {slip / 100:g}%)")
            return self._finish(result)
        except AutoTradeError as exc:
            result["status"] = "GAGAL"
            result["reason"] = str(exc)
            self.last_error = str(exc)
            return self._finish(result)

    def _finish(self, result: dict) -> dict:
        self.last_result = result
        return result

    # ------------------------------------------------------------------ jual cepat
    def held_shares(self, token: str) -> float | None:
        """Lembar token ini yang benar-benar ada di wallet; None = tidak terbaca."""
        try:
            return _amount(self.api.position(self.wallet_address or "", token).get("shares")) or 0.0
        except AutoTradeError:
            return None

    def sell(self, side: str, shares: float, floor: float, round_start: int, round_end: int, raw_book: Any,
             before_send: Callable[[], None] | None = None) -> dict:
        """Jual ``shares`` lembar sisi ``side`` sekarang juga (uang asli). ``floor``: hasil bersih minimal (USDT);
        ordernya tidak dikirim, atau batal sendiri (FOK), bila yang diterima di bawah itu. ``raw_book``: order book
        sisi itu yang baru dibaca. ``before_send`` dipanggil tepat sebelum order dikirim.

        Selalu mengembalikan dict hasil. ``status``: TERKIRIM; DILEWATI (dicoba lagi nanti); GAGAL (ditolak API);
        TIDAK JELAS (jawabannya terputus: mungkin sudah terpasang, lihat ``find_sale``). ``expected``: perkiraan USDT
        bersih; ``too_small``: Binance menolak karena jumlahnya terlalu kecil."""
        qty, sent = floor_shares(shares), False
        result = {"side": side, "shares": qty, "floor": floor, "round_start": round_start, "status": "DILEWATI",
                  "reason": "", "expected": None, "worst": None, "price": None, "slippage_bps": None,
                  "order_id": None, "too_small": False, "time": time.time(), "mode": "nyata"}
        try:
            rm = self.market_for_round(round_start, round_end)
            token = rm.tokens.get(side) if rm is not None else None
            if rm is None or not token or qty <= 0:
                result["reason"] = "market/token ronde ini tidak ditemukan" if qty > 0 else "tidak ada lembar"
                return self._finish(result)
            fee = rm.fee_rate_bps
            seen, gross = sale_value(raw_book, qty, fee)
            if seen is None or gross is None or seen < floor:
                result["reason"] = "pembeli di app kurang atau harganya sudah turun"
                return self._finish(result)
            slip = self._sale_slippage(floor, seen)
            for again in (True, False):
                q = self.api.quote_sell(self.wallet_address or "", token, qty, slip, self.settings.funding_source,
                                        fee_rate_bps=fee)
                out, least = from_wei(q.get("amountOut")), from_wei(q.get("minReceive"))
                if not out or not q.get("quoteId"):
                    result["reason"] = "quote tidak lengkap dari API"
                    return self._finish(result)
                expected = net_proceeds(out, qty, seen, fee)
                worst = expected * min((least or out) / out, 1.0)
                result.update(expected=expected, worst=worst, price=expected / qty, slippage_bps=slip,
                              note=f"JUAL quote {out:.4f}, biaya {from_wei(q.get('feeAmount')) or 0:.4f}, harga "
                                   f"{q.get('averagePrice') or '-'}")
                if worst >= floor - 1e-6:
                    break
                slip = self._sale_slippage(floor, expected)      # harganya bergerak: persempit toleransinya
                if not again or slip < 1:
                    result["reason"] = (f"harga jual turun sebelum order dikirim (${expected:,.2f}, minimal "
                                        f"${floor:,.2f})")
                    return self._finish(result)
            if before_send is not None:
                before_send()
            sent = True
            order = self.api.place(self.wallet_address or "", self.wallet_id or "", str(q["quoteId"]), slip,
                                   self.settings.account_type, self.settings.funding_source)
            result["order_id"] = order.get("orderId")
            result["status"] = "TERKIRIM"
            result["reason"] = f"order jual {qty:g} lembar terkirim, perkiraan diterima ${expected:,.2f}"
            return self._finish(result)
        except AutoTradeError as exc:
            result["reason"] = str(exc)
            if is_liquidity_error(exc):
                return self._finish(result)              # pembelinya keburu habis: dicoba lagi
            result["status"] = "TIDAK JELAS" if sent and not is_refusal(exc) else "GAGAL"
            result["too_small"] = is_small_error(exc)
            self.last_error = str(exc)
            return self._finish(result)

    def _sale_slippage(self, floor: float, value: float) -> int:
        """Toleransi (bps) supaya hasil terburuk tepat di atas ``floor``; 0 bila sudah tidak ada ruang."""
        room = int((1.0 - floor / value) * 10_000) if value > 0 else 0
        return max(min(room, self.settings.max_slippage_bps), 0)

    def find_sale(self, side: str, shares: float, round_start: int, since: float) -> dict | None:
        """Order JUAL terisi sebanyak ``shares`` lembar untuk sisi & ronde ini sejak ``since`` di riwayat order: bot
        mati sebelum sempat mencatat id ordernya, atau dijual sendiri lewat app. Bentuknya sama dengan
        ``order_status``."""
        rm = self.markets.get(round_start)
        for o in self.api.orders(self.wallet_address or "", limit=20):
            if str(o.get("side") or "").upper() != "SELL" or (to_seconds(o.get("createTime")) or 0.0) < since:
                continue
            if rm is not None and (str(o.get("marketTopicId") or rm.topic_id) != str(rm.topic_id)
                                   or str(o.get("marketId") or rm.market_id) != str(rm.market_id)):
                continue
            status = parse_order(o)
            if (status["state"] == "TERISI" and outcome_side(str(o.get("outcome") or "")) == side
                    and abs((status["shares"] or 0.0) - shares) < 0.011):
                return status
        return None

    def official_end_price(self, round_start: int) -> float | None:
        """Harga akhir resmi (variantData.endPrice) ronde yang sudah selesai, bila sudah tersedia."""
        rm = self.markets.get(round_start)
        if rm is None:
            return None
        if rm.end_price is None and time.time() - rm.fetched_at >= 3:
            fresh = parse_round_market(self.api.detail(rm.topic_id), rm.topic_id)
            fresh.tokens = fresh.tokens or rm.tokens
            self.markets[round_start] = rm = fresh
        return rm.end_price

    def order_status(self, order_id: str) -> dict | None:
        """Cari order di riwayat. Hasil: {'state': TERISI|GAGAL|PROSES, 'usdt', 'shares', 'raw_status'}."""
        if not self.wallet_address:
            return None
        for o in self.api.orders(self.wallet_address, limit=20):
            if str(o.get("orderId")) == str(order_id):
                return parse_order(o)
        return None

    def redeem_claimable(self) -> list[str]:
        """Klaim kemenangan yang sudah bisa diklaim. Mengembalikan daftar tokenId yang diklaim."""
        if not self.settings.auto_redeem or not self.ready or self.settings.mode != "nyata":
            return []
        tokens = []
        for tab in (None, "ENDED", "SETTLED", "RESOLVED"):
            try:
                positions = self.api.positions(self.wallet_address or "", tab=tab)
            except AutoTradeError:
                continue
            tokens.extend(str(p["tokenId"]) for p in positions if p.get("canClaim") and p.get("tokenId"))
        now = time.time()
        tokens = sorted(t for t in set(tokens) if self._unclaimable.get(t, 0.0) <= now)
        if not tokens:
            return []
        try:
            self.api.redeem(self.wallet_address or "", self.wallet_id or "", tokens)
            return tokens
        except AutoTradeError:
            if len(tokens) == 1:
                self._unclaimable[tokens[0]] = now + 3600
                raise
        # Satu posisi yang tidak bisa diklaim (mis. sisa < 0,01 lembar setelah dijual) tidak boleh menahan yang lain.
        claimed = []
        for token in tokens:
            try:
                self.api.redeem(self.wallet_address or "", self.wallet_id or "", [token])
                claimed.append(token)
            except AutoTradeError as exc:
                self._unclaimable[token] = now + 3600
                self.last_error = str(exc)
        return claimed


def _amount(value: Any) -> float | None:
    """Jumlah USDT / lembar dari API: angka biasa, atau wei bila sangat besar."""
    number = to_float(value)
    return from_wei(value) if number is not None and number > 1e12 else number


def parse_order(o: dict) -> dict:
    """Satu baris riwayat order -> {'state': TERISI|GAGAL|PROSES, 'usdt', 'shares', 'raw_status', ...}."""
    raw = str(o.get("status") or "").upper()
    usdt, shares = _amount(o.get("filledUsdtAmount")), _amount(o.get("filledShareQty"))
    if any(w in raw for w in FAILED_WORDS):
        state = "GAGAL"
    elif any(w in raw for w in FILLED_WORDS) or (shares and shares > 0):
        state = "TERISI"
    else:
        state = "PROSES"
    took = None
    created, ended = to_float(o.get("createTime")), to_float(o.get("terminalTime"))
    if created and ended and ended >= created:
        took = (ended - created) / (1000.0 if created > 1e11 else 1.0)
    return {"state": state, "usdt": usdt, "shares": shares, "raw_status": raw, "raw": o,
            "seconds": took, "detail": order_detail(o), "order_id": o.get("orderId")}


def floor_shares(shares: float) -> float:
    """Lembar yang bisa dijual: dibulatkan ke bawah ke 0,01 (sama seperti tombol jual di app)."""
    return math.floor(shares * 100 + 1e-6) / 100


def sale_value(book: dict, shares: float, fee_bps: float | None = None) -> tuple[float | None, float | None]:
    """Bila ``shares`` lembar dijual sekarang ke pembeli di order book: (USDT bersih setelah biaya, harga rata-rata).
    (None, None) = pembelinya kurang."""
    bids = []
    for bid in book.get("bids") or []:
        price, size = parse_book_price(bid.get("price")), parse_book_size(bid.get("size"))
        if price is not None and size is not None:
            bids.append((price, size))
    left, value, gross = shares, 0.0, 0.0
    for price, size in sorted(bids, reverse=True):
        take = min(size, left)
        value += take * sell_net(price, fee_bps)
        gross += take * price
        left -= take
        if left <= 1e-9:
            return value, gross / shares
    return None, None


def net_proceeds(usdt: float, shares: float, expected: float, fee_bps: float | None = None) -> float:
    """USDT yang benar-benar diterima dari penjualan ``shares`` lembar menurut satu angka dari API. Dokumentasinya
    tidak menyebut apakah angka itu sudah dipotong biaya. Harga app selalu bulat per sen, jadi biasanya terlihat dari
    situ; bila tidak (terisi di beberapa harga), yang paling dekat dengan ``expected`` (perkiraan bersih)."""
    unit, rate = usdt / shares, (200.0 if fee_bps is None else max(fee_bps, 0.0)) / 10_000
    if not 0 < unit < 1 or rate <= 0:
        return usdt
    price = unit / (1 - rate) if unit <= 0.5 * (1 - rate) else (unit + rate) / (1 + rate)    # bila sudah bersih
    whole, whole_net = (abs(x * 100 - round(x * 100)) < 0.03 for x in (unit, price))
    after = shares * sell_net(unit, fee_bps)
    if whole != whole_net:
        return after if whole else usdt
    return min((usdt, after), key=lambda value: abs(value - expected))


DETAIL_KEYS = ("fillPercentage", "networkFee", "marketProviderFee", "price", "vendor")


def order_detail(order: dict) -> str:
    """Ringkasan isi order dari riwayat (untuk mencari tahu kenapa order gagal): persentase terisi,
    biaya jaringan, dan kolom tambahan apa pun yang menyebut alasan/error. Tanpa id dompet."""
    parts = []
    for key in DETAIL_KEYS:
        value = order.get(key)
        if value not in (None, "", "0", 0):
            parts.append(f"{key}={value}")
    for key, value in order.items():
        low = str(key).lower()
        if value in (None, "") or key in DETAIL_KEYS:
            continue
        if any(w in low for w in ("reason", "error", "msg", "message", "remark", "fail", "code", "desc")):
            parts.append(f"{key}={str(value)[:80]}")
    return clean_error("; ".join(parts), 240)


def clean_error(text: str, limit: int = 180) -> str:
    """Buang query string (timestamp/signature) dan potong pesan error yang panjang."""
    text = re.sub(r"\?[^\s'\")]*", "?…", text)
    text = re.sub(r"(signature|apikey|api_key|secret)=[^&\s'\")]*", r"\1=…", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_book_price(raw: Any) -> float | None:
    """Harga order book -> 0..1. Mendukung desimal (0.995), persen (99.5) dan wei (18 desimal)."""
    v = to_float(raw)
    if v is None or v <= 0:
        return None
    if v > 1e12:
        return from_wei(raw)
    if v <= 1.0:
        return v
    if v <= 100.0:
        return v / 100.0
    return None


def parse_book_size(raw: Any) -> float | None:
    v = to_float(raw)
    if v is None or v <= 0:
        return None
    return from_wei(raw) if v > 1e12 else v


def summarize_book(book: dict, max_price: float) -> dict:
    """Ringkas order book: harga jual termurah, harga beli tertinggi, USDT tersedia <= max_price dan total."""
    levels, unknown = [], 0
    bids = [parse_book_price(b.get("price")) for b in book.get("bids") or [] if parse_book_size(b.get("size"))]
    for ask in book.get("asks") or []:
        price, size = parse_book_price(ask.get("price")), parse_book_size(ask.get("size"))
        if price is None or size is None:
            unknown += 1
            continue
        levels.append((price, size, str(ask.get("price"))))
    levels.sort()
    depth_le = sum(p * q for p, q, _ in levels if p <= max_price)
    depth_all = sum(p * q for p, q, _ in levels)
    best = levels[0] if levels else None
    return {"best_ask": best[0] if best else None, "best_ask_raw": best[2] if best else None,
            "best_bid": max((b for b in bids if b is not None), default=None),
            "best_ask_usdt": best[0] * best[1] if best else 0.0, "depth_le": depth_le,
            "depth_all": depth_all, "levels": len(levels), "unknown_levels": unknown}


def book_liquidity_usdt(book: dict, max_price: float) -> float:
    """USDT yang bisa dibelanjakan pada ask dengan harga <= max_price."""
    return summarize_book(book, max_price)["depth_le"]


def is_refusal(exc: Exception) -> bool:
    """Server menjawab dengan penolakan, jadi ordernya pasti tidak terpasang (bukan jaringan putus / error 5xx)."""
    return exc.__cause__.__class__.__name__ in ("BadRequestError", "UnauthorizedError", "ForbiddenError",
                                                "NotFoundError", "RateLimitBanError", "TooManyRequestsError",
                                                "RequiredError", "ClientError")


def is_small_error(exc: Exception) -> bool:
    """Binance menolak karena jumlah ordernya terlalu kecil."""
    text = str(exc).lower()
    return "too small" in text or "minimum" in text


def is_liquidity_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "-9000" in text and ("liquidity" in text or "smaller amount" in text)


def run_test_order(trader: "AutoTrader", rm: RoundMarket, side: str, amount: float,
                   confirm: Callable[[str], bool], out: Callable[[str], None] = print,
                   poll_seconds: float = 30.0, sleep: Callable[[float], None] = time.sleep,
                   slippage_bps: int | None = None) -> dict:
    """Satu order ASLI kecil untuk menguji alur. Konfirmasi diminta DULU, lalu quote dan order
    dikirim seketika (seperti auto-tembak) supaya quote tidak kedaluwarsa/harga tidak bergeser."""
    token = rm.tokens[side]
    wallet = trader.wallet_address or ""
    st = trader.settings
    slip = int(slippage_bps or st.slippage_bps)
    out(f"  [INFO]  market: tarif biaya {rm.fee_rate_bps if rm.fee_rate_bps is not None else '-'} bps, "
        f"slippage bawaan market {rm.slippage_bps if rm.slippage_bps is not None else '-'} bps; "
        f"dipakai slippage {slip} bps, dana {st.funding_source}, akun {st.account_type}")
    book = summarize_book(trader.api.order_book(rm.vendor, rm.market_id, token), 1.0)
    if book["best_ask"] is None:
        out(f"  [GAGAL] tidak ada penjual {side} saat ini. Coba lagi di awal/tengah ronde berikutnya.")
        return {"status": "TANPA_PENJUAL"}
    out(f"  [OK]    order book {side}: harga jual termurah {book['best_ask']:.2%} "
        f"(${book['best_ask_usdt']:,.2f}), total dijual ${book['depth_all']:,.2f}")
    if not confirm(f"\n  >>> Ketik YA untuk MEMBELI {side} ${amount:g} dengan UANG ASLI "
                   f"(sekitar {book['best_ask']:.0%}): "):
        out("  Dibatalkan. Tidak ada order.")
        return {"status": "BATAL"}
    t0 = time.time()
    q = trader.api.quote(wallet, token, amount, slip, st.funding_source, fee_rate_bps=rm.fee_rate_bps)
    shares = from_wei(q.get("amountOut"))
    min_shares = from_wei(q.get("minReceive")) or shares
    if not shares or not q.get("quoteId"):
        out(f"  [GAGAL] quote tidak lengkap: {sorted(q.keys())}")
        return {"status": "QUOTE_GAGAL"}
    order = trader.api.place(wallet, trader.wallet_id or "", str(q["quoteId"]), slip,
                             st.account_type, st.funding_source)
    took = (time.time() - t0) * 1000
    fee = from_wei(q.get("feeAmount")) or 0.0
    expire = to_seconds(q.get("expireAt"))
    left = f"{expire - t0:.1f} dtk" if expire else "-"
    out(f"  [OK]    quote: bayar ${amount:g} -> {shares:.4f} lembar (harga {amount / shares:.2%}, "
        f"terburuk {amount / min_shares:.2%}); biaya {fee:.4f} USDT; tarif {q.get('feeRateBps')} bps; "
        f"masa berlaku quote {left}")
    order_id = order.get("orderId")
    out(f"  [OK]    order terkirim {took:.0f} ms setelah quote: orderId {order_id}")
    state = None
    waited = 0.0
    while waited < poll_seconds:
        sleep(2.0)
        waited += 2.0
        state = trader.order_status(str(order_id)) if order_id else None
        if state:
            out(f"          status: {state['raw_status'] or '-'} -> {state['state']} | "
                f"terisi USDT {state.get('usdt')} | lembar {state.get('shares')}")
            if state["state"] in ("TERISI", "GAGAL"):
                break
        else:
            out(f"          ({waited:.0f} dtk) order belum muncul di riwayat…")
    if state and state.get("raw") and state["state"] != "TERISI":
        raw = {k: v for k, v in state["raw"].items() if v not in (None, "", [])}
        out(f"  [DIAGNOSA] data order mentah: {json.dumps(raw, ensure_ascii=False)[:900]}")
    try:
        held = [p for p in trader.api.positions(wallet) if str(p.get("tokenId")) == str(token)]
    except AutoTradeError as exc:
        held = []
        out(f"  [INFO]  posisi tidak terbaca: {exc}")
    for p in held[:1]:
        out(f"  [OK]    posisi di wallet: {p.get('outcomeName')} | lembar {p.get('shares')} | "
            f"harga rata2 {p.get('avgPrice')} | modal {p.get('totalCost')} | jika menang {p.get('toWin')}")
    if not held:
        out("  [INFO]  posisi belum terlihat (bisa butuh beberapa detik). Cek tab Posisi di app.")
    return {"status": "TERKIRIM", "order_id": order_id, "state": state["state"] if state else None,
            "position": bool(held)}


def mask(text: str | None) -> str:
    if not text:
        return ""
    return text if len(text) <= 10 else f"{text[:6]}…{text[-4:]}"


def build_from_env(state_path: str | None, log: Callable[[str, str], None], asset: str = "BTC",
                   switch: AutoSwitch | None = None, round_seconds: int = 300) -> AutoTrader | None:
    """AutoTrader untuk satu market (aset + durasi) dari variabel lingkungan; None bila auto-tembak
    tidak dikonfigurasi."""
    settings = AutoSettings.from_env(asset, round_seconds)
    key = os.environ.get("BINANCE_API_KEY", "").strip()
    secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    if settings.mode == "off" and not (key and secret):
        return None
    try:
        api = PredictionAPI(key, secret, base_path=os.environ.get("BINANCE_API_BASE") or None)
    except AutoTradeError as exc:
        log("warning", f"Auto-tembak tidak aktif: {exc}")
        return None
    return AutoTrader(api, settings, state_path=state_path, log=log, switch=switch)
