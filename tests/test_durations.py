"""Market 15 menit dan 1 jam (selain 5 menit) untuk BTC/ETH/BNB."""
import os

import pytest

from btc5m_bot.ledger import Ledger
from btc5m_bot.rounds import parse_durations, round_bounds, tf_label, tf_of
from btc5m_bot.status import format_status
from btc5m_bot.telegram import Telegram
from btc5m_bot.web import Dashboard
from test_engine_web import ROUND, make_engine, run_until, wiggle

assert ROUND % 900 == 0 and ROUND % 3600 != 0          # ROUND = awal ronde 15 menit


def test_parse_durations_and_labels():
    assert parse_durations("5m, 15m,1H,60") == ["5m", "15m", "1h"]
    assert parse_durations("15 1jam") == ["15m", "1h"]
    assert parse_durations("") == ["5m"] and parse_durations(None) == ["5m"]
    with pytest.raises(ValueError):
        parse_durations("4h")
    assert [tf_of(x) for x in (300, 900, 3600)] == ["5m", "15m", "1h"]
    assert tf_label(900) == "15 Menit" and tf_label(3600) == "1 Jam"
    assert round_bounds(ROUND + 899, 900) == (ROUND, ROUND + 900)
    assert round_bounds(ROUND + 10, 3600)[0] % 3600 == 0


def test_ledger_tracks_duration(tmp_path):
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 10, 12, asset="BTC", duration=300)
    led.add_bet(ROUND, "NAIK", 10, 13, asset="BTC", duration=900)
    led.add_bet(ROUND + 900 - 3600, "TURUN", 10, 11, asset="ETH", duration=3600)
    # 5m (berakhir ROUND+300) terpisah dari 15m & 1h yang berakhir bersamaan di ROUND+900
    assert {b["durasi"] for b in led.bets_ending_at(ROUND + 900)} == {900, 3600}
    assert [b["durasi"] for b in led.bets_ending_at(ROUND + 300)] == [300]
    done = led.settle_round(ROUND, 100.0, 101.0, asset="BTC", duration=900)
    assert [b["durasi"] for b in done] == [900]
    assert next(b for b in led.bets if b["durasi"] == 300)["status"] == "TERBUKA"
    summary = led.summary(420, now=ROUND + 1000)
    assert summary["by_market"]["BTC-15m"]["wins"] == 1
    assert summary["by_market"]["BTC-5m"]["open_amount"] == 10
    assert summary["by_market"]["ETH-1h"]["open_amount"] == 10        # masih terbuka
    again = Ledger(str(tmp_path))                     # kolom durasi tersimpan di CSV
    assert sorted(b["durasi"] for b in again.bets) == [300, 900, 3600]


def test_engine_15m_round_and_settle(tmp_path):
    strike = 60000.0

    def path(t):
        return strike + (t - ROUND) * 0.2 + wiggle(t) if t >= ROUND else strike + wiggle(t)

    eng, clock = make_engine(path, ROUND - 10, tmp_path, round_seconds=900)
    assert (eng.tf, eng.market, eng.label) == ("15m", "BTC-15m", "BTC 15m")
    eng.bootstrap()
    eng.ledger.add_bet(ROUND, "NAIK", 10, 12, asset="BTC", duration=300)    # milik engine 5m
    eng.ledger.add_bet(ROUND, "NAIK", 10, 13, asset="BTC", duration=900)
    run_until(eng, clock, ROUND + 30, dt=1.0)
    snap = eng.snapshot()
    assert snap["round"]["end"] - snap["round"]["start"] == 900
    assert (snap["tf"], snap["market"], snap["round_seconds"], snap["tf_label"]) == ("15m", "BTC-15m", 900, "15 Menit")
    run_until(eng, clock, ROUND + 900 + 4, dt=2.0)
    by = {b["durasi"]: b for b in eng.ledger.bets}
    assert by[900]["status"] == "MENANG"                  # harga naik selama 15 menit
    assert by[300]["status"] == "TERBUKA"                 # bukan urusan engine 15m
    assert eng.history and eng.history[-1]["end"] - eng.history[-1]["start"] == 900


def test_dashboard_picks_market(tmp_path):
    engines = {}
    for asset, sec in (("BTC", 300), ("BTC", 900), ("ETH", 300), ("BTC", 3600)):
        eng, _ = make_engine(lambda t: 60000.0, ROUND + 5, tmp_path / f"{asset}{sec}",
                             symbol=f"{asset}USDT", round_seconds=sec)
        engines[eng.market] = eng
    dash = Dashboard(engines, "rahasia")
    assert list(dash.engines) == ["BTC-5m", "BTC-15m", "ETH-5m", "BTC-1h"]
    assert dash.pick("/api/state").market == "BTC-5m"
    assert dash.pick("/api/state?aset=BTC&durasi=15m").market == "BTC-15m"
    assert dash.pick("/api/state?aset=btc&durasi=60").market == "BTC-1h"
    assert dash.pick("/api/state?durasi=1h").market == "BTC-1h"
    assert dash.pick("/api/state?aset=ETH").market == "ETH-5m"
    assert dash.pick("/api/state?pasar=BTC-15m").market == "BTC-15m"
    assert dash.pick("/api/bet", {"aset": "BTC", "durasi": "15m"}).market == "BTC-15m"
    with pytest.raises(ValueError):
        dash.pick("/api/state?aset=ETH&durasi=1h")
    with pytest.raises(ValueError):
        dash.pick("/api/state?durasi=4h")
    keys = {a["key"]: a for a in dash.assets()}
    assert keys["BTC-15m"]["tf"] == "15m" and keys["BTC-15m"]["round_seconds"] == 900
    assert keys["BTC-1h"]["label"] == "BTC 1h"


def test_telegram_duration_labels():
    tg = Telegram("token", "1", zone_offset_minutes=420)
    assert "BTC 15 Menit" in tg.fmt_buy("NAIK", ROUND, ROUND + 900, 10, 12, asset="BTC")
    res = tg.fmt_result({"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "pnl": 2,
                         "jumlah": 10, "untuk_dimenangkan": 12, "aset": "ETH", "durasi": 3600}, None)
    assert "ETH 1 Jam" in res
    assert "BNB 15 Menit" in tg.fmt_fail("TURUN", ROUND, 10, "x", asset="BNB", duration=900)


def test_status_shows_market_rows():
    data = {"zone_offset_minutes": 420, "round": {"left": 100},
            "assets": [{"key": "BTC-5m", "label": "BTC 5m", "asset": "BTC", "tf": "5m", "left": 100,
                        "price": 60000.0, "strike": 59990.0, "p_up": 0.7, "mode": "nyata"},
                       {"key": "BTC-15m", "label": "BTC 15m", "asset": "BTC", "tf": "15m", "left": 700,
                        "price": 60000.0, "strike": 60100.0, "p_up": 0.2, "mode": "nyata"}],
            "account": {"balance": 100.0, "by_market": {"BTC-15m": {"bets": 2, "wins": 2, "losses": 0,
                                                                     "pnl_today": 3.0, "pnl_total": 3.0}},
                        "recent": [{"id": 1, "aset": "BTC", "durasi": 900, "sisi": "NAIK", "jumlah": 10,
                                    "untuk_dimenangkan": 12, "status": "MENANG", "pnl": 2,
                                    "ronde_mulai_epoch": ROUND}]}}
    out = format_status(data, now=ROUND + 200)
    assert "BTC 15m" in out and "12m" in out           # sisa 700 dtk -> 12m
    assert "#1   BTC 15m" in out


# ------------------------------------------------------------------ API tiruan
def test_topic_matching_per_duration():
    pytest.importorskip("binance_sdk_w3w_prediction")
    from btc5m_bot.autotrade import AutoSettings, is_duration_topic, looks_like_duration

    t15 = {"startDate": ROUND * 1000, "endDate": (ROUND + 900) * 1000}
    assert is_duration_topic(t15, 900) and not is_duration_topic(t15, 300)
    assert looks_like_duration({"title": "BTC Up or Down - 15 Minutes"}, 900)
    assert not looks_like_duration({"title": "BTC Up or Down - 15 Minutes"}, 300)
    assert looks_like_duration({"title": "Bitcoin Up or Down - 1 Hour"}, 3600)
    assert looks_like_duration({"slug": "eth-updown-60m"}, 3600)
    os.environ["BINANCE_PREDICTION_TOPIC_ID_BTC_15M"] = "77"
    try:
        assert AutoSettings.from_env("BTC", 900).topic_id == 77
        assert AutoSettings.from_env("BTC", 900).round_seconds == 900
        assert AutoSettings.from_env("BTC", 300).topic_id is None
    finally:
        del os.environ["BINANCE_PREDICTION_TOPIC_ID_BTC_15M"]


def test_one_real_bet_per_end_time_across_durations(fake_api, tmp_path):
    from test_autotrade import _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.edge.min_free = False                         # taruhan $2 bebas diuji terpisah
    end = eng.current.end
    # 15m BTC yang berakhir bersamaan dengan ronde 5m ini sudah dibeli -> 5m tidak boleh menembak
    blocker = eng.ledger.add_bet(end - 900, "NAIK", 10, 11, now=clock.t, source="edge", duration=900)
    eng._edge_scan(checks=[])
    assert fake_api.orders == []
    assert "BTC 15m" in eng.edge_status["reason"]
    # taruhan 1 jam yang berakhir di waktu LAIN tidak menghalangi
    eng.ledger.delete_bet(blocker["id"])
    eng.ledger.add_bet(end + 300 - 3600, "NAIK", 10, 11, now=clock.t, source="edge", duration=3600)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    assert eng.ledger.bets_ending_at(end)[0]["durasi"] == 300


def test_live_list_accepts_market_names(fake_api, tmp_path):
    from test_autotrade import _edge_engine

    eng, _ = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.edge.live_assets = ("BTC-15M",)
    assert eng.edge_mode() == "simulasi"              # hanya 15m yang boleh uang asli
    eng.edge.live_assets = ("ETH", "BTC-5M")
    assert eng.edge_mode() == "nyata"
    eng.edge.live_assets = ("BTC",)                   # nama aset = semua durasi
    assert eng.edge_mode() == "nyata"


def test_small_strike_gap_is_not_a_warning():
    from btc5m_bot.engine import RoundState

    # contoh dari log VPS: BID order book 54.060,00 vs perkiraan transaksi 54.060,16
    assert RoundState(ROUND, ROUND + 300, strike_rest=54060.16, strike_ws=54060.00).strike_check == "dekat"
    assert RoundState(ROUND, ROUND + 300, strike_rest=54060.004, strike_ws=54060.00).strike_check == "cocok"
    assert RoundState(ROUND, ROUND + 300, strike_rest=54100.00, strike_ws=54060.00).strike_check == "beda"
