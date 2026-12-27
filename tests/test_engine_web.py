import base64
import csv
import json
import math
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from btc5m_bot.binance import PriceFeed
from btc5m_bot.config import Settings
from btc5m_bot.engine import BotEngine
from btc5m_bot.model import PriceHistory, max_move, prob_up
from btc5m_bot.web import Dashboard

ROUND = 1796190300  # ronde screenshot: 12:45:00 WIB


class FakeClock:
    def __init__(self, t):
        self.t = t
        self.offset = 0.0
        self.synced = True

    def now(self):
        return self.t

    def sync(self):
        return True

    def maybe_resync(self):
        pass


class FakeFeed:
    def __init__(self, path, clock):
        self.path, self.clock = path, clock
        self.connected = False

    def price(self, max_age=1.5):
        return self.path(self.clock.t), "ws"

    def price_before(self, boundary_ms):
        return None

    def start(self):
        pass

    def stop(self):
        pass


class FakeRest:
    """Data Binance tiruan dari fungsi harga path(detik) -> harga."""

    def __init__(self, path, clock):
        self.path, self.clock = path, clock

    def _close(self, second):
        return self.path(second + 0.999)

    def klines_1s(self, symbol, start_s, end_s):
        return [(s, self._close(s)) for s in range(start_s, end_s) if s + 1 <= self.clock.t]

    mids_1s = klines_1s

    def klines_1m(self, symbol, limit=1000):
        now = int(self.clock.t) // 60 * 60
        return [(m, self._close(m + 59)) for m in range(now - 60 * limit, now, 60)]

    def strike_for_round(self, symbol, start, length=300):
        return self._close(start - 1) if start <= self.clock.t else None

    def final_for_round(self, symbol, end, length=300):
        return self._close(end - 1) if end <= self.clock.t else None

    def candles_1h(self, symbol, start, count=1):
        return {s: (self._close(s - 1), self._close(s + 3599)) for s in range(start, start + count * 3600, 3600)
                if s + 3600 <= self.clock.t}

    def tick(self, symbol):
        return 0.01

    def boundary_prices(self, symbol, boundaries):
        return {b: self._close(b - 1) for b in boundaries if b <= self.clock.t}


def wiggle(t):
    """Gerak kecil acak-deterministik (+-$3) supaya volatilitas tidak nol."""
    return 3.0 * math.sin(t * 1.7) * math.cos(t * 0.31)


def make_engine(path, start_time, tmp_path, **cfg):
    clock = FakeClock(start_time)
    rest = FakeRest(path, clock)
    feed = FakeFeed(path, clock)
    eng = BotEngine(Settings(**cfg), rest=rest, feed=feed, clock=clock,
                    journal_path=str(tmp_path / "jurnal.csv"))
    return eng, clock


def run_until(eng, clock, t_end, dt=0.5):
    while clock.t < t_end:
        clock.t += dt
        eng.step()


def test_engine_signal_and_win(tmp_path):
    strike = 60055.86

    def path(t):
        if t < ROUND:
            return strike + wiggle(t)
        # turun perlahan $1/detik hingga -$200, lalu datar
        return strike - min(200.0, t - ROUND) + wiggle(t) * 0.2

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    events = []
    eng.add_listener(events.append)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 300 + 4)

    kinds = [e["type"] for e in events]
    assert "strike" in kinds
    strike_events = [e for e in events if e["type"] == "strike" and e["time"] >= ROUND]
    assert strike_events[0]["strike"] == pytest.approx(path(ROUND - 0.001), abs=0.01)
    signals = [e for e in events if e["type"] == "signal"]
    assert len(signals) == 1
    assert signals[0]["side"] == "TURUN"
    assert 3 <= signals[0]["left"] <= 20
    settle = [e for e in events if e["type"] == "settle" and e.get("row", {}).get("signal")]
    assert settle and settle[0]["row"]["signal"]["result"] == "MENANG"
    rows = list(csv.DictReader(open(tmp_path / "jurnal.csv")))
    assert rows[0]["hasil"] == "MENANG" and rows[0]["sisi"] == "TURUN" and rows[0]["batal"] == "tidak"
    assert eng.snapshot()["stats"]["wins"] == 1


def test_engine_guard_blocks_after_big_jump(tmp_path):
    strike = 60000.0

    def path(t):
        if t < ROUND:
            # lonjakan besar 10 menit sebelum ronde: +$300 dalam 5 detik lalu kembali
            if ROUND - 600 <= t < ROUND - 595:
                return strike + 60 * (t - (ROUND - 600)) + wiggle(t)
            return strike + wiggle(t)
        return strike - min(150.0, t - ROUND) + wiggle(t) * 0.2

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    events = []
    eng.add_listener(events.append)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 300 + 4)
    assert not [e for e in events if e["type"] == "signal"]
    # tanpa penjaga, sinyal akan keluar
    eng2, clock2 = make_engine(path, ROUND - 10, tmp_path / "b", guard_factor=0)
    ev2 = []
    eng2.add_listener(ev2.append)
    eng2.bootstrap()
    run_until(eng2, clock2, ROUND + 300 + 4)
    assert [e for e in ev2 if e["type"] == "signal"]


def test_engine_cancel_and_loss_recorded(tmp_path):
    strike = 60000.0

    def path(t):
        if t < ROUND:
            return strike + wiggle(t)
        x = t - ROUND
        if x < 285:
            return strike - min(120.0, x) + wiggle(t) * 0.2
        return strike + 50.0  # berbalik tajam di 15 detik terakhir

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    events = []
    eng.add_listener(events.append)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 300 + 4)
    kinds = [e["type"] for e in events]
    assert "signal" in kinds and "cancel" in kinds
    rows = list(csv.DictReader(open(tmp_path / "jurnal.csv")))
    assert rows[0]["hasil"] == "KALAH" and rows[0]["batal"] == "ya"
    stats = eng.snapshot()["stats"]
    assert stats["losses"] == 1 and stats["cancelled"] == 1


def test_strike_confirmed_by_two_sources(tmp_path):
    path = lambda t: 60000 + wiggle(t)  # noqa: E731
    eng, clock = make_engine(path, ROUND - 3, tmp_path)
    # WebSocket langsung tahu transaksi terakhir sebelum batas ronde
    eng.feed.price_before = lambda ms: path(ms / 1000 - 0.001) if clock.t * 1000 >= ms else None
    events = []
    eng.add_listener(events.append)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 3)
    msgs = [e for e in events if e["type"] == "strike" and e["time"] >= ROUND]
    assert msgs[0]["check"] == "satu sumber" and msgs[0]["source"] == "order book Binance"
    assert msgs[1]["check"] == "cocok" and "terkonfirmasi" in msgs[1]["message"]
    assert eng.snapshot()["strike_check"] == "cocok"


def test_manual_strike_override(tmp_path):
    eng, clock = make_engine(lambda t: 60000 + wiggle(t), ROUND + 5, tmp_path)
    eng.bootstrap()
    eng.step()
    assert eng.snapshot()["strike_source"] == "transaksi Binance"
    eng.set_manual_strike(60100.0)
    eng.step()
    snap = eng.snapshot()
    assert snap["strike"] == 60100.0 and snap["strike_source"] == "manual"
    eng.set_manual_strike(None)
    eng.step()
    assert eng.snapshot()["strike_source"] == "transaksi Binance"


def test_journal_survives_restart(tmp_path):
    strike = 60055.86

    def path(t):
        return strike + wiggle(t) if t < ROUND else strike - min(200.0, t - ROUND)

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 304)
    eng2, _ = make_engine(path, ROUND + 310, tmp_path)
    eng2.bootstrap()
    assert eng2.stats["signals"] == 1 and eng2.stats["wins"] == 1
    sig_rows = [h for h in eng2.history if h["signal"]]
    assert sig_rows and sig_rows[0]["signal"]["result"] == "MENANG"


def test_price_history_max_move():
    h = PriceHistory(capacity=100)
    for s, p in enumerate([100, 100, 101, 103, 103, 100]):
        h.add(s, p)
    assert len(h) == 6
    biggest = h.max_move(2, lookback=10)
    assert biggest is None  # data belum cukup (butuh >= 60 titik)
    logs = [math.log(p) for p in [100, 100, 101, 103, 103, 100]]
    assert max_move(logs, 2, min_points=1) == pytest.approx(math.log(103 / 100))
    h.add(10, 104)  # celah 4 detik diisi harga sebelumnya
    assert len(h) == 11
    h.add(10, 105)  # detik sama -> pakai harga terakhir
    assert len(h) == 11


def test_pricefeed_price_before_requires_continuous_stream(monkeypatch):
    import btc5m_bot.binance as bmod

    now = {"t": 1_000_000.0}
    monkeypatch.setattr(bmod.time, "time", lambda: now["t"])
    feed = PriceFeed("BTCUSDT", rest=None, use_ws=False)
    boundary = 1_000_005_000  # ms

    def quote(bid, ask, at_s):
        now["t"] = at_s
        feed._on_message(None, json.dumps({"stream": "btcusdt@bookTicker",
                                           "data": {"u": 1, "s": "BTCUSDT", "b": str(bid), "a": str(ask)}}))

    quote(1.0, 1.01, 1_000_000.5)
    assert feed.price_before(boundary) is None            # belum tersambung
    feed._on_open()                                     # tersambung pada t = 1_000_000.5
    quote(59938.99, 59939.00, 1_000_004.2)              # harga sebelum batas
    assert feed.price_before(boundary) is None            # belum ada data sesudah batas
    quote(59939.00, 59939.01, 1_000_005.3)              # harga berubah sesudah batas
    assert feed.price_before(boundary) == pytest.approx(59938.99)
    price, source = feed.price()
    assert price == pytest.approx(59939.00) and source == "ws"


def test_pricefeed_uses_the_mid_price_like_the_official_target():
    """BNB (langkah harga 10 sen): target resmi 464.35 = tengah antara 464.30 dan 464.40."""
    quote = json.dumps({"data": {"b": "464.30", "a": "464.40"}})
    coin, token = PriceFeed("BNBUSDT", rest=None, use_ws=False), PriceFeed("NVDABUSDT", rest=None, use_ws=False, quiet=True)
    for feed in (coin, token):
        feed._on_open()
        feed._on_message(None, quote)
    assert coin.price() == (464.35, "ws") and prob_up(coin.price()[0], 464.35, 60, 5e-5) == pytest.approx(0.5)
    assert token.price() == (464.30, "ws")                                # saham/emas: BID, hanya geraknya yang dipakai


def test_bnb_quiet_market_leans_to_neither_side(tmp_path):
    """Harga diam tepat di target: peluang 50%, dan hasil rondenya seri."""
    eng, clock = make_engine(lambda t: 464.35, ROUND + 5, tmp_path)
    eng.bootstrap()
    eng.step()
    assert eng.snapshot()["p_up"] == pytest.approx(0.5)
    run_until(eng, clock, ROUND + 304)
    assert eng.history[-1]["outcome"] == "SERI"


def test_pricefeed_latency_shifts_quote_time(monkeypatch):
    import btc5m_bot.binance as bmod

    now = {"t": 2_000_000.0}
    monkeypatch.setattr(bmod.time, "time", lambda: now["t"])
    feed = PriceFeed("BTCUSDT", rest=None, use_ws=False)
    feed._on_open()
    # transaksi dengan waktu event 40 ms sebelum diterima -> jeda stream 40 ms
    now["t"] = 2_000_003.0
    feed._on_message(None, json.dumps({"data": {"e": "aggTrade", "E": 2_000_002_960, "p": "1", "T": 1}}))
    assert feed.latency_ms == pytest.approx(40.0)
    boundary = 2_000_004_000
    now["t"] = 2_000_004.030      # diterima 30 ms setelah batas, tapi terjadi ~10 ms sebelum batas
    feed._on_message(None, json.dumps({"data": {"b": "100.00", "a": "100.01"}}))
    now["t"] = 2_000_004.500
    feed._on_message(None, json.dumps({"data": {"b": "101.00", "a": "101.01"}}))
    assert feed.price_before(boundary) == pytest.approx(100.00)


# ------------------------------------------------------------------ web
@pytest.fixture()
def dashboard(tmp_path):
    eng, clock = make_engine(lambda t: 60000 + wiggle(t), ROUND + 5, tmp_path)
    eng.bootstrap()
    eng.step()
    dash = Dashboard(eng, "rahasia", backtest=None, zone_offset_minutes=420)
    server = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler())
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", eng
    server.shutdown()


def _req(url, password=None, data=None):
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    if password:
        token = base64.b64encode(f"admin:{password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
    if data:
        req.add_header("Content-Type", "application/json")
    return urllib.request.urlopen(req, timeout=5)


def test_web_requires_password(dashboard):
    base, _ = dashboard
    text = _req(base + "/healthz").read().decode()
    assert text.startswith("ok · beli: tertahan (mati)") and "$" not in text
    for pwd in (None, "salah"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _req(base + "/", pwd)
        assert exc.value.code == 401


def test_web_serves_page_and_state(dashboard):
    base, _ = dashboard
    page = _req(base + "/", "rahasia").read().decode()
    assert "5M Sniper" in page and "/api/stream" in page and "assetTabs" in page
    state = json.loads(_req(base + "/api/state", "rahasia").read())
    assert state["strike"] is not None
    assert state["zone_offset_minutes"] == 420
    assert isinstance(state["series"], list) and isinstance(state["history"], list)
    assert state["config"]["guard_factor"] == 1.0


def test_web_manual_strike(dashboard):
    base, eng = dashboard
    _req(base + "/api/strike", "rahasia", json.dumps({"value": 61000.5}).encode())
    eng.step()
    assert eng.snapshot()["strike"] == 61000.5
    with pytest.raises(urllib.error.HTTPError) as exc:
        _req(base + "/api/strike", "rahasia", json.dumps({"value": "abc"}).encode())
    assert exc.value.code == 400
    _req(base + "/api/strike", "rahasia", json.dumps({"value": None}).encode())
    eng.step()
    assert eng.snapshot()["strike_source"] == "transaksi Binance"


def test_web_stream_sends_snapshot(dashboard):
    base, _ = dashboard
    resp = _req(base + "/api/stream", "rahasia")
    assert resp.headers["Content-Type"] == "text/event-stream"
    chunk = b""
    while b"data: " not in chunk or not chunk.endswith(b"\n\n"):
        chunk += resp.read1(4096)
    payload = chunk.split(b"data: ", 1)[1].split(b"\n\n", 1)[0]
    snap = json.loads(payload)
    assert "price" in snap and "round" in snap
    resp.close()


def test_ping_measure_local_server():
    from http.server import BaseHTTPRequestHandler

    from btc5m_bot.ping import grade, measure

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ms = measure(f"http://127.0.0.1:{srv.server_address[1]}/api/v3/ping", tries=3)
        assert ms is not None and 0 <= ms < 500
    finally:
        srv.shutdown()
    assert measure("http://127.0.0.1:9/api/v3/ping", tries=1, timeout=0.5) is None
    assert grade(5) == "sangat baik" and grade(100) == "baik" and grade(None) == "gagal"
