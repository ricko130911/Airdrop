// MODE BAYANGAN: membandingkan bot ASLI (uang asli) dengan versi yang lebih hati-hati, TANPA memakai uang.
//
// 1) Pembuka + KOREKSI YAKIN per aset x arah. Model kadang terlalu yakin di satu kelompok (mis. CC DOWN: model
//    93%, nyata 76%). Dari hasil nyata gabungan semua akun (satu sampel per market) dihitung faktor koreksi k
//    (temperature scaling, k <= 1: koreksi hanya MENURUNKAN rasa yakin). Pembelian pembuka dilewati versi bayangan
//    bila untung yang diharapkan setelah koreksi < OPENER_MIN_EDGE. Diuji walk-forward: koreksi untuk tiap
//    pembelian hanya memakai hasil yang SUDAH selesai sebelum pembelian itu (tidak mengintip masa depan).
// 2) Sniper MODE PANTAU (SNIPE_ENABLED=false): tembakan yang AKAN dikirim (dicatat bot sebagai kind 'shadow')
//    + hasil round sesungguhnya = untung/rugi seandainya sniper menyala.
// 3) Pembuka sampai detik akhir (sisa 45..4 detik): beli di detik akhir bila belum ada posisi ('opener-end'), dan
//    BALIK ARAH bila sudah memegang posisi pembuka lalu arah berbalik ('opener-flip'). Pembelian sisi baru dinilai
//    terpisah: untung/rugi balik arah = selisih dibanding hanya menahan posisi awal.
// 4) Berbalik murah ('cheap', sisa 60 detik terakhir): model yakin >= 60% pada satu arah, tapi pasar masih menjual
//    sisi itu murah (< 0.50). Rugi paling banyak modal kecilnya, bila menang dibayar berlipat. Dipisah per harga,
//    per yakin, dan apakah penjual murah itu MASIH ADA saat dicek lagi (bukan harga sekejap).
import path from 'node:path';
import { forEachRecord, isSettleRecord, fitTemperature, tradesFromRecords, inMode } from './analytics.js';
import { feeFor, moveDir, vsAvgDir } from './strategy.js';

const DAY = 86_400_000;
const WIB = 7 * 3600_000;
const clip = (p) => Math.min(1 - 1e-6, Math.max(1e-6, p));
const logit = (p) => Math.log(clip(p) / (1 - clip(p)));
const sigmoid = (z) => 1 / (1 + Math.exp(-z));

/** Peluang setelah koreksi k (k <= 1 menurunkan rasa yakin ke arah 50%). */
export const corrected = (p, k) => sigmoid(k * logit(p));

/**
 * Faktor koreksi per aset x arah dari posisi yang sudah selesai (semua akun digabung, satu sampel per market+arah).
 * @returns {Map<string,{k:number,n:number,model:number,real:number}>} kunci "CC down"
 */
export function sideCalibration(trades, { minMarkets = 30 } = {}) {
  const markets = new Map(); // "asset side marketId" -> { asset, side, pSum, pN, y }
  for (const t of trades) {
    if (!Number.isFinite(t.prob) || (t.side !== 'up' && t.side !== 'down')) continue;
    const key = `${t.asset} ${t.side} ${t.marketId}`;
    const m = markets.get(key) ?? { asset: t.asset, side: t.side, pSum: 0, pN: 0, y: t.won ? 1 : 0 };
    m.pSum += t.prob;
    m.pN++;
    markets.set(key, m);
  }
  const groups = new Map();
  for (const m of markets.values()) {
    const g = `${m.asset} ${m.side}`;
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push({ p: m.pSum / m.pN, y: m.y });
  }
  const out = new Map();
  for (const [g, list] of groups) {
    const n = list.length;
    const model = list.reduce((a, s) => a + s.p, 0) / n;
    const real = list.reduce((a, s) => a + s.y, 0) / n;
    // Data kurang -> tanpa koreksi. k dibatasi <= 1: hanya menurunkan rasa yakin, tidak pernah menaikkan.
    const k = n >= minMarkets ? Math.min(1, fitTemperature(list, { minK: 0.2, maxK: 1 }).k) : 1;
    out.set(g, { k, n, model, real });
  }
  return out;
}

/**
 * Uji walk-forward pembuka: tiap posisi asli diputuskan ulang oleh versi bayangan dengan koreksi dari hasil yang
 * selesai SEBELUM posisi itu dibeli (jendela trainDays hari). Hanya posisi sejak sinceMs yang dinilai.
 */
export function openerShadow(trades, { sinceMs, minEdge = 0.06, feeRate = 0.05, feeModel = 'official', trainDays = 7, minMarkets = 30 } = {}) {
  const sorted = [...trades].sort((a, b) => (a.buyMs ?? a.endMs) - (b.buyMs ?? b.endMs));
  const rows = [];
  for (const t of sorted) {
    if (!(t.endMs >= sinceMs)) continue;
    const at = Number.isFinite(t.buyMs) ? t.buyMs : t.endMs - (t.secondsLeft ?? 0) * 1000;
    const train = sorted.filter((x) => x.endMs <= at && x.endMs >= at - trainDays * DAY);
    const g = sideCalibration(train, { minMarkets }).get(`${t.asset} ${t.side}`);
    let skip = false;
    let pc = null;
    if (g && g.k < 1 && Number.isFinite(t.prob)) {
      pc = corrected(t.prob, g.k);
      const edge = pc - t.price - feeFor(t.price, feeRate, feeModel);
      skip = edge < minEdge;
    }
    rows.push({ ...t, k: g?.k ?? 1, pc, skip });
  }
  return rows;
}

const blank = () => ({ n: 0, wins: 0, pnl: 0, cost: 0, qty: 0 });
function add(s, t) {
  s.qty += t.qty ?? 0;
  s.n++;
  if (t.won) s.wins++;
  s.pnl += t.pnl;
  s.cost += t.cost ?? 0;
}
const dayKey = (ms) => new Date(ms).toISOString().slice(0, 10); // hari mulai 07:00 WIB = 00:00 UTC

export function summarizeOpenerShadow(rows) {
  const real = blank();
  const shadow = blank();
  const skipped = blank();
  const byGroup = new Map();
  const byDay = new Map();
  for (const t of rows) {
    add(real, t);
    if (t.skip) add(skipped, t);
    else add(shadow, t);
    const g = `${t.asset} ${t.side}`;
    if (!byGroup.has(g)) byGroup.set(g, { real: blank(), skipped: blank() });
    add(byGroup.get(g).real, t);
    if (t.skip) add(byGroup.get(g).skipped, t);
    const d = dayKey(t.endMs);
    if (!byDay.has(d)) byDay.set(d, { real: blank(), shadow: blank() });
    add(byDay.get(d).real, t);
    if (!t.skip) add(byDay.get(d).shadow, t);
  }
  return { real, shadow, skipped, byGroup, byDay };
}

// ---------------------------------------------------------------------------------------------------------
// Sniper mode pantau

/**
 * Catatan bayangan (kind 'shadow') dengan strategi tertentu + hasil round dari catatan settle, semua akun.
 * Satu catatan per strategi per market (yang pertama).
 */
export function collectShadow(accounts, sinceMs, { feeModel = 'official', strategies = ['sniper'], mode = 'live' } = {}) {
  const want = new Set(strategies);
  const out = [];
  for (const a of accounts) {
    const shots = new Map(); // marketId -> Map(strategi -> catatan bayangan pertama)
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'shadow' && (r.live === false) === (mode === 'sim') && want.has(r.strategy) && r.marketId) {
        if (!shots.has(r.marketId)) shots.set(r.marketId, new Map());
        const m = shots.get(r.marketId);
        if (!m.has(r.strategy)) m.set(r.strategy, r);
        return;
      }
      if (!isSettleRecord(r) || !inMode(r, mode) || !shots.has(r.marketId)) return;
      const list = shots.get(r.marketId);
      shots.delete(r.marketId);
      const endMs = Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts);
      if (!(endMs >= sinceMs)) return;
      for (const s of list.values()) {
        const q = Number(s.quantity);
        const price = Number(s.price);
        if (!(q > 0) || !(price > 0)) continue;
        const won = (s.side === 'up' ? 1 : 0) === r.outcomeUp;
        const fee = feeFor(price, Number.isFinite(s.feeRate) ? s.feeRate : 0.05, feeModel) * q;
        const cost = q * price + fee;
        const shot = { account: a.name, strategy: s.strategy, marketId: r.marketId, asset: r.asset ?? s.asset, side: s.side, price, qty: q, cost, won, pnl: (won ? q : 0) - cost, prob: s.prob ?? null, secondsLeft: s.secondsLeft ?? null, suspicious: !!s.suspicious, stillThere: s.stillThere ?? null, shotMs: Date.parse(s.shotAt ?? s.ts), endMs };
        if (s.move !== undefined || s.knownAvg !== undefined) Object.assign(shot, { move: s.move ?? null, spot: s.spot ?? null, knownAvg: s.knownAvg ?? null, knownCount: s.knownCount ?? 0 });
        if (s.held?.side) shot.held = { ...s.held, won: (s.held.side === 'up' ? 1 : 0) === r.outcomeUp };
        out.push(shot);
      }
    });
  }
  return out.sort((x, y) => x.endMs - y.endMs);
}

/** Tembakan bayangan sniper (kind 'shadow') + hasil round dari catatan settle, semua akun. */
export const collectSniperShadow = (accounts, sinceMs, { feeModel = 'official', mode = 'live' } = {}) => collectShadow(accounts, sinceMs, { feeModel, strategies: ['sniper'], mode });

/** Ringkasan pembuka sampai detik akhir: beli di detik akhir + balik arah. */
export function summarizeEndShadow(shots) {
  const endShots = shots.filter((t) => t.strategy === 'opener-end');
  const flips = shots.filter((t) => t.strategy === 'opener-flip');
  const flip = { n: flips.length, pnl: 0, cost: 0, saved: blank(), costly: blank() };
  for (const t of flips) {
    flip.pnl += t.pnl;
    flip.cost += t.cost;
    // posisi awal ternyata KALAH -> balik arah menang (menyelamatkan); posisi awal MENANG -> balik arah memakan untung
    add(t.held?.won ? flip.costly : flip.saved, t);
  }
  return {
    end: summarizeSniperShadow(endShots),
    endSuspicious: summarizeSniperShadow(endShots.filter((t) => t.suspicious)),
    flip,
    recent: shots.filter((t) => t.strategy === 'opener-end' || t.strategy === 'opener-flip').slice(-10),
  };
}

export function summarizeSniperShadow(shots) {
  const all = blank();
  const byDay = new Map();
  const byAsset = new Map();
  const markets = new Set();
  let winSum = 0;
  let lossSum = 0;
  for (const t of shots) {
    add(all, t);
    markets.add(t.marketId);
    if (t.won) winSum += t.pnl;
    else lossSum += t.pnl;
    const d = dayKey(t.endMs);
    if (!byDay.has(d)) byDay.set(d, blank());
    add(byDay.get(d), t);
    if (!byAsset.has(t.asset)) byAsset.set(t.asset, blank());
    add(byAsset.get(t.asset), t);
  }
  const losses = all.n - all.wins;
  return { all, byDay, byAsset, markets: markets.size, avgWin: all.wins ? winSum / all.wins : null, avgLoss: losses ? lossSum / losses : null };
}

// ---------------------------------------------------------------------------------------------------------
// Teks laporan

const usd = (x) => `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const pct = (a, b) => (b ? `${((a / b) * 100).toFixed(0)}%` : '-');
const roi = (s) => (s.cost > 0 ? `${s.pnl >= 0 ? '+' : ''}${((s.pnl / s.cost) * 100).toFixed(1)}%` : '-');
const ddmm = (d) => `${d.slice(8, 10)}/${d.slice(5, 7)}`;
const wib = (ms) => new Date(ms + WIB).toISOString().slice(5, 16).replace('T', ' ').replace(/^(\d\d)-(\d\d)/, '$2/$1');
const line = (label, s) => `  ${label.padEnd(26)} ${String(s.n).padStart(4)} posisi · menang ${pct(s.wins, s.n).padStart(4)} · ${usd(s.pnl).padStart(8)} · ROI ${roi(s)}`;

const cheapPriceBucket = (p) => (p < 0.2 ? 'harga < 0.20' : p < 0.35 ? 'harga 0.20-0.35' : 'harga 0.35-0.50');
const cheapProbBucket = (p) => (p >= 0.9 ? 'yakin 90%+' : p >= 0.8 ? 'yakin 80-90%' : p >= 0.7 ? 'yakin 70-80%' : 'yakin 60-70%');
const STILL = { true: 'penjual masih ada', false: 'penjual sudah hilang', null: 'tidak sempat dicek' };
const MOVE = { searah: 'searah', datar: 'datar', melawan: 'melawan', null: 'tidak tercatat' };
const VSAVG = { mendukung: 'mendukung', melawan: 'melawan', null: 'belum ada rata-rata' };
const moveKey = (t) => MOVE[String(moveDir(t.move))];
const vsAvgKey = (t) => VSAVG[String(vsAvgDir(t))];
const moveText = (m) => (moveDir(m) ? ` · harga ${Math.round(m.sec)} dtk ${moveDir(m)} ${m.pct >= 0 ? '+' : ''}${m.pct.toFixed(3)}%` : '');

/** Ringkasan bayangan berbalik murah: total, per harga, per yakin model, per aset, dan masih ada / hilang. */
export function summarizeCheap(shots) {
  const list = shots.filter((t) => t.strategy === 'cheap');
  const all = blank();
  const by = { price: new Map(), prob: new Map(), asset: new Map(), still: new Map(), move: new Map(), vsAvg: new Map(), moveStill: new Map() };
  const put = (map, key, t) => {
    if (!map.has(key)) map.set(key, blank());
    add(map.get(key), t);
  };
  let winSum = 0;
  for (const t of list) {
    add(all, t);
    if (t.won) winSum += t.pnl;
    put(by.price, cheapPriceBucket(t.price), t);
    put(by.prob, Number.isFinite(t.prob) ? cheapProbBucket(t.prob) : 'yakin ?', t);
    put(by.asset, t.asset, t);
    put(by.still, STILL[String(t.stillThere ?? null)], t);
    put(by.move, moveKey(t), t);
    put(by.vsAvg, vsAvgKey(t), t);
    // Arah gerak khusus yang penjualnya MASIH ADA (yang benar-benar bisa dibeli)
    if (t.stillThere === true) put(by.moveStill, moveKey(t), t);
  }
  return { all, ...by, avgWin: all.wins ? winSum / all.wins : null, recent: list.slice(-10) };
}

/**
 * Berbalik murah UANG ASLI (CHEAP_ENABLED): tiap order yang benar-benar dikirim (kind 'order', strategy 'cheap')
 * + hasil round. Terisi = catatan settle mencatat posisi 'cheap'; tidak terisi = penjual murah sudah hilang saat order
 * tiba (order dibatalkan, tidak ada uang terpakai). `wouldWin` = seandainya terisi, menang atau kalah.
 * mode 'sim' = order simulasi: terisi hanya bila penjualnya masih ada saat dicek ulang (bot.js simulateFill).
 */
export function collectCheapLive(accounts, sinceMs, { mode = 'live' } = {}) {
  const out = [];
  for (const a of accounts) {
    const orders = new Map(); // marketId -> order berbalik murah pertama
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'order' && inMode(r, mode) && r.strategy === 'cheap' && r.marketId) {
        if (!orders.has(r.marketId)) orders.set(r.marketId, r);
        return;
      }
      if (!isSettleRecord(r) || !inMode(r, mode) || !orders.has(r.marketId)) return;
      const o = orders.get(r.marketId);
      orders.delete(r.marketId);
      const endMs = Number.isFinite(r.endMs) ? r.endMs : Date.parse(r.ts);
      if (!(endMs >= sinceMs)) return;
      const t = tradesFromRecords([r])[0];
      const filled = !!t && t.strategy === 'cheap';
      out.push({
        account: a.name,
        marketId: r.marketId,
        asset: r.asset ?? o.asset,
        side: o.side,
        price: Number(o.price),
        prob: Number.isFinite(o.prob) ? o.prob : null,
        secondsLeft: Number.isFinite(o.secondsLeft) ? Math.round(o.secondsLeft) : null,
        shotMs: Date.parse(o.ts),
        endMs,
        filled,
        wouldWin: (o.side === 'up' ? 1 : 0) === r.outcomeUp,
        won: filled ? t.won : false,
        pnl: filled ? t.pnl : 0,
        cost: filled ? t.cost : 0,
        qty: filled ? t.quantity : 0,
        fillPrice: filled ? t.price : null,
        move: o.move ?? null,
        spot: Number.isFinite(o.spot) ? o.spot : null,
        knownAvg: Number.isFinite(o.knownAvg) ? o.knownAvg : null,
        knownCount: o.knownCount ?? 0,
      });
    });
  }
  return out.sort((x, y) => x.endMs - y.endMs);
}

/** Ringkasan berbalik murah uang asli: order dikirim, terisi (hasilnya), tidak terisi (seandainya terisi). */
export function summarizeCheapLive(list) {
  const filled = blank();
  const missed = { n: 0, wouldWin: 0 };
  const byAccount = new Map(); // akun -> { n, filled, missed }
  const byMarket = new Map(); // marketId -> [order tiap akun]
  for (const t of list) {
    if (!byAccount.has(t.account)) byAccount.set(t.account, { n: 0, filled: blank(), missed: 0 });
    const a = byAccount.get(t.account);
    a.n++;
    if (t.filled) {
      add(filled, t);
      add(a.filled, t);
    } else {
      missed.n++;
      a.missed++;
      if (t.wouldWin) missed.wouldWin++;
    }
    if (!byMarket.has(t.marketId)) byMarket.set(t.marketId, []);
    byMarket.get(t.marketId).push(t);
  }
  // Market yang dikirimi order oleh lebih dari satu akun: berebut penjual murah yang sama?
  const shared = { n: 0, all: 0, some: 0, none: 0 };
  for (const orders of byMarket.values()) {
    if (new Set(orders.map((t) => t.account)).size < 2) continue;
    shared.n++;
    const k = orders.filter((t) => t.filled).length;
    if (k === orders.length) shared.all++;
    else if (k > 0) shared.some++;
    else shared.none++;
  }
  return { n: list.length, filled, missed, byAccount, shared, recent: list.slice(-10) };
}

export function formatShadow({ opener, calNow, sniper, endShadow = null, cheap = null, cheapLive = null, days, minEdge, sniperOn, mode = 'live' }) {
  const sim = mode === 'sim';
  const L = [`MODE BAYANGAN · ${days} hari terakhir · semua akun · hanya membaca (tidak ada uang yang dipakai)`];
  L.push('');
  L.push('1) PEMBUKA: BOT ASLI vs BOT KOREKSI YAKIN (bayangan)');
  L.push(`   Koreksi per aset x arah dari hasil nyata gabungan semua akun; tiap pembelian hanya memakai hasil yang sudah`);
  L.push(`   selesai SEBELUM pembelian itu (walk-forward). Dilewati bila untung setelah koreksi < ${minEdge} per kontrak.`);
  if (!opener.real.n) L.push('  Belum ada posisi pembuka di jendela ini.');
  else {
    L.push(line(sim ? 'Bot ASLI (simulasi)' : 'Bot ASLI (uang asli)', opener.real));
    L.push(line('Bot KOREKSI (bayangan)', opener.shadow));
    const sk = opener.skipped;
    L.push(line('  dilewati bayangan', sk));
    L.push(`  → kalah yang dihindari ${sk.n - sk.wins} · menang yang ikut hilang ${sk.wins} · selisih ${usd(opener.shadow.pnl - opener.real.pnl)}`);
    L.push('  Per aset x arah (asli → yang dilewati bayangan):');
    for (const [g, v] of [...opener.byGroup.entries()].sort()) {
      const [a, sd] = g.split(' ');
      L.push(`    ${`${a} ${sd.toUpperCase()}`.padEnd(10)} asli ${String(v.real.n).padStart(3)} posisi ${usd(v.real.pnl).padStart(8)} · dilewati ${String(v.skipped.n).padStart(3)} (${v.skipped.n - v.skipped.wins} kalah) ${usd(v.skipped.pnl).padStart(8)}`);
    }
    L.push('  Per hari (mulai 07:00 WIB):');
    for (const d of [...opener.byDay.keys()].sort()) {
      const v = opener.byDay.get(d);
      L.push(`    ${ddmm(d)}  asli ${usd(v.real.pnl).padStart(8)} (${v.real.n})  ·  bayangan ${usd(v.shadow.pnl).padStart(8)} (${v.shadow.n})`);
    }
  }
  L.push('  Faktor koreksi SEKARANG (7 hari terakhir, per market unik):');
  const cal = [...calNow.entries()].sort();
  if (!cal.length) L.push('    (belum ada data)');
  for (const [g, c] of cal) {
    const [a, sd] = g.split(' ');
    const ex = c.k < 1 ? ` · yakin 90% jadi ${(corrected(0.9, c.k) * 100).toFixed(0)}%` : c.n < 30 ? ' · data < 30 market, tanpa koreksi' : ' · tidak perlu koreksi';
    L.push(`    ${`${a} ${sd.toUpperCase()}`.padEnd(10)} ${String(c.n).padStart(3)} market · model ${(c.model * 100).toFixed(0)}% · nyata ${(c.real * 100).toFixed(0)}% · k=${c.k.toFixed(2)}${ex}`);
  }

  L.push('');
  L.push(`2) SNIPER MODE PANTAU: seandainya sniper menyala (sekarang ${sniperOn ? 'MENYALA' : 'MATI = $0'})`);
  if (!sniper.all.n) {
    L.push('  Belum ada tembakan bayangan yang selesai (dicatat sejak update ini; sniper harus SNIPE_ENABLED=false).');
  } else {
    const s = sniper.all;
    L.push(line('Sniper bayangan', s) + ` · ${sniper.markets} market`);
    L.push(`  rata-rata menang ${sniper.avgWin === null ? '-' : usd(sniper.avgWin)} · rata-rata kalah ${sniper.avgLoss === null ? '-' : usd(sniper.avgLoss)}`);
    L.push('  Per hari:');
    for (const d of [...sniper.byDay.keys()].sort()) L.push(line(ddmm(d), sniper.byDay.get(d)));
    L.push('  Per aset:');
    for (const [a, v] of [...sniper.byAsset.entries()].sort()) L.push(line(a, v));
  }
  if (sniper.recent?.length) {
    L.push('  Tembakan bayangan terbaru:');
    for (const t of sniper.recent) {
      L.push(`    ${wib(t.shotMs)} WIB ${t.account} ${t.asset} ${t.side.toUpperCase()} @ ${t.price.toFixed(2)} sisa ${t.secondsLeft ?? '?'} dtk → ${t.won ? 'MENANG' : 'KALAH'} ${usd(t.pnl)}`);
    }
  }
  if (endShadow) {
    L.push('');
    L.push('3) PEMBUKA SAMPAI DETIK AKHIR (bayangan, sisa 45 detik sampai detik terakhir)');
    L.push('   Aturan pembuka yang sama (yakin, untung minimal, harga, aset, pembelajaran), tidak ada yang dibeli.');
    const { end, endSuspicious, flip } = endShadow;
    L.push('  a) Beli di detik akhir (belum ada posisi di round itu):');
    if (!end.all.n) L.push('     Belum ada yang selesai (dicatat sejak update ini).');
    else {
      L.push('  ' + line('Beli detik akhir', end.all));
      L.push(`     rata-rata menang ${end.avgWin === null ? '-' : usd(end.avgWin)} · rata-rata kalah ${end.avgLoss === null ? '-' : usd(end.avgLoss)}`);
      if (endSuspicious.all.n) L.push('  ' + line('  di zona "mencurigakan"', endSuspicious.all) + ' (sangat yakin tapi penjual murah)');
    }
    L.push('  b) Balik arah (memegang posisi pembuka, arah berbalik, sisi baru lolos aturan pembuka):');
    if (!flip.n) L.push('     Belum ada yang selesai (dicatat sejak update ini).');
    else {
      L.push(`     ${flip.n} kali · posisi awal ternyata KALAH ${flip.saved.n} kali (balik arah menyelamatkan ${usd(flip.saved.pnl)})`);
      L.push(`     · posisi awal ternyata MENANG ${flip.costly.n} kali (balik arah memakan ${usd(flip.costly.pnl)})`);
      L.push(`     → balik arah dibanding hanya menahan: ${usd(flip.pnl)} (modal tambahan $${flip.cost.toFixed(2)})`);
    }
    if (endShadow.recent?.length) {
      L.push('  Terbaru:');
      for (const t of endShadow.recent) {
        const what = t.strategy === 'opener-flip' ? `BALIK ${t.held?.side?.toUpperCase() ?? '?'}→${t.side.toUpperCase()}` : `AKHIR ${t.side.toUpperCase()}`;
        L.push(`    ${wib(t.shotMs)} WIB ${t.account} ${t.asset} ${what} @ ${t.price.toFixed(2)} sisa ${t.secondsLeft ?? '?'} dtk → ${t.won ? 'MENANG' : 'KALAH'} ${usd(t.pnl)}`);
      }
    }
  }
  if (cheap) {
    L.push('');
    L.push('4) BERBALIK MURAH (bayangan, sisa 60 detik terakhir): model yakin >= 60%, pasar masih menjual sisi itu < 0.50');
    L.push('   Beli kecil $2: rugi paling banyak $2, bila menang dibayar berlipat. "impas" = persen menang minimal agar tidak rugi.');
    if (!cheap.all.n) L.push('  Belum ada yang selesai (dicatat sejak update ini).');
    else {
      const be = (v) => (v.qty > 0 ? ` · impas ${pct(v.cost, v.qty)}` : '');
      L.push(line('Berbalik murah', cheap.all) + be(cheap.all));
      L.push(`  rata-rata menang ${cheap.avgWin === null ? '-' : usd(cheap.avgWin)} · kalah = modal $2 hilang`);
      L.push('  Arah gerak: searah = 10 dtk terakhir harga bergerak ke sisi yang dibeli, melawan = menjauhinya (lebih dari');
      L.push('  setengah gerak normal), datar = di antaranya. Rata-rata berjalan: mendukung = harga saat beli lebih jauh ke');
      L.push('  sisi yang dibeli daripada rata-ratanya, melawan = harga sudah kembali ke arah acuan.');
      for (const [title, map, order] of [
        ['Per harga beli:', cheap.price, ['harga < 0.20', 'harga 0.20-0.35', 'harga 0.35-0.50']],
        ['Per yakin model:', cheap.prob, ['yakin 60-70%', 'yakin 70-80%', 'yakin 80-90%', 'yakin 90%+', 'yakin ?']],
        ['Penjual murah saat dicek lagi (1-8 dtk kemudian):', cheap.still, Object.values(STILL)],
        ['Per aset:', cheap.asset, [...cheap.asset.keys()].sort()],
        ['Arah gerak harga ~10 dtk sebelum beli (dari sisi yang dibeli):', cheap.move, Object.values(MOVE)],
        ['  ...hanya yang penjualnya MASIH ADA (bisa dibeli):', cheap.moveStill, Object.values(MOVE)],
        ['Harga saat beli vs rata-rata 60 dtk yang sudah berjalan:', cheap.vsAvg, Object.values(VSAVG)],
      ]) {
        L.push(`  ${title}`);
        for (const k of order) if (map.get(k)?.n) L.push('  ' + line(k, map.get(k)) + be(map.get(k)));
      }
    }
    if (cheap.recent?.length) {
      L.push('  Terbaru:');
      for (const t of cheap.recent) {
        const still = t.stillThere === true ? 'masih ada' : t.stillThere === false ? 'hilang' : '?';
        L.push(`    ${wib(t.shotMs)} WIB ${t.account} ${t.asset} ${t.side.toUpperCase()} @ ${t.price.toFixed(2)} yakin ${Number.isFinite(t.prob) ? (t.prob * 100).toFixed(0) + '%' : '?'} sisa ${t.secondsLeft ?? '?'} dtk (${still})${moveText(t.move)} → ${t.won ? 'MENANG' : 'KALAH'} ${usd(t.pnl)}`);
      }
    }
  }
  if (cheapLive) {
    L.push('');
    L.push(`   BERBALIK MURAH ${sim ? 'ORDER SIMULASI' : 'UANG ASLI'} (akun dengan CHEAP_ENABLED=true): apakah harga murah itu benar-benar bisa dibeli?`);
    if (sim) L.push('  Simulasi: terisi = penjual masih ada saat dicek ulang ±1 detik setelah order dikirim.');
    if (!cheapLive.n) L.push(`  Belum ada order ${sim ? 'simulasi' : 'uang asli'} yang selesai (CHEAP_ENABLED mati, atau belum ada kesempatan).`);
    else {
      const f = cheapLive.filled;
      const m = cheapLive.missed;
      L.push(`  Order dikirim ${cheapLive.n} · TERISI ${f.n} (${pct(f.n, cheapLive.n)}) · tidak terisi ${m.n} (penjual sudah hilang, $0 terpakai)`);
      if (f.n) L.push(line(sim ? 'Yang terisi (simulasi)' : 'Yang terisi (uang asli)', f) + (f.qty > 0 ? ` · impas ${pct(f.cost, f.qty)}` : ''));
      if (m.n) L.push(`  Yang tidak terisi, seandainya terisi: ${m.wouldWin} menang · ${m.n - m.wouldWin} kalah`);
      const accs = [...(cheapLive.byAccount ?? new Map()).entries()].sort(([a], [b]) => a.localeCompare(b));
      if (accs.length > 1) {
        L.push('  Per akun:');
        for (const [name, a] of accs) {
          const res = a.filled.n ? ` · menang ${a.filled.wins}/${a.filled.n} · ${usd(a.filled.pnl)}` : '';
          L.push(`    ${name.padEnd(8)} order ${a.n} · terisi ${a.filled.n} (${pct(a.filled.n, a.n)})${res}`);
        }
      }
      const sh = cheapLive.shared;
      if (sh?.n) {
        L.push(`  Market yang dikirimi order oleh lebih dari satu akun: ${sh.n} · semua akun terisi ${sh.all} · hanya sebagian terisi ${sh.some} · tidak ada yang terisi ${sh.none}`);
        L.push('  (hanya sebagian terisi = penjual murah habis dibeli akun yang lebih cepat)');
      }
      L.push('  Terbaru:');
      for (const t of cheapLive.recent) {
        const res = t.filled ? `TERISI ${t.qty % 1 ? t.qty.toFixed(2) : t.qty} saham @ ${t.fillPrice.toFixed(2)} → ${t.won ? 'MENANG' : 'KALAH'} ${usd(t.pnl)}` : `tidak terisi (seandainya ${t.wouldWin ? 'MENANG' : 'KALAH'})`;
        const avg = vsAvgDir(t) ? ` · vs rata-rata ${vsAvgDir(t)}` : '';
        L.push(`    ${wib(t.shotMs)} WIB ${t.account} ${t.asset} ${t.side.toUpperCase()} @ ${t.price.toFixed(2)} yakin ${Number.isFinite(t.prob) ? (t.prob * 100).toFixed(0) + '%' : '?'} sisa ${t.secondsLeft ?? '?'} dtk${moveText(t.move)}${avg} → ${res}`);
      }
    }
  }
  L.push('');
  L.push('Catatan: bayangan menganggap order terisi penuh di harga yang dilihat bot. Hasil nyata bisa sedikit berbeda.');
  return L.join('\n');
}
