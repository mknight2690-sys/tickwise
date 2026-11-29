import os, json, time, sys, glob
D = os.path.dirname(os.path.abspath(__file__))
try:
    hb = json.load(open(f"{D}/heartbeat.json")); print(f"engine pid {hb['pid']} heartbeat age {time.time()-hb['ts']:.0f}s spot age {hb['spot_age']}s loops {hb['loops']} markets evaluated last loop {hb['last_eval_n']}")
except Exception: print("NO HEARTBEAT (engine not running?)")
for f in ("STOP", "LIVE_REFUSED.txt"):
    if os.path.exists(f"{D}/{f}"): print(f, "PRESENT:", open(f"{D}/{f}").read()[:200] if f != "STOP" else "")
for sd in glob.glob(f"{D}/live_ledgers/*/state.json"):
    L = os.path.dirname(sd); st = json.load(open(sd)); name = os.path.basename(L)
    rows = [json.loads(l) for l in open(f"{L}/trades.jsonl")] if os.path.exists(f"{L}/trades.jsonl") else []
    setl = [r for r in rows if r["type"] == "settle"]; opn = [r for r in rows if r["type"] == "open"]; miss = [r for r in rows if r["type"] == "miss"]
    pnl = sum(r["pnl"] for r in setl)
    print(f"{name}: bankroll {st.get('bankroll')} cash {st['cash']:.2f} open {len(st['open'])} | fills {len(opn)} misses {len(miss)} settled {len(setl)} wins {sum(r['win'] for r in setl)} net PnL {pnl:+.2f} | redeem queue {len(st.get('redeem', []))}")
    for r in rows[-8:]:
        if r["type"] in ("open", "miss", "settle", "redeem", "recon"):
            print("  ", time.strftime("%H:%M:%S", time.localtime(r["ts"])), r["type"], {k: r.get(k) for k in ("asset", "side", "shares", "avg", "dec_ask", "cost", "fee", "outcome", "pnl", "reason", "ok", "tx", "msg", "wallet_pusd", "order_id") if r.get(k) is not None})
if "--wallet" in sys.argv:
    sys.path.insert(0, D); import preflight; r = preflight.run(None, None); print("preflight ok:", r["ok"], "pUSD:", r["steps"].get("pusd_balance"), "geoblocked:", r["steps"].get("geoblocked"))
try: print("--- log tail ---"); print("".join(open(f"{D}/engine.log").readlines()[-8:]))
except Exception: pass
