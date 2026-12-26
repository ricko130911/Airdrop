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
| `kbot web` | alamat website |
| `kbot status` | ringkasan sekali |
| `kbot kunci` | pasang API key Kalshi: sambungan jadi lebih cepat |
| `kbot cek` | tes koneksi, API key, saldo, WebSocket |
| `kbot log` | log berjalan |
| `kbot henti` / `mulai` / `ulang` | kontrol bot |
| `kbot perbarui` | ambil versi terbaru |
| `kbot latih` | uji otak bot di riwayat terbaru (lama) |

## Sambungan cepat (WebSocket)

Dengan API key, Kalshi mengirim perubahan begitu terjadi:

| | Tanpa key (REST) | Dengan key (WebSocket) |
|---|---|---|
| Order book | ditanya 5 kali per detik | dikirim tiap ada perubahan |
| Harga resmi | dihitung mundur dari TWAP, telat sampai 18 detik | harga aslinya, 1-5 kali per detik |

1. Buat API key di kalshi.com/account/profile. Izin baca (*read*) sudah cukup.
2. Jalankan `kbot kunci` di VPS, tempel Key ID, lalu tempel seluruh kunci
   privat. Kalau kuncinya berupa file di VPS, ketik saja alamat filenya.

Bot memeriksa kunci itu ke Kalshi, menyimpannya di `/root/kalshi.key` (hanya root
yang bisa membaca), menguji WebSocket, lalu memuat ulang diri. Kunci privat tidak
pernah ditampilkan, dicatat, atau dikirim; yang dikirim hanya tanda tangannya.
**Jangan kirim kunci privat ke siapa pun, termasuk lewat chat.**

Sudah teruji dari VPS ke server Kalshi yang asli: order book cocok 30 dari 30,
harga resmi BTC sama persis, kabar tiba dalam 6 milidetik. `kbot cek` mengulang
uji itu kapan saja.

Isi WebSocket terus dicocokkan dengan REST. Kalau belum cocok, putus, atau diam,
bot memakai REST seperti tanpa key. Statusnya ada di pojok kanan atas website.
Harga resmi mulai dipakai sekitar 1 menit setelah bot menyala, karena rata-rata
60 detiknya harus terkumpul dulu untuk dicocokkan. Di tiap kartu tertulis **harga
resmi** kalau sudah langsung dari Kalshi, atau **perkiraan** kalau belum.
Matikan dengan `STREAM=0` di `.env`, lalu `kbot ulang`.

## Website

Buka `http://IP-VPS:8088` di browser. Tidak perlu kunci.

- **Kartu / Tabel**: harga target, live, TWAP 60 detik, ask UP/DOWN, kedalaman
  order book, peluang dan arah bot untuk tiap pasar.
- **Otak bot**: apa yang dilihat bot, seberapa besar tiap alasan menggeser
  tebakannya, kenapa ia membeli atau tidak, bukti untung, apa saja yang sudah
  dipelajari, dan rapor harian. Ketuk arah bot di kartu untuk langsung ke sini.
- **Grafik**: garis hijau/merah = harga live, putih = TWAP, kuning putus-putus =
  target, blok ungu = 60 detik penentu hasil.
- Hanya untuk melihat; tidak ada tombol order dan tidak ada data rahasia. Tapi
  siapa pun yang tahu alamatnya bisa ikut melihat, termasuk hasil transaksi.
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
Tiap pasar ditebak dulu, baru hasilnya dilihat. Semua angka sudah dipotong
biaya Kalshi. Koin di ronde yang sama dihitung sebagai satu bukti.

- **Uji cepat** (`kbot latih`): harga acuan diperkirakan dari Binance per menit.
- **Uji setia**: meniru yang bot lihat saat berjalan, dari harga resmi Kalshi
  per detik. Ini yang lebih dekat ke kenyataan.

| | Uji cepat | Uji setia |
|---|---|---|
| Ketepatan lawan harga pasar | +680 poin (t = 2,3) | +546 poin (t = 1,9) |
| Semua transaksi simulasi | 1.569 kali, +2,43 sen per kontrak (t = 2,2) | 1.001 kali, +0,85 sen (t = 0,6) |
| 8 koin selain BTC | 1.163 kali, +3,83 sen (t = 3,1) | 631 kali, +2,87 sen (t = 1,8) |
| BTC saja | 406 kali, -1,59 sen (t = -0,8) | 370 kali, -2,60 sen (t = -1,3) |

Di uji setia, $100 menjadi $117 dalam 10 hari terakhir: 5 hari untung, 5 hari
rugi, dan saldo sempat turun 17%.

**Untungnya belum terbukti** (batas bot: t = 3), dan kenyataannya bisa lebih
buruk dari tabel di atas:

- Cara kerja bot dipilih dari 35 lebih percobaan, jadi angkanya cenderung
  terlalu bagus.
- **Untungnya bergantung pada kecepatan.** Dengan data telat 1 detik, sisa
  untung per kontrak di uji cepat turun dari 3,3 menjadi 1,4 sen; telat 2 detik,
  hampir habis. Kedua uji menganggap order selalu terisi seketika. Simulasi
  langsung tidak.
- Pasar bisa berubah kapan saja.

Yang sudah dicoba dan **tidak** dipakai karena tidak terbukti membantu: order
antre (maker), memilih koin/arah dari hasil transaksi sebelumnya, rem otomatis,
batas risiko per ronde, momentum hitungan detik, rumus volatilitas lain,
ketimpangan antrean di order book, dan melatih ulang otak dengan harga resmi per
detik.

Dengan harga resmi seperti dari WebSocket, uji setia yang sama menjadi:

| Harga resmi tiba | Ketepatan lawan harga pasar | Transaksi simulasi |
|---|---|---|
| seketika | +677 poin (t = 2,2) | 1.164 kali, +1,62 sen (t = 1,2) |
| telat 1 detik | +588 poin (t = 2,0) | 0,00 sen |

Rata-rata meleset perkiraan harga turun sepertiga (1,63 menjadi 1,10 per 10.000).
Jadi tebakannya lebih tepat, tapi untungnya **tetap belum terbukti**. Manfaat order
book yang lebih cepat tidak bisa diukur dari riwayat; hanya simulasi langsung yang
bisa menunjukkannya.

**Berapa lama sampai terbukti?** Dengan harga resmi seketika, 10 hari terakhir
berisi 990 transaksi (+1,76 sen, t = 1,1). Kalau untungnya memang sebesar itu dan
tidak berubah, syarat t = 3 baru tercapai setelah sekitar 70 hari simulasi.

## Cara kerja

1. **Harga acuan.** Dengan API key, harga resminya datang langsung. Tanpa key,
   bot menghitungnya mundur dari TWAP 60 detik yang dibuka Kalshi. Binance
   (beberapa kali per detik) dipakai untuk saat-saat sesudah harga resmi terakhir.
2. **Model.** Peluang dari jarak ke target, sisa waktu, dan seberapa liar harga
   biasanya bergerak.
3. **Otak.** Satu otak untuk semua koin kripto. Awalnya = harga pasar, lalu
   bergeser hanya sejauh ada buktinya. Yang ditimbang: ketegasan harga pasar,
   model, momentum, dan arus beli/jual 2 menit di Binance. Harga pasar dihitung
   dari harga yang masih berlaku untuk 20 kontrak; sisa kecil di harga terbaik
   (kadang hanya 0,01 kontrak) tidak dihitung.
4. **Masuk.** Kalau untung harapan setelah biaya >= `MIN_EDGE` (1 sen). Satu
   posisi per pasar, ditahan sampai selesai.

Bot bekerja dan belajar tanpa henti:

| Kapan | Yang terjadi |
|---|---|
| tiap detik | harga, order book, dan selisih Kalshi-Binance diperbarui; peluang semua pasar dihitung ulang (sampai 25 kali per detik) |
| tiap menit | belajar: apakah harga pasar menyusul dugaan bot? |
| tiap 15 menit | belajar dari hasil akhir ronde, dan seberapa jauh harga biasanya bergerak |
| tiap hari | rapor harian; pelajaran lama pelan-pelan memudar (separuh dalam 36 hari) |

## Simulasi $100

Saldo awal diatur `PAPER_BALANCE` di `.env`; kalau diganti lalu `kbot ulang`,
simulasi mulai lagi dari angka itu. Simulasinya dibuat seperti order sungguhan:
begitu bot memutuskan membeli, buku order terbaru diambil lagi dari Kalshi, dan
kalau harganya sudah naik, order dianggap tidak terisi. Tiap posisi maksimal 2%
saldo, jadi dengan $100 sekitar $2 per pasar.

## Uang asli

1. Pasang API key yang boleh membeli (izin baca dan tulis) dengan `kbot kunci`.
2. Isi `MODE=live` di `.env`, lalu `kbot ulang` dan `kbot cek`.

Order asli baru dikirim setelah simulasi **terbukti untung**: minimal 100
transaksi semua koin, t >= 3, dan koin itu sendiri tidak sedang rugi. Izinnya
menutup lagi kalau 100 transaksi terakhir merugi. Batas bawaan: $10 atau 2%
saldo per pasar, dan rugi maksimum $30 per hari untuk semua pasar (dihitung
ulang tiap 00:00 WIB).

Saldo Kalshi terbagi per *shard*. Kalau `kbot cek` menunjukkan $0, pindahkan
saldo dulu. Periksa sendiri apakah Kalshi boleh dipakai menurut hukum setempat.
Jangan pakai uang yang tidak siap hilang.

## Belum teruji

- Order uang asli: baru diuji dengan server tiruan.
- Komoditas, indeks, forex: baru diuji dengan data tiruan, karena bursanya
  tutup saat bot dibuat (akhir pekan).

## Pengembang

`python -m pytest` menjalankan tes.
