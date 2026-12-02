import pytest

from btc5m_bot.edge import EdgeSettings, EdgeView, assess, kelly_fraction_binary, kelly_stake

S = EdgeSettings()


def view(**kw):
    base = dict(round_start=0, round_end=300, left=90.0, side="NAIK", p_side=0.97, p_stress=0.95,
                momentum_z=0.0, price=60100.0, strike=60000.0, official_strike=True, live_price=True)
    base.update(kw)
    return EdgeView(**base)


def test_assess_buys_when_market_lags_model():
    a = assess(view(), 0.90, S)
    assert a.ok and a.edge == pytest.approx(0.07)
    # harga maksimal = min(peluang - 3 poin, peluang stres - 0,5 poin)
    assert a.limit_price == pytest.approx(min(0.97 - 0.03, 0.95 - 0.005))


@pytest.mark.parametrize("kw, ask, text", [
    (dict(left=200), 0.90, "jendela"),
    (dict(left=5), 0.90, "jendela"),
    (dict(official_strike=False), 0.90, "target resmi"),
    (dict(live_price=False), 0.90, "WebSocket"),
    (dict(p_side=0.75, p_stress=0.7), 0.60, "peluang model"),
    ({}, None, "tidak ada penjual"),
    ({}, 0.95, "< 3 poin"),
    (dict(p_side=0.99, p_stress=0.98), 0.60, "tidak wajar"),
    (dict(p_stress=0.89), 0.90, "uji stres"),
    (dict(momentum_z=-2.5), 0.90, "bergerak cepat"),
])
def test_assess_rejections(kw, ask, text):
    a = assess(view(**kw), ask, S)
    assert not a.ok and text in a.reason


def test_kelly_sizing():
    assert kelly_fraction_binary(0.97, 0.90) == pytest.approx(0.7)
    assert kelly_fraction_binary(0.90, 0.95) == 0.0
    assert kelly_fraction_binary(0.9, 1.0) == 0.0
    # 1/4 Kelly dari $100 = $17,50 -> naik ke taruhan minimal $20
    stake, _ = kelly_stake(0.97, 0.90, 100, S, 20, 40, loss_room=40)
    assert stake == 20
    stake, _ = kelly_stake(0.995, 0.80, 100, S, 20, 40, loss_room=40)
    assert stake == pytest.approx(24.37, abs=0.01)
    stake, _ = kelly_stake(0.995, 0.80, 300, S, 20, 40, loss_room=100)
    assert stake == 40                                       # dibatasi maksimal
    stake, why = kelly_stake(0.83, 0.80, 100, S, 20, 40, loss_room=40)
    assert stake == 0 and "terlalu kecil" in why             # keunggulan kecil -> lewati
    # taruhan minimal dipegang ketat: batas rugi/likuiditas di bawah minimal -> lewati
    stake, why = kelly_stake(0.99, 0.80, 100, S, 20, 40, loss_room=15)
    assert stake == 0 and "di bawah taruhan minimal $20" in why
    assert kelly_stake(0.99, 0.80, 100, S, 20, 40, loss_room=40, liquidity=10)[0] == 0
    assert kelly_stake(0.99, 0.80, 100, S, 10, 20, loss_room=15)[0] == 15
    assert kelly_stake(0.99, 0.80, 100, S, 10, 20, loss_room=40, liquidity=20)[0] == 18
    assert kelly_stake(0.99, 0.80, 100, S, 20, 40, loss_room=0)[0] == 0


def test_settings_from_env(monkeypatch):
    monkeypatch.delenv("BOT_STRATEGY", raising=False)
    monkeypatch.delenv("BOT_EDGE_NYATA", raising=False)
    s = EdgeSettings.from_env()
    assert s.enabled and not s.live                          # bawaan: edge, simulasi
    monkeypatch.setenv("BOT_STRATEGY", "snipe")
    monkeypatch.setenv("BOT_EDGE_NYATA", "ya")
    monkeypatch.setenv("BOT_EDGE_MIN_EDGE", "0.05")
    s = EdgeSettings.from_env()
    assert not s.enabled and s.live and s.min_edge == 0.05
