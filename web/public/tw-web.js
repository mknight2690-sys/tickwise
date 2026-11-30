// Web bridge: same window.tw API the desktop preload exposes, over HTTPS to the Tickwise Web server.
(function () {
  async function call(ch, args) {
    const r = await fetch('/api/invoke/' + ch, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-TW': '1' }, body: JSON.stringify({ args }) });
    if (r.status === 401) { location.href = '/login'; return null; }
    const j = await r.json().catch(() => ({}));
    if (ch === 'openMarket' && j.result && j.result.url) window.open(j.result.url, '_blank', 'noopener');
    return j.result === undefined ? null : j.result;
  }
  const tw = {};
  ['windows', 'compare', 'openMarket', 'prefs', 'setPrefs', 'testNotify', 'status', 'log', 'wallet', 'busy', 'start', 'stop', 'restart', 'task', 'setMode', 'setBankroll', 'setMaxPerWindow', 'setLogin', 'openDir', 'vaultStatus', 'vaultVerify', 'vaultSave', 'vaultDetect', 'vaultUsSave', 'vaultUsDetect', 'vaultUsVerify', 'setVenue']
    .forEach(c => { tw[c] = (...a) => call(c, a); });
  const cbs = []; let since = 0;
  tw.onEvent = cb => cbs.push(cb);
  async function poll() {
    try {
      const r = await fetch('/api/events?since=' + since, { credentials: 'same-origin' });
      if (r.status === 401) { location.href = '/login'; return; }
      if (r.ok) { const j = await r.json(); for (const e of j.events) cbs.forEach(cb => { try { cb(e.ev); } catch (_) {} }); since = j.seq || since; }
    } catch (_) {}
    setTimeout(poll, 3000);
  }
  poll();
  tw.logout = async () => { await fetch('/api/logout', { method: 'POST', credentials: 'same-origin', headers: { 'X-TW': '1' } }); location.href = '/login'; };
  window.tw = tw;
  document.documentElement.classList.add('web');
})();
