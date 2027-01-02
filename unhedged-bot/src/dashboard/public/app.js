// Unhedged Desk: klien dashboard (tanpa framework).
const $ = (sel, root = document) => root.querySelector(sel);
const SVGNS = 'http://www.w3.org/2000/svg';

const COIN_GLYPH = { BTC: '₿', ETH: 'Ξ', SOL: '◎', CC: 'C' };
let state = null;
// /admin = halaman dengan tombol kontrol (login); selain itu tampilan publik (hanya melihat)
const BASE = location.pathname === '/admin' || location.pathname.startsWith('/admin/') ? '/admin' : '';
let serverOffset = 0; // waktu server - waktu lokal

// ---------------------------------------------------------------- format
const esc = (s) =>
  String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const isNum = (x) => typeof x === 'number' && Number.isFinite(x);
function money(x, { sign = false } = {}) {
  if (!isNum(x)) return '—';
  const s = Math.abs(x).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return (x < 0 ? '−$' : sign && x > 0 ? '+$' : '$') + s;
}
function price(x) {
  if (!isNum(x)) return '—';
  const d = x >= 1000 ? 2 : x >= 1 ? 3 : 5;
  return '$' + x.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
}
const pct = (x, d = 1) => (isNum(x) ? (x * 100).toFixed(d) + '%' : '—');
const hhmm = (t) => new Date(t).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit' });
const hhmmss = (t) => new Date(t).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
function duration(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d} hari ${h} jam` : h ? `${h} jam ${m} mnt` : `${m} mnt ${s % 60} dtk`;
}
function deltaHtml(x, text) {
  if (!isNum(x) || x === 0) return `<span class="delta">${esc(text)}</span>`;
  return `<span class="delta ${x > 0 ? 'pos' : 'neg'}"><span class="ic" aria-hidden="true">${x > 0 ? '▲' : '▼'}</span>${esc(text)}</span>`;
}

// ---------------------------------------------------------------- koneksi
function connect() {
  const es = new EventSource(BASE + '/api/stream');
  es.onmessage = (ev) => {
    try {
      render(JSON.parse(ev.data));
    } catch (e) {
      console.error(e);
    }
  };
  es.onerror = () => setStatus('bad', 'Terputus');
}

async function control(action) {
  const confirmText = {
    'cancel-all': 'Batalkan semua order milik bot?',
    'release-halt': 'Lepas rem darurat dan lanjutkan trading?',
    pause: 'Jeda trading? Semua order bot akan dibatalkan.',
  }[action];
  if (confirmText && !confirm(confirmText)) return;
  try {
    const res = await fetch(BASE + '/api/control', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-requested-with': 'dashboard' },
      body: JSON.stringify({ action }),
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    render(data.state);
    toast({ pause: 'Trading dijeda', resume: 'Trading dilanjutkan', 'cancel-all': 'Order dibatalkan', 'release-halt': 'Rem darurat dilepas' }[action]);
  } catch (e) {
    toast('Gagal: ' + e.message);
  }
}
document.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-action]');
  if (btn) control(btn.dataset.action);
});

let toastTimer;
function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 2600);
}

// ---------------------------------------------------------------- render utama
function setStatus(kind, text) {
  const p = $('#statusPill');
  p.className = 'pill ' + kind;
  p.innerHTML = `<span class="dot" aria-hidden="true"></span><span>${esc(text)}</span>`;
}

function render(s) {
  if (!s) return;
  state = s;
  serverOffset = s.now - Date.now();

  const mode = $('#modePill');
  mode.textContent = s.mode === 'LIVE' ? 'Live' : 'Simulasi';
  mode.className = 'pill ' + (s.mode === 'LIVE' ? 'is-live' : 'is-dry');

  if (s.halted) setStatus('bad', 'Dihentikan');
  else if (s.maintenance) setStatus('warn', 'Unhedged maintenance');
  else if (s.paused) setStatus('warn', 'Dijeda');
  else setStatus('ok', 'Aktif');

  $('#haltBanner').hidden = !s.halted;
  $('#haltText').textContent = s.halted ? `Rem darurat aktif: ${s.halted}` : '';

  // Tampilan publik (mis. Smart TV): sembunyikan semua tombol kontrol
  const canControl = !!s.canControl;
  document.body.classList.toggle('view-only', !canControl);
  $('#viewPill').hidden = canControl;

  const btn = $('#btnPause');
  btn.dataset.action = s.paused ? 'resume' : 'pause';
  btn.textContent = s.paused ? 'Lanjutkan Trading' : 'Jeda Trading';

  $('#brandSub').textContent = s.accountName ? `Akun ${s.accountName} · Up/Down Sniper` : 'Private Trading · Up/Down Sniper';
  document.title = s.accountName ? `Unhedged · ${s.accountName}` : 'Unhedged · Private Trading Desk';
  renderLatency(s);
  renderKpis(s);
  renderTickers(s);
  renderMarkets(s);
  renderPnl(s);
  renderParams(s);
  renderHistory(s);
  renderLearning(s);
  renderLock(s);
  renderTrial(s);
  renderLogs(s);
  $('#uptime').textContent = 'Uptime ' + duration(s.now - s.startedAt);
}

/** Bar paling atas: ping VPS -> server Unhedged & waktu respons API. */
function renderLatency(s) {
  const p = s.latency?.ping;
  const a = s.latency?.api;
  const ms = (x) => (isNum(x) ? (x < 10 ? x.toFixed(1) : Math.round(x)) + ' ms' : '—');
  let cls = 'warn';
  let label = 'Mengukur…';
  if (p && p.samples) {
    if (!isNum(p.lastMs)) [cls, label] = ['bad', 'Tidak terjangkau'];
    else if (p.lastMs < 20) [cls, label] = ['ok', 'Sangat cepat'];
    else if (p.lastMs < 80) [cls, label] = ['ok', 'Normal'];
    else [cls, label] = ['warn', 'Lambat'];
  }
  $('#pingState').className = 'ping-state ' + cls;
  $('#pingLabel').textContent = label;
  $('#pingMs').textContent = p && p.samples ? (isNum(p.lastMs) ? ms(p.lastMs) : p.error ?? 'gagal') : '—';
  const parts = [];
  if (p && isNum(p.avgMs)) parts.push(`rata-rata ${ms(p.avgMs)}`, `min ${ms(p.minMs)}`, `maks ${ms(p.maxMs)}`);
  if (p && isNum(p.lossPct) && p.lossPct > 0) parts.push(`gagal ${p.lossPct.toFixed(0)}%`);
  if (a && isNum(a.avgMs)) parts.push(`respons API ${ms(a.avgMs)}`);
  if (p?.address) parts.push(p.address);
  if (p?.at) parts.push(`diukur ${Math.max(0, Math.round((s.now - p.at) / 1000))} dtk lalu`);
  const lb = s.liveBook;
  if (lb) parts.push(lb.connected ? `⚡ order book langsung: tersambung (${lb.ready}/${lb.markets} market)` : '⚡ order book langsung: terputus, sementara memakai REST');
  $('#pingDetail').textContent = parts.join(' · ');
}

/** Semua strategi bot yang dihitung di kartu PnL, win rate & kurva (sama dengan BOT_STRATEGIES di bot.js). */
const BOT_STRATEGIES = ['sniper', 'sniper-probe', 'opener', 'late', 'cheap'];
const STRAT_LABEL = { sniper: 'sniper', 'sniper-probe': 'probe', opener: 'pembuka', late: 'akhir', cheap: 'berbalik murah' };

/** Gabungan statistik semua strategi bot dari statistik per strategi. */
function sniperStats(st) {
  const by = st.byStrategy ?? {};
  const a = by.sniper ?? { trades: 0, wins: 0, pnl: 0 };
  const b = by['sniper-probe'] ?? { trades: 0, wins: 0, pnl: 0 };
  const o = by.opener ?? { trades: 0, wins: 0, pnl: 0 };
  const l = by.late ?? { trades: 0, wins: 0, pnl: 0 };
  const c = by.cheap ?? { trades: 0, wins: 0, pnl: 0 };
  return {
    trades: a.trades + b.trades + o.trades + l.trades + c.trades,
    wins: a.wins + b.wins + o.wins + l.wins + c.wins,
    pnl: a.pnl + b.pnl + o.pnl + l.pnl + c.pnl,
    shots: a,
    probes: b,
    opener: o,
    late: l,
    cheap: c,
    legacy: by.model ?? { trades: 0, wins: 0, pnl: 0 },
  };
}

/** Kunci Profit selalu simulasi: ikut angka paling atas hanya bila bot juga simulasi, tidak pernah dicampur dengan uang asli. */
const lockCounted = (s) => (s.mode !== 'LIVE' && s.lock ? s.lock : null);

/** PnL, jumlah & kemenangan semua strategi yang dihitung di kartu paling atas dan kurva. */
function topStats(s) {
  const b = s.config.snipe ? sniperStats(s.stats) : s.stats;
  const k = lockCounted(s)?.total ?? { n: 0, wins: 0, pnl: 0 };
  return { pnl: b.pnl + k.pnl, trades: b.trades + k.n, wins: b.wins + k.wins };
}

function renderKpis(s) {
  const st = s.stats;
  const live = s.mode === 'LIVE';
  const k = lockCounted(s);
  const top = topStats(s);
  const lockNote = s.lock
    ? `<div class="legacy-note">Kunci Profit${live ? ' (simulasi, tidak dihitung)' : ''}: <b>${money(s.lock.total.pnl, { sign: true })}</b> dari ${s.lock.total.n} round · hari ini ${money(s.lock.today.pnl, { sign: true })}</div>`
    : '';
  if (s.config.snipe) {
    // Mode sniper: kartu utama = semua strategi bot; strategi lama disebut sebagai catatan
    const sn = sniperStats(st);
    $('#pnlLabel').textContent = live ? 'PnL Bot (live)' : 'PnL Bot (simulasi)';
    $('#kpiPnl').textContent = money(top.pnl, { sign: true });
    const today = st.today ? ` · hari ini ${money((st.today.botPnl ?? st.today.sniperPnl ?? 0) + (k?.today.pnl ?? 0), { sign: true })}` : '';
    $('#kpiPnlFoot').innerHTML =
      deltaHtml(top.pnl, `${sn.shots.trades} sniper + ${sn.opener.trades} pembuka${sn.late.trades ? ` + ${sn.late.trades} akhir` : ''}${sn.cheap.trades ? ` + ${sn.cheap.trades} berbalik murah` : ''}${sn.probes.trades ? ` + ${sn.probes.trades} probe` : ''}${k ? ` + ${k.total.n} kunci profit` : ''}${today}`) +
      lockNote +
      (sn.legacy.trades ? `<div class="legacy-note">Strategi lama (tidak dihitung): ${money(sn.legacy.pnl, { sign: true })} dari ${sn.legacy.trades} trade</div>` : '');
    $('#kpiWin').textContent = top.trades ? pct(top.wins / top.trades) : '—';
    $('#kpiWinFoot').textContent = top.trades ? `${top.wins} menang dari ${top.trades} (sniper + pembuka${sn.late.trades ? ' + akhir' : ''}${sn.cheap.trades ? ' + berbalik murah' : ''}${k?.total.n ? ' + kunci profit' : ''})` : 'belum ada posisi';
  } else {
    const pnl = live && isNum(s.account.dayPnl) ? s.account.dayPnl : top.pnl;
    $('#pnlLabel').textContent = live ? 'PnL Hari Ini' : 'PnL Simulasi';
    $('#kpiPnl').textContent = money(pnl, { sign: true });
    $('#kpiPnlFoot').innerHTML = deltaHtml(st.pnl, `${st.trades} trade · bot ${money(st.pnl, { sign: true })}`) + lockNote;
    $('#kpiWin').textContent = top.trades ? pct(top.wins / top.trades) : '—';
    $('#kpiWinFoot').textContent = top.trades ? `${top.wins} menang dari ${top.trades}` : 'belum ada trade';
  }

  $('#kpiAcc').textContent = pct(st.accuracy);
  $('#kpiAccFoot').textContent = `Brier ${isNum(st.brier) ? st.brier.toFixed(3) : '—'} · ${st.settled} market`;

  if (live) {
    $('#kpiBal').textContent = money(s.account.available);
    $('#kpiBalFoot').textContent = `Total ${money(s.account.total)}${s.account.username ? ' · ' + s.account.username : ''}`;
  } else {
    const a = s.account.sim;
    $('#kpiBal').textContent = money(a.available);
    $('#kpiBalFoot').innerHTML = [`Modal ${money(a.start)}`, `PnL ${money(a.pnl, { sign: true })}`, a.open > 0.005 ? `terpasang ${money(a.open)}` : '']
      .filter(Boolean)
      .map((x) => `<span class="nowrap">${x}</span>`)
      .join(' · ');
  }
  $('#balLabel').textContent = live ? 'Saldo Tersedia' : 'Saldo (simulasi)';

  const max = s.config.maxOpenExposureUsd;
  $('#kpiExp').textContent = money(s.exposureUsd + (k?.openUsd ?? 0));
  const ratio = max > 0 ? Math.min(1, s.exposureUsd / max) : 0;
  $('#expFill').style.width = (ratio * 100).toFixed(1) + '%';
  $('#expMeter').setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
  // Batas exposure hanya berlaku untuk strategi bot; Kunci Profit punya rem harian sendiri
  $('#kpiExpFoot').textContent = k?.openUsd ? `Kunci profit ${money(k.openUsd)} · lainnya ${money(s.exposureUsd)} dari batas ${money(max)}` : `Batas ${money(max)} · ${pct(ratio, 0)}`;
}

// ---------------------------------------------------------------- tickers
function renderTickers(s) {
  const root = $('#tickers');
  for (const asset of s.config.assets) {
    let card = root.querySelector(`[data-asset="${asset}"]`);
    if (!card) {
      card = document.createElement('article');
      card.className = 'ticker';
      card.dataset.asset = asset;
      card.innerHTML = `
        <div class="ticker-top">
          <span class="asset-badge"><span class="coin" aria-hidden="true">${esc(COIN_GLYPH[asset] ?? asset[0])}</span>${esc(asset)}</span>
          <span class="ticker-sub" data-src></span>
        </div>
        <div class="ticker-price" data-price>—</div>
        <div class="ticker-sub" data-change>—</div>
        <div class="spark" data-spark></div>`;
      root.appendChild(card);
    }
    const p = s.prices[asset];
    if (!p) {
      $('[data-price]', card).textContent = '—';
      $('[data-change]', card).textContent = 'Menunggu data harga…';
      continue;
    }
    const series = p.series;
    const first = series[0]?.[1];
    const change = isNum(first) && first > 0 ? p.spot / first - 1 : null;
    $('[data-price]', card).textContent = price(p.spot);
    $('[data-src]', card).textContent = p.source;
    $('[data-change]', card).innerHTML = deltaHtml(change, isNum(change) ? `${(change * 100).toFixed(2)}% · 1 jam` : '—');
    lineChart($('[data-spark]', card), series, { height: 56, spark: true, format: price });
  }
}

// ---------------------------------------------------------------- markets
function durLabel(sec) {
  if (!sec) return '5 mnt';
  return sec >= 3600 ? `${sec / 3600} jam` : `${Math.round(sec / 60)} mnt`;
}

function phaseOf(m, cfg) {
  if (m.secondsLeft <= 0) return 'Selesai';
  if (m.secondsLeft <= cfg.stopSecondsLeft) return 'Ditutup';
  if (m.secondsLeft <= cfg.tradeWhenSecondsLeft) return 'Trading';
  return 'Menunggu';
}

function renderMarkets(s) {
  const root = $('#markets');
  if (!s.markets.length) {
    root.innerHTML = `<div class="empty">Belum ada market 5 menit yang terdeteksi. Bot memindai feed setiap 30 detik.</div>`;
    return;
  }
  root.innerHTML = s.markets
    .map((m) => {
      const phase = phaseOf(m, s.config);
      const hasP = isNum(m.pUp);
      const ref = m.spot; // TWAP 60 detik ditampilkan di barisnya sendiri
      const diff = isNum(ref) && isNum(m.strike) ? ref / m.strike - 1 : null;
      const order = m.order
        ? `<span class="chip"><i style="background:var(--${m.order.side === 'up' ? 'up' : 'down'})"></i>BID ${m.order.side.toUpperCase()} ${m.order.quantity} @ ${m.order.price.toFixed(2)}${m.order.dry ? ' · sim' : ''}</span>`
        : m.hasPosition
          ? `<span class="chip">Posisi ditahan</span>`
          : '';
      return `
      <article class="market ${phase === 'Trading' ? 'is-active' : ''}">
        <div class="market-head">
          <div class="ring" data-ring data-start="${m.startMs}" data-end="${m.endMs}">
            <svg viewBox="0 0 36 36" aria-hidden="true">
              <circle class="track" cx="18" cy="18" r="16" fill="none" stroke-width="2.5"></circle>
              <circle class="prog" cx="18" cy="18" r="16" fill="none" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="100.53" stroke-dashoffset="0"></circle>
            </svg>
            <div class="ring-label" data-ring-label>—</div>
          </div>
          <div class="market-title">
            <div class="a">${esc(m.asset)} <span class="tag ${phase === 'Trading' ? 'gold' : ''}">${phase}</span><span class="tag">${esc(durLabel(m.durationSec))}</span></div>
            <div class="q" title="${esc(m.question)}">${esc(m.question)}</div>
          </div>
        </div>
        ${
          hasP
            ? `<div class="prob">
                <div class="prob-bar" role="img" aria-label="Peluang naik ${pct(m.pUp)}, turun ${pct(1 - m.pUp)}">
                  <span class="up" style="flex-basis:${(m.pUp * 100).toFixed(2)}%"></span>
                  <span class="down" style="flex-basis:${((1 - m.pUp) * 100).toFixed(2)}%"></span>
                </div>
                <div class="prob-labels">
                  <span><span class="arrow-up" aria-hidden="true">▲</span> <b>${pct(m.pUp)}</b> <span class="muted">${esc(m.upLabel)}</span></span>
                  <span><span class="muted">${esc(m.downLabel)}</span> <b>${pct(1 - m.pUp)}</b> <span class="arrow-down" aria-hidden="true">▼</span></span>
                </div>
              </div>`
            : `<div class="empty" style="padding:4px 0">${s.config.snipe ? 'Sniper aktif' : 'Model aktif'} saat sisa ≤ ${s.config.tradeWhenSecondsLeft} detik.</div>`
        }
        <div class="kv">
          <div><div class="k">Spot</div><div class="v">${price(m.spot)}</div></div>
          <div><div class="k">Acuan</div><div class="v" title="${esc(m.strikeSource ?? '')}">${price(m.strike)}</div></div>
          <div><div class="k">Selisih</div><div class="v">${isNum(diff) ? (diff >= 0 ? '+' : '') + (diff * 100).toFixed(3) + '%' : '—'}</div></div>
        </div>
        ${twapRow(m)}
        ${bookRow(m)}
        <div class="decision"><span>${esc(m.foreign ? 'Dilewati (ada order manual)' : m.decision ?? 'Menunggu window trading')}</span>${order}</div>
      </article>`;
    })
    .join('');
  tickRings();
}

/** Baris TWAP 60 detik: rata-rata resmi yang sedang berjalan (60 detik terakhir) atau perkiraan sebelum itu. */
function twapRow(m) {
  const t = m.twap;
  if (!t || !isNum(t.avg)) return '';
  const d = isNum(m.strike) && m.strike ? t.avg / m.strike - 1 : null;
  const diff = isNum(d) ? `<span class="tw-d ${d >= 0 ? 'arrow-up' : 'arrow-down'}">${d >= 0 ? '▲ +' : '▼ −'}${Math.abs(d * 100).toFixed(3)}% ${d >= 0 ? 'UP' : 'DOWN'}</span>` : '';
  const rt = t.live ? ' · real-time' : '';
  const sub = t.done
    ? `selesai · ${t.window}/${t.window} dtk · hasil versi bot: ${isNum(m.strike) ? (t.avg >= m.strike ? 'UP' : 'DOWN') : '?'}`
    : t.final
      ? `resmi berjalan · ${t.seconds}/${t.window} dtk${rt}`
      : `perkiraan · rata-rata 60 dtk terakhir${rt}`;
  const bar = t.final ? `<div class="tw-bar"><i style="width:${Math.min(100, (t.seconds / (t.window || 60)) * 100).toFixed(1)}%"></i></div>` : '';
  return `<div class="twap ${t.final ? 'final' : ''} ${t.done ? 'done' : ''}"><div class="tw-top"><span class="tw-k">TWAP 60 dtk</span><b class="tw-v">${price(t.avg)}</b>${diff}</div><div class="tw-bot"><span class="tw-s">${sub}</span></div>${bar}</div>`;
}

/** Baris harga pasar (ask terbaik) + edge model setelah fee + tanda arbitrase. */
function bookRow(m) {
  const b = m.book;
  if (!b) return '';
  const fee = isNum(m.feeRate) ? m.feeRate : 0;
  const feeModel = state?.config?.snipe?.feeModel ?? 'flat';
  const feeOf = (p) => (feeModel === 'official' ? fee * p * (1 - p) : feeModel === 'risk' ? fee * Math.min(p, 1 - p) : fee * p);
  const cell = (side, label) => {
    const ask = b[side]?.bestAsk;
    const prob = isNum(m.pUp) ? (side === 'up' ? m.pUp : 1 - m.pUp) : null;
    const edge = isNum(ask) && isNum(prob) ? prob - ask - feeOf(ask) : null;
    const edgeTxt = isNum(edge) ? `${edge >= 0 ? '+' : '−'}${Math.abs(edge * 100).toFixed(1)}¢` : '';
    return `<div><div class="k"><i class="sw sw-${side}" style="width:8px;height:8px"></i> Ask ${esc(label)}${m.bookSource === 'gateway' ? ' ⚡' : ''}</div>
      <div class="v">${isNum(ask) ? ask.toFixed(2) : '—'} ${edgeTxt ? `<span class="edge ${edge >= 0 ? 'pos' : 'neg'}">${edgeTxt}</span>` : ''}</div></div>`;
  };
  const arb = m.arb ? `<div class="arb">◆ Arbitrase: UP+DOWN = $${m.arb.costPerSet.toFixed(3)} · untung ~$${m.arb.profitPerSet.toFixed(3)}/set</div>` : '';
  return `<div class="kv kv2">${cell('up', 'UP')}${cell('down', 'DOWN')}<div><div class="k">Fee taker</div><div class="v">${feeModel === 'official' ? fee.toFixed(2) + '·p(1−p)' : (fee * 100).toFixed(1) + '%'}</div></div></div>${arb}`;
}

function tickRings() {
  const now = Date.now() + serverOffset;
  const C = 100.53;
  for (const ring of document.querySelectorAll('[data-ring]')) {
    const start = Number(ring.dataset.start);
    const end = Number(ring.dataset.end);
    const left = Math.max(0, (end - now) / 1000);
    const frac = end > start ? Math.min(1, Math.max(0, (end - now) / (end - start))) : 0;
    ring.querySelector('.prog').setAttribute('stroke-dashoffset', String(C * (1 - frac)));
    ring.classList.toggle('stop', state && left <= state.config.stopSecondsLeft);
    const m = Math.floor(left / 60);
    const sec = Math.floor(left % 60);
    ring.querySelector('[data-ring-label]').textContent = `${m}:${String(sec).padStart(2, '0')}`;
  }
}

// ---------------------------------------------------------------- chart garis (PnL & sparkline)
function niceTicks(min, max, count = 4) {
  if (min === max) {
    const pad = Math.abs(min) * 0.1 || 1;
    min -= pad;
    max += pad;
  }
  const span = max - min;
  const step0 = span / count;
  const mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => span / s <= count) ?? 10 * mag;
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(+v.toFixed(10));
  return ticks;
}

/**
 * Chart garis tunggal: garis 2px, area wash 10%, titik akhir r=4 dengan ring permukaan,
 * crosshair + tooltip saat hover/sentuh.
 */
function lineChart(el, points, { height = 240, spark = false, format = (v) => v, zero = false, tooltip } = {}) {
  el._points = points;
  el._opts = { height, spark, format, zero, tooltip };
  drawLine(el);
  if (!el._bound) {
    el._bound = true;
    const move = (ev) => {
      const r = el.getBoundingClientRect();
      el._hoverX = (ev.clientX - r.left) / r.width;
      el._hoverClient = [ev.clientX, ev.clientY];
      drawLine(el);
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerdown', move);
    el.addEventListener('pointerleave', () => {
      el._hoverX = null;
      $('#tooltip').hidden = true;
      drawLine(el);
    });
    new ResizeObserver(() => drawLine(el)).observe(el);
  }
}

function drawLine(el) {
  const pts = el._points ?? [];
  const { height, spark, format, zero, tooltip } = el._opts;
  const W = Math.max(120, el.clientWidth || 300);
  const H = height;
  const pad = spark ? { l: 2, r: 8, t: 6, b: 6 } : { l: 56, r: 64, t: 12, b: 26 };
  if (pts.length < 2) {
    el.innerHTML = `<div class="empty">${spark ? 'Mengumpulkan data…' : 'Kurva muncul setelah ada trade yang selesai.'}</div>`;
    return;
  }
  const xs = pts.map((p) => p[0]);
  const ys = pts.map((p) => p[1]);
  let yMin = Math.min(...ys, ...(zero ? [0] : []));
  let yMax = Math.max(...ys, ...(zero ? [0] : []));
  const ticks = spark ? null : niceTicks(yMin, yMax, 4);
  if (ticks) {
    yMin = ticks[0];
    yMax = ticks[ticks.length - 1];
  } else if (yMin === yMax) {
    yMin -= 1;
    yMax += 1;
  }
  const x0 = xs[0], x1 = xs[xs.length - 1];
  const sx = (x) => pad.l + ((x - x0) / (x1 - x0 || 1)) * (W - pad.l - pad.r);
  const sy = (y) => pad.t + (1 - (y - yMin) / (yMax - yMin || 1)) * (H - pad.t - pad.b);

  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join('');
  const base = zero ? sy(0) : H - pad.b;
  const area = `${line}L${sx(x1).toFixed(1)},${base.toFixed(1)}L${sx(x0).toFixed(1)},${base.toFixed(1)}Z`;
  const last = pts[pts.length - 1];

  let svg = `<svg xmlns="${SVGNS}" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Grafik garis">`;
  if (ticks) {
    for (const t of ticks) {
      const y = sy(t).toFixed(1);
      svg += `<line class="${t === 0 ? 'zero-line' : 'grid-line'}" x1="${pad.l}" x2="${W - pad.r}" y1="${y}" y2="${y}"/>`;
      svg += `<text class="axis-text" x="${pad.l - 8}" y="${y}" text-anchor="end" dominant-baseline="middle">${esc(format(t))}</text>`;
    }
    svg += `<text class="axis-text" x="${pad.l}" y="${H - 6}">${hhmm(x0)}</text>`;
    svg += `<text class="axis-text" x="${W - pad.r}" y="${H - 6}" text-anchor="end">${hhmm(x1)}</text>`;
  }
  svg += `<path d="${area}" fill="var(--series-pnl)" fill-opacity="0.1"/>`;
  svg += `<path d="${line}" fill="none" stroke="var(--series-pnl)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  svg += `<circle cx="${sx(last[0])}" cy="${sy(last[1])}" r="4" fill="var(--series-pnl)" stroke="var(--surface-1)" stroke-width="2"/>`;
  if (!spark) {
    svg += `<text class="axis-text" x="${sx(last[0]) + 10}" y="${sy(last[1])}" dominant-baseline="middle" style="fill:var(--text-primary);font-weight:600">${esc(format(last[1]))}</text>`;
  }

  if (el._hoverX !== null && el._hoverX !== undefined) {
    const targetX = x0 + ((el._hoverX * W - pad.l) / (W - pad.l - pad.r)) * (x1 - x0);
    let idx = 0;
    for (let i = 1; i < pts.length; i++) if (Math.abs(pts[i][0] - targetX) < Math.abs(pts[idx][0] - targetX)) idx = i;
    const p = pts[idx];
    const cx = sx(p[0]);
    svg += `<line class="crosshair" x1="${cx}" x2="${cx}" y1="${pad.t}" y2="${H - pad.b}"/>`;
    svg += `<circle cx="${cx}" cy="${sy(p[1])}" r="5" fill="var(--series-pnl)" stroke="var(--surface-1)" stroke-width="2"/>`;
    const tt = $('#tooltip');
    tt.innerHTML = tooltip ? tooltip(p, idx) : `<div class="tt-k">${hhmmss(p[0])}</div><div><b>${esc(format(p[1]))}</b></div>`;
    tt.hidden = false;
    const [cxp, cyp] = el._hoverClient;
    const w = tt.offsetWidth;
    tt.style.left = Math.min(window.innerWidth - w - 8, cxp + 14) + 'px';
    tt.style.top = Math.max(8, cyp - 44) + 'px';
  }
  svg += '</svg>';
  el.innerHTML = svg;
}

// ---------------------------------------------------------------- PnL, parameter, riwayat, log
function renderPnl(s) {
  const onlySniper = !!s.config.snipe;
  // tradeHistory = posisi terbaru dari riwayat yang lebih panjang: dipakai bila lebih lengkap daripada 200 market terakhir
  const counted = (list) => (list ?? []).filter((h) => h.trade && (!onlySniper || BOT_STRATEGIES.includes(h.trade.strategy)));
  const fromHistory = counted(s.history);
  const fromTrades = counted(s.tradeHistory);
  const trades = (fromTrades.length > fromHistory.length ? fromTrades : fromHistory)
    .map((h) => ({ ts: h.ts, asset: h.asset, pnl: h.trade.pnl, text: `${h.trade.side.toUpperCase()} @ ${h.trade.price.toFixed(2)}` }))
    .concat((lockCounted(s)?.recent ?? []).map((r) => ({ ts: r.endMs, asset: r.asset, pnl: r.pnl, text: `kunci profit${r.locked ? ' 🔒' : ''}` })))
    .sort((a, b) => a.ts - b.ts);
  // Mulai dari PnL sebelum posisi pertama yang masih tersimpan, agar ujung kurva selalu sama dengan kartu paling atas
  const before = topStats(s).pnl - trades.reduce((a, t) => a + t.pnl, 0);
  const start = Math.abs(before) < 0.01 ? 0 : before;
  let cum = start;
  const pts = trades.map((t) => [t.ts, (cum += t.pnl)]);
  if (pts.length) pts.unshift([pts[0][0] - 60_000, start]);
  $('#pnlNote').textContent = trades.length ? `${trades.length} posisi · ${s.mode === 'LIVE' ? 'live' : 'simulasi'}` : '—';
  lineChart($('#pnlChart'), pts, {
    height: 260,
    zero: true,
    format: (v) => money(v, { sign: true }),
    tooltip: (p, i) => {
      const h = trades[i - 1];
      if (!h) return `<div class="tt-k">Awal</div><div><b>${money(start, { sign: true })}</b></div>`;
      return `<div class="tt-k">${hhmm(h.ts)} · ${esc(h.asset)} · ${esc(h.text)}</div>
              <div>Trade <b>${money(h.pnl, { sign: true })}</b> · Kumulatif <b>${money(p[1], { sign: true })}</b></div>`;
    },
  });
}

function renderParams(s) {
  const c = s.config;
  const t = s.stats.today;
  const sn = c.snipe;
  const rows = sn
    ? [
        ['Strategi', 'Sniper akhir round'],
        ['Jendela tembak', `sisa ${c.tradeWhenSecondsLeft}s → ${c.stopSecondsLeft}s`],
        ['Peluang minimal', pct(sn.minProb, 0)],
        ['Harga beli maks.', sn.maxPrice.toFixed(2)],
        ['Harga murah', sn.cheapPrice > 0 ? `< ${sn.cheapPrice.toFixed(2)} hanya bila yakin ≥ ${pct(sn.cheapMinProb, 1)}` : 'tanpa syarat tambahan'],
        ['Untung minimal', (sn.minEv * 100).toFixed(1) + '¢ / kontrak'],
        ['Modal per tembakan', `${money(sn.usd)} – ${money(sn.maxUsd)} (dinamis)`],
        ['Untung minimal / tembakan', sn.minProfitUsd > 0 ? `${money(sn.minProfitUsd)} (modal dinaikkan, maks ${money(sn.minProfitMaxUsd)})` : 'mati'],
        ['Saat hasil terkunci', `${money(sn.lockedUsd ?? sn.usd)} (jarak aman ≥ ${sn.lockZ ?? '-'}σ)`],
        [
          'Naikkan taruhan',
          sn.trust?.trusted ? 'aktif (sniper terbukti untung)' : `belum: ${sn.trust?.reason ?? '-'}`,
        ],
        ['Model fee', sn.feeModel === 'official' ? 'resmi Unhedged' : sn.feeModel === 'risk' ? 'risk-shaped' : 'flat (konservatif)'],
        ['Probe tiap round', sn.probeEveryRound ? 'aktif (1 kontrak)' : 'mati'],
        [
          'Peluang terdeteksi',
          sn.scan && sn.scan.rounds
            ? `${sn.scan.eligible} peluang dari ${sn.scan.rounds} round (${sn.scan.eligibleWithSeller} ada penjual saat yakin)`
            : 'menunggu data round',
        ],
        ['Rem harian', sn.maxLossesPerDay > 0 ? `${t ? t.snipeLosses : 0} / ${sn.maxLossesPerDay} kalah` : 'tidak ada'],
        ['Target harian', sn.dailyTarget > 0 ? money(sn.dailyTarget) : 'tidak ada'],
        ['Hari ini', t ? `${t.botTrades ?? t.sniperTrades ?? 0} posisi · ${money(t.botPnl ?? t.sniperPnl ?? 0, { sign: true })}${t.openerPnl || t.latePnl || t.cheapPnl ? ` (${[t.openerPnl ? `pembuka ${money(t.openerPnl, { sign: true })}` : '', t.latePnl ? `akhir ${money(t.latePnl, { sign: true })}` : '', t.cheapPnl ? `berbalik murah ${money(t.cheapPnl, { sign: true })}` : ''].filter(Boolean).join(', ')})` : ''}` : '—'],
        [
          'Pembeli akhir',
          sn.late
            ? `aktif · ${money(sn.late.usd)} · untung ≥ ${(sn.late.minEdge * 100).toFixed(0)}¢ · harga ${sn.late.minPrice.toFixed(2)}–${sn.late.maxPrice.toFixed(2)} · sisa ${sn.late.maxSec}→${sn.late.minSec}s · ${sn.late.assets.join(', ')}`
            : 'mati',
        ],
        ['Aset', c.assets.join(' · ')],
        ['Market', (c.durations ?? [300]).map(durLabel).join(' · ')],
      ]
    : [
        ['Strategi', 'Model (lama)'],
        ['Aset', c.assets.join(' · ')],
        ['Maks. per order', money(c.maxOrderUsd)],
        ['Batas exposure', money(c.maxOpenExposureUsd)],
        ['Rem rugi harian', money(c.maxDailyLossUsd)],
        ['Edge minimal', (c.minEdge * 100).toFixed(0) + '¢'],
        ['Fraksi Kelly', c.kellyFraction],
        ['Mulai trading', `sisa ≤ ${c.tradeWhenSecondsLeft}s`],
        ['Tutup order', `sisa ≤ ${c.stopSecondsLeft}s`],
        ['Pengali volatilitas', `×${c.sigmaMultiplier}`],
      ];
  $('#params').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
}

/** Meter win rate dengan penanda titik impas (bar tunggal + garis penanda). */
function winMeter(g) {
  if (!g.n) return '<span class="muted-txt">belum ada</span>';
  const w = Math.max(0, Math.min(1, g.winrate));
  const b = Math.max(0, Math.min(1, g.breakeven ?? 0));
  const above = g.winrate >= g.breakeven;
  return `<div class="wm" role="img" aria-label="Menang ${pct(g.winrate)}, impas ${pct(g.breakeven)}">
      <div class="wm-track"><span class="wm-fill" style="width:${(w * 100).toFixed(1)}%"></span><i class="wm-mark" style="left:${(b * 100).toFixed(1)}%"></i></div>
      <div class="wm-txt"><b>${pct(g.winrate, 0)}</b> <span class="muted-txt">/ impas ${pct(g.breakeven, 0)}</span> <span class="ic ${above ? 'pos' : 'neg'}" aria-hidden="true">${above ? '▲' : '▼'}</span></div>
    </div>`;
}

function learnRows(groups) {
  return groups
    .map((g) => {
      const status = g.blocked
        ? '<span class="st st-bad"><i aria-hidden="true">■</i> Diblokir</span>'
        : g.n
          ? '<span class="st st-ok"><i aria-hidden="true">●</i> Aktif</span>'
          : '<span class="muted-txt">—</span>';
      const mobileTag = g.blocked ? '<div class="st st-bad only-mobile"><i aria-hidden="true">■</i> Diblokir</div>' : '';
      return `<tr><td class="nowrap">${esc(g.key)}${mobileTag}</td><td class="num">${g.n}</td><td>${winMeter(g)}</td><td class="num">${g.n ? deltaHtml(g.pnl, money(g.pnl, { sign: true })) : '—'}</td><td>${status}</td></tr>`;
    })
    .join('');
}

function renderLearning(s) {
  const L = s.learning;
  if (!L) return;
  $('#learnNote').textContent = L.enabled
    ? `${L.markets} market · ${L.total.n} trade · ROI ${pct(L.total.roi)}`
    : 'Pembelajaran dimatikan (ADAPTIVE=false)';
  $('#learnTime').innerHTML = learnRows(L.byTime);
  $('#learnAsset').innerHTML = L.byAsset.length ? learnRows(L.byAsset) : `<tr><td colspan="5" class="muted-txt">Belum ada trade.</td></tr>`;
  $('#learnCalib').innerHTML = L.calibration
    .map((c) => {
      const state = c.active
        ? c.k < 0.95
          ? 'terlalu yakin → dikoreksi'
          : c.k > 1.05
            ? 'kurang yakin → dipertegas'
            : 'sudah tepat'
        : `mengumpulkan data ${c.n}/${L.minCalibrationSamples}`;
      return `<div class="calib-item ${c.active ? 'on' : ''}">
        <div class="k">Sisa ${c.checkpoint} dtk</div>
        <div class="v">${c.active ? 'k = ' + c.k.toFixed(2) : '—'}</div>
        <div class="d">${esc(state)}</div>
      </div>`;
    })
    .join('');
}

function renderLock(s) {
  const k = s.lock;
  $('#lockCard').hidden = !k;
  if (!k) return;
  $('#lockNote').textContent = `selalu simulasi · ${k.book ? 'order book langsung' : 'order book belum tersambung'}`;
  const t = k.total;
  const rows = [
    ['PnL hari ini', deltaHtml(k.today.pnl, money(k.today.pnl, { sign: true })) + ` (${k.today.n} round)`],
    ['PnL total', deltaHtml(t.pnl, money(t.pnl, { sign: true })) + ` (${t.n} round)`],
    ['Round untung', t.n ? `${pct(t.wins / t.n, 0)} (${t.wins}/${t.n})` : '—'],
    ['Berhasil terkunci', t.n ? `${pct(t.locked / t.n, 0)} · ${money(t.lockedPnl, { sign: true })}` : '—'],
    ['Tidak sempat terkunci', t.n ? `${t.n - t.locked} round · ${money(t.openPnl, { sign: true })}` : '—'],
    ['Modal kaki 1', `maks ${money(k.usd)} per round`],
    ['Modal total per round', `${t.n ? `rata² ${money(t.cost / t.n)} · ` : ''}maks ±$${Math.round(k.maxRoundUsd)}`],
    ['Incaran untung', k.targetUsd > 0 ? `≥ ${money(k.targetUsd)} per round` : 'kunci secepatnya'],
    ['Rem rugi harian', k.maxDailyLossUsd > 0 ? money(k.maxDailyLossUsd) : 'tidak ada'],
    ['Aset', esc(k.assets.join(' · '))],
    ['Tidak membeli (24 jam)', k.skipped.length ? esc(`${k.skipped.reduce((a, x) => a + x.n, 0)} round · ${k.skipped[0].text}`) : '—'],
  ];
  $('#lockStats').innerHTML = rows.map(([a, b]) => `<dt>${esc(a)}</dt><dd>${b}</dd>`).join('');
  const ask = (x) => (isNum(x) ? x.toFixed(2) : '—');
  $('#lockNow').innerHTML =
    k.markets
      .map((m) => `<tr><td>${esc(m.asset)} <span class="muted-txt">${m.left}s</span></td><td class="num">${isNum(m.p) ? pct(m.p, 0) : '—'}</td><td class="num">${ask(m.up)} / ${ask(m.dn)}</td><td>${esc(m.state)}</td></tr>`)
      .join('') || '<tr><td colspan="4" class="muted-txt">Menunggu round berikutnya.</td></tr>';
  const shown = k.recent.length;
  $('#lockCount').textContent = t.n > shown ? `${shown} round terakhir dari ${t.n}` : '';
  $('#lockHelp').textContent =
    s.mode === 'LIVE'
      ? 'Tidak pernah dicampur dengan PnL & saldo uang asli di kartu paling atas.'
      : 'Karena bot juga sedang simulasi, hasilnya ikut dihitung di PnL, win rate & saldo paling atas.';
  const row = (r, main, note) =>
    `<tr><td>${esc(r.asset)}<small>${hhmm(r.endMs)}</small></td><td>${r.legs
      .map((l) => `<div class="leg">${esc(`${l.side.toUpperCase()} ${l.qty} @ ${l.price.toFixed(2)}`)}<small>${hhmmss(r.endMs - l.left * 1000)} · ${money(l.cost)}</small></div>`)
      .join('')}</td><td class="num">${main}<small>${esc(note)}</small></td></tr>`;
  $('#lockRecent').innerHTML =
    k.open
      .map((r) => (r.locked ? row(r, money(r.worst, { sign: true }), '🔒 sudah pasti') : row(r, '⏳ berjalan', 'belum terkunci')))
      .concat(k.recent.map((r) => row(r, deltaHtml(r.pnl, money(r.pnl, { sign: true })), `${r.locked ? '🔒 terkunci' : r.pnl > 0 ? '✅ menang' : '❌ kalah'} · ${r.outcomeUp ? 'UP' : 'DOWN'}`)))
      .join('') || '<tr><td colspan="3" class="muted-txt">Belum ada pembelian.</td></tr>';
}

const VERDICT = { lulus: '🟢 Lulus', gagal: '🔴 Gagal', belum: '🟡 Belum terbukti', kurang: '⚪ Data kurang' };

function renderTrial(s) {
  const t = s.lock?.trial;
  $('#trialCard').hidden = !t;
  if (!t) return;
  const started = isNum(t.startMs);
  $('#trialNote').textContent = !started ? 'menunggu round pertama' : t.done ? `selesai · ${t.hours} jam` : `${Math.min(t.elapsedHours, t.hours).toFixed(1)} dari ${t.hours} jam`;
  const day = (ms) => `${new Date(ms).toLocaleDateString('id-ID', { day: 'numeric', month: 'short' })} ${hhmm(ms)}`;
  const f = t.fair;
  const rows = [
    ['Selesai', !started ? '—' : t.done ? 'sudah selesai' : t.elapsedHours >= t.hours ? 'diperpanjang: data belum cukup' : esc(day(t.endMs))],
    ['Round terekam', started ? `${t.rounds} (${pct(t.coverage, 0)} lengkap)` : '—'],
    ['Lebih tepat menebak', f ? { bot: 'bot', pasar: 'pasar', seri: 'seimbang' }[f.better] ?? 'data masih kurang' : '—'],
  ];
  $('#trialStats').innerHTML = rows.map(([a, b]) => `<dt>${esc(a)}</dt><dd>${b}</dd>`).join('');
  const rank = { lulus: 0, belum: 1, kurang: 1, gagal: 2 };
  $('#trialRows').innerHTML = [...t.strategies]
    .sort((a, b) => rank[a.code] - rank[b.code] || (b.n > 0) - (a.n > 0) || b.pnl - a.pnl)
    .map((x) => `<tr><td>${esc(x.name)}<small>${esc(x.about)}</small></td><td class="num">${x.n ? deltaHtml(x.pnl, money(x.pnl, { sign: true })) : '—'}<small>${x.n ? `${x.n} round</small><small>untung ${pct(x.wins / x.n, 0)}` : 'belum membeli'}</small></td><td>${VERDICT[x.code]}${!t.done && x.n && x.code !== 'kurang' ? '<small>sementara</small>' : ''}</td></tr>`)
    .join('');
}

function renderHistory(s) {
  const rows = s.history.slice(-40).reverse();
  $('#histNote').textContent = rows.length ? `${s.history.length} market selesai` : '—';
  if (!rows.length) {
    $('#history').innerHTML = `<tr><td colspan="6" class="empty">Belum ada market yang selesai.</td></tr>`;
    return;
  }
  const locks = new Map((s.lock?.recent ?? []).map((r) => [r.marketId, r]));
  $('#history').innerHTML = rows
    .map((h) => {
      const lk = locks.get(h.marketId);
      const res = `<span class="res"><i style="background:var(--${h.outcome})"></i>${h.outcome === 'up' ? 'UP' : 'DOWN'}</span>`;
      const predSide = h.pUp >= 0.5 ? 'UP' : 'DOWN';
      const pred = `${predSide} ${pct(Math.max(h.pUp, 1 - h.pUp), 0)} ${h.correct ? '✓' : '✗'}`;
      const pos = h.trade
        ? `${h.trade.side.toUpperCase()} ${Math.round(h.trade.quantity)} @ ${h.trade.price.toFixed(2)}${isNum(h.trade.secondsLeft) ? ` · sisa ${h.trade.secondsLeft}s` : ''}${h.trade.probe ? ' · probe' : STRAT_LABEL[h.trade.strategy] ? ` · ${STRAT_LABEL[h.trade.strategy]}` : ''}`
        : '—';
      const pnl = h.trade ? deltaHtml(h.trade.pnl, money(h.trade.pnl, { sign: true })) : '—';
      const lkPos = lk ? `${lk.legs.map((l) => `${l.side.toUpperCase()} ${l.qty} @ ${l.price.toFixed(2)}`).join(' + ')} · kunci profit${lk.locked ? ' 🔒' : ''}${s.mode === 'LIVE' ? ' (simulasi)' : ''}` : '';
      const both = (a, b) => (lk ? (h.trade ? `${a}<br>${b}` : b) : a); // strategi bot & Kunci Profit bisa membeli di round yang sama
      return `<tr><td>${hhmm(h.endMs)}</td><td>${esc(h.asset)}${h.durationSec && h.durationSec !== 300 ? ` <span class="muted-txt">${esc(durLabel(h.durationSec))}</span>` : ''}</td><td>${res}</td><td>${esc(pred)}</td><td>${both(esc(pos), esc(lkPos))}</td><td class="num">${both(pnl, lk ? deltaHtml(lk.pnl, money(lk.pnl, { sign: true })) : '')}</td></tr>`;
    })
    .join('');
}

function renderLogs(s) {
  const el = $('#logs');
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  el.innerHTML = s.logs
    .slice(-120)
    .map(
      (l) =>
        `<div class="log-line ${esc(l.level)}"><span class="t">${hhmmss(l.ts)}</span><span class="l">${esc(l.level.toUpperCase())}</span><span class="m">${esc(l.msg)}</span></div>`,
    )
    .join('');
  if (atBottom) el.scrollTop = el.scrollHeight;
}

// ---------------------------------------------------------------- jam & countdown
setInterval(() => {
  $('#clock').textContent = hhmmss(Date.now() + serverOffset);
  tickRings();
}, 250);

connect();
