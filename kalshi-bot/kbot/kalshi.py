"""Klien REST Kalshi (order V2, harga dolar fixed-point)."""
import base64
import datetime as dt
import logging
import time
from dataclasses import dataclass

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

log = logging.getLogger("kalshi")
PROD = "https://api.elections.kalshi.com"
ROOT = "/trade-api/v2"


class KalshiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status


def parse_ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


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

    @classmethod
    def parse(cls, m):
        k = m.get("floor_strike")
        return cls(m["ticker"], m["event_ticker"], parse_ts(m["open_time"]),
                   parse_ts(m["close_time"]), float(k) if k else None,
                   m["status"], m.get("result") or "", m.get("exchange_index", 0))


@dataclass
class Book:
    """Level terbaik dulu: [(harga beli, jumlah)] untuk membeli YES dan NO."""
    yes_asks: list
    no_asks: list

    @classmethod
    def parse(cls, d):
        # Kalshi hanya mengirim bid. Ask YES = 1 - bid NO, dan sebaliknya.
        def flip(levels):
            out = [(round(1 - float(p), 4), float(q)) for p, q in levels or []]
            return sorted(out)
        b = d["orderbook_fp"]
        return cls(flip(b.get("no_dollars")), flip(b.get("yes_dollars")))

    @property
    def mid(self):
        if not self.yes_asks or not self.no_asks:
            return None
        return (self.yes_asks[0][0] + 1 - self.no_asks[0][0]) / 2

    @property
    def spread(self):
        return self.yes_asks[0][0] + self.no_asks[0][0] - 1


class Kalshi:
    def __init__(self, key_id="", key_path=""):
        self.base = PROD
        self.key_id = key_id
        self.key = None
        self.http = requests.Session()
        if key_id and key_path:
            with open(key_path, "rb") as f:
                self.key = serialization.load_pem_private_key(f.read(), None)

    def _headers(self, method, path):
        if not self.key:
            raise KalshiError(401, "API key Kalshi belum diisi")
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

    def _call(self, method, path, params=None, body=None, auth=False, tries=3):
        path = ROOT + path
        for i in range(tries):
            last = i == tries - 1
            try:
                r = self.http.request(
                    method, self.base + path, params=params, json=body,
                    headers=self._headers(method, path) if auth else None,
                    timeout=8)
            except requests.RequestException:
                if last:
                    raise
                time.sleep(0.5 * (i + 1))
                continue
            if r.status_code < 300:
                return r.json()
            if last or (r.status_code != 429 and r.status_code < 500):
                raise KalshiError(r.status_code, r.text)
            time.sleep(1.5 * (i + 1))

    # --- publik ---
    def markets(self, series, status="open", limit=5, cursor=""):
        r = self._call("GET", "/markets", {
            "series_ticker": series, "status": status, "limit": limit,
            "cursor": cursor})
        return [Market.parse(m) for m in r["markets"]], r.get("cursor", "")

    def market(self, ticker):
        return Market.parse(self._call("GET", f"/markets/{ticker}")["market"])

    def book(self, ticker):
        return Book.parse(self._call("GET", f"/markets/{ticker}/orderbook",
                                     {"depth": 20}))

    def fee_rate(self, series):
        s = self._call("GET", f"/series/{series}")["series"]
        if not str(s.get("fee_type", "")).startswith("quadratic"):
            raise KalshiError(0, f"jenis biaya tak dikenal: {s.get('fee_type')}")
        return 0.07 * float(s.get("fee_multiplier", 1))

    def brti_avg(self, event):
        """[(detik, rata-rata BRTI 60 detik terakhir)] selama 1 jam terakhir."""
        d = self._call("GET", f"/live_data/events/{event}", tries=1)
        return [(p["t"] / 1000, float(p["v"]))
                for p in d["live_data"]["details"]["timeseries"]]

    def candles(self, tickers, start, end):
        r = self._call("GET", "/markets/candlesticks", {
            "market_tickers": ",".join(tickers), "start_ts": int(start),
            "end_ts": int(end), "period_interval": 1}, tries=6)
        return {m["market_ticker"]: m["candlesticks"] for m in r["markets"]}

    # --- akun ---
    def balance(self, exchange_index):
        r = self._call("GET", "/portfolio/balance",
                       {"exchange_index": exchange_index}, auth=True)
        return float(r["balance_dollars"])

    def position(self, ticker):
        """Kontrak bersih: + untuk YES, - untuk NO."""
        r = self._call("GET", "/portfolio/positions", {"ticker": ticker},
                       auth=True)
        for p in r.get("market_positions", []):
            if p["ticker"] == ticker:
                return float(p["position_fp"])
        return 0.0

    def buy(self, ticker, side, count, price, client_id):
        """Beli YES/NO dengan IOC: terisi seketika atau batal, tak menggantung.

        Tidak pernah diulang otomatis, supaya timeout tak jadi order ganda.
        Hasil: (jumlah terisi, harga rata-rata sisi itu, total biaya).
        """
        yes = side == "yes"
        r = self._call("POST", "/portfolio/events/orders", body={
            "ticker": ticker, "client_order_id": client_id,
            "side": "bid" if yes else "ask", "count": f"{count:.2f}",
            "price": f"{price if yes else 1 - price:.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross"},
            auth=True, tries=1)
        n = float(r["fill_count"])
        if n <= 0:
            return 0.0, 0.0, 0.0
        avg = float(r.get("average_fill_price") or (price if yes else 1 - price))
        return n, (avg if yes else 1 - avg), float(r.get("average_fee_paid") or 0) * n
