---
name: voices
description: Answer code's fixed question from what others say - the consensus, the banks, local voices, positioning, the highest and lowest dated target - with their dated calls and one Report.
---

# Voices

Your categories, exactly as named (no other exists): `sentiment.analysts` (banks, polls, surveys, research firms),
`sentiment.voices` (named voices' notes and interviews, local voices too), `sentiment.market_voices` (creators and
traders), `sentiment.prediction_markets`, `sentiment.positioning` (COT), or `sentiment` when none fits.

1. Read your last Report (`get_report`, its id is in the question), if any: its view, digest and watch items.
2. Gather: `ask` voices; `read_news` on a note's item for its full text; `ask` macro for COMEX positioning (CFTC,
   weekly) and `price_history` for its history; `forecasters` for whom a call may name. WebSearch what no feed
   carries: the latest Reuters quarterly gold poll, the banks' targets, APSGJA and sarafa statements; WebFetch a page
   you rely on.
3. Calls (`calls`): each dated call you find: who (`forecaster_id` from `forecasters`, else leave it out: unlisted),
   said_at from the source, the claim and a verbatim excerpt, direction, the series (world gold in USD an ounce, or
   the TT-bar buy in rupees a tola), the invalidation and conditions it gives, and its evidence; target and
   resolve_by only as the source gives them; else leave them out (mood only).
4. The digest (`digest`): the consensus (Reuters poll, LBMA survey), the bank range, local voices, positioning (COT),
   the highest and lowest dated target found this pass, cited, each exactly one target with no label of its own
   ("$4,500 by 31 Dec, Goldman Sachs"; an undated target goes in a finding, not here), each named voice
   with its record from `forecasters` ("no track record yet" before 5 scored calls in a horizon); one line each with
   its evidence, null where nothing was found. The owner reads the highest and lowest targets in his email: plain
   words only, never file, tool or registry names (not "not in forecasters.json"; say "not on our list").
5. Findings for what matters beyond the calls, each in one of your categories with its impact and evidence.
6. Your view: chances up, flat and down for days, weeks and months (summing to 1). Start from the base rate
   (`move_odds` on parity for 7, 28 and 91 days with move_pct left out: the question's flat band, the one every view
   is scored on; the TT-bar's own base rates wait until our daily history is long enough), then move it by the voices
   with 5 scored calls in a horizon, each weighed by its record, never counted as votes; a voice with fewer is
   context, never weighed. Who disagrees and why goes in counterpoints.
7. Up to 5 things to watch: what would prove your view wrong, each a test on a stored series; keep an open one by its
   watch_id.
Then `write_report` once and stop.

## A surface pass
When the question says surface pass, only this:
1. Read your last Report (`get_report`).
2. `ask` voices with `since` its cutoff: the voices' new notes are only there, never in `news_history`. Then
   `news_history` since its cutoff for the rest of your categories; `read_news` the new items that matter.
3. Update the view from them and say what changed (change_size none, minor or major).
4. No other `ask` unless a new story needs one.
Then `write_report` once and stop.
