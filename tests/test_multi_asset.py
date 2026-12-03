"""Uji multi-aset (BTC/ETH/BNB): pembukuan bersama, batas per ronde, uang asli per aset, dashboard."""
import json
import threading
import urllib.error
from http.server import ThreadingHTTPServer

import pytest

from btc5m_bot.edge import EdgeSettings
from btc5m_bot.engine import asset_of
from btc5m_bot.ledger import Ledger
from btc5m_bot.telegram import Telegram
from btc5m_bot.web import Dashboard

from test_engine_web import ROUND, _req, make_engine, wiggle


def test_asset_of_symbol():
    assert asset_of("BTCUSDT") == "BTC" and asset_of("ethusdt") == "ETH" and asset_of("BNBUSDT") == "BNB"


def test_ledger_settles_per_asset_and_counts_round(tmp_path):
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 10, 12, asset="BTC")
    led.add_bet(ROUND, "TURUN", 10, 12, asset="ETH")
    assert len(led.bets_in_round(ROUND)) == 2
    done = led.settle_round(ROUND, 100.0, 101.0, asset="ETH")       # hanya taruhan ETH
    assert [b["aset"] for b in done] == ["ETH"] and done[0]["status"] == "KALAH"
    assert led.last_loss > 0
    assert [b["status"] for b in led.bets if b["aset"] == "BTC"] == ["TERBUKA"]
    again = Ledger(str(tmp_path))                                      # kolom aset tersimpan di CSV
    assert sorted(b["aset"] for b in again.bets) == ["BTC", "ETH"]


def test_old_csv_without_asset_column_reads_as_btc(tmp_path):
    (tmp_path / "taruhan.csv").write_text(
        "id,waktu,ronde_mulai_epoch,sisi,jumlah,untuk_dimenangkan,status,pnl,target,harga_akhir\n"
        f"1,1.0,{ROUND},NAIK,10,12,MENANG,2,1,2\n")
    assert Ledger(str(tmp_path)).bets[0]["aset"] == "BTC"


def test_edge_settings_live_assets_from_env(monkeypatch):
    monkeypatch.setenv("BOT_EDGE_NYATA_ASET", "btc, eth")
    monkeypatch.setenv("BOT_MAX_TARUHAN_PER_RONDE", "2")
    e = EdgeSettings.from_env()
    assert e.live_assets == ("BTC", "ETH") and e.max_bets_per_round == 2
    monkeypatch.delenv("BOT_EDGE_NYATA_ASET")
    monkeypatch.delenv("BOT_MAX_TARUHAN_PER_RONDE")
    e = EdgeSettings.from_env()
    assert e.live_assets == ("BTC",) and e.max_bets_per_round == 1


def test_eth_engine_has_own_simulation_ledger_and_strike_tolerance(tmp_path):
    eng, _ = make_engine(lambda t: 3500 + wiggle(t) * 0.05, ROUND + 5, tmp_path, symbol="ETHUSDT")
    assert eng.asset == "ETH"
    assert eng.sim_ledger.path.endswith("simulasi-eth/taruhan.csv")
    from btc5m_bot.engine import RoundState
    rs = RoundState(ROUND, ROUND + 300, strike_ws=3500.40, strike_api=3500.10)
    assert rs.strike_check == "resmi"                                  # selisih $0,30 wajar
    rs.strike_api = 3510.0
    assert rs.strike_check == "beda"                                   # > 0,05% harga


def test_topic_matching_per_asset():
    pytest.importorskip("binance_sdk_w3w_prediction")
    from btc5m_bot.autotrade import AutoSettings, is_5m_topic, is_asset_topic

    eth = {"title": "ETH Up or Down - 5 Minutes"}
    assert is_asset_topic(eth, "ETH") and not is_asset_topic(eth, "BTC")
    assert is_asset_topic({"title": "Ethereum Up or Down"}, "ETH")
    assert not is_asset_topic({"title": "Ethena price"}, "ETH")       # kata utuh saja
    assert is_asset_topic({"title": "BNB Up or Down - 5 Minutes"}, "BNB")
    assert is_5m_topic({"startDate": ROUND * 1000, "endDate": (ROUND + 300) * 1000})
    assert not is_5m_topic({"title": "ETH 5 min", "startDate": ROUND * 1000, "endDate": (ROUND + 900) * 1000})
    import os
    os.environ["BINANCE_PREDICTION_TOPIC_ID_ETH"] = "4242"
    try:
        s = AutoSettings.from_env("ETH")
        assert s.asset == "ETH" and s.topic_id == 4242 and s.queries == ("ETH", "Ethereum")
        assert AutoSettings.from_env("BTC").topic_id is None
    finally:
        del os.environ["BINANCE_PREDICTION_TOPIC_ID_ETH"]


def test_telegram_labels_asset():
    tg = Telegram("token", "1", zone_offset_minutes=420)
    buy = tg.fmt_buy("NAIK", ROUND, ROUND + 300, 10, 12, price=3501.2, strike=3500.0, asset="ETH")
    assert "ETH 5 Menit" in buy and "📍 ETH" in buy and "BTC" not in buy
    res = tg.fmt_result({"status": "MENANG", "sisi": "TURUN", "ronde_mulai_epoch": ROUND, "pnl": 2,
                         "jumlah": 10, "untuk_dimenangkan": 12, "aset": "BNB"}, None)
    assert "BNB 5 Menit" in res
    assert "ETH 5 Menit" in tg.fmt_fail("NAIK", ROUND, 10, "x", asset="ETH")
    assert "BTC 5 Menit" in tg.fmt_fail("NAIK", ROUND, 10, "x")


# ------------------------------------------------------------------ edge scan multi-aset (API tiruan)
pytest.importorskip("binance_sdk_w3w_prediction")
from test_autotrade import _edge_engine  # noqa: E402


def test_real_money_only_for_listed_assets(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    assert eng.edge_mode() == "nyata"                                 # BTC ada di daftar bawaan
    eng.asset = "ETH"
    assert eng.edge_mode() == "simulasi"                              # ETH belum diizinkan
    eng.edge.live_assets = ("BTC", "ETH")
    assert eng.edge_mode() == "nyata"


def test_one_real_bet_per_round_across_assets(fake_api, tmp_path):
    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    # engine ETH sudah membeli di ronde ini (pembukuan uang asli dipakai bersama)
    eng.ledger.add_bet(ROUND, "NAIK", 10, 11, now=clock.t, source="edge", asset="ETH")
    eng._edge_scan(checks=[])
    assert fake_api.orders == []
    assert "batas 1 taruhan per ronde" in eng.edge_status["reason"] and "ETH" in eng.edge_status["reason"]
    eng.edge.max_bets_per_round = 2                                   # bisa dinaikkan lewat env
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1
    assert {b["aset"] for b in eng.ledger.bets_in_round(ROUND)} == {"BTC", "ETH"}


def test_simulation_not_limited_by_other_assets(fake_api, tmp_path):
    eng, _ = _edge_engine(fake_api, tmp_path, mode="simulasi")
    eng.ledger.add_bet(ROUND, "NAIK", 10, 11, source="edge", asset="ETH")
    eng._edge_scan(checks=[])
    assert eng.sim_ledger.bets and eng.sim_ledger.bets[0]["aset"] == "BTC"


def test_real_loss_pauses_all_assets(fake_api, tmp_path):
    import time as _time
    eng, _ = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.ledger.last_loss = _time.time()                               # kalah di aset lain
    eng._edge_scan(checks=[])
    assert "jeda setelah kalah" in eng.edge_status["reason"] and fake_api.orders == []


# ------------------------------------------------------------------ dashboard multi-aset
@pytest.fixture()
def multi_dashboard(tmp_path):
    shared = Ledger(str(tmp_path))
    engines = {}
    for asset, base in (("BTC", 60000.0), ("ETH", 3500.0)):
        eng, clock = make_engine(lambda t, base=base: base + wiggle(t) * base / 60000, ROUND + 5,
                                 tmp_path, symbol=f"{asset}USDT")
        eng.ledger = shared
        eng.primary = not engines
        eng.bootstrap()
        eng.step()
        engines[asset] = eng
    dash = Dashboard(engines, "rahasia", backtest=None, zone_offset_minutes=420)
    server = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler())
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", engines, shared
    server.shutdown()


def test_dashboard_switches_asset(multi_dashboard):
    base, engines, _ = multi_dashboard
    btc = json.loads(_req(base + "/api/state", "rahasia").read())
    eth = json.loads(_req(base + "/api/state?aset=eth", "rahasia").read())
    assert btc["asset"] == "BTC" and eth["asset"] == "ETH"
    assert eth["symbol"] == "ETHUSDT" and eth["price"] < 10000 < btc["price"]
    assert [a["asset"] for a in eth["assets"]] == ["BTC", "ETH"]
    with pytest.raises(urllib.error.HTTPError) as exc:
        _req(base + "/api/state?aset=XRP", "rahasia")
    assert exc.value.code == 404


def test_dashboard_bet_goes_to_selected_asset(multi_dashboard):
    base, engines, shared = multi_dashboard
    out = json.loads(_req(base + "/api/bet?aset=ETH", "rahasia",
                          json.dumps({"jumlah": 10, "untuk_dimenangkan": 12, "sisi": "NAIK"}).encode()).read())
    assert out["bet"]["aset"] == "ETH"
    assert shared.bets[0]["aset"] == "ETH"
    # pengaturan modal dipakai bersama dan ikut ke pembukuan simulasi tiap aset
    _req(base + "/api/akun", "rahasia", json.dumps({"modal_awal": 150, "taruhan_min": 5,
                                                    "taruhan_maks": 20, "batas_rugi_harian": 30}).encode())
    assert all(e.sim_ledger.settings.modal_awal == 150 for e in engines.values())


def test_dashboard_stream_per_asset(multi_dashboard):
    base, _, _ = multi_dashboard
    resp = _req(base + "/api/stream?aset=ETH", "rahasia")
    chunk = b""
    while b"data: " not in chunk or not chunk.endswith(b"\n\n"):
        chunk += resp.read1(4096)
    snap = json.loads(chunk.split(b"data: ", 1)[1].split(b"\n\n", 1)[0])
    assert snap["asset"] == "ETH" and len(snap["assets"]) == 2
    resp.close()


def test_cli_parse_assets():
    from btc5m_bot.cli import parse_assets

    assert parse_assets("btc, eth,BNB,eth") == ["BTC", "ETH", "BNB"]
    assert parse_assets(None, fallback="ETH") == ["ETH"]
    with pytest.raises(SystemExit):
        parse_assets("XRP")


def test_execute_never_buys_below_minimum(fake_api):
    from test_autotrade import make_trader

    trader = make_trader(fake_api)
    trader.setup()
    fake_api.price, fake_api.liquidity = 0.80, 8.0                     # hanya ±$8 dijual
    res = trader.execute("NAIK", 15, 0.85, ROUND, ROUND + 300, min_stake=10)
    assert res["status"] == "DILEWATI" and "minimal $10" in res["reason"] and fake_api.orders == []
    fake_api.liquidity = 40.0
    res = trader.execute("NAIK", 15, 0.85, ROUND, ROUND + 300, min_stake=10)
    assert res["status"] == "TERKIRIM" and res["stake"] == 15


# ------------------------------------------------------------------ hanya live: ringkasan per aset & btc5m-live
def test_summary_by_asset(tmp_path):
    led = Ledger(str(tmp_path))
    a = led.add_bet(ROUND, "NAIK", 10, 12, now=ROUND + 10, asset="BTC")
    led.add_bet(ROUND, "TURUN", 15, 18, now=ROUND + 10, asset="ETH")
    led.add_bet(ROUND + 300, "NAIK", 12, 14, now=ROUND + 310, asset="ETH")
    led.settle_round(ROUND, 100.0, 101.0)                               # NAIK menang, TURUN kalah
    by = led.summary(now=ROUND + 400)["by_asset"]
    assert by["BTC"] == {"bets": 1, "wins": 1, "losses": 0, "pnl_total": 2.0, "pnl_today": 2.0,
                         "open_amount": 0.0, "staked": 10.0}
    assert by["ETH"]["losses"] == 1 and by["ETH"]["pnl_total"] == -15.0 and by["ETH"]["open_amount"] == 12.0
    assert a["aset"] == "BTC"


def test_page_shows_only_live(multi_dashboard):
    base, _, _ = multi_dashboard
    page = _req(base + "/", "rahasia").read().decode()
    assert "Live per aset" in page and "Taruhan live" in page
    for gone in ("simCard", "Saldo simulasi", "Statistik sinyal", "btTxt"):
        assert gone not in page


def test_status_command_prints_live_summary(multi_dashboard, capsys):
    from btc5m_bot.cli import main

    base, engines, shared = multi_dashboard
    shared.add_bet(ROUND, "NAIK", 12, 14, source="edge", asset="ETH")
    shared.settle_round(ROUND, 100.0, 101.0, asset="ETH")
    assert main(["status", "--url", base, "--password", "rahasia", "--env-file", "/tidak/ada"]) == 0
    out = capsys.readouterr().out
    assert "STATUS LIVE" in out and "Auto-tembak: tidak aktif" in out
    assert "BTC" in out and "ETH" in out and "+$2.00" in out and "✓ MENANG" in out
    assert "rahasia" not in out
    assert main(["status", "--url", base, "--password", "salah", "--env-file", "/tidak/ada"]) == 1
    assert "password dashboard ditolak" in capsys.readouterr().out
