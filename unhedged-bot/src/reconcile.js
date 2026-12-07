// COCOKKAN: bandingkan catatan bot (logs/decisions.jsonl) dengan riwayat posisi RESMI Unhedged
// (GET /api/v1/portfolio/me/history = halaman "Riwayat Pasar" di website). Hanya membaca.
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords } from './analytics.js';

const num = (x) => (Number.isFinite(Number(x)) ? Number(x) : 0);
const BOUNDARY_MS = 10 * 60_000; // market di dekat batas jendela waktu tidak dianggap selisih

/** Posisi resmi per market (biaya, pembayaran, untung/rugi) yang selesai di jendela waktu. */
export async function officialHistory(api, { sinceMs, untilMs, maxPages = 20 }) {
  const out = new Map();
  for (let page = 0; page < maxPages; page++) {
    const res = await api.history({
      marketType: 'ORDER_BOOK',
      status: 'RESOLVED',
      startTime: new Date(sinceMs).toISOString(),
      endTime: new Date(untilMs).toISOString(),
      limit: 500,
      offset: page * 500,
    });
    const rows = res?.positions ?? [];
    for (const r of rows) {
      const id = r?.marketId ?? r?.market?.id;
      if (!id) continue;
      const o = out.get(id) ?? { marketId: id, cost: 0, payout: 0, shares: 0, rows: 0, outcome: null, question: r.market?.question ?? '', at: Date.parse(r.market?.resolutionTime ?? '') || null };
      const c = num(r.betAmount ?? r.costAmount);
      o.cost += c;
      o.payout += num(r.payout) + num(r.sellProceeds);
      o.rows++;
      if (!o.mainCost || c > o.mainCost) {
        o.mainCost = c;
        o.shares = num(r.sharesAtExpiry);
        o.outcome = r.outcomeName ?? (r.outcomeIndex !== undefined ? String(r.outcomeIndex) : null);
      }
      o.pnl = Math.round((o.payout - o.cost) * 1e6) / 1e6;
      out.set(id, o);
    }
    if (rows.length < 500) break;
  }
  return out;
}

/** Hasil uang asli menurut catatan bot, per market, di jendela waktu (berdasarkan waktu tutup market). */
export function botResults(logDir, { sinceMs, untilMs }) {
  const out = new Map();
  forEachRecord(path.join(logDir, 'decisions.jsonl'), (r) => {
    if (!isSettleRecord(r) || !r.live) return;
    const at = r.endMs ?? Date.parse(r.ts);
    if (!(at >= sinceMs && at <= untilMs)) return;
    const [t] = tradesFromRecords([r]);
    if (!t) return;
    out.set(r.marketId, { marketId: r.marketId, at, asset: r.asset, durationSec: r.durationSec ?? 300, side: t.side, quantity: t.quantity, price: t.price, cost: t.cost, pnl: t.pnl, strategy: t.strategy, official: !!r.paper?.official });
  });
  return out;
}

export async function compareAccount({ name, api, logDir, sinceMs, untilMs }) {
  const off = await officialHistory(api, { sinceMs, untilMs });
  const bot = botResults(logDir, { sinceMs, untilMs });
  const nearEdge = (at) => at !== null && (at - sinceMs < BOUNDARY_MS || untilMs - at < BOUNDARY_MS);
  const diffs = [];
  for (const id of new Set([...off.keys(), ...bot.keys()])) {
    const o = off.get(id);
    const b = bot.get(id);
    if (o && b) {
      if (Math.abs(o.pnl - b.pnl) >= 0.01) diffs.push({ kind: 'beda', o, b });
    } else if (o && !nearEdge(o.at)) diffs.push({ kind: 'hanya-resmi', o });
    else if (b && !nearEdge(b.at)) diffs.push({ kind: 'hanya-bot', b });
  }
  diffs.sort((x, y) => (y.o?.at ?? y.b?.at ?? 0) - (x.o?.at ?? x.b?.at ?? 0));
  const sum = (m) => [...m.values()].reduce((s, x) => s + x.pnl, 0);
  return { name, official: { n: off.size, pnl: sum(off) }, bot: { n: bot.size, pnl: sum(bot) }, diffs };
}

const usd = (x) => `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const wib = (ms) => (ms ? new Date(ms + 7 * 3600_000).toISOString().slice(11, 16) : '--:--');
const qty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : q.toFixed(2));

export function formatCompare(results, hours) {
  const L = [`COCOKKAN hasil bot vs Riwayat Pasar Unhedged (${hours} jam terakhir)`];
  for (const r of results) {
    if (r.error) {
      L.push('', `${r.name}: tidak bisa dibaca (${r.error})`);
      continue;
    }
    const gap = r.official.pnl - r.bot.pnl;
    L.push(
      '',
      `${r.name}: Unhedged ${usd(r.official.pnl)} (${r.official.n} market) · catatan bot ${usd(r.bot.pnl)} (${r.bot.n} market)` +
        (Math.abs(gap) >= 0.01 ? ` · selisih ${usd(gap)}` : ' · SAMA'),
    );
    for (const d of r.diffs.slice(0, 12)) {
      if (d.kind === 'beda') {
        L.push(
          `  ${wib(d.o.at)} WIB ${d.b.asset} ${d.b.side.toUpperCase()}: Unhedged ${qty(d.o.shares)} saham, biaya $${d.o.cost.toFixed(2)} → ${usd(d.o.pnl)}` +
            ` | bot ${qty(d.b.quantity)} @ ${d.b.price.toFixed(2)} → ${usd(d.b.pnl)}`,
        );
      } else if (d.kind === 'hanya-resmi') {
        L.push(`  ${wib(d.o.at)} WIB ${d.o.question.slice(0, 32)}: ada di Unhedged (biaya $${d.o.cost.toFixed(2)} → ${usd(d.o.pnl)}), tidak tercatat bot (beli manual / bot restart?)`);
      } else {
        L.push(`  ${wib(d.b.at)} WIB ${d.b.asset} ${d.b.side.toUpperCase()}: dicatat bot ${qty(d.b.quantity)} @ ${d.b.price.toFixed(2)} → ${usd(d.b.pnl)}, tidak ada di Unhedged (order tidak terisi?)`);
      }
    }
    if (r.diffs.length > 12) L.push(`  ... dan ${r.diffs.length - 12} market lain`);
  }
  L.push('', 'Mulai versi ini, hasil yang dikirim ke Telegram memakai angka resmi Unhedged (biaya & pembayaran dari Riwayat Pasar).');
  return L.join('\n');
}
