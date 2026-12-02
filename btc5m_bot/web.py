"""Dashboard web real-time (tanpa framework, cukup pustaka standar Python).

Rute:
  GET  /                 halaman dashboard
  GET  /api/state        data lengkap (grafik ronde, riwayat, event, backtest)
  GET  /api/stream       Server-Sent Events: pembaruan tiap 0,5-1 detik + event
  POST /api/strike       koreksi target manual {"value": 60055.86} atau {"value": null}
  POST /api/bet          catat taruhan asli {"jumlah": 20, "untuk_dimenangkan": 20.41, "sisi"?, "ronde"?}
  POST /api/bet/delete   hapus catatan taruhan {"id": 3}
  POST /api/auto         nyalakan/matikan auto-tembak {"enabled": true}
  POST /api/akun         pengaturan modal {"modal_awal", "taruhan_min", "taruhan_maks", "batas_rugi_harian"}
  GET  /api/taruhan.csv  unduh catatan taruhan
  GET  /api/journal.csv  unduh jurnal sinyal
  GET  /healthz          cek hidup (tanpa password)

Semua rute kecuali /healthz dilindungi password (HTTP Basic, user "admin").
"""

from __future__ import annotations

import base64
import hmac
import json
import math
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from .backtest import load_closes, simulate, summarize
from .binance import BinanceRest
from .config import Settings
from .engine import BotEngine

USERNAME = "admin"


def _json_default(value: object) -> object:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return str(value)


def _dumps(data: object) -> bytes:
    return json.dumps(data, default=_json_default, separators=(",", ":")).encode()


class BacktestWorker:
    """Hitung ringkasan backtest di latar belakang (tiap 6 jam) untuk ditampilkan di dashboard."""

    def __init__(self, cfg: Settings, days: float = 2.0, cache_dir: str | None = "data/cache",
                 every: float = 6 * 3600, delay: float = 20.0) -> None:
        self.cfg, self.days, self.cache_dir = cfg, days, cache_dir
        self.every, self.delay = every, delay
        self.summary: dict | None = None
        self.status = "menunggu"

    def start(self) -> None:
        threading.Thread(target=self._loop, name="backtest", daemon=True).start()

    def _loop(self) -> None:
        time.sleep(self.delay)
        while True:
            self.run_once()
            time.sleep(self.every)

    def run_once(self) -> None:
        self.status = "menghitung"
        try:
            end_s = int(time.time()) // self.cfg.round_seconds * self.cfg.round_seconds
            start_s = end_s - int(self.days * 86400) - 1800
            closes, _ = load_closes(BinanceRest(timeout=15.0), self.cfg.symbol, start_s, end_s,
                                    self.cache_dir)
            res = simulate(closes, start_s, self.cfg, taus=(10,))
            summary = summarize(res, self.cfg)
            summary["days"] = self.days
            summary["computed_at"] = time.time()
            self.summary = summary
            self.status = "siap"
        except Exception as exc:  # pragma: no cover - tergantung jaringan
            self.status = f"gagal: {exc.__class__.__name__}"


class Dashboard:
    def __init__(self, engine: BotEngine, password: str, backtest: BacktestWorker | None = None,
                 zone_offset_minutes: int | None = None) -> None:
        self.engine = engine
        self.password = password
        self.backtest = backtest
        self.zone_offset_minutes = zone_offset_minutes
        self._page: bytes | None = None

    def page(self) -> bytes:
        if self._page is None or os.environ.get("BOT_DASHBOARD_DEV"):
            self._page = resources.files("btc5m_bot").joinpath("static/index.html").read_bytes()
        return self._page

    def check_auth(self, header: str | None) -> bool:
        if not header or not header.startswith("Basic "):
            return False
        try:
            user, _, pwd = base64.b64decode(header[6:]).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            return False
        return hmac.compare_digest(user, USERNAME) & hmac.compare_digest(pwd, self.password)

    def full_state(self) -> dict:
        data = self.engine.snapshot(full=True)
        data["backtest"] = self.backtest.summary if self.backtest else None
        data["backtest_status"] = self.backtest.status if self.backtest else "mati"
        data["zone_offset_minutes"] = self.zone_offset_minutes
        return data

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "btc5m-bot"
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: object) -> None:  # senyapkan log akses
                pass

            def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _authorized(self) -> bool:
                if app.check_auth(self.headers.get("Authorization")):
                    return True
                self._send(401, "Butuh login".encode(), "text/plain; charset=utf-8",
                           {"WWW-Authenticate": 'Basic realm="BTC 5M Sniper", charset="UTF-8"'})
                return False

            def do_HEAD(self) -> None:
                self.do_GET()

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/healthz":
                    self._send(200, b"ok", "text/plain")
                    return
                if not self._authorized():
                    return
                if path in ("/", "/index.html"):
                    self._send(200, app.page(), "text/html; charset=utf-8")
                elif path == "/api/state":
                    self._send(200, _dumps(app.full_state()), "application/json")
                elif path == "/api/stream":
                    self._stream()
                elif path == "/api/taruhan.csv":
                    lp = app.engine.ledger.path
                    body = open(lp, "rb").read() if lp and os.path.exists(lp) else b""
                    self._send(200, body, "text/csv; charset=utf-8",
                               {"Content-Disposition": 'attachment; filename="taruhan.csv"'})
                elif path == "/api/journal.csv":
                    jp = app.engine.journal.path
                    body = open(jp, "rb").read() if jp and os.path.exists(jp) else b""
                    self._send(200, body, "text/csv; charset=utf-8",
                               {"Content-Disposition": 'attachment; filename="jurnal_sinyal.csv"'})
                else:
                    self._send(404, b"tidak ditemukan", "text/plain")

            def _json_body(self) -> dict:
                length = min(int(self.headers.get("Content-Length") or 0), 4000)
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError("format salah")
                return data

            def _fail(self, message: str) -> None:
                self._send(400, _dumps({"ok": False, "error": message}), "application/json")

            def do_POST(self) -> None:
                if not self._authorized():
                    return
                path = self.path.split("?", 1)[0]
                try:
                    payload = self._json_body()
                except (ValueError, TypeError, json.JSONDecodeError):
                    self._fail("data tidak valid")
                    return
                try:
                    if path == "/api/strike":
                        value = payload.get("value")
                        value = None if value in (None, "") else float(value)
                        if value is not None and not (0 < value < 10_000_000):
                            raise ValueError("angka di luar jangkauan")
                        app.engine.set_manual_strike(value)
                        result: dict = {"ok": True}
                    elif path == "/api/bet":
                        side = payload.get("sisi") or None
                        ronde = payload.get("ronde")
                        bet = app.engine.add_bet(float(payload["jumlah"]), float(payload["untuk_dimenangkan"]),
                                                 side=side, round_start=int(ronde) if ronde else None)
                        result = {"ok": True, "bet": bet}
                    elif path == "/api/bet/delete":
                        result = {"ok": app.engine.delete_bet(int(payload["id"]))}
                    elif path == "/api/auto":
                        result = {"ok": True, "auto": app.engine.set_auto_enabled(bool(payload.get("enabled")))}
                    elif path == "/api/akun":
                        fields = ("modal_awal", "taruhan_min", "taruhan_maks", "batas_rugi_harian")
                        values = {k: float(payload[k]) for k in fields if payload.get(k) not in (None, "")}
                        result = {"ok": True, "account": app.engine.update_account(**values)}
                    else:
                        self._send(404, b"tidak ditemukan", "text/plain")
                        return
                except KeyError as exc:
                    self._fail(f"kolom {exc.args[0]} wajib diisi")
                    return
                except (ValueError, TypeError) as exc:
                    self._fail(str(exc) or "data tidak valid")
                    return
                self._send(200, _dumps(result), "application/json")

            def _stream(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.close_connection = True
                last_id = int(self.headers.get("Last-Event-ID") or 0) or max(
                    (e["id"] for e in app.engine.events_since(0)), default=0)
                last_round = None
                try:
                    self.wfile.write(b"retry: 2000\n\n")
                    while True:
                        snap = app.engine.snapshot()
                        events = app.engine.events_since(last_id)
                        if events:
                            last_id = events[-1]["id"]
                        snap["events"] = events
                        rnd = (snap.get("round") or {}).get("start")
                        if rnd != last_round and last_round is not None:
                            snap["new_round"] = True
                        last_round = rnd
                        self.wfile.write(b"id: " + str(last_id).encode() + b"\ndata: " + _dumps(snap) + b"\n\n")
                        self.wfile.flush()
                        left = (snap.get("round") or {}).get("left", 999)
                        time.sleep(0.5 if left <= 30 else 1.0)
                except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                    return

        return Handler


def serve(engine: BotEngine, host: str = "127.0.0.1", port: int = 8080, password: str | None = None,
          backtest_days: float = 2.0, zone_offset_minutes: int | None = None) -> None:
    password = password or os.environ.get("BOT_DASHBOARD_PASSWORD", "").strip()
    generated = False
    if not password:
        password = secrets.token_urlsafe(12)
        generated = True
    worker = BacktestWorker(engine.cfg, days=backtest_days) if backtest_days > 0 else None
    engine.zone_offset_minutes = zone_offset_minutes
    dash = Dashboard(engine, password, worker, zone_offset_minutes)
    server = ThreadingHTTPServer((host, port), dash.make_handler())
    server.daemon_threads = True

    print(f"Dashboard: http://{host}:{port}  (user: {USERNAME})")
    if generated:
        print(f"Password dibuat otomatis (simpan!): {password}")
        print("Atur sendiri lewat variabel BOT_DASHBOARD_PASSWORD atau opsi --password.")
    engine.add_listener(lambda e: print(f"[{e['type']}] {e['message']}", flush=True)
                        if e["type"] in ("signal", "cancel", "warning", "settle", "strike") else None)
    engine.start()
    if worker:
        worker.start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nDashboard dihentikan.")
    finally:
        engine.stop()
        server.server_close()
