"""Siap membeli pakai uang asli atau tidak, dan kenapa: teks btc5m-cek & installer, dashboard, /healthz, Telegram,
serta btc5m-nyala / btc5m-mati."""
import json
import os
import time
from dataclasses import replace

import pytest

from btc5m_bot import health, ready
from btc5m_bot.autotrade import AutoSwitch
from btc5m_bot.cli import main
from btc5m_bot.ledger import Ledger
from btc5m_bot.routine import tally
from btc5m_bot.status import format_status
from test_autotrade import make_trader
from test_engine_web import _req
from test_routine import _engine, _strong_engine

NOW = 1798378800.0                                   # 27-12 20:40 WIB
AUTO = {"mode": "nyata", "enabled": True, "ready": True, "last_error": ""}
EDGE = {"enabled": True, "live": True, "routine_mode": True, "routine_stake": 1.0, "live_assets": ["BTC-5M", "BTC-15M"],
        "rule_text": "aturan"}
ACC = {"settings": {"taruhan_min": 2.0, "taruhan_maks": 5.0, "batas_rugi_harian": 40.0, "target_harian": 200.0},
       "loss_room_today": 40.0, "available": 230.0, "target_hit": False, "target_today": 200.0,
       "day_start": 1798304400.0}
BETS = [{"waktu": NOW - 90000, "status": "MENANG", "pnl": 9.0},
        {"waktu": NOW - 77880, "status": "KALAH", "pnl": -5.0}, {"waktu": NOW - 76770, "status": "DIJUAL", "pnl": 1.6},
        {"waktu": NOW - 76080, "status": "KALAH", "pnl": -4.69}]


QUIET = {"learn": None, "real": tally([]), "sim": tally([])}


def _state(auto=None, edge=None, acc=None, **kw):
    return {"auto": {**AUTO, **(auto or {})}, "edge": {"settings": {**EDGE, **(edge or {})}},
            "account": {**ACC, **(acc or {})}, **kw}


def _live(halt=False, rest="", failed=0, **misses):
    return {"label": "BTC 5m", "mode": "nyata", "misses": misses,
            "routine": {"live": True, "halt": halt, "rest": rest, "failed": failed, **QUIET}}


OTHER = {"label": "ETH 5m", "mode": "simulasi", "routine": {"live": False, "failed": 0, **QUIET}}
CASES = [
    (_state(), None, ""),
    (_state(assets=[_live(), OTHER]), None, ""),
    (_state(auto={"enabled": False}), "tombol", "tombol auto-tembak OFF"),
    (_state(auto={"ready": False, "last_error": "HTTP 403 " + "x" * 400}), "api", "belum tersambung: HTTP 403"),
    (_state(edge={"live": False}), "simulasi", "BOT_EDGE_NYATA"),
    (_state(auto={"mode": "simulasi"}), "simulasi", "BOT_AUTO_MODE"),
    (_state(auto={"mode": "off"}), "mati", "tidak aktif"),
    (_state(edge={"enabled": False}), "mati", "BOT_STRATEGY"),
    (_state(acc={"loss_room_today": 0.4}), "batas", "batas rugi harian $40.00"),
    (_state(acc={"target_hit": True}), "target", "target harian $200.00"),
    (_state(acc={"available": 0.5}), "saldo", "$0.50, kurang untuk beli $1.00"),
    (_state(assets=[_live(halt=True, rest="rugi 10 dari 12")]), "rem", "rugi 10 dari 12"),
    (_state(assets=[OTHER]), "simulasi", "NYATA_ASET"),
]


@pytest.mark.parametrize("state,code,why", CASES)
def test_one_reason_for_every_way_buying_can_be_held(state, code, why):
    block = ready.from_state(state)
    assert (block or {}).get("code") == code
    text = ready.format_ready(state, BETS, NOW, 420)
    assert max(len(line) for line in text.splitlines()) <= 44, text
    if code is None:
        assert "✅ YA, pakai uang asli" in text and "BTC 5M + BTC 15M · $1.00 sekali beli" in text
        assert "✅ Siap membeli" in format_status(state)
    else:
        assert why in block["why"] and block["fix"] and "❌ BELUM" in text and "\n Perbaiki:" in text
        assert f"TIDAK membeli pakai uang asli: {block['why']}" in format_status(state)


def test_no_auto_shoot_at_all():
    assert ready.from_state({**_state(), "auto": None})["code"] == "mati" and ready.from_state({})["code"] == "mati"
    assert ready.from_state(_state(acc={"target_hit": True}, edge={"target_continue": True})) is None


def test_text_shows_the_silence_and_the_result():
    text = ready.format_ready(_state(auto={"enabled": False}, assets=[_live(failed=4, harga=7, error=2, dikirim=3)],
                                     version="abc1234"), BETS, NOW, 420, pressed=NOW - 75600, title="SEBELUM UPDATE")
    assert text.splitlines() == ["SEBELUM UPDATE", "❌ BELUM", " Sebab: tombol auto-tembak OFF (sejak 26-12",
                                 "   23:40)", " Perbaiki: jalankan: btc5m-nyala",
                                 " Beli terakhir: 26-12 23:32 (21 jam lalu)", " Hari ini: belum membeli",
                                 " 24 jam: 3 beli · 1 untung 2 rugi · −$8.09", " Order ditolak 24 jam: 4",
                                 " Versi bot: abc1234"]
    quiet = ready.format_ready(_state(assets=[_live(harga=7, error=2, dikirim=3)]), [], NOW, 420)
    assert "Beli terakhir: belum pernah" in quiet
    assert "Peluang dilewati: harga di atas batas 7x," in quiet and "error API 2x" in quiet and "dikirim" not in quiet


def test_version_is_read_without_the_git_command(tmp_path):
    git = tmp_path / ".git"
    (git / "refs/heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/utama\n")
    assert ready.code_version(str(tmp_path)) == ""
    (git / "packed-refs").write_text("# pack-refs\n1234567890abcdef refs/heads/utama\n")
    assert ready.code_version(str(tmp_path)) == "1234567"
    (git / "refs/heads/utama").write_text("fedcba9876543210\n")
    assert ready.code_version(str(tmp_path)) == "fedcba9"
    (git / "HEAD").write_text("0011223344\n")
    assert ready.code_version(str(tmp_path)) == "0011223" and ready.code_version(str(tmp_path / "x")) == ""


# ---------------------------------------------------------------------- engine & Telegram
def test_silence_is_told_once_and_the_recovery_too(fake_api, tmp_path, monkeypatch):
    eng, _ = _strong_engine(fake_api, tmp_path)
    now, events = [time.time()], []
    eng.trader.log = lambda kind, msg: eng.emit(kind, msg)            # seperti di cli.py
    eng.add_listener(events.append)
    monkeypatch.setattr(time, "time", lambda: now[0])

    def later(seconds):
        now[0] += seconds
        eng._idle_watch()

    later(0)
    assert eng.blocked() is None and eng.snapshot()["block"] is None
    eng.set_auto_enabled(False)
    assert events[-1]["type"] == "auto" and "DIMATIKAN" in events[-1]["message"]          # ikut tercetak di log
    later(60)
    assert eng.snapshot()["block"]["code"] == "tombol" and eng.telegram.msgs == []
    later(300)
    eng.set_auto_enabled(True)                        # hanya sebentar: tidak dikabarkan
    later(60)
    eng.set_auto_enabled(False)
    later(60)
    later(599)
    assert eng.telegram.msgs == []
    later(15)
    later(3600)
    later(86400)
    assert len(eng.telegram.msgs) == 1
    for part in ("Bot TIDAK membeli</b> pakai uang asli", "tombol auto-tembak OFF", "btc5m-nyala"):
        assert part in eng.telegram.msgs[0]
    assert sum("TIDAK membeli" in e["message"] for e in events) == 1
    eng.trader.ready, eng.trader.last_error = False, "HTTP 403"
    eng.set_auto_enabled(True)                        # sebabnya berganti: tidak dikabarkan dua kali
    later(60)
    later(3600)
    assert len(eng.telegram.msgs) == 1 and eng.blocked()["code"] == "api"
    eng.trader.ready = True
    later(15)
    assert len(eng.telegram.msgs) == 2 and "siap membeli lagi" in eng.telegram.msgs[1]


def test_silence_that_was_chosen_or_told_elsewhere_stays_quiet(fake_api, tmp_path, monkeypatch):
    eng, _ = _engine(fake_api, tmp_path, live=False)                  # uang asli dimatikan di pengaturan
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    for change in (dict(), dict(live=True)):
        eng.edge = replace(eng.edge, **change)
        eng.ledger.settings = replace(eng.ledger.settings, batas_rugi_harian=0.5 if change else 40.0)
        for _ in range(3):
            now[0] += 700
            eng._idle_watch()
        assert eng.blocked()["code"] == ("batas" if change else "simulasi") and eng.telegram.msgs == []
    eng.telegram = None                                               # tanpa Telegram tetap jalan
    eng.ledger.settings = replace(eng.ledger.settings, batas_rugi_harian=40.0)
    eng.trader.enabled = False
    for _ in range(3):
        now[0] += 700
        eng._idle_watch()
    assert eng._idle[0] == "tombol" and eng._idle[2]


# ---------------------------------------------------------------------- dashboard & perintah
@pytest.fixture()
def shop(multi_dashboard, fake_api, tmp_path, monkeypatch):
    """Dashboard dengan auto-tembak uang asli (API tiruan), tombolnya OFF."""
    base, engines, _ = multi_dashboard
    for name in ("BOT_DASHBOARD_PASSWORD",):
        monkeypatch.delenv(name, raising=False)
    switch = AutoSwitch(str(tmp_path / "auto.json"))
    for eng in engines.values():
        eng.trader = make_trader(fake_api, mode="nyata")
        eng.trader.switch, eng.trader.ready = switch, True
        eng.trader.log = lambda kind, msg, eng=eng: eng.emit(kind, msg)
        eng.edge = replace(eng.edge, live=True, routine_mode=True, routine_stake=1.0, live_assets=("BTC-5M",))
        eng.last_step_wall = time.time()
        eng.peers = list(engines.values())
    env = tmp_path / "bot.env"
    env.write_text("BOT_DASHBOARD_PASSWORD=rahasia\n")
    args = ["--url", base, "--env-file", str(env), "--data", str(tmp_path)]
    return base, engines, switch, args


def test_turning_buying_on_and_off_with_one_command(shop, capsys, tmp_path):
    base, engines, switch, args = shop
    assert _req(base + "/healthz").read().decode().startswith("ok · beli: tertahan (tombol)")
    assert main(["cek-vps", "--singkat", *args]) == 0
    out = capsys.readouterr().out
    assert out.startswith("SIAP MEMBELI?\n❌ BELUM\n Sebab: tombol auto-tembak OFF") and "CEK VPS" not in out
    assert main(["beli", "nyala", *args]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PEMBELIAN OTOMATIS DINYALAKAN\n✅ YA, pakai uang asli") and "BTC 5M · $1.00" in out
    assert switch.enabled and json.loads((tmp_path / "auto.json").read_text()) == {"enabled": True}
    text = _req(base + "/healthz").read().decode()
    assert text.startswith("ok · beli: siap") and "$" not in text and "0x" not in text
    assert main(["beli", "mati", *args]) == 0
    out = capsys.readouterr().out
    assert "DIMATIKAN" in out and "btc5m-nyala" in out and max(map(len, out.splitlines())) <= 44 and not switch.enabled
    assert "rahasia" not in out
    state = json.loads(_req(base + "/api/state", "rahasia").read())
    assert state["block"]["code"] == "tombol" and state["version"] == ready.code_version()
    page = _req(base + "/", "rahasia").read().decode()
    assert 'id="buyBar"' in page and "renderBuying(d.block" in page and "MATIKAN auto-tembak?" in page


def test_commands_explain_what_is_wrong(shop, capsys, tmp_path, monkeypatch):
    base, engines, switch, args = shop
    monkeypatch.setattr(time, "sleep", lambda s: None)
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock.__setitem__(0, clock[0] + 5) or clock[0])
    empty = tmp_path / "kosong.env"
    empty.write_text("")
    assert main(["beli", "nyala", "--url", base, "--env-file", str(empty)]) == 1
    assert "Password dashboard tidak ditemukan" in capsys.readouterr().out
    assert main(["cek-vps", "--singkat", "--url", base, "--env-file", str(empty)]) == 1
    assert "❌ BELUM: password dashboard tidak terbaca" in capsys.readouterr().out
    dead = ["--url", "http://127.0.0.1:9", "--env-file", str(tmp_path / "bot.env"), "--data", str(tmp_path)]
    assert main(["beli", "nyala", *dead]) == 1 and "[GAGAL]" in capsys.readouterr().out
    assert main(["cek-vps", "--singkat", "--tunggu", "20", *dead]) == 1
    assert "❌ BELUM: dashboard tidak terjangkau" in capsys.readouterr().out
    for eng in engines.values():                      # API putus: tetap dijawab, setelah menunggu
        eng.trader.ready, eng.trader.last_error = False, "HTTP 403: dilarang"
    assert main(["beli", "nyala", *args]) == 0
    out = capsys.readouterr().out
    assert "❌ BELUM" in out and "belum tersambung: HTTP" in out and switch.enabled
    for eng in engines.values():
        eng.trader = None
    assert main(["beli", "nyala", *args]) == 1 and "belum dikonfigurasi" in capsys.readouterr().out


LOG = """1798303104.5 Binance-Bot python[7]: [BTC 5m auto] 🤖 ORDER DIKIRIM RUTIN BTC 5m NAIK $5.00: x, sisa 97 dtk. order 1.
1798304000.1 Binance-Bot systemd[1]: Stopping btc5m-bot.service - BTC 5M Sniper...
1798304001.2 Binance-Bot systemd[1]: Stopped btc5m-bot.service - BTC 5M Sniper (bot sinyal + dashboard web).
1798304008.0 Binance-Bot systemd[1]: Started btc5m-bot.service - BTC 5M Sniper (bot sinyal + dashboard web).
1798304010.0 Binance-Bot python[8]: [BTC 5m warning] API prediksi belum siap (dicoba lagi tiap 20 detik): HTTP 403
1798304020.0 Binance-Bot python[8]: [BTC 15m warning] Auto-tembak: waktu habis
1798304100.0 Binance-Bot python[8]: [BTC 5m warning] Koneksi WebSocket putus
1798305000.0 Binance-Bot python[8]: [BTC 5m auto] ❌ GAGAL RUTIN BTC 5m NAIK $1.00: arah kuat, sisa 97 dtk. Your order amount is too small.
1798305100.0 Binance-Bot systemd[1]: Stopped btc5m-bot.service - BTC 5M Sniper (bot sinyal + dashboard web).
baris rusak
1798340000.0 Binance-Bot systemd[1]: Started btc5m-bot.service - BTC 5M Sniper (bot sinyal + dashboard web).
1798378000.0 Binance-Bot systemd[1]: Stopped btc5m-bot.service - BTC 5M Sniper (bot sinyal + dashboard web).
"""


def test_the_log_tells_why_nothing_was_bought(monkeypatch):
    monkeypatch.setattr(health, "_run", lambda cmd, timeout=8.0: LOG)
    rows = health.recent_trouble(now=NOW)
    assert rows == [("Gangguan API", 1798304020.0, "waktu habis", 2),
                    ("Order ditolak", 1798305000.0, "Your order amount is too small.", 1),
                    ("Bot sempat mati", 1798305100.0, "9 jam 41 mnt", 1), ("Bot sempat mati", 1798378000.0, "13 mnt", 1)]
    text = ready.trouble_lines(rows, 420)
    assert text[0] == " Gangguan API: 2x, terakhir 26-12 23:53," and max(map(len, text)) <= 44
    assert any("too small" in line for line in text) and any(line.startswith(" Bot sempat mati: 27-12 00:11") for line in text)
    monkeypatch.setattr(health, "_run", lambda cmd, timeout=8.0: None)            # bukan VPS systemd
    assert health.recent_trouble() == [] and "tidak ada order ditolak" in ready.trouble_lines([], 420)[0]


def test_full_check_starts_with_the_answer(shop, capsys, monkeypatch, tmp_path):
    base, engines, switch, args = shop
    monkeypatch.setattr(health, "_run", lambda cmd, timeout=8.0: None)
    monkeypatch.setattr(health, "public_domain", lambda caddyfile="": None)
    switch.set(True)
    os.utime(tmp_path / "auto.json", (NOW, NOW))
    assert ready.switch_time(str(tmp_path)) == NOW and ready.switch_time(str(tmp_path / "x")) is None
    book = Ledger(str(tmp_path / "lain"))
    book.add_bet(int(time.time()) // 300 * 300, "NAIK", 1.0, 1.2, source="edge")
    main(["cek-vps", *args[:-1], str(tmp_path / "lain")])
    out = capsys.readouterr().out
    assert out.startswith("SIAP MEMBELI?\n✅ YA") and "Hari ini: 1 beli · 0 untung 0 rugi" in out
    assert "CEK VPS & BOT" in out and "KESIMPULAN" in out and "Log 24 jam: tidak ada order ditolak" in out
