"""Riwayat simulasi: perintah `sim` (btc5m-sim) dan kartu di dashboard (/api/simulasi)."""
import json
import time
import unicodedata
import urllib.error

import pytest

from btc5m_bot.cli import main
from btc5m_bot.ledger import TRIAL_PREFIX, Ledger
from btc5m_bot.simlog import by_round, format_sim, read_sim_bets, sim_report, totals

from test_engine_web import ROUND as WEB_ROUND, _req

ROUND = 1797921300
NOW = ROUND + 8 * 3600


def _bet(led, start, win, now, asset="BTC", duration=300, stake=20.0, payout=24.0, source="simulasi-edge"):
    led.add_bet(start, "NAIK", stake, payout, now=now, source=source, asset=asset, duration=duration)
    if win is not None:
        led.settle_round(start, 100.0, 101.0 if win else 99.0, asset=asset, duration=duration)


def _data(tmp_path):
    btc, eth, bnb = (Ledger(str(tmp_path / d)) for d in ("simulasi", "simulasi-eth-15m", "simulasi-bnb"))
    _bet(btc, ROUND - 90000, False, ROUND - 90000)                              # lebih dari 24 jam lalu
    _bet(btc, ROUND, True, ROUND + 200)
    _bet(btc, ROUND + 300, False, ROUND + 500)
    _bet(eth, ROUND, True, ROUND + 700, asset="ETH", duration=900)
    _bet(eth, NOW - 60, None, NOW - 30, asset="ETH", duration=900)              # masih terbuka
    _bet(bnb, ROUND, False, ROUND + 100, asset="BNB", stake=10.0, payout=12.0, source=TRIAL_PREFIX + "edge")
    Ledger(str(tmp_path)).add_bet(ROUND, "NAIK", 99, 120, now=ROUND, source="edge")   # uang asli: bukan simulasi
    return str(tmp_path)


def test_reads_all_markets_without_real_money(tmp_path):
    bets = read_sim_bets(_data(tmp_path))
    assert len(bets) == 6 and all(b["jumlah"] != 99 for b in bets)
    assert [b["waktu"] for b in bets] == sorted(b["waktu"] for b in bets)
    assert read_sim_bets(str(tmp_path / "tidak-ada")) == []


def test_totals_count_rounds_not_rows(tmp_path):
    led = Ledger(str(tmp_path / "simulasi"))
    for stake, payout in ((8.0, 9.6), (12.0, 14.4)):                            # dua potongan, satu ronde
        led.add_bet(ROUND, "NAIK", stake, payout, now=ROUND + 100, source="simulasi-edge")
    led.settle_round(ROUND, 100.0, 101.0)
    t = totals(by_round(read_sim_bets(str(tmp_path))))
    assert (t["rounds"], t["wins"], t["losses"]) == (1, 1, 0)
    assert t["pnl"] == pytest.approx(4.0) and t["roi"] == pytest.approx(0.2)
    assert t["price"] == pytest.approx(20 / 24)


def test_format_period_groups_and_width(tmp_path):
    bets = read_sim_bets(_data(tmp_path))
    text = format_sim(bets, NOW, 420)
    assert "3 ronde: 2 menang / 1 kalah (⏳1)" in text           # BTC + ETH, 24 jam
    assert "hasil −$12.00 · ROI -20.0%" in text and "✗ minimal 20 ronde" in text
    assert "Market lain" in text and "1 ronde: 0 menang / 1 kalah" in text
    assert "Riwayat (5 dari 5" in text and "⏳ terbuka" in text and text.count(" uji") == 1
    assert "4 ronde: 2 menang / 2 kalah" in format_sim(bets, NOW, 420, hours=0)
    assert "Riwayat (2 dari 5" in format_sim(bets, NOW, 420, rows=2)
    width = max(sum(2 if unicodedata.east_asian_width(c) == "W" else 1 for c in x) for x in text.splitlines())
    assert width <= 44
    assert "Belum ada taruhan simulasi" in format_sim([], NOW, 420)


def test_criteria_pass(tmp_path):
    led = Ledger(str(tmp_path / "simulasi"))
    for i in range(20):
        _bet(led, ROUND + i * 300, i != 0, ROUND + i * 300 + 100)
    text = format_sim(read_sim_bets(str(tmp_path)), NOW, 420)
    assert "✓ minimal 20 ronde" in text and "✓ ROI" in text and "✓ menang %" in text


def test_cli_sim(tmp_path, capsys):
    led = Ledger(str(tmp_path / "simulasi"))
    _bet(led, ROUND, True, time.time() - 600)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    assert main(["sim", "--data", str(tmp_path), "--zona", "+7"]) == 0
    out = capsys.readouterr().out
    assert "1 menang / 0 kalah" in out and "✓ +$4.00" in out
    assert sorted(p.name for p in tmp_path.rglob("*")) == before                # hanya membaca


def test_report_matches_text_and_orders_newest_first(tmp_path):
    rep = sim_report(read_sim_bets(_data(tmp_path)), NOW, rows=2)
    assert rep["count"] == 5 and len(rep["rounds"]) == 2
    assert rep["rounds"][0]["terbuka"] and rep["rounds"][0]["aset"] == "ETH"
    assert [m["label"] for m in rep["markets"]] == ["BTC 5m", "ETH 15m", "BNB 5m"]
    assert [c["ok"] for c in rep["criteria"]] == [False, False, False]


# ------------------------------------------------------------------ dashboard
def test_dashboard_simulation_endpoint(multi_dashboard):
    base, engines, shared = multi_dashboard
    btc, eth = (engines[a].sim_ledger for a in ("BTC", "ETH"))
    _bet(btc, WEB_ROUND - 600, True, WEB_ROUND - 500)
    _bet(eth, WEB_ROUND - 300, False, WEB_ROUND - 200, asset="ETH")
    _bet(btc, WEB_ROUND - 90000, True, WEB_ROUND - 90000)                       # lebih dari 24 jam lalu
    shared.add_bet(WEB_ROUND - 300, "NAIK", 99, 120, now=WEB_ROUND - 100, source="edge", asset="BTC")
    before = json.loads(_req(base + "/api/state", "rahasia").read())["account"]["balance"]

    day = json.loads(_req(base + "/api/simulasi", "rahasia").read())
    assert day["count"] == 2 and day["hours"] == 24
    assert [(r["aset"], r["jumlah"], r["pnl"]) for r in day["rounds"]] == [("ETH", 20.0, -20.0), ("BTC", 20.0, 4.0)]
    assert day["total"]["pnl"] == -16.0 and (day["total"]["wins"], day["total"]["losses"]) == (1, 1)
    assert json.loads(_req(base + "/api/simulasi?jam=0", "rahasia").read())["count"] == 3
    # saldo uang asli tidak tersentuh
    assert json.loads(_req(base + "/api/state", "rahasia").read())["account"]["balance"] == before


def test_dashboard_simulation_needs_login_and_valid_hours(multi_dashboard):
    base, _, _ = multi_dashboard
    for url, pwd, code in (("/api/simulasi", None, 401), ("/api/simulasi?jam=abc", "rahasia", 400),
                           ("/api/simulasi?jam=-1", "rahasia", 400), ("/api/simulasi?jam=nan", "rahasia", 400)):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _req(base + url, pwd)
        assert exc.value.code == code
