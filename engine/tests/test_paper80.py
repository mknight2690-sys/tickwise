"""Offline unit tests for the late-favorite trader (paper80.py): rule (either side), entry window 50s..2s, spread filter, 95c cap, default 70% favorite,
sizing, $10 default paper bank, geoblock gate and wallet gate for live mode (fake executor - nothing is ever posted).
No network, no keys. Run: python -m unittest discover -s tests -v   (from the engine folder)"""
import os, sys, json, time, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import paper80 as p

def book(bid, ask, size=200):
    return dict(bids=[(bid, size)], asks=[(ask, size)])

class TestPaper80(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self._b = p.BASE; p.BASE = self.tmp; p.STATE = os.path.join(self.tmp, "paper80_state.json")
        p.MK.clear(); p.WINS.update(ws=None, done=set(), tries={}, last={}, gate_logged=set(), gates=p.collections.Counter(), sel={})
    def tearDown(self): p.BASE = self._b

    def run_decide(self, up, dn, tau=15.0):
        ws = int(p.now() // 300) * 300
        m = dict(asset="btc", ws=ws, end=p.now() + tau, slug="btc-updown-5m-x", cid="0xabc", Up="U", Down="D", fee=0.05, tick=0.01, minsz=5)
        st = p.load_state()
        with mock.patch.object(p, "market", lambda a, w: m if a == "btc" else None), \
             mock.patch.object(p, "books", lambda toks: {t: {"U": up, "D": dn}[t] for t in toks if t in ("U", "D")}), \
             mock.patch.object(p.time, "sleep", lambda s: None):
            p.decide(st, ws)
            p.wait_live_batches()
        return st

    def test_limit_has_3c_slippage_room(self):
        self.assertEqual(p.SLIP, 0.03)
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86))
        row = [json.loads(l) for l in open(os.path.join(self.tmp, "paper80_decisions.jsonl"))][-1]
        self.assertAlmostEqual(row["limit"], 0.89, places=4)      # ask 0.86 + 3c
        st = p.load_state()

    def test_limit_never_above_cap(self):
        st = self.run_decide(book(0.04, 0.06), book(0.93, 0.95))   # ask 0.95 -> limit stays at the 0.95 cap
        row = [json.loads(l) for l in open(os.path.join(self.tmp, "paper80_decisions.jsonl"))][-1]
        self.assertLessEqual(row["limit"], 0.95)

    def test_defaults_are_70_and_50(self):
        self.assertEqual(p.THRESH, 0.70)
        self.assertEqual(p.TAU_MAX, 50.0)

    def test_default_bank_is_10(self):
        self.assertEqual(p.load_state()["cash"], 10.0)
        self.assertEqual(p.BANK0, 10.0)

    def test_buys_favorite_at_or_above_70(self):
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86))
        self.assertEqual(len(st["open"]), 1)
        self.assertEqual(st["open"][0]["side"], "Down")
        self.assertGreaterEqual(st["open"][0]["shares"], 5)
        self.assertLess(st["cash"], 10.0)

    def test_buys_between_70_and_80(self):
        st = self.run_decide(book(0.26, 0.28), book(0.72, 0.74))   # Down mid 0.73
        self.assertEqual(len(st["open"]), 1)
        self.assertEqual(st["open"][0]["side"], "Down")

    def test_skips_below_70(self):
        st = self.run_decide(book(0.32, 0.34), book(0.66, 0.68))   # favorite mid 0.67
        self.assertEqual(st["open"], [])
        self.assertEqual(st["cash"], 10.0)

    def test_one_sided_book_uses_ask(self):
        st = self.run_decide(dict(bids=[], asks=[]), dict(bids=[], asks=[(0.88, 200)]))   # Down has only asks at 88c
        self.assertEqual(len(st["open"]), 1); self.assertEqual(st["open"][0]["side"], "Down")

    def test_skips_wide_spread(self):
        st = self.run_decide(book(0.01, 0.03), book(0.64, 0.97))   # mid 0.805 but spread 33c
        self.assertEqual(st["open"], [])

    def test_skips_when_more_than_50s_left(self):
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86), tau=60)
        self.assertEqual(st["open"], [])

    def test_sizing_min_order_or_5pct(self):
        self.assertEqual(p.size_for(10.0, 10.0, 0.85, 0.05, 5, 0.01), 5)       # 5% of $10 is below the 5-share minimum
        self.assertGreaterEqual(p.size_for(1000.0, 1000.0, 0.85, 0.05, 5, 0.01), 58)  # 5% of $1000 / 0.85

    def test_guard_blocks_orders(self):
        for url in ("https://clob.polymarket.com/order", "https://clob.polymarket.com/orders", "https://example.com/x"):
            with self.assertRaises(RuntimeError): p.guarded_request("POST", url, json={})
        with self.assertRaises(RuntimeError): p.guarded_request("DELETE", "https://clob.polymarket.com/books")

    def test_buys_up_side_too(self):
        st = self.run_decide(book(0.84, 0.86), book(0.14, 0.16))
        self.assertEqual(st["open"][0]["side"], "Up")

    def test_enters_with_few_seconds_left(self):
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86), tau=4.0)
        self.assertEqual(len(st["open"]), 1)
        self.assertEqual(p.TAU_MIN, 2.0)

    def test_skips_under_2s(self):
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86), tau=1.0)
        self.assertEqual(st["open"], [])

    def test_price_cap(self):
        self.assertEqual(p.PRICE_CAP, 0.95)
        st = self.run_decide(book(0.02, 0.04), book(0.95, 0.96))   # ask 96c > 95c cap
        self.assertEqual(st["open"], [])

    def test_paper_mode_never_builds_executor(self):
        self.assertFalse(p.LIVE)
        self.run_decide(book(0.14, 0.16), book(0.84, 0.86))
        self.assertIsNone(p.EX[0])

    def run_live(self, geo_blocked, bal):
        posted = []
        class FakeEx:
            def execute(self, intents): posted.extend(intents); return [dict(ok=True, shares=intents[0]["shares"], cost=intents[0]["shares"] * 0.86, fee=0.0, order_id="x", est=False)]
            def wallet_balance(self): return bal
        with mock.patch.object(p, "LIVE", True), mock.patch.object(p, "live_exec", lambda: FakeEx()), \
             mock.patch.object(p, "geo_ok_cached", lambda max_age=20: not geo_blocked), mock.patch.dict(p.WAL, {"pusd": bal, "ts": p.now()}):
            st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86))
        return st, posted

    def test_live_geoblocked_posts_nothing(self):
        st, posted = self.run_live(True, 50.0)
        self.assertEqual(posted, []); self.assertEqual(st["open"], [])

    def test_live_low_wallet_posts_nothing(self):
        st, posted = self.run_live(False, 0.5)
        self.assertEqual(posted, [])

    def test_live_posts_with_cap_and_slip(self):
        st, posted = self.run_live(False, 9.26)
        self.assertEqual(len(posted), 1)
        self.assertAlmostEqual(posted[0]["limit"], 0.89)       # ask 0.86 + 3c
        self.assertEqual(posted[0]["shares"], 5)               # 5% of $9.26 is below the 5-share minimum
        self.assertEqual(len(st["open"]), 1)

    def test_live_needs_confirm(self):
        self.assertFalse(p.LIVE)   # repo default config has no MODE=live + LIVE_CONFIRM

    def test_selector_stops_when_fav_weakens(self):
        """16:34 ETH live sequence: first Down@0.715 posts, strengthening 0.845 may retry,
        then fav 0.78 (heading the other way) must skip retry_weakening and stay locked."""
        logs = []
        p.log = lambda msg: logs.append(msg)
        ok, why = p.selector_allow("eth", "Down", 0.715, 0.72)
        self.assertTrue(ok); p.record_attempt("eth", "Down", 0.715, 0.72)
        ok, why = p.selector_allow("eth", "Down", 0.845, 0.85)   # strengthened: follow the ask
        self.assertTrue(ok); p.record_attempt("eth", "Down", 0.845, 0.85)
        ok, why = p.selector_allow("eth", "Down", 0.780, 0.79)   # weakened vs 0.845
        self.assertFalse(ok)
        self.assertEqual(why, "retry_weakening")
        self.assertTrue(p.WINS["sel"]["eth"]["locked"])
        self.assertTrue(any("skip retry_weakening" in m and "0.780" in m and "0.845" in m for m in logs))
        ok, why = p.selector_allow("eth", "Down", 0.780, 0.84)   # later scan stays locked
        self.assertFalse(ok); self.assertEqual(why, "retry_weakening")

    def test_selector_allows_unlimited_strengthening_retries(self):
        for i, fav in enumerate((0.70, 0.72, 0.76, 0.80, 0.88, 0.92)):
            ok, why = p.selector_allow("sol", "Up", fav, 0.70 + 0.02 * i)
            self.assertTrue(ok, f"retry {i} fav={fav} blocked ({why})")
            p.record_attempt("sol", "Up", fav, 0.70 + 0.02 * i)

    def test_selector_flat_chase_does_not_lock(self):
        self.assertTrue(p.selector_allow("btc", "Up", 0.80, 0.80)[0])
        p.record_attempt("btc", "Up", 0.80, 0.80)
        ok, why = p.selector_allow("btc", "Up", 0.80, 0.90)
        self.assertFalse(ok); self.assertEqual(why, "retry_chase")
        self.assertFalse(p.WINS["sel"]["btc"].get("locked"))
        ok, why = p.selector_allow("btc", "Up", 0.86, 0.90)   # later strengthening still ok
        self.assertTrue(ok)

class TestPreOrderGuard(unittest.TestCase):
    """Pre-post recheck + share guard (v1.0.21). All offline: fake books, fake SDK, nothing is ever posted."""
    def setUp(self):
        p.WINS.update(ws=None, done=set(), tries={}, last={}, gate_logged=set(), gates=p.collections.Counter(), sel={})
        self.logs = []; self._log = p.log; p.log = lambda m: self.logs.append(m)
        import fillmodel; self.fm = fillmodel
    def tearDown(self): p.log = self._log

    def intent(self, shares=5, side="Up", p_side=0.865, first=True):
        i = dict(token="T", other_token="O", asset="sol", side=side, shares=shares, p_side=p_side, minsz=5, mkt_end=time.time() + 20)
        if first: i["pre_book"] = dict(asks=[(0.87, 100)], bids=[(0.86, 100)], ts=time.time())   # stale-but-recent scan book must be IGNORED
        return i
    def fetch(self, this_asks, this_bids, other_asks=((0.20, 100),), other_bids=((0.12, 100),)):
        return lambda toks: {"T": dict(asks=list(this_asks), bids=list(this_bids)), "O": dict(asks=list(other_asks), bids=list(other_bids))}

    def test_recheck_skips_collapsed_price_sol_replay(self):
        # 21:19:26 SOL Up: decided 0.865, book collapsed to 0.437 before the fill -> must not post
        q, asks = p.late_requote(self.intent(), self.fetch([(0.437, 50)], [(0.43, 50)], [(0.57, 50)], [(0.56, 50)]), self.fm)
        self.assertIsNone(q)
        self.assertTrue(any("skip recheck_below_thresh sol" in m for m in self.logs))
        self.assertTrue(p.WINS["sel"]["sol"]["locked"])
        self.assertEqual(p.selector_allow("sol", "Up", 0.9, 0.9), (False, "recheck_below_thresh"))   # locked for the window

    def test_recheck_skips_when_favorite_flipped(self):
        # our token still asks >= 0.70 (wide book) but the other side is now the favorite
        q, _ = p.late_requote(self.intent(), self.fetch([(0.72, 50)], [(0.40, 50)], [(0.62, 50)], [(0.60, 50)]), self.fm)
        self.assertIsNone(q)
        self.assertTrue(any("skip recheck_below_thresh sol favorite flipped Up->Down" in m for m in self.logs))
        self.assertTrue(p.WINS["sel"]["sol"]["locked"])

    def test_recheck_applies_to_retries_too(self):
        i = self.intent(first=False)
        self.assertIsNotNone(p.late_requote(i, self.fetch([(0.86, 80)], [(0.85, 80)]), self.fm)[0])
        p.record_attempt("sol", "Up", 0.855, 0.86)
        q, _ = p.late_requote(i, self.fetch([(0.61, 80)], [(0.60, 80)], [(0.40, 80)], [(0.39, 80)]), self.fm)
        self.assertIsNone(q)
        self.assertTrue(any("skip recheck_below_thresh sol" in m for m in self.logs))

    def test_retry_weakening_still_works_when_ask_above_thresh(self):
        i = self.intent(first=False)
        p.record_attempt("sol", "Up", 0.90, 0.91)
        q, _ = p.late_requote(i, self.fetch([(0.80, 80)], [(0.78, 80)], [(0.22, 80)], [(0.20, 80)]), self.fm)   # fav 0.79 < 0.90
        self.assertIsNone(q)
        self.assertTrue(any("skip retry_weakening sol" in m for m in self.logs))

    def test_normal_buy_uses_fresh_book_and_tight_ceiling(self):
        i = self.intent(shares=5)
        q, _ = p.late_requote(i, self.fetch([(0.86, 200)], [(0.85, 200)], [(0.15, 100)], [(0.13, 100)]), self.fm)
        self.assertEqual(q, (5, 0.88, 0.86))       # ask 0.86 + GUARD_BUF 0.02, NOT ask+3c = 0.89
        self.assertNotIn("pre_book", i)            # the scan's cached book is never used for the post

    def test_ceiling_follows_the_level_the_shares_reach(self):
        q, _ = p.late_requote(self.intent(shares=8), self.fetch([(0.86, 5), (0.87, 100)], [(0.85, 100)], [(0.15, 100)], [(0.13, 100)]), self.fm)
        self.assertEqual(q[0], 8); self.assertAlmostEqual(q[1], 0.89, places=4)   # 8 shares reach 0.87 -> 0.87+0.02, capped at ask+3c

    def test_fresh_book_error_fails_closed(self):
        def boom(toks): raise RuntimeError("net")
        q, _ = p.late_requote(self.intent(), boom, self.fm)
        self.assertIsNone(q)

    def test_overfill_alarm(self):
        self.assertTrue(p.overfill_check("sol", "Up", 5, 10.3, 4.525, "test"))
        self.assertTrue(any("OVERFILL ALERT sol Up intended 5sh but filled 10.3sh" in m for m in self.logs))
        self.logs.clear()
        self.assertFalse(p.overfill_check("sol", "Up", 5, 5.1, 4.5, "test"))     # within 5%
        self.assertFalse(p.overfill_check("sol", "Up", 5, 5.0, 4.4, "test")); self.assertEqual(self.logs, [])

    # ---- dry run through the REAL executors.LiveExecutor code path with a fake SDK (no network, nothing posted) ----
    def probe(self, this_asks, this_bids, other_asks, other_bids, fill_book=None):
        import executors
        try: import py_clob_client_v2.clob_types  # noqa: F401  (executors._post_one imports OrderType; stub it when the SDK is not installed)
        except Exception:
            import types
            pkg = types.ModuleType("py_clob_client_v2"); ct = types.ModuleType("py_clob_client_v2.clob_types"); ct.OrderType = types.SimpleNamespace(FOK="FOK")
            pkg.clob_types = ct; sys.modules["py_clob_client_v2"] = pkg; sys.modules["py_clob_client_v2.clob_types"] = ct
        calls = []
        class Fake:
            def place_market_order(s, **kw):
                calls.append(kw)
                book = fill_book if fill_book is not None else this_asks
                need = float(kw["amount"]); sh = 0.0; mx = float(kw["max_price"])
                for pr, sz in sorted(book):
                    if pr > mx + 1e-9: break
                    take = min(need / pr, sz); sh += take; need -= take * pr
                    if need < 1e-9: break
                if need > 0.01: return type("R", (), dict(ok=False, order_id=None, code="FOK", message="not filled"))()
                spent = float(kw["amount"]) - need
                return type("R", (), dict(ok=True, order_id="oid", making_amount=round(spent, 6), taking_amount=round(sh, 6), status="matched"))()
        books = {"T": dict(asks=this_asks, bids=this_bids), "O": dict(asks=other_asks, bids=other_bids)}
        fm_ = self.fm
        class Probe(executors.LiveExecutor):
            def __init__(s): s.dry_run = False; s.new = Fake(); s.templates = {}; s._lk = __import__("threading").Lock(); s.latencies = __import__("collections").deque(maxlen=10); s.posted = 0; s.creds = {}; s.client = None
            def _requote(s, i): return p.late_requote(i, lambda toks: {t: books[t] for t in toks}, fm_)
        return Probe(), calls

    def run_probe(self, ex, shares=5):
        i = dict(token="T", other_token="O", asset="sol", side="Up", shares=shares, p_side=0.865, minsz=5, mkt_end=time.time() + 20,
                 end=time.time() + 30, rate=0.01, signal_ts=time.time(), limit=0.89, tick=0.01, pre_book=dict(asks=[(0.87, 100)], bids=[(0.86, 100)], ts=time.time()))
        return ex.execute([i])[0]

    def test_dry_run_normal_order_is_share_tight(self):
        ex, calls = self.probe([(0.86, 200)], [(0.85, 200)], [(0.15, 100)], [(0.13, 100)])
        r = self.run_probe(ex)
        self.assertTrue(r["ok"]); self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["amount"], "4.4"); self.assertEqual(calls[0]["max_price"], "0.88")   # old build: 4.45 / 0.89
        self.assertLessEqual(r["shares"], 5 * 1.05); self.assertGreaterEqual(r["shares"], 5)
        self.assertFalse(p.overfill_check("sol", "Up", 5, r["shares"], r["cost"], "t"))

    def test_dry_run_sol_collapse_posts_nothing(self):
        ex, calls = self.probe([(0.437, 50)], [(0.43, 50)], [(0.57, 50)], [(0.56, 50)])
        r = self.run_probe(ex)
        self.assertFalse(r["ok"]); self.assertEqual(calls, [])       # recheck blocks it before any order is built
        self.assertTrue(any("skip recheck_below_thresh sol" in m for m in self.logs))

    def test_dry_run_collapse_between_recheck_and_fill_is_bounded_by_ceiling(self):
        # recheck sees 0.86, book then collapses to 0.437 at match time: the old build bought 10.3 shares; the dollar amount is now
        # 5 x 0.88 = $4.40 (was $4.45), and the overfill alarm is the backstop for this millisecond race
        ex, calls = self.probe([(0.86, 200)], [(0.85, 200)], [(0.15, 100)], [(0.13, 100)], fill_book=[(0.437, 200)])
        r = self.run_probe(ex)
        self.assertTrue(r["ok"]); self.assertEqual(calls[0]["amount"], "4.4")
        self.assertTrue(p.overfill_check("sol", "Up", 5, r["shares"], r["cost"], "t"))


if __name__ == "__main__":
    unittest.main()
