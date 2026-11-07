# GLD gold-rules screen: pre-registration

Fixed before any result is computed (QUEUE.md section B). Lab only; nothing here changes the app.

## Data
- GLD daily OHLC 2005-01-03 to 2026-11-06 (Yahoo, raw; GLD has no dividends or splits), `eval/kronos/data/GLD_daily.csv`.
- USD/PKR: Bundesbank BBEX3/D.PKR.USD.CA.AC.000 (the series `backfill.py` reads), fetched once. It has values only on
  the 15th and last day of each month; each day uses the last value dated on or before it, never a later one.
- PKR gold, rupees a tola: GLD price × 10 × rate × 11.6638038 / 31.1034768, for open, high, low and close. Approximations:
  one GLD share is taken as 0.1 oz (it holds less, and loses 0.40% a year to fees); high/low are GLD's × that day's
  rate; the local premium is ignored.
- Cross-checks (not used in tests): NBP daily gold (2013 on, $/oz at NBP's dollar) and Yahoo GC=F vs GLD:
  daily-return correlation and level gap.

## Money and fills
Rs 1,000,000, cash earns 0, whole tolas, 0.39% of value on every buy and sell, long or flat only.
Main case: a rule decides at close t from closes up to t; the trade fills at close t+1.
Best-case column: stops and targets fill inside the day (from the day after the buy): at the level, or at the open if
the open is already past it; a day touching both counts as the target. All other exits stay at the next close.

## Grid: 76 base rules × 14 overlays = 1,064 variants
Notation: P = PKR close; SMA_n = mean of the last n closes up to t; entries are events, a rule is flat until one.
- T(n), n ∈ 50/100/150/200/250 (5): in while P > SMA_n; enter when it turns in.
- X(f,s), f ∈ 10/20/50, s ∈ 100/150/200 (9): in while SMA_f > SMA_s; enter when it turns in.
- B(n,e), n ∈ 20/50/100/200, e ∈ 10/20/50-day low or "avg" (16): enter when P > highest close of the previous n days;
  exit when P < lowest close of the previous m days (e = m), or P < SMA_200 (e = avg).
- D(d,p,h), d ∈ 10/15/20/25%, p ∈ 10/20/30%, h ∈ 63/126/252 trading days (36): enter when P first closes at or below
  (1−d) × highest close of the last 252; exit when P ≥ (1+p) × the buy price or h days after the buy, whichever is first.
- S4(L,z), L ∈ 63/126/252, z ∈ 0.25/0.5/1.0 (9): Z = sum of the last L daily log returns / (their sd × √L); enter
  when Z > z, exit when Z < 0. (126, 0.5) is the app's S4.
- DJ (1): in on closes in December and January.
- Overlays (14, one at a time): none; stop 5/8/10/15/20% below the buy price (fixed) or below the highest close since
  the buy (trailing); target 10/20/40% above the buy price. Checked at each close after the buy day; after an
  overlay exit the rule waits for its next entry event.

## Scoring and walk-forward
- Every variant runs continuously from 2005-01-03. Score = annualised Sharpe of daily equity returns after costs
  (√252, rate 0) inside the training window; best score wins, ties to the first in grid order.
- Train 4 years, test the next 2, rolling by 2 years; windows start 1 November:
  train 2006-11..2010-10, test 2010-11..2012-10; ...; train 2018-11..2022-10, test 2022-11..2024-10. Out of sample:
  2010-11-01 to 2024-10-31 (7 test windows).
- Seven tuned strategies: ALL (best of 1,064) and one per family (T, X, B, D, S4, DJ). Each test window follows its
  pick's position; a fresh Rs 1,000,000 account starts flat on 2010-11-01 and pays costs on every change,
  including at window switches.
- Benchmark: buy-and-hold PKR gold, bought at the first close of the same period (costs on that one buy), never sold.
  Both are valued at the last close.

## Tests
- Per tuned strategy, vs holding over the same days: difference in annualised Sharpe and in CAGR. 95% intervals and
  one-sided p (Sharpe difference > 0) by stationary bootstrap of paired daily returns, mean block 21 days, 5,000
  draws, seed 20261107. Holm correction across the 7.
- Many tries: White's Reality Check over all 1,064 fixed variants on 2010-11 to 2024-10 (statistic: max of √n × mean
  daily return minus holding's, same bootstrap); deflated Sharpe ratio of the best variant there with N = 1,064.
- A rule beats holding only if its Holm-adjusted p < 0.05 and its CAGR difference is ≥ 0. Main-case fills decide;
  the best-case column is reported beside it, never used to pass.

## Hold-out: 2024-11-01 to 2026-11-06
Not read until everything above is fixed and run; scripts and pre-hold-out results are hashed first. Each tuned
strategy is picked on 2020-11 to 2024-10, then run once on the hold-out on a fresh account; reported once, with the
same intervals. Passing the walk-forward and a hold-out CAGR difference ≥ 0 = "survives".

## Exit-distance table (descriptive)
Hold gold; sell when P ≤ (1−x) × highest close since the last buy; buy back when P ≥ (1+x) × lowest close since the
sale; x = 5/10/15/20/25%. Same costs and fills. For 2005-01 to 2024-10 and, after the hold-out opens, the hold-out:
CAGR vs holding (bootstrap 95% interval of the difference), worst fall (max drawdown) vs holding, sales per year,
share of buy-backs above the sale price, median buy-back vs sale, median fall avoided (lowest close after a sale vs
the sale).

## Report order
(1) beats holding after costs out of sample, with intervals; (2) exit-distance table; (3) trades a year and time in
market; (4) a surviving rule's exact definition for strategy_signals. Engine: vectorbt 1.2.0, cross-checked by an
independent plain-Python account.
