import math
import random

import pytest

from btc5m_bot.model import VolEstimator, expected_move_usd, prob_up
from btc5m_bot.stats import betainc, norm_cdf, student_t_cdf


def test_norm_cdf_known_values():
    assert norm_cdf(0) == pytest.approx(0.5)
    assert norm_cdf(1.959963984540054) == pytest.approx(0.975, abs=1e-9)
    assert norm_cdf(-3) == pytest.approx(0.0013498980316301, abs=1e-12)


@pytest.mark.parametrize("t, df, expected", [
    (1.0, 1, 0.75),                    # Cauchy
    (2.0, 3, 0.9303370157205784),
    (-2.0, 3, 1 - 0.9303370157205784),
    (2.776445105197799, 4, 0.975),
    (0.0, 4, 0.5),
])
def test_student_t_cdf_known_values(t, df, expected):
    assert student_t_cdf(t, df) == pytest.approx(expected, abs=1e-10)


def test_student_t_converges_to_normal():
    for t in (-3, -1, 0.5, 2.5):
        assert student_t_cdf(t, 1e6) == pytest.approx(norm_cdf(t), abs=1e-5)
        assert student_t_cdf(t, math.inf) == norm_cdf(t)


def test_student_t_has_fatter_tails():
    assert 1 - student_t_cdf(5, 4) > 1 - norm_cdf(5)


def test_betainc_edges_and_symmetry():
    assert betainc(2, 3, 0) == 0
    assert betainc(2, 3, 1) == 1
    assert betainc(2.5, 1.5, 0.3) == pytest.approx(1 - betainc(1.5, 2.5, 0.7), abs=1e-12)


def test_prob_up_basic_properties():
    sigma = 3e-5
    assert prob_up(60000, 60000, 30, sigma) == pytest.approx(0.5)
    above = prob_up(60050, 60000, 30, sigma)
    below = prob_up(59950, 60000, 30, sigma)
    assert above > 0.5 > below
    assert above == pytest.approx(1 - prob_up(60000, 60050, 30, sigma), abs=1e-3)
    # makin sedikit sisa waktu, makin pasti
    assert prob_up(60020, 60000, 5, sigma) > prob_up(60020, 60000, 60, sigma)


def test_prob_up_at_expiry_is_deterministic():
    assert prob_up(60001, 60000, 0, 3e-5) == 1.0
    assert prob_up(59999, 60000, 0, 3e-5) == 0.0
    assert prob_up(60000, 60000, 0, 3e-5) == 0.5


def test_fat_tails_are_more_cautious_far_from_strike():
    sigma, left = 3e-5, 20
    normal = prob_up(59900, 60000, left, sigma, df=math.inf)
    fat = prob_up(59900, 60000, left, sigma, df=4)
    assert normal < fat < 0.5   # ekor tebal -> peluang ekstrem tidak terlalu yakin
    up_normal = prob_up(60100, 60000, left, sigma, df=math.inf)
    up_fat = prob_up(60100, 60000, left, sigma, df=4)
    assert 0.5 < up_fat < up_normal


def test_prob_up_rejects_bad_df():
    with pytest.raises(ValueError):
        prob_up(60000, 60001, 10, 3e-5, df=2)


def test_vol_estimator_recovers_sigma():
    rng = random.Random(1)
    true_sigma = 4e-5
    vol = VolEstimator(half_life_fast=60, half_life_slow=900)
    price = 60000.0
    for second in range(5000):
        price *= math.exp(rng.gauss(0, true_sigma))
        vol.update(second, price)
    assert vol.ready
    assert vol.sigma_slow() == pytest.approx(true_sigma, rel=0.15)
    assert vol.sigma() >= vol.sigma_slow()


def test_vol_estimator_handles_gaps_and_duplicates():
    vol = VolEstimator()
    vol.update(0, 100.0)
    vol.update(0, 101.0)   # detik yang sama diabaikan
    vol.update(4, 102.0)   # celah 4 detik
    assert vol.samples == 1
    expected = math.sqrt(math.log(102 / 100) ** 2 / 4)
    assert vol.sigma_fast() == pytest.approx(expected)


def test_vol_estimator_reacts_to_spike():
    vol = VolEstimator(half_life_fast=30, half_life_slow=900)
    rng = random.Random(2)
    price = 60000.0
    for s in range(3000):
        price *= math.exp(rng.gauss(0, 2e-5))
        vol.update(s, price)
    calm = vol.sigma()
    for s in range(3000, 3060):
        price *= math.exp(rng.gauss(0, 2e-4))
        vol.update(s, price)
    assert vol.sigma() > 3 * calm


def test_expected_move_usd():
    assert expected_move_usd(60000, 1e-4, 100) == pytest.approx(60.0)
    assert expected_move_usd(60000, 1e-4, -5) == 0.0
