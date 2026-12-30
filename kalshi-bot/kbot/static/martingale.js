// Halaman "Martingale": simulasi dengan uang mainan di BTC 15 menit.
import {$, el, set, clock, color, price, cent, count, usd, wib} from "./util.js";
import {cash, touch} from "./brain.js";

const money = v => "$" + v.toFixed(2), way = s => s === "yes" ? "UP" : "DOWN", tone = s => s === "yes" ? "up" : "down";
let game = null, row = null, key = "", shown = false;

const draw = () => { if (game && shown) cash("game", game.score, game.now.start, color("BTC")); };
touch("game", draw);
new ResizeObserver(draw).observe($("game").parentNode);

const range = r => `${cent(r.flip)}–${cent(r.most)}`;

/* Hasil uji per 100 ronde: untung minimal, ronde untung, jumlah untung, jumlah rugi, lalu sisa saldo $100 sesudah 1, 3, dan 7 hari. */
const PAST = [[.5, 96, 50, -74, 89, 21, .68], [1, 95, 97, -169, 48, 1.15, .86], [1.5, 94, 143, -223, 34, 1.33, 1.12]];
const about = v => (v < 0 ? "-$" : "$") + (Math.abs(v) < 10 ? Math.abs(v).toFixed(2) : count(Math.abs(v)));
const facts = (id, list) => $(id).replaceChildren(...list.map(([a, b]) => {
  const e = el("div", "fact"); e.append(el("span", "dim", a), el("b", "", b)); return e;
}));

/* Apa yang sudah dan akan dibeli, dengan kalimat biasa. */
function story({open: o, next, balance, start, rule}) {
  const [side, n, cost, , enough] = next[0] || [];
  if (!o) return enough ? `Pembelian pertama sekitar ${count(n)} kontrak (${money(cost)}), kalau harganya ${cent(rule.top)} atau kurang. ` +
      "Kalau arahnya berbalik, sisi lain dibeli sebanyak yang menutup semua modal ronde itu." :
    `Saldonya tinggal ${money(balance)}. Ronde berikutnya percobaan baru dengan saldo ${money(start)}.`;
  const made = `${count(o.deals.length)} pembelian di ronde ini, modal ${money(o.cost)}. `;
  if (o.locked) return made + `Untungnya sudah dikunci: ${usd(Math.min(o.up, o.down))}, UP atau DOWN.`;
  return made + `Kalau UP benar ${usd(o.up)}, kalau DOWN benar ${usd(o.down)}. ` + (enough ?
    `Kalau berbalik dan ${way(side)} jadi ${range(rule)}, dibeli sekitar ${count(n)} kontrak ${way(side)} (${money(cost)}).` :
    "Saldonya tidak cukup untuk membalik lagi.");
}

/* Satu baris pembelian: jumlah, batang modal, keterangan, modal. */
function rung(kind, label, note, cost, top) {
  const e = el("div", "rung " + kind), track = el("p"), bar = el("i");
  bar.style.width = Math.max(2, cost / top * 100) + "%"; track.append(bar, el("span", "", note));
  e.append(el("b", "", label), track, el("b", "", money(cost)));
  return e;
}

function fill() {
  const {now, runs, last} = game, gain = now.balance - now.start, deals = now.open?.deals || [];
  $("bet").className = "card " + (gain < 0 ? "d" : "u"); $("betL").className = "live " + (gain < 0 ? "d" : "u");
  set($("betB"), money(now.balance)); set($("betG"), usd(gain)); set($("betT"), story(now));
  const top = Math.max(...deals.map(d => d.cost), ...now.next.map(s => s[2]));
  $("rungs").replaceChildren(...deals.map((d, i) => rung(tone(d.side) + (i === deals.length - 1 ? " last" : ""), `${way(d.side)} ${count(d.count)}×`, cent(d.price), d.cost, top)),
    ...now.next.map(([side, n, cost, win, enough]) => rung(enough ? "nanti" : "kurang", `${side ? way(side) + " " : ""}${count(n)}×`, enough ? usd(win) : "saldo kurang", cost, top)));
  facts("facts", [
    ["Ronde untung", now.n ? `${count(now.win)} dari ${count(now.n)} (${Math.round(now.win / now.n * 100)}%)` : "belum ada"],
    ["Rata-rata per ronde", now.n ? usd(game.total / now.n) : "belum ada"], ["Rugi terbesar satu ronde", game.worst < 0 ? usd(game.worst) : "belum ada"],
    ["Pembelian terbanyak satu ronde", count(game.longest)], ["Saldo habis", `${count(now.empty)} kali`]]);
  const [least, win, plus, minus, ...left] = PAST.reduce((a, b) => Math.abs(b[0] - now.target) < Math.abs(a[0] - now.target) ? b : a);
  set($("pastT"), money(least));
  facts("past", [[`${win} dari 100 ronde untung`, "+" + about(plus)], [`${100 - win} dari 100 ronde rugi`, about(minus)], ["Hasil akhirnya", about(plus + minus)],
    ...left.map((v, i) => [`Saldo $100 sesudah ${[1, 3, 7][i]} hari`, about(v)])]);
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

export function update(data, rows) {
  game = data; if (!game) return;
  row = game.now.open ? rows.find(r => r.ticker === game.now.open.ticker) : rows.find(r => r.coin === "BTC");
  const k = JSON.stringify(game); if (shown && k !== key) { key = k; fill(); }
}
export function show(on) {
  shown = on; $("martingale").hidden = !on; key = "";
  if (on && game) fill();
}
export function frame(t) {
  if (!game) return;
  const {open: o, rule} = game.now, left = (o ? o.close : row ? row.close : 0) - t, at = row && (row.twap ?? row.spot);
  const live = o && left > 0 && at != null && row.strike, up = live && at >= row.strike;
  set($("betR"), !o ? wait(left, rule) : left <= 0 ? "Ronde selesai, menunggu hasil resmi." :
    `Sisa ${clock(left)}. ` + (row ? `UP ${cent(row.up)}, DOWN ${cent(row.down)}.` : ""));
  set($("betP"), live ? ` BTC ${price(at, row.digits)}, target ${price(row.strike, row.digits)}: sementara ` : "");
  set($("betV"), live ? up ? "UP" : "DOWN" : ""); $("betV").className = up ? "up" : "down";
}
