"""kbot asli [langsung]: uji uang asli kecil dengan batas rugi.

kbot simulasi: kembali. langsung: tanpa menunggu simulasi.

Uji ini hanya menyala lewat perintah ini, setelah pengguna mengetik SETUJU.
"""
import math
import time
import uuid

import requests

from . import config, strategy as st
from .kalshi import Kalshi, KalshiError
from .kunci import can_buy, explain, insist, restart, settings
from .store import Store

FUND = "kalshi.com/account/exchange-indexes"


def practice(cfg):
    """Sinyal simulasi kripto yang sudah selesai: [(ronde, laba per kontrak)]"""
    db = Store(f"{cfg.data_dir}/kbot.db")
    coins = {s["ticker"] for s in db.get("series") or [] if s["avg60"]}
    since = (db.get("sim") or {}).get("proof", 0)
    return [(o, v) for t, o, v in db.proof(since) if t.split("-")[0] in coins]


def open_btc(api):
    """Pasar BTC yang sedang buka."""
    now = time.time()
    for m in insist(api.markets, "KXBTC15M", "open", 20)[0]:
        if m.open_ts <= now < m.close_ts - 5:
            return m
    raise SystemExit("✗ Pasar BTC sedang tidak buka. Coba lagi\n"
                     "  sebentar lagi. Tidak ada yang diubah.")


def knock(api, m):
    """Kirim order sungguhan yang tidak mungkin terisi, lalu baca nasibnya.

    Beli 1 kontrak seharga 1 sen di sisi yang jauh lebih mahal: bursa menerima
    lalu langsung membatalkannya. Ini membuktikan izin, lokasi, saldo, format
    order, dan cara membaca hasilnya tanpa membeli apa pun.
    """
    asks = api.books([m.ticker])[m.ticker].top
    side = "yes" if (asks[0] or 1) >= (asks[1] or 1) else "no"
    tid, began = uuid.uuid4().hex, time.perf_counter()
    api.buy(m.ticker, side, 1, 0.01, tid, m.exchange_index)
    took = (time.perf_counter() - began) * 1000
    print(f"✓ Kalshi menerima order uji ({took:.0f} ms)", flush=True)
    for _ in range(5):
        time.sleep(1)
        try:
            found = api.outcome(m.ticker, side, tid)
        except (KalshiError, requests.RequestException):
            continue
        if found:
            print("✓ Nasibnya terbaca: "
                  + (f"terbeli {found[0]:g} kontrak, 1 sen" if found[0] else
                     "tidak ada yang dibeli"))
            return
    print("! Catatan ordernya belum terbaca. Bot hanya\n"
          "  akan mengirim 1 order per pasar.")


def ask_limit(cash, last=0):
    """Batas rugi pilihan pengguna, dari $1 sampai seluruh saldonya."""
    top = math.floor(cash)
    usual = min(last or 5, top)
    for _ in range(3):
        text = input(f"\nBatas rugi total dalam dolar, 1-{top}\n"
                     f"(Enter = {usual:g}): ").strip().lstrip("$")
        try:
            usd = float(text.replace(",", ".")) if text else float(usual)
        except ValueError:
            usd = 0
        if 1 <= usd <= top:
            return usd
        print(f"✗ Isi angka 1 sampai {top}")
    raise SystemExit("Dibatalkan. Tidak ada yang diubah.")


def main(cfg, env=config.BASE / ".env", now=False):
    least = cfg.gate_trades
    print("UJI UANG ASLI\n"
          "Bot membeli sungguhan, tapi kecil:\n"
          "• 1 kontrak per pasar, di bawah $1\n"
          "• hanya pasar kripto\n"
          "• berhenti sendiri di batas rugi\n"
          "Untungnya BELUM terbukti. Pakai hanya\n"
          "uang yang siap hilang.\n", flush=True)
    api = Kalshi(cfg.key_id, cfg.key_path)
    if not api.key:
        raise SystemExit(f"✗ {api.key_error}.\n  Pasang dulu: kbot kunci")
    try:
        if not can_buy(insist(api.key_info)[1]):
            raise SystemExit("✗ API key ini hanya boleh membaca. Buat yang\n"
                             "  boleh membeli, lalu: kbot kunci")
        cash = insist(api.balance, open_btc(api).exchange_index)
    except KalshiError as e:
        raise SystemExit(f"✗ {explain(e)}")
    except requests.RequestException as e:
        raise SystemExit(f"✗ Kalshi tidak terjangkau\n  ({type(e).__name__})\n"
                         "Coba lagi sebentar lagi.")
    if cfg.mode == "live" and cfg.trial_usd > 0:
        print("! Uji sudah menyala. Kalau dimulai lagi,\n"
              "  batas ruginya dihitung dari nol.\n")
    print(f"Saldo di bursa kripto: ${cash:.2f}")
    if cash < 1:
        raise SystemExit(f"✗ Kurang dari $1. Pindahkan saldo di\n  {FUND}")
    done = practice(cfg)
    n = len(done)
    print(f"Simulasi kripto: {n} transaksi selesai"
          + (f",\n  rata-rata {100 * sum(v for _, v in done) / n:+.2f} sen "
             f"per kontrak (t = {st.strength(done):.1f})" if n else ""))
    print("Mulai LANGSUNG: tanpa menunggu simulasi,\n"
          "dan tidak jeda walau simulasinya rugi.\n"
          "Satu-satunya rem adalah batas rugi." if now else
          f"Uang asli baru dipakai setelah {least}\n"
          "transaksi simulasi, dan hanya selama\n"
          f"{least} yang terakhir tidak rugi.", flush=True)
    try:
        usd = ask_limit(cash, cfg.trial_usd)
        word = input(f"\nRugi paling banyak ${usd:.2f}.\n"
                     "Ketik SETUJU, atau Enter untuk batal: ")
    except (KeyboardInterrupt, EOFError):
        word = ""
        print()
    if word.strip().lower() != "setuju":
        raise SystemExit("Dibatalkan. Tidak ada yang diubah.")
    print()
    try:
        knock(api, open_btc(api))  # dicari lagi: ronde bisa sudah berganti
    except KalshiError as e:
        raise SystemExit(f"✗ Order uji ditolak:\n  {e.reason}\n"
                         "Tidak ada yang diubah.")
    except requests.RequestException as e:
        raise SystemExit(f"✗ Kalshi tidak menjawab\n  ({type(e).__name__})\n"
                         "Tidak ada yang diubah. Coba lagi.")
    settings(env, MODE="live", TRIAL_USD=f"{usd:g}",
             TRIAL_FROM=int(time.time()), TRIAL_NOW=int(now))
    restart()
    cfg.trial_now = int(now)
    state, why = st.trial_gate(done, cfg)
    print(f"✓ Uji uang asli menyala, batas rugi ${usd:.2f}\n  "
          + ("Bot membeli mulai sekarang." if state == "aktif" else
             f"Sekarang {why}.\n  Setelah itu mulai sendiri.\n"
             "  Tanpa menunggu: kbot asli langsung")
          + "\n\nLihat hasilnya: kbot status"
            "\nBerhenti kapan saja: kbot simulasi")


def stop(cfg, env=config.BASE / ".env"):
    settings(env, MODE="paper", TRIAL_USD=0, TRIAL_NOW=0)
    restart()
    print("✓ Kembali ke simulasi. Bot tidak membeli\n"
          "  lagi. Yang sudah terbeli selesai sendiri\n"
          "  saat pasarnya tutup.")
