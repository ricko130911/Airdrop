import base64
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from btc5m_bot.engine import min_payout_for
from btc5m_bot.ledger import AccountSettings, Ledger, suggest_stake
from btc5m_bot.web import Dashboard

from test_engine_web import ROUND, make_engine, run_until, wiggle

S = AccountSettings(modal_awal=100, taruhan_min=20, taruhan_maks=40, batas_rugi_harian=40)


def test_suggest_stake_tiers_and_limits():
    assert suggest_stake(1.2, S, balance=100, loss_room=40) == 20
    assert suggest_stake(2.0, S, balance=100, loss_room=40) == 30
    assert suggest_stake(3.0, S, balance=100, loss_room=40) == 40
    assert suggest_stake(None, S, balance=100, loss_room=40) == 20
    # tidak melebihi sisa batas rugi harian atau saldo
    assert suggest_stake(3.0, S, balance=100, loss_room=25) == 25
    assert suggest_stake(3.0, S, balance=15, loss_room=40) == 15
    assert suggest_stake(3.0, S, balance=100, loss_room=0) == 0


def test_min_payout_matches_max_price():
    assert min_payout_for(20, 0.989) == pytest.approx(20.23)
    assert 20 / min_payout_for(20, 0.989) <= 0.989
    assert min_payout_for(0, 0.98) == 0


def test_ledger_pnl_and_persistence(tmp_path):
    led = Ledger(str(tmp_path))
    led.update_settings(modal_awal=100, taruhan_min=20, taruhan_maks=40, batas_rugi_harian=40)
    led.add_bet(ROUND, "TURUN", 20, 20.41, now=ROUND + 280)
    led.add_bet(ROUND + 300, "NAIK", 40, 40.80, now=ROUND + 580)
    with pytest.raises(ValueError):
        led.add_bet(ROUND, "TURUN", 20, 19, now=ROUND)      # menang < jumlah
    with pytest.raises(ValueError):
        led.add_bet(ROUND, "ATAS", 20, 21, now=ROUND)       # sisi salah
    won = led.settle_round(ROUND, strike=60000.0, final=59990.0)
    assert won[0]["status"] == "MENANG" and won[0]["pnl"] == pytest.approx(0.41)
    lost = led.settle_round(ROUND + 300, strike=59990.0, final=59989.0)
    assert lost[0]["status"] == "KALAH" and lost[0]["pnl"] == -40
    summ = led.summary(zone_offset_minutes=420, now=ROUND + 600)
    assert summ["balance"] == pytest.approx(100 + 0.41 - 40)
    assert summ["pnl_today"] == pytest.approx(-39.59)
    assert summ["wins"] == 1 and summ["losses"] == 1
    assert summ["loss_room_today"] == pytest.approx(0.41)
    assert summ["stop_today"] is False
    # restart: data dimuat ulang dari file
    led2 = Ledger(str(tmp_path))
    assert led2.settings.taruhan_maks == 40
    assert led2.summary(420, now=ROUND + 600)["balance"] == pytest.approx(60.41)
    assert led2.delete_bet(1) and not led2.delete_bet(99)
    assert Ledger(str(tmp_path)).summary(420, now=ROUND + 600)["balance"] == pytest.approx(60.0)


def test_final_equal_to_target_pays_half_to_both_sides(tmp_path):
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 5.0, 6.9, now=ROUND + 200, asset="BNB")
    led.add_bet(ROUND, "TURUN", 5.0, 12.0, now=ROUND + 200, asset="BNB")
    done = led.settle_round(ROUND, strike=467.3, final=467.3)
    assert [(b["status"], b["pnl"]) for b in done] == [("SERI", -1.55), ("SERI", 1.0)]
    assert led.summary(420, now=ROUND + 600)["draws"] == 2 and led.last_loss == 0.0 and led.last_loss_asset == {}
    assert led.apply_official(1, 0.5) is None                 # hasil resmi sama: tidak ada koreksi
    assert led.apply_official(2, 0.0)["bet"]["pnl"] == -5.0   # hasil resmi beda: tetap dikoreksi


def test_ledger_stop_today(tmp_path):
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 40, 40.8, now=ROUND + 10)
    led.settle_round(ROUND, strike=60000, final=59000)
    assert led.summary(420, now=ROUND + 400)["stop_today"] is True
    with pytest.raises(ValueError):
        led.update_settings(taruhan_min=50, taruhan_maks=40)


def test_engine_signal_carries_stake_and_settles_bet(tmp_path):
    strike = 60055.86

    def path(t):
        return strike + wiggle(t) if t < ROUND else strike - min(200.0, t - ROUND) + wiggle(t) * 0.2

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    events = []
    eng.add_listener(events.append)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 290)
    sig = [e for e in events if e["type"] == "signal"][0]
    assert sig["stake"] in (20, 30, 40)
    assert sig["min_payout"] >= sig["stake"]
    bet = eng.add_bet(sig["stake"], round(sig["stake"] / 0.98, 2))   # sisi otomatis dari sinyal
    assert bet["sisi"] == "TURUN" and bet["status"] == "TERBUKA"
    run_until(eng, clock, ROUND + 304)
    acc = eng.account(with_recent=True)
    assert acc["recent"][0]["status"] == "MENANG"
    assert acc["pnl_total"] == pytest.approx(round(sig["stake"] / 0.98, 2) - sig["stake"])
    with pytest.raises(ValueError):
        eng.add_bet(20, 21, side="NAIK", round_start=ROUND - 3000)    # ronde terlalu lama


def test_bet_on_previous_round_settles_immediately(tmp_path):
    def path(t):
        return 60000 + wiggle(t) if t < ROUND else 60000 - min(150.0, t - ROUND)

    eng, clock = make_engine(path, ROUND - 10, tmp_path)
    eng.bootstrap()
    run_until(eng, clock, ROUND + 310)      # ronde ROUND sudah selesai, sekarang ronde berikutnya
    bet = eng.add_bet(20, 20.4, side="TURUN", round_start=ROUND)
    assert bet["status"] == "TERBUKA"
    assert eng.account(with_recent=True)["recent"][0]["status"] == "MENANG"


def test_open_bet_settled_after_restart(tmp_path):
    def path(t):
        return 60000 + wiggle(t) if t < ROUND else 60000 + min(150.0, t - ROUND)

    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 20, 20.4, now=ROUND + 280)
    eng, clock = make_engine(path, ROUND + 900, tmp_path)   # bot baru hidup lagi 10 menit kemudian
    eng.bootstrap()
    recent = eng.account(with_recent=True)["recent"]
    assert recent[0]["status"] == "MENANG"


# ------------------------------------------------------------------ web
def _post(url, data, pwd="rahasia"):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"admin:{pwd}".encode()).decode())
    req.add_header("Content-Type", "application/json")
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def test_web_bet_endpoints(tmp_path):
    eng, clock = make_engine(lambda t: 60000 + wiggle(t), ROUND + 5, tmp_path)
    eng.bootstrap()
    eng.step()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Dashboard(eng, "rahasia").make_handler())
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        res = _post(base + "/api/akun", {"modal_awal": 100, "taruhan_min": 20, "taruhan_maks": 40,
                                         "batas_rugi_harian": 40})
        assert res["account"]["settings"]["taruhan_maks"] == 40
        res = _post(base + "/api/bet", {"jumlah": 20, "untuk_dimenangkan": 20.41, "sisi": "NAIK"})
        assert res["bet"]["id"] == 1
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(base + "/api/bet", {"jumlah": 20, "untuk_dimenangkan": 10, "sisi": "NAIK"})
        assert exc.value.code == 400
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(base + "/api/bet", {"untuk_dimenangkan": 21})
        assert exc.value.code == 400
        assert _post(base + "/api/bet/delete", {"id": 1})["ok"] is True
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(base + "/api/bet", {"jumlah": 20, "untuk_dimenangkan": 21}, pwd="salah")
        assert exc.value.code == 401
    finally:
        server.shutdown()
