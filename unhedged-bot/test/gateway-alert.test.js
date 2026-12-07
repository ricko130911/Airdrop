// Telegram: satu pesan saat order book langsung terputus lama, satu pesan saat pulih.
import test from 'node:test';
import assert from 'node:assert/strict';
import { Bot } from '../src/bot.js';

test('checkLiveBookHealth: 1 peringatan setelah 5 menit terputus, 1 pesan saat tersambung lagi', () => {
  const msgs = [];
  const now = Date.parse('2026-12-07T17:41:10Z');
  const ctx = {
    liveBook: { connected: false, downSince: now - 2 * 60_000, lastError: 'koneksi ditutup (kode 1012 market gateway stopped; reconnect required)' },
    cfg: { gatewayAlertMin: 5 },
    log: { warn() {} },
    notify: (m) => msgs.push(m),
  };
  const check = (t) => Bot.prototype.checkLiveBookHealth.call(ctx, t);
  check(now); // baru 2 menit: diam
  assert.equal(msgs.length, 0);
  check(now + 4 * 60_000); // 6 menit
  check(now + 9 * 60_000); // masih terputus: tidak diulang
  assert.equal(msgs.length, 1);
  assert.match(msgs[0], /Order book langsung terputus<\/b> sejak 00:39 WIB \(6 menit\)/);
  assert.match(msgs[0], /kode 1012 market gateway stopped/);
  assert.match(msgs[0], /tetap trading memakai REST/);
  ctx.liveBook.connected = true;
  ctx.liveBook.downSince = null;
  check(now + 10 * 60_000);
  check(now + 11 * 60_000);
  assert.equal(msgs.length, 2);
  assert.match(msgs[1], /tersambung lagi<\/b> \(terputus ±12 menit\)/);
  // GATEWAY_ALERT_MIN=0 mematikan pesan
  ctx.cfg.gatewayAlertMin = 0;
  ctx.liveBook = { connected: false, downSince: now - 3600_000, lastError: 'x' };
  check(now);
  assert.equal(msgs.length, 2);
});
