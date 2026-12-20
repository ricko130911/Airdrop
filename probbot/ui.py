"""Terminal look (rich): banner, menu, reports, demo cards, results and dashboard.

Everything is sized for a phone in portrait (about 40-50 columns) and uses only
single-width symbols so borders stay straight in Termux.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone

import pandas as pd
from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from .report import fmt_pct, fmt_signed

BANNER = (
    "╔═╗╦═╗╔═╗╔╗ ╔╗ ╔═╗╔╦╗",
    "╠═╝╠╦╝║ ║╠╩╗╠╩╗║ ║ ║ ",
    "╩  ╩╚═╚═╝╚═╝╚═╝╚═╝ ╩ ",
)
GRADIENT = ("#00e5ff", "#7c4dff", "#ff4081")
SPARKS = "▁▂▃▄▅▆▇█"
BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
OK, BAD, WARN, ACCENT = "green", "red", "yellow", "magenta"

MENU = (
    ("1", "◈", "Demo mesin (data sintetis)"),
    ("2", "✓", "Cek API Polymarket"),
    ("3", "▶", "Jalankan riset"),
    ("4", "◉", "Pantau progres"),
    ("5", "▦", "Lihat hasil"),
    ("6", "◷", "Jadwal harian (24 jam)"),
    ("7", "■", "Hentikan proses"),
    ("8", "↻", "Update dari GitHub"),
    ("9", "⚔", "Dua-Sisi UP+DOWN + web neon (simulasi)"),
    ("10", "◎", "Polybid 99¢ (simulasi lama)"),
    ("0", "✕", "Keluar"),
)
CHECK_LOOK = {"lulus": ("✓", OK), "peringatan": ("!", WARN), "gagal": ("✗", BAD)}
STATE_LOOK = {
    "berjalan": ("● BERJALAN", OK),
    "selesai": ("✓ SELESAI", OK),
    "gagal": ("✗ GAGAL", BAD),
    "dihentikan": ("■ DIHENTIKAN", WARN),
    "terputus": ("■ TERHENTI", WARN),
}


# --- small helpers -------------------------------------------------------------

def _hex_lerp(a: str, b: str, t: float) -> str:
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


def gradient(line: str, stops=GRADIENT) -> Text:
    text = Text()
    span = max(len(line) - 1, 1)
    for i, char in enumerate(line):
        pos = i / span * (len(stops) - 1)
        k = min(int(pos), len(stops) - 2)
        text.append(char, style="bold " + _hex_lerp(stops[k], stops[k + 1], pos - k))
    return text


def tanggal(ts: float) -> str:
    d = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    return f"{d.day} {BULAN[d.month - 1]} {d.year}"


def durasi(seconds: float) -> str:
    """Clock-style duration: 4:05 or 1:02:03."""
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _ribuan(x) -> str:
    """Whole number with Indonesian thousands dots: 26740 -> 26.740."""
    return f"{round(float(x)):,}".replace(",", ".")


def sparkline(values, width: int = 32) -> str:
    vals = [float(v) for v in values]
    if len(vals) < 2:
        return ""
    if len(vals) > width:  # keep the last point of each bucket
        vals = [vals[min(len(vals) - 1, (i + 1) * len(vals) // width - 1)] for i in range(width)]
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-12:
        return SPARKS[3] * len(vals)
    return "".join(SPARKS[round((v - lo) / (hi - lo) * (len(SPARKS) - 1))] for v in vals)


def _nan(x) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def _brier_style(summary: dict) -> str:
    hi = (summary.get("brier_diff_ci") or [math.nan, math.nan])[1]
    if not _nan(hi) and hi < 0:
        return OK
    diff = summary.get("brier_diff")
    return WARN if not _nan(diff) and diff < 0 else BAD


def _roi_style(summary: dict) -> str:
    lo = (summary.get("roi_ci") or [math.nan, math.nan])[0]
    if not _nan(lo) and lo > 0:
        return OK
    roi = summary.get("roi")
    return WARN if not _nan(roi) and roi > 0 else BAD


def _kv(rows) -> Table:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim", no_wrap=True)
    grid.add_column(justify="right")
    for key, value in rows:
        grid.add_row(key, value if isinstance(value, Text) else Text(str(value)))
    return grid


def _panel(body, title: str, color: str, **kwargs) -> Panel:
    return Panel(body, title=Text(title, style=f"bold {color}"), title_align="left",
                 border_style=color, box=box.ROUNDED, padding=(0, 1), **kwargs)


# --- home ----------------------------------------------------------------------

def banner(subtitle: str = "bot model probabilitas · mode riset") -> Group:
    return Group(*(gradient(line) for line in BANNER), Text(subtitle, style="dim italic"))


def render_menu() -> Table:
    table = Table.grid(padding=(0, 1))
    for key, icon, label in MENU:
        keycap = Text(f" {key} ", style="bold black on cyan" if key != "0" else "bold white on grey35")
        table.add_row(keycap, Text(icon, style=ACCENT), Text(label))
    return table


def render_home(status: dict | None, alive: bool, runs: list[dict]) -> Panel:
    line = Text()
    state = (status or {}).get("state")
    if alive and state == "berjalan":
        step = next((s["label"] for s in status.get("steps", []) if s["state"] == "berjalan"), "")
        prog = status.get("progress") or {}
        pct = f" {prog['done'] / prog['total']:.0%}" if prog.get("total") else ""
        line.append("● ", style=OK)
        line.append(f"Berjalan: {step}{pct}", style="bold")
    elif state in ("selesai", "gagal", "dihentikan"):
        label, color = STATE_LOOK[state]
        line.append(label, style=f"bold {color}")
        if status.get("finished_at"):
            line.append(f"  · {tanggal(status['finished_at'])}", style="dim")
    else:
        line.append("○ Tidak ada proses berjalan", style="dim")
    line.append("\n")
    if runs:
        passed = sum(r["verdict"] == "LULUS" for r in runs)
        line.append(f"◆ {len(runs)} hasil tersimpan", style="cyan")
        line.append(f" · {passed} LULUS", style=OK if passed else "dim")
    else:
        line.append("◆ Belum ada hasil backtest", style="dim")
    return Panel(line, border_style="grey50", box=box.ROUNDED, padding=(0, 1))


# --- reports -------------------------------------------------------------------

def verdict_panel(summary: dict) -> Panel:
    ok = summary["verdict"] == "LULUS"
    body = Text()
    body.append("✓ LULUS" if ok else "✗ BELUM TERBUKTI", style=f"bold {OK if ok else BAD}")
    for reason in summary.get("verdict_reasons", []):
        body.append(f"\n• {reason}", style="dim")
    if ok:
        body.append("\nLanjut paper trading dulu, jangan langsung pakai uang sungguhan.", style=WARN)
    return Panel(body, title=Text("★ VERDICT", style="bold"), title_align="left",
                 border_style=OK if ok else BAD, box=box.DOUBLE, padding=(0, 1))


def render_report(summary: dict, equity: pd.DataFrame | None = None,
                  title: str = "HASIL BACKTEST", width: int = 48) -> Group:
    s, cfg = summary, summary.get("config", {})
    head = Text()
    head.append(title, style="bold")
    head.append("\nmodel ", style="dim")
    head.append(str(s.get("model", "?")), style="bold cyan")
    if s.get("horizon_hours"):
        head.append(" · ", style="dim")
        head.append(f"{s['horizon_hours']:g} jam sebelum akhir", style="cyan")
    if s.get("n_eval"):
        head.append(f"\n{_ribuan(s['n_eval'])} pasar diuji", style="dim")
        head.append(f"\n{tanggal(s['period_start'])} – {tanggal(s['period_end'])}", style="dim")
    parts = [Panel(head, box=box.HEAVY, border_style=ACCENT, padding=(0, 1))]
    if not s.get("n_eval"):
        parts += [Text("Belum ada data uji: datanya terlalu sedikit atau masih di periode warm-up.", style=WARN),
                  verdict_panel(s)]
        return Group(*parts)

    style = _brier_style(s)
    lo, hi = s["brier_diff_ci"]
    parts.append(_panel(_kv([
        ("Brier harga pasar", f"{s['brier_market']:.4f}"),
        ("Brier model", Text(f"{s['brier_model']:.4f}", style=f"bold {style}")),
        ("Selisih", Text(fmt_signed(s["brier_diff"]), style=style)),
        ("CI 95%", Text(f"{fmt_signed(lo)} … {fmt_signed(hi)}", style="dim")),
    ]), "◎ Akurasi (kecil = baik)", "cyan"))

    calib = s.get("calibration")
    rows = calib.to_dict("records") if isinstance(calib, pd.DataFrame) else list(calib or [])
    # one-space gaps keep all five columns visible from about 37 columns wide
    table = Table(box=box.SIMPLE_HEAD, header_style="bold cyan", pad_edge=False, show_edge=False,
                  padding=(0, 0, 0, 1))
    for name, col_style in (("Harga", ""), ("n", "dim"), ("Pasar", ""), ("Model", ""), ("Nyata", "bold")):
        table.add_column(name, justify="right", style=col_style, no_wrap=True)
    for r in rows:
        if not r["n"]:
            continue
        d_model, d_market = abs(r["mean_model"] - r["hit_rate"]), abs(r["mean_market"] - r["hit_rate"])
        cell = OK if d_model < d_market - 1e-9 else (BAD if d_model > d_market + 1e-9 else "")
        table.add_row(r["bin"], str(r["n"]), fmt_pct(r["mean_market"]),
                      Text(fmt_pct(r["mean_model"]), style=cell), fmt_pct(r["hit_rate"]))
    parts.append(_panel(Group(table, Text("hijau = model lebih dekat ke nyata", style="dim")),
                        "▦ Kalibrasi", "cyan"))

    rules = Text(f"{cfg.get('kelly_fraction', 0.25):g}×Kelly · maks {cfg.get('max_position', 0.05):.0%}/posisi · "
                 f"slip {cfg.get('slippage', 0.01) * 100:g}¢ · margin {cfg.get('safety_margin', 0.02) * 100:g}¢",
                 style="dim")
    if s.get("fee_official_rows") or s.get("fee_default_rows"):
        rules.append(f"\nfee: resmi pasar {_ribuan(s.get('fee_official_rows', 0))} · "
                     f"cadangan {_ribuan(s.get('fee_default_rows', 0))}", style="dim")
    if not s.get("n_trades"):
        body = Group(Text("Tidak ada peluang yang lolos syarat edge\n(fee + slippage + margin).", style=WARN), rules)
    else:
        roi_style, rlo, rhi = _roi_style(s), *s["roi_ci"]
        ret_style = OK if s["return_pct"] >= 0 else BAD
        items = [_kv([
            ("Trade", _ribuan(s["n_trades"])),
            ("YES / NO", f"{_ribuan(s['n_yes'])} / {_ribuan(s['n_no'])}"),
            ("Menang", fmt_pct(s["win_rate"])),
            ("Modal", Text(f"${_ribuan(s['bankroll'])} → ${_ribuan(s['final_equity'])}", style=f"bold {ret_style}")),
            ("Return", Text(fmt_pct(s["return_pct"], True), style=ret_style)),
            ("Profit per $1", Text(fmt_pct(s["roi"], True, 2), style=f"bold {roi_style}")),
            ("CI 95%", Text(f"{fmt_pct(rlo, True, 2)} … {fmt_pct(rhi, True, 2)}", style="dim")),
            ("Max drawdown", Text(fmt_pct(s["max_drawdown"]), style=BAD if s["max_drawdown"] < -0.2 else WARN)),
        ])]
        if equity is not None and len(equity) > 2:
            items += [Text(""), Text(sparkline(equity["equity"], max(12, width - 8)), style=ret_style),
                      Text("kurva modal", style="dim")]
        body = Group(*items, rules)
    parts.append(_panel(body, "▲ Simulasi trading", ACCENT))
    parts.append(verdict_panel(s))
    return Group(*parts)


def render_card(title: str, summary: dict) -> Panel:
    """Compact one-glance result, used by the demo."""
    s = summary
    ok = s["verdict"] == "LULUS"
    hi = (s.get("brier_diff_ci") or [math.nan, math.nan])[1]
    if not _nan(hi) and hi < 0:
        accuracy = Text("lebih akurat ✓", style=OK)
    elif not _nan(s.get("brier_diff")) and s["brier_diff"] < 0:
        accuracy = Text("belum pasti", style=WARN)
    else:
        accuracy = Text("tidak lebih akurat", style=BAD)
    profit = (Text(fmt_pct(s.get("roi"), True, 2), style=_roi_style(s)) if s.get("n_trades")
              else Text("-", style="dim"))
    body = _kv([
        ("Akurasi vs pasar", accuracy),
        ("Trade", str(s.get("n_trades", 0))),
        ("Profit per $1", profit),
        ("Verdict", Text(("✓ " if ok else "✗ ") + s["verdict"], style=f"bold {OK if ok else BAD}")),
    ])
    return _panel(body, title, OK if ok else BAD)


def render_results(runs: list[dict], numbered: bool = True) -> Panel:
    """Two lines per result (name, then numbers) so long names fit on a phone."""
    grid = Table.grid(padding=(0, 1), expand=True)
    if numbered:
        grid.add_column(style="dim", justify="right", no_wrap=True)
    grid.add_column(ratio=1)
    grid.add_column(justify="right", no_wrap=True)
    for i, run in enumerate(runs, 1):
        ok = run["verdict"] == "LULUS"
        n_trades = run.get("n_trades") or 0
        body = Text(run["name"], style="bold")
        body.append(f"\n{_ribuan(n_trades)} trade", style="dim")
        if n_trades:  # profit per $1 staked
            body.append(" · ", style="dim")
            body.append(fmt_pct(run.get("roi"), True, 1), style=_roi_style(run))
            body.append("/$1", style="dim")
        verdict = Text("✓ LULUS" if ok else "✗ BELUM", style=f"bold {OK if ok else BAD}")
        grid.add_row(*([str(i)] if numbered else []), body, verdict)
    return _panel(grid, "◆ Hasil backtest", "cyan")


# --- live dashboard ------------------------------------------------------------

def render_dashboard(status: dict | None, alive: bool, log_lines: list[str],
                     now: float | None = None, width: int = 48, footer: str | None = None) -> Group:
    """Pipeline state; ``footer`` (non-stop mode) replaces the closing hint."""
    now = now or time.time()
    if not status:
        parts = [_panel(Text("Belum pernah dijalankan.\nPilih menu 3, atau ketik: probbot jalan", style="dim"),
                        "◉ Pipeline", "cyan")]
        if footer:
            parts.append(Text(footer, style="dim italic"))
        return Group(*parts)
    state = status.get("state", "?")
    if state == "berjalan" and not alive:
        state = "terputus"
    label, color = STATE_LOOK.get(state, (state.upper(), "white"))
    started = status.get("started_at") or now
    head = Text()
    head.append(label, style=f"bold {color}")
    head.append(f"  · durasi {durasi((status.get('finished_at') or now) - started)}", style="dim")

    steps = Table.grid(padding=(0, 1))
    steps.add_column(width=2, no_wrap=True)
    steps.add_column()
    for step in status.get("steps", []):
        current = step["state"] == "berjalan"
        if current and state == "berjalan":
            icon = Spinner("dots", style=WARN)
        else:
            icon = Text({"selesai": "✓", "gagal": "✗"}.get(step["state"], "○"),
                        style={"selesai": OK, "gagal": BAD}.get(step["state"], "dim"))
        steps.add_row(icon, Text(step["label"], style="bold" if current else ("" if step["state"] == "selesai" else "dim")))

    body = [head, Text(""), steps]
    prog = status.get("progress") or {}
    if state == "berjalan" and prog:
        done, total = prog.get("done", 0) or 0, prog.get("total")
        info = f"{_ribuan(done)}/{_ribuan(total)}" if total else _ribuan(done)
        if total:
            info += f" · {done / total:.0%}"
            elapsed = now - (status.get("step_started_at") or started)
            if 0 < done < total and elapsed > 0:
                info += f" · sisa ~{durasi((total - done) * elapsed / done)}"
        meter = Table.grid()  # a grid keeps the bar and its caption on separate lines
        meter.add_row(ProgressBar(total=total or 100, completed=done if total else 0, pulse=not total,
                                  width=max(10, width - 6), complete_style=ACCENT, finished_style=OK))
        meter.add_row(Text(info, style="dim"))
        body += [Text(""), meter]
    if status.get("error"):
        body.append(Text(f"\n{status['error']}", style=BAD))
    parts = [_panel(Group(*body), "◉ Pipeline", color)]
    if log_lines:
        log_text = Text("\n".join(log_lines), style="dim", no_wrap=True, overflow="ellipsis")
        parts.append(_panel(log_text, "≡ Log terbaru", "grey50"))
    if status.get("runs"):
        parts.append(render_results(status["runs"], numbered=False))
    if footer:
        parts.append(Text(footer, style="dim italic"))
    elif state == "berjalan":
        parts.append(Text("Ctrl+C = keluar (proses tetap jalan)", style="dim italic"))
    return Group(*parts)


# --- API check -------------------------------------------------------------------

def render_check(check) -> Table:
    """One check result: icon, name, and the detail wrapped under the name."""
    icon, color = CHECK_LOOK.get(check.state, ("?", "white"))
    grid = Table.grid(padding=(0, 1))
    grid.add_column(width=1, no_wrap=True)
    grid.add_column()
    grid.add_row(Text(icon, style=f"bold {color}"),
                 Text.assemble((check.name, "bold"), ("\n" + check.detail, "dim")))
    return grid


def render_check_verdict(ok: bool, problem: str = "", warnings: int = 0) -> Panel:
    if ok:
        note = (f"\n{warnings} peringatan (!) tidak menghalangi riset." if warnings else "")
        body = Text.assemble(("✓ SIAP", f"bold {OK}"),
                             ("\nAPI Polymarket menjawab dan datanya cocok.", ""), (note, WARN),
                             ("\nLanjut: ", ""), ("probbot jalan --pantau", "bold cyan"))
    else:
        body = Text.assemble(("✗ BELUM SIAP", f"bold {BAD}"), (f"\n{problem}", ""),
                             ("\nJangan jalankan riset dulu. Kirim tangkapan layar ini ke Claude.", "dim"))
    return Panel(body, border_style=OK if ok else BAD, box=box.DOUBLE, padding=(0, 1))
