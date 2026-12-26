"""Catatan setiap order uang asli dan hasilnya (terisi / gagal), untuk melihat seberapa sering order gagal.

File CSV ``order_live.csv`` di folder data. Order yang gagal tidak memakai uang, jadi tidak masuk
pembukuan taruhan; tanpa catatan ini kegagalan hanya terlihat di log/Telegram.
"""

from __future__ import annotations

import csv
import os
import threading
import time

FIELDS = ["waktu", "market", "sisi", "jumlah", "harga_quote", "harga_terburuk", "harga_batas",
          "slippage_bps", "sisa_detik", "percobaan", "order_id", "hasil", "status_binance", "detik_proses",
          "detail", "likuiditas", "ask_terbaik", "catatan", "jenis"]
RESULTS = ("TERISI", "GAGAL", "TIDAK JELAS")
SALE = "jual"                    # kolom jenis: order jual (selain itu pembelian; "murah" = Mode Rutin beli murah)


def is_sale(row: dict) -> bool:
    return row.get("jenis") == SALE


class OrderLog:
    def __init__(self, path: str | None, keep: int = 1000) -> None:
        self.path = path
        self.keep = keep
        self.lock = threading.Lock()
        self.rows: list[dict] = []
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            if os.path.exists(path):
                with open(path, newline="", encoding="utf-8") as fh:
                    reader = csv.DictReader(fh)
                    self.rows = [r for r in reader if r.get("hasil")][-keep:]
                    header = reader.fieldnames
                if header and header != FIELDS:
                    self._rewrite()          # file lama: tambahkan kolom baru (mis. 'detail')

    def _rewrite(self) -> None:
        rows = [{k: (r.get(k) or "") for k in FIELDS} for r in self.rows]
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp, self.path)
        self.rows = rows

    def add(self, **row: object) -> dict:
        row = {k: ("" if row.get(k) is None else row.get(k)) for k in FIELDS}
        row["waktu"] = row["waktu"] or f"{time.time():.0f}"
        for key in ("harga_quote", "harga_terburuk", "harga_batas", "ask_terbaik"):
            if isinstance(row[key], float):
                row[key] = f"{row[key]:.4f}"
        if isinstance(row["sisa_detik"], float):
            row["sisa_detik"] = f"{row['sisa_detik']:.1f}"
        if isinstance(row["likuiditas"], float):
            row["likuiditas"] = f"{row['likuiditas']:.2f}"
        if isinstance(row["detik_proses"], float):
            row["detik_proses"] = f"{row['detik_proses']:.1f}"
        with self.lock:
            self.rows.append(row)
            self.rows = self.rows[-self.keep:]
            if self.path:
                new_file = not os.path.exists(self.path) or os.path.getsize(self.path) == 0
                with open(self.path, "a", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
                    if new_file:
                        writer.writeheader()
                    writer.writerow(row)
        return dict(row)

    def summary(self, recent: int = 5) -> dict:
        """Hitungan order beli (total & per market) dan, terpisah, order jual (``sales``)."""
        with self.lock:
            rows = [r for r in self.rows if not is_sale(r)]
            sales = [r for r in self.rows if is_sale(r)]

        def count(items: list[dict]) -> dict:
            out = {"total": len(items), "filled": 0, "failed": 0, "unclear": 0}
            for r in items:
                key = {"TERISI": "filled", "GAGAL": "failed"}.get(r.get("hasil"), "unclear")
                out[key] += 1
            out["fail_rate"] = out["failed"] / out["total"] if out["total"] else None
            return out

        by_market: dict[str, list[dict]] = {}
        for r in rows:
            by_market.setdefault(r.get("market") or "?", []).append(r)
        data = count(rows)
        data["by_market"] = {m: count(items) for m, items in by_market.items()}
        data["sales"] = count(sales)
        data["recent_failed"] = [r for r in rows if r.get("hasil") == "GAGAL"][-recent:][::-1]
        return data


# ---------------------------------------------------------------------------------- analisis
def _num(value: object) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _bucket(value: float | None, edges: list[tuple[float, str]], last: str) -> str | None:
    if value is None:
        return None
    for limit, name in edges:
        if value < limit:
            return name
    return last


# Dimensi analisis: (judul, fungsi baris -> nama kelompok). Urutan kelompok mengikuti daftar.
DIMENSIONS: list[tuple[str, list[str], object]] = [
    ("Sisa waktu saat order dikirim", ["< 15 dtk", "15–30 dtk", "30–60 dtk", "60–120 dtk", ">= 120 dtk"],
     lambda r: _bucket(_num(r.get("sisa_detik")), [(15, "< 15 dtk"), (30, "15–30 dtk"), (60, "30–60 dtk"),
                                                   (120, "60–120 dtk")], ">= 120 dtk")),
    ("Ruang harga (quote vs batas layak)", ["< 1%", "1–3%", "3–6%", ">= 6%"],
     lambda r: _bucket(_room(r), [(1, "< 1%"), (3, "1–3%"), (6, "3–6%")], ">= 6%")),
    ("Toleransi slippage", ["< 1%", "1–3%", "3–5%", ">= 5%"],
     lambda r: _bucket((_num(r.get("slippage_bps")) or 0) / 100 if r.get("slippage_bps") not in (None, "") else None,
                       [(1, "< 1%"), (3, "1–3%"), (5, "3–5%")], ">= 5%")),
    ("Harga quote", ["< 70¢", "70–85¢", "85–95¢", ">= 95¢"],
     lambda r: _bucket(_num(r.get("harga_quote")), [(0.70, "< 70¢"), (0.85, "70–85¢"), (0.95, "85–95¢")], ">= 95¢")),
    ("Jumlah taruhan", ["<= $2.50", "$2.50–10", "$10–20", "> $20"],
     lambda r: _bucket(_num(r.get("jumlah")), [(2.505, "<= $2.50"), (10, "$2.50–10"), (20.005, "$10–20")], "> $20")),
    ("Jumlah ÷ likuiditas", ["< 25%", "25–50%", "50–75%", ">= 75%"],
     lambda r: _bucket(_share(r), [(25, "< 25%"), (50, "25–50%"), (75, "50–75%")], ">= 75%")),
    ("Percobaan ke-", ["1", "2", "3", "4+"],
     lambda r: (lambda t: None if t is None else ("4+" if t >= 4 else str(int(t))))(_num(r.get("percobaan")))),
    ("Durasi market", ["5m", "15m", "1h"],
     lambda r: (str(r.get("market") or "").split() or ["?"])[-1]),
]


def _room(row: dict) -> float | None:
    quote, limit = _num(row.get("harga_quote")), _num(row.get("harga_batas"))
    if not quote or not limit:
        return None
    return (1.0 - quote / limit) * 100


def _share(row: dict) -> float | None:
    amount, liquidity = _num(row.get("jumlah")), _num(row.get("likuiditas"))
    if not amount or not liquidity:
        return None
    return amount / liquidity * 100


def analyze(rows: list[dict], min_rows: int = 5) -> dict:
    """Pecah order beli uang asli per kelompok (sisa waktu, ruang harga, slippage, harga, ukuran, ...)
    dan tandai kelompok yang gagalnya jauh di atas rata-rata. Order jual (jual cepat) hanya dihitung (``sales``)."""
    sales, rows = [r for r in rows if is_sale(r)], [r for r in rows if not is_sale(r)]
    done = [r for r in rows if r.get("hasil") in ("TERISI", "GAGAL")]
    failed = sum(1 for r in done if r["hasil"] == "GAGAL")
    overall = failed / len(done) if done else None
    out = {"total": len(rows), "decided": len(done), "failed": failed, "fail_rate": overall,
           "unclear": len(rows) - len(done), "dimensions": [], "warnings": [], "good": [],
           "sales": {"total": len(sales), "filled": sum(1 for r in sales if r.get("hasil") == "TERISI"),
                     "failed": [r for r in sales if r.get("hasil") == "GAGAL"][-3:]}}
    for title, order, key in DIMENSIONS:
        groups: dict[str, list[int]] = {}
        for r in done:
            name = key(r)
            if name is None:
                continue
            g = groups.setdefault(name, [0, 0])
            g[0] += 1
            g[1] += r["hasil"] == "GAGAL"
        names = [n for n in order if n in groups] + sorted(n for n in groups if n not in order)
        rows_out = [{"name": n, "n": groups[n][0], "failed": groups[n][1],
                     "rate": groups[n][1] / groups[n][0]} for n in names]
        out["dimensions"].append({"title": title, "groups": rows_out})
        if overall is None:
            continue
        for g in rows_out:
            if g["n"] >= min_rows and g["rate"] >= overall + 0.15:
                out["warnings"].append((title, g))
            elif g["n"] >= min_rows and g["rate"] <= overall - 0.15:
                out["good"].append((title, g))
    fail_secs = [_num(r.get("detik_proses")) for r in done if r["hasil"] == "GAGAL"]
    ok_secs = [_num(r.get("detik_proses")) for r in done if r["hasil"] == "TERISI"]
    fail_secs = [s for s in fail_secs if s is not None]
    ok_secs = [s for s in ok_secs if s is not None]
    out["seconds_failed"] = sum(fail_secs) / len(fail_secs) if fail_secs else None
    out["seconds_filled"] = sum(ok_secs) / len(ok_secs) if ok_secs else None
    return out


def format_analysis(data: dict, recent: list[dict] | None = None) -> str:
    def bar(rate: float) -> str:
        n = int(round(rate * 10))
        return "█" * n + "·" * (10 - n)

    lines = ["ANALISIS ORDER UANG ASLI (data/order_live.csv)"]
    sales = data["sales"]
    if sales["total"]:
        lines.append(f"Order JUAL: {sales['total']} · {sales['filled']} terjual")
        lines += [f"  gagal: {r.get('market', '?')} {r.get('sisi', '')} {r.get('status_binance') or ''} "
                  f"{r.get('detail') or r.get('catatan') or ''}".rstrip() for r in sales["failed"]]
        lines.append("Order BELI:")
    if not data["total"]:
        return "\n".join(lines + ["Belum ada order uang asli yang tercatat."])
    rate = data["fail_rate"]
    lines.append(f"Total {data['total']} order · {data['decided'] - data['failed']} terisi · {data['failed']} gagal"
                 + (f" ({rate:.0%})" if rate is not None else "")
                 + (f" · {data['unclear']} belum jelas" if data["unclear"] else ""))
    if data.get("seconds_failed") is not None or data.get("seconds_filled") is not None:
        lines.append("Lama proses rata-rata: "
                     + (f"terisi {data['seconds_filled']:.1f} dtk" if data.get("seconds_filled") is not None else "")
                     + (" · " if data.get("seconds_failed") is not None and data.get("seconds_filled") is not None else "")
                     + (f"gagal {data['seconds_failed']:.1f} dtk" if data.get("seconds_failed") is not None else ""))
    for dim in data["dimensions"]:
        if not dim["groups"]:
            continue
        lines += ["", f"{dim['title']}:"]
        for g in dim["groups"]:
            lines.append(f"  {g['name']:<11} {g['n']:>4} order {g['failed']:>4} gagal  {g['rate']:>4.0%}  {bar(g['rate'])}")
    lines += ["", "Kesimpulan otomatis:"]
    if data["warnings"]:
        for title, g in data["warnings"]:
            lines.append(f"  ⚠ gagal tinggi — {title.lower()}: {g['name']} ({g['failed']}/{g['n']} = {g['rate']:.0%})")
    if data["good"]:
        for title, g in data["good"]:
            lines.append(f"  ✓ jarang gagal — {title.lower()}: {g['name']} ({g['failed']}/{g['n']} = {g['rate']:.0%})")
    if not data["warnings"] and not data["good"]:
        lines.append("  belum ada pola jelas (butuh >= 5 order per kelompok)")
    if recent:
        lines += ["", "Gagal terakhir:"]
        for r in recent:
            lines.append(f"  {r.get('market', '?'):<11} {r.get('sisi', '')} ${_num(r.get('jumlah')) or 0:,.2f} "
                         f"quote {r.get('harga_quote') or '–'} batas {r.get('harga_batas') or '–'} "
                         f"slip {r.get('slippage_bps') or '–'}bps sisa {r.get('sisa_detik') or '–'}dtk "
                         f"coba {r.get('percobaan') or 1}"
                         + (f" likuiditas ${r['likuiditas']}" if r.get("likuiditas") else "")
                         + (f" [{r['catatan']}]" if r.get("catatan") else ""))
    return "\n".join(lines)
