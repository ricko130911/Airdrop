// Dashboard gabungan semua akun: hanya menampilkan data dari /api/stream (atau /api/state).
const $ = (s) => document.querySelector(s);
const ICON = { sniper: '🎯', 'sniper-probe': '🎯', opener: '🟦', late: '⏱️' };
const STRAT = { sniper: 'sniper', 'sniper-probe': 'probe', opener: 'pembuka', late: 'akhir', manual: 'manual' };

let data = null;
let offset = 0; // jam server - jam browser

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') n.className = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) n.append(k instanceof Node ? k : String(k));
  return n;
}
const money = (x, sign = false) => {
  if (!Number.isFinite(x)) return '—';
  const s = sign ? (x > 0.004 ? '+' : x < -0.004 ? '−' : '') : x < 0 ? '−' : '';
  return `${s}$${Math.abs(x).toFixed(2)}`;
};
const tone = (x) => (x > 0.004 ? 'val-pos' : x < -0.004 ? 'val-neg' : '');
const pct = (a, b) => (b ? `${Math.round((a / b) * 100)}%` : '—');
const wib = (ms, sec = false) => new Date(ms + 7 * 3600_000).toISOString().slice(11, sec ? 19 : 16);
const dur = (s) => (!s || s === 300 ? '' : s >= 3600 ? ` ${s / 3600}j` : ` ${Math.round(s / 60)}m`);
const qty = (q) => (Math.abs(q - Math.round(q)) < 0.005 ? String(Math.round(q)) : Number(q).toFixed(2));
const ago = (ms) => {
  const m = Math.round((Date.now() + offset - ms) / 60_000);
  return m < 1 ? 'baru saja' : m < 60 ? `${m} mnt lalu` : `${Math.round(m / 60)} jam lalu`;
};

function setMoney(node, x, sign = true) {
  node.textContent = money(x, sign);
  node.classList.remove('val-pos', 'val-neg');
  if (sign && tone(x)) node.classList.add(tone(x));
}

function statusOf(a) {
  if (!a.ok) return ['bad', 'OFFLINE'];
  if (a.halted) return ['bad', 'BERHENTI'];
  if (a.maintenance) return ['warn', 'MAINTENANCE'];
  if (a.paused) return ['warn', 'DIJEDA'];
  if (a.gateway && !a.gateway.connected) return ['warn', `${a.mode} · BOOK PUTUS`];
  return ['ok', a.mode ?? 'AKTIF'];
}

function renderKpis(d) {
  const t = d.totals;
  setMoney($('#kToday'), t.todayPnl);
  $('#kTodayFoot').textContent = t.todayN ? `${t.todayN} posisi · menang ${t.todayW} (${pct(t.todayW, t.todayN)})` : 'belum ada posisi hari ini';
  if (t.officialKnown) {
    setMoney($('#kOfficial'), t.officialPnl);
    const out = t.officialPnl - t.todayPnl;
    $('#kOfficialFoot').textContent = `${t.officialN} market${Math.abs(out) >= 0.01 ? ` · di luar bot ${money(out, true)}` : ''}`;
  } else {
    $('#kOfficial').textContent = '—';
    $('#kOfficialFoot').textContent = 'menunggu data resmi';
  }
  setMoney($('#kTotal'), t.pnl);
  $('#kTotalFoot').textContent = t.n ? `menang ${t.w}/${t.n} (${pct(t.w, t.n)})` : 'belum ada posisi';
  $('#kBal').textContent = t.balanceKnown ? money(t.balance) : '—';
  $('#kBalFoot').textContent = `${d.accounts.length} akun${t.exposure > 0.01 ? ` · ${money(t.exposure)} di posisi terbuka` : ''}`;
  const pill = $('#onlinePill');
  const all = t.online === d.accounts.length;
  pill.className = `pill ${all ? 'ok' : t.online ? 'warn' : 'bad'}`;
  $('#onlineText').textContent = `${t.online}/${d.accounts.length} akun online`;
}

function accountCard(a) {
  const [cls, label] = statusOf(a);
  const td = a.today ?? {};
  const kv = el('dl', { class: 'acc-kv' });
  const row = (k, v, sub) => {
    kv.append(el('dt', {}, k), el('dd', {}, v, sub ? el('div', { class: 'acc-sub' }, sub) : null));
  };
  const val = (x, sign = true) => el('span', { class: sign ? tone(x) : '' }, money(x, sign));
  row('Saldo', val(a.balance, false));
  const parts = [];
  if (Number.isFinite(td.sniperPnl)) parts.push(`sniper ${money(td.sniperPnl, true)}`);
  if (Number.isFinite(td.openerPnl)) parts.push(`pembuka ${money(td.openerPnl, true)}`);
  if (a.late || td.latePnl) parts.push(`akhir ${money(td.latePnl ?? 0, true)}`);
  row('Hari ini (bot)', val(td.botPnl ?? 0), `${td.botTrades ?? 0} posisi · menang ${pct(td.botWins ?? 0, td.botTrades ?? 0)}${parts.length ? ` · ${parts.join(' · ')}` : ''}`);
  if (a.official) row('Resmi Unhedged', val(a.official.pnl), `${a.official.n} market hari ini`);
  if (a.total) row('Total bot', val(a.total.pnl), `menang ${a.total.w}/${a.total.n} (${pct(a.total.w, a.total.n)})`);
  if (a.gateway) row('Order book', a.gateway.connected ? 'tersambung' : `terputus${a.gateway.downSince ? ` sejak ${wib(a.gateway.downSince)}` : ''}`);
  const href = `${location.protocol}//${location.hostname}:${a.port}/`;
  return el(
    'article',
    { class: 'card acc' },
    el('div', { class: 'acc-head' }, el('span', { class: 'acc-name' }, a.name), el('span', { class: `pill ${cls}` }, el('span', { class: 'dot' }), label)),
    a.ok ? null : el('div', { class: 'acc-err' }, `${a.error}${a.updatedAt ? ` · data terakhir ${ago(a.updatedAt)}` : ''}`),
    a.halted ? el('div', { class: 'acc-err' }, `Rem: ${a.halted}`) : null,
    kv,
    el('a', { class: 'acc-link', href, target: '_blank', rel: 'noopener' }, `Buka dashboard ${a.name} →`),
  );
}

function cellFor(c) {
  if (!c) return el('span', { class: 'cell-dec' }, '—');
  const p = c.position;
  if (p && c.hasPosition) {
    return el('span', { class: 'cell-pos' }, `${ICON[p.strategy] ?? '•'} ${String(p.side).toUpperCase()} ${qty(p.quantity)} @ ${Number(p.price).toFixed(2)}`);
  }
  if (c.hasPosition) return el('span', { class: 'cell-pos' }, '● punya posisi');
  if (c.order) return el('span', { class: 'cell-pos cell-order' }, `order ${String(c.order.side).toUpperCase()} ${qty(c.order.quantity)} @ ${Number(c.order.price).toFixed(2)}`);
  const text = (c.decision ?? '—').replace(/^sniper: /, '');
  return el('span', { class: 'cell-dec', title: c.decision ?? '' }, text);
}

function renderRounds(d) {
  const names = d.accounts.map((a) => a.name);
  const table = $('#rounds');
  table.replaceChildren(
    el('thead', {}, el('tr', {}, el('th', {}, 'Market'), el('th', { class: 'num' }, 'Sisa'), el('th', { class: 'num' }, 'Peluang UP'), names.map((n) => el('th', {}, n)))),
    el(
      'tbody',
      {},
      d.rounds.map((r) =>
        el(
          'tr',
          {},
          el('td', { class: 'nowrap' }, el('b', {}, r.asset), dur(r.durationSec)),
          el('td', { class: 'num nowrap', 'data-end': r.endMs }, ''),
          el('td', { class: 'num' }, Number.isFinite(r.pUp) ? `${(r.pUp * 100).toFixed(1)}%` : '—'),
          names.map((n) => el('td', {}, cellFor(r.cells[n]))),
        ),
      ),
    ),
  );
  $('#roundsEmpty').hidden = d.rounds.length > 0;
  table.hidden = !d.rounds.length;
  tickCountdowns();
}

function renderRecent(d) {
  const table = $('#recent');
  table.replaceChildren(
    el(
      'thead',
      {},
      el('tr', {}, ['Waktu', 'Akun', 'Market', 'Beli', 'Strategi', 'Jumlah', 'Hasil'].map((h) => el('th', {}, h)), el('th', { class: 'num' }, 'PnL')),
    ),
    el(
      'tbody',
      {},
      d.recent.map((t) =>
        el(
          'tr',
          {},
          el('td', { class: 'nowrap' }, wib(t.endMs)),
          el('td', {}, t.account),
          el('td', { class: 'nowrap' }, el('b', {}, t.asset), dur(t.durationSec)),
          el('td', {}, String(t.side).toUpperCase()),
          el('td', { class: 'nowrap' }, `${ICON[t.strategy] ?? ''} ${STRAT[t.strategy] ?? t.strategy ?? ''}`.trim()),
          el('td', { class: 'nowrap' }, `${qty(t.quantity)} @ ${Number(t.price).toFixed(2)}`),
          el('td', {}, t.won ? '✅ menang' : '❌ kalah'),
          el('td', { class: `num ${tone(t.pnl)}` }, money(t.pnl, true)),
        ),
      ),
    ),
  );
  $('#recentEmpty').hidden = d.recent.length > 0;
  table.hidden = !d.recent.length;
}

function render(d) {
  data = d;
  offset = d.now - Date.now();
  renderKpis(d);
  $('#accounts').replaceChildren(...d.accounts.map(accountCard));
  renderRounds(d);
  renderRecent(d);
  $('#updated').textContent = `terakhir ${wib(d.now, true)} WIB`;
}

function tickCountdowns() {
  const now = Date.now() + offset;
  for (const td of document.querySelectorAll('[data-end]')) {
    const s = Math.round((Number(td.dataset.end) - now) / 1000);
    td.textContent = s <= 0 ? 'menunggu hasil' : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }
}

setInterval(() => {
  $('#clock').textContent = `${wib(Date.now() + offset, true)} WIB`;
  tickCountdowns();
}, 1000);

function connect() {
  const es = new EventSource('/api/stream');
  es.onmessage = (e) => render(JSON.parse(e.data));
  es.onerror = () => {
    const pill = $('#onlinePill');
    pill.className = 'pill bad';
    $('#onlineText').textContent = 'Terputus, menyambung ulang…';
  };
}
fetch('/api/state')
  .then((r) => r.json())
  .then(render)
  .catch(() => {});
connect();
