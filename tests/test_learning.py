"""Bot belajar: mencatat, belajar, menguji diri, dan hanya mengerem."""
import random
from dataclasses import replace

import pytest

from btc5m_bot import learning as L
from btc5m_bot.cli import main
from btc5m_bot.learning import Learner, Row, brief, expit, fit, format_learning, log_loss, logit

T0 = 1_800_000_000


def _world(lr: Learner, rounds: int, model: float, market: float, seed: int = 1, refit: int = 20) -> None:
    """Pasar buatan: peluang nyata = campuran keyakinan model & harga app."""
    rnd = random.Random(seed)
    for i in range(rounds):
        start = T0 + i * 300
        p, ask = rnd.uniform(0.80, 0.95), rnd.uniform(0.55, 0.92)
        real = expit(model * logit(p) + market * logit(ask))
        lr.see("BTC", 300, start, "NAIK", 100, p, p, ask, 0.03 <= p - ask <= 0.25, start + 200)
        rows = lr.pending.pop(("BTC", 300, start))
        for r in rows:
            r.won = rnd.random() < real
        lr.rows += rows
        if i % refit == 0:
            lr.refit(start + 300)
    lr.refit(T0 + rounds * 300)


def test_fit_starts_half_and_half_and_moves_with_data():
    assert fit([]) == (0.0, 0.5, 0.5)                     # model & harga app sama tahunya
    seen = [(2.2, 1.8, 1.0, 1.0)] * 90 + [(2.2, 1.8, 0.0, 1.0)] * 10        # 100 catatan = mulai dipakai

    def prob(points):
        a, b, c = fit(points)
        return expit(a + b * 2.2 + c * 1.8)

    assert prob(seen) == pytest.approx(0.89, abs=0.02)
    assert 0 < prob(seen) - prob(seen + [(2.2, 1.8, 0.0, 1.0)]) < 0.02       # satu kalah lagi: bergeser sedikit
    lr = Learner(None)
    assert lr.prob("BTC", 0.9, 0.7) is None and lr.judge("BTC", 0.9, 0.7) == (0.9, "")


def test_active_only_when_market_knows_more():
    smart = Learner(None)
    _world(smart, 900, model=0.2, market=0.8)
    rep = smart.status()
    assert rep["stage"] == "aktif" and rep["z"] >= L.MIN_Z and rep["market_weight"] > 0.4
    q, why = smart.judge("BTC", 0.85, 0.80)
    assert q < 0.85 and "ditahan hasil belajar" in why
    q, why = smart.judge("BTC", 0.94, 0.70)               # selisih besar tetap boleh, peluang dikoreksi turun
    assert 0.73 < q < 0.94 and why == ""
    # aset kripto lain memakai hasil grup; saham tidak ikut
    assert smart.prob("ETH", 0.85, 0.80) is not None and smart.prob("NVDA", 0.85, 0.80) is None

    right = Learner(None)
    _world(right, 900, model=1.0, market=0.0)
    assert right.prob("BTC", 0.90, 0.70) == pytest.approx(0.90, abs=0.05)
    right.active = True
    held = sum(1 for p in (0.82, 0.86, 0.9, 0.94) if right.judge("BTC", p, p - 0.12)[1])
    assert held == 0                                      # model yang benar tidak dihalangi


def test_never_raises_probability():
    lr = Learner(None)
    _world(lr, 600, model=1.6, market=0.3)                # nyata lebih tinggi dari kata model
    lr.active = True
    assert lr.prob("BTC", 0.85, 0.80) > 0.85
    assert lr.judge("BTC", 0.85, 0.80) == (0.85, "")


def test_prediction_is_stored_before_result(tmp_path):
    path = tmp_path / "belajar.csv"
    lr = Learner(str(path))
    lr.params = {"kripto": (0.0, 0.0, 1.0)}               # percaya penuh pada harga app
    lr.see("BTC", 300, T0, "NAIK", 170, 0.82, 0.80, 0.81, False, T0 + 130)
    lr.see("BTC", 300, T0, "NAIK", 169, 0.82, 0.80, 0.81, False, T0 + 131)     # sudah dicatat
    lr.see("BTC", 300, T0, "NAIK", 100, 0.90, 0.85, 0.75, True, T0 + 200)      # pertama kali layak beli
    lr.see("BTC", 300, T0, "NAIK", 99, 0.95, 0.90, 0.75, True, T0 + 201)
    lr.see("BTC", 300, T0 + 300, "NAIK", 99, 0.95, 0.90, None, True, T0 + 500)  # tanpa penjual
    lr.last_fit = T0 + 300                                # tanpa belajar ulang di thread lain
    lr.settle("BTC", 300, T0, "TURUN", T0 + 303)
    lr.settle("BTC", 300, T0 + 300, "NAIK", T0 + 603)
    assert [(r.worthy, r.hold, r.won) for r in lr.rows] == [(False, False, False), (True, True, False)]
    assert lr.rows[1].learned == pytest.approx(0.75)
    again = Learner(str(path))
    assert [r.key for r in again.rows] == [("BTC", 300, T0)] * 2 and again.rows[1].learned == 0.75
    lr.see("BTC", 300, T0 + 900, "NAIK", 100, 0.9, 0.9, 0.8, True, T0 + 1000)
    lr.settle("BTC", 300, T0 + 900, None, T0 + 1203)      # hasil tidak pasti: dibuang
    assert len(lr.rows) == 2 and not lr.pending


def test_broken_file_and_trim(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "FILE_MAX", 20)
    path = tmp_path / "belajar.csv"
    lr = Learner(str(path))
    lr._append([Row(T0 + i, T0 + i * 300, "BTC", 300, "NAIK", 100, 0.9, 0.85, 0.8, None, True, False, True)
                for i in range(30)])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("1800000,18")                            # baris terpotong
    assert len(Learner(str(path)).rows) == 30
    assert len(path.read_text().splitlines()) == 32       # btc5m-belajar hanya membaca
    again = Learner(str(path), trim=True)
    assert len(again.rows) == 30
    assert len(path.read_text().splitlines()) == 11       # judul + 10 baris terakhir


def test_reports_fit_phone(tmp_path, capsys, monkeypatch):
    lr = Learner(None)
    assert "mengumpulkan data" in brief(lr.status()) and "0/200" in brief(lr.status())
    _world(lr, 900, model=0.2, market=0.8)
    text = format_learning(lr.status())
    assert "AKTIF" in text and "menang nyata" in text and "ditahan" in text
    assert max(len(line) for line in text.splitlines()) <= 46
    main(["belajar", "--data", str(tmp_path)])
    assert "Belum ada catatan belajar" in capsys.readouterr().out
    monkeypatch.setenv("BOT_BELAJAR", "tidak")
    assert Learner.from_env(str(tmp_path)) is None
    assert log_loss(0.9, True) < log_loss(0.9, False)


# ------------------------------------------------------------------ di dalam bot
def _live(fake_api, tmp_path, params, active):
    from btc5m_bot.edge import EdgeSettings
    from test_big_only import _engine

    eng, clock = _engine(fake_api, tmp_path, proof_bets=0, market_window=0, record_window=0)
    eng.edge = replace(EdgeSettings(live=True, big_only=True), proof_bets=0, market_window=0, record_window=0)
    eng.learner = Learner(str(tmp_path / "belajar.csv"))
    eng.learner.params, eng.learner.active = params, active
    fake_api.price = 0.85
    return eng, clock


def test_engine_holds_real_bet_and_records_result(fake_api, tmp_path):
    eng, clock = _live(fake_api, tmp_path, {"kripto": (0.0, 0.0, 1.0)}, True)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.edge_misses == {"belajar": 1}
    assert "ditahan hasil belajar" in eng.edge_status["reason"]
    assert not eng.current.edge_done                      # masih boleh bila harganya membaik
    rs = eng.current
    eng.learner.last_fit = clock.t + 9999
    eng._settle(rs, rs.strike + 50)
    assert [(r.worthy, r.hold, r.won) for r in eng.learner.rows] == [(True, True, True)]
    assert eng.snapshot()["learning"]["stage"] == "kumpul"


def test_engine_shrinks_or_ignores(fake_api, tmp_path):
    from btc5m_bot.status import format_status

    eng, _ = _live(fake_api, tmp_path / "a", {"kripto": (0.0, 0.0, 1.0)}, False)    # belum terbukti
    events = []
    eng.add_listener(events.append)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and "hasil belajar" not in events[-1]["message"]
    assert "🧠 Belajar: mengumpulkan data" in format_status(eng.snapshot(full=True))

    eng, _ = _live(fake_api, tmp_path / "b", {"kripto": (0.0, 0.0, 1.45)}, True)    # ±92% di harga 85¢
    events = []
    eng.add_listener(events.append)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 2
    msg = next(e["message"] for e in events if "ORDER DIKIRIM" in e["message"])
    assert "hasil belajar 92" in msg and "vs model 100.0%" in msg
    assert eng.edge_view.p_raw is None                    # keadaan pasar asli tidak diubah
