#!/usr/bin/env bash
# =====================================================================
# setup-mt5.sh: pasang MetaTrader 5 + SmartGoldEA + dashboard web
# di VPS Ubuntu/Debian (x86_64).
#
# Jalankan sebagai root:
#   bash setup-mt5.sh
#
# Yang dipasang:
#   - Swap 2 GB (bila RAM kecil)
#   - Desktop ringan XFCE + xrdp, supaya VPS bisa dibuka dari HP
#     lewat aplikasi Remote Desktop
#   - Wine + MetaTrader 5, dan SmartGoldEA di folder Experts
#   - Dashboard web (service systemd) di port 8080 dengan kunci akses
#   - Perintah "sgea" untuk login MT5 dan mengelola bot dari Termux/SSH
#
# Aman dijalankan ulang. Ringkasan login disimpan di /root/sgea-info.txt
# =====================================================================
set -euo pipefail

REPO_RAW="${REPO_RAW:-https://raw.githubusercontent.com/ricko130911/Airdrop/claude/serene-noether-lo9r7m/exness-bot}"
TRADER="${TRADER:-trader}"
DASH_PORT="${DASH_PORT:-8080}"
MT5_URL="${MT5_URL:-https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe}"
# Installer MT5 menolak Wine 11.0 ("A debugger has been found running in your
# system"); versi devel (teruji: 12.0-rc2) berjalan normal.
WINE_PKG="${WINE_PKG:-winehq-devel}"
HOME_T="/home/$TRADER"
PREFIX="$HOME_T/.mt5"
MT5_DIR="$PREFIX/drive_c/Program Files/MetaTrader 5"
EXP_DIR="$MT5_DIR/MQL5/Experts"
DASH_DIR=/opt/sgea-dashboard
ENV_FILE=/etc/sgea-dashboard.env
INFO=/root/sgea-info.txt

say()  { printf '\n\033[1;35m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[!] %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m[x] %s\033[0m\n' "$*" >&2; exit 1; }
# Jalankan perintah sebagai user trader dengan lingkungan Wine untuk MT5.
# 9>&-: proses anak (wine, Xvfb) tidak ikut memegang kunci setup.
as_trader() {
  runuser -u "$TRADER" -- env HOME="$HOME_T" USER="$TRADER" WINEPREFIX="$PREFIX" \
    WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" "$@" 9>&-
}
# Hentikan semua proses Wine/Xvfb milik trader (sisa instalasi)
kill_wine() {
  as_trader wineserver -k >/dev/null 2>&1 || true
  pkill -u "$TRADER" -f 'xvfb-run|Xvfb' >/dev/null 2>&1 || true
}
# Tunggu Wine menutup diri dengan rapi (registry tersimpan), lalu bersihkan sisanya
wine_settle() {
  as_trader timeout 60 wineserver -w >/dev/null 2>&1 || true
  kill_wine
}
busy_die() {
  [ -n "${1:-}" ] && ps -o pid,etime,args -p "$1" || true
  die "Skrip setup lain masih berjalan. Cek dengan: tmux ls
    Kalau yakin tidak ada yang berjalan (sisa setup yang dibatalkan), bersihkan dengan:
    pkill -f setup-mt5.sh; pkill -9 -u $TRADER
    lalu jalankan ulang: bash setup-mt5.sh"
}

[ "$(id -u)" -eq 0 ] || die "Jalankan sebagai root (ketik: sudo -i, lalu ulangi)."
# shellcheck disable=SC1091
. /etc/os-release
case "${ID:-}" in
  ubuntu|debian) ;;
  *) die "Skrip ini untuk Ubuntu/Debian. Terdeteksi: ${PRETTY_NAME:-tidak diketahui}" ;;
esac
[ "$(uname -m)" = "x86_64" ] || die "MT5 butuh VPS x86_64 (bukan ARM)."
export DEBIAN_FRONTEND=noninteractive

# Cegah skrip ini berjalan dua kali bersamaan (termasuk versi lama tanpa kunci)
exec 9>/var/lock/sgea-setup.lock
flock -n 9 || busy_die
OTHERS=$(ps -eo pid=,ppid=,args= | awk -v me="$$" \
  '$1 != me && $2 != me && $3 ~ /(^|\/)bash$/ && $4 ~ /setup-mt5\.sh$/ {print $1}')
[ -z "$OTHERS" ] || busy_die "$(echo "$OTHERS" | paste -sd,)"

# apt menunggu kunci paket (maks 30 menit) bila apt lain sedang jalan,
# misalnya update otomatis Ubuntu, alih-alih langsung gagal
APT=(apt-get -q -o DPkg::Lock::Timeout=1800)
apt_busy() { pgrep -x 'apt-get|apt|dpkg|unattended-upgr' >/dev/null 2>&1; }
apt_update() {
  local i
  for i in 1 2 3 4 5; do
    "${APT[@]}" update && return 0
    warn "apt update gagal (percobaan $i/5), coba lagi 20 detik..."
    sleep 20
  done
  return 1
}

# ---------------------------------------------------------------------
say "1/8 Cek RAM dan swap"
RAM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
echo "RAM: ${RAM_MB} MB"
if [ "$RAM_MB" -lt 3500 ] && [ -z "$(swapon --show --noheadings)" ]; then
  fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "Swap 2 GB dibuat."
fi
if [ "$RAM_MB" -lt 1800 ]; then
  warn "RAM di bawah 2 GB: MT5 + desktop akan terasa lambat. Disarankan VPS minimal 2 GB RAM."
fi

# ---------------------------------------------------------------------
say "2/8 Install desktop ringan (XFCE) + Remote Desktop (xrdp)"
if apt_busy; then
  warn "Ada proses apt/dpkg lain yang sedang berjalan. Skrip akan menunggu (maks 30 menit):"
  ps -o pid,etime,args -C apt-get,apt,dpkg,unattended-upgr 2>/dev/null || true
fi
apt_update || die "apt update gagal. Cek koneksi internet VPS lalu ulangi."
"${APT[@]}" install -y --no-install-recommends \
  ca-certificates curl wget gnupg openssl xvfb xauth \
  xfce4 xfce4-terminal dbus-x11 xrdp xorgxrdp python3 fonts-dejavu-core

# ---------------------------------------------------------------------
say "3/8 Menyiapkan user '$TRADER' untuk login Remote Desktop"
NEW_PASS=""
if ! id "$TRADER" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$TRADER"
  RAND="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9')"
  NEW_PASS="${RAND:0:16}"
  echo "$TRADER:$NEW_PASS" | chpasswd
fi
echo "xfce4-session" > "$HOME_T/.xsession"
chown "$TRADER:$TRADER" "$HOME_T/.xsession"
adduser xrdp ssl-cert >/dev/null 2>&1 || true
systemctl enable xrdp >/dev/null 2>&1 || true
systemctl restart xrdp

# ---------------------------------------------------------------------
say "4/8 Install Wine"
pkg_ok() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q '^install ok installed'; }
NEED_WINE=0
command -v wine >/dev/null 2>&1 || NEED_WINE=1
# VPS lama yang sudah memakai winehq-stable 11.0: ganti ke paket yang dipilih
if [ "$WINE_PKG" != winehq-stable ] && pkg_ok winehq-stable && ! pkg_ok "$WINE_PKG"; then
  warn "Mengganti winehq-stable ke $WINE_PKG (installer MT5 menolak Wine 11.0)."
  kill_wine
  NEED_WINE=1
fi
if [ "$NEED_WINE" -eq 1 ]; then
  dpkg --add-architecture i386
  install -d -m 755 /etc/apt/keyrings
  SRC="/etc/apt/sources.list.d/winehq-${VERSION_CODENAME}.sources"
  if wget -qO /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key \
     && wget -qO "$SRC" "https://dl.winehq.org/wine-builds/${ID}/dists/${VERSION_CODENAME}/winehq-${VERSION_CODENAME}.sources" \
     && apt_update \
     && "${APT[@]}" install -y --install-recommends "$WINE_PKG"; then
    echo "Wine dari WineHQ terpasang."
  else
    warn "Repo WineHQ tidak bisa dipakai, memakai Wine bawaan distro."
    rm -f "$SRC"
    apt_update
    "${APT[@]}" install -y wine wine64 wine32:i386 || "${APT[@]}" install -y wine
  fi
fi
wine --version || die "Wine gagal terpasang."

# ---------------------------------------------------------------------
say "5/8 Download dan install MetaTrader 5 (bisa 5-15 menit, mohon tunggu)"
cd "$HOME_T"
MT5_LOG=/var/log/sgea-mt5-install.log
# Nama file MetaEditor beda huruf besar-kecilnya antar versi MT5 (metaeditor64.exe / MetaEditor64.exe)
metaeditor_exe() { find "$MT5_DIR" -maxdepth 1 -type f -iname 'metaeditor64.exe' -print -quit 2>/dev/null || true; }
if [ ! -f "$MT5_DIR/terminal64.exe" ] || [ -z "$(metaeditor_exe)" ]; then
  kill_wine # sisa percobaan sebelumnya
  : > "$MT5_LOG"
  echo "Download installer MT5..."
  as_trader wget -q --timeout=30 --tries=3 -O "$HOME_T/mt5setup.exe" "$MT5_URL" \
    || die "Gagal download installer MT5 dari $MT5_URL. Cek koneksi VPS lalu ulangi."
  echo "Menyiapkan Wine untuk pertama kali (1-3 menit)..."
  if ! as_trader timeout 300 xvfb-run -a wineboot --init >>"$MT5_LOG" 2>&1; then
    warn "Persiapan Wine lebih dari 5 menit atau gagal. Tetap lanjut (log: $MT5_LOG)."
  fi
  wine_settle
  as_trader timeout 120 xvfb-run -a wine reg add 'HKCU\Software\Wine' /v Version /d win10 /f \
    >>"$MT5_LOG" 2>&1 || true
  wine_settle
  echo "Menjalankan installer MT5 (mengunduh sekitar 100 MB dari server MetaQuotes)."
  echo "Progres tampil setiap 30 detik, batas waktu 20 menit."
  trap 'trap - INT TERM; warn "Dibatalkan, menghentikan installer MT5..."; kill_wine; exit 130' INT TERM
  as_trader xvfb-run -a wine "$HOME_T/mt5setup.exe" /auto >>"$MT5_LOG" 2>&1 &
  INST_PID=$!
  T0=$SECONDS
  IDLE_SINCE=0
  for i in $(seq 1 240); do
    if [ -f "$MT5_DIR/terminal64.exe" ] && [ -n "$(metaeditor_exe)" ]; then
      echo "File MT5 sudah ada, menunggu installer selesai menyalin..."
      sleep 30
      break
    fi
    # Installer dan semua proses Wine sudah berhenti, tetapi MT5 belum ada
    if ! kill -0 "$INST_PID" 2>/dev/null && ! pgrep -u "$TRADER" wineserver >/dev/null 2>&1; then
      [ "$IDLE_SINCE" -gt 0 ] || IDLE_SINCE=$SECONDS
      [ $((SECONDS - IDLE_SINCE)) -lt 30 ] || break
    else
      IDLE_SINCE=0
    fi
    if [ $((i % 6)) -eq 0 ]; then
      MB=$(du -sm "$PREFIX/drive_c" 2>/dev/null | cut -f1 || true)
      printf '   ... %d menit %02d detik berjalan, isi Wine: %s MB\n' \
        $(((SECONDS - T0) / 60)) $(((SECONDS - T0) % 60)) "${MB:-0}"
    fi
    sleep 5
  done
  kill_wine
  wait "$INST_PID" 2>/dev/null || true
  trap - INT TERM
fi
MT5_OK=0
if [ -f "$MT5_DIR/terminal64.exe" ]; then
  MT5_OK=1
  echo "MetaTrader 5 terpasang di: $MT5_DIR"
else
  warn "Instalasi otomatis MT5 belum berhasil (log: $MT5_LOG)."
  warn "Coba jalankan ulang: bash setup-mt5.sh  atau pasang manual lewat Remote Desktop (ikon 'Install MetaTrader 5')."
fi

# ---------------------------------------------------------------------
say "6/8 Memasang SmartGoldEA"
as_trader mkdir -p "$EXP_DIR"
as_trader wget -qO "$EXP_DIR/SmartGoldEA.mq5" "$REPO_RAW/SmartGoldEA.mq5"
ME_EXE=$(metaeditor_exe)
if [ -n "$ME_EXE" ]; then
  rm -f "$EXP_DIR/SmartGoldEA.ex5"
  as_trader timeout 300 xvfb-run -a wine "$ME_EXE" \
    '/compile:C:\Program Files\MetaTrader 5\MQL5\Experts\SmartGoldEA.mq5' \
    '/inc:C:\Program Files\MetaTrader 5\MQL5' /log >/dev/null 2>&1 || true
  if [ -f "$EXP_DIR/SmartGoldEA.ex5" ]; then
    echo "EA berhasil di-compile."
  else
    warn "Compile otomatis gagal. Compile manual di MT5: tekan F4 (MetaEditor), buka SmartGoldEA, tekan F7."
  fi
else
  echo "MetaEditor tidak ditemukan; MT5 akan meng-compile EA saat pertama dijalankan."
fi
wget -qO /usr/local/bin/sgea "$REPO_RAW/vps/sgea.sh"
chmod 755 /usr/local/bin/sgea
echo "Perintah 'sgea' terpasang (login MT5 dan kelola bot dari Termux)."

# ---------------------------------------------------------------------
say "7/8 Membuat shortcut dan autostart MT5"
cat > "$HOME_T/start-mt5.sh" <<EOF
#!/bin/bash
# Menjalankan MT5 mode portable (data di folder instalasi, tempat EA dipasang)
export WINEPREFIX="$PREFIX" WINEDEBUG=-all
cd "$MT5_DIR" || exit 1
pgrep -f terminal64.exe >/dev/null && exit 0
exec wine terminal64.exe /portable
EOF
mkdir -p "$HOME_T/Desktop" "$HOME_T/.config/autostart"
LAUNCHER="[Desktop Entry]
Type=Application
Name=MetaTrader 5 (Bot)
Exec=$HOME_T/start-mt5.sh
Icon=applications-office
Terminal=false"
printf '%s\n' "$LAUNCHER" > "$HOME_T/Desktop/mt5-bot.desktop"
printf '%s\n' "$LAUNCHER" > "$HOME_T/.config/autostart/mt5-bot.desktop"
if [ "$MT5_OK" -eq 0 ]; then
  printf '%s\n' "[Desktop Entry]
Type=Application
Name=Install MetaTrader 5
Exec=env WINEPREFIX=$PREFIX wine $HOME_T/mt5setup.exe
Icon=system-software-install
Terminal=false" > "$HOME_T/Desktop/install-mt5.desktop"
fi
chmod +x "$HOME_T/start-mt5.sh" "$HOME_T"/Desktop/*.desktop
chown -R "$TRADER:$TRADER" "$HOME_T/Desktop" "$HOME_T/.config" "$HOME_T/start-mt5.sh"

# ---------------------------------------------------------------------
say "8/8 Memasang dashboard web (port $DASH_PORT)"
mkdir -p "$DASH_DIR"
wget -qO "$DASH_DIR/server.py" "$REPO_RAW/dashboard/server.py"
wget -qO "$DASH_DIR/index.html" "$REPO_RAW/dashboard/index.html"
if [ ! -f "$ENV_FILE" ]; then
  printf 'SGEA_PORT=%s\nSGEA_TOKEN=%s\nSGEA_SEARCH_ROOT=%s\n' \
    "$DASH_PORT" "$(openssl rand -hex 12)" "$PREFIX" > "$ENV_FILE"
fi
chown root:"$TRADER" "$ENV_FILE"
chmod 640 "$ENV_FILE"
cat > /etc/systemd/system/sgea-dashboard.service <<EOF
[Unit]
Description=Dashboard SmartGoldEA
After=network-online.target
Wants=network-online.target

[Service]
User=$TRADER
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/python3 $DASH_DIR/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable sgea-dashboard >/dev/null 2>&1
systemctl restart sgea-dashboard

# Firewall: Ubuntu di banyak penyedia VPS sudah mengaktifkan ufw
UFW_STATUS="$(ufw status 2>/dev/null || true)"
case "$UFW_STATUS" in
  *"Status: active"*)
    ufw allow 3389/tcp >/dev/null
    ufw allow "$DASH_PORT"/tcp >/dev/null
    echo "ufw: port 3389 dan $DASH_PORT dibuka."
    ;;
esac

# ---------------------------------------------------------------------
IP="$(hostname -I | awk '{print $1}')"
TOKEN="$(grep '^SGEA_TOKEN=' "$ENV_FILE" | cut -d= -f2)"
{
  echo "=========== SmartGoldEA VPS ==========="
  echo "Remote Desktop : $IP (port 3389)"
  echo "User           : $TRADER"
  if [ -n "$NEW_PASS" ]; then
    echo "Password       : $NEW_PASS"
  else
    echo "Password       : (tidak diubah; ganti dengan: passwd $TRADER)"
  fi
  echo "Dashboard      : http://$IP:$DASH_PORT/?key=$TOKEN"
  echo "MT5 terpasang  : $([ "$MT5_OK" -eq 1 ] && echo ya || echo 'belum, pakai ikon Install di desktop')"
  echo "======================================="
} > "$INFO"
chmod 600 "$INFO"

say "SELESAI"
cat "$INFO"
cat <<'EOF'

Langkah berikutnya (cukup dari Termux):
 1. Ketik:  sgea login
    Isi nomor login, server, dan password trading akun Exness.
    MT5 berjalan tanpa layar, login, dan memasang SmartGoldEA otomatis.
 2. Buka alamat Dashboard di browser HP.
 3. Cek kapan saja dengan:  sgea status   (log: sgea log)

Remote Desktop (user dan password di atas) hanya cadangan, bila ingin
melihat tampilan MT5. Jalankan "sgea stop" dulu sebelum membuka MT5 di sana.

Ringkasan ini bisa dilihat lagi dengan: cat /root/sgea-info.txt
EOF
