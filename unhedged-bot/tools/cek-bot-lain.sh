#!/usr/bin/env bash
# Cek apakah ada bot/program lain yang berjalan di VPS ini selain bot unhedged.
# HANYA MEMBACA: tidak menghentikan, mengubah, atau menghapus apa pun.
# Teks panjang yang mirip token/API key di baris perintah disensor menjadi ***.
#   bash tools/cek-bot-lain.sh
set -u
BOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
mask() { sed -E 's/[A-Za-z0-9_:+\/=.-]{32,}/***/g' | cut -c1-220; }
hr() { printf '\n== %s ==\n' "$1"; }

hr "1. Program yang sedang berjalan (node/python/dll)"
PM2PIDS=" $( (pm2 jlist 2>/dev/null || true) | grep -o '"pid":[0-9]*' | cut -d: -f2 | tr '\n' ' ') "
found=0
for p in $(ps -eo pid=,comm= | awk '$2 ~ /^(node|nodejs|python[0-9.]*|bun|deno|java|php|ruby|npm|npx|tsx|ts-node|go|cargo)$/ {print $1}'); do
  [ "$p" = "$$" ] && continue
  cmd="$(tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null | mask)"
  cwd="$(readlink /proc/$p/cwd 2>/dev/null)"
  tag=""
  case "$PM2PIDS" in *" $p "*) tag=" [app pm2]" ;; esac
  case "$cmd" in *PM2*God*) tag=" [pm2 daemon]" ;; esac
  printf -- '- pid %s%s | user %s | sudah jalan %s | folder %s\n    %s\n' "$p" "$tag" "$(ps -o user= -p "$p" | tr -d ' ')" "$(ps -o etime= -p "$p" | tr -d ' ')" "${cwd:-?}" "$cmd"
  found=1
done
[ $found = 0 ] && echo "(tidak ada)"

hr "2. Daftar pm2 (semua user)"
pm2 ls 2>/dev/null | sed -n '1,40p' || echo "(pm2 tidak ada)"
for d in /home/*/.pm2; do [ -d "$d" ] && echo "pm2 milik user lain ditemukan: $d"; done

hr "3. Layanan systemd yang berjalan (selain layanan bawaan sistem)"
systemctl list-units --type=service --state=running --no-legend --plain 2>/dev/null | awk '{print $1}' |
  grep -vE '^(systemd-|dbus|ssh|cron|rsyslog|snapd|getty|serial-getty|polkit|udisks2|unattended-upgrades|networkd-dispatcher|ModemManager|multipathd|qemu-guest-agent|chrony|ntp|irqbalance|packagekit|user@|accounts-daemon|atd|fwupd|upower|thermald|containerd|lvm2|rpcbind|fail2ban|ufw|cloud-|haveged|apport|vultr|getty)' |
  while read -r u; do
    printf -- '- %s\n    %s\n' "$u" "$(systemctl show -p ExecStart --value "$u" 2>/dev/null | head -1 | mask)"
  done

hr "4. Jadwal otomatis (cron)"
echo "-- crontab root:"; (crontab -l 2>/dev/null | grep -vE '^\s*(#|$)' | mask) || true
echo "-- /etc/cron.d:"; ls /etc/cron.d 2>/dev/null | grep -vE '^(e2scrub_all|popularity-contest|\.placeholder|sysstat)$' || true
echo "-- crontab user lain:"; ls /var/spool/cron/crontabs 2>/dev/null | grep -v '^root$' || true

hr "5. Docker, screen, tmux"
if command -v docker >/dev/null 2>&1; then docker ps --format '- docker {{.Names}} | {{.Image}} | {{.Status}}' 2>/dev/null; else echo "(docker tidak terpasang)"; fi
screen -ls 2>/dev/null | grep -E '^\s+[0-9]+\.' || echo "(tidak ada sesi screen)"
tmux ls 2>/dev/null || echo "(tidak ada sesi tmux)"

hr "6. Koneksi aktif ke Unhedged & Telegram (program mana)"
for h in api.unhedged.gg market-gateway.unhedged.gg api.telegram.org; do
  for ip in $(getent ahosts "$h" 2>/dev/null | awk '{print $1}' | sort -u); do
    ss -tnpH state established 2>/dev/null | grep -F "$ip" | grep -o 'users:(([^)]*))' | sed "s/^/$h  /"
  done
done | sort | uniq -c | sed 's/^/  /'

hr "7. Kode lain di VPS yang memakai Unhedged (di luar $BOT_DIR)"
timeout 120 grep -rIl --exclude-dir={node_modules,.git,.cache,.npm,.pm2,.local,.vscode-server,.claude,snap} \
  -e 'api.unhedged.gg' -e 'market-gateway.unhedged' -e 'unhedged.gg/api' -e 'PERINGATAN BOT' -e 'subscribe failed' \
  /root /home /opt /srv /var/www /usr/local/bin /tmp 2>/dev/null | grep -v "^$BOT_DIR/" | head -30 || true
echo "(selesai mencari)"

hr "8. Login SSH terakhir & kunci SSH yang diizinkan"
last -n 12 -a 2>/dev/null | grep -vE '^(wtmp|$)' || true
if [ -f /root/.ssh/authorized_keys ]; then
  echo "-- kunci SSH root ($(grep -cvE '^\s*(#|$)' /root/.ssh/authorized_keys) kunci, hanya nama/komentar):"
  grep -vE '^\s*(#|$)' /root/.ssh/authorized_keys | awk '{print "  - " $NF}'
fi

hr "SELESAI"
echo "Bot kita: app pm2 unhedged-bot, unhedged-bot-akun2/3/4, unhedged-summary (folder $BOT_DIR)."
echo "Apa pun selain itu di bagian 1, 3, 4, 5, 6, atau 7 adalah program lain."
