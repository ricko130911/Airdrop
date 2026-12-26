"""Server WebSocket Kalshi tiruan, mengikuti docs.kalshi.com/websockets."""
import asyncio
import base64
import json
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

PATH = "/trade-api/ws/v2"


class Server:
    """books: ticker -> {"yes": {harga: jumlah}, "no": {...}} (bid)."""

    def __init__(self, public_key, key_id="kunci-1"):
        self.key_id = key_id
        # RSA ditandatangani dengan PSS + SHA-256; Ed25519 langsung.
        self.how = ((padding.PSS(padding.MGF1(hashes.SHA256()), 32),
                     hashes.SHA256()) if isinstance(public_key, RSAPublicKey)
                    else ())
        self.public = public_key
        self.books, self.index = {}, {}
        self.commands, self.clients = [], []
        self.errors = {}       # kanal atau aksi -> [kode galat berikutnya]
        self.reject = None     # status HTTP untuk menolak jabat tangan
        self.mute = False      # True: kabar hilang di jalan, nomor tetap naik
        self.ready = threading.Event()
        threading.Thread(target=lambda: asyncio.run(self.main()),
                         daemon=True).start()
        assert self.ready.wait(5)

    async def main(self):
        self.loop, self.over = asyncio.get_running_loop(), asyncio.Event()
        async with serve(self.client, "127.0.0.1", 0, compression=None,
                         process_request=self.door) as s:
            self.port = s.sockets[0].getsockname()[1]
            self.url = f"ws://127.0.0.1:{self.port}"
            self.ready.set()
            await self.over.wait()

    def close(self):
        self.loop.call_soon_threadsafe(self.over.set)

    def door(self, ws, request):
        """Tolak seperti Kalshi kalau tanda tangannya salah."""
        def no(status, why):
            r = ws.respond(status, json.dumps({"error": {
                "code": "authentication_error", "details": why}}))
            return r
        if self.reject:
            return no(self.reject, "NOT_FOUND")
        h = request.headers
        ts = h.get("KALSHI-ACCESS-TIMESTAMP", "0")
        if h.get("KALSHI-ACCESS-KEY") != self.key_id:
            return no(401, "NOT_FOUND")
        if abs(time.time() * 1000 - int(ts)) > 30000:
            return no(401, "header_timestamp_expired")
        try:
            self.public.verify(
                base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]),
                f"{ts}GET{PATH}".encode(), *self.how)
        except InvalidSignature:
            return no(401, "INCORRECT_API_KEY_SIGNATURE")
        if request.path != PATH:
            return no(404, "path")

    async def client(self, ws):
        c = {"ws": ws, "sid": {}, "seq": {}, "markets": set(), "last": 0,
             "past": {}}
        self.clients.append(c)
        try:
            async for raw in ws:
                d = json.loads(raw)
                self.commands.append(d)
                await self.obey(c, d)
        finally:
            self.clients.remove(c)

    async def say(self, c, sid, kind, msg=None, number=None, lost=False):
        c["seq"][sid] = c["seq"].get(sid, 0) + 1
        if lost or self.mute:
            return
        d = {"type": kind, "sid": sid, "seq": c["seq"][sid],
             "sending_ts_ms": int(time.time() * 1000)}
        d |= {"id": number} if number else {}
        d |= {"msg": msg} if msg is not None else {}
        try:
            await c["ws"].send(json.dumps(d))
        except ConnectionClosed:
            pass  # klien baru saja putus

    async def obey(self, c, d):
        p, n = d["params"], d["id"]
        what = p.get("action") or p["channels"][0]
        if self.errors.get(what):
            await c["ws"].send(json.dumps(
                {"id": n, "type": "error",
                 "msg": {"code": self.errors[what].pop(0), "msg": "tiruan"}}))
            return
        if d["cmd"] == "subscribe":
            ch = p["channels"][0]
            c["last"] += 1
            sid = c["sid"][ch] = c["last"]
            await c["ws"].send(json.dumps(
                {"id": n, "type": "subscribed",
                 "msg": {"channel": ch, "sid": sid}}))
            if ch == "orderbook_delta":
                c["markets"] |= set(p["market_tickers"])
                for t in p["market_tickers"]:
                    await self.snapshot(c, sid, t)
            return
        sid, ts = p["sid"], p["market_tickers"]
        assert sid == c["sid"]["orderbook_delta"]
        if what == "get_snapshot":
            for t in ts:
                await self.snapshot(c, sid, t)
            return
        if what == "add_markets":
            c["markets"] |= set(ts)
        else:
            c["markets"] -= set(ts)
        await self.say(c, sid, "ok", {"market_tickers": sorted(c["markets"])}, n)
        if what == "add_markets":
            for t in ts:
                await self.snapshot(c, sid, t)

    async def snapshot(self, c, sid, t):
        b = self.books.get(t, {"yes": {}, "no": {}})
        msg = {"market_ticker": t, "market_id": "x", "clock": 1}
        for side in ("yes", "no"):
            if b[side]:  # sisi yang kosong tidak dikirim
                msg[side + "_dollars_fp"] = [
                    [f"{p:.4f}", f"{q:.2f}"] for p, q in sorted(b[side].items())]
        await self.say(c, sid, "orderbook_snapshot", msg)

    # --- dipanggil dari thread uji ---
    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    def change(self, t, side, price, delta, lost=False):
        """Ubah satu level. lost=True: kabarnya hilang di jalan."""
        async def go():
            book = self.books[t][side]
            q = book.get(price, 0) + delta
            if q > 0.004:
                book[price] = q
            else:
                book.pop(price, None)
            for c in self.clients:
                if t in c["markets"]:
                    await self.say(
                        c, c["sid"]["orderbook_delta"], "orderbook_delta",
                        {"market_ticker": t, "market_id": "x", "clock": 2,
                         "price_dollars": f"{price:.4f}",
                         "delta_fp": f"{delta:.2f}", "side": side,
                         "ts_ms": int(time.time() * 1000) - 20}, lost=lost)
        self.run(go())

    def tick(self, name, ts, price, mean=None, fast=False):
        """Harga resmi. fast=True: kanal 5 kali per detik.

        Tanpa `mean`, jendela rata-ratanya mulai kosong di tiap sambungan.
        """
        ch = "cfbenchmarks_value" + ("_5hz" if fast else "")
        ms = round(ts * 1000)
        raw = json.dumps({"type": "value", "id": name, "time": ms,
                          "value": str(price)})
        msg = {"index_id": name, "received_at": ms + 30, "data": raw}
        if fast:
            msg |= {"value_usd": f"{price:.8f}", "source_ts_ms": ms}

        def average(c):
            past = c["past"][name] = [
                x for x in c["past"].get(name, []) if x[0] >= ts - 60]
            own = [p for _, p in past] or [price]
            size, value = ((60, mean) if mean is not None else
                           (len(past), sum(own) / len(own)))
            past.append((ts, price))
            return {"value": f"{value:.8f}", "window_size": size,
                    "window_start_ts_ms": ms - 60000,
                    "window_end_ts_exclusive": ms}

        async def go():
            for c in self.clients:
                if ch in c["sid"]:
                    await self.say(c, c["sid"][ch], ch, msg if fast else
                                   {**msg, "avg_60s_data": average(c)})
        self.run(go())

    def end(self, channel, code):
        """Kalshi menghentikan satu langganan (galat 10 atau 25)."""
        async def go():
            for c in self.clients:
                sid = c["sid"].pop(channel)
                await c["ws"].send(json.dumps(
                    {"type": "error", "sid": sid,
                     "msg": {"code": code, "msg": "tiruan"}}))
                await self.say(c, sid, "unsubscribed")
        self.run(go())

    def hang_up(self, code=1000):
        async def go():
            for c in list(self.clients):
                await c["ws"].close(code)
        self.run(go())
