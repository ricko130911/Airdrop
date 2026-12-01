import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { watchOrderBook, flatten, eventType } from '../src/bookwatch.js';
import { MarketBook, parseTrade } from '../src/gateway.js';
import { loadConfig } from '../src/config.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));

test('eventType: pesan gateway memakai field msg', () => {
  assert.equal(eventType({ msg: 'snapshot_update', market_id: 'x' }), 'snapshot_update');
  assert.equal(eventType({ msg: 'trade' }), 'trade');
  assert.equal(flatten({ msg: 'trade', market_id: 'm1' }).market_id, 'm1');
});

// Format asli dari gateway (contoh nyata dari VPS)
const SNAPSHOT = {
  cur_event_id: 152,
  orderbooks: [
    { outcome: 'out_0', asks: [{ price: 0.61, quantity: '30.00' }, { price: 0.62, quantity: '24.00' }], bids: [{ price: 0.58, quantity: '15.00' }] },
    { outcome: 'out_1', asks: [{ price: 0.41, quantity: '23.00' }], bids: [{ price: 0.37, quantity: '20.00' }] },
  ],
};

test('MarketBook: snapshot, perubahan (0 = hilang), ask efektif lewat cross', () => {
  const b = new MarketBook();
  b.loadSnapshot(SNAPSHOT);
  assert.deepEqual(b.best('out_0', 'ask'), { price: 0.61, qty: 30 });
  assert.equal(b.applyUpdate({ event_id: 150, updates: [{ price: 0.5, quantity: '9.00', side: 'ask', outcome: 'out_0' }] }), false); // lebih lama dari snapshot
  b.applyUpdate({ event_id: 153, updates: [{ price: 0.61, quantity: '0.00', side: 'ask', outcome: 'out_0' }, { price: 0.45, quantity: '10.00', side: 'bid', outcome: 'out_1' }] });
  assert.deepEqual(b.best('out_0', 'ask'), { price: 0.62, qty: 24 });
  // beli UP efektif: ask langsung 0.62 vs 1 - bid DOWN 0.45 = 0.55 (silang) -> 0.55
  assert.deepEqual(b.effectiveAsk('out_0', 'out_1'), { price: 0.55, qty: 10, cross: true });
  assert.deepEqual(b.asks('out_0'), [{ price: 0.62, qty: 24 }]);
});

test('parseTrade: harga & outcome dari legs', () => {
  const t = parseTrade({ msg: 'trade', quantity: '13.00', taker_side: 'ask', legs: [{ outcome: 'out_0', price: 0.97 }], quote_quantity: 12.61 });
  assert.deepEqual(t, { qty: 13, takerSide: 'ask', legs: [{ outcome: 'out_0', price: 0.97 }], quote: 12.61 });
});

test('watchOrderBook: bandingkan gateway vs REST di menit terakhir & catat transaksi', async () => {
  const endMs = Date.now() + 20_000; // tutup 20 dtk lagi
  const m = structuredClone(fx);
  m.id = 'MKT1';
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  m.orderBookStats = { bestAskByOutcome: {}, effectiveBestAskByOutcome: {} }; // REST "buta"
  const api = { feed: async () => ({ items: [{ type: 'market', market: m }] }), market: async () => ({ market: m }) };
  const cfg = { ...loadConfig(), assets: ['BTC'] };

  const sent = [];
  class FakeWS {
    constructor() {
      setTimeout(() => this.onopen?.(), 5);
    }
    send(s) {
      const msg = JSON.parse(s);
      sent.push(msg);
      const reply = (obj, ms = 5) => setTimeout(() => this.onmessage?.({ data: JSON.stringify(obj) }), ms);
      if (msg.method === 'snapshot') reply({ id: msg.id, result: { cur_event_id: 10, orderbooks: [{ outcome: 'out_0', asks: [{ price: 0.97, quantity: '30.00' }], bids: [] }, { outcome: 'out_1', asks: [], bids: [] }] } });
      if (msg.method === 'subscribe') {
        reply({ id: msg.id, result: { subscribed: true } });
        reply({ msg: 'trade', event_id: 11, market_id: 'MKT1', quantity: '13.00', taker_side: 'ask', legs: [{ outcome: 'out_0', price: 0.97 }] }, 20);
        reply({ msg: 'snapshot_update', event_id: 12, market_id: 'MKT1', updates: [{ price: 0.96, quantity: '8.00', side: 'ask', outcome: 'out_0' }] }, 30);
      }
    }
    close() {
      this.onclose?.({ code: 1000, reason: '' });
    }
  }
  const lines = [];
  const summary = await watchOrderBook({ api, cfg, seconds: 0.6, out: (s) => lines.push(s), WebSocketImpl: FakeWS, url: 'wss://test', compareEveryMs: 100 });
  assert.deepEqual(sent.map((x) => x.method), ['snapshot', 'subscribe']);
  const s = summary['BTC 5 mnt'];
  assert.equal(s.trades, 1);
  assert.equal(s.tradesLast45s, 1);
  assert.equal(s.gatewayCheapestLast45s.UP, 0.96); // gateway melihat penjual
  assert.equal(s.restCheapestLast45s.UP, null); // REST tidak
  assert.ok(lines.some((l) => /TRANSAKSI BTC 5 mnt sisa \d+s \| UP 0\.97 × 13 \(penjual menjual ke order beli\)/.test(l)));
  assert.ok(lines.some((l) => /GATEWAY beli UP 0\.96×8 .*REST \(dibaca bot\) UP - · DOWN -/.test(l)));
});
