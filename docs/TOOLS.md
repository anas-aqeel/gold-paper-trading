# Tool inventory

Version 0.3 · 30 Oct 2026 (open cases: B12, B13, F4, F5, F6, F7, F9 and F10, from [research 11](research/11-idea7-cases.md), accepted 30 Oct) · v0.2 · 30 Oct 2026 (section F: memory and fact readers, from [research 10](research/10-idea8-memory.md), accepted 30 Oct) · v0.1 · 27 Oct 2026 · Every tool the gold paper-trading system needs, so you can provide them.

**Status key:**
- ✅ you've already provided it;
- 🟦 **you can provide it**: a self-contained reader or analysis function, like your `live_gold_rate()`;
- 🟧 core system part I'd normally build, because it enforces the fixed rules (exact money, write-once records, paper-only). You can still provide it, and I'll review it against the rules.

**Phase** says when it's first needed (PLAN §3): 1 Foundation · 2 Ledger · 3 Agent · 4 Learning · 5 Dashboard. Section F is newer and uses the roadmap phases in [ARCHITECTURE.md](ARCHITECTURE.md) §7 instead, which take precedence.

---

## The contract every tool should follow (same style as your `live_gold_rate()`)

> **Since 29 Oct (SCHEMA.md):** this is the contract for **low-level readers** like your price tools: their raw output. Everything that informs the predictor, whether tool or agent, then returns one **Report** ([SCHEMA.md](SCHEMA.md)), built from that raw output by an adapter. Write tools return a **Receipt**.

1. Python 3.10+. Standard library only, or packages from the approved list (D24). If a package is new, tell me so it can be approved.
2. One function with no arguments or a few simple ones. It returns a **dict with a fixed schema**:

| Field | Meaning |
| --- | --- |
| `schema_version` | Version of the output format |
| `status` | `success`, `partial` or `error` |
| `retrieved_at` | When the tool ran (UTC, ISO 8601) |
| `sources[]` | One entry per source: `url`, `http_status`, `source_updated_at`, `freshness` |
| `data` | The tool's actual output |
| `warnings[]`, `errors[]` | Problems found along the way |

3. **Money and prices are decimal strings** (for example `"422136.0000"`), never floats. Timestamps always carry a time zone.
4. **Fail closed:** if something is missing or ambiguous, return `error` or `partial`. Never guess a number.
5. Network tools: obey robots.txt and site terms; use timeouts; never get around blocks; send no secrets in URLs. API keys, if any, come from an environment variable, never written in the code.
6. Optional but useful, as in yours: `--tool-schema` and `--output-schema` flags, plus a CLI that prints JSON.

---

## A. Data readers: "accessing data, gathering resources"

| # | Tool | What it does | Input → output | Source | Phase | Status |
| --- | --- | --- | --- | --- | --- | --- |
| A1 | `live_gold_rate()` | Live world gold (USD), world converted to PKR, and **local TT-bar and Rawa buy/sell**, plus open-market USD/PKR | none → v3 JSON | livepriceofgold.com, pakgold.net | 1 | ✅ |
| A2 | `readlatestgoldprice()` in `src/prices/association_rate.py` | The association rate: sarafa.pk's Karachi 24K per-tola card (your v2 tool) | none → v2 JSON | sarafa.pk/en/ (robots allows) | 1 | ✅ |
| A3 | `usdpkr_interbank(date=None)` | SBP's official interbank USD/PKR (mark-to-market "ready" rate). With a date, reads the archive (2020 onward). | date → rate + file date | SBP M2M PDFs | 1 | 🟦 |
| A4 | `usdpkr_open_market(date=None)` | Open-market USD buy/sell: live from A1, history from ECAP PDFs | date → buy/sell | A1; SBP-posted ECAP PDFs | 1 | 🟦 (history only) |
| A5 | `gold_history(start, end)` | Daily world gold USD/oz for back-testing | dates → daily series | currency-api daily snapshots (CC0) | 1 | 🟦 |
| A6 | `macro_series(series_id, start)` | US dollar index, Fed funds rate, 10y real yield, 10y yield, inflation expectations, CPI, VIX | FRED id → dated values | FRED CSV (no key needed) | 1 | 🟦 |
| A7 | `fed_funds_rate()` | Latest effective Fed funds rate and target range | none → value | New York Fed API | 1 | 🟦 |
| A8 | `crypto_mood()` | Bitcoin price and Crypto Fear & Greed index | none → values | Coinbase; alternative.me | 1 | 🟦 |
| A9 | `news_search(query, since)` | Searches global news (wars, Fed, central banks, gold) | query → list of {title, url, source, published_at, tone} | GDELT DOC 2.0 API (free, about 1 request per 5 s) | 1 | 🟦 |
| A10 | `news_feeds()` | Latest Pakistani and Fed headlines with full text where offered | none → list of items | RSS: Business Recorder, Dawn business, APP, Fed monetary press releases | 1 | 🟦 |
| A11 | `sbp_policy()` | SBP policy-rate decisions and statement dates | none → decisions | SBP press release and policy statement PDFs | 1 | 🟦 |
| A12 | `economic_calendar(start, end)` | Upcoming FOMC meetings, US CPI release dates, SBP policy meetings | dates → events | Fed FOMC calendar page; FRED release calendar; SBP | 1 | 🟦 |
| A13 | `pakistan_calendar(year)` | Market days, public holidays, Islamic dates (Eid, Muharram, 12 Rabi-ul-Awal), wedding seasons | year → dated list (moon-sighting dates marked as estimated) | Computed, plus a maintained list | 1 | 🟦 |
| A14 | `central_bank_gold()` | Official gold reserves (central-bank buying), monthly | none → series | IMF data (terms to check) or news | 4 | 🟦 optional |

## B. Analysis tools: "reading the graphs and candlesticks"

All of these work on prices already stored by A1 (local TT-bar and world gold). None of them fetch anything themselves.

| # | Tool | What it does | Input → output | Package | Phase | Status |
| --- | --- | --- | --- | --- | --- | --- |
| B1 | `build_candles(series, timeframe)` | Builds open/high/low/close candles (5 min, 1 hour, 1 day) from stored readings | series id, timeframe → candles | stdlib | 3 | 🟦 |
| B2 | `indicators(series, timeframe, names)` | Moving averages (SMA/EMA), RSI, MACD, Bollinger Bands, ATR, ADX, Stochastic | candles → values per bar | TA-Lib | 3 | 🟦 |
| B3 | `candlestick_patterns(series, timeframe, last_n)` | Detects candlestick patterns (doji, engulfing, hammer, morning star… TA-Lib has 61) | candles → patterns found, with bar time and direction | TA-Lib | 3 | 🟦 |
| B4 | `support_resistance(series, timeframe)` | Swing highs and lows, pivot points, recent ranges, distance to each level | candles → levels | stdlib / numpy | 3 | 🟦 |
| B5 | `render_chart(series, timeframe, overlays)` | Draws a candlestick chart **as a PNG image** that the agent can look at, also used for the notifier's messages and the dashboard | series, timeframe, indicators to overlay → PNG file path | matplotlib (**new: needs your approval**) | 3 | 🟦 |
| B6 | `volatility(series, horizon)` | Recent volatility and a GARCH forecast, giving the expected price range over the horizon | series → sd, expected range | arch | 3 | 🟦 |
| B7 | `trend_regime(series)` | Trending, ranging or volatile market; trend strength | series → regime label + scores | statsmodels / TA-Lib | 3 | 🟦 |
| B8 | `seasonality(series)` | Day-of-week and month effects; Eid and wedding-season windows | series + A13 → effects with sample counts | statsmodels | 4 | 🟦 |
| B9 | `cost_calculator(target_tola, prices)` | Splits a target weight into bars with the least packing; total cost, round-trip cost and break-even move | weight, buy/sell → bars, costs | stdlib Decimal | 2 | 🟦 |
| B10 | `barrier_probability(entry, target, stop, horizon)` | Chance the target is hit before the stop, given volatility. This is the no-skill baseline for BUY calls. | levels + B6 → probability | stdlib / numpy | 4 | 🟦 |
| B11 | `base_rate_pe(horizon)` | How often "buy now pays off after about 2 weeks" happened historically, as of a date. This is the no-skill baseline for forecasts. | date → probability, sample count | stdlib | 4 | 🟦 |
| B12 | `lag_model()` | Measures how much of a world-gold move reaches the local price, and how fast, rises and falls separately (R§4). Specification fixed in writing first: written and hashed in roadmap phase 2 ([ARCHITECTURE.md](ARCHITECTURE.md) §7, row 2.10); the estimation is unchanged. | stored series → estimates, tests | statsmodels, arch | 4 (spec: roadmap P2) | 🟦 |
| B13 | `driver_event_study(event_type)` | How SBP or Fed decisions, CPI, war news and similar moved the local price, by how much and when (R§5). Specification written and hashed in roadmap phase 2. Its descriptive part is the platform tool `event_study` (owner human, run weekly by code, roadmap phase 2): for each registered event type, the median move and the share that faded at each of sessions 1–24. Outside view only: the dashboard, the opening specialist's pack, a case's prior and the scoring baseline; never the orchestrator. | events (A9–A13) + prices → effects | statsmodels | 4 (descriptive `event_study`: roadmap P2) | 🟦 |

## C. Agent tools: the agent's "hands" (MCP tools Claude calls)

These are the only actions Claude can take. Each is a thin request to the ledger service, which validates everything.

| # | Tool | What it does | Phase | Status |
| --- | --- | --- | --- | --- |
| C1 | `get_state()` | Cash, bars held, open calls, today's budget left, data freshness. Locked until the blind view is stored (`RECORD_LOCKED_UNTIL_BLIND`). | 3 | 🟧 |
| C2 | `get_series(series, from, to)` | Stored prices and macro values, with source and timestamps | 3 | 🟧 |
| C3 | `run_analysis(name, params)` | Runs any B tool and returns its result, or a chart image from B5 | 3 | 🟧 |
| C4 | `get_news(query, since)` | Stored news from A9 and A10, plus an on-demand A9 search, logged | 3 | 🟧 |
| C5 | `write_prediction(record)` | Validates every R§6 field, then hashes and stores the call | 3 | 🟧 |
| C6 | `paper_order(side, bars, prediction_id, limit, validity)` | Paper buy or sell at the live price from A1, guarded (D2) | 3 | 🟧 |
| C7 | `amend_limits(id, changes, reason)` | Changes a stop, target or deadline; logged with the reason | 3 | 🟧 |
| C8 | `schedule_wakeup(at, depth, reason)` | Asks to be woken later for a quick or full check | 3 | 🟧 |
| C9 | `write_lesson(text, evidence)` / `propose_change(...)` | Sends lessons and playbook changes to the approval queue (D16). The lesson part is now `remember` ([SCHEMA.md](SCHEMA.md)). You approve each lesson until roadmap phase 5; from then a grader approves and you have a 3-day veto. | 4 | 🟧 |

## D. Ledger, records and learning (inside the system)

| # | Tool | What it does | Phase | Status |
| --- | --- | --- | --- | --- |
| D1 | Ledger service | The only writer: cash, bars, fills, costs, net worth, benchmark; refuses anything that breaks a fixed rule | 2 | 🟧 |
| D2 | Records and hash chain | Write-once predictions and events; `verify` re-checks the whole chain | 2 | 🟧 |
| D3 | Checks engine | Applies exit rules on every new price; scheduled checks; AVOID and delay shadows; after-sale watch | 2 | 🟧 |
| D4 | Scoring and learning | Came-true outcomes and their baselines, Brier skill, calibration, gates, every variant counted | 4 | 🟧 |
| D5 | `timestamp_proof()` | Daily OpenTimestamps proof of the chain | 2 | 🟦 |

## E. Messages and operations

| # | Tool | What it does | Phase | Status |
| --- | --- | --- | --- | --- |
| E1 | `notifier.send(Notification)` (was `telegram_send`) | Sends daily and weekly reports and alerts by email through Gmail to your own inbox (outbox until the app password is entered) | 1 | 🟦 |
| E2 | Notifier commands (named Telegram commands in frozen contracts) | `status`, `pause`, `resume`, `veto <id>`, `start season`; your chat only, read-only otherwise | 5 | 🟦 |
| E3 | Dashboard | Private phone page (D24, D25) | 5 | 🟦 / 🟧 |
| E4 | Backup and restore check | Hourly encrypted snapshot on the VPS; GitHub job pulls it and verifies it restores (D28) | 1 | 🟧 |
| E5 | Heartbeat | Pings healthchecks.io; alerts if anything goes quiet (D28) | 1 | 🟦 |
| E6 | Session runner and usage governor | Starts Claude headless sessions, enforces the budget, handles rate limits and errors | 3 | 🟧 |
| E7 | Scheduler and watchdog | Timers for collectors, checks, reviews and wake-ups; detects sharp moves | 1 | 🟧 |

## F. Memory and fact readers (accepted 30 Oct 2026)

These read our own records, not the web. They enforce the fixed rules, so they're core parts I'd build. **Phases here are the roadmap's** ([ARCHITECTURE.md](ARCHITECTURE.md) §7). **Owner** is the one agent whose toolbox holds the tool; each is built by us (except F9, which the orchestrator builds in the workshop), and you approve it before it's used. Every read passes the time gate: nothing stored after the run's cutoff comes back ([SCHEMA.md](SCHEMA.md) §16.2).

| # | Tool | What it does | Owner | Phase | Status |
| --- | --- | --- | --- | --- | --- |
| F1 | `memory(query?, kind?, since?, max_findings=10)` | Approved lessons and resolved past predictions with outcomes, as known at the cutoff (version 1.1.0) → Digest | Orchestrator (the predictor in phases 1–2) | 1 | 🟧 |
| F2 | `get_prediction(decision_id, parts)` | One past call by id: the record, its decision snapshot (what it saw), and its outcome and score. `since` (days used, signposts tripped; no prices) from phase 2; the memory analyst's notes from phase 4 → `records@1` | Orchestrator | 1 | 🟧 |
| F3 | `get_report`, `get_finding` | Drill down into a stored Report, now as of the run's cutoff. Past the gate: `NOT_AVAILABLE_AT_CUTOFF`. | Orchestrator | 1 | 🟧 |
| F4 | `store_as_of(decision_id, series? or categories?, limit=50)` | The store as it stood at a **past** call's cutoff, each item flagged seen or not seen by that call. Never today's sources: from phase 3 those come through the owning specialist. From phase 3 it also returns case and case_event records (locked until the blind view); from phase 4 it is memory_analyst's case reader. → `records@1` | Orchestrator | 2 | 🟧 |
| F5 | `open_items()` | The ids of what is still open: calls, positions and, from phase 3, cases. Locked until the blind view is stored. → `records@1` | Orchestrator | 2 | 🟧 |
| F6 | `scoreboard`, asked as `ask("scoreboard", {forecaster, window_days=180, stage, group_by?})` | Scores as of the cutoff: n, `n_ind`, Brier, climatology Brier, Brier skill with an interval, raw and shrunk hit rates, stickiness; blind, final or both. With `record: cases` (phase 3): per case opener, n, `n_ind`, `n_void`, `case_size_bias` and `case_size_skill` (`res.case.v1`) → Digest | Orchestrator | 2 | 🟧 |
| F7 | `last_run()` | A specialist's own carry-forward: the Report it builds on, its live watch items, the titles of new items in its categories since then, up to 3 lessons, and its own open cases with the move since each opened (F10). One platform tool; the runtime limits it to the calling specialist. | Platform (one tool); the runtime lets each specialist read only its own | 3 | 🟧 |
| F8 | `similar_calls(k≤20)` | Our past decisions whose frozen market values are nearest today's, at most one per 12-session block, whatever their outcome. The query is logged. | `memory_analyst` | 4 | 🟧 |
| F9 | `remaining_move_after_costs(case_id or prediction_id)` | `remaining_move_after_costs` is the only remaining-move tool. The move since a case or call comes from one code function, `move_since()` (F10), which no agent calls. It fills the owner's pack, the stage-2 open-cases table, this tool's first four metrics and the case scores. For one case or one call, this tool reports the move since it opened (world and TT-bar sell, sessions and share of the window used), the expected move, the share already done, the remaining move, the round-trip cost at today's price, and the remaining move after that cost. 9 metrics, no view → Report. Locked until the blind view. | Orchestrator (cross-specialist, so no specialist owns it). The orchestrator builds it in the tool workshop to a fixed reference spec, and you approve it before use | 3 | 🟧 |
| F10 | `move_since(anchor, as_of)` | Code only: the move since a case opened or a call was made, in world gold and on the TT-bar sell, plus the sessions and share of the window used. A missing price gives null, never 0. No agent's toolbox holds it and no model calls it. It fills the owning specialist's pack, the orchestrator's stage-2 open-cases table, F9's first four metrics and the case scores. | Platform code; no agent | 3 | 🟧 |

**Write side, changed:**
- `write_opinion(..., stage: blind | final)`: on a follow-up, the blind view comes first (phase 1).
- `write_prediction` and the HOLD, EXIT and amend writes each also store a decision snapshot (phase 1).
- `remember` proposes a lesson (C9). From phase 2 an approved one is a `lesson@1` record.

**The memory specialist** (`memory_analyst`, an agent, phase 4) is not a tool. The orchestrator asks it like any producer, only after its blind view, at most 4 sessions a week.

---

## Where to start, if you want to provide tools

The most useful order:

1. **A3** `usdpkr_interbank` (SBP PDF reader, with history)
2. **A10** `news_feeds` and **A9** `news_search`
3. **A13** `pakistan_calendar`
4. **B1–B5**: candles, indicators, candlestick patterns, support/resistance, and the chart image renderer
5. **A6–A8**: macro and crypto readers
6. **E1** `notifier.send`

I'll run each tool you give me, check its output against live data, and wire it in, as I did with `live_gold_rate()`.
