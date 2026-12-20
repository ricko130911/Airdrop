"""Termux dashboard of the paper engine (Dua-Sisi or Kejar-Balik): one screen,
refreshed twice a second.

Everything comes from ``kejar/live.json`` (the engine writes it every second), so
this screen can be opened, closed and opened again while the engine keeps
running. Sized for a phone in portrait (from about 40 columns) and wider screens
alike; when the screen is short, the lower panels are left out rather than cut.
"""
from __future__ import annotations

import time

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .polybid import wib
from .polybid_ui import CYAN, DIM, GREEN, LIME, MAGENTA, PINK, PURPLE, RED, YELLOW, _bar, _panel, clock, money, \
    short_title

BADGE_LOOK = {
    "up": ("▲ PEGANG UP", "bold black on " + GREEN),
    "down": ("▼ PEGANG DOWN", "bold black on " + PINK),
    "ambang": ("◇ DALAM AMBANG", "bold black on " + CYAN),
    "patokan": ("◷ TUNGGU PATOKAN", "bold black on " + YELLOW),
    "mulai": ("◷ TUNGGU WAKTU", "bold black on " + PURPLE),
    "proyeksi": ("◷ HITUNG PROYEKSI", "bold black on " + PURPLE),
    "harga_mati": ("✗ HARGA MATI", "bold black on " + RED),
    "habis": ("✗ MODAL HABIS", "bold black on " + RED),
    "tunggu": ("◷ TUNGGU RONDE", "bold black on grey50"),
    # Dua-Sisi
    "cari": ("◎ CARI PELUANG", "bold black on " + CYAN),
    "kirim": ("➤ KIRIM ORDER", "bold black on " + YELLOW),
    "pasang": ("◆ BID TERPASANG", "bold black on " + PURPLE),
    "timpang": ("⚠ TIMPANG", "bold black on " + YELLOW),
    "pasangan": ("✓ PASANGAN AMAN", "bold black on " + GREEN),
    "akhir": ("◷ DETIK TERAKHIR", "bold black on grey50"),
    "book": ("✗ BOOK BELUM SIAP", "bold black on " + RED),
}
EVENT_STYLE = {"beli": CYAN, "menang": GREEN, "kalah": PINK, "alarm": YELLOW, "hasil": LIME, "patokan": PURPLE,
               "lewati": DIM, "info": DIM, "peluang": LIME, "perbaiki": YELLOW, "timpang": YELLOW,
               "pasangan": GREEN}


def side_name(side) -> str:
    return "UP" if side == 0 else "DOWN" if side == 1 else "-"


def tone(x) -> str:
    return GREEN if (x or 0) > 1e-9 else RED if (x or 0) < -1e-9 else ""


def cents(p) -> str:
    return "-" if p is None else f"{p * 100:.1f}".rstrip("0").rstrip(".") + "¢"


def price(x) -> str:
    return "-" if x is None else f"{x:,.2f}"


def _rows(rows, width: int) -> Group:
    """Label on the left, value on the right, one line each. On a narrow screen the
    label is shortened, never the number."""
    room = max(20, width - 4)  # inside the panel's border and padding
    lines = []
    for key, value in rows:
        value = value.copy() if isinstance(value, Text) else Text(str(value))
        space = room - value.cell_len - 1
        label = Text(str(key), style=DIM)
        if label.cell_len > space:
            label.truncate(max(0, space), overflow="ellipsis")
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append_text(label)
        line.append(" " * max(1, room - label.cell_len - value.cell_len))
        line.append_text(value)
        lines.append(line)
    return Group(*lines)


def _now(view: dict, now: float | None) -> float:
    return now if now is not None else (view.get("now") or time.time())


# --- panels ------------------------------------------------------------------------------------

def header(view: dict, now: float) -> Panel:
    live = view["live"] or {}
    top = Table.grid(expand=True)
    top.add_column()
    top.add_column(justify="right", no_wrap=True)
    left = Text()
    left.append("▌", style=CYAN)
    left.append(f" {live.get('title') or 'KEJAR·BALIK'} ", style=f"bold {CYAN}")
    left.append("▌", style=MAGENTA)
    left.append(" PAPER ", style=f"bold black on {LIME}")
    top.add_row(left, Text(wib(now, "%H:%M:%S") + " WIB", style="bold"))
    n = len(live.get("accounts") or [])
    sub = Text(f"{str(live.get('asset') or 'btc').upper()} {live.get('minutes') or 5}m • {n or 2} akun", style=CYAN)
    if live.get("web_port"):
        sub.append(f" • web :{live['web_port']}", style=DIM)
    if view["alive"] and not view.get("stale"):
        status = Text("● LIVE", style=f"bold {LIME}")
    elif view["alive"]:
        status = Text("● MACET?", style=f"bold {YELLOW}")
    else:
        status = Text("○ MATI", style=f"bold {RED}")
    top.add_row(sub, status)
    return Panel(top, box=box.DOUBLE, border_style=MAGENTA, padding=(0, 1))


def market_panel(view: dict, now: float, width: int) -> Panel:
    live = view["live"] or {}
    m, s, p = live.get("market"), live.get("signal") or {}, live.get("price") or {}
    if not m:
        note = live.get("market_error") or "mencari pasar berikutnya..."
        return _panel(Text(note, style=YELLOW), "PASAR", PURPLE)
    body: list = [Text.assemble(("₿ ", f"bold {YELLOW}"), (short_title(m.get("title") or ""), "bold"))]
    left = max(0.0, float(m["end_ts"]) - now)
    period = float(m["end_ts"]) - float(m["start_ts"])
    head = Text()
    head.append(f"◷ {clock(left)}  ", style=f"bold {PINK if left <= 10 else YELLOW if left <= 60 else CYAN}")
    head.append(f"{wib(m['start_ts'], '%H:%M')}-{wib(m['end_ts'], '%H:%M')} WIB", style="")
    head.append("  · TWAP" if m.get("mode") == "twap" else "  · titik", style=DIM)
    body.append(head)
    body.append(_bar(period - left, period, width - 6, PINK if left <= 60 else PURPLE))
    ptb = s.get("ptb") if s.get("ptb") is not None else m.get("ref")
    src = s.get("ptb_src") or m.get("ref_source")
    margin = s.get("margin")
    rows = [
        ("BTC live", Text(price(p.get("value")) + ("" if p.get("fresh") else " (basi)"),
                          style="bold" if p.get("fresh") else DIM)),
        ("Patokan", Text.assemble((price(ptb), "bold"),
                                  ("  RESMI" if src == "resmi" else "  estimasi" if ptb is not None else "",
                                   GREEN if src == "resmi" else YELLOW))),
        ("Selisih", Text(money(margin, True) + ("  ▲ UP" if (margin or 0) >= 0 else "  ▼ DOWN")
                         if margin is not None else "-", style=f"bold {tone(margin)}")),
    ]
    proj = s.get("proj")
    if proj and proj.get("proj") is not None:
        pu = proj.get("pu") or 0
        rows.append(("Proyeksi akhir", Text(f"{price(proj['proj'])} · P(UP) "
                                            f"{'>99' if pu > 0.995 else '<1' if pu < 0.005 else round(pu * 100)}%",
                                            style=CYAN)))
    basis = live.get("basis") or {}
    if basis.get("n"):
        rows.append(("Kalibrasi", Text(f"{money(basis.get('basis'), True)} {basis.get('method')} "
                                       f"({basis['n']} ronde)", style=DIM)))
    if s.get("sigma") is not None:
        rows.append(("Volatilitas", Text(f"${s['sigma']:.2f}/√s", style=DIM)))
    body.append(_rows(rows, width))
    return _panel(Group(*body), "PASAR", PURPLE)


def _badge_line(a: dict) -> Text:
    look = BADGE_LOOK.get(a.get("badge") or "", (str(a.get("badge") or "-").upper(), "bold black on grey50"))
    line = Text()
    line.append(f" {look[0]} ", style=look[1])
    if a.get("note"):
        line.append(" " + a["note"], style=DIM)
    return line


def _order_text(o: dict) -> Text:
    color = GREEN if o.get("side") == 0 else PINK
    text = Text(f"{side_name(o.get('side'))} {cents(o.get('price'))}×{o.get('shares', 0) - o.get('filled', 0):g}",
                style=color)
    if o.get("cancelling"):
        text.append(" batal", style=DIM)
    elif not o.get("live"):
        text.append(" kirim", style=DIM)
    else:
        text.append(f" antre {o.get('queue', 0):,.0f}", style=DIM)
    return text


def pair_panel(a: dict, color: str, width: int = 80) -> Panel:
    """One Dua-Sisi account: its pairs this round, its bids or the cheapest pair on
    offer, and what pairs and unpaired shares have earned."""
    pair = a.get("pair") or {}
    body: list = [_badge_line(a)]
    pnl = a.get("pnl") or 0.0
    roi = pnl / a["bankroll"] if a.get("bankroll") else 0.0
    body.append(Text.assemble((money(a.get("equity")), "bold"), "  ",
                              (f"{money(pnl, True)} ({roi:+.1%})", f"bold {tone(pnl)}")))
    rows = [("Kas · terkunci", f"{money(a.get('cash'))} · {money(a.get('locked'))}")]
    taker = pair.get("strategy") == "taker"
    scan = pair.get("scan")
    if taker:
        line = pair.get("pair_max") or 0.99
        if scan:
            ok = scan["total"] <= line + 1e-9
            rows.append(("Ask UP+DOWN+fee", Text(f"{cents(scan['total'])} (≤{cents(line)})",
                                                 style=f"bold {GREEN if ok else ''}")))
        else:
            rows.append(("Ask UP+DOWN+fee", Text("-", style=DIM)))
    r = pair.get("round")
    if r:
        gap = r.get("gap") or 0.0
        rows += [
            ("Saham UP / DOWN", f"{r.get('up_sh', 0):g} / {r.get('dn_sh', 0):g}"),
            ("Pasangan · sisa", Text.assemble(f"{r.get('pairs', 0):g} · ",
                                              (f"{abs(gap):g} {side_name(0 if gap > 0 else 1)}" if abs(gap) > 1e-9
                                               else "0", YELLOW if abs(gap) > 1e-9 else ""))),
            ("Biaya per pasang", cents(r.get("pair_cost")) if r.get("pair_cost") is not None else "-"),
            ("Hasil terjamin", Text(money(r.get("sure"), True), style=f"bold {tone(r.get('sure'))}")),
        ]
        if abs(gap) > 1e-9:
            rows.append(("Jika UP / DOWN", Text.assemble((money(r.get("if_up"), True), tone(r.get("if_up"))), " / ",
                                                         (money(r.get("if_down"), True), tone(r.get("if_down"))))))
        if not taker:
            orders = r.get("orders") or []
            if orders:
                for o in orders:
                    rows.append(("Bid", _order_text(o)))
            elif pair.get("quote") is None and r.get("status") == "open":
                rows.append(("Bid", Text("tidak ada", style=DIM)))
        if r.get("status") == "tunggu":
            rows.append(("Status", Text("tunggu hasil resmi", style=YELLOW)))
    else:
        rows.append(("Ronde ini", Text("belum ikut", style=DIM)))
    st = pair.get("stats") or {}
    base = a.get("stats") or {}
    if taker:
        rows.append(("Peluang · lengkapi", f"{st.get('chances', 0)} · {st.get('repairs', 0)}"))
    else:
        rows.append(("Terisi · lengkapi", f"{st.get('fills', 0)} · {st.get('repairs', 0)}"))
    rows.append(("PnL pasangan · sisa", Text.assemble((money(st.get("pnl_pairs"), True), tone(st.get("pnl_pairs"))),
                                                      " · ", (money(st.get("pnl_unpaired"), True),
                                                              tone(st.get("pnl_unpaired"))))))
    rows.append(("Ronde timpang · hari ini",
                 Text.assemble(f"{st.get('lopsided', 0)}/{base.get('rounds_played', 0)} · ",
                               (money(base.get("pnl_today"), True), tone(base.get("pnl_today"))))))
    body.append(_rows(rows, width))
    return _panel(Group(*body), (a.get("name") or a.get("tag") or "AKUN").upper(), color)


def account_panel(a: dict, color: str, width: int = 80) -> Panel:
    if a.get("pair"):
        return pair_panel(a, color, width)
    look = BADGE_LOOK.get(a.get("badge") or "", (str(a.get("badge") or "-").upper(), "bold black on grey50"))
    r = a.get("round")
    if a.get("badge") in ("up", "down") and not (r and r.get("idx")):
        look = (look[0].replace("PEGANG", "SINYAL"), look[1])
    body: list = []
    line = Text()
    line.append(f" {look[0]} ", style=look[1])
    if a.get("note") and a.get("badge") not in ("up", "down"):  # the badge already says it
        line.append(" " + a["note"], style=DIM)
    body.append(line)
    pnl = a.get("pnl") or 0.0
    roi = pnl / a["bankroll"] if a.get("bankroll") else 0.0
    body.append(Text.assemble((money(a.get("equity")), "bold"), "  ",
                              (f"{money(pnl, True)} ({roi:+.1%})", f"bold {tone(pnl)}")))
    rows = [("Kas · terkunci", f"{money(a.get('cash'))} · {money(a.get('locked'))}")]
    if r:
        sizes = a.get("sizes") or []
        nxt = r.get("next_size")
        rows += [
            ("Pegang · nyebrang", Text(f"{side_name(r.get('side'))} · {r.get('crosses', 0)}×",
                                       style=GREEN if r.get("side") == 0 else PINK if r.get("side") == 1 else "")),
            ("Level · berikut", f"{r.get('idx', 0)}/{len(sizes)} · {f'{nxt:g} sh' if nxt else 'habis'}"),
            ("Saham UP / DOWN", f"{r.get('up_sh', 0):.1f} / {r.get('dn_sh', 0):.1f}"),
            ("Jika UP / DOWN", Text.assemble((money(r.get("if_up"), True), tone(r.get("if_up"))), " / ",
                                             (money(r.get("if_down"), True), tone(r.get("if_down"))))),
        ]
        buys = r.get("buys") or []
        if buys:
            b = buys[-1]
            rows.append(("Beli terakhir", Text(f"{side_name(b.get('side'))} {b.get('got', 0):g} @ {cents(b.get('avg'))}",
                                               style=GREEN if b.get("side") == 0 else PINK)))
        if r.get("status") == "tunggu":
            rows.append(("Status", Text("tunggu hasil resmi", style=YELLOW)))
    else:
        rows.append(("Ronde ini", Text("belum ikut", style=DIM)))
    st = a.get("stats") or {}
    wr = st.get("win_rate")
    rows.append(("Menang/kalah · hari ini",
                 Text.assemble(f"{st.get('wins', 0)}/{st.get('losses', 0)}" + (f" {wr:.0%}" if wr is not None else ""),
                               " · ", (money(st.get("pnl_today"), True), tone(st.get("pnl_today"))))))
    rows.append(("Terburuk · beruntun", f"{money(st.get('worst'), True)} · {st.get('streak_loss_max', 0)}×"))
    body.append(_rows(rows, width))
    if a.get("surge"):
        sg = a["surge"]
        body.append(Text(f"⚡ LONJAKAN ASK {side_name(sg.get('side'))} +{(sg.get('rise') or 0) * 100:.0f}¢",
                         style=f"bold {YELLOW}"))
    return _panel(Group(*body), (a.get("name") or a.get("tag") or "AKUN").upper(), color)


def book_panel(view: dict) -> Panel:
    live = view["live"] or {}
    books = live.get("books") or {}
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(no_wrap=True)
    grid.add_column(justify="right", no_wrap=True)
    grid.add_column(justify="right", no_wrap=True)
    grid.add_column(justify="right", no_wrap=True, style=DIM)
    for name, color in (("up", GREEN), ("down", PINK)):
        b = books.get(name)
        if not b:
            grid.add_row(Text(name.upper(), style=f"bold {color}"), "-", "-", "belum ada")
            continue
        age = b.get("age")
        grid.add_row(Text(name.upper(), style=f"bold {color}"), Text(f"bid {cents(b.get('bid'))}", style=GREEN),
                     Text(f"ask {cents(b.get('ask'))}", style=PINK),
                     f"{b.get('source') or '-'} {age:.0f}s" if age is not None else (b.get("source") or "-"))
    fee = live.get("fee") or {}
    parts = [grid]
    q = live.get("pair_quote")
    if q and q.get("ask_sum") is not None:
        line = Text("ask UP+DOWN ", style=DIM)
        line.append(cents(q["ask_sum"]), style="bold")
        line.append(f" +fee {cents(q.get('fee'))} = ", style=DIM)
        line.append(cents(q.get("total")), style=f"bold {GREEN if (q.get('total') or 9) < 1 else PINK}")
        if q.get("bid_sum") is not None:
            line.append(f" · bid {cents(q['bid_sum'])}", style=DIM)
        parts.append(line)
    parts.append(Text(f"fee rate {fee.get('rate')} eksp {fee.get('exp')} · jeda {fee.get('latency') or 0:.2f}s",
                      style=DIM))
    return _panel(Group(*parts), "ORDER BOOK", CYAN)


def history_panel(view: dict, rows_max: int = 5) -> Panel:
    live = view["live"] or {}
    entries = []
    for a in live.get("accounts") or []:
        for r in a.get("recent") or []:
            entries.append((a.get("tag"), r))
    entries.sort(key=lambda x: (-(x[1].get("start") or 0), str(x[0])))
    waiting = live.get("unsettled") or 0
    title = "RIWAYAT" + (f" • {waiting} tunggu hasil" if waiting else "")
    if not entries:  # a table with nothing in it only squeezes its columns on a phone
        return _panel(Text("belum ada ronde selesai", style=DIM), title, PINK)
    table = Table(box=box.SIMPLE_HEAD, expand=True, show_edge=False, pad_edge=False, header_style="bold",
                  padding=(0, 0, 0, 1))
    table.add_column("Jam", no_wrap=True)
    table.add_column("Akun", no_wrap=True)
    table.add_column("Menang", no_wrap=True)
    pairs = live.get("strategy_set") == "dua-sisi"
    table.add_column("Psg" if pairs else "X", justify="right", no_wrap=True)
    table.add_column("PnL", justify="right", no_wrap=True)
    for tag, r in entries[:rows_max]:
        win = "refund" if r.get("win_src") == "kedaluwarsa" else (r.get("winner") or "-")
        middle = f"{r.get('crosses', 0)}"
        if pairs:
            middle = f"{min(r.get('up_sh') or 0, r.get('dn_sh') or 0):g}"
        table.add_row(wib(r.get("start"), "%H:%M"), str(tag),
                      Text(win, style=GREEN if win == "UP" else PINK if win == "DOWN" else YELLOW),
                      middle, Text(money(r.get("pnl"), True), style=tone(r.get("pnl"))))
    return _panel(table, title, PINK)


def feed_panel(view: dict, width: int = 80) -> Panel:
    """Each source as a dot and its name, wrapped by hand so a dot never ends a line
    apart from its name."""
    feeds = (view["live"] or {}).get("feeds") or {}
    room = max(16, width - 4)
    lines, line = [], Text()
    for name, f in feeds.items():
        label = str(f.get("label") or name)
        item = Text.assemble(("● " if f.get("ok") else "○ ", LIME if f.get("ok") else DIM),
                             (label, "" if f.get("ok") else DIM))
        if line.cell_len and line.cell_len + 2 + item.cell_len > room:
            lines.append(line)
            line = Text()
        if line.cell_len:
            line.append("  ")
        line.append_text(item)
    if line.cell_len:
        lines.append(line)
    return _panel(Group(*lines) if lines else Text("-", style=DIM), "FEED", CYAN)


def events_panel(view: dict, n: int = 4) -> Panel:
    events = (view["live"] or {}).get("events") or []
    body = []
    for e in events[-n:][::-1]:
        body.append(Text.assemble((wib(e.get("ts"), "%H:%M:%S") + " ", DIM),
                                  (str(e.get("text") or ""), EVENT_STYLE.get(e.get("kind"), ""))))
    return _panel(Group(*body) if body else Text("belum ada", style=DIM), "KEJADIAN", PURPLE)


def footer(view: dict) -> Text:
    if not view["alive"]:
        hint = "Mesin mati. Nyalakan: probbot kejar on"
        if view.get("problem"):
            hint = f"Galat: {view['problem']}\n{hint}"
        return Text(hint, style=YELLOW)
    errors = (view["live"] or {}).get("errors") or {}
    if errors:
        where, text = next(iter(errors.items()))
        return Text(f"! {where}: {text}", style=YELLOW)
    return Text("UANG VIRTUAL · Ctrl+C = keluar · bot tetap jalan · web: probbot kejar web", style=f"italic {DIM}")


ACCOUNT_COLORS = (LIME, MAGENTA, CYAN, YELLOW)


def sections(view: dict, width: int, now: float | None = None) -> list:
    """The dashboard's parts, top to bottom."""
    now = _now(view, now)
    live = view["live"] or {}
    if not live:
        text = ("Mesin menyala, menunggu data pertama..." if view["alive"]
                else "Belum pernah dijalankan.\nNyalakan: probbot kejar on")
        return [header(view, now), _panel(Text(text, style=YELLOW), "MESIN", PURPLE), footer(view)]
    parts = [header(view, now), market_panel(view, now, width)]
    for i, a in enumerate(live.get("accounts") or []):
        parts.append(account_panel(a, ACCOUNT_COLORS[i % len(ACCOUNT_COLORS)], width))
    parts += [book_panel(view), history_panel(view), feed_panel(view, width), events_panel(view), footer(view)]
    return parts


def render(view: dict, console: Console, now: float | None = None) -> Group:
    """Every section that fits the screen's height, most important first (header,
    market, accounts, footer, then the rest), shown in their usual order."""
    width = console.width
    parts = sections(view, width, now)
    if len(parts) <= 3:
        return Group(*parts)
    n = len(parts)
    footer_i = n - 1
    priority = [0, 1] + list(range(2, n - 5)) + [footer_i] + list(range(n - 5, n - 1))
    options = console.options.update(width=width)
    heights = [len(console.render_lines(p, options, pad=False)) for p in parts]
    room = max(console.height, 10)
    keep: set[int] = set()
    used = 0
    for i in priority:
        if used + heights[i] <= room or not keep:
            keep.add(i)
            used += heights[i]
    return Group(*(p for i, p in enumerate(parts) if i in keep))


def brief(view: dict) -> Text:
    """One line for the home menu."""
    live = view["live"] or {}
    if not live and not view.get("has_state"):
        return Text("⚔ Dua-Sisi belum dinyalakan", style=DIM)
    name = "Dua-Sisi" if live.get("strategy_set", "dua-sisi") == "dua-sisi" else "Kejar-Balik"
    line = Text(f"⚔ {name} ", style="bold")
    line.append("● jalan" if view["alive"] else "○ mati", style=LIME if view["alive"] else DIM)
    for a in live.get("accounts") or []:
        pnl = a.get("pnl") or 0.0
        line.append(f" · {a.get('tag')} {money(pnl, True)}", style=tone(pnl) or DIM)
    return line


def report_text(view: dict) -> str:
    """``probbot kejar laporan``: a plain report per account, to read or paste."""
    live = view["live"] or {}
    out = []
    for a in live.get("accounts") or []:
        st = a.get("stats") or {}
        wr = st.get("win_rate")
        if a.get("pair"):
            out += pair_report(a)
            continue
        out += [
            f"== {a.get('name')} ({a.get('strategy')}) ==",
            f"Saldo     : {money(a.get('equity'))} (modal {money(a.get('bankroll'))}, PnL {money(a.get('pnl'), True)})",
            f"Kas       : {money(a.get('cash'))} · terkunci {money(a.get('locked'))}",
            f"Ronde     : dilihat {st.get('rounds_seen', 0)}, ikut {st.get('rounds_played', 0)}",
            f"Menang    : {st.get('wins', 0)} · kalah {st.get('losses', 0)} · seri {st.get('flat', 0)}"
            + (f" · win rate {wr:.0%}" if wr is not None else ""),
            f"PnL total : {money(st.get('pnl_total'), True)} · hari ini {money(st.get('pnl_today'), True)}",
            f"Terbaik   : {money(st.get('best'), True)} · terburuk {money(st.get('worst'), True)}",
            f"Kalah beruntun maks: {st.get('streak_loss_max', 0)} · modal ronde terbesar {money(st.get('max_cost'))}",
            f"Beli total: {st.get('buys', 0)} · fee {money(st.get('fees'))} · tangga habis {st.get('last_level', 0)}×",
            f"Nyebrang  : rata {st.get('crosses_avg') or 0:.1f} · maks {st.get('crosses_max', 0)}",
            f"Estimasi patokan meleset: {st.get('est_wrong', 0)} dari {st.get('est_n', 0)} ronde",
        ]
        if a.get("broke_at"):
            out.append(f"MODAL HABIS sejak {wib(a['broke_at'], '%Y-%m-%d %H:%M')} WIB")
        out.append("")
    if not out:
        return "Belum ada data. Nyalakan: probbot kejar on"
    if live.get("strategy_set", "dua-sisi") == "dua-sisi":
        out.append("Uang virtual. Pasangan UP+DOWN selalu dibayar $1, jadi untungnya pasti hanya kalau dibeli di "
                   "bawah $1 termasuk fee. Saham tanpa pasangan (maker yang terisi satu sisi) ikut untung-rugi "
                   "seperti taruhan biasa.")
    else:
        out.append("Uang virtual. Hasil masa lalu bukan jaminan: ukuran beli naik setiap kali harga menyeberang "
                   "patokan, jadi satu ronde yang bolak-balik bisa memakan banyak modal.")
    return "\n".join(out)


def pair_report(a: dict) -> list[str]:
    st = a.get("stats") or {}
    pair = a.get("pair") or {}
    ps = pair.get("stats") or {}
    wr = st.get("win_rate")
    taker = pair.get("strategy") == "taker"
    rule = (f"beli kalau ask UP + ask DOWN + fee ≤ {cents(pair.get('pair_max'))}" if taker
            else f"bid UP + bid DOWN = {cents(pair.get('bid_sum'))}")
    out = [
        f"== {a.get('name')} ({a.get('strategy')}) ==",
        f"Aturan    : {rule}; lengkapi sisi kurang sampai {cents(pair.get('repair_max'))} per pasang",
        f"Saldo     : {money(a.get('equity'))} (modal {money(a.get('bankroll'))}, PnL {money(a.get('pnl'), True)})",
        f"Kas       : {money(a.get('cash'))} · terkunci {money(a.get('locked'))}",
        f"Ronde     : dilihat {st.get('rounds_seen', 0)}, ikut {st.get('rounds_played', 0)}, timpang "
        f"{ps.get('lopsided', 0)}",
        f"Untung    : {st.get('wins', 0)} · rugi {st.get('losses', 0)} · impas {st.get('flat', 0)}"
        + (f" · {wr:.0%} untung" if wr is not None else ""),
        f"PnL total : {money(st.get('pnl_total'), True)} · hari ini {money(st.get('pnl_today'), True)}",
        f"  pasangan: {money(ps.get('pnl_pairs'), True)} dari {ps.get('pair_sh') or 0:g} pasang",
        f"  sisa    : {money(ps.get('pnl_unpaired'), True)} dari {ps.get('unpaired_sh') or 0:g} saham tanpa pasangan",
        f"Terbaik   : {money(st.get('best'), True)} · terburuk {money(st.get('worst'), True)}",
        f"Beli      : {st.get('buys', 0)} · fee {money(st.get('fees'))} · lengkapi {ps.get('repairs', 0)}×",
    ]
    if taker:
        avg, low = ps.get("scan_avg"), ps.get("scan_min")
        n = ps.get("scan_n") or 0
        out.append(f"Peluang   : {ps.get('chances', 0)}× · order kurang terisi {ps.get('legs_short', 0)} dari "
                   f"{ps.get('legs', 0)}")
        out.append(f"Ask+fee   : rata {cents(avg)} · termurah {cents(low)} · ≤ batas {ps.get('scan_hits', 0)} dari "
                   f"{n} detik")
    else:
        out.append(f"Bid       : {ps.get('orders', 0)} dipasang · {ps.get('fills', 0)}× terisi · "
                   f"{ps.get('cancels', 0)} dibatalkan")
    if a.get("broke_at"):
        out.append(f"MODAL HABIS sejak {wib(a['broke_at'], '%Y-%m-%d %H:%M')} WIB")
    out.append("")
    return out
