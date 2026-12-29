#!/usr/bin/env bash
# Pasang bot sebagai layanan systemd (Ubuntu 24.04). Aman dijalankan ulang.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
DIR=$PWD
[ "$(id -u)" = 0 ] || { echo "Jalankan sebagai root"; exit 1; }

apt-get update -qq
apt-get install -y -qq python3-venv tzdata >/dev/null
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
# Pembaruan ke simulasi $100: ganti angka bawaan lama, sekali saja. Angka yang
# sudah Anda ubah sendiri tidak disentuh.
if grep -q '^PAPER_BALANCE=1000$' .env; then
  sed -i 's/^PAPER_BALANCE=1000$/PAPER_BALANCE=100/; s/^MIN_EDGE=0.02$/MIN_EDGE=0.01/; s/^DOUBT=1$/DOUBT=0/' .env
  echo "Pengaturan: saldo simulasi sekarang \$100"
fi
chmod 600 .env
[ ! -f /root/kalshi.key ] || chmod 600 /root/kalshi.key
timedatectl set-ntp true || true   # tanda tangan API butuh jam akurat

cat > /etc/systemd/system/kbot.service <<EOF
[Unit]
Description=Bot Kalshi 15 dan 5 menit
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m kbot run
Restart=always
RestartSec=10
MemoryMax=300M

[Install]
WantedBy=multi-user.target
EOF

cat > /usr/local/bin/kbot <<EOF
#!/usr/bin/env bash
cd "$DIR"
case "\${1:-pantau}" in
  mulai) systemctl start kbot ;;
  henti) systemctl stop kbot; echo "Bot berhenti" ;;
  ulang) systemctl restart kbot; echo "Bot dimuat ulang" ;;
  perbarui) git pull --ff-only && exec ./install.sh ;;
  log)   journalctl -u kbot -n 50 -f ;;
  *)     exec .venv/bin/python -m kbot "\${@:-pantau}" ;;
esac
EOF
chmod +x /usr/local/bin/kbot
PORT=$(sed -n 's/^WEB_PORT=\([0-9]*\).*/\1/p' .env)
PORT=${PORT:-8088}
if [ "$PORT" != 0 ] && command -v ufw >/dev/null && ufw status | grep -q "^Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null && echo "Firewall: port $PORT dibuka untuk website"
fi
systemctl daemon-reload
systemctl enable -q kbot
systemctl restart kbot
.venv/bin/python -m kbot cek || echo "! Cek koneksi gagal; lihat: kbot log"
echo
.venv/bin/python -m kbot web
echo "Dasbor terminal: kbot   Alamat website: kbot web"
