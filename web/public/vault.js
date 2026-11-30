/* Vault screen: masked status only; secrets leave this page once (on save) and are cleared immediately. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('v-vault') || !window.tw || !tw.vaultStatus) return;
  let fileText = '';
  const ago = t => { if (!t) return 'never'; const d = new Date(t * 1000); return d.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); };
  function render(s) {
    if (!s) return;
    if (s.ok === false && !s.key) { $('vStat').textContent = s.message || 'Vault unavailable'; return; }
    const b = $('vBadge');
    b.textContent = s.verified_ok === true ? 'VERIFIED' : s.verified_ok === false ? 'FAILED' : 'UNCHECKED';
    b.className = 'pill ' + (s.verified_ok === true ? 'RUNNING' : s.verified_ok === false ? 'DOWN' : '');
    const v = s.verified_ok === true ? `<span class="ok">verified OK</span> at ${ago(s.verified_at)}` : s.verified_ok === false ? `<span class="bad">failed check</span> at ${ago(s.verified_at)}` : 'not checked yet';
    $('vStat').innerHTML = `Wallet key <b>${esc(s.wallet_key || 'missing')}</b> · wallet <b>${esc(s.wallet || 'auto')}</b><br>API key <b>${esc(s.key || 'missing')}</b> · secret <b>${esc(s.secret || '-')}</b> · passphrase <b>${esc(s.passphrase || '-')}</b><br>` +
      `Mode: ${esc(s.mode || '-')} · ${v}<br>` +
      (s.saved_at ? `Last replaced: ${ago(s.saved_at)} (${esc(s.saved_key || '')})${s.pending_restart ? ' · <span class="ok">takes effect on next engine restart</span>' : ''}<br>` : '') +
      `Encrypted backups: <b>${s.backups || 0}</b>${s.dpapi ? ' · DPAPI vault copy present' : ''}`;
  }
  function esc(x) { return String(x).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
  function msg(t, ok) { const m = $('vMsg'); m.textContent = t || ''; m.className = 'msg' + (ok ? ' ok' : ''); }
  function clear() { fileText = ''; ['vPk', 'vKey', 'vSecret', 'vPass'].forEach(i => $(i).value = ''); $('vFile').value = ''; if ($('vDetect')) $('vDetect').textContent = ''; $('vFileName').textContent = 'JSON, .txt or .env - labels like "API Key:", apiKey=, quotes are all fine'; }
  let detT = null;
  function payload() { return { text: fileText, private_key: $('vPk').value, key: $('vKey').value, secret: $('vSecret').value, passphrase: $('vPass').value }; }
  function detect() {
    clearTimeout(detT);
    detT = setTimeout(async () => {
      const p = payload(); const d = $('vDetect'); if (!d) return;
      if (!p.text && !p.private_key && !p.key && !p.secret && !p.passphrase) { d.textContent = ''; return; }
      try { const r = tw.vaultDetect ? await tw.vaultDetect(p) : null; if (r) { d.textContent = r.message + (r.problems && r.problems.length ? ' - check: ' + r.problems.join('; ') : ''); d.className = 'msg' + (r.ok ? ' ok' : ''); } } catch (_) {}
    }, 350);
  }
  ['vPk', 'vKey', 'vSecret', 'vPass'].forEach(i => $(i) && $(i).addEventListener('input', detect));
  async function refresh() { try { const s = await tw.vaultStatus(); render(s); renderUs(s && s.us); } catch (_) {} }
  // ---- Polymarket US key (API key ID + secret key)
  let usText = '';
  function usMsg(t, ok) { const m = $('vUsMsg'); if (m) { m.textContent = t || ''; m.className = 'msg' + (ok ? ' ok' : ''); } }
  function renderUs(u) {
    if (!u || !$('vUsStat')) return;
    const b = $('vUsBadge'); b.textContent = u.verified_ok === true ? 'VERIFIED' : u.verified_ok === false ? 'FAILED' : (u.file ? 'UNCHECKED' : 'NOT SET'); b.className = 'pill ' + (u.verified_ok === true ? 'RUNNING' : u.verified_ok === false ? 'DOWN' : '');
    $('vUsStat').innerHTML = `Key ID <b>${esc(u.key_id || 'missing')}</b> · secret <b>${esc(u.secret || 'missing')}</b>` + (u.verified_at ? ` · checked ${ago(u.verified_at)}` : '') + (u.saved_at ? `<br>Last replaced: ${ago(u.saved_at)} · takes effect on next engine restart` : '');
  }
  function usPayload() { return { text: usText, key_id: $('vUsId').value, secret_key: $('vUsSecret').value }; }
  function usClear() { usText = ''; $('vUsId').value = ''; $('vUsSecret').value = ''; $('vUsFile').value = ''; $('vUsDetect').textContent = ''; $('vUsFileName').textContent = 'Any .txt / .json / .env - labels optional'; }
  let usT = null;
  function usDetect() {
    clearTimeout(usT);
    usT = setTimeout(async () => {
      const p = usPayload(), d = $('vUsDetect'); if (!p.text && !p.key_id && !p.secret_key) { d.textContent = ''; return; }
      try { const r = await tw.vaultUsDetect(p); if (r) { d.textContent = r.message + (r.problems && r.problems.length ? ' - check: ' + r.problems.join('; ') : ''); d.className = 'msg' + (r.ok ? ' ok' : ''); } } catch (_) {}
    }, 350);
  }
  if ($('vUsCard') && tw.vaultUsSave) {
    ['vUsId', 'vUsSecret'].forEach(i => $(i).addEventListener('input', usDetect));
    $('vUsFile').addEventListener('change', e => {
      const f = e.target.files && e.target.files[0]; if (!f) return;
      if (f.size > 20000) { usMsg('That file is too big to be a key file.'); return; }
      const r = new FileReader(); r.onload = () => { usText = String(r.result || ''); $('vUsFileName').textContent = 'Loaded: ' + f.name + ' (not saved yet)'; usMsg(''); usDetect(); }; r.readAsText(f);
    });
    $('vUsClear').onclick = () => { usClear(); usMsg(''); };
    $('vUsVerify').onclick = async () => { const b = $('vUsVerify'); b.disabled = true; usMsg('Checking with Polymarket US…', true); try { const r = await tw.vaultUsVerify(); renderUs(r && r.us); usMsg(r && r.message, r && r.ok); } finally { b.disabled = false; } };
    $('vUsSave').onclick = async () => {
      const p = usPayload(); if (!p.text && !p.key_id && !p.secret_key) { usMsg('Paste the API key ID and secret key (or choose a file) first.'); return; }
      const b = $('vUsSave'); b.disabled = true; usMsg('Verifying with Polymarket US (read-only)…', true);
      try { const r = await tw.vaultUsSave(p); if (r && r.ok) { usClear(); renderUs(r.us); } usMsg(r && r.message, r && r.ok); }
      catch (_) { usMsg('Save failed. Nothing changed.'); }
      finally { b.disabled = false; p.text = p.key_id = p.secret_key = ''; }
    };
  } else if ($('vUsCard')) $('vUsCard').style.display = 'none';
  $('vFile').addEventListener('change', e => {
    const f = e.target.files && e.target.files[0]; if (!f) return;
    if (f.size > 20000) { msg('That file is too big to be a credentials file.'); return; }
    const r = new FileReader(); r.onload = () => { fileText = String(r.result || ''); $('vFileName').textContent = 'Loaded: ' + f.name + ' (not saved yet)'; msg(''); detect(); }; r.readAsText(f);
  });
  $('vClear').onclick = () => { clear(); msg(''); };
  $('vVerify').onclick = async () => { const b = $('vVerify'); b.disabled = true; msg('Checking with Polymarket…', true); try { const r = await tw.vaultVerify(); render(r); msg(r && r.message, r && r.ok); } finally { b.disabled = false; } };
  $('vSave').onclick = async () => {
    const p = { text: fileText, private_key: $('vPk').value, key: $('vKey').value, secret: $('vSecret').value, passphrase: $('vPass').value };
    if (!p.text && !p.private_key && !p.key && !p.secret && !p.passphrase) { msg('Pick a file or paste your private key (and optional API key / secret / passphrase) first.'); return; }
    const b = $('vSave'); b.disabled = true; msg('Verifying with Polymarket (read-only)…', true);
    try { const r = await tw.vaultSave(p); if (r && r.ok) { clear(); render(r); } msg(r && r.message, r && r.ok); }
    catch (_) { msg('Save failed. Nothing changed.'); }
    finally { b.disabled = false; p.text = p.private_key = p.key = p.secret = p.passphrase = ''; }
  };
  document.querySelectorAll('#mainnav button[data-t="vault"]').forEach(b => b.addEventListener('click', refresh));
  refresh();
})();
