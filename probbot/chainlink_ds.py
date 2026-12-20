"""Check a Chainlink Data Streams key: ``probbot kejar chainlink``. Read-only.

Signing follows Chainlink's official SDK (@chainlink/data-streams-sdk 2.0.0,
utils/auth.js): an HMAC-SHA256, keyed with the user secret, over
``"METHOD PATH?QUERY SHA256(body) API_KEY TIMESTAMP_MS"``, sent in the headers
Authorization, X-Authorization-Timestamp and X-Authorization-Signature-SHA256.
Reports are decoded as its decoder does: the outer ABI tuple (bytes32[3], bytes,
bytes32[], bytes32[], bytes32) and, inside it, the v3 crypto schema.

The key and the secret only live in memory while the check runs: never written
to a file, never printed (any echo of them in an answer is masked).
"""
from __future__ import annotations

import hashlib
import hmac
import re
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Callable

import requests

from .check import FAIL, PASS, WARN, Check
from .polybid import wib
from .polymarket import describe_error

HOSTS = {"mainnet": "https://api.dataengine.chain.link", "testnet": "https://api.testnet-dataengine.chain.link"}
BTC_USD = "0x00039d9e45394f473ab1f050a1b963e6b05351e52d71e507509ada0c95ed75b8"  # mainnet BTC/USD, schema v3
FEED_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
DEFAULT_DECIMALS = 18  # crypto streams
MAX_SKEW_S = 5.0
STALE_S = 60.0
STATUS_HINTS = {
    401: "ditolak: API key atau secret salah, key sudah dicabut, atau jam VPS meleset",
    403: "key diterima, tapi tidak punya izin untuk ini (cek langganan / akses feed)",
    404: "tidak ditemukan (feed ID salah, atau feed ini milik jaringan lain)",
    429: "terlalu banyak permintaan; tunggu sebentar lalu coba lagi",
}


class DsError(ValueError):
    """A report that cannot be read; the message is meant for the user."""


# --- signing and decoding ------------------------------------------------------------------------

def auth_headers(api_key: str, secret: str, method: str, path: str, body: bytes = b"",
                 ts_ms: float | None = None) -> dict:
    """The three auth headers for a request to ``path`` (path plus query, as sent)."""
    ts = int(time.time() * 1000) if ts_ms is None else int(ts_ms)
    body_hash = hashlib.sha256(body or b"").hexdigest()
    signed = f"{method} {path} {body_hash} {api_key} {ts}"
    signature = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": api_key, "X-Authorization-Timestamp": str(ts),
            "X-Authorization-Signature-SHA256": signature}


def feed_version(feed_id: str) -> tuple[int, int]:
    """(report schema, timestamp resolution: 0 = seconds, 1 = milliseconds) of a feed ID."""
    return int(feed_id[2:6], 16) & 0x0FFF, int(feed_id[2], 16)


def _signed(word: int) -> int:
    return word - (1 << 256) if word >= 1 << 255 else word


def decode_report(full_hex: str, feed_id: str) -> dict:
    """The fields of a v2 or v3 report; raises DsError for anything else."""
    if not isinstance(full_hex, str) or not full_hex.startswith("0x"):
        raise DsError("laporan bukan teks hex 0x...")
    try:
        raw = bytes.fromhex(full_hex[2:])
    except ValueError:
        raise DsError("laporan bukan hex yang sah") from None
    if len(raw) < 7 * 32:
        raise DsError("laporan terlalu pendek")
    offset = int.from_bytes(raw[96:128], "big")  # after the three inline words of reportContext
    if offset + 32 > len(raw):
        raise DsError("letak isi laporan di luar data")
    size = int.from_bytes(raw[offset:offset + 32], "big")
    blob = raw[offset + 32:offset + 32 + size]
    if len(blob) != size or size < 32:
        raise DsError("isi laporan terpotong")
    signed_feed = "0x" + blob[:32].hex()
    if signed_feed.lower() != feed_id.lower():
        raise DsError(f"laporan ini untuk feed lain ({signed_feed[:10]}…)")
    version, resolution = feed_version(feed_id)
    if resolution not in (0, 1):
        raise DsError(f"satuan waktu feed tidak dikenal ({resolution})")
    if version not in (2, 3):
        raise DsError(f"skema v{version} belum didukung cek ini (BTC/USD memakai v3)")
    need = 7 if version == 2 else 9
    if size < need * 32:
        raise DsError("isi laporan terlalu pendek untuk skemanya")
    w = [int.from_bytes(blob[i * 32:(i + 1) * 32], "big") for i in range(need)]
    scale = 1000.0 if resolution == 1 else 1.0
    out = {"version": version, "feed_id": signed_feed, "valid_from": w[1] / scale, "observed": w[2] / scale,
           "expires": w[5] / scale, "price_raw": _signed(w[6])}
    if version == 3:
        out.update(bid_raw=_signed(w[7]), ask_raw=_signed(w[8]))
    return out


# --- requests ----------------------------------------------------------------------------------------

@dataclass
class Reply:
    status: int | None  # None: no answer at all
    data: object = None
    message: str = ""
    server_time: float | None = None


def call(session: requests.Session, base: str, path: str, api_key: str, secret: str,
         clock: Callable[[], float], timeout: float) -> Reply:
    headers = auth_headers(api_key, secret, "GET", path, ts_ms=clock() * 1000)
    headers.update({"Accept": "application/json", "Content-Type": "application/json"})
    try:  # no redirects: the auth headers must not follow to another host
        resp = session.get(base + path, headers=headers, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        return Reply(None, message=describe_error(exc))
    server_time = None
    try:
        server_time = parsedate_to_datetime(resp.headers["Date"]).timestamp()
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        message = str(data.get("message") or data.get("error") or "")
    else:
        text = (resp.text or "").strip()
        message = "" if text.startswith("<") else text
    for hidden in (secret, api_key):  # never repeat them, even when the server does
        if len(hidden) >= 6:
            message = message.replace(hidden, "***")
    return Reply(resp.status_code, data, message[:200], server_time)


def explain(reply: Reply) -> str:
    if reply.status is None:
        return reply.message
    hint = STATUS_HINTS.get(reply.status) or ("server Chainlink sedang bermasalah" if reply.status >= 500 else "")
    return f"HTTP {reply.status}" + (f" ({hint})" if hint else "") + (f": {reply.message}" if reply.message else "")


def polymarket_points(seconds: float, symbol: str = "btc/usd", url: str | None = None) -> list:
    """(timestamp, price) points of Polymarket's own Chainlink stream, for ``seconds``."""
    import asyncio

    from .polybid_live import RTDS_WS, _collect, chainlink_subscription, chainlink_value

    points: list = []

    def on_message(message) -> bool:
        value = chainlink_value(message, symbol)
        if value:
            points.append(value)
        return False

    asyncio.run(_collect(url or RTDS_WS, chainlink_subscription(symbol), seconds, on_message, ping="PING"))
    return points


# --- the check -----------------------------------------------------------------------------------

@dataclass
class KeyCheck:
    checks: list = field(default_factory=list)
    active: bool = False  # the key fetched a report
    network: str | None = None
    feed_id: str | None = None
    price: float | None = None


def _short(feed_id: str) -> str:
    return f"{feed_id[:10]}…{feed_id[-4:]}"


def _is_btc_usd(feed: dict) -> bool:
    name = str(feed.get("name") or "").upper()
    asset, quote = str(feed.get("asset") or "").upper(), str(feed.get("quoteAsset") or "").upper()
    return "BTC/USD" in name or (asset in ("BTC", "XBT") and quote == "USD")


def check_key(api_key: str, secret: str, feed_id: str = BTC_USD, networks=("mainnet", "testnet"),
              hosts: dict | None = None, session: requests.Session | None = None,
              clock: Callable[[], float] = time.time, points: Callable | None = polymarket_points,
              listen: float = 8.0, timeout: float = 10.0, on_check: Callable | None = None) -> KeyCheck:
    """Log in, find the feed, fetch the latest report and, on mainnet, compare it at
    the same second with Polymarket's own Chainlink stream."""
    hosts = {**HOSTS, **(hosts or {})}
    session = session or requests.Session()
    result = KeyCheck()

    def add(name: str, state: str, detail: str, critical: bool = True) -> None:
        check = Check(name, state, detail, critical)
        result.checks.append(check)
        if on_check:
            on_check(check)

    skew_noted = []

    def note_skew(reply: Reply) -> None:
        if reply.server_time is None or skew_noted:
            return
        skew = clock() - reply.server_time
        if abs(skew) > MAX_SKEW_S + 1:  # the Date header has whole seconds
            skew_noted.append(skew)
            add("Jam VPS", WARN, f"meleset {skew:+.0f} dtk dari server Chainlink; tanda tangan bisa ditolak. "
                                  "Perbaiki: timedatectl set-ntp true", critical=False)

    if not api_key or not secret:
        add("Key", FAIL, "API key dan user secret harus diisi")
        return result
    if not UUID_RE.match(api_key):
        add("Bentuk API key", WARN, "biasanya UUID (8-4-4-4-12 huruf/angka); periksa salinannya", critical=False)
    if not FEED_RE.match(feed_id or ""):
        add("Feed ID", FAIL, "harus 0x diikuti 64 huruf/angka hex")
        return result

    accepted = None
    refused, unreachable = [], []
    for net in networks:
        reply = call(session, hosts[net], "/api/v1/feeds", api_key, secret, clock, timeout)
        note_skew(reply)
        if reply.status is None:
            unreachable.append(f"{net}: {reply.message}")
        elif reply.status == 401:
            refused.append(net)
        else:
            accepted = (net, reply)
            break
    if accepted is None:
        if refused:
            add("Login", FAIL, f"ditolak (HTTP 401) di {' dan '.join(refused)}: API key atau secret salah, "
                               "atau key sudah dicabut" + ("; jam VPS juga meleset" if skew_noted else ""))
        else:
            add("Login", FAIL, "tidak bisa menghubungi Chainlink: " + "; ".join(unreachable))
        return result

    net, reply = accepted
    base = hosts[net]
    result.network = net
    if reply.status == 200:
        add(f"Login {net}", PASS, f"diterima ({hosts[net].split('//')[1]})")
    elif reply.status in (403, 404):
        add(f"Login {net}", WARN, f"diterima, tapi daftar feed tidak tersedia: {explain(reply)}", critical=False)
    else:
        add(f"Login {net}", FAIL, f"belum bisa dipastikan: {explain(reply)}")
        return result
    if net == "testnet":
        add("Jaringan", WARN, "ini key TESTNET: harganya data uji, bukan harga pasar. Pasar Polymarket "
                              "memakai mainnet", critical=False)

    decimals, feed_named = DEFAULT_DECIMALS, False
    feeds = reply.data.get("feeds") if isinstance(reply.data, dict) else None
    if isinstance(feeds, list):
        feeds = [f for f in feeds if isinstance(f, dict)]
        match = next((f for f in feeds if str(f.get("feedID") or "").lower() == feed_id.lower()), None)
        if match is not None:
            feed_named = True
            decimals = _decimals(match)
            add("Feed", PASS, f"{match.get('name') or _short(feed_id)} ada di langganan ({decimals} desimal)")
        else:
            btc = [f for f in feeds if _is_btc_usd(f) and FEED_RE.match(str(f.get("feedID") or ""))
                   and feed_version(str(f["feedID"]))[0] == 3]
            if btc:
                feed_named, decimals = True, _decimals(btc[0])
                add("Feed", WARN, f"{_short(feed_id)} tidak ada di daftar key ini; memakai "
                                  f"{btc[0].get('name') or 'BTC/USD'} {_short(str(btc[0]['feedID']))} "
                                  f"({decimals} desimal)", critical=False)
                feed_id = str(btc[0]["feedID"])
            else:
                add("Feed", WARN, f"{_short(feed_id)} tidak ada di daftar key ini ({len(feeds)} feed); "
                                  "tetap dicoba", critical=False)
    result.feed_id = feed_id

    reply = call(session, base, f"/api/v1/reports/latest?feedID={feed_id}", api_key, secret, clock, timeout)
    note_skew(reply)
    report = reply.data.get("report") if isinstance(reply.data, dict) else None
    if reply.status != 200 or not isinstance(report, dict):
        add("Laporan harga terbaru", FAIL, explain(reply) if reply.status != 200 else "jawaban tanpa laporan")
        return result
    result.active = True
    try:
        latest = decode_report(report.get("fullReport"), feed_id)
    except DsError as exc:
        add("Laporan harga terbaru", WARN, f"diterima, tapi tidak bisa dibaca cek ini: {exc}", critical=False)
        return result
    unit = 10.0 ** decimals
    price = latest["price_raw"] / unit
    result.price = price
    age = clock() - latest["observed"]
    detail = f"${price:,.2f}"
    if "bid_raw" in latest:
        detail += f" · bid ${latest['bid_raw'] / unit:,.2f} · ask ${latest['ask_raw'] / unit:,.2f}"
    detail += f"\n{wib(latest['observed'], '%H:%M:%S')} WIB · umur {age:.1f} dtk"
    add("Laporan harga terbaru", PASS if age <= STALE_S else WARN,
        detail + ("" if age <= STALE_S else " (basi)"), critical=False)
    if not feed_named and _looks_btc(feed_id) and not 1_000 <= price <= 10_000_000:
        add("Desimal", WARN, f"angka harga aneh; mungkin bukan {decimals} desimal", critical=False)

    if net != "mainnet" or points is None:
        return result
    try:
        pts = [p for p in points(listen) if p and p[1]]
    except Exception as exc:  # noqa: BLE001 - only the comparison is lost
        add("Banding stream Polymarket", WARN, f"stream tidak terbaca ({type(exc).__name__}: {exc})", critical=False)
        return result
    if not pts:
        add("Banding stream Polymarket", WARN, "stream Chainlink Polymarket tidak mengirim data; dilewati",
            critical=False)
        return result
    timed = [p for p in pts if p[0] is not None]
    whole = [p for p in timed if abs(p[0] - round(p[0])) < 1e-6]
    if timed:
        ts, value = max(whole or timed, key=lambda p: p[0])
        second = int(round(ts)) if whole else int(ts)
        reply = call(session, base, f"/api/v1/reports?feedID={feed_id}&timestamp={second}", api_key, secret,
                     clock, timeout)
        report = reply.data.get("report") if isinstance(reply.data, dict) else None
        if reply.status == 200 and isinstance(report, dict):
            try:
                same_time = decode_report(report.get("fullReport"), feed_id)
            except DsError:
                same_time = None
            if same_time is not None and abs(same_time["observed"] - ts) < 0.5:
                _compare(add, value, same_time["price_raw"] / unit, ts, ts)
                return result
    ts, value = min(pts, key=lambda p: abs((p[0] if p[0] is not None else clock()) - latest["observed"]))
    _compare(add, value, price, ts if ts is not None else clock(), latest["observed"])
    return result


def _looks_btc(feed_id: str) -> bool:
    return feed_id.lower() == BTC_USD


def _decimals(feed: dict) -> int:
    try:
        value = int(feed.get("decimals", DEFAULT_DECIMALS))
    except (TypeError, ValueError):
        return DEFAULT_DECIMALS
    return value if 0 <= value <= 36 else DEFAULT_DECIMALS


def _compare(add: Callable, poly: float, ds: float, poly_ts: float, ds_ts: float) -> None:
    diff = poly - ds
    gap = poly_ts - ds_ts
    when = f"{wib(ds_ts, '%H:%M:%S')} WIB"
    if abs(gap) < 0.5:
        if abs(diff) < 0.005:
            add("Banding stream Polymarket", PASS, f"SAMA PERSIS pada {when}: ${ds:,.4f}", critical=False)
        else:
            add("Banding stream Polymarket", WARN, f"pada {when}: Polymarket ${poly:,.4f}, Data Streams "
                                                   f"${ds:,.4f} (selisih {diff:+.4f})", critical=False)
    else:
        add("Banding stream Polymarket", WARN, f"waktu tidak pas ({gap:+.1f} dtk): Polymarket ${poly:,.2f}, "
                                               f"Data Streams ${ds:,.2f} (selisih {diff:+.2f})", critical=False)
