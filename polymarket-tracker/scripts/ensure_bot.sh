#!/usr/bin/env bash
# Start pmbot paper trading in the background unless it is already running.
# On a fresh machine it first collects history and trains the model, and it
# restores the journal from data/export if one was saved there.
# Usage (from anywhere): polymarket-tracker/scripts/ensure_bot.sh [extra "pmbot paper" options]
# Cron example (every 5 minutes): */5 * * * * /path/to/polymarket-tracker/scripts/ensure_bot.sh
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data
PID_FILE=data/paper.pid
if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "bot berjalan (pid $(cat "$PID_FILE"))"
  exit 0
fi
if [ ! -f data/model.json ]; then
  echo "model belum ada: mengumpulkan data dan melatih (±10 menit)..."
  python3 -m pmbot collect --days 3 --no-trades
  python3 -m pmbot train
fi
if [ -f data/export/orders.json ]; then
  python3 -m pmbot --db data/paper.db restore --dir data/export || true
fi
# setsid detaches from the terminal where available (not always installed on Termux)
DETACH=""
command -v setsid >/dev/null 2>&1 && DETACH=setsid
$DETACH nohup python3 -u -m pmbot --db data/paper.db paper "$@" >> data/paper.log 2>&1 < /dev/null &
echo $! > "$PID_FILE"
echo "bot dijalankan (pid $!)"
