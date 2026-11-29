"""Shared order/fill/fee/min-size rules: ONE implementation used by Paper and Live paths."""
import math
MIN_SHARES = 5          # CLOB orderMinSize for these markets
MIN_NOTIONAL = 1.0      # marketable BUY needs >= $1 (learned live Nov 9)
DEPTH_FRAC = 0.5        # PAPER conservatism: only count 50% of displayed size at each ask level

def fee_usdc(shares, p, rate):
    """taker fee = C * rate * p * (1-p), 5 dp, dust -> 0 (docs.polymarket.com/trading/fees)"""
    f = round(shares * rate * p * (1 - p) + 1e-12, 5)
    return f if f >= 1e-5 else 0.0

def sim_buy(asks, shares, limit, depth_frac=1.0):
    """FOK taker buy. asks=[(price,size)] ascending. Walk levels <= limit using depth_frac of displayed size; all-or-nothing."""
    need = shares; cost = 0.0; lv = []
    for p, sz in asks:
        if p > limit + 1e-9: break
        q = min(need, sz * depth_frac)
        if q <= 0: continue
        lv.append((p, q)); cost += p * q; need -= q
        if need <= 1e-9: return cost, lv
    return None

def valid_order(shares, limit_price):
    return shares >= MIN_SHARES and shares * limit_price >= MIN_NOTIONAL

def min_valid_shares(ask):
    """Smallest share count that clears 5-share and $1 notional minimums."""
    ask = max(float(ask), 1e-9)
    return max(MIN_SHARES, math.ceil(MIN_NOTIONAL / ask - 1e-12))

# Cash below this cannot cover any valid marketable BUY ($1 notional + taker-fee cushion).
MIN_ORDER_CASH = 1.10

def order_cost(shares, ask, rate, slip=0.0):
    px = min(float(ask) + float(slip), 0.99)
    return shares * (float(ask) + float(slip)) + fee_usdc(shares, px, rate)

def size_for(equity, cash, ask, rate, stake_frac=0.10, max_min_frac=0.25, slip=0.01):
    """Stake 10% of equity. If that is below the exchange minimum (5 shares / $1),
    size up to the minimum when cash covers it (incl. fee + slippage). Otherwise skip.
    max_min_frac is kept in the signature but is not a stop — we trade until cash
    cannot cover the minimum order."""
    ask = float(ask)
    if ask <= 0 or cash < MIN_NOTIONAL:
        return 0
    shares = math.floor(float(stake_frac) * float(equity) / ask)
    need = min_valid_shares(ask)
    if shares < need:
        shares = need
    while shares >= need and order_cost(shares, ask, rate, slip) > cash + 1e-9:
        shares -= 1
    if shares < need or not valid_order(shares, ask):
        return 0
    return int(shares)

MIN_LIVE_EDGE = 0.03  # keep edge after fees strictly above this at the limit price


def edge_after_fee(pside, price, rate):
    p = float(price)
    return float(pside) - p - float(rate) * p * (1.0 - p)


def depth_at_or_below(asks, limit, depth_frac=1.0):
    tot = 0.0
    for p, sz in asks or []:
        if p > limit + 1e-9:
            break
        tot += sz * depth_frac
    return tot


def snap_tick(price, tick):
    tick = float(tick or 0.01)
    return round(round(float(price) / tick) * tick, 8)


def live_quote(asks, pside, edge, rate, tick, cash, equity, stake_frac=0.10, max_min_frac=0.25, min_edge=MIN_LIVE_EDGE, depth_frac=1.0):
    """Live FOK quote from a fresh book.
    limit = best ask + min(0.03, edge/2), snapped to tick, then reduced so edge_after_fee > min_edge
    (never below the best ask). Size = 10% stake, capped to displayed depth at or below the limit,
    never below 5 shares / $1 notional. Returns (shares, limit, ask) or None."""
    if not asks:
        return None
    ask = float(asks[0][0])
    tick = float(tick or 0.01)
    slip = min(0.03, max(0.0, float(edge) / 2.0))
    limit = min(0.99, snap_tick(ask + slip, tick))
    if limit < ask - 1e-12:
        limit = min(0.99, snap_tick(ask, tick))
        if limit < ask - 1e-12:
            limit = round(math.ceil(ask / tick - 1e-12) * tick, 8)
    while limit > ask + 1e-12 and edge_after_fee(pside, limit, rate) <= min_edge:
        limit = round(limit - tick, 8)
    if edge_after_fee(pside, limit, rate) <= min_edge:
        return None
    shares = size_for(equity, cash, ask, rate, stake_frac, max_min_frac, slip=max(0.0, limit - ask))
    cap = math.floor(depth_at_or_below(asks, limit, depth_frac) + 1e-9)
    shares = min(shares, cap)
    if shares < MIN_SHARES or not valid_order(shares, limit):
        return None
    return int(shares), float(limit), ask
