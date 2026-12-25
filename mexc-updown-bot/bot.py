#!/usr/bin/env python3
"""Bot sinyal Up/Down BTC 5 menit untuk MEXC Prediction Markets.

    python bot.py               layar interaktif
    python bot.py --polos       baris teks saja (untuk VPS, sinyalnya lewat Telegram)
    python bot.py --telegram    hubungkan Telegram dan coba tombolnya

Bot menyusun order (arah, harga limit, jumlah share) dan mengirimnya ke HP.
Bot TIDAK memasang order: itu kamu lakukan sendiri di aplikasi MEXC.
"""
from __future__ import annotations

import argparse
import os
import re
import select
import shutil
import sys
import time

from updown import config as settings
from updown.engine import Engine
from updown.feed import Feed, choose
from updown.journal import Journal
from updown.notify import Notifier, Telegram, TelegramError
from updown.screen import render
from updown.strategy import DOWN, UP, cents

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SETTINGS = os.path.join(HERE, "config.env")
ESCAPE = re.compile(r"\x1b?[\[O][0-9;]*[A-Za-z~]|\x1b.?")  # tombol panah: ESC [ B, jangan terbaca sebagai "b"


def run_screen(engine: Engine) -> None:
    import termios
    import tty

    keyboard = sys.stdin.fileno()
    before = termios.tcgetattr(keyboard)
    sys.stdout.write("\x1b[?1049h\x1b[?25l")  # layar terpisah, kursor disembunyikan
    try:
        tty.setcbreak(keyboard)
        while True:
            size = shutil.get_terminal_size((46, 24))
            view = engine.tick()
            if engine.notifier.error and not view.message:
                view.message = engine.notifier.error
            lines = render(view, engine.journal, size.columns, size.lines)
            sys.stdout.write("\x1b[H" + "\x1b[K\r\n".join(lines) + "\x1b[K\x1b[J")
            sys.stdout.flush()
            if not select.select([keyboard], [], [], 0.5)[0]:
                continue
            typed = os.read(keyboard, 256).decode("utf-8", "ignore")
            for key in ESCAPE.sub("", typed).lower():
                if key in "q\x03\x04":
                    return
                if key == "b":
                    engine.confirm()
                elif key == "j":
                    engine.pause(not engine.paused)
    finally:
        termios.tcsetattr(keyboard, termios.TCSADRAIN, before)
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()


def run_plain(engine: Engine) -> None:
    told = slot = shown = None
    while True:
        view = engine.tick()
        signal = view.signal and (view.signal.start, view.signal.state)
        if signal and signal != shown:
            print(f"{view.clock} {view.signal.line()}", flush=True)
        shown = signal
        note = view.message or view.problem or engine.notifier.error
        kind = re.sub(r"\d+", "", note)  # "terlambat 7 dtk", "terlambat 8 dtk" cukup sekali
        if note and kind != told:
            print(f"{view.clock} {note}", flush=True)
        told = kind
        if not view.problem and slot != (view.span, view.left // 30):  # satu baris per 30 detik
            slot = (view.span, view.left // 30)
            e = view.estimate
            limits = " ".join(f"{s}<={cents(view.limits[s])}" if view.limits[s] else f"{s} jangan" for s in (UP, DOWN))
            print(f"{view.clock} [{view.span}] sisa {view.left:>3}s selisih {e.twap - e.target:+8.2f} "
                  f"UP {e.p_up:6.1%} | beli {limits}", flush=True)
        time.sleep(1 - time.time() % 1)


def claim(folder: str):
    """Kunci folder data selama program hidup. Dua bot sekaligus akan merusak catatan yang sama."""
    if os.name != "posix":
        return None
    import fcntl

    os.makedirs(folder, exist_ok=True)
    lock = open(os.path.join(folder, "kunci"), "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.seek(0)
        pid = lock.read()
        lock.close()
        sys.exit(f"Bot sudah berjalan. Matikan dulu dengan: kill {pid}")
    except OSError:  # sistem berkas tanpa dukungan kunci
        pass
    lock.truncate(0)
    lock.write(str(os.getpid()))
    lock.flush()
    return lock


def wait_for(telegram: Telegram, accept, seconds: float = 180):
    """Tunggu pesan atau ketukan yang cocok. None bila waktunya habis."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        for event in telegram.listen(10):
            if accept(event):
                return event
    return None


def connect_telegram(config: settings.Config) -> int:
    """Hubungkan bot Telegram milik pengguna, lalu buktikan pesan dan tombolnya sampai."""
    old = " (Enter: pakai yang lama)" if config.telegram_token else ""
    token = input(f"Tempel token dari @BotFather{old}: ").strip() or config.telegram_token
    if not re.fullmatch(r"\d+:[\w-]+", token, re.ASCII):
        print("Itu bukan token. Bentuknya seperti 123456789:AAEabc...")
        return 2
    try:
        telegram = Telegram(token)
        print(f"Buka https://t.me/{telegram.call('getMe')['username']} lalu tekan START "
              "(atau kirim pesan apa saja). Menunggu...")
        person = wait_for(telegram, lambda event: True)
        if not person:
            print("Belum ada pesan masuk. Ulangi perintah ini, lalu tekan START di bot itu.")
            return 1
        telegram.chat_id = person.chat_id
        settings.save(SETTINGS, {"TELEGRAM_TOKEN": token, "TELEGRAM_CHAT_ID": person.chat_id})
        print(f"Terhubung dengan {person.name or person.chat_id}. Tersimpan di config.env.")
        telegram.send("Contoh sinyal, jangan dibeli:\n\n🟢 BELI UP: limit 71.2¢, 5 share\n\n"
                      "Ketuk tombol di bawah untuk mencoba.", [("✅ Sudah terisi", "tes")])
        print("Contoh sinyal sudah dikirim. Ketuk tombolnya di Telegram. Menunggu...")
        tap = wait_for(telegram, lambda event: event.data == "tes")
        if not tap:
            print("Tombolnya belum diketuk. Ulangi perintah ini bila ingin mencoba lagi.")
            return 1
        telegram.call("answerCallbackQuery", callback_query_id=tap.callback_id, text="Tombol berfungsi")
    except TelegramError as error:
        print(error)
        return 1
    print("Tombol berfungsi. Sekarang jalankan botnya: python3 bot.py")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sinyal Up/Down BTC 5 menit untuk MEXC Prediction Markets.")
    parser.add_argument("--polos", action="store_true", help="baris teks tanpa layar interaktif")
    parser.add_argument("--sumber", choices=("auto", "binance", "mexc"), help="sumber harga")
    parser.add_argument("--telegram", action="store_true", help="hubungkan Telegram dan coba tombolnya")
    args = parser.parse_args()
    try:
        config = settings.load(SETTINGS)
    except settings.ConfigError as error:
        print(f"config.env: {error}", file=sys.stderr)
        return 2
    lock = claim(DATA)  # noqa: F841 - terlepas sendiri saat program berakhir
    if args.telegram:
        try:
            return connect_telegram(config)
        except (EOFError, KeyboardInterrupt):
            print("\nDibatalkan.")
            return 1
    name = args.sumber or config.sumber
    feed = Feed(lambda: choose(name))
    journal = Journal(DATA, config.modal, config.zona)
    interactive = not args.polos and sys.stdin.isatty() and sys.stdout.isatty() and os.name == "posix"
    telegram = Telegram(config.telegram_token, config.telegram_chat_id) if config.telegram_token else None
    notifier = Notifier(telegram, bell=interactive)
    engine = Engine(feed, config, journal, notifier)
    notifier.start()
    engine.hello()
    feed.start()
    try:
        run_screen(engine) if interactive else run_plain(engine)
    except KeyboardInterrupt:
        pass
    feed.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
