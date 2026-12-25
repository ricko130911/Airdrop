"""Mode Rutin (BOT_RUTIN): taruhan kecil tetap di market kripto 5m/15m/1h saat harga app tertinggal."""
import csv
import random
from dataclasses import replace

import pytest

from btc5m_bot import routine as R
from btc5m_bot import telegram as T
from btc5m_bot.cli import main
from btc5m_bot.edge import EdgeSettings, EdgeView, assess_routine, precheck_routine, with_fee
from btc5m_bot.learning import expit, logit
from btc5m_bot.ledger import Ledger
from btc5m_bot.model import MinuteVol, calibrated_sigma, prob_up
from btc5m_bot.routine import RoutineBook, Row, brake, format_routine, routine_report, trial_marks, trial_table
from btc5m_bot.simlog import sim_report
from btc5m_bot.status import format_status

ROUND = 1796190300
MODE = EdgeSettings(live=True, live_assets=("BTC", "ETH"), routine_mode=True)
RULE = "edge-rutin-searah"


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
def test_rule_buys_when_app_lags_behind_the_move():
    ok = assess_routine(_view(), 0.70, MODE)
    assert ok.ok and "untung 41% bila menang" in ok.reason
    assert ok.edge == pytest.approx(0.80 - with_fee(0.70)) and ok.limit_price == pytest.approx(0.75)
    assert "belum 5 poin di bawah" in assess_routine(_view(), 0.75, MODE).reason        # selisih habis oleh biaya
    assert "menunggu harga bergerak ke arah NAIK" in assess_routine(_view(z=0.9), 0.70, MODE).reason
    assert "menunggu harga bergerak" in assess_routine(_view(z=-2), 0.70, MODE).reason
    assert "arah belum jelas" in assess_routine(_view(p=0.69), 0.55, MODE).reason
    assert "tidak wajar" in assess_routine(_view(p=0.95), 0.60, MODE).reason
    assert "tidak ada penjual" in assess_routine(_view(), None, MODE).reason
    # untung per kemenangan 20-90%: harga (termasuk biaya) 53-83 sen
    assert "untungnya hanya 19%" in assess_routine(_view(p=0.95), 0.834, MODE).reason
    assert assess_routine(_view(p=0.95), 0.82, MODE).limit_price == pytest.approx(1 / 1.2)
    assert "terlalu murah" in assess_routine(_view(p=0.72), 0.50, MODE).reason
    assert assess_routine(_view(p=0.72), 0.53, MODE).ok


def test_rule_window_and_learned_veto():
    assert "di luar jendela beli" in assess_routine(_view(left=241), 0.70, MODE).reason
    assert "di luar jendela beli" in assess_routine(_view(left=59), 0.70, MODE).reason
    assert assess_routine(_view(left=60), 0.70, MODE).ok and assess_routine(_view(left=240), 0.70, MODE).ok
    long = {d: MODE.for_duration(d) for d in (300, 900, 3600)}
    assert [long[d].routine_start for d in long] == [240, 600, 600]
    assert assess_routine(_view(left=600), 0.70, long[900]).ok
    # hasil belajar hanya menahan: batas harga turun ke peluangnya, tidak pernah naik
    assert "ditahan hasil belajar" in assess_routine(_view(), 0.70, MODE, learned=0.70).reason
    assert assess_routine(_view(), 0.70, MODE, learned=0.72).limit_price == pytest.approx(0.72)
    assert assess_routine(_view(), 0.70, MODE, learned=0.99).limit_price == pytest.approx(0.75)


def test_precheck_saves_order_book_reads():
    assert precheck_routine(_view(), MODE) is None
    assert "target resmi" in precheck_routine(_view(official_strike=False), MODE)
    assert "WebSocket" in precheck_routine(_view(live_price=False), MODE)
    assert "arah belum jelas" in precheck_routine(_view(p=0.55), MODE)


def test_fee_default_is_two_percent():
    assert with_fee(0.9) == pytest.approx(0.9036) == with_fee(0.9, 200)
    assert with_fee(0.9, 0) == 0.9


def test_env(monkeypatch):
    for k in ("BOT_RUTIN", "BOT_RUTIN_TARUHAN", "BOT_RUTIN_SELISIH", "BOT_RUTIN_TELEGRAM", "BOT_RUTIN_UNTUNG"):
        monkeypatch.delenv(k, raising=False)
    s = EdgeSettings.from_env()
    assert (s.routine_mode, s.routine_stake, s.routine_gap, s.routine_digest, s.gain_text) == \
        (False, 5.0, 0.05, False, "20–90%")
    for k, v in {"BOT_RUTIN": "ya", "BOT_RUTIN_TARUHAN": "3", "BOT_RUTIN_SELISIH": "4",
                 "BOT_RUTIN_TELEGRAM": "ringkas", "BOT_RUTIN_PELUANG": "0.94"}.items():   # yang terakhir: aturan lama
        monkeypatch.setenv(k, v)
    s = EdgeSettings.from_env()
    assert (s.routine_mode, s.routine_stake, s.routine_gap, s.routine_digest, s.routine_prob) == \
        (True, 3.0, 0.04, True, 0.70)
    for text, want in {"20-90": (0.2, 0.9), "50–80%": (0.5, 0.8), "80-50": (0.5, 0.8), "ngawur": (0.2, 0.9),
                       "50": (0.2, 0.9), "1-2": (0.2, 0.9), "10-500": (0.1, 2.0)}.items():
        monkeypatch.setenv("BOT_RUTIN_UNTUNG", text)
        s = EdgeSettings.from_env()
        assert (s.routine_gain_min, s.routine_gain_max) == want, text


# ---------------------------------------------------------------------- catatan & belajar
def _learn(book, model, market, rounds=2500, name="BTC", fill=None, seed=3):
    """Pasar buatan: peluang nyata = campuran model & harga app. ``fill`` (menang, kalah): peluang ordernya terisi."""
    rnd = random.Random(seed)
    for i in range(rounds):
        start = ROUND + i * 300
        p, ask = rnd.uniform(0.70, 0.95), rnd.uniform(0.55, 0.82)
        won = rnd.random() < expit(model * logit(p) + market * logit(ask))
        book.see(name, start, "NAIK", 100, p, ask, None, True, {"pakai"}, start + 200)
        if fill and rnd.random() < fill[0 if won else 1]:
            book.order(name, start, "NAIK", 100, p, ask, None, "asli", start + 200)
        book.last_fit = start + 1e9                       # belajar dipanggil sendiri di bawah
        book.settle(name, start, "NAIK" if won else "TURUN", start + 300)
    book.refit(ROUND + rounds * 300)


def test_learns_who_knows_more_model_or_app():
    assert RoutineBook().prob("BTC", 0.85, 0.70) is None                  # belum cukup catatan: tidak menahan
    smart_app, smart_model = RoutineBook(), RoutineBook()
    _learn(smart_app, 0.0, 1.0)
    _learn(smart_model, 1.0, 0.0)
    assert smart_app.prob("BTC", 0.85, 0.70) == pytest.approx(0.70, abs=0.03)
    assert smart_model.prob("BTC", 0.85, 0.70) == pytest.approx(0.85, abs=0.03)
    assert smart_app.state()["market_weight"] > 0.75 > 0.25 > smart_model.state()["market_weight"]


def test_btc_and_eth_learn_together_other_coins_alone():
    book = RoutineBook()
    _learn(book, 0.0, 1.0, rounds=R.MIN_FIT // 2, name="BTC 15m")
    assert book.prob("BTC", 0.85, 0.70) is None and R.learn_text(book.state()) == "100/200 catatan"
    _learn(book, 0.0, 1.0, rounds=R.MIN_FIT // 2, name="ETH 1h", seed=4)
    q = book.prob("ETH", 0.85, 0.70)
    assert q is not None and q == book.prob("BTC 15m", 0.85, 0.70) and "ikut menahan" in R.learn_text(book.state())
    assert book.prob("BNB", 0.85, 0.70) is None and book.state("BNB")["count"] == 0


def test_real_orders_learn_from_filled_orders():
    book = RoutineBook()
    _learn(book, 0.5, 0.5, rounds=1000, fill=(0.5, 1.0))                  # ronde yang kalah lebih sering terisi
    assert book.prob("BTC", 0.85, 0.75, real=True) < book.prob("BTC", 0.85, 0.75) - 0.03


def test_rows_once_per_rule_saved_and_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "MIN_FIT", 1)
    path = str(tmp_path / "rutin.csv")
    book = RoutineBook(path)
    book.see("BTC", ROUND, "NAIK", 170, 0.78, 0.72, None, False, {"4", "diam"}, ROUND + 130)
    book.see("BTC", ROUND, "NAIK", 169, 0.78, 0.72, None, False, {"4"}, ROUND + 131)               # sudah tercatat
    book.see("BTC", ROUND, "NAIK", 160, 0.80, 0.72, None, True, {"4", "diam", "pakai"}, ROUND + 140)
    book.see("BTC 15m", ROUND, "NAIK", 160, 0.80, 0.72, 0.7, True, set(), ROUND + 140)             # market lain
    row = book.order("BTC", ROUND, "NAIK", 160, 0.80, 0.72, None, "asli", ROUND + 140)
    row.buy = "gagal"                                                                # order tidak terisi
    book.order("BTC", ROUND, "NAIK", 150, 0.80, 0.72, None, "asli", ROUND + 150)
    book.settle("BTC", ROUND, "NAIK", ROUND + 300)
    book.settle("BTC 15m", ROUND, "TURUN", ROUND + 900)
    book.see("BTC", ROUND + 300, "TURUN", 100, 0.80, 0.72, None, True, set(), ROUND + 500)
    book.settle("BTC", ROUND + 300, None, ROUND + 600)                               # seri: dibuang
    again = RoutineBook(path)
    assert [(r.asset, r.learn, r.passed, r.buy, r.won) for r in again.rows] == [
        ("BTC", (), ("4", "diam"), "", True), ("BTC", ("aturan",), ("pakai",), "", True),
        ("BTC", ("order",), (), "gagal", True), ("BTC", ("order",), (), "asli", True),
        ("BTC 15m", ("aturan",), (), "", False)]
    assert again.failed(ROUND, ROUND + 300) == 1 == again.failed(0, market="BTC")
    assert again.failed(ROUND + 300, ROUND + 600) == 0 == again.failed(0, market="ETH")
    assert again.params.keys() == {"BTC+ETH", "BTC+ETH:asli"} and again.count == {"BTC+ETH": 2}


def test_old_rule_rows_do_not_teach_the_new_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "MIN_FIT", 1)
    path = tmp_path / "rutin.csv"                          # berkas dari versi 25 Des (jalur pasti & untung besar)
    path.write_text("waktu,ronde,aset,sisi,sisa_detik,p_model,harga,p_akhir,belajar,lolos,beli,menang\n"
                    f"{ROUND + 200},{ROUND},BTC,NAIK,100,0.9700,0.9500,0.9610,90;95,90;92;94,,1\n"
                    f"{ROUND + 200},{ROUND},BTC,NAIK,100,0.7000,0.6600,0.6800,u;u3,u,,0\n"
                    f"{ROUND + 200},{ROUND},BTC,NAIK,100,0.9700,0.9500,0.9610,,,asli,1\n")
    book = RoutineBook(str(path))
    assert len(book.rows) == 3 and book.params == {} and book.state()["count"] == 0
    assert all(t["rounds"] == 0 for t in trial_table(book.since(0), 5.0))


def test_broken_lines_skipped_and_big_file_trimmed_only_by_bot(tmp_path, monkeypatch):
    path = tmp_path / "rutin.csv"
    book = RoutineBook(str(path))
    for i in range(30):
        book.order("BTC", ROUND + i * 300, "NAIK", 60, 0.80, 0.70, None, "simulasi", ROUND + i * 300)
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
    marks = trial_marks(_view(), 0.70, MODE, None, True)
    assert marks == {"pakai", "4", "7", "diam"}                    # uji stres 70%: aturan simulasi lama menolak
    assert trial_marks(_view(p_stress=0.75, z=-1), 0.70, MODE, None, False) == {"diam", "sim"}
    assert trial_marks(_view(), 0.755, MODE, None, False) == set()
    rows = [Row(ROUND + 900 - left, end - seconds, key, "NAIK", left, 0.80, ask, 0.0, ("aturan",), passed, won=won)
            for key, seconds, end, left, ask, passed, won in (
                ("BTC 15m", 900, ROUND + 900, 400, 0.70, ("pakai",), True),
                ("BTC", 300, ROUND + 900, 200, 0.60, ("pakai", "sim"), True),     # koin & waktu selesai sama
                ("ETH", 300, ROUND + 900, 200, 0.70, ("pakai",), False))]
    table = {t["at"]: t for t in trial_table(rows, 5.0)}
    assert (table["pakai"]["rounds"], table["pakai"]["wins"]) == (2, 1) and table["sim"]["rounds"] == 1
    assert table["pakai"]["pnl"] == pytest.approx(5 / with_fee(0.70) - 10, abs=0.01)
    assert table["pakai"]["price"] == pytest.approx(with_fee(0.70)) and table["7"]["price"] is None


def test_report_text_fits_phone_screen():
    book = RoutineBook()
    _learn(book, 0.0, 1.0, rounds=400)
    now = ROUND + 400 * 300
    real = _bets(80, 20) + _bets(3, 1, asset="ETH", duration=900) + _bets(4, 0, source="edge-rutin", price=0.95, stake=2)
    real[0].update(status="TERBUKA", pnl=None)
    sim = _bets(10, 14, asset="BNB", source=f"simulasi-{RULE}")
    book.rows[0].buy = "gagal"
    rep = routine_report(book, real, sim, now, 0, 5.0, ["BTC", "ETH"])
    assert (rep["real"]["bought"], rep["sim"]["bought"], rep["old"]["bought"], rep["failed"]) == (104, 24, 4, 1)
    assert [(m["label"], m["sim"]) for m in rep["markets"]] == [("BTC 5m", False), ("ETH 15m", False), ("BNB 5m", True)]
    text = format_routine(rep, "26-12 09:00")
    for part in ("💰 UANG ASLI: 104 pembelian", "impas di 75%", "⏳ 1 menunggu hasil", "order gagal 1",
                 "aturan $2 lama: 4/0", "🧪 SIMULASI: 24 pembelian", "💰 ETH 15m", "🧪 BNB 5m", "Belajar BTC+ETH:",
                 "400 catatan, ikut menahan", "Adu aturan BTC+ETH (tanpa uang, $5):", "dipakai ◀", "simulasi lama"):
        assert part in text, part
    assert max(len(line) for line in text.splitlines()) <= 44
    empty = format_routine(routine_report(RoutineBook(), [], sim, now, 24, 5.0, [], "rem"), "26-12 09:00")
    assert "0/200 catatan" in empty and "rem otomatis" in empty and "tidak dipakai" in empty and "Adu" not in empty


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
    for part in ("🟢 <b>BELI</b> ▲ <b>NAIK</b> · BTC 5 Menit", "<code>$5.00</code>", "71.4%", "model 80.0%",
                 "<code>$7.00</code>", "+$2.00 · +40%", "Saldo"):
        assert part in buy, part
    _finish(eng, clock)
    assert eng.ledger.bets[0]["status"] == "MENANG" and len(eng.telegram.msgs) == 2
    assert "MENANG!" in eng.telegram.msgs[1] and "+$2.00" in eng.telegram.msgs[1]
    assert "Jeda" not in eng.telegram.msgs[1]
    assert [(r.learn, r.buy, r.won) for r in eng.routine.rows] == [(("aturan",), "", True), (("order",), "asli", True)]
    text = format_status({**eng.snapshot(full=True), "assets": [{"label": eng.label, "routine": eng.routine_info()}]})
    assert "🔁 Mode Rutin: beli $5.00" in text and "5 poin di bawah peluang model" in text and "20–90%" in text
    assert "BTC 5m 💰 24 jam: 1 beli · 1/0 +$2.00 · impas 71%" in text and "Belajar BTC+ETH: 1/200 catatan" in text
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


def test_waits_for_window_momentum_and_price(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    for change, why in ((dict(z=0.5), "menunggu harga bergerak"), (dict(p=0.74), "belum 5 poin"),
                        (dict(p=0.65), "arah belum jelas"), (dict(left=250.0), "di luar jendela beli")):
        _look(eng, **change)
        eng._edge_scan(checks=[])
        assert fake_api.orders == [] and why in eng.edge_status["reason"], change
    _look(eng)
    clock.t = ROUND + 50                                                 # sisa 250 detik: harga app belum dibaca
    before = len(fake_api.calls)
    eng._edge_scan(checks=[])
    assert "menunggu jendela beli" in eng.edge_status["reason"] and len(fake_api.calls) == before
    # 60 detik terakhir: tidak membeli, tapi harga app tetap dibaca untuk adu aturan
    clock.t = ROUND + 260
    _look(eng, p=0.90, left=40.0, p_stress=0.85)
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "di luar jendela beli" in eng.edge_status["reason"]
    assert len(fake_api.calls) > before and "sim" in eng.routine.pending["BTC", ROUND][-1].passed


def test_learned_probability_only_holds_back(fake_api, tmp_path):
    eng, _ = _engine(fake_api, tmp_path)
    eng.routine.params["BTC+ETH"] = (0.0, 0.0, 1.0)                      # terbukti harga app yang benar
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "ditahan hasil belajar" in eng.edge_status["reason"]
    marks = [r.passed for r in eng.routine.pending["BTC", ROUND]]
    assert "pakai" not in marks[0] and "4" in marks[0]                   # adu aturan tetap mencatat yang lain
    eng.routine.params["BTC+ETH"] = (0.0, 1.0, 0.0)
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
    # order asli memakai hasil belajar dari order yang terisi
    eng, _ = _engine(fake_api, tmp_path / "asli")
    eng.routine.params.update({"BTC+ETH": (0.0, 1.0, 0.0), "BTC+ETH:asli": (-3.0, 1.0, 0.0)})
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "ditahan hasil belajar" in eng.edge_status["reason"]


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


def test_no_retry_in_the_last_minute(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    fake_api.history_status = "FAILED"
    checks = []
    eng._edge_scan(checks=checks)
    clock.t = ROUND + 245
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
    eng.asset = "BNB"                                                     # tidak ada di BOT_EDGE_NYATA_ASET
    eng.market = "BNB-5m"
    assert eng.routine_on and eng.edge_mode() == "simulasi"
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


def test_old_two_dollar_bets_do_not_trigger_the_brake(fake_api, tmp_path):
    eng, clock = _engine(fake_api, tmp_path)
    eng.ledger.bets[:] = _bets(40, 60, start=clock.t - 86400, source="edge-rutin")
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
    eng.routine.rows.append(Row(hour, hour, "BTC", "NAIK", 100, 0.80, 0.70, 0.0, ("order",), buy="gagal", won=True))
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


def test_cli_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BOT_RUTIN", "ya")
    monkeypatch.setenv("BOT_EDGE_NYATA", "ya")
    monkeypatch.setenv("BOT_EDGE_NYATA_ASET", "BTC,ETH")
    args = ["rutin", "--data", str(tmp_path), "--env-file", str(tmp_path / "tidak-ada"), "--jam", "0"]
    assert main(args) == 0 and "Belum ada catatan" in capsys.readouterr().out
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source=RULE, order_id="x", asset="ETH", duration=900)
    led.settle_round(ROUND, 100.0, 101.0, asset="ETH", duration=900)
    sim = Ledger(str(tmp_path / "simulasi-bnb"))
    sim.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source=f"simulasi-{RULE}", asset="BNB")
    sim.settle_round(ROUND, 100.0, 99.0, asset="BNB", duration=300)
    book = RoutineBook(str(tmp_path / "rutin.csv"))
    book.see("ETH 15m", ROUND, "NAIK", 100, 0.80, 0.70, None, True, {"pakai", "sim"}, ROUND + 200)
    book.settle("ETH 15m", ROUND, "NAIK", ROUND + 900)
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "UANG ASLI: 1 pembelian" in out and "1 menang / 0 kalah · +$2.00" in out and "ETH 15m" in out
    assert "SIMULASI: 1 pembelian" in out and "BNB 5m" in out and "1/200 catatan" in out and "BTC+ETH" in out
    assert "dipakai ◀" in out and "rem otomatis" not in out and max(len(x) for x in out.splitlines()) <= 44
