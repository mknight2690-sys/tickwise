"""Polymarket US venue adapter (polymarket.us, the CFTC-regulated US exchange).

Only the EXCHANGE side changes. Strategy, sizing, entry rules and the paper/live engine are identical:
the engine keeps calling market()/books()/resolution() and an executor; this module provides US versions.

Public data (no key):   https://gateway.polymarket.us   markets, events, order books, settlement
Trading (API key):      https://api.polymarket.us       Ed25519-signed requests (X-PM-Access-Key / X-PM-Timestamp / X-PM-Signature)

Market model differences handled here:
  * One instrument per window (the YES/long side = "Up"; Up wins when close >= open on CF Benchmarks BRTI).
    "Down" is the NO side: its asks are derived from YES bids (1 - bid) and its bids from YES offers (1 - offer).
  * Order prices always refer to the YES side: buying Down at p is sent as ORDER_INTENT_BUY_SHORT at YES price 1 - p.
  * Wins are credited to cash automatically at settlement: nothing to redeem.
  * US-listed 5-minute Up/Down coins: BTC, ETH, SOL, XRP (no DOGE / BNB / HYPE).
NEVER logs or prints key material."""
import os, json, time, base64, threading, datetime, re
import requests

GATEWAY = "https://gateway.polymarket.us"
API = "https://api.polymarket.us"
US_ASSETS = ("btc", "eth", "sol", "xrp")
FEE_RATE = 0.0695            # API taker coefficient: fee = 0.0695 * C * p * (1-p) (gross, before the API taker rebate)
BASE = os.path.dirname(os.path.abspath(__file__))
CRED_FILE = os.path.join(BASE, "live", "poly_us.txt")
TO = (4, 8)
S = requests.Session()
S.headers.update({"User-Agent": "tickwise-us/1.0", "Accept": "application/json"})
DUR = 300
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

def _log(msg):
    try:
        with open(os.path.join(BASE, "engine.log"), "a") as f: f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception: pass

# ------------------------------------------------------------------ credentials + signing
def load_creds(path=None):
    d = {}
    path = path or os.environ.get("POLY_US_CREDS_FILE") or CRED_FILE
    if os.path.exists(path):
        for line in open(path, encoding="utf-8-sig"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1); d[k.strip().upper()] = v.strip().strip('"').strip("'")
    for k in ("KEY_ID", "SECRET_KEY"):
        v = os.environ.get("POLY_US_" + k) or os.environ.get("POLYMARKET_" + k)
        if v: d[k] = v
    d["_file"] = path if os.path.exists(path) else None
    return d

def _seed(secret_b64):
    raw = base64.b64decode(secret_b64.strip() + "=" * (-len(secret_b64.strip()) % 4))
    if len(raw) < 32: raise ValueError("secret key too short")
    return raw[:32]

def sign(secret_b64, message: bytes) -> bytes:
    from Crypto.PublicKey import ECC
    from Crypto.Signature import eddsa
    key = ECC.construct(curve="Ed25519", seed=_seed(secret_b64))
    return eddsa.new(key, "rfc8032").sign(message)

def auth_headers(key_id, secret_b64, method, path, ts_ms=None):
    ts = str(int(ts_ms if ts_ms is not None else time.time() * 1000))
    sig = base64.b64encode(sign(secret_b64, f"{ts}{method.upper()}{path}".encode())).decode()
    return {"X-PM-Access-Key": key_id, "X-PM-Timestamp": ts, "X-PM-Signature": sig, "Content-Type": "application/json"}

def plausible(key_id, secret_b64):
    errs = []
    if not key_id or not UUID_RE.match(key_id.strip()): errs.append("US API key ID should look like a UUID (8-4-4-4-12 hex)")
    try:
        if not secret_b64: raise ValueError
        _seed(secret_b64)
    except Exception: errs.append("US secret key should be the base64 secret shown once at polymarket.us/developer")
    return errs

def parse_text(text):
    """Paste-friendly: accepts 'Key ID: …', 'KEY_ID=…', JSON {"keyId":…, "secretKey":…}, or the two values on their own, any order."""
    got = {}
    t = text or ""
    try:
        j = json.loads(t)
        if isinstance(j, dict):
            flat = {re.sub(r"[^a-z]", "", k.lower()): v for k, v in j.items() if isinstance(v, str)}
            for k, v in flat.items():
                if k in ("keyid", "apikeyid", "accesskey", "polyuskeyid", "id", "key"): got.setdefault("key_id", v.strip())
                if k in ("secretkey", "secret", "privatekey", "polyussecretkey", "apisecret"): got.setdefault("secret_key", v.strip())
    except Exception: pass
    for line in re.split(r"[\r\n]+", t):
        m = re.match(r"\s*(?:export\s+)?([A-Za-z _\-]+?)\s*[:=]\s*['\"]?([^'\"\s]+)['\"]?\s*$", line)
        if m:
            lab = re.sub(r"[^a-z]", "", m.group(1).lower()); v = m.group(2)
            if "secret" in lab or "private" in lab: got.setdefault("secret_key", v)
            elif "key" in lab or lab in ("id", "access"): got.setdefault("key_id", v)
    for tok in re.split(r"[\s,;\"']+", t):
        if not tok: continue
        if UUID_RE.match(tok): got.setdefault("key_id", tok)
        elif re.fullmatch(r"[A-Za-z0-9+/]{40,}={0,2}", tok) and tok != got.get("key_id"):
            try:
                if len(base64.b64decode(tok + "=" * (-len(tok) % 4))) >= 32: got.setdefault("secret_key", tok)
            except Exception: pass
    return got

def mask(v): return ("••••" + v[-4:]) if v and len(v) >= 8 else ("set" if v else "missing")

def api(method, path, creds, body=None, timeout=TO):
    h = auth_headers(creds["KEY_ID"], creds["SECRET_KEY"], method, path)
    r = S.request(method, API + path, headers=h, data=json.dumps(body) if body is not None else None, timeout=timeout)
    return r

def balance(creds):
    r = api("GET", "/v1/account/balances", creds)
    if r.status_code != 200: raise RuntimeError(f"balances HTTP {r.status_code}")
    bals = r.json().get("balances") or []
    usd = [b for b in bals if (b.get("currency") or "USD") == "USD"] or bals
    if not usd: return 0.0
    b = usd[0]; bp = b.get("buyingPower", b.get("currentBalance", 0))
    if isinstance(bp, dict): bp = bp.get("value", 0)
    return float(bp or 0)

def verify(key_id, secret_b64):
    """Read-only authenticated call. Returns (ok, message) - never echoes request data."""
    try:
        errs = plausible(key_id, secret_b64)
        if errs: return False, "; ".join(errs)
        r = api("GET", "/v1/account/balances", {"KEY_ID": key_id.strip(), "SECRET_KEY": secret_b64.strip()})
        if r.status_code == 200: return True, "verified (account balances read OK)"
        if r.status_code in (401, 403): return False, f"Polymarket US rejected the key (HTTP {r.status_code}). Check the key ID and secret from polymarket.us/developer, and that identity verification is complete."
        return False, f"Polymarket US API returned HTTP {r.status_code}"
    except Exception as e:
        return False, type(e).__name__

# ------------------------------------------------------------------ public market data
def window_slug(a, ws):
    return f"{a}-updown-5m-" + datetime.datetime.fromtimestamp(ws, datetime.timezone.utc).strftime("%Y-%m-%d-%H%Mz")

def G(path, **p):
    r = S.get(GATEWAY + path, params=p or None, timeout=TO)
    if r.status_code == 404: return None
    r.raise_for_status(); return r.json()

_MK, _MISS = {}, {}
def market(a, ws):
    """Same dict shape as engine.market(): tokens are '<market-slug>#Up' / '#Down'; cid is the market slug."""
    k = (a, ws)
    if k in _MK: return _MK[k]
    if a not in US_ASSETS: return None
    if k in _MISS and time.time() - _MISS[k] < 20: return None
    try:
        ev = G(f"/v1/events/slug/{window_slug(a, ws)}")
        if not ev: _MISS[k] = time.time(); return None
        ev = ev.get("event", ev); m = (ev.get("markets") or [None])[0]
        if not m: _MISS[k] = time.time(); return None
        ms = m["slug"]
        _MK[k] = dict(asset=a, ws=ws, end=ws + DUR, slug=ms, q=m.get("question"), cid=ms, up=ms + "#Up", down=ms + "#Down",
                      fee=FEE_RATE, tick=float(m.get("orderPriceMinTickSize") or 0.01), minsz=float(m.get("minimumTradeQty") or 0.01), venue="us")
        return _MK[k]
    except Exception as e:
        _log(f"us market err {a} {ws} {type(e).__name__}"); _MISS[k] = time.time(); return None

def _px(x):
    v = x.get("px") if isinstance(x, dict) else None
    if isinstance(v, dict): v = v.get("value")
    return float(v)

def convert_book(md, ts=None):
    """YES order book -> {'Up': {asks, bids}, 'Down': {asks, bids}} in the engine's (price, size) format."""
    ts = ts or time.time()
    yb = sorted([(_px(x), float(x["qty"])) for x in (md.get("bids") or [])], reverse=True)
    yo = sorted([(_px(x), float(x["qty"])) for x in (md.get("offers") or [])])
    up = dict(asks=yo, bids=yb, ts=ts)
    dn = dict(asks=sorted([(round(1 - p, 4), q) for p, q in yb]), bids=sorted([(round(1 - p, 4), q) for p, q in yo], reverse=True), ts=ts)
    return {"Up": up, "Down": dn}

_BK, _BK_LOCK = {}, threading.Lock()
BOOK_TTL = 0.3   # REST poll cache: 4 coins / 0.3 s stays well under the 25 req/s public limit (the US websocket needs an API key)
def _one_book(s):
    with _BK_LOCK:
        c = _BK.get(s)
        if c and time.time() - c[0] < BOOK_TTL: return c[1]
    try:
        d = G(f"/v1/markets/{s}/book")
        md = (d or {}).get("marketData") or {}
        b = convert_book(md) if md else None
    except Exception as e:
        _log(f"us book err {s[-20:]} {type(e).__name__}"); b = None
    if b:
        with _BK_LOCK: _BK[s] = (time.time(), b)
        if len(_BK) > 64:
            with _BK_LOCK:
                for k in sorted(_BK, key=lambda k: _BK[k][0])[:32]: _BK.pop(k, None)
    return b

def books(tokens, max_age=1.0, rest=True):
    tokens = list(tokens); out = {}; res = {}
    slugs = sorted({t.split("#")[0] for t in tokens})
    ths = [threading.Thread(target=lambda s=s: res.__setitem__(s, _one_book(s))) for s in slugs]
    for th in ths: th.start()
    for th in ths: th.join(10)
    for s, b in res.items():
        if b: out[s + "#Up"] = b["Up"]; out[s + "#Down"] = b["Down"]
    return {t: out[t] for t in tokens if t in out}

def resolution(cid, slug=None):
    """'Up' / 'Down' once settled, else None. Settlement 1 = YES/Up (close >= open on BRTI), 0 = Down.
    The /settlement record can lag the market's own RESOLVED status, so fall back to the market (YES side price 1/0)."""
    try:
        d = G(f"/v1/markets/{cid}/settlement")
        if d and d.get("settlement") is not None:
            return "Up" if float(d["settlement"]) >= 0.5 else "Down"
        m = (G(f"/v1/market/slug/{cid}") or {}).get("market") or {}
        if m.get("status") == "MARKET_STATUS_RESOLVED":
            yes = next((x for x in (m.get("marketSides") or []) if x.get("long") is True or str(x.get("description", "")).lower() in ("yes", "up")), None)
            if yes is not None and str(yes.get("price")) in ("1", "1.0", "1.00", "0", "0.0", "0.00"):
                return "Up" if float(yes["price"]) >= 0.5 else "Down"
            t = m.get("assetPriceTerms") or {}
            sp, pb = (t.get("settlementPrice") or {}).get("value"), (t.get("priceToBeat") or {}).get("value")
            if sp is not None and pb is not None: return "Up" if float(sp) >= float(pb) else "Down"
        return None
    except Exception as e:
        _log(f"us res err {type(e).__name__}"); return None

# ------------------------------------------------------------------ live executor
class USExecutor:
    """REAL orders on Polymarket US. FOK limit BUY at the same limit/size as the paper intent (never pays above the limit).
    dry_run=True builds + signs the request but NEVER submits it."""
    mode = "live"; auto_settles = True
    def __init__(self, creds, dry_run=False, books_fn=None):
        import collections
        if not (creds.get("KEY_ID") and creds.get("SECRET_KEY")): raise ValueError("Polymarket US API key ID / secret missing")
        self.creds = {"KEY_ID": creds["KEY_ID"], "SECRET_KEY": creds["SECRET_KEY"]}
        self.dry_run = dry_run; self.books_fn = books_fn; self.posted = 0
        self.latencies = collections.deque(maxlen=400)
    def hold_entries(self, max_hold=30.0): return False
    def latency_stats(self):
        if not self.latencies: return None
        v = sorted(self.latencies); q = lambda p: round(v[min(len(v) - 1, int(p * len(v)))], 1)
        return dict(n=len(v), p50=q(0.5), p95=q(0.95), last=round(self.latencies[-1], 1))
    def wallet_balance(self): return balance(self.creds)
    def redeemable_cids(self): return []      # US credits winnings to cash at settlement
    def redeem(self, cid): return dict(ok=True, msg="auto-settled")
    def build(self, i):
        slug, side = i["token"].split("#")
        lim = float(i["limit"])
        if side == "Up": intent, px = "ORDER_INTENT_BUY_LONG", lim
        else: intent, px = "ORDER_INTENT_BUY_SHORT", 1.0 - lim   # prices always refer to YES
        tick = float(i.get("tick") or 0.01); px = round(round(px / tick) * tick, 4)
        return {"marketSlug": slug, "intent": intent, "type": "ORDER_TYPE_LIMIT", "price": {"value": f"{px:.4f}", "currency": "USD"},
                "quantity": float(i["shares"]), "tif": "TIME_IN_FORCE_FILL_OR_KILL", "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_AUTOMATIC",
                "synchronousExecution": True, "maxBlockTime": "3"}
    @staticmethod
    def parse_fills(resp, side, rate):
        """Executions -> (shares, cost, fee, levels). Execution prices are YES prices; a Down (NO) fill costs 1 - px."""
        sh = 0.0; cost = 0.0; fee = 0.0; lv = []
        for e in (resp.get("executions") or []):
            q = float(e.get("lastShares") or 0)
            if q <= 0: continue
            p = float((e.get("lastPx") or {}).get("value") or 0)
            pp = p if side == "Up" else round(1 - p, 4)
            sh += q; cost += q * pp; lv.append((pp, q))
            c = (e.get("commissionNotionalCollected") or {}).get("value")
            fee += float(c) if c is not None else q * rate * pp * (1 - pp)
        return sh, cost, fee, lv
    def execute(self, intents):
        from executors import Result
        out = [None] * len(intents)
        def run(k):
            i = intents[k]; side = i["token"].split("#")[1]; t0 = time.time()
            try:
                body = self.build(i)
                if self.dry_run:
                    auth_headers(self.creds["KEY_ID"], self.creds["SECRET_KEY"], "POST", "/v1/orders")
                    out[k] = Result(ok=False, reason="dry_run", latency=0); return
                r = api("POST", "/v1/orders", self.creds, body, timeout=(4, 10)); self.posted += 1
                ms = (time.time() - float(i.get("signal_ts") or t0)) * 1000.0; self.latencies.append(ms)
                if r.status_code != 200:
                    out[k] = Result(ok=False, reason=f"US order HTTP {r.status_code}", latency=round(time.time() - t0, 2), post_ms=round(ms, 1)); return
                j = r.json(); sh, cost, fee, lv = self.parse_fills(j, side, i["rate"])
                if sh <= 0:
                    out[k] = Result(ok=False, reason="FOK not filled", order_id=j.get("id"), latency=round(time.time() - t0, 2), post_ms=round(ms, 1)); return
                out[k] = Result(ok=True, shares=sh, cost=round(cost, 6), fee=round(fee, 6), levels=lv, order_id=j.get("id"), latency=round(time.time() - t0, 2), post_ms=round(ms, 1))
            except Exception as e:
                out[k] = Result(ok=False, reason=f"US order error {type(e).__name__}", latency=round(time.time() - t0, 2))
        ths = [threading.Thread(target=run, args=(k,)) for k in range(len(intents))]
        for th in ths: th.start()
        for th in ths: th.join(15)
        return [o if o is not None else Result(ok=False, reason="timeout") for o in out]

# ------------------------------------------------------------------ preflight (read-only)
def preflight(out=None):
    r = dict(ts=time.time(), ok=False, venue="us", steps={})
    c = load_creds(); S_ = r["steps"]
    S_["creds_file"] = bool(c["_file"]); S_["has_key_id"] = bool(c.get("KEY_ID")); S_["has_secret"] = bool(c.get("SECRET_KEY"))
    S_["key_id"] = mask(c.get("KEY_ID")); S_["geoblocked"] = False; S_["geo_note"] = "Polymarket US: access is by KYC-verified account, no VPN needed"
    if not (S_["has_key_id"] and S_["has_secret"]):
        r["error"] = "Polymarket US API key ID and secret missing: add them in the Vault tab (Polymarket US)"
    else:
        try:
            bal = balance(c); S_["pusd_balance"] = round(bal, 6); S_["api_ok"] = True
            r["ok"] = bal > 0; r["live_bankroll_seen"] = round(bal, 4)
            if bal <= 0: r["error"] = "Polymarket US buying power is 0"
        except Exception as e:
            r["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    if out: json.dump(r, open(out, "w"), indent=1)
    return r
