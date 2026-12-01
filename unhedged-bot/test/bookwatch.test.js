import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { watchOrderBook, flatten, eventType } from '../src/bookwatch.js';
import { loadConfig } from '../src/config.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));

test('flatten/eventType: format pesan gateway yang berbeda-beda', () => {
  assert.equal(eventType({ type: 'trade', data: { price: '0.97' } }), 'trade');
  assert.equal(eventType({ method: 'best_bid_ask', params: { market_id: 'x' } }), 'best_bid_ask');
  assert.equal(eventType({ data: { msg: 'snapshot_update' } }), 'snapshot_update');
  assert.equal(flatten({ type: 'trade', data: { market_id: 'm1', qty: 5 } }).market_id, 'm1');
});

test('watchOrderBook: berlangganan tiap market & mencatat transaksi / ask di 45 detik terakhir', async () => {
  const endMs = Date.now() + 20_000; // market tutup 20 dtk lagi
  const m = structuredClone(fx);
  m.id = 'MKT1';
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  const api = { feed: async () => ({ items: [{ type: 'market', market: m }] }) };
  const cfg = { ...loadConfig(), assets: ['BTC'] };

  const sent = [];
  class FakeWS {
    constructor(url) {
      this.url = url;
      FakeWS.last = this;
      setTimeout(() => this.onopen?.(), 5);
    }
    send(s) {
      const msg = JSON.parse(s);
      sent.push(msg);
      const reply = (obj) => setTimeout(() => this.onmessage?.({ data: JSON.stringify(obj) }), 5);
      if (msg.method === 'snapshot') reply({ id: msg.id, result: { market_id: 'MKT1', bids: [], asks: [] } });
      if (msg.method === 'subscribe') {
        reply({ id: msg.id, result: 'ok' });
        reply({ type: 'best_bid_ask', data: { market_id: 'MKT1', outcome: 'out_0', best_bid: '0.95', best_ask: '0.97', best_ask_qty: 30 } });
        reply({ type: 'trade', data: { market_id: 'MKT1', outcome: 'out_0', price: '0.97', qty: 30 } });
        reply({ type: 'snapshot_update', data: { market_id: 'MKT1' } });
      }
    }
    close() {
      this.onclose?.({ code: 1000, reason: '' });
    }
  }
  const lines = [];
  const summary = await watchOrderBook({ api, cfg, seconds: 0.5, out: (s) => lines.push(s), WebSocketImpl: FakeWS, url: 'wss://test' });
  assert.deepEqual(sent.map((x) => x.method), ['snapshot', 'subscribe']);
  assert.deepEqual(sent[1].params, { market_id: 'MKT1', best_bid_ask: true, snapshot_update: true, trade: true });
  const s = summary['BTC 5 mnt'];
  assert.equal(s.trades, 1);
  assert.equal(s.tradesLast45s, 1);
  assert.equal(s.asksSeenLast45s, 1);
  assert.equal(s.bookDiffs, 1);
  assert.ok(lines.some((l) => /TRANSAKSI BTC 5 mnt sisa \d+s \| UP @ 0\.97 × 30/.test(l)));
  assert.ok(lines.some((l) => /contoh mentah trade/.test(l)));
});
