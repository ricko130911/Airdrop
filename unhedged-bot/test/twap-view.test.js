// Harga TWAP 60 detik di dashboard: rata-rata resmi yang sedang berjalan di 60 detik terakhir, perkiraan sebelum itu.
import test from 'node:test';
import assert from 'node:assert/strict';
import { twapView } from '../src/bot.js';
import { condenseAccount, combine } from '../src/dashboard/combined.js';

const now = 1_800_000_000_000;

test('twapView: jendela akhir = rata-rata resmi berjalan; sebelumnya = perkiraan 60 detik terakhir', () => {
  const rolling = { avg: 100.5, count: 60, at: now - 1000 };
  // Sisa 30 detik, evaluasi bot di jendela akhir: 30 detik sudah diketahui
  const lastEval = { knownAvg: 101.25, knownCount: 30, at: now - 500 };
  assert.deepEqual(twapView({ endMs: now + 30_000, avgSec: 60, lastEval, rolling, now }), { avg: 101.25, seconds: 30, window: 60, final: true, at: now - 500 });
  // Sisa 2 menit: belum masuk jendela akhir -> perkiraan
  assert.deepEqual(twapView({ endMs: now + 120_000, avgSec: 60, lastEval: { knownAvg: null, knownCount: 0, at: now }, rolling, now }), { avg: 100.5, seconds: 60, window: 60, final: false, at: now - 1000 });
  // Di jendela akhir tapi evaluasi terakhir dari sebelum jendela: belum ada angka resmi -> perkiraan
  assert.equal(twapView({ endMs: now + 30_000, avgSec: 60, lastEval: { knownAvg: 99, knownCount: 5, at: now - 40_000 }, rolling, now }).final, false);
  // Sudah tutup: tetap angka resmi terakhir (60/60)
  assert.equal(twapView({ endMs: now - 5000, avgSec: 60, lastEval: { knownAvg: 101.1, knownCount: 60, at: now - 5200 }, rolling, now }).seconds, 60);
  // Tidak ada data sama sekali
  assert.equal(twapView({ endMs: now + 120_000, now }), null);
});

test('dashboard gabungan: TWAP per market, utamakan angka resmi berjalan dari akun mana pun', () => {
  const mk = (name, twap) => ({
    now,
    mode: 'LIVE',
    stats: { byStrategy: {}, today: { botPnl: 0 } },
    markets: [{ id: 'M1', asset: 'BTC', durationSec: 300, startMs: now - 270_000, endMs: now + 30_000, secondsLeft: 30, pUp: 0.9, strike: 100, spot: 101, decision: 'menunggu', order: null, hasPosition: false, twap }],
  });
  const a1 = condenseAccount({ name: 'Akun1', port: 3005 }, mk('Akun1', { avg: 100.4, seconds: 60, window: 60, final: false }), null, now);
  const a2 = condenseAccount({ name: 'Akun2', port: 3006 }, mk('Akun2', { avg: 101.2, seconds: 31, window: 60, final: true }), null, now);
  assert.deepEqual(a1.markets[0].twap, { avg: 100.4, seconds: 60, window: 60, final: false, done: false, live: false });
  const d = combine([a1, a2], now);
  assert.deepEqual(d.rounds[0].twap, { avg: 101.2, seconds: 31, window: 60, final: true, done: false, live: false });
  // Sama-sama 31 detik: yang real-time (stream) diutamakan
  const a3 = condenseAccount({ name: 'Akun3', port: 3007 }, mk('Akun3', { avg: 101.3, seconds: 31, window: 60, final: true, live: true }), null, now);
  assert.equal(combine([a2, a3], now).rounds[0].twap.avg, 101.3);
  // Bot versi lama tanpa twap: null, tidak error
  const old = condenseAccount({ name: 'Akun3', port: 3007 }, mk('Akun3', undefined), null, now);
  assert.equal(old.markets[0].twap, null);
});

test('bot: rata-rata 60 detik terakhir tiap aset disegarkan untuk dashboard (data kurang -> tidak dipakai)', async () => {
  const { Bot } = await import('../src/bot.js');
  const { loadConfig } = await import('../src/config.js');
  const fs = await import('node:fs');
  const os = await import('node:os');
  const path = await import('node:path');
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-twap-'));
  const calls = [];
  const prices = {
    setAssetSource() {},
    series: async () => null,
    twap: async () => null,
    secondCloses: async (asset, from, to) => {
      calls.push([asset, to - from]);
      return asset === 'BTC' ? { sum: 60 * 91000, count: 60 } : { sum: 10, count: 10 };
    },
  };
  const silent = { info() {}, warn() {}, error() {}, debug() {}, journal() {} };
  const bot = new Bot({ cfg: { ...loadConfig(), assets: ['BTC', 'ETH'], logDir }, api: {}, prices, log: silent });
  await bot.refreshRollingTwap();
  assert.deepEqual(calls.map((c) => c[1]), [60_000, 60_000]);
  assert.equal(bot.twapRolling.get('BTC').avg, 91000);
  assert.equal(bot.twapRolling.has('ETH'), false); // hanya 10 dari 60 detik
  assert.deepEqual(bot.snapshot().markets, []);
});
