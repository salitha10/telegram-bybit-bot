"""Opens trades and looks after them. All state is in SQLite, so a restart is safe."""
import json
import logging
import sqlite3
import time
from datetime import datetime
from decimal import Decimal as D

from .broker import Rejected
from .parser import Signal
from .risk import Skip, check_price, in_zone, make_plan, split_qty, target_prices, weights

log = logging.getLogger("signalbot")
MISSING_LIMIT = 12      # polls before an order Bybit can't find counts as gone


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS trades("
                        "id INTEGER PRIMARY KEY, active INTEGER, data TEXT)")

    def save(self, t):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO trades VALUES(?,?,?)",
                            (t["id"], int(t["status"] == "open"), json.dumps(t)))

    def all(self, active=None):
        q = "SELECT data FROM trades" + ("" if active is None else f" WHERE active={int(active)}")
        return [json.loads(r[0]) for r in self.db.execute(q + " ORDER BY id")]

    def seen(self, msg_id):
        return self.db.execute("SELECT 1 FROM trades WHERE id=?", (msg_id,)).fetchone() is not None


class Engine:
    def __init__(self, broker, store, cfg, notify=lambda text: None, now=time.time):
        self.b, self.store, self.cfg, self.notify, self.now = broker, store, cfg, notify, now

    # ---------- opening ----------
    def open(self, msg_id, sig, source=None):
        """source is the channel name for AI-read signals, None for the template channel."""
        if self.store.seen(msg_id):
            return
        active = self.store.all(active=True)
        # A newer signal replaces one for the same coin that has not entered yet.
        # AI-read signals never push out one from the template channel.
        old = next((t for t in active if t["symbol"] == sig.symbol and t.get("waiting")
                    and (t.get("source") or not source)), None)
        if old:
            active.remove(old)
        if any(t["symbol"] == sig.symbol for t in active):
            raise Skip(f"already in a {sig.symbol} trade")
        self._check_daily_loss(source)

        inst = self.b.instrument(sig.symbol)
        if self.b.position(sig.symbol, None).size > 0:
            raise Skip(f"the account already holds a {sig.symbol} position")
        price = self.b.price(sig.symbol)
        check_price(sig, price, self.cfg)
        # Fail now, not after entry, if the size or targets can't work.
        for edge in (sig.entry_low, sig.entry_high):
            make_plan(sig, inst, edge, self.cfg)
            target_prices(sig.targets, sig.targets_are_percent, sig.side, sig.leverage,
                          edge, inst.tick, self.cfg.tp_percent_means)

        t = {"id": msg_id, "status": "open", "waiting": True, "symbol": sig.symbol,
             "side": sig.side, "signal_leverage": str(sig.leverage), "stop": str(sig.stop),
             "zone": [str(sig.entry_low), str(sig.entry_high)],
             "targets": [str(x) for x in sig.targets], "percent": sig.targets_are_percent,
             "opened": self.now(), "hit": 0, "rev": 0, "flat": 0, "mismatch": 0,
             "tp_prices": [], "tps": [], "entries": []}
        if source:
            t["source"] = source
        if old:
            self._finish(old, "replaced", "waiting signal replaced by a newer one")
            self.store.save(old)
        self.store.save(t)
        if not in_zone(sig, price):
            self.notify(f"⏳ {sig.side} {sig.symbol}: price {price} is outside the entry zone "
                        f"{sig.entry_low}-{sig.entry_high}. Waiting up to "
                        f"{self.cfg.entry_expiry_hours} hours.")
            return
        try:
            self._try_enter(t)
        finally:
            self.store.save(t)

    def _try_enter(self, t):
        """Send one market order if the price is inside the entry zone right now."""
        sym = t["symbol"]
        if self.now() - t["opened"] > float(self.cfg.entry_expiry_hours) * 3600:
            self._finish(t, "no entry", "⌛ price never reached the entry zone, signal dropped")
            return
        sig = Signal(sym, t["side"], D(t["signal_leverage"]), D(t["zone"][0]), D(t["zone"][1]),
                     D(t["stop"]), tuple(D(x) for x in t["targets"]), t["percent"])
        price = self.b.price(sym)
        try:
            check_price(sig, price, self.cfg)
            if not in_zone(sig, price):
                return
            self._check_daily_loss(t.get("source"))
            # Only entered trades use a slot. With none free, keep waiting.
            # AI-read trades have their own slots.
            is_ai = bool(t.get("source"))
            slots = self.cfg.ai_max_open_trades if is_ai else self.cfg.max_open_trades
            entered = sum(not x.get("waiting") and bool(x.get("source")) == is_ai
                          for x in self.store.all(active=True))
            if entered >= slots:
                if not t.get("queued"):
                    t["queued"] = True
                    self.notify(f"⏳ {t['side']} {sym}: in the entry zone, but all "
                                f"{entered} trade slots are in use. It enters if one frees up "
                                f"while the price is still in the zone.")
                return
            if self.b.position(sym, None).size > 0:
                raise Skip(f"the account already holds a {sym} position")
            plan = make_plan(sig, self.b.instrument(sym), price, self.cfg)
            self.b.set_leverage(sym, plan.leverage)
        except (Skip, Rejected) as e:
            self._finish(t, "no entry", f"⏭️ signal dropped: {e}")
            return

        o = self._order(f"sb{t['id']}-e1", qty=plan.qty)
        t.update(waiting=False, entries=[o], stop=str(plan.stop), entered=self.now())
        # Saved before ordering: after a crash or timeout the next poll sorts it out,
        # and the order can never be sent twice.
        self.store.save(t)
        try:
            self.b.enter(sym, self._buy(t), plan.qty, o["link"], plan.stop)
        except Rejected as e:
            o["done"] = True
            self._finish(t, "rejected", f"⚠️ Bybit refused the entry: {e}")
            return
        except Exception:
            log.exception("No clear answer for %s; will check on the next poll", o["link"])
        self.notify(f"📥 {t['side']} {sym}: market order for {plan.qty} at about {price}, "
                    f"SL {plan.stop}, {plan.leverage}x. Max risk about {plan.risk_usdt:.2f} USDT, "
                    f"margin {plan.margin_usdt:.2f} USDT.")

    # ---------- looking after open trades ----------
    def poll(self):
        for t in self.store.all(active=True):
            try:
                self._manage(t)
            except Exception:
                log.exception("Problem managing %s; retrying next poll", t["symbol"])
            finally:
                self.store.save(t)

    def _manage(self, t):
        sym = t["symbol"]
        if t.get("waiting"):
            self._try_enter(t)
            return
        for o in t["entries"] + t["tps"]:
            self._refresh(sym, o)
        pos = self.b.position(sym, self._buy(t))
        filled = sum(D(o["filled"]) for o in t["entries"])
        entries_live = any(not o["done"] for o in t["entries"])

        if pos.size == 0:
            if filled == 0:
                if not entries_live:
                    self._finish(t, "no entry", "⌛ entry was never filled, trade dropped")
                elif self.now() - t["opened"] > float(self.cfg.entry_expiry_hours) * 3600:
                    self._cancel(sym, t["entries"])
                return
            t["flat"] += 1          # two reads in a row, so a lagging read can't fool us
            if t["flat"] >= 2:
                self._cancel(sym, t["entries"] + t["tps"])
                pnl = self.b.closed_pnl(sym, int(t["opened"] * 1000))
                t["pnl"] = str(pnl)
                self._finish(t, "closed", f"🏁 closed, TPs hit: {t['hit']}, PnL {pnl:+.2f} USDT")
            return
        t["flat"] = 0

        # 1. A position must never be without a stop.
        if pos.stop == 0:
            try:
                self.b.set_stop(sym, D(t["stop"]))
            except Rejected as e:
                self.b.close(sym, self._sell(t), pos.size)
                self.notify(f"🛑 {sym}: could not set the stop loss ({e}). Closing at market.")
                return

        # 2. Once profit is being taken, stop adding to the trade.
        hit = max([o["level"] for o in t["tps"] if o["status"] == "Filled"], default=0)
        if entries_live and any(D(o["filled"]) > 0 for o in t["tps"]):
            self._cancel(sym, t["entries"])
        if hit > t["hit"]:
            t["hit"] = hit
            self.notify(f"✅ {sym}: TP{hit} hit")

        # 3. Take-profit orders must cover exactly what is held.
        live = [o for o in t["tps"] if not o["done"]]
        covered = sum(D(o["qty"]) - D(o["filled"]) for o in live)
        if covered == pos.size:
            t["mismatch"] = 0
        else:
            t["mismatch"] += 1
            if not live or t["mismatch"] >= 2:
                self._place_targets(t, pos, live)

        # 4. After TP2 move the stop to entry, after TP3 to TP1.
        if t["hit"] >= 2 and t["tp_prices"]:
            inst = self.b.instrument(sym)
            want = D(t["tp_prices"][0]) if t["hit"] >= 3 else pos.avg
            want = (want / inst.tick).quantize(D(1)) * inst.tick
            old = D(t["stop"])
            if (want > old) if t["side"] == "LONG" else (want < old):
                self.b.set_stop(sym, want)
                t["stop"] = str(want)
                self.notify(f"🔒 {sym}: stop loss moved to {want}")

    def _place_targets(self, t, pos, live):
        sym = t["symbol"]
        self._cancel(sym, live)
        if live:
            return      # wait until the cancels are confirmed, then place fresh ones
        inst = self.b.instrument(sym)
        prices = target_prices([D(x) for x in t["targets"]], t["percent"], t["side"],
                               D(t["signal_leverage"]), pos.avg, inst.tick,
                               self.cfg.tp_percent_means)
        t["tp_prices"] = [str(p) for p in prices]
        shares = {i: w for i, w in enumerate(weights(len(prices), self.cfg.tp_split), 1)
                  if i > t["hit"]}
        if not shares:
            self.b.close(sym, self._sell(t), pos.size)
            return
        t["rev"] += 1
        for lv, qty in split_qty(pos.size, shares, inst).items():
            o = self._order(f"sb{t['id']}-t{lv}-r{t['rev']}", lv, qty)
            t["tps"].append(o)
            self.store.save(t)
            try:
                self.b.take_profit(sym, self._sell(t), qty, prices[lv - 1], o["link"])
            except Rejected as e:
                o["done"] = True
                log.warning("%s TP%s refused: %s", sym, lv, e)
                if not t.get("tp_warned"):      # it retries every poll; warn once
                    t["tp_warned"] = True
                    self.notify(f"⚠️ {sym}: TP{lv} order refused ({e}). Will keep retrying.")
        t["mismatch"] = 0

    # ---------- helpers ----------
    @staticmethod
    def _order(link, level=0, qty=D(0)):
        return {"link": link, "level": level, "qty": str(qty), "filled": "0",
                "status": "", "done": False, "missing": 0}

    def _refresh(self, sym, o):
        if o["done"]:
            return
        r = self.b.order(sym, o["link"])
        if r is None:
            o["missing"] += 1
            o["done"] = o["missing"] >= MISSING_LIMIT
            return
        o.update(status=r.status, filled=str(r.filled), qty=str(r.qty), done=r.done, missing=0)

    def _cancel(self, sym, orders):
        for o in orders:
            if not o["done"]:
                self.b.cancel(sym, o["link"])

    def _finish(self, t, status, text):
        t["status"], t["closed"] = status, self.now()
        self.notify(f"{t['symbol']} {text}")

    @staticmethod
    def _buy(t):
        return "Buy" if t["side"] == "LONG" else "Sell"

    @staticmethod
    def _sell(t):
        return "Sell" if t["side"] == "LONG" else "Buy"

    def _check_daily_loss(self, source=None):
        limit = self.cfg.account_size * self.cfg.daily_loss_limit_pct / 100
        if self.today_pnl(bool(source)) <= -limit:
            raise Skip(f"daily loss limit of {limit} USDT reached")

    def today_pnl(self, ai=False):
        today = datetime.fromtimestamp(self.now()).date()
        return sum((D(t["pnl"]) for t in self.store.all(active=False)
                    if "pnl" in t and bool(t.get("source")) == ai
                    and datetime.fromtimestamp(t["closed"]).date() == today), D(0))

    def flatten(self):
        """Cancel every order and close every position this bot opened."""
        for t in self.store.all(active=True):
            sym = t["symbol"]
            if t.get("waiting"):
                self._finish(t, "cancelled", "waiting signal cancelled by you")
                self.store.save(t)
                continue
            self._cancel(sym, t["entries"] + t["tps"])
            pos = self.b.position(sym, self._buy(t))
            if pos.size > 0:
                self.b.close(sym, self._sell(t), pos.size)
            time.sleep(1)
            t["pnl"] = str(self.b.closed_pnl(sym, int(t["opened"] * 1000)))
            self._finish(t, "flattened", "closed by you")
            self.store.save(t)
