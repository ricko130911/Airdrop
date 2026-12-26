"""Mode Rutin (BOT_RUTIN): taruhan kecil tetap. Aturan "kuat" (bawaan): arah sudah kuat di 3 menit terakhir. Aturan
"celah": harga app cukup jauh di bawah peluang gabungan (model + harga app)."""
import csv
import random
import time
from dataclasses import replace

import pytest

from btc5m_bot import routine as R
from btc5m_bot import telegram as T
from btc5m_bot.cli import main
from btc5m_bot.edge import EdgeSettings, EdgeView, app_price, assess_routine, precheck_routine, tie_loss, with_fee
from btc5m_bot.learning import expit, logit
from btc5m_bot.ledger import Ledger
from btc5m_bot.model import MinuteVol, calibrated_sigma, prob_up
from btc5m_bot.routine import (RoutineBook, Row, blend, brake, format_routine, routine_report, tally, trial_marks,
                                trial_table)
from btc5m_bot.simlog import sim_report
from btc5m_bot.status import format_status

ROUND = 1796190300
MODE = EdgeSettings(live=True, live_assets=("BTC", "ETH"), routine_mode=True, routine_rule="celah")
STRONG = EdgeSettings(live=True, live_assets=("BTC-5M", "BTC-15M"), routine_mode=True)
SURE = replace(MODE, **R.RULES["pasti90"][1])       # BOT_RUTIN_PELUANG=90: hanya saat hampir pasti
RULE, STRONG_RULE = "edge-rutin-celah", "edge-rutin-kuat85"
GAP = (0.0, 0.59, 1.12)                  # bobot market yang punya celah (BNB 5m)


def _view(p=0.80, left=150.0, z=1.5, **kw):
    base = dict(round_start=ROUND, round_end=ROUND + 300, left=left, side="NAIK", p_side=p, p_stress=0.7,
                momentum_z=z, price=60100.0, strike=60000.0, official_strike=True, live_price=True)
    return EdgeView(**{**base, **kw})


# ---------------------------------------------------------------------- model terkoreksi
def test_calibrated_sigma_direction_and_fallback():
    usual = 1e-4
    assert calibrated_sigma(usual, None, 100) == usual                  # belum siap: tidak diubah
    # pasar sepi & awal jendela: gerak dianggap lebih besar (lebih rendah hati); 20 detik terakhir sebaliknya
    assert calibrated_sigma(usual * 0.5, usual, 170) > usual * 0.5 * 1.1
    assert calibrated_sigma(usual, usual, 20) < usual * 0.9
    assert calibrated_sigma(usual * 2, usual, 60) < usual * 2 * 0.85
    sure = prob_up(100.10, 100.0, 170, usual * 0.5)
    assert 0.5 < prob_up(100.10, 100.0, 170, calibrated_sigma(usual * 0.5, usual, 170)) < sure


def test_minute_vol_matches_formula_and_tolerates_gaps():
    vol, lam, total, weight = MinuteVol(min_samples=2), 0.5 ** (1 / 360), 0.0, 0.0
    closes = [100.0, 100.2, 99.9, 100.4]
    for i, close in enumerate(closes):
        vol.update(i * 60 + 5, 1.0 + close)            # harga di tengah menit tidak dihitung
        vol.update(i * 60 + 59, close)
    assert vol.sigma() is not None and vol.samples == 2    # menit berjalan belum selesai
    for a, b in zip(closes, closes[1:3]):
        r = __import__("math").log(b / a)
        total, weight = lam * total + (1 - lam) * r * r / 60, lam * weight + (1 - lam)
    assert vol.sigma() == pytest.approx((total / weight) ** 0.5)
    vol.update(4 * 60, 100.4)                           # menit ke-3 selesai
    vol.update(9 * 60, 100.4)                           # data putus 4 menit: tetap satu sampel per menit
    assert vol.samples == 4
    vol.update(60, 5.0)                                 # waktu mundur diabaikan
    assert vol.samples == 4


# ---------------------------------------------------------------------- aturan beli
def test_rule_buys_when_app_is_below_the_blended_probability():
    ok = assess_routine(_view(), 0.70, 0.78, MODE)
    cost = with_fee(0.70)
    assert ok.ok and "peluang 78.0%, untung 41% bila menang" in ok.reason and ok.edge == pytest.approx(0.78 - cost)
    # batas harga order: maksimal 2 poin di atas harga yang dilihat, dan selisih minimal 3,5 poin tetap tersisa
    assert ok.limit_price == pytest.approx(cost + 0.02)
    assert assess_routine(_view(), 0.70, 0.76, MODE).limit_price == pytest.approx(0.76 - 0.035)
    assert assess_routine(_view(p=0.95), 0.82, 0.93, MODE).limit_price == pytest.approx(1 / 1.2)
    assert "belum 5 poin di bawah peluang 75.0%" in assess_routine(_view(), 0.70, 0.75, MODE).reason
    assert assess_routine(_view(z=-3), 0.70, 0.78, MODE).ok                     # arah gerak 5 detik tidak dipakai
    assert "arah belum jelas" in assess_routine(_view(p=0.54), 0.55, 0.78, MODE).reason
    assert "tidak wajar" in assess_routine(_view(p=0.99), 0.70, 0.80, MODE).reason
    assert "tidak ada penjual" in assess_routine(_view(), None, None, MODE).reason
    assert "harga app belum jelas" in assess_routine(_view(), 0.70, None, MODE).reason
    # untung per kemenangan 20-150%: harga (termasuk biaya) 40-83 sen
    assert "untungnya hanya 19%" in assess_routine(_view(p=0.95), 0.834, 0.95, MODE).reason
    assert "terlalu murah" in assess_routine(_view(p=0.60), 0.39, 0.60, MODE).reason
    assert assess_routine(_view(p=0.60), 0.40, 0.60, MODE).ok


def test_buys_cheap_right_after_the_direction_flips():
    """Arah baru berbalik di Binance (model 58%), harga app sisi itu masih 46 sen: dibeli. Sisi yang masih kalah di
    Binance tidak pernah dibeli, semurah apa pun: sisi yang dipilih selalu yang peluang modelnya di atas 50%."""
    flipped = _view(p=0.58, left=240)
    ok = assess_routine(flipped, 0.46, 0.53, MODE)
    assert ok.ok and "untung 113% bila menang" in ok.reason and ok.limit_price == pytest.approx(with_fee(0.46) + 0.02)
    assert not assess_routine(flipped, 0.48, 0.53, MODE).ok                     # selisihnya sudah di bawah 5 poin
    old = replace(MODE, routine_gain_max=0.90)                                  # BOT_RUTIN_UNTUNG=20-90
    assert "terlalu murah, untung 113%" in assess_routine(flipped, 0.46, 0.53, old).reason
    assert "arah belum jelas" in assess_routine(_view(p=0.45, left=240), 0.40, 0.53, MODE).reason


def test_sure_rule_buys_only_when_almost_certain():
    """BOT_RUTIN_PELUANG=90, BOT_RUTIN_SELISIH=4, BOT_RUTIN_UNTUNG=5-50."""
    view = _view(p=0.95)
    ok = assess_routine(view, 0.84, 0.93, SURE)
    assert ok.ok and "untung 18% bila menang" in ok.reason and ok.limit_price == pytest.approx(with_fee(0.84) + 0.02)
    assert not assess_routine(view, 0.84, 0.93, MODE).ok                        # aturan biasa minta untung 20%
    assert "belum cukup pasti: peluang 89.0% < 90%" in assess_routine(view, 0.80, 0.89, SURE).reason
    assert assess_routine(view, 0.80, 0.90, SURE).ok
    assert "belum 4 poin di bawah peluang 90.5%" in assess_routine(view, 0.87, 0.905, SURE).reason
    assert assess_routine(view, 0.86, 0.9055, SURE).limit_price == pytest.approx(0.9055 - 0.025)
    assert "terlalu murah" in assess_routine(_view(p=0.85), 0.60, 0.92, SURE).reason
    for q in (0.90, 0.93, 0.96):                 # di harga termahal yang masih dibeli pun, 10 menang menutup 1 kalah
        worst = max(a / 1000 for a in range(660, 960) if assess_routine(_view(p=q), a / 1000, q, SURE).ok)
        limit = assess_routine(_view(p=q), worst, q, SURE).limit_price
        assert 10 * (1 / limit - 1) > (1 if q < 0.93 else 0.5) and q - limit >= 0.025 - 1e-9


def test_purchases_that_may_tie_are_skipped_in_5m():
    """Seri dibayar 50¢. Dilewati bila perkiraan rugi karena seri >= 1,5% taruhan: di harga 70 sen itu peluang seri 5%."""
    assert tie_loss(0.10, 0.80) == pytest.approx(0.0375) and tie_loss(0.10, 0.50) == tie_loss(0.10, 0.45) == 0
    cost = with_fee(0.70)
    border = 0.015 * cost / (cost - 0.5)
    assert 0.050 < border < 0.052
    for p_tie, ok in ((0.0, True), (border - 1e-6, True), (border + 1e-6, False), (0.14, False)):
        assert assess_routine(_view(p_tie=p_tie), 0.70, 0.78, MODE).ok is ok, p_tie
    assert "rawan seri (peluang seri 14%), dilewati" in assess_routine(_view(p_tie=0.14), 0.70, 0.78, MODE).reason
    assert assess_routine(_view(p=0.60, p_tie=0.40), 0.47, 0.60, MODE).ok       # 50 sen ke bawah: seri tidak merugikan
    assert assess_routine(_view(p=0.65, p_tie=0.08), 0.58, 0.66, MODE).ok       # makin mahal harganya makin ketat
    assert not assess_routine(_view(p=0.92, p_tie=0.08), 0.80, 0.90, MODE).ok
    # hanya market 5 menit; BOT_RUTIN_SERI=0 mematikannya
    assert [MODE.for_duration(d).routine_tie for d in (300, 900, 3600)] == [0.015, 0.0, 0.0]
    assert MODE.for_duration(300).rule_text.endswith("bila menang · 5m: yang rawan seri dilewati")
    for rule in (MODE.for_duration(900), replace(MODE, routine_tie=0.0)):
        assert assess_routine(_view(p_tie=0.40), 0.70, 0.78, rule).ok and rule.rule_text.endswith("bila menang")


def test_each_rule_has_its_own_name_and_text():
    assert R.rule_source(MODE) == RULE and R.rule_source(SURE) == "edge-rutin-pasti90"
    assert R.rule_source(replace(MODE, routine_sure=0.885)) == "edge-rutin-pasti88.5"
    mine, other = ({"sumber": f"simulasi-{x}"} for x in (RULE, "edge-rutin-pasti90"))
    assert R.is_rule(mine, MODE) and not R.is_rule(other, MODE) and R.is_rule(other, SURE)
    assert MODE.rule_text == ("begitu harga app ≥ 5 poin di bawah peluang gabungan (model + harga app) · "
                              "untung 20–150% bila menang · 5m: yang rawan seri dilewati")
    assert "hanya bila peluangnya ≥ 90%" in SURE.rule_text and "≥ 4 poin di bawahnya" in SURE.rule_text
    assert MODE.to_dict()["rule_text"] == MODE.rule_text                        # dipakai dashboard & btc5m-live


def test_rule_window_and_own_purchases_veto():
    assert "di luar jendela beli" in assess_routine(_view(left=286), 0.70, 0.78, MODE).reason
    assert "di luar jendela beli" in assess_routine(_view(left=29), 0.70, 0.78, MODE).reason
    assert all(assess_routine(_view(left=x), 0.70, 0.78, MODE).ok for x in (30, 285))
    long = {d: MODE.for_duration(d) for d in (300, 900, 3600)}
    assert [long[d].routine_start for d in long] == [285, 285, 600]
    assert not assess_routine(_view(left=597), 0.70, 0.78, long[900]).ok      # 15m: terlalu jauh dari akhir
    assert assess_routine(_view(left=280), 0.70, 0.78, long[900]).ok
    assert assess_routine(_view(left=600), 0.70, 0.78, long[3600]).ok
    # hasil pembelian sendiri hanya menahan
    assert "ditahan: dari hasil pembelian sendiri" in assess_routine(_view(), 0.70, 0.78, MODE, proven=0.70).reason
    assert assess_routine(_view(), 0.70, 0.78, MODE, proven=0.72).ok
    assert not assess_routine(_view(), 0.70, 0.75, MODE, proven=0.99).ok


def test_app_price_is_the_middle_and_must_be_clear():
    assert app_price(0.72, 0.68, MODE) == pytest.approx(0.70) and app_price(0.72, 0.62, MODE) == pytest.approx(0.67)
    for ask, bid in ((None, 0.6), (0.7, None), (0.72, 0.61), (0.70, 0.71), (1.0, 0.95), (0.05, 0.0)):
        assert app_price(ask, bid, MODE) is None, (ask, bid)


def test_precheck_saves_order_book_reads():
    assert precheck_routine(_view(), MODE) is None
    assert "target resmi" in precheck_routine(_view(official_strike=False), MODE)
    assert "WebSocket" in precheck_routine(_view(live_price=False), MODE)
    assert precheck_routine(_view(p=0.55), MODE) is None and "arah belum jelas" in precheck_routine(_view(p=0.54), MODE)


def test_blend_weights_model_and_app():
    assert blend(R.FAIR, 0.95, 0.70) == pytest.approx(0.70)                     # harga app sudah pas
    assert blend((0.0, 1.0, 1.0), 0.95, 0.70) == pytest.approx(0.95)            # hanya model
    # BNB 5m: favorit di app terlalu murah, dan model yang lebih yakin menaikkannya lagi
    assert 0.71 < blend(GAP, 0.70, 0.70) < 0.73 < blend(GAP, 0.85, 0.70) < 0.82
    assert blend(GAP, 0.9999, 0.70) == blend(GAP, 0.98, 0.70)                   # satu ronde ekstrem dibatasi
    book = RoutineBook()
    assert book.prob("BNB", 0.80, 0.70) == blend(GAP, 0.80, 0.70) and book.prob("BTC", 0.95, 0.70) == pytest.approx(0.70)
    assert book.prob("XRP 15m", 0.95, 0.70) == pytest.approx(0.70)              # market tanpa data: ikut app
    assert R.START["BNB"] == GAP and book.proven("BNB", 0.92) == pytest.approx(0.912, abs=0.001)    # koreksi awal


def test_fee_default_is_two_percent():
    assert with_fee(0.9) == pytest.approx(0.9036) == with_fee(0.9, 200)
    assert with_fee(0.9, 0) == 0.9


def test_env(monkeypatch):
    for k in ("BOT_RUTIN", "BOT_RUTIN_TARUHAN", "BOT_RUTIN_PELUANG", "BOT_RUTIN_SELISIH", "BOT_RUTIN_TELEGRAM",
              "BOT_RUTIN_UNTUNG", "BOT_RUTIN_SERI"):
        monkeypatch.delenv(k, raising=False)
    s = EdgeSettings.from_env()
    assert s.routine_tie == 0.015
    assert (s.routine_mode, s.routine_stake, s.routine_sure, s.routine_gap, s.routine_digest, s.gain_text) == \
        (False, 5.0, 0.0, 0.05, False, "20–150%")
    for k, v in {"BOT_RUTIN": "ya", "BOT_RUTIN_TARUHAN": "3", "BOT_RUTIN_PELUANG": "93", "BOT_RUTIN_SELISIH": "4",
                 "BOT_RUTIN_TELEGRAM": "ringkas"}.items():
        monkeypatch.setenv(k, v)
    s = EdgeSettings.from_env()
    assert (s.routine_mode, s.routine_stake, s.routine_sure, s.routine_gap, s.routine_digest, s.routine_prob) == \
        (True, 3.0, 0.93, 0.04, True, 0.55)
    monkeypatch.setenv("BOT_EDGE_NYATA_ASET", "BTC-5M,BTC-15M")           # bawaan installer: dua market uang asli
    s = EdgeSettings.from_env()
    assert [m for m in ("BTC-5m", "BTC-15m", "BTC-1h", "BNB-5m", "ETH-15m") if s.wants_real(m[:3], m, "KRIPTO")] == \
        ["BTC-5m", "BTC-15m"]
    for text, want in {"": "kuat", "kuat": "kuat", " Celah ": "celah", "ngawur": "kuat"}.items():
        monkeypatch.setenv("BOT_RUTIN_ATURAN", text)
        assert EdgeSettings.from_env().routine_rule == want, text
    for text, want in {"0.88": 0.88, "0": 0.0, "100": 0.99, "ngawur": 0.0}.items():
        monkeypatch.setenv("BOT_RUTIN_PELUANG", text)
        assert EdgeSettings.from_env().routine_sure == pytest.approx(want), text
    for text, want in {"0": 0.0, "2": 0.02, "1.25": 0.0125, "-1": 0.0, "ngawur": 0.015, "": 0.015}.items():
        monkeypatch.setenv("BOT_RUTIN_SERI", text)
        assert EdgeSettings.from_env().routine_tie == pytest.approx(want), text
    for text, want in {"5-50": (0.05, 0.5), "50–80%": (0.5, 0.8), "80-50": (0.5, 0.8), "20-90": (0.2, 0.9),
                       "ngawur": (0.2, 1.5), "50": (0.2, 1.5), "1-2": (0.2, 1.5), "10-500": (0.1, 2.0)}.items():
        monkeypatch.setenv("BOT_RUTIN_UNTUNG", text)
        s = EdgeSettings.from_env()
        assert (s.routine_gain_min, s.routine_gain_max) == want, text


# ---------------------------------------------------------------------- aturan "kuat"
def _strong(p=0.90, left=120.0, wild=0.84, **kw):
    return _view(p=p, left=left, p_wild=wild, **{"p_stress": 0.78, **kw})


def test_strong_rule_buys_a_clear_direction_that_is_still_cheap():
    s = STRONG.for_duration(300)
    ok = assess_routine(_strong(), 0.80, None, s)
    assert ok.ok and ok.edge == pytest.approx(0.10) and ok.limit_price == pytest.approx(with_fee(0.82))
    assert ok.reason == "harga app 80%, peluang 90.0% (pasar 1.5x lebih liar: 84.0%)"
    for view, ask, why in ((_strong(p=0.849), 0.80, "peluang model 84.9% < 85%"),
                           (_strong(), 0.88, "selisih +2.0 poin < 3 poin"),
                           (_strong(p=0.95), 0.69, "tidak wajar"),
                           (_strong(wild=0.80), 0.80, "gagal uji stres"),
                           (_strong(z=-2.1), 0.80, "bergerak cepat ke arah target"),
                           (_strong(left=181), 0.80, "di luar jendela"),
                           (_strong(left=9), 0.80, "di luar jendela"),
                           (_strong(official_strike=False), 0.80, "target resmi"),
                           (_strong(live_price=False), 0.80, "WebSocket"),
                           (_strong(), None, "tidak ada penjual")):
        got = assess_routine(view, ask, None, s)
        assert not got.ok and why in got.reason, (why, got.reason)
    # cadangan selisih harga resmi (p_stress) tidak dipakai; tanpa p_wild barulah p_stress yang dilihat
    assert not assess_routine(_strong(wild=None), 0.80, None, s).ok
    assert "selisih +26.0 poin tidak wajar" in assess_routine(_strong(p=0.86), 0.60, None, s).reason
    assert assess_routine(_strong(p=0.82), 0.75, None, replace(s, routine_sure=0.80)).ok      # BOT_RUTIN_PELUANG=80
    assert "< 90%" in assess_routine(_strong(p=0.89), 0.80, None, replace(s, routine_sure=0.90)).reason


def test_strong_rule_uses_the_last_three_minutes_everywhere():
    for seconds in (300, 900, 3600):
        s = STRONG.for_duration(seconds)
        assert (s.routine_start, s.strong_start, s.end_left) == (180.0, 180.0, 10.0), seconds
        assert assess_routine(_strong(left=180), 0.80, None, s).ok and assess_routine(_strong(left=10), 0.80, None, s).ok
    assert STRONG.rule_text == STRONG.for_duration(900).rule_text == (
        "di 3 menit terakhir bila arahnya sudah kuat: peluang model ≥ 85%, harga app ≥ 3 poin di bawahnya, "
        "dan tetap layak bila pasar 1.5x lebih liar")
    assert MODE.for_duration(300).routine_start == 285.0                        # aturan celah tidak berubah


def test_strong_rule_reads_the_app_from_eighty_percent():
    s = STRONG.for_duration(300)
    assert precheck_routine(_strong(p=0.80), s) is None                         # dibaca untuk adu aturan ≥80%
    assert precheck_routine(_strong(p=0.799), s) == "arah belum kuat: peluang model 79.9% < 85%"
    assert precheck_routine(_strong(p=0.78), replace(s, routine_sure=0.75)) is None


# ---------------------------------------------------------------------- catatan & belajar
def _learn(book, weights, rounds=2500, name="BTC", seed=3, buy=None):
    """Pasar buatan: peluang nyata = ``weights`` (a, m, s). ``buy``: ronde dibeli di peluang ini bila ditebak >= 5
    poin di atas harga; peluang nyatanya dikurangi ``buy`` (logit)."""
    rnd = random.Random(seed)
    for i in range(rounds):
        start = ROUND + i * 300
        app = rnd.uniform(0.55, 0.85)
        p = expit(logit(app) + rnd.gauss(0, 0.5))
        q = book.prob(name, p, app)
        true = blend(weights, p, app)
        if buy is not None:
            true = expit(logit(q) - buy)
            book.order(name, start, "NAIK", 100, p, app + 0.01, app, q, "asli", start + 200)
        else:
            book.see(name, start, "NAIK", 118, p, app + 0.01, app, q, set(), start + 182)
        won = rnd.random() < true
        book.last_fit = start + 1e9                       # belajar dipanggil sendiri di bawah
        book.settle(name, start, "NAIK" if won else "TURUN", start + 300)
    book.refit(ROUND + rounds * 300)


def test_learns_per_market_where_the_gap_is():
    book = RoutineBook()
    _learn(book, GAP, rounds=4000, name="BTC")            # celah baru muncul di BTC
    _learn(book, R.FAIR, rounds=4000, name="BNB")         # celah di BNB menutup
    # dua minggu catatan: sekitar separuh jalan dari titik awal (0,70) ke yang sebenarnya (0,78), dan sebaliknya
    assert 0.73 < book.prob("BTC", 0.80, 0.70) < blend(GAP, 0.80, 0.70) + 0.01
    assert 0.70 < book.prob("BNB", 0.80, 0.70) < blend(GAP, 0.80, 0.70) - 0.03
    assert book.prob("ETH", 0.80, 0.70) == blend(R.START["ETH"], 0.80, 0.70)    # tanpa catatan: titik awal
    state = book.state("BTC")
    assert (state["market"], state["count"], state["bought"]) == ("BTC 5m", 4000, 0) and 0.20 < state["model_weight"] < 0.45
    assert R.learn_text(state)[0] == "4000 catatan ronde"


def test_a_few_rounds_barely_move_the_weights():
    book = RoutineBook()
    _learn(book, R.FAIR, rounds=60, name="BNB")
    assert book.prob("BNB", 0.80, 0.70) == pytest.approx(blend(GAP, 0.80, 0.70), abs=0.015)


def test_own_purchases_correct_the_probability():
    good, bad = RoutineBook(), RoutineBook()
    _learn(good, GAP, rounds=1500, name="BNB", buy=0.0)
    _learn(bad, GAP, rounds=1500, name="BNB", buy=0.9)
    assert good.proven("BNB", 0.92) > 0.91 and bad.proven("BNB", 0.92) < 0.88
    assert bad.prob("BNB", 0.80, 0.70) == good.prob("BNB", 0.80, 0.70)          # bobot ronde tidak ikut berubah
    assert bad.state("BNB")["bought"] == 1500 and bad.state("BNB")["correction"] < -4
    assert not assess_routine(_view(p=0.95), 0.88, 0.93, SURE, proven=bad.proven("BNB", 0.93)).ok


def test_ties_count_as_half():
    book, half = RoutineBook(), RoutineBook()
    for i in range(400):
        start = ROUND + i * 300
        for b, winner in ((book, "SERI"), (half, ("NAIK", "TURUN")[i % 2])):
            b.see("BNB", start, "NAIK", 118, 0.80, 0.71, 0.70, 0.78, {"pakai-celah"}, start + 182)
            b.last_fit = start + 1e9
            b.settle("BNB", start, winner, start + 300)
    for b in (book, half):
        b.refit(ROUND + 400 * 300)
    assert book.prob("BNB", 0.80, 0.70) == pytest.approx(half.prob("BNB", 0.80, 0.70), abs=1e-3)
    row = trial_table(book.rows, MODE)[0]
    assert (row["rounds"], row["rate"]) == (400, 0.5) and row["pnl"] == pytest.approx(400 * (2.5 / with_fee(0.71) - 5), abs=0.1)


def test_rows_saved_and_loaded(tmp_path):
    path = str(tmp_path / R.FILE)
    book = RoutineBook(path)
    see = lambda left, passed, market="BNB", start=ROUND: book.see(market, start, "NAIK", left, 0.78, 0.72, 0.71, 0.77,
                                                                   passed, start + 300 - left)
    see(260, set())                                                                  # belum waktunya dicatat
    see(239, {"celah"})
    see(238, {"celah"})                                                               # sudah tercatat
    see(200, {"celah", "awal-celah"})
    see(180, {"celah", "awal-celah", "pakai-celah"})
    see(169, set())                                                                  # lewat batas 10 detik
    see(180, set(), market="BTC 15m")                                                # market lain
    row = book.order("BNB", ROUND, "NAIK", 180, 0.78, 0.72, 0.71, 0.77, "asli", ROUND + 120)
    row.buy = "gagal"                                                                # order tidak terisi
    book.order("BNB", ROUND, "NAIK", 150, 0.78, 0.72, 0.71, 0.77, "asli", ROUND + 150)
    book.settle("BNB", ROUND, "NAIK", ROUND + 300)
    book.settle("BTC 15m", ROUND, "SERI", ROUND + 900)
    see(120, {"pakai-celah"}, start=ROUND + 300)
    book.settle("BNB", ROUND + 300, None, ROUND + 600)                               # hasil tidak pasti: dibuang
    again = RoutineBook(path)
    assert [(r.market, r.learn, r.passed, r.buy, r.won) for r in again.rows] == [
        ("BNB", "acuan", ("celah",), "", 1.0), ("BNB", "", ("awal-celah",), "", 1.0), ("BNB", "acuan", ("pakai-celah",), "", 1.0),
        ("BNB", "order", (), "gagal", 1.0), ("BNB", "order", (), "asli", 1.0), ("BTC 15m", "acuan", (), "", 0.5)]
    assert again.failed(ROUND, ROUND + 300) == 1 == again.failed(0, market="BNB")
    assert again.failed(ROUND + 300, ROUND + 600) == 0 == again.failed(0, market="ETH")
    assert again.count == book.count == {"BNB": [2, 1], "BTC 15m": [1, 0]}
    assert again.weights.keys() == {"BNB", "BTC 15m"} and again.shifts.keys() == {"BNB"}


def test_learning_restarts_in_the_background_every_hour():
    book = RoutineBook()
    book.see("BNB", ROUND, "NAIK", 118, 0.80, 0.71, 0.70, 0.78, set(), ROUND + 182)
    book.last_fit = ROUND
    book.settle("BNB", ROUND, "NAIK", ROUND + 300)
    assert book.weights == {} and not book._fitting
    book.see("BNB", ROUND + 3600, "NAIK", 118, 0.80, 0.71, 0.70, 0.78, set(), ROUND + 3782)
    book.settle("BNB", ROUND + 3600, "NAIK", ROUND + 3900)
    for _ in range(200):
        if not book._fitting:
            break
        time.sleep(0.01)
    assert "BNB" in book.weights and book.last_fit == ROUND + 3900


def test_broken_lines_skipped_and_big_file_trimmed_only_by_bot(tmp_path, monkeypatch):
    path = tmp_path / R.FILE
    book = RoutineBook(str(path))
    for i in range(30):
        book.order("BTC", ROUND + i * 300, "NAIK", 60, 0.80, 0.71, 0.70, 0.78, "simulasi", ROUND + i * 300)
        book.settle("BTC", ROUND + i * 300, "NAIK", ROUND + i * 300 + 300)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("1796190300,17961")                       # VPS mati saat menulis
    monkeypatch.setattr(R, "KEEP", 10)
    monkeypatch.setattr(R, "FILE_MAX", 20)
    assert len(RoutineBook(str(path)).rows) == 10
    assert len(path.read_text().splitlines()) == 32        # perintah btc5m-rutin tidak mengubah berkas
    assert len(RoutineBook(str(path), trim=True).rows) == 10
    with open(path, newline="", encoding="utf-8") as fh:
        assert len(list(csv.DictReader(fh))) == 10


def _bets(wins, losses, price=0.75, start=ROUND, source=RULE, asset="BTC", duration=300, stake=5.0):
    results = [True] * wins + [False] * losses
    random.Random(1).shuffle(results)
    payout = round(stake / price, 2)
    return [{"id": i, "waktu": start + i * 300, "ronde_mulai_epoch": start + i * 300, "sisi": "NAIK",
             "jumlah": stake, "untuk_dimenangkan": payout, "status": "MENANG" if w else "KALAH", "aset": asset,
             "pnl": round(payout - stake, 2) if w else -stake, "durasi": duration, "sumber": source}
            for i, w in enumerate(results)]


def test_brake_only_on_clear_losses_with_hysteresis():
    assert brake([]) == "" == brake(_bets(30, 29))                 # belum 60 taruhan
    assert brake(_bets(74, 26)) == ""                              # sekitar impas
    bad = brake(_bets(65, 35))                                     # menang 65% di harga 75¢
    assert "100 taruhan terakhir 65/35" in bad and "istirahat" in bad
    between = _bets(70, 30)                                        # z antara -1,5 dan -0,8
    assert brake(between) == ""
    resting = [{**b, "sumber": f"simulasi-{RULE}"} for b in between[-1:]]
    assert "istirahat" in brake(between[:-1] + resting)            # sedang istirahat: harus pulih lebih jauh
    assert brake(between[:-1] + [{**b, "sumber": f"simulasi-{RULE}"} for b in _bets(100, 25, start=ROUND + 99_000)]) == ""


def test_trials_count_one_buy_per_coin_per_end_time():
    marks = lambda view, ask, q, bought=False, rule=MODE: trial_marks(view, ask, ask - 0.01, q, "BNB", rule, None, bought)
    assert marks(_view(), 0.70, 0.79, True) == {"pakai-celah", "awal-celah", "celah", "murah", "murah7"}
    assert marks(_view(), 0.70, 0.76) == {"awal-celah", "celah", "murah"}
    assert marks(_view(p=0.58), 0.45, 0.53, True) == {"pakai-celah", "awal-celah", "murah", "murah7"}      # harga murah
    assert marks(_view(p=0.96), 0.80, 0.935, True, SURE) == {"pakai-pasti90", "awal-pasti90", *R.rivals(SURE)}
    assert marks(_view(p=0.95), 0.84, 0.92, True, SURE) == {"pakai-pasti90", "awal-pasti90", "pasti88", "pasti90"}
    assert marks(_view(left=40), 0.70, 0.79) == {"awal-celah", "celah", "murah", "murah7"}      # yang lain berhenti di 45 detik
    assert marks(_view(p=0.76), 0.755, 0.76) == set()
    assert marks(_view(p_tie=0.14), 0.70, 0.79) == {"murah"}                     # rawan seri: hanya "tanpa saring" yang membeli
    rows = [Row(ROUND + 900 - left, end - seconds, key, "NAIK", left, 0.80, ask, ask - 0.01, 0.78, "", passed, won=won)
            for key, seconds, end, left, ask, passed, won in (
                ("BNB 15m", 900, ROUND + 900, 400, 0.70, ("pakai-celah",), 1.0),
                ("BNB", 300, ROUND + 900, 200, 0.60, ("murah7", "pakai-celah"), 1.0),      # koin & waktu selesai sama
                ("BNB", 300, ROUND + 1200, 200, 0.60, ("pakai-pasti90",), 1.0),            # saat aturannya masih lain
                ("BNB 1h", 3600, ROUND + 900, 500, 0.75, ("murah7",), 1.0),                # 1 jam: jatahnya sendiri
                ("ETH", 300, ROUND + 900, 200, 0.70, ("pakai-celah",), 0.0))]
    table = {t["at"]: t for t in trial_table(rows, MODE)}
    assert list(table) == ["pakai-celah", "awal-celah", "murah", "celah", "murah7", "pasti88", "pasti90"]
    mine = table["pakai-celah"]
    assert (mine["name"], mine["rounds"], mine["rate"]) == ("dipakai ◀", 2, 0.5) and table["murah7"]["rounds"] == 2
    assert mine["pnl"] == pytest.approx(5 / with_fee(0.70) - 10, abs=0.01)
    assert mine["price"] == pytest.approx(with_fee(0.70)) and table["pasti90"]["price"] is None
    assert [t["at"] for t in trial_table(rows, SURE)] == ["pakai-pasti90", "awal-pasti90", "murah", "celah", "murah7", "pasti88"]
    old = R.trial_names(replace(MODE, routine_gain_max=0.90))                    # BOT_RUTIN_UNTUNG=20-90: dibanding yang baru
    assert "celah" not in old and old["murah"] == R.trial_names(SURE)["murah"] == "harga ≥40¢"
    assert table["murah"]["name"] == "tanpa saring" and "murah" not in R.trial_names(replace(MODE, routine_tie=0.0))


def test_report_text_fits_phone_screen():
    book = RoutineBook()
    _learn(book, GAP, rounds=400, name="BNB")
    now = ROUND + 400 * 300
    real = _bets(80, 20, asset="BNB") + _bets(14, 9, source="edge-rutin-searah")
    real[0].update(status="TERBUKA", pnl=None)
    real[1].update(status="SERI", pnl=-1.67)
    for b, win in zip(real[2:5], (True, True, False)):                  # tiga pembelian di harga 47 sen
        b.update(untuk_dimenangkan=10.64, status="MENANG" if win else "KALAH", pnl=5.64 if win else -5.0)
    sim = _bets(10, 14, asset="BNB", duration=900, source=f"simulasi-{RULE}")
    book.rows[0].buy, book.rows[0].passed = "gagal", ("pakai-celah",)
    rep = routine_report(book, real, sim, now, 0, MODE, ["BNB"])
    assert (rep["real"]["bought"], rep["sim"]["bought"], rep["old"]["bought"], rep["failed"]) == (100, 24, 23, 1)
    assert [(m["label"], m["sim"]) for m in rep["markets"]] == [("BNB 5m", False), ("BNB 15m", True)]
    text = format_routine(rep, "26-12 09:00")
    for part in ("💰 UANG ASLI: 100 pembelian", "/ 1 seri", "menang : kalah = ", "(seri = ½) · impas di 74%", "⏳ 1 menunggu hasil",
                 "order gagal 1", "aturan lain: 14/9", "dipakai di: BNB 5m", "🧪 SIMULASI: 24 pembelian", "🧪 BNB 15m",
                 "🧠 Belajar BNB 5m:", "400 catatan ronde", "percaya model", "koreksi dari 0 pembelian: -0.8 poin",
                 "Adu aturan BNB 5m (tanpa uang, $5):", "dipakai ◀", "tanpa belajar", "peluang ≥88%", "selisih ≥7",
                 "aturan: selisih ≥5 poin, untung 20–150%", "\n5m: yang rawan seri dilewati\n", "tanpa saring",
                 "harga <53¢: 2/1 · +$6.28", "harga ≥53¢"):
        assert part in text, part
    assert max(len(line) for line in text.splitlines()) <= 44
    three = format_routine(routine_report(book, real, sim, now, 0, MODE, ["BNB", "BNB 15m", "BNB 1h"]), "26-12 09:00")
    assert "dipakai di: BNB 5m, BNB 15m, BNB 1h" in three and "🧠 Belajar BNB 1h:" in three
    assert "Adu aturan BNB 5m+15m+1h (tanpa uang, $5):" in three and max(len(line) for line in three.splitlines()) <= 44
    assert R._short(["BNB 5m", "BTC 5m", "BNB 1h"]) == "BNB 5m+1h, BTC 5m"
    other = routine_report(book, real, sim, now, 0, SURE, ["BNB"])           # aturan diganti: hasilnya terpisah
    sure = format_routine(other, "26-12 09:00")
    assert (other["real"]["bought"], other["old"]["bought"], other["markets"]) == (0, 123, [])
    assert "aturan: peluang ≥90%, selisih ≥4 poin" in sure and max(len(line) for line in sure.splitlines()) <= 44
    empty = format_routine(routine_report(RoutineBook(), [], sim, now, 24, MODE, [], {False: "rem"}), "26-12 09:00")
    assert "0 catatan ronde" in empty and "rem otomatis" in empty and "tidak dipakai" in empty and "Adu" not in empty


def test_strong_rule_trials_and_report():
    s = STRONG.for_duration(300)

    def marks(p, bought=False):
        return trial_marks(_strong(p=p), 0.75, 0.745, 0.80, "BTC", s, 200, bought)

    assert marks(0.82) == {"kuat80"} and marks(0.86, True) == {"kuat80", "kuat85", "pakai-kuat85"}
    assert marks(0.91, True) == {"kuat80", "kuat85", "kuat90", "pakai-kuat85"}
    assert R.trial_names(s) == {"pakai-kuat85": "dipakai ◀", "kuat80": "model ≥80%", "kuat90": "model ≥90%"}
    assert (R.rule_key(s), R.rule_source(s)) == ("kuat85", STRONG_RULE)
    assert R.rule_key(replace(s, routine_sure=0.88)) == "kuat88"
    book, now = RoutineBook(), ROUND + 400 * 300.0
    for i in range(40):
        start = ROUND + i * 300
        book.see("BTC", start, "NAIK", 118, 0.91, 0.75, 0.745, 0.80, marks(0.91, True), start + 182)
        book.settle("BTC", start, "NAIK" if i % 5 else "TURUN", start + 300)
    real = _bets(32, 8, price=0.76, source=STRONG_RULE) + _bets(14, 9, asset="BNB")
    sim = _bets(5, 2, asset="ETH", source=f"simulasi-{STRONG_RULE}")
    rep = routine_report(book, real, sim, now, 0, STRONG, ["BTC", "BTC 15m"])
    assert (rep["real"]["bought"], rep["sim"]["bought"], rep["old"]["bought"], rep["learn"]) == (40, 7, 23, [])
    text = format_routine(rep, "26-12 16:00")
    for part in ("aturan: arah kuat, model ≥85%", "💰 UANG ASLI: 40 pembelian", "dipakai di: BTC 5m, BTC 15m",
                 "aturan lain: 14/9", "🧪 SIMULASI: 7 pembelian", "Adu aturan BTC 5m+15m (tanpa uang, $5):",
                 "dipakai ◀", "model ≥80%", "model ≥90%"):
        assert part in text, part
    assert "Belajar" not in text and "seri dilewati" not in text and "tanpa belajar" not in text
    assert max(len(line) for line in text.splitlines()) <= 44
    empty = format_routine(routine_report(RoutineBook(), [], [], now, 24, STRONG, []), "26-12 16:00")
    assert "tidak dipakai" in empty and max(len(line) for line in empty.splitlines()) <= 44


def test_tally_counts_ties_as_half():
    bets = _bets(2, 1)
    bets[0].update(status="SERI", pnl=-1.67)
    t = tally(bets)
    assert (t["wins"], t["losses"], t["draws"]) == (1, 1, 1) and t["rate"] == 0.5 and R.score(t) == "1/1/1"
    assert tally([])["rate"] is None and R.score(tally(_bets(2, 1))) == "2/1"
    assert R.odds(tally(_bets(33, 2))) == "16.5:1" and R.odds(tally(_bets(5, 0))) == ""


# ---------------------------------------------------------------------- engine + API tiruan
def _engine(fake_api, tmp_path, mode="nyata", live=True, price=0.70, p=0.80, z=1.5, **kw):
    from test_autotrade import CaptureTelegram, _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode=mode, live=live)
    eng.edge = replace(MODE, live=live, **kw)
    # seperti akun di VPS setelah update: taruhan $2-$5, batas rugi harian $40, target $200
    eng.ledger.settings = replace(eng.ledger.settings, taruhan_min=2.0, taruhan_maks=5.0, untung_min=2.0,
                                  batas_rugi_harian=40.0, target_harian=200.0)
    eng.sim_ledger.settings = eng.ledger.settings
    eng.telegram = CaptureTelegram()
    eng.routine.weights = {"BTC": GAP, "BTC 15m": GAP, "ETH": GAP}       # seolah market tiruan ini punya celah
    _look(eng, p, z)
    fake_api.price = price
    fake_api.orders.clear()
    fake_api.quotes.clear()
    return eng, clock


def _look(eng, p=0.80, z=1.5, **kw):
    eng.edge_view = replace(eng.edge_view, p_side=p, momentum_z=z, **kw)


def _peer(eng, fake_api, tmp_path, asset="BTC", seconds=900):
    """Engine market lain yang memakai buku uang asli yang sama dan selesai di waktu yang sama."""
    other, _ = _engine(fake_api, tmp_path)
    market = other.trader.market_for_round(ROUND, ROUND + 300)
    other.asset, other.cfg = asset, replace(other.cfg, round_seconds=seconds)
    other.tf = R.tf_of(seconds)
    other.label = f"{asset} {other.tf}"
    start = ROUND + 300 - seconds
    other.current = replace(other.current, start=start)
    other.trader.markets[start] = market
    _look(other, round_start=start)
    other.ledger, other.routine, other.telegram = eng.ledger, eng.routine, eng.telegram
    peers = [*eng.peers, other]
    for e in peers:
        e.peers = peers
    return other


def _fill(eng, checks, usdt=5.0, shares=7.0):
    """Order terisi menurut API."""
    eng.trader.order_status = lambda order_id: {"state": "TERISI", "raw_status": "FILLED", "usdt": usdt, "shares": shares}
    eng._check_order(checks[0], checks)


def _finish(eng, clock, final=60088.99):
    """Selesaikan ronde berjalan (menang untuk NAIK bila ``final`` di atas target)."""
    end = eng.current.end
    clock.t = end + 3
    eng.step()
    eng.pending[0].final_api = final
    clock.t = end + 5
    eng.step()


def test_every_real_purchase_and_result_reaches_telegram(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    assert eng.routine_on and eng.edge_mode() == "nyata" and eng.mode_note() == ""
    checks, events = [], []
    eng.add_listener(events.append)
    eng._edge_scan(checks=checks)
    bet = eng.ledger.bets[0]
    assert (bet["sumber"], bet["jumlah"], bet["sisi"]) == (RULE, 5.0, "NAIK")
    assert len(fake_api.orders) == 1 and len(fake_api.quotes) == 1        # satu quote: order lebih cepat
    assert checks[0][4]["tier"] == "rutin" and eng.current.edge_done
    assert any("ORDER DIKIRIM RUTIN BTC 5m NAIK $5.00" in e["message"] for e in events)
    assert eng.telegram.msgs == []                                        # belum tentu terisi
    eng._edge_scan(checks=checks)                                         # satu pembelian per ronde
    assert len(fake_api.orders) == 1 and eng.edge_status["reason"] == "sudah membeli di ronde ini"
    _fill(eng, checks)
    assert len(eng.telegram.msgs) == 1 and checks == []
    buy = eng.telegram.msgs[0]
    for part in ("🟢 <b>BELI</b> ▲ <b>NAIK</b> · BTC 5 Menit", "<code>$5.00</code>", "71.4%", "peluang 77.6%",
                 "<code>$7.00</code>", "+$2.00 · +40%", "Saldo"):
        assert part in buy, part
    _finish(eng, clock)
    assert eng.ledger.bets[0]["status"] == "MENANG" and len(eng.telegram.msgs) == 2
    assert "MENANG!" in eng.telegram.msgs[1] and "+$2.00" in eng.telegram.msgs[1]
    assert "Jeda" not in eng.telegram.msgs[1]
    assert [(r.learn, r.passed, r.buy, r.won) for r in eng.routine.rows] == [
        ("", ("celah", "murah", "pakai-celah"), "", 1.0), ("order", (), "asli", 1.0)]
    text = format_status({**eng.snapshot(full=True), "assets": [{"label": eng.label, "routine": eng.routine_info()}]})
    lost = {**eng.routine_info(), "real": tally(_bets(33, 2))}
    assert "33/2 (16.5:1) +$" in format_status({**eng.snapshot(full=True), "assets": [{"label": "BNB 5m", "routine": lost}]})
    assert "🔁 Mode Rutin: beli $5.00 begitu harga app ≥ 5 poin di bawah peluang gabungan" in text and "20–150%" in text
    assert "BTC 5m 💰 24 jam: 1 beli · 1/0 +$2.00 · menang 100%, impas 71%" in text
    assert "🧠 Belajar BTC 5m: 0 catatan ronde · percaya model" in text and "koreksi dari 1 pembelian" in text
    assert "Pengaturan: taruhan $5.00 tetap" in text


def test_loss_message_and_buying_continues(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    checks = []
    eng._edge_scan(checks=checks)
    _fill(eng, checks)
    _finish(eng, clock, final=50000.0)
    assert "KALAH" in eng.telegram.msgs[1] and "Jeda" not in eng.telegram.msgs[1]
    assert eng._target_reason(eng.ledger, "nyata") == ""
    eng, clock = _engine(fake_api, tmp_path / "lagi")
    eng.ledger.add_bet(ROUND - 300, "NAIK", 5.0, 7.0, now=clock.t - 300, source=RULE, order_id="x")
    eng.ledger.settle_round(ROUND - 300, 100.0, 99.0)
    eng._edge_scan(checks=[])                                            # tidak ada jeda setelah kalah
    assert len(fake_api.orders) == 1


def test_waits_for_window_and_price(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    for change, why in ((dict(p=0.66), "belum 5 poin"), (dict(p=0.54), "arah belum jelas"),
                        (dict(left=290.0), "di luar jendela beli")):
        _look(eng, **change)
        eng._edge_scan(checks=[])
        assert fake_api.orders == [] and why in eng.edge_status["reason"], change
    _look(eng)
    clock.t = ROUND + 5                                                  # sisa 295 detik: harga app belum dibaca
    before = len(fake_api.calls)
    eng._edge_scan(checks=[])
    assert "menunggu jendela beli" in eng.edge_status["reason"] and len(fake_api.calls) == before
    eng.edge = replace(eng.edge, routine_sure=0.90)                      # BOT_RUTIN_PELUANG=90
    _look(eng, left=150.0)
    clock.t = ROUND + 150
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "belum cukup pasti: peluang 77.6% < 90%" in eng.edge_status["reason"]
    eng.edge = replace(eng.edge, routine_sure=0.0)
    # 30 detik terakhir: tidak membeli, tapi harga app tetap dibaca
    before = len(fake_api.calls)
    clock.t = ROUND + 280
    _look(eng, p=0.90, left=20.0, p_stress=0.85)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "di luar jendela beli" in eng.edge_status["reason"]
    assert len(fake_api.calls) > before


def test_waits_while_a_tie_is_likely(fake_api, tmp_path):
    """Harga dekat target: dilewati dan dicatat untuk "tanpa saring". Setelah menjauh, ronde yang sama tetap bisa dibeli."""
    eng, clock = _engine(fake_api, tmp_path)
    _look(eng, p_tie=0.14)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "rawan seri (peluang seri 14%), dilewati" in eng.edge_status["reason"]
    assert [r.passed for r in eng.routine.pending["BTC", ROUND]] == [("murah",)] and eng.telegram.msgs == []
    _look(eng, p_tie=0.04)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and "pakai-celah" in {k for r in eng.routine.pending["BTC", ROUND] for k in r.passed}


def test_app_already_right_means_no_purchase(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    eng.routine.weights.clear()                                          # BTC 5m: harga app sudah pas (titik awal)
    _look(eng, p=0.93)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "belum 5 poin di bawah peluang 69.0%" in eng.edge_status["reason"]
    assert eng.edge_status["app"] == pytest.approx(0.69) and eng.edge_status["ask"] == pytest.approx(0.70)
    fake_api.spread = 0.12                                               # pembeli terlalu jauh: harga app tidak jelas
    eng.routine.weights["BTC"] = GAP
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "harga app belum jelas" in eng.edge_status["reason"]


def test_own_purchases_only_hold_back(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    eng.routine.shifts["BTC"] = -0.5                                     # pembelian sendiri jauh di bawah hitungan
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "ditahan: dari hasil pembelian sendiri" in eng.edge_status["reason"]
    passed = eng.routine.pending["BTC", ROUND][0].passed
    assert passed == ("celah", "murah")                                   # adu aturan tetap mencatatnya
    eng.routine.shifts["BTC"] = 0.0
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1


def test_learns_from_rounds_it_does_not_buy(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, live=False)
    eng.routine.weights.clear()
    clock.t = ROUND + 181                                                # sisa 119 detik: waktunya dicatat
    eng._edge_scan(checks=[])
    eng._edge_scan(checks=[])
    _finish(eng, clock)
    assert [(r.market, r.learn, r.buy, r.app, r.won) for r in eng.routine.rows] == [("BTC", "acuan", "", 0.69, 1.0)]
    assert eng.sim_ledger.bets == []


def test_tie_pays_half_everywhere(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    checks = []
    eng._edge_scan(checks=checks)
    _fill(eng, checks)
    _finish(eng, clock, final=59938.99)                                  # sama persis dengan target resmi
    bet = eng.ledger.bets[0]
    assert (bet["status"], bet["pnl"]) == ("SERI", -1.5) and {r.won for r in eng.routine.rows} == {0.5}
    msg = eng.telegram.msgs[1]
    assert "SERI" in msg and "−$1.50" in msg and "KALAH" not in msg
    assert "50¢ per lembar, harga belinya 71.4¢. Kembali <code>$3.50</code> dari <code>$5.00</code>" in msg
    cheap = eng.telegram.fmt_result({**bet, "untuk_dimenangkan": 10.64, "pnl": 0.32}, None)      # di bawah 50 sen: untung
    assert "harga belinya 47.0¢" in cheap and "Untung <b>+$0.32</b>" in cheap


def test_one_buy_per_coin_per_end_time_across_durations(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    quarter = _peer(eng, fake_api, tmp_path / "15m")
    eth = _peer(eng, fake_api, tmp_path / "eth", asset="ETH", seconds=300)
    checks = []
    quarter._edge_scan(checks=checks)
    assert eng.ledger.bets[0]["durasi"] == 900 and len(fake_api.orders) == 1
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and "BTC sudah membeli di market 15m" in eng.edge_status["reason"]
    assert not eng.current.edge_done                                     # order 15m masih bisa gagal
    eth._edge_scan(checks=[])                                            # koin lain boleh
    assert len(fake_api.orders) == 2 and eng.ledger.bets[1]["aset"] == "ETH"
    fake_api.history_status = "FAILED"
    quarter._check_order(checks[0], checks)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 3 and [b["durasi"] for b in eng.ledger.bets] == [300, 300]
    assert {k[0] for k in eng.routine.pending} == {"BTC", "BTC 15m", "ETH"}


def test_hour_market_has_its_own_slot(fake_api, tmp_path):
    """1 jam membeli lebih awal (sisa 600 detik): pembeliannya tidak menghalangi 5m/15m yang selesai bersamaan."""
    eng, _ = _engine(fake_api, tmp_path)
    hour = _peer(eng, fake_api, tmp_path / "1h", seconds=3600)
    quarter = _peer(eng, fake_api, tmp_path / "15m")
    eng.routine.weights["BTC 1h"] = GAP
    hour._edge_scan(checks=[])
    eng._edge_scan(checks=[])
    assert [b["durasi"] for b in eng.ledger.bets] == [3600, 300] and len(fake_api.orders) == 2
    quarter._edge_scan(checks=[])                                        # 5m & 15m tetap satu jatah
    assert len(fake_api.orders) == 2 and "BTC sudah membeli di market 5m yang selesai" in quarter.edge_status["reason"]

    eng, _ = _engine(fake_api, tmp_path / "b")                           # 5m lebih dulu: 1 jam tidak menambah taruhan
    hour = _peer(eng, fake_api, tmp_path / "b1h", seconds=3600)
    eng.routine.weights["BTC 1h"] = GAP
    eng._edge_scan(checks=[])
    hour._edge_scan(checks=[])
    assert len(fake_api.orders) == 1 and "BTC sudah membeli di market 5m" in hour.edge_status["reason"]


def test_simulated_coin_also_buys_once_per_end_time(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path, live=False)
    quarter = _peer(eng, fake_api, tmp_path / "15m")
    quarter.edge = eng.edge
    quarter._edge_scan(checks=[])
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and len(quarter.sim_ledger.bets) == 1 and eng.sim_ledger.bets == []
    assert quarter.sim_ledger.bets[0]["sumber"] == f"simulasi-{RULE}" and eng.telegram.msgs == []


def test_daily_limits_stop_buying(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eng.ledger.settings = replace(eng.ledger.settings, batas_rugi_harian=9.0)
    eng.ledger.add_bet(ROUND - 300, "NAIK", 5.0, 7.0, now=clock.t - 300, source=RULE, order_id="x")
    eng.ledger.settle_round(ROUND - 300, 100.0, 99.0)                    # sisa batas rugi $4 < $5
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "sisa batas rugi harian $4.00" in eng.edge_status["reason"]

    eng, clock = _engine(fake_api, tmp_path / "target")
    eng.ledger.settings = replace(eng.ledger.settings, target_harian=1.0)
    eng.ledger.add_bet(ROUND - 300, "NAIK", 5.0, 7.0, now=clock.t - 300, source=RULE, order_id="x")
    eng.ledger.settle_round(ROUND - 300, 99.0, 100.0)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "target harian $1.00 tercapai" in eng.edge_status["reason"]


def test_never_above_maximum_stake(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path, routine_stake=50.0)
    eng._edge_scan(checks=[])
    assert eng.ledger.bets[0]["jumlah"] == 5.0                           # taruhan maks akun tetap berlaku


def test_unfilled_order_is_retried_without_a_message(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    fake_api.history_status = "FAILED"
    checks = []
    eng._edge_scan(checks=checks)
    eng._check_order(checks[0], checks)
    assert eng.ledger.bets == [] and not eng.current.edge_done and eng.current.order_retries == 1
    fake_api.history_status = "FILLED"
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 2 and len(eng.ledger.bets) == 1
    assert eng.telegram.msgs == []                                       # tidak terisi = bukan pembelian
    _fill(eng, checks)
    assert len(eng.telegram.msgs) == 1 and "BELI" in eng.telegram.msgs[0]
    _finish(eng, clock)
    assert sorted(r.buy for r in eng.routine.rows if r.buy) == ["asli", "gagal"]
    assert eng.routine_info()["failed"] == 1


def test_no_retry_in_the_last_half_minute(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    fake_api.history_status = "FAILED"
    checks = []
    eng._edge_scan(checks=checks)
    clock.t = ROUND + 275
    eng._check_order(checks[0], checks)
    assert eng.current.edge_done and eng.current.order_retries == 0 and eng.telegram.msgs == []


def test_cancelled_when_probability_drops_before_sending(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    real_quote, drop = eng.trader.api.quote, 0.04

    def quote(*a, **kw):                                                 # harga jatuh selama meminta quote
        _look(eng, p=0.80 - drop)
        return real_quote(*a, **kw)

    eng.trader.api.quote = quote
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and not eng.current.edge_done
    assert "sebelum order dikirim" in eng.edge_status["reason"] and eng.edge_misses == {"turun": 1}
    drop = 0.02
    _look(eng)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1


def test_restart_mid_round_does_not_buy_twice(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eng.ledger.add_bet(ROUND, "NAIK", 5.0, 7.0, now=clock.t - 20, source=RULE, order_id="lama")
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.current.edge_done


def test_not_enough_liquidity_is_skipped_not_shrunk(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    fake_api.liquidity = 4.5
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.ledger.bets == [] and "likuiditas" in eng.edge_status["reason"]


def _strong_engine(fake_api, tmp_path, p=0.90, price=0.80, **kw):
    eng, clock = _engine(fake_api, tmp_path, price=price)
    eng.edge = replace(STRONG, **kw).for_duration(300)
    _look(eng, p, p_stress=0.78, p_wild=0.86)
    return eng, clock


def test_engine_stress_probability_with_and_without_the_reserve(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    eng.step()
    view = eng.edge_view
    assert view.side == "NAIK" and 0.5 < view.p_stress < view.p_wild <= view.p_side


def test_strong_rule_end_to_end(fake_api, tmp_path):
    eng, clock = _strong_engine(fake_api, tmp_path)
    checks = []
    eng._edge_scan(checks=checks)
    bet = eng.ledger.bets[0]
    assert (bet["sumber"], bet["jumlah"], bet["sisi"]) == (STRONG_RULE, 5.0, "NAIK") and len(fake_api.orders) == 1
    assert (eng.edge_status["p_stress"], eng.edge_status["q"]) == (0.86, None)
    eng._edge_scan(checks=checks)                                         # satu pembelian per ronde
    assert len(fake_api.orders) == 1 and eng.edge_status["reason"] == "sudah membeli di ronde ini"
    _fill(eng, checks, shares=6.2)
    assert len(eng.telegram.msgs) == 1 and "BELI" in eng.telegram.msgs[0] and "peluang 90.0%" in eng.telegram.msgs[0]
    _finish(eng, clock)
    assert eng.ledger.bets[0]["status"] == "MENANG" and "MENANG!" in eng.telegram.msgs[1]
    assert [(r.learn, r.buy) for r in eng.routine.rows if r.buy] == [("", "asli")]    # peluang gabungan tidak dikoreksi
    info = eng.routine_info()
    assert info["learn"] is None and info["live"]
    text = format_status({**eng.snapshot(full=True), "assets": [{"label": eng.label, "routine": info}]})
    assert "🔁 Mode Rutin: beli $5.00 di 3 menit terakhir bila arahnya sudah kuat" in text and "Belajar" not in text
    assert "BTC 5m 💰 24 jam: 1 beli · 1/0" in text


def test_strong_rule_waits_until_the_direction_is_strong(fake_api, tmp_path):
    eng, clock = _strong_engine(fake_api, tmp_path, p=0.79)
    eng._edge_scan(checks=[])
    assert eng.edge_status["reason"] == "arah belum kuat: peluang model 79.0% < 85%" and "ask" not in eng.edge_status
    _look(eng, 0.84, p_wild=0.82)
    fake_api.price = 0.75
    eng._edge_scan(checks=[])                                             # harga app dibaca, tapi belum dibeli
    assert "peluang model 84.0% < 85%" in eng.edge_status["reason"] and eng.edge_status["ask"] == pytest.approx(0.75)
    assert [r.passed for r in eng.routine.pending["BTC", ROUND]] == [("kuat80",)] and fake_api.orders == []
    clock.t = ROUND + 100                                                 # sisa 200 detik: belum 3 menit terakhir
    _look(eng, 0.95, left=200.0, p_wild=0.92)
    before = len(fake_api.calls)
    eng._edge_scan(checks=[])
    assert "menunggu jendela beli (sisa <= 180 dtk)" in eng.edge_status["reason"] and len(fake_api.calls) == before


def test_strong_rule_cancels_only_below_the_price(fake_api, tmp_path):
    """Batal sebelum dikirim hanya bila peluang terbarunya sudah di bawah harga yang dilihat."""
    eng, _ = _strong_engine(fake_api, tmp_path)
    real_quote, fresh = eng.trader.api.quote, 0.79

    def quote(*a, **kw):                                                  # peluang berubah selama meminta quote
        _look(eng, p=fresh)
        return real_quote(*a, **kw)

    eng.trader.api.quote = quote
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and not eng.current.edge_done and eng.edge_misses == {"turun": 1}
    assert "peluang turun 90.0% -> 79.0% sebelum order dikirim" in eng.edge_status["reason"]
    fresh = 0.81                                                          # turun 9 poin, tapi masih di atas harganya
    _look(eng, 0.90, p_wild=0.86)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1


def test_strong_rule_retries_until_the_last_seconds(fake_api, tmp_path):
    for second, again in ((275, True), (287, True), (289, False)):
        eng, clock = _strong_engine(fake_api, tmp_path / str(second))
        fake_api.history_status = "FAILED"
        checks = []
        eng._edge_scan(checks=checks)
        clock.t = ROUND + second
        eng._check_order(checks[0], checks)
        assert (not eng.current.edge_done, eng.current.order_retries) == (again, int(again)), second
        assert eng.telegram.msgs == []


def test_simulation_is_silent_and_stocks_never_real(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, live=False)
    assert eng.edge_mode() == "simulasi"
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.sim_ledger.bets[0]["sumber"] == f"simulasi-{RULE}"
    assert eng.sim_ledger.bets[0]["jumlah"] == 5.0 and eng.ledger.bets == []
    _finish(eng, clock)
    assert eng.sim_ledger.bets[0]["status"] == "MENANG" and eng.telegram.msgs == []
    assert eng.routine_info()["live"] is False and eng.routine_info()["sim"]["wins"] == 1

    eng, _ = _engine(fake_api, tmp_path / "koin")
    eng.asset, eng.market = "BNB", "BNB-15m"                              # tidak ada di BOT_EDGE_NYATA_ASET
    assert eng.routine_on and eng.edge_mode() == "simulasi"
    eng.edge = replace(eng.edge, live_assets=("BNB-5M",))
    assert eng.edge_mode() == "simulasi"
    eng.market = "BNB-5m"
    assert eng.edge_mode() == "nyata"
    eng, _ = _engine(fake_api, tmp_path / "saham")
    eng.relative = True                                                   # saham & emas: Edge scan, simulasi
    assert not eng.routine_on and eng.edge_mode() == "simulasi" and eng.routine_info() is None


def test_brake_counts_all_real_markets_and_tells_once(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eth = _peer(eng, fake_api, tmp_path / "eth", asset="ETH", seconds=300)
    for e in (eng, eth):
        e._edge_scan(checks=[])                                           # rem lepas: diketahui
        e.current.edge_done = False
    t0 = clock.t - 86400
    eng.ledger.bets[:] = sorted(_bets(33, 17, start=t0) + _bets(32, 18, start=t0, asset="ETH"), key=lambda b: b["waktu"])
    eng.ledger.version += 1
    assert eng.edge_mode() == eth.edge_mode() == "simulasi" and "65/35" in eth.mode_note()
    fake_api.orders.clear()
    for e in (eng, eth, eng, eth):
        e._edge_scan(checks=[])
    assert fake_api.orders == [] and len(eng.sim_ledger.bets) == len(eth.sim_ledger.bets) == 1
    assert len(eng.telegram.msgs) == 1 and "REM OTOMATIS" in eng.telegram.msgs[0] and "BTC + ETH" in eng.telegram.msgs[0]
    # simulasi pulih -> uang asli jalan lagi di semua market
    eth.sim_ledger.bets[:] = _bets(140, 10, start=t0 + 40_000, source=f"simulasi-{RULE}", asset="ETH")
    eth.sim_ledger.version += 1
    assert eng.edge_mode() == eth.edge_mode() == "nyata"
    for e in (eng, eth):
        e._edge_scan(checks=[])
    assert len(eng.telegram.msgs) == 2 and "JALAN LAGI" in eng.telegram.msgs[1]


def test_bets_of_earlier_rules_do_not_trigger_the_brake(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eng.ledger.bets[:] = _bets(40, 60, start=clock.t - 86400, source="edge-rutin-searah")
    eng.ledger.version += 1
    assert eng.edge_mode() == "nyata" and eng.routine_info()["real"]["bought"] == 0


def test_hourly_digest_option(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, routine_digest=True)
    checks = []
    eng._edge_scan(checks=checks)
    _fill(eng, checks)
    _finish(eng, clock)
    assert eng.telegram.msgs == []                                        # masuk ringkasan
    eng.ledger.bets.clear()
    hour = ROUND // 3600 * 3600
    clock.t = hour + 1800
    eng._digest_hour = None
    eng._routine_digest()                                                 # bot baru menyala: belum ada kabar
    for b in _bets(5, 1, start=hour):
        eng.ledger.add_bet(b["ronde_mulai_epoch"], b["sisi"], 5.0, b["untuk_dimenangkan"], now=b["waktu"],
                           source=RULE, order_id="x")
        eng.ledger.settle_round(b["ronde_mulai_epoch"], 100.0, 101.0 if b["status"] == "MENANG" else 99.0)
    eng.ledger.add_bet(hour, "NAIK", 10.0, 12.0, now=hour, source="edge", order_id="lama")   # bukan rutin
    eng.routine.rows.append(Row(hour, hour, "BTC", "NAIK", 100, 0.80, 0.70, 0.69, 0.78, "order", buy="gagal", won=1.0))
    clock.t = hour + 3600 + 60
    eng._routine_digest()
    assert eng.telegram.msgs == []                                        # hasil ronde terakhir ditunggu
    clock.t = hour + 3600 + 121
    eng._routine_digest()
    eng._routine_digest()
    assert len(eng.telegram.msgs) == 1
    msg = eng.telegram.msgs[0]
    assert "TARUHAN RUTIN" in msg and "5 menang / 1 kalah dari 6 taruhan" in msg and "1 order gagal" in msg
    assert msg.count("🔴") == 1 and "Total PnL" in msg
    clock.t = hour + 7200 + 121
    eng._routine_digest()
    assert len(eng.telegram.msgs) == 1                                    # jam tanpa taruhan: diam


def test_api_error_reported_once_per_hour(fake_api, tmp_path):
    from btc5m_bot.autotrade import AutoTradeError

    eng, _ = _engine(fake_api, tmp_path)

    def broken(*a, **kw):
        raise AutoTradeError("Insufficient balance")

    eng.trader.api.place = broken
    eng._edge_scan(checks=[])
    eng.current.edge_done = False
    eng._edge_scan(checks=[])
    assert len(eng.telegram.msgs) == 1 and "Insufficient balance" in eng.telegram.msgs[0]
    assert eng.ledger.bets == []


# ---------------------------------------------------------------------- pengiriman Telegram
class _Resp:
    def __init__(self, code, **data):
        self.status_code, self.text, self._data = code, "", {"ok": code == 200, **data}
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self._data


def _sender(monkeypatch, answers):
    """Telegram dengan jawaban berurutan (angka = kode HTTP, Exception = jaringan putus)."""
    sent, waits, errors = [], [], []

    class Session:
        def post(self, url, json=None, timeout=None):
            answer = answers.pop(0) if answers else 200
            if isinstance(answer, Exception):
                raise answer
            if answer == 200:
                sent.append(json["text"])
            return answer if isinstance(answer, _Resp) else _Resp(answer)

    monkeypatch.setattr(T.time, "sleep", waits.append)
    return T.Telegram("1:x", "5", session=Session(), on_error=errors.append), sent, waits, errors


def _drain(tg):
    worker = tg._worker
    if worker is not None:
        worker.join(5)
    assert tg._worker is None


def test_purchase_messages_survive_network_trouble_in_order(monkeypatch):
    tg, sent, waits, errors = _sender(monkeypatch, [ConnectionError("putus"), 502,
                                                    _Resp(429, parameters={"retry_after": 40})])
    for i in range(5):
        tg.send(f"beli {i}")
    _drain(tg)
    assert sent == [f"beli {i}" for i in range(5)] and waits == [2, 5, 40.0] and errors == []
    tg.send("lagi")                                                       # pengirim baru setelah antrean kosong
    _drain(tg)
    assert sent[-1] == "lagi" and tg.sent == 6 and tg.failed == 3


def test_gives_up_only_when_useless(monkeypatch):
    tg, sent, waits, errors = _sender(monkeypatch, [400, 200])
    tg.send("rusak")
    tg.send("baik")
    _drain(tg)
    assert sent == ["baik"] and waits == [] and len(errors) == 1 and "HTTP 400" in errors[0]
    tg, sent, waits, errors = _sender(monkeypatch, [500] * 6)
    tg.send("server mati")
    _drain(tg)
    assert waits == list(T.RETRY_WAITS) and len(errors) == 1 and sent == []


# ---------------------------------------------------------------------- laporan & buku taruhan
def test_ledger_summary_cache_always_fresh(tmp_path):
    led = Ledger(str(tmp_path))
    now = ROUND + 1000.0
    before = led.summary(420, now=now)
    before.pop("recent")                                                  # pemanggil boleh mengubah salinannya
    assert led.summary(420, now=now)["recent"] == [] and led.summary(420, now=now)["live_for"] is None
    bet = led.add_bet(ROUND, "NAIK", 2.0, 2.1, now=now, source="edge-rutin")
    assert led.summary(420, now=now)["open_amount"] == 2.0
    assert led.summary(420, now=now + 60)["live_for"] == 60.0             # waktu berjalan ikut diperbarui
    led.settle_round(ROUND, 100.0, 101.0)
    assert led.summary(420, now=now)["wins"] == 1
    assert led.summary(420, now=now + 86400)["pnl_today"] == 0.0          # ganti hari
    led.settings = replace(led.settings, modal_awal=500.0)
    assert led.summary(420, now=now)["balance"] == pytest.approx(500.10)
    led.delete_bet(bet["id"])
    assert led.summary(420, now=now)["wins"] == 0
    assert led.recent_bets("edge-rutin", "BTC", 300, 0) == []


def test_sim_report_keeps_routine_apart(tmp_path):
    bets = _bets(30, 1, source=f"simulasi-{RULE}") + _bets(3, 1, start=ROUND + 90_000, source="simulasi-edge")
    rep = sim_report(bets, ROUND + 100_000, 0)
    assert rep["routine"]["rounds"] == 31 and rep["total"]["rounds"] == 4 and rep["count"] == 35
    assert [m["label"] for m in rep["markets"]] == ["BTC 5m", "BTC 5m rutin"]


def test_cli_report_strong_rule(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("BOT_RUTIN_ATURAN", raising=False)
    for k, v in {"BOT_RUTIN": "ya", "BOT_EDGE_NYATA": "ya", "BOT_EDGE_NYATA_ASET": "BTC-5M,BTC-15M"}.items():
        monkeypatch.setenv(k, v)
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 5.0, 6.4, now=ROUND + 200, source=STRONG_RULE, order_id="x", duration=300)
    led.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source=RULE, order_id="y", asset="BNB", duration=300)
    led.settle_round(ROUND, 100.0, 101.0, asset="BTC", duration=300)
    led.settle_round(ROUND, 100.0, 99.0, asset="BNB", duration=300)
    assert main(["rutin", "--data", str(tmp_path), "--env-file", str(tmp_path / "tidak-ada"), "--jam", "0"]) == 0
    out = capsys.readouterr().out
    assert "aturan: arah kuat, model ≥85%" in out and "UANG ASLI: 1 pembelian" in out and "hasil +$1.40" in out
    assert "aturan lain: 0/1 · −$5.00" in out and "dipakai di: BTC 5m, BTC 15m" in out and "Belajar" not in out
    assert max(len(x) for x in out.splitlines()) <= 44


def test_cli_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BOT_RUTIN", "ya")
    monkeypatch.setenv("BOT_RUTIN_ATURAN", "celah")
    monkeypatch.setenv("BOT_EDGE_NYATA", "ya")
    monkeypatch.setenv("BOT_EDGE_NYATA_ASET", "BNB-5M")
    args = ["rutin", "--data", str(tmp_path), "--env-file", str(tmp_path / "tidak-ada"), "--jam", "0"]
    assert main(args) == 0 and "Belum ada catatan" in capsys.readouterr().out
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source=RULE, order_id="x", asset="BNB", duration=300)
    led.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source="edge-rutin-searah", order_id="y", asset="ETH", duration=900)
    led.settle_round(ROUND, 100.0, 101.0, asset="BNB", duration=300)
    led.settle_round(ROUND, 100.0, 99.0, asset="ETH", duration=900)
    sim = Ledger(str(tmp_path / "simulasi-bnb-15m"))
    sim.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source=f"simulasi-{RULE}", asset="BNB", duration=900)
    sim.settle_round(ROUND, 100.0, 99.0, asset="BNB", duration=900)
    book = RoutineBook(str(tmp_path / R.FILE))
    book.see("BNB", ROUND, "NAIK", 118, 0.80, 0.70, 0.69, 0.78, {"pakai-celah", "celah7"}, ROUND + 182)
    book.settle("BNB", ROUND, "NAIK", ROUND + 300)
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "UANG ASLI: 1 pembelian" in out and "1 menang / 0 kalah" in out and "hasil +$2.00" in out
    assert "aturan lain: 0/1 · −$5.00" in out and "dipakai di: BNB 5m" in out and "Belajar BNB 5m" in out
    assert "SIMULASI: 1 pembelian" in out and "BNB 15m" in out and "1 catatan ronde" in out
    assert "dipakai ◀" in out and "rem otomatis" not in out and max(len(x) for x in out.splitlines()) <= 44
