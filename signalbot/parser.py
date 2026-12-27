"""Turns a channel message into a Signal, or explains why it can't."""
import re
from dataclasses import dataclass
from decimal import Decimal


class SignalError(ValueError):
    """Looks like a signal, but is incomplete or inconsistent."""


@dataclass(frozen=True)
class Signal:
    symbol: str
    side: str               # "LONG" or "SHORT"
    leverage: Decimal
    entry_low: Decimal
    entry_high: Decimal
    stop: Decimal
    targets: tuple          # percentages or prices, see targets_are_percent
    targets_are_percent: bool


NUM = r"\d+(?:\.\d+)?|\.\d+"
KEYCAP = re.compile(r"[0-9]\ufe0f?\u20e3|\U0001f51f")   # 1️⃣ .. 9️⃣, 🔟


def _clean(text):
    text = KEYCAP.sub(" ", text)
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)   # 60,000 -> 60000
    text = re.sub(r"[*_`\ufe0f\u200b-\u200d]", "", text)
    return text.upper()


def looks_like_signal(text):
    t = _clean(text or "")
    return bool(re.search(r"\bPAIR\b", t) and re.search(r"ENTRY", t))


def _find(pattern, text, what):
    m = re.search(pattern, text, re.S)
    if not m:
        raise SignalError(f"could not read the {what}")
    return m


def parse(text):
    """Return a Signal, None for ordinary chat, or raise SignalError."""
    if not looks_like_signal(text):
        return None
    t = _clean(text)

    m = _find(r"\bPAIR\s*[:\-]?\s*[#$]?([A-Z0-9]+)\s*/?\s*(USDT)?(?:\.P)?\b", t, "pair")
    symbol = m[1] + (m[2] or "")
    if not symbol.endswith("USDT") or symbol == "USDT":
        raise SignalError(f"{symbol} is not a USDT pair")

    side = _find(r"POSITION\s*[:\-]?\s*(LONG|SHORT)", t, "position side")[1]
    leverage = Decimal(_find(rf"LEVERAGE\s*[:\-]?\s*({NUM})\s*X", t, "leverage")[1])

    # The dash before a price is a separator, never a minus sign.
    m = _find(rf"ENTRY[^\d.]{{0,12}}({NUM})(?:\s*(?:-|–|—|TO)\s*({NUM}))?", t, "entry")
    a = Decimal(m[1])
    b = Decimal(m[2]) if m[2] else a

    stop = Decimal(_find(
        rf"STOP\s*LOSS\s*(?:\(\s*SL\s*\))?\s*[:\-–]?\s*({NUM})(?!\s*%)(?![\d.])",
        t, "stop loss price")[1])

    block = _find(r"TAKE\s*PROFIT(.*?)STOP\s*LOSS", t, "take profits")[1]
    block = re.sub(r"\bTP\s*\d*\s*[:.)\-]?", " ", block)
    percents = re.findall(rf"({NUM})\s*%", block)
    prices = re.findall(rf"({NUM})(?!\s*%)(?![\d.])", block)
    if percents and prices:
        raise SignalError("take profits mix prices and percentages")
    targets = tuple(Decimal(x) for x in (percents or prices))
    if not targets:
        raise SignalError("could not read the take profits")

    s = Signal(symbol, side, leverage, min(a, b), max(a, b), stop, targets, bool(percents))
    _validate(s)
    return s


def parse_all(text):
    """Every signal in a message, as a list of Signal or SignalError."""
    parts = re.split(r"(?i)(?=\bpair\b[\s*_`]*[:\-])", text or "")
    parts = parts[1:] if len(parts) > 2 else [text]
    out = []
    for part in parts:
        try:
            s = parse(part)
        except SignalError as e:
            s = e
        if s is not None:
            out.append(s)
    return out


def _validate(s):
    if min(s.leverage, s.entry_low, s.stop, *s.targets) <= 0:
        raise SignalError("a value is zero")
    long = s.side == "LONG"
    if long and s.stop >= s.entry_low:
        raise SignalError("stop loss is not below the entry for a LONG")
    if not long and s.stop <= s.entry_high:
        raise SignalError("stop loss is not above the entry for a SHORT")
    ascending = long or s.targets_are_percent
    if list(s.targets) != sorted(set(s.targets), reverse=not ascending):
        raise SignalError("take profits are not in order")
    if not s.targets_are_percent:
        first = s.targets[0]
        if (long and first <= s.entry_high) or (not long and first >= s.entry_low):
            raise SignalError("first take profit is on the wrong side of the entry")
