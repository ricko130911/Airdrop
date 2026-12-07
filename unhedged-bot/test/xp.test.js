// XP musim: 10 XP per $1 fee, hadiah level = 50% fee, perkiraan akhir bulan.
import test from 'node:test';
import assert from 'node:assert/strict';
import { LEVELS, levelInfo, feesFromTrades, xpReport, formatXp, seasonBounds } from '../src/xp.js';

test('setiap level mengembalikan tepat 50% fee yang dibayar', () => {
  let prevXp = 0;
  for (const l of LEVELS) {
    const feeForLevel = (l.xp - prevXp) / 10;
    assert.equal(l.reward / feeForLevel, 0.5, `Level ${l.level}`);
    prevXp = l.xp;
  }
  assert.deepEqual([levelInfo(57.38).level, levelInfo(57.38).next.xp], [0, 200]);
  assert.deepEqual([levelInfo(2944.47).level, levelInfo(2944.47).levelName, levelInfo(2944.47).earned], [3, 'Master', 70]);
  assert.equal(levelInfo(60000).next, null);
});

test('feesFromTrades: fee negatif = dibayar, fill ganda dihitung sekali', () => {
  const rows = [
    { fill_id: 'a', fee: '-0.03', quote_quantity: '2.40', price: '0.8', qty: 3 },
    { fill_id: 'a', fee: '-0.03', quote_quantity: '2.40', price: '0.8', qty: 3 },
    { fill_id: 'b', fee: '-0.0025', quote_quantity: '0.95', price: '0.95', qty: 1 },
    { fill_id: 'c', fee: '0', price: '0.5', qty: 2 },
  ];
  const f = feesFromTrades(rows);
  assert.equal(f.fills, 3);
  assert.ok(Math.abs(f.fee - 0.0325) < 1e-9);
  assert.ok(Math.abs(f.volume - 4.35) < 1e-9);
});

test('xpReport + formatXp: Level 1 sekitar 22 Des dengan laju sekarang (data YURIKA_GO)', () => {
  const nowMs = Date.parse('2026-12-07T07:12:00Z');
  assert.equal(new Date(seasonBounds(nowMs).endMs).toISOString(), '2027-01-01T00:00:00.000Z');
  const r = xpReport({ fee: 5.738, fills: 600, volume: 575.94, nowMs });
  assert.ok(Math.abs(r.xp - 57.38) < 1e-9);
  assert.equal(r.next.level, 1);
  assert.ok(Math.abs(r.needFee - 14.262) < 1e-9);
  assert.equal(new Date(r.etaMs).toISOString().slice(0, 10), '2026-12-22');
  assert.equal(r.proj.level, 1);
  const txt = formatXp([{ name: 'Akun1', ...r }, { name: 'Akun2', error: 'HTTP 403' }], nowMs);
  assert.match(txt, /Akun1: 57,4 XP \(fee \$5\.74 dari 600 fill, 1\.00% dari volume \$575\.94\) · Level 0 · hadiah didapat \$0\.00/);
  assert.match(txt, /Berikutnya Level 1 Warrior \(200 XP, \+\$10\.00\): kurang 142,6 XP = \$14\.26 fee · laju 9,1 XP\/hari → ±23\/12 WIB/);
  assert.match(txt, /Perkiraan akhir bulan: .* → Level 1, hadiah \$10\.00 \(Level 2 butuh 600 XP\)/);
  assert.match(txt, /musim selesai 31\/12 23:59 UTC/);
  assert.match(txt, /Akun2: tidak bisa dibaca \(HTTP 403\)/);
  assert.match(txt, /SEMUA AKUN: hadiah sudah didapat \$0\.00 · perkiraan sampai akhir bulan \$10\.00/);
});
