// DASHBOARD GABUNGAN: satu halaman web untuk semua akun (Akun1-4). Dijalankan oleh proses ringkasan
// (`node src/index.js summary`). Hanya MEMBACA: data diambil dari dashboard tiap bot (/api/state di
// 127.0.0.1:<DASHBOARD_PORT akun>) dan, bila bot tidak terjangkau, dari <logDir>/status.json.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { SECURITY_HEADERS, broadcast, createBasicAuth } from './server.js';

const PUBLIC_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), 'public');
const STATIC = {
  '/': ['semua.html', 'text/html; charset=utf-8'],
  '/index.html': ['semua.html', 'text/html; charset=utf-8'],
  '/semua.js': ['semua.js', 'text/javascript; charset=utf-8'],
  '/styles.css': ['styles.css', 'text/css; charset=utf-8'],
  '/semua.css': ['semua.css', 'text/css; charset=utf-8'],
  '/favicon.svg': ['favicon.svg', 'image/svg+xml'],
};
const BOT_STRATEGIES = ['sniper', 'sniper-probe', 'opener', 'late', 'cheap'];
const DAY = () => new Date().toISOString().slice(0, 10);
const r2 = (x) => Math.round(x * 100) / 100;

/** Perkecil deret [t, nilai] menjadi paling banyak n titik (titik terakhir selalu ikut). */
export function downsample(series, n) {
  if (!Array.isArray(series) || series.length <= n) return series ?? [];
  const step = (series.length - 1) / (n - 1);
  const out = [];
  for (let i = 0; i < n - 1; i++) out.push(series[Math.round(i * step)]);
  out.push(series[series.length - 1]);
  return out;
}

/** Harga 4 aset untuk pita harga & grafik kecil: harga terakhir, perubahan 1 jam, deret 1 jam (diringkas). */
function condensePrices(prices) {
  const out = {};
  for (const [asset, v] of Object.entries(prices ?? {})) {
    const series = (v?.series ?? []).filter((x) => Array.isArray(x) && Number.isFinite(x[1]));
    if (!series.length && !Number.isFinite(v?.spot)) continue;
    const spot = Number.isFinite(v?.spot) ? v.spot : series.at(-1)[1];
    const first = series[0]?.[1];
    out[asset] = { spot, change: Number.isFinite(first) && first ? spot / first - 1 : null, source: v?.source ?? null, series: downsample(series, 90) };
  }
  return out;
}

function readStatus(logDir) {
  try {
    return JSON.parse(fs.readFileSync(path.join(logDir, 'status.json'), 'utf8'));
  } catch {
    return null;
  }
}

/** Ambil /api/state satu bot (dengan login bila tampilan publiknya dimatikan). */
async function fetchState(acc, { fetchImpl, timeoutMs }) {
  const headers = {};
  if (acc.user && acc.password) headers.authorization = `Basic ${Buffer.from(`${acc.user}:${acc.password}`).toString('base64')}`;
  const res = await fetchImpl(`http://127.0.0.1:${acc.port}/api/state`, { headers, signal: AbortSignal.timeout(timeoutMs) });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

/** Ringkas snapshot satu bot menjadi data yang dibutuhkan halaman gabungan. */
export function condenseAccount(acc, snap, status, now = Date.now()) {
  const official = status?.official && status.official.day === DAY() ? status.official : null;
  const base = { name: acc.name, port: acc.port, official, updatedAt: snap?.now ?? status?.at ?? null };
  if (!snap) {
    return {
      ...base,
      ok: false,
      error: acc.error ?? 'dashboard bot tidak terjangkau',
      mode: status ? (status.live ? 'LIVE' : 'DRY-RUN') : null,
      balance: Number.isFinite(status?.balance) ? status.balance : null,
      today: status?.today ?? null,
      total: status?.total ?? null,
      markets: [],
      recent: [],
      curve: [],
      logs: [],
    };
  }
  const by = snap.stats?.byStrategy ?? {};
  const total = BOT_STRATEGIES.reduce((a, k) => ({ pnl: a.pnl + (by[k]?.pnl ?? 0), n: a.n + (by[k]?.trades ?? 0), w: a.w + (by[k]?.wins ?? 0) }), { pnl: 0, n: 0, w: 0 });
  const lb = snap.liveBook;
  return {
    ...base,
    ok: true,
    mode: snap.mode,
    paused: !!snap.paused,
    halted: snap.halted || null,
    maintenance: !!snap.maintenance,
    startedAt: snap.startedAt ?? null,
    gateway: lb ? { connected: !!lb.connected, downSince: lb.downSince ?? null } : null,
    balance: Number.isFinite(snap.account?.available) ? snap.account.available : null,
    exposureUsd: Number.isFinite(snap.exposureUsd) ? snap.exposureUsd : 0,
    today: snap.stats?.today ?? null,
    total,
    late: !!snap.config?.snipe?.late,
    markets: (snap.markets ?? [])
      .filter((m) => m.secondsLeft > -15 && (m.secondsLeft <= 600 || m.hasPosition || m.order))
      // Market yang belum dievaluasi bot (mis. 15 mnt/1 jam yang masih lama) tidak ditampilkan sebagai kartu kosong
      .filter((m) => m.decision || m.order || m.hasPosition || Number.isFinite(m.pUp))
      .map((m) => ({
        id: m.id,
        asset: m.asset,
        durationSec: m.durationSec ?? 300,
        endMs: m.endMs,
        pUp: m.pUp,
        decision: m.decision,
        order: m.order,
        hasPosition: !!m.hasPosition,
        position: m.position ?? null,
        startMs: m.startMs ?? null,
        strike: Number.isFinite(m.strike) ? m.strike : null,
        spot: Number.isFinite(m.spot) ? m.spot : null,
        askUp: m.book?.up?.bestAsk ?? null,
        askDown: m.book?.down?.bestAsk ?? null,
        live: m.bookSource === 'gateway',
        twap: Number.isFinite(m.twap?.avg) ? { avg: m.twap.avg, seconds: m.twap.seconds ?? null, window: m.twap.window ?? 60, final: !!m.twap.final, done: !!m.twap.done, live: !!m.twap.live } : null,
      })),
    recent: (snap.tradeHistory ?? snap.history ?? [])
      .filter((h) => h.trade && !h.trade.probe)
      .slice(-25)
      .map((h) => ({
        account: acc.name,
        endMs: h.endMs ?? h.ts,
        asset: h.asset,
        durationSec: h.durationSec ?? 300,
        outcome: h.outcome,
        side: h.trade.side,
        price: h.trade.price,
        quantity: h.trade.quantity,
        pnl: h.trade.pnl,
        won: !!h.trade.won,
        strategy: h.trade.strategy ?? null,
      })),
    // Kurva PnL 24 jam (semua posisi bot yang sudah selesai, termasuk probe: uang asli).
    // trades24h dari bot (lengkap 24 jam); bot versi lama: dari history (hanya ~200 market terakhir).
    curve: (Array.isArray(snap.trades24h)
      ? snap.trades24h.filter((t) => Array.isArray(t) && Number.isFinite(t[1]) && t[0] >= now - 24 * 3600_000).map((t) => [t[0], r2(t[1])])
      : (snap.history ?? []).filter((h) => h.trade && Number.isFinite(h.trade.pnl) && (h.endMs ?? h.ts) >= now - 24 * 3600_000).map((h) => [h.endMs ?? h.ts, r2(h.trade.pnl)])
    ).sort((a, b) => a[0] - b[0]),
    logs: (snap.logs ?? [])
      .filter((l) => l.level !== 'debug')
      .slice(-30)
      .map((l) => ({ ts: Date.parse(l.ts), level: l.level, msg: String(l.msg ?? '').slice(0, 300) })),
    pingMs: Number.isFinite(snap.latency?.ping?.lastMs) ? snap.latency.ping.lastMs : null,
    maxExposure: Number.isFinite(snap.config?.maxOpenExposureUsd) ? snap.config.maxOpenExposureUsd : null,
    prices: condensePrices(snap.prices),
  };
}

/** Gabungkan semua akun: total, round berjalan (per market, kolom per akun), hasil terbaru. */
export function combine(views, now = Date.now()) {
  const totals = { balance: 0, balanceKnown: false, todayPnl: 0, todayN: 0, todayW: 0, officialPnl: 0, officialN: 0, officialKnown: false, pnl: 0, n: 0, w: 0, exposure: 0, online: 0 };
  const markets = new Map();
  let recent = [];
  let logs = [];
  let prices = {};
  for (const v of views) {
    // Harga sama untuk semua akun: ambil dari akun pertama yang punya, jangan dikirim berulang
    if (v.prices && !Object.keys(prices).length) prices = v.prices;
    delete v.prices;
    if (v.ok) totals.online++;
    if (Number.isFinite(v.balance)) {
      totals.balance += v.balance;
      totals.balanceKnown = true;
    }
    totals.todayPnl += v.today?.botPnl ?? 0;
    totals.todayN += v.today?.botTrades ?? 0;
    totals.todayW += v.today?.botWins ?? 0;
    if (v.official) {
      totals.officialPnl += v.official.pnl ?? 0;
      totals.officialN += v.official.n ?? 0;
      totals.officialKnown = true;
    }
    totals.pnl += v.total?.pnl ?? 0;
    totals.n += v.total?.n ?? 0;
    totals.w += v.total?.w ?? 0;
    totals.exposure += v.exposureUsd ?? 0;
    for (const m of v.markets ?? []) {
      if (!markets.has(m.id)) markets.set(m.id, { id: m.id, asset: m.asset, durationSec: m.durationSec, endMs: m.endMs, pUp: m.pUp, startMs: null, strike: null, spot: null, askUp: null, askDown: null, live: false, twap: null, cells: {} });
      const row = markets.get(m.id);
      for (const k of ['pUp', 'startMs', 'strike', 'spot', 'askUp', 'askDown']) if (!Number.isFinite(row[k]) && Number.isFinite(m[k])) row[k] = m[k];
      row.live ||= !!m.live;
      // TWAP: utamakan rata-rata resmi yang sedang berjalan (jendela akhir), lalu yang paling banyak detiknya
      const better = (a, b) =>
        (a.final && !b.final) || (a.final === b.final && ((a.seconds ?? 0) > (b.seconds ?? 0) || ((a.seconds ?? 0) === (b.seconds ?? 0) && a.live && !b.live)));
      if (m.twap && (!row.twap || better(m.twap, row.twap))) row.twap = m.twap;
      row.cells[v.name] = { decision: m.decision, order: m.order, hasPosition: m.hasPosition, position: m.position };
    }
    recent = recent.concat(v.recent ?? []);
    logs = logs.concat((v.logs ?? []).map((l) => ({ ...l, account: v.name })));
    delete v.logs;
    if (Number.isFinite(v.maxExposure)) totals.maxExposure = (totals.maxExposure ?? 0) + v.maxExposure;
  }
  recent.sort((a, b) => b.endMs - a.endMs);
  logs.sort((a, b) => b.ts - a.ts);
  const rounds = [...markets.values()].sort((a, b) => a.endMs - b.endMs || a.asset.localeCompare(b.asset));
  return { now, accounts: views, totals, rounds, recent: recent.slice(0, 40), logs: logs.slice(0, 40), prices };
}

/**
 * @param {{accounts: {name:string, port:number, logDir:string, user?:string, password?:string}[], cfg: any, log: any, fetchImpl?: typeof fetch}} deps
 */
export function startCombinedDashboard({ accounts, cfg, log, fetchImpl = fetch, intervalMs = 3000 }) {
  const host = cfg.dashboardHost ?? '0.0.0.0';
  const port = cfg.combinedDashboardPort;
  const password = cfg.dashboardPassword;
  const loginRequired = cfg.dashboardPublicView === false && !!password && password.length >= 8;
  const checkAuth = loginRequired ? createBasicAuth({ user: cfg.dashboardUser, password, log }) : null;
  const clients = new Map();
  let cache = null;
  let pending = null;

  async function refresh() {
    const views = await Promise.all(
      accounts.map(async (acc) => {
        const status = readStatus(acc.logDir);
        try {
          return condenseAccount(acc, await fetchState(acc, { fetchImpl, timeoutMs: 2500 }), status);
        } catch (e) {
          return condenseAccount({ ...acc, error: `dashboard bot tidak terjangkau (${e.name === 'TimeoutError' ? 'timeout' : e.message})` }, null, status);
        }
      }),
    );
    cache = { at: Date.now(), data: combine(views) };
    return cache.data;
  }
  /** Data terbaru (dibagi bersama: banyak layar tidak membuat banyak permintaan ke bot). */
  function state() {
    if (cache && Date.now() - cache.at < intervalMs - 200) return Promise.resolve(cache.data);
    pending ??= refresh().finally(() => (pending = null));
    return pending;
  }

  const send = (res, status, type, body) => {
    res.writeHead(status, { ...SECURITY_HEADERS, 'content-type': type, 'cache-control': 'no-store' });
    res.end(body);
  };

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    try {
      if (url.pathname === '/healthz') return send(res, 200, 'text/plain', 'ok');
      if (checkAuth && !checkAuth(req, res)) return;
      if (req.method === 'GET' && STATIC[url.pathname]) {
        const [file, type] = STATIC[url.pathname];
        return send(res, 200, type, fs.readFileSync(path.join(PUBLIC_DIR, file)));
      }
      if (req.method === 'GET' && url.pathname === '/api/state') return send(res, 200, 'application/json; charset=utf-8', JSON.stringify(await state()));
      if (req.method === 'GET' && url.pathname === '/api/stream') {
        res.writeHead(200, { ...SECURITY_HEADERS, 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-store', connection: 'keep-alive', 'x-accel-buffering': 'no' });
        res.write('retry: 3000\n\n');
        req.socket.setKeepAlive?.(true, 30_000);
        clients.set(res, { admin: false, stuckSince: null });
        res.write(`data: ${JSON.stringify(await state())}\n\n`);
        req.on('close', () => clients.delete(res));
        return;
      }
      send(res, 404, 'application/json', JSON.stringify({ error: 'not found' }));
    } catch (e) {
      log.error(`Dashboard gabungan error: ${e.message}`);
      if (!res.headersSent) send(res, 500, 'application/json', JSON.stringify({ error: 'internal error' }));
      else res.end();
    }
  });

  const timer = setInterval(async () => {
    if (!clients.size) return;
    const data = await state().catch(() => null);
    if (data) broadcast(clients, () => `data: ${JSON.stringify(data)}\n\n`);
  }, intervalMs);
  timer.unref();

  server.on('error', (e) => log.error(`Dashboard gabungan gagal listen di ${host}:${port}: ${e.message}`));
  server.on('close', () => clearInterval(timer));
  server.listen(port, host, () => {
    const shown = host === '0.0.0.0' ? 'IP_VPS_ANDA' : host;
    log.info(`Dashboard gabungan ${accounts.length} akun aktif: http://${shown}:${port}${loginRequired ? ' (wajib login)' : ' (tanpa login, hanya melihat)'}`);
  });
  return server;
}
