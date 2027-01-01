"""Klien REST Kalshi (order V2, harga dolar fixed-point)."""
import base64
import datetime as dt
import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

log = logging.getLogger("kalshi")
PROD = "https://api.elections.kalshi.com"
ROOT = "/trade-api/v2"
ENOUGH = 20  # kontrak; harga terbaik yang isinya kurang dari ini hanya sisa
MINS = {"fifteen_min": 15, "five_min": 5}  # panjang ronde yang diikuti bot
CENT = ((0.0, 1.0, 0.01),)  # harga per 1 sen: sah di semua pasar Kalshi


def unseen(least):
    """`limit` untuk daftar pasar: paling sedikit `least`, berganti tiap detik.

    Kalshi menjawab alamat yang sama dengan jawaban yang sama selama 15 detik
    atau lebih. Di pergantian ronde, itu daftar yang belum memuat ronde barunya.
    """
    return least + int(time.time()) % 900


REFUSED = {
    "insufficient_balance": "saldo di bursa kripto kurang",
    "insufficient_shard_balance": "bursa kripto belum pernah diisi saldo",
    "permission_denied": "API key ini tidak boleh membeli",
    "trading_is_paused": "Kalshi sedang menghentikan perdagangan",
    "exchange_is_paused": "Kalshi sedang menghentikan bursa",
    "market_inactive": "pasarnya tidak sedang buka",
    "invalid_price": "harga ordernya tidak sah",
    "TRADING_BLOCKED": "akun ini tidak boleh bertransaksi; hubungi Kalshi",
    "too_many_requests": "terlalu banyak permintaan sekaligus"}


class KalshiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status, self.code = status, ""
        try:
            d = json.loads(body)
            self.code = (d.get("error") or d).get("code") or ""
        except (ValueError, AttributeError):
            pass

    @property
    def refused(self):
        """Pasti ditolak? 408 dan 5xx: order mungkin tetap diproses."""
        return (400 <= self.status < 500 and self.status != 408
                and self.code not in ("order_in_progress",
                                      "order_already_exists"))

    @property
    def reason(self):
        """Alasan penolakan order yang bisa dibaca pengguna."""
        if self.code in REFUSED:
            return REFUSED[self.code]
        if self.status == 403:  # kalimat panjang dengan garis bawah
            return "lokasi atau akun tidak diizinkan: " + (
                self.code.replace("_", " ") or str(self))[:200]
        return self.code or str(self)[:120]


# Gangguan jaringan, atau jawaban Kalshi yang tidak bisa dibaca.
NET = (requests.RequestException, KalshiError, KeyError, ValueError, IndexError)


def load_key(pem):
    """Kunci privat dari isi file PEM. ValueError kalau tak bisa dipakai."""
    try:
        key = serialization.load_pem_private_key(pem, None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ValueError("Kunci privat tidak bisa dibaca") from None
    if not isinstance(key, (Ed25519PrivateKey, RSAPrivateKey)):
        raise ValueError("Jenis kunci ini tidak dipakai Kalshi")
    return key


def parse_ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def coin_of(series):
    """Nama tampilan satu seri: KXBTC15M -> BTC, KXBTC5M -> BTC5m."""
    name = series.removeprefix("KX")
    if name.endswith("15M"):
        return name[:-3]
    return name[:-2] + "5m" if name.endswith("5M") else name


def is_five(ticker):
    """Pasar 5 menit? KXBTC5M-... ya, KXBTC15M-... bukan."""
    return coin_of(ticker.split("-")[0]).endswith("5m")


def fee(price, count, rate=0.07):
    """Biaya taker dalam dolar, dibulatkan ke atas ke $0,0001."""
    raw = rate * count * price * (1 - price)
    return -int(-round(raw * 1e4, 6) // 1) / 1e4


@dataclass
class Market:
    ticker: str
    event: str
    open_ts: float
    close_ts: float
    strike: float | None
    status: str
    result: str
    exchange_index: int
    digits: int = 2
    name: str = ""
    grid: tuple = CENT  # harga YES yang diterima: (dari, sampai, kelipatan)

    @classmethod
    def parse(cls, m):
        # floor_strike kadang dibulatkan (DOGE); custom_strike yang persis.
        extra = m.get("custom_strike") or {}
        k = extra.get("floor_strike") or m.get("floor_strike")
        if m.get("strike_type") != "greater_or_equal":
            k = None
        return cls(m["ticker"], m["event_ticker"], parse_ts(m["open_time"]),
                   parse_ts(m["close_time"]), float(k) if k else None,
                   m["status"], m.get("result") or "",
                   m.get("exchange_index", 0),
                   int(extra.get("round_digits") or 2),
                   m.get("yes_sub_title") or "",
                   tuple((float(x["start"]), float(x["end"]), float(x["step"]))
                         for x in m.get("price_ranges") or ()) or CENT)

    @property
    def series(self):
        return self.ticker.split("-")[0]

    def snap(self, side, price):
        """Harga beli tertinggi yang sah dan tidak melebihi `price`.

        Kalshi menolak order yang harganya di luar kelipatan pasarnya: 1 sen di
        pasar 5 menit; 0,1 sen di atas 90 sen di pasar kripto 15 menit.
        """
        found = []
        for low, high, step in self.grid:
            if side == "yes" and price > low - 1e-9:
                n = math.floor((min(price, high) - low) / step + 1e-6)
                found.append(low + n * step)
            elif side == "no" and 1 - price < high + 1e-9:
                n = math.ceil((max(1 - price, low) - low) / step - 1e-6)
                found.append(1 - low - n * step)
        return round(max(found), 4)


def price_for(levels, n=ENOUGH):
    """Harga beli terburuk untuk `n` kontrak; None kalau tidak ada penjual.

    Harga terbaik sering tinggal sisa (0,01 kontrak pun masih tercatat) sesaat
    sebelum pasar pindah. Pasar yang seluruhnya tipis: harga terbaiknya.
    """
    have = 0.0
    for price, qty in levels:
        have += qty
        if have >= n:
            return price
    return levels[0][0] if levels else None


@dataclass
class Book:
    """Level terbaik dulu: [(harga beli, jumlah)] untuk membeli YES dan NO."""
    yes_asks: list
    no_asks: list

    @classmethod
    def of(cls, yes_bids, no_bids):
        """Kalshi hanya mengirim bid. Ask YES = 1 - bid NO, dan sebaliknya."""
        def flip(levels):
            return sorted((round(1 - float(p), 4), float(q))
                          for p, q in levels or ())
        return cls(flip(no_bids), flip(yes_bids))

    @classmethod
    def parse(cls, d):
        b = d["orderbook_fp"]
        return cls.of(b.get("yes_dollars"), b.get("no_dollars"))

    @property
    def top(self):
        """Harga ask terbaik (YES, NO); None untuk sisi yang kosong."""
        return tuple(x[0][0] if x else None
                     for x in (self.yes_asks, self.no_asks))

    @property
    def mid(self):
        """Harga pasar; sisa kecil di harga terbaik tidak dihitung."""
        if not self.yes_asks or not self.no_asks:
            return None
        return self.lean

    @property
    def lean(self):
        """Seperti `mid`, tapi sisi yang kosong dianggap berharga $1.

        Menjelang tutup, sisi yang hampir pasti menang sering tak dijual lagi.
        Hanya untuk ditampilkan; belajar dan membeli tetap butuh dua sisi.
        """
        if not self.yes_asks and not self.no_asks:
            return None
        up, down = price_for(self.yes_asks), price_for(self.no_asks)
        return ((1.0 if up is None else up) + 1
                - (1.0 if down is None else down)) / 2

    @property
    def asks(self):
        """Harga UP dan DOWN sekarang; None kalau tidak ada yang menjual.

        Arah yang tidak dijual siapa pun dinilai di harga pembelinya: menawar UP
        di 97 sen sama dengan menjual DOWN di 3 sen.
        """
        up, down = price_for(self.yes_asks), price_for(self.no_asks)
        if up is None and down is None:
            return None
        return (round(1 - down, 4) if up is None else up,
                round(1 - up, 4) if down is None else down)

    @property
    def spread(self):
        # Dibulatkan: 0.97 + 0.05 - 1 di komputer sedikit lebih dari 0.02.
        return round(price_for(self.yes_asks) + price_for(self.no_asks) - 1, 4)


class Kalshi:
    def __init__(self, key_id="", key_path=""):
        self.base = PROD
        self.key_id = key_id
        self.key, self.key_error = None, "API key Kalshi belum diisi"
        self.http = requests.Session()
        self.lock = threading.Lock()
        self.cats = {}
        self.tokens, self.refill = 200.0, time.time()
        if key_id and key_path:
            # Kunci rusak tak boleh menghentikan simulasi, yang tak butuh kunci.
            try:
                self.key = load_key(Path(key_path).read_bytes())
            except OSError:
                self.key_error = f"File kunci tidak bisa dibuka: {key_path}"
            except ValueError as e:
                self.key_error = str(e)

    def sign(self, method, path):
        """Header tanda tangan. path tanpa parameter, mis. /trade-api/v2/..."""
        if not self.key:
            raise KalshiError(401, self.key_error)
        ts = str(int(time.time() * 1000))
        msg = (ts + method + path).encode()
        if isinstance(self.key, Ed25519PrivateKey):
            sig = self.key.sign(msg)
        else:
            sig = self.key.sign(msg, padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
        return {"KALSHI-ACCESS-KEY": self.key_id,
                "KALSHI-ACCESS-TIMESTAMP": ts,
                "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode()}

    def throttle(self, cost, urgent):
        """Jaga di bawah batas Kalshi (200 token/detik). Order tak antre."""
        while True:
            with self.lock:
                now = time.time()
                self.tokens = min(200.0, self.tokens + (now - self.refill) * 150)
                self.refill = now
                if urgent or self.tokens >= cost:
                    self.tokens -= cost
                    return
            time.sleep(0.03)

    def _call(self, method, path, params=None, body=None, auth=False, tries=3):
        path, i = ROOT + path, 0
        while True:
            last = i >= tries - 1
            # Biaya tiap permintaan menurut header x-ratelimit-cost.
            cost = {"candlesticks": 50, "series": 100}
            self.throttle(cost.get(path.rsplit("/", 1)[1], 10),
                          method != "GET")
            try:
                r = self.http.request(
                    method, self.base + path, params=params, json=body,
                    headers=self.sign(method, path) if auth else None,
                    timeout=8)
            except requests.RequestException:
                if last:
                    raise
                i += 1
                time.sleep(0.5 * i)
                continue
            if r.status_code < 300:
                return r.json()
            if r.status_code == 429 and self.key and not auth:
                auth = True  # kuota alamat IP habis: pakai kuota akun sendiri
                continue
            if last or (r.status_code != 429 and r.status_code < 500):
                raise KalshiError(r.status_code, r.text)
            i += 1
            time.sleep(1.5 * i)

    # --- publik ---
    def markets(self, series, status="open", limit=5, cursor="", tries=3):
        r = self._call("GET", "/markets", {
            "series_ticker": series, "status": status, "limit": unseen(limit),
            "cursor": cursor}, tries=tries)
        return [Market.parse(m) for m in r["markets"]], r.get("cursor", "")

    def market(self, ticker):
        return Market.parse(self._call("GET", f"/markets/{ticker}")["market"])

    def by_tickers(self, tickers):
        r = self._call("GET", "/markets", {"tickers": ",".join(tickers),
                                           "limit": unseen(len(tickers))})
        return [Market.parse(m) for m in r["markets"]]

    def books(self, tickers):
        """Buku order banyak pasar dalam SATU permintaan."""
        r = self._call("GET", "/markets/orderbooks", {"tickers": tickers},
                       tries=1)
        return {b["ticker"]: Book.parse(b) for b in r["orderbooks"]}

    def prints(self, ticker, side, since):
        """Harga beli `side` yang dibayar orang (siapa pun) sejak `since`, urut."""
        r = self._call("GET", "/markets/trades", {
            "ticker": ticker, "min_ts": int(since), "limit": 1000},
            auth=bool(self.key), tries=1)
        got = [(parse_ts(t["created_time"]), float(t[f"{side}_price_dollars"]))
               for t in reversed(r["trades"])  # Kalshi: yang terbaru dulu
               if t["taker_outcome_side"] == side]
        return [p for at, p in sorted(got, key=lambda x: x[0]) if at >= since]

    def short_series(self):
        """Semua seri 15 menit dan 5 menit di Kalshi, ditemukan otomatis.

        coin: nama tampilan. src: koin sumber harganya; BTC 15 menit dan BTC
        5 menit memakai harga resmi yang sama.
        """
        out = []
        for cat in ("Crypto", "Commodities", "Financials"):
            # Kategori yang sudah berhasil tak diminta ulang saat coba lagi.
            if cat not in self.cats:
                self.cats[cat] = self._call(
                    "GET", "/series", {"category": cat}, tries=5)["series"]
            for s in self.cats[cat] or []:
                t, mins = s["ticker"], MINS.get(s.get("frequency"))
                if not mins or t.endswith("TEST"):
                    continue
                if not str(s.get("fee_type", "")).startswith("quadratic"):
                    continue
                avg60 = "CF Benchmarks" in [
                    x["name"] for x in s.get("settlement_sources") or []]
                if mins == 5 and not avg60:
                    continue  # cara membelinya baru diuji di kripto
                coin = coin_of(t)
                out.append({
                    "ticker": t, "rate": 0.07 * float(s["fee_multiplier"]),
                    "coin": coin, "src": coin.removesuffix("5m"),
                    "mins": mins, "avg60": avg60})
        return out

    def live(self, event):
        """[(detik, nilai)] 1 jam: TWAP 60 detik (kripto) / harga (lainnya)."""
        d = self._call("GET", f"/live_data/events/{event}", tries=1)
        return [(p["t"] / 1000, float(p["v"]))
                for p in d["live_data"]["details"]["timeseries"]]

    def candles(self, tickers, start, end):
        r = self._call("GET", "/markets/candlesticks", {
            "market_tickers": ",".join(tickers), "start_ts": int(start),
            "end_ts": int(end), "period_interval": 1}, tries=6)
        return {m["market_ticker"]: m["candlesticks"] for m in r["markets"]}

    # --- akun ---
    def key_info(self):
        """Nama dan izin API key ini -> (nama, {izin}). Kosong = izin penuh."""
        r = self._call("GET", "/api_keys", auth=True, tries=2)
        for k in r["api_keys"]:
            if k["api_key_id"] == self.key_id:
                return k.get("name") or "", set(k.get("scopes") or [])
        return "", None

    def balance(self, exchange_index):
        r = self._call("GET", "/portfolio/balance",
                       {"exchange_index": exchange_index}, auth=True)
        return float(r["balance_dollars"])

    def wallet(self):
        """Saldo di semua bursa -> (total, {bursa: saldo})"""
        r = self._call("GET", "/portfolio/balance", auth=True)
        return float(r["balance_dollars"]), {
            b["exchange_index"]: float(b["balance"])
            for b in r.get("balance_breakdown") or ()}

    def outcome(self, ticker, side, client_id):
        """Nasib satu order menurut catatan transaksi Kalshi.

        -> (jumlah terisi, harga rata-rata sisi itu, total biaya), atau None
        kalau order itu tidak tercatat. KalshiError kalau rinciannya belum
        lengkap, atau statusnya masih menunggu padahal order bot tidak pernah
        menunggu: catatannya menyusul beberapa saat.
        """
        r = self._call("GET", "/portfolio/orders",
                       {"ticker": ticker, "limit": 200}, auth=True)
        o = next((o for o in r["orders"]
                  if o.get("client_order_id") == client_id), None)
        if not o:
            return None
        if o.get("status") == "resting":
            raise KalshiError(503, "status ordernya belum final")
        n, oid = float(o["fill_count_fp"]), o["order_id"]
        if n <= 0:
            return 0.0, 0.0, 0.0
        r = self._call("GET", "/portfolio/fills", {"order_id": oid}, auth=True)
        got = [(float(f["count_fp"]), float(f[f"{side}_price_dollars"]),
                float(f["fee_cost"])) for f in r["fills"]
               if f["order_id"] == oid]
        if sum(q for q, _, _ in got) < n - 1e-9:
            raise KalshiError(503, "rincian transaksi belum lengkap")
        return (n, sum(q * p for q, p, _ in got) / n,
                sum(cost for _, _, cost in got))

    def buy(self, ticker, side, count, price, client_id, shard):
        """Beli YES/NO dengan IOC: terisi seketika atau batal, tak menggantung.

        Tidak pernah diulang otomatis, supaya timeout tak jadi order ganda.
        shard: bursa tempat pasar ini; menyebutnya lebih cepat daripada
        menyuruh Kalshi mencarinya.
        Hasil: (jumlah terisi, harga rata-rata sisi itu, total biaya).
        """
        yes = side == "yes"
        r = self._call("POST", "/portfolio/events/orders", body={
            "ticker": ticker, "client_order_id": client_id,
            "side": "bid" if yes else "ask", "count": f"{count:.2f}",
            "price": f"{price if yes else 1 - price:.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "exchange_index": shard}, auth=True, tries=1)
        n = float(r["fill_count"])
        if n <= 0:
            return 0.0, 0.0, 0.0
        avg = float(r.get("average_fill_price") or (price if yes else 1 - price))
        return n, (avg if yes else 1 - avg), float(r.get("average_fee_paid") or 0) * n
