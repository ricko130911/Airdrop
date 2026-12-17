import json

import numpy as np
import pandas as pd
import pytest

from probbot.__main__ import main
from probbot.backtest import BacktestConfig, run_backtest, walk_forward
from probbot.data import build_snapshots, load_snapshots
from probbot.models import MarketModel, RecalibrationModel
from probbot.polymarket import parse_market, parse_price_history, run_fetch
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


# --- polymarket parsing (fixtures shaped like the public Gamma/CLOB APIs) ------

RAW = {
    "id": "12345",
    "question": "Will it rain in Jakarta tomorrow?",
    "conditionId": "0xabc",
    "startDate": "2025-05-01T00:00:00Z",
    "endDate": "2025-05-10T12:00:00Z",
    "closedTime": "2025-05-10 13:05:00+00",
    "outcomes": "[\"Yes\", \"No\"]",
    "outcomePrices": "[\"1\", \"0\"]",
    "clobTokenIds": "[\"111\", \"222\"]",
    "volumeNum": 25000.5,
    "category": "Weather",
    "events": [{"id": 999, "title": "Jakarta weather"}],
}


def test_parse_resolved_market():
    rec, reason = parse_market(RAW)
    assert reason == "ok"
    assert rec["outcome"] == 1 and rec["token_id"] == "111" and rec["yes_label"] == "Yes"
    assert rec["event_id"] == "999" and rec["category"] == "weather"
    assert rec["end_ts"] == int(pd.Timestamp("2025-05-10T12:00:00Z").timestamp())
    assert rec["close_ts"] == int(pd.Timestamp("2025-05-10T13:05:00Z").timestamp())

    rec_no, _ = parse_market({**RAW, "outcomePrices": ["0", "1"]})  # list instead of JSON text
    assert rec_no["outcome"] == 0


def test_parse_skips_unusable_markets():
    assert parse_market({**RAW, "outcomePrices": "[\"0.5\", \"0.5\"]"}) == (None, "belum_resolve_atau_50_50")
    three = {**RAW, "outcomes": "[\"A\", \"B\", \"C\"]"}
    assert parse_market(three) == (None, "bukan_biner")
    assert parse_market({**RAW, "endDate": None}) == (None, "tanpa_end_date")
    rec, _ = parse_market({**RAW, "closedTime": None})
    assert rec["close_ts"] == rec["end_ts"]


def test_parse_price_history():
    payload = {"history": [{"t": 2, "p": "0.5"}, {"t": 1, "p": 0.4}, {"bad": 1}]}
    assert parse_price_history(payload) == [(1, 0.4), (2, 0.5)]
    assert parse_price_history({}) == []


class FakeClient:
    """Answers like the public APIs; counts price-history calls."""

    def __init__(self, markets):
        self.markets, self.history_calls = markets, 0

    def get_json(self, url, params=None):
        if url.endswith("/markets"):
            return self.markets if params["offset"] == 0 else []
        self.history_calls += 1
        end = params["endTs"]
        return {"history": [{"t": end - 30 * H, "p": 0.6}, {"t": end - 25 * H, "p": 0.65}]}


def test_fetch_then_snapshots_end_to_end(tmp_path):
    second = {**RAW, "id": "777", "outcomePrices": "[\"0\", \"1\"]", "clobTokenIds": "[\"333\", \"444\"]"}
    short = {**RAW, "id": "888", "startDate": "2025-05-10T00:00:00Z"}  # 12h market: filtered out
    client = FakeClient([RAW, second, short])
    summary = run_fetch(tmp_path, "2025-05-01", "2025-05-31", client=client, log=lambda *_: None)
    assert summary["markets"] == 2 and summary["skips"] == {"durasi_terlalu_pendek": 1}
    assert client.history_calls == 2

    run_fetch(tmp_path, "2025-05-01", "2025-05-31", client=client, log=lambda *_: None)
    assert client.history_calls == 2  # resumed: nothing fetched twice

    with pytest.raises(ValueError):
        run_fetch(tmp_path, "2025-31-01", "2025-05-31", client=client, log=lambda *_: None)

    markets = pd.read_csv(tmp_path / "markets.csv", dtype={"market_id": str, "event_id": str})
    prices = pd.read_csv(tmp_path / "prices.csv", dtype={"market_id": str})
    assert len(prices) == 4
    snaps, _ = build_snapshots(markets, prices, horizon_hours=24)
    assert sorted(snaps["market_id"]) == ["12345", "777"]
    assert set(snaps["p_market"]) == {0.65}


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
