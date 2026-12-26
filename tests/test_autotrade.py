"""Uji auto-tembak memakai SDK resmi Binance ke server prediksi tiruan (cek tanda tangan & parameter)."""
import hashlib
import hmac
import json
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("binance_sdk_w3w_prediction")

from btc5m_bot.autotrade import (AutoSettings, AutoTrader, PredictionAPI, looks_like_btc_5m,  # noqa: E402
                                 outcome_side, to_wei)

from btc5m_bot.orderlog import OrderLog  # noqa: E402
from btc5m_bot.telegram import Telegram  # noqa: E402
from test_engine_web import ROUND, make_engine, run_until, wiggle  # noqa: E402

KEY, SECRET = "kunci-uji", "rahasia-uji"
WEI = Decimal(10) ** 18
P = "/sapi/v1/w3w/wallet/prediction"


class FakePrediction:
    def __init__(self, wrap=False, price=0.98, outcomes=("Up", "Down")):
        self.wrap, self.price, self.outcomes = wrap, price, outcomes
        self.search_works = True
        self.liquidity = None      # USDT yang tersedia di <= harga; None = tak terbatas
        self.book_works = True
        self.calls = []
        self.orders = []
        self.quotes = []           # slippageBps tiap quote
        self.history_status = "FILLED"
        self.spread = 0.02         # jarak penjual termurah - pembeli tertinggi
        self.min_fill_slip = 0     # quote ditolak "lacks liquidity" bila slippageBps < nilai ini
        self.resolved = {}         # topik -> {"Up": (winner, price), "Down": (...)} setelah market selesai
        self.settled = []          # posisi selesai (position/settled-history)
        self.settled_queries = []
        self.quota = {"dailyLimit": "5000", "remainingDailyLimit": "4310.5"}
        self.held = None           # lembar di wallet (position/token); None = API error
        self.sales = []            # order JUAL yang terkirim: {"shares", "usdt", "status", ...} = baris riwayat order
        self.sale_status = "FILLED"
        self.sale_error = None     # ("ERR", kode, pesan) untuk quote jual
        self.sale_quotes = []      # (lembar, slippageBps) tiap quote jual
        self.sale_time = (ROUND + 150) * 1000

    def _sell_quote(self, query):
        if self.sale_error:
            return self.sale_error
        shares, bid = Decimal(query["amountIn"]) / WEI, Decimal(str(round(self.price - self.spread, 3)))
        self.sale_quotes.append((float(shares), int(query["slippageBps"])))
        out = shares * (bid - Decimal("0.015") * min(bid, 1 - bid))           # biaya 1,5% (feeRateBps market ini)
        least = out * (1 - Decimal(query["slippageBps"]) / 10000)
        return {"quoteId": f"jual-{len(self.sale_quotes)}", "amountIn": query["amountIn"], "averagePrice": str(bid),
                "amountOut": str(int(out * WEI)), "minReceive": str(int(least * WEI)), "feeAmount": "0"}

    def _sell_order(self, query):
        shares, _ = self.sale_quotes[-1]
        net = float(self.price - self.spread) - 0.015 * min(self.price - self.spread, 1 - self.price + self.spread)
        filled = self.sale_status == "FILLED"
        self.sales.append({"orderId": f"j-{len(self.sales) + 1}", "status": self.sale_status, "side": "SELL",
                           "marketTopicId": 1000, "marketId": 5, "outcome": self.outcomes[0],
                           "filledUsdtAmount": f"{shares * net:.6f}" if filled else "0",
                           "filledShareQty": f"{shares:.4f}" if filled else "0",
                           "createTime": self.sale_time, "terminalTime": self.sale_time + 1200})
        if filled and self.held is not None:
            self.held -= shares
        return {"orderId": self.sales[-1]["orderId"]}

    def handle(self, method, path, query):
        self.calls.append((method, path, query))
        if path == f"{P}/wallet/list":
            return {"wallets": [{"walletAddress": "0xAbC0000000000000000000000000000000001234",
                                 "walletId": "w-77"}]}
        if path == f"{P}/balance/payment-options":
            return {"items": [{"accountType": "MPC", "availableBalanceDisplay": "140.52", "enabled": True}]}
        if path == f"{P}/quota/limit/status":
            return self.quota
        if path == f"{P}/category/list":
            return {"categories": [{"id": "crypto", "name": "Crypto", "subcategories": [{"id": "btc", "name": "BTC"}]}]}
        if path == f"{P}/market/list":
            # judul tanpa kata "5 menit" (mirip format rentang jam); dicocokkan lewat waktu mulai/selesai
            topics = [{"marketTopicId": 1000 + k, "title": f"Bitcoin Up or Down - 2:{5 * k:02d}PM ET",
                       "startDate": (ROUND + 300 * k) * 1000, "endDate": (ROUND + 300 * (k + 1)) * 1000,
                       "status": "REGISTERED"} for k in range(0, 2)]
            topics.append({"marketTopicId": 5000, "title": "ETH Up or Down", "startDate": ROUND * 1000,
                           "endDate": (ROUND + 300) * 1000})
            return {"marketTopics": topics if query.get("orderBy") == "ASC" else [], "hasMore": False}
        if path == f"{P}/market/search":
            if not self.search_works:
                return []
            return [{"marketTopicId": 900, "title": "BTC Up or Down - 5 Minutes", "slug": "btc-updown-5m"},
                    {"marketTopicId": 901, "title": "ETH Up or Down - 5 Minutes", "slug": "eth-updown-5m"}]
        if path == f"{P}/market/detail":
            tid = int(query["marketTopicId"])
            if tid == 900:
                return {"marketTopicId": 900, "title": "BTC Up or Down - 5 Minutes",
                        "startDate": (ROUND - 600) * 1000, "endDate": (ROUND - 300) * 1000,
                        "timeline": [{"marketTopicId": 1000 + k, "startDate": (ROUND + 300 * k) * 1000,
                                      "endDate": (ROUND + 300 * (k + 1)) * 1000} for k in range(-1, 3)]}
            k = tid - 1000
            res = self.resolved.get(tid) or {}

            def outcome(name, token, index):
                o = {"name": name, "tokenId": token, "index": index}
                if name in res:
                    o["winner"], o["price"] = res[name][0], res[name][1]
                return o
            return {"marketTopicId": tid, "title": "BTC Up or Down - 5 Minutes", "feeRateBps": 150,
                    "slippageBps": 300,
                    "startDate": (ROUND + 300 * k) * 1000, "endDate": (ROUND + 300 * (k + 1)) * 1000,
                    "variantData": {"type": "UP_DOWN", "startPrice": "59938.99",
                                    "priceFeedProvider": "BINANCE", "priceFeedSymbol": "BTCUSDT"},
                    "markets": [{"marketId": 5, "tradingStatus": "OPEN", "decimalPrecision": 2,
                                 "outcomes": [outcome(self.outcomes[0], "111", 0),
                                              outcome(self.outcomes[1], "222", 1)]}]}
        if path == f"{P}/order-book":
            if not self.book_works or self.liquidity is None:
                return None
            assert query["tokenId"] in ("111", "222") and query["marketId"] == "5"
            shares = self.liquidity / self.price
            return {"tokenId": query["tokenId"], "asks": [
                {"price": f"{self.price:.3f}", "size": f"{shares:.4f}"},
                {"price": "0.999", "size": "500"}],          # di atas batas: tidak dihitung
                "bids": [{"price": f"{self.price - self.spread:.3f}", "size": "50"}, {"price": "0.010", "size": "900"}]}
        if path == f"{P}/position/token":
            assert query["walletAddress"].startswith("0x") and query["tokenId"] in ("111", "222")
            return None if self.held is None else {"position": {"tokenId": query["tokenId"], "shares": str(self.held)}}
        if path == f"{P}/trade/get-quote" and query["side"] == "SELL":
            assert query["orderType"] == "MARKET" and query["tokenId"] in ("111", "222")
            return self._sell_quote(query)
        if path == f"{P}/trade/get-quote":
            if self.liquidity is not None and Decimal(query["amountIn"]) / WEI > Decimal(str(self.liquidity)):
                return ("ERR", -9000, "The market lacks enough liquidity for this trade. "
                                      "Please try a smaller amount.")
            if int(query["slippageBps"]) < self.min_fill_slip:
                self.quotes.append(int(query["slippageBps"]))
                return ("ERR", -9000, "The market lacks enough liquidity for this trade. "
                                      "Please try a smaller amount.")
            assert query["side"] == "BUY" and query["orderType"] == "MARKET"
            assert query["tokenId"] in ("111", "222") and int(query["slippageBps"]) > 0
            assert query["walletAddress"].startswith("0x")
            self.last_fee_rate = query.get("feeRateBps")
            amount = Decimal(query["amountIn"])
            out = amount / Decimal(str(self.price))
            slip = int(query["slippageBps"])
            self.quotes.append(slip)
            # toleransi berlaku pada jumlah lembar (seperti API asli): minReceive = out * (1 - slippage)
            return {"quoteId": "q-1", "amountIn": str(amount), "amountOut": str(int(out)),
                    "minReceive": str(int(out * (1 - Decimal(slip) / 10000))), "feeAmount": "0"}
        if path == f"{P}/trade/place-order-bundle" and query["quoteId"].startswith("jual-"):
            assert query["timeInForce"] == "FOK" and query["orderType"] == "MARKET" and "side" not in query
            assert query["quoteId"] == f"jual-{len(self.sale_quotes)}" and query["walletId"] == "w-77"
            return self._sell_order(query)
        if path == f"{P}/trade/place-order-bundle":
            assert query["quoteId"] == "q-1" and query["timeInForce"] == "FOK"
            assert query["orderType"] == "MARKET" and query["walletId"] == "w-77"
            assert query["accountType"] in ("SPOT", "FUNDING")
            self.orders.append(query)
            return {"orderId": f"o-{len(self.orders)}"}
        if path == f"{P}/order/history":
            filled = self.history_status == "FILLED"
            return {"orders": self.sales[::-1] + [
                               {"orderId": f"o-{i + 1}", "status": self.history_status,
                                "filledUsdtAmount": "20" if filled else "0",
                                "filledShareQty": "20.3" if filled else "0",
                                "createTime": 1796190450000, "terminalTime": 1796190452500}
                               for i in range(max(len(self.orders), 1))][::-1]}
        if path == f"{P}/position/settled-history":
            assert query["walletAddress"].startswith("0x") and int(query["limit"]) <= 100
            self.settled_queries.append(query)
            offset = int(query.get("offset") or 0)
            page = self.settled[offset:offset + int(query["limit"])]
            return {"totalCount": len(self.settled), "positions": page}
        if path == f"{P}/position/list":
            return {"positions": [{"tokenId": "111", "canClaim": True}]}
        if path == f"{P}/batch-redeem":
            return {"batchId": "b-1", "results": []}
        return None


def fake_api_server():
    """Server prediksi tiruan (generator); fixture ``fake_api`` ada di conftest.py."""
    fake = FakePrediction()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self, method):
            parts = urlsplit(self.path)
            raw = parts.query
            assert self.headers.get("X-MBX-APIKEY") == KEY, "header API key salah"
            unsigned, _, sig = raw.rpartition("&signature=")
            expected = hmac.new(SECRET.encode(), unsigned.encode(), hashlib.sha256).hexdigest()
            if sig != expected:
                self.send_response(401)
                self.end_headers()
                return
            query = dict(parse_qsl(unsigned))
            assert "timestamp" in query
            try:
                data = fake.handle(method, parts.path, query)
            except AssertionError as exc:
                body = json.dumps({"code": -1102, "msg": str(exc)}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if isinstance(data, tuple) and data[0] == "ERR":
                body = json.dumps({"code": data[1], "msg": data[2]}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if data is None:
                self.send_response(404)
                self.end_headers()
                return
            if fake.wrap:
                data = {"code": "000000", "data": data, "success": True}
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._do("GET")

        def do_POST(self):
            self._do("POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.base = f"http://127.0.0.1:{server.server_address[1]}"
    yield fake
    server.shutdown()


def make_trader(fake, mode="nyata", enabled=True, tmp_path=None):
    api = PredictionAPI(KEY, SECRET, base_path=fake.base)
    trader = AutoTrader(api, AutoSettings(mode=mode), state_path=str(tmp_path / "auto.json") if tmp_path else None)
    trader.enabled = enabled
    return trader


def test_helpers():
    assert to_wei(20) == str(20 * 10**18)
    assert to_wei(0.5) == str(5 * 10**17)
    assert outcome_side("Up") == "NAIK" and outcome_side("Naik") == "NAIK"
    assert outcome_side("Down") == "TURUN" and outcome_side("Turun") == "TURUN"
    assert outcome_side("Maybe") is None
    assert looks_like_btc_5m({"title": "BTC Up or Down - 5 Minutes"})
    assert looks_like_btc_5m({"slug": "btc-updown-5m"})
    assert not looks_like_btc_5m({"title": "BTC Up or Down - 15 Minutes"})
    assert not looks_like_btc_5m({"title": "ETH Up or Down - 5 Minutes"})


@pytest.mark.parametrize("wrap", [False, True])
def test_live_order_signed_and_sent(fake_api, wrap):
    fake_api.wrap = wrap
    trader = make_trader(fake_api)
    res = trader.execute("TURUN", 20, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "TERKIRIM", res["reason"]
    assert res["order_id"] == "o-1"
    assert res["price"] == pytest.approx(0.98, abs=1e-6)
    assert res["worst_price"] == pytest.approx(0.98 / 0.99, abs=1e-4)   # toleransi 1% pada lembar
    order = fake_api.orders[0]
    assert order["slippageBps"] == "100" and order["fundingSource"] == "MPC"   # ruang ke 99% < 1%
    quote = next(q for m, p, q in fake_api.calls if p.endswith("get-quote"))
    assert quote["tokenId"] == "222"                    # TURUN = Down
    assert quote["amountIn"] == str(20 * 10**18)
    rm = trader.markets[ROUND]
    assert rm.start_price == pytest.approx(59938.99) and rm.topic_id == 1000
    st = trader.order_status("o-1")
    assert st["state"] == "TERISI" and st["shares"] == pytest.approx(20.3)
    assert trader.redeem_claimable() == ["111"]


def test_discovery_by_time_window_when_search_fails(fake_api):
    fake_api.search_works = False
    trader = make_trader(fake_api, mode="simulasi")
    res = trader.execute("NAIK", 20, 0.99, ROUND + 300, ROUND + 600)
    assert res["status"] == "SIMULASI", res["reason"]
    assert trader.markets[ROUND + 300].topic_id == 1001
    assert any("kandidat BTC 5 menit" in d for d in trader.diag)
    # ronde berikutnya: cukup lewat seri yang sudah dikenal (tanpa pencarian ulang)
    before = len(fake_api.calls)
    trader.market_for_round(ROUND, ROUND + 300)
    paths = [p for _, p, _ in fake_api.calls[before:]]
    assert not any(p.endswith("/market/search") for p in paths)


def test_simulation_never_places_order(fake_api):
    trader = make_trader(fake_api, mode="simulasi")
    res = trader.execute("NAIK", 20, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "SIMULASI"
    assert fake_api.orders == []
    assert trader.redeem_claimable() == []


def test_skip_when_price_above_limit(fake_api):
    trader = make_trader(fake_api)
    res = trader.execute("NAIK", 20, 0.975, ROUND, ROUND + 300)
    assert res["status"] == "DILEWATI" and "harga terburuk" in res["reason"]
    assert fake_api.orders == []


def test_disabled_or_zero_stake(fake_api):
    assert make_trader(fake_api, enabled=False).execute("NAIK", 20, 0.99, ROUND, ROUND + 300)["status"] == "DILEWATI"
    res = make_trader(fake_api).execute("NAIK", 0, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "DILEWATI" and "$0" in res["reason"]
    assert fake_api.orders == []


def test_unknown_outcomes_refused(fake_api):
    fake_api.outcomes = ("Yes", "Yes")
    res = make_trader(fake_api).execute("NAIK", 20, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "DILEWATI" and "tidak dikenali" in res["reason"]
    assert fake_api.orders == []


def test_wrong_secret_fails_cleanly(fake_api):
    api = PredictionAPI(KEY, "rahasia-salah", base_path=fake_api.base)
    trader = AutoTrader(api, AutoSettings(mode="nyata"))
    trader.enabled = True
    res = trader.execute("NAIK", 20, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "GAGAL"
    assert "rahasia-salah" not in res["reason"] and SECRET not in res["reason"]


def test_daily_quota_read_and_missing(fake_api):
    api = make_trader(fake_api).api
    assert api.quota() == (5000.0, 4310.5)
    fake_api.quota = {"dailyLimit": None}
    assert api.quota() == (None, None)


def test_errors_are_sanitized():
    from btc5m_bot.autotrade import clean_error
    raw = ("Max retries exceeded with url: /sapi/v1/w3w/wallet/prediction/market/search?query=BTC&"
           "timestamp=1796195667499&signature=abcdef0123456789 (Caused by NewConnectionError('x'))" + "y" * 300)
    out = clean_error(raw)
    assert "signature" not in out and "abcdef0123456789" not in out and "timestamp" not in out
    assert len(out) <= 180


def test_toggle_persisted(fake_api, tmp_path):
    t = make_trader(fake_api, enabled=False, tmp_path=tmp_path)
    t.set_enabled(True)
    t2 = make_trader(fake_api, enabled=False, tmp_path=tmp_path)
    t2._load_state()
    assert t2.enabled is True


def test_engine_auto_execute_records_bet_and_official_strike(fake_api, tmp_path):
    def path(t):
        return 59938.99 + wiggle(t) if t < ROUND else 59938.99 - min(150.0, t - ROUND)

    eng, clock = make_engine(path, ROUND + 2, tmp_path)
    eng.trader = make_trader(fake_api)
    eng.bootstrap()
    eng.step()
    rs = eng.current
    # target resmi dari API dipakai sebagai sumber utama
    rm = eng.trader.market_for_round(rs.start, rs.end)
    rs.strike_api = rm.start_price
    eng.step()
    snap = eng.snapshot()
    assert snap["strike"] == pytest.approx(59938.99) and snap["strike_source"] == "resmi API Binance"
    clock.t = ROUND + 285
    checks = []
    eng._auto_execute(rs, "TURUN", 20, 0.99, checks=checks)
    bets = eng.account(with_recent=True)["recent"]
    assert bets[0]["sumber"] == "otomatis" and bets[0]["order_id"] == "o-1"
    assert bets[0]["untuk_dimenangkan"] == pytest.approx(20 / 0.98, abs=0.01)
    assert len(checks) == 1
    checks[0][3] = 0
    eng._check_order(checks[0], checks)
    assert checks == []
    assert eng.account(with_recent=True)["recent"][0]["untuk_dimenangkan"] == pytest.approx(20.3)
    assert eng.snapshot()["auto"]["mode"] == "nyata"


def test_official_strike_and_final_price_used(fake_api, tmp_path):
    from btc5m_bot.engine import RoundState

    rs = RoundState(ROUND, ROUND + 300, strike_ws=59860.24, strike_api=59860.25)
    assert rs.strike == pytest.approx(59860.25) and rs.strike_check == "resmi"
    rs.strike_api = 59800.0
    assert rs.strike_check == "beda"                  # selisih besar = salah market/sumber

    def path(t):
        return 59938.99 + wiggle(t) if t < ROUND else 59938.99 - min(150.0, t - ROUND)

    eng, clock = make_engine(path, ROUND + 2, tmp_path)
    eng.trader = make_trader(fake_api, mode="simulasi")
    eng.bootstrap()
    eng.step()
    eng.trader.market_for_round(ROUND, ROUND + 300)
    eng.current.strike_api = 59938.99                  # diisi thread auto-tembak di VPS
    eng.step()
    assert eng.snapshot()["strike_check"] == "resmi"
    eng.ledger.add_bet(ROUND, "TURUN", 20, 20.4, now=ROUND + 280)
    clock.t = ROUND + 303
    eng.step()                                         # ronde selesai -> menunggu harga akhir resmi
    assert eng.pending and eng.account(with_recent=True)["recent"][0]["status"] == "TERBUKA"
    eng.pending[0].final_api = 59900.0                 # harga akhir resmi (endPrice) dari API
    clock.t = ROUND + 305
    eng.step()
    bet = eng.account(with_recent=True)["recent"][0]
    assert bet["status"] == "MENANG" and bet["harga_akhir"] == pytest.approx(59900.0)
    assert bet["target"] == pytest.approx(59938.99)



def test_order_sized_to_book_liquidity(fake_api):
    fake_api.liquidity = 15.0
    trader = make_trader(fake_api)
    res = trader.execute("NAIK", 40, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "TERKIRIM", res["reason"]
    assert res["stake"] == pytest.approx(13.5, abs=0.011)    # 90% dari $15, dibulatkan ke bawah
    assert res["liquidity"] == pytest.approx(15.0, abs=0.01)
    quote = [q for m, p, q in fake_api.calls if p.endswith("get-quote")][-1]
    assert Decimal(quote["amountIn"]) / WEI == Decimal(str(res["stake"]))


def test_liquidity_error_retries_smaller(fake_api):
    fake_api.liquidity = 12.0
    fake_api.book_works = False                              # order book tidak terbaca
    trader = make_trader(fake_api)
    res = trader.execute("NAIK", 40, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "TERKIRIM", res["reason"]
    assert res["stake"] == pytest.approx(10.0)               # 40 -> 20 -> 10
    amounts = [Decimal(q["amountIn"]) / WEI for m, p, q in fake_api.calls if p.endswith("get-quote")]
    assert amounts == [40, 40, 20, 20, 10]                   # tiap jumlah: toleransi 1%, lalu lebar
    slips = [int(q["slippageBps"]) for m, p, q in fake_api.calls if p.endswith("get-quote")]
    assert slips == [100, 1500, 100, 1500, 100]


def test_thin_liquidity_skips(fake_api):
    fake_api.liquidity = 0.5
    trader = make_trader(fake_api)
    res = trader.execute("TURUN", 40, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "DILEWATI" and "likuiditas tipis" in res["reason"]
    assert fake_api.orders == []


def test_engine_records_actual_amount(fake_api, tmp_path):
    def path(t):
        return 59938.99 + wiggle(t) if t < ROUND else 59938.99 - min(150.0, t - ROUND)

    fake_api.liquidity = 15.0
    eng, clock = make_engine(path, ROUND + 2, tmp_path)
    eng.trader = make_trader(fake_api)
    eng.bootstrap()
    eng.step()
    clock.t = ROUND + 285
    events = []
    eng.add_listener(events.append)
    eng._auto_execute(eng.current, "TURUN", 40, 0.99, checks=[])
    bet = eng.account(with_recent=True)["recent"][0]
    assert bet["jumlah"] == pytest.approx(13.5, abs=0.011)
    assert any("Likuiditas" in e["message"] for e in events if e["type"] == "auto")



def test_book_price_formats():
    from btc5m_bot.autotrade import parse_book_price, summarize_book

    assert parse_book_price("0.995") == pytest.approx(0.995)
    assert parse_book_price("99.5") == pytest.approx(0.995)          # persen
    assert parse_book_price(str(995 * 10**15)) == pytest.approx(0.995)  # wei
    assert parse_book_price("0") is None and parse_book_price("abc") is None
    book = {"asks": [{"price": "99.6", "size": "10"}, {"price": "98.5", "size": "20"}]}
    sm = summarize_book(book, 0.99)
    assert sm["best_ask"] == pytest.approx(0.985) and sm["best_ask_raw"] == "98.5"
    assert sm["depth_le"] == pytest.approx(19.7) and sm["depth_all"] == pytest.approx(29.66)
    assert sm["best_bid"] is None                                     # tidak ada pembeli
    bids = [{"price": "0.95", "size": "5"}, {"price": "0.97", "size": "3"}, {"price": "0.98", "size": "0"}, {"price": "x"}]
    assert summarize_book({**book, "bids": bids}, 0.99)["best_bid"] == pytest.approx(0.97)


def test_skip_reason_shows_best_ask(fake_api):
    fake_api.liquidity = 30.0
    fake_api.price = 0.996                                         # semua penjual di atas batas
    res = make_trader(fake_api).execute("NAIK", 20, 0.99, ROUND, ROUND + 300)
    assert res["status"] == "DILEWATI"
    assert "harga jual termurah NAIK di app 99.60%" in res["reason"]
    assert fake_api.orders == []


# ------------------------------------------------------------------ Edge scan (engine + API tiruan)
def _edge_engine(fake_api, tmp_path, mode="simulasi", live=False):
    from btc5m_bot.edge import EdgeSettings

    strike = 59938.99

    def path(t):
        if t < ROUND:
            return strike + wiggle(t)
        return strike + min(150.0, (t - ROUND) * 5.0) + wiggle(t) * 0.3

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    eng.bootstrap()                      # trader dipasang sesudah bootstrap: tanpa thread latar
    eng.trader = make_trader(fake_api, mode=mode)
    eng.trader.setup()
    eng.edge = EdgeSettings(live=live)
    fake_api.price = 0.90                # app menjual NAIK di 90¢
    fake_api.liquidity = 500.0
    clock.t = ROUND + 1
    eng.step()
    eng.current.strike_api = strike      # di VPS diisi thread auto-tembak
    run_until(eng, clock, ROUND + 150, dt=1.0)   # sisa 150 detik: di dalam jendela pindai
    return eng, clock


def test_edge_scan_simulates_and_settles(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path)
    assert eng.edge_mode() == "simulasi"
    events = []
    eng.add_listener(events.append)
    eng._edge_scan(checks=[])
    autos = [e for e in events if e["type"] == "auto"]
    assert autos and "🧪 SIMULASI" in autos[0]["message"] and "app 90%" in autos[0]["message"]
    assert fake_api.orders == []                                  # simulasi: tidak ada order
    sim = eng.sim_ledger.summary(420, now=clock.t)["recent"]
    assert sim[0]["sumber"] == "simulasi-edge" and sim[0]["sisi"] == "NAIK"
    stake = sim[0]["jumlah"]
    assert 20 <= stake <= 25                                     # 1/4 Kelly dari $100 (p ~99,8%)
    assert eng.ledger.summary(420, now=clock.t)["recent"] == []   # saldo asli tidak tersentuh
    assert eng.current.edge_done
    eng._edge_scan(checks=[])
    assert eng.edge_status["reason"] == "sudah menembak di ronde ini"
    # ronde selesai: hasil simulasi dihitung dari harga akhir
    clock.t = ROUND + 303
    eng.step()
    eng.pending[0].final_api = 60088.99
    clock.t = ROUND + 305
    eng.step()
    done = eng.sim_ledger.summary(420, now=clock.t)
    assert done["wins"] == 1 and done["pnl_total"] == pytest.approx(stake / 0.90 - stake, abs=0.02)
    snap = eng.snapshot(full=True)
    assert snap["edge"]["mode"] == "simulasi" and snap["edge"]["sim"]["wins"] == 1


def test_edge_scan_live_only_when_explicitly_allowed(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path, mode="nyata", live=False)
    assert eng.edge_mode() == "simulasi"                          # BOT_EDGE_NYATA belum "ya"
    eng._edge_scan(checks=[])
    assert fake_api.orders == []

    eng2, clock2 = _edge_engine(fake_api, tmp_path / "live", mode="nyata", live=True)
    assert eng2.edge_mode() == "nyata"
    checks = []
    eng2._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and len(checks) == 1
    bet = eng2.ledger.summary(420, now=clock2.t)["recent"][0]
    assert bet["sumber"] == "edge" and bet["order_id"] == "o-1"


def test_edge_skips_when_market_fair(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path)
    fake_api.price = 0.99                                         # app sudah 99¢: tidak ada selisih
    eng._edge_scan(checks=[])
    assert not eng.current.edge_done
    assert "poin" in eng.edge_status["reason"] and eng.edge_status["ok"] is False
    assert eng.sim_ledger.summary(420)["recent"] == []


def test_edge_cooldown_after_loss(fake_api, tmp_path):
    import time as _time
    eng, _ = _edge_engine(fake_api, tmp_path)
    eng.sim_ledger.last_loss = _time.time()
    eng._edge_scan(checks=[])
    assert "jeda setelah kalah" in eng.edge_status["reason"]
    assert eng.sim_ledger.summary(420)["recent"] == []


def test_snipe_not_executed_when_edge_enabled(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata")
    clock.t = ROUND + 285                                         # jendela tembak detik akhir
    eng.step()
    assert eng.current.signal is not None                         # sinyal tetap tampil
    assert eng._jobs.empty()                                      # tapi tidak dieksekusi



def test_chainlink_basis_tracked_and_used_in_stress(fake_api, tmp_path):
    from btc5m_bot.engine import RoundState

    rs = RoundState(ROUND, ROUND + 300, strike_ws=59709.50, strike_api=59715.90)
    assert rs.strike_check == "resmi"                         # selisih $6,40 = wajar (Chainlink)
    rs.strike_api = 59800.0
    assert rs.strike_check == "beda"                          # > 0,05% harga = janggal

    eng, clock = _edge_engine(fake_api, tmp_path)
    # belum ada data: asumsi 0,005% harga (BTC ~60rb -> ~$3)
    assert eng.basis_buffer() == pytest.approx(eng.vol.last_price * 5e-5)
    p_before = eng.edge_view.p_stress
    eng.basis.append((ROUND, -60.0))                          # Chainlink $60 di bawah Binance
    clock.t += 1
    eng.step()
    assert eng.basis_buffer() == 60.0
    assert eng.edge_view.p_stress < p_before                  # uji stres lebih ketat
    snap = eng.snapshot()
    assert snap["edge"]["basis"]["buffer"] == 60.0



def _rm_for_test(trader):
    return trader.market_for_round(ROUND, ROUND + 300)


def test_run_test_order_places_one_real_order(fake_api):
    from btc5m_bot.autotrade import run_test_order

    fake_api.liquidity, fake_api.price = 100.0, 0.70
    trader = make_trader(fake_api)
    trader.setup()
    lines, prompts = [], []
    res = run_test_order(trader, _rm_for_test(trader), "NAIK", 1.0,
                         confirm=lambda p: prompts.append(p) or True, out=lines.append, sleep=lambda s: None)
    assert res["status"] == "TERKIRIM" and res["order_id"] == "o-1" and res["state"] == "TERISI"
    assert res["position"] is True and len(fake_api.orders) == 1
    assert "YA" in prompts[0] and "$1" in prompts[0]
    assert any("quote: bayar $1" in line for line in lines)
    assert fake_api.last_fee_rate == "150"                    # tarif biaya market ikut dikirim
    assert any("tarif biaya 150 bps" in line for line in lines)
    # konfirmasi diminta SEBELUM quote (quote+order dikirim seketika sesudahnya)
    paths = [p.rsplit("/", 1)[-1] for _, p, _ in fake_api.calls]
    assert paths.index("get-quote") > paths.index("order-book")


def test_run_test_order_needs_confirmation(fake_api):
    from btc5m_bot.autotrade import run_test_order

    fake_api.liquidity, fake_api.price = 100.0, 0.70
    trader = make_trader(fake_api)
    trader.setup()
    res = run_test_order(trader, _rm_for_test(trader), "NAIK", 1.0, confirm=lambda p: False,
                         out=lambda line: None, sleep=lambda s: None)
    assert res["status"] == "BATAL" and fake_api.orders == []


def test_run_test_order_without_sellers(fake_api):
    from btc5m_bot.autotrade import run_test_order

    trader = make_trader(fake_api)
    trader.setup()
    trader.api.order_book = lambda vendor, market_id, token_id: {"asks": [], "bids": [{"price": "0.99", "size": "9000"}]}
    lines = []
    res = run_test_order(trader, _rm_for_test(trader), "NAIK", 1.0, confirm=lambda p: True,
                         out=lines.append, sleep=lambda s: None)
    assert res["status"] == "TANPA_PENJUAL" and fake_api.orders == []
    assert any("tidak ada penjual" in line for line in lines)


# ------------------------------------------------------------------ Telegram dari engine
class CaptureTelegram:
    def __init__(self, send_sim=False):
        from btc5m_bot.telegram import Telegram
        self._t = Telegram("1:x", "5", zone_offset_minutes=420, send_sim=send_sim)
        self.send_sim = send_sim
        self.msgs = []

    def send(self, text):
        self.msgs.append(text)

    def __getattr__(self, name):
        return getattr(self._t, name)


def test_telegram_buy_and_win_for_real_order(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.telegram = CaptureTelegram()
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and len(checks) == 1
    checks[0][3] = 0
    eng._check_order(checks[0], checks)                       # order TERISI -> pesan BELI
    buys = [m for m in eng.telegram.msgs if "<b>BELI</b>" in m]
    assert buys and "▲ <b>NAIK</b>" in buys[0] and "model " in buys[0] and "Saldo" in buys[0]
    clock.t = ROUND + 303
    eng.step()
    eng.pending[0].final_api = 60100.0
    clock.t = ROUND + 305
    eng.step()                                                # ronde selesai -> pesan MENANG
    wins = [m for m in eng.telegram.msgs if "MENANG!" in m]
    assert wins and "Saldo" in wins[0]


def test_telegram_never_sends_simulation(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path)            # mode simulasi
    eng.telegram = CaptureTelegram()
    eng._edge_scan(checks=[])
    assert eng.sim_ledger.summary(420)["recent"]              # tembakan simulasi tercatat...
    clock.t = ROUND + 303
    eng.step()
    eng.pending[0].final_api = 60100.0
    clock.t = ROUND + 305
    eng.step()
    assert eng.sim_ledger.summary(420, now=clock.t)["wins"] == 1
    assert eng.telegram.msgs == []                            # ...tapi tidak ada pesan Telegram


def test_telegram_failed_order(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.telegram = CaptureTelegram()
    bet = eng.ledger.add_bet(ROUND, "NAIK", 10, 12, now=clock.t, source="edge", order_id="o-x")
    item = [bet["id"], "o-1", 0, 0, {"side": "NAIK", "start": ROUND, "end": ROUND + 300}]
    eng.trader.order_status = lambda oid: {"state": "GAGAL", "raw_status": "FAILED", "usdt": 0, "shares": 0}
    eng._check_order(item, [item])
    assert eng.telegram.msgs and "Order gagal" in eng.telegram.msgs[0] and "FAILED" in eng.telegram.msgs[0]
    assert eng.ledger.get(bet["id"]) is None


def test_snapshot_reports_telegram_status(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path)
    assert eng.snapshot()["telegram"] == {"enabled": False}
    from btc5m_bot.telegram import Telegram
    eng.telegram = Telegram("1:x", "5", zone_offset_minutes=420)
    assert eng.snapshot()["telegram"]["enabled"] is True


def test_slippage_widens_up_to_limit_price(fake_api):
    """Order FOK 1% sering FAILED; toleransi dinaikkan sampai harga terburuk = batas layak (maks 15%)."""
    fake_api.price = 0.90
    trader = make_trader(fake_api)
    res = trader.execute("NAIK", 20, 0.93, ROUND, ROUND + 300)
    assert res["status"] == "TERKIRIM", res["reason"]
    room = int((1 - 0.90 / 0.93) * 10_000) - 5                        # 317 bps
    assert fake_api.quotes == [100, room] and res["slippage_bps"] == room
    assert fake_api.orders[0]["slippageBps"] == str(room)
    assert res["worst_price"] <= 0.93 and res["worst_price"] == pytest.approx(0.90 / (1 - room / 10_000), abs=1e-4)
    # ruang besar: seluruh ruang sampai batas layak dipakai (harga terburuk tetap <= batas)
    fake_api.quotes.clear()
    res = trader.execute("NAIK", 20, 0.99, ROUND, ROUND + 300)
    room = int((1 - 0.90 / 0.99) * 10_000) - 5                        # 904 bps
    assert fake_api.quotes == [100, room] and res["slippage_bps"] == room and res["worst_price"] <= 0.99
    # ruang sangat besar: dibatasi BOT_SLIPPAGE_MAKS_BPS (bawaan 1500)
    fake_api.quotes.clear()
    fake_api.price = 0.60
    res = trader.execute("NAIK", 20, 0.95, ROUND, ROUND + 300)
    assert fake_api.quotes == [100, 1500] and res["slippage_bps"] == 1500 and res["worst_price"] <= 0.95
    fake_api.price = 0.90
    # ruang kurang dari 1%: toleransi dipersempit supaya harga terburuk tetap <= batas
    fake_api.quotes.clear()
    res = trader.execute("NAIK", 20, 0.905, ROUND, ROUND + 300)
    assert fake_api.quotes == [100, 50] and res["status"] == "TERKIRIM" and res["worst_price"] <= 0.905
    # ruang hampir nol: dilewati
    fake_api.quotes.clear()
    res = trader.execute("NAIK", 20, 0.9005, ROUND, ROUND + 300)
    assert fake_api.quotes == [100] and res["status"] == "DILEWATI" and "harga terburuk" in res["reason"]


def test_failed_order_retried_once_then_reported(fake_api, tmp_path):
    from dataclasses import replace

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    assert eng.edge.order_retries == 3                              # bawaan: coba ulang 3x
    eng.edge = replace(eng.edge, order_retries=1)
    sent = []
    eng.telegram = Telegram("token", "1", zone_offset_minutes=420)
    eng.telegram.send = sent.append                                 # tanpa jaringan
    fake_api.history_status = "FAILED"
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and len(checks) == 1 and checks[0][4]["try"] == 1
    eng._check_order(checks[0], checks)
    assert eng.ledger.bets == [] and sent == []                     # dicoba ulang: belum ke Telegram
    assert eng.current.edge_done is False and eng.current.order_retries == 1
    eng._edge_scan(checks=checks)                                   # peluang masih ada -> order ke-2
    assert len(fake_api.orders) == 2 and checks[0][4]["try"] == 2
    eng._check_order(checks[0], checks)
    assert len(sent) == 1 and "sudah dicoba 2x" in sent[0] and "Uang tidak terpakai" in sent[0]
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 2                                # tidak ada percobaan ke-3
    log = eng.order_log.summary()
    assert log["total"] == 2 and log["failed"] == 2 and log["fail_rate"] == 1.0
    assert log["by_market"]["BTC 5m"]["failed"] == 2
    row = log["recent_failed"][0]
    assert row["status_binance"] == "FAILED" and row["percobaan"] == 2 and row["detik_proses"] == "2.5"
    again = OrderLog(eng.order_log.path)                            # tersimpan di CSV
    assert len(again.rows) == 2 and again.rows[0]["hasil"] == "GAGAL"


def test_filled_order_logged(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    checks = []
    eng._edge_scan(checks=checks)
    eng._check_order(checks[0], checks)
    log = eng.order_log.summary()
    assert log["filled"] == 1 and log["failed"] == 0 and eng.ledger.bets[0]["status"] == "TERBUKA"


def test_status_shows_order_stats():
    from btc5m_bot.status import format_status

    data = {"orders": {"total": 4, "filled": 3, "failed": 1, "unclear": 0, "fail_rate": 0.25,
                       "by_market": {"ETH 1h": {"total": 2, "failed": 1}, "BTC 5m": {"total": 2, "failed": 0}}},
            "account": {}}
    out = format_status(data, now=ROUND)
    assert "4 dikirim · 3 terisi · 1 gagal (25%)" in out and "gagal per market: ETH 1h 1/2" in out


def test_quote_liquidity_error_retried_with_wider_tolerance(fake_api):
    """Log VPS: 'likuiditas tidak cukup, bahkan untuk $10 (tersedia $395.72 di <= 96.54%)' -> quote 1%
    ditolak karena lapisan termurah tipis; dengan toleransi sampai harga batas, order bisa dikirim."""
    fake_api.price = 0.94
    fake_api.liquidity = 395.72
    fake_api.min_fill_slip = 150
    trader = make_trader(fake_api)
    res = trader.execute("NAIK", 20, 0.9654, ROUND, ROUND + 300)
    assert res["status"] == "TERKIRIM", res["reason"]
    wide = int((1 - 0.94 / 0.9654) * 10_000) - 5                     # 258 bps
    assert fake_api.quotes == [100, wide] and res["stake"] == 20
    assert res["worst_price"] <= 0.9654 and fake_api.orders[0]["slippageBps"] == str(wide)


def test_scan_window_per_duration(tmp_path):
    from btc5m_bot.edge import EdgeSettings

    s = EdgeSettings()
    assert [s.for_duration(x).start_left for x in (300, 900, 3600)] == [180, 300, 600]
    eng, _ = make_engine(lambda t: 60000.0, ROUND, tmp_path, round_seconds=3600)
    assert eng.edge.start_left == 600


def test_one_bet_per_asset_per_end_time_even_with_higher_limit(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.edge.max_bets_per_round = 2
    eng.edge.min_free = False                                        # taruhan $2 bebas diuji terpisah
    end = eng.current.end
    blocker = eng.ledger.add_bet(end - 3600, "NAIK", 10, 11, now=clock.t, source="edge", duration=3600)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "BTC sudah punya taruhan" in eng.edge_status["reason"]
    assert eng.edge_misses == {"batas": 1}
    eng._edge_scan(checks=[])
    assert eng.edge_misses == {"batas": 1}                          # dihitung sekali per ronde
    eng.ledger.delete_bet(blocker["id"])
    eng.ledger.add_bet(end - 300, "NAIK", 10, 11, now=clock.t, source="edge", asset="ETH")
    eng._edge_scan(checks=[])                                        # aset lain: boleh (batas 2)
    assert len(fake_api.orders) == 1 and eng.edge_misses["dikirim"] == 1


def test_missed_opportunities_counted(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    fake_api.liquidity = 3.0                                         # < taruhan minimal
    eng._edge_scan(checks=[])
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.edge_misses == {"ukuran": 1}
    from btc5m_bot.status import format_status

    out = format_status({"assets": [{"label": "BTC 5m", "asset": "BTC", "misses": eng.edge_misses}],
                         "account": {}}, now=ROUND)
    assert "Peluang lolos model" in out and "BTC 5m      taruhan < minimal 1" in out



def test_failed_order_retried_smaller_and_logged_with_liquidity(fake_api, tmp_path):
    from decimal import Decimal

    from btc5m_bot.engine import ORDER_POLL, RETRY_SHRINK
    from btc5m_bot.orderlog import analyze, format_analysis

    from dataclasses import replace

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.ledger.update_settings(taruhan_min=2, untung_min=0)
    eng.edge = replace(eng.edge, proof_bets=0, market_window=0)     # tanpa masa uji: taruhan normal
    fake_api.history_status = "FAILED"
    checks = []
    eng._edge_scan(checks=checks)
    first = float(checks[0][4]["stake"])
    assert checks[0][3] - time.time() <= ORDER_POLL + 0.1           # status dicek cepat
    eng._check_order(checks[0], checks)
    assert eng.current.fail_stake == first and eng.current.order_retries == 1
    eng._edge_scan(checks=checks)                                   # percobaan ulang: 60% dari sebelumnya
    second = float(checks[0][4]["stake"])
    assert second <= max(2.0, round(first * RETRY_SHRINK, 2)) + 1e-9 and second < first
    amounts = [Decimal(q["amountIn"]) / WEI for m, p, q in fake_api.calls if p.endswith("get-quote")]
    assert float(amounts[-1]) == pytest.approx(second, abs=0.01)
    fake_api.history_status = "FILLED"
    eng._check_order(checks[0], checks)
    rows = eng.order_log.rows
    assert [r["hasil"] for r in rows] == ["GAGAL", "TERISI"]
    assert rows[0]["likuiditas"] and rows[0]["ask_terbaik"]          # kolom baru untuk analisis
    data = analyze(rows, min_rows=1)
    assert data["failed"] == 1 and data["fail_rate"] == 0.5
    text = format_analysis(data, recent=[rows[0]])
    assert "Sisa waktu saat order dikirim:" in text and "Percobaan ke-:" in text and "Gagal terakhir:" in text


def test_order_analysis_flags_bad_groups(tmp_path):
    from btc5m_bot.orderlog import analyze, format_analysis

    rows = []
    for k in range(20):
        late = k < 8
        rows.append({"market": "BTC 5m", "jumlah": "20", "harga_quote": "0.90", "harga_batas": "0.93",
                     "slippage_bps": "300", "sisa_detik": "12" if late else "90", "percobaan": "1",
                     "hasil": "GAGAL" if (late and k < 7) or k == 10 else "TERISI", "likuiditas": "40"})
    rows.append({"market": "BTC 5m", "hasil": "TIDAK JELAS"})
    data = analyze(rows)
    assert (data["total"], data["decided"], data["failed"], data["unclear"]) == (21, 20, 8, 1)
    text = format_analysis(data)
    assert "⚠ gagal tinggi — sisa waktu saat order dikirim: < 15 dtk (7/8 = 88%)" in text
    assert "✓ jarang gagal — sisa waktu saat order dikirim: 60–120 dtk (1/12 = 8%)" in text
    assert "Jumlah ÷ likuiditas:" in text and "50–75%" in text
    assert "Belum ada order" in format_analysis(analyze([]))
