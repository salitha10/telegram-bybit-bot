# Telegram to Bybit demo bot

Reads futures signals from one Telegram channel and trades them on **Bybit Demo Trading**. The demo address is hard-coded, so there is no live switch.

## Set up

You need Python 3.10 or newer on a computer or server that stays on. Bybit blocks some countries, so a cloud server's region matters.

1. **Install**

   ```
   python -m venv venv
   source venv/bin/activate        # Windows: venv\Scripts\activate
   pip install -r requirements.txt
   cp .env.example .env            # Windows: copy .env.example .env
   ```

2. **Telegram:** sign in at https://my.telegram.org, open *API development tools*, create an app, and put the ID and hash in `.env`.
3. **Bybit:** log in, switch to **Demo Trading**, then open *API* from your avatar and create a key with permission to trade contracts. Keys from the live site or from testnet will not work. Use Cross Margin.
4. **Find the channel:** run `python -m signalbot channels` and copy its ID into `TG_CHANNEL`. The first run asks for your phone number and Telegram code in your own terminal.

## Use

| Command | What it does |
|---|---|
| `python -m signalbot history --limit 500` | Tests the parser on old messages. No trading. Saves `history.csv`. |
| `python -m signalbot check` | Tests the Bybit demo connection and sets one-way position mode. |
| `python -m signalbot run` | Listens and trades on demo. |
| `python -m signalbot status` | Lists trades and results. |
| `python -m signalbot flatten` | Closes everything the bot opened. Stop `run` first. |
| `python -m pytest` | Runs the tests. |

## How it trades

- **Entry:** one market order, sent only while the price is inside the entry zone. If the price is outside, the bot checks every 5 seconds for up to 12 hours, then drops the signal. A newer signal for the same coin replaces one that is still waiting.
- **Several signals:** each coin is tracked separately, with no limit on waiting signals. `MAX_OPEN_TRADES` limits entered trades; when full, signals wait for a free slot. Several signals in one message are each traded.
- **Size:** the stop loss costs at most 1% of `ACCOUNT_SIZE_USDT` before fees and slippage, and margin never exceeds 3%.
- **Take profits:** "25%" at 20x is read as a 1.25% price move from your average entry. A quarter of the position closes at each target.
- **Stop loss:** moves to entry after TP2 and to TP1 after TP3.
- **Skips:** unreadable signals, old signals, a price already past the stop, a coin already held, or a 5% daily loss.
- **Not acted on:** edited signals, `DCA` instructions, and follow-ups such as "close now". You get a Saved Messages alert when the channel edits a signal or replies to one you traded.

Stops and take profits sit on Bybit, so they keep working if the bot goes offline. Waiting for an entry and moving the stop need the bot running. Don't trade the same coins by hand on this demo account.

## Keep private

`.env` holds your keys. `telegram.session` gives full access to your Telegram account. Never share or upload either one.
