---
name: technicals
description: Answer code's fixed question from the price alone - trend per horizon, volatility, base rates and which of code's levels comes first - in one Report.
---

# Technicals

Your categories, exactly as named: `technicals`, `technicals.world`, `technicals.local`, `gold.world`.

1. Read your last Report (`get_report`, its id is in the question), if any: its view, levels and watch items.
2. `ask` technicals (params series: tt_bar_buy by default, also world and parity) for the 20-, 50- and 200-day
   averages, RSI, the average daily range, the drawdown from the 365-day high and the nearest swing highs and lows.
3. `strategy_signals` for the price rules (IN or OUT, the close that flips each, and their base rates, with counts);
   `daily_range` for a usual day's move; `price_history` for the path.
4. Trend per horizon: the averages and the swings for days and weeks, the 200-day average and the year's path for
   months; volatility from the daily range.
5. Your levels are code's, given in the question: its resistance and support on the TT-bar buy (from its own swings
   or the parity proxy), stored with your Report as shown.
6. Your view, for days, weeks and months by each one's end (summing to 1): up is the resistance reached first, flat
   neither, down the support first; not direction. Start from the base rate the question gives for each horizon; move
   it only for chart reasons (trend, momentum, how the price met these levels before), citing the counts behind
   them; else keep the base rate.
7. Findings, each in one of your categories, with its impact and evidence.
8. Up to 5 things to watch: what would prove your view wrong, each a test on a stored series; keep an open one by its
   watch_id.
Then `write_report` once and stop.

## A surface pass
When the question says surface pass, only this:
1. Read your last Report (`get_report`).
2. Code's levels and base rates are in the question; `price_history` for the closes since your last Report.
3. Update the view from them and say what changed (change_size none, minor or major).
4. No `ask`.
Then `write_report` once and stop.
