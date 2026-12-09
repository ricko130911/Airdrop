// TWAP real-time lewat WebSocket bursa (Binance kline 1 detik, trade Bybit), dengan cadangan REST.
import test from 'node:test';
import assert from 'node:assert/strict';
import { TwapStream } from '../src/twapstream.js';
import { PriceFeed } from '../src/prices.js';
import { twapView } from '../src/bot.js';

class FakeWS {
  static all = [];
  constructor(url) {
    this.url = url;
    this.sent = [];
    FakeWS.all.push(this);
  }
  send(s) {
    this.sent.push(JSON.parse(s));
  }
  close() {
    this.onclose?.();
  }
  open() {
    this.onopen?.();
  }
  msg(o) {
    this.onmessage?.({ data: JSON.stringify(o) });
  }
}
const kline = (sym, t, c) => ({ stream: `${sym.toLowerCase()}@kline_1s`, data: { e: 'kline', s: sym, k: { t, T: t + 999, s: sym, i: '1s', c: String(c), x: true } } });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

test('Binance kline 1 detik: penutupan per detik real-time, hanya bila stream menutup seluruh jendela', async () => {
  FakeWS.all = [];
  let clock = 1_800_000_000_000;
  const s = new TwapStream({ WebSocketImpl: FakeWS, now: () => clock, retryMs: 5 });
  assert.equal(s.watch('BTC', { venue: 'binance', symbol: 'BTCUSDT' }), true);
  assert.equal(s.watch('XRP', { venue: 'kraken', symbol: 'XRPUSD' }), false); // bursa lain tidak didukung
  const ws = FakeWS.all[0];
  assert.match(ws.url, /data-stream\.binance\.vision/);
  ws.open();
  assert.deepEqual(ws.sent[0], { method: 'SUBSCRIBE', params: ['btcusdt@kline_1s'], id: 1 });
  const T = 1_800_000_000_000;
  for (let i = 0; i < 60; i++) {
    if (i === 10) continue; // detik tanpa data: pakai harga terakhir (aturan Unhedged)
    clock = T + i * 1000 + 1000;
    ws.msg(kline('BTCUSDT', T + i * 1000, 100 + i));
  }
  const r = s.binanceCloses('BTCUSDT', T, T + 60_000);
  let want = 0;
  for (let i = 0; i < 60; i++) want += i === 10 ? 109 : 100 + i;
  assert.deepEqual(r, { sum: want, count: 60, source: 'binance-ws' });
  // Jendela dimulai sebelum data stream ada: tidak lengkap -> null (pemanggil memakai REST)
  assert.equal(s.binanceCloses('BTCUSDT', T - 5000, T + 60_000), null);
  // Stream tertinggal: detik terakhir jendela belum datang (lebih dari 1 detik) -> null (REST)
  assert.equal(s.binanceCloses('BTCUSDT', T, T + 62_000), null);
  assert.equal(s.binanceCloses('BTCUSDT', T, T + 61_000).count, 61); // 1 detik yang sedang dikirim: masih boleh
  // Data basi (tidak ada pesan > 5 detik): null
  clock += 6000;
  assert.equal(s.binanceCloses('BTCUSDT', T, T + 60_000), null);
  // Terputus: data lama tidak dipakai untuk jendela berikutnya; tersambung ulang otomatis
  ws.close();
  assert.equal(s.binanceCloses('BTCUSDT', T, T + 60_000), null);
  await wait(20);
  assert.equal(FakeWS.all.length, 2);
  assert.equal(FakeWS.all[1].url, ws.url); // putus setelah tersambung: host sama
  FakeWS.all[1].close(); // gagal sebelum tersambung -> host cadangan
  await wait(20);
  assert.match(FakeWS.all[2].url, /stream\.binance\.com/);
  assert.equal(s.status().binance.reconnects, 2);
  s.stop();
});

test('Bybit trade real-time (CC): dipakai setelah langganan dikonfirmasi, digabung dengan trade REST', () => {
  FakeWS.all = [];
  const feed = new PriceFeed({ api: null, logger: null });
  feed.setAssetSource('CC', { venue: 'bybit', symbol: 'CCUSDT', asset: 'CC', quote: 'USDT' });
  const stream = feed.startStream(['CC'], { WebSocketImpl: FakeWS });
  assert.ok(stream);
  const ws = FakeWS.all[0];
  assert.match(ws.url, /stream\.bybit\.com/);
  ws.open();
  assert.deepEqual(ws.sent[0], { op: 'subscribe', args: ['publicTrade.CCUSDT'] });
  const end = Math.floor(Date.now() / 1000) * 1000;
  assert.equal(feed.liveCloses('CC', end - 10_000, end), null); // belum dikonfirmasi
  stream.symbols.get('CCUSDT').since = end - 20_000; // anggap langganan aktif sejak 20 detik lalu
  ws.msg({ op: 'subscribe', success: true });
  // Trade REST lama sebagai harga awal + trade real-time di dalam jendela
  feed.tradePoints.set('CC', [{ t: end - 15_000, p: 0.06751 }]);
  ws.msg({ topic: 'publicTrade.CCUSDT', type: 'snapshot', data: [{ T: end - 5500, p: '0.06755', s: 'CCUSDT' }, { T: end - 2500, p: '0.06760', s: 'CCUSDT' }] });
  const r = feed.liveCloses('CC', end - 10_000, end);
  assert.equal(r.source, 'bybit-ws');
  assert.equal(r.count, 10);
  // 4 detik @ 0.06751, 3 detik @ 0.06755, 3 detik @ 0.06760
  assert.ok(Math.abs(r.sum - (4 * 0.06751 + 3 * 0.06755 + 3 * 0.0676)) < 1e-12);
  feed.stopStream();
  assert.equal(feed.liveCloses('CC', end - 10_000, end), null);
});

test('secondCloses live: pakai stream bila lengkap, selain itu REST seperti biasa', async () => {
  FakeWS.all = [];
  const feed = new PriceFeed({ api: null, logger: null });
  let restCalls = 0;
  feed.binanceGet = async () => {
    restCalls++;
    return [];
  };
  feed.startStream(['BTC'], { WebSocketImpl: FakeWS });
  const ws = FakeWS.all[0];
  ws.open();
  const end = Math.floor(Date.now() / 1000) * 1000;
  for (let t = end - 12_000; t < end; t += 1000) ws.msg(kline('BTCUSDT', t, 91000));
  const live = await feed.secondCloses('BTC', end - 10_000, end, { live: true });
  assert.deepEqual([live.count, live.source, restCalls], [10, 'binance-ws', 0]);
  // Tanpa live (keputusan beli default): tetap REST
  await feed.secondCloses('BTC', end - 10_000, end);
  assert.equal(restCalls, 1);
  // Jendela lebih awal dari data stream: REST
  await feed.secondCloses('BTC', end - 60_000, end, { live: true });
  assert.equal(restCalls, 2);
  feed.stopStream();
});

test('twapView real-time: berjalan tiap detik sampai 60/60, lalu selesai sebelum hasil Unhedged', () => {
  const end = 1_800_000_000_000;
  const lastEval = { knownAvg: 99, knownCount: 56, at: end - 4000 };
  const inWin = twapView({ endMs: end, avgSec: 60, lastEval, live: { avg: 100.2, seconds: 58, count: 58, at: end - 2000 }, now: end - 1500 });
  assert.deepEqual(inWin, { avg: 100.2, seconds: 58, window: 60, final: true, done: false, live: true, at: end - 2000 });
  // Sudah tutup: 60/60 lengkap (bukan berhenti di 56/60 seperti evaluasi bot)
  const done = twapView({ endMs: end, avgSec: 60, lastEval, live: { avg: 100.25, seconds: 60, count: 60, at: end }, now: end + 1200 });
  assert.deepEqual([done.seconds, done.done, done.avg], [60, true, 100.25]);
  // Tanpa stream: perilaku lama (angka evaluasi bot)
  assert.equal(twapView({ endMs: end, avgSec: 60, lastEval, now: end + 1200 }).seconds, 56);
  // Perkiraan real-time sebelum jendela akhir
  assert.equal(twapView({ endMs: end + 120_000, rolling: { avg: 100, count: 60, at: end, live: true }, now: end }).live, true);
});
