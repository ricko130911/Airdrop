"""kbot asli [langsung|yakin|tengah|5|martingale]: uang asli dengan batas rugi.

langsung: tanpa menunggu simulasi. yakin: satu pasar per ronde, di akhir ronde,
hanya arah yang hampir pasti, modal lebih besar. tengah: yang dijagokan pasar di
tengah ronde. 5: pasar 5 menit, dengan cara mode yakin. Keduanya punya modal
sendiri. martingale: BTC 15 menit, hanya arah yang sudah kuat di tengah ronde,
dengan flip pengaman kalau arah itu patah, dan batas rugi sendiri.
kbot simulasi [yakin|tengah|5|martingale]: kembali, semuanya atau satu cara.

Uji ini hanya menyala lewat perintah ini, setelah pengguna mengetik SETUJU.
"""
import math
import time
import uuid
from dataclasses import dataclass

import requests

from . import config, strategy as st
from .kalshi import Kalshi, KalshiError, fee
from .kunci import can_buy, explain, insist, restart, settings
from .martingale import (BREAK, EARLY, FIRM, HELD, LATE, LOW, SPAN, TOP, TRIED,
                         Martingale, past)
from .martingale_asli import Real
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
FIVE = f"""UANG ASLI DI PASAR 5 MENIT
• sekarang baru ada BTC; koin lain ikut
  dibeli kalau Kalshi membukanya
• hanya di {st.SURE["max_left"] // 60} menit terakhir ronde, kalau
  bot yakin {100 * st.SURE["min_sure"]:.0f}% ke atas dan harganya
  {100 * st.SURE["min_price"]:.0f}-95 sen
• perkiraan 2-5 pembelian sehari
• benar: untung sekitar 5% dari modal
• salah: hampir seluruh modal hilang
• jeda sendiri selama hasil terakhirnya
  rugi; simulasinya jalan terus, dan uang
  asli lanjut lagi sesudah hasilnya pulih
• berhenti sendiri di batas rugi
Impasnya salah 1 dari 20. Pasar ini baru
dibuka 29 Desember: sampai 31 Desember
cara ini membeli 6 kali, semuanya benar.
Itu terlalu sedikit untuk jadi bukti. Di
BTC 15 menit cara yang sama salah 1 dari
18, jadi tidak untung. Pakai hanya uang
yang siap hilang.
"""
MIDDLE = f"""UANG ASLI DI MODE TENGAH
• membeli arah yang dijagokan pasar di
  tengah ronde 15 menit: sisa 11:00,
  10:00, 9:00, dan 8:00
• hanya kalau harganya {100 * st.MIDDLE["min_price"]:.0f} sampai {100 * st.MIDDLE["max_price"]:.0f} sen
• hanya {", ".join(st.MID_COINS)}
• paling banyak {st.PER_ROUND} koin per ronde
• benar: untung 1 sampai 5% dari modal
• salah: hampir seluruh modal hilang
• berhenti sendiri di batas rugi
Di 305 hari data lama dengan modal $2:
total +$110, untung di 8 dari 11 bulan dan
2 dari 3 hari, tapi sempat turun $26 dulu.
27 sampai 30 Desember 2026: rugi $5.
Modal $10 berarti 5 kalinya, untung dan
ruginya. Belum terbukti dengan uang asli,
jadi mulai dari $2.
"""
FLIPS = f"""UANG ASLI: MARTINGALE BTC 15 MENIT
• membeli arah yang sudah kuat: harganya
  {100 * LOW:.0f}-{100 * TOP:.0f} sen di sisa {EARLY // 60}:00-{LATE // 60}:00, dan sudah
  {100 * FIRM:.0f} sen ke atas selama {HELD} detik
• sekitar 8 kali sehari, ronde yang lain
  dilewati
• flip pengaman: kalau harga jualnya jatuh
  ke {100 * BREAK:.0f} sen, sisi lain dibeli sama
  banyak. Ruginya terpotong sekitar
  separuh, lalu ronde itu selesai
• batas ruginya sendiri, tidak dicampur
  dengan mode yang lain
Dicoba di {TRIED} ronde BTC asli,
{SPAN}.
Itu hitungan di data lama, bukan janji:
mode yakin juga bagus di data lama, lalu
rugi dengan uang asli. Pakai hanya uang
yang siap hilang.
"""
LEVELS = """
Seberapa sering membeli?
Angkanya menang : kalah di data lama.
1 = biasa, kalau bot yakin 95% ke atas:
    3 kali sehari, 100 : 2
2 = lebih sering, yakin 94,5% ke atas:
    5 kali sehari, 100 : 3
3 = paling jarang salah, 95,5% ke atas:
    1-2 kali sehari, 100 : 1
Impasnya 100 : 5. Dengan modal $10
untungnya $0,50-1,10 sehari (1),
$0,60-1,20 (2), atau $0,25-0,60 (3).
Tapi 27-31 Desember jauh lebih buruk:
17 : 3 (1), 29 : 4 (2), dan 7 : 1 (3).
(Enter = 1): """
START = f"""
Kapan mulai memakai uang asli?
1 = otomatis: selama {st.RECENT} pembelian simulasi
    terakhir tidak rugi. Menunggu sekitar
    {{}} minggu, dan jeda sendiri kalau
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
KEEP = """
Pasar 15 menit yang sedang berjalan?
1 = tetap membeli juga.
2 = berhenti; uang asli hanya di pasar
    5 menit.
(Enter = 1): """


@dataclass(frozen=True)
class Side:
    """Jalur yang modalnya sendiri, di samping pasar 15 menit yang biasa."""
    key: str      # modalnya di pengaturan
    word: str     # kbot asli ...
    name: str
    text: str     # yang dibaca pengguna sebelum memilih
    price: float  # harga di contoh modal
    mins: int = 15


PASAR5 = Side("trial_five", "5", "pasar 5 menit", FIVE, 0.95, 5)
TENGAH = Side("trial_mid", "tengah", "mode tengah", MIDDLE, 0.97)


def practice(cfg, mins=15, middle=False):
    """Sinyal simulasi kripto yang sudah selesai: [(ronde, laba per kontrak)]"""
    db = Store(f"{cfg.data_dir}/kbot.db")
    coins = {s["ticker"] for s in db.get("series") or []
             if s["avg60"] and s.get("mins", 15) == mins}
    since = 0 if middle else (db.get("sim") or {}).get(
        "proof5" if mins == 5 else "proof", 0)
    return [(o, v) for t, o, v in db.proof(since, middle)
            if t.split("-")[0] in coins]


def open_btc(api, mins=15):
    """Pasar BTC yang sedang buka. Saat ronde berganti, ditunggu sebentar:
    Kalshi menampilkan ronde baru 3 sampai 20 detik sesudah dibuka."""
    for i in range(20):
        now = time.time()
        for m in insist(api.markets, f"KXBTC{mins}M", "open", 20)[0]:
            if m.open_ts <= now < m.close_ts - 5:
                return m
        if i == 1:
            print("Menunggu ronde baru di Kalshi...", flush=True)
        time.sleep(2)
    raise SystemExit(f"✗ Pasar BTC {mins} menit sedang tidak buka.\n"
                     "  Coba lagi sebentar lagi. Tidak ada yang\n"
                     "  diubah.")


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


def pick(text, most=2):
    """Pertanyaan berpilihan 1 sampai `most` (Enter = 1)."""
    words = [str(i + 1) for i in range(most)]
    for _ in range(3):
        word = input(text).strip() or "1"
        if word in words:
            return int(word)
        text = f"✗ Isi {', '.join(words[:-1])} atau {words[-1]}: "
    raise SystemExit("Dibatalkan. Tidak ada yang diubah.")


def second(text):
    """Pertanyaan berpilihan 1 atau 2 (Enter = 1). -> True kalau 2"""
    return pick(text) == 2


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


def enter(cfg, mins=15):
    """Pastikan akunnya bisa membeli -> (api, saldo di bursa kripto)"""
    api = Kalshi(cfg.key_id, cfg.key_path)
    if not api.key:
        raise SystemExit(f"✗ {api.key_error}.\n  Pasang dulu: kbot kunci")
    try:
        if not can_buy(insist(api.key_info)[1]):
            raise SystemExit("✗ API key ini hanya boleh membaca. Buat yang\n"
                             "  boleh membeli, lalu: kbot kunci")
        cash = insist(api.balance, open_btc(api, mins).exchange_index)
    except KalshiError as e:
        raise SystemExit(f"✗ {explain(e)}")
    except requests.RequestException as e:
        raise SystemExit(f"✗ Kalshi tidak terjangkau\n  ({type(e).__name__})\n"
                         "Coba lagi sebentar lagi.")
    print(f"Saldo di bursa kripto: ${cash:.2f}")
    if cash < 1:
        raise SystemExit(f"✗ Kurang dari $1. Pindahkan saldo di\n  {FUND}")
    return api, cash


def agree(api, text, mins=15):
    """Tunggu kata SETUJU, lalu buktikan ordernya diterima Kalshi."""
    try:
        word = input(f"\n{text}.\nKetik SETUJU, atau Enter untuk batal: ")
    except (KeyboardInterrupt, EOFError):
        word = ""
        print()
    if word.strip().lower() != "setuju":
        raise SystemExit("Dibatalkan. Tidak ada yang diubah.")
    print()
    try:
        knock(api, open_btc(api, mins))  # ronde bisa sudah berganti
    except KalshiError as e:
        raise SystemExit(f"✗ Order uji ditolak:\n  {e.reason}\n"
                         "Tidak ada yang diubah.")
    except requests.RequestException as e:
        raise SystemExit(f"✗ Kalshi tidak menjawab\n  ({type(e).__name__})\n"
                         "Tidak ada yang diubah. Coba lagi.")


def main(cfg, env=config.BASE / ".env", now=False, sure=False):
    least = cfg.gate_trades
    print(BIG if sure else SMALL, flush=True)
    if cfg.mode == "live" and cfg.trial_usd > 0:
        print("! Uji sudah menyala. Kalau dimulai lagi,\n"
              "  batas ruginya dihitung dari nol.\n")
        for x in (TENGAH, PASAR5):
            if getattr(cfg, x.key) > 0:
                print(f"! {x.name.capitalize()} ikut memakai batas itu,\n"
                      f"  ${getattr(cfg, x.key):g} per pembelian.\n")
    if cfg.flips:
        print("! Martingale tetap memakai uang asli,\n"
              "  dengan batas ruginya sendiri.\n")
    api, cash = enter(cfg)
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
            level = {1: st.SURE["min_sure"], 2: st.OFTEN,
                     3: st.RARE}[pick(LEVELS, 3)]
            now = second(START.format("3" if level == st.RARE else "1-2"))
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
    except (KeyboardInterrupt, EOFError):
        print()
        raise SystemExit("Dibatalkan. Tidak ada yang diubah.")
    agree(api, f"Rugi paling banyak ${usd:.2f}{ends}")
    settings(env, MODE="live", TRIAL_USD=f"{usd:g}",
             TRIAL_FROM=int(time.time()), TRIAL_NOW=int(now),
             TRIAL_BET=f"{bet:g}", TRIAL_SURE=f"{level:g}",
             TRIAL_GROW=int(grow), TRIAL_MAIN=1)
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
          + ("Berhenti di sini saja: kbot simulasi yakin\n"
             "Berhenti semuanya: kbot simulasi" if sure else
             "Berhenti kapan saja: kbot simulasi"))


def remaining(cfg):
    """Sisa batas rugi uji yang sedang menyala -> (sisa, posisi berjalan)"""
    if cfg.mode != "live" or cfg.trial_usd <= 0:
        return 0.0, 0.0
    db = Store(f"{cfg.data_dir}/kbot.db")
    held = db.open_risk("live")
    return cfg.trial_usd + db.total("live", cfg.trial_from) - held, held


def side(cfg, env, way):
    """Uang asli di satu jalur sampingan.

    Uji yang sedang menyala tetap jalan, dan batas ruginya dipakai bersama.
    """
    print(way.text, flush=True)
    api, cash = enter(cfg, way.mins)
    on, (left, held) = cfg.mode == "live" and cfg.trial_usd > 0, remaining(cfg)
    if on and left < 1 <= left + held:
        raise SystemExit("! Batas ruginya sedang terpakai posisi yang\n"
                         "  berjalan. Coba lagi 15 menit lagi.\n"
                         "Tidak ada yang diubah.")
    share, more, top = on and left >= 1, {}, math.floor(cash)
    # Yang lain tetap seperti sekarang. Kalau uji baru dimulai: hanya jalur ini.
    rest = {k: getattr(cfg, k) if on else 0
            for k in ("trial_main", TENGAH.key, PASAR5.key) if k != way.key}
    # Untung selama uji ini ikut menambah yang bisa hilang sejak sekarang.
    gain = round(max(0.0, left + held - cfg.trial_usd), 2)
    if share:
        print("Batas rugi dipakai bersama pasar lain:\nsisa "
              f"${left - gain:.2f} dari ${cfg.trial_usd:.2f}"
              + (f", ditambah untung\n${gain:.2f} selama uji ini" if gain else ""))
    elif on:
        print("Batas rugi yang lama sudah habis.")
    done = practice(cfg, way.mins, way is TENGAH)
    if done:
        print(f"Simulasi {way.name.removeprefix('pasar ')}: {len(done)} "
              f"pembelian,\n  {sum(v > 0 for _, v in done)} benar")
    try:
        if way is PASAR5 and any(rest.values()) and second(KEEP):
            rest = dict.fromkeys(rest, 0)
        # Posisi yang sedang berjalan sebentar lagi kembali jadi saldo.
        most = math.floor(min(held + min(cash, left if share else cash),
                              cfg.max_trade_usd))
        print("\nContoh modal per pembelian:")
        unit = way.price + fee(way.price, 1)
        for usd in (1, 2, 5, 10):
            if usd <= most:
                n = int(usd / unit)
                print(f"${usd}: benar +${n * (1 - unit):.2f}, "
                      f"salah -${n * unit:.2f}")
        bet = ask("Modal per pembelian", 1, most, min(st.QUICK, most))
        if not share:
            left = ask("Batas rugi total", min(math.ceil(bet), top), top,
                       min(max(5 * bet, 5), top))
            more = {"TRIAL_USD": f"{left:g}", "TRIAL_FROM": int(time.time())}
            if not on:
                more.update(TRIAL_NOW=0, TRIAL_BET=0, TRIAL_SURE=0,
                            TRIAL_GROW=0)
    except (KeyboardInterrupt, EOFError):
        print()
        raise SystemExit("Dibatalkan. Tidak ada yang diubah.")
    also = any(rest.values())
    agree(api, f"Modal ${bet:.2f} per pembelian, rugi paling\n"
               f"banyak ${left:.2f}"
               + (" bersama pasar 15 menit" if also and way is PASAR5 else
                  " bersama yang lain" if also else "")
               + (f"\n(termasuk untung ${gain:.2f} tadi)" if gain else ""),
          way.mins)
    settings(env, MODE="live", **{way.key.upper(): f"{bet:g}"},
             **{k.upper(): f"{v:g}" for k, v in rest.items()}, **more)
    restart()
    state, why = st.quick_gate(done) if way is PASAR5 else ("aktif", "")
    print(f"✓ Uang asli menyala di {way.name},\n  ${bet:.2f} per pembelian"
          + (", mulai sekarang.\n" if state == "aktif" else
             f".\n  Sekarang {why}\n  di simulasi, lalu mulai sendiri.\n")
          + ("  Pasar 15 menit " if way is PASAR5 else "  Yang lain ")
          + ("tetap seperti biasa.\n" if also else "hanya simulasi"
             + (",\n  kecuali martingale.\n" if cfg.flips else ".\n"))
          + ("  Menyalakannya lagi: kbot asli yakin\n"
             if cfg.trial_bet and on and not also else "")
          + "\nLihat hasilnya: kbot status\n"
          f"Berhenti di sini saja: kbot simulasi {way.word}\n"
          "Berhenti semuanya: kbot simulasi")


def five(cfg, env=config.BASE / ".env"):
    side(cfg, env, PASAR5)


def middle(cfg, env=config.BASE / ".env"):
    side(cfg, env, TENGAH)


def flip_cost(goal, price):
    """Modal satu ronde di harga ini, untuk untung yang paling sedikit."""
    return Martingale(Store(":memory:"), 0.0, goal, 0.07, 0).least(price)


def flips(cfg, env=config.BASE / ".env"):
    """Martingale memakai uang asli, dengan batas rugi sendiri."""
    print(FLIPS, flush=True)
    only = {x.strip().upper() for x in cfg.only.split(",") if x.strip()}
    if only and "BTC" not in only:
        raise SystemExit("✗ BTC tidak diikuti bot (ONLY di .env).\n"
                         "Tidak ada yang diubah.")
    goal = cfg.martingale if cfg.martingale > 0 else config.Config.martingale
    if cfg.full:
        print("! Uang asli penuh (MODE=live) berhenti\n"
              "  selama martingale menyala.\n")
    api, cash = enter(cfg)
    if cfg.flips:
        won = Store(f"{cfg.data_dir}/kbot.db").flipped(cfg.martingale_from)
        print(f"! Sudah menyala, hasilnya {'-' if won < 0 else '+'}"
              f"${abs(won):.2f}.\n"
              "  Kalau dimulai lagi, dihitung dari nol.")
    # Paling sedikit cukup untuk satu ronde yang rugi, dan paling banyak sebesar
    # batas rugi harian.
    top = math.floor(min(cash, cfg.daily_loss_usd))
    few, many = flip_cost(goal, LOW + Real.slip), flip_cost(goal, TOP)
    low = max(5, math.ceil(many + 0.01))
    if top < low:
        raise SystemExit(f"✗ Butuh batas rugi ${low} atau lebih, tapi yang\n"
                         f"  bisa dipakai hanya ${top}.\n"
                         "Tidak ada yang diubah.")
    try:
        print(f"\nUntung per ronde: ${min(0.5, goal):.2f}"
              + f" sampai ${goal:.2f}" * (goal > 0.5) + "\n"
              f"Modal per ronde: ${few:.2f}-{many:.2f}"
              + ", lebih\nkalau separuh sisa batasnya cukup" * (goal > 0.5)
              + f"\nRugi maksimum ${cfg.daily_loss_usd:g} sehari tetap dihitung\n"
              "bersama uang asli di mode lain.")
        usd = ask("Batas rugi total", low, top, max(low, min(20, top)))
        _, size, win, plus, minus, broke, middle = past(goal, usd)
        print(f"\nDi data lama, dari 100 pembelian:\n"
              f"  {win} untung, jumlahnya +${plus}\n"
              f"  {100 - win} rugi, jumlahnya -${-minus}\n"
              f"Dengan batas ${size}, dalam 30 hari:\n"
              f"  {broke} dari 100 percobaan habis\n"
              f"  hasil yang di tengah {'-' if middle < 0 else '+'}"
              f"${abs(middle)}")
        print("\nBerhenti sendiri sesudah untung berapa?\n"
              "0 = jalan terus.", flush=True)
        most = ask("Untung", 0, 10 * usd, 0)
    except (KeyboardInterrupt, EOFError):
        print()
        raise SystemExit("Dibatalkan. Tidak ada yang diubah.")
    agree(api, f"Rugi paling banyak ${usd:.2f}, lalu berhenti"
          + (f".\nBerhenti juga sesudah untung ${most:.2f}" if most else ""))
    settings(env, MODE="live", MARTINGALE=f"{goal:g}",
             MARTINGALE_USD=f"{usd:g}", MARTINGALE_FROM=int(time.time()),
             MARTINGALE_STOP=f"{most:g}")
    restart()
    print("✓ Martingale memakai uang asli sekarang,\n"
          f"  batas rugi ${usd:.2f}.\n"
          "  Yang lain tetap seperti sebelumnya.\n\n"
          "Lihat hasilnya: kbot status\n"
          "Berhenti di sini saja:\n"
          "  kbot simulasi martingale\n"
          "Berhenti semuanya: kbot simulasi")


def active(cfg):
    """Yang memakai uang asli sekarang: {pengaturannya: (sebutan, perintah)}"""
    out, on = {}, cfg.mode == "live" and cfg.trial_usd > 0
    if on and cfg.trial_main:
        out["trial_main"] = (
            "1 kontrak per pasar 15 menit" if not cfg.trial_bet else
            "mode yakin, modal tumbuh" if cfg.trial_grow else
            f"mode yakin, ${cfg.trial_bet:g} per ronde", "yakin")
    for way, how in ((TENGAH, ""), (PASAR5, ",\n  dengan cara mode yakin")):
        usd = getattr(cfg, way.key)
        if on and usd > 0:
            out[way.key] = f"{way.name}, ${usd:g} per pembelian{how}", way.word
    if cfg.flips:
        out["martingale_usd"] = "martingale BTC 15 menit", "martingale"
    if cfg.full:
        out["mode"] = "semua pasar (MODE=live)", ""
    return out


def stop_only(cfg, env, key, name):
    """Hanya cara ini yang kembali ke simulasi. Sesudahnya disebutkan apa saja
    yang masih memakai uang asli."""
    rest = {k: v for k, v in active(cfg).items() if k != key}
    if not rest:
        return stop(cfg, env)
    new = {key.upper(): 0}
    if not any(k.startswith("trial") for k in rest):
        new.update(TRIAL_USD=0, TRIAL_MAIN=1)  # batas ruginya tidak dipakai lagi
    settings(env, **new)
    restart()
    print(f"✓ {name.capitalize()} kembali ke simulasi.\n"
          "  Yang sudah terbeli selesai sendiri saat\n"
          "  pasarnya tutup.\n\n"
          "Masih memakai uang asli, dan cara\nmenghentikannya:")
    for what, word in rest.values():
        print(f"• {what}:\n  {f'kbot simulasi {word}'.strip()}")
    if len(rest) > 1:
        print("• semuanya:\n  kbot simulasi")


def stop_sure(cfg, env=config.BASE / ".env"):
    small = "trial_main" in active(cfg) and not cfg.trial_bet
    stop_only(cfg, env, "trial_main", "uji 1 kontrak" if small else "mode yakin")


def stop_five(cfg, env=config.BASE / ".env"):
    stop_only(cfg, env, PASAR5.key, PASAR5.name)


def stop_middle(cfg, env=config.BASE / ".env"):
    stop_only(cfg, env, TENGAH.key, TENGAH.name)


def stop_flips(cfg, env=config.BASE / ".env"):
    stop_only(cfg, env, "martingale_usd", "martingale")


def stop(cfg, env=config.BASE / ".env"):
    settings(env, MODE="paper", TRIAL_USD=0, TRIAL_NOW=0, TRIAL_BET=0,
             TRIAL_SURE=0, TRIAL_GROW=0, TRIAL_FIVE=0, TRIAL_MID=0,
             TRIAL_MAIN=1, MARTINGALE_USD=0)
    restart()
    print("✓ Kembali ke simulasi. Bot tidak membeli\n"
          "  lagi. Yang sudah terbeli selesai sendiri\n"
          "  saat pasarnya tutup.")
