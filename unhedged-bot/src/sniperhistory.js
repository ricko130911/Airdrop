// RIWAYAT: hasil uang asli per minggu & per strategi sejak bot pertama berjalan, plus rincian sniper
// (harga beli, besar taruhan, sisa detik, per hari). Tujuannya menjawab "dulu untung, kenapa sekarang rugi?"
// dengan angka: apa yang berubah antara minggu yang untung dan minggu yang rugi. Hanya membaca log.
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords, inMode } from './analytics.js';
import { SNIPE_REASON_LABEL } from './strategy.js';

const DAY = 86_400_000;
const WIB = 7 * 3600_000;
const BOT = new Set(['sniper', 'opener', 'late', 'cheap']);
const LABEL = { sniper: 'sniper', opener: 'pembuka', late: 'akhir', cheap: 'berbalik murah', model: 'model awal', manual: 'di luar bot' };

/**
 * Semua posisi (bukan probe) yang sudah selesai sejak sinceMs, semua akun: uang asli ('live') atau simulasi ('sim').
 * Posisi yang tercatat "di luar bot" di market yang dikirimi order sniper (sisi sama) dihitung sniper:
 * itu terjadi bila bot di-restart sebelum market selesai.
 */
export function collectHistory(accounts, sinceMs = 0, { mode = 'live' } = {}) {
  const out = [];
  for (const a of accounts) {
    const sniperOrders = new Map(); // marketId -> { side, fast }
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'order' && inMode(r, mode) && r.marketId && r.strategy === 'sniper' && !r.probe) {
        const prev = sniperOrders.get(r.marketId);
        if (!prev) sniperOrders.set(r.marketId, { side: r.side, fast: !!r.fast });
        else if (r.fast && prev.side === r.side) prev.fast = true; // salah satu order di market ini kilat
        return;
      }
      if (!isSettleRecord(r) || !inMode(r, mode)) return;
      const endMs = Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts);
      if (!(endMs >= sinceMs)) return;
      for (const t of tradesFromRecords([r])) {
        if (t.probe) continue;
        const o = sniperOrders.get(r.marketId);
        const sameSide = o?.side === t.side;
        const strategy = !BOT.has(t.strategy) && t.strategy !== 'model' && sameSide ? 'sniper' : t.strategy;
        // kilat: true/false bila order sniper tercatat, null bila tidak (mis. log lama)
        const fast = strategy === 'sniper' && sameSide ? o.fast : null;
        out.push({ ...t, strategy, fast, account: a.name, endMs });
      }
    });
  }
  return out.sort((x, y) => x.endMs - y.endMs);
}

/** Ringkasan sekumpulan posisi: jumlah, menang, hasil, harga & taruhan rata-rata, rata-rata menang/kalah. */
export function stats(list) {
  const n = list.length;
  let wins = 0;
  let pnl = 0;
  let cost = 0;
  let qty = 0;
  let px = 0;
  let winSum = 0;
  let lossSum = 0;
  let worst = 0;
  for (const t of list) {
    pnl += t.pnl;
    cost += t.cost;
    qty += t.quantity;
    px += t.price;
    if (t.won) {
      wins++;
      winSum += t.pnl;
    } else lossSum += t.pnl;
    worst = Math.min(worst, t.pnl);
  }
  const losses = n - wins;
  return {
    n,
    wins,
    losses,
    pnl,
    cost,
    winrate: n ? wins / n : null,
    // Win rate minimum agar impas = biaya per kontrak (harga + fee), dibobot jumlah kontrak
    breakeven: qty > 0 ? cost / qty : null,
    avgPrice: n ? px / n : null,
    avgStake: n ? cost / n : null,
    avgWin: wins ? winSum / wins : null,
    avgLoss: losses ? lossSum / losses : null,
    worst,
    // Berapa kemenangan rata-rata yang dihapus oleh SATU kekalahan rata-rata
    winsPerLoss: wins && losses && winSum > 0 ? -lossSum / losses / (winSum / wins) : null,
  };
}

/** Awal minggu (Senin 00:00 WIB) dalam ms UTC. */
export function weekStartMs(ms) {
  const d = Math.floor((ms + WIB) / DAY);
  return (d - ((d + 3) % 7)) * DAY - WIB; // 1 Jan 1970 = Kamis
}

const dayStartMs = (ms) => Math.floor((ms + WIB) / DAY) * DAY - WIB;

function groupBy(list, keyFn) {
  const m = new Map();
  for (const t of list) {
    const k = keyFn(t);
    if (k === null || k === undefined) continue;
    if (!m.has(k)) m.set(k, []);
    m.get(k).push(t);
  }
  return m;
}

const PRICE_BUCKETS = [
  { label: '< 0.85', test: (p) => p < 0.85 },
  { label: '0.85-0.90', test: (p) => p >= 0.85 && p < 0.9 },
  { label: '0.90-0.93', test: (p) => p >= 0.9 && p < 0.93 },
  { label: '0.93-0.95', test: (p) => p >= 0.93 && p < 0.95 },
  { label: '0.95-0.97', test: (p) => p >= 0.95 && p < 0.97 },
  { label: '>= 0.97', test: (p) => p >= 0.97 },
];
const STAKE_BUCKETS = [
  { label: '<= $5', test: (c) => c <= 5.5 },
  { label: '$5-10', test: (c) => c > 5.5 && c <= 10.5 },
  { label: '$10-20', test: (c) => c > 10.5 && c <= 20.5 },
  { label: '$20-30', test: (c) => c > 20.5 && c <= 31 },
  { label: '> $30', test: (c) => c > 31 },
];
const LEFT_BUCKETS = [
  { label: '<= 10 dtk', test: (s) => s <= 10 },
  { label: '11-20 dtk', test: (s) => s > 10 && s <= 20 },
  { label: '21-30 dtk', test: (s) => s > 20 && s <= 30 },
  { label: '31-45 dtk', test: (s) => s > 30 && s <= 45 },
  { label: '> 45 dtk', test: (s) => s > 45 },
];

function bucketRows(list, buckets, valueFn) {
  return buckets
    .map((b) => ({ label: b.label, ...stats(list.filter((t) => Number.isFinite(valueFn(t)) && b.test(valueFn(t)))) }))
    .filter((r) => r.n > 0);
}

/** Susun semua angka laporan riwayat. */
export function summarizeHistory(trades, { nowMs = Date.now(), days = 14 } = {}) {
  const strategies = [...new Set(trades.map((t) => t.strategy))].sort((a, b) => (a === 'sniper' ? -1 : b === 'sniper' ? 1 : a.localeCompare(b)));
  const total = strategies.map((s) => ({ strategy: s, ...stats(trades.filter((t) => t.strategy === s)) }));
  const weeks = [...groupBy(trades, (t) => weekStartMs(t.endMs)).entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([start, list]) => ({
      start,
      all: stats(list),
      by: Object.fromEntries(strategies.map((s) => [s, stats(list.filter((t) => t.strategy === s))])),
    }));
  const sn = trades.filter((t) => t.strategy === 'sniper');
  const since = dayStartMs(nowMs) - (days - 1) * DAY;
  const daily = [...groupBy(sn.filter((t) => t.endMs >= since), (t) => dayStartMs(t.endMs)).entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([start, list]) => ({ start, ...stats(list) }));
  return {
    strategies,
    total,
    weeks,
    sniper: stats(sn),
    byPrice: bucketRows(sn, PRICE_BUCKETS, (t) => t.price),
    byStake: bucketRows(sn, STAKE_BUCKETS, (t) => t.cost),
    byLeft: bucketRows(sn, LEFT_BUCKETS, (t) => t.secondsLeft),
    byMode: [
      { label: 'kilat ⚡', ...stats(sn.filter((t) => t.fast === true)) },
      { label: 'biasa', ...stats(sn.filter((t) => t.fast === false)) },
      { label: 'tak tercatat', ...stats(sn.filter((t) => t.fast !== true && t.fast !== false)) },
    ].filter((r) => r.n > 0),
    byAsset: [...groupBy(sn, (t) => t.asset).entries()].map(([label, list]) => ({ label, ...stats(list) })).sort((a, b) => b.pnl - a.pnl),
    daily,
    days,
    firstMs: trades[0]?.endMs ?? null,
  };
}

const usd = (x) => (Number.isFinite(x) ? `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}` : '-');
const pct = (x, d = 1) => (Number.isFinite(x) ? `${(x * 100).toFixed(d)}%` : '-');
const ddmm = (ms) => new Date(ms + WIB).toISOString().slice(5, 10).replace(/^(\d\d)-(\d\d)$/, '$2/$1');

function row(label, s) {
  return (
    `  ${label.padEnd(12)} ${String(s.n).padStart(5)} posisi · menang ${pct(s.winrate).padStart(6)} (perlu ${pct(s.breakeven).padStart(6)})` +
    ` · harga ${Number.isFinite(s.avgPrice) ? s.avgPrice.toFixed(3) : '-'} · taruhan ${Number.isFinite(s.avgStake) ? '$' + s.avgStake.toFixed(2) : '-'}` +
    ` · menang rata ${usd(s.avgWin)} · kalah rata ${usd(s.avgLoss)} · hasil ${usd(s.pnl)}`
  );
}

export function formatHistory(h, mode = 'live') {
  const L = [];
  L.push(`RIWAYAT HASIL ${mode === 'sim' ? 'SIMULASI' : 'UANG ASLI'} · semua akun · sejak ${h.firstMs ? ddmm(h.firstMs) : '-'} · hanya membaca`);
  L.push('("perlu" = win rate minimum agar impas pada harga beli itu, sudah termasuk fee)');
  if (!h.total.length) {
    L.push('Belum ada posisi yang selesai.');
    return L.join('\n');
  }
  L.push('');
  L.push('TOTAL PER STRATEGI:');
  for (const s of h.total) L.push(row(LABEL[s.strategy] ?? s.strategy, s));
  L.push(`  ${'SEMUA'.padEnd(12)} hasil ${usd(h.total.reduce((a, s) => a + s.pnl, 0))}`);

  L.push('');
  L.push('PER MINGGU (Senin-Minggu, WIB) · hasil tiap strategi:');
  for (const w of h.weeks) {
    const parts = h.strategies.filter((s) => w.by[s].n).map((s) => `${LABEL[s] ?? s} ${w.by[s].n}x ${usd(w.by[s].pnl)}`);
    L.push(`  ${ddmm(w.start)}-${ddmm(w.start + 6 * DAY)}  total ${usd(w.all.pnl).padStart(9)} · ${parts.join(' · ')}`);
  }

  const s = h.sniper;
  L.push('');
  if (!s.n) {
    L.push('SNIPER: belum ada tembakan sniper yang selesai.');
    return L.join('\n');
  }
  L.push('SNIPER PER MINGGU:');
  for (const w of h.weeks) if (w.by.sniper?.n) L.push(row(`${ddmm(w.start)}-${ddmm(w.start + 6 * DAY)}`, w.by.sniper));
  if (h.byMode.length) {
    L.push('');
    L.push('SNIPER KILAT ⚡ (tembak saat penjual muncul) vs BIASA (semua waktu):');
    for (const r of h.byMode) L.push(row(r.label, r));
  }
  L.push('');
  L.push('SNIPER PER HARGA BELI (semua waktu):');
  for (const r of h.byPrice) L.push(row(r.label, r));
  L.push('');
  L.push('SNIPER PER BESAR TARUHAN (semua waktu):');
  for (const r of h.byStake) L.push(row(r.label, r));
  if (h.byLeft.length) {
    L.push('');
    L.push('SNIPER PER SISA DETIK SAAT TERISI (semua waktu):');
    for (const r of h.byLeft) L.push(row(r.label, r));
  }
  L.push('');
  L.push('SNIPER PER ASET (semua waktu):');
  for (const r of h.byAsset) L.push(row(r.label, r));
  L.push('');
  L.push(`SNIPER PER HARI (${h.days} hari terakhir):`);
  if (!h.daily.length) L.push('  (tidak ada tembakan)');
  for (const d of h.daily) L.push(row(ddmm(d.start), d));
  L.push('');
  L.push(
    `Inti sniper: ${s.n} posisi, menang ${pct(s.winrate)}, hasil ${usd(s.pnl)}. Rata-rata menang ${usd(s.avgWin)}, rata-rata kalah ${usd(s.avgLoss)}` +
      (Number.isFinite(s.winsPerLoss) ? ` → 1 kekalahan menghapus ±${Math.round(s.winsPerLoss)} kemenangan.` : '.'),
  );
  return L.join('\n');
}

// ---------------------------------------------------------------------------------------------------------
// KENAPA SNIPER (TIDAK) MENEMBAK: tiap round yang dipantau tiap akun digolongkan dari catatan "scan" sniper
// di catatan settle (peluang tertinggi, penjual terbaik saat yakin, alasan tidak menembak).

const ROUND_CATS = [
  { key: 'fired', short: 'tembak', label: 'tembak = sniper mengirim order' },
  { key: 'held', short: 'posisi', label: 'posisi = sudah ada posisi (pembuka / di luar bot), sniper tidak dievaluasi' },
  { key: 'idle', short: 'tak-eval', label: 'tak-eval = tidak ada data sniper (posisi bot lain, rem harian, atau bot mati)' },
  { key: 'unsure', short: 'tak-yakin', label: 'tak-yakin = peluang tidak pernah mencapai batas yakin' },
  { key: 'noSeller', short: 'tanpa-jual', label: 'tanpa-jual = yakin, tapi tidak ada penjual di sisi pemenang' },
  { key: 'pricey', short: 'jual>max', label: 'jual>max = yakin, penjual termurah di atas harga maksimal sniper' },
  { key: 'blocked', short: 'ditahan', label: 'ditahan = penjual <= harga maksimal ada, tapi syarat lain menahan' },
];
// Alasan yang bukan "penahan" (tidak menjelaskan kenapa penjual yang ada tidak dibeli)
const PASSIVE = new Set(['unsure', 'no_ask', 'no_prob', 'data']);

/** Golongkan satu catatan settle: { cat, reason } (reason = alasan penahan teratas untuk 'blocked'). */
export function roundCategory(r, { maxPrice = 0.97, minProb = 0.97 } = {}) {
  const scan = r.scan && r.scan.ticks > 0 ? r.scan : null;
  const strat = r.paper?.strategy;
  if (scan?.fired || strat === 'sniper') return { cat: 'fired' };
  if (!scan) return { cat: r.paper ? 'held' : 'idle' };
  const b = scan.bestEligible;
  if (b) {
    if (b.ask > maxPrice + 1e-9) return { cat: 'pricey' };
    // Mode pantau: sniper AKAN menembak di round ini (semua syarat & pengaman lolos) tapi dimatikan
    if (scan.reasons?.off > 0) return { cat: 'blocked', reason: 'off' };
    const top = Object.entries(scan.reasons ?? {})
      .filter(([k]) => !PASSIVE.has(k))
      .sort((x, y) => y[1] - x[1])[0];
    return { cat: 'blocked', reason: top ? top[0] : 'lain' };
  }
  return { cat: (scan.maxProb ?? 0) < minProb ? 'unsure' : 'noSeller' };
}

/** Hitung golongan round per hari (WIB) sejak sinceMs, semua akun. */
export function collectRoundCauses(accounts, sinceMs, opts = {}) {
  const days = new Map(); // dayStart -> { n, cats, reasons }
  for (const a of accounts) {
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind !== 'settle' || !inMode(r, opts.mode)) return;
      const endMs = Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts);
      if (!(endMs >= sinceMs)) return;
      const k = dayStartMs(endMs);
      if (!days.has(k)) days.set(k, { n: 0, cats: {}, reasons: {} });
      const d = days.get(k);
      const { cat, reason } = roundCategory(r, opts);
      d.n++;
      d.cats[cat] = (d.cats[cat] ?? 0) + 1;
      if (reason) d.reasons[reason] = (d.reasons[reason] ?? 0) + 1;
    });
  }
  return [...days.entries()].sort((x, y) => x[0] - y[0]).map(([start, d]) => ({ start, ...d }));
}

export function formatRoundCauses(rows, { maxPrice = 0.97 } = {}) {
  const L = [];
  L.push(`KENAPA SNIPER (TIDAK) MENEMBAK · per hari · 1 hitungan = 1 round di 1 akun · harga maksimal ${maxPrice}`);
  if (!rows.length) {
    L.push('  (tidak ada round)');
    return L.join('\n');
  }
  const w = 11;
  L.push(`  ${'Tanggal'.padEnd(7)} ${'Round'.padStart(6)} ` + ROUND_CATS.map((c) => c.short.padStart(w)).join('') + '  alasan ditahan teratas');
  for (const d of rows) {
    const cells = ROUND_CATS.map((c) => String(d.cats[c.key] ?? 0).padStart(w)).join('');
    const top = Object.entries(d.reasons)
      .sort((x, y) => y[1] - x[1])
      .slice(0, 2)
      .map(([k, n]) => `${SNIPE_REASON_LABEL[k] ?? k} ${n}`)
      .join(', ');
    L.push(`  ${ddmm(d.start).padEnd(7)} ${String(d.n).padStart(6)} ${cells}  ${top}`.trimEnd());
  }
  for (const c of ROUND_CATS) L.push(`  ${c.label}`);
  return L.join('\n');
}
