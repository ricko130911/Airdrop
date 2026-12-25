"""Unduh dan baca data BTC/USDT per detik dari arsip publik Binance (untuk backtest)."""
from __future__ import annotations

import datetime as dt
import io
import os
import urllib.error
import urllib.request
import zipfile

ARCHIVE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot/daily/klines"


def fetch(day: dt.date, folder: str, symbol: str = "BTCUSDT") -> str | None:
    """Unduh satu hari bila belum ada. None berarti Binance belum menerbitkannya."""
    name = f"{symbol}-1s-{day}.zip"
    path = os.path.join(folder, name)
    if os.path.exists(path):
        return path
    os.makedirs(folder, exist_ok=True)
    try:
        with urllib.request.urlopen(f"{ARCHIVE}/{symbol}/1s/{name}", timeout=60) as reply:
            body = reply.read()
    except urllib.error.HTTPError as error:
        if error.code in (403, 404):
            return None
        raise
    with open(path + ".part", "wb") as file:
        file.write(body)
    os.replace(path + ".part", path)
    return path


def read(path: str):
    """Kembalikan (closes, minutes) dengan bentuk yang sama seperti data live."""
    closes, minutes = {}, {}
    with zipfile.ZipFile(path) as archive, archive.open(archive.namelist()[0]) as raw:
        for line in io.TextIOWrapper(raw, "ascii"):
            stamp, o, h, l, c = line.split(",", 5)[:5]
            second = int(stamp) // (1_000_000 if len(stamp) > 13 else 1_000)
            o, h, l, c = float(o), float(h), float(l), float(c)
            closes[second] = c
            minute = second // 60 * 60
            known = minutes.get(minute)
            minutes[minute] = (known[0], max(known[1], h), min(known[2], l), c) if known else (o, h, l, c)
    return closes, minutes
