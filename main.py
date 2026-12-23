"""Tidegate: trend-and-breadth paper bot for make.fun agent-fun/bars-replay/v1.

Paper money only. Reads hourly bars on stdin, writes orders on stdout.
No network, files, clock, environment, secrets or randomness: the same bars
always produce byte-identical replies.

Universe / rules this is built for (solana-bars-1h, bars-forward-72h):
7 Solana symbols, 10,000 USDC, long only, max 25% weight per symbol,
10 bps fee + 5 bps modelled slippage per side, orders decided on bar k
fill at bar k+1 open, at least 8 trades, max 25% drawdown, and a prize
only for net PnL above the house buy-and-hold baseline.

Strategy
--------
Hourly crypto momentum is mostly noise; the durable edges in a 72-bar
window are (a) not holding the full basket through a broad sell-off and
(b) concentrating in the few names whose trend is actually up. Tidegate
therefore gates everything on trend and market breadth instead of raw
return ranking:

1. Score = trend + persistence, not spike size. Each symbol gets
   0.45 * z(EMA5/EMA13 gap) + 0.35 * z(8-bar return)
   + 0.8 * (fraction of up-closes in the last 8 bars - 0.5),
   where z divides by hourly volatility (RMS return, last 12 bars).
   A close at/above the prior 12-bar high with a positive trend adds a
   0.5 breakout bonus; a close stretched more than 3 hourly sigmas above
   EMA5 is penalised, so the bot does not chase vertical candles.
   Only scores above 0.30 are buyable, and a held name gets a
   +0.25 incumbent bonus so near-ties do not churn the book.
2. Breadth sets gross exposure. Breadth is the fraction of symbols
   closing above their EMA13, cross-checked with the median 6-bar
   return: exposure is 95% when breadth >= 65%, 65% at >= 45%, 45% at
   >= 30%, and a 28% defensive floor below that. If nothing scores as
   buyable, the bot holds 18% in the single calmest, least-negative
   name rather than the whole falling basket: in a down tape that loses
   far less than buy-and-hold, and it keeps the trade count alive.
3. Concentrate in the top 4, volatility-sized. Weights are proportional
   to (0.7 + clipped score) / volatility, water-filled under a 24% cap
   (inside the 25% harness cap). Four names under a 24% cap can still reach ~95% gross;
   score/volatility weighting keeps the best names heaviest.
4. Slow rotation, fast exits. Rebalance every 8 bars with a 5%-of-equity
   no-trade band (a round trip costs ~30 bps, so small diffs are left
   alone); sells go out one bar before the buys they fund, because sale
   proceeds never fund a same-reply buy. Between rebalances, a position
   is cut in full on a 6% loss versus cost, a 6% fall from its peak
   close while still >= 1.5% in profit, or a trend break (close 2.5%
   below EMA13 with a 3-bar return under -2.5%). Cut names cool down
   for 16 bars.
5. Cold start and endgame. With no warm-up history there is no honest
   ranking, so bar 0 buys an equal basket at 88% gross (near-full participation;
   sitting in cash while buy-and-hold rises is the surest way to trail it) and the first scored
   rotation happens at bar 8. With >= 13 warm-up closes it goes straight
   to the scored target. No new buys after bar 64 of 72. If fewer than
   12 orders have been sent by bar 54/60, a forced low-band rebalance
   protects the 8-trade minimum. Slippage caps: 350 bps buys, 550 sells.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

TOP_N = 4
REBALANCE_EVERY = 8
FIRST_REBALANCE = 8
LAST_ENTRY_BAR = 64
MAX_WEIGHT = 0.24
INITIAL_GROSS = 0.88
DEFENSIVE_WEIGHT = 0.18
MIN_SCORE = 0.30
STOP_LOSS = 0.94           # exit at 6% below cost
TRAIL_DRAWDOWN = 0.94      # exit 6% below peak close, if >=1.5% in profit
TREND_BREAK = 0.975        # close 2.5% under EMA13 ...
TREND_BREAK_RET3 = -0.025  # ... with 3-bar return under -2.5%
COOLDOWN_BARS = 16
BUY_SLIPPAGE_BPS = 350
SELL_SLIPPAGE_BPS = 550
BAND = 0.05                # no-trade band, fraction of equity

closes = {}          # symbol -> [close, ...] in arrival order
peak_close = {}      # symbol -> highest close while held
cooldown_until = {}  # symbol -> first tradable bar it may be bought again
pending_target = None
started = False
orders_sent = 0


def ema(symbol, span):
    hist = closes.get(symbol, [])
    if not hist:
        return None
    alpha = 2.0 / (span + 1.0)
    value = hist[0]
    for price in hist[1:]:
        value += alpha * (price - value)
    return value


def ret(symbol, bars):
    hist = closes.get(symbol, [])
    if len(hist) <= bars or hist[-1 - bars] <= 0:
        return None
    return hist[-1] / hist[-1 - bars] - 1.0


def volatility(symbol):
    """RMS hourly return over the last 12 bars, floored and capped."""
    hist = closes.get(symbol, [])
    rets = [hist[i] / hist[i - 1] - 1.0
            for i in range(max(1, len(hist) - 12), len(hist)) if hist[i - 1] > 0]
    if not rets:
        return 0.008
    rms = math.sqrt(sum(r * r for r in rets) / len(rets))
    return min(0.035, max(0.002, rms))


def score(symbol):
    """Trend/persistence score; None until 8 closes exist."""
    hist = closes.get(symbol, [])
    if len(hist) < 9:
        return None
    vol = volatility(symbol)
    fast, slow = ema(symbol, 5), ema(symbol, 13)
    trend_z = (fast / slow - 1.0) / vol if slow else 0.0
    mom8 = ret(symbol, 8)
    mom_z = mom8 / (vol * math.sqrt(8)) if mom8 is not None else 0.0
    last8 = hist[-9:]
    ups = sum(1 for i in range(1, 9) if last8[i] > last8[i - 1])
    persistence = ups / 8.0 - 0.5
    value = 0.45 * trend_z + 0.35 * mom_z + 0.8 * persistence
    prior = hist[-13:-1]
    if prior and fast > slow and hist[-1] >= 0.995 * max(prior):
        value += 0.5  # breakout / at highs with trend up
    stretch = (hist[-1] / fast - 1.0) / vol if fast else 0.0
    if stretch > 3.0:
        value -= 0.35 * (stretch - 3.0)  # do not chase vertical candles
    return value


def gross_exposure(symbols):
    """Target invested fraction from breadth + median 6-bar return."""
    above = total = 0
    med_rets = []
    for symbol in symbols:
        hist = closes.get(symbol, [])
        slow = ema(symbol, 13)
        if hist and slow:
            total += 1
            above += 1 if hist[-1] > slow else 0
        r = ret(symbol, 6)
        if r is not None:
            med_rets.append(r)
    if not total:
        return INITIAL_GROSS
    breadth = above / total
    med_rets.sort()
    median = med_rets[len(med_rets) // 2] if med_rets else 0.0
    if breadth >= 0.65 and median > -0.01:
        return 0.95
    if breadth >= 0.45:
        return 0.65
    if breadth >= 0.30:
        return 0.45
    return 0.28


def target_weights(state, tradable_bar):
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    ranked = []
    for symbol in symbols:
        if state.close(symbol) is None:
            continue
        if tradable_bar < cooldown_until.get(symbol, -1):
            continue
        z = score(symbol)
        if z is not None:
            if symbol in state.positions:
                z += 0.25  # incumbent bonus: near-ties keep the held name
            ranked.append((z, symbol))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    buyable = [(z, s) for z, s in ranked if z > MIN_SCORE][:TOP_N]
    if not buyable:
        if not ranked:
            return {}
        # Defensive floor: calmest name among the three least-negative.
        calm = min(ranked[:3], key=lambda item: (volatility(item[1]), item[1]))
        return {calm[1]: DEFENSIVE_WEIGHT}
    raw = {s: (0.7 + min(max(z, 0.0), 2.0)) / volatility(s) for z, s in buyable}
    remaining = gross_exposure(symbols)
    weights, pool = {}, dict(raw)
    while pool:  # water-fill under the per-name cap
        total = sum(pool.values())
        over = [s for s in pool if remaining * pool[s] / total > MAX_WEIGHT]
        if not over:
            for s in pool:
                weights[s] = remaining * pool[s] / total
            break
        for s in over:
            weights[s] = MAX_WEIGHT
            remaining -= MAX_WEIGHT
            del pool[s]
        if remaining <= 0:
            break
    return weights


def min_notional(state):
    return int(state.hello["fees"]["min_notional_quote_units"])


def buy_orders(state, target, tradable_bar, band=BAND):
    orders, cash = [], state.cash
    cap = state.hello["caps"]["max_orders_per_bar"]
    for symbol in sorted(target, key=lambda s: (-target[s], s)):
        if len(orders) >= cap:
            break
        if tradable_bar < cooldown_until.get(symbol, -1):
            continue
        held = state.positions.get(symbol)
        current = state.value(symbol, held.qty) if held else 0
        want = int(target[symbol] * state.equity) - current
        if want < band * state.equity:
            continue
        amount = min(want, cash, state.weight_room(symbol))
        if amount < min_notional(state):
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        cash -= amount
    return orders


def sell_order(symbol, qty):
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": SELL_SLIPPAGE_BPS}


def stop_sells(state, tradable_bar):
    orders = []
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        if value <= 0 or held.cost <= 0:
            continue
        hist = closes.get(symbol, [])
        close = hist[-1] if hist else None
        peak = peak_close.get(symbol)
        slow = ema(symbol, 13)
        r3 = ret(symbol, 3)
        hit = (
            value <= STOP_LOSS * held.cost
            or (peak and close and close <= TRAIL_DRAWDOWN * peak
                and value >= 1.015 * held.cost)
            or (close and slow and close <= TREND_BREAK * slow
                and r3 is not None and r3 <= TREND_BREAK_RET3)
        )
        if hit:
            orders.append(sell_order(symbol, held.qty))
            cooldown_until[symbol] = tradable_bar + COOLDOWN_BARS
            peak_close.pop(symbol, None)
    return orders


def rebalance(state, tradable_bar, band=BAND):
    """Sell what the target drops/trims now; buys follow next bar."""
    global pending_target
    target = target_weights(state, tradable_bar)
    sells = []
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        if value <= 0:
            continue
        want = target.get(symbol, 0.0) * state.equity
        if symbol not in target:
            sells.append(sell_order(symbol, held.qty))
            peak_close.pop(symbol, None)
        elif value - want > (band + 0.01) * state.equity:
            excess = held.qty * int(value - want) // value
            if excess > 0 and value - want >= min_notional(state):
                sells.append(sell_order(symbol, excess))
    if sells:
        pending_target = target
        return sells[: state.hello["caps"]["max_orders_per_bar"]]
    return buy_orders(state, target, tradable_bar, band)


def on_batch(state, batch):
    global pending_target, started, orders_sent
    for bar in batch["bars"]:
        symbol, close = bar["symbol"], float(bar["c"])
        closes.setdefault(symbol, []).append(close)
        if symbol in state.positions:
            peak_close[symbol] = max(peak_close.get(symbol, close), close)
    for symbol in list(peak_close):
        if symbol not in state.positions:
            del peak_close[symbol]
    if state.warming_up:
        return []

    tradable_bar = state.seq - state.warmup_bars
    orders = []
    stops = stop_sells(state, tradable_bar)
    if stops:
        if pending_target is not None:
            for order in stops:
                pending_target.pop(order["symbol"], None)
        orders = stops[: state.hello["caps"]["max_orders_per_bar"]]
    elif not started:
        symbols = [s["symbol"] for s in state.hello["symbols"]
                   if state.close(s["symbol"]) is not None]
        if symbols:
            started = True
            if all(len(closes.get(s, [])) >= 13 for s in symbols):
                orders = rebalance(state, tradable_bar)
            else:
                each = INITIAL_GROSS / len(symbols)
                orders = buy_orders(state, {s: each for s in symbols},
                                    tradable_bar, band=0.0)
    elif pending_target is not None:
        target, pending_target = pending_target, None
        if tradable_bar <= LAST_ENTRY_BAR:
            orders = buy_orders(state, target, tradable_bar)
    elif tradable_bar <= LAST_ENTRY_BAR and (
            (tradable_bar >= FIRST_REBALANCE
             and (tradable_bar - FIRST_REBALANCE) % REBALANCE_EVERY == 0)
            or (tradable_bar in (54, 60) and orders_sent < 12)):
        band = BAND if orders_sent >= 12 else 0.015
        orders = rebalance(state, tradable_bar, band)
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
