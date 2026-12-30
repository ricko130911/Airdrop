"""kbot kunci: pasang API key Kalshi di VPS ini, lalu uji sambungannya.

Kunci privat tidak pernah ditampilkan, dicatat di log, atau dikirim ke mana
pun. Yang dikirim ke Kalshi hanya tanda tangannya.
"""
import os
import re
import shutil
import subprocess
import sys
import termios
import time
from pathlib import Path

import requests

from . import config
from .feed import LEAD, Asset, index_name
from .kalshi import Kalshi, KalshiError, load_key
from .stream import Stream

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
PEM = re.compile(r"BEGIN ([A-Z ]*PRIVATE KEY)[-–—]*(.*?)[-–—]+\s*END", re.S)
END = re.compile(r"[-–—]\s*END [A-Z ]*KEY")
PAUSE = 0.5  # detik antar pencocokan dengan REST
WHY = {"NOT_FOUND": "Kalshi tidak mengenal Key ID ini (kunci demo tidak berlaku).",
       "SIGNATURE": "Key ID dan kunci privat ini bukan pasangannya.",
       "timestamp": "Jam VPS meleset. Jalankan: timedatectl set-ntp true"}


def tidy(text):
    """PEM rapi dari teks tempelan, walau barisnya menyatu atau terpotong."""
    if "PUBLIC KEY" in text:
        raise ValueError("Itu kunci publik; yang dibutuhkan kunci privat")
    m = PEM.search(text.replace("\\n", "\n"))
    kind, body = m.groups() if m else ("PRIVATE KEY", text)
    body = re.sub(r"[^A-Za-z0-9+/=]", "", body)
    rows = [body[i:i + 64] for i in range(0, len(body), 64)]
    pem = "\n".join([f"-----BEGIN {kind}-----", *rows,
                     f"-----END {kind}-----", ""]).encode()
    load_key(pem)  # ValueError kalau ada bagian yang hilang
    return pem


def take(lines):
    """Satu tempelan: satu baris, seluruh blok kunci, atau isi sebuah file."""
    line = next(lines, None)
    if line is None:
        raise SystemExit("Dibatalkan.")
    line = line.strip()
    if line.startswith(("/", "~", "./")) and len(line) < 200:
        path = Path(line).expanduser()
        if path.is_file():
            return path.read_text(errors="replace")
    if "BEGIN" in line:
        # Tempelan dari HP bisa berselang baris kosong; tiga berturut-turut
        # berarti tempelannya terpotong.
        while not END.search(line) and not line.endswith("\n\n\n"):
            line += "\n" + next(lines, "-----END KEY").strip()
    return line


def ask(lines):
    """Minta Key ID dan kunci privat; urutannya boleh terbalik."""
    kid = pem = None
    for _ in range(8):
        if kid and pem:
            break
        print("\n1. Tempel Key ID, lalu Enter:" if not kid else
              "\n2. Tempel SELURUH kunci privat, lalu Enter\n"
              "   (dari baris BEGIN sampai baris END):", flush=True)
        text = take(lines)
        if UUID.fullmatch(text) or not kid and UUID.search(text):
            kid = UUID.search(text)[0].lower()
            print(f"✓ Key ID {kid[:8]}…")
            continue
        try:
            pem = tidy(text)
            print("✓ Kunci privat terbaca")
        except ValueError as e:
            print(f"✗ {e}." if kid or "KEY" in text else "✗ Itu bukan Key ID.")
            drop_rest()
    if not (kid and pem):
        raise SystemExit("Belum lengkap. Ulangi dengan: kbot kunci")
    return kid, pem


def drop_rest():
    """Buang sisa tempelan yang gagal supaya tidak masuk ke shell."""
    if sys.stdin.isatty():
        time.sleep(0.3)
        termios.tcflush(sys.stdin, termios.TCIFLUSH)


def silent(run):
    """Jalankan tanpa menampilkan yang diketik atau ditempel."""
    if not sys.stdin.isatty():
        return run()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    new = old[:]
    new[3] &= ~termios.ECHO
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, new)
        return run()
    finally:
        drop_rest()
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def explain(e):
    text = str(e)
    return next((v for k, v in WHY.items() if k in text), text[:160])


def write(path, data):
    """Tulis file rahasia: hanya root yang bisa membaca."""
    tmp = path.with_name(path.name + ".baru")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def save(kid, pem, key_path, env):
    """Simpan kunci dan catat di .env. Kunci lama yang berbeda tetap ada."""
    path = Path(key_path or "/root/kalshi.key")
    if path.exists() and path.read_bytes() != pem:
        spare = path.with_name(f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}")
        path.rename(spare)
        print(f"  Kunci lama dipindah ke {spare}")
    write(path, pem)
    settings(env, KEY_ID=kid, KEY_PATH=path)


def settings(env, **values):
    """Ganti atau tambah pengaturan di .env; baris lain tidak disentuh."""
    lines = env.read_text().splitlines() if env.exists() else []
    for name, value in values.items():
        lines = [x for x in lines if not re.match(rf"\s*{name}\s*=", x)]
        lines.append(f"{name}={value}")
    write(env, ("\n".join(lines) + "\n").encode())


def restart():
    """Muat ulang layanan bot, kalau bot ini memang dipasang di sini."""
    if shutil.which("systemctl") and Path(
            "/etc/systemd/system/kbot.service").exists():
        subprocess.run(["systemctl", "restart", "kbot"], check=False)
        print("✓ Bot dimuat ulang")


def can_buy(scopes):
    """Izin API key cukup untuk membeli? Kosong = izin penuh."""
    return not scopes or bool({"write", "write::trade"} & scopes)


def insist(call, *args, tries=4):
    """Kalshi kadang menolak sebentar karena bot utama juga sedang bertanya."""
    for i in range(tries):
        try:
            return call(*args)
        except (requests.RequestException, KalshiError):
            if i == tries - 1:
                raise
            time.sleep(2)


def note(text=""):
    """Satu baris yang terus diperbarui, hanya di layar sungguhan."""
    if sys.stdout.isatty():
        print(f"\r\033[K{text}", end="", flush=True)


def probe(api, wait=20, more=90):
    """Nyalakan WebSocket sebentar dan cocokkan isinya dengan REST.

    wait: batas menguji buku order. more: batas menunggu harga resmi, yang baru
    bisa dicocokkan setelah rata-rata 60 detiknya terkumpul.
    """
    def current(series):
        now = time.time()
        return [m for m in insist(api.markets, series, "open", 20)[0]
                if m.open_ts <= now < m.close_ts]

    btc = Asset(True, "BTC")
    ws = Stream(api, lambda name, *x: name == "BRTI" and btc.on_index(*x))
    try:
        books = sorted(m.ticker for s in ("KXBTC15M", "KXETH15M", "KXSOL15M")
                       for m in current(s))
        if not books:
            print("• WebSocket belum bisa diuji: tidak ada pasar yang buka")
            return
        print(f"  Menguji WebSocket, paling lama {wait} detik…", flush=True)
        ws.want = frozenset(books)
        ws.start()
        got, end = [], time.time() + wait
        while time.time() < end and "ditolak" not in ws.state \
                and not (ws.on and len(got) >= 10 * len(books)):
            time.sleep(PAUSE)
            try:
                if ws.alive:
                    asked = time.time()
                    for t, b in api.books(books).items():
                        ws.check(t, b, asked)
            except (requests.RequestException, KalshiError):
                time.sleep(1)
            got = [x for b in list(ws.books.values()) for x in b.score]
        if not got:
            print(f"✗ WebSocket {ws.state}. Bot tetap jalan lewat REST.")
            return
        ms = ws.info()["ms"]
        print("✓ WebSocket tersambung"
              + ("" if ms is None else f", kabar tiba {ms} ms"))
        print(f"{'✓' if sum(got) >= 0.8 * len(got) else '✗'} Buku order cocok "
              f"dengan REST: {sum(got)} dari {len(got)}", flush=True)
        began, m = time.time(), None
        while not btc.sure and time.time() - began < (
                more if ws.first else min(more, 10)):
            note(f"  Harga resmi: terkumpul {min(60, ws.fill)} dari 60 detik…")
            time.sleep(4 * PAUSE if btc.means else PAUSE)
            try:
                if not m or m.close_ts <= time.time():  # ronde bisa berganti
                    m = next(iter(current("KXBTC15M")), None)
                if m and btc.means:
                    btc.on_live(api.live(m.event))
            except (requests.RequestException, KalshiError):
                pass
        note()
        if btc.sure:
            print("✓ Harga resmi BTC sama persis dengan Kalshi"
                  + (f"\n  (nomor detiknya digeser {btc.shift})"
                     if btc.shift else ""))
            lost = [c for c in LEAD if index_name(c) not in ws.first]
            if lost:
                print(f"! Belum ada harga resmi untuk {', '.join(lost)}")
            return
        print("✗ Harga resmi " + (
            f"beda {btc.off * 1e4:.2f} bp dari REST" if btc.off is not None else
            "tidak datang dari Kalshi" if not ws.first else
            "belum bisa dicocokkan\n  (jamnya beda "
            f"{btc.index[0] - time.time():+.0f} detik)" if ws.fill >= 60 else
            f"baru terkumpul {ws.fill} dari 60 detik"))
        print("  Untuk itu bot tetap memakai cara lama.")
    except KeyboardInterrupt:
        note()
        print("• Uji dilewati")
    finally:
        ws.stop.set()


def main(cfg, env=config.BASE / ".env"):
    print("PASANG API KEY KALSHI\n"
          "Kunci hanya disimpan di VPS ini. Yang Anda\n"
          "tempel tidak ditampilkan di layar.")
    if Kalshi(cfg.key_id, cfg.key_path).key:
        print(f"\nSekarang terpasang: Key ID {cfg.key_id[:8]}…\n"
              "Menempel yang baru akan menggantikannya.\n"
              "Batal: Ctrl+C")
    try:
        kid, pem = silent(lambda: ask(iter(sys.stdin.readline, "")))
    except KeyboardInterrupt:
        raise SystemExit("\nDibatalkan. Tidak ada yang disimpan.") from None
    api = Kalshi()
    api.key_id, api.key = kid, load_key(pem)
    print("\nMemeriksa ke Kalshi…", flush=True)
    try:
        name, scopes = api.key_info()
        full = can_buy(scopes)
        print(f"✓ Kalshi menerima kunci ini{f' ({name})' if name else ''}")
        print("  Izin: " + ("baca dan beli" if full else "hanya baca"))
        if cfg.mode == "live" and not full:
            print("! MODE=live butuh kunci yang juga boleh membeli.")
    except KalshiError as e:
        if e.status != 403:  # 403: kunci sah tapi izinnya terbatas
            raise SystemExit(f"✗ {explain(e)}\n  Tidak ada yang disimpan.")
        print("✓ Kalshi mengenal kunci ini (izin terbatas)")
    except requests.RequestException as e:
        raise SystemExit(f"✗ Kalshi tidak terjangkau: {str(e)[:120]}")
    save(kid, pem, cfg.key_path, env)
    print("✓ Kunci disimpan")
    try:
        probe(api)
    except (requests.RequestException, KalshiError, ValueError) as e:
        print(f"• Uji terhenti: {str(e)[:120]}")
    restart()
    test = cfg.mode == "live" and cfg.trial_usd > 0
    print("\nMode: " + (
        "UANG ASLI. Order baru dikirim setelah bukti untung." if cfg.full else
        " dan\n".join([f"uji uang asli, batas rugi ${cfg.trial_usd:.2f}"] * test
                      + ["martingale uang asli, batas rugi "
                         f"${cfg.martingale_usd:.2f}"] * cfg.flips) + "."
        if test or cfg.flips else "simulasi. Bot tidak akan membeli apa pun."))
