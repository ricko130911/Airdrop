"""Interactive menu and the actions behind it (shared with the CLI commands)."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.text import Text

from . import runner, ui
from .report import brief, load_result

DEFAULT_SINCE = "2025-06-01"
SYNTHETIC_NOTE = "DATA SINTETIS: hanya menguji mesin, bukan bukti strategi untung."


def yesterday() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")


def valid_date(text: str) -> bool:
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def list_results(base: Path) -> list[tuple[str, dict, pd.DataFrame | None]]:
    root = base / "results"
    if not root.is_dir():
        return []
    found = []
    folders = [p for p in root.iterdir() if (p / "ringkasan.json").exists()]
    for folder in sorted(folders, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            summary, equity = load_result(folder)
        except (OSError, ValueError):
            continue
        found.append((folder.name, summary, equity))
    return found


def tail_log(status: dict | None, n: int = 6) -> list[str]:
    path = (status or {}).get("log_path")
    if not path:
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return [line for line in lines if line.strip()][-n:]


# --- actions -------------------------------------------------------------------

def show_demo(console: Console, full: bool = False, n: int = 6000, seed: int = 0) -> None:
    from .backtest import BacktestConfig, run_backtest
    from .models import RecalibrationModel
    from .synthetic import make_synthetic

    scenarios = (
        ("A · bias besar (sengaja)", 0.7),
        ("B · bias kecil", 0.9),
        ("C · harga sudah tepat", 1.0),
    )
    cfg = BacktestConfig(n_boot=500)
    console.print(Panel(Text(SYNTHETIC_NOTE, style="bold yellow"), border_style="yellow"))
    with console.status("[cyan]Menjalankan simulasi...", spinner="dots"):
        results = [(title, run_backtest(make_synthetic(n=n, bias=bias, seed=seed), RecalibrationModel(), cfg))
                   for title, bias in scenarios]
    for title, result in results:
        if full:
            console.print(ui.render_report(result.summary, result.equity, title=f"DEMO {title}",
                                           width=console.width))
        else:
            console.print(ui.render_card(f"◈ {title}", result.summary))
    console.print(Text("Pelajaran: bias kecil habis dimakan fee + slippage + margin, dan pasar yang "
                       "harganya sudah tepat tidak memberi peluang.", style="dim italic"))


def start(console: Console, base: Path, since: str, until: str, max_markets: int = 3000,
          min_volume: float = 10_000, horizons=(24.0, 72.0), models=("recalib", "binned"),
          watch_after: bool = False) -> bool:
    if not (valid_date(since) and valid_date(until)) or since > until:
        console.print(Text("Tanggal tidak valid: pakai YYYY-MM-DD dan tanggal mulai sebelum tanggal akhir.", style="red"))
        return False
    args = ["--since", since, "--until", until, "--max-markets", str(max_markets),
            "--min-volume", str(min_volume), "--horizons", *(f"{h:g}" for h in horizons),
            "--models", *models]
    try:
        pid, log_path = runner.start_background(base, args)
    except RuntimeError as exc:
        console.print(Text(f"{exc} Buka pantauan dengan: probbot pantau", style="yellow"))
        return False
    console.print(Panel(Text.assemble(
        ("✓ Berjalan di latar belakang", "bold green"), (f" (PID {pid})\n", "dim"),
        ("Aman ditinggal: koneksi Termux boleh putus.\n", ""),
        ("Log: ", "dim"), (str(log_path), "cyan"),
    ), border_style="green"))
    if watch_after:
        time.sleep(1.0)
        watch(console, base)
    return True


class _ScheduleNote:
    """The daily-schedule line for the non-stop dashboard, re-read once a minute."""

    def __init__(self):
        self.text, self.read_at = "", 0.0

    def __call__(self) -> str:
        from . import schedule

        if time.time() - self.read_at > 60:
            try:
                self.text = schedule.describe(schedule.current())
            except schedule.ScheduleError as exc:
                self.text = str(exc)
            self.read_at = time.time()
        return f"◷ {self.text}\nCtrl+C = keluar · bot tetap jalan di VPS"


def watch(console: Console, base: Path, refresh: float = 1.0, forever: bool = False,
          idle_refresh: float = 5.0) -> None:
    """Live dashboard. Returns when the run ends, or only on Ctrl+C with ``forever``,
    picking up each new run (such as the daily scheduled one) by itself."""
    note = _ScheduleNote() if forever else None

    def frame():
        status = runner.read_status(base)
        alive = runner.running_pid(base) is not None
        return ui.render_dashboard(status, alive, tail_log(status), width=console.width,
                                   footer=note() if note else None), alive

    renderable, alive = frame()
    if not alive and not forever:
        console.print(renderable)
        return
    try:
        with Live(renderable, console=console, refresh_per_second=4, screen=True, transient=True) as live:
            while alive or forever:
                time.sleep(refresh if alive else idle_refresh)
                renderable, alive = frame()
                live.update(renderable)
    except KeyboardInterrupt:
        console.print(Text("Keluar dari pantauan. Proses tetap berjalan di VPS.", style="dim"))
        return
    console.print(frame()[0])


def check(console: Console, since: str = DEFAULT_SINCE, until: str | None = None,
          min_volume: float = 10_000) -> bool:
    """Run the live API check with the same parameters as the research."""
    from .check import first_problem, ready, run_checks

    console.print(ui._panel(Text("Memanggil API Polymarket sungguhan dengan parameter yang sama "
                                 "seperti riset. Hanya membaca data publik, ±30 detik.", style="dim"),
                            "✓ Cek API Polymarket", "cyan"))
    with console.status("[cyan]Mengecek...", spinner="dots"):
        checks = run_checks(since=since, until=until or yesterday(), min_volume=min_volume,
                            on_check=lambda c: console.print(ui.render_check(c)))
    ok = ready(checks)
    warnings = sum(c.state != "lulus" for c in checks)
    console.print(ui.render_check_verdict(ok, first_problem(checks), warnings))
    return ok


def show_schedule(console: Console, base: Path, action: str = "status", at: str | None = None) -> bool:
    from . import schedule

    try:
        if action == "on":
            entry = schedule.enable(base, at or schedule.DEFAULT_TIME)
            console.print(Text(f"✓ {schedule.describe(entry)}", style="bold green"))
            console.print(Text(f"Log jadwal: {base / 'logs' / 'jadwal.log'}", style="dim"))
        elif action == "off":
            removed = schedule.disable()
            console.print(Text("■ Riset otomatis harian dimatikan." if removed else "Jadwal memang sudah mati.",
                               style="yellow" if removed else "dim"))
        else:
            console.print(Text(f"◷ {schedule.describe(schedule.current())}"))
    except (schedule.ScheduleError, ValueError) as exc:
        console.print(Text(str(exc), style="red"))
        return False
    return True


def schedule_menu(console: Console, base: Path) -> None:
    from . import schedule

    try:
        entry = schedule.current()
    except schedule.ScheduleError as exc:
        console.print(Text(str(exc), style="red"))
        return
    console.print(Text(f"◷ {schedule.describe(entry)}", style="bold"))
    console.print(Text("VPS menjalankan riset sendiri tiap hari, HP boleh mati. Lihat kapan saja: "
                       "probbot pantau --terus", style="dim"))
    if entry is None:
        if Confirm.ask("Nyalakan riset otomatis harian?", default=True):
            at = Prompt.ask("Jam berapa (WIB)?", default=schedule.DEFAULT_TIME)
            show_schedule(console, base, "on", at)
    elif Confirm.ask("Ubah jam atau matikan?", default=False):
        at = Prompt.ask("Jam baru (WIB), atau ketik 'mati'", default=entry["wib"])
        show_schedule(console, base, "off" if at.strip().lower() in ("mati", "off") else "on", at)


def show_status(console: Console, base: Path) -> None:
    status = runner.read_status(base)
    alive = runner.running_pid(base) is not None
    console.print(ui.render_dashboard(status, alive, tail_log(status), width=console.width))


def show_results(console: Console, base: Path, name: str | None = None, interactive: bool = False) -> None:
    results = list_results(base)
    if name:
        match = next((r for r in results if r[0] == name), None)
        if match is None:
            console.print(Text(f"Hasil '{name}' tidak ditemukan.", style="red"))
        else:
            console.print(ui.render_report(match[1], match[2], title=match[0].upper(), width=console.width))
        return
    if not results:
        console.print(Panel(Text("Belum ada hasil. Jalankan riset dulu (menu 3 atau: probbot jalan).", style="dim"),
                            border_style="cyan"))
        return
    console.print(ui.render_results([brief(n, s) for n, s, _ in results]))
    if not interactive:
        console.print(Text("Detail: probbot hasil <nama>, contoh: probbot hasil " + results[0][0], style="dim"))
        return
    pick = Prompt.ask("[cyan]Nomor untuk lihat detail[/] [dim](Enter = kembali)[/]", default="", show_default=False)
    if pick.isdigit() and 1 <= int(pick) <= len(results):
        n, s, equity = results[int(pick) - 1]
        console.print(ui.render_report(s, equity, title=n.upper(), width=console.width))


def stop(console: Console, base: Path) -> None:
    if runner.stop_background(base):
        console.print(Text("■ Proses dihentikan.", style="bold yellow"))
    else:
        console.print(Text("Tidak ada proses yang berjalan.", style="dim"))


def update(console: Console, base: Path, restart: bool = False) -> None:
    repo = Path(__file__).resolve().parents[1]

    def head() -> str:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()

    before = head()
    with console.status("[cyan]Mengambil versi terbaru...", spinner="dots"):
        pull = subprocess.run(["git", "-C", str(repo), "pull", "--ff-only"], capture_output=True, text=True)
    if pull.returncode != 0:
        console.print(Text(f"Gagal update:\n{pull.stderr.strip() or pull.stdout.strip()}", style="red"))
        return
    if head() == before:
        console.print(Text("✓ Sudah versi terbaru.", style="green"))
        return
    with console.status("[cyan]Memasang dependensi...", spinner="dots"):
        deps = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(repo / "requirements.txt")],
                              capture_output=True, text=True)
    if deps.returncode != 0:
        tail = "\n".join((deps.stderr.strip() or deps.stdout.strip()).splitlines()[-5:])
        console.print(Text(f"Kode baru sudah diambil, tapi pemasangan dependensi gagal:\n{tail}\n"
                           f"Ulangi lewat: cd {repo} && bash scripts/setup_vps.sh", style="red"))
        return
    console.print(Text("✓ Update selesai.", style="bold green"))
    try:
        from . import service

        for svc, name in ((service.KEJAR, "Mesin Dua-Sisi/Kejar-Balik"), (service.POLYBID, "Polybid")):
            try:
                if service.restart_if_active(svc, base):
                    console.print(Text(f"↻ {name} dinyalakan ulang dengan kode baru.", style="green"))
            except (OSError, RuntimeError) as exc:
                console.print(Text(f"{name} belum dinyalakan ulang: {exc}", style="yellow"))
    except ImportError as exc:
        console.print(Text(f"Layanan belum dinyalakan ulang: {exc}", style="yellow"))
    if restart:
        console.print(Text("Membuka ulang menu...", style="dim"))
        time.sleep(1.0)
        os.execv(sys.executable, [sys.executable, "-m", "probbot"])


# --- menu ----------------------------------------------------------------------

def _kejar_line(base: Path) -> Text:
    try:
        from .kejar_live import load_view
        from .kejar_ui import brief

        return brief(load_view(base))
    except Exception as exc:  # noqa: BLE001 - the menu must open whatever is in the Kejar files
        return Text(f"⚔ Dua-Sisi: {type(exc).__name__}", style="dim")


def _polybid_line(base: Path) -> Text | None:
    """Polybid's line, only once it has been used (Dua-Sisi is the main engine now)."""
    if not (Path(base) / "polybid").exists():
        return None
    try:
        from .polybid_live import load_view
        from .polybid_ui import brief

        return brief(load_view(base))
    except Exception as exc:  # noqa: BLE001 - the menu must open whatever is in the Polybid files
        return Text(f"◎ Polybid: {type(exc).__name__}", style="dim")


def menu(console: Console, base: Path) -> int:
    while True:
        console.clear()
        status = runner.read_status(base)
        alive = runner.running_pid(base) is not None
        runs = [brief(n, s) for n, s, _ in list_results(base)]
        console.print(ui.banner())
        console.print(ui.render_home(status, alive, runs))
        console.print(_kejar_line(base))
        polybid_line = _polybid_line(base)
        if polybid_line is not None:
            console.print(polybid_line)
        console.print(ui.render_menu())
        choice = Prompt.ask("\n[bold cyan]Pilih[/]", choices=[key for key, _, _ in ui.MENU],
                            show_choices=False, default="0", show_default=False)
        if choice == "0":
            console.print(Text("Sampai jumpa! Proses latar belakang (kalau ada) tetap jalan.", style="dim"))
            return 0
        console.print()
        if choice == "1":
            show_demo(console)
        elif choice == "2":
            check(console)
        elif choice == "3":
            if alive:
                console.print(Text("Masih ada proses berjalan, membuka pantauan...", style="yellow"))
                time.sleep(1.0)
                watch(console, base)
            else:
                console.print(Text("Jalankan riset: unduh data publik + backtest semua model.", style="bold"))
                since = Prompt.ask("Data mulai tanggal", default=DEFAULT_SINCE)
                until = Prompt.ask("Sampai tanggal", default=yesterday())
                max_markets = IntPrompt.ask("Maksimal jumlah pasar", default=3000)
                if Confirm.ask("Mulai sekarang?", default=True):
                    start(console, base, since, until, max_markets=max_markets, watch_after=True)
        elif choice == "4":
            watch(console, base)
        elif choice == "5":
            show_results(console, base, interactive=True)
        elif choice == "6":
            schedule_menu(console, base)
        elif choice == "7":
            if alive and Confirm.ask("Yakin hentikan proses?", default=False):
                stop(console, base)
            elif not alive:
                stop(console, base)
        elif choice == "8":
            update(console, base, restart=True)
        elif choice == "9":
            from .kejar_cli import menu_page

            menu_page(console, base)
            continue
        elif choice == "10":
            from .polybid_cli import menu_page

            menu_page(console, base)
            continue
        Prompt.ask("\n[dim]Enter untuk kembali ke menu[/]", default="", show_default=False)
