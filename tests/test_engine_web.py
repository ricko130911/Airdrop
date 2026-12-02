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
from btc5m_bot.model import PriceHistory, max_move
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

    def last_trade_before(self, boundary_ms, clock_offset=0.0):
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

    def strike_for_round(self, symbol, start):
        return self._close(start - 1) if start <= self.clock.t else None

    def final_for_round(self, symbol, end):
        return self._close(end - 1) if end <= self.clock.t else None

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
    eng.feed.last_trade_before = lambda ms, off=0.0: path(ms / 1000 - 0.001) if clock.t * 1000 >= ms else None
    events = []
    eng.add_listener(events.append)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 3)
    msgs = [e for e in events if e["type"] == "strike" and e["time"] >= ROUND]
    assert msgs[0]["check"] == "satu sumber" and msgs[0]["source"] == "WebSocket"
    assert msgs[1]["check"] == "cocok" and "terkonfirmasi" in msgs[1]["message"]
    assert eng.snapshot()["strike_check"] == "cocok"


def test_manual_strike_override(tmp_path):
    eng, clock = make_engine(lambda t: 60000 + wiggle(t), ROUND + 5, tmp_path)
    eng.bootstrap()
    eng.step()
    assert eng.snapshot()["strike_source"] == "REST"
    eng.set_manual_strike(60100.0)
    eng.step()
    snap = eng.snapshot()
    assert snap["strike"] == 60100.0 and snap["strike_source"] == "manual"
    eng.set_manual_strike(None)
    eng.step()
    assert eng.snapshot()["strike_source"] == "REST"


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


def test_pricefeed_last_trade_before_requires_continuous_stream():
    feed = PriceFeed("BTCUSDT", rest=None, use_ws=False)
    boundary = 1_000_000_000
    feed._on_message(None, json.dumps({"p": "1.0", "T": boundary - 500}))
    assert feed.last_trade_before(boundary) is None   # belum tersambung
    feed._on_open()
    feed._connected_since_ms = boundary - 10_000
    feed._on_message(None, json.dumps({"p": "60055.86", "T": boundary - 1691}))
    assert feed.last_trade_before(boundary) is None   # belum ada transaksi sesudah batas
    feed._on_message(None, json.dumps({"p": "60055.87", "T": boundary + 719}))
    assert feed.last_trade_before(boundary) == pytest.approx(60055.86)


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
    assert _req(base + "/healthz").read() == b"ok"
    for pwd in (None, "salah"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _req(base + "/", pwd)
        assert exc.value.code == 401


def test_web_serves_page_and_state(dashboard):
    base, _ = dashboard
    page = _req(base + "/", "rahasia").read().decode()
    assert "BTC 5M Sniper" in page and "/api/stream" in page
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
    assert eng.snapshot()["strike_source"] == "REST"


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
