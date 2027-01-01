"""Selama uang asli menyala, hanya uang asli yang ditampilkan. PnL live."""
import json
import random
import re
import uuid
from pathlib import Path

import pytest

from kbot import ui, web
from kbot.config import Config
from kbot.engine import day_start
from kbot.kalshi import Book
from kbot.martingale import SIDES, Martingale
from kbot.store import Store
from test_asli import past
from test_bot import T0, clock, make, play  # noqa: F401
from test_lima import ETH, FIVE, lima  # noqa: F401
from test_martingale import (BROKEN, YAKIN, game, loose, steady,  # noqa: F401
                             turn)
from test_martingale_asli import N, Meja, flips, shown  # noqa: F401

MIDNIGHT = T0 + 3 * 3600  # T0 = 21.00 WIB
STATIC = Path(web.__file__).parent / "static"


def look(e, after=0.0):
    """Yang dikirim ke website; kedua kalinya sesudah angkanya dihitung."""
    e.stats = {}
    e.publish(clock[0] + after)
    e.publish(clock[0] + after)
    return json.loads(e.snap)


def held(d):
    """Pasar yang bertanda "bot sudah masuk"."""
    return {r["ticker"].split("-")[0] for r in d["rows"] if r["traded"]}


# --- kapan uang asli menyala ---
@pytest.mark.parametrize("kw,real,alone", [
    ({}, False, False),
    ({"mode": "live"}, True, False),  # penuh
    ({"mode": "live", "trial_usd": 5}, True, False),
    ({"mode": "live", "trial_usd": 5, "martingale": 0}, True, False),
    ({"mode": "live", "martingale_usd": 20}, True, True),
    ({"mode": "live", "martingale_usd": 20, "trial_usd": 5}, True, False),
    # Martingalenya sendiri dimatikan: tidak ada yang memakai uang asli.
    ({"mode": "live", "martingale_usd": 20, "martingale": 0}, False, False),
    # Sisa pengaturan sesudah `kbot simulasi`.
    ({"trial_usd": 5, "martingale_usd": 20}, False, False)])
def test_real_money_is_on(kw, real, alone):
    """alone: hanya martingale yang memakainya."""
    c = Config(**kw)
    assert (c.real, c.alone) == (real, alone)


# --- PnL di harga sekarang ---
def test_pnl_is_what_selling_everything_now_would_bring():
    """Dibandingkan dengan menjual kontraknya satu per satu."""
    r, g = random.Random(5), Martingale(Store(":memory:"), 100, 1, .07, 0)
    for _ in range(3000):
        g.clear()
        for s in r.sample(SIDES, 2):
            n, cost = r.choice([0, r.randint(1, 30)]), r.uniform(0, 9)
            g.add({"run": 1, "side": s, "count": n, "cost": cost, "ts": 0,
                   "ticker": "x"})
        asks = {s: sorted((r.randint(1, 99) / 100, r.randint(1, 15))
                          for _ in range(r.randint(0, 4))) for s in SIDES}
        left, value = dict(g.have), 0.0
        while min(left.values()):  # sepasang UP dan DOWN dibayar $1
            left, value = {s: n - 1 for s, n in left.items()}, value + 1
        for s, other in zip(SIDES, SIDES[::-1]):
            buyers = [1 - p for p, q in asks[other] for _ in range(q)]
            value += sum(buyers[:left[s]])  # tanpa pembeli: tidak bernilai
        book = Book(asks["yes"], asks["no"])
        assert g.worth(book) == pytest.approx(value - g.cost)
        # Tidak pernah di luar hasil yang mungkin.
        assert (min(g.have.values()) - g.cost - 1e-9 <= g.worth(book)
                <= max(map(g.net, SIDES)) + 1e-9)


def test_pnl_follows_the_price_until_the_round_ends(flips):
    e = flips()
    play(e, T0 + 1, 5)
    assert look(e)["pnl"] is None  # belum membeli
    play(e, T0 + 176, 70)
    cost = e.real.cost
    assert look(e)["pnl"] == round(N * (1 - .06) - cost, 2) == -.16
    turn(e, 250, Book([(.71, 1), (.72, 99)], [(.30, 8), (.32, 99)]), 2)
    d = look(e)  # yang membeli di 70¢ hanya mau 8 kontrak
    assert d["pnl"] == round(8 * .70 + 4 * .68 - cost, 2)
    assert d["stats"]["martingale"]["now"]["balance"] == 20  # belum pasti
    turn(e, 254, Book([], [(.01, 50)]), 2)  # UP tidak dijual: hampir menang
    assert look(e)["pnl"] == round(N * .99 - cost, 2)
    turn(e, 257, Book([(.01, 50)], []), 2)  # tidak ada yang mau membeli UP
    assert look(e)["pnl"] == round(-cost, 2)
    turn(e, 260, Book([], []), 2)  # tidak ada harga sama sekali
    assert look(e)["pnl"] is None
    turn(e, 280, BROKEN)
    cost = e.real.cost
    # Sesudah flip pengaman: pasti, berapa pun harganya sekarang.
    assert e.real.have["no"] == N and look(e)["pnl"] == round(N - cost, 2)
    turn(e, 290, Book([(.95, 99)], [(.06, 99)]), 2)
    assert look(e)["pnl"] == round(N - cost, 2) == -6.25
    assert look(e, 4.9)["pnl"] is not None is look(e, 5)["pnl"]  # harga lama
    e.api.win = ""  # rondenya tutup, hasilnya belum diumumkan
    play(e, T0 + 900, 5)
    d = look(e)
    assert d["pnl"] is None and d["stats"]["martingale"]["now"]["open"]
    e.api.win = "no"
    play(e, T0 + 906, 5)
    d = look(e)
    g = d["stats"]["martingale"]
    assert d["pnl"] is None is g["now"]["open"]
    assert g["today"] == round(N - cost, 2) == round(g["now"]["balance"] - 20, 2)


def test_toy_money_gets_a_live_pnl_too(game):
    e = game()
    play(e, T0 + 176, 70)
    assert look(e)["pnl"] == round(11 * (1 - .06) - e.martingale.cost, 2)


# --- hari ini dan sejak mulai ---
def test_today_starts_at_local_midnight(flips):
    t = Meja(flips, martingale=.5, martingale_usd=90.)
    t.k, won = 8, []  # tiga ronde sebelum tengah malam, dua sesudahnya
    for result in ("yes", "no", "yes", "no", "yes"):
        t.next()
        t.bought()
        before = t.e.real.balance
        t.end(result)
        won.append(t.e.real.balance - before)
    assert t.m.close_ts == MIDNIGHT + 1800 and clock[0] > MIDNIGHT
    now = t.e.summary(clock[0])["martingale"]
    assert now["today"] == round(won[3] + won[4], 2)
    assert now["now"]["balance"] - 90 == pytest.approx(sum(won), abs=.01)
    # Dimulai lagi: "sejak mulai" dari nol, "hari ini" tetap semuanya.
    t.kw = {"martingale_from": clock[0] + 1}
    t.on()
    again = t.e.summary(clock[0])["martingale"]
    assert again["now"]["balance"] == 20 and again["now"]["n"] == 0
    assert now["today"] < -10
    assert again["today"] == now["today"]
    text = shown(t.e)
    assert f"hari ini {ui.ANSI.sub('', ui.usd(now['today']))} " in text
    assert "HASIL +$0.00 " in text


def test_toy_today_forgets_the_old_attempt(game):
    """Uang mainan yang mulai dari awal: hari ini juga dari nol."""
    e = game()
    play(e, T0 + 176, 70)
    e.api.win = "no"
    play(e, T0 + 900, 8)
    assert e.summary(clock[0])["martingale"]["today"] == round(
        e.martingale.balance - 100, 2) < 0
    e = game(martingale=1.0)
    play(e, T0 + 910, 2)
    assert e.summary(clock[0])["martingale"]["today"] == 0
    assert e.martingale.target == 1 and e.db.flipped(0, "flips") < 0


def test_trial_counts_today_apart(make):  # noqa: F811
    e = make(mode="live", key_id="k", key_path="p", trial_usd=9,
             trial_from=T0 + 60)
    for pnl, ts in ((-7, T0), (-1.5, T0 + 90), (.25, MIDNIGHT + 5)):
        past(e, pnl, ts)
    clock[0] = T0 + 900
    assert (e.trial()["today"], e.trial()["total"]) == (-1.25, -1.25)
    assert "hari ini -$1.25 · total -$1.25" in shown(e)  # -$7 sebelum uji mulai
    clock[0] = MIDNIGHT + 900
    assert (e.trial()["today"], e.trial()["total"]) == (.25, -1.25)


# --- daftar transaksi dan rapor ---
class Notes:
    """Catatan transaksi yang ditulis langsung."""

    def __init__(self):
        self.db = Store(":memory:")

    def flip(self, ticker, ts, side, n, cost=0.0, price=.5):
        self.db.q("INSERT INTO flips_asli VALUES(?,?,?,?,20,.9,?,?,?,'cocok')",
                  uuid.uuid4().hex, ticker, ts, side, n, price, cost)

    def end(self, ticker, result=None):
        self.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,9,?)",
                  ticker, result)

    def trade(self, ts, pnl, mode="live", n=1):
        self.db.q("INSERT INTO trades VALUES(?,?,?,?,'no',?,.4,0,.6,'filled',?)",
                  uuid.uuid4().hex, f"KXETH15M-{ts}", ts, mode, n, pnl)


def test_one_line_per_round():
    s = Notes()
    s.end("A", "no")
    s.flip("A", 5, "no", 0, price=.9)    # tidak terisi
    s.flip("A", 20, "no", 9.5, 8, price=.8)
    s.flip("A", 10, "yes", 2, 1.05, price=.51)
    s.end("B", "yes")
    s.flip("B", 11, "yes", 0)            # tidak ada yang terisi: tidak tampil
    s.end("C")
    s.flip("C", 30, "no", 2, 1, price=.49)
    s.trade(15, -.4)
    s.trade(16, .6, "paper")
    s.trade(17, 0, n=0)                  # tidak terisi
    rows = [tuple(r) for r in s.db.latest(9)]
    eth = ("KXETH15M-15", 15, "live", "no", 1, .4, -.4, None, None)
    assert rows == [("C", 30, "live", "no", 2, .49, None, 0, 2), eth,
                    ("A", 10, "live", "yes", 2, .51, pytest.approx(.45), 2, 9.5)]
    assert [r["ticker"] for r in s.db.latest(2)] == ["C", "KXETH15M-15"]
    # Dengan simulasinya, sejak kapan simulasi itu dihitung.
    assert [r["ts"] for r in s.db.latest(9, 16)] == [30, 16, 15, 10]
    assert [r["ts"] for r in s.db.latest(9, 16.1)] == [30, 15, 10]
    # Hanya martingale: dari cara lain tinggal yang masih berjalan.
    assert [r["ts"] for r in s.db.latest(9, alone=True)] == [30, 10]
    s.trade(18, None)
    s.trade(19, None, "paper")
    s.trade(21, None, n=0)
    assert [r["ts"] for r in s.db.latest(9, alone=True)] == [30, 18, 10]
    assert [r["ts"] for r in s.db.latest(9)] == [30, 18, 15, 10]
    assert [r["ts"] for r in s.db.latest(2, alone=True)] == [30, 18]
    # Website versi lama yang masih terbuka membaca tiga ini di setiap baris.
    assert all(r[k] is not None for r in s.db.latest(9, 0)
               for k in ("side", "count", "price"))


def test_only_recent_orders_are_read():
    s = Notes()
    for i in range(1200):
        s.end(f"R{i}", "yes")
        s.flip(f"R{i}", i, "yes", 1, .5)
    assert [r["ts"] for r in s.db.latest(2000)] == list(range(1199, 199, -1))
    assert sum(n for _, n, _ in s.db.daily(True, 0, 0)) == 1200
    assert s.db.earned() == (1200, 1200, 600) and s.db.earned(700)[0] == 500
    empty = Notes().db
    assert empty.latest(4) == [] == empty.daily(True, 0, 0)
    assert empty.earned() == (0, 0, 0)


def test_daily_report_by_local_day():
    s, day = Notes(), 86400
    zone = 7 * 3600  # WIB
    s.end("A", "yes")
    s.flip("A", day - zone - 1, "yes", 2, 1.05)   # 23:59:59 hari ke-0
    s.end("B", "no")
    s.flip("B", day - zone, "yes", 2, 1.05)       # 00:00 hari ke-1
    s.flip("B", day - zone + 60, "no", 10, 8.2)
    s.end("C")
    s.flip("C", day + 60, "yes", 2, 1.05)         # belum selesai
    s.trade(day, -.4)
    s.trade(day + 1, None)
    s.trade(day + 4, 0, n=0)                      # tidak terisi
    s.trade(day + 5, 0, "paper", n=0)
    s.trade(day + 2, .6, "paper")
    s.trade(day + 3, .7, "paper")
    real = [tuple(r) for r in s.db.daily(True, zone, 0)]
    assert real == [(0, 1, pytest.approx(.95)), (1, 2, pytest.approx(.35))]
    assert [tuple(r) for r in s.db.daily(False, zone, 0)] == [
        (1, 2, pytest.approx(1.3))]
    assert [tuple(r) for r in s.db.daily(True, zone, day - zone + 1)] == [
        (1, 1, pytest.approx(-.4))]
    # Semua uang asli bersama: satu ronde satu transaksi, yang berjalan tidak.
    assert s.db.earned() == (3, 2, pytest.approx(1.3))
    assert s.db.earned(day) == (1, 0, pytest.approx(-.4))


# --- yang ditampilkan ---
def test_only_the_martingale_is_real(flips):
    e = flips(only="BTC,ETH")
    text = shown(e)
    assert "belum ada transaksi dengan uang asli" in text
    assert "hari ini +$0.00" in text and "PNL LIVE" not in text
    assert "SIMULASI" not in text
    past(e, -9.5, T0 - 9)  # cara lain yang sudah dimatikan
    play(e, T0 + 176, 70)
    e.db.q("INSERT INTO trades VALUES('s','KXSOL15M-x',?,'paper','yes',1,.5,0,"
           ".6,'filled',.5)", T0 + 20)
    turn(e, 300, BROKEN)
    n = int(e.real.have["no"])
    text = shown(e)
    assert "SIMULASI" not in text and "SOL" not in text
    assert f"BTC   UP 12 DOWN {n} berjalan" in text and "-$9.50" not in text
    assert "belum ada transaksi" not in text
    live = ui.ANSI.sub("", ui.usd(look(e)["pnl"]))
    assert f"PNL LIVE {live} di harga sekarang" in text
    s = look(e)["stats"]
    assert s["real"] is True and s["full"] is False and s["trial"] is None
    assert [(t["mode"], t["up"], t["down"]) for t in s["trades"]] == [
        ("live", 12, n)]
    e.api.win = "no"
    play(e, T0 + 900, 8)
    won = ui.ANSI.sub("", ui.usd(e.real.balance - 20))
    text = shown(e)
    assert f"UP 12 DOWN {n} {won} " in text and f"hari ini {won} " in text
    assert f"HASIL {won} " in text and "PNL LIVE" not in text
    # Hasil per hari di tab Otak bot tetap semua uang asli hari itu.
    e.think()
    assert [d[3:] for d in json.loads(e.brain)["days"]] == [
        [2, round(e.real.balance - 20 - 9.5, 2)]]


def test_running_purchase_of_another_way_stays_in_sight(flips):
    """Cara lain dimatikan saat pembeliannya masih berjalan: tampil sampai
    hasilnya keluar. Selama cara itu menyala, semua hasilnya tampil."""
    e = flips(only="BTC,ETH")
    e.db.q("INSERT INTO trades VALUES('t','KXETH15M-x',?,'live','no',7,.96,0,"
           ".97,'filled',NULL)", T0 - 60)
    assert "ETH   DOWN 7×96¢ ASLI berjalan" in shown(e)
    assert [(t["ticker"], t["pnl"]) for t in look(e)["stats"]["trades"]] == [
        ("KXETH15M-x", None)]
    e.db.q("UPDATE trades SET pnl=-6.72")
    assert "ETH   DOWN" not in shown(e) and "-$6.72" not in shown(e)
    assert look(e)["stats"]["trades"] == []
    e.cfg.trial_usd = 14
    assert "ETH   DOWN 7×96¢ ASLI -$6.72" in shown(e)
    assert [t["pnl"] for t in look(e)["stats"]["trades"]] == [-6.72]


def test_terminal_reads_a_view_from_the_old_version(flips):
    e = flips()
    play(e, T0 + 176, 70)
    assert "PNL LIVE" in shown(e)
    view = e.db.get("view")
    e.db.put("view", {**view, "pnl": 0.0})  # impas juga ditulis
    text = ui.ANSI.sub("", ui.render(e.cfg, e.db, clock[0]))
    assert "PNL LIVE +$0.00 " in text
    del view["pnl"]
    e.db.put("view", view)
    text = ui.ANSI.sub("", ui.render(e.cfg, e.db, clock[0]))
    assert "PNL LIVE" not in text and "POSISI 12 kontrak" in text
    # Aturan yang lama: bagian martingalenya menunggu sampai botnya baru.
    del view["martingale"]["rule"]["low"]
    e.db.put("view", view)
    text = ui.ANSI.sub("", ui.render(e.cfg, e.db, clock[0]))
    assert "MARTINGALE" not in text and "OTAK BOT" in text


def test_trial_and_martingale_keep_their_own_results(flips):
    """Di bagian uji hanya hasil uji, karena batas ruginya sendiri-sendiri."""
    e = flips(trial_usd=14, trial_from=T0, trial_now=1)
    play(e, T0 + 176, 70)
    e.api.win = "no"
    play(e, T0 + 900, 8)
    e.db.q("DELETE FROM trades")
    past(e, .35, T0 + 5)
    text, s = shown(e), look(e)["stats"]
    assert "UJI UANG ASLI" in text and "SIMULASI" not in text
    assert "hari ini +$0.35 · total +$0.35" in text and "1 transaksi" in text
    assert "HASIL -$11.44 · batas rugi $20" in text
    assert "hari ini -$11.44" in text
    assert (s["trial"]["today"], s["martingale"]["today"]) == (.35, -11.44)


def test_toy_martingale_only_without_any_real_money(lima, loose):  # noqa: F811
    e = steady(lima(**YAKIN), .96)
    play(e, T0 + 176, 70)
    assert e.martingale.open  # tetap berjalan, hanya tidak ditampilkan
    d, text = look(e), shown(e)
    assert d["stats"]["martingale"] is None is d["pnl"]
    assert "UJI UANG ASLI" in text
    assert "MARTINGALE" not in text and "SIMULASI" not in text
    e = steady(lima(mode="paper", trial_usd=0, trial_five=0), .96)
    assert "belum ada transaksi" not in shown(e)  # tulisan untuk uang asli
    play(e, T0 + 250, 2)
    d, text = look(e), shown(e)
    assert d["stats"]["martingale"]["now"]["open"] and d["pnl"] is not None
    assert d["stats"]["real"] is False
    assert "MARTINGALE BTC · UANG MAINAN" in text and "SALDO SIMULASI" in text


def test_full_real_money_hides_the_simulation_too(make):  # noqa: F811
    e = make(mode="live", key_id="k", key_path="p")
    play(e)
    text, s = shown(e), look(e)["stats"]
    assert "UANG ASLI" in text and "SIMULASI" not in text
    assert s["real"] is s["full"] is True and s["trades"] == []
    assert e.db.latest(9, 0)[0]["mode"] == "paper"  # simulasinya tetap jalan
    # Yang dulu dibeli dengan cara lain ikut dihitung, sama di kedua tempat.
    past(e, -9.5)
    past(e, .25, T0 - 86400)
    for i, (side, n, cost) in enumerate((("yes", 2, 1.05), ("no", 9, 7.3))):
        e.db.q("INSERT INTO flips_asli VALUES(?,?,?,?,?,?,?,?,?,'cocok')",
               f"m{i}", "KXBTC15M-lama", T0 - 90000 + i, side, n, .8, n, .8, cost)
    e.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'no')",
           "KXBTC15M-lama", T0 - 89000)
    text, money = shown(e), look(e)["stats"]["money"]
    assert money["paper"]["n"] == 0  # simulasinya belum ada yang selesai
    money = money["live"]
    assert (money["n"], money["win"]) == (3, 2)
    assert (money["total"], money["today"]) == pytest.approx((-8.6, -9.5))
    assert "hari ini -$9.50 · total -$8.60" in text and "3 transaksi" in text


def test_everything_returns_with_the_simulation(flips):
    e = flips()
    play(e, T0 + 176, 70)
    e.api.win = "yes"
    play(e, T0 + 900, 8)
    e = flips(martingale_usd=0, mode="paper")
    play(e, T0 + 910, 3)
    text, s = shown(e), look(e)["stats"]
    toy = s["money"]["paper"]
    assert toy["n"] == 1 and f"SALDO SIMULASI ${100 + toy['total']:.2f}" in text
    assert "MARTINGALE BTC · UANG MAINAN" in text and s["real"] is False
    # Hasil uang asli tetap terlihat, termasuk martingalenya.
    assert "UANG ASLI " in text and "hari ini +$0.56 · total +$0.56" in text
    assert "BTC   martingale ASLI +$0.56 " in text
    past(e, -9.5)
    past(e, .25, T0 - 86400)
    assert "hari ini -$8.94 · total -$8.69" in shown(e)


def test_entered_means_real_money_while_it_is_on(lima, loose):  # noqa: F811
    """Tanda "bot sudah masuk" tidak untuk pembelian simulasi."""
    kw = {**YAKIN, "trial_main": 0, "only": "BTC,ETH"}
    e = steady(lima(**kw), .96)
    play(e, T0 + 750, 35)
    paper = {r[0].split("-")[0] for r in e.db.q(
        "SELECT ticker FROM trades WHERE mode='paper'")}
    assert ETH in paper and held(look(e)) == {FIVE}
    # Order asli yang tidak terisi bukan pembelian.
    e.db.q("INSERT INTO trades VALUES('a',?,?,'live','yes',5,.9,0,.6,'sent',"
           "NULL)", f"{ETH}-1", clock[0])
    assert ETH in held(look(e))
    e.close_empty("a")
    assert held(look(e)) == {FIVE}
    assert FIVE in {t.split("-")[0] for t in e.traded} >= {ETH}
    text = ui.render(e.cfg, e.db, clock[0])
    assert text.count(ui.C["o"]) > 0
    e.api.win = "yes"
    play(e, T0 + 901, 5)  # yang lama sudah selesai
    assert held(look(e)) == set()
    e = steady(lima(mode="paper", trial_usd=0, trial_five=0), .96)
    play(e, T0 + 1650, 35)
    assert ETH in held(look(e))  # semuanya simulasi: seperti biasa


# --- halaman website ---
def test_every_id_used_by_the_scripts_exists_once():
    page = (STATIC / "index.html").read_text()
    ids = re.findall(r'\bid="([\w-]+)"', page)
    assert len(ids) == len(set(ids)) > 60
    for f in STATIC.glob("*.js"):
        code = f.read_text()
        used = set(re.findall(r'\$\("([\w-]+)"\)', code))
        used |= set(re.findall(r'\["(bet\w)", ', code))
        assert not used - set(ids), f.name


def test_midnight_is_where_the_tests_think_it_is():
    assert day_start(MIDNIGHT + 1, "Asia/Jakarta") == MIDNIGHT
