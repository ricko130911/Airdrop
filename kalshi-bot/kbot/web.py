"""Website dasbor: hanya baca, dilindungi kunci rahasia di tautan.

Data dikirim lewat SSE dari memori mesin. Tidak ada jalur untuk mengubah
pengaturan atau mengirim order dari sini.
"""
import hmac
import json
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

STATIC = Path(__file__).parent / "static"
FILES = {"/app.js": "text/javascript; charset=utf-8",
         "/app.css": "text/css; charset=utf-8",
         **{f"/{p.name}": "font/woff2" for p in STATIC.glob("*.woff2")}}
MAX_CLIENTS = 24
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' "
       "'unsafe-inline'; font-src 'self'; connect-src 'self'; img-src data:")


def token(db):
    k = db.get("web_token")
    if not k:
        k = secrets.token_urlsafe(18)
        db.put("web_token", k)
    return k


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, engine, key):
        self.engine, self.key = engine, key
        self.slots = threading.BoundedSemaphore(MAX_CLIENTS)
        super().__init__(addr, Handler)

    def process_request(self, request, addr):
        # Batasi koneksi supaya pengunjung liar tak menghabiskan RAM bot.
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, addr)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, addr):
        try:
            super().process_request_thread(request, addr)
        finally:
            self.slots.release()

    def handle_error(self, request, addr):
        pass  # koneksi putus itu biasa


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "kbot", ""
    timeout = 15

    def log_message(self, *a):
        pass

    def reply(self, code, body, kind="text/plain; charset=utf-8", **extra):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in extra.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(body)

    def good(self, k):
        return hmac.compare_digest((k or "").encode(), self.server.key.encode())

    def allowed(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("kbot")
        except CookieError:
            return False
        return bool(c) and self.good(c.value)

    def do_GET(self):
        u = urlsplit(self.path)
        k = parse_qs(u.query).get("k", [""])[0]
        if u.path == "/" and k and self.good(k):
            # Kunci pindah ke cookie supaya hilang dari bilah alamat.
            self.reply(303, "", Location="/", Set_Cookie=(
                f"kbot={self.server.key}; HttpOnly; SameSite=Lax; Path=/; "
                "Max-Age=31536000"))
        elif not self.allowed():
            self.reply(403, "Terkunci. Ketik 'kbot web' di VPS untuk "
                            "mendapatkan tautannya.")
        elif u.path == "/":
            self.reply(200, (STATIC / "index.html").read_bytes(),
                       "text/html; charset=utf-8", Cache_Control="no-store")
        elif u.path in FILES:
            cache = "max-age=604800" if u.path.endswith("woff2") else "no-cache"
            self.reply(200, (STATIC / u.path[1:]).read_bytes(), FILES[u.path],
                       Cache_Control=cache)
        elif u.path == "/hist":
            self.reply(200, json.dumps(self.server.engine.history(),
                                       separators=(",", ":")),
                       "application/json", Cache_Control="no-store")
        elif u.path == "/stream":
            self.stream()
        else:
            self.reply(404, "Tidak ada")

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        last = None
        while not self.server.engine.stop.is_set():
            snap = self.server.engine.snap
            if snap is not last:
                last = snap
                self.wfile.write(f"data: {snap}\n\n".encode())
                self.wfile.flush()
            time.sleep(0.2)


def serve(engine, port, key, host="0.0.0.0"):
    s = Server((host, port), engine, key)
    threading.Thread(target=s.serve_forever, name="web", daemon=True).start()
    return s
