import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { classify, collect, format } from '../tools/dampak-sniper.mjs';

test('dampak-sniper: klasifikasi tembakan lama menurut harga minimal & untung minimal', () => {
  assert.equal(classify({ price: 0.89, quantity: 33 }), 'skipPrice');
  assert.equal(classify({ price: 0.96, quantity: 5, depthCapped: { wanted: 14, available: 5 } }), 'skipDepth');
  assert.equal(classify({ price: 0.96, quantity: 3 }), 'raised');
  assert.equal(classify({ price: 0.96, quantity: 30 }), 'same');
  assert.equal(classify({ price: 0.96, quantity: 20, depthCapped: { wanted: 30, available: 20 } }), 'same');
});

test('dampak-sniper: ringkasan per akun, pembuka tidak terpengaruh', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-dampak-'));
  fs.writeFileSync(path.join(dir, '.env'), 'ACCOUNT_NAME=Akun1\n');
  fs.mkdirSync(path.join(dir, 'logs'));
  const ts = new Date().toISOString();
  const o = (marketId, d) => JSON.stringify({ ts, kind: 'order', live: true, marketId, ...d });
  fs.writeFileSync(
    path.join(dir, 'logs', 'decisions.jsonl'),
    [
      o('A', { strategy: 'sniper', price: 0.89, quantity: 33 }),
      o('B', { strategy: 'sniper', price: 0.96, quantity: 3 }),
      o('C', { strategy: 'sniper', price: 0.96, quantity: 30 }),
      o('D', { strategy: 'sniper', price: 0.96, quantity: 5, depthCapped: { wanted: 14, available: 5 } }),
      o('E', { strategy: 'opener', price: 0.8, quantity: 2 }),
      o('F', { strategy: 'sniper-probe', price: 0.9, quantity: 1, probe: true }),
    ].join('\n') + '\n',
  );
  const rows = collect(dir, { target: 0.5, minPrice: 0.93 });
  assert.deepEqual([rows[0].n, rows[0].same, rows[0].raised, rows[0].skipPrice, rows[0].skipDepth, rows[0].opener], [4, 1, 1, 1, 1, 1]);
  const text = format(rows, { label: 'X', target: 0.5, minPrice: 0.93 });
  assert.match(text, /Akun1\s+4 tembakan → tetap 1 · modal dinaikkan 1 · dilewati 2 \(harga < 0\.93: 1, penjual sedikit: 1\) · pembuka\/akhir 1 round/);
  assert.match(text, /SEMUA\s+4 tembakan → tetap jalan 2 \(50%\)/);
});
