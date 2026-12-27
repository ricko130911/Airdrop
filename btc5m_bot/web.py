"""Dashboard web real-time (tanpa framework, cukup pustaka standar Python).

Rute:
  GET  /                 halaman dashboard
  GET  /api/state        data lengkap (grafik ronde, riwayat, event, backtest)
  GET  /api/stream       Server-Sent Events: pembaruan tiap 0,5-1 detik + event
  POST /api/strike       koreksi target manual {"value": 60055.86} atau {"value": null}
  POST /api/bet          catat taruhan asli {"jumlah": 20, "untuk_dimenangkan": 20.41, "sisi"?, "ronde"?}
  POST /api/bet/delete   hapus catatan taruhan {"id": 3}
  POST /api/auto         nyalakan/matikan auto-tembak {"enabled": true}
  POST /api/akun         pengaturan modal {"modal_awal", "taruhan_min", "taruhan_maks", "batas_rugi_harian",
                         "untung_min", "target_harian", "ikut_saldo"}
  GET  /api/simulasi     riwayat & hasil simulasi semua market, ?jam=24 (0 = semua)
  GET  /api/taruhan.csv  unduh catatan taruhan
  GET  /api/journal.csv  unduh jurnal sinyal
  GET  /healthz          cek hidup tanpa password: 200 "ok", atau 503 bila loop bot macet; ditambah siap membeli atau
                         tertahan apa (satu kata) dan versi kodenya, tanpa angka uang

Multi-market: ?aset=ETH memilih aset (bawaan durasi terpendek), ?aset=ETH&durasi=15m memilih
market tertentu (durasi 5m/15m/1h); bawaan market pertama. Catatan taruhan uang asli, pengaturan
modal dan tombol auto-tembak dipakai bersama semua market.

Semua rute kecuali /healthz dilindungi password (HTTP Basic, user "admin").
"""

from __future__ import annotations

import base64
import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs

from .backtest import load_closes, simulate, summarize
from .binance import BinanceRest
from .config import Settings
from .engine import BotEngine
from .ledger import OPEN, result_key
from .ready import code_version
from .rounds import parse_durations
from .simlog import sim_report

USERNAME = "admin"
VERSION = code_version()         # dibaca saat bot dinyalakan: versi yang BERJALAN, bukan yang baru diunduh
SIM_ROWS = 100                   # riwayat simulasi di dashboard (lengkapnya: btc5m-sim --jam 0 --baris 0)


def sim_brief(ledger) -> dict:
    """Ringkasan singkat pembukuan simulasi satu market (untuk tab & tabel dashboard)."""
    out, pnl = {"wins": 0, "losses": 0}, 0.0
    with ledger.lock:
        for b in ledger.bets:
            if b["status"] != OPEN:
                out[result_key(b)] += 1
                pnl += float(b.get("pnl") or 0.0)
    return {**out, "pnl": round(pnl, 2)}


def trial_brief(ledger) -> dict:
    """Ringkasan taruhan uji satu market (BOT_HANYA_BESAR): peluang market uang asli yang dibatasi,
    dicatat di simulasi."""
    wins = losses = pending = 0
    pnl = 0.0
    for b in ledger.trial_bets():
        if b.get("status") == "TERBUKA":
            pending += 1
            continue
        if float(b.get("pnl") or 0.0) > 0:
            wins += 1
        else:
            losses += 1
        pnl += float(b.get("pnl") or 0.0)
    return {"wins": wins, "losses": losses, "open": pending, "pnl": round(pnl, 2)}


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
    def __init__(self, engines: "BotEngine | dict[str, BotEngine]", password: str,
                 backtest: "BacktestWorker | dict[str, BacktestWorker] | None" = None,
                 zone_offset_minutes: int | None = None) -> None:
        if isinstance(engines, BotEngine):
            engines = {engines.market: engines}
        if not engines:
            raise ValueError("minimal satu engine")
        # Kunci = market ('BTC-5m', 'ETH-15m', ...), apa pun kunci yang diberikan.
        self.engines: dict[str, BotEngine] = {eng.market: eng for eng in engines.values()}
        self.engine = next(iter(self.engines.values()))      # engine utama (market pertama)
        self.password = password
        if isinstance(backtest, BacktestWorker):
            backtest = {self.engine.market: backtest}
        self.backtests: dict[str, BacktestWorker] = dict(backtest or {})
        self.zone_offset_minutes = zone_offset_minutes
        self._page: bytes | None = None

    @property
    def backtest(self) -> BacktestWorker | None:
        return self.backtests.get(self.engine.market)

    def pick(self, path: str, payload: dict | None = None) -> BotEngine:
        """Engine untuk ?aset=ETH&durasi=15m (atau ?pasar=ETH-15m, atau kolom yang sama di body).

        Hanya aset: durasi terpendek aset itu. Hanya durasi: aset utama. Kosong: engine utama."""
        query = parse_qs(path.split("?", 1)[1]) if "?" in path else {}

        def arg(name: str) -> str:
            return ((query.get(name) or [""])[0] or str((payload or {}).get(name) or "")).strip()

        asset, tf = arg("aset").upper(), arg("durasi")
        market = arg("pasar")
        if market:
            asset, _, tf = market.replace(" ", "-").partition("-")
            asset = asset.upper()
        if not asset and not tf:
            return self.engine
        if tf:
            tf = parse_durations(tf)[0]
        found = [e for e in self.engines.values() if (not asset or e.asset == asset) and (not tf or e.tf == tf)]
        if not found:
            want = " ".join(x for x in (asset, tf) if x)
            raise ValueError(f"market {want} tidak aktif (aktif: {', '.join(self.engines)})")
        found.sort(key=lambda e: (e.asset != self.engine.asset, e.cfg.round_seconds))
        return found[0]

    def assets(self) -> list[dict]:
        """Ringkasan singkat semua market (aset x durasi) untuk tab di dashboard."""
        out = []
        now = time.time()
        for name, eng in self.engines.items():
            st = eng.state
            dec = st.get("decision") or {}
            edge = dict(eng.edge_status)
            out.append({
                "key": name,
                "asset": eng.asset,
                "group": eng.group,
                "title": eng.title,
                "relative": eng.relative,
                "tf": eng.tf,
                "label": eng.label,
                "round_seconds": eng.cfg.round_seconds,
                "left": (st.get("round") or {}).get("left"),
                "misses": dict(eng.edge_misses),
                "price": st.get("price"),
                "strike": st.get("strike"),
                "p_up": st.get("p_up"),
                "side": dec.get("side"),
                "mode": eng.edge_mode(),
                "note": eng.mode_note(),
                "sim": sim_brief(eng.sim_ledger),
                "trial": trial_brief(eng.sim_ledger),
                "certain": eng.certain_info(),
                "routine": eng.routine_info(),
                "tracking": eng.tracking() if eng.relative else None,
                "edge_reason": edge.get("reason"),
                "edge_ok": edge.get("ok"),
                "ready": bool(st),
                "ws": st.get("ws"),
                "age": (now - eng.last_step_wall) if eng.last_step_wall else None,
            })
        return out

    def health(self, stale_after: float = 30.0, startup_grace: float = 180.0) -> tuple[bool, str]:
        """Sehat bila loop tiap market berdetak < 30 dtk lalu (masa mulai 3 menit dimaklumi)."""
        now = time.time()
        late = []
        for eng in self.engines.values():
            if not eng.last_step_wall:
                if now - eng.started_at > startup_grace:
                    late.append(f"{eng.label} belum jalan")
                continue
            age = now - eng.last_step_wall
            if age > stale_after:
                late.append(f"{eng.label} macet {age:.0f} dtk")
        if late:
            return False, "macet: " + ", ".join(late)
        if any(not eng.last_step_wall for eng in self.engines.values()):
            return True, "ok (memulai)"
        return True, "ok"

    def health_text(self, text: str) -> str:
        """Jawaban /healthz: siap membeli atau tertahan apa (satu kata), dan versinya. Tanpa angka uang atau wallet."""
        block = self.engine.blocked()
        return (f"{text} · beli: {'siap' if block is None else 'tertahan (' + block['code'] + ')'}"
                + (f" · versi {VERSION}" if VERSION else ""))

    def sync_account_settings(self) -> None:
        """Pengaturan modal dipakai bersama; salin ke pembukuan simulasi tiap aset."""
        for eng in self.engines.values():
            eng.sim_ledger.settings = eng.ledger.settings

    def simulation(self, hours: float = 24.0) -> dict:
        """Riwayat simulasi semua market (terpisah dari buku uang asli)."""
        bets = []
        for eng in self.engines.values():
            with eng.sim_ledger.lock:
                bets += [dict(b) for b in eng.sim_ledger.bets]
        bets.sort(key=lambda b: (b["waktu"], b["id"]))
        return sim_report(bets, self.engine.clock.now(), hours, rows=SIM_ROWS)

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

    def full_state(self, engine: BotEngine | None = None) -> dict:
        engine = engine or self.engine
        data = engine.snapshot(full=True)
        worker = self.backtests.get(engine.market)
        data["backtest"] = worker.summary if worker else None
        data["backtest_status"] = worker.status if worker else "mati"
        data["zone_offset_minutes"] = self.zone_offset_minutes
        data["version"] = VERSION
        data["assets"] = self.assets()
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
                           {"WWW-Authenticate": 'Basic realm="5M Sniper", charset="UTF-8"'})
                return False

            def do_HEAD(self) -> None:
                self.do_GET()

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/healthz":
                    healthy, text = app.health()
                    self._send(200 if healthy else 503, app.health_text(text).encode(), "text/plain; charset=utf-8")
                    return
                if not self._authorized():
                    return
                try:
                    engine = app.pick(self.path)
                except ValueError as exc:
                    self._send(404, str(exc).encode(), "text/plain; charset=utf-8")
                    return
                if path in ("/", "/index.html"):
                    self._send(200, app.page(), "text/html; charset=utf-8")
                elif path == "/api/state":
                    self._send(200, _dumps(app.full_state(engine)), "application/json")
                elif path == "/api/stream":
                    self._stream(engine)
                elif path == "/api/simulasi":
                    query = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
                    try:
                        hours = float((query.get("jam") or ["24"])[0])
                        if not 0 <= hours <= 24 * 366:
                            raise ValueError
                    except ValueError:
                        self._send(400, b"jam harus angka 0-8784", "text/plain; charset=utf-8")
                        return
                    self._send(200, _dumps(app.simulation(hours)), "application/json")
                elif path == "/api/taruhan.csv":
                    lp = app.engine.ledger.path
                    body = open(lp, "rb").read() if lp and os.path.exists(lp) else b""
                    self._send(200, body, "text/csv; charset=utf-8",
                               {"Content-Disposition": 'attachment; filename="taruhan.csv"'})
                elif path == "/api/journal.csv":
                    jp = engine.journal.path
                    body = open(jp, "rb").read() if jp and os.path.exists(jp) else b""
                    name = f"jurnal_sinyal_{engine.asset.lower()}_{engine.tf}.csv"
                    self._send(200, body, "text/csv; charset=utf-8",
                               {"Content-Disposition": f'attachment; filename="{name}"'})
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
                    engine = app.pick(self.path, payload)
                    if path == "/api/strike":
                        value = payload.get("value")
                        value = None if value in (None, "") else float(value)
                        if value is not None and not (0 < value < 10_000_000):
                            raise ValueError("angka di luar jangkauan")
                        engine.set_manual_strike(value)
                        result: dict = {"ok": True}
                    elif path == "/api/bet":
                        side = payload.get("sisi") or None
                        ronde = payload.get("ronde")
                        bet = engine.add_bet(float(payload["jumlah"]), float(payload["untuk_dimenangkan"]),
                                             side=side, round_start=int(ronde) if ronde else None)
                        result = {"ok": True, "bet": bet}
                    elif path == "/api/bet/delete":
                        result = {"ok": app.engine.delete_bet(int(payload["id"]))}
                    elif path == "/api/auto":
                        result = {"ok": True, "auto": app.engine.set_auto_enabled(bool(payload.get("enabled")))}
                    elif path == "/api/akun":
                        fields = ("modal_awal", "taruhan_min", "taruhan_maks", "batas_rugi_harian", "untung_min",
                                  "target_harian", "ikut_saldo")
                        values = {k: float(payload[k]) for k in fields if payload.get(k) not in (None, "")}
                        account = app.engine.update_account(**values)
                        app.sync_account_settings()
                        result = {"ok": True, "account": account}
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

            def _stream(self, engine: BotEngine) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.close_connection = True
                last_id = int(self.headers.get("Last-Event-ID") or 0) or max(
                    (e["id"] for e in engine.events_since(0)), default=0)
                last_round = None
                try:
                    self.wfile.write(b"retry: 2000\n\n")
                    while True:
                        snap = engine.snapshot()
                        snap["assets"] = app.assets()
                        events = engine.events_since(last_id)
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


# Koneksi yang ditutup klien (HP mengunci layar, tab ditutup, Caddy menutup koneksi lama) itu normal.
CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)


class DashboardServer(ThreadingHTTPServer):
    """Server dashboard: koneksi yang diputus klien tidak dicetak sebagai Traceback (bukan crash)."""

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        if isinstance(sys.exc_info()[1], CLIENT_GONE):
            return
        super().handle_error(request, client_address)


def serve(engines: "BotEngine | dict[str, BotEngine]", host: str = "127.0.0.1", port: int = 8080,
          password: str | None = None, backtest_days: float = 2.0,
          zone_offset_minutes: int | None = None) -> None:
    password = password or os.environ.get("BOT_DASHBOARD_PASSWORD", "").strip()
    generated = False
    if not password:
        password = secrets.token_urlsafe(12)
        generated = True
    if isinstance(engines, BotEngine):
        engines = {engines.market: engines}
    engines = {eng.market: eng for eng in engines.values()}
    workers: dict[str, BacktestWorker] = {}
    for i, (name, eng) in enumerate(engines.items()):
        eng.zone_offset_minutes = zone_offset_minutes
        if backtest_days > 0:   # backtest tiap market bergantian supaya tidak membebani VPS bersamaan
            workers[name] = BacktestWorker(eng.cfg, days=backtest_days, delay=20.0 + 180.0 * i)
    dash = Dashboard(engines, password, workers, zone_offset_minutes)
    server = DashboardServer((host, port), dash.make_handler())

    print(f"Dashboard: http://{host}:{port}  (user: {USERNAME})")
    if generated:
        print(f"Password dibuat otomatis (simpan!): {password}")
        print("Atur sendiri lewat variabel BOT_DASHBOARD_PASSWORD atau opsi --password.")
    for name, eng in engines.items():
        eng.add_listener(lambda e, name=eng.label: print(f"[{name} {e['type']}] {e['message']}", flush=True)
                         if e["type"] in ("auto", "bet", "warning", "settle", "strike") else None)
        eng.start()
    for worker in workers.values():
        worker.start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nDashboard dihentikan.")
    finally:
        for eng in engines.values():
            eng.stop()
        server.server_close()
