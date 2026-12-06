// RADAR pasar Unhedged (hanya membaca, tidak membeli).
//
// Menjawab satu pertanyaan: DI MANA masih ada pembeli & penjual di Unhedged?
//  - semua market (semua kategori & tipe) yang aktif sekarang + yang selesai dalam N jam terakhir
//  - seri crypto Up/Down yang diikuti bot (berapa market yang benar-benar ada transaksinya)
//  - ronde CTM (tebak harga) beserta jumlah peserta & pool
// Dipakai untuk memutuskan ke mana bot sebaiknya diarahkan saat market yang biasa sepi.
import { flattenFeed, marketType } from './markets.js';

const num = (v) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
};
const timeOf = (m) => Date.parse(m?.endTime ?? m?.scheduledResolutionTime ?? m?.resolutionTime ?? m?.resolvesAt ?? '') || null;

/** Kunci "seri" market: judul tanpa jam/tanggal, agar market berulang (mis. tiap 5 menit) tergabung. */
export function seriesKey(m) {
  const t = String(m?._groupTitle ?? m?.question ?? m?.title ?? m?.slug ?? '?');
  return t
    .replace(/\b\d{1,2}:\d{2}(:\d{2})?\s*(AM|PM)?\b/gi, '')
    .replace(/\b\d{4}-\d{2}-\d{2}(T[\d:.]+Z?)?\b/g, '')
    .replace(/\b(jan|feb|mar|apr|may|mei|jun|jul|aug|agu|sep|oct|okt|nov|dec|des)[a-z]*\.?\s+\d{1,2}(,?\s*\d{4})?\b/gi, '')
    .replace(/\s*[-–·|,]\s*$/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/** Ringkasan aktivitas satu market dari data feed. */
export function marketActivity(m) {
  const ob = m?.orderBookStats ?? {};
  const type = marketType(m);
  return {
    id: m.id,
    type,
    category: String(m.category ?? '-').toLowerCase(),
    series: seriesKey(m),
    question: m.question ?? m.title ?? m._groupTitle ?? '?',
    status: String(m.status ?? '?').toUpperCase(),
    endMs: timeOf(m),
    trades: num(ob.tradeCount),
    volume: num(ob.totalVolume),
    // Untuk market ORDER_BOOK, totalPool = volume; pool hanya berarti untuk PARIMUTUEL
    pool: type === 'PARIMUTUEL' ? num(m.totalPool) : 0,
    bets: num(m.betCount),
  };
}

/**
 * Ambil feed halaman demi halaman.
 * `since` (ms): berhenti bila satu halaman penuh berisi market yang selesai sebelum waktu itu
 * (dipakai dengan sort=ending_latest untuk market yang sudah selesai).
 */
export async function collectFeed(api, params, { maxPages = 30, since = null } = {}) {
  const found = new Map();
  let meta = null;
  let pages = 0;
  let reachedSince = false; // sudah melihat market yang lebih tua dari jendela (data lengkap sampai awal jendela)
  for (let page = 0; page < maxPages; page++) {
    const res = await api.feed({ ...params, limit: 100, offset: page * 100 });
    pages++;
    if (!meta) meta = { total: res?.total ?? null, activeCount: res?.activeCount ?? null, endedCount: res?.endedCount ?? null, resolvedCount: res?.resolvedCount ?? null };
    const items = res?.items ?? [];
    const ms = flattenFeed(items);
    let older = 0;
    for (const m of ms) {
      if (!m?.id) continue;
      const t = timeOf(m);
      if (since !== null && t !== null && t < since) {
        older++;
        reachedSince = true;
        continue;
      }
      found.set(m.id, m);
    }
    if (items.length < 100) break;
    if (since !== null && ms.length > 0 && older === ms.length) break;
  }
  return { markets: [...found.values()], meta, pages, reachedSince };
}

/** Ambil ronde CTM (tebak harga). Mengembalikan [] bila endpoint tidak tersedia. */
export async function collectCtm(api, { since, maxPages = 10 } = {}) {
  const out = new Map();
  let error = null;
  try {
    const open = await api.ctmRounds({ status: 'OPEN,HEATMAP,LOCKED', limit: 100 });
    for (const r of open?.rounds ?? []) if (r?.id) out.set(r.id, r);
    for (let page = 0; page < maxPages; page++) {
      const res = await api.ctmRounds({ status: 'RESOLVED', sort: 'desc', limit: 100, offset: page * 100 });
      const rounds = res?.rounds ?? [];
      let older = 0;
      for (const r of rounds) {
        const t = Date.parse(r?.resolvesAt ?? r?.resolvedAt ?? '') || null;
        if (since !== null && t !== null && t < since) {
          older++;
          continue;
        }
        if (r?.id) out.set(r.id, r);
      }
      if (rounds.length < 100 || (rounds.length && older === rounds.length)) break;
    }
  } catch (e) {
    error = e.message;
  }
  return { rounds: [...out.values()], error };
}

function addTo(map, key, a, extra = {}) {
  const g = map.get(key) ?? { key, markets: 0, withTrades: 0, trades: 0, volume: 0, pool: 0, bets: 0, active: 0, ...extra };
  g.markets++;
  if (a.trades > 0 || a.bets > 0) g.withTrades++;
  g.trades += a.trades;
  g.volume += a.volume;
  g.pool += a.pool;
  g.bets += a.bets;
  if (a.status === 'ACTIVE') g.active++;
  map.set(key, g);
  return g;
}

/**
 * Jalankan radar.
 * @param {{api:any, cfg?:any, hours?:number, now?:()=>number, maxPages?:number}} o
 */
export async function runRadar({ api, cfg = {}, hours = 24, now = () => Date.now(), maxPages = 30, maxResolvedPages = 60 }) {
  const t0 = now();
  const since = t0 - hours * 3600_000;
  const active = await collectFeed(api, { status: 'ACTIVE', sort: 'ending_soonest' }, { maxPages });
  const ended = await collectFeed(api, { status: 'ENDED', sort: 'ending_latest' }, { maxPages: 5, since });
  let resolved = await collectFeed(api, { status: 'RESOLVED', sort: 'ending_latest' }, { maxPages: maxResolvedPages, since });
  // Bila urutan feed ternyata dari yang terlama, coba urutan 'newest'
  if (!resolved.markets.length && resolved.pages === 1) resolved = await collectFeed(api, { status: 'RESOLVED', sort: 'newest' }, { maxPages: maxResolvedPages, since });
  const ctm = await collectCtm(api, { since });
  const resolvedEnds = resolved.markets.map(timeOf).filter((t) => t !== null);
  const coverage = {
    resolved: resolved.markets.length,
    // Seberapa jauh ke belakang data market selesai benar-benar tercakup (batas halaman bisa memotongnya)
    hours: resolvedEnds.length ? (t0 - Math.min(...resolvedEnds)) / 3600_000 : 0,
    // Tidak pernah sampai ke market yang lebih tua dari jendela: batas halaman / batas data Unhedged memotongnya
    truncated: resolved.markets.length > 0 && !resolved.reachedSince,
  };

  const all = new Map();
  for (const m of [...active.markets, ...ended.markets, ...resolved.markets]) all.set(m.id, m);
  const acts = [...all.values()].map(marketActivity);

  const byCategory = new Map();
  const bySeries = new Map();
  for (const a of acts) {
    addTo(byCategory, a.category, a);
    addTo(bySeries, a.series, a, { type: a.type, category: a.category });
  }

  // Seri crypto Up/Down yang diikuti bot (aset dari ASSETS)
  const assets = (cfg.assets?.length ? cfg.assets : ['BTC', 'ETH', 'SOL', 'CC']).map((x) => String(x).toUpperCase());
  const crypto = [...bySeries.values()]
    .filter((g) => /up\s*(or|\/)\s*down/i.test(g.key) && assets.some((x) => new RegExp(`\\b${x}\\b`, 'i').test(g.key)))
    .sort((a, b) => b.trades - a.trades || b.markets - a.markets);

  // CTM per jenis ronde + aset
  const ctmGroups = new Map();
  for (const r of ctm.rounds) {
    const key = `${String(r.roundType ?? '?').toUpperCase()} ${String(r.asset ?? '?').toUpperCase()}`;
    const g = ctmGroups.get(key) ?? { key, rounds: 0, open: 0, predictions: 0, pool: 0, fee: null, withPlayers: 0 };
    g.rounds++;
    if (['OPEN', 'HEATMAP', 'LOCKED'].includes(String(r.status).toUpperCase())) g.open++;
    g.predictions += num(r.predictionCount);
    g.pool += num(r.totalPool);
    if (num(r.predictionCount) > 0) g.withPlayers++;
    if (g.fee === null && r.entryFeeBlind !== undefined) g.fee = num(r.entryFeeBlind);
    ctmGroups.set(key, g);
  }

  const totals = acts.reduce(
    (s, a) => ({ markets: s.markets + 1, active: s.active + (a.status === 'ACTIVE' ? 1 : 0), trades: s.trades + a.trades, bets: s.bets + a.bets, volume: s.volume + a.volume, pool: s.pool + a.pool }),
    { markets: 0, active: 0, trades: 0, bets: 0, volume: 0, pool: 0 },
  );

  return {
    at: t0,
    hours,
    coverage,
    totals,
    feedMeta: active.meta,
    pages: active.pages + ended.pages + resolved.pages,
    byType: countBy(acts, (a) => a.type),
    categories: [...byCategory.values()].sort((a, b) => b.trades + b.bets - (a.trades + a.bets) || b.markets - a.markets),
    top: [...bySeries.values()].filter((g) => g.trades + g.bets > 0).sort((a, b) => b.trades + b.bets - (a.trades + a.bets) || b.volume + b.pool - (a.volume + a.pool)).slice(0, 15),
    crypto,
    ctm: { error: ctm.error, groups: [...ctmGroups.values()].sort((a, b) => b.predictions - a.predictions || b.rounds - a.rounds) },
  };
}

function countBy(arr, f) {
  const out = {};
  for (const x of arr) out[f(x)] = (out[f(x)] ?? 0) + 1;
  return out;
}

const id = (x) => Math.round(x).toLocaleString('id-ID');
const money = (x) => (x >= 100 ? `$${id(x)}` : `$${x.toFixed(2)}`);
const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + '…' : s);

/** Laporan radar yang mudah dibaca (Bahasa Indonesia). */
export function formatRadar(r) {
  const L = [];
  const when = new Date(r.at).toISOString().slice(0, 16).replace('T', ' ');
  L.push(`📡 RADAR PASAR UNHEDGED · ${when} UTC · jendela ${r.hours} jam`);
  L.push(
    `Market diperiksa: ${id(r.totals.markets)} (aktif sekarang ${id(r.totals.active)}) · tipe: ${Object.entries(r.byType)
      .map(([k, v]) => `${k} ${id(v)}`)
      .join(', ') || '-'}`,
  );
  L.push(`Total aktivitas: ${id(r.totals.trades)} transaksi order book · ${id(r.totals.bets)} taruhan pool · volume ${money(r.totals.volume)} · pool ${money(r.totals.pool)}`);
  if (r.coverage) {
    // Feed Unhedged hanya memberi sekian ratus market selesai terakhir: sebutkan jam yang benar-benar tercakup
    L.push(
      `Market selesai dalam jendela: ${id(r.coverage.resolved)}` +
        (r.coverage.truncated ? ` (batas data Unhedged: hanya ~${r.coverage.hours.toFixed(1)} jam terakhir yang tercakup, bukan ${r.hours} jam)` : ''),
    );
  }

  L.push('', '== Per kategori (aktif + selesai dalam jendela) ==');
  L.push('kategori        market   ada trx  transaksi   taruhan   volume');
  for (const c of r.categories.slice(0, 12)) {
    L.push(`${cut(c.key, 14).padEnd(14)} ${id(c.markets).padStart(7)} ${id(c.withTrades).padStart(9)} ${id(c.trades).padStart(10)} ${id(c.bets).padStart(9)}  ${money(c.volume + c.pool).padStart(8)}`);
  }

  L.push('', '== Seri / market paling ramai ==');
  if (!r.top.length) L.push('(tidak ada satu pun market dengan transaksi atau taruhan)');
  else {
    L.push('transaksi  taruhan    volume  tipe         kategori   market  seri / pertanyaan');
    for (const g of r.top) {
      L.push(
        `${id(g.trades).padStart(9)} ${id(g.bets).padStart(8)} ${money(g.volume + g.pool).padStart(9)}  ${cut(g.type, 11).padEnd(11)}  ${cut(g.category, 9).padEnd(9)} ${id(g.markets).padStart(6)}  ${cut(g.key, 48)}`,
      );
    }
  }

  L.push('', '== Seri crypto Up/Down (yang diikuti bot) ==');
  if (!r.crypto.length) L.push('(tidak ditemukan)');
  else {
    L.push('seri                               market  ada trx  transaksi   volume');
    for (const g of r.crypto.slice(0, 16)) {
      L.push(`${cut(g.key, 34).padEnd(34)} ${id(g.markets).padStart(6)} ${id(g.withTrades).padStart(8)} ${id(g.trades).padStart(10)}  ${money(g.volume).padStart(8)}`);
    }
  }

  L.push('', '== CTM (tebak harga, sistem pool) ==');
  if (r.ctm.error) L.push(`(tidak bisa dibaca: ${cut(r.ctm.error, 90)})`);
  else if (!r.ctm.groups.length) L.push('(tidak ada ronde)');
  else {
    L.push('jenis & aset        ronde  berpeserta  peserta/ronde  pool/ronde  biaya masuk');
    for (const g of r.ctm.groups.slice(0, 12)) {
      L.push(
        `${cut(g.key, 18).padEnd(18)} ${id(g.rounds).padStart(6)} ${id(g.withPlayers).padStart(11)} ${(g.rounds ? g.predictions / g.rounds : 0).toFixed(1).padStart(14)} ${money(g.rounds ? g.pool / g.rounds : 0).padStart(11)}  ${g.fee === null ? '-' : money(g.fee)}`,
      );
    }
  }

  L.push('', '== Kesimpulan ==');
  for (const s of radarVerdict(r)) L.push(`• ${s}`);
  return L.join('\n');
}

/** Kesimpulan singkat dari hasil radar. */
export function radarVerdict(r) {
  const out = [];
  const cryptoTrades = r.crypto.reduce((s, g) => s + g.trades, 0);
  const cryptoMarkets = r.crypto.reduce((s, g) => s + g.markets, 0);
  const cryptoWith = r.crypto.reduce((s, g) => s + g.withTrades, 0);
  if (cryptoMarkets) {
    out.push(
      `Market crypto Up/Down yang diikuti bot: ${id(cryptoTrades)} transaksi di ${id(cryptoMarkets)} market (${id(cryptoWith)} market ada transaksinya) dalam ${r.hours} jam.`,
    );
  }
  const activity = r.totals.trades + r.totals.bets;
  if (activity < 20) out.push(`Seluruh Unhedged sangat sepi: hanya ${id(activity)} transaksi/taruhan dalam ${r.hours} jam. Tidak ada strategi yang bisa membeli kalau tidak ada penjual.`);
  const best = r.top[0];
  if (best && !(r.crypto.some((g) => g.key === best.key))) {
    out.push(`Paling ramai: "${cut(best.key, 60)}" (${best.type}, ${best.category}) · ${id(best.trades + best.bets)} transaksi/taruhan.`);
  }
  const ctmBest = r.ctm.groups[0];
  if (ctmBest && ctmBest.predictions > 0) out.push(`CTM paling ramai: ${ctmBest.key} · rata-rata ${(ctmBest.predictions / ctmBest.rounds).toFixed(1)} peserta per ronde.`);
  else if (!r.ctm.error) out.push('CTM: tidak ada peserta dalam jendela ini.');
  return out;
}
