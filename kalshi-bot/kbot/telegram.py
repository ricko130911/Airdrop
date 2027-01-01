"""kbot telegram [mati]: kabar uang asli ke bot Telegram milik sendiri.

Token bot itu seperti kata sandi dan ikut di alamat tiap pertanyaan ke Telegram.
Karena itu isi kesalahan jaringan, yang memuat alamatnya, tidak pernah
diteruskan: yang dicatat atau ditampilkan hanya jenisnya.

Pengirimnya (News) berjalan sendiri di samping bot dan hanya membaca database.
Telegram yang lambat, mati, atau menolak tidak menunda satu pembelian pun.
"""
import datetime as dt
import logging
import re
import secrets
import sys
import threading
import time
from zoneinfo import ZoneInfo

import requests

from . import config
from .kalshi import coin_of, is_five
from .kunci import restart, settings, silent
from .store import Store

log = logging.getLogger("bot")
TOKEN = re.compile(r"(?<!\d)\d{6,}:[A-Za-z0-9_-]{30,}")
WAIT = 180  # detik menunggu kodenya datang
REFUSED = (400, 401, 403, 404)  # hanya bisa dibereskan pemiliknya
PURCHASE, RESULT = 3600, 2 * 86400  # detik; yang lebih lama bukan kabar lagi
CHECK = 20  # detik menunggu order dicocokkan sebelum dikabarkan
LONG = 3500  # huruf per pesan; batas Telegram 4096
GAME = "MARTINGALE BTC"


class TelegramError(Exception):
    """code 0: tidak ada jawaban. wait: diminta menunggu sekian detik.
    sent: permintaannya sudah sampai, hanya jawabannya yang tidak datang."""

    def __init__(self, text, code=0, wait=0, sent=False):
        super().__init__(text)
        self.code, self.wait, self.sent = code, wait, sent


class Telegram:
    BASE = "https://api.telegram.org"
    PATIENCE = 5, 10  # detik menunggu sambungan, lalu jawabannya

    def __init__(self, token):
        self.url, self.http = f"{self.BASE}/bot{token}/", requests.Session()

    def call(self, method, **data):
        """Satu permintaan -> isi jawabannya, atau TelegramError."""
        code, answer, trouble = 0, None, None
        try:
            r = self.http.post(self.url + method, json=data,
                               timeout=self.PATIENCE)
            code = r.status_code
            answer = r.json()
        except (requests.RequestException, ValueError) as e:
            trouble = type(e)
        # Dimunculkan di luar `except`: kesalahan aslinya memuat tokennya.
        if not isinstance(answer, dict):
            if code:  # yang menjawab bukan Telegram-nya sendiri
                raise TelegramError(f"HTTP {code}", max(500, code))
            raise TelegramError(trouble.__name__, sent=issubclass(
                trouble, requests.ReadTimeout))
        if answer.get("ok"):
            return answer.get("result")
        more = answer.get("parameters") or {}
        raise TelegramError(
            str(answer.get("description") or f"HTTP {code}")[:120],
            answer.get("error_code") or code, more.get("retry_after") or 0)

    def name(self):
        return self.call("getMe")["username"]

    def send(self, chat, text):
        self.call("sendMessage", chat_id=chat, text=text)


# --- isi kabarnya ---
def money(v):
    v = round(v, 2)
    return f"{'-' if v < 0 else '+'}${abs(v):,.2f}"


def way(side):
    return "UP" if side == "yes" else "DOWN"


def bought(r, verb="Beli"):
    """Satu pembelian, dan sisa waktu rondenya saat itu."""
    left = max(0, int(r["close_ts"] - r["ts"]))
    return (f"{verb} {r['count']:g} {way(r['side'])} di "
            f"{100 * r['price']:.3g}¢, sisa {left // 60}:{left % 60:02}")


class News:
    """Kabar uang asli yang belum dikirim, dibaca dari database bot."""

    def __init__(self, cfg, stop=None):
        self.cfg, self.zone = cfg, ZoneInfo(cfg.tz)
        self.api = Telegram(cfg.telegram_token)
        self.stop = stop or threading.Event()
        self.born = time.time()
        self.db = None    # sambungannya dibuat di thread yang memakainya
        self.rest = 0.0   # tidak mengirim sebelum detik ini
        self.fails = 0    # berapa kali berturut-turut gagal
        self.said = None  # kegagalan terakhir yang sudah dicatat di log

    def run(self):
        while not self.stop.wait(2):
            try:
                self.db = self.db or Store(f"{self.cfg.data_dir}/kbot.db")
                self.step(time.time())
            except Exception:
                log.exception("Kesalahan di kabar Telegram")
                self.stop.wait(60)

    def step(self, now):
        """Kirim yang belum dikirim, satu pesan sekali jalan."""
        if now < self.rest:
            return
        news = self.events(now)
        if self.db.get("telegram") != self.cfg.telegram_chat:
            self.done(news, now)  # yang terjadi sebelum tersambung bukan kabar
            self.db.put("telegram", self.cfg.telegram_chat)
            return
        some, size = [], 0
        for key, text in news:
            size += len(text) + 2
            if some and size > LONG:
                break
            some.append((key, text))
        if not some:
            return
        try:
            self.api.send(self.cfg.telegram_chat,
                          "\n\n".join(text for _, text in some))
        except TelegramError as e:
            if not e.sent:  # kalau sudah sampai: jangan dikirim dua kali
                return self.failed(e, now)
        self.done(some, now)
        if self.said:
            log.info("Kabar Telegram lancar lagi")
        self.fails, self.said = 0, None

    def failed(self, e, now):
        self.fails += 1
        pause, hint = max(min(e.wait, 3600),
                          min(300, 5 * 2 ** min(self.fails, 6))), ""
        if e.code in REFUSED:
            pause, hint = 600, ". Perbaiki dengan: kbot telegram"
        self.rest = now + pause
        if str(e) != self.said:
            self.said = str(e)
            log.warning("Kabar Telegram tertunda: %s%s", e, hint)

    def told(self, key):
        return self.db.one("SELECT 1 FROM told WHERE id=?", key)

    def done(self, news, now):
        for key, _ in news:
            self.db.q("INSERT OR REPLACE INTO told VALUES(?,?)", key, now)

    def events(self, now):
        """[(kunci, pesan)] yang belum dikabarkan, urut waktunya."""
        found = sorted((*self.trades(now), *self.flips(now)),
                       key=lambda x: x[0])
        return [x[1:] for x in found] + list(self.states(now))

    def head(self, name, r, five=False):
        """Judul kabar: pasarnya dan jam rondenya."""
        start = r["close_ts"] - (300 if five else 900)
        hours = (dt.datetime.fromtimestamp(t, self.zone).strftime("%H.%M")
                 for t in (start, r["close_ts"]))
        return f"{name}, {'-'.join(hours)}"

    def trades(self, now):
        """Pembelian dan hasil semua jalur selain martingale."""
        for r in self.db.q(
                "SELECT t.*, lane, close_ts, result FROM trades t "
                "JOIN markets USING(ticker) LEFT JOIN lanes USING(ticker) "
                "WHERE mode='live' AND count>0 AND t.ts>? "
                "AND status IN ('filled','unsure')", now - RESULT):
            over, age = r["pnl"] is not None, now - r["ts"]
            key = f"{'hasil' if over else 'beli'}:{r['id']}"
            # Beberapa detik dulu: ordernya sedang dicocokkan dengan Kalshi.
            if not over and not 5 <= age <= PURCHASE or self.told(key):
                continue
            five = is_five(r["ticker"])
            coin = coin_of(r["ticker"].split("-")[0]).removesuffix("5m")
            name = self.head(f"{coin} {5 if five else 15} menit"
                             + " (tengah)" * (r["lane"] == "tengah"), r, five)
            if over:
                total = self.db.total("live", self.cfg.trial_from)
                yield r["close_ts"], key, (
                    f"{'✅' if r['pnl'] > 0 else '❌'} {name}: "
                    f"{money(r['pnl'])}\n{way(r['result'])} benar"
                    + (f". Uji uang asli sejak mulai {money(total)}"
                       if self.cfg.trial_usd > 0
                       and r["ts"] >= self.cfg.trial_from else ""))
                continue
            cost = r["count"] * r["price"] + r["fees"]
            yield r["ts"], key, (
                f"🛒 {name}\n{bought(r)}\n"
                f"Modal ${cost:.2f}. Benar {money(r['count'] - cost)}, "
                f"salah {money(-cost)}"
                + "\nBelum pasti, cek juga di Kalshi" * (r["status"] == "unsure"))

    def flips(self, now):
        """Martingale: posisi sesudah tiap pembelian, lalu hasil rondenya."""
        rounds = {}
        for r in self.db.q(
                "SELECT f.*, close_ts, result FROM flips_asli f "
                "JOIN markets USING(ticker) WHERE f.ts>? "
                "ORDER BY f.ts, f.rowid", now - RESULT):
            rounds.setdefault(r["ticker"], []).append(r)
        for ticker, deals in rounds.items():
            name, result = self.head(GAME, deals[0]), deals[0]["result"]
            have, cost, first = {"yes": 0, "no": 0}, 0.0, None
            for r in deals:
                if not r["count"]:
                    continue
                first = first or r["side"]
                have[r["side"]] += r["count"]
                cost += r["cost"]
                key, age = f"beli:{r['id']}", now - r["ts"]
                early = r["status"] in ("kirim", "jawab") and age < CHECK
                if result or early or age > PURCHASE or self.told(key):
                    continue
                up, down = have["yes"] - cost, have["no"] - cost
                icon, verb = (("🛒", "Beli") if r["side"] == first else
                              ("🔄", "Flip pengaman: beli"))
                yield r["ts"], key, (
                    f"{icon} {name}\n{bought(r, verb)}\n"
                    f"Posisi: UP {have['yes']:g}, DOWN {have['no']:g} kontrak, "
                    f"modal ${cost:.2f}\n"
                    + (f"Hasil ronde ini pasti {money(min(up, down))}"
                       if abs(up - down) < 0.5 else
                       f"Kalau UP benar {money(up)}, DOWN benar {money(down)}"))
            key = f"ronde:{ticker}"
            if (not result or not first or self.told(key)
                    or any(r["status"] in ("kirim", "jawab") for r in deals)):
                continue
            pnl, both = have[result] - cost, min(have.values()) > 0
            text = (f"{'✅' if pnl > 0 else '❌'} {name}: {money(pnl)}\n"
                    f"{way(result)} benar"
                    + ", sesudah flip pengaman" * both
                    + f". Punya UP {have['yes']:g}, DOWN {have['no']:g} "
                      f"kontrak, modal ${cost:.2f}")
            c = self.cfg
            if c.flips and deals[0]["ts"] >= c.martingale_from:
                total = self.db.flipped(c.martingale_from)
                text += (f"\nSejak mulai {money(total)}, sisa batas rugi "
                         f"${max(0, c.martingale_usd + total):.2f}")
            yield deals[0]["close_ts"], key, text

    def states(self, now):
        """Uang asli yang berhenti, jeda, atau ordernya ditolak."""
        view = self.db.get("view") or {}
        # Yang ditulis sebelum bot ini menyala: dari pengaturan yang lama.
        if view.get("ts", 0) <= max(self.born, now - 30):
            return
        day = dt.datetime.fromtimestamp(now, self.zone).strftime("%Y%m%d")
        game, trial = view.get("martingale") or {}, view.get("trial") or {}
        real, out = game.get("real") or {}, []
        state = real.get("state")
        if state in ("untung", "habis"):  # sekali saja
            out.append((f"{state}:{self.cfg.martingale_from:.0f}",
                        f"{'🏁' if state == 'untung' else '🛑'} {GAME} "
                        f"{real['why']}.\nHasilnya "
                        f"{money(game['balance'] - game['start'])}. Mulai "
                        "lagi: kbot asli martingale"))
        elif state in ("jeda", "salah"):  # paling banyak sekali sehari
            out.append((f"{real['why']}:{day}",
                        f"{'⏸' if state == 'jeda' else '⚠️'} {GAME} "
                        f"{real['why']}"))
        if trial.get("state") == "habis":
            out.append((f"uji:{self.cfg.trial_from:.0f}",
                        f"🛑 UJI UANG ASLI {trial['why']}.\n"
                        f"Hasilnya {money(trial['total'])}"))
        for name, why in ((GAME, real.get("refused")),
                          ("uji uang asli", trial.get("refused"))):
            if why:
                why = str(why)[:200]
                out.append((f"tolak:{name}:{why}:{day}",
                            f"⚠️ Kalshi menolak order {name}: {why}"))
        yield from (x for x in out if not self.told(x[0]))


def start(cfg, db, stop):
    """Nyalakan pengirimnya, kalau `kbot telegram` sudah dijalankan."""
    if cfg.telegram_token and cfg.telegram_chat:
        threading.Thread(target=News(cfg, stop).run, name="telegram",
                         daemon=True).start()
    elif db.get("telegram"):  # dinyalakan lagi nanti: mulai dari yang baru
        db.put("telegram", None)


# --- perintah ---
GUIDE = """
1. Buka @BotFather di Telegram.
   Sudah punya bot: kirim /mybots, pilih
   botnya, lalu API Token.
   Belum punya: kirim /newbot.
2. Salin tokennya, tempel di sini, Enter.
   Yang ditempel tidak ditampilkan.
"""
DROPPED = "Dibatalkan. Tidak ada yang diubah."


def read(lines):
    """Token di baris mana pun, juga dari seluruh pesan @BotFather."""
    said = False
    for line in lines:
        found = TOKEN.search(line)
        if found:
            return found[0]
        if not line.strip():
            if not said:
                return None
        elif not said:
            said = True
            print("• Itu belum tokennya. Bentuknya angka,\n"
                  "  titik dua, lalu huruf. Batal: Ctrl+C", flush=True)
    return None


def find(api, name):
    """Chat yang mengirim kode ini ke botnya; None kalau tidak ketemu.

    Kodenya memastikan kabarnya masuk ke orang yang menjalankan perintah ini,
    bukan ke orang lain yang kebetulan menyapa bot itu.
    """
    code = str(100_000 + secrets.randbelow(900_000))
    print("\n3. Buka alamat ini di HP, lalu tekan START:\n"
          f"https://t.me/{name}?start={code}\n"
          f"   Atau kirim angka {code} ke bot itu.\n"
          f"Menunggu, paling lama {WAIT // 60} menit...", flush=True)
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        pause = 1.5
        try:
            # Tanpa offset: pesan untuk program lain tidak ikut terhapus.
            for x in api.call("getUpdates", timeout=5):
                m = x.get("message") or {}
                if code in (m.get("text") or "").split():
                    print("✓ Kodenya diterima")
                    return m["chat"]["id"]
        except TelegramError as e:
            if e.code == 409:
                print("! Bot ini sedang dipakai program lain,\n"
                      "  jadi kodenya tidak terbaca dari sini.")
                return None
            if e.code in REFUSED:
                raise SystemExit(f"✗ Telegram menolak: {e}\n{DROPPED}")
            pause = max(3, min(e.wait, 60))
        time.sleep(pause)
    print("! Kodenya belum datang.")
    return None


def typed():
    """Nomor chat yang diketik sendiri; None: batal."""
    text = input("Ketik Chat ID Anda (angka), atau Enter\n"
                 "untuk batal lalu pakai bot baru\n"
                 "(/newbot di @BotFather): ").strip()
    return text if re.fullmatch(r"-?\d{2,20}", text) else None


def hello(api, chat):
    """Kirim pesan tes. -> berhasil?"""
    try:
        api.send(chat, "✅ Tersambung.\nKabar uang asli dari bot Kalshi masuk "
                       "ke sini: pembelian, posisi, dan hasil rondenya.")
    except TelegramError as e:
        print(f"✗ Pesan tes tidak terkirim:\n  {e}.\n"
              + ("  Tekan START di bot itu dulu, lalu ulangi."
                 if e.code in REFUSED else "  Coba lagi nanti."))
        return False
    print("✓ Pesan tes dikirim, cek Telegram Anda")
    return True


def probe(cfg):
    """Satu baris untuk `kbot cek`."""
    try:
        return f"✓ Telegram: @{Telegram(cfg.telegram_token).name()}"
    except TelegramError as e:
        return (f"✗ Telegram: {e}"
                + "\n  Perbaiki dengan: kbot telegram" * (e.code in REFUSED))


def main(cfg, word="", env=config.BASE / ".env"):
    on = bool(cfg.telegram_token and cfg.telegram_chat)
    if word == "mati":
        if on:
            settings(env, TELEGRAM_TOKEN="", TELEGRAM_CHAT="")
            restart()
        print("✓ Kabar Telegram mati, tokennya sudah\n"
              "  dihapus dari VPS ini." if on else
              "Kabar Telegram memang belum dipasang.")
        return
    print("KABAR KE TELEGRAM\n"
          "Tiap pembelian uang asli, posisinya, dan\n"
          "hasil rondenya dikirim ke bot Telegram\n"
          "Anda sendiri.")
    if on:
        now = probe(cfg)
        print(f"\nSekarang sudah terpasang:\n{now}")
        if now.startswith("✓"):
            hello(Telegram(cfg.telegram_token), cfg.telegram_chat)
        print("\nGanti bot: ikuti langkah di bawah.\n"
              "Biarkan seperti ini: tekan Enter.")
    print(GUIDE + "Token itu seperti kata sandi: jangan\n"
          "dikirim ke siapa pun, juga tidak ke chat.\n", flush=True)
    try:
        token = silent(lambda: read(iter(sys.stdin.readline, "")))
        if not token:
            print("Tidak ada yang diubah.")
            return
        api = Telegram(token)
        try:
            name = api.name()
        except TelegramError as e:
            raise SystemExit(
                "✗ Telegram tidak mengenal token ini.\n"
                "  Salin lagi dari @BotFather." if e.code in REFUSED else
                f"✗ Telegram tidak terjangkau\n  ({e}). Coba lagi nanti.\n"
                "Tidak ada yang diubah.")
        print(f"✓ Bot dikenali: @{name}")
        chat = find(api, name) or typed()
    except (KeyboardInterrupt, EOFError):
        raise SystemExit(f"\n{DROPPED}") from None
    if not chat:
        raise SystemExit(DROPPED)
    if not hello(api, chat):
        raise SystemExit("Tidak ada yang diubah.")
    settings(env, TELEGRAM_TOKEN=token, TELEGRAM_CHAT=chat)
    restart()
    print("✓ Kabar Telegram menyala\n"
          + ("" if cfg.mode == "live" else
             "! Uang asli sedang mati, jadi belum ada\n"
             "  yang dikabarkan. Simulasi tidak dikirim.\n")
          + "\nMartingale bisa mengirim sekitar 200 pesan\n"
          "sehari. Kalau terlalu ramai, bisukan\n"
          "chat-nya di Telegram.\n"
          "Berhenti: kbot telegram mati")
