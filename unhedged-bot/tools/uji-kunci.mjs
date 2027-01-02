// Uji ulang strategi KUNCI PROFIT (src/lock.js) dengan jalur harga ASLI Binance per detik.
//
//   node tools/uji-kunci.mjs [hari] [folder-data]      (default 10 hari, folder ./data-uji-kunci; data diunduh sekali)
//
// Yang ASLI    : harga per detik BTC/ETH/SOL, harga acuan & hasil round (aturan rata-rata 60 detik).
// Yang TIRUAN  : order book. Riwayat order book Unhedged tidak tersedia, jadi penjual dibuat dari harga wajar + gangguan acak
//                + jarak jual, dan dijalankan di beberapa "jenis pasar": lebih lambat, sama cepat, atau lebih cepat dari bot.
// Jadi hasilnya HANYA untuk membandingkan aturan satu sama lain, BUKAN ramalan untung di Unhedged.
import fs from 'node:fs';
import path from 'node:path';
import { estimateVolatility } from '../src/model.js';
import { LockRound, lockProb } from '../src/lock.js';

const days = Number(process.argv[2] ?? 10);
const dir = process.argv[3] ?? 'data-uji-kunci';
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];
const CFG = { lockUsd: 2, lockMinEdge: 0.06, lockMinProfit: 0.03, lockRisk: 0.05, lockMinLead: 0.2, lockMaxSec: 240, lockMinSec: 8, lockMinPrice: 0.1, lockMaxPrice: 0.9, lockTargetUsd: 0.5, lockTargetUntilSec: 60, lockMaxQty: 4, feeModel: 'official' };

async function download(symbol, start, end) {
  const closes = new Float64Array((end - start) / 1000).fill(NaN);
  const jobs = [];
  for (let t = start; t < end; t += 1000_000) jobs.push(t);
  const worker = async () => {
    for (let t = jobs.shift(); t !== undefined; t = jobs.shift()) {
      const res = await fetch(`https://data-api.binance.vision/api/v3/klines?symbol=${symbol}&interval=1s&startTime=${t}&endTime=${Math.min(end, t + 1000_000) - 1}&limit=1000`);
      if (!res.ok) throw new Error(`Binance ${res.status}`);
      for (const k of await res.json()) closes[(k[0] - start) / 1000] = Number(k[4]);
    }
  };
  await Promise.all(Array.from({ length: 6 }, worker));
  for (let i = 1; i < closes.length; i++) if (Number.isNaN(closes[i])) closes[i] = closes[i - 1];
  return closes;
}

async function load() {
  fs.mkdirSync(dir, { recursive: true });
  const end = Math.floor(Date.now() / 86_400_000) * 86_400_000;
  const out = {};
  for (const s of SYMBOLS) {
    const file = path.join(dir, `${s}-${days}-${end}.bin`);
    if (!fs.existsSync(file)) {
      console.log(`mengunduh ${s} ${days} hari...`);
      fs.writeFileSync(file, Buffer.from((await download(s, end - days * 86_400_000, end)).buffer));
    }
    const b = fs.readFileSync(file);
    out[s] = new Float64Array(b.buffer.slice(b.byteOffset, b.byteOffset + b.length));
  }
  return out;
}

/** Semua round 5 menit: hasil asli + harga wajar UP (fungsi yang sama dengan bot) di tiap sisa detik. */
function buildRounds(data) {
  const rounds = [];
  for (const c of Object.values(data)) {
    const cum = new Float64Array(c.length + 1);
    for (let i = 0; i < c.length; i++) cum[i + 1] = cum[i] + c[i];
    for (let e = 7800; e <= c.length; e += 300) {
      const strike = (cum[e - 300] - cum[e - 360]) / 60;
      const series = [];
      for (let m = e / 60 - 125; m < e / 60 - 5; m++) series.push({ t: m * 60_000, p: c[(m + 1) * 60 - 1] });
      const sigma = estimateVolatility(series);
      const fair = new Float32Array(281);
      for (let left = 1; left <= 280; left++) {
        const now = e - left;
        const known = Math.max(0, 60 - left);
        fair[left] = lockProb({ spot: c[now - 1], threshold: strike, secondsLeft: left, avgSeconds: 60, knownSum: cum[now] - cum[now - known], knownCount: known, sigma }) ?? 0.5;
      }
      rounds.push({ e, up: (cum[e] - cum[e - 60]) / 60 >= strike ? 1 : 0, fair });
    }
  }
  return rounds;
}

let seed = 1;
const rnd = () => (seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296;
const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-12)) * Math.cos(2 * Math.PI * rnd());
const sig = (x) => 1 / (1 + Math.exp(-x));
const logit = (p) => Math.log(p / (1 - p));

function run(rounds, { delay, spread = 0.015, noise = 0.2, cfg = {} }) {
  seed = 11;
  const c = { ...CFG, ...cfg };
  const res = [];
  for (const r of rounds) {
    const round = new LockRound(c);
    const shift = Array.isArray(delay) ? delay[Math.floor(rnd() * delay.length)] : delay;
    let ou = noise * gauss();
    for (let left = 278; left >= 2; left--) {
      ou = ou * 0.965 + noise * 0.262 * gauss();
      const mid = sig(logit(Math.min(0.9999, Math.max(0.0001, r.fair[Math.max(1, Math.min(280, left + shift))]))) + ou);
      const ask = (p) => (p + spread >= 0.995 ? null : Math.ceil((p + spread) * 100) / 100);
      round.step({ t: -left * 1000, left, p: r.fair[left], up: ask(mid), dn: ask(1 - mid) });
      if (round.locked) break;
    }
    if (round.spent > 0) res.push({ e: r.e, pnl: round.pnl(r.up), locked: round.locked });
  }
  res.sort((a, b) => a.e - b.e);
  const n = res.length;
  if (!n) return '     0 round dibeli';
  const mean = res.reduce((a, x) => a + x.pnl, 0) / n;
  const sd = Math.sqrt(res.reduce((a, x) => a + (x.pnl - mean) ** 2, 0) / n);
  const share = (f) => `${Math.round((res.filter(f).length / n) * 100)}%`.padStart(4);
  return `${String(n).padStart(6)} round dibeli · terkunci ${share((x) => x.locked)} · untung ${share((x) => x.pnl > 0)} · rata² ${mean >= 0 ? '+' : '−'}$${Math.abs(mean).toFixed(3)} · naik-turun $${sd.toFixed(2)}`;
}

const rounds = buildRounds(await load());
console.log(`${rounds.length} round 5 menit asli (BTC/ETH/SOL, ${days} hari)\n`);

console.log('1) Ketepatan harga wajar: yakin model -> menang sebenarnya');
for (const left of [180, 120, 60, 30]) {
  const bins = new Map();
  for (const r of rounds) {
    const q = Math.max(r.fair[left], 1 - r.fair[left]);
    const k = Math.min(9, Math.floor((q - 0.5) * 20));
    const b = bins.get(k) ?? [0, 0, 0];
    bins.set(k, [b[0] + 1, b[1] + q, b[2] + ((r.fair[left] >= 0.5) === !!r.up ? 1 : 0)]);
  }
  console.log(`   sisa ${String(left).padStart(3)} dtk: ${[...bins].sort((a, b) => a[0] - b[0]).map(([, [n, q, w]]) => `${Math.round((q / n) * 100)}→${Math.round((w / n) * 100)}%`).join('  ')}`);
}

const HOLD = { lockMinProfit: 9 };
console.log('\n2) Aturan di order book TIRUAN (bukan ramalan untung)');
for (const [name, o] of [
  ['pasar 3 dtk lebih lambat', { delay: 3 }],
  ['pasar 1 dtk lebih lambat', { delay: 1 }],
  ['sama cepat', { delay: 0 }],
  ['pasar 1 dtk lebih cepat', { delay: -1 }],
  ['pasar 3 dtk lebih cepat', { delay: -3 }],
  ['campur', { delay: [-3, 0, 3] }],
  ['campur, jarak jual 3¢', { delay: [-3, 0, 3], spread: 0.03 }],
]) {
  console.log(`   ${name}`);
  console.log(`     kunci profit          ${run(rounds, o)}`);
  console.log(`     kunci secepatnya      ${run(rounds, { ...o, cfg: { lockTargetUsd: 0 } })}`);
  console.log(`     tanpa mengunci        ${run(rounds, { ...o, cfg: HOLD })}`);
  console.log(`     tanpa detektor cepat  ${run(rounds, { ...o, cfg: { lockMinLead: -2 } })}`);
}
