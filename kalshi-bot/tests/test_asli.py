"""Uji uang asli kecil: `kbot asli`, batas ruginya, dan tampilannya."""
import json
from types import SimpleNamespace

import pytest
import requests

from kbot import __main__ as cli, asli, config, strategy as st, ui
from kbot.config import Config
from kbot.kalshi import Book, Kalshi, KalshiError, Market, fee
from kbot.kunci import can_buy, settings
from kbot.store import Store
from test_bot import T0, clock, live_trades, make, play, prove  # noqa: F401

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
    assert e.permit(btc) == (True, "aktif") and not e.permit(gold)[0]
    e = make(mode="live", key_id="k", key_path="p")
    assert e.permit(btc) == e.gates["KXBTC15M"] and e.trial() is None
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
        e.maybe_trade(e.api.mk("KXGOLD15M"), e.api.book, .6, 0, T0 + 100, .07)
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
    s = st.decide(book, .70, 0, Config(max_spread=.1), .07, 1e4, one=True)
    assert (s.side, s.count, s.price) == ("yes", 1, .45)


# --- nasib order di Kalshi ---
def test_order_is_found_by_its_own_id(monkeypatch):
    """Order pengguna sendiri di pasar yang sama tidak boleh tertukar."""
    def part(oid, n, no, cost):
        return {"order_id": oid, "count_fp": n, "fee_cost": cost,
                "yes_price_dollars": f"{1 - no:.4f}",
                "no_price_dollars": f"{no:.4f}"}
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
            {"order_id": "B", "client_order_id": "x", "fill_count_fp": "1.00"},
            {"order_id": "C", "client_order_id": "z", "fill_count_fp": "0.00"}]}
    k = Kalshi()
    monkeypatch.setattr(k, "_call", call)
    assert k.outcome("T", "no", "x") == pytest.approx((1, .27, .0138))
    assert k.outcome("T", "yes", "x") == pytest.approx((1, .73, .0138))
    assert k.outcome("T", "no", "z") == (0, 0, 0)
    assert k.outcome("T", "no", "y") is None
    fills.pop()  # catatannya menyusul: jangan pakai angka setengah jadi
    with pytest.raises(KalshiError, match="belum lengkap"):
        k.outcome("T", "no", "x")


@pytest.mark.parametrize("status,body,refused,text", [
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

    def markets(self, *a):
        now, self.rounds = asli.time.time(), self.rounds + 1
        return [Market(f"KXBTC15M-{i}", "E", now + 900 * (i - self.rounds) - 60,
                       now + 900 * (i - self.rounds) + 840, 1.0, "active", "",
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


@pytest.mark.parametrize("typed,call", [
    ("asli", ("main", False)), ("asli langsung", ("main", True)),
    ("simulasi", ("stop",)), ("asli lngsung", None), ("simulasi langsung", None)])
def test_command_words(monkeypatch, typed, call):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    monkeypatch.setattr(asli, "main", lambda c, now: seen.append(("main", now)))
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
