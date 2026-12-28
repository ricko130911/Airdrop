"""kbot asli [langsung|yakin]: uji uang asli kecil dengan batas rugi.

langsung: tanpa menunggu simulasi. yakin: satu pasar per ronde, di akhir ronde,
hanya arah yang hampir pasti, modal lebih besar. kbot simulasi: kembali.

Uji ini hanya menyala lewat perintah ini, setelah pengguna mengetik SETUJU.
"""
import math
import time
import uuid

import requests

from . import config, strategy as st
from .kalshi import Kalshi, KalshiError, fee
from .kunci import can_buy, explain, insist, restart, settings
from .store import Store

FUND = "kalshi.com/account/exchange-indexes"
SMALL = """UJI UANG ASLI
Bot membeli sungguhan, tapi kecil:
• 1 kontrak per pasar, di bawah $1
• hanya pasar kripto
• berhenti sendiri di batas rugi
Untungnya BELUM terbukti. Pakai hanya
uang yang siap hilang.
"""
BIG = f"""UJI UANG ASLI: MODE YAKIN
• satu pasar kripto per ronde, selain BTC
• hanya di {st.SURE["max_left"] // 60} menit terakhir ronde
• beberapa kali sehari, kadang tidak ada
  sama sekali
• hanya kalau bot hampir pasti benar dan
  harganya {100 * st.SURE["min_price"]:.0f} sen atau lebih
• dilewati kalau harganya baru naik {100 * st.JUMP:.0f} sen
  atau lebih dalam {st.CALM} detik terakhir
• benar: untung sekitar 5% dari modal
• salah: hampir seluruh modal hilang
• berhenti sendiri di batas rugi
Satu yang salah menghapus 19 kemenangan.
Angka di bawah ini dari 25.000 ronde lama
(Maret-Desember 2026), BELUM terbukti
dengan uang asli. Pakai hanya uang yang
siap hilang.
Saran: batas rugi minimal dua kali modal,
supaya sekali salah belum habis.
"""
LEVELS = """
Seberapa sering membeli?
1 = biasa: kalau bot yakin 95% ke atas.
    3 kali sehari, salah 1 dari 61.
2 = lebih sering: yakin 94,5% ke atas.
    5 kali sehari, salah 1 dari 38.
Impasnya salah 1 dari 20. Dengan modal
$10 untungnya $0,50-1,10 sehari (1) atau
$0,60-1,20 sehari (2). Tapi di hari
pertama sesudah uji itu (28 Desember)
salahnya 2 dari 4 (1) dan 3 dari 9 (2).
(Enter = 1): """
START = f"""
Kapan mulai memakai uang asli?
1 = otomatis: selama {st.RECENT} pembelian simulasi
    terakhir tidak rugi. Menunggu sekitar
    1-2 minggu, dan jeda sendiri kalau
    simulasinya rugi lagi.
2 = sekarang juga. Satu-satunya rem
    adalah batas rugi.
(Enter = 1): """
GROWTH = f"""
Modal per ronde?
1 = tumbuh: {100 * st.GROW:g}% dari sisa batas rugi.
    Naik sendiri sesudah untung, turun
    sendiri sesudah rugi.
2 = tetap.
(Enter = 1): """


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


def ask(what, low, top, usual):
    """Jumlah dolar pilihan pengguna, dari low sampai top."""
    for _ in range(3):
        text = input(f"\n{what} dalam dolar, {low:g}-{top:g}\n"
                     f"(Enter = {usual:g}): ").strip().lstrip("$")
        try:
            usd = float(text.replace(",", ".")) if text else float(usual)
        except ValueError:
            usd = 0
        if low <= usd <= top:
            return usd
        print(f"✗ Isi angka {low:g} sampai {top:g}")
    raise SystemExit("Dibatalkan. Tidak ada yang diubah.")


def second(text):
    """Pertanyaan berpilihan 1 atau 2 (Enter = 1). -> True kalau 2"""
    for _ in range(3):
        word = input(text).strip()
        if word in ("", "1", "2"):
            return word == "2"
        text = "✗ Isi 1 atau 2: "
    raise SystemExit("Dibatalkan. Tidak ada yang diubah.")


def wrongs(usd, bet, price):
    """Berapa kali salah, tanpa pernah benar, sampai batas rugi habis.

    Sisa yang kurang dari modal tetap dipakai dengan jumlah lebih kecil, sama
    seperti Engine.live_buy.
    """
    n, unit = 0, price + fee(price, 1)
    while usd >= unit:
        usd -= max(1, int(min(bet, usd) / unit)) * unit
        n += 1
    return n


def main(cfg, env=config.BASE / ".env", now=False, sure=False):
    least = cfg.gate_trades
    print(BIG if sure else SMALL, flush=True)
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
    if not sure:  # simulasi cara biasa tidak berkata apa-apa tentang mode yakin
        print(f"Simulasi kripto: {n} transaksi selesai"
              + (f",\n  rata-rata {100 * sum(v for _, v in done) / n:+.2f} "
                 f"sen per kontrak (t = {st.evidence(done):.1f})" if n else ""))
        print("Mulai LANGSUNG: tanpa menunggu simulasi,\n"
              "dan tidak jeda walau simulasinya rugi.\n"
              "Satu-satunya rem adalah batas rugi." if now else
              f"Uang asli baru dipakai setelah {least}\n"
              "transaksi simulasi, dan hanya selama\n"
              f"{least} yang terakhir tidak rugi.", flush=True)
    top, bet, level, grow, ends = math.floor(cash), 0, 0, False, ""
    low, usual = 1, 5
    try:
        if sure:
            level = st.OFTEN if second(LEVELS) else st.SURE["min_sure"]
            now = second(START)
            # Modal awalnya minimal $1, kira-kira harga satu kontrak.
            grow = top * st.GROW >= 1 and not second(GROWTH)
            if grow:
                low, usual = math.ceil(1 / st.GROW), 20
            else:
                most = min(top, cfg.max_trade_usd)
                low = bet = ask("Modal per ronde", 1, most, most)
        usd = ask("Batas rugi total", low, top,
                  max(low, min(cfg.trial_usd or usual, top)))
        if grow:
            bet = usd * st.GROW
            print(f"\nModal mulai ${bet:.2f} per ronde, lalu ikut\n"
                  f"hasilnya, paling tinggi ${cfg.daily_loss_usd:g}.")
        elif sure:
            ends = (f":\nsekitar {wrongs(usd, bet, cfg.max_price)} kali salah, "
                    "lalu berhenti")
        word = input(f"\nRugi paling banyak ${usd:.2f}{ends}.\n"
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
             TRIAL_FROM=int(time.time()), TRIAL_NOW=int(now),
             TRIAL_BET=f"{bet:g}", TRIAL_SURE=f"{level:g}",
             TRIAL_GROW=int(grow))
    restart()
    if sure:
        note = (f"Modal {'mulai' if grow else 'per ronde'} ${bet:.2f}.\n  "
                + ("Bot membeli di akhir ronde, kalau\n"
                   "  arahnya sudah hampir pasti." if now else
                   "Sekarang simulasi dulu. Uang asli baru\n"
                   f"  dipakai selama {st.RECENT} pembelian simulasi\n"
                   "  terakhir tidak rugi. Itu berjalan sendiri."))
    else:
        cfg.trial_now = int(now)
        state, why = st.trial_gate(done, cfg)
        note = ("Bot membeli mulai sekarang." if state == "aktif" else
                f"Sekarang {why}.\n  Setelah itu mulai sendiri.\n"
                "  Tanpa menunggu: kbot asli langsung")
    print(f"✓ Uji uang asli {'siap' if sure and not now else 'menyala'}, "
          f"batas rugi ${usd:.2f}\n  {note}\n\n"
          "Lihat hasilnya: kbot status\n"
          "Berhenti kapan saja: kbot simulasi")


def stop(cfg, env=config.BASE / ".env"):
    settings(env, MODE="paper", TRIAL_USD=0, TRIAL_NOW=0, TRIAL_BET=0,
             TRIAL_SURE=0, TRIAL_GROW=0)
    restart()
    print("✓ Kembali ke simulasi. Bot tidak membeli\n"
          "  lagi. Yang sudah terbeli selesai sendiri\n"
          "  saat pasarnya tutup.")
