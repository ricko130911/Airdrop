// Kurs USD -> IDR untuk tampilan rupiah di ringkasan Telegram.
// Sumber gratis tanpa API key, dicoba berurutan. USD_IDR di .env (> 0) = kurs tetap, tanpa internet.
//  1. Indodax USDT/IDR: harga real-time dolar digital di bursa Indonesia (berubah tiap saat)
//  2. open.er-api.com & frankfurter.app: kurs resmi USD/IDR (diperbarui sekali sehari), sebagai cadangan

const SOURCES = [
  { name: 'Indodax USDT/IDR', url: 'https://indodax.com/api/ticker/usdtidr', pick: (j) => j?.ticker?.last },
  { name: 'open.er-api.com', url: 'https://open.er-api.com/v6/latest/USD', pick: (j) => j?.rates?.IDR },
  { name: 'frankfurter.app', url: 'https://api.frankfurter.app/latest?from=USD&to=IDR', pick: (j) => j?.rates?.IDR },
];

/** Format rupiah gaya Indonesia: 1234567.8 -> "Rp 1.234.568" (bertanda bila sign = true). */
export function formatIdr(x, sign = false) {
  if (!Number.isFinite(x)) return '-';
  const n = Math.round(Math.abs(x))
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  return `${x < 0 && Math.round(Math.abs(x)) > 0 ? '−' : sign && x > 0 ? '+' : ''}Rp ${n}`;
}

export class UsdIdrRate {
  /**
   * @param {{fixed?: number, fetchImpl?: typeof fetch, ttlMs?: number, log?: any}} o
   */
  constructor({ fixed = 0, fetchImpl = globalThis.fetch, ttlMs = 30 * 60_000, minIntervalMs = 20_000, log = null } = {}) {
    this.minIntervalMs = minIntervalMs; // jangan ambil ulang lebih sering dari ini
    this.lastTry = 0;
    this.fixed = fixed > 0 ? fixed : 0;
    this.fetchImpl = fetchImpl;
    this.ttlMs = ttlMs;
    this.log = log;
    this.rate = this.fixed || null;
    this.source = this.fixed ? 'USD_IDR (.env)' : null;
    this.at = this.fixed ? Date.now() : 0;
    this.timer = null;
  }

  /** Ambil kurs terbaru. Bila semua sumber gagal, kurs terakhir tetap dipakai. */
  async refresh() {
    if (this.fixed) return this.rate;
    if (Date.now() - this.lastTry < this.minIntervalMs) return this.rate;
    this.lastTry = Date.now();
    for (const s of SOURCES) {
      try {
        const res = await this.fetchImpl(s.url, { signal: AbortSignal.timeout(8000) });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const v = Number(s.pick(await res.json()));
        // Batas wajar agar data rusak tidak dipakai
        if (!(v > 5000 && v < 50000)) throw new Error(`kurs tidak wajar: ${v}`);
        this.rate = v;
        this.source = s.name;
        this.at = Date.now();
        this.log?.debug?.(`Kurs USD/IDR: ${formatIdr(v)} (${s.name})`);
        if (!this.logged) this.log?.info?.(`Kurs USD/IDR: ${formatIdr(v)} (${s.name})`);
        this.logged = true;
        return v;
      } catch (e) {
        // Peringatan cukup sekali per sumber agar log tidak penuh bila sumber itu terus gagal
        this.warned ??= new Set();
        if (!this.warned.has(s.name)) this.log?.warn?.(`Kurs dari ${s.name} gagal: ${e.message}`);
        this.warned.add(s.name);
      }
    }
    return this.rate;
  }

  /** Perbarui otomatis secara berkala (tidak menahan proses tetap hidup). */
  start() {
    this.refresh().catch(() => {});
    if (this.fixed) return;
    this.timer = setInterval(() => this.refresh().catch(() => {}), this.ttlMs);
    this.timer.unref?.();
  }

  stop() {
    clearInterval(this.timer);
  }
}
