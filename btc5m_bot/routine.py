"""Mode Rutin (BOT_RUTIN=ya): paling banyak satu taruhan kecil yang tetap, mis. $2, per ronde 5 menit kripto.

Aturan belinya di ``edge.assess_routine``, dua jalur: HAMPIR PASTI (harga tinggi, untung kecil) dan UNTUNG
BESAR (harga murah, mis. untung 40-60% bila menang). Modul ini bagian yang belajar dan menjaga:

  1. PELUANG AKHIR. Model dan harga app masing-masing tahu sebagian, jadi keduanya digabung:
     logit(peluang) = a + b*logit(model) + c*logit(harga app). Titik awalnya setengah-setengah.
  2. BELAJAR. Tiap ronde yang dipantau dicatat di ``data/rutin.csv`` bersama hasilnya, dibeli atau tidak.
     Tiap jam a, b, c tiap jalur dihitung ulang: gabungan semua koin -> per koin -> khusus order uang asli
     yang TERISI. Yang terakhir penting: order yang terisi cenderung yang harganya sedang turun, jadi
     menangnya sedikit lebih jarang daripada dugaan saat memutuskan. Dipakai setelah MIN_FIT catatan;
     sebelum itu jalur hampir pasti memakai titik awal dan jalur untung besar belum membeli.
  3. REM. Bila hasil taruhan terakhir jelas merugi, uang asli istirahat sendiri, aturan yang sama lanjut
     di simulasi, dan uang asli jalan lagi sendiri setelah hasilnya pulih.
  4. ADU ATURAN. Dicatat juga apa hasilnya, tanpa uang, bila ambang peluangnya 90/92/94/96% dan bila
     jalur untung besar dibeli di setiap ronde tanpa pilih-pilih.
"""

from __future__ import annotations

import csv
import math
import os
import textwrap
import threading
import time
from dataclasses import dataclass

from .edge import with_fee
from .learning import HALF_LIFE, PRIOR_SD, START, expit, fit, logit
from .ledger import OPEN, result_key

SOURCE = "edge-rutin"                # sumber di buku taruhan (simulasi: "simulasi-edge-rutin")
GAIN_SOURCE = "edge-rutin-untung"    # jalur untung besar
SURE, GAIN = "pasti", "untung"       # jalur
GAIN_BELOW = 0.75                    # harga app di bawah ini = jalur untung besar
FIELDS = ["waktu", "ronde", "aset", "sisi", "sisa_detik", "p_model", "harga", "p_akhir", "belajar", "lolos",
          "beli", "menang"]
# Data belajar jalur hampir pasti: saat pertama gabungan setengah-setengah mencapai 90% / 95%. Jalur untung
# besar: saat pertama harganya masuk ("u") dan saat pertama gabungannya 3 poin di atas harga ("u3").
LEARN_AT = (90, 95)
LEARN_MIN_PROB, LEARN_PRICE = 0.85, (0.80, 0.985)
MIN_FIT = 400                        # catatan per jalur sebelum hasil belajar dipakai (3 koin: ±½ hari)
TRIALS = (90, 92, 94, 96)            # adu ambang (persen)
ASSET_SD = (0.2, 0.2, 0.2)           # pergeseran per koin dari hasil gabungan
REAL_SD = (0.3, 0.1, 0.1)            # pergeseran order terisi dari hasil koinnya (terutama a)
REFIT_EVERY = 3600.0
KEEP, FILE_MAX = 40_000, 80_000      # ±2 minggu catatan 3 koin
PENDING_MAX = 2 * 3600.0
# Rem: 400 taruhan terakhir (maks 3 hari). Rugi sejauh 1,5 simpangan baku -> istirahat; pulih di -1.
BRAKE_WINDOW, BRAKE_LAST, BRAKE_MIN = 3 * 86400.0, 400, 100
REST_Z, RESUME_Z = -1.5, -1.0


def zone_of(ask: float) -> str:
    """Jalur menurut harga app."""
    return GAIN if ask < GAIN_BELOW else SURE


def _marks(text: str) -> tuple[str, ...]:
    return tuple(x for x in text.split(";") if x)


@dataclass(slots=True)
class Row:
    """Satu saat yang dicatat di satu ronde, dan hasil rondenya (``won`` None = belum selesai)."""
    time: float
    start: int
    asset: str
    side: str
    left: float
    p: float                         # peluang model
    ask: float                       # harga app
    q: float                         # peluang akhir (gabungan) saat itu
    learn: tuple[str, ...] = ()      # tanda belajar yang pertama tercapai di saat ini
    passed: tuple[str, ...] = ()     # aturan beli yang pertama lolos di saat ini ("90".."96", "u")
    buy: str = ""                    # "" | asli | simulasi | gagal
    won: bool | None = None

    def to_csv(self) -> dict:
        return dict(zip(FIELDS, (f"{self.time:.0f}", self.start, self.asset, self.side, f"{self.left:.0f}",
                                 f"{self.p:.4f}", f"{self.ask:.4f}", f"{self.q:.4f}",
                                 ";".join(self.learn), ";".join(self.passed), self.buy, int(bool(self.won)))))

    @classmethod
    def from_csv(cls, r: dict) -> "Row":
        return cls(float(r["waktu"]), int(r["ronde"]), r["aset"], r["sisi"], float(r["sisa_detik"]),
                   float(r["p_model"]), float(r["harga"]), float(r["p_akhir"]), _marks(r["belajar"]),
                   _marks(r["lolos"]), r["beli"], {"0": False, "1": True}[r["menang"]])


class RoutineBook:
    """Catatan & bobot Mode Rutin, dipakai bersama semua koin. Aman dipanggil dari beberapa thread."""

    def __init__(self, path: str | None = None, trim: bool = False) -> None:
        """``trim``: pangkas berkas yang terlalu besar (hanya bot; perintah btc5m-rutin cuma membaca)."""
        self.path = path
        self.lock = threading.Lock()
        self.rows: list[Row] = []
        self.pending: dict[tuple[str, int], list[Row]] = {}
        self.params: dict[tuple, tuple] = {}     # (jalur, "semua" / "BTC" / "BTC:asli") -> (a, b, c)
        self.count = {SURE: 0, GAIN: 0}          # catatan belajar tiap jalur
        self.version = 0
        self.last_fit = 0.0
        self._fitting = False
        self._load(trim)
        self.refit()

    # ------------------------------------------------------------------ berkas
    def _load(self, trim: bool) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        rows = []
        with open(self.path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                try:
                    rows.append(Row.from_csv(r))
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue                     # baris terpotong (mis. VPS mati saat menulis)
        self.rows = rows[-KEEP:]
        if trim and len(rows) > FILE_MAX:
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(r.to_csv() for r in self.rows)
            os.replace(tmp, self.path)

    def _append(self, rows: list[Row]) -> None:
        if not self.path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        new = not os.path.exists(self.path) or os.path.getsize(self.path) == 0
        with open(self.path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            if new:
                writer.writeheader()
            writer.writerows(r.to_csv() for r in rows)

    # ------------------------------------------------------------------ dipakai engine
    def weights(self, asset: str, real: bool = False, zone: str = SURE) -> tuple:
        for name in ((f"{asset}:asli",) if real else ()) + (asset, "semua"):
            if (zone, name) in self.params:
                return self.params[zone, name]
        return START

    def prob(self, asset: str, p: float, ask: float, real: bool = False) -> float:
        """Peluang akhir. ``real``: untuk order uang asli (ikut belajar dari order yang terisi)."""
        a, b, c = self.weights(asset, real, zone_of(ask))
        return expit(a + b * logit(p) + c * logit(ask))

    def gain_wait(self) -> str:
        """Alasan jalur untung besar belum boleh membeli ("" = boleh)."""
        if (GAIN, "semua") in self.params:
            return ""
        return f"masih belajar ({min(self.count[GAIN], MIN_FIT)}/{MIN_FIT} catatan)"

    def see(self, asset: str, start: int, side: str, left: float, p: float, ask: float, q: float,
            passed: set[str], now: float, gain: bool = False) -> None:
        """Catat saat ini bila ada tanda yang baru pertama kali tercapai di ronde ini. ``gain``: harganya
        masuk jalur untung besar."""
        learn: set[str] = set()
        even = expit(START[0] + START[1] * logit(p) + START[2] * logit(ask))
        if gain:
            learn = {"u"} | ({"u3"} if even - with_fee(ask) >= 0.03 else set())
        elif p >= LEARN_MIN_PROB and LEARN_PRICE[0] <= ask <= LEARN_PRICE[1]:
            learn = {str(t) for t in LEARN_AT if even >= t / 100}
        with self.lock:
            rows = self.pending.get((asset, start), [])
            learn -= {t for r in rows for t in r.learn}
            passed = passed - {t for r in rows for t in r.passed}
            if learn or passed:
                self.pending.setdefault((asset, start), []).append(
                    Row(now, start, asset, side, left, p, ask, q, tuple(sorted(learn)), tuple(sorted(passed))))

    def order(self, asset: str, start: int, side: str, left: float, p: float, ask: float, q: float,
              kind: str, now: float) -> Row:
        """Catat pembelian ("asli" / "simulasi"). Ordernya ternyata gagal: ubah ``buy`` menjadi "gagal"."""
        row = Row(now, start, asset, side, left, p, ask, q, buy=kind)
        with self.lock:
            self.pending.setdefault((asset, start), []).append(row)
        return row

    def settle(self, asset: str, start: int, winner: str | None, now: float) -> None:
        """Ronde selesai. ``winner`` None = hasil tidak pasti (seri): catatan dibuang."""
        with self.lock:
            rows = self.pending.pop((asset, start), [])
            for old in [k for k in self.pending if k[1] < now - PENDING_MAX]:
                del self.pending[old]
            if not rows or winner is None:
                return
            for r in rows:
                r.won = r.side == winner
                self.count[zone_of(r.ask)] += bool(r.learn)      # dihitung ulang tepat saat belajar
            self.rows = (self.rows + rows)[-KEEP:]
            self.version += 1
            self._append(rows)
            if self._fitting or now - self.last_fit < REFIT_EVERY:
                return
            self._fitting = True
        threading.Thread(target=self._refit_job, args=(now,), name="belajar-rutin", daemon=True).start()

    def _refit_job(self, now: float) -> None:
        try:
            self.refit(now)
        finally:
            self._fitting = False

    # ------------------------------------------------------------------ belajar
    def refit(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        with self.lock:
            rows = list(self.rows)
        count: dict[tuple, int] = {}             # dua catatan di ronde yang sama dihitung setengah-setengah
        for r in rows:
            if r.learn:
                key = (zone_of(r.ask), r.asset, r.start)
                count[key] = count.get(key, 0) + 1
        seen: dict[str, dict[str, list]] = {SURE: {}, GAIN: {}}
        filled: dict[tuple, list] = {}
        for r in rows:
            zone = zone_of(r.ask)
            point = (logit(r.p), logit(r.ask), 1.0 if r.won else 0.0)
            weight = 0.5 ** (max(now - r.time, 0.0) / HALF_LIFE)
            if r.learn:
                seen[zone].setdefault(r.asset, []).append((*point, weight / count[zone, r.asset, r.start]))
            if r.buy == "asli":
                filled.setdefault((zone, r.asset), []).append((*point, weight))
        params: dict[tuple, tuple] = {}
        for zone, coins in seen.items():
            self.count[zone] = sum(len(pts) for pts in coins.values())
            if self.count[zone] < MIN_FIT:
                continue
            params[zone, "semua"] = fit([pt for pts in coins.values() for pt in pts], START, PRIOR_SD)
            for asset, pts in coins.items():
                params[zone, asset] = fit(pts, params[zone, "semua"], ASSET_SD)
                if (zone, asset) in filled:
                    params[zone, f"{asset}:asli"] = fit(filled[zone, asset], params[zone, asset], REAL_SD)
        with self.lock:
            self.params, self.last_fit = params, now
            self.version += 1

    def recent(self, asset: str, since: float) -> list[Row]:
        """Catatan selesai satu koin sejak ``since`` (terbaru di belakang)."""
        out = []
        with self.lock:
            for r in reversed(self.rows):
                if r.time < since:
                    break
                if r.asset == asset:
                    out.append(r)
        return out[::-1]

    def failed(self, since: float, until: float) -> int:
        """Jumlah order uang asli yang gagal di ronde yang mulai dalam [since, until)."""
        with self.lock:
            return sum(1 for r in self.rows if r.buy == "gagal" and since <= r.start < until)


# ---------------------------------------------------------------------------------- rem & ringkasan
def is_routine(bet: dict) -> bool:
    return SOURCE in str(bet.get("sumber") or "")


def is_gain(bet: dict) -> bool:
    """Taruhan jalur untung besar."""
    return GAIN_SOURCE in str(bet.get("sumber") or "")


def brake(bets: list[dict], resting: bool) -> str:
    """Alasan uang asli harus istirahat ("" = jalan). ``bets``: taruhan Mode Rutin market ini, urut waktu.

    ``resting``: sedang istirahat, jadi butuh hasil yang lebih baik untuk mulai lagi daripada untuk lanjut."""
    done = [b for b in bets if b["status"] != OPEN][-BRAKE_LAST:]
    if len(done) < BRAKE_MIN:
        return ""
    gains = [float(b["pnl"]) / float(b["jumlah"]) for b in done]
    mean = sum(gains) / len(gains)
    sd = math.sqrt(sum((g - mean) ** 2 for g in gains) / (len(gains) - 1))
    z = mean / (sd / math.sqrt(len(gains))) if sd > 0 else math.copysign(9.0, mean)
    if z > (RESUME_Z if resting else REST_Z):
        return ""
    t = tally(done)
    return (f"rem otomatis: {len(done)} taruhan terakhir {t['wins']}/{t['losses']} "
            f"({'−' if t['pnl'] < 0 else '+'}${abs(t['pnl']):,.2f}) -> uang asli istirahat, dicoba di simulasi "
            "sampai hasilnya pulih")


def tally(bets: list[dict]) -> dict:
    """Jumlah, menang/kalah, untung/rugi dan harga beli rata-rata."""
    done = [b for b in bets if b["status"] != OPEN]
    wins = sum(1 for b in done if result_key(b) == "wins")
    staked, paid = sum(b["jumlah"] for b in done), sum(b["untuk_dimenangkan"] for b in done)
    return {"bought": len(bets), "wins": wins, "losses": len(done) - wins,
            "pnl": round(sum(b["pnl"] for b in done), 2), "price": staked / paid if paid else None}


def trial_table(rows: list[Row], stake: float) -> list[dict]:
    """Adu aturan: hasil bila tiap aturan membeli ``stake`` di saat pertama lolos. ``at``: ambang peluang
    ("94"), "u" = jalur untung besar yang dipilih bot, "semua u" = jalur itu di tiap ronde yang ada harganya."""
    out = []
    marks = sorted({t for r in rows for t in r.passed if t.isdigit()} | {str(t) for t in TRIALS})
    for at in [*marks, "u", "semua u"]:
        hit = [r for r in rows if ("u" in r.learn if at == "semua u" else at in r.passed)]
        wins = sum(1 for r in hit if r.won)
        pnl = sum(stake / with_fee(r.ask) - stake if r.won else -stake for r in hit)
        out.append({"at": at, "rounds": len(hit), "wins": wins, "pnl": round(pnl, 2),
                    "price": sum(r.ask for r in hit) / len(hit) if hit else None})
    return out


def market_report(book: RoutineBook, asset: str, real: list[dict], sim: list[dict], now: float,
                  hours: float, stake: float, live: bool) -> dict:
    """Hasil Mode Rutin satu koin selama ``hours`` terakhir (0 = semua). ``real``/``sim``: taruhan Mode Rutin
    koin itu di buku uang asli / simulasi pada periode ini; ``live``: market ini memakai uang asli."""
    rows = book.recent(asset, now - hours * 3600 if hours > 0 else 0.0)
    first = min([r.time for r in rows[:1]] + [b["waktu"] for b in (real + sim)], default=now)
    bought = [r for r in rows if r.buy in ("asli", "simulasi")]
    _, b, c = book.weights(asset, live)
    b, c = max(b, 0.0), max(c, 0.0)
    mine = real if live else sim
    return {
        "asset": asset, "live": live, "hours": hours,
        "rounds": max(round((now - first) / 300), len(real) + len(sim)),
        "real": tally(real), "sim": tally(sim), "gain": tally([x for x in mine if is_gain(x)]),
        "gain_wait": book.gain_wait(), "learned": (SURE, "semua") in book.params,
        "failed": sum(1 for r in rows if r.buy == "gagal"),
        "expected": sum(r.q for r in bought) / len(bought) if bought else None,
        "actual": sum(1 for r in bought if r.won) / len(bought) if bought else None,
        "trials": trial_table(rows, stake),
        "market_weight": c / (b + c) if b + c > 0 else None,
    }


def _money(v: float) -> str:
    return f"{'−' if v < 0 else '+'}${abs(v):,.2f}"


def gain_state(report: dict) -> str:
    """Keadaan jalur untung besar satu koin: masih belajar, atau hasilnya."""
    g = report["gain"]
    if report["gain_wait"] and not g["bought"]:
        return report["gain_wait"]
    return f"{g['bought']} taruhan" + (f", {g['wins']}/{g['losses']} {_money(g['pnl'])}" if g["wins"] or g["losses"] else "")


def format_routine(reports: list[dict], threshold: float, when: str, gain: str = "") -> str:
    """Laporan btc5m-rutin (lebar <= 44 kolom untuk HP). ``gain``: untung jalur untung besar ("" = mati)."""
    hours = reports[0]["hours"] if reports else 24
    lines = ["🔁 MODE RUTIN · " + (f"{hours:g} jam terakhir" if hours > 0 else "sejak awal"), f"dibaca {when}"]
    for r in reports:
        lines += ["", f"{r['asset']} 5m · {'💰 uang asli' if r['live'] else '🧪 simulasi'}"]
        if r.get("rest"):
            lines.append("  ⏸ rem otomatis: uang asli istirahat")
        for name, t in (("uang asli", r["real"]), ("simulasi", r["sim"])):
            if not t["bought"] and (name == "uang asli") != r["live"]:
                continue
            lines.append(f"  {name}: dibeli {t['bought']} dari {r['rounds']} ronde"
                         + (f" ({t['bought'] / r['rounds']:.0%})" if r["rounds"] else ""))
            if t["wins"] or t["losses"]:
                lines.append(f"    {t['wins']} menang / {t['losses']} kalah · {_money(t['pnl'])}")
                lines.append(f"    harga beli rata-rata {t['price']:.1%}")
        if gain:
            lines += textwrap.wrap(f"jalur untung {gain}: {gain_state(r)}", 42, initial_indent="  ",
                                   subsequent_indent="    ")
        if r["expected"] is not None:
            lines.append(f"  dugaan menang {r['expected']:.1%}, nyata {r['actual']:.1%}")
        if r["failed"]:
            lines.append(f"  order gagal {r['failed']} (uang tidak terpakai)")
        if r["market_weight"] is not None:
            lines.append(f"  bobot: model {1 - r['market_weight']:.0%} · harga app {r['market_weight']:.0%}"
                         + ("" if r["learned"] else " (awal)"))
        if any(t["rounds"] for t in r["trials"]):
            lines += ["  Adu aturan (tanpa uang, $ per ronde sama):", "  aturan   ronde menang harga   hasil"]
            for t in r["trials"]:
                if not t["at"].isdigit() and not gain:
                    continue
                name = f"≥ {t['at']}%" if t["at"].isdigit() else {"u": "untung", "semua u": "untung*"}[t["at"]]
                used = t["at"] in (str(round(threshold * 100)), "u")
                won = f"{t['wins'] / t['rounds']:.0%}" if t["rounds"] else "–"
                price = f"{t['price']:.0%}" if t["rounds"] else "–"
                lines.append(f"  {name:<8}{t['rounds']:>6} {won:>6} {price:>5} {_money(t['pnl']):>8}"
                             + (" ◀" if used else ""))
            if gain:
                lines.append(f"  *untung {gain} di tiap ronde, tanpa pilih")
    return "\n".join(lines)
