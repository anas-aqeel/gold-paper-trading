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
| LEAN Python and Algorithm Framework (ARM, 21-year daily test in 15-25 s, 550 MB) | Correct; a cross-check only, not for gold | Examples match all 28 published statistics. Framework trend rule (50 > 200-day, 4 stocks, 2000-21): 9.9% a year vs SPY 6.8% (edge not proven), but -8.4% a year vs holding the same 4 stocks. Tuned settings did worse than the default on unseen years. Pitfalls: default setup trades tiny amounts daily (double fees); real data needs a QC account |
| Scrapling 0.5.1, every feature on 16 real sites (no block forced) | Same reach as ours; not adopted | Plain requests read 15 of 16 sites (refused: Kalshi web 429, Dawn articles 403); disguise and the stealth browser added nothing but cost (1.2-3.4 GB, 3-300x slower); adaptive parsing gave a wrong price in 24 of 24 redesigns at its default (nothing only at the strictest); MCP server and Agent Skill default to disguise and Cloudflare solving. Worth reusing without it: Kitco's public JSON (one plain GET) and per-site selectors for full article text (ING, APP). One-day watch (25 hourly rounds): same prices and feed items as ours, no gain |
| Firecrawl (self-hosted v2.11.703 on the ARM VPS; one-day watches) | Works, no blocks; not adopted | Prices right as text (24/24 hourly reads, our parser on its HTML); the news crawl found 67% of our new items (missed ING and Saxo); change tracking is cloud-only; about 3 GB RAM always on, AGPL, a random browser identity by default. Gain: Business Recorder print-edition business stories our two BR feeds miss |
| Kronos on 21 years of GLD daily candles (mini 225 and small 53 forecasts, 2025-26, after its training cutoff) | No: worse than "price stays the same" | 20 days ahead: miss 11.4% (mini) and 17.0% (small) vs 5.1-5.2%; direction 34-39% vs 61-64% for "always up"; it forecasts falls toward the 512-day average while gold trended up; 80% range held 13-17% of outcomes |
| GLD gold-rules screen: 1,064 rules in PKR per tola (pre-registered in commit a872e7b, branch vps/gld-screen), walk-forward 2010-24, hold-out Nov 2024-Nov 2026 (vectorbt) | No rule beats holding after costs | Holding 13.8%/yr (Rs 1M to Rs 6.1M, 2010-24); every tuned family earned 3.9-16.2 points/yr less; Reality Check p = 0.99; 50/200 crossovers fell 17% at worst vs 36% but earned 3.9 points/yr less; in the hold-out only S4 beat holding, not significantly, after losing before; selling 5-25% below the high cost 0.5-12.5 points/yr and 76-100% of buy-backs were higher. Gold futures (Yahoo GC=F) track GLD (daily-return correlation 0.89, 2005-26) |

Lesson so far: chart rules and price models alone have not beaten holding after costs; an edge must come from
information (news, geopolitics, macro, local), as the system is designed.

Stage 10, `price_range` (the analogs; 18 Nov 2026), set before the run: the 40 nearest past days, at least the horizon
apart, at least 20, the five features equally weighted in units of their spread, raw shares; the flat band Rs 3,200 on
a TT-bar buy of Rs 400,000. Parity's daily closes 15 Jan 2013 to 17 Nov 2026 (3,489, from NBP and the Bundesbank by
our backfill); a forecast at every close from 1 Jan 2018 whose outcome is known, from closes to that day only
(the walk-forward on branch stage-10, commit dc54d7f). Daily forecasts overlap: about n / horizon outcomes are
independent.

| Horizon | Forecasts | Brier tool | Brier base rate | Skill | Log tool | Log base rate |
|---|---|---|---|---|---|---|
| 7 days | 2,235 | 0.674 | 0.660 | -2.1% | -1.110 | -1.089 |
| 28 days | 2,220 | 0.625 | 0.600 | -4.1% | -1.023 | -0.991 |

- By period (2018-19, 2020-21, 2022-23, 2024-26): worse in 7 of 8; 28 days in 2022-23 only, +1.5%.
- Overconfident: said 50-60% happened 38% (7 days) and 47% (28 days); said 60-70%, 50% and 47%.
- A BUY level 2% under the TT-bar sell, 28 days: said reached 49.6%, reached 39.5%. Of 790 outcomes, 12.7% fell under
  its P10, 45.4% under its P50, 79.1% under its P90: the middle right, the upside too low. By its P50 in thirds,
  it said -Rs 6,279, -Rs 4,288 and -Rs 1,748 (medians); the realised medians were -Rs 4,077, -Rs 1,409 and -Rs 2,077:
  no order.
- Not set before the run, a look only: 20 and 100 analogs also lost to the base rate (-4.1% and -1.2% at 7 days,
  -4.1% and -5.2% at 28); every past window gave that level 46.7% to be reached, its outcomes under P10, P50 and P90
  9.9%, 48.3% and 82.6%.

Verdict: worse than the base rate. A fall like today's, below the averages, says nothing usable about the next 7 or 28
days; the analogs add noise and overconfidence. Their rupee ranges are about right in the middle and short on the
upside.

The VPS's live store confirms it: parity 2013-01-15 to 2026-11-18, 2,236 and 2,221 forecasts, Brier skill -2.1% at
7 days and -4.1% at 28; the tool overconfident, the base rate calibrated.

Shipped instead (Stage 10, option A): the analogs dropped; plain history on each level (`history_odds`: how often the
price got that far within 7 and 28 days), guidance the analyst weighs, never a rule.

Level odds, full history (A) against the trailing 365 days (B), set before the run (18 Nov): parity 2013-2026, a
forecast at every close from 2018 for levels ±1, 2 and 3%, scored by Brier. B over A: +1.1% at 7 days, -0.4% at 28,
positive in 2 of 4 periods at each; B overconfident at 28 days (said 84%, happened 73%). The bar (+2% at both, 3 of 4
periods) is not met: the full history stays.
