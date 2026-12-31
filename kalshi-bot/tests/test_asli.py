"""Uji uang asli kecil: `kbot asli`, batas ruginya, dan tampilannya."""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests

from kbot import __main__ as cli, asli, config, strategy as st, ui
from kbot.config import Config
from kbot.kalshi import REFUSED, Book, Kalshi, KalshiError, Market, fee
from kbot.kunci import can_buy, settings
from kbot.store import Store
from test_bot import (SER, T0, clock, live_trades, make, play,  # noqa: F401
                      prove, span)

GOOD = [0.5, -0.4] * 50  # 100 simulasi, sedikit untung


def trial(make, usd=5.0, sims=GOOD, **kw):  # noqa: F811
    e = make(mode="live", key_id="k", key_path="p", trial_usd=usd,
             trial_from=T0, **kw)
    e.returns["KXBTC15M"] = list(enumerate(sims))
    e.judge()
    return e


def past(e, pnl, ts=T0 + 1, count=1, price=0.6):
    """Transaksi uang asli yang sudah ada."""
    e.db.q("INSERT INTO trades VALUES(?,?,?,'live','yes',?,?,0,0.6,'filled',?)",
           f"t{pnl}{ts}", f"lama{pnl}{ts}", ts, count, price, pnl)


def twins(e):
    """Pembelian asli dan simulasinya, tanpa kolom yang memang berbeda."""
    return [[tuple(r) for r in e.db.q(
        "SELECT ticker,side,count,price,fees,pnl FROM trades WHERE mode=? "
        "ORDER BY ts", mode)] for mode in ("live", "paper")]


# --- mesin ---
def test_trial_buys_one_contract_next_to_the_simulation(make):  # noqa: F811
    e = trial(make)
    assert not e.gates["KXBTC15M"][0]  # belum terbukti untung
    play(e)
    assert [(t, n) for t, _, n, _ in e.api.orders] == [("KXBTC15M-1", 1)]
    real, paper = twins(e)
    assert real == paper and real[0][2] == 1
    e.api.result, e.api.status = "no", "finalized"
    play(e, T0 + 910, 3)
    real, paper = twins(e)
    assert real == paper and real[0][-1] < 0
    lost = e.db.total("live")
    assert lost == pytest.approx(-0.5 - fee(0.5, 1))
    assert e.trial_left() == pytest.approx(5 + lost)
    t = e.trial()
    assert (t["sent"], t["filled"], t["checked"], t["same"]) == (1, 1, 1, 1)


@pytest.mark.parametrize("sims,state", [
    (GOOD[:99], "tunggu"), ([1.0] + [0.4, -0.5] * 50, "jeda"),
    ([-9.0] + GOOD, "aktif")])
def test_trial_needs_a_healthy_simulation(make, sims, state):  # noqa: F811
    e = trial(make, sims=sims)
    play(e)
    assert e.ready[0] == state == e.trial()["state"]
    assert len(e.api.orders) == (state == "aktif")
    assert len(e.db.q("SELECT * FROM trades WHERE mode='paper'")) == 1


@pytest.mark.parametrize("trades,buys", [
    ([], 1), ([(-0.7, T0 + 1)], 0), ([(None, T0 + 1)], 0),
    ([(-0.4, T0 + 1), (-0.3, T0 + 2)], 0), ([(-0.4, T0 + 1)], 1),
    ([(-0.7, T0 + 1), (0.5, T0 + 2)], 1),
    ([(-9.0, T0 - 5)], 1)])  # sebelum uji ini dimulai
def test_trial_never_loses_more_than_its_limit(make, trades, buys):  # noqa: F811
    """Posisi terbuka dihitung rugi penuh, jadi batasnya tidak bisa lewat."""
    e = trial(make, usd=1.0)
    for pnl, ts in trades:
        past(e, pnl, ts)
    play(e)
    assert len(e.api.orders) == buys
    worst = e.db.total("live", T0) - e.db.open_risk("live")
    assert worst >= -1.0
    assert e.db.q("SELECT * FROM signals")  # simulasi jalan terus


def test_trial_can_start_without_waiting(make):  # noqa: F811
    """`kbot asli langsung`: simulasi rugi pun jalan, batas rugi tetap keras."""
    e = trial(make, sims=[-0.5] * 100, trial_now=1)
    play(e)
    assert len(e.api.orders) == 1 and e.trial()["state"] == "aktif"
    e.publish(clock[0])
    e.publish(clock[0] + 1)
    text = ui.render(e.cfg, e.db, clock[0] + 1)
    assert "aktif, tanpa menunggu simulasi" in text
    e = trial(make, usd=1.0, sims=[], trial_now=1)
    for table in ("trades", "signals"):
        e.db.q(f"DELETE FROM {table}")
    e.traded.clear()
    past(e, -0.98)
    play(e)
    assert e.api.orders == [] and e.trial()["state"] == "habis"
    assert e.db.q("SELECT * FROM signals")  # hanya batas rugi yang menahan


def test_trial_ends_when_the_limit_is_reached(make):  # noqa: F811
    e = trial(make, usd=1.0)
    past(e, -0.98)
    t = e.trial()
    assert t["state"] == "habis" and t["left"] == pytest.approx(0.02)
    play(e)
    assert e.api.orders == []


def test_trial_is_for_crypto_only_and_off_by_default(make):  # noqa: F811
    e = trial(make, only="")
    gold, btc = (SimpleNamespace(series=s) for s in ("KXGOLD15M", "KXBTC15M"))
    assert e.permit(btc, "kripto") == (True, "aktif")
    assert not e.permit(gold, "lain")[0]
    e = make(mode="live", key_id="k", key_path="p")
    assert e.permit(btc, "kripto") == e.gates["KXBTC15M"]
    assert e.trial() is None
    assert make().trial() is None and Config().trial_usd == 0


def test_partial_fill_counts_what_was_bought(make):  # noqa: F811
    """Kalshi bisa mengisi sebagian kontrak."""
    e = trial(make)
    e.api.mode = "part"
    play(e)
    assert live_trades(e)[0]["count"] == 0.4
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 3)
    assert e.db.total("live") == pytest.approx(0.4 * 0.5 - fee(0.5, 0.4))
    real, paper = twins(e)
    assert real == paper
    assert "0.4×50¢" in ui.render(e.cfg, e.db, clock[0])


@pytest.mark.parametrize("found", [(1.0, 0.47, 0.0175), "gagal"])
def test_simulation_copies_an_order_whose_answer_was_lost(make, found):  # noqa: F811
    """Jawabannya hilang: yang ditiru adalah catatan Kalshi, kalau ada."""
    e = trial(make)
    e.api.mode, e.api.found = "timeout", found
    play(e)
    real, paper = twins(e)
    assert [r[:4] for r in real] == [r[:4] for r in paper]
    assert real[0][2:4] == ((1.0, 0.47) if found != "gagal" else (1.0, 0.5))


@pytest.mark.parametrize("trouble", ["ditolak", "batas rugi", "bukan kripto"])
def test_simulation_alone_also_buys_one_contract(make, trouble):  # noqa: F811
    e = trial(make, usd=1.0, only="GOLD" if trouble == "bukan kripto" else "BTC")
    if trouble == "ditolak":
        e.api.mode = "reject"
    elif trouble == "batas rugi":
        past(e, -0.98)
    if trouble == "bukan kripto":
        e.maybe_trade(e.api.mk("KXGOLD15M"), e.api.book, .6, 0, T0 + 100, .07,
                      "lain")
    else:
        play(e)
    paper = e.db.q("SELECT count FROM trades WHERE mode='paper'")
    assert [r["count"] for r in paper] == [1]


def test_simulation_copies_full_size_orders_too(make):  # noqa: F811
    e = make(mode="live", key_id="k", key_path="p")
    prove(e)
    play(e)
    real, paper = twins(e)
    assert real == paper and real[0][2] > 1
    e = make()  # tanpa uang asli: ukurannya menurut saldo simulasi
    for table in ("trades", "signals"):
        e.db.q(f"DELETE FROM {table}")
    e.traded.clear()
    play(e)
    real, paper = twins(e)
    assert not real and 1 < paper[0][2] < 5


def test_refusal_is_shown_until_an_order_is_accepted(make):  # noqa: F811
    e = trial(make)
    e.api.mode = "reject"
    play(e)
    assert e.trial()["refused"] and e.sent["sent"] == 0
    e.publish(clock[0])
    e.stats["at"] = 0
    e.publish(clock[0] + 1)
    text = ui.render(e.cfg, e.db, clock[0] + 1)
    assert "ditolak" in text and "sisa batas rugi $5.00 dari $5.00" in text
    e.api.mode = "miss"
    e.traded.clear()
    e.db.q("DELETE FROM signals")
    e.db.q("DELETE FROM trades")
    play(e, T0 + 180, 3)
    assert e.trial()["refused"] is None and e.sent["sent"] == 1
    assert e.sent["filled"] == 0


@pytest.mark.parametrize("why", [
    *REFUSED.values(), "lokasi atau akun tidak diizinkan: " + "Not here " * 9])
def test_whole_reason_of_a_refusal_fits_a_phone(make, why):  # noqa: F811
    e = trial(make)
    e.refused = why
    lines = [ui.ANSI.sub("", x) for x in ui.trial(e.trial())]
    assert all(len(x) <= ui.W - 2 for x in lines)
    assert f"ditolak: {why}".strip() in " ".join(x.strip() for x in lines)


def test_counters_restart_with_a_new_trial(make):  # noqa: F811
    e = trial(make)
    e.count(sent=1, filled=True)
    assert (trial(make).sent["sent"], e.sent["filled"]) == (1, 1)
    e = make(mode="live", key_id="k", key_path="p", trial_usd=5, trial_from=9)
    assert e.sent["from"] == 9 and not e.sent["sent"] + e.sent["filled"]


def test_profit_does_not_look_like_a_bigger_limit(make):  # noqa: F811
    e = trial(make)
    past(e, 0.8)
    assert e.trial()["left"] == 5 and e.trial_left() == pytest.approx(5.8)


def test_open_positions_are_not_a_reached_limit(make):  # noqa: F811
    e = trial(make, usd=1.0)
    past(e, None, count=1, price=0.97)
    t = e.trial()
    assert t["state"] == "penuh" and t["left"] == pytest.approx(0.03)
    assert e.trial_left() < e.cfg.min_price


@pytest.mark.parametrize("state", ["tunggu", "jeda", "aktif", "penuh", "habis"])
def test_dashboards_show_the_trial(make, state):  # noqa: F811
    sims = {"tunggu": GOOD[:37], "jeda": [-0.1] * 100}.get(state, GOOD)
    e = trial(make, usd=1.0, sims=sims)
    if state in ("habis", "penuh"):
        past(e, -0.99 if state == "habis" else None, price=0.99)
    play(e)
    e.publish(clock[0] + 9)
    shown = json.loads(e.snap)["stats"]["trial"]
    assert shown["state"] == state
    e.publish(clock[0] + 10)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 10, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert "UJI UANG ASLI" in text and "SALDO SIMULASI" in text
        assert ("aktif" if state == "aktif" else shown["why"]) in text


def test_real_results_stay_visible_after_stopping(make):  # noqa: F811
    e = trial(make)
    past(e, 0.35)
    off = make()
    play(off, n=3)
    off.publish(clock[0])
    text = ui.render(off.cfg, off.db, clock[0])
    assert "UANG ASLI" in text and "UJI UANG" not in text and "$0.35" in text


def test_one_contract_uses_the_price_that_fills_it():
    book = Book([(.40, .01), (.45, 50)], [(.56, 50)])
    s = st.decide(book, .70, 0, Config(max_spread=.1), .07, 1e4, stake=0)
    assert (s.side, s.count, s.price) == ("yes", 1, .45)


# --- nasib order di Kalshi ---
def test_order_is_found_by_its_own_id(monkeypatch):
    """Order pengguna sendiri di pasar yang sama tidak boleh tertukar."""
    def part(oid, n, no, cost):
        return {"order_id": oid, "count_fp": n, "fee_cost": cost,
                "yes_price_dollars": f"{1 - no:.4f}",
                "no_price_dollars": f"{no:.4f}"}
    status = {}
    fills = [part("A", "50.00", .9, "0.3150"), part("B", "0.60", .25, "0.0079"),
             part("B", "0.40", .30, "0.0059")]

    def call(method, path, params=None, auth=False, **kw):
        assert method == "GET" and auth
        if path == "/portfolio/fills":
            assert params == {"order_id": "B"}
            return {"fills": fills}
        assert path == "/portfolio/orders" and params["ticker"] == "T"
        return {"orders": [
            {"order_id": "A", "client_order_id": "", "fill_count_fp": "50.00"},
            {"order_id": "B", "client_order_id": "x", "fill_count_fp": "1.00",
             **status},
            {"order_id": "C", "client_order_id": "z", "fill_count_fp": "0.00"}]}
    k = Kalshi()
    monkeypatch.setattr(k, "_call", call)
    assert k.outcome("T", "no", "x") == pytest.approx((1, .27, .0138))
    assert k.outcome("T", "yes", "x") == pytest.approx((1, .73, .0138))
    assert k.outcome("T", "no", "z") == (0, 0, 0)
    assert k.outcome("T", "no", "y") is None
    # Order bot tidak pernah menunggu: statusnya masih yang lama.
    status["status"] = "resting"
    with pytest.raises(KalshiError, match="belum final"):
        k.outcome("T", "no", "x")
    status["status"] = "executed"
    assert k.outcome("T", "no", "x") == pytest.approx((1, .27, .0138))
    fills.pop()  # catatannya menyusul: jangan pakai angka setengah jadi
    with pytest.raises(KalshiError, match="belum lengkap"):
        k.outcome("T", "no", "x")


@pytest.mark.parametrize("status,body,refused,text", [
    (400, '{"error":{"code":"invalid_price","message":"invalid price"}}',
     True, "harga ordernya tidak sah"),
    (400, '{"error":{"code":"insufficient_balance"}}', True, "saldo"),
    (403, '{"error":{"code":"permission_denied"}}', True, "tidak boleh membeli"),
    (403, '{"error":{"code":"Trading_not_allowed_in_X"}}', True,
     "lokasi atau akun tidak diizinkan: Trading not allowed in X"),
    (400, '{"code":"bad_request"}', True, "bad_request"),
    (400, "rusak", True, "HTTP 400: rusak"), (400, "[1]", True, "HTTP 400"),
    (408, '{"error":{"code":"context_canceled"}}', False, "context"),
    (503, "", False, "HTTP 503")])
def test_errors_are_explained(status, body, refused, text):
    e = KalshiError(status, body)
    assert e.refused is refused and text in e.reason


# --- mode yakin: satu pasar per ronde, arah hampir pasti ---
CLEAR = Book([(.93, 1000)], [(.08, 1000)])


@pytest.fixture
def sure(make, monkeypatch):  # noqa: F811
    """Dua koin yang sama-sama hampir pasti naik."""
    monkeypatch.setitem(SER, "KXETH15M", ("ETH", True))
    monkeypatch.setitem(SER, "KXSOL15M", ("SOL", True))

    def f(book=CLEAR, usd=29.0, **kw):
        e = trial(make, usd=usd, sims=[],
                  **{"trial_now": 1, "trial_bet": 10.0, "only": "ETH,SOL", **kw})
        e.api.book = book
        return e
    return f


def whys(e):
    return sorted(r["why"] for r in e.rows.values())


END = T0 + 900 - st.SURE["max_left"]  # mulai di sini mode yakin boleh membeli


def late(e, n=20):
    """Akhir ronde: sampai n detik setelah mode yakin boleh membeli."""
    play(e, END - 30, 30 + n)


def test_sure_mode_waits_for_the_end_of_the_round(sure):
    e = sure()
    play(e, T0 + 100, int(END - T0 - 100))
    assert e.api.orders == [] and whys(e) == ["awal", "awal"]
    # Belajarnya tetap sepanjang ronde.
    noted = e.db.one("SELECT COUNT(*) FROM samples WHERE ticker='KXETH15M-1'")
    assert noted == (900 - 100 - st.SURE["max_left"]) // 60 + 1
    play(e, END, 5)
    assert len(e.api.orders) == 1 and whys(e) == ["masuk", "ronde"]


def test_sure_mode_buys_one_market_per_round(sure):
    e = sure()
    late(e, 70)
    assert len(e.api.orders) == 1 and whys(e) == ["masuk", "ronde"]
    _, side, n, price = e.api.orders[0]
    assert (side, n, price) == ("yes", 10, .95)  # batasnya, bukan harganya
    assert 9 < n * price + fee(price, n) <= 10  # modal $10, biaya termasuk
    assert [r["price"] for r in live_trades(e)] == [.93]
    e.api.result, e.api.status = "yes", "finalized"
    play(e, T0 + 910, 3)
    real, paper = twins(e)
    assert real == paper and len(real) == 1
    assert .5 < e.db.total("live") < 1  # untung sekali benar


def test_sure_mode_gives_the_round_to_another_coin(sure, caplog):
    """Order pertama tidak terisi: koin lain boleh, tapi tetap satu yang isi."""
    caplog.set_level("INFO")  # tingkat yang dipakai bot
    e = sure()
    buy, e.api.mode = e.api.buy, "miss"

    def once(*order):
        got = buy(*order)
        e.api.mode = "fill"
        return got
    e.api.buy = once
    late(e, 70)
    (a, *_), (b, *_) = e.api.orders
    assert a != b and (e.sent["sent"], e.sent["filled"]) == (2, 1)
    assert [r["ticker"] for r in live_trades(e)] == [b]
    assert f"LOLOS {a} yes @0.95" in caplog.text


def test_sure_mode_waits_for_an_unclear_order(sure):
    """Selama nasib order belum jelas, ronde itu tetap dianggap terpakai."""
    e = sure()
    e.api.mode, e.api.found = "miss", "gagal"
    late(e)
    assert len(e.api.orders) == 1 and len(e.checks) == 1
    assert whys(e) == ["ronde", "ronde"]


def test_sure_mode_remembers_the_round_after_a_restart(sure):
    e = sure(only="ETH")
    late(e)
    assert len(e.api.orders) == 1
    e = sure(only="SOL")  # menyala lagi; pasar yang sudah dibeli belum terbaca
    play(e, END + 30, int(st.SURE["max_left"]) - 40)
    assert e.api.orders == [] and whys(e) == ["ronde"]


@pytest.mark.parametrize("book,why", [
    (Book([(.85, 1000)], [(.16, 1000)]), "batas"),    # terlalu murah
    (Book([(.955, 1000)], [(.05, 1000)]), "batas"),   # terlalu mahal
    (Book([(.95, 1000)], [(.06, 1000)]), "siap"),
    (Book([(.93, 1000)], [(.12, 1000)]), "lebar"),
    (Book([(.05, 1000)], [(.96, 1000)]), "ragu")])    # pasar yakin turun
def test_sure_mode_has_its_own_limits(sure, book, why):
    e = sure(book)
    play(e, END + 10, 2)  # menitnya sudah lewat: hanya dinilai
    assert whys(e) == [why, why]
    play(e, END + 12, int(st.SURE["max_left"]) - 60)
    assert len(e.api.orders) == (why == "siap")


@pytest.mark.parametrize("p,ask,count", [
    (.94, .90, 0), (.951, .90, 10), (.952, .95, 0), (.954, .95, 10),
    (.99, .89, 0), (.06, .10, 0)])
def test_sure_mode_needs_a_sure_bot_and_a_fair_price(p, ask, count):
    """Yakin 95% saja tidak cukup: harganya tidak boleh lebih mahal dari itu."""
    cfg = Config(**st.SURE)
    book = Book([(ask, 1000)], [(round(1.01 - ask, 2), 1000)])
    s = st.decide(book, p, 0, cfg, .07, 100, stake=10)
    assert (s.count if s else 0) == count
    if s:
        assert 9 < s.count * s.avg + fee(s.avg, s.count) <= 10


@pytest.mark.parametrize("p,ask,limit", [
    (.96, .93, .95), (.951, .93, .947), (.951, .947, .947), (.9534, .95, .95)])
def test_sure_mode_follows_the_price_while_it_is_fair(p, ask, limit):
    """Ordernya butuh waktu; harganya boleh bergeser selama masih layak."""
    book = Book([(ask, 1000)], [(round(1.01 - ask, 3), 1000)])
    s = st.decide(book, p, 0, Config(**st.SURE), .07, 100, stake=10)
    assert (s.price, s.avg, s.count) == (limit, pytest.approx(ask), 10)
    assert p >= limit + fee(limit, 1)  # tidak lebih mahal daripada peluangnya
    # Semua kontrak di batas itu pun tidak melebihi modal.
    for stake in (1, 2.5, 5, 10):
        s = st.decide(book, p, 0, Config(**st.SURE), .07, 100, stake=stake)
        assert s.count * s.price + fee(s.price, s.count) <= stake
    # Modalnya lebih kecil dari satu kontrak: tetap satu kontrak.
    assert st.decide(book, p, 0, Config(**st.SURE), .07, 100, .5).count == 1
    # Cara biasa tidak mengejar harga.
    cfg = Config(min_edge=0)
    assert st.decide(book, p, 0, cfg, .07, 100, stake=0).price == ask


@pytest.mark.parametrize("ask,got", [(.945, .945), (.951, None), (.92, .92)])
def test_sure_mode_still_buys_after_a_small_move(sure, ask, got):
    """Harga bergeser saat ordernya di jalan: asli dan simulasi sama."""
    e = sure()
    buy = e.api.buy

    def moved(*order):
        e.api.book = Book([(ask, 1000)], [(round(1.01 - ask, 3), 1000)])
        return buy(*order)
    e.api.buy = moved
    late(e, 5)
    real, paper = twins(e)
    assert real == paper
    assert [r[3] for r in real] == pytest.approx([got] if got else [])


@pytest.mark.parametrize("tape,buys", [  # harga belinya sekarang 93 sen
    ([], 1), ([.93], 1), ([.921, .93], 1), ([.94, .90], 1),
    ([.92], 0), ([.92, .95, .93], 0), ([.90, .92], 0)])
def test_sure_mode_skips_a_price_that_just_jumped(sure, tape, buys):
    """Naik 1 sen atau lebih: di situ salahnya paling sering."""
    e = sure()
    e.api.tape = tape
    late(e, 5)
    assert len(e.api.orders) == buys
    assert whys(e) == (["masuk", "ronde"] if buys else ["naik", "naik"])
    e.api.tape = []
    play(e, END + 5, st.LOOK - 6)
    assert len(e.api.orders) == buys
    play(e, END + st.LOOK, 3)  # sesudahnya ditimbang lagi
    assert len(e.api.orders) == 1 and whys(e) == ["masuk", "ronde"]


@pytest.mark.parametrize("wait", range(0, 100, 10))
def test_sure_mode_looks_three_times_a_round(sure, wait):
    """Sisa 2:00, 1:30, dan 1:00; di antaranya hanya dinilai."""
    e = sure(Book([(.80, 1000)], [(.21, 1000)]))
    play(e, END - 30, 30 + wait)
    assert e.api.orders == []
    e.api.book = CLEAR
    play(e, END + wait, 6)
    assert len(e.api.orders) == (wait in (0, 30, 60))


@pytest.mark.parametrize("side,tape,skip", [
    ("yes", [.92], True), ("yes", [.925], False),
    ("no", [.05], True), ("no", [.07], False)])
def test_a_jump_is_measured_on_the_side_being_bought(sure, side, tape, skip):
    e = sure()
    e.api.tape = tape
    book = Book([(.93, 50), (.99, 50)], [(.07, 50), (.99, 50)])
    assert e.jumpy(e.api.mk("KXETH15M"), book, side, clock[0]) is skip
    assert e.api.watched == side


def test_sure_mode_does_not_buy_blind(sure):
    """Catatan transaksinya gagal atau lama diambil: menit ini tidak membeli."""
    e = sure()
    e.api.tape = KalshiError(429, "x")
    late(e, 5)
    assert e.api.orders == [] and not e.missed

    def slow(*a):
        clock[0] += 1.2
        return []
    e.api.prints = slow
    play(e, END + 61, 1)
    assert e.api.orders == []
    assert {why for _, why in e.missed.values()} == {"lolos"}


def test_small_trial_does_not_ask_for_recent_prices(make):  # noqa: F811
    e = trial(make)
    e.api.tape = KalshiError(429, "x")
    play(e)
    assert len(e.api.orders) == 1


def test_recent_prices_come_in_order(monkeypatch):
    """Kalshi mengirim yang terbaru dulu; satu order bisa memakan dua harga."""
    def one(ms, side, p):
        return {"created_time": f"2026-12-27T14:58:{ms}Z", "count_fp": "1.00",
                "yes_price_dollars": p, "taker_outcome_side": side,
                "no_price_dollars": f"{1 - float(p):.4f}"}

    def call(method, path, params=None, **kw):
        assert (method, path) == ("GET", "/markets/trades")
        assert params["ticker"] == "T" and params["min_ts"] == 1798383497
        return {"trades": [one("20.5", "yes", "0.9500"),
                           one("19.1", "no", "0.9200"),
                           one("18.25", "yes", "0.9400"),
                           one("18.25", "yes", "0.9300"),
                           one("17.4", "yes", "0.1000")]}
    k = Kalshi()
    monkeypatch.setattr(k, "_call", call)
    assert k.prints("T", "yes", 1798383497.5) == [.93, .94, .95]
    assert k.prints("T", "no", 1798383497.5) == [.08]


def test_sure_mode_buys_again_in_the_next_round(sure):
    e = sure()
    late(e)
    m = e.api.mk("KXETH15M")
    assert e.closed(m, "kripto") == "ronde"
    assert e.closed(replace(m, ticker="KXETH15M-2", close_ts=T0 + 1800),
                    "kripto") is None


def test_sure_mode_is_for_crypto_only(sure):
    e = sure(only="")
    assert e.closed(e.api.mk("KXGOLD15M"), "lain") == "kripto"
    assert e.closed(e.api.mk("KXETH15M"), "kripto") is None


def test_sure_mode_skips_bitcoin(sure):
    """Di sana untungnya tidak ada. Bot tetap menebak dan belajar darinya."""
    e = sure(only="BTC")
    late(e, 70)
    assert e.api.orders == [] and whys(e) == ["ramai"]
    assert e.db.one("SELECT COUNT(*) FROM trades") == 0
    assert e.db.one("SELECT COUNT(*) FROM samples") > 0
    e = sure(only="BTC,ETH")
    late(e, 70)
    assert [t for t, *_ in e.api.orders] == ["KXETH15M-1"]


@pytest.mark.parametrize("usd,lost,count", [
    (29, 0, 10), (29, -19, 10), (29, -24, 5), (10, 0, 10), (10, -9.4, 0)])
def test_sure_mode_never_passes_the_limit(sure, usd, lost, count):
    """Sisa batas rugi lebih kecil dari modal: belinya ikut mengecil."""
    e = sure(usd=usd)
    if lost:
        past(e, lost)
    late(e)
    assert [n for _, _, n, _ in e.api.orders] == ([count] if count else [])
    assert e.db.total("live", T0) - e.db.open_risk("live") >= -usd
    if not count:
        assert e.trial()["state"] == "habis"


@pytest.mark.parametrize("off", [
    {"trial_bet": 0}, {"mode": "paper"}, {"trial_usd": 0}])
def test_sure_mode_needs_a_stake_and_a_trial(make, off):  # noqa: F811
    e = make(**{"mode": "live", "trial_usd": 29, "trial_bet": 10, "only": "",
                **off})
    assert not e.stake and not e.cfg.min_sure and e.cfg.min_price == .05
    assert e.closed(e.api.mk("KXGOLD15M"), "lain") is None


def test_proof_restarts_when_the_mode_changes(sure, make):  # noqa: F811
    """Hasil cara membeli yang lain tidak membuktikan apa pun."""
    first = make().sim
    clock[0] = T0 + 50
    assert make().sim == first
    e = sure()
    assert (e.sim["proof"], e.sim["since"]) == (T0 + 50, first["since"])
    # Syaratnya ikut dihitung.
    assert e.sim["rule"] == (
        "2 yakin 0.95 120 tiap 30 tenang 3 0.01 tanpa BTC")
    clock[0] = T0 + 60
    assert sure().sim["proof"] == T0 + 50
    assert sure(trial_sure=st.OFTEN).sim["proof"] == T0 + 60
    clock[0] = T0 + 70
    assert make().sim["proof"] == T0 + 70


@pytest.mark.parametrize("level,least,shown", [
    (st.OFTEN, .945, "94.5%+"), (st.RARE, .955, "95.5%+")])
def test_sure_mode_can_be_looser_or_stricter(sure, level, least, shown):
    """Pilihan 2 dan 3 hanya mengubah batas yakin, yang lain tetap."""
    e = sure(trial_sure=level)
    c = e.cfg
    assert {k: getattr(c, k) for k in st.SURE} == {**st.SURE, "min_sure": least}
    late(e)
    assert len(e.api.orders) == 1
    e.publish(clock[0] + 9)
    d = json.loads(e.snap)["stats"]
    assert d["trial"]["sure"] == d["rules"]["min_sure"] == least
    e.publish(clock[0] + 10)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 10, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert f"mode yakin {shown}: $10, 2 mnt akhir" in text


@pytest.mark.parametrize("p,bought", [
    (.9449, ()), (.9451, (st.OFTEN,)), (.9499, (st.OFTEN,)),
    (.9501, (st.OFTEN, 0)), (.9549, (st.OFTEN, 0)),
    (.9551, (st.OFTEN, 0, st.RARE)), (.98, (st.OFTEN, 0, st.RARE))])
def test_each_level_buys_from_its_own_line(p, bought):
    """Harganya 93 sen, jadi yang menentukan hanya keyakinan bot."""
    book = Book([(.93, 1000)], [(.08, 1000)])
    for level in (st.OFTEN, 0, st.RARE):
        c = st.sure(Config(trial_bet=10., trial_sure=level))
        s = st.decide(book, p, 0, c, .07, 100, 10.)
        assert bool(s) == (level in bought)
        assert not s or (s.side, s.count) == ("yes", 10)


# --- mode yakin: uang asli menunggu simulasinya ---
WIN, LOSS = .05, -.95  # laba per kontrak di mode yakin


@pytest.mark.parametrize("sims,state,why", [
    ([], "tunggu", "menunggu simulasi 0/30"),
    ([WIN] * 29, "tunggu", "menunggu simulasi 29/30"),
    ([LOSS] + [WIN] * 29, "aktif", "aktif"),
    ([LOSS, *[WIN] * 28, LOSS], "jeda", "jeda: 30 simulasi terakhir rugi"),
    ([LOSS] * 5 + [WIN] * 30, "aktif", "aktif")])  # yang lama tidak dihitung
def test_sure_mode_can_wait_for_its_simulation(sure, sims, state, why):
    e = sure(trial_now=0)
    e.returns["KXSOL15M"] = [(i, v + i % 2 * .001) for i, v in enumerate(sims)]
    e.judge()
    assert e.ready == (state, why)
    assert abs(e.proof["kripto"][2]) < 2  # menang terus pun belum bukti
    late(e)
    assert len(e.api.orders) == (state == "aktif")
    assert [n for _, _, n, *_ in twins(e)[1]] == [10]  # simulasi jalan terus
    e.publish(clock[0] + 9)
    e.publish(clock[0] + 10)
    assert json.loads(e.snap)["stats"]["trial"]["why"] == why
    text = ui.render(e.cfg, e.db, clock[0] + 10)
    assert f"m{why}\x1b" in text and "mode yakin 95%+: $10" in text


def test_sure_mode_pauses_and_resumes_by_itself(sure):
    """Salah kedua dalam 30 pembelian menghentikan uang asli, bukan simulasi."""
    e = sure(trial_now=0)
    e.returns["KXSOL15M"] = [(i, LOSS if i == 9 else WIN) for i in range(30)]
    e.judge()
    late(e)
    assert len(e.api.orders) == 1 and e.ready[0] == "aktif"
    e.api.result, e.api.status = "no", "finalized"
    play(e, T0 + 910, 3)
    assert e.db.total("live") < -9 and e.ready[0] == "jeda"
    e.api.result, e.api.status, mk = "", "active", e.api.mk
    e.api.mk = lambda s: replace(mk(s), ticker=f"{s}-2", open_ts=T0 + 900,
                                 close_ts=T0 + 1800)
    play(e, END + 870, 50)
    assert len(e.api.orders) == 1  # ronde berikutnya: hanya simulasi
    assert len(e.db.q("SELECT * FROM signals")) == 2
    e.returns["KXSOL15M"] += [(T0 + 900 * i, WIN) for i in range(2, 31)]
    e.judge()
    assert e.ready[0] == "aktif"


# --- modal tumbuh ---
@pytest.fixture
def growing(sure):
    """Mode yakin dengan modal 20% dari sisa batas rugi."""
    def f(usd=20.0, **kw):
        return sure(usd=usd, **{"trial_bet": usd * st.GROW, "trial_grow": 1,
                                **kw})
    return f


@pytest.mark.parametrize("done,bet,count", [
    ([], 4, 4), ([10], 6, 6), ([10, -9.5], 4.1, 4), ([-10], 2, 2),
    ([-16], .8, 1),             # kurang dari satu kontrak: tetap satu
    ([500], 30, 31),            # paling tinggi sebesar batas rugi harian
    ([-19.5], .1, 0),           # sisanya tidak cukup untuk satu kontrak
    ([-20.01], 0, 0)])
def test_stake_follows_the_results(growing, done, bet, count):
    e = growing()
    for i, pnl in enumerate(done):
        past(e, pnl, T0 + 1 + i)
    assert e.bet() == pytest.approx(bet)
    late(e)
    assert [n for _, _, n, _ in e.api.orders] == ([count] if count else [])
    # Berapa pun untungnya, yang bisa hilang tetap batas rugi awal.
    assert e.db.total("live", T0) - e.db.open_risk("live") >= -20.01
    assert e.trial()["state"] == ("aktif" if count else "habis")


def test_growing_stake_counts_an_open_position_as_lost(growing):
    e = growing()
    past(e, None, count=5, price=1.0)
    assert e.bet() == pytest.approx(st.GROW * 15)


def test_growing_stake_ignores_results_before_the_trial(growing):
    e = growing()
    past(e, 50, T0 - 5)
    assert e.bet() == pytest.approx(4)


def test_simulation_grows_with_the_real_stake(growing):
    e = growing()
    past(e, 20)
    late(e)
    real, paper = twins(e)
    assert real[-1] == paper[-1] and real[-1][2] == 8


def test_simulation_grows_even_if_the_order_is_refused(growing):
    e = growing()
    past(e, 20)
    e.api.mode = "reject"
    late(e)
    assert [p[2] for p in twins(e)[1]] == [8]


@pytest.mark.parametrize("off", [
    {"trial_bet": 0}, {"trial_usd": 0}, {"mode": "paper"}])
def test_growing_stake_needs_the_sure_mode(growing, off):
    """Pengaturan yang tertinggal tidak mengubah cara lain."""
    e = growing(**({"usd": 0} if "trial_usd" in off else
                   {k: v for k, v in off.items() if k != "mode"}))
    if "mode" in off:
        e.stake = None
    assert not e.bet()


def test_fixed_stake_does_not_grow(sure):
    e = sure()
    past(e, 50)
    assert e.bet() == 10 and not e.trial()["grow"]


@pytest.mark.parametrize("pnl,bet,left", [
    (0, "$4,", "$20.00"), (6, "$5.20,", "$26.00"), (101, "$24.20,", "$121.00"),
    (-20, "$0,", "$0.00")])
def test_dashboards_show_the_growing_stake(growing, pnl, bet, left):
    e = growing()
    if pnl:
        past(e, pnl)
    e.publish(clock[0])
    e.publish(clock[0] + 1)
    d = json.loads(e.snap)["stats"]["trial"]
    assert d["grow"] == st.GROW and d["left"] == pytest.approx(20 + pnl)
    assert d["bet"] == pytest.approx(st.GROW * (20 + pnl))
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 1, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert f"mode yakin 95%+: {bet} 2 mnt akhir" in text
        assert "modal tumbuh: 20% dari sisa batas rugi" in text
        assert f"sisa batas rugi {left} (awal $20.00)" in text


def test_dashboards_show_the_sure_mode(sure):
    e = sure()
    late(e)
    e.publish(clock[0] + 9)
    d = json.loads(e.snap)["stats"]
    assert (d["trial"]["bet"], d["trial"]["sure"]) == (10, .95)
    assert d["trial"]["late"] == d["rules"]["max_left"] == st.SURE["max_left"]
    assert (d["rules"]["min_sure"], d["rules"]["min_price"]) == (.95, .9)
    e.publish(clock[0] + 10)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 10, cols)
        assert {ui.width(x) for x in text.split("\n")} == {w}
        assert "mode yakin 95%+: $10, 2 mnt akhir" in text


# --- perintah ---
class Akun:
    """Akun Kalshi tiruan untuk `kbot asli`."""
    key, key_error = object(), "API key Kalshi belum diisi"

    def __init__(self):
        self.orders, self.scopes, self.cash = [], {"read", "write"}, 30.28
        self.fail, self.top = None, Book([(.25, 9)], [(.76, 9)])
        self.record, self.rounds = (0.0, 0.0, 0.0), 0

    def key_info(self):
        return "hp", self.scopes

    def markets(self, series, *a):
        now, self.rounds = asli.time.time(), self.rounds + 1
        n = span(series)
        return [Market(f"{series}-{i}", "E", now + n * (i - self.rounds) - 60,
                       now + n * (i - self.rounds) + n - 60, 1.0, "active", "",
                       2) for i in range(5)], ""

    def balance(self, shard):
        assert shard == 2
        return self.cash

    def books(self, tickers):
        return {t: self.top for t in tickers}

    def buy(self, ticker, side, count, price, cid, shard):
        self.orders.append((ticker, side, count, price, shard))
        if self.fail:
            raise self.fail
        self.last = ticker, side, cid
        return 0.0, 0.0, 0.0

    def outcome(self, *order):
        assert order == self.last
        return self.record


@pytest.fixture
def hp(tmp_path, monkeypatch):
    """Jalankan `kbot asli` dengan jawaban yang diketik pengguna."""
    env, api, done = tmp_path / ".env", Akun(), []
    env.write_text("# milik saya\nMODE=paper\nKEY_ID=k\nKEY_PATH=p\n"
                   f"DATA_DIR={tmp_path}\nONLY=BTC\n")
    monkeypatch.setattr(asli, "Kalshi", lambda *a: api)
    monkeypatch.setattr(asli, "restart", lambda: done.append(env.read_text()))
    monkeypatch.setattr("kbot.kunci.time.sleep", lambda s: None)

    def run(*typed, **how):
        answers = iter(typed)

        def answer(prompt=""):
            print(prompt)
            return next(answers)
        monkeypatch.setattr("builtins.input", answer)
        asli.main(config.load(env), env, **how)
    return SimpleNamespace(run=run, env=env, api=api, restarts=done,
                           dir=tmp_path)


def test_command_starts_the_trial(hp, capsys):
    hp.run("", " Setuju ")
    c = config.load(hp.env)
    assert (c.mode, c.trial_usd, c.only) == ("live", 5.0, "BTC")
    assert abs(c.trial_from - asli.time.time()) < 5
    assert "# milik saya" in hp.env.read_text() and len(hp.restarts) == 1
    # Order ujinya di sisi termahal seharga 1 sen: tidak mungkin terisi.
    # Di pasar yang buka saat itu, walau ronde berganti selama menjawab.
    assert hp.api.orders == [("KXBTC15M-2", "no", 1, 0.01, 2)]
    text = capsys.readouterr().out
    assert "menunggu simulasi 0/100" in text and "kbot simulasi" in text
    assert "tidak ada yang dibeli" in text and "sudah menyala" not in text
    assert max(map(len, text.split("\n"))) <= 44
    hp.api.record = None
    hp.run("7,5", "SETUJU")
    assert config.load(hp.env).trial_usd == 7.5
    text = capsys.readouterr().out
    assert "sudah menyala" in text and "belum terbaca" in text
    assert hp.env.read_text().count("TRIAL_USD") == 1


def test_command_can_start_without_waiting(hp, capsys):
    hp.run("10", "SETUJU")
    text = capsys.readouterr().out
    assert "kbot asli langsung" in text and not config.load(hp.env).trial_now
    hp.api.rounds = 0
    hp.run("", "SETUJU", now=True)  # Enter = batas rugi yang sekarang
    c = config.load(hp.env)
    assert (c.mode, c.trial_usd, c.trial_now) == ("live", 10, 1)
    text = capsys.readouterr().out
    assert "tanpa menunggu simulasi" in text and "(Enter = 10)" in text
    assert "Bot membeli mulai sekarang" in text and "Setelah itu" not in text
    assert max(map(len, text.split("\n"))) <= 44
    hp.api.rounds = 0
    hp.run("", "SETUJU")  # tanpa `langsung`: menunggu lagi
    assert config.load(hp.env).trial_now == 0
    hp.api.rounds = 0
    hp.run("", "SETUJU", now=True)
    asli.stop(config.load(hp.env), hp.env)
    c = config.load(hp.env)
    assert (c.mode, c.trial_usd, c.trial_now) == ("paper", 0, 0)


def test_command_starts_the_sure_mode(hp, capsys):
    hp.run("", "2", "2", "", "29", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.mode, c.trial_usd, c.trial_bet, c.trial_now, c.trial_sure) == (
        "live", 29, 10, 1, .95)
    assert c.trial_grow == 0
    text = capsys.readouterr().out
    assert "✓ Uji uang asli menyala, batas rugi $29.00\n" in text
    assert "Modal per ronde $10.00.\n  Bot membeli di akhir" in text
    assert "simulasi dulu" not in text
    assert "Modal per ronde dalam dolar, 1-10\n(Enter = 10)" in text
    assert "Batas rugi total dalam dolar, 10-30\n(Enter = 10)" in text
    assert "3 kali salah, lalu berhenti" in text
    assert "Simulasi kripto" not in text and "Mulai LANGSUNG" not in text
    assert "3 kali sehari, 100 : 2\n" in text and "17 : 3 (1)" in text
    assert "hanya di 2 menit terakhir ronde" in text
    assert "per ronde, selain BTC" in text
    assert max(map(len, text.split("\n"))) <= 44
    hp.api.rounds = 0
    # Pilihan yang tidak ada, dan batas rugi di bawah modal, ditanya lagi.
    hp.run("4", "2", "", "2", "2,5", "2", "5", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.trial_usd, c.trial_bet, c.trial_sure) == (5, 2.5, st.OFTEN)
    assert c.trial_now == 0
    text = capsys.readouterr().out
    assert "Isi 1, 2 atau 3: " in text and "1 atau 2: " not in text
    assert "Isi angka 2.5 sampai 30" in text and "3 kali salah" in text
    for back in ({"now": True}, {}):  # kembali ke 1 kontrak
        hp.api.rounds = 0
        hp.run("", "SETUJU", **back)
        c = config.load(hp.env)
        assert c.trial_bet == c.trial_sure == 0
        hp.api.rounds = 0
        hp.run("1", "2", "2", "", "", "SETUJU", sure=True)
        c = config.load(hp.env)
        assert (c.trial_bet, c.trial_sure) == (10, .95)
    asli.stop(config.load(hp.env), hp.env)
    c = config.load(hp.env)
    assert c.trial_bet == c.trial_sure == 0


@pytest.mark.parametrize("usd,bet,times", [
    (14, 10, 2), (29, 10, 3), (26, 10, 3), (10, 10, 1), (5, 2.5, 3), (7, 7, 1)])
def test_promised_number_of_losses_is_real(sure, usd, bet, times):
    """Kalimat "sekitar 2 kali salah, lalu berhenti" dicoba di bot yang kalah."""
    assert asli.wrongs(usd, bet, .95) == times
    e = sure(Book([(.95, 1000)], [(.06, 1000)]), usd=usd, trial_bet=bet)
    mk = e.api.mk
    for r in range(times + 1):
        start = T0 + 900 * r
        e.api.result, e.api.status = "", "active"
        e.api.mk = lambda s: replace(mk(s), ticker=f"{s}-{r}", open_ts=start,
                                     close_ts=start + 900)
        play(e, start + 750, 40)
        e.api.result, e.api.status = "no", "finalized"
        play(e, start + 910, 3)
    assert len(e.api.orders) == times
    assert e.trial()["state"] == "habis" and -usd <= e.db.total("live") < -.8 * usd


def test_sure_mode_gives_up_after_three_wrong_choices(hp, capsys):
    before = hp.env.read_text()
    with pytest.raises(SystemExit, match="Dibatalkan"):
        hp.run("4", "ya", "0", sure=True)
    assert hp.env.read_text() == before and hp.api.orders == []


@pytest.mark.parametrize("typed,level", [("1", .95), ("2", .945), ("3", .955)])
def test_command_sets_the_chosen_level(hp, capsys, typed, level):
    hp.run(typed, "2", "2", "", "29", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.trial_sure, c.trial_bet, c.trial_now) == (level, 10, 1)
    assert st.sure(c).min_sure == level
    text = capsys.readouterr().out
    assert max(map(len, text.split("\n"))) <= 44 and "{" not in text
    # 30 simulasi terkumpul jauh lebih lama kalau belinya jarang.
    assert f"\n    {'3' if typed == '3' else '1-2'} minggu, dan jeda" in text


def test_sure_mode_simulates_first_by_default(hp, capsys):
    """Enter di semua pertanyaan = uang asli menunggu simulasinya."""
    hp.run("", "", "", "", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.mode, c.trial_now) == ("live", 0) and c.trial_bet
    assert st.trial_gate([], c) == ("tunggu", "menunggu simulasi 0/30")
    text = capsys.readouterr().out
    assert "✓ Uji uang asli siap, batas rugi $20.00\n" in text
    assert "1 = otomatis: selama 30 pembelian" in text
    assert "Sekarang simulasi dulu" in text and "Mulai LANGSUNG" not in text
    assert max(map(len, text.split("\n"))) <= 44
    hp.api.rounds = 0
    hp.run("", "2", "", "", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert c.trial_now == 1 and st.trial_gate([], c)[0] == "aktif"
    hp.api.rounds = 0
    hp.run("", "SETUJU")  # cara 1 kontrak menunggu jauh lebih banyak
    assert st.trial_gate([], config.load(hp.env))[1].endswith("0/100")


def test_command_starts_a_growing_stake(hp, capsys):
    hp.run("", "", "", "", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.trial_usd, c.trial_bet, c.trial_grow, c.trial_sure) == (
        20, 4, 1, .95)
    text = capsys.readouterr().out
    assert "1 = tumbuh: 20% dari sisa batas rugi" in text
    assert "Batas rugi total dalam dolar, 5-30\n(Enter = 20)" in text
    assert "Modal per ronde dalam dolar" not in text  # tidak ditanyakan
    assert "Modal mulai $4.00 per ronde" in text
    assert "paling tinggi $30" in text and "lalu berhenti" not in text
    assert "Rugi paling banyak $20.00." in text
    assert max(map(len, text.split("\n"))) <= 44
    hp.api.rounds = 0
    # $4: modalnya di bawah $1
    hp.run("2", "", "1", "4", "25", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.trial_usd, c.trial_bet, c.trial_sure) == (25, 5, st.OFTEN)
    assert "Isi angka 5 sampai 30" in capsys.readouterr().out
    hp.api.rounds = 0
    hp.run("", "", "2", "5", "", "SETUJU", sure=True)  # kembali: modal tetap
    c = config.load(hp.env)
    assert (c.trial_usd, c.trial_bet, c.trial_grow) == (25, 5, 0)
    for back in (lambda: hp.run("", "SETUJU", now=True),
                 lambda: asli.stop(config.load(hp.env), hp.env)):
        hp.api.rounds = 0
        hp.run("", "", "", "", "SETUJU", sure=True)
        assert config.load(hp.env).trial_grow == 1
        hp.api.rounds = 0
        back()
        assert config.load(hp.env).trial_grow == 0


@pytest.mark.parametrize("cash,asked", [(4.9, False), (5.1, True)])
def test_growing_stake_needs_five_dollars(hp, capsys, cash, asked):
    hp.api.cash = cash
    hp.run("", "", *["2"] * asked, "", "", "SETUJU", sure=True)
    assert ("tumbuh" in capsys.readouterr().out) is asked
    assert not config.load(hp.env).trial_grow


def test_sure_mode_fits_a_small_balance(hp, capsys):
    hp.api.cash = 7.8
    hp.run("", "", "2", "", "", "SETUJU", sure=True)
    c = config.load(hp.env)
    assert (c.trial_usd, c.trial_bet) == (7, 7)
    assert "1 kali salah, lalu berhenti" in capsys.readouterr().out


@pytest.mark.parametrize("typed,call", [
    ("asli", ("main", False, False)), ("asli langsung", ("main", True, False)),
    ("asli yakin", ("main", False, True)), ("simulasi", ("stop",)),
    ("asli lngsung", None), ("simulasi langsung", None),
    ("asli langsung yakin", None)])
def test_command_words(monkeypatch, typed, call):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    monkeypatch.setattr(asli, "main", lambda c, now, sure: seen.append(
        ("main", now, sure)))
    monkeypatch.setattr(asli, "stop", lambda c: seen.append(("stop",)))
    if call:
        cli.main()
        assert seen == [call]
    else:
        with pytest.raises(SystemExit, match="tidak mengenal"):
            cli.main()
        assert not seen


def test_command_shows_the_simulation_so_far(hp, capsys):
    db = Store(hp.dir / "kbot.db")
    db.put("series", [{"ticker": "KXBTC15M", "avg60": True},
                      {"ticker": "KXGOLD15M", "avg60": False}])
    for i, v in enumerate(GOOD):
        for s in ("KXBTC15M", "KXGOLD15M"):
            db.q("INSERT INTO markets(ticker,close_ts,result) VALUES(?,?,'yes')",
                 f"{s}-{i}", i)
            db.q("INSERT INTO signals VALUES(?,?,'yes',.5,.5,?)", f"{s}-{i}",
                 i, v if s == "KXBTC15M" else -1)
    hp.run("5", "SETUJU")
    text = capsys.readouterr().out
    assert "100 transaksi selesai" in text and "+5.00 sen" in text
    assert "Bot membeli mulai sekarang" in text


@pytest.mark.parametrize("typed", [
    ("", ""), ("", "ya"), ("0", "99", "abc"), ("5", "tidak")])
def test_nothing_changes_without_consent(hp, typed):
    before = hp.env.read_text()
    with pytest.raises(SystemExit, match="Dibatalkan"):
        hp.run(*typed)
    assert hp.env.read_text() == before and not hp.api.orders + hp.restarts


@pytest.mark.parametrize("change,text", [
    ({"scopes": {"read"}}, "hanya boleh membaca"), ({"cash": 0.4}, "Pindahkan"),
    ({"key": None}, "kbot kunci"), ({"markets": lambda *a: ([], "")}, "tidak buka"),
    ({"fail": KalshiError(403, '{"error":{"code":"Not_in_your_region"}}')},
     "lokasi atau akun tidak diizinkan: Not in your region"),
    ({"fail": requests.ConnectionError("putus")}, "tidak menjawab")])
def test_problems_are_explained_and_change_nothing(hp, change, text):
    before = hp.env.read_text()
    vars(hp.api).update(change)
    with pytest.raises(SystemExit, match=text):
        hp.run("", "SETUJU")
    assert hp.env.read_text() == before and not hp.restarts


def test_back_to_simulation(hp, capsys):
    hp.run("", "SETUJU")
    asli.stop(config.load(hp.env), hp.env)
    c = config.load(hp.env)
    assert (c.mode, c.trial_usd) == ("paper", 0) and len(hp.restarts) == 2
    assert max(map(len, capsys.readouterr().out.split("\n"))) <= 44


def test_permissions_and_settings(tmp_path):
    assert can_buy(set()) and can_buy({"read", "write::trade"})
    assert not can_buy({"read"}) and not can_buy({"read", "write::transfer"})
    env = tmp_path / "baru.env"
    settings(env, A=1)
    settings(env, B="x", A=2)
    assert env.read_text() == "B=x\nA=2\n" and env.stat().st_mode & 0o77 == 0
