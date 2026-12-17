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
2. `snapshots`: ambil harga tiap pasar X jam sebelum endDate terjadwal (default 24 jam).
3. `backtest`: uji secara walk-forward. Model dilatih hanya dengan pasar yang hasilnya sudah
   publik sebelum periode uji, lalu memprediksi periode berikutnya, jadi tidak ada bocoran
   masa depan. Setelah itu trading disimulasikan dengan fee, slippage, margin, dan ¼ Kelly.

**Aturan masuk posisi.** Untuk setiap pasar, kedua sisi dinilai:

- Beli YES: edge = P_model − (harga YES + slippage + fee)
- Beli NO: edge = (1 − P_model) − (harga NO + slippage + fee)

Bot masuk hanya kalau edge terbaik lebih besar dari margin (default 2¢). Fee taker per share
= feeRate × p × (1 − p): paling mahal di harga 50¢, hampir nol di dekat 1¢/99¢.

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

### Instalasi

Butuh Python 3.10+.

```bash
pip install -r requirements.txt
```

### Pemakaian

```bash
# 0. (opsional) cek mesin backtest dengan data SINTETIS, bukan bukti strategi
python -m probbot demo

# 1. unduh data (butuh akses ke gamma-api.polymarket.com dan clob.polymarket.com)
python -m probbot fetch --since 2025-06-01 --until 2026-11-30 --out data

# 2. snapshot 24 jam sebelum endDate
python -m probbot snapshots --data data --horizon-hours 24

# 3. backtest
python -m probbot backtest --snapshots data/snapshots_24h.csv --model recalib --out results/recalib_24h
```

Coba juga horizon lain (`--horizon-hours 72` atau `168`) dan model `binned`. Hasilnya
tersimpan di folder `--out`: `laporan.txt`, `trades.csv`, `predictions.csv`, `equity.csv`,
dan `ringkasan.json`. Semua opsi bisa dilihat dengan `python -m probbot <perintah> --help`.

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

Default-nya sengaja konservatif: 0,05 untuk semua kategori, geopolitik 0. Salin
`fees.example.json`, sesuaikan dengan docs resmi, lalu pakai dengan `--fees fees.json`.
Backtest menerapkan jadwal fee **sekarang** ke data lama (dulu fee lebih rendah atau nol).
Ini disengaja, karena trading ke depan akan kena fee yang sekarang.

### Keterbatasan

- Perintah `fetch` ditulis berdasarkan format API publik Polymarket per pertengahan 2025 dan
  **belum dites live**, karena environment pengembangan memblokir host Polymarket. Periksa
  ringkasan "dilewati" yang dicetak saat `fetch` dan `snapshots`.
- Koefisien fee per kategori belum terverifikasi dari docs resmi.
- Harga dari `prices-history` adalah harga transaksi atau harga tengah, bukan harga ask.
  Spread diwakili oleh `--slippage`.
- Pasar dengan banyak outcome (misalnya "siapa juaranya") diperlakukan sebagai beberapa
  pasar biner terpisah, padahal outcome-nya saling terkait.
- Lulus backtest belum berarti pasti untung. Langkah berikutnya tetap paper trading.

### Tes

```bash
python -m pytest
```
