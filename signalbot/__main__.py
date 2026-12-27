import argparse
import asyncio
import csv
import logging
import os
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

from . import ai_channels as ai, config
from .broker import BybitDemo, Rejected
from .engine import Engine, Store
from .parser import SignalError, parse_all
from .risk import Skip

log = logging.getLogger("signalbot")


def need(name):
    v = os.getenv(name)
    if not v:
        sys.exit(f"{name} is missing from .env")
    return v


def telegram():
    from telethon import TelegramClient
    return TelegramClient("telegram", int(need("TG_API_ID")), need("TG_API_HASH"))


async def find_channel(client, want=None):
    want = want or need("TG_CHANNEL")
    await client.get_dialogs()      # lets Telethon resolve numeric IDs
    return await client.get_entity(int(want) if want.lstrip("-").isdigit() else want)


async def ai_chats(client, cfg, template=None):
    """The AI channels, leaving out the template channel so nothing trades twice."""
    found = {name: await find_channel(client, name) for name in cfg.ai_channels}
    return {n: c for n, c in found.items() if template is None or c.id != template.id}


async def ai_history(cfg, limit):
    if not cfg.ai_channels:
        sys.exit("AI_CHANNELS is empty in .env")
    b = broker()

    def price(symbol):
        b.instrument(symbol)
        return b.price(symbol)
    client = telegram()
    async with client:
        await ai.history(client, await ai_chats(client, cfg), cfg, price, limit)


def broker():
    return BybitDemo(need("BYBIT_API_KEY"), need("BYBIT_API_SECRET"))


async def channels():
    client = telegram()
    async with client:
        async for d in client.iter_dialogs():
            if d.is_channel:
                print(d.id, d.name, sep="\t")


async def history(limit):
    """Parse old messages without trading, to see what the bot understands."""
    client = telegram()
    counts = {"signal": 0, "unreadable": 0, "other": 0}
    async with client:
        ch = await find_channel(client)
        with open("history.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["id", "date", "reply_to", "kind", "detail", "text"])
            async for m in client.iter_messages(ch, limit=limit):
                text = m.raw_text or ""
                for r in parse_all(text) or [None]:
                    kind = ("other" if r is None else
                            "unreadable" if isinstance(r, SignalError) else "signal")
                    if kind == "unreadable":
                        print(f"Unreadable signal {m.id}: {r}")
                    counts[kind] += 1
                    w.writerow([m.id, m.date, m.reply_to_msg_id or "", kind,
                                "" if r is None else str(r), text])
    print(counts, "saved to history.csv")


async def run(cfg):
    from telethon import events
    loop = asyncio.get_running_loop()
    lock = asyncio.Lock()           # one thing touches the account at a time
    client = telegram()
    pending = set()

    async def send(text):
        try:
            await client.send_message("me", "🤖 DEMO " + text)
        except Exception:
            log.exception("Could not send the Telegram update")

    def notify(text):               # called from worker threads
        log.info(text)
        if cfg.notify:
            pending.add(f := asyncio.run_coroutine_threadsafe(send(text), loop))
            f.add_done_callback(pending.discard)

    b = broker()
    balance = await asyncio.to_thread(b.prepare)
    store = Store("trades.db")
    engine = Engine(b, store, cfg, notify)

    async with client:
        ch = await find_channel(client)

        @client.on(events.NewMessage(chats=ch))
        async def on_message(event):
            m = event.message
            text = m.raw_text or ""
            found = parse_all(text)
            if not found:
                if m.reply_to_msg_id and await asyncio.to_thread(store.seen, m.reply_to_msg_id):
                    notify(f"💬 Channel replied to a signal you traded. NOT acted on:\n{text[:500]}")
                return
            for i, sig in enumerate(found):
                if isinstance(sig, SignalError):
                    notify(f"❓ Skipped a signal I could not read: {sig}")
                    continue
                try:
                    age = (datetime.now(timezone.utc) - m.date).total_seconds()
                    if age > cfg.max_signal_age_sec:
                        raise Skip(f"signal is {age:.0f}s old")
                    async with lock:
                        # Extra signals in one message get their own ID.
                        await asyncio.to_thread(engine.open, m.id + i * 10**10, sig)
                except (Skip, Rejected) as e:
                    notify(f"⏭️ Skipped {sig.symbol}: {e}")
                except Exception as e:
                    log.exception("Signal failed")
                    notify(f"⚠️ Error on {sig.symbol}: {type(e).__name__}. See the log.")

        @client.on(events.MessageEdited(chats=ch))
        async def on_edit(event):
            changed = bool(parse_all(event.message.raw_text or ""))
            if changed and event.message.edit_date and not event.message.edit_hide:
                notify(f"✏️ Signal {event.message.id} was edited in the channel. NOT acted on.")

        if cfg.ai_channels:
            chats = await ai_chats(client, cfg, ch)
            if chats:
                ai.register(client, events, chats, engine, cfg, lock, notify)
                log.info("AI reading is on for: %s", ", ".join(
                    getattr(c, "title", n) for n, c in chats.items()))

        log.info("DEMO account, %s USDT. Listening to %s", balance, getattr(ch, "title", ch))

        async def watch():
            while True:
                async with lock:
                    await asyncio.to_thread(engine.poll)
                await asyncio.sleep(cfg.poll_seconds)

        watcher = asyncio.create_task(watch())
        listener = asyncio.ensure_future(client.run_until_disconnected())
        done, _ = await asyncio.wait({watcher, listener}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()           # surface a crash instead of idling silently


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(),
                                  RotatingFileHandler("bot.log", maxBytes=5_000_000,
                                                      backupCount=3, encoding="utf-8")])
    logging.getLogger("telethon").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="signalbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, text in [("channels", "list your channels and their IDs"),
                       ("check", "test the Bybit demo connection"),
                       ("run", "listen and trade on demo"),
                       ("status", "show trades and results"),
                       ("flatten", "close everything the bot opened (stop 'run' first)")]:
        sub.add_parser(name, help=text)
    h = sub.add_parser("history", help="test the parser on old messages, no trading")
    h.add_argument("--limit", type=int, default=500)
    h = sub.add_parser("ai-history", help="test the AI on old messages, no trading")
    h.add_argument("--limit", type=int, default=50, help="messages per channel")
    a = p.parse_args()
    load_dotenv()
    cfg = config.load()

    if a.cmd == "channels":
        asyncio.run(channels())
    elif a.cmd == "history":
        asyncio.run(history(a.limit))
    elif a.cmd == "ai-history":
        asyncio.run(ai_history(cfg, a.limit))
    elif a.cmd == "check":
        print(f"Connected to Bybit DEMO. Balance: {broker().prepare()} USDT")
    elif a.cmd == "run":
        asyncio.run(run(cfg))
    elif a.cmd == "status":
        trades = Store("trades.db").all()
        for t in trades:
            print(t["id"], t["symbol"], t["side"],
                  "waiting" if t.get("waiting") else t["status"],
                  f"TPs hit {t['hit']}", f"PnL {t.get('pnl', '-')}",
                  *([f"AI: {t['source']}"] if t.get("source") else []), sep="  ")
        for ai_side, label, slots in ((False, "Template channel", cfg.max_open_trades),
                                      (True, "AI channels", cfg.ai_max_open_trades)):
            group = [t for t in trades if bool(t.get("source")) == ai_side]
            if ai_side and not group and not cfg.ai_channels:
                continue
            live = [t for t in group if t["status"] == "open"]
            waiting = sum(bool(t.get("waiting")) for t in live)
            done = [float(t["pnl"]) for t in group if "pnl" in t]
            print(f"{label}: {len(live) - waiting} of {slots} trade slots in use, {waiting} "
                  f"waiting for entry. {len(done)} closed, {sum(x > 0 for x in done)} winners, "
                  f"total {sum(done):+.2f} USDT")
    elif a.cmd == "flatten":
        Engine(broker(), Store("trades.db"), cfg, print).flatten()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
