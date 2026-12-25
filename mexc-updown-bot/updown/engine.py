"""Menyatukan harga, model, strategi, dan catatan menjadi sinyal dan tampilan per saat.

Order dipasang oleh pengguna di aplikasi MEXC. Mesin ini hanya menyusun ordernya,
membatalkan sinyal yang sudah tidak layak, dan mencatat hasil setelah pengguna
menyatakan ordernya terisi.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from . import model, strategy
from .strategy import DOWN, UP, Order, cents

CHECKPOINT = 120  # sisa detik saat tebakan bot dicatat untuk mengukur ketepatan
STALE = 6         # harga lebih tua dari ini dianggap terlambat
TYPING = 30       # waktu yang disisakan untuk mengetik order di aplikasi
RETRY = 30        # jeda setelah pembatalan sebelum sinyal baru di ronde yang sama
REMEMBER = 60     # sinyal lama yang masih bisa dikonfirmasi

ACTIVE, VOID, FILLED = "aktif", "batal", "terisi"
PAUSE, RESUME = [("⏸ Jeda sinyal", "jeda")], [("▶️ Lanjutkan sinyal", "lanjut")]


@dataclass
class Signal:
    """Satu order yang disarankan. Berlaku sampai dibatalkan atau rondenya hampir habis."""
    id: str
    start: int
    order: Order
    sent: float
    state: str = ACTIVE
    reason: str = ""    # kenapa dibatalkan
    ended: float = 0.0  # kapan dibatalkan

    def line(self) -> str:
        order = self.order
        if self.state == VOID:
            return f"BATAL {order.side}, {self.reason}"
        verb = "TERISI" if self.state == FILLED else "BELI"
        return f"{verb} {order.side} {order.shares} share, limit {cents(order.price)}"

    def hint(self, late: bool) -> str:
        if self.state == VOID:
            return "Jangan beli, batalkan yang belum terisi"
        if self.state == FILLED:
            return "Hasilnya dicatat di akhir ronde"
        if late:
            return "Waktu pasang sudah habis"
        return f"Hanya bila harga {self.order.side} di MEXC ≤ {cents(self.order.price)}"


@dataclass
class View:
    clock: str
    span: str               # "23:10-23:15"
    left: int
    source: str
    problem: str = ""       # alasan peluang belum bisa dihitung
    estimate: model.Estimate | None = None
    limits: dict = field(default_factory=dict)
    path: list = field(default_factory=list)      # selisih TWAP ke target sepanjang ronde
    results: list = field(default_factory=list)   # hasil ronde-ronde sebelumnya
    signal: Signal | None = None
    late: bool = False      # sudah terlalu mepet untuk memasang order
    paused: bool = False
    waiting: str = ""       # alasan belum ada sinyal di ronde ini
    message: str = ""
    good: bool = False      # pesan kabar baik


def winner(target: float, final: float) -> str:
    return UP if final >= target else DOWN


class Engine:
    def __init__(self, feed, config, journal, notifier):
        self.feed, self.config, self.journal, self.notifier = feed, config, journal, notifier
        self.start = 0
        self.checkpoint = None  # (peluang_up, sisa) pada CHECKPOINT
        self.signals = {}       # id -> Signal, urut dari yang terlama
        self.current = None     # sinyal terakhir di ronde ini
        self.results = {}       # awal ronde -> (target, TWAP akhir)
        self.pending = []       # ronde selesai yang menunggu hasil: [(start, checkpoint)]
        self.paused = False
        self.refusal = ("", "")  # (tanggal, alasan) penolakan yang sudah diberitahukan
        self.view = None
        self.message, self.good, self._until = "", False, 0.0
        if journal.position:
            self.pending.append((journal.position["ronde"], None))

    def say(self, text: str, good: bool = False, seconds: float = 20) -> None:
        self.message, self.good, self._until = text, good, self.feed.now() + seconds

    def hello(self) -> None:
        self.notifier.send(f"Bot menyala. Saldo ${self.journal.balance:.2f}. Sinyal dikirim saat peluang satu sisi "
                           f"mencapai {self.config.alarm:.0f}%. Kirim pesan apa saja untuk melihat keadaannya.", PAUSE)

    def _hhmm(self, epoch: float, pattern: str = "%H:%M") -> str:
        return dt.datetime.fromtimestamp(epoch, self.journal.zone).strftime(pattern)

    def _span(self, start: int) -> str:
        return f"{self._hhmm(start)}-{self._hhmm(start + model.ROUND)}"

    # --- tiap saat ---

    def tick(self) -> View:
        now = self.feed.now()
        closes, minutes = self.feed.data()
        start = model.round_start(now)
        if start != self.start:
            if self.start:
                self.pending.append((self.start, self.checkpoint))
            self.start, self.checkpoint, self.current = start, None, None
        self._settle(now, closes)
        for event in self.notifier.events():
            self._answer(event)

        left = start + model.ROUND - int(now)
        view = View(self._hhmm(now, "%H:%M:%S"), self._span(start), left, self.feed.name,
                    late=left < self.config.sisa_min, paused=self.paused)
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
            self._watch(view)
        if view.problem and self.current and not view.late:
            self._cancel(self.current, "data harga terputus")  # tanpa harga, layak tidaknya tidak bisa dijaga
        view.signal = self.current
        if self.current and self.current.state == VOID and now - self.current.ended >= RETRY:
            view.signal = None
        view.path = self._path(closes, start)
        view.results = [winner(*self.results[s]) for s in sorted(self.results)[-12:]]
        if now < self._until:
            view.message, view.good = self.message, self.good
        self.view = view
        return view

    def _watch(self, view: View) -> None:
        """Buka sinyal saat satu sisi cukup kuat, batalkan begitu harga limitnya tidak layak lagi."""
        p, left, config = view.estimate.p_up, view.left, self.config
        view.limits = {UP: strategy.max_price(p, config), DOWN: strategy.max_price(1 - p, config)}
        if self.checkpoint is None and CHECKPOINT - 10 <= left <= CHECKPOINT:
            self.checkpoint = (p, left)
        signal = self.current
        if signal and signal.state == ACTIVE:
            chance = p if signal.order.side == UP else 1 - p
            if not view.late and not strategy.worth(signal.order, chance, config):
                self._cancel(signal, f"peluangnya turun ke {chance:.0%}")
        elif signal and signal.state == FILLED:
            pass
        elif self.paused:
            view.waiting = "Sinyal dijeda"
        elif left < config.sisa_min + TYPING:
            view.waiting = "Tunggu ronde berikutnya"
        elif (max(p, 1 - p) < config.alarm / 100 or self.journal.position
              or signal and self.feed.now() - signal.ended < RETRY):
            view.waiting = f"Menunggu peluang {config.alarm:.0f}%"
        else:
            view.waiting = self._open(p, view.span)

    def _open(self, p_up: float, span: str) -> str:
        """Susun dan kirim sinyal. Mengembalikan alasan bila tidak bisa."""
        now, journal = self.feed.now(), self.journal
        order, reason = strategy.plan(p_up, journal.balance, journal.today(now), self.config)
        if order is None:
            refusal = (journal.stamp(now)[:10], reason)
            if refusal != self.refusal:  # cukup sekali sehari
                self.refusal = refusal
                self.notifier.send(reason)
            return reason
        signal = self.current = Signal(f"{self.start}-{int(now) - self.start}", self.start, order, now)
        self.signals[signal.id] = signal
        if len(self.signals) > REMEMBER:
            del self.signals[next(iter(self.signals))]
        limit, last = cents(order.price), self.start + model.ROUND - self.config.sisa_min
        self.notifier.send(f"{'🟢' if order.side == UP else '🔴'} BELI {order.side}: limit {limit}, {order.shares} share\n"
                           f"Ronde {span}, pasang sebelum {self._hhmm(last, '%H:%M:%S')}\n"
                           f"Peluang {order.p:.0%}, bayar paling banyak ${order.cost:.2f}\n\n"
                           f"Harga {order.side} di MEXC di atas {limit}? Jangan dibeli.",
                           [("✅ Sudah terisi", f"beli:{signal.id}")] + PAUSE, key=signal.id)
        return ""

    def _cancel(self, signal: Signal, reason: str) -> None:
        if signal.state != ACTIVE:
            return
        signal.state, signal.reason, signal.ended = VOID, reason, self.feed.now()
        self.notifier.send(f"⛔ {signal.line()} (ronde {self._span(signal.start)})\n"
                           "Jangan beli lagi, dan batalkan order yang belum terisi.",
                           [("✅ Sudah telanjur terisi", f"beli:{signal.id}")], key=signal.id)

    @staticmethod
    def _path(closes: dict, start: int) -> list:
        target = model.twap(closes, start)
        if target is None:
            return []
        points = (model.twap(closes, second) for second in range(start, start + model.ROUND + 1, 10))
        return [point - target for point in points if point is not None]

    # --- hasil ronde ---

    def _settle(self, now: float, closes: dict) -> None:
        if not closes:  # baru menyala: riwayat harga belum dimuat, jangan buru-buru membatalkan
            return
        for start in range(model.round_start(now) - 2 * model.ROUND, model.round_start(now), model.ROUND):
            end = start + model.ROUND
            if start in self.results or now < end + 2:  # beri waktu detik terakhir menjadi final
                continue
            target, final = model.twap(closes, start), model.twap(closes, end)
            if target is not None and final is not None:
                self.results[start] = (target, final)
        for old in sorted(self.results)[:-REMEMBER]:
            del self.results[old]
        waiting = []
        for start, checkpoint in self.pending:
            held = self.journal.position and self.journal.position["ronde"] == start
            if start in self.results:
                if checkpoint:
                    self.journal.record(start, *self.results[start], *checkpoint, winner(*self.results[start]))
                if held:
                    self._report(start)
            elif now < start + model.ROUND + 60:
                waiting.append((start, checkpoint))
            elif held:
                self.journal.drop()
                text = f"Data harga ronde {self._span(start)} terputus, tidak dicatat. Cek hasilnya di MEXC."
                self.say(text)
                self.notifier.send(text)
        self.pending = waiting

    def _report(self, start: int) -> None:
        target, final = self.results[start]
        result, gap = winner(target, final), abs(final - target)
        trade = self.journal.settle(result)
        won, profit = trade["hasil"] == "MENANG", trade["laba"]
        text = f"{trade['hasil']} {'+' if profit >= 0 else '-'}${abs(profit):.2f} (hasil {result})"
        balance = f"${self.journal.balance:.2f}"
        self.say(f"{text}, saldo {balance}", won, 45)
        if gap < 2 * model.SOURCE_NOISE * target:  # sumber harga bot bukan Chainlink
            balance += f"\nSelisih akhirnya hanya ${gap:.2f}, jadi cek hasil resminya di MEXC."
        self.notifier.send(f"{'✅' if won else '❌'} {text}\nSaldo {balance}")

    # --- jawaban pengguna ---

    def confirm(self, id: str = "") -> tuple[bool, str]:
        """Catat bahwa order sebuah sinyal sudah terisi. Harganya dianggap sebesar limit, kasus terburuk."""
        signal = self.signals.get(id) if id else self.current
        known = (self.start, *self.results, *(begin for begin, _ in self.pending))
        problem = ""
        if signal is None and not id:
            problem = "Belum ada sinyal di ronde ini"
        elif signal is None or signal.start not in known:
            problem = "Sinyal lama, tidak bisa dicatat"
        elif signal.state == FILLED:
            problem = "Sudah tercatat"
        elif self.journal.position:
            problem = "Posisi sebelumnya belum selesai, coba lagi nanti"
        if problem:
            self.say(problem)
            return signal is not None and signal.state == FILLED, problem
        order, signal.state = signal.order, FILLED
        self.journal.buy(signal.sent, signal.start, order.side, order.price, order.shares, order.cost, order.p)
        if signal.start == self.start and signal is not self.current:  # yang terisi ternyata sinyal sebelumnya
            self._cancel(self.current, "kamu sudah punya posisi di ronde ini")
            self.current = signal
        if signal.start in self.results:  # baru dikonfirmasi setelah rondenya selesai
            self._report(signal.start)
        return True, f"Tercatat: {order.side} {order.shares} share, {cents(order.price)}"

    def pause(self, on: bool) -> str:
        self.paused = on
        text = "Sinyal dijeda" if on else "Sinyal menyala lagi"
        self.say(text)
        return text

    def _answer(self, event) -> None:
        action, _, value = event.data.partition(":")
        if action == "beli" and value:
            done, text = self.confirm(value)
            self.notifier.reply(event, text, [("✅ Tercatat", "-")] if done else None)
        elif action in ("jeda", "lanjut"):
            self.notifier.reply(event)
            self.notifier.send(self.pause(action == "jeda"), RESUME if self.paused else PAUSE)
        elif event.callback_id:
            self.notifier.reply(event)
        else:  # pesan apa saja: laporkan keadaan
            self.notifier.send(self.status(), RESUME if self.paused else PAUSE)

    def status(self) -> str:
        view, journal = self.view, self.journal
        count, right, expected = journal.accuracy()
        lines = [f"Saldo ${journal.balance:.2f}, menang {journal.wins}, kalah {len(journal.trades) - journal.wins}"]
        if view and view.problem:
            lines.append(view.problem)
        elif view:
            lines.append(f"Ronde {view.span}: UP {view.estimate.p_up:.0%}, DOWN {1 - view.estimate.p_up:.0%}")
            lines.append(view.signal.line() if view.signal else view.waiting)
        if count:
            lines.append(f"Arah benar {right:.0%}, seharusnya {expected:.0%} ({count} ronde)")
        return "\n".join(lines)
