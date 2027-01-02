# Bot Unhedged: Market Up/Down 5 Menit (BTC, ETH, SOL, CC)

Bot trading otomatis untuk market prediksi **"naik atau turun dalam 5 menit"** di
[Unhedged](https://unhedged.gg), memakai API resmi (`https://api.unhedged.gg`).

> ⚠️ **Peringatan risiko.** Ini adalah trading/taruhan dengan uang sungguhan. Tidak ada
> strategi yang menjamin untung, dan market 5 menit sangat dekat dengan acak. Bot ini
> berjalan dalam **mode simulasi (DRY_RUN) secara default**. Uji dulu berhari-hari,
> pakai nominal kecil, dan jangan pernah memakai uang yang tidak siap hilang.

## Strategi default: SNIPER akhir round

Simulasi 610 trade dengan strategi lama (menebak arah 1–3 menit sebelum tutup) **rugi 13.7%**:
order yang terisi justru yang salah, karena trader lain lebih cepat (*adverse selection*), ditambah fee 5%.
Karena itu strategi default sekarang adalah **sniper**:

1. **Hanya menembak di detik-detik terakhir** (default sisa 45 sampai 4 detik) setiap round market
   **5 menit, 15 menit, dan 1 jam** (`MARKET_DURATIONS`). Pada saat itu sebagian
   besar rata-rata 60 detik sudah pasti dari data per detik Binance/Bybit.
2. **Hanya bila hampir pasti:** peluang menang ≥ `SNIPE_MIN_PROB` (97%). Bot memakai peluang yang
   paling konservatif antara model mentah dan model terkalibrasi.
3. **Data harus lengkap:** setiap detik yang sudah lewat di jendela rata-rata harus sudah ada datanya.
   Kalau data tertinggal, bot tidak menembak.
4. **Hanya membeli dari penjual yang sudah ada (taker):** tidak memasang order yang menunggu, dan
   order yang tidak langsung terisi dibatalkan, tidak dikejar.
5. **Hanya bila masih untung setelah fee:** `peluang − harga − fee ≥ SNIPE_MIN_EV` (1.5 sen/kontrak),
   dengan harga beli maksimum `SNIPE_MAX_PRICE` (0.95).
6. **Ukuran taruhan dinamis:** makin yakin dan makin besar untung per kontrak, makin besar taruhannya
   (Kelly yang diperkecil, `SNIPE_KELLY_FRACTION` × saldo), antara `SNIPE_USD` ($3) dan `SNIPE_MAX_USD` ($10).
   Taruhan **baru boleh naik** bila sniper sudah terbukti: minimal `SNIPE_TRUST_TRADES` trade, total
   untung, dan *akurasi yang terbukti secara statistik* (batas bawah 95% Wilson) di atas titik impas.
   Contoh: 35/35 menang baru membuktikan akurasi ~92.8%, sedangkan beli di 0.90 + fee butuh ~94.5%,
   jadi taruhan masih minimum. Setelah kalah sekali hari itu, taruhan kembali ke minimum sampai besok.
   **Pengecualian "terkunci":** bila harga harus bergerak ≥ `SNIPE_LOCK_Z` (5) standar deviasi dalam sisa
   detik agar hasil berbalik, bot langsung menembak dengan `SNIPE_LOCKED_USD` ($6), walau belum terbukti.
   Bot memeriksa harga setiap 1 detik selama jendela tembak.
7. **Rem harian:** setelah kalah `SNIPE_MAX_LOSSES_PER_DAY` kali (default 2), sniper berhenti sampai
   besok (UTC). Opsional: berhenti setelah untung harian mencapai `DAILY_PROFIT_TARGET_USD`.

8. **Laporan setiap round:** saat jendela tembak selesai, bot mencatat peluang tertinggi, ask terbaik,
   untung terbaik (dengan fee flat dan fee risk), dan alasan paling sering tidak menembak. Ringkasannya
   ada di `node src/index.js analyze` bagian **Peluang sniper per round**.
9. **Selalu aktif (probe):** bila sniper tidak menembak, bot mengirim order percobaan **1 kontrak** di
   `SNIPE_PROBE_AT_SEC` detik terakhir (peluang ≥ 90%, harga ≤ 0.99). Tujuannya mengumpulkan data hasil
   nyata di harga pasar. Probe dicatat terpisah (`probe`) dan tidak memengaruhi rem maupun kenaikan
   taruhan sniper. Default hanya aktif di mode simulasi; atur dengan `SNIPE_PROBE_EVERY_ROUND`.

> **Fee resmi Unhedged:** `kontrak × harga × (1 − harga) × koefisien` (taker tier 0 = 0.05). Fee
> memuncak di harga 0.50 dan nyaris nol di harga tinggi: beli di 0.98 hanya ~0.1 sen per kontrak.
> Bot memakai rumus ini secara default (`FEE_MODEL=official`).

> **Risiko yang harus dipahami:** sniper membeli di harga tinggi (misalnya 0.90). Satu kemenangan
> hanya untung sekitar $0.15–0.30, sedangkan satu kekalahan bisa rugi sekitar $2.80. Sniper hanya
> menguntungkan bila akurasinya sangat tinggi (di atas sekitar 95%). Uji di simulasi dulu, lalu lihat
> baris **sniper** di `node src/index.js analyze`.

Strategi lama tetap tersedia dengan `STRATEGY=model`.

## Cara kerja ("pintar"-nya di mana?)

### Aturan resolusi Unhedged (dari data market asli)

> UP menang bila **rata-rata 60 harga penutupan per detik** sebelum market tutup
> **≥ rata-rata 60 detik sebelum window dimulai** (harga acuan). Sumber: candle 1 detik
> Binance (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`); sumber CC dibaca dari data market-nya.
> Harga sama persis dihitung **UP**.

1. **Mencari market.** Setiap 30 detik bot membaca `/api/v1/feed` dan memilih market aktif
   `... Up or Down - 5 Min` untuk BTC/ETH/SOL/CC. Market 15 menit dan 1 jam diabaikan.
2. **Membaca data resmi market:** sumber harga resolusi (`autoResolution.resolverConfig`),
   **harga acuan resmi** (`priceReferences.start`), fee (`feeSchedule`), dan harga teratas
   order book (`orderBookStats`). Data ini diperbarui setiap tick selama window trading.
3. **Mengambil harga dari sumber yang sama dengan Unhedged** (Binance candle 1 detik untuk
   BTC/ETH/SOL). Venue lain yang didukung: MEXC, Bybit, OKX, Gate, KuCoin.
4. **Menghitung peluang UP dengan model rata-rata (TWAP):**

   ```
   rata²_akhir = (jumlah harga yang sudah terjadi + jumlah harga yang akan datang) / 60
   P(UP) = Φ( (E[rata²_akhir] − harga_acuan) / SD[rata²_akhir] )
   ```

   - Dalam 60 detik terakhir, sebagian harga sudah **pasti** (diambil dari candle 1 detik),
     jadi ketidakpastian menyusut cepat. Ini sumber utama edge.
   - Harga mendatang dimodelkan sebagai random walk: varians rata-rata m detik yang dimulai
     τ detik lagi ≈ σ²·(τ + (m+1)(2m+1)/(6m)).
   - `σ` = volatilitas dari candle 1 menit (EWMA), dikali `SIGMA_MULTIPLIER` agar hati-hati.
5. **Hanya trading bila ada edge setelah fee.** Harga BID maksimum dipilih agar
   `peluang − harga − fee ≥ MIN_EDGE`. Fee dihitung konservatif: tarif taker × harga
   (tier 0 = 5%). Bila ada penjual di harga itu atau lebih murah, order langsung terisi.
6. **Ukuran posisi memakai Kelly fraksional** (default ¼ Kelly), dibatasi `MAX_ORDER_USD`
   dan `MAX_OPEN_EXPOSURE_USD`.
7. **Order dinamis dengan histeresis.** Harga order disesuaikan saat peluang bergeser.
   Untuk pindah ke sisi lawan, model harus lebih yakin sebesar `HYSTERESIS`, supaya bot
   tidak bolak-balik karena noise. Semua order dibatalkan `STOP_SECONDS_LEFT` detik sebelum tutup.
8. **Satu posisi per market.** Begitu order terisi, bot menahan posisi sampai selesai dan
   tidak akan membeli sisi lawan.
9. **Deteksi arbitrase complete set.** Bila ask UP + ask DOWN (setelah fee) < $1, bot
   mencatat **PELUANG ARBITRASE** di log dan dashboard (karena 1 UP + 1 DOWN ditukar $1
   lewat autoBurn). Saat ini hanya dideteksi, tidak dieksekusi otomatis.
10. **Rem darurat.** Bila rugi hari ini mencapai `MAX_DAILY_LOSS_USD`, bot berhenti trading.
11. **Simulasi realistis & evaluasi diri.** Di mode DRY_RUN, order tidak langsung dianggap terisi: ±1 detik
    kemudian order book dibaca ulang dan order baru terisi bila penjualnya **masih ada** di harga itu. Bila sudah
    hilang, order dibatalkan dan tidak dikejar, sama seperti uang asli. PnL simulasi sudah dikurangi fee.
    Hasil resmi dari Unhedged dipakai untuk menghitung akurasi dan **Brier score**
    (`logs/decisions.jsonl`).

Market tipe **PARIMUTUEL** (taruhan pool) juga didukung: bot menghitung payout dari ukuran
pool dan hanya bertaruh bila expected value ≥ `MIN_EDGE`.

## Mulai uang asli (uji coba kecil)

1. **Deposit kecil** ke Unhedged (misalnya $20–30).
2. **Buat API key** (Account → API Keys) dengan scope: `market:read`, `balance:read`, `portfolio:read`,
   `user:read`, `order:place`, `order:cancel`, `order:read`. **Jangan** aktifkan `balance:withdraw`.
3. **Ubah `.env`** untuk uji coba 1 kontrak per tembakan:
   ```
   UNHEDGED_API_KEY=ak_...
   DRY_RUN=false
   SNIPE_USD=1
   SNIPE_MAX_USD=1
   SNIPE_LOCKED_USD=1
   MAX_DAILY_LOSS_USD=5
   MAX_OPEN_EXPOSURE_USD=10
   ```
4. `node src/index.js status` untuk memastikan API key & saldo terbaca, lalu `pm2 restart unhedged-bot`.
5. Setelah tiap market selesai, bot **mencocokkan hasil dengan fill asli** dari `GET /api/v1/trades`
   (jumlah kontrak yang benar-benar terisi, harga rata-rata, fee asli). Log: `rekonsiliasi: terisi ...`.
   Lalu angka akhirnya diambil dari **riwayat posisi resmi** `GET /api/v1/portfolio/me/history` (halaman
   *Riwayat Pasar* di website): jumlah saham, biaya, pembayaran, untung/rugi. Jadi hasil di Telegram, dashboard,
   ringkasan, dan `hasil` sama dengan website, termasuk bila di market yang sama Anda juga membeli manual.
   Butuh scope `portfolio:read`. Bila riwayat resmi belum muncul (±1 menit) atau tidak bisa dibaca, bot memakai
   hitungan fill-nya sendiri dan menulis peringatan di log.
   Telegram dan ringkasan gabungan juga menampilkan **Resmi Unhedged hari ini** (semua market akun yang selesai
   sejak 07:00 WIB, termasuk pembelian yang bukan dari bot) beserta selisihnya: `di luar bot +$X`.
6. Setelah ±50 tembakan live dengan hasil mirip simulasi, naikkan bertahap (misalnya `SNIPE_USD=3`,
   `SNIPE_LOCKED_USD=6`, `SNIPE_MAX_USD=10`).

Hentikan kapan saja: `pm2 stop unhedged-bot` (order bot dibatalkan dulu), atau tombol **Jeda Trading**
di `http://IP_VPS:3005/admin`.

## Notifikasi Telegram

Bot bisa mengirim kabar ke Telegram: setiap **tembakan**, **hasil round** (menang/kalah, PnL hari ini,
total, saldo), dan **peringatan** (maintenance, rem harian, market dibatalkan, order gagal).

1. Buat bot di **@BotFather** dan salin tokennya.
2. Buka bot Anda di Telegram dan kirim **/start**.
3. Isi `.env` di VPS: `TELEGRAM_BOT_TOKEN=...`
4. Jalankan `node src/index.js telegram` → perintah ini menampilkan `TELEGRAM_CHAT_ID=...`; tambahkan ke `.env`.
5. Jalankan `node src/index.js telegram` sekali lagi untuk mengirim pesan uji, lalu `pm2 restart unhedged-bot`.

Token hanya disimpan di `.env` (tidak ikut ke git). Jangan bagikan token ke siapa pun.

## Bot belajar dari hasilnya sendiri

Setiap market yang selesai dicatat ke `logs/decisions.jsonl`, termasuk **detail saat order terisi**
(sisa detik, peluang model, harga ask, edge setelah fee). Dari data itu bot belajar dua hal:

1. **Kalibrasi peluang.** Di sisa 150, 90, 45, dan 20 detik, bot mencatat peluang mentah model
   untuk *setiap* market, baik yang ditradingkan maupun tidak. Setelah ada ≥ `CALIBRATION_MIN_SAMPLES`
   market, bot menghitung faktor koreksi **k** per titik waktu:
   - **k < 1**: model terlalu yakin, jadi peluang ditarik ke arah 50%.
   - **k > 1**: model kurang yakin, jadi peluang dipertegas.

   Keputusan trading memakai peluang yang sudah dikoreksi.
2. **Zona rugi.** Trade dikelompokkan menurut sisa waktu saat terisi (0-30s, 30-60s, ...) dan menurut
   aset. Zona yang 60 trade terakhirnya **rugi secara konsisten** (minimal `ADAPTIVE_MIN_TRADES` trade)
   otomatis diblokir. Di zona itu bot hanya mengirim order **probe 1 kontrak**, dan zona dibuka lagi
   bila hasilnya membaik.

Riwayat dimuat ulang saat bot dijalankan, jadi statistik dan pembelajaran **tidak hilang saat restart**.

Lihat hasilnya di panel **Pembelajaran Bot** pada dashboard, atau di terminal:

```bash
node src/index.js analyze
```

Contoh keluaran:

```
== Menurut sisa waktu saat order terisi ==
zona      trade   menang    impas        PnL      ROI
0-30s        12    91.7%    57.4%    +$28.34    59.5%
60-90s       39    56.4%    59.2%    -$10.95    -7.3%  DIBLOKIR
```

Kolom **menang** harus di atas **impas** (harga beli rata-rata + fee) agar untung.

> Catatan: pembelajaran butuh data. Dengan sedikit trade, hasil per zona masih sangat dipengaruhi
> keberuntungan; karena itu ada batas minimal sampel sebelum kalibrasi aktif atau zona diblokir.
> Set `ADAPTIVE=false` untuk mematikan semua penyesuaian otomatis.

## Kebutuhan

- **Node.js 20+** (tidak butuh `npm install`, tanpa dependensi eksternal)
- Akun Unhedged + API key (hanya untuk mode live / perintah `status`)

## Instalasi & penggunaan

```bash
cd unhedged-bot
cp .env.example .env        # lalu edit .env

# 1) Cek market apa saja yang terdeteksi (tidak butuh API key)
npm run discover
node src/index.js discover --raw   # tampilkan JSON mentah market untuk diperiksa

# 2) Jalankan simulasi (DRY_RUN=true): tidak ada order sungguhan
npm start

# Cek koneksi ke sumber harga resmi (Binance & Bybit) dari server ini
node src/index.js check

# Analisis hasil: untung/rugi per zona waktu & aset, kalibrasi model
node src/index.js analyze

# 3) Cek saldo, order, dan posisi (butuh API key)
npm run status

# 4) Tes unit
npm test
```

Untuk **live trading**, isi `UNHEDGED_API_KEY` di `.env` lalu ubah `DRY_RUN=false`.
Hentikan bot dengan `Ctrl+C`: bot akan membatalkan semua order miliknya sebelum keluar.

### Scope API key

Buat di **Account → API Keys**. Yang dibutuhkan:
`market:read`, `balance:read`, `portfolio:read`, `user:read`, `order:place`, `order:cancel`,
`order:read` (ditambah `bet:place`, `bet:read` untuk market PARIMUTUEL).
**Jangan aktifkan `balance:withdraw`.** Bot tidak pernah membutuhkannya.

## Dashboard web

Saat bot berjalan, dashboard otomatis aktif di **port 3005**. Isinya:

- **Ringkasan:** PnL (hari ini / simulasi), win rate, akurasi model + Brier score, saldo, dan meter exposure
- **Harga pasar** BTC/ETH/SOL/CC dengan grafik 1 jam (arahkan kursor/sentuh untuk melihat harga)
- **Market dipantau:** hitung mundur, bar peluang UP vs DOWN, spot vs harga acuan, keputusan bot, dan order aktif
- **Kurva PnL kumulatif** dengan tooltip per trade
- **Riwayat market** dan **jurnal aktivitas** real-time
- **Tombol kontrol:** Jeda/Lanjutkan trading, Batalkan semua order, Lepas rem darurat

Ada dua halaman:

| Alamat | Login | Isi |
|---|---|---|
| `http://IP_VPS:3005` | **tanpa login** | Tampilan lengkap, **hanya melihat**. Cocok untuk Smart TV. Tombol kontrol disembunyikan dan nama akun tidak ditampilkan. |
| `http://IP_VPS:3005/admin` | `DASHBOARD_USER` / `DASHBOARD_PASSWORD` | Sama, plus tombol Jeda/Lanjutkan, Batalkan Semua Order, dan Lepas Rem Darurat. |

- Halaman `/admin` hanya aktif bila `DASHBOARD_PASSWORD` diisi (minimal 8 karakter). Setelah 10 kali
  gagal login, IP tersebut diblokir selama 15 menit.
- Ingin semua halaman wajib login? Set `DASHBOARD_PUBLIC_VIEW=false`.
- Tampilan tanpa login tetap menampilkan saldo dan hasil trading kepada siapa pun yang tahu IP dan port-nya.

### TWAP 60 detik di kartu market

Hasil market Up/Down ditentukan oleh **TWAP 60 detik**: rata-rata harga per detik selama 60 detik terakhir sebelum
tutup, dibanding harga acuan. Setiap kartu market (dashboard per akun dan dashboard gabungan) menampilkan:

- **60 detik terakhir:** `resmi berjalan · 35/60 dtk` = rata-rata dari detik-detik jendela resmi yang sudah lewat,
  dengan bilah progres emas. Angka ini yang akhirnya menentukan menang/kalah.
- **Sebelum itu:** `perkiraan · rata-rata 60 dtk terakhir` = rata-rata harga 60 detik terakhir aset itu, sebagai
  gambaran bila market tutup sekarang (disegarkan tiap ±5 detik).
- Selisih dengan acuan dalam persen: ▲ di atas acuan = UP, ▼ di bawah acuan = DOWN.

**TWAP real-time (`TWAP_STREAM=true`, default aktif).** Harga per detik diambil langsung dari bursa lewat
WebSocket, sumber yang sama dengan resolusi Unhedged: kline 1 detik Binance (BTC/ETH/SOL) dan setiap trade Bybit
(CC, tidak lagi terbatas 60 trade per permintaan). Hasilnya:

- Kotak TWAP diperbarui **tiap detik** (tanda `real-time`), di 60 detik terakhir sampai **60/60** (tidak berhenti
  di ±56/60 lagi).
- Saat market tutup, kotak berubah emas: `selesai · 60/60 dtk · hasil versi bot: UP/DOWN`. Angka ini lengkap
  di detik penutupan, sebelum Unhedged mengumumkan harga akhir (biasanya beberapa detik kemudian).
- Data dashboard dikirim tiap detik (`DASHBOARD_PUSH_MS=1000`, dashboard per akun & gabungan).
- Data real-time hanya dipakai bila koneksi tersambung terus sejak sebelum jendela dimulai. Bila putus, bot
  tersambung ulang otomatis dan sementara memakai REST seperti sebelumnya.
- Keputusan beli tetap memakai REST, kecuali `TWAP_STREAM_TRADE=true`. Catatan `cek-twap` bagian 2 kini memakai
  data real-time, jadi bisa dibuktikan dulu sama persis dengan harga resmi sebelum menyalakannya.
- Cek koneksi dari VPS: `node src/index.js check` (bagian "Cek TWAP real-time").

Desimal harga di dashboard: BTC/ETH 2 angka, SOL 3 angka (mis. $59.553), CC 5 angka (mis. $0.06742).

#### Cek akurasi TWAP: `cek-twap`

```bash
node src/index.js cek-twap        # 3 jam terakhir
node src/index.js cek-twap 12     # 12 jam terakhir (maks 150 market terbaru)
```

Membandingkan TWAP hitungan bot dengan harga **resmi** Unhedged (`priceReferences`, harga acuan & harga akhir)
di market yang sudah selesai. Hanya membaca, tidak membeli.

1. **Dihitung ulang** dari data bursa yang sama (Binance 1 detik) untuk BTC/ETH/SOL: berapa yang sama persis,
   selisih rata-rata & terbesar, dan apakah pemenang UP/DOWN sama dengan hasil resmi.
2. **Dicatat bot sendiri** saat market selesai (semua aset, termasuk CC): setiap catatan settle kini menyimpan
   `twap60` (TWAP 60 detik hitungan bot + harga akhir resmi). CC memakai trade Bybit yang hanya tersedia ±15 menit,
   jadi CC hanya bisa dicek lewat catatan ini; bagian ini mulai terisi setelah update dijalankan.

## Deploy di VPS dengan PM2 (dikendalikan dari Termux)

### 1. Masuk ke VPS dari Termux

```bash
pkg update && pkg install openssh
ssh root@IP_VPS_ANDA
```

### 2. Pasang Node.js, Git, dan PM2 di VPS (Ubuntu/Debian)

```bash
curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
apt install -y nodejs git
npm install -g pm2
node -v   # pastikan v20 atau lebih baru
```

### 3. Ambil kode dan atur konfigurasi

```bash
git clone https://github.com/ricko130911/Airdrop.git
cd Airdrop
git checkout ccr-11623a72-xsp3o6   # lewati bila sudah di-merge ke main
cd unhedged-bot
cp .env.example .env
nano .env    # isi DASHBOARD_PASSWORD (dan UNHEDGED_API_KEY untuk live)
```

Repo privat? Saat `git clone` diminta login, pakai username GitHub dan
**Personal Access Token** sebagai password.

### 4. Jalankan dengan PM2

```bash
pm2 start ecosystem.config.cjs
pm2 save                 # simpan daftar proses
pm2 startup              # jalankan perintah yang ditampilkan agar bot hidup lagi setelah VPS reboot
```

### 5. Buka port 3005

```bash
ufw allow 3005/tcp       # bila memakai UFW
```

Bila VPS di cloud (AWS, GCP, Vultr, DigitalOcean, dan lain-lain), buka juga port **3005/TCP**
di firewall / security group panel penyedia VPS.

### 6. Buka dashboard

Di browser HP atau laptop: **`http://IP_VPS_ANDA:3005`**, lalu login.

### Perintah PM2 yang berguna

```bash
pm2 status                    # status bot
pm2 logs unhedged-bot         # lihat log real-time (Ctrl+C untuk keluar)
pm2 restart unhedged-bot      # restart setelah mengubah .env
pm2 stop unhedged-bot         # hentikan bot (order bot dibatalkan dulu)
git pull && pm2 restart unhedged-bot   # update ke versi terbaru
```

> `ecosystem.config.cjs` sengaja memakai `instances: 1`. Jangan jalankan lebih dari satu
> bot dengan API key yang sama, karena order bisa dobel.

### Keamanan (disarankan)

`http://` tidak terenkripsi, jadi password dikirim tanpa enkripsi. Pilihan yang lebih aman:

- **SSH tunnel dari Termux:** set `DASHBOARD_HOST=127.0.0.1` di `.env`, lalu di Termux jalankan
  `ssh -L 3005:127.0.0.1:3005 root@IP_VPS_ANDA` dan buka `http://localhost:3005` di HP. Port 3005
  tidak perlu dibuka di firewall.
- Atau pasang HTTPS lewat reverse proxy (Caddy/Nginx) dengan domain sendiri.

### Alternatif: jalankan langsung di Termux (tanpa VPS)

```bash
pkg install nodejs git
npm install -g pm2
# lalu langkah 3, 4, dan 6 di atas; buka http://localhost:3005
```

Android bisa mematikan Termux di background. Aktifkan `termux-wake-lock` dan matikan
optimasi baterai untuk Termux. VPS tetap lebih stabil untuk bot 24 jam.

## Beberapa akun

Satu proses bot per akun, masing-masing dengan file `.env` sendiri:

| File | Proses PM2 | Log | Contoh port dashboard |
|---|---|---|---|
| `.env` | `unhedged-bot` | `logs/` | 3005 |
| `.env.akun2` | `unhedged-bot-akun2` | `logs-akun2/` | 3006 |
| `.env.<nama>` | `unhedged-bot-<nama>` | `logs-<nama>/` | 3007, … |

```bash
cp .env .env.akun2
nano .env.akun2            # ganti UNHEDGED_API_KEY dan DASHBOARD_PORT=3006
ENV_FILE=.env.akun2 node src/index.js check     # cek akun kedua
pm2 start ecosystem.config.cjs && pm2 restart ecosystem.config.cjs --update-env && pm2 save
```

- Tiap akun punya saldo, rem harian, statistik, dan dashboard sendiri. Pesan Telegram diberi label `[akun2]`.
- Batas request publik Unhedged (600/menit) berlaku **per IP**, jadi `ecosystem.config.cjs` membagi
  jatahnya otomatis (`PUBLIC_RPS`): 1 akun = 9/dtk, 2 akun = 4/dtk, 3 akun = 3/dtk, 4 akun = 2/dtk.
  Makin banyak akun, makin jarang tiap market terbaca lewat REST; **mode kilat** (di bawah) tidak terkena batas ini.
- Semua akun menembak market yang sama dan berebut penjual yang sama: akun kedua biasanya hanya
  mendapat sisa kontrak yang tidak diambil akun pertama.
- Laporan per akun: `ENV_FILE=.env.akun2 node src/index.js analyze --live`.
- **Ringkasan gabungan di Telegram**: bila ada >= 2 akun, `ecosystem.config.cjs` juga menjalankan proses
  `unhedged-summary`. Setiap round yang ditembak selesai, proses ini menunggu `SUMMARY_WAIT_MS` (45 dtk)
  agar hasil semua akun masuk, lalu mengirim satu pesan: hasil round per akun, lalu hari ini · total · saldo
  per akun, dan jumlah semua akun. Pesan per akun bisa dimatikan dengan `TELEGRAM_NOTIFY_SHOTS=false` /
  `TELEGRAM_NOTIFY_RESULTS=false` (di `.env` masing-masing akun).
- Blok **SEMUA AKUN** juga menampilkan rupiah (≈ Rp). Kurs diambil otomatis setiap round dari Indodax
  USDT/IDR (real-time), cadangan kurs resmi; isi `USD_IDR=16500` di `.env` utama untuk kurs tetap.
- Pastikan penggunaan beberapa akun sesuai aturan Unhedged; itu tanggung jawab pemilik akun.

### Dashboard gabungan semua akun (port 3009)

Proses `unhedged-summary` juga membuka **satu halaman untuk semua akun** di `http://IP_VPS:3009`:

- **Pita harga berjalan:** BTC/ETH/SOL/CC (harga, perubahan 1 jam, grafik mini) dan PnL hari ini tiap akun.
- **Ringkasan:** PnL bot hari ini semua akun (dengan batang per akun dan persen menang), PnL resmi Unhedged
  hari ini, total bot, saldo semua akun, dan posisi terbuka sekarang (dibanding batas exposure).
- **Kurva PnL:** garis untung/rugi kumulatif tiap akun + garis "Semua", hari ini atau 24 jam. Sentuh/arahkan
  kursor untuk melihat nilai tiap akun di jam itu; ada juga tampilan tabel.
- **Harga pasar:** grafik 1 jam tiap aset.
- **Per akun:** status (LIVE / OFFLINE / DIJEDA / BERHENTI), PnL hari ini (🎯 sniper · 🟦 pembuka · ⏱️ akhir),
  cincin persen menang, kurva hari ini, saldo, total bot, resmi Unhedged, posisi terbuka, ping, status order book,
  lama berjalan, dan tautan ke dashboard akun itu (3005–3008). Tiap akun punya warna sendiri di semua bagian.
- **Round berjalan:** satu kartu per market dengan cincin hitung mundur, peluang UP/DOWN, **TWAP 60 detik**, harga vs
  acuan, ask UP/DOWN, dan baris tiap akun: posisi yang dipegang, order aktif, atau keputusan bot. Kartu menyala emas saat
  masuk zona tembak (sisa 45 detik).
- **Hasil terbaru** dan **aktivitas langsung** (jurnal semua bot): baris baru meluncur masuk, dan setiap hasil
  baru memunculkan notifikasi kecil ✅ menang / ❌ kalah di pojok kanan bawah.
- Angka bergerak saat berubah (kilatan hijau/merah). Bila perangkat diatur "kurangi gerakan", animasi dimatikan.

Cara kerja: halaman ini **hanya melihat** dan tidak punya tombol kontrol. Datanya diambil dari dashboard tiap
akun (`/api/state` di 127.0.0.1) setiap 3 detik, dipakai bersama oleh semua penonton, jadi tidak membebani bot.
Bila dashboard satu akun mati, kartunya ditandai OFFLINE dan memakai data terakhir dari `status.json`.

```bash
pm2 restart unhedged-summary
pm2 logs unhedged-summary --lines 30 --nostream | grep "Dashboard gabungan"
ufw allow 3009/tcp       # bila memakai UFW; di Vultr buka juga port 3009/TCP di firewall grup
```

- Ganti port dengan `COMBINED_DASHBOARD_PORT` di `.env` utama; `0` = dimatikan.
- Wajib login bila `.env` utama berisi `DASHBOARD_PUBLIC_VIEW=false` dan `DASHBOARD_PASSWORD` (minimal 8
  karakter); login sama dengan dashboard akun 1. Tanpa itu, siapa pun yang tahu IP dan port bisa melihat saldo.

## Perekam pasar (riset, hanya membaca)

`node src/index.js orderbook [detik] [ASET]` menampilkan order book & transaksi langsung dari WebSocket gateway
Unhedged, dan di 60 detik terakhir tiap round membandingkan isi gateway dengan yang dibaca bot.

`node src/index.js record [jam]` merekam ke `logs-recorder/rekaman.jsonl` (tidak membeli apa pun):
setiap transaksi (sisa detik, harga, jumlah, siapa yang mengambil inisiatif, antrean order beli) dan, di 3 menit
terakhir tiap round, harga beli termurah & order beli tertinggi UP/DOWN plus keyakinan model bot.

```bash
pm2 start src/index.js --name unhedged-recorder --no-autorestart -- record 12   # rekam 12 jam
node src/index.js record-report                                                # laporan
pm2 delete unhedged-recorder                                                   # bila ingin berhenti lebih awal
```

Laporan menghitung: bila bot menembak (syarat sama) di sisa 45-90 atau 90-180 detik, berapa tembakan, menang,
dan PnL-nya; transaksi di harga >= 0.90 menurut sisa waktu dan sisi menang/kalah; serta perkiraan kasar
peluang memasang order beli yang menunggu di 0.95-0.97.

Setiap transaksi juga dicatat bersama keyakinan bot saat itu (di sisa waktu berapa pun), sehingga laporan bagian 4-5
menunjukkan **kapan dan di harga berapa semua transaksi nyata terjadi**, lalu menguji beberapa strategi pada
transaksi itu (sniper sekarang, sniper mulai 3 menit, membeli lebih awal di harga 0.50-0.93 saat bot yakin):
jumlah beli, persen menang, PnL dan ROI per $10. Angkanya batas atas, karena bot harus lebih cepat dari pembeli lain.

## Mode kilat: order book langsung (opsional)

Masalah cara lama (`BOOK_SOURCE=rest`): bot membaca order book lewat REST, dan jatah request dibagi antar akun.
Dengan 4 akun tiap akun hanya boleh 2 request/detik, sehingga di awal jam (12 market sekaligus di jendela tembak)
tiap market baru terbaca ~6 detik sekali. Penjual yang muncul sering sudah diambil orang lain sebelum order bot
tiba: order terkirim tetapi tidak terisi.

`BOOK_SOURCE=gateway` (mode kilat) membaca order book **langsung** dari WebSocket gateway Unhedged
(`wss://market-gateway.unhedged.gg/ws`, sama seperti situs Unhedged):

- Setiap perubahan order book langsung dievaluasi: begitu penjual muncul di harga yang lolos syarat sniper,
  bot menembak saat itu juga (ditandai ⚡ di log, Telegram, dan dashboard), tanpa menunggu tick berikutnya.
- Syarat sniper **tidak berubah**: peluang minimal, rentang harga, EV, pengaman harga berbalik, batas percobaan,
  rem harian, dan target harian tetap sama. Yang berubah hanya seberapa cepat bot melihat penjual.
- Bot membeli paling banyak sejumlah kontrak yang benar-benar dijual saat itu (`SNIPE_CAP_TO_DEPTH=true`),
  jadi tidak ada sisa order yang menggantung lalu dibatalkan.
- Satu market tidak bisa ditembak dua kali bersamaan (evaluasi tick dan event WebSocket dikunci per market).
- Bila gateway terputus, bot tetap trading memakai REST dan terus mencoba menyambung ulang. Selama terputus,
  log mencatat `masih terputus sejak ...` tiap 5 menit beserta error terakhir. Bila terputus lebih dari
  `GATEWAY_ALERT_MIN` menit (default 5), Telegram mendapat satu peringatan, lalu satu pesan saat tersambung lagi.
- Request REST berkurang: harga acuan dan status market dicek setiap `LIVEBOOK_REST_MS` (15 dtk).
- Bila WebSocket terputus atau data belum siap, bot otomatis memakai REST seperti biasa lalu menyambung ulang.
- Dashboard: bar ping menampilkan `⚡ order book langsung: tersambung (x/y market)` dan kolom Ask diberi ⚡.

Uji dulu di satu akun:

```bash
grep -q '^BOOK_SOURCE=' .env.akun4 && sed -i 's/^BOOK_SOURCE=.*/BOOK_SOURCE=gateway/' .env.akun4 || echo 'BOOK_SOURCE=gateway' >> .env.akun4
pm2 restart unhedged-bot-akun4
pm2 logs unhedged-bot-akun4 --lines 30     # cari "Mode kilat aktif" dan "Order book langsung (gateway) tersambung"
```

Kembali ke cara lama: ganti menjadi `BOOK_SOURCE=rest` lalu restart.

Penting: mode kilat tidak bisa menciptakan penjual. Bila order book memang kosong, bot tetap tidak membeli.

## Mode pembuka: beli kecil lebih awal (opsional)

`OPENER_ENABLED=true` menambah satu langkah sebelum jendela sniper: sejak sisa `OPENER_MAX_SEC` (240 dtk) bot
membeli kecil (`OPENER_USD`, default $2) dari penjual yang ada bila peluang model >= `OPENER_MIN_PROB`, harga di
`OPENER_MIN_PRICE`-`OPENER_MAX_PRICE`, dan untung setelah fee >= `OPENER_MIN_EDGE`. Satu pembelian per round.

- Bila kemudian arah yang sama menjadi pasti, sniper **menambah** satu kali dengan taruhan besar (syarat sniper
  tidak berubah). Bila arah berbalik, posisi kecil ditahan dan tidak ditambah.
- Belajar sendiri: hasil dicatat per rentang harga (0.50-0.70, 0.70-0.85, 0.85+); rentang yang setelah
  `OPENER_LEARN_TRADES` trade (7 hari terakhir) totalnya rugi diblokir otomatis. Peluang di sisa 150 dan 90 detik
  ikut dikalibrasi dari hasil nyata.
- `OPENER_LEARN_BY_SIDE=true` (default mati): belajar juga per **aset × arah**. Bila misalnya beli "CC DOWN"
  terbukti rugi (>= `OPENER_LEARN_TRADES` posisi dalam 7 hari, total rugi), pembuka berhenti membeli CC DOWN
  sementara CC UP dan BTC DOWN tetap jalan. Dibuka lagi bila hasilnya membaik atau datanya lewat 7 hari. Lihat
  dulu bagian "UP / DOWN per aset" di laporan `pembuka`.
- `OPENER_PROB_MODE=cal` memakai peluang yang sudah dikoreksi dari hasil nyata (lebih sering membeli);
  default `min` memakai yang paling hati-hati. Kalibrasi kini juga dipelajari di sisa 600 & 240 detik.
- Telegram: tiap pembelian pembuka dikirim sebagai 🟦 PEMBUKA (matikan dengan `OPENER_NOTIFY=false`). PnL "hari ini" &
  "total" di Telegram, ringkasan gabungan, dan dashboard menghitung sniper + pembuka. Rem pembuka dan rentang harga
  yang diblokir karena terbukti rugi juga dikabarkan lewat Telegram.
- Rem sendiri: `OPENER_MAX_DAILY_LOSS_USD`. Kekalahan pembuka tidak dihitung ke rem sniper.
- `OPENER_ASSETS` (default kosong = semua aset): batasi pembuka ke aset tertentu, mis. `OPENER_ASSETS=BTC,ETH,SOL`
  untuk mengeluarkan CC dari pembuka saja. Sniper tetap memantau semua aset di `ASSETS`. Di dashboard market yang
  dilewati tertulis `pembuka: CC tidak termasuk OPENER_ASSETS`.
- Laporan: `node src/index.js pembuka [jam]` (default 168 jam = 7 hari, semua akun) menampilkan hasil pembuka per
  aset, rentang harga beli, aset × harga, durasi market, dan per hari, lengkap dengan "yakin model" dibanding
  persentase menang sebenarnya. Yakin model jauh di atas menang = model terlalu yakin di kelompok itu. Di akhir
  laporan ada saran `OPENER_ASSETS` bila sebuah aset rugi dengan data cukup (>= `OPENER_LEARN_TRADES` posisi).
- Bagian **ARAH BELI** di laporan yang sama memisahkan beli UP vs DOWN (juga UP/DOWN per aset dan per hari), dan beli *searah* vs *melawan* gerak
  harga ronde 5 menit terakhir yang sudah selesai saat membeli (strike batas terakhir dibanding strike 5 menit
  sebelumnya, diambil dari catatan semua market). Contoh melawan: ronde sebelumnya naik, pembuka beli DOWN. Bila
  yang melawan rugi dan yang searah untung dengan data cukup, laporan menyarankan filter arah. Hanya laporan;
  cara bot membeli tidak berubah.

### Pembuka pintar: taruhan lebih besar hanya di kelompok yang terbukti (opsional)

`OPENER_SMART=true` (default mati) menaikkan taruhan pembuka dari `OPENER_USD` sampai `OPENER_SMART_MAX_USD`,
**hanya** di kelompok aset × harga beli (mis. `BTC 0.85+`, `ETH 0.70-0.85`) yang terbukti untung:

- Data: hasil pembuka `OPENER_SMART_DAYS` (7) hari terakhir **gabungan semua akun** (lebih banyak data daripada
  satu akun), dibaca ulang tiap 10 menit di awal round (jauh dari detik-detik sniper).
- Syarat: minimal `OPENER_SMART_MIN_N` (30) posisi di kelompok itu, dan ROI "aman" (rata-rata dikurangi satu
  standard error, jadi tidak terlalu optimis) di atas 0. ROI aman >= `OPENER_SMART_FULL_ROI` (8%) = taruhan
  maksimal; di bawahnya taruhan naik sebagian (mis. ROI aman 4% = setengah jalan).
- Kelompok yang belum terbukti atau mulai rugi otomatis kembali ke taruhan biasa. Syarat beli pembuka (yakin,
  untung minimal, rentang harga) tidak berubah; jumlah saham tetap dibatasi penjual yang ada di order book.
- Setiap order pembuka mencatat `smart` (kelompok, skala, ROI) dan `depthAtPrice` (saham tersedia di harga itu).
- Laporan `node src/index.js pembuka` punya bagian **PEMBUKA PINTAR**: skala & taruhan tiap kelompok dan perkiraan
  untung per hari untuk beberapa batas maksimal. Perkiraan itu optimis (dihitung dari data yang sama).
- Risiko: kekalahan juga membesar (satu kekalahan bisa sebesar `OPENER_SMART_MAX_USD`, dan satu market sering
  dibeli di semua akun sekaligus). Naikkan `OPENER_MAX_DAILY_LOSS_USD` secukupnya (mis. 2-3x batas maksimal).
- Tidak menjamin beli di setiap round: tanpa penjual di harga yang masih untung, bot tidak membeli.
- Risiko lebih tinggi daripada sniper (di tengah round arah bisa berbalik). Lihat hasilnya dengan
  `node src/index.js analyze --live` (strategi `opener`).

## Sniper: untung minimal per tembakan (opsional)

`SNIPE_MIN_PROFIT_USD=0.5` membuat setiap tembakan sniper ditujukan untung **minimal $0.5 bila menang**:

| Harga | Untung/saham (setelah fee) | Saham | Modal | Untung bila menang |
|---|---|---|---|---|
| 0.93 | 6.7¢ | 8 | $7.47 | $0.53 |
| 0.95 | 4.8¢ | 11 | $10.48 | $0.52 |
| 0.96 | 3.8¢ | 14 | $13.47 | $0.53 |
| 0.97 | 2.9¢ | 18 | $17.49 | $0.51 |

- Modal hanya dinaikkan bila ukuran biasa (`SNIPE_USD`..`SNIPE_MAX_USD`) belum cukup; tidak pernah dikecilkan.
- Tembakan **dilewati** bila modal yang diperlukan > `SNIPE_MIN_PROFIT_MAX_USD` (default $20), atau penjual /
  saldo / `MAX_OPEN_EXPOSURE_USD` tidak cukup untuk untung sebesar itu. Jadi tembakan lebih jarang tetapi lebih besar.
- Risiko ikut naik: bila kalah, yang hilang adalah modalnya (lihat kolom Modal). Rem `SNIPE_MAX_LOSSES_PER_DAY`
  dan `MAX_DAILY_LOSS_USD` tetap berlaku.
- Data live: tembakan terisi di bawah 0.93 rugi (18 trade, menang 72%, -$51); di 0.93 ke atas 914 trade menang
  99.7%. Pakai bersama `SNIPE_MIN_PRICE=0.93`.

## Mode pembeli akhir: beli kecil di detik akhir bila untung besar (opsional)

Sniper hanya membeli bila sudah >= 97% yakin **dan** ada penjual <= 0.97. Di data nyata itu jarang: hanya ~3% round
punya penjual di sisi pemenang saat bot yakin, jadi sniper sering diam di bawah 60 detik.

`LATE_ENABLED=true` menambah langkah di jendela sniper: bila sniper tidak membeli, bot membeli kecil (`LATE_USD`,
default $2) dari penjual yang ada **hanya** di kelompok yang terbukti untung di data 1025 transaksi bot lama
(`tools/analisis-bot-lama.mjs`):

| Data bot lama | Hasil | Aturan default |
|---|---|---|
| edge >= 6¢ | ROI +10.9% s/d +21.2% | `LATE_MIN_EDGE=0.06` |
| edge < 6¢ | ROI -1.4% s/d +0.5% | dilewati |
| harga 0.93-0.97 | impas (-0.1%) | `LATE_MAX_PRICE=0.92` |
| BTC / CC | +10.8% / +19.8% | `LATE_ASSETS=BTC,CC` |
| ETH / SOL | -2.7% / -3.1% | dilewati |
| market 1 jam | -70.5% (16 trade) | `LATE_MAX_DURATION_SEC=900` |
| sisa 45-120 dtk | +0.2% / -13.6% | jendela `LATE_MAX_SEC=45` |

- Satu posisi per round; bila kemudian arah sama menjadi pasti, sniper boleh **menambah** (`LATE_ADD_SNIPE`).
- Rem rugi harian sendiri (`LATE_MAX_DAILY_LOSS_USD`, default $6) dan pembelajaran per rentang harga sendiri
  (`LATE_LEARN_TRADES`): rentang yang terbukti rugi diblokir otomatis. Tidak memengaruhi pembuka maupun sniper.
- Telegram: ⏱️ AKHIR untuk pembelian, "· akhir" di hasil; ringkasan gabungan menandai ⏱️ dan ⏱️+🎯.
- Data bot lama berasal dari model lain dan 24 jam terakhirnya rugi; jadi uji di **satu akun** dulu dan lihat
  `node src/index.js hasil` (strategi "akhir") setelah 1-2 hari.

## Laporan: data simulasi atau uang asli?

Perintah `hasil`, `kalah`, `riwayat`, `bayangan`, `pembuka`, dan `cek-pengaman` tidak pernah mencampur keduanya. Baris
pertama menyebut data mana yang dipakai (`DATA: SIMULASI` / `DATA: UANG ASLI`):

- semua akun `DRY_RUN=true` → otomatis data **simulasi**;
- ada akun uang asli → data **uang asli**;
- pilih sendiri: tambahkan `--simulasi` atau `--live`, mis. `node src/index.js hasil --live`.

## Cek: apakah bot membeli? (hanya membaca)

```bash
node src/index.js hasil        # 24 jam terakhir
node src/index.js hasil 12     # 12 jam terakhir
```

Per akun: posisi yang terisi per strategi (pembuka/akhir/sniper) dengan menang/kalah & untung/rugi, jumlah round yang
dikirimi order (termasuk yang tidak terisi), dan jam order terakhir (WIB). Posisi baru dihitung setelah round selesai.
Strategi `manual` = posisi di market yang dikirimi order bot tetapi bukan dari order bot yang terisi (mis. bot lain).

## Cek: kenapa kalah? (hanya membaca)

```bash
node src/index.js kalah        # 7 hari terakhir
node src/index.js kalah 24     # 24 jam terakhir
node src/index.js kalah 3 --harga   # + jejak harga per detik tiap tembakan yang kalah
```

Tiap posisi bot yang kalah: jam (WIB), aset, sisi, saham @ harga, rugi (angka resmi Unhedged bila ada), lalu order
saat membeli (sisa detik, seberapa yakin, untung per kontrak, kilat, umur data yang dipakai) dan selisih harga
terakhir yang dilihat bot terhadap harga acuan, serta TWAP 60 detik akhir hitungan bot vs resmi. Market yang kalah
di beberapa akun sekaligus ditandai sebagai satu kejadian.

`--harga` (BTC/ETH/SOL, maks 10 tembakan terbaru di 60 detik terakhir) mengambil harga Binance per detik untuk
jendela TWAP lalu menampilkan: selisih harga dari acuan tiap 5 detik dan tiap detik sejak 5 detik sebelum tembak,
TWAP berjalan saat tembak (sebenarnya vs yang dilihat bot), batas rata-rata sisa detik agar sisi yang dibeli kalah,
dan kesimpulan: data bot tertinggal, harga sudah bergerak sebelum tembak, harga berbalik **setelah** tembak, atau
hasil resmi memakai data yang berbeda. Untuk **berbalik murah** (yang sengaja membeli sisi yang sedang kalah):
"rata-rata berjalan masih di sisi lawan, harga tidak menyeberang cukup jauh" bila bot melihatnya dengan benar.

## Pengaman sniper data segar (SNIPE_FRESH_GUARD)

Model memperkirakan volatilitas dari candle 1 menit. Saat harga bergerak cepat di detik-detik terakhir, bot bisa
"yakin 99.9%" padahal harga sedang menuju batas, dan penjual yang muncul saat itu biasanya sudah melihat gerakannya
(contoh 10/12: ETH 12:10 & 12:20, BTC 12:25, semuanya kalah ±$27-$29 per akun). Dengan `SNIPE_FRESH_GUARD=true`,
tepat sebelum menembak (termasuk tembakan kilat) bot mengambil harga per detik terbaru (stream, atau REST) lalu:

- menghitung ulang TWAP berjalan dan **batas rata-rata sisa detik** agar sisi yang dibeli kalah;
- **ruang aman** = jarak harga terbaru ke batas itu, dibagi simpangan rata-rata sisa detik dari volatilitas
  1 detik terakhir (75 dtk) atau volatilitas model bila lebih besar. Di bawah `SNIPE_FRESH_MIN_Z` → tidak menembak;
- **arah harga**: bergerak ke arah batas >= `SNIPE_MOMENTUM_FRAC` × ruang aman dalam `SNIPE_MOMENTUM_SEC` detik
  → tidak menembak. Data per detik tidak lengkap → tidak menembak.

Di log: `sniper DITAHAN: pengaman: ...`. Uji dulu setelannya pada tembakan sniper yang sudah terjadi:

```bash
node src/index.js cek-pengaman            # 7 hari, setelan dari .env
node src/index.js cek-pengaman 72 --z 4 --frac 0.5 --sec 10
```

Laporan: kekalahan yang akan ditahan (rugi dihindari) vs kemenangan yang ikut ditahan (untung hilang), detail tiap
kekalahan, dan perbandingan beberapa setelan. CC (Bybit) tidak bisa diuji karena riwayat per detik tidak tersedia.

## Sniper mode pantau (SNIPE_ENABLED=false)

Sniper tetap menghitung peluang, membaca order book, dan menjalankan semua pengaman, tapi tembakan yang lolos
**tidak dikirim**. Tidak ada tambahan ke posisi pembuka dan tidak ada order percobaan. Pembuka tetap berjalan.
Di log: `sniper MODE PANTAU: akan menembak UP @ 0.97, tidak dikirim` (sekali per market). Di laporan
`riwayat`, tabel "KENAPA SNIPER" menghitungnya di kolom `ditahan` dengan alasan `sniper dimatikan (mode pantau)`:
itu jumlah round per hari yang AKAN ditembak. Bila angka itu kembali tinggi (penjual 0.97 kembali), sniper bisa
dinyalakan lagi dengan `SNIPE_ENABLED=true`.

Tiap tembakan mode pantau juga dicatat (`kind: 'shadow'`, sekali per market) agar laporan `bayangan` bisa menilai
hasilnya dengan hasil round sesungguhnya.

## Mode bayangan: bot asli vs versi lebih hati-hati (hanya membaca, tanpa uang)

```bash
node src/index.js bayangan        # 7 hari terakhir
node src/index.js bayangan 14
```

1. **Pembuka + koreksi yakin per aset x arah.** Dari hasil nyata gabungan semua akun (satu sampel per market)
   dihitung faktor koreksi `k` per kelompok, mis. CC DOWN (temperature scaling; `k <= 1`, jadi koreksi hanya
   **menurunkan** rasa yakin, tidak pernah menaikkan; butuh >= 30 market selesai). Tiap posisi pembuka yang benar-benar
   dibeli diputuskan ulang: dilewati bila untung yang diharapkan setelah koreksi < `OPENER_MIN_EDGE`. Uji ini
   **walk-forward**: koreksi untuk sebuah pembelian hanya memakai hasil yang sudah selesai SEBELUM pembelian itu
   (7 hari ke belakang), jadi tidak mengintip masa depan. Laporan membandingkan bot ASLI vs bot KOREKSI: jumlah posisi,
   menang, untung/rugi, ROI, kalah yang dihindari vs menang yang ikut hilang, per aset x arah, per hari, dan faktor
   koreksi saat ini.
2. **Sniper mode pantau.** Tembakan yang AKAN dikirim saat `SNIPE_ENABLED=false` dinilai dengan hasil round:
   untung/rugi seandainya sniper menyala (dengan fee), per hari, per aset, dan 10 tembakan terakhir. Baru terisi
   setelah bot di-restart dengan versi ini.
3. **Pembuka sampai detik akhir (sisa 45 detik sampai `SNIPE_MIN_SEC`).** Pembuka asli berhenti di sisa 45 detik.
   Bot mencatat (tanpa membeli) apa yang terjadi seandainya pembuka tetap aktif sampai detik akhir, dengan aturan
   pembuka yang sama (yakin, untung minimal, harga, `OPENER_ASSETS`, pembelajaran), sekali per market:
   - **Beli di detik akhir** (`opener-end`): belum ada posisi di round itu. Dipisah juga yang berada di zona
     "harga mencurigakan" sniper (sangat yakin tapi penjual murah). Tidak dicatat bila `LATE_ENABLED=true`.
   - **Balik arah** (`opener-flip`): sudah memegang posisi pembuka, lalu arah BERBALIK dan sisi baru lolos aturan
     pembuka -> seandainya bot membeli sisi baru untuk melindungi posisi. Laporan memisah balik arah yang
     menyelamatkan (posisi awal ternyata kalah) dan yang memakan untung (posisi awal ternyata menang), serta
     selisihnya dibanding hanya menahan.
   Di log: `bayangan pembuka BALIK ARAH: memegang UP, akan membeli DOWN @ 0.80 ..., tidak dikirim`.
4. **Berbalik murah (sisa 60 detik terakhir).** Model yakin >= 60% pada satu arah, tetapi pasar masih menjual sisi
   itu murah (< 0.50) dan untung yang diharapkan >= 10¢ per kontrak -> seandainya bot membeli kecil ($2). Rugi paling
   banyak $2, bila menang dibayar berlipat (mis. 11 kontrak @ 0.16 -> +$9). Sekali per market; pada evaluasi
   berikutnya (1-8 detik kemudian) dicek apakah penjual murah itu **masih ada** (bukan harga sekejap yang tidak bisa
   dibeli). Laporan: menang vs **impas** (persen menang minimal agar tidak rugi), per harga, per yakin model, per
   aset, dan masih ada / hilang. Angka setelan ada di `CHEAP` (`src/strategy.js`, fungsi `decideCheap`).
   Juga dipisah per **arah gerak harga** ~10 detik sebelum membeli, dilihat dari sisi yang dibeli: *searah* (harga
   bergerak ke sisi itu), *melawan* (menjauhinya, lebih dari setengah gerak normal 10 detik), *datar*; satu kali lagi
   khusus yang penjualnya masih ada. Lalu per **harga saat beli vs rata-rata 60 detik yang sudah berjalan**:
   *mendukung* (harga lebih jauh ke sisi yang dibeli) atau *melawan* (harga sudah kembali ke arah acuan, seperti
   kejadian SOL 15/12: UP dibeli saat harga 55.770 di bawah rata-rata 55.785). Hanya pencatatan: keputusan beli tidak
   berubah. Catatan sebelum update ini tampil sebagai "tidak tercatat".
   Di log: `bayangan BERBALIK MURAH: model UP 85.0%, pasar menjual @ 0.16 -> akan membeli 11 kontrak ..., tidak dikirim`.

Bagian 1-4 tidak membeli apa pun: ini hanya laporan. Bayangan menganggap order terisi penuh di harga yang dilihat
bot, jadi hasil nyata bisa sedikit berbeda. Bila berbalik murah uang asli dinyalakan di satu akun (bagian berikut),
laporan bagian 4 menambah **BERBALIK MURAH UANG ASLI**: jumlah order yang dikirim, berapa yang **terisi** dan
hasilnya, serta yang **tidak terisi** (penjual sudah hilang, $0 terpakai) dan seandainya terisi menang atau kalah.

## Berbalik murah UANG ASLI: uji kecil di satu akun (opsional, default mati)

Bayangan berbalik murah terlihat sangat untung, tetapi hampir seluruh untungnya dari harga murah yang **hilang** 1-8
detik kemudian. Satu-satunya cara tahu apakah harga itu benar-benar bisa dibeli: uji uang asli yang sangat kecil.

```
CHEAP_ENABLED=true            # default false
CHEAP_USD=1                   # modal per pembelian (1-5)
CHEAP_MAX_DAILY_LOSS_USD=5    # rem rugi harian berbalik murah (wajib >= CHEAP_USD)
CHEAP_ASSETS=                 # kosong = semua aset; mis. BTC,CC
CHEAP_NOTIFY=true             # Telegram saat membeli & hasilnya
```

- Aturan **sama persis** dengan bayangan (fungsi `decideCheap`): sisa 60 detik terakhir (sampai `SNIPE_MIN_SEC`),
  model yakin >= 60% (yang paling hati-hati antara mentah & terkalibrasi), ask sisi itu < 0.50, untung >= 10¢ per
  kontrak setelah fee. Beli di ask yang terlihat dengan modal `CHEAP_USD`.
- **Sekali per round**, dan hanya bila round itu **belum ada posisi/order** (pembuka, sniper, pembeli akhir, atau
  beli manual). Tidak pernah memegang dua sisi sekaligus.
- Order yang tidak langsung terisi **dibatalkan** pada evaluasi berikutnya dan **tidak dikejar**; bila tidak terisi
  sama sekali, tidak ada uang terpakai dan tidak dihitung menang/kalah.
- Rem: rugi berbalik murah hari ini + modal berbalik murah yang masih dipertaruhkan (round belum selesai) + pembelian
  baru tidak boleh melewati `CHEAP_MAX_DAILY_LOSS_USD`. Rem terpisah dari pembuka; rem darurat `MAX_DAILY_LOSS_USD`
  tetap berlaku. Hari baru mulai 07:00 WIB.
- Bayangan berbalik murah ($2) tetap dicatat di semua akun untuk perbandingan.
- Saat `DRY_RUN=true` semuanya hanya simulasi: log awal berbunyi `Berbalik murah aktif (SIMULASI, tidak ada uang
  asli)`. Peringatan `BERBALIK MURAH UANG ASLI AKTIF` hanya muncul bila `DRY_RUN=false`.
- Di log: `[BERBALIK MURAH] ... -> BELI UP ...`; Telegram `🔻 BERBALIK MURAH`; di laporan `hasil`, `pnl`, `grok`/`banding`
  dan ringkasan semua akun tercatat sebagai strategi **berbalik murah** (🔻, kolom "Murah").

Cara menyalakan di satu akun (mis. Akun4), lalu restart akun itu saja saat "Posisi terbuka sekarang 0":

```
cd /root/Airdrop/unhedged-bot
printf '\nCHEAP_ENABLED=true\nCHEAP_USD=1\nCHEAP_MAX_DAILY_LOSS_USD=5\n' >> .env.akun4
pm2 restart unhedged-bot-akun4
grep "BERBALIK MURAH UANG ASLI AKTIF" logs-akun4/bot.log | tail -1
```

Mematikan: ubah `CHEAP_ENABLED=true` menjadi `false` di file `.env` akun itu (`nano .env.akun4`), lalu restart.
Hasilnya: `node src/index.js bayangan 7` (bagian 4, "BERBALIK MURAH UANG ASLI").

## Kunci Profit: strategi dua kaki di round 5 menit (selalu simulasi)

Di tiap market, 1 kontrak UP + 1 kontrak DOWN selalu dibayar tepat $1. Jadi bila keduanya terbeli dengan total di bawah
$1 (termasuk fee), untungnya sudah pasti, ke mana pun harga bergerak. Strategi ini tidak membeli keduanya sekaligus:

1. **Kaki 1:** beli satu sisi saat penjualnya **telat** mengubah harga. Syaratnya: harga wajar sudah bergerak dalam 8 detik
   terakhir, harga jualnya belum, dan untung harapannya ≥ 6¢ per kontrak setelah fee.
2. **Kaki 2 (kunci):** saat sisi lawan dijual dengan harga wajar, beli jumlah yang sama. Untung terkunci ≥ 3¢ per set.

Contoh: DOWN 4 @ 0.30, lalu UP 4 @ 0.53. Modal $3.41 termasuk fee, pasti dibayar $4 → terkunci +$0.59.

**Incaran untung:** bot mengincar untung terkunci ≥ `LOCK_TARGET_USD` ($0.50) per round dengan maksimal `LOCK_MAX_QTY` (4)
kontrak. Di 60 detik terakhir, kuncian yang lebih kecil tetap diterima daripada posisinya dibiarkan terbuka. Di harga asli
10 hari, ±65% kuncian jatuh di $0.50–$1, sebagian kecil di bawahnya, dan sisanya di atas $1.

Bila harga kunci yang layak tidak pernah muncul, posisi kaki 1 dibiarkan sampai round selesai dan **bisa kalah penuh**.
Jadi yang terkunci adalah round yang mendapat kaki 2, bukan semua round.

**Modal:** `LOCK_USD` ($2) hanya membatasi kaki 1, yaitu kerugian terburuk per round. Kaki 2 membeli jumlah kontrak yang sama
dan bisa lebih mahal. Dengan maksimal 4 kontrak, satu round memakai paling banyak ±$4 per aset, dan tiga aset bisa berjalan
bersamaan (tanpa batas kontrak, `LOCK_MAX_QTY=0`, bisa sampai ±$18 per aset).

Bagian "pintar"-nya:

- **Harga wajar** dihitung dari aturan resmi (rata-rata 60 detik) dengan bobot yang dipelajari dari round asli Binance.
- **Detektor siapa lebih cepat.** Tiap round bot mengukur siapa yang bergerak duluan: harga wajar atau harga pasar. Bila pasar
  yang duluan, harga "murah" adalah jebakan, sehingga bot diam.
- **Mengunci hanya bila ongkosnya sepadan.** Selisih bayar di atas harga wajar dibatasi sesuai besarnya ketidakpastian.
- Order simulasi dicek ulang 0,3 detik setelah "dikirim": hanya terisi bila penjualnya masih ada, sebanyak yang dijual.

**Selalu simulasi.** `src/lock.js` tidak punya jalur pengiriman order, juga saat `DRY_RUN=false`. Hasil dan riwayat
pembeliannya (50 round terakhir) tampil di kartu "Kunci Profit" pada dashboard. Saat bot juga simulasi, hasilnya ikut
dihitung di kartu paling atas (PnL, win rate, saldo simulasi), kurva PnL, dan Riwayat Market. Di akun uang asli tidak pernah
dicampur dengan PnL dan saldo asli.

```bash
node src/index.js kunci        # hasil 7 hari terakhir
node src/index.js kunci 1      # 24 jam terakhir
```

### Hasil uji (`node tools/uji-kunci.mjs`)

Harga dan hasil round **asli** (Binance per detik, 8.565 round BTC/ETH/SOL dalam 10 hari), tetapi order book **tiruan** karena
riwayat order book Unhedged tidak tersedia:

| Jenis pasar (tiruan) | Round dibeli | Terkunci | Round untung | Rata-rata | Rata-rata tanpa detektor |
|---|---|---|---|---|---|
| 3 dtk lebih lambat dari bot | 6.170 | 61% | 79% | +$0.42 | +$0.45 |
| 1 dtk lebih lambat | 971 | 29% | 64% | +$0.20 | +$0.28 |
| sama cepat | 98 | 45% | 70% | +$0.26 | +$0.20 |
| 1 dtk lebih cepat | 29 | 76% | 79% | +$0.28 | −$0.08 (3.976 round) |
| 3 dtk lebih cepat | 1 | – | – | – | −$0.09 (4.339 round) |

Mengincar $0.50 ada harganya: bila dikunci secepatnya (`LOCK_TARGET_USD=0`), 82% round terkunci dan 90% untung, tetapi
untung per kuncian biasanya di bawah $0.50. Rata-rata per round hampir sama. Kedua aturan dibandingkan langsung di uji coba.

**Ini bukan ramalan untung.** Uji ini hanya menunjukkan bahwa mengunci mengecilkan naik-turun hasil, dan bahwa detektor
menghindari pasar yang lebih cepat. Jenis pasar Unhedged yang sebenarnya baru terlihat dari simulasi langsung: bila alasan
"pasar lebih cepat dari bot" mendominasi, berarti tidak ada celah untuk strategi ini. Nilai setelah minimal 100 round dibeli.

Butuh Node 22 atau lebih baru dan `TWAP_STREAM=true` (default). CC tidak disertakan karena belum bisa diuji. Mematikan:
`LOCK_ENABLED=false` di `.env`, lalu restart.

## Uji Coba 24 Jam: semua strategi berdampingan (selalu simulasi)

```bash
node src/index.js uji
```

Di tiap round 5 menit BTC/ETH/SOL, semua strategi berjalan bersamaan dengan pembukuan sendiri-sendiri, melihat order book
dan detik yang sama. Jadi yang satu tidak menghalangi yang lain, dan hasilnya bisa dibandingkan dengan adil. Aktif otomatis
saat `DRY_RUN=true`, tampil di kartu "Uji Coba Strategi", dan **tidak** dihitung di PnL paling atas.

| Strategi | Cara | Jalur uang asli |
|---|---|---|
| Kunci Profit | beli saat penjual telat, kunci di ≥ $0.50 | belum ada |
| Kunci Cepat | sama, tetapi dikunci secepatnya | belum ada |
| Kunci Berulang | Kunci Profit sampai 3x per round | belum ada |
| Kunci Gabungan | harga wajar = gabungan bot & pasar | belum ada |
| Penjual Telat | kaki 1 saja, tanpa mengunci | belum ada |
| Nilai Murni | beli bila untung harapan ≥ 8¢ | belum ada |
| Ikut Unggulan | ikut pasar: unggulan 0.70–0.90 di 90 detik terakhir | belum ada |
| Pembuka / Pembeli Akhir | yakin sejak awal / di detik-detik akhir | `OPENER_ENABLED` / `LATE_ENABLED` |
| Berbalik Murah | 60 detik terakhir, sisi unggul masih < 0.50 | `CHEAP_ENABLED` |
| Sniper | hampir pasti menang, di detik-detik akhir | `SNIPE_ENABLED` |

Empat strategi terakhir memakai rumus peluang, kalibrasi, dan syarat harga yang sama dengan bot, tetapi modalnya disamakan
($2), berlaku untuk BTC/ETH/SOL, dan tanpa blokir hasil belajar per rentang harga.

**LULUS** hanya bila keempatnya terpenuhi: minimal 50 round dibeli; untungnya di luar batas kebetulan (2,5 simpangan, dan
posisi di round yang sama dihitung sebagai satu bukti); tetap untung bila tiap harga beli 1¢ lebih mahal; dan untung di kedua
paruh masa uji. Diuji di 10 hari harga asli dengan pasar tiruan yang lebih cepat dari bot, tidak ada strategi yang salah
dinyatakan lulus. Sebaliknya, satu hari sering **tidak cukup**: strategi yang jarang membeli (Pembuka, Pembeli Akhir, Sniper)
biasanya masih "DATA KURANG". Data terus ditambah setelah 24 jam, sampai 14 hari.

Round yang terpotong karena bot restart atau data terputus tidak dihitung. Masa uji diperpanjang sampai minimal 80% round
terekam. Hasil simulasi tetap bisa lebih bagus dari kenyataan, karena order asli bisa kalah cepat dari pembeli lain.

**Tanpa rem harian di simulasi.** Saat `DRY_RUN=true`, semua rem harian dimatikan supaya aktivitas strategi terlihat penuh.
Saat `DRY_RUN=false`, semua rem di `.env` otomatis berlaku lagi. Ingin simulasi dengan rem: `SIM_NO_DAILY_LIMIT=false`.

## Cek: riwayat hasil sejak awal (hanya membaca)

```bash
node src/index.js riwayat         # rincian harian sniper 14 hari terakhir
node src/index.js riwayat 30
```

Semua akun, sejak posisi pertama yang tercatat: total per strategi, hasil **per minggu** tiap strategi, lalu sniper
per minggu, kilat ⚡ vs biasa, per harga beli, per besar taruhan, per sisa detik saat terisi, per aset, dan per hari. Tiap baris memuat
win rate vs win rate **minimum agar impas** di harga itu, rata-rata menang vs rata-rata kalah. Gunanya melihat apa yang
berubah antara minggu yang untung dan minggu yang rugi (harga beli lebih mahal, taruhan lebih besar, dst).

Bagian terakhir, **KENAPA SNIPER (TIDAK) MENEMBAK**, menggolongkan setiap round yang dipantau tiap akun per hari:
menembak, sudah ada posisi, tidak dievaluasi (posisi bot lain / rem / bot mati), tidak pernah yakin, yakin tapi tanpa
penjual, penjual di atas harga maksimal, atau penjual ada tapi ditahan syarat lain (dengan alasan teratas). Dari sini
terlihat apakah tembakan berkurang karena penjualnya hilang atau karena bot sendiri yang menahan.

## Cek: PnL semua akun (hanya membaca)

```bash
node src/index.js pnl
```

Per akun: saldo, lalu untung/rugi **resmi Unhedged** (sama dengan Riwayat Pasar) untuk hari ini (mulai 07:00 WIB),
24 jam, 7 hari, dan bulan ini: jumlah market, persentase menang, modal, ROI, serta pemisahan bot vs di luar bot.
Baris terakhir menjumlah semua akun.

## Cek: status akun / pembatasan (hanya membaca)

```bash
node src/index.js cek-akun
```

Per akun: kolom status, verifikasi, dan izin yang diberikan API Unhedged (`GET /api/v1/users/me`) beserta angka saldo
(`GET /api/v1/balance`). Email, nama, username, id, alamat dompet, kode referral, negara, dan sejenisnya **tidak dicetak**
(hanya nama kolomnya), jadi hasilnya aman ditempel di chat. Bagian **BEDA ANTAR AKUN** menandai kolom yang nilainya
berbeda antar akun, misalnya bila satu akun dibatasi.

Perintah ini tidak menarik dana dan tidak mengubah apa pun. Bila muncul pesan "Withdrawals are unavailable for this
account", blokir itu diputuskan di sisi Unhedged. Script tidak bisa membukanya; alasan dan cara membukanya hanya
bisa dari support Unhedged.

## Cek: apakah PnL bot sama dengan website? (hanya membaca)

```bash
node src/index.js cocokkan        # 24 jam terakhir
node src/index.js cocokkan 12     # 12 jam terakhir
```

Per akun: total untung/rugi menurut **Riwayat Pasar Unhedged** vs menurut catatan bot, lalu daftar market yang
berbeda: jumlah saham/biaya berbeda (mis. ada beli manual di website), ada di Unhedged tapi tidak tercatat bot,
atau dicatat bot tapi tidak ada di Unhedged. Untuk market yang tidak tercatat bot ditulis apakah bot pernah mengirim
order ke sana; `DI LUAR BOT` = bot tidak pernah order di market itu (dibeli program/orang lain). Bila market yang
sama dibeli di luar bot di semua akun sekaligus, muncul `PERHATIAN`. Memakai `UNHEDGED_API_KEY` tiap akun
(scope `portfolio:read`).

## Hasil bot lain yang memakai akun yang sama, mis. bot buatan Grok (hanya membaca)

```bash
node src/index.js grok        # rincian 24 jam terakhir
node src/index.js grok 168    # perbandingan 7 hari terakhir
node src/index.js banding 168 # sama dengan grok 168
```

"Bot Grok" di laporan ini = **semua posisi akun yang tidak dibeli bot ini** (bukan sniper/pembuka/akhir), dihitung
dari **Riwayat Pasar resmi Unhedged**:

- Tabel per akun untuk hari ini (mulai 07:00 WIB), 24 jam, dan 7 hari: untung/rugi, jumlah market, % menang, dengan
  baris "bot ini" di bawahnya sebagai pembanding.
- **Perbandingan** semua akun di jendela `[jam]`: kolom Grok lalu tiap strategi bot ini (Pembuka, Sniper, Akhir; hanya
  yang punya posisi). Baris: total, modal, ROI (untung per $1 modal, cara paling adil bila besar taruhan berbeda),
  rata-rata menang & kalah, lalu per hari (mulai 07:00 WIB), per aset, per durasi (5 mnt/15 mnt/1 jam), dan per harga
  beli. Bila sniper sedang mati (`SNIPE_ENABLED=false`), angka sniper berasal dari sebelum dimatikan; yang bersaing
  dengan Grok sekarang adalah kolom Pembuka.
- Kekalahan terbesar Grok (digabung bila market yang sama kalah di beberapa akun).
- Market yang dibeli **bersama** oleh bot ini dan bot lain: bagian bot lain = angka resmi dikurangi fill order bot ini.
  Mulai versi ini bot menyimpan fill-nya sendiri (`paper.own`) sehingga pemisahan ini persis. Catatan lama yang hanya
  berisi angka gabungan ditulis terpisah di bagian `Catatan`.

- Posisi di market yang dikirimi order oleh bot ini tetapi strateginya tidak tercatat (mis. bot di-restart sebelum
  market selesai, posisi tercatat 'manual') dihitung **bot ini** bila cocok dengan order bot (arah sama, saham tidak
  lebih dari yang diorder). Sama dengan pembagian "bot / di luar bot" di perintah `pnl`.

Bila bot lain membeli lebih dulu di satu market, bot ini menganggap market itu sudah punya posisi dan **tidak
membeli di sana** (pengaman agar tidak bertabrakan). Dashboard gabungan menampilkan selisih "luar bot" hari ini di
kartu tiap akun (Resmi Unhedged hari ini dikurangi bot ini). `node src/index.js luar` = laporan yang sama dengan
judul "bot lain".

## XP musim & hadiah level (hanya membaca)

```bash
node src/index.js xp
```

Unhedged memberi **10 XP untuk setiap $1 fee** yang dibayar (beli & jual yang tereksekusi di order book). XP musim
mulai dari 0 setiap bulan (UTC). Perintah ini menghitung fee asli tiap akun dari `GET /api/v1/trades` sejak awal
bulan, lalu menampilkan XP, level, hadiah yang sudah didapat, kekurangan ke level berikutnya, laju XP per hari,
perkiraan tanggal tercapai, dan perkiraan level di akhir bulan. Angka website bisa sedikit berbeda (kredit fee,
market yang dibatalkan).

Setiap level mengembalikan tepat **50% fee** (Level 1: fee $20 → $10; Level 2: fee $60 → total $30; dst). Jadi
bertransaksi hanya demi XP tetap rugi; XP hanyalah bonus dari transaksi yang memang untung. Bot tidak diubah untuk
mengejar XP.

## Cek: adakah arbitrase UP + DOWN di bawah 96¢? (hanya membaca)

Beli 1 UP + 1 DOWN di market yang sama: salah satunya pasti menang dan dibayar $1. Bila total harga
keduanya di bawah $1 (setelah fee), untungnya pasti, ke mana pun harga bergerak. Contoh: UP 0.90 + DOWN 0.04
= 0.94 → untung ~$0.05 per set setelah fee.

`node src/index.js arbitrase [menit] [batas]` mengikuti order book **semua** market Up/Down (BTC/ETH/SOL/CC,
5 mnt/15 mnt/1 jam) lewat WebSocket gateway, sepanjang round (bukan hanya detik akhir), dan mencatat setiap saat
harga beli termurah UP + DOWN < batas (default `ARB_MAX_SUM=0.96`). Tidak membeli apa pun, tidak butuh API key,
dan tidak memakai jatah request bot (pencarian market hanya 1 request/detik, sekali per menit).

```bash
cd /root/Airdrop/unhedged-bot
pm2 start src/index.js --name unhedged-arbitrase --no-autorestart -- arbitrase 720   # pantau 12 jam
pm2 logs unhedged-arbitrase --lines 50 --nostream | grep -E "PELUANG|arbitrase\]"     # peluang yang ditemukan
node src/index.js arbitrase-laporan                                                  # ringkasan kapan saja
pm2 delete unhedged-arbitrase                                                        # berhenti lebih awal
```

Laporan berisi: ada/tidak ada peluang, untuk tiap peluang total harga, jumlah set yang tersedia, untung setelah
fee, berapa detik bertahan, dan apakah masih ada setelah snapshot ulang (✔, bukan data basi). Juga sebaran total
harga termurah UP + DOWN per market (di bawah batas / sampai 0.99 / tepat 1.00 / di atas 1.00) untuk melihat
seberapa dekat pasar dengan arbitrase. Untungnya batas atas: pembeli lain bisa lebih cepat.

Data lama: bot sudah lama mencatat `PELUANG ARBITRASE` (total + fee < $1) untuk market yang sedang ia proses:
`grep -h '"kind":"arb"' logs*/decisions.jsonl | wc -l`.

## Radar pasar: di mana masih ada transaksi? (hanya membaca)

```bash
node src/index.js radar        # 24 jam terakhir
node src/index.js radar 72     # 72 jam terakhir
```

Memindai **semua** market Unhedged (semua kategori, order book maupun sistem pool) dan ronde CTM, lalu
menampilkan: aktivitas per kategori, seri market paling ramai, transaksi di seri crypto Up/Down yang diikuti
bot, pool CTM, dan kesimpulan. Tidak membeli apa pun dan hanya memakai 1 request/detik (sekitar 1 menit), jadi aman
dijalankan saat bot sedang berjalan.
Hasil dipakai untuk memutuskan arah: tetap di crypto Up/Down, pindah ke market lain yang ramai, atau menunggu.

## Pengaturan penting (`.env`)

| Variabel | Default | Arti |
|---|---|---|
| `DRY_RUN` | `true` | `true` = simulasi, `false` = order sungguhan |
| `ASSETS` | `BTC,ETH,SOL,CC` | Aset yang diperdagangkan |
| `MAX_ORDER_USD` | `5` | Maksimum USD per order |
| `MAX_OPEN_EXPOSURE_USD` | `20` | Total maksimum dana yang terbuka bersamaan |
| `MAX_DAILY_LOSS_USD` | `25` | Rem darurat rugi harian |
| `CHEAP_ENABLED` | `false` | Berbalik murah UANG ASLI (uji kecil, lihat bagian di atas) |
| `CHEAP_USD` / `CHEAP_MAX_DAILY_LOSS_USD` | `1` / `5` | Modal per pembelian & rem rugi harian berbalik murah |
| `LOCK_ENABLED` | ikut `DRY_RUN` | Kunci Profit, selalu simulasi (lihat bagian di atas) |
| `LOCK_USD` / `LOCK_MAX_DAILY_LOSS_USD` | `2` / `10` | Modal kaki 1 per round & rem rugi harian Kunci Profit |
| `LOCK_TARGET_USD` / `LOCK_MAX_QTY` | `0.5` / `4` | Untung terkunci yang diincar per round & kontrak paling banyak per sisi (0 = tanpa) |
| `TRIAL_ENABLED` / `TRIAL_HOURS` | ikut `DRY_RUN` / `24` | Uji coba semua strategi berdampingan, selalu simulasi (laporan `uji`) |
| `SIM_NO_DAILY_LIMIT` | `true` | Simulasi tanpa rem harian. Tidak berpengaruh di uang asli |
| `LOCK_MIN_EDGE` / `LOCK_MIN_PROFIT` | `0.06` / `0.03` | Untung harapan minimal kaki 1 & untung terkunci minimal per set |
| `KELLY_FRACTION` | `0.25` | Agresivitas ukuran posisi |
| `MIN_EDGE` | `0.05` | Margin minimal (5 sen per kontrak $1) |
| `MAX_PRICE` / `MIN_PRICE` | `0.92` / `0.05` | Batas harga beli |
| `TRADE_WHEN_SECONDS_LEFT` | `180` | Mulai trading saat sisa waktu ≤ ini |
| `STOP_SECONDS_LEFT` | `15` | Batalkan order saat sisa waktu ≤ ini |
| `SIGMA_MULTIPLIER` | `1.3` | >1 = model lebih hati-hati (antisipasi lonjakan) |
| `MOMENTUM_WEIGHT` | `0.2` | Bobot momentum (0 = abaikan) |
| `HYSTERESIS` | `0.05` | Keyakinan tambahan untuk berpindah sisi (anti bolak-balik) |
| `FEE_RATE` | kosong | Fee per kontrak (fraksi harga). Kosong = tarif taker dari data market |
| `STRATEGY` | `sniper` | `sniper` = tembak di akhir round, `model` = strategi lama |
| `SNIPE_MAX_SEC` / `SNIPE_MIN_SEC` | `45` / `4` | Jendela tembak (detik tersisa) |
| `SNIPE_MIN_PROB` | `0.97` | Peluang menang minimal |
| `SNIPE_MAX_PRICE` | `0.97` | Harga beli maksimum |
| `SNIPE_MIN_EV` | `0.015` | Untung minimal per kontrak setelah fee |
| `SNIPE_USD` | `3` | Modal minimum per tembakan |
| `SNIPE_MAX_USD` | `10` | Modal maksimum per tembakan saat sangat yakin |
| `SNIPE_KELLY_FRACTION` | `0.05` | Agresivitas kenaikan taruhan (fraksi saldo × Kelly) |
| `SNIPE_TRUST_TRADES` | `30` | Minimal trade sniper sebelum taruhan boleh naik |
| `SNIPE_LOCK_Z` | `5` | Hasil dianggap "terkunci" bila harga harus bergerak ≥ sekian standar deviasi agar berbalik |
| `SNIPE_LOCKED_USD` | `6` | Taruhan saat hasil terkunci (berlaku walau sniper belum terbukti; setengah jalan di LOCK_Z − 1) |
| `SNIPE_LOCK_CONFIRM_SEC` | `3` | Taruhan terkunci hanya bila jarak aman bertahan & tidak menyusut selama sekian detik (harga tidak berbalik). 0 = mati |
| `SNIPE_CHEAP_PRICE` / `SNIPE_CHEAP_MIN_PROB` | `0.93` / `0.995` | Pengaman harga murah: ask di bawah 0.93 (pasar kurang yakin) hanya ditembak bila bot yakin ≥ 99.5%. `SNIPE_CHEAP_PRICE=0` = mati |
| `SNIPE_BLOCK_SHRINK` | `true` | Pengaman: tunda tembakan bila harga sedang bergerak mendekati batas (jarak aman turun > 10% dalam 3 dtk & < 5σ) |
| `SNIPE_SHRINK_SEC` / `SNIPE_SHRINK_TOL` / `SNIPE_SHRINK_MAX_Z` | `3` / `0.9` / `5` | Lama pengamatan, batas penyusutan, dan jarak aman maksimum tempat pengaman berlaku |
| `SNIPE_ENABLED` | `true` | `false` = sniper mode pantau: menghitung & mencatat kapan akan menembak, tapi tidak membeli (pembuka tetap jalan) |
| `SNIPE_FRESH_GUARD` | `false` | Pengaman data segar: cek ulang dengan harga per detik terbaru tepat sebelum menembak (lihat "Pengaman sniper data segar") |
| `SNIPE_FRESH_MIN_Z` / `SNIPE_MOMENTUM_SEC` / `SNIPE_MOMENTUM_FRAC` | `5` / `10` / `0.3` | Ruang aman minimum (× gerak 1 dtk terakhir), lama & batas gerak harga ke arah batas |
| `LATENCY_INTERVAL_MS` | `15000` | Seberapa sering ping VPS → Unhedged diukur (tampil di bar paling atas dashboard) |
| `SNIPE_MAX_LOSSES_PER_DAY` | `2` | Rem: berhenti sampai besok setelah kalah sebanyak ini |
| `DAILY_PROFIT_TARGET_USD` | `0` | Berhenti menembak setelah untung hari ini (hari UTC, berganti 07:00 WIB) mencapai angka ini (0 = tanpa target) |
| `BOOK_SOURCE` | `rest` | `rest` = cara lama, `gateway` = mode kilat: order book langsung lewat WebSocket, tembak seketika |
| `LIVEBOOK_LEAD_SEC` | `120` | Mode kilat: mulai memantau order book sekian detik sebelum market tutup |
| `LIVEBOOK_REST_MS` | `15000` | Mode kilat: seberapa sering data REST (harga acuan, status market) tetap dicek |
| `SNIPE_CAP_TO_DEPTH` | `true` | Mode kilat: beli paling banyak sejumlah kontrak yang benar-benar dijual |
| `FEE_MODEL` | `official` | `official` = rumus resmi Unhedged: harga × (1−harga) × koefisien. `flat`/`risk` = perkiraan lama |
| `ADAPTIVE` | `true` | Kalibrasi peluang otomatis + blokir zona yang terbukti rugi |
| `ADAPTIVE_MIN_TRADES` | `25` | Minimal trade per zona sebelum zona boleh diblokir |
| `CALIBRATION_MIN_SAMPLES` | `40` | Minimal market per titik waktu sebelum kalibrasi aktif |
| `PROBE_TRADES` | `true` | Di zona yang diblokir tetap kirim order 1 kontrak untuk belajar |
| `MARKET_DURATIONS` | `300,900,3600` | Durasi market yang diikuti (detik): 5 menit, 15 menit, 1 jam |
| `MARKET_REGEX` | kosong | Regex manual untuk memilih market bila deteksi otomatis gagal |
| `DASHBOARD_PORT` | `3005` | Port dashboard web |
| `ARB_MAX_SUM` | `0.96` | Batas total harga UP + DOWN untuk pemindai arbitrase (`node src/index.js arbitrase`) |
| `COMBINED_DASHBOARD_PORT` | `3009` | Port dashboard gabungan semua akun (proses `unhedged-summary`), `0` = mati |
| `DASHBOARD_HOST` | `0.0.0.0` | `0.0.0.0` = bisa diakses lewat IP VPS, `127.0.0.1` = hanya lokal/SSH tunnel |
| `DASHBOARD_PUBLIC_VIEW` | `true` | Halaman utama bisa dilihat tanpa login (Smart TV), hanya melihat |
| `DASHBOARD_USER` / `DASHBOARD_PASSWORD` | `admin` / kosong | Login halaman kontrol `/admin`. Kosong = `/admin` mati |

## Bila tidak ada market yang terdeteksi

Format persis market 5 menit (judul, nama outcome, field harga acuan) tidak dijelaskan
rinci di dokumentasi, jadi pendeteksiannya dibuat fleksibel. Bila `npm run discover`
tidak menemukan market:

1. Jalankan `node src/index.js discover --raw` dan lihat bagian **DITOLAK** beserta alasannya.
2. Sesuaikan `MARKET_REGEX` (contoh: `MARKET_REGEX=up or down`) atau `FEED_CATEGORY`
   (contoh: `FEED_CATEGORY=Crypto`).
3. Bila nama field harga acuan berbeda, tambahkan namanya ke `STRIKE_FIELDS` di `src/markets.js`.

## Keterbatasan yang perlu diketahui

- **Rumus fee belum pasti.** Dokumentasi menyebut fee order book memakai "risk-shaped curve".
  Bot memakai perkiraan konservatif (tarif taker × harga). Setelah live, cek kolom `fee`
  di riwayat trade dan sesuaikan `FEE_RATE` bila perlu.
- **Simulasi tetap perkiraan.** Order dicek ulang ±1 detik setelah dikirim dengan order book yang baru dibaca. Di
  mode REST jumlah kontrak di tiap harga tidak diketahui (dianggap cukup); di mode kilat dibatasi jumlah yang dijual.
  Hasil simulasi sebelum pembaruan ini memakai cara lama (selalu dianggap terisi), jadi cenderung terlalu bagus.
- **Pasar bisa sangat efisien.** Contoh data asli: 97 detik sebelum tutup, UP sudah dihargai
  0.97. Bila pemain lain sudah secepat ini, edge bisa sangat tipis atau tidak ada.
- **Sumber harga CC = Bybit CCUSDT.** Penutupan per detik CC dibentuk dari trade Bybit
  terbaru (seperti Unhedged, sumber `bybit-trades`). Bybit memblokir beberapa negara/data center;
  jalankan `node src/index.js check` di VPS untuk memastikan semua sumber harga bisa diakses.
- Bot tidak menyentuh market yang sudah punya order manual milik Anda.

## Struktur kode

```
src/
  index.js     CLI: run / discover / status / radar / ...
  bot.js       Loop utama, eksekusi order, manajemen risiko, evaluasi
  livebook.js  Mode kilat: order book langsung dari WebSocket gateway (fallback otomatis ke REST)
  radar.js     Peta aktivitas semua market Unhedged + CTM (hanya membaca)
  model.js     Model probabilitas (TWAP 60 detik), volatilitas, drift, Kelly
  analytics.js Pembelajaran: kalibrasi peluang, zona rugi, ringkasan hasil
  shadow.js    Mode bayangan: koreksi yakin pembuka, sniper mode pantau, pembuka sampai detik akhir, balik arah & berbalik murah (laporan `bayangan`)
  lock.js      Kunci Profit: strategi dua kaki di round 5 menit, selalu simulasi (laporan `kunci`)
  trial.js     Uji coba semua strategi berdampingan & putusannya, selalu simulasi (laporan `uji`)
  strategy.js  Keputusan beli/lewati (fungsi murni)
  markets.js   Pencarian & parsing market dari feed
  prices.js    Sumber harga (Binance, Coinbase, Unhedged)
  api.js       Klien REST Unhedged (rate limit, retry aman)
  config.js    Pembacaan .env
  logger.js    Log ke konsol + logs/bot.log + logs/decisions.jsonl
  dashboard/   Server dashboard (server.js) + tampilan web (public/)
ecosystem.config.cjs  Konfigurasi PM2
test/          Tes unit (node --test)
```
