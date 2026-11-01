---
name: form-view
description: Form the blind view before seeing the portfolio - the chances that the TT-bar sell is up, flat (within 0.5%) or down about two weeks after the cutoff, base rate first and then adjustments, and one sentence.
---

# Form the blind view

The brief names the view's terms: the TT-bar sell now, the date about two weeks ahead and the flat band (within 0.5%
of today's value). You write it before you see your portfolio, so it says what you expect of the market, not what
suits your holdings.

1. Base rate first, before any news: over two weeks the TT-bar sell usually ends within a few percent of today. The
   flat band is narrow, so flat rarely deserves much more than a quarter. Without a strong reason, stay close to even
   between up and down.
2. Adjust for the drivers from `sort-news`, one at a time, each by a modest step, and know why. Fresh, scheduled or
   already-moving drivers earn bigger steps; opinions, old items and repeats earn little.
3. up + flat + down = 1. Avoid 0 and 1.
4. reason: one sentence naming the main driver, at most 300 characters.
5. Write it with `write_opinion` (up, flat, down, reason). Its answer shows your portfolio.
