#!/usr/bin/env bash
# =====================================================================
# sgea: perintah pengelola SmartGoldEA di VPS, untuk dipakai dari
# Termux/SSH tanpa Remote Desktop. Dipasang oleh setup-mt5.sh ke
# /usr/local/bin/sgea. Jalankan sebagai root.
#
#   sgea login    login akun MT5 dan jalankan EA otomatis (MT5 tanpa layar)
#   sgea status   ringkasan MT5, akun, bot, dan link dashboard
#   sgea riwayat  jam & harga masuk/tutup tiap trade bot (20 terakhir)
#   sgea log      log terbaru MT5 dan EA
#   sgea restart  jalankan ulang MT5
#   sgea stop     hentikan MT5 (misalnya untuk membukanya lewat Remote Desktop)
#   sgea update   ambil versi terbaru EA, dashboard, dan perintah ini
#   sgea backtest uji pengaturan bot di data histori (Strategy Tester MT5, latar belakang)
# =====================================================================
set -euo pipefail

REPO_SLUG="ricko130911/Airdrop"
REPO_BRANCH="claude/serene-noether-lo9r7m"
DEFAULT_RAW="https://raw.githubusercontent.com/$REPO_SLUG/$REPO_BRANCH/exness-bot"
REPO_RAW="${REPO_RAW:-$DEFAULT_RAW}"
TRADER="${TRADER:-trader}"
HOME_T="${HOME_T:-/home/$TRADER}"
PREFIX="$HOME_T/.mt5"
MT5_DIR="$PREFIX/drive_c/Program Files/MetaTrader 5"
EXP_DIR="$MT5_DIR/MQL5/Experts"
INI_DIR="$PREFIX/drive_c/sgea"
INI="$INI_DIR/login.ini"
RUNNER="$HOME_T/run-mt5-headless.sh"
UNIT=/etc/systemd/system/sgea-mt5.service
ENV_FILE=/etc/sgea-dashboard.env
DASH_DIR=/opt/sgea-dashboard
COMMON_DIR="$PREFIX/drive_c/users/$TRADER/AppData/Roaming/MetaQuotes/Terminal/Common/Files"
STATUS_FILE="$COMMON_DIR/sgea_status.json"
# Backtest: salinan MT5 terpisah (C:\sgea\tester) supaya MT5 live tetap berjalan
BT_DIR="$INI_DIR/tester"
BT_JOB="$BT_DIR/sgea_job"
BT_RUNNER="$HOME_T/run-mt5-backtest.sh"
BT_UNIT=/etc/systemd/system/sgea-backtest.service
# Preset backtest: nama|keterangan|input yang diubah dari pengaturan EA sekarang
# ("$5-12" di keterangan memang teks biasa, bukan variabel)
# shellcheck disable=SC2016
BT_PRESETS='sekarang|pengaturan EA sekarang (pembanding)|
sl_lebar|SL = TP 1x ATR M15 ($5-12), posisi boleh ditahan 2 jam|InpTakeProfitATR=1.0 InpTPMinPrice=5 InpTPMaxPrice=12 InpMaxHoldMinutes=120
tanpa_be|tanpa break-even di 0.6R|InpUseBreakEven=false
tp_tetap|TP tetap di 1R, tanpa runner|InpExitMode=1
tanpa_skor|mesin Skor dimatikan|InpUseScore=false
pullback|hanya mesin Pullback M15|InpUseScore=false InpUseMomentum=false InpUseAI=false InpRangeMode=3
london|entry hanya jam London 07-12 GMT (14-19 WIB)|InpSession=2 InpTradeStartHour=7 InpTradeEndHour=12'

ok()   { printf '\033[1;32m[ok]\033[0m %s\n' "$*"; }
info() { printf '\033[1;35m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }
as_trader() {
  runuser -u "$TRADER" -- env HOME="$HOME_T" USER="$TRADER" WINEPREFIX="$PREFIX" \
    WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" "$@"
}
need_root() { [ "$(id -u)" -eq 0 ] || die "Jalankan sebagai root."; }
need_mt5()  { [ -f "$MT5_DIR/terminal64.exe" ] || die "MT5 belum terpasang. Jalankan dulu: bash setup-mt5.sh"; }

# File log terbaru di sebuah folder (log MT5 berformat UTF-16)
latest_log() {
  local f newest=""
  for f in "$1"/*.log; do
    [ -e "$f" ] || continue
    if [ -z "$newest" ] || [ "$f" -nt "$newest" ]; then newest="$f"; fi
  done
  printf '%s' "$newest"
}
log_text() {
  if [ -n "${1:-}" ] && [ -f "$1" ]; then
    iconv -f UTF-16LE -t UTF-8 "$1" 2>/dev/null | sed -e '1s/^\xEF\xBB\xBF//' -e 's/\r$//' || true
  fi
}
status_file() {
  if [ -f "$STATUS_FILE" ]; then printf '%s' "$STATUS_FILE"
  else find "$PREFIX" -name sgea_status.json -print -quit 2>/dev/null || true
  fi
}

# MT5 tanpa layar sebagai service systemd: jalan otomatis 24 jam, juga setelah VPS restart
ensure_service() {
  cat > "$RUNNER" <<'EOF'
#!/bin/bash
# Dijalankan oleh sgea-mt5.service: MT5 tanpa layar, login dan EA dari C:\sgea\login.ini
export WINEPREFIX="$HOME/.mt5" WINEDEBUG=-all
cd "$WINEPREFIX/drive_c/Program Files/MetaTrader 5" || exit 1
exec xvfb-run -a -s "-screen 0 1280x800x24" wine terminal64.exe /portable '/config:C:\sgea\login.ini'
EOF
  chmod 755 "$RUNNER"
  chown "$TRADER:$TRADER" "$RUNNER"
  cat > "$UNIT" <<EOF
[Unit]
Description=MetaTrader 5 tanpa layar (SmartGoldEA)
After=network-online.target
Wants=network-online.target

[Service]
User=$TRADER
Environment=HOME=$HOME_T
ExecStart=$RUNNER
Restart=always
RestartSec=20
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
}

stop_mt5() {
  if systemctl is-active --quiet sgea-backtest 2>/dev/null; then
    systemctl stop sgea-backtest 2>/dev/null || true
    warn "Backtest yang sedang berjalan ikut dihentikan (jalankan lagi nanti: sgea backtest)."
  fi
  systemctl stop sgea-mt5 2>/dev/null || true
  as_trader wineserver -k >/dev/null 2>&1 || true # juga MT5 yang dibuka lewat Remote Desktop
  sleep 2
}

# raw.githubusercontent menyimpan cache nama branch sampai 5 menit. Ambil dari commit terbaru
# (lewat API GitHub) supaya update langsung mendapat versi yang baru di-push.
latest_raw() {
  local sha=""
  if [ "$REPO_RAW" = "$DEFAULT_RAW" ]; then
    sha=$(wget -qO- "https://api.github.com/repos/$REPO_SLUG/commits/$REPO_BRANCH" 2>/dev/null \
      | grep -m1 -oE '"sha": *"[0-9a-f]{40}"' | grep -oE '[0-9a-f]{40}' || true)
  fi
  if [ -n "$sha" ]; then printf 'https://raw.githubusercontent.com/%s/%s/exness-bot' "$REPO_SLUG" "$sha"
  else printf '%s' "$REPO_RAW"; fi
}

# Nama file MetaEditor beda huruf besar-kecilnya antar versi MT5 (metaeditor64.exe / MetaEditor64.exe)
metaeditor_exe() { find "$MT5_DIR" -maxdepth 1 -type f -iname 'metaeditor64.exe' -print -quit 2>/dev/null || true; }

restore_ex5() {
  local ex5="$EXP_DIR/SmartGoldEA.ex5"
  if [ -f "$ex5.bak" ]; then
    mv -f "$ex5.bak" "$ex5"
    warn "EA versi sebelumnya dipakai lagi, jadi bot tetap berjalan."
  fi
}

# Log MetaEditor bisa UTF-16 atau UTF-8: buang byte NUL, CR, dan BOM supaya bisa di-grep
plain_text() {
  [ -f "$1" ] || return 0
  tr -d '\000\r' < "$1" | LC_ALL=C sed -e '1s/^\xEF\xBB\xBF//' -e '1s/^\xFF\xFE//' || true
}

# Hasil: 0 = berhasil, 1 = kode error (EA lama dipulihkan), 2 = MT5 yang akan meng-compile saat start
compile_ea() {
  local ex5="$EXP_DIR/SmartGoldEA.ex5" clog="$EXP_DIR/SmartGoldEA.log" me rc=0 t0
  me=$(metaeditor_exe)
  # Simpan EA lama: kalau versi baru gagal di-compile, bot tetap jalan dengan versi lama
  if [ -f "$ex5" ]; then mv -f "$ex5" "$ex5.bak"; fi
  if [ -z "$me" ]; then
    warn "MetaEditor tidak ditemukan, EA akan di-compile oleh MT5 saat dijalankan."
    return 2
  fi
  info "Meng-compile EA dengan MetaEditor (maksimal 3 menit)..."
  rm -f "$clog"
  t0=$SECONDS
  as_trader timeout 180 xvfb-run -a wine "$me" \
    '/compile:C:\Program Files\MetaTrader 5\MQL5\Experts\SmartGoldEA.mq5' \
    '/inc:C:\Program Files\MetaTrader 5\MQL5' /log >/dev/null 2>&1 || rc=$?
  as_trader wineserver -k >/dev/null 2>&1 || true # jangan tinggalkan MetaEditor yang macet
  if [ -f "$ex5" ]; then rm -f "$ex5.bak"; ok "EA berhasil di-compile."; return 0; fi
  if plain_text "$clog" | grep -qiE ": error|[1-9][0-9]* errors?"; then
    warn "Compile gagal karena error di kode. Kirim ringkasan ini untuk diperbaiki:"
    plain_text "$clog" | grep -iE "error|result" | tail -n 15 || true
    restore_ex5
    return 1
  fi
  warn "MetaEditor tidak menghasilkan EA (kode keluar $rc, $((SECONDS - t0)) detik, log $( [ -f "$clog" ] && echo ada || echo tidak ada))."
  plain_text "$clog" | tail -n 5
  warn "EA akan di-compile oleh MT5 saat dijalankan."
  return 2
}

# Tanpa MetaEditor: MT5 meng-compile sendiri EA yang .ex5-nya belum ada saat chart dibuka
wait_terminal_compile() {
  local ex5="$EXP_DIR/SmartGoldEA.ex5"
  info "Menunggu MT5 meng-compile EA (maksimal 2 menit)..."
  for _ in $(seq 1 40); do
    if [ -f "$ex5" ]; then rm -f "$ex5.bak"; ok "EA berhasil di-compile oleh MT5."; return 0; fi
    sleep 3
  done
  warn "MT5 belum meng-compile EA dalam 2 menit. Baris log MT5 yang terkait:"
  log_text "$(latest_log "$MT5_DIR/logs")" | grep -iE "compil|SmartGoldEA|error" | tail -n 10 || true
  restore_ex5
  return 1
}

# Tunggu sampai EA versi baru berjalan: file status berisi versi itu (maksimal 2 menit)
wait_ea_version() {
  local want=$1 sf v=""
  [ -n "$want" ] || return 0
  info "Menunggu EA $want berjalan dan mengirim data (maksimal 2 menit)..."
  for _ in $(seq 1 40); do
    sf=$(status_file)
    if [ -n "$sf" ] && [ -f "$sf" ]; then
      v=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8", errors="replace")).get("version", ""))' "$sf" 2>/dev/null || true)
      if [ "$v" = "$want" ]; then ok "EA $want sudah berjalan dan mengirim data."; return 0; fi
    fi
    sleep 3
  done
  warn "EA $want belum mengirim data setelah 2 menit (versi di file status: ${v:-tidak ada})."
  echo "Baris log EA terakhir yang terkait:"
  log_text "$(latest_log "$MT5_DIR/MQL5/Logs")" | grep -iE "SmartGoldEA|error|critical|removed|divide|out of range|uninit" | tail -n 10 || true
  echo "Bila status tetap versi lama, kirim hasil: sgea log"
  return 1
}

# Tunggu sampai login berhasil/gagal dan EA mengirim data
wait_login() {
  local login=$1 start=$2 bfile=$3 blines=$4 jdir="$MT5_DIR/logs" f new sf authed=0 noconn=0
  for _ in $(seq 1 40); do
    sleep 3
    f=$(latest_log "$jdir")
    if [ -n "$f" ] && [ "$f" = "$bfile" ]; then new=$(log_text "$f" | tail -n +"$((blines + 1))")
    else new=$(log_text "$f"); fi
    if grep -q "'$login': authorization on .* failed" <<<"$new"; then
      warn "Login DITOLAK oleh server:"
      grep "'$login': authorization on" <<<"$new" | tail -n 2 || true
      cat <<'EOF'
Penyebab umum:
 - Password salah, atau yang dipakai password read-only (investor).
   Buat ulang di Personal Area Exness: akun -> Settings -> Trading password.
 - Nomor login atau nama server salah ketik.
Coba lagi dengan: sgea login
EOF
      return 1
    fi
    if [ "$authed" -eq 0 ] && grep -q "'$login': authorized on" <<<"$new"; then
      authed=1
      ok "Login berhasil: $(grep -o "authorized on [^ ]*" <<<"$new" | tail -n 1 || true)"
    fi
    if grep -q "no connection" <<<"$new"; then noconn=1; fi
    sf=$(status_file)
    if [ -n "$sf" ] && [ "$(stat -c %Y "$sf")" -ge "$start" ] && grep -q "\"login\"[[:space:]]*:[[:space:]]*${login}[^0-9]" "$sf"; then
      ok "SmartGoldEA berjalan dan mengirim data ke dashboard."
      echo
      cmd_status
      return 0
    fi
  done
  if [ "$authed" -eq 1 ]; then
    warn "Login berhasil, tetapi EA belum mengirim data. Lihat detailnya dengan: sgea log"
    echo "Kemungkinan: EA belum ter-compile, atau simbol $SYM tidak ada di akun ini."
  else
    warn "Belum ada konfirmasi login setelah 2 menit. Lihat detailnya dengan: sgea log"
    if [ "$noconn" -eq 1 ]; then
      echo "MT5 tidak bisa terhubung ke server. Cek ejaan nama server."
    fi
    echo "Kalau server Exness tidak dikenal MT5, tambahkan sekali lewat Remote Desktop:"
    echo "File -> Open an Account -> cari Exness -> Connect with an existing trade account."
  fi
  return 1
}

cmd_login() {
  need_root
  need_mt5
  local login server pass
  read -rp "Nomor login MT5                 : " login
  [[ "$login" =~ ^[0-9]+$ ]] || die "Nomor login harus berupa angka."
  read -rp "Server [Exness-MT5Trial14]      : " server
  server="${server:-Exness-MT5Trial14}"
  read -rsp "Password trading (tidak tampil) : " pass
  echo
  [ -n "$pass" ] || die "Password tidak boleh kosong."
  read -rp "Simbol [XAUUSDm]                : " SYM
  SYM="${SYM:-XAUUSDm}"
  read -rp "Timeframe [M15]                 : " TF
  TF="${TF:-M15}"

  if [ ! -f "$EXP_DIR/SmartGoldEA.ex5" ]; then
    info "Meng-compile SmartGoldEA..."
    local rc=0
    compile_ea || rc=$?
    [ "$rc" -ne 1 ] || warn "MT5 tetap dijalankan, tetapi EA tidak akan aktif sebelum ter-compile."
  fi

  install -d -o "$TRADER" -g "$TRADER" -m 700 "$INI_DIR"
  # File startup MT5: login otomatis + pasang EA ke chart + izinkan Algo Trading
  printf '%s\r\n' \
    "[Common]" "Login=$login" "Password=$pass" "Server=$server" "KeepPrivate=1" "" \
    "[Experts]" "AllowLiveTrading=1" "AllowDllImport=0" "Enabled=1" "Account=0" "Profile=0" "" \
    "[StartUp]" "Expert=SmartGoldEA" "Symbol=$SYM" "Period=$TF" "ShutdownTerminal=0" > "$INI"
  chown "$TRADER:$TRADER" "$INI"
  chmod 600 "$INI"

  ensure_service
  stop_mt5
  local start bfile blines
  start=$(date +%s)
  bfile=$(latest_log "$MT5_DIR/logs")
  blines=$(log_text "$bfile" | wc -l)
  systemctl enable sgea-mt5 >/dev/null 2>&1
  systemctl restart sgea-mt5
  info "MT5 dibuka tanpa layar dan login ke $server (maksimal 2 menit)..."
  wait_login "$login" "$start" "$bfile" "$blines"
}

# Ringkasan dari file status EA. Mode: status (ringkas) atau riwayat (semua trade)
report() {
  python3 - "$1" "$2" <<'PY'
import json, os, sys, time
p, mode = sys.argv[1], sys.argv[2]
with open(p, encoding="utf-8", errors="replace") as fh:
    d = json.load(fh)
age = time.time() - os.path.getmtime(p)
a, b, t = d.get("account", {}), d.get("bot", {}), d.get("today", {})
off = d.get("gmtOffset")
TZ = "WIB" if isinstance(off, (int, float)) else "server"

def local(ts):
    # Jam server -> WIB (GMT+7) bila EA mengirim gmtOffset (EA 1.17+)
    return ts - off + 7 * 3600 if TZ == "WIB" else ts

def tstr(ts, ref=None):
    tl = time.gmtime(local(ts))
    if ref and time.strftime("%d-%m", tl) == time.strftime("%d-%m", time.gmtime(local(ref))):
        return time.strftime("%H:%M", tl)
    return time.strftime("%d-%m %H:%M", tl)

def dur(sec):
    m = max(0, round(sec / 60))
    if m < 60:
        return f"{m} mnt"
    return f"{m // 60} j" + (f" {m % 60} mnt" if m % 60 else "")

def money(v):
    return f"{(v or 0):+.2f}"

def show_positions(pos):
    print(f"Posisi terbuka  : {len(pos)}")
    for q in pos:
        who = "bot" if q.get("bot") else "manual"
        if q.get("tag"):
            who += ", " + q["tag"]
        print(f"   {q.get('side')} {q.get('lots')} lot @ {q.get('open')}  P/L {money(q.get('profit'))}  ({who})")
        run = (q.get("r0") or 0) > 0 and not q.get("tp")
        if q.get("time"):
            if run:
                # EA 1.20 mode runner: tanpa TP, 1R = jarak SL awal
                slr = q.get("slR")
                print(f"      masuk {tstr(q['time'])} {TZ}, berjalan {dur((d.get('time') or q['time']) - q['time'])}"
                      f"  | SL {q.get('sl') or '-'}" + (f" ({'kunci ' if slr >= 0 else ''}{slr:+.2f}R)" if slr is not None else "")
                      + "  | runner tanpa TP")
                print(f"      sekarang {(q.get('nowR') or 0):+.2f}R (1R = {q['r0']})"
                      + (", sebagian lot sudah diambil, sisanya ikut trailing" if q.get("partial") else ""))
            else:
                print(f"      masuk {tstr(q['time'])} {TZ}, berjalan {dur((d.get('time') or q['time']) - q['time'])}"
                      f"  | SL {q.get('sl') or '-'}  TP {q.get('tp') or '-'}")

def show_trades(hist, title):
    if not hist:
        print(f"{title}: belum ada trade tertutup")
        return
    print(f"{title} (jam {TZ}):")
    for h in hist:
        ot, ct = h.get("openTime") or 0, h.get("time") or 0
        tag = f" {h['tag']}" if h.get("tag") else ""
        if (h.get("parts") or 1) > 1:
            tag += f", tutup {h['parts']} tahap"
        reason = f"  [{h['reason']}]" if h.get("reason") else ""
        if ot:
            print(f"   {tstr(ot)} -> {tstr(ct, ot)} ({dur(ct - ot)})  {h.get('side')} {h.get('lots')} lot{tag}")
            print(f"      harga {h.get('openPrice')} -> {h.get('price')}{reason}  P/L {money(h.get('profit'))}")
        else:
            print(f"   tutup {tstr(ct)}  {h.get('side')} {h.get('lots')} lot{tag}")
            print(f"      harga tutup {h.get('price')}{reason}  P/L {money(h.get('profit'))}")

st, hist = d.get("stats", {}), d.get("history", [])
if mode == "riwayat":
    show_positions(d.get("positions", []))
    show_trades(hist, f"Riwayat trade, {len(hist)} terakhir")
    if st.get("trades"):
        print(f"Total 30 hari   : {st.get('trades')} trade, menang {st.get('wins')}, net {money(st.get('net'))}")
    if TZ != "WIB":
        print("Catatan: jam masih jam server. Jalankan sgea update agar EA 1.17+ mengirim zona waktu.")
    sys.exit(0)

print(f"Versi EA        : {d.get('version')}")
print(f"Akun            : {a.get('login')} @ {a.get('server')} ({'demo' if a.get('demo') else 'REAL'})")
print(f"Balance/Equity  : {a.get('balance')} / {a.get('equity')} {a.get('currency')}")
print(f"P/L hari ini    : {round((t.get('closed') or 0) + (t.get('floating') or 0), 2)}")
mx = t.get('maxEntries') or 0
print(f"Entry hari ini  : {t.get('entries', 0)}" + (f" / {mx}" if mx > 0 else " (tanpa batas)"))
if b.get("sessText"):
    print(f"Jam entry       : {b['sessText']}" + ("" if b.get("session") else "  (sekarang di luar jam entry)"))
if b.get("trendRule"):
    td = b.get("trendDir") or 0
    print(f"Aturan tren     : {b['trendRule']} (sekarang {'NAIK' if td > 0 else 'TURUN' if td < 0 else 'datar'})")
ex = b.get("exit") or {}
if ex.get("text"):
    print(f"Cara keluar     : {ex['text']}")
show_positions(d.get("positions", []))
if st.get("trades"):
    wr = st.get("winRate")
    print(f"Trade 30 hari   : {st.get('trades')} tertutup, menang {st.get('wins')}"
          + (f" ({wr:.0f}%)" if wr is not None else "") + f", net {money(st.get('net'))}")
if hist:
    show_trades(hist[:3], "Trade terakhir")
    if len(hist) > 3:
        print("   ... lihat semua dengan: sgea riwayat")
if b.get("maxLots"):
    print(f"Lot per entry   : {b.get('minLots')} - {b.get('maxLots')}")
if b.get("tpDist") and ex.get("mode") == "runner":
    print(f"1R (jarak SL)   : {(b.get('slDist') or 0):.2f} dari harga entry, tanpa TP tetap")
elif b.get("tpDist"):
    sl = b.get("slDist") or 0
    print(f"Jarak TP / SL   : {b['tpDist']:.2f} / {sl:.2f} dari harga entry"
          + (" (SL = TP, 1:1)" if b.get("slEqTp") else ""))
ar = b.get("arena")
if ar:
    ms = ar.get("models") or []
    ci = ar.get("champ", -1) if ar.get("on") and ar.get("ready") else -1
    minz = ar.get("minZ") or 3.0
    if not ar.get("on"):
        print("Otak AI         : mati")
    elif not ar.get("ready"):
        print(f"Otak AI         : {ar.get('note') or 'sedang belajar'}")
    elif 0 <= ci < len(ms):
        c = ms[ci]
        cp = c.get("p") or 0.5
        print(f"Otak AI         : juara {c.get('name')} -> {'NAIK' if cp >= 0.5 else 'TURUN'} {round(max(cp, 1 - cp) * 100)}%"
              + ("" if ar.get("fresh") else " (tebakan belum diperbarui)")
              + (", entry berlawanan ditahan" if ar.get("filter") else ""))
    else:
        print("Otak AI         : belum ada model terbukti -> belum ikut menentukan entry")
    if ar.get("ready"):
        for i, m in enumerate(ms):
            n, mp = m.get("n") or 0, m.get("p") or 0.5
            st = ("JUARA" if i == ci else "terbukti" if m.get("proven")
                  else "belum terbukti" if n >= 1000 else f"uji {n}/1000")
            acc = f"{m['acc']:.1f}%" if m.get("acc") is not None else "-"
            print(f"   {m.get('name', ''):<14} {'NAIK' if mp >= 0.5 else 'TURUN':<5} {round(max(mp, 1 - mp) * 100):>2}%"
                  f" | akurasi {acc} dari {n} | bukti {(m.get('z') or 0):.1f}/{minz:.1f} | {st}")
    ai = ar.get("ai") or {}
    if ar.get("on") and ai:
        print(f"Mesin AI        : {ai.get('note') if ai.get('on') else 'mati'}")
else:
    pr = b.get("pred")
    if pr:
        label = f"Tebakan {pr.get('tf') or 'M5'}".ljust(16)
        if pr.get("on") and pr.get("ready"):
            p_up = pr.get("p") or 0.5
            hhmm = time.strftime("%H:%M", time.gmtime(local(pr.get("bar") or 0)))
            print(f"{label}: {'NAIK' if p_up >= 0.5 else 'TURUN'} {round(max(p_up, 1 - p_up) * 100)}% untuk candle {hhmm} {TZ}")
        else:
            print(f"{label}: {'mati' if not pr.get('on') else (pr.get('note') or 'sedang belajar')}")
        if pr.get("n"):
            print(f"   akurasi {pr.get('acc')}% dari {pr.get('n')} tebakan uji"
                  + (f", saat yakin {pr.get('confAcc')}%" if pr.get("confAcc") is not None else "")
                  + (" -> terbukti, entry berlawanan ditahan" if pr.get("proven") and pr.get("filter")
                     else " -> terbukti" if pr.get("proven") else " -> belum terbukti, belum menahan entry"))
g = b.get("guard")
if g:
    if g.get("on"):
        gt = (g.get("today") or []) + [0, 0, 0]
        print(f"Penjaga entry   : ditahan hari ini: ekor candle {gt[0]}, pucuk/dasar {gt[1]}, lonjakan {gt[2]}")
        if g.get("last"):
            when = f" {tstr(g['lastAt'], d.get('time'))} {TZ}" if g.get("lastAt") else ""
            print(f"   terakhir{when}: {g['last']}")
    else:
        print("Penjaga entry   : mati")
rg = b.get("range")
if rg and rg.get("on"):
    print(f"Range Asia      : {rg.get('mode')} | {rg.get('note') or '-'}")
    n = rg.get("n") or 0
    if n:
        print(f"   {n} breakout tercatat, menang {round((rg.get('win') or 0) * 100 / n)}%, rata-rata {(rg.get('avg') or 0):+.2f}R,"
              f" bukti t {(rg.get('t') or 0):.1f}"
              + (" -> TERBUKTI" if rg.get("proven") else
                 f" (terbukti bila >= {rg.get('needN')} hasil, rata-rata >= {(rg.get('needR') or 0):+.2f}R, t >= {rg.get('needT')})"))
    if rg.get("fill"):
        print(f"   {rg['fill']}")
elif rg:
    print("Range Asia      : mati")
ln = b.get("learn")
if ln and ln.get("on"):
    adj = ln.get("scoreAdj") or 0
    print(f"Belajar         : {ln.get('trades', 0)} trade dipelajari ({ln.get('days')} hari)"
          + (f", ambang skor {adj:+d}" if adj else "")
          + ("" if ln.get("trades", 0) >= (ln.get("min") or 6) else f", menyesuaikan setelah {ln.get('min')} trade per kondisi"))
    for c in sorted([c for c in ln.get("ctx", []) if c[4] == 4], key=lambda c: c[3])[:4]:
        pap = f", bayangan {c[5]:.1f} hasil rata-rata {c[6]:+.2f}R" if len(c) > 6 and c[6] is not None else ""
        print(f"   DIBLOK (hanya bayangan): {c[0]}, rata-rata {c[3]:+.2f}R dari {c[1]} trade{pap}")
    for c in sorted([c for c in ln.get("ctx", []) if c[4] in (2, 3)], key=lambda c: c[3])[:4]:
        print(f"   {'lemah (lot minimum)' if c[4] == 3 else 'hati-hati (lot separuh)'}: {c[0]}, rata-rata {c[3]:+.2f}R dari {c[1]} trade")
    if ln.get("blockLast"):
        when = f" {tstr(ln['blockLastAt'], d.get('time'))} {TZ}" if ln.get("blockLastAt") else ""
        print(f"   terakhir diblok{when}: {ln['blockLast']}")
    if ln.get("unblockLast"):
        print(f"   {ln['unblockLast']}")
print(f"Algo Trading    : {'aktif' if b.get('algo') else 'MATI'}")
print(f"Status bot      : {b.get('status')}")
print(f"Data terakhir   : {int(age)} detik lalu" + ("  << MT5/EA mungkin berhenti, cek: sgea log" if age > 30 else ""))
PY
}

cmd_status() {
  local sf ip tok port
  echo "MT5 tanpa layar : $(systemctl is-active sgea-mt5 2>/dev/null || true)"
  echo "Dashboard       : $(systemctl is-active sgea-dashboard 2>/dev/null || true)"
  if systemctl is-active --quiet sgea-backtest 2>/dev/null; then
    echo "Backtest        : sedang berjalan (lihat: sgea backtest hasil)"
  fi
  sf=$(status_file)
  if [ -n "$sf" ]; then
    report "$sf" status || warn "Data status belum bisa dibaca."
  else
    warn "Belum ada data dari EA (belum login atau EA belum jalan)."
  fi
  if [ -f "$ENV_FILE" ]; then
    ip=$(hostname -I | awk '{print $1}')
    tok=$(grep '^SGEA_TOKEN=' "$ENV_FILE" | cut -d= -f2)
    port=$(grep '^SGEA_PORT=' "$ENV_FILE" | cut -d= -f2)
    echo "Dashboard URL   : http://$ip:$port/?key=$tok"
  fi
}

cmd_riwayat() {
  local sf
  sf=$(status_file)
  [ -n "$sf" ] || die "Belum ada data dari EA (belum login atau EA belum jalan)."
  report "$sf" riwayat || die "Data status belum bisa dibaca."
}

cmd_log() {
  echo "--- Journal MT5 (25 baris terakhir) ---"
  log_text "$(latest_log "$MT5_DIR/logs")" | tail -n 25
  echo
  echo "--- Log EA (25 baris terakhir) ---"
  log_text "$(latest_log "$MT5_DIR/MQL5/Logs")" | tail -n 25
}

cmd_restart() {
  need_root
  need_mt5
  [ -f "$INI" ] || die "Belum login. Jalankan dulu: sgea login"
  ensure_service
  stop_mt5
  systemctl enable sgea-mt5 >/dev/null 2>&1
  systemctl restart sgea-mt5
  ok "MT5 dijalankan ulang. Cek dalam 1 menit dengan: sgea status"
}

cmd_stop() {
  need_root
  stop_mt5
  systemctl disable sgea-mt5 >/dev/null 2>&1 || true
  ok "MT5 dihentikan dan tidak jalan otomatis lagi. Hidupkan kembali dengan: sgea restart"
}

cmd_update() {
  need_root
  need_mt5
  local raw="${SGEA_RAW:-}"
  [ -n "$raw" ] || raw=$(latest_raw)
  # Perbarui perintah ini dulu, lalu jalankan ulang, supaya update memakai langkah terbaru
  if [ "${SGEA_SELF_UPDATED:-0}" != 1 ]; then
    if wget -qO /usr/local/bin/sgea.new "$raw/vps/sgea.sh" && bash -n /usr/local/bin/sgea.new; then
      chmod 755 /usr/local/bin/sgea.new
      mv -f /usr/local/bin/sgea.new /usr/local/bin/sgea
      SGEA_SELF_UPDATED=1 SGEA_RAW="$raw" exec /usr/local/bin/sgea update
    fi
    rm -f /usr/local/bin/sgea.new
    warn "Perintah sgea tidak bisa diperbarui, lanjut dengan versi sekarang."
  fi
  local was
  was=$(systemctl is-active sgea-mt5 2>/dev/null || true)
  info "Mengambil versi terbaru dari GitHub (${raw##*/Airdrop/})..."
  as_trader mkdir -p "$EXP_DIR"
  as_trader wget -qO "$EXP_DIR/SmartGoldEA.mq5" "$raw/SmartGoldEA.mq5"
  local newver
  newver=$(grep -m1 -oE 'EA_VERSION "[^"]+"' "$EXP_DIR/SmartGoldEA.mq5" 2>/dev/null | cut -d'"' -f2 || true)
  info "Versi EA yang diunduh: $newver"
  if [ -d "$DASH_DIR" ]; then
    wget -qO "$DASH_DIR/server.py" "$raw/dashboard/server.py"
    wget -qO "$DASH_DIR/index.html" "$raw/dashboard/index.html"
    systemctl restart sgea-dashboard || true
  fi
  stop_mt5
  local rc=0
  compile_ea || rc=$?
  if [ "$was" = "active" ]; then
    ensure_service
    systemctl restart sgea-mt5
    if [ "$rc" -eq 2 ] && ! wait_terminal_compile; then
      rc=1
      stop_mt5
      systemctl restart sgea-mt5
    fi
    # EA baru di-compile: pastikan benar-benar berjalan (EA lama dipulihkan bila compile gagal)
    if [ "$rc" -ne 1 ]; then wait_ea_version "$newver" || true; fi
  elif [ "$rc" -eq 2 ]; then
    restore_ex5
    warn "MT5 sedang tidak berjalan, jadi EA baru belum bisa di-compile. Jalankan: sgea restart, lalu sgea update."
  fi
  ok "Update selesai. Cek versi EA dengan: sgea status"
}

# =====================================================================
# BACKTEST: uji pengaturan bot di data histori Exness dengan Strategy
# Tester MT5. Berjalan di salinan MT5 terpisah (C:\sgea\tester) sebagai
# service sgea-backtest, jadi MT5 live dan bot tetap trading seperti biasa.
# =====================================================================
common_dir() {
  local sf
  sf=$(status_file)
  if [ -n "$sf" ]; then dirname "$sf"; else printf '%s' "$COMMON_DIR"; fi
}

bt_preset_known() { printf '%s\n' "$BT_PRESETS" | cut -d'|' -f1 | grep -qx -- "$1"; }

bt_help() {
  cat <<'EOF'
Pemakaian: sgea backtest [HARI] [PRESET...] [akurat]

  sgea backtest                  uji semua preset di 90 hari terakhir (di latar belakang)
  sgea backtest 180              uji 180 hari terakhir (14-365 hari)
  sgea backtest 90 sl_lebar      hanya preset tertentu (preset 'sekarang' selalu ikut sebagai pembanding)
  sgea backtest 90 akurat        pakai tick asli: lebih teliti, tetapi jauh lebih lama
  sgea backtest hasil            lihat hasil dan perbandingannya (juga saat masih berjalan)
  sgea backtest stop             hentikan backtest

Preset:
EOF
  printf '%s\n' "$BT_PRESETS" | while IFS='|' read -r n d _; do printf '  %-11s %s\n' "$n" "$d"; done
}

# Salinan MT5 khusus backtest: tanpa histori, log, data tester, chart (yang memuat EA live), dan akun tersimpan
bt_prepare() {
  info "Menyiapkan salinan MT5 khusus backtest (MT5 live tidak disentuh)..."
  as_trader mkdir -p "$BT_DIR"
  ( cd "$MT5_DIR" && tar --exclude=./bases --exclude=./Bases --exclude=./logs --exclude=./Logs \
      --exclude=./Tester --exclude=./tester --exclude=./MQL5/Logs --exclude=./MQL5/Files \
      --exclude=./MQL5/Profiles/Charts --exclude=./config/accounts.dat --exclude=./Config/accounts.dat \
      --exclude='./MQL5/Experts/*.bak' -cf - . 2>/dev/null ) | as_trader tar -C "$BT_DIR" -xf - 2>/dev/null || true
  [ -f "$BT_DIR/terminal64.exe" ] && [ -f "$BT_DIR/MQL5/Experts/SmartGoldEA.ex5" ] \
    || die "Salinan MT5 untuk backtest gagal dibuat. Cek ruang disk dengan: df -h"
  as_trader mkdir -p "$BT_DIR/MQL5/Profiles/Tester" "$BT_JOB"
  chmod 700 "$BT_JOB"
}

# File config Strategy Tester per preset (login diambil dari login.ini, tidak ditampilkan)
bt_make_job() {
  local days=$1 model=$2
  shift 2
  python3 - "$EXP_DIR/SmartGoldEA.mq5" "$INI" "$BT_JOB" "$BT_DIR/MQL5/Profiles/Tester" "$days" "$model" \
    "$(common_dir)" "$BT_PRESETS" "$@" <<'PY'
import json, os, re, sys, time
mq5, login_ini, job, setdir, days, model, common, table = sys.argv[1:9]
want = sys.argv[9:]
days, model = int(days), int(model)
src = open(mq5, encoding="utf-8", errors="replace").read()
enums = {}
for body in re.findall(r"\benum\s+\w+\s*\{(.*?)\}", src, re.S):
    for k, v in re.findall(r"\b(\w+)\s*=\s*(-?\d+)", body):
        enums[k] = v
types, defaults = {}, {}
for t, k, v in re.findall(r"^input\s+(\w+)\s+(\w+)\s*=\s*([^;]+);", src, re.M):
    types[k] = t
    defaults[k] = enums.get(v.strip(), v.strip())
presets = []
for line in table.strip().splitlines():
    name, desc, sets = (line.split("|") + ["", ""])[:3]
    presets.append((name, desc, dict(x.split("=", 1) for x in sets.split())))
keys = sorted({k for _, _, ov in presets for k in ov})
missing = [k for k in keys + ["InpBtTag"] if k not in types]
if missing:
    sys.exit("EA di VPS belum mendukung backtest (input tidak ada: " + ", ".join(missing) + "). Jalankan dulu: sgea update")
sel = [p for p in presets if p[0] == "sekarang" or p[0] in want] if want else presets

# Login dari login.ini (byte apa adanya; tidak pernah dicetak)
cred, startup, sec = {}, {}, b""
for raw in open(login_ini, "rb").read().replace(b"\r", b"").split(b"\n"):
    s = raw.strip()
    if s.startswith(b"[") and s.endswith(b"]"):
        sec = s[1:-1].lower()
        continue
    k = s.split(b"=", 1)[0]
    if sec == b"common" and k in (b"Login", b"Password", b"Server"):
        cred[k] = s
    if sec == b"startup" and k in (b"Symbol", b"Period"):
        startup[k] = s.split(b"=", 1)[1].decode("ascii", "replace")
if len(cred) < 3:
    sys.exit("login.ini tidak lengkap. Jalankan dulu: sgea login")
sym, tf = startup.get(b"Symbol", "XAUUSDm"), startup.get(b"Period", "M15")

def val_line(k, v):
    t = types[k]
    v = enums.get(v, v)
    if t == "string":
        return f"{k}={v}"
    if t == "bool":
        return f"{k}={v.lower()}||false||0||true||N"
    if t in ("double", "float"):
        f = float(v)
        return f"{k}={f:g}||{f:g}||0.1||{f:g}||N"
    return f"{k}={v}||{v}||1||{v}||N"

now = time.time()
frm = time.strftime("%Y.%m.%d", time.gmtime(now - days * 86400))
to = time.strftime("%Y.%m.%d", time.gmtime(now))
for i, (name, desc, ov) in enumerate(sel, 1):
    inputs = [f"InpBtTag={name}"] + [val_line(k, ov.get(k, defaults[k])) for k in keys]
    body = ([b"[Common]"] + [cred[k] for k in (b"Login", b"Password", b"Server")] +
            [b"KeepPrivate=1", b"NewsEnable=0", b"",
             b"[Experts]", b"AllowLiveTrading=0", b"AllowDllImport=0", b"Enabled=0", b"Account=0", b"Profile=0", b"",
             b"[Tester]"] +
            [x.encode() for x in (
                "Expert=SmartGoldEA", f"ExpertParameters=sgea_{name}.set", f"Symbol={sym}", f"Period={tf}",
                f"Model={model}", "ExecutionMode=0", "Optimization=0", f"FromDate={frm}", f"ToDate={to}",
                "ForwardMode=0", "Deposit=10000", "Currency=USD", "Leverage=1:200", "UseLocal=1", "UseRemote=0",
                "UseCloud=0", "Visual=0", f"Report=\\sgea_job\\laporan_{name}", "ReplaceReport=1",
                "ShutdownTerminal=1", "", "[TesterInputs]")] +
            [x.encode() for x in inputs])
    fd = os.open(os.path.join(job, "%02d_%s.ini" % (i, name)), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(b"\r\n".join(body) + b"\r\n")
    with open(os.path.join(setdir, f"sgea_{name}.set"), "wb") as fh:
        fh.write(b"\xff\xfe" + ("\r\n".join(inputs) + "\r\n").encode("utf-16-le"))
meta = {"start": int(now), "days": days, "from": frm, "to": to, "model": model, "sym": sym, "tf": tf,
        "deposit": 10000, "presets": [{"tag": n, "desc": d, "set": ov} for n, d, ov in sel]}
with open(os.path.join(job, "job.json"), "w") as fh:
    json.dump(meta, fh)
with open(os.path.join(job, "common"), "w") as fh:
    fh.write(common)
with open(os.path.join(job, "timeout"), "w") as fh:
    fh.write(str(int((20 + days / 3) * 60 * (3 if model == 4 else 1))))
print(" ".join(n for n, _, _ in sel))
PY
}

bt_ensure_unit() {
  cat > "$BT_RUNNER" <<'EOF'
#!/bin/bash
# Dijalankan oleh sgea-backtest.service: Strategy Tester MT5 tanpa layar di salinan MT5 terpisah
# (C:\sgea\tester), satu preset per jalan. MT5 live tidak disentuh.
export WINEPREFIX="$HOME/.mt5" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
BT="$WINEPREFIX/drive_c/sgea/tester"
JOB="$BT/sgea_job"
PROG="$JOB/progress.txt"
COMMON=$(cat "$JOB/common" 2>/dev/null)
TMO=$(cat "$JOB/timeout" 2>/dev/null || echo 3600)
WATCH=900 # dalam 15 menit harus ada tanda tester bekerja: log tester atau histori yang diunduh
PAT='sgea.tester.(terminal64|metatester64|sgea_job)'
cleanup() { rm -f "${JOB:?}"/*.ini; pkill -u "$(id -u)" -f "$PAT" 2>/dev/null || true; }
trap 'cleanup; echo "BATAL $(date +%s) dihentikan" >> "$PROG"; exit 143' TERM INT
trap cleanup EXIT
cd "$BT" || exit 1
for ini in "$JOB"/[0-9][0-9]_*.ini; do
  [ -e "$ini" ] || continue
  name=$(basename "$ini" .ini)
  tag=${name#*_}
  t0=$(date +%s)
  touch "$JOB/.t0"
  echo "mulai $tag $t0" >> "$PROG"
  timeout --kill-after=30 "$TMO" xvfb-run -a -s "-screen 0 1024x768x24" \
    wine terminal64.exe /portable "/config:C:\\sgea\\tester\\sgea_job\\$name.ini" > "$JOB/$tag.out" 2>&1 &
  pid=$!
  started=0
  why=""
  while kill -0 "$pid" 2>/dev/null; do
    sleep 10
    if [ "$started" -eq 0 ] && [ -n "$(find "$BT/Tester" "$BT/bases" "$BT/Bases" -type f -newer "$JOB/.t0" -print -quit 2>/dev/null)" ]; then
      started=1
    fi
    if [ "$started" -eq 0 ] && [ $(( $(date +%s) - t0 )) -ge "$WATCH" ]; then
      why="tidak-mulai"
      kill -TERM "$pid" 2>/dev/null
      break
    fi
  done
  rc=0
  wait "$pid" || rc=$?
  rm -f "${ini:?}"
  pkill -u "$(id -u)" -f "$PAT" 2>/dev/null || true
  if [ -z "$why" ]; then
    if [ -n "$COMMON" ] && [ "$COMMON/sgea_bt_$tag.json" -nt "$JOB/.t0" ]; then why="ok"
    elif [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then why="waktu-habis"
    else why="tanpa-hasil"; fi
  fi
  echo "selesai $tag $(date +%s) $rc $why" >> "$PROG"
  if [ "$why" = "ok" ]; then
    touch "$JOB/.ada_hasil"
  elif [ ! -f "$JOB/.ada_hasil" ]; then
    # Masalah di preset pertama biasanya berulang di semua preset: berhenti supaya tidak buang waktu
    echo "BATAL $(date +%s) $why" >> "$PROG"
    exit 1
  fi
done
echo "SELESAI $(date +%s)" >> "$PROG"
EOF
  chmod 755 "$BT_RUNNER"
  chown "$TRADER:$TRADER" "$BT_RUNNER"
  cat > "$BT_UNIT" <<EOF
[Unit]
Description=Backtest SmartGoldEA di Strategy Tester MT5 (salinan terpisah, tanpa layar)
After=network-online.target

[Service]
Type=simple
User=$TRADER
Environment=HOME=$HOME_T
ExecStart=$BT_RUNNER
Restart=no
Nice=10
OOMScoreAdjust=800
TimeoutStopSec=40
EOF
  systemctl daemon-reload
}

bt_start() {
  need_root
  need_mt5
  [ -f "$INI" ] || die "Belum login. Jalankan dulu: sgea login"
  [ -f "$EXP_DIR/SmartGoldEA.ex5" ] && [ -f "$EXP_DIR/SmartGoldEA.mq5" ] || die "EA belum ter-compile. Jalankan dulu: sgea update"
  if systemctl is-active --quiet sgea-backtest 2>/dev/null; then
    die "Backtest masih berjalan. Lihat hasil sementara: sgea backtest hasil (hentikan: sgea backtest stop)"
  fi
  local days=90 model=1 a mem disk list cdir
  local tags=()
  for a in "$@"; do
    case "$a" in
      '' | *[!0-9]*) ;;
      *) days=$a; continue ;;
    esac
    case "$a" in
      akurat) model=4 ;;
      semua) ;;
      *) bt_preset_known "$a" || die "Preset tidak dikenal: $a. Daftar preset: sgea backtest bantuan"; tags+=("$a") ;;
    esac
  done
  [ "$days" -ge 14 ] && [ "$days" -le 365 ] || die "Jumlah hari harus 14 sampai 365."
  mem=$(awk '/^MemAvailable:/ {print int($2 / 1024)}' /proc/meminfo 2>/dev/null || true)
  if [ "${mem:-0}" -lt 600 ]; then
    die "Memori VPS yang tersedia tinggal ${mem:-?} MB, backtest butuh sekitar 600 MB.
Supaya bot live tidak terganggu: sgea stop, lalu sgea backtest, dan setelah selesai: sgea restart"
  fi
  disk=$(df -Pk "$PREFIX" 2>/dev/null | awk 'NR == 2 {print int($4 / 1024)}')
  [ "${disk:-0}" -ge 1500 ] || die "Ruang disk tinggal ${disk:-?} MB, backtest butuh sekitar 1.5 GB."

  bt_prepare
  rm -f "${BT_JOB:?}"/* "${BT_JOB:?}"/.t0 "${BT_JOB:?}"/.ada_hasil 2>/dev/null || true
  list=$(bt_make_job "$days" "$model" "${tags[@]}") || die "Backtest tidak bisa disiapkan."
  cdir=$(common_dir)
  rm -f "${cdir:?}"/sgea_bt_*.json "${cdir:?}"/sgea_bt_*.tmp 2>/dev/null || true
  rm -rf "${BT_DIR:?}/Tester/cache" 2>/dev/null || true # hasil lama di cache bisa membuat uji dilewati
  chown -R "$TRADER:$TRADER" "$BT_JOB" "$BT_DIR/MQL5/Profiles/Tester"
  bt_ensure_unit
  systemctl start sgea-backtest
  ok "Backtest dimulai di latar belakang: $(wc -w <<<"$list") preset x $days hari$( [ "$model" -eq 4 ] && echo ", tick asli" )."
  echo "Preset : $list"
  echo "Bot live tetap trading seperti biasa. Perkiraan 5-15 menit per preset; preset pertama"
  echo "lebih lama karena MT5 mengunduh histori. Koneksi SSH boleh ditutup."
  echo "Lihat hasil (juga hasil sementara): sgea backtest hasil"
}

bt_stop() {
  need_root
  if systemctl is-active --quiet sgea-backtest 2>/dev/null; then
    systemctl stop sgea-backtest 2>/dev/null || true
    ok "Backtest dihentikan."
  else
    info "Tidak ada backtest yang sedang berjalan."
  fi
  rm -f "${BT_JOB:?}"/*.ini 2>/dev/null || true
}

# Baris log yang terkait bila backtest gagal (log MT5 bisa UTF-16 atau UTF-8: plain_text membaca keduanya)
bt_diag() {
  local f ad
  echo
  echo "--- Log backtest yang terkait (kirim bagian ini bila backtest gagal) ---"
  f=$(latest_log "$BT_DIR/logs")
  if [ -n "$f" ]; then
    echo "[MT5 backtest]"
    plain_text "$f" | grep -iE "tester|authoriz|login|error|fail|cannot|not found|history|synchroniz|expert|SmartGoldEA" | tail -n 8 || true
  fi
  f=$(latest_log "$BT_DIR/Tester/logs")
  if [ -n "$f" ]; then
    echo "[Strategy Tester]"
    plain_text "$f" | tail -n 8 || true
  fi
  for ad in "$BT_DIR"/Tester/Agent-*/logs; do
    f=$(latest_log "$ad")
    if [ -n "$f" ]; then
      echo "[agent $(basename "$(dirname "$ad")")]"
      plain_text "$f" | grep -iE "SmartGoldEA|Backtest|error|critical|fail|cannot|removed|divide|out of range" | tail -n 8 || true
    fi
  done
}

bt_hasil() {
  need_root
  local rc=0
  python3 - "$BT_JOB" "$(common_dir)" "$(systemctl is-active sgea-backtest 2>/dev/null || true)" <<'PY' || rc=$?
import json, os, signal, sys, time
signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # boleh dipotong dengan | head tanpa pesan error
job, common, active = sys.argv[1], sys.argv[2], sys.argv[3] == "active"
jf = os.path.join(job, "job.json")
if not os.path.exists(jf):
    print("Belum ada backtest. Mulai dengan: sgea backtest   (daftar preset: sgea backtest bantuan)")
    sys.exit(0)
meta = json.load(open(jf))
prog = []
if os.path.exists(os.path.join(job, "progress.txt")):
    prog = [l.split() for l in open(os.path.join(job, "progress.txt"), encoding="utf-8", errors="replace") if l.strip()]
started = {p[1]: int(p[2]) for p in prog if p[0] == "mulai" and len(p) >= 3}
done = {p[1]: p for p in prog if p[0] == "selesai" and len(p) >= 5}
end = next((p for p in prog if p[0] in ("SELESAI", "BATAL")), None)
WHY = {"tidak-mulai": "Strategy Tester tidak mulai dalam 15 menit", "waktu-habis": "melewati batas waktu",
       "tanpa-hasil": "MT5 selesai tanpa file hasil", "dihentikan": "dihentikan (sgea backtest stop, update, atau restart)"}

def dmy(s):
    y, m, d = s.split(".")
    return f"{d}-{m}-{y}"

def wib(ts):
    return time.strftime("%d-%m %H:%M", time.gmtime(ts + 7 * 3600))

presets = meta["presets"]
res = {}
for p in presets:
    f = os.path.join(common, f"sgea_bt_{p['tag']}.json")
    if os.path.exists(f) and os.path.getmtime(f) >= meta["start"]:
        try:
            res[p["tag"]] = json.load(open(f, encoding="utf-8", errors="replace"))
        except ValueError:
            pass
model = "tick asli" if meta.get("model") == 4 else "1 menit OHLC"
print(f"Backtest {meta['days']} hari: {dmy(meta['from'])} s/d {dmy(meta['to'])} ({meta['sym']} {meta['tf']}, {model}, deposit {meta['deposit']})")
failed = False
if active:
    cur = [t for t in started if t not in done]
    s = f"sedang berjalan, {len(done)} dari {len(presets)} preset selesai"
    if cur:
        s += f"; sekarang menguji: {cur[-1]} ({max(0, int((time.time() - started[cur[-1]]) / 60))} menit)"
elif end and end[0] == "SELESAI":
    s = f"selesai, {len(res)} dari {len(presets)} preset punya hasil (mulai {wib(meta['start'])} WIB, {int((int(end[1]) - meta['start']) / 60)} menit)"
elif end and end[0] == "BATAL":
    s = "berhenti: " + WHY.get(end[2] if len(end) > 2 else "", "gagal")
    failed = end[2] != "dihentikan" if len(end) > 2 else True
else:
    s = "tidak berjalan lagi (terhenti di tengah jalan, misalnya karena sgea update atau VPS restart)"
print("Status  : " + s)
bad = [t for t, p in done.items() if p[4] != "ok"]
for t in bad:
    print(f"   {t}: {WHY.get(done[t][4], done[t][4])}")
    failed = True
stray = os.path.join(common, "sgea_bt_manual.json")
if os.path.exists(stray) and os.path.getmtime(stray) >= meta["start"]:
    print("PERINGATAN: Strategy Tester memakai input bawaan, bukan input preset (hasil tidak bisa dibandingkan).")
    failed = True
if not res:
    sys.exit(3 if failed else 0)

def applied(p, d):
    got, wrong = d.get("in") or {}, []
    for k, v in p["set"].items():
        if k not in got:
            continue
        g = got[k]
        if isinstance(g, bool):
            same = str(v).lower() == ("true" if g else "false")
        else:
            try:
                same = abs(float(v) - float(g)) < 1e-6
            except ValueError:
                same = False
        if not same:
            wrong.append(f"{k}={str(g).lower() if isinstance(g, bool) else g} (seharusnya {v})")
    return wrong

def num(v, fmt, none="-"):
    return format(v, fmt) if isinstance(v, (int, float)) else none

def verdict(d):
    a, t, h = d["all"], d.get("t"), d.get("half") or []
    r = a.get("r") or 0.0
    halves = "; ".join(f"paruh {i + 1}: {num(x.get('r'), '+.2f')}R" for i, x in enumerate(h))
    info = f"(t {num(t, '+.1f')}; {halves})"
    if a["n"] < 30:
        return "data kurang (kurang dari 30 trade) " + info, False
    if isinstance(t, (int, float)) and t >= 2 and len(h) == 2 and all((x.get("r") or 0) > 0 and x["n"] >= 10 for x in h):
        return "UNTUNG TERBUKTI di kedua paruh periode " + info, True
    if r > 0:
        return "untung, tapi BELUM terbukti (bisa kebetulan) " + info, False
    if isinstance(t, (int, float)) and t <= -2:
        return "RUGI (terbukti) " + info, False
    return "tidak ada keunggulan (rugi/impas) " + info, False

print()
print(f"{'Preset':<11}{'Trade':>6}{'Win':>6}{'PF':>6}{'Net $':>9}{'R/trade':>8}{'Hari+':>8}{'DD%':>6}")
for p in presets:
    d = res.get(p["tag"])
    if not d:
        continue
    a, dy = d["all"], d.get("days") or {}
    win = 100.0 * a["win"] / a["n"] if a["n"] else 0.0
    print(f"{p['tag']:<11}{a['n']:>6}{win:>5.0f}%{num(a.get('pf'), '.2f'):>6}{a['net']:>+9.1f}"
          f"{num(a.get('r'), '+.2f'):>8}{str(dy.get('win', 0)) + '/' + str(dy.get('week', 0)):>8}{num(d.get('dd'), '.1f'):>6}")
print("(R/trade = hasil rata-rata per trade dibanding risikonya; Hari+ = hari untung / hari bursa)")
print()
print("Penilaian:")
proven = []
for p in presets:
    d = res.get(p["tag"])
    if not d:
        continue
    v, ok = verdict(d)
    print(f" {p['tag']:<11}{v}")
    wrong = applied(p, d)
    if wrong:
        print("   PERINGATAN: preset tidak terpakai penuh, hasil tidak valid: " + ", ".join(wrong))
    elif ok:
        proven.append(p["tag"])

def line(items, unit):
    return " | ".join(f"{x['name']} {x['n']}{unit} {num(x.get('r'), '+.2f')}R" for x in items if x["n"] > 0) or "-"

usable = [t for t, d in res.items() if d["all"]["n"] >= 30 and not applied(next(p for p in presets if p["tag"] == t), d)]
best = max(usable, key=lambda t: res[t]["all"].get("r") or -9.0) if usable else None
show = ["sekarang"] + ([best] if best and best != "sekarang" else [])
print()
for t in show:
    d = res.get(t)
    if d:
        print(f"Per mesin ({t})   : " + line(d.get("eng") or [], " trade"))
        print(f"Cara keluar ({t}) : " + line(d.get("exit") or [], "x"))
print()
if proven:
    print(f"Kesimpulan: {', '.join(proven)} untung dan terbukti di kedua paruh periode. Uji lagi di periode lain")
    print(f"(misalnya: sgea backtest 180 {proven[0]}) lalu kirim hasilnya di chat untuk dijadikan pengaturan bawaan.")
elif best and (res[best]["all"].get("r") or 0) > 0:
    print(f"Kesimpulan: {best} paling baik, tetapi belum terbukti. Uji periode yang lebih panjang:")
    print(f"sgea backtest 180 {best}")
else:
    print("Kesimpulan: belum ada pengaturan yang terbukti untung. Jangan menaikkan lot; kirim hasil ini")
    print("di chat supaya strategi diperbaiki berdasarkan data ini.")
print("Catatan: hasil masa lalu tidak menjamin hasil ke depan. Mode 1 menit OHLC sedikit lebih optimis")
print("dari trading sungguhan (spread dan slippage nyata bisa lebih besar).")
sys.exit(3 if failed else 0)
PY
  if [ "$rc" -eq 3 ]; then bt_diag; fi
  return 0
}

cmd_backtest() {
  case "${1:-}" in
    hasil | status) bt_hasil ;;
    stop | berhenti) bt_stop ;;
    bantuan | preset | help | -h | --help) bt_help ;;
    *) bt_start "$@" ;;
  esac
}

usage() {
  cat <<'EOF'
Pemakaian: sgea <perintah>

  login    login akun MT5 dan jalankan SmartGoldEA otomatis (tanpa Remote Desktop)
  status   ringkasan MT5, akun, bot, dan link dashboard
  riwayat  jam & harga masuk/tutup tiap trade bot (20 terakhir)
  log      log terbaru MT5 dan EA
  restart  jalankan ulang MT5
  stop     hentikan MT5 (misalnya untuk dibuka lewat Remote Desktop)
  update   ambil versi terbaru EA, dashboard, dan perintah ini
  backtest uji pengaturan bot di data histori (sgea backtest bantuan)
EOF
}

main() {
  case "${1:-}" in
    login)    cmd_login ;;
    status)   cmd_status ;;
    riwayat|history) cmd_riwayat ;;
    log|logs) cmd_log ;;
    restart)  cmd_restart ;;
    stop)     cmd_stop ;;
    update)   cmd_update ;;
    backtest|bt) shift; cmd_backtest "$@" ;;
    *)        usage ;;
  esac
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
