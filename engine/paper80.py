#!/usr/bin/env python
"""Tickwise late-favorite trader (PAPER by default, optional LIVE).
Rule: anywhere from 50s down to 2s left in a Polymarket 5m crypto Up/Down window, if one side is >=0.70 (book mid) and its spread is <=5c,
buy that side. Limit = best ask + 3c (PAPER80_SLIP), never above PAPER80_PRICE_CAP (default 0.95). One position per market.
Everything else is skipped. Stake = max(exchange minimum, 5% of equity).
PAPER (default): no keys, fills simulated against the real public order book, starting bank PAPER80_BANKROLL (default $10).
LIVE: only when config.json has MODE=live AND LIVE_CONFIRM=I_UNDERSTAND_REAL_MONEY. Orders go through the engine's
existing LiveExecutor (executors.py: FOK BUY with max_price=limit, exchange-confirmed fill amounts, Data API ghost check,
gasless redeem of winners). Bank = real pUSD wallet balance. Every order is gated on: not geoblocked (rechecked before
each window and each order), wallet covers the minimum order, price <= cap, spread <= max.
Settings (config.json, all optional): MODE, LIVE_CONFIRM, LIVE_VARIANT, ENGINE_DIR, PAPER80_BANKROLL, PAPER80_THRESH,
PAPER80_TAU_MAX, PAPER80_TAU_MIN, PAPER80_MAX_SPREAD, PAPER80_STAKE_FRAC, PAPER80_PRICE_CAP, PAPER80_SLIP.
Stop: create STOP or PAPER_STOP in this folder (the trader exits and its keep-alive will not relaunch it).
"""
import os, sys, json, math, time, random, traceback, threading
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
VERSION = "late80-v3-2026-12-03-guard"
LOOPS = [0]; LAST_LAT = [0.0]
def _cfg():
    try:
        with open(os.path.join(BASE, "config.json"), encoding="utf-8-sig") as f: return json.load(f)
    except Exception: return {}
CFG = _cfg()
def _num(k, d, lo, hi):
    try: v = float(CFG.get(k, d))
    except Exception: return d
    return v if lo <= v <= hi else d
BANK0 = _num("PAPER80_BANKROLL", 10.0, 1.0, 1e7)          # starting paper bank, default $10
THRESH = _num("PAPER80_THRESH", 0.70, 0.5, 0.99)           # favorite probability (book mid)
TAU_MAX = _num("PAPER80_TAU_MAX", 50.0, 5.0, 120.0)        # decide only when time left <= this (seconds)
MAX_SPREAD = _num("PAPER80_MAX_SPREAD", 0.05, 0.01, 0.5)   # favored-side bid/ask spread must be <= this
PRICE_CAP = _num("PAPER80_PRICE_CAP", 0.95, 0.5, 0.99)     # never pay more than this per share
SLIP = _num("PAPER80_SLIP", 0.03, 0.0, 0.10)               # FOK limit = best ask + SLIP (capped at PRICE_CAP): room for the book to tick up before the order lands
GUARD_BUF = _num("PAPER80_GUARD_BUF", 0.02, 0.0, 0.10)    # order price ceiling = highest ask level needed for the intended shares + this (never the loose ask+SLIP)
OVERFILL_TOL = 1.05                                          # a confirmed fill above intended shares * this is logged as OVERFILL ALERT
LIVE = str(CFG.get("MODE", "paper")).lower() == "live" and CFG.get("LIVE_CONFIRM") == "I_UNDERSTAND_REAL_MONEY"
VARIANT = str(CFG.get("LIVE_VARIANT") or "late70_tau50")
# Tickwise app layout: live ledgers in live_ledgers/LIVE_<variant>, paper ledgers in v<digit>* folders
LEDGER = f"live_ledgers/LIVE_{VARIANT}" if LIVE else "v70_late70_tau50"
ENGINE_DIR = CFG.get("ENGINE_DIR") or BASE
TAU_MIN = _num("PAPER80_TAU_MIN", 2.0, 0.5, 10.0)   # tiny buffer so an order can still post before the close
STAKE_FRAC = _num("PAPER80_STAKE_FRAC", 0.05, 0.01, 0.5)
MIN_SHARES = 5
MIN_NOTIONAL = 1.0
DEPTH_FRAC = 0.5
LAT = (1.0, 2.5)
DUR = 300
ASSETS = ["btc", "eth", "sol", "xrp", "doge", "bnb", "hype"]
GAMMA = "https://gamma-api.polymarket.com/events"
CLOB = "https://clob.polymarket.com"
TO = (4, 8)
S = requests.Session()
S.headers.update({"User-Agent": "tickwise-paper80/1.0", "Accept": "application/json"})
now = time.time

ALLOWED = [("GET", GAMMA), ("POST", CLOB + "/books"), ("GET", CLOB + "/markets/"), ("GET", CLOB + "/time")]
def guarded_request(method, url, **kw):
    ok = any(method == m and url.startswith(p) for m, p in ALLOWED)
    if not ok or "/order" in url.lower():
        raise RuntimeError(f"PAPER-ONLY guard: blocked {method} {url}")
    return S.request(method, url, timeout=TO, **kw)

def ledger_append(rec):
    os.makedirs(f"{BASE}/{LEDGER}", exist_ok=True)
    with open(f"{BASE}/{LEDGER}/trades.jsonl", "a") as f:
        f.write(json.dumps(dict(rec, ts=round(now(), 3))) + "\n")

def write_app_state(st):
    os.makedirs(f"{BASE}/{LEDGER}", exist_ok=True)
    if not os.path.exists(f"{BASE}/{LEDGER}/trades.jsonl"):     # the app only lists a ledger once trades.jsonl exists
        open(f"{BASE}/{LEDGER}/trades.jsonl", "a").close()
    o = [dict(asset=x["asset"], slug=x["slug"], cid=x["cid"], side=x["side"], avg=x["avg"], shares=x["shares"], cost=x["cost"], fee=x["fee"], end=x["end"]) for x in st["open"]]
    tmp = f"{BASE}/{LEDGER}/state.json.tmp"
    dest = f"{BASE}/{LEDGER}/state.json"
    with open(tmp, "w") as f: json.dump(dict(bankroll=st["bank0"], cash=round(st["cash"], 5), open=o, redeem=[dict(cid=q["cid"], end=q["end"], tries=q["tries"]) for q in st.get("redeem", [])]), f)
    for k in range(8):
        try:
            os.replace(tmp, dest); return
        except PermissionError:
            time.sleep(0.05)      # the app may have state.json open
    try:
        os.replace(tmp, dest)
    except PermissionError:
        log(f"write_app_state: {LEDGER}/state.json in use, will retry next pass")

def log(msg):
    with open(f"{BASE}/engine.log", "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

def emit(rec):
    rec = dict(rec, ts=round(now(), 3), t=time.strftime('%Y-%m-%d %H:%M:%S'), version=VERSION)
    if rec.get("type") == "decision":
        log(f"DECISION {rec.get('asset')} tau={rec.get('tau')} up={rec.get('up_mid')} dn={rec.get('dn_mid')} fav={rec.get('side')}@{rec.get('p_side')} -> {rec.get('action')} {rec.get('reason') or ''}".strip())
    with open(f"{BASE}/paper80_decisions.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")

STATE = f"{BASE}/live80_state.json" if LIVE else f"{BASE}/paper80_state.json"
def load_state():
    try:
        with open(STATE) as f: return json.load(f)
    except Exception:
        return dict(cash=BANK0, bank0=BANK0, open=[], decided=[], realized=0.0, n_trades=0, wins=0, losses=0, created=time.strftime('%Y-%m-%d %H:%M:%S'))
def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(st, f)
    os.replace(tmp, STATE)

def fee_usdc(shares, p, rate):
    f = round(shares * rate * p * (1 - p) + 1e-12, 5)
    return f if f >= 1e-5 else 0.0

def sim_buy(asks, shares, limit, depth_frac=DEPTH_FRAC):
    need = shares; cost = 0.0; lv = []
    for p, sz in asks:
        if p > limit + 1e-9: break
        q = min(need, sz * depth_frac)
        if q <= 0: continue
        lv.append((p, q)); cost += p * q; need -= q
        if need <= 1e-9: return cost, lv
    return None

def size_for(equity, cash, ask, rate, minsz, slip):
    """max(exchange minimum, 5% of equity); reduce while unaffordable; 0 => skip."""
    if ask <= 0 or cash < MIN_NOTIONAL: return 0
    need = max(int(minsz), MIN_SHARES, math.ceil(MIN_NOTIONAL / ask - 1e-12))
    shares = max(need, math.floor(STAKE_FRAC * equity / ask))
    def cost(n): return n * (ask + slip) + fee_usdc(n, min(ask + slip, 0.99), rate)
    while shares >= need and cost(shares) > cash + 1e-9: shares -= 1
    return int(shares) if shares >= need else 0

MK = {}; MK_MISS = {}
def market(a, ws):
    k = (a, ws)
    if k in MK: return MK[k]
    if k in MK_MISS and now() - MK_MISS[k] < 5: return None
    try:
        r = guarded_request("GET", GAMMA, params=dict(slug=f"{a}-updown-5m-{ws}")).json()
        if not r: MK_MISS[k] = now(); return None
        m = r[0]["markets"][0]; tok = json.loads(m["clobTokenIds"]); outs = json.loads(m["outcomes"])
        fs = m.get("feeSchedule") or {}
        MK[k] = dict(asset=a, ws=ws, end=ws + DUR, slug=r[0]["slug"], cid=m["conditionId"],
                     Up=tok[outs.index("Up")], Down=tok[outs.index("Down")],
                     fee=float(fs.get("rate", 0.05 if a == "btc" else 0.01)),
                     tick=float(m.get("orderPriceMinTickSize", 0.01)), minsz=float(m.get("orderMinSize", 5)))
        return MK[k]
    except Exception as e:
        log(f"gamma err {a} {ws} {e!r}"); MK_MISS[k] = now(); return None

def books(tokens):
    out = {}
    if not tokens: return out
    r = guarded_request("POST", CLOB + "/books", json=[{"token_id": x} for x in tokens]).json()
    for b in r:
        asks = sorted([(float(x["price"]), float(x["size"])) for x in b.get("asks", [])])
        bids = sorted([(float(x["price"]), float(x["size"])) for x in b.get("bids", [])], reverse=True)
        out[b["asset_id"]] = dict(asks=asks, bids=bids)
    return out

def prob_of(bk):
    if not bk: return None
    if bk["asks"] and bk["bids"]: return (bk["asks"][0][0] + bk["bids"][0][0]) / 2
    if bk["asks"]: return bk["asks"][0][0]
    if bk["bids"]: return bk["bids"][0][0]
    return None

def mid_of(bk):
    if bk and bk["asks"] and bk["bids"]: return (bk["asks"][0][0] + bk["bids"][0][0]) / 2
    return None

# ------------------------------------------------------------------ LIVE plumbing (unused in paper mode)
EX = [None]; GEO = dict(ts=0.0, blocked=None, country=None); WAL = dict(ts=0.0, pusd=None)
def geo_check(max_age=10.0):
    """True when NOT geoblocked. Fresh check unless the last one is younger than max_age seconds. Fails closed."""
    if now() - GEO["ts"] < max_age and GEO["blocked"] is not None: return not GEO["blocked"]
    prev = GEO["blocked"]
    try:
        g = requests.get("https://polymarket.com/api/geoblock", timeout=6).json()
        GEO.update(ts=now(), blocked=bool(g.get("blocked")), country=g.get("country"))
    except Exception as e:
        GEO.update(ts=now(), blocked=True, country=f"check failed {type(e).__name__}")
    if GEO["blocked"] != prev: log(f"GEO {'BLOCKED - live orders paused' if GEO['blocked'] else 'ok - live orders allowed'} (country {GEO['country']})")
    return not GEO["blocked"]

def geo_ok_cached(max_age=20.0):
    """Non-blocking: uses the background geoblock check. Fails closed if the last check is older than max_age."""
    return GEO["blocked"] is False and now() - GEO["ts"] < max_age

def live_background():
    """Background refresh of geoblock (every 5s) and real wallet balance (every 10s, or right after a fill/settle),
    so the trading scan never waits on these HTTP calls (~0.4-1.3s each over the VPN)."""
    def run():
        while True:
            try: geo_check(max_age=0)
            except Exception: pass
            try:
                if now() - WAL["ts"] > 10: wallet(max_age=0)
            except Exception: pass
            time.sleep(5.0 if WAL["ts"] else 1.0)
    threading.Thread(target=run, daemon=True).start()

def live_exec():
    if EX[0] is not None: return EX[0]
    if ENGINE_DIR not in sys.path: sys.path.insert(0, ENGINE_DIR)
    import executors, live_creds, fillmodel as fm
    class LateFavExecutor(executors.LiveExecutor):
        """Same post/confirm/ghost-check/redeem code as the engine; only the requote is replaced by this strategy's
        price rule: limit = min(best ask + SLIP (3c), PRICE_CAP); size = intent size capped by depth at/below limit."""
        def _fresh_books(self, tokens):
            """ALWAYS a fresh REST read (one POST /books for both tokens); never the scan's cached book."""
            try: return self.books_fn(list(tokens), max_age=0.0, rest=True) or {}
            except TypeError: return self.books_fn(list(tokens)) or {}
        def _requote(self, i):
            return late_requote(i, self._fresh_books, fm)
        def _post_one(self, i):
            t = time.time(); sig = float(i.get("signal_ts") or t)
            try: r = super()._post_one(i)
            except Exception as e:
                log(f"ORDER POST {i.get('asset', '?')} {i.get('side')} {i.get('shares')}sh lim {i.get('limit')} decision->post {(t - sig) * 1000:.0f}ms REJECTED {type(e).__name__}: Order rejected (no fill), no money spent"); raise
            ok = isinstance(r, dict) and bool(r.get("success"))
            if ok:
                try: overfill_check(i.get("asset", "?"), i.get("side"), i.get("shares"), r.get("takingAmount"), r.get("makingAmount"), "exchange_response")
                except Exception: pass
            msg = "" if ok else " " + str((r.get("errorMsg") if isinstance(r, dict) else r) or "")[:80]
            log(f"ORDER POST {i.get('asset', '?')} {i.get('side')} {i.get('shares')}sh lim {i.get('limit')} decision->post {(t - sig) * 1000:.0f}ms post_rtt {(time.time() - t) * 1000:.0f}ms {'ACCEPTED' if ok else 'REJECTED' + msg}")
            return r
    def bf(tokens, max_age=None, rest=None): return books(tokens)
    EX[0] = LateFavExecutor(live_creds.load(), books_fn=bf)
    return EX[0]

def wallet(max_age=20.0):
    if now() - WAL["ts"] < max_age and WAL["pusd"] is not None: return WAL["pusd"]
    try: WAL.update(pusd=float(live_exec().wallet_balance()), ts=now())
    except Exception as e: log(f"wallet read err {type(e).__name__}"); WAL["ts"] = now()
    return WAL["pusd"]

def redeem_pass(st):
    q = st.get("redeem") or []
    if not q or EX[0] is None: return
    due = [it for it in q if now() >= it["end"] + 45 and now() - it["last"] >= 90]
    if not due: return
    try: red = {r["cid"] for r in EX[0].redeemable_cids()}
    except Exception as e: log(f"redeem list err {type(e).__name__}"); return
    for it in due:
        it["last"] = now(); it["tries"] += 1
        if it["cid"] in red:
            res = EX[0].redeem(it["cid"])
            ledger_append(dict(type="redeem", cid=it["cid"], ok=res.get("ok"), tx=res.get("tx"), msg=res.get("msg"), tries=it["tries"]))
            log(f"REDEEM {it['cid'][:12]} ok={res.get('ok')} {res.get('msg') or ''}")
            if res.get("ok"): q.remove(it); WAL["ts"] = 0; continue
        elif it["tries"] > 6:
            ledger_append(dict(type="redeem_not_found", cid=it["cid"])); q.remove(it); continue
        if it["tries"] > 40: ledger_append(dict(type="redeem_gave_up", cid=it["cid"])); q.remove(it)
    save_state(st); write_app_state(st)

import collections
SCAN = dict(ts=0.0, bk={})   # when the current scan's books came back, and those books (for the zero-refetch first post)
WINS = dict(ws=None, done=set(), tries={}, last={}, gate_logged=set(), gates=collections.Counter(), sel={})
SEL_LOCK = threading.RLock()  # selector state is touched from the scan thread and from executor retry threads

def favored_side(up, dn):
    """Return (side, fav_prob) using the same mid/one-sided book rule as decide()."""
    pu, pd = prob_of(up), prob_of(dn)
    if pu is None and pd is None: return None, None
    if pu is None: pu = 1 - pd
    if pd is None: pd = 1 - pu
    return (("Up", pu) if pu >= pd else ("Down", pd))

def selector_lock(asset, reason, msg):
    info = WINS.setdefault("sel", {}).setdefault(asset, {})
    info["locked"] = True
    info["lock_reason"] = reason
    if not info.get("lock_logged"):
        info["lock_logged"] = True
        log(msg)

def selector_allow(asset, side, fav, ask):
    """Re-attempts (after a reject/no-fill, including later scans and in-executor retries) are unlimited
    while the same side is still favored, fav >= THRESH, fav has not dropped versus the previous attempt,
    and the usual tau/spread/cap gates still pass. The moment fav weakens or flips, lock the coin for
    the rest of the window. A rising fav on the right side may follow the ask up to PRICE_CAP. If fav
    is flat, a higher limit than prev_ask+SLIP is skip retry_chase (this scan only; not a window lock)."""
    with SEL_LOCK:
        info = WINS.setdefault("sel", {}).get(asset)
        if info and info.get("locked"):
            return False, info.get("lock_reason") or "retry_weakening"
        if not info or not info.get("attempted"):
            return True, None
        prev_fav = float(info["prev_fav"]); prev_ask = float(info["prev_ask"]); prev_side = info["side"]
        if side != prev_side:
            selector_lock(asset, "retry_weakening",
                          f"skip retry_weakening {asset} flipped {prev_side}->{side} prev_fav={prev_fav:.3f} now={fav:.3f}")
            return False, "retry_weakening"
        if fav < THRESH - 1e-12:
            selector_lock(asset, "retry_weakening",
                          f"skip retry_weakening {asset} {side} fav {fav:.3f} below thresh {THRESH:.2f} (prev {prev_fav:.3f})")
            return False, "retry_weakening"
        if fav + 1e-12 < prev_fav:
            selector_lock(asset, "retry_weakening",
                          f"skip retry_weakening {asset} {side} fav {fav:.3f} < prev {prev_fav:.3f}")
            return False, "retry_weakening"
        limit = min(PRICE_CAP, round(float(ask) + SLIP, 4))
        if fav <= prev_fav + 1e-12:
            cap_lim = min(PRICE_CAP, round(prev_ask + SLIP, 4))
            if limit > cap_lim + 1e-12:
                log(f"skip retry_chase {asset} {side} lim {limit} > {cap_lim} with flat fav {fav:.3f}")
                return False, "retry_chase"
        return True, None

def record_attempt(asset, side, fav, ask):
    with SEL_LOCK:
        info = WINS.setdefault("sel", {}).setdefault(asset, {})
        if not info.get("attempted"):
            info.update(side=side, first_fav=float(fav), first_ask=float(ask), attempted=True)
        info.update(prev_fav=float(fav), prev_ask=float(ask), n=info.get("n", 0) + 1)

def overfill_check(asset, side, intended, filled, cost, src):
    """Backstop: a confirmed fill larger than the intended share count (price collapsed between check and fill) is logged loudly."""
    try: intended = float(intended); filled = float(filled)
    except Exception: return False
    if intended > 0 and filled > intended * OVERFILL_TOL + 1e-9:
        log(f"OVERFILL ALERT {asset} {side} intended {intended:g}sh but filled {filled:g}sh (x{filled / intended:.2f}) cost {cost} via {src}")
        return True
    return False

def late_requote(i, fetch, fm):
    """Pre-post gate + sizing for one buy attempt (first post AND every retry). Returns ((shares, limit, ask), asks) or (None, asks).
    1. Fresh book for the favored token (and its pair) every time - never the scan's cached book.
    2. Recheck: favored token's best ask below THRESH, or the favorite flipped -> `skip recheck_below_thresh`, coin locked for the window.
    3. Retries (not the first post) additionally face the selector (weakening/flip/chase) and the tau window, as before.
    4. Share guard: the order is priced at the highest ask level needed for the intended shares + GUARD_BUF (not ask+3c), so the
       dollar amount the exchange spends (shares*limit) buys ~the intended shares; an overfill >5% is logged loudly after the fact."""
    pre = i.pop("pre_book", None)
    first = bool(pre and time.time() - pre["ts"] < 3.0)
    token = i["token"]; other = i.get("other_token"); asset = i.get("asset"); intent_side = i.get("side")
    try: bks = fetch([token] + ([other] if other else [])) or {}
    except Exception as e:
        log(f"REQUOTE_REJECT {asset or '?'} fresh_book_err {type(e).__name__}"); return None, []
    bk = bks.get(token) or {}
    asks = bk.get("asks") or []; bids = bk.get("bids") or []
    def rej(why): log(f"REQUOTE_REJECT {asset or '?'} {why} (fresh book)"); return None, asks
    if not asks: return rej("no asks")
    ask = float(asks[0][0])
    ob = bks.get(other) if other else None
    side_now = fav = None
    if other and ob is not None and intent_side:
        this_bk = dict(asks=asks, bids=bids)
        up_bk, dn_bk = (this_bk, ob) if intent_side == "Up" else (ob, this_bk)
        side_now, fav = favored_side(up_bk, dn_bk)
    elif other and ob is None and intent_side:
        return rej("other_book_missing")
    if asset:
        if side_now is not None and side_now != intent_side:
            selector_lock(asset, "recheck_below_thresh",
                          f"skip recheck_below_thresh {asset} favorite flipped {intent_side}->{side_now} before post (best ask {ask:.3f}, fav {fav:.3f})")
            return rej("recheck_flipped")
        if ask < THRESH - 1e-9:
            selector_lock(asset, "recheck_below_thresh",
                          f"skip recheck_below_thresh {asset} {intent_side} best ask {ask:.3f} < {THRESH:.2f} before post (was decided at {float(i.get('p_side') or 0):.3f})")
            return rej("recheck_below_thresh")
    if not first:
        mkt_end = i.get("mkt_end")
        if mkt_end is not None:
            tau = float(mkt_end) - time.time()
            if tau > TAU_MAX + 0.5: return rej(f"too_early tau {tau:.1f}")
            if tau < TAU_MIN: return rej(f"under_{TAU_MIN:g}s_left")
        if asset and other and intent_side:
            if side_now is None or fav is None: return rej("empty_book")
            ok, why = selector_allow(asset, side_now, fav, ask)
            if not ok: return rej(why)
            record_attempt(asset, side_now, fav, ask)
    if ask > PRICE_CAP + 1e-9: return rej(f"ask {ask} above cap")
    if bids and ask - float(bids[0][0]) > MAX_SPREAD + 1e-9: return rej(f"spread {ask - float(bids[0][0]):.2f} too wide")
    limit = min(PRICE_CAP, round(ask + SLIP, 4))
    cap = math.floor(fm.depth_at_or_below(asks, limit) + 1e-9)
    shares = min(int(i["shares"]), cap)
    if shares < max(MIN_SHARES, int(i.get("minsz", 5))) or not fm.valid_order(shares, limit): return rej(f"depth {cap}sh at or below {limit}")
    # share guard: price ceiling = highest level the intended shares actually reach + GUARD_BUF
    need = float(shares); top = ask
    for pr, sz in sorted(asks):
        if pr > limit + 1e-9: break
        top = pr; need -= sz
        if need <= 1e-9: break
    glimit = min(limit, round(top + GUARD_BUF, 4))
    if glimit >= ask and fm.valid_order(shares, glimit): limit = glimit
    return (int(shares), float(limit), ask), asks

def finalize_window(st):
    """One decision record per market per window: emit the last skip reason for markets that were never traded."""
    ws = WINS["ws"]
    if ws is None: return
    n_skip = 0
    for a, rec in WINS["last"].items():
        if a in WINS["done"]: continue
        emit(dict(rec, action="skip")); n_skip += 1
    g = " ".join(f"{k}={v}" for k, v in WINS["gates"].most_common())
    log(f"ws={ws} window closed: traded={len(WINS['done'])} skipped={n_skip} open={len(st['open'])} bank={st['cash']:.2f} | gate hits across scans: {g}")
    WINS.update(ws=None, done=set(), tries={}, last={}, gate_logged=set(), gates=collections.Counter(), sel={})

def gate_note(ws, key, msg):
    if key not in WINS["gate_logged"]:
        WINS["gate_logged"].add(key); log(f"ws={ws}: {msg}")

LAT_LOG = []   # (signal_to_post_ms, post_to_fill_ms)
POST_LOCK = threading.Lock()
RESERVED = [0.0]          # cash reserved for in-flight orders (not yet confirmed)
INFLIGHT = set()          # assets with a live order currently posting
BATCH_THREADS = []        # so tests (and wait_live_batches) can join

def wait_live_batches(timeout=30):
    for t in list(BATCH_THREADS):
        t.join(timeout=timeout)
    BATCH_THREADS[:] = [t for t in BATCH_THREADS if t.is_alive()]

def presign(cands_pre):
    """Pre-sign FOK templates for near-qualifying setups in a background thread so the post itself is one HTTP call."""
    ex = EX[0]
    if ex is None or not cands_pre: return
    def run():
        for token, sh, limit in cands_pre:
            try: ex.refresh_template(token, sh, limit)
            except Exception: pass
    threading.Thread(target=run, daemon=True).start()

def live_batch(st, ws, cands):
    """Size every qualifying market against the live wallet (strongest favorite first, cash reserved
    up front), then post them all at once. execute() already fires one thread per order; this function
    also returns immediately so a slow fill confirmation cannot delay the next coin on the same or the
    next scan."""
    batch = []
    with POST_LOCK:
        budget = st["cash"]
        for p, m, side, ask, rec in cands:
            a = m["asset"]
            if a in INFLIGHT or a in WINS["done"]: continue
            WINS["tries"][a] = WINS["tries"].get(a, 0) + 1
            record_attempt(a, side, p, ask)
            limit = min(PRICE_CAP, round(ask + SLIP, 4)); slip = max(0.0, limit - ask)
            sh = size_for(st["cash"], budget, ask, m["fee"], m["minsz"], slip)
            if sh <= 0:
                WINS["last"][a] = dict(rec, reason="insufficient_cash_for_min_order", ask=ask, cash=round(budget, 4)); continue
            reserved = sh * limit + fee_usdc(sh, limit, m["fee"])
            budget -= reserved
            RESERVED[0] += reserved
            INFLIGHT.add(a)
            # executor retries a rejected FOK only while its own tau >= 12s; give it end+10 so retries run down to ~2s left
            other = m["Down"] if side == "Up" else m["Up"]
            batch.append((p, m, side, ask, rec, sh, limit, reserved, dict(token=m[side], cid=m["cid"], side=side, end=m["end"] + 10, mkt_end=m["end"], other_token=other, rate=m["fee"], tick=m["tick"], minsz=m["minsz"],
                          shares=sh, limit=limit, p_side=p, edge=0.0, cash=budget, equity=st["cash"], signal_ts=SCAN["ts"], neg_risk=False,
                          asset=a, pre_book=(lambda b: dict(asks=b["asks"], bids=b["bids"], ts=SCAN["ts"]) if b else None)(SCAN["bk"].get(m[side])))))
    if not batch: return
    if not geo_ok_cached():
        with POST_LOCK:
            for b in batch:
                WINS["last"][b[1]["asset"]] = dict(b[4], reason="geoblocked")
                RESERVED[0] = max(0.0, RESERVED[0] - b[7]); INFLIGHT.discard(b[1]["asset"])
        return
    t_exec = now()
    def run():
        try: res = live_exec().execute([b[8] for b in batch])
        except Exception as e: res = [dict(ok=False, reason=f"post error {type(e).__name__}")] * len(batch)
        _finish_live_batch(st, ws, batch, res, t_exec)
    th = threading.Thread(target=run, daemon=True, name="live_batch")
    BATCH_THREADS.append(th); th.start()

def _finish_live_batch(st, ws, batch, res, t_exec):
    with POST_LOCK:
        WAL["ts"] = 0
        for (p, m, side, ask, rec, sh, limit, reserved, intent), r in zip(batch, res):
            a = m["asset"]
            RESERVED[0] = max(0.0, RESERVED[0] - reserved)
            INFLIGHT.discard(a)
            if not r or not r.get("ok"):
                rsn = (r or {}).get("reason") or "Order rejected (no fill), no money spent"
                if "exception" in str(rsn).lower() or "requestrejected" in str(rsn).lower() or rsn.startswith("post error"):
                    rsn = "Order rejected (no fill), no money spent"
                emit(dict(rec, action="no_fill", reason=rsn, shares=sh, limit=limit, ask=ask))
                ledger_append(dict(type="miss", asset=a, slug=m["slug"], cid=m["cid"], side=side, dec_ask=ask, shares=sh, reason=rsn))
                log(f"LIVE NO_FILL {a} {side} {sh}sh lim {limit} tau {m['end']-now():.1f} (decision tau {rec.get('tau')}, books->execute {(t_exec - SCAN['ts']) * 1000:.0f}ms, execute {(now() - t_exec) * 1000:.0f}ms): {rsn}")
                WINS["last"][a] = dict(rec, reason="no_fill"); continue
            fsh = float(r["shares"]); cost = float(r["cost"]); fee = float(r.get("fee") or 0)
            try: overfill_check(a, side, sh, fsh, round(cost, 4), "confirmed_fill")
            except Exception: pass
            st["cash"] = max(0.0, st["cash"] - cost - fee)
            pos = dict(pid=f"{m['slug']}:{side}", asset=a, slug=m["slug"], cid=m["cid"], ws=ws, end=m["end"], side=side,
                       shares=fsh, cost=round(cost, 5), fee=round(fee, 5), avg=round(cost / fsh, 5), p_side=round(p, 4), tau=round(m["end"] - now(), 2),
                       order_id=r.get("order_id"), est=bool(r.get("est")))
            st["open"].append(pos); st["n_trades"] += 1; WINS["done"].add(a)
            s2p = r.get("post_ms"); p2f = None
            try: p2f = round(float(r.get("latency")) * 1000.0, 1)
            except Exception: pass
            LAT_LOG.append((s2p, p2f))
            ledger_append(dict(type="open", asset=a, slug=m["slug"], cid=m["cid"], side=side, avg=pos["avg"], shares=fsh, cost=pos["cost"], fee=pos["fee"], end=m["end"], pid=pos["pid"], p_side=pos["p_side"], tau=pos["tau"], order_id=pos["order_id"], est=pos["est"], limit=limit, signal_to_post_ms=s2p, decision_to_confirm_ms=p2f))
            emit(dict(rec, action="BUY_LIVE", shares=fsh, limit=limit, avg=pos["avg"], cost=pos["cost"], fee=pos["fee"], order_id=pos["order_id"], confirmed_by=("data_api_activity" if pos["est"] else "exchange_response"), signal_to_post_ms=s2p, decision_to_confirm_ms=p2f))
            log(f"LIVE FILL {a} {side} {fsh:g}@{cost/fsh:.3f} lim {limit} order {str(pos['order_id'])[:12]} confirmed_by={'data_api' if pos['est'] else 'exchange'} p={p:.3f} tau {pos['tau']:.1f} signal->post {s2p}ms decision->confirmed {p2f}ms")
        save_state(st); write_app_state(st)

def decide(st, ws):
    """Scanned repeatedly from TAU_MAX (50s) down to TAU_MIN (2s) left. Takes a qualifying market the first time it
    qualifies (either side, Up or Down, whichever is >= THRESH); at most one position per market."""
    if WINS["ws"] != ws:
        finalize_window(st); WINS["ws"] = ws
    mkts = [m for m in (market(a, ws) for a in ASSETS) if m and m["asset"] not in WINS["done"] and m["asset"] not in INFLIGHT]
    if not mkts: return
    if LIVE:
        if not geo_ok_cached():
            gate_note(ws, "geo", f"skipping - geoblocked or geo check stale ({GEO['country']}), no live orders"); return
        bal = WAL["pusd"]
        if bal is None:
            gate_note(ws, "wal", "skipping - wallet balance unavailable"); return
        st["cash"] = bal
        if bal < 1.10:
            gate_note(ws, "low", f"skipping - wallet ${bal:.2f} below minimum order"); return
    try: bk = books([m[s] for m in mkts for s in ("Up", "Down")])
    except Exception as e:
        gate_note(ws, "books", f"books err {type(e).__name__}"); return
    SCAN.update(ts=now(), bk=bk)
    cands = []; PRE = []
    for m in mkts:
        tau = m["end"] - now()
        up, dn = bk.get(m["Up"]), bk.get(m["Down"])
        mu, md = mid_of(up), mid_of(dn)
        rec = dict(type="decision", asset=m["asset"], slug=m["slug"], cid=m["cid"], ws=ws, tau=round(tau, 2),
                   up_mid=mu and round(mu, 4), dn_mid=md and round(md, 4),
                   up_ask=up["asks"][0][0] if up and up["asks"] else None, dn_ask=dn["asks"][0][0] if dn and dn["asks"] else None)
        def skip(reason, **kw):
            WINS["last"][m["asset"]] = dict(rec, reason=reason, **kw); WINS["gates"][reason.split("_0")[0]] += 1
        # probability per side: book mid when two-sided, else the best ask (or bid) of a one-sided book
        pu, pd = prob_of(up), prob_of(dn)
        if pu is None and pd is None: skip("empty_book"); continue
        if pu is None: pu = 1 - pd
        if pd is None: pd = 1 - pu
        # favored side: whichever side is higher - Up OR Down, no direction filter
        side, p = ("Up", pu) if pu >= pd else ("Down", pd)
        rec.update(side=side, p_side=round(p, 4))
        if tau > TAU_MAX + 0.5: skip("too_early"); continue
        if tau < TAU_MIN: skip(f"under_{TAU_MIN:g}s_left"); continue
        if LIVE and p >= THRESH - 0.05:
            sb0 = bk.get(m[side])
            if sb0 and sb0["asks"] and sb0["asks"][0][0] <= PRICE_CAP:
                a0 = sb0["asks"][0][0]; lim0 = min(PRICE_CAP, round(a0 + SLIP, 4))
                n0 = size_for(st["cash"], st["cash"], a0, m["fee"], m["minsz"], max(0.0, lim0 - a0))
                if n0 > 0: PRE.append((m[side], n0, lim0))
        if p < THRESH: skip(f"below_{THRESH:.2f}"); continue
        sb = bk.get(m[side])
        if not sb or not sb["asks"]: skip("no_ask_on_favored_side"); continue
        if sb["bids"] and sb["asks"][0][0] - sb["bids"][0][0] > MAX_SPREAD + 1e-9:
            skip("wide_spread", bid=sb["bids"][0][0], ask=sb["asks"][0][0]); continue
        ask = sb["asks"][0][0]
        if ask > PRICE_CAP + 1e-9: skip(f"ask_above_cap_{PRICE_CAP:.2f}", ask=ask); continue
        if any(o["cid"] == m["cid"] for o in st["open"]): WINS["done"].add(m["asset"]); continue
        ok, why = selector_allow(m["asset"], side, p, ask)
        if not ok: skip(why); continue
        cands.append((p, m, side, ask, rec))
    cands.sort(key=lambda x: -x[0])   # strongest favorite first
    if LIVE and PRE and not cands: presign(PRE)
    if LIVE:
        live_batch(st, ws, cands); return
    for p, m, side, ask, rec in cands:
        a = m["asset"]; WINS["tries"][a] = WINS["tries"].get(a, 0) + 1; record_attempt(a, side, p, ask)
        eq = st["cash"] + sum(o["cost"] + o["fee"] for o in st["open"])
        limit = min(PRICE_CAP, round(ask + SLIP, 4)); slip = max(0.0, limit - ask)
        sh = size_for(eq, st["cash"], ask, m["fee"], m["minsz"], slip)
        if sh <= 0:
            WINS["last"][a] = dict(rec, reason="insufficient_cash_for_min_order", ask=ask, cash=round(st["cash"], 4)); continue
        # PAPER: simulated latency, then re-fetch the book and FOK at decision ask + SLIP (capped)
        time.sleep(random.uniform(*LAT))
        try: b2 = books([m[side]]).get(m[side])
        except Exception as e:
            WINS["last"][a] = dict(rec, reason=f"refetch_err {type(e).__name__}"); continue
        res = sim_buy(b2["asks"], sh, limit) if b2 else None
        if not res:
            emit(dict(rec, action="no_fill", reason="fok_not_filled", shares=sh, limit=limit, ask=ask)); ledger_append(dict(type="miss", asset=a, slug=m["slug"], cid=m["cid"], side=side, dec_ask=ask, shares=sh, reason="Missed fill, price moved")); log(f"NO_FILL {a} {side} {sh}sh lim {limit}")
            WINS["last"][a] = dict(rec, reason="no_fill"); continue
        cost, lv = res; fee = fee_usdc(sh, limit, m["fee"])
        if cost + fee > st["cash"] + 1e-9:
            WINS["last"][a] = dict(rec, reason="insufficient_cash_after_fill_calc"); continue
        st["cash"] -= cost + fee
        pos = dict(pid=f"{m['slug']}:{side}", asset=a, slug=m["slug"], cid=m["cid"], ws=ws, end=m["end"], side=side,
                   shares=sh, cost=round(cost, 5), fee=round(fee, 5), avg=round(cost / sh, 5), p_side=round(p, 4), tau=round(m["end"] - now(), 2))
        st["open"].append(pos); st["n_trades"] += 1; save_state(st); WINS["done"].add(a)
        ledger_append(dict(type="open", asset=a, slug=m["slug"], cid=m["cid"], side=side, avg=pos["avg"], shares=sh, cost=pos["cost"], fee=pos["fee"], end=m["end"], pid=pos["pid"], p_side=pos["p_side"], tau=pos["tau"])); write_app_state(st)
        emit(dict(rec, action="BUY_PAPER", shares=sh, limit=limit, avg=pos["avg"], cost=pos["cost"], fee=pos["fee"], levels=lv, cash_after=round(st["cash"], 4)))
        log(f"PAPER FILL {a} {side} {sh}@{cost/sh:.3f} fee {fee:.4f} p={p:.3f} tau {pos['tau']:.1f} cash {st['cash']:.2f}")

def resolution(cid):
    try:
        c = guarded_request("GET", f"{CLOB}/markets/{cid}").json()
        win = [x["outcome"] for x in c.get("tokens", []) if x.get("winner")]
        if win: return win[0]
    except Exception as e: log(f"res err {e!r}")
    return None

def settle(st):
    t = now()
    for o in list(st["open"]):
        if t < o["end"] + 20: continue
        if o.get("_next", 0) > t: continue
        out = resolution(o["cid"])
        if out is None:
            o["_next"] = t + 10
            if t > o["end"] + 3600:
                st["open"].remove(o); st["cash"] += o["cost"] + o["fee"]
                emit(dict(type="void", pid=o["pid"], slug=o["slug"])); log(f"VOID {o['slug']}")
                save_state(st)
            continue
        win = (o["side"] == out); pay = o["shares"] * (1.0 if win else 0.0)
        pnl = pay - o["cost"] - o["fee"]
        st["open"].remove(o); st["realized"] = round(st["realized"] + pnl, 5)
        if LIVE:
            if win: st.setdefault("redeem", []).append(dict(cid=o["cid"], end=o["end"], tries=0, last=0))
            WAL["ts"] = 0   # real balance is re-read from the exchange; winnings arrive after redeem
        else:
            st["cash"] += pay
        st["wins" if win else "losses"] += 1; save_state(st)
        ledger_append(dict(type="settle", asset=o["asset"], slug=o["slug"], cid=o["cid"], side=o["side"], outcome=out, win=win, shares=o["shares"], cost=o["cost"], fee=o["fee"], pnl=round(pnl, 5), pid=o["pid"])); write_app_state(st)
        emit(dict(type="settle", asset=o["asset"], slug=o["slug"], side=o["side"], outcome=out, win=win, shares=o["shares"], avg=o["avg"],
                  cost=o["cost"], fee=o["fee"], pnl=round(pnl, 5), p_side=o["p_side"], tau=o["tau"], cash_after=round(st["cash"], 4),
                  realized_total=st["realized"], record=f"{st['wins']}W-{st['losses']}L"))
        log(f"SETTLE {'LIVE' if LIVE else 'PAPER'} (CLOB resolution) {o['asset']} {o['side']} out={out} pnl {pnl:+.3f} cash {st['cash']:.2f} ({st['wins']}W-{st['losses']}L)")

def _pid_alive(pid):
    try:
        if os.name == "nt":
            import subprocess
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
            return f'"{pid}"' in r and "python" in r.lower()
        os.kill(pid, 0); return True
    except Exception:
        return False

def lock_single():
    """One trader at a time: refuse if another paper80 is alive, or if the main engine is running in this folder."""
    for name in ("paper80.pid", "engine.pid"):
        pf = os.path.join(BASE, name)
        try: old = int(open(pf).read().strip())
        except (FileNotFoundError, ValueError): continue
        if old != os.getpid() and _pid_alive(old):
            print(f"{name} points at a live process ({old}); not starting a second trader"); sys.exit(0)
    open(os.path.join(BASE, "paper80.pid"), "w").write(str(os.getpid()))

HB = dict(st=None, state="starting")
def hb(st=None, state=None):
    """Heartbeat for the Tickwise app (heartbeat.json: ts/pid/state/wallet_pusd; engine.pid). The app shows RUNNING while
    the heartbeat is < 60s old and the pid is alive; the wallet pill is green while wallet_ts is < 30s old."""
    st = st or HB["st"]; state = state or HB["state"]
    LOOPS[0] += 1
    try:
        h = dict(ts=now(), pid=os.getpid(), loops=LOOPS[0], spot_age=0, version=VERSION, last_eval_n=len(ASSETS), state=state, mode="live" if LIVE else "paper")
        if LIVE and WAL["pusd"] is not None: h.update(wallet_pusd=round(WAL["pusd"], 6), wallet_ts=WAL["ts"] or now(), geoblocked=GEO["blocked"])
        tmp = f"{BASE}/heartbeat.json.tmp"
        with open(tmp, "w") as f: json.dump(h, f)
        for k in range(5):
            try: os.replace(tmp, f"{BASE}/heartbeat.json"); break
            except PermissionError: time.sleep(0.05)      # the app may be reading it
        with open(f"{BASE}/engine.pid", "w") as f: f.write(str(os.getpid()))
        if st is not None:
            with open(f"{BASE}/paper80_status.json", "w") as f:
                json.dump(dict(state=state, mode="LIVE" if LIVE else "PAPER", version=VERSION, pid=os.getpid(), t=time.strftime('%Y-%m-%d %H:%M:%S'), cash=round(st["cash"], 4),
                               open=len(st["open"]), trades=st["n_trades"], record=f"{st['wins']}W-{st['losses']}L", realized=st["realized"]), f)
    except Exception: pass

def hb_thread():
    """Dedicated 2s heartbeat, independent of the trading loop and of any network wait."""
    def run():
        while True:
            hb(); time.sleep(2.0)
    threading.Thread(target=run, daemon=True).start()

def stop_requested():
    return os.path.exists(f"{BASE}/STOP") or os.path.exists(f"{BASE}/PAPER_STOP")

def main():
    if stop_requested():
        print("STOP/PAPER_STOP present; not starting"); return
    lock_single()
    hb_thread()                       # heartbeat from the first second, before any network setup
    st = load_state(); HB["st"] = st
    if LIVE:
        live_exec(); geo_check(max_age=0); bal = wallet(max_age=0); live_background()
        if bal is not None:
            st["cash"] = bal          # always size from the live wallet; state cash can lag until a redeem
            if not st.get("n_trades") and not st.get("live_started"):
                st.update(bank0=bal, live_started=time.strftime('%Y-%m-%d %H:%M:%S'))
    save_state(st); write_app_state(st); HB["state"] = "running"
    if LIVE and WAL["pusd"] is not None: ledger_append(dict(type="recon", wallet_pusd=round(WAL["pusd"], 6), note="trader start: wallet read from the exchange"))
    log(f"START {VERSION} {'LIVE (real money)' if LIVE else 'PAPER'} pid={os.getpid()} bank={st['cash']:.2f} open={len(st['open'])} rule: fav>={THRESH} tau<={TAU_MAX}s spread<={MAX_SPREAD} limit=ask+{SLIP:g} cap {PRICE_CAP} stake=max(min order,{STAKE_FRAC:.0%})"
        + (f" geoblocked={GEO['blocked']} ({GEO['country']}) wallet={WAL['pusd']}" if LIVE else ""))
    last_hb = 0
    while True:
        try:
            t = now(); ws = int(t // DUR) * DUR; tau = ws + DUR - t
            if stop_requested():
                log("STOP file present -> exiting"); HB["state"] = "stopped"; hb(st, "stopped"); return
            if tau <= 60 and tau > TAU_MAX:
                for a in ASSETS: market(a, ws)      # prewarm market metadata
            if TAU_MIN <= tau <= TAU_MAX:
                decide(st, ws)
            elif WINS["ws"] is not None and (WINS["ws"] != ws or tau < TAU_MIN):
                finalize_window(st)
            settle(st)
            if LIVE: redeem_pass(st)
            if LIVE and EX[0] is not None and now() - LAST_LAT[0] > 600:
                LAST_LAT[0] = now(); ls = EX[0].latency_stats()
                log(f"LATENCY signal-to-post n={ls['n']} p50={ls['p50']}ms p95={ls['p95']}ms; clob warm rtt {EX[0].warm_rtt}ms" if ls else f"LATENCY no orders yet; clob warm rtt {EX[0].warm_rtt}ms")
            if len(MK) > 200:
                for k in [k for k in MK if k[1] < ws - 900]: MK.pop(k, None)
        except Exception:
            log("loop error: " + " | ".join(traceback.format_exc().splitlines()[-3:]))
            time.sleep(1)
        # idle until the entry window opens; scan the books every ~0.15s (+ REST round trip) inside it
        t = now(); tau = (int(t // DUR) * DUR + DUR) - t
        time.sleep(max(0.05, min(1.0, tau - TAU_MAX - 0.02)) if tau > TAU_MAX + 0.1 else 0.15)

if __name__ == "__main__":
    main()