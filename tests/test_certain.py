"""Mode pasti (BOT_PASTI): taruhan tetap $20 hanya saat arah hampir pasti, untung minimal kecil."""
from dataclasses import replace

from btc5m_bot.edge import EdgeSettings, EdgeView, assess_certain, precheck
from btc5m_bot.status import format_status

ROUND = 1796190300


def _view(p=0.999, stress=0.985, left=60.0):
    return EdgeView(round_start=ROUND, round_end=ROUND + 300, left=left, side="NAIK", p_side=p, p_stress=stress,
                    momentum_z=0.0, price=60100.0, strike=60000.0, official_strike=True, live_price=True)


def test_assess_certain_rules():
    d = EdgeSettings()
    assert (d.certain_prob, d.certain_edge, d.certain_min_profit) == (0.99, 0.0, 0.18)
    s = EdgeSettings(certain_mode=True, certain_prob=0.97, certain_edge=0.01)
    ok = assess_certain(_view(), 0.96, s)
    assert ok.ok and "arah pasti" in ok.reason and ok.limit_price is not None
    assert ok.limit_price <= 0.985 - s.stress_buffer + 1e-9
    weak = assess_certain(_view(stress=0.95), 0.90, s)
    assert not weak.ok and "belum pasti" in weak.reason
    thin = assess_certain(_view(p=0.999), 0.995, s)            # selisih < 1 poin
    assert not thin.ok and "poin" in thin.reason
    low = assess_certain(_view(p=0.95, stress=0.99), 0.90, s)  # peluang model di bawah ambang pasti
    assert not low.ok and "peluang model" in low.reason
    # pindai awal: peluang di bawah ambang pasti tidak perlu membaca order book
    assert "97%" in precheck(_view(p=0.95), s)
    assert precheck(_view(p=0.95), EdgeSettings()) is None


def test_certain_99_cents_allowed_when_stress_test_sure():
    """Bawaan (selisih 0): harga 99¢ boleh bila uji stres >= 99,5% (harga <= uji stres - 0,5 poin)."""
    s = EdgeSettings(certain_mode=True)
    ok = assess_certain(_view(p=0.999, stress=0.996), 0.99, s)
    assert ok.ok and abs(ok.limit_price - 0.991) < 1e-9
    shaky = assess_certain(_view(p=0.999, stress=0.993), 0.99, s)   # 99,3% < 99¢ + 0,5 poin
    assert not shaky.ok and "uji stres" in shaky.reason
    unsure = assess_certain(_view(p=0.999, stress=0.985), 0.97, s)  # uji stres di bawah 99%
    assert not unsure.ok and "belum pasti" in unsure.reason


def test_env_certain_mode(monkeypatch):
    monkeypatch.delenv("BOT_PASTI", raising=False)
    assert EdgeSettings.from_env().certain_mode is False
    for k, v in {"BOT_PASTI": "ya", "BOT_PASTI_TARUHAN": "20", "BOT_PASTI_UNTUNG_MIN": "0.20",
                 "BOT_PASTI_PELUANG": "0.98", "BOT_PASTI_SELISIH": "0.005"}.items():
        monkeypatch.setenv(k, v)
    s = EdgeSettings.from_env()
    assert (s.certain_mode, s.certain_stake, s.certain_min_profit, s.certain_prob, s.certain_edge) == \
        (True, 20.0, 0.20, 0.98, 0.005)


# ------------------------------------------------------------------ engine + API tiruan
def _engine(fake_api, tmp_path, mode="nyata", certain_prob=0.97, **kw):
    from test_autotrade import CaptureTelegram, _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode=mode, live=True)
    eng.edge = EdgeSettings(live=True, certain_mode=True, certain_stake=20.0, big_only=True,
                            certain_prob=certain_prob, **kw)
    # seperti akun di VPS: taruhan $2-$20, untung minimal $2, batas rugi harian $20
    eng.ledger.settings = replace(eng.ledger.settings, taruhan_min=2.0, taruhan_maks=20.0, untung_min=2.0,
                                  batas_rugi_harian=20.0)
    eng.sim_ledger.settings = eng.ledger.settings
    eng.telegram = CaptureTelegram()
    fake_api.price = 0.97
    return eng, clock


def test_certain_buys_fixed_20_without_record_limits(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    assert eng.record_limit() == ""                 # tanpa masa uji / rekor walau belum ada riwayat
    checks = []
    events = []
    eng.add_listener(events.append)
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 1 and len(checks) == 1
    bet = eng.ledger.summary(420, now=clock.t)["recent"][0]
    assert bet["sumber"] == "edge-pasti" and bet["jumlah"] == 20.0
    assert checks[0][4]["tier"] == "pasti"
    assert any("EDGE PASTI" in e["message"] for e in events if e["type"] == "auto")
    assert eng.current.edge_done


def test_certain_never_shrinks_stake(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    fake_api.liquidity = 15.0                        # penjual hanya $15: dilewati, bukan beli $15/$2
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "likuiditas" in eng.edge_status["reason"]

    eng2, clock2 = _engine(fake_api, tmp_path / "b")
    fake_api.liquidity = 500.0
    eng2.ledger.add_bet(ROUND - 600, "NAIK", 2.0, 2.5, now=clock2.t - 600, source="edge")
    eng2.ledger.settle_round(ROUND - 600, 100.0, 99.0)          # kalah $2 hari ini: sisa batas rugi $18
    eng2.ledger.last_loss = 0.0                                   # jeda setelah kalah sudah lewat
    eng2.ledger.last_loss_asset.clear()
    eng2.ledger.last_loss_market.clear()
    eng2._edge_scan(checks=[])
    assert fake_api.orders == [] and "sisa batas rugi harian $18.00" in eng2.edge_status["reason"]


def test_certain_skips_when_not_certain(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path, certain_prob=0.999)
    eng._edge_scan(checks=[])
    assert fake_api.orders == []
    assert not eng.current.edge_done


def test_certain_min_profit_check(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    acc = eng.ledger.summary(420, now=clock.t)
    st = eng.ledger.settings
    stake, _, why, _, miss = eng._certain_size(0.995, acc, st, 500.0, 0)   # untung $0,10 < $0,18
    assert stake == 0 and miss == "untung"
    stake, _, why, _, miss = eng._certain_size(0.99, acc, st, 500.0, 200)  # 99¢ + biaya: ±$0,19 >= $0,18
    assert stake == 20.0 and miss == "" and "untung bila menang ±$0.20" in why
    stake, _, why, _, miss = eng._certain_size(0.97, acc, st, 500.0, 0)
    assert stake == 20.0 and miss == "" and "untung bila menang ±$0.62" in why


def test_certain_mode_in_simulation_uses_same_rule(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, mode="simulasi")
    eng._edge_scan(checks=[])
    assert fake_api.orders == []
    sim = eng.sim_ledger.summary(420, now=clock.t)["recent"]
    assert len(sim) == 1 and sim[0]["sumber"] == "simulasi-edge-pasti" and sim[0]["jumlah"] == 20.0


def test_telegram_and_status_show_certain_mode():
    from test_autotrade import CaptureTelegram

    tg = CaptureTelegram()
    text = tg.fmt_buy("NAIK", ROUND, ROUND + 300, 20.0, 20.62, kind="pasti")
    assert "BELI PASTI" in text
    data = {"edge": {"settings": {"certain_mode": True, "certain_stake": 20.0, "certain_prob": 0.97,
                                  "certain_edge": 0.01, "certain_min_profit": 0.2, "big_only": True}},
            "account": {"settings": {"taruhan_min": 2.0, "taruhan_maks": 20.0}}}
    out = format_status(data, now=ROUND)
    assert "🎯 Mode pasti: hanya taruhan tetap $20.00" in out and "untung bila menang ≥ $0.20" in out
    assert "💎" not in out
    assert "selisih" in out
    data["edge"]["settings"]["certain_edge"] = 0.0
    data["assets"] = [{"asset": "BTC", "label": "BTC 5m",
                       "certain": {"rounds": 12, "ok": 3, "bought": 2, "no_seller": 4, "median": 0.99, "min": 0.98}},
                      {"asset": "ETH", "label": "ETH 5m",
                       "certain": {"rounds": 5, "ok": 0, "bought": 0, "no_seller": 5, "median": None, "min": None}}]
    out = format_status(data, now=ROUND)
    assert "selisih" not in out and "uji stres ≥ 97%" in out
    assert "Momen pasti sejak bot menyala" in out
    assert "BTC 5m: 12 ronde, lolos harga 3, dibeli 2 · app termurah median 99.0¢, min 98.0¢ · 4 ronde tanpa penjual" in out
    assert "ETH 5m: 5 ronde, lolos harga 0, dibeli 0 · tidak ada penjual" in out


def test_certain_moments_are_counted(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    assert eng.certain_info() is None
    start = eng.current.start
    eng._note_certain(start, _view(p=0.999, stress=0.99), None, False)      # tidak ada penjual
    eng._note_certain(start, _view(p=0.999, stress=0.99), 0.99, False)
    eng._note_certain(start, _view(p=0.999, stress=0.99), 0.995, False)     # yang termurah tetap 99¢
    eng._note_certain(start + 300, _view(p=0.999, stress=0.995), 0.98, True)
    eng._note_certain(start + 600, _view(p=0.999, stress=0.90), 0.90, False)  # belum pasti: tidak dihitung
    eng._note_certain(start + 900, _view(p=0.999, stress=0.99), None, False)
    info = eng.certain_info()
    assert info == {"rounds": 3, "ok": 1, "bought": 0, "no_seller": 1, "median": 0.99, "min": 0.98}
    eng._edge_scan(checks=[])                                                # beli pasti $20
    assert eng.certain_info()["bought"] == 1
