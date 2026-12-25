"""Menyatukan harga, model, strategi, dan catatan menjadi satu tampilan per saat."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from . import model, strategy
from .strategy import DOWN, UP, cents

CHECKPOINT = 120  # sisa detik saat tebakan bot dicatat untuk mengukur ketepatan
STALE = 6         # harga lebih tua dari ini dianggap terlambat


@dataclass
class View:
    clock: str
    span: str               # "23:10-23:15"
    left: int
    source: str
    problem: str = ""       # alasan belum ada sinyal
    estimate: model.Estimate | None = None
    limits: dict = field(default_factory=dict)
    path: list = field(default_factory=list)      # selisih TWAP ke target sepanjang ronde
    results: list = field(default_factory=list)   # hasil ronde-ronde sebelumnya
    message: str = ""
    good: bool = False      # pesan berupa ajakan beli / kemenangan


def parse_prices(text: str) -> dict:
    """'58.6 43' -> UP 58.6¢ & DOWN 43¢; '58,6' -> UP saja; 'd43' -> DOWN saja."""
    text = text.strip().lower().replace(",", ".").replace("¢", " ")
    match = re.fullmatch(r"(?:([ud])\s*)?(\d+(?:\.\d+)?)(?:[\s/]+(\d+(?:\.\d+)?))?", text)
    if not match or (match[1] and match[3]):
        raise ValueError("Contoh: 58.6 43  atau  d43")
    values = [float(v) for v in match.groups()[1:] if v]
    if any(not 0.1 <= v <= 99.9 for v in values):
        raise ValueError("Harga harus 0.1 sampai 99.9 (sen)")
    sides = (DOWN,) if match[1] == "d" else (UP, DOWN)
    return {side: round(value / 100, 4) for side, value in zip(sides, values)}


class Engine:
    def __init__(self, feed, config, journal, notifier):
        self.feed, self.config, self.journal, self.notifier = feed, config, journal, notifier
        self.start = 0
        self.checkpoint = None  # (peluang_up, sisa) pada CHECKPOINT
        self.alarmed = False
        self.pending = []       # ronde selesai yang menunggu hasil: [(start, checkpoint)]
        self.results = {}
        self.message, self.good, self._until = "", False, 0.0
        if journal.position:
            self.pending.append((journal.position["ronde"], None))

    def say(self, text: str, good: bool = False, seconds: float = 20) -> None:
        self.message, self.good, self._until = text, good, self.feed.now() + seconds

    def _hhmm(self, epoch: float, pattern: str = "%H:%M") -> str:
        return dt.datetime.fromtimestamp(epoch, self.journal.zone).strftime(pattern)

    # --- tiap saat ---

    def tick(self) -> View:
        now = self.feed.now()
        closes, minutes = self.feed.data()
        start = model.round_start(now)
        if start != self.start:
            if self.start:
                self.pending.append((self.start, self.checkpoint))
            self.start, self.checkpoint, self.alarmed = start, None, False
        self._settle(now, closes)

        left = start + model.ROUND - int(now)
        view = View(self._hhmm(now, "%H:%M:%S"), f"{self._hhmm(start)}-{self._hhmm(start + model.ROUND)}",
                    left, self.feed.name)
        newest = max(closes, default=0)
        if newest:
            # Hitung sampai detik terakhir yang datanya ada, bukan jam dinding.
            view.estimate = model.estimate(closes, minutes, start, min(newest + 1, start + model.ROUND))
        if not newest:
            view.problem = self.feed.error or "Menghubungi sumber harga..."
        elif now - newest > STALE:
            view.problem = f"Harga terlambat {int(now - newest)} dtk. {self.feed.error}".strip()
        elif view.estimate is None:
            view.problem = "Mengumpulkan data ronde ini..."
        else:
            self._signal(view)
        view.path = self._path(closes, start)
        view.results = [self.results[s] for s in sorted(self.results)[-12:]]
        if now < self._until:
            view.message, view.good = self.message, self.good
        return view

    def _signal(self, view: View) -> None:
        p, left = view.estimate.p_up, view.left
        view.limits = {UP: strategy.max_price(p, self.config), DOWN: strategy.max_price(1 - p, self.config)}
        if self.checkpoint is None and CHECKPOINT - 10 <= left <= CHECKPOINT:
            self.checkpoint = (p, left)
        side, best = (UP, p) if p >= 0.5 else (DOWN, 1 - p)
        if not self.alarmed and best >= self.config.alarm / 100 and left >= self.config.sisa_min + 15:
            self.alarmed = True
            if not self.message or self.feed.now() >= self._until:  # jangan menimpa jawaban untuk pengguna
                self.say(f"SINYAL {side} {best:.0%}, cek harganya di MEXC")
            self.notifier.send(f"BTC 5 menit {view.span}, sisa {left // 60}:{left % 60:02d}\n"
                               f"{side} {best:.0%}. Beli hanya jika harga ≤ {cents(view.limits[side])}")

    @staticmethod
    def _path(closes: dict, start: int) -> list:
        target = model.twap(closes, start)
        if target is None:
            return []
        points = (model.twap(closes, second) for second in range(start, start + model.ROUND + 1, 10))
        return [point - target for point in points if point is not None]

    def _settle(self, now: float, closes: dict) -> None:
        if not closes:  # baru menyala: riwayat harga belum dimuat, jangan buru-buru membatalkan
            return
        for start in range(model.round_start(now) - 2 * model.ROUND, model.round_start(now), model.ROUND):
            end = start + model.ROUND
            if start in self.results or now < end + 2:  # beri waktu detik terakhir menjadi final
                continue
            target, final = model.twap(closes, start), model.twap(closes, end)
            if target is not None and final is not None:
                self.results[start] = UP if final >= target else DOWN
        for old in sorted(self.results)[:-20]:
            del self.results[old]
        waiting = []
        for start, checkpoint in self.pending:
            held = self.journal.position and self.journal.position["ronde"] == start
            result = self.results.get(start)
            if result:
                if checkpoint:
                    self.journal.record(start, model.twap(closes, start), model.twap(closes, start + model.ROUND),
                                        *checkpoint, result)
                if held:
                    self._report(self.journal.settle(result), result)
            elif now < start + model.ROUND + 60:
                waiting.append((start, checkpoint))
            elif held:
                self.journal.drop()
                self.say("Data ronde terputus, simulasi dibatalkan")
        self.pending = waiting

    def _report(self, trade: dict, result: str) -> None:
        profit = trade["laba"]
        text = f"{trade['hasil']} {'+' if profit >= 0 else '-'}${abs(profit):.2f} (hasil {result}), " \
               f"saldo ${self.journal.balance:.2f}"
        self.say(text, trade["hasil"] == "MENANG", 45)
        self.notifier.send("Simulasi " + text)

    # --- harga yang diketik pengguna ---

    def quote(self, text: str) -> strategy.Decision | None:
        try:
            prices = parse_prices(text)
        except ValueError as error:
            self.say(str(error))
            return None
        view = self.tick()
        if view.problem:
            self.say("Belum bisa menilai: harga belum siap")
            return None
        now, journal = self.feed.now(), self.journal
        decision = strategy.decide(view.estimate.p_up, view.left, prices, journal.balance,
                                   journal.today(now), self.config)
        if not decision.side:
            self.say("JANGAN BELI. " + decision.reason)
        elif journal.position:
            self.say("Sudah ada posisi simulasi, tunggu selesai")
        else:
            p = view.estimate.p_up if decision.side == UP else 1 - view.estimate.p_up
            journal.buy(now, self.start, decision.side, decision.price, decision.shares, decision.cost, p)
            self.say(f"BELI {decision.side} {decision.shares} share, limit {cents(decision.price)}", True, 60)
        return decision
