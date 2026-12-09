// CEK AKURASI TWAP 60 DETIK: TWAP hitungan bot dibandingkan dengan harga RESMI Unhedged
// (priceReferences.start / end) di market yang sudah selesai. Hanya membaca, tidak membeli.
import path from 'node:path';
import { resolverInfo, priceSourceOf } from './markets.js';
import { collectFeed } from './radar.js';
import { forEachRecord } from './analytics.js';
import { parseQuestion } from './outside.js';

const ASSETS = ['BTC', 'ETH', 'SOL', 'CC'];
const EXACT = 1e-9; // selisih relatif di bawah ini dianggap sama persis
const toNum = (v) => {
  if (v === undefined || v === null || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};
const endOf = (m) => Date.parse(m?.endTime ?? m?.scheduledResolutionTime ?? '') || null;

/** Jendela TWAP resmi yang sudah final di market: harga awal (acuan) & harga akhir. */
export function twapWindows(m) {
  const refs = m?.priceReferences ?? {};
  const rc = m?.autoResolution?.resolverConfig ?? {};
  const avg = resolverInfo(m).averagingSeconds || 60;
  const out = [];
  for (const kind of ['start', 'end']) {
    const r = refs[kind];
    if (!r || String(r.status ?? '').toLowerCase() !== 'final') continue;
    const official = toNum(r.priceUsd);
    const boundaryMs = Date.parse(r.boundaryAt ?? '') || null;
    if (official === null || !boundaryMs) continue;
    const windowStartMs = Date.parse(r.windowStart ?? '') || boundaryMs - avg * 1000;
    out.push({ kind, asset: String(r.asset ?? rc.asset ?? '').toUpperCase(), source: r.source ?? null, official, windowStartMs, boundaryMs });
  }
  return out;
}

const isBybit = (w) => /bybit/i.test(w.source ?? '');

/**
 * Hitung ulang TWAP dari data bursa yang sama untuk market yang sudah selesai, lalu bandingkan dengan harga resmi.
 * Sumber Bybit (CC) tidak bisa dihitung ulang setelah lewat: trade per detik hanya tersedia sebentar.
 */
export async function recomputeTwaps({ api, prices, sinceMs, nowMs = Date.now(), maxMarkets = 150, concurrency = 4 }) {
  const { markets } = await collectFeed(api, { status: 'RESOLVED', sort: 'ending_latest' }, { maxPages: 15, since: sinceMs });
  const list = markets
    .filter((m) => ASSETS.includes(parseQuestion(m.question ?? m._groupTitle ?? '').asset) && parseQuestion(m.question ?? '').durationSec)
    .sort((a, b) => (endOf(b) ?? 0) - (endOf(a) ?? 0))
    .slice(0, maxMarkets);

  // Feed kadang tidak membawa priceReferences: ambil detail market seperlunya
  for (const [i, m] of list.entries()) {
    if (m.priceReferences?.end) continue;
    try {
      const res = await api.market(m.id);
      list[i] = { ...m, ...(res?.market ?? res ?? {}) };
    } catch {
      /* lewati */
    }
  }

  const cache = new Map();
  const ours = (asset, w) => {
    const key = `${asset}:${w.windowStartMs}:${w.boundaryMs}`;
    if (!cache.has(key)) cache.set(key, prices.secondCloses(asset, w.windowStartMs, w.boundaryMs).catch((e) => ({ sum: 0, count: 0, source: 'gagal', error: e.message })));
    return cache.get(key);
  };

  const rows = [];
  const tasks = [];
  for (const m of list) {
    const { asset, durationSec } = parseQuestion(m.question ?? '');
    const src = priceSourceOf(m, asset);
    if (src) prices.setAssetSource?.(asset, src);
    for (const w of twapWindows(m)) {
      const row = { marketId: m.id, asset, durationSec, endMs: endOf(m), kind: w.kind, official: w.official, source: w.source, expected: Math.round((w.boundaryMs - w.windowStartMs) / 1000) };
      rows.push(row);
      if (isBybit(w)) {
        row.skip = 'bybit';
        continue;
      }
      tasks.push(async () => {
        const c = await ours(asset, w);
        row.count = c.count;
        row.oursSource = c.source;
        if (!c.count || c.count < row.expected * 0.9) row.skip = 'data';
        else row.ours = c.sum / c.count;
      });
    }
  }
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.max(1, concurrency) }, async () => {
      while (next < tasks.length) await tasks[next++]();
    }),
  );
  return { rows, markets: list.length };
}

/** TWAP akhir yang dicatat bot sendiri saat market selesai (field twap60 di catatan settle; termasuk CC). */
export function loggedTwaps(logDirs, sinceMs) {
  const byMarket = new Map();
  for (const dir of logDirs) {
    forEachRecord(path.join(dir, 'decisions.jsonl'), (r) => {
      if (r?.kind !== 'settle' || !r.twap60 || !Number.isFinite(r.twap60.ours) || (r.endMs ?? 0) < sinceMs) return;
      const prev = byMarket.get(r.marketId);
      if (prev && Number.isFinite(prev.official)) return;
      const { durationSec } = parseQuestion(r.question ?? '');
      byMarket.set(r.marketId, {
        marketId: r.marketId,
        asset: r.asset,
        durationSec: r.durationSec ?? durationSec,
        endMs: r.endMs,
        kind: 'end',
        ours: r.twap60.ours,
        count: r.twap60.count,
        expected: r.twap60.expected ?? 60,
        oursSource: r.twap60.source,
        official: toNum(r.twap60.official),
        strike: toNum(r.strike?.value),
        skip: r.twap60.count < (r.twap60.expected ?? 60) * 0.9 ? 'data' : undefined,
      });
    });
  }
  return [...byMarket.values()];
}

/** Lengkapi harga resmi yang belum tercatat (mis. hasil resmi keluar setelah catatan dibuat). */
export async function fillOfficial(api, rows, { max = 60 } = {}) {
  let n = 0;
  for (const r of rows) {
    if (Number.isFinite(r.official) && Number.isFinite(r.strike)) continue;
    if (n++ >= max) break;
    try {
      const res = await api.market(r.marketId);
      const info = resolverInfo(res?.market ?? res);
      if (!Number.isFinite(r.official) && info.endStatus === 'final') r.official = info.endPrice;
      if (!Number.isFinite(r.strike) && info.threshold !== null) r.strike = info.threshold;
    } catch {
      /* lewati */
    }
  }
  return rows;
}

const blank = () => ({ n: 0, exact: 0, sumAbs: 0, max: 0, maxRow: null, skipBybit: 0, skipData: 0 });

/** Ringkasan per aset + kecocokan pemenang (UP/DOWN) dengan hasil resmi. */
export function summarizeTwapCheck(rows, strikes = new Map()) {
  const byAsset = new Map();
  for (const r of rows) {
    const s = byAsset.get(r.asset) ?? blank();
    byAsset.set(r.asset, s);
    if (r.skip === 'bybit') s.skipBybit++;
    else if (r.skip === 'data' || !Number.isFinite(r.ours)) s.skipData++;
    if (r.skip || !Number.isFinite(r.ours) || !Number.isFinite(r.official) || !r.official) continue;
    const rel = Math.abs(r.ours - r.official) / r.official;
    r.rel = rel;
    s.n++;
    if (rel < EXACT) s.exact++;
    s.sumAbs += rel;
    if (rel >= s.max) {
      s.max = rel;
      s.maxRow = r;
    }
  }
  // Pemenang: harga akhir >= harga acuan = UP (aturan Unhedged). Acuan = harga awal resmi.
  const known = new Map([...strikesFrom(rows), ...strikes]);
  const winners = { n: 0, same: 0, diffs: [] };
  for (const r of rows) {
    if (r.kind !== 'end' || r.skip || !Number.isFinite(r.ours) || !Number.isFinite(r.official)) continue;
    const strike = Number.isFinite(r.strike) ? r.strike : known.get(r.marketId);
    if (!Number.isFinite(strike)) continue;
    winners.n++;
    const officialUp = r.official >= strike;
    const oursUp = r.ours >= strike;
    if (officialUp === oursUp) winners.same++;
    else winners.diffs.push({ ...r, strike, officialUp, oursUp });
  }
  return { byAsset, winners };
}

/** Harga acuan resmi (start) per market dari baris hitung ulang. */
export function strikesFrom(rows) {
  const out = new Map();
  for (const r of rows) if (r.kind === 'start' && Number.isFinite(r.official)) out.set(r.marketId, r.official);
  return out;
}

const pct = (x) => `${(x * 100).toFixed(5)}%`;
const hhmm = (ms) => (ms ? `${new Date(ms + 7 * 3600_000).toISOString().slice(11, 16)} WIB` : '?');
const dur = (s) => (!s ? '?' : s >= 3600 ? `${s / 3600} jam` : `${s / 60} mnt`);
const px = (x) => (Number.isFinite(x) ? (x >= 100 ? x.toFixed(2) : x.toFixed(5)) : '?');

function assetLines(sum, L, { bybitNote }) {
  for (const a of ASSETS) {
    const s = sum.byAsset.get(a);
    if (!s) continue;
    if (!s.n) {
      if (s.skipBybit) L.push(`   ${a.padEnd(4)} ${bybitNote}`);
      else if (s.skipData) L.push(`   ${a.padEnd(4)} ${s.skipData} harga tidak bisa dihitung (data per detik kurang)`);
      continue;
    }
    const extra = s.skipData ? ` · ${s.skipData} dilewati (data kurang)` : '';
    L.push(`   ${a.padEnd(4)} ${s.n} harga · sama persis ${s.exact}/${s.n} · selisih rata² ${pct(s.sumAbs / s.n)} · terbesar ${pct(s.max)}${extra}`);
    if (s.max >= 1e-6 && s.maxRow) {
      const r = s.maxRow;
      L.push(`        terbesar: ${hhmm(r.endMs)} ${a} ${dur(r.durationSec)} (${r.kind === 'start' ? 'acuan' : 'akhir'}) resmi ${px(r.official)} vs bot ${px(r.ours)}`);
    }
  }
}

function winnerLines(w, L) {
  if (!w.n) return;
  L.push(`   Pemenang UP/DOWN sama dengan hasil resmi: ${w.same}/${w.n} (${((w.same / w.n) * 100).toFixed(1)}%)`);
  for (const d of w.diffs.slice(0, 5)) {
    L.push(`     beda: ${hhmm(d.endMs)} ${d.asset} ${dur(d.durationSec)}: resmi ${d.officialUp ? 'UP' : 'DOWN'} ${px(d.official)} vs bot ${px(d.ours)} (acuan ${px(d.strike)})`);
  }
}

/** Teks laporan perintah cek-twap. */
export function formatTwapCheck({ hours, recomputed, logged }) {
  const L = [];
  L.push(`CEK AKURASI TWAP 60 DETIK · ${hours} jam terakhir (hanya membaca)`);
  L.push('TWAP hitungan bot dibandingkan dengan harga RESMI Unhedged di market yang sudah selesai.');
  L.push('');
  const rs = recomputed.summary;
  const rN = [...rs.byAsset.values()].reduce((a, s) => a + s.n, 0);
  L.push(`1) Dihitung ulang dari data bursa yang sama (Binance 1 detik), ${recomputed.markets} market:`);
  if (recomputed.error) L.push(`   gagal: ${recomputed.error}`);
  else if (!recomputed.markets) L.push('   tidak ada market selesai di jendela ini');
  assetLines(rs, L, { bybitNote: 'tidak bisa dihitung ulang: trade Bybit per detik hanya tersedia ~15 menit (lihat bagian 2)' });
  winnerLines(rs.winners, L);
  L.push('');
  const ls = logged.summary;
  const lN = [...ls.byAsset.values()].reduce((a, s) => a + s.n, 0);
  L.push(`2) Dicatat bot sendiri saat market selesai (semua aset, termasuk CC), ${logged.rows.length} market:`);
  if (!logged.rows.length) L.push('   belum ada data: catatan ini mulai terisi setelah update ini berjalan (cek lagi 1-2 jam lagi)');
  assetLines(ls, L, { bybitNote: '' });
  winnerLines(ls.winners, L);
  L.push('');

  const all = [...rs.byAsset.values(), ...ls.byAsset.values()].filter((s) => s.n);
  const maxRel = Math.max(0, ...all.map((s) => s.max));
  const diffs = rs.winners.diffs.length + ls.winners.diffs.length;
  if (!rN && !lN) L.push('Kesimpulan: belum ada data untuk dibandingkan.');
  else if (maxRel < 1e-6 && !diffs) L.push('Kesimpulan: AKURAT. TWAP hitungan bot sama dengan harga resmi Unhedged.');
  else if (maxRel < 5e-4 && !diffs) L.push(`Kesimpulan: AKURAT untuk dipakai. Selisih terbesar hanya ${pct(maxRel)} dan pemenang UP/DOWN selalu sama dengan hasil resmi.`);
  else L.push(`Kesimpulan: ada selisih (terbesar ${pct(maxRel)}${diffs ? `, ${diffs} beda pemenang` : ''}). Periksa baris di atas.`);
  L.push('Catatan dashboard: sebelum 60 detik terakhir angka TWAP adalah PERKIRAAN (rata-rata 60 dtk terakhir);');
  L.push('di 60 detik terakhir angka = TWAP resmi yang sedang berjalan, dan berhenti di ±56/60 dtk karena bot berhenti menghitung ±4 dtk sebelum tutup.');
  return L.map((l) => l.trimEnd()).join('\n');
}
