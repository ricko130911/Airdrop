"""``probbot kejar ...``: the commands and the menu page of the paper engine, with
its two sets of strategies: Dua-Sisi (the default: buy UP and DOWN together under $1)
and Kejar-Balik.

    probbot kejar              # live dashboard in Termux (Ctrl+C leaves it; the engine keeps running)
    probbot kejar web          # the address of the neon web dashboard (open it on the phone)
    probbot kejar cek          # call every source for real first
    probbot kejar on|off       # start or stop the 24-hour engine (with the web dashboard)
    probbot kejar on --strategi kejar-balik   # switch the set of strategies (statistics stay)
    probbot kejar status|log|laporan|reset
    probbot kejar chainlink    # test a Chainlink Data Streams key (from env or typed hidden; never stored)
"""
from __future__ import annotations

import copy
import os
import sys
import time
from pathlib import Path

from rich import box
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.text import Text

from . import service
from .files import read_json, tail, write_json
from .kejar import SET_NAME, STRATEGY_SETS, KejarConfig, KejarError
from .kejar_live import Paths, check_kejar, load_config, load_view, reset, save_config
from .kejar_ui import CYAN, LIME, MAGENTA, RED, YELLOW, brief, render, report_text, sections
from .kejar_web import dashboard_url, ensure_token, is_private, local_ip, new_token, open_firewall

DISCLAIMER = ("Uang virtual. Tidak ada order yang dikirim ke Polymarket: bot hanya membaca harga dan "
              "order book publik, lalu menghitung seolah-olah membeli.")


def settings_from(args, cfg: KejarConfig) -> KejarConfig:
    """The saved settings with what was given on the command line."""
    cfg = copy.deepcopy(cfg)
    if getattr(args, "strategi", None):
        cfg = cfg.switched(args.strategi)
    if getattr(args, "modal", None) is not None:
        for a in cfg.accounts:
            a["bankroll"] = float(args.modal)
    if getattr(args, "port", None) is not None:
        cfg.web_port = int(args.port)
    return cfg.validate()


def _websockets_ready() -> bool:
    import importlib.util

    return importlib.util.find_spec("websockets") is not None


def _running_config(base: Path) -> KejarConfig | None:
    state = read_json(Paths(base).state)
    return KejarConfig.from_dict(state["config"]) if state and state.get("config") else None


def _set_port(base: Path, port: int) -> None:
    """A new web port for a run that already has statistics (only the port changes)."""
    p = Paths(base)
    state = read_json(p.state)
    if state and state.get("config"):
        state["config"]["web_port"] = int(port)
        write_json(p.state, state)
    cfg = load_config(base)
    cfg.web_port = int(port)
    save_config(base, cfg)


def _set_strategy(base: Path, cfg: KejarConfig) -> None:
    """Another set of strategies for a run that already has statistics: its accounts
    take over; the other set's accounts keep their state for a switch back."""
    p = Paths(base)
    state = read_json(p.state)
    if state and state.get("config"):
        state["config"]["strategy_set"] = cfg.strategy_set
        state["config"]["accounts"] = cfg.accounts
        write_json(p.state, state)
    saved = load_config(base)
    saved.strategy_set, saved.accounts = cfg.strategy_set, cfg.accounts
    save_config(base, saved)


def turn_on(console: Console, base: Path, cfg: KejarConfig | None = None) -> bool:
    paths = Paths(base)
    if not _websockets_ready():
        console.print(Text("Paket 'websockets' belum terpasang. Jalankan dulu: probbot update "
                           "(atau: cd ~/Airdrop && bash scripts/setup_vps.sh)", style=RED))
        return False
    running = _running_config(base)
    if cfg is not None:
        if running is not None:
            if {a["bankroll"] for a in running.accounts} != {a["bankroll"] for a in cfg.accounts}:
                console.print(Text("Modal baru baru berlaku setelah reset (statistik lama disimpan di folder "
                                   "kejar.lama-*):\n  probbot kejar reset", style=YELLOW))
                return False
            if running.strategy_set != cfg.strategy_set:
                if service.active(service.KEJAR, base):
                    service.stop(service.KEJAR, base)
                _set_strategy(base, cfg)
                console.print(Text(f"⇄ Strategi diganti ke {cfg.set_name}. Statistik {running.set_name} tetap "
                                   f"tersimpan dan lanjut lagi kalau diganti balik.", style=YELLOW))
            if running.web_port != cfg.web_port:
                if service.active(service.KEJAR, base):
                    service.stop(service.KEJAR, base)
                _set_port(base, cfg.web_port)
        else:
            save_config(base, cfg)
    elif not paths.config.exists() and running is None:
        save_config(base, KejarConfig())
    if service.active(service.POLYBID, base):
        service.stop(service.POLYBID, base)
        console.print(Text("■ Polybid 99¢ dimatikan supaya VPS 1 GB tidak menjalankan dua mesin. "
                           "Statistiknya tetap tersimpan.", style=YELLOW))
    ensure_token(base)
    cfg = _running_config(base) or load_config(base)
    firewall = open_firewall(cfg.web_port) if cfg.web else None
    try:
        how = service.start(service.KEJAR, base)
    except (OSError, RuntimeError) as exc:
        console.print(Text(f"Gagal menyalakan: {exc}", style=RED))
        return False
    names = " + ".join(a.get("name", a.get("tag", "?")) for a in cfg.accounts)
    console.print(Text(f"● {cfg.set_name} menyala ({how}).", style=f"bold {LIME}"))
    console.print(Text(f"{cfg.asset.upper()} {cfg.minutes}m · {names}", style=CYAN))
    console.print(Text(f"modal virtual ${cfg.accounts[0]['bankroll']:,.0f} per akun", style=CYAN))
    if firewall:
        console.print(Text(f"Firewall: {firewall}", style="dim"))
    if cfg.strategy_set == "dua-sisi":
        console.print(Text("Untung pasti hanya kalau UP + DOWN + fee di bawah $1: itu jarang, jadi wajar kalau "
                           "lama tidak ada pembelian. Ganti strategi: probbot kejar on --strategi kejar-balik",
                           style="dim"))
    console.print(Text(DISCLAIMER, style="dim"))
    console.print(Text("Termux: probbot kejar   ·   web: probbot kejar web", style="dim"))
    return True


def turn_off(console: Console, base: Path) -> None:
    if service.stop(service.KEJAR, base):
        console.print(Text("■ Mesin dimatikan (web ikut mati). Statistik tetap tersimpan.",
                           style=f"bold {YELLOW}"))
    else:
        console.print(Text("Mesin memang tidak berjalan.", style="dim"))


def watch(console: Console, base: Path, refresh: float = 0.5) -> None:
    """The live dashboard, until Ctrl+C. The engine keeps running on its own."""
    view = load_view(base)
    if not view["alive"] and not view["live"]:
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
        console.print(Text("Keluar dari pantauan. Mesin tetap jalan di VPS (kalau menyala).", style="dim"))


def show_status(console: Console, base: Path) -> None:
    for part in sections(load_view(base), console.width):
        console.print(part)


def show_log(console: Console, base: Path, n: int = 30) -> None:
    lines = tail(Paths(base).log, n)
    if not lines:
        console.print(Text("Log masih kosong.", style="dim"))
        return
    for line in lines:
        style = RED if "[galat]" in line or "[kalah]" in line else LIME if "[menang]" in line or "[hasil]" in line \
            else YELLOW if "[alarm]" in line else MAGENTA if "[beli]" in line else "dim"
        console.print(Text(line, style=style), soft_wrap=True)
    console.print(Text(f"File lengkap: {Paths(base).log}", style="dim"))


def show_report(console: Console, base: Path) -> None:
    console.print(Text(report_text(load_view(base))), soft_wrap=True)
    for path in sorted(Paths(base).dir.glob("riwayat_*.csv")):
        console.print(Text(f"Riwayat per ronde: {path}", style="dim"))


def show_web(console: Console, base: Path, fresh_token: bool = False) -> None:
    """Where to open the neon dashboard, with its key."""
    cfg = _running_config(base) or load_config(base)
    token = new_token(base) if fresh_token else ensure_token(base)
    view = load_view(base)
    ip = local_ip()
    if fresh_token:
        console.print(Text("✓ Kunci baru dibuat; alamat lama tidak berlaku lagi.", style=LIME))
        if service.restart_if_active(service.KEJAR, base):
            console.print(Text("↻ Mesin dinyalakan ulang supaya kunci baru dipakai.", style="dim"))
            view = load_view(base)
    url = dashboard_url(ip, cfg.web_port, token) if ip else f"http://IP_VPS_KAMU:{cfg.web_port}/?k={token}"
    console.print(Panel(Text("Salin alamat di bawah (satu baris, tanpa spasi) lalu buka di browser HP.",
                             style="bold"),
                        title=Text("◎ DASHBOARD WEB NEON", style=f"bold {MAGENTA}"), title_align="left",
                        border_style=MAGENTA, box=box.ROUNDED, padding=(0, 1)))
    # outside any box, so that copying it from Termux takes no border characters
    console.print(Text(url, style=f"bold {CYAN}"), soft_wrap=True)
    notes = []
    if not ip:
        notes.append(("IP tidak terdeteksi: ganti IP_VPS_KAMU dengan IP VPS kamu.", YELLOW))
    elif is_private(ip):
        notes.append(("Ini alamat jaringan lokal (bukan IP publik VPS); hanya bisa dibuka dari jaringan yang "
                      "sama.", YELLOW))
    if not view["alive"]:
        notes.append(("Mesin belum menyala, jadi web juga belum ada. Nyalakan: probbot kejar on", YELLOW))
    notes.append(("Sekali dibuka, kunci disimpan di browser dan hilang dari alamat. Jangan bagikan alamat "
                  "lengkap ini: siapa pun yang memegangnya bisa melihat dashboard (hanya melihat, tidak bisa "
                  "mengubah apa pun).", "dim"))
    notes.append((f"Tidak terbuka? Di Vultr: Settings → Firewall, izinkan TCP port {cfg.web_port}. "
                  "Kunci bocor? probbot kejar web --token-baru", "dim"))
    for text, style in notes:
        console.print(Text(text, style=style))


def do_reset(console: Console, base: Path, yes: bool = False) -> bool:
    paths = Paths(base)
    if not paths.dir.exists():
        console.print(Text("Belum ada data mesin.", style="dim"))
        return True
    if not yes and not Confirm.ask("Mulai baru? Statistik sekarang dipindah ke folder kejar.lama-*", default=False):
        return False
    was_on = service.active(service.KEJAR, base)
    if was_on:
        service.stop(service.KEJAR, base)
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

    cfg = _running_config(base) or load_config(base)
    console.print(Panel(Text("Memanggil semua sumber data mesin sungguhan: pasar BTC 5m (Gamma), order "
                             "book, transaksi dan websocket CLOB, fee pasar, harga Coinbase/Kraken/Bitstamp, stream "
                             "Chainlink, dan hasil resmi. Hanya membaca, ±1 menit.", style="dim"),
                        title=Text(f"✓ Cek {cfg.set_name}", style=f"bold {CYAN}"), title_align="left",
                        border_style=CYAN, box=box.ROUNDED, padding=(0, 1)))
    with console.status("[cyan]Mengecek...", spinner="dots"):
        checks = check_kejar(cfg, on_check=lambda c: console.print(render_check(c)),
                             web_alive=load_view(base)["alive"])
    ok = ready(checks)
    warnings = sum(c.state != "lulus" for c in checks)
    if ok:
        body = Text.assemble(("✓ SIAP", f"bold {LIME}"),
                             (f"\n{warnings} peringatan (!) tidak menghalangi." if warnings else "", YELLOW),
                             ("\nNyalakan: ", ""), ("probbot kejar on", f"bold {CYAN}"),
                             ("\nKirim tangkapan layar ini ke Claude untuk dicocokkan.", "dim"))
    else:
        body = Text.assemble(("✗ BELUM SIAP", f"bold {RED}"), (f"\n{first_problem(checks)}", ""),
                             ("\nJangan nyalakan dulu. Kirim tangkapan layar ini ke Claude.", "dim"))
    console.print(Panel(body, border_style=LIME if ok else RED, box=box.DOUBLE, padding=(0, 1)))
    return ok


def check_chainlink(console: Console, feed: str | None = None, testnet: bool = False, env=None,
                    ask=None, **kwargs) -> int:
    """``probbot kejar chainlink``: does a Chainlink Data Streams key work? The key
    comes from the environment or is typed hidden; it is never stored or shown."""
    from .chainlink_ds import BTC_USD, check_key
    from .ui import render_check

    env = os.environ if env is None else env
    key = (env.get("CHAINLINK_API_KEY") or "").strip()
    secret = (env.get("CHAINLINK_USER_SECRET") or "").strip()
    source = "environment variable"
    if not key or not secret:
        if ask is None:
            if not sys.stdin.isatty():
                console.print(Text("Butuh CHAINLINK_API_KEY dan CHAINLINK_USER_SECRET, atau jalankan di terminal "
                                   "supaya bisa diketik.", style=RED))
                return 2
            import getpass

            ask = getpass.getpass
        console.print(Panel(Text("Tempel API key dan user secret yang BARU. Ketikannya memang tidak terlihat. "
                                 "Key tidak disimpan ke file dan tidak ditampilkan.", style="dim"),
                            title=Text("◎ Key Chainlink", style=f"bold {CYAN}"), title_align="left",
                            border_style=CYAN, box=box.ROUNDED, padding=(0, 1)))
        try:
            key = key or (ask("API key     : ") or "").strip()
            secret = secret or (ask("User secret : ") or "").strip()
        except (EOFError, KeyboardInterrupt):
            console.print(Text("\nDibatalkan.", style="dim"))
            return 2
        source = "diketik"
    if not key or not secret:
        console.print(Text("API key dan user secret harus diisi.", style=RED))
        return 2
    console.print(Panel(Text.assemble(("Key …" + key[-4:], "bold"), (f" ({source})\n", "dim"),
                                      ("Login ke Chainlink Data Streams, ambil harga BTC/USD terbaru, lalu "
                                       "bandingkan di detik yang sama dengan stream Chainlink Polymarket. "
                                       "Hanya membaca, ±15 detik.", "dim")),
                        title=Text("✓ Cek Chainlink Data Streams", style=f"bold {CYAN}"), title_align="left",
                        border_style=CYAN, box=box.ROUNDED, padding=(0, 1)))
    with console.status("[cyan]Mengecek...", spinner="dots"):
        result = check_key(key, secret, feed or BTC_USD, networks=("testnet",) if testnet else ("mainnet", "testnet"),
                           on_check=lambda c: console.print(render_check(c)), **kwargs)
    if result.active and result.network == "mainnet":
        body = Text.assemble(("✓ KEY AKTIF (mainnet)", f"bold {LIME}"),
                             (f"\nHarga BTC/USD Chainlink: ${result.price:,.2f}" if result.price else "", ""))
    elif result.active:
        body = Text.assemble(("✓ KEY AKTIF, tapi TESTNET", f"bold {YELLOW}"),
                             ("\nHarganya data uji, bukan harga pasar Polymarket.", ""))
    else:
        problem = next((c for c in result.checks if c.state == "gagal"), None)
        body = Text.assemble(("✗ KEY BELUM BISA DIPAKAI", f"bold {RED}"),
                             (f"\n{problem.name}: {problem.detail}" if problem else "", ""))
    body.append("\nSimpan key di tempat aman: bukan di repo, chat, atau grup. Pernah tersebar? Buat key baru.",
                style="dim")
    console.print(Panel(body, border_style=LIME if result.active else RED, box=box.DOUBLE, padding=(0, 1)))
    return 0 if result.active else 1


def run_engine(console: Console, base: Path, chainlink: bool = True) -> int:
    """``probbot kejar jalan``: the engine itself, in the foreground (the service runs this)."""
    from .kejar_live import serve

    return serve(base, chainlink=chainlink, echo=print)


def command(args, console: Console, base: Path) -> int:
    action = args.aksi or "lihat"
    try:
        if action == "lihat":
            watch(console, base)
        elif action == "on":
            given = (getattr(args, "modal", None) is not None or getattr(args, "port", None) is not None
                     or bool(getattr(args, "strategi", None)))
            current = _running_config(base) or load_config(base)
            return 0 if turn_on(console, base, settings_from(args, current) if given else None) else 1
        elif action == "off":
            turn_off(console, base)
        elif action == "status":
            show_status(console, base)
        elif action == "log":
            show_log(console, base)
        elif action == "laporan":
            show_report(console, base)
        elif action == "web":
            show_web(console, base, fresh_token=args.token_baru)
        elif action == "reset":
            return 0 if do_reset(console, base, yes=args.ya) else 1
        elif action == "cek":
            return 0 if check(console, base) else 1
        elif action == "jalan":
            return run_engine(console, base, chainlink=not args.tanpa_chainlink)
        elif action == "chainlink":
            return check_chainlink(console, feed=args.feed, testnet=args.testnet)
    except KejarError as exc:
        console.print(Text(str(exc), style=RED))
        return 2
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("kejar", help="Dua-Sisi / Kejar-Balik: simulasi 2 akun di pasar BTC 5 menit + web neon")
    p.add_argument("aksi", nargs="?", default="lihat",
                   choices=["lihat", "on", "off", "status", "web", "cek", "log", "laporan", "reset", "jalan",
                            "chainlink"],
                   help="lihat (default) | on | off | status | web | cek | log | laporan | reset | chainlink")
    p.add_argument("--modal", type=float, default=None, help="(on) modal virtual per akun, USD (default: 200)")
    p.add_argument("--port", type=int, default=None, help="(on) port dashboard web (default: 8080)")
    p.add_argument("--strategi", choices=list(STRATEGY_SETS), default=None,
                   help="(on) dua-sisi (default: beli UP+DOWN di bawah $1) | kejar-balik")
    p.add_argument("--token-baru", action="store_true", help="(web) buat kunci akses baru")
    p.add_argument("--ya", action="store_true", help="(reset) tanpa tanya")
    p.add_argument("--tanpa-chainlink", action="store_true", help="(jalan) jangan coba stream Chainlink")
    p.add_argument("--feed", default=None, help="(chainlink) feed ID lain (default: BTC/USD mainnet)")
    p.add_argument("--testnet", action="store_true", help="(chainlink) key testnet saja")
    p.set_defaults(func=command)


# --- menu page ------------------------------------------------------------------------------------

def switch_strategy(console: Console, base: Path) -> bool:
    """Menu: Dua-Sisi <-> Kejar-Balik, keeping both sets' statistics."""
    current = _running_config(base) or load_config(base)
    other = next(k for k in STRATEGY_SETS if k != current.strategy_set)
    if not Confirm.ask(f"Ganti dari {current.set_name} ke {SET_NAME[other]}? (statistik keduanya tetap disimpan)",
                       default=False):
        return False
    return turn_on(console, base, current.switched(other))


def menu_page(console: Console, base: Path) -> None:
    while True:
        console.clear()
        view = load_view(base)
        cfg = _running_config(base) or load_config(base)
        title = f"⚔ {cfg.set_name.upper()} · PAPER"
        console.print(Panel(brief(view), title=Text(title, style=f"bold {MAGENTA}"),
                            title_align="left", border_style=MAGENTA, box=box.ROUNDED, padding=(0, 1)))
        console.print(Text(DISCLAIMER, style="dim"))
        other = next(SET_NAME[k] for k in STRATEGY_SETS if k != cfg.strategy_set)
        items = (("1", "Pantau live (Termux)"), ("2", "Alamat dashboard web"), ("3", "Cek sumber data"),
                 ("4", "Nyalakan 24 jam"), ("5", "Matikan"), ("6", "Laporan per akun"), ("7", "Log terakhir"),
                 ("8", "Mulai baru (reset)"), ("9", f"Ganti strategi ke {other}"), ("0", "Kembali"))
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
            show_web(console, base)
        elif choice == "3":
            check(console, base)
        elif choice == "4":
            turn_on(console, base)
        elif choice == "5":
            turn_off(console, base)
        elif choice == "6":
            show_report(console, base)
        elif choice == "7":
            show_log(console, base)
        elif choice == "8":
            do_reset(console, base)
        elif choice == "9":
            switch_strategy(console, base)
        Prompt.ask("\n[dim]Enter untuk kembali[/]", default="", show_default=False)
