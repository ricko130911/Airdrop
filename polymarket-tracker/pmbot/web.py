"""Small built-in website: `python -m pmbot serve` runs the bot and shows it at http://HOST:PORT/."""

from __future__ import annotations

import json
import logging
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from pmtracker.store import Store

from .live import JOURNAL, KeepAlive
from .pmprices import PolymarketCryptoPrices
from .report import snapshot

log = logging.getLogger("pmbot")

PAGE = """<!doctype html>
<html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>pmbot — paper trading</title>
<style>
:root{--bg:#0f1115;--card:#181b22;--fg:#e8eaf0;--mut:#8b93a7;--pos:#2fbf71;--neg:#e5484d;--acc:#4c8dff}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:1100px;margin:0 auto;padding:16px}h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:22px 0 8px}
.mut{color:var(--mut)}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:12px}
.card{background:var(--card);border-radius:10px;padding:12px}.k{font-size:12px;color:var(--mut)}.v{font-size:20px;font-weight:600;margin-top:2px}
.pos{color:var(--pos)}.neg{color:var(--neg)}table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:6px 8px;text-align:right;border-bottom:1px solid #262a33;white-space:nowrap}th{color:var(--mut);font-weight:500}
td:first-child,th:first-child,td:nth-child(2),th:nth-child(2){text-align:left}.wrap{overflow-x:auto;background:var(--card);border-radius:10px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}svg{width:100%;display:block}
.live{background:var(--card);border-radius:12px;padding:14px;margin-top:12px}
.lhead{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}
.cd{font-size:28px;font-weight:700;font-variant-numeric:tabular-nums}
.lgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:10px}
.big{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums;margin-top:2px}
.side{border-radius:10px;padding:10px;background:#11141a}.side .big{font-size:26px}
.bar{height:8px;border-radius:4px;background:#262a33;overflow:hidden;margin-top:10px}.bar>i{display:block;height:100%;background:var(--acc)}
.small{font-size:12px;color:var(--mut);margin-top:6px}
</style></head><body><main>
<h1>pmbot · BTC Up/Down 5 menit · paper trading</h1>
<div class="mut" id="sub">memuat…</div>
<section class="live" id="live">
  <div class="lhead"><div><div class="k">Pasar sekarang</div><div id="lmarket" class="v">–</div></div>
  <div style="text-align:right"><div class="k">Sisa waktu</div><div class="cd" id="lcd">–</div></div></div>
  <div class="bar"><i id="lbar" style="width:0%"></i></div>
  <div class="lgrid">
    <div><div class="k">Price to beat</div><div class="big" id="lptb">–</div></div>
    <div><div class="k">Harga BTC sekarang (rata-rata 60 dtk)</div><div class="big" id="lbtc">–</div><div class="small" id="ldiff"></div></div>
  </div>
  <div class="lgrid">
    <div class="side"><div class="k">Saham UP</div><div class="big pos" id="lup">–</div><div class="small" id="lupq"></div></div>
    <div class="side"><div class="k">Saham DOWN</div><div class="big neg" id="ldown">–</div><div class="small" id="ldownq"></div></div>
    <div class="side"><div class="k">Model bot: peluang Up</div><div class="big" id="lmodel">–</div><div class="small" id="lreason"></div></div>
  </div>
  <div class="small" id="lprev"></div>
</section>
<div class="grid" id="kpis"></div>
<h2>Kurva ekuitas</h2><div class="card"><svg id="chart" height="220"></svg></div>
<h2>Per hari</h2><div class="wrap"><table id="daily"></table></div>
<h2>Pasar terakhir</h2><div class="wrap"><table id="markets"></table></div>
<h2>Order terakhir</h2><div class="wrap"><table id="orders"></table></div>
<p class="mut">Uang simulasi. Halaman diperbarui otomatis setiap 10 detik.</p>
</main><script>
const q = new URLSearchParams(location.search), tok = q.get('token') ? '?token=' + encodeURIComponent(q.get('token')) : '';
const usd = v => v == null ? '–' : (v < 0 ? '-$' : '$') + Math.abs(v).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const sgn = v => v == null ? '' : v > 0 ? 'pos' : v < 0 ? 'neg' : '';
function el(tag, text, cls) { const e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; }
function card(k, v, cls) { const c = el('div', null, 'card'); c.append(el('div', k, 'k'), el('div', v, 'v ' + (cls || ''))); return c; }
function table(id, cols, rows) {
  const t = document.getElementById(id); t.replaceChildren();
  const h = el('tr'); cols.forEach(c => h.append(el('th', c[0]))); t.append(h);
  rows.forEach(r => { const tr = el('tr'); cols.forEach(c => { const v = c[2] ? c[2](r[c[1]]) : r[c[1]]; tr.append(el('td', v == null ? '–' : v, c[3] ? c[3](r[c[1]]) : '')); }); t.append(tr); });
  if (!rows.length) { const tr = el('tr'), td = el('td', 'Belum ada data', 'mut'); td.colSpan = cols.length; tr.append(td); t.append(tr); }
}
function chart(rows) {
  const svg = document.getElementById('chart'), W = svg.clientWidth || 600, H = 220, P = 36; svg.replaceChildren();
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  if (rows.length < 2) { const t = document.createElementNS('http://www.w3.org/2000/svg', 'text'); t.setAttribute('x', 10); t.setAttribute('y', 30); t.setAttribute('fill', '#8b93a7'); t.textContent = 'Belum ada pasar selesai'; svg.append(t); return; }
  const ys = rows.map(r => r.equity), lo = Math.min(...ys), hi = Math.max(...ys), pad = (hi - lo) * 0.1 || 1;
  const x = i => P + i * (W - P - 8) / (rows.length - 1), y = v => 8 + (hi + pad - v) * (H - 30) / (hi - lo + 2 * pad);
  const ns = 'http://www.w3.org/2000/svg';
  [lo, (lo + hi) / 2, hi].forEach(v => { const t = document.createElementNS(ns, 'text'); t.setAttribute('x', 2); t.setAttribute('y', y(v) + 4); t.setAttribute('fill', '#8b93a7'); t.setAttribute('font-size', 11); t.textContent = Math.round(v); svg.append(t); });
  const p = document.createElementNS(ns, 'polyline');
  p.setAttribute('points', rows.map((r, i) => x(i) + ',' + y(r.equity)).join(' '));
  p.setAttribute('fill', 'none'); p.setAttribute('stroke', ys[ys.length - 1] >= ys[0] ? '#2fbf71' : '#e5484d'); p.setAttribute('stroke-width', 2); svg.append(p);
  rows.forEach((r, i) => { const c = document.createElementNS(ns, 'circle'); c.setAttribute('cx', x(i)); c.setAttribute('cy', y(r.equity)); c.setAttribute('r', 6); c.setAttribute('fill', 'transparent');
    const tt = document.createElementNS(ns, 'title'); tt.textContent = `${r.time} UTC — ekuitas ${usd(r.equity)} (${r.pnl >= 0 ? '+' : ''}${usd(r.pnl)})`; c.append(tt); svg.append(c); });
}
async function load() {
  try {
    const d = await (await fetch('api/data' + tok)).json(), s = d.status[0], m = d.summary[0];
    const alive = s.state === 'HIDUP';
    document.getElementById('sub').replaceChildren(el('span', null, 'dot'), el('span', `${alive ? 'Bot hidup' : 'Bot MATI'} · heartbeat ${s.heartbeat_age_sec ?? '–'} detik lalu · ${s.market || '–'} · sisa ${s.seconds_left ?? '–'}s · ${s.lead || '–'} ${s.move_bps ?? '–'}bp · p_low ${s.p_low ?? '–'} · ${s.reason || ''}`));
    document.querySelector('#sub .dot').style.background = alive ? 'var(--pos)' : 'var(--neg)';
    const k = document.getElementById('kpis'); k.replaceChildren(
      card('Ekuitas', usd(m.equity), sgn(m.equity - m.start_equity)), card('PnL', usd(m.pnl), sgn(m.pnl)),
      card('ROI per modal', m.roi_pct == null ? '–' : m.roi_pct + '%', sgn(m.roi_pct)),
      card('Pasar menang', `${m.markets_won}/${m.markets_settled}` + (m.win_rate_pct == null ? '' : ` (${m.win_rate_pct}%)`)),
      card('Order', m.orders), card('Posisi terbuka', `${m.open_positions} (${usd(m.open_cost)})`),
      card('Interval 90% PnL', m.ci90_low == null ? 'butuh ≥5 pasar' : `${usd(m.ci90_low)} … ${usd(m.ci90_high)}`, m.ci90_low > 0 ? 'pos' : ''));
    chart(d.equity);
    table('daily', [['Hari', 'day'], ['Pasar', 'markets'], ['Menang', 'won'], ['PnL', 'pnl', usd, sgn], ['ROI', 'roi_pct', v => v == null ? '–' : v + '%', sgn]], d.daily.slice().reverse());
    table('markets', [['Waktu (UTC)', 'time'], ['Pasar', 'market'], ['Dibeli', 'bought'], ['Pemenang', 'winner'], ['Modal', 'cost', usd], ['Kembali', 'payout', usd], ['PnL', 'pnl', usd, sgn]], d.markets.slice(-30).reverse());
    table('orders', [['Waktu (UTC)', 'time'], ['Pasar', 'market'], ['Sisi', 'side'], ['Share', 'shares'], ['Harga', 'avg_price'], ['Biaya', 'cost', usd], ['p_low', 'p_low'], ['Edge ¢', 'edge_cents'], ['Sisa s', 'seconds_left'], ['Status', 'status']], d.orders.slice(-50).reverse());
  } catch (e) { document.getElementById('sub').textContent = 'Gagal memuat data: ' + e; }
}
let L = null, Lat = 0;
const n0 = v => v == null ? '–' : '$' + Number(v).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const cents = v => v == null ? '–' : Math.round(v * 100) + '¢';
const hm = t => new Date(t * 1000).toISOString().slice(11, 16);
function setText(id, t, cls) { const e = document.getElementById(id); e.textContent = t; if (cls !== undefined) e.className = e.className.replace(/ ?(pos|neg)/g, '') + (cls ? ' ' + cls : ''); }
function drawLive() {
  if (!L) return;
  const left = Math.max(0, L.end - (L.ts + (Date.now() / 1000 - Lat)));
  setText('lcd', `${Math.floor(left / 60)}:${String(Math.floor(left % 60)).padStart(2, '0')}`);
  document.getElementById('lbar').style.width = (100 * (1 - left / (L.end - L.start))) + '%';
}
async function loadLive() {
  try {
    const r = await fetch('api/live' + tok); if (!r.ok) return;
    L = await r.json(); Lat = Date.now() / 1000; if (!L || !L.end) return;
    setText('lmarket', `BTC Up/Down ${hm(L.start)}–${hm(L.end)} UTC`);
    setText('lptb', n0(L.price_to_beat));
    setText('lbtc', n0(L.price_now), L.diff == null ? '' : L.diff >= 0 ? 'pos' : 'neg');
    const age = L.price_now_ts == null ? null : Math.max(0, Math.round(Date.now() / 1000 - L.price_now_ts));
    setText('ldiff', L.diff == null ? 'menunggu data Polymarket' :
      `${L.diff >= 0 ? '▲ +' : '▼ -'}${n0(Math.abs(L.diff))} dari price to beat → ${L.lead} unggul` + (age == null ? '' : ` · ${age} dtk lalu`));
    setText('lup', cents(L.up_ask)); setText('lupq', `beli ${cents(L.up_ask)} · jual ${cents(L.up_bid)}`);
    setText('ldown', cents(L.down_ask)); setText('ldownq', `beli ${cents(L.down_ask)} · jual ${cents(L.down_bid)}`);
    setText('lmodel', L.model_p_up == null ? '–' : Math.round(L.model_p_up * 100) + '%');
    setText('lreason', L.reason ? 'keputusan terakhir: ' + L.reason : '');
    setText('lprev', (L.prev_open == null ? '' : `Pasar ${hm(L.prev_start)}–${hm(L.start)}: price to beat ${n0(L.prev_open)} → penutupan ` +
      (L.prev_close == null ? 'menunggu…' : `${n0(L.prev_close)} → ${L.prev_close >= L.prev_open ? 'UP' : 'DOWN'} menang`) + '. ') +
      'Price to beat dan harga sekarang diambil langsung dari Polymarket (Chainlink BTC/USD, rata-rata 60 detik), sama dengan polymarket.com.');
    drawLive();
  } catch (e) {}
}
load(); setInterval(load, 10000); addEventListener('resize', load);
loadLive(); setInterval(loadLive, 1000); setInterval(drawLive, 250);
</script></body></html>"""


class QuietServer(ThreadingHTTPServer):
    """A public port gets dropped connections and scanners all day; don't print tracebacks for them."""

    daemon_threads = True
    DROPPED = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, self.DROPPED):
            return
        log.warning("web: %s: %s (dari %s)", type(exc).__name__, exc, client_address[0])


def live_payload(bot_live: dict, prices: PolymarketCryptoPrices | None, now: float) -> dict:
    """The live panel: Polymarket's price to beat and current TWAP, plus the bot's quotes and model
    (bot values only if they belong to the window that is running now)."""
    window = prices.window if prices else 300
    start = int(now) // window * window
    data = dict(bot_live) if bot_live.get("start") == start else {}
    data.update(start=start, end=start + window, seconds_left=round(start + window - now, 1))
    if prices is not None and prices.supported:
        ptb = prices.window_prices(start).get("open")
        point = prices.twap_now(start)
        data["price_to_beat"] = ptb
        if point:
            data["price_now_ts"], data["price_now"] = point
            if ptb is not None:
                data["diff"] = point[1] - ptb
                data["lead"] = "Up" if point[1] >= ptb else "Down"
        prev = prices.window_prices(start - window)
        data.update(prev_start=start - window, prev_open=prev.get("open"), prev_close=prev.get("close"))
    return data


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 8787, mode: str = "paper",
                bankroll: float = 1000.0, token: str | None = None, window_min: int = 5,
                prices: PolymarketCryptoPrices | None = None) -> ThreadingHTTPServer:
    prices = prices if prices is not None else PolymarketCryptoPrices(KeepAlive().get, window_min=window_min)

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # close connections that send nothing

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            given = parse_qs(url.query).get("token", [""])[0]
            if token and not secrets.compare_digest(given.encode(), token.encode()):
                return self._send(403, b"token salah", "text/plain; charset=utf-8")
            if url.path in ("/", "/index.html"):
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if url.path == "/api/live":
                store = Store(db_path)
                try:
                    store.db.executescript(JOURNAL)
                    row = store.db.execute("SELECT data FROM bot_live WHERE mode=?", (mode,)).fetchone()
                finally:
                    store.close()
                body = live_payload(json.loads(row[0]) if row else {}, prices, time.time())
                return self._send(200, json.dumps(body).encode(), "application/json")
            if url.path == "/api/data":
                store = Store(db_path)  # one connection per request: sqlite objects are per thread
                try:
                    body = json.dumps(snapshot(store, mode, bankroll)).encode()
                finally:
                    store.close()
                return self._send(200, body, "application/json")
            return self._send(404, b"not found", "text/plain")

        def log_message(self, *args):  # keep the bot's log readable
            pass

    return QuietServer((host, port), Handler)
