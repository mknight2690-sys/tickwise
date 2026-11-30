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

# ---- macOS / Linux: AES-256-GCM, key kept in the login Keychain (fallback: 0600 key file in the app data folder) ----
KC_SVC, KC_ACC = 'Tickwise-vault', 'tickwise'
def _keyfile(): return os.path.join(os.path.expanduser('~'), 'Library', 'Application Support', 'Tickwise', 'vault.key') if sys.platform == 'darwin' else os.path.join(os.path.expanduser('~'), '.config', 'tickwise', 'vault.key')
def _vault_key():
    if sys.platform == 'darwin':
        try:
            r = subprocess.run(['security', 'find-generic-password', '-s', KC_SVC, '-a', KC_ACC, '-w'], capture_output=True, text=True, timeout=20)
            if r.returncode == 0 and re.fullmatch(r'[0-9a-f]{64}', r.stdout.strip()): return bytes.fromhex(r.stdout.strip()), 'keychain'
            k = os.urandom(32)
            r = subprocess.run(['security', 'add-generic-password', '-U', '-s', KC_SVC, '-a', KC_ACC, '-w', k.hex()], capture_output=True, text=True, timeout=20)
            if r.returncode == 0: return k, 'keychain'
        except Exception: pass
    kf = _keyfile()
    if os.path.exists(kf): return bytes.fromhex(open(kf).read().strip()), 'keyfile'
    os.makedirs(os.path.dirname(kf), exist_ok=True); k = os.urandom(32)
    fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f: f.write(k.hex())
    return k, 'keyfile'
def aes_protect(data: bytes) -> bytes:
    from Crypto.Cipher import AES
    k, _ = _vault_key(); n = os.urandom(12); c = AES.new(k, AES.MODE_GCM, nonce=n); ct, tag = c.encrypt_and_digest(data)
    return b'TWV1' + n + tag + ct
def aes_unprotect(blob: bytes) -> bytes:
    from Crypto.Cipher import AES
    assert blob[:4] == b'TWV1'; k, _ = _vault_key(); n, tag, ct = blob[4:16], blob[16:32], blob[32:]
    return AES.new(k, AES.MODE_GCM, nonce=n).decrypt_and_verify(ct, tag)
def protect(data: bytes):
    """Encrypt for at-rest backups: DPAPI on Windows ('.dpapi'), AES-GCM with a Keychain key elsewhere ('.enc')."""
    return (dpapi_protect(data), 'dpapi') if os.name == 'nt' else (aes_protect(data), 'enc')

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
UUID_RE = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
def shape(v, ctx=None):
    """Classify one unlabeled token. ctx = fields already found (labels/other tokens) to break the 64-hex tie."""
    v = clean(v); ctx = ctx or {}
    if re.fullmatch(UUID_RE, v): return 'key'
    if re.fullmatch(r'0x[0-9a-fA-F]{64}', v): return 'private_key'
    if re.fullmatch(r'0x[0-9a-fA-F]{40}', v): return 'funder'
    if re.fullmatch(r'[0-9a-fA-F]{64}', v):  # bare 64 hex: passphrase next to API key/secret, else a wallet key
        return 'passphrase' if ('key' in ctx or 'secret' in ctx or 'private_key' in ctx) else 'private_key'
    if re.fullmatch(r'[A-Za-z0-9_\-+/]{38,86}={1,2}', v) or (len(v) == 44 and re.fullmatch(r'[A-Za-z0-9_\-+/]{43}=', v)): return 'secret'
    if len(v) >= 24 and re.fullmatch(r'[A-Za-z0-9_\-]+', v) and not re.fullmatch(r'[0-9a-fA-F]+', v) and 'passphrase' not in ctx and ('key' in ctx or 'secret' in ctx): return 'passphrase'
    return None

LABEL_RE = r'^["\']?([A-Za-z_ .-]{2,40}?)["\']?\s*(?:=|:|=>|\t)\s*(.+)$'
def parse_text(t):
    """Forgiving: JSON (any nesting), KEY=VALUE / 'Label: value' lines, commas/semicolons, quotes, CRLF,
    or bare unlabeled values in any order. Labels win; unlabeled values are recognised by shape."""
    r = {}
    t = (t or '').replace('\ufeff', '').replace('\r', '\n').strip()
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
    unlabeled = []
    for line in t.split('\n'):
        for seg in re.split(r'[,;](?=\s*["\']?[A-Za-z_ .-]{2,40}["\']?\s*(?:=|:))|\s{2,}(?=[A-Za-z_ .-]{2,40}\s*[:=])', line):
            seg = seg.strip().lstrip('-*•{[').rstrip('}],;').strip()
            if not seg or seg.startswith('#'): continue
            seg = re.sub(r'^(export|set)\s+', '', seg, flags=re.I)
            mm = re.match(LABEL_RE, seg)
            f = which(mm.group(1)) if mm else None
            if not f: unlabeled.append(seg); continue
            v = clean(mm.group(2))
            if f not in r and v: r[f] = v
    # unlabeled values: strong shapes first (UUID, 0x keys, base64), then the 64-hex tie-break with that context
    taken = set(r.values())
    toks = [clean(x) for seg in unlabeled for x in re.split(r'[\s,;"\'`]+', seg) if len(clean(x)) >= 24]
    toks = [x for x in toks if x not in taken]
    for strong in (True, False):
        for tok in toks:
            if tok in taken: continue
            f = shape(tok, r)
            if not f or f in r: continue
            if strong and f not in ('key', 'private_key', 'funder', 'secret'): continue
            if strong and f == 'private_key' and not tok.startswith('0x'): continue
            r[f] = tok; taken.add(tok)
    return r

def from_field(f, v):
    """Forgiving read of one pasted box: a bare value, a 'Label: value' line, several values, or a whole export file.
    Returns every credential found in it (labels win, then shape, then the box it was pasted into)."""
    v = str(v or '').replace('\ufeff', '').strip()
    if not v: return {}
    bare = clean(v)
    if bare and not re.search(r'[\s,;:=]', bare):  # one bare token: the box it was pasted into decides ties
        if re.fullmatch(r'(0x)?[0-9a-fA-F]{64}', bare) and f in ('passphrase', 'private_key'):
            return {f: bare if f == 'passphrase' or bare.startswith('0x') else '0x' + bare}
        s = shape(bare, {'key': 1} if f == 'passphrase' else {})
        return {s or f: bare}
    return parse_text(v)

def masked(got):
    o = {}
    for k, v in got.items():
        o[k] = live_creds.mask(v) if k == 'funder' else m4(v)
    return o

def plausible(c):
    errs = []
    k, s, p = c.get('key', ''), c.get('secret', ''), c.get('passphrase', '')
    pk, fu = c.get('private_key', ''), c.get('funder', '')
    if pk and not re.fullmatch(r'(0x)?[0-9a-fA-F]{64}', pk): errs.append('wallet private key should be 64 hex characters (optionally starting 0x)')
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

def detect_wallet(pk, hint=None):
    """Find the Polymarket trading wallet (funder) and signature type for a private key - never asked from the user.
    Candidates are derived from the signer address (deposit wallet / proxy / safe); an address found in a pasted file
    is only used if it is one of them. Then: on-chain activity on Polymarket, then contract code on Polygon."""
    import requests
    from eth_account import Account
    from polymarket._internal.environment import PRODUCTION_CONFIG as PC
    from polymarket._internal import wallet as W
    signer = Account.from_key(pk).address; cfg = PC.wallet_derivation
    cands = []
    for st, fn in ((3, W.derive_uups_deposit_wallet_address), (3, W.derive_beacon_deposit_wallet_address), (1, W.derive_proxy_wallet_address), (2, W.derive_safe_wallet_address)):
        try: cands.append((st, fn(signer, cfg)))
        except Exception: pass
    if hint:
        for st, a in cands:
            if a.lower() == str(hint).lower(): return a, st, 'matched'
        if str(hint).lower() == signer.lower(): return signer, 0, 'matched'
    H = {'User-Agent': 'tickwise-vault/1.0', 'Accept': 'application/json'}
    for st, a in cands:
        for url in (f'https://data-api.polymarket.com/activity?user={a}&limit=1', f'https://data-api.polymarket.com/positions?user={a}&limit=1'):
            try:
                r = requests.get(url, headers=H, timeout=8)
                if r.ok and isinstance(r.json(), list) and r.json(): return a, st, 'activity'
            except Exception: pass
    for rpc in ('https://polygon-rpc.com', 'https://polygon.drpc.org'):
        for st, a in cands:
            try:
                r = requests.post(rpc, json={'jsonrpc': '2.0', 'id': 1, 'method': 'eth_getCode', 'params': [a, 'latest']}, timeout=8)
                code = (r.json() or {}).get('result') or '0x'
                if len(code) > 2: return a, st, 'onchain'
            except Exception: pass
    return cands[0][1], cands[0][0], 'default'

def read_status():
    try: return json.load(open(STATUS))
    except Exception: return {}
def write_status(d):
    os.makedirs(LIVE, exist_ok=True)
    tmp = STATUS + '.tmp'; json.dump(d, open(tmp, 'w')); os.replace(tmp, STATUS); restrict(STATUS)

def status():
    c = live_creds.load(); st = read_status()
    k = c.get('API_KEY', '')
    return dict(ok=True, file=bool(c.get('_file')), key=m4(k), wallet_key='set' if c.get('PRIVATE_KEY') else 'missing', wallet=(live_creds.mask(c.get('FUNDER')) + ' (auto)') if c.get('FUNDER') else 'auto-detected on save', secret='set' if c.get('API_SECRET') else 'missing', passphrase='set' if c.get('API_PASSPHRASE') else 'missing',
                mode='provided' if (k and c.get('API_SECRET') and c.get('API_PASSPHRASE')) else 'derived from wallet key',
                verified_ok=st.get('verified_ok'), verified_at=st.get('verified_at'), saved_at=st.get('saved_at'), saved_key=st.get('saved_key'),
                pending_restart=bool(st.get('saved_at') and st.get('saved_at', 0) > st.get('engine_start_seen', 0)),
                backups=len([f for f in os.listdir(BACKUPS)]) if os.path.isdir(BACKUPS) else 0, dpapi=os.path.exists(os.path.join(LIVE, 'vault.dpapi')) or os.path.exists(os.path.join(LIVE, 'vault.enc')))

# ---------------- Polymarket US (polymarket.us) credentials: API key ID + Ed25519 secret key, kept in live/poly_us.txt
def us_status():
    import venue_us
    c = venue_us.load_creds(); st = read_status().get('us', {})
    return dict(file=bool(c.get('_file')), key_id=m4(c.get('KEY_ID', '')), secret='set' if c.get('SECRET_KEY') else 'missing',
                verified_ok=st.get('verified_ok'), verified_at=st.get('verified_at'), saved_at=st.get('saved_at'))

def us_got(req):
    import venue_us
    got = venue_us.parse_text(req.get('text', ''))
    for f in ('key_id', 'secret_key'):
        v = clean(req.get(f) or '')
        if v:
            sub = venue_us.parse_text(v)
            got[f] = sub.get(f) or v
    return got

def us_cmd(cmd):
    import venue_us
    if cmd == 'us-status': s = status(); s['us'] = us_status(); out(s)
    if cmd == 'us-verify':
        c = venue_us.load_creds()
        if not (c.get('KEY_ID') and c.get('SECRET_KEY')): out(dict(ok=False, message='No Polymarket US key saved yet', us=us_status()))
        ok, msg = venue_us.verify(c['KEY_ID'], c['SECRET_KEY'])
        st = read_status(); u = st.get('us', {}); u.update(verified_ok=ok, verified_at=time.time()); st['us'] = u; write_status(st)
        out(dict(ok=ok, message=('Polymarket US key ' + msg) if ok else msg, us=us_status()))
    try: req = json.loads(sys.stdin.read() or '{}')
    except Exception: out(dict(ok=False, message='bad request'))
    got = us_got(req); errs = venue_us.plausible(got.get('key_id'), got.get('secret_key'))
    names = {'key_id': 'US API key ID', 'secret_key': 'US secret key'}
    if cmd == 'us-detect':
        parts = [f"{names[k]} {m4(got[k])}" for k in ('key_id', 'secret_key') if got.get(k)]
        out(dict(ok=bool(got) and not errs, detected={k: m4(v) for k, v in got.items()}, message=('Detected: ' + ', '.join(parts)) if parts else 'Nothing recognised yet', problems=errs))
    if cmd == 'us-save':
        missing = [names[k] for k in ('key_id', 'secret_key') if not got.get(k)]
        if missing: out(dict(ok=False, message='Missing: ' + ', '.join(missing)))
        if errs: out(dict(ok=False, message='; '.join(errs)))
        ok, msg = venue_us.verify(got['key_id'], got['secret_key'])
        if not ok: out(dict(ok=False, message=msg + ' Nothing was changed.'))
        path = venue_us.CRED_FILE
        os.makedirs(BACKUPS, exist_ok=True); restrict(BACKUPS)
        old = open(path, 'rb').read() if os.path.exists(path) else b''
        if old:
            try: enc, ext = protect(old)
            except Exception: out(dict(ok=False, message='Could not encrypt a backup of the current US key. Nothing was changed.'))
            bp = os.path.join(BACKUPS, f"poly_us.{time.strftime('%Y%m%d_%H%M%S')}.{ext}"); open(bp, 'wb').write(enc); restrict(bp)
        os.makedirs(LIVE, exist_ok=True)
        tmp = path + '.new'; open(tmp, 'w', encoding='utf-8', newline='\n').write(f"KEY_ID={got['key_id']}\nSECRET_KEY={got['secret_key']}\n"); restrict(tmp); os.replace(tmp, path); restrict(path)
        st = read_status(); st['us'] = dict(saved_at=time.time(), verified_ok=True, verified_at=time.time()); write_status(st)
        out(dict(ok=True, message='Polymarket US key saved and verified. Old key backed up (encrypted). The engine uses it on its next restart.', us=us_status()))
    out(dict(ok=False, message='unknown command'))

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    if cmd.startswith('us-'): us_cmd(cmd)
    if cmd == 'status': out(status())
    if cmd == 'verify':
        c = live_creds.load(); ok, how = verify(c); st = read_status(); st.update(verified_ok=ok, verified_at=time.time(), verified_how=how if ok else None); write_status(st)
        s = status(); s.update(ok=ok, message=('Current credentials verified OK (' + how + ')') if ok else 'CLOB rejected the current credentials'); out(s)
    if cmd in ('save', 'detect'):
        try: req = json.loads(sys.stdin.read() or '{}')
        except Exception: out(dict(ok=False, message='bad request'))
        got = parse_text(req.get('text', ''))
        for f in ('private_key', 'key', 'secret', 'passphrase'):
            for k2, v2 in from_field(f, req.get(f)).items():
                if v2: got[k2] = v2
        if got.get('private_key') and not got['private_key'].startswith('0x') and re.fullmatch(r'[0-9a-fA-F]{64}', got['private_key']): got['private_key'] = '0x' + got['private_key']
        if cmd == 'detect':
            names = {'private_key': 'wallet key', 'funder': 'wallet address', 'key': 'API key', 'secret': 'secret', 'passphrase': 'passphrase'}
            got.pop('funder', None); mk = masked(got); errs = plausible(got)
            parts = [f"{names[k]} {mk[k]}" for k in ('private_key', 'key', 'secret', 'passphrase') if k in mk]
            out(dict(ok=bool(got) and not errs, detected=mk, message=('Detected: ' + ', '.join(parts)) if parts else 'Nothing recognised yet', problems=errs))
        c = live_creds.load()
        hint = got.pop('funder', None)  # never asked for; an address in a pasted file is only a hint
        wallet_changed = False
        if got.get('private_key') and (got['private_key'].lower().replace('0x', '') != (c.get('PRIVATE_KEY') or '').lower().replace('0x', '') or not c.get('FUNDER')):
            try: fa, st, how_w = detect_wallet(got['private_key'], hint)
            except Exception as e: out(dict(ok=False, message='Could not work out the Polymarket wallet for this private key (' + type(e).__name__ + '). Nothing was changed.'))
            c['PRIVATE_KEY'] = got['private_key']; c['FUNDER'] = fa; c['SIGNATURE_TYPE'] = str(st); wallet_changed = True
        api_given = [f for f in ('key', 'secret', 'passphrase') if got.get(f)]
        missing = [f for f in ('key', 'secret', 'passphrase') if not got.get(f)] if api_given else []
        if not c.get('PRIVATE_KEY'): missing.insert(0, 'wallet private key')
        if missing: out(dict(ok=False, message='Missing: ' + ', '.join(missing), found=[f for f in got]))
        errs = plausible(got)
        if errs: out(dict(ok=False, message='; '.join(errs)))
        ok, how = verify(c, got.get('key'), got.get('secret'), got.get('passphrase'))
        if not ok:
            if api_given:
                out(dict(ok=False, message='Polymarket rejected this API key / secret / passphrase for your wallet. If they came from polymarket.com Settings (Builder / API keys), they are Builder keys, not trading keys. Leave the API boxes empty and add your wallet private key instead: Tickwise generates trading keys automatically. Nothing was changed.'))
            out(dict(ok=False, message='Polymarket rejected this wallet key (' + how + '). Nothing was changed; current credentials stay in use.'))
        os.makedirs(BACKUPS, exist_ok=True); restrict(BACKUPS)
        ts = time.strftime('%Y%m%d_%H%M%S')
        old = open(CRED, 'rb').read() if os.path.exists(CRED) else b''
        if old:
            try: enc, ext = protect(old)
            except Exception: out(dict(ok=False, message='Could not encrypt a backup of the current credentials. Nothing was changed.'))
            bp = os.path.join(BACKUPS, f'poly_clob.{ts}.{ext}'); open(bp, 'wb').write(enc); restrict(bp)
        lines = old.decode('utf-8-sig').splitlines() if old else []
        want = {}
        if wallet_changed: want.update({'PRIVATE_KEY': c['PRIVATE_KEY'], 'FUNDER': c['FUNDER'], 'SIGNATURE_TYPE': c['SIGNATURE_TYPE']})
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
        try: enc2, ext2 = protect(json.dumps(want).encode()); vp = os.path.join(LIVE, f'vault.{ext2}'); open(vp, 'wb').write(enc2); restrict(vp)
        except Exception: pass
        st = read_status(); st.update(saved_at=time.time(), saved_key=m4(got.get('key') or c.get('API_KEY', '')), verified_ok=True, verified_at=time.time(), verified_how=how); write_status(st)
        s = status(); s.update(ok=True, message=f"Saved and verified ({how}). Old file backed up. The engine switches to them on its next restart (outside the 15-80 s zone)."); out(s)
    if cmd == 'cryptotest':  # at-rest encryption round trip with a dummy value (no credentials involved)
        if os.name == 'nt': out(dict(ok=True, backend='dpapi'))
        blob = aes_protect(b'tickwise-dummy'); ok = aes_unprotect(blob) == b'tickwise-dummy'
        out(dict(ok=ok, backend=_vault_key()[1]))
    if cmd == 'selftest':  # parser tests with fake values
        samples = ['{"apiKey":"11111111-2222-3333-4444-555555555555","secret":"c2VjcmV0c2VjcmV0c2VjcmV0","passphrase":"abcdefghijkl"}',
                   'API Key: 11111111-2222-3333-4444-555555555555\nSecret: "c2VjcmV0c2VjcmV0c2VjcmV0"\nPassphrase:  abcdefghijkl ',
                   'POLY_API_KEY=11111111-2222-3333-4444-555555555555\nexport POLY_API_SECRET=\'c2VjcmV0c2VjcmV0c2VjcmV0\'\nPOLY_API_PASSPHRASE=abcdefghijkl',
                   '{"creds":{"key":"11111111-2222-3333-4444-555555555555","secret":"c2VjcmV0c2VjcmV0c2VjcmV0","passphrase":"abcdefghijkl"}}']
        fpk = '0x' + '1' * 64; fad = '0x' + '2' * 40
        extra = [from_field('private_key', 'Private Key: ' + fpk) == {'private_key': fpk},
                 from_field('private_key', fpk[2:]) == {'private_key': fpk},
                 from_field('funder', 'Wallet address = ' + fad) == {'funder': fad},
                 from_field('key', fad) == {'funder': fad},
                 len(from_field('key', 'PRIVATE_KEY=' + fpk + '\nFUNDER=' + fad + '\n' + samples[2])) == 5,
                 sorted(parse_text('API Key: 11111111-2222-3333-4444-555555555555\r\n\r\nSecret: c2VjcmV0c2VjcmV0c2VjcmV0c2VjcmV0c2VjcmV0cw==\r\n\r\nPassphrase: ' + 'a' * 64 + '\r\n')) == ['key', 'passphrase', 'secret']]
        import venue_us, base64 as _b
        fid = '11111111-2222-3333-4444-555555555555'; fsk = _b.b64encode(bytes(range(64))).decode()
        us_samples = [f'Key ID: {fid}\nSecret Key: {fsk}', f'{{"keyId":"{fid}","secretKey":"{fsk}"}}', f'{fsk}\n{fid}', f'KEY_ID={fid}\nSECRET_KEY={fsk}']
        extra += [venue_us.parse_text(x) == {'key_id': fid, 'secret_key': fsk} for x in us_samples]
        extra += [not venue_us.plausible(fid, fsk), bool(venue_us.plausible('nope', 'short'))]
        out(dict(ok=all(len(parse_text(s)) == 3 and not plausible(parse_text(s)) for s in samples) and all(extra), n=[len(parse_text(s)) for s in samples], extra=extra))
    out(dict(ok=False, message='unknown command'))
if __name__ == '__main__': main()
