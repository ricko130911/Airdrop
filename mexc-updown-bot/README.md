# Bot Up/Down BTC 5 Menit (MEXC Prediction Markets)

Bot memantau harga BTC tiap detik, lalu mengirim **order siap pasang** ke HP: arah
(UP atau DOWN), harga limit, dan jumlah share. Kamu memasangnya di aplikasi MEXC. Begitu
order itu tidak layak lagi, bot mengirim pesan **BATAL**. Hasil dan saldo dicatat otomatis.

```
🔴 BELI DOWN: limit 70.8¢, 5 share
Ronde 08:25-08:30, pasang sebelum 08:29:30
Peluang 77%, bayar paling banyak $3.63

Harga DOWN di MEXC di atas 70.8¢? Jangan dibeli.
```

**Bot tidak menekan Beli.** Order kamu pasang sendiri
([alasannya](#kenapa-tidak-pasang-order-otomatis)). Tidak butuh API key atau login MEXC,
juga tidak butuh `pip install`. Cukup Python 3.11 ke atas.

## Pasang

**1. Buat bot Telegram.** Buka [@BotFather](https://t.me/BotFather), kirim `/newbot`, ikuti
petunjuknya, lalu salin token yang diberikan.

**2. Jalankan di VPS Ubuntu** (disarankan, karena tetap hidup saat HP dikunci):

```bash
apt update && apt install -y git python3
git clone -b claude/gracious-lamport-zkazxe https://github.com/ricko130911/Airdrop
cd Airdrop/mexc-updown-bot
python3 bot.py --telegram
```

Perintah terakhir meminta token tadi, menghubungkan Telegram, lalu mengirim contoh sinyal
untuk mencoba tombolnya. Setelah itu nyalakan botnya:

```bash
nohup python3 bot.py --polos > bot.log 2>&1 &
```

Mematikan: `pkill -f "bot.py --polos"`. Melihat catatannya: `tail bot.log`.

**Atau di Termux**, dengan layar live:

```bash
pkg update -y && pkg install -y python git
git clone -b claude/gracious-lamport-zkazxe https://github.com/ricko130911/Airdrop
cd Airdrop/mexc-updown-bot
python3 bot.py --telegram     # lewati baris ini kalau tidak memakai Telegram
termux-wake-lock
python3 bot.py
```

Tanpa Telegram, buka Termux dan MEXC berdampingan (layar terbagi). HP bergetar saat ada
sinyal, asalkan Termux sedang tampil di layar.

## Cara pakai

1. Buka MEXC di **Prediction Markets > Up/Down > 5 Min > BTC** dan biarkan terbuka.
2. Saat sinyal masuk, bandingkan harga di aplikasi dengan harga limit dari bot.
   - Di atas limit: jangan dibeli.
   - Sama atau di bawah: pilih Up atau Down, **Limit Order**, isi Price dan Shares persis
     seperti di pesan, lalu **Review Order**.
3. Order terisi: ketuk **Sudah terisi**. Bot berhenti mengirim sinyal di ronde itu, lalu
   melaporkan menang atau kalah.
4. Tidak terisi dalam beberapa detik: batalkan. Order yang menggantung biasanya terisi
   justru saat harga berbalik melawanmu.

Patokannya sederhana: **selama belum ada pesan BATAL, harga limit itu masih layak.** Setelah
BATAL, jangan beli, walaupun harganya terlihat murah. Murahnya karena peluangnya memang turun.

Ada sekitar dua sinyal tiap ronde, siang dan malam. Ketuk **Jeda sinyal** kalau mau berhenti
dulu. Kirim pesan apa saja ke bot untuk melihat saldo dan keadaannya. HP dalam mode Jangan
Ganggu tidak berbunyi, jadi izinkan Telegram di pengaturan mode itu.

**Latihan dulu tanpa uang:** ketuk **Sudah terisi** setiap kali harga di aplikasi sama atau
di bawah limit, tanpa memasang ordernya. Lihat saldonya setelah beberapa hari.

Di layar Termux: `b` sudah terisi, `j` jeda atau lanjut, `q` keluar.

## Pengaturan

Buka dengan `nano config.env`, lalu nyalakan ulang botnya. Yang paling penting:

```
MODAL=100         # samakan dengan saldo Prediction Markets kamu
BIAYA_TAKER=2.5   # samakan dengan biaya yang tampil di aplikasi
```

Ukuran order paling besar 5% dari saldo, dan sinyal berhenti sampai besok setelah rugi 10%
dari modal. Dengan saldo di bawah sekitar $20, ukuran amannya tidak sampai 1 share, jadi bot
tidak mengirim sinyal. Semua pengaturan lain ada di `config.example.env`.

Catatan tersimpan di `data/transaksi.csv` dan `data/ronde.csv`. Untuk mulai dari nol, hapus
folder `data`.

## Membaca layar

- **▲ +$12.08 dari target**: selisih rata-rata 60 detik ke target. Angka inilah yang
  dibandingkan dengan aplikasi MEXC. Harga absolutnya bisa beda puluhan dolar karena
  sumbernya beda (Binance USDT dan Chainlink USD), tetapi selisihnya hampir sama.
- **beli maks**: harga tertinggi yang layak saat ini juga, untuk tiap sisi.
- **harga detik ini**: arah yang sedang dituju rata-rata itu.
- **Tepat / harapan**: seberapa sering bot benar, dan seberapa sering seharusnya benar.
  Kalau "tepat" jauh di bawah "harapan" setelah 100 ronde lebih, berhenti memakainya.

## Cara bot menghitung

UP menang bila rata-rata harga 60 detik terakhir (TWAP) sama dengan atau di atas
rata-rata 60 detik sebelum ronde dimulai. Bot memakai harga sekarang, volatilitas, sisa
waktu, dan bagian rata-rata yang sudah terkunci di menit terakhir. Momentum dan order
flow sudah dicoba dan tidak menambah ketepatan, jadi tidak dipakai.

Harga limit = peluang dikurangi jarak aman 4 sen dan biaya. Sinyal dibatalkan saat peluang
turun sampai titik impas harga limit itu.

## Hasil uji

**Rumus target cocok dengan aplikasi MEXC.** Dibandingkan dengan layar aplikasi pada
25 Des 2026, pukul 23:10 ke 23:15 WIB:

| | Perubahan target |
|---|---|
| Aplikasi MEXC | +$63.08 |
| Bot (rata-rata 60 detik) | +$62.47 |
| Kalau memakai harga sesaat | +$46.07 |

**Peluangnya jujur.** Datanya BTC/USDT per detik dari Binance. Parameter dicocokkan pada
21 Nov - 12 Des 2026, lalu diuji pada 3.456 ronde lain (13 - 24 Des 2026).

| Peluang kata bot | Kenyataan |
|---|---|
| 57,5% | 58,1% |
| 67,5% | 67,2% |
| 77,5% | 80,0% |
| 87,6% | 88,1% |
| 96,6% | 97,0% |

| Sisa waktu | Arah benar |
|---|---|
| 240 detik | 68,3% |
| 120 detik | 82,8% |
| 60 detik | 91,0% |
| 20 detik | 98,3% |

**Pesan BATAL memang perlu dituruti.** Aturan sinyalnya diuji pada ronde yang sama:

| 6.866 sinyal | Kata bot | Menang | Titik impas |
|---|---|---|---|
| Saat dikirim | 79,7% | 80,2% | 75,6% |
| Masih berlaku setelah 30 detik | 89,7% | 90,3% | 76,1% |
| Saat dibatalkan | 70,8% | 69,4% | 74,9% |

Titik impas adalah peluang menang yang dibutuhkan supaya tidak rugi bila membeli di harga
limit. Separuh sinyal bertahan 30 detik atau lebih, dan 85% ronde punya sinyal seperti itu.

Ulangi sendiri: `python3 backtest.py --hari 12 --sampai 2026-12-24` (tambahkan `--sinyal`
untuk tabel terakhir).

**Ini bukan bukti untung.** Yang teruji adalah kejujuran peluangnya. Harga Up/Down MEXC
di masa lalu tidak tersedia, jadi laba tidak bisa diuji mundur. Pasar juga melihat harga
BTC yang sama, jadi kemungkinan banyak sinyal harus kamu lewati karena harga di aplikasi
sudah di atas limit. Itu normal.

## Kenapa tidak pasang order otomatis?

- MEXC belum menyediakan API order untuk Prediction Markets (dicek 26 Des 2026 WIB).
  [Dokumentasi API-nya](https://www.mexc.com/api-docs/spot-v3/change-log) mencakup Spot,
  Futures, Broker, P2P, dan CLI. Alat resminya, [mexc-cli](https://github.com/mexcdevelop/mexc-cli)
  0.0.26, punya 309 perintah, tetapi untuk Prediction Markets hanya bisa melihat aset dan
  memindahkan dana.
- [Panduan risk control MEXC](https://www.mexc.com/announcements/article/mexc-risk-control-guideline-17827791524314)
  melarang order lewat skrip atau bot tanpa izin (5.2.1) dan mencari endpoint tersembunyi
  (5.2.3). Akun yang melanggar bisa dibekukan sampai 180 hari atau lebih, bahkan ditutup.

Kalau MEXC membuka API resmi untuk produk ini, pemasangan order bisa ditambahkan.

## Batasan

- Pesan BATAL hanya sampai kalau bot dan HP sama-sama tersambung internet. Kalau ragu,
  jangan pasang order.
- Hasil di bot dihitung dari harga Binance (atau MEXC spot bila Binance tidak bisa
  dijangkau), bukan Chainlink. Pada ronde yang selisih akhirnya hanya beberapa dolar,
  hasil resmi MEXC bisa berbeda. Bot memberi tahu kalau selisihnya setipis itu.
- Bot mencatat harga beli sebesar harga limit. Kalau ordermu terisi lebih murah, saldo
  aslinya sedikit lebih baik daripada catatan bot.
- Biaya taker bawaan 2,5% adalah angka hati-hati.
  [Panduan MEXC](https://www.mexc.com/learn/article/what-is-mexc-prediction-markets-a-beginners-guide/1)
  (3 Des 2026) menyebut sedang ada promo biaya 0%. Cek tarif di halaman order, lalu isi
  `BIAYA_TAKER` sesuai yang tampil.
- Market 5 menit berisiko tinggi. Mulai dari latihan, dan jangan pakai uang yang tidak
  siap hilang.

## Untuk pengembang

```bash
python3 -m unittest discover tests     # tes
python3 backtest.py --hari 7           # uji model dengan data asli
python3 backtest.py --hari 1 --sinyal  # uji sinyal dan pembatalannya
```
