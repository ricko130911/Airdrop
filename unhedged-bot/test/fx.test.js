import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { formatIdr, UsdIdrRate } from '../src/fx.js';
import { SummaryWatcher } from '../src/summary.js';

test('formatIdr: format rupiah Indonesia', () => {
  assert.equal(formatIdr(579035.4), 'Rp 579.035');
  assert.equal(formatIdr(579035.4, true), '+Rp 579.035');
  assert.equal(formatIdr(-12345.6, true), '−Rp 12.346');
  assert.equal(formatIdr(13500000), 'Rp 13.500.000');
  assert.equal(formatIdr(0, true), 'Rp 0');
  assert.equal(formatIdr(NaN), '-');
});

const res = (body, ok = true) => ({ ok, status: ok ? 200 : 500, json: async () => body });

test('UsdIdrRate: sumber pertama dipakai; bila gagal pindah ke sumber kedua; data tak wajar ditolak', async () => {
  const a = new UsdIdrRate({ fetchImpl: async () => res({ rates: { IDR: 16497.2 } }) });
  assert.equal(await a.refresh(), 16497.2);
  assert.equal(a.source, 'open.er-api.com');

  const calls = [];
  const b = new UsdIdrRate({
    fetchImpl: async (url) => {
      calls.push(url);
      return url.includes('open.er-api') ? res({}, false) : res({ rates: { IDR: 16510 } });
    },
  });
  assert.equal(await b.refresh(), 16510);
  assert.equal(b.source, 'frankfurter.app');
  assert.equal(calls.length, 2);

  const c = new UsdIdrRate({ fetchImpl: async () => res({ rates: { IDR: 1.2 } }) });
  assert.equal(await c.refresh(), null); // ditolak, belum ada kurs
});

test('UsdIdrRate: USD_IDR tetap tidak memakai internet', async () => {
  let called = false;
  const f = new UsdIdrRate({ fixed: 16000, fetchImpl: async () => { called = true; return res({}); } });
  assert.equal(await f.refresh(), 16000);
  assert.equal(called, false);
  assert.equal(f.source, 'USD_IDR (.env)');
});

test('Ringkasan: blok SEMUA AKUN menampilkan rupiah & kurs', () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-fx-'));
  fs.writeFileSync(path.join(d, 'status.json'), JSON.stringify({ balance: 818.18, today: { sniperPnl: 35.09, sniperTrades: 41, sniperWins: 41 }, total: { pnl: 519.01, w: 905, n: 911 } }));
  const w = new SummaryWatcher({ accounts: [{ name: 'Akun1', logDir: d }], notifier: { send() {} }, fx: { rate: 16500, source: 'open.er-api.com' } });
  const msg = w.message({ endMs: Date.UTC(2026, 10, 30, 15, 25), items: [] });
  assert.match(msg, /├ Hari ini: <b>\+\$35\.09<\/b> \(≈ \+Rp 578\.985\) · 41 tembakan · win 100%/);
  assert.match(msg, /├ Total: <b>\+\$519\.01<\/b> \(≈ \+Rp 8\.563\.665\) · win 99\.3% \(905\/911\)/);
  assert.match(msg, /└ Saldo: <b>\$818\.18<\/b> \(≈ Rp 13\.499\.970\)/);
  assert.match(msg, /💱 Kurs 1 USD = Rp 16\.500 \(open\.er-api\.com\)/);
  // tanpa kurs: tidak ada rupiah
  const w2 = new SummaryWatcher({ accounts: [{ name: 'Akun1', logDir: d }], notifier: { send() {} } });
  assert.doesNotMatch(w2.message({ endMs: 0, items: [] }), /Rp/);
});
