#!/workspace/polymarket_paper_venv/bin/python
"""Polymarket 5m crypto Up/Down PAPER trader.  PUBLIC READ-ONLY endpoints only.
NO wallet, NO keys, NO order placement.  Every fill is simulated against the real CLOB book.
Variants are FROZEN (VERSION below).  Changing a variant's rules => new VERSION + fresh ledgers.
"""
import os, sys, json, math, time, random, threading, collections, signal, traceback, hashlib, re
import requests
from websockets.sync.client import connect
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fillmodel as fm
import executors
import feeds
from requests.adapters import HTTPAdapter

VERSION = "v2-2026-11-28"
BASE = os.path.dirname(os.path.abspath(__file__))
BANKROLL = 15.40
ASSETS = {"btc": "BTC-USD", "eth": "ETH-USD", "sol": "SOL-USD", "xrp": "XRP-USD",
          "doge": "DOGE-USD", "bnb": "BNB-USD", "hype": "HYPE-USD"}
DUR = 300
POLL = 3.0                 # seconds between evaluations
LAT_RANGE = (1.0, 2.5)     # simulated order latency (s) -> book is RE-FETCHED after this delay
SLIP_TICKS = 1             # FOK limit = decision ask + 1 tick
GAMMA = "https://gamma-api.polymarket.com/events"
CLOB = "https://clob.polymarket.com"
TO = (4, 8)
S = requests.Session()
S.mount("https://", HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0))
S.mount("http://", HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=0))
S.headers.update({"User-Agent": "pm-paper-live/1.0", "Connection": "keep-alive", "Accept": "application/json"})
now = time.time
TICK = threading.Event()
BOOK = None  # set in main()
VENUE = ["international"]   # "international" (polymarket.com) or "us" (polymarket.us) - set in main() from config VENUE
def kick(*_a, **_k):
    TICK.set()
def prewarm_http():
    for url in ("https://clob.polymarket.com/time", "https://gamma-api.polymarket.com/markets?limit=1",
                "https://api.exchange.coinbase.com/products/BTC-USD/ticker"):
        try: S.get(url, timeout=4)
        except Exception: pass


def G(url, **p):
    return S.get(url, params=p, timeout=TO).json()

def log(msg):
    with open(f"{BASE}/engine.log", "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

def Phi(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))

# ------------------------------------------------------------------ spot feed (Coinbase ws, 1 Hz sampler)
class Spot:
    def __init__(s):
        s.last = {}                      # asset -> (bid, ask)
        s.hist = {a: collections.deque(maxlen=3600 * 2) for a in ASSETS}   # (ts, mid) 1Hz
        s.sig_long = {}                  # asset -> per-sqrt-sec log-vol from 1m candles
        s.lock = threading.Lock(); s.ok = 0.0
    def ws_loop(s):
        prod2a = {v: k for k, v in ASSETS.items()}
        while True:
            try:
                with connect("wss://ws-feed.exchange.coinbase.com", open_timeout=10) as ws:
                    ws.send(json.dumps({"type": "subscribe", "product_ids": list(ASSETS.values()), "channels": ["ticker"]}))
                    while True:
                        m = json.loads(ws.recv(timeout=30))
                        if m.get("type") == "ticker" and m.get("best_bid") and m.get("best_ask"):
                            a = prod2a.get(m["product_id"])
                            if a:
                                s.last[a] = (float(m["best_bid"]), float(m["best_ask"])); s.ok = now(); kick()
            except Exception as e:
                log(f"ws error {e!r}; reconnect in 3s"); time.sleep(3)
    def bn_loop(s):
        """Binance bookTicker — usually the fastest crypto spot feed. Merges into the same last[] (whichever tick arrives last wins)."""
        streams = "/".join(f"{sym.replace('-USD', 'USDT').lower()}@bookTicker" for sym in ASSETS.values())
        url = "wss://stream.binance.com:9443/stream?streams=" + streams
        while True:
            try:
                with connect(url, open_timeout=10) as ws:
                    while True:
                        m = json.loads(ws.recv(timeout=30))
                        d = m.get("data") or m
                        if not d.get("s"): continue
                        a = next((k for k, v in ASSETS.items() if v.replace("-USD", "USDT") == d["s"]), None)
                        if a and d.get("b") and d.get("a"):
                            s.last[a] = (float(d["b"]), float(d["a"])); s.ok = now(); kick()
            except Exception as e:
                log(f"binance ws {type(e).__name__}; reconnect in 3s"); time.sleep(3)
    def sampler(s):
        while True:
            t = int(now())
            for a, (b, k) in list(s.last.items()):
                with s.lock:
                    s.hist[a].append((t, (b + k) / 2))
            time.sleep(max(0.05, t + 1 - now()))
    def candles(s):
        while True:
            for a, p in ASSETS.items():
                try:
                    c = S.get(f"https://api.exchange.coinbase.com/products/{p}/candles", params=dict(granularity=60), timeout=TO).json()
                    cl = [x[4] for x in sorted(c, key=lambda x: x[0])][-61:]
                    r = [math.log(cl[i] / cl[i - 1]) for i in range(1, len(cl))]
                    m = sum(r) / len(r); sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))
                    s.sig_long[a] = sd / math.sqrt(60)
                except Exception as e:
                    log(f"candle err {a} {e!r}")
                time.sleep(0.3)
            time.sleep(300)
    def backfill(s, minutes=15):
        """Seed 1Hz hist from Coinbase 1-minute candles so P(up) can evaluate the current window after a restart."""
        end = int(now()); start = end - minutes * 60
        for a, p in ASSETS.items():
            try:
                c = S.get(f"https://api.exchange.coinbase.com/products/{p}/candles",
                          params=dict(granularity=60, start=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start)),
                                      end=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(end))), timeout=TO).json()
                if not isinstance(c, list) or not c: continue
                rows = sorted((int(x[0]), float(x[3]), float(x[4])) for x in c)  # t, open, close
                for i, (t0, op, cl) in enumerate(rows):
                    t1 = rows[i+1][0] if i+1 < len(rows) else t0 + 60
                    span = max(1, t1 - t0)
                    for sec in range(0, span):
                        px = op + (cl - op) * (sec / span)
                        with s.lock:
                            s.hist[a].append((t0 + sec, px))
                if rows:
                    s.last[a] = (rows[-1][2], rows[-1][2]); s.ok = now()
            except Exception as e:
                log(f"backfill {a} {type(e).__name__}")
        with s.lock:
            n = {a: len(s.hist[a]) for a in ASSETS}
        log(f"spot backfill hist={n}")
    def start(s, backfill=True):
        if backfill:
            try: s.backfill()
            except Exception as e: log(f"backfill {type(e).__name__}")
        for f in (s.ws_loop, s.bn_loop, s.sampler, s.candles): threading.Thread(target=f, daemon=True).start()
    def mid(s, a):
        v = s.last.get(a); return (v[0] + v[1]) / 2 if v else None
    def _hist_copy(s, a, last_n=None):
        with s.lock:
            snap = list(s.hist[a])
        return snap[-last_n:] if last_n else snap
    def window(s, a, t0, t1):
        return [p for (t, p) in s._hist_copy(a) if t0 <= t <= t1]
    def at(s, a, t):
        best = None
        for (ts, p) in s._hist_copy(a):
            if ts <= t: best = (ts, p)
            else: break
        return best[1] if best and t - best[0] <= 10 else None
    def sigma(s, a):
        """per-sqrt-second relative vol: blend of own 10s-return realised vol (last 10m) and 60m 1m-candle vol"""
        long_ = s.sig_long.get(a)
        h = [p for (t, p) in s._hist_copy(a, 600)]
        short = None
        if len(h) >= 120:
            r = [math.log(h[i] / h[i - 10]) for i in range(10, len(h), 10)]
            if len(r) >= 8:
                m = sum(r) / len(r); short = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) / 10)
        if short and long_: return math.sqrt(0.5 * short ** 2 + 0.5 * long_ ** 2)
        return short or long_

SPOT = Spot()

def p_up(a, ws, end, t, ref_kind, mult, basis_bp):
    """P(TWAP60_end >= ref).  Brownian model of the last-60s average."""
    sg = SPOT.sigma(a); S_t = SPOT.mid(a)
    if sg is None or S_t is None: return None
    if ref_kind == "twap":
        w = SPOT.window(a, ws - 60, ws)
        if len(w) < 40: return None
        ref = sum(w) / len(w)
    else:
        ref = SPOT.at(a, ws)
        if ref is None: return None
    tau = end - t; sg *= mult
    if tau > 60:
        M = S_t; var = (sg * S_t) ** 2 * ((tau - 60) + 20.0)
    else:
        known = SPOT.window(a, end - 60, t)
        if len(known) < 2 and tau < 59: return None
        # FIX v2: weight by elapsed FRACTION (60-tau)/60 times mean of observed samples (v1 summed samples/60 -> off-by-one-sample bias of S/60)
        elapsed = min(60.0, max(0.0, 60.0 - tau))
        A = (sum(known) / len(known)) * elapsed / 60.0 if known else 0.0
        M = A + (max(tau, 0) / 60.0) * S_t
        var = (sg * S_t) ** 2 * (max(tau, 0) ** 3) / (3 * 3600.0)
    var += (basis_bp * 1e-4 * S_t) ** 2
    sd = math.sqrt(var)
    return min(0.98, max(0.02, Phi((M - ref) / sd)))

def prob_set(a, ws, end, t):
    """central p_up and conservative [lo, hi] over ref-definition x vol-multiplier x basis uncertainty"""
    c = p_up(a, ws, end, t, "twap", 1.0, 1.0)
    if c is None: return None
    allp = [c]
    for rk in ("twap", "spot"):
        for m in (1.0, 1.3):
            for b in (1.0, 2.5):
                p = p_up(a, ws, end, t, rk, m, b)
                if p is not None: allp.append(p)
    return dict(c=c, lo=min(allp), hi=max(allp))

# ------------------------------------------------------------------ polymarket public data
MK = {}   # (asset, ws) -> market info
def market(a, ws):
    k = (a, ws)
    if k in MK: return MK[k]
    if k in MK_MISS and now() - MK_MISS[k] < 20: return None
    try:
        r = G(GAMMA, slug=f"{a}-updown-5m-{ws}")
        if not r: MK_MISS[k] = now(); return None
        m = r[0]["markets"][0]; tok = json.loads(m["clobTokenIds"]); outs = json.loads(m["outcomes"])
        fs = m.get("feeSchedule") or {}
        MK[k] = dict(asset=a, ws=ws, end=ws + DUR, slug=r[0]["slug"], q=m["question"], cid=m["conditionId"],
                     up=tok[outs.index("Up")], down=tok[outs.index("Down")],
                     fee=float(fs.get("rate", 0.05 if a == "btc" else 0.01)),
                     tick=float(m.get("orderPriceMinTickSize", 0.01)), minsz=float(m.get("orderMinSize", 5)))
        return MK[k]
    except Exception as e:
        log(f"gamma err {a} {ws} {e!r}"); MK_MISS[k] = now(); return None
MK_MISS = {}

def books(tokens, max_age=1.0, rest=True):
    """Prefer the CLOB websocket book. Skip REST when every token has a book fresher than max_age (default 1s)."""
    tokens = list(tokens)
    out = {}
    if BOOK is not None:
        out.update(BOOK.get_many(tokens, max_age=max_age))
    missing = [t for t in tokens if t not in out or not (out[t].get("asks"))]
    if not missing or not rest:
        return out
    r = S.post(f"{CLOB}/books", json=[{"token_id": x} for x in missing], timeout=TO)
    for b in r.json():
        asks = sorted([(float(x["price"]), float(x["size"])) for x in b.get("asks", [])])
        bids = sorted([(float(x["price"]), float(x["size"])) for x in b.get("bids", [])], reverse=True)
        rec = dict(asks=asks, bids=bids, ts=now())
        out[b["asset_id"]] = rec
        if BOOK is not None:
            with BOOK.lock:
                BOOK.books[b["asset_id"]] = rec
                BOOK.ok = now()
    return out

fee_usdc = fm.fee_usdc

# ------------------------------------------------------------------ variants (FROZEN)
def spread_ok(bk): return bool(bk["bids"]) and bool(bk["asks"]) and bk["asks"][0][0] - bk["bids"][0][0] <= 0.05 + 1e-9

def edge_net(pside, ask, rate): return pside - ask - rate * ask * (1 - ask)

def mk_edge_variant(thr, tau_rng=(30, 270), lo=0.10, hi=0.90):
    def f(ctx):
        if not (tau_rng[0] <= ctx["tau"] <= tau_rng[1]): return None
        best = None
        for side in ("Up", "Down"):
            bk = ctx["bk"][side]
            if not spread_ok(bk): continue
            ask = bk["asks"][0][0]
            if not (lo <= ask <= hi): continue
            pcons = ctx["p"]["lo"] if side == "Up" else 1 - ctx["p"]["hi"]
            e = edge_net(pcons, ask, ctx["rate"])
            if e >= thr and (best is None or e > best[1]): best = (side, e, pcons)
        return best
    return f

def v_late_z(ctx):
    if not (15 <= ctx["tau"] <= 80): return None
    best = None
    for side in ("Up", "Down"):
        bk = ctx["bk"][side]
        if not spread_ok(bk): continue
        ask = bk["asks"][0][0]
        pcons = ctx["p"]["lo"] if side == "Up" else 1 - ctx["p"]["hi"]
        if pcons >= 0.80 and ask <= 0.92 and edge_net(pcons, ask, ctx["rate"]) >= 0.03:
            e = edge_net(pcons, ask, ctx["rate"])
            if best is None or e > best[1]: best = (side, e, pcons)
    return best

def v_blend(ctx):
    if not (30 <= ctx["tau"] <= 270): return None
    best = None
    for side in ("Up", "Down"):
        bk = ctx["bk"][side]
        if not spread_ok(bk): continue
        ask = bk["asks"][0][0]; mid = (ask + bk["bids"][0][0]) / 2
        if not (0.10 <= ask <= 0.90): continue
        pc = ctx["p"]["c"] if side == "Up" else 1 - ctx["p"]["c"]
        pb = 0.5 * pc + 0.5 * mid
        e = edge_net(pb, ask, ctx["rate"])
        if e >= 0.03 and (best is None or e > best[1]): best = (side, e, pb)
    return best

def v_fav_bias(ctx):
    if not (90 <= ctx["tau"] <= 240): return None
    for side in ("Up", "Down"):
        bk = ctx["bk"][side]
        if not spread_ok(bk): continue
        ask = bk["asks"][0][0]; mid = (ask + bk["bids"][0][0]) / 2
        pc = ctx["p"]["c"] if side == "Up" else 1 - ctx["p"]["c"]
        if 0.60 <= mid <= 0.82 and ask <= 0.85 and pc >= ask + 0.01:
            return (side, pc - ask, pc)
    return None

def v_random(ctx):
    # NULL CONTROL (not counted in the variant-correction N): random side, ~25% of markets, mid-priced books
    if not (60 <= ctx["tau"] <= 200): return None
    h = int(hashlib.md5(f"{ctx['cid']}|ctl".encode()).hexdigest(), 16)
    if h % 4 != 0: return None
    side = "Up" if (h >> 8) % 2 == 0 else "Down"
    bk = ctx["bk"][side]
    if not spread_ok(bk): return None
    ask = bk["asks"][0][0]
    if not (0.30 <= ask <= 0.70): return None
    return (side, 0.0, ask)

VARIANTS = {
    "v1_edge04":   dict(fn=mk_edge_variant(0.04), counted=True),
    "v2_edge08":   dict(fn=mk_edge_variant(0.08), counted=True),
    "v3_late_z":   dict(fn=v_late_z, counted=True),
    "v4_blend":    dict(fn=v_blend, counted=True),
    "v5_fav_bias": dict(fn=v_fav_bias, counted=True),
    "v0_random_ctl": dict(fn=v_random, counted=False),
}
STAKE_FRAC = 0.10; MAX_MIN_FRAC = 0.25
# Owner go-live (t773u) 2026-11-28 15:34 ET. Activity transfers before this are not mid-session deposits.
GO_LIVE_TS = 1795898040.0
LAST_WALLET = [None]   # (rules live in fillmodel.size_for - shared by paper and live)
_SIZING = [None]
FADE_OPP_ASK = [0.0]   # config FADE_OPP_ASK_MAX: skip a live entry when the OTHER side's ask is >= this (0 = off)
MAX_ENTRY_PX = [0.0]   # config MAX_ENTRY_PRICE (Dad t1089u: cap 70) - live entries above this ask are skipped; 0 = off
MIN_ENTRY_PX = [0.0]   # config MIN_ENTRY_PRICE (Dad: aim small, miss small) - live entries below this ask are skipped
_FLOOR_LOGGED = set()
def _scrub_err(e, ex=None):
    """Full error text with every credential value and wallet address masked."""
    s = f"{e!r}"
    try:
        for v in ((getattr(ex, "creds", None) or {}).values()):
            if isinstance(v, str) and len(v) >= 8: s = s.replace(v, "***")
    except Exception: pass
    s = re.sub(r"0x[0-9a-fA-F]{40,}", "0x…", s)
    s = re.sub(r"(?i)(secret|passphrase|api[_-]?key|signature|POLY_[A-Z_]+)(['\"\s:=]+)[^\s'\",}]+", r"\1\2***", s)
    return s[:300]
def live_stake_frac():
    """Owner rule (Dad t849u): while the live wallet is below MIN_BET_BELOW_EQUITY, bet only the exchange minimum
    (stake_frac=0 -> fillmodel.size_for rounds up to the smallest valid order: >=5 shares and >=$1 at the price).
    At/above the threshold: normal STAKE_FRAC compounding. Unknown wallet -> minimum (safe side)."""
    thr = float((CFG or {}).get("MIN_BET_BELOW_EQUITY") or 0)
    w = LAST_WALLET[0]
    mode = "min" if (thr > 0 and (w is None or float(w) < thr)) else "frac"
    if GUARD_ST.get("active"): mode = "min"   # drawdown/streak guard: state is computed on settle/transfer, read here (O(1))
    if mode != _SIZING[0]:
        _SIZING[0] = mode
        try: log(f"SIZING: wallet {('$%.2f' % float(w)) if w is not None else 'unknown'} vs MIN_BET_BELOW_EQUITY ${thr:.0f}, guard {'ON' if GUARD_ST.get('active') else 'off'} -> " + ("MINIMUM-size bets" if mode == "min" else f"{float((CFG or {}).get('LIVE_STAKE_FRAC') or STAKE_FRAC):.0%} of equity"))
        except Exception: pass
    return 0.0 if mode == "min" else float((CFG or {}).get("LIVE_STAKE_FRAC") or STAKE_FRAC)   # Dad t1053u: 5% above cutoff

# ------------------------------------------------------------------ drawdown / losing-streak guard (Dad t1025u)
# SIZING ONLY: while active every live entry is the exchange-minimum order; it never skips or blocks a trade.
# Engage:  equity <= (1 - GUARD_DD_FRAC) * peak   OR   consecutive live losses >= GUARD_LOSS_STREAK
# Release: equity >= GUARD_RECOVER_FRAC * peak    AND  a win has broken the streak since it engaged
# Equity = live ledger equity (cash + open positions at cost). Peak is net of deposits/withdrawals: every
# transfer the activity API reports (maybe_adjust_from_activity) shifts the peak by the same signed amount,
# so a withdrawal is never treated as drawdown and a deposit never fakes a new high. A balance jump that
# the activity API does not report is NOT inferred (the ledger never infers transfers from wallet gaps).
# State persists in guard_state.json; evaluated on settle / transfer / the 15s settle tick, never at post time.
GUARD_CFG = dict(enabled=True, dd=0.20, streak=4, recover=0.90)
GUARD_ST = {"active": False, "peak": None, "streak": 0, "win_since": True, "reason": None, "ts": None}
GUARD_FILE = f"{BASE}/guard_state.json"
def guard_load(variant=None):
    try:
        d = json.load(open(GUARD_FILE)); GUARD_ST.update({k: d[k] for k in GUARD_ST if k in d}); return
    except Exception: pass
    # first run: seed the current losing streak from the live ledger's settled trades (peak seeds from equity on first eval)
    try:
        n = 0
        for l in open(f"{BASE}/live_ledgers/LIVE_{variant}/trades.jsonl"):
            try: r = json.loads(l)
            except Exception: continue
            if r.get("type") == "settle" and r.get("mode") == "live": n = 0 if r.get("win") else n + 1
        GUARD_ST["streak"] = n; GUARD_ST["win_since"] = (n == 0)
    except Exception: pass
def guard_save():
    try: write_json_bg(GUARD_FILE, dict(GUARD_ST, cfg=GUARD_CFG))
    except Exception: pass
def _guard_led():
    for led in LEDG.values():
        if led.mode == "live": return led
    return None
def guard_eval(why="tick"):
    led = _guard_led()
    if led is None: return
    eq = float(led.equity()); st = GUARD_ST; changed = False
    if st["peak"] is None or eq > st["peak"] + 1e-9: st["peak"] = round(eq, 4); changed = True
    pk = float(st["peak"] or eq)
    if not GUARD_CFG["enabled"]:
        if st["active"]: st["active"] = False; st["reason"] = None; changed = True; log("GUARD released: disabled in config")
    elif not st["active"]:
        r = None
        if pk > 0 and eq <= (1.0 - GUARD_CFG["dd"]) * pk + 1e-9: r = f"drawdown equity ${eq:.2f} <= {1-GUARD_CFG['dd']:.0%} of peak ${pk:.2f}"
        elif st["streak"] >= GUARD_CFG["streak"]: r = f"{st['streak']} consecutive live losses (>= {GUARD_CFG['streak']})"
        if r:
            st.update(active=True, reason=r, win_since=False, ts=now()); changed = True
            log(f"GUARD ENGAGED ({why}): {r} -> MINIMUM-size bets until equity >= {GUARD_CFG['recover']:.0%} of peak (${GUARD_CFG['recover']*pk:.2f}) and a win breaks the streak")
    else:
        if eq >= GUARD_CFG["recover"] * pk - 1e-9 and st["win_since"] and st["streak"] == 0:
            log(f"GUARD RELEASED ({why}): equity ${eq:.2f} >= {GUARD_CFG['recover']:.0%} of peak ${pk:.2f} and a win broke the streak -> normal sizing")
            st.update(active=False, reason=None, ts=now()); changed = True
    if changed: guard_save()
def guard_on_settle(win):
    if win: GUARD_ST["streak"] = 0; GUARD_ST["win_since"] = True
    else: GUARD_ST["streak"] = int(GUARD_ST.get("streak") or 0) + 1
    guard_save(); guard_eval("settle")
def guard_on_transfer(signed):
    if GUARD_ST.get("peak") is not None:
        GUARD_ST["peak"] = round(max(0.0, float(GUARD_ST["peak"]) + float(signed)), 4)
        log(f"GUARD peak adjusted {signed:+.2f} for {'deposit' if signed > 0 else 'withdrawal'} -> peak ${GUARD_ST['peak']:.2f}")
    guard_save(); guard_eval("transfer")

LONGSHOT_PX = [0.0]   # config LONGSHOT_MIN_PX (Dad t1005u): live entry ask below this -> minimum-size order (never a skip). 0 = off
NEAR_STRIKE_BP = [0.0]  # config NEAR_STRIKE_MIN_BP (Dad t1005u): |spot - window ref| within this many bp -> minimum-size order. 0 = off
def live_entry_frac(ask, near_bp):
    """Stake fraction for one live entry. Only ever REDUCES stake (0 -> exchange minimum); never blocks a trade.
    Uses values already in hand (top ask, cached window ref, last spot mid) - no I/O."""
    f = live_stake_frac()
    if f <= 0: return 0.0, None
    if LONGSHOT_PX[0] > 0 and ask is not None and ask < LONGSHOT_PX[0] - 1e-9: return 0.0, "longshot"
    if NEAR_STRIKE_BP[0] > 0 and near_bp is not None and near_bp < NEAR_STRIKE_BP[0]: return 0.0, "near_strike"
    return f, None

# ------------------------------------------------------------------ ledgers (same format for paper and live)
class Ledger:
    def __init__(s, name, variant, executor, mode="paper", bankroll=BANKROLL, base=None, halt_frac=None):
        s.name = name; s.variant = variant; s.executor = executor; s.mode = mode; s.bankroll = bankroll; s.halt_frac = halt_frac
        s.dir = f"{base or BASE}/{name}"; os.makedirs(s.dir, exist_ok=True)
        s.sf = f"{s.dir}/state.json"
        s.st = json.load(open(s.sf)) if os.path.exists(s.sf) else dict(cash=bankroll, open=[], taken=[], version=VERSION, n_miss=0, bankroll=bankroll)
        seed_seen_transfers(s)
    def save(s):
        write_json(s.sf, s.st)
    def emit(s, rec):
        rec["ts"] = round(now(), 2)
        with open(f"{s.dir}/trades.jsonl", "a") as f: f.write(json.dumps(rec) + "\n")
    def equity(s): return s.st["cash"] + sum(o["cost"] + o["fee"] for o in s.st["open"])
    def halted(s):
        """Owner (t795u): no cash-fraction halt. New orders stop only when sizing cannot cover the min order."""
        return False

def pending_settlements(led, t=None):
    """Open positions whose window has ended (or is ending) but are not yet settled."""
    t = now() if t is None else t
    return [o for o in (led.st.get("open") or []) if float(o.get("end") or 0) <= t + 1]

def wallet_gap(led, wallet, t=None):
    """wallet minus ledger free cash. None if we cannot attribute the gap (pending settlements).
    Open stakes are already deducted from ledger cash and locked in the CLOB balance, so they
    are not added back."""
    if wallet is None or pending_settlements(led, t):
        return None
    return float(wallet) - float(led.st["cash"])

def apply_cash_adjust(led, amount, wallet, kind=None, note=""):
    amount = float(amount)
    if abs(amount) < 1e-9:
        return None
    kind = kind or ("deposit" if amount > 0 else "withdrawal")
    led.st["cash"] = round(float(led.st["cash"]) + amount, 6)
    rec = dict(type="adjust", kind=kind, amount=round(amount, 6),
               wallet_pusd=round(float(wallet), 6), ledger_cash=led.st["cash"],
               variant=led.variant, ledger=led.name, mode=led.mode, version=VERSION, note=note)
    led.emit(rec); led.save()
    log(f"ADJUST {led.name} {kind} {amount:+.4f} cash {led.st['cash']:.4f} wallet {float(wallet):.4f}")
    return rec

def _activity_ts(row):
    t = float(row.get("timestamp") or row.get("block_timestamp") or 0)
    return t / 1000.0 if t > 1e12 else t

def transfer_key(row):
    """Stable id for a deposit/withdrawal so we never apply the same transfer twice."""
    t = round(_activity_ts(row), 0)
    amt = round(float(row.get("usdc_size") or row.get("size") or 0), 4)
    kind = "deposit" if str(row.get("type") or "").upper() == "DEPOSIT" else "withdrawal"
    tx = str(row.get("transaction_hash") or row.get("tx") or "")[:16]
    return f"{kind}:{amt:.4f}:{int(t)}:{tx}"

def seed_seen_transfers(led):
    """Load prior deposit/withdrawal adjusts from trades.jsonl so we never re-apply them."""
    seen = list(getattr(led, "_seen_adjusts", []) or [])
    keys = list(led.st.get("recorded_transfers") or [])
    path = f"{led.dir}/trades.jsonl"
    if os.path.exists(path):
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("type") not in ("adjust", "adjust_confirm", "adjust_reversal"):
                        continue
                    if rec.get("kind") not in ("deposit", "withdrawal"):
                        continue
                    amt = abs(float(rec.get("amount") or 0))
                    note = str(rec.get("note") or "")
                    ats = rec.get("activity_ts")
                    if ats is None and note.startswith("activity "):
                        try:
                            ats = float(note.split()[1])
                        except (IndexError, ValueError):
                            ats = None
                    key = rec.get("transfer_key")
                    item = dict(kind=rec.get("kind"), amount=amt, transfer_key=key, activity_ts=ats, ts=rec.get("ts"), note=note)
                    seen.append(item)
                    if key and key not in keys:
                        keys.append(key)
        except OSError:
            pass
    led._seen_adjusts = seen[-500:]
    if keys:
        led.st["recorded_transfers"] = keys[-200:]

def already_recorded_transfer(led, row):
    key = transfer_key(row)
    recs = list(led.st.get("recorded_transfers") or [])
    if key in recs:
        return True
    kind = "deposit" if str(row.get("type") or "").upper() == "DEPOSIT" else "withdrawal"
    amt = abs(float(row.get("usdc_size") or row.get("size") or 0))
    t = _activity_ts(row)
    for a in getattr(led, "_seen_adjusts", []) or []:
        if a.get("transfer_key") and a.get("transfer_key") == key:
            return True
        if a.get("kind") != kind:
            continue
        if abs(abs(float(a.get("amount") or 0)) - amt) > 0.01:
            continue
        ats = a.get("activity_ts")
        if ats is not None and abs(float(ats) - t) <= 2:
            return True
        # inferred auto-adjust (no activity_ts) matching this amount
        if ats is None and abs(abs(float(a.get("amount") or 0)) - amt) <= 0.01:
            return True
    return False

def mark_recorded_transfer(led, row, rec=None):
    key = transfer_key(row)
    got = list(led.st.get("recorded_transfers") or [])
    if key not in got:
        got.append(key)
        led.st["recorded_transfers"] = got[-200:]
    seen = list(getattr(led, "_seen_adjusts", []) or [])
    if rec:
        seen.append(dict(kind=rec.get("kind"), amount=rec.get("amount"), transfer_key=key, ts=rec.get("ts")))
        led._seen_adjusts = seen[-200:]

_ACT_CACHE = {"ts": 0.0, "rows": None, "err": None}

def fetch_transfer_activity(funder, min_ts=0.0):
    """Public Data API v2 activity: DEPOSIT/WITHDRAWAL only. Never prints the address."""
    if not funder:
        return []
    if _ACT_CACHE["rows"] is not None and now() - _ACT_CACHE["ts"] < 45:
        rows = _ACT_CACHE["rows"]
        return [r for r in rows if _activity_ts(r) >= min_ts]
    import urllib.parse, urllib.request
    url0 = "https://data-api.polymarket.com/v2/activity"
    rows, cursor = [], None
    try:
        for _ in range(15):
            params = dict(user=funder, limit=200, start=1, sort_direction="ASC",
                          type="DEPOSIT,WITHDRAWAL", exclude_deposits_withdrawals="false")
            if cursor:
                params["cursor"] = cursor
            url = url0 + "?" + urllib.parse.urlencode(params)
            req = urllib.request.Request(url, headers={"User-Agent": "pm-paper-live/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode())
            chunk = (data or {}).get("data") or []
            rows.extend(chunk)
            pag = (data or {}).get("pagination") or {}
            cursor = pag.get("next_cursor")
            if not pag.get("has_more") or not cursor:
                break
        _ACT_CACHE["ts"] = now(); _ACT_CACHE["rows"] = rows; _ACT_CACHE["err"] = None
    except Exception as e:
        _ACT_CACHE["err"] = type(e).__name__
        log(f"activity transfers {type(e).__name__}")
        rows = _ACT_CACHE["rows"] or []
    return [r for r in rows if _activity_ts(r) >= min_ts]

def maybe_adjust_from_activity(led, funder, wallet=None, min_ts=None):
    """Record a deposit/withdrawal ONLY when the activity API shows an inbound/outbound
    transfer that is not already in the ledger. Never infer from a wallet-cash gap."""
    if not funder:
        return []
    # Starting bankroll (first funding) is already in ledger cash at genesis — skip transfers
    # at or before the first ledger timestamp / go-live funding window if amount matches bankroll.
    bank = float(led.st.get("bankroll") or led.bankroll or 0)
    if min_ts is None:
        min_ts = float(led.st.get("activity_min_ts") or GO_LIVE_TS)
    applied = []
    for row in fetch_transfer_activity(funder, min_ts=min_ts):
        kind = "deposit" if str(row.get("type") or "").upper() == "DEPOSIT" else "withdrawal"
        try:
            amt = abs(float(row.get("usdc_size") or row.get("size") or 0))
        except (TypeError, ValueError):
            continue
        if amt < 0.01:
            continue
        t = _activity_ts(row)
        if t < min_ts:
            continue
        # skip the original go-live funding already used as starting cash
        if kind == "deposit" and bank > 0 and abs(amt - bank) <= 0.02 and t < (led.st.get("started_ts") or t) + 1:
            # If we don't have started_ts, still skip a deposit that equals starting bankroll
            # and occurred before any live trade in this ledger (handled by caller min_ts).
            pass
        if already_recorded_transfer(led, row):
            continue
        # Skip starting-bankroll deposit (e.g. $19.80 on Nov 28 14:38) — already in cash at genesis.
        if kind == "deposit" and bank > 0 and abs(amt - bank) <= 0.02:
            mark_recorded_transfer(led, row, dict(kind=kind, amount=amt, ts=t, skipped="starting_bankroll"))
            led.save()
            continue
        signed = amt if kind == "deposit" else -amt
        rec = apply_cash_adjust(led, signed, wallet if wallet is not None else led.st["cash"] + signed,
                                kind=kind,
                                note=f"activity {_activity_ts(row):.0f}")
        if rec:
            try: guard_on_transfer(signed)
            except Exception: pass
            rec["transfer_key"] = transfer_key(row)
            rec["activity_ts"] = t
            mark_recorded_transfer(led, row, rec)
            led.save()
            applied.append(rec)
    return applied

PAPER_EXEC = None   # set in main() (needs books())
LEDG = {}
CAL = {}   # cid -> calibration record (pending)
CALF = f"{BASE}/calib_pending.json"
if os.path.exists(CALF): CAL = json.load(open(CALF))

def apply_results(batch, results):
    """Record executor results into ledgers (identical for paper and live)."""
    for (led, ctx, side, edge, pside, shares, limit, dec_ask), res in zip(batch, results):
        base = dict(variant=led.variant, ledger=led.name, mode=led.mode, slug=ctx["slug"], cid=ctx["cid"], asset=ctx["asset"], ws=ctx["ws"], side=side,
                    tau=round(ctx["tau"], 1), edge=round(edge, 4), p_side=round(pside, 4), dec_ask=dec_ask,
                    shares=shares, limit=limit, latency=res.get("latency"), model=ctx["p"], version=VERSION)
        led.st["taken"].append(ctx["cid"])        # one attempt per market per ledger (pre-registered)
        if not res["ok"]:
            led.st["n_miss"] += 1
            reason = res.get("reason") or "Missed fill, price moved"
            rec = dict(base, type="miss", reason=reason, ask_after=res.get("ask_after"), tries=res.get("tries"))
            if res.get("limit") is not None: rec["limit"] = res["limit"]
            led.emit(rec); led.save()
            log(f"{led.mode.upper()} MISS {led.name} {ctx['asset']} {side} — {reason}" + (f" tries={res.get('tries')}" if res.get("tries") else ""))
            continue
        cost, fee, sh = res["cost"], res["fee"], res["shares"]
        if cost + fee > led.st["cash"] + 1e-9:
            led.emit(dict(base, type="miss", reason="cash")); led.save(); continue
        led.st["cash"] -= cost + fee
        pos = dict(base, type="open", shares=sh, cost=round(cost, 5), fee=round(fee, 5), avg=round(cost / sh, 5), levels=res["levels"], end=ctx["end"],
                   pid=f"{ctx['cid'][:10]}-{side}", order_id=res.get("order_id"))
        led.st["open"].append(pos); led.emit(pos); led.save()
        log(f"{led.mode.upper()} FILL {led.name} {ctx['asset']} {side} {sh}@{cost/sh:.3f} fee {fee:.4f} edge {edge:+.3f} tau {ctx['tau']:.0f}" + (f" post_ms={res.get('post_ms')}" if res.get("post_ms") is not None else "") + (f" sizing={_SIZING[0]}" if led.mode == "live" else "") + (f" resize={ctx.get('resize')}->min near_bp={ctx.get('near_bp') if ctx.get('near_bp') is None else round(ctx.get('near_bp'), 2)}" if led.mode == "live" and ctx.get("resize") else ""))

_HOLD_LOG = 0.0
def decide_and_fill(batch):
    """batch -> group by executor (paper/live) -> execute -> record. ONE code path for signals/sizing/risk; executor is the only difference."""
    if not batch: return
    groups = {}
    for b in batch: groups.setdefault(id(b[0].executor), []).append(b)
    for g in groups.values():
        intents = [dict(token=b[1]["tok"][b[2]], shares=b[5], limit=b[6], rate=b[1]["rate"], tick=b[1]["tick"], neg_risk=False, cid=b[1]["cid"],
                        edge=b[3], p_side=b[4], cash=b[0].st["cash"], equity=b[0].equity(), end=b[1]["end"], tau=b[1]["tau"],
                        signal_ts=b[1].get("signal_ts") or now(), stake_frac=((b[1]["stake_frac"] if "stake_frac" in b[1] else live_stake_frac()) if b[0].mode == "live" else STAKE_FRAC), max_min_frac=MAX_MIN_FRAC, side=b[2], min_px=(MIN_ENTRY_PX[0] if b[0].mode == "live" else 0.0)) for b in g]
        ex = g[0][0].executor
        if getattr(ex, "mode", "") == "live" and hasattr(ex, "hold_entries") and ex.hold_entries():
            global _HOLD_LOG
            if now() - _HOLD_LOG > 5: log(f"WARMUP HOLD: {len(g)} live entr{'y' if len(g)==1 else 'ies'} held until a warm CLOB round trip (<500ms) succeeds"); _HOLD_LOG = now()
            continue
        try: results = ex.execute(intents)
        except Exception as e:
            log(f"executor error {type(e).__name__}"); results = [executors.Result(ok=False, reason="executor error") for _ in g]
        apply_results(g, results)

def evaluate():
    t = now(); active = []
    for a in ASSETS:
        ws = int(t) // DUR * DUR
        m = market(a, ws)
        market(a, ws + DUR)           # prefetch next window
        if m and m["ws"] <= t < m["end"]: active.append(m)
    if not active: return 0
    toks = [x for m in active for x in (m["up"], m["down"])]
    if BOOK is not None:
        BOOK.subscribe(toks)
        nxt = [market(a, (int(t)//DUR*DUR)+DUR) for a in ASSETS]
        BOOK.subscribe([x for m in nxt if m for x in (m["up"], m["down"])])
        ended = [tok for tok in list(getattr(BOOK, "want", [])) if tok not in set(toks) and all((n or {}).get("up") != tok and (n or {}).get("down") != tok for n in nxt)]
        if ended: BOOK.evict(ended)
    try: bk = books(toks)
    except Exception as e: log(f"books err {e!r}"); return 0
    batch = []; nev = 0
    for m in active:
        a = m["asset"]; tau = m["end"] - t
        b = {"Up": bk.get(m["up"]), "Down": bk.get(m["down"])}
        if not b["Up"] or not b["Down"] or not b["Up"]["asks"] or not b["Down"]["asks"]: continue
        p = prob_set(a, m["ws"], m["end"], t)
        if p is None: continue
        nev += 1
        ctx = dict(asset=a, ws=m["ws"], end=m["end"], slug=m["slug"], cid=m["cid"], tau=tau, bk=b, p=p, rate=m["fee"], tick=m["tick"], tok={"Up": m["up"], "Down": m["down"]})
        # calibration snapshots: model vs market mid at tau<=120 and tau<=60 (independent of any variant)
        if b["Up"]["bids"] and b["Up"]["asks"]:
            midu = (b["Up"]["bids"][0][0] + b["Up"]["asks"][0][0]) / 2
            c = CAL.setdefault(m["cid"], dict(slug=m["slug"], asset=a, ws=m["ws"], end=m["end"], cid=m["cid"], snaps={}))
            for lab, lim in (("t180", 180), ("t120", 120), ("t60", 60), ("t30", 30)):
                if tau <= lim and lab not in c["snaps"]:
                    c["snaps"][lab] = dict(tau=round(tau, 1), p_c=round(p["c"], 4), p_lo=round(p["lo"], 4), p_hi=round(p["hi"], 4), mid_up=round(midu, 4), spot=SPOT.mid(a))
            if "ref" not in c:
                w = SPOT.window(a, m["ws"] - 60, m["ws"]); c["ref"] = dict(twap=(sum(w) / len(w) if w else None), spot=SPOT.at(a, m["ws"]))
        try:
            _rf = ((CAL.get(m["cid"]) or {}).get("ref") or {}).get("twap"); _sm = SPOT.mid(a)
            near_bp = abs(_sm / _rf - 1.0) * 1e4 if (_rf and _sm) else None
        except Exception: near_bp = None
        for led in LEDG.values():
            if m["cid"] in led.st["taken"]: continue
            if led.halted(): continue
            # pre-build/pre-sign FOK templates for both sides once this window is in the late-z zone
            if led.mode == "live" and 15 <= tau <= 100 and getattr(led.executor, "refresh_template", None):
                for sd, tok in (("Up", m["up"]), ("Down", m["down"])):
                    asks = (b.get(sd) or {}).get("asks") or []
                    if not asks or asks[0][0] < MIN_ENTRY_PX[0] - 1e-9 or (MAX_ENTRY_PX[0] > 0 and asks[0][0] > MAX_ENTRY_PX[0] + 1e-9): continue
                    cash_sz, eq_sz = led.st["cash"], led.equity()
                    if led.mode == "live" and LAST_WALLET[0] is not None:
                        w = float(LAST_WALLET[0])
                        cash_sz = min(float(cash_sz), w)
                        open_cost = sum(float(o.get("cost") or 0) + float(o.get("fee") or 0) for o in (led.st.get("open") or []))
                        eq_sz = min(float(eq_sz), w + open_cost)
                    q = fm.live_quote(asks, 0.99, 0.10, m["fee"], m["tick"], cash_sz, eq_sz, live_entry_frac(asks[0][0], near_bp)[0], MAX_MIN_FRAC, min_edge=-1)
                    if q: led.executor.refresh_template(tok, q[0], q[1], m["tick"])
            r = VARIANTS[led.variant]["fn"](ctx)
            if not r: continue
            side, edge, pside = r
            ask = b[side]["asks"][0][0]
            if led.mode == "live" and ask < MIN_ENTRY_PX[0] - 1e-9:
                k = (m["cid"], side)
                if k not in _FLOOR_LOGGED:
                    _FLOOR_LOGGED.add(k); log(f"ENTRY FLOOR skip {a} {side} ask {ask:.3f} < MIN_ENTRY_PRICE {MIN_ENTRY_PX[0]:.2f} (model p {pside:.2f})")
                continue
            if led.mode == "live" and MAX_ENTRY_PX[0] > 0 and ask > MAX_ENTRY_PX[0] + 1e-9:
                k = (m["cid"], side, "cap")
                if k not in _FLOOR_LOGGED:
                    _FLOOR_LOGGED.add(k); log(f"ENTRY CAP skip {a} {side} ask {ask:.3f} > MAX_ENTRY_PRICE {MAX_ENTRY_PX[0]:.2f}")
                continue
            # FADE GUARD (Dad t895u): never buy the side the market is strongly against. Uses the book already in hand (no network).
            if led.mode == "live" and FADE_OPP_ASK[0] > 0:
                opp = "Down" if side == "Up" else "Up"
                oa = (b[opp].get("asks") or [[None]])[0][0]
                if oa is not None and oa >= FADE_OPP_ASK[0] - 1e-9:
                    k = (m["cid"], side, "fade")
                    if k not in _FLOOR_LOGGED:
                        _FLOOR_LOGGED.add(k); log(f"FADE GUARD skip {a} {side} ask {ask:.3f}: opposite {opp} ask {oa:.3f} >= {FADE_OPP_ASK[0]:.2f} (model p {pside:.2f})")
                    continue
            ctx_s = dict(ctx, signal_ts=now())
            if led.mode == "live":
                cash_sz, eq_sz = led.st["cash"], led.equity()
                if LAST_WALLET[0] is not None:
                    w = float(LAST_WALLET[0])
                    cash_sz = min(float(cash_sz), w)
                    open_cost = sum(float(o.get("cost") or 0) + float(o.get("fee") or 0) for o in (led.st.get("open") or []))
                    eq_sz = min(float(eq_sz), w + open_cost)
                _sf, _rz = live_entry_frac(ask, near_bp)
                ctx_s["stake_frac"] = _sf; ctx_s["resize"] = _rz; ctx_s["near_bp"] = near_bp
                q = fm.live_quote(b[side]["asks"], pside, edge, m["fee"], m["tick"], cash_sz, eq_sz, _sf, MAX_MIN_FRAC)
                if not q: continue
                shares, limit, ask = q
            else:
                shares = fm.size_for(led.equity(), led.st["cash"], ask, m["fee"], STAKE_FRAC, MAX_MIN_FRAC)
                if shares <= 0: continue
                limit = round(ask + SLIP_TICKS * m["tick"], 4)
            batch.append((led, ctx_s, side, edge, pside, shares, limit, ask))
    decide_and_fill(cap_live_batch(batch))
    return nev

def cap_live_batch(batch):
    """LIVE only. MAX_LIVE_PER_WINDOW in config.json (Tickwise can expose this):
      0 = unlimited — take every live signal, limited only by cash (and the 60% cash halt)
      N = at most N open live positions per 5-minute window across assets; highest edge first.
    Paper ledgers are unchanged. When several live signals fire together, cash is reserved
    highest-edge first so we don't post more FOK orders than the wallet can pay."""
    if not batch: return batch
    max_n = int((CFG or load_cfg()).get("MAX_LIVE_PER_WINDOW") or 0)
    paper, groups = [], {}
    for b in batch:
        if b[0].mode != "live":
            paper.append(b); continue
        groups.setdefault((id(b[0]), b[1]["ws"]), []).append(b)
    kept = list(paper)
    for items in groups.values():
        led, ws = items[0][0], items[0][1]["ws"]
        already = sum(1 for o in led.st["open"] if o.get("ws") == ws)
        items.sort(key=lambda b: -b[3])
        budget = led.st["cash"]
        n_ok = 0
        for b in items:
            ctx, edge, shares, limit = b[1], b[3], b[5], b[6]
            if max_n > 0 and already + n_ok >= max_n:
                log(f"LIVE cap: skip {ctx['asset']} {b[2]} edge {edge:+.3f} — MAX_LIVE_PER_WINDOW={max_n} already met in window {ws}")
                continue
            need = shares * limit + fm.fee_usdc(shares, limit, ctx["rate"])
            if need > budget + 1e-9:
                log(f"LIVE cash: skip {ctx['asset']} {b[2]} need {need:.2f} remaining {budget:.2f}")
                continue
            kept.append(b); budget -= need; n_ok += 1
    return kept

# ------------------------------------------------------------------ settlement
def resolution(cid, slug):
    try:
        c = S.get(f"{CLOB}/markets/{cid}", timeout=TO).json()
        win = [x["outcome"] for x in c.get("tokens", []) if x.get("winner")]
        if win: return win[0]
    except Exception as e: log(f"res err {e!r}")
    return None

def settle():
    t = now(); pend = {}
    for led in LEDG.values():
        for o in led.st["open"]: pend.setdefault(o["cid"], (o["end"], o["slug"]))
    for cid, c in CAL.items():
        if "out" not in c: pend.setdefault(cid, (c["end"], c["slug"]))
    for cid, (end, slug) in pend.items():
        if t < end + 25: continue
        out = resolution(cid, slug)
        if out is None:
            if t > end + 3600:       # give up: void (refund cost+fee) - logged loudly
                for led in LEDG.values():
                    for o in [x for x in led.st["open"] if x["cid"] == cid]:
                        led.st["open"].remove(o); led.st["cash"] += o["cost"] + o["fee"]
                        led.emit(dict(type="void", slug=slug, cid=cid, variant=led.name, pid=o["pid"])); led.save()
                if cid in CAL: CAL[cid]["out"] = "VOID"
            continue
        for led in LEDG.values():
            for o in [x for x in led.st["open"] if x["cid"] == cid]:
                win = (o["side"] == out); pay = o["shares"] * (1.0 if win else 0.0)
                pnl = pay - o["cost"] - o["fee"]
                led.st["open"].remove(o); led.st["cash"] += pay
                led.emit(dict(type="settle", variant=led.variant, ledger=led.name, mode=led.mode, slug=slug, cid=cid, asset=o["asset"], ws=o["ws"], side=o["side"], outcome=out,
                              win=win, shares=o["shares"], avg=o["avg"], cost=o["cost"], fee=o["fee"], pnl=round(pnl, 5),
                              roi=round(pnl / (o["cost"] + o["fee"]), 5), edge=o["edge"], p_side=o["p_side"], tau=o["tau"], pid=o["pid"]))
                if led.mode == "live" and win:
                    led.st.setdefault("redeem", []).append(dict(cid=cid, end=o["end"], tries=0, last=0))
                if led.mode == "live":
                    try: guard_on_settle(win)
                    except Exception: pass
                led.save()
                log(f"SETTLE {led.name} {o['asset']} {o['side']} out={out} pnl {pnl:+.3f} cash {led.st['cash']:.2f}")
        if cid in CAL:
            c = CAL[cid]; c["out"] = out
            with open(f"{BASE}/calib.jsonl", "a") as f: f.write(json.dumps(c) + "\n")
    # drop finished calib; bound the taken lists
    for cid in [k for k, v in CAL.items() if "out" in v]: CAL.pop(cid)
    for k in [k for k, v in CAL.items() if t > v["end"] + 7200 and "out" not in v]: CAL.pop(k)
    for led in LEDG.values():
        led.st["taken"] = led.st["taken"][-3000:]
    write_json(CALF, CAL)

def redeem_pass(ex):
    """Return resolved WINNINGS of live positions to the wallet balance (gasless redeem). Retries until the position is redeemable."""
    for led in LEDG.values():
        if led.mode != "live": continue
        q = led.st.get("redeem", [])
        if not q: continue
        if getattr(ex, "auto_settles", False):   # Polymarket US credits winnings to cash at settlement: nothing to redeem
            for it in list(q):
                if now() >= it["end"] + 45: led.emit(dict(type="auto_settled", cid=it["cid"])); q.remove(it)
            led.save(); continue
        try: red = {r["cid"] for r in ex.redeemable_cids()}
        except Exception as e: log(f"redeem list err {type(e).__name__}"); continue
        for it in list(q):
            if now() < it["end"] + 45 or now() - it["last"] < 90: continue
            it["last"] = now(); it["tries"] += 1
            if it["cid"] in red:
                res = ex.redeem(it["cid"])
                led.emit(dict(type="redeem", cid=it["cid"], ok=res.get("ok"), tx=res.get("tx"), msg=res.get("msg"), tries=it["tries"]))
                log(f"REDEEM {it['cid'][:12]} ok={res.get('ok')} {res.get('msg') or ''}")
                if res.get("ok"): q.remove(it); continue
            elif it["tries"] > 6:      # not in redeemable positions after ~10 min: already redeemed/claimed elsewhere
                led.emit(dict(type="redeem_not_found", cid=it["cid"])); q.remove(it); continue
            if it["tries"] > 40: led.emit(dict(type="redeem_gave_up", cid=it["cid"])); q.remove(it)
        led.save()

# Background writer so heartbeat/state replace retries never stall the trading loop.
_WLOCK = threading.Lock()
_WPENDING = {}  # path -> obj (latest wins)

def write_json(path, obj):
    """Best-effort atomic JSON write. On Windows, os.replace fails if another process (Tickwise)
    has the destination open, even for reading. Retry briefly, then overwrite in place.
    NEVER raises. Callers that must not wait should use write_json_bg."""
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w") as f:
            json.dump(obj, f); f.flush()
            try: os.fsync(f.fileno())
            except Exception: pass
        for i in range(3):
            try:
                os.replace(tmp, path); return True
            except (PermissionError, OSError):
                time.sleep(0.002 * (i + 1))  # 2,4,6 ms only
        try:
            with open(path, "w") as f:
                json.dump(obj, f)
            try: os.remove(tmp)
            except Exception: pass
            return True
        except Exception:
            try: os.remove(tmp)
            except Exception: pass
            return False
    except Exception:
        return False

def write_json_bg(path, obj):
    "Queue a write; a daemon flushes it. The trading loop never waits on file locks."
    with _WLOCK:
        _WPENDING[path] = obj

def _writer_loop():
    while True:
        time.sleep(0.05)
        with _WLOCK:
            items = list(_WPENDING.items()); _WPENDING.clear()
        for path, obj in items:
            try: write_json(path, obj)
            except Exception: pass

def start_writer():
    t = threading.Thread(target=_writer_loop, name="json-writer", daemon=True)
    t.start()
    return t

def heartbeat(nev, nloop, live_exec=None, wallet=None, state="running"):
    hb = dict(ts=now(), pid=os.getpid(), loops=nloop, last_eval_n=nev, spot_age=round(now() - SPOT.ok, 1) if SPOT.ok else None,
              version=VERSION, equity={n: round(l.equity(), 3) for n, l in LEDG.items()}, state=state)
    if BOOK is not None and BOOK.ok:
        hb["book_age"] = round(now() - BOOK.ok, 2); hb["book_events"] = BOOK.n_evt
    if live_exec is not None:
        st = live_exec.latency_stats()
        if st: hb["post_ms"] = st
    hb["venue"] = VENUE[0]; hb["sizing"] = _SIZING[0]; hb["min_bet_below"] = (CFG or {}).get("MIN_BET_BELOW_EQUITY"); hb["min_entry_price"] = MIN_ENTRY_PX[0]; hb["max_entry_price"] = MAX_ENTRY_PX[0]; hb["fade_opp_ask_max"] = FADE_OPP_ASK[0]; hb["longshot_min_px"] = LONGSHOT_PX[0]; hb["near_strike_min_bp"] = NEAR_STRIKE_BP[0]; hb["guard"] = dict(active=GUARD_ST.get("active"), peak=GUARD_ST.get("peak"), streak=GUARD_ST.get("streak"), reason=GUARD_ST.get("reason"))
    if wallet is not None:
        try:
            hb["wallet_pusd"] = float(wallet)
            hb["wallet_ts"] = now()
        except (TypeError, ValueError):
            pass
    # Sync write so a failed evaluate() or a stuck background writer can never freeze Tickwise on "starting".
    write_json(f"{BASE}/heartbeat.json", hb)

LAST_LOOP = [0.0]
CFG = {}
CFG_FILE = f"{BASE}/config.json"
def load_cfg():
    d = dict(MODE="paper", LIVE_BANKROLL=0.0, LIVE_VARIANT="auto", LIVE_CONFIRM="", LIVE_ONLY=False, LIVE_OVERRIDE_BY_OWNER=None, MAX_LIVE_PER_WINDOW=0, CASH_HALT=False, HALT_FRAC=0, TRADE_UNTIL_MIN_ORDER=True, MIN_BET_BELOW_EQUITY=0, MIN_ENTRY_PRICE=0.0)
    if os.path.exists(CFG_FILE): d.update(json.load(open(CFG_FILE)))
    d["MODE"] = str(d["MODE"]).lower()
    return d

def live_gate(cfg):
    """Return (ok, reason, variant). LIVE refuses to start unless EVERYTHING passes. Never places orders itself."""
    if cfg["MODE"] != "live": return False, "MODE is not live", None
    ov = cfg.get("LIVE_OVERRIDE_BY_OWNER")
    if ov:
        # DOCUMENTED OWNER OVERRIDE of the go-live criterion (replaces GO_LIVE_READY.json). Needs who/quote/ts and an explicit variant.
        if not (isinstance(ov, dict) and ov.get("by") and ov.get("quote") and ov.get("ts")): return False, "LIVE_OVERRIDE_BY_OWNER incomplete (needs by, quote, ts)", None
        if cfg["LIVE_VARIANT"] not in VARIANTS or cfg["LIVE_VARIANT"] == "v0_random_ctl": return False, "override needs an explicit LIVE_VARIANT", None
        var = cfg["LIVE_VARIANT"]
        log(f"OWNER OVERRIDE of go-live criterion by {ov['by']} at {ov['ts']}: {ov['quote']!r}  -> variant {var}")
    else:
        try: rdy = json.load(open(f"{BASE}/GO_LIVE_READY.json"))
        except Exception: return False, "GO_LIVE_READY.json missing: pre-registered criterion not passed", None
        if not rdy.get("ready"): return False, "GO_LIVE_READY.json ready=false", None
        import criterion
        c = criterion.run()
        if not str(c.get("verdict", "")).startswith("GO-LIVE ELIGIBLE"): return False, f"criterion verdict now: {c.get('verdict')}", None
        var = rdy["variant"]
        if cfg["LIVE_VARIANT"] not in ("auto", var): return False, f"LIVE_VARIANT {cfg['LIVE_VARIANT']} != criterion-selected {var}", None
    if cfg.get("LIVE_CONFIRM") != "I_UNDERSTAND_REAL_MONEY": return False, "LIVE_CONFIRM not set", None
    import preflight, fillmodel as _fm
    pf = preflight.run(None, f"{BASE}/preflight.json")
    st = pf.get("steps", {})
    if not pf.get("ok"): return False, f"preflight failed: {pf.get('error') or st}", None
    # Bankroll is the live wallet, never a stale config figure. Never refuse a start
    # because wallet != LIVE_BANKROLL. The only cash gate is "can't cover a min order".
    bal = float(st.get("pusd_balance") or 0)
    if bal < _fm.MIN_ORDER_CASH:
        return False, f"wallet pUSD {bal} < minimum order ${_fm.MIN_ORDER_CASH:.2f} (5 shares / $1 + fees)", None
    # Use the live wallet as the in-memory bankroll. NEVER rewrite config.json
    # (a start loop was overwriting LIVE_BANKROLL every ~10s).
    prev = float(cfg.get("LIVE_BANKROLL") or 0)
    cfg["LIVE_BANKROLL"] = round(bal, 6)
    cfg["CASH_HALT"] = False
    cfg["HALT_FRAC"] = 0
    cfg["TRADE_UNTIL_MIN_ORDER"] = True
    if abs(prev - bal) > 0.001:
        log(f"live_gate: using wallet pUSD {bal:.6f} as bankroll (config had {prev}; config file left unchanged)")
    return True, "ok", var

def set_venue(v, us_fee_rate=None):
    """Swap ONLY the exchange adapter (markets, books, settlement, executor). Strategy/sizing/entry logic is untouched."""
    global market, books, resolution, prewarm_http
    v = "us" if str(v or "").strip().lower() in ("us", "polymarket us", "polymarket.us", "usa") else "international"
    VENUE[0] = v
    if v == "us":
        import venue_us
        if us_fee_rate is not None: venue_us.FEE_RATE = float(us_fee_rate)
        for a in [a for a in ASSETS if a not in venue_us.US_ASSETS]: ASSETS.pop(a)
        market, books, resolution = venue_us.market, venue_us.books, venue_us.resolution
        def prewarm_http():
            for url in (venue_us.GATEWAY + "/v1/markets?limit=1", "https://api.exchange.coinbase.com/products/BTC-USD/ticker"):
                try: S.get(url, timeout=4)
                except Exception: pass
    log(f"VENUE={v} ({'polymarket.us' if v == 'us' else 'polymarket.com'}) assets={','.join(ASSETS)}")
    return v

def main():
    global PAPER_EXEC
    os.nice(19) if hasattr(os, "nice") else None
    open(f"{BASE}/engine.pid", "w").write(str(os.getpid()))
    start_writer()
    # Write a starting heartbeat BEFORE live_gate/preflight so the watchdog
    # does not treat a 15-30s startup as a stuck process and kill us mid-init.
    write_json(f"{BASE}/heartbeat.json", dict(ts=now(), pid=os.getpid(), loops=0, last_eval_n=0, spot_age=None, version=VERSION, state="starting"))
    global CFG
    cfg = load_cfg(); CFG = cfg
    MIN_ENTRY_PX[0] = float(cfg.get("MIN_ENTRY_PRICE") or 0)
    MAX_ENTRY_PX[0] = float(cfg.get("MAX_ENTRY_PRICE") or 0); log(f"CONFIG loaded: MAX_ENTRY_PRICE={MAX_ENTRY_PX[0]:.2f}")
    FADE_OPP_ASK[0] = float(cfg.get("FADE_OPP_ASK_MAX") or 0)
    LONGSHOT_PX[0] = float(cfg.get("LONGSHOT_MIN_PX") or 0)
    NEAR_STRIKE_BP[0] = float(cfg.get("NEAR_STRIKE_MIN_BP") or 0)
    GUARD_CFG.update(enabled=bool(cfg.get("GUARD_ENABLED", True)), dd=float(cfg.get("GUARD_DD_FRAC", 0.20)), streak=int(cfg.get("GUARD_LOSS_STREAK", 4)), recover=float(cfg.get("GUARD_RECOVER_FRAC", 0.90)))
    guard_load(cfg.get("LIVE_VARIANT"))
    log(f"CONFIG loaded: GUARD_ENABLED={GUARD_CFG['enabled']} GUARD_DD_FRAC={GUARD_CFG['dd']:.2f} GUARD_LOSS_STREAK={GUARD_CFG['streak']} GUARD_RECOVER_FRAC={GUARD_CFG['recover']:.2f} (peak {GUARD_ST.get('peak')}, streak {GUARD_ST.get('streak')}, active {GUARD_ST.get('active')}; sizing only, never skips)")
    log(f"CONFIG loaded: LONGSHOT_MIN_PX={LONGSHOT_PX[0]:.2f} NEAR_STRIKE_MIN_BP={NEAR_STRIKE_BP[0]:.2f} (reduce-to-minimum only, never skip)")
    log(f"CONFIG loaded: FADE_OPP_ASK_MAX={FADE_OPP_ASK[0]:.2f}")
    log(f"CONFIG loaded: MIN_BET_BELOW_EQUITY={cfg.get('MIN_BET_BELOW_EQUITY')} MIN_ENTRY_PRICE={MIN_ENTRY_PX[0]:.2f} TRADE_UNTIL_MIN_ORDER={cfg.get('TRADE_UNTIL_MIN_ORDER')} CASH_HALT={cfg.get('CASH_HALT')} HALT_FRAC={cfg.get('HALT_FRAC')} executor=concurrent-post+deferred-ghost presign=tau<=100")
    set_venue(cfg.get("VENUE"), cfg.get("US_FEE_RATE"))
    PAPER_EXEC = executors.PaperExecutor(books, LAT_RANGE)
    live_exec = None
    if cfg["MODE"] == "live":
        ok, why, var = live_gate(cfg)
        if not ok:
            open(f"{BASE}/LIVE_REFUSED.txt", "w").write(f"{time.strftime('%F %T')} live refused: {why}\nSet config.json MODE=paper (or fix) and delete this file to restart.\n")
            log(f"LIVE REFUSED: {why}"); sys.exit(3)
        if VENUE[0] == "us":
            import venue_us
            live_exec = venue_us.USExecutor(venue_us.load_creds(), books_fn=books)
        else:
            import live_creds
            live_exec = executors.LiveExecutor(live_creds.load(), books_fn=books)
        log(f"LIVE MODE enabled: variant {var} bankroll {cfg['LIVE_BANKROLL']}")
    if not cfg.get("LIVE_ONLY"):
        for n in VARIANTS: LEDG[n] = Ledger(n, n, PAPER_EXEC)
    if live_exec:
        LEDG["LIVE_" + var] = Ledger("LIVE_" + var, var, live_exec, mode="live", bankroll=float(cfg["LIVE_BANKROLL"]), base=f"{BASE}/live_ledgers", halt_frac=0)
        if cfg.get("LIVE_OVERRIDE_BY_OWNER"):
            LEDG["LIVE_" + var].emit(dict(type="owner_override", override=cfg["LIVE_OVERRIDE_BY_OWNER"], variant=var, bankroll=cfg["LIVE_BANKROLL"], version=VERSION, cash_halt=False, trade_until="min_order"))
            op = f"{BASE}/live_ledgers/OWNER_OVERRIDE.json"
            cur = {}
            try: cur = json.load(open(op))
            except Exception: pass
            out = dict(cur)
            out.update(cfg["LIVE_OVERRIDE_BY_OWNER"])
            out.update(dict(variant=var, bankroll=cfg["LIVE_BANKROLL"], cash_halt=False, halt_frac=0, trade_until="min_order"))
            if not out.get("started"): out["started"] = time.strftime("%F %T")
            write_json(op, out)
    log(f"engine start pid {os.getpid()} version {VERSION} MODE={cfg['MODE']} MAX_LIVE_PER_WINDOW={int(cfg.get('MAX_LIVE_PER_WINDOW') or 0)} ledgers={list(LEDG)}  (paper ledgers: public endpoints only)")
    global BOOK
    if VENUE[0] != "us":
        BOOK = feeds.BookHub(rest_fn=None, on_tick=kick)
        BOOK.start()
    prewarm_http()
    SPOT.start(); time.sleep(1)
    prewarm_http()
    write_json(f"{BASE}/heartbeat.json", dict(ts=now(), pid=os.getpid(), loops=0, last_eval_n=0, spot_age=None, version=VERSION, state="starting"))
    # self-watchdog: if the main loop stalls >90s (hung socket etc.) dump all stacks to engine.log and exit so the external watchdog restarts us
    import faulthandler
    def _guard():
        while True:
            time.sleep(15)
            if now() - LAST_LOOP[0] > 90:
                try:
                    with open(f"{BASE}/engine.log", "a") as f:
                        f.write(f"{time.strftime('%F %T')} STALL >90s - dumping stacks and exiting\n"); faulthandler.dump_traceback(file=f, all_threads=True)
                except Exception: pass
                os._exit(5)
    LAST_LOOP[0] = now(); threading.Thread(target=_guard, daemon=True).start()
    n = 0; last_settle = 0; last_crit = 0; last_recon = 0; last_redeem = 0; last_lat = 0; last_wallet = 0
    wallet_px = None; nev = 0
    ev_timeout = 0.25 if live_exec else 1.0
    kick()
    while True:
        TICK.wait(timeout=ev_timeout)
        TICK.clear()
        t0 = now()
        try:
            nev = evaluate()
            if now() - last_settle > 15:
                settle(); last_settle = now()
                try: guard_eval()
                except Exception: pass
            # never block the loop with a wallet round trip inside the shared 15-80s entry zone (all 5-min windows end together)
            if live_exec and now() - last_wallet >= 10 and not (212 <= int(now()) % DUR <= 287):
                try:
                    try: wallet_px = live_exec.wallet_balance()
                    except Exception as e1:
                        try: wallet_px = live_exec.wallet_balance()
                        except Exception as e2:
                            raise e2 from e1
                    last_wallet = now()
                    LAST_WALLET[0] = wallet_px
                    funder = (getattr(live_exec, "creds", None) or {}).get("FUNDER")
                    for led in LEDG.values():
                        if led.mode == "live":
                            maybe_adjust_from_activity(led, funder, wallet=wallet_px)
                except Exception as e:
                    last_wallet = now() - 7   # try again in ~3s
                    log(f"wallet poll {type(e).__name__} (after 1 retry): {_scrub_err(e, live_exec)}")
            if live_exec and now() - last_recon > 300:
                last_recon = now()
                for led in LEDG.values():
                    if led.mode == "live":
                        try: led.emit(dict(type="recon", wallet_pusd=wallet_px if wallet_px is not None else live_exec.wallet_balance(), ledger_equity_at_cost=round(led.equity(), 4), ledger_cash=round(led.st["cash"], 4)))
                        except Exception as e: log(f"recon err {type(e).__name__}")
            if live_exec and now() - last_redeem > 60:
                last_redeem = now(); redeem_pass(live_exec)
            if live_exec and now() - last_lat > 60:
                last_lat = now()
                st = live_exec.latency_stats()
                if st: log(f"LATENCY signal-to-post n={st['n']} p50={st['p50']}ms p95={st['p95']}ms last={st['last']}ms")
            if now() - last_crit > 600 and not cfg.get("LIVE_ONLY"):
                last_crit = now()
                try:
                    import criterion; criterion.run()
                except Exception as e: log(f"criterion err {e!r}")
                if os.path.exists(f"{BASE}/live/" + ("poly_us.txt" if VENUE[0] == "us" else "poly_clob.txt")) and cfg["MODE"] != "live":
                    try:
                        import preflight; preflight.run(None, f"{BASE}/preflight.json")
                    except Exception as e: log(f"preflight err {type(e).__name__}")
        except Exception as e:
            if "Access is denied" not in str(e) and "PermissionError" not in type(e).__name__:
                log("loop error: " + "".join(traceback.format_exc().splitlines()[-3:]))
        finally:
            # Always bump loops and write heartbeat, even when evaluate() threw (hist race, file lock, ...).
            n += 1; LAST_LOOP[0] = now()
            try: heartbeat(nev, n, live_exec, wallet=wallet_px, state="running")
            except Exception: pass
        leftover = 0.03 - (now() - t0)
        if leftover > 0: time.sleep(leftover)

if __name__ == "__main__":
    main()
