"""Termux dashboard for Polybid 99¢: one screen, refreshed twice a second.

Sized for a phone in portrait (from about 40 columns) and wider screens alike.
When the screen is short, the lower panels are left out rather than cut in half.
"""
from __future__ import annotations

import math
import re
import time

from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .polybid import PolybidConfig, summary, wib

PINK, MAGENTA, PURPLE, CYAN, LIME = "#ff5fd7", "#ff2bd6", "#b388ff", "#2ee6ff", "#c6ff00"
GREEN, RED, YELLOW, DIM = "#5cff8a", "#ff5c8a", "#ffd75f", "grey58"
ASSET_ICON = {"btc": "₿", "eth": "Ξ"}
DECISION_LOOK = {
    "tunggu": ("◷ TUNGGU", "bold black on " + CYAN),
    "pasang": ("▲ PASANG", "bold black on " + LIME),
    "terpasang": ("● BID TERPASANG", "bold black on " + LIME),
    "terisi": ("✓ TERISI", "bold black on " + GREEN),
    "membatalkan": ("■ MEMBATALKAN", "bold black on " + YELLOW),
    "batal": ("■ BATAL AMAN", "bold black on " + YELLOW),
}
RESULT_LOOK = {
    "menang": ("MENANG", GREEN), "balik": ("BALIK", RED), "tanpa_fill": ("TANPA FILL", CYAN),
    "tidak_pasang": ("tdk pasang", DIM), "dilewati": ("dilewati", DIM), "kedaluwarsa": ("dibatalkan", YELLOW),
    "50-50": ("50-50", YELLOW),
}


def money(x, signed: bool = False, decimals: int = 2) -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "-"
    sign = ("+" if x > 0 else "-" if x < 0 else "") if signed else ("-" if x < 0 else "")
    return f"{sign}${abs(x):,.{decimals}f}"


def usd(x) -> str:
    return "-" if x is None else f"{x:,.2f}"


def _title(text: str, color: str) -> Text:
    t = Text()
    t.append("▌", style=color)
    t.append(f" {text} ", style=f"bold black on {color}")
    t.append("▐", style=color)
    return t


def _panel(body, title: str, color: str) -> Panel:
    return Panel(body, title=_title(title, color), title_align="left", border_style=color,
                 box=box.ROUNDED, padding=(0, 1))


def _rows(rows) -> Table:
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(style=DIM, no_wrap=True, overflow="ellipsis")
    grid.add_column(justify="right", no_wrap=True)
    for key, value in rows:
        grid.add_row(key, value if isinstance(value, Text) else Text(str(value)))
    return grid


def _bar(done: float, total: float, width: int, color: str) -> Text:
    """A one-line bar that ends its line (rich's ProgressBar does not, inside a Group)."""
    width = max(10, width)
    filled = round(width * max(0.0, min(done, total)) / max(total, 1e-9))
    return Text.assemble(("━" * filled, color), ("─" * (width - filled), "grey35"))


def clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def short_title(title: str) -> str:
    return re.sub(r"^.*?up or down\s*[-–]\s*", "", title or "", flags=re.IGNORECASE) or title or "-"


# --- panels ------------------------------------------------------------------------------------

def header(view: dict, cfg: PolybidConfig, now: float) -> Panel:
    alive, stale = view["alive"], view.get("stale")
    top = Table.grid(expand=True)
    top.add_column()
    top.add_column(justify="right", no_wrap=True)
    left = Text()
    left.append("▌", style=CYAN)
    left.append(f" POLYBID {cfg.bid_price * 100:g}¢ ", style=f"bold {CYAN}")
    left.append("▌", style=MAGENTA)
    left.append(" PAPER ", style=f"bold black on {LIME}")
    top.add_row(left, Text(wib(now, "%H:%M:%S") + " WIB", style="bold"))
    sub = Text(f"{cfg.asset.upper()} {cfg.minutes}m • maker {cfg.bid_price * 100:g}¢ • {cfg.shares:g} sh",
               style=CYAN)
    if alive and not stale:
        status = Text("● LIVE", style=f"bold {LIME}")
    elif alive:
        status = Text("● MACET?", style=f"bold {YELLOW}")
    else:
        status = Text("○ MATI", style=f"bold {RED}")
    top.add_row(sub, status)
    return Panel(top, box=box.DOUBLE, border_style=MAGENTA, padding=(0, 1))


def market_panel(view: dict, cfg: PolybidConfig, now: float, width: int) -> Panel:
    state, live = view["state"] or {}, view["live"]
    w = state.get("window")
    body: list = []
    if not w:
        note = live.get("market_error") or "mencari pasar berikutnya..."
        body.append(Text(note, style=YELLOW))
        return _panel(Group(*body), "MARKET", PURPLE)
    icon = ASSET_ICON.get(cfg.asset, "◆")
    body.append(Text.assemble((icon + " ", f"bold {YELLOW}"), (short_title(w["title"]), "bold")))
    fee = Text(f"{wib(w['start_ts'])} → {wib(w['end_ts'])} WIB", style="")
    fee.append("  fee 0% maker", style=DIM)
    body.append(fee)
    left = w["end_ts"] - now
    in_zone = left <= cfg.bid_zone_s
    phase = Text()
    phase.append(f"◷ {clock(left)}  ", style=f"bold {YELLOW}")
    phase.append(f"ZONA BID {cfg.bid_zone_s:g}s" if in_zone else "MEMANTAU", style=f"bold {MAGENTA if in_zone else CYAN}")
    if w["mode"] == "twap":
        phase.append("  · TWAP", style=DIM)
    body.append(phase)
    period = cfg.minutes * 60
    body.append(_bar(period - left, period, width - 6, MAGENTA if in_zone else PURPLE))
    order = w.get("order")
    status = Text("Order: ", style=DIM)
    if order and order["status"] == "terbuka" and order.get("cancel_at") is not None:
        status.append(" MEMBATALKAN ", style=f"bold black on {YELLOW}")
        status.append(f" {order['side']} {order['filled']:g}/{order['shares']:g}", style="bold")
    elif order and order["status"] == "terbuka":
        status.append(" TERPASANG ", style=f"bold black on {LIME}")
        status.append(f" {order['side']} {order['filled']:g}/{order['shares']:g}", style="bold")
    elif w.get("filled", 0) > 0:
        status.append(" TERISI ", style=f"bold black on {GREEN}")
        status.append(f" {w['side']} {w['filled']:g} sh = {money(w['cost'])}", style="bold")
    elif order:
        status.append(" BATAL ", style=f"bold black on {YELLOW}")
        status.append(f" {order.get('reason', '')}", style=DIM)
    else:
        status.append(" MENUNGGU ", style=f"bold white on {PURPLE}")
    body.append(status)
    if not in_zone:
        body.append(Text(f"bid {cfg.bid_price * 100:g}¢ boleh dipasang {max(0, int(left - cfg.bid_zone_s))}s lagi",
                         style=DIM))
    return _panel(Group(*body), "MARKET", PURPLE)


def decision_panel(view: dict, cfg: PolybidConfig) -> Panel:
    w = (view["state"] or {}).get("window") or {}
    sig = view["live"].get("signal") or {}
    label, style = DECISION_LOOK.get(w.get("decision") or "tunggu", DECISION_LOOK["tunggu"])
    big = Text()
    big.append("░▒▓ ", style=CYAN)
    big.append(f" {label} ", style=style)
    big.append(" ▓▒░", style=CYAN)
    lines = [Align.center(big)]
    lead = sig.get("lead")
    if lead:
        arrow, color = ("▲", GREEN) if lead == "UP" else ("▼", RED)
        lines.append(Align.center(Text.assemble(("Unggul: ", "bold " + RED if lead == "DOWN" else "bold " + GREEN),
                                                (f"{arrow} {lead}", f"bold {color}"))))
    reason = w.get("reason") or sig.get("reason") or ""
    if reason:
        lines.append(Align.center(Text(reason, style="")))
    return _panel(Group(*lines), "KEPUTUSAN", MAGENTA)


def model_panel(view: dict, cfg: PolybidConfig, width: int) -> Panel:
    state, live = view["state"] or {}, view["live"]
    w = state.get("window") or {}
    sig = live.get("signal") or {}
    price = live.get("price") or {}
    twap = w.get("mode") == "twap"
    ref_source = {"resmi": "resmi", "chainlink": "Chainlink", "taksiran": "taksiran"}.get(w.get("ref_source"), "-")
    margin = sig.get("margin")
    rows = [(f"Patokan ({ref_source})", Text(usd(w.get("ref")), style="bold"))]
    rows.append(("Harga ≈", usd(sig.get("price") if sig.get("price") is not None else price.get("value"))))
    rows.append(("Proyeksi " + ("TWAP" if twap else "akhir"), Text(usd(sig.get("projection")), style=f"bold {CYAN}")))
    if margin is not None:
        arrow, color = ("▲", GREEN) if margin >= 0 else ("▼", RED)
        bp = sig.get("margin_bp")
        rows.append(("Margin", Text(f"{arrow} {margin:+,.2f}" + (f" ({bp:+.1f} bp)" if bp is not None else ""),
                                    style=color)))
    z = sig.get("z")
    z_style = LIME if z is not None and z >= cfg.z_place else (YELLOW if z is not None and z >= cfg.z_cancel else MAGENTA)
    rows.append(("Margin aman (z)", Text(("-" if z is None else ("∞" if z > 99 else f"{z:.1f}σ"))
                                         + f" (≥{cfg.z_place:g} / <{cfg.z_cancel:g})", style=z_style)))
    p_rev = sig.get("p_rev")
    rows.append(("Peluang balik", Text("-" if p_rev is None else f"{p_rev:.3%}",
                                       style=LIME if p_rev is not None and p_rev <= cfg.max_p_rev else MAGENTA)))
    if margin is not None:
        rows.append(("Gerak pembalik", f"+${abs(margin):,.0f}"))
    momentum = sig.get("momentum") or 0.0
    rows.append((f"Momentum lawan {cfg.momentum_s:g}s",
                 Text(f"${momentum:,.0f} / batas ${cfg.momentum_limit:g}",
                      style=RED if momentum > cfg.momentum_limit else "")))
    if twap:
        rows.append(("Detik TWAP tercatat", f"{sig.get('twap_seen') or 0}/{int(cfg.twap_seconds)}"))
    vol = sig.get("vol")
    rows.append(("Volatilitas", "-" if vol is None else f"${vol:,.2f}/√s"))
    parts: list = [_rows(rows)]
    if z is not None:
        parts.append(_bar(min(z, cfg.z_place), cfg.z_place, width - 6, LIME if z >= cfg.z_place else MAGENTA))
    basis = live.get("basis") or {}
    source = price.get("source") or "-"
    if source == "chainlink":
        note = "≈ harga dari stream Chainlink Polymarket (sumber resolusi)"
    else:
        note = f"≈ harga dari {source} (bukan stream Chainlink)"
        if basis.get("n"):
            note += f"; kalibrasi n={basis['n']}, basis {basis['mean']:+.2f}"
    parts.append(Text(note, style=f"italic {DIM}"))
    return _panel(Group(*parts), "TWAP 60s" if twap else "MODEL", CYAN)


def book_panel(view: dict, cfg: PolybidConfig) -> Panel:
    live = view["live"]
    w = (view["state"] or {}).get("window") or {}
    books = live.get("books") or {}
    sig = live.get("signal") or {}
    lead = sig.get("lead")
    table = Table(box=box.SIMPLE_HEAD, expand=True, show_edge=False, pad_edge=False, header_style="bold",
                  padding=(0, 0, 0, 1))
    table.add_column("", no_wrap=True)
    table.add_column("BID", justify="right", no_wrap=True)
    table.add_column("ASK", justify="right", no_wrap=True)
    table.add_column(f"≥{cfg.bid_price * 100:g}¢", justify="right", no_wrap=True)

    def cents(x):
        return "-" if x is None else f"{x * 100:g}¢"

    for key, name, arrow, color in (("up", "UP", "▲", GREEN), ("down", "DOWN", "▼", RED)):
        b = books.get(key) or {}
        label = Text(f"{arrow} {name}", style=f"bold {color}")
        if lead == name:
            label.append(" ★", style="bold")
        table.add_row(label, Text(cents(b.get("bid")), style=LIME), Text(cents(b.get("ask")), style=MAGENTA),
                      Text(f"{b.get('wall') or 0:,.0f}", style=MAGENTA))
    lines: list = [table]
    if lead in ("UP", "DOWN"):
        b = books.get(lead.lower()) or {}
        wall = Text(f"Tembok ≥{cfg.bid_price * 100:g}¢ sisi {lead}: ", style=DIM)
        wall.append(f"{b.get('wall') or 0:,.0f} share", style=f"bold {MAGENTA}")
        wall.append(f"  (ask {cents(b.get('ask'))})", style=DIM)
        lines.append(wall)
    order = w.get("order")
    if order and order["status"] == "terbuka":
        lines.append(Text(f"Antrean depan kita: {order['queue_ahead']:,.0f} sh "
                          f"(awal {order['queue_start']:,.0f})", style=YELLOW))
    source = (books.get("up") or {}).get("source") or "-"
    lines.append(Text(f"sumber: {source}  ★ = pemimpin", style=f"italic {DIM}"))
    return _panel(Group(*lines), "ORDER BOOK", LIME)


def stats_panel(view: dict, cfg: PolybidConfig, now: float) -> Panel:
    state, live = view["state"] or {}, view["live"]
    stats = state.get("stats") or {}
    cash = live.get("cash") or {}
    s = summary(state, cfg, now) if state else {}
    rows = [
        ("Saldo kas", Text(money(cash.get("free", state.get("cash"))), style="bold")),
        ("Terkunci di order/posisi", money(cash.get("locked", 0.0))),
        ("PnL hari ini (WIB)", Text(money(s.get("pnl_today", 0.0), True),
                                    style=GREEN if s.get("pnl_today", 0) >= 0 else RED)),
        ("PnL total", Text(money(stats.get("pnl_total", 0.0), True),
                           style=f"bold {GREEN if stats.get('pnl_total', 0) >= 0 else RED}")),
        ("Menang / Balik / Tanpa Fill", Text.assemble((str(stats.get("wins", 0)), f"bold {GREEN}"), (" / ", DIM),
                                                     (str(stats.get("losses", 0)), f"bold {RED}"), (" / ", DIM),
                                                     (str(stats.get("no_fill", 0)), f"bold {CYAN}"))),
        ("Batal aman (order)", Text(str(stats.get("cancels", 0)), style=PURPLE)),
        ("Tidak pasang (window)", str(stats.get("not_placed", 0) + stats.get("skipped", 0))),
    ]
    filled = s.get("filled", 0)
    if filled:
        rows.append(("Menang (CI 95%)",
                     Text(f"{s['win_rate']:.0%} ({s['win_lo'] * 100:.0f}–{s['win_hi'] * 100:.0f}%)",
                          style=GREEN if s["proven"] else YELLOW)))
    rows.append(("Impas butuh menang >", Text(f"{s.get('breakeven', cfg.bid_price):.0%}", style=YELLOW)))
    if stats.get("signals"):
        rows.append(("Balik: taksiran/nyata",
                     f"{stats['signal_p_rev']:.1f}/{stats.get('signal_reversals', 0)} dari {stats['signals']}"))
    body = [_rows(rows)]
    if filled and not s["proven"]:
        body.append(Text(f"Belum terbukti: batas bawah {s['win_lo']:.0%} < impas {s['breakeven']:.0%}. "
                         f"1 kali balik = -{money(cfg.bid_price * cfg.shares)}.", style=f"italic {DIM}"))
    return _panel(Group(*body), f"STATISTIK • modal {money(cfg.bankroll, decimals=0)}", CYAN)


def history_panel(view: dict, cfg: PolybidConfig, rows_max: int = 5) -> Panel:
    state = view["state"] or {}
    table = Table(box=box.SIMPLE_HEAD, expand=True, show_edge=False, pad_edge=False, header_style="bold",
                  padding=(0, 0, 0, 1))
    table.add_column("Jam", no_wrap=True)
    table.add_column("Aksi", no_wrap=True, overflow="ellipsis")
    table.add_column("Hasil", no_wrap=True, overflow="ellipsis")
    table.add_column("PnL", justify="right", no_wrap=True)

    def action(w: dict) -> Text:
        if w.get("filled"):
            return Text(f"isi {w['filled']:g} {w.get('side') or ''}", style=LIME)
        if w.get("cancels"):
            return Text(f"batal ×{w['cancels']}", style=CYAN)
        if w.get("placed"):
            return Text(f"pasang ×{w['placed']}", style=CYAN)
        return Text("tdk pasang", style=DIM)

    entries = []
    w = state.get("window")
    if w:
        entries.append((w, Text("berjalan", style=MAGENTA), Text("…", style=DIM)))
    for u in reversed(state.get("unsettled") or []):
        entries.append((u, Text("tunggu hasil", style=YELLOW), Text("…", style=DIM)))
    for h in reversed(state.get("history") or []):
        label, color = RESULT_LOOK.get(h.get("result") or "", (h.get("result") or "-", DIM))
        pnl = h.get("pnl") or 0.0
        entries.append((h, Text(label, style=f"bold {color}"),
                        Text(money(pnl, True), style=GREEN if pnl > 0 else RED if pnl < 0 else "")))
    for item, result, pnl in entries[:rows_max]:
        table.add_row(wib(item["start_ts"]), action(item), result, pnl)
    if not entries:
        table.add_row("-", Text("belum ada", style=DIM), "", "")
    return _panel(table, "RIWAYAT", PINK)


def feed_panel(view: dict) -> Panel:
    feeds = (view["live"] or {}).get("feeds") or {}
    line = Text()
    for i, (name, f) in enumerate(feeds.items()):
        if i:
            line.append("  ")
        line.append("● " if f.get("ok") else "○ ", style=LIME if f.get("ok") else DIM)
        line.append(f.get("label") or name, style="" if f.get("ok") else DIM)
    return _panel(line, "FEED", CYAN)


def footer(view: dict) -> Text:
    if not view["alive"]:
        hint = "Mesin mati. Nyalakan: probbot polybid on"
        if view.get("problem"):
            hint = f"Galat: {view['problem']}\n{hint}"
        return Text(hint, style=YELLOW)
    return Text("UANG VIRTUAL · Ctrl+C = keluar · bot tetap jalan di VPS", style=f"italic {DIM}")


def sections(view: dict, width: int, now: float | None = None) -> list:
    """The dashboard's parts, top to bottom."""
    now = view.get("now") or time.time() if now is None else now
    cfg = view["config"]
    if view["state"] is None:
        return [header(view, cfg, now),
                _panel(Text("Belum pernah dijalankan.\nNyalakan: probbot polybid on", style=YELLOW), "POLYBID", PURPLE),
                footer(view)]
    return [header(view, cfg, now), market_panel(view, cfg, now, width), decision_panel(view, cfg),
            model_panel(view, cfg, width), book_panel(view, cfg), stats_panel(view, cfg, now),
            history_panel(view, cfg), feed_panel(view), footer(view)]


# keep these when the screen is short, in this order of importance
PRIORITY = (0, 1, 2, 8, 3, 4, 5, 6, 7)


def render(view: dict, console: Console, now: float | None = None) -> Group:
    """Every section that fits the screen's height, most important first, shown in
    their usual order."""
    width = console.width
    parts = sections(view, width, now)
    if len(parts) < len(PRIORITY):
        return Group(*parts)
    options = console.options.update(width=width)
    heights = [len(console.render_lines(p, options, pad=False)) for p in parts]
    room = max(console.height, 10)
    keep: set[int] = set()
    used = 0
    for i in PRIORITY:
        if used + heights[i] <= room or not keep:
            keep.add(i)
            used += heights[i]
    return Group(*(p for i, p in enumerate(parts) if i in keep))


def brief(view: dict) -> Text:
    """One line for the menu: is it running, and how much is the virtual bankroll."""
    state, cfg = view["state"], view["config"]
    if state is None:
        return Text("◎ Polybid 99¢ belum dinyalakan", style=DIM)
    stats = state.get("stats") or {}
    line = Text("◎ Polybid ", style="bold")
    line.append("● jalan" if view["alive"] else "○ mati", style=LIME if view["alive"] else DIM)
    pnl = stats.get("pnl_total", 0.0)
    line.append(f" · PnL {money(pnl, True)}", style=GREEN if pnl >= 0 else RED)
    line.append(f" · {stats.get('wins', 0)}/{stats.get('losses', 0)}/{stats.get('no_fill', 0)}", style=DIM)
    line.append(f" · modal {money(cfg.bankroll, decimals=0)}", style=DIM)
    return line
