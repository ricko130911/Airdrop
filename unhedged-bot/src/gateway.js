// Klien WebSocket market gateway Unhedged: menyimpan order book (L2) setiap market secara langsung.
// Dokumentasi: wss://market-gateway.unhedged.gg/ws, JSON-RPC.
//  - jawaban snapshot: { cur_event_id, orderbooks: [{ outcome: 'out_0', asks: [{price, quantity}], bids: [...] }, ...] }
//  - snapshot_update:  { msg, event_id, market_id, updates: [{ price, quantity, side: 'ask'|'bid', outcome }] }  (quantity "0.00" = level hilang)
//  - best_bid_ask:     { msg, event_id, market_id, outcome, bid: {price, quantity}, ask: {price, quantity} }
//  - trade:            { msg, market_id, quantity, taker_side, legs: [{ outcome, price }], quote_quantity }

export const GATEWAY_URL = 'wss://market-gateway.unhedged.gg/ws';

const n = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));
const key = (p) => Number(p).toFixed(2);

/** Order book satu market: per outcome, peta harga -> jumlah kontrak. */
export class MarketBook {
  constructor() {
    this.eventId = 0;
    this.outcomes = new Map(); // outcome -> {asks: Map, bids: Map}
    this.updatedAt = 0;
  }

  side(outcome) {
    if (!this.outcomes.has(outcome)) this.outcomes.set(outcome, { asks: new Map(), bids: new Map() });
    return this.outcomes.get(outcome);
  }

  loadSnapshot(result, at = Date.now()) {
    this.outcomes.clear();
    this.eventId = n(result?.cur_event_id) ?? 0;
    for (const ob of result?.orderbooks ?? []) {
      const s = this.side(ob.outcome);
      for (const l of ob.asks ?? []) if (n(l.quantity) > 0) s.asks.set(key(l.price), n(l.quantity));
      for (const l of ob.bids ?? []) if (n(l.quantity) > 0) s.bids.set(key(l.price), n(l.quantity));
    }
    this.updatedAt = at;
  }

  /** Terapkan perubahan; event lebih lama dari snapshot diabaikan. */
  applyUpdate(msg, at = Date.now()) {
    const id = n(msg?.event_id);
    if (id !== null && id <= this.eventId) return false;
    for (const u of msg?.updates ?? []) {
      const s = this.side(u.outcome);
      const book = u.side === 'ask' ? s.asks : s.bids;
      const q = n(u.quantity);
      if (q > 0) book.set(key(u.price), q);
      else book.delete(key(u.price));
    }
    if (id !== null) this.eventId = id;
    this.updatedAt = at;
    return true;
  }

  /** Level terbaik: ask termurah / bid termahal. */
  best(outcome, which) {
    const s = this.outcomes.get(outcome);
    if (!s) return null;
    let best = null;
    for (const [p, q] of which === 'ask' ? s.asks : s.bids) {
      const price = Number(p);
      if (best === null || (which === 'ask' ? price < best.price : price > best.price)) best = { price, qty: q };
    }
    return best;
  }

  /** Beberapa level ask termurah. */
  asks(outcome, depth = 3) {
    const s = this.outcomes.get(outcome);
    if (!s) return [];
    return [...s.asks].map(([p, q]) => ({ price: Number(p), qty: q })).sort((a, b) => a.price - b.price).slice(0, depth);
  }

  /**
   * Harga beli efektif sebuah outcome = min(ask langsung, 1 - bid termahal outcome lawan),
   * karena engine bisa mempertemukan beli UP dengan beli DOWN (cross trade).
   */
  effectiveAsk(outcome, other) {
    const direct = this.best(outcome, 'ask');
    const oppBid = this.best(other, 'bid');
    const cross = oppBid ? { price: Math.round((1 - oppBid.price) * 100) / 100, qty: oppBid.qty, cross: true } : null;
    if (direct && cross) return direct.price <= cross.price ? direct : cross;
    return direct ?? cross;
  }

  /** Semua level harga beli sebuah outcome (ask langsung + lewat bid lawan), termurah dulu. */
  buyLadder(outcome, other) {
    const out = [];
    for (const [p, q] of this.outcomes.get(outcome)?.asks ?? []) if (q > 0) out.push({ price: Number(p), qty: q, cross: false });
    for (const [p, q] of this.outcomes.get(other)?.bids ?? []) if (q > 0) out.push({ price: Math.round((1 - Number(p)) * 100) / 100, qty: q, cross: true });
    return out.sort((a, b) => a.price - b.price);
  }
}

/** Ambil harga & outcome dari pesan trade gateway (bisa beberapa leg untuk cross trade). */
export function parseTrade(msg) {
  const legs = Array.isArray(msg?.legs) ? msg.legs : [];
  return {
    qty: n(msg?.quantity),
    takerSide: msg?.taker_side ?? null,
    legs: legs.map((l) => ({ outcome: l.outcome, price: n(l.price) })),
    quote: n(msg?.quote_quantity),
  };
}
