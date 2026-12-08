// Pemindai arbitrase UP + DOWN (hanya membaca, tidak membeli apa pun).
//
// Ide: beli 1 UP + 1 DOWN di market yang sama. Salah satu pasti menang dan dibayar $1, jadi bila
// total harga keduanya (plus fee) di bawah $1, untungnya pasti, ke mana pun harga bergerak.
// Pemindai ini mengikuti order book SEMUA market Up/Down lewat WebSocket gateway (tanpa memakai
// jatah request REST bot) dan mencatat setiap saat total harga beli termurah UP + DOWN < batas
// (default 0.96): berapa set yang tersedia, untung setelah fee, berapa lama peluang bertahan,
// dan apakah peluang masih ada setelah snapshot ulang (bukan data basi).
import fs from 'node:fs';
import path from 'node:path';
import { discoverMarkets, durationLabel, marketTakerFee } from './markets.js';
import { LiveBook } from './livebook.js';
import { feeFor } from './strategy.js';

const cents = (x) => Math.round(x * 100) / 100;

/**
 * Berapa set (1 UP + 1 DOWN) yang bisa dibeli sekarang dengan total harga per set < maxSum.
 * Tangga harga = semua level beli termurah dulu (lihat MarketBook.buyLadder). Fee dihitung per kaki.
 */
export function completeSets(up, down, { maxSum = 0.96, feeRate = 0, feeModel = 'official', maxSets = Infinity } = {}) {
  const bestUp = up[0]?.price ?? null;
  const bestDown = down[0]?.price ?? null;
  const bestSum = bestUp !== null && bestDown !== null ? cents(bestUp + bestDown) : null;
  let i = 0;
  let j = 0;
  let ru = up[0]?.qty ?? 0;
  let rd = down[0]?.qty ?? 0;
  let sets = 0;
  let cost = 0;
  let fee = 0;
  let cross = false;
  while (i < up.length && j < down.length && sets < maxSets) {
    const a = up[i].price;
    const b = down[j].price;
    if (cents(a + b) >= maxSum - 1e-9) break;
    const q = Math.min(ru, rd, maxSets - sets);
    sets += q;
    cost += q * (a + b);
    fee += q * (feeFor(a, feeRate, feeModel) + feeFor(b, feeRate, feeModel));
    cross ||= !!(up[i].cross || down[j].cross);
    ru -= q;
    rd -= q;
    if (ru <= 1e-9) ru = up[++i]?.qty ?? 0;
    if (rd <= 1e-9) rd = down[++j]?.qty ?? 0;
  }
  return { sets, cost, fee, profit: sets - cost - fee, bestUp, bestDown, bestSum, cross };
}

export class ArbScanner {
  /**
   * @param {{api:any, cfg:any, log?:any, maxSum?:number, file?:string|null, out?:(s:string)=>void, now?:()=>number,
   *          liveBook?:any, discoverMs?:number, mergeMs?:number, progressMs?:number}} o
   */
  constructor({ api, cfg, log = null, maxSum = 0.96, file = null, out = console.log, now = () => Date.now(), liveBook = null, discoverMs = 60_000, mergeMs = 2000, progressMs = 15 * 60_000 }) {
    Object.assign(this, { api, cfg, log, maxSum, file, out, now, discoverMs, mergeMs, progressMs });
    this.liveBook = liveBook ?? new LiveBook({ log, onChange: (id, kind) => this.check(id, kind) });
    this.markets = new Map();
    this.rows = [];
    this.startedAt = now();
    this.stopper = null;
    if (file) fs.mkdirSync(path.dirname(file), { recursive: true });
  }

  write(row) {
    const r = { ts: new Date(this.now()).toISOString(), ...row };
    this.rows.push(r);
    if (this.file) fs.appendFileSync(this.file, JSON.stringify(r) + '\n');
  }

  /** Mulai mengikuti satu market (dari hasil discoverMarkets). */
  add(a) {
    const id = a.market.id;
    if (this.markets.has(id)) return;
    const m = {
      id,
      asset: a.asset,
      durationSec: a.durationSec,
      name: `${a.asset} ${durationLabel(a.durationSec)}`,
      startMs: a.window.startMs,
      endMs: a.window.endMs,
      feeRate: this.cfg.feeRate ?? marketTakerFee(a.market),
      upId: a.sides?.up?.engineId ?? 'out_0',
      downId: a.sides?.down?.engineId ?? 'out_1',
      minSum: null,
      minSumLeft: null,
      seen: false,
      episodes: 0,
      episode: null,
    };
    this.markets.set(id, m);
    this.liveBook.track(id, { upId: m.upId, downId: m.downId });
  }

  async discover() {
    const { accepted } = await discoverMarkets(this.api, this.cfg);
    const now = this.now();
    for (const a of accepted) if (a.window.endMs > now) this.add(a);
  }

  /** Dipanggil setiap order book satu market berubah. */
  check(id, kind = 'update') {
    if (kind !== 'update' && kind !== 'snapshot') return;
    const m = this.markets.get(id);
    const lm = this.liveBook.markets?.get(id);
    if (!m || !lm?.ready) return;
    const now = this.now();
    const left = (m.endMs - now) / 1000;
    if (left <= 0) return;
    const up = lm.book.buyLadder(m.upId, m.downId);
    const down = lm.book.buyLadder(m.downId, m.upId);
    const r = completeSets(up, down, { maxSum: this.maxSum, feeRate: m.feeRate, feeModel: this.cfg.feeModel ?? 'official' });
    if (r.bestSum !== null) {
      m.seen = true;
      if (m.minSum === null || r.bestSum < m.minSum) {
        m.minSum = r.bestSum;
        m.minSumLeft = Math.round(left);
      }
    }
    const e = m.episode;
    if (r.sets > 0) {
      if (!e) {
        m.episode = { startAt: now, leftAtStart: Math.round(left), bestSum: r.bestSum, bestUp: r.bestUp, bestDown: r.bestDown, maxSets: r.sets, maxCost: r.cost, maxProfit: r.profit, cross: r.cross, confirmed: false, goneAt: null };
        this.liveBook.refresh?.(id); // minta snapshot ulang: pastikan bukan data basi
        this.out(
          `💰 PELUANG ${m.name} sisa ${Math.round(left)} dtk: UP ${r.bestUp.toFixed(2)} + DOWN ${r.bestDown.toFixed(2)} = ${r.bestSum.toFixed(2)}` +
            ` → ${fmtQty(r.sets)} set, modal $${r.cost.toFixed(2)}, untung ~$${r.profit.toFixed(2)} setelah fee`,
        );
      } else {
        e.goneAt = null;
        if (r.bestSum < e.bestSum) Object.assign(e, { bestSum: r.bestSum, bestUp: r.bestUp, bestDown: r.bestDown });
        if (r.profit > e.maxProfit) Object.assign(e, { maxSets: r.sets, maxCost: r.cost, maxProfit: r.profit });
        e.cross ||= r.cross;
        if (kind === 'snapshot') e.confirmed = true;
      }
    } else if (e && e.goneAt === null) {
      e.goneAt = now;
    }
  }

  endEpisode(m, endAt) {
    const e = m.episode;
    if (!e) return;
    m.episode = null;
    m.episodes++;
    const durationMs = Math.max(0, (e.goneAt ?? endAt) - e.startAt);
    this.write({ kind: 'arb-episode', marketId: m.id, name: m.name, asset: m.asset, durationSec: m.durationSec, endMs: m.endMs, maxSum: this.maxSum, ...e, goneAt: undefined, durationMs });
    this.out(`   ${m.name}: peluang selesai, bertahan ${(durationMs / 1000).toFixed(1)} dtk, total terendah ${e.bestSum.toFixed(2)}, maks ${fmtQty(e.maxSets)} set${e.confirmed ? ' (terkonfirmasi snapshot ulang)' : ''}`);
  }

  /** Tiap detik: tutup peluang yang sudah hilang, lepaskan market yang sudah selesai. */
  housekeep() {
    const now = this.now();
    for (const m of this.markets.values()) {
      const e = m.episode;
      if (e && e.goneAt !== null && now - e.goneAt >= this.mergeMs) this.endEpisode(m, now);
      if (now >= m.endMs + 5000) this.finishMarket(m);
    }
  }

  finishMarket(m) {
    if (m.episode) this.endEpisode(m, Math.min(this.now(), m.endMs));
    this.write({ kind: 'arb-market', marketId: m.id, name: m.name, asset: m.asset, durationSec: m.durationSec, endMs: m.endMs, seen: m.seen, minSum: m.minSum, minSumLeft: m.minSumLeft, episodes: m.episodes });
    this.markets.delete(m.id);
    this.liveBook.untrack?.(m.id);
  }

  progress() {
    const s = summarizeArb(this.rows, { maxSum: this.maxSum, from: this.startedAt, to: this.now() });
    const low = s.lowest ? `, total terendah ${s.lowest.minSum.toFixed(2)} (${s.lowest.name})` : '';
    this.out(`[arbitrase] ${(s.hours).toFixed(1)} jam: ${s.markets} market selesai, ${s.episodes.length} peluang < ${this.maxSum.toFixed(2)}${low}`);
  }

  stop() {
    this.stopRequested = true;
    this.stopper?.();
  }

  /** Jalankan selama durationMs (atau sampai stop()), lalu kembalikan ringkasan. */
  async run(durationMs) {
    this.startedAt = this.now();
    this.write({ kind: 'arb-start', at: this.startedAt, maxSum: this.maxSum });
    this.liveBook.start();
    await this.discover().catch((e) => this.log?.warn?.(`Gagal mencari market: ${e.message}`));
    this.out(`Memantau ${this.markets.size} market (order book langsung). Peluang dicatat ke ${this.file ?? '(memori)'}`);
    const timers = [
      setInterval(() => this.discover().catch((e) => this.log?.warn?.(`Gagal mencari market: ${e.message}`)), this.discoverMs),
      setInterval(() => this.housekeep(), 1000),
      setInterval(() => this.progress(), this.progressMs),
    ];
    await new Promise((resolve) => {
      if (this.stopRequested) return resolve();
      const t = setTimeout(resolve, durationMs);
      this.stopper = () => {
        clearTimeout(t);
        resolve();
      };
    });
    timers.forEach(clearInterval);
    for (const m of [...this.markets.values()]) if (m.episode) this.endEpisode(m, this.now());
    this.write({ kind: 'arb-stop', at: this.now() });
    this.liveBook.stop();
    return summarizeArb(this.rows, { maxSum: this.maxSum });
  }
}

const fmtQty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : q.toFixed(2));
const wib = (ms, sec = true) => new Date(ms + 7 * 3600_000).toISOString().slice(11, sec ? 19 : 16);
const wibDay = (ms) => new Date(ms + 7 * 3600_000).toISOString().slice(5, 10).split('-').reverse().join('/');

/** Ringkasan dari baris rekaman (arbitrase.jsonl atau memori). */
export function summarizeArb(rows, { maxSum = null, from = null, to = null } = {}) {
  const starts = rows.filter((r) => r.kind === 'arb-start');
  // Jam pantau: jumlahkan tiap sesi (start sampai baris terakhir sebelum start berikutnya)
  let ms = 0;
  let cur = null;
  let last = null;
  for (const r of rows) {
    const t = Date.parse(r.ts);
    if (r.kind === 'arb-start') {
      if (cur !== null) ms += last - cur;
      cur = r.at ?? t;
    }
    last = t;
  }
  if (cur !== null) ms += (to ?? last) - (from ?? cur);
  const markets = rows.filter((r) => r.kind === 'arb-market');
  const seen = markets.filter((r) => r.seen && r.minSum !== null);
  const limit = maxSum ?? starts.at(-1)?.maxSum ?? 0.96;
  const buckets = { below: 0, near: 0, one: 0, above: 0, empty: markets.length - seen.length };
  for (const r of seen) {
    if (r.minSum < limit - 1e-9) buckets.below++;
    else if (r.minSum < 1 - 1e-9) buckets.near++;
    else if (r.minSum < 1 + 1e-9) buckets.one++;
    else buckets.above++;
  }
  const lowest = seen.reduce((b, r) => (!b || r.minSum < b.minSum ? r : b), null);
  const episodes = rows.filter((r) => r.kind === 'arb-episode').sort((a, b) => b.startAt - a.startAt);
  const byMarket = new Set(episodes.map((e) => e.marketId));
  return {
    maxSum: limit,
    hours: Math.max(0, ms) / 3600_000,
    markets: markets.length,
    buckets,
    lowest,
    episodes,
    marketsWithArb: byMarket.size,
    confirmed: episodes.filter((e) => e.confirmed).length,
    lasting: episodes.filter((e) => e.durationMs >= 1000).length,
    profitUpper: episodes.reduce((s, e) => s + (e.maxProfit ?? 0), 0),
  };
}

export function formatArb(s, { limit = 20 } = {}) {
  const L = [];
  const b = s.maxSum.toFixed(2);
  L.push(`ARBITRASE UP + DOWN · total harga beli < $${b} (hanya membaca)`);
  const lama = s.hours < 1 ? `${Math.round(s.hours * 60)} menit` : `${s.hours.toFixed(1)} jam`;
  L.push(`Dipantau ${lama} · ${s.markets} market selesai`);
  L.push('');
  if (!s.episodes.length && !s.markets) {
    L.push('HASIL: belum ada market yang selesai dipantau, jadi belum bisa disimpulkan.');
    L.push('  Jalankan lebih lama (market 5 menit butuh >= 6 menit) dan pastikan koneksi ke Unhedged lancar.');
    return L.join('\n');
  }
  if (!s.episodes.length) {
    L.push(`HASIL: TIDAK ADA peluang di bawah $${b}.`);
  } else {
    L.push(`HASIL: ADA ${s.episodes.length} peluang di ${s.marketsWithArb} market.`);
    L.push(`  ${s.confirmed} masih ada setelah snapshot ulang (bukan data basi) · ${s.lasting} bertahan >= 1 detik`);
    L.push(`  Untung bila SEMUA peluang terbeli penuh: $${s.profitUpper.toFixed(2)} (batas atas: pembeli lain bisa lebih cepat)`);
  }
  L.push('');
  L.push('Total harga termurah UP + DOWN per market (paling rendah selama market dibuka):');
  const row = (k, v) => L.push(`  ${k.padEnd(18)} ${v} market`);
  row(`di bawah ${b}`, s.buckets.below);
  row(`${b} – 0.99`, s.buckets.near);
  row('tepat 1.00', s.buckets.one);
  row('di atas 1.00', s.buckets.above);
  if (s.buckets.empty) L.push(`  salah satu sisi tanpa penjual sepanjang waktu: ${s.buckets.empty} market`);
  if (s.lowest) L.push(`  terendah: ${s.lowest.minSum.toFixed(2)} · ${s.lowest.name} tutup ${wibDay(s.lowest.endMs)} ${wib(s.lowest.endMs, false)} WIB, sisa ${s.lowest.minSumLeft} dtk`);
  if (s.episodes.length) {
    L.push('');
    L.push(`Peluang terbaru (maks ${limit}):`);
    for (const e of s.episodes.slice(0, limit)) {
      L.push(
        `  ${wibDay(e.startAt)} ${wib(e.startAt)} WIB  ${e.name.padEnd(10)} sisa ${String(e.leftAtStart).padStart(4)} dtk  ` +
          `UP ${e.bestUp.toFixed(2)} + DOWN ${e.bestDown.toFixed(2)} = ${e.bestSum.toFixed(2)}  maks ${fmtQty(e.maxSets)} set  ` +
          `untung ~$${e.maxProfit.toFixed(2)}  ${(e.durationMs / 1000).toFixed(1)} dtk${e.confirmed ? ' ✔' : ''}${e.cross ? ' (silang)' : ''}`,
      );
    }
    L.push('  ✔ = masih ada setelah snapshot ulang · (silang) = salah satu kaki lewat order beli sisi lawan');
  }
  return L.join('\n');
}

export function loadArbRows(file) {
  if (!fs.existsSync(file)) return [];
  const rows = [];
  for (const line of fs.readFileSync(file, 'utf8').split('\n')) {
    if (!line.trim()) continue;
    try {
      rows.push(JSON.parse(line));
    } catch {
      /* baris rusak dilewati */
    }
  }
  return rows;
}
