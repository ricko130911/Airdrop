// XP MUSIM Unhedged: 10 XP untuk setiap $1 fee yang dibayar (beli & jual yang tereksekusi di order book).
// Musim = satu bulan kalender UTC. Hadiah level dibayar saat ambang XP kumulatif tercapai.
// Perkiraan dari fee di GET /api/v1/trades (website bisa sedikit beda karena kredit fee / market dibatalkan).

export const XP_PER_USD_FEE = 10;
export const LEVELS = [
  { level: 1, name: 'Warrior', xp: 200, reward: 10 },
  { level: 2, name: 'Elite', xp: 600, reward: 20 },
  { level: 3, name: 'Master', xp: 1400, reward: 40 },
  { level: 4, name: 'Grandmaster', xp: 3000, reward: 80 },
  { level: 5, name: 'Epic', xp: 6000, reward: 150 },
  { level: 6, name: 'Legend', xp: 10000, reward: 200 },
  { level: 7, name: 'Mythic', xp: 16000, reward: 300 },
  { level: 8, name: 'Mythical Honor', xp: 25000, reward: 450 },
  { level: 9, name: 'Mythical Glory', xp: 40000, reward: 750 },
  { level: 10, name: 'Mythical Glory', xp: 60000, reward: 1000 },
];

/** Level saat ini, total hadiah yang sudah didapat, dan level berikutnya. */
export function levelInfo(xp) {
  const reached = LEVELS.filter((l) => xp >= l.xp);
  const cur = reached.at(-1) ?? null;
  return {
    level: cur?.level ?? 0,
    levelName: cur?.name ?? '',
    earned: reached.reduce((s, l) => s + l.reward, 0),
    floorXp: cur?.xp ?? 0,
    next: LEVELS.find((l) => xp < l.xp) ?? null,
  };
}

/** Awal & akhir musim (bulan kalender UTC) untuk waktu `nowMs`. */
export function seasonBounds(nowMs) {
  const d = new Date(nowMs);
  return { startMs: Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1), endMs: Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1) };
}

/** Fee yang dibayar dari baris /trades (dedup per fill_id). Fee negatif = dibayar. */
export function feesFromTrades(rows) {
  const seen = new Set();
  let paidNeg = 0;
  let abs = 0;
  let volume = 0;
  let fills = 0;
  for (const t of rows ?? []) {
    const id = t.fill_id ?? `${t.market_id}:${t.trade_id}:${t.order_id}:${t.exec_id}`;
    if (seen.has(id)) continue;
    seen.add(id);
    fills++;
    const fee = Number(t.fee) || 0;
    if (fee < 0) paidNeg += -fee;
    abs += Math.abs(fee);
    volume += Math.abs(Number(t.quote_quantity)) || (Number(t.price) || 0) * (Number(t.qty) || 0);
  }
  // Konvensi Unhedged: fee dibayar ditulis negatif. Bila semua positif, anggap itu fee yang dibayar.
  const fee = paidNeg > 0 ? paidNeg : abs;
  return { fee, fills, volume };
}

/** Ringkasan XP satu akun: level, kekurangan ke level berikutnya, laju, perkiraan akhir musim. */
export function xpReport({ fee, fills = 0, volume = 0, nowMs = Date.now() }) {
  const { startMs, endMs } = seasonBounds(nowMs);
  const xp = fee * XP_PER_USD_FEE;
  const info = levelInfo(xp);
  const daysIn = Math.max((nowMs - startMs) / 86_400_000, 1 / 24);
  const daysLeft = Math.max((endMs - nowMs) / 86_400_000, 0);
  const pace = xp / daysIn;
  const projXp = xp + pace * daysLeft;
  const proj = levelInfo(projXp);
  const needXp = info.next ? info.next.xp - xp : 0;
  const etaMs = info.next && pace > 0 ? nowMs + (needXp / pace) * 86_400_000 : null;
  return {
    xp,
    fee,
    fills,
    volume,
    feePerUsd: volume > 0 ? fee / volume : null,
    ...info,
    needXp,
    needFee: needXp / XP_PER_USD_FEE,
    pace,
    etaMs: etaMs !== null && etaMs < endMs ? etaMs : null,
    projXp,
    proj,
    daysIn,
    daysLeft,
    // fee sejak level terakhir: baru kembali 50% bila level berikutnya tercapai sebelum musim berakhir
    pendingFee: (xp - info.floorXp) / XP_PER_USD_FEE,
  };
}

const n1 = (x) => x.toLocaleString('id-ID', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const usd = (x) => `$${x.toFixed(2)}`;
const ddmm = (ms) => new Date(ms).toISOString().slice(5, 10).split('-').reverse().join('/');
const date = (ms) => ddmm(ms + 7 * 3600_000); // tanggal WIB

export function formatXp(rows, nowMs = Date.now()) {
  const { startMs, endMs } = seasonBounds(nowMs);
  const month = new Date(startMs).toLocaleString('id-ID', { month: 'long', year: 'numeric', timeZone: 'UTC' });
  const daysIn = (nowMs - startMs) / 86_400_000;
  const L = [
    `XP MUSIM ${month} (perkiraan dari fee asli di Unhedged: 10 XP per $1 fee)`,
    `Hari ke-${daysIn.toFixed(1)} · sisa ${((endMs - nowMs) / 86_400_000).toFixed(1)} hari · musim selesai ${ddmm(endMs - 1)} 23:59 UTC`,
  ];
  let earned = 0;
  let projEarned = 0;
  for (const r of rows) {
    L.push('');
    if (r.error) {
      L.push(`${r.name}: tidak bisa dibaca (${r.error})`);
      continue;
    }
    earned += r.earned;
    projEarned += r.proj.earned;
    L.push(
      `${r.name}: ${n1(r.xp)} XP (fee ${usd(r.fee)} dari ${r.fills} fill` +
        (r.feePerUsd !== null ? `, ${(r.feePerUsd * 100).toFixed(2)}% dari volume ${usd(r.volume)}` : '') +
        `) · Level ${r.level}${r.levelName ? ' ' + r.levelName : ''} · hadiah didapat ${usd(r.earned)}`,
    );
    if (r.next) {
      L.push(
        `  Berikutnya Level ${r.next.level} ${r.next.name} (${r.next.xp} XP, +${usd(r.next.reward)}): kurang ${n1(r.needXp)} XP = ${usd(r.needFee)} fee` +
          ` · laju ${n1(r.pace)} XP/hari → ${r.etaMs ? '±' + date(r.etaMs) + ' WIB' : 'tidak tercapai bulan ini'}`,
      );
    }
    L.push(
      `  Perkiraan akhir bulan: ${n1(r.projXp)} XP → Level ${r.proj.level}, hadiah ${usd(r.proj.earned)}` +
        (r.proj.next ? ` (Level ${r.proj.next.level} butuh ${r.proj.next.xp} XP)` : ''),
    );
  }
  L.push(
    '',
    `SEMUA AKUN: hadiah sudah didapat ${usd(earned)} · perkiraan sampai akhir bulan ${usd(projEarned)}`,
    '',
    'Catatan: setiap level mengembalikan tepat 50% fee (Level 1: fee $20 → $10, Level 2: fee $60 → total $30, dst).',
    'Bertransaksi hanya demi XP tetap rugi: bayar $1 fee, kembali $0,50. XP hanya bonus dari transaksi yang memang untung.',
    'Fee sesudah level terakhir baru kembali bila level berikutnya tercapai sebelum akhir bulan (XP musim mulai dari 0 tiap bulan).',
  );
  return L.join('\n');
}
