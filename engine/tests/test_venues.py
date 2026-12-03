"""Unit tests for both exchange adapters (international polymarket.com and Polymarket US).
Offline by default (fake data, fake keys, no orders ever). Set TW_NET=1 to also run read-only checks against the live public APIs.
Run: python -m unittest discover -s tests -v   (from the engine folder)"""
import os, sys, json, time, base64, binascii, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import venue_us, executors, fillmodel as fm

FAKE_ID = "11111111-2222-3333-4444-555555555555"
FAKE_SK = base64.b64encode(bytes(range(64))).decode()      # fake 64-byte secret (seed = first 32 bytes)
NET = os.environ.get("TW_NET") == "1"

def yes_book():
    return {"marketSlug": "cpc-btc-updown-5m-x", "bids": [{"px": {"value": "0.4700"}, "qty": "120"}, {"px": {"value": "0.4500"}, "qty": "50"}],
            "offers": [{"px": {"value": "0.5000"}, "qty": "80"}, {"px": {"value": "0.5200"}, "qty": "300"}]}

class TestUSSigning(unittest.TestCase):
    def test_rfc8032_vector(self):
        sk = binascii.unhexlify("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        sig = venue_us.sign(base64.b64encode(sk).decode(), b"")
        self.assertEqual(sig.hex(), "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    def test_headers_verify(self):
        from Crypto.PublicKey import ECC
        from Crypto.Signature import eddsa
        h = venue_us.auth_headers(FAKE_ID, FAKE_SK, "post", "/v1/orders", ts_ms=1700000000000)
        self.assertEqual(h["X-PM-Access-Key"], FAKE_ID); self.assertEqual(h["X-PM-Timestamp"], "1700000000000")
        pub = ECC.construct(curve="Ed25519", seed=bytes(range(32))).public_key()
        eddsa.new(pub, "rfc8032").verify(b"1700000000000POST/v1/orders", base64.b64decode(h["X-PM-Signature"]))  # raises if bad
    def test_paste_parsing(self):
        for t in (f"Key ID: {FAKE_ID}\nSecret Key: {FAKE_SK}", json.dumps({"keyId": FAKE_ID, "secretKey": FAKE_SK}), f"{FAKE_SK}  {FAKE_ID}"):
            self.assertEqual(venue_us.parse_text(t), {"key_id": FAKE_ID, "secret_key": FAKE_SK})
        self.assertFalse(venue_us.plausible(FAKE_ID, FAKE_SK)); self.assertTrue(venue_us.plausible("abc", "xyz"))

class TestUSMarketData(unittest.TestCase):
    def test_book_conversion(self):
        b = venue_us.convert_book(yes_book(), ts=1.0)
        self.assertEqual(b["Up"]["asks"][0], (0.5, 80.0)); self.assertEqual(b["Up"]["bids"][0], (0.47, 120.0))
        self.assertEqual(b["Down"]["asks"], [(0.53, 120.0), (0.55, 50.0)])      # 1 - YES bids, cheapest first
        self.assertEqual(b["Down"]["bids"], [(0.5, 80.0), (0.48, 300.0)])        # 1 - YES offers, best first
    def test_market_parse(self):
        ev = {"event": {"slug": "btc-updown-5m-2026-11-30-1200z", "markets": [{"slug": "cpc-btc-updown-5m-2026-11-30-1200z", "question": "BTC Up or Down 5m", "orderPriceMinTickSize": 0.01, "minimumTradeQty": 0.01}]}}
        ws = 1796040000  # 2026-11-30 12:00 UTC
        self.assertEqual(venue_us.window_slug("btc", ws), "btc-updown-5m-2026-11-30-1200z")
        with mock.patch.object(venue_us, "G", return_value=ev) as g:
            venue_us._MK.clear(); m = venue_us.market("btc", ws)
            g.assert_called_with("/v1/events/slug/btc-updown-5m-2026-11-30-1200z")
        self.assertEqual(m["up"], "cpc-btc-updown-5m-2026-11-30-1200z#Up"); self.assertEqual(m["cid"], "cpc-btc-updown-5m-2026-11-30-1200z")
        self.assertEqual((m["end"] - m["ws"], m["fee"], m["tick"]), (300, 0.0695, 0.01))
        self.assertIsNone(venue_us.market("doge", ws))                           # not listed on Polymarket US
    def test_books_tokens(self):
        venue_us._BK.clear()
        with mock.patch.object(venue_us, "G", return_value={"marketData": yes_book()}):
            bk = venue_us.books(["s1#Up", "s1#Down"])
        self.assertEqual(bk["s1#Up"]["asks"][0][0], 0.5); self.assertEqual(bk["s1#Down"]["asks"][0][0], 0.53)
    def test_resolution(self):
        for val, want in ((1, "Up"), (0, "Down")):
            with mock.patch.object(venue_us, "G", return_value={"slug": "s", "settlement": val}):
                self.assertEqual(venue_us.resolution("s"), want)
        with mock.patch.object(venue_us, "G", return_value=None): self.assertIsNone(venue_us.resolution("s"))
        lag = lambda path: None if path.endswith("/settlement") else {"market": {"status": "MARKET_STATUS_RESOLVED", "marketSides": [{"description": "Yes", "price": "0"}, {"description": "No", "price": "1"}]}}
        with mock.patch.object(venue_us, "G", side_effect=lag): self.assertEqual(venue_us.resolution("s"), "Down")   # settlement record lagging
        opn = lambda path: None if path.endswith("/settlement") else {"market": {"status": "MARKET_STATUS_OPEN", "marketSides": [{"description": "Yes", "price": "0.97"}]}}
        with mock.patch.object(venue_us, "G", side_effect=opn): self.assertIsNone(venue_us.resolution("s"))

class TestUSExecutor(unittest.TestCase):
    def setUp(self): self.ex = venue_us.USExecutor({"KEY_ID": FAKE_ID, "SECRET_KEY": FAKE_SK}, dry_run=True)
    def test_order_payloads(self):
        up = self.ex.build(dict(token="cpc-btc-x#Up", shares=5, limit=0.62, tick=0.01))
        self.assertEqual((up["intent"], up["price"]["value"], up["quantity"], up["tif"], up["type"]), ("ORDER_INTENT_BUY_LONG", "0.6200", 5.0, "TIME_IN_FORCE_FILL_OR_KILL", "ORDER_TYPE_LIMIT"))
        dn = self.ex.build(dict(token="cpc-btc-x#Down", shares=7.5, limit=0.40, tick=0.01))
        self.assertEqual((dn["intent"], dn["price"]["value"], dn["marketSlug"]), ("ORDER_INTENT_BUY_SHORT", "0.6000", "cpc-btc-x"))   # YES-price convention
    def test_dry_run_never_posts(self):
        with mock.patch.object(venue_us.S, "request", side_effect=AssertionError("network used")):
            r = self.ex.execute([dict(token="s#Up", shares=5, limit=0.5, tick=0.01, rate=0.0695)])
        self.assertEqual(r[0]["reason"], "dry_run"); self.assertEqual(self.ex.posted, 0)
    def test_fill_parsing(self):
        resp = {"id": "o1", "executions": [{"type": "EXECUTION_TYPE_NEW", "lastShares": "0"},
                                           {"type": "EXECUTION_TYPE_FILL", "lastShares": "5", "lastPx": {"value": "0.61"}, "commissionNotionalCollected": {"value": "0.02"}}]}
        self.assertEqual(venue_us.USExecutor.parse_fills(resp, "Up", 0.0695), (5.0, 3.05, 0.02, [(0.61, 5.0)]))
        sh, cost, fee, lv = venue_us.USExecutor.parse_fills({"executions": [{"lastShares": "5", "lastPx": {"value": "0.60"}}]}, "Down", 0.0695)
        self.assertEqual((sh, round(cost, 4), lv), (5.0, 2.0, [(0.4, 5.0)])); self.assertAlmostEqual(fee, fm.fee_usdc(5, 0.4, 0.0695))
    def test_interface(self):
        for f in ("execute", "wallet_balance", "latency_stats", "hold_entries", "redeemable_cids", "redeem"): self.assertTrue(callable(getattr(self.ex, f)))
        self.assertTrue(self.ex.auto_settles); self.assertFalse(self.ex.hold_entries())

class TestPaperExecutorBothVenues(unittest.TestCase):
    """The paper executor (and thus strategy fills) is shared: it only needs books in (price, size) form - same for both venues."""
    def test_same_fill_logic(self):
        bk_us = venue_us.convert_book(yes_book())
        bk_int = {"tokU": dict(asks=[(0.5, 80.0), (0.52, 300.0)], bids=[(0.47, 120.0)])}
        ex_us = executors.PaperExecutor(lambda t: {"s#Up": bk_us["Up"]}, (0, 0)); ex_int = executors.PaperExecutor(lambda t: bk_int, (0, 0))
        a = ex_us.execute([dict(token="s#Up", shares=10, limit=0.51, rate=0.0695)])[0]; b = ex_int.execute([dict(token="tokU", shares=10, limit=0.51, rate=0.0695)])[0]
        self.assertTrue(a["ok"] and b["ok"]); self.assertEqual((a["cost"], a["fee"]), (b["cost"], b["fee"]))

class TestInternationalAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import engine; cls.e = engine
    def test_market_parse(self):
        e = self.e
        g = [{"slug": "btc-updown-5m-1796040000", "markets": [{"question": "q", "conditionId": "0xabc", "clobTokenIds": '["111","222"]', "outcomes": '["Up","Down"]', "feeSchedule": {"rate": 0.072}, "orderPriceMinTickSize": 0.01, "orderMinSize": 5}]}]
        with mock.patch.object(e, "G", return_value=g):
            e.MK.clear(); m = e.market("btc", 1796040000)
        self.assertEqual((m["up"], m["down"], m["cid"], m["fee"]), ("111", "222", "0xabc", 0.072))
    def test_books_rest(self):
        e = self.e
        resp = mock.Mock(); resp.json.return_value = [{"asset_id": "111", "asks": [{"price": "0.52", "size": "10"}, {"price": "0.5", "size": "5"}], "bids": [{"price": "0.48", "size": "9"}]}]
        with mock.patch.object(e.S, "post", return_value=resp): bk = e.books(["111"])
        self.assertEqual(bk["111"]["asks"], [(0.5, 5.0), (0.52, 10.0)])
    def test_resolution(self):
        e = self.e; resp = mock.Mock(); resp.json.return_value = {"tokens": [{"outcome": "Up", "winner": False}, {"outcome": "Down", "winner": True}]}
        with mock.patch.object(e.S, "get", return_value=resp): self.assertEqual(e.resolution("0xabc", "s"), "Down")

class TestVenueSwitch(unittest.TestCase):
    def test_switch_only_changes_adapter(self):
        import importlib, engine
        e = importlib.reload(engine)
        with mock.patch.object(e, "log"):
            self.assertEqual(e.set_venue(None), "international"); self.assertEqual(len(e.ASSETS), 7)
            sizing = (e.fm.size_for, e.STAKE_FRAC, e.MAX_MIN_FRAC); ev = e.evaluate
            self.assertEqual(e.set_venue("us"), "us")
        self.assertEqual(sorted(e.ASSETS), ["btc", "eth", "sol", "xrp"])
        self.assertIs(e.market, venue_us.market); self.assertIs(e.books, venue_us.books); self.assertIs(e.resolution, venue_us.resolution)
        self.assertEqual(sizing, (e.fm.size_for, e.STAKE_FRAC, e.MAX_MIN_FRAC)); self.assertIs(ev, e.evaluate)   # strategy untouched
        importlib.reload(engine)

@unittest.skipUnless(NET, "set TW_NET=1 for live read-only API checks")
class TestLivePublicData(unittest.TestCase):
    def _ws(self): return int(time.time()) // 300 * 300
    def test_us_live(self):
        venue_us._MK.clear(); ws = self._ws(); found = withbook = 0
        for a in venue_us.US_ASSETS:
            m = venue_us.market(a, ws) or venue_us.market(a, ws + 300)
            if not m: continue
            found += 1; bk = venue_us.books([m["up"], m["down"]])
            if m["up"] not in bk: continue          # a window that just opened can have an empty book for a moment
            withbook += 1; u, d = bk[m["up"]], bk[m["down"]]
            if u["bids"] and d["asks"]: self.assertAlmostEqual(u["bids"][0][0] + d["asks"][0][0], 1.0, places=4)
        if found < 3 or withbook < 2: self.skipTest(f"Polymarket US has no live books right now (found={found}, withbook={withbook})")
        old = venue_us.market("btc", ws - 1800)
        if not old: self.skipTest("Polymarket US: previous window not listed")
        self.assertIn(venue_us.resolution(old["cid"]), ("Up", "Down"))
    def test_international_live(self):
        import engine
        engine.MK.clear(); ws = self._ws(); m = engine.market("btc", ws)
        self.assertTrue(m and m["up"] and m["down"])
        bk = engine.books([m["up"], m["down"]]); self.assertIn(m["up"], bk)
        old = engine.market("btc", ws - 1800); self.assertIn(engine.resolution(old["cid"], old["slug"]), ("Up", "Down"))

if __name__ == "__main__": unittest.main(verbosity=2)
