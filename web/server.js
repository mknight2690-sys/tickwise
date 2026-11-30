'use strict';
// Tickwise Web: serves the Tickwise renderer over HTTP and answers its calls with the desktop app's own main.js logic.
// Run with: Tickwise.exe (ELECTRON_RUN_AS_NODE=1) server.js   or   node server.js
const Module = require('module'), path = require('path'), fs = require('fs'), http = require('http'), crypto = require('crypto');
const { voiceProxy } = require('./voice_proxy');
const CFG = JSON.parse(fs.readFileSync(process.env.TW_WEB_CONFIG || path.join(__dirname, 'web_config.json'), 'utf8').replace(/^\uFEFF/, ''));
const DATA = CFG.dataDir || path.join(__dirname, 'data'); fs.mkdirSync(DATA, { recursive: true });
const USERDATA = path.join(DATA, 'userData'); fs.mkdirSync(USERDATA, { recursive: true });
fs.writeFileSync(path.join(USERDATA, 'settings.json'), JSON.stringify({ traderDir: CFG.traderDir, taskName: 'PolyPaperLive', minimizeToTray: true, notify: true, sound: true }));
const LOG = path.join(DATA, 'web.log');
function log(...a) { try { fs.appendFileSync(LOG, new Date().toISOString() + ' ' + a.join(' ') + '\n'); } catch (_) {} }

// ---- electron stub so the desktop main.js runs headless ----
const H = {}; const EV = []; let evSeq = 0;
function pushEv(ev) { EV.push({ seq: ++evSeq, ts: Date.now(), ev }); while (EV.length > 300) EV.shift(); }
const noop = () => {};
const stub = {
  app: { setAppUserModelId: noop, requestSingleInstanceLock: () => true, quit: noop, on: noop, whenReady: () => Promise.resolve(), getPath: () => USERDATA,
    isPackaged: false, getLoginItemSettings: () => ({ openAtLogin: false }), setLoginItemSettings: noop, getVersion: () => '1.0.0-web' },
  BrowserWindow: class { constructor() { this.webContents = { send: (_c, ev) => pushEv(ev), on: noop, setWindowOpenHandler: noop }; } setMenuBarVisibility() {} loadFile() {} once() {} on() {} show() {} hide() {} focus() {} isDestroyed() { return false; } },
  Tray: class { setToolTip() {} setContextMenu() {} on() {} },
  Menu: { buildFromTemplate: () => ({}) }, ipcMain: { handle: (n, f) => { H[n] = f; } }, dialog: {},
  nativeImage: { createFromPath: () => ({ resize: () => ({}) }) }, shell: { openPath: noop, openExternal: noop },
  Notification: class { static isSupported() { return false; } }
};
process.on('unhandledRejection', e => log('unhandled', e && e.stack || e)); process.on('uncaughtException', e => log('uncaught', e && e.stack || e));
const _load = Module._load; Module._load = function (r, ...a) { return r === 'electron' ? stub : _load.call(this, r, ...a); };
require(CFG.mainJs || path.join(__dirname, 'tickwise_main.js'));

// ---- auth: salted scrypt hash of the passcode, lockout, 30-day sessions ----
const SESS_F = path.join(DATA, 'sessions.json'); let SESS = {};
try { SESS = JSON.parse(fs.readFileSync(SESS_F, 'utf8')); } catch (_) {}
const saveSess = () => { const now = Date.now(); for (const k in SESS) if (SESS[k] < now) delete SESS[k]; try { fs.writeFileSync(SESS_F, JSON.stringify(SESS)); } catch (_) {} };
const MAXAGE = 30 * 24 * 3600;
const sha = s => crypto.createHash('sha256').update(s).digest('hex');
function checkCode(code) {
  const a = crypto.scryptSync(String(code || ''), Buffer.from(CFG.auth.salt, 'hex'), 32, { N: CFG.auth.N, r: 8, p: 1, maxmem: 256 * 1024 * 1024 });
  return crypto.timingSafeEqual(a, Buffer.from(CFG.auth.hash, 'hex'));
}
const FAIL = new Map(); let GFAIL = []; let GLOCK = 0;
const WIN = 15 * 60 * 1000;
function clientIp(req) {
  const ra = req.socket.remoteAddress || '';
  if (/^(::ffff:)?127\.0\.0\.1$|^::1$/.test(ra) && req.headers['x-forwarded-for']) return String(req.headers['x-forwarded-for']).split(',')[0].trim();
  return ra;
}
function locked(ip) { const f = FAIL.get(ip); const now = Date.now(); if (GLOCK > now) return GLOCK; if (f && f.until > now) return f.until; return 0; }
function fail(ip) {
  const now = Date.now(); let f = FAIL.get(ip); if (!f || now - f.first > WIN) f = { n: 0, first: now, until: 0 };
  f.n++; if (f.n >= 5) { f.until = now + WIN; log('lockout', ip); } FAIL.set(ip, f);
  GFAIL = GFAIL.filter(t => now - t < WIN); GFAIL.push(now); if (GFAIL.length >= 30) { GLOCK = now + WIN; log('global lockout'); }
}
function cookies(req) { const o = {}; for (const p of String(req.headers.cookie || '').split(';')) { const i = p.indexOf('='); if (i > 0) o[p.slice(0, i).trim()] = p.slice(i + 1).trim(); } return o; }
function authed(req) { const t = cookies(req).tw_s; if (!t) return false; const e = SESS[sha(t)]; return !!(e && e > Date.now()); }

// ---- http ----
const PUB = path.join(__dirname, 'public');
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.json': 'application/json', '.webmanifest': 'application/manifest+json' };
const SEC = { 'X-Frame-Options': 'DENY', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Strict-Transport-Security': 'max-age=31536000',
  'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'", 'Cache-Control': 'no-store' };
function send(res, code, body, type, extra) { res.writeHead(code, Object.assign({ 'Content-Type': type || 'application/json' }, SEC, extra || {})); res.end(typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body)); }
function body(req) { return new Promise(r => { let b = ''; req.on('data', d => { b += d; if (b.length > 1e5) req.destroy(); }); req.on('end', () => { try { r(JSON.parse(b || '{}')); } catch (_) { r({}); } }); }); }
const ALLOW = new Set(['vaultStatus', 'vaultVerify', 'vaultSave', 'vaultDetect', 'vaultUsSave', 'vaultUsDetect', 'vaultUsVerify', 'setVenue', 'windows', 'compare', 'prefs', 'setPrefs', 'status', 'log', 'wallet', 'busy', 'start', 'stop', 'restart', 'task', 'setMode', 'setBankroll', 'setMaxPerWindow']);
function serveFile(res, f) {
  const p = path.normalize(path.join(PUB, f)); if (!p.startsWith(PUB)) return send(res, 404, { error: 'not found' });
  fs.readFile(p, (e, d) => e ? send(res, 404, { error: 'not found' }) : send(res, 200, d, MIME[path.extname(p)] || 'application/octet-stream'));
}

// ---- /api/rk2 -> Rakazo2 hub (127.0.0.1:18899). Hub token stays server-side. ----
function rk2Proxy(req, res, ok) {
  const h = { 'content-type': req.headers['content-type'] || 'application/json', accept: req.headers.accept || '*/*' };
  if (req.headers['x-rk2-token']) h['x-rk2-token'] = req.headers['x-rk2-token'];
  if (req.headers['x-tw-pass']) h['x-tw-pass'] = req.headers['x-tw-pass'];
  if (ok) { if (req.method !== 'GET' && req.headers['x-tw'] !== '1' && !h['x-tw-pass'] && !h['x-rk2-token']) return send(res, 403, { error: 'bad request' }); try { h['x-rk2-token'] = fs.readFileSync('C:\\Rakazo2\\hub\\data\\token', 'utf8').trim(); } catch (_) {} }
  if (req.headers['content-length']) h['content-length'] = req.headers['content-length'];
  const up = http.request({ host: '127.0.0.1', port: 18899, path: req.url, method: req.method, headers: h }, ur => {
    const o = { 'content-type': ur.headers['content-type'] || 'application/json', 'cache-control': 'no-cache' };
    if (/event-stream/.test(o['content-type'])) { o.connection = 'keep-alive'; o['x-accel-buffering'] = 'no'; res.socket && res.socket.setNoDelay && res.socket.setNoDelay(true); }
    if (ur.headers['set-cookie']) o['set-cookie'] = ur.headers['set-cookie'];
    res.writeHead(ur.statusCode, o); ur.pipe(res);
  });
  up.on('error', () => { if (!res.headersSent) res.writeHead(502, { 'content-type': 'application/json' }); res.end('{"error":"Rakazo hub is not running"}'); });
  res.on('close', () => up.destroy()); req.pipe(up);
}
const server = http.createServer(async (req, res) => {
  try {
    const u = new URL(req.url, 'http://x'); const p = u.pathname; const ip = clientIp(req);
    if (p === '/api/health') return send(res, 200, { ok: true, app: 'tickwise-web' });
    if (p === '/login' || p === '/login.html') return serveFile(res, 'login.html');
    if (/^\/(login\.css|login\.js|icon\.png|manifest\.webmanifest)$/.test(p)) return serveFile(res, p.slice(1));
    if (p === '/api/login' && req.method === 'POST') {
      if (req.headers['x-tw'] !== '1') return send(res, 403, { error: 'bad request' });
      const lk = locked(ip); if (lk) return send(res, 429, { error: 'locked', retryInSec: Math.ceil((lk - Date.now()) / 1000) });
      const b = await body(req);
      if (!/^\d{4,12}$/.test(String(b.code || '')) || !checkCode(b.code)) { fail(ip); log('login fail', ip); const l2 = locked(ip); return send(res, 401, l2 ? { error: 'locked', retryInSec: Math.ceil((l2 - Date.now()) / 1000) } : { error: 'wrong code', left: 5 - (FAIL.get(ip) || { n: 0 }).n }); }
      FAIL.delete(ip); const t = crypto.randomBytes(32).toString('base64url'); SESS[sha(t)] = Date.now() + MAXAGE * 1000; saveSess(); log('login ok', ip);
      return send(res, 200, { ok: true }, null, { 'Set-Cookie': `tw_s=${t}; Path=/; Max-Age=${MAXAGE}; HttpOnly; Secure; SameSite=Strict` });
    }
    if (!authed(req)) { if (p.startsWith('/api/')) return send(res, 401, { error: 'login required' }); res.writeHead(302, Object.assign({ Location: '/login' }, SEC)); return res.end(); }
    if (p.startsWith('/api/voice/')) return voiceProxy(req, res);   // Tickwise Voice (see VOICE_API.md)
    if (p === '/api/logout' && req.method === 'POST') { const t = cookies(req).tw_s; if (t) { delete SESS[sha(t)]; saveSess(); } return send(res, 200, { ok: true }, null, { 'Set-Cookie': 'tw_s=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict' }); }
    if (p === '/api/events') { const s = Number(u.searchParams.get('since') || 0); return send(res, 200, { seq: evSeq, init: s === 0, events: s === 0 ? [] : EV.filter(e => e.seq > s) }); }
    if (p.startsWith('/api/ext/')) { // hook for other tabs (e.g. Rakazo): serves <dataDir>/ext/<name>.json written by their worker
      const n = p.slice(9); if (!/^[a-z0-9_-]{1,40}$/.test(n)) return send(res, 404, { error: 'not found' });
      const f = path.join(DATA, 'ext', n + '.json'); return fs.readFile(f, (e, d) => e ? send(res, 404, { error: 'no data', name: n }) : send(res, 200, d));
    }
    const m = p.match(/^\/api\/invoke\/([A-Za-z]+)$/);
    if (m && req.method === 'POST') {
      if (req.headers['x-tw'] !== '1') return send(res, 403, { error: 'bad request' });
      const ch = m[1]; const b = await body(req); const args = Array.isArray(b.args) ? b.args : [];
      if (ch === 'openMarket') { const s = String(args[0] || ''); return send(res, 200, { result: /^[a-z0-9]+-updown-5m-\d{9,11}$/.test(s) ? { url: 'https://polymarket.com/event/' + s } : null }); }
      if (['setLogin', 'openDir', 'testNotify'].includes(ch)) return send(res, 200, { result: false });
      if (!ALLOW.has(ch) || !H[ch]) return send(res, 404, { error: 'unknown call' });
      if (['start', 'stop', 'restart', 'task', 'setMode', 'setVenue', 'setBankroll', 'setMaxPerWindow'].includes(ch)) log('action', ch, JSON.stringify(args), ip);
      const r = await H[ch](null, ...args); return send(res, 200, { result: r === undefined ? null : r });
    }
    if (req.method === 'GET') return serveFile(res, p === '/' ? 'index.html' : p.slice(1));
    send(res, 404, { error: 'not found' });
  } catch (e) { log('err', e && e.stack || e); try { send(res, 500, { error: 'server error' }); } catch (_) {} }
});
server.listen(CFG.port || 8787, CFG.host || '127.0.0.1', () => log('listening', CFG.host || '127.0.0.1', CFG.port || 8787));
