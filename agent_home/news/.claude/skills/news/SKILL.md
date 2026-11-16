---
name: news
description: Answer code's fixed question from the news in your categories - breaking events, the channel each moves, how long and by how many rupees a tola per horizon - with one Report.
---

# News

1. Read your last Report (`get_report`, its id is in the question), if any: its view and its watch items.
2. What is new: `ask` news with since = your last Report's cutoff (in the question), and `news_history` for the
   days before; open what matters with `read_news` and read the article, not only the headline. One story at many
   outlets counts once; old news is not new evidence.
3. For each event that matters for gold, a finding:
   - what happened, from the source (title and statement), in one of your categories;
   - its impact: direction, strength, the horizon it acts on, and the channel it moves (the dollar, real yields,
     the rupee, risk mood, local demand), in `channels`; in `rationale`, how long it lasts and the rupees a tola it
     could move the TT-bar only as a cited source or a past move in `price_history` shows it; otherwise "unknown";
   - its evidence: the ids or URLs you read in this pass.
4. Check what the stored news leaves open with WebSearch, and WebFetch a page you will rely on.
5. `price_history` gives the TT-bar and world gold over the days you weigh.
6. Your view: chances up, flat and down for days, weeks and months (summing to 1). Start from the base rate
   (`move_odds` on parity for 7, 28 and 91 days with move_pct left out: the question's flat band, the one every view
   is scored on; the TT-bar's own base rates wait until our daily history is long enough), then move it by your
   domain's evidence. Who disagrees and why goes in counterpoints; what would change the view in what_would_change.
7. Up to 5 things to watch: what would prove your view wrong, each a test on a stored series; keep an open one by its
   watch_id.
Then `write_report` once and stop.

## A surface pass
When the question says surface pass, only this:
1. Read your last Report (`get_report`).
2. `news_history` since its cutoff; `read_news` the new items that matter.
3. Update the view from them and say what changed (change_size none, minor or major).
4. No `ask` unless a new story needs one.
Then `write_report` once and stop.
