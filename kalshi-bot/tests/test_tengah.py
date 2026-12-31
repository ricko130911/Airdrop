"""Mode tengah: unggulan di tengah ronde 15 menit, jalurnya sendiri."""
import itertools
import json
import re
import sqlite3
from dataclasses import replace

import pytest

from kbot import __main__ as cli, asli, config, strategy as st, ui
from kbot.config import Config
from kbot.engine import LIMA, TENGAH
from kbot.kalshi import Book, KalshiError, fee
from kbot.store import Store
from test_asli import CLEAR, LOSS, WIN, hp, past, twins  # noqa: F401
from test_bot import FIVE, SER, T0, clock, make, play  # noqa: F401
from test_lima import (Rounds, cmd, money, narrow, paper,  # noqa: F401
                       running, tickers, write)

BTC, ETH, SOL, XRP, HYPE = (
    f"KX{c}15M" for c in ("BTC", "ETH", "SOL", "XRP", "HYPE"))
NEAR = Book([(.96, 1000)], [(.05, 1000)])
HIGH = Book([(.995, 1000)], [(.01, 1000)])  # terlalu mahal untuk semua jalur
UNIT = .96 + .07 * .96 * .04  # harga satu kontrak di buku NEAR
START = T0 + 900 - st.MIDDLE["max_left"]  # sisa 11:00
SURE = {"trial_main": 1, "trial_bet": 10., "trial_now": 1}


@pytest.fixture
def mid(make, monkeypatch):  # noqa: F811
    """Empat dari lima koin besar, dan satu yang bukan."""
    for t in (ETH, SOL, XRP, HYPE):
        monkeypatch.setitem(SER, t, (t[2:-3], True))

    def f(book=NEAR, **kw):
        e = make(**{"only": "BTC,ETH,SOL,XRP,HYPE", "mode": "live",
                    "key_id": "k", "key_path": "p",
                    "trial_usd": 20, "trial_from": T0,
                    "trial_main": 0, "trial_mid": 2.0, **kw})
        e.api = Rounds()
        e.api.book = book
        return e
    return f


def state(e, t=BTC, n=1):
    return e.rows[f"{t}-{n}"].get("mid")


# --- kapan dan apa yang dibeli ---
def test_buys_the_favourite_at_eleven_minutes_left(mid):
    e = mid(only="BTC")
    play(e, T0 + 100, int(START - T0 - 100))
    assert e.api.orders == [] and state(e) == "awal"
    play(e, START, 5)
    assert e.api.orders == [(f"{BTC}-1", "yes", 2, .97)]
    assert state(e) == "masuk" == e.rows[f"{BTC}-1"]["why"]
    real, sim = twins(e)
    assert real == sim and real[0][:4] == (f"{BTC}-1", "yes", 2, .96)
    play(e, T0 + 901, 5)
    assert e.db.total("live") == pytest.approx(2 - 2 * .96 - fee(.96, 2))


@pytest.mark.parametrize("sure", [False, True])
@pytest.mark.parametrize("since,bought", [
    (START - 1, 660), (START + 7, 600), (START + 25, 600), (START + 70, 540),
    (START + 130, 480), (START + 190, None)])
def test_looks_only_when_a_minute_starts(mid, since, bought, sure):
    """Harganya baru cocok sejak `since`: menunggu menit berikutnya.

    Mode yakin, yang menimbang tiap 30 detik, tidak mengubahnya.
    """
    e = mid(HIGH, only="BTC", **SURE if sure else {})
    play(e, START - 20, int(since - START + 20))
    assert e.api.orders == []
    e.api.book = NEAR
    play(e, since, 300)
    at = e.db.one("SELECT ts FROM trades WHERE mode='live'")
    if bought:
        assert 0 < bought - (T0 + 900 - at) <= 5
    else:
        assert at is None and state(e) == "akhir"


def test_lane_sides_with_the_market_not_against_it(mid):
    """Pasar menjagokan DOWN: yang dibeli DOWN, walau modelnya lebih suka UP."""
    e = mid(Book([(.03, 1000)], [(.98, 1000)]), only="BTC")
    play(e, START, 5)
    assert e.api.orders == [(f"{BTC}-1", "no", 2, .99)]


def test_only_the_big_coins(mid, monkeypatch):
    assert st.MID_COINS == ("BTC", "ETH", "SOL", "XRP", "DOGE")
    monkeypatch.setitem(SER, FIVE, ("BTC", True))
    e = mid(only="HYPE,BTC5M")
    play(e, START, 300)
    assert e.api.orders == []
    assert not any("mid" in r for r in e.rows.values())
    assert e.lanes(e.api.mk(HYPE)) == ("kripto",)
    assert e.lanes(e.api.mk(FIVE)) == (LIMA,)
    e = mid()
    assert e.lanes(e.api.mk(ETH)) == (TENGAH, "kripto")


def test_a_price_that_just_jumped_does_not_matter_here(mid):
    """Saringan lonjakan hanya milik mode yakin, begitu juga cara ujinya."""
    e = mid(only="BTC", **SURE)
    e.api.tape = [.90]
    play(e, START, 5)
    assert tickers(e) == [f"{BTC}-1"]


def test_does_not_buy_on_old_data(mid):
    """Harga Binance berhenti saat menitnya berganti: menunggu menit nanti."""
    e = mid(only="BTC")
    play(e, START - 20, 20)
    e.do_ticks, fetch = (lambda: None), e.do_ticks
    play(e, START, 8)
    assert e.api.orders == []
    e.do_ticks = fetch
    play(e, START + 8, 60)
    (r,) = e.db.q("SELECT * FROM trades WHERE mode='live'")
    assert 0 < 600 - (T0 + 900 - r["ts"]) <= 5


def test_state_is_shown_before_the_data_is_complete(mid):
    e = mid(only="BTC")
    e.api.book = Book([], [])
    play(e, START, 2)
    assert state(e) == e.rows[f"{BTC}-1"]["why"] == "data"


@pytest.mark.parametrize("book,why", [
    (Book([(.94, 1000)], [(.07, 1000)]), "batas"),    # terlalu murah
    (Book([(.95, 1000)], [(.06, 1000)]), "siap"),
    (Book([(.99, 1000)], [(.02, 1000)]), "siap"),
    (Book([(.991, 1000)], [(.01, 1000)]), "batas"),   # terlalu mahal
    (Book([(.97, 1000)], [(.05, 1000)]), "siap"),
    (Book([(.97, 1000)], [(.06, 1000)]), "lebar"),
    (Book([(.96, .4), (.995, 9)], [(.05, 1000)]), "batas")])  # tak ada 1 utuh
def test_limits(mid, book, why):
    e = mid(book, only="BTC", **SURE)
    play(e, START + 10, 2)  # menitnya sudah lewat: hanya dinilai
    assert state(e) == why
    play(e, START + 12, 280)
    assert len(e.api.orders) == (why == "siap")


@pytest.mark.parametrize("ask,limit", [
    (.95, .96), (.965, .975), (.98, .99), (.985, .99), (.99, .99)])
def test_pays_at_most_one_cent_more_than_it_saw(mid, ask, limit):
    e = mid(Book([(ask, 1000)], [(round(1.01 - ask, 3), 1000)]), only="BTC")
    play(e, START, 5)
    assert [o[3] for o in e.api.orders] == [limit]


def test_does_not_chase_deep_into_the_book(mid):
    """Hanya sedikit yang dijual di harga cocok: beli sebanyak itu saja."""
    e = mid(Book([(.95, 3), (.96, 2), (.97, 1000)], [(.05, 1000)]), only="BTC",
            trial_mid=10.)
    play(e, START, 5)
    assert e.api.orders == [(f"{BTC}-1", "yes", 5, .96)]


def test_crumbs_at_the_best_price_do_not_count(mid):
    """Yang terbaik cuma sisa 0,4 kontrak: batasnya dari harga berikutnya."""
    e = mid(Book([(.95, .4), (.965, 1000)], [(.05, 1000)]), only="BTC")
    play(e, START, 5)
    assert e.api.orders == [(f"{BTC}-1", "yes", 2, .975)]


def test_the_whole_cent_above_is_usable():
    """Pembulatan komputer tidak boleh memotong batas satu sennya."""
    for i in range(950, 981):
        price, top = i / 1000, (i + 10) / 1000
        s = st.decide(Book([(price, 1), (top, 1000)], [(1.01 - price, 1000)]),
                      price, 0, st.middle(Config()), .07, 100, 10.0)
        assert s.price == top and s.count > 5, price


def test_tries_again_a_minute_later_when_the_price_ran_away(mid):
    e = mid(only="BTC")
    buy = e.api.buy

    def moved(*order):
        e.api.book = Book([(.98, 1000)], [(.03, 1000)])
        return buy(*order)
    e.api.buy = moved
    play(e, START, 3)
    assert len(e.api.orders) == 1 and state(e) == "lolos"
    e.api.book, e.api.buy = NEAR, buy
    play(e, START + 3, 57)
    assert len(e.api.orders) == 1 and state(e) == "siap"
    play(e, START + 60, 5)
    assert len(e.api.orders) == 2 and state(e) == "masuk"
    assert [r[2] for r in twins(e)[0]] == [2]  # yang gagal tidak ikut dihitung


# --- paling banyak tiga koin per ronde ---
def test_three_coins_per_round(mid):
    e = mid()
    play(e, START, 200)
    assert len(e.api.orders) == st.PER_ROUND == 3
    seen = sorted(str(state(e, t)) for t in (BTC, ETH, SOL, XRP, HYPE))
    assert seen == ["None", "masuk", "masuk", "masuk", "ronde"]
    play(e, START + 900, 200)
    assert [t[-2:] for t in tickers(e)] == ["-1"] * 3 + ["-2"] * 3


def test_unfilled_orders_do_not_use_up_the_round(mid):
    e = mid()
    e.api.mode = "miss"
    play(e, START, 50)
    assert set(tickers(e)) == {f"{t}-1" for t in (BTC, ETH, SOL, XRP)}
    e.api.mode = "fill"
    play(e, START + 50, 60)
    assert sorted(str(state(e, t)) for t in (BTC, ETH, SOL, XRP)) == [
        "masuk", "masuk", "masuk", "ronde"]


def test_unclear_orders_use_up_the_round(mid, monkeypatch):
    """Selama nasib tiga order belum jelas, koin keempat menunggu."""
    e = mid()
    e.api.mode = "miss"

    def silent(*order):
        raise KalshiError(503, "x")
    monkeypatch.setattr(e.api, "outcome", silent)
    play(e, START, 90)
    assert len(e.api.orders) == len(e.checks) == 3
    assert state(e, XRP) == "ronde"


def test_restart_remembers_the_round(mid):
    e = mid(only="BTC,ETH,SOL")
    play(e, START, 5)
    assert len(e.api.orders) == 3
    e = mid(only="XRP")
    assert len(e.mids) == 3 and e.used == set()
    play(e, START + 10, 200)
    assert e.api.orders == [] and state(e, XRP) == "ronde"
    play(e, START + 900, 5)
    assert tickers(e) == [f"{XRP}-2"]


def test_old_rounds_are_forgotten(mid):
    e = mid(only="BTC")
    play(e, START, 5)
    assert e.mids == {f"{BTC}-1": T0 + 900}
    play(e, T0 + 2200, 3)
    assert e.mids == {}


# --- uang asli ---
@pytest.mark.parametrize("kw", [
    {"mode": "paper", "trial_usd": 0, "trial_mid": 0},
    {"mode": "paper", "trial_usd": 0, "trial_mid": 7.},  # sisa yang lama
    {"trial_usd": 0}, {"trial_mid": 0}, {"trial_mid": 0, **SURE}])
def test_only_simulated_until_it_is_switched_on(mid, kw):
    """Sesudah `kbot perbarui` saja, uang aslinya tetap seperti sebelumnya."""
    e = mid(only="BTC", **kw)
    e.returns[BTC] = list(enumerate([.5, -.3] * 110))
    e.judge()
    play(e, START, 5)
    assert e.api.orders == []
    (r,) = e.db.q("SELECT * FROM trades")
    assert (r["mode"], r["count"], r["price"]) == ("paper", 2, .96)
    if e.trial():
        assert e.trial()["mid"] is None
        assert e.permit(e.api.mk(BTC), TENGAH) == (
            False, "uang asli tidak dinyalakan di jalur ini")


def test_balance_is_prepared_when_only_this_lane_buys(mid):
    """Order tidak boleh menunggu jawaban saldo dulu."""
    e = mid(only="BTC")
    play(e, T0 + 100, 1)
    e.do_cash()
    assert e.cash == {2: 1000.0}
    e = mid(only="BTC", trial_mid=0)
    play(e, T0 + 102, 1)
    e.do_cash()
    assert e.cash == {}


@pytest.mark.parametrize("bet,count", [(1, 1), (2, 2), (5, 5), (10, 10)])
def test_simulation_uses_the_same_stake(mid, bet, count):
    e = mid(only="BTC", trial_mid=float(bet))
    play(e, START, 5)
    real, sim = twins(e)
    assert real == sim and real[0][2] == count
    assert e.stats.get("middle") is None  # belum diterbitkan
    e.publish(clock[0] + 9)
    assert e.stats["middle"]["bet"] == bet


@pytest.mark.parametrize("usd", [3, 11, 20])
def test_never_passes_the_loss_limit(mid, usd):
    """Semua salah, bersama mode yakin dan pasar 5 menit di batas yang sama."""
    e = mid(trial_usd=usd, trial_mid=5., trial_main=1, trial_bet=10.,
            trial_now=1)
    e.api.win = "no"
    for i in range(5):
        e.returns = {t: [] for t in e.returns}  # rem dilepas
        e.judge()
        e.api.book = NEAR
        play(e, START + 900 * i, 130)
        assert e.db.total("live") - e.db.open_risk("live") >= -usd
        e.api.book = CLEAR
        play(e, T0 + 900 * i + 775, 60)
        assert e.db.total("live") - e.db.open_risk("live") >= -usd
        play(e, T0 + 900 * (i + 1) + 1, 4)
    assert -usd <= e.db.total("live") < -usd + 1
    assert e.trial()["mid"]["why"] == "berhenti: batas rugi tercapai"


def test_daily_loss_limit_counts_too(mid):
    e = mid(only="BTC", daily_loss_usd=30.0, trial_usd=60)
    past(e, -29.5, T0 + 5)
    play(e, START, 5)
    assert e.api.orders == [] and len(paper(e)) == 1


def test_same_coin_is_never_bought_twice_in_a_round(mid):
    """Mode yakin membeli koin lain di ronde yang sama, dengan modalnya."""
    e = mid(only="ETH,SOL,XRP,BTC", trial_sure=st.OFTEN, **SURE)
    play(e, START, 200)
    first = tickers(e)
    e.api.book = CLEAR
    play(e, T0 + 770, 100)
    left = {f"{t}-1" for t in (ETH, SOL, XRP)} - set(first)
    assert len(first) == 3 and set(tickers(e)) - set(first) == left
    assert len(tickers(e)) == len(set(tickers(e)))
    assert {n for t, _, n, _ in e.api.orders if t in left} <= {10}


def test_sure_mode_round_is_not_used_up_by_this_lane(mid):
    e = mid(only="ETH,SOL", **SURE)
    e.api.closed.add(SOL)
    play(e, START, 200)
    assert tickers(e) == [f"{ETH}-1"]
    e.api.closed.clear()
    e.scan_at.clear()
    e.api.book = CLEAR
    play(e, T0 + 770, 60)
    assert tickers(e) == [f"{ETH}-1", f"{SOL}-1"]
    assert e.closed(e.api.mk(SOL), "kripto") == "ronde"


def test_failed_try_leaves_the_coin_to_the_sure_mode(mid):
    """Di tengah ronde tidak terisi, di akhir dibeli mode yakin: miliknya."""
    e = mid(only="ETH,SOL", **SURE)
    e.api.closed.add(SOL)
    e.api.mode = "miss"
    play(e, START, 200)
    assert e.db.one("SELECT lane FROM lanes") == TENGAH and len(e.mids) == 1
    e.api.mode, e.api.book = "fill", CLEAR
    play(e, T0 + 440, 380)
    assert e.db.one("SELECT lane FROM lanes") == "kripto" and e.mids == {}
    assert e.closed(e.api.mk(SOL), "kripto") == "ronde"
    assert e.closed(e.api.mk(SOL), TENGAH) is None
    play(e, T0 + 820, 90)
    assert len(e.returns[ETH]) == 1
    assert e.db.tally("live", 0, TENGAH) == (0, 0) != e.db.tally("live")


# --- hasilnya tidak tercampur ---
def test_results_do_not_prove_the_other_ways_of_buying(mid):
    e = mid(only="BTC")
    play(e, START, 5)
    play(e, T0 + 901, 5)
    assert e.db.tally("live") == e.db.tally("live", 0, TENGAH) == (1, 1)
    assert e.returns[BTC] == [] and e.db.proof(0) == []
    ((t, end, ret),) = e.db.proof(0, middle=True)
    assert (t, end) == (f"{BTC}-1", T0 + 900) and 0 < ret < .05
    assert e.proof["kripto"][0] == 0
    e = mid(only="BTC")  # sesudah menyala lagi juga tidak
    assert e.returns[BTC] == []


def test_other_ways_do_not_count_for_this_lane(mid):
    e = mid(CLEAR, only="BTC", trial_mid=0)
    play(e, T0 + 60, 400)
    play(e, T0 + 901, 5)
    assert e.db.tally("paper")[0] == 1
    assert e.db.tally("paper", 0, TENGAH) == (0, 0)
    assert len(e.returns[BTC]) == len(e.db.proof(0)) == 1
    assert e.db.proof(0, middle=True) == []


def test_purchase_from_just_before_the_update_still_counts(mid):
    """Versi lama belum mencatat jalurnya; hasilnya baru keluar sekarang."""
    e = mid(CLEAR, only="BTC", trial_mid=0)
    play(e, T0 + 60, 5)
    e.db.q("DELETE FROM lanes")
    play(e, T0 + 901, 5)
    assert len(e.returns[BTC]) == 1


def test_database_of_an_older_version(tmp_path):
    """Pembelian yang dicatat sebelum ada jalur tetap jadi bukti yang lama."""
    path = str(tmp_path / "lama.db")
    db = Store(path)
    db.q("INSERT INTO markets(ticker,close_ts,result) VALUES('KXBTC15M-1',9,"
         "'yes')")
    db.q("INSERT INTO signals VALUES('KXBTC15M-1',5,'yes',.9,.95,.05)")
    old = sqlite3.connect(path)
    old.execute("DROP TABLE lanes")
    old.commit()
    old.close()
    db = Store(path)
    assert [tuple(r) for r in db.proof(0)] == [("KXBTC15M-1", 9, .05)]
    assert db.proof(0, middle=True) == [] and db.tally("live", 0, TENGAH) == (
        0, 0)


# --- tampilan ---
@pytest.mark.parametrize("kw,lines", [
    ({}, ["hanya mode tengah: $2 per pembelian"]),
    ({"trial_five": 3.0}, ["mode tengah: $2 per pembelian",
                           "pasar 5 menit: $3 per pembelian",
                           "tengah 1 selesai, 1 menang",
                           "5 menit: belum ada yang selesai"]),
    (SURE, ["mode tengah: $2 per pembelian", "tengah 1 selesai, 1 menang"])])
def test_dashboards_show_the_lane(mid, kw, lines):
    e = mid(only="BTC", **kw)
    play(e, START, 5)
    e.db.q("INSERT INTO trades VALUES('x','KXSOL15M-x',?,'paper','yes',1,.5,"
           "0,.6,'filled',.5)", T0 + 9)  # dibeli jalur lain
    play(e, T0 + 901, 4)
    e.publish(clock[0] + 9)
    e.publish(clock[0] + 10)
    d = json.loads(e.snap)
    m = d["stats"]["middle"]
    assert (m["n"], m["win"], m["most"], m["bet"]) == (1, 1, 3, 2)
    assert m["total"] == pytest.approx(2 - 2 * UNIT, abs=1e-3)
    assert (m["min_price"], m["max_price"], m["max_left"]) == (.95, .99, 660)
    assert d["rows"][0]["mid"] == "awal"
    t = d["stats"]["trial"]
    assert (t["mid"]["n"], t["mid"]["win"], t["mid"]["state"]) == (1, 1, "aktif")
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 10, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert all(x in text for x in lines)
        assert ("hanya mode tengah" in text) == (not kw)


@pytest.mark.parametrize("five,main,want", [
    (0, 0, "aktif"), (2., 0, "aktif"), (2., 1, "tunggu")])
def test_state_of_the_trial(mid, five, main, want):
    """Salah satu yang jeda tidak membuat semuanya tampak berhenti."""
    e = mid(only="BTC", trial_five=five, trial_main=main)
    e.ready5 = ("jeda", "jeda: 1 pembelian terakhir rugi")
    t = e.trial()
    assert t["state"] == want and t["mid"]["state"] == "aktif"
    assert (t["five"] or {}).get("state") == ("jeda" if five else None)


def test_simulation_shows_its_own_result(mid):
    e = mid(only="BTC", mode="paper", trial_usd=0, trial_mid=0)
    play(e, START, 5)
    e.db.q("INSERT INTO trades VALUES('x','KXSOL15M-x',?,'paper','yes',1,.5,"
           "0,.6,'filled',.5)", T0 + 9)  # dibeli jalur lain
    play(e, T0 + 901, 4)
    e.publish(clock[0] + 9)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 9, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        text = ui.ANSI.sub("", text)
        assert "mode tengah: 1 dari 1 benar +$0.07" in text
        assert " 2 transaksi selesai" in text


# --- perintah `kbot asli tengah` ---
def test_joins_a_running_trial(cmd, capsys):  # noqa: F811
    """Yang sudah menyala tetap jalan, dan batas ruginya tidak mulai lagi."""
    running(cmd.env, trial_five=2.5)
    money(cmd.db, .5)
    old = config.load(cmd.env)
    c = cmd.five("", "setuju", call=asli.middle)
    assert c == replace(old, trial_mid=2.0)
    assert cmd.api.orders == [("KXBTC15M-2", "no", 1, .01, 2)]
    assert len(cmd.restarts) == 1 and "TRIAL_MID=2" in cmd.restarts[0]
    text = narrow(capsys)
    assert "UANG ASLI DI MODE TENGAH" in text and "@@" not in text
    assert "sisa $14.00 dari $14.00, ditambah untung\n$0.50" in text
    assert "banyak $14.50 bersama yang lain\n(termasuk" in text
    assert "menyala di mode tengah,\n  $2.00 per pembelian, mulai" in text
    assert "Yang lain tetap seperti biasa" in text
    assert "Berhenti di sini saja: kbot simulasi tengah" in text


def test_starts_a_new_trial_from_simulation(cmd, capsys):  # noqa: F811
    write(cmd.env, trial_bet=10, trial_now=1, trial_sure=.945, trial_five=3)
    c = cmd.five("5", "", "SETUJU", call=asli.middle)
    assert (c.mode, c.trial_mid, c.trial_main, c.trial_five, c.trial_usd) == (
        "live", 5, 0, 0, 25)
    assert c.trial_bet == c.trial_now == c.trial_sure == 0
    text = narrow(capsys)
    assert "Yang lain hanya simulasi" in text and "bersama" not in text


def test_asks_for_a_new_limit_when_the_old_one_is_used_up(cmd):  # noqa: F811
    running(cmd.env)
    money(cmd.db, -9.5, -4)
    c = cmd.five("", "12", "SETUJU", call=asli.middle)
    assert (c.trial_mid, c.trial_usd, c.trial_main, c.trial_bet) == (
        2, 12, 1, 10)
    assert c.trial_from > T0 + 100


def test_five_minute_command_can_keep_or_replace_it(cmd, capsys):  # noqa: F811
    """`kbot asli 5` menanyakan yang sedang berjalan, termasuk mode tengah."""
    running(cmd.env, trial_main=0, trial_mid=4)
    assert cmd.five("", "", "SETUJU").trial_mid == 4
    c = cmd.five("2", "", "SETUJU")
    assert (c.trial_mid, c.trial_main, c.trial_five) == (0, 0, 2)
    narrow(capsys)


@pytest.mark.parametrize("kw,left", [
    ({}, ("live", 0, 0, 1, 14)), ({"trial_main": 0, "trial_five": 2},
                                  ("live", 0, 2, 0, 14)),
    ({"trial_main": 0}, ("paper", 0, 0, 1, 0))])
def test_stops_only_this_lane(cmd, capsys, kw, left):  # noqa: F811
    running(cmd.env, trial_mid=2, **kw)
    c = cmd.five(call=asli.stop_middle)
    assert (c.mode, c.trial_mid, c.trial_five, c.trial_main,
            c.trial_usd) == left
    text = narrow(capsys)
    assert ("Mode tengah kembali ke simulasi" in text) == (c.mode == "live")


@pytest.mark.parametrize("kw,mode", [({}, "paper"), ({"trial_mid": 2}, "live")])
def test_stopping_the_five_minute_lane_leaves_this_one(cmd, kw,  # noqa: F811
                                                       mode):
    running(cmd.env, trial_main=0, trial_five=2, **kw)
    c = cmd.five(call=asli.stop_five)
    assert (c.mode, c.trial_five, c.trial_mid) == (mode, 0, kw.get(
        "trial_mid", 0))


@pytest.mark.parametrize("kw,typed", [
    ({"sure": True}, ("", "2", "2", "", "14", "SETUJU")),
    ({"now": True}, ("14", "SETUJU")), ({}, ("", "SETUJU"))])
def test_starting_another_trial_keeps_this_lane(  # noqa: F811
        cmd, capsys, kw, typed):
    running(cmd.env, trial_mid=2.5, trial_main=0)
    c = cmd.five(*typed, call=lambda c, env: asli.main(c, env, **kw))
    assert (c.trial_mid, c.trial_main, c.mode) == (2.5, 1, "live")
    text = narrow(capsys)
    assert "Mode tengah ikut memakai batas itu,\n  $2.5 per" in text


def test_everything_stops_together(cmd):  # noqa: F811
    running(cmd.env, trial_mid=2, trial_five=2)
    c = cmd.five(call=asli.stop)
    assert (c.mode, c.trial_mid, c.trial_five, c.trial_usd) == (
        "paper", 0, 0, 0)


# Cara memakai uang asli: pengaturannya -> perintah, penghentinya, isi, nama.
WAYS = {"trial_main": ("yakin", asli.stop_sure, 1, "Mode yakin"),
        "trial_mid": ("tengah", asli.stop_middle, 2.5, "Mode tengah"),
        "trial_five": ("5", asli.stop_five, 10, "Pasar 5 menit"),
        "martingale_usd": ("martingale", asli.stop_flips, 20, "Martingale")}


@pytest.mark.parametrize("on", [
    x for n in range(5) for x in itertools.combinations(WAYS, n)])
@pytest.mark.parametrize("key", WAYS)
def test_stops_one_way_and_names_the_rest(cmd, capsys, key, on):  # noqa: F811
    """Semua gabungan cara yang menyala, lalu satu dihentikan."""
    _, stop, _, name = WAYS[key]
    trial = any(k.startswith("trial") for k in on)
    running(cmd.env, mode="live" if on else "paper", trial_usd=14 * trial,
            **{k: v[2] * (k in on) for k, v in WAYS.items()})
    old = config.load(cmd.env)
    assert list(asli.active(old)) == list(on)
    c, text = cmd.five(call=stop), narrow(capsys)
    rest = [k for k in on if k != key]
    assert list(asli.active(c)) == rest and len(cmd.restarts) == 1
    assert "Yang sudah terbeli selesai sendiri" in text
    if not rest:
        assert c.mode == "paper" and not c.trial_usd and not c.trial_bet
        assert "Bot tidak membeli" in text and "Masih memakai" not in text
        return
    new = {key: 0}
    if rest == ["martingale_usd"]:
        new.update(trial_usd=0, trial_main=1)
    assert c == replace(old, **new)
    assert f"✓ {name} kembali ke simulasi.\n" in text
    said = re.findall(r"^  kbot simulasi ?(\w*)$", text, re.M)
    assert said == [WAYS[k][0] for k in rest] + [""] * (len(rest) > 1)
    assert {*said} <= {"", *cli.WORDS["simulasi"]}


@pytest.mark.parametrize("kw,on", [
    ({"mode": "paper"}, []), ({"mode": "paper", "martingale_usd": 20}, []),
    ({"trial_usd": 0, "martingale_usd": 20}, ["martingale_usd"]),
    ({"trial_usd": 0, "martingale_usd": 20, "martingale": 0}, [])])
def test_leftover_settings_are_not_named(cmd, capsys, kw, on):  # noqa: F811
    """Modal yang masih tertulis, tapi batas rugi atau MODE-nya mati."""
    running(cmd.env, trial_five=10, trial_mid=2, **kw)
    assert list(asli.active(config.load(cmd.env))) == on
    c = cmd.five(call=asli.stop_sure)
    assert list(asli.active(c)) == on and not c.full
    assert ("Masih memakai" in narrow(capsys)) == bool(on)


@pytest.mark.parametrize("kw,said", [
    ({}, "• mode yakin, $10 per ronde:\n  kbot simulasi yakin\n"),
    ({"trial_grow": 1}, "• mode yakin, modal tumbuh:\n  kbot simulasi yakin\n"),
    ({"trial_bet": 0},
     "• 1 kontrak per pasar 15 menit:\n  kbot simulasi yakin\n")])
def test_names_how_the_main_lane_buys(cmd, capsys, kw, said):  # noqa: F811
    running(cmd.env, trial_five=2, trial_mid=2, **kw)
    cmd.five(call=asli.stop_middle)
    text = narrow(capsys)
    assert said in text and ("• pasar 5 menit, $2 per pembelian,\n  dengan cara "
                             "mode yakin:\n  kbot simulasi 5\n") in text
    cmd.five(call=asli.stop_sure)
    text = narrow(capsys)
    small = "trial_bet" in kw
    assert ("✓ Uji 1 kontrak kembali" in text) == small
    assert ("✓ Mode yakin kembali" in text) == (not small)
    assert text.count("kbot simulasi") == 1  # tinggal satu: tanpa "semuanya"


@pytest.mark.parametrize("stop", [v[1] for v in WAYS.values()])
def test_stopping_one_way_says_the_full_mode_is_still_on(  # noqa: F811
        cmd, capsys, stop):
    """MODE=live yang diisi sendiri tidak ikut mati, tapi disebutkan."""
    write(cmd.env, mode="live")
    old = config.load(cmd.env)
    assert old.full
    assert cmd.five(call=stop) == old
    assert narrow(capsys).endswith(
        "menghentikannya:\n• semua pasar (MODE=live):\n  kbot simulasi\n")


def test_tells_how_the_simulation_went(cmd, capsys):  # noqa: F811
    cmd.db.put("series", [{"ticker": BTC, "avg60": True, "mins": 15}])
    for i, (lane, v) in enumerate((("tengah", WIN), ("tengah", LOSS),
                                   ("kripto", 9), (None, 9))):
        cmd.db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')",
                 f"{BTC}-{i}", i)
        cmd.db.q("INSERT INTO signals VALUES(?,?,'yes',.9,.9,?)", f"{BTC}-{i}",
                 i, v)
        if lane:
            cmd.db.q("INSERT INTO lanes VALUES(?,?)", f"{BTC}-{i}", lane)
    c = config.load(cmd.env)
    assert [v for _, v in asli.practice(c, 15, True)] == [WIN, LOSS]
    assert [v for _, v in asli.practice(c)] == [9, 9]
    cmd.five("", "", "SETUJU", call=asli.middle)
    text = narrow(capsys)
    assert "Simulasi mode tengah: 2 pembelian,\n  1 benar" in text
    assert "mulai sekarang" in text  # tanpa rem simulasi


@pytest.mark.parametrize("typed,want", [
    ("asli tengah", "middle"), ("simulasi tengah", "stop_middle"),
    ("asli yakin", "main"), ("simulasi yakin", "stop_sure"),
    ("simulasi", "stop"), ("simulasi langsung", None),
    ("simulasi yakin 5", None), ("simulasi yakni", None),
    ("asli tengah 5", None), ("simulasi tengah yakin", None),
    ("saldo tengah", None), ("asli tenga", None)])
def test_words(monkeypatch, typed, want):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    for name in ("five", "stop_five", "middle", "stop_middle", "main", "stop",
                 "stop_sure"):
        monkeypatch.setattr(asli, name, lambda *a, _n=name, **kw:
                            seen.append(_n))
    if want:
        cli.main()
        assert seen == [want]
    else:
        with pytest.raises(SystemExit, match="tidak mengenal"):
            cli.main()
        assert not seen


@pytest.mark.parametrize("bet", [1, 2, 5, 10])
def test_promised_amounts_are_real(mid, cmd, capsys, bet):  # noqa: F811
    """Angka di "Contoh modal" dicoba di bot dengan harga contohnya, 97 sen."""
    cmd.five("", "", "SETUJU", call=asli.middle)
    said = re.search(rf"^\${bet}: benar \+\$(\S+), salah -\$(\S+)$",
                     narrow(capsys), re.M)
    book = Book([(.97, 1000)], [(.04, 1000)])
    for win, want in (("yes", float(said[1])), ("no", -float(said[2]))):
        e = mid(book, only="BTC", trial_mid=float(bet))
        for table in ("trades", "signals", "samples", "markets", "lanes", "kv"):
            e.db.q(f"DELETE FROM {table}")
        e.traded.clear()
        e.mids.clear()
        e.api.win = win
        play(e, START, 5)
        play(e, T0 + 901, 5)
        assert len(e.api.orders) == 1
        assert e.db.total("live") == pytest.approx(want, abs=.0051)


def test_default_settings_do_not_use_real_money():
    assert Config().trial_mid == 0
