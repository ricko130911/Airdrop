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
          "detail"]
RESULTS = ("TERISI", "GAGAL", "TIDAK JELAS")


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
        for key in ("harga_quote", "harga_terburuk", "harga_batas"):
            if isinstance(row[key], float):
                row[key] = f"{row[key]:.4f}"
        if isinstance(row["sisa_detik"], float):
            row["sisa_detik"] = f"{row['sisa_detik']:.1f}"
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
        with self.lock:
            rows = list(self.rows)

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
        data["recent_failed"] = [r for r in rows if r.get("hasil") == "GAGAL"][-recent:][::-1]
        return data
