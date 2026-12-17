#!/usr/bin/env bash
# Amankan SSH di VPS: login hanya dengan kunci SSH (password dimatikan) + firewall.
# Jalankan HANYA setelah kamu berhasil login dari Termux memakai kunci SSH
# (tanpa diminta password). Jalankan sebagai root:
#   bash ~/Airdrop/scripts/harden_ssh.sh
set -euo pipefail

green=$'\033[1;32m' yellow=$'\033[1;33m' red=$'\033[1;31m' off=$'\033[0m'
die() { printf '%s✗ %s%s\n' "$red" "$*" "$off" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Jalankan sebagai root."
keys=/root/.ssh/authorized_keys
if ! grep -qE '^(ssh-(ed25519|rsa)|ecdsa-sha2-|sk-)' "$keys" 2>/dev/null; then
  die "BATAL: belum ada kunci SSH di $keys. Pasang dulu dari Termux (lihat PANDUAN_VPS_TERMUX.md), lalu coba login tanpa password."
fi

conf=/etc/ssh/sshd_config.d/00-probbot-hardening.conf
cat > "$conf" <<'EOF'
# Dibuat oleh scripts/harden_ssh.sh: hanya izinkan login dengan kunci SSH.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
if ! sshd -t; then
  rm -f "$conf"
  die "Konfigurasi SSH tidak valid, perubahan dibatalkan."
fi
systemctl restart ssh 2>/dev/null || service ssh restart

if command -v ufw >/dev/null; then
  ufw allow OpenSSH >/dev/null
  ufw --force enable >/dev/null
  echo "Firewall aktif (hanya SSH yang dibuka)."
fi

printf '%s✓ Login password dimatikan. Sekarang hanya kunci SSH yang bisa masuk.%s\n' "$green" "$off"
printf '%sJANGAN tutup sesi ini dulu: buka sesi Termux baru dan pastikan "ssh polybot" masih bisa masuk.%s\n' "$yellow" "$off"
printf 'Kalau gagal, hapus %s di sesi ini lalu: systemctl restart ssh\n' "$conf"
