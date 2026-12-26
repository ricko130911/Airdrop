"use strict";
{
const $ = id => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};
const set = (e, t) => { if (e.textContent !== t) e.textContent = t; };
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
const COLOR = {BTC: "#ff9f1c", ETH: "#8c8cff", SOL: "#c06bff", XRP: "#4fc3ff", DOGE: "#ffd23f",
  BNB: "#f5c518", HYPE: "#5cffd6", ZEC: "#ffb84d", NEAR: "#3dff9e", GOLD: "#ffd700",
  SILVER: "#d5dcf5", WTI: "#ff7a59", BRENT: "#ff7a59", NATGAS: "#59c8ff", INX: "#6ea8ff", NDQ: "#5effe0"};
const NAME = {BTC: "Bitcoin", ETH: "Ethereum", SOL: "Solana", XRP: "XRP", DOGE: "Dogecoin", BNB: "BNB",
  HYPE: "Hyperliquid", ZEC: "Zcash", NEAR: "NEAR", ADA: "Cardano", BCH: "Bitcoin Cash", TON: "TON",
  GOLD: "Emas", SILVER: "Perak", PLATINUM: "Platinum", PALLADIUM: "Paladium", COPPER: "Tembaga",
  COFFEE: "Kopi", NATGAS: "Gas alam", WTI: "Minyak WTI", BRENT: "Minyak Brent", INX: "S&P 500",
  NDQ: "Nasdaq 100", DJIA: "Dow Jones"};
const ORDER = Object.keys(NAME);
const color = c => COLOR[c] || "#9fb4ff";
const name = c => NAME[c] || (/^[A-Z]{6}$/.test(c) ? c.slice(0, 3) + "/" + c.slice(3) : c);
const short = c => c.length === 6 ? (c.startsWith("USD") ? c.slice(3) : c.slice(0, 3)) : c.slice(0, 4);
const fmts = {};
const price = (v, d) => v == null ? "–" :
  (fmts[d] ||= new Intl.NumberFormat("en-US", {minimumFractionDigits: d, maximumFractionDigits: d})).format(v);
const cent = v => v == null ? "–" : (Math.round(v * 1000) / 10).toFixed(v * 100 % 1 > .04 && v * 100 % 1 < .96 ? 1 : 0) + "¢";
const qty = n => n >= 1e6 ? (n / 1e6).toFixed(1) + "jt" : n >= 1e3 ? (n / 1e3).toFixed(1) + "rb" : Math.round(n) + "";
const usd = v => (v < 0 ? "-$" : "+$") + Math.abs(v).toFixed(2);
const wib = (t, s) => new Date(t * 1000).toLocaleTimeString("id-ID",
  {hour: "2-digit", minute: "2-digit", second: s ? "2-digit" : undefined, timeZone: "Asia/Jakarta"});

let data = null, seen = 0, skew = 0, view = "cards", sort = "fixed", lastOrder = "";
const cards = new Map(), rowsT = new Map(), hist = new Map();
const now = () => Date.now() / 1000 + skew;

/* ---------- kartu ---------- */
function makeCard(r) {
  const box = el("article", "card"), inn = el("div", "in"), o = {box, r, live: r.spot, twap: r.twap};
  box.style.setProperty("--k", color(r.coin));
  const top = el("div", "top"), id = el("div");
  id.append(el("h2", "", name(r.coin)), el("small", "", "tutup " + wib(r.close)));
  o.call = el("div", "call none"); o.callT = el("span", "", "menunggu");
  o.call.append(el("i"), o.callT);
  top.append(el("div", "coin num", short(r.coin)), id, o.call);
  const live = el("div", "live"); o.liveT = el("b", "", "–"); o.diff = el("span", "num");
  live.append(o.liveT, o.diff);
  const two = el("div", "two");
  const cell = (label, key) => { const d = el("div"); o[key] = el("b", "", "–"); d.append(el("span", "", label), o[key]); two.append(d); };
  cell("Harga target", "target"); o.target.className = "gold"; cell(r.avg60 ? "TWAP 60 detik" : "Harga terakhir", "twapT");
  o.cv = el("canvas"); o.cv.setAttribute("role", "img"); o.cv.setAttribute("aria-label", "Grafik harga " + name(r.coin));
  const ask = el("div", "ask");
  for (const [k, t] of [["up", "UP"], ["down", "DOWN"]]) {
    const d = el("div"); d.style.setProperty("--a", `var(--${k})`);
    o[k] = el("b", "", "–"); o[k + "B"] = d; d.append(el("span", "", "Ask " + t), o[k]); ask.append(d);
  }
  const book = el("div", "book"), bl = el("div", "lab");
  o.dUp = el("span", "up"); o.dDn = el("span", "down");
  bl.append(o.dUp, el("span", "", "Kedalaman order book"), o.dDn); book.append(bl);
  o.lv = [];
  for (let i = 0; i < 5; i++) {
    const l = el("div", "lv"), side = [];
    for (let s = 0; s < 2; s++) {
      const p = el("p"), a = el("span"), b = el("span", "dim"); p.append(el("i"), a, b); l.append(p); side.push([p, a, b]);
    }
    book.append(l); o.lv.push(side);
  }
  const odds = el("div", "odds"), ol = el("div", "lab"); o.pU = el("b", "up", "–"); o.pD = el("b", "down", "–");
  ol.append(o.pU, el("span", "", "Peluang arah bot"), o.pD);
  o.duel = el("div", "duel"); o.duel.append(el("i"), el("u"));
  const legs = el("div", "legs"); o.mk = el("span", "dim"); o.md = el("span", "dim"); legs.append(o.mk, o.md);
  odds.append(ol, o.duel, legs);
  inn.append(top, live, two, o.cv, ask, book, odds); box.append(inn);
  box._o = o; eye.observe(box);
  return o;
}
const eye = new IntersectionObserver(es => es.forEach(e => { e.target._o.on = e.isIntersecting; }), {rootMargin: "80px"});

function arrow(p) {
  return p == null ? ["none", "menunggu", "--dim"] : p >= .55 ? ["", "UP " + Math.round(p * 100) + "%", "--up"] :
    p <= .45 ? ["dn", "DOWN " + Math.round(100 - p * 100) + "%", "--down"] : ["none", "Seimbang", "--gold"];
}
function flash(o, k, v) {
  if (o["_" + k] !== undefined && o["_" + k] !== v) {
    const b = o[k + "B"]; b.classList.add("tick"); setTimeout(() => b.classList.remove("tick"), 90);
  }
  o["_" + k] = v; set(o[k], cent(v));
}
function fillCard(o, r) {
  o.r = r;
  const ref = r.twap ?? r.spot, up = r.strike && ref != null ? ref >= r.strike : null;
  o.box.classList.toggle("u", up === true); o.box.classList.toggle("d", up === false);
  set(o.target, price(r.strike, r.digits));
  flash(o, "up", r.up); flash(o, "down", r.down);
  const [c, t, k] = arrow(r.bot);
  o.call.className = "call " + c; o.call.style.setProperty("--b", `var(${k})`); set(o.callT, t);
  const most = Math.max(1, ...r.asks.slice(0, 5).map(x => x[1]), ...r.nos.slice(0, 5).map(x => x[1]));
  o.lv.forEach((l, i) => [r.asks[i], r.nos[i]].forEach((x, s) => {
    const [p, a, b] = l[s];
    p.style.setProperty("--w", x ? Math.max(.02, Math.sqrt(x[1] / most)).toFixed(3) : 0);
    set(a, x ? cent(x[0]) : "–"); set(b, x ? qty(x[1]) : "");
  }));
  set(o.dUp, "UP " + qty(r.depth[0])); set(o.dDn, "DOWN " + qty(r.depth[1]));
  const p = r.bot;
  set(o.pU, p == null ? "–" : "UP " + (p * 100).toFixed(1) + "%");
  set(o.pD, p == null ? "–" : "DOWN " + (100 - p * 100).toFixed(1) + "%");
  o.duel.style.setProperty("--p", p ?? .5); o.duel.style.setProperty("--m", (r.market ?? .5) * 100 + "%");
  set(o.mk, "Pasar " + (r.market == null ? "–" : Math.round(r.market * 100) + "%"));
  set(o.md, r.traded ? "Bot sudah masuk" : "Model " + (r.model == null ? "–" : Math.round(r.model * 100) + "%"));
}

/* ---------- grafik ---------- */
function draw(o, t) {
  const cv = o.cv, W = cv.clientWidth, H = cv.clientHeight, dpr = Math.min(2, devicePixelRatio || 1);
  if (!W) return;
  if (cv.width !== Math.round(W * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext("2d"), r = o.r, pts = hist.get(r.ticker) || [];
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  if (!r.strike || o.live == null) return;
  const t0 = r.close - 900, k = r.strike, tw = o.twap ?? o.live;
  let span = Math.abs(o.live - k);
  for (const p of pts) span = Math.max(span, Math.abs(p[1] - k), Math.abs(p[2] - k));
  span = Math.max(span * 1.15, k * 1e-5);
  o.span = o.span ? o.span + (span - o.span) * .12 : span;
  const X = s => 4 + Math.min(1, Math.max(0, (s - t0) / 900)) * (W - 14), Y = v => H / 2 - (v - k) / o.span * (H / 2 - 8);
  g.strokeStyle = "#ffffff12"; g.lineWidth = 1;
  for (let i = 1; i < 15; i++) { const x = X(t0 + i * 60); g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); }
  if (r.avg60) { g.fillStyle = "#a86bff26"; g.fillRect(X(r.close - 60), 0, W - 10 - X(r.close - 60), H); }
  const line = i => { g.beginPath(); let f = 1; for (const p of pts) { f ? g.moveTo(X(p[0]), Y(p[i])) : g.lineTo(X(p[0]), Y(p[i])); f = 0; } g.lineTo(X(t), Y(i === 1 ? o.live : tw)); };
  const x0 = pts.length ? X(pts[0][0]) : X(t);
  for (const [c, y, h] of [["#1dffa8", 0, H / 2], ["#ff3f7a", H / 2, H / 2]]) {
    g.save(); g.beginPath(); g.rect(0, y, W, h); g.clip();
    line(1); g.lineTo(X(t), H / 2); g.lineTo(x0, H / 2); g.closePath(); g.fillStyle = c + "30"; g.fill();
    line(1); g.lineJoin = "round"; g.strokeStyle = c + "44"; g.lineWidth = 7; g.stroke(); g.strokeStyle = c; g.lineWidth = 2; g.stroke();
    g.restore();
  }
  if (r.avg60) { line(2); g.strokeStyle = "#ffffffcc"; g.lineWidth = 1.3; g.stroke(); }
  g.setLineDash([6, 5]); g.lineDashOffset = calm ? 0 : -t * 14 % 11; g.strokeStyle = "#ffc53d"; g.lineWidth = 1.4;
  g.beginPath(); g.moveTo(0, H / 2); g.lineTo(W, H / 2); g.stroke(); g.setLineDash([]);
  const c = o.live >= k ? "#1dffa8" : "#ff3f7a", px = X(t), py = Y(o.live), q = calm ? .4 : t * 1.1 % 1;
  g.beginPath(); g.arc(px, py, 4 + q * 13, 0, 7); g.strokeStyle = c + Math.round((1 - q) * 200).toString(16).padStart(2, "0"); g.lineWidth = 2; g.stroke();
  g.beginPath(); g.arc(px, py, 4, 0, 7); g.fillStyle = "#fff"; g.fill();
}

/* ---------- tabel ---------- */
function fillRow(r) {
  let o = rowsT.get(r.ticker);
  if (!o) {
    o = {tr: el("tr"), td: []};
    for (let i = 0; i < 9; i++) { const d = el("td"); o.td.push(d); o.tr.append(d); }
    o.td[0].style.color = color(r.coin); set(o.td[0], short(r.coin));
    const m = el("span", "mini"); o.mini = el("i"); m.append(o.mini); o.td[6].append(m);
    o.td[4].className = "up"; o.td[5].className = "down"; rowsT.set(r.ticker, o);
  }
  const cls = v => !r.strike || v == null ? "" : v >= r.strike ? "up" : "down", d = o.td, tot = r.depth[0] + r.depth[1];
  set(d[1], price(r.strike, r.digits)); set(d[2], price(r.spot, r.digits)); d[2].className = cls(r.spot);
  set(d[3], price(r.twap, r.digits)); d[3].className = cls(r.twap);
  set(d[4], cent(r.up)); set(d[5], cent(r.down));
  o.mini.style.width = (tot ? r.depth[0] / tot * 100 : 50) + "%"; o.mini.parentNode.title = `UP ${qty(r.depth[0])} / DOWN ${qty(r.depth[1])}`;
  set(d[7], r.bot == null ? "–" : (r.bot * 100).toFixed(1) + "%");
  const [c, t, k] = arrow(r.bot); set(d[8], c === "none" ? t : (c ? "▼ " : "▲ ") + t.split(" ")[0]); d[8].style.color = `var(${k})`;
  return o.tr;
}

/* ---------- bagian lain ---------- */
function stats(d) {
  const s = d.stats, live = s.mode === "live", m = s.money[live ? "live" : "paper"];
  const learned = Object.values(d.smart).reduce((a, x) => a + x.n, 0), open = Object.values(d.smart).filter(x => x.gate).length;
  const brain = s.tested < 200 ? ["Mengumpulkan bukti", "gold"] : s.t > 2 ? ["Mengalahkan pasar", "up"] : s.t < -2 ? ["Kalah dari pasar", "down"] : ["Setara pasar", "gold"];
  const list = [[live ? "Uang asli hari ini" : "Simulasi hari ini", usd(m.today), m.today < 0 ? "down" : "up"],
    [live ? "Uang asli total" : "Simulasi total", usd(m.total), m.total < 0 ? "down" : "up"],
    ["Transaksi / menang", m.n + (m.n ? " / " + Math.round(m.win / m.n * 100) + "%" : ""), ""],
    ["Kecerdasan bot", brain[0], brain[1]], ["Pasar dipelajari", learned.toLocaleString("id-ID"), ""],
    ["Izin uang asli", open ? open + " pasar terbuka" : "Terkunci", open ? "up" : "gold"]];
  const box = $("stats");
  while (box.children.length < list.length) { const e = el("div"); e.append(el("span"), el("b")); box.append(e); }
  list.forEach(([a, b, c], i) => { const e = box.children[i]; set(e.children[0], a); set(e.children[1], b); e.children[1].className = c; });
}
function trades(d) {
  const key = JSON.stringify(d.stats.trades); if (trades.key === key) return; trades.key = key;
  const box = $("trades"); box.replaceChildren();
  if (!d.stats.trades.length) box.append(el("p", "dim", "Belum ada transaksi. Bot hanya masuk kalau peluangnya cukup menutup biaya."));
  for (const t of d.stats.trades) {
    const e = el("div", "deal"), up = t.side === "yes";
    e.append(el("span", "dim num", wib(t.ts)), el("span", "", name(t.ticker.split("-")[0].slice(2, -3)) + (t.mode === "live" ? " (uang asli)" : " (simulasi)")),
      el("span", "num " + (up ? "up" : "down"), `${up ? "UP" : "DOWN"} ${Math.round(t.count)}×${cent(t.price)}`),
      el("span", "num " + (t.pnl == null ? "gold" : t.pnl < 0 ? "down" : "up"), t.pnl == null ? "berjalan" : usd(t.pnl)));
    box.append(e);
  }
}
const lanes = new Map();
function race(rows) {
  $("race").hidden = !rows.length;
  const keep = new Set(rows.map(r => r.ticker));
  for (const [k, l] of lanes) if (!keep.has(k)) { l.e.remove(); lanes.delete(k); }
  rows.sort((a, b) => (b.up ?? 0) - (a.up ?? 0)).forEach((r, i) => {
    let l = lanes.get(r.ticker);
    if (!l) {
      l = {e: el("div", "lane"), i: el("i"), s: el("span")}; const p = el("p"); p.append(l.i);
      l.e.style.setProperty("--k", color(r.name)); l.e.append(el("span", "", r.name), p, l.s); lanes.set(r.ticker, l);
    }
    l.i.style.transform = `scaleX(${r.up ?? 0})`; set(l.s, cent(r.up) + " / " + cent(r.down));
    if ($("lanes").children[i] !== l.e) $("lanes").insertBefore(l.e, $("lanes").children[i] || null);
  });
}
const tapes = new Map();
function tape(rows) {
  const key = rows.map(r => r.ticker).join();
  if (tape.key !== key) {
    tape.key = key; tapes.clear(); $("tape").replaceChildren();
    const copies = 2 * Math.max(1, Math.ceil(innerWidth / Math.max(1, rows.length * 190)));
    for (let i = 0; i < copies; i++) for (const r of rows) {
      const s = el("span"), n = el("b", "", short(r.coin) + " "), v = el("b"); n.style.color = color(r.coin); s.append(n, v); $("tape").append(s);
      tapes.set(r.ticker, [...(tapes.get(r.ticker) || []), v]);
    }
  }
  for (const r of rows) for (const v of tapes.get(r.ticker)) {
    const bp = r.strike && r.spot ? (r.spot / r.strike - 1) * 100 : null;
    set(v, price(r.spot, r.digits) + (bp == null ? "" : (bp >= 0 ? " ▲" : " ▼") + Math.abs(bp).toFixed(3) + "%"));
    v.className = bp == null ? "dim" : bp >= 0 ? "up" : "down";
  }
}

/* ---------- data masuk ---------- */
let histAt = 0;
function loadHist() {
  if (Date.now() - histAt < 4000) return; histAt = Date.now();
  fetch("hist").then(r => r.ok ? r.json() : {}).then(h => {
    for (const [k, v] of Object.entries(h)) { const last = v.length ? v[v.length - 1][0] : 0; hist.set(k, v.concat((hist.get(k) || []).filter(p => p[0] > last))); }
  }).catch(() => {});
}
function onData(d) {
  data = d; seen = Date.now(); skew = d.ts - seen / 1000;
  const main = d.rows.filter(r => !r.coin.startsWith("CRYPTO"));
  const rank = r => { const i = ORDER.indexOf(r.coin); return i < 0 ? 99 : i; };
  main.sort((a, b) => sort === "sure" ? Math.abs((b.bot ?? .5) - .5) - Math.abs((a.bot ?? .5) - .5) : rank(a) - rank(b) || a.coin.localeCompare(b.coin));
  $("empty").hidden = main.length > 0;
  const keep = new Set(main.map(r => r.ticker));
  for (const [k, o] of cards) if (!keep.has(k)) { eye.unobserve(o.box); o.box.remove(); cards.delete(k); hist.delete(k); }
  for (const [k, o] of rowsT) if (!keep.has(k)) { o.tr.remove(); rowsT.delete(k); }
  let need = false;
  for (const r of main) {
    let o = cards.get(r.ticker);
    if (!o) cards.set(r.ticker, o = makeCard(r));
    fillCard(o, r); fillRow(r);
    const h = hist.get(r.ticker) || []; if (!hist.has(r.ticker)) hist.set(r.ticker, h);
    if (r.spot != null && (!h.length || d.ts - h[h.length - 1][0] >= 2)) h.push([d.ts, r.spot, r.twap ?? r.spot]);
    if (r.strike && h.length && h[0][0] > r.close - 885) need = true;
  }
  if (need && Date.now() - histAt > 20000) loadHist();
  // Urutan "paling yakin" hanya digeser tiap 5 detik supaya tak melompat-lompat.
  const order = main.map(r => r.ticker).join();
  if (order !== lastOrder && (sort === "fixed" || Date.now() - onData.at > 5000 || lastOrder === "")) {
    lastOrder = order; onData.at = Date.now();
    for (const r of main) { $("cards").append(cards.get(r.ticker).box); $("tbody").append(rowsT.get(r.ticker).tr); }
  } else for (const r of main) if (!cards.get(r.ticker).box.isConnected) { $("cards").append(cards.get(r.ticker).box); $("tbody").append(rowsT.get(r.ticker).tr); }
  tape(main); race(d.rows.filter(r => r.coin.startsWith("CRYPTO"))); stats(d); trades(d);
}
onData.at = 0;

/* ---------- gerak ---------- */
const sky = $("sky"), sg = sky.getContext("2d");
let stars = [];
function size() {
  sky.width = innerWidth; sky.height = innerHeight;
  stars = Array.from({length: Math.min(70, innerWidth / 9)}, () => ({x: Math.random() * innerWidth, y: Math.random() * innerHeight, v: .15 + Math.random() * .7, c: ["#27e0ff", "#a86bff", "#1dffa8", "#ff3f7a"][Math.random() * 4 | 0]}));
}
function paintSky(t) {
  const W = sky.width, H = sky.height, hz = H * .62; sg.clearRect(0, 0, W, H);
  sg.strokeStyle = "#a86bff2e"; sg.lineWidth = 1; sg.beginPath();
  for (let i = 0; i < 14; i++) { const z = (i + (t * .5 % 1)) / 14, y = hz + (H - hz) * z * z; sg.moveTo(0, y); sg.lineTo(W, y); }
  for (let i = -14; i <= 14; i++) { sg.moveTo(W / 2 + i * W / 34, hz); sg.lineTo(W / 2 + i * W / 5, H); }
  sg.stroke();
  for (const s of stars) { s.y -= s.v; if (s.y < -20) { s.y = H + 10; s.x = Math.random() * W; } sg.fillStyle = s.c; sg.globalAlpha = s.v; sg.fillRect(s.x, s.y, 1.6, 6 + s.v * 14); }
  sg.globalAlpha = 1;
}
let prev = 0;
function frame(ms) {
  requestAnimationFrame(frame);
  if (ms - prev < 32) return;
  const dt = Math.min(.2, (ms - prev) / 1000); prev = ms;
  if (!calm || !stars.painted) { paintSky(ms / 1000); stars.painted = true; }
  const t = now(), left = Math.max(0, 900 - t % 900), old = Date.now() - seen;
  if (data) {
    set($("left"), String(left / 60 | 0).padStart(2, "0") + ":" + String(left % 60 | 0).padStart(2, "0"));
    set($("next"), wib(t, true) + " WIB"); $("bar").style.transform = `scaleX(${left / 900})`;
    document.body.classList.toggle("hot", left < 60);
    const ok = old < 6000; $("dot").className = ok ? "ok" : "bad"; set($("state"), ok ? "Langsung" : "Terputus");
    set($("lag"), ok ? (data.lag == null ? data.series + " seri" : "data " + data.lag.toFixed(1) + " dtk") : "menyambung ulang");
  }
  const e = 1 - Math.exp(-dt * 7);
  for (const o of cards.values()) {
    const r = o.r;
    for (const [a, b] of [["live", r.spot], ["twap", r.twap]]) o[a] = b == null ? null : o[a] == null || calm ? b : o[a] + (b - o[a]) * e;
    if (!o.on || view !== "cards") continue;
    set(o.liveT, price(o.live, r.digits)); set(o.twapT, price(o.twap, r.digits));
    if (r.strike && o.live != null) { o.liveT.parentNode.className = "live " + (o.live >= r.strike ? "u" : "d"); const x = o.live - r.strike; set(o.diff, (x >= 0 ? "+" : "-") + price(Math.abs(x), r.digits)); }
    draw(o, Math.min(t, r.close));
  }
}

for (const [id, key] of [["view", "v"], ["sort", "s"]]) $(id).addEventListener("click", ev => {
  const b = ev.target.closest("button"); if (!b) return;
  for (const x of $(id).children) x.classList.toggle("on", x === b);
  if (id === "view") { view = b.dataset[key]; $("cards").hidden = view !== "cards"; $("tablewrap").hidden = view === "cards"; }
  else { sort = b.dataset[key]; lastOrder = ""; if (data) onData(data); }
});
let src;
function connect() {
  src = new EventSource("stream");
  src.onmessage = m => { const d = JSON.parse(m.data); if (d.rows) onData(d); };
  // Browser menyambung ulang sendiri, kecuali koneksi benar-benar ditutup.
  src.onerror = () => { if (src.readyState === 2) setTimeout(connect, 3000); };
}
addEventListener("resize", size); size(); connect(); loadHist(); requestAnimationFrame(frame);
}
