#!/usr/bin/env python
"""Tickwise PAPER-ONLY late-favorite trader (standalone, no keys, no orders).
Rule: with <=20s left in a Polymarket 5m crypto Up/Down window, if one side is >=0.80 (book mid) and its spread is <=5c,
buy that side (simulated against the real public order book). Everything else is skipped.
Default paper bank $10 (config PAPER80_BANKROLL); stake = max(exchange minimum, 5% of equity).
Settings (all optional, in config.json): PAPER80_BANKROLL, PAPER80_THRESH, PAPER80_TAU_MAX, PAPER80_MAX_SPREAD, PAPER80_STAKE_FRAC.

SAFETY: no wallet, no keys, no credential files, no py_clob_client, no order endpoints. All HTTP goes through
guarded_request(), which only allows public READ endpoints (gamma events GET, CLOB /books POST-read, CLOB /markets GET).
Fills are simulated against the real public order book.
"""
import os, sys, json, math, time, random, traceback
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
VERSION = "paper80-v1-2026-12-03"
LEDGER = "v80_late80_tau20"   # Tickwise app lists paper ledgers named v<digit>*
LOOPS = [0]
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
THRESH = _num("PAPER80_THRESH", 0.80, 0.5, 0.99)           # favorite probability (book mid)
TAU_MAX = _num("PAPER80_TAU_MAX", 20.0, 5.0, 120.0)        # decide only when time left <= this (seconds)
MAX_SPREAD = _num("PAPER80_MAX_SPREAD", 0.05, 0.01, 0.5)   # favored-side bid/ask spread must be <= this
TAU_MIN = 3.0           # do not decide with less than this left (cannot fill)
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
    o = [dict(asset=x["asset"], slug=x["slug"], cid=x["cid"], side=x["side"], avg=x["avg"], shares=x["shares"], cost=x["cost"], fee=x["fee"], end=x["end"]) for x in st["open"]]
    tmp = f"{BASE}/{LEDGER}/state.json.tmp"
    with open(tmp, "w") as f: json.dump(dict(bankroll=st["bank0"], cash=round(st["cash"], 5), open=o, redeem=[]), f)
    os.replace(tmp, f"{BASE}/{LEDGER}/state.json")

def log(msg):
    with open(f"{BASE}/engine.log", "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

def emit(rec):
    rec = dict(rec, ts=round(now(), 3), t=time.strftime('%Y-%m-%d %H:%M:%S'), version=VERSION)
    if rec.get("type") == "decision":
        log(f"DECISION {rec.get('asset')} tau={rec.get('tau')} up={rec.get('up_mid')} dn={rec.get('dn_mid')} fav={rec.get('side')}@{rec.get('p_side')} -> {rec.get('action')} {rec.get('reason') or ''}".strip())
    with open(f"{BASE}/paper80_decisions.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")

STATE = f"{BASE}/paper80_state.json"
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

def mid_of(bk):
    if bk and bk["asks"] and bk["bids"]: return (bk["asks"][0][0] + bk["bids"][0][0]) / 2
    return None

def decide(st, ws):
    """Called once per window, as soon as tau<=TAU_MAX. One decision record per asset market."""
    t_dec = now()
    mkts = [m for m in (market(a, ws) for a in ASSETS) if m]
    if not mkts:
        log(f"ws={ws}: no markets found"); return
    try: bk = books([m[s] for m in mkts for s in ("Up", "Down")])
    except Exception as e:
        log(f"books err {e!r}"); bk = {}
    cands = []
    for m in mkts:
        tau = m["end"] - now()
        up, dn = bk.get(m["Up"]), bk.get(m["Down"])
        mu, md = mid_of(up), mid_of(dn)
        rec = dict(type="decision", asset=m["asset"], slug=m["slug"], cid=m["cid"], ws=ws, tau=round(tau, 2),
                   up_mid=mu and round(mu, 4), dn_mid=md and round(md, 4),
                   up_ask=up["asks"][0][0] if up and up["asks"] else None, dn_ask=dn["asks"][0][0] if dn and dn["asks"] else None)
        if mu is None and md is None:
            emit(dict(rec, action="skip", reason="no_book")); continue
        # favored side: highest mid (the other side's complement used if one book is empty)
        pu = mu if mu is not None else 1 - md; pd = md if md is not None else 1 - mu
        side, p = ("Up", pu) if pu >= pd else ("Down", pd)
        rec.update(side=side, p_side=round(p, 4))
        if tau > TAU_MAX + 1.5:
            emit(dict(rec, action="skip", reason="too_early")); continue
        if tau < TAU_MIN:
            emit(dict(rec, action="skip", reason="too_late")); continue
        if p < THRESH:
            emit(dict(rec, action="skip", reason=f"below_{THRESH:.2f}")); continue
        sb = bk.get(m[side])
        if sb and sb["asks"] and sb["bids"] and sb["asks"][0][0] - sb["bids"][0][0] > MAX_SPREAD + 1e-9:
            emit(dict(rec, action="skip", reason="wide_spread_mid_not_reliable", bid=sb["bids"][0][0], ask=sb["asks"][0][0])); continue
        if not sb or not sb["asks"]:
            emit(dict(rec, action="skip", reason="no_ask_on_favored_side")); continue
        ask = sb["asks"][0][0]
        if ask > 0.99 - 1e-9:
            emit(dict(rec, action="skip", reason="ask_at_cap", ask=ask)); continue
        cands.append((p, m, side, ask, rec))
    cands.sort(key=lambda x: -x[0])   # strongest favorite first
    for p, m, side, ask, rec in cands:
        eq = st["cash"] + sum(o["cost"] + o["fee"] for o in st["open"])
        slip = m["tick"]
        sh = size_for(eq, st["cash"], ask, m["fee"], m["minsz"], slip)
        if sh <= 0:
            emit(dict(rec, action="skip", reason="insufficient_cash_for_min_order", ask=ask, cash=round(st["cash"], 4))); continue
        # simulated latency, then re-fetch the book and FOK at decision ask + 1 tick
        time.sleep(random.uniform(*LAT))
        limit = min(0.99, round(ask + slip, 4))
        try: b2 = books([m[side]]).get(m[side])
        except Exception as e:
            emit(dict(rec, action="skip", reason=f"refetch_err {e!r}")); continue
        res = sim_buy(b2["asks"], sh, limit) if b2 else None
        if not res:
            emit(dict(rec, action="no_fill", reason="fok_not_filled", shares=sh, limit=limit, ask=ask)); ledger_append(dict(type="miss", asset=m["asset"], slug=m["slug"], cid=m["cid"], side=side, dec_ask=ask, shares=sh, reason="Missed fill, price moved")); log(f"NO_FILL {m['asset']} {side} {sh}sh lim {limit}"); continue
        cost, lv = res; fee = fee_usdc(sh, limit, m["fee"])
        if cost + fee > st["cash"] + 1e-9:
            emit(dict(rec, action="skip", reason="insufficient_cash_after_fill_calc")); continue
        st["cash"] -= cost + fee
        pos = dict(pid=f"{m['slug']}:{side}", asset=m["asset"], slug=m["slug"], cid=m["cid"], ws=ws, end=m["end"], side=side,
                   shares=sh, cost=round(cost, 5), fee=round(fee, 5), avg=round(cost / sh, 5), p_side=round(p, 4), tau=round(m["end"] - now(), 2))
        st["open"].append(pos); st["n_trades"] += 1; save_state(st)
        ledger_append(dict(type="open", asset=m["asset"], slug=m["slug"], cid=m["cid"], side=side, avg=pos["avg"], shares=sh, cost=pos["cost"], fee=pos["fee"], end=m["end"], pid=pos["pid"], p_side=pos["p_side"], tau=pos["tau"])); write_app_state(st)
        emit(dict(rec, action="BUY_PAPER", shares=sh, limit=limit, avg=pos["avg"], cost=pos["cost"], fee=pos["fee"], levels=lv, cash_after=round(st["cash"], 4)))
        log(f"PAPER FILL {m['asset']} {side} {sh}@{cost/sh:.3f} fee {fee:.4f} p={p:.3f} tau {pos['tau']:.1f} cash {st['cash']:.2f}")
    log(f"ws={ws} decisions done: markets={len(mkts)} candidates={len(cands)} open={len(st['open'])} cash={st['cash']:.2f}")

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
        st["open"].remove(o); st["cash"] += pay; st["realized"] = round(st["realized"] + pnl, 5)
        st["wins" if win else "losses"] += 1; save_state(st)
        ledger_append(dict(type="settle", asset=o["asset"], slug=o["slug"], cid=o["cid"], side=o["side"], outcome=out, win=win, shares=o["shares"], cost=o["cost"], fee=o["fee"], pnl=round(pnl, 5), pid=o["pid"])); write_app_state(st)
        emit(dict(type="settle", asset=o["asset"], slug=o["slug"], side=o["side"], outcome=out, win=win, shares=o["shares"], avg=o["avg"],
                  cost=o["cost"], fee=o["fee"], pnl=round(pnl, 5), p_side=o["p_side"], tau=o["tau"], cash_after=round(st["cash"], 4),
                  realized_total=st["realized"], record=f"{st['wins']}W-{st['losses']}L"))
        log(f"SETTLE {o['asset']} {o['side']} out={out} pnl {pnl:+.3f} cash {st['cash']:.2f} ({st['wins']}W-{st['losses']}L)")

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

def hb(st, state="running"):
    LOOPS[0] += 1
    try:
        with open(f"{BASE}/heartbeat.json.tmp", "w") as f:
            json.dump(dict(ts=now(), pid=os.getpid(), loops=LOOPS[0], spot_age=0, version=VERSION, last_eval_n=len(ASSETS), state=state), f)
        os.replace(f"{BASE}/heartbeat.json.tmp", f"{BASE}/heartbeat.json")
        open(f"{BASE}/engine.pid", "w").write(str(os.getpid()))
    except Exception: pass
    with open(f"{BASE}/paper80_status.json", "w") as f:
        json.dump(dict(state=state, mode="PAPER_ONLY", version=VERSION, pid=os.getpid(), t=time.strftime('%Y-%m-%d %H:%M:%S'), cash=round(st["cash"], 4),
                       open=len(st["open"]), trades=st["n_trades"], record=f"{st['wins']}W-{st['losses']}L", realized=st["realized"]), f)

def main():
    lock_single()
    st = load_state(); save_state(st); write_app_state(st)
    log(f"START {VERSION} PAPER ONLY pid={os.getpid()} cash={st['cash']:.2f} open={len(st['open'])} thresh={THRESH} tau<={TAU_MAX}")
    last_ws_decided = max(st.get("decided", [0]) or [0]); last_hb = 0
    while True:
        try:
            t = now(); ws = int(t // DUR) * DUR; tau = ws + DUR - t
            if os.path.exists(f"{BASE}/PAPER_STOP"):
                log("PAPER_STOP file present -> exiting"); hb(st, "stopped"); return
            if tau <= 60 and tau > TAU_MAX:
                for a in ASSETS: market(a, ws)      # prewarm market metadata
            if tau <= TAU_MAX and ws != last_ws_decided:
                last_ws_decided = ws; st["decided"] = [ws]; save_state(st)
                decide(st, ws)
            settle(st)
            if now() - last_hb > 5: last_hb = now(); hb(st)
            if len(MK) > 200:
                for k in [k for k in MK if k[1] < ws - 900]: MK.pop(k, None)
        except Exception:
            log("loop error: " + " | ".join(traceback.format_exc().splitlines()[-3:]))
            time.sleep(1)
        # sleep until ~tau==20 when idle, else 0.25s
        t = now(); tau = (int(t // DUR) * DUR + DUR) - t
        time.sleep(max(0.05, min(1.0, tau - TAU_MAX - 0.02)) if tau > TAU_MAX + 0.1 else 0.25)

if __name__ == "__main__":
    main()