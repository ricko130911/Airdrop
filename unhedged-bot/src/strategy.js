// Keputusan trading murni (tanpa I/O) agar mudah diuji.

import { kellyStakeUsd } from './model.js';

/** Bulatkan ke bawah ke sen terdekat (format harga Unhedged: 2 desimal). */
export function floorCents(x) {
  return Math.floor(x * 100 + 1e-9) / 100;
}

/**
 * Keputusan untuk market ORDER_BOOK.
 * Strategi: pasang limit BID pada sisi yang diunggulkan model, di harga maksimum yang
 * masih menyisakan edge setelah fee:  peluang - harga - fee(harga) >= MIN_EDGE.
 * Fee diperkirakan konservatif: feeRate x harga per kontrak (tarif taker).
 * Bila order book punya ask <= harga itu, order langsung terisi di harga ask.
 *
 * Histeresis: berpindah ke sisi lawan dari order yang sedang terpasang butuh
 * keyakinan tambahan (cfg.hysteresis), agar bot tidak bolak-balik karena noise.
 *
 * @returns {{action:'buy', side:'up'|'down', prob:number, price:number, quantity:number, stakeUsd:number, ask:number|null, edgeAtAsk:number|null, fillsNow:boolean} | {action:'skip', reason:string}}
 */
export function decideOrderBook({ pUp, cfg, bankroll, exposureLeftUsd, feeRate = 0, currentSide = null, book = null }) {
  if (pUp === null || !Number.isFinite(pUp)) return { action: 'skip', reason: 'peluang tidak tersedia' };
  const side = pUp >= 0.5 ? 'up' : 'down';
  const prob = side === 'up' ? pUp : 1 - pUp;

  // Hanya trading bila model cukup yakin (hindari kondisi 50:50 yang rawan adverse selection)
  let need = 0.5 + cfg.minEdge;
  if (currentSide && currentSide !== side) need += cfg.hysteresis ?? 0;
  if (prob < need) return { action: 'skip', reason: `model belum yakin (p=${prob.toFixed(3)})` };

  let price = floorCents((prob - cfg.minEdge) / (1 + feeRate));
  price = Math.min(price, cfg.maxPrice);
  if (price < cfg.minPrice) return { action: 'skip', reason: `harga di bawah MIN_PRICE (p=${prob.toFixed(3)})` };

  const ask = book?.[side]?.bestAsk ?? null;
  const fillsNow = ask !== null && ask <= price;
  const execPrice = fillsNow ? ask : price;
  const edgeAtAsk = ask !== null ? prob - ask * (1 + feeRate) : null;

  const kelly = kellyStakeUsd({ prob, price: Math.min(0.99, execPrice * (1 + feeRate)), bankroll, fraction: cfg.kellyFraction });
  const stakeUsd = Math.min(kelly, cfg.maxOrderUsd, Math.max(0, exposureLeftUsd));
  const quantity = Math.floor(stakeUsd / price);
  if (quantity < 1) {
    return { action: 'skip', reason: exposureLeftUsd <= 0 ? 'batas exposure tercapai' : `ukuran terlalu kecil ($${stakeUsd.toFixed(2)})` };
  }
  return { action: 'buy', side, prob, price, quantity, stakeUsd: quantity * price, ask, edgeAtAsk, fillsNow };
}

/**
 * Deteksi arbitrase complete set: beli 1 UP + 1 DOWN < $1 (setelah fee) lalu ditukar $1
 * (autoBurn). Hanya memakai harga ask yang tersedia di kedua sisi.
 * @returns {{costPerSet:number, profitPerSet:number}|null}
 */
export function completeSetArb(book, feeRate = 0) {
  const a = book?.up?.bestAsk;
  const b = book?.down?.bestAsk;
  if (a === null || a === undefined || b === null || b === undefined) return null;
  const cost = (a + b) * (1 + feeRate);
  return cost < 1 ? { costPerSet: cost, profitPerSet: 1 - cost } : null;
}

/** Ambil ukuran pool per outcome dari market PARIMUTUEL (beberapa kemungkinan nama field). */
export function parimutuelPools(m, sides) {
  const poolOf = (o) => {
    const src = (m.outcomes ?? []).find((x, i) => (x.index ?? i) === o.index) ?? {};
    for (const f of ['pool', 'poolSize', 'totalAmount', 'amount', 'totalPool', 'volume']) {
      const v = Number(src[f]);
      if (Number.isFinite(v) && v >= 0 && src[f] !== undefined && src[f] !== null) return v;
    }
    for (const f of ['pools', 'outcomePools', 'poolSizes']) {
      const arr = m[f];
      if (Array.isArray(arr) && arr[o.index] !== undefined) {
        const v = Number(typeof arr[o.index] === 'object' ? arr[o.index].amount ?? arr[o.index].pool : arr[o.index]);
        if (Number.isFinite(v)) return v;
      }
    }
    return null;
  };
  const up = poolOf(sides.up);
  const down = poolOf(sides.down);
  if (up === null || down === null) return null;
  const total = Number(m.totalPool);
  return { up, down, total: Number.isFinite(total) && total > 0 ? total : up + down };
}

/**
 * Keputusan untuk market PARIMUTUEL (taruhan pool).
 * Pembayaran per $1 di sisi X ≈ (totalPool·(1-fee) + stake) / (poolX + stake).
 */
export function decideParimutuel({ pUp, pools, feeRate = 0, cfg, bankroll, exposureLeftUsd }) {
  if (pUp === null || !pools) return { action: 'skip', reason: 'data pool/peluang tidak tersedia' };
  const stakeCap = Math.min(cfg.maxOrderUsd, Math.max(0, exposureLeftUsd));
  if (stakeCap < 0.01) return { action: 'skip', reason: 'batas exposure tercapai' };

  let best = null;
  for (const side of ['up', 'down']) {
    const prob = side === 'up' ? pUp : 1 - pUp;
    const pool = pools[side];
    // Cari stake terbaik secara kasar (stake besar menurunkan payout sendiri)
    for (const frac of [1, 0.5, 0.25, 0.1]) {
      const stake = stakeCap * frac;
      const payout = (pools.total * (1 - feeRate) + stake) / (pool + stake);
      const ev = prob * payout - 1;
      const kelly = kellyStakeUsd({ prob, price: 1 / payout, bankroll, fraction: cfg.kellyFraction });
      if (ev >= cfg.minEdge && stake <= kelly + 1e-9 && (!best || ev * stake > best.ev * best.stake)) {
        best = { action: 'bet', side, prob, stake: Math.floor(stake * 100) / 100, payout, ev };
      }
    }
  }
  if (!best || best.stake < 0.01) return { action: 'skip', reason: 'EV pool tidak cukup' };
  return best;
}

/**
 * Perkiraan fee per kontrak.
 *  - 'flat' (default, konservatif): tarif × harga
 *  - 'risk': tarif × min(harga, 1 − harga). Dokumentasi Unhedged menyebut fee memakai
 *    "risk-shaped curve"; pakai ini hanya setelah dicek dengan kolom `fee` di trade live.
 */
export function feeFor(price, rate, model = 'flat') {
  if (!(rate > 0)) return 0;
  // 'official' = rumus resmi Unhedged: harga x (1 - harga) x koefisien (per kontrak)
  if (model === 'official') return rate * price * (1 - price);
  return model === 'risk' ? rate * Math.min(price, 1 - price) : rate * price;
}

/**
 * Strategi SNIPER akhir round: hanya MEMBELI dari penjual yang sudah ada (taker), di detik-detik
 * terakhir, ketika hasil hampir pasti dan masih ada untung setelah fee. Tidak memasang order
 * yang menunggu (menghindari "adverse selection" dari trader yang lebih cepat).
 *
 * @param {object} a
 * @param {number} a.prob        peluang menang sisi yang diunggulkan (sudah dipilih yang paling konservatif)
 * @param {'up'|'down'} a.side
 * @param {object} a.book        hasil bookTop()
 * @param {number} a.feeRate
 * @param {object} a.cfg         snipeMinProb, snipeMaxPrice, snipeMinEv, snipeUsd, feeModel
 * @param {number} a.exposureLeftUsd
 */
export function decideSnipe({ prob, side, book, feeRate = 0, cfg, exposureLeftUsd, bankroll = 0, allowScale = false, lockZ = null, allowBoost = false }) {
  if (!Number.isFinite(prob)) return { action: 'skip', code: 'no_prob', reason: 'peluang tidak tersedia' };
  if (prob < cfg.snipeMinProb) return { action: 'skip', code: 'unsure', reason: `belum pasti (p=${prob.toFixed(3)} < ${cfg.snipeMinProb})` };
  const ask = book?.[side]?.bestAsk ?? null;
  if (ask === null) return { action: 'skip', code: 'no_ask', reason: `tidak ada penjual ${side.toUpperCase()}` };
  if (ask > cfg.snipeMaxPrice) return { action: 'skip', code: 'too_pricey', reason: `ask ${ask.toFixed(2)} > maks ${cfg.snipeMaxPrice}` };
  // Hasil hampir pasti tapi dijual jauh lebih murah: hampir selalu data order book basi / anomali
  if (ask < (cfg.snipeMinPrice ?? 0)) return { action: 'skip', code: 'suspicious', reason: `ask ${ask.toFixed(2)} terlalu murah untuk hasil sepasti ini (data basi?)` };
  // Harga murah = pasar jauh kurang yakin dibanding bot. Data live: tembakan terisi < 0.93 menang
  // jauh lebih jarang daripada perkiraan model, jadi di harga ini bot wajib JAUH lebih yakin.
  if (cfg.snipeCheapPrice > 0 && ask < cfg.snipeCheapPrice && prob < (cfg.snipeCheapMinProb ?? 0.995)) {
    return {
      action: 'skip',
      code: 'cheap_unsure',
      reason: `ask ${ask.toFixed(2)} murah (pasar hanya ~${Math.round(ask * 100)}% yakin): perlu yakin ≥ ${((cfg.snipeCheapMinProb ?? 0.995) * 100).toFixed(1)}%, sekarang ${(prob * 100).toFixed(1)}%`,
    };
  }
  const fee = feeFor(ask, feeRate, cfg.feeModel);
  const ev = prob - ask - fee; // untung harapan per kontrak (USD)
  if (ev < cfg.snipeMinEv) return { action: 'skip', code: 'thin_ev', reason: `untung tipis (${(ev * 100).toFixed(1)}¢ < ${(cfg.snipeMinEv * 100).toFixed(1)}¢)` };
  let sizing = snipeStake({ prob, cost: ask + fee, bankroll, cfg, allowScale, lockZ, allowBoost });
  // Untung minimal per tembakan (SNIPE_MIN_PROFIT_USD): naikkan modal secukupnya agar untung bila menang
  // >= target; bila modal yang diperlukan melebihi SNIPE_MIN_PROFIT_MAX_USD, tembakan dilewati.
  const target = cfg.snipeMinProfitUsd ?? 0;
  const winPerContract = 1 - ask - fee;
  if (target > 0) {
    const needQty = Math.ceil(target / winPerContract - 1e-9);
    const needUsd = needQty * (ask + fee);
    const cap = cfg.snipeMinProfitMaxUsd ?? needUsd;
    if (needUsd > cap + 1e-9) {
      return { action: 'skip', code: 'min_profit', reason: `untung $${target} perlu modal $${needUsd.toFixed(2)} > batas $${cap} (harga ${ask.toFixed(2)})` };
    }
    if (needUsd > sizing.usd + 1e-9) sizing = { ...sizing, usd: needUsd + 1e-6, scaled: true, tier: `untung minimal $${target}` };
  }
  const budget = Math.min(sizing.usd, Math.max(0, exposureLeftUsd));
  const quantity = Math.floor(budget / (ask + fee) + 1e-9);
  if (quantity < 1) return { action: 'skip', code: 'size', reason: exposureLeftUsd <= 0 ? 'batas exposure tercapai' : 'modal per tembakan terlalu kecil' };
  if (target > 0 && quantity * winPerContract < target - 1e-9) {
    return { action: 'skip', code: 'min_profit', reason: `saldo/batas exposure hanya cukup untuk untung $${(quantity * winPerContract).toFixed(2)} < $${target}` };
  }
  return {
    action: 'buy',
    strategy: 'sniper',
    side,
    prob,
    price: ask,
    ask,
    quantity,
    stakeUsd: quantity * ask,
    ev,
    edgeAtAsk: ev,
    fillsNow: true,
    sizing,
  };
}

/**
 * Ukuran tembakan dinamis: makin yakin & makin besar untung per kontrak, makin besar taruhannya.
 * Kelly untuk kontrak $1 yang dibeli seharga C (harga + fee) dengan peluang menang p:
 *     f* = (p − C) / (1 − C)
 * Dipakai sebagian kecil saja (SNIPE_KELLY_FRACTION) karena peluang model bisa salah,
 * lalu dibatasi antara SNIPE_USD (minimum) dan SNIPE_MAX_USD (maksimum).
 * Bila allowScale = false (sniper belum terbukti / baru kalah), selalu pakai minimum.
 */
export function snipeStake({ prob, cost, bankroll, cfg, allowScale, lockZ = null, allowBoost = false }) {
  const min = cfg.snipeUsd;
  const max = Math.max(min, cfg.snipeMaxUsd ?? min);
  // Tingkat "terkunci": bila hasil nyaris mustahil berbalik (jarak aman >= SNIPE_LOCK_Z standar deviasi),
  // taruhan boleh naik ke SNIPE_LOCKED_USD walau sniper belum terbukti. Setengah jalan di (LOCK_Z - 1).
  const lockedUsd = Math.min(max, Math.max(min, cfg.snipeLockedUsd ?? min));
  const lockAt = cfg.snipeLockZ ?? 5;
  let tierUsd = min;
  let tier = 'minimum';
  if (allowBoost && lockZ !== null && lockZ >= lockAt) {
    tierUsd = lockedUsd;
    tier = 'terkunci';
  } else if (allowBoost && lockZ !== null && lockZ >= lockAt - 1) {
    tierUsd = (min + lockedUsd) / 2;
    tier = 'hampir terkunci';
  }
  if (!allowScale || !(cost > 0 && cost < 1) || !(bankroll > 0)) {
    return { usd: tierUsd, kelly: null, scaled: tierUsd > min + 1e-9, tier };
  }
  const kelly = Math.max(0, (prob - cost) / (1 - cost));
  const kellyUsd = Math.min(max, Math.max(min, bankroll * (cfg.snipeKellyFraction ?? 0.05) * kelly));
  const usd = Math.max(kellyUsd, tierUsd);
  return { usd, kelly, scaled: usd > min + 1e-9, tier: usd > tierUsd + 1e-9 ? 'terbukti' : tier };
}

/**
 * Konfirmasi "arah tidak berbalik" untuk taruhan besar.
 * Jarak aman (z) sisi yang dipilih harus sudah diamati minimal `confirmSec` detik, dan
 * selama itu tidak menyusut (z terakhir >= z awal x shrinkTol). Bila harga bergerak mendekati
 * batas menang/kalah, z menyusut -> tidak dikonfirmasi -> taruhan tetap minimum.
 *
 * @param {{at:number, z:number|null}[]} hist  riwayat z UP (dicatat setiap evaluasi)
 * @returns {{confirmed:boolean, zHeld:number|null, heldSec:number, shrinking:boolean}}
 *   zHeld = z TERENDAH selama jendela konfirmasi (dipakai menentukan tingkat taruhan)
 */
export function lockStability(hist, side, { now = Date.now(), confirmSec = 3, shrinkTol = 0.9 } = {}) {
  const none = { confirmed: false, zHeld: null, heldSec: 0, shrinking: false };
  if (!hist?.length) return none;
  const from = now - confirmSec * 1000;
  // Titik awal = sampel terakhir yang umurnya >= confirmSec
  let start = -1;
  for (let i = hist.length - 1; i >= 0; i--) {
    if (hist[i].at <= from) {
      start = i;
      break;
    }
  }
  if (start < 0) return { ...none, heldSec: (now - hist[0].at) / 1000 };
  const zs = hist.slice(start).map((x) => (x.z === null || x.z === undefined ? null : side === 'up' ? x.z : -x.z));
  const heldSec = (now - hist[start].at) / 1000;
  if (zs.some((z) => z === null || Number.isNaN(z))) return { ...none, heldSec };
  const zHeld = Math.min(...zs);
  const first = zs[0];
  const last = zs.at(-1);
  const shrinking = first > 0 && last < first * shrinkTol;
  return { confirmed: !shrinking, zHeld, heldSec, shrinking, zStart: first, zNow: last };
}

export const SNIPE_REASON_LABEL = {
  no_prob: 'peluang tak tersedia',
  unsure: 'belum pasti',
  no_ask: 'tidak ada penjual',
  too_pricey: 'harga terlalu mahal',
  thin_ev: 'untung tipis setelah fee',
  size: 'batas modal',
  data: 'data belum lengkap',
  suspicious: 'harga mencurigakan (data basi?)',
  shrinking: 'harga bergerak mendekati batas',
  cheap_unsure: 'harga murah, bot kurang yakin',
  min_profit: 'untung per tembakan di bawah target',
  fresh_room: 'pengaman: harga terbaru di sisi kalah',
  fresh_move: 'pengaman: harga bergerak ke arah batas',
  fresh_z: 'pengaman: ruang aman terlalu sempit',
  fresh_data: 'pengaman: data per detik tidak lengkap',
  off: 'sniper dimatikan (mode pantau)',
};

/**
 * Catat peluang sniper sepanjang satu round: peluang tertinggi, ask terbaik, dan untung terbaik
 * menurut DUA asumsi fee (flat = tarif x harga, risk = tarif x min(harga, 1-harga)).
 * Dipakai untuk menjawab: "apakah peluang untung memang ada di market ini?"
 */
export function updateSnipeScan(scan, { prob, side, ask, feeRate = 0, secondsLeft, code, minProb = 0.97 }) {
  const s = scan ?? { ticks: 0, maxProb: null, bestFlat: null, bestRisk: null, bestEligible: null, eligibleAsks: 0, reasons: {}, fired: false, probe: false };
  s.ticks++;
  if (code) s.reasons[code] = (s.reasons[code] ?? 0) + 1;
  if (Number.isFinite(prob) && (s.maxProb === null || prob > s.maxProb)) s.maxProb = prob;
  if (Number.isFinite(prob) && ask !== null && ask !== undefined) {
    const sec = Math.round(secondsLeft);
    const evFlat = prob - ask - feeFor(ask, feeRate, 'flat');
    const evRisk = prob - ask - feeFor(ask, feeRate, 'official'); // bestRisk = dengan fee resmi
    if (!s.bestFlat || evFlat > s.bestFlat.ev) s.bestFlat = { ev: evFlat, ask, prob, side, sec };
    if (!s.bestRisk || evRisk > s.bestRisk.ev) s.bestRisk = { ev: evRisk, ask, prob, side, sec };
    // Momen yang memenuhi syarat sniper: peluang >= minimal DAN ada penjual
    if (prob >= minProb) {
      s.eligibleAsks = (s.eligibleAsks ?? 0) + 1;
      if (!s.bestEligible || evRisk > s.bestEligible.ev) s.bestEligible = { ev: evRisk, ask, prob, side, sec };
    }
  }
  return s;
}

/** Ringkasan satu round sniper dalam satu kalimat. */
export function describeSnipeScan(scan) {
  if (!scan) return 'sniper: tidak ada data round ini';
  const cents = (x) => `${x >= 0 ? '+' : '−'}${Math.abs(x * 100).toFixed(1)}¢`;
  const top = Object.entries(scan.reasons).sort((a, b) => b[1] - a[1])[0];
  const parts = [`p maks ${scan.maxProb !== null ? (scan.maxProb * 100).toFixed(1) + '%' : '-'}`];
  if (scan.bestEligible) {
    const b = scan.bestEligible;
    parts.push(`saat yakin: ask terbaik ${b.ask.toFixed(2)} (${b.side.toUpperCase()}, sisa ${b.sec}s, p ${(b.prob * 100).toFixed(1)}%) → untung ${cents(b.ev)}`);
  } else if (scan.bestFlat) {
    parts.push('saat yakin: tidak ada penjual di sisi pemenang');
  } else {
    parts.push('tidak pernah ada penjual');
  }
  const status = scan.fired ? 'MENEMBAK' : scan.probe ? 'probe 1 kontrak' : `tidak menembak${top ? ` (paling sering: ${SNIPE_REASON_LABEL[top[0]] ?? top[0]})` : ''}`;
  return `round selesai: ${status} · ${parts.join(' · ')}`;
}

/**
 * MODE PEMBUKA: pembelian kecil lebih awal di round (sebelum jendela sniper), hanya dari penjual yang
 * sudah ada, dan hanya bila peluang model cukup tinggi serta masih untung setelah fee.
 */
export function decideOpener({ prob, side, book, feeRate = 0, cfg, exposureLeftUsd }) {
  if (!Number.isFinite(prob)) return { action: 'skip', code: 'no_prob', reason: 'peluang tidak tersedia' };
  if (prob < cfg.openerMinProb) return { action: 'skip', code: 'unsure', reason: `arah belum cukup jelas (p=${prob.toFixed(2)} < ${cfg.openerMinProb})` };
  const ask = book?.[side]?.bestAsk ?? null;
  if (ask === null) return { action: 'skip', code: 'no_ask', reason: `tidak ada penjual ${side.toUpperCase()}` };
  if (ask > cfg.openerMaxPrice) return { action: 'skip', code: 'too_pricey', reason: `ask ${ask.toFixed(2)} > maks ${cfg.openerMaxPrice} (bagian sniper)` };
  if (ask < cfg.openerMinPrice) return { action: 'skip', code: 'suspicious', reason: `ask ${ask.toFixed(2)} < min ${cfg.openerMinPrice}` };
  const fee = feeFor(ask, feeRate, cfg.feeModel);
  const ev = prob - ask - fee;
  if (ev < cfg.openerMinEdge) return { action: 'skip', code: 'thin_ev', reason: `untung tipis (${(ev * 100).toFixed(1)}¢ < ${(cfg.openerMinEdge * 100).toFixed(1)}¢)` };
  const quantity = Math.floor(Math.min(cfg.openerUsd, Math.max(0, exposureLeftUsd)) / (ask + fee));
  if (quantity < 1) return { action: 'skip', code: 'size', reason: 'batas exposure tercapai / modal terlalu kecil' };
  return { action: 'buy', strategy: 'opener', side, prob, price: ask, ask, quantity, stakeUsd: quantity * ask, ev, edgeAtAsk: ev, fillsNow: true };
}

/**
 * Aturan "berbalik murah" (sisa CHEAP.sec detik terakhir): model yakin >= CHEAP.minProb pada satu arah, tetapi pasar
 * masih menjual sisi itu murah (< CHEAP.maxPrice) dan untung yang diharapkan >= CHEAP.minEdge per kontrak.
 * `usd` = modal per pembelian (bayangan $2, uang asli CHEAP_USD).
 */
export const CHEAP = { sec: 60, minProb: 0.6, maxPrice: 0.5, minEdge: 0.1, usd: 2 };

/**
 * Keputusan berbalik murah, sama untuk bayangan & uang asli (CHEAP_ENABLED). Yakin = yang paling hati-hati antara
 * model mentah & terkalibrasi. Membeli di ask yang terlihat (langsung terisi bila penjual masih ada).
 */
export function decideCheap({ pUp, pUpRaw, book, feeRate = 0, feeModel, usd = CHEAP.usd, exposureLeftUsd = Infinity }) {
  if (!Number.isFinite(pUp) || !Number.isFinite(pUpRaw)) return { action: 'skip', code: 'no_prob', reason: 'peluang tidak tersedia' };
  const side = pUp >= 0.5 ? 'up' : 'down';
  const sp = (x) => (side === 'up' ? x : 1 - x);
  const prob = Math.min(sp(pUp), sp(pUpRaw));
  if (!(prob >= CHEAP.minProb)) return { action: 'skip', code: 'unsure', reason: `yakin ${(prob * 100).toFixed(1)}% < ${CHEAP.minProb * 100}%` };
  const ask = book?.[side]?.bestAsk ?? null;
  if (ask === null || !(ask > 0)) return { action: 'skip', code: 'no_ask', reason: `tidak ada penjual ${side.toUpperCase()}` };
  if (ask >= CHEAP.maxPrice) return { action: 'skip', code: 'not_cheap', reason: `ask ${ask.toFixed(2)} >= ${CHEAP.maxPrice} (tidak murah)` };
  const fee = feeFor(ask, feeRate, feeModel);
  const ev = prob - ask - fee;
  if (ev < CHEAP.minEdge) return { action: 'skip', code: 'thin_ev', reason: `untung tipis (${(ev * 100).toFixed(1)}¢ < ${(CHEAP.minEdge * 100).toFixed(0)}¢)` };
  const quantity = Math.floor(Math.min(usd, Math.max(0, exposureLeftUsd)) / (ask + fee) + 1e-9);
  if (quantity < 1) return { action: 'skip', code: 'size', reason: 'batas exposure tercapai / modal terlalu kecil' };
  return { action: 'buy', strategy: 'cheap', side, prob, price: ask, ask, quantity, stakeUsd: quantity * ask, ev, edgeAtAsk: ev, fillsNow: true };
}

/**
 * Arah gerak harga sebelum membeli, dilihat dari sisi yang dibeli: pct = perubahan harga ~10 detik terakhir (% , positif =
 * bergerak ke sisi yang dibeli), z = perubahan itu dibagi gerak normal (sigma per detik x akar detik). null bila tidak
 * ada harga pembanding.
 */
export function priceMove({ side, spot, before, ageMs, sigma = null }) {
  if (!(spot > 0) || !(before > 0) || !(ageMs > 0)) return null;
  const sign = side === 'up' ? 1 : -1;
  const sec = ageMs / 1000;
  const pct = sign * ((spot - before) / before) * 100;
  const z = sigma > 0 ? (sign * Math.log(spot / before)) / (sigma * Math.sqrt(sec)) : null;
  return { pct: Math.round(pct * 1e6) / 1e6, z: z === null ? null : Math.round(z * 1000) / 1000, sec: Math.round(sec * 10) / 10 };
}

/** Kelompok arah gerak: 'searah' / 'datar' / 'melawan' (> setengah gerak normal), null bila tidak tercatat. */
export function moveDir(move) {
  if (!move) return null;
  if (Number.isFinite(move.z)) return move.z >= 0.5 ? 'searah' : move.z <= -0.5 ? 'melawan' : 'datar';
  if (!Number.isFinite(move.pct)) return null;
  return move.pct >= 0.005 ? 'searah' : move.pct <= -0.005 ? 'melawan' : 'datar';
}

/**
 * Harga saat membeli dibanding rata-rata 60 detik yang sudah berjalan, dari sisi yang dibeli: 'mendukung' = harga
 * lebih jauh ke sisi yang dibeli daripada rata-ratanya, 'melawan' = harga sudah kembali ke arah acuan. null bila
 * rata-rata baru < 5 detik.
 */
export function vsAvgDir({ side, spot, knownAvg, knownCount }) {
  if (!(spot > 0) || !(knownAvg > 0) || !(knownCount >= 5)) return null;
  const d = side === 'up' ? spot - knownAvg : knownAvg - spot;
  return d >= 0 ? 'mendukung' : 'melawan';
}
