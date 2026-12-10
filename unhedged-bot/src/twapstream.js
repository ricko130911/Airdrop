// TWAP REAL-TIME: harga penutupan per detik langsung dari bursa lewat WebSocket, tanpa menunggu REST.
// Sumbernya sama dengan resolusi Unhedged: kline 1 detik Binance (BTC/ETH/SOL) dan trade Bybit (CC).
// Dipakai untuk TWAP di dashboard (diperbarui tiap detik, sampai 60/60 dan langsung saat market tutup)
// dan catatan cek-twap. Keputusan beli hanya memakainya bila TWAP_STREAM_TRADE=true.

export const BINANCE_WS = ['wss://data-stream.binance.vision/stream', 'wss://stream.binance.com:9443/stream'];
export const BYBIT_WS = ['wss://stream.bybit.com/v5/public/spot', 'wss://stream.bytick.com/v5/public/spot'];

/** Satu koneksi WebSocket ke satu bursa, tersambung ulang otomatis (berganti host bila gagal). */
class VenueConn {
  constructor({ venue, urls, WebSocketImpl, log, now, retryMs, connectTimeoutMs, pingMs, pingMsg, onOpen, onMessage, onDown }) {
    Object.assign(this, { venue, urls, WebSocketImpl, log, now, retryMs, connectTimeoutMs, pingMs, pingMsg, onOpen, onMessage, onDown });
    this.idx = 0;
    this.ws = null;
    this.open = false;
    this.stopped = false;
    this.openedAt = null;
    this.lastMsgAt = null;
    this.reconnects = 0;
    this.lastError = null;
    this.timers = new Set();
  }

  get url() {
    return this.urls[this.idx % this.urls.length];
  }

  later(fn, ms) {
    const t = setTimeout(() => {
      this.timers.delete(t);
      fn();
    }, ms);
    t.unref?.();
    this.timers.add(t);
    return t;
  }

  start() {
    if (this.ws || this.stopped) return;
    let ws;
    try {
      ws = new this.WebSocketImpl(this.url);
    } catch (e) {
      this.down(e.message);
      return;
    }
    this.ws = ws;
    const timeout = this.later(() => {
      if (!this.open && this.ws === ws) {
        this.lastError = 'timeout';
        try {
          ws.close();
        } catch {
          /* abaikan */
        }
        this.down('timeout');
      }
    }, this.connectTimeoutMs);
    ws.onopen = () => {
      if (this.ws !== ws) return;
      clearTimeout(timeout);
      this.timers.delete(timeout);
      this.open = true;
      this.openedAt = this.now();
      this.lastError = null;
      this.log?.info(`TWAP real-time: tersambung ke ${this.venue} (${this.url})`);
      if (this.pingMs && this.pingMsg) this.ping = setInterval(() => this.send(this.pingMsg), this.pingMs);
      this.ping?.unref?.();
      this.onOpen(this);
    };
    ws.onmessage = (ev) => {
      if (this.ws !== ws) return;
      this.lastMsgAt = this.now();
      let msg;
      try {
        msg = JSON.parse(typeof ev.data === 'string' ? ev.data : String(ev.data));
      } catch {
        return;
      }
      this.onMessage(msg);
    };
    ws.onerror = (ev) => {
      if (this.ws === ws) this.lastError = ev?.message ?? 'error';
    };
    ws.onclose = () => {
      if (this.ws === ws) this.down(this.lastError ?? 'tertutup');
    };
  }

  down(reason) {
    const wasOpen = this.open;
    this.open = false;
    this.ws = null;
    clearInterval(this.ping);
    this.ping = null;
    if (!wasOpen) this.idx++; // gagal tersambung: coba host berikutnya
    this.onDown(this);
    if (this.stopped) return;
    this.reconnects++;
    if (wasOpen) this.log?.warn(`TWAP real-time: koneksi ${this.venue} terputus (${reason}); tersambung ulang otomatis, sementara memakai REST`);
    this.later(() => this.start(), this.retryMs);
  }

  send(obj) {
    if (!this.open || !this.ws) return false;
    try {
      this.ws.send(JSON.stringify(obj));
      return true;
    } catch {
      return false;
    }
  }

  stop() {
    this.stopped = true;
    clearInterval(this.ping);
    for (const t of this.timers) clearTimeout(t);
    this.timers.clear();
    try {
      this.ws?.close();
    } catch {
      /* abaikan */
    }
    this.ws = null;
    this.open = false;
  }
}

/**
 * Penutupan per detik dari WebSocket. Data sebuah detik hanya dipakai bila koneksi tersambung TERUS sejak
 * sebelum jendela dimulai (tidak ada celah); kalau tidak, pemanggil kembali ke REST seperti biasa.
 */
export class TwapStream {
  constructor({ WebSocketImpl = globalThis.WebSocket, log = null, now = () => Date.now(), keepMs = 20 * 60_000, retryMs = 3000, connectTimeoutMs = 10_000, staleMs = 5000, binanceUrls = BINANCE_WS, bybitUrls = BYBIT_WS } = {}) {
    Object.assign(this, { WebSocketImpl, log, now, keepMs, retryMs, connectTimeoutMs, staleMs, binanceUrls, bybitUrls });
    this.symbols = new Map(); // SIMBOL -> { venue, asset, since, last, closes: Map(detik -> harga), trades: [{t,p}] }
    this.conns = new Map(); // venue -> VenueConn
    this.msgId = 1;
  }

  available() {
    return typeof this.WebSocketImpl === 'function';
  }

  /** Ikuti harga satu aset dari sumber resminya ({venue, symbol}). */
  watch(asset, src) {
    const venue = String(src?.venue ?? '').toLowerCase();
    if (!this.available() || !src?.symbol || !['binance', 'bybit'].includes(venue)) return false;
    const symbol = String(src.symbol).toUpperCase();
    const prev = this.symbols.get(symbol);
    if (prev) {
      prev.asset = asset;
      return true;
    }
    this.symbols.set(symbol, { venue, asset, since: null, last: null, lastT: -Infinity, closes: new Map(), trades: [] });
    const conn = this.conn(venue);
    if (conn.open) this.subscribe(conn, [symbol]);
    else conn.start();
    return true;
  }

  conn(venue) {
    let c = this.conns.get(venue);
    if (c) return c;
    const bin = venue === 'binance';
    c = new VenueConn({
      venue,
      urls: bin ? this.binanceUrls : this.bybitUrls,
      WebSocketImpl: this.WebSocketImpl,
      log: this.log,
      now: this.now,
      retryMs: this.retryMs,
      connectTimeoutMs: this.connectTimeoutMs,
      // Binance mengirim ping sendiri (dibalas otomatis); Bybit minta ping dari klien tiap 20 detik
      pingMs: bin ? 0 : 20_000,
      pingMsg: bin ? null : { op: 'ping' },
      onOpen: (conn) => this.subscribe(conn, this.venueSymbols(venue)),
      onMessage: (msg) => (bin ? this.onBinance(msg) : this.onBybit(msg)),
      onDown: () => {
        for (const st of this.symbols.values()) if (st.venue === venue) st.since = null; // ada celah: data lama tidak dipakai untuk jendela baru
      },
    });
    this.conns.set(venue, c);
    return c;
  }

  venueSymbols(venue) {
    return [...this.symbols.entries()].filter(([, st]) => st.venue === venue).map(([s]) => s);
  }

  subscribe(conn, symbols) {
    if (!symbols.length) return;
    if (conn.venue === 'binance') conn.send({ method: 'SUBSCRIBE', params: symbols.map((s) => `${s.toLowerCase()}@kline_1s`), id: this.msgId++ });
    else conn.send({ op: 'subscribe', args: symbols.map((s) => `publicTrade.${s}`) });
  }

  onBinance(msg) {
    const d = msg?.data ?? msg;
    if (d?.e !== 'kline' || !d.k) return;
    const st = this.symbols.get(String(d.s ?? d.k.s ?? '').toUpperCase());
    if (!st) return;
    const t = Number(d.k.t);
    const c = Number(d.k.c);
    if (!Number.isFinite(t) || !(c > 0)) return;
    st.closes.set(t, c);
    st.last = this.now();
    if (t > st.lastT) st.lastT = t;
    if (st.since === null) st.since = t; // detik pertama yang datanya lengkap sejak tersambung
    if (st.closes.size > this.keepMs / 1000 + 120) {
      const cut = this.now() - this.keepMs;
      for (const k of st.closes.keys()) if (k < cut) st.closes.delete(k);
    }
  }

  onBybit(msg) {
    // Konfirmasi langganan: trade sejak saat ini diterima semuanya
    if (msg?.op === 'subscribe') {
      if (msg.success) for (const st of this.symbols.values()) if (st.venue === 'bybit' && st.since === null) st.since = this.now();
      return;
    }
    if (!String(msg?.topic ?? '').startsWith('publicTrade.') || !Array.isArray(msg.data)) return;
    const st = this.symbols.get(msg.topic.slice('publicTrade.'.length).toUpperCase());
    if (!st) return;
    for (const x of msg.data) {
      const t = Number(x.T);
      const p = Number(x.p);
      if (!Number.isFinite(t) || !(p > 0)) continue;
      if (st.trades.length && t < st.trades[st.trades.length - 1].t) {
        // jarang: datang tidak berurutan, sisipkan di tempatnya
        let i = st.trades.length;
        while (i > 0 && st.trades[i - 1].t > t) i--;
        st.trades.splice(i, 0, { t, p });
      } else st.trades.push({ t, p });
    }
    st.last = this.now();
    const cut = this.now() - this.keepMs;
    while (st.trades.length && st.trades[0].t < cut) st.trades.shift();
  }

  /** Penutupan per detik Binance di [fromMs, endMs) atau null bila data stream tidak lengkap/basi. */
  binanceCloses(symbol, fromMs, endMs) {
    const st = this.symbols.get(String(symbol).toUpperCase());
    const conn = this.conns.get('binance');
    if (!st || !conn?.open || st.since === null || st.since > fromMs || this.now() - (st.last ?? 0) > this.staleMs) return null;
    // Stream tertinggal (detik terakhir jendela belum datang, toleransi 1 detik yang sedang dikirim): pakai REST
    if (st.lastT < endMs - 2000) return null;
    let last = null;
    let lastT = -Infinity;
    for (const [t, c] of st.closes) if (t < fromMs && t > lastT) [last, lastT] = [c, t];
    let sum = 0;
    let count = 0;
    for (let t = fromMs; t < endMs; t += 1000) {
      if (st.closes.has(t)) last = st.closes.get(t);
      if (last === null) continue;
      sum += last;
      count++;
    }
    return { sum, count, source: 'binance-ws' };
  }

  /** Seperti binanceCloses, tetapi mengembalikan harga TIAP detik [fromMs, endMs) (untuk pengaman sniper). */
  binanceSeries(symbol, fromMs, endMs) {
    const st = this.symbols.get(String(symbol).toUpperCase());
    const conn = this.conns.get('binance');
    if (!st || !conn?.open || st.since === null || st.since > fromMs || this.now() - (st.last ?? 0) > this.staleMs) return null;
    if (st.lastT < endMs - 2000) return null;
    let last = null;
    let lastT = -Infinity;
    for (const [t, c] of st.closes) if (t < fromMs && t > lastT) [last, lastT] = [c, t];
    const out = [];
    for (let t = fromMs; t < endMs; t += 1000) {
      if (st.closes.has(t)) last = st.closes.get(t);
      if (last === null) return null;
      out.push(last);
    }
    return out;
  }

  /** Trade Bybit sejak sebelum fromMs atau null bila koneksi tidak menutup seluruh jendela. */
  bybitPoints(symbol, fromMs) {
    const st = this.symbols.get(String(symbol).toUpperCase());
    const conn = this.conns.get('bybit');
    if (!st || !conn?.open || st.since === null || st.since > fromMs) return null;
    if (this.now() - (conn.lastMsgAt ?? 0) > 30_000) return null; // tidak ada pesan/pong: koneksi macet
    return st.trades;
  }

  status() {
    const out = {};
    for (const [venue, c] of this.conns) {
      out[venue] = {
        url: c.url,
        connected: c.open,
        reconnects: c.reconnects,
        lastError: c.open ? null : c.lastError,
        symbols: this.venueSymbols(venue).map((s) => {
          const st = this.symbols.get(s);
          return { symbol: s, asset: st.asset, since: st.since, last: st.last, points: st.venue === 'binance' ? st.closes.size : st.trades.length };
        }),
      };
    }
    return out;
  }

  stop() {
    for (const c of this.conns.values()) c.stop();
  }
}
