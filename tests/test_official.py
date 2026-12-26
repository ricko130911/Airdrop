"""Hasil resmi Binance: market "Seri" (bayaran dibagi) & koreksi catatan taruhan uang asli."""
import csv

import pytest

from btc5m_bot.autotrade import AutoTradeError, payout_ratios, position_ratio
from btc5m_bot.ledger import DRAW, LOSS, WIN, Ledger
from btc5m_bot.official import GIVE_UP_AFTER, OfficialChecker, rule_side

ROUND = 1796190300


def _detail(winners, title="Bitcoin Naik atau Turun - 11 Des", start=ROUND, length=300):
    outs = []
    for i, (name, res) in enumerate(winners.items()):
        o = {"name": name, "tokenId": str(111 + i), "index": i}
        if res is not None:
            o["winner"], o["price"] = res
        outs.append(o)
    return {"marketTopicId": 7, "title": title, "startDate": start * 1000, "endDate": (start + length) * 1000,
            "status": "RESOLVED", "markets": [{"marketId": 5, "outcomes": outs}]}


# ------------------------------------------------------------------ bayaran per lembar
def test_payout_ratios_from_market_detail():
    assert payout_ratios(_detail({"Naik": None, "Turun": None})) is None          # belum selesai
    assert payout_ratios(_detail({"Up": (True, "1"), "Down": (False, "0")})) == {"NAIK": 1.0, "TURUN": 0.0}
    # "Seri": dua sisi menang, nilai 0,5 per lembar
    assert payout_ratios(_detail({"Naik": (True, "0.5"), "Turun": (True, "0.5")})) == {"NAIK": 0.5, "TURUN": 0.5}
    # harga tidak ada: dibagi rata ke sisi pemenang; persen dibaca sebagai proporsi
    assert payout_ratios(_detail({"Naik": (True, None), "Turun": (True, None)})) == {"NAIK": 0.5, "TURUN": 0.5}
    assert payout_ratios(_detail({"Naik": (True, "100"), "Turun": (False, "0")}))["NAIK"] == 1.0
    # satu pemenang selalu dibayar penuh, walau harga yang terbaca masih harga pasar terakhir
    assert payout_ratios(_detail({"Naik": (True, "0.98"), "Turun": (False, "0.02")})) == {"NAIK": 1.0, "TURUN": 0.0}
    # dibagi tidak rata (mis. 0,6 / 0,4) tetap dipakai; harga aneh -> dibagi rata
    assert payout_ratios(_detail({"Naik": (True, "0.6"), "Turun": (True, "0.4")})) == {"NAIK": 0.6, "TURUN": 0.4}
    assert payout_ratios(_detail({"Naik": (True, "0.9"), "Turun": (True, "0.9")})) == {"NAIK": 0.5, "TURUN": 0.5}
    assert payout_ratios({}) is None


def test_position_ratio_fallback():
    assert position_ratio({"shares": "22.16", "claimAmount": "11.08", "isWinner": True}) == pytest.approx(0.5)
    assert position_ratio({"shares": str(22 * 10**18), "claimAmount": str(11 * 10**18)}) == pytest.approx(0.5)
    assert position_ratio({"shares": "10", "claimAmount": "0", "isWinner": False}) == 0.0
    assert position_ratio({"shares": "10", "claimAmount": "0", "isWinner": True}) is None   # belum terbaca


def test_rule_side_knows_the_hour_market():
    assert rule_side(464.3, 464.3) == rule_side(464.3, 464.3, 900) == "SERI"
    assert rule_side(464.3, 464.3, 3600) == "NAIK"                          # candle 1 jam: harga sama = NAIK
    assert rule_side(464.3, 464.2, 3600) == "TURUN" and rule_side(464.3, None, 3600) is None


# ------------------------------------------------------------------ ledger
def test_apply_official_draw_corrects_win(tmp_path):
    led = Ledger(str(tmp_path))
    bet = led.add_bet(ROUND, "NAIK", 20.0, 22.16, now=ROUND + 100, source="edge", order_id="o-1")
    led.settle_round(ROUND, 46831.98, 46848.35)                 # bot: harga akhir > target -> MENANG
    assert led.get(bet["id"])["status"] == WIN and led.get(bet["id"])["pnl"] == 2.16
    change = led.apply_official(bet["id"], 0.5)                 # Binance: Seri, 0,5 per lembar
    assert change["old_status"] == WIN and change["old_pnl"] == 2.16
    fixed = led.get(bet["id"])
    assert fixed["status"] == DRAW and fixed["pnl"] == -8.92 and fixed["resmi"] == "!0.5"
    s = led.summary(420, now=ROUND + 400)
    assert s["pnl_total"] == -8.92 and s["draws"] == 1 and s["wins"] == 0 and s["losses"] == 1
    assert s["official"] == {"checked": 1, "corrected": 1, "pending": 0}
    assert led.unverified() == []
    # tersimpan & terbaca lagi
    again = Ledger(str(tmp_path))
    assert again.get(bet["id"])["status"] == DRAW and again.get(bet["id"])["resmi"] == "!0.5"


def test_apply_official_same_result_only_marks(tmp_path):
    led = Ledger(str(tmp_path))
    win = led.add_bet(ROUND, "NAIK", 10.0, 12.5, now=ROUND + 100)
    loss = led.add_bet(ROUND, "TURUN", 2.0, 4.0, now=ROUND + 100)
    led.settle_round(ROUND, 100.0, 101.0)
    assert led.apply_official(win["id"], 1.0) is None and led.get(win["id"])["resmi"] == "1"
    assert led.apply_official(loss["id"], 0.0) is None and led.get(loss["id"])["resmi"] == "0"
    # bot salah arah (sumber harga beda): koreksi MENANG -> KALAH
    other = led.add_bet(ROUND + 300, "NAIK", 5.0, 6.0, now=ROUND + 400)
    led.settle_round(ROUND + 300, 100.0, 100.5)
    change = led.apply_official(other["id"], 0.0)
    assert change and led.get(other["id"])["status"] == LOSS and led.get(other["id"])["pnl"] == -5.0
    # SERI yang tetap untung (beli murah) dihitung menang
    cheap = led.add_bet(ROUND + 600, "TURUN", 4.0, 10.0, now=ROUND + 700)
    led.settle_round(ROUND + 600, 100.0, 101.0)
    led.apply_official(cheap["id"], 0.5)
    assert led.get(cheap["id"])["pnl"] == 1.0
    assert led.summary(420, now=ROUND + 900)["wins"] == 2


def test_old_csv_without_official_column_loads(tmp_path):
    path = tmp_path / "taruhan.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "waktu", "ronde_mulai_epoch", "sisi", "jumlah", "untuk_dimenangkan", "status", "pnl",
                    "target", "harga_akhir", "sumber", "order_id", "aset", "durasi"])
        w.writerow([1, ROUND + 10, ROUND, "NAIK", 20, 22.16, "MENANG", 2.16, 1, 2, "edge", "o-1", "BTC", 300])
    led = Ledger(str(tmp_path))
    assert led.get(1)["resmi"] == "" and len(led.unverified()) == 1


# ------------------------------------------------------------------ pengecek
class StubAPI:
    def __init__(self):
        self.positions = []
        self.details = {}
        self.detail_calls = []
        self.fail_dates = False
        self.queries = []

    def settled_positions(self, wallet, start_date=None, end_date=None, offset=0, limit=100):
        self.queries.append((start_date, end_date, offset))
        if self.fail_dates and start_date:
            raise AutoTradeError("settled-history: tanggal ditolak")
        return self.positions[offset:offset + limit], len(self.positions)

    def detail(self, topic_id):
        self.detail_calls.append(topic_id)
        value = self.details.get(topic_id)
        if isinstance(value, Exception):
            raise value
        return value or {}


def _pos(tid, outcome, start=ROUND, length=300, title="Bitcoin Naik atau Turun - 11 Des", **extra):
    return {"marketTopicId": tid, "outcomeName": outcome, "endDate": (start + length) * 1000,
            "marketTopicTitle": title, **extra}


def test_checker_corrects_draw_and_ignores_other_assets(tmp_path):
    led = Ledger(str(tmp_path))
    btc = led.add_bet(ROUND, "NAIK", 20.0, 22.16, now=ROUND + 100, asset="BTC")
    eth = led.add_bet(ROUND, "NAIK", 2.0, 2.5, now=ROUND + 100, asset="ETH")
    led.settle_round(ROUND, 1.0, 2.0)                            # keduanya MENANG menurut bot
    api = StubAPI()
    api.positions = [_pos(7, "Naik"), _pos(8, "Naik", title="ETH Naik atau Turun")]
    api.details = {7: _detail({"Naik": (True, "0.5"), "Turun": (True, "0.5")}),
                   8: _detail({"Naik": (True, "1"), "Turun": (False, "0")}, title="ETH Naik atau Turun")}
    checker = OfficialChecker(api, lambda: "0xabc", led)
    changes = checker.check(now=ROUND + 400)
    assert [c["bet"]["id"] for c in changes] == [btc["id"]]
    assert led.get(btc["id"])["status"] == DRAW and led.get(eth["id"])["resmi"] == "1"
    # putaran berikutnya: tidak ada yang perlu dicek -> tidak memanggil API
    calls = len(api.queries)
    assert checker.check(now=ROUND + 500) == [] and len(api.queries) == calls
    # taruhan baru: detail market yang sudah selesai dicek dibuang (tidak menumpuk di memori)
    new = led.add_bet(ROUND + 300, "NAIK", 2.0, 2.2, now=ROUND + 400, asset="BTC")
    led.settle_round(ROUND + 300, 1.0, 2.0)
    api.positions.append(_pos(11, "Naik", start=ROUND + 300))
    api.details[11] = _detail({"Naik": (True, "1"), "Turun": (False, "0")}, start=ROUND + 300)
    checker.check(now=ROUND + 700)
    assert led.get(new["id"])["resmi"] == "1" and set(checker.topics) == {11}


def test_checker_waits_until_resolved_and_matches_duration(tmp_path):
    led = Ledger(str(tmp_path))
    five = led.add_bet(ROUND + 600, "TURUN", 10.0, 12.0, now=ROUND + 700, duration=300)
    hour = led.add_bet(ROUND - 2700, "TURUN", 10.0, 12.0, now=ROUND + 700, duration=3600)   # selesai bersamaan
    led.settle_round(ROUND + 600, 2.0, 1.0, duration=300)
    led.settle_round(ROUND - 2700, 2.0, 1.0, duration=3600)
    api = StubAPI()
    api.positions = [_pos(9, "Turun", start=ROUND + 600), _pos(10, "Turun", start=ROUND - 2700, length=3600)]
    api.details = {9: _detail({"Naik": None, "Turun": None}, start=ROUND + 600)}    # belum resolved
    checker = OfficialChecker(api, lambda: "0xabc", led)
    assert checker.check(now=ROUND + 1000) == []
    assert led.get(five["id"])["resmi"] == "" and led.get(hour["id"])["resmi"] == ""
    api.details = {9: _detail({"Naik": (False, "0"), "Turun": (True, "1")}, start=ROUND + 600),
                   10: _detail({"Naik": (True, "1"), "Turun": (False, "0")}, start=ROUND - 2700, length=3600)}
    changes = checker.check(now=ROUND + 1100)
    assert led.get(five["id"])["resmi"] == "1" and led.get(five["id"])["status"] == WIN
    assert led.get(hour["id"])["status"] == LOSS and [c["bet"]["id"] for c in changes] == [hour["id"]]


def test_checker_gives_up_on_missing_positions_and_falls_back(tmp_path):
    led = Ledger(str(tmp_path))
    old = led.add_bet(ROUND, "NAIK", 2.0, 2.5, now=ROUND + 100)
    led.settle_round(ROUND, 1.0, 2.0)
    api = StubAPI()
    api.fail_dates = True                                         # filter tanggal ditolak -> tanpa tanggal
    checker = OfficialChecker(api, lambda: "0xabc", led)
    checker.check(now=ROUND + 400)
    assert led.get(old["id"])["resmi"] == "" and checker.dated is False
    checker.check(now=ROUND + 300 + GIVE_UP_AFTER + 60)          # sehari kemudian tetap tidak ada
    assert led.get(old["id"])["resmi"] == "?"
    # detail market gagal dibaca: pakai klaim posisi (claimAmount / shares)
    bet = led.add_bet(ROUND + 300, "NAIK", 20.0, 22.0, now=ROUND + 350)
    led.settle_round(ROUND + 300, 1.0, 2.0)
    api.positions = [_pos(11, "Naik", start=ROUND + 300, shares="22", claimAmount="11", isWinner=True)]
    api.details = {11: AutoTradeError("detail: timeout")}
    checker.check(now=ROUND + 300 + GIVE_UP_AFTER + 120)
    assert led.get(bet["id"])["status"] == DRAW and led.get(bet["id"])["pnl"] == -9.0
    assert OfficialChecker(api, lambda: None, led).check() == []  # wallet belum siap: diam


# ------------------------------------------------------------------ API tiruan + engine + Telegram
def test_engine_corrects_draw_via_api_and_telegram(fake_api, tmp_path):
    pytest.importorskip("binance_sdk_w3w_prediction")
    from test_autotrade import CaptureTelegram, _edge_engine

    from btc5m_bot.status import format_status

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.telegram = CaptureTelegram()
    bet = eng.ledger.add_bet(ROUND, "NAIK", 20.0, 22.16, now=clock.t, source="edge", order_id="o-1")
    eng.ledger.settle_round(ROUND, 59938.99, 59955.36)
    fake_api.resolved[1000] = {"Up": (True, "0.5"), "Down": (True, "0.5")}
    fake_api.settled = [{"marketTopicId": 1000, "outcomeName": "Up", "endDate": (ROUND + 300) * 1000,
                         "marketTopicTitle": "Bitcoin Up or Down", "shares": "22.16", "claimAmount": "11.08"}]
    from btc5m_bot.official import OfficialChecker
    eng.official_check = OfficialChecker(eng.trader.api, lambda: eng.trader.wallet_address, eng.ledger)
    changes = eng.check_official(now=ROUND + 400)
    assert len(changes) == 1 and eng.ledger.get(bet["id"])["status"] == "SERI"
    q = fake_api.settled_queries[0]
    assert q["startDate"] <= q["endDate"] and q["offset"] == "0"
    msg = eng.telegram.msgs[-1]
    assert "HASIL RESMI: SERI" in msg and "Dibayar Binance <code>$11.08</code>" in msg
    assert "Tercatat bot: MENANG <code>+$2.16</code>" in msg and "−$8.92" in msg
    assert any("Hasil resmi Binance" in e["message"] for e in eng.events)
    snap = eng.snapshot(full=True)
    assert snap["official"]["active"] is True and snap["account"]["official"]["corrected"] == 1
    out = format_status(snap, now=ROUND + 400)
    assert "⚖️ Hasil resmi Binance: 1 taruhan dicocokkan · 1 dikoreksi" in out
    assert "½ SERI*" in out and "(termasuk 1 seri)" in out
    # koreksi taruhan lama (isi ulang data) tidak dikirim ke Telegram
    sent = len(eng.telegram.msgs)
    old = eng.ledger.add_bet(ROUND, "NAIK", 2.0, 2.2, now=clock.t, source="edge")
    eng.ledger.settle_round(ROUND, 59938.99, 59955.36)
    assert eng.check_official(now=ROUND + 5 * 3600) and len(eng.telegram.msgs) == sent
    assert eng.ledger.get(old["id"])["status"] == "SERI"


# ------------------------------------------------------------------ audit btc5m-hasil
class StubRest:
    def __init__(self, prices):
        self.prices = prices

    def strike_for_round(self, symbol, start, length=300):
        return self.prices.get(start)

    def final_for_round(self, symbol, end, length=300):
        return self.prices.get(end)


def _audit_detail(winners, start_price, end_price, start=ROUND, title="Bitcoin Naik atau Turun - 11 Des"):
    d = _detail(winners, title=title, start=start)
    d["variantData"] = {"startPrice": start_price, "endPrice": end_price,
                        "priceFeedProvider": "CHAINLINK", "priceFeedSymbol": "BTC/USDT"}
    return d


def test_audit_flags_draw_against_the_rules():
    from datetime import timedelta, timezone

    from btc5m_bot.official import audit, format_audit

    api = StubAPI()
    api.positions = [
        _pos(7, "Naik", shares="22.16", totalCost="20", claimAmount="11.08", isWinner=True),
        _pos(8, "Turun", start=ROUND + 300, shares="4", totalCost="2", claimAmount="0", isWinner=False),
        _pos(9, "Naik", start=ROUND + 600, shares="10", totalCost="9", claimAmount="5", isWinner=True),
    ]
    api.details = {
        # 14:15–14:20: harga akhir +16,37 di atas awal, tetapi dibayar 50-50 -> TIDAK sesuai aturan
        7: _audit_detail({"Naik": (True, "0.5"), "Turun": (True, "0.5")}, "46831.98", "46848.35"),
        8: _audit_detail({"Naik": (True, "1"), "Turun": (False, "0")}, "100", "101", start=ROUND + 300),
        # Seri yang sah: harga persis sama
        9: _audit_detail({"Naik": (True, "0.5"), "Turun": (True, "0.5")}, "50", "50", start=ROUND + 600),
    }
    rest = StubRest({ROUND: 46831.98, ROUND + 300: 46848.35})
    rows = audit(api, "0xabc", since=ROUND - 60, now=ROUND + 3600, rest=rest)
    assert [r["topic_id"] for r in rows] == [7, 8, 9]
    bad = rows[0]
    assert bad["anomaly"] and bad["rule"] == "NAIK" and bad["official"] == "SERI" and bad["asset"] == "BTC"
    assert bad["spot_rule"] == "NAIK" and bad["positions"][0]["paid"] == pytest.approx(11.08)
    assert bad["positions"][0]["fair"] == pytest.approx(22.16)
    assert not rows[1]["anomaly"] and rows[1]["official"] == "NAIK"
    assert not rows[2]["anomaly"] and rows[2]["official"] == "SERI" and rows[2]["rule"] == "SERI"
    wib = timezone(timedelta(hours=7))
    out = format_audit(rows, wib, hours=72)
    assert "⚠️ TIDAK SESUAI ATURAN" in out and "awal 46,831.98 → akhir 46,848.35 (+16.37) = menurut aturan NAIK" in out
    assert "Harga spot Binance:     awal 46,831.98 → akhir 46,848.35 = NAIK" in out
    assert "dibayar $11.08 (−$8.92); sesuai aturan seharusnya $22.16 -> selisih +$11.08" in out
    assert "Ringkasan: 3 ronde · 2 Seri · 1 tidak sesuai aturan · 0 data resmi macet · selisih bayar +$11.08" in out
    assert "Customer Service Binance" in out
    assert "topik 8" not in out and "topik 8" in format_audit(rows, wib, show_all=True)   # menang biasa: --semua
    assert "Tidak ada ronde Seri" in format_audit(rows[1:2], wib)


def test_hasil_command_reads_fake_api(fake_api, tmp_path, monkeypatch, capsys):
    from test_autotrade import KEY, SECRET

    import btc5m_bot.cli as cli

    env = tmp_path / "bot.env"
    env.write_text(f"BINANCE_API_KEY={KEY}\nBINANCE_API_SECRET={SECRET}\nBINANCE_API_BASE={fake_api.base}\n")
    monkeypatch.setattr(cli, "BinanceRest", lambda: StubRest({}))
    monkeypatch.setattr("time.time", lambda: ROUND + 3600)
    fake_api.resolved[1000] = {"Up": (True, "0.5"), "Down": (True, "0.5")}
    fake_api.settled = [{"marketTopicId": 1000, "outcomeName": "Up", "endDate": (ROUND + 300) * 1000,
                         "marketTopicTitle": "Bitcoin Up or Down", "shares": "22.16", "totalCost": "20",
                         "claimAmount": "11.08"}]
    assert cli.main(["hasil", "--env-file", str(env), "--zona", "+7", "--jam", "24"]) == 0
    out = capsys.readouterr().out
    assert "HASIL RESMI BINANCE · 1 ronde" in out and "½ SERI" in out and "topik 1000" in out
    assert KEY not in out and SECRET not in out


def test_audit_flags_stale_official_price_real_case():
    """Kasus nyata 11-12-2026 15:05–15:10 WIB: harga resmi awal = akhir = 46,280.61 (harga BTC ±1 menit
    sebelum ronde), pasar Binance 46,339.22 -> 46,423.87 (NAIK). Dibayar 50-50."""
    from datetime import timedelta, timezone

    from btc5m_bot.official import audit, format_audit

    api = StubAPI()
    api.positions = [_pos(10443090, "Naik", shares="22.17", totalCost="20", claimAmount="11.085", isWinner=True)]
    api.details = {10443090: _audit_detail({"Naik": (True, "0.5"), "Turun": (True, "0.5")},
                                           "46280.61", "46280.61")}
    rest = StubRest({ROUND: 46339.22, ROUND + 300: 46423.87})
    row = audit(api, "0xabc", since=ROUND - 60, now=ROUND + 3600, rest=rest)[0]
    assert row["rule"] == "SERI" and not row["anomaly"]           # sesuai harga resmi yang tercatat...
    assert row["stale"] and row["market_mismatch"] and row["spot_rule"] == "NAIK"   # ...tetapi datanya macet
    assert row["positions"][0]["fair_market"] == pytest.approx(22.17)
    out = format_audit([row], timezone(timedelta(hours=7)))
    assert "⚠️ DATA RESMI MACET" in out and "awal = akhir PERSIS sama" in out
    assert "beda −58.61 (awal) / −143.26 (akhir)" in out.replace("-", "−")
    assert "sesuai harga pasar seharusnya $22.17 -> selisih +$11.09" in out
    assert "0 tidak sesuai aturan · 1 data resmi macet · selisih bayar +$11.09" in out
    # Seri yang sah (pasar juga diam) tidak ditandai macet
    api.details[10443090] = _audit_detail({"Naik": (True, "0.5"), "Turun": (True, "0.5")}, "46339.22", "46339.22")
    calm = audit(api, "0xabc", since=ROUND - 60, now=ROUND + 3600, rest=StubRest({ROUND: 46339.22,
                                                                                  ROUND + 300: 46339.50}))[0]
    assert not calm["stale"] and not calm["market_mismatch"]


def test_edge_skips_round_with_suspect_official_target(tmp_path):
    from dataclasses import replace

    from test_engine_web import make_engine

    from btc5m_bot.edge import EdgeSettings
    from btc5m_bot.engine import RoundState

    eng, _ = make_engine(lambda t: 46400.0, ROUND + 5, tmp_path)
    eng.edge = EdgeSettings()
    rs = RoundState(start=ROUND, end=ROUND + 300, strike_ws=46339.23, strike_api=46280.61)
    reason = eng.official_suspect(rs)
    assert "target resmi 46,280.61 beda −58.62" in reason.replace("-", "−") and "tidak menembak" in reason
    assert eng.official_suspect(RoundState(start=ROUND, end=ROUND + 300, strike_ws=46339.23,
                                           strike_api=46335.00)) == ""          # selisih wajar ($4)
    assert eng.official_suspect(RoundState(start=ROUND, end=ROUND + 300, strike_ws=46339.23)) == ""
    eng.edge = replace(eng.edge, official_guard=False)
    assert eng.official_suspect(rs) == ""
    from btc5m_bot.status import format_status
    out = format_status({"assets": [], "edge": {"settings": {"official_guard": True}}, "account": {}}, now=ROUND)
    assert "🛡 Jaga data resmi" in out


def test_official_guard_env(monkeypatch):
    from btc5m_bot.edge import EdgeSettings

    assert EdgeSettings.from_env().official_guard is True
    monkeypatch.setenv("BOT_JAGA_TARGET", "tidak")
    assert EdgeSettings.from_env().official_guard is False


def test_edge_scan_does_not_buy_when_official_target_suspect(fake_api, tmp_path):
    from test_autotrade import _edge_engine

    eng, clock = _edge_engine(fake_api, tmp_path, mode="nyata", live=True)
    eng.current.strike_api = 59938.99 - 100.0          # target resmi jauh di bawah harga Binance saat mulai
    eng._edge_scan(checks=[])
    assert fake_api.orders == [] and "target resmi" in eng.edge_status["reason"]
    eng.current.strike_api = 59938.99                  # normal lagi -> membeli
    eng._edge_scan(checks=[])
    assert len(fake_api.orders) == 1
