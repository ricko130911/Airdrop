// UJI COBA SEMUA STRATEGI (src/trial.js): strategi berdampingan, selalu simulasi, dengan putusan yang jujur.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { BlendLock, RepeatLock, STRATEGIES, TRIAL_VERSION, Trial, collectTrial, compareFair, formatTrial, judge, marketMid, summarizeTrial } from '../src/trial.js';
import { loadConfig } from '../src/config.js';

const KEYS = ['DRY_RUN', 'SIM_NO_DAILY_LIMIT', 'TRIAL_ENABLED', 'TRIAL_HOURS', 'LOCK_MAX_DAILY_LOSS_USD', 'LOCK_ENABLED', 'CHEAP_ENABLED', 'SNIPE_MAX_LOSSES_PER_DAY', 'LOCK_TARGET_USD', 'LOCK_MAX_QTY'];
function load(o = {}) {
  const saved = Object.fromEntries(KEYS.map((k) => [k, process.env[k]]));
  try {
    for (const k of KEYS) delete process.env[k];
    Object.assign(process.env, o);
    return loadConfig();
  } finally {
    for (const k of KEYS) saved[k] === undefined ? delete process.env[k] : (process.env[k] = saved[k]);
  }
}
const CFG = load({ DRY_RUN: 'true' });
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'unh-uji-'));
const T0 = 1_800_000_000_000;
const ROUND = 300_000;
const make = (id, cfg = CFG) => STRATEGIES.find((s) => s.id === id).make(cfg, 0.05);
const q = (left, p, up, dn, o = {}) => ({ t: -left * 1000, left, p, raw: p, cal: p, z: p >= 0.5 ? 9 : -9, up, dn, ...o });
const logger = (dir) => {
  const logs = [];
  return { logs, info: (m) => logs.push(m), warn: (m) => logs.push(m), debug() {}, journal: (r) => fs.appendFileSync(path.join(dir, 'decisions.jsonl'), JSON.stringify(r) + '\n') };
};
/** Catatan satu market; r = { idStrategi: pnl } */
const rec = (i, r = {}, o = {}) => ({ kind: 'trial', v: TRIAL_VERSION, marketId: `${o.asset ?? 'BTC'}${i}`, asset: 'BTC', endMs: T0 + (i + 1) * ROUND, outcomeUp: 1, marks: {}, r: Object.fromEntries(Object.entries(r).map(([k, pnl]) => [k, { pnl, cost: 2, qty: 4, locked: pnl > 0, legs: [] }])), ...o });

test('putusan: lulus hanya bila untung di luar kebetulan, tahan harga +1 sen, dan stabil', () => {
  const list = (n, pnl, qty = 4) => Array.from({ length: n }, (_, i) => ({ endMs: i, pnl: pnl(i), cost: 2, qty, locked: false }));
  assert.equal(judge([]).code, 'kurang');
  assert.equal(judge(list(49, () => 1)).code, 'kurang'); // bagus, tetapi terlalu sedikit
  assert.equal(judge(list(100, (i) => (i % 5 ? 0.6 : -0.9))).code, 'lulus');
  assert.equal(judge(list(100, (i) => (i % 5 ? -0.6 : 0.9))).code, 'gagal');
  assert.equal(judge(list(100, (i) => (i % 2 ? 2 : -1.9))).code, 'belum'); // untung, tetapi masih bisa kebetulan
  assert.equal(judge(list(100, () => 0.03)).code, 'belum'); // habis bila harga beli 1 sen lebih mahal (4 kontrak)
  const early = judge(list(100, (i) => (i < 50 ? 1 : -0.01))); // semua untung di paruh pertama
  assert.deepEqual([early.code, early.steady], ['belum', false]);
  const s = judge(list(3, (i) => [1, -2, 0.5][i]));
  assert.ok(Math.abs(s.pnl + 0.5) < 1e-9 && Math.abs(s.drawdown - 2) < 1e-9 && s.wins === 2);
});

test('putusan: posisi BTC/ETH/SOL di round yang sama tidak dihitung sebagai tiga bukti terpisah', () => {
  const pnl = (i) => (i % 3 ? 0.9 : -0.9);
  const one = Array.from({ length: 60 }, (_, i) => ({ endMs: i, pnl: pnl(i), cost: 2, qty: 4 }));
  const three = one.flatMap((r) => [r, r, r]);
  const [a, b] = [judge(one), judge(three)];
  assert.ok(Math.abs(a.mean - b.mean) < 1e-9 && Math.abs(a.low - b.low) < 1e-9);
  assert.equal(b.peakUsd, 6); // modal terbesar yang terpasang bersamaan
});

test('masa uji: selesai setelah 24 jam, diperpanjang bila datanya bolong', () => {
  const list = (n) => Array.from({ length: n }, (_, i) => rec(i, { kunci: 0.5 }));
  const empty = summarizeTrial([], { now: T0 });
  assert.deepEqual([empty.startMs, empty.done, empty.strategies.length], [null, false, STRATEGIES.length]);
  const half = summarizeTrial(list(144), { now: T0 + 12 * 3600_000 });
  assert.deepEqual([half.done, half.elapsedHours, half.rounds, half.coverage], [false, 12, 144, 1]);
  assert.equal(half.endMs, T0 + 24 * 3600_000);
  assert.equal(summarizeTrial(list(288), { now: T0 + 24 * 3600_000 }).done, true);
  const holes = summarizeTrial(list(144), { now: T0 + 25 * 3600_000 });
  assert.equal(holes.done, false);
  assert.ok(holes.coverage < 0.5);
  assert.match(formatTrial(holes), /BELUM SELESAI[\s\S]*diperpanjang/);
});

test('strategi: semua berjalan di satu round dan pembeliannya sesuai aturannya', () => {
  const play = (id, rows, cfg) => {
    const r = make(id, cfg);
    for (const x of rows) r.step(x);
    return r;
  };
  const flat = (from, to, p, up, dn, o) => Array.from({ length: from - to + 1 }, (_, i) => q(from - i, p, up, dn, o));
  // Nilai murni: harga wajar 0.70, dijual 0.55
  const nilai = play('nilai', flat(240, 200, 0.7, 0.55, 0.5));
  assert.deepEqual([nilai.legs.length, nilai.legs[0].side, nilai.legs[0].qty], [1, 'up', 3]);
  assert.equal(play('nilai', flat(240, 200, 0.55, 0.52, 0.5)).spent, 0);
  // Pembuka hanya sebelum jendela sniper, pembeli akhir & sniper hanya di dalamnya
  assert.equal(play('pembuka', flat(200, 190, 0.95, 0.8, 0.25)).legs.length, 1);
  assert.equal(play('pembuka', flat(CFG.snipeMaxSec, 10, 0.95, 0.8, 0.25)).spent, 0);
  assert.equal(play('akhir', flat(200, 190, 0.95, 0.8, 0.25)).spent, 0);
  assert.equal(play('akhir', flat(CFG.lateMaxSec, 10, 0.95, 0.8, 0.25)).legs.length, 1);
  // Memakai peluang yang paling hati-hati antara mentah & terkalibrasi, seperti bot
  assert.equal(play('akhir', flat(CFG.lateMaxSec, 10, 0.95, 0.8, 0.25, { raw: 0.6 })).spent, 0);
  assert.equal(play('murah', flat(50, 10, 0.75, 0.4, 0.65)).legs[0].side, 'up');
  assert.equal(play('murah', flat(50, 10, 0.75, 0.55, 0.5)).spent, 0);
  const sure = flat(CFG.snipeMaxSec, 10, 0.999, 0.95, 0.07);
  assert.equal(play('sniper', sure).legs.length, 1);
  assert.equal(play('sniper', sure.map((x) => ({ ...x, z: 4 * 0.95 ** (CFG.snipeMaxSec - x.left) }))).spent, 0); // jarak aman terus menyusut: ditahan
  assert.deepEqual(play('unggulan', flat(85, 60, 0.5, 0.8, 0.22)).legs.map((l) => [l.side, l.price]), [['up', 0.8]]); // ikut pasar, bukan bot
  // Tiap strategi: satu round tidak pernah membeli lebih dari $2 di kaki pertama
  for (const s of STRATEGIES) for (const l of make(s.id).legs) assert.ok(l.cost <= 2);
});

test('strategi satu pembelian: penjual hilang 3 kali = berhenti mencoba; jumlah dibatasi penjual', () => {
  const r = make('nilai');
  for (let left = 240; left > 200; left--) r.step(q(left, 0.7, r.pending ? null : 0.55, 0.5));
  assert.deepEqual([r.spent, r.missed], [0, 3]);
  const few = make('nilai');
  for (let left = 240; left > 230; left--) few.step(q(left, 0.7, 0.55, 0.5, { depth: () => 1 }));
  assert.equal(few.qty.up, 1);
});

test('kunci berulang: mulai lagi setelah terkunci, paling banyak 3 kali; PnL semua putaran dijumlah', () => {
  const r = new RepeatLock(CFG, 0.05);
  let t = 0;
  for (let left = 240; left > 100; left--) r.step({ t: (t += 1000), left, p: 0.5, up: 0.45, dn: 0.46 }); // UP + DOWN di bawah $1
  assert.equal(r.list.length, 3);
  assert.ok(r.list.every((x) => x.locked) && r.locked);
  assert.ok(r.pnl(1) > 0 && Math.abs(r.pnl(1) - r.pnl(0)) < 1e-9);
  assert.equal(r.legs.length, 6);
  assert.ok(Math.abs(r.spent - r.list.reduce((a, x) => a + x.spent, 0)) < 1e-9);
});

test('kunci gabungan: harga wajar di tengah-tengah bot & pasar', () => {
  assert.equal(marketMid({ up: 0.6, dn: 0.42 }).toFixed(2), '0.59');
  assert.equal(marketMid({ up: null, dn: 0.42 }), null);
  const r = new BlendLock(CFG, 0.05);
  r.step(q(270, 0.8, 0.5, 0.5));
  assert.ok(r.samples[0].p > 0.6 && r.samples[0].p < 0.7);
  r.step(q(269, 0.8, null, 0.5)); // satu sisi tidak dijual: tidak ada harga pasar, tidak menilai
  assert.equal(r.samples.length, 1);
});

test('siapa lebih tepat: dibandingkan per round, dan diam bila datanya kurang', () => {
  const marks = (p, mid) => ({ 120: [p, mid], 60: [p, mid] });
  const list = (n, p, mid) => Array.from({ length: n }, (_, i) => rec(i, {}, { outcomeUp: i % 10 ? 1 : 0, marks: marks(p, mid + (i % 3) * 0.001) }));
  assert.equal(compareFair([]), null);
  assert.equal(compareFair(list(20, 0.6, 0.9)).better, null);
  const f = compareFair(list(300, 0.6, 0.9));
  assert.deepEqual([f.better, f.rounds, f.byLeft.map((x) => x.left)], ['pasar', 300, [120, 60]]);
  assert.ok(f.market < f.bot);
  assert.equal(compareFair(list(300, 0.9, 0.55)).better, 'bot');
  assert.equal(compareFair([rec(1, {}, { marks: { 60: [0.5, null] } })]), null);
});

test('mesin uji: dicatat ke log, pulih setelah restart, dan putusan diumumkan sekali saja', () => {
  const dir = tmp();
  const clock = { now: T0 };
  const sent = [];
  const start = () => {
    const log = logger(dir);
    const t = new Trial({ cfg: { ...CFG, logDir: dir }, log, notify: (h) => sent.push(h), now: () => clock.now });
    t.load();
    return { t, log };
  };
  let { t, log } = start();
  assert.match(log.logs[0], /Uji coba 11 strategi aktif \(SELALU SIMULASI/);
  assert.equal(t.open(150, 0.05), null); // round sudah berjalan saat bot menyala
  const round = (i, steps = 200) => {
    const st = t.open(270, 0.05);
    const entry = { market: { id: `M${i}` }, asset: 'BTC', window: { endMs: T0 + (i + 1) * ROUND } };
    for (let left = 240; left > 240 - steps; left--) t.step(st, q(left, 0.7, 0.55, 0.5));
    clock.now = entry.window.endMs;
    t.settle(st, entry, 1);
  };
  round(0);
  round(1, 50); // data terputus: tidak dihitung
  assert.equal(t.records.length, 1);
  assert.deepEqual(t.records[0].marks[60], [0.7, 0.525]);
  assert.ok(t.records[0].r.nilai.pnl > 0 && !('sniper' in t.records[0].r));
  for (let i = 2; i < 150; i++) round(i);
  ({ t, log } = start());
  assert.equal(t.records.length, 149);
  assert.match(log.logs[0], /sudah berjalan 12\.5 jam/);
  assert.equal(sent.length, 0);
  for (let i = 150; i < 292; i++) round(i);
  assert.equal(sent.length, 1);
  assert.match(sent[0], /Uji coba 24 jam selesai<\/b> \(simulasi\)[\s\S]*LULUS: .*Nilai Murni/);
  ({ t } = start());
  round(292);
  assert.equal(sent.length, 1);

  const txt = formatTrial(summarizeTrial(collectTrial([{ logDir: dir }, { logDir: dir }]), { now: clock.now })); // dua akun, market sama
  assert.match(txt, /🟢 LULUS — Nilai Murni\n  PnL \+\$\d+\.\d\d · 292 round/);
  assert.match(txt, /jalurnya belum dibuat/);
  assert.match(txt, /⚪ DATA KURANG — Sniper\n  belum pernah membeli/);
  assert.match(txt, /Mulai uang asli sekecil mungkin/);
  assert.ok(txt.split('\n').every((l) => l.length <= 62), txt.split('\n').find((l) => l.length > 62)); // muat di layar HP
});

test('uji coba tidak punya jalur pengiriman order', () => {
  assert.doesNotMatch(fs.readFileSync(new URL('../src/trial.js', import.meta.url), 'utf8'), /placeOrder|replaceOrder|cancelOrders|placeBet|\bapi\b/);
});

test('rem harian: mati di simulasi, TETAP AKTIF di uang asli dengan .env yang sama', () => {
  const env = { LOCK_MAX_DAILY_LOSS_USD: '10', LOCK_ENABLED: 'true', CHEAP_ENABLED: 'true', SNIPE_MAX_LOSSES_PER_DAY: '2' };
  const limits = (c) => [c.noDailyLimit, c.lockMaxDailyLossUsd, c.cheapMaxDailyLossUsd, c.openerMaxDailyLossUsd, c.lateMaxDailyLossUsd, c.snipeMaxLossesPerDay];
  assert.deepEqual(limits(load({ ...env, DRY_RUN: 'true' })), [true, 0, 0, 0, 0, 0]);
  assert.deepEqual(limits(load({ ...env, DRY_RUN: 'false' })), [false, 10, 5, 6, 6, 2]);
  assert.deepEqual(limits(load({ ...env, DRY_RUN: 'false', SIM_NO_DAILY_LIMIT: 'true' })), [false, 10, 5, 6, 6, 2]);
  assert.deepEqual(limits(load({ ...env, DRY_RUN: 'true', SIM_NO_DAILY_LIMIT: 'false' })), [false, 10, 5, 6, 6, 2]);
  assert.equal(load({ DRY_RUN: 'false' }).maxDailyLossUsd, 25);
  assert.equal(load({ DRY_RUN: 'true' }).maxDailyLossUsd, 25);
  assert.deepEqual([load({ DRY_RUN: 'true' }).trialEnabled, load({ DRY_RUN: 'false' }).trialEnabled, CFG.trialHours], [true, false, 24]);
  assert.throws(() => load({ TRIAL_HOURS: '0' }), /TRIAL_HOURS/);
  assert.throws(() => load({ LOCK_MAX_QTY: '2.5' }), /LOCK_MAX_QTY/);
});
