// Dashboard gabungan semua akun: data dari /api/state tiap bot, cadangan status.json bila bot tidak terjangkau.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { condenseAccount, combine, startCombinedDashboard, downsample } from '../src/dashboard/combined.js';

const silent = { info() {}, warn() {}, error() {}, debug() {} };
const now = Date.now();
const day = new Date(now).toISOString().slice(0, 10);

export function fakeSnap(name, { pnl = 1, pos = null, decision = 'sniper: tidak ada penjual UP' } = {}) {
  return {
    now,
    mode: 'LIVE',
    paused: false,
    halted: null,
    maintenance: null,
    account: { available: 100 + pnl },
    exposureUsd: pos ? 1.56 : 0,
    accountName: name,
    startedAt: now - 3600_000,
    config: { maxOpenExposureUsd: 200, snipe: { late: null } },
    liveBook: { connected: true, downSince: null },
    latency: { ping: { lastMs: 8.4 } },
    prices: { BTC: { spot: 91000, source: 'binance', series: Array.from({ length: 300 }, (_, k) => [now - (300 - k) * 10_000, 90000 + k]) } },
    logs: [
      { ts: new Date(now - 5000).toISOString(), level: 'debug', msg: 'detail' },
      { ts: new Date(now - 4000).toISOString(), level: 'info', msg: `${name} order terisi` },
    ],
    stats: {
      today: { botPnl: pnl, botTrades: 3, botWins: 3, sniperPnl: 0.2, openerPnl: pnl - 0.2, latePnl: 0 },
      byStrategy: { sniper: { trades: 10, wins: 10, pnl: 5 }, opener: { trades: 20, wins: 18, pnl: 3 }, model: { trades: 99, wins: 1, pnl: -50 } },
    },
    markets: [
      { id: 'M1', asset: 'CC', durationSec: 300, startMs: now - 150_000, endMs: now + 150_000, secondsLeft: 150, pUp: 0.87, strike: 0.153, spot: 0.1534, book: { up: { bestAsk: 0.89 }, down: { bestAsk: 0.15 } }, bookSource: 'gateway', decision, order: null, hasPosition: !!pos, position: pos },
      { id: 'OLD', asset: 'BTC', durationSec: 3600, endMs: now + 3000_000, secondsLeft: 3000, pUp: 0.5, decision: 'menunggu', order: null, hasPosition: false },
      { id: 'IDLE', asset: 'ETH', durationSec: 900, endMs: now + 500_000, secondsLeft: 500, pUp: null, decision: null, order: null, hasPosition: false },
    ],
    history: [
      { ts: now - 60_000, endMs: now - 60_000, asset: 'CC', durationSec: 300, outcome: 'up', trade: { side: 'up', price: 0.78, quantity: 2, pnl: 0.44, won: true, strategy: 'opener' } },
      { ts: now - 30_000, endMs: now - 30_000, asset: 'BTC', durationSec: 300, outcome: 'up', trade: { side: 'up', price: 0.9, quantity: 1, pnl: 0.1, won: true, strategy: 'sniper-probe', probe: true } },
      { ts: now - 30 * 3600_000, endMs: now - 30 * 3600_000, asset: 'BTC', durationSec: 300, outcome: 'up', trade: { side: 'up', price: 0.9, quantity: 1, pnl: 0.1, won: true, strategy: 'sniper' } },
    ],
  };
}

test('condenseAccount & combine: total semua akun, round per market dengan kolom per akun, hasil terbaru', () => {
  const a1 = condenseAccount({ name: 'Akun1', port: 3005 }, fakeSnap('Akun1', { pnl: 3.51, pos: { side: 'up', price: 0.77, quantity: 2, strategy: 'opener' } }), { official: { day, pnl: 3.27, n: 11 } });
  const a2 = condenseAccount({ name: 'Akun2', port: 3006, error: 'dashboard bot tidak terjangkau (timeout)' }, null, { live: true, at: now - 120_000, balance: 288.49, today: { botPnl: 2.36, botTrades: 13, botWins: 13 }, total: { pnl: 158.38, n: 324, w: 316 }, official: { day: '2000-01-01', pnl: 9, n: 1 } });
  assert.deepEqual(a1.total, { pnl: 8, n: 30, w: 28 }); // strategi lama 'model' tidak dihitung
  assert.deepEqual(a1.markets.map((m) => m.id), ['M1']); // market 1 jam yang masih lama & yang belum dievaluasi tidak ditampilkan
  assert.equal(a1.recent.length, 2); // probe tidak ditampilkan
  assert.equal(a2.ok, false);
  assert.equal(a2.official, null); // data resmi hari lain diabaikan
  const d = combine([a1, a2], now);
  assert.equal(d.totals.online, 1);
  assert.equal(Math.round(d.totals.todayPnl * 100), 587);
  assert.equal(Math.round(d.totals.balance * 100), 10351 + 28849);
  assert.deepEqual([d.totals.officialPnl, d.totals.officialKnown], [3.27, true]);
  assert.deepEqual([d.totals.pnl, d.totals.n, d.totals.w], [166.38, 354, 344]);
  assert.equal(d.rounds.length, 1);
  assert.deepEqual(Object.keys(d.rounds[0].cells), ['Akun1']);
  assert.equal(d.rounds[0].cells.Akun1.position.strategy, 'opener');
  // Detail round untuk kartu: acuan, harga, ask, book langsung
  assert.deepEqual([d.rounds[0].strike, d.rounds[0].spot, d.rounds[0].askUp, d.rounds[0].askDown, d.rounds[0].live], [0.153, 0.1534, 0.89, 0.15, true]);
  // Kurva PnL 24 jam (probe ikut: uang asli; riwayat > 24 jam tidak), jurnal tanpa debug, ping, batas exposure
  assert.deepEqual(a1.curve.map((x) => x[1]), [0.44, 0.1]);
  assert.deepEqual(a2.curve, []);
  assert.equal(d.logs.length, 1);
  assert.deepEqual([d.logs[0].account, d.logs[0].msg], ['Akun1', 'Akun1 order terisi']);
  assert.equal(a1.pingMs, 8.4);
  assert.equal(d.totals.maxExposure, 200);
  // Harga dikirim sekali (bukan per akun) dan diringkas
  assert.equal(d.prices.BTC.series.length, 90);
  assert.equal(d.prices.BTC.spot, 91000);
  assert.ok(Math.abs(d.prices.BTC.change - (91000 / 90000 - 1)) < 1e-12);
  assert.equal(d.accounts[0].prices, undefined);
  assert.equal(d.accounts[0].logs, undefined);
});

test('kurva & hasil terbaru memakai daftar posisi bot (bukan 200 market terakhir yang kebanyakan tanpa posisi)', () => {
  const snap = fakeSnap('Akun1');
  // 200 market terakhir semuanya tanpa posisi (sepi), tapi pagi tadi ada posisi
  snap.history = Array.from({ length: 200 }, (_, k) => ({ ts: now - k * 60_000, endMs: now - k * 60_000, asset: 'BTC', outcome: 'up', trade: null }));
  snap.trades24h = [
    [now - 10 * 3600_000, 0.42],
    [now - 9 * 3600_000, -1.5],
    [now - 25 * 3600_000, 9], // lebih dari 24 jam: tidak ikut
  ];
  snap.tradeHistory = [{ ts: now - 9 * 3600_000, endMs: now - 9 * 3600_000, asset: 'CC', durationSec: 300, outcome: 'down', trade: { side: 'up', price: 0.75, quantity: 2, pnl: -1.5, won: false, strategy: 'opener' } }];
  const a = condenseAccount({ name: 'Akun1', port: 3005 }, snap, null);
  assert.deepEqual(a.curve, [
    [now - 10 * 3600_000, 0.42],
    [now - 9 * 3600_000, -1.5],
  ]);
  assert.equal(a.recent.length, 1);
  assert.equal(a.recent[0].pnl, -1.5);
});

test('downsample: paling banyak n titik, titik pertama & terakhir ikut', () => {
  const s = Array.from({ length: 1000 }, (_, i) => [i, i]);
  const d = downsample(s, 90);
  assert.equal(d.length, 90);
  assert.deepEqual([d[0], d.at(-1)], [[0, 0], [999, 999]]);
  assert.equal(downsample(s.slice(0, 5), 90).length, 5);
});

test('server dashboard gabungan: halaman, /api/state, cadangan status.json saat bot mati', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-combined-'));
  const logDir2 = path.join(dir, 'logs-akun2');
  fs.mkdirSync(logDir2);
  fs.writeFileSync(path.join(logDir2, 'status.json'), JSON.stringify({ live: true, at: now, balance: 50, today: { botPnl: 1, botTrades: 1, botWins: 1 }, total: { pnl: 2, n: 2, w: 2 } }));
  const calls = [];
  const fetchImpl = async (url, opts) => {
    calls.push([url, opts.headers.authorization ?? null]);
    if (url.includes(':3006/')) throw new Error('connect ECONNREFUSED');
    return { ok: true, json: async () => fakeSnap('Akun1') };
  };
  const server = startCombinedDashboard({
    accounts: [
      { name: 'Akun1', port: 3005, logDir: path.join(dir, 'logs'), user: 'admin', password: 'rahasia123' },
      { name: 'Akun2', port: 3006, logDir: logDir2 },
    ],
    cfg: { combinedDashboardPort: 0, dashboardHost: '127.0.0.1' },
    log: silent,
    fetchImpl,
  });
  await new Promise((r) => server.once('listening', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    const html = await (await fetch(`${base}/`)).text();
    assert.match(html, /Semua Akun/);
    assert.equal((await fetch(`${base}/semua.js`)).status, 200);
    assert.equal((await fetch(`${base}/semua.css`)).status, 200);
    const st = await (await fetch(`${base}/api/state`)).json();
    assert.deepEqual(st.accounts.map((a) => [a.name, a.ok]), [
      ['Akun1', true],
      ['Akun2', false],
    ]);
    assert.match(st.accounts[1].error, /tidak terjangkau \(connect ECONNREFUSED\)/);
    assert.equal(st.accounts[1].balance, 50);
    assert.equal(st.totals.online, 1);
    assert.ok(calls[0][0].startsWith('http://127.0.0.1:3005/api/state'));
    assert.match(calls[0][1], /^Basic /); // login dikirim bila tampilan publik bot dimatikan
    // Permintaan beruntun memakai data yang sama (tidak membebani bot)
    await fetch(`${base}/api/state`);
    assert.equal(calls.length, 2);
    assert.equal((await fetch(`${base}/api/nope`)).status, 404);
  } finally {
    server.close();
  }
});

test('server dashboard gabungan: wajib login bila DASHBOARD_PUBLIC_VIEW=false', async () => {
  const server = startCombinedDashboard({
    accounts: [],
    cfg: { combinedDashboardPort: 0, dashboardHost: '127.0.0.1', dashboardPublicView: false, dashboardUser: 'admin', dashboardPassword: 'rahasia123' },
    log: silent,
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
  });
  await new Promise((r) => server.once('listening', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    assert.equal((await fetch(`${base}/api/state`)).status, 401);
    const ok = await fetch(`${base}/api/state`, { headers: { authorization: `Basic ${Buffer.from('admin:rahasia123').toString('base64')}` } });
    assert.equal(ok.status, 200);
  } finally {
    server.close();
  }
});
