import csv
import math
import os
import tempfile
import unittest

from updown.config import Config
from updown.engine import Engine
from updown.journal import Journal
from updown.screen import render, width
from updown.strategy import DOWN, UP

START = 1_800_000_000


class FakeFeed:
    """Harga buatan: `gap(detik)` adalah selisih dolar dari 50.000."""

    name, error = "Uji", ""

    def __init__(self, gap):
        self.gap, self.time, self.frozen = gap, START, None

    def now(self):
        return self.time + 0.5

    def data(self):
        newest = self.frozen or self.time
        closes = {s: 50_000 + self.gap(s - START) + math.sin(s) for s in range(newest - 840, newest + 1)}
        first = newest // 60 * 60
        return closes, {m: (50_000, 50_020, 49_980, 50_000) for m in range(first - 3600, first + 60, 60)}


class FakeNotifier:
    error = ""

    def __init__(self):
        self.sent = []

    def send(self, text):
        self.sent.append(text)


class EngineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def engine(self, gap):
        return Engine(FakeFeed(gap), Config(), Journal(self.folder, 100), FakeNotifier())

    def run_until(self, engine, second):
        while engine.feed.time < START + second:
            engine.feed.time += 1
            view = engine.tick()
        return view

    def rows(self, name):
        with open(os.path.join(self.folder, name), newline="") as file:
            return list(csv.DictReader(file))

    def test_full_round_buy_and_win(self):
        e = self.engine(lambda t: 60 if t > 30 else 0)
        self.run_until(e, 150)
        self.assertEqual(e.quote("62 40").side, UP)
        cost = e.journal.position["bayar"]
        self.assertAlmostEqual(e.journal.balance, 100 - cost)
        e.quote("50")  # posisi kedua di ronde yang sama ditolak
        self.assertIn("Sudah ada posisi", e.message)
        self.run_until(e, 301)
        self.assertIsNotNone(e.journal.position)  # detik terakhir belum tentu final
        view = self.run_until(e, 303)
        self.assertIsNone(e.journal.position)
        self.assertIn("MENANG", view.message)
        trade, = self.rows("transaksi.csv")
        self.assertAlmostEqual(float(trade["laba"]), int(trade["share"]) - cost, places=3)
        self.assertAlmostEqual(e.journal.balance, 100 + float(trade["laba"]))
        saved, = self.rows("ronde.csv")
        self.assertEqual((saved["hasil"], saved["sisa"]), (UP, "120"))
        self.assertEqual(e.journal.accuracy()[:2], (1, 1.0))
        again = Journal(self.folder, 100)  # statistik tetap ada setelah bot dimatikan
        self.assertEqual((again.balance, again.accuracy(), again.wins), (e.journal.balance, e.journal.accuracy(), 1))

    def test_losing_costs_the_whole_stake(self):
        e = self.engine(lambda t: 60 if 30 < t < 200 else -80 if t >= 200 else 0)
        self.run_until(e, 150)
        e.quote("62")
        cost = e.journal.position["bayar"]
        self.run_until(e, 303)
        self.assertAlmostEqual(e.journal.balance, 100 - cost)
        self.assertEqual(self.rows("transaksi.csv")[0]["hasil"], "KALAH")

    def test_equal_twap_counts_as_up(self):
        e = self.engine(lambda t: -math.sin(START + t))  # harga persis 50.000 terus
        self.run_until(e, 303)
        self.assertEqual(e.results[START], UP)

    def test_alarm_rings_once_per_round(self):
        e = self.engine(lambda t: 80 if t > 60 else 0)
        self.run_until(e, 290)
        self.assertEqual(len(e.notifier.sent), 1)
        self.assertIn("UP", e.notifier.sent[0])
        self.assertIn("Beli hanya jika harga ≤", e.notifier.sent[0])

    def test_stale_prices_stop_the_signal(self):
        e = self.engine(lambda t: 60)
        self.run_until(e, 100)
        e.feed.frozen = e.feed.time
        view = self.run_until(e, 110)
        self.assertIn("terlambat", view.problem)
        self.assertEqual(view.limits, {})
        self.assertIsNone(e.quote("30"))
        self.assertIsNone(e.journal.position)

    def test_open_position_survives_a_restart(self):
        e = self.engine(lambda t: 60 if t > 30 else 0)
        self.run_until(e, 150)
        e.quote("62")
        again = self.engine(lambda t: 60 if t > 30 else 0)
        again.feed.time = START + 420  # bot baru menyala lagi 2 menit setelah ronde selesai
        real, again.feed.data = again.feed.data, lambda: ({}, {})
        again.tick()  # riwayat harga belum dimuat
        self.assertIsNotNone(again.journal.position)
        again.feed.data = real
        again.tick()
        self.assertIsNone(again.journal.position)
        self.assertEqual(self.rows("transaksi.csv")[0]["hasil"], "MENANG")

    def test_screen_fits_every_phone_size(self):
        e = self.engine(lambda t: 60 if t > 30 else 0)
        views = [self.run_until(e, 2), self.run_until(e, 150)]
        e.quote("62 40")
        views += [e.tick(), self.run_until(e, 303)]
        e.feed.frozen = e.feed.time
        e.feed.error = "Binance dan MEXC tidak bisa dijangkau. Cek koneksi internet."
        views.append(self.run_until(e, 320))
        for view in views:
            for columns in (32, 40, 46, 100):
                for rows in (12, 16, 24, 50):
                    lines = render(view, e.journal, "58.6 43", columns, rows)
                    self.assertLessEqual(len(lines), rows)
                    boxed = {width(line) for line in lines[:-1]}
                    self.assertEqual(boxed, {min(columns, 46)}, "\n".join(lines))
                    self.assertTrue(any("58.6 43" in line for line in lines), "kolom ketik harus selalu terlihat")


if __name__ == "__main__":
    unittest.main()
