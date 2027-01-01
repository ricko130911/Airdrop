"""Dasbor terminal: tabel semua pasar, muat di layar HP (44 kolom)."""
import datetime as dt
import math
import re
import shutil
import sys
import textwrap
import time
import unicodedata
from zoneinfo import ZoneInfo

from . import strategy as st
from .engine import day_start
from .kalshi import coin_of
from .store import Store

W = 44
C = {"r": "38;5;203", "g": "38;5;48", "y": "38;5;220", "c": "38;5;45",
     "m": "38;5;177", "w": "1;97", "d": "38;5;244", "o": "38;5;214",
     "line": "38;5;238"}
COLOR = {"BTC": "38;5;214", "ETH": "38;5;105", "SOL": "38;5;141",
         "XRP": "38;5;117", "DOGE": "38;5;179", "BNB": "38;5;220",
         "HYPE": "38;5;86", "ZEC": "38;5;221", "NEAR": "38;5;48",
         "GOLD": "38;5;220", "SILVER": "38;5;252"}
NAMES = {"GOLD": "EMAS", "SILVER": "PERAK", "PLATINUM": "PLATI",
         "PALLADIUM": "PALLA", "NATGAS": "GAS", "COPPER": "TMBGA",
         "COFFEE": "KOPI", "INX": "SP500", "NDQ": "NDX", "DJIA": "DOW"}
ANSI = re.compile(r"\033\[[0-9;]*m")
use_color = True


def paint(k, s):
    return f"\033[{C.get(k, k)}m{s}\033[0m" if use_color else s


def width(s):
    return sum(2 if unicodedata.east_asian_width(c) == "W" else 1
               for c in ANSI.sub("", s))


def pad(s, n, right=False):
    gap = " " * max(0, n - width(s))
    return gap + s if right else s + gap


def usd(v):
    digits = 2 if abs(v) < 1000 else 0
    return paint("g" if v >= 0 else "r",
                 f"{'+' if v >= 0 else '-'}${abs(v):,.{digits}f}")


def price(v, digits):
    return "—" if v is None else f"{v:,.{digits}f}"


def cents(v):
    if v is None:
        return "—"
    c = v * 100
    return f"{c:.0f}¢" if abs(c - round(c)) < 1e-6 else f"{c:.1f}¢"


def rule(left="├", mid="─", right="┤", title="", w=W):
    t = f" {title} " if title else ""
    return (paint("line", left + mid) + paint("c", t)
            + paint("line", mid * (w - 3 - len(t)) + right))


def box(s, w=W):
    return paint("line", "│") + pad(s, w - 2) + paint("line", "│")


def label(coin):
    if coin.startswith("USD") and len(coin) == 6:
        return coin[3:]
    if coin.endswith("USD"):
        return coin[:3]
    return NAMES.get(coin, coin.replace("RATE", ""))[:5]


def tint(coin):
    """Warna koin; BTC 5 menit memakai warna BTC."""
    return COLOR.get(coin.removesuffix("5m"), "1;97")


def clock(left):
    return f"{int(left // 60):02d}:{int(left % 60):02d}"


def table(rows, wide):
    """Satu baris per pasar. Kolom tambahan muncul kalau layar lebar."""
    head = f" {'ASET':<5}{'TARGET':>10}{'TWAP60s':>10}{'UP':>6}{'DOWN':>6}"
    head += f"{'BOT':>4}"
    if wide:
        head += f"{'HARGA':>12}{'SELISIH':>9}{'PASAR':>7}{'MODEL':>7}{'EDGE':>6}"
    out = [paint("d", head)]
    for r in rows:
        k, tw = r["strike"], r["twap"]
        up = None if not k or tw is None else tw >= k
        tone = "d" if up is None else "g" if up else "r"
        mark = " " if up is None else "▲" if up else "▼"
        p = r.get("bot")
        line = (paint(tone, mark)
                + pad(paint(tint(r["coin"]), label(r["coin"])), 5)
                + pad(paint("w", price(k, r["digits"])), 10, True)
                + pad(paint(tone, price(tw, r["digits"])), 10, True)
                + pad(paint("g", cents(r["up"])), 6, True)
                + pad(paint("r", cents(r["down"])), 6, True)
                + pad(paint("o" if r["traded"] else "m",
                            "—" if p is None else f"{p * 100:.0f}"), 4, True))
        if wide:
            diff = "—" if up is None else f"{(tw / k - 1) * 1e4:+.1f}bp"
            mk, md = r.get("market"), r.get("model")
            edge = "—"
            if p is not None and r["up"] and r["down"]:
                edge = f"{max(p - r['up'], 1 - p - r['down']) * 100:+.1f}"
            line += (f"{price(r['spot'], r['digits']):>12}"
                     + pad(paint(tone, diff), 9, True)
                     + f"{'—' if mk is None else f'{mk:.0%}':>7}"
                     + f"{'—' if md is None else f'{md:.0%}':>7}{edge:>6}")
        out.append(line)
    return out


def trial(t):
    """Keadaan uji uang asli, beberapa baris."""
    if not t:
        return [paint("d", " menyiapkan…")]
    going, grow = t["state"] == "aktif", t.get("grow")
    out = [" " + paint("g" if going else "y", t["why"])]
    if t.get("bet") or grow:
        bet = f"{t['bet']:.2f}".removesuffix(".00")
        out.append(paint("d", f" mode yakin {100 * t['sure']:g}%+: "
                              f"${bet}, {t['late'] // 60} mnt akhir"))
    if grow:
        out.append(paint("d", f" modal tumbuh: {100 * grow:g}% dari sisa "
                              "batas rugi"))
    side = [(x, name, short) for x, name, short in (
        (t.get("mid"), "mode tengah", "tengah"),
        (t.get("five"), "pasar 5 menit", "5 menit")) if x]
    alone = len(side) == 1 and not t["main"]
    for x, name, short in side:
        bet = f"{x['bet']:.2f}".removesuffix(".00")
        out.append(paint("d", f" {'hanya ' * alone}{name}: ${bet} per pembelian"))
        if x["state"] != t["state"]:
            tone = "g" if x["state"] == "aktif" else "y"
            out.append(paint(tone, f" {short} {x['why']}"))
        if not alone or t["n"] > x["n"]:  # hitungan di bawah: semua pasar
            out.append(paint("d", f" {short} {x['n']} selesai, {x['win']} "
                                  "menang ") + usd(x["total"])
                       if x["n"] else
                       paint("d", f" {short}: belum ada yang selesai"))
    out.append(paint("d", f" sisa batas rugi ${max(0, t['left']):.2f} "
                          + (f"(awal ${t['usd']:.2f})" if grow else
                             f"dari ${t['usd']:.2f}")))
    if t["sent"]:
        out.append(paint("d", f" order terkirim {t['sent']}, "
                              f"terisi {t['filled']}"))
    if t["checked"]:
        out.append(" " + paint(
            "d" if t["same"] == t["checked"] else "r",
            f"cocok dengan catatan Kalshi: {t['same']}/{t['checked']}"))
    if t["refused"]:
        out += refusal(t["refused"])
    return out


def refusal(why):
    """Alasan Kalshi menolak order terakhir."""
    return [" " + paint("r", x) for x in
            textwrap.wrap(f"ditolak: {why}", W - 4)[:4]]


def martingale(g, live=None, today=None):
    """Martingale dengan uang mainan atau uang asli, beberapa baris.

    live: PnL ronde yang berjalan. today: hasil uang asli hari ini.
    """
    o, real, cash = g["open"], g.get("real"), f"${g['balance']:,.2f}"
    if real:
        out = [f" {paint('w', 'HASIL')} {usd(g['balance'] - g['start'])} "
               + paint("d", f"· batas rugi ${g['start']:,.0f}")]
        if today is not None:
            out.append(f" hari ini {usd(today)}")
        if real["state"] != "aktif":
            out.append(" " + paint("y", real["why"]))
    else:
        out = [f" {paint('w', 'SALDO ' + cash)} {paint('d', 'dari')} "
               f"${g['start']:,.0f}"]
    how = g["rule"]
    if not o:
        enough = g["next"][0][4]
        if not real or real["state"] not in ("untung", "habis", "salah"):
            out.append(f" beli arah kuat {cents(how['low'])}–"
                       f"{cents(how['top'])}, mulai ${how['least']:.2f}"
                       if enough else " sisa kurang: mulai lagi dari awal"
                       if g["start"] >= how["least"] else
                       f" saldo terlalu kecil: perlu ${how['least']:.2f}")
    else:
        have = o["have"]
        if live is not None:
            out.append(f" {paint('w', 'PNL LIVE')} {usd(live)} "
                       + paint("d", "di harga sekarang"))
        out += [f" {paint('w', 'POSISI')} {sum(have.values()):g} kontrak · "
                f"modal ${o['cost']:,.2f}",
                f" {paint('g', 'UP')}   {have['yes']:g} kontrak: "
                f"{usd(o['up'])} kalau benar",
                f" {paint('r', 'DOWN')} {have['no']:g} kontrak: "
                f"{usd(o['down'])} kalau benar"]
        for side, n, _, then, _ in g["next"]:
            buy, own = ("UP", "DOWN") if side == "yes" else ("DOWN", "UP")
            out.append(f" flip: {n} {buy} kalau {own} ≤{cents(how['flip'])} "
                       f"({usd(then)})")
    rate = f"{g['win'] / g['n']:.0%}" if g["n"] else "—"
    out.append(paint("d", f" {g['n']} ronde · untung {rate}"
                          + ("" if real else f" · habis {g['empty']}×")))
    if real and real["sent"]:
        out.append(paint("d", f" order terkirim {real['sent']}, "
                              f"terisi {real['filled']}"))
    if real and real["checked"]:
        out.append(" " + paint(
            "d" if real["same"] == real["checked"] else "r",
            f"cocok dengan catatan Kalshi: {real['same']}/{real['checked']}"))
    if real and real["refused"]:
        out += refusal(real["refused"])
    return out


def render(cfg, db, now=None, cols=W):
    now = now or time.time()
    wide = cols >= 87
    w = 87 if wide else W
    v = db.get("view") or {}
    alive = now - v.get("ts", 0) < 30
    zone = ZoneInfo(cfg.tz)
    hour = dt.datetime.fromtimestamp(now, zone).strftime("%H:%M:%S")
    out = [paint("line", "╭" + "─" * (w - 2) + "╮")]
    state = paint("g", "● AKTIF") if alive else paint("r", "● MATI ")
    out.append(box(pad(paint("o", " ⚡KBOT ") + paint("w", "KALSHI 15/5 MENIT"),
                       w - 18) + state + paint("d", f" {hour}"), w))
    left = 900 - now % 900
    n = w - 10
    done = round((900 - left) / 900 * n)
    tone = "g" if left > 300 else "y" if left > 60 else "r"
    out.append(box(" " + paint("w", clock(left)) + " " + paint(tone, "━" * done)
                   + paint("line", "━" * (n - done)), w))
    rows = v.get("rows", []) if alive else []
    five = [r for r in rows if r.get("mins") == 5]
    main = [r for r in rows if r not in five
            and not r["coin"].startswith("CRYPTO")]
    race = [r for r in rows if r["coin"].startswith("CRYPTO")]
    crypto = sorted((r for r in main if r["avg60"]),
                    key=lambda r: (list(COLOR).index(r["coin"])
                                   if r["coin"] in COLOR else 99, r["coin"]))
    other = sorted((r for r in main if not r["avg60"]), key=lambda r: r["coin"])
    if not rows:
        out += [rule(w=w), box(" Menunggu data..." if alive else
                               " Bot tidak berjalan. Ketik: kbot mulai", w)]
    for title, part in ((f"5 MENIT · SISA {clock(300 - now % 300)}", five),
                        (f"KRIPTO 15 MENIT ({len(crypto)})", crypto),
                        (f"KOMODITAS·INDEKS·FOREX ({len(other)})", other)):
        if part:
            out.append(rule(title=title, w=w))
            out += [box(x, w) for x in table(part, wide)]
    if race:
        out.append(rule(title="LOMBA KOIN 15 MENIT", w=w))
        cells = [f" {r['name'][:5]:<5}" + pad(paint("g", cents(r["up"])), 6, True)
                 + " " + pad(paint("r", cents(r["down"])), 6, True) + "  "
                 for r in sorted(race, key=lambda r: -(r["up"] or 0))]
        per = max(1, (w - 2) // 21)
        for i in range(0, len(cells), per):
            out.append(box("".join(cells[i:i + per]), w))
    out.append(rule(title="HASIL", w=w))
    mine = v.get("wallet")
    if mine and now - mine["at"] < 120:
        out.append(box(paint("w", f" SALDO ASLI ${mine['total']:,.2f}"), w))
        if mine["here"] is not None:
            out.append(box(paint("d", " di bursa kripto, dipakai bot: "
                                      f"${mine['here']:,.2f}"), w))
    sim = (db.get("sim") or {}).get("since", 0)
    day = day_start(now, cfg.tz)
    test = cfg.mode == "live" and cfg.trial_usd > 0
    # Martingale punya bagian sendiri di bawah. Hasil uang mainan tidak
    # ditampilkan selama ada uang asli yang menyala.
    modes = (("live",) if cfg.full or test else () if cfg.real else
             ("live", "paper") if db.earned()[0] else ("paper",))
    for mode in modes:
        since = sim if mode == "paper" else cfg.trial_from if test else 0

        def result(since):
            if mode == "live" and not test:  # martingalenya ikut dihitung
                return db.earned(since)
            return *db.tally(mode, since), db.total(mode, since)
        cnt, win, total = result(since)
        name = (f"SALDO SIMULASI ${cfg.paper_balance + total:,.2f}"
                if mode == "paper" else "UJI UANG ASLI" if test else
                "UANG ASLI")
        out.append(box(f" {paint('w', name)}", w))
        if mode == "live" and test and alive:
            out += [box(x, w) for x in trial(v.get("trial") or {})]
        today = result(max(since, day))[2]
        out.append(box(f" hari ini {usd(today)} · total {usd(total)}", w))
        rate = f"{win / cnt:.0%}" if cnt else "—"
        out.append(box(paint("d", f" {cnt} transaksi selesai · menang {rate}"), w))
        cnt, win = db.tally(mode, since, "tengah")
        if mode == "paper" and cnt:
            out.append(box(paint("d", f" mode tengah: {win} dari {cnt} benar ")
                           + usd(db.total(mode, since, "tengah")), w))
    last = db.latest(4, math.inf if cfg.real else sim, cfg.alone)
    if not modes and not last:
        out.append(box(paint("d", " belum ada transaksi dengan uang asli"), w))
    for r in last:
        when = dt.datetime.fromtimestamp(r["ts"], zone).strftime("%H:%M")
        coin = label(coin_of(r["ticker"].split("-")[0]))
        res = usd(r["pnl"]) if r["pnl"] is not None else paint("y", "berjalan")
        if r["up"] is None:
            side = (paint("g", "UP  ") if r["side"] == "yes" else
                    paint("r", "DOWN"))
            what = (f"{side} {r['count']:.4g}×{cents(r['price'])}"
                    + paint("o", " ASLI") * (r["mode"] == "live"))
        elif cfg.real:  # satu ronde martingale uang asli
            what = " ".join(
                paint(k, f"{name} {n:.4g}") for k, name, n in
                (("g", "UP", r["up"]), ("r", "DOWN", r["down"])) if n)
        else:  # di antara transaksi simulasi
            what = "martingale " + paint("o", "ASLI")
        out.append(box(f" {paint('d', when)} {coin:<5} {what} {res}", w))
    game = v.get("martingale") if alive else None
    # Sesaat sesudah kbot perbarui isinya masih dari bot versi lama.
    if game and "low" in game.get("rule", {}):
        out.append(rule(title="MARTINGALE BTC · UANG "
                        + ("ASLI" if game.get("real") else "MAINAN"), w=w))
        out += [box(x, w) for x in
                martingale(game, v.get("pnl"), db.flipped(day))]
    out.append(rule(title="OTAK BOT", w=w))
    smart = v.get("smart", {})
    diffs = db.diffs()
    t = st.strength(diffs)
    word = (paint("y", "mengumpulkan bukti") if len(diffs) < 200 else
            paint("g", "terbukti unggul") if t >= cfg.gate_t else
            paint("g", "ada tanda unggul") if t >= 2 else
            paint("r", "kalah dari pasar") if t <= -2 else
            paint("y", "setara pasar"))
    out.append(box(f" {v.get('learned', 0):,} pasar dan "
                   f"{v.get('steps', 0):,} menit dipelajari", w))
    out.append(box(f" Status: {word} {paint('d', f'(t={t:+.1f})')}", w))
    opened = [k for k, s in smart.items() if s["gate"]]
    sig = sum(s["sig"] for s in smart.values())
    out.append(box(" Uang asli penuh: " + (
        paint("g", " ".join(map(label, opened))) if opened else
        paint("y", "terkunci") + paint("d", f" ({sig} sinyal)")), w))
    lag, ws = v.get("lag"), v.get("ws") or {}
    if lag is not None:
        speed = (f"WebSocket {ws['ms'] or 0} ms" if ws.get("on") else
                 f"REST: {ws['why']}" if ws else f"data {lag:.1f} dtk lalu")
        exact = [bool(r.get("exact")) for r in rows if r["avg60"] and r["spot"]]
        if any(exact):
            speed += f" · resmi {sum(exact)}/{len(exact)}"
        out.append(box(paint("d", f" {v['series']} seri · {speed}"), w))
    out.append(paint("line", "╰" + "─" * (w - 2) + "╯"))
    return "\n".join(out)


def show(cfg, watch=False):
    global use_color
    use_color = sys.stdout.isatty()
    db = Store(f"{cfg.data_dir}/kbot.db")
    if not watch:
        print(render(cfg, db, cols=shutil.get_terminal_size((W, 24)).columns))
        return
    sys.stdout.write("\033[?1049h\033[?25l")  # layar alternatif, tanpa kursor
    try:
        while True:
            size = shutil.get_terminal_size((W, 40))
            lines = render(cfg, db, cols=size.columns).split("\n")
            # Potong agar tak menggulung; timpa di tempat supaya tak berkedip.
            lines = lines[:size.lines - 1] + [paint("d", "Ctrl+C keluar")]
            sys.stdout.write("\033[H" + "\033[K\n".join(lines) + "\033[K\033[J")
            sys.stdout.flush()
            time.sleep(0.5)
    finally:
        sys.stdout.write("\033[?25h\033[?1049l")
