"""Backtest: uji model & strategi tembak-akhir-ronde pada data harga 1 detik Binance.

Yang bisa diuji dengan data historis:
  * seberapa akurat (terkalibrasi) peluang yang dihitung model;
  * berapa kali strategi menang/kalah bila menembak di akhir ronde.

Yang TIDAK bisa diuji: harga/peluang yang ditawarkan aplikasi pada saat itu
(datanya tidak publik). Karena itu laporan memberi "harga impas": peluang di
app harus di bawah angka ini supaya strategi untung.
"""

from __future__ import annotations

import json
import math
import os
import random
import time
from dataclasses import dataclass, field
from datetime import timezone
from typing import Callable

from .binance import BinanceRest
from .config import Settings
from .model import VolEstimator, max_move, prob_up
from .rounds import fmt_time
from .strategy import NAIK, TEMBAK, decide

CHUNK = 1000
WARMUP_SECONDS = 1800
BUCKETS = [0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.97, 0.99, 0.995, 0.999, 1.0]
PRICE_LEVELS = [0.80, 0.90, 0.95, 0.97, 0.98, 0.99]


@dataclass
class SignalRecord:
    start: int
    side: str
    prob: float
    left: float
    price: float
    strike: float
    final: float
    won: bool


@dataclass
class BacktestResult:
    t0: int
    seconds: int
    rounds: int = 0
    ties: int = 0
    # tau -> list of (p_up, final_is_up, p_side, side_won)
    calib: dict[int, list[tuple[float, bool, float, bool]]] = field(default_factory=dict)
    signals: list[SignalRecord] = field(default_factory=list)

    @property
    def wins(self) -> int:
        return sum(1 for s in self.signals if s.won)

    @property
    def losses(self) -> int:
        return len(self.signals) - self.wins


# ---------------------------------------------------------------- data
def load_closes(rest: BinanceRest, symbol: str, start_s: int, end_s: int,
                cache_dir: str | None = "data/cache",
                progress: Callable[[str], None] | None = None) -> tuple[list[float], int]:
    """Harga close per detik untuk [start_s, end_s). Detik kosong diisi harga sebelumnya.

    Mengembalikan (closes, jumlah_detik_kosong).
    """
    by_second: dict[int, float] = {}
    first_chunk = start_s // CHUNK * CHUNK
    chunks = list(range(first_chunk, end_s, CHUNK))
    now = time.time()
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
    for i, chunk in enumerate(chunks):
        path = os.path.join(cache_dir, f"{symbol}_1s_{chunk}.json") if cache_dir else None
        rows = None
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                rows = json.load(fh)
        if rows is None:
            rows = rest.klines_1s(symbol, chunk, chunk + CHUNK)
            if path and chunk + CHUNK <= now - 5:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(rows, fh)
        for second, close in rows:
            by_second[int(second)] = float(close)
        if progress and (i % 20 == 0 or i == len(chunks) - 1):
            progress(f"  data {i + 1}/{len(chunks)} bagian")

    closes: list[float] = []
    missing = 0
    last: float | None = None
    for second in range(start_s, end_s):
        value = by_second.get(second)
        if value is None:
            missing += 1
            if last is None:
                later = next((by_second[s] for s in range(second, end_s) if s in by_second), None)
                if later is None:
                    raise RuntimeError("tidak ada data harga pada rentang waktu ini")
                value = later
            else:
                value = last
        closes.append(value)
        last = value
    return closes, missing


def synthetic_closes(n: int, sigma_per_sec: float = 3e-5, start_price: float = 60000.0,
                     seed: int = 7, jump_prob: float = 0.0, jump_size: float = 0.0) -> list[float]:
    """Harga tiruan (random walk) untuk uji tanpa internet."""
    rng = random.Random(seed)
    price = start_price
    out = []
    for _ in range(n):
        r = rng.gauss(0.0, sigma_per_sec)
        if jump_prob and rng.random() < jump_prob:
            r += rng.choice((-1, 1)) * jump_size
        price *= math.exp(r)
        out.append(round(price, 2))
    return out


# ---------------------------------------------------------------- simulasi
def simulate(closes: list[float], t0: int, cfg: Settings,
             taus: tuple[int, ...] = (60, 30, 20, 10, 5, 3)) -> BacktestResult:
    """``closes[i]`` = harga close candle 1 detik yang dibuka pada detik ``t0 + i``."""
    length = cfg.round_seconds
    vol = VolEstimator(cfg.half_life_fast, cfg.half_life_slow, cfg.vol_floor)
    sigmas: list[float] = []
    for i, close in enumerate(closes):
        vol.update(t0 + i, close)
        sigmas.append(vol.sigma())

    logp = [math.log(c) for c in closes]
    result = BacktestResult(t0=t0, seconds=len(closes), calib={tau: [] for tau in taus})
    first = math.ceil((t0 + WARMUP_SECONDS) / length) * length
    t_end = t0 + len(closes)

    def at(second: int) -> tuple[float, float]:
        """Harga transaksi terakhir & sigma tepat sebelum detik ``second``."""
        idx = second - 1 - t0
        return closes[idx], sigmas[idx]

    for start in range(first, t_end - length + 1, length):
        end = start + length
        strike, _ = at(start)
        final, _ = at(end)
        result.rounds += 1
        if final == strike:
            result.ties += 1
        final_up = final > strike

        for tau in taus:
            price, sigma = at(end - tau)
            p_up = prob_up(price, strike, tau, sigma, cfg.df)
            side_up = p_up >= 0.5
            p_side = p_up if side_up else 1.0 - p_up
            side_won = (final > strike) if side_up else (final < strike)
            result.calib[tau].append((p_up, final_up, p_side, side_won))

        left = int(math.floor(cfg.window_start))
        while left >= cfg.window_end:
            price, sigma = at(end - left)
            p_up = prob_up(price, strike, left, sigma, cfg.df)
            distance = abs(math.log(price / strike))
            biggest = None
            if cfg.guard_factor > 0 and max(p_up, 1 - p_up) >= cfg.min_prob:
                idx = end - left - 1 - t0
                biggest = max_move(logp[max(0, idx - cfg.guard_lookback):idx + 1], left,
                                   min_points=max(60, cfg.guard_lookback // 4))
            decision = decide(p_up, left, cfg, distance, biggest)
            if decision.action == TEMBAK:
                won = final > strike if decision.side == NAIK else final < strike
                result.signals.append(SignalRecord(start, decision.side, decision.prob, left,
                                                   price, strike, final, won))
                break
            left -= 1
    return result


# ---------------------------------------------------------------- laporan
def wilson_upper(losses: int, n: int, z: float = 1.96) -> float:
    """Batas atas (95%) peluang kalah sebenarnya, dari ``losses`` kalah dalam ``n`` sinyal."""
    if n <= 0:
        return 1.0
    p = losses / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return min(1.0, (centre + spread) / denom)


def summarize(res: BacktestResult, cfg: Settings) -> dict:
    """Ringkasan untuk dashboard."""
    n = len(res.signals)
    win_rate = res.wins / n if n else 0.0
    loss_upper = wilson_upper(res.losses, n) if n else 1.0
    return {
        "rounds": res.rounds,
        "signals": n,
        "wins": res.wins,
        "losses": res.losses,
        "win_rate": win_rate,
        "breakeven": win_rate * (1.0 - cfg.fee),
        "safe_breakeven": (1.0 - loss_upper) * (1.0 - cfg.fee),
        "avg_left": sum(s.left for s in res.signals) / n if n else 0.0,
        "avg_prob": sum(s.prob for s in res.signals) / n if n else 0.0,
        "start": res.t0,
        "end": res.t0 + res.seconds,
        "loss_list": [
            {"start": s.start, "side": s.side, "prob": s.prob, "left": s.left,
             "price": s.price, "strike": s.strike, "final": s.final}
            for s in res.signals if not s.won
        ][:20],
    }


def _pct(x: float, digits: int = 1) -> str:
    return f"{x * 100:.{digits}f}%"


def format_report(res: BacktestResult, cfg: Settings, zone: timezone | None = None,
                  max_losses: int = 15) -> str:
    lines: list[str] = []
    add = lines.append
    df_text = "normal" if math.isinf(cfg.df) else f"Student-t df={cfg.df:g}"
    add("=" * 72)
    add(f"BACKTEST {cfg.symbol} | {fmt_time(res.t0, zone, True)} s/d "
        f"{fmt_time(res.t0 + res.seconds, zone, True)}")
    add(f"Ronde diuji: {res.rounds} (seri/harga akhir = target: {res.ties}) | model: {df_text}")
    add("=" * 72)

    add("")
    add("[1] KALIBRASI: apakah peluang model sesuai kenyataan?")
    add("    (model bagus = kolom 'rata2 model' mirip kolom 'menang nyata')")
    for tau, rows in res.calib.items():
        if not rows:
            continue
        brier = sum((p - (1.0 if up else 0.0)) ** 2 for p, up, _, _ in rows) / len(rows)
        add(f"\n  Sisa {tau} detik  (Brier score {brier:.4f}, makin kecil makin baik)")
        add(f"    {'peluang model':<16}{'jumlah':>8}{'rata2 model':>14}{'menang nyata':>15}{'kalah':>7}")
        for lo, hi in zip(BUCKETS[:-1], BUCKETS[1:]):
            sel = [(ps, won) for _, _, ps, won in rows
                   if lo <= ps < hi or (hi == 1.0 and ps == 1.0)]
            if not sel:
                continue
            avg = sum(ps for ps, _ in sel) / len(sel)
            wins = sum(1 for _, won in sel if won)
            label = f"{_pct(lo)}-{_pct(hi)}"
            add(f"    {label:<16}{len(sel):>8}{_pct(avg, 2):>14}{_pct(wins / len(sel), 2):>15}"
                f"{len(sel) - wins:>7}")

    add("")
    add(f"[2] SIMULASI STRATEGI: tembak saat pertama kali peluang >= {_pct(cfg.min_prob)}"
        f" dalam sisa {cfg.window_start:g}..{cfg.window_end:g} detik")
    if cfg.guard_factor > 0:
        add(f"    + penjaga lonjakan: jarak ke target >= {cfg.guard_factor:g} x lonjakan terbesar"
            f" ({cfg.guard_lookback // 60} menit terakhir)")
    else:
        add("    (penjaga lonjakan dimatikan)")
    n = len(res.signals)
    if n == 0:
        add("    Tidak ada sinyal.")
    else:
        win_rate = res.wins / n
        avg_left = sum(s.left for s in res.signals) / n
        avg_prob = sum(s.prob for s in res.signals) / n
        add(f"    Sinyal           : {n} dari {res.rounds} ronde ({_pct(n / res.rounds)})")
        add(f"    Menang / Kalah   : {res.wins} / {res.losses}  -> win rate {_pct(win_rate, 2)}")
        add(f"    Rata-rata        : sisa {avg_left:.1f} detik, peluang model {_pct(avg_prob, 2)}")
        breakeven = win_rate * (1.0 - cfg.fee)
        loss_upper = wilson_upper(res.losses, n)
        safe_breakeven = (1.0 - loss_upper) * (1.0 - cfg.fee)
        add(f"    HARGA IMPAS      : {_pct(breakeven, 2)}  <- peluang di app HARUS di bawah ini")
        add(f"    Impas konservatif: {_pct(safe_breakeven, 2)}  (kemungkinan kalah sebenarnya bisa sampai"
            f" {_pct(loss_upper, 2)}; data terbatas)")
        add("    Untung/rugi per $1 modal bila peluang (harga) di app sebesar:")
        cells = [f"{_pct(q, 0)} -> {(win_rate * (1.0 - cfg.fee) / q - 1.0) * 100:+.2f}%"
                 for q in PRICE_LEVELS]
        add("      " + " | ".join(cells))
        losses = [s for s in res.signals if not s.won]
        if losses:
            add(f"    Contoh kekalahan (maks {max_losses}):")
            for s in losses[:max_losses]:
                add(f"      {fmt_time(s.start, zone, True)} {s.side:<5} peluang {_pct(s.prob, 2)} "
                    f"sisa {s.left:.0f}dtk | harga {s.price:,.2f} target {s.strike:,.2f} "
                    f"akhir {s.final:,.2f}")
    add("")
    add("Catatan: hasil masa lalu bukan jaminan. Satu kekalahan pada harga 99% menghapus")
    add("keuntungan ~99 kemenangan. Strategi hanya untung jika peluang di app tertinggal")
    add("dari kenyataan (harga app < harga impas).")
    return "\n".join(lines)


def run_backtest(cfg: Settings, days: float = 3.0, taus: tuple[int, ...] = (60, 30, 20, 10, 5, 3),
                 zone: timezone | None = None, cache_dir: str | None = "data/cache",
                 synthetic: bool = False) -> BacktestResult:
    end_s = int(time.time()) // cfg.round_seconds * cfg.round_seconds
    seconds = int(days * 86400) + WARMUP_SECONDS
    start_s = end_s - seconds
    if synthetic:
        print("Memakai data tiruan (random walk), bukan data Binance asli.")
        closes = synthetic_closes(seconds, jump_prob=0.001, jump_size=4e-4)
        missing = 0
    else:
        print(f"Mengunduh harga 1 detik {cfg.symbol} ({days:g} hari) dari Binance...")
        closes, missing = load_closes(BinanceRest(timeout=15.0), cfg.symbol, start_s, end_s,
                                      cache_dir, progress=print)
        if missing:
            print(f"  {missing} detik tanpa data diisi harga sebelumnya.")
    res = simulate(closes, start_s, cfg, taus)
    print(format_report(res, cfg, zone))
    return res
