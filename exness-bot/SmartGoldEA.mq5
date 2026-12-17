//+------------------------------------------------------------------+
//|                                                  SmartGoldEA.mq5 |
//| Expert Advisor MetaTrader 5: trend-pullback + manajemen risiko   |
//| Target awal: XAUUSD di M15 (Exness: XAUUSDm / XAUUSD / XAUUSDc)  |
//|                                                                  |
//| PERINGATAN: tidak ada EA yang menjamin profit. Uji dulu di       |
//| Strategy Tester dan akun DEMO sebelum memakai uang sungguhan.    |
//+------------------------------------------------------------------+
#property copyright   "SmartGoldEA"
#property version     "1.22"
#property description "Pullback M15 + momentum M5 + skor candle M5 + otak AI + breakout range Asia, semua searah tren H1."
#property description "Runner: ambil sebagian di 1R, kunci profit, sisanya ikut tren (trailing). SL dekat (= target 1R)."
#property description "Jam London + New York, belajar dari hasil sendiri (mesin rugi diblok), penjaga entry,"
#property description "risiko % per trade, batas rugi harian, kill-switch drawdown. Status ke dashboard web."

#include <Trade/Trade.mqh>
#include <Trade/PositionInfo.mqh>

#define EA_VERSION "1.22"

// TP kecil gampang termakan spread dan harga yang sudah lari, jadi keduanya dibatasi relatif ke jarak TP
#define SPREAD_MAX_TP 0.20 // spread maks 20% dari jarak TP
#define CHASE_MAX_TP  0.25 // batal entry bila harga sudah lari > 25% dari jarak TP

enum ENUM_SGEA_DIR
{
   SGEA_DIR_BOTH = 0, // BUY dan SELL (ikut arah pasar)
   SGEA_DIR_BUY  = 1, // Hanya BUY
   SGEA_DIR_SELL = 2  // Hanya SELL
};

enum ENUM_SGEA_EXIT
{
   SGEA_EXIT_RUNNER = 0, // Runner: ambil sebagian di 1R, kunci profit, sisanya ikut tren
   SGEA_EXIT_FIXED  = 1  // TP tetap di 1R (gaya lama)
};

enum ENUM_SGEA_SESSION
{
   SGEA_SES_LONDON_NY = 0, // London + New York (07-17 GMT = 14:00-24:00 WIB)
   SGEA_SES_ALL       = 1, // 24 jam
   SGEA_SES_CUSTOM    = 2  // Jam di bawah (InpTradeStartHour - InpTradeEndHour)
};

enum ENUM_SGEA_TREND
{
   SGEA_TREND_ALL       = 0, // Semua mesin wajib searah tren besar
   SGEA_TREND_NOCOUNTER = 1, // Dilarang melawan tren, boleh saat tren datar
   SGEA_TREND_PULLBACK  = 2  // Hanya mesin Pullback yang wajib (gaya lama)
};

enum ENUM_SGEA_RANGE
{
   SGEA_RANGE_AUTO   = 0, // Bayangan dulu, entry sungguhan setelah terbukti
   SGEA_RANGE_SHADOW = 1, // Hanya bayangan (dicatat, tanpa entry)
   SGEA_RANGE_LIVE   = 2, // Langsung entry
   SGEA_RANGE_OFF    = 3  // Mati
};

//==================================================================
// INPUT
// Input yang default-nya diubah sengaja diberi nama baru: MT5 menyimpan
// nilai input lama di profil chart, jadi nama lama akan memakai nilai lama.
//==================================================================
input group "=== Risiko ==="
input double InpRiskPerTradePct     = 0.5;    // Risiko per trade (% balance)
input bool   InpAllowMinLotOverRisk = false;  // Boleh pakai lot minimum walau risikonya melebihi batas?
input double InpMinLots             = 0.01;   // Lot terkecil per entry
input double InpMaxLots             = 0.02;   // Lot terbesar per entry (0 = tanpa batas, ikut % risiko)
input double InpMaxDailyLossPct     = 3.0;    // Batas rugi harian (% balance awal hari, 0 = mati)
input double InpMaxDrawdownPct      = 20.0;   // Kill-switch: berhenti bila equity turun X% dari puncak (0 = mati)
input int    InpMaxPositions        = 1;      // Maks posisi EA terbuka bersamaan
input int    InpDailyEntryLimit     = 0;      // Batas entry per hari (0 = tanpa batas). Entry tetap hanya saat sinyal lolos semua filter
input int    InpMaxConsecLosses     = 3;      // Jeda setelah N kali rugi beruntun (0 = mati)
input int    InpCooldownMinutes     = 120;    // Lama jeda setelah rugi beruntun (menit)

input group "=== Arah & mode ==="
input ENUM_SGEA_DIR InpDirection    = SGEA_DIR_BOTH;  // Arah trading
input ENUM_SGEA_TREND InpTrendRule  = SGEA_TREND_ALL; // Aturan tren besar (InpTrendTF) untuk semua mesin
input int    InpMaxHoldMinutes      = 60;     // Tutup posisi setelah X menit bila belum kena TP (runner: hanya yang SL-nya belum di untung), 0 = mati

input group "=== Kunci profit: runner ==="
input ENUM_SGEA_EXIT InpExitMode    = SGEA_EXIT_RUNNER; // Cara keluar posisi (1R = jarak SL awal = jarak TP lama)
input double InpRunPartialPct       = 50.0;   // Runner: % lot yang ditutup saat untung 1R (bila lot bisa dibagi, mis. 0.02)
input double InpRunLockR            = 0.5;    // Runner: saat untung 1R, SL dikunci di +X R (0.5 = setengah target)
input double InpRunTrailATR         = 1.0;    // Runner: jarak trailing sisa posisi (x ATR TF sinyal, minimal 1R)

input group "=== Momentum scalping (agresif) ==="
input bool   InpUseMomentum         = true;   // Entry juga saat ada breakout momentum (lebih sering entry)
input ENUM_TIMEFRAMES InpMomTF      = PERIOD_M5; // Timeframe momentum
input int    InpMomLookback         = 6;      // Close harus menembus high/low N candle sebelumnya
input double InpMomBodyATR          = 0.5;    // Badan candle breakout minimal (x ATR TF momentum)
input double InpMomMaxRangeATR      = 2.5;    // Lewati candle spike yang terlalu panjang (x ATR TF momentum)
input double InpMomVolMult          = 1.2;    // Tick volume minimal x rata-rata 20 candle (0 = mati)
input double InpMomRSIBuyMax        = 75.0;   // RSI maks untuk BUY momentum (min 55)
input double InpMomRSISellMin       = 25.0;   // RSI min untuk SELL momentum (maks 45)
input double InpMomMaxExtATR        = 1.5;    // Close maks sejauh ini dari EMA21 TF momentum (x ATR)

input group "=== Skor candle (paling agresif) ==="
input bool   InpUseScore            = true;   // Entry dari skor candle TF momentum (membaca beberapa candle terakhir)
input int    InpScoreEntry          = 6;      // Skor minimal untuk entry (maks 11)
input int    InpScoreIdle           = 4;      // Skor minimal bila sudah lama tanpa entry
input int    InpScoreIdleMinutes    = 0;      // Menit tanpa entry sebelum ambang skor diturunkan (0 = mati: entry tidak dipaksa)

input group "=== Otak AI: 4 model tebakan beradu ==="
input bool   InpPredict             = true;   // Otak AI: 4 model menebak arah harga dan dinilai jujur tiap candle
input int    InpPredBars            = 10000;  // Jumlah candle histori untuk melatih model saat EA mulai
input bool   InpPredFilter          = true;   // Tahan entry yang berlawanan dengan tebakan model juara
input double InpPredMinAcc          = 52.0;   // Model terbukti bila akurasinya >= X% dari >= 1000 tebakan uji...
input double InpPredMinZ            = 3.0;    // ...dan bukti statistiknya >= Z (3 = peluang cuma kebetulan sekitar 1:700)
input bool   InpUseAI               = true;   // Mesin AI: entry sendiri bila model juara sangat yakin
input double InpAIMinProb           = 0.60;   // Keyakinan minimal model juara untuk entry AI (0.60 = 60%)

input group "=== Penjaga entry: anti beli di pucuk & anti ekor candle ==="
input bool   InpGuard               = true;   // Tahan entry di harga buruk: pucuk/dasar, ekor penolakan, lonjakan liar
input double InpGuardWickPct        = 60.0;   // Ekor dianggap penolakan bila >= X% panjang candle...
input double InpGuardWickATR        = 0.4;    // ...dan >= X ATR (dicek di candle berjalan + 3 candle TF sinyal terakhir)
input double InpGuardRunATR         = 2.5;    // Rawan pucuk/dasar: harga sudah bergerak >= X ATR dalam 2 jam...
input double InpGuardEdgePct        = 70.0;   // ...dan ada di X% teratas range (BUY) / terbawah (SELL)
input double InpGuardSpikeATR       = 3.0;    // Tahan entry bila ada candle TF momentum sepanjang >= X ATR (lonjakan)

input group "=== Belajar dari hasil sendiri ==="
input bool   InpLearn               = true;   // Bot menilai trade-nya sendiri dan menyesuaikan lot & ambang skor
input int    InpLearnDays           = 60;     // Trade berapa hari terakhir yang dipelajari
input int    InpLearnMinTrades      = 6;      // Minimal trade per kondisi sebelum bot mulai menyesuaikan
input double InpLearnCautionR       = 0.0;    // Rata-rata hasil (R) di bawah ini: lot dipotong separuh
input double InpLearnWeakR          = -0.20;  // Rata-rata hasil (R) di bawah ini: hanya lot minimum (uji coba)
input double InpLearnGoodR          = 0.10;   // Rata-rata hasil (R) di atas ini: ambang skor boleh turun 1
input bool   InpLearnScoreAdj       = true;   // Ambang skor ikut naik/turun sesuai hasil mesin Skor
input bool   InpLearnBlock          = true;   // Mesin yang terbukti rugi diblok: sinyalnya hanya dicatat bayangan
input int    InpLearnBlockMin       = 20;     // Minimal trade sebelum mesin boleh diblok (rata-rata <= InpLearnWeakR)

input group "=== Mesin breakout range Asia (OCO) ==="
input ENUM_SGEA_RANGE InpRangeMode  = SGEA_RANGE_AUTO; // Mesin breakout range Asia
input int    InpRangeEndGMT         = 7;      // Range Asia dihitung dari 00:00 sampai jam ini (GMT, 7 = 14:00 WIB)
input int    InpRangeStopGMT        = 12;     // Breakout hanya dicari sampai jam ini (GMT, 12 = 19:00 WIB)
input double InpRangeMinATR         = 1.5;    // Lebar range minimal (x ATR TF sinyal): lebih sempit = rawan breakout palsu
input double InpRangeMaxATR         = 6.0;    // Lebar range maksimal (x ATR TF sinyal): lebih lebar = harga sudah lari jauh
input double InpRangeBufATR         = 0.10;   // Harga harus menembus batas range sejauh ini (x ATR TF sinyal)
input int    InpRangeDays           = 90;     // Hari histori untuk menguji mesin ini saat EA mulai

input group "=== Strategi (trend pullback) ==="
input ENUM_TIMEFRAMES InpSignalTF   = PERIOD_M15; // Timeframe sinyal
input ENUM_TIMEFRAMES InpTrendTF    = PERIOD_H1;  // Timeframe tren besar
input int    InpTrendEMA            = 200;    // Periode EMA tren (di TF tren)
input int    InpFastEMA             = 21;     // EMA cepat (TF sinyal)
input int    InpSlowEMA             = 50;     // EMA lambat (TF sinyal)
input int    InpRSIPeriod           = 14;     // Periode RSI
input double InpRSIBuyMin           = 50.0;   // RSI minimum untuk BUY
input double InpRSIBuyMax           = 70.0;   // RSI maksimum untuk BUY (hindari overbought)
input double InpRSISellMin          = 30.0;   // RSI minimum untuk SELL (hindari oversold)
input double InpRSISellMax          = 50.0;   // RSI maksimum untuk SELL
input int    InpADXPeriod           = 14;     // Periode ADX
input double InpADXMin              = 20.0;   // ADX minimum (tren cukup kuat)
input int    InpATRPeriod           = 14;     // Periode ATR
input double InpPullbackATR         = 0.30;   // Low/high candle harus mendekati EMA cepat (x ATR)
input double InpMaxExtensionATR     = 1.00;   // Close maks sejauh ini dari EMA cepat (x ATR)
input bool   InpSLEqualTP           = true;   // SL sama jauh dengan target 1R / TP (SL dekat). false = pakai InpStopLossATR
input double InpStopLossATR         = 1.0;    // Stop loss (x ATR), dipakai bila InpSLEqualTP = false
input double InpTakeProfitATR       = 0.5;    // Target 1R / take profit (x ATR, 0 = tanpa TP)
input double InpTPMinPrice          = 3.0;    // TP minimal, jarak harga (3.0 = $3 per ons), 0 = tanpa batas
input double InpTPMaxPrice          = 5.0;    // TP maksimal, jarak harga (5.0 = $5 per ons), 0 = tanpa batas
input double InpMaxChaseATR         = 0.5;    // Batal entry bila harga sudah lari > x ATR dari sinyal

input group "=== Manajemen posisi ==="
input bool   InpUseBreakEven        = true;   // Pakai break-even
input double InpBE_TriggerATR       = 1.0;    // Break-even aktif saat profit >= x ATR
input double InpBE_TriggerTP        = 0.6;    // ...atau lebih awal: saat profit >= bagian ini dari jarak TP (0 = mati)
input double InpBE_LockATR          = 0.1;    // Kunci profit kecil (x ATR) dari harga entry
input bool   InpUseTrailing         = true;   // Pakai trailing stop (mode TP tetap; runner selalu trailing)
input double InpTrailStartATR       = 1.5;    // Mode TP tetap: mulai trailing saat profit >= x ATR
input double InpTrailDistATR        = 1.5;    // Mode TP tetap: jarak trailing (x ATR)

input group "=== Filter ==="
input double InpMaxSpreadATR        = 0.15;   // Spread maks (x ATR)
input ENUM_SGEA_SESSION InpSession  = SGEA_SES_LONDON_NY; // Jam entry
input int    InpTradeStartHour      = 1;      // Jam mulai entry bila InpSession = jam di bawah (jam server, 1 = 08:00 WIB)
input int    InpTradeEndHour        = 20;     // Jam selesai entry bila InpSession = jam di bawah (jam server, 20 = 03:00 WIB)
input bool   InpUseNewsFilter       = true;   // Hindari berita high-impact (kalender MT5, hanya live)
input int    InpNewsMinutesBefore   = 30;     // Menit sebelum berita
input int    InpNewsMinutesAfter    = 30;     // Menit sesudah berita
input bool   InpCloseBeforeWeekend  = true;   // Tutup posisi EA sebelum weekend
input int    InpFridayCloseHour     = 20;     // Jumat: tutup posisi & stop entry mulai jam ini (server)

input group "=== Lainnya ==="
input ulong  InpMagic               = 20261214; // Magic number (pembeda posisi EA vs manual)
input int    InpSlippagePoints      = 50;     // Slippage maks (point)
input bool   InpShowPanel           = true;   // Tampilkan panel info di chart
input bool   InpExportDashboard     = true;   // Kirim data ke dashboard web tiap detik (sgea_status.json)
input string InpBtTag               = "";     // Nama hasil backtest (diisi otomatis oleh: sgea backtest). Hanya dipakai di Strategy Tester

//==================================================================
// STATE
//==================================================================
CTrade        trade;
CPositionInfo posInfo;

int hTrendEMA = INVALID_HANDLE;
int hFastEMA  = INVALID_HANDLE;
int hSlowEMA  = INVALID_HANDLE;
int hRSI      = INVALID_HANDLE;
int hADX      = INVALID_HANDLE;
int hATR      = INVALID_HANDLE;
int hMomEMA   = INVALID_HANDLE;
int hMomRSI   = INVALID_HANDLE;
int hMomATR   = INVALID_HANDLE;

datetime gLastBarTime   = 0;
int      gSignalDir     = 0;     // +1 BUY, -1 SELL, 0 tidak ada sinyal
double   gSignalPrice   = 0.0;   // harga close candle sinyal
datetime gSignalBarTime = 0;
int      gSignalTries   = 0;
ENUM_TIMEFRAMES gSignalTF = PERIOD_M15; // TF candle tempat sinyal muncul (sinyal kedaluwarsa di candle berikutnya)
string   gSignalTag     = "";    // "MOM " untuk entry momentum, kosong untuk pullback
datetime gLastMomBar    = 0;
string   gPullNote      = "menunggu candle baru";
string   gMomNote       = "menunggu candle baru";

// Radar momentum: hasil pemeriksaan tiap candle momentum hari ini, ditampilkan di dashboard
#define MR_DATA    0
#define MR_NOBREAK 1
#define MR_EMA     2
#define MR_BODY    3
#define MR_SPIKE   4
#define MR_WICK    5
#define MR_RSI     6
#define MR_SIDE    7
#define MR_FAR     8
#define MR_VOL     9
#define MR_DIR     10
#define MR_TREND   11
#define MR_SIGNAL  12
#define MR_COUNT   13
string   gMRText[MR_COUNT] = {"data belum siap", "belum breakout", "lawan arah EMA tren", "badan candle kecil",
                              "spike terlalu panjang", "ekor candle panjang", "RSI di luar zona",
                              "masih di sisi lain EMA", "terlalu jauh dari EMA", "tanpa lonjakan volume",
                              "arah dimatikan", "tidak searah tren besar", "sinyal"};
int      gMRCount[MR_COUNT];
datetime gMRDay     = 0;
int      gMomReason = MR_DATA;

#define SCORE_MAX 11
string   gScoreNote = "menunggu candle baru";
int      gScoreVal  = 0;
int      gScoreNeed = 0;
datetime gStartTime = 0;

// Otak AI: 4 model tebakan beradu (lihat bagian OTAK AI)
#define AM            4       // jumlah model
#define PF            17      // jumlah fitur
#define PRED_WIN      6000    // tebakan uji terakhir per model yang dipakai menilai akurasi
#define PRED_WARM     1000    // tebakan awal (model masih kosong) tidak ikut dinilai
#define PRED_LR       0.003
#define PRED_L2       0.0001
#define AQ_MAX        64      // antrean tebakan yang menunggu hasil
#define AI_MIN_CONF_N 50      // mesin AI: minimal tebakan yakin yang sudah dinilai
int      gAH[AM]    = {1, 3, 12, 12};              // horizon tiap model (candle)
bool     gARace[AM] = {false, false, false, true}; // model balapan TP
string   gAName[AM];
double   gAW[AM * PF];
double   gAB[AM];
int      gATrained[AM];
double   gAP[AM];                                  // tebakan terbaru: peluang NAIK
uchar    gAHit[AM * PRED_WIN];
uchar    gAConf[AM * PRED_WIN];                    // keyakinan saat menebak (50-100%)
uchar    gABars[AM * PRED_WIN];                    // candle sampai hasilnya diketahui
int      gAN[AM];
int      gAPos[AM];
int      gSN[AM];
int      gSN500[AM];
int      gSConfN[AM];
double   gSAcc[AM];
double   gSAcc500[AM];
double   gSNeff[AM];
double   gSZ[AM];
double   gSConfAcc[AM];
bool     gSProven[AM];
int      gQN = 0;                                  // antrean tebakan yang menunggu hasil
int      gQm[AQ_MAX];
double   gQx[AQ_MAX * PF];
double   gQbase[AQ_MAX];
double   gQd[AQ_MAX];
double   gQflat[AQ_MAX];
double   gQp[AQ_MAX];
int      gQbars[AQ_MAX];
bool     gArenaReady  = false;
bool     gArenaHas    = false;
datetime gArenaBar    = 0;      // jam buka candle yang sedang ditebak
datetime gArenaLast   = 0;      // candle close terakhir yang sudah diproses
double   gArenaD      = 0.0;    // jarak balapan TP
int      gChamp       = -1;     // model juara (-1 = belum ada yang terbukti)
datetime gLastPredBar = 0;
string   gPredNote    = "menunggu data candle";
string   gAINote      = "menunggu model terbukti";

// Penjaga entry
#define GUARD_OK         0
#define GUARD_WICK       1
#define GUARD_TOP        2
#define GUARD_SPIKE      3
#define GUARD_WICK_BARS  3   // candle TF sinyal yang dicek ekornya (+ candle berjalan)
#define GUARD_RANGE_BARS 8   // candle TF sinyal untuk range pucuk/dasar (+ candle berjalan)
int      gGuardCnt[4];
datetime gGuardDay    = 0;
datetime gGuardSigBar = 0;
int      gGuardSigDir = 0;
string   gGuardSigTag = "";
string   gGuardLast   = "";
datetime gGuardLastAt = 0;

// Belajar: statistik hasil trade per kondisi (dihitung ulang dari histori akun)
#define LEARN_ENG   5     // mesin entry: Skor, Momentum, Pullback, AI, Range
#define LEARN_CTX   22
#define LEARN_SES   15    // indeks konteks sesi pertama (4 sesi)
#define LEARN_TRD   19    // indeks konteks tren pertama (3 kondisi)
#define LEARN_BLK   15    // konteks 0-14 (mesin & mesin+arah) yang boleh diblok
#define LEARN_PRIOR 5.0   // trade "netral" bayangan, agar hasil dari sedikit trade tidak terlalu dipercaya
string   gLCName[LEARN_CTX] = {"Skor", "Momentum", "Pullback", "AI", "Range",
                               "Skor BUY", "Skor SELL", "Momentum BUY", "Momentum SELL", "Pullback BUY", "Pullback SELL",
                               "AI BUY", "AI SELL", "Range BUY", "Range SELL",
                               "Sesi Asia", "Sesi London", "Sesi New York", "Sesi malam",
                               "Searah tren", "Lawan tren", "Tren datar"};
int      gLCN[LEARN_CTX];
int      gLCWin[LEARN_CTX];
double   gLCSumR[LEARN_CTX];
int      gLBN[LEARN_CTX];      // trade sejak "mulai baru" (dipakai untuk keputusan blok)
double   gLBSumR[LEARN_CTX];
datetime gLCFrom[LEARN_CTX];   // trade sebelum waktu ini tidak dihitung untuk blok (setelah diberi kesempatan lagi)
double   gLPN[LEARN_CTX];      // hasil bayangan mesin yang diblok (bobot menyusut, ~20 hasil terakhir)
double   gLPSum[LEARN_CTX];
int      gLearnTrades = 0;
int      gLearnDeals  = -1;
datetime gLearnAt     = 0;
int      gScoreAdj    = 0;
string   gLearnNote   = "";
string   gBlockLast   = "";    // sinyal terakhir yang diblok belajar
datetime gBlockLastAt = 0;
string   gUnblockLast = "";    // mesin terakhir yang diberi kesempatan lagi

// Trade bayangan: dicatat seperti entry sungguhan tanpa order. Hasil: +1R bila harga lebih dulu
// menyentuh target 1R, -1R bila lebih dulu menyentuh SL, atau hasil saat waktu habis.
#define PAPER_MAX    8
#define PAPER_MIN_N  10.0  // minimal hasil bayangan (berbobot) sebelum mesin yang diblok boleh aktif lagi
#define PAPER_GOOD_R 0.10  // rata-rata hasil bayangan minimal untuk aktif lagi
#define PAPER_DECAY  0.95
#define PAPER_SRC_LEARN 0
#define PAPER_SRC_RANGE 1
int      gPN = 0;
int      gPSrc[PAPER_MAX];
int      gPDir[PAPER_MAX];
int      gPC1[PAPER_MAX];
int      gPC2[PAPER_MAX];
double   gPEntry[PAPER_MAX];
double   gPR[PAPER_MAX];
datetime gPTime[PAPER_MAX];

// Runner: jarak SL awal (1R) dan lot awal tiap posisi, dibaca dari histori order pembukanya
#define RUN_CACHE 16
ulong    gRunTicket[RUN_CACHE];
double   gRunR[RUN_CACHE];
double   gRunVol0[RUN_CACHE];
int      gRunN    = 0;
int      gRunNext = 0;

// Tren besar (dihitung dari candle TF tren yang sudah close)
int      gTrendDir   = 0;      // +1 naik, -1 turun, 0 datar
bool     gTrendReady = false;

// Mesin breakout range Asia
#define RANGE_PROVE_N   30     // minimal hasil (histori + live) sebelum mesin dianggap terbukti
#define RANGE_PROVE_R   0.10   // rata-rata hasil minimal (R)
#define RANGE_PROVE_T   2.0    // bukti statistik minimal (t)
#define RANGE_RECENT    20
#define RG_WAIT   0            // menunggu range Asia selesai
#define RG_ARMED  1            // range siap, menunggu breakout
#define RG_FIRED  2            // breakout terjadi hari ini
#define RG_DONE   3            // selesai / tidak valid hari ini
datetime gRgDay       = 0;     // jam server 00:00 GMT hari yang dipantau
double   gRgHigh      = 0.0;
double   gRgLow       = 0.0;
double   gRgUp        = 0.0;   // level Buy Stop virtual (high + buffer)
double   gRgDn        = 0.0;   // level Sell Stop virtual (low - buffer)
int      gRgState     = RG_WAIT;
int      gRgDir       = 0;
string   gRgNote      = "menunggu data";
int      gRgN         = 0;
int      gRgWin       = 0;
double   gRgSum       = 0.0;
double   gRgSq        = 0.0;
int      gRgHistN     = 0;     // berapa hasil berasal dari uji histori
double   gRgRecent[RANGE_RECENT];
datetime gRgRecentT[RANGE_RECENT];
int      gRgRecentN   = 0;
bool     gRgBackfilled = false;
int      gRgFillTries = 0;
datetime gRgFillAt    = 0;
string   gRgFillNote  = "";

string   gStatus    = "Menunggu candle baru...";
string   gTrendText = "-";
string   gNewsText  = "-";
bool     gHalted    = false;
string   gPeakKey   = "";
string   gLockKey   = "";   // kunci agar EA tidak berjalan ganda di simbol yang sama
string   gBeatKey   = "";
double   gInstanceId = 0.0;

datetime gNewsTimes[];
string   gNewsNames[];
datetime gNewsRefreshed = 0;
datetime gLastPanel     = 0;

// Hasil cek sebelum entry
#define GATE_OK     0
#define GATE_RETRY  1   // kondisi sementara (spread), coba lagi di tick berikutnya
#define GATE_BLOCK  2   // kondisi tetap, sinyal candle ini dibuang

// Deklarasi fungsi yang dipakai sebelum definisinya
int    SessionIdx(const datetime serverTime);
string MinutesText(const int minutes);

//==================================================================
// HELPER
//==================================================================
bool IsTester() { return (MQLInfoInteger(MQL_TESTER) != 0); }

string DirName(const int dir) { return (dir > 0) ? "BUY" : "SELL"; }

// Selisih jam server terhadap GMT (detik), dibulatkan ke 15 menit
long GmtOffset()
{
   long off = (long)TimeTradeServer() - (long)TimeGMT();
   return (long)MathRound(off / 900.0) * 900;
}

bool DirAllowed(const int dir)
{
   if(InpDirection == SGEA_DIR_BUY)
      return dir > 0;
   if(InpDirection == SGEA_DIR_SELL)
      return dir < 0;
   return true;
}

string DirModeText()
{
   if(InpDirection == SGEA_DIR_BUY)
      return "hanya BUY";
   if(InpDirection == SGEA_DIR_SELL)
      return "hanya SELL";
   return "BUY & SELL";
}

string TfName(const ENUM_TIMEFRAMES tf)
{
   ENUM_TIMEFRAMES t = (tf == PERIOD_CURRENT) ? (ENUM_TIMEFRAMES)Period() : tf;
   return StringSubstr(EnumToString(t), 7); // buang awalan "PERIOD_"
}

double NormalizePrice(const double price)
{
   double tickSize = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(tickSize <= 0.0)
      tickSize = _Point;
   return NormalizeDouble(MathRound(price / tickSize) * tickSize, _Digits);
}

int VolumeDigits(const double step)
{
   if(step >= 1.0)
      return 0;
   return (int)MathCeil(-MathLog10(step) - 1e-9);
}

// Jarak minimum SL/TP dari harga sesuai aturan broker (stops level & freeze level)
double MinStopDistance()
{
   double stops  = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL);
   double freeze = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL);
   return MathMax(stops, freeze) * _Point + 2.0 * _Point;
}

// Jarak SL dan TP dari harga entry, dalam harga (mis. 4.0 = $4 per ons emas)
// TP = kelipatan ATR, dijepit ke rentang InpTPMinPrice..InpTPMaxPrice
double TPDistance(const double atr)
{
   if(InpTakeProfitATR <= 0.0)
      return 0.0;
   double d = InpTakeProfitATR * atr;
   if(InpTPMinPrice > 0.0)
      d = MathMax(d, InpTPMinPrice);
   if(InpTPMaxPrice > 0.0)
      d = MathMin(d, InpTPMaxPrice);
   return d;
}

// SL sama jauh dengan TP (1:1) bila InpSLEqualTP, selain itu kelipatan ATR
double SLDistance(const double atr)
{
   if(InpSLEqualTP)
   {
      double tp = TPDistance(atr);
      if(tp > 0.0)
         return tp;
   }
   return InpStopLossATR * atr;
}

double MaxSpread(const double atr)
{
   double m  = InpMaxSpreadATR * atr;
   double tp = TPDistance(atr);
   if(tp > 0.0)
      m = MathMin(m, SPREAD_MAX_TP * tp);
   return m;
}

double MaxChase(const double atr)
{
   double m  = InpMaxChaseATR * atr;
   double tp = TPDistance(atr);
   if(tp > 0.0)
      m = MathMin(m, CHASE_MAX_TP * tp);
   return m;
}

double GetBuffer(const int handle, const int buffer, const int shift)
{
   double v[];
   if(CopyBuffer(handle, buffer, shift, 1, v) != 1)
      return EMPTY_VALUE;
   return v[0];
}

// ATR dari candle terakhir yang sudah close
double GetATR()
{
   double a = GetBuffer(hATR, 0, 1);
   return (a == EMPTY_VALUE) ? 0.0 : a;
}

bool IsMine()
{
   return (posInfo.Symbol() == _Symbol && (ulong)posInfo.Magic() == InpMagic);
}

int CountMyPositions()
{
   int n = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
      if(posInfo.SelectByIndex(i) && IsMine())
         n++;
   return n;
}

double MyFloatingPnL()
{
   double pnl = 0.0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
      if(posInfo.SelectByIndex(i) && IsMine())
         pnl += posInfo.Profit() + posInfo.Swap();
   return pnl;
}

datetime DayStart(const datetime t)
{
   MqlDateTime dt;
   TimeToStruct(t, dt);
   dt.hour = 0;
   dt.min  = 0;
   dt.sec  = 0;
   return StructToTime(dt);
}

double DealNet(const ulong ticket)
{
   return HistoryDealGetDouble(ticket, DEAL_PROFIT)
        + HistoryDealGetDouble(ticket, DEAL_SWAP)
        + HistoryDealGetDouble(ticket, DEAL_COMMISSION)
        + HistoryDealGetDouble(ticket, DEAL_FEE);
}

bool IsMyDeal(const ulong ticket)
{
   return ((ulong)HistoryDealGetInteger(ticket, DEAL_MAGIC) == InpMagic
           && HistoryDealGetString(ticket, DEAL_SYMBOL) == _Symbol);
}

// Mesin entry dari komentar order ("SGEA SKOR BUY" -> "Skor")
string TagFromComment(const string c)
{
   if(StringFind(c, "SGEA AI ") >= 0)
      return "AI";
   if(StringFind(c, "SGEA RNG ") >= 0)
      return "Range";
   if(StringFind(c, "SKOR") >= 0)
      return "Skor";
   if(StringFind(c, "MOM") >= 0)
      return "Momentum";
   if(StringFind(c, "SGEA") >= 0)
      return "Pullback";
   return "";
}

// Alasan posisi ditutup, dibaca dari deal penutupnya
string CloseReason(const ulong ticket, const double net, const long heldSec)
{
   ENUM_DEAL_REASON r = (ENUM_DEAL_REASON)HistoryDealGetInteger(ticket, DEAL_REASON);
   if(r == DEAL_REASON_TP)
      return "TP";
   if(r == DEAL_REASON_SL)
   {
      if(net < 0.0)
         return "SL";
      return (InpExitMode == SGEA_EXIT_RUNNER) ? "Kunci profit" : "BE";
   }
   if(r == DEAL_REASON_SO)
      return "Stop out";
   if(r == DEAL_REASON_EXPERT)
   {
      MqlDateTime dt;
      TimeToStruct((datetime)HistoryDealGetInteger(ticket, DEAL_TIME), dt);
      if(InpCloseBeforeWeekend && ((dt.day_of_week == 5 && dt.hour >= InpFridayCloseHour) || dt.day_of_week == 6))
         return "Tutup weekend";
      return (InpMaxHoldMinutes > 0 && heldSec >= (long)InpMaxHoldMinutes * 60 - 30) ? "Waktu habis" : "Ditutup bot";
   }
   if(r == DEAL_REASON_CLIENT || r == DEAL_REASON_MOBILE || r == DEAL_REASON_WEB)
      return "Manual";
   return "Lainnya";
}

// P/L yang sudah terealisasi hari ini + jumlah entry hari ini (khusus EA ini)
void GetTodayStats(double &closedPnL, int &entries)
{
   closedPnL = 0.0;
   entries   = 0;
   datetime now = TimeCurrent();
   if(!HistorySelect(DayStart(now), now + 60))
      return;
   int total = HistoryDealsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0 || !IsMyDeal(ticket))
         continue;
      closedPnL += DealNet(ticket);
      if((ENUM_DEAL_ENTRY)HistoryDealGetInteger(ticket, DEAL_ENTRY) == DEAL_ENTRY_IN)
         entries++;
   }
}

// Hitung berapa kali rugi beruntun (dari posisi terakhir ke belakang). Hasil dijumlah per
// posisi, karena runner bisa menutup satu posisi dalam beberapa deal (sebagian + sisa).
int ConsecutiveLosses(datetime &lastLossTime)
{
   lastLossTime = 0;
   datetime now = TimeCurrent();
   if(!HistorySelect(now - 30 * 86400, now + 60))
      return 0;
   long     pid[];
   double   net[];
   datetime last[];
   int      np = 0;
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0 || !IsMyDeal(ticket))
         continue;
      ENUM_DEAL_ENTRY entry = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(ticket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_OUT_BY && entry != DEAL_ENTRY_INOUT)
         continue;
      long p  = HistoryDealGetInteger(ticket, DEAL_POSITION_ID);
      int  ix = -1;
      for(int q = np - 1; q >= 0 && q >= np - 8; q--) // deal satu posisi biasanya berdekatan
      {
         if(pid[q] == p)
         {
            ix = q;
            break;
         }
      }
      if(ix < 0)
      {
         if(np >= 64)
            break; // cukup: rugi beruntun lebih dari ini tidak mungkin terjadi dengan jeda aktif
         ArrayResize(pid, np + 1, 16);
         ArrayResize(net, np + 1, 16);
         ArrayResize(last, np + 1, 16);
         pid[np]  = p;
         net[np]  = 0.0;
         last[np] = (datetime)HistoryDealGetInteger(ticket, DEAL_TIME);
         ix = np++;
      }
      net[ix] += DealNet(ticket);
   }
   int count = 0;
   for(int k = 0; k < np; k++) // urutan: posisi yang terakhir ditutup lebih dulu
   {
      if(net[k] >= 0.0)
         break;
      if(count == 0)
         lastLossTime = last[k];
      count++;
   }
   return count;
}

// Jam entry: London + New York (07-17 GMT), 24 jam, atau jam server pilihan sendiri
bool InSession()
{
   if(InpSession == SGEA_SES_ALL)
      return true;
   if(InpSession == SGEA_SES_LONDON_NY)
   {
      int s = SessionIdx(TimeCurrent());
      return (s == 1 || s == 2);
   }
   if(InpTradeStartHour == InpTradeEndHour)
      return true;
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   if(InpTradeStartHour < InpTradeEndHour)
      return (dt.hour >= InpTradeStartHour && dt.hour < InpTradeEndHour);
   return (dt.hour >= InpTradeStartHour || dt.hour < InpTradeEndHour); // sesi melewati tengah malam
}

string SessionText()
{
   if(InpSession == SGEA_SES_ALL)
      return "24 jam";
   if(InpSession == SGEA_SES_LONDON_NY)
      return "London + New York (07:00-17:00 GMT = 14:00-24:00 WIB)";
   return StringFormat("%02d:00-%02d:00 jam server", InpTradeStartHour, InpTradeEndHour);
}

// Jam server saat 00:00 GMT di hari yang memuat waktu server t
datetime GmtDayStart(const datetime t)
{
   long off = GmtOffset();
   long g   = (long)t - off;
   long d   = g - ((g % 86400) + 86400) % 86400;
   return (datetime)(d + off);
}

// Tren besar dari candle TF tren yang sudah close: di atas EMA dan EMA menanjak = NAIK
int UpdateTrend()
{
   double ema   = GetBuffer(hTrendEMA, 0, 1);
   double prev  = GetBuffer(hTrendEMA, 0, 3);
   double close = iClose(_Symbol, InpTrendTF, 1);
   if(ema == EMPTY_VALUE || prev == EMPTY_VALUE || close <= 0.0)
      return gTrendDir; // data belum siap: pakai nilai terakhir
   if(close > ema && ema > prev)
      gTrendDir = 1;
   else if(close < ema && ema < prev)
      gTrendDir = -1;
   else
      gTrendDir = 0;
   gTrendText  = (gTrendDir > 0) ? "NAIK" : ((gTrendDir < 0) ? "TURUN" : "SIDEWAYS");
   gTrendReady = true;
   return gTrendDir;
}

// Aturan tren besar untuk mesin selain Pullback (Pullback sendiri selalu wajib searah tren)
bool TrendRuleAllows(const int rule, const int trendDir, const bool ready, const int dir, string &why)
{
   why = "";
   if(rule == SGEA_TREND_PULLBACK)
      return true;
   if(!ready)
   {
      why = "data tren " + TfName(InpTrendTF) + " belum siap";
      return false;
   }
   if(trendDir == dir)
      return true;
   if(trendDir == 0)
   {
      if(rule == SGEA_TREND_NOCOUNTER)
         return true;
      why = "tren " + TfName(InpTrendTF) + " datar (sideways)";
      return false;
   }
   why = "melawan tren " + TfName(InpTrendTF) + " (" + ((trendDir > 0) ? "NAIK" : "TURUN") + ")";
   return false;
}

bool TrendAllows(const int dir, string &why)
{
   return TrendRuleAllows(InpTrendRule, gTrendDir, gTrendReady, dir, why);
}

string TrendRuleText()
{
   if(InpTrendRule == SGEA_TREND_ALL)
      return "semua mesin wajib searah tren " + TfName(InpTrendTF);
   if(InpTrendRule == SGEA_TREND_NOCOUNTER)
      return "dilarang melawan tren " + TfName(InpTrendTF) + ", boleh saat datar";
   return "hanya Pullback wajib searah tren " + TfName(InpTrendTF);
}

bool IsWeekendWindow()
{
   if(!InpCloseBeforeWeekend)
      return false;
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   return ((dt.day_of_week == 5 && dt.hour >= InpFridayCloseHour) || dt.day_of_week == 6);
}

//==================================================================
// FILTER BERITA (kalender ekonomi bawaan MT5)
//==================================================================
void RefreshNews()
{
   datetime now = TimeTradeServer();
   gNewsRefreshed = now;
   ArrayResize(gNewsTimes, 0);
   ArrayResize(gNewsNames, 0);

   string currencies[2];
   currencies[0] = SymbolInfoString(_Symbol, SYMBOL_CURRENCY_PROFIT); // XAUUSD -> USD
   currencies[1] = SymbolInfoString(_Symbol, SYMBOL_CURRENCY_BASE);   // XAUUSD -> XAU (biasanya tidak ada di kalender)

   datetime from = now - (InpNewsMinutesAfter + 60) * 60;
   datetime to   = now + 24 * 3600;

   for(int c = 0; c < 2; c++)
   {
      if(currencies[c] == "" || (c == 1 && currencies[1] == currencies[0]))
         continue;
      MqlCalendarValue values[];
      if(!CalendarValueHistory(values, from, to, NULL, currencies[c]))
         continue;
      int total = ArraySize(values);
      for(int i = 0; i < total; i++)
      {
         MqlCalendarEvent ev;
         if(!CalendarEventById(values[i].event_id, ev))
            continue;
         if(ev.importance != CALENDAR_IMPORTANCE_HIGH)
            continue;
         int n = ArraySize(gNewsTimes);
         ArrayResize(gNewsTimes, n + 1);
         ArrayResize(gNewsNames, n + 1);
         gNewsTimes[n] = values[i].time;
         gNewsNames[n] = currencies[c] + " " + ev.name;
      }
   }
}

bool IsNewsBlackout(string &info)
{
   info = "";
   if(!InpUseNewsFilter)
   {
      gNewsText = "filter mati";
      return false;
   }
   if(IsTester())
   {
      gNewsText = "kalender tidak tersedia di Strategy Tester";
      return false;
   }
   datetime now = TimeTradeServer();
   if(gNewsRefreshed == 0 || now - gNewsRefreshed >= 600) // perbarui tiap 10 menit
      RefreshNews();

   datetime nextTime = 0;
   string   nextName = "";
   int total = ArraySize(gNewsTimes);
   for(int i = 0; i < total; i++)
   {
      datetime t = gNewsTimes[i];
      if(now >= t - InpNewsMinutesBefore * 60 && now <= t + InpNewsMinutesAfter * 60)
      {
         info = "berita " + gNewsNames[i] + " jam " + TimeToString(t, TIME_MINUTES);
         gNewsText = "JEDA - " + info;
         return true;
      }
      if(t > now && (nextTime == 0 || t < nextTime))
      {
         nextTime = t;
         nextName = gNewsNames[i];
      }
   }
   gNewsText = (nextTime > 0)
             ? ("berikutnya " + nextName + " " + TimeToString(nextTime, TIME_DATE | TIME_MINUTES))
             : "tidak ada berita besar 24 jam ke depan";
   return false;
}

//==================================================================
// KILL-SWITCH DRAWDOWN
//==================================================================
void CloseAllMyPositions(const string why)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i) || !IsMine())
         continue;
      ulong ticket = posInfo.Ticket();
      if(trade.PositionClose(ticket))
         PrintFormat("Posisi #%I64u ditutup (%s)", ticket, why);
      else
         PrintFormat("Gagal menutup #%I64u: %s", ticket, trade.ResultRetcodeDescription());
   }
}

void UpdateKillSwitch()
{
   if(InpMaxDrawdownPct <= 0.0)
      return;
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double peak   = GlobalVariableCheck(gPeakKey) ? GlobalVariableGet(gPeakKey) : 0.0;
   if(equity > peak)
   {
      peak = equity;
      GlobalVariableSet(gPeakKey, peak);
   }
   if(!gHalted && peak > 0.0 && equity <= peak * (1.0 - InpMaxDrawdownPct / 100.0))
   {
      gHalted = true;
      PrintFormat("KILL-SWITCH: equity %.2f turun %.1f%% dari puncak %.2f. EA berhenti membuka posisi.",
                  equity, (1.0 - equity / peak) * 100.0, peak);
      CloseAllMyPositions("kill-switch drawdown");
   }
}

//==================================================================
// SINYAL
//==================================================================
// Mengembalikan +1 (BUY), -1 (SELL) atau 0. Hanya memakai candle yang sudah close.
int ComputeSignal(const double atr, double &refPrice, string &note)
{
   refPrice = 0.0;

   double fastNow    = GetBuffer(hFastEMA, 0, 1);
   double fastPrev   = GetBuffer(hFastEMA, 0, 3);
   double slowNow    = GetBuffer(hSlowEMA, 0, 1);
   double rsi        = GetBuffer(hRSI, 0, 1);
   double adx        = GetBuffer(hADX, 0, 1); // MAIN_LINE
   double plusDI     = GetBuffer(hADX, 1, 1); // PLUSDI_LINE
   double minusDI    = GetBuffer(hADX, 2, 1); // MINUSDI_LINE

   UpdateTrend();
   if(!gTrendReady ||
      fastNow == EMPTY_VALUE || fastPrev == EMPTY_VALUE || slowNow == EMPTY_VALUE ||
      rsi == EMPTY_VALUE || adx == EMPTY_VALUE || plusDI == EMPTY_VALUE || minusDI == EMPTY_VALUE)
   {
      note = "Data indikator belum siap";
      return 0;
   }

   MqlRates bar[];
   if(CopyRates(_Symbol, InpSignalTF, 1, 1, bar) != 1)
   {
      note = "Data candle belum siap";
      return 0;
   }
   double o = bar[0].open, h = bar[0].high, l = bar[0].low, c = bar[0].close;

   bool trendUp   = (gTrendDir > 0);
   bool trendDown = (gTrendDir < 0);

   if(!trendUp && !trendDown)
   {
      note = "Tren " + TfName(InpTrendTF) + " tidak jelas (sideways), tidak trading";
      return 0;
   }
   if(adx < InpADXMin)
   {
      note = StringFormat("ADX %.1f < %.1f: tren lemah, menunggu", adx, InpADXMin);
      return 0;
   }

   if(trendUp)
   {
      bool aligned  = (fastNow > slowNow && fastNow > fastPrev && plusDI > minusDI);
      bool pullback = (l <= fastNow + InpPullbackATR * atr);
      bool rejected = (c > fastNow && c > o);
      bool notFar   = ((c - fastNow) <= InpMaxExtensionATR * atr);
      bool rsiOk    = (rsi >= InpRSIBuyMin && rsi <= InpRSIBuyMax);
      if(aligned && pullback && rejected && notFar && rsiOk)
      {
         refPrice = c;
         note = "Sinyal BUY: pullback ke EMA di tren naik";
         return 1;
      }
      note = "Tren naik, menunggu pullback + candle pantulan";
      return 0;
   }

   // trendDown
   bool aligned  = (fastNow < slowNow && fastNow < fastPrev && minusDI > plusDI);
   bool pullback = (h >= fastNow - InpPullbackATR * atr);
   bool rejected = (c < fastNow && c < o);
   bool notFar   = ((fastNow - c) <= InpMaxExtensionATR * atr);
   bool rsiOk    = (rsi >= InpRSISellMin && rsi <= InpRSISellMax);
   if(aligned && pullback && rejected && notFar && rsiOk)
   {
      refPrice = c;
      note = "Sinyal SELL: pullback ke EMA di tren turun";
      return -1;
   }
   note = "Tren turun, menunggu pullback + candle pantulan";
   return 0;
}

// Momentum: candle TF momentum yang baru close menembus high/low N candle sebelumnya,
// berbadan besar, ditutup dekat ujungnya, dengan lonjakan tick volume, searah EMA TF sinyal.
int ComputeMomentumSignal(double &refPrice, string &note)
{
   refPrice = 0.0;

   double fastNow = GetBuffer(hFastEMA, 0, 1);
   double slowNow = GetBuffer(hSlowEMA, 0, 1);
   double ema     = GetBuffer(hMomEMA, 0, 1);
   double rsi     = GetBuffer(hMomRSI, 0, 1);
   double atrM    = GetBuffer(hMomATR, 0, 1);
   if(fastNow == EMPTY_VALUE || slowNow == EMPTY_VALUE || ema == EMPTY_VALUE ||
      rsi == EMPTY_VALUE || atrM == EMPTY_VALUE || atrM <= 0.0)
   {
      note = "data belum siap";
      gMomReason = MR_DATA;
      return 0;
   }

   int n = InpMomLookback;
   MqlRates r[];
   ArraySetAsSeries(r, true);
   if(CopyRates(_Symbol, InpMomTF, 1, n + 1, r) != n + 1)
   {
      note = "data candle belum siap";
      gMomReason = MR_DATA;
      return 0;
   }
   double o = r[0].open, h = r[0].high, l = r[0].low, c = r[0].close;
   double hh = r[1].high, ll = r[1].low;
   for(int k = 2; k <= n; k++)
   {
      hh = MathMax(hh, r[k].high);
      ll = MathMin(ll, r[k].low);
   }
   double rng = h - l;

   int dir = 0;
   if(c > hh && c > o)
      dir = 1;
   else if(c < ll && c < o)
      dir = -1;
   if(dir == 0)
   {
      note = "belum ada breakout";
      gMomReason = MR_NOBREAK;
      return 0;
   }
   string side = DirName(dir);

   if((dir > 0) ? (fastNow <= slowNow) : (fastNow >= slowNow))
   {
      note = "breakout " + side + " melawan arah EMA " + TfName(InpSignalTF) + ", dilewati";
      gMomReason = MR_EMA;
      return 0;
   }
   if(MathAbs(c - o) < InpMomBodyATR * atrM)
   {
      note = "breakout " + side + " lemah (badan candle kecil)";
      gMomReason = MR_BODY;
      return 0;
   }
   if(rng > InpMomMaxRangeATR * atrM)
   {
      note = "candle " + side + " terlalu panjang (spike), dilewati";
      gMomReason = MR_SPIKE;
      return 0;
   }
   if(rng > 0.0 && ((dir > 0) ? (h - c) : (c - l)) > 0.35 * rng)
   {
      note = "breakout " + side + " ditolak (ekor candle panjang)";
      gMomReason = MR_WICK;
      return 0;
   }
   if((dir > 0) ? (rsi < 55.0 || rsi > InpMomRSIBuyMax) : (rsi > 45.0 || rsi < InpMomRSISellMin))
   {
      note = StringFormat("RSI %.0f di luar zona momentum %s", rsi, side);
      gMomReason = MR_RSI;
      return 0;
   }
   double ext = (dir > 0) ? (c - ema) : (ema - c);
   if(ext < 0.0)
   {
      note = "breakout " + side + " masih di sisi lain EMA";
      gMomReason = MR_SIDE;
      return 0;
   }
   if(ext > InpMomMaxExtATR * atrM)
   {
      note = "harga terlalu jauh dari EMA, rawan balik";
      gMomReason = MR_FAR;
      return 0;
   }
   if(InpMomVolMult > 0.0)
   {
      long v[];
      ArraySetAsSeries(v, true);
      if(CopyTickVolume(_Symbol, InpMomTF, 1, 21, v) == 21)
      {
         double avg = 0.0;
         for(int k = 1; k <= 20; k++)
            avg += (double)v[k];
         avg /= 20.0;
         if(avg > 0.0 && (double)v[0] < InpMomVolMult * avg)
         {
            note = "breakout " + side + " tanpa lonjakan volume";
            gMomReason = MR_VOL;
            return 0;
         }
      }
   }

   refPrice = c;
   note = "Sinyal " + side + " momentum: breakout " + TfName(InpMomTF) + " + lonjakan volume";
   gMomReason = MR_SIGNAL;
   return dir;
}

void RadarAdd(const int reason)
{
   datetime day = DayStart(TimeCurrent());
   if(day != gMRDay)
   {
      ArrayInitialize(gMRCount, 0);
      gMRDay = day;
   }
   if(reason >= 0 && reason < MR_COUNT)
      gMRCount[reason]++;
}

// Waktu entry EA terakhir (dari histori), untuk menurunkan ambang skor bila lama tanpa entry
datetime LastEntryTime()
{
   datetime now = TimeCurrent();
   if(!HistorySelect(now - 7 * 86400, now + 60))
      return 0;
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong t = HistoryDealGetTicket(i);
      if(t == 0 || !IsMyDeal(t))
         continue;
      if((ENUM_DEAL_ENTRY)HistoryDealGetInteger(t, DEAL_ENTRY) == DEAL_ENTRY_IN)
         return (datetime)HistoryDealGetInteger(t, DEAL_TIME);
   }
   return 0;
}

int ScoreNeed()
{
   int need = InpScoreEntry;
   if(InpScoreIdleMinutes > 0)
   {
      datetime last = LastEntryTime();
      datetime ref  = (last > 0) ? last : gStartTime;
      if((long)TimeCurrent() - (long)ref >= (long)InpScoreIdleMinutes * 60)
         need = InpScoreIdle;
   }
   // Hasil belajar: mesin Skor yang sering rugi jadi lebih pilih-pilih, yang terbukti bagus sedikit dilonggarkan
   if(gScoreAdj != 0)
      need = (int)MathMax(InpScoreIdle, MathMin(SCORE_MAX, need + gScoreAdj));
   return need;
}

// Skor candle: membaca 4 candle terakhir di TF momentum dan menjumlahkan faktor yang
// mendukung BUY (+) atau SELL (-). Entry bila |skor| >= ambang dan searah EMA TF sinyal.
int ComputeScoreSignal(const int need, double &refPrice, int &score, string &note)
{
   refPrice = 0.0;
   score    = 0;
   double fast = GetBuffer(hFastEMA, 0, 1);
   double slow = GetBuffer(hSlowEMA, 0, 1);
   double ema  = GetBuffer(hMomEMA, 0, 1);
   double ema3 = GetBuffer(hMomEMA, 0, 4);
   double rsi  = GetBuffer(hMomRSI, 0, 1);
   double atrM = GetBuffer(hMomATR, 0, 1);
   if(fast == EMPTY_VALUE || slow == EMPTY_VALUE || ema == EMPTY_VALUE || ema3 == EMPTY_VALUE ||
      rsi == EMPTY_VALUE || atrM == EMPTY_VALUE || atrM <= 0.0)
   {
      note = "data belum siap";
      return 0;
   }
   MqlRates r[];
   ArraySetAsSeries(r, true);
   if(CopyRates(_Symbol, InpMomTF, 1, 4, r) != 4)
   {
      note = "data candle belum siap";
      return 0;
   }
   double o = r[0].open, h = r[0].high, l = r[0].low, c = r[0].close;
   double rng = h - l, body = MathAbs(c - o);

   int    sc = 0;
   string up = "", dn = ""; // faktor pendukung BUY / SELL

   // 1. Arah EMA TF sinyal (bobot 2)
   if(fast > slow)      { sc += 2; up += ", EMA " + TfName(InpSignalTF) + " naik"; }
   else if(fast < slow) { sc -= 2; dn += ", EMA " + TfName(InpSignalTF) + " turun"; }
   // 2. Tren besar (dihitung modul pullback)
   if(gTrendText == "NAIK")       { sc++; up += ", tren " + TfName(InpTrendTF) + " naik"; }
   else if(gTrendText == "TURUN") { sc--; dn += ", tren " + TfName(InpTrendTF) + " turun"; }
   // 3. Harga terhadap EMA21
   if(c > ema)      { sc++; up += ", di atas EMA"; }
   else if(c < ema) { sc--; dn += ", di bawah EMA"; }
   // 4. Kemiringan EMA21 (3 candle)
   if(ema - ema3 > 0.1 * atrM)      { sc++; up += ", EMA menanjak"; }
   else if(ema3 - ema > 0.1 * atrM) { sc--; dn += ", EMA menurun"; }
   // 5. Struktur harga dibanding 2 candle sebelumnya
   if(h > r[2].high && l > r[2].low)      { sc++; up += ", higher high"; }
   else if(h < r[2].high && l < r[2].low) { sc--; dn += ", lower low"; }
   // 6. Candle terakhir kuat dan ditutup dekat ujungnya
   if(rng > 0.0 && body >= 0.3 * atrM)
   {
      if(c > o && (h - c) <= rng / 3.0)      { sc++; up += ", candle bullish kuat"; }
      else if(c < o && (c - l) <= rng / 3.0) { sc--; dn += ", candle bearish kuat"; }
   }
   // 7. Pola candle: engulfing atau pin bar
   double po = r[1].open, pc = r[1].close;
   double lowWick = MathMin(o, c) - l, upWick = h - MathMax(o, c);
   bool bullPat = (pc < po && c > o && c >= po && o <= pc) ||
                  (rng > 0.0 && lowWick >= 2.0 * body && lowWick >= 0.5 * rng);
   bool bearPat = (pc > po && c < o && c <= po && o >= pc) ||
                  (rng > 0.0 && upWick >= 2.0 * body && upWick >= 0.5 * rng);
   if(bullPat && !bearPat)      { sc++; up += ", pola pantulan naik"; }
   else if(bearPat && !bullPat) { sc--; dn += ", pola pantulan turun"; }
   // 8. Momentum 3 candle
   double mom = c - r[3].close;
   if(mom >= 0.5 * atrM)       { sc++; up += ", momentum naik"; }
   else if(mom <= -0.5 * atrM) { sc--; dn += ", momentum turun"; }
   // 9. RSI
   if(rsi > 55.0)      { sc++; up += ", RSI kuat"; }
   else if(rsi < 45.0) { sc--; dn += ", RSI lemah"; }
   // 10. Lonjakan volume searah candle terakhir
   long v[];
   ArraySetAsSeries(v, true);
   if(CopyTickVolume(_Symbol, InpMomTF, 1, 21, v) == 21)
   {
      double avg = 0.0;
      for(int k = 1; k <= 20; k++)
         avg += (double)v[k];
      avg /= 20.0;
      if(avg > 0.0 && (double)v[0] >= 1.1 * avg)
      {
         if(c > o)      { sc++; up += ", volume beli"; }
         else if(c < o) { sc--; dn += ", volume jual"; }
      }
   }

   score = sc;
   int    asc  = (sc < 0) ? -sc : sc;
   int    dir  = (sc > 0) ? 1 : ((sc < 0) ? -1 : 0);
   string side = (dir > 0) ? "BUY" : ((dir < 0) ? "SELL" : "netral");
   note = StringFormat("%s %d/%d (perlu %d)", side, asc, SCORE_MAX, need);
   if(dir == 0 || asc < need)
      return 0;

   // Veto: jangan melawan EMA tren, jangan kejar harga yang sudah jenuh atau spike
   if((dir > 0) ? (fast <= slow) : (fast >= slow))
   {
      note += ", lawan arah EMA " + TfName(InpSignalTF);
      return 0;
   }
   if((dir > 0) ? (rsi > 78.0) : (rsi < 22.0))
   {
      note += ", RSI sudah jenuh";
      return 0;
   }
   if(rng > InpMomMaxRangeATR * atrM)
   {
      note += ", candle spike";
      return 0;
   }
   if(MathAbs(c - ema) > 2.0 * atrM)
   {
      note += ", harga terlalu jauh dari EMA";
      return 0;
   }

   string why = (dir > 0) ? up : dn;
   if(StringLen(why) > 2)
      why = StringSubstr(why, 2);
   refPrice = c;
   note = StringFormat("Sinyal %s skor %d/%d: %s", side, asc, SCORE_MAX, why);
   return dir;
}

//==================================================================
// OTAK AI: 4 MODEL TEBAKAN BERADU
// Empat model kecil (regresi logistik) belajar dari ribuan candle TF
// momentum. Masing-masing menebak hal yang berbeda:
//   0. arah candle berikutnya
//   1. arah 3 candle ke depan (15 menit di M5)
//   2. arah 12 candle ke depan (1 jam di M5)
//   3. balapan TP: harga lebih dulu naik atau turun sejauh jarak TP (maks 12 candle)
// Setiap tebakan baru dinilai SETELAH hasilnya diketahui, lalu model
// belajar dari jawabannya, jadi akurasi yang ditampilkan jujur. Model
// dianggap terbukti bila akurasinya >= InpPredMinAcc dari >= 1000 tebakan
// uji DAN bukti statistiknya >= InpPredMinZ (kecil kemungkinan cuma
// kebetulan). Model terbukti dengan bukti terkuat menjadi juara:
// tebakannya menahan entry yang berlawanan, dan bila sangat yakin membuka
// entry sendiri (mesin AI). Tanpa model terbukti, bot berjalan seperti biasa.
// Pasar emas sangat acak: akurasi 52-56% sudah tergolong bagus.
//==================================================================
// Indikator dihitung sendiri dari candle urut lama -> baru
void PredSeries(const MqlRates &r[], const int n, double &atr[], double &e21[], double &e100[], double &rsi[])
{
   ArrayResize(atr, n);
   ArrayResize(e21, n);
   ArrayResize(e100, n);
   ArrayResize(rsi, n);
   double a21 = 2.0 / 22.0, a100 = 2.0 / 101.0, trSum = 0.0, ag = 0.0, al = 0.0;
   for(int i = 0; i < n; i++)
   {
      double tr;
      if(i == 0)
      {
         e21[i]  = r[0].close;
         e100[i] = r[0].close;
         tr      = r[0].high - r[0].low;
      }
      else
      {
         e21[i]  = e21[i - 1] + a21 * (r[i].close - e21[i - 1]);
         e100[i] = e100[i - 1] + a100 * (r[i].close - e100[i - 1]);
         tr      = MathMax(r[i].high - r[i].low,
                           MathMax(MathAbs(r[i].high - r[i - 1].close), MathAbs(r[i].low - r[i - 1].close)));
      }
      if(i < 14)
      {
         trSum += tr;
         atr[i] = trSum / (i + 1);
      }
      else
         atr[i] = (atr[i - 1] * 13.0 + tr) / 14.0;

      rsi[i] = 50.0;
      if(i >= 1)
      {
         double ch = r[i].close - r[i - 1].close;
         double up = MathMax(ch, 0.0), dn = MathMax(-ch, 0.0);
         if(i <= 14)
         {
            ag += up / 14.0;
            al += dn / 14.0;
         }
         else
         {
            ag = (ag * 13.0 + up) / 14.0;
            al = (al * 13.0 + dn) / 14.0;
         }
         if(i >= 14)
            rsi[i] = (al <= 0.0) ? 100.0 : 100.0 - 100.0 / (1.0 + ag / al);
      }
   }
}

// Fitur candle ke-i (semua dari candle yang sudah close, dinormalkan dengan ATR)
bool PredFeatures(const MqlRates &r[], const int i, const double &atr[], const double &e21[], const double &e100[],
                  const double &rsi[], double &x[])
{
   double a = atr[i];
   if(i < 120 || a <= 0.0)
      return false;
   double hh = r[i].high, ll = r[i].low, va = 0.0, am = 0.0;
   for(int k = i - 11; k < i; k++)
   {
      hh = MathMax(hh, r[k].high);
      ll = MathMin(ll, r[k].low);
   }
   double hh4 = hh, ll4 = ll;
   for(int k = i - 47; k < i - 11; k++)
   {
      hh4 = MathMax(hh4, r[k].high);
      ll4 = MathMin(ll4, r[k].low);
   }
   for(int k = i - 20; k < i; k++)
      va += (double)r[k].tick_volume;
   va /= 20.0;
   for(int k = i - 49; k <= i; k++)
      am += atr[k];
   am /= 50.0;
   double o = r[i].open, c = r[i].close, body = c - o;
   double sg = (body > 0.0) ? 1.0 : ((body < 0.0) ? -1.0 : 0.0);
   long   gmt = (long)r[i].time - GmtOffset();
   int    hr  = (int)((((gmt % 86400) + 86400) % 86400) / 3600);

   x[0]  = (c - r[i - 1].close) / a;                 // gerak candle terakhir
   x[1]  = (c - r[i - 3].close) / a;                 // gerak 3 candle
   x[2]  = (c - r[i - 12].close) / a / 2.0;          // gerak 12 candle (1 jam di M5)
   x[3]  = body / a;                                 // badan candle
   x[4]  = (r[i].high - MathMax(o, c)) / a;          // ekor atas
   x[5]  = (MathMin(o, c) - r[i].low) / a;           // ekor bawah
   x[6]  = (c - e21[i]) / a;                         // jarak dari EMA21
   x[7]  = (e21[i] - e21[i - 3]) / a;                // kemiringan EMA21
   x[8]  = (rsi[i] - 50.0) / 25.0;                   // RSI
   x[9]  = (hh > ll) ? 2.0 * (c - ll) / (hh - ll) - 1.0 : 0.0; // posisi dalam range 12 candle
   x[10] = sg * MathLog(MathMax((double)r[i].tick_volume, 1.0) / MathMax(va, 1.0)); // lonjakan volume
   x[11] = (e21[i] - e100[i]) / a / 2.0;             // tren pendek vs panjang
   x[12] = MathSin(2.0 * M_PI * hr / 24.0);          // jam (GMT)
   x[13] = MathCos(2.0 * M_PI * hr / 24.0);
   x[14] = (am > 0.0) ? a / am - 1.0 : 0.0;          // volatilitas sedang naik atau turun
   x[15] = (hh4 > ll4) ? 2.0 * (c - ll4) / (hh4 - ll4) - 1.0 : 0.0; // posisi dalam range 48 candle
   x[16] = (c - r[i - 48].close) / a / 4.0;          // gerak 48 candle (4 jam di M5)
   for(int k = 0; k < PF; k++)
      x[k] = MathMax(-4.0, MathMin(4.0, x[k]));
   return true;
}

string MinutesText(const int minutes)
{
   if(minutes >= 60 && minutes % 60 == 0)
      return IntegerToString(minutes / 60) + " jam";
   return IntegerToString(minutes) + " menit";
}

void ArenaNames()
{
   int mins = PeriodSeconds(InpMomTF) / 60;
   gAName[0] = "Candle " + MinutesText(mins * gAH[0]);
   gAName[1] = "Arah " + MinutesText(mins * gAH[1]);
   gAName[2] = "Arah " + MinutesText(mins * gAH[2]);
   gAName[3] = "Balapan TP";
}

string PredDirText(const double p) { return (p >= 0.5) ? "NAIK" : "TURUN"; }

// Keyakinan tebakan dalam persen (50-100)
int ConfPct(const double p)
{
   return (int)MathRound(100.0 * MathMax(p, 1.0 - p));
}

// Jarak balapan = perkiraan jarak TP, dari ATR TF momentum (ATR TF sinyal ~ ATR momentum x akar rasio TF)
double RaceDistance(const double atrMom)
{
   double ratio = MathSqrt((double)PeriodSeconds(InpSignalTF) / (double)PeriodSeconds(InpMomTF));
   double d     = TPDistance(atrMom * ratio);
   return (d > 0.0) ? d : atrMom;
}

// Peluang NAIK menurut model m; x[xo .. xo+PF-1] = fitur
double ArenaProb(const int m, const double &x[], const int xo)
{
   double z = gAB[m];
   for(int k = 0; k < PF; k++)
      z += gAW[m * PF + k] * x[xo + k];
   z = MathMax(-30.0, MathMin(30.0, z));
   return 1.0 / (1.0 + MathExp(-z));
}

void ArenaLearn(const int m, const double &x[], const int xo, const int y)
{
   double g = ArenaProb(m, x, xo) - y;
   for(int k = 0; k < PF; k++)
      gAW[m * PF + k] -= PRED_LR * (g * x[xo + k] + PRED_L2 * gAW[m * PF + k]);
   gAB[m] -= PRED_LR * g;
}

// Hasil tebakan antrean q sudah diketahui (y = 1 naik, 0 turun): catat benar/salah, lalu belajar
void ArenaResolve(const int q, const int y)
{
   int m = gQm[q];
   if(gATrained[m] >= PRED_WARM)
   {
      double p  = gQp[q];
      int    ix = m * PRED_WIN + gAPos[m];
      gAHit[ix]  = (uchar)(((p >= 0.5) == (y == 1)) ? 1 : 0);
      gAConf[ix] = (uchar)ConfPct(p);
      gABars[ix] = (uchar)MathMin(255, gQbars[q]);
      gAPos[m]   = (gAPos[m] + 1) % PRED_WIN;
      if(gAN[m] < PRED_WIN)
         gAN[m]++;
   }
   ArenaLearn(m, gQx, q * PF, y);
   gATrained[m]++;
}

void ArenaQCopy(const int from, const int to)
{
   gQm[to] = gQm[from];
   for(int k = 0; k < PF; k++)
      gQx[to * PF + k] = gQx[from * PF + k];
   gQbase[to] = gQbase[from];
   gQd[to]    = gQd[from];
   gQflat[to] = gQflat[from];
   gQp[to]    = gQp[from];
   gQbars[to] = gQbars[from];
}

// Satu candle close: nilai tebakan yang hasilnya sudah ada, lalu buat tebakan baru dari candle ini
void ArenaStep(const MqlRates &r[], const int i, const double &atr[], const double &e21[], const double &e100[],
               const double &rsi[])
{
   double hi = r[i].high, lo = r[i].low, cl = r[i].close;
   int keep = 0;
   for(int q = 0; q < gQN; q++)
   {
      int  m    = gQm[q];
      bool done = false;
      gQbars[q]++;
      if(gARace[m])
      {
         bool up = (hi >= gQbase[q] + gQd[q]);
         bool dn = (lo <= gQbase[q] - gQd[q]);
         if(up && dn)
            done = true;                  // dua sisi kena di candle yang sama: tidak jelas, dibuang
         else if(up || dn)
         {
            ArenaResolve(q, up ? 1 : 0);
            done = true;
         }
         else if(gQbars[q] >= gAH[m])
            done = true;                  // waktu habis tanpa pemenang: dibuang
      }
      else if(gQbars[q] >= gAH[m])
      {
         double mv = cl - gQbase[q];
         if(MathAbs(mv) >= gQflat[q])     // gerak terlalu kecil (datar) tidak dinilai
            ArenaResolve(q, (mv > 0.0) ? 1 : 0);
         done = true;
      }
      if(!done)
      {
         if(keep != q)
            ArenaQCopy(q, keep);
         keep++;
      }
   }
   gQN = keep;

   gArenaHas = false;
   double x[PF];
   if(!PredFeatures(r, i, atr, e21, e100, rsi, x))
      return;
   double d = RaceDistance(atr[i]);
   for(int m = 0; m < AM; m++)
   {
      double p = ArenaProb(m, x, 0);
      gAP[m] = p;
      if(gQN >= AQ_MAX)
         continue;
      int q = gQN;
      gQN++;
      gQm[q] = m;
      for(int k = 0; k < PF; k++)
         gQx[q * PF + k] = x[k];
      gQbase[q] = cl;
      gQd[q]    = d;
      gQflat[q] = 0.05 * atr[i] * MathSqrt((double)gAH[m]);
      gQp[q]    = p;
      gQbars[q] = 0;
   }
   gArenaD   = d;
   gArenaHas = true;
}

// Akurasi, bukti statistik, dan juara. Tebakan yang saling tumpang tindih
// (horizon lebih dari 1 candle) dihitung sebagai lebih sedikit bukti.
void ArenaStats()
{
   int th = (int)MathRound(100.0 * InpAIMinProb);
   for(int m = 0; m < AM; m++)
   {
      int n = gAN[m], hits = 0, bars = 0, n5 = 0, h5 = 0, cn = 0, ch = 0;
      for(int k = 0; k < n; k++)
      {
         int ix = m * PRED_WIN + (gAPos[m] - 1 - k + PRED_WIN) % PRED_WIN;
         hits += gAHit[ix];
         bars += gABars[ix];
         if(k < 500)
         {
            n5++;
            h5 += gAHit[ix];
         }
         if(gAConf[ix] >= th)
         {
            cn++;
            ch += gAHit[ix];
         }
      }
      gSN[m]       = n;
      gSAcc[m]     = (n > 0) ? 100.0 * hits / n : 0.0;
      gSN500[m]    = n5;
      gSAcc500[m]  = (n5 > 0) ? 100.0 * h5 / n5 : 0.0;
      gSNeff[m]    = (n > 0) ? n / MathMax(1.0, (double)bars / n) : 0.0;
      gSZ[m]       = (n > 0) ? (gSAcc[m] / 100.0 - 0.5) / MathSqrt(0.25 / gSNeff[m]) : 0.0;
      gSConfN[m]   = cn;
      gSConfAcc[m] = (cn > 0) ? 100.0 * ch / cn : 0.0;
      gSProven[m]  = (n >= 1000 && gSAcc[m] >= InpPredMinAcc && gSZ[m] >= InpPredMinZ);
   }
   gChamp = -1;
   double bz = -1e9;
   for(int m = 0; m < AM; m++)
   {
      if(gSProven[m] && gSZ[m] > bz)
      {
         gChamp = m;
         bz     = gSZ[m];
      }
   }
}

void ArenaReset()
{
   ArrayInitialize(gAW, 0.0);
   ArrayInitialize(gAB, 0.0);
   ArrayInitialize(gAP, 0.5);
   ArrayInitialize(gATrained, 0);
   ArrayInitialize(gAN, 0);
   ArrayInitialize(gAPos, 0);
   for(int m = 0; m < AM; m++)
   {
      gSN[m]       = 0;
      gSN500[m]    = 0;
      gSConfN[m]   = 0;
      gSAcc[m]     = 0.0;
      gSAcc500[m]  = 0.0;
      gSNeff[m]    = 0.0;
      gSZ[m]       = 0.0;
      gSConfAcc[m] = 0.0;
      gSProven[m]  = false;
   }
   gQN       = 0;
   gArenaHas = false;
   gChamp    = -1;
}

int PredLoad(const int count, MqlRates &r[], double &atr[], double &e21[], double &e100[], double &rsi[])
{
   ArraySetAsSeries(r, false);
   int n = CopyRates(_Symbol, InpMomTF, 1, count, r);
   if(n <= 0)
      return 0;
   PredSeries(r, n, atr, e21, e100, rsi);
   return n;
}

void ArenaNote()
{
   if(!gArenaHas)
      return;
   if(gChamp >= 0)
   {
      double p = gAP[gChamp];
      gPredNote = StringFormat("juara %s: %s %d%% (akurasi %.1f%%, bukti %.1f)", gAName[gChamp], PredDirText(p),
                               ConfPct(p), gSAcc[gChamp], gSZ[gChamp]);
      return;
   }
   int best = 0, maxN = 0;
   for(int m = 0; m < AM; m++)
   {
      maxN = (int)MathMax(maxN, gSN[m]);
      if(gSZ[m] > gSZ[best])
         best = m;
   }
   if(maxN < 1000)
      gPredNote = StringFormat("model masih mengumpulkan tebakan uji (%d/1000)", maxN);
   else
      gPredNote = StringFormat("belum ada model terbukti (terbaik %s %.1f%%, bukti %.1f, perlu %.1f)", gAName[best],
                               gSAcc[best], gSZ[best], InpPredMinZ);
}

// Setelah candle diproses: candle mana yang sedang ditebak, statistik, juara
void ArenaAfterBar(const datetime lastClosed)
{
   datetime cur = iTime(_Symbol, InpMomTF, 0);
   gArenaBar = (cur > lastClosed) ? cur : (datetime)((long)lastClosed + PeriodSeconds(InpMomTF));
   ArenaStats();
   ArenaNote();
}

// Latih ulang dari histori: tiap candle ditebak dulu, baru model belajar dari jawabannya
void ArenaTrain()
{
   MqlRates r[];
   double   atr[], e21[], e100[], rsi[];
   int n = PredLoad((int)MathMax(2000, InpPredBars), r, atr, e21, e100, rsi);
   if(n < 1500)
   {
      gPredNote = StringFormat("menunggu histori candle %s (%d/1500)", TfName(InpMomTF), (int)MathMax(n, 0));
      return;
   }
   ArenaReset();
   for(int i = 0; i < n; i++)
      ArenaStep(r, i, atr, e21, e100, rsi);
   gArenaLast  = r[n - 1].time;
   gArenaReady = true;
   ArenaAfterBar(gArenaLast);
   PrintFormat("Otak AI dilatih dari %d candle %s. Akurasi uji: %s %.1f%%, %s %.1f%%, %s %.1f%%, %s %.1f%%. %s",
               n, TfName(InpMomTF), gAName[0], gSAcc[0], gAName[1], gSAcc[1], gAName[2], gSAcc[2],
               gAName[3], gSAcc[3], gPredNote);
}

void ArenaOnNewBar()
{
   if(!InpPredict)
      return;
   if(!gArenaReady)
   {
      ArenaTrain();
      return;
   }
   MqlRates r[];
   double   atr[], e21[], e100[], rsi[];
   int n = PredLoad(800, r, atr, e21, e100, rsi);
   if(n < 600)
      return;
   int first = n;
   while(first > 0 && r[first - 1].time > gArenaLast)
      first--;
   if(first >= n)
      return; // belum ada candle baru yang close
   if(first < 500)
   {
      ArenaTrain(); // terlalu banyak candle terlewat (mis. koneksi lama putus): latih ulang
      return;
   }
   for(int i = first; i < n; i++)
      ArenaStep(r, i, atr, e21, e100, rsi);
   gArenaLast = r[n - 1].time;
   ArenaAfterBar(gArenaLast);
}

// Tebakan masih untuk candle yang sedang berjalan?
bool ArenaFresh()
{
   return (gArenaHas && gArenaBar == iTime(_Symbol, InpMomTF, 0));
}

// false bila model juara menebak berlawanan dengan arah entry (tanpa juara: selalu boleh)
bool PredAllows(const int dir, string &why)
{
   why = "";
   if(!InpPredict || !InpPredFilter || gChamp < 0 || !ArenaFresh())
      return true;
   double p  = gAP[gChamp];
   bool   ok = (dir > 0) ? (p >= 0.5) : (p <= 0.5);
   if(!ok)
      why = StringFormat("model juara %s menebak %s %d%%", gAName[gChamp], PredDirText(p), ConfPct(p));
   return ok;
}

// Mesin AI: entry sendiri bila model juara sangat yakin DAN tebakan yakinnya terbukti sering benar
int ComputeAISignal(double &refPrice, string &note)
{
   refPrice = 0.0;
   if(!gArenaReady || !gArenaHas)
   {
      note = "model masih belajar";
      return 0;
   }
   if(gChamp < 0)
   {
      note = "menunggu model terbukti";
      return 0;
   }
   if(!ArenaFresh())
   {
      note = "tebakan belum diperbarui";
      return 0;
   }
   int    m    = gChamp;
   double p    = gAP[m];
   int    conf = ConfPct(p);
   int    need = (int)MathRound(100.0 * InpAIMinProb);
   string side = PredDirText(p);
   if(conf < need)
   {
      note = StringFormat("juara %s %s %d%%, belum cukup yakin (perlu %d%%)", gAName[m], side, conf, need);
      return 0;
   }
   if(gSConfN[m] < AI_MIN_CONF_N || gSConfAcc[m] < InpPredMinAcc)
   {
      note = StringFormat("juara %s %s %d%%, tapi tebakan yakin >= %d%% baru benar %.1f%% dari %d (perlu >= %.0f%% dari %d)",
                          gAName[m], side, conf, need, gSConfAcc[m], gSConfN[m], InpPredMinAcc, AI_MIN_CONF_N);
      return 0;
   }
   int dir = (p >= 0.5) ? 1 : -1;
   refPrice = iClose(_Symbol, InpMomTF, 1);
   if(refPrice <= 0.0)
      refPrice = SymbolInfoDouble(_Symbol, (dir > 0) ? SYMBOL_ASK : SYMBOL_BID);
   note = StringFormat("Sinyal AI %s: juara %s yakin %d%% (akurasi %.1f%%, saat yakin %.1f%% dari %d)",
                       DirName(dir), gAName[m], conf, gSAcc[m], gSConfAcc[m], gSConfN[m]);
   return dir;
}

//==================================================================
// PENJAGA ENTRY: ANTI BELI DI PUCUK & ANTI EKOR CANDLE
// Arah sinyal yang benar pun bisa rugi bila harga entry-nya buruk.
// Sebelum order dikirim, penjaga membaca candle sebelumnya:
//   1. Ekor penolakan: ada ekor panjang melawan arah entry di jalur TP
//      (mis. mau BUY padahal barusan ada ekor atas panjang di situ =
//      penjual menolak harga itu).
//   2. Rawan pucuk/dasar: harga sudah naik (BUY) atau turun (SELL) jauh
//      dalam 2 jam terakhir dan sedang di ujung range: rawan berbalik.
//   3. Lonjakan liar: ada candle sangat panjang barusan (berita/spike).
// Selama candle sinyal masih berjalan, penjaga mengecek ulang tiap tick:
// bila harga membaik, entry tetap bisa jalan.
//==================================================================
// ATR TF momentum (indikator bila ada, kalau tidak diperkirakan dari ATR TF sinyal)
double MomATR(const double atrSignal)
{
   if(hMomATR != INVALID_HANDLE)
   {
      double a = GetBuffer(hMomATR, 0, 1);
      if(a != EMPTY_VALUE && a > 0.0)
         return a;
   }
   return atrSignal * MathSqrt((double)PeriodSeconds(InpMomTF) / (double)PeriodSeconds(InpSignalTF));
}

// Ekor candle yang melawan arah entry dan menutupi jalur TP: [price, price+tp] untuk BUY, [price-tp, price] untuk SELL
bool WickInPath(const MqlRates &c, const int dir, const double price, const double tp, const double atr)
{
   double rng = c.high - c.low;
   if(rng <= 0.0)
      return false;
   double top  = (dir > 0) ? c.high : MathMin(c.open, c.close);
   double bot  = (dir > 0) ? MathMax(c.open, c.close) : c.low;
   double wick = top - bot;
   if(wick < InpGuardWickPct / 100.0 * rng || wick < InpGuardWickATR * atr)
      return false;
   if(dir > 0)
      return (top > price && bot < price + tp);
   return (bot < price && top > price - tp);
}

// GUARD_OK = harga entry aman; selain itu kode alasan (penjelasan di why)
int EntryGuard(const int dir, const double price, const double atr, string &why)
{
   why = "";
   if(!InpGuard || atr <= 0.0 || price <= 0.0)
      return GUARD_OK;
   double tp = TPDistance(atr);
   if(tp <= 0.0)
      tp = 0.5 * atr;

   MqlRates s[];
   ArraySetAsSeries(s, true); // s[0] = candle yang sedang berjalan
   int n = CopyRates(_Symbol, InpSignalTF, 0, GUARD_RANGE_BARS + 1, s);
   if(n >= 2)
   {
      // 1. Ekor penolakan di jalur TP: candle berjalan + 3 candle terakhir
      for(int k = 0; k < n && k <= GUARD_WICK_BARS; k++)
      {
         if(!WickInPath(s[k], dir, price, tp, atr))
            continue;
         why = StringFormat("ada ekor %s panjang (%s) di jalur TP: %s menolak harga di situ",
                            (dir > 0) ? "atas" : "bawah",
                            DoubleToString((dir > 0) ? s[k].high : s[k].low, _Digits),
                            (dir > 0) ? "penjual" : "pembeli");
         return GUARD_WICK;
      }
      // 2. Rawan pucuk/dasar: sudah bergerak jauh dalam ~2 jam dan harga di ujung range
      double hh = s[0].high, ll = s[0].low;
      for(int k = 1; k < n; k++)
      {
         hh = MathMax(hh, s[k].high);
         ll = MathMin(ll, s[k].low);
      }
      double rng = hh - ll;
      if(rng > 0.0)
      {
         double pos  = (price - ll) / rng;                  // 0 = dasar range, 1 = pucuk range
         double run  = (dir > 0) ? price - ll : hh - price;  // jarak yang sudah ditempuh harga
         double edge = (dir > 0) ? pos : 1.0 - pos;
         if(run >= InpGuardRunATR * atr && edge >= InpGuardEdgePct / 100.0)
         {
            why = StringFormat("rawan %s: harga sudah %s %.1f ATR dalam %s terakhir dan ada di posisi %d%% range (%s)",
                               (dir > 0) ? "beli di pucuk" : "jual di dasar", (dir > 0) ? "naik" : "turun", run / atr,
                               MinutesText(PeriodSeconds(InpSignalTF) / 60 * GUARD_RANGE_BARS),
                               (int)MathRound(100.0 * MathMax(0.0, MathMin(1.0, pos))),
                               (dir > 0) ? "100% = pucuk" : "0% = dasar");
            return GUARD_TOP;
         }
      }
   }
   // 3. Lonjakan liar di TF momentum: candle berjalan + 3 candle terakhir
   double atrM = MomATR(atr);
   MqlRates m[];
   ArraySetAsSeries(m, true);
   int nm = CopyRates(_Symbol, InpMomTF, 0, 4, m);
   for(int k = 0; k < nm && atrM > 0.0; k++)
   {
      double len = m[k].high - m[k].low;
      if(len < InpGuardSpikeATR * atrM)
         continue;
      why = StringFormat("ada lonjakan liar: candle %s sepanjang %.1f ATR, tunggu harga tenang", TfName(InpMomTF), len / atrM);
      return GUARD_SPIKE;
   }
   return GUARD_OK;
}

int GuardToday(const int code)
{
   return (gGuardDay == DayStart(TimeCurrent())) ? gGuardCnt[code] : 0;
}

// Catat sinyal yang ditahan penjaga (sekali per sinyal) untuk panel dan dashboard
void GuardRecord(const int code, const string why)
{
   datetime day = DayStart(TimeCurrent());
   if(day != gGuardDay)
   {
      gGuardDay = day;
      ArrayInitialize(gGuardCnt, 0);
   }
   if(gGuardSigBar == gSignalBarTime && gGuardSigDir == gSignalDir && gGuardSigTag == gSignalTag)
      return; // sinyal ini sudah dicatat
   gGuardSigBar = gSignalBarTime;
   gGuardSigDir = gSignalDir;
   gGuardSigTag = gSignalTag;
   gGuardCnt[code]++;
   gGuardLast   = gSignalTag + DirName(gSignalDir) + ": " + why;
   gGuardLastAt = TimeCurrent();
   Print("Penjaga entry menahan sinyal " + gGuardLast);
}

//==================================================================
// BELAJAR DARI HASIL SENDIRI
// Tiap posisi bot yang sudah tutup diukur dalam R (hasil dibagi risiko awal di SL).
// SL = jarak target 1R, jadi kena SL = -1R, ambil target ~ +1R, dan runner yang
// ikut tren bisa lebih dari itu. Rata-ratanya dihitung per kondisi (mesin entry,
// arah, sesi, posisi terhadap tren). Kondisi yang sering rugi dapat lot lebih
// kecil, dan MESIN yang terbukti rugi (minimal InpLearnBlockMin trade) diblok:
// sinyalnya hanya dicatat sebagai trade bayangan. Bila hasil bayangannya bagus,
// mesin itu diberi kesempatan lagi dan dinilai dari awal. Data diambil dari
// histori akun (hasil bayangan disimpan di global variable), jadi "ingatan" ini
// tetap ada walau MT5/VPS di-restart.
//==================================================================
void PushIdx(int &a[], const int v)
{
   int n = ArraySize(a);
   ArrayResize(a, n + 1);
   a[n] = v;
}

int EngineIdx(const string name)
{
   if(name == "Skor")
      return 0;
   if(name == "Momentum")
      return 1;
   if(name == "Pullback")
      return 2;
   if(name == "AI")
      return 3;
   if(name == "Range")
      return 4;
   return -1;
}

int EngineOfTag(const string tag)
{
   if(tag == "SKOR ")
      return 0;
   if(tag == "MOM ")
      return 1;
   if(tag == "AI ")
      return 3;
   if(tag == "RNG ")
      return 4;
   return 2;
}

// Sesi menurut jam GMT: Asia 00-07, London 07-12, New York 12-17, malam 17-24
int SessionIdx(const datetime serverTime)
{
   long gmt = (long)serverTime - GmtOffset();
   int  h   = (int)(((gmt % 86400) + 86400) % 86400 / 3600);
   if(h < 7)
      return 0;
   if(h < 12)
      return 1;
   if(h < 17)
      return 2;
   return 3;
}

// Kode tren di komentar order: t+ searah tren besar, t- melawan, t0 tren datar
string TrendCode(const int dir)
{
   if(!gTrendReady || gTrendDir == 0)
      return "t0";
   return (gTrendDir == dir) ? "t+" : "t-";
}

int TrendIdx(const string comment)
{
   if(StringFind(comment, " t+") >= 0)
      return 0;
   if(StringFind(comment, " t-") >= 0)
      return 1;
   if(StringFind(comment, " t0") >= 0)
      return 2;
   return -1;
}

void CtxList(const int eng, const int dir, const int ses, const int trd, int &idx[])
{
   ArrayResize(idx, 0);
   if(eng >= 0)
   {
      PushIdx(idx, eng);
      PushIdx(idx, LEARN_ENG + eng * 2 + ((dir > 0) ? 0 : 1));
   }
   if(ses >= 0)
      PushIdx(idx, LEARN_SES + ses);
   if(trd >= 0)
      PushIdx(idx, LEARN_TRD + trd);
}

// Rata-rata R yang "disusutkan" ke 0: sedikit trade = belum dipercaya penuh
double LearnEdge(const int c)
{
   return gLCSumR[c] / (gLCN[c] + LEARN_PRIOR);
}

// Rata-rata (disusutkan) sejak "mulai baru", dipakai untuk keputusan blok
double LearnBlockEdge(const int c)
{
   return gLBSumR[c] / (gLBN[c] + LEARN_PRIOR);
}

// Mesin (konteks 0-14) yang terbukti rugi sejak mulai barunya: diblok
bool LearnBlocked(const int c)
{
   if(!InpLearn || !InpLearnBlock || c < 0 || c >= LEARN_BLK)
      return false;
   if(gLBN[c] < InpLearnBlockMin)
      return false;
   return (LearnBlockEdge(c) <= InpLearnWeakR);
}

// 0 = data belum cukup, 1 = normal, 2 = hati-hati (lot separuh), 3 = lemah (lot minimum), 4 = diblok
int LearnLevel(const int c)
{
   if(LearnBlocked(c))
      return 4;
   if(gLCN[c] < InpLearnMinTrades)
      return 0;
   double e = LearnEdge(c);
   if(e <= InpLearnWeakR)
      return 3;
   if(e < InpLearnCautionR)
      return 2;
   return 1;
}

// Global variable untuk ingatan yang tidak ada di histori akun: hasil bayangan & waktu mulai baru
string LearnKey(const int c, const string what)
{
   return "SGEA_L" + (string)InpMagic + "_" + _Symbol + "_" + IntegerToString(c) + what;
}

void LearnLoad()
{
   for(int c = 0; c < LEARN_BLK; c++)
   {
      gLCFrom[c] = GlobalVariableCheck(LearnKey(c, "F")) ? (datetime)(long)GlobalVariableGet(LearnKey(c, "F")) : 0;
      gLPN[c]    = GlobalVariableCheck(LearnKey(c, "N")) ? GlobalVariableGet(LearnKey(c, "N")) : 0.0;
      gLPSum[c]  = GlobalVariableCheck(LearnKey(c, "S")) ? GlobalVariableGet(LearnKey(c, "S")) : 0.0;
   }
}

void LearnSave(const int c)
{
   if(c < 0 || c >= LEARN_BLK)
      return;
   GlobalVariableSet(LearnKey(c, "F"), (double)(long)gLCFrom[c]);
   GlobalVariableSet(LearnKey(c, "N"), gLPN[c]);
   GlobalVariableSet(LearnKey(c, "S"), gLPSum[c]);
}

void LearnForget()
{
   for(int c = 0; c < LEARN_BLK; c++)
   {
      GlobalVariableDel(LearnKey(c, "F"));
      GlobalVariableDel(LearnKey(c, "N"));
      GlobalVariableDel(LearnKey(c, "S"));
   }
}

double PaperMean(const int c)
{
   return (gLPN[c] > 0.0) ? gLPSum[c] / gLPN[c] : 0.0;
}

// Hasil trade bayangan mesin yang diblok. Bila cukup banyak dan rata-ratanya bagus,
// mesin itu diberi kesempatan lagi: trade lama tidak dihitung lagi untuk keputusan blok.
void LearnPaperResult(const int c, const double r)
{
   if(c < 0 || c >= LEARN_BLK)
      return;
   gLPN[c]   = gLPN[c] * PAPER_DECAY + 1.0;
   gLPSum[c] = gLPSum[c] * PAPER_DECAY + r;
   if(gLPN[c] >= PAPER_MIN_N && PaperMean(c) >= PAPER_GOOD_R)
   {
      gUnblockLast = StringFormat("%s diberi kesempatan lagi: hasil bayangan rata-rata %+.2fR", gLCName[c], PaperMean(c));
      Print("Belajar: " + gUnblockLast);
      gLCFrom[c]  = TimeCurrent();
      gLPN[c]     = 0.0;
      gLPSum[c]   = 0.0;
      gLBN[c]     = 0;
      gLBSumR[c]  = 0.0;
      gLearnDeals = -1; // hitung ulang statistik di tick berikutnya
   }
   LearnSave(c);
}

void LearnRefresh()
{
   if(!InpLearn)
      return;
   datetime now = TimeCurrent();
   if(gLearnDeals >= 0 && (long)now - (long)gLearnAt < 60)
      return;
   gLearnAt = now;
   if(!HistorySelect(now - (long)InpLearnDays * 86400, now + 60))
      return;
   int total = HistoryDealsTotal();
   if(total == gLearnDeals)
      return;
   gLearnDeals = total;

   ArrayInitialize(gLCN, 0);
   ArrayInitialize(gLCWin, 0);
   ArrayInitialize(gLCSumR, 0.0);
   ArrayInitialize(gLBN, 0);
   ArrayInitialize(gLBSumR, 0.0);
   gLearnTrades = 0;

   // Hasil dijumlah per posisi: runner bisa menutup satu posisi dalam beberapa deal
   long     inPos[];
   datetime inTime[];
   double   inPrice[], inSL[], inVol[], outVol[], outNet[];
   int      inDir[];
   string   inCm[];
   int      ni = 0;
   for(int i = 0; i < total; i++)
   {
      ulong t = HistoryDealGetTicket(i);
      if(t == 0 || !IsMyDeal(t))
         continue;
      ENUM_DEAL_ENTRY e = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(t, DEAL_ENTRY);
      if(e == DEAL_ENTRY_IN)
      {
         ArrayResize(inPos, ni + 1, 64);
         ArrayResize(inTime, ni + 1, 64);
         ArrayResize(inPrice, ni + 1, 64);
         ArrayResize(inSL, ni + 1, 64);
         ArrayResize(inVol, ni + 1, 64);
         ArrayResize(outVol, ni + 1, 64);
         ArrayResize(outNet, ni + 1, 64);
         ArrayResize(inDir, ni + 1, 64);
         ArrayResize(inCm, ni + 1, 64);
         inPos[ni]   = HistoryDealGetInteger(t, DEAL_POSITION_ID);
         inTime[ni]  = (datetime)HistoryDealGetInteger(t, DEAL_TIME);
         inPrice[ni] = HistoryDealGetDouble(t, DEAL_PRICE);
         inVol[ni]   = HistoryDealGetDouble(t, DEAL_VOLUME);
         outVol[ni]  = 0.0;
         outNet[ni]  = 0.0;
         inDir[ni]   = (HistoryDealGetInteger(t, DEAL_TYPE) == DEAL_TYPE_BUY) ? 1 : -1;
         inCm[ni]    = HistoryDealGetString(t, DEAL_COMMENT);
         ulong ord   = (ulong)HistoryDealGetInteger(t, DEAL_ORDER);
         inSL[ni]    = (ord > 0) ? HistoryOrderGetDouble(ord, ORDER_SL) : 0.0;
         ni++;
         continue;
      }
      if(e != DEAL_ENTRY_OUT && e != DEAL_ENTRY_OUT_BY && e != DEAL_ENTRY_INOUT)
         continue;
      long pid = HistoryDealGetInteger(t, DEAL_POSITION_ID);
      int  ix  = -1;
      for(int q = ni - 1; q >= 0; q--)
      {
         if(inPos[q] == pid)
         {
            ix = q;
            break;
         }
      }
      if(ix < 0 || outVol[ix] < 0.0)
         continue;
      outNet[ix] += DealNet(t);
      outVol[ix] += HistoryDealGetDouble(t, DEAL_VOLUME);
      if(outVol[ix] < inVol[ix] - 1e-8)
         continue; // posisi belum tutup penuh (sisa runner masih berjalan)
      outVol[ix] = -1.0; // posisi ini sudah dihitung

      double net  = outNet[ix];
      double risk = 0.0;
      if(inSL[ix] > 0.0)
      {
         double pnl = 0.0;
         ENUM_ORDER_TYPE ot = (inDir[ix] > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
         if(OrderCalcProfit(ot, _Symbol, inVol[ix], inPrice[ix], inSL[ix], pnl) && pnl < 0.0)
            risk = -pnl;
      }
      if(risk <= 0.0)
         risk = AccountInfoDouble(ACCOUNT_BALANCE) * InpRiskPerTradePct / 100.0;
      if(risk <= 0.0)
         continue;
      double r = MathMax(-3.0, MathMin(3.0, net / risk));

      int idx[];
      CtxList(EngineIdx(TagFromComment(inCm[ix])), inDir[ix], SessionIdx(inTime[ix]), TrendIdx(inCm[ix]), idx);
      for(int k = 0; k < ArraySize(idx); k++)
      {
         int c = idx[k];
         gLCN[c]++;
         gLCSumR[c] += r;
         if(net > 0.0)
            gLCWin[c]++;
         if(c < LEARN_BLK && inTime[ix] >= gLCFrom[c])
         {
            gLBN[c]++;
            gLBSumR[c] += r;
         }
      }
      gLearnTrades++;
   }

   gScoreAdj = 0;
   if(InpLearnScoreAdj && gLCN[0] >= InpLearnMinTrades)
   {
      double e = LearnEdge(0);
      if(e <= InpLearnWeakR)
         gScoreAdj = 2;
      else if(e < InpLearnCautionR)
         gScoreAdj = 1;
      else if(e >= InpLearnGoodR && gLCN[0] >= 2 * InpLearnMinTrades)
         gScoreAdj = -1;
   }
}

// Pengali lot untuk sinyal ini: 1 = normal, 0.5 = hati-hati, 0 = lot minimum (uji coba)
double LearnLotFactor(const int dir, const string tag, string &note)
{
   note = "";
   if(!InpLearn)
      return 1.0;
   int idx[];
   int trd = (TrendCode(dir) == "t+") ? 0 : ((TrendCode(dir) == "t-") ? 1 : 2);
   CtxList(EngineOfTag(tag), dir, SessionIdx(TimeCurrent()), trd, idx);
   int worst = 1, wc = -1;
   for(int k = 0; k < ArraySize(idx); k++)
   {
      int lv = LearnLevel(idx[k]);
      if(lv > worst)
      {
         worst = lv;
         wc    = idx[k];
      }
   }
   if(worst <= 1 || wc < 0)
      return 1.0;
   note = StringFormat("%s: %s rata-rata %+.2fR dari %d trade", (worst >= 3) ? "lemah, lot minimum" : "hati-hati, lot separuh",
                       gLCName[wc], LearnEdge(wc), gLCN[wc]);
   return (worst >= 3) ? 0.0 : 0.5;
}

// Mesin yang memblok sinyal ini: c1 = mesin, c2 = mesin+arah (-1 = tidak memblok)
bool LearnBlockFor(const int dir, const string tag, int &c1, int &c2, string &why)
{
   c1  = -1;
   c2  = -1;
   why = "";
   if(!InpLearn || !InpLearnBlock)
      return false;
   int eng = EngineOfTag(tag);
   int a   = eng;
   int b   = LEARN_ENG + eng * 2 + ((dir > 0) ? 0 : 1);
   if(LearnBlocked(a))
      c1 = a;
   if(LearnBlocked(b))
      c2 = b;
   if(c1 < 0 && c2 < 0)
      return false;
   int c = (c1 >= 0) ? c1 : c2;
   why = StringFormat("%s terbukti rugi (rata-rata %+.2fR dari %d trade), diblok: dicatat bayangan dulu",
                      gLCName[c], LearnBlockEdge(c), gLBN[c]);
   return true;
}

//==================================================================
// TRADE BAYANGAN
// Dipakai mesin yang diblok belajar dan mesin breakout range selama
// belum terbukti: entry dicatat tanpa order. Hasilnya dinilai dengan
// aturan sederhana yang sama untuk semua: +1R bila harga lebih dulu
// menyentuh target 1R, -1R bila lebih dulu menyentuh SL, atau hasil
// saat waktu habis (InpMaxHoldMinutes). Spread ikut dihitung karena
// BUY dicatat di harga ask dan dinilai dengan bid (SELL sebaliknya).
//==================================================================
void RangeAddResult(const double r, const datetime t, const bool fromHistory);

int PaperMaxMinutes()
{
   return (InpMaxHoldMinutes > 0) ? InpMaxHoldMinutes : 240;
}

bool PaperOpen(const int src, const int dir, const double entry, const double r, const int c1, const int c2)
{
   if(r <= 0.0 || entry <= 0.0 || gPN >= PAPER_MAX)
      return false;
   for(int k = 0; k < gPN; k++) // satu trade bayangan per sumber & mesin
      if(gPSrc[k] == src && gPC1[k] == c1 && gPC2[k] == c2)
         return false;
   gPSrc[gPN]   = src;
   gPDir[gPN]   = dir;
   gPC1[gPN]    = c1;
   gPC2[gPN]    = c2;
   gPEntry[gPN] = entry;
   gPR[gPN]     = r;
   gPTime[gPN]  = TimeCurrent();
   gPN++;
   return true;
}

// Hasil trade bayangan pada harga sekarang: +1, -1, hasil saat waktu habis, atau EMPTY_VALUE bila belum selesai
double PaperOutcome(const int dir, const double entry, const double r, const datetime opened,
                    const double bid, const double ask, const datetime now, const int maxMin)
{
   if(dir > 0)
   {
      if(bid >= entry + r)
         return 1.0;
      if(bid <= entry - r)
         return -1.0;
   }
   else
   {
      if(ask <= entry - r)
         return 1.0;
      if(ask >= entry + r)
         return -1.0;
   }
   if(maxMin > 0 && (long)now - (long)opened >= (long)maxMin * 60)
   {
      double g = (dir > 0) ? bid - entry : entry - ask;
      return MathMax(-1.0, MathMin(1.0, g / r));
   }
   return EMPTY_VALUE;
}

void PaperUpdate()
{
   if(gPN <= 0)
      return;
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
      return;
   datetime now = TimeCurrent();
   for(int k = gPN - 1; k >= 0; k--)
   {
      double res = PaperOutcome(gPDir[k], gPEntry[k], gPR[k], gPTime[k], tick.bid, tick.ask, now, PaperMaxMinutes());
      if(res == EMPTY_VALUE)
         continue;
      if(gPSrc[k] == PAPER_SRC_RANGE)
         RangeAddResult(res, gPTime[k], false);
      else
      {
         LearnPaperResult(gPC1[k], res);
         LearnPaperResult(gPC2[k], res);
      }
      PrintFormat("Trade bayangan %s %s selesai: %+.2fR", (gPSrc[k] == PAPER_SRC_RANGE) ? "Range" : "mesin diblok",
                  DirName(gPDir[k]), res);
      int last = gPN - 1; // hapus: pindahkan data terakhir ke posisi k
      if(k != last)
      {
         gPSrc[k]   = gPSrc[last];
         gPDir[k]   = gPDir[last];
         gPC1[k]    = gPC1[last];
         gPC2[k]    = gPC2[last];
         gPEntry[k] = gPEntry[last];
         gPR[k]     = gPR[last];
         gPTime[k]  = gPTime[last];
      }
      gPN--;
   }
}

int PaperOpenCount(const int src)
{
   int n = 0;
   for(int k = 0; k < gPN; k++)
      if(gPSrc[k] == src)
         n++;
   return n;
}

//==================================================================
// MESIN BREAKOUT RANGE ASIA (OCO)
// Selama sesi Asia (00:00-07:00 GMT = 07:00-14:00 WIB) emas biasanya
// bergerak dalam range yang lebih sempit. Saat London buka, harga sering
// keluar dari range itu dan melanjutkan arahnya. Mesin ini memasang
// "Buy Stop" di atas range dan "Sell Stop" di bawahnya secara virtual
// (dipantau tiap tick, jadi filter spread/berita/penjaga tetap dicek):
// yang tersentuh lebih dulu dipakai dan sisi lainnya batal (OCO),
// maksimal 1 kali per hari dan hanya sisi yang diizinkan aturan tren.
// Mesin baru ini harus membuktikan diri dulu. Saat EA mulai, hasilnya
// diuji pada InpRangeDays hari histori (candle M1, aturan trade bayangan),
// lalu tiap hari ditambah hasil live. Selama belum terbukti, entry-nya
// hanya bayangan (InpRangeMode = auto).
//==================================================================
bool RangeOn()
{
   return (InpRangeMode != SGEA_RANGE_OFF);
}

double RangeMean()
{
   return (gRgN > 0) ? gRgSum / gRgN : 0.0;
}

// Bukti statistik: rata-rata dibagi galat bakunya (t)
double RangeT()
{
   if(gRgN < 2)
      return 0.0;
   double m = RangeMean();
   double v = (gRgSq - gRgN * m * m) / (gRgN - 1);
   if(v <= 1e-12)
      return (m > 0.0) ? 99.0 : 0.0;
   return m / MathSqrt(v / gRgN);
}

bool RangeProven()
{
   return (gRgN >= RANGE_PROVE_N && RangeMean() >= RANGE_PROVE_R && RangeT() >= RANGE_PROVE_T);
}

// Entry sungguhan? (mode live, atau mode auto setelah terbukti)
bool RangeLive()
{
   if(InpRangeMode == SGEA_RANGE_LIVE)
      return true;
   return (InpRangeMode == SGEA_RANGE_AUTO && RangeProven());
}

string RangeModeText()
{
   if(InpRangeMode == SGEA_RANGE_OFF)
      return "mati";
   if(InpRangeMode == SGEA_RANGE_SHADOW)
      return "bayangan saja";
   if(InpRangeMode == SGEA_RANGE_LIVE)
      return "aktif (entry sungguhan)";
   return RangeProven() ? "aktif: sudah terbukti" : "bayangan sampai terbukti";
}

void RangeAddResult(const double r, const datetime t, const bool fromHistory)
{
   gRgN++;
   gRgSum += r;
   gRgSq  += r * r;
   if(r > 0.0)
      gRgWin++;
   if(fromHistory)
      gRgHistN++;
   for(int k = (int)MathMin(gRgRecentN, RANGE_RECENT - 1); k > 0; k--) // terbaru di depan
   {
      gRgRecent[k]  = gRgRecent[k - 1];
      gRgRecentT[k] = gRgRecentT[k - 1];
   }
   gRgRecent[0]  = r;
   gRgRecentT[0] = t;
   if(gRgRecentN < RANGE_RECENT)
      gRgRecentN++;
}

// High/low range Asia satu hari dari array candle M5 yang urut waktu. k = indeks awal pencarian
// (ikut maju, supaya uji histori cukup sekali jalan). false bila data kurang
bool RangeFromBars(const MqlRates &r[], const int n, int &k, const datetime day0, double &hi, double &lo)
{
   hi = 0.0;
   lo = 0.0;
   datetime last = day0 + InpRangeEndGMT * 3600 - 1;
   while(k < n && r[k].time < day0)
      k++;
   int cnt = 0;
   for(int i = k; i < n && r[i].time <= last; i++)
   {
      if(cnt == 0)
      {
         hi = r[i].high;
         lo = r[i].low;
      }
      else
      {
         hi = MathMax(hi, r[i].high);
         lo = MathMin(lo, r[i].low);
      }
      cnt++;
   }
   if(cnt < InpRangeEndGMT * 6) // minimal separuh candle range harus ada
      return false;
   return (hi > lo);
}

// High/low candle M5 dari 00:00 GMT sampai InpRangeEndGMT. false bila data kurang
bool RangeCalc(const datetime day0, double &hi, double &lo)
{
   hi = 0.0;
   lo = 0.0;
   MqlRates r[];
   int n = CopyRates(_Symbol, PERIOD_M5, day0, day0 + InpRangeEndGMT * 3600 - 1, r);
   int k = 0;
   return (n > 0 && RangeFromBars(r, n, k, day0, hi, lo));
}

// ATR TF sinyal dari candle terakhir yang sudah close pada waktu t
double ATRAt(const datetime t)
{
   double a[];
   if(CopyBuffer(hATR, 0, t - PeriodSeconds(InpSignalTF), 1, a) != 1)
      return 0.0;
   return a[0];
}

// Sama dengan ATRAt, tapi dari array waktu + nilai ATR yang urut waktu (uji histori). k ikut maju
double ATRFromBars(const datetime &at[], const double &av[], const int na, int &k, const datetime t)
{
   datetime lim = t - PeriodSeconds(InpSignalTF);
   while(k + 1 < na && at[k + 1] <= lim)
      k++;
   if(k >= na || at[k] > lim || av[k] == EMPTY_VALUE)
      return 0.0;
   return av[k];
}

// Arah tren besar pada waktu t dari candle TF tren yang sudah close (aturan sama dengan UpdateTrend)
int TrendAtTime(const MqlRates &tr[], const double &te[], const int nt, const datetime t, bool &ready)
{
   ready = false;
   long per = PeriodSeconds(InpTrendTF);
   int  lo = 0, hi = nt - 1, j = -1;
   while(lo <= hi)
   {
      int mid = (lo + hi) / 2;
      if((long)tr[mid].time + per <= (long)t)
      {
         j  = mid;
         lo = mid + 1;
      }
      else
         hi = mid - 1;
   }
   if(j < 2 || te[j] == EMPTY_VALUE || te[j - 2] == EMPTY_VALUE || te[j] <= 0.0 || te[j - 2] <= 0.0)
      return 0;
   ready = true;
   double c = tr[j].close, e = te[j], p = te[j - 2];
   if(c > e && e > p)
      return 1;
   if(c < e && e < p)
      return -1;
   return 0;
}

// Simulasi satu hari dengan candle M1 (harga bid) m[i0..i1-1]: breakout pertama yang diizinkan aturan tren,
// lalu target 1R vs SL atau hasil saat waktu habis. EMPTY_VALUE = tidak ada trade hari itu.
double RangeSimDay(const MqlRates &m[], const int i0, const int i1, const datetime t2, const double up, const double dn,
                   const double r0, const int maxMin, const MqlRates &tr[], const double &te[], const int nt)
{
   int    fire  = -1, dir = 0;
   double entry = 0.0, sp = 0.0;
   if(r0 <= 0.0)
      return EMPTY_VALUE;
   for(int i = i0; i < i1; i++)
   {
      if(m[i].time >= t2)
         break;
      bool   ready;
      string why;
      int    td   = TrendAtTime(tr, te, nt, m[i].time, ready);
      bool   okUp = TrendRuleAllows(InpTrendRule, td, ready, 1, why);
      bool   okDn = TrendRuleAllows(InpTrendRule, td, ready, -1, why);
      double s    = (m[i].spread > 0) ? m[i].spread * _Point : 0.0;
      bool   hitUp = (okUp && m[i].high + s >= up);
      bool   hitDn = (okDn && m[i].low <= dn);
      if(hitUp && hitDn)
         return EMPTY_VALUE; // dua sisi tersentuh di candle yang sama: tidak jelas, hari ini dilewati
      if(hitUp)
      {
         dir   = 1;
         entry = MathMax(up, m[i].open + s); // Buy Stop terisi di level (atau harga buka bila gap)
         fire  = i;
         sp    = s;
         break;
      }
      if(hitDn)
      {
         dir   = -1;
         entry = MathMin(dn, m[i].open);
         fire  = i;
         sp    = s;
         break;
      }
   }
   if(fire < 0)
      return EMPTY_VALUE;
   datetime tEnd = m[fire].time + maxMin * 60;
   for(int i = fire + 1; i < i1; i++)
   {
      bool tp, sl;
      if(dir > 0)
      {
         tp = (m[i].high >= entry + r0);
         sl = (m[i].low <= entry - r0);
      }
      else
      {
         tp = (m[i].low + sp <= entry - r0);
         sl = (m[i].high + sp >= entry + r0);
      }
      if(sl)
         return -1.0; // SL dan target di candle yang sama: dianggap kena SL (perkiraan hati-hati)
      if(tp)
         return 1.0;
      if(m[i].time + 60 >= tEnd)
      {
         double g = (dir > 0) ? m[i].close - entry : entry - (m[i].close + sp);
         return MathMax(-1.0, MathMin(1.0, g / r0));
      }
   }
   return EMPTY_VALUE; // data setelah breakout belum lengkap
}

// Uji mesin range pada InpRangeDays hari histori (dijalankan saat EA mulai, diulang bila data belum siap).
// Data diambil sekali per jenis untuk seluruh periode, bukan per hari: bila histori di MT5 belum
// lengkap, EA tidak tertahan lama menunggu data hari demi hari, cukup dicoba lagi semenit kemudian.
void RangeBackfill()
{
   if(InpRangeDays <= 0)
   {
      gRgBackfilled = true;
      gRgFillNote   = "uji histori dimatikan (InpRangeDays = 0), hanya hasil live";
      return;
   }
   uint t0 = GetTickCount();
   gRgFillTries++;
   gRgFillAt  = TimeCurrent();
   gRgN       = 0;
   gRgWin     = 0;
   gRgSum     = 0.0;
   gRgSq      = 0.0;
   gRgHistN   = 0;
   gRgRecentN = 0;

   datetime now   = TimeCurrent();
   datetime today = GmtDayStart(now);
   datetime from  = today - (datetime)((long)InpRangeDays * 86400);
   datetime tfrom = from - 10 * PeriodSeconds(InpTrendTF);
   datetime afrom = from - 3 * 86400; // ATR hari pertama bisa dari candle sebelum akhir pekan
   MqlRates tr[];
   MqlRates r5[];
   MqlRates m[];
   double   te[];
   double   av[];
   datetime at[];
   int nt = CopyRates(_Symbol, InpTrendTF, tfrom, today, tr);
   int ne = CopyBuffer(hTrendEMA, 0, tfrom, today, te);
   int n5 = CopyRates(_Symbol, PERIOD_M5, from, today, r5);
   int na = CopyTime(_Symbol, InpSignalTF, afrom, today, at);
   int nv = CopyBuffer(hATR, 0, afrom, today, av);
   int nm = CopyRates(_Symbol, PERIOD_M1, from, now, m);
   if(nt <= 10 || ne != nt || n5 <= 0 || na <= 0 || nv != na || nm <= 0)
   {
      gRgBackfilled = (gRgFillTries >= 5);
      gRgFillNote   = gRgBackfilled ? "histori candle tidak tersedia, hanya hasil live" : "histori candle belum siap, dicoba lagi";
      PrintFormat("Range Asia: histori belum lengkap (tren %d/%d, M5 %d, ATR %d/%d, M1 %d), percobaan ke-%d",
                  nt, ne, n5, na, nv, nm, gRgFillTries);
      return;
   }
   int maxMin = PaperMaxMinutes();
   int okDays = 0, k5 = 0, ka = 0, km = 0;
   for(datetime d0 = from; d0 < today; d0 += 86400)
   {
      double hi, lo;
      if(!RangeFromBars(r5, n5, k5, d0, hi, lo))
         continue; // akhir pekan, libur, atau data kurang
      datetime t1 = d0 + InpRangeEndGMT * 3600;
      datetime t2 = d0 + InpRangeStopGMT * 3600;
      double a = ATRFromBars(at, av, na, ka, t1);
      if(a <= 0.0)
         continue;
      double w = hi - lo;
      if(w < InpRangeMinATR * a || w > InpRangeMaxATR * a)
         continue;
      // candle M1 hari ini: dari t1 sampai t2 + waktu tahan maksimal
      while(km < nm && m[km].time < t1)
         km++;
      datetime last = t2 + maxMin * 60;
      int      iEnd = km;
      while(iEnd < nm && m[iEnd].time <= last)
         iEnd++;
      if(iEnd <= km)
         continue;
      okDays++;
      double buf = InpRangeBufATR * a;
      double res = RangeSimDay(m, km, iEnd, t2, hi + buf, lo - buf, SLDistance(a), maxMin, tr, te, nt);
      if(res != EMPTY_VALUE)
         RangeAddResult(res, t1, true);
   }
   gRgBackfilled = (okDays > 0 || gRgFillTries >= 5);
   if(okDays > 0)
      gRgFillNote = StringFormat("diuji pada %d hari histori: %d hari ada breakout", okDays, gRgN);
   else
      gRgFillNote = gRgBackfilled ? "histori candle tidak tersedia, hanya hasil live" : "histori candle belum tersedia, dicoba lagi";
   PrintFormat("Range Asia: %s (%.1f detik)", gRgFillNote, (GetTickCount() - t0) / 1000.0);
}

// Dipanggil tiap tick. Mengembalikan arah breakout baru yang lolos aturan tren (+1/-1), atau 0
int RangeTick(const double atr, double &level)
{
   level = 0.0;
   if(!RangeOn())
   {
      gRgNote = "mesin dimatikan (InpRangeMode)";
      return 0;
   }
   datetime now  = TimeCurrent();
   datetime day0 = GmtDayStart(now);
   if(day0 != gRgDay)
   {
      gRgDay   = day0;
      gRgState = RG_WAIT;
      gRgDir   = 0;
      gRgHigh  = 0.0;
      gRgLow   = 0.0;
      gRgUp    = 0.0;
      gRgDn    = 0.0;
   }
   datetime t1 = day0 + InpRangeEndGMT * 3600;
   datetime t2 = day0 + InpRangeStopGMT * 3600;
   if(gRgState == RG_WAIT)
   {
      if(now < t1)
      {
         gRgNote = StringFormat("menunggu range Asia selesai (%02d:00 GMT)", InpRangeEndGMT);
         return 0;
      }
      double hi, lo;
      if(!RangeCalc(day0, hi, lo))
      {
         gRgState = RG_DONE;
         gRgNote  = "data candle range Asia hari ini tidak lengkap";
         return 0;
      }
      gRgHigh = hi;
      gRgLow  = lo;
      double a = ATRAt(t1);
      if(a <= 0.0)
         a = atr;
      double w = hi - lo;
      if(a <= 0.0 || w < InpRangeMinATR * a || w > InpRangeMaxATR * a)
      {
         gRgState = RG_DONE;
         gRgNote  = (a <= 0.0) ? "ATR belum siap"
                  : StringFormat("range %.1f ATR %s, hari ini dilewati", w / a,
                                 (w < InpRangeMinATR * a) ? "terlalu sempit (rawan breakout palsu)" : "terlalu lebar (harga sudah lari jauh)");
         return 0;
      }
      gRgUp    = hi + InpRangeBufATR * a;
      gRgDn    = lo - InpRangeBufATR * a;
      gRgState = RG_ARMED;
      // EA baru mulai setelah jam range: jangan kejar breakout yang sudah terjadi sebelumnya
      if(now > t1 + 120)
      {
         string w1, w2;
         bool   okUp = TrendAllows(1, w1);
         bool   okDn = TrendAllows(-1, w2);
         MqlRates m[];
         int nm = CopyRates(_Symbol, PERIOD_M1, t1, now - 60, m);
         for(int i = 0; i < nm; i++)
         {
            double s = (m[i].spread > 0) ? m[i].spread * _Point : 0.0;
            if((okUp && m[i].high + s >= gRgUp) || (okDn && m[i].low <= gRgDn))
            {
               gRgState = RG_DONE;
               gRgNote  = "breakout hari ini sudah terjadi sebelum EA aktif";
               return 0;
            }
         }
      }
   }
   if(gRgState != RG_ARMED)
      return 0;
   if(now >= t2)
   {
      gRgState = RG_DONE;
      gRgNote  = StringFormat("tidak ada breakout sampai %02d:00 GMT", InpRangeStopGMT);
      return 0;
   }
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
      return 0;
   string w1, w2;
   bool okUp = TrendAllows(1, w1);
   bool okDn = TrendAllows(-1, w2);
   gRgNote = "siap: Buy Stop " + DoubleToString(gRgUp, _Digits) + (okUp ? "" : " (mati: " + w1 + ")")
           + ", Sell Stop " + DoubleToString(gRgDn, _Digits) + (okDn ? "" : " (mati: " + w2 + ")");
   int dir = 0;
   if(okUp && tick.ask >= gRgUp)
   {
      dir   = 1;
      level = gRgUp;
   }
   else if(okDn && tick.bid <= gRgDn)
   {
      dir   = -1;
      level = gRgDn;
   }
   if(dir == 0)
      return 0;
   gRgState = RG_FIRED;
   gRgDir   = dir;
   return dir;
}

//==================================================================
// CEK SEBELUM ENTRY
//==================================================================
int CheckGates(const double atr, string &reason)
{
   // Cek murah dulu, cek berbasis histori belakangan
   if(gHalted)
   {
      reason = "KILL-SWITCH aktif (drawdown). Reset: hapus Global Variable " + gPeakKey;
      return GATE_BLOCK;
   }
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED))
   {
      reason = "Algo Trading belum diizinkan (tombol Algo Trading / centang Allow Algo Trading)";
      return GATE_BLOCK;
   }
   if(SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE) != SYMBOL_TRADE_MODE_FULL)
   {
      reason = "Simbol sedang tidak bisa ditradingkan penuh";
      return GATE_BLOCK;
   }
   if(IsWeekendWindow())
   {
      reason = "Menjelang weekend";
      return GATE_BLOCK;
   }
   if(!InSession())
   {
      reason = "Di luar jam entry: " + SessionText();
      return GATE_BLOCK;
   }
   if(CountMyPositions() >= InpMaxPositions)
   {
      reason = "Jumlah posisi maksimum sudah terbuka";
      return GATE_BLOCK;
   }
   string news;
   if(IsNewsBlackout(news))
   {
      reason = "Jeda " + news;
      return GATE_BLOCK;
   }

   double closed;
   int    entries;
   GetTodayStats(closed, entries);
   double floating        = MyFloatingPnL();
   double dayStartBalance = AccountInfoDouble(ACCOUNT_BALANCE) - closed;
   if(InpMaxDailyLossPct > 0.0 && (closed + floating) <= -dayStartBalance * InpMaxDailyLossPct / 100.0)
   {
      reason = "Batas rugi harian tercapai, lanjut besok";
      return GATE_BLOCK;
   }
   if(InpDailyEntryLimit > 0 && entries >= InpDailyEntryLimit)
   {
      reason = "Batas jumlah entry harian tercapai";
      return GATE_BLOCK;
   }
   if(InpMaxConsecLosses > 0)
   {
      datetime lastLoss;
      int losses = ConsecutiveLosses(lastLoss);
      datetime resume = lastLoss + InpCooldownMinutes * 60;
      if(losses >= InpMaxConsecLosses && TimeCurrent() < resume)
      {
         reason = StringFormat("Jeda setelah %d rugi beruntun, lanjut %s", losses, TimeToString(resume, TIME_DATE | TIME_MINUTES));
         return GATE_BLOCK;
      }
   }

   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
   {
      reason = "Belum ada harga";
      return GATE_RETRY;
   }
   double spread    = tick.ask - tick.bid;
   double maxSpread = MaxSpread(atr);
   if(spread > maxSpread)
   {
      reason = "Spread terlalu lebar (" + DoubleToString(spread, _Digits) + " > " + DoubleToString(maxSpread, _Digits) + ")";
      return GATE_RETRY;
   }
   reason = "OK";
   return GATE_OK;
}

//==================================================================
// UKURAN LOT BERDASARKAN RISIKO
//==================================================================
double LotStep()
{
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   return (step > 0.0) ? step : SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
}

// Lot terkecil yang dipakai bot: lot minimum broker atau InpMinLots (mana yang lebih besar)
double LotMin()
{
   double step = LotStep();
   double m    = MathMax(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN), InpMinLots);
   if(step <= 0.0)
      return m;
   return NormalizeDouble(MathCeil(m / step - 1e-9) * step, VolumeDigits(step));
}

// Lot terbesar: InpMaxLots (0 = hanya batas broker), tidak pernah di bawah LotMin()
double LotCap()
{
   double cap = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(InpMaxLots > 0.0)
      cap = MathMin(cap, InpMaxLots);
   return MathMax(cap, LotMin());
}

double CalcLots(const int dir, const double price, const double sl, string &why)
{
   why = "";
   double balance   = AccountInfoDouble(ACCOUNT_BALANCE);
   double riskMoney = balance * InpRiskPerTradePct / 100.0;
   string ccy       = AccountInfoString(ACCOUNT_CURRENCY);
   ENUM_ORDER_TYPE type = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;

   if(balance <= 0.0)
   {
      why = "balance kosong";
      return 0.0;
   }

   // Nilai rugi untuk 1 lot jika SL kena (dihitung oleh terminal, akurat untuk simbol apa pun)
   double pnl = 0.0;
   if(!OrderCalcProfit(type, _Symbol, 1.0, price, sl, pnl) || pnl >= 0.0)
   {
      why = "gagal menghitung nilai stop loss";
      return 0.0;
   }
   double lossPerLot = -pnl;

   double minLot = LotMin();
   double maxLot = LotCap();
   double step   = LotStep();

   double lots = MathFloor(riskMoney / lossPerLot / step + 1e-9) * step;
   if(lots < minLot)
   {
      double riskAtMin = lossPerLot * minLot;
      if(!InpAllowMinLotOverRisk)
      {
         why = StringFormat("saldo terlalu kecil: lot minimum %.2f berisiko %.2f %s (%.1f%% balance), batas Anda %.2f %s (%.1f%%)",
                            minLot, riskAtMin, ccy, 100.0 * riskAtMin / balance, riskMoney, ccy, InpRiskPerTradePct);
         return 0.0;
      }
      lots = minLot;
   }
   lots = MathMin(lots, maxLot);

   // Jangan pakai lebih dari 80% margin bebas
   double marginPerLot = 0.0;
   if(OrderCalcMargin(type, _Symbol, 1.0, price, marginPerLot) && marginPerLot > 0.0)
   {
      double freeMargin  = AccountInfoDouble(ACCOUNT_MARGIN_FREE);
      double maxByMargin = MathFloor(freeMargin * 0.8 / marginPerLot / step + 1e-9) * step;
      if(maxByMargin < minLot)
      {
         why = "margin bebas tidak cukup";
         return 0.0;
      }
      lots = MathMin(lots, maxByMargin);
   }
   return NormalizeDouble(lots, VolumeDigits(step));
}

//==================================================================
// EKSEKUSI
//==================================================================
// 1 = berhasil, 0 = gagal sementara (boleh coba lagi), -1 = jangan coba lagi
int OpenTrade(const int dir, const double atr, const string tag)
{
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
      return 0;

   double price   = (dir > 0) ? tick.ask : tick.bid;
   double minDist = MinStopDistance();
   double slDist  = MathMax(SLDistance(atr), minDist);
   double sl      = NormalizePrice((dir > 0) ? price - slDist : price + slDist);
   double tp      = 0.0;
   // Mode runner: tanpa TP di server. Di 1R (= jarak SL) sebagian ditutup, sisanya ikut tren dengan trailing
   if(InpExitMode == SGEA_EXIT_FIXED && TPDistance(atr) > 0.0)
   {
      double tpDist = MathMax(TPDistance(atr), minDist);
      tp = NormalizePrice((dir > 0) ? price + tpDist : price - tpDist);
   }

   string why;
   double lots = CalcLots(dir, price, sl, why);
   if(lots <= 0.0)
   {
      gStatus = "Sinyal " + DirName(dir) + " dilewati: " + why;
      Print(gStatus);
      return -1;
   }

   // Hasil belajar: kondisi yang terbukti sering rugi dapat lot lebih kecil
   string lnote;
   double lf = LearnLotFactor(dir, tag, lnote);
   if(lf < 1.0)
   {
      double minLot = LotMin();
      double step   = LotStep();
      double nl = (lf <= 0.0) ? minLot : MathMax(minLot, MathFloor(lots * lf / step + 1e-9) * step);
      lots = NormalizeDouble(MathMin(lots, nl), VolumeDigits(step));
   }
   gLearnNote = lnote;

   string comment = "SGEA " + tag + DirName(dir) + " " + TrendCode(dir);
   bool sent = (dir > 0) ? trade.Buy(lots, _Symbol, price, sl, tp, comment)
                         : trade.Sell(lots, _Symbol, price, sl, tp, comment);
   uint rc = trade.ResultRetcode();
   if(!sent || (rc != TRADE_RETCODE_DONE && rc != TRADE_RETCODE_DONE_PARTIAL && rc != TRADE_RETCODE_PLACED))
   {
      gStatus = "Order " + DirName(dir) + " gagal: " + trade.ResultRetcodeDescription();
      PrintFormat("%s (kode %u)", gStatus, rc);
      return 0;
   }

   string tpText = (tp > 0.0) ? DoubleToString(tp, _Digits)
                 : ((InpExitMode == SGEA_EXIT_RUNNER) ? "runner, 1R di " + DoubleToString((dir > 0) ? price + slDist : price - slDist, _Digits) : "-");
   PrintFormat("ENTRY %s%s %.2f lot @ %s | SL %s | TP %s | ATR %s%s",
               tag, DirName(dir), lots, DoubleToString(price, _Digits), DoubleToString(sl, _Digits),
               tpText, DoubleToString(atr, _Digits), (lnote != "" ? " | belajar: " + lnote : ""));
   gStatus = StringFormat("Entry %s%s %.2f lot", tag, DirName(dir), lots) + (lnote != "" ? " (" + lnote + ")" : "");
   return 1;
}

void TryExecuteSignal(const double atr)
{
   // Sinyal hanya berlaku selama candle tempat ia muncul
   if(iTime(_Symbol, gSignalTF, 0) != gSignalBarTime)
   {
      gSignalDir = 0;
      return;
   }

   string reason;
   int gate = CheckGates(atr, reason);
   if(gate != GATE_OK)
   {
      gStatus = "Sinyal " + DirName(gSignalDir) + " ditahan: " + reason;
      if(gate == GATE_BLOCK)
         gSignalDir = 0;
      return;
   }
   if(!PredAllows(gSignalDir, reason))
   {
      gStatus = "Sinyal " + gSignalTag + DirName(gSignalDir) + " dilewati: " + reason;
      Print(gStatus);
      gSignalDir = 0;
      return;
   }

   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
      return;
   double price = (gSignalDir > 0) ? tick.ask : tick.bid;
   if(MathAbs(price - gSignalPrice) > MaxChase(atr))
   {
      gStatus = "Sinyal " + DirName(gSignalDir) + " batal: harga sudah lari terlalu jauh";
      gSignalDir = 0;
      return;
   }
   // Penjaga entry: harga buruk (pucuk/dasar, ekor penolakan, lonjakan) -> tunggu, dicek lagi tiap tick
   // selama candle sinyal masih berjalan
   int guard = EntryGuard(gSignalDir, price, atr, reason);
   if(guard != GUARD_OK)
   {
      GuardRecord(guard, reason);
      gStatus = "Sinyal " + gSignalTag + DirName(gSignalDir) + " ditahan penjaga entry: " + reason;
      return;
   }
   // Belajar: mesin yang terbukti rugi tidak entry sungguhan, sinyalnya dicatat sebagai trade bayangan
   int c1, c2;
   if(LearnBlockFor(gSignalDir, gSignalTag, c1, c2, reason))
   {
      PaperOpen(PAPER_SRC_LEARN, gSignalDir, price, SLDistance(atr), c1, c2);
      gBlockLast   = gSignalTag + DirName(gSignalDir) + ": " + reason;
      gBlockLastAt = TimeCurrent();
      gStatus      = "Sinyal " + gSignalTag + DirName(gSignalDir) + " tidak dieksekusi: " + reason;
      Print(gStatus);
      gSignalDir = 0;
      return;
   }

   int res = OpenTrade(gSignalDir, atr, gSignalTag);
   if(res != 0 || ++gSignalTries >= 3)
      gSignalDir = 0;
}

//==================================================================
// MANAJEMEN POSISI: BREAK-EVEN, RUNNER & TRAILING STOP
// Mode runner (default): 1R = jarak SL awal. Saat untung 1R, sebagian
// lot ditutup (bila lot bisa dibagi, mis. 0.02 -> tutup 0.01) dan SL
// dikunci di +InpRunLockR R. Sisa posisi tanpa TP: ikut tren dengan
// trailing stop sejauh max(1R, InpRunTrailATR x ATR) sampai berbalik.
// Mode TP tetap: TP di 1R, break-even dan trailing seperti versi lama.
//==================================================================
void ModifySL(const ulong ticket, const double sl, const double tp)
{
   if(!trade.PositionModify(ticket, sl, tp))
      PrintFormat("Gagal geser SL #%I64u: %s", ticket, trade.ResultRetcodeDescription());
}

// Jarak SL awal (1R) dan lot awal posisi, dibaca dari order pembukanya lalu disimpan di cache.
// false bila belum bisa dibaca (dicoba lagi di tick berikutnya).
bool RunInfo(const ulong ticket, const long ident, const double open, const double sl, const bool isBuy,
             const double curVol, double &r0, double &vol0)
{
   r0   = 0.0;
   vol0 = 0.0;
   for(int k = 0; k < gRunN; k++)
   {
      if(gRunTicket[k] == ticket)
      {
         r0   = gRunR[k];
         vol0 = gRunVol0[k];
         return true;
      }
   }
   double firstSL = 0.0;
   if(HistorySelectByPosition(ident))
   {
      int total = HistoryDealsTotal();
      for(int i = 0; i < total; i++)
      {
         ulong d = HistoryDealGetTicket(i);
         if(d == 0 || (ENUM_DEAL_ENTRY)HistoryDealGetInteger(d, DEAL_ENTRY) != DEAL_ENTRY_IN)
            continue;
         vol0 += HistoryDealGetDouble(d, DEAL_VOLUME);
         ulong ord = (ulong)HistoryDealGetInteger(d, DEAL_ORDER);
         if(firstSL <= 0.0 && ord > 0)
            firstSL = HistoryOrderGetDouble(ord, ORDER_SL);
      }
   }
   if(firstSL > 0.0)
      r0 = MathAbs(open - firstSL);
   else if(sl > 0.0 && (isBuy ? sl < open : sl > open))
      r0 = MathAbs(open - sl); // SL belum pernah digeser ke arah untung: masih SL awal
   if(r0 <= 0.0)
      return false;
   if(vol0 <= 0.0)
      vol0 = curVol;
   gRunTicket[gRunNext] = ticket;
   gRunR[gRunNext]      = r0;
   gRunVol0[gRunNext]   = vol0;
   gRunNext = (gRunNext + 1) % RUN_CACHE;
   if(gRunN < RUN_CACHE)
      gRunN++;
   return true;
}

// Tutup sebagian lot (akun hedging: sebagian tiket itu; akun netting: order berlawanan)
bool ClosePart(const ulong ticket, const bool isBuy, const double vol)
{
   bool ok;
   if((ENUM_ACCOUNT_MARGIN_MODE)AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
      ok = trade.PositionClosePartial(ticket, vol);
   else
      ok = isBuy ? trade.Sell(vol, _Symbol, 0.0, 0.0, 0.0, "SGEA sebagian")
                 : trade.Buy(vol, _Symbol, 0.0, 0.0, 0.0, "SGEA sebagian");
   uint rc = trade.ResultRetcode();
   return (ok && (rc == TRADE_RETCODE_DONE || rc == TRADE_RETCODE_DONE_PARTIAL || rc == TRADE_RETCODE_PLACED));
}

void ManagePositions(const double atr)
{
   bool runner = (InpExitMode == SGEA_EXIT_RUNNER);
   if(!runner && !InpUseBreakEven && !InpUseTrailing)
      return;
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick))
      return;
   double minDist = MinStopDistance();
   double minStep = MathMax(0.05 * atr, 10.0 * _Point); // hindari modify terlalu sering
   static datetime partFailAt = 0;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i) || !IsMine())
         continue;

      ulong  ticket = posInfo.Ticket();
      bool   isBuy  = (posInfo.PositionType() == POSITION_TYPE_BUY);
      double open   = posInfo.PriceOpen();
      double sl     = posInfo.StopLoss();
      double tp     = posInfo.TakeProfit();
      double vol    = posInfo.Volume();
      double gain   = isBuy ? tick.bid - open : open - tick.ask;
      double r0 = 0.0, vol0 = 0.0;
      bool   run = (runner && RunInfo(ticket, posInfo.Identifier(), open, sl, isBuy, vol, r0, vol0));

      // Jarak SL baru dari harga entry ke arah untung (negatif = masih rugi), -1e9 = tidak diubah
      double lock   = -1e9;
      double tpRef  = (tp > 0.0) ? MathAbs(tp - open) : r0; // runner: target 1R
      double beTrig = InpBE_TriggerATR * atr;
      if(tpRef > 0.0 && InpBE_TriggerTP > 0.0)
         beTrig = MathMin(beTrig, InpBE_TriggerTP * tpRef);
      double beLock = MathMin(InpBE_LockATR * atr, 0.5 * beTrig);
      if(InpUseBreakEven && gain >= beTrig)
         lock = beLock;
      if(run)
      {
         if(gain >= r0)
         {
            lock = MathMax(lock, InpRunLockR * r0);                         // kunci profit di 1R
            lock = MathMax(lock, gain - MathMax(r0, InpRunTrailATR * atr)); // trailing sisa posisi
         }
      }
      else if(InpUseTrailing && gain >= InpTrailStartATR * atr)
         lock = MathMax(lock, gain - InpTrailDistATR * atr);

      if(lock > -1e8)
      {
         double newSL  = NormalizePrice(isBuy ? open + lock : open - lock);
         bool   better = isBuy ? (newSL >= sl + minStep) : (sl == 0.0 || newSL <= sl - minStep);
         double room   = isBuy ? tick.bid - newSL : newSL - tick.ask;
         if(newSL > 0.0 && better && room >= minDist)
            ModifySL(ticket, newSL, tp);
      }

      // Runner: ambil sebagian lot saat untung 1R (sekali per posisi)
      if(run && gain >= r0 && InpRunPartialPct > 0.0 && (long)TimeCurrent() - (long)partFailAt >= 10)
      {
         double step = LotStep();
         double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
         if(vol > vol0 - 0.5 * step) // belum pernah ditutup sebagian
         {
            double part = NormalizeDouble(MathFloor(vol0 * InpRunPartialPct / 100.0 / step + 1e-9) * step, VolumeDigits(step));
            bool   all  = (part >= vol - 0.5 * step);
            if(all || (part >= vmin - 1e-9 && vol - part >= vmin - 1e-9))
            {
               double pl = posInfo.Profit() + posInfo.Swap();
               bool   ok = all ? trade.PositionClose(ticket) : ClosePart(ticket, isBuy, part);
               if(ok)
               {
                  if(all)
                     PrintFormat("Posisi #%I64u ditutup di target 1R (P/L %.2f)", ticket, pl);
                  else
                     PrintFormat("Ambil sebagian #%I64u: %.2f dari %.2f lot ditutup di 1R, sisa ikut tren (SL dikunci +%.1fR)",
                                 ticket, part, vol, InpRunLockR);
                  gStatus = all ? StringFormat("Target 1R tercapai, posisi ditutup (P/L %.2f)", pl)
                                : StringFormat("Untung 1R: %.2f lot diambil, %.2f lot ikut tren dengan trailing", part, vol - part);
               }
               else
               {
                  partFailAt = TimeCurrent();
                  PrintFormat("Gagal ambil sebagian #%I64u: %s", ticket, trade.ResultRetcodeDescription());
               }
            }
         }
      }
   }
}

// Scalping: posisi yang belum kena TP dalam X menit dianggap kehabisan momentum dan ditutup.
// Mode runner: posisi yang SL-nya sudah di untung (aman) dibiarkan ikut tren sampai trailing kena.
void CheckTimeExit()
{
   if(InpMaxHoldMinutes <= 0)
      return;
   bool     runner = (InpExitMode == SGEA_EXIT_RUNNER);
   datetime now    = TimeCurrent();
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i) || !IsMine())
         continue;
      if((long)now - (long)posInfo.Time() < (long)InpMaxHoldMinutes * 60)
         continue;
      if(runner)
      {
         double psl = posInfo.StopLoss(), op = posInfo.PriceOpen();
         if(psl > 0.0 && ((posInfo.PositionType() == POSITION_TYPE_BUY) ? psl >= op : psl <= op))
            continue;
      }
      ulong  ticket = posInfo.Ticket();
      double pl     = posInfo.Profit() + posInfo.Swap();
      string what   = runner ? "belum aman" : "TP belum tercapai";
      if(trade.PositionClose(ticket))
      {
         PrintFormat("Posisi #%I64u ditutup: %s dalam %d menit (P/L %.2f)", ticket, what, InpMaxHoldMinutes, pl);
         gStatus = StringFormat("Posisi ditutup: %s dalam %d menit (P/L %.2f)", what, InpMaxHoldMinutes, pl);
      }
      else
         PrintFormat("Gagal menutup #%I64u: %s", ticket, trade.ResultRetcodeDescription());
   }
}

//==================================================================
// PANEL INFO DI CHART
//==================================================================
string ExitText()
{
   if(InpExitMode == SGEA_EXIT_FIXED)
      return "TP tetap di 1R";
   return StringFormat("runner: tutup %.0f%% lot di 1R, SL kunci +%.1fR, sisanya trailing %.1f ATR", InpRunPartialPct,
                       InpRunLockR, InpRunTrailATR);
}

// Daftar mesin yang sedang diblok belajar (kosong = tidak ada)
string BlockedText()
{
   string b = "";
   for(int c = 0; c < LEARN_BLK; c++)
      if(LearnBlocked(c))
         b += (b == "" ? "" : ", ") + gLCName[c];
   return b;
}

void UpdatePanel(const double atr)
{
   if(!InpShowPanel)
      return;
   if(IsTester() && !MQLInfoInteger(MQL_VISUAL_MODE))
      return;
   datetime now = TimeCurrent();
   if(now == gLastPanel) // maksimal sekali per detik
      return;
   gLastPanel = now;

   double closed;
   int    entries;
   GetTodayStats(closed, entries);
   double floating = MyFloatingPnL();
   double balance  = AccountInfoDouble(ACCOUNT_BALANCE);
   string ccy      = AccountInfoString(ACCOUNT_CURRENCY);
   string news;
   IsNewsBlackout(news);

   MqlTick tick;
   ZeroMemory(tick);
   double spread = 0.0;
   if(SymbolInfoTick(_Symbol, tick))
      spread = tick.ask - tick.bid;

   // Perkiraan risiko lot minimum untuk SL saat ini, supaya kelihatan apakah saldo cukup
   string minLotInfo = "-";
   if(atr > 0.0 && tick.ask > 0.0 && balance > 0.0)
   {
      double minLot = LotMin();
      double slDist = SLDistance(atr);
      double pnl    = 0.0;
      if(OrderCalcProfit(ORDER_TYPE_BUY, _Symbol, minLot, tick.ask, tick.ask - slDist, pnl) && pnl < 0.0)
         minLotInfo = StringFormat("SL ~%s -> lot %.2f berisiko %.2f %s (%.1f%% balance)%s",
                                   DoubleToString(slDist, _Digits), minLot, -pnl, ccy, -100.0 * pnl / balance,
                                   (-pnl > balance * InpRiskPerTradePct / 100.0 && !InpAllowMinLotOverRisk) ? "  >> TERLALU BESAR, EA tidak akan entry" : "");
   }

   string s = "";
   s += "SmartGoldEA v" + EA_VERSION + "  |  " + _Symbol + "  " + TfName(InpSignalTF) + "\n";
   if(gHalted) // di atas: Comment() memotong teks yang terlalu panjang
      s += "!!! KILL-SWITCH AKTIF - EA berhenti membuka posisi !!!\n";
   s += "Mode    : pullback " + TfName(InpSignalTF) + (InpUseMomentum ? " + momentum " + TfName(InpMomTF) : "")
      + (InpUseScore ? " + skor candle " + TfName(InpMomTF) : "")
      + ((InpPredict && InpUseAI) ? " + AI" : "") + (RangeOn() ? " + range Asia" : "")
      + ", " + DirModeText() + "\n";
   s += "Status  : " + gStatus + "\n";
   s += "Tren " + TfName(InpTrendTF) + " : " + gTrendText + " (" + TrendRuleText() + ")\n";
   s += "Jam     : " + SessionText() + (InSession() ? "" : "  >> di luar jam entry") + "\n";
   s += "Keluar  : " + ExitText() + "\n";
   s += "ATR     : " + DoubleToString(atr, _Digits) + "   Spread: " + DoubleToString(spread, _Digits)
      + " (maks " + DoubleToString(MaxSpread(atr), _Digits) + ")\n";
   s += ((InpExitMode == SGEA_EXIT_RUNNER) ? "1R / SL : " : "TP / SL : ")
      + DoubleToString((InpExitMode == SGEA_EXIT_RUNNER) ? SLDistance(atr) : TPDistance(atr), _Digits) + " / "
      + DoubleToString(SLDistance(atr), _Digits) + " (jarak harga dari entry)\n";
   s += StringFormat("Hari ini: P/L %.2f %s | entry %d%s | posisi %d/%d\n",
                     closed + floating, ccy, entries,
                     (InpDailyEntryLimit > 0) ? "/" + IntegerToString(InpDailyEntryLimit) : " (tanpa batas)",
                     CountMyPositions(), InpMaxPositions);
   s += StringFormat("Risiko  : %.2f%% per trade (~%.2f %s)\n", InpRiskPerTradePct, balance * InpRiskPerTradePct / 100.0, ccy);
   s += "Lot min : " + minLotInfo + "\n";
   s += StringFormat("Lot     : %.2f - %.2f per entry\n", LotMin(), LotCap());
   if(InpPredict)
   {
      s += "Otak AI : " + gPredNote + "\n";
      if(InpUseAI)
         s += "Mesin AI: " + gAINote + "\n";
   }
   if(InpGuard)
      s += StringFormat("Penjaga : sinyal ditahan hari ini: ekor %d, pucuk/dasar %d, lonjakan %d\n",
                        GuardToday(GUARD_WICK), GuardToday(GUARD_TOP), GuardToday(GUARD_SPIKE));
   if(InpLearn)
   {
      string blk = BlockedText();
      s += StringFormat("Belajar : %d trade dipelajari, ambang skor %+d", gLearnTrades, gScoreAdj)
         + (blk != "" ? ", diblok (bayangan): " + blk : "") + "\n";
   }
   if(RangeOn())
      s += "Range   : " + RangeModeText() + StringFormat(" (%d hasil, rata-rata %+.2fR)", gRgN, RangeMean()) + " | " + gRgNote + "\n";
   s += "Berita  : " + gNewsText + "\n";
   Comment(s);
}

//==================================================================
// EKSPOR DATA UNTUK DASHBOARD WEB
// File ditulis ke folder Common\Files MT5 setiap detik, lalu dibaca
// oleh dashboard/server.py di VPS. Dashboard hanya membaca, tidak bisa
// membuka atau menutup order.
//==================================================================
string JStr(const string s)
{
   string r = s;
   StringReplace(r, "\\", "\\\\");
   StringReplace(r, "\"", "\\\"");
   StringReplace(r, "\r", " ");
   StringReplace(r, "\n", " ");
   StringReplace(r, "\t", " ");
   return "\"" + r + "\"";
}

string JNum(const double v, const int digits)
{
   if(!MathIsValidNumber(v) || v == EMPTY_VALUE)
      return "null";
   return DoubleToString(v, digits);
}

string JBool(const bool b) { return b ? "true" : "false"; }

string ArenaJson()
{
   string j = ",\"arena\":{\"on\":" + JBool(InpPredict) + ",\"ready\":" + JBool(gArenaReady && gArenaHas);
   j += ",\"tf\":" + JStr(TfName(InpMomTF)) + ",\"bar\":" + IntegerToString((long)gArenaBar);
   j += ",\"fresh\":" + JBool(ArenaFresh()) + ",\"champ\":" + IntegerToString(gChamp);
   j += ",\"filter\":" + JBool(InpPredFilter) + ",\"minAcc\":" + JNum(InpPredMinAcc, 1) + ",\"minZ\":" + JNum(InpPredMinZ, 1);
   j += ",\"win\":" + IntegerToString(PRED_WIN) + ",\"d\":" + JNum(gArenaD, _Digits) + ",\"note\":" + JStr(gPredNote);
   j += ",\"ai\":{\"on\":" + JBool(InpUseAI) + ",\"minProb\":" + JNum(InpAIMinProb, 2);
   j += ",\"minConfN\":" + IntegerToString(AI_MIN_CONF_N) + ",\"note\":" + JStr(gAINote) + "}";
   j += ",\"models\":[";
   for(int m = 0; m < AM; m++)
   {
      if(m > 0)
         j += ",";
      j += "{\"name\":" + JStr(gAName[m]) + ",\"h\":" + IntegerToString(gAH[m]) + ",\"race\":" + JBool(gARace[m]);
      j += ",\"p\":" + JNum(gAP[m], 3) + ",\"trained\":" + IntegerToString(gATrained[m]);
      j += ",\"n\":" + IntegerToString(gSN[m]) + ",\"acc\":" + ((gSN[m] > 0) ? JNum(gSAcc[m], 1) : "null");
      j += ",\"n500\":" + IntegerToString(gSN500[m]) + ",\"acc500\":" + ((gSN500[m] > 0) ? JNum(gSAcc500[m], 1) : "null");
      j += ",\"neff\":" + JNum(gSNeff[m], 0) + ",\"z\":" + JNum(gSZ[m], 2);
      j += ",\"confN\":" + IntegerToString(gSConfN[m]) + ",\"confAcc\":" + ((gSConfN[m] > 0) ? JNum(gSConfAcc[m], 1) : "null");
      j += ",\"proven\":" + JBool(gSProven[m]) + ",\"recent\":[";
      for(int k = 0; k < 24 && k < gAN[m]; k++)
      {
         int ix = m * PRED_WIN + (gAPos[m] - 1 - k + PRED_WIN) % PRED_WIN;
         if(k > 0)
            j += ",";
         j += IntegerToString(gAHit[ix]);
      }
      j += "]}";
   }
   return j + "]}";
}

string GuardJson()
{
   string j = ",\"guard\":{\"on\":" + JBool(InpGuard) + ",\"wickPct\":" + JNum(InpGuardWickPct, 0);
   j += ",\"wickATR\":" + JNum(InpGuardWickATR, 2) + ",\"runATR\":" + JNum(InpGuardRunATR, 1);
   j += ",\"edgePct\":" + JNum(InpGuardEdgePct, 0) + ",\"spikeATR\":" + JNum(InpGuardSpikeATR, 1);
   j += ",\"today\":[" + IntegerToString(GuardToday(GUARD_WICK)) + "," + IntegerToString(GuardToday(GUARD_TOP));
   j += "," + IntegerToString(GuardToday(GUARD_SPIKE)) + "]";
   j += ",\"last\":" + JStr(gGuardLast) + ",\"lastAt\":" + IntegerToString((long)gGuardLastAt) + "}";
   return j;
}

string LearnJson()
{
   string j = ",\"learn\":{\"on\":" + JBool(InpLearn) + ",\"days\":" + IntegerToString(InpLearnDays);
   j += ",\"min\":" + IntegerToString(InpLearnMinTrades) + ",\"trades\":" + IntegerToString(gLearnTrades);
   j += ",\"scoreAdj\":" + IntegerToString(gScoreAdj) + ",\"note\":" + JStr(gLearnNote);
   j += ",\"block\":" + JBool(InpLearn && InpLearnBlock) + ",\"blockMin\":" + IntegerToString(InpLearnBlockMin);
   j += ",\"weakR\":" + JNum(InpLearnWeakR, 2) + ",\"blocked\":" + JStr(BlockedText());
   j += ",\"blockLast\":" + JStr(gBlockLast) + ",\"blockLastAt\":" + IntegerToString((long)gBlockLastAt);
   j += ",\"unblockLast\":" + JStr(gUnblockLast) + ",\"paper\":" + IntegerToString(PaperOpenCount(PAPER_SRC_LEARN));
   j += ",\"unN\":" + JNum(PAPER_MIN_N, 0) + ",\"unR\":" + JNum(PAPER_GOOD_R, 2);
   j += ",\"ctx\":[";
   int m = 0;
   for(int c = 0; c < LEARN_CTX; c++)
   {
      bool hasPaper = (c < LEARN_BLK && gLPN[c] > 0.0);
      if(gLCN[c] <= 0 && !hasPaper)
         continue;
      if(m > 0)
         j += ",";
      // [nama, trade, menang, rata-rata R, level, hasil bayangan (berbobot), rata-rata bayangan]
      j += "[" + JStr(gLCName[c]) + "," + IntegerToString(gLCN[c]) + "," + IntegerToString(gLCWin[c]);
      j += "," + JNum(LearnEdge(c), 2) + "," + IntegerToString(LearnLevel(c));
      j += "," + JNum(hasPaper ? gLPN[c] : 0.0, 1) + "," + (hasPaper ? JNum(PaperMean(c), 2) : "null") + "]";
      m++;
   }
   return j + "]}";
}

string RangeJson()
{
   string j = ",\"range\":{\"on\":" + JBool(RangeOn()) + ",\"mode\":" + JStr(RangeModeText());
   j += ",\"state\":" + IntegerToString(gRgState) + ",\"note\":" + JStr(gRgNote);
   j += ",\"day\":" + IntegerToString((long)gRgDay);
   j += ",\"hi\":" + JNum(gRgHigh, _Digits) + ",\"lo\":" + JNum(gRgLow, _Digits);
   j += ",\"up\":" + JNum(gRgUp, _Digits) + ",\"dn\":" + JNum(gRgDn, _Digits) + ",\"dir\":" + IntegerToString(gRgDir);
   j += ",\"n\":" + IntegerToString(gRgN) + ",\"win\":" + IntegerToString(gRgWin);
   j += ",\"avg\":" + JNum(RangeMean(), 2) + ",\"t\":" + JNum(RangeT(), 2);
   j += ",\"proven\":" + JBool(RangeProven()) + ",\"live\":" + JBool(RangeLive());
   j += ",\"histN\":" + IntegerToString(gRgHistN) + ",\"fill\":" + JStr(gRgFillNote);
   j += ",\"needN\":" + IntegerToString(RANGE_PROVE_N) + ",\"needR\":" + JNum(RANGE_PROVE_R, 2);
   j += ",\"needT\":" + JNum(RANGE_PROVE_T, 1);
   j += ",\"end\":" + IntegerToString(InpRangeEndGMT) + ",\"stop\":" + IntegerToString(InpRangeStopGMT);
   string w1, w2;
   bool   okUp = TrendAllows(1, w1), okDn = TrendAllows(-1, w2);
   j += ",\"okUp\":" + JBool(okUp) + ",\"okDn\":" + JBool(okDn) + ",\"whyUp\":" + JStr(w1) + ",\"whyDn\":" + JStr(w2);
   j += ",\"paper\":" + IntegerToString(PaperOpenCount(PAPER_SRC_RANGE)) + ",\"recent\":[";
   for(int k = 0; k < gRgRecentN; k++)
      j += (k > 0 ? "," : "") + JNum(gRgRecent[k], 2);
   return j + "]}";
}

string BuildStatusJson()
{
   int    d   = _Digits;
   double atr = GetATR();
   MqlTick tick;
   ZeroMemory(tick);
   SymbolInfoTick(_Symbol, tick);

   double closed;
   int    entries;
   GetTodayStats(closed, entries);
   double floating = MyFloatingPnL();
   double balance  = AccountInfoDouble(ACCOUNT_BALANCE);
   double equity   = AccountInfoDouble(ACCOUNT_EQUITY);
   double peak     = GlobalVariableCheck(gPeakKey) ? GlobalVariableGet(gPeakKey) : equity;
   datetime lastLoss = 0;
   int    losses   = (InpMaxConsecLosses > 0) ? ConsecutiveLosses(lastLoss) : 0;

   // Perkiraan trade berikutnya: lot dari risiko %, lalu untung di TP dan rugi di SL
   double slD = SLDistance(atr), tpD = TPDistance(atr);
   double estLots = 0.0, tpMoney = 0.0, slMoney = 0.0;
   if(atr > 0.0 && tick.ask > 0.0)
   {
      string why;
      estLots = CalcLots(1, tick.ask, tick.ask - slD, why);
      double p = 0.0;
      if(estLots > 0.0 && tpD > 0.0 && OrderCalcProfit(ORDER_TYPE_BUY, _Symbol, estLots, tick.ask, tick.ask + tpD, p))
         tpMoney = p;
      if(estLots > 0.0 && OrderCalcProfit(ORDER_TYPE_BUY, _Symbol, estLots, tick.ask, tick.ask - slD, p))
         slMoney = -p;
   }
   string newsInfo;
   bool   newsBlock = IsNewsBlackout(newsInfo);

   string j = "{\"v\":1,\"version\":\"" + EA_VERSION + "\"";
   j += ",\"time\":" + IntegerToString((long)TimeCurrent());
   // Selisih jam server terhadap GMT (detik), agar dashboard bisa menampilkan jam lokal (WIB)
   j += ",\"gmtOffset\":" + IntegerToString(GmtOffset());
   j += ",\"symbol\":" + JStr(_Symbol) + ",\"tf\":" + JStr(TfName(InpSignalTF)) + ",\"trendTf\":" + JStr(TfName(InpTrendTF));
   j += ",\"digits\":" + IntegerToString(d);

   j += ",\"account\":{\"login\":" + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN));
   j += ",\"server\":" + JStr(AccountInfoString(ACCOUNT_SERVER));
   j += ",\"currency\":" + JStr(AccountInfoString(ACCOUNT_CURRENCY));
   j += ",\"balance\":" + JNum(balance, 2) + ",\"equity\":" + JNum(equity, 2);
   j += ",\"margin\":" + JNum(AccountInfoDouble(ACCOUNT_MARGIN), 2);
   j += ",\"freeMargin\":" + JNum(AccountInfoDouble(ACCOUNT_MARGIN_FREE), 2);
   j += ",\"leverage\":" + IntegerToString(AccountInfoInteger(ACCOUNT_LEVERAGE));
   j += ",\"demo\":" + JBool(AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO) + "}";

   j += ",\"bot\":{\"status\":" + JStr(gStatus);
   j += ",\"trend\":" + JStr(gTrendText);
   j += ",\"news\":" + JStr(gNewsText);
   j += ",\"newsBlock\":" + JBool(newsBlock);
   j += ",\"halted\":" + JBool(gHalted);
   j += ",\"algo\":" + JBool(TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) != 0 && MQLInfoInteger(MQL_TRADE_ALLOWED) != 0);
   j += ",\"signal\":" + IntegerToString(gSignalDir);
   j += ",\"session\":" + JBool(InSession()) + ",\"trade24h\":" + JBool(InpSession == SGEA_SES_ALL);
   j += ",\"sessText\":" + JStr(SessionText()) + ",\"trendRule\":" + JStr(TrendRuleText());
   j += ",\"trendDir\":" + IntegerToString(gTrendDir);
   j += ",\"exit\":{\"mode\":" + JStr(InpExitMode == SGEA_EXIT_RUNNER ? "runner" : "fixed") + ",\"text\":" + JStr(ExitText());
   j += ",\"partialPct\":" + JNum(InpRunPartialPct, 0) + ",\"lockR\":" + JNum(InpRunLockR, 2);
   j += ",\"trailATR\":" + JNum(InpRunTrailATR, 2) + "}";
   j += ",\"weekend\":" + JBool(IsWeekendWindow());
   j += ",\"riskPct\":" + JNum(InpRiskPerTradePct, 2);
   j += ",\"maxDailyLossPct\":" + JNum(InpMaxDailyLossPct, 2);
   j += ",\"maxDDPct\":" + JNum(InpMaxDrawdownPct, 2);
   j += ",\"peak\":" + JNum(peak, 2);
   j += ",\"consecLosses\":" + IntegerToString(losses);
   j += ",\"maxConsecLosses\":" + IntegerToString(InpMaxConsecLosses);
   j += ",\"maxPositions\":" + IntegerToString(InpMaxPositions);
   j += ",\"slDist\":" + JNum(slD, d) + ",\"tpDist\":" + JNum(tpD, d);
   j += ",\"momentum\":" + JBool(InpUseMomentum) + ",\"momTf\":" + JStr(TfName(InpMomTF));
   if(InpUseScore)
   {
      j += ",\"score\":{\"value\":" + IntegerToString(gScoreVal) + ",\"max\":" + IntegerToString(SCORE_MAX);
      j += ",\"need\":" + IntegerToString(gScoreNeed > 0 ? gScoreNeed : InpScoreEntry);
      j += ",\"entry\":" + IntegerToString(InpScoreEntry) + ",\"idle\":" + IntegerToString(InpScoreIdle);
      j += ",\"idleMin\":" + IntegerToString(InpScoreIdleMinutes) + "}";
   }
   j += ",\"direction\":" + JStr(DirModeText()) + ",\"maxHoldMin\":" + IntegerToString(InpMaxHoldMinutes);
   if(InpUseMomentum)
   {
      bool today = (gMRDay == DayStart(TimeCurrent()));
      int  total = 0;
      for(int k = 0; k < MR_COUNT; k++)
         total += today ? gMRCount[k] : 0;
      int  breakouts = today ? total - gMRCount[MR_DATA] - gMRCount[MR_NOBREAK] : 0;
      j += ",\"radar\":{\"checked\":" + IntegerToString(total) + ",\"breakouts\":" + IntegerToString(breakouts);
      j += ",\"signals\":" + IntegerToString(today ? gMRCount[MR_SIGNAL] : 0) + ",\"rejects\":[";
      int nr = 0;
      for(int k = MR_EMA; k <= MR_TREND; k++)
      {
         if(!today || gMRCount[k] == 0)
            continue;
         j += (nr++ > 0 ? "," : "") + "[" + JStr(gMRText[k]) + "," + IntegerToString(gMRCount[k]) + "]";
      }
      j += "]}";
   }
   j += ",\"estLots\":" + JNum(estLots, 2) + ",\"tpMoney\":" + JNum(tpMoney, 2) + ",\"slMoney\":" + JNum(slMoney, 2);
   j += ",\"minLots\":" + JNum(LotMin(), 2) + ",\"maxLots\":" + JNum(LotCap(), 2);
   j += ",\"slEqTp\":" + JBool(InpSLEqualTP);
   j += ArenaJson() + GuardJson() + LearnJson() + RangeJson() + "}";

   j += ",\"market\":{\"bid\":" + JNum(tick.bid, d) + ",\"ask\":" + JNum(tick.ask, d);
   j += ",\"spread\":" + JNum(tick.ask - tick.bid, d) + ",\"maxSpread\":" + JNum(MaxSpread(atr), d);
   j += ",\"atr\":" + JNum(atr, d) + "}";

   j += ",\"today\":{\"closed\":" + JNum(closed, 2) + ",\"floating\":" + JNum(floating, 2);
   j += ",\"entries\":" + IntegerToString(entries) + ",\"maxEntries\":" + IntegerToString(InpDailyEntryLimit);
   j += ",\"dayStartBalance\":" + JNum(balance - closed, 2) + "}";

   // Semua posisi di akun (posisi manual ditandai bot=false)
   j += ",\"positions\":[";
   int np = 0;
   for(int i = 0; i < PositionsTotal() && np < 20; i++)
   {
      if(!posInfo.SelectByIndex(i))
         continue;
      int pd = (int)SymbolInfoInteger(posInfo.Symbol(), SYMBOL_DIGITS);
      if(np > 0)
         j += ",";
      j += "{\"ticket\":" + IntegerToString((long)posInfo.Ticket());
      j += ",\"symbol\":" + JStr(posInfo.Symbol());
      j += ",\"side\":" + JStr(posInfo.PositionType() == POSITION_TYPE_BUY ? "BUY" : "SELL");
      j += ",\"lots\":" + JNum(posInfo.Volume(), 2);
      j += ",\"open\":" + JNum(posInfo.PriceOpen(), pd);
      j += ",\"sl\":" + JNum(posInfo.StopLoss(), pd);
      j += ",\"tp\":" + JNum(posInfo.TakeProfit(), pd);
      j += ",\"price\":" + JNum(posInfo.PriceCurrent(), pd);
      j += ",\"profit\":" + JNum(posInfo.Profit() + posInfo.Swap(), 2);
      j += ",\"time\":" + IntegerToString((long)posInfo.Time());
      j += ",\"tag\":" + JStr(IsMine() ? TagFromComment(posInfo.Comment()) : "");
      if(IsMine() && InpExitMode == SGEA_EXIT_RUNNER)
      {
         bool   isBuy = (posInfo.PositionType() == POSITION_TYPE_BUY);
         double op = posInfo.PriceOpen(), psl = posInfo.StopLoss(), r0 = 0.0, v0 = 0.0;
         if(RunInfo(posInfo.Ticket(), posInfo.Identifier(), op, psl, isBuy, posInfo.Volume(), r0, v0) && r0 > 0.0)
         {
            double nowR = (isBuy ? posInfo.PriceCurrent() - op : op - posInfo.PriceCurrent()) / r0;
            j += ",\"r0\":" + JNum(r0, pd) + ",\"nowR\":" + JNum(nowR, 2);
            j += ",\"slR\":" + (psl > 0.0 ? JNum((isBuy ? psl - op : op - psl) / r0, 2) : "null");
            j += ",\"partial\":" + JBool(posInfo.Volume() < v0 - 0.5 * LotStep());
         }
      }
      j += ",\"bot\":" + JBool(IsMine()) + "}";
      np++;
   }
   j += "]";

   // Trade EA yang sudah ditutup dalam 30 hari: kurva P/L, riwayat, statistik.
   // Runner bisa menutup satu posisi dalam beberapa deal (sebagian + sisa): riwayat dijumlah per posisi.
   long   cTime[];
   double cCum[];
   int    ncv = 0;
   long   hPid[], hTime[], hOpenT[];
   double hNet[], hLots[], hPrice[], hOpenP[], hVol0[];
   string hSide[], hTag[], hReason[];
   int    hParts[];
   int    nh = 0;
   // Deal entry (IN) per posisi, untuk waktu, harga dan lot masuk
   long   inPos[], inTime[];
   double inPrice[], inVol[];
   string inTag[];
   int    ni = 0;
   double cum = 0.0;
   datetime now = TimeCurrent();
   if(HistorySelect(now - 30 * 86400, now + 60))
   {
      int total = HistoryDealsTotal();
      for(int i = 0; i < total; i++)
      {
         ulong t = HistoryDealGetTicket(i);
         if(t == 0 || !IsMyDeal(t))
            continue;
         ENUM_DEAL_ENTRY e = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(t, DEAL_ENTRY);
         if(e == DEAL_ENTRY_IN)
         {
            ArrayResize(inPos, ni + 1, 64);
            ArrayResize(inTime, ni + 1, 64);
            ArrayResize(inPrice, ni + 1, 64);
            ArrayResize(inVol, ni + 1, 64);
            ArrayResize(inTag, ni + 1, 64);
            inPos[ni]   = HistoryDealGetInteger(t, DEAL_POSITION_ID);
            inTime[ni]  = HistoryDealGetInteger(t, DEAL_TIME);
            inPrice[ni] = HistoryDealGetDouble(t, DEAL_PRICE);
            inVol[ni]   = HistoryDealGetDouble(t, DEAL_VOLUME);
            inTag[ni]   = TagFromComment(HistoryDealGetString(t, DEAL_COMMENT));
            ni++;
            continue;
         }
         if(e != DEAL_ENTRY_OUT && e != DEAL_ENTRY_OUT_BY && e != DEAL_ENTRY_INOUT)
            continue;
         double net = DealNet(t);
         cum += net;
         ArrayResize(cTime, ncv + 1, 64);
         ArrayResize(cCum, ncv + 1, 64);
         cTime[ncv] = HistoryDealGetInteger(t, DEAL_TIME);
         cCum[ncv]  = cum;
         ncv++;

         long pid = HistoryDealGetInteger(t, DEAL_POSITION_ID);
         int  row = -1;
         for(int q = nh - 1; q >= 0; q--)
         {
            if(hPid[q] == pid)
            {
               row = q;
               break;
            }
         }
         if(row < 0)
         {
            int ix = -1;
            for(int q = ni - 1; q >= 0; q--)
            {
               if(inPos[q] == pid)
               {
                  ix = q;
                  break;
               }
            }
            ArrayResize(hPid, nh + 1, 64);
            ArrayResize(hTime, nh + 1, 64);
            ArrayResize(hOpenT, nh + 1, 64);
            ArrayResize(hNet, nh + 1, 64);
            ArrayResize(hLots, nh + 1, 64);
            ArrayResize(hPrice, nh + 1, 64);
            ArrayResize(hOpenP, nh + 1, 64);
            ArrayResize(hVol0, nh + 1, 64);
            ArrayResize(hSide, nh + 1, 64);
            ArrayResize(hTag, nh + 1, 64);
            ArrayResize(hReason, nh + 1, 64);
            ArrayResize(hParts, nh + 1, 64);
            hPid[nh]   = pid;
            hOpenT[nh] = (ix >= 0) ? inTime[ix] : (long)0;
            hOpenP[nh] = (ix >= 0) ? inPrice[ix] : 0.0;
            hVol0[nh]  = (ix >= 0) ? inVol[ix] : 0.0;
            hTag[nh]   = (ix >= 0) ? inTag[ix] : "";
            hNet[nh]   = 0.0;
            hLots[nh]  = 0.0;
            hParts[nh] = 0;
            // Deal penutup SELL berarti posisinya BUY, dan sebaliknya
            hSide[nh]  = (HistoryDealGetInteger(t, DEAL_TYPE) == DEAL_TYPE_SELL) ? "BUY" : "SELL";
            row = nh++;
         }
         hNet[row]   += net;
         hLots[row]  += HistoryDealGetDouble(t, DEAL_VOLUME);
         hParts[row] += 1;
         hTime[row]   = HistoryDealGetInteger(t, DEAL_TIME);
         hPrice[row]  = HistoryDealGetDouble(t, DEAL_PRICE);
         hReason[row] = CloseReason(t, net, (hOpenT[row] > 0) ? hTime[row] - hOpenT[row] : (long)0);
      }
   }

   // Statistik hanya dari posisi yang sudah tutup penuh
   int    trades = 0, wins = 0;
   double grossWin = 0.0, grossLoss = 0.0;
   bool   running[];
   ArrayResize(running, nh);
   for(int i = 0; i < nh; i++)
   {
      running[i] = (hVol0[i] > 0.0 && hLots[i] < hVol0[i] - 1e-8);
      if(running[i])
      {
         hReason[i] = "Ambil sebagian (sisa masih berjalan)";
         continue;
      }
      if(hParts[i] > 1)
         hReason[i] = "Sebagian + " + hReason[i];
      trades++;
      if(hNet[i] >= 0.0)
      {
         wins++;
         grossWin += hNet[i];
      }
      else
         grossLoss -= hNet[i];
   }

   j += ",\"curve\":[";
   int curveFrom = (int)MathMax(0, ncv - 200);
   for(int i = curveFrom; i < ncv; i++)
   {
      if(i > curveFrom)
         j += ",";
      j += "[" + IntegerToString(cTime[i]) + "," + JNum(cCum[i], 2) + "]";
   }
   j += "]";

   j += ",\"history\":[";
   for(int i = nh - 1, k = 0; i >= 0 && k < 20; i--, k++)
   {
      if(k > 0)
         j += ",";
      j += "{\"time\":" + IntegerToString(hTime[i]) + ",\"side\":" + JStr(hSide[i]);
      j += ",\"lots\":" + JNum(hLots[i], 2) + ",\"price\":" + JNum(hPrice[i], d);
      j += ",\"profit\":" + JNum(hNet[i], 2);
      j += ",\"openTime\":" + IntegerToString(hOpenT[i]) + ",\"openPrice\":" + JNum(hOpenP[i], d);
      j += ",\"tag\":" + JStr(hTag[i]) + ",\"reason\":" + JStr(hReason[i]);
      j += ",\"parts\":" + IntegerToString(hParts[i]) + ",\"running\":" + JBool(running[i]) + "}";
   }
   j += "]";

   j += ",\"stats\":{\"trades\":" + IntegerToString(trades) + ",\"wins\":" + IntegerToString(wins);
   j += ",\"winRate\":" + (trades > 0 ? JNum(100.0 * wins / trades, 1) : "null");
   j += ",\"pf\":" + (grossLoss > 0.0 ? JNum(grossWin / grossLoss, 2) : "null");
   j += ",\"net\":" + JNum(cum, 2) + "}";

   // 60 candle terakhir + EMA untuk grafik
   j += ",\"candles\":[";
   MqlRates rates[];
   int nc = CopyRates(_Symbol, InpSignalTF, 0, 60, rates);
   if(nc > 0)
   {
      double ef[], es[];
      int nf = CopyBuffer(hFastEMA, 0, 0, nc, ef);
      int ns = CopyBuffer(hSlowEMA, 0, 0, nc, es);
      for(int i = 0; i < nc; i++)
      {
         if(i > 0)
            j += ",";
         j += "[" + IntegerToString((long)rates[i].time) + "," + JNum(rates[i].open, d) + "," + JNum(rates[i].high, d);
         j += "," + JNum(rates[i].low, d) + "," + JNum(rates[i].close, d);
         j += "," + (nf == nc ? JNum(ef[i], d) : "null") + "," + (ns == nc ? JNum(es[i], d) : "null") + "]";
      }
   }
   j += "]}";
   return j;
}

void WriteStatusJson()
{
   string json = BuildStatusJson();
   // Tulis ke file sementara lalu ganti nama, supaya dashboard tidak membaca file setengah jadi
   int h = FileOpen("sgea_status.tmp", FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
      return;
   FileWriteString(h, json);
   FileClose(h);
   FileMove("sgea_status.tmp", FILE_COMMON, "sgea_status.json", FILE_REWRITE | FILE_COMMON);
}

//==================================================================
// RINGKASAN BACKTEST
// Di akhir uji Strategy Tester (OnTester) hasil dihitung per posisi
// (runner bisa menutup satu posisi dalam beberapa deal), lalu ditulis
// ke Common\Files\sgea_bt_<InpBtTag>.json untuk: sgea backtest hasil.
// Tidak berjalan saat trading live.
//==================================================================
#define BT_FIELDS 6  // per kelompok: jumlah, menang, net, jumlah R, untung kotor, rugi kotor
#define BT_ALL    0  // kelompok: semua trade
#define BT_HALF   1  // paruh pertama dan kedua periode uji (2 kelompok)
#define BT_ENG    3  // per mesin (LEARN_ENG = 5 kelompok)
#define BT_DIR    8  // BUY, SELL
#define BT_EXIT   10 // per cara keluar (BT_EXITS kelompok)
#define BT_EXITS  10
#define BT_GROUPS 20

string BtExitName(const int i)
{
   switch(i)
   {
      case 0: return "SL";
      case 1: return "Kunci profit";
      case 2: return "BE";
      case 3: return "TP";
      case 4: return "Waktu habis";
      case 5: return "Tutup weekend";
      case 6: return "Ditutup bot";
      case 7: return "Stop out";
      case 8: return "Manual";
   }
   return "Lainnya";
}

int BtExitIdx(const string reason)
{
   for(int i = 0; i < BT_EXITS - 1; i++)
      if(BtExitName(i) == reason)
         return i;
   return BT_EXITS - 1;
}

// Nama file hasil: hanya huruf, angka, _ dan -
string BtSafeTag(const string s)
{
   string r = "";
   int    n = StringLen(s);
   for(int i = 0; i < n && StringLen(r) < 40; i++)
   {
      ushort c = StringGetCharacter(s, i);
      if((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-')
         r += ShortToString(c);
   }
   return (r == "") ? "manual" : r;
}

void BtAdd(double &acc[], const int g, const double net, const double r)
{
   int k = g * BT_FIELDS;
   acc[k]     += 1.0;
   acc[k + 2] += net;
   acc[k + 3] += r;
   if(net > 0.0)
   {
      acc[k + 1] += 1.0;
      acc[k + 4] += net;
   }
   else
      acc[k + 5] -= net;
}

string BtGroup(const double &acc[], const int g, const string name)
{
   int    k = g * BT_FIELDS;
   double n = acc[k];
   string j = "{";
   if(name != "")
      j += "\"name\":" + JStr(name) + ",";
   j += "\"n\":" + IntegerToString((long)n) + ",\"win\":" + IntegerToString((long)acc[k + 1]) + ",\"net\":" + JNum(acc[k + 2], 2);
   j += ",\"r\":" + ((n > 0.0) ? JNum(acc[k + 3] / n, 3) : "null");
   j += ",\"pf\":" + ((acc[k + 5] > 0.0) ? JNum(acc[k + 4] / acc[k + 5], 2) : "null") + "}";
   return j;
}

// Hari bursa (Senin-Jumat) di periode uji
int BtWeekdays(const datetime from, const datetime to)
{
   int n = 0;
   if(from <= 0 || to < from)
      return 0;
   for(datetime d = DayStart(from); d <= to; d += 86400)
   {
      MqlDateTime dt;
      TimeToStruct(d, dt);
      if(dt.day_of_week >= 1 && dt.day_of_week <= 5)
         n++;
   }
   return n;
}

// Pengaturan utama yang dipakai uji ini: sgea memeriksa preset benar-benar terpakai
string BtInputsJson()
{
   string j = ",\"in\":{\"InpTakeProfitATR\":" + JNum(InpTakeProfitATR, 2) + ",\"InpTPMinPrice\":" + JNum(InpTPMinPrice, 2);
   j += ",\"InpTPMaxPrice\":" + JNum(InpTPMaxPrice, 2) + ",\"InpSLEqualTP\":" + JBool(InpSLEqualTP);
   j += ",\"InpStopLossATR\":" + JNum(InpStopLossATR, 2) + ",\"InpExitMode\":" + IntegerToString((int)InpExitMode);
   j += ",\"InpUseBreakEven\":" + JBool(InpUseBreakEven) + ",\"InpMaxHoldMinutes\":" + IntegerToString(InpMaxHoldMinutes);
   j += ",\"InpUseScore\":" + JBool(InpUseScore) + ",\"InpUseMomentum\":" + JBool(InpUseMomentum);
   j += ",\"InpUseAI\":" + JBool(InpUseAI) + ",\"InpPredict\":" + JBool(InpPredict) + ",\"InpRangeMode\":" + IntegerToString((int)InpRangeMode);
   j += ",\"InpSession\":" + IntegerToString((int)InpSession) + ",\"InpTrendRule\":" + IntegerToString((int)InpTrendRule);
   j += ",\"InpLearn\":" + JBool(InpLearn) + ",\"InpGuard\":" + JBool(InpGuard) + ",\"InpMaxLots\":" + JNum(InpMaxLots, 2) + "}";
   return j;
}

string BtJson(const string tag, const datetime from0, const datetime to)
{
   double dep = TesterStatistics(STAT_INITIAL_DEPOSIT);
   if(dep <= 0.0)
      dep = AccountInfoDouble(ACCOUNT_BALANCE);
   HistorySelect(0, to + 86400);
   int total = HistoryDealsTotal();

   // Satu baris per posisi: deal masuk, lalu semua deal keluarnya dijumlah
   long     pId[];
   datetime pIn[], pOut[];
   double   pVol[], pOutVol[], pNet[], pRisk[];
   int      pDir[], pEng[], pExit[];
   int      np = 0;
   for(int i = 0; i < total; i++)
   {
      ulong t = HistoryDealGetTicket(i);
      if(t == 0 || !IsMyDeal(t))
         continue;
      ENUM_DEAL_ENTRY e = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(t, DEAL_ENTRY);
      if(e == DEAL_ENTRY_IN)
      {
         ArrayResize(pId, np + 1, 256);
         ArrayResize(pIn, np + 1, 256);
         ArrayResize(pOut, np + 1, 256);
         ArrayResize(pVol, np + 1, 256);
         ArrayResize(pOutVol, np + 1, 256);
         ArrayResize(pNet, np + 1, 256);
         ArrayResize(pRisk, np + 1, 256);
         ArrayResize(pDir, np + 1, 256);
         ArrayResize(pEng, np + 1, 256);
         ArrayResize(pExit, np + 1, 256);
         int    dir  = (HistoryDealGetInteger(t, DEAL_TYPE) == DEAL_TYPE_BUY) ? 1 : -1;
         double vol  = HistoryDealGetDouble(t, DEAL_VOLUME);
         double px   = HistoryDealGetDouble(t, DEAL_PRICE);
         ulong  ord  = (ulong)HistoryDealGetInteger(t, DEAL_ORDER);
         double sl   = (ord > 0) ? HistoryOrderGetDouble(ord, ORDER_SL) : 0.0;
         double risk = 0.0;
         if(sl > 0.0)
         {
            double pnl = 0.0;
            ENUM_ORDER_TYPE ot = (dir > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
            if(OrderCalcProfit(ot, _Symbol, vol, px, sl, pnl) && pnl < 0.0)
               risk = -pnl;
         }
         if(risk <= 0.0)
            risk = dep * InpRiskPerTradePct / 100.0;
         pId[np]     = HistoryDealGetInteger(t, DEAL_POSITION_ID);
         pIn[np]     = (datetime)HistoryDealGetInteger(t, DEAL_TIME);
         pOut[np]    = 0;
         pVol[np]    = vol;
         pOutVol[np] = 0.0;
         pNet[np]    = 0.0;
         pRisk[np]   = MathMax(risk, 0.01);
         pDir[np]    = dir;
         pEng[np]    = EngineIdx(TagFromComment(HistoryDealGetString(t, DEAL_COMMENT)));
         pExit[np]   = BT_EXITS - 1;
         np++;
         continue;
      }
      if(e != DEAL_ENTRY_OUT && e != DEAL_ENTRY_OUT_BY && e != DEAL_ENTRY_INOUT)
         continue;
      long pid = HistoryDealGetInteger(t, DEAL_POSITION_ID);
      int  ix  = -1;
      for(int q = np - 1; q >= 0; q--)
      {
         if(pId[q] == pid)
         {
            ix = q;
            break;
         }
      }
      if(ix < 0 || pOut[ix] > 0)
         continue;
      pNet[ix]    += DealNet(t);
      pOutVol[ix] += HistoryDealGetDouble(t, DEAL_VOLUME);
      if(pOutVol[ix] < pVol[ix] - 1e-8)
         continue; // runner: sisa posisi masih berjalan
      pOut[ix]  = (datetime)HistoryDealGetInteger(t, DEAL_TIME);
      pExit[ix] = BtExitIdx(CloseReason(t, pNet[ix], (long)pOut[ix] - (long)pIn[ix]));
   }

   datetime from = (from0 > 0) ? from0 : ((np > 0) ? pIn[0] : to);
   datetime mid  = (datetime)((long)from + ((long)to - (long)from) / 2);
   double   acc[];
   ArrayResize(acc, BT_GROUPS * BT_FIELDS);
   ArrayInitialize(acc, 0.0);
   double   sumR2 = 0.0;
   int      open  = 0;
   datetime dayT[];
   double   dayNet[];
   int      nd = 0;
   for(int i = 0; i < np; i++)
   {
      if(pOut[i] <= 0)
      {
         open++;
         continue;
      }
      double net = pNet[i];
      double r   = net / pRisk[i];
      sumR2 += r * r;
      BtAdd(acc, BT_ALL, net, r);
      BtAdd(acc, (pOut[i] < mid) ? BT_HALF : BT_HALF + 1, net, r);
      if(pEng[i] >= 0 && pEng[i] < LEARN_ENG)
         BtAdd(acc, BT_ENG + pEng[i], net, r);
      BtAdd(acc, (pDir[i] > 0) ? BT_DIR : BT_DIR + 1, net, r);
      BtAdd(acc, BT_EXIT + pExit[i], net, r);
      datetime d = DayStart(pOut[i]);
      int      k = nd - 1;
      while(k >= 0 && dayT[k] != d)
         k--;
      if(k < 0)
      {
         ArrayResize(dayT, nd + 1, 64);
         ArrayResize(dayNet, nd + 1, 64);
         dayT[nd]   = d;
         dayNet[nd] = 0.0;
         k          = nd;
         nd++;
      }
      dayNet[k] += net;
   }
   int    dWin = 0;
   double best = 0.0, worst = 0.0;
   for(int k = 0; k < nd; k++)
   {
      if(dayNet[k] > 0.0)
         dWin++;
      if(k == 0 || dayNet[k] > best)
         best = dayNet[k];
      if(k == 0 || dayNet[k] < worst)
         worst = dayNet[k];
   }

   int    k0   = BT_ALL * BT_FIELDS;
   double n    = acc[k0];
   double wins = acc[k0 + 1];
   double mean = (n > 0.0) ? acc[k0 + 3] / n : 0.0;
   double sd   = (n >= 2.0) ? MathSqrt(MathMax(0.0, (sumR2 - n * mean * mean) / (n - 1.0))) : 0.0;

   string j = "{\"ver\":" + JStr(EA_VERSION) + ",\"tag\":" + JStr(tag) + ",\"sym\":" + JStr(_Symbol);
   j += ",\"tf\":" + JStr(TfName(Period())) + ",\"from\":" + IntegerToString((long)from) + ",\"to\":" + IntegerToString((long)to);
   j += ",\"mid\":" + IntegerToString((long)mid) + ",\"dep\":" + JNum(dep, 2) + ",\"profit\":" + JNum(TesterStatistics(STAT_PROFIT), 2);
   j += ",\"dd\":" + JNum(TesterStatistics(STAT_EQUITY_DDREL_PERCENT), 2) + ",\"bdd\":" + JNum(TesterStatistics(STAT_BALANCE_DDREL_PERCENT), 2);
   j += ",\"open\":" + IntegerToString(open) + ",\"all\":" + BtGroup(acc, BT_ALL, "");
   j += ",\"avgW\":" + ((wins > 0.0) ? JNum(acc[k0 + 4] / wins, 2) : "null");
   j += ",\"avgL\":" + ((n - wins > 0.0) ? JNum(acc[k0 + 5] / (n - wins), 2) : "null");
   j += ",\"sd\":" + ((n >= 2.0) ? JNum(sd, 3) : "null");
   j += ",\"t\":" + ((sd > 1e-9) ? JNum(mean / (sd / MathSqrt(n)), 2) : "null");
   j += ",\"days\":{\"trade\":" + IntegerToString(nd) + ",\"win\":" + IntegerToString(dWin) + ",\"week\":" + IntegerToString(BtWeekdays(from, to));
   j += ",\"best\":" + ((nd > 0) ? JNum(best, 2) : "null") + ",\"worst\":" + ((nd > 0) ? JNum(worst, 2) : "null") + "}";
   j += ",\"half\":[" + BtGroup(acc, BT_HALF, "") + "," + BtGroup(acc, BT_HALF + 1, "") + "],\"eng\":[";
   for(int e = 0; e < LEARN_ENG; e++)
      j += ((e > 0) ? "," : "") + BtGroup(acc, BT_ENG + e, gLCName[e]);
   j += "],\"dir\":[" + BtGroup(acc, BT_DIR, "BUY") + "," + BtGroup(acc, BT_DIR + 1, "SELL") + "],\"exit\":[";
   bool first = true;
   for(int x = 0; x < BT_EXITS; x++)
   {
      if(acc[(BT_EXIT + x) * BT_FIELDS] <= 0.0)
         continue;
      j += (first ? "" : ",") + BtGroup(acc, BT_EXIT + x, BtExitName(x));
      first = false;
   }
   j += "]" + BtInputsJson() + "}";
   return j;
}

// Tulis ringkasan uji ke Common\Files\sgea_bt_<tag>.json (lewat file sementara, seperti status dashboard)
void BtExport()
{
   if(!IsTester() || MQLInfoInteger(MQL_OPTIMIZATION))
      return;
   string tag  = BtSafeTag(InpBtTag);
   string name = "sgea_bt_" + tag;
   string js   = BtJson(tag, gStartTime, TimeCurrent());
   int    h    = FileOpen(name + ".tmp", FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, 0, CP_UTF8);
   if(h == INVALID_HANDLE)
   {
      PrintFormat("Backtest %s: hasil tidak bisa ditulis ke Common\\Files (error %d)", tag, GetLastError());
      return;
   }
   FileWriteString(h, js);
   FileClose(h);
   if(!FileMove(name + ".tmp", FILE_COMMON, name + ".json", FILE_REWRITE | FILE_COMMON))
      PrintFormat("Backtest %s: %s.json tidak bisa disimpan (error %d)", tag, name, GetLastError());
   else
      PrintFormat("Backtest %s selesai: %.0f trade, net %.2f, PF %.2f. Hasil: Common\\Files\\%s.json", tag,
                  TesterStatistics(STAT_TRADES), TesterStatistics(STAT_PROFIT), TesterStatistics(STAT_PROFIT_FACTOR), name);
}

//==================================================================
// KUNCI INSTANCE
// Mencegah EA yang sama berjalan dua kali di satu simbol, misalnya saat
// MT5 dibuka ulang dan chart lama + chart startup sama-sama memuat EA.
// Memakai global variable sementara (hilang saat MT5 ditutup) + detak
// jantung tiap detik.
//==================================================================
bool HoldsLock()
{
   if(IsTester())
      return true;
   return (GlobalVariableCheck(gLockKey) && GlobalVariableGet(gLockKey) == gInstanceId);
}

bool AcquireLock()
{
   if(IsTester())
      return true;
   MathSrand((int)GetTickCount() ^ (int)ChartID());
   gInstanceId = 1.0 + MathRand() * 32768.0 + MathRand();
   GlobalVariableTemp(gLockKey);
   GlobalVariableTemp(gBeatKey);
   if(!GlobalVariableSetOnCondition(gLockKey, gInstanceId, 0.0))
   {
      // Kunci dipegang instance lain: ambil alih hanya bila detaknya berhenti > 15 detik
      double owner = GlobalVariableGet(gLockKey);
      double beat  = GlobalVariableGet(gBeatKey);
      if((double)TimeLocal() - beat < 15.0)
         return false;
      if(!GlobalVariableSetOnCondition(gLockKey, gInstanceId, owner))
         return false;
   }
   GlobalVariableSet(gBeatKey, (double)TimeLocal());
   return true;
}

void ReleaseLock()
{
   if(!IsTester() && gLockKey != "")
      GlobalVariableSetOnCondition(gLockKey, 0.0, gInstanceId);
}

//==================================================================
// EVENT HANDLER
//==================================================================
int OnInit()
{
   if(InpRiskPerTradePct <= 0.0 || InpRiskPerTradePct > 5.0)
   {
      Print("InpRiskPerTradePct harus di antara 0 dan 5");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpFastEMA >= InpSlowEMA)
   {
      Print("InpFastEMA harus lebih kecil dari InpSlowEMA");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpStopLossATR <= 0.0 || InpMaxPositions < 1)
   {
      Print("InpStopLossATR harus > 0 dan InpMaxPositions >= 1");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpTakeProfitATR < 0.0 || InpTPMinPrice < 0.0 || InpTPMaxPrice < 0.0 ||
      (InpTPMinPrice > 0.0 && InpTPMaxPrice > 0.0 && InpTPMinPrice > InpTPMaxPrice))
   {
      Print("Pengaturan TP salah: nilai tidak boleh negatif dan InpTPMinPrice harus <= InpTPMaxPrice");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpUseScore && (InpScoreEntry < 1 || InpScoreEntry > SCORE_MAX || InpScoreIdle < 1 || InpScoreIdle > InpScoreEntry))
   {
      Print("Ambang skor salah: 1 <= InpScoreIdle <= InpScoreEntry <= 11");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpUseMomentum && (InpMomLookback < 2 || InpMomLookback > 50))
   {
      Print("InpMomLookback harus di antara 2 dan 50");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpPredict && (InpPredMinZ < 0.0 || InpAIMinProb < 0.5 || InpAIMinProb > 0.95))
   {
      Print("Pengaturan otak AI salah: InpPredMinZ >= 0 dan InpAIMinProb antara 0.50 dan 0.95");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpGuard && (InpGuardWickPct <= 0.0 || InpGuardWickPct > 100.0 || InpGuardWickATR < 0.0 || InpGuardRunATR <= 0.0 ||
                   InpGuardEdgePct < 50.0 || InpGuardEdgePct > 100.0 || InpGuardSpikeATR <= 0.0))
   {
      Print("Pengaturan penjaga entry salah: 0 < InpGuardWickPct <= 100, 50 <= InpGuardEdgePct <= 100, nilai ATR > 0");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpRunPartialPct < 0.0 || InpRunPartialPct > 100.0 || InpRunLockR < 0.0 || InpRunLockR > 0.9 || InpRunTrailATR <= 0.0)
   {
      Print("Pengaturan runner salah: InpRunPartialPct 0-100, InpRunLockR 0-0.9, InpRunTrailATR > 0");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpLearnBlock && InpLearnBlockMin < 5)
   {
      Print("InpLearnBlockMin minimal 5 trade");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpRangeMode != SGEA_RANGE_OFF &&
      (InpRangeEndGMT < 1 || InpRangeEndGMT >= InpRangeStopGMT || InpRangeStopGMT > 23 || InpRangeMinATR <= 0.0 ||
       InpRangeMinATR >= InpRangeMaxATR || InpRangeBufATR < 0.0 || InpRangeDays < 0 || InpRangeDays > 365))
   {
      Print("Pengaturan range Asia salah: 1 <= InpRangeEndGMT < InpRangeStopGMT <= 23, 0 < InpRangeMinATR < InpRangeMaxATR, "
            + "InpRangeBufATR >= 0, InpRangeDays 0-365");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(PeriodSeconds(InpTrendTF) < PeriodSeconds(InpSignalTF))
   {
      Print("Timeframe tren harus sama atau lebih besar dari timeframe sinyal");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpTradeStartHour < 0 || InpTradeStartHour > 23 || InpTradeEndHour < 0 || InpTradeEndHour > 23 ||
      InpFridayCloseHour < 0 || InpFridayCloseHour > 23)
   {
      Print("Jam harus di antara 0 dan 23");
      return INIT_PARAMETERS_INCORRECT;
   }

   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints((ulong)InpSlippagePoints);
   trade.SetTypeFillingBySymbol(_Symbol);
   trade.LogLevel(LOG_LEVEL_ERRORS);

   hTrendEMA = iMA(_Symbol, InpTrendTF, InpTrendEMA, 0, MODE_EMA, PRICE_CLOSE);
   hFastEMA  = iMA(_Symbol, InpSignalTF, InpFastEMA, 0, MODE_EMA, PRICE_CLOSE);
   hSlowEMA  = iMA(_Symbol, InpSignalTF, InpSlowEMA, 0, MODE_EMA, PRICE_CLOSE);
   hRSI      = iRSI(_Symbol, InpSignalTF, InpRSIPeriod, PRICE_CLOSE);
   hADX      = iADX(_Symbol, InpSignalTF, InpADXPeriod);
   hATR      = iATR(_Symbol, InpSignalTF, InpATRPeriod);
   if(InpUseMomentum || InpUseScore)
   {
      hMomEMA = iMA(_Symbol, InpMomTF, InpFastEMA, 0, MODE_EMA, PRICE_CLOSE);
      hMomRSI = iRSI(_Symbol, InpMomTF, InpRSIPeriod, PRICE_CLOSE);
      hMomATR = iATR(_Symbol, InpMomTF, InpATRPeriod);
   }
   if(hTrendEMA == INVALID_HANDLE || hFastEMA == INVALID_HANDLE || hSlowEMA == INVALID_HANDLE ||
      hRSI == INVALID_HANDLE || hADX == INVALID_HANDLE || hATR == INVALID_HANDLE ||
      ((InpUseMomentum || InpUseScore) && (hMomEMA == INVALID_HANDLE || hMomRSI == INVALID_HANDLE || hMomATR == INVALID_HANDLE)))
   {
      Print("Gagal membuat indikator, error ", GetLastError());
      return INIT_FAILED;
   }

   gStartTime = TimeCurrent();
   ArenaNames();
   ArenaReset();
   if(!InpPredict)
      gPredNote = "otak AI dimatikan (InpPredict = false)";
   gAINote = !InpPredict ? "mati (otak AI dimatikan)" : (InpUseAI ? "menunggu model terbukti" : "mati (InpUseAI = false)");
   gPeakKey = "SGEA_PEAK_" + (string)InpMagic + "_" + _Symbol;
   if(IsTester())
      GlobalVariableDel(gPeakKey); // setiap backtest mulai dari nol

   gLockKey = "SGEA_LOCK_" + (string)InpMagic + "_" + _Symbol;
   gBeatKey = gLockKey + "_T";
   if(!AcquireLock())
   {
      PrintFormat("SmartGoldEA (magic %I64u) sudah berjalan di chart %s lain. Instance ini dimatikan agar tidak trading ganda.",
                  InpMagic, _Symbol);
      return INIT_FAILED;
   }
   if(!IsTester())
      EventSetTimer(1); // detak kunci + kirim data ke dashboard

   // Ingatan belajar yang tidak ada di histori akun (hasil bayangan, waktu "mulai baru")
   if(IsTester())
      LearnForget(); // setiap backtest mulai dari nol
   LearnLoad();
   gRgNote = RangeOn() ? "menunggu data" : "mesin dimatikan (InpRangeMode)";

   PrintFormat("SmartGoldEA %s aktif di %s (%s%s, %s). Risiko %.2f%%/trade, batas rugi harian %.1f%%, kill-switch %.1f%%.",
               EA_VERSION, _Symbol, TfName(InpSignalTF), (InpUseMomentum ? " + momentum " + TfName(InpMomTF) : "") + (InpUseScore ? " + skor candle" : "")
               + (InpPredict ? " + otak AI" : "") + (InpGuard ? " + penjaga entry" : "") + (RangeOn() ? " + range Asia" : ""), DirModeText(),
               InpRiskPerTradePct, InpMaxDailyLossPct, InpMaxDrawdownPct);
   Print("Jam entry: " + SessionText() + " | Tren: " + TrendRuleText() + " | Keluar: " + ExitText()
         + " | Range Asia: " + RangeModeText() + " | Belajar blok mesin rugi: " + ((InpLearn && InpLearnBlock) ? "aktif" : "mati"));
   // Kirim status sekali sekarang: versi baru langsung terlihat di dashboard dan sgea status,
   // tanpa menunggu tick pertama (yang bisa agak lama karena uji histori mesin range)
   if(InpExportDashboard && !IsTester())
      WriteStatusJson();
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   ReleaseLock();
   if(hTrendEMA != INVALID_HANDLE) IndicatorRelease(hTrendEMA);
   if(hFastEMA  != INVALID_HANDLE) IndicatorRelease(hFastEMA);
   if(hSlowEMA  != INVALID_HANDLE) IndicatorRelease(hSlowEMA);
   if(hRSI      != INVALID_HANDLE) IndicatorRelease(hRSI);
   if(hADX      != INVALID_HANDLE) IndicatorRelease(hADX);
   if(hATR      != INVALID_HANDLE) IndicatorRelease(hATR);
   if(hMomEMA   != INVALID_HANDLE) IndicatorRelease(hMomEMA);
   if(hMomRSI   != INVALID_HANDLE) IndicatorRelease(hMomRSI);
   if(hMomATR   != INVALID_HANDLE) IndicatorRelease(hMomATR);
   Comment("");
}

void OnTick()
{
   if(!HoldsLock())
      return;
   double atr = GetATR();
   if(atr <= 0.0)
   {
      gStatus = "Menunggu data ATR...";
      UpdatePanel(0.0);
      return;
   }

   UpdateKillSwitch();
   UpdateTrend();
   ManagePositions(atr);
   CheckTimeExit();
   LearnRefresh();
   PaperUpdate();

   if(IsWeekendWindow())
   {
      if(CountMyPositions() > 0)
         CloseAllMyPositions("tutup sebelum weekend");
      gSignalDir = 0;
      gStatus = "Menjelang weekend: posisi EA ditutup, tidak entry";
      UpdatePanel(atr);
      return;
   }

   // Otak AI: nilai tebakan yang hasilnya sudah ada dan buat tebakan baru di tiap candle baru
   datetime pBar  = iTime(_Symbol, InpMomTF, 0);
   bool     aiBar = false;
   if(InpPredict && pBar > 0 && pBar != gLastPredBar)
   {
      aiBar        = (gLastPredBar != 0); // candle pertama setelah EA dipasang tidak dipakai entry
      gLastPredBar = pBar;
      ArenaOnNewBar();
   }

   // Sinyal dihitung sekali per candle baru, dari candle yang baru saja close.
   // Candle pertama setelah EA dipasang dilewati supaya tidak entry dari sinyal lama.
   bool   evaluated = false;
   string sigNote   = "";
   if(gSignalDir != 0 && iTime(_Symbol, gSignalTF, 0) != gSignalBarTime)
      gSignalDir = 0; // sinyal hanya berlaku selama candle tempat ia muncul
   datetime barTime = iTime(_Symbol, InpSignalTF, 0);
   if(barTime > 0 && barTime != gLastBarTime)
   {
      bool firstBar = (gLastBarTime == 0);
      gLastBarTime  = barTime;
      if(!firstBar)
      {
         double ref;
         string note;
         int dir = ComputeSignal(atr, ref, note);
         if(dir != 0 && !DirAllowed(dir))
         {
            note = "Sinyal " + DirName(dir) + " pullback dilewati (" + DirModeText() + ")";
            dir  = 0;
         }
         gPullNote = note;
         evaluated = true;
         if(dir != 0)
         {
            gSignalDir     = dir;
            gSignalPrice   = ref;
            gSignalBarTime = barTime;
            gSignalTF      = InpSignalTF;
            gSignalTag     = "";
            gSignalTries   = 0;
            sigNote        = note;
         }
      }
   }

   if(InpUseMomentum || InpUseScore)
   {
      datetime mBar = iTime(_Symbol, InpMomTF, 0);
      if(mBar > 0 && mBar != gLastMomBar)
      {
         bool firstBar = (gLastMomBar == 0);
         gLastMomBar   = mBar;
         if(!firstBar && InpUseMomentum)
         {
            double ref;
            string note;
            int    dir = ComputeMomentumSignal(ref, note);
            string tw;
            if(dir != 0 && !DirAllowed(dir))
            {
               note = "sinyal " + DirName(dir) + " dilewati (" + DirModeText() + ")";
               dir  = 0;
               gMomReason = MR_DIR;
            }
            else if(dir != 0 && !TrendAllows(dir, tw))
            {
               note = "sinyal " + DirName(dir) + " dilewati: " + tw;
               dir  = 0;
               gMomReason = MR_TREND;
            }
            RadarAdd(gMomReason);
            gMomNote  = note;
            evaluated = true;
            if(dir != 0 && gSignalDir == 0)
            {
               gSignalDir     = dir;
               gSignalPrice   = ref;
               gSignalBarTime = mBar;
               gSignalTF      = InpMomTF;
               gSignalTag     = "MOM ";
               gSignalTries   = 0;
               sigNote        = note;
            }
         }
         if(!firstBar && InpUseScore)
         {
            double ref;
            string note;
            int    sc   = 0;
            int    need = ScoreNeed();
            int    dir  = ComputeScoreSignal(need, ref, sc, note);
            string tw;
            if(dir != 0 && !DirAllowed(dir))
            {
               note = "sinyal " + DirName(dir) + " dilewati (" + DirModeText() + ")";
               dir  = 0;
            }
            else if(dir != 0 && !TrendAllows(dir, tw))
            {
               note = "sinyal " + DirName(dir) + " dilewati: " + tw;
               dir  = 0;
            }
            gScoreNote = note;
            gScoreVal  = sc;
            gScoreNeed = need;
            evaluated  = true;
            if(dir != 0 && gSignalDir == 0)
            {
               gSignalDir     = dir;
               gSignalPrice   = ref;
               gSignalBarTime = mBar;
               gSignalTF      = InpMomTF;
               gSignalTag     = "SKOR ";
               gSignalTries   = 0;
               sigNote        = note;
            }
         }
      }
   }

   // Mesin AI: entry dari tebakan model juara (paling akhir, hanya bila belum ada sinyal lain)
   if(aiBar && InpUseAI)
   {
      double ref;
      string note;
      int    dir = ComputeAISignal(ref, note);
      string tw;
      if(dir != 0 && !DirAllowed(dir))
      {
         note = "sinyal " + DirName(dir) + " dilewati (" + DirModeText() + ")";
         dir  = 0;
      }
      else if(dir != 0 && !TrendAllows(dir, tw))
      {
         note = "sinyal " + DirName(dir) + " dilewati: " + tw;
         dir  = 0;
      }
      gAINote   = note;
      evaluated = true;
      if(dir != 0 && gSignalDir == 0)
      {
         gSignalDir     = dir;
         gSignalPrice   = ref;
         gSignalBarTime = pBar;
         gSignalTF      = InpMomTF;
         gSignalTag     = "AI ";
         gSignalTries   = 0;
         sigNote        = note;
      }
   }

   // Mesin breakout range Asia: dipantau tiap tick, maksimal 1 breakout per hari.
   // Tiap breakout selalu dicatat sebagai trade bayangan (bukti untuk mesin ini).
   if(RangeOn())
   {
      if(!gRgBackfilled && (long)TimeCurrent() - (long)gRgFillAt >= 60)
         RangeBackfill();
      double level;
      int    rdir = RangeTick(atr, level);
      if(rdir != 0)
      {
         MqlTick tk;
         double entry = SymbolInfoTick(_Symbol, tk) ? ((rdir > 0) ? tk.ask : tk.bid) : level;
         PaperOpen(PAPER_SRC_RANGE, rdir, entry, SLDistance(atr), -1, -1);
         string side = DirName(rdir);
         string head = "breakout " + side + " di " + DoubleToString(level, _Digits);
         if(!RangeLive())
            gRgNote = head + ": dicatat bayangan (mesin belum terbukti)";
         else if(!DirAllowed(rdir))
            gRgNote = head + ": dicatat bayangan (" + DirModeText() + ")";
         else if(gSignalDir != 0)
            gRgNote = head + ": dicatat bayangan (sinyal lain sedang diproses)";
         else
         {
            gRgNote        = head + ": entry sungguhan";
            gSignalDir     = rdir;
            gSignalPrice   = level;
            gSignalBarTime = iTime(_Symbol, InpMomTF, 0);
            gSignalTF      = InpMomTF;
            gSignalTag     = "RNG ";
            gSignalTries   = 0;
            sigNote        = "Sinyal " + side + " breakout range Asia " + DoubleToString(gRgLow, _Digits) + " - "
                           + DoubleToString(gRgHigh, _Digits);
         }
         Print("Range Asia: " + gRgNote);
         evaluated = true;
      }
   }

   if(evaluated)
   {
      string sum = "";
      if(InpUseScore)
         sum += " | Skor " + TfName(InpMomTF) + ": " + gScoreNote;
      if(InpUseMomentum)
         sum += " | Momentum: " + gMomNote;
      sum += " | Pullback " + TfName(InpSignalTF) + ": " + gPullNote;
      if(InpPredict && InpUseAI)
         sum += " | AI: " + gAINote;
      if(RangeOn())
         sum += " | Range: " + gRgNote;
      gStatus = (sigNote != "") ? sigNote : StringSubstr(sum, 3);
   }

   if(gSignalDir != 0)
      TryExecuteSignal(atr);

   UpdatePanel(atr);
}

// Kirim status ke dashboard tiap detik (juga saat tidak ada tick)
void OnTimer()
{
   if(!HoldsLock())
   {
      Print("SmartGoldEA: instance lain sudah mengambil alih simbol ini. Instance ini berhenti.");
      ExpertRemove();
      return;
   }
   GlobalVariableSet(gBeatKey, (double)TimeLocal());
   if(InpExportDashboard)
      WriteStatusJson();
}

// Akhir uji Strategy Tester: simpan ringkasan, lalu skor untuk optimasi (pilih "Custom max")
double OnTester()
{
   BtExport(); // ringkasan untuk: sgea backtest hasil
   double trades = TesterStatistics(STAT_TRADES);
   if(trades < 30)
      return 0.0; // terlalu sedikit trade = hasil tidak bisa dipercaya
   double pf = TesterStatistics(STAT_PROFIT_FACTOR);
   double rf = TesterStatistics(STAT_RECOVERY_FACTOR);
   return pf * rf;
}
//+------------------------------------------------------------------+
