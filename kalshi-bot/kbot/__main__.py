"""python -m kbot [run|status|pantau|cek|latih]"""
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import config, ui
from .kalshi import Kalshi

HELP = """Perintah:
  python -m kbot run      jalankan bot
  python -m kbot status   ringkasan sekali
  python -m kbot pantau   dasbor langsung
  python -m kbot cek      tes koneksi, API key, saldo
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
    ms, _ = api.markets(cfg.series)
    print(f"✓ Kalshi terhubung, {len(ms)} pasar terbuka")
    from .feed import Feed
    print(f"✓ Coinbase terhubung, {len(Feed().candles())} lilin")
    if not api.key:
        print("• API key belum diisi (tidak perlu untuk MODE=paper)")
        return
    shard = ms[0].exchange_index if ms else 0
    here, total = api.balance(shard), api.balance(None)
    print(f"✓ API key valid. Saldo ${total:.2f}")
    print(f"  Bisa dipakai di BTC 15 menit: ${here:.2f}")
    if here < 1 <= total:
        print("! Saldo ada di shard lain. Lakukan 1 transaksi kecil BTC 15"
              "\n  menit lewat situs, atau pindahkan saldo antar shard.")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd not in ("run", "status", "pantau", "cek", "latih"):
        print(HELP)
        return
    cfg = config.load()
    if cmd == "cek":
        check(cfg)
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
        seed = config.BASE / "seed.json"
        Engine(cfg, seed=json.loads(seed.read_text())
               if seed.exists() else None).run()


if __name__ == "__main__":
    main()
