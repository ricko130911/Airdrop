"""Notifikasi sinyal: bunyi di terminal dan (opsional) Telegram."""

from __future__ import annotations

import os
import threading

import requests


class Notifier:
    def __init__(self, bell: bool = True, telegram: bool = False) -> None:
        self.bell = bell
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.telegram = telegram
        if telegram and not (self.token and self.chat_id):
            print("[peringatan] --telegram aktif tapi TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID "
                  "belum diisi; notifikasi Telegram dimatikan.")
            self.telegram = False

    def alert(self, text: str) -> None:
        if self.bell:
            print("\a", end="", flush=True)
        if self.telegram:
            threading.Thread(target=self._send_telegram, args=(text,), daemon=True).start()

    def _send_telegram(self, text: str) -> None:
        try:
            requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text},
                timeout=5,
            )
        except requests.RequestException as exc:
            print(f"\n[peringatan] gagal kirim Telegram: {exc.__class__.__name__}")
