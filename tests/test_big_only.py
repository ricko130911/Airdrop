"""Uang asli hanya taruhan besar (BOT_HANYA_BESAR): market yang dibatasi -> taruhan uji di simulasi."""
from dataclasses import replace

import pytest

from btc5m_bot.edge import EdgeSettings
from btc5m_bot.ledger import TRIAL_PREFIX, Ledger, is_trial
from btc5m_bot.status import format_status

ROUND = 1796190300


def _settled(ledger: Ledger, n: int, source: str, win: bool = True, start: int = ROUND - 3000,
             t0: float = 1000.0, asset: str = "BTC", duration: int = 300) -> None:
    """``n`` taruhan selesai berurutan (ronde berbeda) di ``ledger``."""
    for i in range(n):
        s = start + i * duration
        ledger.add_bet(s, "NAIK", 10.0, 12.0, now=t0 + i, source=source, asset=asset, duration=duration)
        ledger.settle_round(s, 100.0, 101.0 if win else 99.0, asset=asset, duration=duration)


# ------------------------------------------------------------------ rekor gabungan asli + uji
def test_record_merges_trial_bets_by_time(tmp_path):
    real, sim = Ledger(None), Ledger(None)
    _settled(real, 2, "edge", win=False, t0=1000.0)                  # 2 kalah uang asli (lama)
    assert real.recent_record("BTC", 10) == (2, 2)
    _settled(sim, 3, "simulasi-edge", win=True, start=ROUND, t0=2000.0)   # simulasi biasa: tidak dihitung
    _settled(sim, 9, TRIAL_PREFIX + "edge", win=True, start=ROUND + 5000, t0=3000.0)
    trial = sim.trial_bets()
    assert len(trial) == 9 and all(is_trial(b) for b in trial)
    # 10 ronde terakhir gabungan: 1 kalah asli (paling lama) + 9 menang uji
    assert real.recent_record("BTC", 10, extra=trial) == (10, 1)
    count, pnl = real.market_record("BTC", 300, 10, extra=trial)
    assert count == 10 and pnl == pytest.approx(9 * 2.0 - 10.0)
    assert real.recent_record("ETH", 10, extra=trial) == (0, 0)


def test_env_big_only_default_on(monkeypatch):
    monkeypatch.delenv("BOT_HANYA_BESAR", raising=False)
    assert EdgeSettings.from_env().big_only is True
    monkeypatch.setenv("BOT_HANYA_BESAR", "tidak")
    assert EdgeSettings.from_env().big_only is False
    assert EdgeSettings().big_only is False                          # dataclass: perilaku lama


# ------------------------------------------------------------------ engine + API tiruan
def _engine(fake_api, tmp_path, big_only=True, untung_min=2.0, **kw):
    from test_autotrade import CaptureTelegram, _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.edge = EdgeSettings(live=True, big_only=big_only, **kw)
    # seperti akun di VPS: taruhan $2-$20, untung minimal $2
    eng.ledger.settings = replace(eng.ledger.settings, taruhan_min=2.0, taruhan_maks=20.0, untung_min=untung_min)
    eng.sim_ledger.settings = eng.ledger.settings
    eng.telegram = CaptureTelegram()
    return eng, clock


def test_limited_market_trades_trial_in_simulation(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    assert "masa uji BTC" in eng.record_limit() and "dicoba di simulasi" in eng.record_limit()
    events = []
    eng.add_listener(events.append)
    eng._edge_scan(checks=[])
    assert fake_api.orders == []                                     # tidak ada uang asli
    assert eng.ledger.summary(420, now=clock.t)["recent"] == []
    sim = eng.sim_ledger.summary(420, now=clock.t)["recent"]
    assert len(sim) == 1 and sim[0]["sumber"] == "uji-edge"
    assert sim[0]["jumlah"] > 10                                     # ukuran taruhan besar, bukan $2
    assert eng.telegram.msgs == []                                   # Telegram hanya uang asli
    autos = [e["message"] for e in events if e["type"] == "auto"]
    assert any("UJI EDGE" in m and "masa uji BTC" in m for m in autos)
    assert eng.edge_misses.get("uji") == 1 and eng.current.edge_done


def test_small_shot_goes_to_trial(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, untung_min=0.0, proof_bets=0, market_window=0, record_window=0,
                         min_edge=0.50)                              # selisih normal tidak lolos
    fake_api.price = 0.97                                            # hanya lolos syarat tembakan kecil
    eng._edge_scan(checks=[])
    assert fake_api.orders == []
    sim = eng.sim_ledger.summary(420, now=clock.t)["recent"]
    assert len(sim) == 1 and sim[0]["sumber"] == "uji-edge-kecil"
    assert eng.current.small_done


def test_market_returns_to_real_money_after_trials_prove_it(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    _settled(eng.sim_ledger, 5, TRIAL_PREFIX + "edge", win=True, start=ROUND - 3000, t0=clock.t - 3000)
    assert eng.record_limit() == ""                                  # masa uji lulus lewat taruhan uji
    checks = []
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and len(checks) == 1
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["sumber"] == "edge" and bet["jumlah"] > 2.5           # uang asli: taruhan besar


def test_big_only_off_keeps_minimal_real_bets(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, big_only=False)
    fake_api.price = 0.80                                            # $2 di 80¢ untung $0,50 (>= $0,40)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["jumlah"] <= 2.5 and "hanya taruhan minimal" in eng.record_limit()


def test_status_shows_big_only_line():
    data = {"edge": {"settings": {"big_only": True}},
            "assets": [{"asset": "BTC", "label": "BTC 5m", "trial": {"wins": 3, "losses": 1, "open": 1, "pnl": 4.5}},
                       {"asset": "ETH", "label": "ETH 5m", "trial": {"wins": 0, "losses": 0, "open": 0, "pnl": 0.0}}],
            "account": {}}
    text = format_status(data, now=ROUND)
    assert "💎 Uang asli hanya taruhan besar" in text and "uji 3/1 +$4.50 (1 terbuka)" in text


# ------------------------------------------------------------------ rekor hanya taruhan besar
def _settled_size(ledger: Ledger, n: int, source: str, amount: float, win: bool, start: int, t0: float,
                  asset: str = "BTC", duration: int = 300) -> None:
    for i in range(n):
        s = start + i * duration
        ledger.add_bet(s, "NAIK", amount, amount * 1.3, now=t0 + i, source=source, asset=asset,
                       duration=duration)
        ledger.settle_round(s, 100.0, 101.0 if win else 99.0, asset=asset, duration=duration)


def test_record_big_ignores_2_dollar_and_small_shots(tmp_path):
    led = Ledger(None)
    led.settings = replace(led.settings, taruhan_min=2.0, taruhan_maks=20.0)
    _settled_size(led, 3, "edge", 15.0, True, ROUND - 30000, 1000.0)          # 3 taruhan besar menang
    _settled_size(led, 4, "edge", 2.0, False, ROUND - 20000, 2000.0)          # 4 kalah taruhan $2
    _settled_size(led, 1, "edge-kecil", 5.0, False, ROUND - 10000, 3000.0)    # 1 kalah tembakan kecil
    assert led.recent_record("BTC", 10) == (8, 5)
    assert led.recent_record("BTC", 10, big=True) == (3, 0)
    assert led.market_record("BTC", 300, 10, big=True) == (3, round(3 * 15.0 * 0.3, 2))


def test_big_only_record_counts_big_bets_only(fake_api, tmp_path):
    """Kalah taruhan $2 (masa taruhan $2 bebas) tidak membuat taruhan besar BTC istirahat."""
    eng, clock = _engine(fake_api, tmp_path, market_window=0)
    _settled_size(eng.ledger, 5, "edge", 15.0, True, ROUND - 60000, clock.t - 60000)
    _settled_size(eng.ledger, 5, "edge", 2.0, False, ROUND - 30000, clock.t - 30000)
    assert eng.record_limit() == ""
    # tanpa mode taruhan besar: aturan lama (semua taruhan dihitung)
    eng.edge = replace(eng.edge, big_only=False)
    assert "rekor BTC: 5 kalah dari 10" in eng.record_limit()
    # taruhan besar yang kalah tetap membuat istirahat
    eng.edge = replace(eng.edge, big_only=True)
    _settled_size(eng.ledger, 2, "edge", 15.0, False, ROUND - 10000, clock.t - 10000)
    assert "rekor BTC (taruhan besar): 2 kalah dari 7" in eng.record_limit()


def test_big_record_off_when_min_equals_max(fake_api, tmp_path):
    """Taruhan min = maks: semua taruhan 'seukuran minimal', jadi penyaring dimatikan (tidak macet masa uji)."""
    eng, clock = _engine(fake_api, tmp_path, market_window=0)
    eng.ledger.settings = replace(eng.ledger.settings, taruhan_min=20.0, taruhan_maks=20.0)
    _settled_size(eng.ledger, 5, "edge", 20.0, True, ROUND - 60000, clock.t - 60000)
    assert eng.record_limit() == ""
