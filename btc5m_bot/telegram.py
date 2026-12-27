"""Notifikasi Telegram KHUSUS order live uang asli: beli (terisi), terjual, menang/kalah, order gagal.

Mode Rutin: satu pesan tiap pembelian yang terisi dan tiap hasilnya, atau satu ringkasan per jam
(``fmt_routine``) bila BOT_RUTIN_TELEGRAM=ringkas. Order yang tidak terisi bukan pembelian: tidak dikabarkan.

Aktif otomatis bila TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID terisi (di VPS: /etc/btc5m-bot.env).
Simulasi, sinyal, dan pesan "bot aktif" tidak dikirim. Setiap pesan diberi judul (TELEGRAM_JUDUL,
bawaan "BINANCE PREDICT"); pesan menang/kalah memuat total untung sejak taruhan uang asli pertama dan
ringkasan semua koin.
"""

from __future__ import annotations

import html
import os
import queue
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

import requests

from .ledger import fmt_uptime, official_ratio

LINE = "━━━━━━━━━━━━━━━━━━"
TITLE = "BINANCE PREDICT"
TABLE_WIDTH = 32                 # lebar tabel koin (huruf monospace): muat di layar HP
RETRY_WAITS = (2, 5, 15, 30, 60)  # detik antar percobaan ulang: kabar pembelian tidak boleh hilang


def tf_label(seconds: int) -> str:
    from .rounds import tf_label as _label

    return _label(seconds)


def uptime_line(summary: dict | None) -> str:
    """'⏱ Uang asli berjalan 5 hari 3 jam 12 menit' (kosong bila belum pernah bertaruh)."""
    if not summary or summary.get("live_for") is None:
        return ""
    return f"⏱ Uang asli berjalan <b>{fmt_uptime(summary['live_for'])}</b>"


def _e(value: object) -> str:
    return html.escape(str(value), quote=False)


def progress_bar(fraction: float, width: int = 10) -> str:
    """'███░░░░░░░' (fraction 0–1)."""
    filled = int(round(min(max(fraction, 0.0), 1.0) * width))
    return "█" * filled + "░" * (width - filled)


def coin_rows(summary: dict | None) -> list[dict]:
    """Ringkasan per koin dari ``summary['by_asset']``: kripto & komoditas per aset, saham digabung.

    Urut dari total untung terbesar. Hanya aset yang pernah bertaruh atau masih punya taruhan terbuka."""
    from . import assets

    rows: dict[str, dict] = {}
    for name, a in ((summary or {}).get("by_asset") or {}).items():
        if not a.get("bets") and not a.get("open_amount"):
            continue
        key = "SAHAM" if assets.group(str(name)) == assets.STOCK else str(name).upper()
        row = rows.setdefault(key, {"name": key, "wins": 0, "losses": 0, "pnl_today": 0.0, "pnl_total": 0.0,
                                    "open_amount": 0.0, "count": 0})
        row["count"] += 1
        for field in ("wins", "losses"):
            row[field] += int(a.get(field) or 0)
        for field in ("pnl_today", "pnl_total", "open_amount"):
            row[field] = round(row[field] + float(a.get(field) or 0.0), 2)
    return sorted(rows.values(), key=lambda r: (-r["pnl_total"], r["name"]))


def coin_table(summary: dict | None) -> str:
    """Tabel monospace ringkasan semua koin (untuk <pre> Telegram)."""
    rows = coin_rows(summary)
    if not rows:
        return ""

    def line(name: str, wl: str, today: str, total: str) -> str:
        return f"{name[:6]:<6}{wl:>6}{today:>10}{total:>10}"

    out = [line("KOIN", "M/K", "HARI INI", "TOTAL"), "─" * TABLE_WIDTH]
    for r in rows:
        out.append(line(r["name"], f"{r['wins']}/{r['losses']}", f"{r['pnl_today']:+,.2f}",
                        f"{r['pnl_total']:+,.2f}"))
    wins = sum(r["wins"] for r in rows)
    losses = sum(r["losses"] for r in rows)
    out += ["─" * TABLE_WIDTH,
            line("TOTAL", f"{wins}/{losses}", f"{sum(r['pnl_today'] for r in rows):+,.2f}",
                 f"{sum(r['pnl_total'] for r in rows):+,.2f}")]
    return "<pre>" + _e("\n".join(out)) + "</pre>"


def money(v: float | None, sign: bool = False) -> str:
    if v is None:
        return "–"
    s = f"${abs(v):,.2f}"
    if sign:
        return ("+" if v >= 0 else "−") + s
    return ("−" if v < 0 else "") + s


def pct(v: float | None, digits: int = 1) -> str:
    return "–" if v is None else f"{v * 100:.{digits}f}%"


class Telegram:
    def __init__(self, token: str, chat_id: str, zone_offset_minutes: int | None = None,
                 send_sim: bool = False, session: requests.Session | None = None,
                 on_error: Callable[[str], None] | None = None, title: str = TITLE) -> None:
        self.token = token.strip()
        self.chat_id = chat_id.strip()
        self.title = (title or "").strip()
        self.zone_offset_minutes = zone_offset_minutes
        self.send_sim = send_sim
        self.session = session or requests.Session()
        self.on_error = on_error
        self.sent = 0
        self.failed = 0
        self.last_error = ""
        self.last_sent = 0.0
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, zone_offset_minutes: int | None = None,
                 on_error: Callable[[str], None] | None = None) -> "Telegram | None":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat:
            return None
        title = os.environ.get("TELEGRAM_JUDUL")
        return cls(token, chat, zone_offset_minutes, on_error=on_error,
                   title=TITLE if title is None else title)

    # ------------------------------------------------------------------ kirim
    def send_sync(self, text: str) -> tuple[bool, str]:
        return self._post(text)[:2]

    def _post(self, text: str) -> tuple[bool, str, float]:
        """-> (terkirim, pesan error, detik yang diminta Telegram untuk menunggu; < 0 = percuma diulang)."""
        wait = 0.0
        try:
            resp = self.session.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=8,
            )
            data = resp.json() if resp.headers.get("Content-Type", "").startswith("application/json") else {}
            if resp.status_code == 200 and data.get("ok", True):
                self.sent += 1
                self.last_sent = time.time()
                return True, "", 0.0
            err = f"HTTP {resp.status_code}: {data.get('description') or resp.text[:120]}"
            if resp.status_code == 429:          # terlalu sering
                wait = float((data.get("parameters") or {}).get("retry_after") or 0)
            elif 400 <= resp.status_code < 500:  # token/chat salah atau isi pesan ditolak
                wait = -1.0
        except Exception as exc:  # noqa: BLE001 - jaringan putus, jawaban rusak: jangan matikan pengirim
            err = f"{exc.__class__.__name__}"
        self.failed += 1
        self.last_error = err
        return False, err, wait

    def send(self, text: str) -> None:
        """Kirim di latar belakang (tidak menghambat bot), berurutan; gangguan jaringan dicoba ulang ±2 menit."""
        with self._lock:
            self._queue.put(text)
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._work, name="telegram", daemon=True)
                self._worker.start()

    def _work(self) -> None:
        while True:
            text = self._queue.get()
            for pause in (*RETRY_WAITS, None):
                ok, err, wait = self._post(text)
                if ok or wait < 0 or pause is None:
                    break
                time.sleep(max(pause, min(wait, 120.0)))
            if not ok and self.on_error:
                self.on_error(f"Telegram gagal terkirim: {err}")
            with self._lock:
                if self._queue.empty():
                    self._worker = None
                    return

    def status(self) -> dict:
        return {"enabled": True, "sent": self.sent, "failed": self.failed, "last_error": self.last_error,
                "last_sent": self.last_sent, "send_sim": self.send_sim}

    # ------------------------------------------------------------------ format
    def _time(self, ts: float, with_seconds: bool = False) -> str:
        if self.zone_offset_minutes is None:
            dt = datetime.fromtimestamp(ts).astimezone()
            zone = ""
        else:
            dt = datetime.fromtimestamp(ts, tz=timezone(timedelta(minutes=self.zone_offset_minutes)))
            zone = " WIB" if self.zone_offset_minutes == 420 else f" UTC{self.zone_offset_minutes / 60:+g}"
        return dt.strftime("%H:%M:%S" if with_seconds else "%H:%M") + zone

    def _round(self, start: int, end: int) -> str:
        a = self._time(start)
        b = self._time(end)
        return f"{a.split(' ')[0]}–{b}"

    @staticmethod
    def _arrow(side: str) -> str:
        return "▲" if side == "NAIK" else "▼"

    def _date(self, ts: float) -> str:
        if self.zone_offset_minutes is None:
            return datetime.fromtimestamp(ts).astimezone().strftime("%d-%m-%Y")
        zone = timezone(timedelta(minutes=self.zone_offset_minutes))
        return datetime.fromtimestamp(ts, tz=zone).strftime("%d-%m-%Y")

    def _head(self, text: str) -> str:
        """Judul di atas setiap pesan: '🔶 BINANCE PREDICT 🔶' (TELEGRAM_JUDUL, kosong = tanpa judul)."""
        if not self.title:
            return text
        return f"🔶 <b>{_e(self.title.upper())}</b> 🔶\n{text}"

    @staticmethod
    def total_line(summary: dict | None, date: Callable[[float], str] | None = None) -> str:
        """'🚀 Total PnL +$217.57 (+217.6% modal) sejak 02-12-2026' — sejak taruhan uang asli pertama."""
        if not summary or summary.get("pnl_total") is None:
            return ""
        total = float(summary["pnl_total"])
        since = summary.get("live_since")
        base = float(((summary.get("settings") or {}).get("modal_awal")) or 0.0)
        return (f"🚀 Total PnL <b>{money(total, True)}</b>"
                + (f" (<b>{total / base * 100:+.1f}%</b> modal)" if base > 0 else "")
                + (f" sejak {date(float(since))}" if since and date else ""))

    def _account(self, summary: dict) -> list[str]:
        wins, losses = int(summary.get("wins") or 0), int(summary.get("losses") or 0)
        rate = wins / (wins + losses) if wins + losses else None
        return [f"💼 Saldo <b>{money(summary.get('balance'))}</b> · Hari ini "
                f"<b>{money(summary.get('pnl_today'), True)}</b>",
                self.total_line(summary, self._date),
                f"📊 {wins} menang / {losses} kalah"
                + (f", termasuk {summary['draws']} seri" if summary.get("draws") else "")
                + (f" ({rate * 100:.0f}%)" if rate is not None else "")
                + (f" · ROI {summary['roi'] * 100:+.1f}%" if summary.get("roi") is not None else ""),
                uptime_line(summary)]

    def fmt_buy(self, side: str, round_start: int, round_end: int, amount: float, payout: float,
                p_model: float | None = None, edge: float | None = None, left: float | None = None,
                price: float | None = None, strike: float | None = None, simulated: bool = False,
                balance: float | None = None, today: float | None = None, asset: str = "BTC",
                p_stress: float | None = None, summary: dict | None = None, kind: str = "",
                goal: float = 0.0) -> str:
        """``goal`` > 0: dijual otomatis begitu untung bersihnya segini (jual cepat)."""
        head = ("🧪 <b>SIMULASI BELI</b>" if simulated else "🔄 <b>BALIK ARAH</b>" if kind == "balik"
                else "🎯 <b>BELI PASTI</b>" if kind == "pasti" else "🟢 <b>BELI MURAH</b>" if kind == "murah"
                else "🟢 <b>BELI</b>")
        market = f"{_e(asset.upper())} {tf_label(round_end - round_start)}"
        asset = _e(asset.upper())
        lines = [f"{head} {self._arrow(side)} <b>{_e(side)}</b> · {market}", LINE,
                 f"🕐 Ronde <b>{self._round(round_start, round_end)}</b>"
                 + (f" · sisa {left:.0f} dtk" if left is not None else ""),
                 f"💵 Taruhan    <code>{money(amount)}</code>",
                 f"🎯 Harga beli <code>{pct(amount / payout if payout else None)}</code>"
                 + (f"  ({'peluang' if kind in ('rutin', 'murah') else 'model'} {pct(p_model)}"
                    + (f", uji stres {pct(p_stress)}" if p_stress is not None else "") + ")"
                    if p_model is not None else "")]
        if edge is not None:
            lines.append(f"📈 Selisih    <code>{edge * 100:+.1f} poin</code>")
        if goal > 0:
            lines.append(f"⚡ Dijual otomatis begitu jadi <code>{money(amount * (1 + goal))}</code> "
                         f"(<b>+{goal * 100:g}%</b>)")
        lines.append(f"🏆 Jika menang <code>{money(payout)}</code>  (<b>{money(payout - amount, True)}"
                     + (f" · {(payout / amount - 1) * 100:+.0f}%" if amount else "") + "</b>)")
        if price is not None and strike is not None:
            lines.append(f"📍 {asset} <code>{price:,.2f}</code> vs target <code>{strike:,.2f}</code> "
                         f"({price - strike:+,.2f})")
        if summary is not None:
            balance = summary.get("balance", balance)
            today = summary.get("pnl_today", today)
        if balance is not None:
            lines += [LINE, f"💼 Saldo {money(balance)}" + (f" · Hari ini {money(today, True)}" if today is not None else "")]
        lines.append(self.total_line(summary, self._date))
        return self._head("\n".join(line for line in lines if line))

    def fmt_result(self, bet: dict, summary: dict | None, simulated: bool = False,
                   cooldown_minutes: float | None = None, pause_asset: str | None = None,
                   target_stop: bool = True) -> str:
        won, draw = bet.get("status") == "MENANG", bet.get("status") == "SERI"
        side = str(bet.get("sisi"))
        start = int(bet.get("ronde_mulai_epoch") or 0)
        pnl = float(bet.get("pnl") or 0.0)
        amount = float(bet.get("jumlah") or 0.0)
        tag = "🧪 SIMULASI · " if simulated else ""
        head = f"🏆 <b>{tag}MENANG!</b>" if won else f"⚖️ <b>{tag}SERI</b>" if draw else f"🔴 <b>{tag}KALAH</b>"
        asset = _e(str(bet.get("aset") or "BTC").upper())
        duration = int(bet.get("durasi") or 300)
        lines = [f"{head} {self._arrow(side)} {_e(side)} · {asset} {tf_label(duration)}", LINE,
                 f"🕐 Ronde <b>{self._round(start, start + duration)}</b>"]
        final, strike = bet.get("harga_akhir"), bet.get("target")
        if final is not None and strike is not None:
            lines.append(f"📍 Akhir <code>{float(final):,.2f}</code> vs target <code>{float(strike):,.2f}</code> "
                         f"({float(final) - float(strike):+,.2f})")
        if won:
            lines += [f"💵 Taruhan <code>{money(amount)}</code> → <code>{money(float(bet.get('untuk_dimenangkan') or 0))}</code>",
                      f"💰 Untung <b>{money(pnl, True)}</b> ({pnl / amount * 100:+.1f}%)" if amount else ""]
        else:
            if draw:
                shares = float(bet.get("untuk_dimenangkan") or 0.0)
                lines.append("ℹ️ Harga akhir sama dengan target: aturan Binance membayar 50¢ per lembar"
                             + (f", harga belinya {amount / shares * 100:.1f}¢" if shares else "")
                             + f". Kembali <code>{money(amount + pnl)}</code> dari <code>{money(amount)}</code>")
            lines.append(f"{'💰 Untung' if pnl > 0 else '💸 Rugi'} <b>{money(pnl, True)}</b>")
        if summary:
            lines += [LINE] + self._account(summary)
            if not won and summary.get("stop_today"):
                lines.append("⛔ <b>Batas rugi harian tercapai</b> — bot berhenti menembak hari ini.")
            target = float(summary.get("target_today") or 0.0)
            today = float(summary.get("pnl_today") or 0.0)
            counted = float(bet.get("waktu") or 0.0) >= float(summary.get("day_start") or 0.0)
            if target > 0 and summary.get("target_hit"):
                if won and today - (pnl if counted else 0.0) < target:   # baru saja tercapai
                    lines.append(f"🎯 <b>Target harian {money(target)} tercapai!</b> "
                                 + ("Bot berhenti membeli sampai besok." if target_stop else "Bot tetap jalan."))
            elif target > 0:
                lines.append(f"🎯 Target hari ini {money(target)} · kurang {money(target - today)}\n"
                             f"<code>{progress_bar(today / target)}</code> {max(today / target, 0.0) * 100:.0f}%")
        if not won and not draw and cooldown_minutes:
            if pause_asset:
                lines.append(f"⏸ Jeda {cooldown_minutes:.0f} menit untuk {_e(pause_asset.upper())} saja "
                             "(taruhan kecil); market lain tetap jalan.")
            else:
                lines.append(f"⏸ Jeda {cooldown_minutes:.0f} menit sebelum menembak lagi (semua market).")
        table = coin_table(summary)
        if table:
            lines += [LINE, "📋 <b>Ringkasan semua koin</b> (USD)", table]
        return self._head("\n".join(line for line in lines if line))

    def fmt_sell(self, bet: dict, summary: dict | None) -> str:
        """Lembar yang dibeli sudah dijual sebelum ronde selesai (``Ledger.sell_bet``)."""
        side, start = str(bet.get("sisi")), int(bet.get("ronde_mulai_epoch") or 0)
        duration, pnl = int(bet.get("durasi") or 300), float(bet.get("pnl") or 0.0)
        amount, held = float(bet.get("jumlah") or 0.0), float(bet.get("waktu_jual") or 0.0) - float(bet.get("waktu") or 0.0)
        lines = [f"💰 <b>TERJUAL</b> {self._arrow(side)} {_e(side)} · {_e(str(bet.get('aset') or 'BTC').upper())} "
                 f"{tf_label(duration)}", LINE,
                 f"🕐 Ronde <b>{self._round(start, start + duration)}</b>",
                 f"💵 Dibeli <code>{money(amount)}</code> → dijual <code>{money(bet.get('hasil_jual'))}</code>"
                 + (f" ({held:.0f} detik kemudian)" if held > 0 else ""),
                 f"{'💰 Untung' if pnl >= 0 else '💸 Rugi'} <b>{money(pnl, True)}</b>"
                 + (f" ({pnl / amount * 100:+.1f}%)" if amount else "")]
        if summary:
            lines += [LINE] + self._account(summary)
        return self._head("\n".join(line for line in lines if line))

    def fmt_routine(self, bets: list[dict], failed: int, since: float, until: float, summary: dict) -> str:
        """Ringkasan taruhan uang asli Mode Rutin yang rondenya mulai dalam [since, until)."""
        done = [b for b in bets if b.get("pnl") is not None]
        lost = [b for b in done if float(b["pnl"]) < 0]
        pnl = sum(float(b["pnl"]) for b in done)
        lines = [f"🔁 <b>TARUHAN RUTIN</b> · {self._round(int(since), int(until))}", LINE]
        if done:
            lines += [f"🏆 {len(done) - len(lost)} menang / {len(lost)} kalah dari {len(bets)} taruhan",
                      f"{'💰' if pnl >= 0 else '💸'} Hasil <b>{money(pnl, True)}</b>"]
        for b in lost[:8]:
            lines.append(f"🔴 {self._time(b['ronde_mulai_epoch']).split(' ')[0]} {_e(b.get('aset') or 'BTC')} "
                         f"{self._arrow(str(b['sisi']))} {_e(b['sisi'])} "
                         f"@{pct(b['jumlah'] / b['untuk_dimenangkan'], 0)} <code>{money(b['pnl'], True)}</code>")
        if len(lost) > 8:
            lines.append(f"🔴 … dan {len(lost) - 8} kalah lainnya")
        if len(done) < len(bets):
            lines.append(f"⏳ {len(bets) - len(done)} menunggu hasil")
        if failed:
            lines.append(f"⚠️ {failed} order gagal (uang tidak terpakai)")
        lines += [LINE] + self._account(summary)
        return self._head("\n".join(line for line in lines if line))

    def fmt_brake(self, label: str, reason: str, summary: dict) -> str:
        """Rem otomatis Mode Rutin: uang asli istirahat (``reason`` terisi) atau jalan lagi."""
        lines = ([f"⏸ <b>REM OTOMATIS</b> · {_e(label)}", LINE, f"📝 {_e(reason)}"] if reason else
                 [f"▶️ <b>UANG ASLI JALAN LAGI</b> · {_e(label)}", LINE, "📝 Hasil di simulasi sudah pulih."])
        return self._head("\n".join([*lines, LINE, *(x for x in self._account(summary) if x)]))

    def fmt_idle(self, block: dict | None) -> str:
        """Bot hidup tetapi tidak bisa membeli pakai uang asli (``ready.blocker``), atau sudah bisa lagi (None)."""
        if block is None:
            return self._head("✅ <b>Bot siap membeli lagi</b> pakai uang asli")
        return self._head("\n".join(["⏸ <b>Bot TIDAK membeli</b> pakai uang asli", LINE,
                                     f"📝 Sebab: {_e(block['why'])}", f"🔧 Perbaiki: {_e(block['fix'])}",
                                     "Bot tetap hidup; kabar ini tidak diulang."]))

    def fmt_official(self, change: dict, summary: dict | None) -> str:
        """Catatan bot dikoreksi ke hasil RESMI Binance (mis. market diselesaikan "Seri": bayaran dibagi)."""
        bet = change["bet"]
        side = str(bet.get("sisi"))
        start = int(bet.get("ronde_mulai_epoch") or 0)
        duration = int(bet.get("durasi") or 300)
        asset = _e(str(bet.get("aset") or "BTC").upper())
        amount = float(bet.get("jumlah") or 0.0)
        shares = float(bet.get("untuk_dimenangkan") or 0.0)
        pnl = float(bet.get("pnl") or 0.0)
        old_pnl = float(change.get("old_pnl") or 0.0)
        ratio = official_ratio(bet)
        status = str(bet.get("status"))
        head = {"SERI": "⚖️ <b>HASIL RESMI: SERI</b>", "MENANG": "🏆 <b>HASIL RESMI: MENANG</b>"}.get(
            status, "🔴 <b>HASIL RESMI: KALAH</b>")
        lines = [f"{head} {self._arrow(side)} {_e(side)} · {asset} {tf_label(duration)}", LINE,
                 f"🕐 Ronde <b>{self._round(start, start + duration)}</b>",
                 f"📝 Tercatat bot: {_e(str(change.get('old_status')))} <code>{money(old_pnl, True)}</code>"]
        if ratio is not None:
            lines.append(f"🏦 Dibayar Binance <code>{money(shares * ratio)}</code> "
                         f"({ratio * 100:.0f}% per lembar) dari taruhan <code>{money(amount)}</code>")
        lines.append(f"{'💰' if pnl >= 0 else '💸'} Hasil resmi <b>{money(pnl, True)}</b> "
                     f"(selisih {money(pnl - old_pnl, True)})")
        if status == "SERI":
            lines.append("ℹ️ Binance menyelesaikan market ini dengan bayaran dibagi ke kedua sisi "
                         "(di app: \"Diselesaikan (Seri)\"). Catatan bot sudah disamakan.")
        else:
            lines.append("ℹ️ Hasil resmi Binance berbeda dari perhitungan bot. Catatan bot sudah disamakan.")
        if summary:
            lines += [LINE] + self._account(summary)
        return self._head("\n".join(line for line in lines if line))

    def fmt_fail(self, side: str, round_start: int, amount: float, reason: str, asset: str = "BTC",
                 duration: int = 300, sale: bool = False) -> str:
        """``sale``: yang gagal order jualnya; lembarnya masih dipegang."""
        return self._head("\n".join([f"⚠️ <b>{'Order jual' if sale else 'Order'} gagal</b> {self._arrow(side)} {_e(side)} "
                                     f"· {_e(asset.upper())} {tf_label(duration)}", LINE,
                                     f"🕐 Ronde <b>{self._round(round_start, round_start + duration)}</b>",
                                     f"💵 Taruhan <code>{money(amount)}</code> "
                                     + ("(ditahan sampai ronde selesai)" if sale else "(tidak terpakai)"),
                                     f"📝 {_e(reason)[:300]}"]))

    def fmt_start(self, mode: str, strategy: str, wallet: str, balance: float | None,
                  summary: dict | None = None, today_bets: list[dict] | None = None) -> str:
        label = {"nyata": "💰 UANG ASLI", "simulasi": "🧪 SIMULASI", "off": "⏹ MATI"}.get(mode, mode)
        lines = ["🤖 <b>5M Sniper aktif</b>", LINE,
                 f"⚙️ Strategi <b>{_e(strategy)}</b> · mode <b>{label}</b>",
                 f"👛 Wallet <code>{_e(wallet or '-')}</code>",
                 f"💼 Saldo catatan <b>{money(balance)}</b>",
                 f"🕐 {self._time(time.time(), True)}"]
        if summary is not None:
            lines += [LINE, f"📊 <b>Rekap hari ini</b>: {summary.get('wins', 0)} menang / "
                            f"{summary.get('losses', 0)} kalah · <b>{money(summary.get('pnl_today'), True)}</b>",
                      uptime_line(summary)]
            for b in (today_bets or [])[:8]:
                icon = {"MENANG": "✅", "KALAH": "❌", "SERI": "⚖️", "DIJUAL": "💰"}.get(b.get("status"), "⏳")
                pnl = b.get("pnl")
                lines.append(f"{icon} {self._time(float(b.get('ronde_mulai_epoch') or 0))} "
                             f"{self._arrow(str(b.get('sisi')))} {_e(b.get('sisi'))} "
                             f"<code>{money(float(b.get('jumlah') or 0))}</code>"
                             + (f" → <b>{money(pnl, True)}</b>" if pnl is not None else " (terbuka)"))
        if summary is not None:
            lines.append(self.total_line(summary, self._date))
            table = coin_table(summary)
            if table:
                lines += ["📋 <b>Ringkasan semua koin</b> (USD)", table]
        lines += [LINE, "Notifikasi: beli · terjual · menang · kalah · order gagal"]
        return self._head("\n".join(line for line in lines if line))
