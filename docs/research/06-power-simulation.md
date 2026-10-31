# Research 06: How long until a real edge can be told apart from luck?

Oct 26, 2026. A quick Monte Carlo, standard-library Python only (script: [06-power-simulation.py](06-power-simulation.py)). It gives **honest expectations** for the D7 and D15 timelines; the phase-4 simulator will refine it.

## Setup

| Setting | Value |
| --- | --- |
| Days | Daily trading sessions, 26 a month |
| Gold | Random walk, 0.9% daily volatility |
| Event forecast every day | "A buy now nets > 0.89% (one 2-tola bar's round-trip cost) after 12 sessions" (the standard event E) |
| Forecaster | Sees a noisy hint of the future 12-session return and states a calibrated probability. The noise level sets its skill. |
| Test | Mean Brier improvement over the no-skill base rate, with Newey–West errors (lag 11) for overlapping outcomes. One-sided, a **single look** at each horizon. 1% ≈ the bar when about 10 agents and signals are tested together with false discoveries held to 10%. |
| Runs | 300 per cell |

## Results: chance the forecaster is detected

| Real edge (Brier skill) | 6 months | 12 months | 18 months | 24 months | 36 months |
| --- | --- | --- | --- | --- | --- |
| Strong (≈ 0.21) | 71% | 95% | 100% | 100% | 100% |
| Good (≈ 0.12) | 46% | 77% | 93% | 96% | 100% |
| **Modest (≈ 0.06)** | 22% | 44% | 65% | 72% | 91% |
| Weak (≈ 0.03) | 11% | 20% | 34% | 40% | 61% |

All figures at the 1% level. At the looser 5% level, the modest edge reaches 67% at 12 months.

## What it means

- **A modest real edge needs about 1½–2 years** to be told apart from luck with reasonable odds. A good edge needs about a year; a weak one, 3 or more.
- **These are optimistic:**
  - a single look (repeated checking needs more data);
  - a perfectly known base rate;
  - normally distributed returns;
  - Newey–West errors on short samples can be too small.

  Real timelines will be somewhat longer.
- The same arithmetic applies to "proved itself" (D7) and to lag signals (D15).
- **Ways to speed it up, without fooling yourself** (D15 options):
  - test fewer hypotheses, such as only the lead's and analysts' P(E);
  - use fixed check points (6, 12, 18, 24 months) with error spending;
  - accept the longer timeline.
- The 1–2 week swing length is the root cause: a year holds only about 26 independent outcomes.
