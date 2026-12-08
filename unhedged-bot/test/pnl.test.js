// pnl: PnL resmi semua akun per periode, dipisah bot vs di luar bot.
import test from 'node:test';
import assert from 'node:assert/strict';
import { summarizePnl, formatPnl } from '../src/pnl.js';

test('summarizePnl/formatPnl: hari ini (07:00 WIB), 24 jam, 7 hari, bulan ini', () => {
  const nowMs = Date.parse('2026-12-08T03:00:00Z'); // 10:00 WIB
  const H = 3600_000;
  const pos = (id, hoursAgo, cost, pnl) => [id, { marketId: id, at: nowMs - hoursAgo * H, cost, pnl }];
  const official = new Map([
    pos('A', 1, 2.4, 0.6), // hari ini, bot
    pos('B', 2, 1.99, -1.99), // hari ini, di luar bot
    pos('C', 20, 3, 0.5), // kemarin (24 jam)
    pos('D', 100, 5, 1), // 7 hari
    pos('E', 170, 5, -5), // bulan ini (1 Des), di luar 7 hari
  ]);
  const sum = summarizePnl(official, { nowMs, botMarkets: new Set(['A', 'C', 'D', 'E']) });
  assert.deepEqual([sum.today.n, sum.today.wins, Math.round(sum.today.pnl * 100), sum.today.outN], [2, 1, -139, 1]);
  assert.deepEqual([sum.h24.n, sum.d7.n, sum.month.n], [3, 4, 5]);
  const txt = formatPnl([{ name: 'Akun1', available: 354.41, total: 360.41, sum }, { name: 'Akun2', error: 'HTTP 403' }], nowMs);
  assert.match(txt, /08\/12 10:00 WIB/);
  assert.match(txt, /Akun1 · saldo \$354\.41 \(\+\$6\.00 di posisi terbuka\)/);
  assert.match(txt, /Hari ini :\s+-\$1\.39 {2}\(2 market, menang 1 = 50%, modal \$4\.39 · ROI -31\.7%\) · bot \+\$0\.60 · di luar bot -\$1\.99 \(1\)/);
  assert.match(txt, /Bulan ini:\s+-\$4\.89 {2}\(5 market/);
  assert.match(txt, /Akun2: tidak bisa dibaca \(HTTP 403\)/);
  assert.match(txt, /SEMUA AKUN · saldo \$354\.41/);
});
