# Design details

Version 0.4 · Oct 26, 2026 (30 Oct 2026: §1.1, §3 and §5 follow [research 10](research/10-idea8-memory.md), accepted 30 Oct; §4, §5, §6.2 and §6.4 follow [research 11](research/11-idea7-cases.md), accepted 30 Oct) · Companion to [PLAN.md](PLAN.md), which has the summary and the decisions. This file holds the exact rules.

Values marked *(D#)* depend on that decision in the plan; the defaults shown are the recommendations. Every parameter lives in one versioned config file, and every change to it is logged as a variant (§5). Words like *session* mean a **trading session of the fill series**: one dealer counter day, Mon–Sat, excluding holidays.

---

## 1. Data store

### 1.1 One row per value (bitemporal)

| Field | Meaning |
| --- | --- |
| `name`, `side` | The series (a metric name from `contracts/registry/metrics.json`, which also fixes the instrument) and its side. For example `gold.pk.rwp.tt_bar.tola_24k` with side `sell` (the dealer's selling rate) or `buy` (its buy-back rate); `gold.pk.khi.association.tola_24k` (`level`); `gold.world.spot.usd_oz` (`spot`); `fx.usdpkr.open_market`. Instruments are never pooled: Rawa, bar and association rates are different series. (An earlier draft called these `series`, `side`, `instrument`; the stored names are `name` and `side`.) |
| `value`, `unit` | Exact decimal |
| `source_id` | Approved source ID |
| `source_ts` | When the publisher says the value was posted or valid |
| `fetched_at` | When we received it |
| `stored_at` | When our store wrote the row. The time gate (below) reads this. For live data it is about `fetched_at`; for a backfill it is the load time, which can be years after `available_at`. |
| `available_at` | When the value could first have been known. Live data: `fetched_at`. Backfill: the documented publish time. Examples: SBP M2M for day *d* → *d* 16:10 PKT; GLD for *d* → *d+1* 02:00 UTC; FRED → the ALFRED vintage date; dealer history → its `updatedAt`; association → the first article's time. |
| `raw_sha256`, `raw_path` | The raw response, compressed and stored on disk under its hash |
| `status` | `verified` · `single-source` · `unverified` · `user-supplied` *(D9)* |
| `flags` | Feature flags (`parity_gap`, `previous_day`, `market_closed`, `stale_adjusted`) and fault flags (`suspect_value`, `suspect_basis`, `indicative`, `late`). **`indicative` rows never count as today's posting, never set the rate in force and never trigger fills or stops.** They're detected from the source's own entry type and posting time; for example, the dealer's site treats posts between 11:00 and 14:00 PKT as indicative. |

**Collector rules.**
- A response is accepted only if its content type and file signature match what's expected; for example, a PDF must start with `%PDF`. This matters because SBP answers a missing file with an HTML page and status 200.
- Unchanged feeds are skipped using ETag and If-Modified-Since.

**Every read is "as of" a time T** (the time gate, [SCHEMA.md](SCHEMA.md) §16.2):
- every tool, replay and learning query reads a record only if it was **stored** by T: a live record with `stored_at ≤ T`, or a record from the same run with `as_of ≤ T`;
- replay, test and backfill records live in a separate database file, so they never feed a live run;
- only studies labelled `backfill` may filter on `available_at ≤ T` (the publish time), and they never count as track record;
- indicators use only bars that closed before T;
- market-condition tags are frozen into the record when it's written.

### 1.2 Status: gross-error checks only; parity is never a gate *(D9)*

Status is about whether a number is **wrong**, not whether it's **surprising**. A local rate that hasn't caught up with the world price is exactly what R§4 wants to study, so it must stay usable.

| Check | Rule | Effect |
| --- | --- | --- |
| Wide bound | Local value outside reference parity × (1 ± 10%). Catches unit mix-ups, such as a per-10 g price read as per-tola (−14%), and typos. | `suspect_value` → `unverified`, unless overridden (below) |
| Change consistency | When a local value *changes*, \|Δlocal − Δreference parity\| > 3%, both measured since the series' **last usable value**. Catches typos. A local rate catching up with parity passes. | `suspect_value` → `unverified`, unless overridden |
| **Overrides** | *Wide-bound failures* are restored only when an **independent move explains the gap**: another approved local source (for example the association rate) sits at a similar level or moved the same way within its usual basis, or open-market (ECAP) or same-day FX moved enough to account for it. *Change-consistency failures still inside the ±10% band* are also restored if the value **persists across two fetches at least 30 minutes apart**. **Persistence alone never restores a wide-bound failure**, because a unit or parser error repeats on every fetch. | Status restored only for real moves. This covers FX shocks, such as the PKR's ~10% one-day fall in January 2023, and premium regimes such as 2022–23, when local gold sat far above interbank parity. A −14% per-10 g misread stays blocked. |
| Cross-source | The news sources disagree on the association rate | `unverified` until they agree, or one is confirmed by a re-fetch, with an alert. (The Islamabad reference drifting more than 2% from its usual gap only raises an alert.) |
| Parity gap | Local − parity × (1 + rolling premium) | `parity_gap` stored as a **feature only** |
| **Association formula** (association rate only) | rate − 100 × quoted $/oz must equal the current offset (22,536 since at least 24 Aug 2026); yesterday's rate + stated change = today; 10 g = floor(tola × 10/11.664) | A failure on one source → that source is `suspect_value`. The **same** failure on two agreeing sources → `formula_rebased` alert to you; the value is held as `single-source` until you've seen it. |

**Reference parity** for these checks is whichever is nearer the local value: interbank parity or open-market (ECAP) parity. Same-day FX is used once posted. All thresholds are in D15.

**Status values**
- `verified`: two independent approved sources agree within tolerance.
- `single-source`: one source, fresh, passes the gross-error checks. **Usable for decisions and fills** (D9), and always shown as single-source.
- `unverified`: failed a gross-error check with no override, or not fresh. **No new entries**; the reason is shown.
  - HOLD and EXIT decisions remain allowed, so an overnight session can still decide to exit. The exit queues for the next fresh fetch (§2.1).
  - A counter that's simply closed isn't a fault: the value is `market_closed`, not `unverified`.
  - **Exits keep working.** Pre-registered stops and time exits may fill on a flagged single-source value, labelled `flagged_fill`, rather than freeze.
  - If the fill series stays unverified for more than one session, you're alerted.
- `user-supplied`: anything a person typed. Never used for fills or signals.

All flagged rows stay in research datasets with their flags.

### 1.3 Market calendars and freshness *(D9, D15)*

- Each series has sessions in its own time zone:
  - COMEX gold and US data: `America/New_York`;
  - LBMA: `Europe/London`;
  - local rates: `Asia/Karachi`.

  US daylight saving ends **1 Nov 2026**. After that, FOMC (14:00 ET) moves to 00:00 PKT and US CPI (08:30 ET) to 18:30 PKT.
- Pakistan holidays come from a maintained list plus gaps observed in quotes. Moon-sighting holidays are announced the night before.

| Series | Fresh means | Otherwise |
| --- | --- | --- |
| **Association rate (fill series)** | The latest announcement stays **in force** until the next one, as at the counter. Read from two or more news sources (D12); `verified` when they agree. Polled every 15 min from 11:30 until today's rate is verified (latest 18:30), then at 21:00 for revisions. | No announcement today: yesterday's rate stays in force, flagged `previous_day`. D2's stale adjustment covers world moves since then. |
| Islamabad dealer (optional reference) | Fetched within 35 min while its counter is open; indicative posts ignored | Reference only, never fills |
| World gold | Market open: no older than 5 min. Market closed: the last close, flagged `market_closed`, is usable. | Stale → no decisions needing it |
| USD/PKR (SBP M2M) | Today's file once posted (about 15:15–16:10 PKT) | Before then, the previous business day's value is usable, flagged `previous_day`. There's no intraday FX source, so **no intraday FX trigger**. |
| Macro | The latest release per its schedule | — |

**Market hours (D2).** Paper fills happen only during Karachi market hours. The default is Mon–Sat, 11:00–21:00 PKT; your figures will replace it.

**Daily review timing.**
- The scheduled full review starts when **today's association rate is in** and, **on SBP business days**, today's SBP file. On Saturdays and bank holidays it uses the previous business day's FX, flagged `previous_day`.
- If the association rate hasn't appeared by 18:30, the review runs with yesterday's rate in force, flagged. If the SBP file is late, the previous day's FX is used, flagged.
- "No decision (data)" is recorded only when world gold or the association rate is `unverified`, for example when the news sources disagree.

**Clock.** chrony, with the offset monitored and cross-checked against HTTPS `Date` headers. If the offset exceeds 2 s, **entries** are refused and an alert is sent. **Exits still fill** at the first fresh fetch, flagged `clock_suspect`, with the time taken from the source and the HTTPS `Date` header. Source timestamps in the future are rejected.

### 1.4 Storage

- Raw bodies are compressed (zstd) and content-addressed on disk. Unchanged feeds are skipped using ETag and If-Modified-Since.
- Raw news is kept 90 days on the VPS and longer in backups.
- Data lives on its own filesystem or quota. journald is capped (`SystemMaxUse`).

---

## 2. Fills and the ledger

### 2.1 Fill timing and the stale-rate adjustment *(D2)*

**Rate in force.** The latest association rate. Before today's announcement, that's yesterday's rate, which is what a Karachi counter uses (your experience, PLAN 1.1).

**Stale-rate adjustment (only ever against us).**
- Let **Δ** = **100 × (live world $/oz − the $/oz behind the rate in force)**, in PKR per tola. This uses the association's own formula, rate = 100 × $/oz + offset, which held on 52 of 52 days (research 08). The $/oz behind the rate is the figure quoted with it, or (rate − offset) / 100.
- If |Δ| is below the threshold **T** (default 0.5% of the rate, about Rs 2,000), there's **no adjustment**. This is the "99% of the time" case.
- **Buy**, when the world has risen by Δ ≥ T: price = rate + min(Δ, **cap**).
- **Sell**, when the world has fallen by −Δ ≥ T: price = rate − min(−Δ, **cap**).
- The cap is **Rs 5,000 per tola**, your estimate. T and the cap are in D15, versioned.
- It's never applied in our favour, because the system can't know when you'd get lucky.
- Adjusted fills are flagged `stale_adjusted`. They're **modelled prices built from feed values**, an explicit, labelled exception to "prices only from feeds" (R§1).

**Shadows:**
- (b) the plain rate in force, with no adjustment: your R§3 rule;
- (c) a fill at the next announcement, the most cautious.

A strategy that only works without the adjustment is flagged.

**Order types**

| Order | Rule |
| --- | --- |
| **Market buy during market hours** | At order time, the collector re-fetches world gold (for Δ) and checks for a new announcement. It then fills at the adjusted rate in force, guarded: refused (and the agent re-decides) if that price **rose** more than 1% since the decision's observation (`based_on_observation_id`), or the decision is more than 2 hours old. A lower price never blocks a buy. |
| **Limit buy** (entry condition) | Fills at the first adjusted rate in force that satisfies the entry limit within the call's validity, in hours or sessions (R§6). There's no age limit. If validity expires, the outcome is **not filled**. |
| **Exit** (sell, stop, target, time exit) | **Never blocked by a guard.** It fills at the adjusted rate in force at the next fresh check. |
| **Decided outside market hours** | Exits queue and fill at opening. Buys become a **re-decision wake-up** at opening, never filled on a stale decision. |

### 2.2 Prices and costs *(D1, D3)*

- **Buy** = adjusted rate in force + **packing per bar** (default Rs 2,000, D3). Packing isn't refunded.
- **Sell** = adjusted rate in force.
- **Shadow and stress views:**
  - (i) R§3 exactly: Rs 2,000 per round trip, no adjustment;
  - (ii) the Islamabad dealer's terms: a Rs 2,500 per tola spread plus Rs 2,000–2,500 packing per bar;
  - (iii) the cap doubled, to Rs 10,000 per tola;
  - (iv) total costs × 1.5.
- **The Islamabad dealer file is a reference only.** It shows how dealers move during the day relative to the association rate, which can help re-estimate T and the cap later.

### 2.3 Bars *(D4)*

- The ledger picks the bar combination with the least packing for a target weight.
- Each bar is tracked individually and sold whole.
- Starting cash covers exactly one 2-tola bar, all-in (D5). Two 1-tola bars would cost Rs 2,000 more in packing.

### 2.4 Calls by account state *(D8)*

| State | What a scheduled full review must record |
| --- | --- |
| Flat (no gold) | A **BUY** or an **AVOID** prediction, plus the standard forecast P(E) (§4) |
| Flat, with a BUY waiting to fill (limit order) | **KEEP** or **CANCEL** for the pending BUY (a hashed event), plus P(E) |
| Holding | A **HOLD** or **EXIT** decision for each position (a hashed event with rationale and sources), plus P(E). Adding a bar is a new BUY prediction, if cash allows. |
| Data unusable | **No decision (data)**, with the reason |

**Contradiction rules:**
- `write_prediction` refuses an AVOID while holding or while a BUY is waiting to fill;
- it refuses a second BUY while a BUY is waiting to fill.

The state table gives every review an allowed output.

A BUY the cash can't pay for is recorded and scored with the outcome *not filled: insufficient cash*. It's excluded from fill-based statistics.

### 2.5 Exit rules: machine-readable *(R§6)*

**Fields in every prediction**
- `series` and `side`: entries on the `ask`, exits on the `bid`.
- Entry limit and validity, in hours or sessions.
- Stop level.
- Target level.
- Optional trailing stop (distance, and when it activates).
- Deadline, in sessions.
- Check times.
- Time-exit rule: at the deadline, exit at the `bid` in force.
- Free-text note.

`write_prediction` validates every level against the named series and side.

**Evaluation**
- Stops and targets are evaluated on the adjusted rate in force at **every world-gold update and every new announcement** during market hours, not only at check times. So the agent's limits act promptly, and a sharp world fall reaches a stop through the stale adjustment.
- **Gap-through:** if the first usable rate after a gap is already beyond the level, the fill is at that rate, flagged `gap_fill`.
- Scheduled check times additionally store the rate beside the prediction, as R§6 requires.

### 2.6 Execution-delay shadows *(D6)*

For every call and every order:
- **+3 h track:** fills at the first usable rate in force at or after 3 hours later. If that falls outside market hours, it fills 1 hour after the next opening.
- **Next-day track:** fills at the first usable rate in force at or after 15:00 PKT on the next session.

Rules for both tracks:
- They're exempt from the age guard.
- They keep the call's entry limit, with its validity extended by the delay.
- Exits are never blocked.
- "Not filled" on a delay track is reported as such and excluded from that track's return statistics.

**Where the tracks are used:** the next-day track is used only by D7 option (c)'s money test. All the prediction-accuracy criteria use the official track (§4).

### 2.7 Marking, benchmark, tax fields

- **Marking:** net worth, drawdowns and the benchmark are all marked at the `bid`, i.e. what you'd actually get.
- **Benchmark** *(D5)*: buys one 2-tola bar at the first usable `ask` + packing and holds it.
  - It resets at each season start.
  - The dashboard shows per-season and cumulative results.
  - For skill, there's also a random-timing comparison: a Monte Carlo of random entries with the same holding times and costs.
- **Tax fields per bar** (research 03): dates, rate and its source, gold value, packing, proceeds, deductions, the market rate on the sale date (s.77), holding days and tax year.

---

## 3. Records, chain and witness

- **Single writer.** A `ledger` service, running as its own Linux user, owns the database. Everyone else talks to it over a Unix socket: collectors, the checks engine, Claude's tool relay, the notifier. The service:
  - checks the caller's identity (SO_PEERCRED);
  - validates every request;
  - enforces per-session quotas (orders, wake-ups, limit changes);
  - writes with `BEGIN IMMEDIATE`.

  Readers (the dashboard, learning) use a read-only **database copy** taken every few minutes. This is a "snapshot" in the database sense, not a decision snapshot (below).
- **Chain.** Each record's canonical bytes are stored with a `canon_version`:
  - canonical JSON in the RFC 8785 style;
  - decimals as strings;
  - NFC text.

  `hash = SHA-256(prev_hash ‖ bytes)`. `seq` and `prev_hash` are both UNIQUE, so the chain can't fork. `verify` re-hashes the stored bytes. Database triggers forbid UPDATE and DELETE; that's protection against bugs, and the single-writer design is the security control.
- **Observations are chained too.** A daily Merkle root of every observation and raw-response hash is appended to the chain.
- **What every record carries:**
  - session ID, model ID, Claude Code version;
  - the policy-file hash and the clockwork's release tag;
  - hashes of the prompt, agent files, `GOAL.md`, `LESSONS.md` and the playbooks in effect. `LESSONS.md` is generated from the lesson records (`lesson@1`), never edited by hand.
- **Decision snapshot** (`snapshot@1`, ids `snp_`). Every scored decision (BUY, AVOID, HOLD, EXIT, amend) also writes a record of exactly what the model saw: both pack hashes, the Digests it saw (by id and hash), every record id it read, the lessons in force and its blind view ([SCHEMA.md](SCHEMA.md) §16.4). It is not a database copy.

### Prediction record fields

`write_prediction` refuses a record that's missing any of these:

| R§6 field | Stored as |
| --- | --- |
| ID, time written, time of the data used | `prediction_id`, `written_at`, `as_of` (the data cutoff; earlier drafts called it `data_as_of`), plus `observation_ids` |
| Asset and call | `24K gold per tola, PKR`; `BUY` or `AVOID` |
| Entry price or condition; how long it stays valid | Entry limit (or "market") on a named `series`/`side`; validity in hours or sessions |
| Money committed (% and PKR), quantity in tola | % of cash, PKR and tola, plus **which bars** (D4). For AVOID: the hypothetical size a BUY would have had. |
| Target price and date, stop, exit rules, check times | The exit-rule schema (§2.5). For AVOID: the horizon it's judged over. |
| Expected return and confidence (0–1) | Expected net return. **Confidence = the probability that this call comes true as defined in D7.** It's calibrated as R§6 asks, and shown beside its baseline (§4). |
| Contributing agents and their scores, strategy tags, market conditions | Agent IDs with their evidence and (shadow) forecasts; tags from the fixed vocabularies (§5); frozen market-condition values |
| Two-sentence rationale and sources | Text, with source IDs (observations and news items) |
| Origin (approved suggestion 1) | `planned` or `improvised` |
| Versions | As listed above |
| What it saw | `snapshot_ref`: its decision snapshot |
| Journal (from roadmap phase 2) | The starting base rate, `adjustment_reason` (why the call moved away from it), and up to 3 structured signposts that would change the call |

- **Witness** *(D28)*:
  - an OpenTimestamps stamp of the chain head each day and at each prediction, with proofs upgraded and copied off-box;
  - an off-box verifier keeps an append-only list of witnessed heads, and on every backup pull confirms each earlier head still sits at the same `seq`;
  - the daily message shows the head as a convenience only.
- **Migrations** are forward-only (`PRAGMA user_version`). New facts are new event types; old rows are never rewritten. The deploy procedure is in §8.

---

## 4. Scoring

**The standard event *(D7)*.** E(T) means: *a buy at the rate in force after T, sold at the bid in force 12 sessions later (about 2 weeks), nets more than zero after the full round-trip cost.*
- At **every scheduled full review**, the lead and every analyst state P(E).
- These are scored with the Brier score and log score, and with **Brier skill against an as-of climatology**: how often E happened historically up to T.

**BUY calls**
- Outcomes are scored on the **original terms**: not filled, hit target, beat target, stopped, time exit in profit, time exit at a loss, or *early exit by judgement* (D8).
- Actual versus predicted return and timing are recorded.
- **Came true** = target reached or beaten before the stop and deadline, after costs.
- **Baseline:** at write time, a volatility model computes the probability of the target being hit before the stop, given the geometry. The came-true rate is reported **next to that baseline**, so wide targets with tight stops can't pass for skill.

**AVOID calls**
- The shadow is a hypothetical buy at the rate in force after the call (ask + packing), sold at the bid at the call's horizon.
- **Came true** = that shadow nets ≤ 0.
- **Baseline:** the as-of climatology of that event. Without skill, AVOID comes true about 59% of the time, so the dashboard always shows the baseline beside the rate.

**HOLD and EXIT decisions** are scored against the alternative on the same price path: exiting at that review, or holding to plan.

**Amendments** are scored against not amending. **Improvised trades** are scored against following the open plan, or against staying flat when nothing was open.

**Not filled** is excluded from hit rates, returns and gate counts. The fill rate is reported on its own.

**After-sale watch** (R§6, about 2 weeks)
- Post-sale returns at fixed horizons (+6 and +12 sessions), net of the cost of buying back, averaged with confidence intervals.
- The "held to the original plan" path is the comparison.
- The highest and lowest prices after the sale are shown only next to their random-walk expectation (≈ 0.8 σ √T).

**Calibration of each call's own confidence (R§6).** Each record's confidence (the probability the call comes true) is calibrated against its outcomes and shown beside its baseline. P(E) is scored as well, because it can't be gamed by choosing a target and stop.

**Cases** (Idea 7, from roadmap phase 3; [research 11](research/11-idea7-cases.md) §7). A specialist's open case is scored on its **at-open terms**, on the TT-bar sell, under `res.case.v1`.
- **Size** (phase 3): after the deadline, e = the move from the price at open to the last stored price at or before the deadline, minus the expected move stated at open. Later revisions are shown but never counted. Closing early as `resolved` doesn't stop the clock. With no price in the 3 sessions before the deadline, the case is unresolved. Void cases are counted, not scored.
- **Per opener** the scoreboard shows the bias (mean e) and the size skill, 1 − Σ|e| ÷ Σ|R − b|, where R is the realised move and b is the event-study prior's move at the case's window (0 without a prior).
- **Range, timing and status** (phase 4) each get their own rule and resolution time: the 80% range of the scenarios at the deadline; timing 6 sessions after it; each `fading` or `escalating` update 6 sessions after it was made, on its own line.

**"Proved itself"** *(D7; the thresholds are yours)*

| Criterion | Track and cost | Test |
| --- | --- | --- |
| Forecast skill (P(E) and call confidence) | Official track, 1× real cost: the events actually forecast | Brier skill > 0, one-sided, dependence-aware (block bootstrap), 95% |
| Calibration | Official, 1× | The calibration slope's 90% bootstrap interval overlaps 0.8–1.2 and excludes 0, measured on the **unshrunk** fit |
| BUY and AVOID came-true rates | Official, 1× | Each above its baseline: one-sided, dependence-aware, 90% |
| **Money test (option (c) only)** | **Next-day track, 1.5× total cost** | Strategy minus hold-2-tola, and minus random timing, is no worse than −margin per year at 90% confidence. The margin (default 2% of starting capital) is in D7. |

Expected volume: about 10–25 BUYs a year, and more AVOIDs, which overlap. How long these criteria take depends on how strong the real edge is. The phase-4 simulator gives the figure; PLAN §3 has the current estimate.

---

## 5. Learning

**Counting results**
- `n` = closed, scored results.
- `n_ind` = the overlap-corrected count of independent windows: outcomes are clustered into blocks of 12 sessions.
- **Recency weighting is applied only inside estimates, never to the counts.** Applying it to the counts would cap them permanently: with a 90-day half-life, an effective count can never exceed about 20.
- **One way to count, for everyone.** One `record()` function and one `climatology()` function compute these counts and base rates, as of the cutoff, for the scoreboard, the gate and the memory analyst's patterns ([SCHEMA.md](SCHEMA.md) §16). Every count, threshold and label in memory uses `n_ind`; the gate keeps its own rule (below, D15). A pattern below `n_ind` 10 is labelled `ANECDOTE`. A specialist's carried view counts once per `n_ind` block.
- **Blind and final views.** Only `final` views count in track records and trust weights. The scoreboard also shows blind vs final Brier, and stickiness, counted by `n_ind`.
- **Cases** (Idea 7) are counted per opener the same way: n, `n_ind` (the 12-session blocks holding each case's opening cutoff) and `n_void` (voided cases, counted but not scored). A case's size is pre-registered when it opens, so its line can be gated like any other forecast; it feeds trust weights only after gating, and lessons only through `score_ref`.

**Gate** ("earns weight only after about 30 results", R§6) *(D15)*
- Default: `n ≥ 30` **and** a dependence-aware test passes at **fixed check points: 6, 12, 18 and 24 months, then every 6 months**. Alpha spending across the looks controls the false-discovery rate across all agents and signals at 10%.
- The count honours R§6; the test is what stops luck from passing.
- **Fewer hypotheses mean faster detection**, so only pre-registered forecasts are gated: the lead's and each analyst's P(E), plus the R§4 signals and, from roadmap phase 3, each analyst's case-size line. New hypotheses join at the next check point.
- **Expected time to gate** (research 06): about a year for a good edge, 1½–2 years for a modest one, 3+ years for a weak one.
- Alternatives (D15): `n ≥ 30` alone (fast, but lets luck through), or `n_ind ≥ 30` with the same test (slower).

**Shrinkage**
- `shrunk = n_ind/(n_ind + k) × excess`, where the excess is over climatology or the benchmark, so gold simply rising doesn't count as skill.
- k is estimated by empirical Bayes across agents and strategies, starting at ≥ 100. Hit rates use a beta prior centred on the base rate as of the cutoff.
- **Plainly: in its first year after gating, an agent's forecasts carry about a fifth of full weight. That grows to about half after about 4 years of independent windows**, unless the data show agents differ a lot, which lowers k.

**Recency.** Half-life 90 days, inside estimates only.

**Calibration**
- A 2-parameter logistic fit (Platt), shrunk toward "no change". Isotonic only once `n_ind` ≥ 100, which is likely years away.
- The "proved itself" check uses the unshrunk fit (§4).

**Every analyst every time.** At each scheduled full review, every analyst runs on the smaller model with the same data cut-off and states P(E). Each is scored on its own forecast, plus its **leave-one-out** contribution to the ensemble. Retired agents stay in the tables.

### What the lead sees *(D14)*

| Kind | Examples | Before gated in | After gated in |
| --- | --- | --- | --- |
| **Evidence** | Prices, news items, macro values, all with sources; analysts' *observations*, such as "price broke the 20-day high; RSI 72; SBP raised rates 50 bp" | Visible | Visible |
| **Signals** | Any directional view or probability: analysts' P(E) or "bullish/bearish", model forecasts, coded signals such as the lag | **Hidden**: scored in shadow | Combined in code into one ensemble number, with the weights shown |

- **Bull and bear advocates and the risk reviewer** are part of the lead's own process. They argue from the evidence pack only, and their output is scored as part of the lead's judgement, which is itself one scored signal.
- **Lag events:** the clockwork marks every period when a coded lag condition holds. Calls made in such a period are tagged `lag_coincident` and scored separately. The lead can still *see* prices, so it may notice a gap itself. That's the unavoidable residue of R§4's gate, and D14 asks you to accept it.
- **In practice, in year 1 the lead decides from evidence and its own debate.** The power test below estimates when the first signals could be gated in.

**Tag vocabulary.** Strategy and market-condition tags come from fixed lists. Only the weekly learning review can extend them, and that is versioned.

### Improvement method (approved suggestion 5) *(D15, D16)*

- **Coded parameters:** tested on a time-ordered historical holdout.
- **Playbooks and prompts:** tested forward only, as a live shadow. The variant lead runs beside the incumbent at each scheduled review, budgeted in D22.
  - It's a **paired comparison**: both make P(E) forecasts on the same reviews and outcomes.
  - There's **one pre-set look at 12 weeks**.
  - It's accepted only if the posterior probability of being better is **≥ 95%**, roughly a 5% chance of adopting a useless change.
  - **Inconclusive → rejected.** One evaluation at a time.
  - Honestly: in 12 weeks only large improvements are detectable. Small ones will mostly be rejected, which is the safe error.
- **Lessons** *(D16)*:
  - **Who approves** (decided 30 Oct 2026, research 10): until phase 5 of the roadmap ([ARCHITECTURE.md](ARCHITECTURE.md) §7), **you approve each lesson** before it is used. From phase 5 a lesson is **adopted provisionally** after the grader approves, and you have a 3-day veto window via the notifier's commands (`veto <change id>`).
  - Each lesson is a `lesson@1` record with a basis (`score_ref`, `study_ref` or `user_authored`), a forward test, an expiry and its approval. It counts from the time of its approval record. Withdrawing it adds an `invalidation@1` record; the lesson is never edited.
  - Each lesson is **scored forward against "no lesson"**. Calls it influenced are tagged, and it expires automatically if it isn't supported within its stated number of results, or when its own expiry condition triggers.
  - During a playbook test, a new lesson is applied to **both** arms, so only one thing differs between them.
- **Playbook changes** that pass the test also get the 3-day veto before taking effect.
- Every edit to `GOAL.md`, `LESSONS.md`, playbooks, agent files or model IDs is logged as a variant, and the count is shown beside every claimed improvement.

### Tests (phase 4)

- **False admissions:** at least 3 simulated years, a drifting gold path, 12-session overlapping horizons, the real check-point schedule and 10 random agents. **Any** random agent may be admitted in ≤ 10% of runs, matching the 10% false-discovery setting.
- **Power:** the time-to-gate for skilled synthetic agents (Brier skill 0.03, 0.06 and 0.12) is measured under the real schedule and reported to you. It replaces the research 06 estimate.
- **Peeking:** applied to observations and indicators as well as predictions.

---

## 6. Lag study and driver study

### 6.1 Data and availability

| Series | Source | History |
| --- | --- | --- |
| World gold, daily | **The association's own quoted $/oz** (in every article), plus currency-api daily snapshots (CC0, about 09:10 PKT). The GLD archive was dropped: its robots.txt disallows all automated access. | From 2004 (fetched) |
| World gold, intraday | gold-api.com ticks | From day 1 |
| USD/PKR interbank | Dated SBP M2M PDFs | See PLAN §1.3 for the verified archive depth |
| USD/PKR open market | ECAP closing-rate PDFs via SBP | Depth to verify in phase 1 |
| Association rate | News feeds (D12); older history only from news archives (D13) | Limited |
| **Association rate (fill series)** | Two or more news sources (D12) | **Rebuilt from news-article archives if their terms allow (D13 e)**: years of daily rates. Otherwise collected from day 1. |
| Islamabad dealer (reference) | Its published rates file (D11) | Built-in intraday history from Aug 2026 (the 8–11 Aug values are excluded) |

**Alignment**
- Local day *d* uses world values published strictly before *d*'s announcement.
- Changes are differenced in event time.
- No forward-filling, and weekend world rows are dropped.

**Missing data**
- Suspensions are recorded as structural events, never filled in.
- Source splices are logged.

### 6.2 Model

- Asymmetric error correction (NARDL) with **separate gold and FX** rise and fall partial sums, plus the interbank–open-market gap.
- Structural breaks are tested (Bai–Perron), and estimation runs on the post-break sample.
- Asymmetry tests use a block bootstrap.
- A threshold cointegration check runs alongside.
- **Asymmetry is reported, not required** (D15).

**Pre-registration.** The exact model and test specification is written down and hashed into the chain **before Season 1**. Only these count toward pass rules (i) and (ii) in §6.3: events after that date, plus historical data (D13 e) **loaded only after registration and never used to build the specification**.

**When** (Idea 7, [research 11](research/11-idea7-cases.md) §8). This specification and the driver study's (§6.4) are written and hashed in roadmap phase 2 ([ARCHITECTURE.md](ARCHITECTURE.md) §7, row 2.10), before Season 1 and before any history is loaded. The history is loaded by a live collector run, so its `stored_at` is the load time and live studies can read it. The estimation and its pass test keep their place. The **descriptive** part of the driver study (TOOLS B13) also starts in phase 2, as the platform tool `event_study`, run weekly by code: per event type, the median move and the share of moves that faded at each of sessions 1–24, on the association rate (or world spot), labelled as a proxy for the TT-bar sell. Its numbers are the **outside view only**: the dashboard, lesson bases, the opening specialist's pack, a case's prior and the size-skill baseline (§4). They never reach the lead's pack and are not a signal (§5, D14).

### 6.3 Pass rules *(D15)*

R§4 asks **"whether the lag predicts local moves"**. That's the required test. A trading-value test is an option on top.

**(i) Predictive test (required, R§4)**
- Out of sample and dependence-aware.
- Does the signal predict the **direction and size of the next local move** better than both "no change" and parity alone?
- At least 30 events, stable in two sub-periods, corrected for the number of variants tried.

**(ii) Trading-value test (optional, D15; beyond R§4)**
- **Idea 1** (world up, local behind → buy): mean net result per signal at 1.5× total cost beats a matched random-entry null (block bootstrap, 95%).
- **Idea 2** (world starts falling → exit early) is an **exit-timing** signal on gold already held. It's measured as loss avoided compared with holding, and compared with a random-exit null at the same times, **net of the cost of buying back**. Its events are counted separately and only occur while holding, so it will take longer.

**Data rule.** Lag signals are tested on the **association rate with D2's stale-adjusted fills**. The Rs 5,000 cap matters: a lag edge counts only to the extent it survives the adjustment, and its doubled stress view is shown too.

Until a signal passes, it's hidden from the lead (§5). **Realistic earliest pass for idea 1:** within weeks, if years of association history can be rebuilt (D13 e). Otherwise 30 collected events, about 8–15 months at an assumed 2–4 lag events a month. Idea 2 takes longer.

### 6.4 Driver-impact study (R§5)

- **Events** are tagged from the collectors by a pre-registered code rule, never by a model or by outcome. The rule's hash is stored with each study. The types are the registered list `vocabularies.event_types` (each with the categories it covers):
  - SBP and FOMC decisions (`sbp_decision`, `fomc_decision`);
  - US CPI (`us_cpi`);
  - war and geopolitical news, GDELT themes (`geopolitical`);
  - large crypto moves (`crypto_move`);
  - import-duty and import-rule news (`import_rule`);
  - wedding season and Eid, from the calendar (`season`).
- **Completeness.** A study's row for session k includes an event only if the event's session plus k is no later than the last complete session. Studies count events by `n_ind`; a case gets no prior from a study below `n_ind` 10.
- **Central-bank gold buying** comes from news, or from IMF official reserves data if approved (D11).
- **Analysis:** event studies and distributed-lag regressions of the local rate and the premium, giving size and timing per driver.
- The same as-of, holdout, pre-registration and multiple-testing rules apply. Results are shown on the dashboard with sample counts.
- A driver feeds decisions only through the same gate as any other signal.

---

## 7. Agent runtime and safety

### 7.1 Sessions *(D20)*

- **Event-triggered.** One session at a time (a lock); triggers are queued by priority and coalesced.
- **Structure of a scheduled full review:** every analyst runs, so the scoring is fair. The lead then decides what else to look at, whether to debate, and its call.
- **Outside scheduled reviews, the lead's process is its own.** Quick checks, escalations and wake-ups are its choice.
- Wake-ups expire if they can't run within 30 minutes.
- Each session type has a wall-clock timeout that kills the whole process group, the tool relay included.
- **Reconciliation:** every write carries a session ID. If a session ends abnormally, the orchestrator appends `session_aborted`, and any half-finished intent is closed explicitly.

### 7.2 Isolation

- Each `claude -p` runs as a **transient systemd unit**:
  - `User=claude`;
  - **a private policy view**: the agent's managed settings are bind-mounted read-only over `/etc/claude-code/` *inside that unit only*, so your own interactive Claude Code on the VPS is unaffected;
  - `ProtectSystem=strict` and a tmpfs home;
  - a fresh `CLAUDE_CONFIG_DIR`, wiped after every session;
  - `NoNewPrivileges` and `PrivateTmp`.
- **Outbound traffic** goes only through a local egress proxy that allows Anthropic's API hostnames, matched by TLS SNI. systemd IP rules deny everything else, including private, link-local and tailnet ranges.
- **The agent's policy:**
  - `dontAsk` mode;
  - allow only `mcp__ledger__*`, the subagent tool (to run the roster; verified in phase 3) and `Read` inside the project's read-only folder;
  - deny `Bash`, `Edit`, `Write`, `WebSearch` and `WebFetch` (D21);
  - deny reads of `/proc`, `/etc`, home folders and credentials;
  - `autoMemoryEnabled: false`;
  - agent files with `memory:` frontmatter are rejected;
  - a session is never resumed across `root_run_id`;
  - `disableBypassPermissionsMode`, `allowManagedHooksOnly`, `allowManagedPermissionRulesOnly`, `allowManagedMcpServersOnly` (ledger only);
  - a fail-closed pre-tool hook;
  - `--strict-mcp-config` and restricted `--setting-sources`.
- **Tool relay.** Claude's MCP server is a thin relay started with an empty environment (`env -i`). It has no file access and only forwards JSON to the ledger socket.
- **Startup check.** If the ledger tools or the subagent tool are missing in the session's init event, the session is aborted.

### 7.3 Failures and usage

- Sessions run with `--output-format stream-json`.
  - **Rate-limit events** feed the governor: utilisation and reset time per 5-hour and weekly window.
  - **Errors are classified by type:**
    - `rate_limit` and `overloaded` → back off until the reset;
    - **every other class** (`authentication_failed`, `account_on_hold`, `billing_error`, `model_not_found`, `oauth_org_not_allowed` and anything unknown) → **terminal**: stop scheduling, alert at once, and append `agent_unavailable` to the chain so learning excludes the gap.
  - `CLAUDE_CODE_MAX_RETRIES` is set low and the retry watchdog stays off.
- **Governor** *(D22)*:
  - weighted units per session type and model, with daily and weekly caps;
  - the system's share of the weekly limit is capped (D22), with a reserve for quick checks on open positions;
  - skipped or deferred triggers are logged, and results are reported with and without throttled periods.
- **Version pin:**
  - Claude Code installed root-owned under `/opt/claude-code/<version>`, checked against published checksums;
  - `DISABLE_UPDATES`, with minimum and maximum version both set to the pin;
  - explicit model IDs, no aliases.
- **Model retirement:**
  - when a pinned model's retirement is announced, the replacement runs in parallel shadow for at least 4 weeks before switching;
  - scores are segmented by model, with carry-over shown, never silently merged (D22).
- **Token:**
  - you create it with `claude setup-token` on your own device;
  - it's stored root-only and delivered with `LoadCredential=`; a root-owned wrapper exports it into the environment for that unit only;
  - expiry alerts at 30, 14, 7 and 1 days, with a written rotation runbook.

  It can't be hidden from Claude Code's own process, which is why `/proc` reads are denied and outbound traffic is Anthropic-only.

### 7.4 Untrusted text

- News reaches Claude only through `get_news`: collector-fetched and provenance-stamped. On-demand GDELT queries go through the collector and are logged.
- Text shown to you has links and imperatives stripped and is escaped.
- Lessons and playbook changes follow D16 and §5. `GOAL.md` and agent files are root-owned.

---

## 8. Operations

**Units**
- The world-gold collector is a long-running service with its own scheduler and a systemd watchdog.
- One-shot jobs have start timeouts and maximum run times.
- Every HTTP call has connect and read timeouts, and timers that need precision use `AccuracySec=1s`.
- Every unit has an `OnFailure=` alert, and hitting the start limit also alerts.
- Memory limits are set per slice.

**Catch-up**
- `Persistent=true` is set only for idempotent jobs.
- The checks engine works out due checks from the database and records `late` or `missed` with the real time and price. It never backdates.

**Alerts**
- Each series' data age while its market is open.
- Disk, clock and backup or restore failures.
- Chain-verify failures.
- Auth and terminal errors, and governor lockouts.
- An unexpected Claude Code version or policy-file change.

**Heartbeat and backups** *(D28; research 07)*

| Part | How |
| --- | --- |
| **Snapshot** (a backup copy, not a decision snapshot) | Hourly on the VPS: the SQLite backup API or `VACUUM INTO`, plus the raw store and timestamp proofs, compressed and **encrypted with age to a public key**. The VPS can't decrypt its own backups. |
| **Pull** | Every 3 hours (odd minutes, `Asia/Karachi` schedule), a GitHub Actions job in a **separate private backup repo** joins the tailnet as an ephemeral node, tagged `tag:ci`, using `tailscale/github-action`. ACLs allow only `tag:ci → VPS:22`. It runs SSH with a key that `authorized_keys` pins to `restrict,command="cat /var/backups/latest.tar.zst.age"`, then stores the file as an **immutable release** using `GITHUB_TOKEN`. **The VPS holds no GitHub write credential and opens no public port.** |
| **Verify** | A daily Actions job downloads the newest backup and decrypts it (the private key is a repo secret). It runs the integrity check, chain verify, "head equals the last witnessed head" and row-count checks, plus the age of the newest price row. It also keeps the append-only list of witnessed chain heads. Any failure fails the job, and healthchecks.io (its missed ping) alerts you by its own route. |
| **Heartbeat** | healthchecks.io (free Hobbyist plan). Checks: `vps-alive` (the VPS pings every 15 min), `vps-backup` (after each snapshot), `gh-pull` and `gh-verify` (the Actions jobs ping on success). Missed pings → healthchecks.io alerts you by its own route (email or its app; not through the notifier). **Each watches the other:** if GitHub drops scheduled jobs, healthchecks alerts; if healthchecks fails, the Actions job still alerts. |
| **Retention** | Releases older than the retention (48 hourly, 30 daily, 12 monthly equivalents) are pruned by the Actions job, never by the VPS |
| **Optional second copy** | Backblaze B2 with Object Lock (compliance mode), written by a key without `deleteFiles` (D28 b) |
| **Budget** | About 300 of GitHub's free 2,000 private-repo minutes a month. Jobs are kept small, to stay within GitHub's Actions terms ("low burden"). |

- **Weak point:** the GitHub account itself, so two-factor login is required. Option (b) removes this single point.
- A quarterly rebuild drill: the install script plus a restore from the latest release.

**Deploy and migration procedure**
1. You review the tagged release.
2. You run the installer.
3. The installer stops the timers, takes the session lock, snapshots the database, runs the chain verify, applies any migration and appends a `schema_migrated` event.
4. It verifies again and restarts.

**Secrets**
- One Linux user per service: collector, ledger, notifier, claude. Each loads only its own secret via `LoadCredential=`.
- HTTP client logging is set to WARNING, with a redaction filter for bot tokens and `key=` parameters.
- Source URLs are stored with secrets stripped.

**Tailscale** *(D25)*
- The VPS is tagged.
- ACLs let your devices reach it, on the dashboard port and SSH. The backup job (`tag:ci`) may reach only port 22, where its key can only run "send the latest backup". The VPS can't open connections to your devices.
- Key expiry is disabled for that node.
- The dashboard binds to `127.0.0.1` and is published with `tailscale serve`.

**Notifier** *(D26; email through Gmail replaced Telegram on 31 Oct 2026; WhatsApp possibly later)*
- Your own inbox only, one address (never a list, group or channel), sent from the AI's own Gmail account; commands (later) are taken only from you; forwarded content ignored.
- Commands: `status`, `pause`, `resume`, `veto <change id>` (lessons and playbooks, D16) and `start season` (D18).
- Any number you send is stored as `user-supplied` and never used for fills.

**Supply chain** *(D23, D24)*
- Dependencies are installed from a hash-locked list (`--require-hashes`).
- Releases are tagged commits you've reviewed. The release notes highlight any change to `.claude/`, which is executable configuration.
- The install is root-owned and read-only.
