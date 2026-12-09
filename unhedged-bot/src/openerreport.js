// LAPORAN PEMBUKA: hasil strategi pembuka per aset, rentang harga beli, durasi & hari, serta
// "yakin model" dibanding menang sebenarnya. Hanya membaca log bot (semua akun).
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords, openerBucket } from './analytics.js';

const ASSETS = ['BTC', 'ETH', 'SOL', 'CC'];
const BUCKETS = ['0.50-0.70', '0.70-0.85', '0.85+'];

const DAY = 86_400_000;

/**
 * Pengumpul posisi pembuka satu akun dari catatan bot (bisa diberi catatan bertahap).
 * Memakai bagian bot sendiri (paper.own) bila market juga dibeli bot lain.
 */
export function openerCollector(account, strategy = 'opener') {
  const orders = new Map(); // marketId -> order pembuka pertama
  const mine = new Map(); // marketId -> posisi
  return {
    add(r) {
      if (r?.kind === 'order' && r.live && r.marketId && r.strategy === strategy && !r.probe) {
        if (!orders.has(r.marketId)) orders.set(r.marketId, r);
        return;
      }
      if (!isSettleRecord(r) || !r.live) return;
      const endMs = Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts);
      for (const t of tradesFromRecords([r])) {
        if (t.probe || t.strategy !== strategy) continue;
        const own = r.paper?.own?.quantity > 0 ? r.paper.own : null;
        const qty = own ? own.quantity : t.quantity;
        const cost = own ? own.cost : t.cost;
        mine.set(r.marketId, {
          account,
          marketId: r.marketId,
          asset: r.asset,
          durationSec: r.durationSec ?? t.durationSec ?? 300,
          endMs,
          won: t.won,
          qty,
          cost,
          pnl: own ? (t.won ? qty : 0) - cost : t.pnl,
          price: cost / qty,
          prob: Number.isFinite(t.prob) ? t.prob : null,
          secondsLeft: t.secondsLeft,
        });
      }
    },
    /** Posisi yang selesai sejak sinceMs, dengan harga & yakin dari order pembuka. */
    trades(sinceMs = 0) {
      const out = [];
      for (const t of mine.values()) {
        if (!(t.endMs >= sinceMs)) continue;
        const x = { ...t };
        const o = orders.get(t.marketId);
        if (o) {
          if (Number.isFinite(o.price)) x.price = o.price;
          if (Number.isFinite(o.prob)) x.prob = o.prob;
          if (Number.isFinite(o.secondsLeft)) x.secondsLeft = o.secondsLeft;
        }
        out.push(x);
      }
      return out;
    },
    /** Buang data lama agar memori tetap kecil (proses bot berjalan lama). */
    prune(sinceMs) {
      for (const [k, t] of mine) if (t.endMs < sinceMs) mine.delete(k);
      for (const [k, o] of orders) if (Date.parse(o.ts) < sinceMs - DAY) orders.delete(k);
    },
  };
}

/** Posisi pembuka semua akun sejak sinceMs (membaca log dari awal). */
export function collectOpener(accounts, sinceMs, strategy = 'opener') {
  const out = [];
  for (const a of accounts) {
    const c = openerCollector(a.name, strategy);
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => c.add(r));
    out.push(...c.trades(sinceMs));
  }
  return out;
}

const blank = () => ({ n: 0, wins: 0, pnl: 0, cost: 0, probSum: 0, probN: 0, priceSum: 0 });
function add(s, t) {
  s.n++;
  if (t.won) s.wins++;
  s.pnl += t.pnl;
  s.cost += t.cost;
  s.priceSum += t.price;
  if (Number.isFinite(t.prob)) {
    s.probSum += t.prob;
    s.probN++;
  }
}
const dayKey = (ms) => new Date(ms).toISOString().slice(0, 10); // hari mulai 07:00 WIB = 00:00 UTC

/** Ringkasan per aset, rentang harga, aset x harga, durasi, dan hari. */
export function summarizeOpener(trades) {
  const total = blank();
  const by = { asset: new Map(), bucket: new Map(), assetBucket: new Map(), duration: new Map(), day: new Map() };
  const put = (map, key, t) => {
    if (!map.has(key)) map.set(key, blank());
    add(map.get(key), t);
  };
  for (const t of trades) {
    add(total, t);
    const b = openerBucket(t.price);
    put(by.asset, t.asset, t);
    put(by.bucket, b, t);
    put(by.assetBucket, `${t.asset} ${b}`, t);
    put(by.duration, t.durationSec, t);
    put(by.day, dayKey(t.endMs), t);
  }
  return { total, ...by };
}

const usd = (x) => `${x < -0.005 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const pct = (x) => `${Math.round(x * 100)}%`;
const dur = (s) => (s >= 3600 ? `${s / 3600} jam` : `${s / 60} mnt`);
function line(label, s) {
  if (!s?.n) return null;
  const parts = [`${String(s.n).padStart(3)} posisi`, `menang ${pct(s.wins / s.n).padStart(4)}`];
  if (s.probN) parts.push(`yakin model ${pct(s.probSum / s.probN).padStart(4)}`);
  parts.push(`harga rata² ${(s.priceSum / s.n).toFixed(2)}`);
  parts.push(`${usd(s.pnl).padStart(7)}`);
  if (s.cost > 0) parts.push(`ROI ${s.pnl >= 0 ? '+' : ''}${((s.pnl / s.cost) * 100).toFixed(1)}%`);
  return `  ${label.padEnd(15)} ${parts.join(' · ')}`;
}

/** Teks laporan perintah `pembuka`. */
export function formatOpener(sum, { hours, minN = 20 } = {}) {
  const L = [`HASIL PEMBUKA ${hours} jam terakhir · semua akun (dihitung per akun, bagian bot sendiri)`];
  if (!sum.total.n) {
    L.push('Belum ada posisi pembuka di jendela ini.');
    return L.join('\n');
  }
  L.push(line('Total', sum.total));
  L.push('');
  L.push('Per aset:');
  for (const a of ASSETS) L.push(line(a, sum.asset.get(a)));
  L.push('Per harga beli:');
  for (const b of BUCKETS) L.push(line(b, sum.bucket.get(b)));
  L.push('Aset × harga beli:');
  for (const a of ASSETS) for (const b of BUCKETS) L.push(line(`${a} ${b}`, sum.assetBucket.get(`${a} ${b}`)));
  L.push('Per durasi market:');
  for (const d of [...sum.duration.keys()].sort((x, y) => x - y)) L.push(line(dur(d), sum.duration.get(d)));
  L.push('Per hari (mulai 07:00 WIB):');
  for (const d of [...sum.day.keys()].sort()) L.push(line(`${d.slice(8, 10)}/${d.slice(5, 7)}`, sum.day.get(d)));
  L.push('');
  L.push('Cara membaca: "yakin model" jauh di atas "menang" = model terlalu yakin di kelompok itu.');
  const weak = ASSETS.filter((a) => (sum.asset.get(a)?.n ?? 0) >= minN && sum.asset.get(a).pnl < 0);
  const few = ASSETS.filter((a) => (sum.asset.get(a)?.n ?? 0) > 0 && sum.asset.get(a).n < minN);
  if (weak.length) {
    const keep = ASSETS.filter((a) => !weak.includes(a) && sum.asset.has(a));
    L.push(`Rugi dengan data cukup (>= ${minN} posisi): ${weak.join(', ')}.${keep.length ? ` Bisa dikeluarkan dari pembuka saja dengan OPENER_ASSETS=${keep.join(',')} (sniper tidak terpengaruh).` : ''}`);
  } else {
    L.push(`Belum ada aset yang rugi dengan data cukup (>= ${minN} posisi).`);
  }
  if (few.length) L.push(`Data masih sedikit (< ${minN} posisi): ${few.join(', ')}; belum bisa disimpulkan.`);
  return L.filter((l) => l !== null).map((l) => l.trimEnd()).join('\n');
}
