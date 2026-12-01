#!/usr/bin/env bash
# One-shot setup of the read-only POLY//LAB recorder + dashboard on a fresh Ubuntu VPS.
#
#   apt update && apt install -y git
#   git clone -b ccr-ab07a9a8-733hdf https://github.com/ricko130911/airdrop.git ~/airdrop
#   bash ~/airdrop/polymarket-arb/scripts/setup-vps.sh
#
# Safe to run again (it skips what is already done). It never asks for a wallet or private
# key: the recorder is read-only and cannot place orders.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# (|| true: no WEB_PORT line in .env must not abort the script under set -e/pipefail)
PORT="$( (grep -s '^WEB_PORT=' "$APP_DIR/.env" || true) | cut -d= -f2 | tr -d '[:space:]')"
PORT="${PORT:-${WEB_PORT:-8080}}"
step() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "Jalankan sebagai root."; exit 1; }

step "1/7 Swap 2 GB (supaya build tidak kehabisan RAM)"
if ! swapon --show | grep -q /swapfile; then
  [ -f /swapfile ] || fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
free -m | sed -n '1,3p'

step "2/7 Paket sistem"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y build-essential pkg-config git curl ca-certificates ufw

step "3/7 Rust"
if ! command -v cargo >/dev/null 2>&1 && [ ! -x "$HOME/.cargo/bin/cargo" ]; then
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
fi
# shellcheck disable=SC1091
source "$HOME/.cargo/env"
cargo --version

step "4/7 Build (bisa 10-30 menit di VPS 1 vCPU, biarkan saja)"
cd "$APP_DIR"
# The recorder does not need fat LTO: thin LTO builds faster with far less RAM.
CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8 cargo build --release
ls -lh target/release/polymarket-arb

step "5/7 Node.js + pm2"
if ! command -v pm2 >/dev/null 2>&1; then
  if ! command -v npm >/dev/null 2>&1; then
    apt-get install -y nodejs npm
  fi
  npm install -g pm2
fi
pm2 --version

step "6/7 Password dashboard + firewall"
if ! grep -q '^WEB_PASSWORD=.\+' .env 2>/dev/null; then
  while true; do
    read -r -s -p "Buat password dashboard (min 8 karakter, JANGAN password VPS): " PW; echo
    read -r -s -p "Ulangi password: " PW2; echo
    [ "${#PW}" -ge 8 ] && [ "$PW" = "$PW2" ] && break
    echo "Password tidak cocok atau terlalu pendek, coba lagi."
  done
  printf 'WEB_PASSWORD=%s\n' "$PW" > .env
fi
chmod 600 .env
ufw allow 22/tcp >/dev/null      # keep SSH reachable
ufw allow "${PORT}/tcp" >/dev/null

step "7/7 Jalankan dengan pm2"
# delete + start (not restart) so changed .env settings are always picked up cleanly
pm2 delete poly-lab >/dev/null 2>&1 || true
pm2 start ecosystem.config.js
pm2 save
pm2 startup systemd -u root --hp /root >/dev/null 2>&1 || true
sleep 3
pm2 ls

IP="$(curl -4 -s --max-time 5 https://api.ipify.org || true)"
[ -n "$IP" ] || IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -n "$IP" ] || IP="IP-VPS"
printf '\n\033[1;32mSelesai.\033[0m Buka di browser: \033[1mhttp://%s:%s\033[0m  (login: admin + password dashboard)\n' "$IP" "$PORT"
echo "Log: pm2 logs poly-lab   |   Monitor: pm2 monit   |   Stop: pm2 stop poly-lab && pm2 save"
