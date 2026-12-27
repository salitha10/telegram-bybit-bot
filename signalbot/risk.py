"""Pure maths: position size, take-profit prices, and order splitting."""
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_DOWN, ROUND_HALF_UP


class Skip(Exception):
    """A valid signal that the rules say not to trade."""


@dataclass(frozen=True)
class Instrument:
    tick: D
    step: D
    min_qty: D
    max_qty: D
    min_notional: D
    max_leverage: D
    leverage_step: D = D("0.01")


@dataclass(frozen=True)
class Plan:
    entries: tuple          # ((price, qty), ...)
    stop: D
    leverage: D
    risk_usdt: D
    margin_usdt: D


def to_tick(price, tick):
    return (price / tick).quantize(D(1), ROUND_HALF_UP) * tick


def to_step(qty, step):
    return (qty / step).quantize(D(1), ROUND_DOWN) * step


def make_plan(sig, inst, price, cfg):
    mid = (sig.entry_low + sig.entry_high) / 2
    long = sig.side == "LONG"
    sl_dist = abs(mid - sig.stop)
    sl_pct = sl_dist / mid * 100
    if sl_pct > cfg.max_sl_distance_pct:
        raise Skip(f"stop loss is {sl_pct:.1f}% away (limit {cfg.max_sl_distance_pct}%)")
    if abs(price - mid) / mid * 100 > cfg.max_price_gap_pct:
        raise Skip(f"market price {price} is too far from the entry; possible typo")
    if (long and price <= sig.stop) or (not long and price >= sig.stop):
        raise Skip(f"price {price} is already past the stop loss {sig.stop}")

    lev = min(sig.leverage, cfg.max_leverage, inst.max_leverage)
    lev = max(to_step(lev, inst.leverage_step), D(1))
    by_risk = cfg.account_size * cfg.risk_pct / 100 / sl_dist
    by_margin = cfg.account_size * cfg.max_margin_pct / 100 * lev / mid
    qty = min(by_risk, by_margin)

    # Half at each end of the zone, the end nearest the market first.
    near, far = (sig.entry_high, sig.entry_low) if long else (sig.entry_low, sig.entry_high)
    half = to_step(qty / 2, inst.step)
    def ok(p, q):
        return inst.min_qty <= q <= inst.max_qty and p * q >= inst.min_notional
    if near != far and ok(near, half) and ok(far, half):
        entries = ((to_tick(near, inst.tick), half), (to_tick(far, inst.tick), half))
    else:
        # One order at the zone midpoint. Slightly too small beats over-risking.
        q = min(to_step(qty, inst.step), inst.max_qty)
        if not ok(mid, q):
            raise Skip("position would be below Bybit's minimum order size")
        entries = ((to_tick(mid, inst.tick), q),)
    stop = to_tick(sig.stop, inst.tick)
    if any(p == stop for p, _ in entries):
        raise Skip("entry and stop loss round to the same price")
    return Plan(entries, stop, lev,
                sum(abs(p - stop) * q for p, q in entries),
                sum(p * q for p, q in entries) / lev)


def target_prices(targets, are_percent, side, leverage, avg, tick, percent_means):
    if not are_percent:
        return [to_tick(t, tick) for t in targets]
    sign = 1 if side == "LONG" else -1
    div = leverage if percent_means == "roi" else D(1)
    out = [to_tick(avg * (1 + sign * t / div / 100), tick) for t in targets]
    if min(out) <= 0:
        raise Skip("a take-profit percentage gives a price below zero")
    return out


def weights(n, split):
    """Close shares for n targets; extra shares are folded into the last one."""
    if n <= len(split):
        return list(split[:n - 1]) + [sum(split[n - 1:])]
    return [D(100) / n] * n


def split_qty(size, shares, inst):
    """Split size by {level: share}. Pieces that are too small roll forward."""
    total, out, carry = sum(shares.values()), {}, D(0)
    levels = sorted(shares)
    used = D(0)
    for lv in levels[:-1]:
        q = to_step(size * shares[lv] / total + carry, inst.step)
        if q < inst.min_qty or size - used - q < inst.min_qty:
            carry += size * shares[lv] / total
            continue
        carry = D(0)
        out[lv] = q
        used += q
    out[levels[-1]] = size - used
    return out
