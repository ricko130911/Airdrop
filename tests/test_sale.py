"""Jual cepat (BOT_JUAL_UNTUNG) dan "beli murah" (BOT_BELI_MURAH): lembar yang dibeli Mode Rutin dijual lagi begitu untung
bersihnya cukup, tanpa menunggu ronde selesai."""
import time
from dataclasses import replace

import pytest

from btc5m_bot import engine as E
from btc5m_bot import routine as R
from btc5m_bot.autotrade import AutoTradeError, net_proceeds, parse_order, sale_value
from btc5m_bot.edge import EdgeSettings, assess_cheap, assess_entries, precheck_routine, sell_net
from btc5m_bot.ledger import SELLING, Ledger
from btc5m_bot.orderlog import analyze, format_analysis
from btc5m_bot.routine import brakes, format_routine, routine_report, sale_goal, tally
from btc5m_bot.simlog import sim_report
from btc5m_bot.status import format_status
from btc5m_bot.web import sim_brief
from test_autotrade import make_trader as new_trader
from test_routine import STRONG, _bets, _fill, _finish, _look, _peer, _strong, _strong_engine

ROUND = 1796190300
SELL = replace(STRONG, routine_sell=0.10, routine_cheap=True, routine_stake=1.0)
KUAT, MURAH = "edge-rutin-kuat85-jual10", "edge-rutin-murah50-jual10"


# ---------------------------------------------------------------------- aturan
def test_selling_fee_matches_a_real_sale():
    assert 11.13 * sell_net(0.56) == pytest.approx(6.1349, abs=1e-4)      # penjualan asli di app: 11,13 lembar di 56 sen
    assert sell_net(0.90) == pytest.approx(0.898) and sell_net(0.5, 0) == 0.5


def test_cheap_rule_buys_the_leading_side_that_is_still_cheap():
    s = SELL.for_duration(300)

    def view(p=0.60, left=90.0, z=1.0):
        return replace(_strong(p=p, left=left, wild=0.55), momentum_z=z)

    ok = assess_cheap(view(), 0.36, s, 200)
    assert ok.ok and "murah: harga app 36%, peluang 60.0%" in ok.reason and 0.38 < ok.limit_price < 0.39
    for change, ask, why in ((dict(), 0.52, "selisih"), (dict(p=0.75), 0.52, "bukan harga murah"),
                             (dict(p=0.80), 0.40, "tidak wajar"), (dict(p=0.55), 0.46, "selisih"),
                             (dict(left=25.0), 0.36, "jendela"), (dict(p=0.30), 0.09, ""), (dict(z=-2.5), 0.36, "")):
        got = assess_cheap(view(**change), ask, s, 200)
        assert not got.ok and why in got.reason, (change, got.reason)


def test_both_entries_share_one_scan():
    s = SELL.for_duration(300)
    strong, weak = _strong(p=0.90, wild=0.86), replace(_strong(p=0.60, wild=0.50), momentum_z=1.0)
    assert assess_entries(strong, 0.80, None, s, 200)[0] is False and assess_entries(strong, 0.80, None, s, 200)[1].ok
    cheap, verdict = assess_entries(weak, 0.36, None, s, 200)
    assert cheap and verdict.ok
    only = replace(s, routine_cheap=False)
    assert assess_entries(weak, 0.36, None, only, 200)[0] is False and not assess_entries(weak, 0.36, None, only, 200)[1].ok
    # yang peluangnya di bawah batas "kuat" biasanya tidak dibaca harganya; dengan beli murah selalu dibaca
    assert precheck_routine(weak, only) and precheck_routine(weak, s) is None


def test_strong_rule_skips_prices_that_cannot_be_sold_at_the_goal():
    view = _strong(p=0.985, wild=0.97)
    ok, dear = (assess_entries(view, ask, None, SELL, 200)[1] for ask in (0.88, 0.91))
    assert ok.ok and not dear.ok and "terlalu mahal" in dear.reason
    assert assess_entries(view, 0.91, None, STRONG, 200)[1].ok              # tanpa jual cepat tetap dibeli


def test_env_and_names(monkeypatch):
    for k in ("BOT_JUAL_UNTUNG", "BOT_BELI_MURAH", "BOT_RUTIN_ATURAN"):
        monkeypatch.delenv(k, raising=False)
    s = EdgeSettings.from_env()
    assert (s.routine_sell, s.routine_cheap, s.cheap) == (0.0, False, False) and s.sell_text == ""
    monkeypatch.setenv("BOT_JUAL_UNTUNG", "10")
    monkeypatch.setenv("BOT_BELI_MURAH", "ya")
    monkeypatch.setenv("BOT_RUTIN_PELUANG", "88")
    s = EdgeSettings.from_env()
    assert (s.routine_sell, s.cheap) == (0.10, True)
    assert [R.rule_source(s, c) for c in R.kinds(s)] == ["edge-rutin-kuat88-jual10", MURAH]
    assert "10–50¢" in s.rule_text and "Dijual begitu untung ≥ 10% bersih" in s.rule_text
    monkeypatch.setenv("BOT_RUTIN_ATURAN", "celah")                          # beli murah hanya bersama aturan "kuat"
    assert EdgeSettings.from_env().cheap is False
    assert [sale_goal({"sumber": x}) for x in ("edge-rutin-kuat88-jual10", "simulasi-edge-rutin-murah50-jual12.5",
                                               "edge-rutin-kuat88", None)] == [0.10, 0.125, 0.0, 0.0]


# ---------------------------------------------------------------------- buku taruhan
def test_ledger_records_a_sale_and_survives_a_restart(tmp_path):
    led = Ledger(str(tmp_path))
    a, b, c = (led.add_bet(ROUND, "NAIK", 1.0, 2.7777, now=ROUND + 200, source=MURAH, order_id=str(i)) for i in range(3))
    assert led.mark_sale(a["id"], SELLING) and led.mark_sale(b["id"], "j-1")
    assert not led.mark_sale(99, "x")
    led = Ledger(str(tmp_path))                                              # bot di-restart di tengah penjualan
    assert [(x["order_jual"], x["lembar"]) for x in led.bets] == [(SELLING, 2.7777), ("j-1", 2.7777), (None, 2.7777)]
    assert [x["id"] for x in led.settle_round(ROUND, 100.0, 99.0)] == [c["id"]]     # yang sedang dijual tidak dinilai
    done = led.sell_bet(b["id"], 1.117, now=ROUND + 230)
    assert (done["status"], done["hasil_jual"], done["pnl"], done["order_jual"]) == ("DIJUAL", 1.12, 0.12, "j-1")
    assert led.sell_bet(b["id"], 5.0) is None                               # tidak bisa dijual dua kali
    led.mark_sale(a["id"], None)
    assert [x["status"] for x in led.settle_round(ROUND, 100.0, 101.0)] == ["MENANG"]
    summary = Ledger(str(tmp_path)).summary(420, now=ROUND + 400)
    assert (summary["wins"], summary["losses"], summary["sold"], summary["open_amount"]) == (2, 1, 1, 0)
    assert summary["pnl_total"] == pytest.approx(0.12 + 1.78 - 1.0)
    assert summary["official"]["pending"] == 2                              # yang dijual tidak menunggu hasil resmi
    assert sim_brief(led) == {"wins": 2, "losses": 1, "pnl": 0.9}


def test_old_ledger_file_without_the_new_columns(tmp_path):
    led = Ledger(str(tmp_path))
    led.add_bet(ROUND, "NAIK", 5.0, 7.0, now=ROUND + 200, source="edge", order_id="x")
    path = tmp_path / "taruhan.csv"
    rows = [line.split(",") for line in path.read_text().splitlines()]
    path.write_text("\n".join(",".join(r[:-4]) for r in rows) + "\n")
    bet = Ledger(str(tmp_path)).bets[0]
    assert (bet["lembar"], bet["order_jual"]) == (None, None) and E.shares_of(bet) == 7.0


# ---------------------------------------------------------------------- order jual
def make_trader(fake_api):
    trader = new_trader(fake_api)
    trader.setup()
    return trader


def _book(bid, size=500.0):
    return {"asks": [{"price": f"{bid + 0.02:.3f}", "size": "500"}],
            "bids": [{"price": "0.010", "size": "900"}, {"price": f"{bid:.3f}", "size": f"{size}"}]}


def test_sale_value_walks_down_the_book():
    book = {"bids": [{"price": "0.40", "size": "1"}, {"price": "0.42", "size": "2"}]}
    value, price = sale_value(book, 3.0, 200)
    assert value == pytest.approx(2 * sell_net(0.42) + sell_net(0.40)) and price == pytest.approx(1.24 / 3)
    assert sale_value(book, 3.5, 200) == (None, None) and sale_value({}, 1.0) == (None, None)


def test_sale_sends_the_exact_shares(fake_api):
    trader, sent = make_trader(fake_api), []
    fake_api.price = 0.44                                                    # pembeli di 42 sen
    got = trader.sell("NAIK", 2.7777, 1.05, ROUND, ROUND + 300, _book(0.42), before_send=lambda: sent.append(len(fake_api.sales)))
    assert got["status"] == "TERKIRIM" and got["order_id"] == "j-1" and got["shares"] == 2.77, got
    assert got["expected"] == pytest.approx(2.77 * (0.42 - 0.015 * 0.42), abs=1e-6) and got["worst"] >= 1.05
    assert sent == [0] and fake_api.sale_quotes[0][0] == pytest.approx(2.77) and len(fake_api.sale_quotes) == 1
    status = trader.order_status("j-1")
    assert status["state"] == "TERISI" and net_proceeds(status["usdt"], status["shares"], 1.1, 150) == pytest.approx(
        got["expected"], abs=1e-5)


def test_sale_never_goes_below_the_floor(fake_api):
    trader = make_trader(fake_api)
    fake_api.price = 0.44
    assert trader.sell("NAIK", 2.77, 1.20, ROUND, ROUND + 300, _book(0.42))["status"] == "DILEWATI"    # belum cukup untung
    assert fake_api.sale_quotes == []
    fake_api.price = 0.41                                                    # turun ke 39 sen sebelum quote diminta
    got = trader.sell("NAIK", 2.77, 1.08, ROUND, ROUND + 300, _book(0.42))
    assert got["status"] == "DILEWATI" and "turun sebelum order dikirim" in got["reason"] and fake_api.sales == []
    fake_api.price = 0.43                                                    # turun 1 sen: toleransinya dipersempit
    got = trader.sell("NAIK", 2.77, 1.10, ROUND, ROUND + 300, _book(0.42))
    assert got["status"] == "TERKIRIM" and got["worst"] >= 1.10 - 1e-6 and len(fake_api.sale_quotes) == 3


def test_sale_errors_are_told_apart(fake_api):
    trader = make_trader(fake_api)
    fake_api.price = 0.44
    fake_api.sale_error = ("ERR", -9000, "Your order amount is too small.")
    got = trader.sell("NAIK", 2.77, 1.05, ROUND, ROUND + 300, _book(0.42))
    assert (got["status"], got["too_small"]) == ("GAGAL", True)
    fake_api.sale_error = ("ERR", -9000, "The market lacks enough liquidity for this trade.")
    assert trader.sell("NAIK", 2.77, 1.05, ROUND, ROUND + 300, _book(0.42))["status"] == "DILEWATI"
    fake_api.sale_error = None

    def lost(*a, **kw):
        raise AutoTradeError("Read timed out") from TimeoutError()

    trader.api.place = lost
    got = trader.sell("NAIK", 2.77, 1.05, ROUND, ROUND + 300, _book(0.42))
    assert got["status"] == "TIDAK JELAS" and got["order_id"] is None         # mungkin terpasang: jangan dikirim lagi


def test_proceeds_are_recognised_with_or_without_the_fee():
    shares = 2.77
    for price in (0.37, 0.42, 0.56, 0.86):
        net = shares * sell_net(price)
        assert net_proceeds(net, shares, net) == pytest.approx(net, abs=1e-4)                # sudah dipotong biaya
        assert net_proceeds(shares * price, shares, net) == pytest.approx(net, abs=1e-4)     # belum dipotong


def test_finds_only_the_matching_sale(fake_api):
    trader = make_trader(fake_api)
    trader.market_for_round(ROUND, ROUND + 300)
    fake_api.price = 0.44
    trader.sell("NAIK", 2.77, 1.05, ROUND, ROUND + 300, _book(0.42))
    since = ROUND + 140
    assert trader.find_sale("NAIK", 2.77, ROUND, since)["order_id"] == "j-1"
    assert trader.find_sale("TURUN", 2.77, ROUND, since) is None and trader.find_sale("NAIK", 1.5, ROUND, since) is None
    assert trader.find_sale("NAIK", 2.77, ROUND, ROUND + 200) is None         # sebelum waktu itu
    fake_api.sales[0]["marketTopicId"] = 1001
    assert trader.find_sale("NAIK", 2.77, ROUND, since) is None               # market lain
    trader.markets.clear()                                                   # setelah restart market belum dikenal
    assert trader.find_sale("NAIK", 2.77, ROUND, since)["order_id"] == "j-1"
    assert parse_order(fake_api.sales[0])["seconds"] == pytest.approx(1.2)


def test_leftover_dust_does_not_block_other_claims(fake_api):
    trader = make_trader(fake_api)
    trader.api.positions = lambda *a, **kw: [{"tokenId": t, "canClaim": True} for t in ("111", "222")]
    asked = []

    def redeem(wallet, wallet_id, tokens):
        asked.append(tuple(tokens))
        if "222" in tokens:
            raise AutoTradeError("amount too small")

    trader.api.redeem = redeem
    assert trader.redeem_claimable() == ["111"] and asked == [("111", "222"), ("111",), ("222",)]
    assert trader.redeem_claimable() == ["111"] and asked[-1] == ("111",)      # sisa 0,00x lembar tidak dicoba terus


# ---------------------------------------------------------------------- mesin bot
def _cheap_engine(fake_api, tmp_path, p=0.60, price=0.36, **kw):
    """Mesin uang asli dengan aturan baru; harga NAIK di app 36 sen, peluangnya menurut model 60%."""
    eng, clock = _strong_engine(fake_api, tmp_path, p=p, price=price)
    eng.edge = replace(SELL, **kw).for_duration(300)
    _look(eng, p, p_stress=0.52, p_wild=0.55)
    return eng, clock


def _buy(eng, fake_api, shares=2.7):
    checks = []
    eng._edge_scan(checks)
    assert len(checks) == 1, eng.edge_status
    _fill(eng, checks, usdt=1.0, shares=shares)
    del eng.trader.order_status                                              # kembali ke riwayat order tiruan
    fake_api.held = shares
    return checks


def _scan(eng, checks, price=None, fake_api=None):
    if price is not None:
        fake_api.price = price
    for item in checks:
        item[3] = 0.0
    eng._edge_scan(checks)
    for item in list(checks):
        eng._check_order(item, checks)


def test_buys_cheap_and_sells_as_soon_as_it_is_in_profit(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    events = []
    eng.add_listener(events.append)
    checks = _buy(eng, fake_api)
    bet = eng.ledger.bets[0]
    assert (bet["sumber"], bet["jumlah"], bet["lembar"], bet["sisi"]) == (MURAH, 1.0, 2.7, "NAIK")
    buy = eng.telegram.msgs[0]
    for part in ("🟢 <b>BELI MURAH</b> ▲ <b>NAIK</b> · BTC 5 Menit", "<code>$1.00</code>", "peluang 60.0%",
                 "Dijual otomatis begitu jadi <code>$1.10</code> (<b>+10%</b>)"):
        assert part in buy, part
    eng._edge_scan(checks)                                                   # pembeli di 34 sen: masih rugi, ditahan
    assert eng.edge_status["reason"] == "memegang ▲ NAIK: sekarang -9.6%, dijual begitu ≥ +10%"
    assert fake_api.sale_quotes == [] and len(fake_api.orders) == 1
    clock.t += 20
    fake_api.price = 0.44                                                    # pembeli di 42 sen: +11,7% bersih
    eng._edge_scan(checks)
    assert len(fake_api.sales) == 1 and eng.ledger.bets[0]["order_jual"] == "j-1"
    assert eng.ledger.bets[0]["status"] == "TERBUKA" and len(checks) == 1
    eng._edge_scan(checks)                                                   # hasilnya ditunggu, tidak dikirim dua kali
    assert len(fake_api.sales) == 1 and "menunggu order jual terisi" in eng.edge_status["reason"]
    eng._check_order(checks[0], checks)
    bet = eng.ledger.bets[0]
    assert (bet["status"], bet["hasil_jual"], bet["pnl"], checks) == ("DIJUAL", 1.12, 0.12, [])
    sold = eng.telegram.msgs[1]
    for part in ("💰 <b>TERJUAL</b> ▲ NAIK · BTC 5 Menit", "<code>$1.00</code> → dijual <code>$1.12</code>",
                 "(20 detik kemudian)", "Untung <b>+$0.12</b> (+12.0%)", "Saldo"):
        assert part in sold, part
    assert any("DIJUAL $1.12 (+$0.12) 20 detik setelah dibeli" in e["message"] for e in events)
    _finish(eng, clock, final=50000.0)                                       # harga akhirnya kalah: tidak berpengaruh
    assert eng.ledger.bets[0]["status"] == "DIJUAL" and len(eng.telegram.msgs) == 2
    assert [r["jenis"] for r in eng.order_log.rows] == ["murah", "jual"]
    text = format_analysis(analyze(eng.order_log.rows))
    assert "Order JUAL: 1 · 1 terjual" in text and "Total 1 order · 1 terisi" in text


def test_may_buy_once_more_after_selling(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    _scan(eng, checks, 0.44, fake_api)
    assert eng.ledger.bets[0]["status"] == "DIJUAL"
    eng._edge_scan(checks)
    assert "baru saja menjual" in eng.edge_status["reason"] and len(fake_api.orders) == 1
    clock.t += 3
    eng._edge_scan(checks)                                                   # masih murah: beli lagi
    assert len(fake_api.orders) == 2 and len(checks) == 1
    _fill(eng, checks, usdt=1.0, shares=2.2)
    del eng.trader.order_status
    fake_api.held = 2.2
    _scan(eng, checks, 0.54, fake_api)
    assert [b["status"] for b in eng.ledger.bets] == ["DIJUAL", "DIJUAL"]
    clock.t += 10
    fake_api.price = 0.36
    eng._edge_scan(checks)                                                   # paling banyak dua kali per waktu selesai
    assert "sudah 2x membeli & menjual" in eng.edge_status["reason"] and len(fake_api.orders) == 2


def test_other_duration_waits_and_never_stacks(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    other = _peer(eng, fake_api, tmp_path / "15m")
    other.edge = replace(SELL).for_duration(900)
    fake_api.price, fake_api.held = 0.36, 2.7
    _look(other, 0.60, p_stress=0.52, p_wild=0.55)
    other._edge_scan([])
    assert "sudah membeli di market 5m" in other.edge_status["reason"] and fake_api.orders == []
    _scan(eng, checks, 0.44, fake_api)                                       # 5m terjual: 15m boleh membeli
    clock.t += 3
    other.clock.t = clock.t
    fake_api.price = 0.36
    other._edge_scan([])
    assert len(fake_api.orders) == 1 and [b["durasi"] for b in eng.ledger.bets] == [300, 900]


def test_not_filled_sale_is_retried_then_held_to_the_end(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    fake_api.sale_status = "FAILED"
    _scan(eng, checks, 0.44, fake_api)
    bet = eng.ledger.bets[0]
    assert (bet["status"], bet["order_jual"], checks) == ("TERBUKA", None, []) and len(eng.telegram.msgs) == 1
    eng._edge_scan(checks)                                                   # tunggu 2 detik sebelum mencoba lagi
    assert len(fake_api.sales) == 1
    eng._sales[True, bet["id"]]["next"] = 0.0
    fake_api.sale_status = "FILLED"
    _scan(eng, checks)
    assert len(fake_api.sales) == 2 and eng.ledger.bets[0]["status"] == "DIJUAL"

    eng, clock = _cheap_engine(fake_api, tmp_path / "habis")
    fake_api.sales.clear()
    checks = _buy(eng, fake_api)
    fake_api.sale_status = "FAILED"
    for _ in range(E.SALE_TRIES + 3):
        for sale in eng._sales.values():
            sale["next"] = 0.0
        _scan(eng, checks, 0.44, fake_api)
    assert len(fake_api.sales) == E.SALE_TRIES and "order jual gagal 10x" in eng.edge_status["reason"]
    assert len(eng.telegram.msgs) == 2 and "Order jual gagal" in eng.telegram.msgs[1]
    _finish(eng, clock)
    assert (eng.ledger.bets[0]["status"], eng.ledger.bets[0]["pnl"]) == ("MENANG", 1.7)


def test_too_small_to_sell_is_held_and_told_once(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    fake_api.sale_error = ("ERR", -9000, "Your order amount is too small.")
    for _ in range(3):
        _scan(eng, checks, 0.44, fake_api)
    assert fake_api.sales == [] and "terlalu kecil untuk dijual di Binance" in eng.edge_status["reason"]
    assert len(eng.telegram.msgs) == 2 and "ditahan sampai ronde selesai" in eng.telegram.msgs[1]
    _finish(eng, clock, final=50000.0)
    assert (eng.ledger.bets[0]["status"], eng.ledger.bets[0]["pnl"]) == ("KALAH", -1.0)


def test_never_sold_at_a_loss_and_settles_as_usual(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    for price in (0.30, 0.10, 0.41):
        _scan(eng, checks, price, fake_api)
    assert fake_api.sale_quotes == []
    clock.t = ROUND + 297                                                    # detik terakhir: order jual tidak dikirim lagi
    _scan(eng, checks, 0.95, fake_api)
    assert fake_api.sale_quotes == []
    _finish(eng, clock)
    assert eng.ledger.bets[0]["status"] == "MENANG" and "MENANG!" in eng.telegram.msgs[1]


def test_lost_answer_is_resolved_from_the_history(fake_api, tmp_path):
    """Jaringan putus tepat saat order jual dikirim: tidak pernah dikirim dua kali, hasilnya dicari di riwayat order."""
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks, place = _buy(eng, fake_api), eng.trader.api.place

    def lost(*a, **kw):
        place(*a, **kw)
        raise AutoTradeError("Read timed out") from TimeoutError()

    eng.trader.api.place = lost
    fake_api.price = 0.44
    fake_api.sale_time = int(clock.t * 1000)
    eng._edge_scan(checks)
    assert eng.ledger.bets[0]["order_jual"] == SELLING and len(checks) == 1
    eng._edge_scan(checks)
    assert len(fake_api.sales) == 1
    eng._check_order(checks[0], checks)
    assert (eng.ledger.bets[0]["status"], eng.ledger.bets[0]["order_jual"]) == ("DIJUAL", "j-1") and checks == []

    eng, clock = _cheap_engine(fake_api, tmp_path / "tidak-terpasang")
    fake_api.sales.clear()
    checks = _buy(eng, fake_api)

    def never(*a, **kw):
        raise AutoTradeError("Read timed out") from TimeoutError()

    eng.trader.api.place = never
    fake_api.price = 0.44
    eng._edge_scan(checks)
    eng._check_order(checks[0], checks)                                      # belum ada di riwayat: ditunggu dulu
    assert eng.ledger.bets[0]["order_jual"] == SELLING and len(checks) == 1
    checks[0][2] = 0.0                                                       # sudah lama: lembarnya masih di wallet
    eng._check_order(checks[0], checks)
    assert (eng.ledger.bets[0]["status"], eng.ledger.bets[0]["order_jual"], checks) == ("TERBUKA", None, [])


def test_restart_in_the_middle_of_a_sale(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    _buy(eng, fake_api)
    fake_api.price = 0.44
    fake_api.sale_time = int(clock.t * 1000)
    eng.trader.sell("NAIK", 2.7, 1.05, ROUND, ROUND + 300, _book(0.42),
                    before_send=lambda: eng.ledger.mark_sale(1, SELLING))    # terjual, lalu bot mati
    _finish(eng, clock, final=50000.0)
    assert eng.ledger.bets[0]["status"] == "TERBUKA"                         # tidak dinilai kalah
    checks = []
    eng._resume_sales(checks)
    assert len(checks) == 1
    eng._check_order(checks[0], checks)
    assert (eng.ledger.bets[0]["status"], eng.ledger.bets[0]["pnl"]) == ("DIJUAL", 0.12)

    eng, clock = _cheap_engine(fake_api, tmp_path / "tidak-terjual")
    fake_api.sales.clear()
    _buy(eng, fake_api)
    eng.ledger.mark_sale(1, SELLING)                                         # mati sebelum ordernya sampai
    _finish(eng, clock, final=50000.0)
    checks = []
    eng._resume_sales(checks)
    checks[0][2] = 0.0
    eng._check_order(checks[0], checks)
    assert (eng.ledger.bets[0]["status"], eng.ledger.bets[0]["pnl"]) == ("KALAH", -1.0) and checks == []


def test_history_unreadable_keeps_waiting(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    fake_api.price = 0.44
    eng._edge_scan(checks)

    def down(*a, **kw):
        raise AutoTradeError("HTTP 503")

    history, eng.trader.api.orders = eng.trader.api.orders, down
    checks[0][2] = time.time() - 30
    eng._check_order(checks[0], checks)
    assert len(checks) == 1 and eng.ledger.bets[0]["order_jual"] == "j-1"
    eng.trader.api.orders = history
    eng._check_order(checks[0], checks)
    assert eng.ledger.bets[0]["status"] == "DIJUAL"


def test_sold_by_hand_in_the_app(fake_api, tmp_path):
    """Pengguna menjual sendiri di app: tercatat terjual, bukan menang/kalah."""
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    eng._edge_scan(checks)
    fake_api.sales.append({"orderId": "app-9", "status": "FILLED", "side": "SELL", "marketTopicId": 1000, "marketId": 5,
                           "outcome": "Up", "filledUsdtAmount": "1.0503", "filledShareQty": "2.7",
                           "createTime": int((clock.t + 5) * 1000)})
    fake_api.held = 0.0
    eng._sales[True, 1]["read"] = 0.0
    eng._edge_scan(checks)
    bet = eng.ledger.bets[0]
    assert (bet["status"], bet["hasil_jual"], bet["order_jual"]) == ("DIJUAL", 1.05, "app-9")
    assert "TERJUAL" in eng.telegram.msgs[1] and fake_api.sale_quotes == []


def test_own_manual_shares_are_not_sold(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    fake_api.held = 13.83                                                    # 11,13 lembar dibeli sendiri lewat app
    _scan(eng, checks, 0.44, fake_api)
    assert fake_api.sale_quotes[0][0] == pytest.approx(2.7) and fake_api.held == pytest.approx(11.13)
    assert eng.ledger.bets[0]["status"] == "DIJUAL"


def test_position_is_sold_even_without_a_fresh_price_view(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    eng.edge_view = None                                                     # harga Binance sedang terputus
    _scan(eng, checks, 0.44, fake_api)
    assert eng.ledger.bets[0]["status"] == "DIJUAL"


def test_switch_off_stops_everything(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    checks = _buy(eng, fake_api)
    eng.trader.enabled = False
    _scan(eng, checks, 0.44, fake_api)
    assert fake_api.sale_quotes == [] and eng.ledger.bets[0]["status"] == "TERBUKA"


def test_never_above_one_dollar(fake_api, tmp_path):
    eng, _ = _cheap_engine(fake_api, tmp_path)
    eng._edge_scan([])
    assert int(fake_api.orders and next(q for _, p, q in fake_api.calls if p.endswith("get-quote")
                                        and q["side"] == "BUY")["amountIn"]) and eng.ledger.bets[0]["jumlah"] == 1.0
    bought = [int(q["amountIn"]) / 1e18 for _, p, q in fake_api.calls[-12:] if p.endswith("get-quote")]
    assert max(bought) <= 1.0


def test_simulated_sale_uses_the_later_price(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path, live=False)
    assert eng.edge_mode() == "simulasi"
    eng._edge_scan([])
    bet = eng.sim_ledger.bets[0]
    assert bet["sumber"] == f"simulasi-{MURAH}" and bet["jumlah"] == 1.0
    fake_api.price = 0.44
    clock.t += 3
    eng._edge_scan([])                                                       # baru 3 detik dipegang
    assert "order" not in eng._sales[False, bet["id"]]
    clock.t += 1
    eng._edge_scan([])                                                       # diputuskan; terisi 1,8 detik kemudian
    clock.t += 1
    fake_api.price = 0.46
    eng._edge_scan([])
    assert eng.sim_ledger.bets[0]["status"] == "TERBUKA"
    clock.t += 1
    eng._edge_scan([])
    done = eng.sim_ledger.bets[0]
    assert done["status"] == "DIJUAL" and done["hasil_jual"] == pytest.approx(E.shares_of(bet) * 0.44 * 0.985, abs=0.02)
    assert fake_api.orders == fake_api.sales == [] and eng.telegram.msgs == [] and eng.ledger.bets == []
    # harganya jatuh sebelum terisi: batal, tidak dijual di bawah batasnya
    clock.t += 4
    fake_api.price = 0.36
    eng._edge_scan([])
    assert len(eng.sim_ledger.bets) == 2
    fake_api.price = 0.44
    clock.t += 5
    eng._edge_scan([])
    fake_api.price = 0.36
    clock.t += 2
    eng._edge_scan([])
    assert eng.sim_ledger.bets[1]["status"] == "TERBUKA"


# ---------------------------------------------------------------------- rem, laporan, sambungan
def _sold(n, start=ROUND, source=KUAT, stake=1.0, gain=0.11, **kw):
    out = _bets(n, 0, start=start, source=source, stake=stake, **kw)
    for b in out:
        b.update(status="DIJUAL", pnl=gain, hasil_jual=stake + gain, waktu_jual=b["waktu"] + 20, lembar=1.4)
    return out


def test_brake_judges_each_entry_on_its_own():
    s = replace(SELL, routine_sure=0.0)
    fine = _sold(130) + _bets(0, 10, source=KUAT, stake=1.0, start=ROUND + 90_000)
    bad = _sold(60, source=MURAH) + _bets(0, 25, source=MURAH, stake=1.0, start=ROUND + 90_000)
    rests = brakes(sorted(fine + bad, key=lambda b: b["waktu"]), s)
    assert rests[False] == "" and "60/25" in rests[True]
    assert R.rest_text(rests, s).startswith("beli murah: ") and R.rest_text({False: "", True: ""}, s) == ""
    assert brakes(_sold(80) + _bets(0, 8, source=KUAT, stake=1.0, start=ROUND + 90_000), s)[False] == ""   # impas: jalan


def test_resting_entry_is_tried_in_simulation_beside_real_money(fake_api, tmp_path):
    eng, clock = _cheap_engine(fake_api, tmp_path)
    t0 = clock.t - 86_400
    eng._edge_scan([])                                                       # rem lepas: diketahui
    eng.ledger.bets[:] = sorted(_sold(60, start=t0, source=MURAH)
                                + _bets(0, 25, start=t0, source=MURAH, stake=1.0), key=lambda b: b["waktu"])
    eng.ledger.version += 1
    fake_api.orders.clear()
    eng.current.edge_done = False
    assert eng.edge_mode() == "nyata" and "beli murah: " in eng.mode_note()
    eng._edge_scan([])
    assert fake_api.orders == [] and eng.sim_ledger.bets[0]["sumber"] == f"simulasi-{MURAH}"
    assert len(eng.telegram.msgs) == 1 and "REM OTOMATIS" in eng.telegram.msgs[0] and "beli murah" in eng.telegram.msgs[0]
    eng._edge_scan([])
    assert len(eng.sim_ledger.bets) == 1                                     # simulasi juga satu posisi
    fake_api.price = 0.80
    _look(eng, 0.90, p_stress=0.78, p_wild=0.86)                             # arah kuat tetap memakai uang asli
    eng._edge_scan([])
    assert len(fake_api.orders) == 1 and eng.ledger.bets[-1]["sumber"] == KUAT
    info = eng.routine_info()
    assert info["resting"] == ["beli murah"] and not info["halt"]
    text = format_status({**eng.snapshot(full=True), "assets": [{"label": eng.label, "routine": info}]})
    assert "beli murah: 85 beli · 60/25" in text and "⏸ istirahat" in text and "BTC 5m 💰 24 jam" in text


def test_report_and_break_even_with_quick_sales():
    s = replace(SELL, routine_sure=0.88)
    kuat = "edge-rutin-kuat88-jual10"
    real = _sold(20, source=kuat) + _bets(3, 2, source=kuat, stake=1.0, start=ROUND + 90_000) + _sold(9, source=MURAH)
    t = tally(real)
    assert (t["bought"], t["wins"], t["losses"], t["sold"]) == (34, 32, 2, 29)
    assert 0.85 < t["price"] < 0.90                                          # impas: untungnya kecil, ruginya penuh
    rep = routine_report(R.RoutineBook(), real, [], ROUND + 200_000, 0, s, ["BTC"], {False: "", True: "rugi"})
    text = format_routine(rep, "27-12 09:00")
    for part in ("aturan: arah kuat, model ≥88%", "+ murah 10–50¢, selisih ≥10 poin", "dijual begitu untung ≥10% bersih",
                 "dijual sebelum selesai: 29 dari 34", "arah kuat: 23/2", "beli murah: 9/0", "istirahat"):
        assert part in text, (part, text)
    assert max(len(line) for line in text.splitlines()) <= 44, text
    sim = sim_report(_sold(3, source=f"simulasi-{MURAH}"), ROUND + 100_000, 0)
    assert sim["routine"]["rounds"] == 3 and sim["routine"]["wins"] == 3


def test_connection_failure_at_start_is_retried(fake_api, tmp_path, monkeypatch):
    """Gangguan sesaat waktu bot dinyalakan tidak boleh membuat bot diam sampai di-restart."""
    import threading

    monkeypatch.setattr(E, "SETUP_RETRY", 0.05)
    eng, clock = _cheap_engine(fake_api, tmp_path)
    eng.trader = new_trader(fake_api)
    setup, tries, events = eng.trader.setup, [], []
    eng.add_listener(events.append)

    def flaky():
        tries.append(1)
        if len(tries) < 3:
            raise AutoTradeError("Read timed out")
        setup()

    eng.trader.setup = flaky
    eng.edge = replace(eng.edge, enabled=False)
    thread = threading.Thread(target=eng._trader_loop, daemon=True)
    thread.start()
    until = time.time() + 8
    while not eng.trader.ready and time.time() < until:
        time.sleep(0.02)
    eng._stop.set()
    thread.join(5)
    assert eng.trader.ready and len(tries) == 3
    texts = [e["message"] for e in events]
    assert sum("belum siap" in t for t in texts) == 1 and sum("tersambung" in t for t in texts) == 1
