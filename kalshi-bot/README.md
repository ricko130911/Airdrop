# KBOT: Bot Kalshi 15 dan 5 Menit

Memantau **semua** pasar 15 menit dan 5 menit di Kalshi sekaligus, menghitung
peluang UP/DOWN, belajar dari setiap hasil, dan (kalau diizinkan) membeli sendiri.

- **Kripto** (24 jam): BTC, ETH, SOL, XRP, DOGE, BNB, HYPE, ZEC, NEAR
- **BTC 5 menit** (24 jam): dibuka Kalshi 29 Desember 2026
- **Komoditas, indeks, forex** (hanya saat jam bursa): emas, perak, minyak,
  gas, S&P 500, Nasdaq, USD/JPY, dan lainnya
- **Lomba koin**: hanya ditampilkan, tidak diperdagangkan

Seri baru di Kalshi dicari tiap jam. Kalau ada, bot memuat ulang dirinya sendiri
di awal ronde, lalu langsung mengikutinya.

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
| `kbot asli yakin` | satu pasar per ronde, di akhir ronde, hanya arah yang hampir pasti; modalnya bisa tumbuh |
| `kbot asli tengah` | unggulan di tengah ronde 15 menit, dengan modal sendiri |
| `kbot asli 5` | uang asli di pasar 5 menit, dengan modal sendiri |
| `kbot asli martingale` | martingale BTC 15 menit (arah kuat dan flip pengaman) dengan uang asli, dengan batas rugi sendiri |
| `kbot simulasi` | berhenti memakai uang asli |
| `kbot simulasi yakin` | berhenti memakai uang asli di mode yakin saja |
| `kbot simulasi tengah` | berhenti memakai uang asli di mode tengah saja |
| `kbot simulasi 5` | berhenti memakai uang asli di pasar 5 menit saja |
| `kbot simulasi martingale` | berhenti memakai uang asli di martingale saja |
| `kbot telegram` | kabar tiap pembelian dan hasil uang asli ke bot Telegram Anda |
| `kbot telegram mati` | matikan kabar itu |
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

- **Kartu / Tabel**: hitung mundur, harga target, live, TWAP 60 detik, ask
  UP/DOWN, kedalaman order book, peluang dan arah bot untuk tiap pasar. Hitung
  mundurnya merah di menit terakhir.
- **Otak bot**: apa yang dilihat bot, seberapa besar tiap alasan menggeser
  tebakannya, kenapa ia membeli atau tidak, bukti untung, apa saja yang sudah
  dipelajari, dan rapor harian. Ketuk arah bot di kartu untuk langsung ke sini.
- **Martingale**: arah yang sudah kuat di BTC 15 menit, dengan flip pengaman, memakai
  uang mainan atau [uang asli](#martingale-dengan-uang-asli-kbot-asli-martingale):
  PnL live, hasil hari ini dan sejak mulai, syarat membeli yang sudah terpenuhi,
  posisi aktif (total kontrak UP dan DOWN, modalnya, dan hasilnya nanti), dan flip
  yang disiapkan ([penjelasannya](#martingale-btc-15-menit)).
- **Selama ada uang asli yang menyala, saldo dan hasil yang tampil hanya uang
  asli.** Yang simulasi disembunyikan, juga di dasbor terminal dan termasuk
  martingale uang mainan. Simulasinya tetap berjalan untuk belajar, dan tampil
  lagi sesudah semua uang asli dimatikan dengan `kbot simulasi`.
- **Selama martingale memakai uang asli, hasil di bagian atas halaman hanya
  martingale.** Cara lain yang masih menyala tetap membeli: hasilnya ada di tab
  Otak bot (*Uji uang asli*) dan di `kbot`, pembeliannya di daftar transaksi.
  Menghentikannya: `kbot simulasi yakin`, `kbot simulasi 5`, atau
  `kbot simulasi tengah`. Sesudah itu daftar transaksinya juga hanya martingale.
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
| BOT | peluang UP menurut bot (%); oranye = bot sudah masuk, dengan uang asli kalau itu menyala |

▲ hijau: TWAP di atas target. ▼ merah: di bawah. Untuk komoditas, indeks, dan
forex, kolom TWAP60s berisi harga terakhir, karena pasar itu selesai di harga
penutupan. Pasar 5 menit ada di bagian sendiri dengan sisa waktunya, dan
namanya berakhiran `5m`. Putar HP ke lanskap (87+ kolom) untuk kolom harga, selisih, peluang
pasar, model, dan edge.

## Kabar ke Telegram

`kbot telegram` menyambungkan bot ini ke bot Telegram milik sendiri. Yang dikirim
hanya uang asli, simulasinya tidak:

- tiap pembelian: arahnya, jumlah kontrak, harga, dan sisa waktunya. Untuk
  martingale juga posisi aktifnya: total kontrak UP dan DOWN, modalnya, dan
  hasilnya kalau selesai UP atau DOWN;
- hasil tiap ronde;
- uang asli yang berhenti sendiri, jeda, atau ordernya ditolak Kalshi.

Contohnya:

```
🔄 MARTINGALE BTC, 21.00-21.15
Flip pengaman: beli 12 DOWN di 55¢, sisa 7:57
Posisi: UP 12, DOWN 12 kontrak, modal $18.25
Hasil ronde ini pasti -$6.25
```

Perintahnya meminta token dari @BotFather, lalu sebuah kode yang dikirim dari HP,
supaya kabarnya masuk ke chat yang benar. Token itu seperti kata sandi: hanya
ditempel di VPS, dan hanya disimpan di `.env` di sana.

- Martingale biasanya mengirim sekitar 16 pesan sehari: satu waktu membeli dan satu
  waktu rondenya selesai. Kalau terlalu ramai, bisukan chat-nya di Telegram.
- Pengirimnya berjalan terpisah. Telegram yang lambat atau mati tidak menunda
  pembelian; kabarnya menyusul, kecuali pembelian yang sudah lewat satu jam.
- Berhenti: `kbot telegram mati`. Tokennya ikut dihapus dari VPS.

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
3. **Otak.** Satu otak untuk semua koin kripto 15 menit; pasar 5 menit punya otak
   sendiri. Awalnya = harga pasar, lalu bergeser hanya sejauh ada buktinya. Yang ditimbang: ketegasan harga pasar,
   model, momentum, dan arus beli/jual 2 menit di Binance. Harga pasar dihitung
   dari harga yang masih berlaku untuk 20 kontrak; sisa kecil di harga terbaik
   (kadang hanya 0,01 kontrak) tidak dihitung.
4. **Masuk.** Kalau untung harapan setelah biaya >= `MIN_EDGE` (1 sen). Ditimbang
   sekali per menit, tepat setelah menitnya berganti, persis seperti di uji.
   Satu posisi per pasar, ditahan sampai selesai. Mode yakin, mode tengah, dan
   pasar 5 menit punya syarat sendiri.

Bot bekerja dan belajar tanpa henti:

| Kapan | Yang terjadi |
|---|---|
| tiap detik | harga, order book, dan selisih Kalshi-Binance diperbarui; peluang semua pasar dihitung ulang (sampai 25 kali per detik) |
| tiap menit | satu kesempatan membeli per pasar; belajar: apakah harga pasar menyusul dugaan bot? |
| tiap ronde (15 atau 5 menit) | belajar dari hasil akhirnya, dan seberapa jauh harga biasanya bergerak |
| tiap jam | mencari pasar baru di Kalshi |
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
kecil, modal mode yakin, modal mode tengah, atau modal pasar 5 menit.

### Martingale BTC 15 menit

Permainan terpisah dengan uang mainan $100. Simulasi di atas tidak tersentuh, dan
uang asli baru dipakai kalau dinyalakan sendiri dengan
[`kbot asli martingale`](#martingale-dengan-uang-asli-kbot-asli-martingale).
Hasilnya tampil di tab Martingale di website dan di dasbor `kbot`, selama tidak
ada uang asli yang menyala.

Yang dibeli di dalam satu ronde:

1. **Arah yang sudah kuat.** Di sisa 11:00 sampai 7:00 bot membeli arah yang
   harganya 95 sampai 97 sen, kalau arah itu sudah 90 sen ke atas selama 60 detik
   tanpa putus. Sekali per ronde. Ronde yang tidak begitu dilewati: yang dibeli
   sekitar 8 dari 96 ronde sehari.
2. **Jumlahnya** cukup untuk untung $0,50 sesudah biaya. Kalau untung yang dituju
   lebih besar, jumlahnya naik sampai ke sana, selama modalnya paling banyak
   separuh saldo.
3. **Flip pengaman.** Kalau harga jual arah itu jatuh ke 50 sen atau kurang selama
   5 detik, sisi lainnya dibeli sama banyak, paling mahal 85 sen dan paling lambat
   di sisa 3:00. Sepasang UP dan DOWN pasti dibayar $1, jadi ruginya berhenti di
   sekitar separuh modal, ke arah mana pun rondenya selesai.

Dengan untung $0,50 per ronde:

| Harga | Kontrak | Modal | Kalau benar | Kalau patah, sesudah flip di 57 sen |
|---|---|---|---|---|
| 95 sen | 11-12 | $10,49-11,44 | +$0,51-0,56 | −$5,95-6,49 |
| 96 sen | 14-16 | $13,48-15,40 | +$0,52-0,60 | −$7,70-8,80 |
| 97 sen | 18 | $17,50 | +$0,50 | −$10,07 |

Yang lebih banyak adalah uang asli, karena jumlahnya dihitung di harga batas
ordernya. Tidak ada pembelian yang makin besar untuk mengejar rugi, dan tiap ronde
dihitung sendiri. Ronde hanya dimulai kalau saldonya cukup. Kalau tidak, percobaan
baru mulai dengan $100 lagi.

**Hasilnya di data lama.** Aturan yang sama dihitung di 13.222 ronde BTC asli, 13
Agustus 2026 sampai 1 Januari 2027: hampir semua ronde di masa itu, dengan harga
Kalshi tiap menit ditambah 0,3 sen, dan biayanya. Yang dibeli 1.097 ronde.

| Untung per ronde | Saldo atau batas rugi | Untung, dari 100 pembelian | Jumlah untungnya | Jumlah ruginya | Hasil 100 pembelian | Habis dalam 30 hari, dari 100 percobaan | Hasil di tengah sesudah 30 hari |
|---|---|---|---|---|---|---|---|
| $0,5 | $20 | 98 | +$52 | −$26 | +$26 | 26 | +$57 |
| $0,5 | $30 | 98 | +$52 | −$26 | +$26 | 9 | +$62 |
| $0,5 | $50 | 98 | +$52 | −$26 | +$26 | 1 | +$63 |
| $0,5 | $100 | 98 | +$52 | −$26 | +$26 | 0 | +$63 |
| $1 | $20 | 98 | +$83 | −$41 | +$42 | 30 | +$80 |
| $1 | $30 | 98 | +$89 | −$44 | +$45 | 15 | +$103 |
| $1 | $50 | 98 | +$97 | −$48 | +$49 | 4 | +$118 |
| $1 | $100 | 98 | +$102 | −$50 | +$52 | 0 | +$123 |
| $1,5 | $20 | 98 | +$102 | −$50 | +$52 | 31 | +$82 |
| $1,5 | $30 | 98 | +$113 | −$56 | +$57 | 15 | +$125 |
| $1,5 | $50 | 98 | +$131 | −$65 | +$66 | 5 | +$159 |
| $1,5 | $100 | 98 | +$150 | −$74 | +$76 | 1 | +$183 |
| $2 | $20 | 98 | +$114 | −$57 | +$57 | 31 | +$74 |
| $2 | $30 | 98 | +$129 | −$64 | +$65 | 16 | +$133 |
| $2 | $50 | 98 | +$156 | −$78 | +$78 | 6 | +$186 |
| $2 | $100 | 98 | +$191 | −$94 | +$97 | 1 | +$235 |

Dua kolom terakhir dari 8.000 percobaan 30 hari, dengan hari-hari itu dalam urutan
acak. Saldo kecil membeli lebih sedikit, jadi untungnya per ronde baru mencapai
yang dituju sesudah saldonya cukup.

**Yang perlu diingat:**

- **Jarang rugi, tapi sekali rugi besar.** Dengan untung $0,50, yang rugi rata-rata
  $11,24 dan paling besar $17,50. Satu rugi menghapus sekitar 21 ronde untung.
- **Jaraknya ke impas tipis.** Di data itu 2 sampai 3 dari 100 pembelian rugi.
  Impasnya 4 sampai 5. Dari hanya 25 pembelian yang rugi, hasil sebenarnya per 100
  pembelian bisa di antara +$15 dan +$37.
- **Kalau ke depan ternyata hanya impas**, saldo $20 habis dalam 30 hari di 73 dari
  100 percobaan, dan di 79 dari 100 dengan untung $1.
- **Di ronde yang belum dilihat.** 10.472 ronde acak antara 10 Januari dan 12
  Agustus 2026 tidak dipakai waktu memilih aturannya. Di sana 1.184 pembelian,
  97 dari 100 untung, dan hasilnya +$16 per 100 pembelian.
- **Detik demi detik.** Jalur uang aslinya dijalankan di 1.407 ronde acak antara 13
  Agustus dan 23 November 2026, dengan harga yang waktu itu sungguh dibayar orang
  dan order yang sampai satu detik kemudian: 151 pembelian, 150 untung, dan satu
  rugi $7,06 sesudah flip. Di masa itu ruginya kebetulan lebih jarang daripada di
  tabel.

**Dibanding aturan yang lama,** dengan untung $0,50 dan order yang tertunda:

| | Dulu | Flip pintar |
|---|---|---|
| Pembelian pertama | 2 kontrak di 52 sen atau kurang | arah kuat di 95-97 sen |
| Flip | di 80-85 sen, lebih banyak, untuk membalik jadi untung | begitu arahnya patah, sama banyak, untuk memotong rugi |
| Ronde yang dibeli | hampir semuanya | sekitar 8 sehari |
| Untung, dari 100 | 89 | 98 |
| Hasil 100 ronde | −$20 | +$26 |

Yang lama rugi karena harga di tengah sudah adil: sisi yang dijual 80 sen menang
sekitar 80 dari 100 kali, jadi yang tersisa hanya biaya dan selisih harga jual dan
beli. Yang sedikit lebih sering menang daripada harganya hanya arah yang sudah kuat
di tengah ronde: 98 dari 100, impasnya 96,5.

Flip pengamannya tidak menambah rata-ratanya: di Agustus sampai Desember hasilnya
+$26 per 100 pembelian (tanpa flip +$23), di Januari sampai Agustus +$16
(tanpa flip +$20). Gunanya mengecilkan rugi: satu ronde yang rugi rata-rata
$11, bukan $14, dan penurunan terdalamnya $28, bukan $41.

Di ETH, SOL, XRP, dan DOGE aturan yang sama kira-kira impas di 1.605 pembelian sejak
16 November, jadi hanya dipakai di BTC.

Untung yang dituju diatur `MARTINGALE` di `.env` (misalnya `MARTINGALE=1`), dan
saldo awalnya mengikuti `PAPER_BALANCE`. `MARTINGALE=0` mematikannya. Sesudah
diganti, jalankan `kbot ulang`; simulasinya mulai lagi dari awal dengan angka baru.
Begitu juga kalau versi baru mengubah aturan membelinya, supaya hasil cara yang
lama tidak ikut terhitung.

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

Satu pasar kripto saja per ronde 15 menit, selain BTC, hanya di **2 menit
terakhir**. Bot menimbang tiga kali, saat sisa waktunya 2:00, 1:30, dan 1:00,
lalu membeli koin pertama yang memenuhi semuanya:

- bot yakin **95% ke atas** (pilihan "lebih sering": 94,5% ke atas, "paling
  jarang salah": 95,5% ke atas),
- harganya **90 sampai 95 sen**,
- setelah biaya, harganya tidak lebih mahal daripada peluang menurut bot, dan
- harganya **tidak baru melonjak**: belum naik 1 sen atau lebih dibanding yang
  dibayar pembeli lain 3 detik sebelumnya (dicek tepat sebelum order dikirim).

Order butuh waktu sampai ke Kalshi, dan harganya bisa bergeser sedikit di jalan.
Karena itu batas harga di ordernya adalah harga tertinggi yang masih memenuhi
syarat di atas. Kalau harganya tidak bergeser, yang dibayar tetap harga semula.

Syarat itu terpenuhi sekitar 3 kali sehari (pilihan "lebih sering": 5 kali,
"paling jarang salah": 1 sampai 2 kali), dan ada hari tanpa pembelian sama
sekali.

Perintahnya menanyakan empat hal, lalu menunggu kata SETUJU. Menekan Enter
berarti memilih jawaban pertama:

1. **Seberapa sering membeli:** biasa, lebih sering, atau paling jarang salah.
2. **Kapan mulai:** *otomatis* berarti bot menyimulasikan mode ini dulu. Uang
   asli baru dipakai selama 30 pembelian simulasi terakhir tidak rugi, dan
   berhenti sendiri begitu merugi lagi (2 dari 30 salah sudah rugi). *Sekarang
   juga* berarti tanpa menunggu; satu-satunya rem adalah batas rugi.
3. **Modal per ronde:** *tumbuh* atau *tetap* (lihat di bawah).
4. **Batas rugi total.** Posisi terbuka dihitung rugi penuh, jadi ruginya tidak
   bisa melewati batas itu.

Untuk mengganti pilihan, jalankan lagi (batas ruginya dihitung dari awal lagi).
Kembali ke 1 kontrak dengan `kbot asli langsung`. Berhenti hanya di mode ini
dengan `kbot simulasi yakin`: pasar 5 menit, mode tengah, dan martingale tetap
seperti sebelumnya, dan batas ruginya tidak berubah. Berhenti semuanya dengan
`kbot simulasi`. Hitungan 30 simulasinya mulai dari nol setiap pindah cara.

#### Modal tumbuh

Modal tiap ronde adalah 20% dari sisa batas rugi, paling tinggi $30. Dengan batas
$20, modalnya mulai dari $4. Sesudah untung modalnya naik sendiri, sesudah rugi
turun sendiri. Uang sendiri yang bisa hilang tetap $20; yang ikut ditambahkan
hanya untung yang sudah didapat.

Batas $20 itu menjadi berapa? Angka tengah, dan dalam kurung 5% terburuk sampai
5% terbaik (hari-hari di data lama diacak ulang, cara biasa):

| Kalau ke depannya | 1 bulan | 3 bulan | 1 tahun |
|---|---|---|---|
| sebagus data lama (salah 1 dari 61) | $30 (19-42) | $61 (30-107) | $370 (169-559) |
| hanya terisi kalau terbukti ada penjualnya | $26 (16-36) | $44 (19-82) | $270 (80-465) |
| salahnya 2 kali lebih sering (1 dari 31) | $26 (15-39) | $42 (16-86) | $210 (50-426) |
| cuma impas (1 dari 20) | $19 (10-33) | $17 (6-44) | $12 (1-62) |
| salah 1 dari 10 | $9 (2-20) | $1 (0-7) | $1 (0-1) |

Jadi modal tumbuh memperbesar untung hanya kalau untungnya memang ada. Sesudah
modalnya mencapai $30 per ronde pun, untung di data lama sekitar $1,25 sehari.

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
| **1 = biasa**, yakin 95% | 855 kali (3,3 per hari) | 14 (1 dari 61) | +$285 | +$1,09 | 111 kali, 1 salah |
| **2 = lebih sering**, yakin 94,5% | 1.221 kali (4,7 per hari) | 32 (1 dari 38) | +$311 | +$1,19 | 165 kali, 5 salah |
| **3 = paling jarang salah**, yakin 95,5% | 384 kali (1,5 per hari) | 3 (1 dari 128) | +$155 | +$0,59 | 32 kali, 0 salah |

Dihitung sebagai menang : kalah, itu 100 : 1,7 (biasa), 100 : 2,7 (lebih sering),
dan 100 : 0,8 (paling jarang salah); impasnya 100 : 5. Yang salah hanya sedikit,
jadi angka sebenarnya bisa cukup jauh dari itu: cara ketiga antara 100 : 0,2 dan
100 : 2,3 kalau ronde berikutnya seperti data lama.

Hasil cara biasa kalau satu aturannya diubah:

| Yang diubah | Terisi | Salah | Hasil |
|---|---|---|---|
| BTC ikut dibeli | 1.059 kali | 25 (1 dari 42) | +$279 |
| tanpa saringan lonjakan | 1.342 kali | 43 (1 dari 31) | +$239 |
| hanya menimbang di sisa 2:00 dan 1:00 | 484 kali | 6 (1 dari 81) | +$179 |
| batas order = harga yang terlihat | 794 kali | 14 (1 dari 57) | +$254 |

Dengan cara biasa, sepuluh bulan itu semuanya untung (Mei paling kecil, +$8).
Dari 283 hari kalender, 245 untung, 14 rugi (terburuk -$9), dan 24 tanpa
pembelian. Dengan cara lebih sering, 30 hari rugi (terburuk -$18), dan November
hanya impas. Dengan cara paling jarang salah, 173 hari untung, 3 rugi, dan 107
tanpa pembelian.

**Kenapa BTC dilewati?** Pembelian di BTC saja: 229 kali, 13 salah (1 dari 18),
-$13. Pasarnya paling ramai, jadi harganya sudah memuat semua yang diketahui bot.
Beda sebesar itu dengan koin lain jarang terjadi secara kebetulan (peluangnya
sekitar 1%, sesudah memperhitungkan bahwa ada 9 koin yang dibandingkan).

**Kenapa hanya 2 menit terakhir?** Hasilnya di 46 hari terakhir (9 koin, modal
$10, biaya sudah dipotong, order dianggap selalu terisi, belum memakai saringan
lonjakan):

| Boleh membeli mulai | Pembelian | Salah | Hasil total | Titik terendah |
|---|---|---|---|---|
| **sisa 2 menit** | 111 | 2 (1 dari 56) | +$35 | $0 |
| sisa 3 menit | 197 | 9 (1 dari 22) | +$7 | -$2 |
| sisa 5 menit | 431 | 19 (1 dari 23) | +$23 | -$14 |
| kapan saja | 825 | 37 (1 dari 22) | +$40 | -$37 |

Beda sebesar itu antara 2 dan 3 menit sebagian pasti kebetulan.

Otak di uji ini sama dengan otak bawaan bot sekarang (`seed.json`): dilatih di 46
hari terakhir, 9 koin, dengan harga resmi per detik. Ronde di 46 hari itu ditebak
dulu, baru dipelajari. Di 17.204 pasar yang belum pernah dilihat, tebakannya
lebih tepat daripada otak bawaan sebelumnya (t = 1,8 dan 4,6 di dua masa yang
diuji terpisah). Saat bot diperbarui, otak lamanya diganti sekali, lalu yang ia
pelajari sendiri sesudahnya diulang dari catatannya.

#### Sesudah uji: jauh lebih buruk

Aturan yang sama diputar ulang di ronde yang belum ada di data itu, 27 Desember
17:45 sampai 31 Desember 12:15 WIB:

| Mode yakin | Terisi | Salah | Hasil | Menang : kalah | Di data lama |
|---|---|---|---|---|---|
| biasa | 20 kali | 3 | -$20 | 100 : 18 | 100 : 1,7 |
| lebih sering | 33 kali | 4 | -$23 | 100 : 14 | 100 : 2,7 |
| paling jarang salah | 8 kali | 1 | -$6 | 100 : 14 | 100 : 0,8 |

Kalau peluang salahnya memang seperti di data lama, hasil seburuk itu hanya terjadi
di 4 dari 1.000 masa seperti ini (biasa), 11 dari 1.000 (lebih sering), dan 61 dari
1.000 (paling jarang salah). Jadi data lama kemungkinan besar terlalu bagus, atau
pasarnya berubah.

Yang paling buruk 19 jam pertamanya: 2 salah dari 4 (biasa) dan 3 dari 9 (lebih
sering), yang di sembilan bulan sebelumnya tidak pernah terjadi berturut-turut.
Sebabnya: semua koin melonjak serentak di 2 menit terakhir ronde. Pada 28 Desember
itu terjadi di 7 dari 51 ronde, padahal biasanya sekitar 3 dari 100. Hari seperti
itu tidak bisa dikenali sebelumnya: di data lama, seringnya lonjakan dalam 1 sampai
24 jam terakhir tidak ada hubungannya dengan salah atau benarnya pembelian
berikutnya.

Karena itu bawaannya **menunggu simulasi**. Di data lama, syarat 30 pembelian itu
terpenuhi 92% dari waktu dan menyisakan $249 dari untung $270. Kalau sebenarnya
salah 1 dari 10, rugi per 100 pembelian turun dari $51 menjadi $9.

**Kenapa backtest ini belum bukti:**

- Aturannya dipilih setelah mencoba puluhan cara di data yang sama. Di ronde
  yang belum dilihat saat saringan pertamanya dikunci, hasilnya memang masih
  bagus (cara biasa 323 kali, 5 salah, +$110), tapi di situ pembelian sesudah
  lonjakan juga tidak rugi (199 kali, 9 salah, +$10). Jadi saringan lonjakan bisa
  saja hanya kebetulan.
- Kalshi hanya menyimpan harga per menit, jadi harga di sisa 1:30 diperkirakan
  dari transaksi 3 detik terakhir. Pembelian yang ditambahkan oleh cek di sisa
  1:30: 371 kali, 8 salah (1 dari 46), +$105.
- Terisi atau tidaknya order ditebak dari transaksi orang lain. Kalau yang
  dihitung hanya yang terbukti bisa terisi penuh (dalam 3 detik ada yang membeli
  10 kontrak di arah yang sama, paling mahal 95 sen): cara biasa 474 kali, 11
  salah (1 dari 43), +$0,53 per hari; lebih sering 687 kali, 20 salah, +$0,66
  per hari. Pembelian yang mudah terisi memang lebih sering salah.
- Dengan uang asli belum cukup dicoba untuk menilai apa pun.

Koreksi: README sebelum 28 Desember menyebut salah 1 dari 49 dan 1 dari 36.
Angka itu terlalu bagus. Data sisa 1:30 waktu itu hanya diunduh untuk ronde yang
harganya masih tinggi di sisa 1:00, jadi sebagian ronde yang berbalik arah
terlewat. Sesudah diunduh ulang tanpa syarat itu, angkanya 1 dari 42 dan 1 dari
34 (BTC masih ikut). Untungnya hampir tidak berubah, karena yang terlewat
ternyata juga banyak pembelian yang benar.

#### Kenapa bukan $50 sampai $100 sehari?

Modal lebih besar hanya menolong sedikit. Kalau tiap pembelian dibatasi sebanyak
yang benar-benar dibeli orang dalam 3 detik itu, untungnya paling tinggi sekitar
$2 sehari, lalu malah menyusut:

| Paling banyak per tembakan | Per hari | Sekali salah |
|---|---|---|
| 10 kontrak (sekitar $10) | +$0,57 | -$10 |
| 30 kontrak | +$1,18 | -$29 |
| 100 kontrak | +$1,88 | -$95 |
| 300 kontrak | +$0,68 | -$286 |
| 1.000 kontrak | +$0,39 | -$940 |

Yang menahannya bukan jumlah penjual: di 5 ronde yang direkam, order book-nya
biasanya berisi ribuan kontrak sampai 95 sen. Keunggulannya sendiri yang hanya
ada di saat sepi. Di saat ramai, ketika pembelian besar bisa terisi, harganya
sudah benar.

#### Cara lain yang diuji dan tidak dipakai

Di 10.000 ronde terakhir, dengan modal $10:

| Cara menembak | Hasil |
|---|---|
| asal tembak favorit, 83-95 sen | 7.400 kali, salah 1 dari 11, -$969 |
| dengan otak bot, 83-90 sen (untung $1-$2) | 437 kali, salah 1 dari 8, -$14 |

- Lebih mepet lagi: di 45 detik terakhir (transaksi asli dari 1.888 ronde acak)
  salahnya 1 dari 11, dan untungnya hilang begitu informasinya telat satu detik.
- Lebih pasti lagi: harga di atas 95 sen sudah memuat kepastian itu, jadi yang
  mahal lebih jarang salah, tapi untungnya menyusut sama banyak (tabel berikut).
- Menimbang tiap detik di 2 menit terakhir (548 pasar): bot jadi membeli justru
  saat harganya sedang jatuh.
- Melewati harga yang sedang jatuh (2 sen lebih murah daripada 30-60 detik
  sebelumnya): di cara lebih sering yang dilewati 158 kali, 6 salah, dan masih
  untung $24. Salahnya nyaris tidak berkurang, dari 100 : 2,7 menjadi 100 : 2,5.

Membeli yang lebih mahal di sisa 2:00 atau 1:00, satu pasar per ronde, modal $10.
Data lamanya ronde acak senilai 215 hari (Maret sampai November 2026); kolom
terakhir tanpa BTC:

| Yang dibeli | Terisi | Menang : kalah | Impasnya | Hasil | 27-31 Desember |
|---|---|---|---|---|---|
| semua yang 95-97 sen | 7.717 kali | 100 : 4,6 | 100 : 3,8 | -$575 | 203 kali, 9 salah, -$19 |
| 95-97 sen, bot yakin 95% ke atas | 2.768 kali | 100 : 3,1 | 100 : 3,8 | +$165 | 133 kali, 5 salah, -$2 |
| semua yang 97-98 sen | 6.496 kali | 100 : 2,8 | 100 : 2,3 | -$355 | 162 kali, 4 salah, -$3 |
| 97-98 sen, bot yakin 97% ke atas | 2.762 kali | 100 : 1,8 | 100 : 2,3 | +$124 | 99 kali, 3 salah, -$7 |

Sekali benar di 96 sen untung $0,37, sekali salah rugi $9,63: satu yang salah
menghapus 26 kemenangan.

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

### Mode tengah: `kbot asli tengah`

Cara kedua membeli di pasar 15 menit, jauh sebelum waktunya mode yakin. Di sisa
11:00, 10:00, 9:00, dan 8:00 bot melihat lima koin besar (BTC, ETH, SOL, XRP,
DOGE) dan membeli arah yang dijagokan pasar kalau:

- harganya 95 sampai 99 sen,
- selisih harga beli dan jualnya paling banyak 2 sen,
- di ronde itu belum ada 3 koin yang dibeli dengan cara ini.

Batas ordernya 1 sen di atas harga yang terlihat, dan posisinya ditahan sampai
selesai. Yang dipakai hanya harganya, bukan tebakan otak bot. Di riwayat, arah
yang dibeli dengan cara ini rata-rata berharga 96,4 sen dan menang 97,4 kali dari
100, jadi harganya sedikit terlalu murah. Kebiasaan ini dikenal di banyak pasar
taruhan: orang lebih suka membeli kejutan, sehingga unggulan kurang laku.

- **Simulasi** berjalan sendiri di semua mode, $2 per pembelian. Hasilnya ada di
  tab Otak bot, selama tidak ada uang asli yang menyala.
- **Uang asli** hanya menyala lewat `kbot asli tengah`: pilih modal per pembelian,
  lalu ketik SETUJU. Kalau uji uang asli sudah menyala, yang lain tetap jalan dan
  batas ruginya dipakai bersama; kalau belum, batasnya ditanyakan juga.
- **Remnya** batas rugi itu dan rugi maksimum $30 per hari. Tidak ada jeda sesudah
  salah: sekali salah baru tertutup oleh sekitar 30 yang benar, jadi bot akan jeda
  hampir terus.
- **Berhenti:** `kbot simulasi tengah` hanya untuk cara ini, `kbot simulasi` untuk
  semuanya.

| Modal | Sekali benar (di harga 97 sen) | Sekali salah |
|---|---|---|
| $1 | +$0,03 | -$0,97 |
| $2 | +$0,06 | -$1,94 |
| $5 | +$0,14 | -$4,86 |
| $10 | +$0,28 | -$9,72 |

#### Seberapa terbukti?

**Di riwayat ada untungnya, tapi tipis. Dengan uang asli belum terbukti.** Aturan
yang sama dengan bot, biaya sudah dipotong:

| Ronde | Pembelian | Salah | Impasnya | Untung per kontrak |
|---|---|---|---|---|
| 10 Januari sampai 10 November 2026, 28.805 ronde, hanya dilihat di sisa 10:00 dan 8:00 | 7.279 | 189 (1 dari 39) | 244 (1 dari 30) | +0,75 sen (± 0,22) |
| bagiannya yang baru dibuka sesudah aturannya dikunci | 3.264 | 82 (1 dari 40) | 109 | +0,83 sen (± 0,33) |
| 10 November sampai 27 Desember, dengan harga beli dan jual yang asli | 1.905 | 48 (1 dari 40) | 64 | +0,87 sen (± 0,40) |
| 27 sampai 30 Desember, 305 ronde | 159 | 8 (1 dari 20) | 6 | -1,54 sen (± 2,10) |

Yang di baris pertama, kalau dibeli dengan modal tetap selama 305 hari itu:

| Modal | Total | Bulan untung | Minggu untung | Hari untung | Turun terdalam |
|---|---|---|---|---|---|
| $2 | +$110 | 8 dari 11 | 33 dari 45 | 211 dari 305 | -$26 |
| $5 | +$274 | 8 dari 11 | 33 dari 45 | 211 dari 305 | -$65 |
| $10 | +$548 | 8 dari 11 | 33 dari 45 | 211 dari 305 | -$131 |

Jadi untungnya tidak datang tiap hari, apalagi tiap jam. Februari, Maret, dan
November rugi. Turun terdalam dihitung dari saldo tertinggi sebelumnya: sekitar
13 kali modal per pembelian. Jadi sisa batas rugi sebaiknya paling sedikit 15 kali
modalnya.

**Kenapa ini belum bukti:**

- Untungnya habis kalau harga belinya sedikit lebih mahal. Dengan tambahan 0,3 sen
  per kontrak sisanya +0,47 sen, dengan 0,8 sen sudah nol. Kalau dibayar semahal
  pembeli lain yang paling mahal dalam 4 detik berikutnya: +0,28 sen (± 0,25).
- Aturannya ditemukan sesudah mencoba ratusan gabungan harga dan waktu. Hampir
  semuanya hilang di data baru; yang ini bertahan, tapi untungnya mengecil.
- Koinnya bergerak bersama, jadi salahnya bisa bersamaan: di 28 dari 154 ronde yang
  ada salahnya, lebih dari satu koin salah sekaligus. Karena itu dibatasi 3 koin.
  Batas ini dipilih sesudah melihat hasilnya: dengan modal $2 dan batas 2 koin
  totalnya +$84, turun terdalamnya sama; tanpa batas +$122 dan -$29.
- Kalshi hanya menyimpan harga per menit untuk ronde lama, jadi harga belinya
  diperkirakan dari transaksi 3 detik terakhir. Baris ketiga memakai harga yang
  asli.

Yang diuji dan tidak dipakai:

| Cara | Hasil |
|---|---|
| aturan yang sama di BNB, HYPE, ZEC, dan NEAR | 3.710 kali, 116 salah, impasnya 115 |
| memasang harga lalu menunggu, tanpa biaya | untung per kontrak lebih besar, tapi yang terisi kurang dari separuhnya; totalnya lebih kecil |
| membeli tepat saat harga di Binance melonjak | rugi 1 sampai 4 sen per kontrak; harga di Kalshi berubah dalam 0,1 detik |

### Pasar 5 menit: `kbot asli 5`

Kalshi membukanya 29 Desember 2026 pukul 01:20 WIB, dan baru untuk BTC. Aturannya
sama dengan pasar 15 menit: UP menang kalau rata-rata 60 detik sebelum tutup tidak
di bawah rata-rata 60 detik sebelum buka.

Di sana bot selalu memakai cara mode yakin: hanya di 2 menit terakhir, yakin 95%
ke atas, harga 90 sampai 95 sen, tidak sesudah harganya melonjak. Jalurnya
terpisah dari pasar 15 menit: otak, modal, dan hitungan untungnya sendiri. Yang
dipakai bersama hanya harga BTC dan batas rugi.

Harga di sana berjalan per 1 sen, sedangkan di pasar kripto 15 menit per 0,1 sen
begitu di atas 90 sen. Order yang harganya di luar kelipatan itu ditolak Kalshi,
jadi bot membaca kelipatannya dari tiap pasar dan membulatkan batas harganya ke
bawah.

- **Simulasi** berjalan sendiri di semua mode, $2 per pembelian.
- **Uang asli** hanya menyala lewat `kbot asli 5`. Perintah itu menanyakan apakah
  pasar 15 menit tetap membeli dan berapa modal per pembelian di pasar 5 menit,
  lalu menunggu kata SETUJU. Kalau uji uang asli sudah menyala, batas ruginya
  dipakai bersama; kalau belum, ditanyakan juga. Kalau pasar 15 menit dihentikan,
  mode yakin di sana tetap disimulasikan, dan `kbot asli yakin` menyalakannya lagi.
- **Remnya:** uang asli jeda selama 30 pembelian terakhir di pasar itu, termasuk
  yang simulasi, tidak untung. Simulasinya jalan terus, dan uang asli menyala lagi
  sesudah hasilnya pulih. Satu yang salah baru tertutup oleh sekitar 20 yang benar,
  jadi jedanya bisa beberapa hari.
- **Berhenti:** `kbot simulasi 5` hanya untuk pasar 5 menit, `kbot simulasi` untuk
  semuanya.

| Modal | Sekali benar (paling sedikit) | Sekali salah |
|---|---|---|
| $1 | +$0,05 | -$0,95 |
| $2 | +$0,09 | -$1,91 |
| $5 | +$0,23 | -$4,77 |
| $10 | +$0,47 | -$9,53 |

#### Seberapa terbukti?

**Belum.** Pasarnya baru dibuka 29 Desember. Aturan yang persis sama diputar ulang
di 242 ronde pertamanya (20 jam, harga resmi per detik):

| Cara | Pembelian | Salah |
|---|---|---|
| **cara bot**, yakin 95% | 4 | 0 |
| yakin 94,5% | 5 | 0 |
| asal beli unggulan 90-95 sen, dilihat tiap menit | 89 | 6 (1 dari 15), kira-kira impas |

Sampai 31 Desember 12:30 WIB (710 ronde, dengan saringan lonjakan) cara bot membeli
6 kali, semuanya benar. Itu terlalu sedikit untuk membuktikan apa pun: kalau
sebenarnya salah 1 dari 18, enam kali benar berturut-turut tetap terjadi 71 dari
100 kali. Dua petunjuk lain saling bertentangan:

- **Mendukung:** di 71.499 ronde 5 menit tiruan dari harga BTC di Binance (Januari
  sampai September 2026), arah yang peluangnya 95-99% menurut model di sisa 2 menit
  berbalik 3-4 dari 100 kali. Dengan harga 94-95 sen, impasnya 5-6 dari 100.
- **Menentang:** di pasar BTC 15 menit cara yang sama salah 1 dari 18, jadi rugi
  tipis. Pasar yang ramai sudah memuat semua yang diketahui bot.

Perkiraannya 2 sampai 5 pembelian sehari. Kalau pasarnya sepintar BTC 15 menit,
hasilnya sekitar nol. Kalau seperti koin lain di mode yakin, paling banyak sekitar
+$0,33 sehari dengan modal $2, atau +$1,70 dengan modal $10.

Yang juga diuji di sana dan tidak dipakai:

| Cara | Hasil |
|---|---|
| UP di pasar 5 menit dan DOWN di pasar 15 menit yang tutup bersamaan, supaya pasti untung | selisihnya ada di beberapa ronde, tapi sudah hilang saat ordernya tiba: 3 dari 4 percobaan gagal terisi, dan dengan jeda 0,6 detik hasilnya rugi |
| menilai pasar 5 menit dari harga pasar 15 menit | rugi sekitar 5 sen per kontrak |
| ikut membeli sesudah orang lain membeli di 90-95 sen | 35 ronde, 1 salah; di BTC 15 menit rugi 2 sen per kontrak |

### Martingale dengan uang asli: `kbot asli martingale`

Aturannya sama dengan [simulasinya](#martingale-btc-15-menit): hanya BTC 15 menit,
arah yang sudah kuat, sekitar 8 kali sehari, dengan flip pengaman. Dengan untung
$0,50 satu pembelian bermodal $11,50 sampai $17,50. Kalau untung yang dituju lebih
besar, modalnya naik sampai separuh sisa batas ruginya.

Seberapa sering untung, seberapa sering batas ruginya habis, dan seberapa tipis
jaraknya ke impas ada di [tabelnya](#martingale-btc-15-menit). Itu hitungan di data
lama, bukan janji: mode yakin juga bagus di data lama, lalu rugi dengan uang asli.

Jadi pakai hanya uang yang siap hilang. Perintahnya menanyakan dua hal, lalu
menunggu kata SETUJU:

1. **Batas rugi total.** Paling sedikit $18, cukup untuk satu pembelian di 97 sen.
   Paling banyak sebesar rugi maksimum per hari.
2. **Berhenti sendiri sesudah untung berapa.** 0 = jalan terus sampai sisa batas
   ruginya tidak cukup untuk satu pembelian.

Yang perlu diketahui:

- **Batas ruginya sendiri.** Pembelian yang modalnya lebih besar daripada sisanya
  tidak dikirim. Kalau sisanya tidak cukup lagi, atau untungnya tercapai, tidak ada
  ronde baru sampai perintah itu dijalankan lagi.
- **Rugi maksimum per hari** (`DAILY_LOSS_USD`, $30) tetap untuk semua uang asli
  bersama. Kalau sisanya kurang dari satu pembelian, martingale jeda sampai tengah
  malam. `MAX_TRADE_USD` tidak berlaku di sini.
- **Flip pengaman selalu boleh**, juga sesudah batas hari itu tercapai, karena hanya
  mengecilkan rugi. Kalau harganya langsung melompati 85 sen, atau tidak ada
  penjualnya, flipnya tidak terjadi dan seluruh modal ronde itu bisa hilang.
- **Harga batas ordernya** 0,5 sen di atas harga yang terlihat (paling mahal 97
  sen), dan 3 sen untuk flip (paling mahal 85 sen). Yang dibayar harga penjualnya.
  Yang baru terisi sebagian dilengkapi selama syaratnya masih terpenuhi.
- **Satu order dalam satu waktu.** Yang berikutnya menunggu nasib yang sebelumnya
  terbaca di catatan Kalshi. Kalau jawabannya hilang, tidak dibeli lagi.
- **Posisi aktif** ada di tab Martingale, di kartu BTC, dan di `kbot status`: total
  kontrak UP dan DOWN, modalnya, dan hasilnya kalau selesai UP atau DOWN. Di
  aplikasi Kalshi tiap pasang UP dan DOWN langsung dibayar $1, jadi di sana hanya
  terlihat selisihnya.
- **PnL live** adalah nilai posisi itu di harga sekarang, dikurangi modalnya. Naik
  turun tiap detik, dan bot tidak menjual, jadi hasil pastinya baru keluar sesudah
  rondenya selesai. Baru setelah itu masuk ke hasil hari ini dan sejak mulai.
- **Jangan menjual posisinya sendiri** di aplikasi Kalshi selama rondenya berjalan.
  Bot mengira posisi itu masih ada, lalu flip pengamannya menjadi posisi baru.
- Selama menyala, simulasi martingale berhenti dulu. Cara lain tetap seperti
  sebelumnya, kecuali uang asli penuh di bawah, yang ikut berhenti.
- **Berhenti:** `kbot simulasi martingale` hanya untuk cara ini, `kbot simulasi`
  untuk semuanya.

### Penuh: `MODE=live`

Isi `MODE=live` dan `TRIAL_USD=0` di `.env`, lalu `kbot ulang` dan `kbot cek`.

Order asli baru dikirim setelah simulasi **terbukti untung**: minimal 100
transaksi semua koin, t >= 3, dan koin itu sendiri tidak sedang rugi. Izinnya
menutup lagi kalau 100 transaksi terakhir merugi. Batas bawaan: $10 atau 2%
saldo per pasar, dan rugi maksimum $30 per hari untuk semua pasar (dihitung
ulang tiap 00:00 WIB).

## Belum teruji

- Mode yakin menunggu simulasinya dan modal tumbuh: baru diuji dengan akun dan
  pasar tiruan.
- Pasar 5 menit, mode tengah, dan martingale dengan uang asli: jalur ordernya diuji
  dengan data Kalshi yang asli, tapi ordernya sendiri tiruan.
- Kabar Telegram: baru diuji dengan server tiruan. `kbot telegram` sendiri mengirim
  satu pesan tes.
- Komoditas, indeks, forex: baru diuji dengan data tiruan, karena bursanya
  tutup saat bot dibuat (akhir pekan).

## Pengembang

`python -m pytest` menjalankan tes.
