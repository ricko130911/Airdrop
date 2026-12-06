import test from 'node:test';
import assert from 'node:assert/strict';
import { runRadar, formatRadar, seriesKey, collectFeed } from '../src/radar.js';

const NOW = Date.parse('2026-12-06T12:00:00Z');
const mk = (id, q, { status = 'ACTIVE', end = NOW + 60_000, trades = 0, vol = 0, type = 'ORDER_BOOK', cat = 'crypto', pool = 0, bets = 0 } = {}) => ({
  id,
  question: q,
  status,
  endTime: new Date(end).toISOString(),
  marketType: type,
  category: cat,
  totalPool: String(pool || vol),
  betCount: bets,
  orderBookStats: { tradeCount: trades, totalVolume: String(vol) },
});

function fakeApi() {
  const active = [
    { type: 'market', market: mk('a1', 'BTC Up or Down - 5 Min') },
    { type: 'market', market: mk('a2', 'ETH Up or Down - 5 Min') },
    { type: 'binary_group', group: { title: 'T1 vs Gen.G', markets: [mk('g1', 'T1 vs Gen.G', { cat: 'esports', trades: 40, vol: 900 })] } },
    { type: 'market', market: mk('p1', 'Who wins the election?', { type: 'PARIMUTUEL', cat: 'politics', pool: 500, bets: 12 }) },
  ];
  // 150 market BTC 5 menit yang sudah selesai, urut dari yang paling baru: 120 dalam 24 jam, 30 lebih lama
  const resolved = Array.from({ length: 150 }, (_, i) =>
    ({ type: 'market', market: mk(`r${i}`, 'BTC Up or Down - 5 Min', { status: 'RESOLVED', end: i < 120 ? NOW - (i + 1) * 300_000 * 0.9 : NOW - 25 * 3600_000 - i * 1000, trades: i === 5 ? 3 : 0, vol: i === 5 ? 12 : 0 }) }),
  );
  const calls = [];
  return {
    calls,
    feed: async (p) => {
      calls.push(p);
      const src = p.status === 'ACTIVE' ? active : p.status === 'RESOLVED' ? resolved : [];
      return { items: src.slice(p.offset, p.offset + p.limit), total: src.length };
    },
    ctmRounds: async (p) => {
      if (p.status !== 'RESOLVED') return { rounds: [{ id: 'c0', asset: 'BTC', roundType: 'BLITZ', status: 'OPEN', predictionCount: 2, totalPool: '20', entryFeeBlind: '10', resolvesAt: new Date(NOW + 60_000).toISOString() }] };
      return {
        rounds: [
          { id: 'c1', asset: 'BTC', roundType: 'BLITZ', status: 'RESOLVED', predictionCount: 0, totalPool: '0', resolvesAt: new Date(NOW - 600_000).toISOString() },
          { id: 'c2', asset: 'BTC', roundType: 'BLITZ', status: 'RESOLVED', predictionCount: 1, totalPool: '10', resolvesAt: new Date(NOW - 900_000).toISOString() },
          { id: 'c3', asset: 'BTC', roundType: 'BLITZ', status: 'RESOLVED', predictionCount: 9, totalPool: '90', resolvesAt: new Date(NOW - 48 * 3600_000).toISOString() }, // di luar jendela
        ],
      };
    },
  };
}

test('seriesKey: market berulang tergabung (jam & tanggal dibuang)', () => {
  assert.equal(seriesKey({ question: 'BTC Up or Down - 5 Min' }), 'BTC Up or Down - 5 Min');
  assert.equal(seriesKey({ question: 'BTC above $100k on Dec 6, 2026 12:00 PM' }), 'BTC above $100k on');
  assert.equal(seriesKey({ question: 'x', _groupTitle: 'T1 vs Gen.G' }), 'T1 vs Gen.G');
});

test('collectFeed: berhenti saat satu halaman penuh berisi market di luar jendela', async () => {
  const api = fakeApi();
  const r = await collectFeed(api, { status: 'RESOLVED', sort: 'ending_latest' }, { since: NOW - 24 * 3600_000 });
  assert.equal(r.markets.length, 120);
  assert.equal(r.pages, 2);
});

test('runRadar: aktivitas per kategori, seri crypto bot, CTM, dan kesimpulan', async () => {
  const api = fakeApi();
  const r = await runRadar({ api, cfg: { assets: ['BTC', 'ETH', 'SOL', 'CC'] }, hours: 24, now: () => NOW });
  assert.equal(r.totals.markets, 124); // 4 aktif + 120 selesai dalam 24 jam
  assert.equal(r.totals.trades, 43);
  assert.equal(r.totals.bets, 12);
  // Paling ramai: esports (40 transaksi), lalu pool politik (12 taruhan)
  assert.equal(r.top[0].key, 'T1 vs Gen.G');
  assert.equal(r.top[0].category, 'esports');
  assert.equal(r.top[1].type, 'PARIMUTUEL');
  const btc = r.crypto.find((g) => g.key === 'BTC Up or Down - 5 Min');
  assert.deepEqual([btc.markets, btc.withTrades, btc.trades], [121, 1, 3]);
  const blitz = r.ctm.groups.find((g) => g.key === 'BLITZ BTC');
  assert.deepEqual([blitz.rounds, blitz.predictions, blitz.withPlayers, blitz.open], [3, 3, 2, 1]);
  // Volume ORDER_BOOK tidak dihitung dua kali sebagai pool
  assert.equal(r.totals.pool, 500);
  // Cakupan: 120 market selesai, tidak terpotong batas halaman
  assert.equal(r.coverage.resolved, 120);
  assert.equal(r.coverage.truncated, false);

  const text = formatRadar(r);
  assert.match(text, /RADAR PASAR UNHEDGED/);
  assert.match(text, /BTC Up or Down - 5 Min\s+121\s+1\s+3/);
  assert.match(text, /Paling ramai: "T1 vs Gen\.G" \(ORDER_BOOK, esports\)/);
  assert.match(text, /Market crypto Up\/Down yang diikuti bot: 3 transaksi di 122 market/);
  // Radar hanya membaca: semua panggilan feed memakai limit 100
  assert.ok(api.calls.every((c) => c.limit === 100));
});

test('runRadar: Unhedged sepi -> kesimpulan jujur', async () => {
  const api = {
    feed: async (p) => ({ items: p.status === 'ACTIVE' ? [{ type: 'market', market: mk('a1', 'BTC Up or Down - 5 Min') }] : [] }),
    ctmRounds: async () => {
      throw new Error('GET /api/v1/ctm/rounds -> HTTP 404');
    },
  };
  const r = await runRadar({ api, hours: 24, now: () => NOW });
  const text = formatRadar(r);
  assert.match(text, /Seluruh Unhedged sangat sepi: hanya 0 transaksi/);
  assert.match(text, /CTM \(tebak harga, sistem pool\) ==\n\(tidak bisa dibaca: GET \/api\/v1\/ctm\/rounds -> HTTP 404\)/);
});

test('runRadar: data terpotong (batas halaman / batas Unhedged) -> laporan jujur menyebut jam yang tercakup', async () => {
  const api = fakeApi();
  const r = await runRadar({ api, hours: 24, now: () => NOW, maxResolvedPages: 1 });
  assert.equal(r.coverage.resolved, 100);
  assert.equal(r.coverage.truncated, true);
  assert.match(formatRadar(r), /batas data Unhedged: hanya ~7\.5 jam terakhir yang tercakup, bukan 24 jam/);
});
