---
name: research
description: Research the gold market before deciding - the trend over weeks to months, why gold moved and what could move it next (war, the Fed, the dollar, the rupee, local demand) - from the stored prices and news first, then the web where the store is thin.
---

# Research

Look for what would change your decision, not for everything.

- Trend: `price_history` for the TT-bar and world spot (90 to 365 days). The store goes back only to when collection
  began; for older history use WebSearch.
- Why it moved and what comes next: `ask` news (since the last run), `news_history` (up to 120 days, by words), then
  WebSearch for what we do not store: the Fed and US rates, the dollar, war and sanctions, central-bank buying, the
  rupee, the SBP and the IMF, local demand (weddings, Eid). WebFetch a page when a result needs its detail.
- Local against world: convert world spot with `convert_units` (troy_ounce to tola, kind price_per_unit) and
  `convert_currency` (USD to PKR). A large gap is usually a unit mix-up, not a bargain.
- Price status: verified (two sources agree), unverified (one source; normal for the TT-bar), suspect (do not lean
  on it), failed (old: this run did not read it), market closed (the last close counts).
- Weigh sources: dated, named and primary beats an anonymous forecast; one story at many outlets counts once; old
  news is not new evidence. Note the id or URL of what you will cite.
