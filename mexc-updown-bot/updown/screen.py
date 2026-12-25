"""Tampilan terminal untuk layar HP (40-46 kolom)."""
from __future__ import annotations

import re
import textwrap

from . import model
from .engine import FILLED, VOID
from .strategy import DOWN, UP, cents

WIDTH = 46
ANSI = re.compile(r"\x1b\[[0-9;]*m")
BLOCKS = "▁▂▃▄▅▆▇█"


def paint(code: str):
    return lambda text: f"\x1b[{code}m{text}\x1b[0m"


green, red, yellow = paint("38;5;48"), paint("38;5;203"), paint("38;5;221")
orange, dim, bold = paint("1;38;5;214"), paint("38;5;245"), paint("1")
TINT = {UP: green, DOWN: red}


def money(value: float) -> str:
    return f"{'+' if value >= 0 else '-'}${abs(value):,.2f}"


def gap_text(value: float) -> str:
    return TINT[UP if value >= 0 else DOWN](("▲ " if value >= 0 else "▼ ") + money(value))


def width(text: str) -> int:
    return len(ANSI.sub("", text))


def clip(text: str, room: int) -> str:
    """Potong teks berwarna agar pas `room` kolom, atau tambahi spasi bila kurang."""
    if width(text) <= room:
        return text + " " * (room - width(text))
    out, used = "", 0
    for piece in re.split(r"(\x1b\[[0-9;]*m)", text):
        if ANSI.fullmatch(piece):
            out += piece
        else:
            out += piece[:room - used]
            used += len(piece[:room - used])
    return out


def spread(left: str, right: str, room: int) -> str:
    return left + " " * max(1, room - width(left) - width(right)) + right


def bar(share: float, room: int) -> str:
    filled = round(share * room)
    return "█" * filled + "░" * (room - filled)


def chart(path: list, room: int) -> str:
    """Satu baris grafik selisih TWAP ke target: hijau di atas, merah di bawah."""
    if len(path) < 2:
        return dim("grafik muncul setelah 10 detik")
    room = min(room, len(path))
    path = [path[round(i * (len(path) - 1) / (room - 1))] for i in range(room)]
    low, high = min(path), max(path)
    scale = (len(BLOCKS) - 1) / (high - low) if high > low else 0
    return "".join((green if v >= 0 else red)(BLOCKS[round((v - low) * scale)]) for v in path)


def card(view, room: int) -> list[str]:
    """Bagian terpenting: order yang harus dipasang sekarang, atau alasan belum ada."""
    lines, signal = [], view.signal
    if signal:
        tint = yellow if signal.state == VOID else dim if view.late and signal.state != FILLED else TINT[signal.order.side]
        lines = [bold(tint(line)) for line in textwrap.wrap(signal.line(), room)]
        lines += textwrap.wrap(signal.hint(view.late), room)
    elif view.waiting:
        lines = [dim(line) for line in textwrap.wrap(view.waiting, room)]
    if view.message and view.message != view.waiting:
        lines += [(green if view.good else yellow)(line) for line in textwrap.wrap(view.message, room)[:2]]
    return lines


def render(view, journal, columns: int, rows: int) -> list[str]:
    """Susun layar. Bila layar pendek (layar terbagi), bagian bawah dibuang dulu."""
    total = max(30, min(columns, WIDTH))
    room = total - 4
    e = view.estimate

    clock = f"{view.left // 60:02d}:{view.left % 60:02d}"
    tint = red if view.left < 30 else yellow
    done = 1 - view.left / model.ROUND
    head = [
        spread(orange("₿ BTC 5 MENIT"), dim(view.clock), room),
        spread(f"Ronde {view.span}", "sisa " + tint(clock), room),
        tint("━" * round(done * room)) + dim("─" * (room - round(done * room))),
    ]

    if view.problem:
        main = [yellow(line) for line in textwrap.wrap(view.problem, room)[:3]]
        reference = []
    else:
        gap = e.twap - e.target
        size = room - 25
        main = [f"{gap_text(gap)} ({gap / e.target:+.3%}) dari target",
                dim(spread(f"{'':5}peluang", "beli maks", room))]
        for side, p in ((UP, e.p_up), (DOWN, 1 - e.p_up)):
            limit = view.limits[side]
            price = bold(cents(limit)) if limit else dim("jangan")
            main.append(spread(TINT[side](f"{side:<5}{p:>6.1%} {bar(p, size)}"), price, room))
        reference = [chart(view.path, room),
                     f"{dim('harga detik ini')} {gap_text(e.price - e.target)} {dim('dari target')}"]

    count, right, expected = journal.accuracy()
    past = "".join(TINT[r]("▲" if r == UP else "▼") for r in view.results) or dim("belum ada")
    record = [spread("Ronde lalu " + past, "", room),
              f"Tepat {right:.0%}, harapan {expected:.0%} ({count} ronde)" if count else dim("Ketepatan: belum ada data"),
              spread(f"Saldo ${journal.balance:,.2f} " + (green if journal.profit >= 0 else red)(money(journal.profit)),
                     f"M{journal.wins} K{len(journal.trades) - journal.wins}", room)]
    if journal.position and not (view.signal and view.signal.state == FILLED):
        held = journal.position
        record.append(TINT[held["sisi"]](f"Pegang {held['sisi']} {held['share']} share @{cents(held['harga'])}"))

    # Urutan tampil tetap; yang prioritasnya rendah hilang dulu bila layar pendek.
    sections = [(0, head), (0, card(view, room)), (0, main), (2, reference), (1, record)]
    for drop in (2, 1):
        if sum(len(lines) + 1 for _, lines in sections if lines) + 2 > rows:
            sections = [s for s in sections if s[0] != drop]
    out = [dim("╭" + "─" * (total - 2) + "╮")]
    for index, lines in enumerate(lines for _, lines in sections if lines):
        if index:
            out.append(dim("├" + "─" * (total - 2) + "┤"))
        out += [dim("│ ") + clip(line, room) + dim(" │") for line in lines]
    out.append(dim("╰" + "─" * (total - 2) + "╯"))
    toggle = "lanjut" if view.paused else "jeda"
    out.append(dim(clip(f" b terisi · j {toggle} · q keluar · {view.source}", total)))
    return out[:rows]
