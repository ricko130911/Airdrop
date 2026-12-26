import math

import pytest
import requests

from btc5m_bot.backtest import format_report, load_closes, simulate, synthetic_closes
from btc5m_bot.binance import BinanceError, BinanceRest, mid_price
from btc5m_bot.config import Settings
from btc5m_bot.strategy import NAIK, TURUN


class FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSession:
    """Meniru endpoint klines 1 detik Binance: close = 60000 + detik % 1000."""

    def __init__(self, fail_hosts=(), tick="0.01"):
        self.fail_hosts = fail_hosts
        self.tick = tick
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        if any(url.startswith(h) for h in self.fail_hosts):
            raise requests.ConnectionError("blocked")
        if url.endswith("/api/v3/ticker/price"):
            return FakeResponse(200, {"symbol": "BTCUSDT", "price": "60123.45"})
        if url.endswith("/api/v3/ticker/bookTicker"):
            return FakeResponse(200, {"bidPrice": "60123.44", "askPrice": "60123.45"})
        if url.endswith("/api/v3/exchangeInfo"):
            if self.tick is None:
                return FakeResponse(400, {"code": -1121})
            return FakeResponse(200, {"symbols": [{"filters": [{"filterType": "LOT_SIZE"},
                                                               {"filterType": "PRICE_FILTER", "tickSize": self.tick}]}]})
        if url.endswith("/api/v3/aggTrades"):
            # satu transaksi tiap detik, 300 ms sebelum detik berikutnya; genap = jual (BID), ganjil = beli (ASK)
            s0, s1 = params["startTime"] // 1000, params["endTime"] // 1000
            rows = []
            for s in range(s0, s1 + 1):
                t = s * 1000 + 700
                if params["startTime"] <= t <= params["endTime"]:
                    rows.append({"a": s, "T": t, "p": f"{60000 + s % 1000}.00", "q": "0.1", "m": s % 2 == 0})
            return FakeResponse(200, rows)
        start = params["startTime"] // 1000
        if params["interval"] == "1h":                 # candle berikutnya setelah startTime, seperti Binance
            first = -(-start // 3600) * 3600
            return FakeResponse(200, [[s * 1000, "464.30", "470", "460", f"{464 + s % 7200 / 3600}0", "0", s * 1000 + 3599999]
                                      for s in range(first, first + 3600 * params["limit"], 3600) if s < 36_000])
        end = (params["endTime"] + 1) // 1000
        rows = []
        for s in range(start, min(end, start + params["limit"])):
            if s % 777 == 0:   # sesekali detik hilang
                continue
            rows.append([s * 1000, "0", "0", "0", f"{60000 + s % 1000}.00", "0", s * 1000 + 999])
        return FakeResponse(200, rows)


def test_rest_fallback_to_second_host():
    session = FakeSession(fail_hosts=("https://bad",))
    rest = BinanceRest(bases=["https://bad", "https://good"], session=session)
    assert rest.last_price("BTCUSDT") == pytest.approx(60123.45)
    assert rest.bases[0] == "https://good"   # host yang berhasil dipakai duluan


def test_rest_raises_when_all_hosts_fail():
    rest = BinanceRest(bases=["https://bad"], session=FakeSession(fail_hosts=("https://bad",)))
    with pytest.raises(BinanceError):
        rest.last_price("BTCUSDT")


def test_klines_pagination_and_strike_definition():
    rest = BinanceRest(bases=["https://good"], session=FakeSession())
    rows = rest.klines_1s("BTCUSDT", 1000, 3500)
    seconds = [s for s, _ in rows]
    assert seconds[0] == 1000 and seconds[-1] == 3499
    assert len(seconds) == len(set(seconds))
    assert 1554 not in seconds   # 1554 % 777 == 0 -> hilang
    # target = harga tengah sesaat sebelum ronde mulai, dipotong ke 2 desimal, dari transaksi terakhir:
    # detik 1799 ganjil -> beli agresif di ASK -> tengah = ASK - 0.005 -> dipotong = BID
    assert rest.strike_for_round("BTCUSDT", 1800) == pytest.approx(60000 + 799 - 0.01)
    # detik 2099 ganjil juga; detik 2199 -> untuk batas 2200
    assert rest.final_for_round("BTCUSDT", 2100) == pytest.approx(60000 + 99 - 0.01)
    # detik 1899 ganjil, 1999 ganjil... pakai batas 2001: transaksi terakhir detik 2000 (genap, jual = BID)
    assert rest.price_at_boundary("BTCUSDT", 2001) == pytest.approx(60000.00)
    assert rest.book_ticker("BTCUSDT") == (60123.44, 60123.45)


def test_hour_market_reads_the_candle():
    """Market 1 jam: target = harga buka candle, hasil = harga tutup; bukan harga tengah order book."""
    rest = BinanceRest(bases=["https://good"], session=FakeSession(tick="0.10000000"))
    assert rest.candles_1h("BNBUSDT", 3600, 2) == {3600: (464.3, 465.0), 7200: (464.3, 464.0)}
    assert rest.strike_for_round("BNBUSDT", 7200, 3600) == 464.3
    assert rest.final_for_round("BNBUSDT", 7200, 3600) == 465.0            # candle 01:00-02:00 -> tutup jam 02:00
    assert rest.strike_for_round("BNBUSDT", 36_000, 3600) is None          # jamnya belum mulai
    assert rest.strike_for_round("BNBUSDT", 7201, 3600) is None            # candle lain tidak pernah dipakai
    assert rest.strike_for_round("BNBUSDT", 7200, 900) == rest.price_at_boundary("BNBUSDT", 7200) != 464.3


def test_mid_price_matches_the_app():
    # 3 angka BTC di aplikasi (2 Des) dan target BNB resmi 25 Des 22:10 WIB
    for bid, ask, app in ((60055.86, 60055.87, 60055.86), (59938.99, 59939.00, 59938.99),
                          (59863.01, 59863.02, 59863.01), (464.30, 464.40, 464.35), (464.30, 464.50, 464.40)):
        assert mid_price(bid, ask) == app


def test_wide_price_step_reads_the_middle_not_the_last_trade():
    """BNB: transaksi melompat 10 sen antara BID dan ASK walau order book-nya diam."""
    rest = BinanceRest(bases=["https://good"], session=FakeSession(tick="0.10000000"))
    assert rest.tick("BNBUSDT") == 0.1
    assert rest.strike_for_round("BNBUSDT", 1800) == 60798.95                    # beli agresif di ASK 60799.00
    assert rest.price_at_boundary("BNBUSDT", 2001) == 60000.05                   # jual agresif di BID 60000.00
    assert rest.mids_1s("BNBUSDT", 1998, 2002) == [(1998, 60998.05), (1999, 60998.95), (2000, 60000.05), (2001, 60000.95)]
    calls = [url for url, _ in rest.session.calls if url.endswith("exchangeInfo")]
    assert len(calls) == 1                                                       # langkah harga diingat 1 jam
    btc = BinanceRest(bases=["https://good"], session=FakeSession())
    assert btc.mids_1s("BTCUSDT", 1998, 2002) == btc.klines_1s("BTCUSDT", 1998, 2002)
    lost = BinanceRest(bases=["https://good"], session=FakeSession(tick=None))   # tidak bisa dibaca: 1 sen, coba lagi nanti
    assert lost.tick("BNBUSDT") == lost.tick("BNBUSDT") == 0.01
    assert sum(url.endswith("exchangeInfo") for url, _ in lost.session.calls) == 1


def test_mids_fill_seconds_without_trades():
    rest = BinanceRest(bases=["https://good"], session=FakeSession(tick="0.10"))
    trade = lambda t, p, sell: {"a": t, "T": t, "p": p, "m": sell}
    rest.agg_trades_raw = lambda symbol, a, b: [trade(5_100, "464.30", True), trade(5_900, "464.40", False), trade(8_000, "464.40", True)]
    assert rest.mids_1s("BNBUSDT", 4, 10) == [(5, 464.35), (6, 464.35), (7, 464.35), (8, 464.45), (9, 464.45)]
    rest.agg_trades_raw = lambda symbol, a, b: []
    assert rest.mids_1s("BNBUSDT", 4, 10) == []


def test_load_closes_fills_gaps_and_uses_cache(tmp_path):
    session = FakeSession()
    rest = BinanceRest(bases=["https://good"], session=session)
    closes, missing = load_closes(rest, "BTCUSDT", 1500, 4000, cache_dir=str(tmp_path))
    assert len(closes) == 2500
    assert missing == 4              # 1554, 2331, 3108, 3885
    assert closes[1554 - 1500] == closes[1553 - 1500]
    n_calls = len(session.calls)
    again, _ = load_closes(rest, "BTCUSDT", 1500, 4000, cache_dir=str(tmp_path))
    assert again == closes
    assert len(session.calls) == n_calls   # semuanya dari cache


def test_simulate_on_random_walk_is_well_calibrated():
    cfg = Settings(df=math.inf)
    closes = synthetic_closes(1800 + 300 * 400, sigma_per_sec=3e-5, seed=11)
    res = simulate(closes, t0=0, cfg=cfg, taus=(10,))
    assert res.rounds == 400
    assert len(res.calib[10]) == 400
    # Data acak murni + model normal: win rate sinyal harus sekitar peluang model
    n = len(res.signals)
    assert n > 200
    win_rate = res.wins / n
    avg_prob = sum(s.prob for s in res.signals) / n
    assert win_rate == pytest.approx(avg_prob, abs=0.02)
    for s in res.signals:
        assert s.side in (NAIK, TURUN)
        assert cfg.window_end <= s.left <= cfg.window_start
        assert s.won == ((s.final > s.strike) if s.side == NAIK else (s.final < s.strike))


def test_simulate_uses_last_price_before_boundaries():
    cfg = Settings()
    closes = [60000.0] * 2400
    closes[1799] = 61000.0   # close detik 1799 = target ronde 1800
    closes[2099] = 60500.0   # close detik 2099 = harga akhir ronde 1800-2100
    res = simulate(closes, t0=0, cfg=cfg, taus=(5,))
    assert res.rounds == 2
    p_up, final_up, _, _ = res.calib[5][0]
    assert final_up is False   # 60500 < 61000


def test_format_report_mentions_breakeven():
    cfg = Settings()
    closes = synthetic_closes(1800 + 300 * 50, seed=3)
    res = simulate(closes, t0=0, cfg=cfg, taus=(10, 5))
    text = format_report(res, cfg)
    assert "KALIBRASI" in text
    assert "HARGA IMPAS" in text or "Tidak ada sinyal" in text
