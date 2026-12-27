"""Optional: trade signals in any format from the channels in AI_CHANNELS."""
import asyncio
import csv
import hashlib
import logging
import os
from datetime import datetime, timezone

from .ai_parser import read, to_signal, worth_reading
from .broker import Rejected
from .parser import SignalError
from .risk import Skip

log = logging.getLogger("signalbot")


def make_client():
    from anthropic import AsyncAnthropic
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise SystemExit("AI_CHANNELS is set but ANTHROPIC_API_KEY is missing from .env")
    return AsyncAnthropic(timeout=30, max_retries=2)


def trade_id(chat_id, msg_id, i=0):
    """Unique across channels, and never the same as a template-channel ID."""
    h = hashlib.sha256(f"{chat_id}:{msg_id}:{i}".encode()).digest()
    return 1 << 62 | int.from_bytes(h[:8], "big") >> 2


def register(client, events, chats, engine, cfg, lock, notify):
    ai = make_client()
    failing = False

    def price(symbol):
        engine.b.instrument(symbol)     # raises Skip if Bybit doesn't list it
        return engine.b.price(symbol)

    @client.on(events.NewMessage(chats=list(chats.values())))
    async def on_message(event):
        nonlocal failing
        m, text = event.message, event.message.raw_text or ""
        chat = await event.get_chat()
        source = getattr(chat, "title", None) or str(event.chat_id)

        def fresh():
            age = (datetime.now(timezone.utc) - m.date).total_seconds()
            if age > cfg.max_signal_age_sec:
                raise Skip(f"signal is {age:.0f}s old")

        try:
            fresh()
        except Skip:
            return                      # don't pay to read a backlog
        found = []
        if worth_reading(text):
            try:
                found = (await read(ai, cfg.ai_model, text)).signals
                failing = False
            except Exception as e:
                log.exception("AI reading failed")
                if not failing:         # say it once, not for every message
                    notify(f"⚠️ AI could not read messages ({type(e).__name__}). "
                           "Signals from AI channels are being missed. See the log.")
                failing = True
                return
        if not found and m.reply_to_msg_id and await asyncio.to_thread(
                engine.store.seen, trade_id(event.chat_id, m.reply_to_msg_id)):
            notify(f"💬 {source} replied to a signal you traded. NOT acted on:\n{text[:500]}")
        for i, a in enumerate(found):
            try:
                sig = await asyncio.to_thread(to_signal, a, text, cfg, price)
                fresh()
                if not cfg.ai_trade:
                    notify(f"🧠 {source}: {sig.side} {sig.symbol}, entry {sig.entry_low}-"
                           f"{sig.entry_high}, SL {sig.stop}. Alert only, not traded.")
                    continue
                notify(f"🧠 {source}: read as {sig.side} {sig.symbol}")
                async with lock:
                    await asyncio.to_thread(engine.open, trade_id(event.chat_id, m.id, i),
                                            sig, source)
            except SignalError as e:
                notify(f"❓ {source}: signal not traded: {e}")
            except (Skip, Rejected) as e:
                notify(f"⏭️ {source}: skipped {a.coin}: {e}")
            except Exception as e:
                log.exception("AI signal failed")
                notify(f"⚠️ {source}: error on {a.coin}: {type(e).__name__}. See the log.")


async def history(client, chats, cfg, price, limit):
    """Read old messages with the AI, without trading. Uses paid API calls."""
    ai, counts = make_client(), {}
    with open("ai_history.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["channel", "id", "date", "kind", "detail", "text"])
        for name, chat in chats.items():
            async for m in client.iter_messages(chat, limit=limit):
                text = m.raw_text or ""
                rows = [("other", "")]
                if worth_reading(text):
                    r = await read(ai, cfg.ai_model, text)
                    rows = [(r.kind, "")]
                    if r.signals:
                        rows = []
                        for a in r.signals:
                            try:
                                rows.append(("signal", str(to_signal(a, text, cfg, price))))
                            except (SignalError, Skip) as e:
                                rows.append(("not traded", str(e)))
                for kind, detail in rows:
                    counts[kind] = counts.get(kind, 0) + 1
                    w.writerow([getattr(chat, "title", name), m.id, m.date, kind, detail, text])
    print(counts, "saved to ai_history.csv")
