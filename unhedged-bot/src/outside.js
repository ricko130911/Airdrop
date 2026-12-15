// HASIL BOT LAIN (mis. bot buatan Grok yang memakai akun yang sama): semua posisi akun yang TIDAK dibeli bot ini.
// Sumber: riwayat posisi RESMI Unhedged (Riwayat Pasar) dikurangi bagian bot ini dari catatan bot. Hanya membaca.
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords } from './analytics.js';

const OWN = new Set(['sniper', 'sniper-probe', 'opener', 'late', 'cheap']);
const DAY = 86_400_000;

/** Periode laporan: hari ini (mulai 07:00 WIB = 00:00 UTC), 24 jam, 7 hari. */
export function outsidePeriods(nowMs) {
  const d = new Date(nowMs);
  return [
    { key: 'today', label: 'Hari ini', sinceMs: Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) },
    { key: 'h24', label: '24 jam', sinceMs: nowMs - DAY },
    { key: 'd7', label: '7 hari', sinceMs: nowMs - 7 * DAY },
  ];
}

/** "BTC Up or Down - 5 Min" -> { asset: 'BTC', durationSec: 300 }. */
export function parseQuestion(q = '') {
  const asset = (String(q).match(/^\s*([A-Za-z]{2,6})\b/)?.[1] ?? '?').toUpperCase();
  const min = String(q).match(/(\d+)\s*Min/i);
  const hour = String(q).match(/(\d+)\s*Hour/i);
  const durationSec = min ? Number(min[1]) * 60 : hour ? Number(hour[1]) * 3600 : null;
  return { asset, durationSec };
}

/**
 * Bagian bot ini per market (hanya strategi bot: sniper / pembuka / akhir) + jumlah saham yang pernah diorder bot.
 * `exact` = catatan bot menyimpan fill order bot sendiri (paper.own), sehingga bagian bot lain bisa dipisah persis.
 */
export function botMarketInfo(logDir, sinceMs) {
  const own = new Map();
  const ordered = new Map();
  const orderSides = new Map(); // marketId -> Set('up'|'down') yang pernah diorder bot
  const orderStrategy = new Map(); // marketId -> strategi order bot pertama
  forEachRecord(path.join(logDir, 'decisions.jsonl'), (r) => {
    if (!r || r.live !== true) return;
    if (r.kind === 'order' && r.marketId) {
      if (!(Date.parse(r.ts) < sinceMs)) {
        ordered.set(r.marketId, (ordered.get(r.marketId) ?? 0) + (Number(r.quantity) || 0));
        if (r.side === 'up' || r.side === 'down') {
          if (!orderSides.has(r.marketId)) orderSides.set(r.marketId, new Set());
          orderSides.get(r.marketId).add(r.side);
        }
        if (!orderStrategy.has(r.marketId) && r.strategy) orderStrategy.set(r.marketId, r.strategy);
      }
      return;
    }
    if (!isSettleRecord(r)) return;
    const at = r.endMs ?? Date.parse(r.ts);
    if (!(at >= sinceMs)) return;
    const [t] = tradesFromRecords([r]);
    if (!t || !OWN.has(t.strategy)) return;
    const o = r.paper?.own;
    if (o && o.quantity > 0 && Number.isFinite(o.cost)) {
      const won = (o.side === 'up' ? 1 : 0) === r.outcomeUp;
      own.set(r.marketId, { at, strategy: t.strategy, cost: o.cost, pnl: (won ? o.quantity : 0) - o.cost, won, exact: true, price: o.cost / o.quantity });
    } else {
      own.set(r.marketId, { at, strategy: t.strategy, cost: t.cost, pnl: t.pnl, won: t.won, exact: false, official: !!r.paper?.official, price: t.price });
    }
  });
  return { own, ordered, orderSides, orderStrategy };
}

/** Nama outcome resmi ("Up"/"Down") -> 'up'/'down'; selain itu null (tidak diketahui). */
const sideOfOutcome = (x) => (/^up/i.test(String(x ?? '')) ? 'up' : /^down/i.test(String(x ?? '')) ? 'down' : null);

/**
 * Pisahkan posisi resmi (Map dari officialHistory) menjadi bagian bot ini & bagian bot lain.
 * @returns {{ outside: object[], bot: object[], mixed: object[] }}
 *   outside = posisi bot lain (seluruh market, atau sisa setelah dikurangi bagian bot ini)
 *   mixed   = market yang dibeli bersama bot ini tetapi catatan lama bot memakai angka gabungan (tidak bisa dipisah)
 */
export function splitOutside(official, { own, ordered, orderSides = new Map(), orderStrategy = new Map() }) {
  const outside = [];
  const bot = [];
  const mixed = [];
  for (const o of official.values()) {
    const meta = { marketId: o.marketId, at: o.at, question: o.question, ...parseQuestion(o.question) };
    const b = own.get(o.marketId);
    if (!b) {
      // Bot mengirim order di market ini tetapi catatan hasilnya tidak menyebut strategi bot (mis. bot di-restart
      // sebelum market selesai, posisi lalu tercatat 'manual'). Posisi resmi yang cocok dengan order bot (satu baris,
      // arah sama, saham tidak lebih dari yang diorder bot) = milik bot ini, bukan bot lain.
      const q = ordered.get(o.marketId) ?? 0;
      const side = sideOfOutcome(o.outcome);
      const sides = orderSides.get(o.marketId);
      if (q > 0 && o.rows === 1 && o.shares > 0 && o.shares <= q + 0.01 && (!side || !sides || sides.has(side))) {
        bot.push({ ...meta, cost: o.cost, pnl: o.pnl, won: o.pnl > 0, price: o.shares > 0 && o.mainCost > 0 ? o.mainCost / o.shares : null, strategy: orderStrategy.get(o.marketId) ?? null, unrecorded: true });
        continue;
      }
      outside.push({ ...meta, cost: o.cost, pnl: o.pnl, price: o.shares > 0 && o.mainCost > 0 ? o.mainCost / o.shares : null, shared: false });
      continue;
    }
    bot.push({ ...meta, at: o.at ?? b.at, cost: b.cost, pnl: b.pnl, won: b.won, price: Number.isFinite(b.price) ? b.price : null, strategy: b.strategy });
    if (b.exact || !b.official) {
      // Catatan bot = fill order bot sendiri: sisanya milik bot lain
      const cost = o.cost - b.cost;
      if (cost > 0.25) outside.push({ ...meta, cost, pnl: o.pnl - b.pnl, price: null, shared: true });
    } else if (o.rows > 1 || o.shares > (ordered.get(o.marketId) ?? 0) + 0.01) {
      // Catatan lama memakai angka resmi gabungan: Unhedged mencatat lebih banyak saham daripada yang diorder bot
      mixed.push({ ...meta, cost: o.cost, pnl: o.pnl });
    }
  }
  return { outside, bot, mixed };
}

const empty = () => ({ n: 0, wins: 0, cost: 0, pnl: 0 });
function add(s, x) {
  s.n++;
  if (x.pnl > 0.0001) s.wins++;
  s.cost += x.cost;
  s.pnl += x.pnl;
  return s;
}

/** Ringkas satu akun per periode. */
export function summarizeOutside(split, nowMs) {
  const out = {};
  for (const p of outsidePeriods(nowMs)) {
    const inP = (x) => (x.at ?? nowMs) >= p.sinceMs;
    out[p.key] = {
      outside: split.outside.filter(inP).reduce(add, empty()),
      bot: split.bot.filter(inP).reduce(add, empty()),
      mixed: split.mixed.filter(inP).reduce(add, empty()),
      unrecorded: split.bot.filter((x) => x.unrecorded && inP(x)).reduce(add, empty()),
    };
  }
  return out;
}

export const PRICE_BANDS = [
  { label: '< 0.50', lo: 0, hi: 0.5 },
  { label: '0.50-0.70', lo: 0.5, hi: 0.7 },
  { label: '0.70-0.85', lo: 0.7, hi: 0.85 },
  { label: '0.85-0.93', lo: 0.85, hi: 0.93 },
  { label: '>= 0.93', lo: 0.93, hi: 1.01 },
];

const usd = (x) => `${x < -0.005 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const wib = (ms) => {
  const s = new Date(ms + 7 * 3600_000).toISOString();
  return `${s.slice(8, 10)}/${s.slice(5, 7)} ${s.slice(11, 16)} WIB`;
};
const hhmm = (ms) => new Date(ms + 7 * 3600_000).toISOString().slice(11, 16);
const dur = (s) => (!s ? '?' : s >= 3600 ? `${s / 3600} jam` : `${s / 60} mnt`);
const cell = (s) => (s.n ? `${usd(s.pnl)} (${s.n} · ${Math.round((s.wins / s.n) * 100)}%)` : '-');

/** Rincian semua akun di jendela waktu: per aset, durasi, harga beli, dan kekalahan terbesar. */
export function outsideDetail(rows, { sinceMs }) {
  const items = rows.flatMap((r) => (r.split?.outside ?? []).filter((x) => (x.at ?? Infinity) >= sinceMs).map((x) => ({ ...x, account: r.name })));
  const total = items.reduce(add, empty());
  const by = (keyOf) => {
    const m = new Map();
    for (const x of items) {
      const k = keyOf(x);
      if (k === null) continue;
      m.set(k, add(m.get(k) ?? empty(), x));
    }
    return m;
  };
  const assets = [...by((x) => x.asset)].sort((a, b) => b[1].n - a[1].n);
  const durations = [...by((x) => x.durationSec ?? 0)].sort((a, b) => a[0] - b[0]);
  const bands = PRICE_BANDS.map((b) => [b.label, items.filter((x) => x.price !== null && x.price >= b.lo && x.price < b.hi).reduce(add, empty())]).filter(([, s]) => s.n);
  // Kekalahan terbesar per market (digabung semua akun)
  const lossBy = new Map();
  for (const x of items) {
    if (!(x.pnl < -0.005)) continue;
    const l = lossBy.get(x.marketId) ?? { ...x, pnl: 0, accounts: 0 };
    l.pnl += x.pnl;
    l.accounts++;
    lossBy.set(x.marketId, l);
  }
  const losses = [...lossBy.values()].sort((a, b) => a.pnl - b.pnl).slice(0, 5);
  return { total, assets, durations, bands, losses, shared: items.filter((x) => x.shared).length };
}

/** Kolom perbandingan: bot lain (mis. Grok) lalu tiap strategi bot ini. */
const COMPARE = [
  { key: 'outside', label: null },
  { key: 'opener', label: 'Pembuka' },
  { key: 'sniper', label: 'Sniper' },
  { key: 'late', label: 'Akhir' },
  { key: 'cheap', label: 'Murah' },
  { key: 'other', label: 'Bot lainnya' },
];
const botGroup = (s) => (s === 'opener' ? 'opener' : s === 'sniper' || s === 'sniper-probe' ? 'sniper' : s === 'late' ? 'late' : s === 'cheap' ? 'cheap' : 'other');
const ASSET_ORDER = ['BTC', 'ETH', 'SOL', 'CC'];

/**
 * Perbandingan semua akun di jendela waktu: bot lain vs tiap strategi bot ini (pembuka / sniper / akhir).
 * Total (modal, rata-rata menang & kalah) + per hari (mulai 07:00 WIB) + per aset + per durasi + per harga beli.
 * Hanya kolom yang punya posisi di jendela ini.
 */
export function compareDetail(rows, { sinceMs, nowMs = Date.now() }) {
  const items = [];
  for (const r of rows) {
    if (!r.split) continue;
    for (const x of r.split.outside) if ((x.at ?? Infinity) >= sinceMs) items.push({ ...x, group: 'outside' });
    for (const x of r.split.bot) if ((x.at ?? nowMs) >= sinceMs) items.push({ ...x, group: botGroup(x.strategy) });
  }
  const keys = COMPARE.map((g) => g.key).filter((k) => items.some((x) => x.group === k));
  const tally = (list) => {
    const m = new Map(keys.map((k) => [k, empty()]));
    for (const x of list) add(m.get(x.group), x);
    return m;
  };
  const avg = (list) => (list.length ? list.reduce((a, x) => a + x.pnl, 0) / list.length : null);
  const totals = keys.map((k) => {
    const mine = items.filter((x) => x.group === k);
    return { key: k, ...mine.reduce(add, empty()), avgWin: avg(mine.filter((x) => x.pnl > 0.0001)), avgLoss: avg(mine.filter((x) => !(x.pnl > 0.0001))) };
  });
  const groupBy = (keyOf, order) => {
    const m = new Map();
    for (const x of items) {
      const k = keyOf(x);
      if (!m.has(k)) m.set(k, []);
      m.get(k).push(x);
    }
    return [...m.keys()].sort(order).map((k) => [k, tally(m.get(k))]);
  };
  const rank = (a) => (ASSET_ORDER.includes(a) ? ASSET_ORDER.indexOf(a) : ASSET_ORDER.length);
  return {
    keys,
    totals,
    // Hari = 00:00 UTC (07:00 WIB) sampai 24 jam berikutnya, sama dengan "Hari ini" di tabel atas
    days: groupBy((x) => {
      const at = x.at ?? nowMs;
      return at - (at % DAY);
    }, (a, b) => a - b),
    assets: groupBy((x) => x.asset ?? '?', (a, b) => rank(a) - rank(b) || a.localeCompare(b)),
    durations: groupBy((x) => x.durationSec ?? 0, (a, b) => a - b),
    // Posisi tanpa harga beli (bagian bot lain di market bersama) tidak masuk kelompok harga
    bands: PRICE_BANDS.map((b) => [b.label, tally(items.filter((x) => Number.isFinite(x.price) && x.price >= b.lo && x.price < b.hi))]).filter(([, m]) => [...m.values()].some((s) => s.n)),
  };
}

export function formatOutside(rows, { nowMs = Date.now(), hours = 24, name = 'Grok', sniperOff = false } = {}) {
  const ps = outsidePeriods(nowMs);
  const W = 26;
  const L = [
    `HASIL BOT ${name.toUpperCase()} · semua posisi akun yang TIDAK dibeli bot ini · angka resmi Unhedged · ${wib(nowMs)}`,
    `"Hari ini" mulai 07:00 WIB · isi kolom: untung/rugi (jumlah market · % menang) · "bot ini" = sniper + pembuka + akhir`,
    '',
    `${''.padEnd(16)}${ps.map((p) => p.label.padEnd(W)).join('')}`,
  ];
  const tot = Object.fromEntries(ps.map((p) => [p.key, { outside: empty(), bot: empty(), mixed: empty(), unrecorded: empty() }]));
  for (const r of rows) {
    if (r.error) {
      L.push(`${r.name}: tidak bisa dibaca (${r.error})`);
      continue;
    }
    L.push(`${`${r.name} ${name}`.padEnd(16)}${ps.map((p) => cell(r.sum[p.key].outside).padEnd(W)).join('')}`);
    L.push(`${'  bot ini'.padEnd(16)}${ps.map((p) => cell(r.sum[p.key].bot).padEnd(W)).join('')}`);
    for (const p of ps) for (const k of ['outside', 'bot', 'mixed', 'unrecorded']) for (const f of ['n', 'wins', 'cost', 'pnl']) tot[p.key][k][f] += r.sum[p.key][k]?.[f] ?? 0;
  }
  L.push(`${`SEMUA ${name}`.padEnd(16)}${ps.map((p) => cell(tot[p.key].outside).padEnd(W)).join('')}`);
  L.push(`${'  bot ini'.padEnd(16)}${ps.map((p) => cell(tot[p.key].bot).padEnd(W)).join('')}`);

  const sinceMs = nowMs - hours * 3600_000;
  const c = compareDetail(rows, { sinceMs, nowMs });
  const d = outsideDetail(rows, { sinceMs });
  L.push('');
  if (!c.keys.length) {
    L.push(`PERBANDINGAN ${hours} jam terakhir: belum ada posisi yang selesai.`);
  } else {
    const labelOf = (k) => (k === 'outside' ? name : COMPARE.find((g) => g.key === k).label);
    const row = (label, vals) => L.push(`${label.padEnd(16)}${vals.map((v) => v.padEnd(W)).join('')}`);
    const roi = (t) => (t.cost > 0 ? `${t.pnl / t.cost < -0.0005 ? '-' : '+'}${Math.abs((t.pnl / t.cost) * 100).toFixed(1)}%` : '-');
    L.push(`PERBANDINGAN ${hours} jam terakhir, semua akun · isi: untung/rugi (jumlah posisi · % menang)`);
    row('', c.keys.map(labelOf));
    row('Total', c.totals.map(cell));
    row('Modal', c.totals.map((t) => `$${t.cost.toFixed(2)}`));
    row('ROI', c.totals.map(roi));
    row('Rata menang', c.totals.map((t) => (t.avgWin === null ? '-' : usd(t.avgWin))));
    row('Rata kalah', c.totals.map((t) => (t.avgLoss === null ? '-' : usd(t.avgLoss))));
    const section = (title, list, labelFn) => {
      if (!list.length) return;
      L.push(title);
      for (const [k, m] of list) row(`  ${labelFn(k)}`, c.keys.map((g) => cell(m.get(g))));
    };
    const ddmm = (ms) => {
      const s = new Date(ms).toISOString();
      return `${s.slice(8, 10)}/${s.slice(5, 7)}`;
    };
    section('Per hari (mulai 07:00 WIB · hari pertama & hari ini belum penuh)', c.days, ddmm);
    section('Per aset', c.assets, (k) => k);
    section('Per durasi', c.durations, dur);
    section('Harga beli', c.bands, (k) => k);
    if (!c.keys.includes('outside')) L.push(`${name}: belum ada posisi yang selesai di ${hours} jam terakhir.`);
    L.push('ROI = untung per $1 modal: cara paling adil membandingkan bot yang besar taruhannya berbeda.');
  }
  if (d.losses.length) {
    L.push('', `Kalah terbesar ${name}:`);
    for (const l of d.losses) L.push(`  ${l.at ? (hours > 24 ? wib(l.at) : hhmm(l.at) + ' WIB') + ' ' : ''}${l.asset} ${dur(l.durationSec)}: ${usd(l.pnl)}${l.accounts > 1 ? ` (${l.accounts} akun)` : ''}`);
  }
  if (d.shared) L.push(`${d.shared} posisi ${name} di market yang juga dibeli bot ini (dihitung: angka resmi dikurangi bagian bot ini; harga belinya tidak diketahui).`);
  if (sniperOff && c.keys.includes('sniper')) {
    L.push(`Sniper bot ini sekarang MATI (mode pantau): angka sniper di atas dari sebelum dimatikan. Yang sekarang bersaing dengan ${name}: Pembuka.`);
  }
  const unrec = tot[ps.at(-1).key].unrecorded;
  if (unrec.n) {
    L.push(
      '',
      `Catatan: ${unrec.n} market (7 hari, ${usd(unrec.pnl)}) dibeli bot ini tetapi strateginya tidak tercatat (mis. bot di-restart sebelum`,
      `market selesai). Posisinya cocok dengan order bot (arah & jumlah saham), jadi dihitung di baris "bot ini", bukan ${name}.`,
    );
  }
  const mixed = tot[ps.at(-1).key].mixed;
  if (mixed.n) {
    L.push(
      '',
      `Catatan: ${mixed.n} market (7 hari) dibeli bersama oleh bot ini dan ${name} sebelum pencatatan terpisah. Hasil gabungannya (${usd(mixed.pnl)})`,
      `masih dihitung di baris "bot ini" dan tidak bisa dipisah. Mulai versi ini bagian bot dicatat terpisah, jadi ke depan terpisah persis.`,
    );
  }
  return L.map((l) => l.trimEnd()).join('\n');
}

