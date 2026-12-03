"""Offline unit tests for the late-favorite paper trader (paper80.py): rule, spread filter, sizing, $10 default bank, paper-only guard.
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
        p.MK.clear()
    def tearDown(self): p.BASE = self._b

    def run_decide(self, up, dn, tau=15.0):
        ws = int(p.now() // 300) * 300
        m = dict(asset="btc", ws=ws, end=p.now() + tau, slug="btc-updown-5m-x", cid="0xabc", Up="U", Down="D", fee=0.05, tick=0.01, minsz=5)
        st = p.load_state()
        with mock.patch.object(p, "market", lambda a, w: m if a == "btc" else None), \
             mock.patch.object(p, "books", lambda toks: {t: {"U": up, "D": dn}[t] for t in toks if t in ("U", "D")}), \
             mock.patch.object(p.time, "sleep", lambda s: None):
            p.decide(st, ws)
        return st

    def test_default_bank_is_10(self):
        self.assertEqual(p.load_state()["cash"], 10.0)
        self.assertEqual(p.BANK0, 10.0)

    def test_buys_favorite_at_or_above_80(self):
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86))
        self.assertEqual(len(st["open"]), 1)
        self.assertEqual(st["open"][0]["side"], "Down")
        self.assertGreaterEqual(st["open"][0]["shares"], 5)
        self.assertLess(st["cash"], 10.0)

    def test_skips_below_80(self):
        st = self.run_decide(book(0.20, 0.22), book(0.77, 0.79))
        self.assertEqual(st["open"], [])
        self.assertEqual(st["cash"], 10.0)

    def test_skips_wide_spread(self):
        st = self.run_decide(book(0.01, 0.03), book(0.64, 0.97))   # mid 0.805 but spread 33c
        self.assertEqual(st["open"], [])

    def test_skips_when_more_than_20s_left(self):
        st = self.run_decide(book(0.14, 0.16), book(0.84, 0.86), tau=60)
        self.assertEqual(st["open"], [])

    def test_sizing_min_order_or_5pct(self):
        self.assertEqual(p.size_for(10.0, 10.0, 0.85, 0.05, 5, 0.01), 5)       # 5% of $10 is below the 5-share minimum
        self.assertGreaterEqual(p.size_for(1000.0, 1000.0, 0.85, 0.05, 5, 0.01), 58)  # 5% of $1000 / 0.85

    def test_guard_blocks_orders(self):
        for url in ("https://clob.polymarket.com/order", "https://clob.polymarket.com/orders", "https://example.com/x"):
            with self.assertRaises(RuntimeError): p.guarded_request("POST", url, json={})
        with self.assertRaises(RuntimeError): p.guarded_request("DELETE", "https://clob.polymarket.com/books")

    def test_no_order_or_key_code(self):
        src = open(os.path.join(os.path.dirname(p.__file__), "paper80.py"), encoding="utf-8").read()
        for bad in ("py_clob_client", "live_creds", "poly_clob", "executors", "private_key"):
            self.assertNotIn("import " + bad, src); self.assertNotIn("from " + bad, src)

if __name__ == "__main__":
    unittest.main()
