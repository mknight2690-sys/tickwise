const f = document.getElementById('f'), c = document.getElementById('c'), m = document.getElementById('m'), b = document.getElementById('b');
f.addEventListener('submit', async e => {
  e.preventDefault(); b.disabled = true; m.textContent = '';
  try {
    const r = await fetch('/api/login', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-TW': '1' }, body: JSON.stringify({ code: c.value.trim() }) });
    const j = await r.json().catch(() => ({}));
    if (r.ok) { location.href = '/'; return; }
    m.textContent = j.error === 'locked' ? `Too many tries. Locked for ${Math.ceil((j.retryInSec || 900) / 60)} min.` : `Wrong passcode${j.left > 0 ? ` - ${j.left} tries left` : ''}.`;
  } catch (_) { m.textContent = 'Network error.'; }
  b.disabled = false; c.value = ''; c.focus();
});
