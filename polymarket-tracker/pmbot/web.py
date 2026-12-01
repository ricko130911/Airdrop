"""Small built-in website: `python -m pmbot serve` runs the bot and shows it at http://HOST:PORT/."""

from __future__ import annotations

import json
import logging
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from pmtracker.store import Store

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
</style></head><body><main>
<h1>pmbot · BTC Up/Down 5 menit · paper trading</h1>
<div class="mut" id="sub">memuat…</div>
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
load(); setInterval(load, 10000); addEventListener('resize', load);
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


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 8787, mode: str = "paper",
                bankroll: float = 1000.0, token: str | None = None) -> ThreadingHTTPServer:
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
