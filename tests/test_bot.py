from decimal import Decimal as D

import pytest

from signalbot.broker import BybitDemo, Order, Position, Rejected
from signalbot.config import Config
from signalbot.engine import Engine, Store
from signalbot.parser import SignalError, parse, parse_all
from signalbot.risk import Instrument, Skip, check_price, make_plan, split_qty, target_prices

REAL = """🏁 #FUTURES_SIGNAL
━━━━━━━━━━━━━━━
💎 CRYPTO ADVANCE 🥊🥊
Pair :MOVEUSDT.P
📊 Position :LONG✅
LEVERAGE 20X ( CROSS ) 🎮
⚙️ Trade Details
♟ENTRY -0.0043- 0.0041
TAKE PROFIT (TP)  ♻️
1️⃣  25%
2️⃣  50%
3️⃣  75%
4️⃣ 100%
STOP LOSS ( SL ) 0.0038
📊 Trade Management
• TP1 hit ⇒ Secure partial profits
• Trail SL after TP2
( DCA ) WAIT
✅ Use ONLY 1–3% of total deposit"""
SHORT = (REAL.replace("LONG", "SHORT").replace("0.0038", "0.0046"))
INST = Instrument(D("0.000001"), D(1), D(1), D(10**9), D(5), D(25))


@pytest.mark.parametrize("text", [REAL, " ".join(REAL.split())])
def test_parses_real_signal(text):
    s = parse(text)
    assert (s.symbol, s.side, s.leverage) == ("MOVEUSDT", "LONG", 20)
    assert (s.entry_low, s.entry_high, s.stop) == (D("0.0041"), D("0.0043"), D("0.0038"))
    assert s.targets == (25, 50, 75, 100) and s.targets_are_percent


def test_price_targets_and_formats():
    t = ("Pair: BTC/USDT Position: SHORT Leverage 10x Entry: 60,000 - 60,500 "
         "Take Profit TP1: 59,000 TP2: 58,000.5 Stop Loss: 61,500")
    s = parse(t)
    assert s.symbol == "BTCUSDT" and s.targets == (59000, D("58000.5")) and s.stop == 61500


@pytest.mark.parametrize("text", ["gm everyone 🚀", "TP1 hit ✅ 25% profit", "", "MOVEUSDT close now"])
def test_ignores_chat(text):
    assert parse(text) is None


@pytest.mark.parametrize("old,new", [
    ("( SL ) 0.0038", "( SL ) WAIT"), ("( SL ) 0.0038", "( SL ) 0.0048"),
    ("( SL ) 0.0038", "( SL ) 5%"),
    ("LONG", "WAIT"), ("20X", ""), ("-0.0043- 0.0041", "NOW"), ("MOVEUSDT.P", "MOVEUSD"),
    ("2️⃣  50%", "2️⃣  0.0045"), ("3️⃣  75%", "3️⃣  5%")])
def test_refuses_bad_signals(old, new):
    with pytest.raises(SignalError):
        parse(REAL.replace(old, new))


def test_sizing_and_targets():
    p = make_plan(parse(REAL), INST, D("0.0042"), Config())
    assert p.qty == 25000 and p.risk_usdt == 10            # 1% of 1000
    assert target_prices((D(25), D(100)), True, "LONG", D(20), D("0.0042"), INST.tick, "roi") \
        == [D("0.004253"), D("0.004410")]


def test_margin_cap():
    s = parse(REAL.replace("0.0038", "0.00409"))
    p = make_plan(s, INST, D("0.0043"), Config())
    assert p.margin_usdt <= 30


@pytest.mark.parametrize("price", ["0.0037", "0.0060"])
def test_skips_bad_price(price):
    with pytest.raises(Skip):
        check_price(parse(REAL), D(price), Config())


def test_split_rolls_small_pieces():
    i = Instrument(D(1), D(1), D(10), D(1000), D(5), D(25))
    q = split_qty(D(25), {1: D(25), 2: D(25), 3: D(25), 4: D(25)}, i)
    assert sum(q.values()) == 25 and min(q.values()) >= 10


class Fake:
    """Small exchange simulator: limit fills, reduce-only, stops, PnL."""
    def __init__(self, price, attach_stop=True):
        self.p, self.size, self.avg, self.stop, self.pnl = D(price), D(0), D(0), D(0), D(0)
        self.o, self.side, self.attach = {}, None, attach_stop
        self.fail_stop = False

    def instrument(self, s): return INST
    def price(self, s): return self.p
    def set_leverage(self, s, l): pass
    def closed_pnl(self, s, t): return self.pnl
    def position(self, s, side):
        return Position(self.size, self.avg, self.stop) if self.size and side in (None, self.side) \
            else Position(D(0), D(0), D(0))

    def enter(self, s, side, qty, link, stop):
        assert link not in self.o and not self.size
        self.o[link] = dict(side=side, qty=qty, price=self.p, stop=stop, st="Filled", f=qty)
        self.size, self.avg, self.side = qty, self.p, side
        if self.attach:
            self.stop = stop

    def take_profit(self, s, side, qty, price, link):
        assert link not in self.o
        self.o[link] = dict(side=side, qty=qty, price=price, stop=None, st="New", f=D(0))
        self.move(self.p)

    def cancel(self, s, link):
        if self.o[link]["st"] == "New":
            self.o[link]["st"] = "Cancelled"

    def order(self, s, link):
        o = self.o.get(link)
        return o and Order(o["st"], o["f"], o["qty"])

    def set_stop(self, s, stop):
        if self.fail_stop:
            raise Rejected("no")
        self.stop = stop

    def close(self, s, side, qty): self._reduce(qty, self.p)

    def _reduce(self, qty, price):
        q = min(qty, self.size)
        self.pnl += (price - self.avg) * q * (1 if self.side == "Buy" else -1)
        self.size -= q
        if not self.size:
            self.stop = D(0)
        return q

    def move(self, price):
        self.p = D(price)
        for o in self.o.values():
            if o["st"] != "New" or not (self.p <= o["price"] if o["side"] == "Buy" else self.p >= o["price"]):
                continue
            q = self._reduce(o["qty"], o["price"])
            o.update(st="Filled" if q else "Cancelled", f=q)
        if self.size and self.stop and (self.p <= self.stop if self.side == "Buy" else self.p >= self.stop):
            self._reduce(self.size, self.stop)


def setup(tmp_path, price="0.0042", text=REAL, **kw):
    f, msgs, clock = Fake(price, **kw), [], [1_000_000.0]
    e = Engine(f, Store(tmp_path / "t.db"), Config(), msgs.append, lambda: clock[0])
    e.open(7, parse(text))
    return f, e, msgs, clock


def polls(e, n=4):
    for _ in range(n):
        e.poll()


def trade(e): return e.store.all()[0]


def live(f): return [o for o in f.o.values() if o["st"] == "New"]


def entries(f): return [k for k in f.o if "-e" in k]


def test_full_win_long(tmp_path):
    f, e, _, _ = setup(tmp_path)
    assert entries(f) == ["sb7-e1"] and f.size == 25000 and f.stop == D("0.0038")
    polls(e)
    assert [o["price"] for o in live(f)] == [D("0.004253"), D("0.004305"), D("0.004358"), D("0.004410")]
    assert sum(o["qty"] for o in live(f)) == f.size
    f.move("0.00426"); polls(e); assert trade(e)["hit"] == 1 and f.stop == D("0.0038")
    f.move("0.00431"); polls(e); assert f.stop == D("0.0042")
    f.move("0.00436"); polls(e); assert f.stop == D("0.004253")
    f.move("0.0045"); polls(e)
    assert trade(e)["status"] == "closed" and f.pnl > 0 and not live(f)
    assert len(entries(f)) == 1


@pytest.mark.parametrize("start", ["0.0045", "0.0040"])
def test_waits_until_price_is_in_zone(tmp_path, start):
    f, e, msgs, _ = setup(tmp_path, start)
    polls(e)
    assert not f.o and "Waiting" in msgs[0]
    f.move("0.0042"); polls(e)
    assert entries(f) == ["sb7-e1"] and f.size == 25000


@pytest.mark.parametrize("edge", ["0.0041", "0.0043"])
def test_zone_edges_count_as_inside(tmp_path, edge):
    f, _, _, _ = setup(tmp_path, edge)
    assert f.size > 0


def test_waiting_signal_dropped_past_stop(tmp_path):
    f, e, _, _ = setup(tmp_path, "0.0045")
    f.move("0.0037"); polls(e); f.move("0.0042"); polls(e)
    assert trade(e)["status"] == "no entry" and not f.o


def test_new_signal_replaces_waiting_one(tmp_path):
    f, e, _, _ = setup(tmp_path, "0.0045")
    e.open(8, parse(REAL)); f.move("0.0042"); polls(e)
    assert entries(f) == ["sb8-e1"] and trade(e)["status"] == "replaced"


def test_full_loss_equals_planned_risk(tmp_path):
    f, e, _, _ = setup(tmp_path)
    polls(e); f.move("0.0037"); polls(e)
    assert trade(e)["status"] == "closed" and f.pnl == -10 and not live(f)


def test_short(tmp_path):
    f, e, _, _ = setup(tmp_path, "0.0042", SHORT)
    polls(e)
    assert f.side == "Sell" and f.size > 0
    f.move("0.0039"); polls(e)
    assert trade(e)["status"] == "closed" and f.pnl > 0


def test_missing_stop_is_added(tmp_path):
    f, e, _, _ = setup(tmp_path, attach_stop=False)
    assert f.stop == 0
    e.poll()
    assert f.stop == D("0.0038")


def test_closes_if_stop_impossible(tmp_path):
    f, e, _, _ = setup(tmp_path, attach_stop=False)
    f.fail_stop = True
    polls(e)
    assert f.size == 0 and trade(e)["status"] == "closed" and not live(f)


def test_expiry(tmp_path):
    f, e, _, clock = setup(tmp_path, "0.0045")
    polls(e); assert trade(e)["status"] == "open"
    clock[0] += 13 * 3600; polls(e)
    assert trade(e)["status"] == "no entry" and not live(f)


def test_no_duplicates_and_restart(tmp_path):
    f, e, _, _ = setup(tmp_path)
    e2 = Engine(f, Store(tmp_path / "t.db"), Config())
    e2.open(7, parse(REAL))
    assert len(f.o) == 1
    with pytest.raises(Skip):
        e2.open(8, parse(REAL))
    polls(e2); assert len(live(f)) == 4 and len(entries(f)) == 1


def test_daily_loss_limit(tmp_path):
    f, e, _, _ = setup(tmp_path)
    t = trade(e); t.update(status="closed", pnl="-50", closed=e.now()); e.store.save(t)
    with pytest.raises(Skip, match="daily loss"):
        e.open(9, parse(REAL))


def test_entry_timeout_is_recovered(tmp_path):
    f = Fake("0.0042"); real = f.enter
    def flaky(*a, **k):
        real(*a, **k); raise TimeoutError
    f.enter = flaky
    e = Engine(f, Store(tmp_path / "t.db"), Config())
    e.open(7, parse(REAL)); f.enter = real; polls(e)
    assert f.size == 25000 and trade(e)["status"] == "open"


def test_demo_only():
    assert BybitDemo("k", "s").http.endpoint == "https://api-demo.bybit.com"


def test_trade_from_older_version_still_managed(tmp_path):
    f, e, _, _ = setup(tmp_path)
    t = trade(e)
    for k in ("waiting", "zone", "entered"):
        t.pop(k)
    t["entries"].append(e._order("sb7-e2"))     # an unfilled second limit entry
    f.o["sb7-e2"] = dict(side="Buy", qty=D(1), price=D("0.0001"), stop=None, st="New", f=D(0))
    e.store.save(t); polls(e)
    assert len(live(f)) == 5
    f.move("0.00426"); polls(e)
    assert trade(e)["hit"] == 1 and f.o["sb7-e2"]["st"] == "Cancelled"


def test_real_signal_from_user():
    s = parse(REAL.replace("-0.0043- 0.0041", "-0.0049- 0.0048").replace("0.0038", "0.0045"))
    assert (s.entry_low, s.entry_high) == (D("0.0048"), D("0.0049"))


class Market:
    """Several coins at once, each with its own Fake."""
    def __init__(self, **prices):
        self.c = {k: Fake(v) for k, v in prices.items()}

    def __getattr__(self, name):
        return lambda sym, *a, **k: getattr(self.c[sym], name)(sym, *a, **k)


def coin(name): return REAL.replace("MOVEUSDT", name)


def test_many_signals_tracked_and_slots_reused(tmp_path):
    names = ["AUSDT", "BUSDT", "CUSDT", "DUSDT"]
    m, msgs = Market(AUSDT="0.0042", BUSDT="0.0042", CUSDT="0.0042", DUSDT="0.0045"), []
    e = Engine(m, Store(tmp_path / "t.db"), Config(max_open_trades=2), msgs.append)
    for i, n in enumerate(names, 1):
        e.open(i, parse(coin(n)))
    polls(e)
    assert [m.c[n].size > 0 for n in names] == [True, True, False, False]
    assert sum("slots" in x for x in msgs) == 1         # warned once
    m.c["AUSDT"].move("0.0037"); polls(e)               # A stops out, C takes its slot
    assert m.c["CUSDT"].size > 0
    m.c["DUSDT"].move("0.0042"); polls(e)
    assert m.c["DUSDT"].size == 0
    m.c["BUSDT"].move("0.0045"); polls(e, 6)            # B wins, D takes its slot
    assert m.c["DUSDT"].size > 0 and m.c["BUSDT"].pnl > 0


def test_several_signals_in_one_message():
    got = parse_all(coin("AUSDT") + "\n\n" + coin("BUSDT").replace("LONG", "WAIT") + "\n" + coin("CUSDT"))
    assert [getattr(x, "symbol", "bad") for x in got] == ["AUSDT", "bad", "CUSDT"]
    assert parse_all(REAL) == [parse(REAL)] and parse_all("gm, best pair: BTC") == []
    assert len(parse_all(REAL + "\nBest pair: this one")) == 1
