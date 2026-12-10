// PENGAMAN SNIPER "DATA SEGAR": sebelum menembak, cek ulang dengan harga per detik TERBARU.
//
// Model utama memperkirakan volatilitas dari candle 1 menit (2 jam terakhir). Saat harga sedang bergerak
// cepat, perkiraan itu terlambat dan bot bisa "yakin 99.9%" padahal harga sedang menuju batas. Pengaman ini:
//  1. Menghitung ulang TWAP berjalan dan batas rata-rata sisa detik dari data per detik terbaru.
//  2. Ruang aman = jarak harga sekarang ke batas itu, diukur dengan volatilitas 1 DETIK terakhir (75 dtk)
//     atau volatilitas model bila lebih besar. Terlalu sempit (z < minZ) = tidak menembak.
//  3. Arah harga: bila dalam momentumSec detik terakhir harga sudah bergerak ke arah batas sebesar
//     >= momentumFrac x ruang aman, tidak menembak (harga sedang berbalik).
// Fungsi murni: dipakai bot (data stream/REST) dan laporan `cek-pengaman` (data REST historis).

/**
 * @param {object} a
 * @param {number[]} a.closes   harga penutupan tiap detik; closes[i] = detik yang mulai di fromMs + i*1000
 * @param {number} a.fromMs     awal closes (kelipatan 1000)
 * @param {number} a.nowMs      saat memutuskan; hanya detik yang sudah selesai sebelum nowMs yang dipakai
 * @param {number} a.endMs      waktu tutup market
 * @param {number} a.strike     harga acuan
 * @param {'up'|'down'} a.side  sisi yang akan dibeli
 * @param {number} [a.avgSec=60] panjang jendela TWAP resmi
 * @param {number} [a.sigmaFloor=0] volatilitas per detik minimum (mis. dari model)
 */
export function freshCheck({ closes, fromMs, nowMs, endMs, strike, side, avgSec = 60, sigmaFloor = 0, minZ = 5, momentumSec = 10, momentumFrac = 0.3 }) {
  if (!Array.isArray(closes) || !(strike > 0) || (side !== 'up' && side !== 'down')) return null;
  const k = Math.min(closes.length, Math.floor((nowMs - fromMs) / 1000)); // detik yang sudah selesai
  if (k < 2 || closes.slice(0, k).some((c) => !(c > 0))) return null;
  const up = side === 'up';
  const pNow = closes[k - 1];
  // TWAP berjalan dari data segar
  const winStart = endMs - avgSec * 1000;
  const iWin = Math.round((winStart - fromMs) / 1000);
  if (iWin < 0) return null;
  const knownCount = Math.max(0, Math.min(avgSec, k - iWin));
  let knownSum = 0;
  for (let i = iWin; i < iWin + knownCount; i++) knownSum += closes[i];
  const rem = avgSec - knownCount;
  if (rem <= 0) {
    const won = up ? knownSum / avgSec >= strike : knownSum / avgSec < strike;
    return { ok: won, code: won ? null : 'lost', z: won ? Infinity : -Infinity, room: 0, roomPct: 0, rem: 0, knownCount, pNow, sigma: 0, move: 0, moveFrac: 0, reason: won ? 'hasil sudah pasti' : 'TWAP sudah di sisi kalah' };
  }
  // Rata-rata sisa detik harus melewati batas ini agar sisi yang dibeli kalah
  const thr = (avgSec * strike - knownSum) / rem;
  const room = up ? pNow - thr : thr - pNow;
  // Volatilitas per detik dari 75 detik terakhir (atau volatilitas model bila lebih besar)
  let s2 = 0;
  let n = 0;
  for (let i = Math.max(1, k - 75); i < k; i++) {
    const r = Math.log(closes[i] / closes[i - 1]);
    s2 += r * r;
    n++;
  }
  const sigma = Math.max(n ? Math.sqrt(s2 / n) : 0, sigmaFloor > 0 ? sigmaFloor : 0);
  // Simpangan baku rata-rata `rem` detik berikutnya (random walk dari harga sekarang)
  const sd = pNow * sigma * Math.sqrt(((rem + 1) * (2 * rem + 1)) / (6 * rem));
  const z = sd > 0 ? room / sd : room > 0 ? Infinity : -Infinity;
  // Gerak harga ke arah batas dalam momentumSec detik terakhir (positif = melawan sisi yang dibeli)
  const j = k - 1 - momentumSec;
  const move = j >= 0 ? (up ? closes[j] - pNow : pNow - closes[j]) : 0;
  const moveFrac = room > 0 ? move / room : move > 0 ? Infinity : 0;
  const pct = (x) => `${((x / strike) * 100).toFixed(3)}%`;
  const base = { z, room, roomPct: (room / strike) * 100, rem, knownCount, pNow, sigma, move, moveFrac };
  if (room <= 0) return { ...base, ok: false, code: 'fresh_room', reason: `harga terbaru ${pNow} sudah di sisi kalah untuk ${rem} dtk tersisa (batas rata-rata ${thr.toFixed(6)})` };
  if (move > 0 && moveFrac >= momentumFrac) {
    return { ...base, ok: false, code: 'fresh_move', reason: `harga bergerak ${pct(move)} ke arah batas dalam ${momentumSec} dtk (= ${Math.round(moveFrac * 100)}% dari ruang aman ${pct(room)})` };
  }
  if (z < minZ) return { ...base, ok: false, code: 'fresh_z', reason: `ruang aman ${pct(room)} hanya ${z.toFixed(1)}σ dari gerak 1 dtk terakhir (perlu ${minZ}σ, sisa ${rem} dtk)` };
  return { ...base, ok: true, code: null, reason: `aman: ruang ${pct(room)} = ${z === Infinity ? '∞' : z.toFixed(1)}σ` };
}
