# Bot Kalshi BTC 15 Menit

Bot otomatis untuk pasar `KXBTC15M` di Kalshi. Memantau harga, menghitung
peluang UP/DOWN, belajar dari setiap hasil, dan (kalau diizinkan) membeli
sendiri.

## Baca dulu: hasil uji

Diuji pada **4.177 pasar nyata** (10 Nov – 26 Des 2026), tiap pasar ditebak
sebelum hasilnya dilihat:

| | Kesalahan tebakan (kecil = bagus) |
|---|---|
| Harga pasar Kalshi | 0,4683 |
| Model saja | 0,4722 |
| Bot (pasar + model + belajar) | 0,4680 |

Bot **setara** pasar, belum terbukti lebih pintar (t = 1,2; butuh > 2).

- Syarat masuk bawaan: hanya 2 transaksi (keduanya kalah), terlalu sedikit untuk
  disimpulkan.
- Syarat dilonggarkan (`MIN_EDGE=0`, `DOUBT=0`): 2.601 transaksi, rata-rata
  **rugi** 0,23 sen per kontrak setelah biaya.

Jadi **tidak ada dasar untuk menjanjikan laba $100–500 per hari**. Karena itu
uang asli dikunci "gerbang bukti".

## Pasang di VPS (Ubuntu 24.04)

```bash
apt-get install -y git
git clone -b claude/youthful-dijkstra-igzljs https://github.com/ricko130911/Airdrop.git
bash Airdrop/kalshi-bot/install.sh
```

Bot langsung berjalan dalam mode simulasi dan hidup lagi sendiri setelah
reboot.

| Perintah | Guna |
|---|---|
| `kbot` | dasbor langsung |
| `kbot status` | ringkasan sekali |
| `kbot cek` | tes koneksi, API key, saldo |
| `kbot log` | log berjalan |
| `kbot henti` / `mulai` / `ulang` | kontrol bot |
| `kbot latih` | uji & latih ulang dari riwayat (±20 menit) |

## Cara kerja

1. **Harga.** Pasar selesai pada rata-rata BRTI 60 detik terakhir. Bot memakai
   Coinbase per 2 detik, dikoreksi dengan data BRTI publik dari Kalshi.
2. **Model.** Menghitung peluang dari jarak ke target, sisa waktu, dan
   volatilitas saat ini.
3. **Belajar.** Tebakan awal = harga pasar. Setelah tiap pasar selesai, bobot
   digeser ke arah yang terbukti benar. `seed.json` berisi bekal 4.177 pasar.
4. **Masuk.** Hanya jika untung harapan setelah biaya dan keraguan
   >= `MIN_EDGE`. Maksimum satu posisi per pasar, ditahan sampai selesai.
   Wajar kalau bot diam berhari-hari.

## Uang asli

1. Buat API key di kalshi.com/account/profile, simpan kunci privat di
   `/root/kalshi.key`, lalu `chmod 600 /root/kalshi.key`.
2. Isi `KEY_ID` dan `MODE=live` di `.env`, lalu `kbot ulang` dan `kbot cek`.

Meski `MODE=live`, order asli baru dikirim setelah gerbang terbuka: minimal
100 sinyal di harga nyata, untung, dan t >= 2,5. Gerbang menutup lagi otomatis
kalau 100 sinyal terakhir merugi. Batas bawaan: $10 atau 2% saldo per pasar,
berhenti saat rugi $30 per hari (hari UTC).

Saldo Kalshi terbagi per *shard*. Kalau `kbot cek` menunjukkan saldo BTC 15
menit $0, pindahkan saldo dulu.

Periksa sendiri apakah Kalshi boleh Anda pakai menurut hukum setempat dan
perjanjian anggota Kalshi. Jangan pakai uang yang tidak siap hilang.

## Belum teruji

Pengiriman order uang asli hanya diuji dengan server tiruan sesuai dokumentasi
API Kalshi, belum dengan akun sungguhan.

## Pengembang

`python -m pytest` menjalankan tes.
