// Alat bantu bersama untuk app.js dan brain.js.
export const $ = id => document.getElementById(id);
export const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};
export const set = (e, t) => { if (e.textContent !== t) e.textContent = t; };
export const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
const COLOR = {BTC: "#ff9f1c", ETH: "#8c8cff", SOL: "#c06bff", XRP: "#4fc3ff", DOGE: "#ffd23f",
  BNB: "#f5c518", HYPE: "#5cffd6", ZEC: "#ffb84d", NEAR: "#3dff9e", GOLD: "#ffd700",
  SILVER: "#d5dcf5", WTI: "#ff7a59", BRENT: "#ff7a59", NATGAS: "#59c8ff", INX: "#6ea8ff", NDQ: "#5effe0"};
const NAME = {BTC: "Bitcoin", ETH: "Ethereum", SOL: "Solana", XRP: "XRP", DOGE: "Dogecoin", BNB: "BNB",
  HYPE: "Hyperliquid", ZEC: "Zcash", NEAR: "NEAR", ADA: "Cardano", BCH: "Bitcoin Cash", TON: "TON",
  GOLD: "Emas", SILVER: "Perak", PLATINUM: "Platinum", PALLADIUM: "Paladium", COPPER: "Tembaga",
  COFFEE: "Kopi", NATGAS: "Gas alam", WTI: "Minyak WTI", BRENT: "Minyak Brent", INX: "S&P 500",
  NDQ: "Nasdaq 100", DJIA: "Dow Jones"};
const ORDER = Object.keys(NAME);
/* Nama tampilan dari ticker: KXBTC15M-... jadi BTC, KXBTC5M-... jadi BTC5m (sama seperti coin_of di bot). */
export const coinOf = t => { const s = t.split("-")[0].replace(/^KX/, ""); return s.endsWith("15M") ? s.slice(0, -3) : s.endsWith("5M") ? s.slice(0, -2) + "5m" : s; };
const five = c => c.endsWith("5m"), base = c => five(c) ? c.slice(0, -2) : c;
/* Urutan tampil: pasar 5 menit dulu, lalu menurut daftar nama di atas. */
export const rank = c => { const i = ORDER.indexOf(base(c)); return (i < 0 ? 99 : i) - (five(c) ? 100 : 0); };
export const color = c => COLOR[base(c)] || "#9fb4ff";
export const name = c => five(c) ? base(c) + " 5 menit" : NAME[c] || (/^[A-Z]{6}$/.test(c) ? c.slice(0, 3) + "/" + c.slice(3) : c);
export const short = c => five(c) ? short(base(c)) + " 5m" : c.length === 6 ? (c.startsWith("USD") ? c.slice(3) : c.slice(0, 3)) : c.slice(0, 4);
export const clock = s => String(s / 60 | 0).padStart(2, "0") + ":" + String(s % 60 | 0).padStart(2, "0");
const fmts = {};
export const price = (v, d) => v == null ? "–" :
  (fmts[d] ||= new Intl.NumberFormat("en-US", {minimumFractionDigits: d, maximumFractionDigits: d})).format(v);
export const cent = v => v == null ? "–" : (Math.round(v * 1000) / 10).toFixed(v * 100 % 1 > .04 && v * 100 % 1 < .96 ? 1 : 0) + "¢";
export const qty = n => n >= 1e6 ? (n / 1e6).toFixed(1) + "jt" : n >= 1e3 ? (n / 1e3).toFixed(1) + "rb" : n > 0 && n < 1 ? "<1" : Math.round(n) + "";
export const usd = v => (v < 0 ? "-$" : "+$") + Math.abs(v).toFixed(2);
export const sign = v => v < 0 ? "down" : v > 0 ? "up" : ""; // warna untung dan rugi
export const wib = (t, s) => new Date(t * 1000).toLocaleTimeString("id-ID",
  {hour: "2-digit", minute: "2-digit", second: s ? "2-digit" : undefined, timeZone: "Asia/Jakarta"});
// Tidak pernah menulis 100% atau 0%: hasil baru pasti setelah pasar selesai.
export const pct = (p, d = 0) => {
  if (p == null) return "–";
  const edge = 1 - .5 / 10 ** (d + 2), unit = (10 ** -d).toFixed(d);
  return p >= edge ? ">" + (100 - unit).toFixed(d) + "%" : p <= 1 - edge ? "<" + unit + "%" : (p * 100).toFixed(d) + "%";
};
export const signed = (v, d = 1) => {
  const t = Math.abs(v).toFixed(d);
  return (+t === 0 ? "" : v < 0 ? "-" : "+") + t;
};
export const count = n => Math.round(n).toLocaleString("en-US"); // sama seperti harga di Kalshi
/* Arah bot: [kelas panah, tulisan, warna]. */
export const lead = p => p == null ? ["none", "menunggu", "--dim"] :
  p >= .55 ? ["", "UP " + pct(p), "--up"] : p <= .45 ? ["dn", "DOWN " + pct(1 - p), "--down"] : ["none", "Seimbang", "--gold"];
/* Kesimpulan jujur dari skor lawan harga pasar: [tulisan, kelas]. */
export const verdict = (n, t, need = 3) => n < 200 ? ["Mengumpulkan bukti", "gold"] : t >= need ? ["Terbukti lebih tepat", "up"] :
  t >= 2 ? ["Ada tanda unggul", "up"] : t <= -2 ? ["Kalah tepat dari pasar", "down"] : ["Setara pasar", "gold"];
/* Pilihan terakhir pengunjung, diingat oleh browsernya. */
export const keep = (k, v) => {
  try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch { return null; }
};
