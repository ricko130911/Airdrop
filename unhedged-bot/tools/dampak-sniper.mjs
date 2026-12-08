// Perkiraan dampak SNIPE_MIN_PRICE & SNIPE_MIN_PROFIT_USD pada tembakan sniper yang SUDAH terjadi:
// berapa yang tetap sama, dinaikkan modalnya, atau akan dilewati. Hanya membaca log.
//   node tools/dampak-sniper.mjs [untung_minimal=0.5] [harga_minimal=0.93]
import path from 'node:path';
import { forEachRecord } from '../src/analytics.js';
import { discoverAccounts } from '../src/summary.js';

const fee = (p) => 0.05 * p * (1 - p);
const winOf = (p, q) => q * (1 - p - fee(p));

/** Klasifikasi satu tembakan sniper (record 'order') menurut aturan baru. */
export function classify(o, { target = 0.5, minPrice = 0.93 } = {}) {
  const p = Number(o.price);
  const q = Number(o.quantity) || 0;
  if (!(p > 0)) return 'unknown';
  if (p < minPrice) return 'skipPrice';
  // Penjual hanya menjual sedikit (jumlah dibatasi ke yang dijual): untung < target -> dilewati
  if (o.depthCapped && winOf(p, o.depthCapped.available) < target - 1e-9) return 'skipDepth';
  if (winOf(p, q) >= target - 1e-9) return 'same';
  return 'raised';
}

export function collect(dir, { sinceMs = 0, target, minPrice } = {}) {
  return discoverAccounts(dir).map((a) => {
    const sniper = new Map(); // marketId -> order sniper terakhir
    const opener = new Set();
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind !== 'order' || !r.live || !r.marketId || r.probe || !(Date.parse(r.ts) >= sinceMs)) return;
      if (r.strategy === 'sniper') sniper.set(r.marketId, r);
      else if (r.strategy === 'opener' || r.strategy === 'late') opener.add(r.marketId);
    });
    const c = { same: 0, raised: 0, skipPrice: 0, skipDepth: 0, unknown: 0, oldWin: 0, newWin: 0 };
    for (const o of sniper.values()) {
      const k = classify(o, { target, minPrice });
      c[k]++;
      const p = Number(o.price);
      c.oldWin += winOf(p, Number(o.quantity) || 0);
      if (k === 'same') c.newWin += winOf(p, Number(o.quantity) || 0);
      if (k === 'raised') c.newWin += winOf(p, Math.ceil(target / (1 - p - fee(p)) - 1e-9));
    }
    return { name: a.name, n: sniper.size, opener: opener.size, ...c };
  });
}

export function format(rows, { label, target, minPrice }) {
  const L = [`${label}: sniper dengan SNIPE_MIN_PRICE=${minPrice} + SNIPE_MIN_PROFIT_USD=${target} (perkiraan)`];
  const tot = { n: 0, same: 0, raised: 0, skipPrice: 0, skipDepth: 0, opener: 0, oldWin: 0, newWin: 0 };
  for (const r of rows) {
    for (const k of Object.keys(tot)) tot[k] += r[k] ?? 0;
    L.push(
      `  ${r.name.padEnd(6)} ${String(r.n).padStart(4)} tembakan → tetap ${r.same} · modal dinaikkan ${r.raised} · dilewati ${r.skipPrice + r.skipDepth}` +
        ` (harga < ${minPrice}: ${r.skipPrice}, penjual sedikit: ${r.skipDepth}) · pembuka/akhir ${r.opener} round`,
    );
  }
  const kept = tot.same + tot.raised;
  L.push(
    `  SEMUA  ${String(tot.n).padStart(4)} tembakan → tetap jalan ${kept} (${tot.n ? Math.round((kept / tot.n) * 100) : 0}%) · dilewati ${tot.skipPrice + tot.skipDepth}` +
      ` · untung bila semua menang: sebelum $${tot.oldWin.toFixed(2)} → sesudah ~$${tot.newWin.toFixed(2)} · pembuka/akhir ${tot.opener} round (tidak terpengaruh)`,
  );
  return L.join('\n');
}

async function main() {
  const target = Number(process.argv[2] ?? 0.5);
  const minPrice = Number(process.argv[3] ?? 0.93);
  const dir = process.cwd();
  console.log(format(collect(dir, { sinceMs: Date.now() - 7 * 86400_000, target, minPrice }), { label: '7 HARI TERAKHIR', target, minPrice }));
  console.log('');
  console.log(format(collect(dir, { target, minPrice }), { label: 'SELURUH RIWAYAT', target, minPrice }));
  console.log('\n"dinaikkan" = penjual tidak dibatasi saat itu; bila ternyata penjual kurang, tembakan itu ikut dilewati.');
}

if (import.meta.url === `file://${process.argv[1]}`) main();
