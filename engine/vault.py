#!/usr/bin/env python3
"""Tickwise Vault: Polymarket CLOB API credentials (key / secret / passphrase).
NEVER prints, logs or returns secret values. Output is masked status JSON only.
  vault.py status            -> masked status of the creds the engine uses now
  vault.py verify            -> read-only CLOB auth check of the current creds
  vault.py save   (stdin)    -> {"text": "<file contents>"} and/or {"key","secret","passphrase"}:
                                parse forgivingly, verify against the CLOB (read-only), back up the old file
                                (DPAPI-encrypted), write the new values into live/poly_clob.txt (restricted ACL)
                                plus a DPAPI-encrypted vault copy. The running engine keeps its current creds
                                until its next restart (outside the 15-80 s entry zone)."""
import os, sys, json, re, time, subprocess, ctypes, base64
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import live_creds
CRED = live_creds.DEFAULT_FILE
LIVE = os.path.dirname(CRED)
STATUS = os.path.join(LIVE, 'vault_status.json')
BACKUPS = os.path.join(LIVE, 'backups')

def out(o): print(json.dumps(o)); sys.exit(0)
def m4(v): return ('••••' + v[-4:]) if v and len(v) >= 8 else ('set' if v else 'missing')

# ---- DPAPI (LocalMachine scope so the SYSTEM engine/service and the admin can both decrypt) ----
class BLOB(ctypes.Structure): _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_char))]
def dpapi_protect(data: bytes) -> bytes:
    if os.name != 'nt': raise RuntimeError('DPAPI needs Windows')
    i = BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char))); o = BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(i), 'tickwise-vault', None, None, None, 0x4, ctypes.byref(o)): raise ctypes.WinError()
    try: return ctypes.string_at(o.pbData, o.cbData)
    finally: ctypes.windll.kernel32.LocalFree(o.pbData)

def restrict(path):
    if os.name == 'nt':
        me = os.environ.get('USERDOMAIN', '') + '\\' + os.environ.get('USERNAME', '') if os.environ.get('USERNAME') else None
        subprocess.run(['icacls', path, '/inheritance:r', '/grant:r', '*S-1-5-18:F', '*S-1-5-32-544:F'] + ([f'{me}:F'] if me else []), capture_output=True)
    else: os.chmod(path, 0o600)

# ---- forgiving parser ----
ALIASES = {
    'private_key': ['privatekey', 'private_key', 'walletprivatekey', 'walletkey', 'pk', 'polyprivatekey'],
    'funder': ['funder', 'funderaddress', 'walletaddress', 'wallet', 'address', 'proxyaddress', 'proxywallet', 'depositaddress'],
    'key': ['apikey', 'api_key', 'key', 'clobapikey', 'polyapikey', 'polymarketapikey', 'apikeyid', 'id'],
    'secret': ['secret', 'apisecret', 'api_secret', 'clobsecret', 'clobapisecret', 'polyapisecret', 'polymarketapisecret', 'apisecretkey'],
    'passphrase': ['passphrase', 'apipassphrase', 'api_passphrase', 'clobpassphrase', 'clobapipassphrase', 'polyapipassphrase', 'polymarketapipassphrase', 'pass', 'phrase'],
}
def norm_label(s): return re.sub(r'[^a-z]', '', s.lower().replace('poly_', '').replace('polymarket_', ''))
def which(label):
    n = norm_label(label)
    if 'private' in n and 'key' in n: return 'private_key'
    for f, al in ALIASES.items():
        if n in {re.sub(r'[^a-z]', '', a) for a in al}: return f
    if 'passphrase' in n: return 'passphrase'
    if 'secret' in n: return 'secret'
    if n.endswith('key') and 'private' not in n: return 'key'
    return None
def clean(v): return str(v).strip().strip(',;').strip().strip('"\'`').strip()
def parse_text(t):
    r = {}
    t = (t or '').replace('\ufeff', '').strip()
    if not t: return r
    try:  # JSON (any nesting)
        j = json.loads(t)
        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if isinstance(v, (dict, list)): walk(v)
                    else:
                        f = which(str(k))
                        if f and v not in (None, '') and f not in r: r[f] = clean(v)
            elif isinstance(o, list):
                for x in o: walk(x)
        walk(j)
        if r: return r
    except Exception: pass
    for line in t.splitlines():
        line = line.strip().lstrip('-*•').strip()
        if not line or line.startswith('#'): continue
        line = re.sub(r'^(export|set)\s+', '', line, flags=re.I)
        mm = re.match(r'^["\']?([A-Za-z_ .-]{2,40}?)["\']?\s*(?:=|:|=>|\t)\s*(.+)$', line)
        if not mm: continue
        f = which(mm.group(1))
        if f and f not in r and clean(mm.group(2)): r[f] = clean(mm.group(2))
    # unlabeled values anywhere in the text: recognise by shape
    for tok in re.findall(r'[A-Za-z0-9_\-]{32,}', t):
        tok = clean(tok); f = shape(tok)
        if f and f not in r: r[f] = tok
    return r

def shape(v):
    v = clean(v)
    if re.fullmatch(r'0x[0-9a-fA-F]{40}', v): return 'funder'
    if re.fullmatch(r'(0x)?[0-9a-fA-F]{64}', v): return 'private_key'
    if re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', v): return 'key'
    return None

def from_field(f, v):
    """Forgiving read of one pasted field: a bare value, a 'Label: value' line, or a whole export file.
    Returns a dict of every credential found in it."""
    v = str(v or '').replace('\ufeff', '').strip()
    if not v: return {}
    found = parse_text(v)
    one_line = '\n' not in v and not v.lstrip().startswith('{')
    if one_line:
        mm = re.match(r'^\s*["\']?([A-Za-z_ .-]{2,40}?)["\']?\s*(?:=|:|=>|\t)\s*(.+)$', v)
        if mm and which(mm.group(1)): return {which(mm.group(1)): clean(mm.group(2))}
        bare = clean(v); s = shape(bare)
        if s in ('private_key', 'funder', 'key') and s != f and f in ('private_key', 'funder', 'key'): return {s: bare}  # pasted into the wrong box
        return {f: bare}
    return found

def plausible(c):
    errs = []
    k, s, p = c.get('key', ''), c.get('secret', ''), c.get('passphrase', '')
    pk, fu = c.get('private_key', ''), c.get('funder', '')
    if pk and not re.fullmatch(r'(0x)?[0-9a-fA-F]{64}', pk): errs.append('wallet private key should be 64 hex characters (optionally starting 0x)')
    if fu and not re.fullmatch(r'0x[0-9a-fA-F]{40}', fu): errs.append('wallet address should look like 0x followed by 40 hex characters')
    if not (k or s or p): return errs
    if not re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', k): errs.append('API key should look like a UUID (xxxxxxxx-xxxx-...)')
    if len(s) < 16 or re.search(r'\s', s): errs.append('secret looks too short or has spaces')
    if len(p) < 8 or re.search(r'\s', p): errs.append('passphrase looks too short or has spaces')
    return errs

def verify(c, key=None, secret=None, pp=None):
    """Read-only L2-authenticated CLOB call. Returns (ok, message)."""
    try:
        from py_clob_client_v2 import ClobClient
        from py_clob_client_v2.clob_types import ApiCreds
        cl = ClobClient(host=c['HOST'], chain_id=int(c['CHAIN_ID']), key=c['PRIVATE_KEY'], signature_type=int(float(c['SIGNATURE_TYPE'])), funder=c.get('FUNDER') or None)
        if key: cl.set_api_creds(ApiCreds(key, secret, pp)); how = 'provided'
        else: _, how = live_creds.make_client(c); cl = _
        cl.get_api_keys()  # read-only, requires valid L2 (key/secret/passphrase) auth
        return True, how
    except Exception as e:
        return False, type(e).__name__  # SDK messages can echo request data; keep only the type

def read_status():
    try: return json.load(open(STATUS))
    except Exception: return {}
def write_status(d):
    os.makedirs(LIVE, exist_ok=True)
    tmp = STATUS + '.tmp'; json.dump(d, open(tmp, 'w')); os.replace(tmp, STATUS); restrict(STATUS)

def status():
    c = live_creds.load(); st = read_status()
    k = c.get('API_KEY', '')
    return dict(ok=True, file=bool(c.get('_file')), key=m4(k), wallet_key='set' if c.get('PRIVATE_KEY') else 'missing', wallet=live_creds.mask(c.get('FUNDER')), secret='set' if c.get('API_SECRET') else 'missing', passphrase='set' if c.get('API_PASSPHRASE') else 'missing',
                mode='provided' if (k and c.get('API_SECRET') and c.get('API_PASSPHRASE')) else 'derived from wallet key',
                verified_ok=st.get('verified_ok'), verified_at=st.get('verified_at'), saved_at=st.get('saved_at'), saved_key=st.get('saved_key'),
                pending_restart=bool(st.get('saved_at') and st.get('saved_at', 0) > st.get('engine_start_seen', 0)),
                backups=len([f for f in os.listdir(BACKUPS)]) if os.path.isdir(BACKUPS) else 0, dpapi=os.path.exists(os.path.join(LIVE, 'vault.dpapi')))

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    if cmd == 'status': out(status())
    if cmd == 'verify':
        c = live_creds.load(); ok, how = verify(c); st = read_status(); st.update(verified_ok=ok, verified_at=time.time(), verified_how=how if ok else None); write_status(st)
        s = status(); s.update(ok=ok, message=('Current credentials verified OK (' + how + ')') if ok else 'CLOB rejected the current credentials'); out(s)
    if cmd == 'save':
        try: req = json.loads(sys.stdin.read() or '{}')
        except Exception: out(dict(ok=False, message='bad request'))
        got = parse_text(req.get('text', ''))
        for f in ('private_key', 'funder', 'key', 'secret', 'passphrase'):
            for k2, v2 in from_field(f, req.get(f)).items():
                if v2: got[k2] = v2
        if got.get('private_key') and not got['private_key'].startswith('0x') and re.fullmatch(r'[0-9a-fA-F]{64}', got['private_key']): got['private_key'] = '0x' + got['private_key']
        c = live_creds.load()
        if got.get('private_key'): c['PRIVATE_KEY'] = got['private_key']
        if got.get('funder'): c['FUNDER'] = got['funder']
        api_given = [f for f in ('key', 'secret', 'passphrase') if got.get(f)]
        missing = [f for f in ('key', 'secret', 'passphrase') if not got.get(f)] if api_given else []
        if not c.get('PRIVATE_KEY'): missing.insert(0, 'wallet private key')
        if not c.get('FUNDER'): missing.insert(1 if 'wallet private key' in missing else 0, 'wallet address')
        if missing: out(dict(ok=False, message='Missing: ' + ', '.join(missing), found=[f for f in got]))
        errs = plausible(got)
        if errs: out(dict(ok=False, message='; '.join(errs)))
        ok, how = verify(c, got.get('key'), got.get('secret'), got.get('passphrase'))
        if not ok: out(dict(ok=False, message='CLOB rejected these credentials (' + how + '). Nothing was changed; current credentials stay in use.'))
        os.makedirs(BACKUPS, exist_ok=True); restrict(BACKUPS)
        ts = time.strftime('%Y%m%d_%H%M%S')
        old = open(CRED, 'rb').read() if os.path.exists(CRED) else b''
        if old:
            try: enc = dpapi_protect(old)
            except Exception: out(dict(ok=False, message='Could not encrypt a backup of the current credentials (DPAPI). Nothing was changed.'))
            bp = os.path.join(BACKUPS, f'poly_clob.{ts}.dpapi'); open(bp, 'wb').write(enc); restrict(bp)
        lines = old.decode('utf-8-sig').splitlines() if old else []
        want = {}
        if got.get('private_key'): want['PRIVATE_KEY'] = got['private_key']
        if got.get('funder'): want['FUNDER'] = got['funder']
        if api_given: want.update({'API_KEY': got['key'], 'API_SECRET': got['secret'], 'API_PASSPHRASE': got['passphrase']})
        done = set(); new = []
        for ln in lines:
            k = ln.split('=', 1)[0].strip().upper() if '=' in ln and not ln.lstrip().startswith('#') else None
            if k in want: new.append(f'{k}={want[k]}'); done.add(k)
            else: new.append(ln)
        for k, v in want.items():
            if k not in done: new.append(f'{k}={v}')
        os.makedirs(LIVE, exist_ok=True)
        tmp = CRED + '.new'; open(tmp, 'w', encoding='utf-8', newline='\n').write('\n'.join(new) + '\n'); restrict(tmp); os.replace(tmp, CRED); restrict(CRED)
        try: vp = os.path.join(LIVE, 'vault.dpapi'); open(vp, 'wb').write(dpapi_protect(json.dumps(want).encode())); restrict(vp)
        except Exception: pass
        st = read_status(); st.update(saved_at=time.time(), saved_key=m4(got.get('key') or c.get('API_KEY', '')), verified_ok=True, verified_at=time.time(), verified_how=how); write_status(st)
        s = status(); s.update(ok=True, message=f"Saved and verified ({how}). Old file backed up. The engine switches to them on its next restart (outside the 15-80 s zone)."); out(s)
    if cmd == 'selftest':  # parser tests with fake values
        samples = ['{"apiKey":"11111111-2222-3333-4444-555555555555","secret":"c2VjcmV0c2VjcmV0c2VjcmV0","passphrase":"abcdefghijkl"}',
                   'API Key: 11111111-2222-3333-4444-555555555555\nSecret: "c2VjcmV0c2VjcmV0c2VjcmV0"\nPassphrase:  abcdefghijkl ',
                   'POLY_API_KEY=11111111-2222-3333-4444-555555555555\nexport POLY_API_SECRET=\'c2VjcmV0c2VjcmV0c2VjcmV0\'\nPOLY_API_PASSPHRASE=abcdefghijkl',
                   '{"creds":{"key":"11111111-2222-3333-4444-555555555555","secret":"c2VjcmV0c2VjcmV0c2VjcmV0","passphrase":"abcdefghijkl"}}']
        fpk = '0x' + '1' * 64; fad = '0x' + '2' * 40
        extra = [from_field('private_key', 'Private Key: ' + fpk) == {'private_key': fpk},
                 from_field('private_key', fpk[2:]) == {'private_key': fpk[2:]},
                 from_field('funder', 'Wallet address = ' + fad) == {'funder': fad},
                 from_field('key', fad) == {'funder': fad},
                 len(from_field('key', 'PRIVATE_KEY=' + fpk + '\nFUNDER=' + fad + '\n' + samples[2])) == 5]
        out(dict(ok=all(len(parse_text(s)) == 3 and not plausible(parse_text(s)) for s in samples) and all(extra), n=[len(parse_text(s)) for s in samples], extra=extra))
    out(dict(ok=False, message='unknown command'))
if __name__ == '__main__': main()
