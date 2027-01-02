// Ringkasan PnL GABUNGAN semua akun ke Telegram.
//
// Setiap bot (satu per akun) menulis hasil market ke <logDir>/decisions.jsonl dan ringkasan akunnya
// ke <logDir>/status.json. Proses ini membaca keduanya untuk semua akun. Saat ada round yang
// ditembak lalu selesai, proses ini menunggu sebentar (agar hasil semua akun masuk) lalu mengirim
// SATU pesan: hasil round tiap akun + PnL hari ini / total / saldo per akun + jumlah semuanya.
import fs from 'node:fs';
import path from 'node:path';
import { StringDecoder } from 'node:string_decoder';
import { isSettleRecord, tradesFromRecords, forEachRecord, inMode } from './analytics.js';
import { durationLabel } from './markets.js';
import { escapeHtml as h } from './notify.js';
import { formatIdr } from './fx.js';

const usd = (x, sign = false) =>
  Number.isFinite(x) ? `${x < 0 ? '−' : sign && x > 0 ? '+' : ''}$${Math.abs(x).toFixed(2)}` : '-';
/** Win rate: "100%" bila tidak pernah kalah, selain itu 1 desimal ("99.2%"). */
const winPct = (w, n) => (n > 0 ? `${((w / n) * 100).toFixed(w === n ? 0 : 1)}%` : '-');
/** Jam WIB (UTC+7, tanpa musim panas). */
const wib = (ms) => new Date(ms + 7 * 3600_000).toISOString().slice(11, 16);
const LINE = '━━━━━━━━━━━━━━━━━━';

/** Baca file .env sederhana TANPA mengubah process.env (aman untuk banyak akun dalam satu proses). */
export function parseEnvFile(file) {
  const out = {};
  if (!fs.existsSync(file)) return out;
  for (const line of fs.readFileSync(file, 'utf8').split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$/);
    if (!m) continue;
    let v = m[2];
    if (/^(['"]).*\1$/.test(v)) v = v.slice(1, -1);
    out[m[1]] = v;
  }
  return out;
}

/** Daftar akun dari file .env dan .env.<nama> (aturan yang sama dengan ecosystem.config.cjs). */
export function discoverAccounts(dir) {
  const files = fs
    .readdirSync(dir)
    .filter((f) => f === '.env' || (f.startsWith('.env.') && f !== '.env.example' && !f.endsWith('.bak')))
    .sort((a, b) => (a === '.env' ? -1 : b === '.env' ? 1 : a.localeCompare(b, undefined, { numeric: true })));
  return files.map((f) => {
    const env = parseEnvFile(path.join(dir, f));
    const fileAccount = f === '.env' ? '' : f.slice(5);
    return {
      file: f,
      name: env.ACCOUNT_NAME || fileAccount || 'Utama',
      logDir: path.resolve(dir, env.LOG_DIR || (fileAccount ? `logs-${fileAccount}` : 'logs')),
      dryRun: env.DRY_RUN ? /^(1|true|yes|ya|on)$/i.test(env.DRY_RUN) : true, // sama dengan config.js: default simulasi
    };
  });
}

/**
 * Data yang dipakai laporan: --simulasi atau --live bila ditulis di perintah. Tanpa pilihan: simulasi bila SEMUA akun
 * berjalan simulasi (DRY_RUN=true), selain itu uang asli.
 * @returns {{ mode: 'live'|'sim', note: string, args: string[] }} args = argumen tanpa pilihan mode
 */
export function reportMode(args, accounts = []) {
  const isSim = (a) => a === '--simulasi' || a === '--sim';
  const isLive = (a) => a === '--live' || a === '--asli';
  const auto = accounts.length > 0 && accounts.every((a) => a.dryRun) ? 'sim' : 'live';
  const mode = args.some(isSim) ? 'sim' : args.some(isLive) ? 'live' : auto;
  const note =
    mode === 'sim'
      ? 'DATA: SIMULASI, bukan uang asli\n(data uang asli: tambahkan --live)'
      : 'DATA: UANG ASLI\n(data simulasi: tambahkan --simulasi)';
  return { mode, note, args: args.filter((a) => !isSim(a) && !isLive(a)) };
}

/** Membaca baris BARU dari file JSONL yang terus ditambah (mulai dari ukuran file saat dibuat). */
export class JournalTail {
  constructor(file, { fromStart = false } = {}) {
    this.file = file;
    this.offset = !fromStart && fs.existsSync(file) ? fs.statSync(file).size : 0;
    this.rest = '';
    this.dec = new StringDecoder('utf8');
  }

  read() {
    if (!fs.existsSync(this.file)) return [];
    const size = fs.statSync(this.file).size;
    if (size < this.offset) {
      // File diganti/dipotong: mulai lagi dari awal
      this.offset = 0;
      this.rest = '';
      this.dec = new StringDecoder('utf8');
    }
    if (size === this.offset) return [];
    const out = [];
    const fd = fs.openSync(this.file, 'r');
    try {
      const buf = Buffer.alloc(Math.min(size - this.offset, 4 << 20));
      const n = fs.readSync(fd, buf, 0, buf.length, this.offset);
      this.offset += n;
      const lines = (this.rest + this.dec.write(buf.subarray(0, n))).split('\n');
      this.rest = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          out.push(JSON.parse(line));
        } catch {
          /* lewati baris rusak */
        }
      }
    } finally {
      fs.closeSync(fd);
    }
    return out;
  }
}

export class SummaryWatcher {
  /**
   * @param {{accounts: {name:string, logDir:string}[], notifier: {send:(html:string)=>void}, waitMs?: number, log?: any, now?: () => number}} o
   */
  constructor({ accounts, notifier, waitMs = 45_000, log = null, now = () => Date.now(), fx = null }) {
    this.accounts = accounts.map((a) => ({ ...a, tail: new JournalTail(path.join(a.logDir, 'decisions.jsonl')) }));
    this.fx = fx; // kurs USD->IDR (opsional), {rate, source}
    this.notifier = notifier;
    this.waitMs = waitMs;
    this.log = log;
    this.now = now;
    this.batches = new Map(); // menit berakhirnya market -> {firstAt, endMs, items}
  }

  /** Baca hasil baru semua akun; kirim ringkasan untuk round yang sudah ditunggu cukup lama. */
  poll() {
    for (const a of this.accounts) {
      for (const r of a.tail.read()) {
        if (!isSettleRecord(r) || r.live !== true) continue;
        const [t] = tradesFromRecords([r]);
        if (!t || t.probe) continue;
        const endMs = r.endMs ?? Date.parse(r.ts);
        const key = Math.round(endMs / 60_000);
        let b = this.batches.get(key);
        if (!b) {
          b = { firstAt: this.now(), endMs, items: [] };
          // Round baru: ambil kurs terbaru sekarang, siap dipakai saat ringkasan dikirim
          this.fx?.refresh?.()?.catch?.(() => {});
        }
        b.items.push({ account: a.name, asset: r.asset, durationSec: r.durationSec ?? 300, side: t.side, won: t.won, pnl: t.pnl, quantity: t.quantity, price: t.price, strategy: t.strategy, opener: (r.paper?.openerQty ?? 0) > 0, firstBuy: r.paper?.firstBuy ?? 'opener' });
        this.batches.set(key, b);
      }
    }
    const sent = [];
    for (const [key, b] of this.batches) {
      if (this.now() - b.firstAt < this.waitMs) continue;
      this.batches.delete(key);
      const html = this.message(b);
      this.notifier.send(html);
      sent.push(html);
    }
    return sent;
  }

  statusOf(a) {
    try {
      return JSON.parse(fs.readFileSync(path.join(a.logDir, 'status.json'), 'utf8'));
    } catch {
      return null;
    }
  }

  message(b) {
    const label = (x) => `${x.asset}${x.durationSec && x.durationSec !== 300 ? ' ' + durationLabel(x.durationSec) : ''}`;
    const order = new Map(this.accounts.map((a, i) => [a.name, i]));
    const items = [...b.items].sort((x, y) => (order.get(x.account) ?? 99) - (order.get(y.account) ?? 99));
    const roundPnl = items.reduce((s, x) => s + x.pnl, 0);
    const lines = ['📊 <b>RINGKASAN SEMUA AKUN</b>', `🕒 Round berakhir ${wib(b.endMs)} WIB`, '', '🎯 <b>Hasil round ini</b>'];
    for (const x of items) {
      lines.push(
        `${x.won ? '✅' : '❌'} <b>${h(x.account)}</b> · ${h(label(x))} ${x.side.toUpperCase()}${x.strategy === 'opener' ? ' 🟦' : x.strategy === 'late' ? ' ⏱️' : x.strategy === 'cheap' ? ' 🔻' : x.opener ? (x.firstBuy === 'late' ? ' ⏱️+🎯' : ' 🟦+🎯') : ''} · ${Math.abs(x.quantity - Math.round(x.quantity)) < 0.005 ? Math.round(x.quantity) : x.quantity.toFixed(2)} @ ${x.price.toFixed(2)} → <b>${usd(x.pnl, true)}</b>`,
      );
    }
    // "Hari ini" bot berganti setiap 00:00 UTC = 07:00 WIB
    if (items.some((x) => x.strategy === 'opener' || (x.opener && x.firstBuy !== 'late'))) lines.push('<i>🟦 = pembuka $2 · 🟦+🎯 = pembuka lalu ditambah sniper</i>');
    if (items.some((x) => x.strategy === 'late' || (x.opener && x.firstBuy === 'late'))) lines.push('<i>⏱️ = pembeli akhir $2 · ⏱️+🎯 = pembeli akhir lalu ditambah sniper</i>');
    if (items.some((x) => x.strategy === 'cheap')) lines.push('<i>🔻 = berbalik murah (uji uang asli, modal kecil)</i>');
    lines.push(`💵 Total round: <b>${usd(roundPnl, true)}</b>`, '', LINE, '👤 <b>PER AKUN</b> · hari ini mulai 07:00 WIB', '');
    const all = { today: 0, shots: 0, wins: 0, total: 0, w: 0, n: 0, saldo: 0, saldoKnown: false, off: 0, offN: 0, offKnown: false };
    const day = new Date().toISOString().slice(0, 10);
    for (const a of this.accounts) {
      const s = this.statusOf(a);
      if (!s) {
        lines.push(`⚪ <b>${h(a.name)}</b> · belum ada data`, '');
        continue;
      }
      const t = s.today ?? {};
      // botPnl = sniper + pembuka (versi bot lama hanya menulis sniperPnl)
      const tPnl = t.botPnl ?? t.sniperPnl ?? 0;
      const tN = t.botTrades ?? t.sniperTrades ?? 0;
      const tW = t.botWins ?? t.sniperWins ?? Math.max(0, tN - (t.snipeLosses ?? 0));
      const w = s.total?.w ?? 0;
      const n = s.total?.n ?? 0;
      all.today += tPnl;
      all.shots += tN;
      all.wins += tW;
      all.total += s.total?.pnl ?? 0;
      all.w += w;
      all.n += n;
      if (Number.isFinite(s.balance)) {
        all.saldo += s.balance;
        all.saldoKnown = true;
      }
      const dot = tN === 0 ? '⚪' : tPnl < 0 ? '🔴' : '🟢';
      // Angka resmi Unhedged hari ini (semua posisi akun, termasuk pembelian di luar bot)
      const off = s.official?.day === day ? s.official : null;
      if (off) {
        all.off += off.pnl;
        all.offN += off.n;
        all.offKnown = true;
      }
      lines.push(
        `${dot} <b>${h(a.name)}</b> · saldo <b>${usd(s.balance)}</b>`,
        `├ Hari ini${off ? ' (bot)' : ''}: <b>${usd(tPnl, true)}</b> · ${tN} tembakan · win ${winPct(tW, tN)}`,
        ...(off ? [`├ Resmi Unhedged: <b>${usd(off.pnl, true)}</b> (${off.n} market)${Math.abs(off.pnl - tPnl) >= 0.01 ? ` · di luar bot ${usd(off.pnl - tPnl, true)}` : ''}`] : []),
        `└ Total: <b>${usd(s.total?.pnl ?? 0, true)}</b> · win ${winPct(w, n)} (${w}/${n})`,
        '',
      );
    }
    lines.push(
      LINE,
      '🏆 <b>SEMUA AKUN</b>',
      `├ Hari ini${all.offKnown ? ' (bot)' : ''}: <b>${usd(all.today, true)}</b>${this.idr(all.today, true)} · ${all.shots} tembakan · win ${winPct(all.wins, all.shots)}`,
      ...(all.offKnown ? [`├ Resmi Unhedged hari ini: <b>${usd(all.off, true)}</b>${this.idr(all.off, true)} (${all.offN} market)`] : []),
      `├ Total: <b>${usd(all.total, true)}</b>${this.idr(all.total, true)} · win ${winPct(all.w, all.n)} (${all.w}/${all.n})`,
      `└ Saldo: <b>${all.saldoKnown ? usd(all.saldo) : '-'}</b>${all.saldoKnown ? this.idr(all.saldo) : ''}`,
    );
    const rate = this.fx?.rate;
    if (rate > 0) lines.push('', `💱 Kurs 1 USD = ${formatIdr(rate)}${this.fx.source ? ` (${h(this.fx.source)})` : ''}`);
    return lines.join('\n');
  }

  /** " (≈ Rp ...)" bila kurs tersedia. */
  idr(usdAmount, sign = false) {
    const rate = this.fx?.rate;
    return rate > 0 && Number.isFinite(usdAmount) ? ` (≈ ${formatIdr(usdAmount * rate, sign)})` : '';
  }

  start(intervalMs = 5000) {
    const tick = () => {
      try {
        this.poll();
      } catch (e) {
        this.log?.warn?.(`Ringkasan gagal: ${e.message}`);
      }
    };
    this.timer = setInterval(tick, intervalMs);
    return this.timer;
  }

  stop() {
    clearInterval(this.timer);
  }
}

/**
 * Hasil per akun & per strategi (opener / sniper / ...) sejak `sinceMs`, uang asli ('live') atau simulasi ('sim').
 * Hanya membaca log decisions.jsonl tiap akun.
 */
export function collectResults(dir, sinceMs, { mode = 'live' } = {}) {
  return discoverAccounts(dir).map((a) => {
    const by = {};
    const sent = {}; // strategi -> Set(marketId) yang dikirimi order
    let lastOrderMs = null;
    forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
      if (r?.kind === 'order' && inMode(r, mode) && Date.parse(r.ts) >= sinceMs) {
        const k = r.probe ? 'probe' : (r.strategy ?? 'model');
        (sent[k] ??= new Set()).add(r.marketId);
        lastOrderMs = Math.max(lastOrderMs ?? 0, Date.parse(r.ts));
        return;
      }
      if (!isSettleRecord(r) || !inMode(r, mode) || !(Date.parse(r.ts) >= sinceMs)) return;
      for (const t of tradesFromRecords([r])) {
        const k = t.probe ? 'probe' : t.strategy;
        const s = (by[k] ??= { n: 0, wins: 0, pnl: 0, cost: 0 });
        s.n++;
        if (t.won) s.wins++;
        s.pnl += t.pnl;
        s.cost += t.cost;
      }
    });
    return { name: a.name, by, sent: Object.fromEntries(Object.entries(sent).map(([k, v]) => [k, v.size])), lastOrderMs };
  });
}

export function formatResults(rows, hours, mode = 'live') {
  const usd = (x) => `${x < 0 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
  const label = { opener: 'pembuka', late: 'akhir', sniper: 'sniper', cheap: 'berbalik murah' };
  const L = [`HASIL ${mode === 'sim' ? 'SIMULASI' : 'UANG ASLI'} ${hours} jam terakhir (per akun & strategi)`];
  const all = {};
  for (const a of rows) {
    const parts = Object.entries(a.by).map(([k, s]) => {
      const t = (all[k] ??= { n: 0, wins: 0, pnl: 0 });
      t.n += s.n;
      t.wins += s.wins;
      t.pnl += s.pnl;
      return `${label[k] ?? k} ${s.wins}/${s.n} menang ${usd(s.pnl)}`;
    });
    const tot = Object.values(a.by).reduce((x, s) => x + s.pnl, 0);
    L.push(`${a.name.padEnd(8)} ${parts.length ? parts.join(' · ') + ` · total ${usd(tot)}` : 'belum ada posisi'}`);
    const sent = Object.entries(a.sent ?? {});
    const wib = (ms) => new Date(ms + 7 * 3600_000).toISOString().slice(5, 16).replace('T', ' ').replace(/^(\d\d)-(\d\d)/, '$2/$1');
    L.push(
      `${''.padEnd(8)} ${sent.length ? 'order dikirim di ' + sent.map(([k, n]) => `${n} round (${label[k] ?? k})`).join(', ') : 'tidak ada order dikirim'}` +
        (a.lastOrderMs ? ` · terakhir ${wib(a.lastOrderMs)} WIB` : ''),
    );
  }
  const grand = Object.values(all).reduce((x, s) => x + s.pnl, 0);
  L.push('(posisi dihitung setelah round selesai; order dikirim = termasuk yang tidak terisi)');
  L.push(`${'SEMUA'.padEnd(8)} ${Object.entries(all).map(([k, s]) => `${label[k] ?? k} ${s.wins}/${s.n} ${usd(s.pnl)}`).join(' · ') || '-'} · total ${usd(grand)}`);
  return L.join('\n');
}
