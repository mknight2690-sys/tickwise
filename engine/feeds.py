"""Live data hubs: Polymarket CLOB book websocket + REST fallback, and kick flags for the event loop."""
import json, time, threading
from websockets.sync.client import connect

CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
now = time.time
FRESH = 1.0  # seconds: websocket book is fresh enough to skip REST


def _levels(rows, reverse=False):
    out = []
    for x in rows or []:
        if isinstance(x, dict):
            p, sz = float(x.get("price", 0)), float(x.get("size", 0))
        else:
            p, sz = float(x[0]), float(x[1])
        if sz > 0:
            out.append((p, sz))
    out.sort(key=lambda z: z[0], reverse=reverse)
    return out


def _aid(d):
    return str(d.get("asset_id") or d.get("assetId") or d.get("assetID") or "")


class BookHub:
    def __init__(self, rest_fn=None, on_tick=None):
        self.rest = rest_fn
        self.on_tick = on_tick
        self.lock = threading.Lock()
        self.books = {}          # token -> {asks, bids, ts}
        self.want = set()
        self._subbed = set()
        self._send = None
        self.ok = 0.0
        self.n_evt = 0

    def get(self, token, max_age=FRESH):
        with self.lock:
            b = self.books.get(str(token))
        if not b or (max_age is not None and now() - b["ts"] > max_age):
            return None
        return b

    def get_many(self, tokens, max_age=FRESH):
        out = {}
        for t in tokens:
            b = self.get(t, max_age)
            if b:
                out[t] = b
        return out

    def fresh(self, token, max_age=FRESH):
        return self.get(token, max_age) is not None

    def subscribe(self, tokens):
        tokens = {str(t) for t in tokens if t}
        with self.lock:
            self.want |= tokens
            new = [t for t in tokens if t not in self._subbed]
        if new and self._send:
            try:
                self._send(json.dumps({"assets_ids": new, "operation": "subscribe"}))
                with self.lock:
                    self._subbed.update(new)
            except Exception:
                pass

    def evict(self, tokens):
        tokens = {str(t) for t in tokens if t}
        with self.lock:
            drop = [t for t in tokens if t in self._subbed]
            self.want -= tokens
        if drop and self._send:
            try:
                self._send(json.dumps({"assets_ids": drop, "operation": "unsubscribe"}))
                with self.lock:
                    for t in drop:
                        self._subbed.discard(t)
                        self.books.pop(t, None)
            except Exception:
                pass

    def _apply_book(self, token, bids, asks, ts=None):
        if not token:
            return
        rec = dict(bids=_levels(bids, reverse=True), asks=_levels(asks, reverse=False), ts=now() if ts is None else ts)
        with self.lock:
            self.books[str(token)] = rec
            self.ok = now()
            self.n_evt += 1
        if self.on_tick:
            self.on_tick()

    def _apply_change(self, token, price, size, side):
        if not token:
            return
        token, price, size = str(token), float(price), float(size)
        is_bid = str(side).upper() in ("BUY", "BID")
        with self.lock:
            b = self.books.get(token)
            if not b:
                return
            key = "bids" if is_bid else "asks"
            lv = [(p, s) for p, s in b[key] if abs(p - price) > 1e-12]
            if size > 0:
                lv.append((price, size))
            lv.sort(key=lambda z: z[0], reverse=is_bid)
            b[key] = lv
            b["ts"] = now()
            self.ok = now()
            self.n_evt += 1
        if self.on_tick:
            self.on_tick()

    def handle(self, msg):
        if not msg or msg in ("PONG", "PING"):
            return
        try:
            d = json.loads(msg)
        except Exception:
            return
        rows = d if isinstance(d, list) else [d]
        for ev in rows:
            if not isinstance(ev, dict):
                continue
            typ = ev.get("event_type") or ev.get("type") or ev.get("eventType")
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else ev
            if typ in ("book", "snapshot"):
                self._apply_book(_aid(payload) or _aid(ev), payload.get("bids"), payload.get("asks"))
            elif typ in ("price_change", "price_changes"):
                changes = payload.get("price_changes") or payload.get("priceChanges") or payload.get("changes") or []
                for c in changes:
                    self._apply_change(_aid(c) or _aid(payload), c.get("price"), c.get("size"), c.get("side"))
            elif typ == "best_bid_ask":
                token = _aid(payload) or _aid(ev)
                # only bump tops if we already have a book; don't invent a one-level book that hides depth
                if token and self.get(token, max_age=60):
                    bb, ba = payload.get("best_bid") or payload.get("bestBid"), payload.get("best_ask") or payload.get("bestAsk")
                    # leave depth as-is; ts bump so we know it's live
                    with self.lock:
                        if token in self.books:
                            self.books[token]["ts"] = now()
                            self.ok = now()

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                with connect(CLOB_WS, open_timeout=10, max_size=2**23) as ws:
                    self._send = ws.send
                    with self.lock:
                        ids = list(self.want)
                        self._subbed = set()
                    if ids:
                        ws.send(json.dumps({"assets_ids": ids, "type": "market", "initial_dump": True, "custom_feature_enabled": True}))
                        with self.lock:
                            self._subbed.update(ids)
                    last_ping = now()
                    while True:
                        if now() - last_ping >= 10:
                            try:
                                ws.send("PING")
                            except Exception:
                                break
                            last_ping = now()
                        try:
                            msg = ws.recv(timeout=5)
                        except TimeoutError:
                            continue
                        self.handle(msg)
            except Exception:
                self._send = None
                time.sleep(1.5)
