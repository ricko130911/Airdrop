import fs from 'node:fs';
import path from 'node:path';

/** Muat file .env sederhana (tanpa dependensi). Variabel yang sudah ada di environment tidak ditimpa. */
export function loadDotEnv(file = path.resolve(process.cwd(), '.env')) {
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, 'utf8').split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Za-z0-9_]+)\s*=\s*(.*?)\s*$/);
    if (!m) continue;
    let value = m[2];
    if (/^(['"]).*\1$/.test(value)) value = value.slice(1, -1);
    if (process.env[m[1]] === undefined) process.env[m[1]] = value;
  }
}

function num(name, def) {
  const raw = process.env[name];
  if (raw === undefined || raw === '') return def;
  const v = Number(raw);
  if (!Number.isFinite(v)) throw new Error(`Config ${name} harus berupa angka, didapat "${raw}"`);
  return v;
}

function bool(name, def) {
  const raw = process.env[name];
  if (raw === undefined || raw === '') return def;
  return /^(1|true|yes|ya|on)$/i.test(raw);
}

function str(name, def = '') {
  const raw = process.env[name];
  return raw === undefined || raw === '' ? def : raw;
}

/**
 * File .env yang dipakai. Default `.env`; untuk akun lain jalankan dengan ENV_FILE=.env.akun2
 * (ecosystem.config.cjs melakukannya otomatis untuk setiap file .env.<nama>).
 */
export function envFilePath() {
  const f = process.env.ENV_FILE;
  return f ? path.resolve(process.cwd(), f) : path.resolve(process.cwd(), '.env');
}

/** Nama akun dari nama file: .env -> '' (akun utama), .env.akun2 -> 'akun2'. */
export function accountFromEnvFile(file) {
  const base = path.basename(file);
  return base.startsWith('.env.') ? base.slice(5) : '';
}

export function loadConfig() {
  const envFile = envFilePath();
  if (process.env.ENV_FILE && !fs.existsSync(envFile)) throw new Error(`ENV_FILE ${envFile} tidak ditemukan`);
  loadDotEnv(envFile);
  const fileAccount = accountFromEnvFile(envFile);
  const cfg = {
    envFile,
    // Nama akun (tampil di dashboard & Telegram). Kosong = akun utama
    accountName: str('ACCOUNT_NAME', fileAccount),
    apiKey: str('UNHEDGED_API_KEY'),
    apiBaseUrl: str('API_BASE_URL', 'https://api.unhedged.gg').replace(/\/+$/, ''),
    dryRun: bool('DRY_RUN', true),
    assets: str('ASSETS', 'BTC,ETH,SOL,CC')
      .split(',')
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean),

    maxOrderUsd: num('MAX_ORDER_USD', 5),
    kellyFraction: num('KELLY_FRACTION', 0.25),
    bankrollUsd: num('BANKROLL_USD', null),
    maxDailyLossUsd: num('MAX_DAILY_LOSS_USD', 25),
    maxOpenExposureUsd: num('MAX_OPEN_EXPOSURE_USD', 20),

    minEdge: num('MIN_EDGE', 0.05),
    maxPrice: num('MAX_PRICE', 0.92),
    minPrice: num('MIN_PRICE', 0.05),
    tradeWhenSecondsLeft: num('TRADE_WHEN_SECONDS_LEFT', 180),
    stopSecondsLeft: num('STOP_SECONDS_LEFT', 15),
    sigmaMultiplier: num('SIGMA_MULTIPLIER', 1.3),
    momentumWeight: num('MOMENTUM_WEIGHT', 0.2),
    repriceThreshold: num('REPRICE_THRESHOLD', 0.03),
    hysteresis: num('HYSTERESIS', 0.05),
    // Fee per kontrak (fraksi harga). Kosong = pakai tarif taker tier 0 dari data market (5%)
    feeRate: num('FEE_RATE', null),
    feeModel: str('FEE_MODEL', 'official'),

    // Strategi: 'sniper' (tembak di akhir round, default) atau 'model' (strategi lama)
    strategy: str('STRATEGY', 'sniper').toLowerCase(),
    snipeMaxSec: num('SNIPE_MAX_SEC', 45),
    snipeMinSec: num('SNIPE_MIN_SEC', 4),
    snipeMinProb: num('SNIPE_MIN_PROB', 0.97),
    snipeMaxPrice: num('SNIPE_MAX_PRICE', 0.97),
    // Ask di bawah ini saat bot >=97% yakin dianggap data basi/anomali dan tidak diambil
    snipeMinPrice: num('SNIPE_MIN_PRICE', 0.8),
    // Ask di bawah SNIPE_CHEAP_PRICE (pasar kurang yakin) hanya ditembak bila bot yakin >= SNIPE_CHEAP_MIN_PROB.
    // SNIPE_CHEAP_PRICE=0 mematikan pengaman ini.
    snipeCheapPrice: num('SNIPE_CHEAP_PRICE', 0.93),
    snipeCheapMinProb: num('SNIPE_CHEAP_MIN_PROB', 0.995),
    // Lama jeda menembak setelah Unhedged menolak order karena maintenance (ms)
    maintenancePauseMs: num('MAINTENANCE_PAUSE_MS', 5 * 60_000),
    snipeMinEv: num('SNIPE_MIN_EV', 0.015),
    snipeUsd: num('SNIPE_USD', 3),
    // Ukuran dinamis: naik bila yakin, tapi hanya setelah sniper terbukti
    snipeMaxUsd: num('SNIPE_MAX_USD', 10),
    snipeKellyFraction: num('SNIPE_KELLY_FRACTION', 0.05),
    snipeTrustTrades: num('SNIPE_TRUST_TRADES', 30),
    // Taruhan lebih besar saat hasil round "terkunci" (jarak aman >= SNIPE_LOCK_Z standar deviasi)
    snipeLockZ: num('SNIPE_LOCK_Z', 5),
    snipeLockedUsd: num('SNIPE_LOCKED_USD', 6),
    // Untung minimal per tembakan bila menang (USD, 0 = mati): modal dinaikkan secukupnya agar untung
    // >= angka ini; bila perlu modal > SNIPE_MIN_PROFIT_MAX_USD atau penjual kurang, tembakan dilewati.
    snipeMinProfitUsd: num('SNIPE_MIN_PROFIT_USD', 0),
    snipeMinProfitMaxUsd: num('SNIPE_MIN_PROFIT_MAX_USD', 20),
    // Taruhan besar hanya bila jarak aman bertahan & tidak menyusut selama N detik terakhir (0 = mati)
    snipeLockConfirmSec: num('SNIPE_LOCK_CONFIRM_SEC', 3),
    // Pengaman: JANGAN menembak (berapa pun taruhannya) bila jarak aman menyusut lebih dari
    // (1 - SNIPE_SHRINK_TOL) dalam SNIPE_SHRINK_SEC detik terakhir = harga bergerak mendekati batas.
    snipeBlockShrink: bool('SNIPE_BLOCK_SHRINK', true),
    // Maksimal percobaan order per market (order yang tidak terisi dibatalkan lalu dicoba lagi)
    snipeMaxAttempts: num('SNIPE_MAX_ATTEMPTS', 3),
    snipeShrinkSec: num('SNIPE_SHRINK_SEC', 3),
    snipeShrinkTol: num('SNIPE_SHRINK_TOL', 0.9),
    // Pengaman hanya berlaku bila jarak aman sekarang < nilai ini (di atasnya hasil praktis pasti)
    snipeShrinkMaxZ: num('SNIPE_SHRINK_MAX_Z', 5),
    // Pengaman DATA SEGAR (default mati): tepat sebelum menembak, cek ulang dengan harga per detik terbaru.
    // Tidak menembak bila ruang aman < SNIPE_FRESH_MIN_Z x gerak 1 detik terakhir, atau harga sudah bergerak
    // >= SNIPE_MOMENTUM_FRAC x ruang aman ke arah batas dalam SNIPE_MOMENTUM_SEC detik. Uji dulu: cek-pengaman.
    snipeFreshGuard: bool('SNIPE_FRESH_GUARD', false),
    // false = MODE PANTAU: sniper tetap menghitung & mencatat kapan ia AKAN menembak, tapi tidak pernah membeli
    // (termasuk tambahan ke posisi pembuka & order percobaan). Pembuka tetap berjalan.
    snipeEnabled: bool('SNIPE_ENABLED', true),
    snipeFreshMinZ: num('SNIPE_FRESH_MIN_Z', 5),
    snipeMomentumSec: num('SNIPE_MOMENTUM_SEC', 10),
    snipeMomentumFrac: num('SNIPE_MOMENTUM_FRAC', 0.3),
    snipePollMs: num('SNIPE_POLL_MS', 1000),
    // Sumber order book: 'rest' (default, seperti sebelumnya) atau 'gateway' = MODE KILAT:
    // order book langsung dari WebSocket gateway Unhedged, penjual terlihat seketika & bot langsung menembak.
    bookSource: str('BOOK_SOURCE', 'rest').toLowerCase(),
    // Mode kilat: mulai mengikuti order book market sekian detik sebelum tutup
    liveBookLeadSec: num('LIVEBOOK_LEAD_SEC', 120),
    gatewayAlertMin: num('GATEWAY_ALERT_MIN', 5), // Telegram bila order book langsung terputus > N menit (0 = mati)
    // Mode kilat: data market lewat REST tetap diambil sesekali (ms) untuk harga acuan & status
    liveBookRestMs: num('LIVEBOOK_REST_MS', 15_000),
    // Mode kilat: jumlah beli dibatasi sebanyak kontrak yang benar-benar dijual (tidak ada sisa order menggantung)
    snipeCapToDepth: bool('SNIPE_CAP_TO_DEPTH', true),
    // Mode pembuka: beli kecil lebih awal di tiap round bila model melihat untung (default mati)
    openerEnabled: bool('OPENER_ENABLED', false),
    openerUsd: num('OPENER_USD', 2),
    openerMinProb: num('OPENER_MIN_PROB', 0.85),
    openerMinEdge: num('OPENER_MIN_EDGE', 0.06),
    openerMinPrice: num('OPENER_MIN_PRICE', 0.5),
    openerMaxPrice: num('OPENER_MAX_PRICE', 0.92),
    openerMaxSec: num('OPENER_MAX_SEC', 240),
    openerProbMode: str('OPENER_PROB_MODE', 'min').toLowerCase(),
    openerPollMs: num('OPENER_POLL_MS', 8000),
    openerMaxAttempts: num('OPENER_MAX_ATTEMPTS', 2),
    openerMaxDailyLossUsd: num('OPENER_MAX_DAILY_LOSS_USD', 6),
    openerLearnTrades: num('OPENER_LEARN_TRADES', 20),
    // true = belajar juga per ASET x ARAH: mis. "CC DOWN" yang terbukti rugi dalam 7 hari dilewati, CC UP tetap jalan
    openerLearnBySide: bool('OPENER_LEARN_BY_SIDE', false),
    openerAddSnipe: bool('OPENER_ADD_SNIPE', true),
    openerNotify: bool('OPENER_NOTIFY', true),
    // Aset yang boleh dibeli pembuka (kosong = semua aset di ASSETS). Sniper tidak terpengaruh.
    openerAssets: str('OPENER_ASSETS', '')
      .split(',')
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean),
    // Pembuka pintar: taruhan dinaikkan sampai OPENER_SMART_MAX_USD hanya di kelompok (aset x harga beli)
    // yang terbukti untung dalam OPENER_SMART_DAYS hari terakhir (gabungan semua akun). Default mati.
    openerSmart: bool('OPENER_SMART', false),
    openerSmartMaxUsd: num('OPENER_SMART_MAX_USD', 6),
    openerSmartMinN: num('OPENER_SMART_MIN_N', 30),
    openerSmartFullRoi: num('OPENER_SMART_FULL_ROI', 0.08),
    openerSmartDays: num('OPENER_SMART_DAYS', 7),
    // Mode pembeli akhir: di jendela sniper (<= SNIPE_MAX_SEC) beli kecil bila untung besar (default mati).
    // Default diambil dari data bot lama: hanya edge >= 6¢, harga <= 0.92, BTC & CC, market 5 & 15 menit.
    lateEnabled: bool('LATE_ENABLED', false),
    lateUsd: num('LATE_USD', 2),
    lateMinProb: num('LATE_MIN_PROB', 0.85),
    lateMinEdge: num('LATE_MIN_EDGE', 0.06),
    lateMinPrice: num('LATE_MIN_PRICE', 0.5),
    lateMaxPrice: num('LATE_MAX_PRICE', 0.92),
    lateMaxSec: num('LATE_MAX_SEC', 45),
    lateMinSec: num('LATE_MIN_SEC', 5),
    lateAssets: str('LATE_ASSETS', 'BTC,CC')
      .split(',')
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean),
    lateMaxDurationSec: num('LATE_MAX_DURATION_SEC', 900),
    lateProbMode: str('LATE_PROB_MODE', 'min').toLowerCase(),
    lateMaxAttempts: num('LATE_MAX_ATTEMPTS', 2),
    lateMaxDailyLossUsd: num('LATE_MAX_DAILY_LOSS_USD', 6),
    lateLearnTrades: num('LATE_LEARN_TRADES', 20),
    lateAddSnipe: bool('LATE_ADD_SNIPE', true),
    lateNotify: bool('LATE_NOTIFY', true),
    // BERBALIK MURAH UANG ASLI (default MATI): di 60 detik terakhir, model yakin >= 60% tetapi pasar masih menjual
    // sisi itu < 0.50 -> beli kecil CHEAP_USD (aturan sama dengan bayangan `bayangan` bagian 4). Sekali per round,
    // hanya bila round itu belum ada posisi. Rem: rugi hari ini + modal yang dipertaruhkan <= CHEAP_MAX_DAILY_LOSS_USD.
    cheapEnabled: bool('CHEAP_ENABLED', false),
    cheapUsd: num('CHEAP_USD', 1),
    cheapMaxDailyLossUsd: num('CHEAP_MAX_DAILY_LOSS_USD', 5),
    cheapAssets: str('CHEAP_ASSETS', '')
      .split(',')
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean),
    cheapNotify: bool('CHEAP_NOTIFY', true),
    // KUNCI PROFIT (src/lock.js): strategi dua kaki di round 5 menit. SELALU simulasi, tidak pernah mengirim order.
    // Default aktif saat DRY_RUN=true, mati di akun uang asli.
    lockEnabled: bool('LOCK_ENABLED', bool('DRY_RUN', true)),
    lockUsd: num('LOCK_USD', 2),
    lockMaxDailyLossUsd: num('LOCK_MAX_DAILY_LOSS_USD', 10),
    // Untung terkunci yang diincar per round (USD, 0 = kunci secepatnya). Di LOCK_TARGET_UNTIL_SEC detik terakhir, kuncian
    // yang lebih kecil tetap diterima. LOCK_MAX_QTY = kontrak paling banyak per sisi (0 = hanya dibatasi LOCK_USD).
    lockTargetUsd: num('LOCK_TARGET_USD', 0.5),
    lockTargetUntilSec: num('LOCK_TARGET_UNTIL_SEC', 60),
    lockMaxQty: num('LOCK_MAX_QTY', 4),
    lockAssets: str('LOCK_ASSETS', 'BTC,ETH,SOL')
      .split(',')
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean),
    lockMinEdge: num('LOCK_MIN_EDGE', 0.06),
    lockMinProfit: num('LOCK_MIN_PROFIT', 0.03),
    lockRisk: num('LOCK_RISK', 0.05),
    lockMinLead: num('LOCK_MIN_LEAD', 0.2),
    lockMaxSec: num('LOCK_MAX_SEC', 240),
    lockMinSec: num('LOCK_MIN_SEC', 8),
    lockMinPrice: num('LOCK_MIN_PRICE', 0.1),
    lockMaxPrice: num('LOCK_MAX_PRICE', 0.9),
    // UJI COBA SEMUA STRATEGI (src/trial.js): dijalankan berdampingan, SELALU simulasi. Memakai mesin Kunci Profit.
    trialEnabled: bool('TRIAL_ENABLED', bool('DRY_RUN', true)),
    trialHours: num('TRIAL_HOURS', 24),
    snipeMaxLossesPerDay: num('SNIPE_MAX_LOSSES_PER_DAY', 2),
    dailyProfitTargetUsd: num('DAILY_PROFIT_TARGET_USD', 0),
    // Selalu aktif: bila sniper tidak menembak, kirim order percobaan 1 kontrak di detik akhir.
    // Default hanya aktif di mode simulasi (DRY_RUN) karena tujuannya mengumpulkan data.
    snipeProbeEveryRound: bool('SNIPE_PROBE_EVERY_ROUND', bool('DRY_RUN', true)),
    snipeProbeAtSec: num('SNIPE_PROBE_AT_SEC', 12),
    snipeProbeMinProb: num('SNIPE_PROBE_MIN_PROB', 0.9),
    snipeProbeMaxPrice: num('SNIPE_PROBE_MAX_PRICE', 0.99),

    // Pembelajaran dari hasil sendiri
    adaptive: bool('ADAPTIVE', true),
    adaptiveMinTrades: num('ADAPTIVE_MIN_TRADES', 25),
    calibrationMinSamples: num('CALIBRATION_MIN_SAMPLES', 40),
    probeTrades: bool('PROBE_TRADES', true),

    marketDurationSec: num('MARKET_DURATION_SEC', 300),
    // Durasi market yang diikuti (detik): 300 = 5 menit, 900 = 15 menit, 3600 = 1 jam
    marketDurations: str('MARKET_DURATIONS', '300,900,3600')
      .split(',')
      .map((x) => Number(x.trim()))
      .filter((x) => Number.isFinite(x) && x > 0),
    marketRegex: str('MARKET_REGEX'),
    feedCategory: str('FEED_CATEGORY'),

    pollMs: num('POLL_MS', 4000),
    discoveryMs: num('DISCOVERY_MS', 30000),
    logLevel: str('LOG_LEVEL', 'info'),
    // Tiap akun WAJIB punya folder log sendiri (riwayat, rem harian, statistik terpisah)
    logDir: str('LOG_DIR', fileAccount ? `logs-${fileAccount}` : 'logs'),
    // Batas request publik Unhedged per detik untuk proses ini. Batas resmi 600/menit PER IP,
    // jadi bila beberapa akun berjalan di VPS yang sama, jatahnya dibagi (ecosystem mengaturnya).
    publicRps: num('PUBLIC_RPS', 8),

    // Notifikasi Telegram (token dari @BotFather, chat id dari `node src/index.js telegram`)
    telegramBotToken: str('TELEGRAM_BOT_TOKEN'),
    telegramChatId: str('TELEGRAM_CHAT_ID'),
    telegramNotifyDry: bool('TELEGRAM_NOTIFY_DRY', false),
    // Pesan per akun: tembakan & hasil. Bisa dimatikan bila ringkasan gabungan sudah cukup.
    telegramNotifyShots: bool('TELEGRAM_NOTIFY_SHOTS', true),
    telegramNotifyResults: bool('TELEGRAM_NOTIFY_RESULTS', true),
    // Ringkasan gabungan semua akun: tunggu sekian ms setelah hasil pertama sebuah round masuk
    summaryWaitMs: num('SUMMARY_WAIT_MS', 45_000),
    // Kurs USD->IDR untuk ringkasan (0 / kosong = ambil otomatis dari internet tiap 6 jam)
    usdIdr: num('USD_IDR', 0),

    // Pengukur ping VPS -> server Unhedged (ms), tampil di bagian atas dashboard
    latencyIntervalMs: num('LATENCY_INTERVAL_MS', 15_000),

    dashboardEnabled: bool('DASHBOARD_ENABLED', true),
    dashboardHost: str('DASHBOARD_HOST', '0.0.0.0'),
    dashboardPort: num('DASHBOARD_PORT', 3005),
    // Dashboard gabungan semua akun (dijalankan proses ringkasan `summary`); 0 = mati
    combinedDashboardPort: num('COMBINED_DASHBOARD_PORT', 3009),
    arbMaxSum: num('ARB_MAX_SUM', 0.96),
    dashboardUser: str('DASHBOARD_USER', 'admin'),
    dashboardPassword: str('DASHBOARD_PASSWORD'),
    // true = halaman utama bisa dilihat tanpa login (mis. Smart TV); tombol kontrol tetap di /admin
    dashboardPublicView: bool('DASHBOARD_PUBLIC_VIEW', true),
    // Dashboard: data dikirim ke browser tiap sekian ms (per akun & gabungan)
    dashboardPushMs: num('DASHBOARD_PUSH_MS', 1000),
    // TWAP real-time: harga per detik langsung dari bursa lewat WebSocket (Binance kline 1 dtk, trade Bybit)
    // untuk TWAP di dashboard & catatan cek-twap. Bila putus otomatis kembali ke REST.
    twapStream: bool('TWAP_STREAM', true),
    // Keputusan beli (sniper/pembuka) juga memakai TWAP real-time. Default mati: cek dulu dengan cek-twap.
    twapStreamTrade: bool('TWAP_STREAM_TRADE', false),
  };
  cfg.dashboardPushMs = Math.max(500, cfg.dashboardPushMs || 1000);
  // Order book langsung harus sudah diikuti sebelum jendela tembak dibuka
  cfg.liveBookLeadSec = Math.min(3600, Math.max(cfg.liveBookLeadSec, cfg.snipeMaxSec + 30, cfg.openerEnabled ? cfg.openerMaxSec + 15 : 0));
  if (cfg.openerEnabled) {
    if (!(cfg.openerUsd >= 1)) throw new Error('OPENER_USD minimal 1');
    if (!['min', 'cal'].includes(cfg.openerProbMode)) throw new Error('OPENER_PROB_MODE harus min atau cal');
    if (!(cfg.openerMinEdge >= 0.02)) throw new Error('OPENER_MIN_EDGE minimal 0.02 (di bawah itu fee memakan untung)');
    if (cfg.openerSmart) {
      if (!(cfg.openerSmartMaxUsd >= cfg.openerUsd)) throw new Error('OPENER_SMART_MAX_USD harus >= OPENER_USD');
      if (!(cfg.openerSmartMinN >= 10)) throw new Error('OPENER_SMART_MIN_N minimal 10 (data terlalu sedikit untuk dipercaya)');
      if (!(cfg.openerSmartFullRoi > 0 && cfg.openerSmartFullRoi <= 1)) throw new Error('OPENER_SMART_FULL_ROI harus di antara 0 dan 1 (mis. 0.08 = 8%)');
      if (!(cfg.openerSmartDays >= 1)) throw new Error('OPENER_SMART_DAYS minimal 1');
    }
    if (!(cfg.openerMinPrice < cfg.openerMaxPrice && cfg.openerMaxPrice <= 0.97)) throw new Error('OPENER_MIN_PRICE harus < OPENER_MAX_PRICE <= 0.97');
  }
  if (cfg.lateEnabled) {
    if (!(cfg.lateUsd >= 1)) throw new Error('LATE_USD minimal 1');
    if (!['min', 'cal'].includes(cfg.lateProbMode)) throw new Error('LATE_PROB_MODE harus min atau cal');
    if (!(cfg.lateMinEdge >= 0.02)) throw new Error('LATE_MIN_EDGE minimal 0.02 (di bawah itu fee memakan untung)');
    if (!(cfg.lateMinPrice < cfg.lateMaxPrice && cfg.lateMaxPrice <= 0.97)) throw new Error('LATE_MIN_PRICE harus < LATE_MAX_PRICE <= 0.97');
    // Jendela pembeli akhir ada di dalam jendela sniper (bot hanya memantau tiap detik di sana)
    cfg.lateMaxSec = Math.min(cfg.lateMaxSec, cfg.snipeMaxSec);
    cfg.lateMinSec = Math.max(cfg.lateMinSec, cfg.snipeMinSec);
    if (!(cfg.lateMinSec < cfg.lateMaxSec)) throw new Error(`LATE_MIN_SEC harus < LATE_MAX_SEC (jendela akhir ${cfg.lateMinSec}-${cfg.lateMaxSec} dtk)`);
    if (!cfg.lateAssets.length) throw new Error('LATE_ASSETS kosong (contoh: BTC,CC)');
  }
  if (cfg.cheapEnabled) {
    if (!(cfg.cheapUsd >= 1 && cfg.cheapUsd <= 5)) throw new Error('CHEAP_USD harus 1 sampai 5 (uji kecil berbalik murah)');
    if (!(cfg.cheapMaxDailyLossUsd >= cfg.cheapUsd)) throw new Error('CHEAP_MAX_DAILY_LOSS_USD wajib diisi dan minimal sama dengan CHEAP_USD (rem rugi harian berbalik murah)');
    if (cfg.strategy !== 'sniper') throw new Error('CHEAP_ENABLED hanya untuk STRATEGY=sniper');
  }
  if (cfg.lockEnabled) {
    if (!(cfg.lockUsd >= 1)) throw new Error('LOCK_USD minimal 1');
    if (!(cfg.lockMaxDailyLossUsd === 0 || cfg.lockMaxDailyLossUsd >= cfg.lockUsd)) throw new Error('LOCK_MAX_DAILY_LOSS_USD minimal sama dengan LOCK_USD (0 = tanpa rem)');
    if (!(cfg.lockTargetUsd >= 0 && cfg.lockMaxQty >= 0 && Number.isInteger(cfg.lockMaxQty))) throw new Error('LOCK_TARGET_USD & LOCK_MAX_QTY harus >= 0 (LOCK_MAX_QTY bilangan bulat)');
    if (!(cfg.lockMinEdge >= 0.02)) throw new Error('LOCK_MIN_EDGE minimal 0.02 (di bawah itu fee memakan untung)');
    if (!(cfg.lockMinProfit > 0)) throw new Error('LOCK_MIN_PROFIT harus > 0 (mis. 0.03 = 3 sen per set)');
    if (!(cfg.lockRisk >= 0 && cfg.lockRisk <= 1)) throw new Error('LOCK_RISK harus di antara 0 dan 1');
    if (!(cfg.lockMinLead >= 0 && cfg.lockMinLead < 1)) throw new Error('LOCK_MIN_LEAD harus di antara 0 dan 1');
    if (!(cfg.lockMinSec >= 2 && cfg.lockMinSec < cfg.lockMaxSec && cfg.lockMaxSec <= 260)) throw new Error('LOCK_MIN_SEC harus >= 2 dan < LOCK_MAX_SEC (maks 260)');
    if (!(cfg.lockMinPrice > 0 && cfg.lockMinPrice < cfg.lockMaxPrice && cfg.lockMaxPrice < 1)) throw new Error('LOCK_MIN_PRICE harus < LOCK_MAX_PRICE < 1');
    if (cfg.trialEnabled && !(cfg.trialHours >= 1 && cfg.trialHours <= 336)) throw new Error('TRIAL_HOURS harus 1 sampai 336 (jam)');
  }
  validate(cfg);
  // SIMULASI: semua rem harian dimatikan agar aktivitas tiap strategi terlihat penuh. Angka remnya di .env tetap divalidasi
  // di atas dan otomatis berlaku lagi begitu DRY_RUN=false: uang asli tidak pernah berjalan tanpa rem karena pilihan ini.
  cfg.noDailyLimit = cfg.dryRun && bool('SIM_NO_DAILY_LIMIT', true);
  if (cfg.noDailyLimit) for (const k of DAILY_LIMITS) cfg[k] = 0;
  return cfg;
}

/** Rem harian per strategi (0 = mati). Rem total uang asli (MAX_DAILY_LOSS_USD) tidak termasuk: hanya dipakai di mode LIVE. */
const DAILY_LIMITS = ['lockMaxDailyLossUsd', 'cheapMaxDailyLossUsd', 'openerMaxDailyLossUsd', 'lateMaxDailyLossUsd', 'snipeMaxLossesPerDay', 'dailyProfitTargetUsd'];

function validate(cfg) {
  const errs = [];
  if (!cfg.assets.length) errs.push('ASSETS kosong');
  if (cfg.minEdge < 0 || cfg.minEdge >= 0.5) errs.push('MIN_EDGE harus di antara 0 dan 0.5');
  if (!(cfg.minPrice > 0 && cfg.maxPrice < 1 && cfg.minPrice < cfg.maxPrice))
    errs.push('MIN_PRICE/MAX_PRICE harus 0 < MIN_PRICE < MAX_PRICE < 1');
  if (cfg.kellyFraction <= 0 || cfg.kellyFraction > 1) errs.push('KELLY_FRACTION harus di (0, 1]');
  if (cfg.stopSecondsLeft >= cfg.tradeWhenSecondsLeft)
    errs.push('STOP_SECONDS_LEFT harus lebih kecil dari TRADE_WHEN_SECONDS_LEFT');
  if (cfg.sigmaMultiplier < 1) errs.push('SIGMA_MULTIPLIER sebaiknya >= 1');
  if (cfg.maxOrderUsd <= 0) errs.push('MAX_ORDER_USD harus > 0');
  if (!['sniper', 'model'].includes(cfg.strategy)) errs.push("STRATEGY harus 'sniper' atau 'model'");
  if (!['flat', 'risk', 'official'].includes(cfg.feeModel)) errs.push("FEE_MODEL harus 'official', 'flat', atau 'risk'");
  if (!(cfg.snipeMinSec >= 1 && cfg.snipeMinSec < cfg.snipeMaxSec)) errs.push('SNIPE_MIN_SEC harus >= 1 dan < SNIPE_MAX_SEC');
  if (!(cfg.snipeMinProb > 0.5 && cfg.snipeMinProb < 1)) errs.push('SNIPE_MIN_PROB harus di antara 0.5 dan 1');
  if (!(cfg.snipeMaxPrice > 0 && cfg.snipeMaxPrice < 1)) errs.push('SNIPE_MAX_PRICE harus di antara 0 dan 1');
  if (cfg.snipeUsd <= 0) errs.push('SNIPE_USD harus > 0');
  if (!(cfg.snipeCheapPrice >= 0 && cfg.snipeCheapPrice < 1)) errs.push('SNIPE_CHEAP_PRICE harus di antara 0 dan 1 (0 = mati)');
  if (!(cfg.snipeCheapMinProb > 0.5 && cfg.snipeCheapMinProb <= 1)) errs.push('SNIPE_CHEAP_MIN_PROB harus di antara 0.5 dan 1');
  if (cfg.snipeMaxUsd < cfg.snipeUsd) errs.push('SNIPE_MAX_USD harus >= SNIPE_USD');
  if (!(cfg.snipeFreshMinZ > 0)) errs.push('SNIPE_FRESH_MIN_Z harus > 0 (mis. 5)');
  if (!(Number.isInteger(cfg.snipeMomentumSec) && cfg.snipeMomentumSec >= 2 && cfg.snipeMomentumSec <= 60)) errs.push('SNIPE_MOMENTUM_SEC harus bilangan bulat 2..60');
  if (!(cfg.snipeMomentumFrac > 0)) errs.push('SNIPE_MOMENTUM_FRAC harus > 0 (mis. 0.3)');
  if (!(cfg.snipeMinProfitUsd >= 0)) errs.push('SNIPE_MIN_PROFIT_USD harus >= 0 (0 = mati)');
  if (cfg.snipeMinProfitUsd > 0 && !(cfg.snipeMinProfitMaxUsd > 0)) errs.push('SNIPE_MIN_PROFIT_MAX_USD harus > 0');
  if (!(cfg.publicRps >= 1 && cfg.publicRps <= 10)) errs.push('PUBLIC_RPS harus di antara 1 dan 10');
  if (!(cfg.snipeMaxAttempts >= 1)) errs.push('SNIPE_MAX_ATTEMPTS harus >= 1');
  if (!(cfg.snipeShrinkSec >= 1 && cfg.snipeShrinkSec <= 20)) errs.push('SNIPE_SHRINK_SEC harus di antara 1 dan 20');
  if (!(cfg.snipeShrinkTol > 0 && cfg.snipeShrinkTol <= 1)) errs.push('SNIPE_SHRINK_TOL harus di (0, 1]');
  if (cfg.snipeLockConfirmSec < 0 || cfg.snipeLockConfirmSec > 20) errs.push('SNIPE_LOCK_CONFIRM_SEC harus di antara 0 dan 20');
  if (!(cfg.snipeKellyFraction > 0 && cfg.snipeKellyFraction <= 0.5)) errs.push('SNIPE_KELLY_FRACTION harus di (0, 0.5]');
  if (!['rest', 'gateway'].includes(cfg.bookSource)) errs.push("BOOK_SOURCE harus 'rest' atau 'gateway'");
  if (!(cfg.arbMaxSum > 0 && cfg.arbMaxSum <= 1)) errs.push('ARB_MAX_SUM harus di (0, 1]');
  if (cfg.bookSource === 'gateway' && !(cfg.liveBookRestMs >= 2000)) errs.push('LIVEBOOK_REST_MS harus >= 2000');
  if (errs.length) throw new Error('Konfigurasi tidak valid:\n - ' + errs.join('\n - '));
}
