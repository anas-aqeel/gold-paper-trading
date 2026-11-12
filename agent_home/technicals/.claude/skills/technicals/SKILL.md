---
name: technicals
description: Answer code's fixed question from the price alone - trend per horizon, volatility, base rates and level candidates - with a price-only view and one Report.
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
5. Your view, price only: chances up, flat and down for days, weeks and months (summing to 1). Start from the base
   rate (`move_odds`); move it only as far as `strategy_signals`' base rates for the rules' current IN or OUT state
   differ from it, citing their counts; else keep the base rate.
6. Your levels are code's: the nearest swing low below the TT-bar buy and swing high above it, stored with your Report.
7. Findings, each in one of your categories, with its impact and evidence.
8. Up to 5 things to watch: what would prove your view wrong, each a test on a stored series; keep an open one by its
   watch_id.
Then `write_report` once and stop.
