"""Thin Bybit wrapper. Demo is hard-coded: there is no live-trading switch."""
from dataclasses import dataclass
from decimal import Decimal as D

from pybit.exceptions import InvalidRequestError
from pybit.unified_trading import HTTP

from .risk import Instrument, Skip

DEMO_ENDPOINT = "https://api-demo.bybit.com"
DONE = {"Filled", "Cancelled", "PartiallyFilledCanceled", "Rejected", "Deactivated"}


class Rejected(Exception):
    """Bybit answered and refused the request."""


@dataclass(frozen=True)
class Order:
    status: str
    filled: D
    qty: D

    @property
    def done(self):
        return self.status in DONE


@dataclass(frozen=True)
class Position:
    size: D
    avg: D
    stop: D


def s(x):
    return format(x, "f")


class BybitDemo:
    def __init__(self, key, secret):
        self.http = HTTP(demo=True, testnet=False, api_key=key, api_secret=secret)
        if self.http.endpoint != DEMO_ENDPOINT:
            raise RuntimeError(f"Refusing to start: endpoint is {self.http.endpoint}")

    def _call(self, name, ignore=(), **kw):
        try:
            return getattr(self.http, name)(**kw)["result"]
        except InvalidRequestError as e:
            if e.status_code in ignore:
                return None
            raise Rejected(f"{e.message} (code {e.status_code})") from e

    def prepare(self):
        mode = self._call("get_account_info")["marginMode"]
        if mode == "ISOLATED_MARGIN":
            raise RuntimeError("Switch the demo account to Cross Margin first. With isolated "
                               "margin, 20x can be liquidated before these wide stops trigger.")
        # 110025: already in one-way mode
        self._call("switch_position_mode", ignore=(110025,),
                   category="linear", coin="USDT", mode=0)
        return self.balance()

    def balance(self):
        acc = self._call("get_wallet_balance", accountType="UNIFIED", coin="USDT")["list"]
        coins = acc[0]["coin"] if acc else []
        return D(coins[0]["walletBalance"] or "0") if coins else D(0)

    def instrument(self, symbol):
        try:
            rows = self._call("get_instruments_info", category="linear", symbol=symbol)["list"]
        except Rejected:
            rows = []
        if not rows or rows[0]["status"] != "Trading":
            raise Skip(f"{symbol} is not tradable on Bybit")
        r, lot, lev = rows[0], rows[0]["lotSizeFilter"], rows[0]["leverageFilter"]
        return Instrument(D(r["priceFilter"]["tickSize"]), D(lot["qtyStep"]),
                          D(lot["minOrderQty"]),
                          min(D(lot["maxOrderQty"]), D(lot.get("maxMktOrderQty") or lot["maxOrderQty"])),
                          D(lot.get("minNotionalValue") or "5"),
                          D(lev["maxLeverage"]), D(lev["leverageStep"]))

    def price(self, symbol):
        rows = self._call("get_tickers", category="linear", symbol=symbol)["list"]
        return D(rows[0]["lastPrice"])

    def set_leverage(self, symbol, lev):
        # 110043: leverage already has this value
        self._call("set_leverage", ignore=(110043,), category="linear", symbol=symbol,
                   buyLeverage=s(lev), sellLeverage=s(lev))

    def enter(self, symbol, side, qty, link, stop):
        """Market entry that carries its stop loss."""
        self._call("place_order", category="linear", symbol=symbol, side=side,
                   orderType="Market", qty=s(qty), positionIdx=0, orderLinkId=link,
                   stopLoss=s(stop), tpslMode="Full", slOrderType="Market")

    def take_profit(self, symbol, side, qty, price, link):
        self._call("place_order", category="linear", symbol=symbol, side=side,
                   orderType="Limit", qty=s(qty), price=s(price), timeInForce="GTC",
                   reduceOnly=True, positionIdx=0, orderLinkId=link)

    def close(self, symbol, side, qty):
        self._call("place_order", category="linear", symbol=symbol, side=side,
                   orderType="Market", qty=s(qty), reduceOnly=True, positionIdx=0)

    def cancel(self, symbol, link):
        # 110001: order already finished or not found
        self._call("cancel_order", ignore=(110001,), category="linear",
                   symbol=symbol, orderLinkId=link)

    def order(self, symbol, link):
        for name in ("get_open_orders", "get_order_history"):
            rows = self._call(name, category="linear", symbol=symbol, orderLinkId=link)["list"]
            if rows:
                r = rows[0]
                return Order(r["orderStatus"], D(r["cumExecQty"] or "0"), D(r["qty"]))
        return None

    def position(self, symbol, side):
        for r in self._call("get_positions", category="linear", symbol=symbol)["list"]:
            if D(r["size"] or "0") > 0 and (side is None or r["side"] == side):
                return Position(D(r["size"]), D(r["avgPrice"]), D(r["stopLoss"] or "0"))
        return Position(D(0), D(0), D(0))

    def set_stop(self, symbol, stop):
        # 34040: stop already has this value
        self._call("set_trading_stop", ignore=(34040,), category="linear", symbol=symbol,
                   tpslMode="Full", stopLoss=s(stop), positionIdx=0)

    def closed_pnl(self, symbol, since_ms):
        rows = self._call("get_closed_pnl", category="linear", symbol=symbol,
                          startTime=since_ms, limit=100)["list"]
        return sum((D(r["closedPnl"]) for r in rows), D(0))
