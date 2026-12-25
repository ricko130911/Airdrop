import csv
import math
import os
import re
import tempfile
import unittest

from updown.config import Config
from updown.engine import ACTIVE, FILLED, VOID, Engine
from updown.journal import Journal
from updown.notify import Event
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
    """HP tiruan: menyimpan pesan yang masuk, dan `tap()` mengetuk tombol di bawah pesannya."""

    error = ""

    def __init__(self):
        self.sent, self.replies, self.waiting = [], [], []

    def send(self, text, buttons=(), key=""):
        self.sent.append((text, [data for _, data in buttons], key))

    def reply(self, event, text="", buttons=None):
        self.replies.append((text, buttons))

    def events(self):
        found, self.waiting = self.waiting, []
        return found

    def tap(self, data):
        self.waiting.append(Event("77", data, "c1", 5))

    def texts(self, word):
        return [text for text, _, _ in self.sent if word in text]


def rise(t):
    return 60 if t > 30 else 0


def fall_back(t):  # naik dulu, lalu kembali ke target
    return 60 if 30 < t < 150 else 0


class EngineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def engine(self, gap, **settings):
        config = Config(**settings)
        return Engine(FakeFeed(gap), config, Journal(self.folder, config.modal), FakeNotifier())

    def run_until(self, engine, second):
        while engine.feed.time < START + second:
            engine.feed.time += 1
            view = engine.tick()
        return view

    def rows(self, name):
        with open(os.path.join(self.folder, name), newline="") as file:
            return list(csv.DictReader(file))

    def test_signal_carries_everything_needed_to_place_the_order(self):
        e = self.engine(rise)
        view = self.run_until(e, 150)
        order = view.signal.order
        (text, buttons, key), = e.notifier.sent  # tepat satu pesan
        self.assertIn(f"BELI UP: limit {order.price * 100:.1f}¢, {order.shares} share", text)
        self.assertRegex(text, r"Ronde \d\d:\d\d-\d\d:\d\d, pasang sebelum \d\d:\d4:30")
        self.assertIn(f"di atas {order.price * 100:.1f}¢? Jangan dibeli", text)
        self.assertEqual((buttons, key), ([f"beli:{view.signal.id}", "jeda"], view.signal.id))
        self.assertIsNone(e.journal.position)  # belum dicatat sebelum pengguna bilang terisi

    def test_confirmed_order_is_settled_and_counted(self):
        e = self.engine(rise)
        signal = self.run_until(e, 150).signal
        order = signal.order
        e.notifier.tap(f"beli:{signal.id}")
        view = self.run_until(e, 151)
        self.assertEqual(view.signal.state, FILLED)
        self.assertEqual(e.notifier.replies, [(f"Tercatat: UP {order.shares} share, {order.price * 100:.1f}¢",
                                               [("✅ Tercatat", "-")])])
        self.assertAlmostEqual(e.journal.balance, 100 - order.cost, places=3)
        e.notifier.tap(f"beli:{signal.id}")  # ketukan kedua tidak mencatat dua kali
        self.run_until(e, 301)
        self.assertEqual(e.notifier.replies[1][0], "Sudah tercatat")
        self.assertIsNotNone(e.journal.position)  # detik terakhir belum tentu final
        view = self.run_until(e, 303)
        self.assertIn("MENANG", view.message)
        trade, = self.rows("transaksi.csv")
        self.assertAlmostEqual(float(trade["laba"]), order.shares - order.cost, places=3)
        self.assertEqual(len(e.notifier.texts("MENANG")), 1)
        saved, = self.rows("ronde.csv")
        self.assertEqual((saved["hasil"], saved["sisa"]), (UP, "120"))
        again = Journal(self.folder, 100)  # statistik tetap ada setelah bot dimatikan
        self.assertEqual((again.balance, again.accuracy(), again.wins), (e.journal.balance, e.journal.accuracy(), 1))

    def test_signal_is_cancelled_once_when_the_price_turns(self):
        e = self.engine(fall_back)
        self.assertEqual(self.run_until(e, 145).signal.state, ACTIVE)
        view = self.run_until(e, 165)
        self.assertEqual(view.signal.state, VOID)
        (text, buttons, key), = [m for m in e.notifier.sent if "BATAL" in m[0]]
        self.assertIn("Jangan beli lagi", text)
        self.assertEqual((buttons, key), ([f"beli:{view.signal.id}"], view.signal.id))  # menggantikan pesan sinyalnya
        e.confirm()  # sudah telanjur terisi sebelum pesan BATAL dibaca
        self.assertEqual(e.journal.position["sisi"], UP)

    def test_new_signal_may_follow_a_cancelled_one(self):
        e = self.engine(lambda t: 60 if 30 < t < 100 else -60 if t >= 105 else 0)
        first = self.run_until(e, 90).signal
        while e.current.state == ACTIVE:
            self.run_until(e, e.feed.time - START + 1)
        gone = e.feed.time - START
        self.assertEqual(self.run_until(e, gone + 29).signal, first)  # belum 30 detik sejak dibatalkan
        second = self.run_until(e, gone + 31).signal
        self.assertEqual((first.order.side, first.state, second.order.side, second.state), (UP, VOID, DOWN, ACTIVE))
        e.notifier.tap(f"beli:{first.id}")  # ternyata yang terisi sinyal pertama
        self.assertIs(self.run_until(e, gone + 32).signal, first)
        self.assertEqual((e.journal.position["sisi"], second.state), (UP, VOID))
        self.assertIn("sudah punya posisi", e.notifier.sent[-1][0])
        sent = len(e.notifier.sent)
        self.run_until(e, 299)
        self.assertEqual(len(e.notifier.sent), sent)  # sudah pegang posisi: tidak ada sinyal lagi di ronde ini

    def test_no_cancel_message_after_the_order_was_filled(self):
        e = self.engine(fall_back)
        self.run_until(e, 100)
        e.confirm()
        self.run_until(e, 290)
        self.assertEqual(e.notifier.texts("BATAL"), [])

    def test_losing_costs_the_whole_stake(self):
        e = self.engine(lambda t: 60 if 30 < t < 200 else -80 if t >= 200 else 0)
        cost = self.run_until(e, 150).signal.order.cost
        e.confirm()
        self.run_until(e, 303)
        self.assertAlmostEqual(e.journal.balance, 100 - cost, places=3)
        self.assertEqual(len(e.notifier.texts("❌ KALAH")), 1)

    def test_order_confirmed_after_the_round_is_settled_at_once(self):
        e = self.engine(rise)
        id = self.run_until(e, 200).signal.id
        self.run_until(e, 330)
        e.notifier.tap(f"beli:{id}")
        self.run_until(e, 331)
        self.assertIsNone(e.journal.position)
        self.assertEqual(self.rows("transaksi.csv")[0]["hasil"], "MENANG")
        e.notifier.tap(f"beli:{START - 300}-45")  # dari sebelum bot menyala
        self.run_until(e, 332)
        self.assertIn("tidak bisa dicatat", e.notifier.replies[-1][0])
        self.assertEqual(len(self.rows("transaksi.csv")), 1)

    def test_thin_result_asks_to_check_the_official_one(self):
        e = self.engine(lambda t: 60 if 30 < t < 200 else 3 if t >= 200 else 0)
        self.run_until(e, 150)
        e.confirm()
        self.run_until(e, 303)
        self.assertEqual(len(e.notifier.texts("cek hasil resminya di MEXC")), 1)

    def test_pause_and_resume_from_the_phone(self):
        e = self.engine(rise)
        e.notifier.tap("jeda")
        view = self.run_until(e, 200)
        self.assertIsNone(view.signal)
        self.assertEqual(e.notifier.sent, [("Sinyal dijeda", ["lanjut"], "")])
        e.notifier.tap("lanjut")
        self.assertIsNotNone(self.run_until(e, 202).signal)

    def test_any_message_is_answered_with_the_status(self):
        e = self.engine(rise)
        self.run_until(e, 150)
        e.notifier.waiting.append(Event("77"))
        self.run_until(e, 151)
        text = e.notifier.sent[-1][0]
        self.assertIn("Saldo $100.00", text)
        self.assertIn("BELI UP", text)

    def test_daily_loss_limit_is_told_once(self):
        e = self.engine(rise, rugi_harian=1)
        with open(os.path.join(self.folder, "transaksi.csv"), "w") as file:
            file.write(f"waktu,ronde,sisi,harga,share,bayar,peluang,hasil,laba\n{e.journal.stamp(START)},0,UP,0.6,3,2,0.7,KALAH,-2\n")
        e = self.engine(rise, rugi_harian=1)
        view = self.run_until(e, 420)
        self.assertEqual(len(e.notifier.sent), 1)
        self.assertIn("Batas rugi harian", e.notifier.sent[0][0])
        self.assertIsNone(view.signal)

    def test_no_new_signal_when_it_is_too_late_to_type(self):
        e = self.engine(lambda t: 60 if t > 245 else 0)
        view = self.run_until(e, 295)
        self.assertGreater(view.estimate.p_up, 0.75)
        self.assertEqual((view.signal, e.notifier.sent), (None, []))

    def test_equal_twap_counts_as_up(self):
        e = self.engine(lambda t: -math.sin(START + t))  # harga persis 50.000 terus
        self.assertEqual(self.run_until(e, 303).results[-1], UP)

    def test_lost_prices_cancel_the_signal(self):
        e = self.engine(rise)
        self.run_until(e, 100)
        e.feed.frozen = e.feed.time
        view = self.run_until(e, 120)
        self.assertIn("terlambat", view.problem)
        self.assertEqual((view.limits, view.signal.state), ({}, VOID))
        self.assertEqual(len(e.notifier.texts("data harga terputus")), 1)

    def test_open_position_survives_a_restart(self):
        e = self.engine(rise)
        self.run_until(e, 150)
        e.confirm()
        again = self.engine(rise)
        again.feed.time = START + 150
        self.run_until(again, 200)
        self.assertEqual(again.notifier.sent, [])  # tidak menyarankan order kedua di ronde yang sama
        again.feed.time = START + 420  # menyala lagi 2 menit setelah ronde selesai
        real, again.feed.data = again.feed.data, lambda: ({}, {})
        again.tick()  # riwayat harga belum dimuat
        self.assertIsNotNone(again.journal.position)
        again.feed.data = real
        again.tick()
        self.assertIsNone(again.journal.position)
        self.assertEqual(self.rows("transaksi.csv")[0]["hasil"], "MENANG")

    def test_screen_fits_every_phone_size(self):
        def check(view, word):
            for columns in (32, 40, 46, 100):
                for rows in (12, 16, 24, 50):
                    lines = render(view, e.journal, columns, rows)
                    self.assertLessEqual(len(lines), rows)
                    self.assertEqual({width(line) for line in lines}, {min(columns, 46)}, "\n".join(lines))
                    plain = re.sub(r"\s+", " ", " ".join(re.sub(r"\x1b\[[0-9;]*m|│", "", line) for line in lines))
                    self.assertIn(word, plain)

        e = self.engine(fall_back)
        check(self.run_until(e, 2), "Menunggu")
        check(self.run_until(e, 100), "BELI UP")
        check(self.run_until(e, 165), "BATAL UP")
        e.confirm()
        check(e.tick(), "TERISI UP")
        check(self.run_until(e, 303), "saldo $")
        e.feed.frozen = e.feed.time
        e.feed.error = "Binance dan MEXC tidak bisa dijangkau. Cek koneksi internet."
        check(self.run_until(e, 325), "terlambat")


if __name__ == "__main__":
    unittest.main()
