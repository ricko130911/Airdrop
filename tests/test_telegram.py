from btc5m_bot.telegram import Telegram

ROUND = 1796190300


class FakeResp:
    def __init__(self, code=200, ok=True):
        self.status_code = code
        self.headers = {"Content-Type": "application/json"}
        self._ok = ok
        self.text = ""

    def json(self):
        return {"ok": self._ok, "description": "Bad Request: chat not found" if not self._ok else ""}


class FakeSession:
    def __init__(self, code=200, ok=True):
        self.calls = []
        self.code, self.ok = code, ok

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        return FakeResp(self.code, self.ok)


def tg(**kw):
    return Telegram("123:ABC", "999", zone_offset_minutes=420, session=FakeSession(**kw))


def test_send_sync_uses_html_and_reports_errors():
    t = tg()
    ok, err = t.send_sync("<b>halo</b>")
    url, body = t.session.calls[0]
    assert ok and url.endswith("/bot123:ABC/sendMessage")
    assert body["parse_mode"] == "HTML" and body["chat_id"] == "999"
    bad = tg(code=400, ok=False)
    ok, err = bad.send_sync("x")
    assert not ok and "chat not found" in err


def test_buy_message_contents():
    text = tg().fmt_buy("NAIK", ROUND, ROUND + 300, 19.49, 25.17, 0.883, 0.093, 58, 60044.33, 60007.68,
                        balance=105.68, today=5.68)
    assert "🟢 <b>BELI</b> ▲ <b>NAIK</b>" in text
    assert "12:45–12:50 WIB" in text and "sisa 58 dtk" in text
    assert "<code>$19.49</code>" in text and "77.4%" in text and "model 88.3%" in text
    assert "+9.3 poin" in text and "<code>$25.17</code>" in text and "+$5.68" in text
    assert "+36.65" in text and "Saldo $105.68" in text


def test_result_messages():
    t = tg()
    win = t.fmt_result({"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "jumlah": 19.49,
                        "untuk_dimenangkan": 25.17, "pnl": 5.68, "target": 60007.68, "harga_akhir": 60054.69},
                       {"balance": 105.68, "pnl_today": 5.68, "wins": 1, "losses": 0, "roi": 0.2914})
    assert "🏆 <b>MENANG!</b>" in win and "+$5.68" in win and "+29.1%" in win and "1 menang / 0 kalah" in win
    loss = t.fmt_result({"status": "KALAH", "sisi": "TURUN", "ronde_mulai_epoch": ROUND, "jumlah": 20,
                         "untuk_dimenangkan": 26, "pnl": -20, "target": 60000, "harga_akhir": 60010},
                        {"balance": 85.68, "pnl_today": -14.32, "wins": 1, "losses": 1, "roi": -0.36,
                         "stop_today": True}, cooldown_minutes=30)
    assert "🔴 <b>KALAH</b>" in loss and "−$20.00" in loss and "Batas rugi harian" in loss
    assert "Jeda 30 menit" in loss


def test_fail_message_escapes_html():
    text = tg().fmt_fail("TURUN", ROUND, 10, "harga <99%> & lain")
    assert "&lt;99%&gt; &amp; lain" in text and "tidak terpakai" in text


def test_from_env(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert Telegram.from_env() is None
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "5")
    t = Telegram.from_env(420)
    assert t is not None and not t.send_sim


def test_start_message_with_today_recap_and_status():
    t = tg()
    bets = [{"status": "MENANG", "sisi": "TURUN", "ronde_mulai_epoch": ROUND, "jumlah": 20, "pnl": 5.82},
            {"status": "TERBUKA", "sisi": "NAIK", "ronde_mulai_epoch": ROUND + 300, "jumlah": 19.49, "pnl": None}]
    text = t.fmt_start("nyata", "Edge scan", "0x765b…7609", 121.06,
                       {"wins": 4, "losses": 0, "pnl_today": 21.06}, bets)
    assert "💰 UANG ASLI" in text and "Rekap hari ini" in text and "4 menang / 0 kalah" in text
    assert "+$21.06" in text and "✅" in text and "+$5.82" in text and "(terbuka)" in text
    st = t.status()
    assert st["enabled"] and st["sent"] == 0
    bad = tg(code=401, ok=False)
    bad.send_sync("x")
    assert bad.status()["failed"] == 1 and "401" in bad.status()["last_error"]


def _summary():
    coin = {"bets": 0, "wins": 0, "losses": 0, "pnl_today": 0.0, "pnl_total": 0.0, "open_amount": 0.0}
    return {"balance": 317.57, "pnl_today": 14.26, "pnl_total": 217.57, "wins": 92, "losses": 22, "roi": 0.1,
            "live_since": ROUND - 8 * 86400, "live_for": 8 * 86400, "settings": {"modal_awal": 100.0},
            "target_today": 200.0, "target_hit": False, "day_start": ROUND - 3600,
            "by_asset": {"BTC": {**coin, "bets": 31, "wins": 30, "losses": 1, "pnl_today": 18.55,
                                 "pnl_total": 168.41},
                         "BNB": {**coin, "bets": 46, "wins": 31, "losses": 15, "pnl_today": -2.44,
                                 "pnl_total": -1.19},
                         "NVDA": {**coin, "bets": 1, "wins": 1, "pnl_total": 0.82},
                         "SKHYNIX": {**coin, "bets": 1, "losses": 1, "pnl_today": -20.0, "pnl_total": -20.0},
                         "MU": {**coin},                                       # belum pernah bertaruh
                         "XAU": {**coin, "open_amount": 2.0}}}


def test_title_on_every_message():
    t = tg()
    for text in (t.fmt_buy("NAIK", ROUND, ROUND + 300, 10, 12), t.fmt_fail("NAIK", ROUND, 10, "x"),
                 t.fmt_result({"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "jumlah": 10,
                               "untuk_dimenangkan": 12, "pnl": 2}, None)):
        assert text.startswith("🔶 <b>EXCHANGE BINANCE</b> 🔶\n")
    plain = Telegram("1:x", "2", title="")
    assert plain.fmt_fail("NAIK", ROUND, 10, "x").startswith("⚠️")


def test_title_from_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "5")
    monkeypatch.setenv("TELEGRAM_JUDUL", "Binance <Bot>")
    assert "🔶 <b>BINANCE &lt;BOT&gt;</b> 🔶" in Telegram.from_env(420).fmt_fail("NAIK", ROUND, 10, "x")
    monkeypatch.delenv("TELEGRAM_JUDUL")
    assert "EXCHANGE BINANCE" in Telegram.from_env(420).fmt_fail("NAIK", ROUND, 10, "x")


def test_result_shows_total_pnl_and_coin_summary():
    from btc5m_bot.telegram import coin_rows

    text = tg().fmt_result({"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": ROUND, "jumlah": 10,
                            "untuk_dimenangkan": 12, "pnl": 2, "waktu": ROUND}, _summary())
    assert "🚀 Total PnL <b>+$217.57</b> (<b>+217.6%</b> modal) sejak 24-11-2026" in text
    assert "92 menang / 22 kalah (81%)" in text and "Ringkasan semua koin" in text
    assert "<code>█░░░░░░░░░</code> 7%" in text                        # target $200, hari ini $14.26
    table = text[text.index("<pre>") + 5:text.index("</pre>")].split("\n")
    assert table[0].split() == ["KOIN", "M/K", "HARI", "INI", "TOTAL"]
    assert all(len(row) <= 32 for row in table)
    names = [row.split()[0] for row in table[2:-2]]
    assert names == ["BTC", "XAU", "BNB", "SAHAM"]                      # urut total; saham digabung
    assert table[2].split() == ["BTC", "30/1", "+18.55", "+168.41"]
    assert table[-1].split() == ["TOTAL", "62/17", "-3.89", "+148.04"]
    saham = [r for r in coin_rows(_summary()) if r["name"] == "SAHAM"][0]
    assert saham["count"] == 2 and saham["pnl_total"] == -19.18


def test_buy_shows_total_pnl():
    text = tg().fmt_buy("NAIK", ROUND, ROUND + 300, 10, 12, summary=_summary())
    assert "💼 Saldo $317.57 · Hari ini +$14.26" in text and "Total PnL <b>+$217.57</b>" in text
    assert "<pre>" not in text


def test_telegram_test_command_uses_real_ledger(tmp_path, monkeypatch):
    from btc5m_bot.cli import _telegram_sample_summary
    from btc5m_bot.ledger import Ledger

    monkeypatch.chdir(tmp_path)
    summary, real = _telegram_sample_summary(420, ROUND)
    assert not real and summary["by_asset"]                            # belum ada data: contoh
    led = Ledger(str(tmp_path / "data"))
    led.add_bet(ROUND, "NAIK", 10, 12, now=ROUND, source="edge", asset="ETH")
    led.settle_round(ROUND, 100.0, 101.0)
    summary, real = _telegram_sample_summary(420, ROUND + 600)
    assert real and summary["pnl_total"] == 2.0 and list(summary["by_asset"]) == ["ETH"]
