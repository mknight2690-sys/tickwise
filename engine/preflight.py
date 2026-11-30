#!/usr/bin/env python3
"""READ-ONLY live preflight: creds present, CLOB API creds work, pUSD balance + allowances, geoblock, clock.
Prints NO secrets (addresses masked). Places NO orders.  Usage: preflight.py [--creds FILE] [--json OUT]"""
import sys, os, json, time, argparse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_creds

def venue():
    try: v = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8-sig")).get("VENUE")
    except Exception: v = None
    return "us" if str(v or "").strip().lower() in ("us", "polymarket us", "polymarket.us", "usa") else "international"

def run(creds_file=None, out=None):
    if venue() == "us":
        import venue_us
        return venue_us.preflight(out)
    r = dict(ts=time.time(), ok=False, steps={})
    c = live_creds.load(creds_file); S = r["steps"]
    S["creds_file"] = bool(c["_file"]); S["has_private_key"] = bool(c.get("PRIVATE_KEY")); S["has_funder"] = bool(c.get("FUNDER"))
    S["signature_type"] = int(float(c["SIGNATURE_TYPE"])); S["funder"] = live_creds.mask(c.get("FUNDER"))
    if not (S["has_private_key"] and S["has_funder"]):
        r["error"] = "creds incomplete: need PRIVATE_KEY and FUNDER in live/poly_clob.txt (or POLY_* env)"
        return _fin(r, out)
    try:
        import requests
        try:
            g = requests.get("https://polymarket.com/api/geoblock", timeout=8).json()
            S["geoblocked"] = bool(g.get("blocked")); S["geo_country"] = g.get("country")
        except Exception as e: S["geoblock_check"] = f"unavailable ({type(e).__name__})"
        cl, how = live_creds.make_client(c)
        S["api_creds"] = how
        S["signer_address"] = live_creds.mask(cl.get_address())
        S["clob_ok"] = bool(cl.get_ok())
        from py_clob_client_v2.clob_types import BalanceAllowanceParams, AssetType
        try: cl.update_balance_allowance(BalanceAllowanceParams(asset_type=AssetType.COLLATERAL))
        except Exception: pass
        ba = cl.get_balance_allowance(BalanceAllowanceParams(asset_type=AssetType.COLLATERAL))
        bal = float(ba.get("balance", 0)) / 1e6
        S["pusd_balance"] = round(bal, 6)
        al = ba.get("allowances") or ({"allowance": ba.get("allowance")} if "allowance" in ba else {})
        S["allowances"] = {live_creds.mask(k): ("ok" if (str(v).isdigit() and int(v) > 10**12) or (not str(v).isdigit() and float(v or 0) > 1e6) else str(v)) for k, v in al.items()}
        S["allowance_ok"] = bool(al) and all(v == "ok" for v in S["allowances"].values())
        try: S["open_orders"] = len(cl.get_open_orders() or [])
        except Exception: pass
        r["ok"] = bool(S["clob_ok"] and bal > 0 and S["allowance_ok"] and not S.get("geoblocked"))
        r["live_bankroll_seen"] = round(bal, 4)
    except Exception as e:
        r["error"] = f"{type(e).__name__}: {str(e)[:160]}"      # exception text from SDK never contains key material
    return _fin(r, out)

def _fin(r, out):
    if out: json.dump(r, open(out, "w"), indent=1)
    return r

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--creds"); ap.add_argument("--json")
    a = ap.parse_args()
    res = run(a.creds, a.json); print(json.dumps(res, indent=1)); sys.exit(0 if res["ok"] else 1)
