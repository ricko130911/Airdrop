#!/usr/bin/env python3
"""Bot sinyal Up/Down BTC 5 menit untuk MEXC Prediction Markets.

    python bot.py            layar interaktif
    python bot.py --polos    baris teks saja (untuk nohup / Telegram di VPS)

Bot menghitung peluang dan harga beli maksimum, lalu mencatat simulasi.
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
from updown.notify import Notifier
from updown.screen import render
from updown.strategy import DOWN, UP, cents

HERE = os.path.dirname(os.path.abspath(__file__))


def run_screen(engine: Engine) -> None:
    import termios
    import tty

    keyboard = sys.stdin.fileno()
    before = termios.tcgetattr(keyboard)
    typed = ""
    sys.stdout.write("\x1b[?1049h\x1b[?25l")  # layar terpisah, kursor disembunyikan
    try:
        tty.setcbreak(keyboard)
        while True:
            size = shutil.get_terminal_size((46, 24))
            view = engine.tick()
            if engine.notifier.error and not view.message:
                view.message = engine.notifier.error
            lines = render(view, engine.journal, typed, size.columns, size.lines)
            sys.stdout.write("\x1b[H" + "\x1b[K\r\n".join(lines) + "\x1b[K\x1b[J")
            sys.stdout.flush()
            if not select.select([keyboard], [], [], 0.5)[0]:
                continue
            for char in os.read(keyboard, 256).decode("utf-8", "ignore"):
                if char in "qQ\x03\x04":
                    return
                if char in "\r\n":
                    if typed.strip():
                        engine.quote(typed)
                    typed = ""
                elif char in "\x7f\b":
                    typed = typed[:-1]
                elif char.isprintable() and len(typed) < 16:
                    typed += char
    finally:
        termios.tcsetattr(keyboard, termios.TCSADRAIN, before)
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()


def run_plain(engine: Engine) -> None:
    told = slot = None
    while True:
        view = engine.tick()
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Sinyal Up/Down BTC 5 menit untuk MEXC Prediction Markets.")
    parser.add_argument("--polos", action="store_true", help="baris teks tanpa layar interaktif")
    parser.add_argument("--sumber", choices=("auto", "binance", "mexc"), help="sumber harga")
    args = parser.parse_args()
    try:
        config = settings.load(os.path.join(HERE, "config.env"))
    except settings.ConfigError as error:
        print(f"config.env: {error}", file=sys.stderr)
        return 2
    name = args.sumber or config.sumber
    feed = Feed(lambda: choose(name))
    journal = Journal(os.path.join(HERE, "data"), config.modal, config.zona)
    interactive = not args.polos and sys.stdin.isatty() and sys.stdout.isatty() and os.name == "posix"
    engine = Engine(feed, config, journal, Notifier(config.telegram_token, config.telegram_chat_id, interactive))
    feed.start()
    try:
        run_screen(engine) if interactive else run_plain(engine)
    except KeyboardInterrupt:
        pass
    feed.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
