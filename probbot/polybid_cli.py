"""``probbot polybid ...``: the commands and the menu page of Polybid 99¢ (paper).

    probbot polybid            # live dashboard (Ctrl+C leaves it; the engine keeps running)
    probbot polybid cek        # call every source for real first
    probbot polybid on|off     # start or stop the 24-hour engine
    probbot polybid status|log|reset
"""
from __future__ import annotations

import time
from dataclasses import asdict, replace
from pathlib import Path

from rich import box
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.text import Text

from . import service
from .files import tail
from .polybid import PolybidConfig, PolybidError
from .polybid_live import Paths, check_live, load_config, load_view, reset, save_config
from .polybid_ui import CYAN, LIME, MAGENTA, RED, YELLOW, brief, render, sections

DISCLAIMER = ("Uang virtual. Order TIDAK dikirim ke Polymarket; terisi hanya kalau transaksi nyata "
              "di Polymarket mencapai harga dan antrean kita.")


def settings_from(args, cfg: PolybidConfig) -> PolybidConfig:
    """The saved settings with what was given on the command line."""
    changes = {}
    for arg, field in (("modal", "bankroll"), ("share", "shares"), ("harga", "bid_price"), ("menit", "minutes")):
        value = getattr(args, arg, None)
        if value is not None:
            changes[field] = value
    if changes.get("bid_price") is not None and changes["bid_price"] > 1:
        changes["bid_price"] = changes["bid_price"] / 100  # 99 means 99¢
    return replace(cfg, **changes).validate()


def _websockets_ready() -> bool:
    import importlib.util

    return importlib.util.find_spec("websockets") is not None


def turn_on(console: Console, base: Path, cfg: PolybidConfig | None = None) -> bool:
    paths = Paths(base)
    if not _websockets_ready():
        console.print(Text("Paket 'websockets' belum terpasang. Jalankan dulu: probbot update "
                           "(atau: cd ~/Airdrop && bash scripts/setup_vps.sh)", style=RED))
        return False
    state_exists = paths.state.exists()
    if cfg is not None:
        if state_exists:
            running = PolybidConfig.from_dict((load_view(base)["state"] or {}).get("config"))
            if asdict(running) != asdict(cfg):
                console.print(Text("Pengaturan baru baru berlaku setelah reset (statistik lama disimpan "
                                   "di folder polybid.lama-*):\n  probbot polybid reset", style=YELLOW))
                return False
        else:
            save_config(base, cfg)
    elif not paths.config.exists() and not state_exists:
        save_config(base, PolybidConfig())
    try:
        how = service.start(service.POLYBID, base)
    except (OSError, RuntimeError) as exc:
        console.print(Text(f"Gagal menyalakan: {exc}", style=RED))
        return False
    cfg = load_view(base)["config"]
    console.print(Text(f"● Polybid {cfg.bid_price * 100:g}¢ menyala ({how}).", style=f"bold {LIME}"))
    console.print(Text(f"{cfg.asset.upper()} {cfg.minutes}m · bid {cfg.bid_price * 100:g}¢ × {cfg.shares:g} share · "
                       f"modal virtual ${cfg.bankroll:,.0f}", style=CYAN))
    console.print(Text(DISCLAIMER, style="dim"))
    console.print(Text("Lihat: probbot polybid", style="dim"))
    return True


def turn_off(console: Console, base: Path) -> None:
    if service.stop(service.POLYBID, base):
        console.print(Text("■ Polybid dimatikan. Statistik tetap tersimpan.", style=f"bold {YELLOW}"))
    else:
        console.print(Text("Polybid memang tidak berjalan.", style="dim"))


def watch(console: Console, base: Path, refresh: float = 0.5) -> None:
    """The live dashboard, until Ctrl+C. The engine keeps running on its own."""
    view = load_view(base)
    if not view["alive"] and view["state"] is None:
        for part in sections(view, console.width):
            console.print(part)
        return
    try:
        with Live(render(view, console), console=console, refresh_per_second=4, screen=True,
                  transient=True) as live:
            while True:
                time.sleep(refresh)
                live.update(render(load_view(base), console))
    except KeyboardInterrupt:
        console.print(Text("Keluar dari pantauan. Polybid tetap jalan di VPS (kalau menyala).", style="dim"))


def show_status(console: Console, base: Path) -> None:
    view = load_view(base)
    for part in sections(view, console.width):
        console.print(part)


def show_log(console: Console, base: Path, n: int = 30) -> None:
    lines = tail(Paths(base).log, n)
    if not lines:
        console.print(Text("Log masih kosong.", style="dim"))
        return
    for line in lines:
        style = RED if "[galat]" in line or "[kalah]" in line else LIME if "[menang]" in line or "[isi]" in line \
            else YELLOW if "[batal]" in line else MAGENTA if "[pasang]" in line else "dim"
        console.print(Text(line, style=style), soft_wrap=True)
    console.print(Text(f"File lengkap: {Paths(base).log}", style="dim"))


def do_reset(console: Console, base: Path, yes: bool = False) -> bool:
    paths = Paths(base)
    if not paths.dir.exists():
        console.print(Text("Belum ada data Polybid.", style="dim"))
        return True
    if not yes and not Confirm.ask("Mulai baru? Statistik sekarang dipindah ke folder polybid.lama-*",
                                   default=False):
        return False
    was_on = service.active(service.POLYBID, base)
    if was_on:
        service.stop(service.POLYBID, base)
    try:
        moved = reset(base)
    except Exception as exc:  # noqa: BLE001 - shown to the user as it is
        console.print(Text(f"Gagal reset: {exc}", style=RED))
        return False
    if moved:
        console.print(Text(f"✓ Data lama disimpan di {moved}", style="green"))
    if was_on:
        turn_on(console, base)
    return True


def check(console: Console, base: Path) -> bool:
    from .check import first_problem, ready
    from .ui import render_check

    cfg = load_config(base)
    console.print(Panel(Text("Memanggil semua sumber data Polybid sungguhan: pasar BTC 5m (Gamma), order book "
                             "dan websocket CLOB, harga bursa, stream Chainlink, transaksi, dan hasil resmi. "
                             "Hanya membaca, ±40 detik.", style="dim"),
                        title=Text("✓ Cek Polybid", style=f"bold {CYAN}"), title_align="left",
                        border_style=CYAN, box=box.ROUNDED, padding=(0, 1)))
    with console.status("[cyan]Mengecek...", spinner="dots"):
        checks = check_live(cfg, on_check=lambda c: console.print(render_check(c)))
    ok = ready(checks)
    warnings = sum(c.state != "lulus" for c in checks)
    if ok:
        body = Text.assemble(("✓ SIAP", f"bold {LIME}"),
                             (f"\n{warnings} peringatan (!) tidak menghalangi." if warnings else "", YELLOW),
                             ("\nNyalakan: ", ""), ("probbot polybid on", f"bold {CYAN}"),
                             ("\nKirim tangkapan layar ini ke Claude untuk dicocokkan.", "dim"))
    else:
        body = Text.assemble(("✗ BELUM SIAP", f"bold {RED}"), (f"\n{first_problem(checks)}", ""),
                             ("\nJangan nyalakan dulu. Kirim tangkapan layar ini ke Claude.", "dim"))
    console.print(Panel(body, border_style=LIME if ok else RED, box=box.DOUBLE, padding=(0, 1)))
    return ok


def run_engine(console: Console, base: Path, chainlink: bool = True) -> int:
    """``probbot polybid jalan``: the engine itself, in the foreground (the service runs this)."""
    from .polybid_live import serve

    return serve(base, chainlink=chainlink, echo=print)


def command(args, console: Console, base: Path) -> int:
    action = args.aksi or "pantau"
    try:
        if action == "pantau":
            watch(console, base)
        elif action == "on":
            given = any(getattr(args, a, None) is not None for a in ("modal", "share", "harga", "menit"))
            return 0 if turn_on(console, base, settings_from(args, load_config(base)) if given else None) else 1
        elif action == "off":
            turn_off(console, base)
        elif action == "status":
            show_status(console, base)
        elif action == "log":
            show_log(console, base)
        elif action == "reset":
            return 0 if do_reset(console, base, yes=args.ya) else 1
        elif action == "cek":
            return 0 if check(console, base) else 1
        elif action == "jalan":
            return run_engine(console, base, chainlink=not args.tanpa_chainlink)
    except PolybidError as exc:
        console.print(Text(str(exc), style=RED))
        return 2
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("polybid", help="Polybid 99¢: simulasi bid 99¢ di pasar BTC 5 menit (uang virtual)")
    p.add_argument("aksi", nargs="?", default="pantau",
                   choices=["pantau", "on", "off", "status", "cek", "log", "reset", "jalan"],
                   help="pantau (default) | on | off | status | cek | log | reset")
    p.add_argument("--modal", type=float, default=None, help="modal virtual, USD (default: 500)")
    p.add_argument("--share", type=float, default=None, help="share per order (default: 500)")
    p.add_argument("--harga", type=float, default=None, help="harga bid, 0.99 atau 99 (default: 99¢)")
    p.add_argument("--menit", type=int, choices=[5, 15], default=None, help="pasar 5 atau 15 menit (default: 5)")
    p.add_argument("--ya", action="store_true", help="reset tanpa tanya")
    p.add_argument("--tanpa-chainlink", action="store_true", help="(jalan) jangan coba stream Chainlink")
    p.set_defaults(func=command)


# --- menu page ------------------------------------------------------------------------------------

def menu_page(console: Console, base: Path) -> None:
    while True:
        console.clear()
        view = load_view(base)
        console.print(Panel(brief(view), title=Text("◎ POLYBID 99¢ · PAPER", style=f"bold {MAGENTA}"),
                            title_align="left", border_style=MAGENTA, box=box.ROUNDED, padding=(0, 1)))
        console.print(Text(DISCLAIMER, style="dim"))
        items = (("1", "Pantau live"), ("2", "Cek sumber data"), ("3", "Nyalakan 24 jam"), ("4", "Matikan"),
                 ("5", "Log terakhir"), ("6", "Mulai baru (reset)"), ("0", "Kembali"))
        for key, label in items:
            console.print(Text.assemble((f" {key} ", "bold black on " + (CYAN if key != "0" else "grey50")),
                                        (" " + label, "")))
        choice = Prompt.ask("\n[bold cyan]Pilih[/]", choices=[k for k, _ in items], show_choices=False,
                            default="1", show_default=False)
        if choice == "0":
            return
        console.print()
        if choice == "1":
            watch(console, base)
            continue
        if choice == "2":
            check(console, base)
        elif choice == "3":
            turn_on(console, base)
        elif choice == "4":
            turn_off(console, base)
        elif choice == "5":
            show_log(console, base)
        elif choice == "6":
            do_reset(console, base)
        Prompt.ask("\n[dim]Enter untuk kembali[/]", default="", show_default=False)
