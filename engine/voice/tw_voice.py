"""Tickwise Voice: announces fills / wins / losses from the live trades ledger.
Read-only watcher (never touches the engine). Renders lines to mp3 with edge-tts (free), caches them,
and serves events + audio on 127.0.0.1:18896. See VOICE_API.md."""
import asyncio, glob, hashlib, json, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HOME = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HOME, 'data'); CACHE = os.path.join(DATA, 'cache')
os.makedirs(CACHE, exist_ok=True)
def jload(p, d):
    try:
        with open(p, 'r', encoding='utf-8-sig') as f: return json.load(f)
    except Exception: return d
CFG = jload(os.path.join(HOME, 'config.json'), None) or jload(os.path.join(HOME, 'config.example.json'), {})
TRADER = CFG.get('traderDir') or os.path.dirname(HOME)  # default: the engine folder this voice/ folder sits in
PORT = int(CFG.get('port', 18896))
VOICE = CFG.get('voice', 'en-US-AvaMultilingualNeural')
STYLE = CFG.get('styles', {})
LOGF = os.path.join(DATA, 'voice.log')
def log(*a):
    try:
        with open(LOGF, 'a', encoding='utf-8') as f: f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + ' '.join(str(x) for x in a) + '\n')
        if os.path.getsize(LOGF) > 2_000_000: os.replace(LOGF, LOGF + '.1')
    except Exception: pass

NAMES = {'btc': 'Bitcoin', 'eth': 'Ethereum', 'sol': 'Solana', 'xrp': 'X R P', 'doge': 'Doge', 'bnb': 'B N B', 'hype': 'Hype'}
def money(x):
    x = abs(x); d = int(x); c = int(round((x - d) * 100))
    if c == 100: d += 1; c = 0
    if d == 0: return f'{c} cents'
    if c == 0: return f'{d} dollar{"" if d == 1 else "s"}'
    return f'{d} dollar{"" if d == 1 else "s"} {c}' if c >= 10 else f'{d} dollar{"" if d == 1 else "s"} and {c} cents'
def shares_txt(s):
    return f'{int(round(s))} share{"" if int(round(s)) == 1 else "s"}'
def cents_txt(p):
    c = p * 100; r = round(c)
    return f'{r} cent{"" if r == 1 else "s"}' if abs(c - r) < 0.25 else f'{c:.1f} cents'.replace('.', ' point ')
def describe(r):
    t = r.get('type'); a = str(r.get('asset', '')).lower(); A = NAMES.get(a, a.upper()); side = r.get('side', '')
    if t == 'open':
        sh = float(r.get('shares') or 0); avg = float(r.get('avg') or 0)
        return dict(kind='fill', asset=a.upper(), side=side, shares=round(sh, 2), avg=round(avg, 4), cost=round(float(r.get('cost') or 0) + float(r.get('fee') or 0), 2), tau=r.get('tau'), text=f'Filled. {A} {side}, {shares_txt(sh)} at {cents_txt(avg)}.',
                    title=f'Filled: {a.upper()} {side}', body=f'{sh:.0f} sh @ {avg*100:.0f}c, cost ${float(r.get("cost") or 0)+float(r.get("fee") or 0):.2f}')
    if t == 'settle':
        pnl = float(r.get('pnl') or 0)
        if r.get('win'):
            return dict(kind='win', asset=a.upper(), side=side, shares=round(float(r.get('shares') or 0), 2), avg=round(float(r.get('avg') or 0), 4), pnl=round(pnl, 2), roi=r.get('roi'), text=f'Winner! {A} {side}, plus {money(pnl)}.', title=f'WIN: {a.upper()} {side}', body=f'+${pnl:.2f}')
        return dict(kind='loss', asset=a.upper(), side=side, shares=round(float(r.get('shares') or 0), 2), avg=round(float(r.get('avg') or 0), 4), pnl=round(pnl, 2), roi=r.get('roi'), text=f'Loss. {A} {side}, minus {money(pnl)}.', title=f'Loss: {a.upper()} {side}', body=f'-${abs(pnl):.2f}')
    return None

# ---------------- state ----------------
LOCK = threading.Lock()
EVENTS = jload(os.path.join(DATA, 'events.json'), [])
SEQ = max([e['seq'] for e in EVENTS], default=0)
STATE_F = os.path.join(DATA, 'state.json')
ST = jload(STATE_F, None); FIRST = ST is None
SEEN = set((ST or {}).get('seen', []))
OFFS = {}
def save_state():
    try:
        s = list(SEEN)[-6000:]
        with open(STATE_F + '.tmp', 'w') as f: json.dump({'seen': s}, f)
        os.replace(STATE_F + '.tmp', STATE_F)
        with open(os.path.join(DATA, 'events.json.tmp'), 'w') as f: json.dump(EVENTS[-60:], f)
        os.replace(os.path.join(DATA, 'events.json.tmp'), os.path.join(DATA, 'events.json'))
    except Exception as e: log('save err', e)

async def _tts(text, voice, rate, pitch, out):
    import edge_tts
    await asyncio.wait_for(edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save(out), timeout=15)
PEND = {}   # key -> threading.Event while an mp3 is being rendered
def tts_key(text, kind):
    st = STYLE.get(kind, {}); rate = st.get('rate', CFG.get('rate', '-10%')); pitch = st.get('pitch', CFG.get('pitch', '-3Hz')); voice = st.get('voice', VOICE)
    return hashlib.sha1(f'{voice}|{rate}|{pitch}|{text}'.encode()).hexdigest()[:20], voice, rate, pitch
def render(key, voice, rate, pitch, text):
    out = os.path.join(CACHE, key + '.mp3')
    try:
        if os.path.exists(out) and os.path.getsize(out) > 500: return True
        for i in range(3):
            try:
                asyncio.run(_tts(text, voice, rate, pitch, out + '.part'))
                if os.path.getsize(out + '.part') > 500: os.replace(out + '.part', out); return True
            except Exception as e: log('tts err', i, repr(e)[:200])
        return False
    finally:
        ev = PEND.pop(key, None)
        if ev: ev.set()

def publish(ev, row):
    global SEQ
    key, voice, rate, pitch = tts_key(ev['text'], ev['kind']); ev['audio'] = key
    if not os.path.exists(os.path.join(CACHE, key + '.mp3')):
        PEND[key] = threading.Event()
        threading.Thread(target=render, args=(key, voice, rate, pitch, ev['text']), daemon=True).start()   # event goes out now; /audio waits for the mp3
    with LOCK:
        SEQ += 1; ev['seq'] = SEQ; ev['ts'] = row.get('ts') or time.time(); ev['now'] = time.time(); EVENTS.append(ev)
        del EVENTS[:-60]
    log('event', ev['seq'], ev['kind'], ev['text'])

def rows_of(path):
    """yield new complete rows since the last offset (re-read fully if file shrank)"""
    try: size = os.path.getsize(path)
    except Exception: return []
    off = OFFS.get(path, 0)
    if size < off: off = 0
    if size == off: return []
    try:
        with open(path, 'rb') as f:
            f.seek(off); b = f.read()
    except Exception as e: log('read err', e); return []
    n = b.rfind(b'\n')
    if n < 0: return []
    OFFS[path] = off + n + 1
    out = []
    for ln in b[:n].decode('utf-8', 'replace').split('\n'):
        ln = ln.strip()
        if ln:
            try: out.append(json.loads(ln))
            except Exception: pass
    return out

def watch():
    global FIRST
    while True:
        try:
            for p in glob.glob(os.path.join(TRADER, 'live_ledgers', '*', 'trades.jsonl')):
                for r in rows_of(p):
                    if r.get('type') not in ('open', 'settle'): continue
                    key = f"{r.get('type')}:{r.get('pid') or r.get('cid') or ''}:{r.get('ts') or ''}"
                    if key in SEEN: continue
                    SEEN.add(key)
                    if FIRST: continue            # first ever run: seed with history, announce nothing old
                    if time.time() - float(r.get('ts') or 0) > 600: continue   # never announce stale rows
                    ev = describe(r)
                    if ev and CFG.get('announce', {}).get(ev['kind'], True): publish(ev, r)
            if FIRST: FIRST = False
            save_state()
        except Exception as e: log('watch err', repr(e)[:300])
        time.sleep(0.5)

# ---------------- http ----------------
def prefs_get(): return jload(os.path.join(DATA, 'prefs.json'), {})
class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass
    def _cors(self):
        o = self.headers.get('Origin')
        if o in ('null', 'file://'): self.send_header('Access-Control-Allow-Origin', o); self.send_header('Vary', 'Origin')
    def _send(self, code, body, ctype='application/json', extra=None):
        if not isinstance(body, (bytes, bytearray)): body = json.dumps(body).encode()
        self.send_response(code); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store'); self._cors()
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.send_header('Access-Control-Allow-Headers', 'content-type,x-tw'); self.send_header('Access-Control-Allow-Methods', 'GET,POST'); self.send_header('Content-Length', '0'); self.end_headers()
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == '/health': return self._send(200, {'ok': True, 'voice': VOICE, 'seq': SEQ, 'events': len(EVENTS), 'first_run_seeded': True})
        if u.path == '/events':
            since = int(q.get('since', ['-1'])[0])
            with LOCK:
                evs = [] if since < 0 else [e for e in EVENTS if e['seq'] > since]
                return self._send(200, {'seq': SEQ, 'voice': VOICE, 'events': evs, 'now': time.time()})
        m = re.match(r'^/audio/([0-9a-f]{20})\.mp3$', u.path)
        if m:
            p = os.path.join(CACHE, m.group(1) + '.mp3')
            w = PEND.get(m.group(1))
            if w: w.wait(20)
            if not os.path.exists(p): return self._send(404, {'error': 'no audio'})
            with open(p, 'rb') as f: d = f.read()
            return self._send(200, d, 'audio/mpeg', {'Cache-Control': 'private, max-age=86400'})
        self._send(404, {'error': 'not found'})
    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get('Content-Length') or 0); b = self.rfile.read(min(n, 10000)) if n else b''
        if u.path == '/alert':   # Rakazo self-check alerts (localhost only; the web proxy does not expose this route)
            try: j = json.loads(b or b'{}')
            except Exception: j = {}
            title = str(j.get('title') or 'Rakazo alert')[:80]; body = str(j.get('body') or '')[:200]; text = str(j.get('text') or (title + '. ' + body))[:240]
            ev = dict(kind='alert', title=title, body=body, text=text, source='rakazo'); publish(ev, {'ts': time.time()}); save_state()
            return self._send(200, {'ok': True, 'seq': SEQ})
        if u.path == '/test':   # fake events (not from the ledger) so Dad can check sound + toast + notification
            try: kind = (json.loads(b or b'{}').get('kind') or 'win')
            except Exception: kind = 'win'
            rows = {'fill': {'type': 'open', 'asset': 'eth', 'side': 'Up', 'shares': 94, 'avg': 0.15, 'cost': 14.1, 'fee': 0.1},
                    'win': {'type': 'settle', 'asset': 'xrp', 'side': 'Up', 'win': True, 'pnl': 18.40},
                    'loss': {'type': 'settle', 'asset': 'btc', 'side': 'Down', 'win': False, 'pnl': -6.20}}
            r = rows.get(kind, rows['win']); ev = describe(r); ev['test'] = True; publish(ev, {'ts': time.time()}); save_state()
            return self._send(200, {'ok': True, 'seq': SEQ})
        self._send(404, {'error': 'not found'})

def main():
    log('start', VOICE, 'trader', TRADER, 'first_run', FIRST)
    threading.Thread(target=watch, daemon=True).start()
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H); srv.daemon_threads = True
    srv.serve_forever()
if __name__ == '__main__':
    main()
