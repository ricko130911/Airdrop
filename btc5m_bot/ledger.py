"""Catatan taruhan uang asli: saldo, untung/rugi, dan saran ukuran taruhan.

Pengguna mencatat dua angka dari aplikasi sebelum/ sesudah membeli:
  * Jumlah USDT       (modal taruhan)
  * Untuk Dimenangkan (uang yang diterima bila menang, sudah termasuk biaya)
Harga efektif = Jumlah / Untuk Dimenangkan. Untung bila menang = Untuk Dimenangkan - Jumlah;
rugi bila kalah = -Jumlah. Hasil ronde diambil dari bot (harga akhir vs target).
"""

from __future__ import annotations

import csv
import json
import os
import threading
import time
from dataclasses import asdict, astuple, dataclass, replace

from .rounds import round_result

FIELDS = ["id", "waktu", "ronde_mulai_epoch", "sisi", "jumlah", "untuk_dimenangkan",
          "status", "pnl", "target", "harga_akhir", "sumber", "order_id", "aset", "durasi", "resmi",
          "lembar", "hasil_jual", "waktu_jual", "order_jual"]
OPEN, WIN, LOSS = "TERBUKA", "MENANG", "KALAH"
# Binance membayar KEDUA sisi sebagian (mis. 0,5 per lembar) — di app: "Diselesaikan (Seri)".
DRAW = "SERI"
DONE = (WIN, LOSS, DRAW)              # dinilai dari harga akhir ronde (bisa dicocokkan dengan hasil resmi)
SOLD = "DIJUAL"                       # lembarnya dijual sebelum ronde selesai (jual cepat)
CLOSED = (*DONE, SOLD)
SELLING = "?"                         # kolom order_jual: order jual sedang dikirim, id-nya belum diketahui
# Kolom "resmi": "" = belum dicek dengan hasil resmi Binance; "1" / "0" / "0.5" = bayaran resmi per lembar
# (sama dengan catatan bot); awalan "!" = catatan bot DIKOREKSI ke hasil resmi; "?" = tidak ditemukan.
TRIAL_PREFIX = "uji-"   # sumber taruhan uji (simulasi) dari market uang asli yang dibatasi
MAX_GROWTH = 10.0      # "taruhan ikut saldo": taruhan maks paling besar 10x pengaturan


@dataclass
class AccountSettings:
    modal_awal: float = 100.0
    taruhan_min: float = 20.0
    taruhan_maks: float = 40.0
    batas_rugi_harian: float = 40.0
    untung_min: float = 2.0         # untung minimal bila menang per taruhan otomatis (0 = mati)
    # Target untung per hari: setelah untung hari ini >= target, bot berhenti membeli uang asli sampai
    # besok (kecuali BOT_TARGET_LANJUT=ya). Target bukan jaminan; 0 = mati.
    target_harian: float = 50.0
    # Taruhan ikut saldo (compounding): saldo dasar saat diaktifkan, 0 = mati. Bila aktif, taruhan
    # maksimal dan batas rugi harian dikalikan saldo sekarang / saldo dasar: naik saat saldo naik,
    # TURUN saat saldo turun. Taruhan minimal dan target harian tetap.
    ikut_saldo: float = 0.0

    def scaled(self, balance: float) -> "AccountSettings":
        """Pengaturan yang berlaku untuk saldo ``balance`` (sama persis bila ikut saldo mati)."""
        k = self.growth(balance)
        if k is None:
            return self
        limit = max(round(self.batas_rugi_harian * k, 2), 0.01) if self.batas_rugi_harian > 0 else 0.0
        return replace(self, taruhan_maks=max(self.taruhan_min, round(self.taruhan_maks * k, 2)),
                       batas_rugi_harian=limit)

    def growth(self, balance: float) -> float | None:
        if self.ikut_saldo <= 0:
            return None
        return min(max(balance, 0.0) / self.ikut_saldo, MAX_GROWTH)

    def validate(self) -> None:
        if self.modal_awal <= 0:
            raise ValueError("modal awal harus > 0")
        if not 0 < self.taruhan_min <= self.taruhan_maks:
            raise ValueError("taruhan minimal harus > 0 dan <= maksimal")
        if self.batas_rugi_harian < 0:
            raise ValueError("batas rugi harian tidak boleh negatif")
        if not 0 <= self.untung_min <= 100:
            raise ValueError("untung minimal harus 0–100 (0 = mati)")
        if not 0 <= self.target_harian <= 1_000_000:
            raise ValueError("target harian tidak boleh negatif (0 = mati)")
        if not 0 <= self.ikut_saldo <= 10_000_000:
            raise ValueError("saldo dasar 'ikut saldo' tidak boleh negatif (0 = mati)")


def suggest_stake(guard_ratio: float | None, settings: AccountSettings, balance: float,
                  loss_room: float) -> float:
    """Saran taruhan: minimal, tengah, atau maksimal sesuai seberapa aman jarak ke target.

    Rasio = jarak ke target / lonjakan terbesar 30 menit. Sinyal butuh >= 1.
    < 1.5 -> minimal, 1.5-2.5 -> tengah, >= 2.5 -> maksimal. Ini aturan kehati-hatian
    (makin jauh dari lonjakan terbesar, makin aman), bukan hasil optimasi.
    """
    lo, hi = settings.taruhan_min, settings.taruhan_maks
    ratio = guard_ratio or 0.0
    if ratio >= 2.5:
        stake = hi
    elif ratio >= 1.5:
        stake = round((lo + hi) / 2.0)
    else:
        stake = lo
    if settings.batas_rugi_harian > 0:
        stake = min(stake, max(loss_room, 0.0))
    return max(0.0, min(stake, max(balance, 0.0)))


class Ledger:
    def __init__(self, data_dir: str | None) -> None:
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, "taruhan.csv") if data_dir else None
        self.settings_path = os.path.join(data_dir, "akun.json") if data_dir else None
        # Waktu taruhan uang asli pertama (untuk "uptime uang asli"); disimpan terpisah supaya tidak
        # bergeser bila taruhan lama dihapus. Hanya taruhan yang sudah selesai yang dicatat permanen:
        # order gagal dihapus dari catatan dan tidak boleh menjadi awal hitungan.
        self.start_path = os.path.join(data_dir, "mulai.json") if data_dir else None
        self.first_bet_at: float | None = None
        self.lock = threading.Lock()
        self.bets: list[dict] = []
        # Naik tiap catatan berubah: ringkasan hanya dihitung ulang bila perlu (dashboard memintanya tiap
        # detik, dan Mode Rutin menambah ±200 taruhan per hari).
        self.version = 0
        self._summary: tuple[tuple, dict] | None = None
        self.settings = AccountSettings()
        self.last_loss = 0.0          # kekalahan BESAR terakhir: jeda bersama semua market
        self.last_loss_asset: dict[str, float] = {}   # kekalahan tembakan kecil (dinaikkan): jeda aset itu
        # kekalahan taruhan seukuran taruhan minimal ($2), per (aset, durasi): jeda market itu saja
        # (BOT_MIN_BEBAS=ya) atau aset itu (BOT_MIN_BEBAS=tidak)
        self.last_loss_market: dict[tuple[str, int], float] = {}
        # Dipegang selama cek batas per ronde -> kirim order -> catat, supaya dua aset tidak
        # menembak bersamaan melewati batas.
        self.shot_lock = threading.Lock()
        if data_dir:
            os.makedirs(data_dir, exist_ok=True)
        self._load()

    # ------------------------------------------------------------------ simpan/muat
    def _load(self) -> None:
        if self.settings_path and os.path.exists(self.settings_path):
            try:
                with open(self.settings_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                self.settings = AccountSettings(**{k: float(v) for k, v in data.items()
                                                   if k in AccountSettings.__dataclass_fields__})
            except (ValueError, TypeError, json.JSONDecodeError):
                self.settings = AccountSettings()
        if self.path and os.path.exists(self.path):
            with open(self.path, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    try:
                        self.bets.append(_parse_row(row))
                    except (KeyError, ValueError):
                        continue
        if self.start_path and os.path.exists(self.start_path):
            try:
                with open(self.start_path, encoding="utf-8") as fh:
                    value = json.load(fh).get("taruhan_pertama")
                self.first_bet_at = float(value) if value else None
            except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
                self.first_bet_at = None
        # Data lama (sebelum fitur ini): ambil dari taruhan selesai paling awal.
        self._remember_start(b["waktu"] for b in self.bets if b["status"] != OPEN)

    def _remember_start(self, times) -> None:
        """Simpan waktu taruhan pertama bila ada yang lebih awal dari yang tercatat."""
        earliest = min(times, default=None)
        if earliest is None or (self.first_bet_at is not None and self.first_bet_at <= earliest):
            return
        self.first_bet_at = float(earliest)
        if self.start_path:
            tmp = self.start_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"taruhan_pertama": self.first_bet_at}, fh)
            os.replace(tmp, self.start_path)

    def live_since(self) -> float | None:
        """Awal "uptime uang asli": taruhan pertama (yang selesai, atau yang masih terbuka bila lebih awal)."""
        with self.lock:
            times = [b["waktu"] for b in self.bets]
            first = self.first_bet_at
        if first is not None:
            times.append(first)
        return min(times, default=None)

    def _save(self) -> None:
        self.version += 1
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            writer.writeheader()
            for bet in self.bets:
                writer.writerow({k: ("" if bet.get(k) is None else bet.get(k)) for k in FIELDS})
        os.replace(tmp, self.path)

    def update_settings(self, **values: float) -> AccountSettings:
        with self.lock:
            new = AccountSettings(**{**asdict(self.settings),
                                     **{k: float(v) for k, v in values.items()
                                        if k in AccountSettings.__dataclass_fields__ and v is not None}})
            new.validate()
            self.settings = new
            if self.settings_path:
                with open(self.settings_path, "w", encoding="utf-8") as fh:
                    json.dump(asdict(new), fh)
            return new

    # ------------------------------------------------------------------ taruhan
    def add_bet(self, round_start: int, side: str, amount: float, payout: float,
                now: float | None = None, source: str = "manual", order_id: str | None = None,
                asset: str = "BTC", duration: int = 300) -> dict:
        """``payout``: diterima bila menang = jumlah lembarnya ($1 per lembar)."""
        side = side.upper()
        if side not in ("NAIK", "TURUN"):
            raise ValueError("sisi harus NAIK atau TURUN")
        if amount <= 0 or payout <= 0:
            raise ValueError("jumlah dan untuk dimenangkan harus > 0")
        if payout < amount:
            raise ValueError("'Untuk Dimenangkan' lebih kecil dari jumlah taruhan; periksa angkanya")
        if amount > 100_000:
            raise ValueError("jumlah terlalu besar")
        with self.lock:
            bet = {
                "id": (max((b["id"] for b in self.bets), default=0) + 1),
                "waktu": now if now is not None else time.time(),
                "ronde_mulai_epoch": int(round_start),
                "sisi": side,
                "jumlah": round(amount, 2),
                "untuk_dimenangkan": round(payout, 2),
                "status": OPEN,
                "pnl": None,
                "target": None,
                "harga_akhir": None,
                "sumber": source,
                "order_id": order_id,
                "aset": asset.upper(),
                "durasi": int(duration),
                "resmi": "",
                "lembar": round(payout, 6),
                "hasil_jual": None,
                "waktu_jual": None,
                "order_jual": None,
            }
            self.bets.append(bet)
            self._save()
            return dict(bet)

    def update_bet(self, bet_id: int, amount: float | None = None, payout: float | None = None) -> dict | None:
        """Perbarui jumlah/untuk dimenangkan (mis. dari hasil order sebenarnya).

        Bila hanya jumlah yang diketahui dan jauh lebih kecil (order terisi sebagian), lembar yang
        dimenangkan ikut dikecilkan sebanding supaya untung tidak tercatat terlalu tinggi."""
        with self.lock:
            for bet in self.bets:
                if bet["id"] == bet_id and bet["status"] == OPEN:
                    if amount and not payout and bet["jumlah"] > 0 and amount < bet["jumlah"] * 0.95:
                        bet["lembar"] = round(shares_of(bet) * amount / bet["jumlah"], 6)
                        bet["untuk_dimenangkan"] = round(bet["untuk_dimenangkan"] * amount / bet["jumlah"], 2)
                    if amount:
                        bet["jumlah"] = round(amount, 2)
                    if payout:
                        bet["untuk_dimenangkan"], bet["lembar"] = round(payout, 2), round(payout, 6)
                    self._save()
                    return dict(bet)
        return None

    # ------------------------------------------------------------------ jual cepat
    def mark_sale(self, bet_id: int, order_id: str | None) -> bool:
        """Order jual taruhan ini: ``SELLING`` tepat sebelum dikirim, lalu id ordernya; None = tidak jadi terjual.
        Selama terisi, ``settle_round`` tidak menyentuh taruhannya. Disimpan ke disk supaya bot yang di-restart di
        tengah penjualan tetap tahu."""
        with self.lock:
            for bet in self.bets:
                if bet["id"] == bet_id and bet["status"] == OPEN:
                    if bet.get("order_jual") != order_id:
                        bet["order_jual"] = order_id
                        self._save()
                    return True
        return False

    def sell_bet(self, bet_id: int, proceeds: float, now: float | None = None,
                 order_id: str | None = None) -> dict | None:
        """Taruhan terjual sebelum ronde selesai. ``proceeds``: USDT yang diterima setelah biaya."""
        with self.lock:
            for bet in self.bets:
                if bet["id"] == bet_id and bet["status"] == OPEN:
                    bet["status"] = SOLD
                    bet["hasil_jual"] = round(proceeds, 2)
                    bet["pnl"] = round(bet["hasil_jual"] - bet["jumlah"], 2)
                    bet["waktu_jual"] = now if now is not None else time.time()
                    bet["order_jual"] = order_id or bet.get("order_jual")
                    self._save()
                    done = dict(bet)
                    break
            else:
                return None
        self._remember_start([done["waktu"]])
        return done

    def is_minimal(self, bet: dict) -> bool:
        """Taruhan kecil: tembakan kecil, atau jumlahnya sekitar taruhan minimal (<= 1,25x)."""
        return is_small(bet) or self.is_min_size(bet)

    def is_min_size(self, bet: dict) -> bool:
        return is_min_size(bet, self.settings.taruhan_min)

    def _rounds(self, asset: str, duration: int | None = None,
                extra: list[dict] | None = None, big: bool = False) -> list[dict]:
        """Taruhan selesai satu aset digabung per ronde market (aset + durasi + mulai ronde), urut lama ->
        baru. Potongan order bertahap / tembakan kecil + tambahan di ronde yang sama = SATU hasil.

        ``extra``: taruhan dari pembukuan lain (taruhan uji di simulasi) yang ikut dihitung; urutan
        gabungan memakai waktu taruhan. ``big``: hanya taruhan besar (tembakan kecil & taruhan seukuran
        taruhan minimal tidak dihitung) -> rekor mengukur jenis taruhan yang masih memakai uang asli."""
        def wanted(b: dict) -> bool:
            return (b["status"] in CLOSED and str(b.get("aset") or "BTC").upper() == asset.upper()
                    and (duration is None or int(b.get("durasi") or 300) == int(duration))
                    and not (big and self.is_minimal(b)))

        with self.lock:
            done = [dict(b) for b in self.bets if wanted(b)]
        if extra:
            done += [dict(b) for b in extra if wanted(b)]
            order = sorted(done, key=lambda b: (float(b.get("waktu") or 0.0), b["id"]))
        else:
            order = sorted(done, key=lambda b: b["id"])
        rounds: dict[tuple, dict] = {}
        for seq, b in enumerate(order):
            key = (int(b.get("durasi") or 300), b["ronde_mulai_epoch"])
            r = rounds.setdefault(key, {"id": b["id"], "seq": seq, "pnl": 0.0, "loss": False})
            r["id"], r["seq"] = b["id"], seq
            r["pnl"] = round(r["pnl"] + b["pnl"], 2)
        for r in rounds.values():
            r["loss"] = r["pnl"] < 0         # balik arah: satu sisi kalah, hasil ronde = jumlah keduanya
        return sorted(rounds.values(), key=lambda r: r["seq"])

    def recent_record(self, asset: str, n: int = 10, extra: list[dict] | None = None,
                      big: bool = False) -> tuple[int, int]:
        """(jumlah, kalah) dari ``n`` ronde selesai terakhir untuk satu aset (semua durasi). Beberapa
        taruhan di ronde market yang sama dihitung satu. ``extra``: taruhan uji yang ikut dihitung.
        ``big``: hanya taruhan besar."""
        last = self._rounds(asset, extra=extra, big=big)[-n:] if n > 0 else []
        return len(last), sum(1 for r in last if r["loss"])

    def market_record(self, asset: str, duration: int, n: int = 10,
                      extra: list[dict] | None = None, big: bool = False) -> tuple[int, float]:
        """(jumlah, untung/rugi) dari ``n`` ronde selesai terakhir satu market (aset + durasi)."""
        last = self._rounds(asset, duration, extra=extra, big=big)[-n:] if n > 0 else []
        return len(last), round(sum(r["pnl"] for r in last), 2)

    def trial_bets(self) -> list[dict]:
        """Salinan taruhan uji (sumber "uji-..."): peluang market uang asli yang dibatasi, dicatat di
        simulasi saat uang asli hanya untuk taruhan besar (BOT_HANYA_BESAR)."""
        with self.lock:
            return [dict(b) for b in self.bets if is_trial(b)]

    def bets_ending_at(self, round_end: int) -> list[dict]:
        """Taruhan (semua aset & durasi) yang rondenya berakhir di detik ini — untuk batas korelasi:
        5m, 15m dan 1h yang berakhir bersamaan pada dasarnya taruhan yang sama."""
        with self.lock:
            return [dict(b) for b in self.bets
                    if b["ronde_mulai_epoch"] + int(b.get("durasi") or 300) == int(round_end)]

    def held(self, round_start: int, asset: str, duration: int) -> list[dict]:
        """Taruhan yang masih terbuka di satu ronde satu market (dipanggil tiap detik: hanya melihat yang terbaru)."""
        out = []
        with self.lock:
            for b in reversed(self.bets):
                if b["waktu"] < round_start - 5:
                    break
                if (b["status"] == OPEN and b["ronde_mulai_epoch"] == round_start
                        and (b.get("aset") or "BTC") == asset and int(b.get("durasi") or 300) == duration):
                    out.append(dict(b))
        return out[::-1]

    def bets_in_round(self, round_start: int) -> list[dict]:
        """Taruhan (semua aset, semua status) di ronde ini — untuk batas korelasi per ronde."""
        with self.lock:
            return [dict(b) for b in self.bets if b["ronde_mulai_epoch"] == round_start]

    def get(self, bet_id: int) -> dict | None:
        with self.lock:
            for bet in self.bets:
                if bet["id"] == bet_id:
                    return dict(bet)
        return None

    def delete_bet(self, bet_id: int) -> bool:
        with self.lock:
            before = len(self.bets)
            self.bets = [b for b in self.bets if b["id"] != bet_id]
            if len(self.bets) != before:
                self._save()
                return True
            return False

    def settle_round(self, round_start: int, strike: float, final: float,
                     asset: str | None = None, duration: int | None = None) -> list[dict]:
        """Selesaikan taruhan terbuka ronde ini (untuk satu aset bila ``asset`` diisi).
        Harga akhir = target: SERI, kedua sisi dibayar separuh (0,5 per lembar); di market 1 jam: NAIK menang.
        Yang order jualnya masih diperiksa (``mark_sale``) dilewati: mungkin sudah terjual."""
        settled = []
        with self.lock:
            for bet in self.bets:
                if bet["status"] != OPEN or bet["ronde_mulai_epoch"] != round_start or bet.get("order_jual"):
                    continue
                if asset is not None and bet.get("aset", "BTC") != asset.upper():
                    continue
                if duration is not None and int(bet.get("durasi") or 300) != int(duration):
                    continue
                result = round_result(strike, final, int(bet.get("durasi") or 300))
                bet["status"] = DRAW if result == DRAW else WIN if bet["sisi"] == result else LOSS
                paid = bet["untuk_dimenangkan"] * (0.5 if result == DRAW else 1.0)
                bet["pnl"] = -bet["jumlah"] if bet["status"] == LOSS else round(paid - bet["jumlah"], 2)
                bet["target"], bet["harga_akhir"] = strike, final
                if bet["status"] == LOSS:
                    name = str(bet.get("aset") or "BTC").upper()
                    if self.is_min_size(bet):
                        self.last_loss_market[(name, int(bet.get("durasi") or 300))] = time.time()
                    elif self.is_minimal(bet):
                        self.last_loss_asset[name] = time.time()
                    else:
                        self.last_loss = time.time()
                settled.append(dict(bet))
            if settled:
                self._save()
                self._remember_start(b["waktu"] for b in settled)
        return settled

    # ------------------------------------------------------------------ hasil resmi Binance
    def unverified(self, since: float = 0.0) -> list[dict]:
        """Taruhan selesai yang belum dicocokkan dengan hasil resmi Binance (kolom resmi kosong)."""
        with self.lock:
            return [dict(b) for b in self.bets
                    if b["status"] in DONE and not b.get("resmi") and b["waktu"] >= since]

    def apply_official(self, bet_id: int, ratio: float) -> dict | None:
        """Catat hasil resmi (bayaran per lembar ``ratio``: 1 menang, 0 kalah, 0,5 seri, ...).

        Bila berbeda dengan catatan bot, status & untung/rugi dikoreksi dan dikembalikan
        {"bet": ..., "old_status": ..., "old_pnl": ...}; bila sama: None."""
        ratio = min(max(float(ratio), 0.0), 1.0)
        with self.lock:
            bet = next((b for b in self.bets if b["id"] == bet_id and b["status"] in DONE), None)
            if bet is None:
                return None
            status = status_for_ratio(ratio)
            pnl = round(bet["untuk_dimenangkan"] * ratio - bet["jumlah"], 2)
            if status == WIN:
                pnl = round(bet["untuk_dimenangkan"] - bet["jumlah"], 2)
            elif status == LOSS:
                pnl = -bet["jumlah"]
            changed = status != bet["status"] or abs(pnl - float(bet["pnl"] or 0.0)) >= 0.01
            old = {"old_status": bet["status"], "old_pnl": bet["pnl"]}
            bet["resmi"] = ("!" if changed else "") + f"{ratio:g}"
            if changed:
                bet["status"], bet["pnl"] = status, pnl
            self._save()
            return {"bet": dict(bet), **old} if changed else None

    def mark_unverifiable(self, bet_ids) -> None:
        """Taruhan yang tidak ada di riwayat posisi resmi: berhenti dicek ("?")."""
        ids = set(bet_ids)
        if not ids:
            return
        with self.lock:
            for bet in self.bets:
                if bet["id"] in ids and not bet.get("resmi"):
                    bet["resmi"] = "?"
            self._save()

    # ------------------------------------------------------------------ ringkasan
    def pnl_today(self, zone_offset_minutes: int | None = None, now: float | None = None) -> float:
        """Untung/rugi taruhan yang sudah selesai hari ini (ringan, untuk dicek tiap pindai)."""
        day_start = _day_start(zone_offset_minutes, now)
        with self.lock:
            return round(sum(b["pnl"] for b in self.bets
                             if b["status"] != OPEN and b["waktu"] >= day_start), 2)

    def target_hit(self, zone_offset_minutes: int | None = None, now: float | None = None) -> bool:
        target = self.settings.target_harian
        return target > 0 and self.pnl_today(zone_offset_minutes, now) >= target

    def recent_bets(self, source: str, asset: str, duration: int, since: float) -> list[dict]:
        """Taruhan satu market sejak ``since`` yang sumbernya ``source``, asli atau simulasi (urut waktu)."""
        out = []
        with self.lock:
            for b in reversed(self.bets):            # terbaru di belakang: berhenti begitu lewat batas
                if b["waktu"] < since:
                    break
                if (str(b.get("sumber") or "").endswith(source) and (b.get("aset") or "BTC") == asset
                        and int(b.get("durasi") or 300) == duration):
                    out.append(dict(b))
        return out[::-1]

    def summary(self, zone_offset_minutes: int | None = None, now: float | None = None) -> dict:
        now = now if now is not None else time.time()
        day_start = _day_start(zone_offset_minutes, now)
        key = (self.version, day_start, zone_offset_minutes, astuple(self.settings))
        cached = self._summary
        if cached is None or cached[0] != key:
            cached = self._summary = (key, self._summarize(zone_offset_minutes, day_start))
        since = cached[1]["live_since"]
        return {**cached[1], "live_for": max(now - since, 0.0) if since is not None else None}

    def _summarize(self, zone_offset_minutes: int | None, day_start: float) -> dict:
        offset = (zone_offset_minutes or 0) * 60
        with self.lock:
            bets = [dict(b) for b in self.bets]
            s = self.settings
        done = [b for b in bets if b["status"] != OPEN]
        pnl_total = round(sum(b["pnl"] for b in done), 2)
        today = [b for b in done if b["waktu"] >= day_start]
        pnl_today = round(sum(b["pnl"] for b in today), 2)
        open_amount = round(sum(b["jumlah"] for b in bets if b["status"] == OPEN), 2)
        open_min = [b for b in bets if b["status"] == OPEN and is_min_size(b, s.taruhan_min)]
        open_min_amount = round(sum(b["jumlah"] for b in open_min), 2)
        balance = round(s.modal_awal + pnl_total, 2)
        wins = sum(1 for b in done if result_key(b) == "wins")
        official = {"checked": sum(1 for b in done if official_ratio(b) is not None),
                    "corrected": sum(1 for b in done if str(b.get("resmi") or "").startswith("!")),
                    "pending": sum(1 for b in done if b["status"] != SOLD and not b.get("resmi"))}
        staked = sum(b["jumlah"] for b in done)
        # Sisa batas rugi dihitung seolah semua taruhan terbuka kalah: beberapa taruhan di waktu selesai
        # yang sama tidak bisa bersama-sama melewati batas rugi harian.
        eff = s.scaled(balance)              # taruhan ikut saldo: batas rugi ikut berubah
        loss_room = (eff.batas_rugi_harian + min(pnl_today, 0.0) - open_amount
                     if eff.batas_rugi_harian > 0 else balance)
        # Taruhan $2 bebas (BOT_MIN_BEBAS): taruhan besar tidak menghitung taruhan $2 yang terbuka, dan
        # taruhan $2 hanya berhenti bila rugi yang SUDAH terjadi hari ini mencapai batas rugi harian.
        realized_room = (eff.batas_rugi_harian + min(pnl_today, 0.0)
                         if eff.batas_rugi_harian > 0 else balance)
        by_asset: dict[str, dict] = {}
        by_market: dict[str, dict] = {}
        for b in bets:
            market = f"{b.get('aset') or 'BTC'}-{tf_name(int(b.get('durasi') or 300))}"
            for group, key in ((by_asset, b.get("aset") or "BTC"), (by_market, market)):
                a = group.setdefault(key, {"bets": 0, "wins": 0, "losses": 0, "pnl_total": 0.0,
                                           "pnl_today": 0.0, "open_amount": 0.0, "staked": 0.0})
                if b["status"] == OPEN:
                    a["open_amount"] = round(a["open_amount"] + b["jumlah"], 2)
                    continue
                a["bets"] += 1
                a[result_key(b)] += 1
                a["pnl_total"] = round(a["pnl_total"] + b["pnl"], 2)
                a["staked"] = round(a["staked"] + b["jumlah"], 2)
                if b["waktu"] >= day_start:
                    a["pnl_today"] = round(a["pnl_today"] + b["pnl"], 2)
        # Rekap per hari (7 hari terakhir yang ada taruhannya + hari ini), terbaru dulu.
        days: dict[float, dict] = {day_start: {"day_start": day_start, "bets": 0, "wins": 0, "losses": 0,
                                               "pnl": 0.0, "staked": 0.0}}
        for b in done:
            key = (b["waktu"] + offset) // 86400 * 86400 - offset
            d = days.setdefault(key, {"day_start": key, "bets": 0, "wins": 0, "losses": 0, "pnl": 0.0,
                                      "staked": 0.0})
            d["bets"] += 1
            d[result_key(b)] += 1
            d["pnl"] = round(d["pnl"] + b["pnl"], 2)
            d["staked"] = round(d["staked"] + b["jumlah"], 2)
        by_day = sorted(days.values(), key=lambda d: -d["day_start"])[:7]
        target = s.target_harian
        since = self.live_since()
        return {
            "settings": asdict(s),
            "balance": balance,
            "available": round(balance - open_amount, 2),
            "open_amount": open_amount,
            "pnl_total": pnl_total,
            "pnl_today": pnl_today,
            "bets_total": len(done),
            "wins": wins,
            "losses": len(done) - wins,
            "draws": sum(1 for b in done if b["status"] == DRAW),
            "sold": sum(1 for b in done if b["status"] == SOLD),
            "official": official,
            "roi": (pnl_total / staked) if staked else None,
            "loss_room_today": round(max(loss_room, 0.0), 2),
            "loss_room_big": round(max(realized_room - (open_amount - open_min_amount), 0.0), 2),
            "loss_room_min": round(max(realized_room, 0.0), 2),
            "open_min_count": len(open_min),
            "open_min_amount": open_min_amount,
            "stop_today": eff.batas_rugi_harian > 0 and -pnl_today >= eff.batas_rugi_harian,
            "effective": {"taruhan_maks": eff.taruhan_maks, "batas_rugi_harian": eff.batas_rugi_harian,
                          "faktor": s.growth(balance)},
            "day_start": day_start,
            "target_today": target,
            "target_hit": target > 0 and pnl_today >= target,
            "by_day": by_day,
            "live_since": since,
            "recent": sorted(bets, key=lambda b: b["id"], reverse=True)[:30],
            "by_asset": by_asset,
            "by_market": by_market,
        }


def _day_start(zone_offset_minutes: int | None, now: float | None) -> float:
    now = now if now is not None else time.time()
    offset = (zone_offset_minutes or 0) * 60
    return (now + offset) // 86400 * 86400 - offset


def fmt_uptime(seconds: float | None, with_seconds: bool = False) -> str:
    """Lama berjalan dalam bahasa Indonesia, mis. "5 hari 3 jam 12 menit"."""
    if seconds is None:
        return "–"
    total = int(max(seconds, 0))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{days} hari"] if days else []
    if days or hours:
        parts.append(f"{hours} jam")
    parts.append(f"{minutes} menit")
    if with_seconds or total < 60:
        parts.append(f"{secs} detik")
    return " ".join(parts)


def is_small(bet: dict) -> bool:
    """Taruhan dari "tembakan kecil" Edge scan (sumber edge-kecil / simulasi-edge-kecil)."""
    return str(bet.get("sumber") or "").endswith("kecil")


def is_trial(bet: dict) -> bool:
    """Taruhan uji: peluang market uang asli yang dibatasi, dicatat di simulasi (sumber uji-edge...)."""
    return str(bet.get("sumber") or "").startswith(TRIAL_PREFIX)


def is_min_size(bet: dict, stake_min: float) -> bool:
    """Taruhan seukuran taruhan minimal (mis. $2; <= 1,25x untuk isi sebagian / pembulatan)."""
    return float(bet.get("jumlah") or 0.0) <= stake_min * 1.25 + 1e-9


def shares_of(bet: dict) -> float:
    """Jumlah lembar yang dipegang taruhan ini (catatan lama: dari "untuk dimenangkan")."""
    return float(bet.get("lembar") or bet["untuk_dimenangkan"])


def _parse_row(row: dict) -> dict:
    pnl = row.get("pnl")

    def number(key: str) -> float | None:
        return float(row[key]) if row.get(key) else None

    return {
        "id": int(row["id"]),
        "waktu": float(row["waktu"]),
        "ronde_mulai_epoch": int(row["ronde_mulai_epoch"]),
        "sisi": row["sisi"],
        "jumlah": float(row["jumlah"]),
        "untuk_dimenangkan": float(row["untuk_dimenangkan"]),
        "status": row["status"],
        "pnl": float(pnl) if pnl not in (None, "") else None,
        "target": number("target"),
        "harga_akhir": number("harga_akhir"),
        "sumber": row.get("sumber") or "manual",
        "order_id": row.get("order_id") or None,
        "aset": (row.get("aset") or "BTC").upper(),
        "durasi": int(float(row.get("durasi") or 300)),
        "resmi": row.get("resmi") or "",
        "lembar": number("lembar"),
        "hasil_jual": number("hasil_jual"),
        "waktu_jual": number("waktu_jual"),
        "order_jual": row.get("order_jual") or None,
    }


def result_key(bet: dict) -> str:
    """"wins" / "losses" untuk hitungan menang-kalah. SERI dan yang dijual dihitung menang bila untung."""
    if bet["status"] == WIN:
        return "wins"
    if bet["status"] in (DRAW, SOLD) and float(bet.get("pnl") or 0.0) > 0:
        return "wins"
    return "losses"


def official_ratio(bet: dict) -> float | None:
    """Bayaran resmi per lembar yang tercatat (None = belum dicek / tidak ditemukan)."""
    text = str(bet.get("resmi") or "").lstrip("!")
    try:
        return float(text) if text else None
    except ValueError:
        return None


def status_for_ratio(ratio: float) -> str:
    if ratio >= 0.999:
        return WIN
    return DRAW if ratio > 0.001 else LOSS


def tf_name(seconds: int) -> str:
    from .rounds import tf_of

    return tf_of(seconds)
