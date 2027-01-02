// Dashboard gabungan semua akun (bergerak). Hanya MENAMPILKAN data dari /api/stream (atau /api/state):
// tidak ada tombol kontrol. Elemen dibuat sekali lalu diperbarui di tempat, sehingga angka bisa bergerak
// (tween), kartu baru muncul dengan animasi, dan grafik hanya digambar ulang bila datanya berubah.
const $ = (s) => document.querySelector(s);
const SVGNS = 'http://www.w3.org/2000/svg';
const REDUCE = matchMedia('(prefers-reduced-motion: reduce)').matches;
const ICON = { sniper: '🎯', 'sniper-probe': '🎯', opener: '🟦', late: '⏱️', cheap: '🔻' };
const STRAT = { sniper: 'sniper', 'sniper-probe': 'probe', opener: 'pembuka', late: 'akhir', cheap: 'berbalik murah', manual: 'manual' };
const SNIPE_SEC = 45; // jendela tembak sniper (sisa detik)
const ACC_COLORS = 4;
const accColor = (i) => (i < ACC_COLORS ? `var(--acc-${i + 1})` : 'var(--acc-x)');

let data = null;
let offset = 0; // jam server - jam browser
let range = 'today';
let firstRender = true;
let newestResult = 0; // hasil terbaru yang sudah pernah tampil (notifikasi hanya untuk yang lebih baru)
const nowS = () => Date.now() + offset;

// ------------------------------------------------------------------ util
function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') n.className = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) n.append(k instanceof Node ? k : String(k));
  return n;
}
function svg(tag, attrs = {}) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) n.setAttribute(k, v);
  return n;
}
const isNum = (x) => typeof x === 'number' && Number.isFinite(x);
const r2 = (x) => Math.round(x * 100) / 100;
const money = (x, sign = false) => {
  if (!isNum(x)) return '—';
  const s = sign ? (x > 0.004 ? '+' : x < -0.004 ? '−' : '') : x < 0 ? '−' : '';
  return `${s}$${Math.abs(x).toFixed(2)}`;
};
const tone = (x) => (x > 0.004 ? 'val-pos' : x < -0.004 ? 'val-neg' : '');
const pct = (a, b) => (b ? `${Math.round((a / b) * 100)}%` : '—');
const wib = (ms, sec = false) => new Date(ms + 7 * 3600_000).toISOString().slice(11, sec ? 19 : 16);
const dur = (s) => (!s || s === 300 ? '5m' : s >= 3600 ? `${s / 3600}j` : `${Math.round(s / 60)}m`);
const qty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : Number(q).toFixed(2));
// Desimal harga: >= 1000 (BTC, ETH) 2 angka · 1-1000 (SOL) 3 angka · < 1 (CC) 5 angka
const priceDigits = (x) => (Math.abs(x) >= 1000 ? 2 : Math.abs(x) >= 1 ? 3 : 5);
const fmtPrice = (x) => (isNum(x) ? '$' + x.toLocaleString('en-US', { minimumFractionDigits: priceDigits(x), maximumFractionDigits: priceDigits(x) }) : '—');
const uptime = (ms) => {
  const m = Math.floor(ms / 60_000);
  return m < 60 ? `${m} mnt` : m < 1440 ? `${Math.floor(m / 60)}j ${m % 60}m` : `${Math.floor(m / 1440)}h ${Math.floor((m % 1440) / 60)}j`;
};
const ago = (ms) => {
  const m = Math.round((nowS() - ms) / 60_000);
  return m < 1 ? 'baru saja' : m < 60 ? `${m} mnt lalu` : `${Math.round(m / 60)} jam lalu`;
};
const dayStart = (ms) => Math.floor(ms / 86_400_000) * 86_400_000; // 00:00 UTC = 07:00 WIB
const dot = (color) => el('i', { class: 'dotc', style: `background:${color}` });
function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}
function setTone(node, x) {
  node.classList.remove('val-pos', 'val-neg');
  if (tone(x)) node.classList.add(tone(x));
}

/** Angka bergerak dari nilai lama ke nilai baru (+ kilatan hijau/merah). */
const tweens = new WeakMap();
function animateNumber(node, to, fmt, { flash = true, toneOf = null } = {}) {
  const from = Number(node.dataset.v);
  if (toneOf !== null) setTone(node, toneOf === true ? to : toneOf);
  if (!isNum(to)) {
    delete node.dataset.v;
    tweens.delete(node);
    setText(node, fmt(to));
    return;
  }
  node.dataset.v = String(to);
  if (!isNum(from) || REDUCE || Math.abs(from - to) < 1e-9) {
    tweens.delete(node);
    setText(node, fmt(to));
    return;
  }
  if (flash) {
    node.classList.remove('flash-up', 'flash-down');
    void node.offsetWidth; // ulangi animasi
    node.classList.add(to > from ? 'flash-up' : 'flash-down');
  }
  const t0 = performance.now();
  const id = {};
  tweens.set(node, id);
  const step = (t) => {
    if (tweens.get(node) !== id) return;
    const k = Math.min(1, (t - t0) / 900);
    const e = 1 - (1 - k) ** 3;
    node.textContent = fmt(from + (to - from) * e);
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// ------------------------------------------------------------------ tooltip
const tip = $('#tip');
function showTip(nodes, x, y) {
  tip.replaceChildren(...nodes);
  tip.hidden = false;
  const w = tip.offsetWidth;
  const h = tip.offsetHeight;
  let left = x + 16;
  let top = y + 16;
  if (left + w > innerWidth - 8) left = x - w - 16;
  if (top + h > innerHeight - 8) top = y - h - 16;
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.max(8, top)}px`;
}
const hideTip = () => (tip.hidden = true);

// ------------------------------------------------------------------ grafik garis
function niceTicks(min, max, count = 4) {
  const span = max - min;
  if (!(span > 0)) return [min];
  const raw = span / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const e = raw / mag;
  const step = (e >= 7.5 ? 10 : e >= 3.5 ? 5 : e >= 1.5 ? 2 : 1) * mag;
  const out = [];
  for (let v = Math.ceil(min / step) * step; v <= max + 1e-9; v += step) out.push(Number(v.toFixed(10)));
  return out;
}
function timeTicks(x0, x1, width) {
  const steps = [5, 10, 15, 30, 60, 120, 180, 360, 720].map((m) => m * 60_000);
  const maxN = Math.max(2, Math.floor(width / 80));
  const step = steps.find((s) => (x1 - x0) / s <= maxN) ?? 1440 * 60_000;
  const out = [];
  for (let t = Math.ceil(x0 / step) * step; t <= x1; t += step) out.push(t);
  return out;
}
/** Nilai deret pada waktu t (titik terakhir <= t). */
function valueAt(points, t) {
  let v = null;
  for (const p of points) {
    if (p[0] > t) break;
    v = p[1];
  }
  return v ?? points[0]?.[1] ?? null;
}
let gradId = 0;

/**
 * Grafik garis SVG dengan crosshair + tooltip. series: [{name, color, points:[[t,v]], cls?}].
 * Garis "digambar" saat pertama kali muncul (animate). Satu sumbu Y saja.
 */
function lineChart(host, o) {
  const { series, spark = false, zero = false, fmtY = (v) => String(v), fmtX = (t) => `${wib(t)} WIB`, labels = false, animate = false, area = false, live = false, snap = false, label = 'Grafik garis' } = o;
  const W = Math.max(120, host.clientWidth || 300);
  const H = Math.max(40, host.clientHeight || (spark ? 56 : 260));
  const m = spark ? { l: 2, r: live ? 9 : 3, t: 7, b: 7 } : { l: 54, r: labels ? 104 : 14, t: 14, b: 26 };
  const all = series.flatMap((s) => s.points);
  host.replaceChildren();
  if (!all.length) return;
  let x0 = o.xMin ?? Math.min(...all.map((p) => p[0]));
  let x1 = o.xMax ?? Math.max(...all.map((p) => p[0]));
  if (x1 <= x0) x1 = x0 + 60_000;
  let y0 = Math.min(...all.map((p) => p[1]));
  let y1 = Math.max(...all.map((p) => p[1]));
  if (zero) {
    y0 = Math.min(y0, 0);
    y1 = Math.max(y1, 0);
  }
  if (y1 - y0 < 1e-9) {
    const d = Math.abs(y1) * 0.002 || 1;
    y0 -= d;
    y1 += d;
  }
  const pad = (y1 - y0) * 0.1;
  y0 -= pad;
  y1 += pad;
  const pw = W - m.l - m.r;
  const ph = H - m.t - m.b;
  const X = (t) => m.l + ((t - x0) / (x1 - x0)) * pw;
  const Y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * ph;
  const root = svg('svg', { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img', 'aria-label': label });

  if (!spark) {
    for (const v of niceTicks(y0, y1, 4)) {
      root.append(svg('line', { class: 'grid-line', x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }));
      const t = svg('text', { class: 'axis-text', x: m.l - 8, y: Y(v) + 4, 'text-anchor': 'end' });
      t.textContent = fmtY(v);
      root.append(t);
    }
    for (const t of timeTicks(x0, x1, pw)) {
      const tx = svg('text', { class: 'axis-text', x: X(t), y: H - 6, 'text-anchor': 'middle' });
      tx.textContent = wib(t);
      root.append(tx);
    }
  }
  if (zero && y0 < 0 && y1 > 0) root.append(svg('line', { class: 'zero-line', x1: m.l, x2: W - m.r, y1: Y(0), y2: Y(0) }));

  const paths = [];
  const ends = [];
  for (const s of series) {
    if (!s.points.length) continue;
    const d = s.points.map((p, i) => `${i ? 'L' : 'M'}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join('');
    if (area) {
      const id = `g${++gradId}`;
      const defs = svg('defs');
      const g = svg('linearGradient', { id, x1: 0, x2: 0, y1: 0, y2: 1 });
      g.append(svg('stop', { offset: '0%', style: `stop-color:${s.color};stop-opacity:0.28` }), svg('stop', { offset: '100%', style: `stop-color:${s.color};stop-opacity:0` }));
      defs.append(g);
      const last = s.points.at(-1);
      root.append(defs, svg('path', { d: `${d}L${X(last[0]).toFixed(1)},${H - m.b}L${X(s.points[0][0]).toFixed(1)},${H - m.b}Z`, fill: `url(#${id})`, stroke: 'none' }));
    }
    const p = svg('path', { d, class: `series ${s.cls ?? ''}`, style: `stroke:${s.color}${spark ? ';stroke-width:1.75' : ''}` });
    root.append(p);
    paths.push(p);
    const last = s.points.at(-1);
    ends.push({ s, x: X(last[0]), y: Y(last[1]), v: last[1] });
  }
  for (const e of ends) {
    if (live) root.append(svg('circle', { class: 'halo', cx: e.x, cy: e.y, r: 3.5, style: `stroke:${e.s.color}` }));
    root.append(svg('circle', { class: 'end-dot', cx: e.x, cy: e.y, r: spark ? 3 : 4, style: `fill:${e.s.color}` }));
  }
  if (labels) {
    // Label langsung di ujung garis; digeser agar tidak bertumpuk
    const ls = ends.map((e) => ({ ...e, ly: e.y })).sort((a, b) => a.ly - b.ly);
    const gap = 15;
    for (let i = 1; i < ls.length; i++) if (ls[i].ly - ls[i - 1].ly < gap) ls[i].ly = ls[i - 1].ly + gap;
    const over = ls.length ? ls.at(-1).ly - (H - m.b) : 0;
    if (over > 0) for (const l of ls) l.ly -= over;
    for (let i = ls.length - 2; i >= 0; i--) if (ls[i + 1].ly - ls[i].ly < gap) ls[i].ly = ls[i + 1].ly - gap;
    for (const l of ls) {
      const t = svg('text', { class: 'end-label', x: l.x + 9, y: l.ly + 4 });
      const nm = svg('tspan');
      nm.textContent = l.s.name;
      const v = svg('tspan', { class: 'v', dx: 5 });
      v.textContent = fmtY(l.v);
      t.append(nm, v);
      root.append(t);
    }
  }

  // Lapisan hover: crosshair + titik + tooltip
  const cross = svg('line', { class: 'crosshair', y1: m.t, y2: H - m.b, visibility: 'hidden' });
  const dots = svg('g', { visibility: 'hidden' });
  const hit = svg('rect', { x: m.l, y: 0, width: Math.max(1, pw), height: H, fill: 'transparent' });
  root.append(cross, dots, hit);
  const move = (ev) => {
    host._hover = { clientX: ev.clientX, clientY: ev.clientY };
    const r = root.getBoundingClientRect();
    const px = ((ev.clientX - r.left) * W) / r.width;
    let t = x0 + ((px - m.l) / pw) * (x1 - x0);
    t = Math.min(x1, Math.max(x0, t));
    if (snap) {
      const pts = series[0].points;
      let best = pts[0];
      for (const p of pts) if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
      t = best[0];
    }
    const rows = series.filter((s) => s.points.length).map((s) => ({ s, v: valueAt(s.points, t) }));
    cross.setAttribute('x1', X(t));
    cross.setAttribute('x2', X(t));
    cross.setAttribute('visibility', 'visible');
    dots.replaceChildren(...rows.filter((r) => isNum(r.v)).map((r) => svg('circle', { class: 'hover-dot', cx: X(t), cy: Y(r.v), r: 4, style: `fill:${r.s.color}` })));
    dots.setAttribute('visibility', 'visible');
    const sorted = rows.length > 1 ? [...rows].sort((a, b) => b.v - a.v) : rows;
    showTip(
      [
        el('div', { class: 'tt-t' }, fmtX(t)),
        ...sorted.map((r) => el('div', { class: 'tt-row' }, el('span', {}, rows.length > 1 ? dot(r.s.color) : null, rows.length > 1 ? r.s.name : ''), el('b', {}, fmtY(r.v)))),
      ],
      ev.clientX,
      ev.clientY,
    );
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => {
    host._hover = null;
    cross.setAttribute('visibility', 'hidden');
    dots.setAttribute('visibility', 'hidden');
    hideTip();
  });
  host.append(root);
  if (animate && !REDUCE) {
    for (const p of paths) {
      p.style.setProperty('--len', String(Math.ceil(p.getTotalLength())));
      p.classList.add('draw');
    }
  }
  if (host._hover && host.matches(':hover')) move(host._hover);
  return root;
}

/** Gambar ulang grafik hanya bila datanya berubah (atau ukuran layar berubah). */
function chartOnce(host, sig, draw) {
  if (host._sig === sig) return;
  const firstDraw = host._sig === undefined;
  host._sig = sig;
  draw(firstDraw);
}
let resizeT = null;
addEventListener('resize', () => {
  clearTimeout(resizeT);
  resizeT = setTimeout(() => {
    for (const c of document.querySelectorAll('.chart')) c._sig = `${c._sig}|r`;
    if (data) render(data, { resize: true });
  }, 200);
});

// ------------------------------------------------------------------ kurva PnL
function curveSeries(d, key) {
  const now = d.now;
  const start = key === 'today' ? dayStart(now) : now - 24 * 3600_000;
  const series = d.accounts.map((a, i) => {
    // Akun offline tanpa riwayat: tidak digambar (bukan garis datar $0 yang menyesatkan)
    if (!a.ok && !a.curve?.length) return { name: `${a.name} (offline)`, color: accColor(i), points: [], n: 0, pnl: NaN };
    let c = 0;
    let n = 0;
    const pts = [[start, 0]];
    for (const [t, p] of a.curve ?? []) {
      if (t < start) continue;
      c += p;
      n++;
      pts.push([t, r2(c)]);
    }
    pts.push([now, r2(c)]);
    return { name: a.name, color: accColor(i), points: pts, n, pnl: c };
  });
  const trades = d.accounts.flatMap((a) => (a.curve ?? []).filter(([t]) => t >= start)).sort((a, b) => a[0] - b[0]);
  let c = 0;
  const total = { name: 'Semua', color: 'var(--text-secondary)', cls: 'total', points: [[start, 0], ...trades.map(([t, p]) => [t, r2((c += p))]), [now, 0]], n: trades.length, pnl: 0 };
  total.points.at(-1)[1] = r2(c);
  total.pnl = c;
  return { start, now, series, total };
}

function renderCurve(d) {
  const { start, now, series, total } = curveSeries(d, range);
  const host = $('#curveChart');
  const sig = `${range}|${Math.floor(now / 60_000)}|${series.map((s) => `${s.name}:${s.n}:${r2(s.pnl)}`).join(',')}|${host.clientWidth}`;
  chartOnce(host, sig, (firstDraw) => {
    lineChart(host, { series: [total, ...series], zero: true, labels: true, animate: firstDraw || host._range !== range, live: true, xMin: start, xMax: now, fmtY: (v) => money(v, true), label: 'Kurva PnL kumulatif per akun' });
    host._range = range;
  });
  const legend = $('#curveLegend');
  const want = [total, ...series].map((s) => s.name).join('|');
  if (legend._k !== want) {
    legend._k = want;
    legend.replaceChildren(
      ...[total, ...series].map((s) => el('span', {}, el('i', { class: 'sw', style: `background:${s.color};height:3px;width:16px;border-radius:2px` }), s.name)),
      el('span', { class: 'legend-note' }, 'garis = untung/rugi kumulatif'),
    );
  }
  const table = $('#curveTable');
  table.replaceChildren(
    el('thead', {}, el('tr', {}, el('th', {}, 'Akun'), el('th', { class: 'num' }, 'Posisi'), el('th', { class: 'num' }, range === 'today' ? 'PnL hari ini' : 'PnL 24 jam'))),
    el('tbody', {}, [...series, total].map((s) => el('tr', {}, el('td', {}, s.name), el('td', { class: 'num' }, isNum(s.pnl) ? String(s.n) : '—'), el('td', { class: `num ${tone(s.pnl)}` }, money(s.pnl, true))))),
  );
}
for (const b of document.querySelectorAll('.seg-btn')) {
  b.addEventListener('click', () => {
    range = b.dataset.range;
    for (const x of document.querySelectorAll('.seg-btn')) {
      x.classList.toggle('is-on', x === b);
      x.setAttribute('aria-pressed', String(x === b));
    }
    if (data) renderCurve(data);
  });
}

// ------------------------------------------------------------------ pita harga & kartu harga
const tape = $('#tape');
function tapeItems(d) {
  const items = Object.entries(d.prices ?? {}).map(([a, p]) => ({ key: `p-${a}`, label: a, value: p.spot, fmt: fmtPrice, change: p.change, series: p.series }));
  items.push({ key: 'today', label: 'HARI INI', value: d.totals.todayPnl, fmt: (v) => money(v, true), tone: true });
  d.accounts.forEach((a, i) => items.push({ key: `a-${a.name}`, label: a.name, value: a.today?.botPnl ?? 0, fmt: (v) => money(v, true), tone: true, color: accColor(i) }));
  return items;
}
function sparkPath(series, w = 64, h = 20) {
  if (!series?.length) return '';
  const ys = series.map((p) => p[1]);
  const lo = Math.min(...ys);
  const hi = Math.max(...ys);
  const t0 = series[0][0];
  const t1 = series.at(-1)[0] || t0 + 1;
  return series.map((p, i) => `${i ? 'L' : 'M'}${(((p[0] - t0) / (t1 - t0 || 1)) * (w - 2) + 1).toFixed(1)},${(h - 2 - ((p[1] - lo) / (hi - lo || 1)) * (h - 4)).toFixed(1)}`).join('');
}
function renderTape(d) {
  const items = tapeItems(d);
  const keys = items.map((i) => i.key).join('|');
  if (tape._keys !== keys) {
    tape._keys = keys;
    const make = (it, dup) => {
      const n = el('span', { class: `tape-item${dup ? ' dup' : ''}`, 'data-key': it.key, 'aria-hidden': dup ? 'true' : null }, it.color ? dot(it.color) : null, el('b', {}, it.label), el('span', { class: 'px' }, '—'));
      if ('change' in it) {
        n.append(el('span', { class: 'chg' }, ''));
        const s = svg('svg', { viewBox: '0 0 64 20', 'aria-hidden': 'true' });
        s.append(svg('path', { d: '', fill: 'none', 'stroke-width': 1.5, style: 'stroke:var(--gold-2)' }));
        n.append(s);
      }
      return n;
    };
    // Isi diulang agar pita selalu penuh lalu digandakan untuk putaran tanpa jeda
    const reps = Math.max(1, Math.ceil(12 / items.length));
    const half = [];
    for (let r = 0; r < reps; r++) for (const it of items) half.push(make(it, r > 0));
    tape.replaceChildren(...half, ...half.map((n) => make(items.find((i) => i.key === n.dataset.key), true)));
    requestAnimationFrame(() => (tape.style.animationDuration = `${Math.max(25, tape.scrollWidth / 2 / 55)}s`));
  }
  for (const it of items) {
    for (const n of tape.querySelectorAll(`[data-key="${CSS.escape(it.key)}"]`)) {
      animateNumber(n.querySelector('.px'), it.value, it.fmt, { flash: false, toneOf: it.tone ? true : null });
      const c = n.querySelector('.chg');
      if (c) {
        setText(c, isNum(it.change) ? `${Math.abs(it.change * 100).toFixed(2)}%` : '');
        c.className = `chg ${isNum(it.change) ? (it.change >= 0 ? 'pos val-pos' : 'neg val-neg') : ''}`;
        n.querySelector('path').setAttribute('d', sparkPath(it.series));
      }
    }
  }
}

const priceCards = new Map();
function renderPrices(d) {
  const root = $('#prices');
  const entries = Object.entries(d.prices ?? {});
  if (!entries.length) {
    if (!root.querySelector('.empty')) root.replaceChildren(el('div', { class: 'empty' }, 'Menunggu data harga dari bot…'));
    priceCards.clear();
    return;
  }
  if (root.querySelector('.empty')) root.replaceChildren();
  for (const [asset, p] of entries) {
    let c = priceCards.get(asset);
    if (!c) {
      c = { node: el('div', { class: 'price' }), val: el('div', { class: 'price-val' }, '—'), chg: el('span', { class: 'chg' }), chart: el('div', { class: 'chart' }) };
      c.node.append(el('div', { class: 'price-top' }, el('b', {}, asset), c.chg), c.val, c.chart);
      priceCards.set(asset, c);
      root.append(c.node);
    }
    animateNumber(c.val, p.spot, fmtPrice);
    setText(c.chg, isNum(p.change) ? `${Math.abs(p.change * 100).toFixed(2)}% 1j` : '');
    c.chg.className = `chg ${isNum(p.change) ? (p.change >= 0 ? 'pos val-pos' : 'neg val-neg') : ''}`;
    const series = p.series?.length ? p.series : [[d.now, p.spot]];
    chartOnce(c.chart, `${series.length}|${series.at(-1)[0]}|${p.spot}|${c.chart.clientWidth}`, (firstDraw) =>
      lineChart(c.chart, { series: [{ name: asset, color: 'var(--gold-2)', points: series }], spark: true, area: true, live: true, snap: true, animate: firstDraw, fmtY: fmtPrice, label: `Harga ${asset} 1 jam` }),
    );
  }
}

// ------------------------------------------------------------------ KPI
function statusOf(a) {
  if (!a.ok) return ['bad', 'OFFLINE'];
  if (a.halted) return ['bad', 'BERHENTI'];
  if (a.maintenance) return ['warn', 'MAINTENANCE'];
  if (a.paused) return ['warn', 'DIJEDA'];
  if (a.gateway && !a.gateway.connected) return ['warn', `${a.mode} · BOOK PUTUS`];
  return ['ok', a.mode ?? 'AKTIF'];
}

function renderKpis(d) {
  const t = d.totals;
  animateNumber($('#kToday'), t.todayPnl, (v) => money(v, true), { toneOf: true });
  setText($('#kTodayFoot'), t.todayN ? `${t.todayN} posisi · menang ${t.todayW} (${pct(t.todayW, t.todayN)})` : 'belum ada posisi hari ini');
  $('#kWinBar').style.width = t.todayN ? `${(t.todayW / t.todayN) * 100}%` : '0%';
  if (t.officialKnown) {
    animateNumber($('#kOfficial'), t.officialPnl, (v) => money(v, true), { toneOf: true });
    const out = t.officialPnl - t.todayPnl;
    setText($('#kOfficialFoot'), `${t.officialN} market${Math.abs(out) >= 0.01 ? ` · di luar bot ${money(out, true)}` : ''}`);
  } else {
    animateNumber($('#kOfficial'), NaN, () => '—');
    setText($('#kOfficialFoot'), 'menunggu data resmi');
  }
  animateNumber($('#kTotal'), t.pnl, (v) => money(v, true), { toneOf: true });
  setText($('#kTotalFoot'), t.n ? `menang ${t.w}/${t.n} (${pct(t.w, t.n)})` : 'belum ada posisi');
  animateNumber($('#kBal'), t.balanceKnown ? t.balance : NaN, (v) => money(v));
  setText($('#kBalFoot'), `${d.accounts.length} akun · ${t.online} online`);
  const open = d.rounds.reduce((n, r) => n + Object.values(r.cells).filter((c) => c.hasPosition).length, 0);
  animateNumber($('#kOpen'), open, (v) => String(Math.round(v)), { flash: true });
  setText($('#kOpenFoot'), `${money(t.exposure)} dipertaruhkan${isNum(t.maxExposure) ? ` · batas ${money(t.maxExposure)}` : ''}`);
  $('#kExpBar').style.width = isNum(t.maxExposure) && t.maxExposure > 0 ? `${Math.min(100, (t.exposure / t.maxExposure) * 100)}%` : '0%';

  // Kontribusi per akun hari ini
  const root = $('#contrib');
  const max = Math.max(0.01, ...d.accounts.map((a) => Math.abs(a.today?.botPnl ?? 0)));
  const want = d.accounts.map((a) => a.name).join('|');
  if (root._k !== want) {
    root._k = want;
    root.replaceChildren(...d.accounts.map((a, i) => el('li', { 'data-acc': a.name }, el('span', { class: 'nm' }, dot(accColor(i)), a.name), el('span', { class: 'bar' }, el('span', { style: `background:${accColor(i)}` })), el('span', { class: 'v' }, '—'))));
  }
  d.accounts.forEach((a, i) => {
    const li = root.children[i];
    const v = a.today?.botPnl ?? 0;
    li.querySelector('.bar span').style.width = `${(Math.abs(v) / max) * 100}%`;
    animateNumber(li.querySelector('.v'), v, (x) => money(x, true), { toneOf: true });
  });

  const pill = $('#onlinePill');
  const all = t.online === d.accounts.length;
  pill.className = `pill ${all ? 'ok' : t.online ? 'warn' : 'bad'}`;
  setText($('#onlineText'), `${t.online}/${d.accounts.length} akun online`);
  const pings = d.accounts.map((a) => a.pingMs).filter(isNum);
  $('#pingPill').hidden = !pings.length;
  if (pings.length) setText($('#pingText'), `${Math.round(pings.reduce((x, y) => x + y, 0) / pings.length)} ms ke Unhedged`);
}

// ------------------------------------------------------------------ kartu akun
const accCards = new Map();
const RING_C = 2 * Math.PI * 15;
function buildAccCard(a, i) {
  const c = accColor(i);
  const q = (k, v, s) => el('div', {}, el('div', { class: 'k' }, k), el('div', { class: 'v', 'data-f': v }, '—'), el('div', { class: 'd', 'data-f': s }, ''));
  const ring = el('div', { class: 'ring-win', role: 'img' });
  const s = svg('svg', { viewBox: '0 0 36 36', 'aria-hidden': 'true' });
  s.append(svg('circle', { class: 'track', cx: 18, cy: 18, r: 15, fill: 'none', 'stroke-width': 3 }), svg('circle', { class: 'prog', cx: 18, cy: 18, r: 15, fill: 'none', 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-dasharray': RING_C.toFixed(2), 'stroke-dashoffset': RING_C.toFixed(2) }));
  ring.append(s, el('div', { class: 'lbl' }, el('span', {}, el('span', { 'data-f': 'win' }, '—'), el('small', {}, 'menang'))));
  const node = el(
    'article',
    { class: 'card acc reveal', style: `--c:${c};--i:${i}` },
    el('div', { class: 'acc-head' }, el('span', { class: 'acc-name' }, dot(c), a.name), el('span', { class: 'pill', 'data-f': 'pill' }, el('span', { class: 'dot' }), el('span', { 'data-f': 'status' }, '—'))),
    el('div', { class: 'acc-err', 'data-f': 'err', hidden: true }),
    el('div', { class: 'acc-main' }, el('div', { class: 'acc-today' }, el('div', { class: 'k' }, 'Hari ini (bot)'), el('div', { class: 'v', 'data-f': 'today' }, '—'), el('div', { class: 's', 'data-f': 'todaySub' }, '')), ring),
    el('div', { class: 'chart', 'data-f': 'spark' }),
    el('div', { class: 'acc-stats' }, q('Saldo', 'bal', 'balSub'), q('Total bot', 'total', 'totalSub'), q('Resmi hari ini', 'official', 'officialSub')),
    el('div', { class: 'acc-exp' }, el('div', { 'data-f': 'expTxt' }, ''), el('div', { class: 'meter' }, el('span', { 'data-f': 'expBar' }))),
    el('div', { class: 'acc-meta', 'data-f': 'meta' }),
    el('a', { class: 'acc-link', 'data-f': 'link', target: '_blank', rel: 'noopener' }, `Buka dashboard ${a.name} →`),
  );
  const f = {};
  for (const n of node.querySelectorAll('[data-f]')) f[n.dataset.f] = n;
  f.ring = ring;
  return { node, f };
}
function renderAccounts(d) {
  const root = $('#accounts');
  const names = d.accounts.map((a) => a.name).join('|');
  if (root._k !== names) {
    root._k = names;
    accCards.clear();
    d.accounts.forEach((a, i) => accCards.set(a.name, buildAccCard(a, i)));
    root.replaceChildren(...[...accCards.values()].map((c) => c.node));
  }
  const start = dayStart(d.now);
  d.accounts.forEach((a, i) => {
    const { node, f } = accCards.get(a.name);
    const [cls, label] = statusOf(a);
    node.classList.toggle('is-off', !a.ok);
    f.pill.className = `pill ${cls}`;
    setText(f.status, label);
    const err = !a.ok ? `${a.error}${a.updatedAt ? ` · data terakhir ${ago(a.updatedAt)}` : ''}` : a.halted ? `Rem: ${a.halted}` : '';
    f.err.hidden = !err;
    setText(f.err, err);

    const td = a.today ?? {};
    animateNumber(f.today, td.botPnl ?? 0, (v) => money(v, true), { toneOf: true });
    const parts = [];
    if (isNum(td.sniperPnl)) parts.push(`🎯 ${money(td.sniperPnl, true)}`);
    if (isNum(td.openerPnl)) parts.push(`🟦 ${money(td.openerPnl, true)}`);
    if (a.late || td.latePnl) parts.push(`⏱️ ${money(td.latePnl ?? 0, true)}`);
    if (td.cheapPnl) parts.push(`🔻 ${money(td.cheapPnl, true)}`);
    setText(f.todaySub, `${td.botTrades ?? 0} posisi${parts.length ? ` · ${parts.join(' · ')}` : ''}`);
    const n = td.botTrades ?? 0;
    const w = td.botWins ?? 0;
    f.ring.querySelector('.prog').setAttribute('stroke-dashoffset', (RING_C * (1 - (n ? w / n : 0))).toFixed(2));
    setText(f.win, pct(w, n));
    f.ring.setAttribute('aria-label', `Menang ${w} dari ${n} posisi hari ini`);

    // Grafik kecil: untung/rugi kumulatif hari ini
    let c = 0;
    const pts = [[start, 0], ...(a.curve ?? []).filter(([t]) => t >= start).map(([t, p]) => [t, r2((c += p))]), [d.now, 0]];
    pts.at(-1)[1] = r2(c);
    chartOnce(f.spark, `${pts.length}|${r2(c)}|${Math.floor(d.now / 60_000)}|${f.spark.clientWidth}`, (firstDraw) =>
      lineChart(f.spark, { series: [{ name: a.name, color: accColor(i), points: pts }], spark: true, zero: true, area: true, live: a.ok, animate: firstDraw, xMin: start, xMax: d.now, fmtY: (v) => money(v, true), label: `Kurva PnL ${a.name} hari ini` }),
    );

    animateNumber(f.bal, a.balance, (v) => money(v));
    setText(f.balSub, a.ok ? 'tersedia' : 'data terakhir');
    animateNumber(f.total, a.total?.pnl, (v) => money(v, true), { toneOf: true });
    setText(f.totalSub, a.total ? `${pct(a.total.w, a.total.n)} menang` : '');
    f.totalSub.title = a.total ? `menang ${a.total.w} dari ${a.total.n} posisi` : '';
    animateNumber(f.official, a.official ? a.official.pnl : NaN, (v) => money(v, true), { toneOf: true });
    const outside = a.official ? a.official.pnl - (a.today?.botPnl ?? 0) : 0;
    setText(f.officialSub, a.official ? `${a.official.n} market${Math.abs(outside) >= 0.01 ? ` · luar bot ${money(outside, true)}` : ''}` : 'menunggu');
    f.officialSub.title = a.official ? 'Resmi Unhedged hari ini = semua posisi akun. "luar bot" = selisihnya dengan bot ini (mis. bot lain yang memakai akun yang sama)' : '';

    const exp = a.exposureUsd ?? 0;
    setText(f.expTxt, `${money(exp)} di posisi terbuka${isNum(a.maxExposure) ? ` / batas ${money(a.maxExposure)}` : ''}`);
    f.expBar.style.width = isNum(a.maxExposure) && a.maxExposure > 0 ? `${Math.min(100, (exp / a.maxExposure) * 100)}%` : '0%';

    const meta = [];
    if (isNum(a.pingMs)) meta.push(`⚡ ${Math.round(a.pingMs)} ms`);
    if (a.gateway) meta.push(a.gateway.connected ? '📗 order book langsung' : '📕 order book terputus');
    if (a.startedAt) meta.push(`⏳ jalan ${uptime(d.now - a.startedAt)}`);
    const mk = meta.join('|');
    if (f.meta._k !== mk) {
      f.meta._k = mk;
      f.meta.replaceChildren(...meta.map((m) => el('span', {}, m)));
    }
    f.link.setAttribute('href', `${location.protocol}//${location.hostname}:${a.port}/`);
  });
}

// ------------------------------------------------------------------ round berjalan
const roundCards = new Map();
function cellOf(c) {
  if (!c) return ['', '—'];
  const p = c.position;
  if (p && c.hasPosition) return ['pos', `${ICON[p.strategy] ?? '•'} ${String(p.side).toUpperCase()} ${qty(p.quantity)} @ ${Number(p.price).toFixed(2)}`];
  if (c.hasPosition) return ['pos', '● punya posisi'];
  if (c.order) return ['order', `order ${String(c.order.side).toUpperCase()} ${qty(c.order.quantity)} @ ${Number(c.order.price).toFixed(2)}`];
  return ['', (c.decision ?? '—').replace(/^sniper: /, '')];
}
function buildRound(r) {
  const ring = el('div', { class: 'ring' });
  const s = svg('svg', { viewBox: '0 0 36 36', 'aria-hidden': 'true' });
  s.append(svg('circle', { class: 'track', cx: 18, cy: 18, r: 16, fill: 'none', 'stroke-width': 2.5 }), svg('circle', { class: 'prog', cx: 18, cy: 18, r: 16, fill: 'none', 'stroke-width': 2.5, 'stroke-linecap': 'round', 'stroke-dasharray': '100.53', 'stroke-dashoffset': '0' }));
  const lbl = el('div', { class: 'ring-label' }, '—');
  ring.append(s, lbl);
  const kv = (k) => el('div', {}, el('div', { class: 'k' }, k), el('div', { class: 'v' }, '—'));
  const kSpot = kv('Harga');
  const kStrike = kv('Acuan');
  const kDiff = kv('Selisih');
  const kAskUp = kv('Ask UP');
  const kAskDown = kv('Ask DOWN');
  const kLive = kv('Book');
  const up = el('span', { class: 'up', style: 'flex-basis:50%' });
  const down = el('span', { class: 'down', style: 'flex-basis:50%' });
  const pUp = el('b', {}, '—');
  const pDown = el('b', {}, '—');
  const hot = el('span', { class: 'tag hot', hidden: true }, 'zona tembak');
  const list = el('ul', { class: 'round-acc' });
  const tw = twapBox();
  const node = el(
    'article',
    { class: 'card round' },
    el('div', { class: 'round-head' }, ring, el('div', { class: 'round-title' }, el('div', { class: 'a' }, r.asset, el('span', { class: 'tag' }, dur(r.durationSec)), hot), el('div', { class: 'q' }, `tutup ${wib(r.endMs)} WIB`))),
    el('div', { class: 'prob' }, el('div', { class: 'prob-bar', role: 'img' }, up, down), el('div', { class: 'prob-labels' }, el('span', {}, el('span', { class: 'arrow-up', 'aria-hidden': 'true' }, '▲'), ' UP ', pUp), el('span', {}, pDown, ' DOWN ', el('span', { class: 'arrow-down', 'aria-hidden': 'true' }, '▼')))),
    tw.node,
    el('div', { class: 'kv' }, kSpot, kStrike, kDiff),
    el('div', { class: 'kv' }, kAskUp, kAskDown, kLive),
    list,
  );
  return { node, ring, lbl, up, down, pUp, pDown, hot, list, tw, kSpot, kStrike, kDiff, kAskUp, kAskDown, kLive, rows: new Map(), endMs: r.endMs, startMs: r.startMs ?? r.endMs - r.durationSec * 1000 };
}
/** Baris TWAP 60 detik: nilai, selisih dengan acuan, dan progres jendela rata-rata resmi. */
function twapBox() {
  const val = el('b', { class: 'tw-v' }, '—');
  const diff = el('span', { class: 'tw-d' }, '');
  const sub = el('span', { class: 'tw-s' }, '');
  const fill = el('i', {});
  const bar = el('div', { class: 'tw-bar', hidden: true }, fill);
  const node = el('div', { class: 'twap' }, el('div', { class: 'tw-top' }, el('span', { class: 'tw-k' }, 'TWAP 60 dtk'), val, diff), el('div', { class: 'tw-bot' }, sub), bar);
  return { node, val, diff, sub, bar, fill };
}
/** Teks bawah kotak TWAP: perkiraan / resmi berjalan / selesai (hasil versi bot sebelum Unhedged). */
function twapSub(t, strike) {
  if (!t || !isNum(t.avg)) return 'menunggu data harga';
  const rt = t.live ? ' · real-time' : '';
  if (t.done) return `selesai · ${t.window}/${t.window} dtk · hasil versi bot: ${isNum(strike) ? (t.avg >= strike ? 'UP' : 'DOWN') : '?'}`;
  if (t.final) return `resmi berjalan · ${t.seconds}/${t.window} dtk${rt}`;
  return `perkiraan · rata-rata 60 dtk terakhir${rt}`;
}
function renderTwap(tw, t, strike) {
  const ok = t && isNum(t.avg);
  tw.node.classList.toggle('final', !!(ok && t.final));
  setText(tw.val, ok ? fmtPrice(t.avg) : '—');
  const d = ok && isNum(strike) && strike ? t.avg / strike - 1 : null;
  setText(tw.diff, isNum(d) ? `${d >= 0 ? '▲ +' : '▼ −'}${Math.abs(d * 100).toFixed(3)}% ${d >= 0 ? 'UP' : 'DOWN'}` : '');
  tw.diff.className = `tw-d ${isNum(d) ? (d >= 0 ? 'arrow-up' : 'arrow-down') : ''}`;
  setText(tw.sub, twapSub(t, strike));
  tw.node.classList.toggle('done', !!(ok && t.done));
  tw.bar.hidden = !(ok && t.final);
  if (ok && t.final) tw.fill.style.width = `${Math.min(100, (t.seconds / (t.window || 60)) * 100).toFixed(1)}%`;
  tw.node.title = ok
    ? t.done
      ? 'Market sudah tutup: TWAP 60 detik lengkap dihitung bot dari data bursa yang sama, biasanya sebelum Unhedged mengumumkan hasil.'
      : t.final
      ? 'Rata-rata harga per detik di jendela 60 detik terakhir sebelum tutup (penentu hasil). Di atas acuan = UP menang.'
      : 'Belum masuk 60 detik terakhir: rata-rata harga 60 detik terakhir sebagai gambaran. Hasil ditentukan TWAP 60 detik sebelum tutup.'
    : '';
}
function renderRounds(d) {
  const root = $('#rounds');
  const want = new Set(d.rounds.map((r) => r.id));
  for (const [id, c] of roundCards) {
    if (want.has(id)) continue;
    roundCards.delete(id);
    if (REDUCE) c.node.remove();
    else {
      c.node.classList.add('leaving');
      setTimeout(() => c.node.remove(), 500);
    }
  }
  const order = [];
  for (const r of d.rounds) {
    let c = roundCards.get(r.id);
    if (!c) {
      c = buildRound(r);
      roundCards.set(r.id, c);
    }
    order.push(c.node);
    const p = r.pUp;
    if (isNum(p)) {
      c.up.style.flexBasis = `${(p * 100).toFixed(2)}%`;
      c.down.style.flexBasis = `${((1 - p) * 100).toFixed(2)}%`;
      setText(c.pUp, `${(p * 100).toFixed(1)}%`);
      setText(c.pDown, `${((1 - p) * 100).toFixed(1)}%`);
      c.node.querySelector('.prob-bar').setAttribute('aria-label', `Peluang naik ${(p * 100).toFixed(1)}%, turun ${((1 - p) * 100).toFixed(1)}%`);
    }
    const v = (k, t) => setText(k.querySelector('.v'), t);
    v(c.kSpot, fmtPrice(r.spot));
    v(c.kStrike, fmtPrice(r.strike));
    const diff = isNum(r.spot) && isNum(r.strike) && r.strike ? r.spot / r.strike - 1 : null;
    v(c.kDiff, isNum(diff) ? `${diff >= 0 ? '+' : '−'}${Math.abs(diff * 100).toFixed(3)}%` : '—');
    c.kDiff.querySelector('.v').className = `v ${isNum(diff) ? (diff >= 0 ? 'arrow-up' : 'arrow-down') : ''}`;
    v(c.kAskUp, isNum(r.askUp) ? r.askUp.toFixed(2) : '—');
    v(c.kAskDown, isNum(r.askDown) ? r.askDown.toFixed(2) : '—');
    v(c.kLive, r.live ? '⚡ langsung' : 'REST');
    renderTwap(c.tw, r.twap, r.strike);
    // Baris per akun
    d.accounts.forEach((a, i) => {
      let row = c.rows.get(a.name);
      if (!row) {
        row = { li: el('li', { style: `--c:${accColor(i)}` }, el('span', { class: 'nm' }, dot(accColor(i)), a.name), el('span', { class: 'cell' })), k: null };
        c.rows.set(a.name, row);
        c.list.append(row.li);
      }
      const [cls, text] = cellOf(r.cells[a.name]);
      const k = `${cls}|${text}`;
      if (row.k === k) return;
      row.k = k;
      const cell = row.li.querySelector('.cell');
      cell.className = `cell ${cls}`;
      cell.title = r.cells[a.name]?.decision ?? '';
      cell.replaceChildren(cls === 'pos' ? el('span', {}, text) : text);
    });
  }
  const current = [...root.children].filter((n) => !n.classList.contains('leaving'));
  if (current.length !== order.length || current.some((n, i) => n !== order[i])) {
    const leaving = [...root.children].filter((n) => n.classList.contains('leaving'));
    root.replaceChildren(...order, ...leaving);
  }
  $('#roundsEmpty').hidden = d.rounds.length > 0;
  tickRounds();
}
function tickRounds() {
  const now = nowS();
  const C = 100.53;
  for (const c of roundCards.values()) {
    const left = (c.endMs - now) / 1000;
    const frac = c.endMs > c.startMs ? Math.min(1, Math.max(0, (c.endMs - now) / (c.endMs - c.startMs))) : 0;
    c.ring.querySelector('.prog').setAttribute('stroke-dashoffset', String(C * (1 - frac)));
    const s = Math.max(0, Math.round(left));
    setText(c.lbl, left <= 0 ? '⌛' : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`);
    const hot = left > 0 && left <= SNIPE_SEC;
    c.node.classList.toggle('hot', hot);
    c.node.classList.toggle('done', left <= 0);
    c.hot.hidden = !hot && left > 0;
    setText(c.hot, left <= 0 ? 'menunggu hasil' : 'zona tembak');
  }
}

// ------------------------------------------------------------------ feed hasil & aktivitas
const accIdx = (d, name) => Math.max(0, d.accounts.findIndex((a) => a.name === name));
function keyedFeed(root, items, keyOf, make, limit) {
  const old = new Map([...root.children].map((n) => [n.dataset.k, n]));
  const nodes = [];
  const fresh = [];
  for (const it of items.slice(0, limit)) {
    const k = keyOf(it);
    let n = old.get(k);
    if (!n) {
      n = make(it);
      n.dataset.k = k;
      if (!firstRender && !REDUCE) {
        n.classList.add('new');
        n.addEventListener('animationend', (e) => e.animationName.startsWith('glow') && n.classList.remove('new'));
      }
      fresh.push(it);
    }
    nodes.push(n);
  }
  if (nodes.length !== root.children.length || nodes.some((n, i) => n !== root.children[i])) root.replaceChildren(...nodes);
  return fresh;
}
function renderRecent(d) {
  const root = $('#recent');
  const fresh = keyedFeed(
    root,
    d.recent,
    (t) => `${t.account}|${t.endMs}|${t.asset}|${t.side}|${t.price}|${t.quantity}`,
    (t) =>
      el(
        'li',
        { class: t.won ? 'win' : 'lose' },
        el('span', { class: 't' }, wib(t.endMs)),
        el('span', { class: 'who' }, dot(accColor(accIdx(d, t.account))), t.account),
        el('span', { class: 'what', title: `${t.asset} ${dur(t.durationSec)} · ${STRAT[t.strategy] ?? t.strategy ?? ''}` }, `${ICON[t.strategy] ?? ''} `, el('b', {}, t.asset), ` ${dur(t.durationSec)} · ${String(t.side).toUpperCase()} ${qty(t.quantity)} @ ${Number(t.price).toFixed(2)} · ${t.won ? '✅' : '❌'}`),
        el('span', { class: `pnl ${tone(t.pnl)}` }, money(t.pnl, true)),
      ),
    30,
  );
  $('#recentEmpty').hidden = d.recent.length > 0;
  // Notifikasi hanya untuk hasil yang benar-benar baru (bukan yang muncul lagi karena akun kembali online)
  if (!firstRender) for (const t of fresh.filter((x) => x.endMs > newestResult && x.endMs > d.now - 15 * 60_000).slice(0, 3)) toast(d, t);
  for (const t of d.recent) newestResult = Math.max(newestResult, t.endMs);
}
function renderLogs(d) {
  const root = $('#logs');
  keyedFeed(
    root,
    d.logs ?? [],
    (l) => `${l.account}|${l.ts}|${l.msg.slice(0, 60)}`,
    (l) => el('li', { class: l.level }, el('span', { class: 't' }, wib(l.ts, true)), el('span', { class: 'who' }, dot(accColor(accIdx(d, l.account))), l.account), el('span', { class: 'what' }, l.msg)),
    40,
  );
  $('#logsEmpty').hidden = (d.logs ?? []).length > 0;
}

// ------------------------------------------------------------------ notifikasi menang/kalah
function toast(d, t) {
  const box = $('#toasts');
  const n = el(
    'div',
    { class: `ntoast ${t.won ? 'win' : 'lose'}` },
    el('div', { class: 'h' }, el('span', {}, `${t.won ? '✅ Menang' : '❌ Kalah'} · `, dot(accColor(accIdx(d, t.account))), ` ${t.account}`), el('span', { class: tone(t.pnl) }, money(t.pnl, true))),
    el('div', { class: 'b' }, `${ICON[t.strategy] ?? ''} ${t.asset} ${dur(t.durationSec)} · ${String(t.side).toUpperCase()} ${qty(t.quantity)} @ ${Number(t.price).toFixed(2)}`),
  );
  box.append(n);
  while (box.children.length > 4) box.firstChild.remove();
  setTimeout(() => {
    n.classList.add('out');
    setTimeout(() => n.remove(), 500);
  }, 6500);
}

// ------------------------------------------------------------------ render & koneksi
function render(d) {
  data = d;
  offset = d.now - Date.now();
  renderKpis(d);
  renderTape(d);
  renderCurve(d);
  renderPrices(d);
  renderAccounts(d);
  renderRounds(d);
  renderRecent(d);
  renderLogs(d);
  setText($('#updated'), `terakhir ${wib(d.now, true)} WIB`);
  firstRender = false;
}

setInterval(() => {
  setText($('#clock'), `${wib(nowS(), true)} WIB`);
  tickRounds();
}, 1000);

function connect() {
  const es = new EventSource('/api/stream');
  es.onmessage = (e) => render(JSON.parse(e.data));
  es.onerror = () => {
    $('#onlinePill').className = 'pill bad';
    setText($('#onlineText'), 'Terputus, menyambung ulang…');
  };
}
fetch('/api/state')
  .then((r) => r.json())
  .then((d) => {
    if (!data) render(d);
  })
  .catch(() => {});
connect();
