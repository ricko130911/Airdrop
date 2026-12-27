"""Mesin bot: memantau ronde, menentukan target, menghitung peluang dan memberi sinyal.

Dipakai bersama oleh mode terminal (``live``) dan dashboard web (``web``).
"""

from __future__ import annotations

import csv
import json
import math
import os
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable

from .binance import BinanceError, BinanceRest, PriceFeed
from .clock import ServerClock
from .config import Settings
from .edge import (EdgeSettings, EdgeView, app_price, assess, assess_certain, assess_entries, assess_small,
                   kelly_stake, precheck, precheck_routine, sure_cap, with_fee)
from .ledger import OPEN, SELLING, SOLD, TRIAL_PREFIX, Ledger, is_small, shares_of, suggest_stake
from .official import bet_end
from .orderlog import OrderLog

try:  # hanya untuk anotasi tipe
    from .autotrade import AutoTrader
except Exception:  # pragma: no cover
    AutoTrader = None  # type: ignore[assignment,misc]
from .model import MinuteVol, PriceHistory, VolEstimator, calibrated_sigma, expected_move_usd, prob_up
from .notify import Notifier
from .rounds import is_candle, round_bounds, round_result, tf_label, tf_of
from .routine import (BRAKE_WINDOW, TIE, RoutineBook, brakes, is_routine, kind_name, kind_results, kinds, market_key,
                      rest_text, rule_source, sale_goal, tally, trial_marks)
from .strategy import NAIK, TEMBAK, TURUN, Decision, decide, fmt_prob

JOURNAL_FIELDS = [
    "ronde_mulai_epoch", "sisi", "peluang_model", "sisa_detik", "harga_saat_sinyal",
    "target", "harga_akhir", "hasil", "harga_maks_layak", "batal",
]

Listener = Callable[[dict], None]


@dataclass
class RoundState:
    start: int
    end: int
    strike_rest: float | None = None
    strike_ws: float | None = None
    strike_manual: float | None = None
    strike_api: float | None = None
    final_api: float | None = None
    edge_done: bool = False
    trial_done: bool = False         # Mode Rutin: cara beli yang uang aslinya istirahat sudah membeli di simulasi
    order_retries: int = 0          # order Edge scan yang FAILED lalu dicoba ulang di ronde ini
    fail_stake: float | None = None  # jumlah order terakhir yang FAILED di ronde ini (coba lagi lebih kecil)
    plan_side: str | None = None     # order bertahap: sisi, total rencana, dan yang sudah terisi
    plan_total: float = 0.0
    plan_filled: float = 0.0
    basis_recorded: bool = False
    relative: bool = False          # aset saham/komoditas: harga token dibandingkan relatif
    candle: bool = False            # market 1 jam: target = harga buka candle Binance, harga sama = NAIK
    # Market 1 jam dinilai dari harga transaksi dan NAIK menang bila sama; bot memantau harga TENGAH order book, jadi
    # batas untuk modelnya setengah langkah harga di bawah target (BNB: 5 sen).
    half_tick: float = 0.0
    tie_step: float = 0.0           # langkah harga koin: seri bila harga akhirnya di langkah target (0 = tidak bisa seri)
    small_done: bool = False        # tembakan kecil sudah dikirim di ronde ini
    hedge_done: bool = False        # balik arah (beli sisi lawan) sudah dikirim di ronde ini
    small_side: str | None = None
    signal: Decision | None = None
    signal_left: float = 0.0
    signal_price: float = 0.0
    signal_time: float = 0.0
    signal_stake: float = 0.0
    cancelled: bool = False
    last_strike_try: float = 0.0
    last_settle_try: float = 0.0
    announced_strike: float | None = None
    announced_check: str = ""

    @property
    def strike(self) -> float | None:
        """Target dipakai: manual > resmi API > order book live > perkiraan dari transaksi (REST)."""
        for value in (self.strike_manual, self.strike_api, self.proxy_start):
            if value is not None:
                return value
        return None

    @property
    def official(self) -> float | None:
        """Target dari app (manual) atau resmi API."""
        return self.strike_manual if self.strike_manual is not None else self.strike_api

    @property
    def proxy_start(self) -> float | None:
        """Harga sumber live (Binance spot) saat ronde mulai. Market 1 jam: harga buka candle lebih tepat daripada
        harga tengah order book."""
        first, second = (self.strike_rest, self.strike_ws) if self.candle else (self.strike_ws, self.strike_rest)
        return first if first is not None else second

    @property
    def ratio(self) -> float | None:
        """Aset relatif: harga resmi / harga token di awal ronde (None bila belum diketahui)."""
        if not self.relative or self.official is None or not self.proxy_start:
            return None
        return self.official / self.proxy_start

    @property
    def strike_source(self) -> str:
        if self.strike_manual is not None:
            return "manual"
        if self.strike_api is not None:
            return "resmi API Binance"
        if self.candle and self.strike_rest is not None:
            return "candle 1 jam Binance"
        if self.strike_rest is not None and self.strike_ws is not None:
            return "order book + cek transaksi"
        if self.strike_ws is not None:
            return "order book Binance"
        if self.strike_rest is not None:
            return "transaksi Binance"
        return "-"

    @property
    def strike_check(self) -> str:
        if self.relative and self.strike_manual is None and self.strike_api is not None:
            # Saham/komoditas: harga token Binance memang beda dari harga resmi; yang dipakai geraknya.
            return "resmi"
        if self.strike_manual is None and self.strike_api is not None:
            # Target resmi dari platform (Chainlink). Chainlink bisa selisih beberapa dolar dari
            # Binance saat harga bergerak cepat; hanya selisih janggal (> 0,05% harga, mis. salah
            # market; BTC ±$50) yang dianggap "beda".
            ours = self.proxy_start
            limit = abs(self.strike_api) * 0.0005
            return "beda" if ours is not None and abs(ours - self.strike_api) > limit else "resmi"
        if self.strike_rest is not None and self.strike_ws is not None:
            diff = abs(self.strike_rest - self.strike_ws)
            if diff < 0.005:
                return "cocok"
            # Selisih sangat kecil (<= 0,05% harga, mis. BTC 54rb: $27) antara dua perkiraan internal
            # wajar (transaksi vs order book), bukan tanda salah target.
            return "dekat" if diff <= abs(self.strike_ws) * 0.0005 else "beda"
        return "satu sumber" if self.strike is not None else "menunggu"


class Journal:
    """Catatan CSV setiap sinyal dan hasilnya (bertahan walau bot di-restart)."""

    def __init__(self, path: str | None) -> None:
        self.path = path
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def write(self, row: dict) -> None:
        if not self.path:
            return
        new_file = not os.path.exists(self.path) or os.path.getsize(self.path) == 0
        with open(self.path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=JOURNAL_FIELDS, extrasaction="ignore")
            if new_file:
                writer.writeheader()
            writer.writerow(row)

    def read(self) -> list[dict]:
        if not self.path or not os.path.exists(self.path):
            return []
        with open(self.path, newline="", encoding="utf-8") as fh:
            return [row for row in csv.DictReader(fh) if row.get("ronde_mulai_epoch")]


class BotEngine:
    def __init__(self, cfg: Settings, use_ws: bool = True, journal_path: str | None = None,
                 rest: BinanceRest | None = None, notifier: Notifier | None = None,
                 feed: PriceFeed | None = None, clock: ServerClock | None = None,
                 ledger: Ledger | None = None, trader: "AutoTrader | None" = None,
                 asset: str | None = None) -> None:
        from .assets import CRYPTO, info

        self.cfg = cfg
        self.asset = (asset or asset_of(cfg.symbol)).upper()
        try:
            meta = info(self.asset)
            self.group, self.relative, self.title = meta.group, meta.relative, meta.label
        except ValueError:
            self.group, self.relative, self.title = CRYPTO, False, self.asset
        # Token saham/emas jarang berubah: loop lebih santai (hemat CPU di VPS).
        self.step_every = 0.5 if self.relative else 0.2
        self.tf = tf_of(cfg.round_seconds)                  # '5m' / '15m' / '1h'
        self.market = f"{self.asset}-{self.tf}"             # kunci market, mis. 'BTC-15m'
        self.label = f"{self.asset} {self.tf}"              # untuk pesan, mis. 'BTC 15m'
        # Engine utama: mengukur ping & mengklaim kemenangan (posisi wallet berlaku untuk semua aset).
        self.primary = True
        self.primary_engine: "BotEngine | None" = None
        self.trader = trader
        self.telegram = None             # btc5m_bot.telegram.Telegram (diisi oleh perintah web)
        # Engine utama: cocokkan catatan taruhan uang asli dengan hasil resmi Binance (official.py).
        self.official_check = None
        self.official_every = 60.0
        # Bot belajar (learning.Learner), dipakai bersama semua market; None = mati (BOT_BELAJAR=tidak).
        self.learner = None
        # Mode Rutin: catatan & bobot belajarnya (perintah web memakai satu berkas untuk semua market), dan
        # semua engine: rem menghitung hasil semua market, dan satu koin hanya membeli sekali per waktu selesai.
        self.routine = RoutineBook()
        self.peers: list[BotEngine] = [self]
        self._brake: tuple[tuple, dict[bool, str]] = ((), {})
        self._braked: dict[bool, bool] | None = None    # keadaan rem terakhir yang diketahui (untuk kabar)
        # Jual cepat: keadaan tiap posisi yang dipegang di ronde ini, kunci (uang asli?, id taruhan).
        self._sales: dict[tuple[bool, int], dict] = {}
        self._routine_info: tuple[tuple, dict] | None = None
        self._digest_hour: int | None = None         # jam terakhir yang sudah diringkas ke Telegram
        self._fail_told = 0.0
        self._idle: tuple[str, float, bool] = ("", 0.0, False)   # (penahan pembelian, sejak, sudah dikabarkan)
        self._idle_next = 0.0
        self._jobs: "queue.Queue[tuple]" = queue.Queue()
        self.zone_offset_minutes: int | None = None
        self.rest = rest or BinanceRest()
        self.clock = clock or ServerClock(self.rest)
        self.feed = feed or PriceFeed(cfg.symbol, self.rest, use_ws=use_ws, log=self._info, quiet=self.relative)
        self.notifier = notifier
        self.vol = VolEstimator(cfg.half_life_fast, cfg.half_life_slow, cfg.vol_floor)
        # Koreksi volatilitas hanya terbukti untuk ronde 5 & 15 menit kripto (lihat model.calibrated_sigma).
        self.usual_vol = (MinuteVol() if cfg.round_seconds in (300, 900) and not self.relative
                          and os.environ.get("BOT_MODEL_KOREKSI", "ya").strip().lower() not in
                          ("tidak", "no", "0", "off", "false") else None)
        self.hist = PriceHistory(capacity=cfg.guard_lookback + 600)
        self.journal = Journal(journal_path)
        data_dir = os.path.dirname(os.path.abspath(journal_path)) if journal_path else None
        if ledger is None:
            ledger = Ledger(data_dir)
        self.ledger = ledger
        # Pembukuan terpisah untuk simulasi Edge scan, satu per aset (tidak menyentuh saldo asli),
        # supaya hasil tiap aset bisa dinilai sendiri-sendiri sebelum memakai uang asli.
        sim_name = "simulasi" if self.asset == "BTC" else f"simulasi-{self.asset.lower()}"
        if self.tf != "5m":
            sim_name = f"simulasi-{self.asset.lower()}-{self.tf}"
        self.sim_ledger = Ledger(os.path.join(data_dir, sim_name) if data_dir else None)
        self.sim_ledger.settings = self.ledger.settings
        # Catatan order uang asli (terisi/gagal); perintah web memakai satu catatan untuk semua market.
        self.order_log = OrderLog(os.path.join(data_dir, "order_live.csv") if data_dir else None)
        self.edge = EdgeSettings.from_env().for_duration(cfg.round_seconds)
        # Peluang yang lolos model (selisih >= minimal) tapi tidak/sudah dibeli, dihitung sekali per ronde
        # per alasan, sejak bot mulai: untuk menjawab "kenapa jarang membeli".
        self.edge_misses: dict[str, int] = {}
        # Mode pasti: per ronde yang punya "momen pasti" (peluang & uji stres >= ambang) -> harga jual
        # termurah yang terlihat (None = tidak ada penjual) dan apakah harganya lolos syarat beli.
        self.certain_rounds: dict[int, dict] = {}
        self.certain_bought = 0
        self._miss_seen: set[tuple[int, str]] = set()
        self.edge_view: EdgeView | None = None
        self.edge_status: dict = {}
        # Selisih harga resmi - harga Binance (tengah BID & ASK) di awal ronde, 2 jam terakhir.
        self.basis: deque[tuple[int, float]] = deque(maxlen=24)
        # (awal ronde, harga resmi, harga sumber live) tiap ronde: untuk mengukur seberapa cocok
        # gerak harga sumber live (token Binance) dengan gerak harga resmi market.
        self.anchors: deque[tuple[int, float, float]] = deque(maxlen=200)    # ±50 jam untuk 15m
        # Disimpan ke disk supaya bukti "token searah harga resmi" tidak hilang saat bot di-restart/update.
        self.anchor_path = (os.path.join(data_dir, f"jejak-{self.asset.lower()}-{self.tf}.json")
                            if data_dir and self.relative else None)
        self._load_anchors()
        self.lock = threading.RLock()
        self.listeners: list[Listener] = []
        self.current: RoundState | None = None
        self.pending: list[RoundState] = []
        self.history: deque[dict] = deque(maxlen=60)
        self.events: deque[dict] = deque(maxlen=60)
        self.series: list[list[float]] = []
        self.stats = {"rounds": 0, "signals": 0, "wins": 0, "losses": 0, "cancelled": 0}
        self.state: dict = {}
        self.started_at = time.time()
        self.last_step_wall = 0.0        # detak loop utama (untuk /healthz dan btc5m-cek)
        self.rounds_settled = 0
        self.ping: dict = {}
        self._journal_signals: dict[int, dict] = {}
        self._event_seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ util
    def add_listener(self, fn: Listener) -> None:
        self.listeners.append(fn)

    def emit(self, kind: str, message: str, **data: object) -> None:
        with self.lock:
            self._event_seq += 1
            event = {"id": self._event_seq, "type": kind, "time": self.clock.now(),
                     "message": message, **data}
            self.events.append(event)
        for fn in list(self.listeners):
            try:
                fn(event)
            except Exception:  # pragma: no cover - listener tidak boleh mematikan bot
                pass

    def _info(self, message: str) -> None:
        self.emit("info", message.replace("[info] ", ""))

    # ------------------------------------------------------------------ awal
    def bootstrap(self) -> None:
        if self.clock.sync():
            self.emit("info", f"Jam disinkronkan dengan server Binance (selisih {self.clock.offset:+.3f} detik).")
            if abs(self.clock.offset) >= 1.0:
                self.emit("warning", f"Jam perangkat meleset {self.clock.offset:+.1f} detik; bot memakai jam server.")
        else:
            self.emit("warning", "Gagal sinkron jam server Binance; sementara memakai jam perangkat.")

        now_s = int(self.clock.now())
        start, _ = round_bounds(now_s, self.cfg.round_seconds)
        try:
            since = min(now_s - self.cfg.guard_lookback - 300, start - 5)
            rows = (self.rest.klines_1s if self.relative else self.rest.mids_1s)(self.cfg.symbol, since, now_s)
        except BinanceError as exc:
            rows = []
            self.emit("warning", f"Gagal ambil data awal: {exc}")
        for second, close in rows:
            self.vol.update(second, close)
            self.hist.add(second, close)
            if second >= start:
                self.series.append([second + 1, close])
        if self.vol.ready and self.vol.last_price:
            per_min = expected_move_usd(self.vol.last_price, self.vol.sigma(), 60)
            self.emit("info", f"Data awal siap: {len(rows)} detik, gerak wajar ±${per_min:,.2f} per menit.")

        if self.usual_vol is not None:
            try:
                for minute, close in self.rest.klines_1m(self.cfg.symbol):
                    self.usual_vol.update(minute, close)
            except BinanceError as exc:
                self.emit("warning", f"Volatilitas biasanya belum diketahui (model belum dikoreksi): {exc}")

        for label, task in (("jurnal", self._load_journal),
                            ("riwayat ronde", lambda: self._load_recent_rounds(now_s)),
                            ("taruhan lama", lambda: self._settle_old_bets(now_s))):
            try:
                task()
            except Exception as exc:  # noqa: BLE001
                self.emit("warning", f"Gagal memuat {label}: {exc.__class__.__name__}: {exc}")
        self.feed.start()
        if self.primary:
            threading.Thread(target=self._ping_loop, name="ping", daemon=True).start()
        if self.trader is not None:
            threading.Thread(target=self._trader_loop, name="auto-trader", daemon=True).start()
            off = os.environ.get("BOT_HASIL_RESMI", "ya").strip().lower() in ("tidak", "no", "0", "off", "false")
            if self.primary and not off:
                threading.Thread(target=self._official_loop, name="hasil-resmi", daemon=True).start()

    def _load_journal(self) -> None:
        signals: dict[int, dict] = {}
        for row in self.journal.read():
            try:
                start = int(row["ronde_mulai_epoch"])
            except (KeyError, ValueError):
                continue
            won = row.get("hasil") == "MENANG"
            self.stats["signals"] += 1
            self.stats["wins" if won else "losses"] += 1
            if row.get("batal") == "ya":
                self.stats["cancelled"] += 1
            signals[start] = row
        self._journal_signals = signals

    def _load_recent_rounds(self, now_s: int, count: int | None = None) -> None:
        length = self.cfg.round_seconds
        if count is None:
            count = 24 if length <= 300 else (12 if length <= 900 else 8)
        current, _ = round_bounds(now_s, length)
        starts = [current - length * k for k in range(count, 0, -1)]
        try:
            if is_candle(length):
                candles = self.rest.candles_1h(self.cfg.symbol, starts[0], count)
            else:
                prices = self.rest.boundary_prices(self.cfg.symbol, starts + [current])
                candles = {s: (prices.get(s), prices.get(s + length)) for s in starts}
        except BinanceError:
            return
        for s in starts:
            strike, final = candles.get(s, (None, None))
            if strike is None or final is None:
                continue
            row = self._journal_signals.get(s)
            self.history.append(self._history_row(s, strike, final, row))

    def _history_row(self, start: int, strike: float, final: float, signal_row: dict | None) -> dict:
        outcome = round_result(strike, final, self.cfg.round_seconds)
        row = {"start": start, "end": start + self.cfg.round_seconds, "strike": strike,
               "final": final, "outcome": outcome, "signal": None}
        if signal_row:
            row["signal"] = {
                "side": signal_row.get("sisi"),
                "prob": float(signal_row.get("peluang_model") or 0),
                "left": float(signal_row.get("sisa_detik") or 0),
                "result": signal_row.get("hasil"),
                "cancelled": signal_row.get("batal") == "ya",
            }
        return row

    # ------------------------------------------------------------------ kontrol
    def _settle_old_bets(self, now_s: int) -> None:
        """Taruhan yang rondenya selesai saat bot mati diselesaikan dari data Binance."""
        length = self.cfg.round_seconds
        starts = sorted({b["ronde_mulai_epoch"] for b in self.ledger.bets + self.sim_ledger.bets
                         if b["status"] == "TERBUKA" and b.get("aset", "BTC") == self.asset
                         and int(b.get("durasi") or 300) == length
                         and b["ronde_mulai_epoch"] + length <= now_s - 2})
        for start in starts:
            row = next((h for h in self.history if h["start"] == start), None)
            try:
                strike = row["strike"] if row else self.rest.strike_for_round(self.cfg.symbol, start, length)
                final = row["final"] if row else self.rest.final_for_round(self.cfg.symbol, start + length, length)
            except BinanceError:
                continue
            if strike is not None and final is not None:
                self._settle_bets(start, strike, final)

    def _settle_bets(self, start: int, strike: float, final: float) -> None:
        for kind, ledger in (("nyata", self.ledger), ("simulasi", self.sim_ledger)):
            for bet in ledger.settle_round(start, strike, final, asset=self.asset,
                                           duration=self.cfg.round_seconds):
                sign = "+" if bet["pnl"] >= 0 else "-"
                label = "🧪 Hasil simulasi" if kind == "simulasi" else "Taruhan"
                self.emit("bet", f"{label} {self.label} {bet['sisi']} ${bet['jumlah']:,.2f} -> {bet['status']} "
                                 f"({sign}${abs(bet['pnl']):,.2f}).", bet=bet, ledger=kind)
                tg = self.telegram
                if tg is not None and kind == "nyata":      # Telegram: hanya taruhan uang asli
                    summary = ledger.summary(self.zone_offset_minutes, now=self.clock.now())
                    routine = is_routine(bet)
                    if routine and self.edge.routine_digest and not _stops_buying(bet, summary):
                        continue                 # masuk ringkasan tiap jam (_routine_digest)
                    cooldown = self.edge.cooldown_after_loss / 60 if self.edge.enabled and not routine else None
                    scope = ((self.label if self.edge.min_free else self.asset)
                             if ledger.is_min_size(bet) else self.asset if ledger.is_minimal(bet) else None)
                    tg.send(tg.fmt_result(bet, summary, cooldown_minutes=cooldown, pause_asset=scope,
                                          target_stop=not self.edge.target_continue))

    def account(self, with_recent: bool = False) -> dict:
        data = self.ledger.summary(self.zone_offset_minutes, now=self.clock.now())
        data["target_stop"] = not self.edge.target_continue
        if not with_recent:
            data.pop("recent", None)
        return data

    def add_bet(self, amount: float, payout: float, side: str | None = None,
                round_start: int | None = None) -> dict:
        """Catat taruhan asli. Ronde: ronde berjalan atau ronde sebelumnya."""
        with self.lock:
            current = self.current
        if current is None:
            raise ValueError("bot belum siap")
        allowed = {current.start, current.start - self.cfg.round_seconds}
        start = int(round_start) if round_start is not None else current.start
        if start not in allowed:
            raise ValueError("ronde harus ronde berjalan atau ronde sebelumnya")
        if side is None:
            rs = current if start == current.start else next(
                (p for p in self.pending if p.start == start), None)
            if rs is not None and rs.signal is not None:
                side = rs.signal.side
            elif start == current.start and self.state.get("decision"):
                side = self.state["decision"]["side"]
            else:
                raise ValueError("pilih sisi NAIK atau TURUN")
        bet = self.ledger.add_bet(start, side, amount, payout, now=self.clock.now(), asset=self.asset,
                                  duration=self.cfg.round_seconds)
        price = bet["jumlah"] / bet["untuk_dimenangkan"]
        self.emit("bet", f"Taruhan dicatat: {bet['sisi']} ${bet['jumlah']:,.2f}, menang jadi "
                         f"${bet['untuk_dimenangkan']:,.2f} (harga {price:.1%}).", bet=bet)
        row = next((h for h in self.history if h["start"] == start), None)
        if row is not None:  # ronde sudah selesai -> langsung hitung
            self._settle_bets(start, row["strike"], row["final"])
        return bet

    def delete_bet(self, bet_id: int) -> bool:
        ok = self.ledger.delete_bet(bet_id)
        if ok:
            self.emit("bet", f"Taruhan #{bet_id} dihapus.")
        return ok

    def update_account(self, **values: float) -> dict:
        settings = self.ledger.update_settings(**values)
        self.sim_ledger.settings = settings
        self.emit("info", f"Pengaturan uang asli disimpan: modal ${settings.modal_awal:,.2f}, taruhan "
                          f"${settings.taruhan_min:,.0f}-${settings.taruhan_maks:,.0f}, batas rugi harian "
                          f"${settings.batas_rugi_harian:,.0f}, target harian ${settings.target_harian:,.0f}"
                          + (f", taruhan ikut saldo (dasar ${settings.ikut_saldo:,.2f})" if settings.ikut_saldo > 0
                             else "") + ".")
        return self.account()

    def _ping_loop(self, every: float = 30.0) -> None:
        """Ukur ping ke Binance (data & API order) tiap ``every`` detik."""
        from .ping import measure_all

        while not self._stop.is_set():
            try:
                result = measure_all()
                result["stream"] = self.feed.latency_ms or None if self.feed.connected else None
                result["time"] = time.time()
                self.ping = result
            except Exception:  # noqa: BLE001 - ping bukan fungsi penting
                pass
            self._stop.wait(every)

    # ------------------------------------------------------------------ hasil resmi Binance
    def _official_loop(self) -> None:
        """Tiap menit: cocokkan taruhan uang asli yang sudah selesai dengan yang dibayar Binance."""
        from .official import OfficialChecker

        trader = self.trader
        assert trader is not None
        if self.official_check is None:
            self.official_check = OfficialChecker(
                trader.api, lambda: trader.wallet_address if trader.ready else None, self.ledger)
        self._stop.wait(min(self.official_every, 30.0))
        while not self._stop.is_set():
            self.check_official()
            self._stop.wait(self.official_every)

    def check_official(self, now: float | None = None) -> list[dict]:
        checker = self.official_check
        if checker is None:
            return []
        try:
            changes = checker.check(now)
        except Exception as exc:  # noqa: BLE001 - jangan matikan thread
            checker.last_error = str(exc)
            return []
        now = now if now is not None else time.time()
        for change in changes:
            bet = change["bet"]
            label = f"{bet.get('aset') or 'BTC'} {tf_of(int(bet.get('durasi') or 300))}"
            old_pnl = float(change.get("old_pnl") or 0.0)
            self.emit("bet", f"Hasil resmi Binance {label} {bet['sisi']} ${bet['jumlah']:,.2f}: "
                             f"{change['old_status']} ({old_pnl:+,.2f}) dikoreksi -> {bet['status']} "
                             f"({bet['pnl']:+,.2f}).", bet=bet, ledger="nyata")
            tg = self.telegram
            # Telegram: hanya koreksi taruhan uang asli yang baru selesai (bukan isi ulang data lama)
            if tg is not None and bet_end(bet) >= now - 3 * 3600:
                summary = self.ledger.summary(self.zone_offset_minutes, now=self.clock.now())
                tg.send(tg.fmt_official(change, summary))
        return changes

    # ------------------------------------------------------------------ auto-tembak
    def _trader_loop(self) -> None:
        """Thread terpisah: semua panggilan API prediksi (supaya loop utama tidak tersendat)."""
        trader = self.trader
        assert trader is not None
        self._connect()
        checks: list[list] = []          # [bet_id, order_id, deadline, next_check, info]
        last_setup, resumed = time.time(), False
        last_redeem = 0.0
        last_market_try = 0.0
        last_scan = 0.0
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=0.25)
            except queue.Empty:
                job = None
            try:
                if job and job[0] == "execute":
                    self._auto_execute(*job[1:], checks=checks)
                now = time.time()
                if not trader.ready and now - last_setup >= SETUP_RETRY:
                    last_setup = now
                    self._connect()
                if trader.ready and not resumed:
                    resumed = True
                    self._resume_sales(checks)
                rs = self.current
                if rs is not None and rs.strike_api is None and trader.ready \
                        and self.clock.now() >= rs.start + 0.5 and now - last_market_try >= 2.0:
                    last_market_try = now
                    rm = trader.market_for_round(rs.start, rs.end)
                    if rm is not None and rm.start_price is not None and rs is self.current:
                        rs.strike_api = rm.start_price
                for prs in list(self.pending):
                    if prs.final_api is None and prs.start in trader.markets \
                            and self.clock.now() >= prs.end + 1:
                        prs.final_api = trader.official_end_price(prs.start)
                if self.edge.enabled and now - last_scan >= self.edge.scan_every:
                    last_scan = now
                    self._edge_scan(checks)
                for item in list(checks):
                    if now >= item[3]:
                        self._check_order(item, checks)
                if self.primary:
                    self._routine_digest()
                    self._idle_watch()
                if self.primary and now - last_redeem >= 60:
                    last_redeem = now
                    claimed = trader.redeem_claimable()
                    if claimed:
                        self.emit("bet", f"Klaim kemenangan otomatis: {len(claimed)} posisi.")
            except Exception as exc:  # noqa: BLE001 - jangan matikan thread
                trader.last_error = str(exc)
                self.emit("warning", f"Auto-tembak: {exc}")
                time.sleep(1.0)

    def _connect(self) -> None:
        """Sambungkan ke API prediksi. Gagal (mis. jaringan sedang terganggu saat bot dinyalakan): dicoba lagi tiap
        ``SETUP_RETRY`` detik, karena tanpa ini bot tidak akan membeli apa pun sampai di-restart."""
        trader = self.trader
        assert trader is not None
        try:
            trader.setup()
            self.emit("auto" if self.primary else "info",
                      f"API prediksi tersambung. Wallet {trader.status()['wallet']}, "
                              f"mode {trader.settings.mode}, auto-tembak "
                              f"{'ON' if trader.enabled else 'OFF'}.")
        except Exception as exc:  # noqa: BLE001
            if trader.last_error != str(exc):
                self.emit("warning", f"API prediksi belum siap (dicoba lagi tiap {SETUP_RETRY:.0f} detik): {exc}")
            trader.last_error = str(exc)

    def _day_start(self) -> float:
        offset = (self.zone_offset_minutes or 0) * 60
        now = self.clock.now()
        return (now + offset) // 86400 * 86400 - offset

    def tracking(self, last: int = 24) -> dict:
        """Seberapa cocok gerak harga sumber live dengan gerak harga resmi, per ronde berurutan.

        ``clear``: ``last`` ronde terakhir dengan gerak resmi >= 0,05% (ronde sepi, mis. malam saat bursa
        tutup, tidak menghapus bukti dari sesi bursa); ``agree``: arahnya sama dengan sumber live;
        ``drift_max``: selisih gerak (proporsi) terbesar ``last`` ronde terakhir — untuk uji stres."""
        items = list(self.anchors)
        every = []
        for a, b in zip(items, items[1:]):
            if b[0] - a[0] == self.cfg.round_seconds and a[1] > 0 and a[2] > 0:
                every.append((b[1] / a[1] - 1.0, b[2] / a[2] - 1.0))
        pairs = every[-last:]
        clear = [(o, p) for o, p in every if abs(o) >= 0.0005][-last:]
        agree = sum(1 for o, p in clear if p != 0 and (o > 0) == (p > 0))
        drifts = sorted(abs(o - p) for o, p in pairs)
        return {"pairs": len(pairs), "clear": len(clear), "agree": agree,
                "drift_max": drifts[-1] if drifts else None,
                "drift_med": drifts[len(drifts) // 2] if drifts else None}

    TRACK_MIN_ROUNDS = 8

    def _load_anchors(self) -> None:
        if not self.anchor_path or not os.path.exists(self.anchor_path):
            return
        try:
            with open(self.anchor_path, encoding="utf-8") as fh:
                rows = json.load(fh)
            for r in rows[-self.anchors.maxlen:]:
                self.anchors.append((int(r[0]), float(r[1]), float(r[2])))
        except (OSError, ValueError, TypeError, IndexError):
            self.anchors.clear()

    def _save_anchors(self) -> None:
        if not self.anchor_path:
            return
        tmp = f"{self.anchor_path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump([list(a) for a in self.anchors], fh)
            os.replace(tmp, self.anchor_path)
        except OSError as exc:
            self.emit("warning", f"Gagal menyimpan jejak harga {self.label}: {exc}")

    def record_limit(self) -> str:
        """Uang asli, "rapor" aset & market. Hanya taruhan minimal (syarat untung diturunkan) bila:
        1. aset sering kalah akhir-akhir ini (> record_max_losses kalah di record_window ronde terakhir),
        2. market ini (aset + durasi) rugi di market_window ronde terakhirnya, atau
        3. aset masih masa uji: belum punya proof_bets taruhan uang asli yang selesai.
        Hasilnya modal besar hanya dipakai di market yang terbukti untung.

        Uang asli hanya taruhan besar (BOT_HANYA_BESAR): market yang dibatasi tidak memakai uang asli
        sama sekali; peluangnya dicatat sebagai taruhan uji di simulasi, dan hasil uji ikut dihitung di
        rekor/rapor/masa uji sehingga market itu bisa kembali memakai uang asli setelah terbukti."""
        e = self.edge
        if e.certain_mode:               # mode pasti: taruhan tetap, tanpa batas rekor/rapor/masa uji
            return ""
        extra = self.sim_ledger.trial_bets() if e.big_only else None
        what = "uang asli istirahat, dicoba di simulasi" if e.big_only else "hanya taruhan minimal"
        # Uang asli hanya taruhan besar: rekor/rapor/masa uji hanya menghitung taruhan besar (asli + uji).
        # Taruhan $2 & tembakan kecil (sinyal lebih lemah, sudah tidak memakai uang asli) tidak dihitung.
        st = self.ledger.settings
        big = e.big_only and st.taruhan_min * 1.25 < st.taruhan_maks
        tag = " (taruhan besar)" if big else ""
        n, most = e.record_window, e.record_max_losses
        if n > 0:
            count, losses = self.ledger.recent_record(self.asset, n, extra=extra, big=big)
            if losses > most:
                return (f"rekor {self.asset}{tag}: {losses} kalah dari {count} ronde terakhir -> {what} "
                        f"(normal lagi bila <= {most} kalah dari {n} terakhir)")
        if e.market_window > 0:
            count, pnl = self.ledger.market_record(self.asset, self.cfg.round_seconds, e.market_window,
                                                   extra=extra, big=big)
            if pnl < 0:
                return (f"rapor {self.label}{tag}: rugi ${-pnl:,.2f} di {count} ronde terakhir -> {what} "
                        f"(normal lagi bila {e.market_window} ronde terakhirnya untung)")
        if e.proof_bets > 0:
            count, _ = self.ledger.recent_record(self.asset, e.proof_bets, extra=extra, big=big)
            if count < e.proof_bets:
                done = ("taruhan besar (asli + uji)" if big else "taruhan (asli + uji)") if e.big_only \
                    else "taruhan uang asli"
                return (f"masa uji {self.asset}: baru {count}/{e.proof_bets} {done} -> {what} "
                        f"sampai terbukti")
        return ""

    def official_frozen(self) -> bool:
        """Aset relatif: harga resmi (Chainlink saham/emas) TIDAK bergerak sama sekali di ronde sebelumnya.

        Saat bursa tutup feed resmi bisa diam sementara token Binance tetap bergerak; model lalu
        yakin pada arah yang tidak akan terjadi di harga resmi. Ronde seperti itu tidak ditembak."""
        if not self.relative or len(self.anchors) < 2:
            return False
        a, b = self.anchors[-2], self.anchors[-1]
        return b[0] - a[0] == self.cfg.round_seconds and a[1] > 0 and abs(b[1] / a[1] - 1.0) < 1e-7

    def official_suspect(self, rs: "RoundState") -> str:
        """Kripto: target resmi (API/Chainlink) berbeda > 0,05% dari harga Binance saat ronde mulai.

        Contoh nyata (11-12-2026 15:05 WIB): target resmi 46,280.61 = harga BTC ±1 menit sebelumnya,
        Binance saat mulai 46,339.23; harga akhir resmi juga 46,280.61 (data macet) -> diselesaikan 50-50
        walau BTC naik +$84. Bot sudah yakin NAIK (+$140 dari target) dan rugi −$8,91. Ronde seperti ini
        tidak ditembak (taruhan baru maupun balik arah)."""
        if not self.edge.official_guard or self.relative or rs.strike_manual is not None:
            return ""
        if rs.strike_api is None or rs.strike_check != "beda":
            return ""
        ours = rs.proxy_start
        diff = rs.strike_api - ours if ours is not None else 0.0
        return (f"target resmi {rs.strike_api:,.2f} beda {diff:+,.2f} dari harga Binance saat ronde mulai "
                "(data harga resmi macet/janggal? risiko diselesaikan Seri): tidak menembak")

    def tracking_ok(self) -> bool:
        t = self.tracking()
        return t["clear"] >= self.TRACK_MIN_ROUNDS and t["agree"] >= 0.9 * t["clear"]

    def basis_buffer(self, price: float | None = None) -> float:
        """Selisih |Chainlink - Binance| terbesar 2 jam terakhir untuk uji stres.

        Minimal 0,001% harga (BTC 100rb: $1); tanpa data: 0,005% harga (BTC 100rb: $5).
        Aset relatif (saham/emas): selisih gerak token vs harga resmi per ronde, terbesar dari 24
        ronde terakhir; tanpa data cukup: 0,05% harga (hati-hati)."""
        if self.relative:
            price = price or self.state.get("price") or self.vol.last_price or 1.0
            t = self.tracking()
            if t["pairs"] >= 3 and t["drift_max"] is not None:
                return price * max(2e-5, t["drift_max"])
            return price * 5e-4
        price = price or self.vol.last_price or (self.series[-1][1] if self.series else 0.0) or 100_000.0
        if not self.basis:
            return price * 5e-5          # belum ada data: asumsi hati-hati
        return max(price * 1e-5, max(abs(g) for _, g in self.basis))

    def basis_info(self) -> dict:
        last = self.basis[-1][1] if self.basis else None
        return {"last": last, "buffer": self.basis_buffer(), "count": len(self.basis),
                "relative": self.relative, "tracking": self.tracking() if self.relative else None}

    def edge_mode(self) -> str:
        """'nyata' hanya bila BOT_EDGE_NYATA=ya, BOT_AUTO_MODE=nyata DAN aset ini ada di
        BOT_EDGE_NYATA_ASET (bawaan hanya BTC); selain itu simulasi.

        Isi daftar boleh nama aset ('BTC' = semua durasi), market tertentu ('BTC-15M'), grup
        ('KRIPTO', 'SAHAM', 'KOMODITAS') atau 'SEMUA'. Saham/komoditas baru memakai uang asli setelah
        terbukti gerak token Binance cocok dengan gerak harga resmi (lihat ``mode_note``)."""
        if self.trader is None or self.trader.settings.mode == "off":
            return "off"
        if not self._live_allowed() or (self.relative and not self.tracking_ok()):
            return "simulasi"
        if self.edge.routine_mode:
            # Mode Rutin: uang asli hanya untuk taruhan rutin; market lain (Edge scan) di simulasi.
            return "nyata" if self.routine_on and not all(self.routine_rests().values()) else "simulasi"
        return "nyata"

    def _live_allowed(self) -> bool:
        """Pengaturan mengizinkan market ini memakai uang asli."""
        return bool(self.edge.live and self.trader is not None and self.trader.settings.mode == "nyata"
                    and self.edge.wants_real(self.asset, self.market, self.group))

    @property
    def routine_on(self) -> bool:
        """Market ini membeli dengan Mode Rutin (BOT_RUTIN=ya, semua market kripto)."""
        return self.edge.routine_mode and not self.relative

    def _routine_live(self) -> list["BotEngine"]:
        """Market Mode Rutin yang diizinkan memakai uang asli."""
        return [e for e in self.peers if e.routine_on and e._live_allowed()]

    def routine_rests(self) -> dict[bool, str]:
        """Rem otomatis Mode Rutin tiap cara beli (lihat ``routine.kinds``): alasan uang aslinya, di semua market,
        sedang istirahat ("" = jalan)."""
        now, live = self.clock.now(), self._routine_live()
        key = (self.ledger.version, tuple(e.sim_ledger.version for e in live), now // 3600)
        if self._brake[0] != key:
            bets = [b for e in live for ledger in (self.ledger, e.sim_ledger) for cheap in kinds(e.edge)
                    for b in ledger.recent_bets(rule_source(e.edge, cheap), e.asset, e.cfg.round_seconds,
                                                now - BRAKE_WINDOW)]
            self._brake = (key, brakes(sorted(bets, key=lambda b: b["waktu"]), self.edge))
        return self._brake[1]

    def routine_rest(self) -> str:
        """Cara beli Mode Rutin yang uang aslinya sedang istirahat, dalam satu kalimat ("" = semuanya jalan)."""
        return rest_text(self.routine_rests(), self.edge)

    def routine_info(self, hours: float = 24.0) -> dict | None:
        """Hasil Mode Rutin market ini untuk btc5m-live & dashboard (None = mode mati di market ini)."""
        if not self.routine_on:
            return None
        now, live = self.clock.now(), self._live_allowed()
        key = (self.ledger.version, self.sim_ledger.version, self.routine.version, now // 300, live)
        if self._routine_info is None or self._routine_info[0] != key:
            since, market = now - hours * 3600, market_key(self.asset, self.cfg.round_seconds)
            real, sim = ([b for cheap in kinds(self.edge) for b in ledger.recent_bets(
                rule_source(self.edge, cheap), self.asset, self.cfg.round_seconds, since)]
                for ledger in (self.ledger, self.sim_ledger))
            self._routine_info = (key, {"live": live, "hours": hours, "real": tally(real), "sim": tally(sim),
                                        "kinds": kind_results(self.edge, real, sim),
                                        "failed": self.routine.failed(since, market=market),
                                        "learn": None if self.edge.strong else self.routine.state(market)})
        rests = self.routine_rests() if live else {}
        return {**self._routine_info[1], "rest": rest_text(rests, self.edge),
                "resting": [kind_name(self.edge, cheap) for cheap, why in rests.items() if why],
                "halt": bool(rests) and all(rests.values())}         # tidak ada uang asli sama sekali

    def mode_note(self) -> str:
        """Penjelasan singkat: market saham/komoditas masih simulasi walau diizinkan uang asli, atau
        aset dibatasi taruhan minimal karena rekornya buruk."""
        if not self._live_allowed():
            return ""
        if self.edge.routine_mode:
            return self.routine_rest() if self.routine_on else ""
        if not self.relative or self.tracking_ok():
            return self.record_limit() if self.edge_mode() == "nyata" else ""
        t = self.tracking()
        return (f"uang asli menunggu bukti harga token cocok dengan harga resmi: {t['agree']}/{t['clear']} "
                f"ronde searah (butuh >= {self.TRACK_MIN_ROUNDS} ronde, >= 90%)")

    def _edge_scan(self, checks: list) -> None:
        """Satu putaran pindai Edge scan (dipanggil di thread auto-tembak).

        Dua tingkat: tembakan NORMAL (peluang >= 80%, selisih >= 3 poin, ukuran 1/4 Kelly) dan
        tembakan KECIL (peluang >= 90%, selisih >= 1 poin, sebesar taruhan minimal). Setelah tembakan
        kecil, tembakan normal di sisi yang sama masih boleh menyusul (menambah) di ronde itu."""
        from .autotrade import summarize_book

        if self.routine_on:
            self._routine_scan(checks)
            return
        trader, rs, view = self.trader, self.current, self.edge_view
        mode = self.edge_mode()
        status = {"time": time.time(), "mode": mode}
        note = self.mode_note()
        if note:
            status["note"] = note
        if trader is None or mode == "off" or not trader.enabled or not trader.ready:
            status["reason"] = "auto-tembak OFF" if trader is not None and not trader.enabled else "tidak aktif"
            self.edge_status = status
            return
        if rs is None or view is None or view.round_start != rs.start:
            return
        ledger = self.ledger if mode == "nyata" else self.sim_ledger
        # Balik arah: market ini memegang sisi lawan dari arah model sekarang (harga berbalik).
        held = 0.0 if self.edge.certain_mode else self._held_against(ledger, rs, view.side, checks)
        if rs.edge_done and not held:
            status["reason"] = "sudah menembak di ronde ini"
            self.edge_status = status
            return
        # Jeda & target hanya menahan taruhan BARU; balik arah mengurangi risiko posisi yang sudah ada.
        pause_reason = "" if held else self._pause_reason(ledger, mode)
        if pause_reason:
            status["reason"] = pause_reason
            self.edge_status = status
            return
        left = rs.end - self.clock.now()
        status.update({"side": view.side, "p": view.p_side, "p_stress": view.p_stress, "left": left})
        if left > self.edge.start_left or left < self.edge.end_left:
            status["reason"] = f"menunggu jendela pindai (sisa <= {self.edge.start_left:.0f} dtk)"
            self.edge_status = status
            return
        if self.official_frozen():
            status["reason"] = ("harga resmi tidak bergerak sejak ronde sebelumnya (bursa tutup?): "
                                "tidak menembak")
            self.edge_status = status
            return
        suspect = self.official_suspect(rs)
        if suspect:
            status["reason"] = suspect
            self.edge_status = status
            return
        early = precheck(view, self.edge)
        if early:                        # tidak perlu membaca order book (hemat API)
            status["reason"] = early
            self.edge_status = status
            return
        rm = trader.market_for_round(rs.start, rs.end)
        token = rm.tokens.get(view.side) if rm is not None else None
        if rm is None or token is None:
            status["reason"] = "market/token ronde ini belum ditemukan"
            self.edge_status = status
            return
        raw_book = trader.api.order_book(rm.vendor, rm.market_id, token)
        book = summarize_book(raw_book, 1.0)
        ask = book["best_ask"]
        if self.edge.certain_mode:
            # Mode pasti: satu jenis tembakan saja (taruhan tetap saat arah hampir pasti).
            verdict = assess_certain(view, ask, self.edge)
            tier = "pasti" if verdict.ok and verdict.limit_price is not None else None
            self._note_certain(rs.start, view, ask, tier is not None)
        else:
            verdict = assess(view, ask, self.edge)
            tier = "normal" if verdict.ok and verdict.limit_price is not None else None
        if tier == "pasti":
            pass
        elif held:
            stress = view.p_stress or 0.0
            if tier and stress >= self.edge.hedge_min_stress:
                tier = "balik"
            else:
                why = (verdict.reason if tier is None
                       else f"uji stres {stress:.1%} < {self.edge.hedge_min_stress:.0%}")
                tier, verdict = None, replace_reason(verdict, f"posisi {other_side(view.side)} ${held:,.2f} "
                                                              f"terbuka; balik arah ke {view.side} belum: {why}")
        elif tier is None and not rs.small_done:
            small = assess_small(view, ask, self.edge)
            if small.ok and small.limit_price is not None:
                verdict, tier = small, "kecil"
        if self.learner is not None and not held:
            worthy = verdict if not self.edge.certain_mode and tier == "normal" else assess(view, ask, self.edge)
            self.learner.see(self.asset, self.cfg.round_seconds, rs.start, view.side, left, view.p_side,
                             view.p_stress, ask, worthy.ok, self.clock.now())
        if tier == "normal" and rs.small_done and rs.small_side != view.side:
            tier = None
            verdict = replace_reason(verdict, f"arah berbalik dari tembakan kecil {rs.small_side}; tidak menambah")
        if self.learner is not None and tier in ("normal", "kecil") and ask is not None:
            # Hasil belajar hanya mengerem: peluang dikoreksi turun (taruhan mengecil) atau taruhan ditahan.
            need = self.edge.small_min_edge if tier == "kecil" else self.edge.min_edge
            learned, hold = self.learner.judge(self.asset, view.p_side, ask, need)
            if hold:
                status.update({"ask": ask, "edge": learned - ask, "reason": hold, "ok": False, "tier": None})
                self.edge_status = status
                self._miss(rs, "belajar")
                return
            if learned < view.p_side:
                verdict = replace(verdict, edge=learned - ask, reason=f"selisih {(learned - ask) * 100:+.1f} poin",
                                  limit_price=min(verdict.limit_price, learned - need))
                view = replace(view, p_side=learned, p_raw=view.p_side)
        status.update({"ask": ask, "edge": verdict.edge, "reason": verdict.reason, "ok": tier is not None,
                       "tier": tier})
        if tier == "kecil":
            status["reason"] = f"tembakan kecil: {verdict.reason}"
        elif tier == "pasti":
            status["reason"] = f"pasti: {verdict.reason}"
        elif tier == "balik":
            status["reason"] = f"balik arah ke {view.side}: {verdict.reason}"
        self.edge_status = status
        if tier is None:
            return
        if tier == "balik":
            with ledger.shot_lock:
                self._edge_shoot(rs, view, verdict, ask, raw_book, left, mode, ledger, status, checks, tier,
                                 held=held)
            return
        if mode != "nyata":
            self._edge_shoot(rs, view, verdict, ask, raw_book, left, mode, ledger, status, checks, tier)
            return
        with ledger.shot_lock:
            taken = ledger.bets_ending_at(rs.end)
            free = self.edge.min_free and not self.edge.certain_mode
            # Taruhan $2 bebas: taruhan seukuran taruhan minimal tidak memakai jatah batas per waktu selesai.
            counted = [b for b in taken if not (free and ledger.is_min_size(b))]
            normal = [b for b in counted if not is_small(b)]
            smalls = [b for b in counted if is_small(b)]
            same = [b for b in counted if b.get("aset", "BTC") == self.asset]
            # taruhan market ini sendiri di ronde ini (aset & durasi sama: target & harga akhir sama)
            own = [b for b in taken if b.get("aset", "BTC") == self.asset
                   and int(b.get("durasi") or 300) == self.cfg.round_seconds]
            names = ", ".join(sorted({f"{b.get('aset', 'BTC')} {tf_of(int(b.get('durasi') or 300))}"
                                      for b in (normal if tier in ("normal", "pasti") else counted)}))
            reason, hard = "", False
            if tier in ("normal", "pasti"):
                # Lanjutan order bertahap: potongan berikutnya dari tembakan market ini (sisi sama).
                mine = [b for b in own if not is_small(b) and b.get("sisi") == view.side]
                cont = (bool(mine) and rs.plan_side == view.side and rs.plan_filled > 0
                        and rs.plan_total - rs.plan_filled > 0)
                if free and not cont and any(b.get("sisi") != view.side for b in own):
                    reason, hard = f"{self.label} sudah punya taruhan di sisi lain di ronde ini", True
                elif free and not cont and any(not is_small(b) for b in own):
                    reason, hard = f"{self.label} sudah punya taruhan di ronde ini", True
                elif any(not is_small(b) for b in same) and not cont:
                    # 5m/15m/1h satu aset yang selesai bersamaan memakai harga akhir yang sama: satu taruhan
                    reason = (f"{self.asset} sudah punya taruhan yang selesai di waktu yang sama "
                              f"({names}); harga akhirnya sama")
                elif any(b.get("sisi") != view.side for b in same):
                    reason = f"{self.asset} sudah punya tembakan kecil di sisi lain untuk waktu selesai ini"
                elif not cont and len({b.get("aset", "BTC") for b in normal}) >= self.edge.max_bets_per_round:
                    reason = (f"batas {self.edge.max_bets_per_round} taruhan per waktu selesai "
                              f"tercapai ({names}); market yang selesai bersamaan bergerak searah")
            else:
                if free and own:
                    reason, hard = f"{self.label} sudah punya taruhan di ronde ini", True
                elif same:
                    reason = f"{self.asset} sudah punya taruhan yang selesai di waktu yang sama; harga akhirnya sama"
                elif len(smalls) >= self.edge.small_max_per_end:
                    reason = f"batas {self.edge.small_max_per_end} tembakan kecil per waktu selesai tercapai"
            only_min = ""
            if reason and free and not hard:
                # Taruhan besar terhalang batas korelasi: taruhan minimal ($2) tetap boleh di market ini.
                only_min = f"{reason} -> taruhan $2 bebas: hanya taruhan minimal"
                reason = ""
            if reason:
                status["reason"] = reason
                self.edge_status = status
                self._miss(rs, "batas")
                return
            self._edge_shoot(rs, view, verdict, ask, raw_book, left, mode, ledger, status, checks, tier,
                             only_min)

    def _edge_shoot(self, rs: RoundState, view: EdgeView, verdict, ask: float, raw_book, left: float,
                    mode: str, ledger: Ledger, status: dict, checks: list, tier: str = "normal",
                    only_min: str = "", held: float = 0.0, trial: str = "") -> None:
        """Hitung ukuran taruhan lalu kirim order. ``only_min`` (teks alasan) = hanya taruhan minimal:
        taruhan besar terhalang batas per waktu selesai tapi taruhan $2 bebas (BOT_MIN_BEBAS).
        ``tier`` "balik" = balik arah: beli sisi lawan dari posisi terbuka ``held`` (lindung nilai).
        ``trial`` (teks alasan) = taruhan uji: peluang market uang asli yang dibatasi, dijalankan di
        simulasi karena uang asli hanya untuk taruhan besar (BOT_HANYA_BESAR)."""
        from .autotrade import summarize_book

        trader = self.trader
        assert trader is not None
        acc = ledger.summary(self.zone_offset_minutes, now=self.clock.now())
        st = ledger.settings.scaled(acc["balance"])       # taruhan ikut saldo (bila aktif)
        liquidity = summarize_book(raw_book, verdict.limit_price)["depth_le"]
        rm = (getattr(trader, "markets", None) or {}).get(rs.start)
        fee = (rm.fee_rate_bps if rm is not None else None) or 0
        free = mode == "nyata" and self.edge.min_free and tier not in ("balik", "pasti")
        record = self.record_limit() if mode == "nyata" and tier not in ("balik", "pasti") else ""
        limit = only_min or record
        if mode == "nyata" and self.edge.big_only and tier not in ("balik", "pasti") and (limit or tier == "kecil"):
            # Uang asli hanya taruhan besar: taruhan minimal tidak memakai uang asli.
            if record or tier == "kecil":
                why = record or "tembakan kecil (taruhan minimal)"
                status["reason"] = f"{why} -> uang asli hanya taruhan besar: taruhan uji di simulasi"
                self.edge_status = status
                self._edge_shoot(rs, view, verdict, ask, raw_book, left, "simulasi", self.sim_ledger, status,
                                 checks, tier, trial=why)
            else:
                status["reason"] = f"{only_min}; uang asli hanya taruhan besar (BOT_HANYA_BESAR)"
                self.edge_status = status
                self._miss(rs, "batas")
            return
        full = self.edge.min_open_max > 0 and acc.get("open_min_count", 0) >= self.edge.min_open_max
        if free and limit and full:
            status["reason"] = (f"{limit}; batas {self.edge.min_open_max} taruhan minimal terbuka bersamaan "
                                "tercapai (BOT_MAKS_MIN_TERBUKA)")
            self.edge_status = status
            self._miss(rs, "batas")
            return
        if tier == "balik":
            stake, cap, why, min_profit, miss = self._hedge_size(rs, view, ask, acc, st, liquidity, held)
        elif tier == "pasti":
            stake, cap, why, min_profit, miss = self._certain_size(ask, acc, st, liquidity, fee)
        else:
            stake, cap, why, min_profit, miss = self._stake_size(rs, view, tier, ask, acc, st, liquidity, fee,
                                                                 limit, free)
        if stake <= 0 and free and not limit and not full:
            # Taruhan besar tidak bisa (sisa batas rugi terpakai posisi terbuka, likuiditas tipis, untung
            # minimal tidak tercapai): taruhan $2 bebas tetap dicoba.
            alt = self._stake_size(rs, view, tier, ask, acc, st, liquidity, fee,
                                   f"taruhan besar tidak bisa ({why}) -> taruhan $2 bebas: hanya taruhan minimal",
                                   free)
            if alt[0] > 0:
                stake, cap, why, min_profit, miss = alt
                limit = "ya"
        if stake <= 0:
            status["reason"] = why
            self.edge_status = status
            self._miss(rs, miss)
            return
        planned = False
        if tier == "balik":
            self._end_plan(rs)               # sisi lama tidak ditambah lagi
        elif limit:
            # Taruhan minimal: paling banyak SATU per market per ronde (pengaman: tidak pernah mengulang
            # $2 di market & ronde yang sama), dan bukan bagian order bertahap.
            self._end_plan(rs)
            if free and self._own_bets(ledger, rs):
                status["reason"] = (f"{self.label} sudah punya taruhan di ronde ini; taruhan minimal hanya "
                                    "sekali per market per ronde")
                self.edge_status = status
                self._miss(rs, "batas")
                rs.edge_done = True
                return
        else:
            stake, cap, why = self._order_piece(rs, view.side, stake, cap, min_profit, mode, tier, why,
                                                st.taruhan_min, ask, fee)
            planned = rs.plan_side == view.side and rs.plan_total > 0
        if stake <= 0:
            status["reason"] = why
            self.edge_status = status
            rs.edge_done = True
            return
        result = trader.execute(view.side, stake, verdict.limit_price, rs.start, rs.end, mode=mode,
                                min_stake=stake if tier == "pasti" else st.taruhan_min, min_profit=min_profit,
                                max_stake=cap)
        if result["status"] not in ("TERKIRIM", "SIMULASI") and rs.plan_filled <= 0:
            self._end_plan(rs)               # potongan pertama tidak terkirim: jangan tinggalkan rencana
            planned = False
        kind = miss_kind(result)
        if trial and kind == "dikirim":
            kind = "uji"
        self._miss(rs, "kecil" if tier == "kecil" and kind == "dikirim" else kind)
        stake = float(result.get("stake") or stake)
        name = ("BALIK ARAH" if tier == "balik" else "EDGE KECIL" if tier == "kecil" else "EDGE PASTI"
                if tier == "pasti" else ("EDGE TAMBAH" if rs.small_done else "EDGE"))
        if trial:
            name = f"UJI {name}"
            why = f"{why}; {trial}"
        head = (f"{name} {self.label} {view.side}: app {ask:.0%} vs model {view.p_raw or view.p_side:.1%} (stres {view.p_stress:.1%}), "
                f"{f'hasil belajar {view.p_side:.1%}, ' if view.p_raw else ''}"
                f"selisih {verdict.edge * 100:+.1f} poin, sisa {left:.0f} dtk, {why}.")
        label = {"TERKIRIM": "🤖 ORDER DIKIRIM", "SIMULASI": "🧪 SIMULASI", "DILEWATI": "⏭ DILEWATI",
                 "GAGAL": "❌ GAGAL"}.get(result["status"], result["status"])
        self.emit("auto", f"{label} {head} {result['reason']}.", result=result, edge=status)
        source = {"kecil": "edge-kecil", "balik": "edge-balik", "pasti": "edge-pasti"}.get(tier, "edge")
        if result["status"] in ("TERKIRIM", "SIMULASI") and result.get("shares"):
            if tier == "kecil":
                rs.small_done, rs.small_side = True, view.side
            elif tier == "balik":
                rs.hedge_done = rs.edge_done = rs.small_done = True
            else:
                rs.edge_done = True
            if tier == "pasti":
                self.certain_bought += 1
            if result["status"] == "SIMULASI":
                self.sim_ledger.add_bet(rs.start, view.side, stake, result["shares"], now=self.clock.now(),
                                        source=(TRIAL_PREFIX if trial else "simulasi-") + source,
                                        asset=self.asset, duration=self.cfg.round_seconds)
            else:
                bet = self.ledger.add_bet(rs.start, view.side, stake, result["shares"], now=self.clock.now(),
                                          source=source, order_id=str(result.get("order_id") or ""),
                                          asset=self.asset, duration=self.cfg.round_seconds)
                now = time.time()
                info = {"side": view.side, "start": rs.start, "end": rs.end, "p": view.p_side,
                        "p_stress": view.p_stress,
                        "edge": verdict.edge, "left": left, "price": view.price, "strike": view.strike,
                        "stake": stake, "quote_price": result.get("price"),
                        "worst_price": result.get("worst_price"), "limit": verdict.limit_price,
                        "slippage_bps": result.get("slippage_bps"), "try": rs.order_retries + 1,
                        "edge_scan": True, "tier": tier, "liquidity": result.get("liquidity"),
                        "plan": planned,
                        "note": result.get("note"),
                        "best_ask": (result.get("book") or {}).get("best_ask")}
                checks.append([bet["id"], result.get("order_id"), now + 90, now + ORDER_POLL, info])
            self.emit("bet", f"{('🧪 Taruhan uji' if trial else '🧪 Simulasi') if result['status'] == 'SIMULASI' else 'Taruhan'}"
                             f"{' kecil' if tier == 'kecil' else ' balik arah' if tier == 'balik' else ' pasti' if tier == 'pasti' else ''} dicatat: "
                             f"{self.label} {view.side} ${stake:,.2f} -> menang jadi ${result['shares']:,.2f}.")
        elif result["status"] == "GAGAL":
            # jangan ulangi order gagal terus-menerus di ronde yang sama
            if tier == "kecil":
                rs.small_done, rs.small_side = True, view.side
            elif tier == "balik":
                rs.hedge_done = True
            else:
                rs.edge_done = True
            if self.telegram is not None and mode == "nyata":
                self.telegram.send(self.telegram.fmt_fail(view.side, rs.start, stake, result["reason"],
                                                          asset=self.asset, duration=self.cfg.round_seconds))

    # ------------------------------------------------------------------ Mode Rutin
    def _routine_scan(self, checks: list) -> None:
        """Satu putaran Mode Rutin (dipanggil tiap detik): jual yang sudah cukup untung (``_sell_scan``), lalu beli
        taruhan tetap begitu ``assess_entries`` lolos. Setelah membeli, di detik-detik terakhir, atau saat berhenti
        karena target/batas harian, harga app tetap dibaca: bahan belajar & adu aturan, tanpa uang."""
        from .autotrade import summarize_book

        trader, rs, e = self.trader, self.current, self.edge
        mode = self.edge_mode()
        status: dict = {"time": time.time(), "mode": mode}
        note = self.mode_note()
        if note:
            status["note"] = note
        self._brake_news(mode)

        def stop(reason: str) -> None:
            status["reason"] = reason
            self.edge_status = status

        if trader is None or mode == "off" or not trader.enabled or not trader.ready:
            return stop("auto-tembak OFF" if trader is not None and not trader.enabled else "tidak aktif")
        if rs is None:
            return
        holding, books = self._sell_scan(rs, checks)
        view, live = self.edge_view, mode == "nyata"
        if view is None or view.round_start != rs.start:
            return
        bought = holding.get(live) or ("sudah membeli di ronde ini" if rs.edge_done else "")
        left = rs.end - self.clock.now()
        side = view.side
        status.update({"side": side, "p": view.p_side, "p_stress": view.p_stress, "left": left})
        if left > e.routine_start or left < e.end_left:
            return stop(bought or f"menunggu jendela beli (sisa <= {e.routine_start:.0f} dtk)")
        blocked = self.official_suspect(rs) or precheck_routine(view, e)
        if blocked:                      # tidak perlu membaca order book (hemat API)
            return stop(bought or blocked)
        rm = trader.market_for_round(rs.start, rs.end)
        token = rm.tokens.get(side) if rm is not None else None
        if rm is None or token is None:
            return stop("market/token ronde ini belum ditemukan")
        raw_book = books.get(side) or trader.api.order_book(rm.vendor, rm.market_id, token)
        # Peluang bergerak ±1 poin per detik: pakai yang terbaru, bukan yang dari sebelum harga app dibaca.
        view, left = self.edge_view, rs.end - self.clock.now()
        if view is None or view.round_start != rs.start or view.side != side:
            return stop(bought or "arah berganti saat membaca harga app")
        book = summarize_book(raw_book, 1.0)
        ask, app = book["best_ask"], app_price(book["best_ask"], book["best_bid"], e)
        ask = ask if ask is not None and 0.0 < ask < 1.0 else None
        market, fee = market_key(self.asset, self.cfg.round_seconds), rm.fee_rate_bps
        q = self.routine.prob(market, view.p_side, app) if app is not None else None
        cheap, verdict = assess_entries(view, ask, q, e, fee,
                                        self.routine.proven(market, q) if q is not None else None)
        if app is not None and q is not None:
            self.routine.see(market, rs.start, side, left, view.p_side, ask, app, q,
                             trial_marks(view, ask, app, q, market, e, fee, verdict.ok and not cheap),
                             self.clock.now())
        if e.strong:                     # aturan "kuat" memakai peluang model, bukan peluang gabungan
            q, app = view.p_side, app if app is not None else ask
            status["p_stress"] = view.p_wild
        if ask is not None and self.learner is not None and view.p_side >= e.min_prob and left <= e.start_left:
            self.learner.see(self.asset, self.cfg.round_seconds, rs.start, side, left, view.p_side, view.p_stress,
                             ask, assess(view, ask, e).ok, self.clock.now())
        # Cara beli yang remnya aktif tetap dicoba, di simulasi, di samping uang asli cara beli yang lain.
        real = live and not self.routine_rests().get(cheap)
        done = "edge_done" if real == live else "trial_done"
        if getattr(rs, done):
            return stop(bought or "simulasi sudah membeli di ronde ini")
        status.update({"ask": ask, "app": app, "q": None if e.strong else q, "edge": verdict.edge, "ok": verdict.ok})
        ledger, how = (self.ledger, "nyata") if real else (self.sim_ledger, "simulasi")
        blocked = self._target_reason(ledger, how)
        if blocked or not verdict.ok:
            return stop(blocked or bought or verdict.reason)
        with (ledger if real else self.routine).shot_lock:
            self._routine_shoot(rs, view, verdict, ask, app, q, left, how, ledger, status, checks, raw_book, cheap,
                                done)

    def _brake_news(self, mode: str) -> None:
        """Kabarkan sekali saat rem Mode Rutin mulai atau lepas (semua market, jadi cukup dari satu engine)."""
        live = self._routine_live()
        if mode == "off" or not live or live[0] is not self:
            return
        rests, known = self.routine_rests(), self._braked
        self._braked = {cheap: bool(why) for cheap, why in rests.items()}
        for cheap, why in rests.items():
            if known is None or known.get(cheap, bool(why)) == bool(why):
                continue
            coins = " + ".join(dict.fromkeys(e.asset for e in live))
            name = coins + (f" ({kind_name(self.edge, cheap)})" if len(rests) > 1 else "")
            self.emit("auto", f"Mode Rutin {name}: {why or 'hasil simulasi pulih, uang asli jalan lagi'}.")
            if self.telegram is not None:
                self.telegram.send(self.telegram.fmt_brake(
                    name, why, self.ledger.summary(self.zone_offset_minutes, now=self.clock.now())))

    def blocked(self, data: dict | None = None) -> dict | None:
        """Yang menahan semua pembelian uang asli sekarang (None = siap membeli), lihat ``ready.blocker``.
        ``data``: isi ``snapshot`` yang sudah dihitung."""
        from .ready import blocker

        auto, edge, acc = ((data["auto"], data["edge"]["settings"], data["account"]) if data is not None else
                           (self.trader.status() if self.trader is not None else None, self.edge.to_dict(),
                            self.account()))
        rests = self.routine_rests() if self.edge.routine_mode and self._routine_live() else {}
        return blocker(auto, edge, acc, rest_text(rests, self.edge) if rests and all(rests.values()) else "",
                       any(e._live_allowed() for e in self.peers or [self]))

    def _idle_watch(self) -> None:
        """Uang asli diizinkan tetapi tidak bisa membeli (tombol OFF, API putus, saldo kurang) selama ``IDLE_AFTER``:
        kabarkan sekali lewat Telegram, lalu sekali lagi begitu bot siap membeli."""
        from .ready import IDLE_AFTER, IDLE_CODES

        now = time.time()
        if now < self._idle_next:
            return
        self._idle_next = now + 15.0
        block = self.blocked()
        code = block["code"] if block is not None else ""
        if code != self._idle[0]:
            told = self._idle[2] and code in IDLE_CODES       # sebabnya berganti: cukup satu kabar
            if self._idle[2] and not code:
                self.emit("auto", "Bot siap membeli lagi pakai uang asli.")
                if self.telegram is not None:
                    self.telegram.send(self.telegram.fmt_idle(None))
            self._idle = (code, now, bool(told))
        elif block is not None and code in IDLE_CODES and not self._idle[2] and now - self._idle[1] >= IDLE_AFTER:
            self._idle = (code, self._idle[1], True)
            self.emit("warning", f"Bot TIDAK membeli pakai uang asli: {block['why']}. {block['fix']}.")
            if self.telegram is not None:
                self.telegram.send(self.telegram.fmt_idle(block))

    # ------------------------------------------------------------------ jual cepat
    def _sell_scan(self, rs: RoundState, checks: list) -> tuple[dict[bool, str], dict[str, dict]]:
        """Jual cepat (BOT_JUAL_UNTUNG), tiap detik: hitung berapa yang diterima bila lembar yang dipegang di ronde ini
        dijual sekarang ke pembeli di app, dan jual begitu untung bersihnya mencapai targetnya. Tetap jalan saat rem,
        batas rugi, atau target harian menahan pembelian baru.
        -> (keterangan posisi di uang asli (True) / simulasi (False), order book yang sudah dibaca per sisi)."""
        from .autotrade import floor_shares, sale_value

        trader, notes, books = self.trader, {}, {}
        assert trader is not None
        held = {(real, bet["id"]): bet for real, ledger in ((True, self.ledger), (False, self.sim_ledger))
                if not real or self._live_allowed()
                for bet in ledger.held(rs.start, self.asset, self.cfg.round_seconds) if sale_goal(bet) > 0}
        self._sales = {key: self._sales.get(key, {}) for key in held}
        rm = trader.market_for_round(rs.start, rs.end) if held else None
        for (real, bet_id), bet in held.items():
            side, goal, sale = bet["sisi"], sale_goal(bet), self._sales[real, bet_id]
            left = rs.end - self.clock.now()
            name = f"memegang {'▲' if side == NAIK else '▼'} {side}"
            token = rm.tokens.get(side) if rm is not None else None
            if real and (bet.get("order_jual") or any(item[0] == bet_id for item in checks)):
                notes[real] = f"{name}: menunggu order {'jual' if bet.get('order_jual') else 'beli'} terisi"
                continue
            if rm is None or token is None or sale.get("stop") or (left < self.edge.sell_end and "order" not in sale):
                notes[real] = f"{name}: {sale.get('stop') or 'ditahan sampai ronde selesai'}"
                continue
            shares = self._sale_shares(bet, sale, token) if real else floor_shares(shares_of(bet))
            if shares is None:           # sudah dijual sendiri lewat app
                continue
            if side not in books:
                books[side] = trader.api.order_book(rm.vendor, rm.market_id, token)
            value, _ = sale_value(books[side], shares, rm.fee_rate_bps)
            gain = value / bet["jumlah"] - 1 if value is not None else None
            notes[real] = (f"{name}: {'belum ada pembeli' if gain is None else f'sekarang {gain:+.1%}'}, dijual begitu "
                           f"≥ +{goal * 100:g}%")
            enough = gain is not None and gain >= goal - 1e-9
            # Pergerakan 2 sen setelah harganya dilihat masih diterima, tetapi untungnya tidak pernah kurang dari
            # separuh targetnya.
            floor = max(bet["jumlah"] * (1 + goal / 2), (value or 0.0) - self.edge.sell_slip * shares)
            if not real:
                self._sell_sim(bet, sale, value, floor, enough)
            elif enough and time.time() >= sale.get("next", 0.0):
                self._sell_real(rs, bet, sale, shares, floor, books[side], left, checks)
        return notes, books

    def _sale_shares(self, bet: dict, sale: dict, token: str) -> float | None:
        """Lembar yang dijual: yang tercatat di pembelian ini, paling banyak yang ada di wallet. Lembar lain di wallet
        (mis. dibeli sendiri lewat app di market yang sama) tidak ikut dijual. None: pengguna sudah menjualnya sendiri
        lewat app, dan taruhannya baru saja dicatat terjual."""
        from .autotrade import floor_shares

        trader, own = self.trader, shares_of(bet)
        assert trader is not None
        if time.time() >= sale.get("read", 0.0):
            held = trader.held_shares(token)
            if held is not None and held >= own * 0.5:
                sale["held"] = held
            elif held is not None and self._sold_by_hand(bet):
                return None
            # Belum terlihat di wallet: pembeliannya baru saja, API-nya menyusul beberapa detik kemudian.
            sale["read"] = time.time() + (HELD_EVERY if "held" in sale else 3.0)
        return floor_shares(min(own, sale.get("held", own)))

    def _fee_bps(self, start: int) -> float | None:
        """Tarif biaya market ronde itu (None = belum dikenal, mis. baru di-restart: dianggap 2%)."""
        rm = self.trader.markets.get(start) if self.trader is not None else None
        return rm.fee_rate_bps if rm is not None else None

    def _sold_by_hand(self, bet: dict) -> bool:
        """Lembarnya tidak ada lagi di wallet: dijual sendiri lewat app? Bila ada order jualnya, catat terjual."""
        from .autotrade import floor_shares, net_proceeds

        trader, shares = self.trader, floor_shares(shares_of(bet))
        assert trader is not None
        status = trader.find_sale(bet["sisi"], shares, bet["ronde_mulai_epoch"], bet["waktu"])
        if status is None or not status["usdt"] or not status["shares"]:
            return False
        got = net_proceeds(status["usdt"], status["shares"], status["usdt"], self._fee_bps(bet["ronde_mulai_epoch"]))
        self._sold(bet, got, real=True, order_id=str(status.get("order_id") or "") or None, by_hand=True)
        return True

    def _sell_sim(self, bet: dict, sale: dict, value: float | None, floor: float, enough: bool) -> None:
        """Simulasi: terisi di harga ``SIM_FILL`` detik setelah diputuskan (jeda order asli), bila masih di atas batas."""
        now = self.clock.now()
        order = sale.get("order")
        if order is not None:
            if now - order[0] >= SIM_FILL:
                del sale["order"]
                if value is not None and value >= order[1]:
                    self._sold(bet, value, real=False)
                else:
                    sale["next"] = now + 2.0
        elif enough and now >= bet["waktu"] + SIM_HOLD and now >= sale.get("next", 0.0):
            sale["order"] = (now, floor)

    def _sell_real(self, rs: RoundState, bet: dict, sale: dict, shares: float, floor: float, raw_book: dict,
                   left: float, checks: list) -> None:
        """Kirim order jual uang asli. Id ordernya disimpan di buku taruhan, supaya bot yang di-restart di tengah
        penjualan tidak menjual dua kali atau menilai taruhannya dari harga akhir ronde."""
        trader, side = self.trader, bet["sisi"]
        assert trader is not None
        since = self.clock.now() - 5
        result = trader.sell(side, shares, floor, rs.start, rs.end, raw_book,
                             before_send=lambda: self.ledger.mark_sale(bet["id"], SELLING))
        sent, now = result["status"] in ("TERKIRIM", "TIDAK JELAS"), time.time()
        self.ledger.mark_sale(bet["id"], str(result.get("order_id") or SELLING) if sent else None)
        if sent:
            info = {"sale": True, "side": side, "start": rs.start, "end": rs.end, "left": left, "since": since,
                    "shares": result["shares"], "held": sale.get("held", shares), "expected": result["expected"],
                    "quote_price": result["price"], "worst_price": (result["worst"] or 0.0) / result["shares"],
                    "limit": floor / result["shares"], "slippage_bps": result["slippage_bps"],
                    "try": sale.get("tries", 0) + 1, "note": result.get("note")}
            checks.append([bet["id"], result.get("order_id"), now + SALE_WAIT, now + ORDER_POLL, info])
            self.emit("auto", f"🤖 ORDER JUAL {self.label} {side}, dibeli ${bet['jumlah']:,.2f}: {result['reason']}.",
                      result=result)
        elif result["status"] == "GAGAL":
            self._sale_failed(bet, result["reason"], result["too_small"])

    def _sale_failed(self, bet: dict, reason: str, too_small: bool = False) -> None:
        """Order jual ditolak / tidak terisi (lembarnya masih ada): dicoba lagi, paling banyak ``SALE_TRIES`` kali.
        Jumlahnya terlalu kecil untuk Binance: percuma diulang, ditahan sampai ronde selesai."""
        sale = self._sales.setdefault((True, bet["id"]), {})
        sale["tries"], sale["next"] = sale.get("tries", 0) + 1, time.time() + 2.0
        sale["read"] = 0.0               # mungkin sudah dijual sendiri lewat app: baca lagi isi wallet
        final = too_small or sale["tries"] >= SALE_TRIES
        if final:
            sale["stop"] = ("terlalu kecil untuk dijual di Binance" if too_small else
                            f"order jual gagal {sale['tries']}x") + ", ditahan sampai ronde selesai"
        over = self.clock.now() >= bet_end(bet) - self.edge.sell_end
        self.emit("warning", f"Order jual {self.label} #{bet['id']} {bet['sisi']} gagal: {reason}. "
                             + ("Ditahan sampai ronde selesai." if final or over else "Dicoba lagi."))
        if final and self.telegram is not None and time.time() - self._fail_told >= 3600:
            self._fail_told = time.time()
            self.telegram.send(self.telegram.fmt_fail(bet["sisi"], bet["ronde_mulai_epoch"], bet["jumlah"], reason,
                                                      asset=self.asset, duration=self.cfg.round_seconds, sale=True))

    def _check_sale(self, item: list, checks: list) -> None:
        """Hasil satu order jual. Belum jelas setelah ``SALE_WAIT`` detik (jawaban Binance terputus, atau bot
        di-restart): dicari di riwayat order, lalu dilihat apakah lembarnya masih ada di wallet."""
        from .autotrade import AutoTradeError, net_proceeds

        trader = self.trader
        assert trader is not None
        bet_id, order_id, deadline, _, info = item
        bet, now = self.ledger.get(bet_id), time.time()
        if bet is None or bet["status"] != OPEN:             # dihapus lewat dashboard
            checks.remove(item)
            return
        late, start = now > deadline, bet["ronde_mulai_epoch"]
        status, state = None, ""
        try:
            status = trader.order_status(str(order_id)) if order_id else None
            if status is None and (late or not order_id):
                status = trader.find_sale(bet["sisi"], info["shares"], start, info["since"])
            state = status["state"] if status else ""
            if late and not state:
                state = self._sale_by_wallet(bet, info)
        except AutoTradeError as exc:
            trader.last_error = str(exc)
        if state not in ("TERISI", "GAGAL"):
            if now <= deadline + SALE_GIVE_UP:
                item[3] = now + (10.0 if late else ORDER_POLL)
                return
            state = "TIDAK JELAS"
        checks.remove(item)
        usdt, shares = (status or {}).get("usdt"), (status or {}).get("shares")
        got = info["expected"] or bet["jumlah"] * (1 + sale_goal(bet))
        if state == "TERISI" and usdt and shares:
            got = net_proceeds(usdt, shares, got * shares / info["shares"], self._fee_bps(start))
        self._log_order(info, {**bet, "jumlah": round(got, 2)}, order_id, state, status)
        if state == "TERISI":
            self._sold(bet, got, real=True, order_id=str(order_id or (status or {}).get("order_id") or "") or None)
            return
        self.ledger.mark_sale(bet_id, None)
        self._sale_failed(bet, "tidak terisi (harganya bergerak sebelum order sampai)" if state == "GAGAL" else
                          "statusnya tidak jelas, cek riwayat order di app", too_small=False)
        self._settle_late(start)

    def _sale_by_wallet(self, bet: dict, info: dict) -> str:
        """Order jualnya tidak ada di riwayat. Ronde masih berjalan: lihat apakah lembarnya masih di wallet. Ronde
        sudah selesai: lembarnya bisa hilang karena diklaim, jadi pegangannya riwayat order (tidak ada = tidak
        terjual)."""
        trader, rm = self.trader, self.trader.markets.get(bet["ronde_mulai_epoch"]) if self.trader else None
        token = rm.tokens.get(bet["sisi"]) if rm is not None else None
        if trader is None or token is None or self.clock.now() >= info["end"]:
            return "GAGAL"
        held, before = trader.held_shares(token), info.get("held") or info["shares"]
        return "" if held is None else "GAGAL" if held > before - info["shares"] * 0.5 else "TERISI"

    def _sold(self, bet: dict, proceeds: float, real: bool, order_id: str | None = None,
              by_hand: bool = False) -> None:
        """Catat penjualan. Koin ini boleh dibeli lagi di waktu selesai yang sama (lihat ``_routine_shoot``)."""
        ledger = self.ledger if real else self.sim_ledger
        done, rs = ledger.sell_bet(bet["id"], proceeds, now=self.clock.now(), order_id=order_id), self.current
        if done is None:
            return
        if rs is not None and rs.start == done["ronde_mulai_epoch"]:
            rs.edge_done = rs.trial_done = False
            rs.order_retries = 0
        self.emit("bet", f"{'Taruhan' if real else '🧪 Simulasi'} {self.label} {done['sisi']} ${done['jumlah']:,.2f} -> "
                         f"DIJUAL ${done['hasil_jual']:,.2f} ({'+' if done['pnl'] >= 0 else '-'}${abs(done['pnl']):,.2f}) "
                         + ("lewat app." if by_hand else
                            f"{done['waktu_jual'] - done['waktu']:.0f} detik setelah dibeli."), bet=done,
                  ledger="nyata" if real else "simulasi")
        if real and self.telegram is not None and not self.edge.routine_digest:
            self.telegram.send(self.telegram.fmt_sell(
                done, self.ledger.summary(self.zone_offset_minutes, now=self.clock.now())))

    def _resume_sales(self, checks: list) -> None:
        """Bot mati saat order jual sedang dikirim: periksa lagi hasilnya (lihat ``_check_sale``)."""
        from .autotrade import floor_shares

        with self.ledger.lock:
            bets = [dict(b) for b in self.ledger.bets if b["status"] == OPEN and b.get("order_jual")
                    and (b.get("aset") or "BTC") == self.asset
                    and int(b.get("durasi") or 300) == self.cfg.round_seconds]
        for bet in bets:
            info = {"sale": True, "side": bet["sisi"], "start": bet["ronde_mulai_epoch"], "end": bet_end(bet),
                    "since": bet["waktu"], "shares": floor_shares(shares_of(bet)), "expected": None}
            order_id = None if bet["order_jual"] == SELLING else bet["order_jual"]
            checks.append([bet["id"], order_id, time.time() + SALE_WAIT, 0.0, info])

    def _settle_late(self, start: int) -> None:
        """Order jualnya ternyata tidak terisi: bila rondenya sudah dinilai, nilai taruhannya sekarang."""
        with self.lock:
            row = next((h for h in self.history if h["start"] == start), None)
            waiting = any(rs is not None and rs.start == start for rs in (self.current, *self.pending))
        if row is not None:
            self._settle_bets(start, row["strike"], row["final"])
        elif not waiting:
            self._settle_old_bets(int(self.clock.now()))

    def _coin_bets(self, end: int, real: bool) -> list[dict]:
        """Taruhan koin ini (semua durasi) yang selesai di ``end``: harga akhirnya sama, jadi cukup satu. Market 1 jam
        membeli lebih awal; pembeliannya tidak menutup jatah 5m/15m."""
        ledgers = [self.ledger] if real else [e.sim_ledger for e in self.peers if e.asset == self.asset]
        return [b for ledger in ledgers for b in ledger.bets_ending_at(end) if b.get("aset", "BTC") == self.asset
                and (is_candle(self.cfg.round_seconds) or not is_candle(int(b.get("durasi") or 300)))]

    def _routine_shoot(self, rs: RoundState, view: EdgeView, verdict, ask: float, app: float, q: float,
                       left: float, mode: str, ledger: Ledger, status: dict, checks: list, raw_book,
                       cheap: bool, done: str) -> None:
        """Kirim satu taruhan Mode Rutin. Jumlahnya tetap: bila tidak cukup, dilewati, tidak dikecilkan. ``done``: nama
        penanda di ``rs`` bahwa jalur ini (uang asli / simulasi) sudah membeli di ronde ini."""
        trader, e, st = self.trader, self.edge, ledger.settings
        assert trader is not None
        acc = ledger.summary(self.zone_offset_minutes, now=self.clock.now())
        stake = round(min(e.routine_stake, st.taruhan_maks), 2)
        reason, kind = "", "ukuran"
        taken = self._coin_bets(rs.end, mode == "nyata")
        kept = [b for b in taken if b["status"] != SOLD]
        if any(b["ronde_mulai_epoch"] == rs.start for b in kept):       # mis. bot di-restart di tengah ronde
            setattr(rs, done, True)
            reason, kind = "sudah membeli di ronde ini", "batas"
        elif kept:
            names = ", ".join(sorted({tf_of(int(b.get("durasi") or 300)) for b in kept}))
            reason, kind = (f"{self.asset} sudah membeli di market {names} yang selesai di waktu yang sama "
                            "(harga akhirnya sama)"), "batas"
        elif len(taken) >= e.routine_again:
            reason, kind = f"{self.asset} sudah {len(taken)}x membeli & menjual di waktu selesai ini", "batas"
        elif taken and self.clock.now() < max(b["waktu_jual"] or 0.0 for b in taken) + SALE_PAUSE:
            reason, kind = "baru saja menjual, tunggu beberapa detik", "batas"
        elif st.batas_rugi_harian > 0 and acc["loss_room_today"] < stake:
            reason = (f"sisa batas rugi harian ${acc['loss_room_today']:,.2f} < taruhan ${stake:,.2f}: "
                      "berhenti beli sampai besok")
        elif acc["available"] < stake:
            reason = f"saldo ${acc['available']:,.2f} < taruhan ${stake:,.2f}"
        if reason:
            status.update({"reason": reason, "ok": False})
            self.edge_status = status
            self._miss(rs, kind)
            return

        def still_good() -> str:
            """Dicek tepat sebelum order dikirim (membaca harga & meminta quote perlu ±1 detik)."""
            now = self.edge_view
            if now is None or now.round_start != rs.start:
                return "ronde berganti sebelum order dikirim"
            p = now.p_side if now.side == view.side else 1.0 - now.p_side
            # Aturan "kuat": peluangnya sudah jauh di atas harga, jadi baru batal bila tidak lagi di atas harga itu
            # (di uji, batal saat turun 3 poin membuang seperempat untungnya).
            if p < (ask if e.strong else view.p_side - e.routine_drop):
                return f"peluang turun {view.p_side:.1%} -> {p:.1%} sebelum order dikirim"
            return ""

        result = trader.execute(view.side, stake, verdict.limit_price, rs.start, rs.end, mode=mode,
                                min_stake=stake, max_stake=stake, guard=still_good, raw_book=raw_book)
        fresh = self._miss(rs, miss_kind(result))
        status["reason"] = verdict.reason if result["status"] in ("TERKIRIM", "SIMULASI") else result["reason"]
        self.edge_status = status
        if result["status"] != "DILEWATI" or fresh:      # dicoba lagi tiap detik: kabarkan sekali saja
            label = {"TERKIRIM": "🤖 ORDER DIKIRIM", "SIMULASI": "🧪 SIMULASI", "DILEWATI": "⏭ DILEWATI",
                     "GAGAL": "❌ GAGAL"}.get(result["status"], result["status"])
            self.emit("auto", f"{label} RUTIN {self.label} {view.side} ${stake:,.2f}: {verdict.reason}, sisa "
                              f"{left:.0f} dtk. {result['reason']}.", result=result, edge=status)
        if result["status"] == "DILEWATI":
            return
        setattr(rs, done, True)
        if result["status"] == "GAGAL" or not result.get("shares"):
            self._routine_failed(view.side, rs.start, stake, result["reason"], mode)
            return
        now, real = self.clock.now(), result["status"] == "TERKIRIM"
        row = self.routine.order(market_key(self.asset, self.cfg.round_seconds), rs.start, view.side, left,
                                 view.p_side, ask, app, q, "asli" if real else "simulasi", now, learn=not e.strong)
        bet = ledger.add_bet(rs.start, view.side, stake, result["shares"], now=now,
                             source=("" if real else "simulasi-") + rule_source(e, cheap),
                             order_id=str(result.get("order_id") or "") or None, asset=self.asset,
                             duration=self.cfg.round_seconds)
        self.emit("bet", f"{'Taruhan' if real else '🧪 Simulasi'} rutin dicatat: {self.label} {view.side} "
                         f"${stake:,.2f} -> menang jadi ${result['shares']:,.2f}.")
        if real:
            info = {"side": view.side, "start": rs.start, "end": rs.end, "p": q, "edge": verdict.edge,
                    "left": left, "price": view.price, "strike": view.strike, "stake": stake,
                    "quote_price": result.get("price"), "worst_price": result.get("worst_price"),
                    "limit": verdict.limit_price, "slippage_bps": result.get("slippage_bps"),
                    "try": rs.order_retries + 1, "edge_scan": True, "tier": "rutin", "cheap": cheap, "row": row,
                    "liquidity": result.get("liquidity"), "note": result.get("note"),
                    "best_ask": (result.get("book") or {}).get("best_ask")}
            wall = time.time()
            checks.append([bet["id"], result.get("order_id"), wall + 90, wall + ORDER_POLL, info])

    def _routine_failed(self, side: str, start: int, stake: float, reason: str, mode: str) -> None:
        """Order uang asli Mode Rutin ditolak API: paling banyak satu kabar per jam, supaya masalah seperti
        saldo habis tetap ketahuan tanpa pesan di setiap ronde."""
        if self.telegram is None or mode != "nyata" or time.time() - self._fail_told < 3600:
            return
        self._fail_told = time.time()
        self.telegram.send(self.telegram.fmt_fail(side, start, stake, reason, asset=self.asset,
                                                  duration=self.cfg.round_seconds))

    def _routine_digest(self) -> None:
        """Telegram ringkas: satu pesan per jam berisi taruhan uang asli Mode Rutin jam itu (semua koin)."""
        now = self.clock.now()
        hour = int(now // 3600)
        if self._digest_hour is None:
            self._digest_hour = hour - 1 if now % 3600 < 120 else hour
        # Ronde terakhir jam lalu selesai tepat di jam ini; hasil resminya ditunggu 2 menit.
        if now < (self._digest_hour + 1) * 3600 + 120:
            return
        since, until = self._digest_hour * 3600, hour * 3600
        self._digest_hour = hour
        tg = self.telegram
        if tg is None or not (self.edge.routine_mode and self.edge.routine_digest):
            return
        with self.ledger.lock:
            bets = [dict(b) for b in self.ledger.bets[-1000:]
                    if is_routine(b) and since <= b["ronde_mulai_epoch"] < until]
        failed = self.routine.failed(since, until)
        if bets or failed:
            tg.send(tg.fmt_routine(bets, failed, since, until,
                                   self.ledger.summary(self.zone_offset_minutes, now=now)))

    def _target_reason(self, ledger: Ledger, mode: str) -> str:
        """Target untung harian tercapai: amankan, berhenti beli uang asli sampai besok ("" = belum)."""
        if mode == "nyata" and not self.edge.target_continue and ledger.settings.target_harian > 0:
            today = ledger.pnl_today(self.zone_offset_minutes, now=self.clock.now())
            if today >= ledger.settings.target_harian:
                return (f"🎯 target harian ${ledger.settings.target_harian:,.2f} tercapai "
                        f"(hari ini +${today:,.2f}): berhenti beli sampai besok")
        return ""

    def _pause_reason(self, ledger: Ledger, mode: str) -> str:
        """Alasan tidak membuka taruhan BARU: target harian tercapai atau jeda setelah kalah ("" = boleh)."""
        reached = self._target_reason(ledger, mode)
        if reached:
            return reached
        # Kalah BESAR: jeda bersama semua market (satu dompet). Kalah taruhan kecil/minimal: hanya aset
        # itu yang dijeda, market lain tetap jalan.
        cool = ledger.last_loss + self.edge.cooldown_after_loss - time.time()
        if cool > 0:
            return f"jeda setelah kalah besar, {cool / 60:.0f} menit lagi (semua market)"
        now, pause = time.time(), self.edge.cooldown_after_loss
        cool = ledger.last_loss_asset.get(self.asset, 0.0) + pause - now
        if not self.edge.min_free:       # tanpa taruhan $2 bebas: kalah $2 juga menjeda seluruh aset
            cool = max([cool] + [t + pause - now for (a, _), t in list(ledger.last_loss_market.items())
                                 if a == self.asset])
        if cool > 0:
            return (f"jeda {self.asset} setelah kalah taruhan kecil, {cool / 60:.0f} menit lagi "
                    "(market lain tetap jalan)")
        cool = ledger.last_loss_market.get((self.asset, self.cfg.round_seconds), 0.0) + pause - now
        if self.edge.min_free and cool > 0:
            return (f"jeda {self.label} setelah kalah taruhan $2, {cool / 60:.0f} menit lagi "
                    f"(market lain, termasuk {self.asset} durasi lain, tetap jalan)")
        return ""

    def _held_against(self, ledger: Ledger, rs: RoundState, side: str, checks: list) -> float:
        """Jumlah taruhan TERBUKA market ini di ronde ini pada sisi lawan ``side`` (kandidat balik arah).

        0 bila balik arah mati / sudah dilakukan, atau order sebelumnya di ronde ini belum jelas statusnya."""
        if not self.edge.hedge_enabled or rs.hedge_done:
            return 0.0
        held = round(sum(float(b["jumlah"]) for b in self._own_bets(ledger, rs)
                         if b["status"] == OPEN and b["sisi"] != side), 2)
        if held <= 0:
            return 0.0
        if any(len(item) > 4 and (item[4] or {}).get("start") == rs.start for item in checks):
            return 0.0                   # tunggu order sebelumnya TERISI/GAGAL dulu
        return held

    def _hedge_size(self, rs: RoundState, view: EdgeView, ask: float, acc: dict, st, liquidity,
                    held: float) -> tuple[float, float, str, float, str]:
        """Ukuran balik arah: 1/4 Kelly sisi lawan, paling besar hedge_max_ratio x posisi terbuka.

        Tidak memakai batas rugi harian: hasil dua sisi di ronde yang sama saling meniadakan, jadi rugi
        terburuk tidak bertambah (maks. sebesar posisi lama). Tanpa syarat untung minimal: tujuannya
        memangkas rugi, dan selisih >= 3 poin dari model sudah menutup biaya."""
        stake, why = kelly_stake(view.p_side, ask, acc["available"], self.edge, st.taruhan_min,
                                 st.taruhan_maks, None, liquidity)
        if stake <= 0:
            return 0.0, 0.0, f"balik arah: {why}", 0.0, "ukuran"
        cap = min(held * self.edge.hedge_max_ratio, st.taruhan_maks, acc["available"],
                  liquidity * 0.9 if liquidity is not None else math.inf)
        if rs.fail_stake:
            cap = min(cap, max(st.taruhan_min, round(rs.fail_stake * RETRY_SHRINK, 2)))
        cap = math.floor(cap * 100) / 100
        if cap < st.taruhan_min:
            return 0.0, cap, (f"balik arah: hanya ${cap:,.2f} bisa dibeli (posisi/saldo/likuiditas), di bawah "
                              f"taruhan minimal ${st.taruhan_min:,.2f}"), 0.0, "ukuran"
        stake = min(max(stake, st.taruhan_min), cap)
        why = (f"balik arah: posisi {other_side(view.side)} ${held:,.2f} terbuka, harga berbalik; {why}, "
               f"maks sebesar posisi -> ${stake:,.2f}")
        return stake, cap, why, 0.0, ""

    def _note_certain(self, start: int, view: EdgeView, ask: float | None, ok: bool) -> None:
        """Catat momen pasti ronde ini: harga jual termurah yang terlihat & apakah lolos syarat beli."""
        p = self.edge.certain_prob
        if view.p_side < p or view.p_stress < p:
            return
        r = self.certain_rounds.setdefault(start, {"ask": None, "ok": False})
        if ask is not None and (r["ask"] is None or ask < r["ask"]):
            r["ask"] = ask
        r["ok"] = r["ok"] or ok
        if len(self.certain_rounds) > 600:
            for old in sorted(self.certain_rounds)[:100]:
                del self.certain_rounds[old]

    def certain_info(self) -> dict | None:
        """Ringkasan momen pasti sejak bot menyala (untuk btc5m-live & dashboard)."""
        if not self.edge.certain_mode or not self.certain_rounds:
            return None
        rounds = list(self.certain_rounds.values())
        asks = sorted(r["ask"] for r in rounds if r["ask"] is not None)
        return {"rounds": len(rounds), "ok": sum(1 for r in rounds if r["ok"]), "bought": self.certain_bought,
                "no_seller": sum(1 for r in rounds if r["ask"] is None),
                "median": asks[len(asks) // 2] if asks else None, "min": asks[0] if asks else None}

    def _certain_size(self, ask: float, acc: dict, st, liquidity, fee: float) -> tuple[float, float, str, float, str]:
        """Mode pasti: taruhan TETAP (BOT_PASTI_TARUHAN, bawaan taruhan maks akun). Tidak pernah
        dikecilkan: saldo/sisa batas rugi harian/likuiditas kurang -> dilewati. Untung bila menang harus
        >= BOT_PASTI_UNTUNG_MIN (setelah perkiraan biaya)."""
        e = self.edge
        stake = round(e.certain_stake or st.taruhan_maks, 2)
        min_profit = e.certain_min_profit
        if st.batas_rugi_harian > 0 and acc["loss_room_today"] < stake - 0.005:
            return 0.0, 0.0, (f"sisa batas rugi harian ${max(acc['loss_room_today'], 0.0):,.2f} < taruhan tetap "
                              f"${stake:,.2f} (rugi hari ini/posisi terbuka)"), min_profit, "ukuran"
        if acc["available"] < stake - 0.005:
            return 0.0, 0.0, f"saldo ${acc['available']:,.2f} < taruhan tetap ${stake:,.2f}", min_profit, "ukuran"
        if liquidity is not None and liquidity < stake:
            return 0.0, 0.0, (f"likuiditas di harga layak hanya ${liquidity:,.2f} < taruhan tetap ${stake:,.2f}"), \
                min_profit, "likuiditas"
        ok, note = profit_stake(stake, ask, min_profit, stake, fee_bps=fee)
        if ok <= 0:
            return 0.0, stake, note or "untung bila menang terlalu kecil", min_profit, "untung"
        win = stake / ask - stake if ask > 0 else 0.0
        return stake, stake, f"taruhan tetap ${stake:,.2f} (untung bila menang ±${win:,.2f})", min_profit, ""

    def _stake_size(self, rs: RoundState, view: EdgeView, tier: str, ask: float, acc: dict, st, liquidity,
                    fee: float, limit: str, free: bool) -> tuple[float, float, str, float, str]:
        """Ukuran taruhan Edge scan -> (taruhan, batas atas, alasan, untung minimal, jenis gagal).

        ``limit`` (teks alasan) = hanya taruhan minimal: rapor aset/market, atau batas per waktu selesai.
        ``free`` = taruhan $2 bebas: taruhan minimal memakai sisa batas rugi dari rugi yang sudah terjadi
        saja (posisi terbuka tidak dihitung); taruhan besar tidak menghitung taruhan $2 yang terbuka."""
        if st.batas_rugi_harian <= 0:
            loss_room = None
        elif free:
            loss_room = acc["loss_room_min"] if limit else acc["loss_room_big"]
        else:
            loss_room = acc["loss_room_today"]
        if tier == "kecil":
            stake, why = small_stake(st.taruhan_min, acc["available"], loss_room, liquidity)
        else:
            stake, why = kelly_stake(view.p_side, ask, acc["available"], self.edge, st.taruhan_min,
                                     st.taruhan_maks, loss_room, liquidity)
        if stake <= 0:
            return 0.0, 0.0, why, st.untung_min, "ukuran"
        # Mode "Seimbang" (bawaan): taruhan normal (selisih >= 3 poin) memakai 1/4 Kelly sampai taruhan
        # maks. Batas "hanya saat pasti" dipakai untuk tembakan kecil, atau untuk semua bila
        # BOT_HANYA_PASTI=ya.
        if tier == "kecil" or self.edge.sure_only:
            sure = sure_cap(view.p_stress, st.taruhan_min, st.taruhan_maks, self.edge)
        else:
            sure = st.taruhan_maks
        min_profit = st.untung_min
        if limit:
            # Hanya taruhan minimal ($2): syarat untungnya diturunkan (taruhan $2 tidak bisa untung $2)
            # supaya market itu masih bisa membeli dan rekornya bisa pulih.
            sure = st.taruhan_min
            min_profit = min(min_profit, RECORD_MIN_PROFIT)
        if stake > sure:
            stake = max(sure, st.taruhan_min)
            why = f"{why}; " + (limit or f"arah belum pasti (uji stres {view.p_stress:.1%}) -> maks ${stake:,.2f}")
        elif limit and limit not in why:
            why = f"{why}; {limit}"
        cap = min(st.taruhan_maks, max(sure, st.taruhan_min), acc["available"],
                  loss_room if loss_room is not None else math.inf,
                  liquidity * 0.9 if liquidity is not None else math.inf)
        if rs.fail_stake:
            # Order sebelumnya di ronde ini FAILED: order book berubah sebelum order FOK dieksekusi.
            # Coba lagi lebih kecil (60%) supaya masih muat di likuiditas yang tersisa.
            cap = min(cap, max(st.taruhan_min, round(rs.fail_stake * RETRY_SHRINK, 2)))
            if stake > cap:
                stake = cap
                why = f"{why}; percobaan ulang lebih kecil ${cap:,.2f}"
        stake, note = profit_stake(stake, ask, min_profit, cap, fee_bps=fee)
        if stake <= 0:
            return 0.0, cap, note or why, min_profit, "untung"
        if note:
            why = f"{why}, {note}"
        return stake, cap, why, min_profit, ""

    def _miss(self, rs: RoundState, kind: str) -> bool:
        """Catat hasil satu peluang yang lolos model: sekali per ronde per jenis (True = baru dicatat)."""
        key = (rs.start, kind)
        if key in self._miss_seen:
            return False
        self._miss_seen.add(key)
        self.edge_misses[kind] = self.edge_misses.get(kind, 0) + 1
        if len(self._miss_seen) > 500:
            self._miss_seen = {k for k in self._miss_seen if k[0] >= rs.start - 6 * 3600}
        return True

    def _auto_execute(self, rs: RoundState, side: str, stake: float, max_price: float,
                      checks: list) -> None:
        trader = self.trader
        assert trader is not None
        if rs.cancelled:
            self.emit("auto", "Auto-tembak dibatalkan: sinyal sudah BATAL.", result=None)
            return
        if self.clock.now() > rs.end - 1.0:
            self.emit("auto", "Auto-tembak dilewati: waktu ronde habis.", result=None)
            return
        if rs.strike_api is None and rs.strike_check == "beda":
            self.emit("auto", "Auto-tembak dilewati: sumber harga target berbeda dan target resmi "
                              "API belum tersedia.", result=None)
            return
        result = trader.execute(side, stake, max_price, rs.start, rs.end)
        stake = float(result.get("stake") or stake)
        label = {"TERKIRIM": "🤖 ORDER DIKIRIM", "SIMULASI": "🧪 SIMULASI", "DILEWATI": "⏭ DILEWATI",
                 "GAGAL": "❌ GAGAL"}.get(result["status"], result["status"])
        price = f" harga ±{result['price']:.2%}" if result.get("price") else ""
        liq = (f" Likuiditas <= batas: ${result['liquidity']:,.2f}." if result.get("liquidity") is not None else "")
        self.emit("auto", f"{label}: {side} ${stake:,.2f}{price}. {result['reason']}.{liq}", result=result)
        if result["status"] == "TERKIRIM" and result.get("shares"):
            bet = self.ledger.add_bet(rs.start, side, stake, result["shares"], now=self.clock.now(),
                                      source="otomatis", order_id=str(result.get("order_id") or ""),
                                      asset=self.asset, duration=self.cfg.round_seconds)
            now = time.time()
            info = {"side": side, "start": rs.start, "end": rs.end,
                    "p": rs.signal.prob if rs.signal else None, "edge": None,
                    "left": rs.end - self.clock.now(), "price": rs.signal_price, "strike": rs.strike,
                    "stake": stake, "quote_price": result.get("price"),
                    "worst_price": result.get("worst_price"), "limit": max_price,
                    "slippage_bps": result.get("slippage_bps"), "try": 1,
                    "liquidity": result.get("liquidity"), "best_ask": (result.get("book") or {}).get("best_ask")}
            checks.append([bet["id"], result.get("order_id"), now + 90, now + ORDER_POLL, info])
            self.emit("bet", f"Taruhan otomatis dicatat: {side} ${stake:,.2f} -> menang jadi "
                             f"${result['shares']:,.2f}.", bet=bet)

    def _check_order(self, item: list, checks: list) -> None:
        bet_id, order_id, deadline = item[0], item[1], item[2]
        info = item[4] if len(item) > 4 else {}
        if info.get("sale"):
            return self._check_sale(item, checks)
        trader = self.trader
        tg = self.telegram
        bet = self.ledger.get(bet_id)
        duration = int((bet or {}).get("durasi") or self.cfg.round_seconds)
        status = trader.order_status(str(order_id)) if (trader and order_id) else None
        if status and status["state"] == "TERISI":
            checks.remove(item)
            if status.get("usdt") or status.get("shares"):
                bet = self.ledger.update_bet(bet_id, status.get("usdt"), status.get("shares")) or bet
            self._log_order(info, bet, order_id, "TERISI", status)
            self.emit("bet", f"Order {self.label} #{bet_id} TERISI ({status['raw_status']}).")
            self._continue_plan(info, bet)
            if tg is not None and bet and not (is_routine(bet) and self.edge.routine_digest):
                acc = self.ledger.summary(self.zone_offset_minutes, now=self.clock.now())
                tg.send(tg.fmt_buy(bet["sisi"], int(info.get("start") or bet["ronde_mulai_epoch"]),
                                   int(info.get("end") or bet["ronde_mulai_epoch"] + duration), bet["jumlah"],
                                   bet["untuk_dimenangkan"], info.get("p"), info.get("edge"), info.get("left"),
                                   info.get("price"), info.get("strike"), balance=acc["balance"],
                                   today=acc["pnl_today"], asset=bet.get("aset", self.asset),
                                   p_stress=info.get("p_stress"), summary=acc,
                                   kind="murah" if info.get("cheap") else str(info.get("tier") or ""),
                                   goal=sale_goal(bet)))
        elif status and status["state"] == "GAGAL":
            checks.remove(item)
            self.ledger.delete_bet(bet_id)
            self._log_order(info, bet, order_id, "GAGAL", status)
            if info.get("row") is not None:
                info["row"].buy = "gagal"
            retry = self._retry_after_fail(info)
            self.emit("warning", f"Order {self.label} #{bet_id} tidak terisi ({status['raw_status']}); catatan "
                                 f"taruhan dihapus, uang tidak terpakai."
                                 + (" Dicoba sekali lagi bila peluang masih ada." if retry else ""))
            # Telegram hanya untuk kegagalan akhir (bukan yang masih akan dicoba ulang). Mode Rutin: order yang
            # keduluan orang lain itu biasa dan bukan pembelian; jumlahnya ada di btc5m-rutin.
            if tg is not None and bet and not retry and not is_routine(bet):
                tg.send(tg.fmt_fail(bet["sisi"], bet["ronde_mulai_epoch"], bet["jumlah"],
                                    self._fail_text(status, info), asset=bet.get("aset", self.asset),
                                    duration=duration))
        elif time.time() > deadline:
            checks.remove(item)
            self._log_order(info, bet, order_id, "TIDAK JELAS", status)
            self.emit("warning", f"Status order {self.label} #{bet_id} belum jelas setelah 90 detik; "
                                 "cek riwayat order di app.")
            if tg is not None and bet:
                tg.send(tg.fmt_fail(bet["sisi"], bet["ronde_mulai_epoch"], bet["jumlah"],
                                    "Status order belum jelas setelah 90 detik; cek riwayat order di app.",
                                    asset=bet.get("aset", self.asset), duration=duration))
        else:
            item[3] = time.time() + ORDER_POLL

    def _order_piece(self, rs: RoundState, side: str, stake: float, cap: float, min_profit: float,
                     mode: str, tier: str, why: str, minimum: float, ask: float,
                     fee_bps: float) -> tuple[float, float, str]:
        """Order bertahap (uang asli, taruhan normal): kirim potongan +-order_chunk dulu.

        Rencana total = taruhan yang dihitung saat tembakan pertama; potongan berikutnya dikirim setelah
        potongan sebelumnya TERISI dan peluang masih lolos. Setiap potongan tetap memenuhi untung
        minimal per taruhan (potongan dinaikkan bila perlu); sisa yang terlalu kecil digabung."""
        chunk = self.edge.order_chunk
        if mode != "nyata" or tier != "normal" or chunk <= 0:
            return stake, cap, why

        def enough(amount: float) -> bool:
            return amount >= minimum and profit_stake(amount, ask, min_profit, amount, fee_bps)[0] > 0

        if rs.plan_side == side and rs.plan_total > 0:
            remaining = round(rs.plan_total - rs.plan_filled, 2)
            stake = min(stake, remaining)
            if not enough(stake):
                return 0.0, cap, (f"order bertahap selesai: ${rs.plan_filled:,.2f} dari ${rs.plan_total:,.2f} "
                                  f"terisi (sisa terlalu kecil untuk untung minimal)")
        else:
            rs.plan_side, rs.plan_total, rs.plan_filled = side, stake, 0.0
        piece = stake
        if stake > chunk * 1.25:
            first = max(chunk, minimum)
            piece = profit_stake(first, ask, min_profit, stake, fee_bps)[0] or stake
            if not enough(round(stake - piece, 2)):              # sisa terlalu kecil: gabungkan
                piece = stake
        piece = round(piece, 2)
        if piece < rs.plan_total - rs.plan_filled - 0.005:
            why = (f"{why}; order bertahap ${piece:,.2f} dari ${rs.plan_total:,.2f}"
                   + (f" (sudah terisi ${rs.plan_filled:,.2f})" if rs.plan_filled else ""))
        elif rs.plan_filled:
            why = f"{why}; potongan terakhir order bertahap ${piece:,.2f}"
        return piece, min(cap, piece), why

    @staticmethod
    def _end_plan(rs: RoundState) -> None:
        rs.plan_side, rs.plan_total, rs.plan_filled = None, 0.0, 0.0

    def _own_bets(self, ledger: Ledger, rs: RoundState) -> list[dict]:
        """Taruhan market ini (aset & durasi sama) di ronde ini."""
        return [b for b in ledger.bets_ending_at(rs.end) if b.get("aset", "BTC") == self.asset
                and int(b.get("durasi") or 300) == self.cfg.round_seconds
                and b["ronde_mulai_epoch"] == rs.start]

    def _continue_plan(self, info: dict, bet: dict | None) -> None:
        """Potongan order bertahap TERISI: izinkan Edge scan mengirim potongan berikutnya."""
        rs = self.current
        if (not info.get("edge_scan") or info.get("tier") != "normal" or not info.get("plan") or rs is None
                or rs.start != info.get("start") or rs.plan_side != info.get("side")):
            return
        rs.plan_filled = round(rs.plan_filled + float((bet or {}).get("jumlah") or info.get("stake") or 0.0), 2)
        rs.fail_stake = None
        left = rs.plan_total - rs.plan_filled
        if left >= 1.0 and rs.end - self.clock.now() >= self.edge.end_left + 2:
            rs.edge_done = False
            self.emit("auto", f"Order bertahap {self.label}: ${rs.plan_filled:,.2f} dari ${rs.plan_total:,.2f} "
                              f"terisi; potongan berikutnya dikirim bila peluang masih ada.")

    def _retry_after_fail(self, info: dict) -> bool:
        """Izinkan Edge scan menembak lagi di ronde yang sama setelah order FAILED (maks BOT_ORDER_ULANG)."""
        rs = self.current
        if not info.get("edge_scan") or rs is None or rs.start != info.get("start"):
            return False
        if rs.order_retries >= self.edge.order_retries:
            return False
        last = (self.edge.routine_end if info.get("tier") == "rutin" and not self.edge.strong
                else self.edge.end_left + 2)
        if rs.end - self.clock.now() < last:
            return False
        rs.order_retries += 1
        rs.fail_stake = float(info.get("stake") or 0.0) or None
        if info.get("tier") == "kecil":
            rs.small_done, rs.small_side = False, None
        elif info.get("tier") == "balik":
            rs.hedge_done = False
        else:
            rs.edge_done = False
        return True

    @staticmethod
    def _fail_text(status: dict, info: dict) -> str:
        tries = int(info.get("try") or 1)
        parts = [f"Order tidak terisi (status {status.get('raw_status') or '-'})"
                 + (f", sudah dicoba {tries}x" if tries > 1 else "") + ". Uang tidak terpakai."]
        if info.get("quote_price") and info.get("worst_price"):
            parts.append(f"Harga quote {info['quote_price']:.1%}, terburuk yang diterima {info['worst_price']:.1%} "
                         f"(toleransi {float(info.get('slippage_bps') or 0) / 100:g}%).")
        parts.append("Binance tidak memberi alasan; biasanya order book sudah berubah (diambil pemain lain) "
                     "sebelum order dieksekusi.")
        return " ".join(parts)

    def _log_order(self, info: dict, bet: dict | None, order_id, result: str, status: dict | None) -> None:
        bet = bet or {}
        try:
            self.order_log.add(market=self.label, sisi=bet.get("sisi") or info.get("side"),
                               jumlah=bet.get("jumlah") or info.get("stake"), harga_quote=info.get("quote_price"),
                               harga_terburuk=info.get("worst_price"), harga_batas=info.get("limit"),
                               slippage_bps=info.get("slippage_bps"), sisa_detik=info.get("left"),
                               percobaan=info.get("try") or 1, order_id=order_id, hasil=result,
                               jenis="jual" if info.get("sale") else "murah" if info.get("cheap") else "",
                               likuiditas=info.get("liquidity"), ask_terbaik=info.get("best_ask"),
                               catatan=info.get("note"),
                               status_binance=(status or {}).get("raw_status"),
                               detik_proses=(status or {}).get("seconds"),
                               detail=(status or {}).get("detail"))
        except OSError as exc:
            self.emit("warning", f"Gagal menulis catatan order: {exc}")

    def set_auto_enabled(self, value: bool) -> dict:
        if self.trader is None:
            raise ValueError("auto-tembak belum dikonfigurasi (API key / BOT_AUTO_MODE)")
        self.trader.set_enabled(value)
        return self.trader.status()

    def set_manual_strike(self, value: float | None) -> None:
        with self.lock:
            if self.current is None:
                return
            rs = self.current
            rs.strike_manual = value
        if value is None:
            self.emit("strike", "Koreksi manual dihapus; target kembali memakai data Binance.",
                      strike=rs.strike)
        else:
            ref = rs.proxy_start
            note = f" (Binance: {ref:,.2f}, selisih {value - ref:+,.2f})" if ref is not None else ""
            self.emit("strike", f"Target diganti manual menjadi {value:,.2f}{note}.", strike=value)

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name="bot-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.feed.stop()

    def run(self, max_rounds: int | None = None) -> None:
        try:
            self.bootstrap()
        except Exception as exc:  # noqa: BLE001 - bot tetap jalan walau data awal gagal sebagian
            self.emit("warning", f"Sebagian persiapan awal gagal ({exc.__class__.__name__}: {exc}); "
                                 "bot tetap berjalan.")
            try:
                self.feed.start()
            except Exception:  # noqa: BLE001
                pass
        while not self._stop.is_set():
            try:
                self.step()
            except BinanceError as exc:
                self.emit("warning", f"Gangguan data Binance: {exc}")
                time.sleep(1.0)
            except Exception as exc:  # pragma: no cover - jaga bot tetap hidup
                self.emit("warning", f"Kesalahan tak terduga: {exc.__class__.__name__}: {exc}")
                time.sleep(1.0)
            if max_rounds is not None and self.rounds_settled >= max_rounds:
                break
            time.sleep(self.step_every)

    # ------------------------------------------------------------------ inti
    def step(self) -> None:
        self.last_step_wall = time.time()
        cfg = self.cfg
        self.clock.maybe_resync()
        now = self.clock.now()
        start, end = round_bounds(now, cfg.round_seconds)
        left = end - now
        self.feed.clock_offset = self.clock.offset
        raw, source = self.feed.price(max_age=0.5 if left <= cfg.window_start + 5 else 1.5)
        sec = int(now)
        # Volatilitas & lonjakan dari harga sumber live apa adanya (gerak relatif tidak berubah).
        self.vol.update(sec, raw)
        self.hist.add(sec, raw)
        if self.usual_vol is not None:
            self.usual_vol.update(sec, raw)
        price = raw

        with self.lock:
            if self.current is None or self.current.start != start:
                if self.current is not None:
                    self.pending.append(self.current)
                self.current = RoundState(start, end, relative=self.relative,
                                          candle=is_candle(cfg.round_seconds) and not self.relative)
                self.series = [p for p in self.series if p[0] > start]
                self.stats["rounds"] += 1
                self.emit("round", "Ronde baru dimulai.", start=start, end=end)
            rs = self.current
        self._resolve_strike(rs, now)
        if rs.ratio is not None:
            # Saham/komoditas: perkiraan harga resmi = harga token x (target resmi / token di awal ronde).
            price = raw * rs.ratio

        with self.lock:
            if self.series and int(self.series[-1][0]) == sec + 1:
                self.series[-1][1] = price
            else:
                self.series.append([sec + 1, price])

        strike = rs.strike
        if rs.relative and rs.official is not None and rs.ratio is None:
            strike = None   # target resmi ada, harga token di awal ronde belum: jangan campur satuan
        decision = None
        p_up = None
        sigma = self.vol.sigma()
        guard = None
        if strike is not None and self.vol.ready:
            used = calibrated_sigma(sigma, self.usual_vol.sigma(), left) if self.usual_vol is not None else sigma
            target = strike - rs.half_tick
            p_up = prob_up(price, target, left, used, cfg.df)
            distance = abs(math.log(price / target))
            biggest = None
            if left <= max(60.0, cfg.window_start + 5):
                biggest = self.hist.max_move(left, cfg.guard_lookback)
            decision = decide(p_up, left, cfg, distance, biggest)
            guard = {
                "distance_usd": abs(price - strike),
                "max_move_usd": price * biggest if biggest is not None else None,
                "ratio": decision.guard_ratio,
                "factor": cfg.guard_factor,
                "lookback": cfg.guard_lookback,
                "tau": int(math.ceil(max(left, 1))),
            }
            self._handle_signal(rs, decision, p_up, left, price, strike)
            side = NAIK if p_up >= 0.5 else TURUN
            p_side = p_up if side == NAIK else 1.0 - p_up
            buffer = self.basis_buffer(price)
            worst_price = price - buffer if side == NAIK else price + buffer
            p_stress_up = prob_up(max(worst_price, 1e-9), target, left, used * self.edge.stress, cfg.df)
            p_stress = p_stress_up if side == NAIK else 1.0 - p_stress_up
            p_wild_up = prob_up(price, target, left, used * self.edge.stress, cfg.df)
            half = rs.tie_step / 2
            p_tie = (prob_up(price, target - half, left, used, cfg.df)
                     - prob_up(price, target + half, left, used, cfg.df)) if half > 0 else 0.0
            change = self.hist.change(5)
            z = 0.0
            if change is not None and sigma > 0:
                z = (change if side == NAIK else -change) / (sigma * math.sqrt(5))
            self.edge_view = EdgeView(round_start=start, round_end=end, left=left, side=side,
                                      p_side=p_side, p_stress=p_stress, momentum_z=z, price=price,
                                      strike=strike, official_strike=rs.strike_api is not None
                                      and rs.strike_manual is None,
                                      live_price=source == "ws", p_tie=p_tie,
                                      p_wild=p_wild_up if side == NAIK else 1.0 - p_wild_up)

        with self.lock:
            self.state = {
                "t": now,
                "symbol": cfg.symbol,
                "price": price,
                "proxy_price": raw if self.relative else None,
                "relative": self.relative,
                "source": source,
                "ws": self.feed.connected,
                "clock_offset": self.clock.offset,
                "clock_synced": self.clock.synced,
                "round": {"start": start, "end": end, "left": left},
                "strike": strike,
                "strike_source": rs.strike_source,
                "strike_check": rs.strike_check,
                "strike_rest": rs.strike_rest,
                "strike_ws": rs.strike_ws,
                "strike_manual": rs.strike_manual,
                "diff": (price - strike) if strike is not None else None,
                "sigma": sigma,
                "move": expected_move_usd(price, sigma, left) if self.vol.ready else None,
                "vol_ready": self.vol.ready,
                "p_up": p_up,
                "decision": _decision_dict(decision),
                "guard": guard,
                "signal": self._signal_dict(rs),
                "stats": self._stats_dict(),
                "uptime": time.time() - self.started_at,
            }

        self._settle_pending(now)

    def _resolve_strike(self, rs: RoundState, now: float) -> None:
        if rs.strike_ws is None and now >= rs.start:
            rs.strike_ws = self.feed.price_before(rs.start * 1000)
        # Harga buka candle baru pasti sesudah transaksi pertama jam itu.
        if rs.strike_rest is None and now >= rs.start + (5.0 if rs.candle else 1.2) \
                and now - rs.last_strike_try >= 1.0:
            rs.last_strike_try = now
            try:
                if rs.candle:
                    rs.half_tick = self.rest.tick(self.cfg.symbol) / 2
                elif not rs.relative:
                    rs.tie_step = self.rest.tick(self.cfg.symbol)
                rs.strike_rest = self.rest.strike_for_round(self.cfg.symbol, rs.start, self.cfg.round_seconds)
            except BinanceError as exc:
                self.emit("warning", f"Gagal ambil harga target dari REST: {exc}")
        if rs.strike_api is not None and rs.strike_ws is not None and not rs.basis_recorded:
            rs.basis_recorded = True
            # jangan catat detik yang sama dua kali
            if not any(start == rs.start for start, _ in self.basis):
                self.basis.append((rs.start, rs.strike_api - rs.strike_ws))
        proxy = rs.proxy_start
        if rs.strike_api is not None and proxy and now >= rs.start + 5 \
                and not any(a[0] == rs.start for a in self.anchors):
            self.anchors.append((rs.start, rs.strike_api, proxy))
            self._save_anchors()
        strike = rs.strike
        if strike is not None and strike != rs.announced_strike:
            rs.announced_strike = strike
            if rs.strike_check == "beda":
                self.emit("warning", self._strike_diff_text(rs))
            self.emit("strike", f"Harga yang perlu dikalahkan: {strike:,.2f} "
                                f"(sumber: {rs.strike_source}, {rs.strike_check}).",
                      strike=strike, source=rs.strike_source, check=rs.strike_check)
            rs.announced_check = rs.strike_check
        elif rs.strike_check != rs.announced_check and rs.strike_check in ("cocok", "dekat", "beda", "resmi"):
            rs.announced_check = rs.strike_check
            if rs.strike_check == "resmi":
                self.emit("strike", f"Target resmi dari API Binance: {strike:,.2f} ✓", strike=strike,
                          source=rs.strike_source, check="resmi")
            elif rs.strike_check in ("cocok", "dekat"):
                self.emit("strike", f"Target terkonfirmasi 2 sumber ({rs.strike_source}): "
                                    f"{strike:,.2f} ✓", strike=strike, source=rs.strike_source,
                          check=rs.strike_check)
            else:
                self.emit("warning", self._strike_diff_text(rs))

    @staticmethod
    def _strike_diff_text(rs: RoundState) -> str:
        parts = []
        for label, value in (("resmi API", rs.strike_api), ("order book Binance", rs.strike_ws),
                             ("candle 1 jam Binance" if rs.candle else "perkiraan dari transaksi", rs.strike_rest)):
            if value is not None:
                parts.append(f"{label} {value:,.2f}")
        return f"Sumber target berbeda ({'; '.join(parts)}). Bot memakai: {rs.strike_source}."

    def _handle_signal(self, rs: RoundState, decision: Decision, p_up: float, left: float,
                       price: float, strike: float) -> None:
        if decision.action == TEMBAK and rs.signal is None:
            rs.signal, rs.signal_left, rs.signal_price = decision, left, price
            rs.signal_time = self.clock.now()
            self.stats["signals"] += 1
            acc = self.ledger.summary(self.zone_offset_minutes, now=rs.signal_time)
            rs.signal_stake = suggest_stake(decision.guard_ratio, self.ledger.settings.scaled(acc["balance"]),
                                            acc["available"], acc["loss_room_today"])
            min_payout = min_payout_for(rs.signal_stake, decision.max_price)
            stake_txt = (f"Taruhan ${rs.signal_stake:,.0f}: 'Untuk Dimenangkan' minimal ${min_payout:,.2f}. "
                         if rs.signal_stake > 0 else "Batas rugi harian/saldo habis: jangan bertaruh. ")
            msg = (f"TEMBAK {decision.side} (sisa {left:.0f} dtk). Peluang model {fmt_prob(decision.prob)}. "
                   f"{self.label} {price:,.2f} vs target {strike:,.2f} ({price - strike:+,.2f}). "
                   f"Beli hanya jika peluang {decision.side} di app <= {decision.max_price:.1%}. {stake_txt}")
            self.emit("signal", msg.strip(), side=decision.side, prob=decision.prob, left=left,
                      price=price, strike=strike, max_price=decision.max_price,
                      stake=rs.signal_stake, min_payout=min_payout)
            if self.notifier and not self.edge.enabled:
                self.notifier.alert(msg)
            if self.trader is not None and self.trader.enabled and self.trader.settings.mode != "off" \
                    and not self.edge.enabled:
                self._jobs.put(("execute", rs, decision.side, rs.signal_stake, decision.max_price))
        elif rs.signal is not None and not rs.cancelled and left > 0:
            prob_side = p_up if rs.signal.side == NAIK else 1.0 - p_up
            if prob_side < self.cfg.cancel_prob:
                rs.cancelled = True
                self.stats["cancelled"] += 1
                msg = (f"BATAL! Peluang {rs.signal.side} turun ke {prob_side:.1%} (sisa {left:.0f} dtk). "
                       f"Jika belum membeli, JANGAN beli.")
                self.emit("cancel", msg, side=rs.signal.side, prob=prob_side, left=left)
                if self.notifier and not self.edge.enabled:
                    self.notifier.alert(msg)

    def _settle_pending(self, now: float) -> None:
        for rs in list(self.pending):
            if now < rs.end + (5.0 if rs.candle else 2.0) or now - rs.last_settle_try < 1.0:
                continue
            rs.last_settle_try = now
            final = None
            if rs.final_api is not None:
                self.pending.remove(rs)
                self._settle(rs, rs.final_api)
                continue
            # Tunggu harga akhir resmi dari API (diambil di thread auto-tembak). Market 1 jam tidak menunggu: resminya
            # baru keluar 11 menit - 2 jam kemudian, padahal sama dengan harga tutup candle.
            if self.trader is not None and rs.start in self.trader.markets and now < rs.end + 90 and not rs.candle:
                continue
            nxt = self.current
            if nxt is not None and nxt.start == rs.end and nxt.strike_ws is not None and not rs.candle:
                final = nxt.strike_ws  # harga order book tepat saat ronde berakhir
            else:
                try:
                    final = self.rest.final_for_round(self.cfg.symbol, rs.end, self.cfg.round_seconds)
                except BinanceError as exc:
                    self.emit("warning", f"Gagal ambil harga akhir: {exc}")
            if final is not None and rs.ratio is not None:
                final *= rs.ratio          # harga token -> perkiraan harga resmi (sama seperti target)
            if final is None:
                if now > rs.end + 120:
                    self.pending.remove(rs)
                continue
            self.pending.remove(rs)
            self._settle(rs, final)

    def _settle(self, rs: RoundState, final: float) -> None:
        self.rounds_settled += 1
        strike = rs.strike
        if strike is None:
            self.emit("settle", "Ronde selesai, harga target tidak diketahui.", start=rs.start)
            return
        signal_row = None
        result = None
        if rs.signal is not None:
            outcome_ok = rs.signal.side == round_result(strike, final, self.cfg.round_seconds)
            result = "MENANG" if outcome_ok else "KALAH"
            self.stats["wins" if outcome_ok else "losses"] += 1
            signal_row = {
                "ronde_mulai_epoch": rs.start,
                "sisi": rs.signal.side,
                "peluang_model": f"{rs.signal.prob:.5f}",
                "sisa_detik": f"{rs.signal_left:.1f}",
                "harga_saat_sinyal": f"{rs.signal_price:.2f}",
                "target": f"{strike:.2f}",
                "harga_akhir": f"{final:.2f}",
                "hasil": result,
                "harga_maks_layak": f"{rs.signal.max_price:.4f}",
                "batal": "ya" if rs.cancelled else "tidak",
            }
            self.journal.write(signal_row)
        row = self._history_row(rs.start, strike, final, signal_row)
        with self.lock:
            self.history.append(row)
        self._settle_bets(rs.start, strike, final)
        # Saham/komoditas tanpa harga akhir resmi hanya perkiraan dari token: tidak dipakai belajar.
        sure = not (self.relative and rs.final_api is None)
        winner = round_result(strike, final, self.cfg.round_seconds) if sure else None
        try:
            if self.learner is not None:
                self.learner.settle(self.asset, self.cfg.round_seconds, rs.start, winner if winner != TIE else None,
                                    self.clock.now())
            if self.routine_on:
                self.routine.settle(market_key(self.asset, self.cfg.round_seconds), rs.start, winner,
                                    self.clock.now())
        except OSError as exc:
            self.emit("warning", f"Gagal menulis catatan belajar: {exc}")
        msg = f"Ronde selesai: akhir {final:,.2f} vs target {strike:,.2f} -> {row['outcome']}."
        if result:
            msg += f" Sinyal {rs.signal.side} -> {result}."  # type: ignore[union-attr]
        self.emit("settle", msg, row=row)

    # ------------------------------------------------------------------ data untuk UI
    def _signal_dict(self, rs: RoundState) -> dict | None:
        if rs.signal is None:
            return None
        return {"side": rs.signal.side, "prob": rs.signal.prob, "left": rs.signal_left,
                "price": rs.signal_price, "max_price": rs.signal.max_price,
                "time": rs.signal_time, "cancelled": rs.cancelled, "stake": rs.signal_stake,
                "min_payout": min_payout_for(rs.signal_stake, rs.signal.max_price)}

    def _stats_dict(self) -> dict:
        s = dict(self.stats)
        done = s["wins"] + s["losses"]
        s["win_rate"] = s["wins"] / done if done else None
        return s

    def events_since(self, last_id: int) -> list[dict]:
        with self.lock:
            return [e for e in self.events if e["id"] > last_id]

    def snapshot(self, full: bool = False) -> dict:
        with self.lock:
            data = dict(self.state)
            if full:
                data["series"] = [list(p) for p in self.series]
                data["history"] = list(self.history)[::-1]
                data["events"] = list(self.events)[::-1][:30]
                data["config"] = self.cfg.to_dict()
                data["orders"] = self.order_log.summary()
        data["asset"] = self.asset
        data["group"] = self.group
        data["title"] = self.title
        data["symbol"] = self.cfg.symbol
        data["tf"] = self.tf
        data["market"] = self.market
        data["round_seconds"] = self.cfg.round_seconds
        data["tf_label"] = tf_label(self.cfg.round_seconds)
        data["account"] = self.account(with_recent=full)
        data["auto"] = self.trader.status() if self.trader is not None else None
        sim = self.sim_ledger.summary(self.zone_offset_minutes, now=self.clock.now())
        if not full:
            sim.pop("recent", None)
        else:
            sim["recent"] = sim["recent"][:10]
        data["edge"] = {"enabled": self.edge.enabled, "mode": self.edge_mode(), "note": self.mode_note(),
                        "basis": self.basis_info(),
                        "settings": self.edge.to_dict(), "status": dict(self.edge_status), "sim": sim}
        data["block"] = self.blocked(data)
        data["learning"] = self.learner.status() if self.learner is not None else None
        data["telegram"] = self.telegram.status() if self.telegram is not None else {"enabled": False}
        source = self if self.primary or self.primary_engine is None else self.primary_engine
        ping = dict(source.ping)
        if self.feed.connected and self.feed.latency_ms:
            ping["stream"] = self.feed.latency_ms
        data["ping"] = ping
        checker = source.official_check
        data["official"] = ({"active": True, "last_run": checker.last_run or None,
                             "last_error": checker.last_error or None} if checker is not None
                            else {"active": False})
        return data


def small_stake(stake_min: float, available: float, loss_room: float | None,
                liquidity: float | None) -> tuple[float, str]:
    """Ukuran tembakan kecil: tepat taruhan minimal (dibatasi saldo, batas rugi harian, likuiditas)."""
    stake = min(stake_min, max(available, 0.0))
    if loss_room is not None:
        stake = min(stake, max(loss_room, 0.0))
    if liquidity is not None:
        stake = min(stake, liquidity * 0.9)
    stake = math.floor(stake * 100) / 100
    if stake < stake_min or stake < 1.0:
        return 0.0, (f"tembakan kecil butuh ${stake_min:,.2f}, hanya ${stake:,.2f} bisa dibeli "
                     "(saldo/batas rugi harian/likuiditas)")
    return stake, f"tembakan kecil ${stake:,.2f} (taruhan minimal)"


# Untung minimal untuk aset yang sedang dibatasi rekornya (taruhan minimal $2 tidak bisa untung $2).
RECORD_MIN_PROFIT = 0.40
ORDER_POLL = 1.5         # detik antar cek status order (gagal cepat diketahui -> cepat dicoba ulang)
SETUP_RETRY = 20.0       # detik antar percobaan menyambung ke API prediksi
# Jual cepat: hasil order jual belum jelas setelah SALE_WAIT detik -> lihat riwayat order & wallet, sampai SALE_GIVE_UP.
SALE_WAIT, SALE_GIVE_UP = 20.0, 600.0
SALE_TRIES = 10          # order jual yang gagal diulang paling banyak segini per taruhan
HELD_EVERY = 20.0        # detik antar membaca lembar yang ada di wallet selama memegang posisi
SALE_PAUSE = 3.0         # detik setelah menjual sebelum koin yang sama boleh dibeli lagi
SIM_FILL, SIM_HOLD = 1.8, 4.0    # simulasi: jeda order jual sampai terisi; detik sejak beli sampai boleh menjual
RETRY_SHRINK = 0.6       # percobaan ulang setelah FAILED: 60% dari jumlah sebelumnya


def profit_stake(stake: float, price: float, min_profit: float, cap: float,
                 fee_bps: float = 0.0) -> tuple[float, str | None]:
    """Naikkan taruhan supaya untung bila menang >= ``min_profit`` (setelah perkiraan biaya).

    Untung bila menang = taruhan x (1/harga - 1). Contoh untung $0,40: harga 90¢ butuh ±$3,6,
    95¢ ±$7,6, 97¢ ±$12,9. ``cap`` = batas atas (taruhan maks, saldo, sisa batas rugi, likuiditas).
    Biaya diperkirakan 2 x tarif x harga x (1 - harga) per lembar: cocok dengan quote asli (tarif 200 bps,
    harga 69%: biaya ±1,3% dari taruhan) dan kecil di harga ekstrem. Quote asli tetap dicek ulang saat
    order. Hasil (0, alasan) bila ``cap`` pun belum cukup."""
    if min_profit <= 0 or not 0 < price < 1:
        return stake, None
    eff = with_fee(price, fee_bps)
    win = stake * (1 / eff - 1)
    if win >= min_profit:
        return stake, None
    need = math.ceil(min_profit * 1.05 * eff / (1 - eff) * 100) / 100     # +5% cadangan selisih quote
    if need <= cap:
        return need, f"dinaikkan ke ${need:,.2f} agar untung bila menang ≥ ${min_profit:,.2f}"
    best = max(math.floor(cap * 100) / 100, 0.0)
    return 0.0, (f"untung bila menang hanya ${best * (1 / eff - 1):,.2f} di harga {price:.1%} dengan taruhan "
                 f"${best:,.2f} (batas taruhan maks/saldo/batas rugi/likuiditas); minimal ${min_profit:,.2f}")


def _stops_buying(bet: dict, summary: dict) -> bool:
    """Hasil taruhan ini membuat bot berhenti membeli hari ini (batas rugi atau target harian tercapai)."""
    if bet["pnl"] < 0:
        return summary["stop_today"]
    return summary["target_hit"] and summary["pnl_today"] - bet["pnl"] < summary["target_today"]


def other_side(side: str) -> str:
    return "TURUN" if side == "NAIK" else "NAIK"


def replace_reason(verdict, reason: str):
    from dataclasses import replace as _replace

    return _replace(verdict, ok=False, reason=reason)


def miss_kind(result: dict) -> str:
    """Jenis hasil peluang yang lolos model (label teksnya di status.py & dashboard)."""
    status = result.get("status")
    if status in ("TERKIRIM", "SIMULASI"):
        return "dikirim"
    if status == "GAGAL":
        return "error"
    text = str(result.get("reason") or "").lower()
    if "sebelum order dikirim" in text:
        return "turun"
    if "untung bila menang" in text:
        return "untung"
    if "likuiditas" in text or "tidak ada penjual" in text:
        return "likuiditas"
    if "harga terburuk" in text or "harga jual termurah" in text:
        return "harga"
    return "lain"


def asset_of(symbol: str) -> str:
    """'ETHUSDT' -> 'ETH', 'NVDABUSDT' -> 'NVDA' (token saham yang dikenal)."""
    from .assets import asset_for_symbol

    known = asset_for_symbol(symbol)
    if known:
        return known
    sym = symbol.upper()
    for quote in ("USDT", "USDC", "FDUSD", "USD"):
        if sym.endswith(quote) and len(sym) > len(quote):
            return sym[: -len(quote)]
    return sym


def min_payout_for(stake: float, max_price: float) -> float:
    """'Untuk Dimenangkan' minimal supaya harga efektif <= harga maksimal yang layak."""
    if stake <= 0 or max_price <= 0:
        return 0.0
    return math.ceil(stake / max_price * 100 - 1e-9) / 100


def _decision_dict(decision: Decision | None) -> dict | None:
    if decision is None:
        return None
    return {"action": decision.action, "side": decision.side, "prob": decision.prob,
            "max_price": decision.max_price, "reason": decision.reason,
            "guard_ratio": decision.guard_ratio}
