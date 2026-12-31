// Halaman "Martingale" di BTC 15 menit: uang mainan, atau uang asli kalau dinyalakan pemiliknya.
import {$, el, set, clock, color, price, cent, count, usd, sign, wib} from "./util.js";
import {cash, touch} from "./brain.js";

const money = v => "$" + v.toFixed(2), way = s => s === "yes" ? "UP" : "DOWN", tone = s => s === "yes" ? "up" : "down";
const pcs = n => Number.isInteger(n) ? count(n) : n.toFixed(2); // order asli bisa terisi pecahan
let game = null, row = null, pnl = null, key = "", shown = false;

const draw = () => { if (game && shown) cash("game", game.score, game.now.start, color("BTC"), game.now.real ? "mulai" : undefined); };
touch("game", draw);
new ResizeObserver(draw).observe($("game").parentNode);

const range = r => `${cent(r.flip)}–${cent(r.most)}`;

/* Hasil uji per 100 ronde: untung minimal, ronde untung, jumlah untung, jumlah rugi, lalu sisa saldo $100 sesudah 1, 3, dan 7 hari. */
const PAST = [[.5, 91, 47, -62, 90, 69, 25], [1, 87, 85, -99, 91, 71, 18], [1.5, 88, 109, -127, 89, 63, 9.19]];
/* Dengan uang asli: untung minimal, batas rugi, ronde untung, jumlah untung, jumlah rugi, lalu dari 100 percobaan: yang berhenti karena rugi dalam sehari, dan yang lebih dulu untung setengah batasnya. */
const REAL = [[.5, 10, 89, 47, -67, 88, 39], [.5, 20, 89, 47, -67, 62, 31], [.5, 30, 89, 47, -67, 37, 21], [1, 12, 86, 86, -106, 88, 44], [1, 20, 86, 86, -106, 73, 44],
  [1, 30, 86, 86, -106, 54, 40], [1.5, 16, 86, 109, -134, 87, 44], [1.5, 20, 86, 109, -134, 81, 44], [1.5, 30, 86, 109, -134, 66, 44]];
const near = (list, i, v) => { const d = Math.min(...list.map(r => Math.abs(r[i] - v))); return list.filter(r => Math.abs(r[i] - v) === d); };
const about = v => (v < 0 ? "-$" : "$") + (Math.abs(v) < 10 ? Math.abs(v).toFixed(2) : count(Math.abs(v)));
const facts = (id, list) => $(id).replaceChildren(...list.map(([a, b]) => {
  const e = el("div", "fact"); e.append(el("span", "dim", a), el("b", "", b)); return e;
}));

/* Uang asli yang tidak akan membeli lagi sampai dinyalakan ulang. */
const over = r => r && ["untung", "habis", "salah"].includes(r.state);

/* Apa yang sudah dan akan dibeli, dengan kalimat biasa. */
function story({open: o, next, balance, start, rule, real}) {
  const [side, n, cost, , enough] = next[0] || [];
  if (!o && over(real)) return real.state === "salah" ? "" : "Tidak ada ronde baru sampai dimulai lagi dengan perintah kbot asli martingale.";
  if (!o) return enough ? `Pembelian pertama ${count(n)} kontrak (sekitar ${money(cost)}), kalau harganya ${cent(rule.top)} atau kurang. ` +
      `Kalau arahnya berbalik, sisi lain dibeli sekali di ${range(rule)}, sebanyak yang menutup semua modal ronde itu. Satu ronde rugi paling banyak sekitar ${money(rule.worst)}.` :
    start < rule.least ? `Saldonya terlalu kecil: satu ronde perlu ${money(rule.least)}.` :
    `Saldonya tinggal ${money(balance)}, tidak cukup untuk satu ronde. Ronde berikutnya percobaan baru dengan saldo ${money(start)}.`;
  if (o.locked) return `Untungnya sudah dikunci: ${usd(Math.min(o.up, o.down))}, UP atau DOWN.`;
  if (!next.length) return "Sudah berbalik sekali. Kalau berbalik lagi, ruginya diterima dan tidak dikejar.";
  return enough ? `Kalau berbalik dan ${way(side)} jadi ${range(rule)}, dibeli sekitar ${count(n)} kontrak ${way(side)} (${money(cost)}).` :
    `${real ? "Sisa batas ruginya" : "Saldonya"} tidak cukup untuk berbalik.`;
}

/* Posisi di ronde yang sedang berjalan: kontrak UP dan DOWN, modal, dan hasilnya nanti. */
function position(o, real) {
  const all = o && o.have.yes + o.have.no, gap = o && o.have.yes - o.have.no;
  $("heldT").replaceChildren("Posisi aktif: ", el("b", "", o ? `${pcs(all)} kontrak` : "belum ada"), o ? `, modal ${money(o.cost)}` : "");
  $("held").replaceChildren(...(o ? ["yes", "no"] : []).map(s => {
    const mine = o.deals.filter(d => d.side === s), n = o.have[s], sum = f => mine.reduce((a, d) => a + f(d), 0), win = s === "yes" ? o.up : o.down;
    const e = el("div"), big = el("p"), then = el("small", "", `kalau ${way(s)} benar `);
    e.style.setProperty("--a", `var(--${tone(s)})`); big.append(`${way(s)} `, el("b", "", pcs(n)), " kontrak");
    then.append(el("b", win < 0 ? "down" : "up", usd(win)));
    e.append(big, el("small", "", n ? `rata-rata ${cent(sum(d => d.count * d.price) / sum(d => d.count))}, modal ${money(sum(d => d.cost))}` : "belum dibeli"), then);
    return e;
  }));
  set($("heldN"), real && o && o.have.yes && o.have.no ? "Di aplikasi Kalshi tiap pasang UP dan DOWN langsung dibayar $1, jadi di sana " +
    (gap ? `yang tertulis hanya selisihnya: ${pcs(Math.abs(gap))} kontrak ${way(gap > 0 ? "yes" : "no")}.` : "posisinya sudah kosong.") : "");
}

/* PnL ronde yang berjalan, di harga sekarang: [tulisan, warna]. Kosong: belum membeli, rondenya sudah tutup, atau harganya tidak terbaca. */
export const floating = (g, pnl, t) => pnl != null ? [usd(pnl), sign(pnl)] : !g.now.open ? ["belum beli", "dim"] : t < g.now.open.close ? ["–", "dim"] : ["menunggu hasil", "gold"];
/* Untuk kartu BTC: posisi martingale di pasar itu, atau kosong. */
export const brief = (g, ticker, pnl) => { const o = g?.now.open; return o?.ticker === ticker ? `Martingale${g.now.real ? " uang asli" : " uang mainan"}: UP ${pcs(o.have.yes)} · DOWN ${pcs(o.have.no)} kontrak${pnl == null ? "" : ", PnL live " + usd(pnl)}` : ""; };

/* Satu baris pembelian: jumlah, batang modal, keterangan, modal. */
function rung(kind, label, note, cost, top) {
  const e = el("div", "rung " + kind), track = el("p"), bar = el("i");
  bar.style.width = Math.max(2, cost / top * 100) + "%"; track.append(bar, el("span", "", note));
  e.append(el("b", "", label), track, el("b", "", money(cost)));
  return e;
}

function fill() {
  const {now, runs, last} = game, {real} = now, deals = now.open?.deals || [], next = over(real) ? [] : now.next;
  set($("betN"), real ? "Dengan uang asli. Batas ruginya sendiri, tidak dicampur dengan mode lain." : "Simulasi dengan uang mainan. Uang asli tidak dipakai di sini.");
  set($("betG"), real ? `batas rugi ${money(now.start)}` : `saldo mainan ${money(now.balance)}`);
  for (const [id, v] of [["betD", game.today], ["betA", now.balance - now.start]]) { set($(id), usd(v)); $(id).className = sign(v); }
  set($("liveN"), now.open ? "PnL live: nilai posisi di harga sekarang dikurangi modalnya. Bot tidak menjual, jadi hasil pastinya keluar sesudah ronde selesai." : "");
  set($("betS"), !real ? "" : [real.state !== "aktif" && real.why[0].toUpperCase() + real.why.slice(1) + ".", real.refused && `Order terakhir ditolak Kalshi: ${real.refused}.`].filter(Boolean).join(" "));
  set($("gameH"), real ? "Sisa batas rugi" : "Saldo martingale"); set($("betT"), story(now)); position(now.open, real);
  const top = Math.max(...deals.map(d => d.cost), ...next.map(s => s[2]));
  $("rungs").replaceChildren(...deals.map((d, i) => rung(tone(d.side) + (i === deals.length - 1 ? " last" : ""), `${way(d.side)} ${pcs(d.count)}×`, cent(d.price), d.cost, top)),
    ...next.map(([side, n, cost, win, enough]) => rung(enough ? "nanti" : "kurang", `${side ? way(side) + " " : ""}${count(n)}×`, enough ? usd(win) : "saldo kurang", cost, top)));
  facts("facts", [
    ["Ronde untung", now.n ? `${count(now.win)} dari ${count(now.n)} (${Math.round(now.win / now.n * 100)}%)` : "belum ada"],
    ["Rata-rata per ronde", now.n ? usd(game.total / now.n) : "belum ada"], ["Rugi terbesar satu ronde", game.worst < 0 ? usd(game.worst) : "belum ada"],
    ["Pembelian terbanyak satu ronde", count(game.longest)],
    ...!real ? [["Saldo habis", `${count(now.empty)} kali`]] : [["Berhenti sesudah untung", real.stop ? money(real.stop) : "tidak diatur"],
      ["Order terkirim, terisi", `${count(real.sent)}, ${count(real.filled)}`], ["Cocok dengan catatan Kalshi", `${count(real.same)} dari ${count(real.checked)}`]]]);
  const [least, ...rest] = near(real ? near(REAL, 1, now.start) : PAST, 0, now.target)[0], limit = real && rest.shift(), [win, plus, minus, ...left] = rest;
  set($("pastT"), money(least) + (real ? `, batas rugi $${limit}` : ""));
  facts("past", [[`${win} dari 100 ronde untung`, "+" + about(plus)], [`${100 - win} dari 100 ronde rugi`, about(minus)], ["Hasil akhirnya", about(plus + minus)],
    ...real ? [["Berhenti karena rugi dalam sehari, kalau jalan terus", `${left[0]} dari 100`], [`Untung $${limit / 2} dulu sebelum itu`, `${left[1]} dari 100`]] :
      left.map((v, i) => [`Saldo $100 sesudah ${[1, 3, 7][i]} hari`, about(v)])]);
  const day = t => new Date(t * 1000).toLocaleDateString("id-ID", {day: "numeric", month: "short", timeZone: "Asia/Jakarta"}) + " " + wib(t), run = runs.at(-1);
  set($("runs"), run ? `Percobaan ke-${now.empty + 1}, mulai ${day(run[0])} WIB, ${count(run[1])} ronde selesai.` +
    (now.empty ? " Sebelumnya habis sesudah " + runs.slice(0, -1).map(r => count(r[1])).join(", ") + " ronde." : "") : "Belum ada pembelian.");
  $("rolls").replaceChildren(...last.map(t => {
    const e = el("div", "deal"), text = el("span", "", `${count(t.buys)}× beli, `);
    text.append(el("b", tone(t.result), way(t.result)), " benar");
    e.append(el("span", "dim num", wib(t.ts)), text, el("span", "num " + (t.pnl < 0 ? "down" : "up"), usd(t.pnl)));
    return e;
  }), ...last.length ? [] : [el("p", "dim", "Belum ada.")]);
  draw();
}

/* Selama belum membeli: harga arah yang dijagokan bot di ronde ini. */
function wait(left, {top, early, late}) {
  if (left <= 0) return "Menunggu ronde berikutnya.";
  if (left > early) return `Sisa ${clock(left)}. Harganya mulai dilihat di sisa ${clock(early)}.`;
  if (left < late) return `Sisa ${clock(left)}. Ronde ini dilewati, menunggu ronde berikutnya.`;
  const up = row.bot >= .5, ask = row.bot == null ? null : up ? row.up : row.down;
  return `Sisa ${clock(left)}. ` + (ask == null ? "Harganya belum jelas." : `${up ? "UP" : "DOWN"} sekarang ${cent(ask)}` +
    (ask > top ? `, masih mahal. Ditunggu sampai sisa ${clock(late)}.` : "."));
}

export function update(data, rows, now) {
  game = data; pnl = now; if (!game) return;
  row = game.now.open ? rows.find(r => r.ticker === game.now.open.ticker) : rows.find(r => r.coin === "BTC");
  const k = JSON.stringify(game); if (shown && k !== key) { key = k; fill(); }
}
export function show(on) {
  shown = on; $("martingale").hidden = !on; key = "";
  if (on && game) fill();
}
export function frame(t) {
  if (!game) return;
  const {open: o, rule, real} = game.now, left = (o ? o.close : row ? row.close : 0) - t, at = row && (row.twap ?? row.spot);
  const live = o && left > 0 && at != null && row.strike, up = live && at >= row.strike, side = {up: "u", down: "d"}[sign(pnl ?? 0)] || "";
  set($("betB"), pnl == null ? "–" : usd(pnl)); $("betL").className = "live " + side; $("bet").className = "card " + side;
  set($("betR"), !o ? over(real) ? "" : wait(left, rule) : left <= 0 ? "Ronde selesai, menunggu hasil resmi." :
    `Sisa ${clock(left)}. ` + (row ? `UP ${cent(row.up)}, DOWN ${cent(row.down)}.` : ""));
  set($("betP"), live ? ` BTC ${price(at, row.digits)}, target ${price(row.strike, row.digits)}: sementara ` : "");
  set($("betV"), live ? up ? "UP" : "DOWN" : ""); $("betV").className = up ? "up" : "down";
}
