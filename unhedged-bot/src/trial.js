// UJI COBA SEMUA STRATEGI (TRIAL_ENABLED): semua strategi dijalankan bersamaan di tiap round 5 menit, HANYA SIMULASI.
//
// Kenapa terpisah dari bot: bot hanya boleh punya satu posisi per market, jadi bila semua strategi dinyalakan, yang membeli
// lebih dulu menghalangi yang lain dan hasilnya tidak bisa dibandingkan. Di sini tiap strategi punya pembukuan sendiri, tetapi
// melihat order book, harga wajar, dan detik yang sama (data dari LockEngine). Modul ini tidak punya jalur pengiriman order.
//
// Setelah TRIAL_HOURS jam (default 24) keluar putusan per strategi: LULUS, GAGAL, atau BELUM TERBUKTI.
import path from 'node:path';
import { LockRound } from './lock.js';
import { probabilityUpTwap, twapZ } from './model.js';
import { CHEAP, decideCheap, decideOpener, decideSnipe, lockStability } from './strategy.js';
import { forEachRecord } from './analytics.js';

const HOUR = 3600_000;
const ROUND_MS = 300_000;
/** Naikkan bila aturan strategi berubah: hasil aturan lama tidak boleh tercampur dengan yang baru. */
export const TRIAL_VERSION = 1;
/** Titik waktu (sisa detik) untuk membandingkan harga wajar bot dengan harga pasar. */
export const MARKS = [240, 180, 120, 60, 30];

const logit = (p) => Math.log(p / (1 - p));
const sigmoid = (x) => 1 / (1 + Math.exp(-x));
const clip = (p) => Math.min(0.99, Math.max(0.01, p));
const usd = (x) => `${x >= 0 ? '+' : '−'}$${Math.abs(x).toFixed(2)}`;

/** Perkiraan pasar untuk UP = titik tengah ask UP dan (1 - ask DOWN). null bila salah satu sisi tidak dijual. */
export const marketMid = (q) => (q.up === null || q.dn === null ? null : (q.up + 1 - q.dn) / 2);

/** Strategi satu pembelian: pick(q) -> {side, price, quantity} atau null, lalu ditahan sampai round selesai. */
export class SoloRound extends LockRound {
  constructor(cfg, feeRate, pick) {
    super(cfg, feeRate);
    this.pick = pick;
  }

  step(q) {
    if (this.pending) return this.settlePending(q);
    if (this.spent > 0 || this.missed >= 3) return [];
    const d = this.pick(q, this.feeRate);
    if (!d) return [];
    const qty = Math.min(d.quantity, q.depth ? Math.floor(q.depth(d.side, d.price)) : Infinity);
    return qty >= 1 ? this.send([{ side: d.side, price: d.price, qty, leg: 1 }], {}) : [];
  }
}

/** Kunci Gabungan: harga wajar = tengah-tengah bot dan pasar. Hanya membeli bila selisihnya besar sekali. */
export class BlendLock extends LockRound {
  step(q) {
    const mid = marketMid(q);
    if (mid === null) return this.spent > 0 || this.pending ? super.step(q) : [];
    return super.step({ ...q, p: sigmoid((logit(clip(q.p)) + logit(clip(mid))) / 2) });
  }
}

/** Kunci Berulang: setelah terkunci, cari peluang baru di round yang sama. */
export class RepeatLock {
  constructor(cfg, feeRate, max = 3) {
    Object.assign(this, { cfg, feeRate, max, list: [new LockRound(cfg, feeRate)] });
  }

  get now() {
    return this.list.at(-1);
  }

  get pending() {
    return this.now.pending;
  }

  get legs() {
    return this.list.flatMap((r) => r.legs);
  }

  get spent() {
    return this.list.reduce((a, r) => a + r.spent, 0);
  }

  get locked() {
    return this.list.filter((r) => r.spent > 0).every((r) => r.locked);
  }

  pnl(up) {
    return this.list.reduce((a, r) => a + r.pnl(up), 0);
  }

  step(q) {
    const last = this.now;
    if (last.locked && this.list.length < this.max && q.left > 30) {
      const next = new LockRound(this.cfg, this.feeRate);
      Object.assign(next, { samples: last.samples, num: last.num, den: last.den, leadN: last.leadN });
      this.list.push(next);
    }
    return this.now.step(q);
  }

  settlePending(q) {
    return this.now.settlePending(q);
  }
}

const book = (q) => ({ up: { bestAsk: q.up }, down: { bestAsk: q.dn } });
const buy = (d) => (d.action === 'buy' ? d : null);
/** Arah & peluang persis seperti di bot: paling hati-hati antara model mentah (raw) & terkalibrasi (cal). */
const sure = (q, mode = 'min') => {
  const side = q.cal >= 0.5 ? 'up' : 'down';
  const sp = (x) => (side === 'up' ? x : 1 - x);
  return { side, prob: mode === 'cal' ? sp(q.cal) : Math.min(sp(q.cal), sp(q.raw)) };
};

/** Sniper dengan pengaman "harga bergerak mendekati batas" yang sama dengan bot. */
class SniperRound extends SoloRound {
  constructor(cfg, feeRate) {
    super(cfg, feeRate, (q, fee) => {
      const c = this.cfg;
      if (q.left > c.snipeMaxSec || q.left < c.snipeMinSec) return null;
      const s = sure(q);
      const d = buy(decideSnipe({ ...s, book: book(q), feeRate: fee, cfg: { ...c, snipeUsd: c.lockUsd, snipeMinProfitUsd: 0 }, exposureLeftUsd: Infinity }));
      if (!d || !c.snipeBlockShrink) return d;
      const t = lockStability(this.zHist, s.side, { now: q.t, confirmSec: c.snipeShrinkSec, shrinkTol: c.snipeShrinkTol });
      return t.zHeld === null || (t.shrinking && t.zNow < c.snipeShrinkMaxZ) ? null : d;
    });
    this.zHist = [];
  }

  step(q) {
    this.zHist.push({ at: q.t, z: q.z ?? null });
    if (this.zHist.length > 30) this.zHist.shift();
    return super.step(q);
  }
}

/** Semua strategi yang diuji. real = sudah punya jalur uang asli di bot (nama pengaturannya), null = belum. */
export const STRATEGIES = [
  { id: 'kunci', name: 'Kunci Profit', about: 'beli saat penjual telat, lalu kunci sisi lawan', real: null, make: (c, f) => new LockRound(c, f) },
  { id: 'cepat', name: 'Kunci Cepat', about: 'kunci secepatnya walau untungnya kecil', real: null, make: (c, f) => new LockRound({ ...c, lockTargetUsd: 0 }, f) },
  { id: 'ulang', name: 'Kunci Berulang', about: 'seperti Kunci Profit, sampai 3x per round', real: null, make: (c, f) => new RepeatLock(c, f) },
  { id: 'gabung', name: 'Kunci Gabungan', about: 'harga wajar = gabungan bot & pasar', real: null, make: (c, f) => new BlendLock({ ...c, lockMinEdge: 0.03 }, f) },
  { id: 'telat', name: 'Penjual Telat', about: 'kaki 1 saja, tanpa mengunci', real: null, make: (c, f) => new LockRound({ ...c, lockMinProfit: 9 }, f) },
  {
    id: 'nilai',
    name: 'Nilai Murni',
    about: 'beli bila untung harapan ≥ 8¢',
    real: null,
    make: (c, f) =>
      new SoloRound(c, f, function (q) {
        if (q.left > c.lockMaxSec || q.left < c.lockMinSec) return null;
        let best = null;
        for (const side of ['up', 'down']) {
          const price = side === 'up' ? q.up : q.dn;
          if (price === null || price < c.lockMinPrice || price > c.lockMaxPrice) continue;
          const cost = price + this.fee(price);
          const edge = (side === 'up' ? q.p : 1 - q.p) - cost;
          if (edge >= 0.08 && (!best || edge > best.edge)) best = { side, price, edge, quantity: Math.floor(c.lockUsd / cost + 1e-9) };
        }
        return best;
      }),
  },
  {
    id: 'unggulan',
    name: 'Ikut Unggulan',
    about: 'ikut pasar: sisi unggulan 0.70-0.90, 90 detik terakhir',
    real: null,
    make: (c, f) =>
      new SoloRound(c, f, function (q) {
        const mid = marketMid(q);
        if (mid === null || q.left > 90 || q.left < c.lockMinSec) return null;
        const side = mid >= 0.5 ? 'up' : 'down';
        const price = side === 'up' ? q.up : q.dn;
        return price >= 0.7 && price <= 0.9 ? { side, price, quantity: Math.floor(c.lockUsd / (price + this.fee(price)) + 1e-9) } : null;
      }),
  },
  {
    id: 'pembuka',
    name: 'Pembuka',
    about: 'yakin sejak awal round, harga masih menarik',
    real: 'OPENER_ENABLED',
    make: (c, f) => new SoloRound(c, f, (q, feeRate) => (q.left <= c.openerMaxSec && q.left > c.snipeMaxSec ? buy(decideOpener({ ...sure(q, c.openerProbMode), book: book(q), feeRate, cfg: { ...c, openerUsd: c.lockUsd }, exposureLeftUsd: Infinity })) : null)),
  },
  {
    id: 'akhir',
    name: 'Pembeli Akhir',
    about: 'seperti Pembuka, di detik-detik akhir',
    real: 'LATE_ENABLED',
    make: (c, f) => {
      const cfg = { ...c, openerUsd: c.lockUsd, openerMinProb: c.lateMinProb, openerMinEdge: c.lateMinEdge, openerMinPrice: c.lateMinPrice, openerMaxPrice: c.lateMaxPrice };
      return new SoloRound(c, f, (q, feeRate) => (q.left <= c.lateMaxSec && q.left >= c.lateMinSec ? buy(decideOpener({ ...sure(q, c.lateProbMode), book: book(q), feeRate, cfg, exposureLeftUsd: Infinity })) : null));
    },
  },
  {
    id: 'murah',
    name: 'Berbalik Murah',
    about: '60 detik terakhir, sisi unggul masih < 0.50',
    real: 'CHEAP_ENABLED',
    make: (c, f) => new SoloRound(c, f, (q, feeRate) => (q.left <= CHEAP.sec && q.left >= 4 ? buy(decideCheap({ pUp: q.cal, pUpRaw: q.raw, book: book(q), feeRate, feeModel: c.feeModel, usd: c.lockUsd })) : null)),
  },
  {
    id: 'sniper',
    name: 'Sniper',
    about: 'hampir pasti menang, di detik-detik akhir',
    real: 'SNIPE_ENABLED',
    make: (c, f) => new SniperRound(c, f),
  },
];

// ------------------------------------------------------------------ penilaian

export const MIN_ROUNDS = 50;
/** Batas kepastian 2.5 simpangan, bukan 2: ada 11 strategi, jadi satu di antaranya mudah terlihat untung karena kebetulan. */
const Z = 2.5;

/**
 * Nilai satu strategi. Posisi di round yang sama (BTC, ETH, SOL) bergerak bersama, jadi ketidakpastian dihitung per round.
 * LULUS bila: >= 50 round dibeli, untungnya di luar batas kebetulan, tetap untung bila tiap harga beli 1 sen lebih mahal,
 * dan kedua paruh masa uji sama-sama untung.
 * @param {{endMs:number, pnl:number, qty:number, cost:number, locked:boolean}[]} list
 */
export function judge(list) {
  const rows = [...list].sort((a, b) => a.endMs - b.endMs);
  const n = rows.length;
  const s = { n, wins: 0, locked: 0, pnl: 0, cost: 0, slipPnl: 0, mean: 0, low: null, high: null, drawdown: 0, peakUsd: 0, code: 'kurang' };
  if (!n) return s;
  const clusters = new Map();
  let peak = 0;
  for (const r of rows) {
    s.pnl += r.pnl;
    s.cost += r.cost;
    s.slipPnl += r.pnl - 0.01 * r.qty;
    if (r.pnl > 0) s.wins++;
    if (r.locked) s.locked++;
    peak = Math.max(peak, s.pnl);
    s.drawdown = Math.max(s.drawdown, peak - s.pnl);
    const c = clusters.get(r.endMs) ?? { pnl: 0, n: 0, cost: 0 };
    clusters.set(r.endMs, { pnl: c.pnl + r.pnl, n: c.n + 1, cost: c.cost + r.cost });
  }
  s.mean = s.pnl / n;
  const J = clusters.size;
  for (const c of clusters.values()) s.peakUsd = Math.max(s.peakUsd, c.cost);
  if (J >= 2) {
    const se = Math.sqrt(([...clusters.values()].reduce((a, c) => a + (c.pnl - s.mean * c.n) ** 2, 0) * J) / (J - 1)) / n;
    s.low = s.mean - Z * se;
    s.high = s.mean + Z * se;
  }
  if (n < MIN_ROUNDS || s.low === null) return s;
  const half = rows.slice(0, Math.floor(n / 2)).reduce((a, r) => a + r.pnl, 0);
  s.steady = half > 0 && s.pnl - half > 0;
  s.code = s.high < 0 ? 'gagal' : s.low > 0 && s.slipPnl > 0 && s.steady ? 'lulus' : 'belum';
  return s;
}

export const VERDICT = {
  lulus: '🟢 LULUS',
  gagal: '🔴 GAGAL',
  belum: '🟡 BELUM TERBUKTI',
  kurang: '⚪ DATA KURANG',
};

/** Siapa yang lebih tepat menebak hasil: harga wajar bot atau harga pasar? Brier = rata-rata kesalahan kuadrat, makin kecil makin baik. */
export function compareFair(records) {
  const rows = [];
  for (const r of records) for (const [left, [p, mid]] of Object.entries(r.marks ?? {})) if (mid !== null) rows.push({ left: Number(left), endMs: r.endMs, p, mid, y: r.outcomeUp });
  if (!rows.length) return null;
  const brier = (f, list = rows) => list.reduce((a, x) => a + (f(x) - x.y) ** 2, 0) / list.length;
  const bot = brier((x) => x.p);
  const market = brier((x) => x.mid);
  const blend = brier((x) => sigmoid((logit(clip(x.p)) + logit(clip(x.mid))) / 2));
  const d = new Map();
  for (const x of rows) d.set(x.endMs, (d.get(x.endMs) ?? 0) + (x.mid - x.y) ** 2 - (x.p - x.y) ** 2);
  const J = d.size;
  const mean = [...d.values()].reduce((a, b) => a + b, 0) / J;
  const se = J > 1 ? Math.sqrt([...d.values()].reduce((a, b) => a + (b - mean) ** 2, 0) / (J - 1) / J) : Infinity;
  const z = se > 0 ? mean / se : 0;
  return { n: rows.length, rounds: J, bot, market, blend, better: J < 30 ? null : z > 2 ? 'bot' : z < -2 ? 'pasar' : 'seri', byLeft: MARKS.map((left) => ({ left, list: rows.filter((x) => x.left === left) })).filter((x) => x.list.length).map(({ left, list }) => ({ left, n: list.length, bot: brier((x) => x.p, list), market: brier((x) => x.mid, list) })) };
}

/** Masa uji dianggap penuh bila minimal 80% round-nya benar-benar terekam. */
const MIN_COVERAGE = 0.8;
/** Round yang datanya terekam kurang dari ini (langkah ±1 detik) tidak dihitung: semua strategi buta di round itu. */
const MIN_STEPS = 120;
/** Setelah selama ini pencatatan berhenti sendiri agar log tidak terus membesar. */
const MAX_HOURS = 14 * 24;

/** Ringkasan seluruh masa uji dari catatan log. */
export function summarizeTrial(records, { hours = 24, now = Date.now() } = {}) {
  const startMs = records.length ? records.reduce((a, r) => Math.min(a, r.endMs), Infinity) - ROUND_MS : null;
  const endMs = startMs === null ? null : startMs + hours * HOUR;
  const seen = new Set(records.map((r) => r.endMs));
  const due = startMs === null ? 0 : Math.max(seen.size, Math.floor((now - startMs) / ROUND_MS));
  return {
    hours,
    startMs,
    endMs,
    // Bot sempat mati / data terputus: masa uji diperpanjang sampai datanya cukup, bukan dinilai dari data bolong
    done: endMs !== null && now >= endMs && seen.size >= MIN_COVERAGE * hours * 12,
    elapsedHours: startMs === null ? 0 : Math.max(0, now - startMs) / HOUR,
    rounds: seen.size,
    coverage: due ? seen.size / due : null,
    strategies: STRATEGIES.map(({ id, name, about, real }) => ({ id, name, about, real, ...judge(records.filter((r) => r.r?.[id]).map((r) => ({ endMs: r.endMs, asset: r.asset, ...r.r[id] }))) })),
    fair: compareFair(records),
  };
}

// ------------------------------------------------------------------ mesin

/** Menjalankan semua strategi berdampingan. Dipanggil LockEngine tiap detik dengan data yang sama. */
export class Trial {
  /** @param {{cfg:any, log:any, calibrate?:(p:number, left:number)=>number, notify?:(html:string)=>void, now?:()=>number}} o */
  constructor({ cfg, log, calibrate = (p) => p, notify = () => {}, now = () => Date.now() }) {
    Object.assign(this, { cfg, log, calibrate, notify, now });
    this.records = [];
    this.announced = false;
    this.cache = null;
  }

  load() {
    forEachRecord(path.join(this.cfg.logDir ?? 'logs', 'decisions.jsonl'), (r) => {
      if (r.v !== TRIAL_VERSION) return;
      if (r.kind === 'trial') this.records.push(r);
      else if (r.kind === 'trial-done') this.announced = true;
    });
    const s = this.status();
    this.log.info(
      `Uji coba ${STRATEGIES.length} strategi aktif (SELALU SIMULASI, $${this.cfg.lockUsd} per pembelian, ${this.cfg.trialHours} jam): ` +
        (s.startMs === null ? 'mulai dihitung dari round penuh berikutnya' : s.done ? 'masa uji sudah selesai, data terus ditambah' : `sudah berjalan ${s.elapsedHours.toFixed(1)} jam`),
    );
  }

  /** Pembukuan baru untuk satu market. Round yang sudah berjalan (bot baru menyala) tidak diikutkan agar adil. */
  open(left, feeRate) {
    if (left < this.cfg.lockMaxSec || this.status().elapsedHours > MAX_HOURS) return null;
    return { steps: 0, marks: {}, rounds: STRATEGIES.map((s) => [s.id, s.make(this.cfg, feeRate)]) };
  }

  /** Peluang yang dipakai strategi lama di bot (rumus & pengaturan sama): mentah, terkalibrasi, dan jarak aman. */
  probs(args) {
    const c = this.cfg;
    const a = { ...args, sigmaMultiplier: c.sigmaMultiplier ?? 1 };
    const raw = probabilityUpTwap({ ...a, momentumWeight: c.momentumWeight ?? 0 });
    return { raw, cal: this.calibrate(raw, args.secondsLeft), z: twapZ({ ...a, momentumWeight: 0 }) };
  }

  /** @returns {boolean} true bila ada order simulasi yang perlu dicek ulang sesaat lagi */
  step(t, q) {
    t.steps++;
    for (const m of MARKS) if (!(m in t.marks) && q.left <= m && q.left > m - 5) t.marks[m] = [Math.round(q.p * 1e4) / 1e4, marketMid(q) === null ? null : Math.round(marketMid(q) * 1e4) / 1e4];
    let pending = false;
    for (const [, r] of t.rounds) {
      r.step(q);
      pending ||= !!r.pending;
    }
    return pending;
  }

  recheck(t, q) {
    for (const [, r] of t.rounds) if (r.pending) r.settlePending(q);
  }

  settle(t, entry, outcomeUp) {
    if (t.steps < MIN_STEPS) return;
    const r = {};
    for (const [id, x] of t.rounds) {
      if (!(x.spent > 0)) continue;
      r[id] = { pnl: Math.round(x.pnl(outcomeUp) * 1e4) / 1e4, cost: Math.round(x.spent * 1e4) / 1e4, qty: x.legs.reduce((a, l) => a + l.qty, 0), locked: x.locked, legs: x.legs.map((l) => [l.side, l.qty, l.price, l.left]) };
    }
    const rec = { kind: 'trial', v: TRIAL_VERSION, paper: true, marketId: entry.market.id, asset: entry.asset, endMs: entry.window.endMs, outcomeUp, r, marks: t.marks };
    this.log.journal(rec);
    this.records.push(rec);
    this.cache = null;
    this.finish();
  }

  /** Masa uji habis: umumkan putusan sekali (log & Telegram). */
  finish() {
    if (this.announced) return;
    const s = this.status();
    if (!s.done) return;
    this.announced = true;
    this.log.journal({ kind: 'trial-done', v: TRIAL_VERSION, at: this.now() });
    const passed = s.strategies.filter((x) => x.code === 'lulus').map((x) => x.name);
    const text = passed.length ? `LULUS: ${passed.join(', ')}` : 'belum ada strategi yang terbukti untung';
    this.log.info(`[UJI] Masa uji ${s.hours} jam selesai. ${text}. Rincian: node src/index.js uji`);
    this.notify(`🧪 <b>Uji coba ${s.hours} jam selesai</b> (simulasi)\n${text}\n${s.strategies.map((x) => `${VERDICT[x.code].split(' ')[0]} ${x.name}: ${usd(x.pnl)} (${x.n} round)`).join('\n')}`);
  }

  status() {
    const now = this.now();
    const key = `${this.records.length}|${Math.floor(now / 30_000)}`;
    if (this.cache?.key !== key) this.cache = { key, data: summarizeTrial(this.records, { hours: this.cfg.trialHours, now }) };
    return this.cache.data;
  }
}

// ------------------------------------------------------------------ laporan `uji` (lebar layar HP)

export function collectTrial(accounts) {
  const out = new Map(); // beberapa akun memantau market yang sama: dihitung sekali
  for (const a of accounts) forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => r.kind === 'trial' && r.v === TRIAL_VERSION && !out.has(r.marketId) && out.set(r.marketId, r));
  return [...out.values()];
}

const wib = (ms) => new Date(ms + 7 * HOUR).toISOString().replace('T', ' ').slice(5, 16);

export function formatTrial(s) {
  const L = ['UJI COBA SEMUA STRATEGI', 'Selalu simulasi, bukan uang asli', ''];
  if (s.startMs === null) return [...L, 'Belum ada round yang selesai.', 'Tunggu sekitar 10 menit lalu coba lagi.'].join('\n');
  L.push(`Mulai   ${wib(s.startMs)} WIB`, `Selesai ${wib(s.endMs)} WIB`, `Berjalan ${s.elapsedHours.toFixed(1)} dari ${s.hours} jam`, `Data ${s.rounds} round (${Math.round(s.coverage * 100)}% lengkap)`, '');
  if (!s.done) L.push('⏳ BELUM SELESAI: putusan di bawah', '   masih sementara.', '');
  if (!s.done && s.elapsedHours >= s.hours) L.push('Masa uji diperpanjang: bot sempat mati', 'atau datanya terputus.', '');
  const rank = { lulus: 0, belum: 1, kurang: 2, gagal: 3 };
  for (const x of [...s.strategies].sort((a, b) => rank[a.code] - rank[b.code] || b.pnl - a.pnl)) {
    L.push(`${VERDICT[x.code]} — ${x.name}`);
    if (!x.n) {
      L.push('  belum pernah membeli', '');
      continue;
    }
    L.push(`  PnL ${usd(x.pnl)} · ${x.n} round · untung ${Math.round((x.wins / x.n) * 100)}%`);
    L.push(`  rata² ${usd(x.mean)}${x.low === null ? '' : ` (kisaran ${usd(x.low)} s/d ${usd(x.high)})`}`);
    L.push(`  bila harga +1¢: ${usd(x.slipPnl)}`);
    L.push(`  modal maks $${x.peakUsd.toFixed(2)} · turun terdalam $${x.drawdown.toFixed(2)}`);
    if (x.code === 'lulus') L.push(`  uang asli: ${x.real ? `sudah ada (${x.real})` : 'jalurnya belum dibuat'}`);
    L.push('');
  }
  const f = s.fair;
  if (f) {
    L.push('SIAPA LEBIH TEPAT MENEBAK HASIL?', '(makin kecil makin tepat)', `  bot ${f.bot.toFixed(4)} · pasar ${f.market.toFixed(4)}`, `  gabungan ${f.blend.toFixed(4)}`);
    for (const x of f.byLeft) L.push(`  sisa ${String(x.left).padStart(3)}s: bot ${x.bot.toFixed(3)} · pasar ${x.market.toFixed(3)}`);
    L.push(`  → ${{ bot: 'bot lebih tepat', pasar: 'pasar lebih tepat dari bot', seri: 'belum ada yang jelas unggul' }[f.better] ?? 'data masih kurang'}`, '');
  }
  const passed = s.strategies.filter((x) => x.code === 'lulus');
  L.push('KESIMPULAN');
  if (!s.done) L.push('  Tunggu sampai masa uji selesai.');
  else if (passed.length) L.push(`  Lulus: ${passed.map((x) => x.name).join(', ')}.`, '  Mulai uang asli sekecil mungkin.', '  Simulasi bisa lebih bagus dari', '  kenyataan: order asli bisa kalah cepat.');
  else L.push('  Belum ada yang terbukti untung.', '  Jangan pakai uang asli dulu.');
  return L.join('\n');
}
