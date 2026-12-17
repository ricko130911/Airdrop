import json

import pandas as pd
import pytest
import requests

from probbot.__main__ import main
from probbot.backtest import BacktestConfig, run_backtest, walk_forward
from probbot.data import build_snapshots, load_snapshots
from probbot.fees import FeeSchedule
from probbot.models import MarketModel, RecalibrationModel
from probbot.polymarket import (
    HistoryFetcher, data_api_history, describe_error, iter_closed_markets, parse_market, parse_price_history,
    parse_price_points, run_fetch,
)
from probbot.synthetic import make_synthetic

H = 3600

# --- snapshots ---------------------------------------------------------------


def test_build_snapshots_uses_only_prices_before_the_snapshot():
    base = {"event_id": "e", "question": "?", "category": "sports", "volume": 5e4}
    markets = pd.DataFrame([
        {**base, "market_id": "a", "end_ts": 100 * H, "close_ts": 101 * H, "outcome": 1},
        {**base, "market_id": "b", "end_ts": 100 * H, "close_ts": 50 * H, "outcome": 0},  # closed early
        {**base, "market_id": "c", "end_ts": 100 * H, "close_ts": 100 * H, "outcome": 0},  # stale price
        {**base, "market_id": "d", "end_ts": 100 * H, "close_ts": 100 * H, "outcome": 0},  # no price
    ])
    prices = pd.DataFrame(
        [("a", 70 * H, 0.40), ("a", 75 * H, 0.55), ("a", 77 * H, 0.90), ("b", 40 * H, 0.2), ("c", 50 * H, 0.3)],
        columns=["market_id", "t", "p"],
    )
    snaps, skips = build_snapshots(markets, prices, horizon_hours=24, max_staleness_hours=12)
    assert list(snaps["market_id"]) == ["a"]
    assert snaps.iloc[0]["snapshot_ts"] == 76 * H
    assert snaps.iloc[0]["p_market"] == 0.55  # the 0.90 at 77h is in the future
    assert skips["sudah_tutup_saat_snapshot"] == 1
    assert skips["harga_basi"] == 1
    assert skips["tanpa_harga_sebelum_snapshot"] == 1


def test_load_snapshots_keeps_ids_as_text(tmp_path):
    path = tmp_path / "s.csv"
    pd.DataFrame({"market_id": ["007"], "snapshot_ts": [1], "close_ts": [2], "p_market": [0.5],
                  "outcome": [1]}).to_csv(path, index=False)
    snaps = load_snapshots(path)
    assert snaps.iloc[0]["market_id"] == "007"
    assert snaps.iloc[0]["event_id"] == "007"


# --- backtest ------------------------------------------------------------------

class SpyModel(MarketModel):
    """Fails the test if any fold is trained on an outcome that was not public yet."""

    name = "spy"

    def __init__(self, lag):
        self.lag, self.max_close, self.checked = lag, None, 0

    def fit(self, train):
        self.max_close = train["close_ts"].max() if len(train) else None
        return self

    def predict(self, rows):
        if self.max_close is not None:
            assert (rows["snapshot_ts"] >= self.max_close + self.lag).all()
            self.checked += 1
        return super().predict(rows)


def test_walk_forward_has_no_lookahead():
    cfg = BacktestConfig()
    spy = SpyModel(lag=int(cfg.resolution_lag_hours * H))
    preds = walk_forward(make_synthetic(n=3000, seed=4), spy, cfg)
    assert spy.checked > 5
    assert len(preds) > 0


def test_market_model_never_trades():
    result = run_backtest(make_synthetic(n=3000, seed=4), MarketModel(), BacktestConfig(n_boot=200))
    assert result.summary["n_trades"] == 0
    assert result.summary["verdict"] == "BELUM TERBUKTI"


def test_detects_planted_edge():
    result = run_backtest(make_synthetic(n=8000, bias=0.7, seed=5), RecalibrationModel(),
                          BacktestConfig(n_boot=300))
    s = result.summary
    assert s["brier_diff_ci"][1] < 0
    assert s["n_trades"] >= 100
    assert s["roi_ci"][0] > 0
    assert s["verdict"] == "LULUS"


def test_calibrated_market_does_not_pass():
    result = run_backtest(make_synthetic(n=8000, bias=1.0, seed=6), RecalibrationModel(),
                          BacktestConfig(n_boot=300))
    assert result.summary["verdict"] == "BELUM TERBUKTI"


def test_bankroll_accounting_and_caps():
    cfg = BacktestConfig(n_boot=100)
    result = run_backtest(make_synthetic(n=4000, bias=0.6, seed=7), RecalibrationModel(), cfg)
    trades, s = result.trades, result.summary
    assert len(trades) > 0
    assert s["final_equity"] == pytest.approx(cfg.bankroll + trades["profit"].sum())
    assert (trades["stake"] <= cfg.max_position * trades["equity_before"] + 1e-9).all()
    assert (trades["stake"] >= cfg.min_stake).all()


# --- polymarket (fixtures shaped like the official SDK's wire schemas) -----------

RAW = {
    "id": "12345",
    "question": "Will it rain in Jakarta tomorrow?",
    "conditionId": "0xabc",
    "startDate": "2025-05-01T00:00:00Z",
    "endDate": "2025-05-10T12:00:00Z",
    "closedTime": "2025-05-10 13:05:00+00",  # Postgres text, as Gamma sends it
    "outcomes": "[\"Yes\", \"No\"]",
    "outcomePrices": "[\"1\", \"0\"]",
    "clobTokenIds": "[\"111\", \"222\"]",
    "volumeNum": 25000.5,
    "category": "Weather",
    "events": [{"id": 999, "title": "Jakarta weather"}],
    "version": "v1",
    "umaResolutionStatus": "resolved",
    "feesEnabled": True,
    "feeType": "taker",
    "feeSchedule": {"exponent": 1, "rate": "0.03", "takerOnly": True, "rebateRate": "0.2"},
}


def test_parse_resolved_market():
    rec, reason = parse_market(RAW)
    assert reason == "ok"
    assert rec["outcome"] == 1 and rec["token_id"] == "111" and rec["yes_label"] == "Yes"
    assert rec["event_id"] == "999" and rec["category"] == "weather"
    assert rec["end_ts"] == int(pd.Timestamp("2025-05-10T12:00:00Z").timestamp())
    assert rec["close_ts"] == int(pd.Timestamp("2025-05-10T13:05:00Z").timestamp())
    assert (rec["version"], rec["fees_enabled"], rec["fee_rate"], rec["fee_exponent"]) == ("v1", 1, 0.03, 1.0)

    rec_no, _ = parse_market({**RAW, "outcomePrices": ["0", "1"]})  # list instead of JSON text
    assert rec_no["outcome"] == 0
    rec_str, _ = parse_market({**RAW, "volumeNum": "1234.5"})  # decimal string
    assert rec_str["volume"] == 1234.5


def test_parse_v2_market_uses_position_ids():
    v2 = {**RAW, "version": "v2", "clobTokenIds": None, "positionIds": "[\"9001\", \"9002\"]",
          "umaResolutionStatus": None, "resolutionStatus": "resolved"}
    rec, reason = parse_market(v2)
    assert reason == "ok" and rec["token_id"] == "9001" and rec["version"] == "v2"


def test_parse_fee_variants():
    legacy, _ = parse_market({**RAW, "feeSchedule": None, "feeRate": "0.25", "feeExponent": 2})
    assert (legacy["fee_rate"], legacy["fee_exponent"]) == (0.25, 2.0)
    off, _ = parse_market({**RAW, "feesEnabled": False})
    assert off["fees_enabled"] == 0
    bare = {k: v for k, v in RAW.items() if not k.startswith("fee")}
    none, _ = parse_market(bare)
    assert none["fees_enabled"] is None and none["fee_rate"] is None


def test_parse_skips_unusable_markets():
    assert parse_market({**RAW, "outcomePrices": "[\"0.5\", \"0.5\"]"}) == (None, "belum_resolve_atau_50_50")
    three = {**RAW, "outcomes": "[\"A\", \"B\", \"C\"]"}
    assert parse_market(three) == (None, "bukan_biner")
    assert parse_market({**RAW, "endDate": None}) == (None, "tanpa_end_date")
    assert parse_market({**RAW, "clobTokenIds": None}) == (None, "tanpa_token")
    assert parse_market({**RAW, "umaResolutionStatus": "proposed"}) == (None, "resolusi_belum_final")
    assert parse_market({**RAW, "resolutionStatus": "active"}) == (None, "resolusi_belum_final")
    rec, _ = parse_market({**RAW, "closedTime": None})
    assert rec["close_ts"] == rec["end_ts"]


def test_parse_price_history_both_shapes():
    legacy = {"history": [{"t": 2, "p": "0.5"}, {"t": 1, "p": 0.4}, {"bad": 1}]}
    assert parse_price_history(legacy) == [(1, 0.4), (2, 0.5)]
    data_api = {"data": [{"timestamp": 1_700_000_000, "price": "0.61", "resolution_seconds": 3600},
                         {"timestamp": 1_699_990_000_000, "price": 0.6, "resolution_seconds": 0},
                         {"timestamp": 1_700_000_100, "price": "7", "resolution_seconds": 0}],
                "pagination": {"limit": 10000, "offset": 0, "has_more": False, "next_cursor": None}}
    assert parse_price_points(data_api) == [(1_699_990_000, 0.6, 0), (1_700_000_000, 0.61, 3600)]
    # an hourly point is only known once its hour is over; a tick (0) is known at once
    assert parse_price_history(data_api) == [(1_699_990_000, 0.6), (1_700_003_600, 0.61)]
    assert parse_price_points(legacy)[0] == (1, 0.4, None)
    assert parse_price_history({}) == [] == parse_price_history(None)


def http_error(url, status):
    resp = requests.Response()
    resp.status_code, resp.url, resp._content = status, url, b'{"error": "nope"}'
    return requests.HTTPError(f"{status} for {url}", response=resp)


def test_describe_error_is_short_and_names_the_host():
    url = "https://gamma-api.polymarket.com/markets/keyset?closed=true"
    req = requests.Request("GET", url).prepare()
    dns = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='gamma-api.polymarket.com', port=443): Max retries exceeded "
        "(Caused by NameResolutionError(\"Failed to resolve\"))", request=req)
    assert describe_error(dns) == ("tidak bisa terhubung ke gamma-api.polymarket.com (NameResolutionError); "
                                   "cek internet/DNS VPS")
    slow = requests.exceptions.ConnectTimeout("timed out", request=req)  # also a ConnectionError
    assert describe_error(slow).startswith("gamma-api.polymarket.com tidak menjawab tepat waktu")
    ssl = requests.exceptions.SSLError("certificate verify failed", request=req)
    assert "SSL" in describe_error(ssl) and "date" in describe_error(ssl)
    assert describe_error(requests.exceptions.ConnectionError("boom")).startswith(
        "tidak bisa terhubung ke server Polymarket (ConnectionError)")

    page = http_error(url, 403)
    page.response._content = b"<!DOCTYPE html><html>blocked</html>"
    assert describe_error(page) == "HTTP 403 (akses ditolak server)"  # no HTML soup on the screen
    assert describe_error(http_error(url, 503)) == "HTTP 503 (server sedang bermasalah): nope"
    assert describe_error(http_error(url, 418)) == "HTTP 418: nope"
    retired = http_error(url, 410)
    retired.response._content = (b'{"error":"CLOB price history has been retired",'
                                 b'"migration":"https://data-api.polymarket.com/v2/prices-history"}')
    assert describe_error(retired) == "HTTP 410 (sudah dipensiunkan): CLOB price history has been retired"
    plain = http_error(url, 429)
    plain.response._content = b"slow down"
    assert describe_error(plain) == "HTTP 429 (terlalu banyak permintaan): slow down"
    assert describe_error(ValueError("x")) == "ValueError: x"


class FakeClient:
    """Answers like the official endpoints and records every call.

    ``gone`` lists paths that answer 404 and ``fail`` maps paths to other error
    statuses; ``reject(path, params)`` returning True makes a call answer 400;
    ``points(start, end)`` gives the price points of one token; ``history_page``
    splits Data API answers into pages. With ``hourly=False`` an explicit
    ``bucket_seconds`` gets an empty series (resolution not available), and the
    server's automatic resolution is ``auto_resolution``.
    """

    def __init__(self, markets, page_size=2, gone=(), reject=None, points=None, history_page=10_000,
                 fail=None, hourly=True, auto_resolution=43_200):
        self.markets, self.page_size, self.gone = markets, page_size, set(gone)
        self.fail = dict(fail or {})
        self.reject = reject or (lambda path, params: False)
        self.points = points or (lambda lo, hi: [(hi - 30 * H, 0.6), (hi - 25 * H, 0.65)])
        self.history_page, self.calls = history_page, []
        self.hourly, self.auto_resolution = hourly, auto_resolution

    def paths(self, path):
        return [params for p, params in self.calls if p == path]

    def get_json(self, url, params=None):
        params = dict(params or {})
        path = url.split(".polymarket.com", 1)[1]
        self.calls.append((path, params))
        if path in self.gone:
            raise http_error(url, 404)
        if path in self.fail:
            raise http_error(url, self.fail[path])
        if self.reject(path, params):
            raise http_error(url, 400)
        if path == "/markets/keyset":
            start = int(params.get("after_cursor") or 0)
            stop = start + self.page_size
            more = {"next_cursor": str(stop)} if stop < len(self.markets) else {}
            return {"markets": self.markets[start:stop], **more}
        if path == "/markets":
            return self.markets[params["offset"]:params["offset"] + self.page_size]
        if path == "/v2/prices-history":
            bucket = params.get("bucket_seconds")
            pts = [(t, p) for t, p in self.points(params["start"], params["end"])
                   if params["start"] <= t <= params["end"]]
            if bucket and not self.hourly:
                pts = []  # "an explicit bucket ... may produce an empty series"
            res = bucket or self.auto_resolution
            offset = int(params.get("cursor") or 0)
            page = pts[offset:offset + self.history_page]
            more = offset + self.history_page < len(pts)
            return {"data": [{"timestamp": t, "price": str(p), "resolution_seconds": res} for t, p in page],
                    "pagination": {"limit": params["limit"], "offset": offset, "has_more": more,
                                   "next_cursor": str(offset + self.history_page) if more else None}}
        if path == "/prices-history":
            hi = params.get("endTs", 10 ** 10)
            return {"history": [{"t": t, "p": p} for t, p in self.points(params.get("startTs", 0), hi)]}
        if path.startswith("/clob-markets/"):
            return {"fd": {"r": 0.03, "e": 1}, "mts": 0.01, "t": [{"t": "111", "o": "Yes"}, {"t": "222", "o": "No"}]}
        raise AssertionError(f"unexpected call {path}")


def markets_named(*ids):
    return [{**RAW, "id": i, "clobTokenIds": f"[\"t{i}\", \"n{i}\"]"} for i in ids]


def test_keyset_listing_follows_cursor_with_official_params():
    client = FakeClient(markets_named("1", "2", "3", "4", "5"), page_size=2)
    got = [m["id"] for m in iter_closed_markets(client, "2025-05-01", "2025-05-31", 10_000)]
    assert got == ["1", "2", "3", "4", "5"]
    calls = client.paths("/markets/keyset")
    assert len(calls) == 3 and not client.paths("/markets")
    first = calls[0]
    assert first["closed"] == "true" and first["version"] == ["v1", "v2"]
    assert first["end_date_min"] == "2025-05-01T00:00:00Z" and first["end_date_max"] == "2025-05-31T23:59:59Z"
    assert first["volume_num_min"] == 10_000 and first["order"] == "volumeNum" and first["ascending"] == "false"
    assert "after_cursor" not in first and [c["after_cursor"] for c in calls[1:]] == ["2", "4"]


def test_listing_falls_back_step_by_step():
    no_version = FakeClient(markets_named("1"), reject=lambda path, params: "version" in params)
    assert [m["id"] for m in iter_closed_markets(no_version, "2025-05-01", "2025-05-31", 1)] == ["1"]
    assert "version" not in no_version.paths("/markets/keyset")[-1]

    no_order = FakeClient(markets_named("1"), reject=lambda path, params: "order" in params)
    assert [m["id"] for m in iter_closed_markets(no_order, "2025-05-01", "2025-05-31", 1)] == ["1"]

    legacy = FakeClient(markets_named("1", "2", "3"), gone={"/markets/keyset"})
    assert [m["id"] for m in iter_closed_markets(legacy, "2025-05-01", "2025-05-31", 1)] == ["1", "2", "3"]
    assert [c["offset"] for c in legacy.paths("/markets")] == [0, 2, 3]

    broken = FakeClient(markets_named("1"), gone={"/markets/keyset", "/markets"})
    with pytest.raises(requests.HTTPError):
        list(iter_closed_markets(broken, "2025-05-01", "2025-05-31", 1))


def test_data_api_history_splits_windows_and_follows_pages():
    end = 1_750_000_000
    start = end - 30 * 86_400
    hourly = lambda lo, hi: [(t, 0.5) for t in range(start, end + 1, 3600)]  # noqa: E731
    client = FakeClient([], points=hourly, history_page=100)
    history, resolution = data_api_history(client, "t1", start, end)
    assert [t for t, _ in history] == [t + 3600 for t in range(start, end + 1, 3600)] and resolution == 3600
    calls = client.paths("/v2/prices-history")
    assert all(c["bucket_seconds"] == 3600 for c in calls)
    windows = sorted({(c["start"], c["end"]) for c in calls})
    assert len(windows) == 3 and all(hi - lo <= 15 * 86_400 for lo, hi in windows)
    assert windows[0][0] == start and windows[-1][1] == end
    assert all(b[0] == a[1] + 1 for a, b in zip(windows, windows[1:]))  # no gaps, no overlap
    assert any("cursor" in c for c in calls) and all(c["token_id"] == "t1" for c in calls)


def test_history_falls_back_to_clob_and_stops_asking_data_api():
    logs = []
    client = FakeClient([], gone={"/v2/prices-history"})
    fetcher = HistoryFetcher(client, log=logs.append)
    end = 1_750_000_000
    assert fetcher.fetch("t1", end - 86_400 * 3, end) == [(end - 30 * H, 0.6), (end - 25 * H, 0.65)]
    assert fetcher.fetch("t2", end - 86_400 * 3, end)
    assert fetcher.fetch("t3", end - 86_400 * 3, end)
    assert len(client.paths("/v2/prices-history")) == 2  # two 404s before any answer: not asked again
    assert fetcher.sources == {"clob": 3} and any("data-api" in line for line in logs)
    assert fetcher.fetch("t4", end, end - 10) == [] and fetcher.sources["jendela_kosong"] == 1


def test_one_unknown_token_does_not_stop_a_working_data_api():
    class OneUnknown(FakeClient):
        def get_json(self, url, params=None):
            if (params or {}).get("token_id") == "unknown":
                self.calls.append(("/v2/prices-history", dict(params)))
                raise http_error(url, 404)
            return super().get_json(url, params)

    client = OneUnknown([], fail={"/prices-history": 410})
    fetcher = HistoryFetcher(client)
    end = 1_750_000_000
    assert fetcher.fetch("t1", end - 3 * 86_400, end)
    for _ in range(3):
        with pytest.raises(requests.HTTPError) as err:
            fetcher.fetch("unknown", end - 3 * 86_400, end)
        assert http_status_of(err.value) == 404  # the token's own error is reported
    assert fetcher.use_data_api and fetcher.fetch("t2", end - 3 * 86_400, end)
    assert len(client.paths("/prices-history")) == 1  # the retired CLOB endpoint was asked once


def test_history_uses_server_resolution_when_hourly_is_missing_or_refused():
    end = 1_750_000_000
    coarse = FakeClient([], hourly=False, auto_resolution=43_200)
    history, resolution = data_api_history(coarse, "t1", end - 3 * 86_400, end)
    assert resolution == 43_200 and history == [(end - 30 * H + 12 * H, 0.6), (end - 25 * H + 12 * H, 0.65)]
    asked = [c.get("bucket_seconds") for c in coarse.paths("/v2/prices-history")]
    assert asked == [3600, None]  # hourly first, then the server's choice

    refused = FakeClient([], reject=lambda path, params: "bucket_seconds" in params, auto_resolution=600)
    history, resolution = data_api_history(refused, "t1", end - 3 * 86_400, end)
    assert resolution == 600 and len(history) == 2


def test_price_is_not_known_before_its_window_ends():
    """A point whose hour runs past the snapshot moment must not be used for it."""
    markets = pd.DataFrame([{"market_id": "a", "event_id": "e", "question": "?", "category": "x",
                             "volume": 5e4, "end_ts": 100 * H, "close_ts": 100 * H, "outcome": 1}])
    client = FakeClient([], points=lambda lo, hi: [(74 * H, 0.40), (75 * H + 1800, 0.95)])
    history, _ = data_api_history(client, "a", 60 * H, 100 * H)
    prices = pd.DataFrame([("a", t, p) for t, p in history], columns=["market_id", "t", "p"])
    snaps, _ = build_snapshots(markets, prices, horizon_hours=24)  # snapshot at 76h
    assert snaps.iloc[0]["p_market"] == 0.40  # the 0.95 hour only ends at 76.5h


def test_history_treats_empty_as_final_and_retired_clob_as_gone():
    logs = []
    end = 1_750_000_000
    empty = FakeClient([], points=lambda lo, hi: [])
    fetcher = HistoryFetcher(empty, log=logs.append)
    assert fetcher.fetch("t1", end - 86_400, end) == []
    assert fetcher.sources == {"kosong": 1} and not empty.paths("/prices-history")

    flaky = FakeClient([], fail={"/v2/prices-history": 503, "/prices-history": 410})
    fetcher = HistoryFetcher(flaky, log=logs.append)
    with pytest.raises(requests.HTTPError) as err:
        fetcher.fetch("t1", end - 86_400, end)
    assert http_status_of(err.value) == 503  # the Data API's own error, not the CLOB's 410
    assert not fetcher.use_clob and any("CLOB tidak dipakai lagi" in line for line in logs)
    with pytest.raises(requests.HTTPError):
        fetcher.fetch("t2", end - 86_400, end)
    assert len(flaky.paths("/prices-history")) == 1  # the retired endpoint is asked only once
    assert fetcher.use_data_api  # a 503 is temporary: keep using the Data API


def http_status_of(exc):
    return exc.response.status_code


def test_fetch_moves_old_format_aside_and_reports_resolution(tmp_path):
    (tmp_path / "prices.csv").write_text("market_id,t,p\n12345,1,0.5\n")
    (tmp_path / "fetched.txt").write_text("12345\n")
    logs = []
    client = FakeClient([RAW])
    summary = run_fetch(tmp_path, "2025-05-01", "2025-05-31", client=client, log=logs.append)
    assert (tmp_path / "format.txt").read_text().strip() == "2"
    assert len(list(tmp_path.glob("prices.lama-*.csv"))) == 1 and len(list(tmp_path.glob("fetched.lama-*.txt"))) == 1
    assert summary["fetched"] == 1 and len(client.paths("/v2/prices-history")) == 1  # downloaded again
    assert summary["resolutions"] == {3600: 1}
    assert any("versi lama" in line for line in logs) and any("resolusi riwayat harga" in line for line in logs)

    run_fetch(tmp_path, "2025-05-01", "2025-05-31", client=client, log=logs.append)
    assert len(list(tmp_path.glob("prices.lama-*.csv"))) == 1  # current format: nothing moved again


def test_fetch_then_snapshots_end_to_end(tmp_path):
    second = {**RAW, "id": "777", "outcomePrices": "[\"0\", \"1\"]", "clobTokenIds": "[\"333\", \"444\"]",
              "feesEnabled": False}
    short = {**RAW, "id": "888", "startDate": "2025-05-10T00:00:00Z"}  # 12h market: filtered out
    client = FakeClient([RAW, second, short])
    summary = run_fetch(tmp_path, "2025-05-01", "2025-05-31", client=client, log=lambda *_: None)
    assert summary["markets"] == 2 and summary["skips"] == {"durasi_terlalu_pendek": 1}
    assert summary["sources"] == {"data-api": 2}
    assert summary["fees"] == {"resmi": 1, "fee_nonaktif": 1}
    assert len(client.paths("/v2/prices-history")) == 2 and not client.paths("/prices-history")

    run_fetch(tmp_path, "2025-05-01", "2025-05-31", client=client, log=lambda *_: None)
    assert len(client.paths("/v2/prices-history")) == 2  # resumed: nothing fetched twice

    with pytest.raises(ValueError):
        run_fetch(tmp_path, "2025-31-01", "2025-05-31", client=client, log=lambda *_: None)

    markets = pd.read_csv(tmp_path / "markets.csv", dtype={"market_id": str, "event_id": str})
    prices = pd.read_csv(tmp_path / "prices.csv", dtype={"market_id": str})
    assert len(prices) == 4
    snaps, _ = build_snapshots(markets, prices, horizon_hours=24)
    assert sorted(snaps["market_id"]) == ["12345", "777"]
    assert set(snaps["p_market"]) == {0.65}
    fees = snaps.set_index("market_id")
    assert fees.loc["12345", "fee_rate"] == 0.03 and fees.loc["12345", "fees_enabled"] == 1
    assert fees.loc["777", "fees_enabled"] == 0


def test_backtest_uses_official_fee_columns():
    snaps = make_synthetic(n=4000, bias=0.6, seed=7)
    cfg = BacktestConfig(n_boot=100, fees=FeeSchedule(default=0.9, categories={}))
    fallback = run_backtest(snaps, RecalibrationModel(), cfg)
    official = run_backtest(snaps.assign(fees_enabled=1, fee_rate=0.0, fee_exponent=1.0),
                            RecalibrationModel(), cfg)
    assert official.summary["fee_official_rows"] == official.summary["n_eval"] > 0
    assert fallback.summary["fee_official_rows"] == 0
    assert (official.trades["fee_per_share"] == 0).all() and (official.trades["fee_source"] == "resmi").all()
    assert official.summary["n_trades"] > fallback.summary["n_trades"]


# --- probbot cek (live API check) ------------------------------------------------

def check_markets(n=10):
    return [{**RAW, "id": str(i), "clobTokenIds": f"[\"y{i}\", \"n{i}\"]", "volumeNum": 90_000 - i,
             "conditionId": f"0x{i:064x}"} for i in range(n)]


def run_check(client):
    from probbot.check import run_checks

    return {c.name: c for c in run_checks(client, since="2025-05-01", until="2025-05-31")}


def test_check_passes_when_everything_matches():
    from probbot.check import PASS, ready

    client = FakeClient(check_markets(), page_size=100,
                        points=lambda lo, hi: [(hi - 80 * H, 0.55), (hi - 30 * H, 0.6), (hi - 25 * H, 0.65)])
    checks = run_check(client)
    assert {name: c.state for name, c in checks.items()} == {
        "Daftar pasar (Gamma)": PASS, "Baca data pasar": PASS, "Jadwal fee per pasar": PASS,
        "Fee Gamma = fee order CLOB": PASS, "Riwayat harga (Data API, resmi)": PASS,
        "Token YES cocok dengan hasil": PASS, "Snapshot 24 & 72 jam": PASS,
    }
    assert ready(list(checks.values()))
    assert "keyset v1+v2" in checks["Daftar pasar (Gamma)"].detail
    assert "0.03^1" in checks["Jadwal fee per pasar"].detail
    assert checks["Riwayat harga (Data API, resmi)"].detail == "8/8 pasar ada data; resolusi 60 menit (8 pasar)"
    history_calls = client.paths("/v2/prices-history")
    assert all(c["bucket_seconds"] == 3600 and c["end"] - c["start"] == 10 * 86_400 for c in history_calls)
    assert not client.paths("/prices-history")  # the retired CLOB endpoint is not needed


def test_check_warns_about_coarse_history_but_stays_ready():
    from probbot.check import WARN, ready

    every_12h = lambda lo, hi: [(t, 0.6) for t in range(lo, hi, 12 * H)]  # noqa: E731
    checks = run_check(FakeClient(check_markets(), page_size=100, hourly=False, auto_resolution=43_200,
                                  points=every_12h))
    history = checks["Riwayat harga (Data API, resmi)"]
    assert history.state == WARN and "720 menit (8 pasar); 8 lebih kasar" in history.detail
    assert ready(list(checks.values()))


def test_check_catches_inverted_yes_token():
    from probbot.check import FAIL, first_problem, ready

    checks = run_check(FakeClient(check_markets(), page_size=100,
                                  points=lambda lo, hi: [(hi - 30 * H, 0.2), (hi - 25 * H, 0.1)]))
    assert checks["Token YES cocok dengan hasil"].state == FAIL
    assert not ready(list(checks.values()))
    assert first_problem(list(checks.values())).startswith("Token YES")


def test_check_uses_fallbacks_without_failing():
    from probbot.check import WARN, ready

    client = FakeClient(check_markets(), page_size=100, gone={"/v2/prices-history"},
                        reject=lambda path, params: "version" in params)
    checks = run_check(client)
    assert checks["Daftar pasar (Gamma)"].state == WARN and "cadangan" in checks["Daftar pasar (Gamma)"].detail
    assert checks["Riwayat harga (Data API, resmi)"].state == WARN  # CLOB still delivers
    assert "lewat cadangan CLOB" in checks["Riwayat harga (Data API, resmi)"].detail
    assert "Riwayat harga (CLOB, cadangan)" not in checks
    assert ready(list(checks.values()))


def test_check_rejects_bad_dates_without_calling_the_api():
    from probbot.check import run_checks

    client = FakeClient(check_markets())
    checks = run_checks(client, since="2025-13-01", until="2025-05-31")
    assert [c.name for c in checks] == ["Tanggal"] and not client.calls
    assert main(["cek", "--since", "2025-06-01", "--until", "2025-01-01"]) == 1


def test_repeated_cursors_do_not_loop():
    class StuckClient(FakeClient):
        def get_json(self, url, params=None):
            self.calls.append((url.split(".polymarket.com", 1)[1], dict(params or {})))
            if url.endswith("/markets/keyset"):
                return {"markets": [{**RAW, "id": str(len(self.calls))}], "next_cursor": "same"}
            return {"data": [{"timestamp": 1_700_000_000, "price": "0.5", "resolution_seconds": 0}],
                    "pagination": {"limit": 10, "offset": 0, "has_more": True, "next_cursor": "same"}}

    client = StuckClient([])
    assert len(list(iter_closed_markets(client, "2025-05-01", "2025-05-31", 1))) == 2
    assert data_api_history(client, "t", 1_699_999_000, 1_700_001_000) == ([(1_700_000_000, 0.5)], 0)
    assert len(client.calls) == 4  # two keyset pages, two history pages, then stop


def test_check_fails_clearly_when_polymarket_is_unreachable():
    from probbot.check import ready

    checks = run_check(FakeClient(check_markets(), gone={"/markets/keyset", "/markets"}))
    assert list(checks) == ["Daftar pasar (Gamma)"]
    assert "HTTP 404" in checks["Daftar pasar (Gamma)"].detail
    assert not ready(list(checks.values()))

    both_down = FakeClient(check_markets(), page_size=100, gone={"/v2/prices-history", "/prices-history"})
    checks = run_check(both_down)
    assert not ready(list(checks.values()))
    assert checks["Riwayat harga (Data API, resmi)"].critical
    assert checks["Riwayat harga (Data API, resmi)"].state == "gagal"
    assert "Token YES cocok dengan hasil" not in checks


# --- CLI -----------------------------------------------------------------------

def test_cli_backtest_writes_report(tmp_path, capsys):
    path = tmp_path / "snaps.csv"
    make_synthetic(n=3000, bias=0.7, seed=8).to_csv(path, index=False)
    out = tmp_path / "hasil"
    assert main(["backtest", "--snapshots", str(path), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "VERDICT" in printed and "Brier" in printed
    summary = json.loads((out / "ringkasan.json").read_text())
    assert summary["model"] == "recalib"
    assert (out / "laporan.txt").exists() and (out / "trades.csv").exists()
