"""Perintah `cek-vps` (btc5m-cek di VPS): cek kesehatan VPS dan bot dalam satu kali jalan.

Memeriksa server (hidup sejak, beban, RAM, disk), layanan systemd bot & Caddy, dashboard lokal dan
publik, kesegaran data tiap aset, auto-tembak, Telegram, ping Binance, dan peringatan di log 1 jam
terakhir. Tidak pernah menampilkan API key, secret atau password.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request

OK, WARN, FAIL, INFO = "OK", "!", "GAGAL", "INFO"
SERVICE = "btc5m-bot"


def _run(cmd: list[str], timeout: float = 8.0) -> str | None:
    if shutil.which(cmd[0]) is None:
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def _duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} hari {h} jam"
    if h:
        return f"{h} jam {m} mnt"
    return f"{m} mnt" if m else f"{seconds} dtk"


def _mb(n: float) -> str:
    return f"{n / 1024 / 1024 / 1024:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 / 1024:.0f} MB"


# ------------------------------------------------------------------ server
def check_server() -> tuple[str, str]:
    parts, status = [], OK
    try:
        with open("/proc/uptime", encoding="utf-8") as fh:
            parts.append(f"hidup {_duration(float(fh.read().split()[0]))}")
    except (OSError, ValueError, IndexError):
        pass
    try:
        load = os.getloadavg()[0]
        cpus = os.cpu_count() or 1
        if load > 2 * cpus:
            status = WARN
        parts.append(f"beban {load:.2f} ({cpus} CPU)")
    except OSError:
        pass
    try:
        info = {}
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0]) * 1024
        total, avail = info.get("MemTotal", 0), info.get("MemAvailable", 0)
        if total:
            if avail / total < 0.10:
                status = WARN
            parts.append(f"RAM bebas {_mb(avail)} ({avail / total:.0%})")
    except (OSError, ValueError, IndexError):
        pass
    try:
        du = shutil.disk_usage("/")
        if du.free / du.total < 0.10 or du.free < 1024 ** 3:
            status = WARN
        parts.append(f"disk bebas {_mb(du.free)} ({du.free / du.total:.0%})")
    except OSError:
        pass
    return status, " · ".join(parts) or "tidak terbaca"


def check_service(name: str, label_ok: str = "aktif") -> tuple[str, str]:
    state = _run(["systemctl", "is-active", name])
    if state is None:
        return INFO, "systemctl tidak tersedia (bukan VPS systemd?)"
    if state != "active":
        return FAIL, f"{state or 'tidak aktif'} → jalankan: systemctl restart {name}"
    detail = label_ok
    show = _run(["systemctl", "show", name, "-p", "ActiveEnterTimestamp", "-p", "NRestarts"]) or ""
    props = dict(line.split("=", 1) for line in show.splitlines() if "=" in line)
    since = props.get("ActiveEnterTimestamp", "").strip()
    if since:
        detail += f" sejak {since}"
    restarts = props.get("NRestarts", "0").strip()
    if restarts.isdigit() and int(restarts) > 0:
        detail += f" · dimulai ulang otomatis {restarts}x (cek log bila sering)"
    return OK, detail


# ------------------------------------------------------------------ dashboard
def _get(url: str, password: str | None = None, timeout: float = 8.0, proxy: bool = False) -> tuple[int, bytes]:
    import base64

    req = urllib.request.Request(url)
    if password:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"admin:{password}".encode()).decode())
    handlers = [] if proxy else [urllib.request.ProxyHandler({})]
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if hasattr(exc, "read") else b""


def public_domain(caddyfile: str = "/etc/caddy/Caddyfile") -> str | None:
    try:
        with open(caddyfile, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"^\s*([a-z0-9][a-z0-9.-]*\.[a-z]{2,})\s*\{", line.strip().lower())
                if m:
                    return m.group(1)
    except OSError:
        return None
    return None


def check_dashboard(url: str, domain: str | None) -> list[tuple[str, str, str]]:
    rows = []
    try:
        code, body = _get(url.rstrip("/") + "/healthz", timeout=5)
        text = body.decode(errors="replace").strip()[:120]
        rows.append(("Dashboard", OK if code == 200 else FAIL,
                     f"lokal {text}" if code == 200 else f"lokal error {code}: {text}"))
    except (urllib.error.URLError, OSError) as exc:
        rows.append(("Dashboard", FAIL, f"lokal tidak terjangkau ({exc.__class__.__name__}) → "
                                        f"systemctl status {SERVICE}"))
    if domain:
        try:
            code, _ = _get(f"https://{domain}/healthz", timeout=10, proxy=True)
            rows.append(("HTTPS publik", OK if code == 200 else WARN, f"https://{domain} → {code}"))
        except (urllib.error.URLError, OSError) as exc:
            rows.append(("HTTPS publik", WARN, f"https://{domain} tidak terjangkau dari VPS sendiri "
                                               f"({exc.__class__.__name__}); coba buka dari HP"))
    return rows


def check_bot(state: dict, now: float | None = None) -> list[tuple[str, str, str]]:
    now = now if now is not None else time.time()
    rows = []
    quiet_ok = []
    for a in state.get("assets") or []:
        age = a.get("age")
        name = a.get("label") or a.get("asset", "?")
        if not a.get("ready") or a.get("price") is None:
            rows.append((f"Data {name}", WARN, "belum ada data (bot baru mulai?)"))
            continue
        status = OK if age is None or age < 15 else (WARN if age < 60 else FAIL)
        bits = [f"harga {a['price']:,.2f}"]
        if age is not None:
            bits.append(f"diperbarui {age:.0f} dtk lalu")
        bits.append("WebSocket" if a.get("ws") else "REST (WebSocket putus)")
        if a.get("ws") is False and status == OK:
            status = WARN
        bits.append(f"mode {a.get('mode')}")
        if status == OK and a.get("relative"):
            quiet_ok.append(name)          # saham/komoditas sehat: diringkas jadi satu baris
            continue
        rows.append((f"Data {name}", status, " · ".join(bits)))
    if quiet_ok:
        rows.append(("Data saham/komoditas", OK, f"{len(quiet_ok)} market sehat: " + ", ".join(quiet_ok)))
    if state.get("clock_synced") is False:
        rows.append(("Jam", WARN, "belum sinkron dengan server Binance"))

    auto = state.get("auto")
    if auto:
        status = OK if auto.get("ready") and not auto.get("last_error") else WARN
        detail = (f"{'ON' if auto.get('enabled') else 'OFF'} · mode {auto.get('mode')} · "
                  f"API {'siap' if auto.get('ready') else 'belum siap'}")
        if auto.get("last_error"):
            detail += f" · error terakhir: {auto['last_error']}"
        if not auto.get("enabled"):
            status = WARN
        rows.append(("Auto-tembak", status, detail))
    else:
        rows.append(("Auto-tembak", INFO, "tidak dikonfigurasi"))

    tg = state.get("telegram") or {}
    if tg.get("enabled"):
        bad = tg.get("failed", 0) and tg.get("last_error")
        rows.append(("Telegram", WARN if bad else OK,
                     f"aktif · {tg.get('sent', 0)} terkirim · {tg.get('failed', 0)} gagal (sejak bot mulai)"
                     + (f" · error: {tg['last_error']}" if bad else "")))
    else:
        rows.append(("Telegram", INFO, "tidak aktif"))

    ping = state.get("ping") or {}
    if ping:
        parts = [f"{k} {ping[k]:.0f} ms" for k in ("data", "api", "stream") if isinstance(ping.get(k), (int, float))]
        worst = max([ping[k] for k in ("data", "api") if isinstance(ping.get(k), (int, float))] or [0])
        missing = [k for k in ("data", "api") if k in ping and ping[k] is None]
        rows.append(("Ping Binance", FAIL if missing else (WARN if worst > 300 else OK),
                     " · ".join(parts) + (f" · {', '.join(missing)} tidak terjangkau" if missing else "")))

    acc = state.get("account") or {}
    if acc.get("stop_today"):
        rows.append(("Uang asli", WARN, "batas rugi harian tercapai: bot berhenti membeli sampai besok"))
    return rows


def check_log(minutes: int = 60) -> tuple[str, str] | None:
    out = _run(["journalctl", "-u", SERVICE, "--since", f"-{minutes}min", "--no-pager", "-o", "cat"], timeout=15)
    if out is None:
        return None
    lines = out.splitlines()
    crashes = [ln for ln in lines if "Traceback" in ln]
    warns = [ln for ln in lines if re.search(r"\[\w+(?: \w+)? warning\]", ln)]
    if not crashes and not warns:
        return OK, f"tidak ada peringatan {minutes} menit terakhir"
    detail = f"{len(warns)} peringatan" + (f", {len(crashes)} crash" if crashes else "")
    if warns:
        detail += " · terakhir: " + warns[-1][:160]
    return (FAIL if crashes else WARN), detail


def recent_trouble(hours: float = 24.0, now: float | None = None) -> list[tuple[str, float, str, int]]:
    """Yang membuat bot tidak membeli, dari log layanan: [(judul, waktu terakhir, keterangan, berapa kali)].

    Order yang ditolak, gangguan API prediksi, dan rentang waktu saat layanannya mati (minimal 5 menit)."""
    out = _run(["journalctl", "-u", SERVICE, "--since", f"-{hours:.0f}h", "--no-pager", "-o", "short-unix"], timeout=25)
    found: dict[str, list] = {}
    gaps, stopped = [], None
    for line in (out or "").splitlines():
        m = re.match(r"(\d+(?:\.\d+)?) \S+ (\S+?)(?:\[\d+\])?: (.*)", line)
        if not m:
            continue
        at, sender, text = float(m[1]), m[2], m[3]
        if sender == "systemd":
            if text.startswith("Stopped "):
                stopped = at
            elif text.startswith("Started ") and stopped is not None:
                gaps.append((stopped, at))
                stopped = None
            continue
        if "❌ GAGAL" in text:
            name, text = "Order ditolak", text.split("dtk. ", 1)[-1]
        elif re.search(r" warning\] (Auto-tembak|API prediksi)", text):
            name, text = "Gangguan API", re.split(r"warning\] (?:Auto-tembak: )?", text, maxsplit=1)[-1]
        else:
            continue
        item = found.setdefault(name, [at, text, 0])
        item[0], item[1], item[2] = at, text, item[2] + 1
    if stopped is not None:
        gaps.append((stopped, now if now is not None else time.time()))
    rows = [(name, at, text.strip(), n) for name, (at, text, n) in found.items()]
    return rows + [("Bot sempat mati", a, _duration(b - a), 1) for a, b in gaps if b - a >= 300]


def format_rows(rows: list[tuple[str, str, str]]) -> str:
    out = []
    for label, status, detail in rows:
        tag = {OK: "[OK]   ", WARN: "[!]    ", FAIL: "[GAGAL]", INFO: "[INFO] "}.get(status, "[?]    ")
        out.append(f"{tag} {label:<13} {detail}")
    problems = sum(1 for _, s, _ in rows if s == FAIL)
    warns = sum(1 for _, s, _ in rows if s == WARN)
    if problems:
        out.append(f"\nKESIMPULAN: ADA MASALAH ({problems} gagal, {warns} peringatan). Lihat baris [GAGAL] di atas.")
    elif warns:
        out.append(f"\nKESIMPULAN: bot jalan, ada {warns} peringatan kecil.")
    else:
        out.append("\nKESIMPULAN: SEMUA NORMAL ✓")
    return "\n".join(out)
