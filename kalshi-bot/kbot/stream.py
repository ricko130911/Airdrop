"""Sambungan WebSocket Kalshi: buku order dan harga resmi begitu berubah.

Butuh API key; kunci yang hanya bisa membaca sudah cukup. Isinya dicocokkan
terus dengan data biasa (REST). Selama belum cocok, putus, atau diam, bot
memakai REST persis seperti tanpa kunci.
"""
import asyncio
import json
import logging
import random
import threading
import time
from collections import deque

from websockets.asyncio.client import connect
from websockets.exceptions import (ConnectionClosed, InvalidStatus,
                                   WebSocketException)

from .kalshi import Book

log = logging.getLogger("ws")
PATH = "/trade-api/ws/v2"
HOSTS = ("wss://external-api-ws.kalshi.com", "wss://api.elections.kalshi.com")
BOOK = "orderbook_delta"
INDEX, INDEX5 = "cfbenchmarks_value", "cfbenchmarks_value_5hz"
SOON, LATER = 2, 30  # detik menunggu sebelum meminta lagi yang ditolak
BEHIND = 1           # REST boleh ketinggalan sekian detik
PATIENT = 0.3        # detik menunggu kabar yang mungkin masih di jalan
AGAIN = 5            # jeda awal antar permintaan salinan penuh (detik)
EMPTY = 0.004        # jumlah di bawah ini = harga itu sudah kosong


class Ladder:
    """Buku order satu pasar yang terus diperbarui."""

    def __init__(self, now):
        self.yes, self.no = {}, {}     # bid: harga -> jumlah
        self.ok = False                # isinya lengkap sejak salinan terakhir
        self.redo = False              # beda dari REST: perlu salinan baru
        self.due = now + AGAIN         # kapan boleh meminta salinan (lagi)
        self.wait = AGAIN              # jeda berikutnya, makin lama
        self.made = None               # Book jadi; None = perlu disusun lagi
        self.tops = deque(maxlen=200)  # (sejak kapan, harga terbaik)
        self.open = []                 # buku REST yang belum ada cocoknya
        self.score = deque(maxlen=10)  # cocok dengan REST atau tidak
        self.wrong = 0                 # beda berturut-turut

    @property
    def sure(self):
        """Terbukti sama dengan REST: 80% pemeriksaan terakhir cocok."""
        n = len(self.score)
        return self.ok and self.wrong < 3 <= n and sum(self.score) >= 0.8 * n

    def note(self, now):
        """Isinya baru berubah: catat harga ask terbaiknya."""
        self.made = None
        top = tuple(round(1 - max(bids), 4) if bids else None
                    for bids in (self.no, self.yes))
        if not self.tops or self.tops[-1][1] != top:
            self.tops.append((now, top))

    def had(self, top, since):
        """Pernahkah `top` jadi harga terbaik sejak `since`?"""
        for at, x in reversed(self.tops):
            if x == top or at <= since:
                return x == top
        return False


class Stream:
    """Satu thread sendiri. Mesin mengisi `want` dan membaca `book()`."""

    def __init__(self, api, on_index=None, wake=None, hosts=HOSTS):
        self.api, self.on_index, self.hosts = api, on_index, hosts
        self.wake = wake or threading.Event()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.want = frozenset()        # pasar yang diminta mesin
        self.books = {}                # ticker -> Ladder
        self.late = deque(maxlen=200)  # umur kabar saat tiba (milidetik)
        self.state = "menyambung"
        self.up, self.seen, self.count = False, 0.0, 0
        self.pause = 0                 # 0 = seketika, 100 = digabung 100 ms
        self.warned = 0.0
        self.clear()

    def clear(self):
        """Nomor langganan tidak berlaku lagi di sambungan baru."""
        self.sid = {}                  # kanal -> nomor langganan
        self.next = {}                 # nomor langganan -> urutan berikutnya
        self.asked = {}                # perintah yang belum dijawab
        self.hold = {}                 # kanal -> tunggu sampai
        self.first = {}                # harga resmi -> detik pertama datang
        self.fill = 0                  # detik yang terkumpul di rata-ratanya
        self.orders = 0
        self.books.clear()

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self.keep()), name="ws",
                         daemon=True).start()
        return self

    # --- dibaca mesin ---
    @property
    def alive(self):
        return self.up and time.time() - self.seen < 2.5

    @property
    def on(self):
        """Sebagian besar buku order sedang dibaca dari WebSocket."""
        books = list(self.books.values())
        return self.alive and 2 * sum(b.sure for b in books) > len(books)

    def book(self, ticker):
        """(kapan terakhir pasti benar, Book), atau None: pakai REST."""
        b = self.books.get(ticker)
        if not (b and b.sure and self.alive):
            return None
        at, book = self.seen, self.made(b)
        # Harga beli di atas harga jual = ada kabar yang terlewat.
        crossed = book.yes_asks and book.no_asks and book.spread < -1e-9
        return None if crossed else (at, book)

    def made(self, b):
        with self.lock:
            if b.made is None:
                b.made = Book.of(b.yes.items(), b.no.items())
            return b.made

    def steady(self, ticker):
        """Sedang dipakai dan pencocokan terakhirnya tidak meragukan."""
        b = self.books.get(ticker)
        return bool(b and self.book(ticker) and not (b.open or b.wrong))

    def check(self, ticker, rest, since):
        """Cocokkan dengan buku REST yang diminta pada saat `since`.

        Pasar bergerak selama permintaan itu di jalan, jadi harga terbaiknya
        harus sama dengan salah satu yang ada di sini sekitar saat itu. Kalau
        belum, diperiksa lagi sesaat kemudian: kabarnya bisa masih di jalan.
        """
        b, now = self.books.get(ticker), time.time()
        if not (b and b.ok and self.alive):
            return
        with self.lock:
            b.open.append((since - BEHIND, now, rest.top))
            for item in b.open[:]:
                start, end, top = item
                same = b.had(top, start)
                if not same and now - end < PATIENT:
                    continue
                b.open.remove(item)
                b.score.append(same)
                b.wrong = 0 if same else b.wrong + 1
            if b.wrong >= 3 or len(b.score) == 10 and not b.sure:
                b.redo = True  # salin ulang, lalu buktikan dari awal
                b.score.clear()
                b.wrong = 0

    def info(self):
        late, on = sorted(self.late), self.on
        return {"on": on, "n": self.count,
                "ms": max(0, round(late[len(late) // 2])) if late else None,
                "why": "aktif" if on else
                "memeriksa" if self.alive else self.state}

    # --- pesan masuk ---
    def receive(self, raw):
        self.seen = time.time()
        self.count += 1
        d = json.loads(raw)
        kind, sid, seq = d.get("type"), d.get("sid"), d.get("seq")
        if sid and seq:
            if self.next.get(sid, seq) != seq and sid == self.sid.get(BOOK):
                log.info("Ada kabar buku order yang hilang; menyalin ulang")
                self.copy_again()
            self.next[sid] = seq + 1
        try:
            self.handle(kind, sid, d.get("id"), d.get("msg") or {})
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            if kind and kind.startswith("orderbook"):
                self.copy_again()
            if self.seen - self.warned > 60:
                self.warned = self.seen
                log.warning("Pesan tidak dikenal (%r): %.200s", e, raw)

    def handle(self, kind, sid, number, msg):
        if kind == "orderbook_delta":
            self.change(msg)
        elif kind == "orderbook_snapshot":
            b = self.books.get(msg["market_ticker"])
            if b:
                with self.lock:
                    b.yes, b.no = (
                        {round(float(p), 4): float(q)
                         for p, q in msg.get(k) or () if float(q) > EMPTY}
                        for k in ("yes_dollars_fp", "no_dollars_fp"))
                    b.ok, b.redo, b.open = True, False, []
                    b.note(self.seen)
        elif kind == INDEX:
            tick, mean = json.loads(msg["data"]), msg["avg_60s_data"]
            name, ts = msg["index_id"], float(tick["time"]) / 1000
            # Rata-rata 60 detiknya bisa mulai dari kosong di sambungan baru.
            self.fill = max(mean["window_size"],
                            round(ts - self.first.setdefault(name, ts)))
            if self.on_index:
                self.on_index(name, ts, float(tick["value"]), True,
                              float(mean["value"]) if self.fill >= 60 else None)
        elif kind == INDEX5:
            if self.on_index:
                self.on_index(msg["index_id"], msg["source_ts_ms"] / 1000,
                              float(msg["value_usd"]))
        else:
            self.answer(kind, sid, number, msg)
            return
        self.wake.set()

    def change(self, msg):
        b = self.books.get(msg["market_ticker"])
        if not b or not b.ok:
            return  # salinan penuh berikutnya sudah memuat perubahan ini
        p = round(float(msg["price_dollars"]), 4)
        with self.lock:
            side = b.yes if msg["side"] == "yes" else b.no
            q = side.get(p, 0.0) + float(msg["delta_fp"])
            if q > EMPTY:
                side[p] = q
            else:
                side.pop(p, None)
                if q < -EMPTY:  # mustahil: ada yang terlewat
                    b.ok = False
            b.note(self.seen)
        if "ts_ms" in msg:
            self.late.append(self.seen * 1000 - msg["ts_ms"])

    def copy_again(self):
        for b in self.books.values():
            b.ok = False

    def answer(self, kind, sid, number, msg):
        now = time.time()
        _, channel, what, tickers = self.asked.pop(number, (0, "", "", ()))
        if kind == "subscribed":
            self.sid[msg["channel"]] = msg["sid"]
        elif kind == "unsubscribed":
            self.ended(sid, now)
        elif kind == "error":
            code = msg.get("code")
            log.warning("Kalshi menolak %s (kode %s): %s", what or "langganan",
                        code, msg.get("msg"))
            if code == 25:          # terlalu deras untuk VPS ini
                self.pause = 100
            # Gagal menghapus pasar lama tak perlu diulang: ia segera tutup.
            if channel and what != "delete_markets":
                self.hold[channel] = now + (
                    SOON if code in (7, 12, 18, 27) else
                    3600 if code == 9 else LATER)  # 9 = kunci tak berhak
                if what in ("subscribe", "add_markets"):
                    for t in tickers:
                        self.books.pop(t, None)
            if channel and code in (7, 12):  # langganannya sudah tidak ada
                self.ended(self.sid.get(channel), now)

    def ended(self, sid, now):
        for c in [c for c, s in self.sid.items() if s == sid]:
            del self.sid[c]
            self.hold[c] = max(now + 1, self.hold.get(c, 0))
            if c == BOOK:
                self.books.clear()

    # --- sambungan ---
    async def ask(self, ws, channel, cmd, tickers=(), **params):
        self.orders += 1
        what = params.get("action", cmd)
        if what != "get_snapshot":  # jawabannya langsung berupa salinan
            self.asked[self.orders] = (time.time(), channel, what, tickers)
        if tickers:
            params["market_tickers"] = list(tickers)
        if channel in self.sid:
            params["sid"] = self.sid[channel]
        await ws.send(json.dumps(
            {"id": self.orders, "cmd": cmd, "params": params}))

    async def steer(self, ws):
        """Samakan langganan dengan pasar yang sedang diikuti mesin."""
        try:
            while not self.stop.is_set():
                now = time.time()
                quiet = now - self.seen
                if quiet > (8 if self.first else 40) or any(
                        now - at > 10 for at, *_ in self.asked.values()):
                    log.info("WebSocket diam; menyambung ulang")
                    return
                busy = {c for _, c, *_ in self.asked.values()}
                for c in (INDEX, INDEX5, BOOK):
                    if c in busy or now < self.hold.get(c, 0):
                        continue
                    if c == BOOK:
                        await self.steer_books(ws, now)
                    elif c not in self.sid:
                        await self.ask(ws, c, "subscribe", channels=[c],
                                       index_ids=["all"])
                await asyncio.sleep(0.2)
        except ConnectionClosed:
            pass
        except Exception:
            log.exception("Kesalahan di WebSocket")
        finally:
            await ws.close()

    async def steer_books(self, ws, now):
        want, have = self.want, set(self.books)
        new, old = sorted(want - have), sorted(have - want)
        lost = [t for t, b in self.books.items()
                if (b.redo or not b.ok) and now >= b.due]
        if new:
            for t in new:
                self.books[t] = Ladder(now)
            if BOOK in self.sid:
                await self.ask(ws, BOOK, "update_subscription", new,
                               action="add_markets")
            else:
                speed = ({"update_interval_ms": self.pause} if self.pause
                         else {})
                await self.ask(ws, BOOK, "subscribe", new, channels=[BOOK],
                               **speed)
        elif lost and BOOK in self.sid:
            for t in lost:
                b = self.books[t]
                b.due, b.wait = now + b.wait, 2 * b.wait
            await self.ask(ws, BOOK, "update_subscription", lost,
                           action="get_snapshot")
        elif old and want:  # yang terakhir dibiarkan sampai ada gantinya
            await self.ask(ws, BOOK, "update_subscription", old,
                           action="delete_markets")
            for t in old:
                self.books.pop(t, None)

    async def session(self, url):
        self.clear()
        async with connect(
                url, additional_headers=self.api.sign("GET", PATH),
                compression=None, open_timeout=8, close_timeout=1,
                ping_interval=10, ping_timeout=10, max_size=2 ** 24,
                max_queue=1024) as ws:
            log.info("WebSocket Kalshi tersambung")
            self.up, self.seen = True, time.time()
            guide = asyncio.create_task(self.steer(ws))
            try:
                async for raw in ws:
                    self.receive(raw)
            finally:
                self.up = False
                guide.cancel()

    async def keep(self):
        """Sambung terus. Gagal berulang: jeda makin panjang, maksimal 1 menit."""
        fails = turn = 0
        while not self.stop.is_set():
            began, wait = time.time(), 0
            try:
                await self.session(self.hosts[turn % len(self.hosts)] + PATH)
                self.state = "terputus"
            except InvalidStatus as e:
                body = (e.response.body or b"").decode(errors="replace")
                code = e.response.status_code
                wait = 30 if code in (401, 403) else 5
                self.state = ("kunci ditolak" if code == 401
                              else f"ditolak, HTTP {code}")
                log.warning("WebSocket %s: %.200s", self.state, body)
            except Exception as e:  # apa pun sebabnya, coba sambung lagi
                if not isinstance(e, (OSError, WebSocketException)):
                    log.exception("Kesalahan di WebSocket")
                self.state = "terputus"
                if isinstance(e, ConnectionClosed) and e.rcvd \
                        and e.rcvd.code == 1008:
                    self.pause = 100
                log.warning("WebSocket putus (%s); memakai REST dulu",
                            str(e)[:120] or type(e).__name__)
            if time.time() - began > 60:
                fails = 0
            else:  # langsung gagal: coba alamat satunya
                fails, turn = fails + 1, turn + 1
            wait = max(wait, min(60, 2 ** min(fails, 8) / 2))
            for _ in range(int(wait * random.uniform(5, 10)) + 1):
                if self.stop.is_set():
                    break
                await asyncio.sleep(0.1)
