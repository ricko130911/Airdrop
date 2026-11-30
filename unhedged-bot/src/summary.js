// Ringkasan PnL GABUNGAN semua akun ke Telegram.
//
// Setiap bot (satu per akun) menulis hasil market ke <logDir>/decisions.jsonl dan ringkasan akunnya
// ke <logDir>/status.json. Proses ini membaca keduanya untuk semua akun. Saat ada round yang
// ditembak lalu selesai, proses ini menunggu sebentar (agar hasil semua akun masuk) lalu mengirim
// SATU pesan: hasil round tiap akun + PnL hari ini / total / saldo per akun + jumlah semuanya.
import fs from 'node:fs';
import path from 'node:path';
import { StringDecoder } from 'node:string_decoder';
import { isSettleRecord, tradesFromRecords } from './analytics.js';
import { durationLabel } from './markets.js';
import { escapeHtml as h } from './notify.js';

const usd = (x, sign = false) =>
  Number.isFinite(x) ? `${x < 0 ? '−' : sign && x > 0 ? '+' : ''}$${Math.abs(x).toFixed(2)}` : '-';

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
    };
  });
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
  constructor({ accounts, notifier, waitMs = 45_000, log = null, now = () => Date.now() }) {
    this.accounts = accounts.map((a) => ({ ...a, tail: new JournalTail(path.join(a.logDir, 'decisions.jsonl')) }));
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
        const b = this.batches.get(key) ?? { firstAt: this.now(), endMs, items: [] };
        b.items.push({ account: a.name, asset: r.asset, durationSec: r.durationSec ?? 300, side: t.side, won: t.won, pnl: t.pnl, quantity: t.quantity, price: t.price });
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
    const lines = [`📊 <b>Ringkasan semua akun</b> · round ${new Date(b.endMs).toISOString().slice(11, 16)} UTC`, '<b>Hasil round ini</b>'];
    for (const x of items) {
      lines.push(`${x.won ? '✅' : '❌'} ${h(x.account)} · ${h(label(x))} ${x.side.toUpperCase()} · ${Math.round(x.quantity)} @ ${x.price.toFixed(2)} → <b>${usd(x.pnl, true)}</b>`);
    }
    // "Hari ini" bot berganti setiap 00:00 UTC = 07:00 WIB
    lines.push(`Total round: <b>${usd(roundPnl, true)}</b>`, '', '<b>Per akun</b> (hari ini mulai 07:00 WIB · total · saldo)');
    let today = 0;
    let todayShots = 0;
    let total = 0;
    let saldo = 0;
    let saldoKnown = false;
    for (const a of this.accounts) {
      const s = this.statusOf(a);
      if (!s) {
        lines.push(`${h(a.name)}: belum ada data`);
        continue;
      }
      const t = s.today ?? {};
      today += t.sniperPnl ?? 0;
      todayShots += t.sniperTrades ?? 0;
      total += s.total?.pnl ?? 0;
      if (Number.isFinite(s.balance)) {
        saldo += s.balance;
        saldoKnown = true;
      }
      lines.push(
        `${h(a.name)}: ${usd(t.sniperPnl ?? 0, true)} (${t.sniperTrades ?? 0}) · ${usd(s.total?.pnl ?? 0, true)} (${s.total?.w ?? 0}/${s.total?.n ?? 0}) · ${usd(s.balance)}`,
      );
    }
    lines.push(`<b>Semua akun</b>: hari ini <b>${usd(today, true)}</b> (${todayShots} tembakan) · total <b>${usd(total, true)}</b>${saldoKnown ? ` · saldo <b>${usd(saldo)}</b>` : ''}`);
    return lines.join('\n');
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
