---
name: voices
description: Answer code's fixed question from what others say - the consensus, the banks, local voices, positioning, the strongest bull and bear - with their dated calls and one Report.
---

# Voices

1. Read your last Report (`get_report`, its id is in the question), if any: its view, digest and watch items.
2. Gather: `ask` voices (each voice's latest notes with its bias, Kalshi's odds as bands, the LBMA consensus);
   `read_news` on a note's item for its full text; `ask` macro for COMEX positioning (CFTC, weekly) and
   `price_history` for its history; `forecasters` for whom a call may name. WebSearch what no feed carries: the
   latest Reuters quarterly gold poll, the banks' targets, APSGJA and sarafa statements; WebFetch a page you rely on.
3. Calls (`calls`): each dated call you find: who (`forecaster_id` from `forecasters`, else leave it out: unlisted),
   said_at from the source, the claim and a verbatim excerpt, direction, the series (world gold in USD an ounce, or
   the TT-bar buy in rupees a tola), the target, invalidation and conditions it gives, resolve_by, and its evidence.
   Copy the excerpt exactly from a stored item (cite its nws_ id) and keep its levels in it: only then can it be
   scored. A call read only on the web counts for mood, not for a track record. Code stamps the price at the claim.
4. The digest (`digest`): the consensus (Reuters poll, LBMA survey), the bank range, local voices, positioning (COT),
   the strongest bull and the strongest bear, one line each with its evidence. Track records start in Stage 6: say
   what each voice said, not how good it is.
5. Findings for what matters beyond the calls, each in one of your categories with its impact and evidence.
6. Your view: chances up, flat and down for days, weeks and months (summing to 1): the voices' weight of opinion,
   weighed by bias, never counted as votes. Who disagrees and why goes in counterpoints.
7. Up to 5 things to watch, each with a test code can check; keep an item of your last Report by its watch_id.
8. view_status: new, carried or revised; on a surface pass, change_size.
Then `write_report` once and stop.
