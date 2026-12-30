"""Kabar ke Telegram: isinya benar, tidak dobel, dan tokennya tidak bocor."""
import json
import logging
import random
import re
import stat
import sys
import threading
import time
import traceback
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests

from kbot import __main__ as cli, config, telegram, ui
from kbot.config import Config
from kbot.engine import day_start
from kbot.kalshi import Book, fee
from kbot.martingale import FLIP, MOST
from kbot.store import Store
from kbot.telegram import CHECK, LONG, News, Telegram, TelegramError
from test_asli import hp, past, trial  # noqa: F401
from test_bot import T0, clock, make, play  # noqa: F401
from test_lima import cmd, fresh, lima, tickers, write  # noqa: F401
from test_martingale import BACK, EVEN, steady
from test_martingale_asli import FATES, FLIPPED, Meja, bought, flips  # noqa: F401

# Disusun di sini, supaya tidak dikira token sungguhan yang ikut tersimpan.
TOKEN = "123456789:" + "tes_" * 8 + "-xyz"
SLEEP, NOW = time.sleep, time.time


class Server:
    """Telegram tiruan di komputer ini."""

    def __init__(self):
        self.got = []      # pesan yang sampai
        self.asked = []    # semua permintaan: (metode, isi)
        self.answers = []  # nasib permintaan berikutnya; habis = biasa
        self.updates = []
        self.chats = {"77", 77}
        self.go = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                outer.reply(self)

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, args=(.01,),
                         daemon=True).start()

    def close(self):
        self.go.set()
        self.http.shutdown()
        self.http.server_close()

    def reply(self, h):
        body = json.loads(h.rfile.read(int(h.headers["Content-Length"])))
        _, bot, method = h.path.split("/")
        self.asked.append((method, body))
        fate = self.answers.pop(0) if self.answers else None
        if fate == "putus":  # sambungannya ditutup tanpa jawaban
            h.close_connection = True
            return
        code, data = fate if isinstance(fate, tuple) else self.usual(
            bot, method, body)
        if fate == "gantung":  # sampai, tapi jawabannya tidak pernah datang
            self.go.wait(20)
            h.close_connection = True
            return
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        h.send_response(code)
        h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(raw)

    def usual(self, bot, method, body):
        if bot != f"bot{TOKEN}":
            return no(401, "Unauthorized")
        if method == "getMe":
            return 200, {"ok": True, "result": {
                "id": 123456789, "is_bot": True, "username": "tes_kbot"}}
        if method == "getUpdates":
            assert set(body) == {"timeout"}  # tidak menghapus, tidak mengubah
            found = self.updates.pop(0) if self.updates else []
            return found if isinstance(found, tuple) else (
                200, {"ok": True, "result": found})
        assert method == "sendMessage" and set(body) == {"chat_id", "text"}
        assert 1 <= len(body["text"].encode("utf-16-le")) // 2 <= 4096
        if body["chat_id"] not in self.chats:
            return no(400, "Bad Request: chat not found")
        self.got.append(body["text"])
        return 200, {"ok": True, "result": {"message_id": len(self.got)}}


def no(code, text, **more):
    return code, {"ok": False, "error_code": code, "description": text, **more}


def slow_down(sec):
    return no(429, f"Too Many Requests: retry after {sec}",
              parameters={"retry_after": sec})


@pytest.fixture
def tg(monkeypatch):
    s = Server()
    monkeypatch.setattr(Telegram, "BASE", s.url)
    monkeypatch.setattr(Telegram, "PATIENCE", (2, .3))
    yield s
    s.close()


def reporter(e, **kw):
    """Pengirimnya, sudah tersambung ke database mesin ini."""
    n = News(replace(e.cfg, telegram_token=TOKEN, telegram_chat="77", **kw))
    n.db = e.db
    n.step(clock[0])
    return n


def tell(n, tg, after=0):
    """Kabar yang keluar sekarang, sesudah `after` detik."""
    clock[0] += after
    before = len(tg.got)
    n.step(clock[0])
    return tg.got[before:]


def news(n, tg):
    """Semua yang masih menunggu, pesan demi pesan."""
    out = []
    while True:
        more = tell(n, tg)
        if not more:
            return out
        out += more


# --- bertanya ke Telegram ---
def test_answers_and_refusals(tg):
    api = Telegram(TOKEN)
    assert api.name() == "tes_kbot"
    api.send("77", "halo")
    assert tg.got == ["halo"]
    for answer, code, wait, text in (
            (no(403, "Forbidden: bot was blocked by the user"), 403, 0,
             "Forbidden: bot was blocked by the user"),
            (slow_down(35), 429, 35, "Too Many Requests: retry after 35"),
            ((502, b"<html>Bad Gateway</html>"), 502, 0, "HTTP 502"),
            ((200, b"halaman login wifi"), 500, 0, "HTTP 200"),
            ((200, b"[]"), 500, 0, "HTTP 200"),
            ((500, {"ok": False}), 500, 0, "HTTP 500"),
            (no(400, "x" * 500), 400, 0, "x" * 120)):
        tg.answers = [answer]
        with pytest.raises(TelegramError) as e:
            api.send("77", "halo")
        assert (e.value.code, e.value.wait, str(e.value), e.value.sent) == (
            code, wait, text, False)
    with pytest.raises(TelegramError, match="Unauthorized"):
        Telegram(TOKEN + "x").name()


@pytest.mark.parametrize("fate,sent", [("gantung", True), ("putus", False),
                                       ("mati", False), ("alamat", False)])
def test_the_token_is_never_in_an_error(tg, monkeypatch, fate, sent):
    """Kesalahan `requests` memuat alamat lengkap, jadi juga tokennya."""
    if fate == "mati":
        tg.http.shutdown(), tg.http.server_close()
        monkeypatch.setattr(tg, "close", lambda: None)
    if fate == "alamat":
        monkeypatch.setattr(Telegram, "BASE", "http://[")
    tg.answers = [fate]
    # Memang ada di kesalahan aslinya:
    if fate == "mati":
        with pytest.raises(requests.RequestException) as raw:
            requests.post(f"{tg.url}/bot{TOKEN}/getMe", timeout=1)
        assert TOKEN in str(raw.value)
    with pytest.raises(TelegramError) as e:
        Telegram(TOKEN).name()
    assert e.value.code == 0 and e.value.sent is sent
    assert e.value.__context__ is None is e.value.__cause__
    text = "".join(traceback.format_exception(e.value)) + repr(e.value)
    assert TOKEN not in text and "tes_" not in text


def test_amounts():
    assert [telegram.money(v) for v in (0, -.004, .005, -.006, 1234.5)] == [
        "+$0.00", "+$0.00", "+$0.01", "-$0.01", "+$1,234.50"]


# --- jalur yang biasa ---
def test_a_purchase_and_its_result(make, tg):  # noqa: F811
    e = trial(make, 10., trial_now=1)
    n = reporter(e)
    assert tg.got == [] and e.db.get("telegram") == "77"
    play(e)
    [r] = e.db.q("SELECT * FROM trades WHERE mode='live'")
    cost = r["price"] + r["fees"]
    clock[0] = r["ts"] + 4
    assert tell(n, tg) == []  # sedang dicocokkan dengan catatan Kalshi
    [text] = tell(n, tg, 1)
    left = int(900 + T0 - r["ts"])
    assert text == (
        f"🛒 BTC 15 menit, {hours(T0)}\n"
        f"Beli 1 UP di {100 * r['price']:g}¢, sisa {left // 60}:{left % 60:02}\n"
        f"Modal ${cost:.2f}. Benar +${1 - cost:.2f}, salah -${cost:.2f}")
    assert tell(n, tg, 1) == [] == tell(n, tg, 100)  # sekali saja
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 3)
    assert tell(n, tg) == [
        f"✅ BTC 15 menit, {hours(T0)}: +${1 - cost:.2f}\nUP benar. "
        f"Uji uang asli sejak mulai +${1 - cost:.2f}"]
    assert tell(n, tg, 1) == []
    assert reporter(e).told(f"hasil:{r['id']}") and tell(n, tg) == []


def hours(start, mins=15):
    a, b = (time.strftime("%H.%M", time.gmtime(t + 7 * 3600))
            for t in (start, start + 60 * mins))
    return f"{a}-{b}"


def test_other_lanes_and_a_loss(lima, tg):  # noqa: F811
    e = lima(trial_usd=40, trial_five=2., trial_mid=2.)
    fresh(e)
    n = reporter(e)
    for i, (t, lane, close) in enumerate((
            ("KXBTC5M-1", "lima", T0 + 300), ("KXETH15M-1", "tengah", T0 + 900),
            ("KXSOL15M-1", "kripto", T0 + 900))):
        e.db.q("INSERT INTO markets(ticker,close_ts) VALUES(?,?)", t, close)
        e.db.q("INSERT INTO lanes VALUES(?,?)", t, lane)
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','no',2,.965,.006,.97,"
               "'filled',NULL)", f"n{i}", t, T0 + 100 + i)
        # Simulasinya tidak ikut dikabarkan.
        e.db.q("INSERT INTO trades VALUES(?,?,?,'paper','no',2,.965,.006,.97,"
               "'filled',NULL)", f"p{i}", t, T0 + 100 + i)
    clock[0] = T0 + 120
    [text] = tell(n, tg)
    five, eth, sol = text.split("\n\n")  # urut waktunya
    assert five.startswith(f"🛒 BTC 5 menit, {hours(T0, 5)}\n"
                           "Beli 2 DOWN di 96.5¢, sisa 3:20\n")
    assert eth.startswith(f"🛒 ETH 15 menit (tengah), {hours(T0)}\n")
    assert sol.startswith(f"🛒 SOL 15 menit, {hours(T0)}\n")
    assert sol.endswith("Modal $1.94. Benar +$0.06, salah -$1.94")
    e.db.q("UPDATE markets SET result='yes' WHERE ticker='KXETH15M-1'")
    e.db.q("UPDATE trades SET pnl=-1.936 WHERE id='n1'")
    [text] = tell(n, tg, 900)
    assert text == (f"❌ ETH 15 menit (tengah), {hours(T0)}: -$1.94\nUP benar. "
                    "Uji uang asli sejak mulai -$1.94")


@pytest.mark.parametrize("status,count,told", [
    ("sent", 1, None), ("empty", 0, None), ("filled", 0, None),
    ("filled", 1, False), ("unsure", 1, True)])
def test_only_orders_that_were_filled(make, tg, status, count, told):  # noqa: F811
    e = trial(make)
    n = reporter(e)
    e.db.q("INSERT INTO markets(ticker,close_ts) VALUES('KXBTC15M-1',?)",
           T0 + 900)
    e.db.q("INSERT INTO trades VALUES('a','KXBTC15M-1',?,'live','yes',?,.5,.02,"
           ".6,?,NULL)", T0 + 60, count, status)
    clock[0] = T0 + 70
    got = tell(n, tg)
    assert len(got) == (told is not None)
    if got:
        assert ("Belum pasti, cek juga di Kalshi" in got[0]) is told


@pytest.mark.parametrize("usd,since,ends", [
    (9, T0, ". Uji uang asli sejak mulai +$1.23"), (9, T0 + 1, ""),
    (0, T0, "")])
def test_total_counts_from_the_start_of_the_trial(make, tg, usd,  # noqa: F811
                                                  since, ends):
    """Tidak ditulis kalau ujinya tidak menyala, atau belum menyala waktu itu."""
    e = trial(make)
    n = reporter(e, trial_usd=usd, trial_from=since)
    for i, (ts, pnl) in enumerate(((T0 - 50, 5), (T0, .75), (T0, .48))):
        t = f"KXBTC15M-{i}"
        e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')",
               t, T0 + 900 + i)
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',1,.5,.02,.6,"
               "'filled',?)", f"a{i}", t, ts, pnl)
        if i < 2:
            n.done([(f"hasil:a{i}", "")], T0)
    [text] = tell(n, tg, 910)
    assert text.endswith(f": +$0.48\nUP benar{ends}")


def test_what_happened_before_is_not_news(make, tg):  # noqa: F811
    e = trial(make)
    e.db.q("INSERT INTO markets(ticker,close_ts,result) "
           "VALUES('KXBTC15M-0',?,'yes'),('KXBTC15M-1',?,NULL)", T0, T0 + 900)
    for i, pnl in ((0, .4), (1, None)):
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',1,.5,.02,.6,"
               "'filled',?)", f"a{i}", f"KXBTC15M-{i}", T0 - 300 + 400 * i, pnl)
    clock[0] = T0 + 200
    n = reporter(e)
    assert tell(n, tg, 1) == []
    # Tapi hasil posisi yang sedang berjalan saat itu tetap kabar.
    e.db.q("UPDATE markets SET result='no' WHERE ticker='KXBTC15M-1'")
    e.db.q("UPDATE trades SET pnl=-.52 WHERE id='a1'")
    [text] = tell(n, tg, 720)
    assert text.startswith("❌ BTC 15 menit") and "-$0.52" in text
    # Chat lain: mulai dari yang baru lagi.
    clock[0] += 5
    m = News(replace(n.cfg, telegram_chat="88"))
    m.db = e.db
    m.step(clock[0])
    assert e.db.get("telegram") == "88" and tell(m, tg, 5) == []


def test_old_news_is_dropped_after_a_long_break(make, tg):  # noqa: F811
    e = trial(make)
    n = reporter(e)
    now = clock[0] = T0 + 10 * 86400
    for i, (age, pnl) in enumerate((
            (3590, None), (3700, None), (3700, .4), (86400, .3),
            (2 * 86400 + 60, .2))):
        t = f"KXBTC15M-{i}"
        e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,?)", t,
               now - age + 600, pnl and "yes")
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',1,.5,.02,.6,"
               "'filled',?)", f"a{i}", t, now - age, pnl)
    [text] = tell(n, tg)
    parts = text.split("\n\n")  # urut waktunya
    assert [x[0] for x in parts] == ["✅", "🛒", "✅"]
    assert "+$0.30" in parts[0] and "+$0.40" in parts[2]


# --- martingale ---
def parts(text):
    return dict(zip(("title", "deal", "have", "if"), text.split("\n")))


def test_martingale_round_with_a_flip(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    assert tell(n, tg) == []  # belum dicocokkan
    t.see(698, .51)
    one = 2 * .51 + fee(.51, 2)
    [text] = tell(n, tg)
    title = f"MARTINGALE BTC, {hours(T0)}"
    assert text == (
        f"🛒 {title}\nBeli 2 UP di 51¢, sisa 11:40\n"
        f"Posisi: UP 2, DOWN 0 kontrak, modal ${one:.2f}\n"
        f"Kalau UP benar +${2 - one:.2f}, DOWN benar -${one:.2f}")
    [(_, side, k, _)] = t.see(300, BACK, FLIP)
    t.see(290, BACK, FLIP)
    two = one + k * FLIP + fee(FLIP, k)
    [text] = tell(n, tg)
    assert side == "no" and text == (
        f"🔄 {title}\nBerbalik: beli {k} DOWN di 80¢, sisa 5:00\n"
        f"Posisi: UP 2, DOWN {k} kontrak, modal ${two:.2f}\n"
        f"Kalau UP benar -${two - 2:.2f}, DOWN benar +${k - two:.2f}")
    assert k - two >= 1
    t.end("no")
    [text] = tell(n, tg)
    assert text == (
        f"✅ {title}: +${k - two:.2f}\n"
        f"DOWN benar. Punya UP 2, DOWN {k} kontrak, modal ${two:.2f}\n"
        f"Sejak mulai +${k - two:.2f}, sisa batas rugi ${20 + k - two:.2f}")
    assert tell(n, tg, 60) == []


def test_the_example_in_the_readme(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    t.see(477, BACK, FLIP)
    t.see(470, BACK, FLIP)
    text = news(n, tg)[-1].split("\n\n")[-1]
    assert f"```\n{text}\n```" in (config.BASE / "README.md").read_text()


def test_martingale_that_is_fooled(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    t.see(300, BACK, FLIP)
    t.see(290, .80, .21)  # gocek: dibiarkan
    t.end("yes")
    lost = t.api.money - 1000
    assert lost < -7
    [text] = tell(n, tg)
    # Selama Telegram tidak ditanya rondenya sudah selesai: cukup hasilnya.
    assert text.startswith(f"❌ MARTINGALE BTC, {hours(T0)}: -${-lost:.2f}\n"
                           "UP benar, kena gocek. Punya UP 2, DOWN ")
    assert text.endswith(f"\nSejak mulai -${-lost:.2f}, sisa batas rugi "
                         f"${20 + lost:.2f}")


def test_a_loss_without_a_flip_is_not_called_a_fake_out(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.end("no")
    [text] = tell(n, tg)
    assert text.startswith("❌ ") and "gocek" not in text
    assert "DOWN benar. Punya UP 2, DOWN 0 kontrak" in text


def test_result_counts_only_this_attempt(flips, tg):  # noqa: F811
    t = Meja(flips)
    t.next()
    for result in ("no", "yes"):  # percobaan yang lama: rugi, lalu untung
        t.see(700, .45, p=.6)
        t.see(690, .45, p=.6)
        t.end(result)
        t.next()
    t.see(700, .45, p=.6)
    t.see(690, .45, p=.6)
    running, at = t.m, clock[0]
    n = reporter(t.e)
    t.end("yes")
    won = 2 - 2 * .45 - fee(.45, 2)
    ends = []
    for kw in ({"martingale_from": at - 11}, {"martingale_from": at - 9},
               {"martingale_usd": 0}, {"mode": "paper"}):
        t.e.db.q("DELETE FROM told WHERE id LIKE 'ronde:%'")
        n.done([(f"ronde:{r[0]}", "") for r in t.e.db.q(
            "SELECT DISTINCT ticker FROM flips_asli WHERE ticker!=?",
            running.ticker)], clock[0])
        n.cfg = replace(t.e.cfg, telegram_token=TOKEN, telegram_chat="77", **kw)
        [text] = tell(n, tg)
        assert f": +${won:.2f}\n" in text
        ends.append(text.split("\n", 2)[2:])
    assert ends == [[f"Sejak mulai +${won:.2f}, sisa batas rugi "
                     f"${20 + won:.2f}"], [], [], []]


def test_the_rest_of_the_limit_is_never_negative(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e, martingale_usd=1.)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.end("no")
    [text] = tell(n, tg)
    assert text.endswith("sisa batas rugi $0.00")


def test_a_result_that_is_very_late(flips, tg):  # noqa: F811
    """Kalshi belum mengumumkan hasilnya: pembelian yang lewat satu jam bukan
    kabar lagi, tapi hasilnya nanti tetap dikirim, sesudah kabar yang lebih
    dulu terjadi."""
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    bought_at = t.m.close_ts - 700
    clock[0] = bought_at + 3601
    assert tell(n, tg) == []
    clock[0] = bought_at + 3599
    t.e.db.q("INSERT INTO markets(ticker,close_ts) VALUES('KXETH15M-1',?)",
             t.m.close_ts)
    t.e.db.q("INSERT INTO trades VALUES('a','KXETH15M-1',?,'live','yes',1,.5,"
             ".02,.6,'filled',NULL)", bought_at + 300)
    t.e.db.q("UPDATE markets SET result='yes' WHERE ticker=?", t.m.ticker)
    [text] = tell(n, tg)
    assert [x.split(",")[0] for x in text.split("\n\n")] == [
        "🛒 ETH 15 menit", "✅ MARTINGALE BTC"]


def test_locked_profit(flips, tg):  # noqa: F811
    t = Meja(flips, martingale=.5)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    assert len(tell(n, tg)) == 1
    assert t.see(580, .80, .19)[0][1:3] == ("no", 2)
    t.see(570, .80, .19)
    [text] = tell(n, tg)
    p = parts(text)
    assert p["title"].startswith("🔒 ")
    assert p["deal"] == "Untung dikunci: beli 2 DOWN di 19¢, sisa 9:40"
    a, b = re.findall(r"[+-]\$[\d.]+", p["if"])
    assert a == b and a.startswith("+$0.5")


@pytest.mark.parametrize("fate", sorted(FATES))
def test_order_fates(flips, tg, fate):  # noqa: F811
    """Yang dikabarkan hanya yang sudah pasti terbeli, dengan jumlah aslinya."""
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.api.fates = [fate]
    t.api.late = 7
    t.see(700, .51)
    t.see(695, .51)
    early = tell(n, tg)
    assert early == []
    t.api.fates = ["tolak"] * 9
    for left in range(690, 660, -2):
        t.see(left, .51)
    got = "\n".join(news(n, tg))
    count = t.api.sent[0][5] if t.api.sent else 0
    if count:
        assert f"Beli {count:g} UP di 51¢, sisa 11:40\n" in got
    else:
        assert "Beli" not in got
    t.end("yes")
    got = "\n".join(news(n, tg))
    assert ("✅" in got) is bool(count) and got.count("MARTINGALE") <= 2


def test_answer_known_but_record_missing(flips, tg):  # noqa: F811
    """Catatan Kalshi tidak kunjung terbaca: dikabarkan sesudah 20 detik."""
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.api.deaf = True
    t.see(700, .51)
    t.see(700 - CHECK + 1, .51)
    assert tell(n, tg) == []
    t.see(700 - CHECK, .51)
    [text] = tell(n, tg)
    assert "Beli 2 UP" in text
    # Rondenya selesai, tapi nasib ordernya belum pasti: hasilnya menunggu.
    t.end("yes")
    assert tell(n, tg) == []
    t.api.deaf = False
    t.next()
    t.see(850, .60)
    [text] = tell(n, tg)
    assert text.startswith("✅ MARTINGALE BTC")


def test_waiting_for_certainty_is_not_news(flips, tg):  # noqa: F811
    """Biasanya hanya sebentar: cukup di dasbor."""
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.api.fates = ["hampa"]
    for left in range(700, 680, -1):
        t.see(left, .51)
    assert look(t.e, n, tg) == []
    assert t.e.db.get("view")["martingale"]["real"]["state"] == "cek"


@pytest.mark.parametrize("seed", range(4))
def test_messages_add_up_to_the_account(flips, tg, seed):  # noqa: F811
    """Puluhan ronde acak dengan gangguan: jumlah di pesan = uang di akun."""
    r = random.Random(seed)
    t = Meja(flips, martingale=(.5, 1., 1.5, 2.)[seed], martingale_usd=900.,
             daily_loss_usd=9e5)
    n = reporter(t.e)
    for _ in range(40):
        t.next()
        prices, result = t.walk(r)
        t.api.late = r.choice([0, 0, 1.5, 4])
        for left, up, down in prices:
            if len(t.api.fates) < 1 and r.random() < .3:
                t.api.fates = [r.choice(sorted(FATES))]
            t.see(left, up, down)
            if r.random() < .8:  # kadang terlambat dilihat
                tell(n, tg)
            if r.random() < .01:
                t.on()
                n.db = t.e.db
        t.end(result)
        tell(n, tg)
    clock[0] += 700  # order yang tak pernah tercatat akhirnya dipastikan
    t.e.wager(None, clock[0], [])
    news(n, tg)
    said = [x for text in tg.got for x in text.split("\n\n")]
    ends = [x for x in said if x[0] in "✅❌"]
    held = {row["ticker"] for row in t.e.db.q(
        "SELECT ticker FROM flips_asli WHERE count>0")}
    assert len(ends) == len(held) > 10
    paid = [float(re.search(r": ([+-])\$([\d.,]+)\n", x).expand(r"\1\2")
                  .replace(",", "")) for x in ends]
    assert sum(paid) == pytest.approx(t.api.money - 1000, abs=.006 * len(ends))
    buys = [x for x in said if x[0] in "🛒🔄🔒"]
    filled = [b for b in bought(t.e) if b[1]]
    assert .6 * len(filled) < len(buys) <= len(filled)
    assert len(set(buys)) == len(buys)
    for x in buys:  # "Posisi" dan "Kalau ... benar" cocok satu sama lain
        up, down, cost = map(float, re.search(
            r"UP ([\d.]+), DOWN ([\d.]+) kontrak, modal \$([\d.]+)", x).groups())
        a, b = (float(v.replace("$", "").replace(",", "")) for v in re.findall(
            r"[+-]\$[\d.,]*\d", x.split("\n")[3]))
        assert (a, b) == (pytest.approx(up - cost, abs=.011),
                          pytest.approx(down - cost, abs=.011))


def test_restart_does_not_repeat(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    assert len(tell(n, tg)) == 1
    t.on()
    n = reporter(t.e)
    assert len(tg.got) == 1 and tell(n, tg, 1) == []
    t.end("yes")
    assert len(tell(n, tg)) == 1


def test_play_money_is_silent(lima, tg):  # noqa: F811
    e = steady(lima(EVEN, only="BTC", mode="paper", trial_usd=0, trial_five=0,
                    martingale=1.), .6)
    n = reporter(e)
    for k in range(2):
        play(e, T0 + 900 * k + 57, 25)
        tell(n, tg)
    play(e, T0 + 1800, 20)
    e.publish(clock[0])
    assert e.martingale.view["now"]["n"] == 2 and news(n, tg) == []


# --- berhenti, jeda, ditolak ---
def look(e, n, tg):
    """Dasbornya diperbarui dulu, seperti saat bot berjalan."""
    for _ in range(3):
        clock[0] += 2.5
        e.publish(clock[0])
    return news(n, tg)


def test_says_once_that_the_goal_is_reached(flips, tg):  # noqa: F811
    t = Meja(flips, martingale_stop=.5)
    n = reporter(t.e, martingale_stop=.5)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.end("yes")
    [text] = look(t.e, n, tg)
    result, stop = text.split("\n\n")
    assert result.startswith("✅ ")
    won = t.api.money - 1000
    assert stop == ("🏁 MARTINGALE BTC berhenti: untung $0.5 tercapai.\n"
                    f"Hasilnya +${won:.2f}. Mulai lagi: kbot asli martingale")
    clock[0] += 5 * 86400
    assert look(t.e, n, tg) == []


def test_says_once_that_the_limit_is_used_up(flips, tg):  # noqa: F811
    t = Meja(flips, martingale_usd=9.)
    n = reporter(t.e, martingale_usd=9.)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.end("no")
    [text] = look(t.e, n, tg)
    assert text.split("\n\n")[1].startswith(
        "🛑 MARTINGALE BTC berhenti: sisa batas rugi tidak cukup.\nHasilnya -$1")
    # Menyalakannya lagi (batas dan waktu mulai baru): kalau habis, kabar baru.
    e = flips(martingale_usd=9., martingale_from=clock[0])
    m = reporter(e, martingale_usd=9., martingale_from=clock[0])
    assert look(e, m, tg) == []
    e.real.balance = 1.
    e.real.show()
    assert len(look(e, m, tg)) == 1


def test_a_view_from_before_the_restart_is_ignored(flips, tg):  # noqa: F811
    """Isinya dari pengaturan yang lama: berhentinya bukan yang sekarang."""
    t = Meja(flips, martingale_stop=.01)
    t.next()
    t.see(700, .51)
    t.see(690, .51)
    t.end("yes")
    for _ in range(3):
        clock[0] += 2.5
        t.e.publish(clock[0])
    assert t.e.db.get("view")["martingale"]["real"]["state"] == "untung"
    clock[0] += 3
    e = flips(martingale_from=clock[0])
    n = reporter(e, martingale_from=clock[0])
    assert news(n, tg) == [] == look(e, n, tg)
    e.real.fail()
    clock[0] += 2.5
    e.publish(clock[0])
    clock[0] += 31  # bot utamanya diam: jangan percaya isi yang lama
    assert news(n, tg) == []
    assert len(look(e, n, tg)) == 1


def test_pause_and_refusal_once_a_day(flips, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    past(t.e, -29.5)
    t.next()
    t.see(700, .51)
    assert look(t.e, n, tg) == [
        "⏸ MARTINGALE BTC jeda: sisa batas rugi hari ini kurang"]
    assert look(t.e, n, tg) == []
    # Alasan yang lain di hari yang sama: kabar sendiri.
    t.e.db.q("DELETE FROM trades")
    t.api.money = 1.0
    t.see(680, .51)
    assert look(t.e, n, tg) == [
        "⏸ MARTINGALE BTC jeda: saldo di bursa kripto kurang"]
    t.api.money = 1000.0
    t.api.fates = ["tolak"]
    t.see(650, .51)
    [text] = look(t.e, n, tg)
    assert text.startswith("⚠️ Kalshi menolak order MARTINGALE BTC: ")
    assert look(t.e, n, tg) == []
    t.e.real.refused = "x" * 5000
    t.e.real.show()
    [text] = look(t.e, n, tg)
    assert text.endswith("BTC: " + "x" * 200) and look(t.e, n, tg) == []
    # Lewat tengah malam (jam setempat) dan masih sama: diingatkan lagi.
    clock[0] = day_start(clock[0], "Asia/Jakarta") + 86400 + 60
    n.born = clock[0]
    assert len(look(t.e, n, tg)) == 1


def test_a_fault_and_the_trial_limit(flips, make, tg):  # noqa: F811
    t = Meja(flips)
    n = reporter(t.e)
    t.e.real.fail()
    assert look(t.e, n, tg) == [
        "⚠️ MARTINGALE BTC berhenti: ada kesalahan (kbot ulang)"]
    e = trial(make, 5.)
    fresh(e)
    n = reporter(e)
    past(e, -4.97)
    assert look(e, n, tg) == ["🛑 UJI UANG ASLI berhenti: batas rugi tercapai.\n"
                              "Hasilnya -$4.97"]
    # Uji yang dimulai lagi lalu habis: kabar baru.
    assert len(look(e, reporter(e, trial_from=T0 + 1), tg)) == 1
    e.refused = "insufficient_balance"
    assert look(e, n, tg) == [
        "⚠️ Kalshi menolak order uji uang asli: insufficient_balance"]


# --- Telegram yang bermasalah ---
def waiting(e, k, count=1):
    """Hasil sebuah pembelian yang belum dikabarkan."""
    for i in range(count):
        t = f"KXBTC15M-{k}x{i}"
        e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')",
               t, clock[0])
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',1,.5,.02,.6,"
               "'filled',.48)", t, t, clock[0] - 300)


def test_waits_as_long_as_telegram_asks(make, tg, caplog):  # noqa: F811
    e = trial(make)
    n = reporter(e)
    waiting(e, 0)
    tg.answers = [slow_down(40)]
    assert tell(n, tg) == [] == tell(n, tg, 39)
    assert [m for m, _ in tg.asked] == ["sendMessage"]
    assert len(tell(n, tg, 1.1)) == 1 and tell(n, tg, 5) == []
    assert "retry after 40" in caplog.text
    waiting(e, 1)
    tg.answers = [slow_down(90_000)]  # paling lama satu jam
    assert tell(n, tg) == [] == tell(n, tg, 3599)
    assert len(tell(n, tg, 2)) == 1


def test_a_pile_of_purchases_fits(make, tg, monkeypatch):  # noqa: F811
    """Telegram menghitung satu 🛒 sebagai dua huruf."""
    e = trial(make)
    n = reporter(e)
    for i in range(90):
        e.db.q("INSERT INTO markets(ticker,close_ts) VALUES(?,?)",
               f"KXBTC15M-{i}", T0 + 900)
        e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',1000,.5,.02,.6,"
               "'filled',NULL)", f"a{i}", f"KXBTC15M-{i}", clock[0])
    clock[0] += 9
    got = news(n, tg)
    assert len(got) == 3 and sum(x.count("🛒") for x in got) == 90
    # Satu kabar yang terlalu panjang pun tetap dikirim, sendirian.
    monkeypatch.setattr(telegram, "LONG", 10)
    waiting(e, 1, 3)
    assert [x.count("✅") for x in news(n, tg)] == [1, 1, 1]


def test_long_outage_then_everything_arrives_once(make, tg, caplog):  # noqa: F811
    e = trial(make)
    n = reporter(e)
    caplog.set_level(logging.INFO)
    tries = []
    for i in range(400):  # 40 menit tanpa Telegram
        if i % 40 == 0:
            waiting(e, i, 6)
        tg.answers = [(502, b"Bad Gateway")]
        before = len(tg.asked)
        assert tell(n, tg, 6) == []
        tries += [clock[0]] * (len(tg.asked) - before)
    gaps = [b - a for a, b in zip(tries, tries[1:])]
    assert gaps[0] <= 12 and 300 <= max(gaps) <= 306 and gaps == sorted(gaps)
    assert caplog.text.count("tertunda") == 1
    tg.answers = []
    clock[0] += 301
    got = news(n, tg)
    assert len(got) == 2 and all(len(x) <= LONG + 200 for x in got)
    titles = [x.split("\n")[0] for text in got for x in text.split("\n\n")]
    assert len(titles) == 60 and caplog.text.count("lancar lagi") == 1
    assert news(n, tg) == [] and n.fails == 0


@pytest.mark.parametrize("answer", [
    no(403, "Forbidden: bot was blocked by the user"),
    no(401, "Unauthorized"), no(400, "Bad Request: chat not found")])
def test_refused_until_the_owner_fixes_it(make, tg, caplog, answer):  # noqa: F811
    e = trial(make)
    n = reporter(e)
    waiting(e, 0)
    for _ in range(3):
        tg.answers = [answer]
        assert tell(n, tg, 601) == [] == tell(n, tg, 590)
    assert len(tg.asked) == 3
    assert caplog.text.count("Perbaiki dengan: kbot telegram") == 1
    tg.answers = []
    assert len(tell(n, tg, 20)) == 1


def test_a_lost_answer_is_not_sent_twice(make, tg):  # noqa: F811
    """Pesannya sudah sampai, hanya jawabannya yang tidak datang."""
    e = trial(make)
    n = reporter(e)
    waiting(e, 0)
    tg.answers = ["gantung"]
    assert len(tell(n, tg)) == 1 and tell(n, tg, 60) == []
    waiting(e, 1)
    tg.answers = ["putus"]  # yang ini belum sampai
    assert tell(n, tg) == []
    assert len(tell(n, tg, 60)) == 1


def test_a_hanging_telegram_never_holds_the_bot(tmp_path, tg, monkeypatch,
                                                caplog):
    """Dijalankan sungguhan di thread-nya sendiri, dengan database yang sama."""
    monkeypatch.setattr(Telegram, "PATIENCE", (2, 30))
    cfg = Config(data_dir=str(tmp_path), mode="live", key_id="k", key_path="p",
                 trial_usd=9, telegram_token=TOKEN, telegram_chat="77")
    db, stop = Store(tmp_path / "kbot.db"), threading.Event()
    waits = []
    monkeypatch.setattr(stop, "wait", lambda s: waits.append(s) or
                        SLEEP(.01) or stop.is_set())
    telegram.start(cfg, db, stop)
    [thread] = [x for x in threading.enumerate() if x.name == "telegram"]
    assert thread.daemon

    def until(what):
        end = NOW() + 10
        while not what() and NOW() < end:
            SLEEP(.01)
        assert what()
    until(lambda: db.get("telegram") == "77")
    tg.answers = ["gantung"]
    clock[0] = NOW()
    waiting(SimpleNamespace(db=db), 0)
    until(lambda: tg.got)
    began = NOW()  # Telegram sekarang diam; databasenya tetap bebas
    for i in range(300):
        db.put("x", i)
    assert NOW() - began < 3 and thread.is_alive()
    tg.go.set()
    until(lambda: not tg.answers and len(waits) > 5)
    stop.set()
    thread.join(5)
    assert not thread.is_alive() and set(waits) == {2}
    assert "Kesalahan" not in caplog.text


def test_a_fault_in_here_stays_in_here(tmp_path, monkeypatch, caplog):
    stop, waits = threading.Event(), []
    monkeypatch.setattr(stop, "wait", lambda s: waits.append(s) or
                        len(waits) > 3)
    n = News(Config(data_dir=str(tmp_path), telegram_token=TOKEN,
                    telegram_chat="77"), stop)
    monkeypatch.setattr(n, "step", lambda now: 1 / 0)
    n.run()
    assert waits == [2, 60, 2, 60, 2] and "ZeroDivisionError" in caplog.text


def test_not_set_up_means_no_thread(make, tg):  # noqa: F811
    e = make()
    for kw in ({}, {"telegram_token": TOKEN}, {"telegram_chat": "77"}):
        e.db.put("telegram", "77")
        telegram.start(replace(e.cfg, **kw), e.db, e.stop)
        # Kalau dinyalakan lagi, mulai dari kabar baru.
        assert e.db.get("telegram") is None
    assert "telegram" not in {x.name for x in threading.enumerate()}


def test_the_engine_starts_it_outside_the_guard(make, monkeypatch):  # noqa: F811
    """Telegram yang macet bukan alasan menyalakan ulang bot."""
    e = make(telegram_token=TOKEN, telegram_chat="77", web_port=0, stream=0)
    begun = []

    class Halt(Exception):
        pass

    class Thread:
        def __init__(self, target, name, **kw):
            assert kw["daemon"]
            self.name = name

        def start(self):
            begun.append(self.name)
    monkeypatch.setattr("kbot.engine.threading.Thread", Thread)
    monkeypatch.setattr(e, "step", lambda *a: (_ for _ in ()).throw(Halt))
    with pytest.raises(Halt):
        e.run()
    assert begun.count("telegram") == 1 and "harga" in begun
    assert not any("telegram" in x for x in e.beats)


# --- tokennya ---
def test_log_never_shows_the_token(tmp_path, capsys):
    root = logging.getLogger()
    old, level = root.handlers[:], root.level
    root.handlers = []
    try:
        cli.setup_log(Config(data_dir=str(tmp_path), telegram_token=TOKEN))
        log = logging.getLogger("bot")
        log.info("biasa %s", TOKEN)
        try:
            requests.post(f"http://127.0.0.1:9/bot{TOKEN}/getMe", timeout=1)
        except requests.RequestException:
            log.exception("galat")
        for h in root.handlers:
            h.flush()
    finally:
        for h in root.handlers:
            h.close()
        root.handlers = old
        root.setLevel(level)
    text = (tmp_path / "bot.log").read_text()
    assert "biasa ***" in text and "bot***/getMe" in text
    assert "Traceback" in text and re.match(r"\d{4}-\d\d-\d\d .* INFO biasa",
                                            text)
    assert TOKEN not in text + capsys.readouterr().err


def test_log_without_a_token_is_unchanged():
    row = logging.LogRecord("bot", 20, "x", 1, "a %s", ("b",), None)
    for secret in ("", TOKEN):
        assert cli.Masked("%(message)s", secret).format(row) == "a b"


def test_token_stays_out_of_the_website_and_printouts(make):  # noqa: F811
    e = make(telegram_token=TOKEN, telegram_chat="77778888")
    play(e, n=3)
    e.think()
    shown = e.snap + e.brain + json.dumps(e.history()) + ui.render(
        e.cfg, e.db, clock[0]) + repr(e.cfg)
    assert TOKEN not in shown and "77778888" not in e.snap + e.brain


# --- perintah ---
BOTFATHER = f"""Done! Congratulations on your new bot. You will find it at t.me/tes_kbot.

Use this token to access the HTTP API:
{TOKEN}
Keep your token secure and store it safely.
"""


@pytest.fixture
def tele(cmd, tg, monkeypatch):  # noqa: F811
    """Jalankan `kbot telegram` dengan tempelan dan ketikan pengguna."""
    monkeypatch.setattr(telegram, "restart",
                        lambda: cmd.restarts.append(cmd.env.read_text()))
    monkeypatch.setattr(telegram.time, "sleep", lambda s: None)
    write(cmd.env, mode="live")

    def run(paste="", *typed, word=""):
        lines = iter(paste.splitlines(keepends=True))
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(
            isatty=lambda: False, readline=lambda: next(lines, "")))
        answers = iter(typed)

        def answer(prompt=""):
            print(prompt)
            return next(answers)
        monkeypatch.setattr("builtins.input", answer)
        try:
            telegram.main(config.load(cmd.env), word, cmd.env)
        finally:
            assert next(answers, None) is None
        return config.load(cmd.env)
    cmd.tele = run
    return cmd


def start_with(monkeypatch, tg, code=654321, chat=77):
    """Pengguna membuka alamatnya sesudah beberapa detik."""
    monkeypatch.setattr(telegram.secrets, "randbelow",
                        lambda n: {900_000: code - 100_000}[n])

    def said(text, chat, i):
        return {"update_id": i, "message": {"text": text, "chat": {"id": chat}}}
    old = [said("/start", 5, 1), said(f"/start {code + 1}", 6, 2),
           said(f"x{code}", 7, 3), {"update_id": 4, "message": {
               "chat": {"id": 8}}}, {"update_id": 5, "poll": {}}]
    tg.updates = [[], old, slow_down(3), (502, b"x"), old + [
        said(f"/start {code}", chat, 6)]]


@pytest.mark.parametrize("paste", [
    TOKEN + "\n", f"  {TOKEN}  \n", BOTFATHER, f"token saya bot{TOKEN}\n"])
def test_command_connects(tele, tg, monkeypatch, capsys, paste):
    start_with(monkeypatch, tg)
    old, hushed = tele.env.read_text(), []
    monkeypatch.setattr(telegram, "silent", lambda f: hushed.append(f) or f())
    c = tele.tele(paste)
    assert len(hushed) == 1
    assert (c.telegram_token, c.telegram_chat) == (TOKEN, "77")
    assert tele.env.read_text().startswith(old) and len(tele.restarts) == 1
    assert stat.S_IMODE(tele.env.stat().st_mode) == 0o600
    assert len(tg.got) == 1 and tg.got[0].startswith("✅ Tersambung.")
    text = capsys.readouterr().out
    assert TOKEN not in text and "tes_tes_" not in text
    assert "https://t.me/tes_kbot?start=654321" in text
    assert max(len(x) for x in text.split("\n")
               if "https" not in x) <= 44
    assert "Uang asli sedang mati" not in text


def test_command_in_simulation_says_so(tele, tg, monkeypatch, capsys):
    write(tele.env, mode="paper")
    start_with(monkeypatch, tg)
    assert tele.tele(TOKEN + "\n").telegram_chat == "77"
    assert "Uang asli sedang mati" in capsys.readouterr().out


@pytest.mark.parametrize("paste", ["", "\n", "salah\n", "salah\n\n\nlagi\n"])
def test_nothing_pasted(tele, tg, capsys, paste):
    old = tele.env.read_text()
    c = tele.tele(paste)
    assert not c.telegram_token and tele.env.read_text() == old
    text = capsys.readouterr().out
    assert text.count("Itu belum tokennya") == ("salah" in paste)
    assert text.endswith("Tidak ada yang diubah.\n") and not tg.asked


@pytest.mark.parametrize("fate,said", [
    (no(401, "Unauthorized"), "tidak mengenal token"),
    (no(404, "Not Found"), "tidak mengenal token"),
    ("putus", "tidak terjangkau\n  (ConnectionError)"),
    ("gantung", "tidak terjangkau\n  (ReadTimeout)"),
    ((502, b"x"), "tidak terjangkau\n  (HTTP 502)")])
def test_token_that_does_not_work(tele, tg, fate, said):
    old = tele.env.read_text()
    tg.answers = [fate]
    with pytest.raises(SystemExit) as e:
        tele.tele(TOKEN + "\n")
    assert said in str(e.value) and TOKEN not in str(e.value)
    assert tele.env.read_text() == old and not tele.restarts


@pytest.mark.parametrize("why", ["409", "lama"])
@pytest.mark.parametrize("typed,saved", [
    ("77", "77"), (" 77 ", "77"), ("-1001234567890", "-1001234567890"),
    ("", None), ("abc", None), ("7 7", None)])
def test_bot_used_by_another_program(tele, tg, monkeypatch, capsys, why, typed,
                                     saved):
    """Kodenya tidak bisa dibaca dari sini: Chat ID-nya diketik sendiri."""
    if why == "409":
        tg.updates = [no(409, "Conflict: can't use getUpdates method while "
                              "webhook is active")]
    else:
        monkeypatch.setattr(telegram, "WAIT", .1)
    tg.chats.add("-1001234567890")  # grup
    if saved:
        assert tele.tele(TOKEN + "\n", typed).telegram_chat == saved
        assert len(tg.got) == 1
    else:
        with pytest.raises(SystemExit, match="Tidak ada yang diubah"):
            tele.tele(TOKEN + "\n", typed)
        assert not config.load(tele.env).telegram_token
        assert "sendMessage" not in [m for m, _ in tg.asked]
    text = capsys.readouterr().out
    assert ("dipakai program lain" if why == "409" else "belum datang") in text


def test_waiting_for_the_code(tele, tg, monkeypatch):
    """Selama Telegram sibuk atau terputus ditanya lagi, tapi tidak terburu."""
    pauses = []
    start_with(monkeypatch, tg)
    monkeypatch.setattr(telegram.time, "sleep", pauses.append)
    tg.updates[2:4] = [slow_down(25), slow_down(9999), (502, b"x")]
    assert tele.tele(TOKEN + "\n").telegram_chat == "77"
    assert pauses == [1.5, 1.5, 25, 60, 3]
    # Tokennya dicabut sementara menunggu: berhenti, tidak ada yang diubah.
    old = tele.env.read_text()
    tg.updates = [no(401, "Unauthorized")]
    with pytest.raises(SystemExit, match="Telegram menolak: Unauthorized"):
        tele.tele(TOKEN + "\n")
    assert tele.env.read_text() == old


def test_a_chat_the_bot_may_not_write_to(tele, tg, capsys):
    tg.updates = [no(409, "Conflict")]
    with pytest.raises(SystemExit, match="Tidak ada yang diubah"):
        tele.tele(TOKEN + "\n", "999")
    assert "Tekan START di bot itu dulu" in capsys.readouterr().out
    assert not config.load(tele.env).telegram_token and not tele.restarts


@pytest.mark.parametrize("stop", [KeyboardInterrupt, EOFError])
def test_cancelled_half_way(tele, tg, monkeypatch, stop):
    old = tele.env.read_text()
    monkeypatch.setattr(telegram, "find", lambda *a: (_ for _ in ()).throw(stop))
    with pytest.raises(SystemExit, match="Dibatalkan"):
        tele.tele(TOKEN + "\n")
    assert tele.env.read_text() == old


def test_already_connected(tele, tg, monkeypatch, capsys):
    write(tele.env, telegram_token=TOKEN, telegram_chat=77)
    old = tele.env.read_text()
    tele.tele("\n")
    assert tele.env.read_text() == old and not tele.restarts
    assert len(tg.got) == 1  # pesan tes
    text = capsys.readouterr().out
    assert "✓ Telegram: @tes_kbot" in text and TOKEN not in text
    # Tokennya sudah tidak berlaku: bilang begitu, lalu bisa diganti.
    tg.answers = [no(401, "Unauthorized")]
    start_with(monkeypatch, tg)
    assert tele.tele(TOKEN + "\n").telegram_chat == "77"
    text = capsys.readouterr().out
    assert "✗ Telegram: Unauthorized" in text and len(tg.got) == 2


def test_switching_it_off(tele, tg, capsys):
    tele.tele(word="mati")
    assert "belum dipasang" in capsys.readouterr().out and not tele.restarts
    write(tele.env, telegram_token=TOKEN, telegram_chat=77)
    c = tele.tele(word="mati")
    assert (c.telegram_token, c.telegram_chat, c.mode) == ("", "", "live")
    assert TOKEN not in tele.env.read_text() and len(tele.restarts) == 1
    assert "dihapus" in capsys.readouterr().out and not tg.asked


@pytest.mark.parametrize("typed,want", [
    ("telegram", ("",)), ("telegram mati", ("mati",)), ("telegram stop", None),
    ("telegram mati sekarang", None), ("asli telegram", None)])
def test_words(monkeypatch, typed, want):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    monkeypatch.setattr(telegram, "main", lambda c, word="": seen.append(
        (word,)))
    if want:
        cli.main()
        assert seen == [want]
    else:
        with pytest.raises(SystemExit, match="tidak mengenal"):
            cli.main()
        assert not seen


def test_check_command_has_one_line(tele, tg, monkeypatch, capsys):
    api = SimpleNamespace(
        markets=lambda s: ([], ""), short_series=lambda: [{"mins": 15}],
        key=None, key_error="belum ada")
    monkeypatch.setattr(cli, "Kalshi", lambda *a: api)
    monkeypatch.setattr("kbot.feed.Binance", lambda: SimpleNamespace(
        prices=lambda c: {"BTC": 1.0}))
    for kw, line in (({}, None), ({"telegram_token": TOKEN}, None), (
            {"telegram_token": TOKEN, "telegram_chat": "77"},
            "✓ Telegram: @tes_kbot"), (
            {"telegram_token": TOKEN + "x", "telegram_chat": "77"},
            "✗ Telegram: Unauthorized\n  Perbaiki dengan: kbot telegram\n")):
        cli.check(Config(**kw))
        text = capsys.readouterr().out
        assert ("Telegram" in text) == bool(line) and (line or "") in text
        assert TOKEN not in text
    # Hanya jaringannya: tidak ada yang perlu diperbaiki.
    tg.answers = ["putus"]
    cli.check(Config(telegram_token=TOKEN, telegram_chat="77"))
    text = capsys.readouterr().out
    assert "✗ Telegram: ConnectionError\n" in text and "Perbaiki" not in text


def test_example_settings_mention_it():
    text = (config.BASE / ".env.example").read_text()
    assert "\nTELEGRAM_TOKEN=\nTELEGRAM_CHAT=\n" in text
    c = config.load(config.BASE / ".env.example")
    assert (c.telegram_token, c.telegram_chat) == ("", "")


def test_book_constants_used_here():
    assert FLIPPED == Book([(BACK, 1000)], [(FLIP, 1000)]) and MOST > FLIP
    assert tickers(SimpleNamespace(api=SimpleNamespace(orders=[("a", 1)]))) == [
        "a"]
