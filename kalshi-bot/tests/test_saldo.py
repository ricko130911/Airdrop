"""Saldo asli: `kbot saldo`, dasbor terminal, dan website (hanya bila diminta)."""
import json
from types import SimpleNamespace

import pytest
import requests

from kbot import __main__ as cli, config, saldo, ui
from kbot.kalshi import Kalshi, KalshiError
from kbot.store import Store
from test_bot import clock, make, play  # noqa: F401

EACH = {0: 69.96, 2: 29.28}


def engine(make, each=EACH, **kw):  # noqa: F811
    e = make(**kw)
    e.api.key, e.api.wallet = object(), lambda: (99.24, each)
    play(e, n=3)
    e.do_wallet()
    e.publish(clock[0] + 5)
    return e


def test_wallet_is_read_from_one_answer(monkeypatch):
    api, asked = Kalshi(), []
    answer = {"balance_dollars": "99.2400", "balance_breakdown": [
        {"exchange_index": 0, "balance": "69.9600"},
        {"exchange_index": 2, "balance": "29.2800"}]}
    monkeypatch.setattr(api, "_call", lambda *a, **kw: asked.append((a, kw))
                        or answer)
    assert api.wallet() == (99.24, EACH)
    assert asked == [(("GET", "/portfolio/balance"), {"auth": True})]
    del answer["balance_breakdown"]  # kunci yang dibatasi ke satu subakun
    assert api.wallet() == (99.24, {})


@pytest.mark.parametrize("mode", ["paper", "live"])
def test_owner_sees_the_real_balance_but_visitors_do_not(make, mode):  # noqa: F811
    e = engine(make, mode=mode)
    for cols, w in ((44, 44), (120, 87)):
        text = ui.render(e.cfg, e.db, clock[0] + 6, cols)
        assert "SALDO ASLI $99.24" in text and "dipakai bot: $29.28" in text
        assert {ui.width(x) for x in text.split("\n")} == {w}
    assert "wallet" not in json.loads(e.snap)
    assert "99.24" not in e.snap and "29.28" not in e.snap


def test_website_shows_the_balance_only_on_request(make):  # noqa: F811
    shown = json.loads(engine(make, web_saldo=1).snap)["wallet"]
    assert (shown["total"], shown["here"]) == (99.24, 29.28)
    e = make(web_saldo=1)  # belum sempat terbaca, atau tanpa API key
    e.api.key = None
    e.do_wallet()
    e.publish(clock[0])
    assert json.loads(e.snap)["wallet"] is None


def test_terminal_never_shows_an_old_or_partial_balance(make):  # noqa: F811
    e = engine(make, each={})
    text = ui.render(e.cfg, e.db, clock[0] + 6)
    assert "SALDO ASLI $99.24" in text and "dipakai bot" not in text
    e.publish(clock[0] + 200)
    assert "SALDO ASLI" not in ui.render(e.cfg, e.db, clock[0] + 201)
    e.api.key = None  # tanpa API key tak ada yang ditanyakan
    e.api.wallet, e.wallet = None, None
    e.do_wallet()
    e.publish(clock[0] + 210)
    assert "SALDO ASLI" not in ui.render(e.cfg, e.db, clock[0] + 211)


def test_crypto_balance_survives_the_change_of_round(make):  # noqa: F811
    e = engine(make)
    e.markets.clear()
    e.do_wallet()
    assert e.owned()["here"] == 29.28
    new = make()  # baru menyala: saldonya terbaca sebelum pasarnya ditemukan
    new.api.key, new.api.wallet = object(), lambda: (99.24, EACH)
    new.do_wallet()
    assert new.owned()["here"] is None
    play(new, n=2)
    assert new.owned()["here"] == 29.28


@pytest.fixture
def hp(tmp_path, monkeypatch):
    env, done = tmp_path / ".env", []
    env.write_text(f"# milik saya\nKEY_ID=k\nKEY_PATH=p\nDATA_DIR={tmp_path}\n")
    api = SimpleNamespace(
        key=object(), key_error="API key Kalshi belum diisi",
        wallet=lambda: (99.24, EACH),
        markets=lambda s: ([SimpleNamespace(exchange_index=2)], ""))
    monkeypatch.setattr(saldo, "Kalshi", lambda *a: api)
    monkeypatch.setattr(saldo, "restart", lambda: done.append(env.read_text()))
    monkeypatch.setattr("kbot.kunci.time.sleep", lambda s: None)
    return SimpleNamespace(
        env=env, api=api, restarts=done, dir=tmp_path,
        run=lambda word="": saldo.main(config.load(env), word, env))


def test_command_prints_the_balance(hp, capsys):
    before = hp.env.read_text()
    hp.run()
    text = capsys.readouterr().out
    assert "Saldo asli di Kalshi: $99.24" in text
    assert "dipakai bot: $29.28" in text and "lain: $69.96" in text
    assert "berjalan" not in text and "kbot saldo web" in text
    assert hp.env.read_text() == before and not hp.restarts
    Store(hp.dir / "kbot.db").q(
        "INSERT INTO trades VALUES('a','b',1,'live','yes',1,.8,.0112,.8,"
        "'filled',NULL)")
    hp.api.markets = lambda s: ([], "")
    hp.run()
    text += capsys.readouterr().out
    assert "posisi berjalan: $0.81" in text and text.count("bursa lain") == 1
    assert max(map(len, text.split("\n"))) <= 44


def test_command_opens_and_closes_the_balance_on_the_website(hp, capsys):
    hp.run("web")
    assert config.load(hp.env).web_saldo == 1 and len(hp.restarts) == 1
    text = capsys.readouterr().out
    assert "$99.24" in text and "Siapa pun" in text
    hp.run()
    assert "Tutup di website: kbot saldo tutup" in capsys.readouterr().out
    # Menutup harus bisa walau Kalshi sedang tidak menjawab.
    hp.api.wallet = None
    hp.run("tutup")
    assert config.load(hp.env).web_saldo == 0 and len(hp.restarts) == 2
    assert "# milik saya" in hp.env.read_text()
    text += capsys.readouterr().out
    assert "tidak tampil" in text and max(map(len, text.split("\n"))) <= 44


def down():
    raise requests.ConnectionError("putus")


def refused():
    raise KalshiError(401, "{}")


@pytest.mark.parametrize("change,text", [
    ({"key": None}, "kbot kunci"), ({"wallet": down}, "tidak terjangkau"),
    ({"wallet": refused}, "401")])
def test_problems_are_explained_and_change_nothing(hp, change, text):
    before = hp.env.read_text()
    vars(hp.api).update(change)
    with pytest.raises(SystemExit, match=text):
        hp.run("web")
    assert hp.env.read_text() == before and not hp.restarts


@pytest.mark.parametrize("typed,call", [
    ("saldo", ()), ("saldo web", ("web",)), ("saldo tutup", ("tutup",)),
    ("saldo semua", None), ("saldo web tutup", None)])
def test_command_words(monkeypatch, typed, call):
    seen = []
    monkeypatch.setattr("sys.argv", ["kbot", *typed.split()])
    monkeypatch.setattr(saldo, "main", lambda c, *more: seen.append(more))
    if call is None:
        with pytest.raises(SystemExit, match="tidak mengenal"):
            cli.main()
    else:
        cli.main()
    assert seen == ([] if call is None else [call])
