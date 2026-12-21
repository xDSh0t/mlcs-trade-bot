# MLCS Trade Bot

Reads the Discord transactions channel every 15 minutes, applies draft pick trades on top of
Bus's base order (`base_order_s1.json`), and publishes the results in `out/`:

| File | Used by |
|---|---|
| `out/s1_grid.csv` | S1 Draft Update tab, `C7` (`=IMPORTDATA(...)`) |
| `out/s1_owners.csv` | "Bot Picks" tab, which the S1 Draft order tab looks up owners from |
| `out/s1_trades.csv` | optional "Pick Trades" tab |
| `out/s1_picks.json` | the Season 1 website's Draft page |

- `config.json`: `channel_id`, and `start_after_message_id` (only posts after that message are read).
- Secret `DISCORD_BOT_TOKEN` is set under Settings → Secrets and variables → Actions.
- Run locally: `python bot.py` (token in `token.txt`), or `python bot.py --offline` to re-use the last download.

## Fully automatic once the bot is in the server
`config.json` already points at the real transactions channel (`1502469570215022632`), reading only posts after the
channel export (`1584433867840819250`, Dec 20 2026). Until the bot can see that channel it falls back to
`#transactions-test`, so runs never fail.

Invite it (needs Manage Server), and make sure it can **View Channel** + **Read Message History** in #transactions:
https://discord.com/oauth2/authorize?client_id=1578691270199742557&scope=bot&permissions=66560

From then on every 15 minutes it updates, with nobody touching anything:
- `out/transactions.json`: the website's Transactions page, transfer history and roster move counts
- `out/s2_picks.json`: Season 2 pick owners (`base_s2.json` + every newer "s2 r1"-style trade)
- `out/youtube.json`: latest YouTube uploads (`media.py`)
