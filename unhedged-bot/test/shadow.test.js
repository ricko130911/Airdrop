// MODE BAYANGAN: koreksi yakin pembuka per aset x arah (walk-forward) + hasil sniper mode pantau.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { corrected, sideCalibration, openerShadow, summarizeOpenerShadow, collectSniperShadow, summarizeSniperShadow, collectShadow, summarizeEndShadow, summarizeCheap, formatShadow } from '../src/shadow.js';

const H = 3600_000;
const t0 = Date.UTC(2026, 11, 1, 0, 0);
const iso = (ms) => new Date(ms).toISOString();

/** Posisi pembuka sintetis: dibeli 150 dtk sebelum round selesai. */
const trade = (i, asset, side, prob, price, won, extra = {}) => {
  const endMs = t0 + i * H;
  const qty = 2;
  const cost = qty * price;
  return { account: 'Akun1', marketId: `${asset}${side}${i}`, asset, side, endMs, buyMs: endMs - 150_000, won, qty, cost, pnl: (won ? qty : 0) - cost, price, prob, secondsLeft: 150, ...extra };
};

test('sideCalibration: hanya menurunkan rasa yakin, butuh >= 30 market unik, satu sampel per market', () => {
  const list = [];
  // CC DOWN terlalu yakin: model 93%, nyata 70%
  for (let i = 0; i < 40; i++) list.push(trade(i, 'CC', 'down', 0.93, 0.8, i % 10 >= 3));
  // ETH UP kurang yakin: model 80%, nyata 100% -> tidak pernah dinaikkan
  for (let i = 0; i < 40; i++) list.push(trade(i, 'ETH', 'up', 0.8, 0.7, true));
  // SOL UP: data sedikit -> tanpa koreksi walau buruk
  for (let i = 0; i < 10; i++) list.push(trade(i, 'SOL', 'up', 0.9, 0.7, i % 2 === 0));
  // Market sama dibeli dua akun -> dihitung sekali
  for (let i = 0; i < 40; i++) list.push(trade(i, 'BTC', 'up', 0.9, 0.7, i % 10 !== 0));
  for (let i = 0; i < 40; i++) list.push(trade(i, 'BTC', 'up', 0.9, 0.7, i % 10 !== 0, { account: 'Akun2' }));
  const cal = sideCalibration(list);
  const cc = cal.get('CC down');
  assert.equal(cc.n, 40);
  assert.ok(cc.k < 1);
  assert.ok(Math.abs(corrected(0.93, cc.k) - 0.7) < 0.02, `koreksi ${corrected(0.93, cc.k)}`);
  assert.ok(Math.abs(cc.model - 0.93) < 1e-9);
  assert.ok(Math.abs(cc.real - 0.7) < 1e-9);
  assert.equal(cal.get('ETH up').k, 1);
  assert.equal(cal.get('SOL up').k, 1);
  assert.equal(cal.get('SOL up').n, 10);
  assert.equal(cal.get('BTC up').n, 40);
  assert.ok(cal.get('BTC up').k > 0.95);
  // corrected: k=1 tidak mengubah, k<1 mendekat ke 50%
  assert.ok(Math.abs(corrected(0.9, 1) - 0.9) < 1e-9);
  assert.ok(corrected(0.9, 0.5) < 0.9 && corrected(0.9, 0.5) > 0.5);
});

test('openerShadow: walk-forward, hanya memakai hasil yang selesai SEBELUM pembelian; melewati kelompok terlalu yakin', () => {
  const list = [];
  for (let i = 0; i < 80; i++) list.push(trade(i, 'CC', 'down', 0.93, 0.8, i % 10 >= 3)); // 70% menang, rugi
  for (let i = 0; i < 80; i++) list.push(trade(i, 'BTC', 'up', 0.9, 0.75, i % 10 !== 0)); // 90% menang, untung
  const rows = openerShadow(list, { sinceMs: t0, minEdge: 0.06, feeRate: 0.05, feeModel: 'official' });
  assert.equal(rows.length, 160);
  const cc = rows.filter((r) => r.asset === 'CC').sort((a, b) => a.endMs - b.endMs);
  // 30 posisi pertama: belum cukup data selesai -> bot bayangan sama dengan bot asli
  assert.ok(cc.slice(0, 30).every((r) => !r.skip && r.k === 1 && r.pc === null));
  // Setelah >= 30 market selesai: CC DOWN dilewati
  assert.ok(cc.slice(31).every((r) => r.skip && r.k < 1 && r.pc < 0.8));
  // BTC UP yang terkalibrasi baik tetap dibeli
  assert.ok(rows.filter((r) => r.asset === 'BTC').every((r) => !r.skip));
  // Tidak mengintip masa depan: semua kerugian yang selesai SETELAH pembelian tidak dipakai
  const future = [];
  for (let i = 1; i <= 40; i++) future.push(trade(100 + i, 'CC', 'down', 0.93, 0.8, false));
  const target = trade(100, 'CC', 'down', 0.93, 0.8, true);
  const [only] = openerShadow([target, ...future], { sinceMs: target.endMs, minEdge: 0.06 }).filter((r) => r.marketId === target.marketId);
  assert.equal(only.skip, false);
  // Jendela latih 7 hari: kerugian lebih dari 7 hari sebelumnya tidak dipakai
  const old = [];
  for (let i = 0; i < 40; i++) old.push(trade(i, 'CC', 'down', 0.93, 0.8, false));
  const late = trade(40 + 8 * 24, 'CC', 'down', 0.93, 0.8, true);
  const [lateRow] = openerShadow([...old, late], { sinceMs: late.endMs }).filter((r) => r.marketId === late.marketId);
  assert.equal(lateRow.skip, false);
  const soon = trade(45, 'CC', 'down', 0.93, 0.8, true);
  const [soonRow] = openerShadow([...old, soon], { sinceMs: soon.endMs }).filter((r) => r.marketId === soon.marketId);
  assert.equal(soonRow.skip, true);

  const s = summarizeOpenerShadow(rows);
  assert.equal(s.real.n, 160);
  assert.equal(s.shadow.n + s.skipped.n, 160);
  assert.ok(s.skipped.n >= 45);
  assert.ok(s.shadow.pnl > s.real.pnl, 'bayangan lebih baik karena melewati kelompok rugi');
  assert.ok(Math.abs(s.real.pnl - (s.shadow.pnl + s.skipped.pnl)) < 1e-9);
  assert.equal(s.byGroup.get('CC down').real.n, 80);
  assert.equal(s.byGroup.get('BTC up').skipped.n, 0);
  assert.ok(s.byDay.size >= 3);
});

function account(name, rows) {
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), `unh-bayangan-${name}-`));
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  return { name, logDir };
}
const shot = (marketId, asset, side, endMs, extra = {}) => ({ kind: 'shadow', live: true, ts: iso(endMs - 20_000), strategy: 'sniper', marketId, asset, side, price: 0.96, quantity: 5, stakeUsd: 4.8, prob: 0.999, secondsLeft: 20, feeRate: 0.05, ...extra });
const settle = (marketId, asset, endMs, outcomeUp, extra = {}) => ({ kind: 'settle', v: 3, live: true, ts: iso(endMs + 30_000), marketId, asset, endMs, durationSec: 300, outcomeUp, ...extra });

test('collectSniperShadow + summarize + formatShadow: tembakan bayangan dinilai dengan hasil round sesungguhnya', () => {
  const end = t0 + 50 * H;
  const a1 = account('Akun1', [
    shot('M1', 'BTC', 'up', end),
    shot('M1', 'BTC', 'up', end, { price: 0.99 }), // catatan kedua market sama diabaikan
    settle('M1', 'BTC', end, 1), // menang
    shot('M2', 'ETH', 'up', end + H),
    settle('M2', 'ETH', end + H, 0), // kalah
    shot('M3', 'BTC', 'down', end + 2 * H), // belum selesai -> tidak dihitung
    shot('M4', 'BTC', 'down', end - 30 * 24 * H),
    settle('M4', 'BTC', end - 30 * 24 * H, 0), // di luar jendela
    shot('M5', 'SOL', 'up', end + 3 * H, { live: false }), // simulasi -> tidak dihitung
    settle('M5', 'SOL', end + 3 * H, 1),
    shot('M6', 'CC', 'up', end + 4 * H),
    settle('M6', 'CC', end + 4 * H, 1, { live: false }),
  ]);
  const a2 = account('Akun2', [shot('M1', 'BTC', 'up', end), settle('M1', 'BTC', end, 1)]);
  const shots = collectSniperShadow([a1, a2], end - 24 * H);
  assert.equal(shots.length, 3);
  const fee = 0.05 * 0.96 * 0.04 * 5;
  const win = shots.find((s) => s.account === 'Akun1' && s.marketId === 'M1');
  assert.equal(win.price, 0.96);
  assert.equal(win.won, true);
  assert.ok(Math.abs(win.pnl - (5 - 4.8 - fee)) < 1e-9);
  const loss = shots.find((s) => s.marketId === 'M2');
  assert.equal(loss.won, false);
  assert.ok(Math.abs(loss.pnl + 4.8 + fee) < 1e-9);
  assert.equal(loss.secondsLeft, 20);

  const sum = summarizeSniperShadow(shots);
  assert.equal(sum.all.n, 3);
  assert.equal(sum.all.wins, 2);
  assert.equal(sum.markets, 2);
  assert.ok(Math.abs(sum.avgLoss - loss.pnl) < 1e-9);
  assert.equal(sum.byAsset.get('BTC').n, 2);

  const opener = summarizeOpenerShadow(openerShadow([trade(0, 'BTC', 'up', 0.9, 0.75, true), trade(1, 'CC', 'down', 0.93, 0.8, false)], { sinceMs: t0 }));
  const calNow = sideCalibration(Array.from({ length: 40 }, (_, i) => trade(i, 'CC', 'down', 0.93, 0.8, i % 10 >= 3)));
  const txt = formatShadow({ opener, calNow, sniper: { ...sum, recent: shots.slice(-2) }, days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(txt, /MODE BAYANGAN · 7 hari/);
  assert.match(txt, /Bot ASLI \(uang asli\)\s+2 posisi/);
  assert.match(txt, /Bot KOREKSI \(bayangan\)/);
  assert.match(txt, /CC DOWN\s+40 market · model 93% · nyata 70% · k=0\.\d\d · yakin 90% jadi \d\d%/);
  assert.match(txt, /sekarang MATI = \$0/);
  assert.match(txt, /Sniper bayangan\s+3 posisi · menang\s+67%/);
  assert.match(txt, /WIB Akun1 ETH UP @ 0\.96 sisa 20 dtk → KALAH -\$4\.81/);

  const empty = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(empty, /Belum ada posisi pembuka/);
  assert.match(empty, /Belum ada tembakan bayangan yang selesai/);
});

test('pembuka sampai detik akhir: beli detik akhir & balik arah dinilai dengan hasil round', () => {
  const end = t0 + 60 * H;
  const flip = (id, held, side, e, extra = {}) => shot(id, 'BTC', side, e, { strategy: 'opener-flip', price: 0.8, quantity: 2, secondsLeft: 25, held: { side: held, quantity: 2, price: 0.8 }, ...extra });
  const a1 = account('Akun1', [
    shot('E1', 'CC', 'up', end, { strategy: 'opener-end', price: 0.85, quantity: 2, suspicious: true }),
    shot('E1', 'CC', 'up', end, { strategy: 'sniper' }), // strategi lain di market yang sama: dipisah
    settle('E1', 'CC', end, 1),
    flip('F1', 'up', 'down', end + H),
    settle('F1', 'BTC', end + H, 0), // posisi awal UP kalah -> balik arah menyelamatkan
    flip('F2', 'up', 'down', end + 2 * H),
    settle('F2', 'BTC', end + 2 * H, 1), // posisi awal UP menang -> balik arah memakan untung
  ]);
  const shots = collectShadow([a1], end - H, { strategies: ['opener-end', 'opener-flip'] });
  assert.equal(shots.length, 3);
  assert.equal(collectSniperShadow([a1], end - H).length, 1);
  const s = summarizeEndShadow(shots);
  assert.equal(s.end.all.n, 1);
  assert.equal(s.endSuspicious.all.n, 1);
  assert.equal(s.flip.n, 2);
  assert.equal(s.flip.saved.n, 1);
  assert.equal(s.flip.costly.n, 1);
  const fee = 0.05 * 0.8 * 0.2 * 2;
  assert.ok(Math.abs(s.flip.saved.pnl - (2 - 1.6 - fee)) < 1e-9);
  assert.ok(Math.abs(s.flip.costly.pnl + 1.6 + fee) < 1e-9);
  assert.ok(Math.abs(s.flip.pnl - (s.flip.saved.pnl + s.flip.costly.pnl)) < 1e-9);
  assert.equal(shots.find((t) => t.marketId === 'F1').held.won, false);

  const txt = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), endShadow: s, days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(txt, /3\) PEMBUKA SAMPAI DETIK AKHIR/);
  assert.match(txt, /Beli detik akhir\s+1 posisi · menang 100%/);
  assert.match(txt, /di zona "mencurigakan"/);
  assert.match(txt, /2 kali · posisi awal ternyata KALAH 1 kali \(balik arah menyelamatkan \+\$0\.38\)/);
  assert.match(txt, /ternyata MENANG 1 kali \(balik arah memakan -\$1\.62\)/);
  assert.match(txt, /balik arah dibanding hanya menahan: -\$1\.23/);
  assert.match(txt, /BALIK UP→DOWN @ 0\.80 sisa 25 dtk → MENANG/);
  const empty = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), endShadow: summarizeEndShadow([]), days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(empty, /a\) Beli di detik akhir[^\n]*\n\s+Belum ada yang selesai/);
});

test('berbalik murah: dinilai per harga, per yakin, dan penjual masih ada / hilang', () => {
  const end = t0 + 70 * H;
  const cheap = (id, asset, side, e, extra = {}) => shot(id, asset, side, e, { strategy: 'cheap', price: 0.16, quantity: 11, prob: 0.85, secondsLeft: 35, stillThere: true, shotAt: iso(e - 35_000), ...extra });
  const a1 = account('Akun1', [
    cheap('C1', 'CC', 'up', end),
    settle('C1', 'CC', end, 1), // menang: 11 - 1.76 - fee
    cheap('C2', 'BTC', 'down', end + H, { price: 0.4, quantity: 4, prob: 0.65, stillThere: false }),
    settle('C2', 'BTC', end + H, 1), // kalah
    cheap('C3', 'ETH', 'up', end + 2 * H, { price: 0.3, quantity: 6, prob: 0.75, stillThere: null }),
    settle('C3', 'ETH', end + 2 * H, 0), // kalah
  ]);
  const shots = collectShadow([a1], end - H, { strategies: ['cheap'] });
  assert.equal(shots.length, 3);
  assert.equal(shots[0].shotMs, end - 35_000);
  const s = summarizeCheap([...shots, { strategy: 'opener-end' }]);
  assert.equal(s.all.n, 3);
  assert.equal(s.all.wins, 1);
  const fee1 = 0.05 * 0.16 * 0.84 * 11;
  assert.ok(Math.abs(s.avgWin - (11 - 1.76 - fee1)) < 1e-9);
  assert.equal(s.price.get('harga < 0.20').n, 1);
  assert.equal(s.price.get('harga 0.35-0.50').n, 1);
  assert.equal(s.prob.get('yakin 80-90%').wins, 1);
  assert.equal(s.still.get('penjual masih ada').n, 1);
  assert.equal(s.still.get('penjual sudah hilang').n, 1);
  assert.equal(s.still.get('tidak sempat dicek').n, 1);
  const txt = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), cheap: s, days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(txt, /4\) BERBALIK MURAH/);
  assert.match(txt, /Berbalik murah\s+3 posisi · menang\s+33%/);
  assert.match(txt, /harga < 0\.20\s+1 posisi · menang 100% ·\s+\+\$9\.17 · ROI \+[\d.]+% · impas 17%/);
  assert.match(txt, /penjual sudah hilang\s+1 posisi · menang\s+0%/);
  assert.match(txt, /CC UP @ 0\.16 yakin 85% sisa 35 dtk \(masih ada\) → MENANG \+\$9\.17/);
  const empty = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), cheap: summarizeCheap([]), days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(empty, /4\) BERBALIK MURAH[^\n]*\n[^\n]*\n\s+Belum ada yang selesai/);
});
