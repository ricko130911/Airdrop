// KUNCI PROFIT (src/lock.js): strategi dua kaki di round 5 menit, selalu simulasi.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { LockRound, LockEngine, lockProb, lockWeight, lockMaxRoundUsd, collectLock, formatLock, lockStats } from '../src/lock.js';
import { Trial } from '../src/trial.js';
import { loadConfig } from '../src/config.js';

const CFG = { lockUsd: 2, lockMaxDailyLossUsd: 10, lockAssets: ['BTC'], lockMinEdge: 0.06, lockMinProfit: 0.03, lockRisk: 0.05, lockMinLead: 0.2, lockMaxSec: 240, lockMinSec: 8, lockMinPrice: 0.1, lockMaxPrice: 0.9, feeModel: 'official' };
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'unh-kunci-'));
const wave = (t) => 0.5 + 0.22 * Math.sin(t / 11) + 0.08 * Math.sin(t / 4.3); // harga wajar naik-turun
const ask = (p) => Math.ceil((p + 0.015) * 100) / 100;
const quoted = (t, delay) => wave(4 * Math.floor(t / 4) - delay); // penjual hanya mengubah harga tiap 4 detik

/** Jalankan satu round: harga wajar `wave`, pasar tertinggal `delay` detik (negatif = pasar lebih cepat). */
function play(delay, { cfg = {}, from = 275, to = 2, tweak = (q) => q } = {}) {
  const round = new LockRound({ ...CFG, ...cfg });
  const events = [];
  for (let left = from; left >= to; left--) {
    const mid = quoted(-left, delay);
    const q = tweak({ t: -left * 1000, left, p: wave(-left), up: ask(mid), dn: ask(1 - mid) });
    for (const e of round.step(q)) events.push({ left, ...e });
  }
  return { round, events };
}

test('harga wajar: simetris, 50% saat sama dengan acuan, makin pasti mendekati akhir', () => {
  const base = { spot: 100, threshold: 100, secondsLeft: 120, avgSeconds: 60, sigma: 1e-4 };
  assert.ok(Math.abs(lockProb(base) - 0.5) < 1e-9);
  const up = lockProb({ ...base, spot: 100.1 });
  const down = lockProb({ ...base, spot: 99.9 });
  assert.ok(up > 0.7 && Math.abs(up + down - 1) < 0.005);
  assert.ok(lockProb({ ...base, spot: 100.1, secondsLeft: 20, knownSum: 4004, knownCount: 40 }) > 0.99);
  assert.ok(lockProb({ ...base, spot: 99.9, secondsLeft: 0, knownSum: 5994, knownCount: 60 }) < 0.001);
  assert.equal(lockProb({ ...base, sigma: null }), null);
  assert.deepEqual([lockWeight(300), lockWeight(240), lockWeight(5)], [1.76, 1.76, 2]);
  assert.ok(lockWeight(200) > 1.76 && lockWeight(200) < 1.84);
});

test('pasar telat: kaki 1 dibeli, kaki 2 mengunci, hasilnya sama untuk UP maupun DOWN', () => {
  const { round, events } = play(2);
  assert.deepEqual(events.filter((e) => e.type !== 'miss').map((e) => e.type), ['fill', 'fill', 'locked']);
  const [one, two] = events.filter((e) => e.type === 'fill');
  assert.deepEqual([one.leg, two.leg], [1, 2]);
  assert.notEqual(one.side, two.side);
  assert.equal(one.qty, two.qty);
  assert.ok(one.edge >= 0.06 && one.lead >= 0.2);
  assert.ok(round.locked);
  assert.equal(round.pnl(1), round.pnl(0)); // untung terkunci, ke mana pun harga bergerak
  assert.ok(round.pnl(1) >= 0.03 * one.qty - 1e-9);
  assert.ok(Math.abs(round.worst() - round.pnl(1)) < 1e-9);
  assert.ok(round.cost[one.side] <= 2 + 1e-9); // kaki 1 <= LOCK_USD
});

test('pasar lebih cepat dari bot: tidak membeli sama sekali', () => {
  for (const delay of [-4, -5]) {
    const { round, events } = play(delay);
    assert.equal(events.length, 0);
    assert.equal(round.spent, 0);
    assert.ok(round.lead() < 0);
    assert.ok(round.reasons.market_fast > 0);
    assert.ok(play(delay, { cfg: { lockMinLead: -2, lockMinEdge: 0.04 } }).round.maxEdge > 0.04); // padahal "murah" terlihat
  }
});

test('belum cukup pengamatan: menunggu; harga murah tanpa gerakan harga wajar tidak dibeli', () => {
  const early = play(2, { from: 240, to: 216 });
  assert.equal(early.events.length, 0);
  assert.ok(early.round.reasons.warmup > 0);
  // Setelah bot terbukti lebih cepat: harga wajar diam, harga jual UP tiba-tiba jatuh = ada yang lebih tahu -> dilewati
  const r = new LockRound(CFG);
  for (let left = 275; left > 244; left--) r.step({ t: -left * 1000, left, p: wave(-left), up: ask(quoted(-left, 2)), dn: ask(1 - quoted(-left, 2)) });
  assert.ok(r.lead() > 0.2);
  const flat = new LockRound(CFG); // pengamatan yang sama, dimulai saat harga wajar sudah diam
  Object.assign(flat, { num: r.num, den: r.den, leadN: r.leadN });
  for (let left = 244; left > 220; left--) flat.step({ t: -left * 1000, left, p: 0.5, up: left > 230 ? 0.52 : 0.3, dn: left > 230 ? 0.52 : 0.72 });
  assert.equal(flat.spent, 0);
  assert.equal(flat.pending, null);
  assert.ok(flat.reasons.not_late > 0);
});

test('penjual hilang saat dicek ulang: tidak terisi, tidak ada modal terpakai', () => {
  let sent = false;
  assert.ok(play(2).round.spent > 0);
  const r = new LockRound(CFG);
  for (let left = 275; left >= 2; left--) {
    const mid = quoted(-left, 2);
    const gone = !!r.pending; // tepat setelah order dikirim, semua penjual menghilang
    sent ||= gone;
    r.step({ t: -left * 1000, left, p: wave(-left), up: gone ? null : ask(mid), dn: gone ? null : ask(1 - mid) });
  }
  assert.ok(sent);
  assert.ok(r.missed > 0);
  assert.equal(r.spent, 0);
  assert.deepEqual(r.legs, []);
});

test('kaki 2: hanya bila untung terkunci cukup dan ongkosnya sepadan; boleh bertahap sesuai jumlah yang dijual', () => {
  const held = () => {
    const r = new LockRound(CFG);
    r.buy('up', 0.5, 3, { left: 120, p: 0.6 }, 1);
    return r;
  };
  let t = 0;
  const step = (r, q) => r.step({ t: (t += 1000), left: 100, ...q });
  let r = held();
  step(r, { p: 0.6, up: 0.6, dn: 0.48 }); // total hampir $1: belum ada untung
  assert.equal(r.pending, null);
  r = held();
  step(r, { p: 0.9, up: 0.9, dn: 0.2 }); // untung ada, tetapi harga DOWN 0.20 jauh di atas wajar 0.10
  assert.equal(r.pending, null);
  let depth = 2;
  step(r, { p: 0.9, up: 0.9, dn: 0.09, depth: () => depth });
  assert.equal(r.pending[0].qty, 2);
  step(r, { p: 0.9, up: 0.9, dn: 0.09, depth: () => depth });
  assert.deepEqual([r.qty.down, r.locked], [2, false]);
  depth = 50;
  step(r, { p: 0.9, up: 0.9, dn: 0.09, depth: () => depth });
  const ev = step(r, { p: 0.9, up: 0.9, dn: 0.09, depth: () => depth });
  assert.equal(ev.at(-1).type, 'locked');
  assert.deepEqual([r.qty.up, r.qty.down], [3, 3]);
  assert.ok(r.worst() > 1);
  assert.deepEqual(step(r, { p: 0.5, up: 0.1, dn: 0.1 }), []); // sudah terkunci: tidak membeli lagi
});

test('kunci langsung: UP + DOWN di bawah $1 dibeli sekaligus; bila satu kaki hilang, sisanya jadi posisi biasa', () => {
  const r = new LockRound(CFG);
  r.step({ t: 0, left: 200, p: 0.5, up: 0.45, dn: 0.46 });
  assert.equal(r.pending.length, 2);
  const ev = r.step({ t: 1000, left: 199, p: 0.5, up: 0.45, dn: 0.46 });
  assert.equal(ev.at(-1).type, 'locked');
  assert.ok(r.worst() > 0 && r.spent <= 2 + 1e-9);
  const half = new LockRound(CFG);
  half.step({ t: 0, left: 200, p: 0.5, up: 0.45, dn: 0.46 });
  half.step({ t: 1000, left: 199, p: 0.5, up: 0.45, dn: 0.6 });
  assert.deepEqual([half.locked, half.qty.down, half.missed], [false, 0, 1]);
  assert.ok(half.worst() < 0);
});

/** Mesin + bot tiruan: harga per detik mengikuti `wave`, order book tertinggal 3 detik. */
function engine({ cfg = {}, asset = 'BTC', durationSec = 300, logDir = tmp(), stream = true, trial = false } = {}) {
  const clock = { now: 1_800_000_000_000 };
  const end = clock.now + 290_000;
  const left = () => (end - clock.now) / 1000;
  // spot dipilih agar lockProb(spot) ~ wave: cukup ayunan kecil di sekitar acuan
  const spot = (ms) => 100 * (1 + 0.0009 * Math.sin(ms / 11_000) + 0.0003 * Math.sin(ms / 4_300));
  const sigma = 1e-4;
  const series = Array.from({ length: 60 }, (_, i) => ({ t: (i - 60) * 60_000, p: 100 * (1 + (i % 2 ? 1 : -1) * 0.5 * sigma * Math.sqrt(60)) }));
  const prices = {
    get cache() {
      return new Map([['BTC', { at: clock.now, data: { series } }], ['CC', { at: clock.now, data: { series } }]]);
    },
    series: async () => null,
    liveSeries: (a, from, to) => (stream ? Array.from({ length: Math.round((to - from) / 1000) }, (_, i) => spot(from + i * 1000)) : null),
  };
  const fairAt = (ms) => {
    const l = (end - ms) / 1000;
    const known = Math.max(0, Math.floor(60 - l));
    let sum = 0;
    for (let i = 0; i < known; i++) sum += spot(ms - (i + 1) * 1000);
    return lockProb({ spot: spot(ms - 1000), threshold: 100, secondsLeft: l, avgSeconds: 60, knownSum: sum, knownCount: known, sigma: 1e-4 }) ?? 0.5;
  };
  const tracked = new Set();
  const book = {
    connected: true,
    track: (id) => tracked.add(id),
    untrack: (id) => tracked.delete(id),
    isTracked: (id) => tracked.has(id),
    depth: () => 100,
    top: () => {
      const m = fairAt(4000 * Math.floor(clock.now / 4000) - 2000);
      return { up: { bestAsk: Math.min(0.99, ask(m)) }, down: { bestAsk: Math.min(0.99, ask(1 - m)) } };
    },
  };
  const logs = [];
  const api = new Proxy({}, { get: (_, k) => () => { throw new Error(`API tidak boleh dipanggil: ${String(k)}`); } });
  const log = { info: (m) => logs.push(m), warn: (m) => logs.push(m), debug() {}, journal: (r) => fs.appendFileSync(path.join(logDir, 'decisions.jsonl'), JSON.stringify(r) + '\n') };
  const entry = { asset, durationSec, market: { id: 'M1' }, sides: {}, window: { startMs: end - 300_000, endMs: end }, strike: { value: 100, final: true } };
  const now = () => clock.now;
  const full = { ...(trial ? loadConfig() : {}), ...CFG, logDir, ...cfg };
  const eng = new LockEngine({ cfg: full, api, prices, book, log, entries: () => [entry], trial: trial ? new Trial({ cfg: full, log, now }) : null, now });
  return { eng, entry, clock, logs, logDir, tracked, left, run: (to = 0) => { while (left() > to) { eng.tick(); clock.now += 1000; } eng.tick(); } };
}

test('mesin: satu round penuh tanpa satu pun panggilan API, dicatat ke log, dan pulih setelah restart', () => {
  const e = engine();
  e.run();
  assert.equal(e.tracked.size, 0); // order book dilepas setelah round selesai
  const st = e.eng.rounds.get('M1').round;
  const live = e.eng.status(); // belum ada hasil: tampil sebagai pembelian yang masih berjalan
  assert.deepEqual([live.recent.length, live.open.length, live.open[0].legs.length], [0, 1, st.legs.length]);
  assert.ok(Math.abs(live.openUsd - st.spent) < 1e-9);
  assert.ok(st.legs.length >= 1, JSON.stringify(st.reasons));
  assert.ok(e.logs.some((t) => /kaki 1: (UP|DOWN) \d+ @ 0\.\d\d .*\(simulasi\)/.test(t)));
  e.eng.settle(e.entry, 1);
  e.eng.settle(e.entry, 1); // dipanggil dua kali: tidak dihitung dobel
  const recs = fs.readFileSync(path.join(e.logDir, 'decisions.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
  assert.equal(recs.length, 1);
  assert.deepEqual([recs[0].kind, recs[0].paper, recs[0].asset, recs[0].outcomeUp], ['lock', true, 'BTC', 1]);
  assert.ok(Math.abs(recs[0].pnl - st.pnl(1)) < 1e-3);
  const s = e.eng.status();
  assert.deepEqual([s.total.n, s.today.n, s.recent.length, s.markets.length], [1, 1, 1, 0]);
  assert.deepEqual([s.recent[0].marketId, s.recent[0].outcomeUp, s.recent[0].legs.length, s.open.length, s.openUsd], ['M1', 1, st.legs.length, 0, 0]);

  const again = engine({ logDir: e.logDir });
  again.eng.load();
  assert.equal(again.eng.sum().total.n, 1);
  assert.ok(Math.abs(again.eng.sum().total.pnl - recs[0].pnl) < 1e-9);
});

test('mesin: market batal tidak dihitung; aset/durasi lain & data belum lengkap tidak dibeli; rem rugi harian', () => {
  const v = engine();
  v.run();
  v.eng.settle(v.entry, null);
  assert.equal(v.eng.sum().total.n, 0);
  assert.equal(fs.existsSync(path.join(v.logDir, 'decisions.jsonl')), false);

  for (const o of [{ asset: 'CC' }, { durationSec: 900 }]) {
    const x = engine(o);
    x.run();
    assert.equal(x.eng.rounds.size, 0);
  }
  const noData = engine({ stream: false });
  noData.run();
  assert.equal(noData.eng.rounds.get('M1').round.spent, 0);
  assert.ok(noData.eng.rounds.get('M1').round.reasons.data > 200);

  const after = (pnl) => {
    const x = engine();
    x.eng.results.push({ endMs: x.clock.now, legs: [{ cost: 10 }], pnl, locked: false });
    x.run();
    return x.eng.rounds.get('M1').round;
  };
  const broke = after(-9.95); // rem $10: sisa 5 sen tidak cukup untuk 1 kontrak
  assert.equal(broke.spent, 0);
  assert.ok(broke.reasons.budget > 0);
  const near = after(-9.3); // sisa 70 sen: boleh membeli, tetapi kaki 1 tidak pernah mempertaruhkan lebih dari sisa itu
  assert.ok(near.legs.length > 0 && near.legs[0].cost <= 0.7 + 1e-9);
});

test('harga acuan belum ada: diambil sendiri tanpa mengubah data market milik bot', async () => {
  const mk = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url), 'utf8'));
  const e = engine();
  e.entry.strike = null;
  e.entry.market = { id: mk.id };
  const before = JSON.stringify(e.entry);
  let calls = 0;
  e.eng.api = { market: async (id) => (calls++, { market: { ...mk, id } }) };
  e.clock.now += 15_000; // sisa 275 dtk: sudah masuk jendela pantau
  for (let i = 0; i < 5; i++) {
    e.eng.tick();
    await new Promise((r) => setImmediate(r));
    e.clock.now += 1000;
  }
  assert.ok(e.eng.rounds.get(mk.id).strike?.final);
  assert.equal(calls, 1);
  assert.equal(JSON.stringify(e.entry), before);
});

test('modal total per round: kaki 2 di luar LOCK_USD, tetapi tidak pernah melewati angka maksimum di dashboard', () => {
  const most = lockMaxRoundUsd(CFG);
  assert.ok(Math.abs(most - 19 * 0.97) < 1e-9); // kaki 1 termurah 0.10 -> 19 kontrak, untung terkunci minimal 3 sen per set
  assert.ok(Math.abs(lockMaxRoundUsd({ ...CFG, lockUsd: 4 }) - 38 * 0.97) < 1e-9);
  const r = new LockRound(CFG);
  r.buy('down', 0.1, 19, { left: 200, p: 0.8 }, 1); // kasus terburuk
  let t = 0;
  for (let ask = 99; ask >= 50; ask--) r.step({ t: (t += 1000), left: 100, p: 0.99, up: ask / 100, dn: 0.1 });
  assert.ok(r.locked);
  assert.ok(r.spent > 10 && r.spent <= most + 1e-9, String(r.spent));
});

test('incaran untung per round: kunci >= $0.50 dengan maks 4 kontrak, kuncian kecil hanya diterima di 60 detik terakhir', () => {
  const cfg = { ...CFG, lockTargetUsd: 0.5, lockTargetUntilSec: 60, lockMaxQty: 4 };
  const hold = (left, up, o = {}) => {
    const r = new LockRound({ ...cfg, ...o });
    r.buy('down', 0.3, o.n ?? 4, { left: 200, p: 0.6 }, 1); // 31 sen per kontrak termasuk fee
    r.step({ t: 0, left, p: up + 0.02, up, dn: 0.3 });
    r.step({ t: 1000, left: left - 1, p: up + 0.02, up, dn: 0.3 });
    return r;
  };
  assert.equal(hold(150, 0.6).locked, false); // baru +$0.30: ditunggu
  const ok = hold(150, 0.53);
  assert.ok(ok.locked && ok.worst() >= 0.5, String(ok.worst()));
  assert.ok(hold(60, 0.6).locked); // waktu hampir habis: untung kecil yang pasti lebih baik daripada terbuka
  assert.ok(hold(150, 0.6, { lockTargetUsd: 0 }).locked); // tanpa incaran = aturan lama
  assert.equal(hold(150, 0.45, { n: 1 }).locked, false);
  assert.ok(hold(150, 0.41, { n: 1 }).locked); // hanya dapat 1 kontrak: incarannya 25 sen, bukan $0.50 yang mustahil
  const { round, events } = play(2, { cfg });
  assert.ok(events.find((e) => e.leg === 1).qty <= 4);
  assert.ok(round.spent <= lockMaxRoundUsd(cfg) + 1e-9);
  assert.ok(Math.abs(lockMaxRoundUsd(cfg) - 4 * 0.97) < 1e-9);
});

test('tanpa rem harian (0): tetap membeli walau hari ini sudah rugi besar', () => {
  const x = engine({ cfg: { lockMaxDailyLossUsd: 0 } });
  x.eng.results.push({ endMs: x.clock.now, legs: [{ cost: 10 }], pnl: -500, locked: false });
  x.run();
  assert.ok(x.eng.rounds.get('M1').round.spent > 0);
});

test('uji coba berdampingan: hasil Kunci Profit tidak berubah, dan strategi "kunci" di dalamnya sama persis', () => {
  const plain = engine();
  const both = engine({ trial: true });
  for (const e of [plain, both]) {
    e.run();
    e.eng.settle(e.entry, 1);
  }
  const read = (e) => fs.readFileSync(path.join(e.logDir, 'decisions.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
  const lock = read(both).find((r) => r.kind === 'lock');
  assert.deepEqual(lock, read(plain)[0]);
  const t = read(both).find((r) => r.kind === 'trial');
  assert.ok(Math.abs(t.r.kunci.pnl - lock.pnl) < 1e-9);
  assert.deepEqual(t.r.kunci.legs.map((l) => l.slice(0, 3)), lock.legs.map((l) => [l.side, l.qty, l.price]));
  assert.equal(both.eng.status().trial.rounds, 1);
  assert.equal(plain.eng.status().trial, null);
  assert.ok(!both.logs.some((l) => /kesalahan/.test(l)), both.logs.join('\n'));

  const broken = engine({ trial: true }); // kesalahan di uji coba tidak boleh menghentikan Kunci Profit
  broken.eng.trial.step = () => {
    throw new Error('rusak');
  };
  broken.run();
  broken.eng.settle(broken.entry, 1);
  assert.deepEqual(read(broken).find((r) => r.kind === 'lock'), lock);
  assert.equal(broken.logs.filter((l) => /kesalahan di uji coba strategi: rusak/.test(l)).length, 1);
});

test('modul kunci profit tidak punya jalur pengiriman order', () => {
  const src = fs.readFileSync(new URL('../src/lock.js', import.meta.url), 'utf8');
  assert.doesNotMatch(src, /placeOrder|replaceOrder|cancelOrders|placeBet/);
});

test('laporan kunci: ringkasan, alasan tidak membeli, dan kesimpulan yang jujur', () => {
  const dir = tmp();
  const endMs = Date.now() - 3600_000;
  const rec = (i, o) => ({ kind: 'lock', paper: true, marketId: `M${i}`, asset: 'BTC', endMs: endMs + i, outcomeUp: 1, legs: [], locked: false, pnl: null, missed: 0, lead: 0.5, reasons: {}, ...o });
  const leg = (side, price) => ({ side, price, qty: 4, cost: price * 4 });
  const won = { legs: [leg('up', 0.45), leg('down', 0.4)], locked: true, pnl: 0.5 };
  const lost = { legs: [leg('down', 0.45)], pnl: -1.85, missed: 1 };
  const write = (list) => fs.writeFileSync(path.join(dir, 'decisions.jsonl'), list.map((r) => JSON.stringify(r)).join('\n') + '\n');
  write([rec(1, won), rec(2, lost), rec(3, { lead: -0.6, reasons: { market_fast: 50, thin: 9 } }), rec(4, { lead: null, reasons: { thin: 100 } }), { kind: 'settle', endMs }]);
  const acc = [{ name: 'A', logDir: dir }];
  const txt = formatLock(collectLock(acc, endMs - 1000), 7);
  assert.match(txt, /SELALU SIMULASI, bukan uang asli/);
  assert.match(txt, /Semua\s+2 round · untung  50% · terkunci  50% · −\$1\.35/);
  assert.match(txt, /sudah hilang saat dicek ulang: 1/);
  assert.match(txt, /bot 67% · pasar 33%/);
  assert.match(txt, /Tidak membeli di 2 dari 4 round[\s\S]*1× pasar lebih cepat dari bot: diam/);
  assert.match(txt, /BTC UP 4 @ 0\.45 \+ DOWN 4 @ 0\.40 🔒 \+\$0\.50/);
  assert.match(txt, /BELUM ADA\. Baru 2 round/);
  assert.match(formatLock(collectLock(acc, endMs + 9999), 7), /Belum ada round/);
  write(Array.from({ length: 120 }, (_, i) => rec(i, i % 10 ? won : lost)));
  assert.match(formatLock(collectLock(acc, endMs - 1000), 7), /untung \+\$0\.2\d per round dan cukup konsisten/);
  write(Array.from({ length: 120 }, (_, i) => rec(i, i % 10 ? lost : won)));
  assert.match(formatLock(collectLock(acc, endMs - 1000), 7), /TERBUKTI RUGI/);
  assert.deepEqual(lockStats([]), { n: 0, wins: 0, locked: 0, pnl: 0, lockedPnl: 0, openPnl: 0, cost: 0 });
});

test('config: LOCK_ENABLED mengikuti DRY_RUN bila tidak diisi, dan nilainya divalidasi', () => {
  const keys = ['DRY_RUN', 'LOCK_ENABLED', 'LOCK_USD', 'LOCK_MIN_EDGE', 'LOCK_MAX_SEC'];
  const saved = Object.fromEntries(keys.map((k) => [k, process.env[k]]));
  const load = (o) => {
    for (const k of keys) delete process.env[k];
    Object.assign(process.env, o);
    return loadConfig();
  };
  try {
    assert.equal(load({ DRY_RUN: 'true' }).lockEnabled, true);
    assert.equal(load({ DRY_RUN: 'false' }).lockEnabled, false);
    assert.equal(load({ DRY_RUN: 'true', LOCK_ENABLED: 'false' }).lockEnabled, false);
    assert.deepEqual(load({ DRY_RUN: 'true' }).lockAssets, ['BTC', 'ETH', 'SOL']);
    assert.throws(() => load({ LOCK_USD: '0.5' }), /LOCK_USD/);
    assert.throws(() => load({ LOCK_MIN_EDGE: '0.01' }), /LOCK_MIN_EDGE/);
    assert.throws(() => load({ LOCK_MAX_SEC: '300' }), /LOCK_MAX_SEC/);
  } finally {
    for (const k of keys) saved[k] === undefined ? delete process.env[k] : (process.env[k] = saved[k]);
  }
});
