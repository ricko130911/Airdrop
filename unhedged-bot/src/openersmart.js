// PEMBUKA PINTAR: taruhan pembuka dinaikkan HANYA di kelompok (aset × rentang harga beli) yang terbukti
// untung secara statistik, memakai hasil 7 hari terakhir gabungan semua akun. Kelompok yang belum terbukti
// tetap memakai OPENER_USD. Opsional (OPENER_SMART=true), default mati.
import path from 'node:path';
import { JournalTail } from './summary.js';
import { openerCollector } from './openerreport.js';
import { openerBucket } from './analytics.js';

const DAY = 86_400_000;
export const groupKey = (asset, price) => `${asset} ${openerBucket(price)}`;

/**
 * Statistik per kelompok. r = untung/rugi per $1 modal setiap posisi.
 * lcb = rata-rata r dikurangi satu standard error: perkiraan ROI yang "masih aman" (tidak terlalu optimis).
 */
export function groupStats(trades) {
  const acc = new Map();
  for (const t of trades) {
    if (!(t.cost > 0)) continue;
    const k = groupKey(t.asset, t.price);
    const g = acc.get(k) ?? { n: 0, wins: 0, pnl: 0, cost: 0, rs: [] };
    g.n++;
    if (t.won) g.wins++;
    g.pnl += t.pnl;
    g.cost += t.cost;
    g.rs.push(t.pnl / t.cost);
    acc.set(k, g);
  }
  const out = new Map();
  for (const [k, g] of acc) {
    const mean = g.rs.reduce((a, b) => a + b, 0) / g.n;
    const sd = g.n > 1 ? Math.sqrt(g.rs.reduce((a, r) => a + (r - mean) ** 2, 0) / (g.n - 1)) : Infinity;
    const lcb = mean - sd / Math.sqrt(g.n);
    out.set(k, { n: g.n, wins: g.wins, pnl: g.pnl, cost: g.cost, roi: g.pnl / g.cost, mean, sd, lcb });
  }
  return out;
}

/** Skala 0..1: 0 = taruhan biasa, 1 = taruhan maksimal (OPENER_SMART_MAX_USD). */
export function smartScale(s, { minN = 30, fullRoi = 0.08 } = {}) {
  if (!s || s.n < minN) return { scale: 0, reason: `data ${s?.n ?? 0}/${minN} posisi` };
  if (!(s.lcb > 0)) return { scale: 0, reason: `belum terbukti (ROI ${(s.roi * 100).toFixed(1)}%)` };
  const scale = Math.min(1, s.lcb / fullRoi);
  return { scale, reason: `terbukti: ${s.wins}/${s.n} menang, ROI ${(s.roi * 100).toFixed(1)}% (aman ${(s.lcb * 100).toFixed(1)}%)` };
}

/** Modal pembuka untuk skala tertentu. */
export const smartUsd = (base, max, scale) => base + Math.max(0, max - base) * Math.max(0, Math.min(1, scale));

/**
 * Perkiraan hasil bila pembuka pintar sudah aktif di posisi-posisi ini (dihitung dari data yang sama,
 * jadi OPTIMIS; jumlah penjual di order book juga bisa membatasi).
 */
export function simulateSmart(trades, stats, { base, max, minN, fullRoi }) {
  let pnl = 0;
  for (const t of trades) {
    const { scale } = smartScale(stats.get(groupKey(t.asset, t.price)), { minN, fullRoi });
    if (!(t.qty > 0)) continue;
    const qty = Math.max(t.qty, Math.floor(smartUsd(base, max, scale) / Math.max(0.01, t.price)));
    pnl += (t.pnl / t.qty) * qty; // untung/rugi per saham x jumlah saham dengan taruhan pintar
  }
  return pnl;
}

/** Hasil pembuka gabungan semua akun, dibaca bertahap dari log (hanya baris baru setelah pemuatan awal). */
export class OpenerSmart {
  constructor({ accounts, days = 7, minN = 30, fullRoi = 0.08, strategy = 'opener' }) {
    this.days = days;
    this.minN = minN;
    this.fullRoi = fullRoi;
    this.sources = accounts.map((a) => ({ name: a.name, tail: new JournalTail(path.join(a.logDir, 'decisions.jsonl'), { fromStart: true }), col: openerCollector(a.name, strategy) }));
    this.stats = new Map();
    this.count = 0;
    this.at = 0;
  }

  refresh(now = Date.now()) {
    const since = now - this.days * DAY;
    const trades = [];
    for (const s of this.sources) {
      for (let i = 0; i < 10_000; i++) {
        const recs = s.tail.read();
        if (!recs.length) break;
        for (const r of recs) s.col.add(r);
      }
      s.col.prune(since);
      trades.push(...s.col.trades(since));
    }
    this.stats = groupStats(trades);
    this.count = trades.length;
    this.at = now;
    return this;
  }

  verdict(asset, price) {
    const key = groupKey(asset, price);
    const s = this.stats.get(key) ?? null;
    return { key, stats: s, ...smartScale(s, { minN: this.minN, fullRoi: this.fullRoi }) };
  }

  /** Kelompok yang sedang dinaikkan, untuk log & dashboard. */
  proven() {
    return [...this.stats.entries()]
      .map(([key, s]) => ({ key, ...s, scale: smartScale(s, { minN: this.minN, fullRoi: this.fullRoi }).scale }))
      .filter((g) => g.scale > 0)
      .sort((a, b) => b.scale - a.scale);
  }
}

const usd = (x) => `${x < -0.005 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const pc = (x) => `${x >= 0 ? '+' : ''}${(x * 100).toFixed(1)}%`;

/** Bagian laporan `pembuka`: kelompok yang dinaikkan pembuka pintar + perkiraan untung per hari. */
export function formatSmart(trades, { enabled = false, base = 2, max = 6, minN = 30, fullRoi = 0.08, nowMs = Date.now() } = {}) {
  const stats = groupStats(trades);
  const L = [`PEMBUKA PINTAR (OPENER_SMART=${enabled ? 'true, AKTIF' : 'false, mati'}) · taruhan $${base} → maks $${max} · minimal ${minN} posisi · ROI aman ${(fullRoi * 100).toFixed(0)}% = maksimal`];
  const scaleOf = (s) => smartScale(s, { minN, fullRoi }).scale;
  const rows = [...stats.entries()].sort((a, b) => scaleOf(b[1]) - scaleOf(a[1]) || b[1].n - a[1].n);
  for (const [key, s] of rows) {
    const v = smartScale(s, { minN, fullRoi });
    const tail = v.scale > 0 ? `skala ${String(Math.round(v.scale * 100)).padStart(3)}% · taruhan $${smartUsd(base, max, v.scale).toFixed(2)}` : `taruhan biasa ($${base}): ${v.reason}`;
    L.push(`  ${key.padEnd(15)} ${String(s.n).padStart(3)} posisi · ROI ${pc(s.roi).padStart(6)} · aman ${pc(s.lcb).padStart(6)} → ${tail}`);
  }
  if (!trades.length) return L.concat('  belum ada data pembuka').join('\n');
  const days = Math.max(1, (nowMs - Math.min(...trades.map((t) => t.endMs))) / DAY);
  const now = trades.reduce((a, t) => a + t.pnl, 0);
  const sim = (m) => simulateSmart(trades, stats, { base, max: m, minN, fullRoi });
  L.push(`Perkiraan di data ${days.toFixed(1)} hari ini: sekarang ${usd(now)} (≈ ${usd(now / days)}/hari) → dengan pintar maks $${max}: ${usd(sim(max))} (≈ ${usd(sim(max) / days)}/hari)`);
  L.push(`  Maks lain: ${[6, 10, 15, 20].filter((m) => m >= base).map((m) => `$${m} ≈ ${usd(sim(m) / days)}/hari`).join(' · ')}`);
  L.push('  PERHATIAN: perkiraan ini OPTIMIS (dihitung dari data yang sama, hasil ke depan biasanya lebih kecil) dan');
  L.push('  belum memperhitungkan jumlah penjual di order book. Rugi di hari buruk juga ikut membesar.');
  return L.map((l) => l.trimEnd()).join('\n');
}
