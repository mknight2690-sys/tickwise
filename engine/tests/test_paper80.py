"""Offline unit tests for the late-favorite trader (paper80.py): rule (either side), entry window 40s..2s, spread filter, 95c cap, default 70% favorite,
sizing, $10 default paper bank, geoblock gate and wallet gate for live mode (fake executor - nothing is ever posted).
No network, no keys. Run: python -m unittest discover -s tests -v   (from the engine folder)"""
import os, sys, json, tempfile, unittest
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

    def test_defaults_are_70_and_40(self):
        self.assertEqual(p.THRESH, 0.70)
        self.assertEqual(p.TAU_MAX, 40.0)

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

    def test_skips_when_more_than_40s_left(self):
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

if __name__ == "__main__":
    unittest.main()
