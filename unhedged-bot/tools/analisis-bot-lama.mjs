// Analisis log bot "unhedged-last-second" (/opt/unhedged-bot/data/bot.log): apakah membeli di detik-detik
// terakhir (di bawah 60 dtk, harga 0.80-0.93) benar-benar untung? Hanya membaca.
//   node tools/analisis-bot-lama.mjs [/opt/unhedged-bot/data/bot.log]
import fs from 'node:fs';
import readline from 'node:readline';

export function parseLog(lines) {
  const lastSignal = new Map(); // "label|side" -> sinyal terakhir
  const open = new Map(); // "acct|label|side" -> fill yang menunggu hasil
  const trades = [];
  for (const line of lines) {
    const ts = Date.parse(line.slice(0, 24));
    let m = line.match(/SIGNAL (.+?) BUY (Up|Down) p=([\d.]+) ask=([\d.]+) edge=(-?[\d.]+) left=([\d.]+)s/);
    if (m) {
      lastSignal.set(`${m[1]}|${m[2]}`, { p: +m[3], ask: +m[4], edge: +m[5], left: +m[6], ts });
      continue;
    }
    m = line.match(/LIVE FILL acct(\d+) (.+?) (Up|Down) ([\d.]+)@([\d.]+) cost=\$([\d.]+)(?: fee=\$([\d.]+))?/);
    if (m) {
      const sig = lastSignal.get(`${m[2]}|${m[3]}`) ?? {};
      open.set(`${m[1]}|${m[2]}|${m[3]}`, { acct: +m[1], label: m[2], side: m[3], qty: +m[4], price: +m[5], cost: +m[6], fee: +(m[7] ?? 0), ...sig, ts });
      continue;
    }
    m = line.match(/LIVE (\w+) acct(\d+) (.+?) (Up|Down) pnl=([+-]?)\$?(-?[\d.]+)/);
    if (m && m[1] !== 'FILL') {
      const key = `${m[2]}|${m[3]}|${m[4]}`;
      const f = open.get(key);
      if (!f) continue;
      open.delete(key);
      const pnl = (m[5] === '-' ? -1 : 1) * Number(m[6]);
      trades.push({ ...f, pnl, won: pnl > 0, asset: f.label.split(' ')[0] });
    }
  }
  return trades;
}

const bucket = (x, edges, fmt) => {
  if (!Number.isFinite(x)) return '?';
  for (let i = 0; i < edges.length; i++) if (x < edges[i]) return i === 0 ? `<${fmt(edges[0])}` : `${fmt(edges[i - 1])}-${fmt(edges[i])}`;
  return `>=${fmt(edges.at(-1))}`;
};
const BY = {
  'harga beli': (t) => bucket(t.price, [0.7, 0.8, 0.85, 0.9, 0.93, 0.97], (x) => x.toFixed(2)),
  'sisa waktu (dtk)': (t) => bucket(t.left, [15, 30, 45, 60, 120], (x) => String(x)),
  'edge bot': (t) => bucket(t.edge, [0.02, 0.04, 0.06, 0.1], (x) => `${Math.round(x * 100)}¢`),
  'peluang bot': (t) => bucket(t.p, [0.85, 0.9, 0.95, 0.98], (x) => x.toFixed(2)),
  aset: (t) => t.asset,
  'durasi market': (t) => t.label.replace(/^\S+\s*/, '') || '?',
  'tanggal (WIB)': (t) => new Date(t.ts + 7 * 3600_000).toISOString().slice(5, 10),
};

function stats(ts) {
  const n = ts.length;
  const wins = ts.filter((t) => t.won).length;
  const pnl = ts.reduce((s, t) => s + t.pnl, 0);
  const cost = ts.reduce((s, t) => s + t.cost, 0);
  const avgPrice = n ? ts.reduce((s, t) => s + t.price, 0) / n : 0;
  return { n, wins, pnl, cost, avgPrice };
}

const usd = (x) => `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const row = (k, s) =>
  `  ${String(k).padEnd(11)} ${String(s.n).padStart(5)}  ${((s.wins / s.n) * 100).toFixed(1).padStart(5)}%  impas ${(s.avgPrice * 100).toFixed(1).padStart(5)}%  ${usd(s.pnl).padStart(9)}  ROI ${((s.pnl / s.cost) * 100).toFixed(1).padStart(6)}%`;

export function report(trades, nowMs = Date.now()) {
  const L = [];
  if (!trades.length) return 'Tidak ada transaksi selesai yang terbaca di log.';
  const accts = new Set(trades.map((t) => t.acct)).size;
  const all = stats(trades);
  const first = new Date(Math.min(...trades.map((t) => t.ts)) + 7 * 3600_000).toISOString().slice(0, 16).replace('T', ' ');
  L.push(`ANALISIS BOT LAMA (unhedged-last-second) · ${trades.length} transaksi selesai dari ${accts} akun · sejak ${first} WIB`);
  L.push(`Total: menang ${((all.wins / all.n) * 100).toFixed(1)}% vs impas ${(all.avgPrice * 100).toFixed(1)}% · ${usd(all.pnl)} · ROI ${((all.pnl / all.cost) * 100).toFixed(1)}%`);
  const recent = trades.filter((t) => t.ts >= nowMs - 86_400_000);
  if (recent.length) {
    const r = stats(recent);
    L.push(`24 jam terakhir: ${r.n} transaksi · menang ${((r.wins / r.n) * 100).toFixed(1)}% · ${usd(r.pnl)}`);
  }
  L.push('(impas = harga beli rata-rata: menang harus lebih sering dari ini supaya untung)');
  for (const [name, fn] of Object.entries(BY)) {
    const groups = new Map();
    for (const t of trades) {
      const k = fn(t);
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(t);
    }
    L.push('', `== Menurut ${name} ==`, `  ${'kelompok'.padEnd(11)} ${'trade'.padStart(5)}  menang`);
    for (const k of [...groups.keys()].sort()) L.push(row(k, stats(groups.get(k))));
  }
  const late = trades.filter((t) => t.left < 60);
  if (late.length) {
    const s = stats(late);
    L.push('', `KHUSUS di bawah 60 dtk: ${s.n} transaksi · menang ${((s.wins / s.n) * 100).toFixed(1)}% vs impas ${(s.avgPrice * 100).toFixed(1)}% · ${usd(s.pnl)} · ROI ${((s.pnl / s.cost) * 100).toFixed(1)}%`);
  }
  return L.join('\n');
}

async function main() {
  const file = process.argv[2] ?? '/opt/unhedged-bot/data/bot.log';
  if (!fs.existsSync(file)) {
    console.log(`File tidak ada: ${file}`);
    return;
  }
  const lines = [];
  const rl = readline.createInterface({ input: fs.createReadStream(file), crlfDelay: Infinity });
  for await (const line of rl) if (/SIGNAL|LIVE /.test(line)) lines.push(line);
  console.log(report(parseLog(lines)));
}

if (import.meta.url === `file://${process.argv[1]}`) main();
