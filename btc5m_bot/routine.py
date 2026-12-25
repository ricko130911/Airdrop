"""Mode Rutin (BOT_RUTIN=ya): taruhan kecil yang tetap, mis. $5, sesering mungkin di market kripto 5m/15m/1h.

Aturan belinya di ``edge.assess_routine``: harga app minimal 5 poin di bawah peluang model (termasuk biaya)
saat harga koin sedang bergerak ke arah taruhan, artinya app tertinggal dari gerakan itu. Paling banyak satu
pembelian per koin per waktu selesai (5m/15m/1h yang selesai bersamaan memakai harga akhir yang sama). Modul
ini bagian yang belajar dan menjaga:

  1. BELAJAR. Tiap ronde yang lolos aturan dicatat di ``data/rutin.csv`` bersama hasilnya, dibeli atau tidak.
     Tiap jam dihitung ulang seberapa besar model dan harga app masing-masing layak dipercaya:
     logit(peluang) = a + b*logit(model) + c*logit(harga app), titik awal setengah-setengah. BTC dan ETH
     (semua durasi) belajar bersama, lalu digeser oleh order uang asli yang TERISI: yang terisi cenderung
     yang harganya sedang turun, jadi menangnya sedikit lebih jarang. Setelah MIN_FIT catatan, pembelian
     yang harganya di atas peluang hasil belajar ditahan. Hanya menahan, tidak pernah melonggarkan.
  2. REM. Bila hasil taruhan terakhir (semua market uang asli) jelas merugi, uang asli istirahat, aturan yang
     sama lanjut di simulasi, dan uang asli jalan lagi sendiri setelah hasilnya pulih.
  3. ADU ATURAN. Dicatat juga, tanpa uang, apa hasilnya bila aturannya lain (selisih 4 atau 7 poin, tanpa
     syarat searah, atau aturan simulasi yang lama).
"""

from __future__ import annotations

import csv
import math
import os
import threading
import time
from dataclasses import dataclass, replace

from .edge import EdgeSettings, EdgeView, assess, assess_routine, with_fee
from .learning import HALF_LIFE, PRIOR_SD, START, expit, fit, logit
from .ledger import OPEN, result_key
from .rounds import DURATIONS, tf_of

SOURCE = "edge-rutin"                    # semua taruhan Mode Rutin di buku taruhan (juga aturan $2 25-26 Des)
RULE_SOURCE = "edge-rutin-searah"        # aturan yang dipakai sekarang (simulasi: "simulasi-edge-rutin-searah")
FIELDS = ["waktu", "ronde", "aset", "sisi", "sisa_detik", "p_model", "harga", "p_akhir", "belajar", "lolos",
          "beli", "menang"]
HIT, ORDER = "aturan", "order"           # kolom belajar: saat pertama lolos aturan; saat membeli
MAIN = ("BTC", "ETH")                    # belajar bersama; koin lain belajar dari catatannya sendiri
MIN_FIT = 200                            # catatan sebelum hasil belajar ikut menahan
REAL_SD = (0.3, 0.1, 0.1)                # pergeseran order terisi dari hasil semua catatan (terutama a)
REFIT_EVERY = 3600.0
KEEP, FILE_MAX = 40_000, 80_000
PENDING_MAX = 2 * 3600.0
# Rem: 150 taruhan terakhir (maks 4 hari, minimal 60). Rugi sejauh 1,5 simpangan baku dari impas -> istirahat.
BRAKE_WINDOW, BRAKE_LAST, BRAKE_MIN = 4 * 86400.0, 150, 60
REST_Z, RESUME_Z = -1.5, -0.8
# Adu aturan: tanda di kolom lolos -> nama di laporan. "" = aturan yang dipakai tanpa hasil belajar (HIT).
TRIALS = {"pakai": "dipakai", "": "tanpa belajar", "4": "beda 4 poin", "7": "beda 7 poin",
          "diam": "tanpa searah", "sim": "simulasi lama"}


def market_key(asset: str, seconds: int) -> str:
    """Nama market di catatan: "BTC" (5 menit), "BTC 15m", "BTC 1h"."""
    return asset if int(seconds) == 300 else f"{asset} {tf_of(seconds)}"


def split_key(key: str) -> tuple[str, int]:
    """"BTC 15m" -> ("BTC", 900)."""
    coin, _, tf = key.partition(" ")
    return coin, DURATIONS.get(tf, 300)


def group_of(key: str) -> str:
    """Kelompok belajar satu market."""
    coin = split_key(key)[0]
    return "+".join(MAIN) if coin in MAIN else coin


def trial_marks(view: EdgeView, ask: float, s: EdgeSettings, fee_bps: float | None, bought: bool) -> set[str]:
    """Aturan mana saja yang akan membeli saat ini. ``bought``: aturan yang dipakai (dengan hasil belajar)."""
    other = {"4": replace(s, routine_gap=0.04), "7": replace(s, routine_gap=0.07),
             "diam": replace(s, routine_z=-math.inf)}
    marks = {name for name, rule in other.items() if assess_routine(view, ask, rule, fee_bps).ok}
    if assess(view, ask, s).ok:
        marks.add("sim")
    return marks | ({"pakai"} if bought else set())


def _marks(text: str) -> tuple[str, ...]:
    return tuple(x for x in text.split(";") if x)


@dataclass(slots=True)
class Row:
    """Satu saat yang dicatat di satu ronde, dan hasil rondenya (``won`` None = belum selesai)."""
    time: float
    start: int
    asset: str                       # market, lihat ``market_key``
    side: str
    left: float
    p: float                         # peluang model
    ask: float                       # harga app
    q: float                         # peluang hasil belajar saat itu (0 = belum ada)
    learn: tuple[str, ...] = ()      # HIT / ORDER
    passed: tuple[str, ...] = ()     # aturan lain yang pertama lolos di saat ini (kunci TRIALS)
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
    """Catatan & bobot Mode Rutin, dipakai bersama semua market. Aman dipanggil dari beberapa thread."""

    def __init__(self, path: str | None = None, trim: bool = False) -> None:
        """``trim``: pangkas berkas yang terlalu besar (hanya bot; perintah btc5m-rutin cuma membaca)."""
        self.path = path
        self.lock = threading.Lock()
        self.shot_lock = threading.Lock()        # simulasi: satu pembelian per koin per waktu selesai
        self.rows: list[Row] = []
        self.pending: dict[tuple[str, int], list[Row]] = {}
        self.params: dict[str, tuple] = {}       # "BTC+ETH" / "BTC+ETH:asli" / "BNB" -> (a, b, c)
        self.count: dict[str, int] = {}          # catatan belajar tiap kelompok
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
    def prob(self, market: str, p: float, ask: float, real: bool = False) -> float | None:
        """Peluang hasil belajar (None = belum cukup catatan). ``real``: ikut belajar dari order yang terisi."""
        group = group_of(market)
        found = (self.params.get(f"{group}:asli") if real else None) or self.params.get(group)
        if found is None:
            return None
        a, b, c = found
        return expit(a + b * logit(p) + c * logit(ask))

    def state(self, group: str = "+".join(MAIN)) -> dict:
        """Kemajuan belajar satu kelompok. ``market_weight``: porsi kepercayaan ke harga app."""
        found = self.params.get(f"{group}:asli") or self.params.get(group)
        b, c = (max(x, 0.0) for x in found[1:]) if found else (0.0, 0.0)
        return {"group": group, "count": self.count.get(group, 0), "need": MIN_FIT, "active": found is not None,
                "market_weight": c / (b + c) if b + c > 0 else None}

    def see(self, market: str, start: int, side: str, left: float, p: float, ask: float, q: float | None,
            hit: bool, passed: set[str], now: float) -> None:
        """Catat saat ini bila ada aturan yang baru pertama kali lolos di ronde ini. ``hit``: aturan yang
        dipakai, sebelum hasil belajar menahannya."""
        with self.lock:
            rows = self.pending.get((market, start), [])
            learn = (HIT,) if hit and not any(HIT in r.learn for r in rows) else ()
            passed = passed - {t for r in rows for t in r.passed}
            if learn or passed:
                self.pending.setdefault((market, start), []).append(
                    Row(now, start, market, side, left, p, ask, q or 0.0, learn, tuple(sorted(passed))))

    def order(self, market: str, start: int, side: str, left: float, p: float, ask: float, q: float | None,
              kind: str, now: float) -> Row:
        """Catat pembelian ("asli" / "simulasi"). Ordernya ternyata gagal: ubah ``buy`` menjadi "gagal"."""
        row = Row(now, start, market, side, left, p, ask, q or 0.0, (ORDER,), buy=kind)
        with self.lock:
            self.pending.setdefault((market, start), []).append(row)
        return row

    def settle(self, market: str, start: int, winner: str | None, now: float) -> None:
        """Ronde selesai. ``winner`` None = hasil tidak pasti (seri): catatan dibuang."""
        with self.lock:
            rows = self.pending.pop((market, start), [])
            for old in [k for k in self.pending if k[1] < now - PENDING_MAX]:
                del self.pending[old]
            if not rows or winner is None:
                return
            for r in rows:
                r.won = r.side == winner
                if HIT in r.learn:                       # dihitung ulang tepat saat belajar
                    self.count[group_of(market)] = self.count.get(group_of(market), 0) + 1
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
        seen: dict[str, list] = {}
        filled: dict[str, list] = {}
        for r in rows:
            group = group_of(r.asset)
            point = (logit(r.p), logit(r.ask), 1.0 if r.won else 0.0,
                     0.5 ** (max(now - r.time, 0.0) / HALF_LIFE))
            if HIT in r.learn:
                seen.setdefault(group, []).append(point)
            elif ORDER in r.learn and r.buy == "asli":
                filled.setdefault(group, []).append(point)
        params: dict[str, tuple] = {}
        for group, points in seen.items():
            if len(points) < MIN_FIT:
                continue
            params[group] = fit(points, START, PRIOR_SD)
            if group in filled:
                params[f"{group}:asli"] = fit(filled[group], params[group], REAL_SD)
        with self.lock:
            self.params, self.last_fit = params, now
            self.count = {group: len(points) for group, points in seen.items()}
            self.version += 1

    def since(self, when: float) -> list[Row]:
        """Catatan selesai sejak ``when``, urut waktu."""
        with self.lock:
            return sorted((r for r in self.rows if r.time >= when), key=lambda r: r.time)

    def failed(self, since: float, until: float = math.inf, market: str = "") -> int:
        """Jumlah order uang asli yang gagal di ronde yang mulai dalam [since, until)."""
        with self.lock:
            return sum(1 for r in self.rows if r.buy == "gagal" and since <= r.start < until
                       and market in ("", r.asset))


# ---------------------------------------------------------------------------------- rem & ringkasan
def is_routine(bet: dict) -> bool:
    return SOURCE in str(bet.get("sumber") or "")


def is_rule(bet: dict) -> bool:
    """Taruhan aturan yang dipakai sekarang (bukan aturan $2 sebelumnya)."""
    return RULE_SOURCE in str(bet.get("sumber") or "")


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
    # Simpangan baku bila harganya persis adil: (1 - harga) / harga per taruhan.
    spread = math.sqrt(sum(float(b["untuk_dimenangkan"]) / float(b["jumlah"]) - 1 for b in done))
    if gain > (RESUME_Z if is_sim(bets[-1]) else REST_Z) * spread:
        return ""
    t = tally(done)
    return (f"rem otomatis: {len(done)} taruhan terakhir {t['wins']}/{t['losses']} ({_money(t['pnl'])}) -> uang asli "
            "istirahat, dicoba di simulasi sampai hasilnya pulih")


def tally(bets: list[dict]) -> dict:
    """Jumlah, menang/kalah, untung/rugi dan harga beli rata-rata (= % menang untuk impas)."""
    done = [b for b in bets if b["status"] != OPEN]
    wins = sum(1 for b in done if result_key(b) == "wins")
    staked, paid = sum(b["jumlah"] for b in done), sum(b["untuk_dimenangkan"] for b in done)
    return {"bought": len(bets), "wins": wins, "losses": len(done) - wins,
            "pnl": round(sum(b["pnl"] for b in done), 2), "price": staked / paid if paid else None}


def trial_table(rows: list[Row], stake: float) -> list[dict]:
    """Adu aturan: hasil bila tiap aturan membeli ``stake`` di saat pertama lolos, satu kali per koin per waktu
    selesai (sama seperti bot). ``rows`` urut waktu."""
    out = []
    for at in TRIALS:
        hits: dict[tuple, Row] = {}
        for r in rows:
            if (HIT in r.learn if at == "" else at in r.passed):
                coin, seconds = split_key(r.asset)
                hits.setdefault((coin, r.start + seconds), r)
        costs = [(with_fee(r.ask), r.won) for r in hits.values()]
        out.append({"at": at, "rounds": len(costs), "wins": sum(1 for _, won in costs if won),
                    "pnl": round(sum(stake / c - stake if won else -stake for c, won in costs), 2),
                    "price": len(costs) / sum(1 / c for c, _ in costs) if costs else None})
    return out


def routine_report(book: RoutineBook, real: list[dict], sim: list[dict], now: float, hours: float, stake: float,
                   live: list[str], rest: str = "") -> dict:
    """Hasil Mode Rutin semua market selama ``hours`` terakhir (0 = semua). ``real``/``sim``: taruhan Mode Rutin
    di buku uang asli / simulasi; ``live``: koin yang memakai uang asli."""
    since = now - hours * 3600 if hours > 0 else 0.0
    rows = book.since(since)
    real, sim = ([b for b in bets if b["waktu"] >= since] for bets in (real, sim))
    markets: dict[tuple, list[dict]] = {}
    for b in real + sim:
        if is_rule(b):
            markets.setdefault((b["aset"], int(b.get("durasi") or 300), is_sim(b)), []).append(b)
    rank = {coin: i for i, coin in enumerate((*MAIN, "BNB"))}
    order = sorted(markets, key=lambda k: (k[2], rank.get(k[0], len(rank)), k))
    coins = live or list(MAIN)
    return {
        "hours": hours, "live": live, "rest": rest, "stake": stake,
        "real": tally([b for b in real if is_rule(b)]), "sim": tally([b for b in sim if is_rule(b)]),
        "old": tally([b for b in real if not is_rule(b)]), "failed": book.failed(since),
        "markets": [{"label": f"{a} {tf_of(d)}", "sim": s, **tally(markets[a, d, s])} for a, d, s in order],
        "coins": coins, "trials": trial_table([r for r in rows if split_key(r.asset)[0] in coins], stake),
        "learn": [book.state(g) for g in dict.fromkeys(group_of(c) for c in coins)],
    }


def _money(v: float) -> str:
    return f"{'−' if v < 0 else '+'}${abs(v):,.2f}"


def learn_text(state: dict) -> str:
    """Kemajuan belajar satu kelompok, untuk laporan & dashboard."""
    if not state["active"]:
        return f"{state['count']}/{state['need']} catatan"
    weight = state["market_weight"]
    return f"{state['count']} catatan, ikut menahan" + (
        f" (percaya model {1 - weight:.0%}, app {weight:.0%})" if weight is not None else "")


def format_routine(r: dict, when: str) -> str:
    """Laporan btc5m-rutin (lebar <= 44 kolom untuk HP)."""
    lines = ["🔁 MODE RUTIN · " + (f"{r['hours']:g} jam terakhir" if r["hours"] > 0 else "sejak awal"), f"dibaca {when}"]
    for name, t in (("💰 UANG ASLI", r["real"]), ("🧪 SIMULASI", r["sim"])):
        if not t["bought"] and name != "💰 UANG ASLI":
            continue
        lines += ["", f"{name}: {t['bought']} pembelian"]
        done = t["wins"] + t["losses"]
        if done:
            lines += [f"  {t['wins']} menang / {t['losses']} kalah · {_money(t['pnl'])}",
                      f"  menang {t['wins'] / done:.0%} · impas di {t['price']:.0%}"]
        if name != "💰 UANG ASLI":
            continue
        if done < t["bought"]:
            lines.append(f"  ⏳ {t['bought'] - done} menunggu hasil")
        if r["failed"]:
            lines.append(f"  order gagal {r['failed']} (uang tidak terpakai)")
        if r["old"]["bought"]:
            old = r["old"]
            lines.append(f"  aturan $2 lama: {old['wins']}/{old['losses']} · {_money(old['pnl'])}")
        if r["rest"]:
            lines.append("  ⏸ rem otomatis: uang asli istirahat")
        if not r["live"]:
            lines.append("  tidak dipakai (BOT_EDGE_NYATA=tidak)")
    if r["markets"]:
        lines += ["", "Per market (menang/kalah):"]
        for m in r["markets"]:
            wl = f"{m['wins']}/{m['losses']}"
            lines.append(f"  {'🧪' if m['sim'] else '💰'} {m['label']:<8} {wl:>7}  {_money(m['pnl']):>9}")
    for state in r["learn"]:
        text = learn_text(state) if state["active"] else f"{learn_text(state)} (ikut menahan setelah {state['need']})"
        lines += ["", f"Belajar {state['group']}:", *("  " + part for part in text.replace(" (", "\n(").split("\n"))]
    if any(t["rounds"] for t in r["trials"]):
        lines += ["", f"Adu aturan {'+'.join(r['coins'])} (tanpa uang, ${r['stake']:g}):",
                  "  aturan         beli menang impas    hasil"]
        for t in r["trials"]:
            won = f"{t['wins'] / t['rounds']:.0%}" if t["rounds"] else "–"
            price = f"{t['price']:.0%}" if t["rounds"] else "–"
            name = TRIALS[t["at"]] + (" ◀" if t["at"] == "pakai" else "")
            lines.append(f"  {name:<13}{t['rounds']:>6} {won:>6} {price:>5} {_money(t['pnl']):>8}")
    return "\n".join(lines)
