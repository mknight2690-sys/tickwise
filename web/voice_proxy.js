'use strict';
// /api/voice/* -> Tickwise Voice service (127.0.0.1:18896). Mount AFTER the passcode check. No deps.
const http = require('http');
const PORT = +(process.env.TW_VOICE_PORT || 18896);
const GET_OK = /^\/(health|events(\?since=-?\d{1,12})?|audio\/[0-9a-f]{20}\.mp3)$/;
function voiceProxy(req, res) {
  const sub = req.url.slice('/api/voice'.length) || '/';
  const ok = (req.method === 'GET' && GET_OK.test(sub)) || (req.method === 'POST' && sub === '/test' && req.headers['x-tw'] === '1');
  if (!ok) { res.writeHead(404, { 'content-type': 'application/json' }); return res.end('{"error":"not found"}'); }
  const up = http.request({ host: '127.0.0.1', port: PORT, path: sub, method: req.method, timeout: 30000, headers: { 'content-type': 'application/json', 'content-length': req.headers['content-length'] || 0 } }, ur => {
    const h = { 'content-type': ur.headers['content-type'] || 'application/json', 'cache-control': ur.headers['cache-control'] || 'no-store', 'x-content-type-options': 'nosniff' };
    if (ur.headers['content-length']) h['content-length'] = ur.headers['content-length'];
    res.writeHead(ur.statusCode, h); ur.pipe(res);
  });
  up.on('timeout', () => up.destroy());
  up.on('error', () => { if (!res.headersSent) res.writeHead(502, { 'content-type': 'application/json' }); res.end('{"error":"voice service is not running"}'); });
  res.on('close', () => up.destroy());
  req.pipe(up);
}
module.exports = { voiceProxy };
