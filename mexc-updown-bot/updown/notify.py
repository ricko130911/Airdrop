"""Pemberitahuan ke HP: getar terminal dan pesan Telegram dengan tombol."""
from __future__ import annotations

import http.client
import json
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

API = "https://api.telegram.org"
LISTEN = 25   # satu getUpdates menunggu paling lama sekian detik
ATTEMPTS = 3  # sinyal yang terlambat tidak berguna, jadi tidak diulang terus
HINTS = {400: "permintaan ditolak, cek TELEGRAM_CHAT_ID", 401: "token salah", 404: "token salah",
         403: "bot diblokir atau belum di-START", 409: "token ini sedang dipakai program lain"}


class TelegramError(Exception):
    def __init__(self, text: str, code: int = 0):
        super().__init__(f"Telegram: {text}")
        self.code = code


@dataclass(frozen=True)
class Event:
    """Ketukan tombol (`data` terisi) atau pesan biasa dari pengguna."""
    chat_id: str
    data: str = ""
    callback_id: str = ""
    message_id: int = 0
    name: str = ""


def keyboard(buttons) -> dict:
    return {"inline_keyboard": [[{"text": label, "callback_data": data}] for label, data in buttons]}


class Telegram:
    """Pemanggil Bot API. Galatnya tidak pernah memuat URL, karena ada token di dalamnya."""

    def __init__(self, token: str, chat_id: str = ""):
        self.api, self.token, self.chat_id = API, token, str(chat_id)
        self._offset = None

    def call(self, method: str, wait: float = 10, **params):
        request = urllib.request.Request(f"{self.api}/bot{self.token}/{method}", json.dumps(params).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=wait) as reply:
                return json.load(reply)["result"]
        except urllib.error.HTTPError as error:
            error.close()
            raise TelegramError(HINTS.get(error.code, f"HTTP {error.code}"), error.code) from None
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            raise TelegramError("gagal terhubung") from None

    def send(self, text: str, buttons=()) -> int:
        extra = {"reply_markup": keyboard(buttons)} if buttons else {}
        return self.call("sendMessage", chat_id=self.chat_id, text=text, **extra)["message_id"]

    def listen(self, seconds: int = LISTEN) -> list[Event]:
        """Tunggu pesan atau ketukan tombol. Obrolan selain milik pengguna diabaikan."""
        params = {"timeout": seconds, "allowed_updates": ["message", "callback_query"]}
        if self._offset is not None:
            params["offset"] = self._offset
        events = []
        for update in self.call("getUpdates", seconds + 10, **params):
            self._offset = update["update_id"] + 1
            tap = update.get("callback_query")
            message = (tap or update).get("message") or {}
            chat = message.get("chat") or {}
            chat_id = str(chat.get("id", ""))
            if self.chat_id and chat_id != self.chat_id or not self.chat_id and chat.get("type") != "private":
                continue
            events.append(Event(chat_id, tap.get("data", "") if tap else "", tap["id"] if tap else "",
                                message.get("message_id", 0), chat.get("first_name", "")))
        return events


class Notifier:
    """Menyampaikan pesan mesin tanpa pernah menahan mesinnya."""

    def __init__(self, telegram: Telegram | None = None, bell: bool = True):
        self.telegram, self.bell = telegram, bell
        self._errors = {"kirim": "", "baca": ""}
        self._outbox: queue.Queue = queue.Queue()
        self._inbox: queue.Queue = queue.Queue()
        self._sent: dict[str, int] = {}  # kunci -> message_id, untuk pesan yang bisa diganti
        if telegram and not telegram.chat_id:
            self.telegram = None
            self._errors["kirim"] = "Telegram belum terhubung. Jalankan: python3 bot.py --telegram"

    @property
    def error(self) -> str:
        return self._errors["kirim"] or self._errors["baca"]

    def start(self) -> None:
        if self.telegram:
            for work in (self._write, self._read):
                threading.Thread(target=work, daemon=True).start()

    # --- dipanggil mesin ---

    def send(self, text: str, buttons=(), key: str = "") -> None:
        """Kirim pesan. Pesan lama dengan `key` yang sama dihapus dulu agar tidak terbaca basi."""
        if self.bell:
            sys.stdout.write("\a")  # Termux menggetarkan HP selama layarnya tampil
            sys.stdout.flush()
        if self.telegram:
            self._outbox.put(lambda: self._deliver(text, buttons, key))

    def reply(self, event: Event, text: str = "", buttons=None) -> None:
        """Jawab ketukan tombol, dan ganti tombolnya bila `buttons` diisi."""
        self._outbox.put(lambda: self._try("answerCallbackQuery", callback_query_id=event.callback_id, text=text))
        if buttons is not None:
            self._outbox.put(lambda: self._try("editMessageReplyMarkup", chat_id=event.chat_id,
                                               message_id=event.message_id, reply_markup=keyboard(buttons)))

    def events(self) -> list[Event]:
        found = []
        while not self._inbox.empty():
            found.append(self._inbox.get())
        return found

    # --- thread latar belakang ---

    def _try(self, method: str, **params) -> None:
        """Panggilan yang boleh ditolak, misalnya tombolnya kedaluwarsa atau pesannya sudah dihapus."""
        try:
            self.telegram.call(method, **params)
        except TelegramError as error:
            if error.code != 400:
                raise

    def _deliver(self, text: str, buttons, key: str) -> None:
        if key in self._sent:
            self._try("deleteMessage", chat_id=self.telegram.chat_id, message_id=self._sent[key])
            del self._sent[key]
        message_id = self.telegram.send(text, buttons)
        if key:
            self._sent = {key: message_id}  # hanya sinyal terakhir yang masih bisa berubah

    def _write(self) -> None:
        while True:
            job = self._outbox.get()
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    job()
                    self._errors["kirim"] = ""
                    break
                except TelegramError as error:
                    self._errors["kirim"] = str(error)
                    if error.code in (400, 401, 403, 404):  # diulang pun akan tetap ditolak
                        break
                    time.sleep(attempt)

    def _read(self) -> None:
        while True:
            try:
                for event in self.telegram.listen():
                    self._inbox.put(event)
                self._errors["baca"] = ""
            except TelegramError as error:
                self._errors["baca"] = str(error)
                if error.code in (401, 404):
                    return
                time.sleep(15 if error.code == 409 else 5)
