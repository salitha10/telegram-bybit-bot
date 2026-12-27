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

## AI channels (optional)

Reads signals in any wording or language with Claude. The template channel is not affected.

1. Create an API key at https://platform.claude.com and add credit. This is billed per use, separately from a Claude subscription.
2. In `.env`, set `ANTHROPIC_API_KEY`, and list the channels in `AI_CHANNELS`, separated by commas.
3. Run `python -m signalbot ai-history --limit 50` to test it on old messages without trading, and check `ai_history.csv`.
4. Run the bot as usual. Set `AI_TRADE=false` for alerts only.

The AI only proposes a trade. The bot refuses it unless the coin and every number are written in the message, there is a stop loss and a take profit, and the prices make sense together. AI trades have their own slots and daily loss limit, and `status` shows their results separately. A coin can still have only one trade across all channels.

New text messages from these channels are sent to Anthropic's API. Signals posted as pictures are not read, and edits are ignored.

## Run it in the cloud

Use a small Ubuntu server in a country Bybit supports. Bybit blocks the US and mainland China, and also lists Singapore, Hong Kong and Canada as restricted. Mumbai is a reasonable first choice from Sri Lanka.

On your own computer, first stop the bot and run `python -m signalbot flatten`, because the server starts with an empty trade list. Never run the bot in two places at once.

On the server:

```
sudo apt-get update && sudo apt-get install -y gh git
gh auth login
gh repo clone salitha10/telegram-bybit-bot
cd telegram-bybit-bot
bash deploy/install.sh
nano .env
venv/bin/python -m signalbot channels
venv/bin/python -m signalbot check
sudo systemctl enable --now signalbot
```

`channels` signs in to Telegram on the server. Sign in fresh there; do not copy `telegram.session` from another machine, because Telegram can cancel a session used in two places.

| Task | Command |
|---|---|
| See if it is running | `systemctl status signalbot` |
| Watch it live | `journalctl -u signalbot -f` |
| See trades | `venv/bin/python -m signalbot status` |
| Stop | `sudo systemctl stop signalbot` |
| Restart after editing `.env` | `sudo systemctl restart signalbot` |
| Update | `git pull && bash deploy/install.sh && sudo systemctl restart signalbot` |

Stop the service before running `channels`, `history`, `ai-history` or `flatten`. It restarts by itself after a crash or reboot.

## Keep private

`.env` holds your keys. `telegram.session` gives full access to your Telegram account. Never share or upload either one.
