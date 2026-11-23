---
name: view
description: Write the run's reasoning, then the view - chances up, flat and down for days, weeks and months, the drivers behind them, what changed since the last run, levels to re-decide at (only where the forecast supports acting), wake-ups for code to watch, the proposed trade and the long view - as a draft in session 1 and, after the critique, as the final with an answer to each objection.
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
  means the TT-bar buy ends within the flat band (the brief's cost line) of today's. Start from the base rate:
  `move_odds` for 7, 28 and 91 days with move_pct left out (the flat band), so its flat is your flat; move
  away from it only as far as your evidence carries you. Add up to 3 counterpoints and what
  would change the view, for the owner as "would buy more if ..." or "would sell if ..." where a side applies.
- drivers: each one thing that moves the TT-bar: its channel (world_gold, usd_pkr or local_premium), its basis
  (fundamental: news, policy, macro or demand; positioning; price), its own effect in rupees a tola (signed, worked
  from its evidence; never a distance to a level or target) with its size_basis (the figure from its evidence that
  gives the rupees, with convert_units and convert_currency where units differ; 0 when no source sizes it, and say
  so), the horizons it acts on and its evidence (news
  items you opened with read_news, pages you fetched). A horizon called up or down needs a fundamental driver citing
  a news item or a web page: prices and our own records (reasoning, views, critiques, decisions) are not reasons.
- No hard rules: judge each situation. A level or a chance moves when the evidence moves, and you say what changed.
- changed: what changed in the evidence since the last run's final view (the brief's "Last run": its chances,
  levels and wake-ups) as it moved yours; "Nothing material" when nothing did.
- levels (0 to 4): points where the owner re-decides, never orders and never stop-losses: touching a price is never
  by itself a reason to act. Give one only where your forecast supports acting there. Without a SELL level while you
  hold after this trade (a BUY level in cash), say why in no_level (for example "the evidence favours a recovery;
  hold through dips"). A level comes from the prediction (news,
  geopolitics, the Fed and the dollar, voices, local demand), never from arithmetic. Its reason says what would take
  the price there, what you expect beyond it (the chance of a further move against a reversal, in rupees after
  costs) and why; the email reads it after "we'd sell (buy) only if", so write it in plain words for the owner: no
  tool names, base rates, odds or decimals (those stay in your reasoning). Its evidence: the ids that case rests on. In
  cash a BUY level, on the TT-bar sell (what you pay, plus packing); holding, a SELL level, on the TT-bar buy (what
  you get). `daily_range`, the swings (`ask` technicals) and `bracket_odds` check a level, never set one:
  `bracket_odds` gives which came first in the past, a level above or a level below, and the rupees a tola after costs
  (a BUY level: entry that level plus Rs 2,000 packing; holding: entry the TT-bar buy now, never the average cost).
- A level must be reachable. This month, when world gold fell, the bar moved at once but only about 60–75% of the
  move, and did not catch up within 3 days. So the premium over parity grew with each leg down (from about 0% on 9 Nov
  to about 4%) and has not narrowed. How the bar follows a rise is not known yet: too few up-moves. A short-term BUY
  level must be reachable at today's premium (world gold to $X), unless you show why the premium will narrow. Code
  stamps each level's premium_check (write_view's answer says it in words): the premium it needs at today's world
  price against this week's, and the world price that reaches it at today's premium. Its reason names the path.
- wake_ups (0 to 5): only when you sense instability or a scheduled event before the next routine run; on most days
  none, and none on a calm day is right. They are not an allowance to use up. Code checks each at the hourly checks
  (11:00, 13:00-17:00 and 19:00-21:00 PKT; one due overnight at 11:00) and wakes you once: time (a PKT time), price (a
  test on a stored series, like a watch item's), news (categories and/or words, confirmed by the quick story check),
  voice (a forecaster with its own feed), calendar (a calendar event, after its time: use it, not a time, for a
  release, so the specialists who own it are asked). Each has its reason (plain words for the owner, as a level's)
  and evidence and expires within 7 days.
  Only the latest final view's wake-ups are watched: a new final view replaces them, so set again any you still
  want. Once the day has had an extra run, each also needs why_another: what is still unstable, what that run found,
  and why the next 12:00 or 18:00 run is too late; without it, it wakes no second extra run that day.
- proposed: the trade (`decide-trade`) and its asymmetry in one line, from `remaining_move_after_costs` run in this
  run for the exact tolas you propose.
- long_view: one cited line: how far below the high, the room to recover.

## 3. The final view (session 2: `write_view`, stage final)
Read your reasoning, the draft and the critique with `get_report`. Answer each blocking or major objection and any C9
(the trade not taken): accept it and change the view, or reject it with a reason and evidence. Do not defend the
draft for its own sake, and do not give in on a point the evidence does not support. Leave a struck target out of
your evidence.
