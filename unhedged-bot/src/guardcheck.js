// CEK-PENGAMAN: uji pengaman sniper "data segar" (SNIPE_FRESH_GUARD) pada tembakan sniper yang SUDAH
// terjadi. Untuk tiap tembakan (BTC/ETH/SOL) diambil harga Binance per detik sampai detik tembakan, lalu
// dihitung: apakah pengaman akan menahan tembakan itu? Hasilnya: kekalahan yang tercegah vs kemenangan
// yang ikut hilang, untuk beberapa setelan. Hanya membaca log + data harga publik.
import path from 'node:path';
import { forEachRecord, isSettleRecord, tradesFromRecords, inMode } from './analytics.js';
import { freshCheck } from './sniperguard.js';

const BOT = new Set(['sniper', 'opener', 'late', 'cheap']);
const LOOKBACK_MS = 75_000;

/** Tembakan sniper (bukan probe) yang sudah selesai sejak sinceMs, semua akun: uang asli ('live') atau simulasi ('sim'). */
export function collectSniperShots(accounts, sinceMs, { mode = 'live' } = {}) {
  const out = [];
  for (const a of accounts) {
    const orders = new Map(); // marketId -> order sniper pertama
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'order' && inMode(r, mode) && r.marketId && r.strategy === 'sniper' && !r.probe) {
        if (!orders.has(r.marketId) && Date.parse(r.ts) >= sinceMs - 3600_000) orders.set(r.marketId, r);
        return;
      }
      if (!isSettleRecord(r) || !inMode(r, mode) || !orders.has(r.marketId)) return;
      const o = orders.get(r.marketId);
      const endMs = Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts);
      if (!(endMs >= sinceMs)) return;
      // Posisi bisa tercatat "di luar bot" bila bot di-restart sebelum market selesai: tetap tembakan sniper
      const t = tradesFromRecords([r]).find((x) => !x.probe && x.side === o.side && (x.strategy === 'sniper' || !BOT.has(x.strategy)));
      if (!t) return;
      const own = r.paper?.own?.quantity > 0 ? r.paper.own : null;
      out.push({
        account: a.name,
        marketId: r.marketId,
        asset: r.asset,
        side: o.side,
        shotMs: Date.parse(o.ts),
        secondsLeft: Number.isFinite(o.secondsLeft) ? o.secondsLeft : null,
        prob: Number.isFinite(o.prob) ? o.prob : null,
        price: Number.isFinite(o.price) ? o.price : t.price,
        fast: !!o.fast,
        endMs,
        strike: Number(r.strike?.value ?? o.strike?.value),
        won: t.won,
        pnl: own ? (t.won ? own.quantity : 0) - own.cost : t.pnl,
      });
    });
  }
  return out.sort((x, y) => x.shotMs - y.shotMs);
}

/** Ambil harga per detik (Binance) sampai detik tembakan untuk tiap tembakan. Aset non-Binance dilewati. */
export async function attachPaths(prices, shots, { concurrency = 4 } = {}) {
  const cache = new Map();
  let i = 0;
  const work = async () => {
    while (i < shots.length) {
      const s = shots[i++];
      const toMs = Math.floor(s.shotMs / 1000) * 1000;
      const fromMs = Math.min(toMs - LOOKBACK_MS, s.endMs - 60_000);
      const key = `${s.asset}:${fromMs}:${toMs}`;
      try {
        if (!cache.has(key)) cache.set(key, prices.binanceSecondPath(s.asset, fromMs, toMs));
        const r = await cache.get(key);
        if (!r) s.skip = 'bukan Binance';
        else if (r.closes.some((c) => !(c > 0))) s.skip = 'data tidak lengkap';
        else s.path = { closes: r.closes, fromMs, toMs };
      } catch (e) {
        s.skip = `gagal: ${e.message}`;
      }
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, concurrency) }, work));
  return shots;
}

/** Nilai pengaman untuk satu tembakan dengan setelan tertentu. */
export function judge(s, { minZ, momentumSec, momentumFrac }) {
  if (!s.path || !(s.strike > 0)) return null;
  return freshCheck({ closes: s.path.closes, fromMs: s.path.fromMs, nowMs: s.path.toMs, endMs: s.endMs, strike: s.strike, side: s.side, minZ, momentumSec, momentumFrac });
}

/** Ringkasan: tembakan yang diuji, yang ditahan pengaman (menang/kalah) dan hasil setelah pengaman. */
export function summarizeGuard(shots, setting) {
  const r = { n: 0, wins: 0, pnl: 0, blockedWins: 0, blockedWinPnl: 0, blockedLosses: 0, blockedLossPnl: 0, untested: 0, codes: {} };
  for (const s of shots) {
    const g = judge(s, setting);
    if (!g) {
      r.untested++;
      continue;
    }
    r.n++;
    if (s.won) r.wins++;
    r.pnl += s.pnl;
    if (!g.ok) {
      r.codes[g.code] = (r.codes[g.code] ?? 0) + 1;
      if (s.won) {
        r.blockedWins++;
        r.blockedWinPnl += s.pnl;
      } else {
        r.blockedLosses++;
        r.blockedLossPnl += s.pnl;
      }
    }
  }
  r.after = r.pnl - r.blockedWinPnl - r.blockedLossPnl;
  return r;
}

const usd = (x) => `${x < -0.005 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const wib = (ms) => {
  const s = new Date(ms + 7 * 3600_000).toISOString();
  return `${s.slice(8, 10)}/${s.slice(5, 7)} ${s.slice(11, 19)}`;
};
const CODE = { fresh_room: 'harga di sisi kalah', fresh_move: 'harga bergerak ke batas', fresh_z: 'ruang aman sempit', lost: 'TWAP sudah kalah' };

/** Teks laporan cek-pengaman. */
export function formatGuardCheck(shots, { hours, setting, grid = [] }) {
  const L = [`CEK PENGAMAN SNIPER (data segar) · ${hours} jam terakhir · semua akun · hanya membaca`];
  L.push(`Setelan diuji: SNIPE_FRESH_MIN_Z=${setting.minZ} · SNIPE_MOMENTUM_SEC=${setting.momentumSec} · SNIPE_MOMENTUM_FRAC=${setting.momentumFrac}`);
  if (!shots.length) {
    L.push('Belum ada tembakan sniper yang selesai di jendela ini.');
    return L.join('\n');
  }
  const s = summarizeGuard(shots, setting);
  const losses = shots.filter((x) => !x.won);
  L.push(`Tembakan sniper: ${shots.length} (menang ${shots.filter((x) => x.won).length}, kalah ${losses.length}) · ${usd(shots.reduce((a, x) => a + x.pnl, 0))}`);
  if (s.untested) L.push(`Tidak bisa diuji: ${s.untested} (mis. CC dari Bybit: riwayat harga per detik tidak tersedia)`);
  L.push('');
  L.push(`Diuji ${s.n} tembakan (${s.wins} menang) · hasil asli ${usd(s.pnl)}`);
  L.push(`  Kekalahan yang DITAHAN pengaman : ${s.blockedLosses} → rugi dihindari ${usd(-s.blockedLossPnl)}`);
  L.push(`  Kemenangan yang ikut DITAHAN    : ${s.blockedWins} → untung hilang ${usd(-s.blockedWinPnl)}`);
  L.push(`  Hasil dengan pengaman           : ${usd(s.after)} (selisih ${usd(s.after - s.pnl)})`);
  const codes = Object.entries(s.codes).map(([k, v]) => `${CODE[k] ?? k} ${v}`);
  if (codes.length) L.push(`  Alasan ditahan: ${codes.join(' · ')}`);
  L.push('');
  L.push('Tembakan yang KALAH:');
  for (const x of losses) {
    const g = judge(x, setting);
    const v = !g ? `tidak diuji (${x.skip ?? 'data tidak ada'})` : g.ok ? `LOLOS pengaman (${g.reason})` : `DITAHAN: ${g.reason}`;
    L.push(`  ${wib(x.shotMs)} WIB ${x.account} ${x.asset} ${x.side.toUpperCase()} @ ${x.price.toFixed(2)}${x.secondsLeft !== null ? ` sisa ${Math.round(x.secondsLeft)} dtk` : ''}${x.fast ? ' kilat' : ''} ${usd(x.pnl)} → ${v}`);
  }
  const blockedWins = shots.filter((x) => x.won && judge(x, setting)?.ok === false);
  if (blockedWins.length) {
    L.push(`Kemenangan yang ikut ditahan (${blockedWins.length}, maks 10 terbaru):`);
    for (const x of blockedWins.slice(-10)) L.push(`  ${wib(x.shotMs)} WIB ${x.account} ${x.asset} ${x.side.toUpperCase()} @ ${x.price.toFixed(2)} ${usd(x.pnl)} · ${judge(x, setting).reason}`);
  }
  if (grid.length) {
    L.push('');
    L.push('Perbandingan setelan (hasil dengan pengaman · kalah ditahan / menang ditahan):');
    for (const g of grid) {
      const r = summarizeGuard(shots, g);
      L.push(`  MIN_Z=${String(g.minZ).padEnd(3)} FRAC=${String(g.momentumFrac).padEnd(4)} → ${usd(r.after).padStart(8)} · kalah ditahan ${r.blockedLosses}/${r.n - r.wins} · menang ditahan ${r.blockedWins}/${r.wins}`);
    }
  }
  L.push('');
  L.push('Catatan: bot juga memakai volatilitas model sebagai batas bawah, jadi di bot pengaman sedikit lebih ketat dari angka ini.');
  return L.join('\n');
}
