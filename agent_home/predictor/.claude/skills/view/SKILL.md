---
name: view
description: Write the run's reasoning, then the view - chances up, flat and down for days, weeks and months, the drivers behind them, levels on the TT-bar board prices, the proposed trade and the long view - as a draft in session 1 and, after the critique, as the final with an answer to each objection.
---

# Reasoning and the view

## 1. Reasoning first (`write_reasoning`)
Try to prove your own case wrong, then write what survives.
1. 3 to 5 competing scenarios for the TT-bar: at least one up and one down, and the one that would hurt your
   holdings most.
2. For each: premise (one sentence); why_it_could_happen (the driver and its path to the TT-bar); what_we_would_see;
   evidence (ids or URLs from this run, for or against); counter_argument (the strongest case against, even for the
   one you like); verdict keep or reject, with verdict_reason in one sentence.
3. Pre-mortem: assume_it_lost_because (the most likely reason the trade loses); would_reverse_if (what a later run
   would have to see to change your mind, in plain words: the owner reads it).

## 2. The draft view (`write_view`, stage draft)
- views: for days (7), weeks (28) and months (91), the chances of up, flat and down at the end, summing to 1. Flat
  means the TT-bar buy ends within one round trip (the brief's cost line) of today's. Start from the base rate:
  `move_odds` for 7, 28 and 91 days with move_pct the cost line's round-trip percent, so its flat is your flat; move
  away from it only as far as your evidence carries you. Add up to 3 counterpoints and what
  would change the view.
- drivers: each one thing that moves the TT-bar: its channel (world_gold, usd_pkr or local_premium), its basis
  (fundamental: news, policy, macro or demand; positioning; price), its own effect in rupees a tola (signed, worked
  from its evidence; never a distance to a level or target), the horizons it acts on and its evidence. A horizon called up or down needs a fundamental driver citing a news item or a web
  page: prices and our own records (reasoning, views, critiques, decisions) are not reasons.
- levels (1 to 4, at least one in every view): the prices at which the owner should act, never trades. In cash give
  BUY levels, on the TT-bar sell (what you pay, plus packing); holding, give SELL levels, on the TT-bar buy (what you
  get). Each has its action (BUY n, SELL n or SELL all) and its reason, at least one `daily_range` away from the price
  now. `bracket_odds` checks a target above and a stop below the TT-bar buy now (which close came first within days,
  weeks and months, and the rupees a tola after costs): holding, run it on your SELL levels, entry the TT-bar buy now,
  never the average cost; in cash, on the target and stop a proposed BUY would sell at, named in its asymmetry line.
  BUY levels rest on `daily_range` and `move_odds`.
- proposed: the trade (`decide-trade`) and its asymmetry in one line, from `remaining_move_after_costs` run in this
  run for the exact tolas you propose. A BUY or SELL without it is refused; a HOLD needs none.
- long_view: one cited line: how far below the high, the room to recover.

## 3. The final view (session 2: `write_view`, stage final)
Read your reasoning, the draft and the critique with `get_report`. Answer each blocking or major objection and any C9
(the trade not taken): accept it and change the view, or reject it with a reason and evidence. Do not defend the
draft for its own sake, and do not give in on a point the evidence does not support. Leave a struck target out of
your evidence.
