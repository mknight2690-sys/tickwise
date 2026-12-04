"""Pluggable executors.  Engine produces identical INTENTS; the executor turns them into fills.
  PaperExecutor : latency + re-fetched real CLOB book + conservative depth -> simulated FOK fill. No network writes. Ever.
  LiveExecutor  : builds/signs a real CLOB v2 FOK limit BUY (same price/size as the intent) and posts it - ONLY constructible
                  through live_gate() in engine.py. dry_run=True builds + signs but NEVER submits (used by tests/preflight)."""
import time, random, json, threading
import fillmodel as fm

class Result(dict):
    """{ok, shares, cost, fee, levels, reason, order_id, latency}"""

class PaperExecutor:
    mode = "paper"
    def __init__(self, books_fn, lat_range=(1.0, 2.5), depth_frac=fm.DEPTH_FRAC):
        self.books = books_fn; self.lat = lat_range; self.depth = depth_frac
    def execute(self, intents):
        if not intents: return []
        lat = random.uniform(*self.lat); time.sleep(lat)
        try: bk = self.books(list({i["token"] for i in intents}))
        except Exception as e:
            return [Result(ok=False, reason=f"refetch error {type(e).__name__}", latency=lat) for _ in intents]
        out = []
        for i in intents:
            asks = bk.get(i["token"], {}).get("asks", [])
            res = fm.sim_buy(asks, i["shares"], i["limit"], self.depth)
            if res is None:
                out.append(Result(ok=False, reason="book moved / depth", latency=round(lat, 2), ask_after=asks[0][0] if asks else None)); continue
            cost, lv = res
            fee = sum(fm.fee_usdc(q, p, i["rate"]) for p, q in lv)
            out.append(Result(ok=True, shares=i["shares"], cost=cost, fee=fee, levels=lv, latency=round(lat, 2), order_id=None))
        return out

class LiveExecutor:
    """REAL orders.  sig-type 3 (POLY_1271 deposit wallet) must go through the unified SDK (`polymarket` package) exactly like Polly did:
    FOK market BUY with amount = shares*limit and max_price = limit  (=> FOK, never pays above limit, price improvement allowed).
    Other sig types use the legacy py_clob_client_v2 FOK limit order."""
    mode = "live"
    def __init__(self, creds, dry_run=False, books_fn=None):
        import live_creds, collections
        self.creds = creds; self.dry_run = dry_run; self.books_fn = books_fn
        self.client, self.api_how = live_creds.make_client(creds, need_api=not dry_run)
        self.posted = 0   # number of real orders posted (0 in dry_run)
        self.sig = int(float(creds.get("SIGNATURE_TYPE") or 3)); self.new = None
        self.templates = {}          # token -> {shares, limit, signed, ts}
        self.latencies = collections.deque(maxlen=400)  # signal-to-post ms
        if self.sig == 3 and creds.get("FUNDER") and not dry_run:
            from polymarket import SecureClient
            self.new = SecureClient.create(private_key=creds["PRIVATE_KEY"], wallet=creds["FUNDER"])
        self.t_start = time.time(); self.warm_ts = 0.0; self.warm_rtt = None
        self._warm_http()
        if not dry_run:
            import threading
            threading.Thread(target=self._keepalive, daemon=True).start()
    def _keepalive(self):
        """Keep the CLOB TLS/HTTP2 connections warm (both SDK clients) so a post is never the first request on a cold socket."""
        while True:
            rtts = []; ok = True
            try:
                import py_clob_client_v2.http_helpers.helpers as hh
                host = (self.creds or {}).get("HOST") or "https://clob.polymarket.com"
                t = time.time(); hh._http_client.get(host.rstrip("/") + "/time", timeout=4); rtts.append((time.time() - t) * 1000.0)
            except Exception:
                ok = False
            for obj in (self.new, self.client):
                if obj is None: continue
                for nm in ("get_ok", "get_server_time", "ok"):
                    f = getattr(obj, nm, None)
                    if callable(f):
                        try:
                            t = time.time(); f(); rtts.append((time.time() - t) * 1000.0)
                        except Exception: ok = False
                        break
            if ok and rtts and max(rtts) < 500.0:
                self.warm_ts = time.time(); self.warm_rtt = round(max(rtts), 1)
            time.sleep(10)
    def hold_entries(self, max_hold=30.0):
        """True while the engine has just started and no warm (<500ms) CLOB round trip has succeeded yet (fail-open after max_hold s)."""
        if self.dry_run: return False
        return self.warm_ts <= 0 and (time.time() - self.t_start) < max_hold
    def latency_stats(self):
        xs = sorted(self.latencies)
        if not xs: return None
        def q(p):
            i = min(len(xs) - 1, max(0, int(round((p / 100.0) * (len(xs) - 1)))))
            return xs[i]
        return dict(n=len(xs), p50=round(q(50), 1), p95=round(q(95), 1), last=round(xs[-1], 1) if False else round(self.latencies[-1], 1))
    def _warm_http(self):
        """Reuse the SDK's module-level httpx keep-alive/HTTP2 client; pre-open the TLS socket."""
        try:
            import py_clob_client_v2.http_helpers.helpers as hh
            host = (self.creds or {}).get("HOST") or "https://clob.polymarket.com"
            hh._http_client.get(host.rstrip("/") + "/time", timeout=4)
        except Exception:
            pass
        try:
            if not self.dry_run:
                self.wallet_balance()
        except Exception:
            pass
    def _book(self, token, rest=False, max_age=1.0):
        """Prefer the in-memory websocket book. Do not REST-fetch when posting if the WS book is <1s old."""
        if not self.books_fn: return None
        try:
            try:
                b = self.books_fn([token], max_age=max_age, rest=rest)
            except TypeError:
                b = self.books_fn([token])
            return (b or {}).get(token)
        except Exception:
            return None
    def refresh_template(self, token, shares, limit, tick=0.01):
        """Pre-build (and pre-sign when the SDK allows) a FOK BUY for this token. Price/size are
        refreshed as the book moves; signature always covers the final price and size."""
        if self.dry_run or not token or not shares or not limit: return
        key = str(token)
        prev = self.templates.get(key)
        if prev and prev["shares"] == shares and abs(prev["limit"] - limit) < 1e-9 and time.time() - prev["ts"] < 30.0 and (prev.get("signed") is not None or self.new is None):
            return
        rec = dict(shares=int(shares), limit=float(limit), signed=None, ts=time.time())
        if self.new is not None and hasattr(self.new, "create_market_order"):
            try:
                rec["signed"] = self.new.create_market_order(
                    token_id=key, side="BUY", amount=str(round(shares * limit, 2)),
                    max_price=str(round(float(limit), 4)), order_type="FOK")
            except Exception:
                rec["signed"] = None
        self.templates[key] = rec
    def build(self, i):
        """Build + sign the legacy order (no submission). Same limit/size as the paper intent."""
        from py_clob_client_v2.clob_types import OrderArgsV2, PartialCreateOrderOptions
        if not fm.valid_order(i["shares"], i["limit"]): raise ValueError("below min size/notional")
        args = OrderArgsV2(token_id=i["token"], price=float(i["limit"]), size=float(i["shares"]), side="BUY")
        opts = PartialCreateOrderOptions(tick_size=str(i.get("tick", 0.01)), neg_risk=bool(i.get("neg_risk", False)))
        return self.client.create_order(args, opts)
    def wallet_balance(self):
        from py_clob_client_v2.clob_types import BalanceAllowanceParams, AssetType
        ba = self.client.get_balance_allowance(BalanceAllowanceParams(asset_type=AssetType.COLLATERAL))
        return float(ba.get("balance", 0)) / 1e6
    def _post_unified(self, i):
        if not fm.valid_order(i["shares"], i["limit"]): raise ValueError("below min size/notional")
        amount = round(i["shares"] * i["limit"], 2)
        if amount < fm.MIN_NOTIONAL: raise ValueError("below $1 notional")
        r = self.new.place_market_order(token_id=str(i["token"]), side="BUY", amount=str(amount), max_price=str(round(float(i["limit"]), 4)), order_type="FOK")
        if not getattr(r, "ok", False) or not getattr(r, "order_id", None):
            return dict(success=False, errorMsg=f"{getattr(r, 'code', '')}: {getattr(r, 'message', '')}"[:140])
        mk, tk = getattr(r, "making_amount", None), getattr(r, "taking_amount", None)
        resp = dict(success=True, orderID=r.order_id, status=str(getattr(r, "status", "") or "matched"),
                    makingAmount=str(mk) if mk not in (None, 0) and float(mk) > 0 else "", takingAmount=str(tk) if tk not in (None, 0) and float(tk) > 0 else "")
        if not resp["makingAmount"] or not resp["takingAmount"]:       # amounts not echoed -> ask the exchange what matched (conservative: at limit)
            try:
                o = self.new.get_order(order_id=str(r.order_id)); sm = float(getattr(o, "size_matched", 0) or 0)
                if sm > 0: resp["takingAmount"] = str(sm); resp["makingAmount"] = str(round(sm * float(i["limit"]), 6)); resp["est"] = True
            except Exception: pass
        return resp
    def _post_one(self, i):
        """Lowest-overhead post: reuse a pre-signed template when price/size still match, else one place_market_order / FOK post."""
        from py_clob_client_v2.clob_types import OrderType
        key = str(i["token"])
        tmpl = self.templates.get(key)
        if self.new is not None and tmpl and tmpl.get("signed") and tmpl["shares"] == i["shares"] and abs(tmpl["limit"] - i["limit"]) < 1e-9 and hasattr(self.new, "post_order"):
            try:
                r = self.new.post_order(tmpl["signed"])
                # normalize if it already looks like a response object
                if not isinstance(r, dict):
                    if not getattr(r, "ok", False) or not getattr(r, "order_id", None):
                        return dict(success=False, errorMsg=f"{getattr(r, 'code', '')}: {getattr(r, 'message', '')}"[:140])
                    mk, tk = getattr(r, "making_amount", None), getattr(r, "taking_amount", None)
                    return dict(success=True, orderID=r.order_id, status=str(getattr(r, "status", "") or "matched"),
                                makingAmount=str(mk) if mk not in (None, 0) and float(mk) > 0 else "",
                                takingAmount=str(tk) if tk not in (None, 0) and float(tk) > 0 else "")
                return r
            except Exception:
                pass  # fall through to a fresh sign+post
        if self.new is not None:
            return self._post_unified(i)
        return self.client.post_order(self.build(i), OrderType.FOK)


    def _activity_trades(self, funder, t_min, t_max):
        """Page Data API v2 TRADE activity for funder in [t_min, t_max] (unix seconds).
        Uses start/end (inclusive lower/upper bound). Pages with cursor until the window is covered."""
        import urllib.request, urllib.parse
        out = []; cursor = None
        for _ in range(10):
            params = dict(user=funder, limit=100, type="TRADE", start=int(t_min), end=int(t_max) + 1)
            if cursor:
                params["cursor"] = cursor
            q = urllib.parse.urlencode(params)
            req = urllib.request.Request("https://data-api.polymarket.com/v2/activity?" + q,
                                        headers={"User-Agent": "pm-paper-live/1.0", "Accept": "application/json"})
            data = json.loads(urllib.request.urlopen(req, timeout=6).read().decode()) or {}
            page = data.get("data") if isinstance(data, dict) else data
            page = page or []
            out.extend(page)
            pag = data.get("pagination") if isinstance(data, dict) else {}
            if not page or not pag or not pag.get("has_more"):
                break
            last_ts = float(page[-1].get("timestamp") or page[-1].get("ts") or 0)
            if last_ts and last_ts < t_min:
                break
            cursor = pag.get("next_cursor")
            if not cursor:
                break
        return out

    def _ghost_check(self, i, since, wait_s=12.0):
        """A post that errored/timed out may still have matched on the CLOB. Before calling it a miss, look for
        a BUY TRADE on this market+side placed after the post (and within the check window, so a later retry
        of the same coin is not summed in). Returns (shares, cost) or None. Always tries at least once."""
        funder = (self.creds or {}).get("FUNDER")
        if not funder: return None
        cid = str(i.get("cid") or "").lower(); side = str(i.get("side") or "").lower()
        token = str(i.get("token") or i.get("token_id") or "")
        t_min = float(since) - 5.0
        t_max = float(since) + float(wait_s) + 1.0
        deadline = time.time() + max(0.0, float(wait_s))
        tried = False
        while (not tried) or time.time() < deadline:
            tried = True
            try:
                rows = self._activity_trades(funder, t_min, t_max)
                sh = cost = 0.0
                for r in rows:
                    if str(r.get("type", "")).upper() != "TRADE" or str(r.get("side", "")).upper() != "BUY":
                        continue
                    ts = float(r.get("timestamp") or r.get("ts") or 0)
                    if ts < t_min or ts > t_max:
                        continue
                    rcid = str(r.get("conditionId") or r.get("condition_id") or "").lower()
                    if cid and rcid != cid:
                        continue
                    if side and str(r.get("outcome") or "").lower() != side:
                        continue
                    rtok = str(r.get("token_id") or r.get("tokenId") or "")
                    if token and rtok and rtok != str(token):
                        continue
                    sh += float(r.get("size") or 0)
                    cost += float(r.get("usdcSize") or r.get("usdc_size") or 0)
                if sh > 0:
                    return sh, cost
            except Exception:
                pass
            if time.time() >= deadline:
                break
            time.sleep(min(2.0, max(0.05, deadline - time.time())))
        return None

    @staticmethod
    def _fok_reject(resp, exc=None):
        msg = ""
        if exc is not None:
            msg = f"{type(exc).__name__}: {exc}"
        elif isinstance(resp, dict):
            msg = str(resp.get("errorMsg") or resp.get("error") or resp)
        else:
            msg = str(resp)
        m = msg.lower()
        return ("fok" in m) or ("fully filled" in m) or ("not matched" in m) or ("requestrejected" in m.replace(" ", "").lower())

    def _requote(self, i):
        bk = self._book(i["token"])
        asks = (bk or {}).get("asks") or []
        return fm.live_quote(asks, i["p_side"], i["edge"], i["rate"], i.get("tick", 0.01),
                             i.get("cash", 1e9), i.get("equity", 1e9),
                             i.get("stake_frac", 0.10), i.get("max_min_frac", 0.25)), asks

    def _post_phase(self, i):
        """Post one intent (requote + FOK post + up to 2 quick FOK retries). Never waits on a ghost check.
        Returns ("done", Result) or ("ghost", ctx) when the outcome was unclear and needs a Data API look."""
        t0 = time.time()
        signal_ts = float(i.get("signal_ts") or t0)
        if self.dry_run:
            try: self.build(i)
            except Exception: pass
            return "done", Result(ok=False, reason="dry_run (built+signed, NOT submitted)", signed=True, latency=0)
        mp = float(i.get("min_px") or 0)
        deadline = t0 + 1.5
        last = None
        first_ms = None
        for attempt in range(3):          # initial + up to 2 retries
            tau = (i["end"] - time.time()) if i.get("end") else i.get("tau", 99)
            if attempt > 0 and (time.time() > deadline or tau < 12):
                break
            q, asks = self._requote(i)
            if q and mp > 0 and float(q[2]) < mp - 1e-9:
                q = None                    # MIN_ENTRY_PRICE: fresh ask fell under the floor
            if not q:
                last = Result(ok=False, reason="Missed fill, price moved", latency=round(time.time() - t0, 3),
                              tries=attempt + 1, ask_after=asks[0][0] if asks else None)
                break
            shares, limit, ask = q
            ii = dict(i, shares=shares, limit=limit)
            t_post = time.time()
            if first_ms is None:
                first_ms = (t_post - signal_ts) * 1000.0
                with self._lk: self.latencies.append(first_ms)  # first attempt only: retries must not inflate p50
            ctx = dict(ii=ii, t_post=t_post, t0=t0, signal_ts=signal_ts, first_ms=first_ms, limit=limit, ask=ask, attempt=attempt, asks=asks)
            try:
                resp = self._post_one(ii)
                with self._lk: self.posted += 1
                if isinstance(resp, dict) and resp.get("success") and resp.get("makingAmount") and resp.get("takingAmount"):
                    cost = float(resp["makingAmount"]); sh = float(resp["takingAmount"])
                    avg = cost / sh if sh else limit
                    fee = fm.fee_usdc(sh, avg, i["rate"])
                    return "done", Result(ok=True, shares=sh, cost=cost, fee=fee, levels=[(round(avg, 5), sh)],
                                          order_id=resp.get("orderID"), latency=round(time.time() - t0, 3),
                                          est=bool(resp.get("est")), tries=attempt + 1,
                                          post_ms=round(first_ms, 1), fill_ms=round((t_post - signal_ts) * 1000.0, 1),
                                          limit=limit, dec_ask=ask)
                if self._fok_reject(resp) and attempt < 2:
                    last = Result(ok=False, reason="Missed fill, price moved", latency=round(time.time() - t0, 3),
                                  tries=attempt + 1, ask_after=asks[0][0] if asks else None)
                    continue
                return "ghost", ctx
            except Exception as e:
                if self._fok_reject(None, e) and attempt < 2:
                    last = Result(ok=False, reason="Missed fill, price moved", latency=round(time.time() - t0, 3),
                                  tries=attempt + 1)
                    continue
                return "ghost", ctx
        return "done", last if last is not None else Result(ok=False, reason="Missed fill, price moved", latency=round(time.time() - t0, 3))

    def _ghost_phase(self, i, c):
        g = self._ghost_check(c["ii"], c["t_post"])
        if g:
            sh, cost = g; avg = cost / sh if sh else c["limit"]
            return Result(ok=True, shares=sh, cost=cost, fee=fm.fee_usdc(sh, avg, i["rate"]), levels=[(round(avg, 5), sh)],
                          order_id=None, latency=round(time.time() - c["t0"], 3), est=True, tries=c["attempt"] + 1,
                          post_ms=round(c["first_ms"], 1), fill_ms=round((c["t_post"] - c["signal_ts"]) * 1000.0, 1), limit=c["limit"], dec_ask=c["ask"])
        a = c.get("asks") or []
        return Result(ok=False, reason="Missed fill, price moved", latency=round(time.time() - c["t0"], 3),
                      tries=c["attempt"] + 1, ask_after=a[0][0] if a else None)

    def execute(self, intents):
        """LIVE: every intent in the batch is requoted and posted CONCURRENTLY (one thread each), then the slow
        ghost/unclear checks run afterwards (also concurrently), so one slow or unclear order never delays the others.
        On FOK reject, retry up to 2 times within ~1.5s if the edge still holds and >=12s remain.
        Misses are normal 'missed fill' events, never exception strings. Result order == intent order."""
        if not hasattr(self, "_lk"): self._lk = threading.Lock()
        intents = list(intents)
        if not intents: return []
        def safe(fn, *a):
            try: return fn(*a)
            except Exception as e: return "done", Result(ok=False, reason="Missed fill, price moved", latency=0)
        if len(intents) == 1:
            phase = [safe(self._post_phase, intents[0])]
        else:
            phase = [None] * len(intents)
            def run(k): phase[k] = safe(self._post_phase, intents[k])
            th = [threading.Thread(target=run, args=(k,), daemon=True) for k in range(len(intents))]
            for t in th: t.start()
            for t in th: t.join()
        out = [None] * len(intents)
        pend = []
        for k, (kind, v) in enumerate(phase):
            if kind == "done": out[k] = v
            else: pend.append((k, v))
        if pend:
            def g(k, c):
                try: out[k] = self._ghost_phase(intents[k], c)
                except Exception: out[k] = Result(ok=False, reason="Missed fill, price moved", latency=0)
            th = [threading.Thread(target=g, args=(k, c), daemon=True) for k, c in pend]
            for t in th: t.start()
            for t in th: t.join()
        return out
    # ---- redeem of resolved winners (adapted from Polly's claimer.py: Data API v2 positions + unified SDK redeem) ----
    def redeemable_cids(self):
        import urllib.request
        funder = self.creds.get("FUNDER"); rows = []
        req = urllib.request.Request(f"https://data-api.polymarket.com/v2/positions?user={funder}&limit=100", headers={"User-Agent": "pm-paper-live/1.0", "Accept": "application/json"})
        data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        page = data.get("data") if isinstance(data, dict) else data
        for p in page or []:
            if isinstance(p, dict) and float(p.get("current_size") or 0) > 0 and p.get("redeemable"):
                rows.append(dict(cid=str(p.get("condition_id") or ""), price=float(p.get("current_price") or 0), size=float(p.get("current_size") or 0)))
        return rows
    def redeem(self, cid):
        """On-chain redeem via unified SDK (gasless). Returns dict(ok, tx|msg)."""
        if self.new is None: return dict(ok=False, msg="no unified client (dry_run or sig!=3)")
        try:
            h = self.new.redeem_positions(condition_id=str(cid))
            w = h.wait()
            return dict(ok=True, tx=str(getattr(w, "transaction_hash", None) or getattr(w, "hash", None) or w)[:90])
        except Exception as e:
            return dict(ok=False, msg=f"{type(e).__name__}: {str(e)[:140]}")
