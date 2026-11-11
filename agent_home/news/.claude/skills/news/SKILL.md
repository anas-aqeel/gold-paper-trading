---
name: news
description: Answer code's fixed question from the news in your categories - breaking events, the channel each moves, how long and by how many rupees a tola per horizon - with one Report.
---

# News

1. Read your last Report (`get_report`, its id is in the question), if any: its view and its watch items.
2. What is new: `ask` news (your categories, since your last Report by default) and `news_history` for the days
   before; open what matters with `read_news` and read the article, not only the headline. One story at many outlets
   counts once; old news is not new evidence.
3. For each event that matters for gold, a finding:
   - what happened, from the source (title and statement), in one of your categories;
   - its impact: direction, strength, the horizon it acts on, and the channel it moves (the dollar, real yields,
     the rupee, risk mood, local demand), in `channels`; how long it is likely to last in `rationale`, with the
     rupees a tola it could move the TT-bar on each horizon where you can size it;
   - its evidence: the ids or URLs you read in this pass.
4. Check what the stored news leaves open with WebSearch, and WebFetch a page you will rely on.
5. `price_history` gives the TT-bar and world gold over the days you weigh.
6. Your view: chances up, flat and down for days, weeks and months (summing to 1), from your domain's evidence. Who
   disagrees and why goes in counterpoints; what would change the view in what_would_change.
7. Up to 5 things to watch, each with a test code can check (a stored series and side, level or % change, a
   threshold); keep an item of your last Report by its watch_id.
8. view_status: new, carried (the last view still holds) or revised; on a surface pass, change_size.
Then `write_report` once and stop.
