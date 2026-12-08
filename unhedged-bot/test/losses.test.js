import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { collectLosses, formatLosses } from '../src/losses.js';
import { fillMs } from '../src/reconcile.js';
import { RECORD_VERSION } from '../src/analytics.js';

test('fillMs: waktu /trades dalam detik, milidetik, mikrodetik (Unhedged), nanodetik, atau teks', () => {
  const ms = Date.UTC(2026, 11, 8, 0, 4, 10);
  assert.equal(fillMs({ transact_ts: ms / 1000 }), ms);
  assert.equal(fillMs({ transact_ts: ms }), ms);
  assert.equal(fillMs({ transact_ts: ms * 1000 }), ms);
  assert.equal(fillMs({ transact_ts: String(ms * 1000) }), ms);
  assert.equal(fillMs({ transact_ts: ms * 1e6 }), ms);
  assert.equal(fillMs({ transact_ts: new Date(ms).toISOString() }), ms);
  assert.equal(fillMs({}), null);
});

test('kalah: daftar posisi bot yang kalah dengan detail order & jarak ke acuan; kejadian sama di beberapa akun', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-kalah-'));
  fs.writeFileSync(path.join(dir, '.env'), 'ACCOUNT_NAME=Akun1\n');
  fs.writeFileSync(path.join(dir, '.env.akun2'), 'ACCOUNT_NAME=Akun2\n');
  const now = Date.now();
  const endMs = now - 3600_000;
  const settle = (marketId, paper, extra = {}) =>
    JSON.stringify({ kind: 'settle', v: RECORD_VERSION, live: true, ts: new Date(endMs + 60_000).toISOString(), marketId, asset: 'BTC', endMs, durationSec: 300, outcomeUp: 0, source: 'unhedged', strike: { value: 68714.62 }, lastEval: { spot: 68716.1, secondsLeft: 2 }, paper, ...extra });
  const order = (marketId, d) => JSON.stringify({ kind: 'order', live: true, ts: new Date(endMs - 12_000).toISOString(), marketId, asset: 'BTC', ...d });
  const sniperPaper = { side: 'up', price: 0.95, quantity: 30, fee: 0.07, strategy: 'sniper', official: { cost: 28.57, payout: 0, pnl: -28.57, rows: 1 } };
  for (const [sub, extra] of [
    ['logs', [order('M1', { strategy: 'sniper', side: 'up', price: 0.95, quantity: 30, prob: 0.985, ev: 0.023, secondsLeft: 12 }), settle('M1', sniperPaper)]],
    ['logs-akun2', [order('M1', { strategy: 'sniper', side: 'up', price: 0.95, quantity: 30, prob: 0.985, ev: 0.023, secondsLeft: 12, fast: true }), settle('M1', sniperPaper)]],
  ]) {
    fs.mkdirSync(path.join(dir, sub));
    const more = [
      settle('M2', { side: 'up', price: 0.8, quantity: 2, fee: 0.02, strategy: 'opener' }),
      settle('M3', { side: 'up', price: 0.8, quantity: 2, fee: 0.02, strategy: 'manual' }),
      settle('M4', { side: 'down', price: 0.8, quantity: 2, fee: 0.02, strategy: 'opener' }), // menang: tidak ditampilkan
      settle('M5', { side: 'up', price: 0.9, quantity: 1, fee: 0.01, strategy: 'sniper-probe', probe: true }),
      settle('OLD', sniperPaper, { ts: new Date(now - 9 * 86400_000).toISOString() }),
    ];
    fs.writeFileSync(path.join(dir, sub, 'decisions.jsonl'), [...extra, ...more].join('\n') + '\n');
  }
  const rows = collectLosses(dir, now - 168 * 3600_000);
  assert.equal(rows.length, 2);
  assert.deepEqual(
    rows[0].losses.map((l) => [l.marketId, l.strategy]),
    [
      ['M1', 'sniper'],
      ['M2', 'opener'],
    ],
  );
  assert.deepEqual([rows[0].other.n, rows[0].byStrategy.sniper.n], [1, 1]);
  const text = formatLosses(rows, 168);
  assert.match(text, /Akun1: 1 kalah sniper -\$28\.57, 1 kalah pembuka -\$1\.62 · di luar strategi bot \(manual\/bot lama\): 1 kalah -\$1\.62/);
  assert.match(text, /WIB BTC 5m beli UP · sniper · 30 saham @ 0\.95 → -\$28\.57 \(resmi\) · hasil DOWN/);
  assert.match(text, /order: sniper 30 @ 0\.95 · sisa 12 dtk · yakin 98\.5% · untung 2\.3¢\/kontrak\n/);
  assert.match(text, /order: sniper 30 @ 0\.95 · sisa 12 dtk · yakin 98\.5% · untung 2\.3¢\/kontrak · kilat/);
  assert.match(text, /acuan 68714\.62 · harga terakhir dilihat bot 68716\.1 \(sisa 2 dtk\) · selisih \+0\.002%/);
  assert.match(text, /hitungan bot/); // pembuka tanpa angka resmi
  assert.match(text, /lebih dari satu akun[^\n]*\n\s+\S+ \S+ WIB BTC 5m UP · Akun1, Akun2/);
});
