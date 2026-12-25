"""Catatan simulasi dan ketepatan model, disimpan sebagai CSV agar mudah dibuka."""
from __future__ import annotations

import csv
import datetime as dt
import json
import os

TRADES = ("waktu", "ronde", "sisi", "harga", "share", "bayar", "peluang", "hasil", "laba")
ROUNDS = ("ronde", "target", "akhir", "peluang_up", "sisa", "hasil")


class Journal:
    def __init__(self, folder: str, modal: float, zona: float = 7.0):
        self.folder, self.modal = folder, modal
        self.zone = dt.timezone(dt.timedelta(hours=zona))
        os.makedirs(folder, exist_ok=True)
        self.trades = self._read("transaksi.csv")
        self.profit = sum(float(t["laba"]) for t in self.trades)
        self.wins = sum(t["hasil"] == "MENANG" for t in self.trades)
        self.rounds, self._right, self._expected = 0, 0, 0.0
        for row in self._read("ronde.csv"):
            self._count(float(row["peluang_up"]), row["hasil"])
        self.position = None  # posisi simulasi yang belum selesai
        path = self._path("posisi.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as file:
                self.position = json.load(file)

    def _path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def _read(self, name: str) -> list[dict]:
        if not os.path.exists(self._path(name)):
            return []
        with open(self._path(name), newline="", encoding="utf-8") as file:
            return list(csv.DictReader(file))

    def _append(self, name: str, columns, row: dict) -> None:
        path = self._path(name)
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, columns)
            if new:
                writer.writeheader()
            writer.writerow(row)

    def stamp(self, epoch: float) -> str:
        return dt.datetime.fromtimestamp(epoch, self.zone).strftime("%Y-%m-%d %H:%M:%S")

    # --- simulasi ---

    @property
    def balance(self) -> float:
        held = self.position["bayar"] if self.position else 0.0
        return self.modal + self.profit - held

    def today(self, now: float) -> float:
        day = self.stamp(now)[:10]
        return sum(float(t["laba"]) for t in self.trades if t["waktu"][:10] == day)

    def buy(self, now: float, start: int, side: str, price: float, shares: int, cost: float, p: float) -> None:
        self.position = {"waktu": self.stamp(now), "ronde": start, "sisi": side, "harga": round(price, 4),
                         "share": shares, "bayar": round(cost, 4), "peluang": round(p, 4)}
        with open(self._path("posisi.json"), "w", encoding="utf-8") as file:
            json.dump(self.position, file)

    def settle(self, result: str) -> dict:
        """Selesaikan posisi terbuka dengan hasil UP atau DOWN."""
        won = self.position["sisi"] == result
        profit = (self.position["share"] if won else 0) - self.position["bayar"]
        trade = {**self.position, "hasil": "MENANG" if won else "KALAH", "laba": round(profit, 4)}
        self._append("transaksi.csv", TRADES, trade)
        self.trades.append(trade)
        self.profit += profit
        self.wins += won
        self.drop()
        return trade

    def drop(self) -> None:
        self.position = None
        if os.path.exists(self._path("posisi.json")):
            os.remove(self._path("posisi.json"))

    # --- ketepatan model ---

    def record(self, start: int, target: float, final: float, p_up: float, left: int, result: str) -> None:
        row = {"ronde": start, "target": round(target, 2), "akhir": round(final, 2),
               "peluang_up": round(p_up, 4), "sisa": left, "hasil": result}
        self._append("ronde.csv", ROUNDS, row)
        self._count(row["peluang_up"], result)

    def _count(self, p_up: float, result: str) -> None:
        self.rounds += 1
        self._right += (p_up >= 0.5) == (result == "UP")
        self._expected += max(p_up, 1 - p_up)

    def accuracy(self) -> tuple[int, float, float]:
        """(jumlah ronde, tepat, harapan). Keduanya mirip = peluang bot bisa dipercaya."""
        n = self.rounds or 1
        return self.rounds, self._right / n, self._expected / n
