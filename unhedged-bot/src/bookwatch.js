// Pemantau order book Unhedged secara LANGSUNG lewat WebSocket market gateway (hanya membaca, tidak membeli).
// Dokumentasi: wss://market-gateway.unhedged.gg/ws, JSON-RPC: snapshot, subscribe (best_bid_ask, snapshot_update, trade).
//
// Tujuan: melihat apakah ada penjual & transaksi di detik-detik terakhir round. Bila ada transaksi
// di 0.95-0.99 menjelang tutup tapi bot tidak pernah melihat penjual, berarti penjual ada tetapi
// diambil pembeli lain yang lebih cepat. Bila tidak ada transaksi sama sekali, pasar memang kosong.
import { discoverMarkets, durationLabel } from './markets.js';

export const GATEWAY_URL = 'wss://market-gateway.unhedged.gg/ws';

const num = (v) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));
function pickNum(o, keys) {
  for (const k of keys) {
    const v = num(o?.[k]);
    if (v !== null) return v;
  }
  return null;
}
/** Gabungkan isi pesan (level atas + params/data/result) agar field mudah dicari apa pun bentuknya. */
export function flatten(msg) {
  const inner = [msg?.params, msg?.data, msg?.result].filter((x) => x && typeof x === 'object' && !Array.isArray(x));
  return Object.assign({}, ...inner, msg);
}
export function eventType(msg) {
  const f = flatten(msg);
  return String(msg?.type ?? msg?.event ?? msg?.method ?? f.msg ?? f.type ?? 'unknown');
}

/**
 * @param {{api:any, cfg:any, seconds?:number, asset?:string|null, out?:(s:string)=>void, WebSocketImpl?:any, url?:string, now?:()=>number}} o
 * @returns {Promise<object>} ringkasan per market
 */
export async function watchOrderBook({ api, cfg, seconds = 330, asset = null, out = console.log, WebSocketImpl = globalThis.WebSocket, url = GATEWAY_URL, now = () => Date.now() }) {
  if (!WebSocketImpl) throw new Error('WebSocket tidak tersedia di Node ini (butuh Node 22 atau lebih baru)');
  const { accepted } = await discoverMarkets(api, cfg);
  const markets = accepted
    .filter((a) => !asset || a.asset === asset)
    .map((a) => ({
      id: a.market.id,
      name: `${a.asset} ${durationLabel(a.durationSec)}`,
      endMs: a.window.endMs,
      outcomes: { [a.sides.up.engineId ?? 'out_0']: 'UP', [a.sides.down.engineId ?? 'out_1']: 'DOWN', Up: 'UP', Down: 'DOWN' },
      stats: { bba: 0, diffs: 0, trades: [], asksLate: [], snapshot: null },
    }));
  if (!markets.length) {
    out('Tidak ada market yang cocok untuk dipantau.');
    return {};
  }
  const byId = new Map(markets.map((m) => [m.id, m]));
  const left = (m) => Math.round((m.endMs - now()) / 1000);
  const clock = () => new Date(now()).toISOString().slice(11, 19);
  const rawShown = new Map();
  const showRaw = (type, msg) => {
    const n = rawShown.get(type) ?? 0;
    if (n >= 2) return;
    rawShown.set(type, n + 1);
    out(`   [contoh mentah ${type}] ${JSON.stringify(msg).slice(0, 500)}`);
  };

  out(`Memantau ${markets.length} market selama ${seconds} dtk lewat ${url}`);
  for (const m of markets) out(`- ${m.name} (tutup dalam ${left(m)} dtk) ${m.id}`);

  return new Promise((resolve) => {
    let nextId = 1;
    const pending = new Map(); // id -> {kind, market}
    const ws = new WebSocketImpl(url);
    const finish = () => {
      try {
        ws.close();
      } catch {
        /* abaikan */
      }
      clearInterval(statusTimer);
      out('\n== Ringkasan ==');
      const summary = {};
      for (const m of markets) {
        const late = m.stats.trades.filter((t) => t.left !== null && t.left <= 45 && t.left >= 0);
        summary[m.name] = { bestBidAsk: m.stats.bba, bookDiffs: m.stats.diffs, trades: m.stats.trades.length, tradesLast45s: late.length, asksSeenLast45s: m.stats.asksLate.length };
        out(
          `${m.name}: update harga ${m.stats.bba}x · perubahan book ${m.stats.diffs}x · transaksi ${m.stats.trades.length}x` +
            ` (45 dtk terakhir: ${late.length}x${late.length ? ' @ ' + late.map((t) => `${t.side ?? '?'} ${t.price ?? '?'}×${t.qty ?? '?'}`).join(', ') : ''})` +
            ` · ask terlihat di 45 dtk terakhir: ${m.stats.asksLate.length ? m.stats.asksLate.slice(0, 5).join(', ') : 'tidak ada'}`,
        );
      }
      resolve(summary);
    };
    const statusTimer = setInterval(() => {
      const t = markets.reduce((s, m) => s + m.stats.trades.length, 0);
      const b = markets.reduce((s, m) => s + m.stats.bba, 0);
      out(`${clock()} status: ${b} update harga, ${t} transaksi tercatat`);
    }, 30_000);
    setTimeout(finish, seconds * 1000);

    ws.onopen = () => {
      out(`${clock()} tersambung ke gateway`);
      markets.forEach((m, i) => {
        setTimeout(() => {
          const sid = nextId++;
          pending.set(sid, { kind: 'snapshot', market: m });
          ws.send(JSON.stringify({ id: sid, method: 'snapshot', params: { market_id: m.id } }));
          const uid = nextId++;
          pending.set(uid, { kind: 'subscribe', market: m });
          ws.send(JSON.stringify({ id: uid, method: 'subscribe', params: { market_id: m.id, best_bid_ask: true, snapshot_update: true, trade: true } }));
        }, i * 250); // dijarakkan agar tidak kena batas pesan gateway
      });
    };
    ws.onerror = (e) => out(`${clock()} error WebSocket: ${e?.message ?? e?.type ?? e}`);
    ws.onclose = (e) => out(`${clock()} koneksi ditutup (kode ${e?.code ?? '?'} ${e?.reason ?? ''})`);
    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(typeof event.data === 'string' ? event.data : String(event.data));
      } catch {
        return;
      }
      // Jawaban JSON-RPC
      if (msg.id !== undefined && pending.has(msg.id)) {
        const p = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) {
          out(`${clock()} ${p.kind} ${p.market.name} GAGAL: ${JSON.stringify(msg.error).slice(0, 200)}`);
          return;
        }
        if (p.kind === 'snapshot') {
          p.market.stats.snapshot = msg.result ?? null;
          out(`${clock()} snapshot ${p.market.name} (sisa ${left(p.market)} dtk): ${JSON.stringify(msg.result ?? null).slice(0, 700)}`);
        } else {
          out(`${clock()} berlangganan ${p.market.name}: ${JSON.stringify(msg.result ?? 'ok').slice(0, 120)}`);
        }
        return;
      }
      // Event dari gateway
      const type = eventType(msg);
      const f = flatten(msg);
      const m = byId.get(f.market_id ?? f.marketId ?? f.market);
      showRaw(type, msg);
      if (!m) return;
      const sisa = left(m);
      const outcome = m.outcomes[f.outcome ?? f.outcome_id ?? f.outcomeId] ?? f.outcome ?? '?';
      if (/best_bid_ask/.test(type)) {
        m.stats.bba++;
        const bid = pickNum(f, ['best_bid', 'bid', 'bid_price', 'bestBid']);
        const ask = pickNum(f, ['best_ask', 'ask', 'ask_price', 'bestAsk']);
        const askQty = pickNum(f, ['best_ask_qty', 'ask_qty', 'ask_size', 'ask_quantity', 'bestAskQty']);
        if (ask !== null && sisa <= 45 && sisa >= 0) m.stats.asksLate.push(`${outcome} ${ask}${askQty !== null ? '×' + askQty : ''} (sisa ${sisa}s)`);
        if (sisa <= 60 && sisa >= -5) out(`${clock()} ${m.name} sisa ${sisa}s | ${outcome} bid ${bid ?? '-'} / ask ${ask ?? '-'}${askQty !== null ? ' ×' + askQty : ''}`);
      } else if (/snapshot_update|diff|book/.test(type)) {
        m.stats.diffs++;
      } else if (/trade/.test(type)) {
        const t = {
          left: sisa,
          side: outcome,
          price: pickNum(f, ['price', 'px', 'trade_price', 'exec_price']),
          qty: pickNum(f, ['qty', 'quantity', 'size', 'amount']),
        };
        m.stats.trades.push(t);
        out(`${clock()} TRANSAKSI ${m.name} sisa ${sisa}s | ${t.side} @ ${t.price ?? '?'} × ${t.qty ?? '?'}`);
      } else if (/finish_market/.test(type)) {
        out(`${clock()} ${m.name} selesai (finish_market)`);
      }
    };
  });
}
