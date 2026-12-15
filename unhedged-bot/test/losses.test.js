import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { collectLosses, formatLosses, shotPath, formatPath } from '../src/losses.js';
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

test('kalah --harga: jejak harga per detik membedakan data tertinggal, berbalik setelah tembak, dan sudah bergerak', () => {
  const S = 3300;
  const at = (pct) => S * (1 + pct / 100);
  // 1) Stabil +0.05% sampai tembak (sisa 17 dtk), lalu jatuh tajam ke -0.4%: berbalik SETELAH tembakan
  const rev = Array.from({ length: 60 }, (_, i) => at(i < 43 ? 0.05 : -0.4));
  const p1 = shotPath({ closes: rev, strike: S, side: 'up', shotLeft: 17, order: { knownAvg: at(0.05), knownCount: 43 } });
  assert.equal(p1.k, 43);
  assert.equal(p1.shotLeft, 17);
  assert.equal(p1.verdict, 'reversal');
  assert.ok(Math.abs(p1.twapAtShotPct - 0.05) < 1e-9);
  assert.ok(Math.abs(p1.thresholdPct - (-0.05 * 43) / 17) < 1e-9); // batas rata-rata sisa detik
  assert.ok(p1.finalPct < 0);
  const txt = formatPath(p1).join('\n');
  assert.match(txt, />-17s \+0\.050% · -16s -0\.400%/);
  assert.match(txt, /saat tembak \(sisa 17 dtk\): TWAP berjalan \+0\.050% \(43 dtk\) · bot melihat TWAP \+0\.050% \(43 dtk\)/);
  assert.match(txt, /agar UP kalah, rata-rata 17 dtk terakhir harus di bawah -0\.126%; yang terjadi -0\.400%/);
  assert.match(txt, /SETELAH tembakan/);
  // 2) Sudah turun dalam 5 dtk sebelum tembak dan terus turun
  const mov = Array.from({ length: 60 }, (_, i) => at(i < 37 ? 0.1 : 0.1 - (i - 36) * 0.03));
  assert.equal(shotPath({ closes: mov, strike: S, side: 'up', shotLeft: 17 }).verdict, 'moving');
  // 3) TWAP berjalan sebenarnya sudah di bawah acuan saat bot membeli UP
  const stale = Array.from({ length: 60 }, () => at(-0.02));
  assert.equal(shotPath({ closes: stale, strike: S, side: 'up', shotLeft: 10 }).verdict, 'stale');
  // 3b) Berbalik murah: membeli UP saat rata-rata berjalan masih di bawah acuan = taruhan menyeberang, bukan data tertinggal
  const cheapAgainst = shotPath({ closes: stale, strike: S, side: 'up', shotLeft: 40, order: { strategy: 'cheap', knownAvg: at(-0.02), knownCount: 20 } });
  assert.equal(cheapAgainst.verdict, 'against');
  assert.match(formatPath(cheapAgainst).join('\n'), /kesimpulan: Saat membeli, rata-rata berjalan masih di sisi LAWAN/);
  assert.equal(shotPath({ closes: stale, strike: S, side: 'up', shotLeft: 40, order: { strategy: 'cheap' } }).verdict, 'against');
  // ...tetapi bila bot MELIHAT rata-rata di sisi UP padahal sebenarnya di bawah: data tertinggal
  assert.equal(shotPath({ closes: stale, strike: S, side: 'up', shotLeft: 40, order: { strategy: 'cheap', knownAvg: at(0.01), knownCount: 20 } }).verdict, 'stale');
  // 4) Menurut Binance seharusnya menang (DOWN dibeli, harga tetap di bawah acuan)
  const src = Array.from({ length: 60 }, () => at(-0.05));
  assert.equal(shotPath({ closes: src, strike: S, side: 'down', shotLeft: 10 }).verdict, 'source');
  assert.equal(shotPath({ closes: [null, ...src.slice(1)], strike: S, side: 'down', shotLeft: 10 }), null);
  assert.deepEqual(formatPath({ error: 'x' }), ['jejak harga: x']);
  // Di laporan: baris TWAP 60 dtk (bot vs resmi), umur data order, lalu jejak harga
  const l = {
    marketId: 'E1', endMs: Date.UTC(2026, 11, 10, 5, 10), asset: 'ETH', durationSec: 300, side: 'up', quantity: 31, price: 0.88, pnl: -27.26,
    official: true, strategy: 'sniper', outcomeUp: 0, source: 'unhedged', strike: S, lastSpot: at(-0.3), lastLeft: 3,
    twap60: { ours: at(-0.05), count: 60, expected: 60, official: at(-0.05) },
    orders: [{ strategy: 'sniper', quantity: 31, price: 0.96, secondsLeft: 17, prob: 0.998, ev: 0.03, fast: true, evalAgeMs: 1800 }],
    path: p1,
  };
  const rep = formatLosses([{ name: 'Akun1', losses: [l], byStrategy: { sniper: { n: 1, pnl: -27.26 } }, other: { n: 0, pnl: 0 } }], 3);
  assert.match(rep, /order: sniper 31 @ 0\.96 · sisa 17 dtk · yakin 99\.8% · untung 3\.0¢\/kontrak · kilat · umur data 1\.8 dtk/);
  assert.match(rep, /TWAP 60 dtk akhir: hitungan bot 3298\.35 \(-0\.050%, 60\/60 dtk\) · resmi 3298\.35 \(-0\.050%\)/);
  assert.match(rep, /kesimpulan: Harga stabil saat menembak/);
});
