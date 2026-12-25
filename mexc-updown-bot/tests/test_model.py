import math
import random
import unittest

from updown import model

START = 1_800_000_000  # kelipatan 300


def flat(price=50_000.0, before=700, after=300):
    """Pasar datar bergelombang kecil, agar volatilitasnya tidak nol."""
    closes = {s: price * (1 + 2e-5 * math.sin(s)) for s in range(START - before, START + after)}
    minutes = {m: (price, price * 1.0004, price * 0.9996, price) for m in range(START - 7200, START + 300, 60)}
    return closes, minutes


class ModelTest(unittest.TestCase):
    def test_t_cdf_matches_known_values(self):
        self.assertAlmostEqual(model.t_cdf(0), 0.5)
        self.assertAlmostEqual(model.t_cdf(1.943, 6), 0.95, places=3)
        self.assertAlmostEqual(model.t_cdf(-3.707, 6), 0.005, places=3)

    def test_twap_window_ends_just_before_the_boundary(self):
        closes = {s: 100.0 for s in range(START - 60, START)}
        closes[START - 61] = closes[START] = 1e9  # di luar jendela, tidak boleh ikut
        self.assertEqual(model.twap(closes, START), 100.0)
        del closes[START - 30]
        self.assertIsNone(model.twap(closes, START))

    def test_horizon_matches_simulated_random_walk(self):
        rng = random.Random(7)
        for left in (150, 60, 25):
            finals = []
            for _ in range(4000):
                price, total = 0.0, 0.0
                for step in range(left):
                    price += rng.gauss(0, 1)
                    if step >= left - 60:
                        total += price
                finals.append(total / 60)
            simulated = sum(x * x for x in finals) / len(finals)
            self.assertAlmostEqual(model.horizon(left) / simulated, 1, delta=0.1, msg=f"sisa {left}")

    def test_estimate_never_looks_ahead(self):
        closes, minutes = flat()
        now = START + 200
        before = model.estimate(closes, minutes, START, now)
        for s in range(now, START + 300):
            closes[s] = 1.0
        minutes[now // 60 * 60] = (1.0, 1.0, 1.0, 1.0)
        self.assertEqual(before, model.estimate(closes, minutes, START, now))

    def test_last_minute_uses_the_part_already_locked_in(self):
        closes, minutes = flat()
        for s in range(START + 240, START + 290):
            closes[s] = 50_050.0
        closes[START + 289] = 49_990.0  # baru saja jatuh ke bawah target
        e = model.estimate(closes, minutes, START, START + 290)
        self.assertLess(e.price, e.target)
        self.assertGreater(e.p_up, 0.99)  # 49 dari 60 detik sudah jauh di atas target

    def test_probability_follows_the_gap_and_is_even_when_there_is_none(self):
        closes, minutes = flat()
        self.assertAlmostEqual(model.estimate(closes, minutes, START, START).p_up, 0.5, delta=0.03)
        for s in range(START, START + 150):
            closes[s] = 50_060.0
        up = model.estimate(closes, minutes, START, START + 150).p_up
        for s in range(START, START + 150):
            closes[s] = 49_940.0
        down = model.estimate(closes, minutes, START, START + 150).p_up
        self.assertGreater(up, 0.7)
        self.assertAlmostEqual(up + down, 1, delta=0.02)

    def test_missing_data_gives_no_estimate(self):
        closes, minutes = flat()
        self.assertIsNone(model.estimate(closes, {}, START, START + 100))
        del closes[START + 50]
        self.assertIsNone(model.estimate(closes, minutes, START, START + 100))


if __name__ == "__main__":
    unittest.main()
