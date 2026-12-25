"""Mode Rutin (BOT_RUTIN): taruhan kecil tetap di hampir setiap ronde 5 menit kripto, dua jalur harga."""
import csv
import random
from dataclasses import replace

import pytest

from btc5m_bot import routine as R
from btc5m_bot.cli import main
from btc5m_bot.edge import EdgeSettings, EdgeView, assess_routine, precheck_routine, with_fee
from btc5m_bot.learning import expit, logit
from btc5m_bot.ledger import Ledger
from btc5m_bot.model import MinuteVol, calibrated_sigma, prob_up
from btc5m_bot.routine import RoutineBook, Row, brake, format_routine, market_report, trial_table
from btc5m_bot.simlog import sim_report
from btc5m_bot.status import format_status

ROUND = 1796190300
MODE = EdgeSettings(live=True, routine_mode=True)


def _view(p=0.97, left=50.0, **kw):
    base = dict(round_start=ROUND, round_end=ROUND + 300, left=left, side="NAIK", p_side=p, p_stress=0.9,
                momentum_z=0.0, price=60100.0, strike=60000.0, official_strike=True, live_price=True)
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
def test_rule_buys_only_likely_side_at_fair_price():
    ok = assess_routine(_view(), 0.95, 0.965, MODE)
    assert ok.ok and ok.limit_price == pytest.approx(0.965)             # sisa < 60 detik: tanpa selisih
    assert "belum cukup yakin" in assess_routine(_view(), 0.90, 0.939, MODE).reason
    assert "kemahalan" in assess_routine(_view(), 0.965, 0.965, MODE).reason    # biaya membuatnya rugi
    assert "terlalu tipis" in assess_routine(_view(), 0.985, 0.995, MODE).reason
    assert "belum seyakin model" in assess_routine(_view(), 0.80, 0.95, MODE).reason
    assert "arah belum jelas" in assess_routine(_view(p=0.80), 0.90, 0.95, MODE).reason
    assert "tidak ada penjual" in assess_routine(_view(), None, 0.0, MODE).reason
    assert "bergerak cepat" in assess_routine(_view(momentum_z=-3.0), 0.95, 0.97, MODE).reason
    # awal jendela: diminta selisih 2 poin, turun lurus sampai sisa 60 detik
    assert assess_routine(_view(left=179), 0.945, 0.965, MODE).ok is False
    assert assess_routine(_view(left=179), 0.94, 0.965, MODE).limit_price == pytest.approx(0.945, abs=2e-4)
    assert assess_routine(_view(left=120), 0.94, 0.965, MODE).limit_price == pytest.approx(0.955)


def test_rule_gain_path_needs_proven_margin():
    """Harga yang untungnya 40-60% bila menang: dibeli hanya bila peluangnya jelas di atas harga."""
    view = _view(p=0.70)
    assert with_fee(0.66) == pytest.approx(0.669, abs=1e-3)               # untung ±49% bila menang
    ok = assess_routine(view, 0.66, 0.72, MODE)
    assert ok.ok and "untung 49% bila menang" in ok.reason and ok.limit_price == pytest.approx(0.69)
    assert assess_routine(view, 0.66, 0.90, MODE).limit_price == pytest.approx(1 / 1.4)     # untung tetap >= 40%
    assert "belum 3 poin di atas harga" in assess_routine(view, 0.66, 0.69, MODE).reason
    assert "masih belajar" in assess_routine(view, 0.66, 0.90, MODE, gain_wait="masih belajar (1/400)").reason
    assert "bergerak cepat" in assess_routine(_view(p=0.70, momentum_z=-3), 0.66, 0.90, MODE).reason
    for ask in (0.60, 0.72, 0.80):                                        # untung di luar 40-60%
        assert not assess_routine(view, ask, 0.99, MODE).ok
    assert "arah belum jelas" in assess_routine(_view(p=0.59), 0.66, 0.90, MODE).reason
    off = replace(MODE, routine_gain_min=0.0, routine_gain_max=0.0)
    assert not assess_routine(_view(), 0.66, 0.99, off).ok and off.gain_text == ""
    assert MODE.gain_text == "40–60%"


def test_precheck_saves_order_book_reads():
    assert precheck_routine(_view(), MODE) is None
    assert "di luar jendela" in precheck_routine(_view(left=200), MODE)
    assert "di luar jendela" in precheck_routine(_view(left=5), MODE)
    assert "target resmi" in precheck_routine(_view(official_strike=False), MODE)
    assert "WebSocket" in precheck_routine(_view(live_price=False), MODE)
    assert precheck_routine(_view(p=0.65), MODE) is None
    assert "arah belum jelas" in precheck_routine(_view(p=0.55), MODE)
    assert "arah belum jelas" in precheck_routine(_view(p=0.80), replace(MODE, routine_gain_max=0.0))


def test_fee_default_is_two_percent():
    assert with_fee(0.9) == pytest.approx(0.9036) == with_fee(0.9, 200)
    assert with_fee(0.9, 0) == 0.9


def test_env(monkeypatch):
    for k in ("BOT_RUTIN", "BOT_RUTIN_TARUHAN", "BOT_RUTIN_PELUANG", "BOT_RUTIN_HARGA_MAKS", "BOT_RUTIN_TELEGRAM",
              "BOT_RUTIN_UNTUNG"):
        monkeypatch.delenv(k, raising=False)
    s = EdgeSettings.from_env()
    assert (s.routine_mode, s.routine_stake, s.routine_prob, s.routine_max_price, s.routine_digest) == \
        (False, 2.0, 0.94, 0.98, True)
    for k, v in {"BOT_RUTIN": "ya", "BOT_RUTIN_TARUHAN": "3", "BOT_RUTIN_PELUANG": "0.96",
                 "BOT_RUTIN_HARGA_MAKS": "0.97", "BOT_RUTIN_TELEGRAM": "semua"}.items():
        monkeypatch.setenv(k, v)
    s = EdgeSettings.from_env()
    assert (s.routine_mode, s.routine_stake, s.routine_prob, s.routine_max_price, s.routine_digest) == \
        (True, 3.0, 0.96, 0.97, False)
    for text, want in {"40-60": (0.4, 0.6), "50–80%": (0.5, 0.8), "80-50": (0.5, 0.8), "tidak": (0.0, 0.0),
                       "ngawur": (0.4, 0.6), "50": (0.4, 0.6), "1-2": (0.4, 0.6), "10-500": (0.35, 1.0)}.items():
        monkeypatch.setenv("BOT_RUTIN_UNTUNG", text)
        s = EdgeSettings.from_env()
        assert (s.routine_gain_min, s.routine_gain_max) == want, text


# ---------------------------------------------------------------------- catatan & belajar
def _learn(book, model, market, rounds=2500, asset="BTC", buy=False, seed=3, gain=False):
    """Pasar buatan: peluang nyata = campuran model & harga app. ``buy``: ronde yang kalah lebih sering terisi.
    ``gain``: di harga jalur untung besar."""
    rnd = random.Random(seed)
    for i in range(rounds):
        start = ROUND + i * 300
        p, ask = ((rnd.uniform(0.60, 0.80), rnd.uniform(0.62, 0.70)) if gain
                  else (rnd.uniform(0.88, 0.99), rnd.uniform(0.86, 0.98)))
        won = rnd.random() < expit(model * logit(p) + market * logit(ask))
        book.see(asset, start, "NAIK", 100, p, ask, book.prob(asset, p, ask), {"90"}, start + 200, gain)
        if buy and rnd.random() < (0.5 if won else 1.0):
            book.order(asset, start, "NAIK", 100, p, ask, book.prob(asset, p, ask, real=True), "asli", start + 200)
        book.last_fit = start + 1e9                       # belajar dipanggil sendiri di bawah
        book.settle(asset, start, "NAIK" if won else "TURUN", start + 300)
    book.refit(ROUND + rounds * 300)


def test_learns_who_knows_more_model_or_app():
    fresh = RoutineBook()
    assert fresh.prob("BTC", 0.97, 0.93) == pytest.approx(expit((logit(0.97) + logit(0.93)) / 2))
    smart_app, smart_model = RoutineBook(), RoutineBook()
    _learn(smart_app, 0.0, 1.0)
    _learn(smart_model, 1.0, 0.0)
    # model yakin 98% tapi harga app 90%: bot percaya yang terbukti lebih tahu
    assert smart_app.prob("BTC", 0.98, 0.90) < 0.93 < fresh.prob("BTC", 0.98, 0.90) \
        < smart_model.prob("BTC", 0.98, 0.90)
    assert smart_app.prob("ETH", 0.98, 0.90) == pytest.approx(smart_app.prob("BTC", 0.98, 0.90), abs=0.02)


def test_each_path_learns_on_its_own_and_waits_for_enough_rows():
    book = RoutineBook()
    even = expit((logit(0.80) + logit(0.66)) / 2)
    _learn(book, 1.0, 0.0, rounds=R.MIN_FIT // 2 - 50, gain=True)         # 1-2 catatan per ronde
    assert book.params == {} and book.prob("BTC", 0.80, 0.66) == pytest.approx(even)
    assert f"/{R.MIN_FIT} catatan" in book.gain_wait() and book.count[R.GAIN] < R.MIN_FIT
    _learn(book, 1.0, 0.0, rounds=2500, gain=True)
    assert book.gain_wait() == "" and book.prob("BTC", 0.80, 0.66) > even + 0.03
    # jalur hampir pasti belum punya catatan: tetap titik awalnya
    assert book.prob("BTC", 0.97, 0.93) == pytest.approx(expit((logit(0.97) + logit(0.93)) / 2))
    assert (R.SURE, "BTC") not in book.params


def test_real_orders_learn_from_filled_orders():
    book = RoutineBook()
    _learn(book, 0.5, 0.5, rounds=1000, buy=True)
    assert book.prob("BTC", 0.96, 0.95, real=True) < book.prob("BTC", 0.96, 0.95) - 0.01
    assert book.prob("ETH", 0.96, 0.95, real=True) == book.prob("ETH", 0.96, 0.95)     # belum pernah beli


def test_rows_once_per_threshold_saved_and_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "MIN_FIT", 1)
    path = str(tmp_path / "rutin.csv")
    book = RoutineBook(path)
    book.see("BTC", ROUND, "NAIK", 170, 0.68, 0.66, 0.67, set(), ROUND + 130, gain=True)
    book.see("BTC", ROUND, "NAIK", 169, 0.68, 0.66, 0.67, set(), ROUND + 131, gain=True)   # sudah tercatat
    book.see("BTC", ROUND, "NAIK", 165, 0.80, 0.66, 0.73, {"u"}, ROUND + 135, gain=True)
    book.see("BTC", ROUND, "NAIK", 150, 0.93, 0.90, 0.916, {"90"}, ROUND + 150)
    book.see("BTC", ROUND, "NAIK", 149, 0.93, 0.90, 0.916, {"90"}, ROUND + 151)            # sudah tercatat
    book.see("BTC", ROUND, "NAIK", 100, 0.97, 0.95, 0.961, {"90", "94"}, ROUND + 200)
    row = book.order("BTC", ROUND, "NAIK", 100, 0.97, 0.95, 0.961, "asli", ROUND + 200)
    row.buy = "gagal"                                                                # order tidak terisi
    book.order("BTC", ROUND, "NAIK", 90, 0.97, 0.95, 0.961, "asli", ROUND + 210)
    book.settle("BTC", ROUND, "NAIK", ROUND + 300)
    book.see("BTC", ROUND + 300, "TURUN", 100, 0.97, 0.95, 0.96, {"94"}, ROUND + 500)
    book.settle("BTC", ROUND + 300, None, ROUND + 600)                               # seri: dibuang
    again = RoutineBook(path)
    assert [(r.learn, r.passed, r.buy, r.won) for r in again.rows] == [
        (("u",), (), "", True), (("u3",), ("u",), "", True), (("90",), ("90",), "", True),
        (("95",), ("94",), "", True), ((), (), "gagal", True), ((), (), "asli", True)]
    assert again.failed(ROUND, ROUND + 300) == 1 and again.failed(ROUND + 300, ROUND + 600) == 0
    assert again.params.keys() == {("pasti", "semua"), ("pasti", "BTC"), ("pasti", "BTC:asli"),
                                   ("untung", "semua"), ("untung", "BTC")}
    assert again.count == {"pasti": 2, "untung": 2}


def test_broken_lines_skipped_and_big_file_trimmed_only_by_bot(tmp_path, monkeypatch):
    path = tmp_path / "rutin.csv"
    book = RoutineBook(str(path))
    for i in range(30):
        book.order("BTC", ROUND + i * 300, "NAIK", 60, 0.97, 0.95, 0.96, "simulasi", ROUND + i * 300)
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


def _bets(wins, losses, price=0.95, start=ROUND, source="edge-rutin", order=None):
    rnd = random.Random(1)
    results = order if order is not None else [True] * wins + [False] * losses
    if order is None:
        rnd.shuffle(results)
    return [{"id": i, "waktu": start + i * 300, "ronde_mulai_epoch": start + i * 300, "sisi": "NAIK", "jumlah": 2.0,
             "untuk_dimenangkan": round(2 / price, 2), "status": "MENANG" if w else "KALAH", "aset": "BTC",
             "pnl": round(2 / price - 2, 2) if w else -2.0, "durasi": 300, "sumber": source}
            for i, w in enumerate(results)]


def test_brake_only_on_clear_losses_with_hysteresis():
    assert brake(_bets(80, 15), False) == ""                       # belum 100 taruhan
    assert brake(_bets(190, 10), False) == ""                      # impas
    bad = brake(_bets(180, 20), False)                             # menang 90% di harga 95¢
    assert "180/20" in bad and "istirahat" in bad
    between = _bets(185, 15)                                       # z antara -1,5 dan -1
    assert brake(between, False) == "" and brake(between, True) != ""
    assert brake(_bets(200, 0), True) == ""


def test_trial_table_and_report():
    rows = [Row(ROUND + i * 300, ROUND + i * 300, "BTC", "NAIK", 60, 0.97, 0.95, 0.96, passed=("90", "94"),
                buy="simulasi", won=i % 20 != 0) for i in range(40)]
    rows += [Row(ROUND + i * 300, ROUND + i * 300, "BTC", "NAIK", 160, 0.70, 0.66, 0.70, learn=("u",),
                 passed=("u",) if i < 3 else (), won=i % 2 == 0) for i in range(10)]
    table = {t["at"]: t for t in trial_table(rows, 2.0)}
    assert table["90"]["rounds"] == 40 and table["90"]["wins"] == 38 and table["96"]["rounds"] == 0
    assert table["94"]["pnl"] == pytest.approx(38 * (2 / with_fee(0.95) - 2) - 4, abs=0.01)
    assert (table["u"]["rounds"], table["u"]["wins"]) == (3, 2)
    assert (table["semua u"]["rounds"], table["semua u"]["wins"]) == (10, 5)
    book = RoutineBook()
    book.rows = rows
    sim = _bets(38, 2)
    rep = market_report(book, "BTC", [], sim, ROUND + 40 * 300, 24, 2.0, False)
    assert rep["rounds"] == 40 and rep["sim"]["bought"] == 40 and rep["sim"]["losses"] == 2
    assert rep["expected"] == pytest.approx(0.96) and rep["actual"] == pytest.approx(0.95)
    text = format_routine([rep], 0.94, "25-12 13:00", "40–60%")
    assert "dibeli 40 dari 40 ronde (100%)" in text and "38 menang / 2 kalah" in text and "≥ 94%" in text
    assert "masih belajar (0/400 catatan)" in " ".join(text.split()) and "untung*" in text
    assert max(len(line) for line in text.splitlines()) <= 44
    assert "untung" not in format_routine([rep], 0.94, "25-12 13:00")              # jalurnya mati
    book.params["untung", "semua"] = (0.0, 0.5, 0.5)
    sim[0]["sumber"] = sim[1]["sumber"] = "simulasi-edge-rutin-untung"
    rep = market_report(book, "BTC", [], sim, ROUND + 40 * 300, 24, 2.0, False)
    assert rep["gain"]["bought"] == 2 and "jalur untung 40–60%: 2 taruhan" in format_routine([rep], .94, "", "40–60%")


# ---------------------------------------------------------------------- engine + API tiruan
def _engine(fake_api, tmp_path, mode="nyata", live=True, price=0.95, **kw):
    from test_autotrade import CaptureTelegram, _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode=mode, live=live)
    eng.edge = replace(MODE, live=live, **kw)
    # seperti akun di VPS: taruhan $2-$10, untung minimal $2, batas rugi harian $40, target $50
    eng.ledger.settings = replace(eng.ledger.settings, taruhan_min=2.0, taruhan_maks=10.0, untung_min=2.0,
                                  batas_rugi_harian=40.0, target_harian=50.0)
    eng.sim_ledger.settings = eng.ledger.settings
    eng.telegram = CaptureTelegram()
    fake_api.price = price
    fake_api.orders.clear()
    fake_api.quotes.clear()
    return eng, clock


def _finish(eng, clock, final=60088.99):
    """Selesaikan ronde berjalan (menang untuk NAIK bila ``final`` di atas target)."""
    end = eng.current.end
    clock.t = end + 3
    eng.step()
    eng.pending[0].final_api = final
    clock.t = end + 5
    eng.step()


def test_buys_fixed_two_dollars_once_per_round(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    assert eng.routine_on and eng.edge_mode() == "nyata" and eng.mode_note() == ""
    checks, events = [], []
    eng.add_listener(events.append)
    eng._edge_scan(checks=checks)
    bet = eng.ledger.bets[0]
    assert (bet["sumber"], bet["jumlah"], bet["sisi"]) == ("edge-rutin", 2.0, "NAIK")
    assert len(fake_api.orders) == 1 and len(fake_api.quotes) == 1        # satu quote: order lebih cepat
    assert fake_api.quotes[0] > 100                                      # toleransi selebar ruang ke batas
    assert checks[0][4]["tier"] == "rutin" and eng.current.edge_done
    assert any("ORDER DIKIRIM RUTIN BTC 5m NAIK $2.00" in e["message"] for e in events)
    eng._edge_scan(checks=checks)                                        # tetap satu taruhan per ronde
    assert len(fake_api.orders) == 1 and eng.edge_status["reason"] == "sudah membeli di ronde ini"
    # terisi: tidak ada pesan per taruhan (masuk ringkasan tiap jam)
    checks[0][3] = 0
    eng._check_order(checks[0], checks)
    _finish(eng, clock)
    assert eng.ledger.bets[0]["status"] == "MENANG" and eng.telegram.msgs == []
    kinds = {(r.buy, r.won) for r in eng.routine.rows}
    assert ("asli", True) in kinds and any(r.learn for r in eng.routine.rows)
    text = format_status({**eng.snapshot(full=True), "assets": [{"label": eng.label, "routine": eng.routine_info()}]})
    assert "🔁 Mode Rutin: beli $2.00" in text and "BTC 5m 💰 24 jam: dibeli 1 dari 1 ronde · 1/0" in text
    assert "atau untung 40–60% bila peluang ≥ harga + 3 poin" in text and "masih belajar (0/400 catatan)" in text
    assert "Pengaturan: taruhan $2.00 tetap" in text


def test_gain_path_buys_only_after_learning(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, price=0.66)
    eng.edge_view = replace(eng.edge_view, p_side=0.85)
    eng._edge_scan(checks=[])                                            # untung ±49%, tapi belum cukup belajar
    assert fake_api.orders == [] and "masih belajar (0/400 catatan)" in eng.edge_status["reason"]
    assert [r.learn for r in eng.routine.pending["BTC", eng.current.start]] == [("u", "u3")]
    eng.routine.params["untung", "semua"] = (0.0, 0.0, 1.0)              # terbukti harga app yang benar
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "belum 3 poin di atas harga" in eng.edge_status["reason"]
    eng.routine.params["untung", "semua"] = (0.0, 0.5, 0.5)
    checks = []
    eng._edge_scan(checks=checks)
    bet = eng.ledger.bets[0]
    assert (bet["sumber"], bet["jumlah"]) == ("edge-rutin-untung", 2.0) and len(fake_api.orders) == 1
    assert 0.40 <= bet["untuk_dimenangkan"] / bet["jumlah"] - 1 <= 0.60
    checks[0][3] = 0
    eng._check_order(checks[0], checks)
    fake_api.price = 0.95                                                # satu taruhan per ronde, jalur mana pun
    eng.edge_view = replace(eng.edge_view, p_side=0.98)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    _finish(eng, clock)
    assert eng.telegram.msgs == [] and eng.routine_info()["gain"]["wins"] == 1
    assert eng.routine_info()["gain_text"].startswith("1 taruhan, 1/0 +$")
    assert eng.ledger.recent_bets("edge-rutin", "BTC", 300, 0)[0]["sumber"] == "edge-rutin-untung"


def test_gain_path_tolerates_a_bit_more_movement(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path, price=0.66)
    eng.edge_view = replace(eng.edge_view, p_side=0.85)
    eng.routine.params["untung", "semua"] = (0.0, 0.5, 0.5)
    real_quote, drop = eng.trader.api.quote, 0.05

    def quote(*a, **kw):
        eng.edge_view = replace(eng.edge_view, p_side=0.85 - drop)
        return real_quote(*a, **kw)

    eng.trader.api.quote = quote
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "sebelum order dikirim" in eng.edge_status["reason"]
    eng.edge_view, drop = replace(eng.edge_view, p_side=0.85), 0.02
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1


def test_old_learner_only_gets_likely_sides(fake_api, tmp_path):
    from btc5m_bot.learning import Learner

    eng, _ = _engine(fake_api, tmp_path, price=0.66)
    eng.learner = Learner(None)
    eng.edge_view = replace(eng.edge_view, p_side=0.70)
    eng._edge_scan(checks=[])
    assert eng.learner.pending == {} and eng.routine.pending
    eng.edge_view = replace(eng.edge_view, p_side=0.85)
    eng._edge_scan(checks=[])
    assert len(eng.learner.pending) == 1


def test_keeps_buying_after_loss_until_daily_limit(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    lost = eng.ledger.add_bet(ROUND - 300, "NAIK", 2.0, 2.1, now=clock.t - 300, source="edge-rutin", order_id="x")
    eng.ledger.settle_round(ROUND - 300, 100.0, 99.0)
    assert eng.ledger.get(lost["id"])["status"] == "KALAH"
    eng._edge_scan(checks=[])                                            # tidak ada jeda setelah kalah
    assert len(fake_api.orders) == 1

    eng, clock = _engine(fake_api, tmp_path / "batas")
    eng.ledger.settings = replace(eng.ledger.settings, batas_rugi_harian=3.0)
    eng.ledger.add_bet(ROUND - 300, "NAIK", 2.0, 2.1, now=clock.t - 300, source="edge-rutin", order_id="x")
    eng.ledger.settle_round(ROUND - 300, 100.0, 99.0)                    # sisa batas rugi $1 < $2
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "sisa batas rugi harian $1.00" in eng.edge_status["reason"]

    eng, clock = _engine(fake_api, tmp_path / "target")
    eng.ledger.settings = replace(eng.ledger.settings, target_harian=1.0)
    eng.ledger.add_bet(ROUND - 300, "NAIK", 10.0, 12.0, now=clock.t - 300, source="edge", order_id="x")
    eng.ledger.settle_round(ROUND - 300, 99.0, 100.0)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "target harian $1.00 tercapai" in eng.edge_status["reason"]


def test_failed_order_retried_in_same_round(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    fake_api.history_status = "FAILED"
    checks = []
    eng._edge_scan(checks=checks)
    checks[0][3] = 0
    eng._check_order(checks[0], checks)
    assert eng.ledger.bets == [] and not eng.current.edge_done and eng.current.order_retries == 1
    fake_api.history_status = "FILLED"
    eng._edge_scan(checks=checks)
    assert len(fake_api.orders) == 2 and len(eng.ledger.bets) == 1
    _finish(eng, clock)
    assert sorted(r.buy for r in eng.routine.rows if r.buy) == ["asli", "gagal"]
    assert eng.telegram.msgs == []                                       # jumlah gagal ada di ringkasan
    assert eng.routine_info()["failed"] == 1


def test_cancelled_when_probability_drops_before_sending(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    real_quote = eng.trader.api.quote

    def quote(*a, **kw):                                                 # harga jatuh selama meminta quote
        eng.edge_view = replace(eng.edge_view, p_side=eng.edge_view.p_side - 0.05)
        return real_quote(*a, **kw)

    eng.trader.api.quote = quote
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and not eng.current.edge_done
    assert "sebelum order dikirim" in eng.edge_status["reason"] and eng.edge_misses == {"turun": 1}


def test_restart_mid_round_does_not_buy_twice(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eng.ledger.add_bet(ROUND, "NAIK", 2.0, 2.1, now=clock.t - 20, source="edge-rutin", order_id="lama")
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.current.edge_done


def test_not_enough_liquidity_is_skipped_not_shrunk(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    fake_api.liquidity = 1.5
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.ledger.bets == [] and "likuiditas" in eng.edge_status["reason"]


def test_simulation_when_not_allowed_and_other_markets_never_real(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path, live=False)
    assert eng.edge_mode() == "simulasi"
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and eng.sim_ledger.bets[0]["sumber"] == "simulasi-edge-rutin"
    assert eng.ledger.bets == [] and eng.routine_info()["live"] is False

    eng, _ = _engine(fake_api, tmp_path / "15m")
    eng.cfg = replace(eng.cfg, round_seconds=900)                         # market lain: Edge scan, simulasi
    assert not eng.routine_on and eng.edge_mode() == "simulasi" and eng.routine_info() is None
    eng.edge = replace(eng.edge, routine_mode=False)
    assert eng.edge_mode() == "nyata"                                     # mode mati: seperti sebelumnya


def test_brake_moves_to_simulation_and_back(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eng._edge_scan(checks=[])                                             # rem lepas: diketahui
    eng.current.edge_done = False
    t0 = clock.t - 86400
    eng.ledger.bets[:] = _bets(150, 25, start=t0)
    eng.ledger.version += 1
    assert eng.edge_mode() == "simulasi" and "rem otomatis" in eng.mode_note()
    fake_api.orders.clear()
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and len(eng.sim_ledger.bets) == 1
    assert len(eng.telegram.msgs) == 1 and "REM OTOMATIS" in eng.telegram.msgs[0]
    eng._edge_scan(checks=[])
    assert len(eng.telegram.msgs) == 1                                    # sekali saja
    # simulasi pulih -> uang asli jalan lagi
    eng.sim_ledger.bets[:] = _bets(400, 0, start=t0 + 40_000, source="simulasi-edge-rutin")
    eng.sim_ledger.version += 1
    assert eng.edge_mode() == "nyata"
    eng._edge_scan(checks=[])
    assert "JALAN LAGI" in eng.telegram.msgs[-1]


def test_hourly_digest(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    hour = ROUND // 3600 * 3600
    clock.t = hour + 1800
    eng._routine_digest()                                                 # bot baru menyala: belum ada kabar
    for b in _bets(5, 1, start=hour):
        eng.ledger.add_bet(b["ronde_mulai_epoch"], b["sisi"], 2.0, b["untuk_dimenangkan"], now=b["waktu"],
                           source="edge-rutin", order_id="x")
        eng.ledger.settle_round(b["ronde_mulai_epoch"], 100.0, 101.0 if b["status"] == "MENANG" else 99.0)
    eng.ledger.add_bet(hour, "NAIK", 10.0, 12.0, now=hour, source="edge", order_id="lama")   # bukan rutin
    eng.routine.rows.append(Row(hour, hour, "BTC", "NAIK", 60, 0.97, 0.95, 0.96, buy="gagal", won=True))
    clock.t = hour + 3600 + 60
    eng._routine_digest()
    assert eng.telegram.msgs == []                                        # hasil ronde terakhir ditunggu
    clock.t = hour + 3600 + 121
    eng._routine_digest()
    eng._routine_digest()
    assert len(eng.telegram.msgs) == 1
    msg = eng.telegram.msgs[0]
    assert "TARUHAN RUTIN" in msg and "5 menang / 1 kalah dari 6 taruhan" in msg and "1 order gagal" in msg
    assert msg.count("🔴") == 1 and "Total PnL" in msg and "untung besar" not in msg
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


def test_every_message_option(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path, routine_digest=False)
    checks = []
    eng._edge_scan(checks=checks)
    checks[0][3] = 0
    eng._check_order(checks[0], checks)
    _finish(eng, clock, final=50000.0)
    assert ["BELI" in eng.telegram.msgs[0], "KALAH" in eng.telegram.msgs[1]] == [True, True]
    assert "Jeda" not in eng.telegram.msgs[1]                             # Mode Rutin tidak menjeda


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
    bets = _bets(30, 1, source="simulasi-edge-rutin") + _bets(3, 1, start=ROUND + 90_000, source="simulasi-edge")
    rep = sim_report(bets, ROUND + 100_000, 0)
    assert rep["routine"]["rounds"] == 31 and rep["total"]["rounds"] == 4 and rep["count"] == 35
    assert [m["label"] for m in rep["markets"]] == ["BTC 5m", "BTC 5m rutin"]


def test_cli_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BOT_RUTIN", "ya")
    monkeypatch.setenv("BOT_EDGE_NYATA", "ya")
    monkeypatch.setenv("BOT_EDGE_NYATA_ASET", "BTC")
    args = ["rutin", "--data", str(tmp_path), "--env-file", str(tmp_path / "tidak-ada"), "--jam", "0"]
    assert main(args) == 0 and "Belum ada catatan" in capsys.readouterr().out
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 2.0, 2.1, now=ROUND + 200, source="edge-rutin", order_id="x")
    led.settle_round(ROUND, 100.0, 101.0)
    book = RoutineBook(str(tmp_path / "rutin.csv"))
    book.see("ETH", ROUND, "NAIK", 100, 0.97, 0.95, 0.96, {"90", "92", "94"}, ROUND + 200)
    book.settle("ETH", ROUND, "NAIK", ROUND + 300)
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "BTC 5m · 💰 uang asli" in out and "ETH 5m · 🧪 simulasi" in out and "1 menang / 0 kalah · +$0.10" in out
    assert "94%" in out and "◀" in out and max(len(x) for x in out.splitlines()) <= 44
