#!/usr/bin/env bash
# Start paper trading over from the bankroll with an empty journal.
# The old journal is kept (moved to data/archive/), nothing is deleted.
#   bash polymarket-tracker/scripts/reset_paper.sh
set -euo pipefail
cd "$(dirname "$0")/.."

managed=""
if command -v systemctl > /dev/null 2>&1 && systemctl is-active --quiet pmbot 2> /dev/null; then
  echo "==> Menghentikan layanan pmbot"
  systemctl stop pmbot
  managed=1
elif pgrep -f "pmbot --db data/paper.db" > /dev/null 2>&1; then
  echo "Bot masih berjalan di luar systemd. Hentikan dulu:"
  echo "  pkill -f run_forever.sh; pkill -f 'pmbot --db data/paper.db'"
  exit 1
fi

stamp="$(date -u +%Y%m%d-%H%M%S)"
mkdir -p data/archive
moved=0
for f in data/paper.db data/paper.db-wal data/paper.db-shm; do
  if [ -e "$f" ]; then
    mv "$f" "data/archive/$(basename "$f" | sed "s/^paper/paper-$stamp/")"
    moved=1
  fi
done
if [ "$moved" = 1 ]; then
  echo "==> Jurnal lama disimpan di data/archive/paper-$stamp.db"
else
  echo "==> Tidak ada jurnal lama"
fi

if [ -n "$managed" ]; then
  systemctl start pmbot
  echo "==> pmbot berjalan lagi dengan jurnal baru"
fi
echo "Selesai. Paper trading mulai lagi dari modal awal."
