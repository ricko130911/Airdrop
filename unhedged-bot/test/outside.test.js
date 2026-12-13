// Laporan bot lain (mis. bot buatan Grok yang memakai akun yang sama): angka resmi dikurangi bagian bot ini.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { botMarketInfo, splitOutside, summarizeOutside, formatOutside, parseQuestion, outsideDetail, compareDetail } from '../src/outside.js';

const now = Date.UTC(2026, 11, 8, 13, 0); // 20:00 WIB
const near = (a, b) => Math.abs(a - b) < 1e-9;

function fixture() {
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-luar-'));
  const settle = (marketId, endMs, paper, outcomeUp) => ({ kind: 'settle', v: 3, live: true, marketId, asset: 'CC', endMs, outcomeUp, checkpoints: [], paper });
  const order = (marketId, quantity) => ({ kind: 'order', live: true, ts: new Date(now - 3 * 3600_000).toISOString(), marketId, quantity, strategy: 'opener' });
  const rows = [
    order('BERSAMA', 2),
    // Bot 2 saham UP (fill sendiri $1.616) + bot lain; catatan memakai angka resmi gabungan + bagian bot (own)
    settle('BERSAMA', now - 2 * 3600_000, { side: 'up', quantity: 4.5, price: 0.8, fee: 0, strategy: 'opener', official: { cost: 3.62, payout: 4.5, pnl: 0.88, rows: 1 }, own: { side: 'up', quantity: 2, cost: 1.616 } }, 1),
    // Posisi bot lain di market yang dipantau bot ini (dicatat 'manual')
    settle('MANUAL', now - 3600_000, { side: 'down', quantity: 2.5, price: 0.8, fee: 0, strategy: 'manual', official: { cost: 2, payout: 0, pnl: -2, rows: 1 } }, 1),
    order('LAMA', 3),
    // Catatan lama: angka resmi gabungan tanpa 'own', Unhedged mencatat 5.84 saham padahal bot hanya order 3
    settle('LAMA', now - 30 * 3600_000, { side: 'down', quantity: 5.84, price: 0.65, fee: 0, strategy: 'sniper', official: { cost: 3.77, payout: 5.84, pnl: 2.07, rows: 1 } }, 0),
    order('BOT', 3),
    // Bot sendiri, catatan fill bot (resmi sama)
    settle('BOT', now - 4 * 3600_000, { side: 'up', quantity: 3, price: 0.95, fee: 0.0071, strategy: 'sniper', reconciled: true }, 1),
  ];
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const off = (marketId, at, cost, payout, shares, question) => [marketId, { marketId, at, cost, payout, pnl: Math.round((payout - cost) * 1e6) / 1e6, shares, mainCost: cost, rows: 1, question }];
  const official = new Map([
    off('GROK1', now - 1800_000, 1.98, 2.14, 2.14, 'BTC Up or Down - 5 Min'), // hanya bot lain, @0.925
    off('GROK2', now - 5 * 3600_000, 1.95, 0, 4.14, 'SOL Up or Down - 1 Hour'), // hanya bot lain, kalah, @0.47
    off('BERSAMA', now - 2 * 3600_000, 3.62, 4.5, 4.5, 'CC Up or Down - 5 Min'),
    off('MANUAL', now - 3600_000, 2, 0, 2.5, 'CC Up or Down - 5 Min'),
    off('LAMA', now - 30 * 3600_000, 3.77, 5.84, 5.84, 'CC Up or Down - 15 Min'),
    off('BOT', now - 4 * 3600_000, 2.8571, 3, 3, 'ETH Up or Down - 5 Min'),
  ]);
  return { logDir, official };
}

test('parseQuestion: aset & durasi dari judul market', () => {
  assert.deepEqual(parseQuestion('BTC Up or Down - 5 Min'), { asset: 'BTC', durationSec: 300 });
  assert.deepEqual(parseQuestion('SOL Up or Down - 1 Hour'), { asset: 'SOL', durationSec: 3600 });
  assert.deepEqual(parseQuestion('ETH Up or Down - 15 Min'), { asset: 'ETH', durationSec: 900 });
  assert.deepEqual(parseQuestion(''), { asset: '?', durationSec: null });
});

test('splitOutside: posisi bot lain = angka resmi dikurangi bagian bot ini', () => {
  const { logDir, official } = fixture();
  const info = botMarketInfo(logDir, now - 8 * 86_400_000);
  const s = splitOutside(official, info);
  const ids = s.outside.map((x) => x.marketId).sort();
  // GROK1, GROK2 (bot tidak pernah membeli), MANUAL (dicatat 'manual' = bukan strategi bot), BERSAMA (sisa setelah bagian bot)
  assert.deepEqual(ids, ['BERSAMA', 'GROK1', 'GROK2', 'MANUAL']);
  const shared = s.outside.find((x) => x.marketId === 'BERSAMA');
  assert.ok(near(shared.cost, 3.62 - 1.616));
  assert.ok(near(shared.pnl, 0.88 - (2 - 1.616)));
  assert.equal(shared.shared, true);
  assert.ok(near(s.outside.find((x) => x.marketId === 'GROK2').price, 1.95 / 4.14));
  // Bagian bot ini: BERSAMA (hanya fill bot), LAMA (gabungan, tak bisa dipisah), BOT
  assert.deepEqual(s.bot.map((x) => x.marketId).sort(), ['BERSAMA', 'BOT', 'LAMA']);
  assert.ok(near(s.bot.find((x) => x.marketId === 'BERSAMA').pnl, 2 - 1.616));
  assert.deepEqual(s.mixed.map((x) => x.marketId), ['LAMA']);
  // Bot sendiri dengan angka sama dengan resmi: tidak ada sisa untuk bot lain
  assert.equal(s.outside.some((x) => x.marketId === 'BOT'), false);
});

test('summarizeOutside & formatOutside: per periode, rincian, catatan market gabungan', () => {
  const { logDir, official } = fixture();
  const split = splitOutside(official, botMarketInfo(logDir, now - 8 * 86_400_000));
  const sum = summarizeOutside(split, now);
  assert.equal(sum.today.outside.n, 4);
  assert.equal(sum.today.outside.wins, 2); // GROK1 & BERSAMA untung
  assert.ok(near(sum.today.outside.pnl, 0.16 - 1.95 + (0.88 - 0.384) - 2));
  assert.equal(sum.h24.bot.n, 2); // BERSAMA & BOT (LAMA > 24 jam)
  assert.equal(sum.d7.bot.n, 3);
  assert.equal(sum.d7.mixed.n, 1);

  const d = outsideDetail([{ name: 'Akun1', split }], { sinceMs: now - 24 * 3600_000 });
  assert.equal(d.total.n, 4);
  assert.deepEqual(d.losses.map((l) => l.marketId), ['MANUAL', 'GROK2']);
  assert.equal(d.shared, 1);
  // Harga beli hanya untuk posisi yang seluruhnya milik bot lain
  assert.deepEqual(d.bands.map(([k, s]) => [k, s.n]), [['< 0.50', 1], ['0.70-0.85', 1], ['0.85-0.93', 1]]);

  const txt = formatOutside([{ name: 'Akun1', split, sum }, { name: 'Akun2', error: 'HTTP 401' }], { nowMs: now, hours: 24 });
  assert.match(txt, /HASIL BOT GROK/);
  assert.match(txt, /Akun1 Grok\s+-\$3\.29 \(4 · 50%\)/);
  assert.match(txt, /Akun2: tidak bisa dibaca \(HTTP 401\)/);
  assert.match(txt, /PERBANDINGAN 24 jam terakhir, semua akun/);
  assert.match(txt, /\n\s+Grok\s+Pembuka\s+Sniper\n/);
  assert.match(txt, /Total\s+-\$3\.29 \(4 · 50%\)\s+\+\$0\.38 \(1 · 100%\)\s+\+\$0\.14 \(1 · 100%\)/);
  assert.match(txt, /Per aset\n(?:.*\n)*?\s+CC\s+-\$1\.50 \(2 · 50%\)\s+\+\$0\.38 \(1 · 100%\)\s+-\n/);
  assert.match(txt, /Kalah terbesar Grok:\n\s+19:00 WIB CC 5 mnt: -\$2\.00/);
  assert.match(txt, /1 posisi Grok di market yang juga dibeli bot ini/);
  assert.doesNotMatch(txt, /Sniper bot ini sekarang MATI/);
  assert.match(txt, /Catatan: 1 market \(7 hari\) dibeli bersama/);
});

test('splitOutside: posisi bot yang strateginya tidak tercatat (restart) dihitung bot ini, bukan bot lain', () => {
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-luar-restart-'));
  const ts = new Date(now - 3 * 3600_000).toISOString();
  const rows = [
    // Sniper mengirim order 30 DOWN, bot restart, posisi tercatat 'manual'
    { kind: 'order', live: true, ts, marketId: 'RESTART', side: 'down', quantity: 30, strategy: 'sniper' },
    { kind: 'settle', v: 3, live: true, marketId: 'RESTART', asset: 'BTC', endMs: now - 2 * 3600_000, outcomeUp: 1, paper: { side: 'down', quantity: 30, price: 0.97, strategy: 'manual', official: { cost: 29.1, payout: 0, pnl: -29.1, rows: 1 } } },
    // Order bot UP tidak terisi; bot lain membeli DOWN di market yang sama -> tetap bot lain
    { kind: 'order', live: true, ts, marketId: 'BEDA', side: 'up', quantity: 3, strategy: 'opener' },
    // Order bot 2 saham, posisi resmi 4.5 saham (lebih banyak dari order bot) -> tetap bot lain
    { kind: 'order', live: true, ts, marketId: 'LEBIH', side: 'up', quantity: 2, strategy: 'opener' },
  ];
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const off = (marketId, cost, payout, shares, outcome) => [marketId, { marketId, at: now - 2 * 3600_000, cost, payout, pnl: payout - cost, shares, mainCost: cost, rows: 1, outcome, question: 'BTC Up or Down - 5 Min' }];
  const official = new Map([off('RESTART', 29.1, 0, 30, 'Down'), off('BEDA', 2, 2.5, 2.5, 'Down'), off('LEBIH', 3.6, 4.5, 4.5, 'Up')]);
  const s = splitOutside(official, botMarketInfo(logDir, now - 8 * 86_400_000));
  assert.deepEqual(s.bot.map((x) => [x.marketId, x.strategy, x.unrecorded]), [['RESTART', 'sniper', true]]);
  assert.deepEqual(s.outside.map((x) => x.marketId).sort(), ['BEDA', 'LEBIH']);
  const sum = summarizeOutside(s, now);
  assert.equal(sum.d7.unrecorded.n, 1);
  const txt = formatOutside([{ name: 'Akun1', split: s, sum }], { nowMs: now, hours: 24 });
  assert.match(txt, /Catatan: 1 market \(7 hari, -\$29\.10\) dibeli bot ini tetapi strateginya tidak tercatat/);
  assert.match(txt, /Akun1 Grok\s+\+\$1\.40 \(2 · 100%\)/);
  assert.match(txt, /  bot ini\s+-\$29\.10 \(1 · 0%\)/);
});

test('compareDetail & formatOutside: Grok vs tiap strategi bot ini (total, per hari, harga beli)', () => {
  const { logDir, official } = fixture();
  const split = splitOutside(official, botMarketInfo(logDir, now - 8 * 86_400_000));
  // Harga beli bot: fill sendiri (own) = biaya / saham; selain itu harga di catatan bot
  assert.ok(near(split.bot.find((x) => x.marketId === 'BERSAMA').price, 1.616 / 2));
  assert.ok(near(split.bot.find((x) => x.marketId === 'BOT').price, 0.95));
  const c = compareDetail([{ name: 'Akun1', split }, { name: 'Akun2', error: 'HTTP 401' }], { sinceMs: now - 48 * 3600_000, nowMs: now });
  assert.deepEqual(c.keys, ['outside', 'opener', 'sniper']);
  const t = Object.fromEntries(c.totals.map((x) => [x.key, x]));
  assert.equal(t.outside.n, 4);
  assert.ok(near(t.outside.avgWin, (0.16 + 0.496) / 2));
  assert.ok(near(t.outside.avgLoss, (-1.95 - 2) / 2));
  assert.equal(t.sniper.n, 2); // BOT + LAMA (30 jam lalu)
  assert.equal(t.opener.avgLoss, null);
  // Hari mulai 07:00 WIB (00:00 UTC): LAMA 07/12, sisanya 08/12
  assert.deepEqual(c.days.map(([k, m]) => [new Date(k).toISOString().slice(0, 10), m.get('outside').n, m.get('sniper').n]), [['2026-12-07', 0, 1], ['2026-12-08', 4, 1]]);
  // Bagian Grok di market bersama (harga beli tidak diketahui) tidak masuk kelompok harga
  assert.deepEqual(
    c.bands.map(([k, m]) => [k, m.get('outside').n, m.get('opener').n, m.get('sniper').n]),
    [['< 0.50', 1, 0, 0], ['0.50-0.70', 0, 0, 1], ['0.70-0.85', 1, 1, 0], ['0.85-0.93', 1, 0, 0], ['>= 0.93', 0, 0, 1]],
  );
  assert.deepEqual(c.assets.map(([k]) => k), ['BTC', 'ETH', 'SOL', 'CC']);

  const txt = formatOutside([{ name: 'Akun1', split, sum: summarizeOutside(split, now) }], { nowMs: now, hours: 48, sniperOff: true });
  assert.match(txt, /Per hari \(mulai 07:00 WIB[^\n]*\)\n\s+07\/12\s+-\s+-\s+\+\$2\.07 \(1 · 100%\)\n\s+08\/12\s+-\$3\.29 \(4 · 50%\)/);
  assert.match(txt, /ROI\s+-41\.5%\s+\+23\.8%\s+\+33\.4%/);
  assert.match(txt, /Rata kalah\s+-\$1\.9\d\s+-\s+-/);
  assert.match(txt, /Kalah terbesar Grok:\n\s+08\/12 19:00 WIB CC 5 mnt: -\$2\.00/);
  assert.match(txt, /Sniper bot ini sekarang MATI \(mode pantau\)/);

  // Belum ada posisi sama sekali
  assert.match(formatOutside([], { nowMs: now, hours: 24 }), /PERBANDINGAN 24 jam terakhir: belum ada posisi yang selesai\./);
});
