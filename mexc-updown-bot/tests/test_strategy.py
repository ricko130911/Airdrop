import os
import tempfile
import unittest

from updown import config, strategy
from updown.config import Config
from updown.strategy import DOWN, UP


class StrategyTest(unittest.TestCase):
    def setUp(self):
        self.config = Config()

    def test_max_price_leaves_the_margin_after_fees(self):
        for p in (0.3, 0.55, 0.8, 0.95):
            price = strategy.max_price(p, self.config)
            self.assertGreaterEqual(p - price * 1.025, 0.04 - 1e-9)
            self.assertLess(p - (price + 0.001) * 1.025, 0.04)  # satu tick lagi sudah melanggar
            self.assertAlmostEqual(price * 1000, round(price * 1000))

    def test_max_price_respects_the_price_band(self):
        self.assertEqual(strategy.max_price(0.05, self.config), 0)
        self.assertEqual(strategy.max_price(0.999, Config(margin=0, biaya_taker=0)), 0.95)

    def test_buys_cheap_side_and_counts_the_fee(self):
        d = strategy.decide(0.8, 120, {UP: 0.62, DOWN: 0.4}, 100, 0, self.config)
        self.assertEqual((d.side, d.price), (UP, 0.62))
        self.assertAlmostEqual(d.cost, d.shares * 0.62 * 1.025)
        self.assertLessEqual(d.cost, 5.0)  # maks 5% dari saldo 100
        d = strategy.decide(0.3, 120, {UP: 0.5, DOWN: 0.5}, 100, 0, self.config)
        self.assertEqual(d.side, DOWN)

    def test_refuses_when_it_should(self):
        good = {UP: 0.62}
        cases = {
            "mepet": strategy.decide(0.8, 29, good, 100, 0, self.config),
            "rugi harian": strategy.decide(0.8, 120, good, 90, -10, self.config),
            "kemahalan": strategy.decide(0.8, 120, {UP: 0.78}, 100, 0, self.config),
            "tidak layak": strategy.decide(0.02, 120, {UP: 0.03}, 100, 0, self.config),
            "di bawah batas": strategy.decide(0.2, 120, {UP: 0.04}, 100, 0, self.config),
            "terlalu kecil": strategy.decide(0.8, 120, good, 5, 0, self.config),
        }
        for reason, decision in cases.items():
            self.assertEqual(decision.side, "", reason)
            self.assertIn(reason, decision.reason)


class ConfigTest(unittest.TestCase):
    def load(self, text, environ=None):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config.env")
            with open(path, "w") as file:
                file.write(text)
            return config.load(path, environ or {})

    def test_file_then_environment(self):
        c = self.load("MODAL = 250 # komentar\nBIAYA_TAKER=1,5\nSISA_MIN=45\nTELEGRAM_TOKEN='1:aB-c_d'\n", {"MODAL": "300"})
        self.assertEqual((c.modal, c.biaya_taker, c.sisa_min, c.telegram_token), (300, 1.5, 45, "1:aB-c_d"))

    def test_bad_values_name_the_setting(self):
        for text, key in (("MARGIN=banyak", "MARGIN"), ("KELLY=3", "KELLY"), ("SUMBER=okx", "SUMBER"),
                          ("HARGA_MIN=60\nHARGA_MAKS=50", "HARGA_MIN")):
            with self.assertRaisesRegex(config.ConfigError, key):
                self.load(text)

    def test_example_file_matches_the_defaults(self):
        example = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.example.env")
        self.assertEqual(config.load(example, {}), Config())


if __name__ == "__main__":
    unittest.main()
