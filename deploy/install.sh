#!/usr/bin/env bash
# Installer BTC 5M Sniper (bot + dashboard web) untuk VPS Ubuntu 22.04/24.04.
#
# Jalankan sebagai root di VPS:
#   curl -fsSL https://raw.githubusercontent.com/ricko130911/Airdrop/ccr-17c7616f-3w83ve/deploy/install.sh | bash
#
# Jalankan ulang perintah yang sama untuk MEMPERBARUI bot (password & jurnal tetap).
# Opsi (variabel lingkungan): BRANCH, DOMAIN, ZONA (mis. +7), REPO_URL.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/ricko130911/Airdrop.git}"
BRANCH="${BRANCH:-ccr-17c7616f-3w83ve}"
ZONA="${ZONA:-+7}"
APP_DIR=/opt/airdrop
APP_USER=btcbot
SERVICE=btc5m-bot
ENV_FILE=/etc/btc5m-bot.env
PORT=8080

say() { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31m[GAGAL] %s\033[0m\n' "$*"; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Jalankan sebagai root (login root atau pakai sudo)."
export DEBIAN_FRONTEND=noninteractive

# Langkah 1-2 hanya di putaran pertama; setelah kode diambil, installer berlanjut dari salinan repo.
if [ "${BTC5M_DARI_REPO:-}" != 1 ]; then
say "[1/7] Memasang paket sistem (python, git, caddy, firewall)..."
apt-get update -y -q
apt-get install -y -q python3 python3-venv git curl ufw ca-certificates openssl
if ! command -v caddy >/dev/null 2>&1; then
  if ! apt-get install -y -q caddy; then
    apt-get install -y -q debian-keyring debian-archive-keyring apt-transport-https gnupg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
      | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
      > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -y -q && apt-get install -y -q caddy
  fi
fi

say "[2/7] Mengambil kode bot (branch $BRANCH)..."
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch --depth 1 origin "$BRANCH"
  git -C "$APP_DIR" reset --hard FETCH_HEAD
else
  git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi
mkdir -p "$APP_DIR/data"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data"
# Skrip dari raw.githubusercontent.com bisa tertinggal sampai 5 menit setelah update (cache CDN), padahal
# kode di atas sudah terbaru: lanjutkan dengan installer dari kode yang baru diambil.
if [ -f "$APP_DIR/deploy/install.sh" ]; then
  export BTC5M_DARI_REPO=1
  exec bash "$APP_DIR/deploy/install.sh"
fi
fi

say "[3/7] Menyiapkan Python virtualenv..."
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt" -r "$APP_DIR/requirements-auto.txt"

say "[4/7] Password dashboard..."
NEW_PASS=0
if [ -f "$ENV_FILE" ] && grep -q '^BOT_DASHBOARD_PASSWORD=' "$ENV_FILE"; then
  echo "Password lama dipakai (ada di $ENV_FILE)."
else
  NEW_PASS=1
  PASS="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-16)"
  umask 077
  printf 'BOT_DASHBOARD_PASSWORD=%s\n# TELEGRAM_BOT_TOKEN=\n# TELEGRAM_CHAT_ID=\n' "$PASS" > "$ENV_FILE"
  echo "Password baru dibuat."
fi
if ! grep -q 'BOT_AUTO_MODE' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVAUTO'

# --- Auto-tembak lewat API Binance (isi sendiri, JANGAN dibagikan ke siapa pun) ---
# BINANCE_API_KEY=
# BINANCE_API_SECRET=
# Mode: off | simulasi (tanpa order) | nyata (uang asli). ON/OFF tetap lewat tombol di dashboard.
BOT_AUTO_MODE=off
# Toleransi slippage dalam basis poin (100 = 1%)
BOT_SLIPPAGE_BPS=100
# Sumber dana: MPC (Binance Wallet) atau CEX (saldo exchange)
BINANCE_FUNDING_SOURCE=MPC
ENVAUTO
fi
if ! grep -q 'BOT_STRATEGY' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVEDGE'

# --- Strategi ---
# edge  = beli saat harga di app lebih murah dari peluang model (disarankan)
# snipe = tembak di 20 detik terakhir (di market ini hampir tidak pernah ada penjual)
BOT_STRATEGY=edge
# Edge scan dengan UANG ASLI? ya/tidak. "tidak" = simulasi (dibukukan terpisah).
# Uang asli butuh BOT_EDGE_NYATA=ya DAN BOT_AUTO_MODE=nyata.
BOT_EDGE_NYATA=tidak
ENVEDGE
fi
if ! grep -q 'BOT_ASSETS' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVASSET'

# --- Multi-aset (market 5 menit) ---
# Aset yang dipantau bersamaan; tiap aset punya tab sendiri di dashboard.
BOT_ASSETS=BTC,ETH,BNB
# Aset yang BOLEH memakai uang asli (lainnya simulasi). Tambah ETH/BNB setelah simulasinya terbukti.
BOT_EDGE_NYATA_ASET=BTC
# Maksimal taruhan uang asli per ronde, gabungan semua aset (BTC/ETH/BNB biasanya bergerak searah).
BOT_MAX_TARUHAN_PER_RONDE=1
ENVASSET
fi
if ! grep -q 'BOT_SLIPPAGE_MAKS_BPS' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVORDER'

# --- Order uang asli (FOK: terisi penuh atau batal) ---
# Toleransi harga mulai dari BOT_SLIPPAGE_BPS (1%), dinaikkan otomatis sampai harga batas layak
# Edge scan, paling besar nilai ini (500 = 5%). Bot tidak pernah membeli lebih mahal dari batas layak.
BOT_SLIPPAGE_MAKS_BPS=500
# Order yang FAILED dicoba ulang sekian kali di ronde yang sama bila peluang masih lolos (0 = tidak).
BOT_ORDER_ULANG=2
ENVORDER
fi
if ! grep -q 'BOT_DURASI' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVDUR'

# --- Durasi market: 5 menit, 15 menit, 1 jam ---
# Tiap aset x durasi dipantau sendiri; pilih durasi lewat tombol di bawah tab aset di dashboard.
# Hanya 5 menit saja: BOT_DURASI=5m
BOT_DURASI=5m,15m,1h
# Uang asli mengikuti BOT_EDGE_NYATA_ASET: nama aset (mis. BTC) = semua durasi aset itu; bisa juga
# per market, mis. BOT_EDGE_NYATA_ASET=BTC-5M,ETH-5M,BNB-5M (semua 15m & 1h jadi simulasi).
# Batas taruhan per ronde dihitung per WAKTU SELESAI: 5m/15m/1h yang berakhir bersamaan = satu.
ENVDUR
fi
if ! grep -q 'BOT_SAHAM' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVSAHAM'

# --- Saham & komoditas 15 menit ---
# semua = QQQ,SPY,NVDA,AMZN,META,TSM,MSFT,SNDK,GOOGL,AVGO,MU,SPCX,SKHYNIX + emas XAU.
# Tambah saham lain: BOT_SAHAM=semua,TSLA,AAPL   Matikan: BOT_SAHAM=tidak
# Harga live dari token saham Binance (mis. NVDABUSDT); bot memakai GERAK token sejak awal ronde.
BOT_SAHAM=semua
BOT_DURASI_SAHAM=15m
# Saham mulai di mode SIMULASI. Uang asli: tambahkan SAHAM (semua saham), KOMODITAS, atau nama saham
# ke BOT_EDGE_NYATA_ASET, mis. BOT_EDGE_NYATA_ASET=BTC,ETH,BNB,SAHAM. Walau diizinkan, bot baru memakai
# uang asli setelah terbukti gerak token searah dengan harga resmi (>= 8 ronde, >= 90%).
ENVSAHAM
fi
if ! grep -q 'BOT_EDGE_KECIL' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVKECIL'

# --- Tembakan kecil ---
# Saat arah hampir pasti (peluang model >= 90%) tapi harga di app hanya 1-3 poin lebih murah: beli
# sebesar taruhan minimal (atur di dashboard). Bila selisih lalu >= 3 poin, bot MENAMBAH taruhan
# 1/4 Kelly di sisi yang sama. Matikan: BOT_EDGE_KECIL=tidak
BOT_EDGE_KECIL=ya
BOT_MAX_KECIL_PER_WAKTU=4
ENVKECIL
fi
if ! grep -q 'BOT_MIGRASI_TARUHAN_MIN_2' "$ENV_FILE"; then
  # Sekali saja (permintaan pengguna, Des 2026): taruhan minimal $2 supaya bot lebih sering membeli.
  if [ -f "$APP_DIR/data/akun.json" ]; then
    (cd "$APP_DIR" && runuser -u "$APP_USER" -- "$APP_DIR/.venv/bin/python" - "$APP_DIR/data" <<'PYMIG') || true
import sys
from btc5m_bot.ledger import Ledger
led = Ledger(sys.argv[1])
if led.settings.taruhan_min > 2:
    led.update_settings(taruhan_min=2)
    print("Taruhan minimal diubah ke $2 (bisa diubah lagi di dashboard).")
PYMIG
  fi
  echo "BOT_MIGRASI_TARUHAN_MIN_2=selesai" >> "$ENV_FILE"
fi
if ! grep -q 'BOT_MIGRASI_UNTUNG_MIN_2' "$ENV_FILE"; then
  # Sekali saja (pilihan pengguna "Seimbang", Des 2026): untung minimal $2 per taruhan.
  if [ -f "$APP_DIR/data/akun.json" ]; then
    (cd "$APP_DIR" && runuser -u "$APP_USER" -- "$APP_DIR/.venv/bin/python" - "$APP_DIR/data" <<'PYMIG') || true
import sys
from btc5m_bot.ledger import Ledger
led = Ledger(sys.argv[1])
if led.settings.untung_min < 2:
    led.update_settings(untung_min=2)
    print("Untung minimal diubah ke $2 (bisa diubah lagi di dashboard).")
PYMIG
  fi
  echo "BOT_MIGRASI_UNTUNG_MIN_2=selesai" >> "$ENV_FILE"
fi
# Sekali saja: coba ulang order FAILED 2x (dulu 1x). Order gagal tidak memakai uang.
if ! grep -q 'BOT_MIGRASI_ORDER_ULANG_2' "$ENV_FILE"; then
  sed -i 's/^BOT_ORDER_ULANG=1$/BOT_ORDER_ULANG=2/' "$ENV_FILE"
  echo "BOT_MIGRASI_ORDER_ULANG_2=selesai" >> "$ENV_FILE"
fi
if ! grep -q 'BOT_MIN_BEBAS' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVMINBEBAS'

# --- Taruhan $2 bebas ---
# Taruhan sebesar taruhan minimal ($2) boleh di SEMUA market yang ada peluang: tidak memakai jatah
# batas per waktu selesai dan tidak terhalang posisi yang masih terbuka. Bila taruhan besar terhalang
# batas, bot tetap membeli $2. Berhenti bila rugi hari ini mencapai batas rugi harian.
# BOT_MAKS_MIN_TERBUKA = maks taruhan $2 terbuka bersamaan (0 = tanpa batas). Matikan: BOT_MIN_BEBAS=tidak
BOT_MIN_BEBAS=ya
BOT_MAKS_MIN_TERBUKA=0
ENVMINBEBAS
fi
if ! grep -q 'BOT_BALIK_ARAH' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVBALIK'

# --- Balik arah (lindung nilai) ---
# Bot memegang NAIK lalu harga berbalik: bila model kini yakin TURUN (peluang >= 80%, selisih >= 3 poin,
# uji stres >= BOT_BALIK_MIN_PASTI) DAN harga TURUN di app masih murah, bot membeli TURUN maks sebesar
# posisi yang terbuka. Sekali per market per ronde. Matikan: BOT_BALIK_ARAH=tidak
BOT_BALIK_ARAH=ya
BOT_BALIK_MIN_PASTI=0.90
ENVBALIK
fi
# Sekali saja: mode "uang asli hanya taruhan besar" (seperti 08-09 Des saat bot untung). Taruhan $2 bebas
# dan balik arah dimatikan; bisa dinyalakan lagi kapan saja dengan mengubah baris di bawah.
if ! grep -q 'BOT_HANYA_BESAR' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVBESAR'

# --- Uang asli hanya taruhan besar ---
# Data uang asli: taruhan besar (arah pasti) untung, taruhan $2 rugi. Market yang dibatasi rekor/rapor/
# masa uji dan tembakan kecil TIDAK memakai uang asli: peluangnya dicatat sebagai "taruhan uji" di
# simulasi, dan market itu kembali memakai uang asli setelah hasil ujinya terbukti. Matikan: tidak
BOT_HANYA_BESAR=ya
ENVBESAR
  sed -i 's/^BOT_MIN_BEBAS=.*/BOT_MIN_BEBAS=tidak/; s/^BOT_BALIK_ARAH=.*/BOT_BALIK_ARAH=tidak/' "$ENV_FILE"
  echo "Mode uang asli hanya taruhan besar aktif (BOT_HANYA_BESAR=ya, BOT_MIN_BEBAS=tidak, BOT_BALIK_ARAH=tidak)."
fi
# Mode pasti (dicoba 14-20 Des, kini mati bawaan): uang asli hanya taruhan tetap $20 saat arah hampir
# pasti. Enam hari tanpa satu pun pembelian, lihat migrasi BOT_MIGRASI_KEMBALI_BESAR di bawah.
if ! grep -q '^BOT_PASTI=' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVPASTI'

# --- Mode pasti ---
# Bot hanya membeli taruhan TETAP (BOT_PASTI_TARUHAN) saat arah hampir pasti: peluang uji stres >=
# BOT_PASTI_PELUANG dan harga <= uji stres - 0,5 poin (99¢ butuh uji stres >= 99,5%); selisih peluang -
# harga >= BOT_PASTI_SELISIH. Untung bila menang minimal BOT_PASTI_UNTUNG_MIN ($20 di 99¢ = ±$0,19).
# Tanpa taruhan $2, tembakan kecil, order bertahap, balik arah, batas rekor.
# Taruhan tidak pernah dikecilkan: saldo/sisa batas rugi harian/likuiditas kurang -> dilewati.
# Market uang asli tetap mengikuti BOT_EDGE_NYATA_ASET. Nyalakan: BOT_PASTI=ya
BOT_PASTI=tidak
BOT_PASTI_TARUHAN=20
BOT_PASTI_UNTUNG_MIN=0.18
BOT_PASTI_PELUANG=0.99
BOT_PASTI_SELISIH=0
ENVPASTI
fi
# Sekali saja (20 Des): 6 hari Mode pasti tanpa satu pun pembelian. Saat uji stres >= 99% pasar sudah
# menjual di 99¢, tetapi selisih 1 poin & untung min $0,20 melarang 99¢. Hanya mengubah nilai bawaan lama.
if ! grep -q 'BOT_MIGRASI_PASTI_99' "$ENV_FILE"; then
  sed -i -e 's/^BOT_PASTI_SELISIH=0\.01$/BOT_PASTI_SELISIH=0/' \
         -e 's/^BOT_PASTI_UNTUNG_MIN=0\.20\?$/BOT_PASTI_UNTUNG_MIN=0.18/' "$ENV_FILE"
  echo "BOT_MIGRASI_PASTI_99=selesai" >> "$ENV_FILE"
  echo "Mode pasti: harga 99¢ kini boleh (selisih 0, untung min \$0,18) bila uji stres >= 99,5%."
fi
# Sekali saja (20 Des, permintaan pemilik "lebih sering membeli seperti dulu sampai profit +$200"):
# kembali ke Edge scan biasa (taruhan besar 1/4 Kelly, peluang >= 80%, selisih >= 3 poin) seperti saat
# total untung +$210 (10 Des 17:45 WIB). Uang asli hanya BTC & ETH (5m, 15m, 1h): di data uang asli
# sampai saat itu keduanya +$221,65, semua market lain digabung -$11,40. Taruhan $2, tembakan kecil & market
# yang rekornya buruk tetap di simulasi (BOT_HANYA_BESAR); taruhan $2 bebas & balik arah tetap mati.
if ! grep -q 'BOT_MIGRASI_KEMBALI_BESAR' "$ENV_FILE"; then
  sed -i -e 's/^BOT_PASTI=.*/BOT_PASTI=tidak/' \
         -e 's/^BOT_EDGE_NYATA_ASET=.*/BOT_EDGE_NYATA_ASET=BTC,ETH/' \
         -e 's/^BOT_HANYA_BESAR=.*/BOT_HANYA_BESAR=ya/' \
         -e 's/^BOT_MIN_BEBAS=.*/BOT_MIN_BEBAS=tidak/' \
         -e 's/^BOT_BALIK_ARAH=.*/BOT_BALIK_ARAH=tidak/' "$ENV_FILE"
  echo "BOT_MIGRASI_KEMBALI_BESAR=selesai" >> "$ENV_FILE"
  echo "Kembali ke Edge scan taruhan besar (Mode pasti mati), uang asli: BTC & ETH semua durasi."
fi
if ! grep -q 'BOT_HASIL_RESMI' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVRESMI'

# --- Hasil resmi Binance ---
# Tiap menit bot mencocokkan taruhan uang asli yang sudah selesai dengan yang DIBAYAR Binance (riwayat
# posisi + detail market). Market yang diselesaikan "Seri" (bayaran dibagi, mis. 0,5 per lembar) atau
# hasil resmi yang berbeda dikoreksi di catatan & dikabarkan di Telegram. Matikan: BOT_HASIL_RESMI=tidak
BOT_HASIL_RESMI=ya
ENVRESMI
fi
if ! grep -q 'BOT_JAGA_TARGET' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVJAGA'

# --- Jaga data resmi macet ---
# Ronde kripto yang target resminya (Chainlink, dari API) beda > 0,05% dari harga Binance saat ronde mulai
# tidak ditembak: tanda data harga resmi macet, risiko market diselesaikan 50-50 (Seri). Matikan: tidak
BOT_JAGA_TARGET=ya
ENVJAGA
fi
if ! grep -q 'BOT_BELAJAR' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVBELAJAR'

# --- Bot belajar ---
# Tiap ronde yang dipindai dicatat (peluang model, harga app, hasil) lalu dipakai mengoreksi peluang model.
# Baru dipakai setelah tebakannya terbukti lebih baik, dan hanya bisa menahan/mengecilkan taruhan.
# Lihat: btc5m-belajar. Matikan: BOT_BELAJAR=tidak
BOT_BELAJAR=ya
ENVBELAJAR
fi
# Sekali saja (permintaan pemilik 25 Des malam): Mode Rutin dengan taruhan tetap maksimal $5 per pembelian di market
# 5m, 15m & 1h, dan Telegram untuk setiap pembelian. Menggantikan Mode Rutin $2. Uang asli atau simulasi tetap
# mengikuti BOT_EDGE_NYATA.
if ! grep -q '^BOT_RUTIN_SELISIH=' "$ENV_FILE"; then
  # Yang dihapus hanya baris BOT_RUTIN* dan komentar blok lama; pengaturan lain tidak tersentuh.
  sed -i -e '/^# --- Mode Rutin (market 5 menit kripto) ---$/,/^BOT_RUTIN_TELEGRAM=/{/^#/d}' \
         -e '/^BOT_RUTIN/d' \
         -e 's/^BOT_EDGE_NYATA_ASET=BTC[[:space:]]*$/BOT_EDGE_NYATA_ASET=BTC,ETH/' "$ENV_FILE"
  cat >> "$ENV_FILE" <<'ENVRUTIN'

# --- Mode Rutin (market kripto 5m, 15m, 1h) ---
# Taruhan TETAP (BOT_RUTIN_TARUHAN dolar), dibeli begitu tiga syarat ini terpenuhi:
#   1. peluang gabungannya minimal BOT_RUTIN_PELUANG persen (0 = bebas; lebih tinggi = lebih sering menang, lebih jarang beli);
#      peluang gabungan = model + harga app, bobotnya dipelajari dari hasil tiap ronde;
#   2. harga app + biaya minimal BOT_RUTIN_SELISIH poin di bawahnya;
#   3. untung bila menang di antara BOT_RUTIN_UNTUNG persen (20-150 = harga 40-83 sen).
# Market 5 menit: dilewati bila perkiraan rugi karena seri minimal BOT_RUTIN_SERI persen dari taruhan (0 = tidak disaring).
# Satu pembelian per koin per waktu selesai (market 1 jam punya jatah sendiri). Batas rugi & target harian tetap
# berlaku. Rem otomatis: bila 60 taruhan terakhir atau lebih jelas rugi, uang asli istirahat dan lanjut di
# simulasi sampai pulih.
# Lihat hasilnya: btc5m-rutin. Kembali ke cara lama: BOT_RUTIN=tidak
BOT_RUTIN=ya
BOT_RUTIN_TARUHAN=5
BOT_RUTIN_PELUANG=0
BOT_RUTIN_SELISIH=5
BOT_RUTIN_UNTUNG=20-150
BOT_RUTIN_SERI=1.5
# Telegram order uang asli: semua = tiap pembelian & hasil, ringkas = satu pesan per jam
BOT_RUTIN_TELEGRAM=semua
ENVRUTIN
  if [ -f "$APP_DIR/data/akun.json" ]; then
    (cd "$APP_DIR" && runuser -u "$APP_USER" -- "$APP_DIR/.venv/bin/python" - "$APP_DIR/data" <<'PYMIG') || true
import sys
from btc5m_bot.ledger import Ledger
led = Ledger(sys.argv[1])
if led.settings.taruhan_maks > 5:
    led.update_settings(taruhan_min=min(led.settings.taruhan_min, 5), taruhan_maks=5)
    print("Taruhan maksimal diubah ke $5 (bisa diubah lagi di dashboard).")
PYMIG
  fi
  echo "Aturan beli baru: \$5 per pembelian, market 5m/15m/1h, Telegram tiap pembelian."
  echo "Uang asli: $(grep '^BOT_EDGE_NYATA=' "$ENV_FILE" | tail -1 | cut -d= -f2-) untuk $(grep '^BOT_EDGE_NYATA_ASET=' "$ENV_FILE" | tail -1 | cut -d= -f2-)"
fi
# Sekali saja (permintaan pemilik 25 Des malam: bot yang lebih pintar dan menguntungkan). Aturan Mode Rutin kini
# memakai "peluang gabungan" (model + harga app), dan uang asli pindah ke BNB 5 menit: di uji saat itu hanya
# market itu yang untung (ternyata salah hitung, lihat README "Hasil uji"). Nilai BOT_RUTIN_* yang sudah diatur tetap
# dipakai, dan uang asli atau simulasi tetap mengikuti BOT_EDGE_NYATA.
if ! grep -q '^BOT_MIGRASI_CELAH=' "$ENV_FILE"; then
  OLD_LIVE="$(grep '^BOT_EDGE_NYATA_ASET=' "$ENV_FILE" | tail -1 | cut -d= -f2- || true)"
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE"; then
    sed -i 's/^BOT_EDGE_NYATA_ASET=.*/BOT_EDGE_NYATA_ASET=BNB-5M/' "$ENV_FILE"
    echo "Aturan beli baru: harga app harus di bawah peluang gabungan (model + harga app, belajar dari tiap ronde)."
    echo "Uang asli: $(grep '^BOT_EDGE_NYATA=' "$ENV_FILE" | tail -1 | cut -d= -f2-) untuk $(grep '^BOT_EDGE_NYATA_ASET=' "$ENV_FILE" | tail -1 | cut -d= -f2-) (sebelumnya ${OLD_LIVE:-tidak ada}). Market lain di simulasi."
  fi
  echo "BOT_MIGRASI_CELAH=selesai" >> "$ENV_FILE"
fi
# BOT_RUTIN_PELUANG (peluang minimal, 0 = bebas) baru ada sejak 25 Des malam: tambahkan bila belum ada.
if ! grep -q '^BOT_RUTIN_PELUANG=' "$ENV_FILE"; then
  sed -i -e '/^# Taruhan TETAP (BOT_RUTIN_TARUHAN dolar), dibeli begitu/s/begitu .* syarat ini terpenuhi:$/begitu tiga syarat ini terpenuhi:/' \
         -e '/^#   1\. harga app + biaya minimal BOT_RUTIN_SELISIH poin/c\#   1. peluang gabungannya minimal BOT_RUTIN_PELUANG persen (0 = bebas; lebih tinggi = lebih sering menang, lebih jarang beli);' \
         -e '/^#   2\. harga koin sedang bergerak ke arah taruhan;$/d' \
         -e '/^#   [23]\. untung bila menang di antara BOT_RUTIN_UNTUNG persen/c\#   2. harga app + biaya minimal BOT_RUTIN_SELISIH poin di bawahnya;\n#   3. untung bila menang di antara BOT_RUTIN_UNTUNG persen (20-150 = harga 40-83 sen).' \
         -e 's/^BOT_RUTIN_SELISIH=/BOT_RUTIN_PELUANG=0\nBOT_RUTIN_SELISIH=/' "$ENV_FILE"
fi
# Sekali saja (permintaan pemilik 25 Des tengah malam: "saya mau aturan lama saja", dan BNB 15 menit ikut uang asli
# seperti di simulasi). Setelah beberapa jam dengan peluang minimal 90%, Mode Rutin kembali ke selisih harga 5 poin
# dan untung mulai 20%: jauh lebih sering membeli dan lebih sering kalah. Taruhan, batas rugi harian, dan uang asli
# atau simulasi (BOT_EDGE_NYATA) tidak berubah.
if ! grep -q '^BOT_MIGRASI_SERING=' "$ENV_FILE"; then
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE"; then
    sed -i -e 's/^BOT_RUTIN_PELUANG=.*/BOT_RUTIN_PELUANG=0/' \
           -e 's/^BOT_RUTIN_SELISIH=.*/BOT_RUTIN_SELISIH=5/' \
           -e 's/^BOT_RUTIN_UNTUNG=.*/BOT_RUTIN_UNTUNG=20-150/' \
           -e '/^#   1\. peluang gabungannya minimal/s/persen (lebih tinggi/persen (0 = bebas; lebih tinggi/' \
           -e '/^#   3\. untung bila menang di antara/s/([0-9]*-[0-9]* = harga [0-9-]* sen)/(20-150 = harga 40-83 sen)/' \
           -e 's/^BOT_EDGE_NYATA_ASET=BNB-5M[[:space:]]*$/BOT_EDGE_NYATA_ASET=BNB-5M,BNB-15M/' "$ENV_FILE"
    echo "Aturan beli: harga app minimal 5 poin di bawah peluangnya, untung 20-150% bila menang (lebih sering membeli)."
    echo "Uang asli: $(grep '^BOT_EDGE_NYATA=' "$ENV_FILE" | tail -1 | cut -d= -f2-) untuk $(grep '^BOT_EDGE_NYATA_ASET=' "$ENV_FILE" | tail -1 | cut -d= -f2-)"
  fi
  echo "BOT_MIGRASI_SERING=selesai" >> "$ENV_FILE"
fi
# Sekali saja (permintaan pemilik 26 Des: membeli harga murah saat arah berbalik). Batas untung aturan ini naik dari 90%
# ke 150%, jadi harga 40-53 sen juga dibeli. Hanya bila nilainya masih bawaan; taruhan, batas rugi harian, market, dan
# uang asli atau simulasi tidak berubah. Kembali: BOT_RUTIN_UNTUNG=20-90
if ! grep -q '^BOT_MIGRASI_MURAH=' "$ENV_FILE"; then
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE" && grep -q '^BOT_RUTIN_PELUANG=0[[:space:]]*$' "$ENV_FILE" \
     && grep -q '^BOT_RUTIN_UNTUNG=20-90[[:space:]]*$' "$ENV_FILE"; then
    sed -i -e 's/^BOT_RUTIN_UNTUNG=.*/BOT_RUTIN_UNTUNG=20-150/' \
           -e '/^#   3\. untung bila menang di antara/s/(20-90 = harga 53-83 sen)/(20-150 = harga 40-83 sen)/' "$ENV_FILE"
    echo "Aturan beli: harga 40-53 sen sekarang juga dibeli (arah baru berbalik di Binance, harga app belum menyusul)."
  fi
  echo "BOT_MIGRASI_MURAH=selesai" >> "$ENV_FILE"
fi
# Sekali saja (permintaan pemilik 26 Des: tambahkan BNB 1 jam). Hanya bila daftar uang aslinya masih BNB 5 & 15 menit.
# Taruhan, batas rugi harian, dan uang asli atau simulasi tidak berubah. Kembali: BOT_EDGE_NYATA_ASET=BNB-5M,BNB-15M
if ! grep -q '^BOT_MIGRASI_SATU_JAM=' "$ENV_FILE"; then
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE" && grep -q '^BOT_EDGE_NYATA_ASET=BNB-5M,BNB-15M[[:space:]]*$' "$ENV_FILE"; then
    sed -i 's/^BOT_EDGE_NYATA_ASET=.*/BOT_EDGE_NYATA_ASET=BNB-5M,BNB-15M,BNB-1H/' "$ENV_FILE"
    echo "BNB 1 jam ditambahkan. Uang asli: $(grep '^BOT_EDGE_NYATA=' "$ENV_FILE" | tail -1 | cut -d= -f2-) untuk $(grep '^BOT_EDGE_NYATA_ASET=' "$ENV_FILE" | tail -1 | cut -d= -f2-)"
  fi
  echo "BOT_MIGRASI_SATU_JAM=selesai" >> "$ENV_FILE"
fi
# BOT_RUTIN_SERI (penyaring seri di market 5 menit) baru ada sejak 26 Des (permintaan pemilik: seri di BNB menghabiskan
# untungnya). Tanpa baris ini bot tetap memakai 1.5; barisnya ditambahkan supaya mudah diubah. 0 = tidak disaring.
if ! grep -q '^BOT_RUTIN_SERI=' "$ENV_FILE"; then
  sed -i -e '/^#   3\. untung bila menang di antara BOT_RUTIN_UNTUNG/a\# Market 5 menit: dilewati bila perkiraan rugi karena seri minimal BOT_RUTIN_SERI persen dari taruhan (0 = tidak disaring).' \
         -e '/^BOT_RUTIN_UNTUNG=/a\BOT_RUTIN_SERI=1.5' "$ENV_FILE"
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE"; then
    echo "Penyaring seri dipasang: di BNB 5 menit, pembelian yang rawan seri dilewati (lebih jarang membeli, terutama saat BNB sepi)."
  fi
fi
# Sekali saja (permintaan pemilik 26 Des: "yang bisa menguntungkan yang mana", lalu langsung memakai uang asli). Aturan
# beli Mode Rutin menjadi "arah kuat", dan uang asli hanya di BTC 5 & 15 menit: satu-satunya yang terbukti untung di
# uji 3-25 Des (README, "Hasil uji"). Menggantikan aturan selisih harga di BNB, yang ternyata impas. Order yang tidak
# terisi dicoba lagi maksimal 3x (sebelumnya 2x), seperti di uji. Jumlah taruhan, batas rugi harian, Telegram, dan uang
# asli atau simulasi (BOT_EDGE_NYATA) tidak berubah.
if ! grep -q '^BOT_RUTIN_ATURAN=' "$ENV_FILE"; then
  sed -i -e '/^# Taruhan TETAP (BOT_RUTIN_TARUHAN dolar), dibeli begitu/c\# Taruhan TETAP (BOT_RUTIN_TARUHAN dolar). Aturan belinya (BOT_RUTIN_ATURAN):\n# kuat = di 3 menit terakhir, bila peluang model minimal BOT_RUTIN_PELUANG persen (0 = 85), harga app minimal 3 poin\n#   di bawahnya, dan tetap layak bila pasar 1,5x lebih liar. Baris SELISIH, UNTUNG, dan SERI tidak dipakai.\n# celah = begitu tiga syarat ini terpenuhi (di uji hasilnya impas):' \
         -e 's/^BOT_RUTIN_TARUHAN=/BOT_RUTIN_ATURAN=kuat\nBOT_RUTIN_TARUHAN=/' "$ENV_FILE"
  grep -q '^BOT_RUTIN_ATURAN=' "$ENV_FILE" || echo "BOT_RUTIN_ATURAN=kuat" >> "$ENV_FILE"
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE"; then
    sed -i -e 's/^BOT_EDGE_NYATA_ASET=.*/BOT_EDGE_NYATA_ASET=BTC-5M,BTC-15M/' \
           -e 's/^BOT_ORDER_ULANG=2[[:space:]]*$/BOT_ORDER_ULANG=3/' "$ENV_FILE"
    echo "Aturan beli baru: arah kuat, di 3 menit terakhir."
    echo "Uang asli: $(grep '^BOT_EDGE_NYATA=' "$ENV_FILE" | tail -1 | cut -d= -f2-) untuk $(grep '^BOT_EDGE_NYATA_ASET=' "$ENV_FILE" | tail -1 | cut -d= -f2-), market lain di simulasi."
  fi
fi
# Sekali saja (permintaan pemilik 26 Des tengah malam: beli saat murah, jual otomatis begitu untung tanpa menunggu ronde
# selesai, dicoba dengan uang asli maksimal $1 per pembelian). Peluang minimal, market, batas rugi harian, Telegram, dan
# uang asli atau simulasi (BOT_EDGE_NYATA) tidak berubah. Kembali: BOT_JUAL_UNTUNG=0, BOT_BELI_MURAH=tidak
if ! grep -q '^BOT_JUAL_UNTUNG=' "$ENV_FILE"; then
  cat >> "$ENV_FILE" <<'ENVJUAL'

# --- Jual cepat & beli murah (tambahan Mode Rutin, aturan "kuat") ---
# BOT_JUAL_UNTUNG: lembar yang dibeli dijual otomatis begitu untung bersihnya minimal segini persen, tanpa menunggu
#   ronde selesai. Yang tidak pernah sampai ke situ ditahan sampai ronde selesai (tidak dijual rugi). 0 = tidak dijual.
# BOT_BELI_MURAH=ya: selain "arah kuat", bot juga membeli di harga 10-50 sen bila sisi itu sedang unggul di Binance dan
#   peluangnya minimal 10 poin di atas harga app.
BOT_JUAL_UNTUNG=10
BOT_BELI_MURAH=ya
ENVJUAL
  if grep -q '^BOT_RUTIN=ya' "$ENV_FILE"; then
    sed -i 's/^BOT_RUTIN_TARUHAN=.*/BOT_RUTIN_TARUHAN=1/' "$ENV_FILE"
    echo "Aturan baru: juga membeli saat murah, dan menjual otomatis begitu untung 10%. Maksimal \$1 per beli."
  fi
fi
chmod 600 "$ENV_FILE"
# Aturan beli yang berlaku sekarang, dibaca dari pengaturan dan dicetak di akhir supaya mudah dicocokkan.
# BOT_RUTIN_PELUANG: 0 = 85 (aturan kuat); boleh ditulis 88 atau 0.88.
nilai() { { grep "^$1=" "$ENV_FILE" || true; } | tail -1 | cut -d= -f2- | tr -d '[:space:]'; }
RULE_LINES="Mode Rutin mati (BOT_RUTIN di $ENV_FILE)"
if [ "$(nilai BOT_RUTIN)" = "ya" ]; then
  RULE_LINES="harga app di bawah peluang gabungan"
  if [ "$(nilai BOT_RUTIN_ATURAN)" != "celah" ]; then
    RULE_LINES="arah kuat, peluang minimal $(awk -v p="$(nilai BOT_RUTIN_PELUANG)" \
      'BEGIN { p += 0; if (p <= 0) p = 85; else if (p <= 1) p *= 100; print p }')%"
    [ "$(nilai BOT_BELI_MURAH)" != "ya" ] || RULE_LINES="$RULE_LINES, atau murah 10-50 sen"
  fi
  RULE_LINES="$RULE_LINES, \$$(nilai BOT_RUTIN_TARUHAN) per beli
  Dijual    : $(awk -v j="$(nilai BOT_JUAL_UNTUNG)" \
    'BEGIN { if (j + 0 > 0) print "otomatis begitu untung " j "%"; else print "tidak, ditunggu sampai ronde selesai" }')
  Uang asli : $(nilai BOT_EDGE_NYATA) untuk $(nilai BOT_EDGE_NYATA_ASET)"
fi
# Password hanya ditampilkan saat baru dibuat; saat update tidak dicetak lagi (output update sering
# disalin/dibagikan untuk minta bantuan).
if [ "$NEW_PASS" -eq 1 ]; then
  PASS_LINE="$(grep '^BOT_DASHBOARD_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)  (simpan baik-baik)"
else
  PASS_LINE="tidak berubah (lihat: grep ^BOT_DASHBOARD_PASSWORD $ENV_FILE)"
fi

say "[5/7] Memasang layanan systemd ($SERVICE)..."
# Port dashboard lokal: bawaan 8080 (atau BOT_PORT di env). Bila dipakai program lain di VPS yang sama
# (mis. bot lain), bot gagal hidup terus-menerus ("Address already in use") -> pilih port kosong lain.
saved_port="$(grep -E '^BOT_PORT=[0-9]+$' "$ENV_FILE" | tail -1 | cut -d= -f2 || true)"
PORT="${saved_port:-$PORT}"
# Sebelum dimatikan: tanya bot yang sedang berjalan apakah ia bisa membeli, dan bila tidak, kenapa.
siap() {
  (cd "$APP_DIR" && "$APP_DIR/.venv/bin/python" -m btc5m_bot cek-vps --singkat --url "http://127.0.0.1:$PORT" \
    --zona "$ZONA" --env-file "$ENV_FILE" "$@") || true
}
if systemctl is-active -q "$SERVICE"; then
  echo
  siap --log --judul "SEBELUM UPDATE, SIAP MEMBELI?"
  echo
fi
systemctl stop "$SERVICE" >/dev/null 2>&1 || true
# Salinan bot ini yang berjalan di luar systemd (dijalankan manual) ikut dihentikan: dua bot = order dobel.
if pkill -f 'btc5m_bot web' >/dev/null 2>&1; then
  echo "Salinan bot lain (di luar systemd) dihentikan agar tidak ada order dobel."
  sleep 2
fi
port_busy() {
  timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$1" >/dev/null 2>&1 && return 0
  [ -n "$(ss -Hltn "sport = :$1" 2>/dev/null)" ]
}
if port_busy "$PORT"; then
  used_by="$(ss -Hltnp "sport = :$PORT" 2>/dev/null | grep -o 'users:(("[^"]*"' | head -1 | cut -d'"' -f2 || true)"
  old_port="$PORT"
  for p in $(seq 8090 8199); do
    if ! port_busy "$p"; then PORT="$p"; break; fi
  done
  [ "$PORT" != "$old_port" ] || die "Port $old_port dipakai program lain dan tidak ada port kosong 8090-8199."
  echo "Port $old_port sudah dipakai program lain (${used_by:-tidak diketahui}) -> bot memakai port $PORT."
fi
sed -i '/^BOT_PORT=/d' "$ENV_FILE"
echo "BOT_PORT=$PORT" >> "$ENV_FILE"
EXTRA=""
if grep -q '^TELEGRAM_BOT_TOKEN=.\+' "$ENV_FILE" && grep -q '^TELEGRAM_CHAT_ID=.\+' "$ENV_FILE"; then
  EXTRA="--telegram"
fi
cat > /etc/systemd/system/$SERVICE.service <<UNIT
[Unit]
Description=BTC 5M Sniper (bot sinyal + dashboard web)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP_DIR/.venv/bin/python -m btc5m_bot web --host 127.0.0.1 --port $PORT --zona $ZONA $EXTRA
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1
systemctl restart "$SERVICE"

cat > /usr/local/bin/btc5m-api-cek <<CEK
#!/usr/bin/env bash
# Cek API key prediksi Binance, wallet, saldo dan market (TANPA memasang order).
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot api-cek --zona "$ZONA" --env-file "$ENV_FILE" "\$@"
CEK
chmod 755 /usr/local/bin/btc5m-api-cek
cat > /usr/local/bin/btc5m-live <<LIVE
#!/usr/bin/env bash
# Cek LIVE uang asli: mode tiap aset, Edge scan sekarang, saldo & taruhan terakhir. Opsi: --pantau
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot status --url "http://127.0.0.1:$PORT" --env-file "$ENV_FILE" "\$@"
LIVE
chmod 755 /usr/local/bin/btc5m-live
cat > /usr/local/bin/btc5m-sim <<SIM
#!/usr/bin/env bash
# Riwayat & hasil taruhan SIMULASI (tanpa uang asli). Opsi: --jam 48, --jam 0 (semua), --baris 100
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot sim --zona "$ZONA" "\$@"
SIM
chmod 755 /usr/local/bin/btc5m-sim
cat > /usr/local/bin/btc5m-belajar <<BLJ
#!/usr/bin/env bash
# Apa yang sudah dipelajari bot dari hasil ronde, dan apakah sudah dipakai.
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -B -m btc5m_bot belajar "\$@"
BLJ
chmod 755 /usr/local/bin/btc5m-belajar
cat > /usr/local/bin/btc5m-rutin <<RTN
#!/usr/bin/env bash
# Hasil Mode Rutin (taruhan tetap di market 5m/15m/1h) dan adu aturannya. Opsi: --jam 6, --jam 0 (semua)
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -B -m btc5m_bot rutin --zona "$ZONA" --env-file "$ENV_FILE" "\$@"
RTN
chmod 755 /usr/local/bin/btc5m-rutin
cat > /usr/local/bin/btc5m-cek <<HCEK
#!/usr/bin/env bash
# Cek kesehatan VPS & bot: server, layanan, dashboard, data tiap aset, auto-tembak, Telegram, log 1 jam.
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot cek-vps --url "http://127.0.0.1:$PORT" --zona "$ZONA" --env-file "$ENV_FILE" "\$@"
HCEK
chmod 755 /usr/local/bin/btc5m-cek
cat > /usr/local/bin/btc5m-nyala <<NYL
#!/usr/bin/env bash
# Nyalakan pembelian otomatis pakai uang asli (layanan, BOT_EDGE_NYATA, dan tombol auto-tembak di dashboard).
if ! grep -q '^BOT_EDGE_NYATA=ya\$' "$ENV_FILE"; then
  if grep -q '^BOT_EDGE_NYATA=' "$ENV_FILE"; then sed -i 's/^BOT_EDGE_NYATA=.*/BOT_EDGE_NYATA=ya/' "$ENV_FILE"
  else echo 'BOT_EDGE_NYATA=ya' >> "$ENV_FILE"; fi
  systemctl restart $SERVICE
fi
systemctl is-active -q $SERVICE || systemctl enable --now $SERVICE
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot beli nyala --url "http://127.0.0.1:$PORT" --zona "$ZONA" --env-file "$ENV_FILE"
NYL
chmod 755 /usr/local/bin/btc5m-nyala
cat > /usr/local/bin/btc5m-mati <<MTI
#!/usr/bin/env bash
# Hentikan pembelian otomatis (bot & dashboard tetap hidup). Nyalakan lagi: btc5m-nyala
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot beli mati --url "http://127.0.0.1:$PORT" --zona "$ZONA" --env-file "$ENV_FILE"
MTI
chmod 755 /usr/local/bin/btc5m-mati
cat > /usr/local/bin/btc5m-order <<ORD
#!/usr/bin/env bash
# Analisis order uang asli yang gagal (per sisa waktu, ruang harga, slippage, ukuran, likuiditas...).
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot order-cek "\$@"
ORD
chmod 755 /usr/local/bin/btc5m-order
cat > /usr/local/bin/btc5m-hasil <<HSL
#!/usr/bin/env bash
# Cek hasil resmi Binance tiap ronde (Seri / tidak sesuai aturan) — bukti untuk Customer Service.
# Opsi: --jam 72 (periode), --semua (tampilkan semua ronde)
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot hasil --zona "$ZONA" --env-file "$ENV_FILE" "\$@"
HSL
chmod 755 /usr/local/bin/btc5m-hasil
cat > /usr/local/bin/btc5m-telegram-tes <<TGT
#!/usr/bin/env bash
# Kirim pesan contoh ke Telegram (cek TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID di $ENV_FILE).
cd "$APP_DIR" && exec "$APP_DIR/.venv/bin/python" -m btc5m_bot telegram-tes --zona "$ZONA" --env-file "$ENV_FILE"
TGT
chmod 755 /usr/local/bin/btc5m-telegram-tes

say "[6/7] Menyiapkan HTTPS (Caddy) dan firewall..."
if [ -z "${DOMAIN:-}" ]; then
  PUBLIC_IP="$(curl -4 -fsS --max-time 10 https://api.ipify.org || hostname -I | awk '{print $1}')"
  [ -n "$PUBLIC_IP" ] || die "Tidak bisa menentukan IP publik. Jalankan ulang dengan DOMAIN=nama.domain"
  DOMAIN="$(echo "$PUBLIC_IP" | tr '.' '-').sslip.io"
fi
# Caddyfile milik program lain (bukan buatan installer ini) disimpan dulu, tidak hilang begitu saja.
caddy_first="$(head -n 1 /etc/caddy/Caddyfile 2>/dev/null || true)"
if [ -s /etc/caddy/Caddyfile ] && [ "${caddy_first#*installer BTC 5M Sniper}" = "$caddy_first" ]; then
  cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.sebelum-btc5m.$(date +%Y%m%d%H%M%S)"
  echo "Caddyfile lama (bukan dari bot ini) disalin ke /etc/caddy/Caddyfile.sebelum-btc5m.*"
fi
cat > /etc/caddy/Caddyfile <<CADDY
# Dibuat oleh installer BTC 5M Sniper
$DOMAIN {
	reverse_proxy 127.0.0.1:$PORT {
		flush_interval -1
	}
	header {
		Strict-Transport-Security "max-age=31536000"
	}
}
CADDY
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null
systemctl enable caddy >/dev/null 2>&1
systemctl restart caddy

say "[7/7] Memeriksa..."
ok_bot=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then ok_bot=1; break; fi
  sleep 1
done
[ "$ok_bot" -eq 1 ] || { journalctl -u "$SERVICE" -n 40 --no-pager; die "Bot belum hidup. Lihat log di atas."; }
echo "Bot hidup."
ok_https=0
for _ in $(seq 1 45); do
  if curl -fsS --max-time 4 "https://$DOMAIN/healthz" >/dev/null 2>&1; then ok_https=1; break; fi
  sleep 2
done
if [ "$ok_https" -eq 1 ]; then echo "HTTPS aktif."; else
  echo "HTTPS belum siap (sertifikat bisa butuh 1-2 menit). Cek: journalctl -u caddy -n 50"
fi

cat <<DONE

==================================================================
  BTC 5M Sniper sudah berjalan 24 jam di VPS ini.

  Dashboard : https://$DOMAIN
  User      : admin
  Password  : $PASS_LINE

  Aturan    : $RULE_LINES

  Log bot   : journalctl -u $SERVICE -f
  Restart   : systemctl restart $SERVICE
  Update    : jalankan ulang perintah instal yang sama
  Telegram  : isi token di $ENV_FILE, tes dengan: btc5m-telegram-tes
  Auto-tembak: isi API key di $ENV_FILE, cek dengan: btc5m-api-cek
  Beli otomatis: nyalakan btc5m-nyala   ·   hentikan btc5m-mati
  Cek live  : btc5m-live   ·   Analisis order gagal: btc5m-order
  Simulasi  : btc5m-sim (riwayat & hasil taruhan simulasi)
  Mode Rutin: btc5m-rutin (hasil taruhan tetap & apa yang dipelajari bot)
  Belajar   : btc5m-belajar (apa yang sudah dipelajari bot)
  Hasil resmi: btc5m-hasil (ronde Seri / tidak sesuai aturan, bukti untuk CS)

  PENTING: segera ganti password root VPS dengan perintah:  passwd
==================================================================
DONE

# Paling bawah, supaya langsung terlihat di HP: siap membeli atau belum, dan apa yang harus dilakukan.
siap --tunggu 60 --judul "SEKARANG, SIAP MEMBELI?"
