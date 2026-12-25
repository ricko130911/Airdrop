"""Bot belajar: koreksi peluang model dari hasil nyata, dengan ikut menimbang harga di app.

Masalah yang dipecahkan: di SEMUA ronde model cukup akurat, tetapi bot hanya membeli saat harga app
jauh lebih murah dari peluang model. Justru di ronde seperti itu pasar kadang lebih tahu, sehingga
peluang nyata lebih rendah dari kata model.

Cara kerja:
  1. CATAT. Tiap ronde yang dipindai (peluang model >= 80% dan ada penjual) disimpan ke
     ``data/belajar.csv``: peluang model, harga app, lalu hasil akhirnya. Paling banyak dua catatan per
     ronde: saat pertama terlihat dan saat pertama lolos syarat beli. Taruhan yang tidak dibeli ikut
     dicatat, jadi datanya puluhan kali lebih banyak daripada dari taruhan saja.
  2. BELAJAR. Regresi logistik: logit(peluang) = a + b*logit(model) + c*logit(harga app). Titik awalnya
     a=0, b=c=0,5 (model dan harga app sama tahunya) dan hanya bergeser sejauh didukung data. Titik awal
     lama "model saja" terlalu lambat sadar saat harga app lebih tahu. Data lama pelan-pelan dilupakan
     (paruh 14 hari) supaya ikut perubahan pasar. Belajar per grup, lalu disesuaikan per aset.
  3. DIUJI DULU. Peluang hasil belajar disimpan SEBELUM hasil ronde diketahui. Hasil belajar baru
     dipakai bila di catatan itu tebakannya terbukti lebih baik daripada model lama, dan berhenti
     dipakai lagi bila tidak.
  4. HANYA MENGEREM. Hasil belajar hanya bisa menahan atau mengecilkan taruhan; tidak pernah menambah
     taruhan, menaikkan ukuran, atau melonggarkan batas.
"""

from __future__ import annotations

import csv
import math
import os
import threading
import time
from dataclasses import dataclass

FIELDS = ["waktu", "ronde", "aset", "durasi", "sisi", "sisa_detik", "p_model", "p_stres", "harga",
          "p_belajar", "layak", "tahan", "menang"]
START = (0.0, 0.5, 0.5)              # a, b, c awal: model dan harga app sama tahunya
PRIOR_SD = (0.3, 0.5, 0.5)           # seberapa jauh boleh bergeser tanpa banyak data (grup)
ASSET_SD = (0.2, 0.1, 0.1)           # penyesuaian per aset dari hasil grup
HALF_LIFE = 14 * 86400.0             # detik: bobot data turun setengah
KEEP = 20000                         # catatan terbaru yang dipakai belajar (±1 minggu semua market)
FILE_MAX = 60000                     # baris file sebelum dipangkas saat bot mulai
REFIT_EVERY = 900.0                  # detik antar belajar ulang
MIN_FIT = 100                        # catatan sebelum mulai menebak
MIN_ROUNDS, MIN_FIT_BETS = 200, 30   # tebakan teruji (ronde; yang layak beli) sebelum boleh dipakai
MIN_Z = 1.0                          # keunggulan tebakan harus >= 1 simpangan baku
PENDING_MAX = 2 * 3600.0


def _clip(p: float) -> float:
    return min(max(p, 0.005), 0.995)


def logit(p: float) -> float:
    p = _clip(p)
    return math.log(p / (1.0 - p))


def expit(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0 else math.exp(x) / (1.0 + math.exp(x))


def log_loss(p: float, won: bool) -> float:
    p = _clip(p)
    return -math.log(p if won else 1.0 - p)


@dataclass(slots=True)
class Row:
    """Satu keadaan pasar yang dicatat, dan hasil rondenya (``won`` None = belum selesai)."""
    time: float
    start: int
    asset: str
    duration: int
    side: str
    left: float
    p: float
    stress: float
    ask: float
    learned: float | None            # tebakan hasil belajar saat itu (None = belum cukup data)
    worthy: bool                     # lolos syarat beli Edge scan
    hold: bool                       # hasil belajar akan menahannya
    won: bool | None = None

    def to_csv(self) -> dict:
        return {"waktu": f"{self.time:.0f}", "ronde": self.start, "aset": self.asset, "durasi": self.duration,
                "sisi": self.side, "sisa_detik": f"{self.left:.0f}", "p_model": f"{self.p:.4f}",
                "p_stres": f"{self.stress:.4f}", "harga": f"{self.ask:.4f}",
                "p_belajar": "" if self.learned is None else f"{self.learned:.4f}",
                "layak": int(self.worthy), "tahan": int(self.hold), "menang": int(bool(self.won))}

    @classmethod
    def from_csv(cls, r: dict) -> "Row":
        return cls(float(r["waktu"]), int(r["ronde"]), r["aset"], int(r["durasi"]), r["sisi"],
                   float(r["sisa_detik"]), float(r["p_model"]), float(r["p_stres"]), float(r["harga"]),
                   float(r["p_belajar"]) if r["p_belajar"] else None, r["layak"] == "1", r["tahan"] == "1",
                   r["menang"] == "1")

    @property
    def key(self) -> tuple:
        return self.asset, self.duration, self.start


def _solve(m: list[list[float]], v: list[float]) -> list[float]:
    """Eliminasi Gauss 3x3 (matriks selalu definit positif karena ada prior)."""
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    n = len(a)
    for i in range(n):
        k = max(range(i, n), key=lambda r: abs(a[r][i]))
        a[i], a[k] = a[k], a[i]
        for r in range(i + 1, n):
            f = a[r][i] / a[i][i]
            for c in range(i, n + 1):
                a[r][c] -= f * a[i][c]
    out = [0.0] * n
    for i in reversed(range(n)):
        out[i] = (a[i][n] - sum(a[i][c] * out[c] for c in range(i + 1, n))) / a[i][i]
    return out


def fit(points: list[tuple[float, float, float, float]], center: tuple = START, sd: tuple = PRIOR_SD) -> tuple:
    """Regresi logistik MAP. ``points``: (logit model, logit harga, menang 0/1, bobot)."""
    beta = list(center)
    prec = [1.0 / (s * s) for s in sd]
    for _ in range(25):
        grad = [-prec[i] * (beta[i] - center[i]) for i in range(3)]
        hess = [[prec[i] if i == j else 0.0 for j in range(3)] for i in range(3)]
        for x1, x2, y, w in points:
            q = expit(beta[0] + beta[1] * x1 + beta[2] * x2)
            g, h = w * (y - q), w * max(q * (1.0 - q), 1e-6)
            grad[0] += g
            grad[1] += g * x1
            grad[2] += g * x2
            hess[0][0] += h
            hess[0][1] += h * x1
            hess[0][2] += h * x2
            hess[1][1] += h * x1 * x1
            hess[1][2] += h * x1 * x2
            hess[2][2] += h * x2 * x2
        hess[1][0], hess[2][0], hess[2][1] = hess[0][1], hess[0][2], hess[1][2]
        step = _solve(hess, grad)
        big = max(abs(s) for s in step)
        scale = min(1.0, 1.0 / big) if big > 0 else 1.0      # langkah dibatasi supaya selalu stabil
        beta = [b + s * scale for b, s in zip(beta, step)]
        if big < 1e-6:
            break
    return tuple(beta)


def group_of(asset: str) -> str:
    from .assets import info

    try:
        return "lain" if info(asset).relative else "kripto"
    except ValueError:
        return "lain"


def flat_pnl(rows: list[Row], stake: float = 10.0) -> dict:
    """Hasil bila tiap catatan dibeli ``stake`` di harga app saat itu (perkiraan, sebelum biaya)."""
    wins = sum(1 for r in rows if r.won)
    pnl = sum(stake / r.ask - stake if r.won else -stake for r in rows)
    return {"rounds": len(rows), "wins": wins, "losses": len(rows) - wins, "pnl": round(pnl, 2)}


class Learner:
    """Dipakai bersama semua market. Aman dipanggil dari beberapa thread."""

    def __init__(self, path: str | None, min_edge: float = 0.03, trim: bool = False) -> None:
        """``trim``: pangkas berkas yang terlalu besar. Hanya bot sendiri; btc5m-belajar (root) cuma membaca,
        supaya pemilik berkas tidak berubah."""
        self.path = path
        self.trim = trim
        self.min_edge = min_edge
        self.lock = threading.Lock()
        self.rows: list[Row] = []
        self.pending: dict[tuple, list[Row]] = {}
        self.params: dict[str, tuple] = {}      # "kripto" / "kripto:BTC" -> (a, b, c)
        self.active = False
        self.report: dict = {}
        self.last_fit = 0.0
        self._fitting = False
        self._load()
        self.refit()

    @classmethod
    def from_env(cls, data_dir: str, min_edge: float = 0.03) -> "Learner | None":
        if (os.environ.get("BOT_BELAJAR", "") or "ya").strip().lower() not in ("1", "ya", "yes", "true", "on"):
            return None
        return cls(os.path.join(data_dir, "belajar.csv"), min_edge, trim=True)

    # ------------------------------------------------------------------ berkas
    def _load(self) -> None:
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
        if self.trim and len(rows) > FILE_MAX:
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(r.to_csv() for r in rows[-FILE_MAX // 2:])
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
    def prob(self, asset: str, p: float, ask: float) -> float | None:
        """Peluang hasil belajar (None = datanya belum cukup)."""
        group = group_of(asset)
        beta = self.params.get(f"{group}:{asset.upper()}") or self.params.get(group)
        if beta is None:
            return None
        return expit(beta[0] + beta[1] * logit(p) + beta[2] * logit(ask))

    def see(self, asset: str, duration: int, start: int, side: str, left: float, p: float, stress: float,
            ask: float | None, worthy: bool, now: float) -> None:
        """Catat keadaan pasar: sekali saat pertama terlihat, sekali saat pertama lolos syarat beli."""
        if ask is None or not 0.0 < ask < 1.0:
            return
        key = (asset.upper(), int(duration), int(start))
        with self.lock:
            seen = self.pending.get(key, [])
            if seen and (not worthy or any(r.worthy for r in seen)):
                return
            q = self.prob(asset, p, ask)
            hold = worthy and q is not None and min(p, q) - ask < self.min_edge
            self.pending.setdefault(key, []).append(
                Row(now, int(start), key[0], int(duration), side, left, p, stress, ask, q, worthy, hold))

    def settle(self, asset: str, duration: int, start: int, winner: str | None, now: float) -> None:
        """Ronde selesai. ``winner`` None = hasil tidak pasti: catatan dibuang."""
        with self.lock:
            rows = self.pending.pop((asset.upper(), int(duration), int(start)), [])
            for old in [k for k in self.pending if k[2] + k[1] < now - PENDING_MAX]:
                del self.pending[old]
            if not rows or winner is None:
                return
            for r in rows:
                r.won = r.side == winner
            self.rows = (self.rows + rows)[-KEEP:]
            self._append(rows)
            if self._fitting or now - self.last_fit < REFIT_EVERY:
                return
            self._fitting, self.last_fit = True, now
        threading.Thread(target=self._refit_job, args=(now,), name="belajar", daemon=True).start()

    def _refit_job(self, now: float) -> None:
        try:
            self.refit(now)
        finally:
            self._fitting = False

    def judge(self, asset: str, p: float, ask: float, min_edge: float | None = None) -> tuple[float, str]:
        """Peluang yang dipakai untuk memutuskan (tidak pernah di atas model) dan alasan bila ditahan."""
        need = self.min_edge if min_edge is None else min_edge
        q = self.prob(asset, p, ask) if self.active else None
        if q is None or q >= p:
            return p, ""
        if q - ask < need:
            return q, (f"ditahan hasil belajar: peluang nyata ±{q:.1%} (model {p:.1%}), selisih "
                       f"{(q - ask) * 100:+.1f} poin < {need * 100:.0f} poin")
        return q, ""

    # ------------------------------------------------------------------ belajar & menguji diri
    def refit(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        with self.lock:
            rows = list(self.rows)
        count: dict[tuple, int] = {}
        for r in rows:
            count[r.key] = count.get(r.key, 0) + 1
        points: dict[str, dict[str, list]] = {}
        for r in rows:
            w = 0.5 ** (max(now - r.time, 0.0) / HALF_LIFE) / count[r.key]
            points.setdefault(group_of(r.asset), {}).setdefault(r.asset, []).append(
                (logit(r.p), logit(r.ask), 1.0 if r.won else 0.0, w))
        params: dict[str, tuple] = {}
        for group, assets in points.items():
            everything = [pt for pts in assets.values() for pt in pts]
            if len(everything) < MIN_FIT:
                continue
            params[group] = fit(everything)
            for asset, pts in assets.items():
                params[f"{group}:{asset}"] = fit(pts, params[group], ASSET_SD)
        report = self._evaluate(rows, params)
        with self.lock:
            self.params, self.report, self.active = params, report, report["stage"] == "aktif"

    def _evaluate(self, rows: list[Row], params: dict[str, tuple]) -> dict:
        """Bandingkan tebakan yang dibuat SEBELUM hasil diketahui: hasil belajar vs model lama."""
        tested = [r for r in rows if r.learned is not None]
        rounds = len({r.key for r in tested})
        worthy = [r for r in tested if r.worthy]
        # Market yang selesai bersamaan bergerak searah: dihitung sebagai satu kejadian.
        gains: dict[int, float] = {}
        for r in tested:
            gain = log_loss(r.p, bool(r.won)) - log_loss(r.learned or 0.5, bool(r.won))
            gains[r.start + r.duration] = gains.get(r.start + r.duration, 0.0) + gain
        total, z = sum(gains.values()), 0.0
        if len(gains) > 1:
            mean = total / len(gains)
            var = sum((g - mean) ** 2 for g in gains.values()) / (len(gains) - 1)
            z = total / math.sqrt(var * len(gains)) if var > 0 else 0.0
        bet_gain = sum(log_loss(r.p, bool(r.won)) - log_loss(r.learned or 0.5, bool(r.won)) for r in worthy)
        if rounds < MIN_ROUNDS or len(worthy) < MIN_FIT_BETS:
            stage = "kumpul"
        else:
            stage = "aktif" if z >= MIN_Z and bet_gain > 0 else "uji"
        all_worthy = [r for r in rows if r.worthy]
        n = len(all_worthy)
        beta = params.get("kripto")
        weight = None
        if beta is not None:
            b, c = max(beta[1], 0.0), max(beta[2], 0.0)
            weight = c / (b + c) if b + c > 0 else None
        return {
            "stage": stage, "rows": len(rows), "rounds": len({r.key for r in rows}),
            "tested": rounds, "tested_need": MIN_ROUNDS, "tested_bets": len(worthy), "bets_need": MIN_FIT_BETS,
            "z": round(z, 2), "market_weight": weight,
            "worthy": {"n": n, "model": sum(r.p for r in all_worthy) / n if n else None,
                       "price": sum(r.ask for r in all_worthy) / n if n else None,
                       "real": sum(1 for r in all_worthy if r.won) / n if n else None},
            "held": flat_pnl([r for r in worthy if r.hold]),
            "passed": flat_pnl([r for r in worthy if not r.hold]),
        }

    def status(self) -> dict:
        with self.lock:
            return dict(self.report)


# ---------------------------------------------------------------------------------- teks
STAGE_TXT = {"kumpul": "mengumpulkan data", "uji": "belum terbukti lebih baik, hanya mengamati",
             "aktif": "AKTIF, ikut menahan taruhan"}


def brief(rep: dict) -> str:
    """Satu baris untuk btc5m-live."""
    text = f"🧠 Belajar: {STAGE_TXT.get(rep.get('stage'), '-')} · {rep.get('rounds', 0)} ronde dicatat"
    if rep.get("stage") == "kumpul":
        text += (f" · teruji {rep['tested']}/{rep['tested_need']} ronde, "
                 f"{rep['tested_bets']}/{rep['bets_need']} layak beli")
    return text


def format_learning(rep: dict) -> str:
    """Laporan btc5m-belajar (lebar <= 44 kolom untuk HP)."""
    lines = ["🧠 BOT BELAJAR", f"Status: {STAGE_TXT.get(rep['stage'], '-')}", "",
             f"Ronde dicatat : {rep['rounds']}",
             f"Tebakan diuji : {rep['tested']} (perlu {rep['tested_need']})",
             f"  layak beli  : {rep['tested_bets']} (perlu {rep['bets_need']})"]
    w = rep["worthy"]
    if w["n"]:
        lines += ["", f"Peluang yang lolos syarat beli ({w['n']}):",
                  f"  kata model   : {w['model']:.0%}",
                  f"  harga app    : {w['price']:.0%}",
                  f"  menang nyata : {w['real']:.0%}"]
    if rep.get("market_weight") is not None:
        lines += ["", "Yang dipelajari (kripto):",
                  f"  bobot model {1 - rep['market_weight']:.0%} · harga app {rep['market_weight']:.0%}"]
    if rep["tested_bets"]:
        lines += ["", "Kalau tiap peluang dibeli $10:"]
        for name, t in (("dibolehkan", rep["passed"]), ("ditahan", rep["held"])):
            sign = "−" if t["pnl"] < 0 else "+"
            lines.append(f"  {name:<10} {t['wins']}/{t['losses']}  {sign}${abs(t['pnl']):,.2f}")
        lines.append("  (perkiraan, sebelum biaya)")
    return "\n".join(lines)
