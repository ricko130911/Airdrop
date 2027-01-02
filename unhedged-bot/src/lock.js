// KUNCI PROFIT (LOCK_ENABLED): strategi dua kaki di round 5 menit. HANYA SIMULASI: modul ini tidak punya jalur
// pengiriman order sama sekali, termasuk saat DRY_RUN=false.
//
//   Kaki 1: beli satu sisi saat penjualnya TELAT mengubah harga (harga wajar sudah bergerak, harga jual belum).
//   Kaki 2: beli sisi lawan saat harganya wajar -> salah satu pasti dibayar $1, jadi untungnya terkunci.
//
// Tiga bagian "pintar":
//   1. Harga wajar dari aturan resmi (rata-rata 60 detik) dengan bobot yang dipelajari dari round asli Binance.
//   2. Detektor siapa yang lebih cepat: bot atau pasar. Bila pasar yang bergerak duluan, bot diam. Di pasar yang lebih
//      cepat dari bot, harga "murah" justru jebakan, dan mengunci memperparah kerugian.
//   3. Mengunci hanya bila ongkosnya sepadan dengan risiko yang dihilangkan, bukan di target untung tetap.
//
// Uji ulang angka-angkanya: node tools/uji-kunci.mjs
import path from 'node:path';
import { twapZ, estimateVolatility, estimateDrift } from './model.js';
import { feeFor } from './strategy.js';
import { extractStrike, marketTakerFee, resolverInfo } from './markets.js';
import { forEachRecord } from './analytics.js';

const usd = (x) => `${x >= 0 ? '+' : '−'}$${Math.abs(x).toFixed(2)}`;
const DAY = 86_400_000;

/** Aset yang harga wajarnya sudah diuji dengan data per detik. CC (Bybit) belum bisa diuji. */
export const LOCK_TESTED_ASSETS = ['BTC', 'ETH', 'SOL'];

// Bobot jarak aman (z) menurut sisa detik: peluang = sigmoid(bobot x z). Dipelajari dari 20 hari round asli (BTC/ETH/SOL),
// diuji di 10 hari berikutnya. Gerak harga 10/30/60 detik terakhir tidak menambah akurasi, jadi tidak dipakai.
const WEIGHTS = [[240, 1.76], [180, 1.84], [150, 1.95], [120, 2], [90, 2.1], [60, 2.1], [45, 2.23], [20, 2.23], [10, 2]];

export function lockWeight(left) {
  if (left >= WEIGHTS[0][0]) return WEIGHTS[0][1];
  for (let i = 1; i < WEIGHTS.length; i++) {
    const [a, x] = WEIGHTS[i - 1];
    const [b, y] = WEIGHTS[i];
    if (left >= b) return y + ((left - b) / (a - b)) * (x - y);
  }
  return WEIGHTS.at(-1)[1];
}

/** Harga wajar 1 kontrak UP (= peluang UP). Volatilitas dipakai apa adanya, tanpa SIGMA_MULTIPLIER & momentum. */
export function lockProb(args) {
  const z = twapZ({ ...args, sigmaMultiplier: 1, momentumWeight: 0 });
  if (z === null || Number.isNaN(z)) return null;
  return 1 / (1 + Math.exp(-Math.max(-9, Math.min(9, lockWeight(args.secondsLeft) * z))));
}

/** Gerak harga pasar UP antara dua sampel (ask UP naik / ask DOWN turun). null bila tidak ada sisi yang bisa dibandingkan. */
function marketMove(a, b) {
  const d = [];
  if (a.up !== null && b.up !== null) d.push(b.up - a.up);
  if (a.dn !== null && b.dn !== null) d.push(a.dn - b.dn);
  return d.length ? d.reduce((x, y) => x + y, 0) / d.length : null;
}

/** Sampel terbaru yang umurnya paling dekat ageMs (toleransi -0,5 s/d +1 detik), atau null. */
function sampleAgo(samples, ageMs) {
  const now = samples.at(-1).t;
  for (let i = samples.length - 1; i >= 0; i--) {
    const age = now - samples[i].t;
    if (age > ageMs + 1000) return null;
    if (age >= ageMs - 500) return samples[i];
  }
  return null;
}

/**
 * Uang paling banyak yang bisa terpakai di satu round (kaki 1 + pengunci). LOCK_USD hanya membatasi kaki 1: makin murah
 * kaki 1, makin banyak kontraknya, dan kaki 2 harus membeli jumlah yang sama di harga yang bisa jauh lebih mahal.
 */
export function lockMaxRoundUsd(cfg, feeRate = cfg.feeRate ?? 0.05) {
  let most = 0;
  for (let c = Math.ceil(cfg.lockMinPrice * 100 - 1e-9); c <= cfg.lockMaxPrice * 100 + 1e-9; c++) {
    const price = c / 100;
    most = Math.max(most, Math.floor(cfg.lockUsd / (price + feeFor(price, feeRate, cfg.feeModel ?? 'official')) + 1e-9));
  }
  if (cfg.lockMaxQty > 0) most = Math.min(most, cfg.lockMaxQty);
  return most * (1 - cfg.lockMinProfit);
}

const STEP_MS = 3000;
const LAG_MS = 8000;
const MIN_LEAD_SAMPLES = 20;
const HISTORY_ROWS = 50; // round terakhir di riwayat pembelian dashboard
/** Jeda sebelum order simulasi dicek ulang. Jawaban API Unhedged dari VPS ±32 ms, jadi 300 ms sengaja dibuat lebih sulit. */
export const RECHECK_MS = 300;

/**
 * Satu round di satu market. step() dipanggil ±1 detik sekali dengan harga wajar & order book terbaru, dan mengembalikan
 * daftar kejadian. Order yang "dikirim" baru dinilai kemudian (settlePending / step berikutnya): terisi hanya bila
 * penjualnya masih ada.
 */
export class LockRound {
  constructor(cfg, feeRate = 0.05) {
    this.cfg = cfg;
    this.feeRate = feeRate;
    this.samples = [];
    this.num = 0;
    this.den = 0;
    this.leadN = 0;
    this.qty = { up: 0, down: 0 };
    this.cost = { up: 0, down: 0 }; // USD termasuk fee
    this.legs = [];
    this.pending = null;
    this.locked = false;
    this.missed = 0;
    this.reasons = {};
    this.maxEdge = null;
    this.state = 'menunggu data';
  }

  fee(price) {
    return feeFor(price, this.feeRate, this.cfg.feeModel ?? 'official');
  }

  /** +1 = harga wajar bot selalu bergerak duluan, -1 = pasar selalu duluan. null bila sampelnya belum cukup. */
  lead() {
    return this.leadN >= MIN_LEAD_SAMPLES && this.den > 1e-6 ? this.num / this.den : null;
  }

  get spent() {
    return this.cost.up + this.cost.down;
  }

  /** Hasil paling buruk (USD) bila tidak membeli apa pun lagi. Positif = untung sudah terkunci. */
  worst() {
    return Math.min(this.qty.up, this.qty.down) - this.spent;
  }

  pnl(outcomeUp) {
    return (outcomeUp ? this.qty.up : this.qty.down) - this.spent;
  }

  observe(q) {
    const s = { t: q.t, p: q.p, up: q.up, dn: q.dn };
    this.samples.push(s);
    while (s.t - this.samples[0].t > 12_000) this.samples.shift();
    const b = sampleAgo(this.samples, STEP_MS);
    const a = sampleAgo(this.samples, 2 * STEP_MS);
    if (!a || !b) return;
    const m1 = marketMove(a, b);
    const m2 = marketMove(b, s);
    if (m1 === null || m2 === null) return;
    const botFirst = (b.p - a.p) * m2; // harga wajar bergerak, lalu pasar menyusul
    const marketFirst = m1 * (s.p - b.p); // pasar bergerak, lalu harga wajar menyusul
    this.num += botFirst - marketFirst;
    this.den += Math.abs(botFirst) + Math.abs(marketFirst);
    this.leadN++;
  }

  buy(side, price, qty, q, leg) {
    const cost = qty * (price + this.fee(price));
    this.qty[side] += qty;
    this.cost[side] += cost;
    const l = { leg, side, price, qty, cost: Math.round(cost * 1e4) / 1e4, left: Math.round(q.left), p: Math.round((side === 'up' ? q.p : 1 - q.p) * 1e3) / 1e3 };
    this.legs.push(l);
    return l;
  }

  /** Nilai order yang dikirim di langkah sebelumnya dengan order book yang sekarang. */
  settlePending(q) {
    const orders = this.pending;
    this.pending = null;
    this.state = this.spent > 0 ? 'memegang satu sisi, menunggu harga kunci' : 'penjual sudah hilang saat dicek ulang';
    const events = [];
    for (const o of orders) {
      const ask = o.side === 'up' ? q.up : q.dn;
      const depth = Math.floor(q.depth ? q.depth(o.side, o.price) : Infinity);
      if (ask === null || ask > o.price + 1e-9 || depth < 1) {
        this.missed++;
        events.push({ type: 'miss', ...o, ask });
        continue;
      }
      const leg = this.buy(o.side, o.price, Math.min(o.qty, depth), q, o.leg);
      Object.assign(leg, o.info);
      events.push({ type: 'fill', ...leg });
    }
    if (!this.locked && this.qty.up > 0 && this.qty.up === this.qty.down) {
      this.locked = true;
      events.push({ type: 'locked', profit: this.worst() });
    }
    return events;
  }

  skip(code) {
    this.reasons[code] = (this.reasons[code] ?? 0) + 1;
    this.state = LOCK_REASONS[code] ?? code;
    return [];
  }

  /** @param {{t:number, left:number, p:number, up:number|null, dn:number|null, depth?:(side:string, price:number)=>number, budget?:number}} q */
  step(q) {
    this.observe(q);
    if (this.pending) return this.settlePending(q);
    if (this.locked) return [];
    const c = this.cfg;
    if (q.left < c.lockMinSec) return [];
    return this.spent > 0 ? this.second(q) : this.first(q);
  }

  first(q) {
    const c = this.cfg;
    const budget = Math.min(c.lockUsd, q.budget ?? Infinity);
    const size = (price, side) => Math.min(Math.floor(budget / (price + this.fee(price)) + 1e-9), q.depth ? Math.floor(q.depth(side, price)) : Infinity);
    if (q.left > c.lockMaxSec) return [];
    if (q.up === null && q.dn === null) return this.skip('no_ask');

    // Kunci langsung: UP + DOWN sekaligus di bawah $1
    if (q.up !== null && q.dn !== null) {
      const profit = 1 - q.up - q.dn - this.fee(q.up) - this.fee(q.dn);
      if (profit >= c.lockMinProfit) {
        const n = Math.min(Math.floor(budget / (1 - profit) + 1e-9), ...(q.depth ? [Math.floor(q.depth('up', q.up)), Math.floor(q.depth('down', q.dn))] : []));
        if (n >= 1) return this.send([{ side: 'up', price: q.up, qty: n, leg: 'set' }, { side: 'down', price: q.dn, qty: n, leg: 'set' }], { set: profit });
      }
    }

    let best = null;
    for (const side of ['up', 'down']) {
      const ask = side === 'up' ? q.up : q.dn;
      if (ask === null) continue;
      const prob = side === 'up' ? q.p : 1 - q.p;
      const edge = prob - ask - this.fee(ask);
      if (!best || edge > best.edge) best = { side, ask, prob, edge };
    }
    if (this.maxEdge === null || best.edge > this.maxEdge) this.maxEdge = best.edge;
    if (best.edge < c.lockMinEdge) return this.skip('thin');
    if (best.ask < c.lockMinPrice || best.ask > c.lockMaxPrice) return this.skip('price');
    const lead = this.lead();
    if (lead === null) return this.skip('warmup');
    if (lead < c.lockMinLead) return this.skip(lead < 0 ? 'market_fast' : 'unclear');
    // Penjual harus terlihat TELAT: harga wajar naik dalam 8 detik terakhir, sedangkan harga jualnya belum banyak berubah
    const from = this.samples.find((s) => q.t - s.t <= LAG_MS + 500);
    const sign = best.side === 'up' ? 1 : -1;
    const before = best.side === 'up' ? from.up : from.dn;
    const moved = sign * (q.p - from.p);
    if (q.t - from.t < STEP_MS || before === null || before - best.ask > 0.02 + 1e-9 || moved < 0.5 * best.edge) return this.skip('not_late');
    const qty = Math.min(size(best.ask, best.side), c.lockMaxQty > 0 ? c.lockMaxQty : Infinity);
    if (qty < 1) return this.skip('budget');
    return this.send([{ side: best.side, price: best.ask, qty, leg: 1 }], { edge: best.edge, lead });
  }

  second(q) {
    const c = this.cfg;
    const side = this.qty.up > this.qty.down ? 'down' : 'up';
    const need = Math.abs(this.qty.up - this.qty.down);
    const ask = side === 'up' ? q.up : q.dn;
    this.state = 'memegang satu sisi, menunggu harga kunci';
    if (ask === null) return [];
    const total = Math.max(this.qty.up, this.qty.down);
    const perSet = (total - this.spent - need * (ask + this.fee(ask))) / total;
    if (perSet < c.lockMinProfit) return [];
    // Incar untung terkunci LOCK_TARGET_USD per round. Menjelang akhir, kuncian lebih kecil diterima daripada dibiarkan terbuka.
    // Jumlah kontrak yang didapat sedikit: target disesuaikan (maks 25 sen per set), jika tidak ia tidak akan pernah tercapai.
    if (c.lockTargetUsd > 0 && q.left > c.lockTargetUntilSec && perSet * total < Math.min(c.lockTargetUsd, 0.25 * total) - 1e-9) return [];
    // Ongkos mengunci = kelebihan bayar di atas harga wajar. Makin tidak pasti hasilnya, makin besar yang boleh dibayar.
    const fair = side === 'up' ? q.p : 1 - q.p;
    if (ask + this.fee(ask) - fair > c.lockRisk * q.p * (1 - q.p)) return [];
    const qty = Math.min(need, q.depth ? Math.floor(q.depth(side, ask)) : Infinity);
    if (qty < 1) return [];
    return this.send([{ side, price: ask, qty, leg: 2 }], {});
  }

  send(orders, info) {
    const rounded = Object.fromEntries(Object.entries(info).map(([k, v]) => [k, Math.round(v * 1e3) / 1e3]));
    this.pending = orders.map((o) => ({ ...o, info: rounded }));
    this.state = 'order dikirim, menunggu dicek ulang';
    return [];
  }
}

export const LOCK_REASONS = {
  data: 'harga per detik / order book belum lengkap',
  no_ask: 'tidak ada penjual',
  thin: 'harga sudah wajar (untung harapan kecil)',
  price: 'harga di luar rentang',
  warmup: 'mengamati siapa yang lebih cepat',
  market_fast: 'pasar lebih cepat dari bot: diam',
  unclear: 'belum jelas siapa yang lebih cepat',
  not_late: 'murah, tapi bukan karena penjual telat',
  budget: 'rem rugi harian / modal',
};

/** Menjalankan LockRound untuk semua market 5 menit yang dipantau bot, memakai harga & order book real-time. */
export class LockEngine {
  /** @param {{cfg:any, api:any, prices:any, book:any, log:any, entries:()=>Iterable<any>, trial?:any, now?:()=>number}} o trial = uji coba semua strategi (src/trial.js) */
  constructor({ cfg, api, prices, book, log, entries, trial = null, now = () => Date.now() }) {
    Object.assign(this, { cfg, api, prices, book, log, entries, trial, now });
    this.rounds = new Map(); // marketId -> { round, entry, strikeAt }
    this.results = []; // round yang ada posisinya
    this.skips = []; // [endMs, kode] alasan utama round tanpa posisi
    this.timer = null;
  }

  load() {
    forEachRecord(path.join(this.cfg.logDir ?? 'logs', 'decisions.jsonl'), (r) => {
      if (r.kind === 'lock') this.remember(r);
    });
  }

  remember(r) {
    if (r.legs?.length) this.results.push(r);
    else {
      const top = Object.entries(r.reasons ?? {}).sort((a, b) => b[1] - a[1])[0];
      this.skips.push([r.endMs, top?.[0] ?? 'data']);
      if (this.skips.length > 2000) this.skips.splice(0, 1000);
    }
  }

  start() {
    this.load();
    this.withTrial((t) => t.load());
    const c = this.cfg;
    this.log.info(
      `Kunci profit aktif (SELALU SIMULASI, tidak mengirim order): kaki 1 maks $${c.lockUsd} per round 5 menit (total dengan pengunci maks ±$${Math.round(lockMaxRoundUsd(c))})${c.lockMaxQty > 0 ? `, maks ${c.lockMaxQty} kontrak` : ''} | aset ${c.lockAssets.join(',')} | kaki 1 bila untung harapan >= ${(c.lockMinEdge * 100).toFixed(0)}¢` +
        ` & penjual telat | kaki 2 mengunci ${c.lockTargetUsd > 0 ? `>= $${c.lockTargetUsd.toFixed(2)} per round (sisa ${c.lockTargetUntilSec} dtk: ` : '('}>= ${(c.lockMinProfit * 100).toFixed(0)}¢ per set) | ${c.lockMaxDailyLossUsd > 0 ? `rem rugi harian $${c.lockMaxDailyLossUsd}` : 'tanpa rem harian'}`,
    );
    this.timer = setInterval(() => {
      try {
        this.tick();
      } catch (e) {
        this.log.debug(`kunci profit: ${e.message}`);
      }
    }, 1000);
    this.timer.unref?.();
  }

  stop() {
    clearInterval(this.timer);
  }

  /** Uji coba tidak boleh mengganggu: bila ada yang salah, dicatat sekali lalu Kunci Profit tetap jalan. */
  withTrial(fn) {
    if (!this.trial) return null;
    try {
      return fn(this.trial);
    } catch (e) {
      if (!this.trialError) this.log.warn(`[UJI] kesalahan di uji coba strategi: ${e.message}`);
      this.trialError = e.message;
      return null;
    }
  }

  tag(entry, left) {
    return `[KUNCI] [${entry.asset}${left === undefined ? '' : ` ${Math.round(left)}s`}]`;
  }

  /** Bahan hitungan harga wajar dari data per detik real-time, atau null bila ada data yang belum lengkap. */
  inputs(entry, now, strike) {
    const c = this.prices.cache?.get(entry.asset);
    if (!c || now - c.at > 15_000) Promise.resolve(this.prices.series(entry.asset)).catch(() => {}); // segarkan di latar belakang
    if (!c || now - c.at > 60_000) return null;
    const sec = Math.floor(now / 1000) * 1000;
    const avgSeconds = resolverInfo(entry.market).averagingSeconds || 60;
    const from = Math.min(entry.window.endMs - avgSeconds * 1000, sec - 2000);
    const closes = this.prices.liveSeries(entry.asset, from, sec);
    if (!closes?.length) return null;
    const known = Math.max(0, Math.round((sec - (entry.window.endMs - avgSeconds * 1000)) / 1000));
    const inWindow = known ? closes.slice(-known) : [];
    return {
      spot: closes.at(-1),
      threshold: strike.value,
      secondsLeft: (entry.window.endMs - now) / 1000,
      avgSeconds,
      knownSum: inWindow.reduce((a, b) => a + b, 0),
      knownCount: inWindow.length,
      sigma: estimateVolatility(c.data.series),
      drift: estimateDrift(c.data.series, { lookbackSec: 300 }),
    };
  }

  /**
   * Harga acuan resmi: dari bot bila sudah ada, selain itu diambil sendiri (paling sering tiap 12 detik).
   * Disimpan di st, TIDAK ditulis ke entry: data market milik bot hanya dibaca, jadi strategi lain tidak terpengaruh.
   */
  ensureStrike(st, entry, now) {
    if (st.strike) return st.strike;
    const s = entry.strike?.final ? entry.strike : extractStrike(st.market ?? entry.market);
    if (s?.final) return (st.strike = s);
    if (now - st.strikeAt >= 12_000 && now - entry.window.startMs > 12_000) {
      st.strikeAt = now;
      Promise.resolve(this.api.market(entry.market.id))
        .then((res) => {
          const mk = res?.market ?? res;
          if (mk?.id === entry.market.id) st.market = { ...entry.market, ...mk };
        })
        .catch(() => {});
    }
    return null;
  }

  tick() {
    const now = this.now();
    const c = this.cfg;
    for (const [id, st] of this.rounds) if (now - st.entry.window.endMs > 3 * 3600_000) this.rounds.delete(id);
    for (const entry of this.entries()) {
      const left = (entry.window.endMs - now) / 1000;
      if (entry.durationSec !== 300 || !c.lockAssets.includes(entry.asset) || left > c.lockMaxSec + 40 || now < entry.window.startMs) continue;
      const id = entry.market.id;
      if (left <= 1) {
        if (this.book.isTracked(id)) this.book.untrack(id);
        continue;
      }
      let st = this.rounds.get(id);
      if (!st) {
        const feeRate = c.feeRate ?? marketTakerFee(entry.market);
        st = { entry, round: new LockRound(c, feeRate), strikeAt: 0, trial: this.withTrial((t) => t.open(left, feeRate)) };
        this.rounds.set(id, st);
        this.book.track(id, { upId: entry.sides?.up?.engineId ?? 'out_0', downId: entry.sides?.down?.engineId ?? 'out_1' });
      }
      const strike = this.ensureStrike(st, entry, now);
      const top = this.book.top(id);
      const args = strike ? this.inputs(entry, now, strike) : null;
      const p = args ? lockProb(args) : null;
      if (!top || p === null) {
        if (left <= c.lockMaxSec && !st.round.spent) st.round.skip('data');
        continue;
      }
      st.view = { p, up: top.up.bestAsk, dn: top.down.bestAsk };
      const q = { t: now, left, ...st.view, depth: (side, price) => this.book.depth(id, side, price) };
      const events = st.round.step({ ...q, budget: this.budget(now) });
      for (const e of events) this.announce(entry, left, e);
      const waiting = st.trial && this.withTrial((t) => t.step(st.trial, { ...q, ...t.probs(args) }));
      if ((st.round.pending || waiting) && this.timer) setTimeout(() => this.recheck(id), RECHECK_MS).unref?.();
    }
  }

  /** Order simulasi yang baru dikirim: dinilai dengan order book sesaat kemudian. Order book terputus = tidak terisi. */
  recheck(id) {
    const st = this.rounds.get(id);
    if (!st) return;
    const now = this.now();
    const left = (st.entry.window.endMs - now) / 1000;
    const top = this.book.top(id);
    const q = { t: now, left, p: st.view.p, up: top?.up.bestAsk ?? null, dn: top?.down.bestAsk ?? null, depth: (side, price) => this.book.depth(id, side, price) };
    if (st.round.pending) for (const e of st.round.settlePending(q)) this.announce(st.entry, left, e);
    if (st.trial) this.withTrial((t) => t.recheck(st.trial, q));
  }

  /** Sisa modal sebelum rem rugi harian: hasil hari ini dikurangi kemungkinan rugi posisi yang masih terbuka. 0 = tanpa rem. */
  budget(now) {
    if (!(this.cfg.lockMaxDailyLossUsd > 0)) return Infinity;
    let b = this.cfg.lockMaxDailyLossUsd + this.sum(now).today.pnl;
    for (const { round } of this.rounds.values()) if (round.spent > 0) b += Math.min(0, round.worst());
    return b;
  }

  announce(entry, left, e) {
    const tag = this.tag(entry, left);
    const S = e.side?.toUpperCase();
    if (e.type === 'miss') this.log.info(`${tag} penjual ${S} @ ${e.price.toFixed(2)} sudah hilang saat dicek ulang: tidak terisi`);
    else if (e.type === 'locked') this.log.info(`${tag} 🔒 TERKUNCI: ${e.profit >= 0 ? 'untung' : 'rugi'} ${usd(e.profit)} apa pun hasil round ini (simulasi)`);
    else if (e.leg === 1) this.log.info(`${tag} kaki 1: ${S} ${e.qty} @ ${e.price.toFixed(2)} | harga wajar ${e.p.toFixed(2)}, untung harapan ${(e.edge * 100).toFixed(1)}¢, bot lebih cepat (skor ${e.lead.toFixed(2)}) (simulasi)`);
    else this.log.info(`${tag} ${e.leg === 2 ? 'kaki 2 (pengunci)' : 'kunci langsung'}: ${S} ${e.qty} @ ${e.price.toFixed(2)} | harga wajar ${e.p.toFixed(2)} (simulasi)`);
  }

  /** Dipanggil bot saat hasil round sudah diketahui. outcomeUp null = market dibatalkan (tidak dihitung). */
  settle(entry, outcomeUp) {
    const st = this.rounds.get(entry.market.id);
    if (!st) return;
    this.rounds.delete(entry.market.id);
    if (this.book.isTracked(entry.market.id)) this.book.untrack(entry.market.id);
    if (outcomeUp === null) return;
    if (st.trial) this.withTrial((t) => t.settle(st.trial, entry, outcomeUp));
    const { round } = st;
    const lead = round.lead();
    const rec = {
      kind: 'lock',
      paper: true,
      marketId: entry.market.id,
      asset: entry.asset,
      endMs: entry.window.endMs,
      outcomeUp,
      legs: round.legs,
      locked: round.locked,
      pnl: round.legs.length ? Math.round(round.pnl(outcomeUp) * 1e4) / 1e4 : null,
      missed: round.missed,
      lead: lead === null ? null : Math.round(lead * 1e3) / 1e3,
      maxEdge: round.maxEdge === null ? null : Math.round(round.maxEdge * 1e3) / 1e3,
      reasons: round.reasons,
    };
    this.log.journal(rec);
    this.remember(rec);
    if (rec.legs.length) {
      const { total } = this.sum(this.now());
      this.log.info(`${this.tag(entry)} selesai ${outcomeUp ? 'UP' : 'DOWN'}: ${rec.locked ? 'terkunci' : 'tidak sempat terkunci'} ${usd(rec.pnl)} | total ${usd(total.pnl)} dari ${total.n} round (simulasi)`);
    }
  }

  sum(now = this.now()) {
    const day = Math.floor(now / DAY) * DAY;
    return { total: lockStats(this.results), today: lockStats(this.results.filter((r) => r.endMs >= day)) };
  }

  /** Data kartu "Kunci Profit" di dashboard. */
  status() {
    const now = this.now();
    const since = now - DAY;
    const why = {};
    for (const [t, code] of this.skips) if (t >= since) why[code] = (why[code] ?? 0) + 1;
    const c = this.cfg;
    const open = [...this.rounds.values()].filter((s) => s.round.spent > 0);
    return {
      ...this.sum(now),
      openUsd: open.reduce((a, s) => a + s.round.spent, 0), // uang simulasi yang sedang terpasang
      open: open.map(({ entry: e, round: r }) => ({ marketId: e.market.id, asset: e.asset, endMs: e.window.endMs, legs: r.legs, locked: r.locked, worst: r.worst() })),
      usd: c.lockUsd,
      maxRoundUsd: lockMaxRoundUsd(c),
      maxDailyLossUsd: c.lockMaxDailyLossUsd,
      targetUsd: c.lockTargetUsd ?? 0,
      assets: c.lockAssets,
      book: !!this.book.connected,
      trial: this.withTrial((t) => t.status()),
      skipped: Object.entries(why).sort((a, b) => b[1] - a[1]).map(([code, n]) => ({ n, text: LOCK_REASONS[code] ?? code })),
      markets: [...this.rounds.values()]
        .filter((s) => s.entry.window.endMs > now)
        .map((s) => ({ asset: s.entry.asset, left: Math.round((s.entry.window.endMs - now) / 1000), ...s.view, lead: s.round.lead(), state: s.round.locked ? `🔒 terkunci ${usd(s.round.worst())}` : s.round.state, legs: s.round.legs })),
      recent: this.results.slice(-HISTORY_ROWS).reverse().map(({ marketId, endMs, asset, legs, locked, pnl, outcomeUp }) => ({ marketId, endMs, asset, legs, locked, pnl, outcomeUp })),
    };
  }
}

export function lockStats(list) {
  const s = { n: list.length, wins: 0, locked: 0, pnl: 0, lockedPnl: 0, openPnl: 0, cost: 0 };
  for (const r of list) {
    s.pnl += r.pnl;
    if (r.pnl > 0) s.wins++;
    if (r.locked) {
      s.locked++;
      s.lockedPnl += r.pnl;
    } else s.openPnl += r.pnl;
    for (const l of r.legs) s.cost += l.cost;
  }
  return s;
}

// ------------------------------------------------------------------ laporan `kunci`

export function collectLock(accounts, sinceMs) {
  const out = { results: [], skips: [], missed: 0, leads: [] };
  for (const a of accounts) {
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r.kind !== 'lock' || !(r.endMs >= sinceMs)) return;
      out.missed += r.missed ?? 0;
      if (Number.isFinite(r.lead)) out.leads.push(r.lead);
      if (r.legs?.length) out.results.push({ ...r, account: a.name });
      else out.skips.push(Object.entries(r.reasons ?? {}).sort((x, y) => y[1] - x[1])[0]?.[0] ?? 'data');
    });
  }
  out.results.sort((x, y) => x.endMs - y.endMs);
  return out;
}

const wib = (ms) => new Date(ms + 7 * 3600_000).toISOString().replace('T', ' ').slice(5, 16);

export function formatLock({ results, skips, missed, leads }, days, minLead = 0.2) {
  const L = [`KUNCI PROFIT ${days} hari terakhir — SELALU SIMULASI, bukan uang asli`, ''];
  const rounds = results.length + skips.length;
  if (!rounds) return [...L, 'Belum ada round yang tercatat. Pastikan LOCK_ENABLED=true, lalu tunggu minimal satu round 5 menit selesai.'].join('\n');
  const line = (name, s) => `${name.padEnd(22)} ${String(s.n).padStart(4)} round · untung ${String(s.n ? Math.round((s.wins / s.n) * 100) : 0).padStart(3)}% · terkunci ${String(s.n ? Math.round((s.locked / s.n) * 100) : 0).padStart(3)}% · ${usd(s.pnl)}`;
  const t = lockStats(results);
  L.push(line('Semua', t));
  if (t.n) {
    L.push(`  yang terkunci          ${String(t.locked).padStart(4)} round · ${usd(t.lockedPnl)}`);
    L.push(`  tidak sempat terkunci  ${String(t.n - t.locked).padStart(4)} round · ${usd(t.openPnl)}`);
    L.push(`  modal terpakai $${t.cost.toFixed(2)} (rata-rata $${(t.cost / t.n).toFixed(2)} per round) · ROI ${((t.pnl / t.cost) * 100).toFixed(1)}%`, '');
    for (const a of [...new Set(results.map((r) => r.asset))].sort()) L.push(line(a, lockStats(results.filter((r) => r.asset === a))));
    L.push('');
  }
  if (missed) L.push(`Order yang penjualnya sudah hilang saat dicek ulang: ${missed} (tidak dihitung)`);
  if (leads.length) {
    const fast = leads.filter((x) => x < 0).length;
    const late = leads.filter((x) => x >= minLead).length;
    L.push(`Siapa lebih cepat (${leads.length} round): bot ${Math.round((late / leads.length) * 100)}% · pasar ${Math.round((fast / leads.length) * 100)}% · tidak jelas ${Math.round(((leads.length - fast - late) / leads.length) * 100)}%`);
  }
  if (skips.length) {
    const why = {};
    for (const s of skips) why[s] = (why[s] ?? 0) + 1;
    L.push('', `Tidak membeli di ${skips.length} dari ${rounds} round, alasan utama:`);
    for (const [code, n] of Object.entries(why).sort((a, b) => b[1] - a[1])) L.push(`  ${String(n).padStart(4)}× ${LOCK_REASONS[code] ?? code}`);
  }
  if (t.n) {
    L.push('', '10 round terakhir yang dibeli (WIB):');
    for (const r of results.slice(-10)) L.push(`  ${wib(r.endMs)} ${r.asset.padEnd(3)} ${r.legs.map((l) => `${l.side.toUpperCase()} ${l.qty} @ ${l.price.toFixed(2)}`).join(' + ')} ${r.locked ? '🔒' : '— tidak terkunci'} ${usd(r.pnl)}`);
  }
  L.push('');
  if (t.n < 100) L.push(`Kesimpulan: BELUM ADA. Baru ${t.n} round yang dibeli; tunggu minimal 100 sebelum menilai.`);
  else {
    const m = t.pnl / t.n;
    const se = Math.sqrt(results.reduce((a, r) => a + (r.pnl - m) ** 2, 0) / (t.n - 1) / t.n);
    L.push(
      m - 2 * se > 0
        ? `Kesimpulan: untung ${usd(m)} per round dan cukup konsisten (batas bawah ${usd(m - 2 * se)}). Layak dibahas untuk uji uang asli yang sangat kecil.`
        : m + 2 * se < 0
          ? `Kesimpulan: TERBUKTI RUGI (${usd(m)} per round). Jangan dipakai dengan uang asli.`
          : `Kesimpulan: belum terbukti (rata-rata ${usd(m)} per round, tapi masih bisa karena kebetulan).`,
    );
  }
  return L.join('\n');
}
