// Pemantau order book Unhedged secara LANGSUNG lewat WebSocket market gateway (hanya membaca, tidak membeli).
//
// Di 60 detik terakhir setiap round, setiap 5 detik ditampilkan PERBANDINGAN:
//   gateway (order book asli dari mesin pencocokan)  vs  REST (yang selama ini dibaca bot).
// Dengan ini terlihat: apakah ada penjual di detik-detik akhir, dan apakah bot (REST) melihatnya.
import { discoverMarkets, durationLabel, bookTop } from './markets.js';
import { GATEWAY_URL, MarketBook, parseTrade } from './gateway.js';

export { GATEWAY_URL };

/** Gabungkan isi pesan (level atas + params/data/result). */
export function flatten(msg) {
  const inner = [msg?.params, msg?.data, msg?.result].filter((x) => x && typeof x === 'object' && !Array.isArray(x));
  return Object.assign({}, ...inner, msg);
}
export function eventType(msg) {
  const f = flatten(msg);
  return String(msg?.type ?? msg?.event ?? msg?.method ?? f.msg ?? f.type ?? 'unknown');
}

const px = (l) => (l ? `${l.price.toFixed(2)}×${Math.round(l.qty)}${l.cross ? ' (silang)' : ''}` : '-');

/**
 * @param {{api:any, cfg:any, seconds?:number, asset?:string|null, out?:(s:string)=>void, WebSocketImpl?:any, url?:string, now?:()=>number, compareEveryMs?:number}} o
 * @returns {Promise<object>} ringkasan per market
 */
export async function watchOrderBook({ api, cfg, seconds = 330, asset = null, out = console.log, WebSocketImpl = globalThis.WebSocket, url = GATEWAY_URL, now = () => Date.now(), compareEveryMs = 5000 }) {
  if (!WebSocketImpl) throw new Error('WebSocket tidak tersedia di Node ini (butuh Node 22 atau lebih baru)');
  const { accepted } = await discoverMarkets(api, cfg);
  const markets = accepted
    .filter((a) => !asset || a.asset === asset)
    .map((a) => ({
      id: a.market.id,
      name: `${a.asset} ${durationLabel(a.durationSec)}`,
      endMs: a.window.endMs,
      sides: a.sides,
      upId: a.sides.up.engineId ?? 'out_0',
      downId: a.sides.down.engineId ?? 'out_1',
      book: new MarketBook(),
      stats: { bba: 0, diffs: 0, trades: [], gwLate: { UP: null, DOWN: null }, restLate: { UP: null, DOWN: null } },
    }));
  if (!markets.length) {
    out('Tidak ada market yang cocok untuk dipantau.');
    return {};
  }
  const byId = new Map(markets.map((m) => [m.id, m]));
  const left = (m) => Math.round((m.endMs - now()) / 1000);
  const clock = () => new Date(now()).toISOString().slice(11, 19);
  const nameOf = (m, outcome) => (outcome === m.upId ? 'UP' : outcome === m.downId ? 'DOWN' : outcome);
  const lower = (a, b) => (b === null ? a : a === null ? b : Math.min(a, b));

  out(`Memantau ${markets.length} market selama ${seconds} dtk lewat ${url}`);
  for (const m of markets) out(`- ${m.name} (tutup dalam ${left(m)} dtk)`);

  /** Bandingkan gateway vs REST untuk market di 60 detik terakhir. */
  async function compare() {
    for (const m of markets) {
      const sisa = left(m);
      if (sisa > 60 || sisa < 0) continue;
      const gUp = m.book.effectiveAsk(m.upId, m.downId);
      const gDown = m.book.effectiveAsk(m.downId, m.upId);
      let rest = '-';
      try {
        const r = await api.market(m.id);
        const mk = r?.market ?? r;
        const top = bookTop(mk, m.sides);
        rest = `UP ${top.up.bestAsk ?? '-'} · DOWN ${top.down.bestAsk ?? '-'}`;
        if (sisa <= 45) {
          m.stats.restLate.UP = lower(m.stats.restLate.UP, top.up.bestAsk);
          m.stats.restLate.DOWN = lower(m.stats.restLate.DOWN, top.down.bestAsk);
        }
      } catch (e) {
        rest = `gagal (${e.message.slice(0, 40)})`;
      }
      if (sisa <= 45) {
        m.stats.gwLate.UP = lower(m.stats.gwLate.UP, gUp?.price ?? null);
        m.stats.gwLate.DOWN = lower(m.stats.gwLate.DOWN, gDown?.price ?? null);
      }
      out(
        `${clock()} ${m.name} sisa ${sisa}s | GATEWAY beli UP ${px(gUp)} · DOWN ${px(gDown)}` +
          ` | ask langsung UP [${m.book.asks(m.upId).map(px).join(' ') || '-'}] DOWN [${m.book.asks(m.downId).map(px).join(' ') || '-'}]` +
          ` | REST (dibaca bot) ${rest}`,
      );
    }
  }

  return new Promise((resolve) => {
    let nextId = 1;
    const pending = new Map();
    const ws = new WebSocketImpl(url);
    let busy = false;
    const cmpTimer = setInterval(async () => {
      if (busy) return;
      busy = true;
      try {
        await compare();
      } finally {
        busy = false;
      }
    }, compareEveryMs);
    const statusTimer = setInterval(() => {
      const t = markets.reduce((s, m) => s + m.stats.trades.length, 0);
      out(`${clock()} status: ${markets.reduce((s, m) => s + m.stats.diffs, 0)} perubahan book, ${t} transaksi`);
    }, 30_000);
    const finish = () => {
      clearInterval(cmpTimer);
      clearInterval(statusTimer);
      try {
        ws.close();
      } catch {
        /* abaikan */
      }
      out('\n== Ringkasan ==');
      const summary = {};
      for (const m of markets) {
        const late = m.stats.trades.filter((t) => t.left !== null && t.left <= 45 && t.left >= 0);
        summary[m.name] = {
          bookDiffs: m.stats.diffs,
          trades: m.stats.trades.length,
          tradesLast45s: late.length,
          gatewayCheapestLast45s: m.stats.gwLate,
          restCheapestLast45s: m.stats.restLate,
        };
        out(
          `${m.name}: transaksi ${m.stats.trades.length}x (45 dtk terakhir: ${late.length}x${late.length ? ' → ' + late.map((t) => t.text).join(', ') : ''})` +
            ` | harga beli termurah 45 dtk terakhir: GATEWAY UP ${m.stats.gwLate.UP ?? '-'} / DOWN ${m.stats.gwLate.DOWN ?? '-'}` +
            ` · REST UP ${m.stats.restLate.UP ?? '-'} / DOWN ${m.stats.restLate.DOWN ?? '-'}`,
        );
      }
      resolve(summary);
    };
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
        }, i * 250);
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
      if (msg.id !== undefined && pending.has(msg.id)) {
        const p = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) {
          out(`${clock()} ${p.kind} ${p.market.name} GAGAL: ${JSON.stringify(msg.error).slice(0, 200)}`);
          return;
        }
        if (p.kind === 'snapshot') {
          const m = p.market;
          m.book.loadSnapshot(msg.result, now());
          out(
            `${clock()} snapshot ${m.name} (sisa ${left(m)}s): ask UP [${m.book.asks(m.upId).map(px).join(' ') || '-'}]` +
              ` DOWN [${m.book.asks(m.downId).map(px).join(' ') || '-'}] | beli efektif UP ${px(m.book.effectiveAsk(m.upId, m.downId))} DOWN ${px(m.book.effectiveAsk(m.downId, m.upId))}`,
          );
        }
        return;
      }
      const type = eventType(msg);
      const m = byId.get(msg.market_id);
      if (!m) return;
      const sisa = left(m);
      if (type === 'snapshot_update') {
        if (m.book.applyUpdate(msg, now())) m.stats.diffs++;
      } else if (type === 'best_bid_ask') {
        m.stats.bba++;
      } else if (type === 'trade') {
        const t = parseTrade(msg);
        const legs = t.legs.map((l) => `${nameOf(m, l.outcome)} ${l.price ?? '?'}`).join(' + ');
        const who = t.takerSide === 'ask' ? 'penjual menjual ke order beli' : t.takerSide === 'bid' ? 'pembeli mengambil penjual' : t.takerSide ?? '?';
        const text = `${legs} × ${t.qty ?? '?'} (${who})`;
        m.stats.trades.push({ left: sisa, text });
        out(`${clock()} TRANSAKSI ${m.name} sisa ${sisa}s | ${text}`);
      } else if (type === 'finish_market') {
        out(`${clock()} ${m.name} selesai`);
      }
    };
  });
}
