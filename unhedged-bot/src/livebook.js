// Order book LANGSUNG untuk bot (mode BOOK_SOURCE=gateway).
//
// Selama ini bot membaca order book lewat REST (/markets/:id) bergiliran per market, dibatasi
// PUBLIC_RPS. Dengan 4 akun di satu VPS jatahnya 2 request/detik per akun, jadi saat 12 market
// tutup bersamaan (tiap jam pas) satu market baru dibaca ulang setiap ~6 detik: penjual yang muncul
// 1-2 detik sering sudah hilang saat bot melihatnya, dan order yang dikirim tidak terisi.
//
// LiveBook berlangganan WebSocket market gateway (cermin langsung mesin pencocokan Unhedged):
// setiap perubahan order book diterima seketika, untuk semua market sekaligus, tanpa memakai
// jatah request REST. Bot memakai data ini untuk melihat penjual dan menembak dalam milidetik.
//
// Urutan yang benar (sesuai dokumentasi gateway): subscribe dulu, tampung perubahan, minta snapshot,
// lalu terapkan perubahan yang lebih baru dari snapshot. Bila koneksi putus: sambung ulang + snapshot baru.
import { GATEWAY_URL, MarketBook, parseTrade } from './gateway.js';

const cents = (x) => Math.round(x * 100) / 100;

export class LiveBook {
  /**
   * @param {{url?:string, WebSocketImpl?:any, log?:any, now?:()=>number, sendGapMs?:number, resnapshotMs?:number,
   *          snapshotTimeoutMs?:number, retryMs?:number, housekeepMs?:number, reconnectMs?:number, onChange?:(marketId:string, kind:string, extra?:any)=>void}} [o]
   */
  constructor({ url = GATEWAY_URL, WebSocketImpl = globalThis.WebSocket, log = null, now = () => Date.now(), sendGapMs = 100, resnapshotMs = 60_000, snapshotTimeoutMs = 10_000, retryMs = 5000, housekeepMs = 1000, reconnectMs = 1000, connectTimeoutMs = 15_000, onChange = null, restFallback = true } = {}) {
    Object.assign(this, { url, WebSocketImpl, log, now, sendGapMs, resnapshotMs, snapshotTimeoutMs, retryMs, housekeepMs, reconnectMs, connectTimeoutMs, onChange, restFallback });
    this.markets = new Map(); // marketId -> state
    this.queue = []; // pesan yang menunggu dikirim (dijaga lajunya)
    this.pending = new Map(); // id request -> {kind, id}
    this.nextId = 1;
    this.ws = null;
    this.connected = false;
    this.connectedAt = null;
    this.stopped = true;
    this.backoff = reconnectMs;
    this.reconnects = 0;
    this.lastMsgAt = null;
    this.lastError = null;
    this.connectingSince = null; // percobaan sambung yang sedang berjalan
    this.reconnectTimer = null;
    this.downSince = null; // sejak kapan gateway tidak tersambung (null = tersambung)
    this.downLogAt = 0;
    this.downLogEveryMs = 5 * 60_000;
    this.counts = { events: 0, trades: 0, snapshots: 0 };
    this.timers = [];
  }

  get available() {
    return typeof this.WebSocketImpl === 'function';
  }

  start() {
    if (!this.available) throw new Error('WebSocket tidak tersedia di Node ini (butuh Node 22 atau lebih baru)');
    this.stopped = false;
    this.connect();
    this.timers.push(setInterval(() => this.flush(), this.sendGapMs));
    this.timers.push(setInterval(() => this.housekeeping(), this.housekeepMs));
    for (const t of this.timers) t.unref?.();
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this.timers.forEach(clearInterval);
    this.timers = [];
    try {
      this.ws?.close();
    } catch {
      /* abaikan */
    }
  }

  // ------------------------------------------------------------------ koneksi

  connect() {
    if (this.stopped) return;
    this.reconnectTimer = null;
    this.connectingSince = this.now();
    let ws;
    try {
      ws = new this.WebSocketImpl(this.url);
    } catch (e) {
      this.lastError = e.message;
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      if (ws !== this.ws) return;
      this.connected = true;
      this.connectingSince = null;
      this.connectedAt = this.now();
      this.backoff = this.reconnectMs;
      const downMin = this.downSince !== null && this.reconnects > 0 ? (this.connectedAt - this.downSince) / 60_000 : null;
      this.downSince = null;
      this.log?.info?.(
        `Order book langsung (gateway) tersambung${downMin !== null ? ` kembali setelah terputus ${downMin.toFixed(1)} menit` : ''}${this.markets.size ? `, berlangganan ${this.markets.size} market` : ''}`,
      );
      for (const m of this.markets.values()) this.subscribe(m);
    };
    ws.onmessage = (e) => {
      if (ws === this.ws) this.onMessage(e);
    };
    let wsError = null;
    ws.onerror = (e) => {
      wsError = e?.message || e?.error?.message || null;
      this.lastError = wsError ?? 'error WebSocket';
    };
    ws.onclose = (e) => {
      if (ws !== this.ws) return;
      this.dropConnection(`koneksi ditutup (kode ${e?.code ?? '?'}${e?.reason ? ' ' + e.reason : ''})${wsError ? ': ' + wsError : ''}`);
    };
  }

  /** Tandai semua book tidak siap, lalu sambung ulang (kecuali sedang berhenti). */
  dropConnection(reason) {
    const wasConnected = this.connected;
    this.connected = false;
    this.pending.clear();
    this.queue = [];
    for (const m of this.markets.values()) {
      m.ready = false;
      m.subscribed = false;
      m.pendingSnapshot = false;
      m.buffer = [];
    }
    if (this.stopped) return;
    this.lastError = reason;
    if (wasConnected) {
      this.downSince = this.now();
      this.downLogAt = this.downSince;
      this.log?.warn?.(`Order book langsung terputus: ${reason}. ${this.restFallback ? 'Sementara memakai REST, sambung' : 'Sambung'} ulang ${this.backoff / 1000} dtk lagi`);
    }
    this.scheduleReconnect();
  }

  scheduleReconnect() {
    if (this.stopped || this.reconnectTimer) return;
    // Sambung ulang yang terus gagal dulu tidak tercatat sama sekali: sekarang dicatat tiap 5 menit
    const now = this.now();
    if (this.downSince === null) this.downSince = now;
    if (now - this.downLogAt >= this.downLogEveryMs && now - this.downSince >= this.downLogEveryMs) {
      this.downLogAt = now;
      this.log?.warn?.(
        `Order book langsung masih terputus sejak ${new Date(this.downSince).toISOString().slice(11, 19)} UTC ` +
          `(${this.reconnects} percobaan sambung ulang, error terakhir: ${this.lastError ?? '-'})${this.restFallback ? '. Bot tetap trading memakai REST' : ''}`,
      );
    }
    const t = setTimeout(() => {
      this.reconnects++;
      this.connect();
    }, this.backoff);
    t.unref?.();
    this.reconnectTimer = t;
    this.backoff = Math.min(30_000, this.backoff * 2);
  }

  /** Paksa sambung ulang (mis. gateway tidak menjawab). */
  reconnect(reason) {
    const old = this.ws;
    this.ws = null;
    try {
      old?.close();
    } catch {
      /* abaikan */
    }
    this.dropConnection(reason);
  }

  enqueue(obj, meta) {
    this.queue.push({ obj: { id: this.nextId++, ...obj }, meta });
  }

  /** Kirim satu pesan per sendGapMs agar tidak kena batas pesan gateway. */
  flush() {
    if (!this.connected || !this.ws || !this.queue.length) return;
    const { obj, meta } = this.queue.shift();
    if (meta) this.pending.set(obj.id, meta);
    try {
      this.ws.send(JSON.stringify(obj));
    } catch (e) {
      this.lastError = e.message;
    }
  }

  // ------------------------------------------------------------------ market

  /** Mulai mengikuti order book satu market (idempoten). */
  track(id, { upId = 'out_0', downId = 'out_1' } = {}) {
    if (!id || this.markets.has(id)) return;
    const m = { id, upId, downId, book: new MarketBook(), ready: false, subscribed: false, pendingSnapshot: false, buffer: [], snapReqAt: 0, snapshotAt: 0, lastEventAt: 0, trades: 0, lastTrade: {} };
    this.markets.set(id, m);
    if (this.connected) this.subscribe(m);
  }

  /** Berhenti mengikuti market (mis. sudah selesai). */
  untrack(id) {
    if (!this.markets.has(id)) return;
    this.markets.delete(id);
    if (this.connected) this.enqueue({ method: 'unsubscribe', params: { market_id: id, best_bid_ask: true, snapshot_update: true, trade: true } }, null);
  }

  isTracked(id) {
    return this.markets.has(id);
  }

  subscribe(m) {
    m.ready = false;
    m.buffer = [];
    m.pendingSnapshot = false;
    m.subscribed = true; // dianggap berhasil sampai gateway menjawab error
    m.subReqAt = this.now();
    this.enqueue({ method: 'subscribe', params: { market_id: m.id, best_bid_ask: true, snapshot_update: true, trade: true } }, { kind: 'subscribe', id: m.id });
    this.requestSnapshot(m);
  }

  /** Minta snapshot baru (book lama tetap dipakai sampai snapshot baru tiba). */
  requestSnapshot(m) {
    if (!m || m.pendingSnapshot || !this.connected) return;
    m.pendingSnapshot = true;
    m.snapReqAt = this.now();
    m.buffer = [];
    this.enqueue({ method: 'snapshot', params: { market_id: m.id } }, { kind: 'snapshot', id: m.id });
  }

  /** Segarkan snapshot satu market (dipakai saat market masuk jendela tembak). */
  refresh(id) {
    const m = this.markets.get(id);
    if (m && m.ready) this.requestSnapshot(m);
  }

  housekeeping() {
    if (!this.connected) {
      // Penjaga: percobaan sambung yang menggantung (tidak terbuka & tidak gagal) dulu membuat bot
      // menunggu selamanya tanpa log. Sekarang dibatalkan setelah connectTimeoutMs lalu dicoba lagi.
      if (this.stopped || this.reconnectTimer) return;
      const now = this.now();
      if (this.connectingSince === null) this.scheduleReconnect();
      else if (now - this.connectingSince > this.connectTimeoutMs) {
        const old = this.ws;
        this.ws = null;
        this.connectingSince = null;
        try {
          old?.close();
        } catch {
          /* abaikan */
        }
        this.lastError = `sambung ulang tidak dijawab dalam ${Math.round(this.connectTimeoutMs / 1000)} dtk`;
        this.scheduleReconnect();
      }
      return;
    }
    const t = this.now();
    for (const m of this.markets.values()) {
      if (m.pendingSnapshot && t - m.snapReqAt > this.snapshotTimeoutMs + this.queue.length * this.sendGapMs) {
        this.reconnect(`snapshot ${m.id} tidak dijawab ${Math.round((t - m.snapReqAt) / 1000)} dtk`);
        return;
      }
      if (m.ready && !m.pendingSnapshot && t - m.snapshotAt > this.resnapshotMs) this.requestSnapshot(m);
      // Belum siap (mis. market belum masuk katalog gateway): ulangi berlangganan/snapshot tiap 5 dtk
      else if (!m.ready && !m.pendingSnapshot && t - Math.max(m.snapshotAt, m.subReqAt ?? 0) > this.retryMs) {
        if (m.subscribed) this.requestSnapshot(m);
        else this.subscribe(m);
      }
    }
  }

  emit(m, kind, extra) {
    try {
      this.onChange?.(m.id, kind, extra);
    } catch (e) {
      this.log?.debug?.(`onChange gagal: ${e.message}`);
    }
  }

  onMessage(event) {
    let msg;
    try {
      msg = JSON.parse(typeof event.data === 'string' ? event.data : String(event.data));
    } catch {
      return;
    }
    const t = this.now();
    this.lastMsgAt = t;
    if (msg?.id !== undefined && this.pending.has(msg.id)) {
      const p = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      const m = this.markets.get(p.id);
      if (!m) return;
      if (p.kind === 'subscribe') {
        if (msg.error) {
          m.subscribed = false;
          this.log?.debug?.(`subscribe ${p.id} ditolak gateway: ${JSON.stringify(msg.error).slice(0, 160)}`);
        }
        return;
      }
      if (p.kind !== 'snapshot') return;
      m.pendingSnapshot = false;
      if (msg.error || !msg.result) {
        // -32004: market belum/tidak ada di katalog gateway. Coba lagi lewat jadwal snapshot berikutnya.
        m.snapshotAt = t;
        m.snapshotError = JSON.stringify(msg.error ?? 'kosong').slice(0, 160);
        return;
      }
      m.book.loadSnapshot(msg.result, t);
      for (const u of m.buffer) m.book.applyUpdate(u, t);
      m.buffer = [];
      m.ready = true;
      m.snapshotAt = t;
      m.snapshotError = null;
      this.counts.snapshots++;
      this.emit(m, 'snapshot');
      return;
    }
    const m = this.markets.get(msg?.market_id);
    if (!m) return;
    const type = msg.msg ?? msg.type;
    m.lastEventAt = t;
    this.counts.events++;
    if (type === 'snapshot_update') {
      // Selama snapshot ditunggu, perubahan ditampung lalu diterapkan setelah snapshot tiba
      if (m.pendingSnapshot) {
        m.buffer.push(msg);
        if (m.buffer.length > 2000) m.buffer.shift();
      }
      if (m.ready && m.book.applyUpdate(msg, t)) this.emit(m, 'update');
    } else if (type === 'trade') {
      const tr = parseTrade(msg);
      m.trades++;
      this.counts.trades++;
      for (const l of tr.legs) if (l.price !== null) m.lastTrade[l.outcome] = l.price;
      this.emit(m, 'trade', tr);
    }
  }

  // ------------------------------------------------------------------ baca book

  /** Book siap dipakai (tersambung & snapshot sudah dimuat)? */
  isReady(id) {
    return this.connected && !!this.markets.get(id)?.ready;
  }

  /**
   * Ringkasan book berbentuk sama dengan bookTop() (REST), atau null bila belum siap.
   * bestAsk = harga beli termurah termasuk lewat sisi lawan (1 - bid lawan), askQty = jumlah di harga itu.
   */
  top(id) {
    const m = this.markets.get(id);
    if (!m || !m.ready || !this.connected) return null;
    const side = (o, other) => {
      const direct = m.book.best(o, 'ask');
      const eff = m.book.effectiveAsk(o, other);
      const bid = m.book.best(o, 'bid');
      const oppAsk = m.book.best(other, 'ask');
      const bids = [bid?.price, oppAsk ? cents(1 - oppAsk.price) : null].filter((x) => x !== null && x !== undefined);
      return {
        ask: direct?.price ?? null,
        bestAsk: eff?.price ?? null,
        askQty: eff?.qty ?? null,
        bestBid: bids.length ? Math.max(...bids) : null,
        last: m.lastTrade[o] ?? null,
      };
    };
    return { up: side(m.upId, m.downId), down: side(m.downId, m.upId), volume: null, source: 'gateway', updatedAt: m.book.updatedAt };
  }

  /** Jumlah kontrak yang bisa langsung dibeli di harga <= maxPrice (ask langsung + lewat bid sisi lawan). */
  depth(id, side, maxPrice) {
    const m = this.markets.get(id);
    if (!m || !m.ready) return 0;
    const o = side === 'up' ? m.upId : m.downId;
    const other = side === 'up' ? m.downId : m.upId;
    let qty = 0;
    for (const [p, q] of m.book.outcomes.get(o)?.asks ?? []) if (Number(p) <= maxPrice + 1e-9) qty += q;
    for (const [p, q] of m.book.outcomes.get(other)?.bids ?? []) if (cents(1 - Number(p)) <= maxPrice + 1e-9) qty += q;
    return qty;
  }

  status() {
    const ms = [...this.markets.values()];
    return {
      url: this.url,
      connected: this.connected,
      connectedAt: this.connectedAt,
      markets: ms.length,
      ready: ms.filter((m) => m.ready).length,
      reconnects: this.reconnects,
      downSince: this.downSince,
      lastMsgAt: this.lastMsgAt,
      events: this.counts.events,
      trades: this.counts.trades,
      lastError: this.connected ? null : this.lastError,
    };
  }
}
