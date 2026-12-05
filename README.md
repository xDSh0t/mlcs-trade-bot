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
