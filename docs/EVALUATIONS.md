# Evaluations of outside tools and techniques (Nov 2026)

Hands-on tests, each re-checked by a second agent. Paper only; no accounts. Costs: 0.78% a tola round trip.

| Tested | Verdict | Key result |
|---|---|---|
| "Ask Claude for strategies, backtest 10 years, refine" (gold, PKR) | Partly: a test bench, not a strategy | No rule beat holding after costs (50/200: 18.4% a year vs 20.6%); refinement overfits (better in-sample in 11 of 12 cases, out-of-sample in 4). Built as `strategy_signals` and the rule benchmark (Stage 3) |
| Instagram @safucryptoo | Not reachable | Instagram answers 429 or a login wall to servers; YouTube titles only. Its mean-reversion idea loses after costs on gold |
| day-trader-skill (US stocks, as designed) | Partly: safe workflow, no edge | Daily setups lost after costs over 16 years; opening-range breakout about -0.1 R a trade; Time Machine no better than chance on target vs stop; risk gate passes trades already past their stop |
| 7 refined day-trading versions (tuned 2010-19, tested once 2020-26 and on fresh stocks) | No | No version beat random entries by more than chance; day trades lost in every test |
| backtesting.py, vectorbt, nautilus_trader, LEAN | Correct, not needed now | Each reproduces our gold 50/200 backtest exactly; vectorbt fits a large strategy lab |
| freqtrade | No | Matches only after 5 workarounds; its defaults change the rule (weekend prices) |
| Kronos (candlestick model), on real candles | No edge yet | Gold ETF and US stock candles (5-minute, and 3 years daily): at best level with "price stays the same"; 20 days ahead on daily candles it misses twice as far (AAPL). A gold daily-candle test needs a data source |

Full-potential round on the VPS (7 Nov), each tool on its own job, re-checked:

| Tested | Verdict | Key result |
|---|---|---|
| freqtrade on BTC/ETH 5-minute candles, 2 years, 0.1% fee | Excellent crypto toolkit, no edge | 3 of 4 ready-made strategies lost 49-71% (holding: -0.2%); tuned on year 1 +13%, unseen year 2 +0.1%; FreqAI too few trades; keyless paper trading on live prices works. Not for gold |
| vectorbt: stops/targets inside daily candles, 300-stock portfolio, walk-forward sweep (2.85M backtests) | Correct and fast; best strategy lab if we need scale | Fills match an independent check to 14 decimals; 200-day rule 6.5% a year vs 13.6% holding (smaller falls); tuned versions lost to holding |
| nautilus_trader: intraday bracket orders on GLD/SPY, PAXG order book | Correct, realistic; no edge | Opening-range rule +0.016% a trade, within noise; order-book signal smaller than fees |
| LEAN Python framework; Kronos on 21 years of GLD daily candles (Yahoo works from the VPS) | Not run: blocked by Auto mode | Need the owner's approval to run them; GLD daily data is ready |

Lesson so far: chart rules and price models alone have not beaten holding after costs; an edge must come from
information (news, geopolitics, macro, local), as the system is designed.
