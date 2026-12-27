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
| `kbot saldo` | saldo asli Anda di Kalshi |
| `kbot kunci` | pasang API key Kalshi: sambungan jadi lebih cepat |
| `kbot cek` | tes koneksi, API key, saldo, WebSocket |
| `kbot asli` | uji uang asli kecil, dengan batas rugi |
| `kbot asli langsung` | sama, tapi mulai membeli tanpa menunggu simulasi |
| `kbot asli yakin` | satu pasar per ronde, di akhir ronde, hanya arah yang hampir pasti, modal sampai $10 |
| `kbot simulasi` | berhenti memakai uang asli |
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

1. Buat API key di kalshi.com/account/profile. Izin baca (*read*) sudah cukup;
   untuk uang asli perlu juga izin tulis (*write*).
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
- **Saldo asli tidak tampil di website**, kecuali Anda meminta: `kbot saldo web`.
  Sejak itu siapa pun yang tahu alamatnya bisa melihat angkanya. Tutup lagi
  dengan `kbot saldo tutup`. Di terminal (`kbot`) saldo asli selalu tampil.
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
batas risiko per ronde, momentum hitungan detik, rumus volatilitas lain, dan
ketimpangan antrean di order book.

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

**Kenapa membeli hanya di pergantian menit?** Sampai 27 Des 2026 bot menimbang
pembelian tiap detik, padahal semua uji di atas sekali per menit. Akibatnya ia
membeli 3-5 kali lebih sering karena getaran harga sesaat: 175 kali dalam satu
malam simulasi langsung, hasilnya -5,5 sen per kontrak (t = -1,0). Cara yang diuji
hanya membeli sekitar 40 kali di jam yang sama. Satu malam terlalu pendek untuk
memastikan mana yang lebih untung, tapi tiap pembelian ada ongkosnya (rata-rata
1,4 sen: biaya Kalshi dan separuh selisih beli/jual). Sekarang bot membeli dengan
cara yang diuji, dan hitungan bukti untungnya mulai lagi dari nol.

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
4. **Masuk.** Kalau untung harapan setelah biaya >= `MIN_EDGE` (1 sen). Ditimbang
   sekali per menit, tepat setelah menitnya berganti, persis seperti di uji.
   Satu posisi per pasar, ditahan sampai selesai.

Bot bekerja dan belajar tanpa henti:

| Kapan | Yang terjadi |
|---|---|
| tiap detik | harga, order book, dan selisih Kalshi-Binance diperbarui; peluang semua pasar dihitung ulang (sampai 25 kali per detik) |
| tiap menit | satu kesempatan membeli per pasar; belajar: apakah harga pasar menyusul dugaan bot? |
| tiap 15 menit | belajar dari hasil akhir ronde, dan seberapa jauh harga biasanya bergerak |
| tiap hari | rapor harian; pelajaran lama pelan-pelan memudar (separuh dalam 36 hari) |
| macet 5 menit | bot mencatat letak macetnya di log, lalu menyala lagi sendiri |

## Simulasi $100

Saldo awal diatur `PAPER_BALANCE` di `.env`; kalau diganti lalu `kbot ulang`,
simulasi mulai lagi dari angka itu. Simulasinya dibuat seperti order sungguhan:
begitu bot memutuskan membeli, buku order terbaru diambil lagi dari Kalshi, dan
kalau harganya sudah naik, order dianggap tidak terisi. Tiap posisi maksimal 2%
saldo, jadi dengan $100 sekitar $2 per pasar.

Selama uang asli menyala, jumlahnya disamakan: tiap pembelian asli ditiru persis
(jumlah dan harganya), dan simulasi memakai modal yang sama: 1 kontrak di uji
kecil, atau modal pilihan Anda di mode yakin.

## Uang asli

Mati sampai dinyalakan sendiri. Perlu API key yang boleh membeli (izin baca dan
tulis, dipasang dengan `kbot kunci`) dan saldo di bursa kripto Kalshi. Saldo
Kalshi terbagi per bursa (*shard*): kalau `kbot cek` menunjukkan $0, pindahkan
dulu di kalshi.com/account/exchange-indexes.

Periksa sendiri apakah Kalshi boleh dipakai menurut hukum setempat, dan jangan
pakai uang yang tidak siap hilang.

### Uji kecil: `kbot asli`

Untuk mencoba uang asli tanpa menunggu bukti penuh:

- **1 kontrak** per pasar kripto (di bawah $1), sekali per ronde
- **batas rugi total** dipilih sendiri, bawaannya $5. Posisi terbuka dihitung
  rugi penuh, jadi ruginya tidak bisa melewati batas itu
- mulai sendiri setelah 100 transaksi simulasi selesai (1 sampai 2 hari), dan
  jeda selama 100 transaksi simulasi terakhir merugi

Perintah itu memeriksa izin dan saldo, meminta batas rugi, lalu menunggu kata
SETUJU. Sesudah itu ia mengirim satu order uji seharga 1 sen yang tidak mungkin
terisi. Kalau Kalshi menolaknya, tidak ada yang diubah.

Tiap order asli dicocokkan dengan catatan transaksi Kalshi sebelum bot membeli
lagi di pasar yang sama. Hasilnya ada di `kbot status` dan di halaman Otak bot.
Simulasi tetap berjalan di sebelahnya dan juga membeli 1 kontrak, supaya
hasilnya bisa dibandingkan langsung. Berhenti kapan saja dengan
`kbot simulasi`; kontrak yang sudah terbeli selesai sendiri.

**Tanpa menunggu: `kbot asli langsung`.** Bot membeli mulai menit berikutnya,
dan tidak jeda walau simulasinya merugi. Satu-satunya rem adalah batas rugi.
Untuk kembali menunggu simulasi, jalankan `kbot asli` biasa.

**Satu hari simulasi bukan bukti untung.** Hitungan dari 10 hari terakhir uji
setia (990 transaksi, harga resmi seketika, order dianggap selalu terisi):

| | Kalau bot sebagus uji itu | Kalau bot sebenarnya impas |
|---|---|---|
| 1 hari simulasi berakhir untung | 63% | 51% |
| Uji $5 masih untung setelah 7 hari | 52% | 33% |
| Batas rugi $5 habis dalam 7 hari | 41% | 54% |
| `langsung` dengan batas $10, untung setelah 1 hari | 62% | 51% |
| `langsung` dengan batas $10, untung setelah 7 hari | 66% | 38% |
| `langsung`, batas $10 habis dalam 7 hari | 29% | 53% |

Jadi anggap batas rugi itu biaya percobaan. Yang dibuktikan uji ini adalah hal
yang tidak bisa dilihat dari simulasi: apakah order asli benar-benar terisi di
harga itu.

### Mode yakin: `kbot asli yakin`

Satu pasar kripto saja per ronde 15 menit, hanya di **2 menit terakhir**, dengan
modal pilihan Anda (bawaannya $10). Bot menimbang tiga kali, saat sisa waktunya
2:00, 1:30, dan 1:00, lalu membeli koin pertama yang memenuhi semuanya:

- bot yakin **95% ke atas** (pilihan "lebih sering": 94,5% ke atas),
- harganya **90 sampai 95 sen**,
- setelah biaya, harganya tidak lebih mahal daripada peluang menurut bot, dan
- harganya **tidak baru melonjak**: belum naik 1 sen atau lebih dibanding yang
  dibayar pembeli lain 3 detik sebelumnya (dicek tepat sebelum order dikirim).

Order butuh waktu sampai ke Kalshi, dan harganya bisa bergeser sedikit di jalan.
Karena itu batas harga di ordernya adalah harga tertinggi yang masih memenuhi
syarat di atas. Kalau harganya tidak bergeser, yang dibayar tetap harga semula.

Syarat itu terpenuhi sekitar 2 sampai 4 kali sehari (pilihan "lebih sering": 4
sampai 5 kali), dan ada hari tanpa pembelian sama sekali.

Mode ini langsung menyala tanpa menunggu simulasi, menggantikan uji 1 kontrak.
Perintahnya menanyakan seberapa sering membeli, modal, dan batas rugi total,
lalu menunggu kata SETUJU. Untuk mengganti pilihan, jalankan lagi (batas ruginya
dihitung dari awal lagi). Kembali ke 1 kontrak dengan `kbot asli langsung`, atau
berhenti dengan `kbot simulasi`.

**Kenapa hanya 2 menit terakhir?** Hasilnya di 46 hari terakhir (9 koin, modal
$10, biaya Kalshi sudah dipotong, order dianggap selalu terisi, belum memakai
saringan lonjakan). Sekali benar untung $0,50, sekali salah rugi $9,50:

| Boleh membeli mulai | Pembelian | Salah | Hasil total | Titik terendah |
|---|---|---|---|---|
| **sisa 2 menit** | 111 | 2 (1 dari 56) | +$35 | $0 |
| sisa 3 menit | 197 | 9 (1 dari 22) | +$7 | -$2 |
| sisa 5 menit | 431 | 19 (1 dari 23) | +$23 | -$14 |
| kapan saja | 825 | 37 (1 dari 22) | +$40 | -$37 |

Beda sebesar itu antara 2 dan 3 menit sebagian pasti kebetulan.

#### Backtest 25.000 ronde (18 Maret sampai 27 Desember 2026)

Dengan harga resmi Kalshi per detik dan transaksi asli di sekitar saat membeli:
10.000 ronde terakhir, ditambah 15.029 ronde acak yang lebih lama. Hitungannya
meniru bot: satu tembakan $10 per ronde, order sampai setengah detik kemudian,
terisi hanya kalau pembeli lain juga masih membayar harga di dalam batasnya
(atau tidak ada yang membeli), dan yang meleset dicoba lagi di koin atau waktu
berikutnya. Biaya sudah dipotong. Sekali benar +$0,50, sekali salah -$9,50, jadi
impasnya 1 salah dari 20:

| Mode yakin | Terisi | Salah | Hasil | Per hari | 46 hari terakhir |
|---|---|---|---|---|---|
| versi pertama (27 Des, siang) | 432 kali (1,7 per hari) | 9 (1 dari 48) | +$125 | +$0,48 | 41 kali (0,9 per hari) |
| **1 = biasa**, yakin 95% | 977 kali (3,7 per hari) | 20 (1 dari 49) | +$287 | +$1,10 | 124 kali (2,7 per hari) |
| **2 = lebih sering**, yakin 94,5% | 1.384 kali (5,3 per hari) | 38 (1 dari 36) | +$336 | +$1,29 | 180 kali (3,9 per hari) |

Versi pertama membeli lebih jarang karena tiga hal. Hasil cara biasa kalau satu
di antaranya dikembalikan:

| Yang dikembalikan | Terisi | Salah | Hasil |
|---|---|---|---|
| saringan lonjakan yang lama: naik sedikit pun dilewati | 730 kali | 15 | +$214 |
| hanya menimbang di sisa 2:00 dan 1:00 | 633 kali | 14 | +$176 |
| batas order = harga yang terlihat | 865 kali | 17 | +$260 |

Tanpa saringan lonjakan sama sekali: 1.242 kali, 38 salah, +$239. Yang melonjak
saja: 289 kali, 19 salah (1 dari 15), -$47.

Dengan cara biasa, sepuluh bulan itu semuanya untung (November dan Juli paling
kecil, sekitar +$14,50; Maret hanya separuh bulan, +$11,50). Dari 283 hari
kalender, 248 untung, 18 rugi (terburuk -$17), dan 17 tanpa pembelian. Dengan
cara lebih sering, Juli rugi $1 dan Oktober impas. Di 46 hari terakhir hasil
kedua cara sama, +$62.

Otak di tabel ini sama dengan otak bawaan bot sekarang (`seed.json`): dilatih di
46 hari terakhir, 9 koin, dengan harga resmi per detik. Ronde di 46 hari itu
ditebak dulu, baru dipelajari. Otak bawaan yang lama (BTC 45 hari, koin lain 10
hari, harga perkiraan) untungnya sama tapi salahnya dua kali lipat: 830 kali, 21
salah, +$207, dibanding 601 kali, 10 salah, +$200 (keduanya dengan aturan versi
pertama, tanpa jeda order). Di 17.204 pasar yang belum pernah dilihat keduanya,
tebakan otak baru juga lebih tepat (t = 1,8 dan 4,6 di dua masa yang diuji
terpisah). Karena itu diganti. Untuk uji 1 kontrak dan simulasi biasa bedanya
tidak berarti: di 2 menit terakhir ronde, dua-duanya kira-kira impas. Saat bot
diperbarui, otak lamanya diganti sekali, lalu yang ia pelajari sendiri
sesudahnya diulang dari catatannya.

**Kenapa ini belum bukti:**

- Aturannya dipilih setelah mencoba puluhan cara di data yang sama. Di ronde
  yang belum dilihat saat saringan pertamanya dikunci, hasilnya memang masih
  bagus (cara biasa 347 kali, 6 salah, +$112), tapi di situ pembelian sesudah
  lonjakan juga tidak rugi (116 kali, 4 salah). Jadi saringan lonjakan bisa saja
  hanya kebetulan.
- Yang paling kuat buktinya adalah menimbang di sisa 1:30. Aturannya dikunci
  dulu, baru datanya diunduh. Pembelian tambahannya di ronde itu: 341 kali, 4
  salah (1 dari 85), +$130 (dihitung tanpa jeda order). Kalshi hanya menyimpan
  harga per menit, jadi harga di sisa 1:30 diperkirakan dari transaksi 3 detik
  terakhir. Dicoba di sisa 2:00 dan 1:00, cara itu tidak membuat hasilnya lebih
  bagus daripada harga yang tercatat (194 kali terisi dibanding 184).
- Terisi atau tidaknya order ditebak dari transaksi orang lain. Kalau yang
  dihitung hanya yang terbukti bisa terisi penuh (dalam 3 detik ada yang membeli
  10 kontrak di arah yang sama, paling mahal 95 sen): cara biasa 655 kali, 19
  salah (1 dari 34), +$0,59 per hari; lebih sering 939 kali, 30 salah, +$0,80
  per hari. Pembelian yang mudah terisi memang lebih sering salah.
- Dengan uang asli belum pernah dicoba.

**Modal besar tidak banyak menolong**, karena penjualnya sedikit. Kalau tiap
pembelian dibatasi sebanyak yang benar-benar dibeli orang dalam 3 detik itu:

| Paling banyak per tembakan | Per hari | Sekali salah |
|---|---|---|
| 10 kontrak (sekitar $10) | +$0,64 | -$10 |
| 30 kontrak | +$1,41 | -$29 |
| 100 kontrak | +$2,65 | -$95 |

Kalau dimulai di sembarang waktu, setelah 7 hari / setelah 30 hari (hari-hari di
data itu diacak ulang 6.000 kali):

| Modal | Batas rugi | Biasa: untung | batas habis | Lebih sering: untung | batas habis |
|---|---|---|---|---|---|
| $5 | $10 | 86% / 92% | 3% / 7% | 81% / 89% | 5% / 10% |
| $5 | $20 | 86% / 96% | 0% / 1% | 82% / 95% | 0% / 1% |
| $10 | $10 | 78% / 80% | 10% / 19% | 71% / 70% | 19% / 30% |
| $10 | $20 | 86% / 92% | 3% / 6% | 81% / 89% | 4% / 9% |
| $10 | $30 | 86% / 95% | 1% / 2% | 82% / 94% | 1% / 3% |

Angka itu mengandaikan ke depannya sebagus data lama. Kalau sebenarnya cuma
impas, batas rugi lebih cepat habis.

#### Cara lain yang diuji dan tidak dipakai

Di 10.000 ronde terakhir, dengan modal $10:

| Cara menembak | Hasil |
|---|---|
| asal tembak favorit, 83-95 sen | 7.400 kali, salah 1 dari 11, -$969 |
| dengan otak bot, 83-90 sen (untung $1-$2) | 437 kali, salah 1 dari 8, -$14 |

- Lebih mepet lagi: di 45 detik terakhir (transaksi asli dari 1.888 ronde acak)
  salahnya 1 dari 11, dan untungnya hilang begitu informasinya telat satu detik.
- Lebih pasti lagi: harga di atas 95 sen sudah memuat kepastian itu. Di 97-98 sen
  untungnya $0,24 dari $10 dan salahnya 1 dari 49.
- Menimbang tiap detik di 2 menit terakhir (548 pasar): bot jadi membeli justru
  saat harganya sedang jatuh.

Supaya mode yakin lebih sering membeli, ini juga dicoba. Yang dihitung hanya
pembelian yang ditambahkannya:

| Cara | Tambahan | Hasil |
|---|---|---|
| menimbang juga di sisa 2:30 (21 hari) | 69 kali | salah 1 dari 10, -$35 |
| sesudah lonjakan, tunggu 3 detik lalu nilai lagi | 92 kali | salah 1 dari 13, -$20 |
| harga 95 sampai 97 sen (46 hari) | 453 kali | salah 1 dari 24, -$27 |
| harga di bawah 90 sen, atau selisih beli/jual di atas 3 sen | 2 kali | tidak berarti |
| lebih dari satu pasar per ronde | 40 kali | salah 1 dari 20, $0, dan salahnya bisa bersamaan |
| 19 pasar 15 menit lain: emas, minyak, saham, valas (48 hari) | 4.811 kali | salah 1 dari 14, -$358; dengan harga resmi pun hanya impas |
| otak khusus 3 menit terakhir | - | tebakannya tidak lebih tepat daripada otak sekarang |

Di luar pasar 15 menit, semuanya dengan data asli Kalshi:

| Cara | Hasil |
|---|---|
| hadiah untuk order yang menunggu, dan bunga saldo | hanya untuk pengguna di Amerika |
| dua pasar yang pasti saling menutup | hampir tidak ada; yang ketemu cuma satu, $2,62, terkunci sampai 2030 |
| membeli yang hampir pasti (98-99,5 sen) sehari sebelum selesai | 911 kali, 4 salah, kira-kira impas |
| cuaca memakai prakiraan resmi | rugi sekitar $2 dari $10 |
| pasar kripto per jam, cara mode yakin | 19 kali dalam 44 hari, 2 salah, -$11 |
| memasang harga beli dan jual | rugi sekitar 1 sen per kontrak |
| menjual parlay | impas |
| mengikuti lonjakan harga, atau pasar yang baru dibuka | kebanyakan rugi |

### Penuh: `MODE=live`

Isi `MODE=live` dan `TRIAL_USD=0` di `.env`, lalu `kbot ulang` dan `kbot cek`.

Order asli baru dikirim setelah simulasi **terbukti untung**: minimal 100
transaksi semua koin, t >= 3, dan koin itu sendiri tidak sedang rugi. Izinnya
menutup lagi kalau 100 transaksi terakhir merugi. Batas bawaan: $10 atau 2%
saldo per pasar, dan rugi maksimum $30 per hari untuk semua pasar (dihitung
ulang tiap 00:00 WIB).

## Belum teruji

- Mode yakin dengan uang asli: order di atas 1 kontrak, saringan lonjakan, dan
  order yang mengejar harga baru diuji dengan akun tiruan. Empat order asli pertama (1 kontrak, 27 Des
  2026) semuanya terisi dan cocok dengan catatan Kalshi.
- Komoditas, indeks, forex: baru diuji dengan data tiruan, karena bursanya
  tutup saat bot dibuat (akhir pekan).

## Pengembang

`python -m pytest` menjalankan tes.
