// KALAH: daftar posisi bot yang kalah per akun, dengan detail order saat membeli (sisa detik, yakin, untung
// per kontrak) dan seberapa dekat harga terakhir ke harga acuan. Hanya membaca log (decisions.jsonl).
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords } from './analytics.js';
import { discoverAccounts } from './summary.js';

const BOT = new Set(['sniper', 'opener', 'late']);
const LABEL = { sniper: 'sniper', opener: 'pembuka', late: 'akhir', manual: 'manual', model: 'model' };

export function collectLosses(dir, sinceMs) {
  return discoverAccounts(dir).map((a) => {
    const orders = new Map(); // marketId -> [order]
    const losses = [];
    const other = { n: 0, pnl: 0 }; // posisi kalah bukan dari strategi bot (manual / bot lama)
    const byStrategy = {};
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'order' && r.live && r.marketId && Date.parse(r.ts) >= sinceMs - 3600_000) {
        if (!orders.has(r.marketId)) orders.set(r.marketId, []);
        orders.get(r.marketId).push(r);
        return;
      }
      if (!isSettleRecord(r) || !r.live || !(Date.parse(r.ts) >= sinceMs)) return;
      for (const t of tradesFromRecords([r])) {
        if (t.probe || !(t.pnl < 0)) continue;
        if (!BOT.has(t.strategy)) {
          other.n++;
          other.pnl += t.pnl;
          continue;
        }
        const s = (byStrategy[t.strategy] ??= { n: 0, pnl: 0 });
        s.n++;
        s.pnl += t.pnl;
        const strike = Number(r.strike?.value);
        const spot = Number(r.lastEval?.spot);
        losses.push({
          marketId: r.marketId,
          endMs: Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts),
          asset: r.asset,
          durationSec: r.durationSec ?? 300,
          side: t.side,
          quantity: t.quantity,
          price: t.price,
          pnl: t.pnl,
          official: !!r.paper?.official,
          strategy: t.strategy,
          outcomeUp: r.outcomeUp,
          source: r.source ?? null,
          strike: Number.isFinite(strike) ? strike : null,
          lastSpot: Number.isFinite(spot) ? spot : null,
          lastLeft: Number.isFinite(r.lastEval?.secondsLeft) ? r.lastEval.secondsLeft : null,
          orders: [],
        });
      }
    });
    for (const l of losses) l.orders = (orders.get(l.marketId) ?? []).filter((o) => !o.probe);
    losses.sort((x, y) => x.endMs - y.endMs);
    return { name: a.name, losses, byStrategy, other };
  });
}

const usd = (x) => `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const wib = (ms) => {
  const s = new Date(ms + 7 * 3600_000).toISOString();
  return `${s.slice(8, 10)}/${s.slice(5, 7)} ${s.slice(11, 16)}`;
};
const dur = (sec) => (sec >= 3600 ? `${sec / 3600}j` : `${Math.round(sec / 60)}m`);
const qty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : q.toFixed(2));

function orderLine(o) {
  const parts = [`${LABEL[o.strategy] ?? o.strategy ?? '?'} ${qty(Number(o.quantity) || 0)} @ ${Number(o.price).toFixed(2)}`];
  if (Number.isFinite(o.secondsLeft)) parts.push(`sisa ${Math.round(o.secondsLeft)} dtk`);
  if (Number.isFinite(o.prob)) parts.push(`yakin ${(o.prob * 100).toFixed(1)}%`);
  if (Number.isFinite(o.ev)) parts.push(`untung ${(o.ev * 100).toFixed(1)}¢/kontrak`);
  if (o.fast) parts.push('kilat');
  return parts.join(' · ');
}

export function formatLosses(rows, hours) {
  const L = [`POSISI KALAH ${hours} jam terakhir (strategi bot; angka resmi Unhedged bila tersedia)`];
  const markets = new Map(); // marketId -> akun yang kalah di market itu
  for (const a of rows) {
    L.push('');
    const parts = Object.entries(a.byStrategy).map(([k, s]) => `${s.n} kalah ${LABEL[k] ?? k} ${usd(s.pnl)}`);
    const other = a.other.n ? ` · di luar strategi bot (manual/bot lama): ${a.other.n} kalah ${usd(a.other.pnl)}` : '';
    L.push(`${a.name}: ${parts.length ? parts.join(', ') : 'tidak ada posisi bot yang kalah'}${other}`);
    for (const l of a.losses) {
      if (!markets.has(l.marketId)) markets.set(l.marketId, { l, accounts: [] });
      markets.get(l.marketId).accounts.push(a.name);
      const result = l.outcomeUp === null || l.outcomeUp === undefined ? '?' : l.outcomeUp ? 'UP' : 'DOWN';
      L.push(
        `  ${wib(l.endMs)} WIB ${l.asset} ${dur(l.durationSec)} beli ${l.side.toUpperCase()} · ${LABEL[l.strategy]} · ${qty(l.quantity)} saham @ ${l.price.toFixed(2)} → ${usd(l.pnl)}` +
          ` (${l.official ? 'resmi' : 'hitungan bot'}) · hasil ${result}${l.source && l.source !== 'unhedged' ? ` (sumber ${l.source})` : ''}`,
      );
      for (const o of l.orders) L.push(`     order: ${orderLine(o)}`);
      if (l.strike !== null && l.lastSpot !== null) {
        const gap = ((l.lastSpot - l.strike) / l.strike) * 100;
        L.push(`     acuan ${l.strike} · harga terakhir dilihat bot ${l.lastSpot}${l.lastLeft !== null ? ` (sisa ${Math.round(l.lastLeft)} dtk)` : ''} · selisih ${gap >= 0 ? '+' : ''}${gap.toFixed(3)}%`);
      }
    }
  }
  const shared = [...markets.values()].filter((m) => m.accounts.length > 1);
  if (shared.length) {
    L.push('', 'Market yang kalah di lebih dari satu akun (satu kejadian yang sama):');
    for (const m of shared) L.push(`  ${wib(m.l.endMs)} WIB ${m.l.asset} ${dur(m.l.durationSec)} ${m.l.side.toUpperCase()} · ${m.accounts.join(', ')}`);
  }
  return L.join('\n');
}
