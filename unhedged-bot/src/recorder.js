// PEREKAM pasar (hanya membaca, TIDAK membeli, tidak mengubah logika bot).
//
// Mencatat ke logs-recorder/rekaman.jsonl:
//  - k:'t'  setiap transaksi (gateway): sisa detik, harga per leg, jumlah, siapa yang mengambil inisiatif,
//           antrean order beli di harga itu, dan keyakinan model terakhir untuk market tsb
//  - k:'s'  setiap SAMPLE_MS di HORIZON detik terakhir tiap round: beli termurah (efektif) & order beli
//           tertinggi UP/DOWN beserta jumlahnya, plus keyakinan model bot (mentah & terkalibrasi) saat itu
// Laporan (`record-report`) mencocokkan rekaman dengan hasil market dari log bot untuk menghitung apakah
// menembak lebih awal / memasang order beli yang menunggu akan menguntungkan.
import fs from 'node:fs';
import path from 'node:path';
import { discoverMarkets, priceSourceOf, marketType } from './markets.js';
import { GATEWAY_URL, MarketBook, parseTrade } from './gateway.js';
import { feeFor } from './strategy.js';

const r2 = (x) => (x === null || x === undefined || !Number.isFinite(x) ? null : Math.round(x * 10000) / 10000);
const lvl = (l) => (l ? [l.price, Math.round(l.qty), l.cross ? 1 : 0] : null);

export class MarketRecorder {
  /**
   * @param {{api:any, cfg:any, bot:any, prices:any, log:any, file:string, WebSocketImpl?:any, url?:string, now?:()=>number,
   *          sampleMs?:number, horizonSec?:number, discoverMs?:number}} o
   */
  constructor({ api, cfg, bot, prices, log, file, WebSocketImpl = globalThis.WebSocket, url = GATEWAY_URL, now = () => Date.now(), sampleMs = 5000, horizonSec = 180, discoverMs = 60_000 }) {
    Object.assign(this, { api, cfg, bot, prices, log, file, WebSocketImpl, url, now, sampleMs, horizonSec, discoverMs });
    this.markets = new Map(); // id -> tracked market
    this.queue = [];
    this.nextId = 1;
    this.pending = new Map();
    this.ws = null;
    this.stopped = false;
    this.backoff = 2000;
    this.counts = { trades: 0, samples: 0 };
    fs.mkdirSync(path.dirname(file), { recursive: true });
  }

  write(obj) {
    fs.appendFileSync(this.file, JSON.stringify(obj) + '\n');
  }

  left(m) {
    return Math.round((m.endMs - this.now()) / 1000);
  }

  // ------------------------------------------------------------------ gateway
  connect() {
    if (this.stopped) return;
    const ws = new this.WebSocketImpl(this.url);
    this.ws = ws;
    ws.onopen = () => {
      this.backoff = 2000;
      this.log?.info?.(`Perekam tersambung ke gateway (${this.markets.size} market)`);
      for (const m of this.markets.values()) this.subscribe(m);
    };
    ws.onmessage = (e) => this.onMessage(e);
    ws.onerror = () => {};
    ws.onclose = (e) => {
      if (this.stopped) return;
      this.log?.warn?.(`Gateway terputus (kode ${e?.code ?? '?'}), sambung ulang dalam ${this.backoff / 1000} dtk`);
      setTimeout(() => this.connect(), this.backoff);
      this.backoff = Math.min(30_000, this.backoff * 2);
    };
  }

  send(obj, meta) {
    this.queue.push({ obj, meta });
  }

  /** Kirim antrean pelan-pelan agar tidak kena batas pesan gateway. */
  flushQueue() {
    if (!this.ws || this.ws.readyState !== 1 || !this.queue.length) return;
    const { obj, meta } = this.queue.shift();
    if (meta) this.pending.set(obj.id, meta);
    try {
      this.ws.send(JSON.stringify(obj));
    } catch {
      /* dicoba lagi saat sambung ulang */
    }
  }

  subscribe(m) {
    const sid = this.nextId++;
    this.send({ id: sid, method: 'snapshot', params: { market_id: m.id } }, { kind: 'snapshot', id: m.id });
    this.send({ id: this.nextId++, method: 'subscribe', params: { market_id: m.id, best_bid_ask: true, snapshot_update: true, trade: true } }, { kind: 'subscribe', id: m.id });
  }

  onMessage(event) {
    let msg;
    try {
      msg = JSON.parse(typeof event.data === 'string' ? event.data : String(event.data));
    } catch {
      return;
    }
    if (msg.id !== undefined && this.pending.has(msg.id)) {
      const p = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      const m = this.markets.get(p.id);
      if (p.kind === 'snapshot' && m && msg.result) m.book.loadSnapshot(msg.result, this.now());
      return;
    }
    const m = this.markets.get(msg.market_id);
    if (!m) return;
    if (msg.msg === 'snapshot_update') m.book.applyUpdate(msg, this.now());
    else if (msg.msg === 'trade') this.recordTrade(m, msg);
  }

  recordTrade(m, msg) {
    const t = parseTrade(msg);
    const legs = t.legs.map((l) => {
      const o = l.outcome === m.upId ? 'UP' : l.outcome === m.downId ? 'DOWN' : l.outcome;
      // Order beli yang sudah antre di harga itu (dari book saat transaksi diterima)
      const bids = m.book.outcomes.get(l.outcome)?.bids;
      const ahead = bids ? (bids.get(Number(l.price).toFixed(2)) ?? 0) : null;
      return { o, p: l.price, ahead };
    });
    const last = m.lastSample;
    this.write({
      k: 't',
      ts: this.now(),
      id: m.id,
      a: m.asset,
      d: m.durationSec,
      left: this.left(m),
      q: t.qty,
      taker: t.takerSide,
      legs,
      pr: last && this.now() - last.ts < 15_000 ? last.pr : null,
      pc: last && this.now() - last.ts < 15_000 ? last.pc : null,
    });
    this.counts.trades++;
  }

  // ------------------------------------------------------------------ pasar & model
  async discover() {
    try {
      const { accepted } = await discoverMarkets(this.api, this.cfg);
      for (const a of accepted) {
        this.prices?.setAssetSource?.(a.asset, priceSourceOf(a.market, a.asset));
        const ex = this.markets.get(a.market.id);
        if (ex) {
          if (!ex.entry.strike?.final) ex.entry.market = a.market; // perbarui harga acuan resmi
          continue;
        }
        if (a.window.endMs <= this.now()) continue;
        const m = {
          id: a.market.id,
          asset: a.asset,
          durationSec: a.durationSec,
          endMs: a.window.endMs,
          upId: a.sides.up.engineId ?? 'out_0',
          downId: a.sides.down.engineId ?? 'out_1',
          book: new MarketBook(),
          lastSample: null,
          entry: { market: a.market, asset: a.asset, sides: a.sides, window: a.window, durationSec: a.durationSec, type: marketType(a.market), strike: null },
        };
        this.markets.set(m.id, m);
        this.subscribe(m);
      }
      // Lupakan market yang sudah lama selesai
      for (const [id, m] of this.markets) if (this.now() - m.endMs > 10 * 60_000) this.markets.delete(id);
    } catch (e) {
      this.log?.warn?.(`Perekam: discovery gagal: ${e.message}`);
    }
  }

  async sample() {
    for (const m of this.markets.values()) {
      const left = (m.endMs - this.now()) / 1000;
      if (left <= 0 || left > this.horizonSec) continue;
      let pr = null;
      let pc = null;
      let z = null;
      let ok = null;
      try {
        const est = await this.bot.computeProbability(m.entry, left);
        if (Number.isFinite(est?.pUp)) {
          pr = est.pUp;
          pc = this.bot.learner?.calibrate ? this.bot.learner.calibrate(pr, left) : pr;
          z = Number.isFinite(est.zUp) ? est.zUp : est.zUp === Infinity ? 99 : est.zUp === -Infinity ? -99 : null;
          ok = !!est.dataOk;
        }
      } catch {
        /* model gagal: tetap catat order book */
      }
      const row = {
        k: 's',
        ts: this.now(),
        id: m.id,
        a: m.asset,
        d: m.durationSec,
        left: Math.round(left),
        pr: r2(pr),
        pc: r2(pc),
        z: r2(z),
        ok,
        up: lvl(m.book.effectiveAsk(m.upId, m.downId)),
        dn: lvl(m.book.effectiveAsk(m.downId, m.upId)),
        ub: lvl(m.book.best(m.upId, 'bid')),
        db: lvl(m.book.best(m.downId, 'bid')),
      };
      m.lastSample = { ts: row.ts, pr: row.pr, pc: row.pc };
      this.write(row);
      this.counts.samples++;
    }
  }

  /** Jalankan selama durationMs lalu berhenti. */
  async run(durationMs) {
    await this.discover();
    this.connect();
    const timers = [
      setInterval(() => this.flushQueue(), 150),
      setInterval(() => this.discover(), this.discoverMs),
      setInterval(() => {
        this.sample().catch(() => {});
      }, this.sampleMs),
      setInterval(() => this.log?.info?.(`Perekam: ${this.counts.trades} transaksi, ${this.counts.samples} sampel tercatat`), 10 * 60_000),
    ];
    await new Promise((r) => setTimeout(r, durationMs));
    this.stopped = true;
    timers.forEach(clearInterval);
    try {
      this.ws?.close();
    } catch {
      /* abaikan */
    }
    return this.counts;
  }
}

// ------------------------------------------------------------------ laporan

const BUCKETS = [
  { key: '4-45 dtk (sekarang)', min: 4, max: 45 },
  { key: '45-90 dtk', min: 45.0001, max: 90 },
  { key: '90-180 dtk', min: 90.0001, max: 180 },
];

/**
 * Analisis rekaman + hasil market.
 * @param {object[]} rows       baris rekaman (k:'s' / k:'t')
 * @param {Map<string, 0|1>} outcomes  marketId -> outcomeUp
 * @param {object} cfg          snipeMinProb, snipeMaxPrice, snipeMinPrice, snipeMinEv, snipeUsd, snipeCheapPrice, snipeCheapMinProb, feeModel
 */
export function analyzeRecording(rows, outcomes, cfg) {
  const rate = 0.05;
  const fee = (p) => feeFor(p, rate, cfg.feeModel ?? 'official');
  const byMarket = new Map();
  for (const r of rows) {
    if (!outcomes.has(r.id)) continue;
    if (!byMarket.has(r.id)) byMarket.set(r.id, { s: [], t: [] });
    byMarket.get(r.id)[r.k === 't' ? 't' : 's'].push(r);
  }

  // 1) Tembakan "taker" seperti bot, tapi di jendela waktu berbeda (tembakan pertama yang memenuhi syarat)
  const taker = BUCKETS.map((b) => ({ key: b.key, markets: 0, shots: 0, wins: 0, pnl: 0, cost: 0 }));
  // 2) Transaksi di sisi pemenang/pecundang pada harga >= 0.90
  const tradeBuckets = [...BUCKETS, { key: '>180 dtk', min: 180.0001, max: Infinity }].map((b) => ({ ...b, n: 0, qty: 0, winQty: 0, loseQty: 0 }));
  // 3) Perkiraan "order beli yang menunggu" di 0.95-0.97: penjual menjual ke order beli saat model >= syarat
  const maker = { n: 0, qty: 0, wins: 0, winQty: 0, pnl: 0, ahead: 0 };

  for (const [id, { s, t }] of byMarket) {
    const up = outcomes.get(id);
    s.sort((a, b) => a.ts - b.ts);
    taker.forEach((tk, i) => {
      const b = BUCKETS[i];
      const inWin = s.filter((x) => x.left >= b.min && x.left <= b.max);
      if (!inWin.length) return;
      tk.markets++;
      for (const x of inWin) {
        if (x.ok === false || x.pr === null || x.pc === null) continue;
        const side = x.pc >= 0.5 ? 'up' : 'down';
        const sp = (p) => (side === 'up' ? p : 1 - p);
        const prob = Math.min(sp(x.pc), sp(x.pr));
        const lv = side === 'up' ? x.up : x.dn;
        if (!lv || prob < cfg.snipeMinProb) continue;
        const [ask, qtyAvail] = lv;
        if (ask > cfg.snipeMaxPrice || ask < (cfg.snipeMinPrice ?? 0)) continue;
        if (cfg.snipeCheapPrice > 0 && ask < cfg.snipeCheapPrice && prob < (cfg.snipeCheapMinProb ?? 0.995)) continue;
        if (prob - ask - fee(ask) < cfg.snipeMinEv) continue;
        const qty = Math.max(0, Math.min(qtyAvail, Math.floor(cfg.snipeUsd / (ask + fee(ask)))));
        if (qty < 1) continue;
        const won = (side === 'up' ? 1 : 0) === up;
        tk.shots++;
        if (won) tk.wins++;
        tk.cost += qty * (ask + fee(ask));
        tk.pnl += (won ? qty : 0) - qty * (ask + fee(ask));
        break; // satu tembakan per market per jendela
      }
    });
    for (const tr of t) {
      for (const l of tr.legs ?? []) {
        if (!(l.p >= 0.9)) continue;
        const won = (l.o === 'UP' ? 1 : 0) === up;
        const tb = tradeBuckets.find((b) => tr.left >= b.min && tr.left <= b.max);
        if (tb) {
          tb.n++;
          tb.qty += tr.q ?? 0;
          if (won) tb.winQty += tr.q ?? 0;
          else tb.loseQty += tr.q ?? 0;
        }
        // Penjual menjual ke order beli (taker = ask) di 0.95-0.97 saat model yakin sisi ini
        if (tr.taker === 'ask' && (tr.legs ?? []).length === 1 && l.p >= 0.95 && l.p <= 0.97 && tr.pr !== null && tr.pc !== null) {
          const sp = (p) => (l.o === 'UP' ? p : 1 - p);
          if (Math.min(sp(tr.pr), sp(tr.pc)) >= cfg.snipeMinProb) {
            const q = Math.min(tr.q ?? 0, Math.floor(cfg.snipeUsd / (l.p + fee(l.p))));
            maker.n++;
            maker.qty += q;
            maker.ahead += l.ahead ?? 0;
            if (won) {
              maker.wins++;
              maker.winQty += q;
            }
            maker.pnl += (won ? q : 0) - q * l.p; // kasar: tanpa fee (fee maker tidak diketahui)
          }
        }
      }
    }
  }
  return { markets: byMarket.size, taker, tradeBuckets, maker };
}

export function formatReport(r) {
  const usd = (x) => `${x < 0 ? '−' : '+'}$${Math.abs(x).toFixed(2)}`;
  const pct = (a, b) => (b ? `${((a / b) * 100).toFixed(1)}%` : '-');
  const lines = [`Market terekam dengan hasil diketahui: ${r.markets}`, '', '== 1. Jika bot menembak (beli dari penjual, syarat sama) di jendela waktu berbeda =='];
  lines.push('jendela                market  tembakan  menang    PnL      ROI');
  for (const t of r.taker) {
    lines.push(`${t.key.padEnd(22)} ${String(t.markets).padStart(6)}  ${String(t.shots).padStart(8)}  ${pct(t.wins, t.shots).padStart(6)}  ${usd(t.pnl).padStart(8)}  ${pct(t.pnl, t.cost).padStart(6)}`);
  }
  lines.push('', '== 2. Transaksi di harga >= 0.90 (siapa pun pelakunya) ==', 'sisa waktu        transaksi  kontrak  di sisi MENANG  di sisi KALAH');
  for (const b of r.tradeBuckets) {
    lines.push(`${b.key.padEnd(18)} ${String(b.n).padStart(8)}  ${String(Math.round(b.qty)).padStart(7)}  ${String(Math.round(b.winQty)).padStart(14)}  ${String(Math.round(b.loseQty)).padStart(12)}`);
  }
  const m = r.maker;
  lines.push(
    '',
    '== 3. Perkiraan "order beli menunggu" 0.95-0.97 (penjual menjual ke order beli saat bot yakin) ==',
    `kesempatan: ${m.n} · kontrak (maks taruhan): ${m.qty} · menang: ${pct(m.wins, m.n)} · PnL kasar: ${usd(m.pnl)}` +
      ` · rata-rata antrean di depan: ${m.n ? Math.round(m.ahead / m.n) : 0} kontrak`,
    'Catatan: angka 3 adalah batas atas (mengabaikan antrean order lain yang terisi lebih dulu).',
  );
  return lines.join('\n');
}
