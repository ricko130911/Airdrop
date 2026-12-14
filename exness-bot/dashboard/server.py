#!/usr/bin/env python3
"""Server dashboard SmartGoldEA (hanya baca).

Menyajikan index.html dan /api/status, yang berisi isi file sgea_status.json
yang ditulis EA setiap detik ke folder Common/Files MetaTrader 5.
Tidak ada endpoint untuk membuka atau menutup order.

Pengaturan lewat environment variable:
  SGEA_PORT         port HTTP (default 8080)
  SGEA_TOKEN        kunci akses; URL harus memakai ?key=TOKEN (kosong = tanpa kunci)
  SGEA_STATUS_FILE  lokasi pasti sgea_status.json (opsional)
  SGEA_SEARCH_ROOT  folder untuk mencari file bila lokasi pasti tidak diisi
                    (default ~/.mt5, yaitu WINEPREFIX dari skrip setup)
"""
import glob
import hmac
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("SGEA_PORT", "8080"))
TOKEN = os.environ.get("SGEA_TOKEN", "")
STATUS_FILE = os.environ.get("SGEA_STATUS_FILE", "")
SEARCH_ROOT = os.environ.get("SGEA_SEARCH_ROOT", os.path.expanduser("~/.mt5"))
FILE_NAME = "sgea_status.json"

_found = {"path": None, "checked": 0.0}
_last_good = {"data": None}


def status_path():
    """Cari sgea_status.json; hasil pencarian disimpan 60 detik."""
    if STATUS_FILE and os.path.isfile(STATUS_FILE):
        return STATUS_FILE
    now = time.time()
    path = _found["path"]
    if path and os.path.isfile(path) and now - _found["checked"] < 60:
        return path
    _found["checked"] = now
    common = glob.glob(os.path.join(SEARCH_ROOT, "drive_c", "users", "*", "AppData", "Roaming",
                                    "MetaQuotes", "Terminal", "Common", "Files", FILE_NAME))
    matches = common or glob.glob(os.path.join(SEARCH_ROOT, "**", FILE_NAME), recursive=True)
    _found["path"] = max(matches, key=os.path.getmtime) if matches else None
    return _found["path"]


def read_status():
    path = status_path()
    if not path:
        return {"ok": False, "error": "File sgea_status.json belum ada. Pastikan MT5 menyala dan EA terpasang."}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            data = json.loads(fh.read().lstrip("﻿"))
        _last_good["data"] = data
    except (OSError, ValueError):
        data = _last_good["data"]  # file sedang ditulis: pakai data terakhir yang valid
        if data is None:
            return {"ok": False, "error": "File status belum bisa dibaca."}
    try:
        age = max(0.0, time.time() - os.path.getmtime(path))
    except OSError:
        age = 9999.0
    return dict(data, ok=True, age=round(age, 1))


class Handler(BaseHTTPRequestHandler):
    server_version = "SGEA"

    def log_message(self, fmt, *args):  # jangan banjiri journal dengan log tiap detik
        pass

    def send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        key = parse_qs(url.query).get("key", [""])[0]
        if TOKEN and not hmac.compare_digest(key.encode(), TOKEN.encode()):
            self.send(403, "text/plain; charset=utf-8",
                      "Akses ditolak: buka alamat lengkap yang berisi ?key=... dari hasil setup.".encode())
            return
        if url.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                self.send(200, "text/html; charset=utf-8", fh.read())
        elif url.path == "/api/status":
            body = json.dumps(read_status(), ensure_ascii=False).encode()
            self.send(200, "application/json; charset=utf-8", body)
        else:
            self.send(404, "text/plain; charset=utf-8", b"Tidak ditemukan")


if __name__ == "__main__":
    print(f"Dashboard SmartGoldEA di port {PORT} (kunci akses {'aktif' if TOKEN else 'TIDAK aktif'})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
