#!/usr/bin/env bash
# Keep "pmbot serve" (paper-trading bot + website) running, restarting it if it stops.
# Made for a phone (Termux) or any machine without systemd.
#   scripts/run_forever.sh                 -> website at http://localhost:8787
#   scripts/run_forever.sh --port 9000     -> any extra "pmbot serve" options
# Stop it with: pkill -f run_forever.sh; pkill -f "pmbot --db data/paper.db"
set -u
cd "$(dirname "$0")/.."
mkdir -p data
# Android: keep the CPU awake while Termux runs in the background.
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock
if [ ! -f data/model.json ]; then
  echo "Model belum ada: mengunduh 3 hari riwayat (±30 MB) dan melatih model..."
  python3 -m pmbot collect --days 3 --no-trades && python3 -m pmbot train || exit 1
fi
PORT=8787
prev=""
for a in "$@"; do [ "$prev" = "--port" ] && PORT="$a"; prev="$a"; done
echo "Bot + website berjalan. Buka http://localhost:$PORT di browser HP. Log: data/paper.log"
while true; do
  # On a phone: refresh prices every 10 s outside the trading window to save data (override with --idle-refresh 2 --quotes-every 2)
  python3 -u -m pmbot --db data/paper.db serve --idle-refresh 10 --quotes-every 10 "$@" >> data/paper.log 2>&1
  echo "$(date -u '+%F %T') serve berhenti (kode $?), mulai ulang dalam 10 detik" >> data/paper.log
  sleep 10
done
