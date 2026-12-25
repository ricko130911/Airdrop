import os
import stat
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

    def test_plan_orders_the_stronger_side_within_the_stake_limit(self):
        for p_up, side in ((0.8, UP), (0.2, DOWN)):
            order, reason = strategy.plan(p_up, 100, 0, self.config)
            self.assertEqual((order.side, order.p, reason), (side, 0.8, ""))
            self.assertEqual(order.price, strategy.max_price(0.8, self.config))
            self.assertAlmostEqual(order.cost, order.shares * order.price * 1.025)
        for p_up in (0.75, 0.9, 0.99):
            self.assertLessEqual(strategy.plan(p_up, 100, 0, self.config)[0].cost, 5)  # maks 5% dari saldo

    def test_plan_says_why_there_is_no_order(self):
        for reason, args in {"rugi harian": (0.8, 90, -10), "terlalu kecil": (0.8, 5, 0)}.items():
            order, text = strategy.plan(*args, self.config)
            self.assertIsNone(order)
            self.assertIn(reason, text)
        self.assertIn("tidak layak", strategy.plan(0.52, 100, 0, Config(margin=50))[1])

    def test_order_is_worth_it_until_the_edge_is_gone(self):
        order, _ = strategy.plan(0.8, 100, 0, self.config)
        even = order.price * 1.025  # peluang impas, termasuk biaya
        self.assertTrue(strategy.worth(order, even + 0.001, self.config))
        self.assertFalse(strategy.worth(order, even - 0.001, self.config))


class ConfigTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "config.env")

    def load(self, text, environ=None):
        with open(self.path, "w") as file:
            file.write(text)
        return config.load(self.path, environ or {})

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

    def test_save_replaces_only_the_given_settings(self):
        config.save(self.path, {"TELEGRAM_TOKEN": "1:lama"})  # berkas belum ada
        self.load("MODAL=250 # komentar\nTELEGRAM_TOKEN=1:lama\nMARGIN=6")
        config.save(self.path, {"TELEGRAM_TOKEN": "2:baru", "TELEGRAM_CHAT_ID": "77"})
        c = config.load(self.path, {})
        self.assertEqual((c.modal, c.margin, c.telegram_token, c.telegram_chat_id), (250, 6, "2:baru", "77"))
        with open(self.path) as file:
            text = file.read()
        self.assertIn("# komentar", text)
        self.assertNotIn("lama", text)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
