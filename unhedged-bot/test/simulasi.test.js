// Mode simulasi (DRY_RUN=true): order dicek ulang dengan order book baru sebelum dianggap terisi, peringatan "uang asli"
// hanya muncul saat benar-benar uang asli, laporan bisa membaca data simulasi, dan dashboard menghitung berbalik murah.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';
import { RECORD_VERSION, inMode } from '../src/analytics.js';
import { discoverAccounts, reportMode, collectResults, formatResults } from '../src/summary.js';
import { collectLosses } from '../src/losses.js';
import { collectHistory, formatHistory, summarizeHistory, collectRoundCauses } from '../src/sniperhistory.js';
import { collectShadow, collectCheapLive, summarizeCheapLive, summarizeCheap, formatShadow, summarizeOpenerShadow, summarizeSniperShadow } from '../src/shadow.js';
import { collectOpener } from '../src/openerreport.js';
import { condenseAccount } from '../src/dashboard/combined.js';

const INDEX = fileURLToPath(new URL('../src/index.js', import.meta.url));
const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'unh-sim-'));
const SIM = { openerEnabled: false, lateEnabled: false, snipeEnabled: false, snipeProbeEveryRound: false, cheapEnabled: true, cheapUsd: 1, cheapMaxDailyLossUsd: 5, cheapAssets: [], cheapNotify: false };

async function setup({ leftSec = 30, ask = '0.30', pUp = 0.7, cfgExtra = {}, liveBook = null } = {}) {
  const m = structuredClone(fx);
  m.id = 'MKT1';
  const endMs = Date.now() + leftSec * 1000;
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  const setAsk = (x) => (m.orderBookStats = { bestAskByOutcome: { Up: x }, effectiveBestAskByOutcome: {} });
  setAsk(ask);
  const state = { pUp, fail: false, sent: 0 };
  const api = {
    feed: async () => ({ items: [{ type: 'market', market: m }] }),
    market: async () => {
      if (state.fail) throw new Error('jaringan putus');
      return { market: structuredClone(m) };
    },
    placeOrder: async () => {
      state.sent++;
      return { order: { id: '1', status: 'Placed' } };
    },
    openOrders: async () => [],
    cancelOrders: async () => ({}),
    trades: async () => [],
  };
  const logs = [];
  const journal = [];
  const push = (level) => (msg) => logs.push([level, msg]);
  const cfg = { ...loadConfig(), ...SIM, dryRun: true, strategy: 'sniper', assets: ['BTC'], logDir: tmp(), maxOpenExposureUsd: 200, telegramNotifyShots: false, telegramNotifyDry: false, ...cfgExtra };
  const prices = { setAssetSource() {}, series: async () => null, twap: async () => null };
  const bot = new Bot({ cfg, api, prices, liveBook, log: { info: push('info'), warn: push('warn'), error: push('error'), debug() {}, journal: (r) => journal.push(r) } });
  bot.computeProbability = async (entry) => {
    entry.strike = { value: 68714.62, final: true, source: 'tes' };
    return { pUp: state.pUp, zUp: 0.5, spot: 68800, sigma: 0.001, dataOk: true, knownCount: 30, elapsed: 30 };
  };
  await bot.refreshMarkets();
  return { bot, entry: bot.markets.get('MKT1'), setAsk, state, logs, journal };
}

test('simulasi: order belum terisi saat dikirim; terisi setelah dicek ulang bila penjual masih ada', async () => {
  const { bot, entry, state, logs } = await setup();
  await bot.tick();
  assert.equal(entry.order?.dry, true); // dikirim, belum dinilai
  assert.equal(entry.paper, null);
  assert.equal(entry.hasPosition, false);
  assert.equal(bot.dryOrderPending(), true); // loop dipercepat agar dicek ±1 detik kemudian
  state.pUp = 0.55; // peluang berubah sesudahnya: catatan tetap memakai peluang saat order dikirim
  await bot.tick();
  assert.equal(entry.order, null);
  assert.equal(entry.hasPosition, true);
  assert.deepEqual([entry.paper.strategy, entry.paper.side, entry.paper.price, entry.paper.quantity, entry.paper.fill.prob], ['cheap', 'up', 0.3, 3, 0.7]);
  assert.equal(bot.dryOrderPending(), false);
  assert.ok(logs.some(([, t]) => /order TERISI \(penjual masih ada saat dicek ulang\): UP 3 @ 0\.30/.test(t)));
  assert.equal(state.sent, 0); // tidak ada order sungguhan
});

test('simulasi: penjual hilang atau harga naik saat dicek ulang -> tidak terisi, tidak dihitung, tidak dikejar', async () => {
  for (const after of [undefined, '0.45']) {
    const { bot, entry, setAsk, logs, journal } = await setup();
    await bot.tick();
    setAsk(after);
    await bot.tick();
    assert.equal(entry.order, null);
    assert.equal(entry.paper, null);
    assert.equal(entry.hasPosition, false);
    assert.equal(bot.cheapAtRisk(), 0);
    assert.ok(logs.some(([, t]) => /penjual sudah hilang saat dicek ulang .*TIDAK terisi/.test(t)));
    setAsk('0.30'); // penjual murah muncul lagi: tetap sekali per round, sama seperti uang asli
    await bot.tick();
    await bot.tick();
    assert.equal(journal.filter((r) => r.kind === 'order').length, 1);
    assert.equal(entry.paper, null);
  }
});

test('simulasi: penjual lebih murah saat dicek ulang tidak dihitung sebagai bonus; order book gagal dibaca = tidak terisi', async () => {
  const better = await setup();
  await better.bot.tick();
  better.setAsk('0.20');
  await better.bot.tick();
  assert.equal(better.entry.paper.price, 0.3);

  const broken = await setup();
  await broken.bot.tick();
  broken.state.fail = true; // bacaan lama (penjual 0.30) tidak boleh dipakai untuk menilai
  await broken.bot.tick();
  assert.equal(broken.entry.paper, null);
  assert.equal(broken.entry.hasPosition, false);
});

test('simulasi: di luar jendela sniper (55 dtk) order tetap dicek ulang segera, tidak menunggu OPENER_POLL_MS', async () => {
  const { bot, entry } = await setup({ leftSec: 55 });
  await bot.tick();
  assert.equal(entry.order?.dry, true);
  await bot.tick();
  assert.equal(entry.hasPosition, true);
});

test('simulasi mode kilat: terisi paling banyak sejumlah yang dijual saat dicek ulang', async () => {
  let qty = 50;
  const top = () => ({ up: { bestAsk: 0.3, askQty: qty }, down: { bestAsk: null }, source: 'gateway' });
  const liveBook = { connected: true, markets: new Map(), top, depth: () => qty, isTracked: () => true, track() {}, untrack() {}, refresh() {}, status: () => null };
  const { bot, entry } = await setup({ liveBook });
  await bot.tick();
  assert.equal(entry.order.quantity, 3);
  qty = 2;
  await bot.tick();
  assert.equal(entry.paper.quantity, 2);
});

test('peringatan uang asli: hanya saat DRY_RUN=false; di simulasi tertulis SIMULASI', async () => {
  const start = async (dryRun) => {
    const s = await setup({ cfgExtra: { dryRun } });
    s.bot.api.me = async () => ({ username: 'tes' });
    s.bot.refreshRisk = async () => {};
    s.bot.stopping = true; // hanya bagian awal, tanpa loop
    await s.bot.start();
    return s.logs;
  };
  const sim = await start(true);
  assert.ok(!sim.some(([, t]) => /UANG ASLI/.test(t)));
  assert.ok(sim.some(([lv, t]) => lv === 'info' && /Berbalik murah aktif \(SIMULASI, tidak ada uang asli\): \$1 per pembelian/.test(t)));
  const live = await start(false);
  assert.ok(live.some(([lv, t]) => lv === 'warn' && /^BERBALIK MURAH UANG ASLI AKTIF: \$1 per pembelian/.test(t)));
});

/** Catatan 3 round (menang, kalah, tidak terisi) untuk satu mode. */
function records(live, prefix, endMs) {
  const iso = (ms) => new Date(ms).toISOString();
  const out = [];
  [['A', 1, true], ['B', 0, true], ['C', 1, false]].forEach(([id, outcomeUp, filled], i) => {
    const end = endMs + i * 300_000;
    const base = { live, marketId: prefix + id, asset: 'BTC' };
    out.push({ ...base, ts: iso(end - 30_000), kind: 'shadow', strategy: 'cheap', side: 'up', price: 0.3, quantity: 6, prob: 0.7, secondsLeft: 30, feeRate: 0.05, stillThere: filled });
    out.push({ ...base, ts: iso(end - 30_000), kind: 'order', strategy: 'cheap', side: 'up', price: 0.3, quantity: 3, prob: 0.7, secondsLeft: 30 });
    out.push({ ...base, ts: iso(end + 30_000), kind: 'settle', v: RECORD_VERSION, endMs: end, durationSec: 300, outcomeUp, source: 'unhedged', lastEval: { pUp: 0.7, secondsLeft: 4 }, paper: filled ? { side: 'up', price: 0.3, quantity: 3, fee: 0.03, strategy: 'cheap' } : null });
  });
  return out;
}

function folder({ sim = true, real = false, env = '' } = {}) {
  const dir = tmp();
  fs.mkdirSync(path.join(dir, 'logs'));
  fs.writeFileSync(path.join(dir, '.env'), env);
  const endMs = Date.now() - 3600_000;
  const recs = [...(sim ? records(false, 'S', endMs) : []), ...(real ? records(true, 'R', endMs) : [])];
  fs.writeFileSync(path.join(dir, 'logs', 'decisions.jsonl'), recs.map((r) => JSON.stringify(r)).join('\n') + '\n');
  return dir;
}

test('laporan: data simulasi & uang asli terpisah; default tetap uang asli', () => {
  assert.deepEqual([inMode({ live: false }, 'sim'), inMode({ live: true }, 'sim'), inMode({ live: false }), inMode({ live: true }), inMode({}, 'sim')], [true, false, false, true, false]);
  const since = Date.now() - 86_400_000;
  const dir = folder({ sim: true, real: false });
  const acc = discoverAccounts(dir);
  const ids = (list) => list.map((t) => t.marketId);
  for (const [mode, n] of [['sim', 2], ['live', 0]]) {
    assert.equal(collectResults(dir, since, { mode })[0].by.cheap?.n ?? 0, n, `hasil ${mode}`);
    assert.equal(collectHistory(acc, 0, { mode }).length, n, `riwayat ${mode}`);
    assert.equal(collectLosses(dir, since, { mode })[0].losses.length, n / 2, `kalah ${mode}`);
    assert.equal(collectRoundCauses(acc, since, { mode }).reduce((a, d) => a + d.n, 0), n ? 3 : 0, `kenapa sniper ${mode}`);
    assert.equal(collectCheapLive(acc, since, { mode }).filter((t) => t.filled).length, n, `order ${mode}`);
  }
  assert.equal(collectResults(dir, since)[0].by.cheap, undefined); // tanpa pilihan = uang asli
  assert.equal(collectOpener(acc, since, 'cheap', null, 'sim').length, 2);
  assert.equal(collectOpener(acc, since, 'cheap').length, 0);

  const both = discoverAccounts(folder({ sim: true, real: true }));
  const shadow = (mode) => ids(collectShadow(both, since, { strategies: ['cheap'], mode }));
  assert.deepEqual(shadow('sim'), ['SA', 'SB', 'SC']);
  assert.deepEqual(shadow('live'), ['RA', 'RB', 'RC']);
});

test('laporan: judul menyebut SIMULASI dengan jelas, termasuk order yang tidak terisi', () => {
  const since = Date.now() - 86_400_000;
  const dir = folder();
  const acc = discoverAccounts(dir);
  const res = formatResults(collectResults(dir, since, { mode: 'sim' }), 24, 'sim');
  assert.match(res, /^HASIL SIMULASI 24 jam/);
  assert.match(res, /berbalik murah 1\/2 menang \+\$1\.14/); // 3 - 0.93 - 0.93
  assert.match(res, /order dikirim di 3 round/);
  assert.match(formatHistory(summarizeHistory(collectHistory(acc, 0, { mode: 'sim' })), 'sim'), /^RIWAYAT HASIL SIMULASI/);
  const txt = formatShadow({
    opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), days: 7, minEdge: 0.06, sniperOn: false, mode: 'sim',
    cheap: summarizeCheap(collectShadow(acc, since, { strategies: ['cheap'], mode: 'sim' })), cheapLive: summarizeCheapLive(collectCheapLive(acc, since, { mode: 'sim' })),
  });
  assert.match(txt, /BERBALIK MURAH ORDER SIMULASI/);
  assert.match(txt, /Order dikirim 3 · TERISI 2 \(67%\) · tidak terisi 1/);
  assert.match(txt, /penjual sudah hilang\s+1 posisi/);
  assert.ok(!/UANG ASLI|uang asli\)/.test(txt));
});

test('reportMode: simulasi bila semua akun DRY_RUN=true; bisa dipilih dengan --live / --simulasi', () => {
  const sim = { dryRun: true };
  const live = { dryRun: false };
  assert.equal(reportMode([], [sim]).mode, 'sim');
  assert.equal(reportMode([], [sim, live]).mode, 'live');
  assert.equal(reportMode([], []).mode, 'live');
  assert.equal(reportMode(['--live'], [sim]).mode, 'live');
  assert.equal(reportMode(['--simulasi'], [live]).mode, 'sim');
  // Pilihan mode dibuang dari argumen: `cek-pengaman --live 72` tetap membaca 72 jam
  assert.deepEqual(reportMode(['--live', '72', '--z', '4'], [sim]).args, ['72', '--z', '4']);
  const dir = tmp();
  for (const [f, body] of [['.env', ''], ['.env.a', 'DRY_RUN=false\n'], ['.env.b', 'DRY_RUN=ya\n']]) fs.writeFileSync(path.join(dir, f), body);
  assert.deepEqual(discoverAccounts(dir).map((a) => a.dryRun), [true, false, true]);
});

test('perintah hasil / kalah / riwayat / bayangan / pembuka berjalan dengan data simulasi', () => {
  const dir = folder({ env: 'DRY_RUN=true\n' });
  const env = { PATH: process.env.PATH, HOME: process.env.HOME };
  const run = (...args) => execFileSync(process.execPath, [INDEX, ...args], { cwd: dir, env, encoding: 'utf8' });
  assert.match(run('hasil'), /DATA: SIMULASI[\s\S]*HASIL SIMULASI 24 jam[\s\S]*berbalik murah 1\/2/);
  assert.match(run('hasil', '--live'), /DATA: UANG ASLI[\s\S]*HASIL UANG ASLI 24 jam[\s\S]*belum ada posisi/);
  assert.match(run('kalah', '24'), /POSISI KALAH SIMULASI 24 jam[\s\S]*1 kalah berbalik murah/);
  assert.match(run('riwayat'), /RIWAYAT HASIL SIMULASI[\s\S]*berbalik murah\s+2 posisi/);
  assert.match(run('bayangan'), /Berbalik murah\s+3 posisi[\s\S]*Order dikirim 3 · TERISI 2/);
  assert.match(run('pembuka'), /HASIL PEMBUKA SIMULASI 168 jam/);
});

test('dashboard gabungan: berbalik murah ikut total', () => {
  const by = { sniper: { trades: 2, wins: 2, pnl: 1 }, cheap: { trades: 4, wins: 1, pnl: -2.5 }, model: { trades: 9, wins: 1, pnl: -9 } };
  assert.deepEqual(condenseAccount({ name: 'A', port: 1 }, { stats: { byStrategy: by } }, null).total, { pnl: -1.5, n: 6, w: 3 });
});

test('saldo simulasi = modal + PnL semua strategi termasuk Kunci Profit - uang terpasang; uang asli tidak pernah dicampur', async () => {
  const { bot, entry } = await setup();
  const lock = { total: { n: 2, wins: 1, pnl: 1.5 }, today: { n: 2, wins: 1, pnl: 1.5 }, openUsd: 1.77, recent: [], open: [] };
  bot.lock = { status: () => lock };
  bot.stratStats = { cheap: { trades: 2, wins: 0, pnl: -3.78, cost: 4 }, model: { trades: 1, wins: 1, pnl: 50, cost: 1 } };
  entry.paper = { side: 'up', price: 0.5, quantity: 4 };
  const s = bot.snapshot();
  const sim = s.account.sim;
  assert.equal(sim.start, 100);
  assert.ok(Math.abs(sim.pnl - (1.5 - 3.78)) < 1e-9); // strategi lama (model) tidak dihitung, sama seperti kartu PnL
  assert.ok(Math.abs(sim.open - (1.77 + 2)) < 1e-9);
  assert.ok(Math.abs(sim.available - (100 - 2.28 - 3.77)) < 1e-9);
  assert.equal(s.lock, lock);
  assert.equal(bot.bankroll, 100); // ukuran taruhan tidak ikut berubah
  assert.equal(s.exposureUsd, 2); // batas exposure bot tidak termasuk Kunci Profit

  bot.lock = null;
  assert.ok(Math.abs(bot.snapshot().account.sim.pnl + 3.78) < 1e-9);
  bot.live = true;
  assert.equal(bot.snapshot().account.sim, null);
});
