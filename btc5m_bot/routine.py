"""Mode Rutin (BOT_RUTIN=ya): taruhan kecil yang tetap, mis. $5, di market kripto 5m/15m/1h.

Dua aturan beli (BOT_RUTIN_ATURAN), keduanya di ``edge.assess_routine``. Paling banyak satu pembelian per koin per
waktu selesai (5m/15m yang selesai bersamaan memakai harga akhir yang sama); market 1 jam punya jatah sendiri.

"kuat" (bawaan). Arahnya sudah kuat di menit-menit terakhir (peluang model minimal 85%), tetapi harga app masih minimal
3 poin di bawahnya, dan tetap layak bila pasar 1,5x lebih liar. Ini syarat Edge scan yang dipakai bot sejak awal, tanpa
Kelly dan tanpa jeda setelah kalah. Hasil ujinya: README, "Hasil uji".

"celah" (dipakai 25-26 Des 2026): harga app + biaya minimal 5 poin di bawah PELUANG GABUNGAN dan untung 20-150% bila
menang; di market 5 menit pembelian yang rawan seri dilewati. Terbukti IMPAS di harga yang benar-benar tampil, jadi
tidak dipakai lagi untuk uang asli. Dengan BOT_RUTIN_PELUANG=90 hanya membeli saat peluang gabungannya minimal 90%.

Dua tambahan untuk aturan "kuat" (sejak 27 Des 2026):

"beli murah" (BOT_BELI_MURAH=ya, ``edge.assess_cheap``). Sisi yang menurut model baru saja unggul, tetapi harganya di
app masih 10-50 sen dan minimal 10 poin di bawah peluangnya.

"jual cepat" (BOT_JUAL_UNTUNG=10). Setelah dibeli, harga app dibaca tiap detik dan lembarnya dijual begitu hasil
bersihnya 10% di atas yang dibayar, tanpa menunggu ronde selesai. Yang tidak pernah sampai ke harga itu ditahan sampai
ronde selesai (tidak dijual rugi). Setelah terjual, koin itu boleh dibeli sekali lagi di waktu selesai yang sama.

Modul ini menghitung peluang gabungan itu, belajar dari hasilnya, dan menjaga:

  1. PELUANG GABUNGAN (aturan celah). Harga app adalah penebak terbaik, tetapi tidak di semua market sempurna:
         logit(q) = a + m * (logit(model) - logit(app)) + s * logit(app)
     m = seberapa jauh ikut model saat berbeda dari app; s > 1 = favorit terlalu murah di app. Titik awalnya
     (``START``) dari 182 jam transaksi asli Predict.fun di blockchain (15-25 Des 2026), per market.
     KOREKSI 26 Des: ±15% ronde di data itu ternyata milik koin lain, jadi m terlalu besar (BNB 5m 0,59; yang
     benar 0,31 ±0,08, dan 0,14-0,17 bila harga app-nya baru 2-5 detik). ``START`` tidak diganti: dengan bobot yang
     benar aturan ini hampir tidak pernah membeli.
  2. BELAJAR DARI SEMUA RONDE. Di sisa waktu tertentu (``MARKS``) model, harga app dan hasil akhirnya dicatat
     di ``data/peluang.csv``, dibeli atau tidak. Tiap jam bobot tiap market dihitung ulang dari catatannya; data
     lama pelan-pelan dilupakan.
  3. BELAJAR DARI PEMBELIAN SENDIRI (aturan celah). Bot memilih saat peluangnya terlihat paling bagus, dan di saat
     seperti itu hitungannya bisa terlalu optimis. Geseran ini mulai sedikit di bawah hitungan lalu mengikuti
     pembelian yang terisi; pembelian yang jadinya tidak menguntungkan ditahan.
  4. REM (kedua aturan). Bila hasil taruhan terakhir (semua market uang asli) jelas merugi, uang asli istirahat, aturan
     yang sama lanjut di simulasi, dan uang asli jalan lagi sendiri setelah hasilnya pulih. "Beli murah" punya rem
     sendiri.
  5. ADU ATURAN. Dicatat juga, tanpa uang, apa hasilnya bila syaratnya lain (``RULES``): aturan kuat dengan peluang
     minimal 80%, 85% atau 90%; aturan celah juga membeli yang rawan seri, tanpa harga murah, dst. Tiap aturan
     dicatat dengan namanya sendiri (``rule_key``), jadi saat diganti hasilnya tidak tercampur.
"""

from __future__ import annotations

import csv
import math
import os
import re
import threading
import time
from dataclasses import dataclass, replace

from .edge import BLEND, CHEAP, STRONG, EdgeSettings, EdgeView, assess_routine, with_fee
from .learning import HALF_LIFE, expit, fit, logit
from .ledger import DRAW, OPEN, SOLD, WIN
from .rounds import DURATIONS, is_candle, tf_of

# Catatan di folder data. Tidak dipakai lagi: rutin.csv (aturan sebelumnya) dan celah.csv (harga BNB-nya BID).
FILE = "peluang.csv"
SOURCE = "edge-rutin"                    # semua taruhan Mode Rutin di buku taruhan (aturan apa pun, lihat rule_source)
FIELDS = ["waktu", "ronde", "market", "sisi", "sisa_detik", "p_model", "harga", "app", "p_gabungan", "belajar",
          "lolos", "beli", "hasil"]
REF, ORDER = "acuan", "order"            # kolom belajar: catatan di MARKS; saat membeli
TIE = "SERI"                             # harga akhir = target: kedua sisi dibayar separuh
MARKS = (540.0, 360.0, 240.0, 180.0, 120.0, 60.0)      # sisa detik saat ronde dicatat untuk belajar
MARK_LATE = 10.0                         # paling lambat segini setelahnya
NOTE_WEIGHT = 0.6                        # catatan di ronde yang sama saling terkait: tidak dihitung penuh
# Bobot awal (a, m, s) per market; m-nya terlalu besar (lihat KOREKSI di atas). Yang tidak disebut: harga app
# dianggap sudah pas. BNB 1h sepi; 203 rondenya (15-25 Des) memberi m 0,41 ±0,44 dan s 1,65 ±0,26, jadi titik
# awalnya dibiarkan di sisi yang hati-hati.
FAIR = (0.0, 0.0, 1.0)
START = {"BNB": (0.0, 0.59, 1.12), "BNB 15m": (0.0, 0.45, 1.40), "BNB 1h": (0.0, 0.45, 1.20),
         "ETH": (0.0, 0.05, 1.05), "ETH 15m": (0.0, 0.20, 1.05), "ETH 1h": (0.0, 0.10, 1.0)}
START_SD = {300: (0.05, 0.10, 0.05)}     # ketelitian titik awal (simpangan baku) = laju belajar, per durasi
OTHER_SD = (0.12, 0.20, 0.15)
SHIFT, SHIFT_SD = -0.10, 0.10            # geseran awal dari pembelian sendiri (logit): 92% -> 91,2%
TYPICAL = 0.92                           # peluang gabungan rata-rata saat membeli
REFIT_EVERY = 3600.0
KEEP, FILE_MAX = 60_000, 120_000
PENDING_MAX = 2 * 3600.0
# Rem: 150 taruhan terakhir (maks 4 hari, minimal 60). Rugi sejauh 1,5 simpangan baku dari impas -> istirahat.
BRAKE_WINDOW, BRAKE_LAST, BRAKE_MIN = 4 * 86400.0, 150, 60
REST_Z, RESUME_Z = -1.5, -0.8
# Adu aturan: kunci di kolom lolos -> (nama di laporan, syaratnya); yang diadu hanya yang sejenis dengan aturan yang
# dipakai (lihat ``rivals``). Penyaring seri mengikuti aturan yang dipakai, kecuali di "murah": aturan yang dipakai
# sampai 26 Des, juga membeli yang rawan seri.
_SURE = {"routine_rule": BLEND, "routine_gap": 0.04, "routine_gain_min": 0.05, "routine_gain_max": 0.50,
         "routine_end": 45.0}
_OFTEN = {"routine_rule": BLEND, "routine_sure": 0.0, "routine_gap": 0.05, "routine_gain_min": 0.20,
          "routine_gain_max": 1.50, "routine_end": 30.0}
RULES = {**{f"kuat{p}": (f"model ≥{p}%", {"routine_rule": STRONG, "routine_sure": p / 100}) for p in (80, 85, 90)},
         "murah": ("tanpa saring", {**_OFTEN, "routine_tie": 0.0}),
         "celah": ("harga ≥53¢", {**_OFTEN, "routine_gain_max": 0.90}),
         "murah7": ("selisih ≥7", {**_OFTEN, "routine_gap": 0.07}),
         "pasti88": ("peluang ≥88%", {**_SURE, "routine_sure": 0.88}),
         "pasti90": ("peluang ≥90%", {**_SURE, "routine_sure": 0.90})}


def rivals(s: EdgeSettings) -> dict[str, tuple[str, dict]]:
    """Aturan di ``RULES`` yang sejenis dengan aturan yang dipakai."""
    return {key: value for key, value in RULES.items() if value[1]["routine_rule"] == s.routine_rule}


def rule_key(s: EdgeSettings) -> str:
    """Nama pendek aturan utama yang dipakai: "kuat85" (arah kuat, model minimal 85%), "celah" (selisih harga saja)
    atau mis. "pasti90" (peluang gabungan minimal 90%)."""
    if s.strong:
        return f"kuat{s.strong_prob * 100:g}"
    return f"pasti{s.routine_sure * 100:g}" if s.routine_sure > 0 else "celah"


def kinds(s: EdgeSettings) -> tuple[bool, ...]:
    """Cara beli yang dipakai: False = aturan utama, True = "beli murah"."""
    return (False, True) if s.cheap else (False,)


def kind_name(s: EdgeSettings, cheap: bool) -> str:
    return "beli murah" if cheap else "arah kuat" if s.strong else "celah harga"


def rule_source(s: EdgeSettings, cheap: bool = False) -> str:
    """Sumber taruhan aturan ini di buku taruhan (simulasi: "simulasi-" di depannya), mis. "edge-rutin-kuat88-jual10":
    arah kuat, dijual begitu untung 10%."""
    sale = f"-jual{s.routine_sell * 100:g}" if s.routine_sell > 0 else ""
    return f"{SOURCE}-{CHEAP if cheap else rule_key(s)}{sale}"


def sale_goal(bet: dict) -> float:
    """Untung bersih yang ditunggu sebelum taruhan ini dijual (0 = ditahan sampai ronde selesai)."""
    found = re.search(r"-jual(\d+(?:\.\d+)?)$", str(bet.get("sumber") or ""))
    return float(found.group(1)) / 100 if found else 0.0


def market_key(asset: str, seconds: int) -> str:
    """Nama market di catatan: "BTC" (5 menit), "BTC 15m", "BTC 1h"."""
    return asset if int(seconds) == 300 else f"{asset} {tf_of(seconds)}"


def split_key(key: str) -> tuple[str, int]:
    """"BTC 15m" -> ("BTC", 900)."""
    coin, _, tf = key.partition(" ")
    return coin, DURATIONS.get(tf, 300)


def label_of(key: str) -> str:
    """Nama market untuk ditampilkan: "BTC" -> "BTC 5m"."""
    coin, seconds = split_key(key)
    return f"{coin} {tf_of(seconds)}"


def _inputs(p: float, app: float) -> tuple[float, float]:
    """(logit model - logit app, logit app), dibatasi di 2-98% dan 3-97% supaya satu ronde tidak menentukan."""
    x = logit(min(max(app, 0.03), 0.97))
    return logit(min(max(p, 0.02), 0.98)) - x, x


def blend(weights: tuple, p: float, app: float) -> float:
    """Peluang gabungan dari peluang model ``p`` dan harga app ``app``."""
    a, m, s = weights
    gap, x = _inputs(p, app)
    return expit(a + m * gap + s * x)


def fit_shift(points: list[tuple[float, float, float]]) -> float:
    """Geseran peluang (logit) dari pembelian sendiri. ``points``: (logit peluang, hasil 0-1, bobot)."""
    d, prec = SHIFT, 1.0 / (SHIFT_SD * SHIFT_SD)
    for _ in range(25):
        grad, hess = prec * (SHIFT - d), prec
        for x, y, w in points:
            q = expit(x + d)
            grad += w * (y - q)
            hess += w * q * (1.0 - q)
        d += grad / hess
        if abs(grad / hess) < 1e-6:
            break
    return d


def trial_marks(view: EdgeView, ask: float, app: float, q: float, market: str, s: EdgeSettings,
                fee_bps: float | None, bought: bool) -> set[str]:
    """Aturan mana saja yang akan membeli saat ini. ``bought``: aturan yang dipakai."""
    marks = {key for key, (_, rule) in rivals(s).items()
             if assess_routine(view, ask, q, replace(s, **rule), fee_bps).ok}
    if not s.strong and assess_routine(view, ask, blend(START.get(market, FAIR), view.p_side, app), s, fee_bps).ok:
        marks.add(f"awal-{rule_key(s)}")
    return marks | ({f"pakai-{rule_key(s)}"} if bought else set())


def trial_names(s: EdgeSettings) -> dict[str, str]:
    """Baris adu aturan (kunci di catatan -> nama): yang dipakai dulu, lalu pembandingnya."""
    key = rule_key(s)
    if s.strong:
        return {f"pakai-{key}": "dipakai ◀", **{k: name for k, (name, _) in rivals(s).items() if k != key}}
    others = {k: name for k, (name, rule) in rivals(s).items() if any(getattr(s, f) != v for f, v in rule.items())}
    if "murah" in others and s.routine_gain_max < _OFTEN["routine_gain_max"]:
        others["murah"] = "harga ≥40¢"          # yang dipakai tidak membeli harga murah: itu beda utamanya
    return {f"pakai-{key}": "dipakai ◀", f"awal-{key}": "tanpa belajar", **others}


def _marks(text: str) -> tuple[str, ...]:
    return tuple(x for x in text.split(";") if x)


@dataclass(slots=True)
class Row:
    """Satu saat yang dicatat di satu ronde, dan hasil rondenya (``won``: 1 menang, 0 kalah, 0,5 seri; None =
    belum selesai)."""
    time: float
    start: int
    market: str                      # lihat ``market_key``
    side: str
    left: float
    p: float                         # peluang model
    ask: float                       # harga jual termurah
    app: float                       # harga app (tengah penjual & pembeli)
    q: float                         # peluang gabungan saat itu
    learn: str = ""                  # REF / ORDER
    passed: tuple[str, ...] = ()     # aturan yang pertama lolos di saat ini (lihat trial_marks)
    buy: str = ""                    # "" | asli | simulasi | gagal
    won: float | None = None

    def to_csv(self) -> dict:
        return dict(zip(FIELDS, (f"{self.time:.0f}", self.start, self.market, self.side, f"{self.left:.0f}",
                                 f"{self.p:.4f}", f"{self.ask:.4f}", f"{self.app:.4f}", f"{self.q:.4f}", self.learn,
                                 ";".join(self.passed), self.buy, f"{self.won or 0.0:g}")))

    @classmethod
    def from_csv(cls, r: dict) -> "Row":
        return cls(float(r["waktu"]), int(r["ronde"]), r["market"], r["sisi"], float(r["sisa_detik"]),
                   float(r["p_model"]), float(r["harga"]), float(r["app"]), float(r["p_gabungan"]), r["belajar"],
                   _marks(r["lolos"]), r["beli"], {"0": 0.0, "0.5": 0.5, "1": 1.0}[r["hasil"]])


class RoutineBook:
    """Catatan & bobot Mode Rutin, dipakai bersama semua market. Aman dipanggil dari beberapa thread."""

    def __init__(self, path: str | None = None, trim: bool = False) -> None:
        """``trim``: pangkas berkas yang terlalu besar (hanya bot; perintah btc5m-rutin cuma membaca)."""
        self.path = path
        self.lock = threading.Lock()
        self.shot_lock = threading.Lock()        # simulasi: satu pembelian per koin per waktu selesai
        self.rows: list[Row] = []
        self.pending: dict[tuple[str, int], list[Row]] = {}
        self.weights: dict[str, tuple] = {}      # market -> (a, m, s) hasil belajar
        self.shifts: dict[str, float] = {}       # market -> geseran dari pembelian sendiri
        self.count: dict[str, list[int]] = {}    # market -> [catatan ronde, pembelian]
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
    def prob(self, market: str, p: float, app: float) -> float:
        """Peluang gabungan: model + harga app, dengan bobot terbaru market ini."""
        return blend(self.weights.get(market) or START.get(market, FAIR), p, app)

    def proven(self, market: str, q: float) -> float:
        """``q`` setelah dikoreksi hasil pembelian sendiri di market ini."""
        return expit(logit(q) + self.shifts.get(market, SHIFT))

    def state(self, market: str) -> dict:
        """Apa yang sudah dipelajari di satu market. ``model_weight``: porsi kepercayaan ke model (sisanya harga
        app); ``correction``: koreksi dari pembelian sendiri di peluang ``TYPICAL``, dalam poin persen."""
        _, m, s = self.weights.get(market) or START.get(market, FAIR)
        model, app = max(m, 0.0), max(s - m, 0.0)
        notes, bought = self.count.get(market, (0, 0))
        return {"market": label_of(market), "count": notes, "bought": bought,
                "model_weight": model / (model + app) if model + app > 0 else 0.0,
                "correction": round((self.proven(market, TYPICAL) - TYPICAL) * 100, 1)}

    def see(self, market: str, start: int, side: str, left: float, p: float, ask: float, app: float, q: float,
            passed: set[str], now: float) -> None:
        """Dipanggil tiap harga app dibaca. Dicatat bila sudah waktunya (``MARKS``) atau ada aturan yang baru
        pertama kali lolos di ronde ini."""
        mark = next((m for m in MARKS if m - MARK_LATE < left <= m), None)
        with self.lock:
            rows = self.pending.get((market, start), [])
            ref = mark is not None and not any(r.learn == REF and r.left > mark - MARK_LATE and r.left <= mark
                                               for r in rows)
            passed = passed - {t for r in rows for t in r.passed}
            if ref or passed:
                self.pending.setdefault((market, start), []).append(
                    Row(now, start, market, side, left, p, ask, app, q, REF if ref else "", tuple(sorted(passed))))

    def order(self, market: str, start: int, side: str, left: float, p: float, ask: float, app: float, q: float,
              kind: str, now: float, learn: bool = True) -> Row:
        """Catat pembelian ("asli" / "simulasi"). Ordernya ternyata gagal: ubah ``buy`` menjadi "gagal".
        ``learn``: ikut mengoreksi peluang gabungan (hanya pembelian aturan celah)."""
        row = Row(now, start, market, side, left, p, ask, app, q, ORDER if learn else "", buy=kind)
        with self.lock:
            self.pending.setdefault((market, start), []).append(row)
        return row

    def settle(self, market: str, start: int, winner: str | None, now: float) -> None:
        """Ronde selesai. ``winner``: NAIK / TURUN / SERI; None = hasilnya tidak pasti, catatan dibuang."""
        with self.lock:
            rows = self.pending.pop((market, start), [])
            for old in [k for k in self.pending if k[1] < now - PENDING_MAX]:
                del self.pending[old]
            if not rows or winner is None:
                return
            for r in rows:
                r.won = 0.5 if winner == TIE else float(r.side == winner)
                self._tick(r)                            # dihitung ulang tepat saat belajar
            self.rows = (self.rows + rows)[-KEEP:]
            self.version += 1
            self._append(rows)
            if self._fitting or now - self.last_fit < REFIT_EVERY:
                return
            self._fitting = True
        threading.Thread(target=self._refit_job, args=(now,), name="belajar-rutin", daemon=True).start()

    def _tick(self, r: Row) -> None:
        n = self.count.setdefault(r.market, [0, 0])
        if r.learn == REF:
            n[0] += 1
        elif r.learn == ORDER and r.buy != "gagal":
            n[1] += 1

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
        notes: dict[str, list] = {}
        bought: dict[str, list] = {}
        for r in rows:
            age = 0.5 ** (max(now - r.time, 0.0) / HALF_LIFE)
            if r.learn == REF:
                notes.setdefault(r.market, []).append((*_inputs(r.p, r.app), r.won, NOTE_WEIGHT * age))
            elif r.learn == ORDER and r.buy != "gagal":
                bought.setdefault(r.market, []).append((logit(r.q), r.won, age))
        weights = {market: fit(points, START.get(market, FAIR), START_SD.get(split_key(market)[1], OTHER_SD))
                   for market, points in notes.items()}
        shifts = {market: fit_shift(points) for market, points in bought.items()}
        with self.lock:
            self.weights, self.shifts, self.last_fit = weights, shifts, now
            self.count = {}
            for r in self.rows:
                self._tick(r)
            self.version += 1

    def since(self, when: float) -> list[Row]:
        """Catatan selesai sejak ``when``, urut waktu."""
        with self.lock:
            return sorted((r for r in self.rows if r.time >= when), key=lambda r: r.time)

    def failed(self, since: float, until: float = math.inf, market: str = "") -> int:
        """Jumlah order uang asli yang gagal di ronde yang mulai dalam [since, until)."""
        with self.lock:
            return sum(1 for r in self.rows if r.buy == "gagal" and since <= r.start < until
                       and market in ("", r.market))


# ---------------------------------------------------------------------------------- rem & ringkasan
def is_routine(bet: dict) -> bool:
    return SOURCE in str(bet.get("sumber") or "")


def is_rule(bet: dict, s: EdgeSettings, cheap: bool | None = None) -> bool:
    """Taruhan aturan yang dipakai sekarang (bukan aturan Mode Rutin lain); ``cheap``: hanya cara beli ini."""
    source = str(bet.get("sumber") or "")
    return any(source.endswith(rule_source(s, kind)) for kind in (kinds(s) if cheap is None else (cheap,)))


def is_cheap(bet: dict) -> bool:
    """Harga beli + biaya di bawah 53 sen: untungnya di atas 90% bila menang."""
    return float(bet["untuk_dimenangkan"]) > 1.9 * float(bet["jumlah"])


def is_sim(bet: dict) -> bool:
    return str(bet.get("sumber") or "").startswith("simulasi")


def brake(bets: list[dict]) -> str:
    """Alasan uang asli harus istirahat ("" = jalan). ``bets``: taruhan aturan ini di semua market uang asli,
    asli dan simulasi, urut waktu.

    Taruhan terakhirnya simulasi = sedang istirahat (juga setelah bot di-restart): butuh hasil yang lebih baik
    untuk mulai lagi daripada untuk lanjut."""
    done = [b for b in bets if b["status"] != OPEN][-BRAKE_LAST:]
    if len(done) < BRAKE_MIN:
        return ""
    gain = sum(float(b["pnl"]) / float(b["jumlah"]) for b in done)
    # Simpangan baku bila harganya persis adil: (1 - harga) / harga per taruhan, atau target untungnya bila dijual cepat.
    odds_of = (float(b["untuk_dimenangkan"]) / float(b["jumlah"]) - 1 for b in done)
    spread = math.sqrt(sum(min(odd, sale_goal(b) or odd) for b, odd in zip(done, odds_of)))
    if gain > (RESUME_Z if is_sim(bets[-1]) else REST_Z) * spread:
        return ""
    t = tally(done)
    return (f"rem otomatis: {len(done)} taruhan terakhir {score(t)} ({_money(t['pnl'])}) -> uang asli "
            "istirahat, dicoba di simulasi sampai hasilnya pulih")


def tally(bets: list[dict]) -> dict:
    """Jumlah, menang/kalah/seri, untung/rugi. Yang dijual (``sold``) dihitung menang bila untung. ``rate``: % menang
    (seri dihitung setengah); ``price``: % menang untuk impas."""
    done = [b for b in bets if b["status"] != OPEN]
    sold = [b for b in done if b["status"] == SOLD]
    wins = sum(1 for b in done if b["status"] == WIN) + sum(1 for b in sold if b["pnl"] > 0)
    draws = sum(1 for b in done if b["status"] == DRAW)
    return {"bought": len(bets), "wins": wins, "draws": draws, "losses": len(done) - wins - draws, "sold": len(sold),
            "rate": (wins + draws / 2) / len(done) if done else None,
            "pnl": round(sum(b["pnl"] for b in done), 2), "price": _break_even(done)}


def _break_even(done: list[dict]) -> float | None:
    """% menang supaya impas. Ditahan sampai selesai: harga beli rata-rata. Dijual cepat: untung tiap kemenangannya
    kecil, jadi dari rata-rata untung & rugi yang terjadi."""
    staked, paid = sum(b["jumlah"] for b in done), sum(b["untuk_dimenangkan"] for b in done)
    if not staked or not paid:
        return None
    goal = max(map(sale_goal, done))
    if not goal:
        return staked / paid
    won, lost = [b["pnl"] for b in done if b["pnl"] > 0], [-b["pnl"] for b in done if b["pnl"] < 0]
    gain = sum(won) / len(won) if won else goal * staked / len(done)
    loss = sum(lost) / len(lost) if lost else staked / len(done)
    return loss / (loss + gain)


def score(t: dict) -> str:
    """"7/2", atau "7/2/1" bila ada yang seri."""
    return f"{t['wins']}/{t['losses']}" + (f"/{t['draws']}" if t["draws"] else "")


def odds(t: dict) -> str:
    """Kemenangan tiap satu kekalahan, mis. "3.6:1"; "" bila belum pernah kalah."""
    return f"{t['wins'] / t['losses']:.1f}:1" if t["losses"] else ""


def trial_table(rows: list[Row], s: EdgeSettings) -> list[dict]:
    """Adu aturan: hasil bila tiap aturan membeli ``routine_stake`` di saat pertama lolos, satu kali per koin per
    waktu selesai, market 1 jam terpisah (sama seperti bot). ``rows`` urut waktu."""
    out, stake = [], s.routine_stake
    for at, name in trial_names(s).items():
        hits: dict[tuple, Row] = {}
        for r in rows:
            if at in r.passed:
                coin, seconds = split_key(r.market)
                hits.setdefault((coin, r.start + seconds, is_candle(seconds)), r)
        costs = [(with_fee(r.ask), r.won) for r in hits.values()]
        out.append({"at": at, "name": name, "rounds": len(costs),
                    "rate": sum(won for _, won in costs) / len(costs) if costs else None,
                    "pnl": round(sum(stake / c * won - stake for c, won in costs), 2),
                    "price": len(costs) / sum(1 / c for c, _ in costs) if costs else None})
    return out


def brakes(bets: list[dict], s: EdgeSettings) -> dict[bool, str]:
    """Rem tiap cara beli yang dipakai (lihat ``kinds``): alasan uang aslinya istirahat, "" = jalan."""
    return {cheap: brake([b for b in bets if is_rule(b, s, cheap)]) for cheap in kinds(s)}


def rest_text(rests: dict[bool, str], s: EdgeSettings) -> str:
    """Cara beli yang uang aslinya sedang istirahat dalam satu kalimat ("" = semuanya jalan)."""
    return "; ".join(f"{kind_name(s, cheap)}: {why}" if len(rests) > 1 else why for cheap, why in rests.items() if why)


def kind_results(s: EdgeSettings, real: list[dict], sim: list[dict]) -> list[dict]:
    """Hasil tiap cara beli bila ada lebih dari satu ([] = hanya aturan utama)."""
    return [{"name": kind_name(s, cheap),
             **{name: tally([b for b in bets if is_rule(b, s, cheap)]) for name, bets in (("real", real), ("sim", sim))}}
            for cheap in (kinds(s) if s.cheap else ())]


def routine_report(book: RoutineBook, real: list[dict], sim: list[dict], now: float, hours: float, s: EdgeSettings,
                   live: list[str], rests: dict[bool, str] | None = None) -> dict:
    """Hasil Mode Rutin semua market selama ``hours`` terakhir (0 = semua). ``real``/``sim``: taruhan Mode Rutin
    di buku uang asli / simulasi; ``live``: market (``market_key``) yang memakai uang asli; ``rests``: ``brakes``."""
    since = now - hours * 3600 if hours > 0 else 0.0
    rows = book.since(since)
    real, sim = ([b for b in bets if b["waktu"] >= since] for bets in (real, sim))
    markets: dict[tuple, list[dict]] = {}
    for b in real + sim:
        if is_rule(b, s):
            markets.setdefault((is_sim(b), b["aset"], int(b.get("durasi") or 300)), []).append(b)
    show = live or [market_key("BTC" if s.strong else "BNB", 300)]
    mine = {name: [b for b in bets if is_rule(b, s)] for name, bets in (("real", real), ("sim", sim))}
    rests = rests or {}
    return {
        "hours": hours, "live": [label_of(k) for k in live], "rest": rest_text(rests, s), "stake": s.routine_stake,
        "more": ([f"+ murah {s.cheap_low * 100:.0f}–{s.cheap_high * 100:.0f}¢, selisih ≥{s.cheap_edge * 100:g} poin"]
                 if s.cheap else []) + ([f"dijual begitu untung ≥{s.routine_sell * 100:g}% bersih"]
                                        if s.routine_sell > 0 else []),
        "resting": [kind_name(s, cheap) for cheap, why in rests.items() if why], "sells": s.routine_sell > 0,
        "kinds": kind_results(s, mine["real"], mine["sim"]),
        "rule": (f"arah kuat, model ≥{s.strong_prob * 100:g}%" if s.strong
                 else f"peluang ≥{s.routine_sure * 100:g}%, selisih ≥{s.routine_gap * 100:g} poin" if s.routine_sure > 0
                 else f"selisih ≥{s.routine_gap * 100:g} poin, untung {s.gain_text}"),
        "tie": s.routine_tie > 0 and not s.strong,
        **{name: {**tally(bets), "cheap": tally([b for b in bets if is_cheap(b)])} for name, bets in mine.items()},
        "old": tally([b for b in real if not is_rule(b, s)]), "failed": book.failed(since),
        "markets": [{"label": f"{a} {tf_of(d)}", "sim": x, **tally(markets[x, a, d])} for x, a, d in sorted(markets)],
        "show": [label_of(k) for k in show], "trials": trial_table([r for r in rows if r.market in show], s),
        "learn": [] if s.strong else [book.state(k) for k in show],
    }


def _money(v: float) -> str:
    return f"{'−' if v < 0 else '+'}${abs(v):,.2f}"


def learn_text(state: dict) -> list[str]:
    """Apa yang sudah dipelajari di satu market, untuk laporan & btc5m-live."""
    return [f"{state['count']} catatan ronde",
            f"percaya model {state['model_weight']:.0%}, app {1 - state['model_weight']:.0%}",
            f"koreksi dari {state['bought']} pembelian: {state['correction']:+.1f} poin"]


def _short(labels: list[str]) -> str:
    """["BNB 5m", "BNB 15m", "BTC 5m"] -> "BNB 5m+15m, BTC 5m" (cukup untuk layar HP)."""
    coins: dict[str, list[str]] = {}
    for label in labels:
        coin, _, tf = label.partition(" ")
        coins.setdefault(coin, []).append(tf)
    return ", ".join(f"{coin} {'+'.join(tfs)}" for coin, tfs in coins.items())


def format_routine(r: dict, when: str) -> str:
    """Laporan btc5m-rutin (lebar <= 44 kolom untuk HP)."""
    lines = ["🔁 MODE RUTIN · " + (f"{r['hours']:g} jam terakhir" if r["hours"] > 0 else "sejak awal"),
             f"dibaca {when}", f"aturan: {r['rule']}", *r["more"],
             *(["5m: yang rawan seri dilewati"] if r["tie"] else [])]
    for name, key in (("💰 UANG ASLI", "real"), ("🧪 SIMULASI", "sim")):
        t = r[key]
        if not t["bought"] and name != "💰 UANG ASLI":
            continue
        lines += ["", f"{name}: {t['bought']} pembelian"]
        done = t["wins"] + t["losses"] + t["draws"]
        if done:
            lines += [f"  {t['wins']} menang / {t['losses']} kalah" + (f" / {t['draws']} seri" if t["draws"] else ""),
                      *([f"  menang : kalah = {odds(t)}"] if odds(t) else []),
                      f"  hasil {_money(t['pnl'])}",
                      f"  menang {t['rate']:.0%}{' (seri = ½)' if t['draws'] else ''} · impas di {t['price']:.0%}",
                      *([f"  dijual sebelum selesai: {t['sold']} dari {done}"] if r["sells"] else [])]
        for k in r["kinds"]:
            if k[key]["price"]:
                lines.append(f"  {k['name']}: {score(k[key])} · {_money(k[key]['pnl'])}")
        if t["cheap"]["price"] and not r["kinds"]:
            lines.append(f"  harga <53¢: {score(t['cheap'])} · {_money(t['cheap']['pnl'])}")
        if name != "💰 UANG ASLI":
            continue
        if done < t["bought"]:
            lines.append(f"  ⏳ {t['bought'] - done} menunggu hasil")
        if r["failed"]:
            lines.append(f"  order gagal {r['failed']} (uang tidak terpakai)")
        if r["old"]["bought"]:
            lines.append(f"  aturan lain: {score(r['old'])} · {_money(r['old']['pnl'])}")
        if r["rest"]:
            lines.append("  ⏸ rem otomatis: uang asli istirahat")
            if r["kinds"]:
                lines.append(f"     ({' + '.join(r['resting'])})")
        lines.append(f"  dipakai di: {', '.join(r['live'])}" if r["live"] else "  tidak dipakai (BOT_EDGE_NYATA=tidak)")
    if r["markets"]:
        lines += ["", "Per market (menang/kalah/seri):"]
        for m in r["markets"]:
            lines.append(f"  {'🧪' if m['sim'] else '💰'} {m['label']:<8} {score(m):>9}  {_money(m['pnl']):>9}")
    for state in r["learn"]:
        lines += ["", f"🧠 Belajar {state['market']}:", *("  " + part for part in learn_text(state))]
    if any(t["rounds"] for t in r["trials"]):
        lines += ["", f"Adu aturan {_short(r['show'])} (tanpa uang, ${r['stake']:g}):",
                  *(["  bila ditahan sampai ronde selesai"] if r["sells"] else []),
                  "  aturan         beli menang impas    hasil"]
        for t in r["trials"]:
            won, price = (f"{v:.0%}" if v is not None else "–" for v in (t["rate"], t["price"]))
            lines.append(f"  {t['name']:<13}{t['rounds']:>6} {won:>6} {price:>5} {_money(t['pnl']):>8}")
    return "\n".join(lines)
