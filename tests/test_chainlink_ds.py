"""``probbot kejar chainlink``: checking a Chainlink Data Streams key, offline.

A local stand-in for the Data Streams API checks every request's signature the way
the official SDK makes it, so the tests prove the real server would accept ours.
No test touches the network; every key and secret here is made up."""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from rich.console import Console

from probbot import chainlink_ds as ds
from probbot import kejar_cli

KEY = "11111111-2222-3333-4444-555555555555"
SECRET = "test-secret-not-real-0123456789"
FEED = ds.BTC_USD
TEST_FEED = "0x0003" + "ab" * 30  # a testnet BTC/USD stand-in, schema v3
E18 = 10 ** 18

# Made with eth-abi (the reference ABI encoder): the outer tuple around a v3 report for
# FEED, valid 1734567890, observed 1734567891, fees 12345/67890, expires 1734654291,
# price 104351.20123456789, bid 104350.1, ask 104352.3 (18 decimals).
ETH_ABI_V3 = ("0x"
    "010101010101010101010101010101010101010101010101010101010101010102020202020202020202020202020202"
    "020202020202020202020202020202020303030303030303030303030303030303030303030303030303030303030303"
    "00000000000000000000000000000000000000000000000000000000000000e000000000000000000000000000000000"
    "000000000000000000000000000002200000000000000000000000000000000000000000000000000000000000000280"
    "080808080808080808080808080808080808080808080808080808080808080800000000000000000000000000000000"
    "0000000000000000000000000000012000039d9e45394f473ab1f050a1b963e6b05351e52d71e507509ada0c95ed75b8"
    "00000000000000000000000000000000000000000000000000000000676367d200000000000000000000000000000000"
    "000000000000000000000000676367d30000000000000000000000000000000000000000000000000000000000003039"
    "000000000000000000000000000000000000000000000000000000000001093200000000000000000000000000000000"
    "0000000000000000000000006764b953000000000000000000000000000000000000000000001618e3d4067aeab8d880"
    "000000000000000000000000000000000000000000001618d48ba779a942000000000000000000000000000000000000"
    "0000000000001618f3139fd1b31e00000000000000000000000000000000000000000000000000000000000000000002"
    "040404040404040404040404040404040404040404040404040404040404040405050505050505050505050505050505"
    "050505050505050505050505050505050000000000000000000000000000000000000000000000000000000000000002"
    "060606060606060606060606060606060606060606060606060606060606060607070707070707070707070707070707"
    "07070707070707070707070707070707")

# --- helpers ---------------------------------------------------------------------------------------

def word(value: int) -> bytes:
    return (value % (1 << 256)).to_bytes(32, "big")


def encode(feed: str, valid: int, observed: int, price: int, bid: int | None = None, ask: int | None = None,
           expires: int = 0, fees=(0, 0), context=(b"\x01" * 32, b"\x02" * 32, b"\x03" * 32),
           rs=(b"\x04" * 32, b"\x05" * 32), ss=(b"\x06" * 32, b"\x07" * 32), vs=b"\x08" * 32) -> str:
    """A full report, laid out as the ABI does it (checked against ETH_ABI_V3 below)."""
    fields = [bytes.fromhex(feed[2:]), word(valid), word(observed), word(fees[0]), word(fees[1]), word(expires),
              word(price)]
    if bid is not None:
        fields += [word(bid), word(ask)]
    blob = b"".join(fields)
    tail_blob = word(len(blob)) + blob + b"\0" * (-len(blob) % 32)
    tail_rs = word(len(rs)) + b"".join(rs)
    tail_ss = word(len(ss)) + b"".join(ss)
    head_size = 7 * 32
    head = b"".join(context) + word(head_size) + word(head_size + len(tail_blob)) \
        + word(head_size + len(tail_blob) + len(tail_rs)) + vs
    return "0x" + (head + tail_blob + tail_rs + tail_ss).hex()


def price_at(ts: int) -> int:
    """A made-up BTC price for each second, in 18 decimals."""
    return (104_000 * E18) + (ts % 1000) * 12_345_678_900_000_000


class FakeDataStreams:
    """The Data Streams REST API: rejects a bad signature or timestamp with 401."""

    def __init__(self, key=KEY, secret=SECRET, feeds=None, skew: float = 0.0):
        self.key, self.secret, self.skew = key, secret, skew
        self.feeds = feeds if feeds is not None else [
            {"feedID": FEED, "name": "BTC/USD-RefPrice-DS-Premium-Global-003", "decimals": 18,
             "asset": "BTC", "quoteAsset": "USD"}]
        self.status: dict[str, tuple[int, dict]] = {}  # path start -> forced answer
        self.requests: list[dict] = []
        self.latest_age = 1.0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def date_time_string(self, timestamp=None):
                return formatdate(time.time() + fake.skew, usegmt=True)

            def do_GET(self):
                fake.requests.append({"path": self.path, "headers": dict(self.headers)})
                code, body = fake.answer(self.path, self.headers)
                data = json.dumps(body).encode()
                self.send_response(code)  # with the Date header from date_time_string
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def signed_ok(self, path, headers) -> bool:
        ts = headers.get("X-Authorization-Timestamp", "")
        if headers.get("Authorization") != self.key or not ts.isdigit():
            return False
        if abs(int(ts) / 1000 - time.time()) > 30:
            return False
        base = f"GET {path} {hashlib.sha256(b'').hexdigest()} {self.key} {ts}"
        want = hmac.new(self.secret.encode(), base.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, headers.get("X-Authorization-Signature-SHA256", ""))

    def report(self, feed: str, ts: int) -> dict:
        p = price_at(ts)
        return {"feedID": feed, "validFromTimestamp": ts - 1, "observationsTimestamp": ts,
                "fullReport": encode(feed, ts - 1, ts, p, p - 50 * E18, p + 50 * E18, expires=ts + 86400)}

    def answer(self, path: str, headers) -> tuple[int, dict]:
        if not self.signed_ok(path, headers):
            return 401, {"message": "unauthorized"}
        for start, forced in self.status.items():
            if path.startswith(start):
                return forced
        url = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/v1/feeds":
            return 200, {"feeds": self.feeds}
        known = {f["feedID"].lower() for f in self.feeds}
        if query.get("feedID", "").lower() not in known:
            return 404, {"message": "feed not found"}
        if url.path == "/api/v1/reports/latest":
            return 200, {"report": self.report(query["feedID"], int(time.time() - self.latest_age))}
        if url.path == "/api/v1/reports":
            return 200, {"report": self.report(query["feedID"], int(query["timestamp"]))}
        return 404, {"message": "no route"}


@pytest.fixture
def api():
    servers = {"mainnet": FakeDataStreams(), "testnet": FakeDataStreams(feeds=[
        {"feedID": TEST_FEED, "name": "BTC/USD-RefPrice-DS-Premium-Global-003 (testnet)", "decimals": 18,
         "asset": "BTC", "quoteAsset": "USD"}])}
    yield servers
    for s in servers.values():
        s.close()


def session():
    s = requests.Session()
    s.trust_env = False  # straight to 127.0.0.1, never through a proxy
    return s


def same_second_points(listen):
    ts = int(time.time()) - 2
    return [(ts - 1.0, price_at(ts - 1) / E18), (float(ts), price_at(ts) / E18), (ts + 0.5, 1.0)]


def run(api, key=KEY, secret=SECRET, points=same_second_points, **kw):
    seen = []
    result = ds.check_key(key, secret, hosts={n: s.url for n, s in api.items()}, session=session(),
                          points=points, listen=0.1, timeout=5, on_check=seen.append, **kw)
    assert seen == result.checks
    return result


def by_name(result, name):
    return next(c for c in result.checks if c.name == name)


# --- signing and decoding -------------------------------------------------------------------------

def test_signature_matches_official_sdk():
    """Vector from @chainlink/data-streams-sdk 2.0.0 utils/auth.js generateAuthHeaders."""
    h = ds.auth_headers("11111111-2222-3333-4444-555555555555", "test-secret-not-real", "GET",
                        f"/api/v1/reports/latest?feedID={FEED}", ts_ms=1734567890123)
    assert h == {"Authorization": "11111111-2222-3333-4444-555555555555",
                 "X-Authorization-Timestamp": "1734567890123",
                 "X-Authorization-Signature-SHA256":
                     "b46199dda6eda4e25c899d414e34ede37234ebc7db0659c5622dc491b2d6358f"}


def test_decode_matches_reference_encoder():
    r = ds.decode_report(ETH_ABI_V3, FEED)
    assert r == {"version": 3, "feed_id": FEED, "valid_from": 1734567890.0, "observed": 1734567891.0,
                 "expires": 1734654291.0, "price_raw": 104351201234567890000000,
                 "bid_raw": 104350100000000000000000, "ask_raw": 104352300000000000000000}
    # the encoder the fake server uses lays reports out exactly as eth-abi does
    assert encode(FEED, 1734567890, 1734567891, 104351201234567890000000, 104350100000000000000000,
                  104352300000000000000000, expires=1734654291, fees=(12345, 67890)) == ETH_ABI_V3


def test_decode_signed_prices_and_millisecond_feeds():
    r = ds.decode_report(encode(FEED, 1, 2, -5 * E18, -6 * E18, -4 * E18, expires=3), FEED)
    assert (r["price_raw"], r["bid_raw"], r["ask_raw"]) == (-5 * E18, -6 * E18, -4 * E18)
    ms_feed = "0x1003" + "cd" * 30
    r = ds.decode_report(encode(ms_feed, 1734567890500, 1734567891250, E18, E18, E18), ms_feed)
    assert (r["valid_from"], r["observed"]) == (1734567890.5, 1734567891.25)
    v2 = "0x0002" + "ef" * 30
    assert ds.decode_report(encode(v2, 1, 2, 7 * E18), v2)["price_raw"] == 7 * E18


@pytest.mark.parametrize("bad, feed, words", [
    ("104351", FEED, "bukan teks hex"),
    ("0xzz", FEED, "bukan hex yang sah"),
    ("0x" + "00" * 100, FEED, "terlalu pendek"),
    (encode(FEED, 1, 2, 3, 4, 5)[:2 + (7 * 32 + 32 + 100) * 2], FEED, "terpotong"),
    (encode("0x0003" + "11" * 30, 1, 2, 3, 4, 5), FEED, "untuk feed lain"),
    (encode("0x0004" + "11" * 30, 1, 2, 3, 4, 5), "0x0004" + "11" * 30, "skema v4 belum didukung"),
    (encode("0x2003" + "11" * 30, 1, 2, 3, 4, 5), "0x2003" + "11" * 30, "satuan waktu"),
    (encode(FEED, 1, 2, 3), FEED, "terlalu pendek untuk skemanya"),
])
def test_decode_rejects_bad_reports(bad, feed, words):
    with pytest.raises(ds.DsError, match=words):
        ds.decode_report(bad, feed)


# --- the check ---------------------------------------------------------------------------------

def test_key_active_and_same_as_polymarket(api):
    result = run(api)
    assert result.active and result.network == "mainnet" and result.feed_id == FEED
    assert all(c.state == "lulus" for c in result.checks), [(c.name, c.state, c.detail) for c in result.checks]
    latest = by_name(result, "Laporan harga terbaru")
    assert f"${result.price:,.2f}" in latest.detail and "bid $" in latest.detail
    # the fake report's second is int(now - 1), so its age is 1-2 s plus however long the check took
    age = float(re.search(r"umur (\d+\.\d) dtk", latest.detail).group(1))
    assert 1.0 <= age < 3.0, latest.detail
    assert by_name(result, "Feed").detail.startswith("BTC/USD-RefPrice-DS-Premium-Global-003")
    assert "SAMA PERSIS" in by_name(result, "Banding stream Polymarket").detail
    paths = [r["path"] for r in api["mainnet"].requests]
    ts = int(time.time()) - 2
    assert paths[0] == "/api/v1/feeds" and paths[1] == f"/api/v1/reports/latest?feedID={FEED}"
    assert paths[2] in (f"/api/v1/reports?feedID={FEED}&timestamp={ts}",
                        f"/api/v1/reports?feedID={FEED}&timestamp={ts - 1}")
    assert not api["testnet"].requests  # mainnet answered, testnet left alone
    sent = json.dumps(api["mainnet"].requests)
    assert SECRET not in sent  # only its signature travels


def test_wrong_secret_is_refused_on_both_networks(api):
    result = run(api, secret="some-other-secret")
    assert not result.active
    login = by_name(result, "Login")
    assert login.state == "gagal" and "HTTP 401" in login.detail and "mainnet dan testnet" in login.detail
    assert len(api["mainnet"].requests) == len(api["testnet"].requests) == 1


def test_testnet_key_is_found_and_marked(api):
    api["mainnet"].secret = "mainnet-only"
    called = []
    result = run(api, points=lambda s: called.append(s) or [])
    assert result.active and result.network == "testnet" and result.feed_id == TEST_FEED
    assert by_name(result, "Jaringan").state == "peringatan" and "TESTNET" in by_name(result, "Jaringan").detail
    feed = by_name(result, "Feed")
    assert feed.state == "peringatan" and "memakai" in feed.detail and "18 desimal" in feed.detail
    assert not called  # testnet prices are test data: no comparison with Polymarket


def test_no_access_to_the_feed(api):
    api["mainnet"].status["/api/v1/reports/latest"] = (403, {"message": "feed not in subscription"})
    result = run(api)
    assert not result.active
    latest = by_name(result, "Laporan harga terbaru")
    assert latest.state == "gagal" and "HTTP 403" in latest.detail and "izin" in latest.detail
    assert "feed not in subscription" in latest.detail


def test_feed_missing_from_the_list_is_still_tried(api):
    api["mainnet"].feeds = [{"feedID": "0x0003" + "99" * 30, "name": "ETH/USD", "decimals": 18,
                             "asset": "ETH", "quoteAsset": "USD"}]
    result = run(api)
    assert by_name(result, "Feed").state == "peringatan" and "tetap dicoba" in by_name(result, "Feed").detail
    assert by_name(result, "Laporan harga terbaru").detail.startswith("HTTP 404")
    assert not result.active


def test_server_errors_and_listing_refused(api):
    api["mainnet"].status["/api/v1/feeds"] = (403, {"message": "listing not allowed"})
    result = run(api)
    assert by_name(result, "Login mainnet").state == "peringatan" and result.active
    api["mainnet"].status["/api/v1/feeds"] = (503, {"message": "maintenance"})
    result = run(api)
    login = by_name(result, "Login mainnet")
    assert login.state == "gagal" and "HTTP 503" in login.detail and "bermasalah" in login.detail
    assert not result.active


def test_clock_skew_is_reported(api):
    api["mainnet"].skew = -120.0  # the server's clock says two minutes earlier than ours
    result = run(api)
    clock = by_name(result, "Jam VPS")
    # the Date header only has whole seconds
    assert clock.state == "peringatan" and re.search(r"\+12[01] dtk", clock.detail) and "timedatectl" in clock.detail
    assert result.active


def test_unreachable_host():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again before use: nothing listens there
    result = ds.check_key(KEY, SECRET, hosts={"mainnet": f"http://127.0.0.1:{port}",
                                              "testnet": f"http://127.0.0.1:{port}"},
                          session=session(), points=None, timeout=2)
    login = by_name(result, "Login")
    assert login.state == "gagal" and "tidak bisa menghubungi Chainlink" in login.detail and not result.active


def test_comparison_shows_a_difference_and_falls_back(api):
    def off_by(listen):
        ts = int(time.time()) - 2
        return [(float(ts), price_at(ts) / E18 + 1.25)]

    result = run(api, points=off_by)
    cmp = by_name(result, "Banding stream Polymarket")
    assert cmp.state == "peringatan" and "selisih +1.2500" in cmp.detail

    api["mainnet"].status["/api/v1/reports?"] = (403, {"message": "history not allowed"})

    def three_seconds_early(listen):
        ts = int(time.time() - api["mainnet"].latest_age) - 3
        return [(float(ts), price_at(ts) / E18)]

    cmp = by_name(run(api, points=three_seconds_early), "Banding stream Polymarket")
    assert cmp.state == "peringatan" and "waktu tidak pas (-3.0 dtk)" in cmp.detail


def test_stream_trouble_only_skips_the_comparison(api):
    def broken(listen):
        raise OSError("connection refused")

    result = run(api, points=broken)
    assert result.active and by_name(result, "Banding stream Polymarket").state == "peringatan"
    assert "connection refused" in by_name(result, "Banding stream Polymarket").detail
    result = run(api, points=lambda s: [])
    assert "tidak mengirim data" in by_name(result, "Banding stream Polymarket").detail


def test_secret_and_key_never_echoed(api):
    api["mainnet"].status["/api/v1/feeds"] = (500, {"message": f"bad request from {KEY} with {SECRET}"})
    result = run(api)
    detail = by_name(result, "Login mainnet").detail
    assert SECRET not in detail and KEY not in detail and "***" in detail


def test_a_secret_that_is_a_plain_word_does_not_garble_messages(api):
    login = by_name(run(api, secret="salah"), "Login")
    assert "API key atau secret salah" in login.detail and "***" not in login.detail


def test_input_checks():
    result = ds.check_key("", SECRET, points=None)
    assert by_name(result, "Key").state == "gagal" and not result.active
    result = ds.check_key("not-a-uuid", SECRET, feed_id="0x123", points=None)
    assert by_name(result, "Bentuk API key").state == "peringatan"
    assert by_name(result, "Feed ID").state == "gagal"


def test_polymarket_points_from_a_local_stream():
    import asyncio

    from websockets.asyncio.server import serve

    got, ready = {}, threading.Event()

    async def rtds(ws):
        got["sub"] = json.loads(await ws.recv())
        stamp = 1734567891000
        await ws.send(json.dumps({"topic": "crypto_prices_chainlink", "type": "update",
                                  "payload": {"symbol": "btc/usd", "timestamp": stamp, "value": 104351.25}}))
        await asyncio.sleep(5)

    def serve_forever():
        async def main():
            async with serve(rtds, "127.0.0.1", 0) as server:
                got["url"] = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
                ready.set()
                await asyncio.sleep(10)
        asyncio.run(main())

    threading.Thread(target=serve_forever, daemon=True).start()
    assert ready.wait(5)
    points = ds.polymarket_points(1.5, url=got["url"])
    assert points == [(1734567891.0, 104351.25)]
    assert got["sub"]["subscriptions"][0]["topic"] == "crypto_prices_chainlink"


# --- the command -----------------------------------------------------------------------------------

def cli(api, env=None, ask=None, **kw):
    console = Console(record=True, width=46, color_system=None)
    code = kejar_cli.check_chainlink(console, env={} if env is None else env, ask=ask,
                                     hosts={n: s.url for n, s in api.items()}, session=session(),
                                     points=same_second_points, listen=0.1, timeout=5, **kw)
    return code, console.export_text()


def test_command_with_env_never_prints_the_secret(api):
    code, out = cli(api, env={"CHAINLINK_API_KEY": f" {KEY}\n", "CHAINLINK_USER_SECRET": f"{SECRET} "})
    assert code == 0
    assert "KEY AKTIF (mainnet)" in out and "SAMA PERSIS" in out and "Harga BTC/USD Chainlink: $" in out
    assert "…5555 (environment variable)" in out
    assert SECRET not in out and KEY not in out


def test_command_asks_hidden_when_env_is_empty(api):
    prompts, answers = [], iter([KEY, SECRET])
    code, out = cli(api, ask=lambda p: prompts.append(p) or next(answers))
    assert code == 0 and prompts == ["API key     : ", "User secret : "]
    assert "(diketik)" in out and SECRET not in out


def test_command_refused_key_and_cancel(api):
    code, out = cli(api, env={"CHAINLINK_API_KEY": KEY, "CHAINLINK_USER_SECRET": "wrong"})
    assert code == 1 and "KEY BELUM BISA DIPAKAI" in out and "HTTP 401" in out

    def cancel(prompt):
        raise KeyboardInterrupt

    code, out = cli(api, ask=cancel)
    assert code == 2 and "Dibatalkan" in out
    code, out = cli(api, ask=lambda p: "")
    assert code == 2 and "harus diisi" in out


def test_command_without_terminal_or_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHAINLINK_")}
    proc = subprocess.run([sys.executable, "-m", "probbot", "kejar", "chainlink"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env={**env, "COLUMNS": "46"}, timeout=60,
                          cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert proc.returncode == 2 and "CHAINLINK_API_KEY" in proc.stdout
