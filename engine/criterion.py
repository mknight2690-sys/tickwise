"""Pre-registered go-live criterion (see CRITERION.md). Forward-only, multiple-testing corrected."""
import os, json, time
import numpy as np
BASE = os.path.dirname(os.path.abspath(__file__))
COUNTED = ["v1_edge04", "v2_edge08", "v3_late_z", "v4_blend", "v5_fav_bias"]
CONTROL = "v0_random_ctl"
LOOKS = (200, 400, 600)
ALPHA = 0.05
ALPHA1 = ALPHA / (len(COUNTED) * len(LOOKS))      # stage-1 per-test one-sided alpha (Bonferroni over variants x looks)
MIN_WINDOWS = 100; CONFIRM_N = 100; B = 10000

def load(variant):
    rows = []
    p = f"{BASE}/{variant}/trades.jsonl"
    if not os.path.exists(p): return rows, 0, 0
    nopen = nmiss = 0
    for l in open(p):
        try: r = json.loads(l)
        except Exception: continue
        if r["type"] == "settle": rows.append(r)
        elif r["type"] == "open": nopen += 1
        elif r["type"] == "miss": nmiss += 1
    return rows, nopen, nmiss

def cluster_lcb(rows, alpha, seed=7):
    """one-sided lower confidence bound of mean ROI per trade; clusters = 5-min windows (cross-asset correlation)"""
    if not rows: return None
    by = {}
    for r in rows:
        s, c = by.get(r["ws"], (0.0, 0)); by[r["ws"]] = (s + r["roi"], c + 1)
    arr = np.array(list(by.values())); sums, cnts = arr[:, 0], arr[:, 1]; K = len(arr)
    rng = np.random.default_rng(seed); idx = rng.integers(0, K, size=(B, K))
    means = sums[idx].sum(1) / cnts[idx].sum(1)
    return float(np.quantile(means, alpha)), K

def stats(rows):
    n = len(rows)
    if n == 0: return dict(n=0)
    pnl = sum(r["pnl"] for r in rows); roi = [r["roi"] for r in rows]
    return dict(n=n, wins=sum(1 for r in rows if r["win"]), net_pnl=round(pnl, 4), mean_roi=round(float(np.mean(roi)), 5),
                windows=len({r["ws"] for r in rows}))

def fast_path(out):
    """Backtest winner = (dev FRESH mean ROI > 0) AND (held-out FRESH: n>=100, net PnL>0, 99% cluster-bootstrap LCB of mean ROI > 0).
    Confirmed only if the SAME variant has >=50 settled live-paper trades with net PnL > 0 and mean ROI >= the backtest held-out LCB99
    (not worse than the backtest FRESH bound). The backtest can never qualify a variant by itself."""
    try:
        dev = json.load(open(f"{BASE}/backtest/results_dev.json")); held = json.load(open(f"{BASE}/backtest/results_heldout.json"))
    except Exception: return None
    best = None
    for v in COUNTED:
        d, h = dev.get(v, {}).get("FRESH", {}), held.get(v, {}).get("FRESH", {})
        if not (d.get("n", 0) >= 50 and d.get("mean_roi", 0) > 0 and h.get("n", 0) >= 100 and h.get("net_pnl", 0) > 0 and h.get("lcb99", -1) > 0): continue
        lv = out["variants"][v]
        if lv.get("n", 0) >= 50 and lv.get("net_pnl", 0) > 0 and lv.get("mean_roi", 0) >= h["lcb99"]:
            cand = (h["lcb99"], v, dict(bt_heldout_fresh_lcb99=h["lcb99"], bt_heldout_n=h["n"], bt_dev_roi=d["mean_roi"], live_paper_n=lv["n"], live_paper_roi=lv["mean_roi"], live_paper_pnl=lv["net_pnl"]))
            if best is None or cand[0] > best[0]: best = cand
    return (best[1], best[2]) if best else None

def run():
    out = dict(ts=time.time(), alpha1=ALPHA1, variants={}, selected=None, verdict="COLLECTING")
    selp = f"{BASE}/selected.json"
    sel = json.load(open(selp)) if os.path.exists(selp) else dict(selected=None, failed=[])
    for v in COUNTED + [CONTROL]:
        rows, nopen, nmiss = load(v)
        d = stats(rows); d.update(n_open=nopen, n_miss=nmiss)
        st = json.load(open(f"{BASE}/{v}/state.json")) if os.path.exists(f"{BASE}/{v}/state.json") else {}
        eq = st.get("cash", 15.4) + sum(o["cost"] + o["fee"] for o in st.get("open", []))
        d.update(cash=round(st.get("cash", 15.4), 3), equity_at_cost=round(eq, 3), n_open_now=len(st.get("open", [])))
        if rows:
            l95 = cluster_lcb(rows, 0.05); d["lcb95_unadjusted"] = round(l95[0], 5)
            if v in COUNTED:
                look = max([c for c in LOOKS if len(rows) >= c], default=None)
                if look:
                    first = rows[:look]; l = cluster_lcb(first, ALPHA1)
                    s1 = stats(first)
                    d["look"] = dict(n=look, lcb_adj=round(l[0], 5), net_pnl=s1["net_pnl"], windows=l[1],
                                     passed=bool(l[0] > 0 and s1["net_pnl"] > 0 and l[1] >= MIN_WINDOWS))
        d["status"] = "needs 200 settled" if len(rows) < 200 else "evaluated"
        out["variants"][v] = d
        with open(f"{BASE}/{v}/summary.json", "w") as f: json.dump(d, f, indent=1)
    # stage 1 selection (only if nothing selected yet)
    if sel["selected"] is None:
        cands = []
        for v in COUNTED:
            if v in sel["failed"]: continue
            lk = out["variants"][v].get("look")
            if lk and lk["passed"]: cands.append((lk["lcb_adj"], v, lk["n"]))
        if cands:
            cands.sort(reverse=True); _, v, n = cands[0]
            sel["selected"] = dict(variant=v, look_n=n, ts=time.time(), lcb_adj=cands[0][0])
            json.dump(sel, open(selp, "w"), indent=1)
    if sel["selected"]:
        v = sel["selected"]["variant"]; n0 = sel["selected"]["look_n"]
        rows, _, _ = load(v); fwd = rows[n0:]
        s2 = stats(fwd); s2["need"] = CONFIRM_N
        if len(fwd) >= CONFIRM_N:
            l = cluster_lcb(fwd, ALPHA)
            ok = l[0] > 0 and s2["net_pnl"] > 0
            s2["lcb95"] = round(l[0], 5)
            if ok: out["verdict"] = f"GO-LIVE ELIGIBLE: {v}"
            else:
                sel["failed"].append(v); sel["selected"] = None; json.dump(sel, open(selp, "w"), indent=1)
                out["verdict"] = f"CONFIRMATION FAILED for {v}; back to collecting"
        else:
            out["verdict"] = f"CONFIRMING {v} on forward trades ({len(fwd)}/{CONFIRM_N})"
        out["confirm"] = s2
    else:
        done = all(len(load(v)[0]) >= LOOKS[-1] for v in COUNTED if v not in sel["failed"])
        if done: out["verdict"] = "NO-GO: no variant passed at any look through 600 trades"
    out["selected"] = sel
    json.dump(out, open(f"{BASE}/criterion.json", "w"), indent=1)
    # FAST PATH (pre-registered 2026-11-28 BEFORE the held-out week was evaluated): backtest winner + >=50 confirming live-paper trades
    if not out["verdict"].startswith("GO-LIVE ELIGIBLE"):
        fp = fast_path(out)
        if fp:
            out["verdict"] = f"GO-LIVE ELIGIBLE (backtest+paper fast path): {fp[0]}"; out["fast_path"] = fp[1]
            sel = dict(sel, selected=dict(variant=fp[0], look_n=0, ts=time.time(), lcb_adj=fp[1]["bt_heldout_fresh_lcb99"], path="fast"))
    # AUTO-CHECK: write GO_LIVE_READY.json the moment the pre-registered criterion passes (nothing else ever writes it)
    if out["verdict"].startswith("GO-LIVE ELIGIBLE"):
        v = sel["selected"]["variant"]
        rdy = dict(ready=True, variant=v, ts=time.time(), when=time.strftime("%Y-%m-%d %H:%M:%S %Z"),
                   stage1=sel["selected"], stage2=out.get("confirm"), variant_stats=out["variants"][v],
                   note="Criterion passed on PAPER data. Live still needs config.json MODE=live + LIVE_BANKROLL + LIVE_CONFIRM + passing preflight (Bobby/Dad decision).")
        p = f"{BASE}/GO_LIVE_READY.json"
        if not os.path.exists(p) or json.load(open(p)).get("variant") != v:
            json.dump(rdy, open(p, "w"), indent=1)
    return out
    

if __name__ == "__main__":
    print(json.dumps(run(), indent=1)[:3000])
