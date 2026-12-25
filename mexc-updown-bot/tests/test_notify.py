import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from updown import notify
from updown.notify import Event, Notifier, Telegram, TelegramError

TOKEN = "123:RAHASIA"


class FakeTelegram(ThreadingHTTPServer):
    """Meniru bagian Bot API yang dipakai bot."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.calls, self.updates, self.failures, self.last_id = [], [], {}, 100

    def names(self):
        return [name for name, _ in self.calls if name != "getUpdates"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        _, bot, method = self.path.split("/")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server.calls.append((method, body))
        code, result = 200, True
        if bot != "bot" + TOKEN:
            code = 401
        elif server.failures.get(method):
            code = server.failures[method].pop(0)
        elif method == "sendMessage":
            server.last_id += 1
            result = {"message_id": server.last_id}
        elif method == "getUpdates":
            result = [u for u in server.updates if u["update_id"] >= body.get("offset", 0)]
            if not result:
                time.sleep(0.02)
        reply = json.dumps({"ok": code == 200, "result": result}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


def message(update_id, chat=77, kind="private"):
    return {"update_id": update_id, "message": {"message_id": 1, "text": "/start",
                                                "chat": {"id": chat, "type": kind, "first_name": "Budi"}}}


def tap(update_id, data, chat=77):
    return {"update_id": update_id, "callback_query": {
        "id": "c9", "data": data, "message": {"message_id": 5, "chat": {"id": chat, "type": "private", "first_name": "Budi"}}}}


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeTelegram()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        for target, name, value in ((notify, "API", f"http://127.0.0.1:{self.server.server_port}"),
                                    (notify.time, "sleep", lambda seconds, wait=time.sleep: wait(0.01))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def notifier(self, token=TOKEN, chat_id="77"):
        n = Notifier(Telegram(token, chat_id), bell=False)
        n.start()
        return n

    def until(self, check):
        end = time.monotonic() + 5
        while not check():
            self.assertLess(time.monotonic(), end, f"tidak tercapai: {self.server.names()}")
            threading.Event().wait(0.005)

    def test_cancel_message_replaces_the_signal(self):
        n = self.notifier()
        n.send("BELI", [("✅ Sudah terisi", "beli:1")], key="1")
        n.send("BATAL", key="1")
        n.send("MENANG")
        self.until(lambda: len(self.server.names()) == 4)
        calls = [c for c in self.server.calls if c[0] != "getUpdates"]
        self.assertEqual([name for name, _ in calls], ["sendMessage", "deleteMessage", "sendMessage", "sendMessage"])
        self.assertEqual(calls[0][1], {"chat_id": "77", "text": "BELI", "reply_markup": {
            "inline_keyboard": [[{"text": "✅ Sudah terisi", "callback_data": "beli:1"}]]}})
        self.assertEqual(calls[1][1], {"chat_id": "77", "message_id": 101})
        self.assertEqual(calls[2][1], {"chat_id": "77", "text": "BATAL"})

    def test_messages_are_retried_in_order(self):
        self.server.failures["sendMessage"] = [502, 429]
        n = self.notifier()
        n.send("satu")
        n.send("dua")
        self.until(lambda: len(self.server.names()) == 4)
        self.assertEqual([body["text"] for name, body in self.server.calls if name == "sendMessage"],
                         ["satu", "satu", "satu", "dua"])
        self.until(lambda: n.error == "")

    def test_cancel_is_sent_even_if_the_signal_was_already_deleted(self):
        self.server.failures["deleteMessage"] = [400]
        n = self.notifier()
        n.send("BELI", key="1")
        n.send("BATAL", key="1")
        self.until(lambda: self.server.names() == ["sendMessage", "deleteMessage", "sendMessage"])

    def test_only_the_owner_can_tap(self):
        self.server.updates = [tap(1, "beli:1", chat=666), message(2, chat=666), tap(3, "beli:2")]
        n = self.notifier()
        found = []
        self.until(lambda: found.extend(n.events()) or found)
        self.assertEqual(found, [Event("77", "beli:2", "c9", 5, "Budi")])
        n.reply(found[0], "Tercatat", [("✅ Tercatat", "-")])
        self.until(lambda: self.server.names() == ["answerCallbackQuery", "editMessageReplyMarkup"])
        self.assertIn(("answerCallbackQuery", {"callback_query_id": "c9", "text": "Tercatat"}), self.server.calls)
        time.sleep(0.05)
        self.assertEqual(n.events(), [])  # pembaruan yang sama tidak dibaca dua kali

    def test_pairing_accepts_private_chats_only(self):
        self.server.updates = [message(1, chat=-5, kind="group"), message(2)]
        self.assertEqual(Telegram(TOKEN).listen(0), [Event("77", "", "", 1, "Budi")])

    def test_errors_are_plain_and_never_show_the_token(self):
        n = self.notifier(token="999:SALAH")
        n.send("halo")
        self.until(lambda: n.error)
        self.assertEqual(n.error, "Telegram: token salah")
        for bad in ("123:ada spasi", "123:baris\nbaru"):
            with self.assertRaises(TelegramError) as caught:
                Telegram(bad).call("getMe")
            self.assertNotIn(bad[4:], str(caught.exception))
        self.server.failures["sendMessage"] = [403]
        with self.assertRaisesRegex(TelegramError, "START"):
            Telegram(TOKEN, "77").send("halo")
        with mock.patch.object(notify, "API", "http://127.0.0.1:9"):
            with self.assertRaisesRegex(TelegramError, "gagal terhubung"):
                Telegram(TOKEN).call("getMe")

    def test_token_without_chat_id_explains_the_next_step(self):
        n = self.notifier(chat_id="")
        n.send("tidak ke mana-mana")
        self.assertIn("--telegram", n.error)
        self.assertEqual(self.server.calls, [])


if __name__ == "__main__":
    unittest.main()
