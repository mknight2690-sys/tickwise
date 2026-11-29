/* Tickwise Voice: speaks fills / wins / losses. Works in the Electron app and the phone web page.
   Events come from the Tickwise Voice service on the VPS (optional local voice service).
   Electron (file://) talks to http://127.0.0.1:18896 ; the web page talks to same-origin /api/voice/ (passcode protected proxy). */
(function () {
  'use strict';
  var IS_APP = location.protocol === 'file:';
  var BASE = window.TW_VOICE_BASE || (IS_APP ? 'http://127.0.0.1:18896' : '/api/voice');
  var PREFS_STORE_NAME = 'tw_voice_prefs_v1';
  var P = { mute: false, vol: 0.9, fill: true, win: true, loss: true, notif: true };
  try { Object.assign(P, JSON.parse(localStorage.getItem(PREFS_STORE_NAME) || '{}')); } catch (_) {}
  var save = function () { try { localStorage.setItem(PREFS_STORE_NAME, JSON.stringify(P)); } catch (_) {} };
  var HDR = { 'X-TW': '1' };
  window.__twv = function () { return { unlocked: unlocked, welcomePlayed: welcomePlayed, state: ctx && ctx.state, since: since, q: queue.length, playing: playing, online: online, lastErr: lastErr, P: P }; };
  var ctx = null, gain = null, unlocked = false, welcomePlayed = false, welcomeAudio = null, since = -1, queue = [], playing = false, online = false, lastErr = '';
  var WELCOME_SRC = 'voice-on.mp3', WELCOME_TEXT = "Voice is on. I'll call out your fills and wins.";
  try { fetch(WELCOME_SRC, { credentials: IS_APP ? 'omit' : 'same-origin', cache: 'force-cache' }).catch(function () {}); } catch (_) {}

  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }

  /* ---------- audio unlock (iPhone Safari needs one tap per page load) ---------- */
  function ensureCtx() {
    if (!ctx) {
      var AC = window.AudioContext || window.webkitAudioContext; if (!AC) return null;
      ctx = new AC(); gain = ctx.createGain(); gain.gain.value = P.vol; gain.connect(ctx.destination);
    }
    return ctx;
  }
  function greet() {
    if (welcomePlayed) return;
    welcomePlayed = true;
    try {
      if (!P.mute) {
        if (!welcomeAudio) { welcomeAudio = new Audio(); welcomeAudio.preload = 'auto'; }
        welcomeAudio.volume = P.vol;
        welcomeAudio.src = WELCOME_SRC;          // play() in this same turn so iPhone Safari allows it; src is already in cache from the preload fetch
        var p = welcomeAudio.play();
        if (p && p.catch) p.catch(function () { speakFallback(WELCOME_TEXT, function () {}); });
      }
    } catch (_) { try { if (!P.mute) speakFallback(WELCOME_TEXT, function () {}); } catch (__) {} }
    try { tkPush({ kind: 'on', title: 'Voice on', body: "I'll call out your fills and wins.", text: WELCOME_TEXT, ts: Date.now() / 1000 }); } catch (_) {}
  }
  function unlock() {
    var c = ensureCtx(); if (!c) return;
    try { if (c.state !== 'running') c.resume(); var b = c.createBuffer(1, 1, 22050), s = c.createBufferSource(); s.buffer = b; s.connect(c.destination); s.start(0); } catch (_) {}
    try { if (window.speechSynthesis) { var u = new SpeechSynthesisUtterance(' '); u.volume = 0; speechSynthesis.speak(u); } } catch (_) {}
    unlocked = true;
    greet();
    render();
  }
  ['pointerdown', 'touchend', 'click', 'keydown'].forEach(function (ev) { document.addEventListener(ev, function once() { if (!unlocked || (ctx && ctx.state !== 'running')) unlock(); }, { passive: true }); });
  if (IS_APP) setTimeout(unlock, 300);   // Electron allows autoplay
  function soundOn() { return !!ctx && ctx.state === 'running'; }

  /* ---------- playback ---------- */
  function pickVoice() {
    var vs = (window.speechSynthesis && speechSynthesis.getVoices && speechSynthesis.getVoices()) || [];
    var en = vs.filter(function (v) { return /^en/i.test(v.lang) && !/zira/i.test(v.name); });
    return en.find(function (v) { return /ava|samantha|allison|zoe|jenny|aria|sonia|serena|female/i.test(v.name); }) || en[0] || null;
  }
  function speakFallback(text, done) {
    try {
      var u = new SpeechSynthesisUtterance(text.replace(/X R P/g, 'XRP')); var v = pickVoice(); if (v) u.voice = v; u.rate = 0.92; u.pitch = 0.95; u.volume = P.vol;
      u.onend = u.onerror = function () { done(); }; speechSynthesis.speak(u);
    } catch (_) { done(); }
  }
  function playEvent(e, done) {
    var fin = false, finish = function () { if (!fin) { fin = true; done(); } };
    var c = ensureCtx();
    if (!c || !e.audio) return speakFallback(e.text, finish);
    fetch(BASE + '/audio/' + e.audio + '.mp3', { credentials: IS_APP ? 'omit' : 'same-origin' }).then(function (r) {
      if (!r.ok) throw new Error('audio ' + r.status); return r.arrayBuffer();
    }).then(function (ab) {
      return new Promise(function (res, rej) { c.decodeAudioData(ab, res, rej); });
    }).then(function (buf) {
      var s = c.createBufferSource(); s.buffer = buf; var g = c.createGain(); g.gain.value = e.kind === 'loss' ? 0.75 : 1; s.connect(g); g.connect(gain); gain.gain.value = P.vol;
      s.onended = finish; s.start(0); setTimeout(finish, (buf.duration + 3) * 1000);
    }).catch(function (err) { lastErr = String(err && err.message || err); speakFallback(e.text, finish); });
  }
  function pump() {
    if (playing || !queue.length) return;
    var e = queue.shift(); playing = true;
    var done = function () { playing = false; setTimeout(pump, 150); };
    if (P.mute || (e.kind !== 'alert' && !P[e.kind]) || !soundOn()) return done();
    playEvent(e, done);
  }

  /* ---------- notifications (page open / installed app; lock-screen push needs ntfy, see VOICE_API.md) ---------- */
  function notify(e) {
    if (!P.notif || IS_APP || !('Notification' in window) || Notification.permission !== 'granted' || (e.kind !== 'alert' && !P[e.kind])) return;
    if (!document.hidden) return;     // the page already shows its own toast when visible
    try { var n = new Notification(e.title, { body: e.body, icon: 'icon.png', tag: 'tw-' + e.seq, silent: true }); n.onclick = function () { window.focus(); n.close(); }; } catch (_) {}
  }
  function fallbackToast(e) {
    if (typeof window.toast === 'function') return;   // Tickwise already toasts fills/wins itself
    var box = document.getElementById('toasts') || document.body; var d = el('div', 'toast ' + e.kind); d.appendChild(el('b', '', e.title)); d.appendChild(el('span', '', e.body)); box.appendChild(d); setTimeout(function () { d.remove(); }, 6500);
  }


  /* ---------- bottom ticker: every fill / win / loss slides in along the bottom (works muted, no sound needed) ---------- */
  var tk = null, tkQ = [], tkShown = 0, TK_MAX = 3, TK_MS = 6500;
  function usd(x) { return (x < 0 ? '-' : '+') + '$' + Math.abs(x).toFixed(2); }
  function tkLine(e) {
    if (e.kind === 'on') return { tag: 'VOICE', main: 'Voice on', sub: e.body || "I'll call out your fills and wins." };
    var who = (e.asset || '') + ' ' + (e.side || '');
    if (e.kind === 'fill') return { tag: 'FILL', main: who, sub: (e.shares != null ? Math.round(e.shares) + ' sh @ ' + Math.round((e.avg || 0) * 100) + '\u00a2' : e.body) };
    return { tag: e.kind === 'win' ? 'WIN' : 'LOSS', main: who, sub: e.pnl != null ? usd(e.pnl) : e.body };
  }
  function tkDetail(e) {
    var d = [], t = new Date((e.ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' });
    d.push(t);
    if (e.shares != null) d.push(e.shares + ' shares @ ' + ((e.avg || 0) * 100).toFixed(1) + '\u00a2');
    if (e.kind === 'fill' && e.cost != null) d.push('cost $' + e.cost.toFixed(2) + (e.tau != null ? ' \u00b7 ' + Math.round(e.tau) + 's left' : ''));
    if (e.kind !== 'fill' && e.pnl != null) d.push('P&L ' + usd(e.pnl) + (e.roi != null ? ' (' + Math.round(e.roi * 100) + '%)' : ''));
    if (e.test) d.push('(test)');
    return d.join(' \u00b7 ');
  }
  function tkCard(e) {
    var L = tkLine(e), c = el('div', 'twv-card ' + e.kind), gone = false, timer = null;
    c.appendChild(el('span', 'twv-tag', L.tag)); c.appendChild(el('span', 'twv-main', L.main)); c.appendChild(el('span', 'twv-sub', L.sub)); c.appendChild(el('div', 'twv-det', tkDetail(e)));
    function dismiss() { if (gone) return; gone = true; c.classList.add('out'); setTimeout(function () { c.remove(); tkShown--; tkShow(); }, 350); }
    c.onclick = function () { var open = c.classList.toggle('open'); clearTimeout(timer); timer = setTimeout(dismiss, open ? 15000 : 1200); };   // tap: show detail (stays 15s); tap again: close
    timer = setTimeout(dismiss, TK_MS);
    return c;
  }
  function tkShow() {
    if (!tk) { tk = el('div', 'twv-tk'); tk.setAttribute('aria-live', 'polite'); document.body.appendChild(tk); }
    while (tkShown < TK_MAX && tkQ.length) {
      var c = tkCard(tkQ.shift()); tk.appendChild(c); tkShown++;
      requestAnimationFrame(function (c) { return function () { c.classList.add('in'); }; }(c));
    }
  }
  function tkPush(e) { if (tkQ.length > 12) tkQ.shift(); tkQ.push(e); tkShow(); }

  /* ---------- poll ---------- */
  function poll() {
    fetch(BASE + '/events?since=' + since, { credentials: IS_APP ? 'omit' : 'same-origin', headers: HDR, cache: 'no-store' }).then(function (r) {
      if (r.status === 401) { location.href = '/login'; throw new Error('login'); }
      if (!r.ok) throw new Error('http ' + r.status); return r.json();
    }).then(function (j) {
      online = true; lastErr = '';
      if (since < 0) { since = j.seq; }
      else (j.events || []).forEach(function (e) { since = Math.max(since, e.seq); if (queue.length < 4 || e.kind !== 'fill') queue.push(e); if (e.kind === 'alert') { try { if (typeof window.toast === 'function') window.toast({ kind: 'down', title: e.title, body: e.body }); } catch (_) {} } notify(e); fallbackToast(e); });   // bottom ticker removed for fills/wins/losses: native Tickwise banner already shows them (Dad t846u)
      if (j.seq < since) since = j.seq;   // service restarted with a fresh counter
      pump(); render();
    }).catch(function (e) { online = false; lastErr = String(e && e.message || e); render(); }).then(function () { setTimeout(poll, online ? 1500 : 5000); });
  }

  /* ---------- UI ---------- */
  var btn, panel, banner, stat;
  function build() {
    banner = el('button', 'twv-banner', '\uD83D\uDD0A Tap to enable voice announcements'); banner.type = 'button'; banner.onclick = unlock; document.body.appendChild(banner);
    btn = el('button', 'twv-btn'); btn.type = 'button'; btn.setAttribute('aria-label', 'Voice announcements'); btn.onclick = function () { panel.classList.toggle('open'); render(); }; document.body.appendChild(btn);
    panel = el('div', 'twv-panel'); document.body.appendChild(panel);
    panel.appendChild(el('div', 'twv-h', 'Voice announcements'));
    stat = el('div', 'twv-stat'); panel.appendChild(stat);
    var row = function (label, node) { var r = el('label', 'twv-row'); r.appendChild(el('span', '', label)); r.appendChild(node); panel.appendChild(r); return node; };
    var chk = function (k) { var c = el('input'); c.type = 'checkbox'; c.checked = !!P[k]; c.onchange = function () { P[k] = c.checked; save(); render(); }; c.dataset.k = k; return c; };
    row('Sound on', (function () { var c = chk('mute'); c.checked = !P.mute; c.onchange = function () { P.mute = !c.checked; save(); render(); if (!P.mute) unlock(); }; return c; })());
    var vol = el('input'); vol.type = 'range'; vol.min = 0; vol.max = 100; vol.value = Math.round(P.vol * 100); vol.oninput = function () { P.vol = vol.value / 100; if (gain) gain.gain.value = P.vol; save(); }; row('Volume', vol);
    row('Fills', chk('fill')); row('Wins', chk('win')); row('Losses (softer)', chk('loss'));
    if (!IS_APP && 'Notification' in window) {
      var nb = el('button', 'twv-b', 'Allow notifications'); nb.type = 'button'; nb.dataset.role = 'notif';
      nb.onclick = function () { Notification.requestPermission().then(function () { render(); }); }; panel.appendChild(nb);
    }
    var t = el('div', 'twv-tests'); [['fill', 'Test fill'], ['win', 'Test win'], ['loss', 'Test loss']].forEach(function (a) {
      var b = el('button', 'twv-b', a[1]); b.type = 'button'; b.onclick = function () { unlock(); fetch(BASE + '/test', { method: 'POST', credentials: IS_APP ? 'omit' : 'same-origin', headers: Object.assign({ 'Content-Type': 'application/json' }, HDR), body: JSON.stringify({ kind: a[0] }) }).catch(function () {}); }; t.appendChild(b);
    }); panel.appendChild(t);
    render();
  }
  function render() {
    if (!btn) return;
    var on = soundOn() && !P.mute;
    btn.textContent = P.mute ? '\uD83D\uDD07' : (on ? '\uD83D\uDD0A' : '\uD83D\uDD08'); btn.classList.toggle('off', !on);
    banner.style.display = (!IS_APP && !soundOn() && !P.mute) ? 'block' : 'none';
    var s = !online ? 'Voice service offline' + (lastErr ? ' (' + lastErr + ')' : '') : (P.mute ? 'Muted' : (soundOn() ? 'Listening for fills and wins' : 'Tap anywhere to enable sound'));
    stat.textContent = s; stat.className = 'twv-stat ' + (online ? 'ok' : 'bad');
    var nb = panel.querySelector('[data-role=notif]'); if (nb) nb.textContent = Notification.permission === 'granted' ? 'Notifications allowed \u2713' : (Notification.permission === 'denied' ? 'Notifications blocked in browser settings' : 'Allow notifications');
  }
  function init() { build(); poll(); if (window.speechSynthesis) try { speechSynthesis.getVoices(); } catch (_) {} }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
