"""kbot saldo [web|tutup]: saldo asli di akun Kalshi.

Website bot terbuka untuk siapa pun yang tahu alamatnya. Karena itu saldo asli
baru tampil di sana kalau pemiliknya meminta (web), dan bisa ditutup lagi.
"""
import requests

from . import config
from .kalshi import Kalshi, KalshiError
from .kunci import explain, insist, restart, settings
from .store import Store


def look(cfg):
    """Tanya Kalshi sekarang juga, lalu tampilkan."""
    api = Kalshi(cfg.key_id, cfg.key_path)
    if not api.key:
        raise SystemExit(f"✗ {api.key_error}.\n  Pasang dulu: kbot kunci")
    try:
        total, each = insist(api.wallet)
        found = insist(api.markets, "KXBTC15M")[0]
    except KalshiError as e:
        raise SystemExit(f"✗ {explain(e)}")
    except requests.RequestException as e:
        raise SystemExit(f"✗ Kalshi tidak terjangkau\n  ({type(e).__name__})\n"
                         "Coba lagi sebentar lagi.")
    print(f"Saldo asli di Kalshi: ${total:.2f}")
    here = each.get(found[0].exchange_index) if found else None
    if here is not None:
        print(f"• di bursa kripto, dipakai bot: ${here:.2f}")
        print(f"• di bursa lain: ${total - here:.2f}")
    db = Store(f"{cfg.data_dir}/kbot.db")
    held = db.open_risk("live") + db.flip_risk()
    if held:
        print(f"• di luar itu, posisi berjalan: ${held:.2f}")


def main(cfg, word="", env=config.BASE / ".env"):
    if word != "tutup":
        look(cfg)
    if word:
        settings(env, WEB_SALDO=int(word == "web"))
        restart()
    print({"web": "✓ Saldo asli tampil di website. Siapa pun\n"
                  "  yang tahu alamatnya bisa ikut melihat.\n"
                  "  Tutup lagi: kbot saldo tutup",
           "tutup": "✓ Saldo asli tidak tampil di website."}.get(
        word, "\nTampilkan juga di website: kbot saldo web"
        if not cfg.web_saldo else "\nTutup di website: kbot saldo tutup"))
