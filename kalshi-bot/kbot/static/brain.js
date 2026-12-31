// Halaman "Otak bot": menggambar angka yang benar-benar dipakai bot saat ini.
import {$, el, set, calm, rank, coinOf, color, name, short, clock, price, cent, usd, wib, pct, signed, count, lead, verdict, keep} from "./util.js";

const SENSES = ["Harga pasar", "Jarak target", "Gerak wajar", "Sisa waktu", "Gerak 5 menit", "Arus beli/jual", "Pengalaman"], XP = 6;
const THOUGHTS = ["Pasar", "Model", "Momentum", "Arus", "Kebiasaan"], PUSH = [0, 1, 2, 4, 3]; // urutan dorongan di data bot
// [indra, pikiran] yang memakainya. Pengalaman menentukan bobot semua pikiran.
const LINKS = [[XP, 0], [XP, 1], [XP, 2], [XP, 3], [XP, 4], [2, 2], [0, 0], [1, 1], [2, 1], [3, 1], [4, 2], [5, 3]];
const BELIEFS = {pasar: "Percaya harga pasar", model_awal: "Percaya model, awal ronde", model_akhir: "Percaya model, akhir ronde",
  arus: "Ikut arus beli/jual", momentum: "Ikut momentum", kebiasaan: "Condong ke UP"};
const UP = "#1dffa8", DOWN = "#ff3f7a", SKY = "#27e0ff", DIM = "#6f75a0", GOLD = "#ffc53d";
const tone = v => v > 0 ? "up" : v < 0 ? "down" : "dim";

let coin = keep("coin") || "BTC", row = null, rules = null, own = null, know = null, version = 0, shown = false, geo = null;

/* ---------- kerangka ---------- */
function node(box, label) {
  const o = {box: el("div", "node"), v: el("b", "", "–"), push: el("em")};
  o.box.append(el("span", "", label), o.v, o.push); box.append(o.box);
  return o;
}
const senses = SENSES.map(t => node($("senses"), t)), thoughts = THOUGHTS.map(t => node($("thoughts"), t));
const bets = ["UP", "DOWN"].map((t, i) => {
  const o = {box: el("div", "bet"), bar: el("i"), v: el("b", "", "–"), sub: el("small")}, track = el("p"), need = el("u");
  track.append(o.bar, need); o.need = need;
  o.box.append(el("span", i ? "down" : "up", t), track, o.v, o.sub); $("bets").append(o.box);
  return o;
});
const meters = (box, list) => list.map(([t, d, every]) => {
  const o = {v: el("b", "", "–"), bar: el("i"), sub: el("small"), every}, e = el("div", "pace"), track = el("p");
  track.append(o.bar); e.append(el("span", "", t), o.v, el("small", "", d), o.sub, track); box.append(e);
  return o;
});
const fill = (o, part) => { o.bar.style.transform = `scaleX(${Math.max(0, Math.min(1, part)).toFixed(4)})`; };
const pace = meters($("pace"), [["Tiap detik", "Menghitung ulang peluang semua pasar", 1], ["Tiap menit", "Belajar dari gerak harga pasar", 60],
  ["Tiap 5 menit", "Belajar dari hasil ronde", 300], ["Tiap hari", "Rapor hari ini", 86400]]);
const proof = meters($("proof"), [["Transaksi selesai", "Satu sinyal per pasar, semua koin"], ["Kekuatan bukti", "Makin tinggi, makin kecil peluang kebetulan"]]);
const beliefs = Object.fromEntries(Object.entries(BELIEFS).map(([k, t]) => {
  const o = {band: el("i"), dot: el("u"), v: el("b", "", "–")}, box = el("div", "belief"), track = el("p");
  track.append(o.band, o.dot); box.append(el("span", "", t), o.v, track); $("beliefs").append(box);
  return [k, o];
}));

export function pick(c) {
  coin = c; keep("coin", c); row = null; at.score = null;
  for (const [k, o] of chips) o.b.classList.toggle("on", k === c);
  learned();
}
export function show(on) {
  shown = on; $("brain").hidden = !on;
  if (on) { geo = null; load(); learned(); }
}

/* ---------- pilihan koin ---------- */
const chips = new Map();
function chipRow(rows) {
  for (const r of rows) {
    let o = chips.get(r.coin);
    if (!o) {
      o = {b: el("button", "chip"), v: el("span", "num")};
      o.b.style.setProperty("--k", color(r.coin)); o.b.append(el("i"), short(r.coin) + " ", o.v);
      o.b.onclick = () => pick(r.coin); o.b.classList.toggle("on", r.coin === coin);
      chips.set(r.coin, o);
      const after = [...chips].find(([c]) => rank(c) > rank(r.coin));
      $("chips").insertBefore(o.b, after ? after[1].b : null);
    }
    const [c, , k] = lead(r.bot);
    set(o.v, r.bot == null ? "·" : c === "none" ? "=" : c ? "▼" : "▲"); o.v.style.color = `var(${k})`;
  }
}

/* ---------- keadaan sekarang ---------- */
const turn = r => r.min_sure ? "sisa 2:00, 1:30, atau 1:00" : "pergantian menit berikutnya";
const REASON = {
  siap: r => ["Menunggu waktunya", `Untung harapannya cukup. Bot membeli kalau itu masih berlaku di ${turn(r)}.`],
  lolos: r => ["Harga keburu berubah", `Untung harapannya cukup, tapi harga di Kalshi sudah naik sebelum order sampai. Dicoba lagi di ${turn(r)}.`],
  naik: r => ["Dilewati", `Harganya baru saja naik 1 sen atau lebih. Di uji 25.000 ronde, pembelian sesudah lonjakan seperti itu rugi: salah 1 dari 17. Dinilai lagi di ${turn(r)}.`],
  masuk: (r, toy) => ["Sudah ambil sinyal", toy ? "Hanya untuk belajar, tanpa uang asli." : "Bot tidak masuk dua kali di pasar yang sama."],
  awal: r => ["Belum masuk", `Bot baru membeli mulai sisa waktu ${clock(r.max_left)}.`],
  akhir: r => ["Tidak masuk", `Bot tidak membeli lagi di ${r.min_left} detik terakhir.`],
  tipis: () => ["Tidak masuk", "Salah satu sisi order book kosong, jadi harganya tidak bisa dipercaya."],
  lebar: r => ["Belum masuk", `Selisih harga beli dan jual terlalu lebar. Maksimal ${cent(r.max_spread)}.`],
  batas: r => ["Belum masuk", `Harganya di luar batas ${cent(r.min_price)} sampai ${cent(r.max_price)}.`],
  ragu: r => ["Belum masuk", `Bot menunggu sampai yakin ${level(r.min_sure)} ke atas.`],
  ronde: () => ["Tidak masuk", "Hanya satu pembelian per ronde, dan ronde ini sudah terpakai."],
  kripto: () => ["Tidak masuk", "Mode yakin hanya untuk pasar kripto."],
  ramai: () => ["Tidak masuk", "Mode yakin melewati BTC 15 menit. Di uji 25.000 ronde salahnya di sana 1 dari 18, jadi tidak untung. Di koin lain 1 dari 61."],
  target: () => ["Menunggu", "Kalshi belum mengumumkan harga target ronde ini."],
  data: () => ["Menunggu", "Data harga sedang diperbarui."],
};
/* Mode tengah punya waktu dan syarat sendiri; alasan lainnya sama seperti di atas. */
const MID = {
  siap: r => ["Siap", "Harganya cocok. Bot membeli di pergantian menit berikutnya kalau masih cocok."],
  lolos: r => ["Harga keburu berubah", "Harga di Kalshi sudah naik sebelum order sampai. Dicoba lagi di pergantian menit berikutnya."],
  awal: r => ["Belum waktunya", `Mode ini mulai menilai di sisa ${clock(r.max_left)}.`],
  akhir: r => ["Sudah lewat", "Mode ini hanya membeli di pertengahan ronde."],
  batas: r => ["Belum cocok", `Belum ada arah yang harganya ${cent(r.min_price)} sampai ${cent(r.max_price)}.`],
  ragu: r => ["Belum cocok", "Belum ada yang menjual arah yang dijagokan."],
  ronde: r => ["Tidak membeli", `Sudah ada ${r.most} koin yang dibeli di ronde ini.`],
};
const level = p => pct(p, Math.round(p * 1000) % 10 ? 1 : 0);

export function update(rows, view) {
  const stats = view.stats; chipRow(rows); rules = stats.rules; trial(stats.trial, "wallet" in view); rhythm(view);
  // Selama ada uang asli yang menyala, hasil simulasi tidak ditampilkan.
  $("purseP").hidden = stats.real; $("proofP").hidden = stats.real && !stats.full; set($("daysL"), stats.real ? "Laba asli" : "Laba");
  if (!chips.has(coin) && rows.length) pick(rows[0].coin);
  if (version !== stats.brain) { version = stats.brain; load(); }
  const r = rows.find(x => x.coin === coin);
  $("brain").classList.toggle("stale", !r || r.bot == null);
  if (!r) { set($("verdict"), "Menunggu"); set($("why"), "Ronde baru belum dibuka."); return; }
  row = r; own = r.mins === 5 ? stats.quick : stats.rules;
  const has = r.bot != null, d = r.digits, p = r.bot;
  set($("mindT"), "Cara bot berpikir: " + name(r.coin));
  set(senses[0].v, pct(r.market, 1));
  set(senses[1].v, has ? (r.gap < 0 ? "-" : "+") + price(Math.abs(r.gap), d) : "–");
  set(senses[2].v, has ? "±" + price(r.move, d) : "–");
  set(senses[4].v, has ? signed(r.mom, 2) + "%" : "–");
  set(senses[5].v, !has ? "–" : Math.abs(r.flow) < .05 ? "seimbang" : (r.flow > 0 ? "beli " : "jual ") + Math.round(50 + Math.abs(r.flow) * 50) + "%");
  $("mind").className = "card " + (has ? p >= .5 ? "u" : "d" : "");
  const main = has ? [pct(r.market, 1), pct(r.model, 1), ...PUSH.slice(2).map(k => r.push[k]).map(v => Math.abs(v) < 5e-4 ? "netral" : v > 0 ? "ke UP" : "ke DOWN")] : [];
  thoughts.forEach((o, i) => {
    const v = has ? r.push[PUSH[i]] * 100 : null, s = has ? signed(v) : "";
    set(o.v, main[i] ?? "–"); set(o.push, has ? s + " poin" : "");
    o.push.className = tone(parseFloat(s)); o.box.dataset.s = o.push.className;
  });
  const [, , k] = lead(p); $("core").style.setProperty("--c", `var(${k})`);
  set($("coreD"), has ? p >= .5 ? "UP" : "DOWN" : "menunggu"); set($("coreP"), has ? pct(Math.max(p, 1 - p), 1) : "–");
  set($("coreS"), has ? "ragu ±" + (r.doubt * 100).toFixed(1) : "");
  if (has) {
    const top = r.push.reduce((a, v, i) => Math.abs(v) > Math.abs(r.push[a]) ? i : a, 0), move = (r.bot - r.market) * 100;
    const small = +Math.abs(move).toFixed(1) === 0;
    set($("say"), `Harga pasar memberi UP ${pct(r.market, 1)}. ` + (small ? "Bot setuju dengan pasar." :
      `Bot menggesernya ${signed(move)} poin menjadi ${pct(p, 1)}, terutama karena ${[`harga pasar biasanya ${(r.push[0] > 0) === (r.market > .5) ? "kurang" : "terlalu"} tegas`, "hitungan modelnya sendiri", "momentum", "kebiasaan yang dipelajari", "arus beli/jual di Binance"][top]}.`));
  } else set($("say"), "Bot belum menebak.");
  const toy = stats.real && !r.traded; // sinyalnya tidak dibeli dengan uang asli
  decide(r, toy); middle(r, stats, toy);
}

function middle(r, {middle: m, real, trial}, toy) {
  $("mid").hidden = !r.mid || real && !trial?.mid; $("midT").hidden = real; if (!r.mid) return;
  const [head, text] = (MID[r.mid] || REASON[r.mid])(m, toy);
  set($("midV"), head + "."); set($("midW"), text); $("midV").className = r.mid === "masuk" ? "up" : "gold";
  set($("midR"), `${cent(m.min_price)} sampai ${cent(m.max_price)}`); set($("midN"), String(m.most));
  set($("midT"), `Simulasi dengan modal sekitar $${m.bet.toFixed(2)} per pembelian: ` + (m.n ? `${count(m.win)} dari ${count(m.n)} benar, hasil ${usd(m.total)}.` : "belum ada yang selesai."));
}

function decide(r, toy) {
  const edge = (r.bets || []).map(b => b && b[0] - b[1]), best = edge[1] == null || edge[0] >= edge[1] ? 0 : 1;
  const [head, text] = r.why === "kurang" ? ["Belum masuk",
    `Pilihan terbaik ${best ? "DOWN" : "UP"}, tapi untung harapannya ${signed(edge[best] * 100, 2)}¢ per kontrak. Syaratnya minimal +${(own.min_edge * 100).toFixed(2)}¢.`] : REASON[r.why](own, toy);
  set($("verdict"), head + "."); set($("why"), text); $("verdict").className = r.why === "masuk" ? "up" : "gold";
  bets.forEach((o, i) => {
    const e = edge[i], x = e == null ? 0 : Math.max(-10, Math.min(10, e * 100)) * 5, ok = e >= own.min_edge;
    o.bar.style.cssText = `left:${50 + Math.min(0, x)}%;width:${Math.abs(x)}%;background:var(${ok ? "--up" : "--gold"})`;
    o.need.style.left = 50 + own.min_edge * 500 + "%";
    set(o.v, e == null ? "–" : signed(e * 100) + "¢");
    set(o.sub, e == null ? "tidak ada yang menjual" : `peluang menang ${pct(r.bets[i][0], 1)}, harga + biaya ${(r.bets[i][1] * 100).toFixed(1)}¢`);
  });
}

/* ---------- pelajaran ---------- */
function load() {
  if (shown) fetch("brain").then(r => r.json()).then(k => { if (k.brains) { know = k; learned(); } }).catch(() => {});
}
function learned() {
  const me = know?.coins[coin]; if (!me || !shown) return;
  const mind = know.brains[me.group]; set(senses[XP].v, count(mind.n));
  for (const [k, [at, sd]] of Object.entries(mind.beliefs)) {
    const o = beliefs[k], x = v => Math.max(1, Math.min(99, 50 + v * 180)), a = x(at - sd), b = x(at + sd);
    o.band.style.cssText = `left:${a}%;width:${b - a}%`; o.dot.style.left = x(at) + "%";
    set(o.v, (k === "pasar" ? (100 + at * 100).toFixed(1) : signed(at * 100)) + "%");
  }
  set($("shared"), {kripto: "Satu otak untuk semua koin kripto: pelajaran dari satu koin langsung dipakai koin lain.",
    lima: "Pasar 5 menit punya otak sendiri. Isinya disalin dari otak kripto 15 menit, lalu belajar dari 288 ronde sehari.",
    lain: "Komoditas, indeks, dan mata uang berbagi satu otak, terpisah dari kripto."}[me.group]);
  const [k, avg, sure] = know.proof[me.group], goal = rules?.gate_t ?? 3, least = rules?.gate_trades ?? 100;
  set(proof[0].v, count(k)); set(proof[0].sub, `perlu ${count(least)}`); fill(proof[0], k / least);
  set(proof[1].v, "t = " + sure.toFixed(1)); set(proof[1].sub, `terbukti mulai ${goal}`); fill(proof[1], sure / goal);
  set($("proofT"), (k ? `Rata-rata ${signed(avg * 100)}¢ per kontrak setelah biaya. ` : "Belum ada transaksi yang selesai. ") + (me.gate[0] ?
    `Uang asli ukuran penuh untuk ${name(coin)}: terbuka.` : `Uang asli ukuran penuh untuk ${name(coin)}: terkunci (${me.gate[1]}).`));
  const wide = (1 / mind.scale - 1) * 100;
  set($("scale"), Math.abs(wide) < .5 ? "Gerak harga sejauh ini sesuai perkiraan awal." :
    `Dari pengalaman, harga bergerak ${Math.abs(wide).toFixed(0)}% ${wide < 0 ? "lebih sempit" : "lebih lebar"} dari perkiraan awal. Hitungan model sudah dikoreksi.`);
  const {n, total, t} = me.score, need = rules?.gate_t ?? 3;
  set($("scoreT"), n ? `${name(coin)}: skor ${signed(total)} dari ${count(n)} pasar, ${count(me.trained)} di antaranya latihan dari riwayat. Kesimpulan: ${verdict(n, t, need)[0].toLowerCase()} (t = ${t.toFixed(1)}, terbukti mulai ${need}).` :
    `${name(coin)} belum punya pasar yang selesai dipelajari.`);
  const days = $("days"); days.replaceChildren();
  for (const [d, n, v, k, m] of know.days) {
    const e = el("tr"), date = new Date(d * 1000).toLocaleDateString("id-ID", {day: "numeric", month: "short", timeZone: "UTC"});
    e.append(el("td", "", date), el("td", "", count(n)), el("td", tone(v), signed(v)), el("td", "", count(k)), el("td", tone(m), usd(m))); days.append(e);
  }
  $("daysE").hidden = know.days.length > 0; days.parentNode.hidden = !know.days.length;
  const box = $("feed"); box.replaceChildren();
  if (!know.recent.length) box.append(el("p", "dim", "Belum ada. Pelajaran pertama masuk beberapa menit setelah ronde ini tutup."));
  for (const m of know.recent) {
    const c = coinOf(m.ticker), v = (m.ll_market - m.ll_bot) * 100, e = el("div", "lesson"), up = m.result === "yes";
    const who = el("b", "", short(c)); who.style.color = color(c);
    e.append(el("span", "dim num", wib(m.close_ts)), who, el("span", up ? "up" : "down", up ? "UP" : "DOWN"),
      el("span", "dim", `bot ${pct(Math.exp(-m.ll_bot), 1)}, pasar ${pct(Math.exp(-m.ll_market), 1)}`), el("b", tone(parseFloat(signed(v))), signed(v)));
    box.append(e);
  }
  const m = know.purse, [tried, got] = know.tries;
  set($("purseT"), m.n ? `Mulai $${m.start.toFixed(2)}, sekarang $${(m.start + m.total).toFixed(2)} setelah ${count(m.n)} transaksi selesai.` : "Belum ada transaksi yang selesai.");
  set($("tries"), tried ? `Order terisi ${count(got)} dari ${count(tried)} percobaan; sisanya harga keburu berubah.` : "");
  drawScore(); drawPurse();
}

/* ---------- uji uang asli ---------- */
function trial(t, shown) {
  $("trial").hidden = !t; if (!t) return;
  $("trialS").hidden = shown;
  const sent = t.sent ? ` Order terkirim ${count(t.sent)}, terisi ${count(t.filled)}, cocok dengan catatan Kalshi ${count(t.same)} dari ${count(t.checked)}. Hasil ${usd(t.total)} dari ${count(t.n)} yang selesai${t.today == null ? "" : `, hari ini ${usd(t.today)}`}.` : "";
  const grow = t.grow ? ` (${level(t.grow)} dari sisa batas rugi, jadi naik sesudah untung dan turun sesudah rugi)` : "";
  const side = (x, name) => x ? ` ${name}: modal $${x.bet.toFixed(2)} per pembelian${x.why === t.why ? "" : ", " + x.why}.${x.n ? ` Di sana ${count(x.win)} dari ${count(x.n)} benar, hasil ${usd(x.total)}.` : t.n ? " Di sana belum ada yang selesai." : ""}` : "";
  const more = side(t.mid, "Mode tengah") + side(t.five, "Pasar 5 menit"), only = [t.mid && "mode tengah", t.five && "pasar 5 menit"].filter(Boolean).join(" dan ");
  const how = !t.main ? `Uang asli hanya di ${only}.` : t.bet || grow ? `Mode yakin 15 menit: satu pasar kripto per ronde, modal sekitar $${t.bet.toFixed(2)}${grow}, hanya di ${t.late / 60} menit terakhir, kalau bot yakin ${level(t.sure)} ke atas dan harganya tidak baru melonjak.` : "Satu kontrak per pasar kripto 15 menit.";
  set($("trialT"), `${t.why[0].toUpperCase() + t.why.slice(1)}. ${how}${more} Sisa batas rugi $${Math.max(0, t.left).toFixed(2)}${grow ? ", mulai" : ""} dari $${t.usd.toFixed(2)}.${sent}`);
  set($("trialE"), t.refused ? `Order terakhir ditolak Kalshi: ${t.refused}.` : "");
}

/* ---------- ritme belajar ---------- */
let first = null;
function rhythm(d) {
  first ||= [d.ts, d.guesses]; if (d.guesses < first[1]) first = [d.ts, d.guesses];
  const rate = d.ts - first[0] > 3 ? Math.round((d.guesses - first[1]) / (d.ts - first[0])) : null, today = know?.days[0];
  const same = today && today[0] === Math.floor((d.ts + 25200) / 86400) * 86400;
  set(pace[0].v, count(d.guesses)); set(pace[0].sub, rate ? `${rate} tebakan per detik` : "tebakan sejak bot menyala");
  set(pace[1].v, count(d.steps)); set(pace[2].v, count(d.learned));
  set(pace[3].v, same ? signed(today[2]) : "0"); set(pace[3].sub, same ? `skor dari ${count(today[1])} pasar` : "skor, belum ada pasar selesai");
}

/* ---------- grafik skor ---------- */
const fit = cv => {
  const W = cv.clientWidth, H = cv.clientHeight, k = Math.min(2, devicePixelRatio || 1), g = cv.getContext("2d");
  if (cv.width !== Math.round(W * k) || cv.height !== Math.round(H * k)) { cv.width = Math.round(W * k); cv.height = Math.round(H * k); }
  g.setTransform(k, 0, 0, k, 0, 0); g.clearRect(0, 0, W, H);
  return [g, W, H];
};
const nice = (span, parts) => {
  const raw = span / parts, m = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].find(k => k * m >= raw) * m;
};
const track = (s, from = 0) => [[0, from], ...s.pts.map((v, i) => [(i + 1) * s.step, from + v]), [s.n, from + s.total]];
/* Grafik garis. own = garis utama, rest = pembanding redup, base = garis putus-putus. */
const at = {};
function chart(id, {own, rest = [], base = 0, baseT, c, axis, tip, mark}) {
  const cv = $(id), box = cv.parentNode, note = box.querySelector(".tip"), n = own.at(-1)[0]; note.hidden = true;
  if (!cv.clientWidth) return;
  const [g, W, H] = fit(cv), all = [own, ...rest].flat().map(p => p[1]), gap = Math.max(0, 1 - (Math.max(base, ...all) - Math.min(base, ...all))) / 2;
  const lo = Math.min(base, ...all) - gap, hi = Math.max(base, ...all) + gap, span = hi - lo;
  const L = 52, R = 16, T = 24, B = 24, X = i => L + (n ? i / n : 0) * (W - L - R), Y = v => T + (hi + span * .06 - v) / (span * 1.12) * (H - T - B);
  g.font = "500 13px Mono, monospace"; g.fillStyle = "#9298bd"; g.lineWidth = 1; g.strokeStyle = "#ffffff14";
  const dy = nice(span, 4), dx = Math.max(1, nice(Math.max(n, 1), W > 600 ? 6 : 3));
  g.textAlign = "right"; g.textBaseline = "middle";
  for (let v = Math.ceil(lo / dy) * dy; v <= hi + dy * .01; v += dy) {
    g.beginPath(); g.moveTo(L, Y(v)); g.lineTo(W - R, Y(v)); g.stroke(); g.fillText(axis(v, dy), L - 7, Y(v));
  }
  g.textBaseline = "alphabetic"; g.textAlign = "center";
  for (let i = dx; i < n * .97; i += dx) g.fillText(count(i), X(i), H - 6);
  const path = (pts, c, w) => { g.beginPath(); pts.forEach((p, i) => g[i ? "lineTo" : "moveTo"](X(p[0]), Y(p[1]))); g.strokeStyle = c; g.lineWidth = w; g.stroke(); };
  g.lineJoin = "round"; for (const p of rest) path(p, "#ffffff30", 1.2);
  if (mark && mark < n) {
    const x = X(mark); g.strokeStyle = "#ffffff55"; g.lineWidth = 1; g.beginPath(); g.moveTo(x, T - 6); g.lineTo(x, H - B); g.stroke();
    g.fillStyle = "#9298bd"; g.textAlign = "right"; g.fillText("mulai langsung", Math.max(x - 5, L + 110), T - 9);
  }
  g.setLineDash([6, 4]); g.strokeStyle = "#c9cdea"; g.lineWidth = 1.5; g.beginPath(); g.moveTo(L, Y(base)); g.lineTo(W - R, Y(base)); g.stroke(); g.setLineDash([]);
  // Namanya di sisi yang tidak dilewati garis utama.
  const end = L + 12 + g.measureText(baseT).width, above = own.reduce((a, p, i) => i && X(own[i - 1][0]) < end ? a + p[1] - base : a, 0) > 0;
  g.textAlign = "left"; g.fillStyle = "#c9cdea"; g.fillText(baseT, L + 6, Y(base) + (above ? 16 : -7));
  path(own, c + "44", 8); path(own, c, 2);
  if (at[id] != null) {
    const p = own.reduce((a, b) => Math.abs(X(b[0]) - at[id]) < Math.abs(X(a[0]) - at[id]) ? b : a), x = X(p[0]);
    g.strokeStyle = "#ffffff66"; g.lineWidth = 1; g.beginPath(); g.moveTo(x, T); g.lineTo(x, H - B); g.stroke();
    g.beginPath(); g.arc(x, Y(p[1]), 5, 0, 7); g.fillStyle = c; g.fill();
    const [big, small] = tip(p); note.hidden = false; note.replaceChildren(el("b", "", big), " " + small);
    note.style.left = Math.max(4, Math.min(W - note.offsetWidth - 4, x - note.offsetWidth / 2)) + "px";
  }
  box.style.setProperty("--x", X(n) + "px"); box.style.setProperty("--y", Y(own.at(-1)[1]) + "px"); box.style.setProperty("--k", c);
}
function drawScore() {
  const me = know?.coins[coin]; if (!me || !me.score.n) return;
  const n = me.score.n, rest = Object.entries(know.coins).filter(([c, m]) => c !== coin && m.score.n > 20).map(([, m]) => track(m.score).filter(p => p[0] <= n));
  chart("score", {own: track(me.score), rest, baseT: "setara pasar", c: color(coin), mark: me.trained,
    axis: (v, d) => signed(v, d < 1 ? 1 : 0), tip: p => [signed(p[1]), `setelah ${count(p[0])} pasar`]});
}
/* Grafik saldo: garisnya mulai dari saldo awal. */
export const cash = (id, s, start, c, baseT = "saldo awal") => chart(id, {own: track(s, start), base: start, baseT, c,
  axis: (v, d) => "$" + v.toFixed(d < 1 ? d < .1 ? 2 : 1 : 0), tip: p => ["$" + p[1].toFixed(2), `setelah ${count(p[0])} transaksi`]});
const drawPurse = () => { if (know) cash("purse", know.purse, know.purse.start, SKY); };
export const touch = (id, draw) => {
  $(id).onpointermove = $(id).onpointerdown = e => { at[id] = e.offsetX; draw(); };
  $(id).onpointerleave = () => { at[id] = null; draw(); };
};
touch("score", drawScore); touch("purse", drawPurse);

/* ---------- jaringan bergerak ---------- */
const mesh = $("mesh");
function measure() {
  const m = mesh.getBoundingClientRect(), spot = (box, right) => { const b = box.getBoundingClientRect(); return [(right ? b.right : b.left) - m.left, b.top + b.height / 2 - m.top]; };
  geo = {links: LINKS.map(([a, b]) => [spot(senses[a].box, 1), spot(thoughts[b].box, 0), a]), outs: thoughts.map(o => [spot(o.box, 1), spot($("core"), 0)])};
}
new ResizeObserver(() => { geo = null; if (shown) { drawScore(); drawPurse(); } }).observe(mesh);

function wire(g, [x1, y1], [x2, y2], c, w, s, n) {
  const mx = (x1 + x2) / 2, x = u => (1 - u) ** 3 * x1 + 3 * (1 - u) * u * mx + u ** 3 * x2, y = u => y1 + (y2 - y1) * u * u * (3 - 2 * u);
  g.beginPath(); g.moveTo(x1, y1); g.bezierCurveTo(mx, y1, mx, y2, x2, y2); g.strokeStyle = c; g.lineWidth = w; g.globalAlpha = .32; g.stroke();
  g.fillStyle = c;
  for (let i = 0; i < n; i++) {
    const u = ((calm ? .1 : s) + i / n) % 1, px = x(u), py = y(u);
    g.globalAlpha = .28; g.beginPath(); g.arc(px, py, 2.5 + w, 0, 7); g.fill();
    g.globalAlpha = 1; g.beginPath(); g.arc(px, py, 1.4 + w * .22, 0, 7); g.fill();
  }
  g.globalAlpha = 1;
}
export function frame(t, s) {
  if (!shown || !row) return;
  set(senses[3].v, clock(Math.max(0, row.close - t)));
  pace.forEach((o, i) => {
    const part = (i === 3 ? t + 25200 : t) % o.every / o.every; fill(o, part);
    if (i === 1 || i === 2) set(o.sub, "lagi " + clock(o.every * (1 - part)));
  });
  if (!geo) measure();
  const [g] = fit($("wires")), on = row.bot != null;
  geo.links.forEach(([a, b, i], k) => wire(g, a, b, i === XP ? "#a86bff" : SKY, i === XP ? .8 : 1.5, s * (i === XP ? .22 : .45) + k * .37, on ? i === XP ? 1 : 2 : 0));
  geo.outs.forEach(([a, b], i) => {
    // Tebal kabel = seberapa besar pengaruhnya pada tebakan akhir.
    const v = on ? i ? row.push[PUSH[i]] : row.market - .5 : 0, w = i ? Math.min(6, 1 + Math.abs(v) * 200) : 5;
    wire(g, a, b, Math.abs(v) < 5e-4 ? DIM : v > 0 ? UP : DOWN, w, s * (.35 + w * .09) + i * .29, on ? i ? 2 : 3 : 0);
  });
}
