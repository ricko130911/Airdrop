import os
import pty
import re
import subprocess
import sys
import threading
import time
from functools import partial
from types import SimpleNamespace

import pytest
import requests
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kalshi_ws import Server
from kbot import config, kunci, stream, ui
from kbot.feed import LEAD, Asset, index_name
from kbot.kalshi import Book, Kalshi, KalshiError, Market, load_key
from kbot.stream import BOOK, Stream
from test_bot import T0, clock, make, path, play, twap_points  # noqa: F401

KID = "a952bcbe-ec3b-4b5b-b8f9-11dae589608c"


def until(ok, wait=5):
    end = time.monotonic() + wait
    while not ok():
        assert time.monotonic() < end, "tidak terjadi dalam waktunya"
        time.sleep(0.01)


@pytest.fixture
def net(monkeypatch):
    monkeypatch.setattr(stream, "SOON", 0.1)
    monkeypatch.setattr(stream, "AGAIN", 0.3)
    key = Ed25519PrivateKey.generate()
    s = Server(key.public_key(), KID)
    s.books = {"A": {"yes": {.40: 10, .41: 5}, "no": {.57: 7, .50: 2}},
               "B": {"yes": {.10: 1}, "no": {}}}
    api = Kalshi()
    api.key_id, api.key = KID, key
    made = []

    def link(*a, **kw):
        ws = Stream(api, *a, hosts=(s.url,), **kw)
        ws.want = frozenset(s.books)
        made.append(ws)
        return ws.start()
    yield s, link
    for ws in made:
        ws.stop.set()
    s.close()


def rest(s, t):
    return Book.of(s.books[t]["yes"].items(), s.books[t]["no"].items())


def agree(ws, s, n=3):
    """Pencocokan dengan REST, seperti yang dilakukan mesin."""
    until(lambda: len(ws.books) == len(s.books)
          and all(b.ok for b in ws.books.values()))
    for _ in range(n):
        for t in s.books:
            ws.check(t, rest(s, t), time.time())


def same(ws, s, t):
    got = ws.book(t)
    return bool(got) and got[1] == rest(s, t)


def actions(s):
    return [c["params"].get("action") for c in s.commands
            if BOOK in c["params"].get("channels", [])
            or "market_tickers" in c["params"]]


# --- buku order ---
def test_book_follows_every_change(net):
    s, link = net
    ws = link()
    until(lambda: ws.books and all(b.ok for b in ws.books.values()))
    assert ws.book("A") is None  # belum dicocokkan dengan REST
    agree(ws, s)
    assert same(ws, s, "A") and same(ws, s, "B")
    assert ws.book("A")[1].top == (.43, .59)
    s.change("A", "yes", .42, 3)
    s.change("A", "yes", .41, -5)
    s.change("A", "no", .57, 2.5)
    s.change("B", "no", .88, 4)
    until(lambda: same(ws, s, "A") and same(ws, s, "B"))
    assert ws.book("A")[1].top == (.43, .58)
    assert ws.info()["on"] and 15 < ws.info()["ms"] < 500


def test_empty_levels_in_a_copy_are_not_prices(net):
    s, link = net
    s.books["A"]["no"][.60] = 1e-9  # dikirim sebagai "0.00"
    ws = link()
    until(lambda: ws.books.get("A") and ws.books["A"].ok)
    assert ws.books["A"].tops[-1][1] == (.43, .59)


def test_lost_message_is_noticed_and_repaired(net):
    s, link = net
    ws = link()
    agree(ws, s)
    s.change("A", "yes", .42, 4, lost=True)
    assert ws.book("A")[1] != rest(s, "A")  # belum ketahuan
    s.change("B", "yes", .10, 1)            # nomor urut melompat
    until(lambda: same(ws, s, "A") and same(ws, s, "B"))
    assert actions(s).count("get_snapshot") == 1


def test_busy_market_still_counts_as_the_same(net):
    """Harga berubah selagi permintaan REST di jalan, ke dua arah."""
    s, link = net
    ws = link()
    until(lambda: ws.books and all(b.ok for b in ws.books.values()))
    asked, old = time.time(), rest(s, "A")
    for p in (.415, .42, .425):             # WebSocket sudah lebih dulu tahu
        s.change("A", "yes", p, 1)
    until(lambda: ws.books["A"].tops[-1][1] == rest(s, "A").top)
    ws.check("A", old, asked)
    assert list(ws.books["A"].score) == [True]
    s.books["A"]["yes"][.43] = 2            # REST yang lebih dulu tahu
    ws.check("A", rest(s, "A"), time.time())
    assert list(ws.books["A"].score) == [True] and not ws.steady("A")
    del s.books["A"]["yes"][.43]
    s.change("A", "yes", .43, 2)
    until(lambda: ws.books["A"].tops[-1][1] == rest(s, "A").top)
    ws.check("A", rest(s, "A"), time.time())
    assert list(ws.books["A"].score) == [True] * 3 and ws.steady("A")


def test_new_round_is_added_before_the_old_one_leaves(net):
    s, link = net
    ws = link()
    agree(ws, s)
    s.books["C"] = {"yes": {.30: 1}, "no": {.60: 1}}
    ws.want = frozenset("C")
    until(lambda: set(ws.books) == {"C"} and ws.books["C"].ok)
    assert not ws.book("C")  # pasar baru dicocokkan dulu
    for _ in range(3):
        ws.check("C", rest(s, "C"), time.time())
    assert same(ws, s, "C")
    until(lambda: actions(s) == [None, "add_markets", "delete_markets"])
    ws.want = frozenset()  # jeda antar ronde: langganan tetap hidup
    time.sleep(0.5)
    assert set(ws.books) == {"C"} and len(actions(s)) == 3


def test_reconnects_and_checks_again(net):
    s, link = net
    ws = link()
    agree(ws, s)
    s.hang_up()
    until(lambda: not ws.book("A"))
    s.books["A"]["yes"] = {.20: 9}
    until(lambda: actions(s) == [None, None])
    agree(ws, s)
    assert same(ws, s, "A")


def test_rejected_key_keeps_the_bot_on_rest(net):
    s, link = net
    s.key_id = "lain"
    ws = link()
    until(lambda: ws.state == "kunci ditolak")
    assert ws.book("A") is None and not ws.info()["on"]


def test_content_that_differs_from_rest_is_not_used(net, monkeypatch):
    s, link = net
    ws = link()
    until(lambda: ws.books and all(b.ok for b in ws.books.values()))
    wrong, before = Book.of([(.70, 1)], [(.20, 1)]), time.time() - 9
    agree(ws, s, 10)
    assert ws.steady("A") and ws.steady("B")
    monkeypatch.setattr(stream, "PATIENT", 0)
    for i in range(3):
        assert ws.book("A")
        ws.check("A", wrong, before)
        assert not ws.steady("A")                # mesin segera memeriksa lagi
    assert ws.book("A") is None and ws.steady("B")
    until(lambda: actions(s) == [None, "get_snapshot"] and ws.books["A"].ok)
    assert ws.book("A") is None                  # salinan baru dibuktikan dulu
    agree(ws, s)
    assert same(ws, s, "A")


def test_refused_commands_are_tried_again(net):
    s, link = net
    s.errors = {BOOK: [27], "add_markets": [18, 7]}
    ws = link()
    agree(ws, s)
    s.books["C"] = {"yes": {.30: 1}, "no": {.60: 1}}
    ws.want = frozenset(s.books)
    agree(ws, s)
    assert same(ws, s, "C") and same(ws, s, "A")


def test_failing_to_remove_old_markets_delays_nothing(net):
    s, link = net
    s.errors = {"delete_markets": [16]}
    ws = link()
    agree(ws, s)
    s.books["C"] = {"yes": {.30: 1}, "no": {.60: 1}}
    ws.want = frozenset("AC")
    until(lambda: "delete_markets" in actions(s))
    s.books["D"] = {"yes": {.30: 1}, "no": {.60: 1}}
    ws.want = frozenset("ACD")
    until(lambda: "D" in ws.books and ws.books["D"].ok, 2)


def test_overflow_asks_for_grouped_updates(net):
    s, link = net
    ws = link()
    agree(ws, s)
    s.end(BOOK, 25)
    until(lambda: ws.pause == 100 and actions(s) == [None, None], 6)
    assert s.commands[-1]["params"]["update_interval_ms"] == 100
    agree(ws, s)
    assert same(ws, s, "A")


def test_unexpected_errors_never_end_the_thread(net, monkeypatch):
    s, link = net
    real, turns = Stream.session, []

    async def session(self, url):
        turns.append(url)
        if len(turns) < 3:
            raise RuntimeError("aneh")
        await real(self, url)
    monkeypatch.setattr(Stream, "session", session)
    ws = link()
    until(lambda: len(ws.books) == 2, 8)
    assert len(turns) == 3


def test_rsa_keys_can_sign_in():
    key = rsa.generate_private_key(65537, 2048)
    s = Server(key.public_key(), KID)
    api = Kalshi()
    api.key_id, api.key = KID, key
    ws = Stream(api, hosts=(s.url,)).start()
    until(lambda: ws.alive)
    ws.stop.set()
    s.close()


def test_strange_messages_are_survived(net):
    s, link = net
    seen = []
    ws = link(lambda *x: seen.append(x))
    agree(ws, s)
    until(lambda: len(ws.sid) == 3)
    s.run(s.clients[0]["ws"].send('{"type":"kabar_baru","msg":{}}'))
    s.run(s.clients[0]["ws"].send(
        '{"type":"cfbenchmarks_value","sid":1,"seq":1,"msg":{"data":"{}"}}'))
    s.tick("BRTI", T0 + 1, 100.5, 100.25)
    s.tick("BRTI", T0 + 1.2, 100.6, 0, fast=True)
    until(lambda: len(seen) == 2)
    assert seen == [("BRTI", T0 + 1, 100.5, True, 100.25),
                    ("BRTI", T0 + 1.2, 100.6)]
    assert same(ws, s, "A") and actions(s) == [None]


# --- harga resmi ---
def feed(a, xs, start, end, off=0.0):
    """Harga resmi detik demi detik, dengan rata-rata 60 detik sebelumnya."""
    for i in range(start, end):
        a.on_index(T0 + i + off, xs[i], True, sum(xs[i - 60:i]) / 60)


def test_official_price_is_used_once_it_matches_rest():
    xs = path(1200)
    pts = twap_points(xs, T0)
    a = Asset(True, "BTC")
    a.on_live(pts[:900 - 59])
    feed(a, xs, 895, 915)
    now = T0 + 914.4
    assert not a.sure and a.spot(now) is None  # REST sudah telat 15 detik
    a.on_live(pts[:912 - 59])
    assert a.sure and a.spot(now) == xs[914]
    # Semenit pertama masih memakai satu harga hasil hitung mundur; harga uji
    # ini bergerak 8 bp per detik, jauh lebih liar dari aslinya.
    assert a.twap60(now) == pytest.approx(dict(pts)[T0 + 914], abs=0.02)
    feed(a, xs, 915, 975)
    assert a.twap60(T0 + 974.4) == pytest.approx(dict(pts)[T0 + 974], abs=1e-9)
    assert a.mean(T0 + 930, T0 + 974, T0 + 974.4) == pytest.approx(
        sum(xs[931:975]) / 44, abs=1e-9)


@pytest.mark.parametrize("off", [-2, -1, 0, 1, 2, .12])
def test_seconds_are_numbered_like_rest(off):
    xs = path(1200)
    pts = twap_points(xs, T0)
    a = Asset(True, "BTC")
    feed(a, xs, 895, 960, off)
    a.on_live(pts[:950 - 59])
    assert a.sure and a.shift == -round(off)
    assert a.ref[T0 + 959] == xs[959] and a.ref[T0 + 900] == xs[900]


def test_wrong_index_is_never_used():
    xs = path(1200)
    a = Asset(True, "BTC")
    feed(a, [x * 1.0003 for x in xs], 895, 915)
    a.on_live(twap_points(xs, T0)[:912 - 59])
    assert not a.sure and a.ref[T0 + 911] != xs[911] * 1.0003
    assert a.off > 2e-5 and a.shift == 0


def test_flat_price_never_moves_the_seconds():
    xs = [2.2316] * 1200
    a = Asset(True, "NEAR")
    for i in range(895, 915):  # dibulatkan 8 angka seperti dari Kalshi
        a.on_index(T0 + i, xs[i], True, round(sum(xs[i - 60:i]) / 60, 8))
    a.on_live(twap_points(xs, T0)[:912 - 59])
    assert a.sure and a.shift == 0


def test_seconds_only_move_on_clear_evidence():
    """Rata-rata yang sedikit meleset tidak cukup untuk menggeser detik."""
    xs = [1000 + i / 100 for i in range(1200)]  # naik 0,1 bp per detik
    a = Asset(True, "XRP")
    for i in range(895, 915):  # 0,06 detik lebih dekat ke detik sesudahnya
        a.on_index(T0 + i, xs[i], True, sum(xs[i - 60:i]) / 60 + .0056)
    a.on_live(twap_points(xs, T0)[:912 - 59])
    assert a.sure and a.shift == 0 and a.ref[T0 + 911] == xs[911]


def test_price_is_used_at_once_after_reconnecting():
    """Rata-ratanya mungkin mulai dari kosong lagi, harganya tidak."""
    xs = path(1200)
    pts = twap_points(xs, T0)
    a = Asset(True, "BNB")
    feed(a, xs, 895, 960)
    a.on_live(pts[:950 - 59])
    assert a.sure
    for i in range(964, 970):  # putus 4 detik
        a.on_index(T0 + i, xs[i], True)
    now = T0 + 969.3
    assert a.direct(now) and a.spot(now) == xs[969] == a.ref[T0 + 969]
    assert a.twap60(now) == pytest.approx(dict(pts)[T0 + 969], abs=0.1)
    a.on_live(pts[:968 - 59])  # REST menutup lubangnya
    assert a.sure and a.ref[T0 + 962] == pytest.approx(xs[962], abs=0.5)


def test_average_that_starts_empty_waits_a_minute(net):
    s, link = net
    got = []
    ws = link(lambda *x: got.append(x))
    xs = path(200)

    def ready():
        until(lambda: s.clients and stream.INDEX in s.clients[0]["sid"])
    ready()
    for i in range(70):
        s.tick("BRTI", T0 + i, xs[i])
    until(lambda: len(got) == 70)
    assert [x[2] for x in got] == xs[:70] and ws.fill >= 60
    assert [x[4] for x in got[:60]] == [None] * 60
    assert got[60][4] == pytest.approx(sum(xs[:60]) / 60)
    assert got[69][4] == pytest.approx(sum(xs[9:69]) / 60)
    s.hang_up()
    until(lambda: not s.clients)
    ready()
    s.tick("BRTI", T0 + 80, xs[80])
    until(lambda: len(got) == 71)
    assert got[70][2:] == (xs[80], True, None)
    # Ada detik yang hilang di sumbernya: setelah semenit tetap dipakai.
    for i in [i for i in range(81, 145) if i % 9]:
        s.tick("BRTI", T0 + i, xs[i])
    until(lambda: got[-1][1] == T0 + 143)
    assert got[-1][4] is not None and ws.fill == 63


def test_binance_fills_in_between_official_prices():
    xs = path(1200)
    a = Asset(True, "BTC")
    a.seed([(T0 // 60 - 100 + i, 1000 + i % 3) for i in range(75)])
    a.on_live(twap_points(xs, T0)[:870 - 59])
    for i in range(870, 960):  # Binance selalu lebih rendah $5
        a.on_tick(xs[i] - 5, T0 + i - 0.05)
        feed(a, xs, i, i + 1)
        if i == 890:
            a.on_live(twap_points(xs, T0)[:889 - 59])
    now = T0 + 959.5
    assert a.sure and a.solid(now) and a.basis == pytest.approx(5)
    assert a.spot(now) == pytest.approx(xs[959])
    a.on_tick(xs[959] - 5 + 0.4, now)  # Binance naik, resmi belum
    assert a.spot(now) == pytest.approx(xs[959] + 0.4)
    a.on_index(T0 + 959.4, xs[959] - 1)  # kanal 5 kali per detik
    assert a.spot(now) == pytest.approx(xs[959] - 1 + .44 * 1 + .4)
    # WebSocket putus: kembali ke cara lama, lalu berhenti kalau basi.
    a.on_tick(xs[959] - 5, T0 + 965)
    assert not a.solid(T0 + 965)
    assert a.spot(T0 + 965) == pytest.approx(xs[959])
    assert a.spot(T0 + 1100) is None


# --- mesin ---
class Quiet:
    """WebSocket palsu untuk menguji cara mesin memakainya."""

    def __init__(self):
        self.live, self.checked, self.want = {}, 0, None

    def book(self, t):
        return self.live.get(t)

    def steady(self, t):
        return t in self.live

    def check(self, t, b, since):
        assert since <= clock[0]
        self.checked += 1

    def info(self):
        return {"on": True, "n": 1, "ms": 30, "why": "aktif"}


def test_engine_prefers_ws_and_falls_back_to_rest(make):  # noqa: F811
    e, t = make(), "KXBTC15M-1"
    e.stream = ws = Quiet()
    play(e, T0 + 100, 1)
    assert ws.want == {t} and ws.checked == 1
    assert e.rows[t]["up"] == .50  # belum ada buku WebSocket: pakai REST
    ws.live[t] = (T0 + 101, Book([(.40, 9)], [(.61, 9)]))
    play(e, T0 + 101, 4)           # sehat: REST hanya pemeriksa tiap 5 detik
    assert ws.checked == 1 and e.rows[t]["up"] == .40
    play(e, T0 + 105, 1)
    assert ws.checked == 2
    ws.live.clear()                # putus: REST lagi, setiap kali
    play(e, T0 + 106, 3)
    assert ws.checked == 5 and e.rows[t]["up"] == .50
    e.publish(clock[0])
    assert '"ws":{"on":true' in e.snap
    plain = re.sub(r"\x1b\[[\d;]*m", "", ui.render(e.cfg, e.db, clock[0]))
    assert "WebSocket 30 ms" in plain
    ws.info = lambda: {"on": False, "n": 0, "ms": None, "why": "kunci ditolak"}
    e.saved = 0
    e.publish(clock[0])
    plain = re.sub(r"\x1b\[[\d;]*m", "", ui.render(e.cfg, e.db, clock[0]))
    assert "REST: kunci ditolak" in plain
    assert max(map(len, plain.splitlines())) <= ui.W


@pytest.mark.parametrize("rest_ok,live_ok", [(1, 1), (1, 0), (0, 1)])
def test_simulated_fill_needs_both_books(make, rest_ok, live_ok):  # noqa: F811
    e, t = make(), "KXBTC15M-1"
    e.stream = ws = Quiet()
    good = e.api.book
    gone = Book([(.80, 9)], [(.21, 9)])

    def slow(ts):  # selama permintaan di jalan, harganya diambil orang lain
        ws.live[t] = (clock[0], good if live_ok else gone)
        return {x: good if rest_ok else gone for x in ts}
    play(e, T0 + 100, 1)
    e.traded.clear(), e.retry_at.clear()
    e.db.q("DELETE FROM signals"), e.db.q("DELETE FROM trades")
    n = e.tries[0]
    ws.live[t] = (T0 + 101, good)
    clock[0] = T0 + 101
    e.do_ticks()
    e.api.books = slow
    e.step(clock[0])
    assert e.tries[0] == n + 1
    assert (t in e.traded) == bool(rest_ok and live_ok)


def test_own_quota_is_used_when_the_public_one_runs_out(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: pytest.fail("menunggu"))
    k, sent = Kalshi(), []

    def request(method, url, headers=None, **kw):
        sent.append(bool(headers))
        r = requests.Response()
        r.status_code, r._content = (200, b'{"orderbooks":[]}') if headers \
            else (429, b"too_many_requests")
        return r
    monkeypatch.setattr(k.http, "request", request)
    with pytest.raises(KalshiError):
        k.books(["A"])
    k.key_id, k.key = KID, Ed25519PrivateKey.generate()
    assert k.books(["A"]) == {} and sent == [False, False, True]


def test_broken_key_does_not_stop_the_simulation(tmp_path):
    bad = tmp_path / "kalshi.key"
    assert "tidak bisa dibuka" in Kalshi(KID, str(bad)).key_error
    bad.write_text("bukan kunci")
    k = Kalshi(KID, str(bad))
    assert k.key is None and "tidak bisa dibaca" in k.key_error
    with pytest.raises(KalshiError):
        k.balance(0)


# --- memasang kunci ---
def pem(key, style=ser.PrivateFormat.PKCS8):
    return key.private_bytes(ser.Encoding.PEM, style, ser.NoEncryption())


ED = pem(Ed25519PrivateKey.generate()).decode()
RSA = pem(rsa.generate_private_key(65537, 2048),
          ser.PrivateFormat.TraditionalOpenSSL).decode()


@pytest.mark.parametrize("text", [ED, RSA], ids=["ed25519", "rsa"])
@pytest.mark.parametrize("mess", [
    lambda s: s, lambda s: s.replace("\n", " "), lambda s: s.replace("\n", ""),
    lambda s: s.replace("\n", "\n\n"), lambda s: s.replace("\n", "\\n"),
    lambda s: "Private key:\n\n  " + s.replace("\n", "\n  ") + "\n\n",
    lambda s: s.replace("-----", "——-"), lambda s: '"' + s.strip() + '"'],
    ids=["utuh", "spasi", "menyatu", "selang", "garis-n", "teks", "strip",
         "kutip"])
def test_messy_pastes_are_repaired(text, mess):
    assert kunci.tidy(mess(text)) == text.encode()


def test_half_and_public_keys_are_refused():
    for bad in (RSA[:900] + RSA[-40:], "", "halo", ED.replace("PRIV", "PUBL"),
                ED.replace("PRIVATE", "PUBLIC")):
        with pytest.raises(ValueError):
            kunci.tidy(bad)


def test_ask_accepts_any_order_and_a_file(tmp_path):
    f = tmp_path / "kalshi-saya.txt"
    f.write_text(RSA)
    for text in (f"{KID}\n{ED}", f"{ED}\nKey ID: {KID.upper()}\n",
                 f"salah\n{KID}\n{ED[:60]}\n\n\n\n{ED}"):
        assert kunci.ask(iter(text.splitlines(True))) == (KID, ED.encode())
    assert kunci.ask(iter([KID + "\n", f"{f}\n"])) == (KID, RSA.encode())
    with pytest.raises(SystemExit):
        kunci.ask(iter([KID + "\n"]))


def test_save_keeps_other_settings_and_the_old_key(tmp_path):
    env, key = tmp_path / ".env", tmp_path / "kalshi.key"
    env.write_text("MODE=paper\nKEY_ID=\n# catatan\nKELLY=0.1\n")
    kunci.save("lama", RSA.encode(), str(key), env)
    kunci.save(KID, ED.encode(), str(key), env)
    kunci.save(KID, ED.encode(), str(key), env)
    cfg = config.load(env)
    assert (cfg.key_id, cfg.key_path, cfg.kelly) == (KID, str(key), 0.1)
    assert "# catatan" in env.read_text() and cfg.mode == "paper"
    assert Kalshi(cfg.key_id, cfg.key_path).key
    files = sorted(p for p in tmp_path.iterdir())
    assert len(files) == 3  # .env, kunci baru, kunci lama
    assert load_key(files[2].read_bytes()) and files[2].read_text() == RSA
    assert all(p.stat().st_mode & 0o77 == 0 for p in files)


def test_probe_compares_with_rest_and_explains(net, monkeypatch, capsys):
    s, _ = net
    monkeypatch.setattr(kunci, "Stream", partial(Stream, hosts=(s.url,)))
    t = "KXBTC15M-X-15"
    s.books = {t: {"yes": {.40: 10}, "no": {.57: 7}}}
    xs = path(1000)
    api = Kalshi()
    api.key_id, api.key = KID, Ed25519PrivateKey.generate()
    m = Market.parse({
        "ticker": t, "event_ticker": "E", "floor_strike": 1.0,
        "open_time": "2020-01-01T00:00:00Z", "status": "active",
        "close_time": "2099-01-01T00:00:00Z",
        "strike_type": "greater_or_equal"})
    api.markets = lambda series, *_: ([m] if "BTC" in series else [], "")
    api.books = lambda ts: {t: rest(s, t) for t in ts}
    api.live = lambda event: twap_points(xs, T0)
    monkeypatch.setattr(kunci, "PAUSE", 0.02)

    def run(first, off=1.0, coins=("BRTI",), full=False, late=0):
        """Uji sambungan selagi harga resmi datang mulai detik `first`."""
        def ticks():
            until(lambda: s.clients and stream.INDEX in s.clients[0]["sid"])
            for i in range(first, 1000):
                for name in coins:
                    s.tick(name, T0 + i + late, xs[i] * off, sum(
                        xs[i - 60:i]) / 60 if full else None)
            while s.clients:  # order book tetap bergerak
                s.change(t, "yes", .30, 5)
                time.sleep(0.05)
        old = threading.Thread(target=ticks, daemon=True)
        old.start()
        kunci.probe(api, wait=8, more=2)
        old.join()
        until(lambda: not s.clients)
        return capsys.readouterr().out
    kunci.probe(api)
    assert "✗ WebSocket kunci ditolak" in capsys.readouterr().out
    s.public = api.key.public_key()
    out = run(980, full=True, coins=[index_name(c) for c in LEAD])
    assert "✓ WebSocket tersambung" in out
    assert "✓ Buku order cocok dengan REST: 10 dari 10" in out
    assert "✓ Harga resmi BTC sama persis" in out and "!" not in out
    out = run(900)  # rata-ratanya mulai dari kosong
    assert "✓ Harga resmi BTC sama persis" in out
    assert "! Belum ada harga resmi untuk ETH, SOL" in out
    assert "✗ Harga resmi baru terkumpul 19 dari 60" in run(980)
    assert "✗ Harga resmi beda" in run(900, off=1.0003)
    assert "nomor detiknya digeser -1" in run(900, late=1)
    assert "✗ Harga resmi belum bisa dicocokkan" in run(900, late=9000)
    assert "✗ Harga resmi tidak datang" in run(1000)


def test_probe_can_be_skipped_at_any_time(capsys):
    """Ctrl+C hanya melewati uji; `kbot kunci` lanjut memuat ulang bot."""
    def skip(*_):
        raise KeyboardInterrupt
    kunci.probe(SimpleNamespace(markets=skip))
    assert "Uji dilewati" in capsys.readouterr().out


def test_rejected_key_is_not_saved(tmp_path, monkeypatch):
    env, key = tmp_path / ".env", tmp_path / "kalshi.key"
    env.write_text(f"KEY_PATH={key}\n")
    monkeypatch.setattr(kunci, "silent", lambda run: (KID, ED.encode()))

    def no(self):
        raise KalshiError(401, '{"error":{"details":"NOT_FOUND"}}')
    monkeypatch.setattr(Kalshi, "key_info", no)
    with pytest.raises(SystemExit, match="tidak mengenal Key ID"):
        kunci.main(config.load(env), env)
    assert not key.exists() and env.read_text() == f"KEY_PATH={key}\n"


CHILD = """
from pathlib import Path
from kbot import config, kunci
env = Path("{env}")
kunci.Kalshi.key_info = lambda self: ("hp", {{"read"}})
kunci.probe = lambda api: print("uji WebSocket")
kunci.main(config.load(env), env)
"""


def test_terminal_never_shows_the_private_key(tmp_path):
    """Tempel lewat terminal sungguhan (pty), seperti dari HP lewat SSH."""
    env, key = tmp_path / ".env", tmp_path / "kalshi.key"
    env.write_text(f"KEY_PATH={key}\n")
    ours, theirs = pty.openpty()
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD.format(env=env)], stdin=theirs,
        stdout=theirs, stderr=theirs, cwd=config.BASE, start_new_session=True)
    os.close(theirs)
    out = []

    def read():
        try:
            while True:
                out.append(os.read(ours, 4096).decode(errors="replace"))
        except OSError:
            pass
    threading.Thread(target=read, daemon=True).start()
    until(lambda: "Key ID" in "".join(out))
    os.write(ours, f"{KID}\r".encode())
    until(lambda: "SELURUH" in "".join(out))
    os.write(ours, RSA.replace("\n", "\r").encode())
    assert child.wait(10) == 0
    text = "".join(out)
    assert "hanya baca" in text and "uji WebSocket" in text
    assert "simulasi" in text and not any(
        line in text for line in RSA.splitlines())
    assert key.read_text() == RSA
