import numpy as np
import pandas as pd
import pytest

from probbot.edge import CostModel, evaluate
from probbot.fees import FeeSchedule, fee_terms, official_schedule, taker_fee_per_share
from probbot.kelly import kelly_fraction, stake_size
from probbot.metrics import bootstrap_ratio_ci, brier, calibration_table, log_loss
from probbot.models import BinnedModel, ColumnModel, MarketModel, RecalibrationModel, make_model
from probbot.synthetic import make_synthetic


# --- fees -------------------------------------------------------------------

def test_fee_matches_formula():
    assert 100 * taker_fee_per_share(0.5, 0.05) == pytest.approx(1.25)
    assert 100 * taker_fee_per_share(0.95, 0.05) == pytest.approx(0.2375)


def test_fee_symmetric_and_zero_at_bounds():
    assert taker_fee_per_share(0.3, 0.05) == pytest.approx(taker_fee_per_share(0.7, 0.05))
    assert taker_fee_per_share(0.0, 0.05) == 0 == taker_fee_per_share(1.0, 0.05)
    with pytest.raises(ValueError):
        taker_fee_per_share(1.2, 0.05)


def test_fee_schedule_lookup(tmp_path):
    default = FeeSchedule()
    assert default.rate_for("Geopolitics") == 0.0
    assert default.rate_for("sports") == default.rate_for(None) == 0.05
    path = tmp_path / "fees.json"
    path.write_text('{"_catatan": "x", "default": 0.04, "categories": {"Crypto": 0.01}}')
    custom = FeeSchedule.from_json(path)
    assert custom.rate_for("crypto") == 0.01
    assert custom.rate_for("weather") == 0.04
    assert custom.exponent == 1.0
    path.write_text('{"default": 0.04, "exponent": 2}')
    assert FeeSchedule.from_json(path).exponent == 2.0


def test_fee_matches_official_client_formula():
    # @polymarket/client adjustBuyAmountForFees: rate * (p * (1 - p)) ** exponent per share
    assert taker_fee_per_share(0.5, 0.25, 2) == pytest.approx(0.25 * 0.0625)
    assert taker_fee_per_share(0.2, 0.03, 1) == pytest.approx(0.03 * 0.16)
    assert taker_fee_per_share(0.2, 0.03, 0) == pytest.approx(0.03)


def test_official_schedule_validation():
    assert official_schedule("0.03", 1) == (0.03, 1.0)  # decimal strings, as Gamma sends them
    assert official_schedule(0.25, None) == (0.25, 1.0)
    assert official_schedule(None, 1) is None
    assert official_schedule("abc", 1) is None
    assert official_schedule(5, 1) is None  # not a plausible coefficient
    assert official_schedule(float("nan"), 1) is None


def test_fee_terms_prefers_enabled_official_schedule():
    fallback = FeeSchedule(default=0.05, categories={"geopolitics": 0.0}, exponent=1.0)
    assert fee_terms(fallback, "sports", True, "0.02", 2) == (0.02, 2.0, True)
    assert fee_terms(fallback, "sports", 1.0, 0.02, 2.0) == (0.02, 2.0, True)  # as read back from CSV
    assert fee_terms(fallback, "sports", False, 0.02, 2) == (0.05, 1.0, False)  # fee-free then: be conservative
    assert fee_terms(fallback, "geopolitics", None, None, None) == (0.0, 1.0, False)
    assert fee_terms(fallback, "", float("nan"), float("nan"), float("nan")) == (0.05, 1.0, False)
    assert fee_terms(fallback, "", True, None, None) == (0.05, 1.0, False)  # enabled but no schedule


# --- kelly ------------------------------------------------------------------

def test_kelly_fraction():
    assert kelly_fraction(0.6, 0.5) == pytest.approx(0.2)
    assert kelly_fraction(0.5, 0.5) == 0 == kelly_fraction(0.4, 0.5)
    assert kelly_fraction(0.9, 0.0) == 0 == kelly_fraction(0.9, 1.0)


def test_stake_size_fraction_and_cap():
    assert stake_size(1000, 0.6, 0.5, fraction=0.25, max_fraction=0.5) == pytest.approx(50)
    assert stake_size(1000, 0.9, 0.5, fraction=1.0, max_fraction=0.05) == pytest.approx(50)
    assert stake_size(0, 0.9, 0.5) == 0


# --- edge -------------------------------------------------------------------

COSTS = CostModel(slippage=0.01, safety_margin=0.02)


def test_no_trade_when_model_agrees_with_market():
    assert evaluate(0.4, 0.4, 0.05, COSTS) is None


def test_yes_signal_accounts_for_slippage_and_fee():
    sig = evaluate(0.60, 0.50, 0.05, COSTS)
    assert sig.side == "YES"
    assert sig.buy_price == pytest.approx(0.51)
    assert sig.fee_per_share == pytest.approx(0.05 * 0.51 * 0.49)
    assert sig.edge == pytest.approx(0.60 - 0.51 - 0.05 * 0.51 * 0.49)


def test_signal_uses_market_fee_exponent():
    sig = evaluate(0.60, 0.50, 0.25, COSTS, fee_exponent=2)
    assert sig.fee_per_share == pytest.approx(0.25 * (0.51 * 0.49) ** 2)


def test_no_signal_when_yes_overpriced():
    sig = evaluate(0.05, 0.15, 0.05, COSTS)
    assert sig.side == "NO"
    assert sig.prob_win == pytest.approx(0.95)
    assert sig.buy_price == pytest.approx(0.86)


def test_margin_blocks_small_edges():
    assert evaluate(0.53, 0.50, 0.05, COSTS) is None


def test_cannot_buy_near_one():
    assert evaluate(1.0, 0.985, 0.0, CostModel(slippage=0.01, safety_margin=0.0)) is None


# --- metrics ----------------------------------------------------------------

def test_brier_and_log_loss():
    assert brier([1.0, 0.0], [1, 0]) == 0
    assert brier([0.5, 0.5], [1, 0]) == 0.25
    assert log_loss([0.5], [1]) == pytest.approx(np.log(2))


def test_calibration_table_counts():
    table = calibration_table([0.02, 0.03, 0.5, 0.97, 1.0], [0, 1, 1, 1, 1])
    assert table["n"].sum() == 5
    assert table.iloc[0]["n"] == 2 and table.iloc[0]["hit_rate"] == 0.5
    assert table.iloc[-1]["n"] == 2  # 1.0 lands in the last bucket


def test_bootstrap_ci_brackets_mean():
    x = np.random.default_rng(0).normal(1.0, 1.0, 2000)
    lo, hi = bootstrap_ratio_ci(x, np.ones_like(x), n_boot=500, seed=1)
    assert lo < x.mean() < hi
    assert hi - lo < 0.2


def test_cluster_bootstrap_is_wider_for_correlated_rows():
    rng = np.random.default_rng(2)
    values = np.repeat(rng.normal(0, 1, 100), 20)  # 100 independent groups of 20 copies
    groups = np.repeat(np.arange(100), 20)
    ones = np.ones_like(values)
    lo_c, hi_c = bootstrap_ratio_ci(values, ones, groups, n_boot=500)
    lo_i, hi_i = bootstrap_ratio_ci(values, ones, None, n_boot=500)
    assert hi_c - lo_c > 2 * (hi_i - lo_i)


# --- models -----------------------------------------------------------------

def test_recalibration_recovers_planted_bias():
    df = make_synthetic(n=20000, bias=0.7, seed=1)
    model = RecalibrationModel(l2=1.0).fit(df)
    assert model.ready
    assert model.b == pytest.approx(1 / 0.7, rel=0.1)
    assert abs(model.a) < 0.1


def test_recalibration_stays_neutral_on_calibrated_market():
    model = RecalibrationModel().fit(make_synthetic(n=20000, bias=1.0, seed=3))
    assert model.b == pytest.approx(1.0, abs=0.08)


def test_recalibration_needs_enough_data():
    df = make_synthetic(n=50, seed=2)
    model = RecalibrationModel(min_train=200).fit(df)
    assert not model.ready
    np.testing.assert_allclose(model.predict(df), df["p_market"])


def test_binned_model_shrinks_towards_market():
    df = pd.DataFrame({"p_market": [0.1] * 1000, "outcome": [1] * 50 + [0] * 950})  # priced 10%, real 5%
    assert BinnedModel(prior_strength=0, min_train=10).fit(df).predict(df)[0] == pytest.approx(0.05)
    assert BinnedModel(prior_strength=1000, min_train=10).fit(df).predict(df)[0] == pytest.approx(0.075)


def test_column_model_falls_back_to_market():
    df = pd.DataFrame({"p_market": [0.3, 0.6], "p_ext": [0.4, None]})
    np.testing.assert_allclose(ColumnModel("p_ext").predict(df), [0.4, 0.6])
    with pytest.raises(KeyError):
        ColumnModel("missing").predict(df)


def test_make_model():
    assert isinstance(make_model("market"), MarketModel)
    assert make_model("recalib").name == "recalib"
    assert make_model("column:p_ext").column == "p_ext"
    with pytest.raises(ValueError):
        make_model("nope")
