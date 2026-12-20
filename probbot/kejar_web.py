"""The web dashboard of the paper engine (Dua-Sisi or Kejar-Balik): one neon page and
one JSON endpoint, served by Python's own HTTP server inside the engine process (no
extra package, a few MB).

It only reads: the page shows what the engine writes to ``live.json`` every second,
and nothing on it can start, stop or change anything. Access needs the key in
``kejar/web_token.txt``: open ``http://IP:PORT/?k=KEY`` once, the browser keeps it
in a cookie and the key leaves the address bar.
"""
from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .kejar_live import Paths, load_view

PAGE = Path(__file__).with_name("web") / "kejar.html"
COOKIE = "pk"
MAX_CLIENTS = 24
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                                "frame-ancestors 'none'"),
}


def ensure_token(base: Path) -> str:
    """The access key, made once (random, 24 characters) and kept private (0600)."""
    path = Paths(base).token
    try:
        token = path.read_text().strip()
        if len(token) >= 16:
            return token
    except OSError:
        pass
    return new_token(base)


def new_token(base: Path) -> str:
    path = Paths(base).token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(18)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token + "\n")
    os.chmod(path, 0o600)
    return token


def local_ip() -> str | None:
    """This machine's address toward the internet (no packet is sent). On a VPS it
    is the public IP; behind a router it is the private one."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            return s.getsockname()[0]
    except OSError:
        return None


def is_private(ip: str | None) -> bool:
    if not ip:
        return True
    parts = ip.split(".")
    if len(parts) != 4 or not all(x.isdigit() for x in parts):
        return False
    a, b = int(parts[0]), int(parts[1])
    return a in (10, 127) or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 100 and 64 <= b <= 127)


def open_firewall(port: int, run=subprocess.run) -> str:
    """Let the dashboard's port through ufw when ufw is on (``harden_ssh.sh`` turns it
    on with only SSH allowed). Returns what happened, in words."""
    if os.geteuid() != 0 or not shutil.which("ufw"):
        return "tidak diubah (bukan root atau tanpa ufw)"
    try:
        status = run(["ufw", "status"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"tidak bisa dicek: {exc}"
    if "Status: active" not in (status.stdout or ""):
        return "ufw tidak aktif (port tidak diblokir ufw)"
    if re.search(rf"^{int(port)}/tcp\s+ALLOW", status.stdout, re.MULTILINE):
        return f"port {port}/tcp sudah dibuka di ufw"
    try:
        done = run(["ufw", "allow", f"{int(port)}/tcp"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"gagal membuka port: {exc}"
    if done.returncode != 0:
        return f"gagal membuka port: {(done.stderr or done.stdout).strip()[:120]}"
    return f"port {port}/tcp dibuka di ufw"


def port_free(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, int(port)))
        except OSError:
            return False
    return True


def dashboard_url(ip: str, port: int, token: str) -> str:
    return f"http://{ip}:{port}/?k={token}"


def finite(value):
    """The same data with NaN and infinity made null: browsers cannot read them in JSON."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite(v) for v in value]
    return value


def status_payload(base: Path) -> dict:
    view = load_view(base)
    return finite({"server_now": time.time(), "alive": view["alive"], "stale": view["stale"],
                   "problem": view["problem"], "live": view["live"]})


class Handler(BaseHTTPRequestHandler):
    server_version = "probbot"
    sys_version = ""
    timeout = 15
    protocol_version = "HTTP/1.1"

    # -- plumbing --

    def log_message(self, fmt, *args) -> None:  # quiet: no access log in the journal
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _token_ok(self, value: str | None) -> bool:
        return bool(value) and hmac.compare_digest(str(value).encode(), self.server.token.encode())

    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            jar = SimpleCookie(raw)
        except Exception:  # noqa: BLE001 - a broken cookie header is just no cookie
            return None
        return jar[COOKIE].value if COOKIE in jar else None

    def handle(self) -> None:
        if not self.server.slots.acquire(blocking=False):
            return  # too many open connections: drop this one
        try:
            super().handle()
        except (ConnectionError, TimeoutError, OSError):
            pass
        finally:
            self.server.slots.release()

    # -- routes --

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        key = (query.get("k") or [None])[0]
        if url.path == "/health":
            return self._send(200, b"ok", "text/plain; charset=utf-8")
        if url.path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        authorized = self._token_ok(key) or self._token_ok(self._cookie_token())
        if url.path == "/":
            if key is not None and self._token_ok(key):  # keep the key in a cookie, out of the address bar
                cookie = f"{COOKIE}={self.server.token}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Strict"
                return self._send(303, b"", "text/plain", {"Location": "/", "Set-Cookie": cookie})
            if not authorized:
                return self._send(401, LOCKED_PAGE, "text/html; charset=utf-8")
            return self._send(200, self.server.page, "text/html; charset=utf-8")
        if url.path == "/api/status":
            if not authorized:
                return self._send(401, b'{"error":"butuh kunci akses"}', "application/json")
            body = json.dumps(status_payload(self.server.base), ensure_ascii=False, allow_nan=False,
                              default=str).encode()
            return self._send(200, body, "application/json; charset=utf-8")
        return self._send(404, b"tidak ada", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        self._send(405, b"hanya baca", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})

    do_PUT = do_DELETE = do_PATCH = do_POST


LOCKED_PAGE = """<!doctype html><html lang="id"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Dua-Sisi · terkunci</title>
<body style="background:#05030f;color:#d8f9ff;font-family:system-ui,sans-serif;display:grid;place-items:center;
min-height:100vh;margin:0;text-align:center"><div style="padding:24px;border:1px solid #ff2bd6;border-radius:16px;
box-shadow:0 0 30px #ff2bd655;max-width:420px"><h1 style="color:#00f0ff;text-shadow:0 0 12px #00f0ff">
&#128274; Butuh kunci akses</h1><p>Di VPS, jalankan:</p><p><code style="color:#a6ff00;font-size:1.1em">
probbot kejar web</code></p><p>lalu buka alamat lengkap yang ditampilkan (sudah berisi kuncinya).</p></div>
</body></html>""".encode()


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, base: Path, token: str, page: bytes):
        self.base, self.token, self.page = Path(base), token, page
        self.slots = threading.BoundedSemaphore(MAX_CLIENTS)
        super().__init__(address, Handler)


def start_server(base: Path, port: int, host: str = "0.0.0.0") -> DashboardServer:
    """Open the dashboard on ``host:port`` in a background thread."""
    page = PAGE.read_bytes()
    server = DashboardServer((host, int(port)), base, ensure_token(base), page)
    threading.Thread(target=server.serve_forever, name="kejar-web", daemon=True).start()
    return server
