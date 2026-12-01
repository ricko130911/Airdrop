#!/usr/bin/env bash
# Install pmbot (paper trading) and its dashboard website as always-on services
# on a Debian/Ubuntu VPS. Run as root; safe to run again (it updates in place).
#
#   bash polymarket-tracker/scripts/install_vps.sh          # dashboard on port 8787 (or the next free one)
#   bash polymarket-tracker/scripts/install_vps.sh 9000     # another port
#
# What it sets up:
#   pmbot.service         bot + website, restarts on failure and at boot
#   pmbot-retrain.timer   daily: fetch the latest markets, retrain, restart the bot
set -euo pipefail

REQUESTED_PORT="${1:-}"
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
cd "$APP_DIR"

echo "==> Memasang Python 3 dan numpy"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-numpy ca-certificates > /dev/null
python3 -c "import numpy" || { echo "numpy gagal dipasang"; exit 1; }

mkdir -p data

# Pick the port: the one given, else the one used last time, else 8787. Never take a port
# another program already listens on (with no port given, move to the next free one).
port_free() {
  python3 -c "import socket,sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('0.0.0.0', int(sys.argv[1]))); s.close()" "$1" 2> /dev/null
}
systemctl stop pmbot.service 2> /dev/null || true  # free our own port when re-installing
if [ -n "$REQUESTED_PORT" ]; then
  PORT="$REQUESTED_PORT"
  if ! port_free "$PORT"; then
    echo "Port $PORT sudah dipakai program lain. Jalankan lagi dengan port lain, misalnya: bash $0 9123"
    exit 1
  fi
else
  PORT="$(cat data/web_port 2> /dev/null || echo 8787)"
  start="$PORT"
  while ! port_free "$PORT"; do
    PORT=$((PORT + 1))
    if [ "$PORT" -gt $((start + 50)) ]; then
      echo "Tidak menemukan port kosong di $start-$((start + 50))"
      exit 1
    fi
  done
  if [ "$PORT" != "$start" ]; then
    echo "==> Port $start sudah dipakai, memakai port $PORT"
  fi
fi
echo "$PORT" > data/web_port
TOKEN_FILE=data/web_token
if [ ! -s "$TOKEN_FILE" ]; then
  python3 -c "import secrets; print(secrets.token_urlsafe(12))" > "$TOKEN_FILE"
fi
chmod 600 "$TOKEN_FILE"
TOKEN="$(cat "$TOKEN_FILE")"

if [ ! -f data/model.json ]; then
  echo "==> Mengunduh 3 hari riwayat pasar dan melatih model (sekitar 3-5 menit)"
  python3 -m pmbot collect --days 3 --no-trades
  python3 -m pmbot train
fi

echo "==> Memasang layanan systemd"
cat > "$UNIT_DIR/pmbot.service" <<EOF
[Unit]
Description=pmbot paper trading + dashboard website
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$APP_DIR
ExecStart=/usr/bin/python3 -u -m pmbot --db data/paper.db serve --host 0.0.0.0 --port $PORT --token $TOKEN
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

cat > "$UNIT_DIR/pmbot-retrain.service" <<EOF
[Unit]
Description=Retrain the pmbot model on the latest markets

[Service]
Type=oneshot
WorkingDirectory=$APP_DIR
ExecStart=/bin/sh -c 'python3 -m pmbot collect --days 2 --no-trades && python3 -m pmbot train && systemctl restart pmbot'
EOF

cat > "$UNIT_DIR/pmbot-retrain.timer" <<EOF
[Unit]
Description=Retrain pmbot every day

[Timer]
OnCalendar=*-*-* 03:17:00
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable pmbot.service pmbot-retrain.timer > /dev/null 2>&1
systemctl restart pmbot.service
systemctl start pmbot-retrain.timer

if command -v ufw > /dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" > /dev/null
  echo "==> Firewall (ufw): port $PORT dibuka"
fi

echo "==> Menunggu website menyala"
ok=""
for _ in $(seq 1 30); do
  if python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:$PORT/api/data?token=$TOKEN', timeout=3)" 2> /dev/null; then
    ok=1
    break
  fi
  sleep 1
done

IP="$(hostname -I 2> /dev/null | awk '{print $1}')"
echo
if [ -n "$ok" ]; then
  echo "SELESAI. Bot dan dashboard berjalan."
else
  echo "Layanan dipasang, tapi website belum menjawab. Cek: journalctl -u pmbot -n 50"
fi
echo
echo "  Dashboard : http://${IP:-IP-VPS}:$PORT/?token=$TOKEN"
echo "  (Jika tidak bisa dibuka, izinkan port $PORT/TCP di firewall panel penyedia VPS.)"
echo "  Status    : systemctl status pmbot"
echo "  Log       : journalctl -u pmbot -f"
echo "  Berhenti  : systemctl disable --now pmbot pmbot-retrain.timer"
echo
echo "Simpan link dashboard di atas; token-nya juga ada di $APP_DIR/$TOKEN_FILE"
