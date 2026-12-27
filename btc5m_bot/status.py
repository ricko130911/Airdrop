"""Perintah `status` (btc5m-live di VPS): ringkasan LIVE uang asli dari dashboard yang sedang berjalan.

Membaca /api/state dashboard lokal (password dari /etc/btc5m-bot.env), tanpa menyentuh API Binance
dan tanpa pernah menampilkan API key, secret atau password.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request

from .ledger import fmt_uptime
from .rounds import tf_of
from .routine import learn_text, odds, score

MODE_TXT = {"nyata": "💰 ASLI", "simulasi": "🧪 SIM", "off": "⏹ OFF"}


class StatusError(Exception):
    pass


def fetch_state(url: str, password: str, timeout: float = 8.0) -> dict:
    """Ambil /api/state dari dashboard (tanpa proxy: dashboard ada di mesin yang sama)."""
    req = urllib.request.Request(url.rstrip("/") + "/api/state")
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise StatusError("password dashboard ditolak (cek BOT_DASHBOARD_PASSWORD di file env)") from None
        raise StatusError(f"dashboard menjawab error {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StatusError(f"dashboard tidak terjangkau di {url} ({exc.__class__.__name__}); "
                          "cek: systemctl status btc5m-bot") from None


def _money(v: float | None, sign: bool = False) -> str:
    if v is None:
        return "–"
    s = f"${abs(v):,.2f}"
    if v < 0:
        return "−" + s
    return ("+" + s) if sign and v > 0 else s


def _clock(ts: float, offset_min: int | None, fmt: str = "%H:%M:%S") -> str:
    return time.strftime(fmt, time.gmtime(ts + (offset_min or 0) * 60))


MISS_TXT = {"dikirim": "order dikirim", "kecil": "tembakan kecil dikirim", "likuiditas": "likuiditas kurang",
            "harga": "harga di atas batas", "untung": "untung < minimal",
            "ukuran": "taruhan < minimal", "batas": "batas waktu selesai", "error": "error API",
            "uji": "taruhan uji (simulasi)", "belajar": "ditahan hasil belajar",
            "turun": "peluang turun sebelum order dikirim", "lain": "lainnya"}


def _routine_lines(edge: dict, assets: list[dict]) -> list[str]:
    """Mode Rutin: aturannya dan hasil 24 jam terakhir tiap market."""
    lines = [f"🔁 Mode Rutin: beli {_money(edge['routine_stake'])} {edge['rule_text']}"]
    learn, none = [], []
    for a in assets:
        r = a.get("routine")
        if not r:
            continue
        if r["live"] and r["learn"]:             # None: aturannya tidak memakai peluang gabungan
            learn.append(r["learn"])
        t = r["real"] if r["live"] and not r.get("halt") else r["sim"]
        if not t["bought"] and not r["failed"]:
            none.append(str(a.get("label")))
            continue
        lines.append(f"  {a.get('label')} {'🧪' if t is r['sim'] else '💰'} 24 jam: {t['bought']} beli"
                     + (f" · {score(t)}{f' ({odds(t)})' if odds(t) else ''} {_money(t['pnl'], True)} · "
                        f"menang {t['rate']:.0%}, impas {t['price']:.0%}" if t["price"] else "")
                     + (f" · order gagal {r['failed']}" if r["failed"] else ""))
        for k in r.get("kinds") or []:           # tiap cara beli punya hasil & rem sendiri
            part = k["real"] if t is r["real"] else k["sim"]
            if part["bought"]:
                lines.append(f"    {k['name']}: {part['bought']} beli · {score(part)} {_money(part['pnl'], True)}"
                             + (" · ⏸ istirahat" if k["name"] in (r.get("resting") or []) else ""))
    if none:
        lines.append(f"  belum membeli dalam 24 jam: {', '.join(none)}")
    return lines + [f"  🧠 Belajar {state['market']}: {' · '.join(learn_text(state))}" for state in learn]


def format_status(data: dict, now: float | None = None) -> str:
    now = now if now is not None else time.time()
    zone = data.get("zone_offset_minutes")
    zone_txt = f" (UTC{'+' if (zone or 0) >= 0 else '−'}{abs(zone or 0) / 60:g})" if zone is not None else ""
    lines = [f"STATUS LIVE bot · {_clock(now, zone)}{zone_txt}"]
    from .ready import from_state

    block = from_state(data)
    lines.append("✅ Siap membeli pakai uang asli" if block is None
                 else f"❌ TIDAK membeli pakai uang asli: {block['why']} → {block['fix']}")

    auto = data.get("auto") or {}
    if auto:
        lines.append(f"Auto-tembak: {'ON' if auto.get('enabled') else 'OFF'} · mode {auto.get('mode')} · "
                     f"wallet {auto.get('wallet') or '–'}"
                     + ("" if auto.get("ready") else " · API belum siap"))
        if auto.get("last_error"):
            lines.append(f"  error terakhir: {auto['last_error']}")
    else:
        lines.append("Auto-tembak: tidak aktif (API key / BOT_AUTO_MODE belum diisi)")

    acc = data.get("account") or {}
    st = acc.get("settings") or {}
    edge = (data.get("edge") or {}).get("settings") or {}
    limit = st.get("batas_rugi_harian")
    free = bool(edge.get("min_free")) and acc.get("loss_room_big") is not None
    room = acc.get("loss_room_big") if free else acc.get("loss_room_today")
    routine = bool(edge.get("routine_mode"))
    lines.append("Pengaturan: taruhan "
                 + (f"{_money(min(edge['routine_stake'], st.get('taruhan_maks') or edge['routine_stake']))} tetap"
                    if routine else f"{_money(st.get('taruhan_min'))}–{_money(st.get('taruhan_maks'))}") + " · "
                 + (f"untung minimal {_money(st.get('untung_min'))} · " if st.get("untung_min") and not routine else "")
                 + (f"batas rugi harian {_money(limit)} (sisa {_money(room)}"
                    + (" untuk taruhan besar)" if free else ")") if limit else "tanpa batas rugi harian")
                 + (f" · maks {edge['max_bets_per_round']} taruhan{' besar' if free else ''} per waktu selesai"
                    if edge.get("max_bets_per_round") and not routine else ""))
    if routine:
        lines += _routine_lines(edge, data.get("assets") or [])
    elif free:
        cap = edge.get("min_open_max") or 0
        lines.append("💸 Taruhan $2 bebas: taruhan minimal boleh di semua market yang ada peluang "
                     "(tanpa jatah per waktu selesai)"
                     + (f", maks {cap} terbuka bersamaan" if cap else "")
                     + (f"; berhenti bila rugi hari ini {_money(limit)}" if limit else "")
                     + (f" · terbuka sekarang {acc['open_min_count']} ({_money(acc.get('open_min_amount'))})"
                        if acc.get("open_min_count") else ""))
    if routine:
        pass
    elif edge.get("certain_mode"):
        stake = edge.get("certain_stake") or st.get("taruhan_maks")
        gap = float(edge.get("certain_edge") or 0.0)
        prob = f"{float(edge.get('certain_prob') or 0.99) * 100:.1f}".rstrip("0").rstrip(".")
        lines.append(f"🎯 Mode pasti: hanya taruhan tetap {_money(stake)} saat arah hampir pasti (uji stres ≥ {prob}%"
                     + (f", selisih ≥ {gap * 100:g} poin" if gap > 0 else "")
                     + f"), untung bila menang ≥ {_money(edge.get('certain_min_profit'))} · tanpa taruhan $2")
        seen = [(a.get("label") or a.get("asset", "?"), a["certain"]) for a in (data.get("assets") or [])
                if a.get("certain")]
        if seen:
            lines.append("  Momen pasti sejak bot menyala:")
            for name, c in seen:
                price = (f"app termurah median {c['median'] * 100:.1f}¢, min {c['min'] * 100:.1f}¢"
                         if c.get("median") is not None else "tidak ada penjual")
                lines.append(f"  {name}: {c['rounds']} ronde, lolos harga {c['ok']}, dibeli {c['bought']} · {price}"
                             + (f" · {c['no_seller']} ronde tanpa penjual"
                                if c.get("no_seller") and c.get("median") is not None else ""))
    elif edge.get("big_only"):
        done = [a.get("trial") or {} for a in (data.get("assets") or [])]
        wins = sum(t.get("wins", 0) for t in done)
        losses = sum(t.get("losses", 0) for t in done)
        pnl = sum(t.get("pnl", 0.0) for t in done)
        pending = sum(t.get("open", 0) for t in done)
        lines.append("💎 Uang asli hanya taruhan besar: market yang dibatasi rekor/rapor/masa uji & tembakan kecil "
                     "-> taruhan uji di simulasi sampai terbukti"
                     + (f" · uji {wins}/{losses} {_money(pnl, True)}" if wins or losses else "")
                     + (f" ({pending} terbuka)" if pending else ""))
    if data.get("learning"):
        from .learning import brief

        lines.append(brief(data["learning"]))
    if edge.get("hedge_enabled") and not routine:
        lines.append(f"🔄 Balik arah: aktif · harga berbalik & model yakin sisi lawan (uji stres ≥ "
                     f"{float(edge.get('hedge_min_stress') or 0.9):.0%}) & harganya di app masih murah -> beli "
                     f"sisi lawan, maks {float(edge.get('hedge_max_ratio') or 1.0):g}× posisi terbuka")
    if edge.get("official_guard"):
        lines.append("🛡 Jaga data resmi: ronde kripto yang target resminya beda > 0,05% dari harga Binance saat "
                     "mulai tidak ditembak (data resmi macet -> risiko diselesaikan Seri)")
    official = data.get("official") or {}
    counts = acc.get("official") or {}
    if official.get("active") or counts.get("corrected"):
        lines.append(f"⚖️ Hasil resmi Binance: {counts.get('checked', 0)} taruhan dicocokkan · "
                     f"{counts.get('corrected', 0)} dikoreksi (mis. Seri)"
                     + (f" · {counts['pending']} menunggu" if counts.get("pending") else "")
                     + ("" if official.get("active") else " · pengecekan tidak aktif")
                     + (f" · error: {official['last_error']}" if official.get("last_error") else ""))
    eff = acc.get("effective") or {}
    if st.get("ikut_saldo") and eff.get("faktor") is not None:
        lines.append(f"📈 Taruhan ikut saldo ×{eff['faktor']:.2f} (dasar {_money(st['ikut_saldo'])}): "
                     f"taruhan maks sekarang {_money(eff.get('taruhan_maks'))}"
                     + (f", batas rugi harian {_money(eff.get('batas_rugi_harian'))}"
                        if eff.get("batas_rugi_harian") else ""))
    if acc.get("live_since"):
        lines.append(f"⏱ Uang asli berjalan: {fmt_uptime(now - acc['live_since'])} "
                     f"(sejak {_clock(acc['live_since'], zone, '%d-%m-%Y %H:%M')})")
    else:
        lines.append("⏱ Uang asli berjalan: belum ada taruhan uang asli")
    if acc.get("stop_today"):
        lines.append("⛔ Batas rugi harian tercapai: bot berhenti membeli sampai besok.")
    target = st.get("target_harian") or 0
    if target:
        today = acc.get("pnl_today") or 0.0
        if acc.get("target_hit"):
            lines.append(f"🎯 Target harian {_money(target)} tercapai ({_money(today, True)}): "
                         + ("bot tetap jalan." if acc.get("target_stop") is False
                            else "bot berhenti membeli sampai besok."))
        else:
            lines.append(f"🎯 Target harian {_money(target)}: hari ini {_money(today, True)}, "
                         f"kurang {_money(target - today)}")

    assets = data.get("assets") or [{"asset": data.get("asset", "BTC"), "price": data.get("price"),
                                     "strike": data.get("strike"), "p_up": data.get("p_up"),
                                     "mode": (data.get("edge") or {}).get("mode"), "edge_reason": None}]
    left = (data.get("round") or {}).get("left")
    # Saham/komoditas yang masih simulasi diringkas di bawah (bisa belasan market).
    quiet = [a for a in assets if a.get("relative") and a.get("mode") != "nyata"]
    lines += ["", "Ronde berjalan" + (f": sisa {left:.0f} dtk" if left is not None else ""),
              f"{'Market':<11} {'Sisa':>5} {'Mode':<9} {'Harga':>12} {'Target':>12}  {'Unggul':<12} "
              "Edge scan sekarang"]
    for a in assets:
        if a in quiet:
            continue
        p = a.get("p_up")
        lead = "–" if p is None else (f"▲ NAIK {p:.0%}" if p >= 0.5 else f"▼ TURUN {1 - p:.0%}")
        rest = a.get("left")
        rest_txt = "–" if rest is None else (f"{rest:.0f}d" if rest < 120 else f"{rest / 60:.0f}m")
        lines.append(f"{a.get('label') or a.get('asset', '?'):<11} {rest_txt:>5} "
                     f"{MODE_TXT.get(a.get('mode'), str(a.get('mode'))):<9} "
                     f"{_money(a.get('price')):>12} {_money(a.get('strike')):>12}  {lead:<12} "
                     f"{a.get('edge_reason') or '–'}"
                     + (f" ({a['note']})" if a.get("note") else ""))
    if quiet:
        lines.append(f"+ {len(quiet)} market saham/komoditas mode simulasi (tanpa uang asli):")
        for a in quiet:
            sim, track = a.get("sim") or {}, a.get("tracking") or {}
            res = (f"{sim.get('wins', 0)}/{sim.get('losses', 0)} {_money(sim.get('pnl', 0.0), True)}"
                   if sim.get("wins") or sim.get("losses") else "belum ada taruhan")
            cocok = (f" · arah token cocok {track.get('agree', 0)}/{track.get('clear', 0)} ronde"
                     if track.get("clear") else "")
            lines.append(f"  {a.get('label') or a.get('asset', '?'):<11} simulasi {res}{cocok} · "
                         f"{a.get('edge_reason') or '–'}")

    seen = [(a.get("label") or a.get("asset", "?"), a.get("misses") or {}) for a in assets if a.get("misses")]
    if seen:
        lines += ["", "Peluang lolos model sejak bot mulai (jumlah ronde per hasil):"]
        for name, misses in seen:
            parts = ", ".join(f"{MISS_TXT.get(k, k)} {v}" for k, v in sorted(misses.items(), key=lambda x: -x[1]))
            lines.append(f"  {name:<11} {parts}")

    lines += ["", f"UANG ASLI: saldo {_money(acc.get('balance'))} · hari ini {_money(acc.get('pnl_today'), True)} · "
                  f"total {_money(acc.get('pnl_total'), True)} · {acc.get('wins', 0)} menang / "
                  f"{acc.get('losses', 0)} kalah"
                  + (f" (termasuk {acc['draws']} seri)" if acc.get("draws") else "")
                  + (f" · terbuka {_money(acc.get('open_amount'))}" if acc.get("open_amount") else "")]
    # Per market (aset + durasi) bila tersedia; data lama: per aset.
    groups = acc.get("by_market") or acc.get("by_asset") or {}
    shown = [a.get("key") if acc.get("by_market") else a.get("asset") for a in assets]
    shown = [k for k in dict.fromkeys(shown) if k]
    for name in shown + sorted(set(groups) - set(shown)):
        s = groups.get(name) or {}
        if not s and any((a.get("key") or a.get("asset")) == name for a in quiet):
            continue
        lines.append(f"  {name.replace('-', ' '):<11} {s.get('bets', 0):>3} taruhan  {s.get('wins', 0)}/{s.get('losses', 0)}  "
                     f"hari ini {_money(s.get('pnl_today', 0.0), True):>8}  total {_money(s.get('pnl_total', 0.0), True)}"
                     + (f"  (terbuka {_money(s.get('open_amount'))})" if s.get("open_amount") else ""))

    days = acc.get("by_day") or []
    if any(d.get("bets") for d in days):
        lines += ["", "Per hari (uang asli, 7 hari terakhir):"]
        for d in days:
            hit = " 🎯" if target and d.get("pnl", 0.0) >= target else ""
            staked = d.get("staked") or 0.0
            roi = f"  ROI {d.get('pnl', 0.0) / staked:+.1%}" if staked else ""
            lines.append(f"  {_clock(d.get('day_start', 0), zone, '%d-%m')}  {d.get('bets', 0):>3} taruhan  "
                         f"{d.get('wins', 0)}/{d.get('losses', 0)}  {_money(d.get('pnl', 0.0), True):>9}{roi}{hit}")

    orders = data.get("orders") or {}
    if orders.get("total"):
        rate = orders.get("fail_rate")
        lines.append(f"Order live (sejak dicatat): {orders['total']} dikirim · {orders.get('filled', 0)} terisi · "
                     f"{orders.get('failed', 0)} gagal" + (f" ({rate:.0%})" if rate is not None else "")
                     + (f" · {orders['unclear']} belum jelas" if orders.get("unclear") else ""))
        bad = {m: c for m, c in (orders.get("by_market") or {}).items() if c.get("failed")}
        if bad:
            lines.append("  gagal per market: " + ", ".join(f"{m} {c['failed']}/{c['total']}"
                                                             for m, c in sorted(bad.items())))
        last = next((r for r in orders.get("recent_failed") or [] if r.get("detail")), None)
        if last:
            lines.append(f"  gagal terakhir ({last.get('market')}): {last.get('detail')}")
    sales = orders.get("sales") or {}
    if sales.get("total"):
        lines.append(f"Order jual (sejak dicatat): {sales['total']} dikirim · {sales['filled']} terjual"
                     + (f" · {sales['failed']} tidak terisi" if sales.get("failed") else ""))

    recent = [b for b in (acc.get("recent") or [])][:10]
    lines += ["", "Taruhan live terakhir:" if recent else "Belum ada taruhan live."]
    for b in recent:
        status = b.get("status")
        mark = {"MENANG": "✓ MENANG", "KALAH": "✗ KALAH", "SERI": "½ SERI", "DIJUAL": "$ DIJUAL"}.get(
            status, "⏳ terbuka")
        if str(b.get("resmi") or "").startswith("!"):
            mark += "*"                  # dikoreksi ke hasil resmi Binance
        side = b.get("sisi", "")
        market = f"{b.get('aset', 'BTC')} {tf_of(int(b.get('durasi') or 300))}"
        lines.append(f"  #{b.get('id'):<3} {market:<11} "
                     f"{_clock(b.get('ronde_mulai_epoch', 0), zone, '%d-%m %H:%M')}  "
                     f"{'▲' if side == 'NAIK' else '▼'} {side:<5} {_money(b.get('jumlah')):>7} → "
                     f"{_money(b.get('hasil_jual' if status == 'DIJUAL' else 'untuk_dimenangkan')):<8} {mark:<10} "
                     + (_money(b.get("pnl"), True) if b.get("pnl") is not None else ""))
    return "\n".join(lines)
