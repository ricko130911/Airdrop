"""Satu jawaban untuk "apakah bot siap membeli pakai uang asli, dan kalau tidak, kenapa?".

Dipakai bersama oleh dashboard, btc5m-cek, btc5m-live, installer, /healthz, dan Telegram. Dibuat setelah bot hidup
21 jam tanpa satu pun pembelian (26-27 Des) dan tidak ada yang memberi tahu penyebabnya.
Lebar baris teks dijaga <= 44 kolom supaya terbaca di Termux (HP).
"""

from __future__ import annotations

import os
import textwrap

from .ledger import OPEN
from .status import MISS_TXT, _clock, _money

TURN_ON = "jalankan: btc5m-nyala"
# Penahan yang tidak punya kabar Telegram sendiri: dikabarkan bila bertahan IDLE_AFTER detik.
IDLE_CODES, IDLE_AFTER = ("tombol", "api", "saldo"), 600.0


def blocker(auto: dict | None, edge: dict, acc: dict, halted: str = "", any_live: bool = True) -> dict | None:
    """Yang menahan SEMUA pembelian uang asli sekarang: {"code", "why", "fix"}. None = siap membeli.

    ``auto`` = status auto-tembak, ``edge`` = pengaturan beli, ``acc`` = ringkasan buku uang asli, ``halted`` = teks
    rem otomatis bila semua cara beli sedang istirahat, ``any_live`` = ada market berjalan yang boleh uang asli."""
    auto, st = auto or {}, acc.get("settings") or {}
    stakes = [float(v) for v in (edge.get("routine_stake"), st.get("taruhan_maks")) if v]
    stake = min(stakes) if edge.get("routine_mode") and stakes else float(st.get("taruhan_min") or 1.0)

    def no(code: str, why: str, fix: str) -> dict:
        return {"code": code, "why": why, "fix": fix}

    if not auto or auto.get("mode") == "off":
        return no("mati", "auto-tembak tidak aktif (API key atau BOT_AUTO_MODE)", "cek dengan: btc5m-api-cek")
    if not edge.get("enabled", True):
        return no("mati", "pembelian otomatis dimatikan (BOT_STRATEGY)", "BOT_STRATEGY=edge di /etc/btc5m-bot.env")
    if auto.get("mode") != "nyata":
        return no("simulasi", "bot hanya simulasi (BOT_AUTO_MODE)", "BOT_AUTO_MODE=nyata di /etc/btc5m-bot.env")
    if not edge.get("live"):
        return no("simulasi", "uang asli dimatikan (BOT_EDGE_NYATA)", TURN_ON)
    if not any_live:
        return no("simulasi", "tidak ada market yang memakai uang asli (BOT_EDGE_NYATA_ASET)",
                  "BOT_EDGE_NYATA_ASET=BTC-5m,BTC-15m di /etc/btc5m-bot.env")
    if not auto.get("enabled"):
        return no("tombol", "tombol auto-tembak OFF", TURN_ON)
    if not auto.get("ready"):
        error = str(auto.get("last_error") or "").strip()
        return no("api", "API Binance belum tersambung" + (f": {error[:160]}" if error else ""),
                  "dicoba lagi tiap 20 detik; bila tetap gagal: btc5m-api-cek")
    if (st.get("batas_rugi_harian") or 0) > 0 and (acc.get("loss_room_today") or 0.0) < stake:
        return no("batas", f"batas rugi harian {_money(st['batas_rugi_harian'])} tercapai", "lanjut sendiri jam 00.00")
    if not edge.get("target_continue") and acc.get("target_hit"):
        return no("target", f"target harian {_money(acc.get('target_today'))} tercapai", "lanjut sendiri jam 00.00")
    if acc.get("available") is not None and acc["available"] < stake:
        return no("saldo", f"saldo di catatan bot {_money(acc['available'])}, kurang untuk beli {_money(stake)}",
                  "perbarui modal di dashboard (Pengaturan)")
    if halted:
        return no("rem", halted, "lanjut sendiri setelah hasil simulasi pulih")
    return None


def from_state(data: dict) -> dict | None:
    """``blocker`` dari /api/state dashboard (juga dari bot versi lama yang belum menghitungnya sendiri)."""
    assets = data.get("assets") or []
    live = [r for r in (a.get("routine") for a in assets) if r and r.get("live")]
    halted = (live[0].get("rest") or "rem otomatis aktif") if live and all(r.get("halt") for r in live) else ""
    return blocker(data.get("auto"), (data.get("edge") or {}).get("settings") or {}, data.get("account") or {}, halted,
                   bool(live) or not assets or any(a.get("mode") == "nyata" for a in assets))


def markets_text(edge: dict) -> str:
    return " + ".join(str(m).replace("-", " ") for m in edge.get("live_assets") or [])


def _wrap(label: str, text: str) -> list[str]:
    return textwrap.wrap(f"{label}{text}", 43, initial_indent=" ", subsequent_indent="   ",
                         break_on_hyphens=False) or [f" {label}"]


def _ago(seconds: float) -> str:
    minutes = int(max(seconds, 0)) // 60
    return f"{minutes // 1440} hari" if minutes >= 2880 else f"{minutes // 60} jam" if minutes >= 60 else f"{minutes} mnt"


def switch_time(data_dir: str) -> float | None:
    """Kapan tombol auto-tembak terakhir ditekan (file hanya ditulis saat tombolnya ditekan)."""
    try:
        return os.path.getmtime(os.path.join(data_dir, "auto.json"))
    except OSError:
        return None


def _result(name: str, bets: list[dict]) -> str:
    if not bets:
        return f" {name}: belum membeli"
    done = [b for b in bets if b["status"] != OPEN]
    wins = sum(1 for b in done if (b["pnl"] or 0.0) > 0)
    return (f" {name}: {len(bets)} beli · {wins} untung {len(done) - wins} rugi · "
            f"{_money(round(sum(b['pnl'] or 0.0 for b in done), 2), True)}")


def format_ready(data: dict, bets: list[dict], now: float, offset: int | None, pressed: float | None = None,
                 title: str = "SIAP MEMBELI?") -> str:
    """Jawaban singkat untuk HP. ``bets`` = semua taruhan uang asli, ``pressed`` = kapan tombol terakhir ditekan."""
    block, edge = from_state(data), (data.get("edge") or {}).get("settings") or {}
    acc = data.get("account") or {}
    lines = [title]
    if block is None:
        stake = min(float(edge.get("routine_stake") or 0), float((acc.get("settings") or {}).get("taruhan_maks") or 0)) \
            if edge.get("routine_mode") else 0.0
        lines += ["✅ YA, pakai uang asli"] + _wrap("", markets_text(edge)
                                                    + (f" · {_money(stake)} sekali beli" if stake else ""))
    else:
        since = f" (sejak {_clock(pressed, offset, '%d-%m %H:%M')})" if block["code"] == "tombol" and pressed else ""
        lines += ["❌ BELUM"] + _wrap("Sebab: ", block["why"] + since) + _wrap("Perbaiki: ", block["fix"])
    day = float(acc.get("day_start") or now // 86400 * 86400)
    recent = [b for b in bets if b["waktu"] >= now - 86400]
    last = max((b["waktu"] for b in bets), default=None)
    lines.append(" Beli terakhir: " + (f"{_clock(last, offset, '%d-%m %H:%M')} ({_ago(now - last)} lalu)" if last
                                       else "belum pernah"))
    lines += [_result("Hari ini", [b for b in bets if b["waktu"] >= day]), _result("24 jam", recent)]
    live = [a for a in data.get("assets") or [] if (a.get("routine") or {}).get("live")]
    failed = sum(int(a["routine"].get("failed") or 0) for a in live)
    if failed:
        lines.append(f" Order ditolak 24 jam: {failed}")
    if len(recent) < 3:                   # jarang membeli: tunjukkan juga peluang yang dilewati dan sebabnya
        missed: dict[str, int] = {}
        for a in live:
            for kind, n in (a.get("misses") or {}).items():
                if kind not in ("dikirim", "kecil", "uji", "batas"):
                    missed[kind] = missed.get(kind, 0) + int(n)
        if missed:
            lines += _wrap("Peluang dilewati: ", ", ".join(
                f"{MISS_TXT.get(k, k)} {n}x" for k, n in sorted(missed.items(), key=lambda kv: -kv[1])[:4]))
    if data.get("version"):
        lines.append(f" Versi bot: {data['version']}")
    return "\n".join(lines)


def trouble_lines(rows: list[tuple[str, float, str, int]], offset: int | None) -> list[str]:
    """``health.recent_trouble`` untuk HP."""
    out = []
    for name, at, text, n in rows:
        out += _wrap(f"{name}: ", f"{f'{n}x, terakhir ' if n > 1 else ''}{_clock(at, offset, '%d-%m %H:%M')}, {text[:150]}")
    return out or [" Log 24 jam: tidak ada order ditolak atau", "   gangguan API"]


def code_version(root: str | None = None) -> str:
    """7 huruf pertama versi kode yang sedang berjalan ("" bila tidak terbaca). Dibaca langsung dari berkas git:
    layanan berjalan sebagai pengguna lain, sehingga perintah git menolak foldernya."""
    base = os.path.join(root or os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".git")
    try:
        with open(os.path.join(base, "HEAD"), encoding="utf-8") as fh:
            head = fh.read().strip()
        if head.startswith("ref: "):
            ref, head = head[5:], ""
            path = os.path.join(base, ref)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    head = fh.read().strip()
            else:
                with open(os.path.join(base, "packed-refs"), encoding="utf-8") as fh:
                    head = next((ln.split()[0] for ln in fh if ln.strip().endswith(" " + ref)), "")
    except OSError:
        return ""
    return head[:7]
