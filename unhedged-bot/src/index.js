#!/usr/bin/env node
import { loadConfig } from './config.js';
import { createLogger } from './logger.js';
import { UnhedgedApi } from './api.js';
import { PriceFeed } from './prices.js';
import { Telegram, escapeHtml } from './notify.js';
import { LatencyMonitor } from './latency.js';
import { LockEngine, collectLock, formatLock } from './lock.js';
import { Trial, collectTrial, formatTrial, summarizeTrial } from './trial.js';
import { LiveBook } from './livebook.js';
import { SummaryWatcher, discoverAccounts, collectResults, formatResults, parseEnvFile, reportMode } from './summary.js';
import { compareAccount, formatCompare, officialHistory, botOrderMarkets } from './reconcile.js';
import { botMarketInfo, splitOutside, summarizeOutside, formatOutside } from './outside.js';
import { collectOpener, summarizeOpener, formatOpener, strikeBook, summarizeTrend, formatTrend } from './openerreport.js';
import { formatSmart } from './openersmart.js';
import { recomputeTwaps, loggedTwaps, fillOfficial, summarizeTwapCheck, strikesFrom, formatTwapCheck } from './twapcheck.js';
import { summarizePnl, formatPnl, periods } from './pnl.js';
import { checkAccount, formatAccountCheck } from './accountcheck.js';
import { collectLosses, formatLosses, shotPath } from './losses.js';
import { collectSniperShots, attachPaths, formatGuardCheck } from './guardcheck.js';
import { collectHistory, summarizeHistory, formatHistory, collectRoundCauses, formatRoundCauses } from './sniperhistory.js';
import { openerShadow, summarizeOpenerShadow, sideCalibration, collectSniperShadow, summarizeSniperShadow, collectShadow, summarizeEndShadow, summarizeCheap, collectCheapLive, summarizeCheapLive, formatShadow } from './shadow.js';
import { feesFromTrades, xpReport, formatXp, seasonBounds } from './xp.js';
import { UsdIdrRate } from './fx.js';
import { watchOrderBook } from './bookwatch.js';
import { MarketRecorder, analyzeRecording, formatReport } from './recorder.js';
import { runRadar, formatRadar } from './radar.js';
import { ArbScanner, summarizeArb, formatArb, loadArbRows } from './arbscan.js';
import { forEachRecord, isSettleRecord } from './analytics.js';
import { Bot } from './bot.js';
import { startDashboard } from './dashboard/server.js';
import { startCombinedDashboard } from './dashboard/combined.js';
import { Learner, loadRecords, groupSummary, timeBucket, TIME_BUCKETS, priceBucket, PRICE_BUCKETS } from './analytics.js';
import { SNIPE_REASON_LABEL } from './strategy.js';
import path from 'node:path';
import { discoverMarkets, extractStrike, marketText, marketType, resolverInfo, bookTop, marketTakerFee, priceSourceOf } from './markets.js';

const HELP = `Bot Unhedged Up/Down 5 menit

Perintah:
  node src/index.js run        Jalankan bot (default DRY_RUN=true / simulasi)
  node src/index.js discover   Tampilkan market yang cocok & yang ditolak (beserta alasannya)
                               Tambah --raw [ASET] untuk melihat JSON mentah market (mis. --raw CC)
  node src/index.js check      Cek koneksi ke sumber harga resmi (Binance, Bybit) dari server ini
  node src/index.js analyze    Analisis hasil: untung/rugi per zona waktu & aset, kalibrasi model
  node src/index.js telegram   Atur & uji notifikasi Telegram (isi TELEGRAM_CHAT_ID)
  node src/index.js summary    Ringkasan PnL gabungan semua akun ke Telegram (dijalankan PM2 otomatis bila >= 2 akun)
  node src/index.js orderbook [detik] [ASET]
                               Pantau order book & transaksi LANGSUNG lewat WebSocket gateway (hanya membaca)
  node src/index.js record [jam]   Rekam transaksi, order book & keyakinan model selama N jam (hanya membaca)
  node src/index.js record-report  Laporan rekaman: untung/rugi bila menembak lebih awal, transaksi >= 0.90
  node src/index.js pnl            PnL resmi Unhedged semua akun (hari ini, 24 jam, 7 hari, bulan ini) + saldo
  node src/index.js cek-akun       Kolom status / verifikasi / pembatasan tiap akun dari API (hanya membaca, data pribadi disembunyikan)
  node src/index.js xp             XP musim, level & perkiraan hadiah tiap akun (10 XP per $1 fee)
  node src/index.js cocokkan [jam] Bandingkan catatan bot dengan Riwayat Pasar resmi Unhedged per akun (default 24 jam)
  node src/index.js grok [jam]     Hasil bot lain yang memakai akun ini (mis. bot buatan Grok): semua posisi yang TIDAK dibeli bot ini
  node src/index.js banding [jam]  Sama dengan grok: perbandingan bot ini (pembuka/sniper) vs Grok per hari, aset, durasi & harga beli
  node src/index.js cek-twap [jam] Cek akurasi TWAP 60 detik bot vs harga resmi Unhedged di market yang sudah selesai (default 3 jam)
  node src/index.js pembuka [jam]  Hasil pembuka per aset, harga beli, durasi & hari + yakin model vs menang (default 168 jam)
  node src/index.js hasil [jam]    Untung/rugi per akun & strategi (pembuka/akhir/sniper/berbalik murah), default 24 jam
  node src/index.js kalah [jam]    Detail posisi bot yang kalah per akun (sisa detik, yakin, harga vs acuan), default 168 jam
                                   Tambah --harga untuk jejak harga per detik di 60 dtk terakhir tiap tembakan yang kalah
  node src/index.js cek-pengaman [jam]   Uji pengaman sniper data segar pada tembakan sniper yang sudah terjadi (default 168 jam)
  node src/index.js riwayat [hari] Hasil per minggu & strategi sejak awal + rincian sniper (harga, taruhan, sisa detik, per hari; default 14 hari)
  node src/index.js kunci [hari]    KUNCI PROFIT: hasil strategi dua kaki di round 5 menit (selalu simulasi, default 7 hari)
  node src/index.js uji              UJI COBA: putusan semua strategi yang dijalankan berdampingan (selalu simulasi, default 24 jam)
  node src/index.js bayangan [hari] MODE BAYANGAN: bot asli vs pembuka koreksi yakin + sniper mode pantau + pembuka sampai detik akhir, balik arah & berbalik murah (default 7 hari, tanpa uang)
  node src/index.js radar [jam]    Peta aktivitas SEMUA market Unhedged + CTM (default 24 jam terakhir, hanya membaca)
  node src/index.js arbitrase [menit] [batas]
                                   Cari peluang beli UP + DOWN sekaligus dengan total harga < batas (default 0.96), hanya membaca
  node src/index.js arbitrase-laporan   Ringkasan hasil pemindai arbitrase (logs-arbitrase/arbitrase.jsonl)
  node src/index.js status     Tampilkan saldo, equity, order terbuka, dan posisi (butuh API key)

Laporan hasil, kalah, riwayat, pembuka, bayangan & cek-pengaman memakai data SIMULASI bila semua akun
DRY_RUN=true, selain itu UANG ASLI. Pilih sendiri dengan --simulasi atau --live.

Konfigurasi lewat file .env (salin dari .env.example).`;

async function main() {
  const cmd = process.argv[2] ?? 'run';
  if (cmd === 'help' || cmd === '--help' || cmd === '-h') {
    console.log(HELP);
    return;
  }

  const cfg = loadConfig();
  // Proses ringkasan gabungan memakai folder log sendiri agar tidak bercampur dengan log akun
  // Proses pendukung memakai folder log sendiri agar tidak bercampur dengan log akun
  const logDir = { summary: 'logs-summary', record: 'logs-recorder', radar: 'logs-radar', hasil: 'logs-radar', kalah: 'logs-radar', arbitrase: 'logs-arbitrase', 'arbitrase-laporan': 'logs-arbitrase', cocokkan: 'logs-radar', grok: 'logs-radar', banding: 'logs-radar', luar: 'logs-radar', 'cek-twap': 'logs-radar', 'cek-pengaman': 'logs-radar', riwayat: 'logs-radar', bayangan: 'logs-radar', kunci: 'logs-radar', pembuka: 'logs-radar', xp: 'logs-radar', pnl: 'logs-radar', 'cek-akun': 'logs-radar' }[cmd] ?? cfg.logDir;
  const log = createLogger({ level: cfg.logLevel, dir: logDir });
  const api = new UnhedgedApi({ baseUrl: cfg.apiBaseUrl, apiKey: cfg.apiKey, logger: log, publicRps: cfg.publicRps });
  if (cfg.accountName) log.info(`Akun: ${cfg.accountName} (${cfg.envFile}) · log di ${cfg.logDir}`);

  if (cmd === 'discover') return discover(api, cfg);
  if (cmd === 'check') return check(api, cfg, log);
  if (cmd === 'analyze') return analyze(cfg);
  if (cmd === 'telegram') return telegramSetup(cfg);
  if (cmd === 'summary') return runSummary(cfg, log);
  if (cmd === 'record') {
    // node src/index.js record [jam]  -> rekam transaksi & order book + keyakinan model (hanya membaca)
    const hours = Number(process.argv.slice(3).find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 6);
    const prices = new PriceFeed({ api, logger: log });
    const bot = new Bot({ cfg: { ...cfg, dryRun: true }, api, prices, log }); // hanya untuk menghitung peluang model
    bot.loadHistory(); // kalibrasi sama seperti bot asli
    const file = path.join('logs-recorder', 'rekaman.jsonl');
    log.info(`Perekam berjalan ${hours} jam → ${file} (hanya membaca, tidak membeli)`);
    const rec = new MarketRecorder({ api, cfg, bot, prices, log, file });
    const counts = await rec.run(hours * 3600_000);
    log.info(`Perekam selesai: ${counts.trades} transaksi, ${counts.samples} sampel. Lihat hasil: node src/index.js record-report`);
    process.exit(0);
  }
  if (cmd === 'record-report') {
    const file = process.argv[3] ?? path.join('logs-recorder', 'rekaman.jsonl');
    const rows = loadRecords(file);
    // Hasil market dari log semua akun
    const outcomes = new Map();
    for (const a of discoverAccounts(process.cwd())) {
      forEachRecord(path.join(a.logDir, 'decisions.jsonl'), (r) => {
        if (isSettleRecord(r)) outcomes.set(r.marketId, r.outcomeUp);
      });
    }
    console.log(`Rekaman: ${rows.length} baris dari ${file}`);
    console.log(formatReport(analyzeRecording(rows, outcomes, cfg)));
    return;
  }
  // Laporan dari catatan bot: uang asli atau simulasi, tidak pernah dicampur (--live / --simulasi)
  const REPORTS = ['hasil', 'kalah', 'riwayat', 'bayangan', 'cek-pengaman', 'pembuka'];
  const { mode, note: modeNote, args: reportArgs } = REPORTS.includes(cmd) ? reportMode(process.argv.slice(3), discoverAccounts(process.cwd())) : { mode: 'live', note: '', args: [] };
  if (modeNote) console.log(`${modeNote}\n`);
  if (cmd === 'hasil') {
    // node src/index.js hasil [jam]  -> untung/rugi per akun & strategi (hanya membaca log)
    const hours = Number(reportArgs.find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 24);
    console.log(formatResults(collectResults(process.cwd(), Date.now() - hours * 3600_000, { mode }), hours, mode));
    return;
  }
  if (cmd === 'kalah') {
    // node src/index.js kalah [jam]  -> detail posisi bot yang kalah (hanya membaca log)
    const hours = Number(reportArgs.find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 168);
    const rows = collectLosses(process.cwd(), Date.now() - hours * 3600_000, { mode });
    // --harga: jejak harga per detik di 60 dtk terakhir untuk tembakan di jendela TWAP (maks 10 terbaru)
    if (process.argv.includes('--harga')) {
      const prices = new PriceFeed({ api, logger: log });
      const shots = rows
        .flatMap((a) => a.losses)
        .filter((l) => l.orders.some((o) => Number.isFinite(o.secondsLeft) && o.secondsLeft <= 60))
        .sort((x, y) => y.endMs - x.endMs)
        .slice(0, 10);
      const cache = new Map();
      for (const l of shots) {
        const o = l.orders.find((x) => Number.isFinite(x.secondsLeft) && x.secondsLeft <= 60);
        const key = `${l.asset}:${l.endMs}`;
        try {
          if (!cache.has(key)) cache.set(key, await prices.binanceSecondPath(l.asset, l.endMs - 60_000, l.endMs));
          const got = cache.get(key);
          l.path = !got
            ? { error: `${l.asset} bukan dari Binance; riwayat harga per detik tidak tersedia` }
            : shotPath({ closes: got.closes, strike: l.strike, side: l.side, shotLeft: o.secondsLeft, order: o }) ?? { error: 'data harga tidak lengkap' };
        } catch (e) {
          l.path = { error: `gagal mengambil harga: ${e.message}` };
        }
      }
    }
    console.log(formatLosses(rows, hours, mode));
    return;
  }
  if (cmd === 'cek-akun') {
    // node src/index.js cek-akun  -> kolom status / verifikasi / pembatasan tiap akun dari API (HANYA membaca;
    // GET /users/me & /balance). Data pribadi disembunyikan. Tidak bisa & tidak mencoba membuka blokir penarikan.
    const rows = [];
    for (const a of discoverAccounts(process.cwd())) {
      const env = parseEnvFile(path.join(process.cwd(), a.file));
      if (!env.UNHEDGED_API_KEY) {
        rows.push({ name: a.name, error: 'UNHEDGED_API_KEY kosong' });
        continue;
      }
      const accApi = new UnhedgedApi({ baseUrl: (env.API_BASE_URL || cfg.apiBaseUrl).replace(/\/+$/, ''), apiKey: env.UNHEDGED_API_KEY, logger: log });
      rows.push({ name: a.name, ...(await checkAccount(accApi)) });
    }
    console.log(formatAccountCheck(rows));
    return;
  }
  if (cmd === 'pnl') {
    // node src/index.js pnl  -> PnL resmi Unhedged semua akun: hari ini, 24 jam, 7 hari, bulan ini + saldo
    const nowMs = Date.now();
    const sinceMs = Math.min(...periods(nowMs).map((p) => p.sinceMs));
    const rows = [];
    for (const a of discoverAccounts(process.cwd())) {
      const env = parseEnvFile(path.join(process.cwd(), a.file));
      if (!env.UNHEDGED_API_KEY) {
        rows.push({ name: a.name, error: 'UNHEDGED_API_KEY kosong' });
        continue;
      }
      const accApi = new UnhedgedApi({ baseUrl: (env.API_BASE_URL || cfg.apiBaseUrl).replace(/\/+$/, ''), apiKey: env.UNHEDGED_API_KEY, logger: log });
      try {
        const [official, bal] = await Promise.all([officialHistory(accApi, { sinceMs, untilMs: nowMs }), accApi.balance().catch(() => null)]);
        const botMarkets = botOrderMarkets(a.logDir, sinceMs - 3 * 3600_000);
        rows.push({ name: a.name, available: Number(bal?.balance?.available), total: Number(bal?.balance?.total), sum: summarizePnl(official, { nowMs, botMarkets }) });
      } catch (e) {
        rows.push({ name: a.name, error: e.message });
      }
    }
    console.log(formatPnl(rows, nowMs));
    return;
  }
  if (cmd === 'xp') {
    // node src/index.js xp  -> XP musim, level, dan perkiraan tiap akun dari fee asli (10 XP per $1 fee)
    const nowMs = Date.now();
    const { startMs } = seasonBounds(nowMs);
    const rows = [];
    for (const a of discoverAccounts(process.cwd())) {
      const env = parseEnvFile(path.join(process.cwd(), a.file));
      if (!env.UNHEDGED_API_KEY) {
        rows.push({ name: a.name, error: 'UNHEDGED_API_KEY kosong' });
        continue;
      }
      const accApi = new UnhedgedApi({ baseUrl: (env.API_BASE_URL || cfg.apiBaseUrl).replace(/\/+$/, ''), apiKey: env.UNHEDGED_API_KEY, logger: log });
      try {
        const fills = await accApi.trades({ startTime: new Date(startMs).toISOString(), maxPages: 40 });
        rows.push({ name: a.name, ...xpReport({ ...feesFromTrades(fills), nowMs }) });
      } catch (e) {
        rows.push({ name: a.name, error: e.message });
      }
    }
    console.log(formatXp(rows, nowMs));
    return;
  }
  if (cmd === 'cocokkan') {
    // node src/index.js cocokkan [jam]  -> bandingkan catatan bot dengan Riwayat Pasar resmi Unhedged per akun
    const hours = Number(process.argv.slice(3).find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 24);
    const untilMs = Date.now();
    const sinceMs = untilMs - hours * 3600_000;
    const results = [];
    for (const a of discoverAccounts(process.cwd())) {
      const env = parseEnvFile(path.join(process.cwd(), a.file));
      if (!env.UNHEDGED_API_KEY) {
        results.push({ name: a.name, error: 'UNHEDGED_API_KEY kosong' });
        continue;
      }
      const accApi = new UnhedgedApi({ baseUrl: (env.API_BASE_URL || cfg.apiBaseUrl).replace(/\/+$/, ''), apiKey: env.UNHEDGED_API_KEY, logger: log });
      try {
        results.push(await compareAccount({ name: a.name, api: accApi, logDir: a.logDir, sinceMs, untilMs }));
      } catch (e) {
        results.push({ name: a.name, error: e.message });
      }
    }
    console.log(formatCompare(results, hours));
    return;
  }
  if (cmd === 'grok' || cmd === 'banding' || cmd === 'luar') {
    // node src/index.js grok [jam]  -> hasil bot lain yang memakai akun yang sama (mis. bot buatan Grok), angka resmi Unhedged,
    // dibandingkan dengan tiap strategi bot ini (`banding` = perintah yang sama)
    const hours = Number(process.argv.slice(3).find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 24);
    const nowMs = Date.now();
    const sinceMs = Math.min(nowMs - 7 * 86_400_000, nowMs - hours * 3600_000);
    const rows = [];
    for (const a of discoverAccounts(process.cwd())) {
      const env = parseEnvFile(path.join(process.cwd(), a.file));
      if (!env.UNHEDGED_API_KEY) {
        rows.push({ name: a.name, error: 'UNHEDGED_API_KEY kosong' });
        continue;
      }
      const accApi = new UnhedgedApi({ baseUrl: (env.API_BASE_URL || cfg.apiBaseUrl).replace(/\/+$/, ''), apiKey: env.UNHEDGED_API_KEY, logger: log });
      try {
        const official = await officialHistory(accApi, { sinceMs, untilMs: nowMs });
        const split = splitOutside(official, botMarketInfo(a.logDir, sinceMs - 3 * 3600_000));
        rows.push({ name: a.name, split, sum: summarizeOutside(split, nowMs) });
      } catch (e) {
        rows.push({ name: a.name, error: e.message });
      }
    }
    console.log(formatOutside(rows, { nowMs, hours, name: cmd === 'luar' ? 'lain' : 'Grok', sniperOff: cfg.snipeEnabled === false }));
    return;
  }
  if (cmd === 'riwayat') {
    // node src/index.js riwayat [hari]  -> hasil per minggu & strategi sejak awal + rincian sniper (hanya membaca log)
    const days = Number(reportArgs.find((a) => /^\d+$/.test(a)) ?? 14);
    const accounts = discoverAccounts(process.cwd());
    console.log(formatHistory(summarizeHistory(collectHistory(accounts, 0, { mode }), { days }), mode));
    const since = Date.now() - days * 86_400_000;
    const opts = { maxPrice: cfg.snipeMaxPrice, minProb: cfg.snipeMinProb, mode };
    console.log('\n' + formatRoundCauses(collectRoundCauses(accounts, since, opts), opts));
    return;
  }
  if (cmd === 'uji') {
    // node src/index.js uji  -> putusan uji coba semua strategi (hanya membaca log)
    console.log(formatTrial(summarizeTrial(collectTrial(discoverAccounts(process.cwd())), { hours: cfg.trialHours })));
    return;
  }
  if (cmd === 'kunci') {
    // node src/index.js kunci [hari]  -> hasil simulasi strategi kunci profit (hanya membaca log)
    const days = Number(process.argv.slice(3).find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 7);
    console.log(formatLock(collectLock(discoverAccounts(process.cwd()), Date.now() - days * 86_400_000), days, cfg.lockMinLead));
    return;
  }
  if (cmd === 'bayangan') {
    // node src/index.js bayangan [hari]  -> bot asli vs versi bayangan (hanya membaca log, tidak memakai uang)
    const days = Number(reportArgs.find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 7);
    const nowMs = Date.now();
    const sinceMs = nowMs - days * 86_400_000;
    const accounts = discoverAccounts(process.cwd());
    // +7 hari sebelum jendela: bahan koreksi walk-forward untuk pembelian paling awal
    const trades = collectOpener(accounts, sinceMs - 7 * 86_400_000, 'opener', null, mode);
    const minEdge = cfg.openerMinEdge ?? 0.06;
    const rows = openerShadow(trades, { sinceMs, minEdge, feeRate: 0.05, feeModel: cfg.feeModel });
    const calNow = sideCalibration(trades.filter((t) => t.endMs >= nowMs - 7 * 86_400_000));
    const shots = collectSniperShadow(accounts, sinceMs, { feeModel: cfg.feeModel, mode });
    const sniper = { ...summarizeSniperShadow(shots), recent: shots.slice(-10) };
    const extra = collectShadow(accounts, sinceMs, { feeModel: cfg.feeModel, strategies: ['opener-end', 'opener-flip', 'cheap'], mode });
    const endShadow = summarizeEndShadow(extra);
    const cheap = summarizeCheap(extra);
    const cheapLive = summarizeCheapLive(collectCheapLive(accounts, sinceMs, { mode }));
    console.log(formatShadow({ opener: summarizeOpenerShadow(rows), calNow, sniper, endShadow, cheap, cheapLive, days, minEdge, sniperOn: cfg.snipeEnabled !== false, mode }));
    return;
  }
  if (cmd === 'cek-pengaman') {
    // node src/index.js cek-pengaman [jam] [--z 5] [--frac 0.3] [--sec 10]  -> uji pengaman sniper data segar
    const args = reportArgs;
    const opt = (name, def) => {
      const i = args.indexOf(name);
      const v = i >= 0 ? Number(args[i + 1]) : NaN;
      return Number.isFinite(v) ? v : def;
    };
    const hours = Number(args.find((a, i) => /^\d+(\.\d+)?$/.test(a) && !String(args[i - 1] ?? '').startsWith('--')) ?? 168);
    const setting = { minZ: opt('--z', cfg.snipeFreshMinZ), momentumSec: opt('--sec', cfg.snipeMomentumSec), momentumFrac: opt('--frac', cfg.snipeMomentumFrac) };
    const shots = collectSniperShots(discoverAccounts(process.cwd()), Date.now() - hours * 3600_000, { mode });
    await attachPaths(new PriceFeed({ api, logger: log }), shots);
    const grid = [];
    for (const minZ of [3, 4, 5, 6]) for (const momentumFrac of [0.2, 0.3, 0.5]) grid.push({ minZ, momentumSec: setting.momentumSec, momentumFrac });
    console.log(formatGuardCheck(shots, { hours, setting, grid }));
    return;
  }
  if (cmd === 'pembuka') {
    // node src/index.js pembuka [jam]  -> hasil strategi pembuka per aset & harga beli (hanya membaca log)
    const hours = Number(reportArgs.find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 168);
    const nowMs = Date.now();
    const smartSince = nowMs - cfg.openerSmartDays * 86_400_000;
    const since = Math.min(nowMs - hours * 3600_000, smartSince);
    const strikes = strikeBook({ sinceMs: since - 3600_000 });
    const accounts = discoverAccounts(process.cwd());
    const all = collectOpener(accounts, since, 'opener', (r) => strikes.add(r), mode);
    const trades = all.filter((t) => t.endMs >= nowMs - hours * 3600_000);
    console.log(formatOpener(summarizeOpener(trades), { hours, minN: cfg.openerLearnTrades || 20, mode }));
    // Apakah pembuka yang melawan arah ronde 5 menit sebelumnya lebih sering kalah?
    console.log('\n' + formatTrend(summarizeTrend(trades, strikes), { minN: cfg.openerLearnTrades || 20 }));
    // Pembuka pintar memakai data UANG ASLI OPENER_SMART_DAYS hari terakhir (sama seperti bot)
    const smartTrades = (mode === 'live' ? all : collectOpener(accounts, smartSince)).filter((t) => t.endMs >= smartSince);
    console.log('\n' + formatSmart(smartTrades, { enabled: cfg.openerEnabled && cfg.openerSmart, base: cfg.openerUsd, max: cfg.openerSmartMaxUsd, minN: cfg.openerSmartMinN, fullRoi: cfg.openerSmartFullRoi, nowMs }));
    return;
  }
  if (cmd === 'cek-twap') {
    // node src/index.js cek-twap [jam] [maks]  -> TWAP hitungan bot vs harga resmi Unhedged (hanya membaca)
    const nums = process.argv.slice(3).filter((a) => /^\d+(\.\d+)?$/.test(a)).map(Number);
    const hours = nums[0] ?? 3;
    const maxMarkets = nums[1] ?? 150;
    const nowMs = Date.now();
    const sinceMs = nowMs - hours * 3600_000;
    const prices = new PriceFeed({ api, logger: log });
    let recomputed;
    try {
      recomputed = await recomputeTwaps({ api, prices, sinceMs, nowMs, maxMarkets });
    } catch (e) {
      recomputed = { rows: [], markets: 0, error: e.message };
    }
    recomputed.summary = summarizeTwapCheck(recomputed.rows);
    const strikes = strikesFrom(recomputed.rows);
    const rows = loggedTwaps(discoverAccounts(process.cwd()).map((a) => a.logDir), sinceMs);
    for (const r of rows) if (!Number.isFinite(r.strike) && strikes.has(r.marketId)) r.strike = strikes.get(r.marketId);
    await fillOfficial(api, rows);
    console.log(formatTwapCheck({ hours, recomputed, logged: { rows, summary: summarizeTwapCheck(rows, strikes) } }));
    return;
  }
  if (cmd === 'radar') {
    // node src/index.js radar [jam]  -> di mana masih ada transaksi di Unhedged? (hanya membaca)
    const hours = Number(process.argv.slice(3).find((a) => /^\d+(\.\d+)?$/.test(a)) ?? 24);
    // Pelan (2 request/detik) agar tidak mengganggu jatah request bot yang sedang berjalan di IP yang sama
    // 1 request/detik: 4 bot (masing-masing 2/dtk) + radar tetap di bawah batas 600/menit per IP
    const slowApi = new UnhedgedApi({ baseUrl: cfg.apiBaseUrl, logger: log, publicRps: 1 });
    console.log(`Memindai semua market Unhedged ${hours} jam terakhir (hanya membaca, sekitar 1 menit)...`);
    console.log(formatRadar(await runRadar({ api: slowApi, cfg, hours })));
    return;
  }
  if (cmd === 'arbitrase') {
    // node src/index.js arbitrase [menit] [batas]  -> cari UP + DOWN < batas di semua market (hanya membaca)
    const args = process.argv.slice(3);
    const minutes = Number(args.find((a) => /^\d+$/.test(a)) ?? 60);
    const maxSum = Number(args.find((a) => /^0?\.\d+$/.test(a)) ?? cfg.arbMaxSum);
    // Pencarian market 1 request/detik agar tidak mengganggu jatah request bot di IP yang sama
    const slowApi = new UnhedgedApi({ baseUrl: cfg.apiBaseUrl, logger: log, publicRps: 1 });
    const file = path.join('logs-arbitrase', 'arbitrase.jsonl');
    console.log(`Pemindai arbitrase ${minutes} menit: UP + DOWN < $${maxSum.toFixed(2)} (hanya membaca, tidak membeli)`);
    const scanner = new ArbScanner({ api: slowApi, cfg, log, maxSum, file });
    for (const sig of ['SIGINT', 'SIGTERM']) process.once(sig, () => scanner.stop());
    const s = await scanner.run(minutes * 60_000);
    console.log('\n' + formatArb(s));
    process.exit(0);
  }
  if (cmd === 'arbitrase-laporan') {
    const file = process.argv[3] ?? path.join('logs-arbitrase', 'arbitrase.jsonl');
    const rows = loadArbRows(file);
    if (!rows.length) {
      console.log(`Belum ada data di ${file}. Jalankan dulu: node src/index.js arbitrase 60`);
      return;
    }
    console.log(formatArb(summarizeArb(rows)));
    return;
  }
  if (cmd === 'orderbook') {
    // node src/index.js orderbook [detik] [ASET]  -> pantau order book langsung (hanya membaca)
    const args = process.argv.slice(3);
    const seconds = Number(args.find((a) => /^\d+$/.test(a)) ?? 330);
    const asset = args.find((a) => /^[a-z]+$/i.test(a))?.toUpperCase() ?? null;
    await watchOrderBook({ api, cfg, seconds, asset });
    process.exit(0);
  }
  if (cmd === 'status') return status(api);
  if (cmd !== 'run') {
    console.log(HELP);
    process.exitCode = 1;
    return;
  }

  if (!cfg.dryRun && !cfg.apiKey) throw new Error('DRY_RUN=false membutuhkan UNHEDGED_API_KEY di .env');
  const prices = new PriceFeed({ api, logger: log });
  if (cfg.twapStream) {
    if (prices.startStream(cfg.assets)) log.info(`TWAP real-time aktif: harga per detik langsung dari bursa (WebSocket)${cfg.twapStreamTrade ? ', juga dipakai untuk keputusan beli' : ' untuk dashboard & cek-twap'}`);
    else log.warn('TWAP_STREAM butuh Node 22 atau lebih baru (WebSocket). TWAP memakai REST.');
  }
  const notifier = new Telegram({ token: cfg.telegramBotToken, chatId: cfg.telegramChatId, log });
  if (notifier.enabled) log.info('Notifikasi Telegram aktif');
  else if (cfg.telegramBotToken) log.warn('TELEGRAM_CHAT_ID kosong: jalankan `node src/index.js telegram` untuk mengisinya');
  const latency = new LatencyMonitor({ url: cfg.apiBaseUrl, intervalMs: cfg.latencyIntervalMs, log });
  latency.start();
  // MODE KILAT (BOOK_SOURCE=gateway): order book langsung dari WebSocket gateway
  let liveBook = null;
  if (cfg.bookSource === 'gateway') {
    if (typeof globalThis.WebSocket !== 'function') log.warn('BOOK_SOURCE=gateway butuh Node 22 atau lebih baru (WebSocket). Memakai REST.');
    else {
      liveBook = new LiveBook({ log });
      liveBook.start();
      log.info('Mode kilat aktif: order book dibaca langsung dari WebSocket gateway Unhedged');
    }
  }
  const bot = new Bot({ cfg, api, prices, log, notifier, latency, liveBook });
  // Kunci profit: strategi dua kaki, SELALU simulasi. Memakai sambungan order book langsung sendiri (hanya membaca),
  // sehingga cara kerja strategi lain tidak berubah. REST hanya dipakai bila harga acuan resmi belum dibaca bot.
  let lockBook = null;
  if (cfg.lockEnabled) {
    if (typeof globalThis.WebSocket !== 'function' || !cfg.twapStream) log.warn('Kunci profit butuh Node 22 atau lebih baru dan TWAP_STREAM=true: tidak dijalankan');
    else {
      const tagged = (lv) => (m, e) => log[lv](`[KUNCI] ${m}`, e);
      lockBook = new LiveBook({ restFallback: false, log: { info: tagged('info'), warn: tagged('warn'), error: tagged('error'), debug: tagged('debug') } });
      lockBook.start();
      const trial = cfg.trialEnabled ? new Trial({ cfg, log, calibrate: (p, left) => bot.learner.calibrate(p, left), notify: (html) => bot.notify(html) }) : null;
      bot.lock = new LockEngine({ cfg, api, prices, book: lockBook, log, trial, entries: () => bot.markets.values() });
      bot.lock.start();
    }
  }

  let stopping = false;
  const shutdown = async (sig) => {
    if (stopping) process.exit(1);
    stopping = true;
    log.info(`${sig} diterima, berhenti...`);
    await bot.stop().catch((e) => log.error(e.message));
    liveBook?.stop();
    bot.lock?.stop();
    lockBook?.stop();
    prices.stopStream();
    await notifier.flush().catch(() => {});
    process.exit(0);
  };
  process.on('SIGINT', () => shutdown('SIGINT'));
  process.on('SIGTERM', () => shutdown('SIGTERM'));

  if (cfg.dashboardEnabled) startDashboard({ bot, cfg, log });
  await bot.start();
}

async function discover(api, cfg) {
  const { accepted, rejected, total } = await discoverMarkets(api, cfg, { includeRejected: true });
  console.log(`\nTotal market aktif yang diperiksa: ${total}`);
  console.log(`\n=== COCOK (${accepted.length}) ===`);
  for (const a of accepted) {
    const m = a.market;
    const left = Math.round((a.window.endMs - Date.now()) / 1000);
    const strike = extractStrike(m);
    const r = resolverInfo(m);
    const b = bookTop(m, a.sides);
    const f = (x) => (x === null || x === undefined ? '-' : x.toFixed(2));
    console.log(
      `- [${a.asset} ${a.durationSec >= 3600 ? a.durationSec / 3600 + ' jam' : Math.round(a.durationSec / 60) + ' mnt'}] ${m.question ?? m.title} | tipe=${marketType(m)} | tutup dalam ${left}s | id=${m.id}\n` +
        `    sumber resolusi: ${r.venue ?? '?'} ${r.symbol ?? '?'} (${r.method ?? '?'}) | fee taker ${(marketTakerFee(m) * 100).toFixed(1)}%\n` +
        `    acuan: ${strike ? `${strike.value} (${strike.source})` : 'belum ada (window belum dimulai)'}\n` +
        `    order book: UP bid ${f(b.up.bestBid)} / ask ${f(b.up.bestAsk)} · DOWN bid ${f(b.down.bestBid)} / ask ${f(b.down.bestAsk)}`,
    );
  }
  console.log(`\n=== DITOLAK, aset cocok (${rejected.length}) ===`);
  for (const r of rejected.slice(0, 40)) {
    console.log(`- [${r.asset}] ${marketText(r.market).slice(0, 120)} -> ${r.reason}`);
  }
  const rawIdx = process.argv.indexOf('--raw');
  if (rawIdx >= 0) {
    // Opsional: --raw CC  -> tampilkan JSON market aset tertentu
    const want = (process.argv[rawIdx + 1] ?? '').toUpperCase();
    const sample = (want && accepted.find((a) => a.asset === want)?.market) ?? accepted[0]?.market ?? rejected[0]?.market;
    console.log('\n=== JSON mentah (contoh) ===');
    console.log(JSON.stringify(sample ?? null, null, 2));
  }
  if (!accepted.length) {
    console.log(
      '\nTidak ada market yang cocok. Jalankan dengan --raw untuk melihat format market, lalu atur MARKET_REGEX / FEED_CATEGORY di .env.',
    );
  }
}

/** Ringkasan PnL gabungan semua akun ke Telegram setiap ada round yang ditembak & selesai. */
async function runSummary(cfg, log) {
  const accounts = discoverAccounts(process.cwd());
  // Dashboard web gabungan semua akun (hanya melihat): data dari dashboard tiap bot di VPS ini
  let combined = null;
  if (cfg.combinedDashboardPort > 0) {
    const list = accounts.map((a) => {
      const env = parseEnvFile(path.join(process.cwd(), a.file));
      return { name: a.name, logDir: a.logDir, port: Number(env.DASHBOARD_PORT) || 3005, user: env.DASHBOARD_USER || 'admin', password: env.DASHBOARD_PASSWORD || undefined };
    });
    combined = startCombinedDashboard({ accounts: list, cfg, log, intervalMs: cfg.dashboardPushMs });
  }
  const notifier = new Telegram({ token: cfg.telegramBotToken, chatId: cfg.telegramChatId, log });
  if (!notifier.enabled) {
    log.error('Ringkasan gabungan butuh TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID di .env');
    if (!combined) process.exitCode = 1;
    return;
  }
  log.info(`Ringkasan gabungan aktif untuk ${accounts.length} akun: ${accounts.map((a) => `${a.name} (${path.basename(a.logDir)})`).join(', ')}`);
  // Kurs USD->IDR untuk tampilan rupiah (USD_IDR di .env = kurs tetap; kosong = otomatis tiap 6 jam)
  const fx = new UsdIdrRate({ fixed: cfg.usdIdr, log });
  fx.start();
  const w = new SummaryWatcher({ accounts, notifier, waitMs: cfg.summaryWaitMs, log, fx });
  w.start();
  const stop = async () => {
    w.stop();
    fx.stop();
    await notifier.flush().catch(() => {});
    process.exit(0);
  };
  process.on('SIGINT', stop);
  process.on('SIGTERM', stop);
  await new Promise(() => {}); // berjalan terus
}

/** Bantu mengisi TELEGRAM_CHAT_ID dan kirim pesan uji. */
async function telegramSetup(cfg) {
  if (!cfg.telegramBotToken) {
    console.log('TELEGRAM_BOT_TOKEN belum diisi di .env. Buat bot di @BotFather lalu isi tokennya.');
    process.exitCode = 1;
    return;
  }
  const tg = new Telegram({ token: cfg.telegramBotToken, chatId: cfg.telegramChatId });
  try {
    const me = await tg.call('getMe');
    console.log(`Bot Telegram: @${me.username}`);
  } catch (e) {
    console.log(`Token tidak valid / tidak bisa menghubungi Telegram: ${e.message}`);
    process.exitCode = 1;
    return;
  }
  if (!cfg.telegramChatId) {
    const updates = await tg.call('getUpdates', { limit: 50 }).catch(() => []);
    const chats = new Map();
    for (const u of updates) {
      const c = u.message?.chat ?? u.channel_post?.chat ?? u.my_chat_member?.chat;
      if (c) chats.set(String(c.id), c.title ?? [c.first_name, c.last_name].filter(Boolean).join(' ') ?? c.username);
    }
    if (!chats.size) {
      console.log('Belum ada pesan ke bot. Buka bot Anda di Telegram, kirim /start, lalu jalankan perintah ini lagi.');
      return;
    }
    console.log('Chat yang ditemukan:');
    for (const [id, name] of chats) console.log(`  ${id}  (${name})`);
    const [first] = chats.keys();
    console.log(`\nTambahkan ke .env:\n  TELEGRAM_CHAT_ID=${first}\nLalu jalankan perintah ini lagi untuk mengirim pesan uji.`);
    return;
  }
  const acc = cfg.accountName ? `<b>[${escapeHtml(cfg.accountName)}]</b> ` : '';
  tg.send(`${acc}✅ <b>Uji notifikasi Unhedged bot berhasil.</b>\nAnda akan menerima kabar setiap tembakan dan hasil round.`);
  await tg.flush(15_000);
  console.log(tg.queue.length ? 'Pesan uji GAGAL terkirim (cek TELEGRAM_CHAT_ID).' : 'Pesan uji terkirim. Cek Telegram Anda.');
}

/** Analisis hasil bot dari logs/decisions.jsonl: di mana bot untung/rugi & seberapa tepat modelnya. */
function analyze(cfg) {
  const onlyLive = process.argv.includes('--live');
  const file = process.argv.slice(3).find((a) => !a.startsWith('--')) ?? path.join(cfg.logDir, 'decisions.jsonl');
  const L = new Learner({
    enabled: cfg.adaptive,
    minZoneTrades: cfg.adaptiveMinTrades,
    minCalibrationSamples: cfg.calibrationMinSamples,
  });
  const all = loadRecords(file);
  L.addRecords(onlyLive ? all.filter((x) => x.live === true) : all);
  const r = L.report();
  const pct = (x, d = 1) => (x === null || x === undefined ? '-' : (x * 100).toFixed(d) + '%');
  const usd = (x) => (x >= 0 ? '+$' : '-$') + Math.abs(x).toFixed(2);
  const row = (g, label) =>
    `${String(label ?? g.key).padEnd(9)} ${String(g.n).padStart(5)}  ${pct(g.winrate).padStart(7)}  ${pct(g.breakeven).padStart(7)}  ${usd(g.pnl).padStart(9)}  ${pct(g.roi).padStart(7)}${g.blocked ? '  DIBLOKIR' : ''}`;
  const head = `${'zona'.padEnd(9)} ${'trade'.padStart(5)}  ${'menang'.padStart(7)}  ${'impas'.padStart(7)}  ${'PnL'.padStart(9)}  ${'ROI'.padStart(7)}`;

  console.log(`\nFile: ${file}${onlyLive ? '  (HANYA trade uang asli / LIVE)' : '  (simulasi + live; tambahkan --live untuk uang asli saja)'}`);
  console.log(`Market selesai: ${r.markets} | trade: ${r.total.n} | PnL ${usd(r.total.pnl)} | ROI ${pct(r.total.roi)} | menang ${pct(r.total.winrate)} vs impas ${pct(r.total.breakeven)}`);
  if (!r.markets) {
    console.log('\nBelum ada data versi baru. Biarkan bot berjalan dulu.');
    return;
  }
  const sc = L.snipeScanSummary(cfg.snipeMinEv);
  if (sc.rounds) {
    const pc = (a, b) => (b ? ((a / b) * 100).toFixed(1) + '%' : '-');
    const labels = SNIPE_REASON_LABEL;
    console.log('\n== Peluang sniper per round ==');
    console.log(`Round dipantau: ${sc.rounds} | sniper menembak: ${sc.fired} | probe: ${sc.probes}`);
    console.log(`Round dengan penjual di sisi pemenang saat bot yakin: ${sc.eligibleWithSeller} (${pc(sc.eligibleWithSeller, sc.rounds)})`);
    console.log(`Peluang sniper sungguhan (yakin + ada penjual + untung >= ${(cfg.snipeMinEv * 100).toFixed(1)}¢): ${sc.eligible} (${pc(sc.eligible, sc.rounds)})`);
    console.log(`Sisi pilihan model di momen terbaik benar: ${sc.bestSideRight}/${sc.bestSideKnown} (${pc(sc.bestSideRight, sc.bestSideKnown)})`);
    const reasons = Object.entries(sc.reasons).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${labels[k] ?? k} ${n}x`);
    if (reasons.length) console.log(`Alasan tidak menembak (per detik): ${reasons.join(', ')}`);
  }
  console.log('\n== Menurut strategi ==');
  console.log(head);
  for (const g of r.byStrategy) console.log(row(g, { 'sniper-probe': 'probe', late: 'akhir', cheap: 'berbalik murah' }[g.key] ?? g.key));
  if (r.byDuration.length) {
    console.log('\n== Sniper menurut durasi market ==');
    console.log(head);
    for (const g of r.byDuration) console.log(row(g, g.key >= 3600 ? `${g.key / 3600} jam` : `${Math.round(g.key / 60)} mnt`));
  }
  // ---- Khusus sniper (tanpa campuran strategi lama)
  const sn = L.trades.filter((t) => t.strategy === 'sniper');
  if (sn.length) {
    console.log('\n== SNIPER menurut sisa waktu saat terisi ==');
    console.log(head);
    for (const g of groupSummary(sn, (t) => (t.secondsLeft === null ? null : timeBucket(t.secondsLeft)), TIME_BUCKETS.map((b) => b.key))) {
      if (g.n) console.log(row(g));
    }
    console.log('\n== SNIPER menurut aset ==');
    console.log(head);
    for (const g of groupSummary(sn, (t) => t.asset)) console.log(row(g));
    console.log('\n== SNIPER menurut harga terisi (murah = pasar kurang yakin dibanding bot) ==');
    console.log(head);
    for (const g of groupSummary(sn, (t) => priceBucket(t.price), PRICE_BUCKETS.map((b) => b.key))) {
      if (g.n) console.log(row(g));
    }
    console.log('\n== SNIPER: harga terisi dibanding ask yang dilihat bot ==');
    console.log(head);
    const vsAsk = (t) => (t.ask === null ? 'ask ?' : t.price < t.ask - 0.005 ? 'lbh murah' : 'sama ask');
    for (const g of groupSummary(sn, vsAsk, ['sama ask', 'lbh murah', 'ask ?'])) {
      if (g.n) console.log(row(g));
    }
    const losses = sn.filter((t) => !t.won);
    console.log(`\n== Kekalahan sniper (${losses.length}) ==`);
    for (const t of losses) {
      const dur = t.durationSec >= 3600 ? `${t.durationSec / 3600} jam` : `${Math.round((t.durationSec ?? 300) / 60)} mnt`;
      console.log(
        `- ${String(t.ts ?? '').slice(0, 16).replace('T', ' ')}  ${t.asset} ${dur}  ${t.side.toUpperCase()} ${Math.round(t.quantity)} @ ${t.price.toFixed(2)}` +
          `${t.ask !== null && Math.abs(t.ask - t.price) >= 0.005 ? ` (ask terlihat ${t.ask.toFixed(2)})` : ''}` +
          `  sisa ${t.secondsLeft ?? '?'} dtk  yakin ${t.prob !== null ? (t.prob * 100).toFixed(1) + '%' : '?'}` +
          `${t.probRaw !== null ? ` (mentah ${(t.probRaw * 100).toFixed(1)}%)` : ''}  ${usd(t.pnl)}`,
      );
    }
  }

  console.log('\n== Menurut sisa waktu saat order terisi (SEMUA strategi) ==');
  console.log(head);
  for (const g of r.byTime) console.log(row(g));
  console.log('\n== Menurut aset (SEMUA strategi) ==');
  console.log(head);
  for (const g of r.byAsset) console.log(row(g));
  console.log('\n== Menurut keyakinan model saat terisi (kalibrasi trade) ==');
  console.log(`${head}  ${'p rata2'.padStart(8)}`);
  for (const g of r.byProb) console.log(`${row(g)}  ${pct(g.avgProb).padStart(8)}`);
  console.log('\n== Kalibrasi peluang per titik waktu (semua market) ==');
  console.log(`${'titik'.padEnd(7)} ${'sampel'.padStart(6)}  ${'k'.padStart(5)}  ${'Brier mentah'.padStart(12)}  ${'Brier kalibrasi'.padStart(15)}  status`);
  for (const c of r.calibration) {
    const b = (x) => (x === null || x === undefined ? '-' : x.toFixed(4));
    console.log(
      `${(c.checkpoint + 's').padEnd(7)} ${String(c.n).padStart(6)}  ${c.k.toFixed(2).padStart(5)}  ${b(c.brierRaw).padStart(12)}  ${b(c.brierCal).padStart(15)}  ${c.active ? 'AKTIF' : `menunggu ${r.minCalibrationSamples} sampel`}`,
    );
  }
  console.log(
    '\nCara membaca: "menang" harus di atas "impas" agar untung. k < 1 = model terlalu yakin (dikoreksi), k > 1 = kurang yakin.' +
      `\nZona dengan >= ${r.minZoneTrades} trade dan ROI negatif otomatis DIBLOKIR (hanya order probe 1 kontrak).`,
  );
}

/** Cek apakah sumber harga resmi tiap aset bisa diakses dari server ini. */
async function check(api, cfg, log) {
  // Akun: pastikan API key di file .env ini milik akun yang dimaksud
  console.log(`\nAkun${cfg.accountName ? ` ${cfg.accountName}` : ''} (${cfg.envFile}) · mode ${cfg.dryRun ? 'SIMULASI (DRY_RUN=true)' : 'LIVE (uang asli)'}`);
  if (!cfg.apiKey) {
    console.log('- UNHEDGED_API_KEY kosong');
  } else {
    try {
      const me = await api.me();
      const bal = await api.balance().catch(() => null);
      const avail = Number(bal?.balance?.available);
      console.log(`- Login sebagai: ${me?.username ?? me?.id ?? '?'}${Number.isFinite(avail) ? ` · saldo tersedia $${avail.toFixed(2)}` : ''}`);
      console.log(`- API key: ${cfg.apiKey.slice(0, 6)}…${cfg.apiKey.slice(-4)}`);
    } catch (e) {
      console.log(`- API key TIDAK VALID: ${e.message}`);
    }
  }
  const prices = new PriceFeed({ api, logger: log });
  const { accepted } = await discoverMarkets(api, cfg);
  for (const a of accepted) prices.setAssetSource(a.asset, priceSourceOf(a.market, a.asset));
  console.log('\nCek sumber harga (harus sama dengan sumber resolusi Unhedged):');
  let ok = true;
  for (const asset of cfg.assets) {
    const src = prices.sourceFor(asset);
    const label = src ? `${src.venue} ${src.symbol}` : 'tidak diketahui';
    const data = await prices.series(asset).catch(() => null);
    const now = Math.floor(Date.now() / 1000) * 1000;
    const closes = await prices.secondCloses(asset, now - 30_000, now).catch(() => ({ count: 0, source: 'error' }));
    const good = !!data && data.source === src?.venue && closes.count >= 20;
    if (!good) ok = false;
    console.log(
      `- ${asset.padEnd(4)} ${good ? 'OK   ' : 'GAGAL'} sumber=${label} | harga=${data ? data.spot : '-'} (dari ${data?.source ?? '-'})` +
        ` | penutupan per detik 30s terakhir: ${closes.count}/30 (${closes.source})`,
    );
  }
  console.log(ok ? '\nSemua sumber harga OK.' : '\nAda sumber yang gagal. Kemungkinan diblokir dari lokasi VPS ini; bot akan memakai cadangan yang kurang presisi.');

  // TWAP real-time (WebSocket): tersambung, data mengalir, dan sama dengan REST
  console.log(`\nCek TWAP real-time (WebSocket, TWAP_STREAM=${cfg.twapStream}):`);
  const stream = prices.startStream(cfg.assets);
  if (!stream) {
    console.log('- WebSocket tidak tersedia (butuh Node 22+). TWAP memakai REST.');
    return;
  }
  await new Promise((r) => setTimeout(r, 15_000));
  const st = stream.status();
  for (const [venue, v] of Object.entries(st)) console.log(`- ${venue.padEnd(7)} ${v.connected ? 'TERSAMBUNG' : 'GAGAL     '} ${v.url}${v.lastError ? ` (${v.lastError})` : ''}`);
  const end = Math.floor(Date.now() / 1000) * 1000;
  for (const asset of cfg.assets) {
    const live = prices.liveCloses(asset, end - 10_000, end);
    const rest = await prices.secondCloses(asset, end - 10_000, end).catch(() => null);
    const avg = (x) => (x?.count ? x.sum / x.count : null);
    const diff = avg(live) && avg(rest) ? Math.abs(avg(live) / avg(rest) - 1) : null;
    console.log(
      `- ${asset.padEnd(4)} ${live?.count >= 10 ? 'OK   ' : 'BELUM'} real-time ${live ? `${live.count}/10 dtk (${live.source})` : 'belum ada data'}` +
        (diff !== null ? ` · selisih dengan REST ${(diff * 100).toFixed(5)}%` : ''),
    );
  }
  stream.stop();
  console.log('Bila GAGAL: bursa memblokir WebSocket dari VPS ini; bot tetap jalan dengan REST seperti sebelumnya.');
}

async function status(api) {
  const [bal, eq, open, pos] = await Promise.all([
    api.balance(),
    api.equity().catch(() => null),
    api.openOrders(),
    api.positions({ limit: 100 }),
  ]);
  const b = bal?.balance ?? {};
  console.log(`Saldo: available=$${b.available} lockedEngine=$${b.lockedEngine} lockedBets=$${b.lockedBets} total=$${b.total}`);
  if (eq?.equity) console.log(`Equity: total=$${eq.equity.total} PnL hari ini=$${eq.equity.dayPnl} 7 hari=$${eq.equity.sevenDayPnl}`);
  console.log(`\nOrder terbuka (${open.length}):`);
  for (const o of open) console.log(`- #${o.id} ${o.side} ${o.outcome} ${o.quantity}@${o.price} terisi=${o.cum_quantity} market=${o.market_id}`);
  console.log(`\nPosisi aktif (${pos?.positions?.length ?? 0}):`);
  for (const p of pos?.positions ?? []) {
    console.log(`- ${p.market?.question ?? p.marketId} | ${p.outcomeName} | modal $${p.totalBetAmount} | nilai $${p.currentValue} | PnL $${p.unrealizedPnl}`);
  }
}

main().catch((e) => {
  console.error(`FATAL: ${e.message}`);
  process.exit(1);
});
