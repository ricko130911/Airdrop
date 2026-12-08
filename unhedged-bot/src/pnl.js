// PNL: untung/rugi RESMI semua akun dari riwayat posisi Unhedged (= halaman Riwayat Pasar), per periode.
// Hanya membaca. Dipisah: posisi di market yang dikirimi order oleh bot vs "di luar bot".

const DAY = 86_400_000;

export function periods(nowMs) {
  const d = new Date(nowMs);
  return [
    { key: 'today', label: 'Hari ini ', sinceMs: Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) },
    { key: 'h24', label: '24 jam   ', sinceMs: nowMs - DAY },
    { key: 'd7', label: '7 hari   ', sinceMs: nowMs - 7 * DAY },
    { key: 'month', label: 'Bulan ini', sinceMs: Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1) },
  ];
}

/** Ringkas posisi resmi (Map dari officialHistory) per periode; botMarkets = market yang pernah dikirimi order bot. */
export function summarizePnl(official, { nowMs, botMarkets = new Set() }) {
  const out = {};
  for (const p of periods(nowMs)) out[p.key] = { n: 0, wins: 0, pnl: 0, cost: 0, outN: 0, outPnl: 0 };
  for (const o of official.values()) {
    const at = o.at ?? nowMs;
    for (const p of periods(nowMs)) {
      if (at < p.sinceMs) continue;
      const s = out[p.key];
      s.n++;
      if (o.pnl > 0) s.wins++;
      s.pnl += o.pnl;
      s.cost += o.cost;
      if (!botMarkets.has(o.marketId)) {
        s.outN++;
        s.outPnl += o.pnl;
      }
    }
  }
  return out;
}

const usd = (x) => `${x < -0.005 ? '-' : '+'}$${Math.abs(x).toFixed(2)}`;
const wib = (ms) => {
  const s = new Date(ms + 7 * 3600_000).toISOString();
  return `${s.slice(8, 10)}/${s.slice(5, 7)} ${s.slice(11, 16)} WIB`;
};

function line(label, s) {
  if (!s.n) return `  ${label}: belum ada market selesai`;
  const pct = Math.round((s.wins / s.n) * 100);
  const roi = s.cost > 0 ? ` · ROI ${((s.pnl / s.cost) * 100).toFixed(1)}%` : '';
  const split = s.outN ? ` · bot ${usd(s.pnl - s.outPnl)} · di luar bot ${usd(s.outPnl)} (${s.outN})` : '';
  return `  ${label}: ${usd(s.pnl).padStart(8)}  (${s.n} market, menang ${s.wins} = ${pct}%, modal $${s.cost.toFixed(2)}${roi})${split}`;
}

export function formatPnl(rows, nowMs = Date.now()) {
  const L = [`PNL SEMUA AKUN · angka resmi Unhedged (Riwayat Pasar) · ${wib(nowMs)}`, '"Hari ini" mulai 07:00 WIB · "di luar bot" = market yang tidak pernah dikirimi order oleh bot'];
  const total = {};
  for (const p of periods(nowMs)) total[p.key] = { n: 0, wins: 0, pnl: 0, cost: 0, outN: 0, outPnl: 0 };
  let saldo = 0;
  let saldoKnown = false;
  for (const r of rows) {
    L.push('');
    if (r.error) {
      L.push(`${r.name}: tidak bisa dibaca (${r.error})`);
      continue;
    }
    if (Number.isFinite(r.available)) {
      saldo += r.available;
      saldoKnown = true;
    }
    const locked = Number.isFinite(r.total) && Number.isFinite(r.available) && r.total - r.available > 0.005 ? ` (+$${(r.total - r.available).toFixed(2)} di posisi terbuka)` : '';
    L.push(`${r.name} · saldo ${Number.isFinite(r.available) ? '$' + r.available.toFixed(2) : '-'}${locked}`);
    for (const p of periods(nowMs)) {
      L.push(line(p.label, r.sum[p.key]));
      for (const k of Object.keys(total[p.key])) total[p.key][k] += r.sum[p.key][k];
    }
  }
  L.push('', `SEMUA AKUN · saldo ${saldoKnown ? '$' + saldo.toFixed(2) : '-'}`);
  for (const p of periods(nowMs)) L.push(line(p.label, total[p.key]));
  return L.join('\n');
}
