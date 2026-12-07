import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { discoverAccounts, JournalTail, SummaryWatcher } from '../src/summary.js';
import { RECORD_VERSION } from '../src/analytics.js';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'unh-sum-'));

test('discoverAccounts: membaca .env & .env.<nama>, lewati .example dan .bak', () => {
  const d = tmp();
  fs.writeFileSync(path.join(d, '.env'), 'ACCOUNT_NAME=Akun1\nUNHEDGED_API_KEY=x\n');
  fs.writeFileSync(path.join(d, '.env.akun2'), 'ACCOUNT_NAME=Akun2\n');
  fs.writeFileSync(path.join(d, '.env.akun3'), 'SNIPE_USD=30\n');
  fs.writeFileSync(path.join(d, '.env.example'), 'X=1\n');
  fs.writeFileSync(path.join(d, '.env.akun2.bak'), 'ACCOUNT_NAME=Lama\n');
  const acc = discoverAccounts(d);
  assert.deepEqual(acc.map((a) => a.name), ['Akun1', 'Akun2', 'akun3']);
  assert.deepEqual(acc.map((a) => path.basename(a.logDir)), ['logs', 'logs-akun2', 'logs-akun3']);
});

test('JournalTail: hanya baris baru, baris yang belum lengkap ditunggu', () => {
  const f = path.join(tmp(), 'decisions.jsonl');
  fs.writeFileSync(f, JSON.stringify({ old: 1 }) + '\n');
  const t = new JournalTail(f);
  assert.deepEqual(t.read(), []); // riwayat lama dilewati
  fs.appendFileSync(f, '{"a":');
  assert.deepEqual(t.read(), []); // belum lengkap
  fs.appendFileSync(f, '1}\n');
  assert.deepEqual(t.read(), [{ a: 1 }]);
});

function settle({ endMs, won, side = 'up', live = true, probe = false, qty = 30, asset = 'BTC' }) {
  return {
    kind: 'settle', v: RECORD_VERSION, live, ts: new Date(endMs + 25_000).toISOString(), marketId: 'm' + Math.random(), asset, endMs, durationSec: 300,
    outcomeUp: (side === 'up') === won ? 1 : 0, checkpoints: [],
    paper: { side, price: 0.97, quantity: qty, fee: 0.04, strategy: probe ? 'sniper-probe' : 'sniper', probe, fill: { secondsLeft: 20 } },
  };
}

test('SummaryWatcher: satu pesan gabungan per round setelah menunggu hasil semua akun', () => {
  const d = tmp();
  const accounts = [
    { name: 'Akun1', logDir: path.join(d, 'logs') },
    { name: 'Akun2', logDir: path.join(d, 'logs-akun2') },
  ];
  for (const a of accounts) {
    fs.mkdirSync(a.logDir);
    fs.writeFileSync(path.join(a.logDir, 'decisions.jsonl'), JSON.stringify(settle({ endMs: 1, won: false })) + '\n'); // lama: diabaikan
  }
  fs.writeFileSync(path.join(accounts[0].logDir, 'status.json'), JSON.stringify({ balance: 276.23, today: { sniperPnl: 12.96, sniperTrades: 14 }, total: { pnl: 243.92, w: 533, n: 538 } }));
  fs.writeFileSync(path.join(accounts[1].logDir, 'status.json'), JSON.stringify({ balance: 169.25, today: { sniperPnl: 9.59, sniperTrades: 12 }, total: { pnl: 51.45, w: 109, n: 110 } }));

  let now = 1_000_000;
  const sent = [];
  const w = new SummaryWatcher({ accounts, notifier: { send: (m) => sent.push(m) }, waitMs: 45_000, now: () => now });
  const endMs = Date.UTC(2026, 10, 30, 13, 35);
  const add = (a, r) => fs.appendFileSync(path.join(a.logDir, 'decisions.jsonl'), JSON.stringify(r) + '\n');
  add(accounts[0], settle({ endMs, won: true }));
  add(accounts[1], settle({ endMs, won: true, qty: 10 }));
  add(accounts[1], settle({ endMs, won: true, live: false })); // simulasi: diabaikan
  add(accounts[1], settle({ endMs, won: true, probe: true })); // probe: diabaikan

  assert.deepEqual(w.poll(), []); // masih menunggu akun lain
  now += 45_000;
  const [msg] = w.poll();
  assert.equal(sent.length, 1);
  assert.match(msg, /RINGKASAN SEMUA AKUN<\/b>\n🕒 Round berakhir 20:35 WIB/);
  assert.match(msg, /✅ <b>Akun1<\/b> · BTC UP · 30 @ 0\.97 → <b>\+\$0\.86<\/b>/);
  assert.match(msg, /✅ <b>Akun2<\/b> · BTC UP · 10 @ 0\.97/);
  assert.match(msg, /🟢 <b>Akun1<\/b> · saldo <b>\$276\.23<\/b>\n├ Hari ini: <b>\+\$12\.96<\/b> · 14 tembakan · win 100%\n└ Total: <b>\+\$243\.92<\/b> · win 99\.1% \(533\/538\)/);
  assert.match(msg, /SEMUA AKUN<\/b>\n├ Hari ini: <b>\+\$22\.55<\/b> · 26 tembakan · win 100%\n├ Total: <b>\+\$295\.37<\/b> · win 99\.1% \(642\/648\)\n└ Saldo: <b>\$445\.48<\/b>/);
  assert.deepEqual(w.poll(), []); // tidak dikirim dua kali
});

test('Bot.writeStatus: status.json berisi saldo, hari ini, dan total', () => {
  const d = tmp();
  process.env.DRY_RUN = 'false';
  const cfg = { ...loadConfig(), dryRun: false, logDir: d, accountName: 'Akun9' };
  const bot = new Bot({ cfg, api: {}, prices: {}, log: { info() {}, warn() {}, error() {}, debug() {}, journal() {} } });
  bot.account.available = 74.81;
  bot.applySettleRecord(settle({ endMs: Date.now() - 30_000, won: true }));
  bot.writeStatus();
  const st = JSON.parse(fs.readFileSync(path.join(d, 'status.json'), 'utf8'));
  assert.equal(st.account, 'Akun9');
  assert.equal(st.balance, 74.81);
  assert.equal(st.total.n, 1);
  assert.equal(st.today.sniperTrades, 1);
  assert.ok(st.today.sniperPnl > 0.8);
});

test('collectResults/formatResults: hasil uang asli per akun & strategi', async () => {
  const { collectResults, formatResults } = await import('../src/summary.js');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-hasil-'));
  fs.writeFileSync(path.join(dir, '.env'), 'ACCOUNT_NAME=Akun1\n');
  fs.writeFileSync(path.join(dir, '.env.akun2'), 'ACCOUNT_NAME=Akun2\n');
  fs.mkdirSync(path.join(dir, 'logs'));
  const now = Date.now();
  const rec = (strategy, side, outcomeUp, ageMs, live = true) =>
    JSON.stringify({ kind: 'settle', v: 2, live, ts: new Date(now - ageMs).toISOString(), marketId: 'm' + Math.random(), asset: 'CC', outcomeUp, paper: { side, price: 0.8, quantity: 2, fee: 0.02, strategy } });
  fs.writeFileSync(
    path.join(dir, 'logs', 'decisions.jsonl'),
    [
      rec('opener', 'up', 1, 1000),
      rec('opener', 'up', 0, 2000),
      rec('sniper', 'down', 0, 3000),
      rec('opener', 'up', 1, 3000, false),
      rec('opener', 'up', 1, 30 * 3600_000),
      JSON.stringify({ ts: new Date(now - 5000).toISOString(), kind: 'order', live: true, marketId: 'A', strategy: 'opener' }),
      JSON.stringify({ ts: new Date(now - 4000).toISOString(), kind: 'order', live: true, marketId: 'A', strategy: 'opener' }),
      JSON.stringify({ ts: new Date(now - 3000).toISOString(), kind: 'order', live: true, marketId: 'B', strategy: 'opener' }),
      JSON.stringify({ ts: '2026-12-07T01:00:00.000Z', kind: 'order', live: true, marketId: 'C', strategy: 'sniper' }),
    ].join('\n') + '\n',
  );
  const rows = collectResults(dir, now - 24 * 3600_000);
  assert.equal(rows.length, 2);
  assert.deepEqual([rows[0].by.opener.n, rows[0].by.opener.wins, rows[0].by.sniper.n], [2, 1, 1]);
  const text = formatResults(rows, 24);
  assert.match(text, /Akun1\s+pembuka 1\/2 menang -\$1\.24 · sniper 1\/1 menang \+\$0\.38 · total -\$0\.86/);
  assert.match(text, /Akun2\s+belum ada posisi/);
  assert.deepEqual(rows[0].sent, { opener: 2, ...(Date.parse('2026-12-07T01:00:00Z') >= now - 24 * 3600_000 ? { sniper: 1 } : {}) });
  assert.match(text, /order dikirim di 2 round \(pembuka\)/);
  assert.match(text, /tidak ada order dikirim/);
});

test('Ringkasan gabungan: hari ini memakai botPnl (sniper + pembuka) dan menandai posisi pembuka', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-sum-op-'));
  const logDir = path.join(dir, 'logs');
  fs.mkdirSync(logDir);
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), '');
  const sent = [];
  const w = new SummaryWatcher({ accounts: [{ name: 'Akun1', logDir }], notifier: { send: (m) => sent.push(m) }, waitMs: 0 });
  fs.writeFileSync(path.join(logDir, 'status.json'), JSON.stringify({ balance: 100, today: { sniperPnl: 1.9, sniperTrades: 1, botPnl: 2.28, botTrades: 2, botWins: 2 }, total: { pnl: 2.28, w: 2, n: 2 } }));
  const rec = { kind: 'settle', v: RECORD_VERSION, live: true, ts: new Date().toISOString(), marketId: 'X', asset: 'CC', endMs: Date.now(), durationSec: 300, outcomeUp: 1, paper: { side: 'up', price: 0.8, quantity: 2, fee: 0.02, strategy: 'opener' } };
  fs.appendFileSync(path.join(logDir, 'decisions.jsonl'), JSON.stringify(rec) + '\n');
  w.poll();
  assert.equal(sent.length, 1);
  assert.match(sent[0], /CC UP 🟦 · 2 @ 0\.80/);
  assert.match(sent[0], /Hari ini: <b>\+\$2\.28<\/b> · 2 tembakan/);
});

test('Ringkasan gabungan: baris "Resmi Unhedged" (semua posisi akun, termasuk di luar bot) bila tersedia', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-sum-off-'));
  const logDir = path.join(dir, 'logs');
  fs.mkdirSync(logDir);
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), '');
  const sent = [];
  const w = new SummaryWatcher({ accounts: [{ name: 'Akun1', logDir }], notifier: { send: (m) => sent.push(m) }, waitMs: 0 });
  const day = new Date().toISOString().slice(0, 10);
  fs.writeFileSync(
    path.join(logDir, 'status.json'),
    JSON.stringify({ balance: 100, today: { botPnl: 6.29, botTrades: 30, botWins: 27 }, total: { pnl: 6.29, w: 27, n: 30 }, official: { day, pnl: 15.61, n: 78, wins: 70 } }),
  );
  const rec = { kind: 'settle', v: RECORD_VERSION, live: true, ts: new Date().toISOString(), marketId: 'X', asset: 'CC', endMs: Date.now(), durationSec: 300, outcomeUp: 1, paper: { side: 'up', price: 0.8, quantity: 2, fee: 0.02, strategy: 'opener' } };
  fs.appendFileSync(path.join(logDir, 'decisions.jsonl'), JSON.stringify(rec) + '\n');
  w.poll();
  assert.equal(sent.length, 1);
  assert.match(sent[0], /├ Hari ini \(bot\): <b>\+\$6\.29<\/b> · 30 tembakan[^\n]*\n├ Resmi Unhedged: <b>\+\$15\.61<\/b> \(78 market\) · di luar bot \+\$9\.32/);
  assert.match(sent[0], /├ Resmi Unhedged hari ini: <b>\+\$15\.61<\/b> \(78 market\)/);
});
