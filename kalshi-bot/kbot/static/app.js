import {$, el, set, calm, rank, coinOf, color, name, short, clock, price, cent, qty, usd, sign, wib, pct, count, lead, verdict, keep} from "./util.js";
import * as brain from "./brain.js";
import * as game from "./martingale.js";

let data = null, seen = 0, skew = 0, view = "cards", sure = false, lastOrder = "";
const cards = new Map(), rowsT = new Map(), hist = new Map();
const now = () => Date.now() / 1000 + skew;
const until = (close, t = now()) => Math.max(0, close - t); // detik sampai tutup

/* ---------- kartu ---------- */
function makeCard(r) {
  const box = el("article", "card"), inn = el("div", "in"), o = {box, r, live: r.spot, twap: r.twap};
  box.style.setProperty("--k", color(r.coin));
  const top = el("div", "top"), id = el("div");
  const rest = el("small"), track = el("div", "rest");
  o.restT = el("span", "", "sisa "); o.rest = el("b", "", clock(until(r.close))); o.bar = el("i");
  rest.append(o.restT, o.rest); track.append(o.bar); id.append(el("h2", "", name(r.coin)), rest);
  o.call = el("button", "call none"); o.call.title = "Lihat cara bot berpikir"; o.call.onclick = () => { brain.pick(r.coin); go("brain"); };
  o.callT = el("span", "", "menunggu");
  o.call.append(el("i"), o.callT);
  top.append(el("div", "coin num", short(r.coin)), id, o.call);
  const live = el("div", "live"), side = el("div"); o.liveT = el("b", "", "–"); o.src = el("small"); o.diff = el("span", "num");
  side.append(o.src, o.diff); live.append(o.liveT, side);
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
  o.pos = el("p", "pos gold"); odds.append(ol, o.duel, legs, o.pos);
  inn.append(top, track, live, two, o.cv, ask, book, odds); box.append(inn);
  box._o = o; eye.observe(box);
  return o;
}
const eye = new IntersectionObserver(es => es.forEach(e => { e.target._o.on = e.isIntersecting; }), {rootMargin: "80px"});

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
  set(o.src, !r.avg60 || r.spot == null ? "" : r.exact ? "harga resmi" : "perkiraan"); o.src.className = r.exact ? "sky" : "dim";
  flash(o, "up", r.up); flash(o, "down", r.down);
  const [c, t, k] = lead(r.bot);
  o.call.className = "call " + c; o.call.style.setProperty("--b", `var(${k})`); set(o.callT, t);
  const most = Math.max(1, ...r.asks.slice(0, 5).map(x => x[1]), ...r.nos.slice(0, 5).map(x => x[1]));
  o.lv.forEach((l, i) => [r.asks[i], r.nos[i]].forEach((x, s) => {
    const [p, a, b] = l[s];
    p.style.setProperty("--w", x ? Math.max(.02, Math.sqrt(x[1] / most)).toFixed(3) : 0);
    set(a, x ? cent(x[0]) : "–"); set(b, x ? qty(x[1]) : "");
  }));
  set(o.dUp, "UP " + qty(r.depth[0])); set(o.dDn, "DOWN " + qty(r.depth[1]));
  const p = r.bot;
  set(o.pU, p == null ? "–" : "UP " + pct(p, 1));
  set(o.pD, p == null ? "–" : "DOWN " + pct(1 - p, 1));
  o.duel.style.setProperty("--p", p ?? .5); o.duel.style.setProperty("--m", (r.market ?? .5) * 100 + "%");
  set(o.mk, "Pasar " + pct(r.market));
  set(o.md, r.traded ? "Bot sudah masuk" : "Model " + pct(r.model)); set(o.pos, game.brief(data.stats.martingale, r.ticker, data.pnl));
}

/* ---------- grafik ---------- */
function draw(o, t) {
  const cv = o.cv, W = cv.clientWidth, H = cv.clientHeight, dpr = Math.min(2, devicePixelRatio || 1);
  if (!W) return;
  if (cv.width !== Math.round(W * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext("2d"), r = o.r, pts = hist.get(r.ticker) || [];
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  if (!r.strike || o.live == null) return;
  const len = r.mins * 60, t0 = r.close - len, k = r.strike, tw = o.twap ?? o.live;
  let span = Math.abs(o.live - k);
  for (const p of pts) span = Math.max(span, Math.abs(p[1] - k), Math.abs(p[2] - k));
  span = Math.max(span * 1.15, k * 1e-5);
  o.span = o.span ? o.span + (span - o.span) * .12 : span;
  const X = s => 4 + Math.min(1, Math.max(0, (s - t0) / len)) * (W - 14), Y = v => H / 2 - (v - k) / o.span * (H / 2 - 8);
  g.strokeStyle = "#ffffff12"; g.lineWidth = 1;
  for (let i = 1; i < r.mins; i++) { const x = X(t0 + i * 60); g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); }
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
    o.rest = el("td"); o.td[0].after(o.rest);
  }
  o.r = r;
  const cls = v => !r.strike || v == null ? "" : v >= r.strike ? "up" : "down", d = o.td, tot = r.depth[0] + r.depth[1];
  set(d[1], price(r.strike, r.digits)); set(d[2], price(r.spot, r.digits)); d[2].className = cls(r.spot);
  set(d[3], price(r.twap, r.digits)); d[3].className = cls(r.twap);
  set(d[4], cent(r.up)); set(d[5], cent(r.down));
  o.mini.style.width = (tot ? r.depth[0] / tot * 100 : 50) + "%"; o.mini.parentNode.title = `UP ${qty(r.depth[0])} / DOWN ${qty(r.depth[1])}`;
  set(d[7], pct(r.bot, 1));
  const [c, t, k] = lead(r.bot); set(d[8], c === "none" ? t : (c ? "▼ " : "▲ ") + t.split(" ")[0]); d[8].style.color = `var(${k})`;
  return o.tr;
}

/* ---------- bagian lain ---------- */
const TRIAL = {tunggu: ["Menunggu", "gold"], jeda: ["Jeda", "gold"], habis: ["Berhenti", "down"]};
/* Martingale dengan uang asli: hanya martingale. Hasil cara lain tetap ada di tab Otak bot dan di daftar transaksi. Hasil simulasi baru tampil kalau tidak ada uang asli yang menyala. */
function stats(d) {
  const s = d.stats, {trial, martingale: g} = s, m = s.money[s.real ? "live" : "paper"], list = [];
  const add = (name, text, cls = "") => list.push([name, text, cls]), gain = (name, v) => add(name, usd(v), sign(v));
  const rate = (name, n, win) => add(name, n + (n ? " / " + Math.round(win / n * 100) + "%" : ""));
  if ("wallet" in d) add("Saldo asli", d.wallet && d.ts - d.wallet.at < 120 ? usd(d.wallet.total).slice(1) : "–", "gold");
  if (g?.now.real) {
    add("PnL live", ...game.floating(g, d.pnl, d.ts)); gain("Martingale hari ini", g.today);
    gain("Martingale sejak mulai", g.now.balance - g.now.start); rate("Ronde / untung", g.now.n, g.now.win);
  }
  if (trial && !g?.now.real) {
    const on = [trial.mid, trial.five].some(x => x?.state === "aktif") ? "aktif" : trial.state;
    if (trial.refused) add("Uji uang asli", "Ditolak", "down"); else if (TRIAL[on]) add("Uji uang asli", ...TRIAL[on]); else gain("Uji uang asli", trial.total);
    gain("Uji hari ini", trial.today); rate("Transaksi / menang", trial.n, trial.win);
  }
  if (s.full || !s.real) {
    if (s.full) gain("Uang asli total", m.total); else add("Saldo simulasi", "$" + (s.start + m.total).toFixed(2), "sky");
    gain(s.full ? "Uang asli hari ini" : "Laba hari ini", m.today); rate("Transaksi / menang", m.n, m.win);
  }
  add("Kecerdasan bot", ...verdict(s.tested, s.t, s.rules.gate_t)); add("Pasar dipelajari", count(d.learned));
  if (s.full || !s.real) { const open = Object.values(d.smart).filter(x => x.gate).length; add("Izin uang asli", open ? open + " pasar terbuka" : "Terkunci", open ? "up" : "gold"); }
  const box = $("stats");
  while (box.children.length < list.length) { const e = el("div"); e.append(el("span"), el("b")); box.append(e); }
  while (box.children.length > list.length) box.lastChild.remove();
  list.forEach(([a, b, c], i) => { const e = box.children[i]; set(e.children[0], a); set(e.children[1], b); e.children[1].className = c; });
}
function trades(d) {
  const {trades: list, real} = d.stats, key = JSON.stringify([list, real]); if (trades.key === key) return; trades.key = key;
  const box = $("trades"), n = v => +v.toFixed(2); box.replaceChildren(); set($("dealsT"), real ? "Transaksi uang asli terakhir" : "Transaksi terakhir");
  if (!list.length) box.append(el("p", "dim", real ? "Belum ada transaksi dengan uang asli." : "Belum ada transaksi. Bot hanya masuk kalau peluangnya cukup menutup biaya."));
  for (const t of list) {
    const e = el("div", "deal"), c = coinOf(t.ticker), who = el("span"), what = el("span", "num"), round = t.up != null; // satu ronde martingale uang asli
    const part = (up, text) => what.append(el("span", up ? "up" : "down", `${up ? "UP" : "DOWN"} ${text}`), " ");
    who.append(el("b", "", short(c)), " ", el("small", t.mode === "live" ? "gold" : "dim", round ? real ? "martingale" : "martingale asli" : t.mode === "live" ? "uang asli" : "simulasi")); who.firstChild.style.color = color(c);
    if (!round) part(t.side === "yes", `${n(t.count)}×${cent(t.price)}`);
    else { if (t.up) part(true, n(t.up)); if (t.down) part(false, n(t.down)); }
    e.append(el("span", "dim num", wib(t.ts)), who, what,
      el("span", "num " + (t.pnl == null ? "gold" : t.pnl < 0 ? "down" : "up"), t.pnl == null ? "berjalan" : usd(t.pnl)));
    box.append(e);
  }
}
const lanes = new Map();
function race(rows) {
  $("race").hidden = !rows.length; race.close = rows[0]?.close;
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
const latest = new Map(); // koin -> baris terakhir
function onData(d) {
  data = d; seen = Date.now(); skew = d.ts - seen / 1000;
  const main = d.rows.filter(r => !r.coin.startsWith("CRYPTO")), live = [...main];
  // Kalshi menampilkan ronde baru beberapa detik sesudah yang lama tutup. Sampai itu kartunya tetap, supaya halaman tak melompat.
  for (const r of main) latest.set(r.coin, r);
  for (const [c, r] of latest) if (d.ts > r.close + 30) latest.delete(c); else if (!live.some(x => x.coin === c)) main.push(r);
  main.sort((a, b) => sure ? Math.abs((b.bot ?? .5) - .5) - Math.abs((a.bot ?? .5) - .5) : rank(a.coin) - rank(b.coin) || a.coin.localeCompare(b.coin));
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
    if (r.spot != null && d.ts <= r.close && (!h.length || d.ts - h[h.length - 1][0] >= 2)) h.push([d.ts, r.spot, r.twap ?? r.spot]);
    if (r.strike && h.length && h[0][0] > r.close - r.mins * 60 + 15) need = true;
  }
  if (need && Date.now() - histAt > 20000) loadHist();
  // Urutan "paling yakin" hanya digeser tiap 5 detik supaya tak melompat-lompat.
  const order = main.map(r => r.ticker).join();
  if (order !== lastOrder && (!sure || Date.now() - onData.at > 5000 || lastOrder === "")) {
    lastOrder = order; onData.at = Date.now();
    for (const r of main) { $("cards").append(cards.get(r.ticker).box); $("tbody").append(rowsT.get(r.ticker).tr); }
  } else for (const r of main) if (!cards.get(r.ticker).box.isConnected) { $("cards").append(cards.get(r.ticker).box); $("tbody").append(rowsT.get(r.ticker).tr); }
  tape(main); race(d.rows.filter(r => r.coin.startsWith("CRYPTO"))); stats(d); trades(d); brain.update(live, d);
  const play = d.stats.martingale; $("tabM").hidden = !play; game.update(play, main, d.pnl);
  if (!play && view === "martingale") go("cards");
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
    set($("left"), clock(left));
    set($("next"), wib(t, true) + " WIB"); $("bar").style.transform = `scaleX(${left / 900})`;
    document.body.classList.toggle("hot", left < 60);
    const ok = old < 6000; $("dot").className = ok ? "ok" : "bad"; set($("state"), ok ? "Langsung" : "Terputus");
    const ws = data.ws; $("lag").className = ok && ws?.on ? "sky" : "";
    set($("lag"), !ok ? "menyambung ulang" : ws?.on ? "WebSocket" + (ws.ms == null ? "" : " " + ws.ms + " ms") :
      ws ? "REST: " + ws.why : data.lag == null ? data.series + " seri" : "data " + data.lag.toFixed(1) + " dtk");
  }
  const e = 1 - Math.exp(-dt * 7);
  if (view === "brain") brain.frame(t, ms / 1000);
  if (view === "martingale") game.frame(t);
  if (race.close) set($("raceT"), "sisa " + clock(until(race.close, t)));
  if (view === "table") for (const o of rowsT.values()) { const rest = until(o.r.close, t); set(o.rest, clock(rest)); o.rest.className = rest < 60 ? "down" : "sky"; }
  for (const o of cards.values()) {
    const r = o.r;
    for (const [a, b] of [["live", r.spot], ["twap", r.twap]]) o[a] = b == null ? null : o[a] == null || calm ? b : o[a] + (b - o[a]) * e;
    if (!o.on || view !== "cards") continue;
    const rest = until(r.close, t);
    set(o.restT, rest ? "sisa " : "ronde selesai"); set(o.rest, rest ? clock(rest) : "");
    o.box.classList.toggle("last", rest < 60); o.bar.style.transform = `scaleX(${Math.min(1, rest / r.mins / 60)})`;
    set(o.liveT, price(o.live, r.digits)); set(o.twapT, price(o.twap, r.digits));
    if (r.strike && o.live != null) { o.liveT.parentNode.className = "live " + (o.live >= r.strike ? "u" : "d"); const x = o.live - r.strike; set(o.diff, (x >= 0 ? "+" : "-") + price(Math.abs(x), r.digits)); }
    draw(o, Math.min(t, r.close));
  }
}

function go(v) {
  view = v; document.body.dataset.view = v; keep("view", v);
  for (const b of $("view").children) b.classList.toggle("on", b.dataset.v === v);
  $("cards").hidden = v !== "cards"; $("tablewrap").hidden = v !== "table"; $("sure").hidden = v !== "cards" && v !== "table";
  brain.show(v === "brain"); game.show(v === "martingale"); scrollTo(0, 0);
}
$("view").onclick = ev => { const b = ev.target.closest("button"); if (b) go(b.dataset.v); };
$("sure").onclick = () => {
  sure = !sure; $("sure").classList.toggle("on", sure); $("sure").setAttribute("aria-pressed", sure);
  lastOrder = ""; if (data) onData(data);
};
let src;
function connect() {
  src?.close(); src = new EventSource("stream");
  src.onmessage = m => { const d = JSON.parse(m.data); if (d.rows) onData(d); };
  // Browser menyambung ulang sendiri, kecuali koneksi benar-benar ditutup.
  src.onerror = () => { if (src.readyState === 2 && !document.hidden) setTimeout(connect, 3000); };
}
// Hemat kuota: berhenti mengalir selama halaman tidak dilihat.
document.addEventListener("visibilitychange", () => { if (document.hidden) src.close(); else connect(); });
addEventListener("resize", size); size(); connect(); loadHist(); go(["table", "brain", "martingale"].includes(keep("view")) ? keep("view") : "cards"); requestAnimationFrame(frame);
