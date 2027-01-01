"""python -m kbot [run|status|pantau|saldo|cek|kunci|asli|simulasi|telegram|web|
latih]"""
import json
import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests

from . import config, ui
from .kalshi import Kalshi, KalshiError

HELP = """Perintah:
  python -m kbot run      jalankan bot
  python -m kbot status   ringkasan sekali
  python -m kbot pantau   dasbor langsung
  python -m kbot saldo    saldo asli di Kalshi (saldo web: juga di website)
  python -m kbot cek      tes koneksi, API key, saldo, WebSocket
  python -m kbot kunci    pasang API key Kalshi
  python -m kbot asli     uji uang asli kecil, dengan batas rugi
  python -m kbot asli langsung   sama, tanpa menunggu simulasi
  python -m kbot asli yakin      satu pasar per ronde, di akhir ronde
  python -m kbot asli tengah     unggulan di tengah ronde, 95-99 sen
  python -m kbot asli 5          uang asli di pasar 5 menit
  python -m kbot asli martingale arah kuat BTC 15 menit, dengan flip
  python -m kbot simulasi berhenti memakai uang asli
  python -m kbot simulasi yakin  berhenti hanya di mode yakin
  python -m kbot simulasi tengah berhenti hanya di mode tengah
  python -m kbot simulasi 5      berhenti hanya di pasar 5 menit
  python -m kbot simulasi martingale  berhenti hanya di martingale
  python -m kbot telegram kabar uang asli ke bot Telegram Anda
  python -m kbot telegram mati   berhenti mengirim kabar
  python -m kbot web      alamat website
  python -m kbot latih    uji otak bot di riwayat terbaru"""

WORDS = {"asli": ("langsung", "yakin", "tengah", "5", "martingale"),
         "simulasi": ("yakin", "tengah", "5", "martingale"),
         "saldo": ("web", "tutup"), "telegram": ("mati",)}


class Masked(logging.Formatter):
    """Token Telegram tidak pernah masuk ke log, juga lewat isi kesalahan."""

    def __init__(self, fmt, secret):
        super().__init__(fmt)
        self.secret = secret

    def format(self, record):
        text = super().format(record)
        return text.replace(self.secret, "***") if self.secret else text


def setup_log(cfg):
    Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
    where = [logging.StreamHandler(),
             RotatingFileHandler(f"{cfg.data_dir}/bot.log", maxBytes=2_000_000,
                                 backupCount=3)]
    for x in where:
        x.setFormatter(Masked("%(asctime)s %(levelname)s %(message)s",
                              cfg.telegram_token))
    logging.basicConfig(level=logging.INFO, handlers=where)


def speed(fn, n=5):
    """Waktu bolak-balik yang biasa, dalam milidetik."""
    took = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        took.append(time.perf_counter() - t)
    return sorted(took)[n // 2] * 1000


def check(cfg):
    api = Kalshi(cfg.key_id, cfg.key_path)
    ms, _ = api.markets("KXBTC15M")
    mins = [s["mins"] for s in api.short_series()]
    print(f"✓ Kalshi terhubung: {mins.count(15)} seri 15 menit,\n"
          f"  {mins.count(5)} seri 5 menit")
    from .feed import Binance
    bin_ = Binance()
    print(f"✓ Binance terhubung, BTC ${bin_.prices(['BTC'])['BTC']:,.2f}")
    if ms:
        near = speed(lambda: api.books([ms[0].ticker]))
        print(f"✓ Kecepatan: Kalshi {near:.0f} ms, "
              f"Binance {speed(lambda: bin_.prices(['BTC'])):.0f} ms")
        if near > 150:
            print("! VPS ini jauh dari server Kalshi. Bot butuh cepat; VPS di "
                  "Amerika Serikat lebih baik.")
    if cfg.telegram_token and cfg.telegram_chat:
        from .telegram import probe as ping
        print(ping(cfg))
    if not api.key:
        print(f"• {api.key_error}. Bot tetap jalan (simulasi)."
              "\n  Pasang agar lebih cepat: kbot kunci")
        return
    from .kunci import explain, probe
    shard = ms[0].exchange_index if ms else 0
    try:
        here, total = api.balance(shard), api.balance(None)
    except KalshiError as e:
        print(f"✗ API key: {explain(e)}")
        return
    print(f"✓ API key valid. Saldo ${total:.2f}")
    print(f"  Bisa dipakai di pasar kripto: ${here:.2f}")
    if here < 1 <= total:
        print("! Saldo ada di shard lain; pindahkan dulu antar shard.")
    if cfg.stream:
        probe(api)


def load_seeds():
    """Bekal belajar dari riwayat, ikut di repo."""
    p = config.BASE / "seed.json"
    return json.loads(p.read_text()) if p.exists() else {}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd not in ("run", "status", "pantau", "saldo", "cek", "kunci",
                   "asli", "simulasi", "telegram", "latih", "web"):
        print(HELP)
        return
    cfg = config.load()
    if cmd == "cek":
        try:
            check(cfg)
        except (requests.RequestException, KalshiError, OSError, ValueError) as e:
            raise SystemExit(f"✗ {str(e)[:200]}")
    elif cmd == "kunci":
        from .kunci import main as install_key
        install_key(cfg)
    elif cmd in WORDS:
        more = sys.argv[2:]
        if more == ["5", "menit"]:
            more = ["5"]
        if more and (len(more) > 1 or more[0] not in WORDS[cmd]):
            raise SystemExit(f"✗ kbot {cmd} tidak mengenal: {' '.join(more)}")
        from . import asli, saldo, telegram
        own = {"5": (asli.five, asli.stop_five),
               "tengah": (asli.middle, asli.stop_middle),
               "martingale": (asli.flips, asli.stop_flips)}
        if more and more[0] in own:
            own[more[0]][cmd == "simulasi"](cfg)
        elif cmd == "asli":
            asli.main(cfg, now=more == ["langsung"], sure=more == ["yakin"])
        elif cmd == "simulasi":
            (asli.stop_sure if more == ["yakin"] else asli.stop)(cfg)
        else:
            {"saldo": saldo, "telegram": telegram}[cmd].main(cfg, *more)
    elif cmd == "web":
        import subprocess
        if not cfg.web_port:
            raise SystemExit("Website dimatikan (WEB_PORT=0 di .env)")
        ips = subprocess.run(["hostname", "-I"], capture_output=True,
                             text=True).stdout.split()
        print(f"Buka di browser: "
              f"http://{ips[0] if ips else 'IP-VPS'}:{cfg.web_port}")
    elif cmd == "latih":
        from .latih import main as train
        train(cfg)
    elif cmd == "status":
        ui.show(cfg)
    elif cmd == "pantau":
        try:
            ui.show(cfg, watch=True)
        except KeyboardInterrupt:
            pass
    else:
        from .engine import Engine
        setup_log(cfg)
        Engine(cfg, seeds=load_seeds()).run()


if __name__ == "__main__":
    main()
