"""Human-readable (Indonesian) reports."""

from __future__ import annotations

from datetime import datetime, timezone

from .analyze import Fingerprint
from .store import Store


def utc(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "-"


def money(x: float | None, sign: bool = False) -> str:
    if x is None:
        return "-"
    s = f"${abs(x):,.0f}" if abs(x) >= 100 else f"${abs(x):,.2f}"
    return ("-" if x < 0 else "+" if sign else "") + s


def short(wallet: str) -> str:
    return f"{wallet[:6]}…{wallet[-4:]}"


def bar(pct: float, width: int = 30) -> str:
    return "█" * round(pct / 100 * width)


def format_fingerprint(fp: Fingerprint, name: str | None) -> str:
    hours = (fp.last_ts - fp.first_ts) / 3600
    out = [
        f"=== {name or '?'} ({short(fp.wallet)}) ===",
        f"Periode data : {utc(fp.first_ts)} → {utc(fp.last_ts)} UTC ({hours:.1f} jam)",
        f"Trade        : {fp.n_trades:,} (BUY {100 * fp.n_buys / fp.n_trades:.0f}%), "
        f"beli {money(fp.buy_usdc)}, jual {money(fp.sell_usdc)}",
        f"Fee          : {money(fp.fees)} | {fp.taker_pct:.0f}% fill sebagai taker (bayar fee), "
        f"{100 - fp.taker_pct:.0f}% maker",
        "Pasar        : " + ", ".join(f"{k} {100 * v / fp.n_trades:.1f}%" for k, v in fp.families.most_common(5)),
        "Sisi dibeli  : " + " / ".join(f"{k} {v:.0f}%" for k, v in fp.outcome_split.items()),
        "",
        f"Pola per pasar (n={fp.n_markets}):",
        f"  Beli dua sisi                 : {fp.both_sides_pct:.0f}% pasar",
    ]
    if fp.pair_cost:
        p10, med, p90 = fp.pair_cost
        out.append(f"  Harga pasangan (avg Up+Down)  : median ${med:.3f}  (p10 ${p10:.3f}, p90 ${p90:.3f})")
    if fp.hedge_ratio_median is not None:
        out.append(f"  Rasio hedge (sisi kecil/besar): median {fp.hedge_ratio_median:.2f}")
    out.append(f"  Modal per pasar               : median {money(fp.usdc_per_market_median)}")
    out.append(f"  Ukuran order (shares)         : median {fp.size_median:.1f}, p90 {fp.size_p90:.1f}")
    if fp.leading_pct is not None:
        out.append(f"  Beli sisi yang sedang unggul  : {fp.leading_pct:.0f}% dari USDC (vs harga spot Binance)")
    if fp.timing:
        out += ["", "Waktu masuk (posisi di dalam jendela pasar):"]
        out += [f"  {k:<16}{v:5.1f}% {bar(v)}" for k, v in fp.timing.items()]

    out += ["", "Per rentang harga (Menang = % share yang benar-benar menang; Edge = Menang - harga, sebelum fee):",
            f"  {'Harga':<8}{'%USDC':>7}{'Bayar':>7}{'Menang':>8}{'Edge':>8}{'Fee':>7}{'PnL':>10}{'Unggul':>8}{'Gerak':>8}"]
    for b in fp.buckets:
        won = f"{100 * b.won:.1f}%" if b.won is not None else "-"
        edge = f"{b.edge_cents:+.1f}¢" if b.edge_cents is not None else "-"
        lead = f"{b.leading_pct:.0f}%" if b.leading_pct is not None else "-"
        move = f"{b.move_bps:.0f}bp" if b.move_bps is not None else "-"
        out.append(f"  {b.label:<8}{b.usdc_pct:>6.1f}%{100 * b.avg_price:>6.1f}¢{won:>8}{edge:>8}"
                   f"{b.fee_cents:>6.2f}¢{money(b.pnl, True):>10}{lead:>8}{move:>8}")
    if any(b.leading_pct is not None for b in fp.buckets):
        out.append("  Unggul = % beli di sisi yang sedang menang menurut harga spot; Gerak = median jarak spot dari harga pembuka")

    out += ["", "Hasil pasar yang sudah selesai (setelah fee):"]
    if fp.resolved:
        out += [
            f"  Pasar selesai : {fp.resolved}, modal {money(fp.resolved_cost)}, "
            f"PnL {money(fp.resolved_pnl, True)} (ROI {fp.roi * 100:+.2f}%), "
            f"tanpa fee {money(fp.resolved_pnl + fp.resolved_fees, True)}",
            f"  Win rate      : {fp.win_rate:.0f}%   | sisi yang dibeli lebih banyak menang: {fp.heavier_won:.0f}%",
            f"  Harga pasangan < $1 (arbitrase sungguhan): {fp.pair_cost_below_1}/{fp.resolved} pasar",
            f"  Rata-rata menang {money(fp.avg_win, True)}, kalah {money(fp.avg_loss, True)}, "
            f"terbaik {money(fp.best, True)}, terburuk {money(fp.worst, True)}",
        ]
    else:
        out.append("  Belum ada pasar yang selesai di data ini.")
    if fp.income:
        out.append("  Rebate/reward : " + ", ".join(f"{k} {money(v)}" for k, v in fp.income.items()))
    return "\n".join(out)


def rank(row) -> str:
    return f"#{row['rank_pnl']:,}" if row and row["rank_pnl"] is not None else "-"


def format_record(store: Store, wallet: str, name: str | None, limit: int = 30) -> str:
    by_ts: dict[int, dict] = {}
    for period in ("ALL", "DAY"):
        for row in store.stats_history(wallet, period):
            d = by_ts.setdefault(row["snap_ts"], {})
            d[period] = row
            d["value"] = row["value"]
    if not by_ts:
        return "Belum ada snapshot. Jalankan `sync` atau `run` dulu."
    out = [f"Rekam jejak {name or short(wallet)} (snapshot leaderboard, UTC)",
           f"{'Waktu':<18}{'PnL total':>13}{'Rank':>12}{'PnL 24 jam':>13}{'Rank':>8}{'Portfolio':>12}"]
    for ts in sorted(by_ts)[-limit:]:
        d = by_ts[ts]
        a, day = d.get("ALL"), d.get("DAY")
        out.append(f"{utc(ts):<18}{money(a['pnl'] if a else None, True):>13}{rank(a):>12}"
                   f"{money(day['pnl'] if day else None, True):>13}{rank(day):>8}{money(d.get('value')):>12}")
    return "\n".join(out)
