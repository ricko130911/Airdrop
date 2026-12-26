"""Strategi "Edge scan": beli hanya saat harga jual di app lebih murah dari peluang model.

Di detik-detik terakhir, sisi yang hampir pasti menang sudah dibeli bot lain di 99¢ dan tidak ada
penjual. Peluang nyata justru muncul lebih awal, saat harga di app tertinggal dari pergerakan BTC.
Setiap detik dalam jendela pindai (bawaan 180 → 10 detik sebelum ronde berakhir) bot:

  1. menghitung peluang sisi unggul (model ekor tebal) dan peluang "uji stres" (volatilitas x1.5);
  2. membaca harga jual termurah sisi itu di order book;
  3. membeli HANYA jika:
       * peluang model >= min_prob (bawaan 80%) — hindari ronde untung-untungan;
       * selisih peluang - harga >= min_edge (bawaan 3 poin) dan <= max_edge (selisih yang
         terlalu besar dianggap data salah/tertinggal);
       * peluang uji stres masih >= harga + 0,5 poin (tetap untung walau pasar lebih liar);
       * harga BTC tidak sedang bergerak cepat ke arah target (momentum 5 detik);
       * target resmi API tersedia dan harga live dari WebSocket;
       * belum menembak di ronde ini dan tidak dalam jeda setelah kalah;
  4. ukuran taruhan = 1/4 Kelly dari modal, dibatasi taruhan min/maks, batas rugi harian,
     saldo dan likuiditas; harga terburuk (termasuk biaya & slippage) tetap dicek dari quote.

"Tembakan kecil": saat arah hampir pasti (peluang model >= 90%) tetapi selisih hanya 1-3 poin, bot
membeli sebesar taruhan minimal (mis. $2) dengan semua pemeriksaan lain tetap sama (uji stres,
momentum, harga terburuk dari quote). Bila kemudian di ronde yang sama selisihnya membesar (>= 3 poin),
bot MENAMBAH taruhan ukuran Kelly di sisi yang sama.

"Mode Rutin" (``assess_routine``, BOT_RUTIN=ya) memakai taruhan kecil yang tetap di market kripto 5m/15m/1h. Aturan
belinya (BOT_RUTIN_ATURAN): "kuat" = syarat 3 di atas dengan peluang model minimal 85%, atau "celah" = harga app cukup
jauh di bawah peluang gabungan (model + harga app). Aturan "kuat" bisa ditambah "beli murah" (BOT_BELI_MURAH) dan
"jual cepat" (BOT_JUAL_UNTUNG). Lihat routine.py.
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, replace

TRUE_WORDS = ("1", "ya", "yes", "true", "on", "nyata")
STRONG, BLEND = "kuat", "celah"            # aturan beli Mode Rutin (BOT_RUTIN_ATURAN)
STRONG_PROB = 0.85                         # peluang model minimal aturan "kuat" bila BOT_RUTIN_PELUANG=0
STRONG_READ = 0.80                         # aturan "kuat": harga app dibaca sejak peluang ini (untuk adu aturan)
CHEAP = "murah50"                          # nama pendek "beli murah" di catatan (harga paling mahal 50¢)
SELL_TOP = 0.99                            # jual cepat: harga jual tertinggi yang bisa diharapkan


@dataclass
class EdgeSettings:
    enabled: bool = True
    live: bool = False                 # uang asli hanya bila BOT_EDGE_NYATA=ya
    start_left: float = 180.0          # mulai pindai saat sisa waktu <= ini (detik), market 5 menit
    # Market lebih panjang punya jendela lebih panjang (uji stres x1.5 makin ketat saat sisa waktu
    # panjang, jadi hanya selisih yang kuat yang lolos). Tanpa ini 15m/1h hanya dipindai bersamaan
    # dengan akhir ronde 5m dan kalah oleh batas taruhan per waktu selesai.
    start_left_15m: float = 300.0
    start_left_1h: float = 600.0
    end_left: float = 10.0             # berhenti saat sisa waktu < ini
    min_prob: float = 0.80
    min_edge: float = 0.03
    max_edge: float = 0.25
    stress: float = 1.5
    stress_buffer: float = 0.005
    kelly_fraction: float = 0.25
    max_adverse_z: float = 2.0
    cooldown_after_loss: float = 1800.0
    scan_every: float = 1.0
    # Aset yang boleh memakai uang asli (selain itu simulasi). Bawaan hanya BTC.
    live_assets: tuple[str, ...] = ("BTC",)
    # Maksimal taruhan uang asli per waktu selesai, gabungan semua market (5m/15m/1h yang berakhir
    # bersamaan, BTC/ETH/BNB: semuanya bergerak searah).
    max_bets_per_round: int = 1
    # Order uang asli yang FAILED (tidak terisi) boleh dicoba ulang sekian kali di ronde yang sama,
    # hanya bila peluang masih lolos semua syarat saat dipindai ulang.
    order_retries: int = 3
    # Order bertahap (uang asli): taruhan normal di atas ini dipecah menjadi beberapa order sebesar
    # ini, dikirim berurutan (order berikutnya setelah yang sebelumnya TERISI dan peluang masih ada).
    # Data order: <= $10 jauh lebih jarang FAILED daripada $10-20. 0 = mati (satu order penuh).
    order_chunk: float = 8.0
    # Tembakan kecil (taruhan minimal) saat arah hampir pasti tapi selisih kecil.
    small_enabled: bool = True
    small_min_prob: float = 0.90
    small_min_edge: float = 0.01
    small_max_per_end: int = 4         # maks tembakan kecil uang asli per waktu selesai, semua market
    # Taruhan $2 bebas (uang asli): taruhan sebesar taruhan minimal tidak memakai jatah batas per waktu
    # selesai (max_bets_per_round, small_max_per_end, satu aset satu market) dan tidak terhalang posisi
    # yang masih terbuka. Bila taruhan besar terhalang batas, bot tetap membeli taruhan minimal di
    # market itu. Tetap berhenti saat rugi hari ini mencapai batas rugi harian. min_open_max = maks
    # taruhan minimal yang terbuka bersamaan (0 = tanpa batas).
    min_free: bool = True
    min_open_max: int = 0
    # Uang asli hanya taruhan besar (BOT_HANYA_BESAR, bawaan ya lewat env): data uang asli menunjukkan
    # taruhan besar untung (menang 88%, ROI +17%) sedangkan taruhan $2 rugi (menang 66%, ROI -10%).
    # Market yang dibatasi rekor/rapor/masa uji dan tembakan kecil TIDAK memakai uang asli: peluangnya
    # dicatat sebagai "taruhan uji" di simulasi, dan rekor market itu bisa pulih dari hasil uji.
    big_only: bool = False
    # Mode pasti (BOT_PASTI=ya): uang asli DAN simulasi hanya membeli saat arah hampir pasti, dengan
    # taruhan tetap (certain_stake; 0 = taruhan maks di pengaturan akun, mis. $20) dan untung minimal
    # kecil (certain_min_profit, mis. $0,20). Tidak ada taruhan $2, Kelly, tembakan kecil, order
    # bertahap, balik arah, maupun batas rekor/rapor/masa uji. Syarat beli: peluang uji stres
    # >= certain_prob, peluang model - harga >= certain_edge, uji stres >= harga + stress_buffer,
    # momentum aman. Taruhan tidak pernah dikecilkan: kurang saldo/likuiditas/batas rugi -> dilewati.
    certain_mode: bool = False
    certain_stake: float = 0.0
    certain_min_profit: float = 0.18   # $20 di 99¢ untung ±$0,19 setelah biaya
    certain_prob: float = 0.99         # backtest 14 hari BTC/ETH 5m: menang 99,88% (97%: 99,55%)
    certain_edge: float = 0.0          # 0: harga 99¢ boleh bila uji stres >= 99,5% (harga <= stres - 0,5 poin)
    # Balik arah (lindung nilai): market ini punya taruhan terbuka di satu sisi, lalu harga berbalik dan
    # model kini yakin sisi LAWAN menang (syarat normal: peluang >= 80%, selisih >= 3 poin, PLUS uji stres
    # >= hedge_min_stress) -> beli sisi lawan, paling besar hedge_max_ratio x taruhan yang terbuka.
    # Hanya bila harga sisi lawan di app masih murah menurut model; sekali per market per ronde.
    hedge_enabled: bool = True
    hedge_min_stress: float = 0.90
    hedge_max_ratio: float = 1.0
    # Jaga data resmi macet (kripto): target resmi (Chainlink, dari API) berbeda > 0,05% dari harga Binance
    # saat ronde mulai (BTC ±$23) -> data harga resmi kemungkinan macet/janggal. Ronde itu tidak ditembak:
    # bila harga akhir resmi juga macet, market diselesaikan 50-50 ("Seri") walau harga pasar bergerak.
    official_guard: bool = True
    # Batas "hanya saat pasti": di atas taruhan minimal baru boleh bila peluang uji stres >= sure_start,
    # naik bertahap sampai taruhan maksimal di >= sure_full. Selalu dipakai untuk tembakan kecil;
    # untuk taruhan normal hanya bila sure_only (BOT_HANYA_PASTI=ya). Bawaan "Seimbang": taruhan
    # normal memakai 1/4 Kelly sampai taruhan maksimal.
    sure_only: bool = False
    sure_start: float = 0.90
    sure_full: float = 0.97
    # Rekor per aset (uang asli): lebih dari record_max_losses kalah di record_window ronde terakhir
    # aset itu -> hanya taruhan minimal sampai rekornya membaik.
    record_window: int = 10
    record_max_losses: int = 1
    # Rapor market (uang asli): market (aset + durasi) yang RUGI di market_window ronde terakhirnya,
    # atau aset yang belum punya proof_bets taruhan uang asli selesai (masa uji), hanya boleh taruhan
    # minimal. Modal besar hanya dipakai di market yang terbukti untung. 0 = mati.
    market_window: int = 10
    proof_bets: int = 5
    # Setelah target untung harian (dashboard) tercapai: berhenti beli uang asli sampai besok, atau
    # tetap jalan bila BOT_TARGET_LANJUT=ya (target hanya ditampilkan).
    target_continue: bool = False
    # Mode Rutin (BOT_RUTIN=ya): market kripto 5m/15m/1h membeli taruhan TETAP (routine_stake). Uang asli hanya
    # untuk mode ini; saham & komoditas tetap Edge scan di simulasi. Tanpa Kelly, jeda setelah kalah,
    # rekor/rapor/masa uji. Hasil uji aturannya: README, "Mode Rutin". Aturan belinya (routine_rule):
    #   "kuat"  = ``assess_strong``: di ``strong_start`` detik terakhir, arah sudah kuat (peluang model >=
    #             ``strong_prob``), harga app >= min_edge di bawahnya, dan tetap layak bila pasar ``stress`` kali
    #             lebih liar.
    #   "celah" = harga app + biaya >= routine_gap di bawah peluang GABUNGAN (model dan harga app bersama-sama, lihat
    #             routine.py). Dengan routine_sure > 0 hanya saat peluang gabungannya minimal segitu.
    routine_mode: bool = False
    routine_rule: str = STRONG
    routine_stake: float = 5.0
    routine_start: float = 285.0           # mulai membeli saat sisa <= ini; for_duration memilih per durasi
    routine_start_15m: float = 285.0       # bila 600, separuh pembeliannya jauh dari akhir ronde
    routine_start_1h: float = 600.0        # sepi: di 5 menit terakhir saja hanya ±1 pembelian per hari
    routine_end: float = 30.0              # berhenti membeli saat sisa < ini
    routine_prob: float = 0.55             # peluang model minimal: di bawah ini harga app tidak dibaca
    # Peluang minimal, BOT_RUTIN_PELUANG dalam persen: peluang model (aturan kuat; 0 = STRONG_PROB) atau peluang
    # gabungan (aturan celah; 0 = bebas).
    routine_sure: float = 0.0
    routine_gap: float = 0.05              # peluang gabungan - (harga + biaya), BOT_RUTIN_SELISIH dalam poin
    routine_slip: float = 0.02             # order boleh terisi paling jauh segini di atas harga yang dilihat
    routine_give: float = 0.015            # dan paling banyak segini dari routine_gap boleh habis karenanya
    routine_spread: float = 0.10           # jarak jual-beli di app lebih lebar dari ini: harga app belum jelas
    routine_drop: float = 0.03             # peluang turun lebih dari ini sebelum order dikirim -> batal
    # Untung bila menang (BOT_RUTIN_UNTUNG=20-150 persen = harga 40-83 sen). Harga di bawah 53 sen kebanyakan muncul
    # sesaat setelah arah berbalik di Binance, saat harga app belum menyusul.
    routine_gain_min: float = 0.20
    routine_gain_max: float = 1.50
    # Seri (harga akhir = target) dibayar 50¢ untuk kedua sisi. Harga BNB melangkah $0,10, jadi ±7% ronde 5 menitnya
    # seri. Dilewati bila perkiraan ruginya karena seri (lihat ``tie_loss``) minimal segini dari taruhan.
    # BOT_RUTIN_SERI dalam persen, 0 = tidak disaring. Hanya market 5 menit (lihat for_duration).
    routine_tie: float = 0.015
    routine_digest: bool = False           # Telegram: ringkasan tiap jam, bukan pesan tiap pembelian & hasil
    # Jual cepat (BOT_JUAL_UNTUNG dalam persen, 0 = tunggu ronde selesai): taruhan Mode Rutin dijual begitu hasil
    # bersihnya (setelah biaya jual) minimal segini di atas yang dibayar. Tidak pernah dijual rugi: di uji 3-25 Des
    # menjual rugi lebih awal, dengan syarat apa pun, hasilnya lebih buruk daripada menunggu ronde selesai.
    routine_sell: float = 0.0
    routine_again: int = 2                 # paling banyak pembelian per koin per waktu selesai (lagi = setelah terjual)
    sell_slip: float = 0.02                # order jual boleh terisi paling jauh segini di bawah harga yang dilihat
    sell_end: float = 4.0                  # order jual tidak dikirim lagi bila sisa < ini (detik)
    # Beli murah (BOT_BELI_MURAH=ya, hanya bersama aturan "kuat"): harga app 10-50 sen, padahal menurut model sisi itu
    # sedang unggul dan peluangnya minimal cheap_edge di atas harga (biasanya sesaat setelah arah berbalik di Binance).
    # Tidak dibeli di detik-detik terakhir: harganya butuh waktu untuk naik.
    routine_cheap: bool = False
    cheap_low: float = 0.10
    cheap_high: float = 0.50
    cheap_edge: float = 0.10
    cheap_edge_max: float = 0.30           # lebih jauh dari ini: kemungkinan data tertinggal
    cheap_end: float = 30.0

    @classmethod
    def from_env(cls) -> "EdgeSettings":
        def num(name: str, default: float) -> float:
            try:
                return float(os.environ.get(name, "") or default)
            except ValueError:
                return default

        strategy = (os.environ.get("BOT_STRATEGY", "edge") or "edge").strip().lower()
        d = cls()
        return cls(
            enabled=strategy == "edge",
            live=(os.environ.get("BOT_EDGE_NYATA", "") or "").strip().lower() in TRUE_WORDS,
            start_left=num("BOT_EDGE_START", d.start_left),
            start_left_15m=num("BOT_EDGE_START_15M", d.start_left_15m),
            start_left_1h=num("BOT_EDGE_START_1H", d.start_left_1h),
            end_left=num("BOT_EDGE_END", d.end_left),
            min_prob=num("BOT_EDGE_MIN_PROB", d.min_prob),
            min_edge=num("BOT_EDGE_MIN_EDGE", d.min_edge),
            max_edge=num("BOT_EDGE_MAX_EDGE", d.max_edge),
            stress=num("BOT_EDGE_STRESS", d.stress),
            kelly_fraction=num("BOT_EDGE_KELLY", d.kelly_fraction),
            max_adverse_z=num("BOT_EDGE_MAX_ADVERSE_Z", d.max_adverse_z),
            cooldown_after_loss=num("BOT_EDGE_COOLDOWN", d.cooldown_after_loss),
            live_assets=tuple(a.strip().upper() for a in
                              (os.environ.get("BOT_EDGE_NYATA_ASET", "") or "BTC").replace(" ", ",").split(",")
                              if a.strip()),
            max_bets_per_round=max(1, int(num("BOT_MAX_TARUHAN_PER_RONDE", d.max_bets_per_round))),
            order_retries=max(0, int(num("BOT_ORDER_ULANG", d.order_retries))),
            order_chunk=max(0.0, num("BOT_ORDER_PECAH", d.order_chunk)),
            small_enabled=(os.environ.get("BOT_EDGE_KECIL", "ya") or "ya").strip().lower() in TRUE_WORDS,
            small_min_prob=num("BOT_EDGE_KECIL_MIN_PROB", d.small_min_prob),
            small_min_edge=num("BOT_EDGE_KECIL_MIN_EDGE", d.small_min_edge),
            small_max_per_end=max(0, int(num("BOT_MAX_KECIL_PER_WAKTU", d.small_max_per_end))),
            min_free=(os.environ.get("BOT_MIN_BEBAS", "ya") or "ya").strip().lower() in TRUE_WORDS,
            min_open_max=max(0, int(num("BOT_MAKS_MIN_TERBUKA", d.min_open_max))),
            big_only=(os.environ.get("BOT_HANYA_BESAR", "ya") or "ya").strip().lower() in TRUE_WORDS,
            certain_mode=(os.environ.get("BOT_PASTI", "") or "").strip().lower() in TRUE_WORDS,
            certain_stake=max(0.0, num("BOT_PASTI_TARUHAN", d.certain_stake)),
            certain_min_profit=max(0.0, num("BOT_PASTI_UNTUNG_MIN", d.certain_min_profit)),
            certain_prob=min(0.999, max(0.5, num("BOT_PASTI_PELUANG", d.certain_prob))),
            certain_edge=max(0.0, num("BOT_PASTI_SELISIH", d.certain_edge)),
            hedge_enabled=(os.environ.get("BOT_BALIK_ARAH", "ya") or "ya").strip().lower() in TRUE_WORDS,
            hedge_min_stress=num("BOT_BALIK_MIN_PASTI", d.hedge_min_stress),
            hedge_max_ratio=max(0.0, num("BOT_BALIK_MAKS_RASIO", d.hedge_max_ratio)),
            official_guard=(os.environ.get("BOT_JAGA_TARGET", "ya") or "ya").strip().lower() in TRUE_WORDS,
            sure_only=(os.environ.get("BOT_HANYA_PASTI", "") or "").strip().lower() in TRUE_WORDS,
            sure_start=num("BOT_PASTI_MULAI", d.sure_start),
            sure_full=num("BOT_PASTI_PENUH", d.sure_full),
            record_window=max(0, int(num("BOT_REKOR_TARUHAN", d.record_window))),
            record_max_losses=max(0, int(num("BOT_REKOR_MAKS_KALAH", d.record_max_losses))),
            market_window=max(0, int(num("BOT_REKOR_MARKET", d.market_window))),
            proof_bets=max(0, int(num("BOT_BUKTI_TARUHAN", d.proof_bets))),
            target_continue=(os.environ.get("BOT_TARGET_LANJUT", "") or "").strip().lower() in TRUE_WORDS,
            routine_mode=(os.environ.get("BOT_RUTIN", "") or "").strip().lower() in TRUE_WORDS,
            routine_rule=BLEND if (os.environ.get("BOT_RUTIN_ATURAN", "") or "").strip().lower() == BLEND else STRONG,
            routine_stake=max(1.0, num("BOT_RUTIN_TARUHAN", d.routine_stake)),
            routine_sure=min(0.99, max(0.0, _fraction(num("BOT_RUTIN_PELUANG", d.routine_sure)))),
            routine_gap=min(0.2, max(0.01, num("BOT_RUTIN_SELISIH", d.routine_gap * 100) / 100)),
            routine_tie=min(0.5, max(0.0, num("BOT_RUTIN_SERI", d.routine_tie * 100) / 100)),
            routine_digest=(os.environ.get("BOT_RUTIN_TELEGRAM", "") or "semua").strip().lower() == "ringkas",
            routine_sell=min(2.0, max(0.0, num("BOT_JUAL_UNTUNG", d.routine_sell * 100) / 100)),
            routine_cheap=(os.environ.get("BOT_BELI_MURAH", "") or "").strip().lower() in TRUE_WORDS,
            **dict(zip(("routine_gain_min", "routine_gain_max"), _gain_range(os.environ.get("BOT_RUTIN_UNTUNG")))),
        )

    def for_duration(self, round_seconds: int) -> "EdgeSettings":
        """Pengaturan untuk market berdurasi ``round_seconds`` (jendela pindai menyesuaikan)."""
        start, routine = {900: (self.start_left_15m, self.routine_start_15m),
                          3600: (self.start_left_1h, self.routine_start_1h)}.get(
            int(round_seconds), (self.start_left, self.routine_start))
        if self.strong:                    # jendela yang diuji, sama untuk semua durasi
            routine = self.start_left
        most = float(round_seconds) - 1.0
        return replace(self, start_left=min(float(start), most), routine_start=min(float(routine), most),
                       routine_tie=self.routine_tie if int(round_seconds) == 300 else 0.0)

    @property
    def strong(self) -> bool:
        """Mode Rutin memakai aturan "kuat"."""
        return self.routine_rule == STRONG

    @property
    def cheap(self) -> bool:
        """"Beli murah" dipakai di samping aturan "kuat"."""
        return self.strong and self.routine_cheap

    @property
    def strong_prob(self) -> float:
        """Peluang model minimal aturan "kuat"."""
        return self.routine_sure or STRONG_PROB

    @property
    def strong_start(self) -> float:
        """Aturan "kuat" membeli sejak sisa waktu ini (detik)."""
        return min(self.start_left, self.routine_start)

    @property
    def gain_text(self) -> str:
        """Untung per pembelian aturan "celah" bila menang, mis. "20–150%"."""
        return f"{self.routine_gain_min * 100:.0f}–{self.routine_gain_max * 100:.0f}%"

    @property
    def rule_text(self) -> str:
        """Syarat beli Mode Rutin dalam satu kalimat, lanjutan dari "beli $5 ..."."""
        if self.strong:
            cheap = (f"; atau saat murah ({self.cheap_low * 100:.0f}–{self.cheap_high * 100:.0f}¢) padahal modelnya "
                     f"sudah unggul: harga app ≥ {self.cheap_edge * 100:g} poin di bawah peluang model"
                     if self.cheap else "")
            return (f"di {self.strong_start / 60:g} menit terakhir bila arahnya sudah kuat: peluang model ≥ "
                    f"{self.strong_prob * 100:g}%, harga app ≥ {self.min_edge * 100:g} poin di bawahnya, dan tetap "
                    f"layak bila pasar {self.stress:g}x lebih liar{cheap}{self.sell_text}")
        gap = f"{self.routine_gap * 100:g} poin"
        tie = " · 5m: yang rawan seri dilewati" if self.routine_tie > 0 else ""
        if self.routine_sure > 0:
            return (f"hanya bila peluangnya ≥ {self.routine_sure * 100:g}% (model + harga app) dan harga app ≥ {gap} "
                    f"di bawahnya · untung {self.gain_text} bila menang{tie}{self.sell_text}")
        return (f"begitu harga app ≥ {gap} di bawah peluang gabungan (model + harga app) · untung {self.gain_text} "
                f"bila menang{tie}{self.sell_text}")

    @property
    def sell_text(self) -> str:
        """Jual cepat, lanjutan dari ``rule_text`` ("" = menunggu ronde selesai)."""
        return (f". Dijual begitu untung ≥ {self.routine_sell * 100:g}% bersih, tanpa menunggu ronde selesai"
                if self.routine_sell > 0 else "")

    def wants_real(self, asset: str, market: str, group: str) -> bool:
        """BOT_EDGE_NYATA_ASET menyebut market ini: nama aset, market (mis. BTC-5m), grup, atau SEMUA."""
        return any(name.upper() in self.live_assets for name in (asset, market, group, "SEMUA"))

    def to_dict(self) -> dict:
        data = asdict(self)
        data["live_assets"] = list(self.live_assets)
        data["gain_text"], data["rule_text"] = self.gain_text, self.rule_text
        return data


def _fraction(value: float) -> float:
    """90 atau 0.9 -> 0.9."""
    return value / 100 if value > 1.0 else value


def _gain_range(text: str | None) -> tuple[float, float]:
    """'20-150' -> (0.20, 1.50). Dibatasi 5-200% (harga 33-95¢); teks yang tidak terbaca = bawaan."""
    try:
        low, high = sorted(min(max(float(p.strip().rstrip("%")) / 100, 0.05), 2.0)
                           for p in (text or "").replace("–", "-").split("-"))
        if high - low >= 0.05:
            return low, high
    except ValueError:
        pass
    return EdgeSettings.routine_gain_min, EdgeSettings.routine_gain_max


@dataclass
class EdgeView:
    """Keadaan pasar yang dihitung engine setiap langkah (untuk dibaca thread auto-tembak)."""
    round_start: int
    round_end: int
    left: float
    side: str
    p_side: float
    p_stress: float
    momentum_z: float
    price: float
    strike: float
    official_strike: bool
    live_price: bool
    p_wild: float | None = None     # uji stres tanpa cadangan selisih harga resmi (None = sama dengan p_stress)
    p_raw: float | None = None      # peluang model asli bila p_side sudah dikoreksi hasil belajar
    p_tie: float = 0.0              # peluang seri: harga akhir di langkah harga yang sama dengan target


@dataclass
class Assessment:
    ok: bool
    reason: str
    edge: float | None = None
    limit_price: float | None = None


def assess(view: EdgeView, ask: float | None, s: EdgeSettings) -> Assessment:
    """Apakah layak membeli sisi ``view.side`` di harga jual ``ask`` (0..1)?"""
    if view.left > s.start_left or view.left < s.end_left:
        return Assessment(False, f"di luar jendela pindai ({s.end_left:.0f}-{s.start_left:.0f} dtk)")
    if not view.official_strike:
        return Assessment(False, "menunggu target resmi dari API")
    if not view.live_price:
        return Assessment(False, "harga live WebSocket tidak tersedia")
    if view.p_side < s.min_prob:
        return Assessment(False, f"peluang model {view.p_side:.1%} < {s.min_prob:.0%}")
    if ask is None:
        return Assessment(False, f"tidak ada penjual {view.side}")
    edge = view.p_side - ask
    if edge > s.max_edge:
        return Assessment(False, f"selisih {edge * 100:+.1f} poin tidak wajar (> {s.max_edge * 100:.0f}); "
                                 "kemungkinan data tertinggal", edge)
    if edge < s.min_edge:
        return Assessment(False, f"selisih {edge * 100:+.1f} poin < {s.min_edge * 100:.0f} poin", edge)
    if view.p_stress < ask + s.stress_buffer:
        return Assessment(False, f"gagal uji stres: peluang saat pasar {s.stress:g}x lebih liar "
                                 f"{view.p_stress:.1%} < harga {ask:.0%}", edge)
    if view.momentum_z < -s.max_adverse_z:
        return Assessment(False, f"harga sedang bergerak cepat ke arah target (z {view.momentum_z:.1f}); tunggu",
                          edge)
    limit = min(view.p_side - s.min_edge, view.p_stress - s.stress_buffer)
    return Assessment(True, f"selisih {edge * 100:+.1f} poin", edge, limit)


def precheck(view: EdgeView, s: EdgeSettings) -> str | None:
    """Alasan tidak perlu membaca order book sama sekali (hemat panggilan API); None = lanjut."""
    if view.left > s.start_left or view.left < s.end_left:
        return f"di luar jendela pindai ({s.end_left:.0f}-{s.start_left:.0f} dtk)"
    if not view.official_strike:
        return "menunggu target resmi dari API"
    if not view.live_price:
        return "harga live WebSocket tidak tersedia"
    if s.certain_mode:
        floor = s.certain_prob
    else:
        floor = min(s.min_prob, s.small_min_prob) if s.small_enabled else s.min_prob
    if view.p_side < floor:
        return f"peluang model {view.p_side:.1%} < {floor:.0%}"
    return None


def assess_small(view: EdgeView, ask: float | None, s: EdgeSettings) -> Assessment:
    """Tembakan kecil: syarat sama dengan ``assess`` tetapi peluang >= 90% dan selisih >= 1 poin."""
    if not s.small_enabled:
        return Assessment(False, "tembakan kecil dimatikan")
    return assess(view, ask, replace(s, min_prob=s.small_min_prob, min_edge=s.small_min_edge))


def assess_certain(view: EdgeView, ask: float | None, s: EdgeSettings) -> Assessment:
    """Mode pasti: beli hanya saat arah hampir pasti. Syarat ``assess`` dengan peluang model >=
    ``certain_prob`` dan selisih >= ``certain_edge``, ditambah peluang uji stres >= ``certain_prob``."""
    base = assess(view, ask, replace(s, min_prob=max(s.min_prob, s.certain_prob), min_edge=s.certain_edge))
    if not base.ok:
        return base
    if view.p_stress < s.certain_prob:
        return Assessment(False, f"belum pasti: peluang uji stres {view.p_stress:.1%} < {s.certain_prob:.0%}",
                          base.edge)
    return Assessment(True, f"arah pasti (uji stres {view.p_stress:.1%}), selisih {base.edge * 100:+.1f} poin",
                      base.edge, base.limit_price)


def with_fee(price: float, fee_bps: float | None = None) -> float:
    """Harga efektif per lembar termasuk biaya: 2 x tarif x harga x (1 - harga), cocok dengan quote asli.
    ``fee_bps`` None = API tidak menyebut tarifnya: pakai tarif market ini selama ini (2%)."""
    rate = 200.0 if fee_bps is None else max(fee_bps, 0.0)
    return min(price + 2 * rate / 10_000 * price * (1 - price), 0.999)


def sell_net(price: float, fee_bps: float | None = None) -> float:
    """Yang diterima per lembar bila dijual di ``price``: biayanya tarif x min(harga, 1 - harga), cocok dengan
    penjualan asli di app (56¢, tarif 2%: diterima 55,1¢)."""
    rate = 200.0 if fee_bps is None else max(fee_bps, 0.0)
    return price - rate / 10_000 * min(price, 1 - price)


def app_price(ask: float | None, bid: float | None, s: EdgeSettings) -> float | None:
    """Harga app = tengah antara penjual termurah dan pembeli tertinggi. None bila belum jelas: salah satunya
    tidak ada, atau jaraknya lebih dari ``routine_spread``."""
    if ask is None or bid is None or not 0.0 < bid <= ask < 1.0 or ask - bid > s.routine_spread + 1e-9:
        return None
    return (ask + bid) / 2


def precheck_routine(view: EdgeView, s: EdgeSettings) -> str | None:
    """Mode Rutin: alasan tidak perlu membaca order book (None = lanjut)."""
    if not view.official_strike:
        return "menunggu target resmi dari API"
    if not view.live_price:
        return "harga live WebSocket tidak tersedia"
    if s.cheap:                       # beli murah: peluangnya boleh masih dekat 50%
        return None
    if s.strong and view.p_side < min(s.strong_prob, STRONG_READ):
        return f"arah belum kuat: peluang model {view.p_side:.1%} < {s.strong_prob:.0%}"
    if view.p_side < s.routine_prob:
        return f"arah belum jelas: peluang model {view.p_side:.0%} < {s.routine_prob:.0%}"
    return None


def tie_loss(p_tie: float, cost: float) -> float:
    """Perkiraan bagian taruhan yang hilang karena seri: peluang seri x yang hilang bila seri (lembar seharga ``cost``
    dibayar 50¢). Di harga 50¢ ke bawah seri tidak merugikan."""
    return p_tie * max(cost - 0.5, 0.0) / cost


def assess_strong(view: EdgeView, ask: float | None, s: EdgeSettings, fee_bps: float | None = None) -> Assessment:
    """Mode Rutin, aturan "kuat": syarat ``assess`` dengan peluang model >= ``strong_prob`` dan jendela
    ``strong_start``. Uji stresnya tanpa cadangan selisih harga resmi (``p_wild``): harga resmi hampir selalu sama
    persis dengan harga Binance, dan di uji cadangan itu membuang separuh pembelian yang juga untung.
    ``limit_price`` = harga efektif (termasuk biaya) termahal: ``routine_slip`` di atas harga yang dilihat."""
    wild = view.p_stress if view.p_wild is None else view.p_wild
    base = assess(replace(view, p_stress=wild), ask, replace(s, min_prob=s.strong_prob, start_left=s.strong_start))
    if not base.ok or ask is None:
        return base
    cost = with_fee(ask, fee_bps)
    if s.routine_sell > 0 and cost * (1 + s.routine_sell) > sell_net(SELL_TOP, fee_bps):
        return Assessment(False, f"harga app {ask:.0%} terlalu mahal: tidak bisa lagi dijual untung "
                                 f"{s.routine_sell * 100:g}%", base.edge)
    why = f"harga app {ask:.0%}, peluang {view.p_side:.1%} (pasar {s.stress:g}x lebih liar: {wild:.1%})"
    return Assessment(True, why, base.edge, with_fee(ask + s.routine_slip, fee_bps))


def assess_cheap(view: EdgeView, ask: float | None, s: EdgeSettings, fee_bps: float | None = None) -> Assessment:
    """Mode Rutin, "beli murah": sisi yang menurut model sedang unggul, tetapi harganya di app masih ``cheap_low`` -
    ``cheap_high`` dan minimal ``cheap_edge`` di bawah peluangnya. Tanpa uji stres: peluangnya memang masih dekat 50%,
    dan yang dicari kenaikan harganya, bukan kepastian menang."""
    base = assess(replace(view, p_stress=1.0), ask,
                  replace(s, min_prob=0.5, min_edge=s.cheap_edge, max_edge=s.cheap_edge_max,
                          start_left=s.strong_start, end_left=s.cheap_end))
    if not base.ok or ask is None:
        return base
    if not s.cheap_low - 1e-9 <= ask <= s.cheap_high + 1e-9:
        return Assessment(False, f"harga app {ask:.0%} bukan harga murah "
                                 f"({s.cheap_low * 100:.0f}–{s.cheap_high * 100:.0f}¢)", base.edge)
    return Assessment(True, f"murah: harga app {ask:.0%}, peluang {view.p_side:.1%}", base.edge,
                      with_fee(ask + s.routine_slip, fee_bps))


def assess_entries(view: EdgeView, ask: float | None, q: float | None, s: EdgeSettings,
                   fee_bps: float | None = None, proven: float | None = None) -> tuple[bool, Assessment]:
    """Semua cara beli Mode Rutin yang dipakai: aturan utamanya dulu, lalu "beli murah".
    -> (dibeli sebagai "beli murah", penilaiannya)."""
    main = assess_routine(view, ask, q, s, fee_bps, proven)
    if main.ok or not s.cheap or view.p_side >= s.strong_prob:
        return False, main
    return True, assess_cheap(view, ask, s, fee_bps)


def assess_routine(view: EdgeView, ask: float | None, q: float | None, s: EdgeSettings,
                   fee_bps: float | None = None, proven: float | None = None) -> Assessment:
    """Mode Rutin. Aturan "kuat": lihat ``assess_strong``. Aturan "celah": beli bila peluang gabungan ``q`` >=
    ``routine_sure``, harga + biaya >= ``routine_gap`` di bawahnya, untungnya bila menang di dalam batas, dan tidak
    rawan seri (market 5 menit). ``proven``: ``q`` setelah dikoreksi hasil pembelian sendiri (routine.py); pembelian
    yang menurut itu tidak menguntungkan ditahan.
    ``limit_price`` = harga efektif (termasuk biaya & slippage) termahal yang masih layak."""
    if s.strong:
        return assess_strong(view, ask, s, fee_bps)
    early = precheck_routine(view, s)
    if early:
        return Assessment(False, early)
    if view.left > s.routine_start or view.left < s.routine_end:
        return Assessment(False, f"di luar jendela beli ({s.routine_end:.0f}-{s.routine_start:.0f} dtk)")
    if ask is None:
        return Assessment(False, f"tidak ada penjual {view.side}")
    if q is None:
        return Assessment(False, "harga app belum jelas (jarak penjual dan pembeli terlalu lebar)")
    cost = with_fee(ask, fee_bps)
    edge, gain = q - cost, 1 / cost - 1
    price = f"harga app {ask:.0%} (+biaya {cost:.1%})"
    if view.p_side - cost > s.max_edge:
        return Assessment(False, f"{price} {(view.p_side - cost) * 100:.0f} poin di bawah model: tidak wajar, "
                                 "kemungkinan data tertinggal", edge)
    if q < s.routine_sure - 1e-9:
        return Assessment(False, f"belum cukup pasti: peluang {q:.1%} < {s.routine_sure:.0%}", edge)
    if edge < s.routine_gap:
        return Assessment(False, f"{price} belum {s.routine_gap * 100:g} poin di bawah peluang {q:.1%}", edge)
    if gain < s.routine_gain_min - 1e-9:
        return Assessment(False, f"{price}: untungnya hanya {gain:.0%} bila menang (< {s.routine_gain_min:.0%})", edge)
    if gain > s.routine_gain_max + 1e-9:
        return Assessment(False, f"{price}: terlalu murah, untung {gain:.0%} (> {s.routine_gain_max:.0%})", edge)
    if s.routine_tie > 0 and tie_loss(view.p_tie, cost) >= s.routine_tie:
        return Assessment(False, f"{price}: rawan seri (peluang seri {view.p_tie:.0%}), dilewati", edge)
    if proven is not None and proven < cost:
        return Assessment(False, f"ditahan: dari hasil pembelian sendiri peluangnya {proven:.1%}, di bawah harga "
                                 f"{cost:.1%}", edge)
    limit = min(q - s.routine_gap + s.routine_give, cost + s.routine_slip, 1 / (1 + s.routine_gain_min))
    return Assessment(True, f"{price}, peluang {q:.1%}, untung {gain:.0%} bila menang", edge, limit)


def kelly_fraction_binary(p: float, price: float) -> float:
    """Porsi modal optimal (Kelly penuh) untuk membeli lembar seharga ``price`` yang bernilai 1 bila menang."""
    if not 0 < price < 1:
        return 0.0
    return max(0.0, (p - price) / (1.0 - price))


def sure_cap(p_stress: float | None, stake_min: float, stake_max: float, s: EdgeSettings) -> float:
    """Taruhan maksimal menurut seberapa PASTI arahnya (peluang uji stres, volatilitas x1,5).

    Di bawah ``sure_start`` (90%): hanya taruhan minimal. Naik lurus sampai taruhan maksimal di
    ``sure_full`` (97%). Contoh $2–$20: uji stres 88% -> $2, 93% -> ±$9,7, 97% -> $20."""
    if p_stress is None or stake_max <= stake_min:
        return stake_min if p_stress is None else stake_max
    if s.sure_full <= s.sure_start:
        frac = 1.0 if p_stress >= s.sure_start else 0.0
    else:
        frac = min(max((p_stress - s.sure_start) / (s.sure_full - s.sure_start), 0.0), 1.0)
    return math.floor((stake_min + (stake_max - stake_min) * frac) * 100) / 100


def kelly_stake(p: float, price: float, bankroll: float, s: EdgeSettings, stake_min: float,
                stake_max: float, loss_room: float | None, liquidity: float | None = None) -> tuple[float, str]:
    """Ukuran taruhan: 1/4 Kelly, dibatasi min/maks, sisa batas rugi harian, saldo dan likuiditas."""
    raw = bankroll * kelly_fraction_binary(p, price) * s.kelly_fraction
    if raw < stake_min * 0.5:
        return 0.0, (f"keunggulan terlalu kecil: Kelly menyarankan ${raw:,.2f} "
                     f"(< setengah taruhan minimal ${stake_min:,.0f})")
    stake = min(max(raw, stake_min), stake_max, max(bankroll, 0.0))
    if loss_room is not None:
        stake = min(stake, max(loss_room, 0.0))
    if liquidity is not None:
        stake = min(stake, liquidity * 0.9)
    stake = math.floor(stake * 100) / 100
    if stake < 1.0:
        return 0.0, "batas rugi harian/saldo/likuiditas tidak cukup untuk taruhan"
    if stake < stake_min:
        # Taruhan minimal dipegang ketat: lebih baik lewati daripada membeli di bawah minimal.
        return 0.0, (f"hanya ${stake:,.2f} yang bisa dibeli (saldo/batas rugi harian/likuiditas), "
                     f"di bawah taruhan minimal ${stake_min:,.2f}")
    return stake, f"1/4 Kelly ${raw:,.2f} -> taruhan ${stake:,.2f}"
