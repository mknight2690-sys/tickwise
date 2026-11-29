"""Credential loading for LIVE mode / preflight.  NEVER prints or logs secret values.
Sources (first found): env vars POLY_* , then a KEY=VALUE file (POLY_CREDS_FILE or live/poly_clob.txt; same format as Polly's poly_clob.txt).
Keys: PRIVATE_KEY, FUNDER, SIGNATURE_TYPE(default 3), API_KEY, API_SECRET, API_PASSPHRASE (optional - derived if blank), HOST, CHAIN_ID."""
import os
BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(BASE, "live", "poly_clob.txt")

def load(path=None):
    d = {}
    path = path or os.environ.get("POLY_CREDS_FILE") or DEFAULT_FILE
    if os.path.exists(path):
        for line in open(path, encoding="utf-8-sig"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1); d[k.strip().upper()] = v.strip().strip('"').strip("'")
    for k in ("PRIVATE_KEY", "FUNDER", "SIGNATURE_TYPE", "API_KEY", "API_SECRET", "API_PASSPHRASE", "HOST", "CHAIN_ID"):
        v = os.environ.get("POLY_" + k) or os.environ.get("POLYMARKET_" + k)
        if v: d[k] = v
    d.setdefault("SIGNATURE_TYPE", "3"); d.setdefault("HOST", "https://clob.polymarket.com"); d.setdefault("CHAIN_ID", "137")
    d["_file"] = path if os.path.exists(path) else None
    return d

def mask(addr):
    return (addr[:6] + "…" + addr[-4:]) if addr and len(addr) > 12 else ("set" if addr else "missing")

def make_client(c, need_api=True):
    from py_clob_client_v2 import ClobClient
    from py_clob_client_v2.clob_types import ApiCreds
    cl = ClobClient(host=c["HOST"], chain_id=int(c["CHAIN_ID"]), key=c["PRIVATE_KEY"],
                    signature_type=int(float(c["SIGNATURE_TYPE"])), funder=c.get("FUNDER") or None)
    how = "none"
    if need_api:
        if c.get("API_KEY") and c.get("API_SECRET") and c.get("API_PASSPHRASE"):
            cl.set_api_creds(ApiCreds(c["API_KEY"], c["API_SECRET"], c["API_PASSPHRASE"])); how = "provided"
        else:
            try: cl.set_api_creds(cl.derive_api_key()); how = "derived"
            except Exception:
                cl.set_api_creds(cl.create_or_derive_api_key()); how = "created_or_derived"
    return cl, how
