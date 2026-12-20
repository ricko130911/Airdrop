# Panduan: probbot di VPS, dikendalikan dari Termux

probbot berjalan di VPS (Ubuntu 24.04) dan kamu mengendalikannya dari HP lewat
Termux + SSH. Proses riset tetap jalan di VPS walaupun Termux ditutup atau sinyal
putus. Total waktu pemasangan sekitar 15 menit.

> Ganti `IP_VPS_KAMU` di semua perintah dengan IP VPS kamu (lihat panel Vultr).
> Semua blok perintah bisa disalin-tempel utuh.

## 0. Keamanan dulu

- Jangan pernah membagikan password root, termasuk lewat screenshot. Kalau sudah
  terlanjur terlihat orang lain, **ganti segera** (langkah 3).
- Setelah semuanya jalan, pasang kunci SSH dan matikan login password (langkah 6).
- probbot tidak pernah meminta private key wallet. Jangan simpan private key di VPS ini.

## 1. Siapkan Termux (di HP)

Pasang Termux dari F-Droid (disarankan) atau dari GitHub resmi `termux/termux-app`.
Buka Termux, lalu:

```bash
pkg update && pkg upgrade -y
pkg install -y openssh
```

## 2. Simpan alamat VPS (di Termux, bukan di VPS)

Jalankan blok ini di **Termux**, saat prompt masih `~ $`. Jangan di VPS (prompt
`root@...`). Kalau terlanjur dijalankan di VPS, tidak apa-apa dan tidak berbahaya.
Cukup ulangi di Termux.

```bash
mkdir -p ~/.ssh
cat >> ~/.ssh/config <<'EOF'
Host polybot
    HostName IP_VPS_KAMU
    User root
    ServerAliveInterval 15
    ServerAliveCountMax 4
EOF
chmod 600 ~/.ssh/config
```

Mulai sekarang cukup ketik `ssh polybot`, tanpa mengetik IP. Dua baris
`ServerAlive...` membuat koneksi yang mati terdeteksi dalam sekitar 1 menit, supaya
`botlive` (langkah 8) bisa langsung menyambung ulang.

## 3. Login pertama + ganti password

```bash
ssh polybot
```

- Kalau ditanya `Are you sure you want to continue connecting`, ketik `yes`.
- Masukkan password root dari panel Vultr. Untuk menempel: tekan lama layar Termux,
  lalu **Paste**. Saat password diketik, layar memang tidak menampilkan apa-apa.

Setelah masuk (prompt berubah menjadi `root@...`), **langsung ganti password**:

```bash
passwd
```

Simpan password baru di pengelola password.

## 4. Pasang probbot (di VPS)

Masih di sesi SSH yang sama:

```bash
command -v git >/dev/null || (apt-get update && apt-get install -y git)
git clone -b claude/hopeful-goldberg-eb0c0y https://github.com/ricko130911/Airdrop.git
bash Airdrop/scripts/setup_vps.sh
```

Skrip ini memasang Python dan cron, membuat swap 2 GB (RAM VPS hanya 1 GB), memasang
dependensi, menjalankan tes, lalu membuat perintah `probbot`. Kalau muncul
`✓ Semua tes lolos` dan kotak hijau `probbot siap dipakai!`, berarti berhasil.

Di VPS baru, Ubuntu biasanya sedang memasang update otomatis. Skrip akan menulis
`Ubuntu sedang memasang update otomatis` lalu menunggu sendiri (biasanya 2–15 menit).
Biarkan saja sampai selesai.

Lalu cek koneksi ke Polymarket (sekitar 30 detik, hanya membaca data publik):

```bash
probbot cek
```

Hasilnya harus berakhir dengan kotak hijau **✓ SIAP**. Baris riwayat harga yang
normal berbunyi kira-kira `8/8 pasar ada data; resolusi 60 menit (8 pasar)`. Tanda `!`
hanya peringatan, riset tetap bisa jalan. Kalau muncul kotak merah **✗ BELUM SIAP**,
jangan jalankan riset dulu. Kirim tangkapan layarnya ke Claude.

Sudah punya versi lama di VPS? Perbarui dengan:

```bash
cd ~/Airdrop && git pull && bash scripts/setup_vps.sh
```

## 5. Perintah `bot` di Termux

Keluar dari VPS dulu (`exit`). Lalu, di Termux:

```bash
cat > $PREFIX/bin/bot <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
exec ssh -t polybot COLORTERM=truecolor probbot "$@"
EOF
chmod +x $PREFIX/bin/bot
```

Sekarang semuanya bisa dijalankan langsung dari Termux:

| Ketik di Termux | Fungsi |
|---|---|
| `bot` | buka menu |
| `bot demo` | uji mesin dengan data sintetis |
| `bot cek` | cek API Polymarket sungguhan (lakukan sebelum riset pertama) |
| `bot jalan --pantau` | mulai riset (unduh data + backtest), lalu pantau |
| `bot pantau` | dashboard live |
| `bot status` | status singkat |
| `bot hasil` | daftar hasil backtest |
| `bot hasil recalib_24h` | detail satu hasil |
| `bot jadwal on` | riset otomatis tiap hari jam 03:00 WIB (langkah 8) |
| `bot stop` | hentikan proses |
| `bot update` | ambil versi terbaru dari GitHub |
| `bot kejar on` | nyalakan Dua-Sisi 24 jam + dashboard web (langkah 9) |
| `bot kejar web` | alamat dashboard web untuk browser HP |
| `bot kejar` | dashboard Dua-Sisi di Termux |

`COLORTERM=truecolor` membuat warna gradasi tampil penuh. Termux mendukung warna
24-bit, tapi SSH tidak meneruskan informasi itu ke VPS.

## 6. Kunci SSH + matikan login password (sangat disarankan)

Di Termux, buat kunci:

```bash
ssh-keygen -t ed25519 -C termux
```

Tekan Enter untuk lokasi default. Passphrase boleh dikosongkan supaya praktis.
Kalau diisi, lebih aman, tapi ditanya setiap kali login.

Kirim kunci publik ke VPS (diminta password root sekali lagi):

```bash
ssh-copy-id polybot
```

Kalau `ssh-copy-id` tidak ada:

```bash
cat ~/.ssh/id_ed25519.pub | ssh polybot 'mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys'
```

Tes dengan `ssh polybot`. Harus langsung masuk **tanpa** ditanya password. Kalau
sudah, jalankan di VPS:

```bash
bash ~/Airdrop/scripts/harden_ssh.sh
```

Skrip ini mematikan login password dan menyalakan firewall (hanya port SSH yang
dibuka). **Jangan tutup sesi itu dulu.** Buka sesi Termux baru (geser dari kiri
layar, lalu NEW SESSION) dan pastikan `ssh polybot` masih bisa masuk.

Kalau terkunci di luar: buka panel Vultr, pilih server, klik **View Console**,
login dengan password root, lalu jalankan:

```bash
rm /etc/ssh/sshd_config.d/00-probbot-hardening.conf && systemctl restart ssh
```

## 7. Biar makin keren (opsional)

- **Termux:Styling**: ganti tema warna dan font (tekan lama layar, lalu
  More → Style). Pasang dari sumber yang sama dengan Termux-mu (F-Droid dengan
  F-Droid). Tema gelap seperti Dracula atau Nord dengan font Fira Code atau Hack
  cocok untuk tampilan probbot.
- **Lebar layar**: tampilan dirancang untuk HP tegak, minimal sekitar 40 kolom.
  Kalau kotak terpotong, cubit layar untuk mengecilkan huruf.
- **Termux:Widget**: tombol probbot di layar utama HP.

  ```bash
  mkdir -p ~/.shortcuts
  cat > ~/.shortcuts/probbot <<'EOF'
  #!/data/data/com.termux/files/usr/bin/bash
  exec ssh -t polybot COLORTERM=truecolor probbot
  EOF
  chmod +x ~/.shortcuts/probbot
  ```

  Lalu tambahkan widget Termux:Widget di layar utama.
- **Ctrl+C di Termux**: tahan tombol **Volume Bawah**, lalu tekan C. Bisa juga
  memakai tombol CTRL di baris tombol ekstra.

## 8. Jalan 24 jam nonstop + layar live

Yang bekerja 24 jam adalah **VPS**, bukan HP. Riset tetap jalan walaupun Termux
ditutup, HP mati, atau sinyal hilang. Termux hanya layar untuk melihatnya.

**a. Riset otomatis tiap hari** (cukup sekali):

```bash
bot jadwal on
```

Setiap hari jam 03:00 WIB, VPS mengunduh pasar yang baru resolve, lalu menguji ulang
semua model. Pasar yang sudah pernah diunduh tidak diunduh lagi. Ganti jam dengan
`bot jadwal on --jam 05:30`, lihat jadwal dengan `bot jadwal`, matikan dengan
`bot jadwal off`. Log-nya ada di `~/Airdrop/logs/jadwal.log`.

**b. Layar live yang tidak pernah keluar.** Buat perintah `botlive` di Termux:

```bash
cat > $PREFIX/bin/botlive <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
# Layar live probbot: tidak pernah keluar, sambung ulang sendiri kalau koneksi putus.
termux-wake-lock 2>/dev/null
trap 'termux-wake-unlock 2>/dev/null' EXIT
while true; do
  ssh -t polybot COLORTERM=truecolor probbot pantau --terus
  code=$?
  if [ "$code" -eq 0 ] || [ "$code" -eq 130 ]; then break; fi
  echo "Koneksi putus (kode $code). Sambung ulang 10 detik lagi... (Ctrl+C = berhenti)"
  sleep 10
done
EOF
chmod +x $PREFIX/bin/botlive
```

Ketik `botlive`. Dashboard menampilkan riset yang sedang jalan, hasil terakhir, dan
jadwal riset berikutnya. Saat riset harian mulai, layar ikut berganti sendiri. Kalau
sinyal putus, `botlive` menyambung ulang otomatis. Ctrl+C = keluar.

**c. Supaya Android tidak mematikan Termux:**

- `botlive` sudah memasang *wake lock* (tulisannya muncul di notifikasi Termux).
- Pengaturan HP → Aplikasi → Termux → Baterai → pilih **Tidak dibatasi**
  (nama menunya beda-beda per merek HP).
- Supaya layar tetap menyala: tekan lama layar Termux → More → **Keep screen on**,
  lalu colokkan charger.

## 9. Dua-Sisi + dashboard web neon (uang virtual)

Dua-Sisi membeli UP dan DOWN dari pasar yang sama. Satu pasang selalu dibayar $1, jadi
pasangan yang dibeli di bawah $1 (termasuk fee) untungnya pasti. Dua akun virtual ($200
per akun) berjalan di pasar BTC 5 menit Polymarket:

- **AKUN 1 · TAKER** beli kedua sisi sekaligus, hanya kalau ask UP + ask DOWN + fee ≤ 99¢.
- **AKUN 2 · MAKER** pasang bid di kedua sisi, totalnya 97¢, dan menunggu transaksi nyata.

Datanya asli, tapi **order tidak pernah dikirim** dan tidak ada private key. Penjelasan
lengkap, termasuk risikonya, ada di README. Strategi lama (Kejar-Balik) masih bisa dipilih
di langkah 9g.

**a. Perbarui dan cek dulu (di VPS):**

```bash
probbot update
probbot kejar cek
```

Kalau `probbot update` gagal, jalankan `cd ~/Airdrop && git pull && bash scripts/setup_vps.sh`.
`cek` memanggil semua sumber data sungguhan selama ±1 menit, termasuk fee resmi pasar dan
port dashboard. Kirim tangkapan layar hasilnya ke Claude kalau ada **✗**.

**b. Nyalakan 24 jam:**

```bash
probbot kejar on
```

Mesin berjalan sebagai layanan systemd. Kalau crash atau VPS reboot, layanan hidup
lagi sendiri. Polybid dimatikan otomatis supaya RAM cukup. Untuk modal lain, misalnya
$500 per akun, jalankan `probbot kejar reset` lalu `probbot kejar on --modal 500`.

**c. Buka dashboard web di browser HP:**

```bash
probbot kejar web
```

Perintah ini mencetak satu baris alamat seperti `http://IP_VPS_KAMU:8080/?k=...`, sudah
dengan IP VPS dan kunci yang benar. Salin seluruh baris itu ke Chrome di HP. Setelah
terbuka, kunci disimpan di browser dan hilang dari alamat. Berikutnya cukup buka
`http://IP_VPS_KAMU:8080` (tambahkan ke layar utama supaya seperti aplikasi).

Kalau halaman tidak terbuka:

1. Pastikan mesin menyala: `probbot kejar status`.
2. Di panel Vultr: **Settings → Firewall**. Kalau VPS memakai firewall group, tambahkan
   aturan **TCP, port 8080, sumber Anywhere**. ufw di VPS sudah dibuka otomatis oleh
   `kejar on`.
3. Ketik `http://`, bukan `https://`.

Jaga alamat lengkapnya (yang ada `?k=`). Siapa pun yang memegangnya bisa **melihat**
dashboard, walaupun tidak bisa mengubah apa pun. Kalau terlanjur dibagikan, jalankan
`probbot kejar web --token-baru`.

**d. Layar live di Termux.** Buat perintah `botkejar`:

```bash
cat > $PREFIX/bin/botkejar <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
# Dashboard Dua-Sisi: sambung ulang sendiri kalau koneksi putus.
termux-wake-lock 2>/dev/null
trap 'termux-wake-unlock 2>/dev/null' EXIT
while true; do
  ssh -t polybot COLORTERM=truecolor probbot kejar
  code=$?
  if [ "$code" -eq 0 ] || [ "$code" -eq 130 ]; then break; fi
  echo "Koneksi putus (kode $code). Sambung ulang 10 detik lagi... (Ctrl+C = berhenti)"
  sleep 10
done
EOF
chmod +x $PREFIX/bin/botkejar
```

Ketik `botkejar`. Ctrl+C hanya menutup layar; mesinnya tetap jalan di VPS. Perintah lain
dari Termux: `bot kejar laporan`, `bot kejar log`, `bot kejar off`, atau menu **9** di `bot`.

**e. Cara membaca layar (Termux dan web sama):**

- **Harga & patokan:** harga BTC live, patokan ronde (**RESMI** dari Polymarket atau
  **ESTIMASI**), selisihnya, dan sisi yang unggul.
- **Sisa ronde:** hitung mundur 5 menit. Kuning = 60 detik terakhir, merah = 10 detik
  terakhir (tidak ada beli baru).
- **Kartu AKUN 1 · TAKER:** baris **Ask UP+DOWN+fee** adalah harga satu pasang sekarang,
  dibanding batas 99¢. **CARI PELUANG** = masih terlalu mahal; **KIRIM ORDER** = kedua
  order sedang menuju Polymarket; **PASANGAN AMAN** = UP dan DOWN sudah sama banyak.
- **Kartu AKUN 2 · MAKER:** bid UP dan DOWN yang terpasang, berapa saham yang antre di
  depannya, dan **BID TERPASANG** selama menunggu. **TIMPANG** = baru satu sisi yang
  terisi; bot mencari sisi lawannya di harga yang masih untung.
- **Saham UP / DOWN, Pasangan, Tanpa pasangan:** isi ronde ini. **Hasil terjamin** = hasil
  paling buruk ronde ini apa pun pemenangnya. Kalau semua berpasangan, angka ini sama
  dengan untung pastinya.
- **PnL pasangan · sisa:** untung dari pasangan, dan untung-rugi dari saham tanpa
  pasangan, dipisah supaya kelihatan dari mana hasilnya.
- **Order book:** ask dan bid UP/DOWN dari Polymarket, plus total ask UP + DOWN + fee dan
  total bid.
- **Riwayat ronde:** hasil resmi tiap ronde dan untung/rugi tiap akun.
- **Feed:** sumber harga yang hidup, kapan terakhir mengirim data, dan selisihnya.

Ask UP + DOWN di bawah 99¢ termasuk fee itu jarang, jadi wajar kalau AKUN 1 berjam-jam
tidak membeli. Lihat `probbot kejar laporan`: baris **Ask+fee** menunjukkan rata-rata dan
harga termurah yang pernah terlihat. AKUN 2 lebih sering terisi, tapi kalau hanya satu sisi
yang terisi, saham itu bisa kalah. Nilai strateginya dari hasil berminggu-minggu, bukan
dari beberapa ronde.

**f. (Opsional) Cek key Chainlink Data Streams:**

Mesin ini **tidak butuh** key ini. Harga Chainlink sudah dibaca dari stream milik
Polymarket, tanpa key. Cek ini hanya untuk memastikan key Data Streams kamu aktif, dan
membandingkan harganya dengan stream Polymarket di detik yang sama.

```bash
probbot kejar chainlink
```

Tempel API key, lalu user secret, saat diminta. Ketikannya memang tidak terlihat. Key
tidak disimpan ke file dan tidak ditampilkan; yang muncul hanya 4 karakter terakhirnya.
Dari Termux juga bisa: `bot kejar chainlink`.

- **✓ KEY AKTIF (mainnet):** key bisa dipakai. Baris "Banding stream Polymarket"
  menunjukkan apakah harganya **SAMA PERSIS** dengan stream Polymarket.
- **✓ KEY AKTIF, tapi TESTNET:** key uji; harganya data uji, bukan harga pasar.
- **✗ KEY BELUM BISA DIPAKAI:** baca alasannya. HTTP 401 = key atau secret salah, atau
  sudah dicabut. HTTP 403 = langganan tidak mencakup feed itu.

Jangan tulis key di file repo (repo ini publik), di chat, atau di grup. Kalau key pernah
tersebar, cabut di portal Chainlink lalu buat yang baru.

**g. Ganti strategi (Dua-Sisi ↔ Kejar-Balik):**

```bash
probbot kejar on --strategi kejar-balik   # ke Kejar-Balik (akun A1 DASAR, A2 PROYEKSI)
probbot kejar on --strategi dua-sisi      # kembali ke Dua-Sisi (akun D1, D2)
```

Atau dari menu: `bot` → **9** → **9**. Tidak perlu reset. Statistik tiap strategi
disimpan terpisah dan lanjut lagi saat diganti balik. Penjelasan Kejar-Balik ada di
README.

## 10. Polybid 99¢: simulasi live lama (uang virtual)

Polybid mensimulasikan bid 99¢ di pasar BTC 5 menit Polymarket dengan uang virtual.
Datanya asli (pasar, order book, transaksi, dan hasil resmi), tapi **order tidak pernah
dikirim**. Order dianggap terisi hanya kalau transaksi nyata di Polymarket mencapai harga
dan antrean kita. Penjelasan lengkapnya ada di README.

**a. Perbarui dan cek dulu (di VPS):**

```bash
probbot update
probbot polybid cek
```

Kalau `probbot update` gagal, jalankan `cd ~/Airdrop && git pull && bash scripts/setup_vps.sh`.
`cek` memanggil semua sumber data sungguhan selama ±40 detik. Kirim tangkapan layar
hasilnya ke Claude sebelum menyalakan.

**b. Nyalakan 24 jam:**

```bash
probbot polybid on
```

Polybid berjalan sebagai layanan systemd. Kalau crash atau VPS reboot, Polybid hidup lagi
sendiri. Modal virtual awalnya $500, dengan order 500 share. Pengaturan lain hanya bisa
dipilih sebelum menyala pertama kali, misalnya
`probbot polybid on --modal 1000`. Kalau sudah pernah menyala, jalankan
`probbot polybid reset` dulu.

**c. Layar live di Termux.** Buat perintah `botpoly`:

```bash
cat > $PREFIX/bin/botpoly <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
# Dashboard Polybid: sambung ulang sendiri kalau koneksi putus.
termux-wake-lock 2>/dev/null
trap 'termux-wake-unlock 2>/dev/null' EXIT
while true; do
  ssh -t polybot COLORTERM=truecolor probbot polybid
  code=$?
  if [ "$code" -eq 0 ] || [ "$code" -eq 130 ]; then break; fi
  echo "Koneksi putus (kode $code). Sambung ulang 10 detik lagi... (Ctrl+C = berhenti)"
  sleep 10
done
EOF
chmod +x $PREFIX/bin/botpoly
```

Ketik `botpoly`. Ctrl+C hanya menutup layar; mesinnya tetap jalan di VPS. Perintah lain
dari Termux: `bot polybid log`, `bot polybid off`, atau menu **10** di `bot`.

**d. Cara membaca layar:**

- **MARKET:** pasar yang sedang berjalan, sisa waktu, dan status order kita.
- **KEPUTUSAN:** TUNGGU, BID TERPASANG, MEMBATALKAN, BATAL AMAN, atau TERISI, beserta alasannya.
- **MODEL:** patokan (resmi = dari Polymarket), harga sekarang, margin, z, dan peluang balik.
- **ORDER BOOK:** bid dan ask UP/DOWN, tembok di 99¢, dan antrean di depan order kita.
- **STATISTIK:** saldo virtual, PnL, dan jumlah Menang / Balik / Tanpa Fill. "Impas butuh
  menang > 99%" artinya satu kali balik menghapus untung 99 kali menang.
- **FEED:** ● = sumber data hidup, ○ = mati atau tidak dipakai.

## Alur pemakaian

1. `bot`, lalu menu **1** (Demo) untuk memastikan mesin jalan. Ingat, ini data
   sintetis, bukan bukti strategi.
2. Menu **2** (`bot cek`) untuk memastikan API Polymarket menjawab dan datanya cocok.
3. Uji coba singkat dulu dengan 300 pasar (beberapa menit):

   ```bash
   bot jalan --max-markets 300 --pantau
   ```

   Hasil uji coba ini belum berarti apa-apa karena datanya terlalu sedikit. Tujuannya
   hanya memastikan unduhan data berjalan.

   Kalau lancar, jalankan riset penuh dari menu **3** (default 3000 pasar, sekitar
   15–30 menit). Prosesnya mengunduh pasar Polymarket yang sudah resolve beserta
   riwayat harganya, lalu menguji model `recalib` dan `binned` pada horizon 24 jam
   dan 72 jam. Semua berjalan di VPS, jadi Termux boleh ditutup.
4. Menu **4** (Pantau) bisa dibuka kapan saja. Ctrl+C hanya menutup pantauan,
   prosesnya tetap jalan.
5. Menu **5** (Lihat hasil) menampilkan verdict tiap model: **LULUS** atau
   **BELUM TERBUKTI**.
6. Menu **6** (Jadwal harian) untuk riset otomatis tiap hari, lalu `botlive`
   untuk layar 24 jam (langkah 8).

Kalau suatu model **LULUS**, langkah berikutnya adalah paper trading (mencatat
keputusan bot tanpa uang sungguhan) selama beberapa minggu. Fitur itu belum ada
di probbot.

Data, hasil, dan log ada di VPS: `~/Airdrop/data`, `~/Airdrop/results`,
`~/Airdrop/logs`.

**Mengambil laporan ke HP** (misalnya untuk dikirim ke Claude):

```bash
termux-setup-storage
scp polybot:Airdrop/results/recalib_24h/laporan.txt ~/storage/downloads/
```

`termux-setup-storage` cukup sekali (izinkan akses penyimpanan).

## Kalau ada masalah

| Gejala | Solusi |
|---|---|
| `Connection timed out` | Cek IP di `~/.ssh/config` dan pastikan VPS menyala di panel Vultr. |
| `Permission denied` | Password salah, atau login password sudah dimatikan sebelum kunci terpasang (lihat langkah 6). |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | VPS diinstal ulang. Jalankan `ssh-keygen -R IP_VPS_KAMU`, lalu login lagi. |
| `Could not get lock /var/lib/dpkg/...` | Ubuntu sedang update otomatis. Tunggu 5 menit, lalu ulangi. |
| Garis kotak atau simbol berantakan | Kecilkan huruf (cubit layar) atau ganti font lewat Termux:Styling. |
| Warna pucat | Pakai perintah `bot`, karena perintah itu mengirim `COLORTERM=truecolor`. |
| Riset gagal (merah di dashboard) | Kirim 30 baris terakhir log ke Claude (perintah di bawah). |
| `bot cek` berakhir **✗ BELUM SIAP** | Jangan jalankan riset. Kirim tangkapan layarnya ke Claude. |
| `botlive` terus menyambung ulang | Cek sinyal HP dan pastikan VPS menyala di panel Vultr. |
| Riset harian tidak jalan | Ketik `bot jadwal`, lalu lihat `~/Airdrop/logs/jadwal.log`. |
| Web dashboard tidak terbuka | Lihat langkah 9c: mesin menyala, firewall Vultr TCP 8080, pakai `http://`. |
| AKUN 1 · TAKER lama tidak membeli | Normal: ask UP + DOWN + fee jarang di bawah 99¢. Lihat baris **Ask+fee** di `bot kejar laporan`. |
| Web menampilkan "Butuh kunci akses" | Buka lagi alamat lengkap dari `bot kejar web`. |

Melihat log terakhir dari Termux:

```bash
ssh polybot 'cd ~/Airdrop/logs && tail -n 30 "$(ls -t run-*.log | head -n 1)"'
```

Kode unduh data mengikuti SDK resmi Polymarket (Desember 2026), dengan endpoint
lama sebagai cadangan. Riwayat harga diambil per jam dari Data API resmi. Kode itu
belum bisa dites langsung dari tempat Claude bekerja, karena itu ada `bot cek`. Setiap `bot jalan` juga menjalankan cek ini dulu
dan berhenti sebelum mengunduh kalau ada yang tidak cocok. Kalau ada error, kirim
lognya ke Claude untuk diperbaiki, lalu jalankan `bot update`.

## Catatan

- probbot hanya membaca data publik dan menyimulasikan trade. Tidak ada fitur kirim
  order.
- Polymarket diblokir Komdigi di Indonesia, dan ToS-nya melarang menyamarkan lokasi.
  Trading lewat VPS luar negeri termasuk menyamarkan lokasi. Pakai probbot untuk
  riset.
