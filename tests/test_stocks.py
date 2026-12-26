"""Market saham/komoditas 15 menit, harga relatif, tembakan kecil, dan penghematan API."""
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from test_engine_web import ROUND, make_engine, run_until, wiggle


# ---------------------------------------------------------------------------------- daftar aset
def test_asset_registry(monkeypatch):
    from btc5m_bot.assets import DEFAULT_STOCKS, asset_for_symbol, info, parse_list
    from btc5m_bot.engine import asset_of

    nvda = info("nvda")
    assert (nvda.symbol, nvda.group, nvda.relative) == ("NVDABUSDT", "saham", True)
    assert info("BTC").relative is False and info("BTC").symbol == "BTCUSDT"
    assert info("XAU").group == "komoditas" and info("XAU").symbol == "PAXGUSDT"
    assert info("SKHYNIX").symbol == "SKHYBUSDT" and info("MU").symbol == "MUBUSDT"
    assert info("ORCL").symbol == "ORCLBUSDT"                   # saham baru: <TICKER>BUSDT
    monkeypatch.setenv("BOT_SIMBOL_ORCL", "ORCLXUSDT")
    assert info("ORCL").symbol == "ORCLXUSDT" and asset_for_symbol("ORCLXUSDT") == "ORCL"
    with pytest.raises(ValueError, match="minyak"):
        info("CL")
    assert asset_of("NVDABUSDT") == "NVDA" and asset_of("PAXGUSDT") == "XAU" and asset_of("ETHUSDT") == "ETH"
    assert "NVDA" in DEFAULT_STOCKS and "XAU" in DEFAULT_STOCKS and "CL" not in DEFAULT_STOCKS
    assert parse_list("nvda, qqq,NVDA") == ["NVDA", "QQQ"]
    with pytest.raises(ValueError):
        parse_list("ORCL")                                        # tidak dikenal tanpa allow_new
    assert parse_list("ORCL", allow_new=True) == ["ORCL"]


def test_parse_stocks_env():
    from btc5m_bot.assets import DEFAULT_STOCKS
    from btc5m_bot.cli import parse_stocks

    assert parse_stocks(None) == [] and parse_stocks("tidak") == []
    assert parse_stocks("semua") == list(DEFAULT_STOCKS)
    both = parse_stocks("semua, TSLA,ORCL")
    assert both[:len(DEFAULT_STOCKS)] == list(DEFAULT_STOCKS) and both[-2:] == ["TSLA", "ORCL"]
    assert parse_stocks("nvda,qqq") == ["NVDA", "QQQ"]
    with pytest.raises(SystemExit):
        parse_stocks("CL")


def test_stock_topics_matched_by_ticker():
    from btc5m_bot.autotrade import is_asset_topic

    nvda = {"title": "NVDA Naik atau Turun dalam 15 menit"}
    assert is_asset_topic(nvda, "NVDA") and not is_asset_topic(nvda, "META")
    assert is_asset_topic({"title": "MU Up or Down - 15 Minutes"}, "MU")
    assert not is_asset_topic({"title": "MUU Up or Down"}, "MU")
    assert is_asset_topic({"title": "SKHYNIX Naik atau Turun dalam 15 menit"}, "SKHYNIX")
    assert is_asset_topic({"title": "XAU Naik atau Turun dalam 15 menit"}, "XAU")
    assert not is_asset_topic({"title": "Metaverse token"}, "META")


# ---------------------------------------------------------------------------------- harga relatif
TOKEN = 134.00
OFFICIAL = 100.00          # harga resmi sengaja beda jauh dari token (premi/kurs)


def token_path(t):
    if t < ROUND:
        return TOKEN + wiggle(t) * 0.001
    return TOKEN + min(0.20, (t - ROUND) * 0.002) + wiggle(t) * 0.0003


def _stock_engine(tmp_path, path=token_path):
    eng, clock = make_engine(path, ROUND - 10, tmp_path, symbol="NVDABUSDT", round_seconds=900)
    eng.bootstrap()
    clock.t = ROUND + 1
    eng.step()
    eng.current.strike_api = OFFICIAL
    return eng, clock


def test_stock_engine_uses_token_move_not_level(tmp_path):
    eng, clock = _stock_engine(tmp_path)
    assert (eng.asset, eng.group, eng.relative, eng.tf) == ("NVDA", "saham", True, "15m")
    events = []
    eng.add_listener(events.append)
    run_until(eng, clock, ROUND + 600, dt=1.0)
    rs, st = eng.current, eng.state
    assert rs.strike_check == "resmi" and st["strike"] == OFFICIAL
    ratio = OFFICIAL / rs.proxy_start
    assert st["price"] == pytest.approx(token_path(clock.t) * ratio, rel=1e-9)
    assert st["proxy_price"] == pytest.approx(token_path(clock.t)) and st["relative"] is True
    assert st["p_up"] > 0.9                                      # token naik 0,15% -> NAIK
    assert rs.tie_step == 0 and eng.edge_view.p_tie == 0         # harga tokennya bukan harga resmi
    assert not [e for e in events if e["type"] == "warning"]     # beda level bukan "target berbeda"
    # ronde selesai tanpa harga akhir API: harga akhir token dikalikan rasio yang sama
    run_until(eng, clock, ROUND + 900 + 5, dt=1.0)
    row = eng.history[-1]
    assert row["strike"] == OFFICIAL and row["outcome"] == "NAIK"
    assert row["final"] == pytest.approx(token_path(ROUND + 900) * ratio, rel=2e-5)


def test_stock_waits_for_token_start_before_mixing_units(tmp_path):
    eng, clock = make_engine(token_path, ROUND - 10, tmp_path, symbol="NVDABUSDT", round_seconds=900)
    eng.bootstrap()
    eng.rest.strike_for_round = lambda symbol, start, length: None       # harga token di awal ronde belum ada
    clock.t = ROUND + 2
    eng.step()
    eng.current.strike_api = OFFICIAL
    clock.t += 1
    eng.step()
    assert eng.state["strike"] is None and eng.state["p_up"] is None


def _fake_trader(mode="nyata"):
    return SimpleNamespace(settings=SimpleNamespace(mode=mode), enabled=True, ready=True,
                           status=lambda: {"mode": mode})


def test_stock_real_money_needs_tracking_proof(tmp_path):
    from btc5m_bot.edge import EdgeSettings

    eng, _ = _stock_engine(tmp_path)
    eng.trader = _fake_trader()
    eng.edge = EdgeSettings(live=True, live_assets=("BTC", "SAHAM")).for_duration(900)
    assert eng.edge_mode() == "simulasi"
    assert "menunggu bukti" in eng.mode_note() and "0/0" in eng.mode_note()
    wide = eng.basis_buffer()
    assert wide == pytest.approx(eng.state["price"] * 5e-4)      # tanpa data: cadangan 0,05%
    start = ROUND - 900 * 12
    official, token = 100.0, 134.0
    for k in range(12):                                          # 12 ronde berurutan, arah sama
        sign = 1 if k % 3 else -1
        eng.anchors.append((start + 900 * k, official, token))
        official *= 1 + sign * 0.002
        token *= 1 + sign * 0.0021
    t = eng.tracking()
    assert t["pairs"] == 11 and t["clear"] == 11 and t["agree"] == 11
    assert t["drift_max"] == pytest.approx(0.0001, rel=0.05)
    assert eng.tracking_ok() and eng.edge_mode() == "nyata"
    assert eng.mode_note().startswith("masa uji NVDA: baru 0/5")  # saham baru: taruhan minimal dulu
    assert eng.basis_buffer() < wide
    # arah sering berlawanan -> kembali simulasi
    eng.anchors.clear()
    for k in range(12):
        eng.anchors.append((start + 900 * k, 100.0 * (1 + 0.002 * (k % 2)), 134.0 * (1 + 0.002 * ((k + 1) % 2))))
    assert not eng.tracking_ok() and eng.edge_mode() == "simulasi"
    # tanpa izin uang asli untuk saham: simulasi tanpa catatan
    eng.edge = replace(eng.edge, live_assets=("BTC",))
    assert eng.edge_mode() == "simulasi" and eng.mode_note() == ""


def test_group_names_allow_live(tmp_path):
    from btc5m_bot.edge import EdgeSettings

    eng, _ = make_engine(lambda t: 60000.0 + wiggle(t), ROUND, tmp_path)
    eng.trader = _fake_trader()
    for wanted, mode in ((("KRIPTO",), "nyata"), (("SEMUA",), "nyata"), (("SAHAM",), "simulasi"),
                         (("BTC-5M",), "nyata"), (("ETH",), "simulasi")):
        eng.edge = EdgeSettings(live=True, live_assets=wanted)
        assert eng.edge_mode() == mode, wanted


# ---------------------------------------------------------------------------------- tembakan kecil
@pytest.fixture()
def edge_live(fake_api, tmp_path):
    from test_autotrade import _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.ledger.update_settings(taruhan_min=2, untung_min=0)      # tes untung minimal di bawah
    # rapor market & order bertahap diuji terpisah
    eng.edge = replace(eng.edge, proof_bets=0, market_window=0, order_chunk=0)
    return eng, clock


def test_small_shot_when_direction_almost_certain(fake_api, edge_live):
    eng, clock = edge_live
    fake_api.price = 0.985                                       # model ~99,8%: selisih ~1,3 poin
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and eng.edge_status["tier"] == "kecil"
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["sumber"] == "edge-kecil" and bet["jumlah"] == 2.0
    assert eng.current.small_done and not eng.current.edge_done
    assert checks[0][4]["tier"] == "kecil" and eng.edge_misses == {"kecil": 1}
    eng._edge_scan(checks=checks)                                # tidak mengulang tembakan kecil
    assert len(fake_api.orders) == 1
    # selisih membesar -> bot MENAMBAH taruhan ukuran Kelly di sisi yang sama
    fake_api.price = 0.90
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 2 and eng.current.edge_done
    bets = eng.ledger.bets_ending_at(eng.current.end)
    assert sorted(b["sumber"] for b in bets) == ["edge", "edge-kecil"]
    assert max(b["jumlah"] for b in bets) > 10


def test_small_shot_respects_limits(fake_api, edge_live):
    eng, clock = edge_live
    fake_api.price = 0.985
    end = eng.current.end
    for asset in ("ETH", "BNB", "NVDA", "QQQ"):
        eng.ledger.add_bet(end - 300, "NAIK", 2, 2.05, now=clock.t, source="edge-kecil", asset=asset)
    eng.edge = replace(eng.edge, min_free=False)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "batas 4 tembakan kecil" in eng.edge_status["reason"]
    # taruhan $2 bebas (bawaan): tembakan $2 tidak memakai jatah, market ini tetap membeli $2
    eng.edge = replace(eng.edge, min_free=True)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and eng.ledger.bets_ending_at(end)[-1]["jumlah"] == 2.0


def test_top_up_blocked_on_opposite_small_bet(fake_api, edge_live):
    eng, clock = edge_live
    eng.edge = replace(eng.edge, hedge_enabled=False)            # balik arah diuji terpisah
    eng.ledger.add_bet(eng.current.start, "TURUN", 2, 4, now=clock.t, source="edge-kecil")
    eng._edge_scan(checks=[])                                    # normal NAIK, tapi BTC punya TURUN kecil
    assert fake_api.orders == [] and "sisi lain" in eng.edge_status["reason"]


def test_small_disabled_and_simulation(fake_api, tmp_path):
    from test_autotrade import _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path)                # simulasi
    eng.ledger.update_settings(taruhan_min=2, untung_min=0)
    eng.sim_ledger.settings = eng.ledger.settings
    fake_api.price = 0.985
    eng.edge = replace(eng.edge, small_enabled=False)
    eng._edge_scan(checks=[])
    assert eng.sim_ledger.bets == [] and eng.edge_status["ok"] is False
    eng.edge = replace(eng.edge, small_enabled=True)
    eng._edge_scan(checks=[])
    assert eng.sim_ledger.bets[0]["sumber"] == "simulasi-edge-kecil" and fake_api.orders == []


def test_small_loss_pauses_only_that_asset(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    led.update_settings(taruhan_min=2, taruhan_maks=20)
    led.add_bet(ROUND, "NAIK", 2, 2.05, source="edge-kecil", asset="BNB")
    led.settle_round(ROUND, 100.0, 99.0)
    assert led.last_loss == 0.0 and led.last_loss_market.get(("BNB", 300), 0) > 0
    led.add_bet(ROUND + 300, "NAIK", 1.95, 2.61, source="edge", asset="ETH", duration=3600)  # minimal (normal)
    led.settle_round(ROUND + 300, 100.0, 99.0)
    assert led.last_loss == 0.0 and led.last_loss_market.get(("ETH", 3600), 0) > 0
    led.add_bet(ROUND + 450, "NAIK", 12, 13, source="edge-kecil", asset="ETH")    # tembakan kecil dinaikkan
    led.settle_round(ROUND + 450, 100.0, 99.0)
    assert led.last_loss == 0.0 and led.last_loss_asset.get("ETH", 0) > 0
    led.add_bet(ROUND + 600, "NAIK", 10, 12, source="edge")                       # kalah besar
    led.settle_round(ROUND + 600, 100.0, 99.0)
    assert led.last_loss > 0


def test_small_loss_pause_keeps_other_assets(fake_api, edge_live):
    eng, _ = edge_live
    eng.ledger.last_loss_asset["BNB"] = time.time()              # BNB dijeda, BTC tetap jalan
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    eng.current.edge_done = False
    eng.ledger.last_loss_asset["BTC"] = time.time()
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and "jeda BTC setelah kalah taruhan kecil" in eng.edge_status["reason"]


def test_telegram_loss_pause_scope():
    from btc5m_bot.telegram import Telegram

    tg = Telegram("t", "c")
    bet = {"status": "KALAH", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "pnl": -1.95, "jumlah": 1.95,
           "aset": "BNB", "durasi": 3600, "harga_akhir": 99.0, "target": 100.0}
    assert "untuk BNB saja" in tg.fmt_result(bet, None, cooldown_minutes=30, pause_asset="BNB")
    assert "(semua market)" in tg.fmt_result(bet, None, cooldown_minutes=30)


def test_small_stake_helper():
    from btc5m_bot.engine import small_stake

    assert small_stake(2.0, 100.0, None, 500.0) == (2.0, "tembakan kecil $2.00 (taruhan minimal)")
    assert small_stake(2.0, 1.5, None, None)[0] == 0.0
    assert small_stake(2.0, 100.0, 50.0, 1.0)[0] == 0.0          # likuiditas $0.90


# ---------------------------------------------------------------------------------- hemat API
def test_low_probability_skips_order_book_call(fake_api, edge_live):
    eng, _ = edge_live
    eng.edge_view = replace(eng.edge_view, p_side=0.6)
    before = len(fake_api.calls)
    eng._edge_scan(checks=[])
    assert "peluang model 60.0% < 80%" in eng.edge_status["reason"]
    assert not [c for c in fake_api.calls[before:] if c[1].endswith("/order-book")]


def test_missing_round_backs_off(fake_api, tmp_path):
    from test_autotrade import make_trader

    trader = make_trader(fake_api)
    far = ROUND + 300 * 1000
    assert trader.market_for_round(far, far + 300) is None
    n = len(fake_api.calls)
    assert trader.market_for_round(far, far + 300) is None       # dalam jeda: tanpa panggilan API
    assert len(fake_api.calls) == n
    trader._not_found[far] = (0.0, 2.0)                          # jeda habis -> coba lagi, jeda dobel
    trader.market_for_round(far, far + 300)
    assert trader._not_found[far][1] == 4.0


def test_market_search_shared_between_markets(fake_api, tmp_path):
    from test_autotrade import make_trader

    a, b = make_trader(fake_api), make_trader(fake_api)
    a.discover_topics(ROUND, ROUND + 300)
    n = len(fake_api.calls)
    b.discover_topics(ROUND, ROUND + 300)                        # engine lain: dari cache bersama
    assert len(fake_api.calls) == n


def test_failed_order_detail_logged():
    from btc5m_bot.autotrade import order_detail

    text = order_detail({"orderId": "o-1", "status": "FAILED", "fillPercentage": "0", "networkFee": "0.01",
                         "failReason": "MAKER_ORDER_FILLED", "walletAddress": "0xabc"})
    assert "networkFee=0.01" in text and "failReason=MAKER_ORDER_FILLED" in text and "0xabc" not in text


# ---------------------------------------------------------------------------------- feed token sepi
class CountingRest:
    def __init__(self):
        self.calls = 0

    def book_ticker(self, symbol):
        self.calls += 1
        return 134.0, 134.05


def test_quiet_feed_keeps_ws_price_and_limits_rest():
    from btc5m_bot.binance import PriceFeed

    rest = CountingRest()
    quiet = PriceFeed("NVDABUSDT", rest, use_ws=False, quiet=True)
    loud = PriceFeed("BTCUSDT", rest, use_ws=False)
    for feed in (quiet, loud):
        feed._price, feed._recv_time, feed._source, feed._connected = 134.1, time.time() - 30, "ws", True
    assert quiet.price() == (134.1, "ws") and rest.calls == 0     # order book diam 30 dtk: tetap berlaku
    assert loud.price() == (134.02, "rest") and rest.calls == 1
    quiet._connected, quiet._recv_time = False, time.time() - 30
    assert quiet.price()[1] == "rest" and rest.calls == 2
    quiet._recv_time = time.time() - 30
    assert quiet.price()[1] == "rest" and rest.calls == 2         # REST paling sering tiap 5 dtk


def test_quiet_feed_price_at_boundary():
    from btc5m_bot.binance import PriceFeed

    for quiet, expected in ((True, 134.2), (False, None)):
        feed = PriceFeed("NVDABUSDT", CountingRest(), use_ws=False, quiet=quiet)
        now_ms = time.time() * 1000
        boundary = now_ms - 4000
        feed._connected, feed._connected_since_ms = True, boundary - 60_000
        feed._quotes.append((boundary - 20_000, 134.2))
        feed._last_quote_ms = boundary - 20_000
        assert feed.price_before(boundary) == expected


# ---------------------------------------------------------------------------------- tampilan
def test_dashboard_and_status_group_stock_markets(tmp_path):
    from btc5m_bot.ledger import Ledger
    from btc5m_bot.status import format_status
    from btc5m_bot.web import Dashboard

    shared = Ledger(str(tmp_path))
    btc, _ = make_engine(lambda t: 60000.0 + wiggle(t), ROUND + 5, tmp_path, symbol="BTCUSDT")
    nvda, _ = make_engine(token_path, ROUND + 5, tmp_path / "s", symbol="NVDABUSDT", round_seconds=900)
    for eng in (btc, nvda):
        eng.ledger = shared
        eng.bootstrap()
        eng.step()
    nvda.sim_ledger.add_bet(ROUND, "NAIK", 2, 2.1, source="simulasi-edge-kecil", asset="NVDA", duration=900)
    nvda.sim_ledger.settle_round(ROUND, 100.0, 101.0)
    dash = Dashboard({"a": btc, "b": nvda}, "x")
    assets = {a["key"]: a for a in dash.assets()}
    assert assets["NVDA-15m"]["group"] == "saham" and assets["NVDA-15m"]["relative"]
    assert assets["NVDA-15m"]["sim"] == {"wins": 1, "losses": 0, "pnl": pytest.approx(0.1)}
    assert assets["BTC-5m"]["group"] == "kripto" and assets["BTC-5m"]["tracking"] is None
    assert dash.pick("/api/state?aset=NVDA") is nvda
    out = format_status({"assets": list(assets.values()), "account": {}}, now=ROUND)
    assert "+ 1 market saham/komoditas mode simulasi" in out and "NVDA 15m    simulasi 1/0 +$0.10" in out
    assert "\nBTC 5m " in out


def test_health_summarizes_stock_rows():
    from btc5m_bot.health import OK, check_bot

    state = {"assets": [{"label": "BTC 5m", "ready": True, "price": 1.0, "age": 1, "ws": True, "mode": "nyata"},
                        {"label": "NVDA 15m", "relative": True, "ready": True, "price": 1.0, "age": 1,
                         "ws": True, "mode": "simulasi"},
                        {"label": "QQQ 15m", "relative": True, "ready": True, "price": 1.0, "age": 1,
                         "ws": True, "mode": "simulasi"}]}
    rows = check_bot(state)
    assert ("Data saham/komoditas", OK, "2 market sehat: NVDA 15m, QQQ 15m") in rows
    assert any(r[0] == "Data BTC 5m" for r in rows)


def test_orderlog_detail_column_and_migration(tmp_path):
    import csv
    from btc5m_bot.orderlog import FIELDS, OrderLog
    path = tmp_path / "orders.csv"
    old = [f for f in FIELDS if f != "detail"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=old)
        w.writeheader()
        w.writerow({"waktu": "1", "market": "BTC 5m", "hasil": "GAGAL", "order_id": "9"})
    log = OrderLog(str(path))
    log.add(market="NVDA 15m", hasil="GAGAL", detail="fillPercentage=0; failReason=NO_LIQUIDITY")
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        assert reader.fieldnames == FIELDS
    assert len(rows) == 2 and rows[0]["order_id"] == "9"
    assert rows[1]["detail"].startswith("fillPercentage=0")
    assert log.summary()["recent_failed"][0]["detail"].endswith("NO_LIQUIDITY")


# ---------------------------------------------------------------------------------- untung minimal
def test_profit_stake_helper():
    from btc5m_bot.engine import profit_stake

    assert profit_stake(2.0, 0.80, 0.40, 40.0) == (2.0, None)               # $2 di 80¢ untung $0,50
    stake, note = profit_stake(2.0, 0.95, 0.40, 40.0)
    assert 7.9 < stake < 8.1 and "agar untung" in note                     # 0,40 x 1,05 x 0,95/0,05
    stake, note = profit_stake(2.0, 0.97, 0.40, 10.0)
    assert stake == 0.0 and "minimal $0.40" in note and "$0.31" in note    # $10 di 97¢ untung $0,31
    assert profit_stake(2.0, 0.97, 0.0, 10.0) == (2.0, None)               # 0 = mati
    plain, _ = profit_stake(2.0, 0.95, 0.40, 40.0)
    with_fee, _ = profit_stake(2.0, 0.95, 0.40, 40.0, fee_bps=200)
    assert plain < with_fee < plain * 1.05                                 # biaya kecil di harga ekstrem
    # quote asli NVDA: $1 di 69,63% (biaya 0,013): perkiraan biaya harus mendekati
    eff_book = 0.987 / 1.4362
    eff = eff_book + 2 * 0.02 * eff_book * (1 - eff_book)
    assert abs(eff - 1 / 1.4362) < 0.002


def test_small_shot_raised_to_min_profit(fake_api, edge_live):
    eng, clock = edge_live
    eng.ledger.update_settings(untung_min=0.40)
    fake_api.price = 0.985
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and eng.edge_status["tier"] == "kecil"
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["untuk_dimenangkan"] - bet["jumlah"] >= 0.40
    assert bet["jumlah"] <= eng.ledger.settings.taruhan_maks


def test_min_profit_skips_when_max_stake_too_small(fake_api, edge_live):
    eng, _ = edge_live
    eng.ledger.update_settings(untung_min=1.0, taruhan_maks=10)
    fake_api.price = 0.985                                       # $10 di 98,5¢ hanya untung ±$0,15
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.edge_misses.get("untung") == 1
    assert "untung bila menang hanya" in eng.edge_status["reason"]


def test_quote_profit_check_requotes_bigger_stake(fake_api, tmp_path):
    from test_autotrade import make_trader

    trader = make_trader(fake_api, mode="nyata")
    trader.setup()
    fake_api.price, fake_api.liquidity = 0.95, 500.0
    from test_autotrade import ROUND
    res = trader.execute("NAIK", 2.0, 0.97, ROUND, ROUND + 300, min_stake=2, min_profit=0.40, max_stake=20)
    assert res["status"] == "TERKIRIM" and res["shares"] - res["stake"] >= 0.40 and res["stake"] <= 20
    res = trader.execute("NAIK", 2.0, 0.97, ROUND, ROUND + 300, min_stake=2, min_profit=0.40, max_stake=5)
    assert res["status"] == "DILEWATI" and "untung bila menang hanya" in res["reason"]
    from btc5m_bot.engine import miss_kind
    assert miss_kind(res) == "untung"


def test_account_min_profit_setting(tmp_path):
    import json
    from btc5m_bot.ledger import Ledger

    (tmp_path / "akun.json").write_text(json.dumps({"modal_awal": 50, "taruhan_min": 2, "taruhan_maks": 20,
                                                     "batas_rugi_harian": 20}))
    led = Ledger(str(tmp_path))
    assert led.settings.untung_min == 2.0                        # file lama tanpa kolom: bawaan $2
    assert led.update_settings(untung_min=1).untung_min == 1.0
    with pytest.raises(ValueError):
        led.update_settings(untung_min=-1)


def test_loss_room_counts_open_bets(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    led.update_settings(modal_awal=100, taruhan_min=2, taruhan_maks=40, batas_rugi_harian=40)
    led.add_bet(ROUND, "NAIK", 28, 28.45, now=ROUND + 10, source="edge-kecil")
    acc = led.summary(420, now=ROUND + 20)
    assert acc["loss_room_today"] == 12.0                       # 40 - 28 yang masih terbuka
    led.settle_round(ROUND, 100.0, 101.0)                        # menang -> ruang kembali penuh
    assert led.summary(420, now=ROUND + 400)["loss_room_today"] == 40.0


def test_frozen_official_price_blocks_shots(tmp_path):
    eng, clock = _stock_engine(tmp_path)
    start = eng.current.start if eng.current else ROUND
    eng.anchors.clear()
    eng.anchors.append((start - 900, 133.46, 133.51))
    eng.anchors.append((start, 133.46, 133.70))                  # resmi diam, token bergerak
    assert eng.official_frozen()
    eng.anchors.append((start + 900, 133.52, 133.76))
    assert not eng.official_frozen()


def test_frozen_official_price_skips_edge_scan(tmp_path):
    from btc5m_bot.edge import EdgeSettings

    eng, clock = _stock_engine(tmp_path)
    eng.trader = _fake_trader("simulasi")
    eng.edge = EdgeSettings().for_duration(900)
    run_until(eng, clock, ROUND + 700, dt=1.0)                   # sisa 200 dtk: di jendela pindai
    eng.anchors.clear()
    eng.anchors.append((ROUND - 900, OFFICIAL, TOKEN))
    eng.anchors.append((ROUND, OFFICIAL, TOKEN * 1.001))
    eng._edge_scan(checks=[])
    assert "tidak bergerak" in eng.edge_status["reason"]


# ---------------------------------------------------------------------------------- taruhan besar hanya bila pasti
def test_sure_cap_helper():
    from btc5m_bot.edge import EdgeSettings, sure_cap

    s = EdgeSettings()
    assert sure_cap(0.85, 2, 20, s) == 2.0                       # kasus BNB: model 88%, belum pasti
    assert sure_cap(0.90, 2, 20, s) == 2.0
    assert sure_cap(0.935, 2, 20, s) == pytest.approx(11.0, abs=0.01)
    assert sure_cap(0.97, 2, 20, s) == 20.0 and sure_cap(0.995, 2, 20, s) == 20.0
    assert sure_cap(None, 2, 20, s) == 2.0


def test_uncertain_direction_bets_only_minimum(fake_api, edge_live):
    eng, clock = edge_live
    eng.edge = replace(eng.edge, sure_only=True, sure_start=0.9999, sure_full=1.0)   # BOT_HANYA_PASTI=ya
    eng._edge_scan(checks=[])                                    # app 90¢ vs model ~99%: Kelly besar
    assert len(fake_api.orders) == 1
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["jumlah"] == 2.0 and bet["sumber"] == "edge"


def test_uncertain_direction_skips_when_min_profit_needs_bigger_stake(fake_api, edge_live):
    eng, _ = edge_live
    eng.ledger.update_settings(untung_min=0.40)
    eng.edge = replace(eng.edge, sure_only=True, sure_start=0.9999, sure_full=1.0)
    eng._edge_scan(checks=[])                                    # $2 di 90¢ hanya untung $0,22
    assert fake_api.orders == [] and eng.edge_misses.get("untung") == 1


def test_telegram_buy_shows_stress_probability():
    from btc5m_bot.telegram import Telegram

    tg = Telegram("t", "c")
    text = tg.fmt_buy("NAIK", ROUND, ROUND + 900, 2.0, 2.54, 0.884, 0.114, 96, 457.94, 457.56,
                      asset="BNB", p_stress=0.83)
    assert "model 88.4%, uji stres 83.0%" in text


# ---------------------------------------------------------------------------------- rekor per aset
def test_bad_record_limits_asset_to_minimum(fake_api, edge_live):
    eng, clock = edge_live
    led = eng.ledger
    for k, final in enumerate((99.0, 99.0, 101.0)):              # 2 kalah, 1 menang (BTC)
        start = ROUND - 3600 + k * 300
        led.add_bet(start, "NAIK", 20, 25, now=clock.t - 4000, source="edge")
        led.settle_round(start, 100.0, final)
    led.last_loss = 0.0                                          # tanpa jeda 30 menit
    assert led.recent_record("BTC", 10) == (3, 2) and led.recent_record("ETH", 10) == (0, 0)
    assert "rekor BTC: 2 kalah dari 3" in eng.record_limit()
    assert "rekor BTC" in eng.mode_note()
    eng._edge_scan(checks=[])                                    # app 90¢ vs model ~99%: normalnya besar
    bet = led.summary(420, now=clock.t)["recent"][0]
    assert len(fake_api.orders) == 1 and bet["jumlah"] == 2.0
    eng.edge = replace(eng.edge, record_window=0)                # dimatikan
    assert eng.record_limit() == ""


def test_tracking_anchors_survive_restart(tmp_path):
    eng, _ = _stock_engine(tmp_path)
    assert eng.anchor_path and eng.anchor_path.endswith("jejak-nvda-15m.json")
    for k in range(3):
        eng.anchors.append((ROUND - 900 * (3 - k), OFFICIAL + k, TOKEN + k))
    eng._save_anchors()
    again, _ = _stock_engine(tmp_path)
    assert list(again.anchors)[:3] == list(eng.anchors)[:3]
    btc, _ = make_engine(lambda t: 60000.0, ROUND - 10, tmp_path / "btc")
    assert btc.anchor_path is None                               # kripto tidak perlu jejak


def test_partial_fill_scales_payout(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    bet = led.add_bet(ROUND, "NAIK", 2.0, 3.02, source="edge")
    assert led.update_bet(bet["id"], 1.97, None)["untuk_dimenangkan"] == 3.02    # biaya kecil: tetap
    bet = led.add_bet(ROUND, "NAIK", 2.0, 3.02, source="edge")
    upd = led.update_bet(bet["id"], 1.54, None)                                   # terisi 77%
    assert upd["jumlah"] == 1.54 and upd["untuk_dimenangkan"] == 2.33
    bet = led.add_bet(ROUND, "NAIK", 2.0, 3.02, source="edge")
    assert led.update_bet(bet["id"], 1.54, 3.02)["untuk_dimenangkan"] == 3.02    # lembar dari Binance


def test_tracking_keeps_clear_rounds_through_quiet_night(tmp_path):
    eng, _ = _stock_engine(tmp_path)
    eng.anchors.clear()
    start, official, token = ROUND - 900 * 60, 100.0, 134.0
    for k in range(60):
        if k < 12:                                               # sesi bursa: gerak jelas, searah
            sign = 1 if k % 2 else -1
            official *= 1 + sign * 0.002
            token *= 1 + sign * 0.002
        else:                                                    # malam: hampir diam
            official *= 1 + 0.00001
            token *= 1 + 0.00001
        eng.anchors.append((start + 900 * k, official, token))
    t = eng.tracking()
    assert t["clear"] == 11 and t["agree"] == 11 and eng.tracking_ok()



# ---------------------------------------------------------------------------------- mode Seimbang
def test_balanced_mode_uses_kelly_for_normal_bets(fake_api, edge_live):
    eng, clock = edge_live
    eng.ledger.update_settings(untung_min=2)
    eng.edge = replace(eng.edge, sure_start=0.9999, sure_full=1.0)   # belum "pasti", tapi selisih besar
    assert eng.edge.sure_only is False                           # bawaan: Seimbang
    eng._edge_scan(checks=[])                                    # app 90¢ vs model ~99%
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert len(fake_api.orders) == 1 and bet["jumlah"] > 2.0
    assert bet["untuk_dimenangkan"] - bet["jumlah"] >= 2.0       # untung minimal $2


def test_balanced_mode_small_shot_still_needs_certainty(fake_api, edge_live):
    eng, _ = edge_live
    eng.ledger.update_settings(untung_min=2)
    eng.edge = replace(eng.edge, sure_start=0.9999, sure_full=1.0)
    fake_api.price = 0.985                                       # selisih kecil: tembakan kecil
    eng._edge_scan(checks=[])                                    # $2 tidak bisa untung $2 -> lewati
    assert fake_api.orders == [] and eng.edge_misses.get("untung") == 1


def test_record_limited_asset_keeps_trading_at_minimum(fake_api, edge_live):
    eng, clock = edge_live
    led = eng.ledger
    led.update_settings(untung_min=2)
    for k in range(2):                                           # 2 kalah kecil: rekor BTC buruk
        start = ROUND - 3600 + k * 300
        led.add_bet(start, "NAIK", 3, 4, now=clock.t - 4000, source="edge")
        led.settle_round(start, 100.0, 99.0)
    led.last_loss = 0.0
    assert "rekor BTC" in eng.record_limit()
    fake_api.price = 0.90                                        # $2 di 90¢ untung $0,22 < $0,40
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.edge_misses.get("untung") == 1
    eng.current.edge_done = False
    fake_api.price = 0.80                                        # $2 di 80¢ untung $0,50 >= $0,40
    eng._edge_scan(checks=[])
    bet = led.summary(420, now=clock.t)["recent"][0]
    assert len(fake_api.orders) == 1 and bet["jumlah"] == 2.0


# ---------------------------------------------------------------------------------- target harian
def test_daily_target_stops_live_buying(fake_api, edge_live):
    eng, clock = edge_live
    led = eng.ledger
    assert led.settings.target_harian == 50.0                    # bawaan $50
    start = ROUND - 600
    led.add_bet(start, "NAIK", 20, 75, now=clock.t - 60, source="edge")   # menang +$55 hari ini
    led.settle_round(start, 100.0, 101.0)
    assert led.target_hit(eng.zone_offset_minutes, now=clock.t)
    eng._edge_scan(checks=[])                                    # app 90¢ vs model ~99%
    assert fake_api.orders == [] and "target harian $50.00 tercapai" in eng.edge_status["reason"]
    acc = eng.account()
    assert acc["target_hit"] and acc["target_stop"] is True
    eng.edge = replace(eng.edge, target_continue=True)           # BOT_TARGET_LANJUT=ya
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and eng.account()["target_stop"] is False


def test_daily_target_off_or_not_reached_keeps_buying(fake_api, edge_live):
    eng, clock = edge_live
    led = eng.ledger
    start = ROUND - 600
    led.add_bet(start, "NAIK", 20, 45, now=clock.t - 60, source="edge")   # +$25: belum tercapai
    led.settle_round(start, 100.0, 101.0)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    led.update_settings(target_harian=20)
    assert led.target_hit(eng.zone_offset_minutes, now=clock.t)
    led.update_settings(target_harian=0)                         # 0 = mati
    assert not led.target_hit(eng.zone_offset_minutes, now=clock.t)


def test_ledger_target_summary_and_days(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    day = 86400 * 20000                                          # 00:00 UTC
    now = day + 12 * 3600
    for k, (when, final) in enumerate(((day - 3600, 101.0), (day + 3600, 99.0), (day + 7200, 101.0))):
        start = int(when // 300 * 300) + k
        led.add_bet(start, "NAIK", 10, 30, now=when)
        led.settle_round(start, 100.0, final)
    led.add_bet(day + 9000, "NAIK", 5, 6, now=day + 9000)     # masih terbuka
    s = led.summary(0, now=now)
    assert s["pnl_today"] == 10.0 and s["target_today"] == 50.0 and not s["target_hit"]
    assert s["day_start"] == day
    assert [(d["day_start"], d["bets"], d["wins"], d["losses"], d["pnl"]) for d in s["by_day"]] == [
        (day, 2, 1, 1, 10.0), (day - 86400, 1, 1, 0, 20.0)]
    led.update_settings(target_harian=10)
    assert led.summary(0, now=now)["target_hit"]
    with pytest.raises(ValueError, match="target harian"):
        led.update_settings(target_harian=-1)
    assert Ledger(str(tmp_path)).settings.target_harian == 10.0    # tersimpan


def test_telegram_result_shows_daily_target():
    from btc5m_bot.telegram import Telegram

    tg = Telegram("t", "c")
    bet = {"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "jumlah": 10.0,
           "untuk_dimenangkan": 14.0, "pnl": 4.0, "aset": "BTC", "durasi": 300, "waktu": ROUND + 10}
    base = {"balance": 150.0, "wins": 5, "losses": 1, "target_today": 50.0, "day_start": ROUND - 3600}
    text = tg.fmt_result(bet, {**base, "pnl_today": 30.0, "target_hit": False})
    assert "Target hari ini $50.00 · kurang $20.00" in text
    text = tg.fmt_result(bet, {**base, "pnl_today": 52.0, "target_hit": True})
    assert "Target harian $50.00 tercapai!" in text and "berhenti membeli sampai besok" in text
    text = tg.fmt_result(bet, {**base, "pnl_today": 60.0, "target_hit": True})   # sudah tercapai tadi
    assert "Target" not in text
    text = tg.fmt_result(bet, {**base, "pnl_today": 30.0, "wins": 190, "losses": 77, "draws": 5})
    assert "📊 190 menang / 77 kalah, termasuk 5 seri (71%)" in text      # seri sudah dihitung di dalam yang kalah
    text = tg.fmt_result(bet, {**base, "pnl_today": 52.0, "target_hit": True}, target_stop=False)
    assert "Bot tetap jalan." in text


def test_status_shows_target_and_days():
    from btc5m_bot.status import format_status

    day = 86400 * 20000
    data = {"zone_offset_minutes": 0, "account": {
        "settings": {"taruhan_min": 2, "taruhan_maks": 20, "batas_rugi_harian": 40, "target_harian": 50},
        "pnl_today": 12.5, "target_hit": False, "by_day": [
            {"day_start": day, "bets": 4, "wins": 3, "losses": 1, "pnl": 12.5, "staked": 40.0},
            {"day_start": day - 86400, "bets": 9, "wins": 9, "losses": 0, "pnl": 55.0, "staked": 120.0}]}}
    text = format_status(data, now=day + 3600)
    assert "🎯 Target harian $50.00: hari ini +$12.50, kurang $37.50" in text
    assert "Per hari (uang asli, 7 hari terakhir):" in text
    assert "+$55.00  ROI +45.8% 🎯" in text and "+$12.50  ROI +31.2%" in text


def test_ledger_remembers_first_real_money_bet(tmp_path):
    import json

    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    assert led.live_since() is None and led.summary(0, now=ROUND)["live_for"] is None
    # Order pertama gagal -> catatan dihapus: tidak boleh jadi awal uptime.
    failed = led.add_bet(ROUND, "NAIK", 5, 9, now=ROUND - 100)
    assert led.live_since() == ROUND - 100          # sementara terbuka: ikut dihitung
    led.delete_bet(failed["id"])
    assert led.live_since() is None and not (tmp_path / "mulai.json").exists()
    bet = led.add_bet(ROUND, "NAIK", 5, 9, now=ROUND + 10)
    led.settle_round(ROUND, 100.0, 101.0)
    s = led.summary(0, now=ROUND + 3 * 86400 + 3600)
    assert s["live_since"] == ROUND + 10 and s["live_for"] == 3 * 86400 + 3600 - 10
    assert json.loads((tmp_path / "mulai.json").read_text())["taruhan_pertama"] == ROUND + 10
    led.delete_bet(bet["id"])                        # dihapus belakangan: awal tetap
    assert Ledger(str(tmp_path)).live_since() == ROUND + 10


def test_ledger_first_bet_migrates_from_old_data(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    for k, when in enumerate((ROUND + 600, ROUND + 60)):
        led.add_bet(ROUND + k * 300, "TURUN", 5, 9, now=when)
        led.settle_round(ROUND + k * 300, 100.0, 99.0)
    (tmp_path / "mulai.json").unlink()               # data sebelum fitur ini
    assert Ledger(str(tmp_path)).live_since() == ROUND + 60
    assert (tmp_path / "mulai.json").exists()


def test_fmt_uptime_and_messages():
    from btc5m_bot.ledger import fmt_uptime
    from btc5m_bot.status import format_status
    from btc5m_bot.telegram import Telegram

    assert fmt_uptime(None) == "–"
    assert fmt_uptime(42) == "0 menit 42 detik"
    assert fmt_uptime(3 * 60 + 5) == "3 menit"
    assert fmt_uptime(2 * 3600 + 7 * 60) == "2 jam 7 menit"
    assert fmt_uptime(5 * 86400 + 3 * 3600 + 12 * 60 + 8) == "5 hari 3 jam 12 menit"
    assert fmt_uptime(86400 + 9, with_seconds=True) == "1 hari 0 jam 0 menit 9 detik"

    tg = Telegram("t", "c")
    bet = {"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "jumlah": 10.0,
           "untuk_dimenangkan": 14.0, "pnl": 4.0, "aset": "BTC", "durasi": 300, "waktu": ROUND + 10}
    acc = {"balance": 150.0, "wins": 5, "losses": 1, "pnl_today": 4.0, "live_since": ROUND - 90000,
           "live_for": 90000.0}
    assert "⏱ Uang asli berjalan <b>1 hari 1 jam 0 menit</b>" in tg.fmt_result(bet, acc)
    assert "Uang asli berjalan" not in tg.fmt_result(bet, {**acc, "live_since": None, "live_for": None})
    start = tg.fmt_start("nyata", "Edge scan", "0x1", 150.0, summary=acc, today_bets=[])
    assert "Uang asli berjalan <b>1 hari 1 jam 0 menit</b>" in start

    day = 86400 * 20000
    text = format_status({"zone_offset_minutes": 420, "account": {"settings": {}, "live_since": day}},
                         now=day + 2 * 86400 + 5 * 3600 + 61)
    assert "⏱ Uang asli berjalan: 2 hari 5 jam 1 menit (sejak 04-10-2024 07:00)" in text
    assert "belum ada taruhan uang asli" in format_status({"account": {"settings": {}}}, now=day)


def test_market_report_card_limits_unproven_and_losing_markets(fake_api, edge_live):
    eng, clock = edge_live
    eng.edge = replace(eng.edge, proof_bets=5, market_window=10)
    led = eng.ledger
    assert eng.record_limit().startswith("masa uji BTC: baru 0/5 taruhan uang asli")

    def bet(k, amount, payout, final, duration=300):
        start = ROUND - 7200 + k * 300
        led.add_bet(start, "NAIK", amount, payout, now=clock.t - 8000 + k, source="edge", duration=duration)
        led.settle_round(start, 100.0, final, duration=duration)

    for k in range(5):                                           # 5 menang kecil: aset terbukti
        bet(k, 20, 21, 101.0)
    assert eng.record_limit() == ""
    bet(5, 20, 25, 99.0)                                         # 1 kalah $20: market rugi -$15
    led.last_loss, led.last_loss_asset = 0.0, {}
    assert led.market_record("BTC", 300, 10) == (6, -15.0)
    assert led.market_record("BTC", 900, 10) == (0, 0.0)         # market lain aset sama tidak ikut
    assert eng.record_limit().startswith("rapor BTC 5m: rugi $15.00 di 6 ronde terakhir")
    assert "rapor BTC 5m" in eng.mode_note()
    eng.edge = replace(eng.edge, market_window=0)                # dimatikan
    assert eng.record_limit() == ""
    eng.edge = replace(eng.edge, market_window=10)
    eng._edge_scan(checks=[])                                    # app 90¢ vs model ~99%: normalnya besar
    assert len(fake_api.orders) == 1 and led.summary(420, now=clock.t)["recent"][0]["jumlah"] == 2.0
    for k in range(6, 9):                                        # untung lagi -> normal kembali
        bet(k, 20, 26, 101.0)
    assert led.market_record("BTC", 300, 10)[1] > 0 and eng.record_limit() == ""


def test_stakes_follow_balance_when_enabled(tmp_path):
    from btc5m_bot.ledger import AccountSettings, Ledger

    s = AccountSettings(taruhan_min=2, taruhan_maks=20, batas_rugi_harian=20)
    assert s.scaled(500) is s and s.growth(500) is None             # mati: tidak berubah
    s = AccountSettings(taruhan_min=2, taruhan_maks=20, batas_rugi_harian=20, ikut_saldo=300)
    up, down = s.scaled(600), s.scaled(150)
    assert (up.taruhan_maks, up.batas_rugi_harian) == (40.0, 40.0)
    assert (down.taruhan_maks, down.batas_rugi_harian) == (10.0, 10.0)
    assert (down.taruhan_min, down.target_harian) == (2.0, s.target_harian)
    assert s.scaled(10_000).taruhan_maks == 200.0                   # paling besar 10x
    broke = s.scaled(0)
    assert broke.taruhan_maks == 2.0 and broke.batas_rugi_harian == 0.01   # batas tidak jadi "tanpa batas"
    with pytest.raises(ValueError, match="ikut saldo"):
        AccountSettings(ikut_saldo=-1).validate()

    led = Ledger(str(tmp_path))
    led.update_settings(modal_awal=100, taruhan_min=2, taruhan_maks=20, batas_rugi_harian=20, ikut_saldo=50)
    led.add_bet(ROUND, "NAIK", 10, 12, now=ROUND + 5)
    led.settle_round(ROUND, 100.0, 99.0)                             # rugi $10: saldo $90 -> x1.8
    acc = led.summary(0, now=ROUND + 60)
    assert acc["effective"] == {"taruhan_maks": 36.0, "batas_rugi_harian": 36.0, "faktor": 1.8}
    assert acc["loss_room_today"] == 26.0 and not acc["stop_today"]
    assert acc["settings"]["taruhan_maks"] == 20.0                   # pengaturan asli tetap
    assert Ledger(str(tmp_path)).settings.ikut_saldo == 50.0         # tersimpan


def test_edge_stake_shrinks_with_balance(fake_api, edge_live):
    from btc5m_bot.status import format_status

    eng, clock = edge_live
    eng.ledger.update_settings(modal_awal=100, taruhan_maks=40, batas_rugi_harian=40, ikut_saldo=400)
    acc = eng.account()
    assert acc["effective"]["taruhan_maks"] == 10.0                  # saldo $100 / dasar $400 = x0.25
    eng._edge_scan(checks=[])                                        # app 90¢ vs model ~99%: Kelly ~$22
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert len(fake_api.orders) == 1 and 2.0 < bet["jumlah"] <= 10.0
    text = format_status({"account": acc}, now=clock.t)
    assert "📈 Taruhan ikut saldo ×0.25 (dasar $400.00): taruhan maks sekarang $10.00, batas rugi harian $10.00" in text



# ---------------------------------------------------------------------------------- order bertahap
def _filled(eng):
    """Status order tiruan: TERISI dengan jumlah sesuai yang dikirim."""
    eng.trader.order_status = lambda oid: {"state": "TERISI", "usdt": None, "shares": None,
                                           "raw_status": "FILLED", "seconds": 2.7, "detail": ""}


def test_staged_order_sends_pieces_after_fills(fake_api, edge_live):
    eng, clock = edge_live
    eng.edge = replace(eng.edge, order_chunk=8.0)
    _filled(eng)
    checks = []
    eng._edge_scan(checks=checks)                                # app 90¢ vs model ~99%: Kelly ~$20+
    rs = eng.current
    plan = rs.plan_total
    assert plan > 10 and len(fake_api.orders) == 1 and checks[0][4]["stake"] == 8.0
    assert "order bertahap $8.00 dari" in eng.edge_status.get("reason", "") or rs.edge_done
    sent = [8.0]
    for _ in range(5):                                           # terisi -> potongan berikutnya
        while checks:
            eng._check_order(checks[0], checks)
        before = len(fake_api.orders)
        eng._edge_scan(checks=checks)
        if len(fake_api.orders) == before:
            break
        sent.append(float(checks[0][4]["stake"]))
    assert sum(sent) == pytest.approx(plan, abs=0.02) and len(sent) >= 2
    assert max(sent) < 10.0                                      # potongan kecil (sisa < $2 digabung)
    assert rs.plan_filled == pytest.approx(plan, abs=0.02)
    bets = eng.ledger.bets_ending_at(rs.end)
    assert len(bets) == len(sent) and {b["sisi"] for b in bets} == {rs.plan_side}
    eng._edge_scan(checks=checks)                                # rencana selesai: tidak menembak lagi
    assert len(fake_api.orders) == len(sent)


def test_staged_order_keeps_min_profit_per_piece(fake_api, edge_live):
    eng, clock = edge_live
    eng.edge = replace(eng.edge, order_chunk=8.0)
    eng.ledger.update_settings(untung_min=2)
    eng._edge_scan(checks=[])                                    # harga 90¢: $8 hanya untung ±$0,85
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["untuk_dimenangkan"] - bet["jumlah"] >= 2.0       # potongan dinaikkan / digabung


def test_staged_order_off_and_other_market_still_blocked(fake_api, edge_live):
    eng, clock = edge_live
    _filled(eng)
    eng.edge = replace(eng.edge, order_chunk=8.0, min_free=False)    # taruhan $2 bebas diuji terpisah
    end = eng.current.end
    # BTC 15m yang selesai bersamaan sudah punya taruhan: market ini tetap ditolak (harga akhir sama)
    other = eng.ledger.add_bet(end - 900, "NAIK", 10, 12, now=clock.t, source="edge", duration=900)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "sudah punya taruhan" in eng.edge_status["reason"]
    eng.ledger.delete_bet(other["id"])
    eng.edge = replace(eng.edge, order_chunk=0)                  # dimatikan: satu order penuh
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and checks[0][4]["stake"] > 10 and eng.current.plan_total == 0


# ------------------------------------------------------------------ taruhan $2 bebas
def test_free_min_bet_when_correlation_limit_blocks(fake_api, edge_live):
    eng, clock = edge_live
    end = eng.current.end
    # BTC 15m yang selesai bersamaan sudah punya taruhan besar: dulu dilewati, sekarang tetap beli $2
    eng.ledger.add_bet(end - 900, "NAIK", 10, 12, now=clock.t, source="edge", duration=900)
    events, checks = [], []
    eng.add_listener(events.append)
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and checks[0][4]["stake"] == 2.0
    assert eng.ledger.bets_ending_at(end)[-1]["jumlah"] == 2.0 and eng.current.edge_done
    auto = [e["message"] for e in events if e["type"] == "auto"]
    assert "BTC 15m" in auto[0] and "taruhan $2 bebas: hanya taruhan minimal" in auto[0]
    eng._edge_scan(checks=checks)                                # satu market tetap satu taruhan per ronde
    assert len(fake_api.orders) == 1


def test_free_min_bet_when_asset_limit_full(fake_api, edge_live):
    eng, clock = edge_live
    end = eng.current.end
    for asset in ("ETH", "BNB"):                                 # batas aset per waktu selesai penuh
        eng.ledger.add_bet(end - 300, "NAIK", 10, 12, now=clock.t, source="edge", asset=asset)
    eng.edge.max_bets_per_round = 2
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and checks[0][4]["stake"] == 2.0


def test_min_bets_do_not_use_up_slots(fake_api, edge_live):
    eng, clock = edge_live
    end = eng.current.end
    # taruhan $2 (mis. masa uji saham/BNB) tidak memakai jatah: BTC tetap boleh taruhan besar
    for asset in ("ETH", "BNB", "NVDA"):
        eng.ledger.add_bet(end - 300, "NAIK", 2, 2.4, now=clock.t, source="edge", asset=asset)
    eng.ledger.add_bet(end - 900, "NAIK", 2, 2.4, now=clock.t, source="edge", duration=900)
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and checks[0][4]["stake"] > 10


def test_own_market_opposite_side_still_blocked(fake_api, edge_live):
    eng, clock = edge_live
    eng.edge = replace(eng.edge, hedge_enabled=False)            # balik arah diuji terpisah
    eng.ledger.add_bet(eng.current.start, "TURUN", 2, 4, now=clock.t, source="edge")
    eng._edge_scan(checks=[])                                    # market ini sendiri, sisi lain: tidak dibeli
    assert fake_api.orders == [] and "sisi lain" in eng.edge_status["reason"]


def test_free_min_bets_ignore_open_positions_in_loss_limit(fake_api, edge_live):
    eng, clock = edge_live
    eng.ledger.update_settings(batas_rugi_harian=20)
    # taruhan $20 yang masih terbuka (waktu selesai lain) menghabiskan sisa batas rugi taruhan besar
    eng.ledger.add_bet(eng.current.end + 300 - 3600, "NAIK", 20, 24, now=clock.t, source="edge",
                       asset="ETH", duration=3600)
    acc = eng.ledger.summary(420, now=clock.t)
    assert acc["loss_room_today"] == 0 and acc["loss_room_big"] == 0 and acc["loss_room_min"] == 20
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and checks[0][4]["stake"] == 2.0
    acc = eng.ledger.summary(420, now=clock.t)
    # taruhan $2 yang terbuka tidak mengurangi ruang taruhan besar
    assert acc["open_min_count"] == 1 and acc["loss_room_big"] == 0 and acc["loss_room_today"] == 0


def test_free_min_bets_stop_after_real_daily_loss(fake_api, edge_live):
    eng, clock = edge_live
    eng.ledger.update_settings(batas_rugi_harian=20)
    old = eng.ledger.add_bet(eng.current.start - 600, "NAIK", 20, 24, now=clock.t, source="edge", asset="ETH")
    eng.ledger.settle_round(old["ronde_mulai_epoch"], 100.0, 99.0, asset="ETH")   # rugi $20 hari ini
    eng.ledger.last_loss = 0.0                                   # tanpa jeda 30 menit
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "batas rugi harian" in eng.edge_status["reason"]


def test_free_min_open_cap(fake_api, edge_live):
    eng, clock = edge_live
    end = eng.current.end
    eng.ledger.add_bet(end - 900, "NAIK", 10, 12, now=clock.t, source="edge", duration=900)
    eng.ledger.add_bet(end - 300, "NAIK", 2, 2.4, now=clock.t, source="edge", asset="ETH")
    eng.edge = replace(eng.edge, min_open_max=1)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "BOT_MAKS_MIN_TERBUKA" in eng.edge_status["reason"]


def test_min_loss_pauses_only_that_market(fake_api, edge_live):
    eng, _ = edge_live
    eng.ledger.last_loss_market[("BTC", 900)] = time.time()      # BTC 15m kalah $2: BTC 5m tetap jalan
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    eng.current.edge_done = False
    eng.ledger.last_loss_market[("BTC", 300)] = time.time()
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and "jeda BTC 5m setelah kalah taruhan $2" in eng.edge_status["reason"]


def test_min_loss_pauses_asset_when_free_off(fake_api, edge_live):
    eng, _ = edge_live
    eng.edge = replace(eng.edge, min_free=False)
    eng.ledger.last_loss_market[("BTC", 900)] = time.time()
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "jeda BTC setelah kalah taruhan kecil" in eng.edge_status["reason"]


def test_free_min_env(monkeypatch):
    from btc5m_bot.edge import EdgeSettings

    assert EdgeSettings.from_env().min_free and EdgeSettings.from_env().min_open_max == 0
    monkeypatch.setenv("BOT_MIN_BEBAS", "tidak")
    monkeypatch.setenv("BOT_MAKS_MIN_TERBUKA", "6")
    s = EdgeSettings.from_env()
    assert not s.min_free and s.min_open_max == 6


def test_status_shows_free_min_bets():
    from btc5m_bot.status import format_status

    data = {"assets": [], "edge": {"settings": {"min_free": True, "min_open_max": 0, "max_bets_per_round": 2,
                                                "hedge_enabled": True, "hedge_min_stress": 0.9,
                                                "hedge_max_ratio": 1.0}},
            "account": {"settings": {"taruhan_min": 2, "taruhan_maks": 20, "batas_rugi_harian": 20},
                        "loss_room_today": 2.0, "loss_room_big": 4.0, "loss_room_min": 20.0,
                        "open_min_count": 3, "open_min_amount": 6.0}}
    out = format_status(data, now=ROUND)
    assert "sisa $4.00 untuk taruhan besar" in out and "maks 2 taruhan besar per waktu selesai" in out
    assert "Taruhan $2 bebas" in out and "terbuka sekarang 3 ($6.00)" in out
    assert "🔄 Balik arah: aktif" in out and "uji stres ≥ 90%" in out and "maks 1× posisi terbuka" in out


def test_no_repeat_min_bets_after_skipped_staged_order(fake_api, edge_live):
    """Kejadian VPS 10-12 19:15: order bertahap pertama DILEWATI (rencana tertinggal), lalu taruhan $2
    cadangan yang terisi dianggap potongan rencana -> BTC 15m membeli $2 enam kali di ronde yang sama."""
    eng, clock = edge_live
    eng.edge = replace(eng.edge, order_chunk=8.0)
    eng.ledger.update_settings(batas_rugi_harian=20)
    _filled(eng)
    real = eng.trader.execute
    eng.trader.execute = lambda *a, **k: {"status": "DILEWATI", "reason": "harga app bergerak di atas batas"}
    checks = []
    eng._edge_scan(checks=checks)                                # rencana besar dibuat, order dilewati
    eng.trader.execute = real
    # market lain membuka taruhan besar: sisa batas rugi taruhan besar habis -> hanya $2
    eng.ledger.add_bet(eng.current.end + 300 - 3600, "NAIK", 19, 23, now=clock.t, source="edge",
                       asset="ETH", duration=3600)
    for _ in range(8):
        eng._edge_scan(checks=checks)
        while checks:
            eng._check_order(checks[0], checks)
    own = [b for b in eng.ledger.bets_ending_at(eng.current.end) if b["aset"] == "BTC"]
    assert len(fake_api.orders) == 1 and len(own) == 1 and own[0]["jumlah"] == 2.0


def test_record_counts_market_rounds_not_orders(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    for i in range(6):                                           # 6 order di satu ronde BTC 15m: kalah
        led.add_bet(ROUND, "NAIK", 2, 2.7, now=ROUND + i, source="edge", duration=900)
    led.settle_round(ROUND, 100.0, 99.0)
    for k in range(1, 4):                                        # 3 ronde BTC 5m menang
        led.add_bet(ROUND + 300 * k, "NAIK", 10, 12, now=ROUND + 300 * k, source="edge")
        led.settle_round(ROUND + 300 * k, 100.0, 101.0)
    assert led.recent_record("BTC", 10) == (4, 1)                # dulu: (9, 6)
    assert led.market_record("BTC", 900, 10) == (1, -12.0)
    assert led.market_record("BTC", 300, 2) == (2, 4.0)


# ------------------------------------------------------------------ balik arah (lindung nilai)
def _held_down(eng, clock, amount=10.0):
    """Posisi TURUN terbuka di market & ronde ini; harga lalu naik -> model kini yakin NAIK."""
    return eng.ledger.add_bet(eng.current.start, "TURUN", amount, amount * 1.3, now=clock.t, source="edge")


def test_hedge_buys_other_side_when_price_reverses(fake_api, edge_live):
    eng, clock = edge_live
    eng.ledger.update_settings(batas_rugi_harian=10)             # sisa batas rugi 0: balik arah tetap boleh
    _held_down(eng, clock, 10.0)
    eng.ledger.last_loss = time.time()                           # jeda setelah kalah tidak menahan balik arah
    events, checks = [], []
    eng.add_listener(events.append)
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and eng.edge_status["tier"] == "balik"
    hedge = [b for b in eng.ledger.bets_ending_at(eng.current.end) if b["sisi"] == "NAIK"]
    assert hedge[0]["sumber"] == "edge-balik" and 2.0 <= hedge[0]["jumlah"] <= 10.0
    assert checks[0][4]["tier"] == "balik" and checks[0][4]["plan"] is False
    assert any("BALIK ARAH BTC 5m NAIK" in e["message"] for e in events if e["type"] == "auto")
    assert eng.current.hedge_done and eng.current.edge_done
    _filled(eng)
    while checks:
        eng._check_order(checks[0], checks)
    eng._edge_scan(checks=checks)                                # sekali per market per ronde
    assert len(fake_api.orders) == 1


def test_hedge_needs_certainty_and_cheap_price(fake_api, edge_live):
    eng, clock = edge_live
    _held_down(eng, clock)
    eng.edge = replace(eng.edge, hedge_min_stress=0.9999)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "balik arah ke NAIK belum: uji stres" in eng.edge_status["reason"]
    eng.edge = replace(eng.edge, hedge_min_stress=0.90)
    fake_api.price = 0.999                                       # sisi NAIK di app sudah mahal: tidak dibeli
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "balik arah ke NAIK belum" in eng.edge_status["reason"]


def test_hedge_waits_for_pending_order_and_can_be_disabled(fake_api, edge_live):
    eng, clock = edge_live
    bet = _held_down(eng, clock)
    pending = [[bet["id"], "o-1", time.time() + 90, time.time(), {"start": eng.current.start}]]
    eng._edge_scan(checks=pending)                               # order TURUN belum jelas: tunggu
    assert fake_api.orders == []
    eng.edge = replace(eng.edge, hedge_enabled=False)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "sisi lain" in eng.edge_status["reason"]


def test_hedge_size_capped_by_held_position(fake_api, edge_live):
    eng, clock = edge_live
    _held_down(eng, clock, 3.0)                                  # Kelly ingin >$20, posisi hanya $3
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and checks[0][4]["stake"] <= 3.0


def test_hedged_round_counts_by_net_result(tmp_path):
    from btc5m_bot.ledger import Ledger

    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 10, 12, now=ROUND, source="edge")
    led.add_bet(ROUND, "TURUN", 10, 40, now=ROUND + 1, source="edge-balik")
    led.settle_round(ROUND, 100.0, 99.0)                         # TURUN menang: -10 + 30 = +20
    assert led.recent_record("BTC", 10) == (1, 0) and led.market_record("BTC", 300, 10) == (1, 20.0)


def test_telegram_hedge_label():
    from btc5m_bot.telegram import Telegram

    text = Telegram("1:x", "2", 420).fmt_buy("NAIK", ROUND, ROUND + 300, 5, 6, kind="balik")
    assert "🔄 <b>BALIK ARAH</b>" in text


def test_hedge_env(monkeypatch):
    from btc5m_bot.edge import EdgeSettings

    s = EdgeSettings.from_env()
    assert s.hedge_enabled and s.hedge_min_stress == 0.90 and s.hedge_max_ratio == 1.0
    monkeypatch.setenv("BOT_BALIK_ARAH", "tidak")
    monkeypatch.setenv("BOT_BALIK_MIN_PASTI", "0.95")
    s = EdgeSettings.from_env()
    assert not s.hedge_enabled and s.hedge_min_stress == 0.95
