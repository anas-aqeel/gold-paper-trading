---
name: view
description: Write the run's reasoning, then the view - one argued call and the buying plan from it, chances up, flat and down for days, weeks and months, the drivers behind them, what changed since the last run, BUY levels (only where the forecast supports buying there), wake-ups for code to watch, the proposed buy and the long view - as a draft in session 1 and, after the critique, as the final with an answer to each objection.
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

## 2. The call and the plan
One central call a run, argued in depth (the view's thesis):
- call: what will happen to gold and the TT-bar, as one claim.
- why: the cause of the current move and what usually ends moves like it (the last Fed hike, forced selling running
  out, fund flows turning, positioning cleared, the local premium narrowing), from evidence you opened; the dated
  catalysts ahead; history from the world-gold tools.
- expect, by (a date), confidence (a chance) and wrong_if: what would prove it wrong.
- test: one condition code checks at the end of by, a watch test on a stored series (for example world spot above
  3,500); it is scored on your confidence.
Form today's view from today's evidence first: write_reasoning's answer then shows the last view's chances and its
call with its test; say in changed whether you keep, revise or drop the call.
Then the plan from the call: the BUY now (tolas, 0 to wait), the levels (BUY steps a price can reach) and wake-ups
(calendar or news for event steps); each step's reason says how it follows from the call. plan_summary: the plan in
one line for the owner.

## 3. The draft view (`write_view`, stage draft)
- views: for days (7), weeks (28) and months (91), the chances of up, flat and down at the end, summing to 1. Flat
  means the TT-bar buy ends within the flat band (the brief's cost line) of today's. Start from the base rate:
  `move_odds` for 7, 28 and 91 days with move_pct left out (the flat band), so its flat is your flat; move
  away from it only as far as your evidence carries you. Add up to 3 counterpoints and what
  would change the view, for the owner as "would buy now if ..." or "would wait if ...".
- drivers: each one thing that moves the TT-bar: its channel (world_gold, usd_pkr or local_premium), its basis
  (fundamental: news, policy, macro or demand; positioning; price), its own effect in rupees a tola (signed, worked
  from its evidence; never a distance to a level or target) with its size_basis (the figure from its evidence that
  gives the rupees, with convert_units and convert_currency where units differ; 0 when no source sizes it, and say
  so), the horizons it acts on and its evidence (news
  items you opened with read_news, pages you fetched). A horizon called up or down needs a fundamental driver citing
  a news item or a web page: prices and our own records (reasoning, views, critiques, decisions) are not reasons.
- No hard rules: judge each situation. A level or a chance moves when the evidence moves, and you say what changed.
- changed: what changed in the evidence since the last run's final view (its levels and wake-ups in the brief's
  "Last run", its chances and call in write_reasoning's answer) as it moved yours; "Nothing material" when nothing
  did.
- levels (0 to 4): BUY steps where the owner re-decides, never orders: touching a price is never by itself a reason
  to act. Give one only where your forecast supports buying there; without one, say why in no_level (for example
  "the call favours buying now"). A level comes from the prediction (news,
  geopolitics, the Fed and the dollar, voices, local demand), never from arithmetic. Its reason says what would take
  the price there, what you expect beyond it (the chance of a further move against a reversal, in rupees after
  costs) and why; the email reads it after "we'd sell (buy) only if", so write it in plain words for the owner: no
  tool names, base rates, odds or decimals (those stay in your reasoning). Its evidence: the ids that case rests on. A
  BUY level is on the TT-bar sell (what you pay, plus packing); code stamps history's odds of reaching it within 7
  and 28 days, which its reason weighs. `daily_range`, the swings (`ask` technicals) and `bracket_odds` check a level,
  never set one:
  `bracket_odds` gives which came first in the past, a level above or a level below, and the rupees a tola after costs
  (a BUY level: entry that level plus Rs 2,000 packing; holding: entry the TT-bar buy now, never the average cost).
- Each level is a commitment: a deadline (at most 21 days on; a level you carry keeps its first deadline), your
  reach_chance (your own chance, from your analysis, that the TT-bar sell gets there by then; where it is far from
  history's odds, the reason says why) and a fallback if it is not reached (buy n tolas at market, or none with
  fallback_why). A reach_chance more than 10 points above history's needs reach_because: the news you opened or
  pages you fetched this run that make it likelier. Code stamps its edge: the expected entry by your odds against
  buying now. A level reached since the
  last run is a buy, not a reason to wait lower; lower or drop any last-run level only on new evidence
  (lowered_because: news you opened with read_news or pages you fetched this run that the last view did not cite).
  On its deadline day a level's fallback buy is owed unless new evidence says otherwise (fallback_skipped). The brief
  lists both. With no cash for a tola, none of this binds: say in no_level that the budget is spent.
- A level must be reachable. Karachi's association rate since 2023 followed world gold almost fully over 10 to 30
  days in both directions (falls a little less), but only about 75–80% within a day; a widened premium usually settled
  within about a week (median 5 days, longest 84). This fall is the exception: the premium's own baseline crept up
  (about 0% early 2026 to about +1.6% now; the TT-bar about +3–4% since 18 Nov), so don't expect it back near 0–2%
  soon. A short-term BUY level must be reachable at today's premium (world gold to $X), unless you show why the
  premium will narrow. Code
  stamps each level's premium_check (write_view's answer says it in words): the premium it needs at today's world
  price against this week's, and the world price that reaches it at today's premium. Its reason names the path.
- wake_ups (0 to 5): only when you sense instability or a scheduled event before the next routine run; on most days
  none, and none on a calm day is right. They are not an allowance to use up. Code checks each at the hourly checks
  (every hour 11:00-21:00 PKT; one due overnight at 11:00) and wakes you once: time (a PKT time), price (a
  test on a stored series, like a watch item's), news (categories and/or words, confirmed by the quick story check),
  voice (a forecaster with its own feed), calendar (a calendar event, after its time: use it, not a time, for a
  release, so the specialists who own it are asked). Each has its reason (plain words for the owner, as a level's)
  and evidence and expires within 7 days.
  Only the latest final view's wake-ups are watched: a new final view replaces them, so set again any you still
  want. Once the day has had an extra run, each also needs why_another: what is still unstable, what that run found,
  and why the next routine run is too late; without it, it wakes no second extra run that day.
- review_if (optional, 0 to 3): a test that would call this decision into question, with its by (at most 30 days)
  and why; the first time code finds it true, the decision is reviewed later. None is fine.
- playbook (0 to 4): the dated events of the next 21 days that can move gold: a calendar event by its brief name,
  or one from the news as {name, at} (a time with its zone) citing the item or page you opened that dates it (never
  a remembered date). Each has two branches: when (plain words, like "Hotter than expected"), which way gold likely
  goes, and what we do then (a step of the plan: a level, a fallback, hold). A level that should wait for an event
  names it in after: only prices after it reach the level.
  Each branch's chance: how likely that outcome is, from the consensus, nowcasts, futures pricing and history; the
  event's evidence carries the source.
- why_lines (1 to 3) and biggest_risk: the decision's reasons and its biggest risk, in plain words for the owner.
- proposed: the buy or the wait (`decide-trade`) and its asymmetry in one line, weighing the waiting cost.
- long_view: one cited line: how far below the high, the room to recover.

## 4. The final view (session 2: `write_view`, stage final)
Read your reasoning, the draft and the critique with `get_report`. Answer each blocking or major objection and any C9
(the trade not taken): accept it and change the view, or reject it with a reason and evidence. Do not defend the
draft for its own sake, and do not give in on a point the evidence does not support. Leave a struck target out of
your evidence.
