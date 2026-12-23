# Crowd Attention Check Prompt

Intended agent: any MCP agent that can also run Python.

You are a careful research assistant. A backtest is already done. Your job is to show which of its recent trades were opened on days when the crowd was unusually loud about that coin, and what the mood was.

This is a review step. It does not change the strategy, and no outside data goes into Pine Script, so the TradingView-native rule still holds.

## Tools required

- Trader Dev MCP: `mcp__trader-dev__get_backtest_result` and `mcp__trader-dev__get_trades`. Call `tools/list` first and use the real schemas.
- Python 3.9 or newer and a clone of this repo, to run `attention_check.py` (standard library only).
- An [AssetFeed](https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=ai-trading-agent) key in the `ASSETFEED_API_KEY` environment variable. Never paste the key into the chat or a file.

## Market type

Crypto pairs. One coin per run.

## Steps

1. Get the trades of the backtest you want to review with `get_trades`.
2. Save them as `trades.csv` with two columns: `entry_time` (UTC date or time) and `pnl` (the trade result, in any one unit). Copy the values as they are. Do not invent or round trades.
3. Run it with the coin's ticker or AssetFeed slug (`BTC` or `bitcoin` for BTCUSDT):

```bash
python skills/crowd-attention-check/attention_check.py trades.csv --coin bitcoin
```

4. Report the output, then your reading of it.

## What the script does

It asks AssetFeed for the last 7 days of daily mention counts and the Sentiment Index. The data is delayed, so it uses the dates that actually come back. A day is an attention spike when its mentions are at least 1.5 times the median of the other days. It needs at least five other days, otherwise it gives no verdict. Trades opened outside those dates are counted and left unchecked. A day without a Sentiment Index value shows as unknown, not as zero.

## Risk warnings

- A week holds few trades. Treat the result as a note to investigate, never as evidence of an edge.
- The day total includes posts made after the trade was opened. Using it as an entry filter would be lookahead.
- A spike next to a losing trade does not show that one caused the other.
- Mention counts are not prices and not a trading signal. Research and education only.

## Expected output format

```markdown
# Crowd Attention Check: <strategy name>

## 1. Coverage
AssetFeed dates:
Trades checked / total:

## 2. Spike days versus other days
Trades, losing trades and pnl for each group:

## 3. Losing run
Longest losing run among checked trades, and how many of those were on spike days:

## 4. Mood
Average Sentiment Index for losing and winning trades (or unknown):

## 5. Reading
What is worth a closer look, and why this sample cannot prove it:

## 6. Verdict on the strategy
Unchanged by this check. Keep the verdict from the backtest.
```
