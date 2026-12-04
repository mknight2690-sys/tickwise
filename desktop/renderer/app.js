'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const money = (v, d = 2) => v == null || isNaN(v) ? '-' : (v < 0 ? '-$' : '$') + Math.abs(v).toFixed(d);
const signed = (v, d = 2) => v == null || isNaN(v) ? '-' : (v >= 0 ? '+' : '-') + '$' + Math.abs(v).toFixed(d);
const pct = (v, d = 0) => v == null || isNaN(v) ? '-' : (v * 100).toFixed(d) + '%';
const spct = (v, d = 1) => v == null || isNaN(v) ? '-' : (v >= 0 ? '+' : '') + (v * 100).toFixed(d) + '%';
const tm = ts => new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
let S = null, L = null, ledId = null, view = 'dash', per = 'today', filt = 'all', flashT = null, WIN = null, prefs = { notify: true, sound: true }, CMP = null;
const friendlyMiss = r => {
  const t = String(r || '');
  if (!t) return 'Missed fill, price moved';
  if (/missed fill/i.test(t)) return t;
  if (/FOK|fully filled|RequestRejected|not matched|book moved|no money spent|Error|Exception/i.test(t)) return 'Order rejected (no fill), no money spent';
  return t;
};
const C = { g: '#22d399' , c: '#38bdf8', v: '#a78bfa', r: '#fb6f84', y: '#f5b94a', m: '#8592ad' };

/* ---------- animated numbers ---------- */
const anim = new WeakMap();
function countUp(el, to, fmt, dur = 900) {
  if (to == null || isNaN(to)) { el.textContent = '-'; return; }
  const st = anim.get(el) || { v: null, raf: 0 }; anim.set(el, st);
  if (st.v === to) return; cancelAnimationFrame(st.raf);
  const from = st.v == null ? 0 : st.v, t0 = performance.now(); st.v = to;
  const step = now => { const k = clamp((now - t0) / dur, 0, 1), e = 1 - Math.pow(1 - k, 3); el.textContent = fmt(from + (to - from) * e); if (k < 1) st.raf = requestAnimationFrame(step); };
  st.raf = requestAnimationFrame(step);
}
function setCls(el, v) { el.classList.remove('pos', 'neg'); if (v > 0) el.classList.add('pos'); else if (v < 0) el.classList.add('neg'); }
function ring(id, frac) { $(id).style.strokeDasharray = `${clamp(frac || 0, 0, 1) * 276.46} 276.46`; }

/* ---------- sound ---------- */
let actx = null;
function tone(seq) {
  if (!prefs.sound) return; try {
    actx = actx || new (window.AudioContext || window.webkitAudioContext)(); let t = actx.currentTime;
    for (const [f, d] of seq) { const o = actx.createOscillator(), g = actx.createGain(); o.type = 'sine'; o.frequency.value = f; g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(.12, t + .02); g.gain.exponentialRampToValueAtTime(.0001, t + d); o.connect(g); g.connect(actx.destination); o.start(t); o.stop(t + d + .02); t += d * .8; }
  } catch (_) {}
}
const SND = { fill: [[660, .12], [880, .14]], win: [[523, .12], [659, .12], [784, .12], [1047, .28]], loss: [[330, .2], [247, .32]], redeem: [[880, .1], [1175, .2]], up: [[600, .1], [800, .15]], down: [[300, .25]] };

/* ---------- toasts ---------- */
function toast(ev) {
  const d = document.createElement('div'); d.className = 'toast ' + ev.kind; d.innerHTML = `<b>${esc(ev.title)}</b><span>${esc(ev.body)}</span>`;
  d.onclick = () => { if (ev.slug) tw.openMarket(ev.slug); d.remove(); };
  $('toasts').appendChild(d); setTimeout(() => { d.classList.add('out'); setTimeout(() => d.remove(), 400); }, 6500);
}

/* ---------- generic line chart with hover ---------- */
function lineChart(c, series, o = {}) {
  const dpr = window.devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight; if (!w || !h) return;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const g = c.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  c._chart = { series, o };
  const P = o.mini ? { l: 0, r: 0, t: 8, b: 4 } : { l: 58, r: 16, t: 12, b: 24 };
  const all = series.flatMap(s => s.pts); const fmt = o.fmt || (v => '$' + v.toFixed(2));
  if (all.length < 2) { g.fillStyle = C.m; g.font = '13px Segoe UI'; g.textAlign = 'center'; if (!o.mini) g.fillText(o.empty || 'No data yet', w / 2, h / 2); return; }
  const x0 = Math.min(...all.map(p => p.t)), x1 = Math.max(...all.map(p => p.t), x0 + 1); let ys = all.map(p => p.v); if (o.base != null) ys.push(o.base);
  let y0 = Math.min(...ys), y1 = Math.max(...ys); const pad = Math.max((y1 - y0) * .18, o.minPad || .1); y0 -= pad; y1 += pad;
  const X = t => P.l + (t - x0) / (x1 - x0) * (w - P.l - P.r), Y = v => P.t + (1 - (v - y0) / (y1 - y0)) * (h - P.t - P.b);
  if (!o.mini) {
    g.font = '11px Segoe UI'; g.textAlign = 'right'; g.lineWidth = 1;
    for (let i = 0; i <= 4; i++) { const v = y0 + (y1 - y0) * i / 4, y = Math.round(Y(v)) + .5; g.strokeStyle = 'rgba(255,255,255,.06)'; g.beginPath(); g.moveTo(P.l, y); g.lineTo(w - P.r, y); g.stroke(); g.fillStyle = C.m; g.fillText(fmt(v), P.l - 8, y + 4); }
    if (o.base != null) { g.setLineDash([4, 4]); g.strokeStyle = 'rgba(255,255,255,.28)'; g.beginPath(); g.moveTo(P.l, Y(o.base)); g.lineTo(w - P.r, Y(o.base)); g.stroke(); g.setLineDash([]); }
    g.fillStyle = C.m; g.textAlign = 'left'; g.fillText(new Date(x0 * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }), P.l, h - 6); g.textAlign = 'right'; g.fillText(new Date(x1 * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }), w - P.r, h - 6);
  }
  for (const s of series) {
    const p = s.pts; if (p.length < 1) continue; const col = s.color;
    if (s.fill) { const gr = g.createLinearGradient(0, P.t, 0, h - P.b); gr.addColorStop(0, col + '66'); gr.addColorStop(1, col + '00'); g.beginPath(); p.forEach((q, i) => i ? g.lineTo(X(q.t), Y(q.v)) : g.moveTo(X(q.t), Y(q.v))); g.lineTo(X(p[p.length - 1].t), h - P.b); g.lineTo(X(p[0].t), h - P.b); g.closePath(); g.fillStyle = gr; g.fill(); }
    g.beginPath(); p.forEach((q, i) => i ? g.lineTo(X(q.t), Y(q.v)) : g.moveTo(X(q.t), Y(q.v))); g.strokeStyle = col; g.lineWidth = s.width || 2; g.lineJoin = 'round'; g.shadowColor = col; g.shadowBlur = s.glow ? 10 : 0; g.stroke(); g.shadowBlur = 0;
    if (o.pulse) { const q = p[p.length - 1], r = 3.5 + 2.5 * Math.abs(Math.sin(performance.now() / 600)); g.beginPath(); g.arc(X(q.t), Y(q.v), r + 4, 0, 7); g.fillStyle = col + '33'; g.fill(); g.beginPath(); g.arc(X(q.t), Y(q.v), 3.5, 0, 7); g.fillStyle = '#fff'; g.fill(); }
  }
  if (!o.mini && c._hx != null) {
    const t = x0 + (c._hx - P.l) / (w - P.l - P.r) * (x1 - x0); if (c._hx >= P.l && c._hx <= w - P.r) {
      g.strokeStyle = 'rgba(255,255,255,.3)'; g.beginPath(); g.moveTo(c._hx, P.t); g.lineTo(c._hx, h - P.b); g.stroke();
      const rows = []; for (const s of series) { let b = null; for (const q of s.pts) if (!b || Math.abs(q.t - t) < Math.abs(b.t - t)) b = q; if (b) { rows.push([s.name, fmt(b.v), s.color]); g.beginPath(); g.arc(X(b.t), Y(b.v), 4, 0, 7); g.fillStyle = s.color; g.fill(); } }
      const tw_ = 150, th = 18 + rows.length * 16, bx = c._hx + 12 + tw_ > w ? c._hx - tw_ - 12 : c._hx + 12;
      g.fillStyle = 'rgba(12,18,30,.94)'; g.strokeStyle = 'rgba(255,255,255,.14)'; g.beginPath(); g.roundRect(bx, P.t + 4, tw_, th, 8); g.fill(); g.stroke();
      g.font = '11px Segoe UI'; g.textAlign = 'left'; g.fillStyle = C.m; g.fillText(new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }), bx + 8, P.t + 19);
      rows.forEach((r, i) => { g.fillStyle = r[2]; g.fillText('● ' + (r[0] ? r[0].slice(0, 14) + ' ' : ''), bx + 8, P.t + 35 + i * 16); g.fillStyle = '#fff'; g.textAlign = 'right'; g.fillText(r[1], bx + tw_ - 8, P.t + 35 + i * 16); g.textAlign = 'left'; });
    }
  }
}
function hoverable(c) {
  c.addEventListener('mousemove', e => { c._hx = e.offsetX; if (c._chart) lineChart(c, c._chart.series, c._chart.o); });
  c.addEventListener('mouseleave', () => { c._hx = null; if (c._chart) lineChart(c, c._chart.series, c._chart.o); });
}

/* ---------- renders ---------- */
function flash(m, ok) { const e = $('msg'); e.textContent = m || ''; e.className = 'msg' + (ok ? ' ok' : ''); clearTimeout(flashT); if (m) flashT = setTimeout(() => e.textContent = '', 12000); }
function setBusy(b) { ['btnStart', 'btnStop', 'btnRestart', 'mPaper', 'mLive', 'saveBank', 'saveMaxw', 'quick'].forEach(i => $(i).disabled = b); }
async function act(fn, label) {
  setBusy(true); flash(label + '…'); $('quick').textContent = '…';
  try { const r = await fn(); flash(r.message, r.ok); if (r.message && !r.cancelled) toast({ kind: r.ok ? 'up' : 'down', title: 'Tickwise', body: r.message }); } catch (e) { flash('Error: ' + e.message); }
  setBusy(false); refresh();
}
function hcls(c) { return c; }
function renderHealth(s) {
  const hb = s.hbAge, w = s.wallet, items = [];
  const hbStale = hb == null || hb > 20; items.push(['Engine', hbStale ? 'bad' : 'ok', hbStale ? 'no heartbeat' : `heartbeat ${hb.toFixed(0)}s`]);
  const wa = w.ts ? (Date.now() - w.ts) / 1000 : null;
  items.push(['Wallet', w.pusd == null ? (w.busy ? 'warn' : 'bad') : (wa != null && wa < 30 ? 'ok' : 'warn'), w.pusd == null ? 'checking' : (money(w.pusd) + (wa != null ? ` · ${wa < 90 ? wa.toFixed(0) + 's' : Math.round(wa / 60) + 'm'}` : ''))]);
  items.push(['Geo', w.geoblocked == null ? 'warn' : w.geoblocked ? 'bad' : 'ok', w.geoblocked == null ? 'unknown' : w.geoblocked ? 'BLOCKED' : 'clear']);
  const sa = s.hb && s.hb.spotAge; items.push(['Feed', sa == null ? 'warn' : sa < 5 ? 'ok' : 'warn', sa == null ? 'n/a' : `spot ${sa}s`]);
  $('health').innerHTML = items.map(i => `<div class="hd ${i[1]}" title="${i[2]}"><i></i>${i[0]}</div>`).join('');
  const D = (k, v, c) => `<div class="dg"><span>${k}</span><b class="${c || ''}">${esc(v)}</b></div>`;
  const rec = s.ledger && s.ledger.lastRecon;
  $('diag').innerHTML = [
    D('Trader state', s.state, s.state === 'RUNNING' ? 'ok' : 'bad'), D('Heartbeat age', hb == null ? '-' : hb.toFixed(1) + ' s', items[0][1]), D('Engine PID', s.enginePid || '-'),
    D('Loop count', s.hb ? s.hb.loops : '-'), D('Spot feed age', sa == null ? '-' : sa + ' s', items[3][1]), D('Engine version', s.hb ? s.hb.version : '-'),
    D('Rule', (s.rule && s.rule.text) || '-'), D('Wallet pUSD', w.pusd == null ? '-' : money(w.pusd), w.pusd == null ? 'warn' : 'ok'), D('Wallet last check', w.ts ? new Date(w.ts).toLocaleTimeString() : '-'), D('Geoblock', w.geoblocked == null ? '-' : w.geoblocked ? 'blocked' : 'clear', items[2][1]),
    D('Watchdog', s.watchdog ? 'running' : 'not running', s.watchdog ? 'ok' : 'warn'), D('Logon task', s.task || '-'), D('Mode / variant', s.mode.toUpperCase() + ' · ' + s.variant),
    D('Max per window', s.maxPerWindow == null ? 'not set' : (s.maxPerWindow === 0 ? 'unlimited' : s.maxPerWindow)), D('Risk stop', 'trades until balance < min order', 'ok'), D('Trading P&L', signed(L ? L.pnl : 0) + ' (excludes deposits)', (L && L.pnl > 0) ? 'ok' : (L && L.pnl < 0) ? 'neg' : ''), D('Deposits', L && L.deposits ? money(L.deposits) : 'none'), D('Last reconcile', rec ? new Date(rec.ts * 1000).toLocaleTimeString() + ' · ' + money(rec.wallet) : '-')
  ].join('');
}
function renderStats() {
  if (!L) return; const x = L.stats[per];
  const cells = [['Trades', x.n, ''], ['Win rate', x.n ? pct(x.wins / x.n) : '-', ''], ['ROI', x.roi == null ? '-' : spct(x.roi), x.roi], ['PnL', signed(x.pnl), x.pnl], ['Best trade', x.best == null ? '-' : signed(x.best), x.best], ['Worst trade', x.worst == null ? '-' : signed(x.worst), x.worst]];
  $('sgrid').innerHTML = cells.map(c => `<div class="sc"><label>${c[0]}</label><b class="${c[2] > 0 ? 'pos' : c[2] < 0 ? 'neg' : ''}">${c[1]}</b></div>`).join('');
}
function renderFeed() {
  const t = L.trades.slice(0, 14); const letter = { WIN: 'W', LOSS: 'L', OPEN: '●', MISS: '–', VOID: 'V' };
  $('feed').innerHTML = t.length ? t.map(x => `<div class="fi" data-s="${esc(x.market)}"><div class="ic ${x.status}">${letter[x.status]}</div><div class="tx"><b>${esc((x.asset || '').toUpperCase())} ${esc(x.side || '')} <span class="muted" style="font-weight:400">${x.price != null ? '@ ' + Number(x.price).toFixed(3) : ''}</span></b><small>${tm(x.ts)}${x.status === 'MISS' ? ' · ' + esc(friendlyMiss(x.reason)) : (x.reason ? ' · ' + esc(x.reason) : '')}</small></div><div class="pn ${x.pnl > 0 ? 'pos' : x.pnl < 0 ? 'neg' : ''}">${x.pnl != null ? signed(x.pnl) : x.status === 'OPEN' ? 'open' : ''}</div></div>`).join('') : '<div class="empty">No trades yet. The strategy only fires on strong late-window setups, so quiet stretches are normal.</div>';
  $('feed').querySelectorAll('.fi').forEach(e => e.onclick = () => tw.openMarket(e.dataset.s));
}
function renderTrades() {
  const rows = L.trades.filter(t => filt === 'all' || t.status === filt);
  $('tbTrades').tBodies[0].innerHTML = rows.length ? rows.map(t => `<tr class="clk" data-s="${esc(t.market)}"><td>${tm(t.ts)}</td><td class="mk" title="${esc(t.market)}">${esc((t.asset || '').toUpperCase() + ' · ' + t.market)}</td><td>${esc(t.side || '')}</td><td class="r">${t.price != null ? Number(t.price).toFixed(3) : '-'}</td><td class="r">${t.shares != null ? Number(t.shares).toFixed(2) : '-'}</td><td class="r">${t.cost != null ? money(t.cost + (t.fee || 0)) : '-'}</td><td><span class="tag ${t.status}">${t.status}</span>${t.reason ? ' <span class="muted small">' + esc(t.status === 'MISS' ? friendlyMiss(t.reason) : t.reason) + '</span>' : ''}</td><td class="r ${t.pnl > 0 ? 'pos' : t.pnl < 0 ? 'neg' : ''}">${t.pnl != null ? signed(t.pnl) : ''}</td></tr>`).join('') : '<tr><td colspan="8" class="empty">Nothing here yet.</td></tr>';
  document.querySelectorAll('#tbTrades tr.clk').forEach(e => e.onclick = () => tw.openMarket(e.dataset.s));
  $('tbPos').tBodies[0].innerHTML = L.open.length ? L.open.map(o => { const sec = o.end - Date.now() / 1000; return `<tr class="clk" data-s="${esc(o.market)}"><td class="mk">${esc((o.asset || '').toUpperCase() + ' · ' + o.market)}</td><td>${esc(o.side)}</td><td class="r">${Number(o.price).toFixed(3)}</td><td class="r">${Number(o.shares).toFixed(2)}</td><td class="r">${money(o.cost)}</td><td>${sec > 0 ? Math.floor(sec / 60) + 'm ' + Math.floor(sec % 60) + 's' : 'awaiting resolution'}</td></tr>`; }).join('') : '<tr><td colspan="6" class="empty">No open positions.</td></tr>';
  document.querySelectorAll('#tbPos tr.clk').forEach(e => e.onclick = () => tw.openMarket(e.dataset.s));
  $('tbRed').tBodies[0].innerHTML = L.redeem.length ? L.redeem.map(q => `<tr><td class="mk">${esc(q.market)}</td><td class="muted">${esc(q.cid)}</td><td class="r">${q.tries}</td></tr>`).join('') : '<tr><td colspan="3" class="empty">Redeem queue is empty.</td></tr>';
}
function drawMain() {
  if (!L) return; const now = Date.now() / 1000;
  const pts = L.curve.slice(); pts.push({ t: now, v: pts[pts.length - 1].v });
  if (view === 'dash') { lineChart($('chart'), [{ name: 'Trading equity', pts, color: L.pnl >= 0 ? C.g : C.r, fill: true, glow: true }], { base: L.bankroll, pulse: true, empty: 'No settled trades yet — curve is trading P&L only (deposits excluded).' }); lineChart($('spark'), [{ pts, color: L.pnl >= 0 ? C.g : C.r, fill: true, width: 2.2 }], { mini: true, base: L.bankroll }); }
}
function render(s) {
  S = s; L = s.ledger;
  $('pillState').textContent = s.state; $('pillState').className = 'pill ' + s.state;
  $('modepill').textContent = s.mode.toUpperCase() + (s.venue === 'us' ? ' · US' : '') + (s.rule && s.rule.thresh ? (' · ' + Math.round(s.rule.thresh * 100) + '% / ' + s.rule.tauMax + 's') : ''); $('modepill').className = 'pill mode ' + s.mode; if ($('ruletxt')) $('ruletxt').textContent = (s.rule && s.rule.text) || '';
  const run = s.state === 'RUNNING'; const q = $('quick'); q.textContent = run ? '■ Stop trading' : '▶ Start trading'; q.className = 'btn quick ' + (run ? 'run' : 'idle');
  if (s.refused) flash('Engine refused to start: ' + s.refused);
  renderHealth(s);
  if (s.ledgers.length) { const sel = $('ledsel'), want = s.ledgers.map(l => l.id).join('|'); if (sel.dataset.k !== want) { sel.innerHTML = s.ledgers.map(l => `<option value="${esc(l.id)}">${esc(l.name)} (${l.kind})</option>`).join(''); sel.dataset.k = want; } if (L) sel.value = L.id; }
  if (L) {
    ledId = L.id; $('ledname').textContent = L.name;
    const bal = s.wallet.pusd != null && L.kind === 'live' ? s.wallet.pusd : L.equity;
    countUp($('heroBal'), bal, v => v.toFixed(2));
    const ch = (id, v, n) => { const e = $(id); e.textContent = signed(v) + (n != null ? ` · ${n}` : ''); setCls(e, v); };
    ch('chToday', L.stats.today.pnl, L.stats.today.n + ' tr'); ch('chWeek', L.stats.week.pnl, L.stats.week.n + ' tr'); ch('chAll', L.stats.all.pnl, L.stats.all.n + ' tr'); $('chEq').textContent = money(L.equity);
    const a = L.stats.all; ring('rWin', a.n ? a.wins / a.n : 0); $('gWin').textContent = a.n ? pct(a.wins / a.n) : '-';
    ring('rRoi', a.roi == null ? 0 : .5 + clamp(a.roi, -.5, .5)); $('gRoi').textContent = a.roi == null ? '-' : spct(a.roi, 0); $('gRoi').className = a.roi > 0 ? 'pos' : a.roi < 0 ? 'neg' : '';
    const risk = L.open.reduce((x, o) => x + (o.cost || 0), 0), expo = L.equity ? risk / L.equity : 0; ring('rExp', expo); $('gExp').textContent = pct(expo);
    const st = L.streak; $('stCur').textContent = st.cur.type ? `${st.cur.n} ${st.cur.type === 'W' ? 'win' : 'loss'}${st.cur.n > 1 ? (st.cur.type === 'W' ? 's' : 'es') : ''} in a row` : 'no settled trades'; $('stCur').className = st.cur.type === 'W' ? 'pos' : st.cur.type === 'L' ? 'neg' : '';
    $('stBest').textContent = st.bestW ? `best ${st.bestW} wins` : ''; $('dots').innerHTML = st.last.length ? st.last.map((x, i) => `<i class="${x}" style="animation-delay:${i * 25}ms"></i>`).join('') : '<span class="muted small">Results appear here as trades settle.</span>';
    renderStats(); renderFeed(); renderTrades(); drawMain();
  }
  if ($('vnIntl')) { $('vnIntl').className = s.venue === 'us' ? '' : 'on p'; $('vnUs').className = s.venue === 'us' ? 'on p' : ''; }
  $('mPaper').className = s.mode === 'paper' ? 'on p' : ''; $('mLive').className = s.mode === 'live' ? 'on l' : '';
  if (document.activeElement !== $('bank')) $('bank').value = s.bankrollCfg || '';
  if (document.activeElement !== $('maxw')) $('maxw').value = s.maxPerWindow == null ? '' : s.maxPerWindow;
  if (s.sizing && $('sizingtxt')) { const z = s.sizing, p = v => Math.round(v * 100) + '%', c = v => Math.round(v * 100) + '¢';
    $('sizingtxt').textContent = (z.minBetBelow > 0 ? `Minimum-size bets until the wallet reaches $${z.minBetBelow}, then ${p(z.stakeFrac)} of the wallet per bet.` : `${p(z.stakeFrac)} of the wallet per bet.`)
      + (z.minEntry > 0 ? ` Entries under ${c(z.minEntry)} are skipped.` : '') + (z.longshot > 0 ? ` Entries under ${c(z.longshot)} use the minimum size.` : '')
      + (z.guard ? ` Guard ON: minimum size after a ${p(z.guardDd)} drawdown or ${z.guardStreak} losses in a row, until back to ${p(z.guardRecover)} of peak.` : ' Drawdown/losing-streak guard off.'); }
  $('login').checked = s.login; $('taskon').checked = /ready|running/i.test(s.task || ''); $('dirtxt').textContent = s.traderDir; $('ver').textContent = s.version;
}
async function refresh() { try { render(await tw.status(ledId)); } catch (e) { flash('Status error: ' + e.message); } }

/* ---------- live windows ---------- */
function winStatus(i, tau) {
  // Highlight and threshold come from the trader's config (PAPER80_TAU_MAX / PAPER80_THRESH / PAPER80_TAU_MIN / PAPER80_PRICE_CAP), not hardcoded.
  const r = (typeof S !== 'undefined' && S && S.rule) || {};
  const tauMax = Number(r.tauMax) > 0 ? Number(r.tauMax) : 50;
  const tauMin = Number(r.tauMin) > 0 ? Number(r.tauMin) : 2;
  const thresh = Number(r.thresh) > 0 ? Number(r.thresh) : 0.70;
  const cap = Number(r.priceCap) > 0 ? Number(r.priceCap) : 0.95;
  const pct = Math.round(thresh * 100);
  const up = i.upMid, fav = up == null ? null : (up >= .5 ? 'Up' : 'Down'), pFav = up == null ? null : Math.max(up, 1 - up);
  const favAsk = fav === 'Up' ? i.upAsk : i.downAsk;
  const held = L && L.open.some(o => o.market === i.slug);
  if (held) return ['held', 'POSITION OPEN', 'Already holding this market'];
  if (tau <= 0) return ['', 'RESOLVING', 'Window is over — waiting for the official result'];
  if (tau > tauMax) return [pFav != null && pFav >= thresh ? 'arm' : '', 'WAITING', 'Entry window opens with ' + tauMax + ' seconds left (' + pct + '%+ either side)'];
  if (tau < tauMin) return ['', 'CLOSING', 'Under ' + tauMin + 's left — an order could not post before the close'];
  const lab = '0–' + tauMax + 's ENTRY WINDOW';
  if (pFav == null) return ['', lab, 'Watching the book (no two-sided price)'];
  if (pFav < thresh) return ['', lab, fav + ' ' + Math.round(pFav * 100) + '% — below ' + pct + '%'];
  if (favAsk != null && favAsk > cap) return ['', lab, 'Ask ' + Math.round(favAsk * 100) + '¢ is above the ' + Math.round(cap * 100) + '¢ cap'];
  return ['zone', lab, 'Setup: ' + fav + ' ' + Math.round(pFav * 100) + '%' + (favAsk != null ? ' · ask ' + Math.round(favAsk * 100) + '¢' : '')];
}
const DISPLAY_ASSETS = ['btc', 'eth', 'xrp', 'doge', 'bnb'];
function renderWins() {
  if (!WIN || !WIN.items.length) { renderWins._h = null; $('wgrid').innerHTML = `<div class="empty">${WIN ? 'No live 5-minute markets found right now.' : 'Loading live markets…'}</div>`; return; }
  const now = Date.now() / 1000;
  const html = WIN.items.filter(i => DISPLAY_ASSETS.includes(String(i.asset || '').toLowerCase())).map(i => {
    const tau = i.end - now, f = clamp(tau / 300, 0, 1), [cls, lab, why] = winStatus(i, tau), mm = Math.max(0, Math.floor(tau / 60)), ss = Math.max(0, Math.floor(tau % 60));
    const up = i.upMid, mp = i.modelP;
    return `<div class="wc ${cls}" data-s="${esc(i.slug)}" style="cursor:pointer"><div class="wt"><b>${i.asset.toUpperCase()}</b><small>${lab}</small></div>${why ? `<div class="why">${esc(why)}</div>` : ''}
      <div class="cd"><svg viewBox="0 0 50 50"><circle class="t" cx="25" cy="25" r="21"/><circle class="a" cx="25" cy="25" r="21" style="stroke-dasharray:${(f * 131.9).toFixed(1)} 131.9"/></svg><span class="tm">${mm}:${String(ss).padStart(2, '0')}</span></div>
      <div class="pb"><div class="up" style="width:${up != null ? (up * 100).toFixed(1) : 40}%"></div>${mp != null ? `<div class="mk" style="left:calc(${(mp * 100).toFixed(1)}% - 1px)"></div>` : ''}</div>
      <div class="pv"><span>Market Up <b>${up != null ? up.toFixed(3) : '-'}</b></span><span>Down <b>${up != null ? (1 - up).toFixed(3) : '-'}</b></span></div>
      <div class="pv"><span>Model Up <b>${mp != null ? mp.toFixed(3) : '-'}</b></span><span title="Ask on favored side">Ask <b>${(i.upMid >= .5 ? i.upAsk : i.downAsk) != null ? (i.upMid >= .5 ? i.upAsk : i.downAsk).toFixed(2) : '-'}</b></span></div></div>`;
  }).join('');
  if (html !== renderWins._h) { $('wgrid').innerHTML = html; renderWins._h = html; }
}
$('wgrid').addEventListener('click', e => { const c = e.target.closest('.wc'); if (c) tw.openMarket(c.dataset.s); });
async function pollWins() { try { WIN = await tw.windows(); $('winsrc').textContent = WIN.ok ? 'public Polymarket order books · ' + new Date().toLocaleTimeString() : 'market feed unavailable'; renderWins(); } catch (_) {} }

/* ---------- compare ---------- */
const PAL = ['#fb6f84', '#38bdf8', '#a78bfa', '#f5b94a', '#2dd4bf', '#f472b6'];
async function loadCompare() {
  if (view !== 'compare') return; CMP = await tw.compare(); let k = 0;
  const live = CMP.filter(x => x.kind === 'live'), pap = CMP.filter(x => x.kind === 'paper');
  const ser = [...pap.map(x => ({ name: x.name, pts: x.curve.map(p => ({ t: p.t, v: p.v })), color: PAL[k++ % PAL.length], width: 1.6 })), ...live.map(x => ({ name: x.name + ' (LIVE)', pts: x.curve, color: C.g, width: 3, glow: true, fill: false }))];
  $('cmpLegend').innerHTML = ser.map(s => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join('');
  lineChart($('cmpChart'), ser, { base: 0, fmt: v => v.toFixed(1) + '%', minPad: 1, empty: 'No ledger data yet' });
  const rows = [...live, ...pap];
  const note = pap.length ? '' : '<tr><td colspan="9" class="muted small" style="padding:12px">No paper ledgers on this PC right now - the trader is in live-only mode. Paper variants appear here automatically when the trader runs in paper mode.</td></tr>';
  $('tbCmp').tBodies[0].innerHTML = note + rows.map(x => `<tr><td><b>${esc(x.name)}</b></td><td><span class="tag ${x.kind === 'live' ? 'WIN' : 'OPEN'}">${x.kind.toUpperCase()}</span></td><td class="r">${x.fills}</td><td class="r">${x.settled}</td><td class="r">${pct(x.winRate)}</td><td class="r ${x.avgRet > 0 ? 'pos' : x.avgRet < 0 ? 'neg' : ''}">${spct(x.avgRet)}</td><td class="r ${x.pnl > 0 ? 'pos' : x.pnl < 0 ? 'neg' : ''}">${signed(x.pnl)}</td><td class="r ${x.retOnBank > 0 ? 'pos' : x.retOnBank < 0 ? 'neg' : ''}">${spct(x.retOnBank)}</td><td class="r">${money(x.maxDD)}</td></tr>`).join('') || '<tr><td colspan="9" class="empty">No ledgers found.</td></tr>';
}

/* ---------- log ---------- */
async function refreshLog() { if (view !== 'log') return; const b = $('logbox'), end = b.scrollTop + b.clientHeight >= b.scrollHeight - 30; b.textContent = (await tw.log()).join('\n'); if (end) b.scrollTop = b.scrollHeight; }

/* ---------- navigation ---------- */
function setView(v) {
  view = v; document.querySelectorAll('#mainnav button').forEach(b => b.classList.toggle('on', b.dataset.t === v));
  document.querySelectorAll('.view').forEach(e => e.classList.toggle('on', e.id === 'v-' + v));
  if (v === 'log') refreshLog(); if (v === 'compare') loadCompare(); if (v === 'dash') requestAnimationFrame(drawMain);
}
window.__tab = setView;
document.querySelectorAll('#mainnav button').forEach(b => b.onclick = () => setView(b.dataset.t));
document.querySelectorAll('#persel button').forEach(b => b.onclick = () => { per = b.dataset.p; document.querySelectorAll('#persel button').forEach(x => x.classList.toggle('on', x === b)); renderStats(); });
document.querySelectorAll('#filt button').forEach(b => b.onclick = () => { filt = b.dataset.f; document.querySelectorAll('#filt button').forEach(x => x.classList.toggle('on', x === b)); if (L) renderTrades(); });

$('quick').onclick = () => (S && S.state === 'RUNNING') ? act(() => tw.stop(), 'Stopping trader') : act(() => tw.start(), 'Starting trader');
$('btnStart').onclick = () => act(() => tw.start(), 'Starting trader');
$('btnStop').onclick = () => act(() => tw.stop(), 'Stopping trader');
$('btnRestart').onclick = () => act(() => tw.restart(), 'Restarting trader');
if ($('vnIntl')) { $('vnIntl').onclick = () => act(() => tw.setVenue('international'), 'Saving exchange'); $('vnUs').onclick = () => act(() => tw.setVenue('us'), 'Saving exchange'); }
$('mPaper').onclick = () => act(() => tw.setMode('paper'), 'Saving mode');
$('mLive').onclick = () => act(() => tw.setMode('live'), 'Saving mode');
$('saveBank').onclick = () => act(() => tw.setBankroll($('bank').value), 'Saving bankroll');
$('saveMaxw').onclick = () => act(() => tw.setMaxPerWindow($('maxw').value), 'Saving limit');
$('login').onchange = e => tw.setLogin(e.target.checked).then(v => flash('Launch at login ' + (v ? 'on' : 'off'), true));
$('taskon').onchange = e => act(() => tw.task(e.target.checked), 'Updating logon task');
$('notif').onchange = async e => { prefs = await tw.setPrefs({ notify: e.target.checked }); };
$('snd').onchange = async e => { prefs = await tw.setPrefs({ sound: e.target.checked }); tone(SND.win); };
$('testNotif').onclick = () => tw.testNotify();
$('openDir').onclick = () => tw.openDir();
$('refWallet').onclick = async () => { flash('Checking wallet…'); await tw.wallet(); flash('Wallet refreshed.', true); refresh(); };
$('ledsel').onchange = e => { ledId = e.target.value; refresh(); };
tw.onEvent(ev => { toast(ev); tone(SND[ev.kind] || SND.fill); refresh(); });
hoverable($('chart')); hoverable($('cmpChart'));
window.addEventListener('resize', () => { drawMain(); if (view === 'compare') loadCompare(); });
(async () => { prefs = await tw.prefs(); $('notif').checked = prefs.notify; $('snd').checked = prefs.sound; })();
refresh(); pollWins(); setInterval(refresh, 3000); setInterval(pollWins, 2500); setInterval(refreshLog, 3000); setInterval(loadCompare, 12000);
setInterval(() => { if (!document.hidden) renderWins(); }, 1000);
