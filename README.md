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

### Dua-Sisi: beli UP + DOWN sekaligus (mesin utama, simulasi)

Satu pasang saham (1 UP + 1 DOWN dari pasar yang sama) **selalu dibayar $1**: $1 + $0
kalau salah satu menang, $0,50 + $0,50 kalau hasilnya 50-50. Jadi pasangan yang dibeli di
bawah $1, **termasuk fee**, untungnya pasti apa pun hasilnya. Pasarnya BTC naik/turun 5
menit di Polymarket. Datanya asli, uangnya virtual, dan **tidak ada order yang dikirim**.
Kode ini tidak memakai private key.

Dua akun berjalan berdampingan, masing-masing dengan modal virtual $200:

- **AKUN 1 · TAKER:** membeli UP dan DOWN sekaligus di harga ask, hanya kalau ask UP +
  ask DOWN + fee kedua sisi ≤ **99¢** (untung minimal 1¢ per pasang). Paling banyak 20
  pasang per beli dan 100 per ronde. Kedua order sampai di book setelah jeda yang sama
  dengan order sungguhan, dan terisi dari book saat itu. Kalau satu sisi kurang terisi,
  sisi itu dilengkapi hanya selama pasangannya masih ≤ $1,00.
- **AKUN 2 · MAKER:** memasang bid di kedua sisi, totalnya **97¢** (misalnya UP 48¢ + DOWN
  49¢), tanpa fee karena maker. Bid hanya terisi dari transaksi nyata Polymarket yang
  mencapai harganya, setelah antrean di depannya habis (model yang sama dengan Polybid).
  Kalau baru satu sisi yang terisi, bid sisi itu dicabut, dan bid sisi lawannya dipasang
  di harga yang tetap membuat pasangan ≤ 97¢. Begitu ask sisi lawan + fee sudah membuat
  pasangan ≤ 97¢, sisi itu langsung dibeli. Di 60 detik terakhir semua bid dicabut, dan
  sisi yang kurang hanya dibeli kalau pasangannya ≤ $1,00. Kalau tidak, saham tanpa
  pasangan dibiarkan sampai hasil ronde keluar.

Jujurnya: **ask UP + ask DOWN di bawah $1 itu jarang**. Mesin pencocok Polymarket sendiri
memasangkan order yang bersilangan di kedua sisi, jadi celah seperti itu biasanya cepat
hilang. Wajar kalau AKUN 1 lama tidak membeli. Dashboard menampilkan seberapa jauh total
ask + fee dari batas 99¢, dan laporan mencatat rata-rata serta harga termurahnya. AKUN 2
lebih sering terisi, tapi punya risiko sendiri: kalau hanya satu sisi yang terisi
(biasanya sisi yang sedang kalah), saham tanpa pasangan itu ikut untung-rugi seperti
taruhan biasa. Laporan memisahkan PnL dari pasangan dan PnL dari saham tanpa pasangan.

### Kejar-Balik: strategi lama yang masih bisa dipilih

Pilih dengan `probbot kejar on --strategi kejar-balik` (kembali: `--strategi dua-sisi`,
atau menu **9 → 9**). Statistik kedua strategi disimpan terpisah dan lanjut lagi saat
diganti balik. Kejar-Balik adalah strategi dari skrip flip-sim, ditulis ulang dengan
bug-bugnya diperbaiki, juga dengan dua akun ($200 per akun):

- **AKUN 1 · DASAR:** setiap kali harga BTC menyeberangi patokan sejauh $0,50, akun ini
  membeli sisi yang unggul. Ukurannya naik setiap kali sisi unggul berganti dalam satu
  ronde: 5, 7, 9, … sampai 33 share. Tidak membeli di 10 detik terakhir. Di pasar TWAP,
  60 detik terakhir memakai rata-rata berjalan, bukan harga sesaat.
- **AKUN 2 · PROYEKSI:** baru mulai saat sisa waktu ≤ 3 menit, dan beli pertamanya
  paling mahal 60¢. Di 60 detik terakhir, akun ini hanya membeli kalau proyeksi peluang
  menang ≥ 80%. Batasnya turun ke 65% untuk sisi yang ask-nya tiba-tiba melonjak. Kalau
  kedua sisi melonjak bersamaan, itu dianggap gangguan.

Agar hasilnya sedekat mungkin dengan Polymarket (berlaku untuk kedua strategi):

- **Fee taker** memakai rumus klien resmi Polymarket: rate × (p × (1 − p))^eksponen per
  share. Rate dan eksponennya dibaca dari `feeSchedule` tiap pasar. Pasar tanpa fee
  tidak dikenai fee.
- **Jeda:** order baru masuk book 0,3 detik setelah sinyal, ditambah jeda taker resmi
  pasar itu (`takerDelayMs`).
- **Fill:** beli menyapu ask di order book asli (websocket CLOB) pada saat order masuk.
  Kedalaman yang sudah diambil tidak bisa dipakai lagi selama 3 detik, oleh kedua akun.
  Ukuran di bawah minimum order pasar ditolak.
- **Harga BTC:** stream Chainlink Polymarket dulu. Kalau Chainlink tertinggal, dipakai
  gerak bursa tercepat (Coinbase, Kraken, Bitstamp) dengan selisih yang dipelajari.
  Kalau semua stream mati, dipakai median REST. Harga yang melenceng, beku, atau basi
  dibuang.
- **Patokan:** `priceToBeat` resmi kalau sudah ada. Kalau belum, dipakai estimasi yang
  dikalibrasi dari 12 ronde terakhir.
- **Hasil:** hanya dari hasil resmi Polymarket (Gamma). Kalau dalam 24 jam belum ada
  hasil, uangnya dikembalikan.

```bash
probbot kejar cek        # tes semua sumber data sungguhan dulu (±1 menit)
probbot kejar on         # nyalakan 24 jam + dashboard web (systemd); default Dua-Sisi
probbot kejar on --strategi kejar-balik   # ganti strategi (statistik tetap disimpan)
probbot kejar web        # alamat dashboard web untuk dibuka di browser HP
probbot kejar            # dashboard Termux; Ctrl+C keluar, mesin tetap jalan
probbot kejar laporan    # ringkasan per akun
probbot kejar log        # 30 baris log terakhir
probbot kejar off        # matikan
probbot kejar reset      # mulai baru; data lama disimpan di kejar.lama-*
probbot kejar chainlink  # (opsional) cek key Chainlink Data Streams; tidak disimpan
```

`kejar chainlink` login ke Chainlink Data Streams dengan tanda tangan yang sama seperti
SDK resmi, mengambil harga BTC/USD terbaru, lalu membandingkannya di detik yang sama dengan
stream Chainlink Polymarket. Key diambil dari `CHAINLINK_API_KEY` dan
`CHAINLINK_USER_SECRET`, atau diketik tersembunyi. Key tidak pernah ditulis ke file.
Mesinnya sendiri tidak butuh key ini.

`probbot kejar on --modal 500` mengganti modal per akun (dari awal, lewat `reset`
dulu). `probbot kejar on --port 8090` hanya mengganti port web. `kejar on` mematikan
Polybid supaya RAM 1 GB cukup.

**Dashboard web.** Alamatnya `http://IP_VPS_KAMU:8080/?k=KUNCI`. Perintah
`probbot kejar web` mencetak alamat lengkap itu dengan IP dan kunci yang benar. Isinya:
harga live, patokan, hitung mundur, grafik 5 menit, dua kartu akun (untuk Dua-Sisi: total
ask + fee terhadap batas, saham UP/DOWN, hasil terjamin, dan bid yang terpasang), order
book, riwayat ronde, dan status feed. Semuanya diperbarui tiap detik. Web ini hanya bisa melihat,
tidak bisa mengubah apa pun. Tanpa kunci, halaman terkunci (401). Kalau alamatnya bocor,
`probbot kejar web --token-baru` membuat kunci baru. Port dibuka di ufw otomatis kalau
ufw aktif. Di panel Vultr, firewall-nya perlu mengizinkan TCP 8080.

**Risiko Kejar-Balik.** Ukuran yang terus naik setiap kali sisi unggul berganti mirip
martingale. Di ronde yang bolak-balik berkali-kali, banyak beli kalah dan modal cepat
terkuras. Di demo sintetis, AKUN 1 turun sekitar 15%. Lihat hasilnya selama
berminggu-minggu sebelum menyimpulkan apa pun.

### Polybid 99¢: simulasi live dengan uang virtual (lama)

Simulasi strategi "pasang bid 99¢ di sisi yang unggul menjelang akhir pasar BTC 5 menit".
Semua datanya asli dari Polymarket, uangnya virtual, dan **tidak ada order yang dikirim**:

- **Pasar:** tiap pasar `btc-updown-5m-<waktu mulai>` dibaca dari Gamma: token Up/Down,
  jam mulai dan selesai, aturan resolusi, dan patokan resmi (`priceToBeat`) kalau
  Polymarket sudah mencantumkannya.
- **Order book dan transaksi:** didengarkan dari websocket pasar CLOB. Kalau websocket
  putus, `GET /book` dan Data API `/trades` jadi cadangan.
- **Harga BTC:** dari stream Chainlink Polymarket kalau tersedia. Kalau tidak, dari
  websocket Coinbase atau median REST Coinbase, Kraken, dan Bitstamp. Selisihnya
  terhadap patokan resmi dikalibrasi dari pasar-pasar sebelumnya.
- **Model:** peluang balik dihitung dari margin terhadap patokan, volatilitas, dan sisa
  waktu, memakai ekor tebal (Student-t). Untuk pasar TWAP, rata-rata harga juga dihitung.
- **Pasang dan batal:** bid hanya dipasang di 90 detik terakhir, kalau z ≥ 3, peluang
  balik ≤ 0,5%, tidak ada momentum lawan, dan order tidak memotong ask (post-only).
  Order dibatalkan kalau syaratnya memburuk. Pasang dan batal makan waktu 0,3 detik,
  seperti order sungguhan, jadi fill saat pembatalan masih di jalan tetap dihitung.
- **Fill:** order hanya terisi oleh transaksi nyata di Polymarket. Transaksinya harus
  menjual di harga 99¢ atau lebih rendah, dan share yang sudah antre di 99¢ sebelum
  order kita (antrean harga-waktu) terisi lebih dulu. Transaksi di token lawan dihitung
  sebagai cermin (beli DOWN 1¢ = jual UP 99¢), dan satu transaksi tidak pernah dihitung
  dua kali.
- **Hasil:** pakai hasil resmi Polymarket (Gamma), bukan tebakan bot. Maker tidak kena fee.

```bash
probbot polybid cek    # tes semua sumber data sungguhan dulu (±40 detik)
probbot polybid on     # nyalakan 24 jam (systemd: hidup lagi setelah crash/reboot)
probbot polybid        # dashboard live; Ctrl+C keluar, mesin tetap jalan
probbot polybid log    # 30 baris log terakhir
probbot polybid off    # matikan
probbot polybid reset  # mulai baru; data lama disimpan di polybid.lama-*
```

Pengaturan bisa diubah sebelum menyala pertama kali, misalnya
`probbot polybid on --modal 1000 --share 500 --harga 99`.

Satu order 500 share × 99¢ mengunci $495. Menang memberi +$5, satu kali balik memberi
−$495, jadi impasnya butuh tingkat menang di atas 99%. Dashboard menunjukkan batas bawah
CI 95% tingkat menang. Strategi ini baru terbukti kalau batas bawah itu melewati 99%,
dan itu butuh ratusan fill tanpa satu pun balik.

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
| `kejar …` | simulasi Dua-Sisi (atau Kejar-Balik) + dashboard web neon (lihat di atas) |
| `polybid …` | simulasi Polybid 99¢ (lama) |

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
