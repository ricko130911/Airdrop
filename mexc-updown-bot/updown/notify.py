"""Pemberitahuan: getar di Termux (karakter bel) dan pesan Telegram bila diatur."""
from __future__ import annotations

import sys
import threading
import urllib.error
import urllib.parse
import urllib.request


class Notifier:
    def __init__(self, token: str = "", chat_id: str = "", bell: bool = True):
        self.token, self.chat_id, self.bell = token, chat_id, bell
        self.error = ""

    def send(self, text: str) -> None:
        if self.bell:
            sys.stdout.write("\a")  # Termux menggetarkan HP, juga lewat SSH
            sys.stdout.flush()
        if self.token and self.chat_id:
            threading.Thread(target=self._telegram, args=(text,), daemon=True).start()

    def _telegram(self, text: str) -> None:
        body = urllib.parse.urlencode({"chat_id": self.chat_id, "text": text}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{self.token}/sendMessage", body, timeout=10).close()
            self.error = ""
        except urllib.error.HTTPError as error:  # jangan tampilkan URL: ada token di dalamnya
            hint = {401: "token salah", 404: "token salah", 400: "chat id salah", 403: "bot diblokir"}
            self.error = f"Telegram: {hint.get(error.code, f'HTTP {error.code}')}"
        except (OSError, ValueError):
            self.error = "Telegram: gagal terhubung"
