'use strict';
const { app, BrowserWindow, Tray, Menu, ipcMain, dialog, nativeImage, shell, Notification } = require('electron');
const path = require('path');
const fs = require('fs');
// RDP/VPS has no GPU: SwiftShader GPU process was eating a full core and starving the VPN tunnel.
try { if (app && app.disableHardwareAcceleration) app.disableHardwareAcceleration(); } catch (_) {}
// Open-read-close immediately with default share mode. Never hold a handle
// (no fs.watch on trader files): a leftover handle on Windows blocks os.replace of heartbeat.json.
function sleepms(ms) { try { Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms); } catch (_) {} }
function readFileClose(p, enc) {
  let lastErr;
  for (let i = 0; i < 4; i++) {
    let fd;
    try {
      fd = fs.openSync(p, 'r');
      const st = fs.fstatSync(fd);
      const buf = Buffer.alloc(st.size);
      fs.readSync(fd, buf, 0, st.size, 0);
      return enc ? buf.toString(enc) : buf;
    } catch (e) {
      lastErr = e;
      if (i < 3) sleepms(2);
    } finally {
      if (fd != null) try { fs.closeSync(fd); } catch (_) {}
    }
  }
  throw lastErr;
}
let lastGoodHb = null, lastGoodPid = null;
function readHeartbeat() {
  try {
    const obj = JSON.parse(readFileClose(T('heartbeat.json'), 'utf8').replace(/^\uFEFF/, ''));
    if (obj && typeof obj.ts === 'number') lastGoodHb = obj;
  } catch (_) {}
  return lastGoodHb; // last successfully parsed heartbeat; never drop to null on one failed read
}
function readEnginePid() {
  try {
    const p = parseInt(readFileClose(T('engine.pid'), 'utf8'), 10);
    if (p) lastGoodPid = p;
  } catch (_) {}
  return lastGoodPid;
}

const os = require('os');
const { execFile } = require('child_process');

app.setAppUserModelId('com.tickwise.desktop');
if (!app.requestSingleInstanceLock()) { app.quit(); }

const SETTINGS_FILE = () => path.join(app.getPath('userData'), 'settings.json');
function loadSettings() {
  const d = { traderDir: path.join(os.homedir(), 'PolyPaperLive'), taskName: 'PolyPaperLive', minimizeToTray: true, notify: true, sound: true };
  try { Object.assign(d, JSON.parse(readFileClose(SETTINGS_FILE(), 'utf8').replace(/^\uFEFF/, ''))); } catch (_) {}
  return d;
}
let settings;
const T = (...p) => path.join(settings.traderDir, ...p);
const IS_WIN = process.platform === 'win32';
const ICON = IS_WIN ? 'icon.ico' : 'icon.png';
const iconPath = () => app.isPackaged ? path.join(process.resourcesPath, ICON) : path.join(__dirname, 'build', ICON);
// engine venv python: venv\Scripts\python.exe on Windows, venv/bin/python on macOS
const PY = (...base) => IS_WIN ? path.join(...base, 'venv', 'Scripts', 'python.exe') : path.join(...base, 'venv', 'bin', 'python');
const LA_LABEL = 'com.tickwise.polypaperlive';
const LA_PLIST = () => path.join(os.homedir(), 'Library', 'LaunchAgents', LA_LABEL + '.plist');
function sh(cmd, timeout = 20000) {
  return new Promise(res => execFile('/bin/bash', ['-c', cmd], { timeout }, (err, out, errout) => res({ ok: !err, code: err ? (err.code ?? 1) : 0, out: String(out || '').trim(), err: scrub(String(errout || (err && err.message) || '')).slice(0, 400) })));
}

let win = null, tray = null, quitting = false;

// ---------- helpers ----------
function readJson(p) { try { return JSON.parse(readFileClose(p, 'utf8').replace(/^\uFEFF/, '')); } catch (_) { return null; } }
// JSON without BOM, atomic
function writeJson(p, obj) {
  const tmp = p + '.tw.tmp';
  fs.writeFileSync(tmp, Buffer.from(JSON.stringify(obj, null, 2), 'utf8'));
  fs.renameSync(tmp, p);
}
function scrub(s) {
  return String(s)
    .replace(/0x[0-9a-fA-F]{40,}/g, '0x…')
    .replace(/\b[0-9a-fA-F]{48,}\b/g, '…')
    .replace(/(secret|passphrase|api[_-]?key|private[_-]?key|token)(["'\s:=]+)[^\s"',}]+/gi, '$1$2***');
}
function ps(script, timeout = 60000) {
  const enc = Buffer.from(script, 'utf16le').toString('base64');
  return new Promise(res => execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', enc],
    { windowsHide: true, timeout }, (err, out, errout) => res({ ok: !err, out: String(out || '').trim(), err: scrub(String(errout || (err && err.message) || '')).slice(0, 400) })));
}
function runScript(file, timeout = 90000) {
  if (!IS_WIN) { // macOS: run the .sh twin of the .ps1 script
    const f = file.replace(/\.ps1$/i, '.sh');
    return new Promise(res => execFile('/bin/bash', [f], { timeout, cwd: settings.traderDir }, (err, out, errout) => res({ ok: !err, out: scrub(String(out || '')).trim(), err: scrub(String(errout || (err && err.message) || '')).slice(0, 400) })));
  }
  // powershell -File <script>; the script path (not Tickwise) carries the trader dir
  return new Promise(res => execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', file],
    { windowsHide: true, timeout, cwd: settings.traderDir }, (err, out, errout) => res({ ok: !err, out: scrub(String(out || '')).trim(), err: scrub(String(errout || (err && err.message) || '')).slice(0, 400) })));
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
function pidAlive(pid) { try { process.kill(Number(pid), 0); return true; } catch (e) { return e.code === 'EPERM'; } }

// ---------- system probes (cached) ----------
let sys = { task: 'unknown', watchdog: false, ts: 0 };
let _sysBusy = false;
async function probeSystem() {
  if (_sysBusy) return; _sysBusy = true;
  try {
  if (!IS_WIN) { // macOS: launchd agent state + watchdog.sh process
    const uid = process.getuid();
    const loaded = (await sh(`launchctl print gui/${uid}/${LA_LABEL} >/dev/null 2>&1`)).ok;
    const wd = (await sh(`pgrep -f ${JSON.stringify(T('watchdog.sh'))} >/dev/null`)).ok;
    sys = { task: loaded ? (wd ? 'Running' : 'Ready') : (fs.existsSync(LA_PLIST()) ? 'Disabled' : 'missing'), watchdog: wd, ts: Date.now() };
    return;
  }
  const r = await ps(`$t = (Get-ScheduledTask -TaskName '${settings.taskName}' -ErrorAction SilentlyContinue).State
$w = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match 'watchdog' -and $_.CommandLine -notmatch 'EncodedCommand' }).Count
@{task=[string]$t; watchdog=($w -gt 0)} | ConvertTo-Json -Compress`, 20000);
  if (r.ok) { try { const j = JSON.parse(r.out); sys = { task: j.task || 'missing', watchdog: !!j.watchdog, ts: Date.now() }; } catch (_) {} }
  } finally { _sysBusy = false; }
}
let wallet = { pusd: null, geoblocked: null, ok: null, ts: 0, busy: false, err: null };
async function probeWallet() {
  if (wallet.busy) return; wallet.busy = true;
  const py = PY(settings.traderDir);
  await new Promise(res => execFile(py, [T('status_live.py'), '--wallet'], { windowsHide: true, timeout: 90000, cwd: settings.traderDir }, (err, out) => {
    const s = String(out || '');
    const m = s.match(/preflight ok:\s*(\w+)\s+pUSD:\s*([\d.]+)\s+geoblocked:\s*(\w+)/);
    if (m) wallet = { ok: m[1] === 'True', pusd: parseFloat(m[2]), geoblocked: m[3] === 'True', ts: Date.now(), busy: false, err: null };
    else wallet = Object.assign(wallet, { busy: false, err: 'wallet check failed', ts: Date.now() });
    res();
  }));
  wallet.busy = false;
}

// ---------- ledger ----------
function listLedgers() {
  const out = [];
  const add = (dir, kind) => { if (fs.existsSync(path.join(dir, 'trades.jsonl'))) out.push({ id: kind + ':' + path.basename(dir), name: path.basename(dir), dir, kind }); };
  try { for (const d of fs.readdirSync(T('live_ledgers'), { withFileTypes: true })) if (d.isDirectory()) add(T('live_ledgers', d.name), 'live'); } catch (_) {}
  try { for (const d of fs.readdirSync(settings.traderDir, { withFileTypes: true })) if (d.isDirectory() && /^v\d/.test(d.name)) add(T(d.name), 'paper'); } catch (_) {}
  return out;
}
function fmtMarket(r) { return r.slug || r.cid || ''; }
function missReason(raw) {
  const t = String(raw || '');
  if (!t) return 'Order rejected (no fill), no money spent';
  if (/missed fill/i.test(t)) return t;
  if (/FOK|fully filled|RequestRejected|not matched|book moved|price moved|edge gone|not enough size/i.test(t))
    return 'Order rejected (no fill), no money spent';
  if (/Error|Exception|Traceback/i.test(t)) return 'Order rejected (no fill), no money spent';
  return t;
}
// Positions are keyed by full condition id + side (the short pid can collide across markets, which hid a real loss).
const posKey = r => (r.cid ? String(r.cid) + '|' + (r.side || '') : (r.slug ? r.slug + '|' + (r.side || '') : r.pid));
function readLedger(l, bankrollCfg) {
  let lines = [];
  try { lines = readFileClose(path.join(l.dir, 'trades.jsonl'), 'utf8').split('\n'); } catch (_) {}
  const rows = [];
  for (const ln of lines) { if (!ln.trim()) continue; try { rows.push(JSON.parse(ln)); } catch (_) {} }
  const st = readJson(path.join(l.dir, 'state.json'));
  const opens = new Map(), done = new Map(), misses = [], redeemRecs = [], recon = [], adjusts = [], reversals = [];
  let startTs = rows.length ? rows[0].ts : Date.now() / 1000;
  for (const r of rows) {
    if (r.type === 'open') opens.set(posKey(r), r);
    else if (r.type === 'settle') done.set(posKey(r), r);
    else if (r.type === 'void') done.set(posKey(r), Object.assign({}, r, { voided: true }));
    else if (r.type === 'miss') misses.push(r);
    else if (r.type === 'adjust') adjusts.push(r);
    else if (r.type === 'adjust_reversal') reversals.push(r);
    else if (r.type && r.type.startsWith('redeem')) redeemRecs.push(r);
    else if (r.type === 'recon') recon.push(r);
  }
  const trades = [];
  for (const [pid, o] of opens) {
    const s = done.get(pid);
    trades.push({ ts: o.ts, asset: o.asset, market: fmtMarket(o), side: o.side, price: o.avg, shares: o.shares, cost: o.cost, fee: o.fee,
      end: o.end, status: s ? (s.voided ? 'VOID' : (s.win ? 'WIN' : 'LOSS')) : 'OPEN', pnl: s && !s.voided ? s.pnl : null, settledTs: s ? s.ts : null, outcome: s ? s.outcome : null });
  }
  for (const m of misses.slice(-60)) trades.push({ ts: m.ts, asset: m.asset, market: fmtMarket(m), side: m.side, price: m.dec_ask, shares: m.shares, cost: null, fee: null, status: 'MISS', pnl: null, reason: missReason(m.reason) });
  for (const a of adjusts) trades.push({ _adj: a, ts: a.ts, asset: '', market: '', side: '', price: null, shares: null, cost: a.amount, fee: null, status: (a.kind || 'adjust').toUpperCase(), pnl: null, reason: a.kind === 'withdrawal' ? 'Wallet withdrawal (excluded from P&L)' : 'Wallet deposit (excluded from P&L)' });
  trades.sort((a, b) => b.ts - a.ts);
  // Wallet flows: deposits/withdrawals move equity but are not P&L. A reversal cancels the N adjusts it names (when the sum matches).
  const cancelled = new Set(); let extraFlow = 0;
  for (const rv of reversals) {
    const m = String(rv.note || '').match(/Reversal of (\d+)/); const n = m ? +m[1] : 0;
    const prior = adjusts.filter(a => a.ts < rv.ts && !cancelled.has(a)).slice(-n);
    const sum = prior.reduce((s, a) => s + (a.amount || 0), 0);
    if (n && prior.length === n && Math.abs(sum + (rv.amount || 0)) < 0.02) prior.forEach(a => cancelled.add(a)); else extraFlow += (rv.amount || 0);
  }
  const flows = adjusts.filter(a => !cancelled.has(a));
  for (let i = trades.length - 1; i >= 0; i--) { if (trades[i]._adj && cancelled.has(trades[i]._adj)) trades.splice(i, 1); else delete trades[i]._adj; }
  const settled = [...done.values()].filter(s => !s.voided).sort((a, b) => a.ts - b.ts);
  const bankroll = (st && st.bankroll) || bankrollCfg || 0;
  let eq = bankroll, curve = [{ t: startTs, v: bankroll }];
  const evs = settled.map(s => ({ ts: s.ts, d: s.pnl })).concat(flows.map(a => ({ ts: a.ts, d: a.amount || 0 }))).sort((a, b) => a.ts - b.ts);
  for (const e of evs) { eq += e.d; curve.push({ t: e.ts, v: +eq.toFixed(4) }); }
  eq += extraFlow;
  const pnl = settled.reduce((a, s) => a + s.pnl, 0);
  const stat = list => { const n = list.length, w = list.filter(s => s.win).length, p = list.reduce((a, s) => a + s.pnl, 0), st = list.reduce((a, s) => a + s.cost + s.fee, 0);
    return { n, wins: w, pnl: +p.toFixed(4), staked: +st.toFixed(4), roi: st ? p / st : null, best: n ? Math.max(...list.map(s => s.pnl)) : null, worst: n ? Math.min(...list.map(s => s.pnl)) : null }; };
  const d0 = new Date(); d0.setHours(0, 0, 0, 0); const t0 = d0.getTime() / 1000, tw = Date.now() / 1000 - 7 * 86400;
  const stats = { today: stat(settled.filter(s => s.ts >= t0)), week: stat(settled.filter(s => s.ts >= tw)), all: stat(settled) };
  let cur = { type: null, n: 0 }, bestW = 0, run = 0;
  for (const s of settled) { if (s.win) { run++; bestW = Math.max(bestW, run); } else run = 0; if (cur.type === (s.win ? 'W' : 'L')) cur.n++; else cur = { type: s.win ? 'W' : 'L', n: 1 }; }
  const streak = { cur, bestW, last: settled.slice(-20).map(s => s.win ? 'W' : 'L') };
  let peak = bankroll, maxDD = 0; { let e = bankroll; for (const s of settled) { e += s.pnl; peak = Math.max(peak, e); maxDD = Math.max(maxDD, peak - e); } }
  const openList = st ? st.open.map(o => ({ asset: o.asset, market: fmtMarket(o), side: o.side, price: o.avg, shares: o.shares, cost: o.cost, end: o.end })) :
    trades.filter(t => t.status === 'OPEN').map(t => ({ asset: t.asset, market: t.market, side: t.side, price: t.price, shares: t.shares, cost: t.cost, end: t.end }));
  const openCost = openList.reduce((a, o) => a + (o.cost || 0), 0);
  let redeem;
  if (st && Array.isArray(st.redeem)) redeem = st.redeem.map(q => ({ cid: q.cid, end: q.end, tries: q.tries }));
  else {
    const dn = new Set(redeemRecs.filter(r => r.ok || r.type !== 'redeem').map(r => r.cid));
    redeem = l.kind === 'live' ? settled.filter(s => s.win && !dn.has(s.cid)).map(s => ({ cid: s.cid, end: s.ts, tries: 0 })) : [];
  }
  for (const q of redeem) { const t = opens && [...opens.values()].find(o => o.cid === q.cid); q.market = t ? fmtMarket(t) : q.cid; q.cid = (q.cid || '').slice(0, 12) + '…'; }
  const lastRecon = recon.length ? recon[recon.length - 1] : null;
  return {
    id: l.id, name: l.name, kind: l.kind, bankroll,
    cash: st ? st.cash : +(bankroll + pnl - openCost).toFixed(4),
    equity: +(eq).toFixed(4), pnl: +pnl.toFixed(4),
    fills: opens.size, settled: settled.length, wins: settled.filter(s => s.win).length, misses: misses.length, open: openList, redeem,
    lastRedeem: redeemRecs.slice(-5).map(r => ({ ts: r.ts, type: r.type, ok: r.ok })),
    stats, streak, maxDD: +maxDD.toFixed(4), curve, trades: trades.slice(0, 150),
    deposits: +flows.filter(a => (a.amount || 0) > 0).reduce((s, a) => s + (a.amount || 0), 0).toFixed(4),
    withdrawals: +flows.filter(a => (a.amount || 0) < 0).reduce((s, a) => s + Math.abs(a.amount || 0), 0).toFixed(4),
    lastRecon: lastRecon ? { ts: lastRecon.ts, wallet: lastRecon.wallet_pusd } : null
  };
}

function venueOf(cfg) { return /^\s*(us|usa|polymarket[ .]us)\s*$/i.test(String((cfg || {}).VENUE || '')) ? 'us' : 'international'; }

function ruleFromCfg(cfg) {
  const thresh = Number(cfg.PAPER80_THRESH) || 0.70;
  const tauMax = Number(cfg.PAPER80_TAU_MAX) || 50;
  const tauMin = Number(cfg.PAPER80_TAU_MIN) || 2;
  const cap = Number(cfg.PAPER80_PRICE_CAP) || 0.95;
  const slip = Number(cfg.PAPER80_SLIP) || 0.03;
  const spread = Number(cfg.PAPER80_MAX_SPREAD) || 0.05;
  const stake = Number(cfg.PAPER80_STAKE_FRAC) || 0.05;
  return { thresh, tauMax, tauMin, priceCap: cap, slip, spread, stake,
    text: Math.round(thresh * 100) + '%+ either side, ' + tauMax + 's→' + tauMin + 's left, FOK ask+' + Math.round(slip * 100) + 'c cap ' + Math.round(cap * 100) + 'c, spread ≤' + Math.round(spread * 100) + 'c, size max(min order, ' + Math.round(stake * 100) + '%)' };
}

function getStatus(ledgerId) {
  const cfg = readJson(T('config.json')) || {};
  const hb = readHeartbeat();
  const enginePid = readEnginePid();
  const hbAge = hb ? Math.max(0, Date.now() / 1000 - hb.ts) : null;
  const stopFile = fs.existsSync(T('STOP'));
  let refused = null; try { refused = scrub(readFileClose(T('LIVE_REFUSED.txt'), 'utf8')).slice(0, 300); } catch (_) {}
  const ledgers = listLedgers();
  const mode = String(cfg.MODE || 'paper').toLowerCase();
  const variant = cfg.LIVE_VARIANT || '-';
  let active = ledgers.find(l => l.id === ledgerId) ||
    ledgers.find(l => mode === 'live' ? (l.kind === 'live' && l.name === 'LIVE_' + variant) : (l.kind === 'paper' && l.name === variant)) || ledgers[0];
  const ledger = active ? readLedger(active, Number(cfg.LIVE_BANKROLL) || 0) : null;
  const running = hbAge !== null && hbAge < 60 && enginePid && pidAlive(enginePid);
  let state = running ? 'RUNNING' : (stopFile ? 'STOPPED' : (hbAge !== null && hbAge < 150 ? 'STALE' : 'DOWN'));
  if (refused) state = 'REFUSED';
  return {
    now: Date.now(), traderDir: settings.traderDir, state, hbAge, enginePid, hb: hb ? { venue: hb.venue || 'international', loops: hb.loops, spotAge: hb.spot_age, version: hb.version, evalN: hb.last_eval_n, wallet_pusd: hb.wallet_pusd, wallet_ts: hb.wallet_ts, state: hb.state } : null,
    stopFile, refused, mode, venue: venueOf(cfg), variant, bankrollCfg: Number(cfg.LIVE_BANKROLL) || 0, sizing: { minBetBelow: Number(cfg.MIN_BET_BELOW_EQUITY) || 0, stakeFrac: cfg.LIVE_STAKE_FRAC == null ? 0.10 : Number(cfg.LIVE_STAKE_FRAC), minEntry: Number(cfg.MIN_ENTRY_PRICE) || 0, longshot: Number(cfg.LONGSHOT_MIN_PX) || 0, guard: cfg.GUARD_ENABLED == null ? true : !!cfg.GUARD_ENABLED, guardDd: cfg.GUARD_DD_FRAC == null ? 0.20 : Number(cfg.GUARD_DD_FRAC), guardStreak: cfg.GUARD_LOSS_STREAK == null ? 4 : Number(cfg.GUARD_LOSS_STREAK), guardRecover: cfg.GUARD_RECOVER_FRAC == null ? 0.90 : Number(cfg.GUARD_RECOVER_FRAC) }, maxPerWindow: cfg.MAX_LIVE_PER_WINDOW == null ? null : Number(cfg.MAX_LIVE_PER_WINDOW), liveOnly: !!cfg.LIVE_ONLY, rule: ruleFromCfg(cfg), 
    wallet: (hb && hb.wallet_pusd != null && !Number.isNaN(Number(hb.wallet_pusd)))
      ? { pusd: Number(hb.wallet_pusd), geoblocked: wallet.geoblocked, ok: true, ts: (hb.wallet_ts || hb.ts) * 1000, busy: false, err: null, source: 'engine' }
      : { pusd: wallet.pusd, geoblocked: wallet.geoblocked, ok: wallet.ok, ts: wallet.ts, busy: wallet.busy, err: wallet.err, source: 'probe' },
    ledgers: ledgers.map(l => ({ id: l.id, name: l.name, kind: l.kind })), ledger,
    login: app.getLoginItemSettings().openAtLogin, version: app.getVersion()
  };
}

function tailLog(n = 250) {
  try {
    const p = T('engine.log'); const st = fs.statSync(p);
    const len = Math.min(st.size, 96 * 1024); const fd = fs.openSync(p, 'r'); const buf = Buffer.alloc(len);
    fs.readSync(fd, buf, 0, len, st.size - len); fs.closeSync(fd);
    return scrub(buf.toString('utf8')).split('\n').filter(Boolean).slice(-n);
  } catch (e) { return ['(no engine.log)']; }
}

// ---------- actions ----------
let busy = false;
async function waitHeartbeat(fresh, ms, since) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const hb = readJson(T('heartbeat.json'));
    const age = hb ? Date.now() / 1000 - hb.ts : 1e9;
    if (fresh) { if (hb && age < 30 && hb.ts * 1000 >= since && pidAlive(hb.pid)) return true; }
    else if (age > 20) return true;
    await sleep(2000);
  }
  return false;
}
async function doStart() {
  const since = Date.now() - 1000;
  const r = await runScript(T('start.ps1'));
  const ok = await waitHeartbeat(true, 100000, since);
  await probeSystem();
  return { ok: ok, message: ok ? 'Trader started - heartbeat is fresh.' : 'Start issued, but no fresh heartbeat yet (watchdog may still be launching the engine).', detail: r.err };
}
async function doStop() {
  const r = await runScript(T('stop.ps1'));
  const ok = await waitHeartbeat(false, 30000);
  await probeSystem();
  return { ok, message: ok ? 'Trader stopped. Open positions stay in your wallet and settle on their own.' : 'Stop issued; heartbeat still looks fresh - check again in a moment.', detail: r.err };
}
function guard(fn) { return async (...a) => { if (busy) return { ok: false, message: 'Another action is in progress.' }; busy = true; try { return await fn(...a); } catch (e) { return { ok: false, message: scrub(e.message) }; } finally { busy = false; } }; }

function setupIpc() {
  ipcMain.handle('status', (_e, id) => getStatus(id));
  ipcMain.handle('log', () => tailLog());
  ipcMain.handle('busy', () => busy);
  ipcMain.handle('wallet', async () => { await probeWallet(); return wallet; });
  ipcMain.handle('start', guard(async () => doStart()));
  ipcMain.handle('stop', guard(async () => {
    const c = await dialog.showMessageBox(win, { type: 'question', buttons: ['Stop trading', 'Cancel'], defaultId: 1, cancelId: 1, title: 'Stop trading', message: 'Stop the trader?',
      detail: 'This kills the engine and watchdog and disables the logon task. Open positions stay in your wallet and settle on their own - winnings are only auto-claimed while the trader runs.' });
    if (c.response !== 0) return { ok: false, cancelled: true, message: 'Cancelled.' };
    return doStop();
  }));
  ipcMain.handle('restart', guard(async () => { await doStop(); return doStart(); }));
  ipcMain.handle('task', guard(async (_e, enable) => {
    if (!IS_WIN) {
      const uid = process.getuid();
      const r = enable ? await sh(`launchctl bootstrap gui/${uid} ${JSON.stringify(LA_PLIST())} 2>&1 || launchctl print gui/${uid}/${LA_LABEL} >/dev/null`)
                       : await sh(`launchctl bootout gui/${uid}/${LA_LABEL} 2>&1; true`);
      await probeSystem(); return { ok: r.ok, message: r.ok ? `Background agent ${enable ? 'enabled' : 'disabled'}.` : r.err };
    }
    const r = await ps(`${enable ? 'Enable' : 'Disable'}-ScheduledTask -TaskName '${settings.taskName}' | Out-Null; 'ok'`, 20000);
    await probeSystem(); return { ok: r.ok, message: r.ok ? `Logon task ${enable ? 'enabled' : 'disabled'}.` : r.err };
  }));
  ipcMain.handle('setMode', guard(async (_e, mode) => {
    mode = String(mode).toLowerCase(); if (!['paper', 'live'].includes(mode)) return { ok: false, message: 'Bad mode.' };
    const cfg = readJson(T('config.json')); if (!cfg) return { ok: false, message: 'config.json unreadable.' };
    if (String(cfg.MODE).toLowerCase() === mode) return { ok: true, message: `Already ${mode}.` };
    if (mode === 'live') {
      const c = await dialog.showMessageBox(win, { type: 'warning', buttons: ['Switch to LIVE', 'Cancel'], defaultId: 1, cancelId: 1, title: 'Switch to LIVE trading',
        message: 'Switch to LIVE trading with REAL money?', detail: `The trader will place real orders from your Polymarket wallet using a bankroll of $${Number(cfg.LIVE_BANKROLL || 0).toFixed(2)}. You can lose all of it. This only edits MODE in config.json; the trader must be restarted to apply it.` });
      if (c.response !== 0) return { ok: false, cancelled: true, message: 'Cancelled.' };
    }
    cfg.MODE = mode; writeJson(T('config.json'), cfg);
    const r = await dialog.showMessageBox(win, { type: 'info', buttons: ['Restart trader now', 'Later'], defaultId: 0, cancelId: 1, title: 'Apply mode', message: `MODE set to ${mode.toUpperCase()}.`, detail: 'The engine reads config.json at startup. Restart it now to apply?' });
    if (r.response === 0) { await doStop(); const s = await doStart(); return { ok: s.ok, message: `Mode ${mode.toUpperCase()} applied. ${s.message}` }; }
    return { ok: true, message: `MODE=${mode} saved. Restart the trader to apply.` };
  }));
  ipcMain.handle('setVenue', guard(async (_e, v) => {
    v = String(v).toLowerCase(); if (!['international', 'us'].includes(v)) return { ok: false, message: 'Bad exchange.' };
    const cfg = readJson(T('config.json')); if (!cfg) return { ok: false, message: 'config.json unreadable.' };
    if (venueOf(cfg) === v) return { ok: true, message: `Already on ${v === 'us' ? 'Polymarket US' : 'Polymarket (international)'}.` };
    const name = v === 'us' ? 'Polymarket US (polymarket.us)' : 'Polymarket international (polymarket.com)';
    const live = String(cfg.MODE).toLowerCase() === 'live';
    const c = await dialog.showMessageBox(win, { type: live ? 'warning' : 'question', buttons: ['Switch exchange', 'Cancel'], defaultId: live ? 1 : 0, cancelId: 1, title: 'Switch exchange',
      message: `Trade on ${name}?`, detail: (v === 'us' ? 'Polymarket US needs a verified polymarket.us account and an API key (Vault tab -> Polymarket US). It lists 5-minute Up/Down markets for BTC, ETH, SOL and XRP only. No VPN needed.' : 'Polymarket international needs your polymarket.com wallet key (Vault tab) and a connection from an allowed country.') + ' Strategy and sizing are the same on both.' + (live ? '\n\nYou are in LIVE mode: after a restart the trader places REAL orders on the new exchange.' : '') + '\n\nThis only edits VENUE in config.json; restart the trader to apply.' });
    if (c.response !== 0) return { ok: false, cancelled: true, message: 'Cancelled.' };
    cfg.VENUE = v; writeJson(T('config.json'), cfg);
    const r = await dialog.showMessageBox(win, { type: 'info', buttons: ['Restart trader now', 'Later'], defaultId: 0, cancelId: 1, title: 'Apply exchange', message: `Exchange set to ${name}.`, detail: 'The engine reads config.json at startup. Restart it now to apply?' });
    if (r.response === 0) { await doStop(); const s = await doStart(); return { ok: s.ok, message: `Exchange ${v === 'us' ? 'Polymarket US' : 'Polymarket'} applied. ${s.message}` }; }
    return { ok: true, message: `VENUE=${v} saved. Restart the trader to apply.` };
  }));
  ipcMain.handle('setBankroll', guard(async (_e, v) => {
    v = Number(v); if (!isFinite(v) || v <= 0 || v > 1e6) return { ok: false, message: 'Enter a bankroll greater than 0.' };
    const cfg = readJson(T('config.json')); if (!cfg) return { ok: false, message: 'config.json unreadable.' };
    if (String(cfg.MODE).toLowerCase() === 'live' && cfg.LIVE_BANKROLL !== v) {
      const c = await dialog.showMessageBox(win, { type: 'warning', buttons: ['Save bankroll', 'Cancel'], defaultId: 1, cancelId: 1, title: 'Change live bankroll', message: `Set LIVE bankroll to $${v.toFixed(2)}?`, detail: 'It must not exceed your wallet balance (the engine refuses to start live otherwise). Applies on next trader restart.' });
      if (c.response !== 0) return { ok: false, cancelled: true, message: 'Cancelled.' };
    }
    cfg.LIVE_BANKROLL = Math.round(v * 100) / 100; writeJson(T('config.json'), cfg);
    return { ok: true, message: `Bankroll saved: $${cfg.LIVE_BANKROLL.toFixed(2)}. Applies on next trader restart.` };
  }));
  ipcMain.handle('setMaxPerWindow', guard(async (_e, v) => {
    v = Number(v); if (!Number.isInteger(v) || v < 0 || v > 50) return { ok: false, message: 'Enter a whole number from 0 to 50 (0 = unlimited).' };
    const cfg = readJson(T('config.json')); if (!cfg) return { ok: false, message: 'config.json unreadable.' };
    cfg.MAX_LIVE_PER_WINDOW = v; writeJson(T('config.json'), cfg);
    return { ok: true, message: `Max live positions per 5-min window: ${v === 0 ? 'unlimited' : v}. Applies on next trader restart.` };
  }));
  ipcMain.handle('setLogin', (_e, on) => { app.setLoginItemSettings({ openAtLogin: !!on, args: ['--hidden'] }); return app.getLoginItemSettings().openAtLogin; });
  ipcMain.handle('openDir', () => shell.openPath(settings.traderDir));
}


// ---------- live 5m windows (public Polymarket data, read-only) ----------
const GAMMA = 'https://gamma-api.polymarket.com/events', CLOB = 'https://clob.polymarket.com';
const MKC = new Map(); let winCache = { ts: 0, data: null }, winBusy = false;
const BASE_ASSETS = ['btc', 'eth', 'xrp', 'doge', 'bnb'];
const JUA = { 'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Tickwise/1.0', accept: 'application/json' };
async function jget(url, opt, tries) {
  // one quick retry: a single slow/failed request must not blank the live-window cards
  for (let k = 0; k < (tries || 2); k++) {
    try { const o = Object.assign({ signal: AbortSignal.timeout(7000) }, opt || {}); o.headers = Object.assign({}, JUA, (opt && opt.headers) || {});
      const r = await fetch(url, o); if (!r.ok) throw new Error('http ' + r.status); return await r.json(); }
    catch (e) { if (k === (tries || 2) - 1) throw e; await new Promise(z => setTimeout(z, 400)); }
  }
}
let lastBooks = { ts: 0, books: {} };
async function mkFor(a, ws) {
  const k = a + '-' + ws; let mk = MKC.get(k); if (mk) return mk;
  const r = await jget(`${GAMMA}?slug=${a}-updown-5m-${ws}`);
  if (r && r[0] && r[0].markets && r[0].markets[0]) {
    const mm = r[0].markets[0], tok = JSON.parse(mm.clobTokenIds), outs = JSON.parse(mm.outcomes);
    mk = { asset: a, ws, end: ws + 300, slug: r[0].slug, q: mm.question, up: tok[outs.indexOf('Up')], down: tok[outs.indexOf('Down')] };
    MKC.set(k, mk); for (const kk of MKC.keys()) { if (MKC.get(kk).ws < ws - 600) MKC.delete(kk); }
  }
  return mk;
}
async function getWindows() {
  if (Date.now() - winCache.ts < 1500 && winCache.data) return winCache.data;
  if (winBusy) return winCache.data || { now: Date.now(), items: [] };
  winBusy = true;
  try {
    const nowS = Date.now() / 1000, ws = Math.floor(nowS / 300) * 300;
    const calib = readJson(T('calib_pending.json')) || {};
    const assets = BASE_ASSETS.slice();  // live cards: btc/eth/xrp/doge/bnb only (no sol/hype, even if calib has them)
    const items = [];
    await Promise.all(assets.map(async a => {
      let mk = null; try { mk = await mkFor(a, ws); } catch (_) {}
      if (mk) items.push(Object.assign({}, mk));
      if (nowS - ws > 240 && !MKC.get(a + '-' + (ws + 300))) mkFor(a, ws + 300).catch(() => {});   // prefetch next window
    }));
    const toks = items.flatMap(i => [i.up, i.down]).filter(Boolean);
    let books = {};
    if (toks.length) {
      try { const bs = await jget(`${CLOB}/books`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(toks.map(t => ({ token_id: t }))) });
        for (const b of bs) books[b.asset_id] = b; lastBooks = { ts: Date.now(), books: Object.assign({}, lastBooks.books, books) }; }
      catch (_) { if (Date.now() - lastBooks.ts < 30000) books = lastBooks.books; }
    }
    const best = (b, side) => { if (!b) return null; const arr = (side === 'bid' ? b.bids : b.asks) || []; if (!arr.length) return null; const px = arr.map(x => parseFloat(x.price)); return side === 'bid' ? Math.max(...px) : Math.min(...px); };
    for (const i of items) {
      i.upBid = best(books[i.up], 'bid'); i.upAsk = best(books[i.up], 'ask'); i.downBid = best(books[i.down], 'bid'); i.downAsk = best(books[i.down], 'ask');
      i.upMid = i.upBid != null && i.upAsk != null ? (i.upBid + i.upAsk) / 2 : (i.upBid != null ? i.upBid : i.upAsk);
      const c = Object.values(calib).find(x => x.ws === i.ws && x.asset === i.asset);
      if (c && c.snaps) { const ks = Object.keys(c.snaps).sort((x, y) => c.snaps[x].tau - c.snaps[y].tau); const sn = c.snaps[ks[0]]; if (sn) { i.modelP = sn.p_c; i.modelLo = sn.p_lo; i.modelHi = sn.p_hi; i.modelTau = sn.tau; i.spot = sn.spot; } }
      delete i.up; delete i.down;
    }
    const rk = a => { const k = BASE_ASSETS.indexOf(a); return k < 0 ? 100 : k; }; items.sort((x, y) => rk(x.asset) - rk(y.asset) || x.asset.localeCompare(y.asset));
    winCache = { ts: Date.now(), data: { now: Date.now(), items, ok: items.length > 0 } };
  } catch (e) { if (!(winCache.data && winCache.data.items && winCache.data.items.length && Date.now() - winCache.ts < 30000)) winCache = { ts: Date.now(), data: { now: Date.now(), items: [], ok: false } }; }
  finally { winBusy = false; }
  return winCache.data;
}

// ---------- compare (all ledgers) ----------
function getCompare() {
  const cfg = readJson(T('config.json')) || {};
  return listLedgers().map(l => {
    const r = readLedger(l, l.kind === 'live' ? Number(cfg.LIVE_BANKROLL) || 0 : 15.4);
    if (!r.bankroll) r.bankroll = 15.4;
    const pts = r.curve.map(c => ({ t: c.t, v: (c.v / r.bankroll - 1) * 100 }));
    const step = Math.max(1, Math.ceil(pts.length / 150)); const ds = pts.filter((_, i) => i % step === 0 || i === pts.length - 1);
    const sa = r.stats.all;
    return { id: r.id, name: r.name, kind: r.kind, bankroll: r.bankroll, fills: r.fills, settled: sa.n, wins: sa.wins, winRate: sa.n ? sa.wins / sa.n : null, pnl: sa.pnl,
      roi: sa.roi, retOnBank: sa.pnl / r.bankroll, avgRet: sa.n ? sa.roi : null, maxDD: r.maxDD, misses: r.misses, curve: ds };
  });
}

// ---------- events / notifications ----------
let seen = null, lastState = null;
function emitEvent(ev) {
  if (win && !win.isDestroyed()) win.webContents.send('event', ev);
  if (settings.notify && Notification.isSupported() && ev.notify !== false) {
    try { const n = new Notification({ title: ev.title, body: ev.body, icon: iconPath(), silent: true }); n.on('click', showWin); n.show(); } catch (_) {}
  }
}
function pollEvents() {
  try {
    const cfg = readJson(T('config.json')) || {}; const mode = String(cfg.MODE || 'paper').toLowerCase();
    const ls = listLedgers(); const l = ls.find(x => mode === 'live' ? (x.kind === 'live' && x.name === 'LIVE_' + cfg.LIVE_VARIANT) : (x.kind === 'paper' && x.name === cfg.LIVE_VARIANT));
    if (!l) return;
    const rows = []; for (const ln of readFileClose(path.join(l.dir, 'trades.jsonl'), 'utf8').split('\n')) { if (!ln.trim()) continue; try { rows.push(JSON.parse(ln)); } catch (_) {} }
    const first = seen === null; if (first) seen = new Set();
    const openMap = new Map(rows.filter(r => r.type === 'open').map(r => [r.pid, r]));
    for (const r of rows) {
      const key = r.type + ':' + (r.pid || r.cid || '') + ':' + (r.ts || '');
      if (seen.has(key)) continue; seen.add(key); if (first) continue;
      const A = (r.asset || '').toUpperCase();
      if (r.type === 'open') emitEvent({ kind: 'fill', title: `Fill: ${A} ${r.side}`, body: `${Number(r.shares).toFixed(2)} sh @ ${Number(r.avg).toFixed(3)} · cost $${(r.cost + r.fee).toFixed(2)}`, slug: r.slug });
      else if (r.type === 'settle') emitEvent({ kind: r.win ? 'win' : 'loss', title: `${r.win ? 'WIN' : 'LOSS'}: ${A} ${r.side}`, body: `${r.pnl >= 0 ? '+' : '-'}$${Math.abs(r.pnl).toFixed(2)} (${(r.roi * 100).toFixed(0)}%)`, slug: r.slug });
      else if (r.type === 'redeem' && r.ok) emitEvent({ kind: 'redeem', title: 'Winnings claimed', body: 'Redeemed back to your wallet balance.' });
      else if (r.type === 'void') emitEvent({ kind: 'void', title: 'Position voided', body: 'Refunded at cost.' });
    }
  } catch (_) {}
}
function pollHealth(s) {
  if (lastState && lastState !== s.state) emitEvent({ kind: s.state === 'RUNNING' ? 'up' : 'down', title: s.state === 'RUNNING' ? 'Trader running' : `Trader ${s.state.toLowerCase()}`, body: s.state === 'RUNNING' ? 'Heartbeat is healthy.' : 'The engine is not producing a heartbeat.' });
  lastState = s.state;
}

// ---------- Vault: Polymarket API key / secret / passphrase. Values go main->python over stdin only; never logged or returned. ----------
function vaultRun(cmd, payload) {
  return new Promise(res => {
    const { spawn } = require('child_process');
    let out = '', done = false;
    const fin = o => { if (!done) { done = true; res(o); } };
    try {
      const p = spawn(PY(settings.traderDir), [T('vault.py'), cmd], { cwd: settings.traderDir, windowsHide: true });
      const to = setTimeout(() => { try { p.kill(); } catch (_) {} fin({ ok: false, message: 'Vault timed out' }); }, 60000);
      p.stdout.on('data', d => { out += d; }); p.stderr.on('data', () => {});
      p.on('error', () => { clearTimeout(to); fin({ ok: false, message: 'Vault helper not available' }); });
      p.on('close', () => { clearTimeout(to); try { fin(JSON.parse(out.trim().split('\n').pop())); } catch (_) { fin({ ok: false, message: 'Vault helper error' }); } });
      if (payload) p.stdin.write(JSON.stringify(payload)); p.stdin.end();
    } catch (_) { fin({ ok: false, message: 'Vault helper not available' }); }
  });
}
function setupVaultIpc() {
  ipcMain.handle('vaultStatus', async () => { const r = await vaultRun('us-status'); return (r && r.message === 'unknown command') ? vaultRun('status') : r; });
  ipcMain.handle('vaultUsVerify', () => vaultRun('us-verify'));
  ipcMain.handle('vaultUsDetect', (_e, p) => { const s = v => (typeof v === 'string' ? v.slice(0, 20000) : ''); return vaultRun('us-detect', { text: s(p && p.text), key_id: s(p && p.key_id), secret_key: s(p && p.secret_key) }); });
  ipcMain.handle('vaultUsSave', (_e, p) => { const s = v => (typeof v === 'string' ? v.slice(0, 20000) : ''); return vaultRun('us-save', { text: s(p && p.text), key_id: s(p && p.key_id), secret_key: s(p && p.secret_key) }); });
  ipcMain.handle('vaultVerify', () => vaultRun('verify'));
  ipcMain.handle('vaultDetect', (_e, p) => {
    const s = v => (typeof v === 'string' ? v.slice(0, 20000) : '');
    return vaultRun('detect', { text: s(p && p.text), private_key: s(p && p.private_key), funder: s(p && p.funder), key: s(p && p.key), secret: s(p && p.secret), passphrase: s(p && p.passphrase) });
  });
  ipcMain.handle('vaultSave', (_e, p) => {
    const s = v => (typeof v === 'string' ? v.slice(0, 20000) : '');
    return vaultRun('save', { text: s(p && p.text), private_key: s(p && p.private_key), funder: s(p && p.funder), key: s(p && p.key), secret: s(p && p.secret), passphrase: s(p && p.passphrase) });
  });
}
function setupExtraIpc() {
  setupVaultIpc();
  ipcMain.handle('windows', () => getWindows());
  ipcMain.handle('compare', () => getCompare());
  ipcMain.handle('openMarket', (_e, slug) => { if (/^[a-z0-9]+-updown-5m-\d{9,11}$/.test(String(slug))) shell.openExternal('https://polymarket.com/event/' + slug); return true; });
  ipcMain.handle('prefs', () => ({ notify: settings.notify, sound: settings.sound }));
  ipcMain.handle('setPrefs', (_e, p) => { if (p && typeof p.notify === 'boolean') settings.notify = p.notify; if (p && typeof p.sound === 'boolean') settings.sound = p.sound; writeJson(SETTINGS_FILE(), settings); return { notify: settings.notify, sound: settings.sound }; });
  ipcMain.handle('testNotify', () => { emitEvent({ kind: 'win', title: 'Tickwise', body: 'Test notification - alerts are working.' }); return true; });
}
async function selftest(out) {
  const res = { startedAt: new Date().toISOString() };
  await sleep(4000);
  const s0 = await getStatus(); res.before = { state: s0.state, hbAge: s0.hbAge, pid: s0.enginePid };
  const st = await guard(doStop)(); res.stop = st; const s1 = await getStatus(); res.afterStop = { state: s1.state, hbAge: s1.hbAge, stopFile: s1.stopFile, task: sys.task };
  await sleep(3000);
  const sr = await guard(doStart)(); res.start = sr; await sleep(3000); const s2 = await getStatus(); res.afterStart = { state: s2.state, hbAge: s2.hbAge, pid: s2.enginePid, stopFile: s2.stopFile, task: sys.task, watchdog: sys.watchdog };
  res.venue = s2.venue; res.hbVenue = s2.hb && s2.hb.venue;
  try { const v = await vaultRun('us-status'); res.vaultUs = { ok: !!(v && v.ok), hasUsSection: !!(v && v.us), usKeySet: !!(v && v.us && v.us.file) }; } catch (_) {}
  fs.writeFileSync(out, JSON.stringify(res, null, 2)); quitting = true; app.quit();
}
async function screenshots(dir) {
  fs.mkdirSync(dir, { recursive: true }); win.setContentSize(1280, 1560); await sleep(7000);
  for (const t of ['dash', 'trades', 'compare', 'log', 'set']) {
    await win.webContents.executeJavaScript(`window.__tab && window.__tab('${t}')`); await sleep(1800);
    const img = await win.webContents.capturePage(); fs.writeFileSync(path.join(dir, `shot_${t}.png`), img.toPNG());
  }
  quitting = true; app.quit();
}

// ---------- window / tray ----------
function createWindow(hidden) {
  win = new BrowserWindow({ width: 1180, height: 820, minWidth: 980, minHeight: 640, show: false, backgroundColor: '#0b0f17', title: 'Tickwise', icon: iconPath(), autoHideMenuBar: true,
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, nodeIntegration: false, sandbox: true } });
  win.setMenuBarVisibility(false);
  win.loadFile(path.join(__dirname, 'renderer', 'index.html'));
  win.once('ready-to-show', () => { if (!hidden) win.show(); });
  win.on('close', e => { if (!quitting && settings.minimizeToTray) { e.preventDefault(); win.hide(); } });
  win.webContents.on('will-navigate', e => e.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
}
function showWin() { if (!win) createWindow(false); win.show(); win.focus(); }
function createTray() {
  tray = new Tray(nativeImage.createFromPath(iconPath()).resize({ width: IS_WIN ? 16 : 18, height: IS_WIN ? 16 : 18 }));
  tray.setToolTip('Tickwise');
  const rebuild = (st) => tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open Tickwise', click: showWin }, { type: 'separator' },
    { label: st || 'Status: …', enabled: false }, { type: 'separator' },
    { label: 'Start trading', click: () => guard(doStart)() }, { label: 'Stop trading', click: () => guard(doStop)() }, { type: 'separator' },
    { label: 'Quit Tickwise (trader keeps running)', click: () => { quitting = true; app.quit(); } }]));
  rebuild();
  tray.on('click', showWin);
  setInterval(async () => { try { const s = await getStatus(); const t = `Tickwise - ${s.state} · ${s.mode.toUpperCase()}`; tray.setToolTip(t); rebuild('Status: ' + s.state + ' · ' + s.mode.toUpperCase()); } catch (_) {} }, 10000);
}

// ---------- first run: install the bundled trader engine into traderDir (published build) ----------
async function ensureEngine() {
  if (!app.isPackaged) return;
  const src = path.join(process.resourcesPath, 'engine');
  if (!fs.existsSync(src)) return;
  const dst = settings.traderDir;
  const fresh = !fs.existsSync(path.join(dst, 'engine.py'));
  const noVenv = !fs.existsSync(PY(dst));
  if (!fresh && !fs.existsSync(path.join(dst, 'voice'))) { try { fs.cpSync(path.join(src, 'voice'), path.join(dst, 'voice'), { recursive: true, force: false }); } catch (_) {} }
  if (!fresh && !noVenv) return;
  if (fresh) {
    fs.mkdirSync(dst, { recursive: true });
    fs.cpSync(src, dst, { recursive: true, force: false, errorOnExist: false });
  }
  const r = await dialog.showMessageBox({ type: 'info', buttons: ['Set up for Polymarket', 'Set up for Polymarket US', 'Later'], defaultId: 0, cancelId: 2, title: 'Tickwise setup',
    message: 'Set up the Tickwise trading engine?',
    detail: 'Choose your exchange: Polymarket (polymarket.com, international) or Polymarket US (polymarket.us, for verified US accounts, no VPN). You can change it later in Settings.\n\n' + (IS_WIN ? `Tickwise installs its Python engine into ${dst} (needs Python 3.12; installed with winget if missing) and registers the "PolyPaperLive" background task.\n\nIt starts in PAPER mode (no real money). To trade live: Vault tab -> add your Polymarket private key, then follow the README to switch MODE to live.` : `Tickwise installs its Python engine into ${dst} (uses Python 3.12 if installed, otherwise downloads a private copy - no admin needed) and registers the com.tickwise.polypaperlive launchd agent. A Terminal window shows progress.\n\nIt starts in PAPER mode (no real money). Press Start when setup finishes. To trade live: Vault tab -> add your Polymarket private key, then follow the README to switch MODE to live.`) });
  if (r.response === 2) return;
  // Exchange choice: write config.json now (setup keeps an existing config.json). Polymarket US = polymarket.us (no VPN).
  try {
    const cp = path.join(dst, 'config.json');
    if (!fs.existsSync(cp)) { const c = readJson(path.join(dst, 'config.example.json')) || {}; c.VENUE = r.response === 1 ? 'us' : 'international'; writeJson(cp, c); }
    else if (r.response === 1) { const c = readJson(cp); if (c) { c.VENUE = 'us'; writeJson(cp, c); } }
  } catch (_) {}
  const { spawn } = require('child_process');
  if (!IS_WIN) {
    // macOS: make the scripts executable and run setup.sh in Terminal so the user can watch progress
    try { for (const f of [...fs.readdirSync(dst).filter(x => x.endsWith('.sh')).map(x => path.join(dst, x)), path.join(dst, 'voice', 'run_voice.sh')]) { try { fs.chmodSync(f, 0o755); } catch (_) {} } } catch (_) {}
    try { spawn('/usr/bin/open', ['-a', 'Terminal', path.join(dst, 'setup.sh')], { detached: true, stdio: 'ignore' }).unref(); } catch (_) {}
    return;
  }
  try { spawn('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.join(dst, 'setup.ps1')], { cwd: dst, detached: true, stdio: 'ignore', windowsHide: false }).unref(); } catch (_) {}
}

// ---------- upgrade: offer to update the installed engine's PROGRAM files (never config.json, keys, ledgers or logs) ----------
const ENGINE_CODE = f => /\.(py|ps1|sh)$/i.test(f) || f === 'config.example.json' || f === 'requirements.txt';
async function offerEngineUpdate() {
  if (!app.isPackaged || process.argv.includes('--selftest')) return;
  const src = path.join(process.resourcesPath, 'engine'), dst = settings.traderDir;
  if (!fs.existsSync(src) || !fs.existsSync(path.join(dst, 'engine.py'))) return;
  const diff = fs.readdirSync(src).filter(f => ENGINE_CODE(f) && fs.statSync(path.join(src, f)).isFile()).filter(f => {
    try { return !fs.readFileSync(path.join(src, f)).equals(fs.readFileSync(path.join(dst, f))); } catch (_) { return true; }
  });
  if (!diff.length || settings.engineUpdateSkipped === app.getVersion()) return;
  const r = await dialog.showMessageBox(win, { type: 'question', buttons: ['Update engine', 'Not now'], defaultId: 0, cancelId: 1, title: 'Tickwise engine update',
    message: `Update the trading engine to the version bundled with Tickwise ${app.getVersion()}?`,
    detail: `This version adds Polymarket US support (Settings -> Exchange). ${diff.length} program file(s) in ${dst} will be replaced. Your config.json, keys, ledgers and logs are NOT touched; the old files are backed up to backups\\engine_<time>. The trader is stopped and restarted outside the 15-80 s entry zone.` });
  if (r.response !== 0) { settings.engineUpdateSkipped = app.getVersion(); try { writeJson(SETTINGS_FILE(), settings); } catch (_) {} return; }
  if (busy) return; busy = true;
  try {
    while ((Math.floor(Date.now() / 1000) % 300) >= 205 && (Math.floor(Date.now() / 1000) % 300) <= 290) await new Promise(z => setTimeout(z, 1000));
    await doStop();
    const bk = path.join(dst, 'backups', 'engine_' + new Date().toISOString().replace(/[:.]/g, '-')); fs.mkdirSync(bk, { recursive: true });
    for (const f of diff) { try { if (fs.existsSync(path.join(dst, f))) fs.copyFileSync(path.join(dst, f), path.join(bk, f)); } catch (_) {} fs.copyFileSync(path.join(src, f), path.join(dst, f)); if (!IS_WIN && f.endsWith('.sh')) { try { fs.chmodSync(path.join(dst, f), 0o755); } catch (_) {} } }
    const s2 = await doStart();
    try { new Notification({ title: 'Tickwise engine updated', body: `${diff.length} file(s) updated. ${s2.message}`, icon: iconPath(), silent: true }).show(); } catch (_) {}
  } catch (e) { dialog.showMessageBox(win, { type: 'error', title: 'Engine update', message: 'Engine update failed', detail: scrub(String(e && e.message || e)) }); }
  finally { busy = false; }
}

app.on('second-instance', showWin);
app.on('activate', () => { if (settings) showWin(); });
app.on('before-quit', () => { quitting = true; });
app.on('window-all-closed', () => { /* stay in tray */ });
app.whenReady().then(async () => {
  settings = loadSettings();
  try { await ensureEngine(); } catch (_) {}
  setupIpc(); setupExtraIpc(); createTray();
  createWindow(process.argv.includes('--hidden'));
  probeSystem(); probeWallet();
  setTimeout(() => { offerEngineUpdate().catch(() => {}); }, 4000);
  pollEvents(); setInterval(pollEvents, 3000);
  setInterval(async () => { try { pollHealth(await getStatus()); } catch (_) {} }, 5000);
  const ti = process.argv.findIndex(a => a === '--selftest'); if (ti > 0) selftest(process.argv[ti + 1]);
  const si = process.argv.findIndex(a => a === '--shots'); if (si > 0) screenshots(process.argv[si + 1]);
  setInterval(probeSystem, 30000);
  setInterval(probeWallet, 180000);
});
