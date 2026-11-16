---
name: research
description: Research what moves the TT-bar over days, weeks and months - news, geopolitics, the Fed and the dollar, the rupee, local demand - from the stored news (read the articles) and prices first, then base rates and the web where the store is thin.
---

# Research

Look for what would change your view, not for everything.

- What moved and what comes next: the brief's news ids (since the last run) and `news_history` (up to 120 days, by
  words, with excerpts). Open the items that matter with `read_news` and read the article, not only the headline.
  Then WebSearch for what we do not store: the Fed and US rates, the dollar, war and sanctions, central-bank buying,
  the rupee, the SBP and the IMF, local demand (weddings, Eid). WebFetch a page whose detail you will rely on.
- Macro: `ask` macro for US yields and the real yield, the dollar index, the interbank dollar, COMEX positioning and
  the calendar's events in each horizon (FOMC, US CPI and jobs, holidays, Eid); `price_history` has these series too.
- Voices and odds: `ask` voices for named forecasters' latest notes (each with its bias), the prediction markets'
  chances for gold levels and the Fed, and the LBMA consensus: opinions, weighed by record, never a reason alone.
  `get_report` it for the notes its digest omits. WebSearch what no feed carries: the latest Reuters quarterly gold
  poll, and BMI's and Faisal Mamsa's (Tresmark) rupee forecasts.
- Technicals: `ask` technicals (params series) for averages, RSI, the daily range, the drawdown and swing levels: they
  time the entry and check a level, never set a level or the direction.
- Price rules: `strategy_signals` (MA 50/200, volatility trend, the Dec-Jan season) says IN or OUT, the close that flips
  each and its base rates: evidence of basis price, like technicals. `scoreboard` shows how past views scored.
- Trend and base rates: the brief's long view (highs, lows, the distance below the high, parity and the premium over
  it); `price_history` (up to 365 days); `move_odds` (how often a move of a given size happened by the end of 7, 28 or
  91 days); `daily_range` (how far a usual day moves). The TT-bar's own base rates wait until our daily history is
  long enough: use parity (world gold in rupees, years of daily closes).
- Local against world: convert world spot with `convert_units` (troy_ounce to tola, kind price_per_unit) and
  `convert_currency` (USD to PKR). A large gap is usually a unit mix-up, not a bargain.
- Price status: verified (two sources agree), unverified (one source; normal for the TT-bar), suspect (do not lean
  on it), failed (old: this run did not read it), market closed (the last close counts).
- Weigh sources: dated, named and primary beats an anonymous forecast; one story at many outlets counts once; old
  news is not new evidence. Note the id or URL of what you will cite.
