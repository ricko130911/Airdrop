# Airdrop: Bot Sinyal BTC Naik/Turun 5 Menit

Bot ini untuk market prediksi **"BTC Naik atau Turun dalam 5 menit"** (Binance). Di detik-detik
terakhir setiap ronde, bot menghitung peluang harga akhir BTC berada di atas atau di bawah
**"Harga yang Perlu Dikalahkan"**. Jika peluang satu sisi sangat tinggi, bot memberi sinyal
**TEMBAK NAIK** atau **TEMBAK TURUN** (bunyi bel, bisa juga dikirim ke Telegram).

> **Penting, baca dulu:** tidak ada bot yang bisa *pasti* menang. Harga BTC bisa melompat $50
> atau lebih dalam 20 detik. Bot ini hanya memilih momen dengan peluang terbaik, dan dalam
> backtest pun tetap ada kekalahan. Lihat bagian [Hasil backtest](#hasil-backtest-data-asli-binance).

## Cara kerja

1. **Target ronde = harga spot BTCUSDT Binance.** Ronde dibagi tiap 5 menit sesuai jam (12:45,
   12:50, ...). "Harga yang Perlu Dikalahkan" adalah harga transaksi terakhir BTCUSDT tepat
   sebelum ronde dimulai. Ini sudah dicocokkan dengan screenshot aplikasi: ronde 12:45–12:50 WIB
   tanggal 2026-12-02 bertarget **$60,055.86**, sama persis dengan data Binance
   (`python -m btc5m_bot cek --zona +7 --mulai "2026-12-02 12:45"`).
2. **Volatilitas real-time.** Bot mengukur seberapa liar harga bergerak per detik dengan dua
   rata-rata bergerak, cepat (±1 menit) dan lambat (±15 menit), lalu memakai yang **lebih besar**.
   Jadi bot otomatis lebih hati-hati saat pasar mendadak liar.
3. **Peluang dengan "ekor tebal".** Jarak harga ke target dibandingkan dengan gerak wajar yang
   masih mungkin terjadi di sisa waktu. Peluang dihitung dengan distribusi Student-t (df=4),
   bukan distribusi normal, karena BTC sering melompat lebih jauh dari perkiraan normal.
   Di backtest, model normal pernah kalah pada sinyal berpeluang ">99.9%", sedangkan model ekor
   tebal tidak.
4. **Aturan tembak.** Saat sisa waktu 20 sampai 3 detik, jika peluang sisi terkuat ≥ 97%, bot
   memberi sinyal **sekali** per ronde. Bot juga menampilkan **harga maksimal yang layak** dibayar.

## Hasil backtest (data asli Binance)

Data 1 detik BTCUSDT, 864 ronde (29 Nov 13:00 s/d 2 Des 13:00 WIB, 2026), setelan bawaan:

| | Hasil |
|---|---|
| Sinyal | 767 dari 864 ronde (88.8%) |
| Menang / Kalah | **763 / 4** (win rate 99.48%) |
| Rata-rata saat tembak | sisa 17.3 detik, peluang model 98.86% |
| **Harga impas** | **99.48%** |

Untung/rugi per $1 modal, tergantung peluang yang tertera di app untuk sisi yang ditembak:

| Peluang di app | 80% | 90% | 95% | 97% | 98% | 99% |
|---|---|---|---|---|---|---|
| Hasil per $1 | +24.4% | +10.5% | +4.7% | +2.6% | +1.5% | +0.5% |

Keempat kekalahan semuanya terjadi saat harga berjarak sekitar $45–55 dari target lalu berbalik
dalam 5–20 detik terakhir.

**Artinya:** strategi ini hanya menguntungkan jika aplikasi menjual sisi yang menang dengan harga
**di bawah** peluang sebenarnya. Kalau app sudah menunjukkan 99% untuk sisi itu, untungnya hampir
nol, dan satu kekalahan menghapus hasil ±99 kemenangan. Bot memberi tahu batas harga ini setiap
kali sinyal muncul.

Data aplikasi (peluang yang ditawarkan saat itu) tidak tersedia secara publik, jadi backtest
**tidak bisa** menghitung profit nyata. Cara mengukurnya: jalankan mode live, catat harga yang
Anda dapat di app, lalu bandingkan dengan jurnal sinyal.

## Instalasi

Butuh Python 3.10+.

**PC / laptop / VPS:**

```bash
git clone https://github.com/ricko130911/Airdrop.git
cd Airdrop
pip install -r requirements.txt
```

**HP Android (Termux):**

```bash
pkg install python git
git clone https://github.com/ricko130911/Airdrop.git
cd Airdrop
pip install -r requirements.txt
```

## Pemakaian

### 1. Mode live (sinyal saat ronde berjalan)

```bash
python -m btc5m_bot live --zona +7
```

Contoh tampilan:

```
--- Ronde 13:00:00 - 13:05:00 ---
Harga yang perlu dikalahkan: $59,921.15
13:02:44 sisa 02:16 | BTC 59,904.67 | target 59,921.15 (-16.48) | gerak wajar ±$33 | Naik 25.9% Turun 74.1%
...
################################################################
>>> TEMBAK TURUN   (sisa 00:18)
    Peluang menang model : 98.70%
    Harga BTC / target   : 59,870.10 / 59,921.15 (-51.05)
    Beli TURUN hanya jika peluangnya di app <= 97.7%
################################################################
Hasil ronde 13:00:00-13:05:00: akhir 59,866.02 vs target 59,921.15 -> TURUN | sinyal TURUN -> MENANG
```

(Contoh sinyal di atas ilustrasi; angka berubah setiap ronde.)

Cara memakai sinyal:

1. Buka market di app, pilih ronde yang sedang berjalan, dan siapkan jumlah USDT.
2. Saat muncul **TEMBAK TURUN**, lihat persentase **Turun** di app.
3. Beli hanya jika persentase di app **≤ batas** yang ditulis bot. Jika lebih tinggi, lewati.

Semua sinyal dan hasilnya dicatat di `data/jurnal_sinyal.csv`.

### 2. Backtest (uji di data historis)

```bash
python -m btc5m_bot backtest --hari 7 --zona +7
```

Laporan berisi tabel kalibrasi (apakah peluang model sesuai kenyataan), jumlah menang/kalah,
harga impas, dan daftar kekalahan. Data disimpan di `data/cache/` supaya backtest berikutnya
lebih cepat.

### 3. Cek target sebuah ronde

```bash
python -m btc5m_bot cek --zona +7 --mulai "2026-12-02 12:45"
```

Gunakan ini untuk memastikan target dan hasil dari bot sama dengan yang tertera di aplikasi.

## Pengaturan

| Opsi | Bawaan | Arti |
|---|---|---|
| `--min-prob` | 0.97 | Peluang minimal untuk tembak. Lebih tinggi = sinyal lebih jarang tapi lebih aman (0.99 → 705 menang / 1 kalah di backtest) |
| `--jendela` | 20 | Mulai cari tembakan saat sisa waktu ≤ N detik |
| `--batas-akhir` | 3 | Jangan tembak bila sisa < N detik (order bisa tidak sempat masuk) |
| `--df` | 4 | Ketebalan ekor model. Lebih kecil = lebih hati-hati. `normal` = tanpa ekor tebal (tidak disarankan) |
| `--fee` | 0 | Biaya dari kemenangan, mis. `0.02` untuk 2% |
| `--margin` | 0.01 | Margin keamanan untuk "harga maksimal yang layak" |
| `--zona` | zona sistem | Zona waktu tampilan, mis. `+7` (WIB), `+8` (WITA), `+9` (WIT) |
| `--rest` | – | Hanya pakai REST polling (bila WebSocket bermasalah) |
| `--telegram` | – | Kirim sinyal ke Telegram |
| `--tanpa-bunyi` | – | Matikan bunyi bel |
| `--jurnal` | `data/jurnal_sinyal.csv` | File catatan sinyal (`""` untuk mematikan) |

Contoh lebih hati-hati, menembak di 10 detik terakhir saja:

```bash
python -m btc5m_bot live --zona +7 --min-prob 0.99 --jendela 10
```

### Notifikasi Telegram

1. Buat bot lewat @BotFather, simpan token-nya.
2. Kirim pesan ke bot Anda, lalu ambil `chat_id` dari
   `https://api.telegram.org/bot<TOKEN>/getUpdates`.
3. Jalankan:

```bash
export TELEGRAM_BOT_TOKEN="isi-token"
export TELEGRAM_CHAT_ID="isi-chat-id"
python -m btc5m_bot live --zona +7 --telegram
```

## Batasan yang perlu diketahui

- **Bot tidak memasang order otomatis.** API resmi untuk market prediksi di Binance belum bisa
  dipastikan bisa diakses pengguna biasa, jadi eksekusi tetap manual di aplikasi. Sinyal muncul
  rata-rata ±17 detik sebelum ronde berakhir supaya masih sempat menekan tombol.
- **Cek "Aturan-aturan" di app.** Bot mengasumsikan hasil ditentukan oleh harga spot BTCUSDT
  Binance pada akhir ronde. Target sudah terbukti cocok. Jika aturan app menyebut sumber harga
  atau cara hitung lain (misalnya rata-rata/TWAP), hasilnya bisa berbeda. Aturan harga akhir
  yang *sama persis* dengan target juga belum diketahui, dan bot menghitungnya sebagai kalah.
- **Biaya dan slippage** di app (misalnya "Otomatis | 10%") mengurangi hasil. Isi `--fee` jika
  Anda tahu besarnya.
- **Hasil masa lalu bukan jaminan.** Jalankan backtest yang lebih panjang (`--hari 14`) dan pantau
  jurnal live sebelum memakai modal besar.
- Ini bukan nasihat keuangan. Market prediksi berisiko seperti taruhan; pakai modal yang siap hilang.

## Pengembangan

```bash
pip install pytest
python -m pytest -q
```

Struktur kode:

- `btc5m_bot/model.py`: estimasi volatilitas dan perhitungan peluang
- `btc5m_bot/strategy.py`: aturan tembak dan harga maksimal yang layak
- `btc5m_bot/binance.py`: data harga Binance (REST + WebSocket)
- `btc5m_bot/live.py`: mode live
- `btc5m_bot/backtest.py`: backtest dan laporan
- `btc5m_bot/cli.py`: perintah `live`, `backtest`, `cek`
