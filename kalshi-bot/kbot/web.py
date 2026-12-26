"""Website dasbor: terbuka tanpa kunci, hanya untuk dilihat.

Siapa pun yang tahu alamatnya bisa membuka. Karena itu di sini tidak ada jalur
untuk mengubah pengaturan, mengirim order, atau membaca API key.
"""
import gzip
import json
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2"}
FILES = {f"/{p.name}": p for p in STATIC.iterdir() if p.suffix in TYPES}
FILES["/"] = FILES["/index.html"]
MAX_ALL, MAX_IP = 40, 16  # sambungan bersamaan: total, dan per alamat IP
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' "
       "'unsafe-inline'; font-src 'self'; connect-src 'self'; img-src data:")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.busy = []           # alamat IP tiap sambungan yang sedang aktif
        self.hist = (0.0, "{}")
        super().__init__(addr, Handler)

    def process_request(self, request, addr):
        # Batasi sambungan supaya pengunjung liar tak menghabiskan RAM bot
        # atau memenuhi semua tempat.
        with self.lock:
            full = (len(self.busy) >= MAX_ALL
                    or self.busy.count(addr[0]) >= MAX_IP)
            if not full:
                self.busy.append(addr[0])
        if full:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, addr)
        except Exception:
            self.leave(addr)
            raise

    def process_request_thread(self, request, addr):
        try:
            super().process_request_thread(request, addr)
        finally:
            self.leave(addr)

    def leave(self, addr):
        with self.lock:
            self.busy.remove(addr[0])

    def handle_error(self, request, addr):
        pass  # koneksi putus itu biasa

    def history(self):
        """Riwayat grafik, dihitung paling sering tiap 2 detik."""
        with self.lock:
            if time.time() - self.hist[0] > 2:
                self.hist = (time.time(), json.dumps(self.engine.history(),
                                                     separators=(",", ":")))
            return self.hist[1]


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "kbot", ""
    timeout = 15

    def log_message(self, *a):
        pass

    def head(self, code, kind, cache="no-store", zipped=False, size=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex")
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()

    @property
    def can_zip(self):
        return "gzip" in self.headers.get("Accept-Encoding", "")

    def reply(self, code, body, kind="text/plain; charset=utf-8",
              cache="no-store"):
        if isinstance(body, str):
            body = body.encode()
        zipped = self.can_zip and len(body) > 1000 and "font" not in kind
        if zipped:
            body = gzip.compress(body, 6)
        self.head(code, kind, cache, zipped, len(body))
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        engine = self.server.engine
        if path in FILES:
            f = FILES[path]
            self.reply(200, f.read_bytes(), TYPES[f.suffix],
                       "max-age=604800" if f.suffix == ".woff2" else "no-cache")
        elif path == "/hist":
            self.reply(200, self.server.history(), "application/json")
        elif path == "/brain":
            self.reply(200, engine.brain, "application/json")
        elif path == "/stream":
            self.stream()
        else:
            self.reply(404, "Tidak ada")

    def stream(self):
        """Kirim keadaan terbaru terus-menerus (SSE), dikompres agar hemat."""
        z = zlib.compressobj(6, zlib.DEFLATED, 31) if self.can_zip else None
        self.head(200, "text/event-stream", zipped=bool(z))
        last = None
        while not self.server.engine.stop.is_set():
            snap = self.server.engine.snap
            if snap is not last:
                last = snap
                raw = f"data: {snap}\n\n".encode()
                if z:
                    raw = z.compress(raw) + z.flush(zlib.Z_SYNC_FLUSH)
                self.wfile.write(raw)
                self.wfile.flush()
            time.sleep(0.2)


def serve(engine, port, host="0.0.0.0"):
    s = Server((host, port), engine)
    threading.Thread(target=s.serve_forever, name="web", daemon=True).start()
    return s
