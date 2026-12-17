# SmartGoldEA: bot trading MT5 untuk Exness (XAUUSD)

Expert Advisor (EA) MetaTrader 5 untuk emas (XAUUSD) di timeframe M15.
Bot ini berbasis aturan, ditambah "otak AI" berupa model statistik kecil yang terus belajar
dan baru dipakai setelah terbukti. Ia **tidak** memakai AI ajaib dan **tidak menjamin profit**.
Kelebihannya ada pada disiplin: bot hanya entry kalau semua syarat terpenuhi, harga entry-nya
tidak buruk, dan risikonya selalu dihitung lebih dulu.

> ⚠️ **Baca dulu:** tidak ada bot yang selalu untung. Kebanyakan bot "pasti profit"
> yang dijual di internet memakai martingale/grid dan akhirnya menghabiskan akun.
> SmartGoldEA sengaja **tidak** memakai martingale, grid, atau averaging.
> Wajib backtest dan coba di akun **DEMO** dulu.

---

## Yang baru di EA 1.22: uji dulu di data histori, baru ubah pengaturan

Hasil 30 hari pertama EA 1.20/1.21 di akun demo: 28 trade, menang 53,6%, profit factor 0,90.
Artinya bot **belum punya keunggulan**: hasilnya mirip entry acak dikurangi spread. Penyebab utamanya:

- **SL terlalu dekat.** SL $3–5, padahal gerak normal satu candle M15 sekitar $6–7 (ATR).
  Posisi sering kena SL oleh gerakan biasa, bukan karena arahnya salah.
- **Spread mahal dibanding target.** Spread sekitar $0,20 adalah sekitar 6% dari 1R ($3,3).
  Tanpa keunggulan, rata-rata tiap trade rugi sekitar 0,06R, dan kira-kira itulah yang terjadi.
- **Untung kecil, rugi penuh.** Break-even di +0,6R membuat banyak posisi tutup di +0,2R
  ("Kunci profit"), sementara posisi yang kalah tetap rugi −1R.
- **Mesin Skor cenderung mengejar harga.** Skor SELL rata-rata −0,24R dari 15 trade, dan jam
  New York hanya menang 33%.

28 trade masih terlalu sedikit untuk memastikan pengaturan mana yang lebih baik. Mengubah setelan
berdasarkan hasil beberapa hari sama saja dengan menebak. Karena itu 1.22 **tidak mengubah cara
trading**, tetapi menambah alat ukurnya:

| Perubahan | Kenapa |
|---|---|
| **`sgea backtest`**: uji pengaturan sekarang dan 6 variasinya di 90 hari histori, langsung dari VPS, di latar belakang | Pengaturan dibandingkan dengan ratusan trade, bukan 28. Bot live tetap trading selama backtest berjalan |
| **EA menulis ringkasan backtest** (`Common\Files\sgea_bt_<preset>.json`, input baru `InpBtTag`) | Hasil dihitung per posisi (bukan per deal) dan dalam R: per mesin, per cara keluar, per arah, per paruh periode, dan per hari. Hanya berjalan di Strategy Tester |
| **`sgea backtest hasil`** menilai hasil dengan jujur | "UNTUNG TERBUKTI" hanya bila hasilnya jauh di atas nol secara statistik (t ≥ 2) **dan** untung di kedua paruh periode. Selain itu: "belum terbukti", "tidak ada keunggulan", atau "RUGI" |

Pengaturan bawaan baru akan diubah di versi berikutnya **hanya bila backtest membuktikannya**
(lihat [Backtest langsung dari VPS](#backtest-langsung-dari-vps-sgea-backtest)).
Tidak ada bot yang bisa menjamin untung setiap hari, termasuk bot ini: hari rugi tetap akan ada.
Yang bisa dikejar adalah keunggulan kecil yang terbukti, dengan rugi yang selalu dibatasi.

## Yang baru di EA 1.21

| Perubahan | Kenapa |
|---|---|
| **Entry per hari tanpa batas** (`InpDailyEntryLimit` = 0) | Atas permintaan: jumlah entry harian tidak dibatasi lagi. Entry tetap hanya terjadi saat sinyal lolos semua filter, jadi jumlahnya mengikuti pasar. Isi angka (mis. 10) bila ingin dibatasi lagi |
| **EA langsung mengirim status saat mulai** | Versi baru langsung terlihat di `sgea status` dan dashboard. `sgea update` kini menunggu sampai EA baru benar-benar berjalan dan menampilkan baris log bila tidak |
| **Uji histori mesin range lebih ringan** | Data 90 hari diambil sekali per jenis, bukan hampir 200 permintaan terpisah hari demi hari. EA tidak lagi tertahan di tick pertama saat histori MT5 belum lengkap; bila data belum siap, uji diulang semenit kemudian |

Batas lain tetap aktif: batas rugi harian 3%, kill-switch drawdown 20%, maksimal 1 posisi
terbuka bersamaan, dan jeda 2 jam setelah 3 rugi beruntun.

## Yang baru di EA 1.20: lebih pilih-pilih, untung dibiarkan berjalan

| Perubahan | Kenapa |
|---|---|
| **Jam entry London + New York** (14:00–24:00 WIB, `InpSession`) | Emas paling likuid dan arahnya paling jelas di jam ini. Sesi Asia yang sepi dan rawan breakout palsu dilewati. Posisi yang masih berjalan tetap dikelola di luar jam ini |
| **Semua mesin wajib searah tren H1** (`InpTrendRule`) | Sebelumnya hanya Pullback yang wajib. Kini Skor, Momentum, AI, dan Range juga tidak boleh melawan tren besar |
| **Keluar ala runner** (`InpExitMode`) | Rugi tetap maksimal 1R, tetapi untung tidak lagi dipotong di 1R: separuh lot diamankan di +1R, sisanya ikut tren dengan trailing |
| **Mesin baru: breakout range Asia** (`InpRangeMode`) | Buy Stop dan Sell Stop virtual di atas dan di bawah range sesi Asia. Diuji dulu pada 90 hari histori dan dicatat sebagai trade bayangan; baru entry sungguhan setelah terbukti |
| **Belajar lebih tegas** (`InpLearnBlock`) | Mesin yang terbukti rugi (≤ −0,20R setelah ≥ 20 trade) diblok. Sinyalnya tetap dicatat sebagai trade bayangan, dan mesin dibuka lagi bila hasil bayangannya membaik |
| **Entry tidak dipaksa** | Ambang skor tidak lagi diturunkan saat lama tanpa entry. Hari yang sepi berarti sedikit entry (batas 10 entry per hari di 1.20 dihapus di 1.21) |

Tetap tanpa grid, hedging, atau martingale. Uji dulu di akun **demo** atau **Standard Cent**
minimal 2–4 minggu. Entry akan jauh lebih jarang daripada 1.19: itu disengaja.

**Setelah `sgea update`:** input yang namanya baru otomatis memakai nilai default terbaru
(`InpSession`, `InpDailyEntryLimit`, `InpScoreIdleMinutes`, dan semua input baru). Setelan lama
`InpTrade24h`, `InpUseSession`, `InpMaxEntriesDay`, `InpMaxEntriesPerDay`, dan `InpIdleMinutes`
tidak dipakai lagi.

---

## 1. Cara kerja strategi (pullback + momentum)

```
H1  : harga di atas EMA200 yang sedang naik  -> hanya cari BUY
      harga di bawah EMA200 yang sedang turun -> hanya cari SELL
      selain itu (sideways)                   -> tidak trading

M15 : EMA21 > EMA50 (searah tren) dan ADX >= 20 (tren cukup kuat)
      harga turun mendekati EMA21 (pullback)
      candle ditutup memantul ke arah tren (bullish untuk BUY)
      RSI 50-70 untuk BUY / 30-50 untuk SELL (hindari jenuh beli/jual)

Entry : di awal candle berikutnya
SL    : 0.5 x ATR, dijepit ke rentang $3–$5 jarak harga. Jarak ini disebut 1R
Keluar (runner, EA 1.20, tanpa TP tetap):
        +0.6R -> SL pindah ke titik impas + sedikit untung
        +1R   -> separuh lot ditutup (bila lot 0.02), SL dikunci di +0.5R
        sisanya ikut trailing 1 x ATR (minimal 1R) selama harga terus searah
```

Contoh dengan ATR 7.5: 1R sekitar $3.75. Rugi per trade tetap paling besar 1R, tetapi
untungnya tidak lagi dipotong di 1R: di +1R separuh lot diamankan dan sisanya dibiarkan ikut
tren. Trade yang trennya berlanjut bisa memberi +2R sampai +3R, sehingga bot tidak perlu
menang lebih dari separuh trade untuk untung. Dengan lot 0.01, lot tidak bisa dibagi: di +1R
SL dikunci di +0.5R lalu seluruh lot ikut trailing. Riwayat trade menjumlah satu posisi yang
ditutup bertahap, misalnya "Sebagian + Kunci profit".

SL yang dekat membuat rugi per trade kecil, tetapi lebih sering tersentuh oleh goyangan harga
biasa. Itu sebabnya ada penjaga entry (lihat di bawah). Untuk gaya 1.19 (TP tetap 1R), set
`InpExitMode` = TP tetap. Untuk kembali ke SL 1 × ATR, set `InpSLEqualTP` = false. Untuk gaya
lama (target jauh), set juga `InpTakeProfitATR` = 3, `InpTPMinPrice` dan `InpTPMaxPrice` = 0,
`InpStopLossATR` = 1.5.

**Mode agresif: momentum scalping M5** (aktif secara default, `InpUseMomentum`)

```
Arah  : ikut EMA21 vs EMA50 di M15 (BUY kalau EMA21 di atas, SELL kalau di bawah),
        dan sejak EA 1.20 wajib searah tren H1
M5    : candle close menembus high/low 6 candle sebelumnya (breakout)
        badan candle >= 0.5 ATR M5, ditutup dekat ujungnya (bukan ekor panjang)
        candle tidak terlalu panjang (> 2.5 ATR M5 = spike berita, dilewati)
        tick volume >= 1.2 x rata-rata 20 candle (ada dorongan nyata)
        RSI M5 55-75 untuk BUY / 25-45 untuk SELL, harga tidak terlalu jauh dari EMA21
Keluar: sama seperti di atas; kalau dalam 60 menit SL belum di untung,
        posisi ditutup karena momentumnya dianggap habis
```

**Mode paling agresif: skor candle M5** (aktif secara default, `InpUseScore`)

Setiap candle M5 selesai, bot membaca 4 candle terakhir dan memberi skor -11 sampai +11.
Plus berarti mendukung BUY, minus mendukung SELL:

```
+/-2  EMA21 vs EMA50 di M15 (arah tren pendek)
+/-1  tren H1, harga di atas/bawah EMA21 M5, kemiringan EMA21 M5,
      higher high/lower low, candle kuat yang ditutup dekat ujungnya,
      pola pantulan (engulfing / pin bar), momentum 3 candle, RSI > 55 / < 45,
      lonjakan volume searah candle
```

Entry bila skor mencapai 6. Sejak EA 1.20 ambang ini tidak lagi diturunkan saat lama tanpa
entry (`InpScoreIdleMinutes` = 0): hari yang sepi memang sebaiknya sedikit entry. Bot tidak
masuk bila melawan arah EMA M15 atau tren H1, RSI sudah jenuh (> 78 / < 22), candle spike,
atau harga terlalu jauh dari EMA21.

Risiko per trade 0.5% (lot kecil), dengan batas rugi harian 3%, jeda 2 jam setelah 3 rugi
beruntun. Jumlah entry per hari tidak dibatasi (EA 1.21, `InpDailyEntryLimit` = 0) dan tidak dipaksa. Arah bisa dibatasi lewat `InpDirection` (BUY dan SELL, hanya BUY, atau hanya
SELL). Membatasi ke hanya BUY saat tren turun biasanya justru merugikan, jadi default-nya
mengikuti pasar.

Semua sinyal dihitung dari candle yang **sudah close**, jadi tidak ada repaint.

**Otak AI: 4 model beradu** (EA 1.19, `InpPredict`, `InpUseAI`)

Saat EA mulai, empat model kecil (regresi logistik yang terus belajar) dilatih dari sekitar
10.000 candle M5 terakhir. Semuanya membaca 17 ciri candle yang sudah close: gerak 1/3/12/48
candle, badan dan ekor candle, jarak dan kemiringan EMA21, RSI, posisi dalam range 1 jam dan
4 jam, lonjakan volume, EMA21 vs EMA100, volatilitas yang naik atau turun, dan jam. Tetapi
tiap model menebak hal yang berbeda:

| Model | Pertanyaan yang ditebak |
|---|---|
| Candle 5 menit | Candle M5 berikutnya ditutup naik atau turun? |
| Arah 15 menit | Harga 15 menit lagi lebih tinggi atau lebih rendah? |
| Arah 1 jam | Harga 1 jam lagi lebih tinggi atau lebih rendah? |
| Balapan TP | Harga lebih dulu menyentuh +jarak TP atau −jarak TP (maksimal 1 jam)? |

Setiap candle baru, tebakan lama dinilai benar/salah, lalu model belajar dari jawabannya.
Akurasi dihitung hanya dari tebakan yang dibuat **sebelum** hasilnya diketahui (6000 tebakan
terakhir per model), jadi angkanya jujur. Gerak yang terlalu kecil dan balapan yang tidak
selesai dalam 1 jam tidak ikut dinilai.

Sebuah model disebut **terbukti** bila akurasinya minimal 52% (`InpPredMinAcc`) dari minimal
1000 tebakan uji **dan** skor bukti (skor z) minimal 3 (`InpPredMinZ`). Skor bukti mengukur
seberapa jauh akurasi di atas 50% dibanding naik-turun kebetulan, dan sudah memperhitungkan
bahwa tebakan 1 jam saling tumpang tindih, jadi model jangka panjang perlu bukti lebih banyak.
Dalam uji dengan data acak, syarat ini hampir tidak pernah meloloskan model yang sebenarnya
cuma beruntung. Model terbukti dengan bukti terkuat menjadi **juara**:

- **Filter** (`InpPredFilter`): entry dari mesin lain yang berlawanan dengan tebakan juara ditahan.
- **Mesin entry AI** (`InpUseAI`): bila tidak ada sinyal lain, AI boleh entry sendiri saat juara
  yakin minimal 60% (`InpAIMinProb`) dan tebakan seyakin itu sudah terbukti benar minimal 52%
  dari minimal 50 kali. Entry AI tetap melewati semua filter risiko dan penjaga entry, dan
  diberi label `AI` di riwayat.

Selama belum ada juara, otak AI hanya tampil di dashboard dan `sgea status`, dan bot tetap
entry lewat mesin Skor, Momentum, dan Pullback. Pasar emas jangka pendek sangat acak: akurasi
52–56% yang terbukti sudah tergolong bagus, dan tidak ada bot yang bisa menebak candle
berikutnya dengan pasti.

**Penjaga entry: anti beli di pucuk dan anti ekor candle** (EA 1.19, `InpGuard`)

Arah yang benar pun bisa rugi bila harga entry-nya buruk, misalnya BUY tepat di bawah ekor
atas yang panjang setelah harga melonjak. Sebelum order dikirim, dari mesin mana pun, bot
membaca candle M15 sebelumnya:

1. **Ekor penolakan di jalur TP.** Bila di candle berjalan atau 3 candle terakhir ada ekor
   atas (untuk BUY) atau ekor bawah (untuk SELL) yang panjangnya minimal 60% candle
   (`InpGuardWickPct`) dan 0,4 ATR (`InpGuardWickATR`), dan ekor itu berada di antara harga
   entry dan TP, entry ditahan. Pasar baru saja menolak harga di situ.
2. **Rawan pucuk atau dasar.** Harga sudah naik minimal 2,5 ATR (`InpGuardRunATR`) dalam
   2 jam terakhir dan berada di 30% teratas range (`InpGuardEdgePct` = 70) untuk BUY, atau
   kebalikannya untuk SELL.
3. **Lonjakan liar.** Ada candle M5 sepanjang minimal 3 ATR M5 (`InpGuardSpikeATR`) di candle
   berjalan atau 3 candle terakhir, misalnya saat berita.

Selama candle sinyal masih berjalan, bot mengecek ulang setiap tick: bila harga membaik, entry
tetap bisa jalan. Jumlah sinyal yang ditahan dan alasannya tampil di dashboard, `sgea status`,
dan log EA.

**Belajar dari hasil sendiri** (EA 1.18, `InpLearn`)

Setiap trade bot yang sudah tutup diukur dalam R, yaitu hasilnya dibagi risiko awal di SL.
Kena SL penuh = −1R; dengan runner, trade yang terus ikut tren bisa lebih dari +1R (trade lama
dengan SL 1 × ATR, misalnya TP $4,6 dengan SL $14, tercatat +0,33R). Posisi yang ditutup
bertahap dijumlah dulu menjadi satu hasil. Rata-ratanya dihitung per kondisi: mesin entry
(Skor/Momentum/Pullback/AI/Range), mesin + arah, sesi (Asia,
London, New York, malam), dan posisi terhadap tren H1. Supaya bot tidak terlalu percaya pada
sedikit trade, rata-rata itu ditarik ke nol seolah ada 5 trade netral tambahan.

Setelah sebuah kondisi punya minimal 6 trade:

- rata-rata di bawah 0R: lot dipotong separuh ("hati-hati")
- rata-rata −0,20R atau lebih buruk: hanya lot minimum ("lemah"). Bot tetap entry kecil
  supaya terus mengumpulkan data dan bisa pulih bila kondisinya membaik
- mesin Skor sering rugi: ambang skor naik 1–2 (lebih pilih-pilih). Bila terbukti bagus
  (≥ +0,10R dari 12 trade), ambang skor turun 1

Bot tidak pernah menaikkan lot di atas batas Anda. Datanya diambil dari histori akun
(60 hari terakhir), jadi "ingatan" bot tetap ada walau MT5 atau VPS di-restart.

**Blokir mesin yang terbukti rugi** (EA 1.20, `InpLearnBlock`)

Bila sebuah mesin (misalnya Momentum) atau mesin + arah (misalnya Momentum SELL) sudah punya
minimal 20 trade (`InpLearnBlockMin`) dan rata-ratanya −0,20R atau lebih buruk, mesin itu
**diblok**: sinyalnya tidak dieksekusi. Sinyal yang diblok tetap dicatat sebagai **trade
bayangan** (tanpa uang): bot mencatat apakah harga lebih dulu menyentuh +1R atau −1R. Hasil
lama makin kecil bobotnya, jadi begitu hasil bayangan terbaru (minimal 10) rata-rata
≥ +0,10R, mesin itu dibuka lagi dan dinilai dari awal. Kondisi sesi dan tren tidak pernah
diblok, hanya memengaruhi lot. Hasil bayangan disimpan di Global Variable MT5, jadi tetap ada
walau MT5 di-restart.

**Mesin breakout range Asia (OCO)** (EA 1.20, `InpRangeMode`)

```
Range : harga tertinggi & terendah sesi Asia, 00:00-07:00 GMT (07:00-14:00 WIB)
Syarat: lebar range 1.5-6 x ATR M15 (terlalu sempit = rawan palsu, terlalu lebar = sudah lari)
Order : Buy Stop virtual 0.1 ATR di atas range, Sell Stop 0.1 ATR di bawahnya (OCO):
        yang tersentuh duluan jadi sinyal, maksimal sekali per hari,
        hanya ke arah yang diizinkan aturan tren H1
Batas : sampai 12:00 GMT (19:00 WIB); tanpa breakout sampai jam itu = hari dilewati
```

Order-nya virtual (bot memantau harga tiap tick), jadi tidak ada pending order di akun.
Saat EA mulai, mesin ini diuji dulu pada 90 hari histori (`InpRangeDays`) memakai candle M1:
tiap breakout dinilai seperti trade dengan SL 1R dan target 1R, atau hasilnya saat batas
waktu. Bila SL dan target tersentuh di menit yang sama, dihitung kena SL (perkiraan
hati-hati), dan hari ketika Buy Stop dan Sell Stop tersentuh di menit yang sama dilewati.
Breakout setelah itu dicatat sebagai trade bayangan.

Dengan mode default (`InpRangeMode` = bayangan dulu), mesin ini baru boleh entry sungguhan
setelah **terbukti**: minimal 30 hasil, rata-rata ≥ +0,10R, dan bukti statistik t ≥ 2,0.
Level Buy/Sell Stop, status, dan buktinya tampil di dashboard dan `sgea status`. Entry
sungguhan dari mesin ini diberi label `Range` dan tetap melewati semua filter risiko,
penjaga entry, dan blokir belajar.

## 2. Fitur keamanan

| Fitur | Default | Fungsi |
|---|---|---|
| Risiko per trade | 0.5% balance | Lot dihitung otomatis dari jarak SL |
| Rentang lot | 0.01 – 0.02 | Lot per entry tidak pernah lebih dari 0.02 (`InpMaxLots`), walau batas risiko mengizinkan lebih |
| Saldo terlalu kecil | tidak entry | Kalau lot minimum (0.01) sudah melebihi batas risiko, EA **melewati** sinyal, tidak memaksakan |
| Batas rugi harian | 3% | Berhenti entry sampai besok |
| Kill-switch drawdown | 20% dari puncak equity | Tutup posisi EA dan berhenti total |
| Rugi beruntun | 3x → jeda 2 jam | Mencegah "balas dendam" ke pasar |
| Batas entry per hari | tanpa batas (`InpDailyEntryLimit` = 0) | Entry tetap tidak dipaksa: hari sepi = sedikit entry. Isi angka bila ingin membatasi |
| Filter spread | maks 0.15 x ATR dan maks 20% jarak TP | Tidak entry saat spread melebar |
| Jam entry | London + New York, 14:00–24:00 WIB (`InpSession`) | Di luar jam ini tidak ada entry baru, tetapi posisi yang berjalan tetap dikelola. Bisa diubah ke 24 jam atau jam sendiri |
| Aturan tren besar | semua mesin searah tren H1 (`InpTrendRule`) | Tidak ada entry yang melawan tren H1, dan tidak entry saat H1 datar |
| Blokir mesin rugi | ≤ −0,20R setelah 20 trade (`InpLearnBlock`) | Mesin yang terbukti rugi berhenti entry sungguhan sampai hasil bayangannya membaik |
| Filter berita | 30 menit sebelum/sesudah berita USD high-impact | Pakai kalender ekonomi bawaan MT5 (hanya di live/demo) |
| Weekend | Jumat 20:00 jam server | Tutup posisi EA sebelum pasar tutup |
| Magic number | 20261214 | EA **tidak menyentuh** posisi manual Anda |

Di chart ada panel yang menampilkan status, misalnya "Tren naik, menunggu pullback",
"Spread terlalu lebar", atau "saldo terlalu kecil", jadi Anda selalu tahu kenapa bot
belum entry.

## 3. Penting: saldo 67 USD terlalu kecil untuk akun Standard

Dari screenshot Anda: posisi 0.02 lot rugi 16.31 USD saat harga bergerak sekitar
8.15 USD. Artinya **0.01 lot XAUUSD = 1 USD per 1 USD pergerakan harga**.

Contoh kalau ATR M15 sekitar 6 USD:

| | Nilai |
|---|---|
| Jarak SL (= jarak TP, 0.5 × ATR, minimal $3) | ~3 USD |
| Rugi jika SL kena dengan lot minimum 0.01 | ~3 USD = **~4.5% dari 67 USD** |
| Risiko 0.5% dari 67 USD | 0.34 USD |
| Balance minimum agar 0.01 lot = risiko 0.5% | ~600 USD |

Dengan setting default, EA **tidak akan entry** di akun Standard 67 USD, dan panel akan
menulis alasannya. Ini disengaja. Catatan runner: ambil separuh lot di +1R hanya bisa bila
lotnya minimal 0.02; dengan 0.01 lot, bot hanya mengunci SL di +0.5R lalu trailing.
Pilihan Anda:

1. **Akun demo** (paling disarankan untuk mulai): bebas risiko, saldo bisa diatur.
2. **Akun Standard Cent**: ukuran kontraknya jauh lebih kecil, sehingga risiko 1% bisa
   dihitung dengan benar. EA ini untuk **MT5**, jadi cek di Personal Area Exness apakah akun
   Cent bisa dibuat untuk MT5. Kalau ternyata hanya tersedia untuk MT4, EA ini perlu ditulis
   ulang ke MQL4.
3. Mengubah `InpAllowMinLotOverRisk = true`. **Tidak disarankan**, karena 1 kali SL bisa
   menghabiskan lebih dari 10% akun.

## 4. Instalasi (MT5 + Exness)

> Aplikasi **Exness Trade** di HP (yang ada di screenshot) dan MT5 versi HP **tidak bisa
> menjalankan EA**. EA hanya berjalan di **MetaTrader 5 desktop** (Windows/Mac) atau di VPS.

1. Di Personal Area Exness, buat akun **MT5** (mulai dari **Demo**).
2. Unduh MetaTrader 5 dari Exness, lalu login dengan nomor akun, password, dan server
   yang tertera di Personal Area.
3. Di MT5: **File → Open Data Folder → MQL5 → Experts**, lalu salin `SmartGoldEA.mq5` ke sana.
4. Buka **MetaEditor** (F4), buka file tersebut, lalu tekan **Compile (F7)**. Pastikan hasilnya
   `0 errors`. Kalau muncul error, kirimkan pesan error-nya ke saya.
5. Di MT5, buka chart **XAUUSD** (di Exness biasanya bernama `XAUUSDm` untuk akun Standard,
   `XAUUSD` untuk Pro/Raw/Zero, `XAUUSDc` untuk Cent) dengan timeframe **M15**.
6. Seret **SmartGoldEA** dari Navigator ke chart, lalu centang **Allow Algo Trading**.
7. Aktifkan tombol **Algo Trading** di toolbar (ikon berwarna hijau).
8. Cek tab **Experts** dan **Journal** untuk log, serta panel di pojok kiri atas chart.

**Agar jalan 24 jam:** komputer harus tetap menyala dan online. Alternatifnya VPS:
Exness punya layanan VPS dengan syarat tertentu (cek Personal Area), atau Virtual Hosting
bawaan MT5 (berbayar).

## 5. Backtest wajib sebelum live

1. Di MT5: **View → Strategy Tester** (Ctrl+R).
2. Expert: `SmartGoldEA`, Symbol: XAUUSD Anda, Timeframe: M15.
3. Modeling: **Every tick based on real ticks**.
4. Periode: minimal 1–2 tahun terakhir.
5. Deposit: isi sesuai saldo yang benar-benar akan dipakai.
6. Hal yang perlu dilihat di hasil:
   - **Jumlah trade ≥ 100**. Kalau kurang, hasilnya belum bisa dipercaya.
   - **Profit factor > 1.3**
   - **Max drawdown** yang sanggup Anda tanggung secara mental dan finansial
   - Kurva equity yang naik stabil, bukan hanya naik karena 1–2 trade besar
7. **Hindari overfitting.** Kalau mengoptimasi parameter, optimasi di satu periode
   (misalnya 2024), lalu uji di periode lain yang belum pernah dilihat (misalnya 2025).
   Parameter yang hanya bagus di satu periode tidak berguna. Untuk optimasi, pilih kriteria
   **Custom max**: EA sudah menyediakan skor (profit factor × recovery factor, minimal 30 trade).
8. Filter berita **tidak aktif di Strategy Tester** karena kalender tidak tersedia di sana,
   jadi hasil live bisa berbeda saat ada berita besar.

Setelah backtest bagus, jalankan di **demo 2–4 minggu** dan bandingkan hasilnya dengan
backtest. Setelah itu baru pertimbangkan akun real dengan risiko kecil.

### Backtest langsung dari VPS: `sgea backtest`

Tidak perlu Remote Desktop; cukup dari Termux/SSH:

```bash
sgea update            # sekali saja, supaya EA 1.22 terpasang
sgea backtest          # uji semua preset di 90 hari terakhir, di latar belakang
sgea backtest hasil    # lihat hasil dan perbandingannya (juga saat masih berjalan)
```

- Backtest berjalan di **salinan MT5 terpisah** (`C:\sgea\tester`), jadi MT5 live dan bot tidak
  terganggu. Login diambil dari `sgea login`. Password tidak pernah ditampilkan, dan file config
  tester (yang berisi login) dihapus setelah dipakai.
- Perkiraan waktunya 5–15 menit per preset (7 preset: sekitar 1–2 jam). Preset pertama lebih lama
  karena MT5 mengunduh histori. Koneksi SSH boleh ditutup.
- Bawaannya memakai model **1 menit OHLC** (cepat). `sgea backtest 90 akurat` memakai tick asli:
  lebih teliti untuk SL/TP yang dekat, tetapi beberapa kali lebih lama.
- Periode lain: `sgea backtest 180` (14–365 hari). Preset tertentu saja: `sgea backtest 90 sl_lebar`
  (preset `sekarang` selalu ikut sebagai pembanding). Daftar preset: `sgea backtest bantuan`.
- `sgea update`, `sgea restart`, dan `sgea stop` ikut menghentikan backtest yang sedang berjalan.
  Hentikan sendiri dengan `sgea backtest stop`.

| Preset | Yang diubah dari pengaturan sekarang |
|---|---|
| `sekarang` | Tidak ada (pembanding, selalu ikut) |
| `sl_lebar` | SL = TP = 1× ATR M15 ($5–12), posisi boleh ditahan 2 jam |
| `tanpa_be` | Tanpa break-even di +0,6R |
| `tp_tetap` | TP tetap di 1R, tanpa runner |
| `tanpa_skor` | Mesin Skor dimatikan |
| `pullback` | Hanya mesin Pullback M15 (Skor, Momentum, AI, dan Range mati) |
| `london` | Entry hanya 07–12 GMT (14:00–19:00 WIB) |

Cara membaca `sgea backtest hasil`:

| Kolom / penilaian | Arti |
|---|---|
| R/trade | Hasil rata-rata per trade dibanding risikonya (1R = jarak SL awal). Inilah ukuran keunggulan; tidak tergantung besar lot |
| Hari+ | Jumlah hari untung dibanding jumlah hari bursa di periode uji |
| UNTUNG TERBUKTI | Minimal 30 trade, t ≥ 2 (kecil kemungkinan kebetulan), dan untung di kedua paruh periode (masing-masing minimal 10 trade) |
| untung, tapi BELUM terbukti | Positif, tetapi bisa saja kebetulan. Uji periode yang lebih panjang |
| tidak ada keunggulan / RUGI | Jangan dipakai |
| data kurang | Kurang dari 30 trade. Perpanjang periodenya, misalnya `sgea backtest 180` |

Di bawah tabel juga ada hasil per mesin dan per cara keluar, untuk pengaturan sekarang dan preset
terbaik. Kirim hasil `sgea backtest hasil` di chat: preset yang terbukti dijadikan pengaturan bawaan
di versi berikutnya, lalu diuji lagi di demo 2–4 minggu sebelum dipercaya.

## 6. Parameter penting

| Parameter | Default | Keterangan |
|---|---|---|
| `InpRiskPerTradePct` | 0.5 | % balance yang dipertaruhkan per trade (maks 5) |
| `InpMinLots` / `InpMaxLots` | 0.01 / 0.02 | Lot terkecil dan terbesar per entry (`InpMaxLots` 0 = hanya ikut % risiko) |
| `InpPredict` / `InpPredFilter` | true / true | Otak AI 4 model, dan tahan entry yang berlawanan dengan tebakan juara |
| `InpPredMinAcc` / `InpPredMinZ` | 52 / 3.0 | Syarat model terbukti: akurasi minimal (%) dari ≥ 1000 tebakan uji, dan skor bukti minimal |
| `InpUseAI` / `InpAIMinProb` | true / 0.60 | Mesin entry AI, dan keyakinan minimal juara agar AI boleh entry sendiri |
| `InpGuard` | true | Penjaga entry: tahan entry di harga buruk (ekor di jalur TP, pucuk/dasar, lonjakan liar) |
| `InpGuardWickPct` / `InpGuardWickATR` | 60 / 0.4 | Ekor dianggap penolakan bila ≥ 60% panjang candle dan ≥ 0,4 ATR |
| `InpGuardRunATR` / `InpGuardEdgePct` | 2.5 / 70 | Rawan pucuk/dasar bila harga sudah lari ≥ 2,5 ATR dalam 2 jam dan ada di ≥ 70% ujung range |
| `InpGuardSpikeATR` | 3.0 | Lonjakan liar: candle M5 ≥ 3 ATR M5 |
| `InpLearn` | true | Belajar dari hasil trade sendiri (lot & ambang skor menyesuaikan) |
| `InpLearnMinTrades` / `InpLearnDays` | 6 / 60 | Minimal trade per kondisi sebelum menyesuaikan, dan berapa hari histori yang dipelajari |
| `InpLearnBlock` / `InpLearnBlockMin` | true / 20 | Blokir mesin yang rata-ratanya ≤ `InpLearnWeakR` (−0,20R) setelah minimal 20 trade; sinyalnya dicatat bayangan |
| `InpSession` | London + New York | Jam entry: London + New York (07–17 GMT = 14:00–24:00 WIB), 24 jam, atau jam di bawah |
| `InpTrendRule` | semua mesin searah | Aturan tren H1: semua mesin wajib searah, dilarang melawan tapi boleh saat datar, atau hanya Pullback (gaya lama) |
| `InpExitMode` | runner | Runner (ambil sebagian di 1R, sisanya trailing) atau TP tetap di 1R (gaya 1.19) |
| `InpRunPartialPct` / `InpRunLockR` / `InpRunTrailATR` | 50 / 0.5 / 1.0 | Runner: % lot yang ditutup di +1R, SL dikunci di +X R, jarak trailing sisanya (x ATR, minimal 1R) |
| `InpRangeMode` | bayangan dulu | Mesin range Asia: bayangan dulu lalu entry setelah terbukti, hanya bayangan, langsung entry, atau mati |
| `InpRangeEndGMT` / `InpRangeStopGMT` | 7 / 12 | Range Asia dari 00:00 sampai jam ini (GMT), dan breakout dicari sampai jam ini (GMT) |
| `InpRangeMinATR` / `InpRangeMaxATR` / `InpRangeBufATR` | 1.5 / 6.0 / 0.10 | Lebar range yang dipakai (x ATR M15) dan jarak tembus dari batas range |
| `InpRangeDays` | 90 | Hari histori untuk menguji mesin range saat EA mulai (0 = hanya hasil live) |
| `InpMaxDailyLossPct` | 3.0 | Batas rugi harian |
| `InpMaxDrawdownPct` | 20.0 | Kill-switch |
| `InpSignalTF` / `InpTrendTF` | M15 / H1 | Timeframe sinyal / tren |
| `InpSLEqualTP` | true | SL sama jauh dengan TP (1:1) |
| `InpStopLossATR` | 1.0 | Jarak SL dalam kelipatan ATR, hanya bila `InpSLEqualTP` = false |
| `InpTakeProfitATR` | 0.5 | Jarak TP dalam kelipatan ATR (0 = tanpa TP). Dengan SL = TP, ini juga jarak 1R di mode runner |
| `InpTPMinPrice` / `InpTPMaxPrice` | 3.0 / 5.0 | TP dijepit ke rentang ini, dalam jarak harga ($ per ons). 0 = tanpa batas |
| `InpBE_TriggerTP` | 0.6 | Break-even saat profit sudah 60% dari jarak TP (0 = hanya pakai `InpBE_TriggerATR`) |
| `InpUseTrailing` / `InpTrailStartATR` / `InpTrailDistATR` | true / 1.5 / 1.5 | Trailing untuk mode TP tetap saja. Runner selalu trailing memakai `InpRunTrailATR` |
| `InpTradeStartHour` / `InpTradeEndHour` | 1 / 20 | Jam entry, jam server (cek jam di Market Watch MT5), hanya bila `InpSession` = jam di bawah |
| `InpDailyEntryLimit` | 0 | Batas entry per hari (0 = tanpa batas) |
| `InpCooldownMinutes` | 120 | Lama jeda setelah 3 rugi beruntun |
| `InpUseScore` | true | Mode skor candle M5 |
| `InpScoreEntry` / `InpScoreIdle` | 6 / 4 | Skor minimal entry (maks 11), dan skor minimal setelah lama tanpa entry |
| `InpScoreIdleMinutes` | 0 | Menit tanpa entry sebelum ambang skor diturunkan (0 = mati: entry tidak dipaksa) |
| `InpDirection` | BUY dan SELL | Bisa dibatasi hanya BUY atau hanya SELL |
| `InpUseMomentum` | true | Mode agresif momentum M5 (false = hanya pullback M15) |
| `InpMaxHoldMinutes` | 60 | Tutup posisi setelah X menit bila belum aman (runner: SL belum di untung; TP tetap: TP belum kena). 0 = mati |
| `InpFridayCloseHour` | 20 | Jumat: tutup posisi EA |
| `InpMagic` | 20261214 | Ganti kalau memasang EA di beberapa chart/simbol sekaligus |

## 7. Reset kill-switch

Kill-switch menyimpan puncak equity di Global Variable MT5 bernama
`SGEA_PEAK_<magic>_<simbol>`. Setelah Anda mengevaluasi penyebabnya, reset dengan cara:
**Tools → Global Variables (F3)**, hapus variabel tersebut, lalu pasang ulang EA.

Catatan: equity yang dipantau adalah equity seluruh akun, termasuk trade manual dan
penarikan dana. Withdraw besar bisa memicu kill-switch, jadi reset juga setelah withdraw.

## 8. Troubleshooting

| Gejala | Penyebab umum |
|---|---|
| Tidak pernah entry | Lihat baris **Status** dan **Lot min** di panel. Paling sering penyebabnya saldo terlalu kecil, di luar sesi, tren sideways, atau spread lebar |
| "Algo Trading belum diizinkan" | Tombol Algo Trading belum aktif atau Allow Algo Trading belum dicentang |
| Order gagal "Invalid stops" | Stops level broker berubah; coba naikkan `InpStopLossATR` |
| Trade lebih jarang dari harapan | Pastikan EA versi 1.13 ke atas (mode momentum). Baris **Status** di dashboard menulis alasan tiap candle, misalnya "breakout tanpa lonjakan volume" |
| "Sinyal ... ditahan penjaga entry" | Disengaja: harga entry sedang buruk (ekor panjang di jalur TP, pucuk/dasar, atau lonjakan). Bisa dilonggarkan lewat `InpGuardWickPct` / `InpGuardRunATR`, atau dimatikan dengan `InpGuard` = false |
| Entry jauh lebih jarang sejak 1.20 | Disengaja: hanya jam London + New York, semua mesin wajib searah tren H1, dan ambang skor tidak diturunkan. Untuk lebih sering: `InpSession` = 24 jam atau `InpTrendRule` = boleh saat datar. Uji di demo dulu |
| "Di luar jam entry" | Sekarang di luar 14:00–24:00 WIB. Posisi yang berjalan tetap dikelola |
| "Sinyal ... tidak dieksekusi: ... diblok" | Mesin itu terbukti rugi, jadi sinyalnya hanya dicatat bayangan sampai membaik (lihat kartu **Belajar** di dashboard). Bisa dimatikan dengan `InpLearnBlock` = false |
| Posisi tidak punya TP | Disengaja di mode runner: keluar lewat SL yang terus naik (trailing). Untuk TP tetap, set `InpExitMode` = TP tetap |
| `sgea status` masih menunjukkan versi lama setelah `sgea update` | EA baru belum selesai mulai. Tunggu 1–2 menit lalu cek lagi. Bila "Data terakhir" terus bertambah (lebih dari 1 menit), jalankan `sgea log` dan cari baris error SmartGoldEA |
| "Range Asia: ... dicatat bayangan" | Mesin range belum terbukti, jadi breakout hanya dicatat. Lihat kartu **Breakout range Asia** di dashboard |
| `sgea backtest hasil`: "Strategy Tester tidak mulai dalam 15 menit" atau "melewati batas waktu" | MT5 backtest tidak berjalan atau macet, misalnya histori belum terunduh atau koneksi ke server Exness gagal. Baris log yang terkait tampil di bawahnya. Jalankan `sgea backtest` sekali lagi, dan kirim baris log itu di chat bila tetap gagal |
| "Memori VPS yang tersedia tinggal ... MB" | Backtest butuh sekitar 600 MB RAM bebas. Jalankan `sgea stop`, lalu `sgea backtest`, dan setelah selesai `sgea restart`. Selama itu bot tidak trading |
| "PERINGATAN: preset tidak terpakai penuh" | EA di VPS lebih lama dari perintah `sgea`. Jalankan `sgea update`, lalu `sgea backtest` lagi |
| Backtest "dihentikan" atau "tidak berjalan lagi" | Ada `sgea update`, `sgea restart`, `sgea stop`, atau VPS restart saat backtest berjalan. Jalankan `sgea backtest` lagi |

## 9. Menjalankan di VPS Linux (Ubuntu/Debian) + dashboard

Skrip `vps/setup-mt5.sh` memasang semuanya dalam satu kali jalan: swap, desktop ringan
(XFCE) + Remote Desktop (xrdp), Wine + MetaTrader 5, SmartGoldEA, dan dashboard web.

Dari HP (aplikasi SSH seperti Termux atau JuiceSSH):

```bash
ssh root@IP_VPS_ANDA
tmux new -s setup        # supaya instalasi tetap jalan walau koneksi HP putus
curl -fsSLO https://raw.githubusercontent.com/ricko130911/Airdrop/claude/serene-noether-lo9r7m/exness-bot/vps/setup-mt5.sh
bash setup-mt5.sh
```

Kalau koneksi SSH putus, login lagi dan ketik `tmux attach -t setup`.
Jangan menjalankan skrip ini dua kali bersamaan. Kalau ada proses apt lain
(misalnya update otomatis Ubuntu), skrip menunggu sampai maksimal 30 menit.
Skrip aman dijalankan ulang: bagian yang sudah terpasang dilewati.
Di akhir, skrip menampilkan (dan menyimpan di `/root/sgea-info.txt`):

- alamat **dashboard** `http://IP:8080/?key=...`
- alamat, user, dan password **Remote Desktop** (cadangan)

### Login MT5 dari Termux (tanpa Remote Desktop)

```bash
sgea login
```

Isi nomor login, server (misalnya `Exness-MT5Trial14`), dan **password trading**.
Password tidak tampil saat diketik. Perintah ini:

- menulis file startup MT5 (`C:\sgea\login.ini`, hanya bisa dibaca user `trader`)
  berisi login, server, dan perintah untuk memasang SmartGoldEA di chart XAUUSDm M15
  dengan Algo Trading menyala
- menjalankan MT5 **tanpa layar** sebagai service systemd (`sgea-mt5`), yang otomatis
  jalan lagi setelah VPS restart
- menunggu sampai login berhasil atau ditolak, lalu menampilkan hasilnya

| Perintah | Fungsi |
|---|---|
| `sgea status` | Ringkasan: MT5, akun, equity, entry hari ini, jam entry, aturan tren, cara keluar (runner), posisi (R sekarang, SL terkunci), 3 trade terakhir, otak AI (4 model + juara), penjaga entry, mesin range Asia, hasil belajar dan mesin yang diblok, status bot, link dashboard |
| `sgea riwayat` | Jam & harga masuk/tutup, lama posisi, mesin entry, dan alasan tutup (TP/SL/BE/Kunci profit/Sebagian + .../waktu habis) untuk 20 trade terakhir |
| `sgea log` | 25 baris terakhir log MT5 dan log EA |
| `sgea restart` | Jalankan ulang MT5 |
| `sgea stop` | Hentikan MT5 (juga tidak jalan otomatis lagi) |
| `sgea update` | Ambil versi terbaru EA, dashboard, dan perintah `sgea`, lalu tunggu sampai EA baru benar-benar berjalan (bila tidak, baris log yang terkait ditampilkan) |
| `sgea backtest` | Uji pengaturan sekarang dan 6 variasinya di 90 hari histori, di latar belakang, tanpa mengganggu bot live (`sgea backtest bantuan` untuk pilihan lain) |
| `sgea backtest hasil` | Tabel perbandingan preset dan penilaian jujur: terbukti untung, belum terbukti, atau rugi |
| `sgea backtest stop` | Hentikan backtest yang sedang berjalan |

MT5 yang baru dipasang belum mengenal server Exness, jadi login pertama biasanya
"belum terkonfirmasi". Tambahkan server sekali lewat Remote Desktop: jalankan `sgea stop`,
login Remote Desktop, buka ikon **MetaTrader 5 (Bot)** (folder data yang sama dengan bot),
lalu **File → Open an Account → cari Exness → Connect with an existing trade account**.
Tutup MT5 (File → Exit), Log Out, lalu jalankan `sgea login` lagi.

Kalau installer MT5 menampilkan *"A debugger has been found running in your system"*,
versi Wine-nya tidak cocok (Wine 11.0). Skrip setup kini memasang `winehq-devel`
(teruji dengan 12.0-rc2); jalankan ulang `bash setup-mt5.sh` untuk menggantinya.

### Remote Desktop (cadangan, bila ingin melihat tampilan MT5)

1. Jalankan `sgea stop` dulu. Satu folder MT5 hanya bisa dibuka satu kali.
2. Install aplikasi **Remote Desktop** dari Play Store (buatan Microsoft), tambah PC
   dengan IP VPS, lalu login dengan user `trader` dan password dari skrip.
3. Klik ikon **MetaTrader 5 (Bot)**.
4. Selesai? Tutup aplikasi Remote Desktop (**disconnect**), jangan **Log Out**. Untuk
   kembali ke mode tanpa layar, jalankan `sgea restart`.

EA versi 1.11 punya **kunci instance**: kalau SmartGoldEA tidak sengaja terpasang di dua
chart dengan simbol dan magic number yang sama, hanya satu yang berjalan.

Spesifikasi yang disarankan: **minimal 2 GB RAM**, x86_64. Di VPS 1 GB, skrip menambah
swap, tetapi MT5 akan lambat.

### Dashboard

`dashboard/index.html` + `dashboard/server.py` (Python bawaan, tanpa library tambahan).
Setiap detik EA menulis `sgea_status.json` ke folder `Common/Files` MT5, lalu server
menyajikannya ke browser HP. Dashboard menampilkan:

- tampilan gelap neon dengan latar 3D bergerak (diam bila HP diatur "kurangi gerakan")
- grafik candle live dengan EMA, harga berjalan, garis Entry/SL/TP (atau +1R untuk runner), dan level Buy/Sell Stop range Asia
- equity, P/L hari ini, status "otak bot", tren, berita, checklist filter
- otak AI: 4 model, tebakannya, akurasi, skor bukti, dan model juara
- penjaga entry: berapa sinyal yang ditahan hari ini dan alasan terakhirnya
- belajar dari hasil sendiri: hasil per kondisi (mesin, arah, sesi, tren), mesin yang diblok, dan hasil trade bayangannya
- breakout range Asia: status hari ini, tangga harga (Buy Stop, range Asia, harga sekarang, Sell Stop), dan bukti sebelum boleh entry sungguhan
- meter batas risiko (rugi harian, drawdown, entry, spread, margin), plus rencana runner untuk trade berikutnya
- posisi terbuka dengan jalur SL → harga → TP; untuk runner: jalur −1R → +1R → seterusnya, R sekarang, dan SL yang sudah terkunci
- kurva P/L 30 hari, win rate, profit factor, dan riwayat trade: jam & harga masuk, jam & harga tutup, lama posisi, mesin entry (Skor/Momentum/Pullback/AI/Range), alasan tutup (TP/SL/BE/Kunci profit/waktu habis), dan posisi yang ditutup bertahap. Jam ditampilkan dalam zona waktu HP/PC Anda (WIB di Indonesia barat).

Dashboard **hanya membaca** dan tidak punya tombol order. Aksesnya dilindungi kunci
`?key=...`. Tanpa HTTPS (lihat di bawah) koneksinya tidak terenkripsi, jadi jangan bagikan link-nya.
Kalau EA belum terhubung, dashboard menampilkan **data simulasi** dengan label jelas.
Tambahkan `&demo=1` di URL untuk melihat mode simulasi kapan saja.

**HTTPS (opsional, disarankan).** Supaya link terenkripsi, pasang Caddy sebagai
perantara. Caddy mengurus sertifikat Let's Encrypt otomatis. Nama domain gratis
`IP-dengan-strip.sslip.io` otomatis mengarah ke IP VPS (contoh untuk 203.0.113.7):

```bash
apt-get install -y caddy
printf '203-0-113-7.sslip.io {\n\treverse_proxy 127.0.0.1:8080\n}\n' > /etc/caddy/Caddyfile
ufw allow 80/tcp; ufw allow 443/tcp
systemctl restart caddy
```

Link dashboard menjadi `https://203-0-113-7.sslip.io/?key=...`. Setelah HTTPS jalan,
tutup port HTTP lama dengan `ufw delete allow 8080/tcp`.

Perintah berguna di VPS:

```bash
sgea status                         # ringkasan bot + link dashboard
systemctl status sgea-dashboard     # cek dashboard
journalctl -u sgea-dashboard -f     # log dashboard
cat /root/sgea-info.txt             # lihat lagi password & link
passwd trader                       # ganti password Remote Desktop
```
