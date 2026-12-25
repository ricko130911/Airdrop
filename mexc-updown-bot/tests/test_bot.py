import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import bot
from updown.config import Config
from updown.notify import Event

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class BotTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_arrow_keys_are_not_read_as_letters(self):
        for typed, keys in (("\x1b[B", ""), ("\x1bOB", ""), ("[B", ""), ("\x1b[1;5B", ""), ("b", "b"), ("\x1b[Bq", "q")):
            self.assertEqual(bot.ESCAPE.sub("", typed), keys, repr(typed))

    @unittest.skipUnless(os.name == "posix", "butuh fcntl")
    def test_second_bot_refuses_to_start(self):
        other = "import sys, bot; lock = bot.claim(sys.argv[1]); print('siap', flush=True); sys.stdin.read()"
        with subprocess.Popen([sys.executable, "-c", other, self.folder], cwd=ROOT, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as first:
            first.stdout.readline()
            with self.assertRaisesRegex(SystemExit, f"kill {first.pid}$"):
                bot.claim(self.folder)
            first.stdin.close()
            first.wait()
        bot.claim(self.folder).close()  # kunci lepas sendiri begitu bot pertama berhenti

    def connect(self, typed, events):
        """Jalankan wizard dengan ketikan dan kejadian Telegram yang sudah disiapkan."""
        telegram = mock.Mock(chat_id="")
        telegram.call.return_value = {"username": "uji_bot"}
        telegram.listen.side_effect = events
        path = os.path.join(self.folder, "config.env")
        with mock.patch.multiple(bot, Telegram=mock.Mock(return_value=telegram), SETTINGS=path), \
                mock.patch("builtins.input", return_value=typed), mock.patch("builtins.print"):
            return bot.connect_telegram(Config()), telegram, path

    def test_telegram_wizard_saves_only_after_a_real_message(self):
        code, telegram, path = self.connect(" 123:abc-DEF_9 ", [[], [Event("77", name="Budi")], [], [Event("77", "tes", "c1")]])
        self.assertEqual((code, telegram.chat_id), (0, "77"))
        with open(path) as file:
            self.assertEqual(file.read(), "TELEGRAM_TOKEN=123:abc-DEF_9\nTELEGRAM_CHAT_ID=77\n")
        os.remove(path)
        for typed in ("", "halo", "123:ada spasi"):
            code, telegram, _ = self.connect(typed, [])
            self.assertEqual((code, telegram.listen.called, os.path.exists(path)), (2, False, False), typed)


if __name__ == "__main__":
    unittest.main()
