"""python -m kbot [run|status|pantau|cek|latih]"""
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests

from . import config, ui
from .kalshi import Kalshi, KalshiError

HELP = """Perintah:
  python -m kbot run      jalankan bot
  python -m kbot status   ringkasan sekali
  python -m kbot pantau   dasbor langsung
  python -m kbot cek      tes koneksi, API key, saldo
  python -m kbot web      tautan website
  python -m kbot latih    uji & latih ulang dari riwayat"""


def setup_log(cfg):
    Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
    fmt = "%(asctime)s %(levelname)s %(message)s"
    logging.basicConfig(level=logging.INFO, format=fmt, handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(f"{cfg.data_dir}/bot.log", maxBytes=2_000_000,
                            backupCount=3)])


def check(cfg):
    api = Kalshi(cfg.key_id, cfg.key_path)
    ms, _ = api.markets("KXBTC15M")
    print(f"✓ Kalshi terhubung, {len(api.series_15m())} seri 15 menit")
    from .feed import Binance
    print(f"✓ Binance terhubung, BTC ${Binance().prices(['BTC'])['BTC']:,.2f}")
    if not api.key:
        print("• API key belum diisi (tidak perlu untuk MODE=paper)")
        return
    shard = ms[0].exchange_index if ms else 0
    here, total = api.balance(shard), api.balance(None)
    print(f"✓ API key valid. Saldo ${total:.2f}")
    print(f"  Bisa dipakai di pasar kripto 15 menit: ${here:.2f}")
    if here < 1 <= total:
        print("! Saldo ada di shard lain; pindahkan dulu antar shard.")


def load_seeds(cfg):
    out = {}
    for p in (config.BASE / "seed.json", Path(cfg.data_dir) / "seed.json"):
        if p.exists():
            out.update(json.loads(p.read_text()))
    return out


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd not in ("run", "status", "pantau", "cek", "latih", "web"):
        print(HELP)
        return
    cfg = config.load()
    if cmd == "cek":
        try:
            check(cfg)
        except (requests.RequestException, KalshiError, OSError, ValueError) as e:
            raise SystemExit(f"✗ {str(e)[:200]}")
    elif cmd == "web":
        import subprocess
        from .store import Store
        from .web import token
        key = token(Store(f"{cfg.data_dir}/kbot.db"))
        ips = subprocess.run(["hostname", "-I"], capture_output=True,
                             text=True).stdout.split()
        print("Buka di browser (jangan bagikan tautan ini):")
        print(f"http://{ips[0] if ips else 'IP-VPS'}:{cfg.web_port}/?k={key}")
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
        Engine(cfg, seeds=load_seeds(cfg)).run()


if __name__ == "__main__":
    main()
