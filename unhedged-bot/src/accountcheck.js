// Cek status akun (hanya MEMBACA): kolom status / verifikasi / pembatasan yang diberikan API Unhedged
// lewat GET /api/v1/users/me dan GET /api/v1/balance. Tidak pernah memanggil endpoint penarikan:
// API key bot sengaja TANPA scope balance:withdraw, dan script tidak bisa membuka blokir dari sisi Unhedged.
//
// Data pribadi tidak dicetak: email, nama, telepon, alamat dompet, id, token, dll. hanya disebut nama kolomnya.

const STATUS_KEY =
  /withdraw|deposit|kyc|verif|status|state|restrict|block|ban(ned)?\b|suspend|frozen|freeze|lock|limit|enabled|disabled|active|flag|tier|level|role|review|risk|compliance|allow|permission|scope|eligib|sanction|hold|pending|reason|banned|closed|deleted|created/i;
const BOOL_PREFIX = /^(is|can|has|should)[A-Z_]/;
const SENSITIVE_KEY =
  /e-?mail|phone|mobile|address|wallet|(^|[_.])addr|(^|user|display|full|first|last|real|legal|nick)_?name$|^name$|firstname|lastname|birth|dob|passport|document|selfie|photo|avatar|image|url|link|ip(_?addr)?$|token|secret|password|pass(word)?$|(api|private|access|refresh|secret)_?key|referr|invite|(^|_)id$|[a-z]Id$|uuid|hash|signature|telegram|twitter|discord|google|apple|street|city|zip|postal|country|nationality/i;
const ADDRESS_LIKE = /^(0x)?[0-9a-fA-F]{24,}$|^[1-9A-HJ-NP-Za-km-z]{25,}$/;

const MAX_DEPTH = 5;

function lastKey(path) {
  const parts = path.split('.');
  return parts[parts.length - 1].replace(/\[\d+\]$/, '');
}

function sensitivePath(path) {
  return path.split('.').some((p) => SENSITIVE_KEY.test(p.replace(/\[\d+\]$/, '')));
}

function statusPath(path) {
  return path.split('.').some((p) => {
    const k = p.replace(/\[\d+\]$/, '');
    return STATUS_KEY.test(k) || BOOL_PREFIX.test(k);
  });
}

function safeString(v) {
  return typeof v === 'string' && v.length <= 60 && !v.includes('@') && !ADDRESS_LIKE.test(v.trim()) && !/https?:\/\//i.test(v);
}

/**
 * Pisahkan kolom profil menjadi yang aman ditampilkan (status/izin) dan yang hanya disebut namanya.
 * @returns {{shown: {path: string, value: any}[], hidden: string[]}}
 */
export function profileFacts(obj, prefix = '') {
  const shown = [];
  const hidden = [];
  const walk = (v, path, depth) => {
    if (v !== null && typeof v === 'object') {
      if (depth >= MAX_DEPTH) {
        hidden.push(path);
        return;
      }
      if (Array.isArray(v)) {
        if (v.every((x) => x === null || ['string', 'number', 'boolean'].includes(typeof x))) {
          // Daftar sederhana (mis. scope / izin) — tampilkan bila nama kolomnya status & isinya aman
          if (path && statusPath(path) && !sensitivePath(path) && v.length <= 20 && v.every((x) => typeof x !== 'string' || safeString(x))) {
            shown.push({ path, value: v });
          } else hidden.push(path);
          return;
        }
        v.slice(0, 5).forEach((x, i) => walk(x, `${path}[${i}]`, depth + 1));
        if (v.length > 5) hidden.push(`${path}[5..${v.length - 1}]`);
        return;
      }
      const entries = Object.entries(v);
      if (!entries.length && path) {
        if (statusPath(path) && !sensitivePath(path)) shown.push({ path, value: {} });
        else hidden.push(path);
        return;
      }
      for (const [k, x] of entries) walk(x, path ? `${path}.${k}` : k, depth + 1);
      return;
    }
    if (!path) return;
    const sens = sensitivePath(path);
    const isStatus = statusPath(path);
    // Boolean tidak bisa membocorkan data pribadi → selalu boleh tampil
    if (typeof v === 'boolean') shown.push({ path, value: v });
    else if (sens) hidden.push(path);
    else if (!isStatus) hidden.push(path);
    else if (v === null || v === undefined) shown.push({ path, value: null });
    else if (typeof v === 'number') shown.push({ path, value: v });
    else if (safeString(v)) shown.push({ path, value: v });
    else hidden.push(path);
  };
  walk(obj, prefix, 0);
  return { shown, hidden };
}

function fmtValue(v) {
  if (v === null || v === undefined) return 'kosong (null)';
  if (Array.isArray(v)) return v.length ? v.join(', ') : '(daftar kosong)';
  if (typeof v === 'object') return '{}';
  return String(v);
}

const WITHDRAW = /withdraw|payout|cash_?out/i;

/**
 * Ambil profil & saldo satu akun (GET saja).
 * @param {{me: () => Promise<any>, balance: () => Promise<any>}} api
 */
export async function checkAccount(api) {
  const out = {};
  try {
    out.me = profileFacts(await api.me());
  } catch (e) {
    out.meError = e?.message ?? String(e);
  }
  try {
    const bal = await api.balance();
    out.balance = profileFacts(bal, '');
    const b = bal?.balance ?? bal ?? {};
    out.available = Number(b.available);
    out.total = Number(b.total);
    // Saldo: angka biasa (available/total/locked…) aman ditampilkan
    const extra = [];
    const walk = (v, path) => {
      if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
        for (const [k, x] of Object.entries(v)) walk(x, path ? `${path}.${k}` : k);
      } else if (typeof v === 'number' || (typeof v === 'string' && /^-?\d+(\.\d+)?$/.test(v))) extra.push({ path, value: v });
    };
    walk(bal, '');
    out.balanceNumbers = extra;
  } catch (e) {
    out.balanceError = e?.message ?? String(e);
  }
  return out;
}

/**
 * @param {{name: string, error?: string, me?: {shown, hidden}, meError?: string, balance?: {shown, hidden}, balanceError?: string, balanceNumbers?: {path, value}[]}[]} rows
 */
export function formatAccountCheck(rows) {
  const lines = [];
  lines.push('CEK STATUS AKUN (hanya membaca data dari API Unhedged; email/nama/alamat/id disembunyikan)');
  const perPath = new Map(); // path -> Map(akun -> nilai)
  let anyWithdrawField = false;
  for (const r of rows) {
    lines.push('');
    lines.push(`== ${r.name} ==`);
    if (r.error) {
      lines.push(`  ${r.error}`);
      continue;
    }
    if (r.meError) lines.push(`  Profil (/users/me): GAGAL dibaca — ${r.meError}`);
    else if (r.me) {
      const n = r.me.shown.length + r.me.hidden.length;
      lines.push(`  Profil (/users/me): ${n} kolom`);
      if (r.me.shown.length) {
        lines.push('  Kolom status / izin:');
        for (const f of r.me.shown) {
          lines.push(`    ${f.path}: ${fmtValue(f.value)}`);
          if (!perPath.has(f.path)) perPath.set(f.path, new Map());
          perPath.get(f.path).set(r.name, fmtValue(f.value));
          if (WITHDRAW.test(f.path)) anyWithdrawField = true;
        }
      } else lines.push('  Kolom status / izin: TIDAK ADA di profil');
      if (r.me.hidden.length) lines.push(`  Kolom lain (isi disembunyikan): ${r.me.hidden.join(', ')}`);
      if (r.me.hidden.some((p) => WITHDRAW.test(p))) anyWithdrawField = true;
    }
    if (r.balanceError) lines.push(`  Saldo (/balance): GAGAL dibaca — ${r.balanceError}`);
    else if (r.balance) {
      const nums = (r.balanceNumbers ?? []).map((f) => `${f.path}=${f.value}`).join(' · ');
      lines.push(`  Saldo: ${nums || '-'}`);
      const flags = r.balance.shown.filter((f) => typeof f.value !== 'number' && !(r.balanceNumbers ?? []).some((x) => x.path === f.path));
      for (const f of flags) {
        lines.push(`    ${f.path}: ${fmtValue(f.value)}`);
        if (WITHDRAW.test(f.path)) anyWithdrawField = true;
      }
      // Angka jumlah/biaya penarikan BUKAN tanda izin/blokir; hanya ringkas sebagai riwayat
      const num = (k) => {
        const f = (r.balanceNumbers ?? []).find((x) => lastKey(x.path) === k);
        return f ? Number(f.value) : NaN;
      };
      const done = num('totalWithdrawn');
      const held = num('lockedWithdraws');
      if (Number.isFinite(done) || Number.isFinite(held)) {
        lines.push(
          `  Penarikan: ${Number.isFinite(done) ? `pernah berhasil ditarik $${done.toFixed(2)}` : '-'}` +
            ` · ${Number.isFinite(held) ? (held > 0 ? `SEDANG TERTAHAN/DIPROSES $${held.toFixed(2)}` : 'tidak ada yang tertahan') : '-'}`,
        );
      }
    }
  }

  const named = rows.filter((r) => r.me && !r.error && !r.meError).map((r) => r.name);
  if (named.length > 1) {
    const diffs = [];
    for (const [path, vals] of perPath) {
      if (/created|updated|last|seen|login/i.test(path)) continue; // tanggal wajar beda tiap akun
      const all = named.map((n) => vals.get(n) ?? '(tidak ada)');
      if (new Set(all).size > 1) diffs.push(`  ${path}: ${named.map((n, i) => `${n}=${all[i]}`).join(' · ')}`);
    }
    lines.push('');
    if (diffs.length) {
      lines.push('BEDA ANTAR AKUN (petunjuk akun mana yang dibatasi):');
      lines.push(...diffs);
    } else lines.push('Kolom status sama di semua akun (tidak ada petunjuk akun mana yang dibatasi dari data API).');
  }

  lines.push('');
  if (anyWithdrawField) {
    lines.push('Ada kolom izin/status penarikan di atas — itu status yang dilihat Unhedged; ALASANNYA tetap hanya bisa dari support.');
  } else {
    lines.push('API tidak memberi tanda izin/blokir penarikan (hanya angka jumlah & biaya). Blokir "Withdrawals are unavailable"');
    lines.push('diputuskan di sisi Unhedged;');
    lines.push('alasan & cara membukanya hanya bisa dari support Unhedged (script tidak bisa membuka atau melewatinya).');
  }
  lines.push('Catatan: perintah ini hanya GET /users/me dan GET /balance — tidak menarik dana, tidak mengubah apa pun.');
  return lines.join('\n');
}
