---
name: macro
description: Answer code's fixed question from the macro drivers of gold - real yields, the dollar, the Fed path, central-bank buying, calendar risk per horizon - with one Report.
---

# Macro

1. Read your last Report (`get_report`, its id is in the question), if any: its view and its watch items.
2. The series: `ask` macro for US yields, the 10-year real yield, the dollar index and the calendar's events in each
   horizon; `price_history` for their history: weigh each by how gold moved with it in `price_history`.
3. The Fed path: the 3-month and 1-year yields against the midpoint of the Fed's target range, read from the latest
   FOMC statement (WebFetch it): the gap is roughly what is priced for the next meetings.
4. What is new: `ask` news with since = your last Report's cutoff (in the question), and `news_history` for the days
   before; read the articles that matter with `read_news`. Central-bank gold buying comes only from cited news: WGC
   notes, PBoC reserve releases.
5. Calendar risk: for each horizon, the FOMC, US CPI and jobs dates in it, and how far the TT-bar and world gold moved
   after the last such release (`price_history` around its date).
6. Findings, each in one of your categories, with its impact (direction, strength, horizon, channel) and evidence; in
   `rationale`, how long it lasts and the rupees a tola it could move the TT-bar only as a cited source or a past move
   in `price_history` shows it; otherwise "unknown".
7. Your view: chances up, flat and down for days, weeks and months (summing to 1). Start from the base rate
   (`move_odds` on parity for 7, 28 and 91 days with move_pct left out: the question's flat band, the one every view
   is scored on; the TT-bar's own base rates wait until our daily history is long enough), then move it by your
   domain's evidence; a horizon your evidence does not reach keeps its base rate. Who disagrees and why goes in
   counterpoints; what would change the view in what_would_change.
8. Up to 5 things to watch: what would prove your view wrong, each a test on a stored series; keep an open one by its
   watch_id.
Then `write_report` once and stop.

## A surface pass
When the question says surface pass, only this:
1. Read your last Report (`get_report`).
2. `news_history` since its cutoff; `read_news` the new items that matter.
3. Update the view from them and say what changed (change_size none, minor or major).
4. No `ask` unless a new story needs one.
Then `write_report` once and stop.
