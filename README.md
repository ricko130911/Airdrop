# Airdrop
Pasti Bisa

## probbot: riset bot model probabilitas

Alat riset untuk strategi **bot model probabilitas** di prediction market (Polymarket).
Bot menghitung probabilitasnya sendiri lalu membandingkannya dengan harga pasar. Bot hanya
"masuk" kalau selisihnya lebih besar dari fee + slippage + cadangan aman. Ukuran posisi
memakai ¼ Kelly. Sebelum ada uang sungguhan, model harus **lulus backtest**.

> **Hanya riset.** probbot cuma membaca data publik dan mensimulasikan trade. Tidak ada
> fitur kirim order, dan probbot tidak pernah meminta private key.

### ⚠️ Catatan hukum

- Komdigi memblokir Polymarket sejak akhir Mei 2026 dan menggolongkannya sebagai judi
  online. Kalau kamu berdomisili di Indonesia, trading di sana berisiko hukum.
- Polymarket melarang VPN untuk menembus blokir wilayah (ToS bagian 2.1.4) dan sudah
  membatasi akun yang ketahuan.
- Repo ini tidak membantu menembus blokir. Gunakan untuk belajar dan riset.

### Cara kerja

1. `fetch`: unduh pasar biner yang sudah resolve beserta riwayat harganya (API publik, read-only).
   Caranya mengikuti SDK resmi Polymarket (`@polymarket/client`, Desember 2026): daftar pasar
   lewat Gamma `/markets/keyset`, riwayat harga per jam lewat Data API `/v2/prices-history`
   (`bucket_seconds=3600`; kalau resolusi itu tidak tersedia, server memilih sendiri).
   Setiap harga diberi waktu di **akhir** jendela pengamatannya, saat harga itu sudah pasti
   diketahui, jadi snapshot tidak pernah memakai harga yang belum ada. Endpoint lama dipakai
   otomatis sebagai cadangan: Gamma `/markets`, dan CLOB `/prices-history` (yang sudah
   dipensiunkan Polymarket, jadi hanya dicoba kalau Data API gagal).
2. `snapshots`: ambil harga tiap pasar X jam sebelum endDate terjadwal (default 24 jam).
3. `backtest`: uji secara walk-forward. Model dilatih hanya dengan pasar yang hasilnya sudah
   publik sebelum periode uji, lalu memprediksi periode berikutnya, jadi tidak ada bocoran
   masa depan. Setelah itu trading disimulasikan dengan fee, slippage, margin, dan ¼ Kelly.

**Aturan masuk posisi.** Untuk setiap pasar, kedua sisi dinilai:

- Beli YES: edge = P_model − (harga YES + slippage + fee)
- Beli NO: edge = (1 − P_model) − (harga NO + slippage + fee)

Bot masuk hanya kalau edge terbaik lebih besar dari margin (default 2¢). Fee taker per share
= rate × (p × (1 − p))^eksponen, rumus yang sama dengan klien resmi Polymarket: paling mahal
di harga 50¢, hampir nol di dekat 1¢/99¢. `rate` dan `eksponen` diambil dari jadwal fee
tiap pasar (lihat bagian Fee).

**Ukuran posisi (¼ Kelly).** Untuk kontrak seharga c (termasuk fee) yang membayar $1 dengan
peluang p, Kelly penuh adalah f* = (p − c) / (1 − c). probbot memakai ¼ × f*, dengan batas
maks 5% modal per posisi dan maks 50% modal terkunci di posisi yang masih terbuka.

**Model yang tersedia**

| Model | Isi |
|---|---|
| `market` | Kontrol: menyalin harga pasar. Hasilnya harus 0 trade. |
| `recalib` (default) | Regresi logistik P = σ(a + b·logit(harga)). Mendeteksi bias sistematis, misalnya longshot yang kemahalan. Kalau datanya sedikit, model ditarik ke arah "percaya harga pasar". |
| `binned` | Harga + rata-rata bias historis per rentang harga, dengan shrinkage. |
| `column:<nama>` | Probabilitas dari model kamu sendiri (lihat di bawah). |

`recalib` adalah baseline. Model buatanmu sendiri (cuaca, data ekonomi, dll.) baru berguna
kalau bisa mengalahkannya.

**Kapan disebut LULUS.** Ketiga syarat ini harus terpenuhi:

1. Minimal 100 trade.
2. Model lebih akurat dari harga pasar: batas atas CI 95% selisih Brier di bawah 0.
3. Batas bawah CI 95% profit per $1 yang dipertaruhkan di atas 0.

CI dihitung dengan bootstrap per event, karena outcome dalam satu event saling terkait.

### Jalankan di VPS, kendalikan dari HP (Termux)

Panduan langkah demi langkah ada di [PANDUAN_VPS_TERMUX.md](PANDUAN_VPS_TERMUX.md):
memasang di VPS Ubuntu, mengganti password, kunci SSH, dan membuat perintah `bot` di
Termux. Tampilan terminalnya dirancang untuk layar HP tegak.

### Instalasi lokal

Butuh Python 3.10+.

```bash
pip install -r requirements.txt
```

Di VPS Ubuntu, cukup jalankan `bash scripts/setup_vps.sh`. Skrip itu memasang semuanya
dan membuat perintah `probbot`.

### Pemakaian

Cara termudah adalah lewat menu interaktif:

```bash
python -m probbot        # di VPS setelah setup: cukup ketik probbot
```

| Perintah | Fungsi |
|---|---|
| `menu` | menu interaktif (default kalau tanpa perintah) |
| `demo` | uji mesin dengan data SINTETIS, 3 skenario (`--lengkap` untuk laporan penuh) |
| `cek` | panggil API Polymarket sungguhan dengan parameter yang sama seperti riset, lalu tampilkan ✓/!/✗ per bagian |
| `jalan` | unduh data + backtest semua model di latar belakang (`--pantau` untuk langsung memantau) |
| `pantau` | dashboard live (`--terus` = tidak pernah keluar, ikut menampilkan riset berikutnya) |
| `jadwal on\|off` | riset otomatis tiap hari lewat cron di VPS (`--jam 03:00`, waktu WIB) |
| `status` | ringkasan status proses |
| `hasil [nama]` | daftar hasil, atau detail satu hasil |
| `stop` | hentikan proses latar belakang |
| `update` | ambil versi terbaru dari GitHub |

`jalan` berjalan di latar belakang dengan log di `logs/`, jadi tetap jalan walaupun
koneksi SSH putus. Langkah pertamanya adalah `cek`: kalau API tidak menjawab atau datanya
tidak cocok (misalnya token YES tertukar), riset dihentikan sebelum mengunduh.
Default-nya: pasar yang berakhir sejak 2025-06-01 sampai kemarin, maksimal 3000 pasar
dengan volume minimal $10.000, horizon 24 dan 72 jam, model `recalib` dan `binned`.
Hasilnya tersimpan di `results/<model>_<horizon>h/`.

**Langkah manual**, kalau mau mengatur sendiri:

```bash
# 1. unduh data (butuh akses ke gamma-api, data-api, dan clob.polymarket.com)
python -m probbot fetch --since 2025-06-01 --until 2026-11-30 --out data

# 2. snapshot 24 jam sebelum endDate
python -m probbot snapshots --data data --horizon-hours 24

# 3. backtest
python -m probbot backtest --snapshots data/snapshots_24h.csv --model recalib --out results/recalib_24h
```

Coba juga horizon lain (`--horizon-hours 72` atau `168`) dan model `binned`. Setiap hasil
tersimpan di foldernya sendiri: `laporan.txt`, `trades.csv`, `predictions.csv`,
`equity.csv`, dan `ringkasan.json`. Semua opsi bisa dilihat dengan
`python -m probbot <perintah> --help`.

### Membaca laporan

- **Brier**: rata-rata (prediksi − hasil)². Makin kecil makin akurat. Model harus lebih kecil
  dari harga pasar.
- **Tabel kalibrasi**: per rentang harga, berisi harga rata-rata, prediksi model, dan seberapa
  sering YES benar-benar terjadi. Kalau kolom "model" lebih dekat ke "nyata" daripada kolom
  "pasar", modelnya menangkap sesuatu.
- **Profit per $1 yang dipertaruhkan**: ukuran utama. Lihat batas bawah CI-nya, bukan angka
  tengahnya.
- **Max drawdown**: penurunan modal terdalam. Bahkan dengan ¼ Kelly, modal bisa turun 30%
  lebih.

### Memakai model sendiri

Tambahkan kolom probabilitas (0–1) ke file snapshot, misalnya `p_cuaca`, lalu jalankan:

```bash
python -m probbot backtest --snapshots data/snapshots_24h.csv --model column:p_cuaca
```

Nilainya hanya boleh memakai informasi yang tersedia **pada saat `snapshot_ts`**. Sel yang
kosong berarti tidak trade.

### Fee

Setiap pasar di Gamma membawa `feesEnabled` dan `feeSchedule = {rate, exponent, takerOnly,
rebateRate}`. Backtest memakai jadwal resmi itu untuk pasar yang fee-nya aktif, dengan rumus
resmi di atas. Laporan menulis berapa snapshot yang memakai fee resmi dan berapa yang memakai
cadangan.

Pasar yang fee-nya nonaktif atau tidak punya info fee diberi **fee cadangan** yang sengaja
konservatif: rate 0,05 dengan eksponen 1 untuk semua kategori, geopolitik 0. Alasannya, pasar
lama dulu bebas fee, sedangkan pasar baru sejenis bisa kena fee, dan trading ke depan akan kena
fee yang berlaku sekarang. Salin `fees.example.json` menjadi `fees.json` untuk mengubah
cadangan ini (`default`, `exponent`, `categories`). Perintah `jalan` otomatis memakai
`fees.json` di folder repo kalau file itu ada.

### Keterbatasan

- Kode unduh data dicocokkan dengan sumber SDK resmi Polymarket, tapi **belum dites live**
  karena environment pengembangan memblokir host Polymarket. Karena itu jalankan `cek` dulu
  di VPS, dan periksa ringkasan "dilewati" yang dicetak saat `fetch` dan `snapshots`.
- Koefisien fee cadangan per kategori belum terverifikasi dari docs resmi. Jadwal fee resmi
  per pasar dari Gamma dipakai bila tersedia.
- Harga dari `prices-history` adalah harga transaksi atau harga tengah, bukan harga ask.
  Spread diwakili oleh `--slippage`.
- Kalau resolusi per jam tidak tersedia untuk pasar lama, server memberi titik yang lebih
  jarang. Harga snapshot pasar itu jadi lebih tua (paling lama 12 jam; yang lebih basi
  dibuang). Log `fetch` mencatat berapa pasar yang resolusinya lebih kasar.
- Pasar dengan banyak outcome (misalnya "siapa juaranya") diperlakukan sebagai beberapa
  pasar biner terpisah, padahal outcome-nya saling terkait.
- Lulus backtest belum berarti pasti untung. Langkah berikutnya tetap paper trading.

### Tes

```bash
python -m pytest
```
