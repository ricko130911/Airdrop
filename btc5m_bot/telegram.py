"""Notifikasi Telegram KHUSUS order live uang asli: beli (terisi), menang/kalah, order gagal.

Aktif otomatis bila TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID terisi (di VPS: /etc/btc5m-bot.env).
Simulasi, sinyal, dan pesan "bot aktif" tidak dikirim.
"""

from __future__ import annotations

import html
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

import requests

from .ledger import fmt_uptime

LINE = "━━━━━━━━━━━━━━━━━━"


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
                 on_error: Callable[[str], None] | None = None) -> None:
        self.token = token.strip()
        self.chat_id = chat_id.strip()
        self.zone_offset_minutes = zone_offset_minutes
        self.send_sim = send_sim
        self.session = session or requests.Session()
        self.on_error = on_error
        self.sent = 0
        self.failed = 0
        self.last_error = ""
        self.last_sent = 0.0

    @classmethod
    def from_env(cls, zone_offset_minutes: int | None = None,
                 on_error: Callable[[str], None] | None = None) -> "Telegram | None":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat:
            return None
        return cls(token, chat, zone_offset_minutes, on_error=on_error)

    # ------------------------------------------------------------------ kirim
    def send_sync(self, text: str) -> tuple[bool, str]:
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
                return True, ""
            err = f"HTTP {resp.status_code}: {data.get('description') or resp.text[:120]}"
        except requests.RequestException as exc:
            err = f"{exc.__class__.__name__}"
        self.failed += 1
        self.last_error = err
        return False, err

    def status(self) -> dict:
        return {"enabled": True, "sent": self.sent, "failed": self.failed, "last_error": self.last_error,
                "last_sent": self.last_sent, "send_sim": self.send_sim}

    def send(self, text: str) -> None:
        """Kirim di thread terpisah (tidak menghambat bot); coba ulang sekali bila gagal."""
        def worker() -> None:
            ok, err = self.send_sync(text)
            if not ok:
                time.sleep(2)
                ok, err = self.send_sync(text)
            if not ok and self.on_error:
                self.on_error(f"Telegram gagal terkirim: {err}")
        threading.Thread(target=worker, name="telegram", daemon=True).start()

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

    def fmt_buy(self, side: str, round_start: int, round_end: int, amount: float, payout: float,
                p_model: float | None = None, edge: float | None = None, left: float | None = None,
                price: float | None = None, strike: float | None = None, simulated: bool = False,
                balance: float | None = None, today: float | None = None, asset: str = "BTC",
                p_stress: float | None = None) -> str:
        head = "🧪 <b>SIMULASI BELI</b>" if simulated else "🟢 <b>BELI</b>"
        market = f"{_e(asset.upper())} {tf_label(round_end - round_start)}"
        asset = _e(asset.upper())
        lines = [f"{head} {self._arrow(side)} <b>{_e(side)}</b> · {market}", LINE,
                 f"🕐 Ronde <b>{self._round(round_start, round_end)}</b>"
                 + (f" · sisa {left:.0f} dtk" if left is not None else ""),
                 f"💵 Taruhan    <code>{money(amount)}</code>",
                 f"🎯 Harga beli <code>{pct(amount / payout if payout else None)}</code>"
                 + (f"  (model {pct(p_model)}" + (f", uji stres {pct(p_stress)}" if p_stress is not None else "")
                    + ")" if p_model is not None else "")]
        if edge is not None:
            lines.append(f"📈 Selisih    <code>{edge * 100:+.1f} poin</code>")
        lines.append(f"🏆 Jika menang <code>{money(payout)}</code>  (<b>{money(payout - amount, True)}</b>)")
        if price is not None and strike is not None:
            lines.append(f"📍 {asset} <code>{price:,.2f}</code> vs target <code>{strike:,.2f}</code> "
                         f"({price - strike:+,.2f})")
        if balance is not None:
            lines += [LINE, f"💼 Saldo {money(balance)}" + (f" · Hari ini {money(today, True)}" if today is not None else "")]
        return "\n".join(lines)

    def fmt_result(self, bet: dict, summary: dict | None, simulated: bool = False,
                   cooldown_minutes: float | None = None, pause_asset: str | None = None,
                   target_stop: bool = True) -> str:
        won = bet.get("status") == "MENANG"
        side = str(bet.get("sisi"))
        start = int(bet.get("ronde_mulai_epoch") or 0)
        pnl = float(bet.get("pnl") or 0.0)
        amount = float(bet.get("jumlah") or 0.0)
        tag = "🧪 SIMULASI · " if simulated else ""
        head = f"🏆 <b>{tag}MENANG!</b>" if won else f"🔴 <b>{tag}KALAH</b>"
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
            lines.append(f"💸 Rugi <b>{money(pnl, True)}</b>")
        if summary:
            lines += [LINE, f"💼 Saldo <b>{money(summary.get('balance'))}</b> · Hari ini "
                            f"<b>{money(summary.get('pnl_today'), True)}</b>",
                      f"📊 {summary.get('wins', 0)} menang / {summary.get('losses', 0)} kalah"
                      + (f" · ROI {summary['roi'] * 100:+.1f}%" if summary.get("roi") is not None else ""),
                      uptime_line(summary)]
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
                lines.append(f"🎯 Target hari ini {money(target)} · kurang {money(target - today)}")
        if not won and cooldown_minutes:
            if pause_asset:
                lines.append(f"⏸ Jeda {cooldown_minutes:.0f} menit untuk {_e(pause_asset.upper())} saja "
                             "(taruhan kecil); market lain tetap jalan.")
            else:
                lines.append(f"⏸ Jeda {cooldown_minutes:.0f} menit sebelum menembak lagi (semua market).")
        return "\n".join(line for line in lines if line)

    def fmt_fail(self, side: str, round_start: int, amount: float, reason: str, asset: str = "BTC",
                 duration: int = 300) -> str:
        return "\n".join([f"⚠️ <b>Order gagal</b> {self._arrow(side)} {_e(side)} · {_e(asset.upper())} "
                          f"{tf_label(duration)}", LINE,
                          f"🕐 Ronde <b>{self._round(round_start, round_start + duration)}</b>",
                          f"💵 Taruhan <code>{money(amount)}</code> (tidak terpakai)",
                          f"📝 {_e(reason)[:300]}"])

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
                icon = {"MENANG": "✅", "KALAH": "❌"}.get(b.get("status"), "⏳")
                pnl = b.get("pnl")
                lines.append(f"{icon} {self._time(float(b.get('ronde_mulai_epoch') or 0))} "
                             f"{self._arrow(str(b.get('sisi')))} {_e(b.get('sisi'))} "
                             f"<code>{money(float(b.get('jumlah') or 0))}</code>"
                             + (f" → <b>{money(pnl, True)}</b>" if pnl is not None else " (terbuka)"))
        lines += [LINE, "Notifikasi: beli · menang · kalah · order gagal"]
        return "\n".join(line for line in lines if line)
