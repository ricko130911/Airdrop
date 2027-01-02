import { discoverMarkets, extractStrike, marketType, resolverInfo, bookTop, marketTakerFee, priceSourceOf, durationLabel } from './markets.js';
import { estimateVolatility, estimateDrift, probabilityUp, probabilityUpTwap, twapZ, brier } from './model.js';
import { decideOrderBook, decideParimutuel, parimutuelPools, completeSetArb, decideSnipe, decideOpener, decideCheap, CHEAP, priceMove, moveDir, feeFor, updateSnipeScan, describeSnipeScan, lockStability } from './strategy.js';
import { Learner, CHECKPOINTS, RECORD_VERSION, forEachRecord, isSettleRecord, tradesFromRecords } from './analytics.js';
import path from 'node:path';
import fs from 'node:fs';
import { escapeHtml as h } from './notify.js';
import { officialHistory } from './reconcile.js';
import { OpenerSmart, smartUsd } from './openersmart.js';
import { freshCheck } from './sniperguard.js';
import { discoverAccounts } from './summary.js';

/**
 * Berbalik murah: jendela sisa detik, yakin minimal model, harga maksimal (eksklusif), untung minimal per kontrak,
 * dan modal bayangan per pembelian. Aturannya di strategy.js (decideCheap), sama untuk bayangan & uang asli.
 */
export { CHEAP };

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fmt = (x, d = 3) => (x === null || x === undefined || !Number.isFinite(x) ? '-' : x.toFixed(d));
const usd = (x, sign = false) =>
  Number.isFinite(x) ? `${x < 0 ? '−' : sign && x > 0 ? '+' : ''}$${Math.abs(x).toFixed(2)}` : '-';

/** Jumlah saham: bulat tanpa desimal, pecahan 2 desimal (pembelian lewat website bisa pecahan). */
const fmtQty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : Number(q).toFixed(2));

/** Strategi yang dihitung sebagai hasil bot (bukan strategi lama 'model'). */
const BOT_STRATEGIES = ['sniper', 'sniper-probe', 'opener', 'late', 'cheap'];

/**
 * Harga TWAP untuk tampilan dashboard satu market.
 * - Di jendela rata-rata terakhir (60 detik sebelum tutup) = rata-rata RESMI yang sedang berjalan (penentu hasil),
 *   dari evaluasi bot terakhir di jendela itu.
 * - Sebelumnya = perkiraan: rata-rata harga per detik 60 detik terakhir aset itu.
 * - `live` (TWAP real-time dari stream bursa) diutamakan: diperbarui tiap detik sampai 60/60, dan `done`
 *   = market sudah tutup, angka akhir versi bot sudah lengkap sebelum Unhedged mengumumkan hasil.
 */
export function twapView({ endMs, avgSec = 60, lastEval = null, rolling = null, live = null, now = Date.now() }) {
  const winStart = endMs - avgSec * 1000;
  if (now >= winStart && live?.count > 0 && Number.isFinite(live.avg)) {
    return { avg: live.avg, seconds: Math.min(avgSec, live.seconds), window: avgSec, final: true, done: now >= endMs && live.seconds >= avgSec, live: true, at: live.at };
  }
  if (now >= winStart && lastEval?.knownCount > 0 && Number.isFinite(lastEval.knownAvg) && lastEval.at >= winStart) {
    return { avg: lastEval.knownAvg, seconds: Math.min(avgSec, lastEval.knownCount), window: avgSec, final: true, at: lastEval.at };
  }
  if (rolling && Number.isFinite(rolling.avg)) return { avg: rolling.avg, seconds: rolling.count, window: 60, final: false, ...(rolling.live ? { live: true } : {}), at: rolling.at };
  return null;
}

export class Bot {
  /**
   * @param {{cfg:any, api: import('./api.js').UnhedgedApi, prices: import('./prices.js').PriceFeed, log:any}} deps
   */
  constructor({ cfg, api, prices, log, notifier = null, latency = null, liveBook = null }) {
    this.tg = notifier; // notifikasi Telegram (opsional)
    this.latency = latency; // pengukur ping VPS -> Unhedged (opsional)
    // Order book langsung dari WebSocket gateway (BOOK_SOURCE=gateway). null = REST seperti biasa.
    this.liveBook = liveBook;
    if (liveBook) liveBook.onChange = (id, kind) => this.onBookChange(id, kind);
    this.lastErrorNotify = 0;
    this.remNotifiedDay = null;
    this.lock = null; // strategi kunci profit (LockEngine, selalu simulasi), dipasang dari index.js
    this.cfg = cfg;
    this.api = api;
    this.prices = prices;
    this.log = log;
    this.live = !cfg.dryRun;

    this.markets = new Map(); // marketId -> entry
    this.lastDiscovery = 0;
    this.lastRisk = 0;
    this.halted = null;
    this.bankroll = cfg.bankrollUsd ?? (this.live ? null : 100);
    this.dayPnl = 0;
    this.positionCost = new Map(); // marketId -> USD (posisi live)
    this.foreignMarkets = new Set(); // market yang punya order manual milik user -> tidak disentuh
    this.heldMarkets = new Set(); // market yang SUDAH ada posisinya di akun (dari API), mis. sebelum bot restart
    this.stats = { settled: 0, scored: 0, correct: 0, brierSum: 0, trades: 0, wins: 0, paperPnl: 0 };
    this.stopping = false;
    this.paused = false; // dijeda manual dari dashboard
    this.startedAt = Date.now();
    this.history = []; // market yang sudah selesai (untuk dashboard, dibatasi 500 terakhir)
    // Trade 48 jam terakhir untuk statistik "hari ini" & rem harian (TIDAK boleh memakai history yang dibatasi)
    this.recentTrades = [];
    this.official = null; // PnL resmi Unhedged hari ini (semua posisi akun, termasuk di luar bot)
    this.account = { available: null, total: null, lockedEngine: null, username: null };
    this.lastPriceRefresh = 0;
    this.lastTwapRefresh = 0;
    this.openerSmart = null; // pembuka pintar (OPENER_SMART=true)
    this.lastSmartRefresh = 0;
    this.twapRolling = new Map(); // aset -> { avg, count, at }: rata-rata 60 detik terakhir (tampilan dashboard)
    this.stratStats = {}; // statistik per strategi (sniper, sniper-probe, model)
    this.tradingPausedUntil = 0; // trading Unhedged dijeda (maintenance / HTTP 503)
    this.maintenanceReason = null;
    // Pembelajaran dari hasil sendiri: kalibrasi peluang + deteksi zona rugi
    this.learner = new Learner({
      enabled: cfg.adaptive !== false,
      minZoneTrades: cfg.adaptiveMinTrades ?? 25,
      minCalibrationSamples: cfg.calibrationMinSamples ?? 40,
    });
  }

  /** Muat riwayat dari logs/decisions.jsonl agar statistik & pembelajaran tidak hilang saat restart. */
  loadHistory() {
    const file = path.join(this.cfg.logDir ?? 'logs', 'decisions.jsonl');
    try {
      // Dibaca baris demi baris (hemat memori): catatan utuh tidak disimpan
      let total = 0;
      let same = 0;
      let pnl = 0;
      forEachRecord(file, (r) => {
        if (!isSettleRecord(r)) return;
        total++;
        // Pembelajaran (kalibrasi model, peluang) memakai SEMUA riwayat, termasuk simulasi
        this.learner.addRecord(r, false);
        // Statistik, riwayat dashboard, dan rem harian HANYA dari mode yang sama:
        // mode live tidak tercampur hasil simulasi, dan sebaliknya.
        if (this.live ? r.live === true : r.live !== true) {
          same++;
          pnl += this.applySettleRecord(r)?.pnl ?? 0;
        }
      });
      this.learner.refit();
      if (total) {
        const rep = this.learner.report();
        this.log.info(
          `Riwayat dimuat: ${total} market untuk pembelajaran | statistik ${this.live ? 'LIVE' : 'simulasi'}: ${same} market, PnL $${pnl.toFixed(2)}` +
            ` | kalibrasi aktif: ${rep.calibration.filter((c) => c.active).map((c) => `${c.checkpoint}s(k=${c.k.toFixed(2)})`).join(', ') || 'belum (data kurang)'}`,
        );
      }
    } catch (e) {
      this.log.warn(`Gagal memuat riwayat: ${e.message}`);
    }
  }

  // ------------------------------------------------------------------ lifecycle

  async start() {
    const c = this.cfg;
    this.loadHistory();
    if (c.strategy === 'sniper' && c.openerEnabled && c.openerSmart) this.initOpenerSmart();
    this.log.info(
      `Bot mulai | mode=${this.live ? 'LIVE' : 'DRY-RUN (simulasi)'} | aset=${c.assets.join(',')} | ` +
        (c.strategy === 'sniper'
          ? `${c.snipeEnabled === false ? 'sniper: MATI (mode pantau, tidak membeli) | ' : ''}sniper: taruhan $${c.snipeUsd}–$${c.snipeMaxUsd} (terkunci $${c.snipeLockedUsd}) | yakin >= ${(c.snipeMinProb * 100).toFixed(1)}%` +
            `${c.snipeCheapPrice > 0 ? ` (ask < ${c.snipeCheapPrice}: >= ${(c.snipeCheapMinProb * 100).toFixed(1)}%)` : ''} | jendela sisa ${c.snipeMaxSec}→${c.snipeMinSec} dtk` +
            `${c.snipeMinPrice ? ` | harga ${c.snipeMinPrice}–${c.snipeMaxPrice}` : ''}${c.snipeMinProfitUsd > 0 ? ` | untung minimal $${c.snipeMinProfitUsd}/tembakan (modal maks $${c.snipeMinProfitMaxUsd})` : ''}`
          : `maxOrder=$${c.maxOrderUsd} | minEdge=${c.minEdge} | trade saat sisa<=${c.tradeWhenSecondsLeft}s`) +
        ` | order book: ${this.liveBook ? 'LANGSUNG (WebSocket gateway, mode kilat)' : 'REST'}`,
    );
    if (c.strategy === 'sniper' && c.cheapEnabled) {
      const rules =
        `$${c.cheapUsd} per pembelian, sisa ${CHEAP.sec} dtk terakhir, yakin >= ${CHEAP.minProb * 100}%, harga < ${CHEAP.maxPrice}` +
        ` | aset ${c.cheapAssets?.length ? c.cheapAssets.join(',') : 'semua'} | ${c.cheapMaxDailyLossUsd > 0 ? `rem rugi harian $${c.cheapMaxDailyLossUsd} (termasuk modal yang sedang dipertaruhkan)` : 'tanpa rem harian'}`;
      if (this.live) this.log.warn(`BERBALIK MURAH UANG ASLI AKTIF: ${rules}`);
      else this.log.info(`Berbalik murah aktif (SIMULASI, tidak ada uang asli): ${rules}`);
    }
    if (this.live) {
      const me = await this.api.me().catch((e) => {
        throw new Error(`API key tidak valid / scope user:read tidak ada: ${e.message}`);
      });
      this.account.username = me?.username ?? me?.id ?? null;
      this.log.info(`Login sebagai ${me?.username ?? me?.id ?? '?'}`);
      await this.refreshRisk(true);
      // Market yang sudah punya order terbuka (dibuat manual) tidak akan disentuh bot
      const open = await this.api.openOrders();
      for (const o of open) this.foreignMarkets.add(o.market_id ?? o.marketId);
      if (open.length) this.log.warn(`${open.length} order terbuka yang sudah ada akan dibiarkan (market tersebut dilewati).`);
    }
    if (this.live || this.cfg.telegramNotifyDry) {
      const c = this.cfg;
      this.notify(
        `🤖 <b>Unhedged bot aktif</b> · ${this.live ? 'LIVE' : 'SIMULASI'}\n` +
          (this.live ? `Akun ${h(this.account.username ?? '-')} · saldo ${usd(this.account.available)}\n` : '') +
          (c.strategy === 'sniper' && c.snipeEnabled === false ? '🔕 Sniper MATI (mode pantau, tidak membeli)\n' : '') +
          (c.strategy === 'sniper' && c.cheapEnabled ? `🔻 Berbalik murah ${this.live ? 'UANG ASLI' : '(simulasi)'}: ${usd(c.cheapUsd)} per pembelian · ${c.cheapMaxDailyLossUsd > 0 ? `rem rugi ${usd(c.cheapMaxDailyLossUsd)}/hari` : 'tanpa rem harian'}\n` : '') +
          (c.strategy === 'sniper' ? `Sniper ${usd(c.snipeUsd)}–${usd(c.snipeMaxUsd)} per tembakan · market ${c.marketDurations.map((d) => (d >= 3600 ? d / 3600 + 'j' : d / 60 + 'm')).join('/')}` : `Strategi ${h(c.strategy)}`) +
          (this.liveBook ? '\n⚡ Mode kilat: order book langsung (WebSocket)' : ''),
      );
    }
    while (!this.stopping) {
      const t0 = Date.now();
      try {
        await this.tick();
      } catch (e) {
        this.log.error(`Error di loop: ${e.message}`);
      }
      const wait = (this.fastMode || this.dryOrderPending() ? this.cfg.snipePollMs : this.cfg.pollMs) - (Date.now() - t0);
      if (wait > 0) await sleep(wait);
    }
  }

  async stop() {
    this.stopping = true;
    this.notify('⏹ <b>Unhedged bot berhenti</b>');
    if (!this.live) return;
    this.log.info('Menghentikan bot: membatalkan semua order milik bot...');
    for (const entry of this.markets.values()) await this.cancelOrder(entry, 'bot berhenti');
  }

  // ------------------------------------------------------------------ loop

  async tick() {
    const { startAt, stopAt } = this.tradeWindow();
    const leftOf = (e) => (e.window.endMs - Date.now()) / 1000;
    const byEnd = () => [...this.markets.values()].sort((a, b) => a.window.endMs - b.window.endMs);
    // Mode cepat (poll ~1 detik) selama ada market di/menjelang jendela tembak sniper
    const snipeWatchAt = startAt + this.warmupSec();
    const opener = this.cfg.strategy === 'sniper' && this.cfg.openerEnabled;
    const cheap = this.cfg.strategy === 'sniper' && this.cfg.cheapEnabled;
    const watchAt = Math.max(snipeWatchAt, opener ? this.cfg.openerMaxSec : 0, cheap ? CHEAP.sec : 0);
    this.fastMode = this.cfg.strategy === 'sniper' && byEnd().some((e) => leftOf(e) <= snipeWatchAt + 3 && leftOf(e) > stopAt - 1);

    // Order book langsung: ikuti market yang mendekati penutupan, lepaskan yang sudah selesai
    if (this.liveBook) {
      this.syncLiveBook();
      this.checkLiveBookHealth();
    }
    // PnL resmi Unhedged hari ini (tiap ~2 menit, di latar belakang: tidak menahan tembakan)
    if (this.live) this.refreshOfficialToday().catch(() => {});

    // 1) PRIORITAS: market di jendela trading diproses lebih dulu, sebelum pekerjaan lain
    //    (discovery, harga dashboard, settle) supaya tembakan tidak terlambat.
    if (this.live) await this.syncOrders();
    for (const entry of byEnd()) {
      const secondsLeft = leftOf(entry);
      // Beberapa detik sebelum jendela tembak market sudah diamati (tanpa menembak) agar
      // konfirmasi "arah tidak berbalik" sudah siap saat jendela dibuka.
      if (secondsLeft <= stopAt || secondsLeft > watchAt) continue;
      if (Date.now() < entry.window.startMs) continue;
      if (this.foreignMarkets.has(entry.market.id)) continue;
      // Zona pembuka (sebelum jendela sniper): cukup dievaluasi tiap OPENER_POLL_MS per market (hemat request)
      // (order simulasi yang baru dikirim dicek ulang segera, tidak menunggu)
      if (secondsLeft > snipeWatchAt && !entry.order?.dry) {
        if (Date.now() - (entry.openerEvalAt ?? 0) < this.cfg.openerPollMs) continue;
        entry.openerEvalAt = Date.now();
      }
      // Satu market tidak boleh diproses dua kali bersamaan (tick + pemicu kilat): cegah order dobel
      if (entry.busy) continue;
      entry.busy = true;
      try {
        await this.handleMarket(entry, secondsLeft);
      } catch (e) {
        this.log.error(`[${this.label(entry)}] gagal memproses market ${entry.market.id}: ${e.message}`);
      } finally {
        entry.busy = false;
      }
      // Penjual muncul saat market sedang diproses: evaluasi ulang segera dengan book terbaru
      if (entry.retrigger) {
        entry.retrigger = false;
        await this.fastSnipe(entry).catch((e) => this.log.debug(`[${this.label(entry)}] tembak kilat gagal: ${e.message}`));
      }
    }

    // 2) Pekerjaan lain. Discovery & harga dashboard ditunda selama mode cepat.
    const now = Date.now();
    if (!this.fastMode && now - this.lastDiscovery >= this.cfg.discoveryMs) await this.refreshMarkets();
    if (this.live && now - this.lastRisk >= 30_000) await this.refreshRisk();
    if (!this.fastMode && now - this.lastPriceRefresh >= 10_000) {
      // Segarkan harga semua aset (untuk ticker dashboard), error diabaikan
      this.lastPriceRefresh = now;
      await Promise.all(this.cfg.assets.map((a) => this.prices.series(a).catch(() => null)));
    }
    // TWAP 60 detik berjalan tiap aset untuk dashboard (di latar belakang: tidak menahan tembakan)
    if (!this.fastMode && now - this.lastTwapRefresh >= 5000) {
      this.lastTwapRefresh = now;
      this.refreshRollingTwap().catch(() => {});
    }
    // Pembuka pintar: baca hasil baru semua akun tiap 10 menit, hanya di awal round (jauh dari detik-detik sniper)
    if (this.openerSmart && now - this.lastSmartRefresh >= 600_000) {
      const sinceBoundary = (now % 300_000) / 1000;
      if (sinceBoundary >= 40 && sinceBoundary <= 150) {
        this.lastSmartRefresh = now;
        try {
          this.openerSmart.refresh(now);
        } catch (e) {
          this.log.warn(`Pembuka pintar: gagal membaca hasil terbaru (${e.message})`);
        }
      }
    }

    for (const entry of byEnd()) {
      const secondsLeft = leftOf(entry);

      if (secondsLeft <= -20) {
        // Coba ambil hasil resmi paling sering sekali per 5 detik per market (hemat request)
        if (this.fastMode || Date.now() < (entry.nextSettleAt ?? 0)) continue;
        entry.nextSettleAt = Date.now() + ((entry.settleAttempts ?? 0) >= 8 ? 30_000 : 5000);
        const done = await this.settle(entry);
        if (done) this.markets.delete(entry.market.id);
        continue;
      }
      if (secondsLeft <= stopAt) {
        if (entry.order) await this.cancelOrder(entry, 'mendekati penutupan');
        if (entry.scan && !entry.scanDone) {
          entry.scanDone = true;
          entry.lastDecision = describeSnipeScan(entry.scan);
          this.log.info(`[${this.label(entry)}] ${entry.lastDecision}`);
        }
        continue;
      }
    }
  }

  async refreshMarkets() {
    this.lastDiscovery = Date.now();
    try {
      const { accepted, total } = await discoverMarkets(this.api, this.cfg);
      let added = 0;
      for (const a of accepted) {
        this.prices.setAssetSource(a.asset, priceSourceOf(a.market, a.asset));
        if (this.markets.has(a.market.id)) {
          this.markets.get(a.market.id).market = a.market; // perbarui data (pool, dll.)
          continue;
        }
        if (a.window.endMs < Date.now()) continue;
        this.markets.set(a.market.id, {
          market: a.market,
          asset: a.asset,
          sides: a.sides,
          window: a.window,
          durationSec: a.durationSec,
          type: marketType(a.market),
          strike: null,
          order: null, // {id, side, outcome, price, quantity, dry}
          // Posisi yang sudah ada sebelum bot (re)start: jangan beli lagi di market yang sama
          hasPosition: this.live && this.heldMarkets.has(a.market.id),
          bet: null,
          lastEval: null,
          paper: null,
          settleAttempts: 0,
        });
        added++;
      }
      this.log.debug(`Discovery: ${total} market di feed, ${accepted.length} cocok, ${added} baru, dipantau=${this.markets.size}`);
      if (added) this.log.info(`Menemukan ${added} market baru. Dipantau: ${this.markets.size}`);
    } catch (e) {
      this.log.error(`Discovery gagal: ${e.message}`);
    }
  }

  async refreshRisk(initial = false) {
    this.lastRisk = Date.now();
    try {
      const [bal, eq] = await Promise.all([this.api.balance(), this.api.equity().catch(() => null)]);
      const available = Number(bal?.balance?.available);
      if (this.cfg.bankrollUsd === null && Number.isFinite(available)) this.bankroll = available;
      this.account.available = Number.isFinite(available) ? available : null;
      this.account.total = Number(bal?.balance?.total) || null;
      this.account.lockedEngine = Number(bal?.balance?.lockedEngine) || 0;
      const dayPnl = Number(eq?.equity?.dayPnl ?? eq?.equity?.dayChange);
      if (Number.isFinite(dayPnl)) this.dayPnl = dayPnl;
      if (initial) this.log.info(`Saldo available=$${fmt(available, 2)} | PnL hari ini=$${fmt(this.dayPnl, 2)}`);
      this.writeStatus();

      if (this.dayPnl <= -this.cfg.maxDailyLossUsd && !this.halted) {
        this.halted = `rugi harian $${fmt(-this.dayPnl, 2)} >= batas $${this.cfg.maxDailyLossUsd}`;
        this.log.warn(`TRADING DIHENTIKAN: ${this.halted}. Membatalkan order...`);
        for (const entry of this.markets.values()) await this.cancelOrder(entry, 'batas rugi harian');
      }

      // Posisi aktif (untuk exposure & deteksi fill)
      const res = await this.api.positions({ marketType: 'ORDER_BOOK', limit: 500 });
      this.positionCost.clear();
      const held = new Set();
      for (const p of res?.positions ?? []) {
        const cost = Number(p.totalBetAmount ?? p.costAmount ?? 0);
        this.positionCost.set(p.marketId, (this.positionCost.get(p.marketId) ?? 0) + (Number.isFinite(cost) ? cost : 0));
        if (Number(p.quantity ?? 1) > 0) held.add(p.marketId);
        const entry = this.markets.get(p.marketId);
        if (entry && Number(p.quantity ?? 1) > 0) entry.hasPosition = true;
      }
      this.heldMarkets = held;
    } catch (e) {
      this.log.warn(`Gagal memperbarui risiko: ${e.message}`);
    }
  }

  /**
   * Deteksi fill: satu panggilan GET /orders per tick untuk semua order milik bot.
   * Order yang hilang dari daftar / sudah terisi sebagian => posisi ada, jangan buka sisi lawan.
   */
  async syncOrders() {
    const tracked = [...this.markets.values()].filter((e) => e.order && !e.order.dry);
    if (!tracked.length) return;
    let open;
    try {
      open = await this.api.openOrders();
    } catch (e) {
      this.log.warn(`Gagal sinkron order: ${e.message}`);
      return;
    }
    const byId = new Map(open.map((o) => [String(o.id), o]));
    for (const entry of tracked) {
      const o = byId.get(entry.order.id);
      if (!o) {
        this.log.info(`[${this.label(entry)}] order #${entry.order.id} sudah tidak terbuka (terisi). Posisi ditahan sampai market selesai.`);
        if (entry.paper && !entry.paper.fill) entry.paper.fill = this.fillInfo(entry, entry.paper.side, entry.paper.price);
        entry.order = null;
        entry.hasPosition = true;
      } else if (Number(o.cum_quantity ?? 0) > 0 && !entry.hasPosition) {
        this.log.info(`[${this.label(entry)}] order #${entry.order.id} terisi sebagian (${o.cum_quantity}/${o.quantity}).`);
        if (entry.paper && !entry.paper.fill) entry.paper.fill = this.fillInfo(entry, entry.paper.side, entry.paper.price);
        entry.hasPosition = true;
      }
    }
  }

  exposureUsd() {
    let total = 0;
    for (const entry of this.markets.values()) {
      if (entry.order) total += entry.order.price * entry.order.quantity;
      if (entry.bet) total += entry.bet.stake;
      if (!this.live && entry.paper && !entry.order) total += entry.paper.price * entry.paper.quantity;
    }
    for (const [marketId, cost] of this.positionCost) if (this.markets.has(marketId)) total += cost;
    return total;
  }

  /**
   * Saldo simulasi untuk dashboard: modal awal + PnL semua strategi (termasuk Kunci Profit) - uang yang sedang terpasang.
   * Hanya tampilan: ukuran taruhan tetap memakai this.bankroll. Uang asli: null (saldo diambil dari Unhedged).
   */
  simAccount(lock) {
    if (this.live) return null;
    const start = this.bankroll ?? 0;
    const pnl = (this.cfg.strategy === 'sniper' ? this.botTotals().pnl : this.stats.paperPnl) + (lock?.total.pnl ?? 0);
    const open = this.exposureUsd() + (lock?.openUsd ?? 0);
    return { start, pnl, open, available: start + pnl - open };
  }

  // ------------------------------------------------------------------ per market

  /**
   * Ambil data market terbaru (harga acuan resmi + order book teratas).
   * Mode kilat: order book dari gateway (langsung). REST hanya dipanggil bila harga acuan belum final,
   * book gateway belum siap, atau sesekali (LIVEBOOK_REST_MS) untuk data lain, agar jatah request hemat.
   */
  async refreshMarketDetail(entry) {
    const live = this.liveBook?.top(entry.market.id) ?? null;
    let read = false; // order book benar-benar terbaca sekarang (bukan sisa bacaan lama karena request gagal)
    const needRest = !live || !entry.strike?.final || Date.now() - (entry.restAt ?? 0) >= (this.cfg.liveBookRestMs ?? 15_000);
    if (needRest) {
      entry.restAt = Date.now();
      try {
        const res = await this.api.market(entry.market.id);
        const mk = res?.market ?? res;
        if (mk && mk.id === entry.market.id) {
          entry.market = { ...entry.market, ...mk };
          read = true;
        }
      } catch (e) {
        this.log.debug(`[${this.label(entry)}] gagal ambil detail market: ${e.message}`);
      }
    }
    const fresh = this.liveBook?.top(entry.market.id) ?? null;
    entry.book = fresh ?? bookTop(entry.market, entry.sides);
    entry.bookSource = fresh ? 'gateway' : 'rest';
    if (fresh || read) entry.bookReads = (entry.bookReads ?? 0) + 1;
    entry.feeRate = this.cfg.feeRate ?? marketTakerFee(entry.market);
  }

  async computeProbability(entry, secondsLeft) {
    const data = await this.prices.series(entry.asset);
    if (!data) return { pUp: null, reason: 'harga aset tidak tersedia' };
    const r = resolverInfo(entry.market);
    const avgSec = r.averagingSeconds || 0;

    // Harga acuan: pakai nilai resmi Unhedged (TWAP 60 detik sebelum window dimulai)
    if (!entry.strike?.final) {
      const s = extractStrike(entry.market);
      if (s) entry.strike = s;
      else if (!entry.strike) {
        const from = entry.window.startMs - (avgSec || 1) * 1000;
        const p = await this.prices.twap(entry.asset, from, entry.window.startMs);
        if (p !== null) entry.strike = { value: p, source: `hitung-sendiri:twap-${avgSec || 1}s`, final: false };
      }
    }
    if (!entry.strike) return { pUp: null, reason: 'harga acuan (strike) belum diketahui' };

    const sigma = estimateVolatility(data.series);
    const drift = estimateDrift(data.series, { lookbackSec: 300 });
    const common = {
      spot: data.spot,
      secondsLeft,
      sigma,
      drift,
      momentumWeight: this.cfg.momentumWeight,
      sigmaMultiplier: this.cfg.sigmaMultiplier,
    };

    let pUp;
    let zUp = null;
    let known = null;
    if (avgSec > 0) {
      const endWindowStart = entry.window.endMs - avgSec * 1000;
      if (Date.now() > endWindowStart) known = await this.prices.secondCloses(entry.asset, endWindowStart, entry.window.endMs, { live: !!this.cfg.twapStreamTrade });
      const twapArgs = {
        ...common,
        threshold: entry.strike.value,
        avgSeconds: avgSec,
        knownSum: known?.sum ?? 0,
        knownCount: known?.count ?? 0,
      };
      pUp = probabilityUpTwap(twapArgs);
      // Jarak aman tanpa momentum (lebih konservatif) untuk menentukan ukuran taruhan
      zUp = twapZ({ ...twapArgs, momentumWeight: 0 });
    } else {
      pUp = probabilityUp({ ...common, strike: entry.strike.value });
    }
    const knownAvg = known?.count ? known.sum / known.count : null;
    // Data per detik harus lengkap: detik yang sudah lewat di jendela rata-rata harus sudah ada datanya
    const elapsed = avgSec > 0 ? Math.max(0, Math.floor(avgSec - secondsLeft)) : 0;
    const dataOk = avgSec === 0 || elapsed === 0 || (known?.count ?? 0) >= elapsed - 3;
    return { pUp, zUp, spot: data.spot, sigma, drift, source: data.source, knownAvg, knownCount: known?.count ?? 0, knownSource: known?.source, dataOk, elapsed };
  }

  /** Ada order simulasi yang baru dikirim (< 5 dtk) dan belum dicek ulang? Loop dipercepat agar dicek ±1 detik kemudian. */
  dryOrderPending() {
    if (this.live) return false;
    return [...this.markets.values()].some((e) => e.order?.dry && Date.now() - (e.order.placedAt ?? 0) < 5000);
  }

  /**
   * Simulasi fill (DRY-RUN). Order TIDAK dianggap terisi di harga yang terlihat saat memutuskan: penjual sering hilang
   * sebelum order tiba. Order menunggu evaluasi berikutnya (±1 detik), lalu dicek dengan order book yang BARU dibaca:
   * terisi hanya bila masih ada penjual <= harga order. Bila tidak, order dibatalkan (tidak dikejar) seperti uang asli,
   * dan tidak dihitung menang/kalah.
   */
  simulateFill(entry, tag) {
    const o = entry.order;
    if (!o?.dry) return;
    // Pengaman: order tidak boleh dianggap terisi setelah batas waktu tembak (atau setelah market tutup)
    const leftNow = (entry.window.endMs - Date.now()) / 1000;
    if (leftNow <= this.tradeWindow().stopAt) {
      this.log.warn(`[DRY] ${tag} terlambat (sisa ${leftNow.toFixed(1)}s), order dianggap TIDAK terisi`);
      entry.order = null;
      return;
    }
    // Belum ada order book yang dibaca setelah order dikirim: belum bisa dinilai
    if (!((entry.bookReads ?? 0) > (o.bookReads ?? 0))) return;
    const ask = entry.book?.[o.side]?.bestAsk ?? null;
    // Mode kilat: jumlah yang dijual diketahui, jadi tidak boleh terisi lebih banyak dari itu
    const depth = entry.bookSource === 'gateway' && this.liveBook ? Math.floor(this.liveBook.depth(entry.market.id, o.side, o.price)) : Infinity;
    if (ask === null || ask > o.price + 1e-9 || depth < 1) {
      if (o.ask !== null && !o.missed) {
        o.missed = true;
        this.log.info(`[DRY] ${tag} penjual sudah hilang saat dicek ulang (dicari <= ${o.price.toFixed(2)}, sekarang ${ask === null ? 'tidak ada penjual' : ask.toFixed(2)}): order TIDAK terisi`);
      }
      return;
    }
    const quantity = Math.min(o.quantity, depth);
    // Tidak pernah lebih murah dari harga yang dilihat saat memutuskan; order yang menunggu terisi di harganya sendiri
    const price = o.ask !== null ? Math.min(o.price, Math.max(o.ask, ask)) : o.price;
    const feeEach = feeFor(price, entry.feeRate ?? 0, this.cfg.feeModel);
    const fee = feeEach * quantity;
    // Peluang & sisa detik = saat order dikirim (sama dengan catatan uang asli)
    const f = o.fill ? { ...o.fill, edge: o.fill.prob !== null ? o.fill.prob - price - feeEach : null } : this.fillInfo(entry, o.side, price);
    entry.paper = { side: o.side, price, quantity, fee, probe: !!o.probe, strategy: o.strategy ?? 'model', fill: f };
    entry.hasPosition = true;
    entry.order = null;
    this.log.info(
      `[DRY] ${tag} order TERISI (penjual masih ada saat dicek ulang): ${o.side.toUpperCase()} ${quantity} @ ${price.toFixed(2)} (fee ~$${fee.toFixed(2)})` +
        ` | dikirim sisa ${f.secondsLeft}s, p=${fmt(f.prob)}, edge ${f.edge !== null ? (f.edge * 100).toFixed(1) + '¢' : '-'}${o.probe ? ' [PROBE]' : ''}`,
    );
  }

  async handleMarket(entry, secondsLeft) {
    const m0 = entry.market;
    await this.refreshMarketDetail(entry);
    const m = entry.market ?? m0;
    const tag = `[${this.label(entry)} ${Math.round(secondsLeft)}s]`;

    // Arbitrase complete set (UP + DOWN < $1 setelah fee)
    const arb = completeSetArb(entry.book, entry.feeRate);
    if (arb && !entry.arb) {
      this.log.warn(`${tag} PELUANG ARBITRASE: ask UP ${entry.book.up.bestAsk} + ask DOWN ${entry.book.down.bestAsk} = $${arb.costPerSet.toFixed(3)} per set (untung ~$${arb.profitPerSet.toFixed(3)}/set sebelum slippage)`);
      this.log.journal({ kind: 'arb', marketId: m.id, asset: entry.asset, book: entry.book, ...arb });
    }
    entry.arb = arb;

    // Order simulasi dari evaluasi sebelumnya: dinilai dengan order book yang baru saja dibaca
    this.simulateFill(entry, tag);

    const est = await this.computeProbability(entry, secondsLeft);
    if (est.pUp === null) {
      entry.lastDecision = est.reason;
      this.log.debug(`${tag} lewati: ${est.reason}`);
      return;
    }
    // Catat peluang mentah di titik-titik waktu tetap (bahan kalibrasi, untuk SEMUA market)
    entry.checkpoints ??= [];
    for (const c of CHECKPOINTS) {
      if (secondsLeft <= c && secondsLeft > c - 30 && !entry.checkpoints.some((x) => x.s === c)) {
        entry.checkpoints.push({ s: c, pUp: est.pUp, at: Math.round(secondsLeft) });
      }
    }
    const pUpRaw = est.pUp;
    est.pUp = this.learner.calibrate(pUpRaw, secondsLeft);
    entry.lastEval = { pUp: est.pUp, pUpRaw, secondsLeft, spot: est.spot, sigma: est.sigma, knownAvg: est.knownAvg, knownCount: est.knownCount, at: Date.now() };

    if (this.halted) {
      entry.lastDecision = `dihentikan: ${this.halted}`;
      return;
    }
    if (this.paused) {
      entry.lastDecision = 'dijeda';
      return;
    }
    // Bayangan "pembuka sampai detik akhir" (tidak membeli, hanya dicatat untuk laporan `bayangan`)
    if (this.cfg.strategy === 'sniper' && this.cfg.openerEnabled && secondsLeft <= this.cfg.snipeMaxSec) this.shadowOpenerEnd(entry, secondsLeft, est, pUpRaw);
    // Bayangan "berbalik murah": model yakin satu arah, pasar masih menjual sisi itu murah (< 0.50)
    if (this.cfg.strategy === 'sniper' && secondsLeft <= CHEAP.sec) this.shadowCheap(entry, secondsLeft, est, pUpRaw);
    let addSide = null;
    if (entry.hasPosition || entry.bet) {
      // Posisi kecil dari mode pembuka / pembeli akhir boleh DITAMBAH satu kali oleh sniper bila arah yang sama sudah pasti
      const c = this.cfg;
      const addOk = entry.opener && (entry.opener.late ? c.lateEnabled && c.lateAddSnipe !== false : c.openerEnabled && c.openerAddSnipe);
      const canAdd = this.live && c.strategy === 'sniper' && addOk && !entry.opener.added && !entry.bet && entry.type !== 'PARIMUTUEL' && secondsLeft <= c.snipeMaxSec + this.warmupSec();
      if (!canAdd) {
        entry.lastDecision = 'menahan posisi';
        return;
      }
      addSide = entry.opener.side;
    }

    const exposureLeftUsd = this.exposureLeft(entry);
    const bankroll = this.bankroll ?? 0;
    const twapInfo = est.knownCount ? ` twap60=${fmt(est.knownAvg, 4)}(${est.knownCount}s)` : '';
    const calInfo = Math.abs(est.pUp - pUpRaw) > 0.005 ? ` (mentah ${fmt(pUpRaw)})` : '';
    const info = `spot=${fmt(est.spot, 4)} acuan=${fmt(entry.strike.value, 4)}${twapInfo} pUp=${fmt(est.pUp)}${calInfo}`;

    if (entry.type === 'PARIMUTUEL') {
      const pools = parimutuelPools(m, entry.sides);
      const d = decideParimutuel({
        pUp: est.pUp,
        pools,
        feeRate: Number(m.platformFeeRate ?? 0) || 0,
        cfg: this.cfg,
        bankroll,
        exposureLeftUsd,
      });
      entry.lastDecision = d.action === 'bet' ? `taruh ${d.side.toUpperCase()} $${d.stake.toFixed(2)}` : d.reason;
      if (d.action !== 'bet') {
        this.log.debug(`${tag} ${info} -> skip: ${d.reason}`);
        return;
      }
      await this.placeBet(entry, d, tag, info);
      return;
    }

    if (this.cfg.strategy === 'sniper') {
      // Disimpan untuk pemicu kilat (penjual muncul di antara dua evaluasi)
      entry.lastEst = { est, pUpRaw, info, at: Date.now(), addSide };
      const hadOrder = !!entry.order;
      await this.handleSnipe(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd, { addSide });
      // Sniper tidak membeli -> pembuka (sebelum jendela sniper) atau pembeli akhir (di jendela sniper)
      const free = !addSide && !hadOrder && !entry.order && !entry.hasPosition;
      if (free && this.cfg.openerEnabled && secondsLeft > this.cfg.snipeMaxSec) {
        await this.handleOpener(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd);
      } else if (free && this.cfg.lateEnabled && secondsLeft <= this.cfg.lateMaxSec) {
        await this.handleOpener(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd, 'late');
      }
      // Berbalik murah UANG ASLI (CHEAP_ENABLED): hanya bila round ini belum ada posisi / order sama sekali
      if (free && this.cfg.cheapEnabled && !entry.order && !entry.hasPosition && !entry.bet) {
        await this.handleCheap(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd);
      }
      return;
    }

    const zone = this.learner.zoneVerdict(entry.asset, secondsLeft);
    let d = decideOrderBook({
      pUp: est.pUp,
      cfg: this.cfg,
      bankroll,
      exposureLeftUsd,
      feeRate: entry.feeRate ?? 0,
      currentSide: entry.order?.side ?? null,
      book: entry.book,
    });
    if (d.action === 'buy' && zone.blocked) {
      // Zona terbukti rugi: hanya kirim order "probe" 1 kontrak (atau lewati) agar tetap bisa belajar
      d = this.cfg.probeTrades !== false ? { ...d, quantity: 1, stakeUsd: d.price, probe: true, probeReason: zone.reason } : { action: 'skip', reason: zone.reason };
    }
    entry.lastDecision =
      d.action === 'buy'
        ? `bid ${d.side.toUpperCase()} @ ${d.price.toFixed(2)}${d.ask !== null ? ` · ask ${d.ask.toFixed(2)}` : ' · belum ada penjual'}${d.probe ? ` · probe (${d.probeReason})` : ''}`
        : d.reason;
    if (d.action !== 'buy') {
      this.log.debug(`${tag} ${info} -> skip: ${d.reason}`);
      if (entry.order) await this.cancelOrder(entry, `sinyal hilang (${d.reason})`);
      return;
    }

    if (entry.order) {
      if (entry.order.side !== d.side) {
        await this.cancelOrder(entry, 'arah model berbalik');
      } else if (Math.abs(entry.order.price - d.price) >= this.cfg.repriceThreshold - 1e-9) {
        await this.replaceOrder(entry, d, tag, info);
        return;
      } else {
        return; // order masih sesuai
      }
    }
    await this.placeOrder(entry, d, tag, info);
  }

  // ------------------------------------------------------------------ eksekusi

  outcomeParam(entry, side) {
    const o = entry.sides[side];
    return o.engineId ?? o.label;
  }

  /** Isi order simulasi: harga, jumlah, dan keadaan saat dikirim (dipakai simulateFill untuk menilai terisi atau tidak). */
  dryTerms(entry, d) {
    return {
      price: d.price,
      quantity: d.quantity,
      placedAt: Date.now(),
      bookReads: entry.bookReads ?? 0,
      ask: d.fillsNow ? d.ask : null,
      fill: d.fillsNow ? this.fillInfo(entry, d.side, d.ask) : null,
      missed: false,
    };
  }

  async placeOrder(entry, d, tag, info) {
    const outcome = this.outcomeParam(entry, d.side);
    const priceStr = d.price.toFixed(2);
    const msg = `${tag} ${info} -> BELI ${d.side.toUpperCase()} (${entry.sides[d.side].label}) ${d.quantity} kontrak @ ${priceStr} (~$${d.stakeUsd.toFixed(2)}, p=${fmt(d.prob)})${d.probe ? ' [PROBE]' : ''}`;
    const ev = entry.lastEval;
    // Data yang dilihat bot saat memutuskan (untuk diagnosis kekalahan: umur data, harga, TWAP berjalan)
    const seen = ev ? { evalAgeMs: Number.isFinite(ev.at) ? Date.now() - ev.at : null, spot: ev.spot ?? null, knownAvg: ev.knownAvg ?? null, knownCount: ev.knownCount ?? null } : {};
    this.log.journal({ kind: 'order', live: this.live, marketId: entry.market.id, asset: entry.asset, ...d, strike: entry.strike, secondsLeft: entry.lastEval?.secondsLeft, ...seen });

    if (!this.live) {
      this.log.info(`[DRY] ${msg}`);
      if (this.cfg.telegramNotifyDry) this.notifyShot(entry, d, d.fillsNow ? d.ask : d.price, 'simulasi');
      // Terisi atau tidaknya baru ditentukan di simulateFill, dengan order book yang dibaca SETELAH ini
      entry.order = { id: `dry-${Date.now()}`, side: d.side, outcome, dry: true, probe: !!d.probe, strategy: d.strategy ?? 'model', ...this.dryTerms(entry, d) };
      return;
    }

    this.log.info(msg);
    try {
      const res = await this.api.placeOrder({
        marketId: entry.market.id,
        outcome,
        side: 'bid',
        type: 'Limit',
        price: priceStr,
        quantity: d.quantity,
      });
      const o = res?.order ?? {};
      entry.order = { id: String(o.id), side: d.side, outcome, price: d.price, quantity: d.quantity, probe: !!d.probe, strategy: d.strategy ?? 'model' };
      entry.orderIds = [...(entry.orderIds ?? []), String(o.id)];
      entry.firstOrderAt ??= Date.now();
      const px = d.fillsNow ? d.ask : d.price;
      entry.paper = { side: d.side, price: px, quantity: d.quantity, fee: feeFor(px, entry.feeRate ?? 0, this.cfg.feeModel) * d.quantity, probe: !!d.probe, strategy: d.strategy ?? 'model' };
      if (d.fillsNow) entry.paper.fill = this.fillInfo(entry, d.side, px);
      // Kurangi saldo lokal segera (saldo asli disegarkan tiap 30 dtk) agar tembakan bersamaan tidak melebihi saldo
      if (Number.isFinite(this.account.available)) this.account.available = Math.max(0, this.account.available - d.quantity * px - entry.paper.fee);
      this.log.info(`${tag} order #${o.id} status=${o.status}`);
      if (this.notifyOn(d.strategy)) this.notifyShot(entry, d, px, o.status);
    } catch (e) {
      this.log.error(`${tag} gagal pasang order: ${e.message}`);
      if (this.isMaintenanceError(e)) this.enterMaintenance(e.message);
      else if (Date.now() - this.lastErrorNotify > 5 * 60_000) {
        this.lastErrorNotify = Date.now();
        this.notify(`⚠️ <b>Order gagal</b> ${h(this.label(entry))}\n<code>${h(e.message).slice(0, 300)}</code>`);
      }
      // POST /orders tidak idempoten. Bila timeout/jaringan, cek apakah order ternyata masuk.
      if (!e.status) await this.recoverUnknownOrder(entry, d, outcome);
    }
  }

  async recoverUnknownOrder(entry, d, outcome) {
    try {
      const open = await this.api.openOrders({ marketId: entry.market.id });
      const mine = open.find((o) => Number(o.price) === d.price && Number(o.quantity) === d.quantity && o.side === 'bid');
      if (mine) {
        entry.order = { id: String(mine.id), side: d.side, outcome, price: d.price, quantity: d.quantity };
        this.log.warn(`Order ternyata masuk (#${mine.id}), dilacak.`);
      }
    } catch (e) {
      this.log.error(`Tidak bisa memverifikasi order: ${e.message}. Market ini dilewati untuk keamanan.`);
      this.foreignMarkets.add(entry.market.id);
    }
  }

  async replaceOrder(entry, d, tag, info) {
    const priceStr = d.price.toFixed(2);
    if (!this.live || entry.order.dry) {
      this.log.info(`[DRY] ${tag} ${info} -> ubah harga ${entry.order.side.toUpperCase()} ${entry.order.price.toFixed(2)} -> ${priceStr}, qty ${d.quantity}`);
      entry.order = { ...entry.order, ...this.dryTerms(entry, d) };
      return;
    }
    try {
      // Kurangi qty dengan yang sudah terisi agar exposure tidak bertambah
      const open = await this.api.openOrders({ marketId: entry.market.id });
      const current = open.find((o) => String(o.id) === entry.order.id);
      if (!current) {
        // Order sudah terisi penuh atau dibatalkan
        entry.order = null;
        entry.hasPosition = true;
        this.log.info(`${tag} order sudah tidak terbuka (kemungkinan terisi). Posisi ditahan.`);
        return;
      }
      if (Number(current.cum_quantity ?? 0) > 0) {
        entry.hasPosition = true; // sebagian terisi: jangan ubah lagi
        return;
      }
      const res = await this.api.replaceOrder({ marketId: entry.market.id, orderId: entry.order.id, price: priceStr, quantity: d.quantity });
      const r = res?.result ?? {};
      if (r.status === 'unchanged') return;
      entry.order = { ...entry.order, id: String(r.replacementOrderId ?? r.replacementOrder?.id ?? entry.order.id), price: d.price, quantity: d.quantity };
      entry.paper = { side: d.side, price: d.price, quantity: d.quantity, fee: (entry.feeRate ?? 0) * d.price * d.quantity };
      this.log.info(`${tag} ${info} -> harga order diubah ke ${priceStr} (qty ${d.quantity})`);
    } catch (e) {
      this.log.error(`${tag} gagal ubah order: ${e.message}`);
    }
  }

  /** Batalkan order bot. true = berhasil dibatalkan (atau simulasi), false = gagal (mungkin sudah terisi). */
  async cancelOrder(entry, reason) {
    if (!entry.order) return true;
    const tag = `[${this.label(entry)}]`;
    if (!this.live || entry.order.dry) {
      this.log.info(`[DRY] ${tag} batalkan order ${entry.order.side.toUpperCase()} @ ${entry.order.price.toFixed(2)} (${reason})`);
      entry.order = null; // order simulasi yang dibatalkan = tidak pernah terisi
      return true;
    }
    let ok = true;
    try {
      await this.api.cancelOrders(entry.market.id, [entry.order.id]);
      this.log.info(`${tag} order #${entry.order.id} dibatalkan (${reason})`);
    } catch (e) {
      // 404/400 biasanya berarti order sudah terisi/ditutup
      this.log.warn(`${tag} batal order #${entry.order.id} gagal: ${e.message}`);
      ok = false;
    }
    entry.order = null;
    return ok;
  }

  async placeBet(entry, d, tag, info) {
    const o = entry.sides[d.side];
    const msg = `${tag} ${info} -> TARUH $${d.stake.toFixed(2)} di ${d.side.toUpperCase()} (${o.label}) payout≈${fmt(d.payout, 2)}x EV=${fmt(d.ev)}`;
    this.log.journal({ kind: 'bet', live: this.live, marketId: entry.market.id, asset: entry.asset, ...d, strike: entry.strike });
    if (!this.live) {
      this.log.info(`[DRY] ${msg}`);
      entry.bet = { side: d.side, stake: d.stake };
      entry.paper = { side: d.side, price: 1 / d.payout, quantity: d.stake * d.payout, prob: d.prob };
      return;
    }
    this.log.info(msg);
    try {
      const res = await this.api.placeBet({
        marketId: entry.market.id,
        outcomeIndex: o.index,
        amount: d.stake,
        idempotencyKey: `bot:${entry.market.id}:${d.side}`,
      });
      entry.bet = { side: d.side, stake: d.stake };
      entry.paper = { side: d.side, price: 1 / d.payout, quantity: d.stake * d.payout, prob: d.prob };
      this.log.info(`${tag} bet ${res?.bet?.id} status=${res?.bet?.status}`);
    } catch (e) {
      this.log.error(`${tag} gagal taruh bet: ${e.message}`);
    }
  }

  // ------------------------------------------------------------------ evaluasi

  /** Setelah market selesai: catat hasil untuk evaluasi akurasi model. @returns {Promise<boolean>} selesai? */
  async settle(entry) {
    entry.settleAttempts++;
    if (!entry.lastEval || !entry.strike) return true;
    if (!entry.twap60 && typeof this.prices?.secondCloses === 'function') {
      // TWAP 60 detik hitungan bot sendiri, disimpan untuk dicek dengan harga resmi (perintah cek-twap).
      // Hanya pencatatan; tidak memengaruhi keputusan beli.
      const avgSec = resolverInfo(entry.market).averagingSeconds || 60;
      try {
        const c = await this.prices.secondCloses(entry.asset, entry.window.endMs - avgSec * 1000, entry.window.endMs, { live: true });
        entry.twap60 = { ours: c.count ? c.sum / c.count : null, count: c.count, expected: avgSec, source: c.source };
      } catch {
        entry.twap60 = { ours: null, count: 0, expected: avgSec, source: 'gagal' };
      }
    }

    let outcomeUp = null;
    let source = null;
    try {
      const res = await this.api.market(entry.market.id);
      const mk = res?.market ?? res;
      if (mk && entry.twap60 && entry.twap60.official === undefined) {
        const ri = resolverInfo(mk);
        if (ri.endStatus === 'final' && ri.endPrice !== null) entry.twap60.official = ri.endPrice;
      }
      if (String(mk?.status ?? '').toUpperCase() === 'VOIDED') {
        // Market dibatalkan Unhedged (mis. saat maintenance): dana dikembalikan, tidak ada menang/kalah
        const hadPosition = this.live ? entry.hasPosition || !!entry.orderIds?.length : !!entry.paper;
        this.log.warn(`[${this.label(entry)}] market DIBATALKAN (VOIDED) oleh Unhedged${hadPosition ? ': posisi dikembalikan, tidak dihitung menang/kalah' : ''}`);
        if (hadPosition) this.notify(`🚫 ${h(this.label(entry))} <b>DIBATALKAN</b> oleh Unhedged — dana dikembalikan, tidak dihitung`);
        this.log.journal({ kind: 'void', live: this.live, marketId: entry.market.id, asset: entry.asset, endMs: entry.window.endMs, paper: entry.paper ?? null });
        this.lock?.settle(entry, null);
        return true;
      }
      if (mk?.winningOutcome !== undefined && mk?.winningOutcome !== null) {
        outcomeUp = Number(mk.winningOutcome) === entry.sides.up.index ? 1 : 0;
        source = 'unhedged';
      } else if (mk) {
        const r = resolverInfo(mk);
        if (r.endPrice !== null && r.threshold !== null && r.endStatus === 'final') {
          outcomeUp = r.endPrice >= r.threshold ? 1 : 0; // aturan Unhedged: sama dengan = UP
          source = 'unhedged-twap';
        }
      }
    } catch {
      /* belum resolve */
    }
    if (outcomeUp === null) {
      // Tunggu hasil resmi. Posisi uang asli ditunggu sampai ~2 jam (mis. tertunda karena maintenance),
      // tanpa posisi cukup ~40 detik lalu pakai hitungan sendiri.
      const holdsRealMoney = this.live && (entry.hasPosition || entry.orderIds?.length > 0);
      const maxAttempts = holdsRealMoney ? 8 + 230 : 8;
      if (entry.settleAttempts < maxAttempts) {
        if (holdsRealMoney && entry.settleAttempts === 8) {
          this.log.warn(`[${this.label(entry)}] hasil resmi belum keluar; posisi uang asli, menunggu hasil resmi Unhedged (maks ~2 jam)`);
        }
        return false;
      }
      if (holdsRealMoney) this.log.warn(`[${this.label(entry)}] hasil resmi tidak keluar dalam ~2 jam; dicatat dengan hitungan bot (cek di website)`);
      const avgSec = resolverInfo(entry.market).averagingSeconds || 60;
      const finalPrice = await this.prices.twap(entry.asset, entry.window.endMs - avgSec * 1000, entry.window.endMs);
      if (finalPrice === null) return true;
      outcomeUp = finalPrice >= entry.strike.value ? 1 : 0;
      source = 'hitung-sendiri';
    }

    // Live: cocokkan dengan fill ASLI dari Unhedged (jumlah kontrak, harga rata-rata, fee)
    if (this.live && entry.orderIds?.length && !entry.fillsReconciled) {
      await this.reconcileFills(entry);
      entry.fillsReconciled = true;
    }
    // Live: angka RESMI Unhedged untuk market ini (biaya, pembayaran, untung/rugi) = halaman Riwayat Pasar.
    // Termasuk pembelian di market ini yang bukan dari bot (mis. beli manual di website).
    if (this.live && (entry.paper || entry.hasPosition || entry.orderIds?.length)) {
      const off = await this.officialResult(entry);
      if (off?.paper) {
        entry.paper = off.paper;
        entry.hasPosition = true;
      } else if (off && !off.error && entry.paper && entry.hasPosition && (entry.officialWaits = (entry.officialWaits ?? 0) + 1) <= 12) {
        return false; // riwayat resmi belum muncul: coba lagi sebentar lagi
      } else if (entry.paper && entry.hasPosition) {
        this.log.warn(`[${this.label(entry)}] riwayat resmi Unhedged tidak tersedia${off?.error ? ` (${off.error})` : ''}; memakai hitungan fill bot`);
      }
    }
    // Bayangan berbalik murah yang belum sempat dicek ulang: tulis sebelum catatan settle
    if (entry.cheapShadow && !entry.cheapShadow.written) this.writeCheapShadow(entry, null);
    // Live: posisi hanya dihitung bila order benar-benar terisi (posisi terdeteksi) atau bet masuk
    const paper = entry.paper && (!this.live || entry.hasPosition || entry.bet) ? entry.paper : null;
    const record = {
      kind: 'settle',
      v: RECORD_VERSION,
      live: this.live,
      ts: new Date().toISOString(),
      marketId: entry.market.id,
      asset: entry.asset,
      question: entry.market.question ?? entry.market.title ?? '',
      endMs: entry.window.endMs,
      durationSec: entry.durationSec ?? null,
      outcomeUp,
      source,
      strike: entry.strike,
      lastEval: entry.lastEval,
      checkpoints: entry.checkpoints ?? [],
      scan: entry.scan ?? null,
      twap60: entry.twap60 ?? null,
      paper,
    };
    this.log.journal(record);
    this.lock?.settle(entry, outcomeUp);
    this.learner.addRecord(record);
    const trade = this.applySettleRecord(record);
    if (trade && this.live) await this.refreshOfficialToday(true).catch(() => {});
    if (trade && !trade.probe && this.notifyOn(trade.strategy) && (this.live || this.cfg.telegramNotifyDry)) await this.notifyResult(entry, trade, outcomeUp, source);
    if (trade) this.writeStatus();
    const s = this.stats;
    const tradeNote = trade
      ? ` | posisi ${trade.side.toUpperCase()} ${trade.won ? 'MENANG' : 'KALAH'} ${trade.pnl >= 0 ? '+' : ''}$${trade.pnl.toFixed(2)}${trade.probe ? ' (probe)' : ''}`
      : '';
    this.log.info(
      `[${this.label(entry)}] selesai: ${outcomeUp ? 'UP' : 'DOWN'} (sumber ${source}), prediksi terakhir pUp=${fmt(entry.lastEval.pUp)}${tradeNote}` +
        ` | akurasi ${s.correct}/${s.scored}, Brier ${fmt(s.brierSum / s.scored)}` +
        ` | PnL ${this.live ? '' : 'simulasi '}$${s.paperPnl.toFixed(2)} (${s.wins}/${s.trades} menang)`,
    );
    return true;
  }

  /**
   * Ambil fill asli order bot di market ini dari GET /api/v1/trades, lalu ganti catatan
   * posisi dengan angka sebenarnya. Bila gagal, catatan perkiraan tetap dipakai (dengan peringatan).
   */
  async reconcileFills(entry) {
    try {
      const ids = new Set(entry.orderIds.map(String));
      const rows = await this.api.trades({ marketId: entry.market.id, startTime: entry.firstOrderAt ? entry.firstOrderAt - 60_000 : undefined });
      let qty = 0;
      let paid = 0;
      let fee = 0;
      let openerQty = 0;
      let cheapQty = 0;
      const openerIds = new Set((entry.opener?.orderIds ?? []).map(String));
      const cheapIds = new Set((entry.cheapLive?.orderIds ?? []).map(String));
      for (const t of rows) {
        if (!ids.has(String(t.order_id)) || t.side !== 'bid') continue;
        if (openerIds.has(String(t.order_id))) openerQty += Number(t.qty) || 0;
        if (cheapIds.has(String(t.order_id))) cheapQty += Number(t.qty) || 0;
        qty += Number(t.qty) || 0;
        paid += Math.abs(Number(t.payment) || 0);
        fee += Math.abs(Number(t.fee) || 0);
      }
      if (qty <= 0) {
        if (entry.paper) {
          this.log.info(`[${this.label(entry)}] rekonsiliasi: order TIDAK terisi di Unhedged`);
          if (this.notifyOn(entry.paper.strategy)) this.notify(`↩️ ${h(this.label(entry))}: order <b>tidak terisi</b> (tidak ada uang terpakai)`);
        }
        entry.paper = null;
        entry.hasPosition = false;
        return;
      }
      const side = entry.paper?.side ?? entry.order?.side;
      const price = paid / qty;
      if (entry.paper && (entry.paper.quantity !== qty || Math.abs(entry.paper.price - price) > 1e-6)) {
        this.log.info(`[${this.label(entry)}] rekonsiliasi: terisi ${qty} kontrak @ ${price.toFixed(4)} (fee $${fee.toFixed(4)}), perkiraan bot ${entry.paper.quantity} @ ${entry.paper.price}`);
      }
      entry.paper = { ...(entry.paper ?? {}), side, price, quantity: qty, fee, reconciled: true };
      // Berbalik murah hanya membeli bila round ini belum ada posisi: fill-nya = posisi berbalik murah
      if (cheapQty > 0) entry.paper = { ...entry.paper, side: entry.cheapLive.side, strategy: 'cheap' };
      // Posisi pembuka/pembeli akhir (+ tambahan sniper): dicatat 'sniper' hanya bila tembakan sniper benar-benar terisi
      else if (entry.opener) entry.paper = { ...entry.paper, side: entry.opener.side, strategy: qty - openerQty > 0 ? 'sniper' : entry.opener.late ? 'late' : 'opener', openerQty, firstBuy: entry.opener.late ? 'late' : 'opener' };
      entry.hasPosition = true;
    } catch (e) {
      this.log.warn(`[${this.label(entry)}] rekonsiliasi fill gagal (${e.message}); memakai perkiraan bot`);
    }
  }

  /**
   * Hasil resmi posisi akun di market ini dari GET /portfolio/me/history.
   * @returns {Promise<{paper?:object, rows?:number, error?:string}>}
   */
  async officialResult(entry) {
    try {
      const res = await this.api.history({ marketId: entry.market.id, marketType: 'ORDER_BOOK', status: 'RESOLVED', limit: 50 });
      const rows = (res?.positions ?? []).filter((p) => (p.marketId ?? p.market?.id) === entry.market.id);
      if (!rows.length) return { rows: 0 };
      const num = (x) => (Number.isFinite(Number(x)) ? Number(x) : 0);
      const costOf = (r) => num(r.betAmount ?? r.costAmount);
      let cost = 0;
      let payout = 0;
      for (const r of rows) {
        cost += costOf(r);
        payout += num(r.payout) + num(r.sellProceeds);
      }
      const main = rows.reduce((a, b) => (costOf(b) > costOf(a) ? b : a));
      const side = Number(main.outcomeIndex) === entry.sides.up.index ? 'up' : 'down';
      const shares = num(main.sharesAtExpiry) || (main.isWinner ? num(main.payout) : 0) || entry.paper?.quantity || 0;
      if (!(shares > 0)) return { rows: rows.length };
      const r6 = (x) => Math.round(x * 1e6) / 1e6; // hindari 0.8799999 dari penjumlahan desimal
      cost = r6(cost);
      payout = r6(payout);
      const pnl = r6(payout - cost);
      const prev = entry.paper;
      if (prev && (Math.abs(prev.quantity - shares) > 0.005 || prev.side !== side)) {
        this.log.info(`[${this.label(entry)}] angka resmi Unhedged: ${shares} saham ${side.toUpperCase()}, biaya $${cost.toFixed(2)}, pembayaran $${payout.toFixed(2)} (catatan bot ${prev.quantity} @ ${Number(prev.price).toFixed(2)})`);
      }
      // Bagian bot sendiri (fill order bot) disimpan sebelum diganti angka resmi gabungan, agar posisi bot lain
      // di market yang sama (mis. bot buatan Grok yang memakai akun ini) bisa dipisah persis di laporan.
      const own = prev?.own ?? (prev?.reconciled && !prev.official && prev.quantity > 0 ? { side: prev.side, quantity: prev.quantity, cost: r6(prev.quantity * prev.price + (prev.fee ?? 0)) } : undefined);
      return {
        paper: {
          ...(prev ?? {}),
          ...(own ? { own } : {}),
          strategy: prev?.strategy ?? 'manual',
          side,
          quantity: shares,
          price: costOf(main) / shares,
          fee: 0,
          reconciled: true,
          official: { cost, payout, pnl, rows: rows.length },
        },
      };
    } catch (e) {
      if (!this.officialWarned) {
        this.officialWarned = true;
        this.log.warn(`Riwayat posisi resmi (portfolio/me/history) gagal dibaca: ${e.message}. Pastikan API key punya izin portfolio:read.`);
      }
      return { error: e.message };
    }
  }

  /**
   * PnL RESMI akun hari ini (mulai 00:00 UTC = 07:00 WIB) dari riwayat posisi Unhedged: semua market yang
   * selesai hari ini, termasuk pembelian yang bukan dari bot. Sama dengan menjumlah Riwayat Pasar di website.
   */
  async refreshOfficialToday(force = false) {
    if (!this.live || typeof this.api.history !== 'function' || this.officialBusy) return this.official;
    if (!force && this.officialAt && Date.now() - this.officialAt < 120_000) return this.official;
    this.officialBusy = true;
    this.officialAt = Date.now();
    try {
      const day = new Date().toISOString().slice(0, 10);
      const rows = await officialHistory(this.api, { sinceMs: Date.parse(day + 'T00:00:00Z'), untilMs: Date.now() + 60_000 });
      let pnl = 0;
      let wins = 0;
      for (const o of rows.values()) {
        pnl += o.pnl;
        if (o.pnl > 0) wins++;
      }
      this.official = { day, pnl: Math.round(pnl * 1e6) / 1e6, n: rows.size, wins, at: Date.now() };
    } catch (e) {
      if (!this.officialWarned) {
        this.officialWarned = true;
        this.log.warn(`Riwayat posisi resmi (portfolio/me/history) gagal dibaca: ${e.message}. Pastikan API key punya izin portfolio:read.`);
      }
    } finally {
      this.officialBusy = false;
    }
    return this.official;
  }

  /** Baris "Resmi Unhedged hari ini" (null bila belum ada data hari ini). */
  officialLine(botPnl) {
    const o = this.official;
    if (!o || o.day !== new Date().toISOString().slice(0, 10)) return null;
    const outside = o.pnl - botPnl;
    return `Resmi Unhedged hari ini: <b>${usd(o.pnl, true)}</b> (${o.n} market)` + (Math.abs(outside) >= 0.01 ? ` · di luar bot ${usd(outside, true)}` : '');
  }

  /** Kirim notifikasi Telegram (bila dikonfigurasi). Tidak pernah melempar error. */
  notify(html) {
    try {
      const acc = this.cfg.accountName ? `<b>[${h(this.cfg.accountName)}]</b> ` : '';
      this.tg?.send(acc + html);
    } catch {
      /* abaikan */
    }
  }

  /** Kirim Telegram untuk strategi ini? Pembuka (OPENER_NOTIFY) & pembeli akhir (LATE_NOTIFY) bisa dibuat diam. */
  notifyOn(strategy) {
    if (strategy === 'opener') return !!this.cfg.openerNotify;
    if (strategy === 'late') return this.cfg.lateNotify !== false;
    if (strategy === 'cheap') return this.cfg.cheapNotify !== false;
    return true;
  }

  notifyShot(entry, d, price, status) {
    if (this.cfg.telegramNotifyShots === false) return;
    const cost = d.quantity * price;
    const left = Math.max(0, Math.round((entry.window.endMs - Date.now()) / 1000));
    const prob = Number.isFinite(d.prob) ? ` · yakin ${(d.prob * 100).toFixed(1)}%` : '';
    const head = d.strategy === 'opener' ? '🟦 <b>PEMBUKA' : d.strategy === 'late' ? '⏱️ <b>AKHIR' : d.strategy === 'cheap' ? '🔻 <b>BERBALIK MURAH' : entry.opener ? '🎯 <b>TAMBAH (sniper)' : '🎯 <b>TEMBAK';
    this.notify(
      `${head} ${h(this.label(entry))} ${d.side.toUpperCase()}</b>${d.fast ? ' ⚡' : ''}${this.live ? '' : ' [SIMULASI]'}\n` +
        `${d.quantity} kontrak @ ${price.toFixed(2)} = ${usd(cost)}\n` +
        `Sisa ${left} dtk${prob}${status ? ` · ${h(status)}` : ''}`,
    );
  }

  /** Total semua posisi bot (sniper + probe + pembuka), untuk Telegram & ringkasan gabungan. */
  botTotals() {
    const by = this.stratStats;
    return BOT_STRATEGIES.reduce((a, k) => ({ pnl: a.pnl + (by[k]?.pnl ?? 0), n: a.n + (by[k]?.trades ?? 0), w: a.w + (by[k]?.wins ?? 0) }), { pnl: 0, n: 0, w: 0 });
  }

  /** Total sniper akun ini (tembakan + probe). */
  sniperTotals() {
    const by = this.stratStats;
    return ['sniper', 'sniper-probe'].reduce(
      (a, k) => ({ pnl: a.pnl + (by[k]?.pnl ?? 0), n: a.n + (by[k]?.trades ?? 0), w: a.w + (by[k]?.wins ?? 0) }),
      { pnl: 0, n: 0, w: 0 },
    );
  }

  /**
   * Tulis ringkasan akun ke <logDir>/status.json (atomik). Dibaca proses ringkasan gabungan
   * semua akun (`node src/index.js summary`).
   */
  writeStatus() {
    try {
      const file = path.join(this.cfg.logDir ?? 'logs', 'status.json');
      const st = {
        account: this.cfg.accountName || null,
        username: this.account.username ?? null,
        live: this.live,
        at: Date.now(),
        balance: Number.isFinite(this.account.available) ? this.account.available : null,
        today: this.todayStats(),
        total: this.botTotals(),
        official: this.official,
      };
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file + '.tmp', JSON.stringify(st));
      fs.renameSync(file + '.tmp', file);
    } catch (e) {
      this.log.debug?.(`status.json gagal ditulis: ${e.message}`);
    }
  }

  async notifyResult(entry, trade, outcomeUp, source) {
    if (this.live) await this.refreshRisk().catch(() => {}); // saldo terbaru
    if (this.cfg.telegramNotifyResults === false) return;
    const today = this.todayStats();
    const tot = this.botTotals();
    const cost = trade.cost ?? trade.quantity * trade.price;
    const first = entry.opener?.late ? 'akhir' : 'pembuka';
    const kind = trade.strategy === 'opener' ? ' · pembuka' : trade.strategy === 'late' ? ' · akhir' : trade.strategy === 'cheap' ? ' · berbalik murah' : entry.opener ? ` · ${first} + sniper` : '';
    const parts = [];
    if (this.cfg.openerEnabled || today.openerPnl) parts.push(`pembuka ${usd(today.openerPnl, true)}`);
    if (this.cfg.lateEnabled || today.latePnl) parts.push(`akhir ${usd(today.latePnl, true)}`);
    if (this.cfg.cheapEnabled || today.cheapPnl) parts.push(`berbalik murah ${usd(today.cheapPnl, true)}`);
    this.notify(
      `${trade.won ? '✅ <b>MENANG</b>' : '❌ <b>KALAH</b>'} — ${h(this.label(entry))} ${trade.side.toUpperCase()}${kind}${this.live ? '' : ' [SIMULASI]'}\n` +
        `${fmtQty(trade.quantity)} saham @ ${trade.price.toFixed(2)} (biaya ${usd(cost)}) → <b>${usd(trade.pnl, true)}</b>\n` +
        `Hasil: ${outcomeUp ? 'UP' : 'DOWN'}${source && source !== 'unhedged' ? ` (${h(source)})` : ''}\n` +
        `Hari ini${this.officialLine(today.botPnl) ? ' (bot)' : ''}: ${usd(today.botPnl, true)} (${today.botTrades} posisi${parts.length ? `, ${parts.join(', ')}` : ''})\n` +
        (this.officialLine(today.botPnl) ? `${this.officialLine(today.botPnl)}\n` : '') +
        `Total: ${usd(tot.pnl, true)} · menang ${tot.w}/${tot.n}` +
        (this.live && Number.isFinite(this.account.available) ? `\nSaldo: ${usd(this.account.available)}` : ''),
    );
  }

  /** Error yang berarti trading Unhedged sedang dijeda (maintenance / admin). */
  isMaintenanceError(e) {
    const text = `${e?.message ?? ''} ${JSON.stringify(e?.body ?? '')}`;
    return e?.status === 503 || /maintenance|pemeliharaan|temporarily disabled|trading.*(paused|disabled)/i.test(text);
  }

  /** Jeda menembak beberapa menit agar tidak membanjiri API saat maintenance. */
  enterMaintenance(reason) {
    const wasPaused = Date.now() < this.tradingPausedUntil;
    this.tradingPausedUntil = Date.now() + (this.cfg.maintenancePauseMs ?? 5 * 60_000);
    this.maintenanceReason = reason;
    if (!wasPaused) {
      this.notify(`🛠 <b>Unhedged maintenance</b>\nOrder ditolak. Bot jeda menembak ${Math.round((this.cfg.maintenancePauseMs ?? 300000) / 60000)} menit lalu mencoba lagi.`);
      this.log.warn(`Trading Unhedged sedang DIJEDA (maintenance?). Bot berhenti menembak ${Math.round((this.cfg.maintenancePauseMs ?? 300000) / 60000)} menit lalu mencoba lagi. Alasan: ${reason}`);
    }
  }

  /** Label market untuk log: aset + durasi bila bukan 5 menit, mis. "BTC 15 mnt". */
  label(entry) {
    return `${entry.asset}${entry.durationSec && entry.durationSec !== 300 ? ' ' + durationLabel(entry.durationSec) : ''}`;
  }

  /** Detik pengamatan sebelum jendela tembak (untuk konfirmasi taruhan besar). */
  warmupSec() {
    const c = this.cfg;
    if (c.strategy !== 'sniper') return 0;
    const need = Math.max(c.snipeLockConfirmSec > 0 ? c.snipeLockConfirmSec : 0, c.snipeBlockShrink ? c.snipeShrinkSec : 0);
    return need > 0 ? need + 2 : 0;
  }

  /** Jendela trading efektif (detik tersisa) sesuai strategi. */
  tradeWindow() {
    return this.cfg.strategy === 'sniper'
      ? { startAt: this.cfg.snipeMaxSec, stopAt: this.cfg.snipeMinSec }
      : { startAt: this.cfg.tradeWhenSecondsLeft, stopAt: this.cfg.stopSecondsLeft };
  }

  /** Statistik hari ini (UTC): PnL, jumlah trade, dan kekalahan sniper. */
  todayStats() {
    const day = new Date().toISOString().slice(0, 10);
    let pnl = 0;
    let trades = 0;
    let wins = 0;
    let snipeLosses = 0;
    let sniperPnl = 0;
    let sniperTrades = 0;
    let sniperWins = 0;
    let openerPnl = 0;
    let latePnl = 0;
    let cheapPnl = 0;
    // Semua posisi bot (sniper + pembuka): dipakai untuk PnL di Telegram, ringkasan gabungan & dashboard
    let botPnl = 0;
    let botTrades = 0;
    let botWins = 0;
    for (const t of this.recentTrades) {
      if (new Date(t.ts).toISOString().slice(0, 10) !== day) continue;
      trades++;
      pnl += t.pnl;
      if (t.strategy === 'opener') openerPnl += t.pnl;
      if (t.strategy === 'late') latePnl += t.pnl;
      if (t.strategy === 'cheap') cheapPnl += t.pnl;
      if (BOT_STRATEGIES.includes(t.strategy)) {
        botPnl += t.pnl;
        botTrades++;
        if (t.won) botWins++;
      }
      if (String(t.strategy ?? '').startsWith('sniper')) {
        sniperPnl += t.pnl;
        sniperTrades++;
        if (t.won) sniperWins++;
      }
      if (t.won) wins++;
      else if (t.strategy === 'sniper') snipeLosses++;
    }
    return { day, pnl, trades, wins, snipeLosses, sniperPnl, sniperTrades, sniperWins, openerPnl, latePnl, cheapPnl, botPnl, botTrades, botWins };
  }

  /**
   * Strategi SNIPER: tembak di detik-detik terakhir hanya bila hasil hampir pasti,
   * data per detik lengkap, ada penjual, dan masih untung setelah fee.
   */
  async handleSnipe(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd, opts = {}) {
    // Order sniper yang tidak langsung terisi tidak dikejar: batalkan, lalu PASTIKAN tidak ada yang
    // terisi (penuh/sebagian) sebelum boleh menembak lagi. Tanpa ini satu market bisa terbeli berkali-kali.
    if (entry.order) {
      const cancelled = await this.cancelOrder(entry, 'tembakan tidak terisi, tidak dikejar');
      if (this.live) {
        if (!cancelled) {
          entry.hasPosition = true; // batal gagal = kemungkinan besar sudah terisi; hasil asli dicek saat settle
          entry.lastDecision = 'order kemungkinan sudah terisi, tidak menembak lagi';
          return;
        }
        await this.reconcileFills(entry);
        if (entry.hasPosition) {
          entry.lastDecision = 'order terisi sebagian, posisi ditahan (tidak menembak lagi)';
          return;
        }
      }
      return;
    }
    // Batas percobaan per market (order yang tidak terisi lalu dibatalkan)
    if ((entry.snipeAttempts ?? 0) >= this.cfg.snipeMaxAttempts) {
      entry.lastDecision = `sudah ${entry.snipeAttempts}x mencoba tanpa terisi, round ini dilewati`;
      return;
    }
    // Riwayat jarak aman (z UP) untuk konfirmasi "arah tidak berbalik"
    const nowMs = Date.now();
    entry.zHist = (entry.zHist ?? []).filter((x) => nowMs - x.at < 30_000);
    // Pemicu kilat memakai estimasi tick terakhir: jangan dicatat ulang sebagai pengamatan baru
    if (!opts.fromEvent) entry.zHist.push({ at: nowMs, z: typeof est.zUp === 'number' && !Number.isNaN(est.zUp) ? est.zUp : null });
    if (secondsLeft > this.cfg.snipeMaxSec) {
      entry.lastDecision = `mengamati arah harga (jendela tembak mulai sisa ${this.cfg.snipeMaxSec} dtk)`;
      return;
    }
    if (Date.now() < this.tradingPausedUntil) {
      entry.lastDecision = `trading Unhedged dijeda (maintenance), coba lagi ${Math.ceil((this.tradingPausedUntil - Date.now()) / 1000)} dtk lagi`;
      return;
    }
    const today = this.todayStats();
    if (this.cfg.snipeMaxLossesPerDay > 0 && today.snipeLosses >= this.cfg.snipeMaxLossesPerDay) {
      entry.lastDecision = `rem sniper: ${today.snipeLosses} kalah hari ini, lanjut besok`;
      if (this.remNotifiedDay !== today.day) {
        this.remNotifiedDay = today.day;
        this.notify(`🛑 <b>Rem harian aktif</b>: ${today.snipeLosses} kalah hari ini (${usd(today.sniperPnl, true)}). Sniper berhenti sampai besok (00:00 UTC).`);
      }
      return;
    }
    if (this.cfg.dailyProfitTargetUsd > 0 && today.pnl >= this.cfg.dailyProfitTargetUsd) {
      entry.lastDecision = `target harian tercapai (+$${today.pnl.toFixed(2)})`;
      return;
    }
    // Mode kilat: pakai order book langsung yang paling baru (bisa berubah selama menghitung peluang)
    if (this.liveBook) {
      const live = this.liveBook.top(entry.market.id);
      if (live) {
        entry.book = live;
        entry.bookSource = 'gateway';
      }
    }
    // Pakai peluang yang paling konservatif antara model mentah & terkalibrasi
    const side = est.pUp >= 0.5 ? 'up' : 'down';
    const sideProb = (p) => (side === 'up' ? p : 1 - p);
    const prob = Math.min(sideProb(est.pUp), sideProb(pUpRaw));
    const ask = entry.book?.[side]?.bestAsk ?? null;
    if (opts.addSide && side !== opts.addSide) {
      entry.lastDecision = 'menahan posisi pembuka (arah sekarang berlawanan, tidak ditambah)';
      return;
    }
    if (!est.dataOk) {
      entry.scan = updateSnipeScan(entry.scan, { prob: null, side, ask, feeRate: entry.feeRate ?? 0, secondsLeft, code: 'data' });
      entry.lastDecision = `data per detik belum lengkap (${est.knownCount}/${est.elapsed} dtk)`;
      return;
    }
    // Taruhan boleh dinaikkan hanya bila sniper sudah terbukti untung & belum kalah hari ini
    const trust = this.learner.sniperTrust(this.cfg.snipeTrustTrades);
    const allowScale = trust.trusted && today.snipeLosses === 0;
    // Jarak aman untuk sisi yang dipilih (z UP dibalik untuk sisi DOWN)
    const lockZ = est.zUp === null || est.zUp === undefined ? null : side === 'up' ? est.zUp : -est.zUp;
    // Taruhan besar hanya bila jarak aman bertahan & tidak menyusut (harga tidak berbalik arah)
    const confirmSec = this.cfg.snipeLockConfirmSec ?? 0;
    const stab = confirmSec > 0 ? lockStability(entry.zHist, side, { confirmSec }) : null;
    const sizeZ = stab ? (stab.confirmed ? stab.zHeld : null) : lockZ;
    let d = decideSnipe({
      prob,
      side,
      book: entry.book,
      feeRate: entry.feeRate ?? 0,
      cfg: this.cfg,
      exposureLeftUsd,
      bankroll: this.bankroll ?? 0,
      allowScale,
      lockZ: sizeZ,
      allowBoost: today.snipeLosses === 0,
    });
    // Pengaman: harga sedang bergerak mendekati batas menang/kalah -> tunda tembakan (detik berikutnya dicek lagi)
    let trend = null;
    if (d.action === 'buy' && this.cfg.snipeBlockShrink) {
      trend = lockStability(entry.zHist, side, { confirmSec: this.cfg.snipeShrinkSec, shrinkTol: this.cfg.snipeShrinkTol });
      const zf = (z) => (z === Infinity ? 'pasti' : Number.isFinite(z) ? `${z.toFixed(1)}σ` : '?');
      if (trend.zHeld === null) {
        d = { action: 'skip', code: 'shrinking', reason: `menunggu ${this.cfg.snipeShrinkSec} dtk data arah harga` };
      } else if (trend.shrinking && trend.zNow < this.cfg.snipeShrinkMaxZ) {
        d = { action: 'skip', code: 'shrinking', reason: `harga bergerak mendekati batas (jarak aman ${zf(trend.zStart)} → ${zf(trend.zNow)} dalam ${this.cfg.snipeShrinkSec} dtk)` };
        // Catat sekali per market agar log tidak penuh (dicek ulang tiap detik)
        if (!entry.heldLogged) this.log.info(`${tag} ${info} -> sniper DITAHAN: ${d.reason}`);
        entry.heldLogged = true;
      }
    }
    if (d.action === 'buy' && trend) d = { ...d, trend: { zStart: trend.zStart, zNow: trend.zNow, sec: this.cfg.snipeShrinkSec } };
    // Pengaman data segar: cek ulang dengan harga per detik TERBARU (juga untuk tembakan kilat yang memakai
    // estimasi tick sebelumnya). Data tidak lengkap = tidak menembak.
    if (d.action === 'buy' && this.cfg.snipeFreshGuard) {
      const g = await this.freshGuard(entry, side, est).catch((e) => ({ ok: false, code: 'fresh_data', reason: `data segar gagal: ${e.message}` }));
      if (!g) d = { action: 'skip', code: 'fresh_data', reason: 'pengaman: data harga per detik terbaru tidak lengkap' };
      else if (!g.ok) d = { action: 'skip', code: g.code ?? 'fresh', reason: `pengaman: ${g.reason}` };
      else d = { ...d, fresh: { z: Number.isFinite(g.z) ? Math.round(g.z * 10) / 10 : null, roomPct: Math.round(g.roomPct * 1e4) / 1e4, movePct: Math.round(((g.move / entry.strike.value) * 100) * 1e4) / 1e4 } };
      if (d.action !== 'buy') {
        const key = d.code;
        entry.freshLogged ??= new Set();
        if (!entry.freshLogged.has(key)) this.log.info(`${tag} ${info} -> sniper DITAHAN: ${d.reason}`);
        entry.freshLogged.add(key);
      }
    }
    // Mode kilat: beli sebanyak yang benar-benar dijual saja, agar tidak ada sisa order beli menggantung
    // (sisa order yang menunggu bisa diambil penjual yang lebih tahu arah harga)
    if (d.action === 'buy' && entry.bookSource === 'gateway' && this.cfg.snipeCapToDepth !== false) {
      const depth = Math.floor(this.liveBook.depth(entry.market.id, side, d.price));
      if (depth >= 1 && depth < d.quantity) d = { ...d, quantity: depth, stakeUsd: depth * d.price, depthCapped: { wanted: d.quantity, available: depth } };
    }
    // Untung minimal per tembakan: penjual hanya menjual sedikit -> untung bila menang di bawah target -> lewati
    const minProfit = this.cfg.snipeMinProfitUsd ?? 0;
    if (d.action === 'buy' && minProfit > 0) {
      const winUsd = d.quantity * (1 - d.price - feeFor(d.price, entry.feeRate ?? 0, this.cfg.feeModel));
      if (winUsd < minProfit - 1e-9) d = { action: 'skip', code: 'min_profit', reason: `untung bila menang hanya $${winUsd.toFixed(2)} < $${minProfit} (penjual hanya ${d.quantity} kontrak)` };
    }
    if (d.action === 'buy' && opts.fromEvent) d = { ...d, fast: true };
    let sizeNote = '';
    if (d.action === 'buy') {
      const zShow = sizeZ ?? lockZ;
      const zTxt = zShow === null ? '' : zShow === Infinity ? ', hasil sudah pasti' : `, jarak aman ${zShow.toFixed(1)}σ`;
      const nearLock = lockZ !== null && lockZ >= (this.cfg.snipeLockZ ?? 5) - 1;
      if (!d.sizing.scaled && stab && nearLock && !stab.confirmed)
        sizeNote = ` · taruhan minimum $${d.stakeUsd.toFixed(2)} (${stab.shrinking ? 'jarak aman menyusut, harga mendekati batas' : `belum ${confirmSec} dtk stabil`})`;
      else if (d.sizing.scaled) sizeNote = ` · taruhan ${d.sizing.tier} $${d.stakeUsd.toFixed(2)} (yakin ${(prob * 100).toFixed(2)}%${zTxt})`;
      else if (!trust.trusted) sizeNote = ` · taruhan minimum $${d.stakeUsd.toFixed(2)} (belum terbukti: ${trust.reason})`;
      else if (today.snipeLosses) sizeNote = ` · taruhan minimum $${d.stakeUsd.toFixed(2)} (sudah kalah hari ini)`;
      else sizeNote = ` · taruhan $${d.stakeUsd.toFixed(2)}`;
      if (d.depthCapped) sizeNote += ` · dibatasi ${d.depthCapped.available} kontrak (yang dijual hanya segitu)`;
    }
    // MODE PANTAU (SNIPE_ENABLED=false): semua syarat & pengaman sudah dihitung, tembakan dicatat tapi tidak dikirim
    if (d.action === 'buy' && this.cfg.snipeEnabled === false) {
      const would = `${side.toUpperCase()} @ ${d.price.toFixed(2)}`;
      if (!entry.offLogged) {
        this.log.info(`${tag} ${info} -> sniper MODE PANTAU: akan menembak ${would}, tidak dikirim`);
        // Catatan bayangan (sekali per market): dinilai di laporan `bayangan` dengan hasil round sesungguhnya
        this.log.journal({
          kind: 'shadow',
          live: this.live,
          strategy: 'sniper',
          marketId: entry.market.id,
          asset: entry.asset,
          side: d.side,
          price: d.price,
          quantity: d.quantity,
          stakeUsd: d.stakeUsd,
          prob,
          secondsLeft: Math.round(secondsLeft),
          feeRate: entry.feeRate ?? 0,
          fresh: d.fresh ?? null,
        });
      }
      entry.offLogged = true;
      d = { action: 'skip', code: 'off', reason: `sniper dimatikan (mode pantau): akan menembak ${would}` };
    }
    entry.scan = updateSnipeScan(entry.scan, { prob, side, ask, feeRate: entry.feeRate ?? 0, secondsLeft, code: d.action === 'buy' ? null : d.code, minProb: this.cfg.snipeMinProb });
    entry.lastDecision =
      d.action === 'buy' ? `TEMBAK ${side.toUpperCase()} @ ${d.price.toFixed(2)} · untung ~${(d.ev * 100).toFixed(1)}¢/kontrak${sizeNote}` : `sniper: ${d.reason}`;
    if (d.action !== 'buy') {
      this.log.debug(`${tag} ${info} -> sniper skip: ${d.reason}`);
      await this.maybeProbe(entry, secondsLeft, { prob, side, ask }, tag, info, d.reason);
      return;
    }
    const leftNow = (entry.window.endMs - Date.now()) / 1000;
    if (leftNow <= this.cfg.snipeMinSec) {
      entry.lastDecision = `sniper: terlambat (sisa ${leftNow.toFixed(1)}s), tidak menembak`;
      this.log.warn(`${tag} ${entry.lastDecision}`);
      return;
    }
    entry.scan.fired = true;
    if (opts.addSide && entry.opener) entry.opener.added = true;
    entry.snipeAttempts = (entry.snipeAttempts ?? 0) + 1;
    await this.placeOrder(entry, d, `${tag} [SNIPER${d.sizing.scaled ? ' +' : ''}${d.fast ? ' ⚡' : ''}]`, info + sizeNote);
  }

  /** Pengaman data segar sniper (SNIPE_FRESH_GUARD): hasil freshCheck dengan harga per detik terbaru. */
  async freshGuard(entry, side, est) {
    const c = this.cfg;
    const avgSec = resolverInfo(entry.market).averagingSeconds || 60;
    const nowMs = Date.now();
    const toMs = Math.floor(nowMs / 1000) * 1000;
    const fromMs = Math.min(toMs - 75_000, entry.window.endMs - avgSec * 1000);
    const data = await this.prices.recentCloses(entry.asset, fromMs, toMs);
    if (!data) return null;
    return freshCheck({
      closes: data.closes,
      fromMs: data.fromMs,
      nowMs: toMs,
      endMs: entry.window.endMs,
      strike: entry.strike.value,
      side,
      avgSec,
      sigmaFloor: Number.isFinite(est.sigma) ? est.sigma : 0,
      minZ: c.snipeFreshMinZ,
      momentumSec: c.snipeMomentumSec,
      momentumFrac: c.snipeMomentumFrac,
    });
  }

  /** Muat hasil pembuka semua akun untuk pembuka pintar (OPENER_SMART=true). */
  initOpenerSmart() {
    const c = this.cfg;
    let accounts = [];
    try {
      accounts = discoverAccounts(process.cwd()).filter((a) => fs.existsSync(path.join(a.logDir, 'decisions.jsonl')));
    } catch {
      /* folder tanpa file .env */
    }
    if (!accounts.length) accounts = [{ name: c.accountName || 'akun ini', logDir: c.logDir ?? 'logs' }];
    this.openerSmart = new OpenerSmart({ accounts, days: c.openerSmartDays, minN: c.openerSmartMinN, fullRoi: c.openerSmartFullRoi }).refresh();
    this.lastSmartRefresh = Date.now();
    const pro = this.openerSmart.proven();
    this.log.info(
      `Pembuka pintar AKTIF: taruhan $${c.openerUsd} → maks $${c.openerSmartMaxUsd} di kelompok terbukti | data ${this.openerSmart.count} posisi ${c.openerSmartDays} hari dari ${accounts.length} akun | ` +
        (pro.length ? pro.map((g) => `${g.key} ${Math.round(g.scale * 100)}%`).join(', ') : 'belum ada kelompok terbukti (semua pakai taruhan biasa)'),
    );
    if (c.openerMaxDailyLossUsd > 0 && c.openerMaxDailyLossUsd < 2 * c.openerSmartMaxUsd) {
      this.log.warn(`OPENER_MAX_DAILY_LOSS_USD ($${c.openerMaxDailyLossUsd}) kecil dibanding OPENER_SMART_MAX_USD ($${c.openerSmartMaxUsd}): satu-dua kekalahan bisa langsung menghentikan pembuka hari ini.`);
    }
  }

  /**
   * MODE PEMBUKA: sebelum jendela sniper, beli kecil (OPENER_USD) dari penjual yang ada bila model
   * melihat untung. Belajar sendiri: rentang harga yang terbukti rugi diblokir otomatis.
   * MODE PEMBELI AKHIR (mode 'late'): aturan yang sama tetapi DI jendela sniper (LATE_MIN_SEC..LATE_MAX_SEC),
   * hanya bila sniper tidak membeli. Batas, rem rugi harian, percobaan & pembelajaran terpisah (LATE_*).
   */
  async handleOpener(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd, mode = 'opener') {
    const c = this.cfg;
    const late = mode === 'late';
    if (entry.type === 'PARIMUTUEL') return;
    if (late) {
      if (secondsLeft > c.lateMaxSec || secondsLeft < c.lateMinSec) return;
      // Hanya aset & durasi market yang terbukti untung (bukan alasan "tidak membeli", jadi tidak ditulis)
      if (c.lateAssets?.length && !c.lateAssets.includes(entry.asset)) return;
      if ((entry.durationSec ?? 300) > (c.lateMaxDurationSec ?? Infinity)) return;
    } else if (secondsLeft > c.openerMaxSec) return;
    const r = late
      ? { name: 'akhir', title: 'pembeli akhir', usd: c.lateUsd, minProb: c.lateMinProb, minEdge: c.lateMinEdge, minPrice: c.lateMinPrice, maxPrice: c.lateMaxPrice, probMode: c.lateProbMode, maxAttempts: c.lateMaxAttempts, maxLoss: c.lateMaxDailyLossUsd, learn: c.lateLearnTrades }
      : { name: 'pembuka', title: 'pembuka', usd: c.openerUsd, minProb: c.openerMinProb, minEdge: c.openerMinEdge, minPrice: c.openerMinPrice, maxPrice: c.openerMaxPrice, probMode: c.openerProbMode, maxAttempts: c.openerMaxAttempts, maxLoss: c.openerMaxDailyLossUsd, learn: c.openerLearnTrades };
    // Pembeli akhir: alasan sniper tetap terlihat di dashboard, alasan mode akhir ditambahkan di belakangnya
    const base = late && entry.lastDecision ? `${entry.lastDecision} · ` : '';
    const say = (t) => (entry.lastDecision = `${base}${r.name}: ${t}`);
    if (!late && c.openerAssets?.length && !c.openerAssets.includes(entry.asset)) return say(`${entry.asset} tidak termasuk OPENER_ASSETS (${c.openerAssets.join(',')})`);
    if (Date.now() < this.tradingPausedUntil) return;
    if (!est.dataOk) return say('data per detik belum lengkap');
    const attemptsKey = late ? 'lateAttempts' : 'openerAttempts';
    if ((entry[attemptsKey] ?? 0) >= r.maxAttempts) return say(late ? 'sudah dicoba di round ini' : 'sudah dicoba, menunggu jendela sniper');
    const today = this.todayStats();
    if (c.dailyProfitTargetUsd > 0 && today.pnl >= c.dailyProfitTargetUsd) return say(`target harian tercapai (+$${today.pnl.toFixed(2)})`);
    const lossToday = late ? today.latePnl : today.openerPnl;
    if (r.maxLoss > 0 && lossToday <= -r.maxLoss) {
      const remKey = late ? 'lateRemDay' : 'openerRemDay';
      if (this[remKey] !== today.day) {
        this[remKey] = today.day;
        const snipeNote = c.snipeEnabled === false ? 'sniper tetap mode pantau (tidak membeli)' : 'sniper tetap jalan';
        this.log.warn(`Rem ${r.title} aktif: rugi ${r.title} hari ini $${(-lossToday).toFixed(2)} >= $${r.maxLoss}. Pembelian kecil ${r.title} berhenti sampai 07:00 WIB; ${snipeNote}.`);
        this.notify(`🛑 <b>Rem ${r.title} aktif</b>: rugi ${r.title} hari ini ${usd(lossToday, true)} (batas $${r.maxLoss}). Pembelian kecil ${r.title} berhenti sampai 07:00 WIB, ${snipeNote}.`);
      }
      return say(`rem: rugi ${r.title} hari ini $${(-lossToday).toFixed(2)}, lanjut besok`);
    }
    if (this.liveBook) {
      const live = this.liveBook.top(entry.market.id);
      if (live) {
        entry.book = live;
        entry.bookSource = 'gateway';
      }
    }
    const side = est.pUp >= 0.5 ? 'up' : 'down';
    const sp = (p) => (side === 'up' ? p : 1 - p);
    // min = paling hati-hati (mentah vs terkalibrasi); cal = peluang yang sudah dikoreksi dari hasil nyata
    const prob = r.probMode === 'cal' ? sp(est.pUp) : Math.min(sp(est.pUp), sp(pUpRaw));
    const rules = { ...c, openerUsd: r.usd, openerMinProb: r.minProb, openerMinEdge: r.minEdge, openerMinPrice: r.minPrice, openerMaxPrice: r.maxPrice };
    let d = decideOpener({ prob, side, book: entry.book, feeRate: entry.feeRate ?? 0, cfg: rules, exposureLeftUsd });
    if (d.action !== 'buy') return say(d.reason);
    d = { ...d, strategy: mode };
    let verdict = this.learner.openerVerdict(d.price, r.learn, Date.now(), mode);
    // Belajar per aset x arah (mis. hanya CC DOWN yang dilewati bila terbukti rugi)
    if (!verdict.blocked && !late && c.openerLearnBySide) verdict = this.learner.openerSideVerdict(entry.asset, d.side, r.learn, Date.now(), mode);
    if (verdict.blocked) {
      const key = `${mode}:${today.day}:${verdict.bucket}`;
      this.openerBlockLogged ??= new Set();
      if (!this.openerBlockLogged.has(key)) {
        this.openerBlockLogged.add(key);
        this.log.warn(`Bot belajar: ${r.title}: ${verdict.reason}; dilewati sampai hasilnya membaik`);
        this.notify(`🧠 <b>Bot belajar</b>: ${r.title}: ${h(verdict.reason)}. Dilewati sampai hasilnya membaik.`);
      }
      return say(`dilewati, ${verdict.reason}`);
    }
    if (!late && this.openerSmart && c.openerSmartMaxUsd > r.usd) {
      // Pembuka pintar: taruhan lebih besar hanya di kelompok aset x harga yang terbukti untung
      const v = this.openerSmart.verdict(entry.asset, d.price);
      const smart = { group: v.key, scale: Math.round(v.scale * 100) / 100, n: v.stats?.n ?? 0, roi: v.stats ? Math.round(v.stats.roi * 1000) / 1000 : null, reason: v.reason };
      if (v.scale > 0) {
        const d2 = decideOpener({ prob, side, book: entry.book, feeRate: entry.feeRate ?? 0, cfg: { ...rules, openerUsd: smartUsd(r.usd, c.openerSmartMaxUsd, v.scale) }, exposureLeftUsd });
        if (d2.action === 'buy' && d2.quantity > d.quantity) d = { ...d2, strategy: mode };
      }
      d = { ...d, smart };
    }
    if (entry.bookSource === 'gateway' && c.snipeCapToDepth !== false) {
      const depth = Math.floor(this.liveBook.depth(entry.market.id, side, d.price));
      d = { ...d, depthAtPrice: depth }; // dicatat: berapa saham tersedia di harga ini (kapasitas)
      if (depth >= 1 && depth < d.quantity) d = { ...d, quantity: depth, stakeUsd: depth * d.price };
    }
    entry[attemptsKey] = (entry[attemptsKey] ?? 0) + 1;
    entry.opener ??= { side, orderIds: [], added: false };
    entry.opener.side = side;
    entry.opener.late = late;
    say(`BELI ${side.toUpperCase()} @ ${d.price.toFixed(2)} · $${d.stakeUsd.toFixed(2)} · untung ~${(d.ev * 100).toFixed(1)}¢/kontrak${d.smart?.scale > 0 ? ` · pintar ${Math.round(d.smart.scale * 100)}%` : ''}`);
    await this.placeOrder(entry, d, `${tag} [${late ? 'AKHIR' : 'PEMBUKA'}]`, info);
    if (entry.order?.id && !entry.order.dry) entry.opener.orderIds.push(entry.order.id);
  }

  /**
   * BAYANGAN pembuka sampai detik akhir (sisa SNIPE_MAX_SEC..SNIPE_MIN_SEC detik), TANPA membeli:
   * - 'opener-end': belum ada posisi, aturan pembuka (yakin, untung minimal, harga, aset, pembelajaran) terpenuhi
   *   -> dicatat seandainya pembuka tetap membeli di detik akhir.
   * - 'opener-flip': sudah memegang posisi pembuka, lalu arah BERBALIK dan sisi baru lolos aturan pembuka yang sama
   *   -> dicatat seandainya bot membeli sisi baru (melindungi posisi). Dinilai dengan hasil round sesungguhnya.
   * Masing-masing paling banyak sekali per market.
   */
  shadowOpenerEnd(entry, secondsLeft, est, pUpRaw) {
    const c = this.cfg;
    if (entry.type === 'PARIMUTUEL' || !est.dataOk || secondsLeft <= this.tradeWindow().stopAt) return;
    if (c.openerAssets?.length && !c.openerAssets.includes(entry.asset)) return;
    const held = entry.opener && entry.hasPosition && !entry.bet ? entry.opener.side : null;
    const kind = held ? 'flip' : !entry.order && !entry.hasPosition && !entry.bet && !c.lateEnabled ? 'end' : null;
    if (!kind) return;
    entry.shadowEnd ??= {};
    if (entry.shadowEnd[kind]) return;
    const side = est.pUp >= 0.5 ? 'up' : 'down';
    if (kind === 'flip' && side === held) return;
    const sp = (p) => (side === 'up' ? p : 1 - p);
    const prob = c.openerProbMode === 'cal' ? sp(est.pUp) : Math.min(sp(est.pUp), sp(pUpRaw));
    const d = decideOpener({ prob, side, book: entry.book, feeRate: entry.feeRate ?? 0, cfg: c, exposureLeftUsd: c.openerUsd });
    if (d.action !== 'buy') return;
    // Pembelajaran pembuka tetap berlaku (rentang harga / aset x arah yang terbukti rugi dilewati)
    let v = this.learner.openerVerdict(d.price, c.openerLearnTrades, Date.now(), 'opener');
    if (!v.blocked && c.openerLearnBySide) v = this.learner.openerSideVerdict(entry.asset, side, c.openerLearnTrades, Date.now(), 'opener');
    if (v.blocked) return;
    entry.shadowEnd[kind] = true;
    const rec = {
      kind: 'shadow',
      live: this.live,
      strategy: `opener-${kind}`,
      marketId: entry.market.id,
      asset: entry.asset,
      side,
      price: d.price,
      quantity: d.quantity,
      prob,
      secondsLeft: Math.round(secondsLeft),
      feeRate: entry.feeRate ?? 0,
      // Zona yang oleh sniper dianggap "harga mencurigakan" (sangat yakin tapi penjual murah)
      suspicious: prob >= c.snipeMinProb && d.price < (c.snipeMinPrice ?? 0),
    };
    if (held) rec.held = { side: held, quantity: entry.paper?.quantity ?? null, price: entry.paper?.price ?? null };
    this.log.journal(rec);
    const what = held ? `BALIK ARAH: memegang ${held.toUpperCase()}, akan membeli ${side.toUpperCase()}` : `detik akhir: akan membeli ${side.toUpperCase()}`;
    this.log.info(`[${this.label(entry)} ${Math.round(secondsLeft)}s] bayangan pembuka ${what} @ ${d.price.toFixed(2)} (yakin ${(prob * 100).toFixed(1)}%), tidak dikirim`);
  }

  /**
   * BAYANGAN "berbalik murah" (sisa CHEAP.sec detik sampai SNIPE_MIN_SEC), TANPA membeli: model yakin >= CHEAP.minProb
   * pada satu arah, tetapi pasar masih menjual sisi itu murah (< CHEAP.maxPrice) dan untung yang diharapkan
   * >= CHEAP.minEdge. Pembelian kecil (CHEAP.usd) di harga murah: rugi paling banyak CHEAP.usd, bila menang dibayar
   * berlipat. Sekali per market; pada evaluasi berikutnya dicek apakah penjual murah itu MASIH ADA (realistis atau
   * hanya harga sekejap). Dinilai dengan hasil round di laporan `bayangan`.
   */
  shadowCheap(entry, secondsLeft, est, pUpRaw) {
    if (entry.type === 'PARIMUTUEL' || !est.dataOk || secondsLeft <= this.tradeWindow().stopAt) return;
    const p = entry.cheapShadow;
    if (p?.written) return;
    if (p) {
      const ask = entry.book?.[p.side]?.bestAsk ?? null;
      this.writeCheapShadow(entry, ask !== null && ask <= p.price + 1e-9);
      return;
    }
    // Aturan sama dengan uang asli (decideCheap); modal bayangan tetap CHEAP.usd ($2) agar laporan lama sebanding
    const d = decideCheap({ pUp: est.pUp, pUpRaw, book: entry.book, feeRate: entry.feeRate ?? 0, feeModel: this.cfg.feeModel });
    if (d.action !== 'buy') return;
    const { side, prob, price: ask, quantity } = d;
    const held = entry.hasPosition ? (entry.opener?.side ?? entry.paper?.side ?? null) : null;
    const ctx = this.cheapContext(entry, side, est);
    entry.cheapShadow = { side, price: ask, quantity, prob, secondsLeft: Math.round(secondsLeft), feeRate: entry.feeRate ?? 0, at: new Date().toISOString(), atMs: Date.now(), held, ...ctx };
    this.log.info(`[${this.label(entry)} ${Math.round(secondsLeft)}s] bayangan BERBALIK MURAH: model ${side.toUpperCase()} ${(prob * 100).toFixed(1)}%, pasar menjual @ ${ask.toFixed(2)} -> akan membeli ${quantity} kontrak (~$${(quantity * ask).toFixed(2)})${this.moveNote(ctx.move)}, tidak dikirim`);
  }

  /**
   * Keadaan harga saat berbalik murah memutuskan: harga, acuan, rata-rata 60 dtk yang sudah berjalan, dan arah gerak
   * harga ~10 detik terakhir dilihat dari sisi yang dibeli (hanya dicatat untuk laporan, tidak memengaruhi keputusan).
   */
  cheapContext(entry, side, est) {
    const spot = Number.isFinite(est.spot) ? est.spot : null;
    const ago = typeof this.prices?.spotAgo === 'function' ? this.prices.spotAgo(entry.asset) : null;
    const move = ago && spot ? priceMove({ side, spot, before: ago.p, ageMs: ago.ageMs, sigma: est.sigma }) : null;
    return {
      spot,
      strike: Number.isFinite(entry.strike?.value) ? entry.strike.value : null,
      knownAvg: Number.isFinite(est.knownAvg) ? est.knownAvg : null,
      knownCount: est.knownCount ?? 0,
      sigma: Number.isFinite(est.sigma) ? est.sigma : null,
      move,
    };
  }

  /** Teks log arah gerak harga, mis. " | harga 10 dtk: melawan -0.021%". */
  moveNote(move) {
    const dir = moveDir(move);
    return dir ? ` | harga ${Math.round(move.sec)} dtk: ${dir} ${move.pct >= 0 ? '+' : ''}${move.pct.toFixed(3)}%` : '';
  }

  writeCheapShadow(entry, stillThere) {
    const p = entry.cheapShadow;
    if (!p || p.written) return;
    p.written = true;
    this.log.journal({
      kind: 'shadow',
      live: this.live,
      strategy: 'cheap',
      marketId: entry.market.id,
      asset: entry.asset,
      side: p.side,
      price: p.price,
      quantity: p.quantity,
      prob: p.prob,
      secondsLeft: p.secondsLeft,
      feeRate: p.feeRate,
      shotAt: p.at,
      stillThere, // true/false = penjual murah masih ada / sudah hilang saat dicek lagi; null = tidak sempat dicek
      recheckMs: stillThere === null ? null : Date.now() - p.atMs,
      heldSide: p.held,
      spot: p.spot ?? null,
      strike: p.strike ?? null,
      knownAvg: p.knownAvg ?? null,
      knownCount: p.knownCount ?? 0,
      sigma: p.sigma ?? null,
      move: p.move ?? null,
    });
  }

  /**
   * BERBALIK MURAH UANG ASLI (CHEAP_ENABLED=true, default mati). Aturan sama dengan bayangan (decideCheap): sisa
   * CHEAP.sec detik terakhir, model yakin >= 60%, pasar menjual sisi itu < 0.50, untung >= 10¢/kontrak. Modal kecil
   * CHEAP_USD, sekali per round, hanya bila round ini belum ada posisi/order. Order yang tidak langsung terisi
   * dibatalkan pada evaluasi berikutnya (tidak dikejar). Rem CHEAP_MAX_DAILY_LOSS_USD: rugi berbalik murah hari ini
   * + modal yang masih dipertaruhkan + pembelian ini tidak boleh melewati batas.
   */
  async handleCheap(entry, secondsLeft, est, pUpRaw, tag, info, exposureLeftUsd) {
    const c = this.cfg;
    if (entry.type === 'PARIMUTUEL' || entry.cheapLive || secondsLeft > CHEAP.sec || secondsLeft <= this.tradeWindow().stopAt) return;
    if (c.cheapAssets?.length && !c.cheapAssets.includes(entry.asset)) return;
    if (Date.now() < this.tradingPausedUntil || !est.dataOk) return;
    const today = this.todayStats();
    if (c.dailyProfitTargetUsd > 0 && today.pnl >= c.dailyProfitTargetUsd) return;
    if (this.liveBook) {
      const live = this.liveBook.top(entry.market.id);
      if (live) {
        entry.book = live;
        entry.bookSource = 'gateway';
      }
    }
    let d = decideCheap({ pUp: est.pUp, pUpRaw, book: entry.book, feeRate: entry.feeRate ?? 0, feeModel: c.feeModel, usd: c.cheapUsd, exposureLeftUsd });
    if (d.action !== 'buy') return;
    const { move, sigma } = this.cheapContext(entry, d.side, est);
    d = { ...d, move, sigma }; // dicatat di order (arah gerak harga), tidak memengaruhi keputusan
    const base = entry.lastDecision ? `${entry.lastDecision} · ` : '';
    const max = c.cheapMaxDailyLossUsd;
    if (max > 0) {
      const cost = d.quantity * (d.price + feeFor(d.price, entry.feeRate ?? 0, c.feeModel));
      const lost = -today.cheapPnl;
      if (lost + cost > max + 1e-9) {
        if (this.cheapRemDay !== today.day) {
          this.cheapRemDay = today.day;
          this.log.warn(`Rem berbalik murah aktif: rugi berbalik murah hari ini $${Math.max(0, lost).toFixed(2)} (batas $${max}). Berbalik murah berhenti sampai 07:00 WIB.`);
          this.notify(`🛑 <b>Rem berbalik murah aktif</b>: rugi hari ini ${usd(today.cheapPnl, true)} (batas $${max}). Berbalik murah berhenti sampai 07:00 WIB.`);
        }
        entry.lastDecision = `${base}berbalik murah: rem, rugi hari ini $${Math.max(0, lost).toFixed(2)}, lanjut besok`;
        return;
      }
      const atRisk = this.cheapAtRisk();
      if (lost + atRisk + cost > max + 1e-9) {
        entry.lastDecision = `${base}berbalik murah: menunggu posisi berbalik murah lain selesai (modal dipertaruhkan $${atRisk.toFixed(2)}, batas rugi $${max})`;
        return;
      }
    }
    entry.cheapLive = { side: d.side, orderIds: [] };
    entry.lastDecision = `${base}berbalik murah: BELI ${d.side.toUpperCase()} @ ${d.price.toFixed(2)} · $${d.stakeUsd.toFixed(2)} · yakin ${(d.prob * 100).toFixed(1)}%`;
    await this.placeOrder(entry, d, `${tag} [BERBALIK MURAH]`, info + this.moveNote(move));
    if (entry.order?.id && !entry.order.dry) entry.cheapLive.orderIds.push(entry.order.id);
  }

  /** Modal berbalik murah yang sedang dipertaruhkan (order terbuka + posisi yang belum selesai), semua market. */
  cheapAtRisk() {
    let total = 0;
    for (const e of this.markets.values()) {
      if (!e.cheapLive) continue;
      if (e.order) total += e.order.price * e.order.quantity;
      else if (e.hasPosition && e.paper?.strategy === 'cheap') total += e.paper.price * e.paper.quantity + (e.paper.fee ?? 0);
    }
    return total;
  }

  /** Sisa batas exposure (live: juga dibatasi saldo tersedia, sisakan 2% untuk fee & pembulatan). */
  exposureLeft(entry) {
    let left = this.cfg.maxOpenExposureUsd - this.exposureUsd() + (entry.order ? entry.order.price * entry.order.quantity : 0);
    if (this.live && Number.isFinite(this.account.available)) left = Math.min(left, this.account.available * 0.98);
    return left;
  }

  /** Ikuti order book market yang mendekati penutupan; lepaskan yang sudah selesai. */
  syncLiveBook() {
    const lb = this.liveBook;
    const lead = this.cfg.liveBookLeadSec ?? 120;
    const now = Date.now();
    for (const e of this.markets.values()) {
      const id = e.market.id;
      const left = (e.window.endMs - now) / 1000;
      if (e.type === 'PARIMUTUEL') continue;
      if (left <= lead && left > -5) {
        if (!lb.isTracked(id)) lb.track(id, { upId: e.sides.up.engineId ?? 'out_0', downId: e.sides.down.engineId ?? 'out_1' });
        // Snapshot segar tepat sebelum jendela tembak dibuka
        if (!e.liveRefreshed && left <= this.cfg.snipeMaxSec + 10) {
          e.liveRefreshed = true;
          lb.refresh(id);
        }
      } else if (left <= -5 && lb.isTracked(id)) lb.untrack(id);
    }
    for (const id of [...lb.markets.keys()]) if (!this.markets.has(id)) lb.untrack(id);
  }

  /**
   * Satu pesan Telegram bila order book langsung (gateway) terputus lebih dari GATEWAY_ALERT_MIN menit,
   * dan satu pesan saat tersambung lagi. Selama terputus bot tetap trading memakai REST.
   */
  checkLiveBookHealth(now = Date.now()) {
    const lb = this.liveBook;
    const minutes = this.cfg.gatewayAlertMin ?? 5;
    if (!lb || !(minutes > 0)) return;
    const since = lb.connected ? null : lb.downSince;
    if (since !== null && since !== undefined && !this.gatewayAlertSince && now - since >= minutes * 60_000) {
      this.gatewayAlertSince = since;
      const at = new Date(since + 7 * 3600_000).toISOString().slice(11, 16);
      this.log.warn(`Order book langsung (gateway) terputus sejak ${at} WIB: ${lb.lastError ?? '-'}`);
      this.notify(
        `⚠️ <b>Order book langsung terputus</b> sejak ${at} WIB (${Math.round((now - since) / 60_000)} menit)\n` +
          `Error: <code>${h(String(lb.lastError ?? '-')).slice(0, 200)}</code>\n` +
          'Bot tetap trading memakai REST (lebih lambat). Pesan berikutnya dikirim saat tersambung lagi.',
      );
    } else if (lb.connected && this.gatewayAlertSince) {
      const mins = Math.round((now - this.gatewayAlertSince) / 60_000);
      this.gatewayAlertSince = null;
      this.notify(`✅ <b>Order book langsung tersambung lagi</b> (terputus ±${mins} menit). Mode kilat aktif kembali.`);
    }
  }

  /** Dipanggil LiveBook setiap ada perubahan order book (seketika, tanpa menunggu tick). */
  onBookChange(id, kind) {
    if (kind === 'trade' || this.stopping) return;
    const entry = this.markets.get(id);
    if (!entry) return;
    this.fastSnipe(entry).catch((e) => this.log.debug(`[${this.label(entry)}] tembak kilat gagal: ${e.message}`));
  }

  /**
   * TEMBAK KILAT: penjual muncul di jendela tembak -> evaluasi saat itu juga dengan order book langsung
   * dan peluang dari evaluasi terakhir (maks ~2,5 dtk). Semua syarat & pengaman sniper tetap sama.
   */
  async fastSnipe(entry) {
    const c = this.cfg;
    if (c.strategy !== 'sniper' || !this.liveBook || this.stopping) return;
    if (this.halted || this.paused || entry.order || entry.bet) return;
    if (entry.hasPosition && !(entry.lastEst?.addSide && entry.opener && !entry.opener.added)) return;
    if (this.foreignMarkets.has(entry.market.id)) return;
    const left = (entry.window.endMs - Date.now()) / 1000;
    if (left > c.snipeMaxSec || left <= c.snipeMinSec) return;
    const le = entry.lastEst;
    if (!le || Date.now() - le.at > 2500) return; // tunggu evaluasi peluang berikutnya
    const book = this.liveBook.top(entry.market.id);
    if (!book) return;
    const side = le.est.pUp >= 0.5 ? 'up' : 'down';
    if (le.addSide && side !== le.addSide) return;
    const ask = book[side]?.bestAsk ?? null;
    // Hanya bila ada penjual di sisi yang diunggulkan dengan harga yang mungkin ditembak
    if (ask === null || ask > c.snipeMaxPrice || ask < (c.snipeMinPrice ?? 0)) return;
    if (entry.busy) {
      entry.retrigger = true;
      return;
    }
    entry.busy = true;
    try {
      entry.book = book;
      entry.bookSource = 'gateway';
      const tag = `[${this.label(entry)} ${Math.round(left)}s]`;
      await this.handleSnipe(entry, left, le.est, le.pUpRaw, tag, le.info, this.exposureLeft(entry), { fromEvent: true, addSide: le.addSide ?? null });
    } finally {
      entry.busy = false;
    }
  }

  /**
   * Mode "selalu aktif": bila sniper belum menembak sampai detik-detik terakhir, kirim order
   * percobaan 1 kontrak pada sisi yang diunggulkan. Tujuannya mengumpulkan data hasil nyata
   * di harga pasar (dicatat sebagai strategi 'sniper-probe', tidak memengaruhi rem & kepercayaan sniper).
   */
  async maybeProbe(entry, secondsLeft, { prob, side, ask }, tag, info, why) {
    const c = this.cfg;
    if (!c.snipeProbeEveryRound || c.snipeEnabled === false || entry.scan?.fired || entry.scan?.probe) return;
    if (secondsLeft > c.snipeProbeAtSec) return;
    if (!(prob >= c.snipeProbeMinProb) || ask === null || ask > c.snipeProbeMaxPrice) return;
    const fee = feeFor(ask, entry.feeRate ?? 0, c.feeModel);
    const d = { action: 'buy', strategy: 'sniper-probe', side, prob, price: ask, ask, quantity: 1, stakeUsd: ask, ev: prob - ask - fee, fillsNow: true, probe: true };
    entry.scan.probe = true;
    entry.lastDecision = `probe 1 kontrak ${side.toUpperCase()} @ ${ask.toFixed(2)} (sniper tidak menembak: ${why})`;
    await this.placeOrder(entry, d, `${tag} [PROBE]`, info);
  }

  /** Detail saat order terisi: sisa waktu, peluang model, ask, dan edge setelah fee. */
  fillInfo(entry, side, price) {
    const ev = entry.lastEval;
    const prob = ev ? (side === 'up' ? ev.pUp : 1 - ev.pUp) : null;
    const fee = entry.feeRate ?? 0;
    return {
      secondsLeft: Math.round((entry.window.endMs - Date.now()) / 1000),
      prob,
      pUpRaw: ev?.pUpRaw ?? null,
      ask: entry.book?.[side]?.bestAsk ?? null,
      edge: prob !== null ? prob - price - feeFor(price, fee, this.cfg.feeModel) : null,
      knownCount: ev?.knownCount ?? 0,
      at: Date.now(),
    };
  }

  /** Tambahkan hasil market ke statistik & riwayat dashboard (dipakai juga saat memuat log). */
  applySettleRecord(r) {
    const s = this.stats;
    const pUp = r.lastEval?.pUp;
    s.settled++;
    if (Number.isFinite(pUp)) {
      s.scored++;
      s.brierSum += brier(pUp, r.outcomeUp);
      if ((pUp >= 0.5 ? 1 : 0) === r.outcomeUp) s.correct++;
    }
    const [t] = tradesFromRecords([r]);
    let trade = null;
    if (t) {
      const key = t.strategy ?? 'model';
      const ss = (this.stratStats[key] ??= { trades: 0, wins: 0, pnl: 0, cost: 0 });
      ss.trades++;
      ss.pnl += t.pnl;
      ss.cost += t.cost;
      if (t.won) ss.wins++;
      trade = { side: t.side, price: t.price, quantity: t.quantity, won: t.won, pnl: t.pnl, probe: t.probe, strategy: t.strategy, secondsLeft: t.secondsLeft, prob: t.prob, edge: t.edge, durationSec: r.durationSec ?? null };
      s.paperPnl += t.pnl;
      s.trades++;
      if (t.won) s.wins++;
      const ts = Date.parse(r.ts) || Date.now();
      this.recentTrades.push({ ts, pnl: t.pnl, won: t.won, strategy: t.strategy });
      const cutoff = Date.now() - 48 * 3600_000;
      while (this.recentTrades.length && this.recentTrades[0].ts < cutoff) this.recentTrades.shift();
    }
    this.history.push({
      durationSec: r.durationSec ?? null,
      ts: Date.parse(r.ts) || Date.now(),
      endMs: r.endMs ?? (Date.parse(r.ts) || Date.now()),
      marketId: r.marketId,
      asset: r.asset,
      question: r.question ?? '',
      outcome: r.outcomeUp ? 'up' : 'down',
      source: r.source,
      pUp,
      correct: Number.isFinite(pUp) ? (pUp >= 0.5 ? 1 : 0) === r.outcomeUp : null,
      trade,
    });
    if (this.history.length > 500) this.history.shift();
    return trade;
  }

  // ------------------------------------------------------------------ kontrol & dashboard

  async setPaused(paused) {
    this.paused = paused;
    this.log.warn(paused ? 'Trading DIJEDA dari dashboard.' : 'Trading DILANJUTKAN dari dashboard.');
    if (paused) for (const entry of this.markets.values()) await this.cancelOrder(entry, 'dijeda');
  }

  async cancelAll() {
    this.log.warn('Membatalkan semua order bot (permintaan dashboard).');
    for (const entry of this.markets.values()) await this.cancelOrder(entry, 'dibatalkan dari dashboard');
  }

  resumeAfterHalt() {
    if (!this.halted) return;
    this.log.warn(`Rem darurat dilepas manual (sebelumnya: ${this.halted}).`);
    this.halted = null;
  }

  /** Rata-rata harga per detik 60 detik terakhir tiap aset (sumber sama dengan perhitungan TWAP resmi). */
  async refreshRollingTwap() {
    if (this.twapBusy || typeof this.prices?.secondCloses !== 'function') return;
    this.twapBusy = true;
    try {
      const end = Math.floor(Date.now() / 1000) * 1000;
      await Promise.all(
        this.cfg.assets.map(async (a) => {
          if (this.prices.liveCloses?.(a, end - 60_000, end)?.count >= 45) return; // stream real-time aktif: tidak perlu REST
          const r = await this.prices.secondCloses(a, end - 60_000, end).catch(() => null);
          if (r?.count >= 45) this.twapRolling.set(a, { avg: r.sum / r.count, count: r.count, at: end });
        }),
      );
    } finally {
      this.twapBusy = false;
    }
  }

  /**
   * TWAP jendela resmi satu market dari stream real-time (tanpa request): detik-detik jendela yang sudah lewat,
   * sampai 60/60 saat market tutup. null bila stream tidak aktif / belum menutup jendela.
   */
  liveWindowTwap(e, now = Date.now()) {
    if (typeof this.prices?.liveCloses !== 'function') return null;
    const avgSec = e.avgSec ?? 60;
    const ws = e.window.endMs - avgSec * 1000;
    const upto = Math.min(e.window.endMs, Math.floor(now / 1000) * 1000);
    if (upto <= ws) return null;
    const seconds = Math.round((upto - ws) / 1000);
    const r = this.prices.liveCloses(e.asset, ws, upto);
    if (!r?.count || r.count < seconds) return null; // harus lengkap tiap detik, kalau tidak pakai angka evaluasi bot
    return { avg: r.sum / r.count, seconds, count: r.count, at: upto, source: r.source };
  }

  /** Data ringkas untuk dashboard (tanpa API key/rahasia). */
  snapshot() {
    const now = Date.now();
    // Perkiraan TWAP (rata-rata 60 detik terakhir) real-time per aset, dihitung sekali per snapshot
    const rollingCache = new Map();
    const liveRolling = (asset) => {
      if (!rollingCache.has(asset)) {
        const end = Math.floor(now / 1000) * 1000;
        const r = typeof this.prices?.liveCloses === 'function' ? this.prices.liveCloses(asset, end - 60_000, end) : null;
        rollingCache.set(asset, r?.count >= 45 ? { avg: r.sum / r.count, count: r.count, at: end, live: true } : null);
      }
      return rollingCache.get(asset);
    };
    const c = this.cfg;
    const s = this.stats;
    const lock = this.lock ? this.lock.status() : null;
    const markets = [...this.markets.values()]
      .sort((a, b) => a.window.endMs - b.window.endMs)
      .map((e) => ({
        id: e.market.id,
        asset: e.asset,
        type: e.type,
        durationSec: e.durationSec ?? null,
        question: e.market.question ?? e.market.title ?? '',
        startMs: e.window.startMs,
        endMs: e.window.endMs,
        secondsLeft: (e.window.endMs - now) / 1000,
        upLabel: e.sides.up.label,
        downLabel: e.sides.down.label,
        strike: e.strike?.value ?? null,
        strikeSource: e.strike?.source ?? null,
        twapKnown: e.lastEval?.knownCount ? { avg: e.lastEval.knownAvg, count: e.lastEval.knownCount } : null,
        twap: twapView({ endMs: e.window.endMs, avgSec: (e.avgSec ??= resolverInfo(e.market).averagingSeconds || 60), lastEval: e.lastEval, rolling: liveRolling(e.asset) ?? this.twapRolling.get(e.asset), live: this.liveWindowTwap(e, now), now }),
        book: e.book ?? null,
        bookSource: e.bookSource ?? null,
        feeRate: e.feeRate ?? null,
        arb: e.arb ?? null,
        pUp: e.lastEval?.pUp ?? null,
        pUpRaw: e.lastEval?.pUpRaw ?? null,
        spot: e.lastEval?.spot ?? null,
        evalAgeSec: e.lastEval ? (now - e.lastEval.at) / 1000 : null,
        decision: e.lastDecision ?? null,
        order: e.order ? { side: e.order.side, price: e.order.price, quantity: e.order.quantity, dry: !!e.order.dry } : null,
        hasPosition: e.hasPosition || !!e.bet,
        // Posisi yang dipegang di market ini (dashboard gabungan semua akun)
        position: e.paper && (e.hasPosition || !this.live) ? { side: e.paper.side, price: e.paper.price, quantity: e.paper.quantity, strategy: e.paper.strategy ?? null } : null,
        foreign: this.foreignMarkets.has(e.market.id),
      }));

    const prices = {};
    for (const a of c.assets) {
      const cached = this.prices.cache?.get(a)?.data;
      if (!cached) continue;
      const cutoff = now - 60 * 60_000;
      prices[a] = {
        spot: cached.spot,
        source: cached.source,
        series: cached.series.filter((p) => p.t >= cutoff).map((p) => [p.t, p.p]),
      };
    }

    return {
      now,
      mode: this.live ? 'LIVE' : 'DRY-RUN',
      startedAt: this.startedAt,
      paused: this.paused,
      halted: this.halted,
      maintenance: Date.now() < this.tradingPausedUntil ? { until: this.tradingPausedUntil, reason: this.maintenanceReason } : null,
      account: { ...this.account, dayPnl: this.live ? this.dayPnl : null, bankroll: this.bankroll, sim: this.simAccount(lock) },
      exposureUsd: this.exposureUsd(),
      config: {
        strategy: c.strategy,
        bookSource: this.liveBook ? 'gateway' : 'rest',
        snipe:
          c.strategy === 'sniper'
            ? {
                minProb: c.snipeMinProb,
                maxPrice: c.snipeMaxPrice,
                minEv: c.snipeMinEv,
                usd: c.snipeUsd,
                maxUsd: c.snipeMaxUsd,
                lockedUsd: c.snipeLockedUsd,
                minPrice: c.snipeMinPrice,
                minProfitUsd: c.snipeMinProfitUsd,
                minProfitMaxUsd: c.snipeMinProfitMaxUsd,
                lockZ: c.snipeLockZ,
                lockConfirmSec: c.snipeLockConfirmSec,
                cheapPrice: c.snipeCheapPrice,
                cheapMinProb: c.snipeCheapMinProb,
                maxLossesPerDay: c.snipeMaxLossesPerDay,
                dailyTarget: c.dailyProfitTargetUsd,
                feeModel: c.feeModel,
                trust: this.learner.sniperTrust(c.snipeTrustTrades),
                probeEveryRound: c.snipeProbeEveryRound,
                scan: this.learner.snipeScanSummary(c.snipeMinEv),
                late: c.lateEnabled
                  ? { usd: c.lateUsd, minProb: c.lateMinProb, minEdge: c.lateMinEdge, minPrice: c.lateMinPrice, maxPrice: c.lateMaxPrice, minSec: c.lateMinSec, maxSec: c.lateMaxSec, assets: c.lateAssets, maxDurationSec: c.lateMaxDurationSec, maxDailyLossUsd: c.lateMaxDailyLossUsd }
                  : null,
              }
            : null,
        assets: c.assets,
        durations: c.marketDurations,
        maxOrderUsd: c.maxOrderUsd,
        maxOpenExposureUsd: c.maxOpenExposureUsd,
        maxDailyLossUsd: c.maxDailyLossUsd,
        minEdge: c.minEdge,
        kellyFraction: c.kellyFraction,
        tradeWhenSecondsLeft: this.tradeWindow().startAt,
        stopSecondsLeft: this.tradeWindow().stopAt,
        sigmaMultiplier: c.sigmaMultiplier,
      },
      stats: {
        settled: s.settled,
        accuracy: s.scored ? s.correct / s.scored : null,
        brier: s.scored ? s.brierSum / s.scored : null,
        trades: s.trades,
        wins: s.wins,
        pnl: s.paperPnl,
        today: this.todayStats(),
        byStrategy: this.stratStats,
      },
      accountName: c.accountName || null,
      latency: {
        ping: this.latency?.snapshot?.() ?? null,
        api: this.api?.timing ?? null,
      },
      liveBook: this.liveBook ? this.liveBook.status() : null,
      lock,
      markets,
      prices,
      history: this.history.slice(-200),
      // Untuk dashboard gabungan: semua posisi bot 24 jam terakhir (kurva PnL) dan hasil terbaru yang ada posisinya.
      // history di atas berisi SEMUA market selesai (200 terakhir = ~3 jam), sehingga posisi lebih lama tidak ikut.
      trades24h: this.recentTrades.filter((t) => t.ts >= now - 24 * 3600_000 && BOT_STRATEGIES.includes(t.strategy)).map((t) => [t.ts, Math.round(t.pnl * 100) / 100]),
      tradeHistory: this.history.filter((x) => x.trade).slice(-30),
      logs: this.log.recent ? this.log.recent(150) : [],
      learning: this.learner.report(),
    };
  }
}
