"""Mode terminal: tampilkan status ronde dan sinyal TEMBAK di layar."""

from __future__ import annotations

import sys
import threading
import time
from datetime import timezone

from .config import Settings
from .engine import BotEngine
from .notify import Notifier
from .rounds import fmt_countdown, fmt_time
from .strategy import fmt_prob

BANNER = "#" * 64


def _console_listener(zone: timezone | None):
    def show(event: dict) -> None:
        kind, msg = event["type"], event["message"]
        if kind == "round":
            print(f"\n--- Ronde {fmt_time(event['start'], zone)} - {fmt_time(event['end'], zone)} ---")
        elif kind == "signal":
            print(f"\n{BANNER}\n>>> TEMBAK {event['side']}   (sisa {fmt_countdown(event['left'])})")
            print(f"    Peluang menang model : {fmt_prob(event['prob'])}")
            print(f"    Harga BTC / target   : {event['price']:,.2f} / {event['strike']:,.2f} "
                  f"({event['price'] - event['strike']:+,.2f})")
            print(f"    Beli {event['side']} hanya jika peluangnya di app <= {event['max_price']:.1%}")
            print(BANNER)
        elif kind == "cancel":
            print(f"\n{'!' * 64}\n!!! {msg}\n{'!' * 64}")
        elif kind == "warning":
            print(f"[peringatan] {msg}")
        else:
            print(msg)
    return show


def _stdin_reader(engine: BotEngine) -> None:
    """Ketik angka target dari app + Enter untuk koreksi; ketik 'r' untuk kembali ke Binance."""
    for line in sys.stdin:
        text = line.strip().replace(",", "").replace("$", "")
        if not text:
            continue
        if text.lower() in ("r", "reset"):
            engine.set_manual_strike(None)
            continue
        try:
            engine.set_manual_strike(float(text))
        except ValueError:
            print("Ketik angka target (mis. 60055.86) atau 'r' untuk reset.")


def run_live(cfg: Settings, zone: timezone | None = None, use_ws: bool = True,
             notifier: Notifier | None = None, journal_path: str | None = None,
             max_rounds: int | None = None) -> None:
    engine = BotEngine(cfg, use_ws=use_ws, journal_path=journal_path,
                       notifier=notifier or Notifier())
    engine.add_listener(_console_listener(zone))

    print("=" * 64)
    print(f" Bot sinyal {cfg.symbol} Naik/Turun 5 menit")
    print(f" Tembak bila peluang >= {cfg.min_prob:.1%} saat sisa {cfg.window_end:.0f}-{cfg.window_start:.0f} detik")
    if cfg.guard_factor > 0:
        print(f" + penjaga lonjakan: jarak ke target >= {cfg.guard_factor:g}x lonjakan terbesar "
              f"{cfg.guard_lookback // 60} menit terakhir")
    print(" Bot TIDAK memasang order. Eksekusi tetap manual di aplikasi.")
    print(" Koreksi target: ketik angka dari app lalu Enter ('r' = kembali ke Binance).")
    print(" Tidak ada jaminan menang. Pakai modal yang siap hilang.")
    print("=" * 64)

    engine.bootstrap()
    if sys.stdin and sys.stdin.isatty():
        threading.Thread(target=_stdin_reader, args=(engine,), daemon=True).start()

    last_print = 0.0
    try:
        while True:
            try:
                engine.step()
            except Exception as exc:  # BinanceError dan gangguan jaringan lain
                print(f"[peringatan] {exc}")
                time.sleep(1.0)
                continue
            st = engine.snapshot()
            left = st["round"]["left"]
            interval = 1.0 if left <= cfg.window_start + 10 else 10.0
            if time.time() - last_print >= interval:
                last_print = time.time()
                _print_status(st, zone)
            if max_rounds is not None and engine.rounds_settled >= max_rounds:
                break
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\nBot dihentikan.")
    finally:
        engine.stop()
        s = engine.snapshot()["stats"]
        print(f"Ringkasan: {s['signals']} sinyal, {s['wins']} menang, {s['losses']} kalah, "
              f"{s['cancelled']} dibatalkan.")


def _print_status(st: dict, zone: timezone | None) -> None:
    left = st["round"]["left"]
    head = f"{fmt_time(st['t'], zone)} sisa {fmt_countdown(left)} | BTC {st['price']:,.2f}"
    if st["strike"] is None or st["p_up"] is None:
        what = "harga target" if st["strike"] is None else "data volatilitas"
        print(f"{head} | menunggu {what}...")
        return
    line = (f"{head} | target {st['strike']:,.2f} ({st['diff']:+,.2f}) | gerak wajar ±${st['move']:,.0f} "
            f"| Naik {st['p_up']:.1%} Turun {1 - st['p_up']:.1%}")
    guard = st.get("guard") or {}
    if guard.get("max_move_usd") is not None and left <= 30:
        line += f" | lonjakan maks ${guard['max_move_usd']:,.0f}"
    if st["source"] != "ws":
        line += " [rest]"
    print(line)
