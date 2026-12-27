"""Uji cek kesehatan: /healthz sungguhan dan perintah cek-vps (btc5m-cek)."""
import time
import urllib.error

import pytest

from btc5m_bot import health

from test_engine_web import _req


def test_healthz_reports_stuck_loop(multi_dashboard):
    base, engines, _ = multi_dashboard
    for eng in engines.values():
        eng.last_step_wall = time.time()
    assert _req(base + "/healthz").read().startswith(b"ok ")
    engines["ETH"].last_step_wall = time.time() - 100           # loop ETH macet
    with pytest.raises(urllib.error.HTTPError) as exc:
        _req(base + "/healthz")
    assert exc.value.code == 503 and b"ETH 5m macet" in exc.value.read()


def test_check_bot_rows():
    state = {"assets": [{"asset": "BTC", "price": 56000.0, "ready": True, "ws": True, "age": 0.5, "mode": "nyata"},
                        {"asset": "ETH", "price": 1575.0, "ready": True, "ws": True, "age": 120, "mode": "nyata"},
                        {"asset": "BNB", "price": 535.0, "ready": True, "ws": False, "age": 1, "mode": "nyata"}],
             "auto": {"enabled": True, "mode": "nyata", "ready": True, "last_error": ""},
             "telegram": {"enabled": True, "sent": 3, "failed": 0, "last_error": ""},
             "ping": {"data": 3.2, "api": 7.1, "stream": 3.0}, "account": {"stop_today": False}}
    rows = {label: (status, detail) for label, status, detail in health.check_bot(state)}
    assert rows["Data BTC"][0] == health.OK
    assert rows["Data ETH"][0] == health.FAIL                    # 2 menit tanpa detak
    assert rows["Data BNB"][0] == health.WARN and "WebSocket putus" in rows["Data BNB"][1]
    assert rows["Auto-tembak"][0] == health.OK and rows["Telegram"][0] == health.OK
    assert rows["Ping Binance"] == (health.OK, "data 3 ms · api 7 ms · stream 3 ms")
    text = health.format_rows([("Data ETH", health.FAIL, "x")])
    assert "ADA MASALAH" in text
    assert "SEMUA NORMAL" in health.format_rows([("Server", health.OK, "x")])


def test_public_domain_from_caddyfile(tmp_path):
    f = tmp_path / "Caddyfile"
    f.write_text("# Dibuat oleh installer\n45-63-124-219.sslip.io {\n  reverse_proxy 127.0.0.1:8080\n}\n")
    assert health.public_domain(str(f)) == "45-63-124-219.sslip.io"
    assert health.public_domain(str(tmp_path / "tidak-ada")) is None


def test_cek_vps_command(multi_dashboard, capsys, monkeypatch):
    from btc5m_bot.cli import main

    base, engines, _ = multi_dashboard
    for eng in engines.values():
        eng.last_step_wall = time.time()
    monkeypatch.setattr(health, "_run", lambda cmd, timeout=8.0: None)       # tanpa systemctl/journalctl
    monkeypatch.setattr(health, "public_domain", lambda caddyfile="": None)
    code = main(["cek-vps", "--url", base, "--password", "rahasia", "--env-file", "/tidak/ada"])
    out = capsys.readouterr().out
    assert "CEK VPS & BOT" in out and "[OK]    Dashboard     lokal ok" in out
    assert "Data BTC" in out and "Data ETH" in out and "rahasia" not in out
    assert code == 0 and "KESIMPULAN" in out
    code = main(["cek-vps", "--url", "http://127.0.0.1:9", "--password", "rahasia", "--env-file", "/tidak/ada"])
    out = capsys.readouterr().out
    assert code == 1 and "ADA MASALAH" in out
