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

/** Market yang pernah dikirimi order oleh bot (catatan 'order'). */
export function botOrderMarkets(logDir, sinceMs) {
  const out = new Set();
  forEachRecord(path.join(logDir, 'decisions.jsonl'), (r) => {
    if (r.kind === 'order' && r.marketId && r.live !== false && !(Date.parse(r.ts) < sinceMs)) out.add(r.marketId);
  });
  return out;
}

/** Waktu eksekusi satu baris /trades (ms). Angka bisa detik, milidetik, mikrodetik (Unhedged) atau nanodetik. */
export const fillMs = (t) => {
  const v = t.transact_ts ?? t.transactTs ?? t.executed_at ?? t.created_at ?? t.timestamp ?? t.ts;
  const n = typeof v === 'string' && !/^\d+$/.test(v) ? Date.parse(v) : Number(v);
  if (!Number.isFinite(n) || n <= 0) return null;
  if (n >= 1e17) return Math.round(n / 1e6); // nanodetik
  if (n >= 1e14) return Math.round(n / 1e3); // mikrodetik
  if (n < 1e11) return n * 1000; // detik
  return n;
};

/** Detail fill pembelian di luar bot untuk satu market: kapan dibeli, berapa menit sebelum tutup, cara beli. */
export async function outsideFillDetail(api, marketId, endMs) {
  const rows = (await api.trades({ marketId, maxPages: 1 })) ?? [];
  const seen = new Set();
  let qty = 0;
  let quote = 0;
  let first = null;
  const roles = new Set();
  const types = new Set();
  for (const t of rows) {
    if ((t.market_id ?? marketId) !== marketId || t.side !== 'bid') continue;
    const id = t.fill_id ?? `${t.trade_id}:${t.order_id}:${t.exec_id}`;
    if (seen.has(id)) continue;
    seen.add(id);
    const q = Number(t.qty) || 0;
    qty += q;
    quote += Math.abs(Number(t.quote_quantity)) || q * (Number(t.price) || 0);
    const ms = fillMs(t);
    if (ms !== null && (first === null || ms < first)) first = ms;
    if (t.role) roles.add(t.role);
    else if (t.is_maker !== undefined) roles.add(t.is_maker ? 'maker' : 'taker');
    if (t.order?.type) types.add(t.order.type);
  }
  if (!seen.size) return null;
  return { fills: seen.size, qty, quote, price: qty > 0 ? quote / qty : null, firstMs: first, minBefore: first !== null && endMs ? (endMs - first) / 60_000 : null, roles: [...roles], types: [...types] };
}

export async function compareAccount({ name, api, logDir, sinceMs, untilMs, detail = 8 }) {
  const off = await officialHistory(api, { sinceMs, untilMs });
  const bot = botResults(logDir, { sinceMs, untilMs });
  const ordered = botOrderMarkets(logDir, sinceMs - 3 * 3600_000);
  const nearEdge = (at) => at !== null && (at - sinceMs < BOUNDARY_MS || untilMs - at < BOUNDARY_MS);
  const diffs = [];
  for (const id of new Set([...off.keys(), ...bot.keys()])) {
    const o = off.get(id);
    const b = bot.get(id);
    if (o && b) {
      if (Math.abs(o.pnl - b.pnl) >= 0.01) diffs.push({ kind: 'beda', o, b });
    } else if (o && !nearEdge(o.at)) diffs.push({ kind: 'hanya-resmi', o, botOrdered: ordered.has(id) });
    else if (b && !nearEdge(b.at)) diffs.push({ kind: 'hanya-bot', b });
  }
  diffs.sort((x, y) => (y.o?.at ?? y.b?.at ?? 0) - (x.o?.at ?? x.b?.at ?? 0));
  const sum = (m) => [...m.values()].reduce((s, x) => s + x.pnl, 0);
  const outside = diffs.filter((d) => d.kind === 'hanya-resmi' && !d.botOrdered);
  // Detail beberapa pembelian di luar bot terbaru (membantu mengenali programnya)
  if (typeof api.trades === 'function') {
    for (const d of outside.slice(0, detail)) {
      try {
        d.fill = await outsideFillDetail(api, d.o.marketId, d.o.at);
      } catch {
        d.fill = null;
      }
    }
  }
  return {
    name,
    official: { n: off.size, pnl: sum(off) },
    bot: { n: bot.size, pnl: sum(bot) },
    outside: { n: outside.length, cost: outside.reduce((s, d) => s + d.o.cost, 0), pnl: outside.reduce((s, d) => s + d.o.pnl, 0), ids: outside.map((d) => d.o.marketId) },
    diffs,
  };
}

const usd = (x) => `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const wib = (ms) => (ms ? new Date(ms + 7 * 3600_000).toISOString().slice(11, 16) : '--:--');
const qty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : q.toFixed(2));

function fillLine(f) {
  const s = f.firstMs ? new Date(f.firstMs + 7 * 3600_000).toISOString().slice(11, 19) + ' WIB' : 'waktu ?';
  return (
    `dibeli ${s}` +
    (f.minBefore !== null ? ` (${f.minBefore.toFixed(1)} menit sebelum tutup)` : '') +
    ` · ${qty(f.qty)} saham @ ${f.price !== null ? f.price.toFixed(2) : '?'} = $${f.quote.toFixed(2)} · ${f.fills} fill` +
    (f.roles.length ? ` · ${f.roles.join('/')}` : '') +
    (f.types.length ? ` · order ${f.types.join('/')}` : '')
  );
}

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
    if (r.outside?.n) L.push(`  DI LUAR BOT: ${r.outside.n} market (bot tidak pernah order di sana), biaya $${r.outside.cost.toFixed(2)} → ${usd(r.outside.pnl)}`);
    for (const d of r.diffs.slice(0, 12)) {
      if (d.kind === 'beda') {
        L.push(
          `  ${wib(d.o.at)} WIB ${d.b.asset} ${d.b.side.toUpperCase()}: Unhedged ${qty(d.o.shares)} saham, biaya $${d.o.cost.toFixed(2)} → ${usd(d.o.pnl)}` +
            ` | bot ${qty(d.b.quantity)} @ ${d.b.price.toFixed(2)} → ${usd(d.b.pnl)}`,
        );
      } else if (d.kind === 'hanya-resmi') {
        L.push(
          `  ${wib(d.o.at)} WIB ${d.o.question.slice(0, 32)}: Unhedged ${qty(d.o.shares)} saham, biaya $${d.o.cost.toFixed(2)} → ${usd(d.o.pnl)} · ` +
            (d.botOrdered ? 'bot order di sini tapi tercatat tidak terisi' : 'bot TIDAK pernah order di market ini'),
        );
        if (d.fill) L.push(`    ${fillLine(d.fill)}`);
      } else {
        L.push(`  ${wib(d.b.at)} WIB ${d.b.asset} ${d.b.side.toUpperCase()}: dicatat bot ${qty(d.b.quantity)} @ ${d.b.price.toFixed(2)} → ${usd(d.b.pnl)}, tidak ada di Unhedged (order tidak terisi?)`);
      }
    }
    if (r.diffs.length > 12) L.push(`  ... dan ${r.diffs.length - 12} market lain`);
  }
  // Pola pembelian di luar bot (dari detail fill)
  const fills = results.flatMap((r) => (r.diffs ?? []).map((d) => d.fill).filter(Boolean));
  if (fills.length) {
    const mins = fills.map((f) => f.minBefore).filter((x) => x !== null && Number.isFinite(x)).sort((a, b) => a - b);
    const quotes = fills.map((f) => f.quote).sort((a, b) => a - b);
    const prices = fills.map((f) => f.price).filter((x) => x !== null).sort((a, b) => a - b);
    const mid = (a) => a[Math.floor(a.length / 2)];
    const roles = [...new Set(fills.flatMap((f) => f.roles))];
    L.push(
      '',
      `POLA PEMBELIAN DI LUAR BOT (${fills.length} contoh): nominal ±$${mid(quotes).toFixed(2)} per market` +
        (prices.length ? `, harga ${prices[0].toFixed(2)}-${prices.at(-1).toFixed(2)}` : '') +
        (mins.length ? `, dibeli ±${mid(mins).toFixed(1)} menit sebelum tutup (${mins[0].toFixed(1)}-${mins.at(-1).toFixed(1)})` : '') +
        (roles.length ? `, ${roles.join('/')}` : ''),
    );
  }
  // Pembelian di luar bot yang muncul di SEMUA akun pada market yang sama = satu sumber yang membeli di semua akun
  const ok = results.filter((r) => !r.error && r.outside);
  if (ok.length > 1) {
    const sets = ok.map((r) => new Set(r.outside.ids));
    const common = [...sets[0]].filter((id) => sets.every((s) => s.has(id)));
    if (common.length) {
      L.push(
        '',
        `PERHATIAN: ${common.length} market dibeli DI LUAR bot di semua ${ok.length} akun sekaligus (market & nominal sama).`,
        'Bot ini hanya membeli saham bulat lewat order Limit, tidak pernah membeli dengan nominal dolar.',
        'Cek: apakah ada program/bot lain, fitur otomatis, atau orang lain yang memakai API key / login akun ini?',
      );
    }
  }
  L.push('', 'Hasil yang dikirim ke Telegram memakai angka resmi Unhedged untuk market yang dibeli bot, plus baris "Resmi Unhedged hari ini" untuk semua posisi akun.');
  return L.join('\n');
}
