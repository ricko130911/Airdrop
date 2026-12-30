// Halaman "Martingale": simulasi dengan uang mainan di BTC 15 menit.
import {$, el, set, clock, color, price, cent, count, usd, wib} from "./util.js";
import {cash, touch} from "./brain.js";

const WORD = {salah: "salah", jalan: "berjalan", nanti: "", kurang: "saldo kurang"};
const money = v => "$" + v.toFixed(2), way = s => s === "yes" ? "UP" : "DOWN", tone = s => s === "yes" ? "up" : "down";
let game = null, row = null, key = "", shown = false;

const draw = () => { if (game && shown) cash("game", game.score, game.now.start, color("BTC")); };
touch("game", draw);
new ResizeObserver(draw).observe($("game").parentNode);

/* Apa yang sedang dan akan dibeli, dengan kalimat biasa. */
function story({open: o, steps, balance, start}) {
  const i = steps.findIndex(s => s[2] !== "salah"), [n, cost, state] = steps[i], lost = steps.slice(0, i).reduce((a, s) => a + s[1], 0);
  if (o) {
    const [more, need, next] = steps[i + 1];
    return `Langkah ${i + 1}: ${count(n)} kontrak ${way(o.side)} di ${cent(o.price)}, modal ${money(cost)}. Kalau benar, untung ${money(n - cost - lost)}` +
      (lost ? ` sesudah menutup rugi ${money(lost)}. ` : ". ") + (next === "nanti" ? `Kalau salah, berikutnya sekitar ${count(more)} kontrak (${money(need)}).` :
      `Kalau salah, langkah berikutnya butuh sekitar ${money(need)}. Saldonya tidak cukup, jadi rugi ${money(lost + cost)} diterima.`);
  }
  if (state === "nanti") return `Berikutnya ${count(n)} kontrak (sekitar ${money(cost)}), begitu sisa waktu ronde 14:00.` + (lost ? ` Rugi yang harus ditutup ${money(lost)}.` : "");
  return !lost || balance < .53 ? `Saldo habis. Ronde berikutnya percobaan baru dengan saldo ${money(start)}.` :
    `Langkah berikutnya butuh sekitar ${money(cost)}, tapi saldonya tinggal ${money(balance)}. Rugi ${money(lost)} diterima, lalu mulai lagi dari 1 kontrak.`;
}

function fill() {
  const {now, runs, last} = game, gain = now.balance - now.start;
  $("bet").className = "card " + (gain < 0 ? "d" : "u"); $("betL").className = "live " + (gain < 0 ? "d" : "u");
  set($("betB"), money(now.balance)); set($("betG"), usd(gain)); set($("betT"), story(now));
  const top = Math.max(...now.steps.map(s => s[1])), rungs = $("rungs");
  rungs.replaceChildren(...now.steps.map(([n, cost, state]) => {
    const e = el("div", "rung " + state), track = el("p"), bar = el("i");
    bar.style.width = Math.max(2, cost / top * 100) + "%"; track.append(bar, el("span", "", WORD[state]));
    e.append(el("b", "", count(n) + "×"), track, el("b", "", money(cost)));
    return e;
  }));
  $("facts").replaceChildren(...[
    ["Benar", now.n ? `${count(now.win)} dari ${count(now.n)} (${Math.round(now.win / now.n * 100)}%)` : "belum ada"],
    ["Salah beruntun terpanjang", count(game.longest)], ["Pembelian terbesar", money(game.most)],
    ["Gagal menutup rugi", `${count(game.broke)} kali`], ["Saldo habis", `${count(now.empty)} kali`]].map(([a, b]) => {
    const e = el("div", "fact"); e.append(el("span", "dim", a), el("b", "", b)); return e;
  }));
  const day = t => new Date(t * 1000).toLocaleDateString("id-ID", {day: "numeric", month: "short", timeZone: "Asia/Jakarta"}) + " " + wib(t), run = runs.at(-1);
  set($("runs"), run ? `Percobaan ke-${now.empty + 1}, mulai ${day(run[0])} WIB, ${count(run[1])} pembelian selesai.` +
    (now.empty ? " Sebelumnya habis sesudah " + runs.slice(0, -1).map(r => count(r[1])).join(", ") + " pembelian." : "") : "Pembelian pertama begitu sisa waktu ronde 14:00.");
  $("rolls").replaceChildren(...last.map(t => {
    const e = el("div", "deal"), done = t.pnl != null;
    e.append(el("span", "dim num", wib(t.ts)), el("span", "num " + tone(t.side), `${way(t.side)} ${count(t.count)}×${cent(t.price)}`),
      el("span", "num " + (done ? t.pnl < 0 ? "down" : "up" : "gold"), done ? usd(t.pnl) : "berjalan"));
    return e;
  }), ...last.length ? [] : [el("p", "dim", "Belum ada.")]);
  draw();
}

export function update(data, rows) {
  game = data; if (!game) return;
  row = rows.find(r => r.ticker === game.now.open?.ticker);
  const k = JSON.stringify(game); if (shown && k !== key) { key = k; fill(); }
}
export function show(on) {
  shown = on; $("martingale").hidden = !on; key = "";
  if (on && game) fill();
}
export function frame(t) {
  const o = game?.now.open, rest = o ? Math.max(0, o.close - t) : 0, at = row && (row.twap ?? row.spot);
  const good = at != null && row.strike ? (at >= row.strike) === (o?.side === "yes") : null;
  set($("betR"), !o ? "" : rest ? `Sisa ${clock(rest)}.` : "Ronde selesai, menunggu hasil resmi.");
  set($("betP"), !rest || good == null ? "" : ` BTC ${price(at, row.digits)}, target ${price(row.strike, row.digits)}:`);
  set($("betV"), !rest || good == null ? "" : good ? " sementara benar" : " sementara salah"); $("betV").className = good ? "up" : "down";
}
