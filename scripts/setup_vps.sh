#!/usr/bin/env bash
# Pasang probbot di VPS Ubuntu 22.04/24.04. Jalankan sebagai root:
#   command -v git >/dev/null || (apt-get update && apt-get install -y git)
#   git clone -b claude/hopeful-goldberg-eb0c0y https://github.com/ricko130911/Airdrop.git
#   bash Airdrop/scripts/setup_vps.sh
# Aman dijalankan ulang (misalnya setelah update). Panduan lengkap: PANDUAN_VPS_TERMUX.md
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
BIN_DIR="${BIN_DIR:-/usr/local/bin}"

cyan=$'\033[1;36m' green=$'\033[1;32m' yellow=$'\033[1;33m' red=$'\033[1;31m' off=$'\033[0m'
step() { printf '\n%s▶ %s%s\n' "$cyan" "$*" "$off"; }
ok()   { printf '%s✓ %s%s\n' "$green" "$*" "$off"; }
die()  { printf '%s✗ %s%s\n' "$red" "$*" "$off" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Jalankan sebagai root (login dengan: ssh root@IP-VPS)."
command -v apt-get >/dev/null || die "Skrip ini untuk Ubuntu/Debian (butuh apt-get)."

# A fresh Ubuntu VPS runs automatic updates in its first minutes: wait instead of failing on the apt lock.
wait_for_apt() {
  local waited=0
  while pgrep -x 'apt|apt-get|dpkg|unattended-upgr' >/dev/null; do
    if [ "$waited" -eq 0 ]; then printf '  Ubuntu sedang update otomatis, menunggu selesai...\n'; fi
    if [ "$waited" -ge 600 ]; then break; fi
    sleep 5
    waited=$((waited + 5))
  done
}

if [ "${SKIP_APT:-0}" != 1 ]; then
  step "Memasang paket sistem (python3-venv, git)..."
  # needrestart on Ubuntu 22.04+ would otherwise stop at a full-screen prompt
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
  wait_for_apt
  apt-get -o DPkg::Lock::Timeout=300 update -qq
  apt-get -o DPkg::Lock::Timeout=300 install -y -qq python3 python3-venv python3-pip git ca-certificates >/dev/null
  ok "Paket sistem siap."
fi

mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
if [ "${SKIP_SWAP:-0}" != 1 ] && [ "$mem_kb" -lt 2000000 ] && [ -z "$(swapon --show --noheadings)" ]; then
  step "RAM kecil (${mem_kb} kB): membuat swap 2 GB agar tidak kehabisan memori..."
  fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  ok "Swap aktif."
fi

step "Menyiapkan Python (virtualenv + dependensi, 1-3 menit)..."
python3 -m venv "$REPO_DIR/.venv"
"$REPO_DIR/.venv/bin/pip" install -q --upgrade pip
"$REPO_DIR/.venv/bin/pip" install -q -r "$REPO_DIR/requirements.txt"
ok "Dependensi terpasang."

step "Menjalankan tes..."
(cd "$REPO_DIR" && .venv/bin/python -m pytest -q -p no:cacheprovider) \
  || die "Ada tes yang gagal. Kirim pesan error di atas ke Claude."
ok "Semua tes lolos."

step "Memasang perintah 'probbot'..."
chmod +x "$REPO_DIR/scripts/probbot" "$REPO_DIR"/scripts/*.sh
ln -sf "$REPO_DIR/scripts/probbot" "$BIN_DIR/probbot"
ok "Perintah tersedia: probbot"

printf '\n%s╔══════════════════════════════════╗\n' "$green"
printf '║   probbot siap dipakai!          ║\n'
printf '╚══════════════════════════════════╝%s\n' "$off"
cat <<EOF
  probbot          buka menu
  probbot demo     cek mesin (data sintetis)
  probbot jalan    unduh data + backtest di latar belakang
  probbot pantau   dashboard live
  probbot hasil    lihat hasil backtest
Dari Termux: buat perintah 'bot' (PANDUAN_VPS_TERMUX.md, langkah 5).
${yellow}Belum ganti password root? Ketik: passwd${off}
EOF
