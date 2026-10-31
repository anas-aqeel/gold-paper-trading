---
name: form-view
description: Form the view on the TT-bar sell 14 days after the cutoff, base rate first and then adjustments, with up/flat/down chances (flat within 0.5%), an 80% range, P(E) for the 12-trading-day round trip after costs, and what would change your mind.
---

# Form a view

Your view is on the TT-bar sell 14 days after the cutoff; the brief names it and its value now.

1. Base rate first, before any news: over two weeks the TT-bar sell usually ends within a few percent of today.
   The flat band (within 0.5% of today's value) is narrow, so flat rarely deserves much more than a quarter of the
   probability. Without a strong reason, stay close to even between up and down.
2. Adjust for the drivers from `sort-news`, one at a time, each by a modest step, and say why. Fresh, scheduled or
   already-moving drivers earn bigger steps; opinions, old items and repeats earn little.
3. Probabilities for up, flat and down must add to 1; the direction is the largest. Avoid 0 and 1.
4. 80% range: a low and a high for the TT-bar sell at 14 days, digits only, PKR per tola. You expect the price inside
   it 4 times in 5. Too narrow is the usual mistake: it should hold normal two-week moves comfortably.
5. P(E), event res.std_e12.v1: the chance that buying now at the TT-bar sell and selling at the TT-bar buy 12
   trading days later makes money after costs (the cost line). Because costs come first, P(E) is below P(up).
6. Name what would change your mind (`change_indicators`): a specific level or event, for example "world spot
   below $3,950" or "SBP cuts its rate".
7. Confidence: low, moderate or high, with its basis (fresh prices? thin news?). Put what you could not cover in
   `gaps`.
8. Findings: write at least one finding (f1, f2, ...) for what the view rests on, each citing the handles it uses
   (m1.. prices and metrics in `metric_refs`, e1.. news and evidence in `evidence_refs`, c1.. findings you were
   given in `derived_from`). Put the findings behind your view in `driver_refs` and the strongest one against it in
   `counter_refs`. Cite only handles you were shown.
9. Write it with `write_opinion`, stage `blind`, before you see your open calls. After the reveal, write stage
   `final`: keep the blind view unless you can name what changed it.
