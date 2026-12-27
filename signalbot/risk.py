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
    qty: D
    stop: D
    leverage: D
    risk_usdt: D
    margin_usdt: D


def to_tick(price, tick):
    return (price / tick).quantize(D(1), ROUND_HALF_UP) * tick


def to_step(qty, step):
    return (qty / step).quantize(D(1), ROUND_DOWN) * step


def in_zone(sig, price):
    return sig.entry_low <= price <= sig.entry_high


def check_price(sig, price, cfg):
    """Raise Skip if this signal should not be traded at all."""
    long = sig.side == "LONG"
    mid = (sig.entry_low + sig.entry_high) / 2
    sl_pct = abs(mid - sig.stop) / mid * 100
    if sl_pct > cfg.max_sl_distance_pct:
        raise Skip(f"stop loss is {sl_pct:.1f}% away (limit {cfg.max_sl_distance_pct}%)")
    if (long and price <= sig.stop) or (not long and price >= sig.stop):
        raise Skip(f"price {price} is already past the stop loss {sig.stop}")
    if abs(price - mid) / mid * 100 > cfg.max_price_gap_pct:
        raise Skip(f"market price {price} is too far from the entry; possible typo")


def make_plan(sig, inst, price, cfg):
    """Size one market order at the given price."""
    lev = min(sig.leverage, cfg.max_leverage, inst.max_leverage)
    lev = max(to_step(lev, inst.leverage_step), D(1))
    stop = to_tick(sig.stop, inst.tick)
    dist = abs(price - stop)
    if dist == 0:
        raise Skip("entry and stop loss round to the same price")
    by_risk = cfg.account_size * cfg.risk_pct / 100 / dist
    by_margin = cfg.account_size * cfg.max_margin_pct / 100 * lev / price
    qty = min(to_step(min(by_risk, by_margin), inst.step), inst.max_qty)
    if qty < inst.min_qty or qty * price < inst.min_notional:
        raise Skip("position would be below Bybit's minimum order size")
    return Plan(qty, stop, lev, dist * qty, price * qty / lev)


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
