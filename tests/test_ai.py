import asyncio
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from signalbot.ai_channels import trade_id
from signalbot.ai_parser import AiSignal, read, to_signal, worth_reading
from signalbot.config import Config
from signalbot.engine import Engine, Store
from signalbot.parser import SignalError, parse
from signalbot.risk import Skip
from tests.test_bot import Market, coin, polls

TEXT = "🔥 $SOL looking strong! Buy between 142.5 and 145, stop 138, targets 150 / 155 / 162. Lev 10x"


def ai(**k):
    base = dict(coin="SOL", side="LONG", entry_type="price", entries=["142.5", "145"], stop="138",
                targets=["150", "155", "162"], targets_are_percent=False, leverage="10")
    return AiSignal(**{**base, **k})


def conv(a, text=TEXT, price=None):
    return to_signal(a, text, Config(), lambda s: D(price))


def test_free_form_signal():
    s = conv(ai())
    assert (s.symbol, s.side, s.entry_low, s.entry_high, s.stop) == \
        ("SOLUSDT", "LONG", D("142.5"), 145, 138)


@pytest.mark.parametrize("bad", [
    dict(stop="139"), dict(targets=["150", "170"]), dict(entries=["141", "145"]),    # invented
    dict(leverage="50"), dict(coin="ETH"), dict(coin="SO"), dict(coin="???"),
    dict(stop=None), dict(targets=[]), dict(entries=[]), dict(stop="abc"), dict(stop="NaN"),
    dict(side="SHORT"), dict(stop="150", targets=["155"]),                           # inconsistent
    dict(targets=["10"], targets_are_percent=True, leverage=None)])
def test_refuses_unsupported_answers(bad):
    with pytest.raises(SignalError):
        conv(ai(**bad))


def test_market_single_price_and_number_styles():
    s = conv(ai(entry_type="market", entries=[]), price="143")
    assert s.entry_low < 143 < s.entry_high
    s = conv(ai(entries=["145"], leverage=None))
    assert s.entry_low < 145 < s.entry_high and s.leverage == 10
    s = conv(ai(coin="BTC", side="SHORT", entries=["60000"], stop="61500", targets=["58000"],
                leverage=None), "Bitcoin short 60k, SL 61,500 TP 58000")
    assert s.symbol == "BTCUSDT" and s.entry_high == D(60180)
    conv(ai(coin="MOVE", entries=["0.0041"], stop="0.0038", targets=["0.0050"], leverage=None),
         "#MOVEUSDT 0,0041 sl 0,0038 tp 0,0050")


def test_free_filter():
    assert worth_reading(TEXT) and not worth_reading("good morning all") and not worth_reading("1000")


def test_unusable_answer_raises():
    async def fake(**k):
        return NS(stop_reason="refusal", parsed_output=None)
    with pytest.raises(RuntimeError):
        asyncio.run(read(NS(messages=NS(parse=fake)), "m", TEXT))


def test_ids_are_separate():
    ids = {trade_id(c, m, i) for c in (-1001, -1002) for m in (1, 2) for i in (0, 1)}
    assert len(ids) == 8 and all(1 << 62 <= x < 1 << 63 for x in ids)
    assert len(f"sb{max(ids)}-t10-r9999") <= 36


def test_ai_does_not_disturb_template_channel(tmp_path):
    m = Market(AUSDT="0.0042", BUSDT="0.0042", CUSDT="0.0042", DUSDT="0.0045")
    e = Engine(m, Store(tmp_path / "t.db"), Config(max_open_trades=1, ai_max_open_trades=1))
    big = trade_id(-1, 1)
    e.open(big, parse(coin("AUSDT")), "Other")          # fills the only AI slot
    e.open(1, parse(coin("BUSDT")))                     # the template still has its own
    e.open(trade_id(-1, 2), parse(coin("CUSDT")), "Other")
    e.open(2, parse(coin("DUSDT")))
    with pytest.raises(Skip):                           # can't replace a template signal
        e.open(trade_id(-1, 3), parse(coin("DUSDT")), "Other")
    polls(e)
    assert [m.c[n].size > 0 for n in ("AUSDT", "BUSDT", "CUSDT", "DUSDT")] == [True, True, False, False]
    t = next(t for t in e.store.all() if t["id"] == big)
    t.update(status="closed", pnl="-60", closed=e.now()); e.store.save(t)
    assert e.today_pnl() == 0 and e.today_pnl(ai=True) == -60
