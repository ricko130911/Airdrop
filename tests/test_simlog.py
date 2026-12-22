"""Perintah `sim` (btc5m-sim): riwayat simulasi dibaca dari data/simulasi*/taruhan.csv."""
import time
import unicodedata

import pytest

from btc5m_bot.cli import main
from btc5m_bot.ledger import TRIAL_PREFIX, Ledger
from btc5m_bot.simlog import by_round, format_sim, read_sim_bets, totals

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
