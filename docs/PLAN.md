# Gold Paper-Trading: Plan and Research

Version 0.4 · Oct 26, 2026 · Status: **waiting for your decisions** (section 4). Nothing has been built, installed or connected, and no account has been created.

This plan answers *Gold Paper-Trading Requirements* (Oct 26, 2026); "R§6" means section 6 of that doc. Unfamiliar terms are explained in the [glossary](#7-glossary).

| Document | What's in it |
| --- | --- |
| **PLAN.md** (this file) | Findings, design overview, build phases, **decisions**, risks |
| [DESIGN.md](DESIGN.md) | The exact rules behind every decision |
| [research/01](research/01-local-24k-rate-sources.md) · [02](research/02-world-gold-fx-macro-feeds.md) · [03](research/03-pakistan-tax.md) · [04](research/04-claude-code-runtime.md) · [05](research/05-open-source-components.md) · [06](research/06-power-simulation.md) · [07](research/07-karachi-feeds-and-offbox-services.md) · [08](research/08-reading-the-association-rate.md) | Local rate · world gold, FX and news feeds · tax · Claude Code runtime · open-source components · how long proof takes · Karachi feeds and backup services · **reading the association rate accurately** |
| [review/](review/2026-10-26-verification-and-critique.md) | Four rounds of independent fact checks and critiques, and what each changed |

**How to answer:** reply **"all recommended"**, or list only the numbers you want different, as in "D3: keep Rs 2,000". Please also answer the six questions in 4.0.

---

## 1. What the research found

### 1.1 One official daily rate, but counter prices differ and move

**The official daily reference is the association rate.** The All Pakistan Sarafa Gems & Jewellers Association, based in Karachi, sets it. News channels announce it, including ARY News: ARY reports it but doesn't set it. It comes out in the early or mid afternoon, and the time varies:

| Day | Rate per tola | ARY News published |
| --- | --- | --- |
| 26 Oct | Rs 423,436 | 14:25 PKT (other outlets from about 13:07) |
| 27 Oct | Rs 422,136 | 16:49 PKT |

**The association uses a fixed formula** (research 08; it held on 52 of 52 days, 24 Aug – 27 Oct): **rate per tola = 100 × the international $/oz it quotes + Rs 22,536**. For example, on 27 Oct: 100 × 3,996 + 22,536 = Rs 422,136. So every Rs 100 change in the rate is a $1 move in world gold, and the USD/PKR rate doesn't enter the daily figure.

**In Karachi, by your experience, about 99% of purchases are at exactly the association rate, plus packing.** In fast markets, when world gold has moved but the announced rate is stale, jewellers move away from it by **up to about Rs 5,000 per tola**, by supply and demand. For example, they pay less when buying back after a sharp world fall. Sometimes it's more, sometimes less. This is the basis of the recommended price model (D1–D3).

Elsewhere, bazaar and dealer prices differ more and move during the day. On 26 Oct:

| Rate | 26 Oct | How it moves |
| --- | --- | --- |
| **Association rate** (official reference, in the news) | Rs 423,436 | About once a day, roughly 13:00–17:00 PKT. Revised within a day on rare occasions. Not on Sundays or holidays. Suspended in Sept 2023, and reportedly in June 2026. |
| One dealer's bar rates (small bars, ARY and Simba alike) | sell Rs 422,000 / buy back Rs 419,500 | Set by hand during counter hours, about 14:00–21:30 PKT; changed at 14:24 and 17:59 |
| Bazaar quotes (Karachi, Rawalpindi) | Rs 413,700–420,000 | During market hours |
| World parity (world $/oz × USD/PKR × 0.375) | about Rs 417,000 | Continuously |

Sources:

| Source | What it is | Automated use |
| --- | --- | --- |
| **Gold Silver Studio, Islamabad** (dealer) | Publishes its bar rates as a data file, `/api/rates.json`. **Its robots.txt explicitly allows that file**, and no terms of use were found. | Islamabad, a different city with its own spread. **Optional reference only**, never a fill price. Usable under rule D11 (ii). |
| sarafa.pk API | Sold as "rates", but **a formula**, not a market quote: no timestamp, no buy or sell side | Not usable as a price, nor for the lag study |
| gold.pk (Karachi bazaar buy/sell; credits the Karachi Sarafa Association) | What many Karachi buyers check | Its terms forbid use without written consent, and it blocks automated reading. **The system can't use it**, since nobody is contacted. You can still check it yourself. |
| pakgold.net (Rawalpindi bazaar) | Bazaar prices | Its terms forbid copying; it can't be used |
| ARY News | Announces the association rate | Its robots.txt allows article pages but **disallows its news feeds**, so the feeds aren't used |
| goldpricez.com | Parity-based price | Terms forbid scraping |

### 1.2 Costs: Karachi practice versus one Islamabad dealer

**Karachi (your experience, the recommended model):** buy and sell at the association rate, plus about Rs 2,000 packing per bar when buying. A stale-rate adjustment of up to Rs 5,000 per tola applies against you in fast markets. At 27 Oct's rate (Rs 422,136):

| Bar | Normal round trip | Worst case in a fast market |
| --- | --- | --- |
| 1 g | Rs 2,000 (5.2%) | Rs 2,429 (6.4%) |
| ½ tola | Rs 2,000 (0.94%) | Rs 4,500 (2.1%) |
| 1 tola | Rs 2,000 (0.47%) | Rs 7,000 (1.65%) |
| **2 tola (one bar)** | **Rs 2,000 (0.24%)** | **Rs 12,000 (1.42%)** |
| 10 tola | Rs 2,000 (0.05%) | Rs 52,000 (1.23%) |

**One Islamabad dealer, for comparison** (used only as a harsh "what if" view). Its own files (26 Oct) show:
- **packing of Rs 2,500 per bar** (Rs 2,000 for 10 g and 1-tola bars, Rs 0 for the 10-tola bar), not refunded on buy-back;
- a **buy-back Rs 2,500 per tola below** the selling rate (Rs 3,000 on 10-tola bars).

| Bar | Costs to buy, all-in | Round-trip cost | % |
| --- | --- | --- | --- |
| 1 g | Rs 38,680 | Rs 2,714 | 7.0% |
| 5 g | Rs 183,402 | Rs 3,572 | 1.95% |
| ½ tola | Rs 213,500 | Rs 3,750 | 1.76% |
| 10 g | Rs 363,803 | Rs 4,143 | 1.14% |
| 1 tola | Rs 424,000 | Rs 4,500 | 1.06% |
| **2 tola** | **Rs 846,500** | **Rs 7,500** | **0.89%** |
| 10 tola | Rs 4,210,000 | Rs 30,000 | 0.71% |
| *R§3's mock, 2 tola* | — | *Rs 2,000* | *0.24%* |

### 1.3 World gold and USD/PKR

- **Your two pre-approved sources work.**
  - gold-api.com: the live world price, free, refreshed every 30 s. Its terms say "Commercial use… always permitted". It has no PKR.
  - The State Bank (SBP): the official interbank USD/PKR as a daily PDF, about 15:15–16:10 PKT. **The dated archive goes back at least to June 2020** (checked: 15 Jun 2020 = 164.8560).
- **History for the lag study:**
  - world gold: the $/oz figure the association itself quotes in every article, plus free public-domain daily snapshots (currency-api). The GLD fund archive was dropped because its robots.txt disallows automated access;
  - USD/PKR: SBP's dated PDFs;
  - intraday: collected by us from day 1.

  A free gold history found first turned out to be a smoothed blend that would fake a lag, so it's not used.
- **Open-market USD/PKR:** SBP posts the exchange companies' (ECAP) closing rates as PDFs.

### 1.4 Macro, mood and news

| Area | Sources |
| --- | --- |
| Rates, dollar, inflation, volatility | FRED, the New York Fed |
| Gold-fund flows | From news (the GLD archive disallows automated access) |
| Crypto and mood | Coinbase, Crypto Fear & Greed |
| News | GDELT (searchable global news); RSS from Dawn, Business Recorder, Express Tribune, APP and the Fed |
| State Bank decisions | SBP policy statements (for example, SBP raised its policy rate to 12% from 27 Oct 2026) |

- **Central-bank buying:** from news, or IMF reserves data if approved (D11).
- **Import duties, wedding and Eid demand:** news and a calendar.

### 1.5 Claude Code 24/7 on your Max plan

- **Allowed:** scheduled headless use is documented for scripts.
- **Grey zone:** Max limits "assume ordinary, individual usage", and the Consumer Terms bar automated access except where explicitly permitted. **Claude should run only when judgement is needed** (D20).
- **Version pin:** the version must be pinned, because a future version may stop reading the subscription token in headless mode.
- **Two clauses on finance:**
  - the Consumer Terms bar relying on Claude to buy or sell;
  - the Usage Policy (from 12 Nov 2026) treats personalised buy/sell recommendations as high-risk but excludes research and analysis.

  A paper test fits, and every real purchase stays your own decision (R§1, D19).

### 1.6 Components

- **Our own** small exact ledger on SQLite.
- **Analysis:** TA-Lib (BSD; Python ≥ 3.11), statsmodels, arch and scikit-learn.
- **Avoid pandas-ta**, whose provenance is gone.
- Full list in D24.

### 1.7 Tax (R§8 open question 3)

- Gold bars are almost certainly a capital asset.
- Gains are taxed at **normal slab rates**, with no holding-period relief since 2022.
- Frequent swings **risk being treated as business income**.
- Packing counts as cost.
- **Research, not tax advice** (research 03).

### 1.8 Answers to R§8's open questions

| Question | Answer |
| --- | --- |
| Which 24K rate | **The association rate.** It's what Karachi buyers pay about 99% of the time. Fast markets get a stale-rate adjustment of up to Rs 5,000 per tola against us (D1–D3). It's read from two news sources and cross-checked (D12). |
| How often to check | D10: association-rate news feeds every 15 min, 13:00–18:00, until today's rate appears; world gold every minute; SBP from about 15:15 |
| Tax | 1.7 and research 03 |

### 1.9 How independent review changed the plan

Four review rounds, by 14 independent reviewer agents in total, produced about 135 findings. The last round found only 7, all fixed. Details are in [review/](review/2026-10-26-verification-and-critique.md). The biggest changes:

- **sarafa.pk dropped**: it's a formula, not a quote.
- **Fills at the association rate in force, as Karachi buyers pay it, adjusted against us by up to Rs 5,000 per tola when the rate is stale in a fast market** (your experience, D1–D2). Guards stop buys at prices the decision never saw, and **never block an exit**.
- **Real costs and real bar sizes**, with your Rs 2,000 rule as a shadow (D3, D4).
- **Your delay is modelled** (D6). **"Came true" and "proved itself" are defined**, with each check on the right track (D7).
- **Error checks catch typos but never block real lags or currency shocks** (D9).
- **Honest timelines**, from a simulation (research 06): a modest real edge takes about **1½–2 years** to be told apart from luck.
- **Lag study rebuilt.** Its required test is now R§4's own question ("does it predict?"); the trading test is optional (D15). **A driver study is added** for R§5.
- **Security:** a separate ledger service is the only writer; Claude runs locked down; there are off-box backups and a heartbeat that is itself watched.

---

## 2. Design overview

Exact rules: [DESIGN.md](DESIGN.md).

### 2.1 Clockwork plus judgement

| Layer | Does | Why |
| --- | --- | --- |
| **Clockwork:** plain Python services on the VPS | Collects every value with source and times; keeps the ledger; writes and hashes records; applies exit rules; follows every call; runs the after-sale watch; computes statistics; runs the dashboard, messages, alerts, backups and heartbeat | Exact numbers and fixed rules need code. It runs 24/7 without Max usage. |
| **Judgement:** Claude Code sessions, started when needed | Decides what to look at; weighs the case for and against; writes calls; reacts to sharp moves; sets and changes its own limits; proposes lessons | R§2 |

**Claude never types a price.** It asks the ledger to buy or sell. The ledger fills at the rate in force, checked right after the order, or refuses with the reason.

```
                ┌─────────────────────────── your VPS ────────────────────────────┐
 data feeds ──▶ │ collectors ─▶ ┌──────────────────────┐ ◀─ checks engine (exits)  │
                │               │ LEDGER SERVICE        │ ◀─ learning job           │
                │ watchdog ───▶ │ only writer of the DB │ ◀─ notifier (Telegram)    │
                │   │           │ hash chain · rules    │ ─▶ dashboard (read copy)  │
                │   │ trigger   └──────────▲───────────┘                           │
                │   ▼                      │ tool relay (no file access)           │
                │ orchestrator ─▶ Claude Code session (own locked unit, budgeted)  │
                │                  lead ─▶ analysts · bull/bear · risk reviewer     │
                └──────────────┬───────────────────────────────────────────────────┘
                               │ hourly backup · heartbeat · chain-head proof
                               ▼
                     GitHub backup repo + healthchecks.io (D28) ─▶ alerts to phone
```

### 2.2 Data

- Every value is stored with:
  - source;
  - the publisher's time;
  - when we fetched it;
  - **when it could first have been known**, so tests can't peek;
  - a fingerprint of the raw response;
  - a status (D9).
- Each market keeps its own calendar and time zone; US daylight saving ends 1 Nov 2026.
- With unusable data, no new decision is made, and the reason is shown (R§2). **Exits keep working.**

### 2.3 Mock account and fills

- **Fills:**
  - the association rate in force (D1), adjusted against us when stale (D2);
  - real costs (D3) and whole real bars (D4).
- **Start:** cash for one 2-tola bar (D5).
- **Marking:** at the buy-back rate.
- **Rules that can't be broken:** long-only spot (AAOIFI SS 57); never spend more cash than held.
- **Bars to beat:** holding 2 tola, and random timing.
- **Tax-ready fields** are kept per bar.

### 2.4 Records and proof (R§6)

- **Write once:** each call is written before its result can be known, with every R§6 field (DESIGN §3 lists them) plus:
  - planned or improvised;
  - machine-readable exit rules;
  - versions.

  **Each call's own confidence** means the probability that it comes true, and it's calibrated as R§6 asks.
- **Hash chain:** records are hash-chained and can't be edited. Later facts are appended.
- **Outside proof:** daily public timestamps, plus an off-box record of the chain (D28).

### 2.5 Calls, checks, after-sale watch, alerts

- **Daily scheduled review**, on Karachi market days, as soon as today's association rate is in, plus the SBP rate on SBP business days. If the rate hasn't appeared by 18:30, the review uses yesterday's rate (still the one in force), flagged. Saturdays use Friday's USD/PKR. It ends in:
  - **BUY or AVOID** when flat;
  - **KEEP or CANCEL** for a waiting buy;
  - **HOLD or EXIT** when holding;
  - "no decision (data)".

  It always includes a standard forecast: the chance that buying now pays off after about 2 weeks. Event-driven quick checks come on top (D8).
- **Stops and targets** are checked on every fresh price and still work if Claude is unavailable. Late or missed checks are recorded honestly.
- **After-sale watch:** about 2 weeks, measured against holding to plan and against normal noise.
- **Alerts:** drops of −10%, −20% and −30% from peak; "no decision: data"; system health.

### 2.6 Agent layer (R§2, a v1 to iterate on)

**Sessions start on:**
- the daily review;
- sharp moves in world gold;
- changes in the local rate while holding;
- alert levels the agent set itself;
- SBP or Fed decisions;
- the agent's own wake-ups;
- the weekly learning review.

One session runs at a time, within the usage budget (D22).

| Agent | Looks at |
| --- | --- |
| Lead | Goal, state, lessons, evidence. Decides and writes the call. |
| Chart analyst | World gold candlesticks and indicators; local daily candles from our quotes |
| Model analyst | Trend, volatility and seasonality models; the lag model once it has passed (D15) |
| Local-market analyst | Local rates and premium; USD/PKR interbank and open market; SBP; import rules |
| News analyst | International and Pakistani news, geopolitics, wars |
| Macro analyst | Dollar, Fed, inflation, real yields, central-bank buying, gold-fund flows |
| Mood analyst | Risk appetite, volatility, crypto |
| Bull and bear advocates | Argue each side from the same evidence (pattern adapted from TradingAgents, Apache-2.0) |
| Risk reviewer | Size, stop, cost hurdle, fixed rules |

- Every analyst runs at every daily review, so each builds a fair track record.
- **Until analysts have earned weight, which is likely 1–2 years (research 06)**, the lead decides from evidence (facts with sources) and its own for-and-against debate (D14).
- **Every session reads:** `GOAL.md` (approved suggestion 3), lessons, playbooks (approved suggestion 4) and the state. Since 30 Oct (research 10), open calls and the account are shown only after the agent has written a blind view ([ARCHITECTURE.md](ARCHITECTURE.md) §4.5).
- **Guardrails:**
  - no broker, exchange or wallet integration exists;
  - Claude runs locked down: no shell, no file edits, no open web in v1 (D21), outbound traffic only to Anthropic;
  - your own Claude Code on the VPS is untouched.

### 2.7 Learning (R§6)

| R§6 rule | How |
| --- | --- |
| No peeking | Statistics only use data stored, and calls closed, before each decision (the time gate, DESIGN §1.1) |
| Recent counts more | A result from 3 months ago counts half as much as today's |
| Start near zero | Estimates are pulled toward "no skill" and measured against a baseline, so gold simply rising isn't skill |
| Weight after about 30 results | 30 results **plus** a test at fixed check points that overlapping calls can't fool (D15) |
| Versioned changes, every variant counted | Yes. Playbook changes are tested live, side by side (D15, D16). |
| Lessons, with expiry | You approve each one until roadmap phase 5; from then adopted provisionally after the grader approves, vetoable for 3 days (D16). Scored against "no lesson". |
| Calibration | When it says 60%, it should be right about 6 times in 10 |

### 2.8 Lag study (R§4) and driver study (R§5)

- **Lag:**
  - gold and FX are measured separately, rises and falls separately;
  - the specification is fixed in writing before Season 1, in roadmap phase 2 ([ARCHITECTURE.md](ARCHITECTURE.md) §7), before any history is loaded;
  - the **required test is R§4's own question**: does the lag predict the next move of the association rate? It's tested with realistic, stale-adjusted fills (D2).

  A trading-value test is optional (D15).
- **Drivers:** event studies of how SBP and Fed decisions, CPI, war news, crypto, import rules, and wedding and Eid seasons moved the local rate and premium. The specification is also fixed in roadmap phase 2, and the descriptive part (by event type: the median move and how often it faded, session by session) runs from then on. It is the outside view for open cases (CONCEPT Idea 7), not a signal.

### 2.9 Dashboard and messages

- **The private phone page** shows everything R§6 lists:
  - net worth and its change (today, this month, since start), per season and cumulative, against the benchmarks;
  - holdings with the rate, its time, stop, target and date;
  - open calls with a countdown to the next check;
  - outcomes next to their no-skill baselines;
  - trades with costs;
  - agent and strategy performance with sample counts;
  - data and system health.
- **Telegram:** daily and weekly reports, alerts, vetoes and season start. Everything is labelled **"Paper test, not advice"** (D19).

### 2.10 Category 1 later

The core is asset-agnostic. Gold-specific parts are plug-ins.

---

## 3. Build phases and realistic timeline

Data collection goes live first, so history builds while the rest is built.

| Phase | Builds | Done when |
| --- | --- | --- |
| **0. Decisions** | Your answers; accounts only you can create. Nobody is contacted. | All answered |
| **1. Foundation** | Ledger service; data store with "available at" times; market calendars; collectors; clock checks; off-box backups and watched heartbeat; installer | 72 hours unattended on the VPS; a restore test passes; every row has a source and times |
| **2. Ledger and records** | Fills and guards, bars, costs, hash chain with proofs, exit rules, checks, AVOID and delay shadows, after-sale watch, benchmarks, alerts | Tests prove: no overspending; cost charged once per round trip; no stale buys; exits never blocked; tampering detected; replay gives identical results |
| **3. Agent layer** | Locked agent unit, tool relay, policies, usage governor, roster, `GOAL.md`, playbooks v1 | Red-team tests are blocked: real order, read secrets, edit the database, overspend, "use this price I'm telling you", injected web text |
| **4. Learning and studies** | Scoring, gates, calibration, variant log, lessons flow; lag and driver studies, specification fixed in writing (the descriptive event study and both specifications come earlier, in roadmap P2); the full simulator | Random agents admitted in ≤ 10% of simulated runs; **time-to-gate for skilled agents measured and shown to you**; peeking detected |
| **5. Dashboard and messages** | Phone page, Telegram | Checked on your phone |
| **6. Season 0** | 2 weeks end-to-end, **not counted**; measures feed coverage and fill behaviour | You start Season 1 |

**Memory** (research 10, accepted 30 Oct 2026). These items follow the roadmap phases in [ARCHITECTURE.md](ARCHITECTURE.md) §7, which take precedence over the table above:
- **Phase 1:** the time gate (nothing stored after a cycle's cutoff can be read); `stored_at` and blind or final views on Reports; a decision snapshot with every scored decision; the two-stage context and the blind lock; `memory` 1.1.0 and `get_prediction`; a separate store for replays; no session resumed across runs.
- **Phase 2:** `store_as_of` (past cutoffs only), `scoreboard` and `open_items`; journal fields on predictions (starting base rate, the reason for moving away from it, up to 3 signposts); lesson and invalidation records; the new lists and the pack's memory section.
- **Phase 3:** each specialist's carry-forward block and `last_run`; watch tests; surface and deep passes chosen by code, with blind audits (Idea 6). From here the orchestrator reads today's sources only through the specialist that owns them.
- **Phase 4:** the memory specialist (`memory_analyst`), with weekly post-mortems and an A/B test that keeps it only if it helps.
- **Phase 5:** lesson approval moves to the grader, with your 3-day veto (D16); the optional Learning reviewer; keep or retire the memory specialist.

**Open cases** (CONCEPT Idea 7, [research 11](research/11-idea7-cases.md), accepted 30 Oct 2026). These also follow the roadmap phases in [ARCHITECTURE.md](ARCHITECTURE.md) §7:
- **Phase 2:** the lag-model and event-study specifications (TOOLS B12, B13) written and hashed before Season 1 and before any history is loaded; the descriptive event study, run weekly by code; the trading-session unit; the association-rate gap on your dashboard, for you only.
- **Phase 3:** the specialist that owns an event's category opens a *case* on a deep pass: the price at open, 2–4 scenarios, and a window of 1–24 sessions fixed at open. It updates the case through its Reports; each change is a new record, never an edit. Code measures the move since open, closes cases at their deadline and scores the expected size. The orchestrator sees open cases only after its blind view, in a facts-only table, and can ask `remaining_move_after_costs`, which it builds in the workshop with your approval.
- **Phase 4:** the memory specialist reads cases at past cutoffs; range, timing and status scores.
- **Phase 5:** your `void` command (with Telegram commands); gated case lines may enter trust weights; replays include cases.

**Timeline, honestly** (research 06).
- There's one scheduled call each trading day, plus event-driven calls. But overlapping 2-week calls on one asset share one price path, so **a year holds only about 26 independent outcomes**.

| Milestone | Estimate |
| --- | --- |
| First results you can read | A few months, shown with wide uncertainty |
| A forecaster's real edge told apart from luck | Good edge: about **1 year**. Modest edge: **1½–2 years**. Weak edge: **3+ years**, or never. |
| Lag signal (predictive test) | **Weeks**, if years of association-rate history can be rebuilt from news archives and loaded only after the test is fixed in writing (D13); otherwise **8–15 months** of collected data |
| **"Proved itself" (D7)** | **Most likely 1½–3 years**, depending on how strong the real edge is |

These are optimistic estimates; real timelines will be somewhat longer. The pace comes from the 1–2 week swing length, not from the build. If there's no real edge, the system's job is to show that clearly too.

---

## 4. Decisions

Each decision gives **what exists now**, the **options** (and other possibilities where useful) and a **recommendation**, as R§1 requires.

### 4.0 Your answers (27 Oct 2026)

| # | Question | Your answer | Effect |
| --- | --- | --- | --- |
| 1 | City | **Karachi** | D1 looks for a Karachi price; the Islamabad dealer becomes a proxy at most |
| 2 | Max plan | **20x** | D22: more room for sessions |
| 3 | VPS | **Full operating system** (not shared, not a container) | Clock sync and the systemd isolation in DESIGN §7 work as designed |
| 4 | Always-on device | **None** | D28 must use cloud services |
| 5 | Repository | **You'll create a private GitHub repo** | D23 |
| 6 | Contacting people | **Nobody is contacted**: no drafts, no emails. Only online APIs and feeds are used. | No permission or export requests, so D11's strict rule (i) is impossible and D13 (c) is dropped. Every source must be one that offers machine-readable data and whose terms allow it. |

**Still open:**
- (a) the VPS provider, operating system and version, and the Claude Code version installed on it;
- (b) whether you also use the 20x account yourself, which sets the share in D22.

### A. What the paper test measures

**D1. Fill source** *(decided by you, 27 Oct)*
- **Prices are read with your tool `live_gold_rate()`** (v3, `src/prices/readlatestgoldprice.py`, unchanged). It reads three pages at once; robots.txt allows each one:

| Source | What it gives |
| --- | --- |
| livepriceofgold.com | International USD spot and tables |
| livepriceofgold.com | Spot converted to PKR |
| pakgold.net | Local **TT-bar and Rawa buy/sell** (Rawalpindi/Islamabad market) |

- **Paper fills:**
  - buy at the **TT-bar sell** price;
  - sell at the **TT-bar buy** price;
  - each at the moment of the order, stored with the tool's timestamps and freshness flags.
- First reading, 27 Oct 22:50 PKT: TT-bar Rs 420,956 / 422,156; world gold $4,061.16. The sell side is within Rs 20 of that day's association rate (Rs 422,136).
- Your earlier v2 tool (sarafa.pk Karachi) is kept in `src/prices/old/` and isn't used.

**D2. Fill timing** *(simplified 27 Oct)*
- A paper order fills at the **live TT-bar price from `live_gold_rate()` at that moment**: buys at the sell price, sells at the buy price. pakgold adjusts these during the day as world gold moves, so no separate stale-rate adjustment is modelled.
- **Guards:**
  - a buy is re-decided if the price rose more than 1% since the decision;
  - **exits are never blocked**;
  - if the tool reports the local price as stale or failed, no new buys happen, exits still go through, and you're told.

**D3. Cost model**
- *Now:* R§3 charges Rs 2,000 per round trip, taken at the sale. In Karachi practice, packing is about Rs 2,000 per bar bought, and there's normally no buy/sell spread (1.2).
- *Options:*
  - (a) **Rs 2,000 packing per bar bought**, plus D2's stale-rate adjustment. This is your R§3 rule made per-bar, which matters when buying several small bars.
  - (b) R§3 exactly: Rs 2,000 per round trip, whatever the number of bars.
  - (c) the Islamabad dealer's terms (Rs 2,500 per tola spread plus Rs 2,000–2,500 packing): much harsher.
- *Recommendation:* **(a) official.** Shown alongside:
  - (b) as a shadow;
  - stress views: (c), the Rs 5,000 cap doubled, and costs × 1.5.
- *You:* is packing about Rs 2,000 for every bar size?

**D4. Quantities**
- *Now:* packing is charged per bar, so several small bars cost more than one big one (1.2).
- *Options:*
  - (a) any fraction of a tola;
  - (b) real ARY bar sizes, sold whole.
- *Recommendation:* **(b)**. The ledger picks the split with the least packing.

**D5. Starting money and benchmark** (R§3: "2 tola to start")
- *Now:* one 2-tola bar costs 2 × the association rate plus packing: Rs 846,272 at 27 Oct's rate.
- *Options:*
  - (a) cash for one 2-tola bar all-in, at the first usable rate when Season 1 starts;
  - (b) cash of exactly 2 × the rate, which falls Rs 2,000 short of a 2-tola bar;
  - (c) start already holding a 2-tola bar.
- *Recommendation:* **(a)**. The benchmark buys that bar on day 1 and holds it. It resets each season, and results are shown per season and cumulatively.

**D6. Execution delay**
- *Now:* paper fills are instant. A strategy carried out by a person has delays.
- *Options:*
  - (a) ignore delay;
  - (b) also track every call as if executed 3 hours later and at 15:00 the next trading day;
  - (c) delays you choose.
- *Recommendation:* **(b)**. The next-day track is used for the money test in D7(c). This models a human-executed strategy's delay; it isn't an instruction to act.

**D7. What "came true" and "proved itself" mean** (R§1: success = predictions come true; no return target)
- *Now:* nothing defines either yet.
- **Came true** (official track, real costs):
  - BUY: target reached before the stop and deadline, after costs.
  - AVOID: buying then and selling at the call's horizon would not have made money after costs.
  - Both are shown next to their **no-skill baseline**. For example, an AVOID is right about 59% of the time by chance, because round trips are costly.
- **Proved itself.** Options:
  - (a) **Simple:** at least 30 calls, and the came-true rate beats its baseline (95% confidence).
  - (b) **Predictions only, strictly R§1** (official track, real costs). Over roughly 26+ independent 2-week windows:
    1. forecasts beat the no-skill baseline (95% confidence);
    2. well calibrated: when it says 60%, it's right about 6 in 10, with tolerance for small samples;
    3. BUY and AVOID came-true rates both beat their baselines (90% confidence).
  - (c) **Predictions and money:** (b), plus on the next-day delay track at 1.5× costs, the strategy did no worse than holding 2 tola, or than random timing, by more than a margin (default 2% of starting money a year, 90% confidence). **This adds a performance hurdle that R§1 doesn't have.**
- *Recommendation:* **(c)**. You'd buy real gold with real costs and delays, so true predictions that lose money after costs wouldn't help you. Choose (b) to keep strictly to R§1.
- *Timeline:* most likely **1½–3 years**, depending on the real edge (section 3).

**D8. Calls and outcomes**
- *Now:*
  - R§6 has BUY or AVOID, and six outcomes;
  - R§2 lets the agent hold, sell, wait or buy back, and leave a stale prediction.
- *Options:*
  - (a) **Every scheduled review must decide**, by account state:
    - BUY or AVOID when flat;
    - KEEP or CANCEL for a waiting limit buy;
    - HOLD or EXIT per position when holding (each recorded and scored against the alternative);
    - "no decision (data)" only when data is unusable.

    Outcomes: R§6's six, plus "early exit by judgement". Improvised buys need a short record. Contradictory calls are refused.
  - (b) As (a), plus an optional "no call". That lets it skip hard days, which inflates its scores.
- *Recommendation:* **(a)**.

### B. Data

**D9. Data rules**
- *Now:* R§1 says anything not confirmed is marked unverified. Several series have only one permitted source.
- *Options:*
  - (a) only values confirmed by two sources are usable, so the system would rarely act;
  - (b) single-source values are usable if they pass error checks, and are clearly labelled;
  - (c) a named source counts as confirmed.
- *Recommendation:* **(b)**:

| Rule | Detail |
| --- | --- |
| Sources of record | Fill rate: the association rate, from two news sources that must agree (D1, D12). World gold: gold-api.com, cross-checked daily against the currency-api snapshot and the association's quoted $/oz. USD/PKR: SBP, cross-checked against open.er-api.com. |
| Error checks | Catch typos and unit mix-ups. A value more than 10% from parity, or one that jumps more than 3% beyond parity's move, is set aside, **unless** an independent move explains it: another local source at a similar level, or a matching move in the dollar rate. Persistence across fetches only clears small jumps, never a big gap, because a unit error repeats. So **real lags, currency shocks (like the rupee's ~10% one-day fall in Jan 2023) and premium swings aren't blocked, but a wrong-unit price is.** Parity uses whichever of the interbank or open-market dollar rate is nearer. |
| Exits on doubtful data | Stops and time exits still execute, labelled. You're alerted if the fill price is doubtful for more than a day. |
| Freshness | **Association rate:** the latest announcement stays in force until the next one, as at the counter. When world gold moves meanwhile, D2's stale adjustment applies. **World gold:** 5 minutes while its market is open; Friday's close on Saturday. **USD/PKR:** the previous day until today's is posted. **Association:** today's, once announced. |
| Typed-in numbers | Never used |

**D10. Check timing** (R§8 open question 2)
- *Now:*
  - world gold refreshes every 30 s;
  - the association rate is announced once a day, roughly 13:00–17:00 (ARY News carried it at 14:25 on 26 Oct and 16:49 on 27 Oct);
  - the association rate is out about 13:00–14:00;
  - SBP posts about 15:15–16:10.
- *Options:*
  - (a) as below;
  - (b) lighter: news feeds every 30 min, world every 5 min;
  - (c) heavier: no benefit, and it risks bans.
- *Recommendation:* **(a)**:

| Series | When |
| --- | --- |
| World gold | Every 60 s |
| Association rate (fill price) | Every 15 min from 11:30 until today's rate is verified (latest 18:30), then 21:00 for revisions (Business Recorder and APP) |
| Islamabad dealer file (optional reference) | Every 30 min, 14:00–21:30 Mon–Sat |
| SBP USD/PKR | From 15:15, retrying until 18:00 |
| ECAP open-market rate | When posted |
| News | Every 15 min |
| Macro | Daily |
| **Daily review** | As soon as today's association rate is in, plus the SBP rate on SBP business days. If the rate hasn't appeared by 18:30, yesterday's rate is used, flagged. Saturdays use Friday's USD/PKR. |

**D11. Data sources to approve, and the rule for automated use**
- *The rule.* Two options:
  - (i) **Strict:** automated use only where the terms explicitly allow it, or with written permission. News feeds whose terms don't explicitly allow it, and the dealer reference, would be excluded.
  - (ii) **Practical:** automated use where the source *offers* a machine-readable feed (an API, RSS, published files, or a file its robots.txt explicitly allows) and its terms don't forbid personal use. Requests are gentle and nothing is republished.
  - *Recommendation:* **(ii)**. A source that objects is dropped at once.
  - Since nobody is contacted (4.0 #6), written permission can never be obtained. **Rule (i) would likely rule out the news feeds that carry the association rate**, so (ii) is the only workable rule.
- *Sources:*

| Source | Gives | Terms | Cost | Status |
| --- | --- | --- | --- | --- |
| gold-api.com | Live world gold | Commercial use permitted; at most about every 30 s (confirmed) | Free | Already approved |
| SBP M2M PDFs (archive from 2020) | Official USD/PKR | Disclaimer page blocked from here; public documents | Free | Already approved |
| SBP-posted ECAP PDFs | Open-market USD/PKR | As SBP | Free | New |
| Dealer rates file (Gold Silver Studio, Islamabad) | Optional reference: how dealers move during the day | robots.txt allows it; no terms found | Free | New, optional |
| currency-api (fawazahmed0, via jsDelivr) | Daily world gold and USD/PKR snapshots, for history | CC0 public domain (confirmed) | Free | New |
| ~~GLD archive~~ | — | **Its robots.txt disallows all automated access** (checked 27 Oct), so it's not used | — | Dropped |
| open.er-api.com | USD/PKR cross-check | Attribution; no redistribution (confirmed) | Free | New |
| FRED (CSV) | Dollar, rates, inflation, volatility | Personal use OK (confirmed) | Free | New |
| New York Fed API; Fed RSS and FOMC calendar | Fed decisions and rates | Public US government data | Free | New |
| Coinbase spot price | Bitcoin | Terms to read before use | Free | New |
| alternative.me | Crypto Fear & Greed | Attribution (confirmed) | Free | New |
| GDELT | News search, global | Free with citation (confirmed) | Free | New |
| **Business Recorder** RSS and article pages | **Association rate** (first on 42 of 52 days); Pakistani business news | robots.txt allows feeds and articles. Terms: "solely for your own non-commercial use" (confirmed twice). | Free | New |
| **APP** (WordPress REST API and feeds) | **Association rate** (71% of days) | robots.txt allows everything. No terms page; "All Rights Reserved". Weak but not forbidden. | Free | New |
| Pakistan Observer; Aaj English | Association rate (backups) | Pakistan Observer's terms allow "your very own, non-business use". Aaj: no terms, robots allows. | Free | New |
| ~~ARY News~~ | Association rate | **Not usable.** Its robots.txt header and terms forbid automated scraping and data mining without written permission (research 08). | — | Dropped |
| RSS: Dawn | Pakistani news | Feed offered for readers; terms to read before use | Free | New |
| SBP policy statements | SBP decisions | As SBP | Free | New |
| IMF official gold reserves (optional) | Central-bank buying | Terms to read before use | Free | New, optional |
| healthchecks.io (D28) | Outside heartbeat; Telegram alerts | Free Hobbyist plan: 20 checks, sign-up by email. Self-hostable code: healthchecks/healthchecks, BSD-3 (confirmed). | Free | New |
| GitHub Actions in a private backup repo (D28) | Pulls and restore-tests backups | Free plan: 2,000 minutes a month for private repos; about 300 needed (confirmed) | Free | New |

- *Dropped:* Frankfurter (a blend), sarafa.pk (a formula), World Gold Council (login required, no scraping), Swissquote (no terms), GLD archive (robots disallows), ARY News (forbids scraping).
- *Forbidden by their terms or blocked:* Yahoo, Kitco, Google News, gold.pk, goldpricez, hamariweb, Daily Pakistan (terms allow viewing only), Express Tribune, Investify, ProPakistani, PMEX (research 08).
- Live world gold has one source, with a daily cross-check.
- *Recommendation:* **approve.** "Terms to read" sources are used only after I've read their terms and they allow this use; I'll report any that don't.

**D12. Association-rate source** *(decided by you, 27 Oct)*
- Read with **your v2 tool** (`src/prices/association_rate.py`, sarafa.pk Karachi 24K), logged next to the live prices from `live_gold_rate()`.
- On 27 Oct it read **Rs 418,800**, both at 21:37 and 23:02. The rate published in the press that day was Rs 422,136. That gap is shown on the dashboard so you can watch it.

**D13. History**
- *Now:*

| History | Available |
| --- | --- |
| USD/PKR | SBP from 2020 (checked) |
| World gold | currency-api daily snapshots (public domain); the association's own quoted $/oz is in every article |
| Islamabad dealer (reference only) | Since Aug 2026, in its file |
| pakgold | Daily closes since 2019 (Rawa, a different product), with permission |
| gold.pk | From 2021, with permission |
| Association rate | Business Recorder and APP articles: 9 weeks gathered already (research 08). APP's REST API can search back further by date. |

- *Options:*
  - (a) collect from day 1 only;
  - (b) also use the Islamabad dealer file's built-in history, as a reference;
  - (e) **rebuild the daily association-rate history** from APP's REST API (robots-allowed, date-searchable) and Business Recorder articles, checked with the formula and the chain. Years of daily rates would let the lag study start at once. **ARY is excluded** (forbids scraping).
  - (c) ~~ask pakgold and gold.pk for an export~~: dropped, since nobody is contacted (4.0 #6);
  - (d) intraday world gold: collect it ourselves (free) or gold-api Premium ($10/month).
- *Recommendation:* **(a) + (b) + (e) if the terms allow, and collect intraday ourselves.** History is loaded only after the lag test is fixed in writing, so it stays unseen data.

### C. Learning

**D14. What the lead sees** (R§2 several angles; R§4 lag only after tests; R§6 weight after about 30 results)
- *Now:* an AI can't "un-read" a signal, so the R§4 and R§6 gates only hold if ungated signals are kept from it.
- *Options:*
  - (a) **Evidence always, opinions once earned.**
    - The lead always sees facts with sources: prices, news, macro, and analysts' observations such as "price broke its 20-day high".
    - Analysts' forecasts and directional views, and coded signals like the lag, stay hidden until they've earned weight. Meanwhile they're scored in the background.
    - The bull/bear debate and risk review are part of the lead's own judgement.
  - (b) **Everything visible**, with weights shown. The gates wouldn't really hold.
- *Recommendation:* **(a)**.
  - **In practice:** for probably 1–2 years (research 06), the lead decides from evidence and its own debate.
  - **One limit to accept:** the lead still sees prices, so it may notice a lag itself. Such calls are tagged and scored separately.

**D15. Learning rules and parameters** (all versioned; changeable later)
- *Now:* R§6 says recent results count more, estimates start near zero, weight comes after about 30 results, and every variant is counted.
- *Options:*
  - (a) **Simple:** 30 results, then weight by recent performance. Fast, but lucky streaks get through.
  - (b) **Recommended:** the table below.
  - (c) **Strict:** 30 *independent* 2-week windows (about 14 months) before even testing.

| Rule | Recommended setting | In plain words |
| --- | --- | --- |
| Earning weight | 30 results **and** a test built for overlapping calls, at fixed check points (6, 12, 18, 24 months, then every 6), with false discoveries ≤ 10%. Only pre-registered forecasts are tested, which keeps the test sharp. | "30 results, and evidence it isn't luck". Likely 1½–2 years for a modest edge. |
| After earning weight | Weight grows with evidence: about a fifth in the first year after gating, about half after about 4 years | A few good months don't hand over control |
| Recent counts more | 90-day half-life | A result from 3 months ago counts half |
| Calibration | A simple correction, with a finer one only after about 100 independent outcomes | Keeps "60%" meaning 60% |
| Error checks | ±10% from parity; 3% jump consistency; overridden by a second local source or a confirming re-fetch | Catches typos, never blocks real moves |
| Cross-source check | The two news sources disagree on the association rate → `unverified` until they agree. The Islamabad dealer reference moving more than 2% away from its usual gap → an alert. | A heads-up, not a block |
| Stale-rate adjustment (D2) | Starts when world gold (in PKR per tola) has moved more than 0.5% (about Rs 2,000) since the rate was announced. Capped at Rs 5,000 per tola (your estimate). Stress view at Rs 10,000. | Fast markets cost up to Rs 5,000 per tola, as you described |
| Fill guards | Buys: 1% price rise, 2-hour decision age. Exits: none. | No buys at prices the decision never saw |
| Delay tracks | +3 hours (or 1 hour after the next opening); next day 15:00 | Your realistic delay |
| Sharp-move triggers | World gold ±1% in 2 hours; the agent adds its own levels | When Claude is woken |
| Clock and wake-ups | New buys refused if the clock is off by > 2 s (exits still fill, flagged); wake-ups expire after 30 min | Safety margins |
| Playbook changes | Old and new run side by side on the same reviews. One check at 12 weeks; adopted only if ≥ 95% likely better, otherwise rejected. | About a 5% chance of adopting a useless change. Only big improvements show up in 12 weeks. |

**Lag and driver signals** (R§4, R§5):
- **Required, as R§4 asks:** out of sample, does the signal predict the direction and size of the next local move better than "no change" and parity alone? At least 30 events, stable in two periods, corrected for variants tried. Tested on the association rate with D2's stale-adjusted fills.
- **Optional:** a trading-value test. Idea 1 must beat random entries at 1.5× costs. Idea 2 (exit early) must save more than random exits, net of the cost of buying back. **This adds a hurdle beyond R§4.**
- "Rises and falls behave differently" is *reported*, not required.

- *Recommendation:* **(b)**, with the predictive test required and the trading-value test **on** (your call).

**D16. Who approves lessons and playbook changes**
- *Now:*
  - R§6: lessons are read before every run and expire when contradicted.
  - R§9 #4: learning can edit playbooks.
  - Approved suggestion 5: the proposer never grades, changes must work on unseen data, one change at a time.
- *Options for lessons:*
  - (i) **provisional:** adopted after the grader approves, scored forward against "no lesson", and expire automatically if unsupported;
  - (ii) wait for a short side-by-side test first, which is slower;
  - (iii) adopt on the grader's word alone, an exception to suggestion 5.
- *Options for oversight:*
  - (a) the grader alone;
  - (b) the grader plus your approval;
  - (c) the grader approves, and you can veto within 3 days by Telegram.
- *Recommendation:*
  - lessons **(i)**, applied to both sides during any playbook test so only one thing differs;
  - oversight **(c)**, for lessons and playbooks.
- *Your answer for lessons (30 Oct 2026, research 10 question 4):* **you approve each lesson yourself until phase 5 of the roadmap** ([ARCHITECTURE.md](ARCHITECTURE.md) §7). **From phase 5, (c):** the grader approves and you can veto within 3 days. Oversight of playbook changes is still open.

**D17. Blown-account rule** (approved suggestion 11)
- *Now:* the threshold and the choice aren't set. What the account could still buy at each threshold:

| Loss from the season start | Largest single bar affordable | Its normal round-trip cost (Rs 2,000 packing) |
| --- | --- | --- |
| −50% | 10 g | 0.55% |
| −60% to −70% | ½ tola | 0.94% |
| −75% | 5 g | 1.09% |
| −80% | 1 g | 5.2% |

- *Options:*
  - threshold: −50%, −60% or −70%;
  - then: (i) a new season at 2 tola with history kept, or (ii) continue with what's left.
- *Recommendation:* **−50%, then a new season.** It keeps position sizes and costs comparable (figures at 27 Oct's rate).

**D18. Season 0**
- *Now:* nothing has run yet. Feeds, fills and messages need a trial before results count.
- *Options:*
  - (a) 2 weeks, recorded but not counted;
  - (b) 4 weeks;
  - (c) none.
- *Recommendation:* **(a)**, extended if problems show. You start Season 1 with a Telegram command.

### D. Presentation

**D19. Labels and tax**
- *Now:* R§1 says research, not advice. The Usage Policy treats personalised buy/sell recommendations as high-risk. Research 03 offered an illustrative tax line.
- *Options:*
  - Labels: (a) every message and view says **"Paper test, not advice"**, and calls are phrased as records; (b) no labels.
  - Tax: (a) record the facts, plus a yearly summary for an adviser; (b) also show an illustrative estimate.
- *Recommendation:* **labels (a), tax (a).**

### E. Build and run

**D20. Runtime shape**
- *Now:* R§2 decided "Claude Code on your Max plan, running 24/7 on your VPS". Max limits assume ordinary use.
- *Options:*
  - (a) the system runs 24/7 and starts Claude sessions when judgement is needed;
  - (b) one continuous Claude session: likely to hit limits, and a grey zone;
  - (c) an API key, which you excluded.
- *Recommendation:* **(a)**. One small departure from R§2's "not one fixed workflow": the daily review always runs every analyst, for fair scoring. Everything else is the lead's own choice.

**D21. Claude's tools**
- *Now:* Claude Code can use a shell and the open web. Both are risky unattended, and web search can't be limited to approved sites.
- *Options:*
  - (a) project tools only: no shell, no open web; news comes via the collectors, including news search;
  - (b) (a) plus web pages from approved sites;
  - (c) (a) plus a sandboxed Python shell.
- *Recommendation:* **(a) for v1**, revisited after Season 1 starts.

**D22. Usage and models**
- *Now:* the Max limits are shared with your own use and not published as numbers.
- *Options:* the system's share of the weekly limit: (a) 50%, (b) 70%, or (c) another figure.
- *Recommendation:*
  - **(a) 50%** if you use Claude a lot yourself, otherwise **(b) 70%**, with a reserve for checks on open positions;
  - the strongest model for the lead and grader, a smaller one for analysts and quick checks;
  - about 8–12 sessions on a normal day, hard cap 20, and more while a playbook test runs;
  - pay-as-you-go extra usage **off**;
  - when a model is retired, the new one runs in parallel for 4 weeks first, and scores are kept separate per model.

**D23. Code home and install**
- *Now:* no repository yet.
- *Options:*
  - (a) one private repo for both categories (`paper-trading`);
  - (b) one repo per category.
- *Either way:*
  - I build here and push;
  - you review tagged releases;
  - a reviewed installer that **you** run installs it read-only on the VPS;
  - no SSH access or passwords for me.
- *Recommendation:* **(a)**.

**D24. Language, packages and dashboard framework**
- *Now:* nothing installed.
- *Packages:* Python ≥ 3.11 and SQLite. All free:

| Package | Repository | Licence |
| --- | --- | --- |
| numpy, pandas, scipy | numpy/numpy, pandas-dev/pandas, scipy/scipy | BSD-3 |
| statsmodels | statsmodels/statsmodels | BSD-3 |
| arch | bashtage/arch | NCSA |
| scikit-learn | scikit-learn/scikit-learn | BSD-3 |
| TA-Lib | TA-Lib/ta-lib-python | BSD-2 |
| httpx | encode/httpx | BSD-3 |
| pydantic | pydantic/pydantic | MIT |
| mcp | modelcontextprotocol/python-sdk | MIT |
| feedparser | kurtmckee/feedparser | BSD-2 |
| pdfplumber | jsvine/pdfplumber | MIT |
| opentimestamps-client | opentimestamps/opentimestamps-client | LGPL-3.0+ |
| pip-tools | jazzband/pip-tools | BSD-3 |
| age (backup encryption) | FiloSottile/age | BSD-3 |
| Tailscale GitHub Action (backup job only) | tailscale/github-action | BSD-3 |
| zstandard (only if Python < 3.14) | indygreg/python-zstandard | BSD-3 |

  **The full hash-locked list, including every indirect package, comes to you before anything is installed.**
- *Dashboard:*
  - (a) FastAPI + htmx + uPlot: light and fast on a phone;
  - (b) Streamlit (Apache-2.0): quickest to build, heavier;
  - (c) NiceGUI (MIT).
- *Recommendation:* **approve the packages; dashboard (a).**

**D25. Dashboard access**
- *Now:* the dashboard must be private.
- *Options:*
  - (a) Tailscale, a free private-network app for personal use. Only your devices reach the VPS, and the VPS can't reach them.
  - (b) Cloudflare Tunnel, which needs a domain.
  - (c) a public password page.
- *Recommendation:* **(a)**.
- *You:* create the account and install it on your phone and the VPS.

**D26. Messages**
- *Now:* R§6 wants daily and weekly messages; suggestion 10 wants drop alerts on your phone.
- *Options:*
  - (a) Telegram bot (free);
  - (b) ntfy (free);
  - (c) Pushover ($4.99 one-time);
  - (d) email.
- *Recommendation:* **(a)**:
  - your chat only;
  - commands: `status`, `pause`, `resume`, `veto <change>` and `start season`;
  - it never accepts prices.
- *You:* create it with @BotFather.

**D27. Non-financial credentials**
- *Now:* R§1 says passwords, CNIC, account numbers and live API keys are never asked for or stored. The system still needs these. **You create every one, I never see them, and none can move money.**

| Where it's kept | Credential | What it's for |
| --- | --- | --- |
| VPS (root-only, one service each) | The Claude Code token | Your Max login |
| | Telegram bot token | Messages |
| | Read-only GitHub deploy key | Downloading releases |
| | Tailscale node key | Joining your private network |
| | healthchecks.io ping addresses | "I'm alive" pings |
| | The backup encryption **public** key | Encrypting backups. It can't decrypt anything. |
| GitHub secrets of the private backup repo | A Tailscale OAuth client | Lets the backup job join your private network for a few minutes |
| | An SSH key that can only run one command: "send the latest backup" | Pulling the backup from the VPS |
| | The backup decryption key | Restore tests |
| | Telegram bot token and your chat ID | Alerts from GitHub |
| Optional | A FRED key | Not needed if the free CSV is used |

- *Options:*
  - (a) as listed;
  - (b) the same, plus Backblaze B2 keys if you later add a second backup copy (D28).
- *Recommendation:* **(a)**. Honest limit: Claude Code necessarily holds its own token, so its unit can't read system files and can only reach Anthropic.
- *Your answer:* confirm this reading of R§1.

**D28. Off-box backups, heartbeat and proof** *(revised: no always-on device)*
- *Now:* everything would sit on one VPS, and a VPS can't vouch for itself. You have no home device, so this has to use online services. Researched 27 Oct (research 07).
- *Options:*
  - (a) **GitHub pulls the backups, and healthchecks.io watches both sides.**
    - **Backups:** every 3 hours, a scheduled job in a separate private GitHub repo joins your Tailscale network for a few minutes. It fetches the latest encrypted backup over a key that can only run "send the latest backup", and stores it as an immutable release. **The VPS holds no GitHub write access, so a hacked VPS can't delete backups.** No public port is opened.
    - **Restore check:** a daily job decrypts the newest backup, checks it restores, checks the chain of records, and messages you on Telegram if anything is wrong.
    - **Heartbeat:** healthchecks.io (free plan, 20 checks; sign-up is by email). The VPS pings it every 15 minutes and after each backup, and the GitHub jobs ping it too. If any side goes quiet, it alerts you on Telegram.
    - **Cost:** $0. About 300 of GitHub's free 2,000 monthly minutes. One new account (healthchecks.io).
    - **Weak point:** your GitHub account itself, so use strong two-factor login.
  - (b) **(a) plus a second copy at Backblaze B2** with Object Lock, so even the B2 account can't delete backups for a set period:
    - one more account;
    - $0 under 10 GB (then $6.95 per TB a month);
    - protects against losing the GitHub account too.
  - (c) push backups to cloud storage with keys that can't delete, without GitHub pulls. Needs B2 and healthchecks.io.
  - (d) the VPS only: not recommended.
- *Recommendation:* **(a)**. Add (b) later if you want a second copy. Either way, free OpenTimestamps proofs are added.
- *You:*
  - create the healthchecks.io account;
  - turn on two-factor login for GitHub.

### Summary

| # | Decision | Recommendation | Your answer |
| --- | --- | --- | --- |
| D1 | Fill source | **Your `live_gold_rate()` v3**: buy at TT-bar sell, sell at TT-bar buy | ✅ decided |
| D2 | Fill timing | Live TT-bar price at order time; exits never blocked | |
| D3 | Cost model | Rs 2,000 packing per bar + stale adjustment; harsher views shown | |
| D4 | Quantities | Real bar sizes, least packing | |
| D5 | Start | Cash for one 2-tola bar all-in (Rs 846,272 at 27 Oct's rate); benchmark holds it | |
| D6 | Your delay | +3 h and next-day tracks; next-day used in D7(c) | |
| D7 | Came true / proved | (c) predictions and money; likely 1½–3 years | |
| D8 | Calls | Decide every review by account state; no "no call" | |
| D9 | Data rules | Single-source if checked; typos caught, real moves never blocked; exits always work | |
| D10 | Check timing | As in the table; review when data are in, by 16:30 | |
| D11 | Sources and rule | Rule (ii); approve list | |
| D12 | Association rate | Your v2 tool (sarafa.pk Karachi); gap to the press figure logged | ✅ decided |
| D13 | History | Collect + dealer reference history + rebuild association history from news archives (if terms allow) | |
| D14 | What the lead sees | Evidence always, opinions once earned | |
| D15 | Learning rules | (b); predictive lag test required, trading test on | |
| D16 | Approvals | Provisional lessons; grader + your 3-day veto | Lessons ✅ 30 Oct: you approve each until roadmap phase 5, then grader + your 3-day veto. Playbooks open. |
| D17 | Blown account | −50% → new season | |
| D18 | Season 0 | 2 weeks, not counted | |
| D19 | Labels and tax | "Paper test, not advice"; tax facts only | |
| D20 | Runtime | Event-triggered sessions | |
| D21 | Claude's tools | Project tools only in v1 | |
| D22 | Usage | 50% or 70% share; model split; extra usage off | |
| D23 | Code home | One private repo; you review and install | |
| D24 | Packages and dashboard | Approve list; FastAPI + htmx | |
| D25 | Access | Tailscale | |
| D26 | Messages | Telegram, your chat only. **Replaced on 31 Oct 2026 by email through Gmail to your own inbox** (the notifier; see PHASE1 "Notifier"; WhatsApp possibly later); the other Telegram mentions in this plan are history | |
| D27 | Credentials | You create them; none can move money | |
| D28 | Off-box | GitHub pulls encrypted backups via Tailscale + healthchecks.io heartbeat; $0, one new account | |

---

## 5. Risks

| Risk | Mitigation |
| --- | --- |
| The association rate isn't published (holiday, suspension), or a news source changes | Two sources, so one can fail. With no announcement, yesterday's rate stays in force, flagged, with the stale adjustment. |
| The ±Rs 5,000 stale rule is only an estimate | Your figure is the starting value. Stress views double it, and the plain rule (no adjustment) is shown alongside (D2, D3). |
| Local sources are small operators; association announcements have been suspended before | Missing data recorded, never filled in; no new decisions on unusable data, while exits keep working; source switches only when flat |
| Paper kinder than reality | Real costs; rate in force with a next-change shadow; buy guards; delay tracks; stress views |
| Luck mistaken for skill | Baselines, overlap-aware tests at fixed check points, every variant counted, forward-only testing of judgement |
| **Slow evidence** | Likely 1½–3 years to "proved itself" (research 06). The system says plainly if no edge appears. |
| Max-plan limits or terms change | The clockwork never depends on Claude; usage governor; pinned version |
| Prompt injection via news | No open web; collected news only; lessons need approval (yours until roadmap phase 5, then a grader's with your 3-day veto); text sanitised |
| VPS compromise or failure | Single-writer ledger; per-service users; no public ports; off-box backups, proof and a watched heartbeat |
| Tax treatment unclear | Facts recorded per bar; adviser questions in research 03 |

---

## 6. Where each requirement is covered

| Requirement | Covered in |
| --- | --- |
| R§1 Paper only; prices only from feeds (exceptions flagged: D2's stale adjustment, D9); ask first; reuse with a yes; research, not advice | 2.1, 2.6, D9, D11, D19, D24, D27 |
| R§2 Judgement; several angles; proactive; own limits; exact numbers; learns | 2.5, 2.6, D2, D8, D14, D20; DESIGN §2, §7 |
| R§3 Physical 24K per tola; Shariah spot-only; cost; fills; 2 tola | 2.3; D1–D5; DESIGN §2 |
| R§4 Lag | 2.8; D14, D15; DESIGN §6 |
| R§5 What moves gold | 2.8; D11; DESIGN §6.4 |
| R§6 Records (every field: DESIGN §3), account, checks, after-sale watch, learning, lessons, calibration, follow every call, dashboard, messages | 2.4, 2.5, 2.7, 2.9; D7, D8, D15, D16; DESIGN §2–5 |
| R§7 Data | 2.2; D9–D13 |
| R§8 Open questions | 1.8 |
| R§9 Approved suggestions 1–11 | 1: 2.4 · 2: 2.4 · 3–4: 2.6 · 5: 2.7, D15, D16 · 6: 1.4, D11 · 7: 2.3, D5 · 8: 2.5 · 9: 1.3, D11 · 10: 2.5 · 11: D17 |

---

## 7. Glossary

| Term | Meaning |
| --- | --- |
| **Parity** | What a tola "should" cost from the world price: world $/oz × USD/PKR × 0.375 |
| **Premium** | Local rate minus parity |
| **Lag** | The local rate catching up with a world move late or only partly (R§4) |
| **Rate in force** | The price a counter customer pays right now. In Karachi, normally the latest association rate. |
| **Stale-rate adjustment** | When world gold has moved a lot since the association rate was announced, jewellers deviate from it. The paper test charges this against us, up to Rs 5,000 per tola. |
| **Ask / bid** | The price you buy at and the price you sell at. In Karachi both are normally the association rate. |
| **Spread** | Ask minus bid: a cost of every round trip |
| **Packing** | ARY's per-bar charge, paid when buying and not refunded |
| **Round trip** | A buy followed by a sell |
| **Shadow** | A parallel paper calculation under different assumptions, shown for comparison |
| **Baseline / no-skill** | How often a call would come true by chance; skill is beating it |
| **Brier skill** | How much better a forecaster's probabilities are than the no-skill baseline: 0 = no better; 0.06 = modestly better |
| **Calibration** | Whether "60% confident" calls come true about 60% of the time |
| **Gate / earning weight** | The point at which an agent's or signal's forecasts may influence decisions |
| **Independent windows** | Non-overlapping 2-week periods. Overlapping calls on one asset aren't separate evidence. |
| **Hash chain** | Each record includes a fingerprint of the previous one, so changing any old record is detectable |
| **Chain head** | The fingerprint of the latest record. Publishing it proves the history up to that point. |
| **OpenTimestamps** | A free public service that proves a fingerprint existed at a given time |
| **Ledger service** | The one program allowed to write the records |
| **MCP / tool relay** | How Claude Code calls project tools. Here a thin relay forwards requests to the ledger service. |
| **Tailscale** | A free private-network app: your phone and the VPS can see each other; the internet can't |
| **Deploy key / node key** | Read-only key for the VPS to download releases / key for a device to join your Tailscale network |
| **Season** | One run of the mock account from its starting cash. Season 0 is a trial that isn't counted. |
| **Time gate** | The rule that a run can read only what our store held at its cutoff, so no call or replay sees the future |
| **Blind view** | On a follow-up, the agent's fresh view written before it may see its own earlier call, so it isn't anchored by it |
| **Decision snapshot** | A record, stored with every scored decision, of exactly what the agent saw when it made it. Not the same as a database snapshot or a backup. |
