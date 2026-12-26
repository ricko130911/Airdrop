# KBOT: Bot Kalshi 15 Menit

Memantau **semua** pasar 15 menit di Kalshi sekaligus, menghitung peluang
UP/DOWN, belajar dari setiap hasil, dan (kalau diizinkan) membeli sendiri.

- **Kripto** (24 jam): BTC, ETH, SOL, XRP, DOGE, BNB, HYPE, ZEC, NEAR
- **Komoditas, indeks, forex** (hanya saat jam bursa): emas, perak, minyak,
  gas, S&P 500, Nasdaq, USD/JPY, dan lainnya
- **Lomba koin**: hanya ditampilkan, tidak diperdagangkan

Seri baru di Kalshi ditemukan otomatis setiap kali bot dimulai.

## Pasang / perbarui di VPS (Ubuntu 24.04)

```bash
apt-get install -y git
cd ~ && { [ -d Airdrop ] || git clone -b claude/youthful-dijkstra-igzljs https://github.com/ricko130911/Airdrop.git; }
cd ~/Airdrop && git checkout -q -- . && git pull --ff-only && bash kalshi-bot/install.sh
```

| Perintah | Guna |
|---|---|
| `kbot` | dasbor langsung |
| `kbot web` | tautan website |
| `kbot status` | ringkasan sekali |
| `kbot cek` | tes koneksi, API key, saldo |
| `kbot log` | log berjalan |
| `kbot henti` / `mulai` / `ulang` | kontrol bot |
| `kbot perbarui` | ambil versi terbaru |
| `kbot latih` | uji & latih ulang dari riwayat (lama) |

## Website

Ketik `kbot web` di VPS, lalu buka tautannya di browser HP. Setelah dibuka
sekali, browser itu ingat; berikutnya cukup `http://IP-VPS:8088`.

- **Kartu / Tabel**: harga target, live, TWAP 60 detik, ask UP/DOWN, kedalaman
  order book, peluang dan arah bot untuk tiap pasar.
- **Grafik**: garis hijau/merah = harga live, putih = TWAP, kuning putus-putus =
  target, blok ungu = 60 detik penentu hasil.
- Garis putih di batang peluang = peluang menurut pasar.
- Hanya untuk melihat; tidak ada tombol order. Jangan bagikan tautan `?k=...`,
  karena siapa pun yang memilikinya bisa melihat. Sambungannya HTTP biasa,
  belum terenkripsi.
- Matikan dengan `WEB_PORT=0` di `.env`, lalu `kbot ulang`.
- Tidak bisa dibuka? Izinkan TCP 8088 di firewall panel Vultr, kalau dipakai.

## Membaca dasbor terminal

| Kolom | Arti |
|---|---|
| TARGET | target resmi Kalshi, presisi penuh |
| TWAP60s | rata-rata 60 detik terakhir; penentu hasil pasar kripto |
| UP / DOWN | harga beli (ask) sekarang |
| BOT | peluang UP menurut bot (%); oranye = bot sudah masuk |

▲ hijau: TWAP di atas target. ▼ merah: di bawah. Untuk komoditas, indeks, dan
forex, kolom TWAP60s berisi harga terakhir, karena pasar itu selesai di harga
penutupan. Putar HP ke lanskap (87+ kolom) untuk kolom harga, selisih, peluang
pasar, model, dan edge.

## Hasil uji

Diuji 26 Des 2026 pada 11.903 pasar nyata (BTC 45 hari, 8 koin lain 10 hari).
Tiap pasar ditebak sebelum hasilnya dilihat.

- **Ketepatan:** setara harga pasar. Satu dari 9 koin (NEAR) sedikit lebih baik
  (t = 2,3), tapi dari 9 uji, satu seperti ini wajar muncul karena kebetulan.
- **Transaksi dengan syarat bawaan:** 0. Tidak ada peluang yang cukup besar
  untuk menutup biaya dan keraguan.
- **Syarat dilonggarkan** (`MIN_EDGE=0`, `DOUBT=0`): BTC rugi 0,54 sen per
  kontrak dari 2.227 transaksi; koin lain naik-turun di sekitar nol.
- **Menit terakhir** (275 pasar, data per detik): juga tidak ada keunggulan.

Jadi **belum ada dasar untuk menjanjikan laba harian**. Karena itu uang asli
dikunci sampai terbukti.

## Cara kerja

1. **Harga acuan.** Kalshi membuka TWAP 60 detik per detik. Bot menghitung
   mundur harga acuan per detik dari situ, lalu memakai Binance (2x per detik)
   untuk detik-detik terbaru.
2. **Model.** Peluang dari jarak ke target, sisa waktu, dan volatilitas.
3. **Belajar.** Tiap pasar punya otak sendiri. Awalnya = harga pasar; bobot
   bergeser hanya kalau hasil nyata membuktikan pasar salah.
4. **Masuk.** Hanya jika untung harapan setelah biaya dan keraguan
   >= `MIN_EDGE`. Satu posisi per pasar, ditahan sampai selesai. Wajar kalau
   bot diam lama.

## Uang asli

1. Buat API key di kalshi.com/account/profile, simpan kunci privat di
   `/root/kalshi.key`, lalu `chmod 600 /root/kalshi.key`.
2. Isi `KEY_ID` dan `MODE=live` di `.env`, lalu `kbot ulang` dan `kbot cek`.

Order asli baru dikirim setelah gerbang **pasar itu** terbuka: minimal 100
sinyal di harga nyata, untung, dan t >= 3. Gerbang menutup lagi kalau 100
sinyal terakhir merugi. Batas bawaan: $10 atau 2% saldo per pasar, dan rugi
maksimum $30 per hari untuk semua pasar (reset 07:00 WIB).

Saldo Kalshi terbagi per *shard*. Kalau `kbot cek` menunjukkan $0, pindahkan
saldo dulu. Periksa sendiri apakah Kalshi boleh dipakai menurut hukum setempat.
Jangan pakai uang yang tidak siap hilang.

## Belum teruji

- Order uang asli: baru diuji dengan server tiruan.
- Komoditas, indeks, forex: baru diuji dengan data tiruan, karena bursanya
  tutup saat bot dibuat (akhir pekan).

## Pengembang

`python -m pytest` menjalankan tes.
