"""End-to-end paper check on a chosen venue against LIVE public market data (read-only; no keys; no orders).
Copies the engine into a scratch folder, writes config.json (MODE=paper, VENUE=<venue>), runs engine.py for N seconds,
then checks heartbeat + log. Usage: python tests/us_paper_check.py [--venue us] [--secs 100] [--dir SCRATCH]"""
import argparse, json, os, shutil, subprocess, sys, tempfile, time, glob
ap = argparse.ArgumentParser(); ap.add_argument("--venue", default="us"); ap.add_argument("--secs", type=int, default=100); ap.add_argument("--dir")
a = ap.parse_args()
src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
d = a.dir or tempfile.mkdtemp(prefix=f"tw_{a.venue}_paper_")
os.makedirs(d, exist_ok=True)
for f in glob.glob(os.path.join(src, "*.py")): shutil.copy(f, d)
cfg = json.load(open(os.path.join(src, "config.example.json"), encoding="utf-8-sig")); cfg.update(MODE="paper", VENUE=a.venue)
json.dump(cfg, open(os.path.join(d, "config.json"), "w"), indent=2)
t0 = time.time()
p = subprocess.Popen([sys.executable, os.path.join(d, "engine.py")], cwd=d, stdout=open(os.path.join(d, "stdout.txt"), "w"), stderr=subprocess.STDOUT)
time.sleep(a.secs)
alive = p.poll() is None
p.terminate()
try: p.wait(10)
except Exception: p.kill()
hb = json.load(open(os.path.join(d, "heartbeat.json")))
log = open(os.path.join(d, "engine.log"), encoding="utf-8", errors="replace").read().splitlines()
fills = [l for l in log if "PAPER FILL" in l]; misses = [l for l in log if "PAPER MISS" in l]
berr = [l for l in log if "book err" in l or "books err" in l]; tb = [l for l in log if "Traceback" in l or "loop error" in l]
res = dict(venue=hb.get("venue"), alive_after=alive, secs=a.secs, hb_age=round(time.time() - hb["ts"], 1), loops=hb.get("loops"), last_eval_n=hb.get("last_eval_n"),
           spot_age=hb.get("spot_age"), paper_fills=len(fills), paper_misses=len(misses), book_errors=len(berr), loop_errors=len(tb),
           venue_line=next((l for l in log if "VENUE=" in l), None))
print(json.dumps(res, indent=1))
for l in fills[-6:]: print("  ", l)
ok = alive and res["venue"] == a.venue and res["hb_age"] < 40 and (res["loops"] or 0) > 10 and res["loop_errors"] == 0 and res["book_errors"] <= 3
# live adapter probe (same code path the engine uses): markets + books for the current window
sys.path.insert(0, d)
if a.venue == "us":
    import venue_us as V; mk, bk = V.market, V.books; coins = V.US_ASSETS
else:
    import engine as V; mk, bk = V.market, V.books; coins = ("btc", "eth", "sol", "xrp")
ws = int(time.time()) // 300 * 300; got = 0
for c in coins:
    m = mk(c, ws) or mk(c, ws + 300)
    if m:
        b = bk([m["up"], m["down"]])
        if m["up"] in b and m["down"] in b and (b[m["up"]]["asks"] or b[m["down"]]["asks"]): got += 1
print("live markets with books:", got, "/", len(coins))
if got < 3:
    print("US-PAPER-CHECK SKIP (no live books right now)"); sys.exit(0)
ok = ok and ((res["last_eval_n"] or 0) >= 1 or res["paper_fills"] + res["paper_misses"] >= 1)
print("US-PAPER-CHECK", "PASS" if ok else "FAIL"); sys.exit(0 if ok else 1)
