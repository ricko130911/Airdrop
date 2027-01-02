import test from 'node:test';
import assert from 'node:assert/strict';
import { LiveBook } from '../src/livebook.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Gateway palsu: menjawab subscribe/snapshot seperti market gateway Unhedged. */
function fakeGateway() {
  const gw = {
    sockets: [],
    sent: [],
    eventId: 10,
    answerSnapshots: true,
    unknownMarkets: new Set(),
    books: new Map(), // marketId -> orderbooks
    onSubscribe: null,
    get last() {
      return this.sockets.at(-1);
    },
  };
  gw.WS = class FakeWS {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      gw.sockets.push(this);
      setTimeout(() => {
        this.readyState = 1;
        this.onopen?.();
      }, 1);
    }
    send(s) {
      const msg = JSON.parse(s);
      gw.sent.push(msg);
      const id = msg.params?.market_id;
      if (gw.unknownMarkets.has(id) && msg.method !== 'unsubscribe') {
        this.push({ id: msg.id, error: { code: -32004, message: 'market not found' } });
        return;
      }
      if (msg.method === 'subscribe') {
        this.push({ id: msg.id, result: { subscribed: true } });
        gw.onSubscribe?.(this, id);
      }
      if (msg.method === 'snapshot' && gw.answerSnapshots) {
        this.push({ id: msg.id, result: { cur_event_id: gw.eventId, orderbooks: gw.books.get(id) ?? [] } });
      }
    }
    push(obj) {
      this.onmessage?.({ data: JSON.stringify(obj) });
    }
    close() {
      this.readyState = 3;
      setTimeout(() => this.onclose?.({ code: 1000 }), 0);
    }
  };
  return gw;
}

const EMPTY = [
  { outcome: 'out_0', asks: [], bids: [] },
  { outcome: 'out_1', asks: [], bids: [] },
];

test('LiveBook: subscribe dulu lalu snapshot; perubahan yang datang sebelum snapshot tidak hilang', async () => {
  const gw = fakeGateway();
  gw.books.set('M1', [
    { outcome: 'out_0', asks: [{ price: 0.97, quantity: '5.00' }], bids: [] },
    { outcome: 'out_1', asks: [], bids: [{ price: 0.02, quantity: '40.00' }] },
  ]);
  // Penjual UP 0.95 x 8 muncul tepat setelah subscribe, SEBELUM snapshot dijawab (event lebih baru)
  // dan satu perubahan lama (event <= snapshot) yang harus diabaikan
  gw.onSubscribe = (ws, id) => {
    ws.push({ msg: 'snapshot_update', event_id: 11, market_id: id, updates: [{ price: 0.95, quantity: '8.00', side: 'ask', outcome: 'out_0' }] });
    ws.push({ msg: 'snapshot_update', event_id: 9, market_id: id, updates: [{ price: 0.5, quantity: '99.00', side: 'ask', outcome: 'out_0' }] });
  };
  const lb = new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 2, housekeepMs: 20 });
  lb.track('M1', { upId: 'out_0', downId: 'out_1' });
  lb.start();
  await sleep(60);
  assert.deepEqual(gw.sent.map((m) => m.method), ['subscribe', 'snapshot']);
  assert.ok(lb.isReady('M1'));
  const top = lb.top('M1');
  assert.equal(top.source, 'gateway');
  assert.equal(top.up.bestAsk, 0.95); // dari perubahan yang ditampung
  assert.equal(top.up.askQty, 8);
  assert.equal(top.down.bestAsk, null);
  assert.equal(top.up.bestBid, null);
  // Jual DOWN terbaik: bid DOWN 0.02 langsung, atau 1 - ask UP 0.95 = 0.05 lewat sisi lawan
  assert.equal(top.down.bestBid, 0.05);
  // Bisa dibeli langsung di <= 0.97: 8 @0.95 + 5 @0.97; lewat bid DOWN 0.02 = beli UP 0.98 (di atas batas)
  assert.equal(lb.depth('M1', 'up', 0.97), 13);
  assert.equal(lb.depth('M1', 'up', 0.98), 53);
  lb.stop();
});

test('LiveBook: setiap perubahan memicu onChange seketika; trade dicatat', async () => {
  const gw = fakeGateway();
  gw.books.set('M1', EMPTY);
  const changes = [];
  const lb = new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 2, housekeepMs: 20, onChange: (id, kind) => changes.push(`${id}:${kind}`) });
  lb.start();
  lb.track('M1');
  await sleep(40);
  assert.ok(lb.isReady('M1'));
  gw.last.push({ msg: 'snapshot_update', event_id: 12, market_id: 'M1', updates: [{ price: 0.96, quantity: '30.00', side: 'ask', outcome: 'out_1' }] });
  assert.equal(lb.top('M1').down.bestAsk, 0.96);
  gw.last.push({ msg: 'trade', market_id: 'M1', quantity: '30.00', taker_side: 'bid', legs: [{ outcome: 'out_1', price: 0.96 }] });
  gw.last.push({ msg: 'snapshot_update', event_id: 13, market_id: 'M1', updates: [{ price: 0.96, quantity: '0.00', side: 'ask', outcome: 'out_1' }] });
  assert.equal(lb.top('M1').down.bestAsk, null); // penjual habis
  assert.equal(lb.top('M1').down.last, 0.96);
  assert.deepEqual(changes, ['M1:snapshot', 'M1:update', 'M1:trade', 'M1:update']);
  assert.equal(lb.status().trades, 1);
  lb.stop();
});

test('LiveBook: koneksi putus -> tidak dipakai (bot kembali ke REST), lalu sambung ulang & berlangganan lagi', async () => {
  const gw = fakeGateway();
  gw.books.set('M1', EMPTY);
  // Jeda sambung ulang 200 ms: cukup lama agar keadaan "terputus" pasti teramati walau mesin sibuk
  const lb = new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 2, housekeepMs: 20, reconnectMs: 200 });
  lb.start();
  lb.track('M1');
  for (let i = 0; i < 150 && !lb.isReady('M1'); i++) await sleep(10); // mesin sibuk: tunggu sampai siap
  assert.ok(lb.isReady('M1'));
  gw.last.close();
  for (let i = 0; i < 50 && lb.status().connected; i++) await sleep(2); // mesin sibuk: tunggu sampai putusnya terbaca
  assert.equal(lb.top('M1'), null);
  assert.equal(lb.status().connected, false);
  // Tunggu sambung ulang (beri waktu lebih saat mesin sibuk menjalankan tes lain)
  for (let i = 0; i < 150 && !lb.isReady('M1'); i++) await sleep(10);
  assert.equal(gw.sockets.length, 2);
  assert.ok(lb.isReady('M1'));
  assert.equal(lb.status().reconnects, 1);
  assert.deepEqual(gw.sent.map((m) => m.method), ['subscribe', 'snapshot', 'subscribe', 'snapshot']);
  lb.stop();
});

test('LiveBook: snapshot tidak dijawab -> sambung ulang otomatis', async () => {
  const gw = fakeGateway();
  gw.answerSnapshots = false;
  const lb = new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 2, housekeepMs: 10, snapshotTimeoutMs: 40, reconnectMs: 10 });
  lb.start();
  lb.track('M1');
  await sleep(120);
  assert.ok(gw.sockets.length >= 2);
  assert.equal(lb.isReady('M1'), false);
  gw.answerSnapshots = true;
  gw.books.set('M1', EMPTY);
  await sleep(150);
  assert.ok(lb.isReady('M1'));
  lb.stop();
});

test('LiveBook: market belum ada di katalog gateway dicoba lagi; untrack mengirim unsubscribe', async () => {
  const gw = fakeGateway();
  gw.unknownMarkets.add('M2');
  gw.books.set('M2', EMPTY);
  const lb = new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 2, housekeepMs: 10, retryMs: 30 });
  lb.start();
  lb.track('M2');
  await sleep(30);
  assert.equal(lb.isReady('M2'), false);
  gw.unknownMarkets.delete('M2'); // market masuk katalog
  await sleep(120);
  assert.ok(lb.isReady('M2'));
  lb.untrack('M2');
  await sleep(20);
  assert.equal(gw.sent.at(-1).method, 'unsubscribe');
  gw.last.push({ msg: 'snapshot_update', event_id: 50, market_id: 'M2', updates: [{ price: 0.9, quantity: '1.00', side: 'ask', outcome: 'out_0' }] });
  assert.equal(lb.top('M2'), null);
  lb.stop();
});

test('LiveBook: gateway mati lama -> dicatat tiap 5 menit (dulu diam), lalu "tersambung kembali"', async () => {
  let mode = 'open';
  let t = Date.parse('2026-12-07T07:04:41Z');
  const logs = [];
  class WS {
    constructor() {
      this.readyState = 0;
      WS.last = this;
      setTimeout(() => {
        if (mode === 'open') {
          this.readyState = 1;
          this.onopen?.();
        } else {
          this.onerror?.({ message: 'Unexpected server response: 502' });
          this.onclose?.({ code: 1006 });
        }
      }, 1);
    }
    send() {}
    close(code = 1012, reason = 'market gateway stopped; reconnect required') {
      this.readyState = 3;
      this.onclose?.({ code, reason });
    }
  }
  const log = { info: (m) => logs.push('I ' + m), warn: (m) => logs.push('W ' + m), debug() {} };
  const lb = new LiveBook({ WebSocketImpl: WS, url: 'wss://t', now: () => t, reconnectMs: 5, housekeepMs: 60_000, log });
  lb.start();
  for (let i = 0; i < 100 && !lb.connected; i++) await sleep(5);
  assert.ok(lb.connected);
  mode = 'fail';
  WS.last.close();
  assert.match(logs.at(-1), /terputus: koneksi ditutup \(kode 1012 market gateway stopped/);
  assert.equal(lb.status().downSince, t);
  const quiet = logs.length;
  await sleep(30);
  assert.equal(logs.length, quiet); // < 5 menit: belum ada catatan tambahan
  t += 6 * 60_000;
  for (let i = 0; i < 100 && !logs.some((l) => /masih terputus/.test(l)); i++) await sleep(5);
  assert.match(logs.find((l) => /masih terputus/.test(l)), /sejak 07:04:41 UTC \(\d+ percobaan sambung ulang, error terakhir: koneksi ditutup \(kode 1006\): Unexpected server response: 502\)/);
  mode = 'open';
  t += 60_000;
  for (let i = 0; i < 200 && !lb.connected; i++) await sleep(5);
  assert.ok(lb.connected);
  assert.match(logs.at(-1), /tersambung kembali setelah terputus 7\.0 menit/);
  assert.equal(lb.status().downSince, null);
  lb.stop();
});

test('LiveBook: sambung ulang yang menggantung dibatalkan setelah 15 dtk lalu dicoba lagi (dulu macet selamanya)', async () => {
  let mode = 'hang';
  let t = 1_000_000;
  const sockets = [];
  class WS {
    constructor() {
      this.readyState = 0;
      this.closed = false;
      sockets.push(this);
      if (mode === 'open')
        setTimeout(() => {
          this.readyState = 1;
          this.onopen?.();
        }, 1);
      // mode 'hang': tidak pernah terbuka, tidak pernah gagal
    }
    send() {}
    close() {
      this.closed = true; // socket menggantung: onclose tidak pernah datang
    }
  }
  const lb = new LiveBook({ WebSocketImpl: WS, url: 'wss://t', now: () => t, reconnectMs: 5, housekeepMs: 5, connectTimeoutMs: 15_000 });
  lb.start();
  await sleep(40);
  assert.equal(sockets.length, 1); // belum 15 dtk: tetap menunggu
  assert.equal(lb.connected, false);
  mode = 'open';
  t += 16_000;
  for (let i = 0; i < 200 && !lb.connected; i++) await sleep(5);
  assert.ok(lb.connected);
  assert.equal(sockets[0].closed, true);
  assert.equal(sockets.length, 2);
  lb.stop();
});
