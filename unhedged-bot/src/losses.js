// KALAH: daftar posisi bot yang kalah per akun, dengan detail order saat membeli (sisa detik, yakin, untung
// per kontrak) dan seberapa dekat harga terakhir ke harga acuan. Hanya membaca log (decisions.jsonl).
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords, inMode } from './analytics.js';
import { discoverAccounts } from './summary.js';

const BOT = new Set(['sniper', 'opener', 'late', 'cheap']);
const LABEL = { sniper: 'sniper', opener: 'pembuka', late: 'akhir', cheap: 'berbalik murah', manual: 'manual', model: 'model' };

export function collectLosses(dir, sinceMs, { mode = 'live' } = {}) {
  return discoverAccounts(dir).map((a) => {
    const orders = new Map(); // marketId -> [order]
    const losses = [];
    const other = { n: 0, pnl: 0 }; // posisi kalah bukan dari strategi bot (manual / bot lama)
    const byStrategy = {};
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'order' && inMode(r, mode) && r.marketId && Date.parse(r.ts) >= sinceMs - 3600_000) {
        if (!orders.has(r.marketId)) orders.set(r.marketId, []);
        orders.get(r.marketId).push(r);
        return;
      }
      if (!isSettleRecord(r) || !inMode(r, mode) || !(Date.parse(r.ts) >= sinceMs)) return;
      for (const t0 of tradesFromRecords([r])) {
        if (t0.probe || !(t0.pnl < 0)) continue;
        // Bot di-restart sebelum market selesai: posisi tercatat "di luar bot", padahal ada order bot di market itu
        const botOrder = BOT.has(t0.strategy) ? null : (orders.get(r.marketId) ?? []).find((o) => !o.probe && BOT.has(o.strategy) && o.side === t0.side);
        const t = botOrder ? { ...t0, strategy: botOrder.strategy } : t0;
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
          twap60: r.twap60 ?? null,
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
  if (Number.isFinite(o.evalAgeMs)) parts.push(`umur data ${(o.evalAgeMs / 1000).toFixed(1)} dtk`);
  return parts.join(' · ');
}

export function formatLosses(rows, hours, mode = 'live') {
  const L = [mode === 'sim' ? `POSISI KALAH SIMULASI ${hours} jam terakhir (strategi bot; bukan uang asli)` : `POSISI KALAH ${hours} jam terakhir (strategi bot; angka resmi Unhedged bila tersedia)`];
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
      const tw = l.twap60;
      if (tw && Number.isFinite(tw.ours) && l.strike !== null) {
        const off = Number.isFinite(tw.official) ? ` · resmi ${round6(tw.official)} (${pctOf(tw.official, l.strike)})` : '';
        L.push(`     TWAP 60 dtk akhir: hitungan bot ${round6(tw.ours)} (${pctOf(tw.ours, l.strike)}, ${tw.count}/${tw.expected ?? 60} dtk)${off}`);
      }
      if (l.path) for (const x of formatPath(l.path)) L.push(`     ${x}`);
    }
  }
  const shared = [...markets.values()].filter((m) => m.accounts.length > 1);
  if (shared.length) {
    L.push('', 'Market yang kalah di lebih dari satu akun (satu kejadian yang sama):');
    for (const m of shared) L.push(`  ${wib(m.l.endMs)} WIB ${m.l.asset} ${dur(m.l.durationSec)} ${m.l.side.toUpperCase()} · ${m.accounts.join(', ')}`);
  }
  return L.join('\n');
}

const round6 = (x) => Number(x.toPrecision(7));
const sgn = (x, d = 3) => `${x >= 0 ? '+' : ''}${x.toFixed(d)}%`;
const pctOf = (x, strike) => sgn(((x - strike) / strike) * 100);

/**
 * Analisis jejak harga per detik di jendela TWAP (60 dtk terakhir) untuk satu tembakan yang kalah.
 * closes[i] = harga penutupan detik ke-i jendela (i = 0 = 60 dtk sebelum tutup).
 * Dibandingkan: TWAP berjalan saat tembak, harga saat tembak, dan rata-rata sisa detik yang
 * diperlukan agar sisi yang dibeli kalah.
 */
export function shotPath({ closes, strike, side, shotLeft, order = null }) {
  const n = closes.length;
  if (!(strike > 0) || !n || closes.some((c) => !(c > 0)) || !Number.isFinite(shotLeft)) return null;
  const pct = (x) => ((x - strike) / strike) * 100;
  const avg = (a) => a.reduce((x, y) => x + y, 0) / a.length;
  const k = Math.max(1, Math.min(n - 1, n - Math.ceil(shotLeft))); // detik yang sudah selesai saat tembak
  const before = closes.slice(0, k);
  const after = closes.slice(k);
  const twapAtShot = avg(before);
  const priceAtShot = closes[k - 1];
  const price5Before = closes[Math.max(0, k - 6)];
  const finalAvg = avg(closes);
  // Batas rata-rata sisa detik: di bawah ini (UP) / di atas ini (DOWN) sisi yang dibeli kalah
  const threshold = (n * strike - k * twapAtShot) / (n - k);
  const up = side === 'up';
  const margin = up ? twapAtShot - strike : strike - twapAtShot;
  const wonByPath = up ? finalAvg >= strike : finalAvg < strike;
  const seen = order && Number.isFinite(order.knownAvg) ? { avgPct: pct(order.knownAvg), count: order.knownCount ?? null } : null;
  let verdict;
  if (margin <= 0) {
    // Berbalik murah sengaja membeli sisi yang sedang kalah (bertaruh harga menyeberang acuan). "Data tertinggal"
    // hanya bila bot melihat rata-rata berjalan di sisi yang dibeli padahal sebenarnya sudah di sisi lawan.
    const seenOnSide = seen ? (up ? seen.avgPct >= 0 : seen.avgPct < 0) : false;
    verdict = order?.strategy === 'cheap' && !seenOnSide ? 'against' : 'stale';
  }
  else if (wonByPath) verdict = 'source';
  else {
    const priceMove = up ? price5Before - priceAtShot : priceAtShot - price5Before; // >0 = sudah bergerak melawan
    const room = Math.abs(priceAtShot - threshold);
    verdict = priceMove > 0.5 * room ? 'moving' : 'reversal';
  }
  return {
    n,
    k,
    shotLeft: n - k,
    side,
    marks: closes.map((c, i) => ({ left: n - i - 1, pct: pct(c) })), // left = detik tersisa di akhir detik itu
    twapAtShotPct: pct(twapAtShot),
    priceAtShotPct: pct(priceAtShot),
    price5BeforePct: pct(price5Before),
    thresholdPct: pct(threshold),
    restPct: pct(avg(after)),
    finalPct: pct(finalAvg),
    seen,
    verdict,
  };
}

const VERDICT = {
  stale: 'Saat menembak, TWAP berjalan yang sebenarnya SUDAH di sisi kalah: data bot tertinggal atau berbeda.',
  source: 'Menurut harga Binance sisi yang dibeli seharusnya menang: hasil resmi memakai data yang berbeda.',
  moving: 'Harga sudah bergerak melawan dalam 5 dtk sebelum tembakan, lalu terus berlanjut sampai membalik hasil.',
  reversal: 'Harga stabil saat menembak, lalu jatuh/melonjak tajam SETELAH tembakan sampai membalik hasil.',
  against:
    'Saat membeli, rata-rata berjalan masih di sisi LAWAN (berbalik murah memang bertaruh harga akan menyeberang acuan); harga tidak menyeberang cukup jauh untuk membalik rata-rata 60 detik.',
};

/** Baris teks jejak harga (hasil shotPath, atau { error }). */
export function formatPath(p) {
  if (!p) return [];
  if (p.error) return [`jejak harga: ${p.error}`];
  const L = [];
  const every5 = p.marks.filter((m) => m.left % 5 === 0).map((m) => `-${m.left}s ${sgn(m.pct)}`);
  L.push(`jejak harga Binance per 5 dtk (selisih dari acuan): ${every5.join(' · ')}`);
  const tail = p.marks.filter((m) => m.left <= p.shotLeft + 5).map((m) => `${m.left === p.shotLeft ? '>' : ''}-${m.left}s ${sgn(m.pct)}`);
  L.push(`per detik sejak 5 dtk sebelum tembak (> = saat tembak): ${tail.join(' · ')}`);
  const seen = p.seen ? ` · bot melihat TWAP ${sgn(p.seen.avgPct)}${p.seen.count ? ` (${p.seen.count} dtk)` : ''}` : '';
  L.push(`saat tembak (sisa ${p.shotLeft} dtk): TWAP berjalan ${sgn(p.twapAtShotPct)} (${p.k} dtk)${seen} · harga ${sgn(p.priceAtShotPct)} · 5 dtk sebelumnya ${sgn(p.price5BeforePct)}`);
  const cmp = p.side === 'up' ? 'di bawah' : 'di atas';
  L.push(`agar ${p.side.toUpperCase()} kalah, rata-rata ${p.shotLeft} dtk terakhir harus ${cmp} ${sgn(p.thresholdPct)}; yang terjadi ${sgn(p.restPct)} → TWAP akhir ${sgn(p.finalPct)}`);
  L.push(`kesimpulan: ${VERDICT[p.verdict]}`);
  return L;
}
