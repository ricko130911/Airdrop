# Airdrop: BTC 5M Sniper

Bot sinyal + dashboard web untuk market prediksi **"BTC Naik atau Turun dalam 5 menit"** (Binance),
juga market 5 menit **ETH** dan **BNB** (lihat [Multi-aset](#multi-aset-btc-eth-bnb)).
Di detik-detik terakhir setiap ronde, bot menghitung peluang harga akhir BTC berada di atas atau di
bawah **"Harga yang Perlu Dikalahkan"**. Bot memberi sinyal **TEMBAK NAIK / TEMBAK TURUN** hanya
jika peluangnya sangat tinggi **dan** jarak harga ke target lebih besar dari lonjakan terbesar yang
pernah terjadi 30 menit terakhir.

> **Penting:** tidak ada bot yang bisa *pasti* menang. Bot ini memilih momen paling aman berdasarkan
> data, tapi pasar bisa melakukan hal yang belum pernah terjadi. Bot tidak memasang order; eksekusi
> tetap manual di aplikasi. Pakai modal yang siap hilang.

## Pasang di VPS (dashboard web 24 jam)

Untuk VPS Ubuntu 22.04/24.04 (contoh: Vultr). Masuk sebagai **root**, lewat tombol **View Console**
di Vultr atau lewat SSH (mis. Termux: `ssh root@IP-VPS`), lalu jalankan:

```bash
curl -fsSL https://raw.githubusercontent.com/ricko130911/Airdrop/ccr-17c7616f-3w83ve/deploy/install.sh | bash
```

Installer otomatis:

1. Memasang Python, Git, Caddy (web server HTTPS) dan firewall (port 22, 80, 443).
2. Mengambil kode bot ke `/opt/airdrop` dan menjalankannya sebagai layanan systemd `btc5m-bot`
   dengan user khusus (bukan root). Bot hidup lagi otomatis jika VPS restart.
3. Membuat **password dashboard** acak (disimpan di `/etc/btc5m-bot.env`).
4. Membuka dashboard di **HTTPS** gratis: `https://IP-DENGAN-STRIP.sslip.io`
   (contoh: `https://45-63-124-219.sslip.io`).

Di akhir, layar menampilkan alamat dashboard, user `admin`, dan password-nya (hanya saat instal pertama;
saat update password tidak dicetak lagi, jadi output update aman untuk dibagikan).

| Perlu | Perintah |
|---|---|
| **Bot siap membeli?** | `btc5m-cek --singkat`: ya atau belum, sebabnya, dan cara memperbaikinya, plus pembelian terakhir dan hasil 24 jam |
| **Nyalakan / hentikan pembelian** | `btc5m-nyala` / `btc5m-mati` (sama dengan tombol auto-tembak di dashboard; bot dan dashboard tetap hidup) |
| **Cek VPS & bot sehat?** | `btc5m-cek` (jawaban di atas, lalu server, layanan, dashboard, data tiap aset, auto-tembak, Telegram, log 1 jam) |
| **Cek LIVE uang asli** | `btc5m-live` (sekali) atau `btc5m-live --pantau` (diperbarui tiap 5 detik, Ctrl+C keluar) |
| **Riwayat simulasi** | `btc5m-sim` (24 jam terakhir), `btc5m-sim --jam 0` (semua), `--baris 100` (riwayat lebih panjang). Di dashboard: kartu **🧪 Riwayat simulasi** (24 jam / Semua), terpisah dari buku uang asli |
| **Mode Rutin** | `btc5m-rutin` (24 jam terakhir), `--jam 6`, `--jam 0` (semua): berapa kali beli, berapa yang terjual cepat, menang/kalah tiap cara beli & market, dan adu aturan beli |
| **Bot belajar** | `btc5m-belajar`: berapa ronde yang sudah dicatat, apa yang dipelajari, dan apakah sudah dipakai |
| Lihat log bot (order, hasil, peringatan) | `journalctl -u btc5m-bot -f` |
| Restart bot | `systemctl restart btc5m-bot` |
| Update ke versi terbaru | jalankan ulang perintah instal (password & jurnal tetap) |
| Lihat password dashboard | `grep ^BOT_DASHBOARD_PASSWORD /etc/btc5m-bot.env` |
| Ganti password dashboard (acak) | `P=$(openssl rand -base64 24 \| tr -d '/+=' \| cut -c1-16); sed -i "s/^BOT_DASHBOARD_PASSWORD=.*/BOT_DASHBOARD_PASSWORD=$P/" /etc/btc5m-bot.env && systemctl restart btc5m-bot && echo "Password baru: $P"` |
| Notifikasi Telegram | isi `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` (tanpa `#`) di `/etc/btc5m-bot.env`, tes dengan `btc5m-telegram-tes`, lalu `systemctl restart btc5m-bot`. Hanya order live uang asli yang dikirim: beli (terisi), terjual, menang/kalah, order gagal |

### Cek apakah VPS / bot mati

1. **Tanpa login (dari HP):** buka `https://IP-DENGAN-STRIP.sslip.io/healthz`. Jawaban `ok` = VPS, HTTPS
   dan bot hidup. `macet: ...` = bot hidup tapi loop-nya berhenti (jalankan `systemctl restart btc5m-bot`).
   Di belakangnya tertulis `beli: siap` atau `beli: tertahan (sebabnya)` dan versi kodenya, tanpa angka uang.
   Halaman tidak terbuka sama sekali = VPS mati atau HTTPS bermasalah → cek panel Vultr.
2. **Panel Vultr:** status server harus **Running**. Jika macet, tekan **Restart**. Bot menyala sendiri
   setelah VPS hidup (layanan systemd aktif otomatis, dan dimulai ulang 5 detik setelah crash).
3. **Lewat Termux (SSH):** `btc5m-cek` memeriksa semuanya dan menulis **KESIMPULAN** di akhir.
4. **Peringatan otomatis saat VPS mati:** VPS yang mati tidak bisa mengirim pesan sendiri, jadi pakai
   pemantau dari luar, mis. UptimeRobot (gratis): buat monitor **HTTP(s) - Keyword**, URL
   `https://IP-DENGAN-STRIP.sslip.io/healthz`, kata kunci `ok`, interval 5 menit, lalu hubungkan ke
   aplikasi/e-mail/Telegram di menu *Alert Contacts*. `/healthz` tidak butuh password dan tidak
   membocorkan data.
5. **Log berisi `Address already in use`:** port dashboard lokal (bawaan 8080) dipakai program lain di VPS
   yang sama, sehingga bot gagal hidup dan dicoba ulang tiap 5 detik tanpa henti (20 Des: ±2,5 hari, restart
   ke-36.063). Jalankan ulang perintah instal: installer kini memilih port kosong (8090–8199), menyimpannya
   sebagai `BOT_PORT` di env, dan memperbarui Caddy, `btc5m-live` & `btc5m-cek`. Cek pemakai port:
   `ss -ltnp | grep 8080`.

### Bot hidup tetapi tidak membeli

Bot yang hidup belum tentu membeli: 26–27 Desember bot hidup 21 jam tanpa satu pun pembelian, dan tidak ada yang
memberi tahu. Sejak itu jawabannya sama di empat tempat:

- **Dashboard:** kotak di paling atas, hijau "Siap membeli pakai uang asli" atau merah "Bot TIDAK membeli" dengan
  sebabnya. Mematikan tombol auto-tembak sekarang ditanya dulu, supaya tidak mati karena tersentuh.
- **Setiap update:** installer menulis jawabannya sebelum update (beserta order yang ditolak, gangguan API, dan kapan bot
  sempat mati dalam 24 jam) dan sekali lagi di baris paling bawah.
- **`btc5m-cek --singkat`** kapan saja, dan `/healthz` tanpa login.
- **Telegram:** satu pesan bila uang asli diizinkan tetapi bot tertahan lebih dari 10 menit (tombol OFF, API Binance tidak
  tersambung, atau saldo di catatan bot habis), dan satu lagi saat bot siap membeli lagi.

| Sebab | Yang dilakukan |
|---|---|
| tombol auto-tembak OFF, atau `BOT_EDGE_NYATA=tidak` | `btc5m-nyala` |
| API Binance belum tersambung | dicoba lagi tiap 20 detik; bila tetap gagal: `btc5m-api-cek` |
| batas rugi / target harian tercapai | lanjut sendiri jam 00.00 |
| rem otomatis | lanjut sendiri setelah hasil simulasinya pulih |

**Keamanan:** setelah instal, segera ganti password root VPS dengan `passwd`, apalagi jika password
lama pernah terlihat di screenshot. Lebih aman lagi pakai SSH key.

### Isi dashboard

- **Hitung mundur** ronde (berubah kuning di jendela tembak, merah di detik terakhir).
- **Harga live**, harga yang perlu dikalahkan (dengan tanda ✓ jika REST dan WebSocket cocok),
  selisih, dan gerak wajar sisa waktu.
- **Kartu sinyal**: MENUNGGU → SIAGA → **TEMBAK NAIK/TURUN** atau **BATAL**, plus batas harga maksimal
  yang layak dibeli. Bunyi alarm, getar dan notifikasi HP (tekan "Aktifkan suara & notifikasi").
- **Peluang Naik/Turun**, **penjaga lonjakan** (jarak ke target vs lonjakan terbesar).
- **Grafik harga ronde**: garis target, zona naik/turun, kerucut gerak wajar, jendela tembak.
- **Tab BTC / ETH / BNB** dengan harga, sisi unggul dan mode (💰 ASLI / 🧪 SIM) tiap aset.
- **Live per aset**: hasil uang asli tiap aset (taruhan, menang/kalah, win rate, hari ini, total) dan
  alasan Edge scan saat ini. Hanya hasil live; simulasi tidak ditampilkan.
- **Riwayat ronde**: target, harga akhir, hasil, dan **taruhan live** bot di ronde itu. Cocokkan dengan
  tab "Lampau" di app.
- **Koreksi target manual** jika angka di app berbeda, dan unduh jurnal CSV.

Warna NAIK (hijau-toska) dan TURUN (merah) sudah dicek aman untuk buta warna dan selalu disertai
ikon ▲/▼.

## Pakai dengan uang asli

Bot **tidak** memasang order; Anda yang menekan tombol di app. Bawaan dashboard: modal $100,
taruhan $20–$40, batas rugi harian $40 (ubah di kartu **Uang asli → Pengaturan modal & batas**).

Persiapan (sekali):
1. Buka dashboard di Chrome dan app Binance berdampingan (Android: *split screen*), atau pindah cepat
   antar-aplikasi. Tekan **"Aktifkan suara & notifikasi"**.
2. Di app, ganti slippage **"Otomatis | 10%"** ke serendah mungkin, atau pakai **Limit Order**.
   Slippage 10% bisa membuat Anda membeli jauh lebih mahal di detik terakhir.

Setiap sinyal:
1. Bunyi + kartu **TEMBAK NAIK/TURUN** muncul (rata-rata ±14 detik sebelum ronde berakhir).
2. Di app pilih sisi yang sama, isi **Jumlah USDT** sesuai saran ($20 / $30 / $40).
3. Lihat **"Untuk Dimenangkan"** di app. Beli hanya jika angkanya **≥ angka minimal di kartu sinyal**
   (artinya harga ≤ batas). Kurang dari itu → lewati.
4. Setelah membeli, isi **Jumlah USDT** dan **Untuk Dimenangkan** di kartu **Uang asli** → **Catat taruhan**.
   Bot menyelesaikan taruhan otomatis saat ronde berakhir dan menghitung saldo, untung/rugi, ROI.
5. Jika muncul **BATAL** sebelum Anda membeli → jangan beli. Jika batas rugi harian tercapai,
   dashboard menampilkan ⛔ dan saran taruhan menjadi $0: berhenti hari itu.

Saran taruhan: minimal saat jarak ke target 1–1,5× lonjakan terbesar, tengah 1,5–2,5×, maksimal ≥ 2,5×
(aturan kehati-hatian, bukan jaminan). Satu kekalahan $40 menghapus untung ±40–100 kemenangan
kecil, jadi patuhi batas harga dan batas rugi.

## Auto-tembak penuh lewat API Binance (opsional)

Bot bisa memasang order sendiri lewat **Binance Wallet Prediction Markets API** resmi, memakai
SDK resmi Binance (`binance-sdk-w3w-prediction`). Setiap sinyal TEMBAK:

1. Bot mencari market ronde berjalan dan membaca **target resmi** (`startPrice`) dari API.
   Target ini dipakai sebagai sumber utama, jadi pasti sama dengan app.
2. Bot meminta quote MARKET BUY sebesar saran taruhan ($20/$30/$40).
3. Bot menghitung **harga terburuk** (sudah termasuk biaya dan slippage). Order dikirim hanya jika harga
   itu ≤ batas layak. Jika tidak, ronde dilewati.
4. Order dikirim sebagai **MARKET FOK** (terisi penuh seketika atau batal). Status dicek di riwayat
   order, lalu taruhan otomatis tercatat di kartu **Uang asli**.
5. Kemenangan yang sudah bisa diklaim **diklaim otomatis** (redeem) tiap menit.

Pengaman: bawaan mode `off`. Mode `simulasi` melakukan semua langkah kecuali mengirim order. Tombol
**ON/OFF** di dashboard bawaannya OFF. Order tidak dikirim jika batas rugi harian tercapai, sinyal sudah
BATAL, sisa waktu < 1 detik, atau sisi Naik/Turun tidak dikenali dengan pasti. API key tidak pernah
ditampilkan di log atau dashboard.

### Langkah aktivasi

1. **Di app Binance:** selesaikan verifikasi identitas, buat **Prediction Account**, dan selesaikan
   **Prediction SAS authorization**.
2. **Buat API key** di Binance → Akun → API Management:
   - aktifkan izin **Prediction Trading** (dan Read);
   - **batasi IP** ke IP VPS (`45.63.124.219`);
   - **jangan** aktifkan izin withdrawal.
3. **Simpan kunci di VPS, bukan di chat.** Login VPS dari Termux, lalu:
   ```bash
   nano /etc/btc5m-bot.env
   ```
   Hapus tanda `#` dan isi:
   ```
   BINANCE_API_KEY=isi_api_key_anda
   BINANCE_API_SECRET=isi_secret_anda
   BOT_AUTO_MODE=simulasi
   ```
   Simpan dengan Ctrl+O, Enter, lalu Ctrl+X.
4. **Cek koneksi (tanpa order):** `btc5m-api-cek`. Hasilnya menampilkan wallet, saldo, market BTC
   5 menit, target resmi vs target bot, dan contoh quote $1. Jika ada `[GAGAL]`, ikuti petunjuknya.
5. Jalankan `systemctl restart btc5m-bot`, lalu nyalakan tombol **🤖 Auto-tembak** di dashboard.
   Biarkan mode **simulasi** berjalan beberapa jam dan periksa log "🧪 SIMULASI" di Aktivitas bot.
6. Jika hasil simulasi sesuai, ubah `BOT_AUTO_MODE=nyata` di file yang sama, jalankan
   `systemctl restart btc5m-bot`, lalu nyalakan tombolnya (ada konfirmasi).

Untuk mematikan seketika: matikan tombol di dashboard, atau ubah ke `BOT_AUTO_MODE=off` lalu restart.

Catatan:
- Jika `btc5m-api-cek` menyebut **lokasi diblokir (451)**, server VPS berada di negara yang tidak
  dilayani API Binance. Pindahkan VPS ke lokasi yang dilayani.
- Market dicari otomatis lewat pencarian. Jika tidak ketemu, isi `BINANCE_PREDICTION_TOPIC_ID`
  dengan ID topik market BTC 5 menit.
- Opsi lain: `BOT_SLIPPAGE_BPS` (bawaan 100 = 1%), `BINANCE_FUNDING_SOURCE` (`MPC` = Binance Wallet,
  `CEX` = saldo exchange), `BINANCE_ACCOUNT_TYPE` (`SPOT`/`FUNDING`).

### Order gagal (status FAILED)

Order dikirim sebagai MARKET **FOK**: terisi penuh di harga yang diterima, atau batal seluruhnya.
Jika order book berubah antara quote dan eksekusi (biasanya karena pemain lain mengambil harga murah
lebih dulu), Binance membatalkan order dengan status FAILED. Alasan dari riwayat order hanya
"Failed to execute the market order" (vendor PREDICT_FUN), dengan status akhir ±10–15 detik setelah
dikirim. Uang tidak terpakai.

Order gagal **tidak memakai uang**; kerugiannya hanya peluang yang terlewat. Kegagalan tidak bisa
dibuat nol, karena perlindungan harga FOK memang harus membatalkan order bila harga sudah lewat batas
layak. Yang bisa dilakukan adalah membuat lebih banyak order terisi:

- **Toleransi harga otomatis sampai batas layak.** Bot mulai dari `BOT_SLIPPAGE_BPS` (1%), lalu
  menaikkannya sampai harga terburuk sama dengan **harga batas layak** Edge scan, maksimal
  `BOT_SLIPPAGE_MAKS_BPS` (bawaan 1500 = 15%; dulu 5%). Order jadi tetap terisi walau harga bergeser
  selama ±10–15 detik eksekusi, tetapi tidak pernah lebih mahal dari batas layak, jadi selisih
  minimal 3 poin terhadap model tetap terjaga.
- **Order bertahap (bawaan $8 per potongan).** Data order asli: order $10–20 gagal 55%, order ≤ $10
  hanya ±20–30%, sedangkan toleransi harga dan sisa waktu hampir tidak berpengaruh. Jadi taruhan normal
  yang lebih besar dari $10 dipecah. Contoh rencana $24,80 dikirim sebagai $8 → $8 → $8,80. Potongan
  berikutnya dikirim setelah potongan sebelumnya **TERISI** (±3 detik) dan peluang masih lolos semua
  syarat. Setiap potongan tetap memenuhi untung minimal per taruhan; bila $8 tidak cukup (harga tinggi),
  potongan dinaikkan, dan sisa yang terlalu kecil digabung. Total tidak pernah melebihi rencana awal,
  taruhan maks, saldo atau sisa batas rugi. Setiap potongan tercatat sebagai taruhan sendiri. Atur
  dengan `BOT_ORDER_PECAH` (8, 0 = satu order penuh).
- **Coba ulang 3x, lebih kecil** (`BOT_ORDER_ULANG=3`). Status order dicek tiap 1,5 detik. Jika
  FAILED saat ronde masih berjalan, bot memindai lagi dan menembak lagi hanya bila semua syarat masih
  lolos, dengan jumlah **60% dari percobaan sebelumnya** (minimal taruhan minimal) supaya muat di
  likuiditas yang tersisa. Telegram "Order gagal" hanya dikirim untuk kegagalan akhir.
- **Catatan order** di `data/order_live.csv` (terisi/gagal, harga quote, harga terburuk, toleransi,
  lama proses, dan kolom **detail** dari riwayat order Binance: persen terisi, biaya, dan kolom alasan
  bila ada), plus likuiditas order book dan harga jual termurah saat order dikirim. Ringkasannya
  tampil di `btc5m-live` dan di kartu Live per market ("gagal terakhir: ..."). Bila quote dengan
  toleransi lebar ditolak API, alasannya dicatat di kolom **catatan**.
- **`btc5m-order`**: analisis kapan order gagal. Hasilnya dipecah per sisa waktu, ruang harga (quote vs
  batas), toleransi, harga, jumlah, jumlah ÷ likuiditas, percobaan ke-, dan durasi market. Ada juga
  "Kesimpulan otomatis" yang menandai kelompok yang gagalnya jauh di atas rata-rata. Satu market saja:
  `btc5m-order --market "BTC 5m"`. Hanya 24 jam terakhir (mis. sesudah update): `btc5m-order --jam 24`.
- **Quote "lacks enough liquidity"** sering berarti lapisan termurah order book tipis sehingga order
  tidak bisa terisi dalam toleransi 1%, padahal masih ada penjual di bawah harga batas. Bot langsung
  meminta quote lagi dengan toleransi sampai harga batas layak sebelum menyerah.

### Kenapa jarang membeli?

`btc5m-live` dan kartu Live per market menampilkan **"Peluang lolos model sejak bot mulai"**: setiap
ronde di mana harga app lebih murah dari model (selisih ≥ 3 poin, lolos uji stres) dan hasilnya:
order dikirim, likuiditas kurang, harga di atas batas, taruhan < minimal, atau batas per waktu
selesai. Dari situ terlihat pengaturan mana yang paling sering menahan pembelian.

- Jendela pindai: 5m = 180 dtk terakhir, **15m = 300 dtk**, **1h = 600 dtk** (`BOT_EDGE_START`,
  `BOT_EDGE_START_15M`, `BOT_EDGE_START_1H`). Uji stres ×1.5 makin ketat saat sisa waktu panjang.
- `BOT_MAX_TARUHAN_PER_RONDE` = batas taruhan **besar** per waktu selesai, gabungan semua market. Satu aset
  tetap maksimal 1 taruhan besar per waktu selesai (5m/15m/1h satu aset memakai harga akhir yang sama).
  Taruhan $2 tidak terkena batas ini (lihat "Taruhan $2 bebas" di bawah).

## Strategi Edge scan (bawaan)

Data order book asli menunjukkan bahwa di 20 detik terakhir, sisi yang hampir pasti menang **tidak punya
penjual**. Bot lain sudah antre membeli di 99¢ (±$5.000–$10.000), dan harga maksimal memang 99¢.
Jadi tembak detik akhir hampir tidak pernah bisa terisi. Edge scan mencari peluang lebih awal:

- **Jendela pindai:** sisa 180 → 10 detik, setiap detik.
- **Beli hanya jika:** peluang model ≥ 80%, harga jual termurah di app ≤ peluang − 3 poin (tetapi selisih
  > 25 poin dianggap data salah), **uji stres** (volatilitas ×1,5) masih ≥ harga, BTC tidak sedang
  bergerak cepat ke arah target, target resmi API tersedia, dan harga live dari WebSocket.
- **Mode Seimbang (bawaan):** taruhan normal memakai ¼ Kelly sampai taruhan maksimal, supaya untung
  per taruhan bisa $2–$5 saat harga app jauh lebih murah dari model. Tembakan kecil tetap hanya naik
  di atas taruhan minimal bila peluang **uji stres** (volatilitas ×1,5) ≥ 90%, lalu bertahap sampai
  taruhan maksimal di ≥ 97% (contoh $2–$20: uji stres 88% → $2, 93% → ±$9,70, 97% → $20). Telegram
  menampilkan "model X%, uji stres Y%".
- **Mode hati-hati (opsional):** `BOT_HANYA_PASTI=ya` memakai aturan uji stres di atas untuk **semua**
  taruhan (taruhan besar hanya bila arah pasti). Versi tengah:
  `BOT_HANYA_PASTI=ya`, `BOT_PASTI_MULAI=0.80`, `BOT_PASTI_PENUH=0.95`. Ambang diatur dengan
  `BOT_PASTI_MULAI` (0.90) dan `BOT_PASTI_PENUH` (0.97).
- **Aset yang sering kalah hanya taruhan minimal:** bila satu aset kalah lebih dari 1 kali di 10 ronde
  uang asli terakhirnya (semua durasi), aset itu hanya boleh taruhan minimal sampai rekornya membaik.
  Rekor dan rapor dihitung **per ronde market**: beberapa order di ronde yang sama (order bertahap,
  tembakan kecil + tambahan) dihitung satu hasil.
  Untuk aset itu untung minimal diturunkan ke $0,40 (taruhan $2 hanya dibeli di harga ≤ ±83¢).
  Dashboard dan `btc5m-live` menulis "rekor BNB: 3 kalah dari 10 ronde terakhir". Atur dengan
  `BOT_REKOR_TARUHAN` (10) dan `BOT_REKOR_MAKS_KALAH` (1); `BOT_REKOR_TARUHAN=0` mematikannya.
- **Rapor market: modal besar hanya untuk market yang terbukti.** Dua aturan lain juga membatasi ke
  taruhan minimal (untung minimal $0,40):
  - **Market rugi:** market (aset + durasi, mis. BNB 15m) yang totalnya rugi di 10 ronde terakhirnya.
    Pesannya "rapor BNB 15m: rugi $18.64 di 5 ronde terakhir". Normal lagi setelah 10 ronde
    terakhirnya untung. Atur dengan `BOT_REKOR_MARKET` (10, 0 = mati).
  - **Masa uji:** aset yang belum punya 5 taruhan uang asli selesai (mis. saham baru). Pesannya
    "masa uji SPY: baru 1/5 taruhan uang asli". Atur dengan `BOT_BUKTI_TARUHAN` (5, 0 = mati).
- **Ukuran taruhan:** ¼ Kelly dari saldo, dibatasi taruhan min/maks (atur di dashboard, mis. $10–$20),
  sisa batas rugi harian, saldo dan likuiditas order book. Keunggulan yang terlalu kecil dilewati.
  **Taruhan minimal dipegang ketat:** jika likuiditas, saldo atau sisa batas rugi harian hanya cukup untuk
  kurang dari minimal, tembakan dilewati (bot tidak membeli lebih kecil).
- **Disiplin:** maksimal 1 tembakan normal per aset per waktu selesai, batas rugi harian, dan jeda
  30 menit setelah kalah. **Kalah besar** menjeda semua market. **Kalah taruhan kecil** (tembakan kecil
  atau ≤ 1,25× taruhan minimal) hanya menjeda aset itu; market lain tetap jalan.
- **Simulasi dulu:** bawaannya simulasi dengan pembukuan terpisah (`data/simulasi*`). Di dashboard
  hasilnya ada di kartu **🧪 Riwayat simulasi**, terpisah dari buku uang asli; aset yang masih simulasi
  ditandai 🧪 SIM di tabnya. Uang asli hanya jika `BOT_EDGE_NYATA=ya` **dan** `BOT_AUTO_MODE=nyata`.

Pindah ke uang asli setelah hasil simulasi meyakinkan:
```bash
sed -i 's/^BOT_EDGE_NYATA=.*/BOT_EDGE_NYATA=ya/' /etc/btc5m-bot.env && systemctl restart btc5m-bot
```
Kembali ke simulasi: ganti `ya` menjadi `tidak`. Opsi lanjutan: `BOT_EDGE_MIN_EDGE` (0.03),
`BOT_EDGE_MIN_PROB` (0.80), `BOT_EDGE_START` (180), `BOT_EDGE_END` (10), `BOT_EDGE_KELLY` (0.25),
`BOT_EDGE_STRESS` (1.5), `BOT_EDGE_COOLDOWN` (1800 detik). Strategi lama: `BOT_STRATEGY=snipe`.

Ini belum terbukti menguntungkan. Model bisa salah, dan pemain lain di market ini juga cepat.
Selisih harga yang muncul bisa berarti pasar tahu sesuatu yang tidak dilihat model. Itulah alasan
simulasi dijalankan dulu.

### Mode Rutin: BTC 5 & 15 menit, $1, dijual otomatis begitu untung (sejak 27 Des)

Di 3 menit terakhir bot membeli dengan salah satu dari dua cara, lalu **menjual lembarnya lagi begitu untung bersihnya
minimal 10%**, tanpa menunggu ronde selesai.

| Cara beli | Kapan |
|---|---|
| **Arah kuat** | peluang model minimal 85% (`BOT_RUTIN_PELUANG`, di VPS 88%) dan harga app 3–25 poin di bawahnya |
| **Beli murah** (`BOT_BELI_MURAH=ya`) | harga app 10–50¢, padahal sisi itu sedang unggul di Binance dan peluangnya 10–30 poin di atas harga app; sisa waktu minimal 30 detik |

**Jual cepat** (`BOT_JUAL_UNTUNG=10`):

- Tiap detik bot menghitung berapa yang diterima bila lembarnya dijual sekarang ke pembeli di app, sudah dipotong biaya
  beli dan jual. Begitu untungnya minimal 10%, order jual dikirim. Bila harganya bergerak sesudah itu, order tetap batal
  bila untungnya jadi kurang dari 5%.
- **Tidak pernah dijual rugi.** Yang tidak pernah sampai +10% ditahan sampai ronde selesai: menang dibayar penuh, kalah
  hilang semuanya. Menjual rugi lebih awal (potong rugi) juga diuji, dan semua bentuknya lebih buruk.
- Setelah terjual, bot boleh membeli sekali lagi di waktu selesai yang sama. Paling banyak 2 pembelian, tidak pernah
  dua-duanya dipegang bersamaan.
- Yang dijual hanya lembar yang dibeli bot. Lembar yang Anda beli sendiri lewat app di market yang sama tidak ikut
  terjual, dan bila Anda menjual sendiri lembar milik bot, hasilnya ikut tercatat.
- Order jual yang tidak terisi dicoba lagi, paling banyak 10 kali. Bila Binance menolak karena jumlahnya terlalu kecil,
  lembarnya ditahan sampai ronde selesai dan dikabarkan ke Telegram. Bot yang di-restart di tengah penjualan memeriksa
  dulu riwayat ordernya, jadi tidak pernah menjual dua kali.

**Hasil uji** (BTC 5m + 15m, 3–25 Desember, transaksi asli Predict.fun, $1 per pembelian; hasil per hari ikut besar
taruhan):

| | Pembelian per hari | Menang : kalah | Hasil per dolar | Untung per hari | Hari terburuk |
|---|---|---|---|---|---|
| **Keduanya** | 52 | 4,9 : 1 | +5,3% ±1,5 | **+$2,7** | −$6 |
| Arah kuat saja | 27 | 8,8 : 1 | +7,0% ±1,6 | +$1,9 | −$2 |
| Beli murah saja | 28 | 3,2 : 1 | +3,5% ±2,5 | +$1,0 | −$10 |
| **Keduanya, lewat mesin bot** (mesin yang sama dengan uang asli) | 39 | 4,9 : 1 | +5,2% ±1,8 | **+$2,0** | −$6 |

- 18 dari 23 hari untung, turun terdalam dari puncaknya ±$10. Tiga perempat pembelian terjual sebelum ronde selesai,
  biasanya 19 detik setelah dibeli dan untung 18%.
- **Bukan jaminan.** Di 28 jam yang tidak dipakai saat merancang aturannya (26 Desember 16.12 – 27 Desember 20.20 WIB,
  akhir pekan), hasilnya sekitar impas: lewat mesin bot 142 pembelian, 104 untung / 38 rugi, +$1,6; dengan cara hitung
  tabel di atas 171 pembelian dan −$3,8. "Beli murah" sendiri hampir impas dan paling berisiko, jadi rem otomatisnya
  terpisah: bila cara itu merugi, uang aslinya istirahat dan "arah kuat" tetap jalan.
- **Satu kekalahan menghapus ±5 kemenangan**, karena menang dijual di sekitar +18% sedangkan kalah −100%. Dengan target
  +10% impasnya 10 menang : 1 kalah bila semua untungnya pas 10%.
- **Target lain:** +8% → 5,2 : 1 dan +$2,4 per hari; +15% → 4,0 : 1 dan +$2,7; +20% → 3,1 : 1 dan +$1,7. Ditahan sampai
  selesai: +$2,9, tetapi hanya 1,7 : 1 dan hari terburuknya −$11. Jadi jual cepat tidak menambah untung rata-rata; yang
  membaik adalah seringnya menang dan naik turunnya.
- **Asal beli murah selalu rugi**, walaupun sering menang. Contoh BTC 5m: beli semua yang 30–50¢ lalu jual di +10% menang
  81% kali, tetapi hasilnya −9% per dolar. Karena itu bot hanya membeli murah saat Binance sudah memihak sisi itu.

```bash
BOT_JUAL_UNTUNG=10            # jual begitu untung bersih segini persen; 0 = tahan sampai ronde selesai
BOT_BELI_MURAH=ya             # tidak = hanya "arah kuat"
BOT_RUTIN_TARUHAN=1           # jumlah tetap per pembelian
```

#### Aturan "arah kuat"

Bot membeli saat arahnya sudah kuat tetapi harga app belum menyusul. Syaratnya sama dengan Edge scan yang dipakai bot sejak
awal Desember, tetapi taruhannya tetap dan tidak ada jeda setelah kalah. Hasil uji di bagian ini memakai $5 per pembelian
dan **tanpa** jual cepat.

| Syarat | Nilai | Alasannya |
|---|---|---|
| Sisa waktu | 180–10 detik, sama untuk 5m, 15m, dan 1h | jendela yang diuji |
| Peluang model | minimal 85% | di bawahnya untungnya lebih tipis dan naik turunnya lebih besar |
| Harga app | 3–25 poin di bawah peluang model | selisih ini sumber untungnya; di atas 25 poin biasanya data yang tertinggal |
| Harga termahal | ±89¢, bila jual cepat aktif | di atasnya untung bersih 10% tidak mungkin tercapai |
| Uji stres | tetap di atas harga app bila pasar 1,5x lebih liar | membuang arah yang terlihat pasti hanya karena pasar baru saja sepi |
| Gerak 5 detik terakhir | tidak sedang cepat melawan arah | harga bisa sedang berbalik |

- **Hasil uji (26 Des).** 531 jam, 3–25 Desember, transaksi asli Predict.fun di blockchain dan harga Binance per transaksi.
  BTC 5m + 15m, $5 per pembelian, order terisi di transaksi berikutnya setelah jeda 1,5 detik, batal bila harganya sudah
  naik lebih dari 2¢:

  | | 3–15 Des | 16–25 Des | Gabungan |
  |---|---|---|---|
  | Pembelian per hari | 32 | 42 | 37 |
  | Menang / kalah | 299 / 66 | 367 / 77 | 666 / 143 (4,7 : 1) |
  | Hasil per dolar | +5,4% ±2,7 | +6,0% ±2,5 | +5,7% ±1,8 |
  | **Untung per hari** | **+$8,8** | **+$12,4** | **+$10,6** |

  18 dari 23 hari untung. Hari terburuk −$14, terbaik +$49, turun terdalam dari puncaknya $37, paling banyak 4 kalah
  beruntun.
- **Diuji juga dengan anggapan yang lebih ketat.** Order terisi di harga terburuk blok itu, atau baru di blok ke-2 atau
  ke-3: hasilnya tetap +4,1% sampai +6,9% per dolar (+$7 sampai +$12 per hari) dan positif di kedua periode. Tanpa 5
  kemenangan terbesarnya: +4,7%.
- **Gladi lewat mesin bot** (mesin yang sama dengan uang asli, 257 jam, 15–26 Desember): 253 pembelian atau 24 per hari,
  210 menang / 43 kalah (4,9 : 1), +7,0% ±3,7 per dolar, +$8,3 per hari. Di gladi harga app hanya terlihat sesaat setelah
  ada transaksi, jadi pembeliannya lebih sedikit. Perkiraan yang wajar dengan $5: **+$7 sampai +$11 per hari, rata-rata**.
  Kira-kira 1 dari 5 hari tetap minus, dan hasil uji bukan jaminan.
- **Kenapa hanya BTC.** Aturan yang sama di market lain belum terbukti untung, jadi tetap di simulasi:

  | Market | Hasil per dolar | |
  |---|---|---|
  | BTC 5m | +5,4% ±2,0 | uang asli |
  | BTC 15m | +6,8% ±4,3 | uang asli, ±5 pembelian per hari |
  | ETH 5m | +2,1% ±2,4 | simulasi |
  | ETH 15m | −7,4% ±7,7 | simulasi |
  | BNB 5m & 15m | 0% ±1,6 | simulasi |
  | BNB 5m & 15m, minimal 88% | +3,2% ±1,7, tetapi 0–1% bila ordernya terisi satu blok lebih lambat | simulasi |
  | 1 jam | belum diuji | simulasi |

- **Peluang minimal lain** (`BOT_RUTIN_PELUANG`, BTC 5m + 15m). `0` berarti 85:

  | Nilai | Pembelian per hari | Menang : kalah | Untung per hari | Turun terdalam |
  |---|---|---|---|---|
  | `80` | 52 | 3,6 : 1 | +$12,4 | $72 |
  | `0` (85) | 37 | 4,7 : 1 | +$10,6 | $37 |
  | `88` | 28 | 6,7 : 1 | +$12,3 | $23 |
  | `90` | 22 | 6,9 : 1 | +$7,7 | $32 |

  Nilai `88` juga digladi lewat mesin bot: 186 pembelian (17 per hari), 161 menang / 25 kalah (6,4 : 1), +9,1% ±4,2 per
  dolar, +$7,9 per hari. Dengan anggapan pengisian yang lebih ketat: +7,2% sampai +9,7% per dolar.

- **Kalah itu biasa.** Rata-rata harganya 78¢: menang +$1,4, kalah −$5. Kira-kira 1 dari 6 pembelian kalah, dan satu
  kekalahan tertutup oleh ±4 kemenangan.
- **Satu posisi per koin per waktu selesai.** Ronde 5m dan 15m yang selesai bersamaan memakai harga akhir yang sama,
  jadi dua pembelian di sana sama saja dengan satu taruhan dua kali lipat. Membeli lagi hanya boleh setelah yang pertama
  terjual. Market 1 jam punya jatah sendiri.
- **Pengaman.** Order tidak pernah terisi lebih dari 2¢ di atas harga yang dilihat, dan batal bila peluang terbarunya sudah
  di bawah harga itu. Pengaman lama (batal saat peluang turun 3 poin) membuang seperempat untungnya di uji. Order yang
  tidak terisi tidak memakai uang dan dicoba lagi sampai 3 kali. Batas rugi harian dan target harian tetap berlaku.
- **Rem otomatis**, terpisah untuk "arah kuat" dan "beli murah". Bila 60 taruhan terakhir atau lebih (maks 150, 4 hari)
  jelas merugi, uang asli cara itu istirahat, lanjut di simulasi, dan jalan lagi sendiri setelah hasilnya pulih. Tidak
  dipakai di mode ini: Kelly, jeda setelah kalah, rekor/rapor, balik arah.
- **Jumlah taruhan.** Dalam 2¢ dari harga termurah, order book BTC biasanya memuat ±$394 (tengah-tengah) dan di 97% waktu
  minimal $20, jadi taruhannya masih bisa dinaikkan. Di ETH hanya ±$21. Naikkan setelah hasil uang aslinya terbukti, dan
  ingat: turun terdalamnya ikut membesar (±7x taruhan).
- **Uang asli** mengikuti `BOT_EDGE_NYATA` dan `BOT_EDGE_NYATA_ASET` (bawaannya `BTC-5M,BTC-15M`). Saham dan emas tetap Edge
  scan di simulasi.
- **Telegram** (uang asli saja): satu pesan tiap pembelian yang terisi dan satu pesan tiap hasilnya (terjual, menang, atau
  kalah), dicoba ulang ±2 menit bila jaringan terganggu. Order yang tidak terisi bukan pembelian, jadi tidak dikabarkan
  (jumlahnya ada di `btc5m-rutin`). Penolakan dari API, mis. saldo habis, dikabarkan paling banyak sekali per jam.
- **`btc5m-rutin`** menampilkan aturan yang dipakai, hasilnya per cara beli dan per market, berapa yang terjual sebelum
  ronde selesai, dan adu aturan di ronde yang sama tanpa uang (peluang minimal 80%, 85%, 90%). Hasil tiap aturan dicatat
  terpisah, jadi tidak tercampur. Penjualan yang untung dihitung sebagai menang.
- **Sambungan ke Binance terputus saat bot dinyalakan:** dicoba lagi tiap 20 detik. Sebelum 27 Des hanya dicoba sekali, dan
  bila gagal bot diam sampai di-restart (di log: `API prediksi belum siap`).

```bash
BOT_RUTIN=ya                  # tidak = kembali ke Edge scan biasa
BOT_RUTIN_ATURAN=kuat         # celah = aturan selisih harga (di bawah)
BOT_RUTIN_TARUHAN=1           # jumlah tetap per pembelian (tidak pernah di atas taruhan maks di dashboard)
BOT_RUTIN_PELUANG=0           # peluang model minimal (%), 0 = 85
BOT_RUTIN_TELEGRAM=semua      # ringkas = satu ringkasan per jam
BOT_EDGE_NYATA_ASET=BTC-5M,BTC-15M          # market uang asli
# lanjutan: BOT_MODEL_KOREKSI=tidak mematikan koreksi volatilitas model 5 & 15 menit
```

**Aturan selisih harga** (`BOT_RUTIN_ATURAN=celah`, dipakai 25–26 Des di BNB). Bot membeli begitu harga app + biaya minimal
5 poin di bawah *peluang gabungan*, yaitu campuran peluang model dan harga app yang bobotnya dipelajari dari tiap ronde.
Hasilnya **impas**, jadi tidak dipakai lagi untuk uang asli:

| BNB 5m + 15m, 257 jam, $5 | Tanpa penyaring seri | Dengan penyaring |
|---|---|---|
| Pembelian per hari | 61 | 31 |
| Menang / seri / kalah | 406 / 85 / 162 | 212 / 34 / 88 |
| Untung per hari | −$0,9 ±7,7 | +$0,2 ±5,7 |
| Turun terdalam dari puncaknya | $82 | $63 |

- **Hanya saat hampir pasti** (peluang gabungan minimal 90% atau 88%) juga tidak untung: 142 menang / 21 kalah dan
  −$2,9 ±2,4 per hari, atau 180 / 33 dan −$5,0 ±3,0 per hari.
- **Kenapa dulu terlihat untung ±$70–97 per hari.** (1) Koin tiap market ditebak dari gerak harganya, dan ±15% tebakannya
  salah. (2) Bila sesudah keputusan beli tidak ada transaksi, ordernya dianggap terisi di harga terakhir + 1 poin, padahal
  harga nyata berikutnya rata-rata 3,6 poin lebih mahal. Sekarang koin dikenali dari sumber harga resminya, dan order hanya
  terisi di transaksi yang benar-benar terjadi.
- **Seri.** Harga BNB melangkah $0,10, jadi 6,9% ronde 5 menitnya berakhir sama persis dengan target. Kedua sisi lalu
  dibayar 50¢ per lembar: di harga 68¢ itu −$1,32 dari $5. BTC dan ETH praktis tidak pernah seri.
- **Pengaturannya:** `BOT_RUTIN_SELISIH=5` (poin), `BOT_RUTIN_UNTUNG=20-150` (untung bila menang, %), `BOT_RUTIN_SERI=1.5` (5m:
  lewati bila perkiraan rugi karena seri sebesar ini, % taruhan), dan `BOT_RUTIN_PELUANG` (peluang gabungan minimal,
  0 = bebas).

**Cara lain yang juga diuji** di data yang sama dan tidak terbukti untung:

| Cara | Hasil per dolar |
|---|---|
| Tebakan mesin (*machine learning*) 5m, harga 40–84¢ | BTC −6 sampai −8%, BNB −1 sampai −3%, ETH −2% (±1,4) |
| Tebakan mesin 5m, harga 84–98¢ | BTC −1 sampai −2%, BNB +0,5 sampai +1,3%, ETH +0,1 sampai +0,7% (±0,8) |
| Memasang harga sendiri (order limit, tanpa biaya), semua koin | −1 sampai −14% |
| Sisi unggul di 90–97¢, BTC 5m / ETH 5m | −0,5% / −0,8% (±0,6) |
| Sisi unggul di 90–97¢ yang tidak rawan seri, BNB 5m | +0,6% ±1,2 lewat mesin bot |
| Asal membeli sisi yang lebih murah, BNB 5m | −13% (sisa 4 menit) sampai −34% (sisa 1 menit) |
| Rata-rata semua dompet lain di BTC 5m | −3,2% |

### Bot belajar dari hasil (bawaan aktif sejak 24 Des)

Bagian ini untuk Edge scan biasa, bukan Mode Rutin.

Di semua ronde model cukup akurat, tetapi bot hanya membeli saat harga app jauh lebih murah dari peluang
model, dan justru di ronde seperti itu pasar kadang lebih tahu. 23–24 Des: BTC+ETH yang dibeli menang 12
dari 20 (60%), padahal model yakin >= 80%. Karena itu bot sekarang belajar dari hasilnya sendiri:

1. **Mencatat** tiap ronde yang dipindai ke `data/belajar.csv` (peluang model, harga app, hasil akhir),
   termasuk yang tidak dibeli. Tidak menambah permintaan ke API.
2. **Belajar** seberapa besar model dan harga app masing-masing layak dipercaya (regresi logistik, mulai
   persis dari model lama, data lama pelan-pelan dilupakan, disesuaikan per aset). Diperbarui tiap 15 menit.
3. **Menguji diri**: tebakannya disimpan sebelum hasil ronde diketahui. Baru dipakai setelah >= 200 ronde
   dan >= 30 peluang layak beli, dan hanya selama tebakannya lebih baik daripada model lama.
4. **Hanya mengerem**: bisa menahan atau mengecilkan taruhan (uang asli dan simulasi). Tidak pernah menambah
   taruhan, menaikkan ukuran, atau melonggarkan batas. Mode pasti dan balik arah tidak dipengaruhi.

Akibatnya bot bisa **lebih jarang** membeli. Belajar tidak menjamin untung: bila pasar memang sudah benar,
hasil belajarnya adalah tidak membeli. Matikan: `BOT_BELAJAR=tidak`.

### Tembakan kecil $2 (lebih sering membeli) dan tambah taruhan

Saat arah **hampir pasti** (peluang model ≥ 90%) tetapi selisih harga hanya 1–3 poin (terlalu kecil
untuk taruhan normal), bot membeli **taruhan minimal** (bawaan $2; dinaikkan bila perlu supaya untung
bila menang ≥ untung minimal, lihat di bawah). Bila kemudian selisihnya membesar
sampai syarat normal (≥ 3 poin, peluang ≥ 80%), bot **menambah** di sisi yang sama dengan ukuran ¼ Kelly
(Telegram: "EDGE TAMBAH"). Bot tidak pernah membeli sisi yang berlawanan di ronde yang sama.

- Satu aset maksimal 1 tembakan kecil + 1 tambahan per waktu selesai; gabungan semua market maksimal
  `BOT_MAX_KECIL_PER_WAKTU` (4) tembakan kecil per waktu selesai.
- Kalah di tembakan kecil yang dinaikkan (> $2) hanya menjeda aset itu 30 menit; aset lain tetap jalan.
- Uji stres, target resmi API, harga live WebSocket dan batas rugi harian tetap berlaku. **Sisa batas
  rugi harian dihitung seolah semua taruhan yang masih terbuka kalah**, jadi beberapa taruhan bersamaan
  tidak bisa melewati batas rugi harian.
- Installer mengubah taruhan minimal ke **$2** satu kali (bila sebelumnya lebih besar). Bisa diubah
  lagi di dashboard.

```bash
BOT_EDGE_KECIL=ya                 # tidak = matikan tembakan kecil
BOT_MAX_KECIL_PER_WAKTU=4         # batas tembakan kecil yang DINAIKKAN (> $2) per waktu selesai
# lanjutan: BOT_EDGE_KECIL_MIN_PROB=0.90, BOT_EDGE_KECIL_MIN_EDGE=0.01
```

### Kembali ke taruhan besar seperti saat untung +$210 (aktif sejak 20 Des)

Permintaan pemilik: "lebih sering membeli seperti dulu sampai profit +$200". Mode pasti (di bawah) enam
hari tidak membeli sama sekali, dan untung ±$0,19 per menang butuh ±1.000 kemenangan untuk +$200.

Pada 10 Des 17:45 WIB (sebelum taruhan $2 bebas & balik arah) uang asli total **+$210,25**, 86 menang /
21 kalah. Per market saat itu:

| Market | Taruhan | M/K | Total |
|---|---|---|---|
| BTC 5m | 23 | 22/1 | +$130,17 |
| BTC 15m / 1h | 4 / 4 | 4/0 / 4/0 | +$19,23 / +$19,01 |
| ETH 5m | 13 | 11/2 | +$19,03 |
| ETH 15m / 1h | 4 / 3 | 4/0 / 3/0 | +$22,17 / +$12,04 |
| BNB, saham, emas digabung | 56 | | −$11,40 |

Taruhan besar (seluruh data sampai 11 Des): 72 taruhan, menang 88%, ROI +17%. Taruhan $2: 90 taruhan,
menang 66%, ROI −10%.

Installer (sekali, `BOT_MIGRASI_KEMBALI_BESAR`) mengisi:

```bash
BOT_PASTI=tidak                   # Edge scan biasa: peluang >= 80%, selisih >= 3 poin, 1/4 Kelly
BOT_EDGE_NYATA_ASET=BTC,ETH       # uang asli BTC & ETH semua durasi (5m, 15m, 1h); lainnya simulasi
BOT_HANYA_BESAR=ya                # taruhan $2, tembakan kecil, market rekor buruk -> taruhan uji simulasi
BOT_MIN_BEBAS=tidak
BOT_BALIK_ARAH=tidak
```

Rekor, rapor & masa uji (20 Des) hanya menghitung **taruhan besar** (uang asli + taruhan uji). Saat dinyalakan,
BTC & ETH langsung "istirahat" karena rekor 5 kalah dari 10 ronde terakhir — sebagian besar kalah taruhan $2 dari
masa taruhan $2 bebas (10–12 Des). Taruhan $2 & tembakan kecil sudah tidak memakai uang asli, jadi hasilnya
tidak lagi menentukan boleh tidaknya taruhan besar. Kalah taruhan besar tetap membuat market istirahat.
(Penyaring mati bila taruhan min ≈ maks, supaya masa uji tidak macet.)

Pengaturan akun tetap: taruhan $2–$20, untung minimal $2, batas rugi harian $20, maks 2 taruhan per waktu
selesai. Satu kekalahan $20 menghentikan pembelian sampai besok. Tidak ada jaminan hasil 10 Des terulang:
BTC 5m 22/1 adalah hasil 23 taruhan saja, dan 10–12 Des (dengan taruhan $2 bebas) market yang sama minus.

### Mode pasti: taruhan tetap $20 saat arah hampir pasti (14–20 Des, kini mati)

Permintaan pemilik: tanpa taruhan $2, hanya membeli **$20** saat arah **hampir pasti**, untung kecil
(mis. $0,20) tidak apa, bot selalu aktif di **market 5 menit**.

- Satu jenis tembakan saja: peluang uji stres ≥ `BOT_PASTI_PELUANG` (99%), uji stres ≥ harga + 0,5 poin
  (harga **99¢ butuh uji stres ≥ 99,5%**), peluang model − harga ≥ `BOT_PASTI_SELISIH` (0), momentum aman,
  target resmi tidak janggal.
- Taruhan **tetap** `BOT_PASTI_TARUHAN` ($20; 0 = taruhan maks di pengaturan akun), satu order, tidak dipecah,
  **tidak pernah dikecilkan**: saldo, sisa batas rugi harian atau likuiditas < $20 → dilewati.
- Untung bila menang ≥ `BOT_PASTI_UNTUNG_MIN` ($0,18) setelah perkiraan biaya: $20 di 99¢ = ±$0,19.
- Tidak ada taruhan $2, tembakan kecil, Kelly, order bertahap, balik arah, maupun batas rekor/rapor/masa uji.
  Batas rugi harian, jeda 30 menit setelah kalah dan jaga data resmi tetap berlaku.
- Simulasi memakai aturan yang sama ($20 saat pasti), jadi hasil simulasi BNB/15m/saham bisa dibandingkan.
- 14 Des installer menyalakan mode ini dan mengisi `BOT_EDGE_NYATA_ASET=BTC-5M,ETH-5M`; 20 Des dimatikan lagi.
- **20 Des:** 6 hari tanpa satu pun pembelian. Saat uji stres ≥ 99% pasar sudah menjual di 99¢ (atau tidak
  ada penjual), sedangkan aturan lama (selisih 1 poin, untung min $0,20) melarang 99¢. Installer mengubah
  sekali `BOT_PASTI_SELISIH=0.01 → 0` dan `BOT_PASTI_UNTUNG_MIN=0.20 → 0.18` (nilai yang diubah sendiri
  tidak disentuh).
- `btc5m-live` menampilkan **"Momen pasti sejak bot menyala"** per market: jumlah ronde yang arahnya pasti,
  berapa yang harganya lolos, berapa yang dibeli, dan harga app termurah (median/min) atau "tidak ada penjual".
  Bila harga termurah tetap di atas 99¢, bot memang tidak akan membeli.
- Risiko: di harga 97–99¢ satu kekalahan ($20) menghapus untung 30–100 kemenangan. Impas butuh menang ≥ harga
  beli (beli 97¢ → menang ≥ 97%). Dengan batas rugi harian $20, satu kekalahan (atau hari yang minus)
  menghentikan pembelian sampai besok, karena sisa batas rugi < $20.

Backtest ambang `BOT_PASTI_PELUANG` (14 hari data 1 detik Binance, BTC + ETH 5m, 8.064 ronde, sinyal =
detik pertama di jendela 180→10 dtk yang lolos ambang; harga di app tidak diketahui, jadi ini peluang
menang sinyal, bukan untung):

| Ambang | Ronde ada sinyal | Menang | Kalah sekali tiap |
|---|---|---|---|
| 97% | 57% | 99,55% (21 kalah) | ±220 sinyal |
| 98% | 52% | 99,74% (11 kalah) | ±380 sinyal |
| 98,5% | 47% | 99,82% (7 kalah) | ±540 sinyal |
| **99% (bawaan)** | **41%** | **99,88% (4 kalah)** | **±830 sinyal** |
| 99,5% | 31% | 99,88% (3 kalah) | ±830 sinyal |

Semua kekalahan di 97% terjadi saat uji stres baru 97–98%. Belum dihitung: harga resmi Chainlink (bukan
spot Binance), harga yang benar-benar dijual di app, dan data resmi macet (dijaga terpisah).

```bash
BOT_PASTI=tidak                   # ya = nyalakan mode pasti lagi
BOT_PASTI_TARUHAN=20
BOT_PASTI_UNTUNG_MIN=0.18
BOT_PASTI_PELUANG=0.99
BOT_PASTI_SELISIH=0
```

### Uang asli hanya taruhan besar (bawaan aktif sejak 12 Des)

Data uang asli sampai 12 Des: **taruhan besar** (arah pasti) menang 88%, ROI **+17%**; **taruhan $2**
menang 66%, ROI **−10%**. Rata-rata harga beli taruhan $2 ±74¢ sehingga butuh menang ≥ 74% untuk impas.
Setelah taruhan $2 bebas & balik arah aktif (10 Des), jumlah taruhan naik dan hasil berbalik minus.
Mode ini mengembalikan cara bot saat untung (08–09 Des): **uang asli hanya untuk taruhan besar**.

- Market yang dibatasi **rekor / rapor / masa uji** dan **tembakan kecil** tidak memakai uang asli.
  Peluangnya dicatat sebagai **taruhan uji** di simulasi (sumber `uji-edge`), seukuran taruhan besar.
- Hasil taruhan uji ikut dihitung di rekor, rapor & masa uji: market itu **kembali memakai uang asli**
  setelah hasil ujinya membaik. Market yang terus kalah tetap di simulasi; modal tidak terpakai.
- Taruhan uji tidak mengirim Telegram (Telegram hanya untuk order uang asli).
- `btc5m-live`: baris "💎 Uang asli hanya taruhan besar … · uji M/K ±$" dan alasan per market
  ("… -> uang asli istirahat, dicoba di simulasi").
- Update installer menyalakan mode ini **sekali** dan sekaligus mematikan taruhan $2 bebas & balik arah
  (`BOT_MIN_BEBAS=tidak`, `BOT_BALIK_ARAH=tidak`). Keduanya bisa dinyalakan lagi di env.
- Tidak ada jaminan untung: taruhan besar juga bisa kalah (9 dari 72 kalah), batas rugi harian tetap berlaku.

```bash
BOT_HANYA_BESAR=ya                # tidak = market yang dibatasi membeli taruhan $2 uang asli seperti dulu
```

### Taruhan $2 bebas (bawaan aktif)

Taruhan sebesar **taruhan minimal** (bawaan $2) boleh dibeli di **semua market yang ada peluang**:

| Batas | Taruhan besar | Taruhan $2 |
|---|---|---|
| `BOT_MAX_TARUHAN_PER_RONDE` aset per waktu selesai | berlaku | **tidak** (dan tidak memakai jatahnya) |
| Satu aset satu market per waktu selesai (5m/15m/1h) | berlaku | **tidak** |
| `BOT_MAX_KECIL_PER_WAKTU` tembakan kecil | berlaku | **tidak** |
| Posisi terbuka dihitung di batas rugi harian | hanya taruhan besar yang terbuka | **tidak** |
| Rugi hari ini mencapai batas rugi harian | berhenti | **berhenti** |
| Target harian tercapai, jeda setelah kalah besar | berhenti | **berhenti** |
| Satu market satu taruhan per ronde, tidak dua sisi di market yang sama | berlaku | berlaku |
| Model, uji stres, selisih harga, likuiditas, rapor market | berlaku | berlaku |

- Bila taruhan besar **terhalang** batas di atas (atau sisa batas rugi habis karena posisi terbuka,
  likuiditas tipis), bot tetap membeli **$2** di market itu.
- Taruhan $2 memakai untung minimal **$0,40** (taruhan $2 tidak bisa untung $2 kecuali harga ≤ 50¢);
  sama seperti taruhan $2 dari rapor market.
- Taruhan $2 paling banyak **satu per market per ronde**.
- Kalah taruhan $2 hanya menjeda **market itu** (mis. BTC 15m) 30 menit; BTC 5m/1h dan aset lain tetap jalan.
- Rugi terburuk satu hari = batas rugi harian + taruhan $2 yang masih terbuka saat batas tercapai.
  Bila ingin dibatasi, isi `BOT_MAKS_MIN_TERBUKA` (mis. 10 = paling banyak 10 taruhan $2 terbuka bersamaan).

```bash
BOT_MIN_BEBAS=ya                  # tidak = taruhan $2 ikut semua batas seperti dulu
BOT_MAKS_MIN_TERBUKA=0            # maks taruhan $2 terbuka bersamaan (0 = tanpa batas)
```

### Balik arah (lindung nilai, bawaan aktif)

Bot sudah membeli NAIK, lalu harga berbalik ke bawah target. Bila **model kini yakin TURUN** (syarat
normal: peluang ≥ 80%, selisih ≥ 3 poin, plus uji stres ≥ 90%) **dan harga TURUN di app masih murah**,
bot membeli TURUN (Telegram: "🔄 BALIK ARAH"). Contoh: NAIK $10 di 80¢, harga berbalik, TURUN dijual 70¢
padahal model 95% → beli TURUN $10: bila TURUN menang +$4.29 − $10 = rugi $5.71 (bukan $10); bila NAIK
ternyata pulih +$2.50 − $10 = rugi $7.50. Balik arah **memperkecil** rugi rata-rata (menurut model: dari
±$9.38 ke ±$5.79), **tidak menghapus** rugi.

- Ukuran ¼ Kelly, **paling besar sebesar posisi yang terbuka** (`BOT_BALIK_MAKS_RASIO`, 1.0); sekali per
  market per ronde; menunggu order sebelumnya terisi.
- Tidak memakai batas rugi harian, target, atau jeda setelah kalah: dua sisi di ronde yang sama saling
  meniadakan, jadi rugi terburuk tidak bertambah.
- Bila harga TURUN di app sudah mahal (sudah ikut berbalik), bot **tidak** membeli: membeli sisi lawan
  yang mahal hanya mengunci rugi dan rata-rata menambah rugi (biaya).
- Rekor & rapor memakai hasil bersih ronde itu (NAIK + TURUN).

```bash
BOT_BALIK_ARAH=ya                 # tidak = matikan
BOT_BALIK_MIN_PASTI=0.90          # uji stres minimal sisi lawan
```

### Hasil resmi Binance & "Seri" (bawaan aktif)

Bot mencatat menang/kalah begitu ronde selesai, dari harga target & harga akhir. Yang **dibayar**
Binance bisa berbeda. Market bisa diselesaikan dengan **bayaran dibagi ke kedua sisi**: di app tertulis
"Diselesaikan (Seri)". Dokumentasi API resmi menyebut contoh 0,5 per lembar untuk masing-masing sisi,
dan itu **bukan** pengembalian modal. Contoh: NAIK $20 di ±90¢ = ±22,16 lembar; bila Seri, dibayar
22,16 × $0,50 = $11,08, jadi rugi −$8,92 walau harga akhir di atas target.

Karena itu, tiap menit bot (engine utama) membaca **posisi yang sudah selesai** di wallet
(`position/settled-history`) dan **detail market**-nya (`outcomes[].winner` dan `price` = bayaran per
lembar), lalu menyamakan catatan:

- Taruhan yang hasil resminya berbeda **dikoreksi**: status jadi **SERI** (atau MENANG/KALAH), untung/rugi
  ikut dihitung ulang. Saldo, total PnL, rekor dan rapor ikut berubah.
- Telegram: pesan **⚖️ HASIL RESMI: SERI** berisi catatan bot sebelumnya, jumlah yang dibayar Binance dan
  selisihnya. Pesan ini hanya untuk ronde ≤ 3 jam terakhir, jadi pengecekan ulang data lama tidak
  membanjiri Telegram.
- `btc5m-live`: baris "⚖️ Hasil resmi Binance: N taruhan dicocokkan · M dikoreksi". Taruhan yang dikoreksi
  bertanda `*`, mis. `½ SERI*`. Dashboard menandainya juga.
- Saat pertama dipasang, bot memeriksa taruhan 30 hari terakhir sedikit demi sedikit (maks 15 market per
  menit). Taruhan yang 1 hari setelah ronde selesai tetap tidak ada di riwayat posisi Binance ditandai
  `?` dan tidak dicek lagi.

Aturan market (tombol "Aturan-aturan" di app): NAIK bila harga akhir > harga awal, TURUN bila lebih
rendah, **50-50 hanya bila keduanya persis sama**. Sumber resminya Chainlink (mid-price order book
Binance); bila data Chainlink tidak bisa dipakai, dipakai konsensus sumber tepercaya.

Kasus nyata (BTC 5m, 11-12-2026 15:05–15:10 WIB): harga awal **dan** akhir resmi tercatat persis
46,280.61, yaitu harga BTC ±1 menit sebelum ronde. Padahal pasar Binance bergerak 46,339.23 → 46,423.88
(naik +$84). Data harga resmi **macet** (*stale*), jadi market diselesaikan 50-50 dan NAIK $20 hanya
kembali $11.09. Predict.fun (penyedia market di Binance Wallet) pernah mengganti rugi pengguna untuk masalah
data harga seperti ini (2 Des 2026).

**Pengaman (bawaan aktif):** di ronde kripto yang **target resminya beda > 0,05% dari harga Binance saat
ronde mulai** (BTC ±$23), bot tidak menembak, termasuk balik arah. Target yang janggal adalah
satu-satunya tanda data resmi macet yang terlihat sebelum membeli; pada kasus di atas selisihnya
−$58.62. `BOT_JAGA_TARGET=tidak` mematikannya.

Cek semua ronde Anda dengan:

```bash
btc5m-hasil              # 72 jam terakhir: ronde Seri & yang TIDAK SESUAI ATURAN
btc5m-hasil --jam 240    # 10 hari terakhir
btc5m-hasil --semua      # semua ronde, termasuk menang/kalah biasa
```

Untuk tiap ronde ditampilkan: harga awal & akhir resmi dari data market Binance, hasil menurut aturan,
harga spot Binance (kripto) sebagai pembanding, berapa yang dibayar, dan berapa yang seharusnya dibayar.
Tanda **⚠️ TIDAK SESUAI ATURAN** berarti pembayaran berbeda dari harga resmi yang tercatat. Tanda
**⚠️ DATA RESMI MACET** berarti harga resmi beda > 0,05% dari pasar Binance, atau awal = akhir persis
padahal pasar bergerak. Daftar ini beserta selisihnya bisa dikirim ke **Customer Service Binance** (chat
di app) bersama screenshot market tersebut. Perintah ini hanya membaca
dan tidak menampilkan API key.

```bash
BOT_HASIL_RESMI=ya                # tidak = matikan pencocokan hasil resmi
BOT_JAGA_TARGET=ya                # tidak = tetap menembak walau target resmi janggal
```

### Untung minimal per taruhan (bawaan $2)

Taruhan $2 di harga 95¢ hanya untung ±$0,10 bila menang. Karena itu setiap taruhan otomatis (kecil,
normal, tambahan) harus menghasilkan **untung bila menang ≥ $2**. Bila taruhan biasa belum cukup,
bot **menaikkan taruhan** sampai untungnya tercapai, maksimal sebesar **taruhan maksimal** (dan saldo,
sisa batas rugi harian, likuiditas). Bila tetap tidak cukup, peluang dilewati ("untung < minimal").
Sebelum order dikirim, untungnya dicek lagi dengan quote asli Binance (sudah termasuk biaya). Bila
kurang, bot meminta quote sekali lagi dengan taruhan yang cukup.

| Harga app | Taruhan untuk untung $2 | untuk $5 |
|---|---|---|
| 70¢ | ±$4,70 | ±$11,70 |
| 75¢ | $6 | $15 |
| 80¢ | $8 | $20 |
| 85¢ | ±$11,30 | ±$28,30 |
| 90¢ | $18 | $45 |
| 95¢ | $38 | $95 |

(Kira-kira, sebelum biaya; bot menambah sedikit untuk biaya.) Atur di dashboard: **Akun → Untung minimal
per taruhan ($)**. Isi 0 untuk mematikan. Installer mengubah untung minimal ke **$2** satu kali (bila
sebelumnya lebih kecil). **Taruhan maksimal** adalah risiko terbesar per taruhan: dengan maks $20 dan
untung minimal $2, bot hanya membeli di harga ≤ ±90¢. **Batas rugi harian** sebaiknya ≥ 2× taruhan
maksimal (mis. $40 untuk maks $20): taruhan yang masih terbuka dihitung seolah kalah, jadi dengan batas
$20 satu taruhan $20 yang terbuka menahan semua taruhan lain.

Makin mahal harganya, makin besar yang dipertaruhkan untuk untung yang sama. Contoh: di 95¢ butuh
lebih dari 19 menang untuk setiap 1 kalah. Dengan untung minimal $2, tembakan kecil (biasanya di harga
≥ 87¢) jadi jarang. Pantau hasilnya di tabel Live per market.

### Taruhan ikut saldo (compounding, pilihan)

Centang **📈 Taruhan ikut saldo** di **Akun → Pengaturan modal & batas**, lalu **Simpan**. Saldo saat itu
menjadi *saldo dasar*. Sesudahnya taruhan maksimal dan batas rugi harian dikalikan
`saldo sekarang ÷ saldo dasar`:

| Saldo (dasar $310) | Faktor | Taruhan maks (atur $20) | Batas rugi (atur $40) |
|---|---|---|---|
| $310 | ×1.00 | $20 | $40 |
| $620 | ×2.00 | $40 | $80 |
| $200 | ×0.65 | $12.90 | $25.81 |

- Saat saldo naik, taruhan ikut naik, jadi untung per hari bisa ikut tumbuh. Saat saldo turun, taruhan
  **ikut mengecil** untuk melindungi modal.
- Paling besar 10× pengaturan. Taruhan minimal dan target harian tidak berubah.
- Dashboard (buku uang asli) dan `btc5m-live` menulis faktor dan taruhan maks yang berlaku sekarang.
- Hilangkan centang lalu Simpan untuk mematikan.

Ini **tidak menambah peluang menang**: rugi per kekalahan ikut membesar sebanding saldo, dan likuiditas
order book bisa membatasi taruhan besar.

### Tampilan Telegram

Setiap pesan diawali judul **🔶 BINANCE PREDICT 🔶**. Pesan menang/kalah memuat:

- 💼 saldo & untung hari ini, **🚀 Total PnL sejak taruhan uang asli pertama** (dan % dari modal awal),
  📊 menang/kalah (% menang), ⏱ uptime uang asli, 🎯 target harian dengan bar kemajuan `███░░░░░░░`;
- **📋 Ringkasan semua koin**: tabel M/K, untung hari ini dan total per koin (kripto & emas per aset,
  semua saham digabung jadi "SAHAM"), diurutkan dari total terbesar, plus baris TOTAL.

Pesan beli juga menulis saldo dan Total PnL, dan pesan **💰 TERJUAL** (jual cepat) menulis harga beli → hasil jual,
berapa detik kemudian, dan untungnya. Lihat contohnya dengan `btc5m-telegram-tes` (bila sudah ada
taruhan uang asli, saldo, total & ringkasan koin di pesan tes memakai data asli Anda).

```bash
TELEGRAM_JUDUL="BINANCE PREDICT"   # judul pesan; kosongkan (TELEGRAM_JUDUL=) untuk tanpa judul
```

### Uptime uang asli

Menunjukkan sudah berapa lama bot berjalan dengan uang asli, dihitung dari **taruhan uang asli pertama**
yang tercatat. Angkanya terus berjalan dan selalu tampil:

- Dashboard: bilah status bawah (💰 `5h 03:12:08`, h = hari) dan kotak **⏱ UPTIME UANG ASLI** di buku uang asli,
  lengkap dengan tanggal mulainya.
- Telegram (hanya uang asli): setiap hasil menang/kalah menulis "⏱ Uang asli berjalan 5 hari 3 jam 12 menit".
- `btc5m-live`: baris "⏱ Uang asli berjalan: … (sejak …)".

Waktu mulai disimpan di `data/mulai.json` dan tidak bergeser bila taruhan lama dihapus. Order yang gagal
(catatannya dihapus) tidak dihitung sebagai awal. Data lama otomatis memakai taruhan selesai paling awal di
`taruhan.csv`. Untuk memulai hitungan dari nol, hentikan bot lalu hapus `data/mulai.json` *dan* catatan
taruhan lama.

### Target untung harian (bawaan $50)

Setelah untung uang asli **hari ini** (taruhan yang sudah selesai, sejak 00:00 zona waktu bot) mencapai
target, bot **berhenti membeli uang asli sampai besok**, supaya hari yang bagus tidak habis lagi.
Simulasi tetap jalan. Taruhan yang masih terbuka tetap diselesaikan.

- Dashboard: kotak **Target** menunjukkan progres (%), dan muncul spanduk hijau saat tercapai. Atur di
  **Akun → Target untung harian ($)**; isi 0 untuk mematikan.
- Telegram (hanya uang asli): setiap hasil menulis "Target hari ini $50 · kurang $X", lalu sekali
  "🎯 Target harian tercapai!".
- `btc5m-live`: baris target dan tabel **Per hari** (7 hari terakhir: taruhan, menang/kalah, untung, ROI,
  🎯 bila tercapai).
- Tetap jalan setelah target (target hanya ditampilkan): `BOT_TARGET_LANJUT=ya`.

**Target bukan jaminan.** Bot tidak bisa memaksa pasar memberi untung $50; di hari sepi peluang,
target tidak tercapai. Bot **tidak** menaikkan taruhan untuk mengejar target (mengejar target dengan
taruhan lebih besar adalah cara tercepat menghabiskan saldo). Untuk menaikkan untung per hari, ubah
taruhan maks/untung minimal di dashboard sambil memantau tabel Per hari.

## Multi-aset: BTC, ETH, BNB

Bot memantau market 5 menit **BTC, ETH dan BNB** bersamaan. Setiap aset punya engine sendiri: harga
live, target, model peluang, Edge scan dan simulasi masing-masing. Dashboard menampilkan **tab**
BTC / ETH / BNB di atas. Setiap tab menunjukkan harga, sisi unggul, dan mode (💰 ASLI / 🧪 SIM).

Aturan pengaman karena BTC, ETH dan BNB biasanya bergerak searah:

- **Satu saldo uang asli** untuk semua aset. Batas rugi harian dan taruhan min/maks juga dipakai bersama.
  Kolom **Aset** ada di tabel taruhan, dan Telegram menyebut asetnya (mis. "ETH 5 Menit").
- **Maksimal 1 taruhan uang asli per waktu selesai, gabungan semua market** (bisa dinaikkan dengan
  `BOT_MAX_TARUHAN_PER_RONDE`; satu aset tetap maksimal 1). Market yang menemukan peluang duluan
  yang menembak (lihat juga bagian 15 menit & 1 jam di bawah).
- **Jeda 30 menit setelah kalah besar berlaku untuk semua aset** (uang asli). Kalah taruhan kecil
  hanya menjeda aset itu.
- **Uang asli per aset:** bawaannya hanya BTC. ETH dan BNB berjalan di **simulasi** dengan pembukuan
  sendiri (`data/simulasi-eth`, `data/simulasi-bnb`; BTC tetap `data/simulasi`). Simulasi tidak
  dibatasi oleh aset lain. Dashboard tidak menampilkan simulasi; kartu **Live per aset** menampilkan
  hasil uang asli tiap aset, dan kolom **Taruhan live** di riwayat ronde menandai ronde yang dibeli.

Pengaturan di `/etc/btc5m-bot.env` (installer menambahkannya otomatis):

```bash
BOT_ASSETS=BTC,ETH,BNB            # aset yang dipantau
BOT_EDGE_NYATA_ASET=BTC           # aset yang boleh uang asli, mis. BTC,ETH
BOT_MAX_TARUHAN_PER_RONDE=1       # batas taruhan uang asli per ronde (gabungan)
```

Cek market ETH/BNB (tanpa order): `btc5m-api-cek --aset ETH` dan `btc5m-api-cek --aset BNB`.
Jika market tidak ditemukan, isi ID topik dari link Bagikan di app:
`BINANCE_PREDICTION_TOPIC_ID_ETH=...` atau `BINANCE_PREDICTION_TOPIC_ID_BNB=...`.

Menambah ETH ke uang asli setelah simulasinya meyakinkan:
```bash
sed -i 's/^BOT_EDGE_NYATA_ASET=.*/BOT_EDGE_NYATA_ASET=BTC,ETH/' /etc/btc5m-bot.env && systemctl restart btc5m-bot
```
Backtest dan riset di README ini dibuat untuk BTC. Perilaku ETH/BNB (volatilitas, likuiditas order
book, pemain lain) bisa berbeda, jadi nilai dari simulasinya dulu.

## Market 15 menit dan 1 jam

Selain 5 menit, bot bisa memantau market **15 menit** dan **1 jam** untuk BTC, ETH dan BNB (9 market).
Ronde sejajar jam UTC: 15 menit di :00/:15/:30/:45, 1 jam tiap pergantian jam. Tiap market punya
engine sendiri (target, model peluang, Edge scan), sedangkan harga live dipakai bersama per aset.
Di dashboard, pilih aset lewat tab atas lalu durasi lewat tombol **5 menit / 15 menit / 1 jam** di
bawahnya; tiap tombol menunjukkan sisa waktu dan sisi unggul. Tabel **Live per market** menampilkan
hasil uang asli tiap aset & durasi, dan Telegram menyebut durasinya (mis. "BTC 15 Menit").

```bash
BOT_DURASI=5m,15m,1h              # durasi yang dipantau (hanya 5 menit: BOT_DURASI=5m)
BOT_EDGE_NYATA_ASET=BTC,ETH,BNB   # nama aset = semua durasinya boleh uang asli
# per market juga bisa, mis. hanya 5 menit yang uang asli:
# BOT_EDGE_NYATA_ASET=BTC-5M,ETH-5M,BNB-5M
```

**Aturan hasil market 1 jam berbeda.** Target 5 dan 15 menit adalah harga tengah order book, dan harga akhir yang sama
berarti seri. Market 1 jam memakai **candle 1 jam Binance**: target = harga buka candle, hasil = harga tutupnya, dan bila
sama **NAIK yang menang** (tidak ada seri). Cocok dengan hasil resmi 654 ronde BTC, ETH, dan BNB 15–25 Desember,
termasuk 4 ronde BNB yang harganya sama. Hasil resminya keluar 11–12 menit setelah jamnya berakhir (sampai 23 Desember: 2
jam); bot sudah menghitungnya beberapa detik setelah ronde selesai dari candle itu, lalu mencocokkannya.

Aturan Edge scan sama untuk semua durasi (jendela pindai: 5m 3 menit, 15m 5 menit, 1h 10 menit terakhir), taruhan min/maks,
batas rugi harian dan jeda 30 menit setelah kalah dipakai bersama. **Batas 1 taruhan dihitung per
waktu selesai**: ronde 5m, 15m dan 1h yang berakhir di detik yang sama (mis. 13:00) memakai harga
akhir yang sama, jadi dihitung satu taruhan. Karena itu menambah 15m/1h **tidak menambah jumlah
taruhan per waktu**; bot hanya punya lebih banyak market untuk dipilih.

Cek market (tanpa order): `btc5m-api-cek --aset BTC --durasi 15m` atau `--durasi 1h`. Jika market
tidak ditemukan, mungkin durasi itu belum ada di Binance untuk aset tersebut; bot tetap jalan dan
hanya menulis "market/token ronde ini belum ditemukan" untuk market itu. ID topik bisa diisi manual:
`BINANCE_PREDICTION_TOPIC_ID_BTC_15M=...`, `BINANCE_PREDICTION_TOPIC_ID_ETH_1H=...`, dst.

Belum ada riwayat live untuk 15m/1h. Hasilnya bisa berbeda dari 5 menit (likuiditas, biaya market,
pemain lain), jadi pantau kolomnya di tabel Live per market.

## Saham & emas 15 menit

Bot juga memantau market 15 menit **saham dan emas** di Binance Wallet: QQQ, SPY, NVDA, AMZN, META,
TSM, MSFT, SNDK, GOOGL, AVGO, MU, SPCX, SK Hynix dan emas (XAU). Dashboard punya tab grup
**🪙 Kripto / 📈 Saham / 🥇 Komoditas** di atas, lalu tab aset di bawahnya.

**Sumber harga:** harga resmi market saham & emas adalah **Chainlink** (NVDAUSDT, QQQUSDT, ...,
XAUUSDT; terlihat di `btc5m-api-cek --durasi 15m --daftar`). Feed Chainlink saham tidak bisa dibaca
langsung secara gratis, jadi bot memakai **token saham Binance** (NVDABUSDT, QQQBUSDT, ..., emas =
PAXGUSDT) sebagai harga live. Harga token bisa selisih sedikit dari harga resmi (contoh NVDA: target
resmi 133,46 vs token 133,51), jadi model memakai **gerak relatif**:
perkiraan harga resmi = harga token × (target resmi ÷ harga token di awal ronde).

**Uang asli hanya setelah terbukti:** di setiap ronde bot membandingkan gerak harga resmi (target
ronde berikutnya) dengan gerak token. Uang asli baru dipakai bila **≥ 8 ronde** dengan gerak jelas
sudah tercatat dan **≥ 90% searah**. Sebelum itu market tetap simulasi, walaupun sudah diizinkan.
Yang dihitung adalah 24 ronde terakhir yang geraknya jelas (≥ 0,05%), jadi ronde sepi saat bursa
tutup tidak menghapus bukti dari sesi bursa. Kalau persentase searah turun di bawah 90%, market itu
otomatis kembali ke simulasi.
Dashboard dan `btc5m-live` menampilkan "x/y ronde searah". Catatannya disimpan di
`data/jejak-<aset>-15m.json`, jadi tidak hilang saat bot di-restart atau di-update.

```bash
BOT_SAHAM=semua                   # tidak = matikan; atau daftar, mis. NVDA,QQQ,SPY,XAU
BOT_DURASI_SAHAM=15m              # durasi market saham
BOT_EDGE_NYATA_ASET=BTC,ETH,BNB,SAHAM   # SAHAM / KOMODITAS = satu grup, SEMUA = semua market
# saham lain: BOT_SAHAM=semua,TSLA (token TSLABUSDT); simbol sendiri: BOT_SIMBOL_TSLA=TSLABUSDT
```

Cek market dan sumber harga (tanpa order):

```bash
btc5m-api-cek --durasi 15m --daftar        # semua market 15 menit + sumber harga resminya
btc5m-api-cek --aset NVDA --durasi 15m     # target resmi vs harga token NVDA
```

Catatan:
- **Token yang sepi tidak dipakai.** Token AMZNBUSDT dan MSFTBUSDT hanya ±2.000–3.000 transaksi per hari
  (NVDA ±280.000), sehingga harganya sering diam. Bila harga WebSocket lebih tua dari 2 menit, market
  itu menulis "harga live WebSocket tidak tersedia" dan tidak menembak.
- **Feed resmi diam = tidak menembak.** Bila harga resmi tidak bergerak sama sekali sejak ronde
  sebelumnya (biasanya bursa tutup, sementara token Binance tetap bergerak), ronde itu dilewati.
- **Minyak (CL) tidak didukung**: tidak ada token minyak di Binance spot.
- **SK Hynix** mengikuti jam bursa Korea; di luar jam itu harganya hampir diam dan market mungkin tidak ada.
- Saham di luar jam bursa AS bisa bergerak sangat sedikit. Model menganggap peluang tinggi, tetapi
  harga resmi bisa melompat saat pasar buka. Bukti 90% searah adalah pengaman utamanya.
- Saham dan emas memakai saldo, batas rugi harian dan batas taruhan per waktu selesai yang sama
  dengan kripto.

## Cara kerja

1. **Target 5 & 15 menit = harga tengah order book Binance, tepat di batas detik** (1 jam: harga buka candle 1 jam, lihat
   "Market 15 menit dan 1 jam"). App memakai (harga beli tertinggi + harga jual termurah) ÷ 2, dipotong ke 2 desimal,
   bukan harga transaksi terakhir. Dicocokkan dengan angka di app:

   | Angka di app | Order book Binance saat itu |
   |---|---|
   | BTC, target 12:45 (2 Des) = **60,055.86** | 60,055.86 / 60,055.87 |
   | BTC, target 13:45 (2 Des) = **59,938.99** | 59,938.99 / 59,939.00 |
   | BTC, referensi 13:48:10 (2 Des) = **59,863.01** | 59,863.01 / 59,863.02 |
   | BNB, target 22:10 (25 Des) = **464.35** | 464.30 / 464.40 |

   Di BTC dan ETH jaraknya 1 sen, jadi harga tengah yang dipotong sama dengan harga beli (BID). Di **BNB** Binance
   mengubah langkah harganya menjadi 10 sen sejak 17 Desember, jadi harga tengahnya 5 sen di atas BID. Hasil resmi BNB 5m
   sesudah itu (2.613 ronde) cocok 97% dengan harga tengah dan 93% dengan transaksi terakhir. Sampai 25 Desember bot
   membaca BID, sehingga BNB selalu dikira 5 sen lebih rendah dan bot condong ke TURUN.

   Saat live, bot membaca order book langsung (`bookTicker`) dan mencatat harganya tepat sebelum detik ronde
   dimulai/berakhir. Waktu tiap data dikoreksi dengan jam server dan jeda stream.
2. **Target dicek dua sumber.** Order book live dicek silang dengan transaksi terakhir (jual agresif terjadi di BID, beli
   agresif di ASK; harga tengah = setengah langkah harga di dalamnya). Jika beda, bot memberi peringatan dan memakai
   order book. Riwayat ronde dan perintah `cek` memakai transaksi karena order book masa lalu tidak tersedia.
3. **Jam server Binance.** Batas ronde dan sisa waktu dihitung memakai jam server Binance (disinkronkan
   tiap 10 menit), bukan jam HP/VPS yang bisa meleset.
4. **Peluang dengan ekor tebal.** Volatilitas per detik diukur dengan rata-rata bergerak cepat dan
   lambat (diambil yang lebih besar). Peluang dihitung dengan distribusi Student-t karena BTC sering
   melompat lebih jauh dari perkiraan distribusi normal.
5. **Penjaga lonjakan.** Tembak hanya jika jarak harga ke target ≥ gerakan terbesar yang pernah
   terjadi dalam durasi yang sama (= sisa waktu) selama 30 menit terakhir.
6. **Peringatan BATAL.** Setelah sinyal, jika peluang sisi itu turun di bawah 90% sebelum ronde
   selesai, bot berbunyi **BATAL**: jangan beli kalau belum sempat membeli.

## Hasil riset & backtest (data asli Binance)

Riset memakai data 1 detik BTCUSDT selama **14 hari (4.037 ronde)** (harga transaksi; selisihnya dengan
harga resmi paling besar 1 sen, jadi tidak mengubah statistik). Sinyal diambil saat pertama kali
syarat terpenuhi di sisa 20–3 detik:

| Aturan | Sinyal | Kalah | Win rate |
|---|---|---|---|
| Peluang ≥ 97% saja | 3.536 | 22 | 99,38% |
| Peluang ≥ 99% saja | 3.260 | 7 | 99,79% |
| **Peluang ≥ 97% + penjaga lonjakan (bawaan)** | **1.883** (47% ronde) | **0** | 100% |

Setiap kekalahan di dua aturan pertama terjadi saat jarak ke target **lebih kecil** dari lonjakan
terbesar 30 menit sebelumnya (rasio 0,17–0,61). Aturan penjaga tidak di-*fit* ke data: ambangnya
sederhana, yaitu "belum pernah ada gerakan sebesar ini". Hasilnya juga stabil di kedua paruh data.

Yang **diuji dan tidak dipakai**: momentum per detik dan arus beli/jual. Efeknya nyata di data per
detik, tapi tidak memperbaiki tebakan hasil ronde di data uji, jadi tidak dimasukkan.

Tetap realistis:
- 0 kekalahan dari 1.883 sinyal **tidak** berarti peluang kalah nol. Secara statistik, peluang kalah
  sebenarnya bisa sampai ±0,2%. Backtest menampilkan **impas konservatif** ini.
- Sinyal biasanya muncul saat app sudah menunjukkan peluang tinggi (mis. 97–99%). Untungnya per
  kemenangan kecil, jadi **selalu cek batas harga maksimal** di kartu sinyal.
- Peluang yang ditawarkan app di masa lalu tidak tersedia publik, jadi profit nyata hanya bisa diukur
  dari jurnal live.

## Pakai dari HP Android (Termux)

Pasang Termux dari **F-Droid** (versi Play Store sudah lama tidak diperbarui).

### Cara A: Termux untuk memasang bot di VPS (disarankan, bot jalan 24 jam)

```bash
pkg update -y && pkg install -y openssh
ssh root@45.63.124.219
```

Saat pertama kali tersambung, ketik `yes` lalu masukkan password root VPS. Password tidak terlihat
saat diketik, itu normal. Setelah masuk ke VPS, tempel perintah instal di bagian
[Pasang di VPS](#pasang-di-vps-dashboard-web-24-jam). Untuk menempel di Termux: tekan lama layar,
lalu pilih **Paste**. Setelah selesai, ketik `passwd` untuk mengganti password root, lalu `exit`.
Dashboard dibuka di Chrome HP.

### Cara B: bot jalan langsung di HP

```bash
pkg update -y && pkg upgrade -y
pkg install -y python git
git clone -b ccr-17c7616f-3w83ve https://github.com/ricko130911/Airdrop.git
cd Airdrop
pip install -r requirements.txt
termux-wake-lock
python -m btc5m_bot web --zona +7 --password GANTI_PASSWORDMU
```

Buka Chrome di HP ke `http://127.0.0.1:8080`, login `admin` dengan password tadi. Atau pakai mode
terminal saja: `python -m btc5m_bot live --zona +7` (HP bergetar saat sinyal).

Catatan Cara B: bot hanya jalan selama Termux terbuka. `termux-wake-lock` dan mematikan optimasi
baterai untuk Termux (Pengaturan → Aplikasi → Termux → Baterai → Tidak dibatasi) mencegah Android
mematikannya. Untuk menjalankan lagi besok: `cd Airdrop && git pull && python -m btc5m_bot web --zona +7 --password GANTI_PASSWORDMU`.

## Pemakaian lewat terminal (PC / Termux)

```bash
git clone -b ccr-17c7616f-3w83ve https://github.com/ricko130911/Airdrop.git && cd Airdrop
pip install -r requirements.txt
python -m btc5m_bot web --zona +7 --port 8080          # dashboard di http://127.0.0.1:8080
python -m btc5m_bot live --zona +7                     # sinyal di terminal
python -m btc5m_bot backtest --hari 7 --zona +7        # uji data historis
python -m btc5m_bot cek --zona +7                      # 8 ronde terakhir (cocokkan dengan "Lampau")
python -m btc5m_bot cek --zona +7 --mulai "2026-12-02 12:45"   # detail satu ronde sampai milidetik
```

Di mode `live`, ketik angka target dari app lalu Enter untuk koreksi manual (`r` untuk kembali).

### Pengaturan

| Opsi | Bawaan | Arti |
|---|---|---|
| `--min-prob` | 0.97 | Peluang minimal untuk tembak |
| `--jendela` | 20 | Mulai cari tembakan saat sisa ≤ N detik |
| `--batas-akhir` | 3 | Jangan tembak bila sisa < N detik |
| `--penjaga` | 1.0 | Jarak ke target harus ≥ N × lonjakan terbesar (0 = mati, tidak disarankan) |
| `--penjaga-menit` | 30 | Rentang riwayat lonjakan (menit) |
| `--batal` | 0.90 | Peringatan BATAL bila peluang sisi sinyal turun di bawah ini |
| `--df` | 4 | Ketebalan ekor model (lebih kecil = lebih hati-hati) |
| `--fee` | 0 | Biaya dari kemenangan, mis. `0.02` untuk 2% |
| `--margin` | 0.01 | Margin keamanan untuk harga maksimal yang layak |
| `--zona` | zona sistem | Zona waktu tampilan, mis. `+7` (WIB) |
| `--rest` | – | Pakai REST polling saja (tanpa WebSocket) |
| `--telegram` | – | Kirim sinyal ke Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) |

Opsi khusus `web`: `--host`, `--port`, `--password` (atau variabel `BOT_DASHBOARD_PASSWORD`),
`--backtest-hari`.

## Batasan

- **Order otomatis butuh API key dengan izin Prediction Trading** (lihat bagian Auto-tembak). Tanpa itu
  eksekusi manual di app. Sinyal rata-rata muncul ±14 detik sebelum ronde berakhir.
- **Auto-tembak dibangun dari spesifikasi SDK resmi dan diuji dengan server tiruan**, belum dengan
  akun asli. Jalankan `btc5m-api-cek` dan mode simulasi dulu sebelum uang asli.
- **Aturan harga akhir.** Bot mengasumsikan harga akhir juga harga tengah saat ronde berakhir (sama seperti
  target). Cocokkan beberapa ronde lewat tab "Lampau" di app. Harga akhir yang sama persis dengan
  target = seri: kedua sisi dibayar separuh. Kecuali market 1 jam: harga candle 1 jam Binance, dan sama = NAIK menang.
- **Biaya dan slippage** di app mengurangi hasil; isi `--fee` bila Anda tahu besarnya.
- Ini bukan nasihat keuangan.

## Pengembangan

```bash
pip install pytest
python -m pytest -q
```

- `btc5m_bot/engine.py`: mesin bot (ronde, target 2 sumber, sinyal, BATAL, jurnal)
- `btc5m_bot/model.py`: volatilitas, peluang, penjaga lonjakan
- `btc5m_bot/strategy.py`: aturan tembak
- `btc5m_bot/binance.py`, `clock.py`: data Binance & jam server
- `btc5m_bot/web.py`, `static/index.html`: dashboard
- `btc5m_bot/ledger.py`: catatan taruhan uang asli, saldo, saran taruhan
- `btc5m_bot/autotrade.py`: auto-tembak lewat API prediksi resmi (SDK Binance)
- `btc5m_bot/edge.py`: strategi Edge scan (selisih harga vs model, uji stres, Kelly)
- `btc5m_bot/backtest.py`: backtest
- `deploy/install.sh`: installer VPS
