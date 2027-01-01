// Halaman "Martingale" di BTC 15 menit: uang mainan, atau uang asli kalau dinyalakan pemiliknya.
import {$, el, set, clock, color, price, cent, count, usd, sign, wib} from "./util.js";
import {cash, touch} from "./brain.js";

const money = v => "$" + v.toFixed(2), way = s => s === "yes" ? "UP" : "DOWN", tone = s => s === "yes" ? "up" : "down";
const pcs = n => Number.isInteger(n) ? count(n) : n.toFixed(2); // order asli bisa terisi pecahan
let game = null, row = null, pnl = null, key = "", shown = false;

const draw = () => { if (game && shown) cash("game", game.score, game.now.start, color("BTC"), game.now.real ? "mulai" : undefined); };
touch("game", draw);
new ResizeObserver(draw).observe($("game").parentNode);

const about = v => (v < 0 ? "-$" : "+$") + count(Math.abs(v));
const facts = (id, list) => $(id).replaceChildren(...list.map(([a, b]) => {
  const e = el("div", "fact"); e.append(el("span", "dim", a), el("b", "", b)); return e;
}));

/* Uang asli yang tidak akan membeli lagi sampai dinyalakan ulang. */
const over = r => r && ["untung", "habis", "salah"].includes(r.state);

/* Apa yang sudah dan akan dibeli, dengan kalimat biasa. */
function story({open: o, next, balance, start, target, rule: r, real}) {
  const [side, n, cost, then, enough] = next[0] || [];
  if (!o && over(real)) return real.state === "salah" ? "" : "Tidak ada ronde baru sampai dimulai lagi dengan perintah kbot asli martingale.";
  if (!o) return enough ? "Bot hanya membeli arah yang sudah kuat, biasanya sekitar 8 kali sehari. Ronde lain dilewati. " +
      `Yang dibeli ${count(n)} kontrak atau lebih (mulai ${money(cost)}), dengan untung bersih ${target > r.goal ? `${money(r.goal)} sampai ${money(target)}` : `paling sedikit ${money(r.goal)}`}. Satu ronde rugi paling banyak ${money(r.worst)}.` :
    start < r.least ? `Saldonya terlalu kecil: satu ronde perlu ${money(r.least)}.` :
    `Saldonya tinggal ${money(balance)}, tidak cukup untuk satu ronde. Ronde berikutnya percobaan baru dengan saldo ${money(start)}.`;
  const lose = usd(Math.min(o.up, o.down));
  if (o.locked) return `Flip pengaman sudah jalan: hasil ronde ini pasti ${lose}, UP atau DOWN.`;
  if (!next.length) return "Posisi ini ditahan sampai rondenya selesai.";
  return `Flip pengaman siap: kalau harga jual ${way(o.side)} tinggal ${cent(r.flip)} atau kurang sebelum sisa ${clock(r.last)}, bot membeli ${count(n)} kontrak ${way(side)}. ` +
    `Ruginya jadi sekitar ${usd(then)}, bukan ${lose}.`;
}

/* Syarat membeli dan keadaannya sekarang: [terpenuhi?, syaratnya, sekarang]. */
function terms(left, r, t) {
  const up = (row.up ?? 0) >= (row.down ?? 0), ask = up ? row.up : row.down, [ticker, ...since] = game.firm || [], from = ticker === row.ticker ? since[up ? 0 : 1] : null;
  const held = from ? Math.min(r.held, Math.max(0, t - from)) : 0;
  return [[left <= r.early && left >= r.late, `Sisa ${clock(r.early)} sampai ${clock(r.late)}`, left < r.late ? "sudah lewat" : clock(left)],
    [ask >= r.low && ask <= r.top, `Harga UP atau DOWN ${cent(r.low)}–${cent(r.top)}`, ask == null ? "–" : `${up ? "UP" : "DOWN"} ${cent(ask)}`],
    [held >= r.held, `Sudah ${cent(r.firm)} ke atas selama ${clock(r.held)}`, clock(held)]];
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
  const {now, runs, last} = game, {real, rule} = now, deals = now.open?.deals || [], next = over(real) ? [] : now.next;
  set($("betN"), real ? "Dengan uang asli. Batas ruginya sendiri, tidak dicampur dengan mode lain." : "Simulasi dengan uang mainan. Uang asli tidak dipakai di sini.");
  set($("betG"), real ? `batas rugi ${money(now.start)}` : `saldo mainan ${money(now.balance)}`);
  for (const [id, v] of [["betD", game.today], ["betA", now.balance - now.start]]) { set($(id), usd(v)); $(id).className = sign(v); }
  set($("liveN"), now.open ? "PnL live: nilai posisi di harga sekarang dikurangi modalnya. Hasil pastinya keluar sesudah ronde selesai." : "");
  set($("betS"), !real ? "" : [real.state !== "aktif" && real.why[0].toUpperCase() + real.why.slice(1) + ".", real.refused && `Order terakhir ditolak Kalshi: ${real.refused}.`].filter(Boolean).join(" "));
  set($("gameH"), real ? "Sisa batas rugi" : "Saldo martingale"); set($("betT"), story(now)); position(now.open, real);
  const top = Math.max(...deals.map(d => d.cost), ...next.map(s => s[2]));
  $("rungs").replaceChildren(...deals.map((d, i) => rung(tone(d.side) + (i === deals.length - 1 ? " last" : ""), `${way(d.side)} ${pcs(d.count)}×`, cent(d.price), d.cost, top)),
    ...next.map(([side, n, cost, then, enough]) => rung(enough ? "nanti" : "kurang", `${side ? way(side) + " " : ""}${count(n)}×`, !enough ? "saldo kurang" : (side ? "kalau flip " : "") + usd(then), cost, top)));
  facts("facts", [
    ["Ronde untung", now.n ? `${count(now.win)} dari ${count(now.n)} (${Math.round(now.win / now.n * 100)}%)` : "belum ada"],
    ["Rata-rata per ronde", now.n ? usd(game.total / now.n) : "belum ada"], ["Rugi terbesar satu ronde", game.worst < 0 ? usd(game.worst) : "belum ada"],
    ...!real ? [["Saldo habis", `${count(now.empty)} kali`]] : [["Berhenti sesudah untung", real.stop ? money(real.stop) : "tidak diatur"],
      ["Order terkirim, terisi", `${count(real.sent)}, ${count(real.filled)}`], ["Cocok dengan catatan Kalshi", `${count(real.same)} dari ${count(real.checked)}`]]]);
  const [goal, limit, win, plus, minus, broke, mid] = game.past, purse = real ? "batas rugi" : "saldo";
  set($("pastT"), `${goal > rule.goal ? `${money(rule.goal)} sampai ${money(goal)}` : money(goal)}, ${purse} $${limit}`);
  facts("past", [[`${win} dari 100 pembelian untung`, about(plus)], [`${100 - win} dari 100 pembelian rugi`, about(minus)], ["Hasil akhir 100 pembelian", about(plus + minus)],
    [`${purse[0].toUpperCase() + purse.slice(1)} habis dalam 30 hari`, `${broke} dari 100 kali`], ["Hasil yang di tengah sesudah 30 hari", about(mid)]]);
  const day = t => new Date(t * 1000).toLocaleDateString("id-ID", {day: "numeric", month: "short", timeZone: "Asia/Jakarta"}) + " " + wib(t), run = runs.at(-1);
  set($("runs"), run ? `Percobaan ke-${now.empty + 1}, mulai ${day(run[0])} WIB, ${count(run[1])} ronde selesai.` +
    (now.empty ? " Sebelumnya habis sesudah " + runs.slice(0, -1).map(r => count(r[1])).join(", ") + " ronde." : "") : "Belum ada pembelian.");
  $("rolls").replaceChildren(...last.map(t => {
    const e = el("div", "deal"), text = el("span", "", `Beli ${way(t.side)}${t.flip ? " lalu flip" : ""}, `);
    text.append(el("b", tone(t.result), way(t.result)), " benar");
    e.append(el("span", "dim num", wib(t.ts)), text, el("span", "num " + (t.pnl < 0 ? "down" : "up"), usd(t.pnl)));
    return e;
  }), ...last.length ? [] : [el("p", "dim", "Belum ada.")]);
  draw();
}

/* Selama belum membeli: kapan rondenya dilihat. */
const wait = (left, {early, late}) => left <= 0 ? "Menunggu ronde berikutnya." : left > early ? `Mulai dicari ${clock(left - early)} lagi.` :
  left < late ? "Ronde ini dilewati, menunggu ronde berikutnya." : "Sedang dicari: dibeli begitu ketiga syaratnya terpenuhi.";

export function update(data, rows, now) {
  game = data; pnl = now; if (!game) return;
  row = game.now.open ? rows.find(r => r.ticker === game.now.open.ticker) : rows.find(r => r.coin === "BTC");
  const k = JSON.stringify({...game, firm: 0}); if (shown && k !== key) { key = k; fill(); }
}
export function show(on) {
  shown = on; $("martingale").hidden = !on; key = "";
  if (on && game) fill();
}
export function frame(t) {
  if (!game) return;
  const {open: o, rule, real} = game.now, left = (o ? o.close : row ? row.close : 0) - t, at = row && (row.twap ?? row.spot);
  const live = o && left > 0 && at != null && row.strike, up = live && at >= row.strike, side = {up: "u", down: "d"}[sign(pnl ?? 0)] || "";
  const idle = !o && !over(real) && real?.state !== "jeda", look = idle && row && left > 0;
  set($("betB"), pnl == null ? "–" : usd(pnl)); $("betL").className = "live " + side; $("bet").className = "card " + side;
  $("terms").hidden = !look;
  if (look) terms(left, rule, t).forEach(([ok, what, value], i) => { const e = $("terms").children[i]; e.className = ok ? "ok" : ""; set(e.children[0], what); set(e.children[1], value); });
  set($("betR"), !o ? idle ? wait(left, rule) : "" : left <= 0 ? "Ronde selesai, menunggu hasil resmi." :
    `Sisa ${clock(left)}. ` + (row ? `UP ${cent(row.up)}, DOWN ${cent(row.down)}.` : ""));
  set($("betP"), live ? ` BTC ${price(at, row.digits)}, target ${price(row.strike, row.digits)}: sementara ` : "");
  set($("betV"), live ? up ? "UP" : "DOWN" : ""); $("betV").className = up ? "up" : "down";
}
