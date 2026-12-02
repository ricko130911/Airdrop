"""Mode live: pantau ronde berjalan dan beri sinyal TEMBAK di akhir ronde."""

from __future__ import annotations

import csv
import os
import time
from dataclasses import dataclass, field
from datetime import timezone

from .binance import BinanceError, BinanceRest, PriceFeed
from .config import Settings
from .model import VolEstimator, expected_move_usd, prob_up
from .notify import Notifier
from .rounds import fmt_countdown, fmt_time, round_bounds
from .strategy import NAIK, TEMBAK, TURUN, Decision, decide

JOURNAL_FIELDS = [
    "ronde_mulai", "ronde_mulai_epoch", "sisi", "peluang_model", "sisa_detik",
    "harga_saat_sinyal", "target", "harga_akhir", "hasil", "harga_maks_layak",
]


@dataclass
class RoundState:
    start: int
    end: int
    strike: float | None = None
    signal: Decision | None = None
    signal_left: float = 0.0
    signal_price: float = 0.0
    last_strike_try: float = 0.0
    last_settle_try: float = 0.0
    notes: list[str] = field(default_factory=list)


class Journal:
    def __init__(self, path: str | None) -> None:
        self.path = path
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def write(self, row: dict) -> None:
        if not self.path:
            return
        new_file = not os.path.exists(self.path)
        with open(self.path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=JOURNAL_FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerow(row)


def _money(x: float) -> str:
    return f"{x:,.2f}"


def _signed(x: float) -> str:
    return f"{x:+,.2f}"


def run_live(cfg: Settings, zone: timezone | None = None, use_ws: bool = True,
             notifier: Notifier | None = None, journal_path: str | None = None,
             max_rounds: int | None = None) -> None:
    notifier = notifier or Notifier()
    journal = Journal(journal_path)
    rest = BinanceRest()
    feed = PriceFeed(cfg.symbol, rest, use_ws=use_ws)
    vol = VolEstimator(cfg.half_life_fast, cfg.half_life_slow, cfg.vol_floor)

    print("=" * 64)
    print(f" Bot sinyal {cfg.symbol} Naik/Turun 5 menit")
    print(f" Tembak bila peluang >= {cfg.min_prob:.1%} saat sisa waktu "
          f"{cfg.window_end:.0f}-{cfg.window_start:.0f} detik")
    print(" Bot TIDAK memasang order. Eksekusi tetap manual di aplikasi.")
    print(" Tidak ada jaminan menang. Pakai modal yang siap hilang.")
    print("=" * 64)

    now_s = int(time.time())
    print("Mengambil data 30 menit terakhir untuk mengukur volatilitas...")
    try:
        for second, close in rest.klines_1s(cfg.symbol, now_s - 1800, now_s):
            vol.update(second, close)
    except BinanceError as exc:
        print(f"[peringatan] gagal ambil data awal: {exc}")
        print("Bot tetap jalan; sinyal muncul setelah ~1 menit data terkumpul.")
    if vol.ready:
        price_now = vol.last_price or 0.0
        print(f"Volatilitas: ±${expected_move_usd(price_now, vol.sigma(), 60):,.2f} per menit "
              f"(±${expected_move_usd(price_now, vol.sigma(), 300):,.2f} per 5 menit)")

    feed.start()
    current: RoundState | None = None
    pending: list[RoundState] = []
    stats = {"ronde": 0, "sinyal": 0, "menang": 0, "kalah": 0}
    last_sec: int | None = None
    last_print = 0.0
    rounds_done = 0

    try:
        while True:
            now = time.time()
            near_end = (round_bounds(now, cfg.round_seconds)[1] - now) <= cfg.window_start + 5
            try:
                price, source = feed.price(max_age=0.5 if near_end else 1.5)
            except BinanceError as exc:
                print(f"\n[peringatan] gagal ambil harga: {exc}")
                time.sleep(1.0)
                continue

            sec = int(now)
            if last_sec is None or sec > last_sec:
                vol.update(sec, price)
                last_sec = sec

            start, end = round_bounds(now, cfg.round_seconds)
            if current is None or current.start != start:
                if current is not None:
                    pending.append(current)
                current = RoundState(start, end)
                stats["ronde"] += 1
                print(f"\n--- Ronde {fmt_time(start, zone)} - {fmt_time(end, zone)} ---")

            if current.strike is None and now >= start + 1.5 and now - current.last_strike_try >= 1.0:
                current.last_strike_try = now
                try:
                    current.strike = rest.strike_for_round(cfg.symbol, start)
                    if current.strike is not None:
                        print(f"Harga yang perlu dikalahkan: ${_money(current.strike)}")
                except BinanceError as exc:
                    print(f"[peringatan] gagal ambil harga target: {exc}")

            left = end - now
            if current.strike is not None and vol.ready:
                sigma = vol.sigma()
                p_up = prob_up(price, current.strike, left, sigma, cfg.df)
                decision = decide(p_up, left, cfg)
                diff = price - current.strike

                if decision.action == TEMBAK and current.signal is None:
                    current.signal = decision
                    current.signal_left = left
                    current.signal_price = price
                    stats["sinyal"] += 1
                    _print_signal(decision, left, price, current.strike)
                    notifier.alert(
                        f"TEMBAK {decision.side} (sisa {left:.0f} dtk)\n"
                        f"Peluang model {decision.prob:.1%}\n"
                        f"BTC {_money(price)} vs target {_money(current.strike)} ({_signed(diff)})\n"
                        f"Beli hanya jika peluang {decision.side} di app <= {decision.max_price:.0%}"
                    )

                interval = 1.0 if left <= cfg.window_start + 10 else 10.0
                if now - last_print >= interval:
                    last_print = now
                    move = expected_move_usd(price, sigma, left)
                    print(f"{fmt_time(now, zone)} sisa {fmt_countdown(left)} | BTC {_money(price)} "
                          f"| target {_money(current.strike)} ({_signed(diff)}) | gerak wajar ±${move:,.0f} "
                          f"| Naik {p_up:.1%} Turun {1 - p_up:.1%}"
                          + ("" if source == "ws" else " [rest]"))
            elif now - last_print >= 5.0:
                last_print = now
                what = "harga target" if current.strike is None else "data volatilitas"
                print(f"{fmt_time(now, zone)} sisa {fmt_countdown(left)} | menunggu {what}...")

            for rs in list(pending):
                if now < rs.end + 2.0 or now - rs.last_settle_try < 1.0:
                    continue
                rs.last_settle_try = now
                try:
                    final = rest.final_for_round(cfg.symbol, rs.end)
                except BinanceError as exc:
                    print(f"[peringatan] gagal ambil harga akhir: {exc}")
                    final = None
                if final is None:
                    if now > rs.end + 120:
                        pending.remove(rs)
                    continue
                pending.remove(rs)
                _settle(rs, final, stats, journal, zone)
                rounds_done += 1
                if max_rounds is not None and rounds_done >= max_rounds:
                    return

            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\nBot dihentikan.")
    finally:
        feed.stop()
        if stats["sinyal"]:
            print(f"Ringkasan: {stats['ronde']} ronde dipantau, {stats['sinyal']} sinyal, "
                  f"{stats['menang']} menang, {stats['kalah']} kalah.")


def _print_signal(decision: Decision, left: float, price: float, strike: float) -> None:
    print("\n" + "#" * 64)
    print(f">>> TEMBAK {decision.side}   (sisa {fmt_countdown(left)})")
    print(f"    Peluang menang model : {decision.prob:.2%}")
    print(f"    Harga BTC / target   : {_money(price)} / {_money(strike)} ({_signed(price - strike)})")
    print(f"    Beli {decision.side} hanya jika peluangnya di app <= {decision.max_price:.1%}")
    print("    (kalau app sudah menunjukkan lebih tinggi, untungnya terlalu kecil -> lewati)")
    print("#" * 64)


def _settle(rs: RoundState, final: float, stats: dict, journal: Journal,
            zone: timezone | None) -> None:
    if rs.strike is None:
        print(f"Ronde {fmt_time(rs.start, zone)} selesai (harga target tidak diketahui).")
        return
    outcome = NAIK if final > rs.strike else TURUN if final < rs.strike else "SERI"
    line = (f"Hasil ronde {fmt_time(rs.start, zone)}-{fmt_time(rs.end, zone)}: akhir {_money(final)} "
            f"vs target {_money(rs.strike)} -> {outcome}")
    if rs.signal is None:
        print(line + " | tidak ada sinyal")
        return
    won = rs.signal.side == outcome
    stats["menang" if won else "kalah"] += 1
    print(line + f" | sinyal {rs.signal.side} -> {'MENANG' if won else 'KALAH'} "
          f"| total {stats['menang']} menang / {stats['kalah']} kalah")
    journal.write({
        "ronde_mulai": fmt_time(rs.start, zone, with_date=True),
        "ronde_mulai_epoch": rs.start,
        "sisi": rs.signal.side,
        "peluang_model": f"{rs.signal.prob:.5f}",
        "sisa_detik": f"{rs.signal_left:.1f}",
        "harga_saat_sinyal": f"{rs.signal_price:.2f}",
        "target": f"{rs.strike:.2f}",
        "harga_akhir": f"{final:.2f}",
        "hasil": "MENANG" if won else "KALAH",
        "harga_maks_layak": f"{rs.signal.max_price:.4f}",
    })
