# polymarket-tracker

Perekam leaderboard Polymarket dan pembedah strategi trader. Tool ini
merekam setiap trade trader yang Anda ikuti (misalnya Bonereaper) secara
terus-menerus ke database SQLite. Dari data itu, tool menyusun "sidik jari"
strategi mereka: pasar apa, kapan masuk, di harga berapa, sisi mana, dan
dari mana sebenarnya profitnya.

Tidak butuh API key. Semua data berasal dari API publik Polymarket
(Data API v2 dan Gamma API), plus harga BTC per detik dari Binance.
Tracker hanya memakai library standar Python (3.10+). Bot `pmbot`
(lihat bagian bawah) butuh `numpy` (`pip install numpy`).

## Mulai cepat

```bash
cd polymarket-tracker

python -m pmtracker leaderboard --period MONTH --category CRYPTO --limit 20
python -m pmtracker find bonereaper              # cari wallet dari nama
python -m pmtracker follow Bonereaper            # ikuti (nama atau wallet 0x...)
python -m pmtracker sync --backfill-hours 24     # ambil 24 jam terakhir + snapshot
python -m pmtracker analyze Bonereaper           # sidik jari strategi
python -m pmtracker record Bonereaper            # rekam jejak PnL & rank dari waktu ke waktu
python -m pmtracker export Bonereaper --out bonereaper.csv

# Rekam terus-menerus: trade setiap 30 detik, leaderboard setiap 15 menit
python -m pmtracker run
python -m pmtracker run --follow-top 10 --category CRYPTO --boards DAY,WEEK
```

Database default ada di `data/pmtracker.db` (bisa diganti dengan `--db`).
Kalau tracker sempat mati, saat jalan lagi ia otomatis mengisi celah data
sejak trade terakhir yang tersimpan.

## Yang direkam

| Tabel | Isi |
|---|---|
| `activity` | Setiap TRADE, REDEEM, MERGE, SPLIT, REWARD dan REBATE trader yang diikuti |
| `leaderboard` | Snapshot leaderboard (DAY/WEEK/MONTH/ALL) setiap 15 menit |
| `trader_stats` | PnL, volume dan rank tiap trader per periode, setiap snapshot |
| `portfolio` | Nilai portfolio dan jumlah posisi terbuka |
| `markets` | Cache pemenang tiap pasar |
| `prices` | Cache harga spot 1 detik dari Binance |

## Agar benar-benar merekam terus

Tracker harus berjalan di mesin yang selalu menyala. Sesi cloud Claude
bersifat sementara.

- **VPS Linux (disarankan).** Contoh unit systemd di `/etc/systemd/system/pmtracker.service`:
  ```ini
  [Unit]
  Description=Polymarket tracker
  After=network-online.target

  [Service]
  WorkingDirectory=/home/USER/Airdrop/polymarket-tracker
  ExecStart=/usr/bin/python3 -m pmtracker run --follow-top 10 --category CRYPTO
  Restart=always
  RestartSec=10

  [Install]
  WantedBy=multi-user.target
  ```
  Aktifkan dengan `sudo systemctl enable --now pmtracker`, lihat log dengan
  `journalctl -u pmtracker -f`.
- **Cepat tanpa systemd:** `nohup python3 -m pmtracker run > tracker.log 2>&1 &`, atau di dalam `tmux`.
- **HP Android:** install Termux, `pkg install python git`, clone repo, lalu jalankan `python -m pmtracker run`.

Volume data: Bonereaper menghasilkan ±15.000 baris per hari (±5 MB/hari di SQLite).

## Membaca hasil `analyze`

- **Fee.** Kolom `usdc_size` dari Polymarket sudah termasuk fee taker. Di pasar
  crypto Up/Down fee-nya ≈ 5% × harga × (1 − harga) per share, yaitu 1,25¢ di
  harga 50¢ dan hampir 0 di harga 98¢. Fill tanpa fee berarti fill maker.
- **Harga pasangan.** Harga rata-rata Up + harga rata-rata Down. Di bawah $1
  berarti bagian yang ter-hedge memang terkunci untung.
- **Tabel per rentang harga.** *Menang* = persentase share yang benar-benar
  menang. *Edge* = Menang − harga yang dibayar. Ini menunjukkan di harga mana
  trader itu benar-benar punya keunggulan, tanpa asumsi model apa pun.
- **Unggul / Gerak.** Apakah mereka membeli sisi yang sedang unggul menurut harga
  spot Binance satu detik sebelumnya, dan seberapa jauh harga spot sudah bergerak
  dari harga pembuka. Polymarket memakai data Chainlink, jadi angka ini perkiraan.

## Temuan awal: Bonereaper (24 jam, 30 Nov–1 Des 2026)

| | |
|---|---|
| Pasar | 99,5% BTC Up/Down 5 menit, hanya BUY, tidak pernah jual |
| Volume | $666 ribu/hari, 14.362 trade, order ±60 share |
| Fee | $5.620/hari; 83% fill sebagai taker |
| Harga pasangan | median $1,126, jadi **bukan** arbitrase (hanya 78/327 pasar di bawah $1) |
| Sisi dominan | 87% USDC dibeli di sisi yang sedang unggul menurut spot; sisi yang dibeli lebih banyak menang 77% |
| 58% modal | dipakai membeli di harga ≥95¢ (rata-rata 98,3¢, menang 99,2%): +$3.115 |
| 30–70¢ | edge +2,6–2,9¢ per share: +$4.779 |
| <30¢ (sisi murah) | edge −1,3¢: −$2.615 |
| Hasil | +$5.048 setelah fee (ROI 0,76%), plus taker rebate $2.269 |
| Leaderboard | Bulan ini +$165.871, **sepanjang masa −$146.485** dari volume $288 juta |

Artinya: strategi mereka adalah membeli sisi yang sedang menang (momentum vs
harga pembuka), terutama di harga 95–99¢, dengan volume sangat besar.
Keuntungannya hanya sekitar 1¢ per share, sehingga sangat bergantung pada
kecepatan, fee, dan rebate. Data API muncul 5–26 detik setelah trade, jadi
menyalin trade mereka langsung (copy-trade) hampir pasti terlambat. Pendekatan
yang lebih realistis adalah meniru aturannya: pantau harga spot sendiri, lalu
masuk saat kondisinya sama. Itu pun perlu diuji dulu dengan data yang direkam.

Ini satu hari data, bukan kesimpulan final. Biarkan tracker merekam beberapa
minggu sebelum mengambil keputusan.

## Tes

```bash
python -m pytest -q
```

## Bot `pmbot`: Up/Down terkalibrasi (paper trading)

Bot ini meniru inti strategi Bonereaper yang terbukti menguntungkan, tapi dengan
aturan yang terukur: **beli sisi yang sedang unggul di menit-menit terakhir pasar
BTC 5 menit, hanya jika peluang menang (versi konservatif) lebih tinggi dari harga
+ fee + margin aman.**

### Cara kerja

1. **Data spot.** Harga BTC per detik dari Binance. Harga pembuka pasar diambil dari
   detik pertama pasar, volatilitas σ dari 300 detik terakhir.
2. **Model peluang.** P(sisi unggul menang) = sigmoid(a + b·z), dengan
   z = gerak / √(σ²·sisa_detik + basis²). *Basis* adalah noise tetap beberapa bp,
   karena Polymarket menyelesaikan pasar dengan harga Chainlink, bukan Binance.
   Besarnya dipilih otomatis lewat uji silang (hasil data 5 hari: 2 bp).
3. **Batas bawah konservatif `p_low`.** Nilai terkecil dari (a) kuantil 10% prediksi
   200 model bootstrap (resampling per pasar) dan (b) batas bawah Wilson 95% dari win
   rate nyata di rentang prediksi yang sama, dengan setiap pasar dihitung satu kali.
   Rentang yang datanya kurang dari 30 pasar tidak pernah dipakai.
4. **Eksekusi.** Baca orderbook CLOB live, ambil level ask selama
   `p_low − harga − fee ≥ edge minimum` (default 0,4¢/share), dan hanya di harga
   **≥80¢**, saat pasar juga sudah yakin. Membeli saat pasar jauh lebih murah dari
   model terbukti rugi (lihat hasil di bawah). Hanya 50% ukuran yang tampil dianggap
   bisa didapat, karena ada latensi.
5. **Ukuran posisi.** ¼ Kelly dari `p_low`. Modal simulasi default **$100**; batas mengikuti modal:
   maks 5% per order ($5), 10% per pasar ($10), rugi harian 20% ($20), eksposur 30% ($30).
   Semua bisa diubah (`--bankroll`, `--max-order`, `--max-market`, `--daily-loss`, `--max-exposure`).
6. **Risiko.** Batas rugi harian, batas eksposur terbuka, jeda 1 jam setelah 3 kali kalah
   beruntun, cooldown 5 detik antar entry, serta lewati data spot yang basi (>3 detik).
7. **Penyelesaian.** Setelah pasar selesai, bot mengambil pemenang dari Gamma API, lalu
   mencatat PnL di SQLite. Saat di-restart, ekuitas dan posisi terbuka dipulihkan.

### Perintah

```bash
pip install numpy
python -m pmbot collect --days 5      # riwayat pasar + harga spot + semua trade (±10 menit)
python -m pmbot train                 # latih model -> data/model.json, tampilkan kalibrasi
python -m pmbot backtest --test-days 2   # latih di data lama, uji di 2 hari terbaru
python -m pmbot paper                 # jalankan live dengan uang simulasi
python -m pmbot report                # ringkasan hasil paper trading
```

Parameter penting (`backtest` dan `paper`): `--min-edge` (sen/share), `--max-left` dan
`--min-left` (detik), `--min-move` (bp), `--quantile`, `--kelly`, `--max-order`,
`--max-market`, `--bankroll`, `--daily-loss`, `--max-exposure`.

Latih ulang model secara berkala (misalnya setiap hari) dengan `collect` + `train`, karena
kondisi pasar berubah.

### Hasil uji (data 26 Nov – 1 Des 2026, 1.441 pasar BTC 5 menit)

**Model peluangnya akurat.** Model dilatih di 3 hari, lalu diuji di 2 hari yang tidak
pernah dilihatnya:

| Prediksi | 95–97% | 97–98% | 98–99% | 99–99,5% | 99,5–100% |
|---|---|---|---|---|---|
| Nyata | 97,2% | 98,5% | 98,8% | 99,1% | 99,7% |

**Tapi model akurat ≠ untung.** Tanpa filter harga, bot membeli saat pasar jauh lebih
murah dari perkiraan model (rata-rata 71¢ vs p_low 78%), dan ternyata hanya menang
70,8%: **−1,1%**. Ketika harga pasar tidak sejalan dengan model, biasanya pasar yang
benar, karena ada pelaku dengan data Chainlink atau feed yang lebih cepat
(*adverse selection*).

**Protokol tanpa curang:**
1. Hari terakhir disimpan dan tidak disentuh.
2. 20 kombinasi parameter diuji di hari ke-4, dengan model yang dilatih di hari 1–3.
   Hasilnya berkisar −13,9% sampai +5,9%: sangat berisik.
3. Pemenangnya (min harga 80¢, maks sisa 120 detik, edge 0,4¢) diuji **sekali** di hari ke-5.

| Uji akhir (hari ke-5) | |
|---|---|
| Trade | 184 order di 87 dari 289 pasar, menang 87,0% |
| PnL | **+$100 (ROI +1,8%)**, drawdown maks $124 |
| Interval 90% (bootstrap per pasar) | **−$294 sampai +$444**, peluang sebenarnya rugi ±32% |

**Kesimpulan:** belum terbukti punya edge. Untung rata-rata per pasar hanya $1,15,
sementara satu pasar yang kalah bisa −$100. Hasil sehari belum bisa dibedakan dari
kebetulan.

**Pengamatan live:** di detik-detik terakhir saat sinyal sangat kuat (p_low ≥ 98%),
orderbook sisi unggul sering **kosong**, karena tidak ada yang mau menjual. Peluang
"beli 97¢ yang peluangnya 98%" memang jarang tersedia.

### Melihat bot di website

**VPS Debian/Ubuntu, otomatis.** Sebagai root, cukup jalankan:

```bash
bash polymarket-tracker/scripts/install_vps.sh        # port 8787, atau port kosong berikutnya
```

Skrip ini memasang Python dan numpy, melatih model (±5 menit), lalu memasang layanan
systemd `pmbot` (bot + website, restart otomatis, ikut menyala saat VPS reboot) dan timer
`pmbot-retrain` yang melatih ulang model setiap hari. Di akhir, skrip mencetak link
dashboard lengkap dengan token. Port yang sudah dipakai program lain tidak akan diambil;
port tertentu bisa dipilih dengan `install_vps.sh 9123`. Jika firewall penyedia VPS aktif,
buka port itu di sana.
Untuk memperbarui kode: `git pull && systemctl restart pmbot`.

**Di server sendiri (manual).** `serve` menjalankan bot sekaligus website kecil:

```bash
python -m pmbot serve --host 0.0.0.0 --port 8787 --token GANTI_DENGAN_RAHASIA
# buka http://IP-SERVER:8787/?token=GANTI_DENGAN_RAHASIA dari HP atau laptop
```

Bagian atas halaman adalah panel **Pasar sekarang** yang diperbarui setiap detik: hitung
mundur, *price to beat*, harga BTC sekarang, harga saham Up/Down (beli/jual) dari orderbook,
peluang Up menurut model bot, dan hasil pasar sebelumnya.

Price to beat dan harga sekarang diambil **langsung dari Polymarket**, dari sumber yang sama
dengan halaman polymarket.com (`/api/crypto/crypto-price` dan `/api/crypto/price-history`,
TWAP 60 detik). Pasar ini ditentukan oleh feed **Chainlink BTC/USD TWAP 60 detik**: Up menang
jika nilai penutupan ≥ price to beat. Yang sudah diverifikasi:
- price to beat = nilai resmi (`eventMetadata.priceToBeat`) di 24 dari 24 pasar;
- penutupan ≥ price to beat = pemenang sebenarnya di 24 dari 24 pasar;
- 4 dari 4 hasil pasar yang tampil di halaman polymarket.com identik.

Server hanya meminta data ini ke Polymarket saat dashboard sedang dibuka, paling sering
setiap 3 detik. Di HP, `run_forever.sh` memperbarui harga Up/Down setiap 10 detik untuk
menghemat data.

Halaman itu juga menampilkan status bot (hidup/mati, pasar, keputusan terakhir), ekuitas,
PnL, win rate, interval 90%, kurva ekuitas, ringkasan harian, pasar terakhir dan order
terakhir. Ringkasan diperbarui setiap 10 detik. Tanpa `--token`, siapa pun yang
tahu alamatnya bisa melihat. Contoh systemd:

```ini
[Unit]
Description=pmbot paper trading + dashboard
After=network-online.target

[Service]
WorkingDirectory=/home/USER/Airdrop/polymarket-tracker
ExecStart=/usr/bin/python3 -m pmbot --db data/paper.db serve --host 0.0.0.0 --port 8787 --token GANTI
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Tanpa systemd, `scripts/ensure_bot.sh` menyalakan bot (`paper`) di latar belakang jika belum
berjalan. Di mesin baru ia otomatis mengumpulkan data dan melatih model dulu. Cocok
dipasang di cron setiap 5 menit.

**Di HP Android (Termux).** Bot dan website-nya bisa jalan langsung di HP:

```bash
# 1. Pasang Termux dari F-Droid atau GitHub (versi Play Store sudah usang), lalu:
pkg update && pkg upgrade -y
pkg install -y python python-numpy git gh

# 2. Ambil kode. Repo ini privat, jadi login GitHub dulu.
gh auth login
gh repo clone ricko130911/Airdrop -- -b ccr-53576143-jjnmt8
cd Airdrop/polymarket-tracker

# 3. Jalankan (pertama kali: unduh ±30 MB riwayat dan latih model, beberapa menit)
nohup scripts/run_forever.sh > /dev/null 2>&1 &

# 4. Buka http://localhost:8787 di browser HP
```

Agar tidak dimatikan Android:
- Biarkan notifikasi Termux tetap ada. `run_forever.sh` otomatis memanggil `termux-wake-lock`.
- Atur Termux ke **Unrestricted / Tanpa batasan** di Setelan → Aplikasi → Termux → Baterai.
- Agar bot otomatis jalan setelah HP restart, pasang aplikasi Termux:Boot dan buat file
  `~/.termux/boot/pmbot` berisi
  `cd ~/Airdrop/polymarket-tracker && nohup scripts/run_forever.sh > /dev/null 2>&1 &`
  lalu `chmod +x ~/.termux/boot/pmbot`.

Pakai Wi-Fi dan charger. Bot memakai sekitar 50 MB data per hari, dan wake lock menguras
baterai. Hentikan dengan `pkill -f run_forever.sh; pkill -f "pmbot --db data/paper.db"`.
Latih ulang model sesekali dengan `python -m pmbot collect --days 2 --no-trades && python -m pmbot train`,
lalu jalankan ulang bot. Kalau `python-numpy` tidak tersedia, pakai `pip install numpy`.

**Mulai ulang paper trading** (misalnya setelah mengganti modal): `bash polymarket-tracker/scripts/reset_paper.sh`.
Jurnal lama dipindah ke `data/archive/`, tidak dihapus.

**Dashboard di claude.ai.** `python -m pmbot --db data/paper.db export --out data/export`
menulis file JSON (status, ringkasan, kurva ekuitas, pasar, order, harian) untuk diunggah
ke dashboard. Sumber halamannya ada di `dashboard/claude_dashboard.html`. Jika mesin
di-reset, `python -m pmbot --db data/paper.db restore --dir data/export` mengisi ulang
jurnal yang kosong dari file ekspor terakhir.

### Sebelum memakai uang sungguhan

1. Jalankan `paper` (atau `serve`) minimal 2–4 minggu di mesin yang selalu menyala.
2. Setiap hari jalankan `collect --days 1` lalu `train` agar model mengikuti kondisi terbaru.
3. Anggap strategi layak hanya jika hasil paper positif **dan** interval kepercayaannya di
   atas nol.
4. Eksekusi sungguhan belum dibuat. Itu butuh `py-clob-client` dan private key wallet
   Polymarket Anda (jangan pernah dibagikan). `PaperExecutor` di `pmbot/live.py` adalah
   titik sambungnya.

Ini bukan nasihat keuangan.
