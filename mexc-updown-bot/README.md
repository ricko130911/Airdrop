# Bot Up/Down BTC 5 Menit (MEXC Prediction Markets)

Bot ini menghitung peluang **UP** dan **DOWN** tiap ronde 5 menit, lalu memberi tahu
harga beli maksimum yang masih masuk akal setelah biaya. Setiap keputusan dicatat
sebagai simulasi, jadi kamu bisa menilai botnya sebelum memakai uang sungguhan.

**Bot tidak memasang order.** Order kamu tekan sendiri di aplikasi MEXC
([alasannya](#kenapa-tidak-pasang-order-otomatis)).

Tidak butuh akun, API key, atau `pip install`. Cukup Python 3.11 ke atas.

## Pasang di Termux

```bash
pkg update -y && pkg install -y python git
git clone https://github.com/ricko130911/Airdrop
cd Airdrop/mexc-updown-bot
python bot.py
```

Di VPS Ubuntu, jalankan di dalam `tmux` supaya tetap hidup saat Termux ditutup:

```bash
apt install -y git tmux
git clone https://github.com/ricko130911/Airdrop
cd Airdrop/mexc-updown-bot
tmux -u new -A -s updown python3 bot.py
```

Keluar tanpa mematikan bot: `Ctrl+B` lalu `D`. Membuka lagi: `tmux -u attach -t updown`.

## Cara pakai

1. Buka MEXC dan Termux berdampingan (split screen).
2. HP bergetar saat peluang satu sisi mencapai 75%. Lihat kolom **beli maks**.
3. Kalau harga di MEXC **sama atau lebih murah** dari beli maks, itu layak dibeli.
   Kalau lebih mahal, lewati ronde itu.
4. Ketik harga yang kamu lihat, misalnya `58.6 43` (UP lalu DOWN), lalu Enter. Bot
   menjawab beli atau jangan, berapa share, dan mencatatnya sebagai simulasi.

| Ketik | Arti |
|---|---|
| `58.6 43` | UP 58.6¢, DOWN 43¢ |
| `58.6` | UP saja |
| `d43` | DOWN saja |
| `q` | keluar |

Pakai **Limit Order**, dan batalkan kalau tidak terisi dalam beberapa detik. Order yang
dibiarkan menggantung biasanya terisi justru saat harga berbalik melawanmu.

Kebanyakan ronde jawabannya "jangan beli". Itu normal, karena harga pasar umumnya sudah wajar.

## Membaca layar

- **▲ +$12.08 dari target**: selisih rata-rata 60 detik ke target. Angka inilah yang
  dibandingkan dengan aplikasi MEXC. Harga absolutnya bisa beda puluhan dolar karena
  sumbernya beda (Binance USDT dan Chainlink USD), tetapi selisihnya hampir sama.
- **harga detik ini**: arah yang sedang dituju rata-rata itu.
- **Tepat / harapan**: seberapa sering bot benar, dan seberapa sering seharusnya benar.
  Kalau "tepat" jauh di bawah "harapan" setelah 100 ronde lebih, berhenti memakainya.

## Telegram (opsional)

```bash
cp config.example.env config.env
nano config.env      # isi TELEGRAM_TOKEN dan TELEGRAM_CHAT_ID
```

Untuk jalan tanpa layar di VPS: `nohup python3 bot.py --polos > bot.log &`

Semua pengaturan lain (modal, biaya, margin, batas rugi) ada di berkas yang sama.
Catatan simulasi tersimpan di `data/transaksi.csv` dan `data/ronde.csv`.

## Cara bot menghitung

UP menang bila rata-rata harga 60 detik terakhir (TWAP) sama dengan atau di atas
rata-rata 60 detik sebelum ronde dimulai. Bot memakai harga sekarang, volatilitas, sisa
waktu, dan bagian rata-rata yang sudah terkunci di menit terakhir. Momentum dan order
flow sudah dicoba dan tidak menambah ketepatan, jadi tidak dipakai.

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

Ulangi sendiri: `python backtest.py --hari 12 --sampai 2026-12-24`

**Ini bukan bukti untung.** Yang teruji adalah kejujuran peluangnya. Harga Up/Down MEXC
di masa lalu tidak tersedia, jadi laba tidak bisa diuji mundur. Pasar juga melihat harga
BTC yang sama, sehingga harga murah jarang muncul.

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

- Hasil di bot dihitung dari harga Binance (atau MEXC spot bila Binance tidak bisa
  dijangkau), bukan Chainlink. Pada ronde yang selisih akhirnya hanya beberapa dolar,
  hasil resmi MEXC bisa berbeda.
- Biaya taker bawaan 2,5% adalah angka hati-hati.
  [Panduan MEXC](https://www.mexc.com/learn/article/what-is-mexc-prediction-markets-a-beginners-guide/1)
  (3 Des 2026) menyebut sedang ada promo biaya 0%. Cek tarif di halaman order, lalu isi
  `BIAYA_TAKER` sesuai yang tampil.
- Market 5 menit berisiko tinggi. Mulai dari simulasi, dan jangan pakai uang yang tidak
  siap hilang.

## Untuk pengembang

```bash
python -m unittest discover tests     # tes
python backtest.py --hari 7           # uji model dengan data asli
```
