from datetime import timedelta, timezone

import pytest

from btc5m_bot.config import Settings
from btc5m_bot.rounds import fmt_countdown, fmt_time, parse_zone, round_bounds, seconds_left
from btc5m_bot.strategy import (LEWATI, NAIK, TEMBAK, TUNGGU, TURUN, decide, expected_profit,
                                max_fair_price)

# Screenshot pengguna: 12:46:24 WIB, ronde berakhir 12:50:00 WIB, hitung mundur 03:36.
SCREENSHOT_TS = 1796190384  # 2026-12-02 05:46:24 UTC


def test_round_bounds_match_screenshot():
    start, end = round_bounds(SCREENSHOT_TS)
    assert start == 1796190300
    assert end == 1796190600
    assert fmt_countdown(seconds_left(SCREENSHOT_TS)) == "03:36"
    wib = parse_zone("+7")
    assert fmt_time(end, wib, with_date=True) == "2026-12-02 12:50:00"


def test_round_bounds_on_boundary():
    assert round_bounds(1796190600) == (1796190600, 1796190900)
    assert round_bounds(1796190599.999) == (1796190300, 1796190600)


@pytest.mark.parametrize("text, hours", [("+7", 7), ("7", 7), ("+07:00", 7), ("UTC+8", 8),
                                         ("-3", -3), ("+5:30", 5.5), ("Z", 0)])
def test_parse_zone(text, hours):
    assert parse_zone(text) == timezone(timedelta(hours=hours))


def test_parse_zone_default_is_system():
    assert parse_zone(None) is None
    assert parse_zone("") is None


def test_decide_waits_before_window():
    d = decide(0.999, 60, Settings())
    assert d.action == TUNGGU and d.side == NAIK


def test_decide_shoots_inside_window():
    d = decide(0.01, 10, Settings(), distance=0.002, max_move=0.001)
    assert d.action == TEMBAK
    assert d.side == TURUN
    assert d.prob == pytest.approx(0.99)
    assert d.max_price == pytest.approx(0.98)
    assert d.guard_ratio == pytest.approx(2.0)


def test_guard_blocks_when_distance_smaller_than_biggest_jump():
    d = decide(0.995, 10, Settings(), distance=0.0005, max_move=0.001)
    assert d.action == LEWATI
    assert "lonjakan" in d.reason
    assert d.guard_ratio == pytest.approx(0.5)


def test_guard_needs_history():
    assert decide(0.995, 10, Settings()).action == LEWATI


def test_guard_can_be_disabled():
    assert decide(0.995, 10, Settings(guard_factor=0)).action == TEMBAK


def test_decide_skips_when_not_confident():
    d = decide(0.80, 10, Settings())
    assert d.action == LEWATI and d.side == NAIK


def test_decide_skips_when_too_late():
    d = decide(0.9999, 1, Settings())
    assert d.action == LEWATI


def test_fair_price_and_profit():
    assert max_fair_price(0.99, fee=0.0, margin=0.01) == pytest.approx(0.98)
    assert max_fair_price(0.99, fee=0.02, margin=0.0) == pytest.approx(0.9702)
    assert expected_profit(0.99, 0.90) == pytest.approx(0.1)
    assert expected_profit(0.99, 0.99) == pytest.approx(0.0)
    with pytest.raises(ValueError):
        expected_profit(0.9, 0)



def test_env_file_parsing_and_diagnosis(tmp_path, monkeypatch):
    from btc5m_bot.cli import diagnose_env_file, load_env_file

    f = tmp_path / "bot.env"
    f.write_text("BOT_DASHBOARD_PASSWORD=x\n# BINANCE_API_KEY=abcd1234\nBINANCE_API_SECRET = 'sec ret'\n")
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    monkeypatch.setenv("BINANCE_API_SECRET", "")          # kosong di lingkungan -> tetap dimuat dari file
    notes = diagnose_env_file(str(f))
    assert any("masih diawali '#'" in n for n in notes)
    assert any("spasi di tengah" in n for n in notes)
    assert not any("abcd1234" in n or "sec ret" in n for n in notes)   # isi kunci tidak pernah ditampilkan
    f.write_text("export BINANCE_API_KEY=abcd1234\nBINANCE_API_SECRET=\"s3cr3t\"\n")
    load_env_file(str(f))
    import os
    assert os.environ["BINANCE_API_KEY"] == "abcd1234" and os.environ["BINANCE_API_SECRET"] == "s3cr3t"
    assert all("✓" in n for n in diagnose_env_file(str(f)))
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    assert diagnose_env_file(str(tmp_path / "tidak-ada.env"))[0].startswith("file")
