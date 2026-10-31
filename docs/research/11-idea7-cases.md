# Research 11: Idea 7, open cases

**Status: accepted on 30 Oct 2026.** You accepted the final spec below and asked for it to be applied the same way as Idea 8 ([research 10](10-idea8-memory.md)). It makes these decisions for you:
1. **Cases start in phase 3.** Only the category owner opens them, and only on a deep pass.
2. **The orchestrator never writes a case.** It can send an event check to the owner.
3. **Price at open:** the values in force at the opening Report's `as_of`. Moves are stated and scored on the TT-bar sell.
4. **Window:** 1–24 sessions, fixed at open. The deadline counts holidays and never moves. A story that runs on becomes a new case. **Cap:** 5 open cases per owner.
5. **The open-cases table is in stage 2 only,** not in the Digest as CONCEPT proposed. It shows facts only; status appears only when signals are shown.
6. **Two record types,** `case@1` and `case_event@1`, like `lesson@1` and `invalidation@1`.
7. **Report and llm-output go to 1.2.** Digest stays 1.1; its builder becomes 1.2.0.
8. **Updates reweight the scenarios, or restate them from today's price.** Code converts.
9. **Scores use the at-open terms.** P3 scores size only; range, timing and status come in P4.
10. **The pass-through gap goes to you on the dashboard only,** until the lag signal passes its test (D14, DESIGN §6.3). *Alternative:* show it to the orchestrator now, accepting a leak in that test.
11. **B13's descriptive study and both specifications move to P2.** B12's estimation stays where it was. Event-study numbers serve only as the outside view and the scoring baseline.
12. **`remaining_move_after_costs` is built by the orchestrator in the workshop** to a fixed reference spec, with your approval. *Alternative:* we build it as a platform tool.
13. **One code function, `move_since`, which no model calls.** There is no `get_case`.
14. **Labels like `GEO-17`** are used in plain-English messages, never in specialist Report text.
15. **Your `void` command waits for Telegram commands (E2).**

Phases here (P1–P5) are the roadmap's, [ARCHITECTURE.md](../ARCHITECTURE.md) §7.

**How it was made (30 Oct 2026).**
1. **Draft.** A spec was drafted from Idea 7's answer in [CONCEPT.md](../CONCEPT.md) and the places research 10 left for it: `case_event/1.0`, the Cases row of its access matrix, review finding F12 ("cases edited in place") and the orchestrator's cross-specialist tool `remaining_move_after_costs`.
2. **Adversarial review.** Reviewers checked the draft against the repo and against failure modes: look-ahead, anchoring, double counting, scoring and ownership. They raised 20 findings.
3. **Final.** A final pass accepted 19 findings (10 of them with changes) and rejected 1 (§12). The final spec was checked against the repo without changing anything, and the checker reported "all contract checks passed". It relied on four repo facts, as they stood before it was applied:
   - `reference.py` already listed `remaining_move_after_costs` in `BLIND_LOCKED_TOOLS` and `case` in `BLIND_LOCKED_RECORD_TYPES`, marked "only if Idea 7 is accepted".
   - Test 5 locked a tool called `cases`, which didn't exist.
   - The blind-view check (`check_contracts.py` near line 610) forbade only `predictor` and `memory_analyst` children.
   - `pipeline_steps.py` didn't name GEO-17 yet.
4. **Applied and verified.** The spec was applied to the contracts, checks, docs, map and walkthrough the same day. An independent check of the applied repo then raised 26 more findings (2 high, 11 medium, 13 low), and all 26 were fixed. Where the repo now departs from the text below, it says so: see "As applied" at the end of §10, and the notes marked *As applied* in §2, §4, §6 and §7.

## In short

A big event doesn't end on day one. The specialist that owns the event's category opens a **case**: the price when it opened, two to four scenarios with probabilities and sizes, and a window of trading sessions. Quiet days update the case; they don't close it. Cases are never edited: every change is a new `case_event` record. **Code alone measures how much of the move has already happened**, closes the case at its deadline and scores the specialist's expected size. The orchestrator sees open cases only after its blind view, as a table of facts, and can ask one tool what is left of the expected move after the round-trip cost. On Day 3 of the walkthrough that answer is "about 92% done, +0.17% left, cost 0.74%: not worth it".

All numbers have 4 decimals, rounded half-even, and are computed from unrounded inputs and rounded once.

## 1. Who opens and updates a case

| Phase | Opens | Updates | Closes |
|---|---|---|---|
| P1–P2 | Nobody | — | — |
| P3+ | `case_owner(category)`, on a **deep** pass of a Report answering a Request | `case_owner(category)` at the update's `as_of`, on a deep or surface pass | Owner: status `resolved`. Code: `expire` at `deadline_at`, or `void` when the opening finding is superseded with reason `correction`. You: `void`, once E2 (Telegram commands) exists |

- **`case_owner(category, producers, active_names)`** returns the active producer whose card categories cover the category (equal, or the category starts with it + "."). If several do, it returns the deepest in the name tree: `news.geopolitics` rather than `news`. It returns None for `other` and `memory.*`. Update rights follow the category, not the name.
- **Refused with warning `CASE_NOT_OWNED`:**
  - a writer that isn't the owner;
  - an open on a surface pass;
  - any case output on a blind audit (`pass_reason` `blind_audit`) or in a follow-up thread answer;
  - any case output from tools, the predictor or composites.
- **The orchestrator never writes a case.** It may send the owner an event check.
- **`CASE_LIMIT`:** an owner may have at most 5 open cases, counted after the same Report's updates. Opens beyond that are refused in order.
- **A refused action** is dropped and listed in the Report's `warnings`, with `field` `case_opens[i]` or `case_updates[i]`. The Report is still stored. Every case problem code is a warning.

## 2. The case record: `case@1` (ids `cas_`, write-once)

| Field | By | Rule |
|---|---|---|
| `contract` "case", `schema_version` "1.0", `case_id` | code | |
| `label` | code | `^[A-Z]{3}-[0-9]{1,5}$`. The prefix comes from `vocabularies.case_prefixes` for the top-level category, with a sequence per prefix |
| `asset`, `category`, `title` | code | Copied from the opening finding. `title` ≤160 characters, quoted data |
| `opened_by` {`producer`, `producer_version`, `report_id`, `finding_id`} | code | No Report hash; the Report pins the case |
| `run` {`run_id`, `root_run_id`, `mode`}, `as_of`, `stored_at` | code | Equal to the opening Report's, stored in the same transaction |
| `event_occurred_at` | code | The finding's `occurred_at`, or null |
| `series` {`name`, `side`} | code | `gold.pk.rwp.tt_bar.tola_24k`, `sell` |
| `anchor[2]` {`role` reference\|world, `name`, `side`, `value`, `observed_at`, `observation_id`} | code | The reference series and `gold.world.spot.usd_oz` spot, each the value in force at `as_of` (on a Saturday, Friday's close). The reference value equals the opening Report's `view.reference_value` |
| `status_at_open` | model | `developing` or `escalating` |
| `scenarios[2..4]` {`label` ≤60, `probability`, `move_low_pct`, `move_high_pct`} | model | Signed % on `series` from the reference anchor. Low ≤ high, labels unique. Renormalised when the probabilities sum to within 0.02 of 1 (`PROBABILITIES_RENORMALISED`) |
| `expected_move_pct` | code | Σ p × (low + high)/2 |
| `window_sessions` | model | 1–24, fixed for the case's life |
| `deadline_at` | code | `case_deadline(as_of, window_sessions, holidays)`: 19:00:00Z on the `window_sessions`-th session after the Karachi date of `as_of`. Sessions are Mon–Sat minus the holidays in the calendar readable at `as_of`. Never recomputed |
| `calendar_ref` {`report_id`, `content_hash`} or null | code | The latest `pakistan_calendar` (A13) Report readable at `as_of`. If none: null, Mon–Sat only, warning `NO_CALENDAR` |
| `prior` or null | code | See §8 |
| `resolution_rule` | code | `res.case.v1` |
| `note` | model | From `case_opens[].note`: ≤140 characters, quoted data, or null. *Added on review (30 Oct 2026):* the spec above had no field for it, so the model's note was stored nowhere |

## 3. `case_event@1` (ids `cev_`, append-only)

**Fields:**
- `contract`, `schema_version` "1.0", `event_id`, `case_id`.
- `kind`: enum `update`, `expire` or `void`.
- `by` {`kind`: producer, code or user; `producer`; `report_id`}. `producer` and `report_id` are null unless `by.kind` is producer.
- `run`: ids null for code and user events.
- `as_of`, `stored_at`.
- `status`: from `case_status`; required for `update`, null otherwise.
- `anchor[2]`: stamped at `as_of` for an update; `[]` otherwise.
- `scenarios`: in from-open terms; null means unchanged.
- `scenarios_from_today`: the replace form exactly as the model stated it; otherwise null.
- `expected_move_pct`: null exactly when `scenarios` is null.
- `note`: ≤140 characters, quoted data, or null.
- **No window field.** The window and deadline are fixed at open.

**Model output (llm-output 1.2).** Two required arrays, always empty for tools and the predictor:
- **`case_opens[]`** {`finding_ref` (f1..), `status`, `window_sessions`, `scenarios[2..4]`, `note`}.
- **`case_updates[]`** {`ref` (k1.., a handle from the pack), `status`, `reweight[2..4]` {`label`, `probability`} or null, `scenarios_from_today[2..4]` or null, `note`}.
  - At most one of `reweight` and `scenarios_from_today` may be non-null; the wrapper checks this.
  - **Reweight:** the labels must be exactly the current labels; the ranges stay byte-identical.
  - **Replace:** the ranges are moves from today's price. Code stores both forms, converting with (1 + m_open/100) = (1 + m_today/100)(1 + R_local/100), where R_local is `move_since` at the event's `as_of`.
- `status` is `enum-from-registry:case_status`.

**Who writes:**
- **The owner writes `update` events through its Report.** A deep pass must list every open case it owns in `case_updates`; otherwise `CASE_NOT_RESTATED` (skipped on blind audits). A surface pass writes only changes.
- **Code writes `expire`** (`as_of` = `deadline_at`) **and `void`** (correction).
- **You write `void`** (once E2 exists).
- **`CASE_CLOSED`:** an update to a closed case, or with `as_of` ≥ `deadline_at`, is refused.

**Fold: `fold_case(case, events, run)`.**
- Take the events that pass the gate at the run, ordered by (`stored_at`, `event_id`), and apply each update in turn.
- Stop at `expire`, at `void`, or at status `resolved`.
- An unknown `kind` or `status` also stops the fold: `open` false, `closed_reason` `unreadable_event`, problem `UNKNOWN_VALUE`.
- If the case is still open and `run.as_of` ≥ `deadline_at`, it closes with `deadline_passed`.
- Returns {`status`, `open`, `closed_reason` (null | resolved | expired | void | deadline_passed | unreadable_event), `scenarios`, `expected_move_pct`, `deadline_at`, `event_ids`, `problems`}.

## 4. Measuring the move

**`move_since(anchor, as_of)`** is a platform code function, phase 3. No agent's toolbox holds it and no model calls it.
- **Anchor for a case:** its `anchor`. **For a prediction:** the TT-bar sell at the fill if the call filled, otherwise the TT-bar sell in its `market_conditions`; world from `market_conditions`.
- It reads the latest observations stored by `as_of`, through the gate.
- It returns {`world_pct`, `local_pct`, `sessions_used`, `window_used_pct`, `observation_ids`}. `sessions_used` uses `sessions_between` with the latest calendar readable at `as_of`.
- A missing price gives null, and the caller's Report goes `partial` with a `coverage.gaps` entry. Never 0.
- It feeds four places: the owner's pack, the stage-2 table, the tool below, and scoring.

**`remaining_move_after_costs(case_id | prediction_id)`.**
- A tool producer: Request → Report 1.2, view null, metrics only, plain-English summary. Exactly one param is non-null.
- Owner: the orchestrator (`owner: agent`). It builds the tool in the workshop to the `reference.remaining_move` spec, and you approve it before use. Phase 3. Blind-locked.
- Evidence: the case and its events (`memory_record`) and the observations (`data_feed`). *As applied,* for a call: the call (`memory_record`) and the observations at its anchor and today.

| # | Metric (unit) | `signal_class` | Formula |
|---|---|---|---|
| 1 | `move.since.world_pct` (pct) | fact | (W_T/W_0 − 1)×100 |
| 2 | `move.since.local_pct` (pct) | fact | (L_T/L_0 − 1)×100 on the TT-bar sell |
| 3 | `move.since.sessions_used` (sessions) | fact | Sessions after the anchor's Karachi date, up to T |
| 4 | `move.since.window_used_pct` (pct) | fact | 3 ÷ window × 100. For a prediction, window = `exit_rules.deadline_sessions` |
| 5 | `move.expected_pct` (pct) | specialist | Case: the folded `expected_move_pct`. Prediction: `expected_net_return_pct` + its round-trip cost % at L_0 |
| 6 | `move.share_done_pct` (pct) | specialist | 2 ÷ 5 × 100; null when 5 is 0 |
| 7 | `move.remaining_pct` (pct) | specialist | ((1+E/100)/(1+R/100) − 1)×100 |
| 8 | `move.round_trip_cost_pct` (pct) | fact | `round_trip_cost_pct(size_tola, n_bars, tt_sell_T, tt_buy_T)` = (n_bars × 2,000 + size_tola × (sell − buy)) ÷ (size_tola × sell) × 100. Size and bars come from B9 `cost_calculator`'s function: 1 tola and 1 bar for a case; the call's own `size` for a prediction |
| 9 | `move.remaining_net_pct` (pct) | specialist | 7 − 8 |

The pass-through gap, P(net gain) and event-study numbers are **not** metrics of this tool.

**Pinned values:**
- **GEO-17, Day 3:**
  - World 4,022.25 → 4,105.60 = 2.0722; Karachi 422,690 → 431,250 = 2.0251; 2 sessions.
  - Expected 2.2000; share done 92.0511; remaining 0.1714.
  - Cost 3,200 ÷ 431,250 = 0.7420; net −0.5706.
- **GEO-21, 15 Feb 2027:**
  - World 4,151.20 → 4,236.80 = 2.0621; Karachi 432,600 → 441,300 = 2.0111; 1 session of 10 = 10.0000.
  - Expected 2.2000; share done 91.4134; remaining 0.1852.
  - Cost 0.7251; net −0.5400.
- **`p3-decision`** (one 2-tola bar, filled at 432,000, spread 1,200): E = 0.90 + 4,400 ÷ 864,000 × 100 = 1.4093.

**New wording** for research 10 §6 and TOOLS F9: "`remaining_move_after_costs` is the only remaining-move tool. The move since a case or call comes from one code function, `move_since()`, which no agent calls. It fills the owner's pack, the stage-2 open-cases table, this tool's first four metrics and the case scores."

**Association gap (for you only).**
- The dashboard shows `association_gap_rs` = 100 × (live world $/oz − the $/oz behind the association rate in force). This is DESIGN §2.1's Δ, using research 08's rule.
- No model sees it until the lag signal passes DESIGN §6.3.

## 5. The open-cases table (stage 2 only)

- **Build.** The context builder calls `open_items`, then `fold_case` and `move_since` for each case.
- **Placement.** It is not in the Digest: Digests feed stage 1, and cases are locked until the blind view. It sits after the open calls and the account, outside the 1,500-token memory section, at about 400 tokens.
- **Rows.** Open cases at the cutoff, ordered by `deadline_at`, then `as_of`, then `case_id`. At most 8 rows, then "and N more".
- **Columns:**
  - case: "GEO-17 · opened 29 Oct · news.geopolitics";
  - status, only when `signals: shown`;
  - sessions: "2 of 12";
  - world since open and TT since open, 2 decimals.
- **No expected, remaining or gap column.**
- **Logging.** Every `cas_`, `cev_` and `obs_` id behind a row goes into `read_ids`. The pack bytes are stored at `packs/<hash>`.
- **Digest 1.1 is unchanged**, and `build_digest` ignores `case_actions`.

## 6. Time gate, blind lock and the other readers

- **Gate.** Both records carry `run`, `as_of` and `stored_at`, so `gate_view` applies unchanged. The same-root rule lets the opening cycle read its new case in stage 2.
- **Blind lock.** Add `case_event` to `BLIND_LOCKED_RECORD_TYPES` and drop the "only if Idea 7" comment. Place this before the existing rules (after the blind-Receipt check), which stay unchanged for every other read:
  ```python
  if read.get("record_type") in ("case", "case_event"):
      return read.get("reader", "predictor") == "predictor"
  ```
  *As applied:* the rule sits after the blind-Receipt check, and the exemption covers only a specialist's `last_run`. The snippet as written also unlocked `open_items`, `store_as_of` and `remaining_move_after_costs` for any reader that isn't the orchestrator, against the next bullet. What is in `reference.blind_locked`:
  ```python
  if read.get("record_type") in ("case", "case_event") and read.get("tool") == "last_run" \
          and read.get("reader", "predictor") != "predictor":
      return False
  ```
  Every other case read stays locked until the blind view, because `case` and `case_event` are in `BLIND_LOCKED_RECORD_TYPES`.
- **Specialists** see only their own cases, through `last_run`. No tool returns another owner's case.
- **`open_items`** adds case ids: `record_type` case, `status` open, `body` null.
- **`store_as_of`** returns case and case_event records, flagged `seen`. It is locked in stage 1 for these records. It is `memory_analyst`'s case reader from P4, and post-mortem step 1 sees cases as they stood at `written_at`.
- **`last_run`** also returns the caller's open cases, folded, with handles k1… The wrapper adds the `move_since` numbers. The specialist's pack also holds the matching event-study rows (§8).
- **There is no `get_case`** and no `get_prediction.since.cases_changed`.
- **`records@1` (description changes only).** `blind_receipt_id` adds "cases and case events". `item.status` for a case: open → `open`; closed as resolved, expired or deadline_passed → `resolved`; void → `void`.
- **Text-leak rule.**
  - Model-written text in an agent Report must not contain a case label or a `cas_`/`cev_` id. This covers the summary, finding titles and statements, and watch text. The label pattern is `\b(<case_prefixes>)-[0-9]+\b`.
  - *As applied:* it also covers finding impact rationales and confidence bases and the view's rationale, change indicators and confidence basis, which a stage-1 reader sees too, and the label may use any hyphen or dash (U+2010–U+2015, U+2212, U+FE63, U+FF0D), not only `-`.
  - A hit is treated as invalid output: warning `CASE_TEXT_LEAK`, then a retry. If retries run out, `LLM_OUTPUT_INVALID`.
  - Case content goes only in `case_opens` and `case_updates`.
- **Snapshots.** No schema change. Delete "what it saw can be rebuilt from the fold".

## 7. Scoring

**P3: size only**, by the checks engine, under `res.case.v1`, live cases only.
- **One `outcome` record per case:** component `size`, `target_id` `cas_…`, `resolves_at` = `deadline_at`, stored only after `resolves_at`.
- **End value:** the last `series` value stored by `deadline_at` (observed at or before it). If none exists in the 3 sessions before, the case is unresolved and not scored. *As applied:* "stored by" is read strictly, and whether the case was void is also read at `deadline_at`, so an outcome is the same whenever the checks engine computes it; a late feed or backfill can't change it.
- **Size error:** e = R_deadline − E_open, using the at-open `expected_move_pct`. Revisions are shown but never counted.
- **Rules:** early `resolved` doesn't stop the clock; `void` cases are counted but not scored.

**Scoreboard.**
- New param `record: views|cases`.
- For cases, per opener: `n`; `n_ind` (12-session blocks of the open `as_of`); `n_void`; `case_size_bias` = mean e; `case_size_skill` = 1 − Σ|e| ÷ Σ|R − b|.
  - b = `prior.move_at_window_pct`, or 0 when `prior` is null.
- Computed on demand with `record()` semantics.
- Pre-registered at open, so it can be gated (D15). It feeds trust weights only after gating, and lessons only through `score_ref`.

**P4: three new rule codes, each with its own `resolves_at`:**
- `res.case_range.v1`: the 80% interval of the uniform scenario mixture, scored with the interval score and coverage; resolves at the deadline.
- `res.case_timing.v1`: resolves at the deadline + 6 sessions.
- `res.case_status.v1`: each `fading` or `escalating` event, resolving at that event's session + 6; a separate scoreboard line, `record: case_status`.

## 8. Studies: B13 descriptive, B12 specification

**Roadmap P2 (ARCH row 2.10):**
- Write the pre-registered specifications of B12 and B13 and hash them into the chain before Season 1 and before history is loaded (DESIGN §6.2, D13 e).
- Run B13's descriptive study as the platform tool `event_study`: kind tool, owner human, `categories: []`, run weekly by code in mode `live`.
- B12's estimation and its §6.3 test keep their place.

**Each run stores a tool Report** (view null) with one finding per event type. Each finding carries `study/event_profile@1` {`event_type`, `event_rule_hash`, `series`, `proxy`, `last_complete_session`, `n`, `n_ind`, `event_ids[]`, `by_session[24]` {`k`, `n`, `median_move_pct`, `share_faded_pct`}}.
- **`event_type`** comes from the new list `vocabularies.event_types`, which is DESIGN §6.4's list:
  - `sbp_decision` [local.pk.monetary_policy];
  - `fomc_decision` [macro.us.monetary_policy];
  - `us_cpi` [macro.us.inflation];
  - `geopolitical` [geopolitics];
  - `crypto_move` [markets.crypto];
  - `import_rule` [local.pk.trade_policy];
  - `season` [local.pk.demand].
- **`event_rule_hash`** is the hash of the pre-registered code rule that selects events. Events are never labelled by a model or chosen by outcome.
- **`series`:** `gold.pk.khi.association.tola_24k`, rebuilt under D13 e; otherwise `gold.world.spot.usd_oz`. `proxy` is true, since neither is the TT-bar sell.
- **Completeness:** row k includes an event only if session(event) + k ≤ `last_complete_session`. This also excludes every window that overlaps a later case, so no separate purge is needed.
- **Faded at k:** the move at k, signed in the direction of the largest move up to k, is below half of that largest move.
- **History loading:** D13 e history is loaded by a live collector run (`stored_at` = load time), so live studies can read it.

**`case.prior`** = {`report_id`, `content_hash`, `event_type`, `event_rule_hash`, `series`, `proxy`, `n_ind`, `move_at_window_pct`}, where `move_at_window_pct` is the row k = `window_sessions`.
- It comes from the latest study Report with `stored_at` ≤ the case's `as_of`, for the event type whose categories cover the case's category.
- It is null, with warning `NO_PRIOR`, when there is no such study or its `n_ind` is below 10.

**Uses:** the dashboard, lesson bases, the opener's pack, `case.prior` and the size-skill baseline. Never in the orchestrator's pack or the tool: outside view only (D14, DESIGN §6.4).

## 9. Phases

| Phase | What lands |
|---|---|
| P1 | Nothing at runtime. Reference functions and synthetic tests land now as design checks |
| P2 | B12 and B13 specs hashed; descriptive `event_study`; unit `sessions`; the association gap on the dashboard |
| P3 | `case@1`, `case_event@1`, Report/llm-output 1.2; the case writer with Receipts (`write_case`, `write_case_event`); `move_since`; cases in `last_run` and `open_items`; the stage-2 table; the case blind lock; `remaining_move_after_costs` (workshop-built, your approval); expiry; code void; `CASE_TEXT_LEAK`; size outcomes; the scoreboard `cases` line |
| P4 | `memory_analyst` reads cases via `store_as_of`; range, timing and status scores |
| P5 | Your `void` command (with E2); gated case lines may enter trust weights; graph event nodes link to cases; the harness replays cases; the Learning reviewer may propose case lessons |

## 10. Contracts, registries, examples, checks

**New schemas** (draft-07):
- `contracts/case/1.0/case.schema.json`.
- `contracts/case_event/1.0/case_event.schema.json`: the dependencies between `kind`, `status`, `anchor` and `expected_move_pct` are enforced with if/then.
- `contracts/report/1.2/report.schema.json`: adds required `case_actions[]` {`action` open\|update, `case_id`, `label`, `record_type` case\|case_event, `record_id`, `content_hash`}.
  - Code fills it. It is `[]` for tools, the predictor and composites, and readers treat it as `[]` on older Reports.
- `contracts/report/1.2/llm-output.schema.json`: adds required `case_opens[]` and `case_updates[]`, each maxItems 5 with `additionalProperties: false`. That makes a `window_sessions` field on an update a schema error.
- Digest, records, snapshot and prediction keep their versions.

**Registries** (append-only):
- **`producers.json` 1.2:**
  - new cards `event_study` (tool, phase 2, owner human, categories []) and `remaining_move_after_costs` (tool, phase 3, owner agent, categories [], metrics = the 9 above, params {case_id, prediction_id});
  - the latter is added to `predictor.children`;
  - the `open_items` description adds cases;
  - `scoreboard` gains the param `record: views|cases` and the metrics `case_size_bias` and `case_size_skill`;
  - the blind-lock rule lists "cases and case events";
  - new rule: "Only the owner of a case's category opens or updates it, through a Report answering a Request. Cases are never edited: changes are case_event records. Code alone measures moves, closes cases at the deadline and scores them."
- **`vocabularies.json` 1.2:**
  - `case_status` [developing, escalating, fading, resolved];
  - `case_prefixes`, items {value, meaning, category, status, added_in}: GEO geopolitics, MAC macro, MKT markets, LOC local, GLD gold, SEN sentiment, TEC technicals;
  - `event_types`, items {value, meaning, categories[], status, added_in}, as listed in §8;
  - unit `sessions`.
- **`registry.schema.json`:** require the three new lists; allow an optional `signal_class` [fact, specialist] on metric items; add `case` to the resolution-rule `kind` enum.
- **`problems.json` 1.2:**
  - new warnings `CASE_NOT_OWNED`, `CASE_CLOSED`, `CASE_LIMIT`, `CASE_NOT_RESTATED`, `NO_PRIOR`, `NO_CALENDAR`, `CASE_TEXT_LEAK`;
  - the `RECORD_LOCKED_UNTIL_BLIND` meaning adds "a case or case event".
- **`metrics.json` 1.1:** the 9 `move.*` metrics, each planned, basis computed, with its formula, asset `gold.pk.24k` and `signal_class`.
- **`extensions.json` 1.2:** `study/event_profile@1`, on findings, owned by `event_study`.
- **`resolution_rules.json` 1.1:** `res.case.v1`, kind case, with the P3 text from §7.
- **`categories.json`:** no change.

**Reference functions (`reference.py`):**
- New: `case_owner`, `sessions_between`, `case_deadline`, `expected_move`, `to_open_terms`, `fold_case`, `move_since` (pure, taking values, dates and holidays), `round_trip_cost_pct`, `remaining_move`, `association_gap`, `case_text_leak`, `case_size_error`. `blind_locked` changes as in §6.
- **`BUILD_DIGEST_VERSION` becomes "1.2.0".** With `signals: hidden`, a Report whose `request.params.case_id` is set drops the metrics in `CASE_SIGNAL_METRICS` = (`move.expected_pct`, `move.share_done_pct`, `move.remaining_pct`, `move.remaining_net_pct`).
- Re-stamp the one stored Digest example that says 1.1.0. Snapshots keep their historical `digest_builder_version`.

**Synthetic tests:**
1. `expected_move`: the GEO-17 scenarios give "2.5000".
2. `case_deadline`: as of `2026-10-29T17:20:00Z`, 12 sessions, holidays {2026-11-09} → `2026-11-13T19:00:00Z`. A holiday added later doesn't move a stored deadline. GEO-21 → `2027-02-25T19:00:00Z`.
3. `fold_case`:
   - an event stored after the cutoff is invisible;
   - a passed deadline closes the case;
   - an update after a close gives `CASE_CLOSED`;
   - kind `reopen` gives `unreadable_event`;
   - a void case is not scored.
4. `move_since`: the GEO-17 values; a missing price gives null, not 0.
5. `remaining_move` and `round_trip_cost_pct`: every pinned value in §4, including 1.4093.
6. `to_open_terms`: on GEO-17, +0.5 to +1.0 from today gives 2.5353 to 3.0454 from open. A reweight leaves the ranges byte-identical.
7. Size scoring:
   - one session before `deadline_at`, no size outcome exists;
   - adding later prices doesn't change the score at T;
   - no end price leaves the case unresolved;
   - a revision doesn't change e.
8. Test 5:
   - replace `{"tool":"cases"}` with `{"tool":"store_as_of","record_type":"case"}` and `{"tool":"store_as_of","record_type":"case_event"}`;
   - `{"tool":"last_run","record_type":"case","reader":"news"}` is not locked;
   - `{"tool":"get_prediction","record_type":"prediction","status":"open","reader":"news"}` stays locked.
9. `case_owner`:
   - with `news` and `news.geopolitics` both active, `geopolitics.conflict` → `news.geopolitics`;
   - with `news` alone → `news`;
   - `other` → None.
10. Digest: with hidden signals, `p3-remaining-move.report.json` loses the four `CASE_SIGNAL_METRICS`; with shown signals all 9 remain.
11. `case_text_leak`: a finding saying "GEO-21 expected +2.5%" is refused.
12. `association_gap("422136", "4022.25")` → 2625.

**Checks (`check_contracts.py`):**
- **Setup:**
  - `SCHEMAS` adds the four new files;
  - `PROMISED` adds `case` and `case_event`;
  - `ID_FIELD` adds `case: case_id` and `case_event: event_id`;
  - `VOCAB_LISTS` and `Registries.values_for` add `case_status`;
  - cases and events go into `store`.
- **Case:**
  - the opener equals `case_owner`;
  - `opened_by` resolves, and the Report's `case_actions` hash matches;
  - `as_of`, `run` and `stored_at` equal the Report's;
  - the reference anchor equals `view.reference_value`;
  - `expected_move_pct`, `deadline_at` and `prior` recompute;
  - status at open is developing or escalating.
- **Event:**
  - the writer matches the kind: producer → update, code → expire or void, user → void;
  - nothing follows a close;
  - no update at or after the deadline;
  - the producer is the category owner;
  - expire `as_of` equals `deadline_at`;
  - reweights keep the ranges, and replacements convert correctly.
- **Report 1.2:**
  - `case_actions` appear only in agent Reports, only for their own categories;
  - none on blind audits and no opens on surface passes;
  - ≤5 open per owner;
  - the llm-output arrays match the paired Report;
  - deep passes restate every open case.
- **Blind view:** its children may not include `remaining_move_after_costs`.
- **Tool Report:** `remaining_move_after_costs` is a tool with view null, all 9 metrics, and values equal to `reference.remaining_move`.
- **Text:** no stored agent Report text matches `case_text_leak`.
- **Version promise:** 1.0 and 1.1 readers read 1.2. `CASE_SIGNAL_METRICS` equals the registry's specialist-class metrics.

**Examples.** They continue the Feb 2027 story. ULID prefixes are the `created_at` time, and every metric comes from the reference functions.
- **`p2-event-study.report.json`** (Saturday 6 Feb): a `geopolitical` row on the association rate, proxy, `n_ind` 12, median at k=10 of 0.9000.
- **13 Feb (Saturday), cutoff 05:30Z.** The TT sell reaches 432,600, which trips `wch_01MEHEQA0GDYYYJ1P9VMR2YMGA`, so News makes a deep pass with `watch_tripped`. Files:
  - `p3-case-open.report.json` (news, schema 1.2, building on `rpt_01MEM0P9J0J5BXF773YJ8WCXYV`) and its `p3-case-open.llm-output.json`;
  - `p3-case.case.json`: GEO-21, category `geopolitics.conflict`;
    - anchor TT 432,600 and world 4,151.20;
    - scenarios 20/60/20 with ranges +4.0..+7.0, +1.5..+3.5 and −1.5..+0.5, so E = 2.5000;
    - 10 sessions, deadline `2027-02-25T19:00:00Z`, prior from the study;
  - `p3-case.receipt.json`, action `write_case`.
- **15 Feb (Monday), cutoff 05:30Z.** TT 441,300 sell / 440,100 buy, world 4,236.80; the 10 Feb BUY is still open. Files:
  - `p3-case-update.report.json` and its `.llm-output.json`: a surface pass that reweights to 10/70/20;
  - `p3-case-fading.case_event.json`: E 2.2000;
  - `p3-case-blind.receipt.json`: the cycle's blind Receipt;
  - `p3-open-items.records.json`: `prd_01MEEWGPAGZFES3MWWFGG2GTFK` and the case;
  - `p3-remaining-move.report.json`.
- **25 Feb:** `p3-case-expire.case_event.json`, written by code.
- **`README.md`:** a new section, "Open cases (Idea 7)".

**As applied (30 Oct 2026).** The repo departs from the text above in these reasoned ways:
1. **Blind lock.** In `blind_locked` the case rule sits after the blind-Receipt check and before the other rules; placed first, cases would stay locked after the blind view. Its exemption covers only a specialist's `last_run` (§6).
2. **Same-cycle reads.** The evidence and metric "available after the cutoff" check exempts records of the same cycle (the gate's same-root rule), so the 15 Feb tool may cite the case event stored at 05:35:51.
3. **Tool Reports carry their prices.** `p3-remaining-move.report.json` also carries the TT-bar sell and buy and world spot it used, so its 9 metrics recompute. A call-mode Report also carries the TT-bar sell and buy at its anchor and cites the call: `p3-remaining-move-call.report.json` measures the open 10 Feb BUY from its fill (Rs 432,000 sell, Rs 430,800 buy) and pins E = 1.4093. No fill record exists yet, so the fill is shown as price metrics.
4. **The event study.** `p2-event-study.report.json` has one finding per registered event type; only the geopolitical row is pinned.
5. **Small readings.** "No end value in the 3 sessions before" means the deadline session and the 2 before it. `association_gap` returns "2625.0000". `res.case.v1` is active. `CASE_NOT_RESTATED` uses field `case_updates` and names the case in its message. Code and user events carry null run ids. The example case opens with `NO_CALENDAR`, because no calendar producer exists yet.
6. **The case keeps the opener's note** (`case@1.note`, §2), which the spec asked the model for but stored nowhere.
7. **One probability rule.** Reweights and restatements follow the open's rule: a sum within 0.02 of 1 is rescaled (`PROBABILITIES_RENORMALISED`), anything else is invalid output. A restatement is also checked like an open (2 to 4 scenarios, unique labels, low ≤ high).
8. **Scoring reads the store at the deadline** (§7).
9. **Only this tool states a move.** No Report but `remaining_move_after_costs`'s carries a `move.*` metric. The `move_since` numbers a specialist gets through `last_run` are pack facts, never Report metrics, so a specialist can't put case-derived numbers into the stage-1 Digest.
10. **The text-leak rule** covers more fields and any dash (§6).
11. **The case writer's Receipts** come from `write_case` and `write_case_event`, registered in `producers.json` `write_tools` as tools only code calls; every Receipt must name a registered write tool.

## 11. Docs, map, walkthrough

**Docs**
- **CONCEPT:**
  - Idea 7's status becomes "Decision (30 Oct 2026): accepted", with these decisions;
  - the plan items say the table is in stage 2 and the gap is shown on the dashboard only;
  - Idea 8's last line drops "still pending".
- **Research 10:**
  - the status paragraph;
  - §3 Cases row:
    - orchestrator R‑F, S2 (table and tool), no write;
    - specialist R‑F/W in its own categories, through Reports and `last_run`;
    - `memory_analyst` R‑F at past cutoffs;
    - context builder: the S2 table;
    - learning layer: R, plus expiry and scores;
    - user: R, plus void;
  - §6 wording as in §4 above;
  - §7 lock list; §8 phases; §9 `case@1` + `case_event@1`;
  - §11 F12 "Accepted, applied 30 Oct".
- **SCHEMA:**
  - the file table and §2 rows;
  - §12 checks;
  - §16 intro, §16.3, §16.5 and §16.8;
  - new §17 "Open cases (Idea 7)".
- **ARCHITECTURE:**
  - header; R2 (expiry and case scoring);
  - §3 Case and Case-event rows, Report 1.2;
  - §4.4 drop "its case input waits for Idea 7";
  - §4.5 lock list;
  - §5 tools;
  - §7 new rows 2.10 (studies and specs) and 3.7 (open cases).
- **DESIGN:**
  - §4 a "Cases" paragraph;
  - §5 case counts;
  - §6.2 the descriptive B13 in P2, outside view only;
  - §6.4 the event types are the registered list.
- **TOOLS:**
  - B12 "spec in roadmap P2; estimation unchanged";
  - B13 "descriptive `event_study`, roadmap P2";
  - F5 includes cases;
  - F9 → P3, built by the orchestrator;
  - new F10 `move_since` (code only).
- **PLAN:**
  - §3 gets an "Open cases" paragraph after "Memory";
  - build-phase row 4 adds "(the descriptive event study and both specifications come earlier, in roadmap P2)";
  - §2.8 notes the same.

**Map** (`make_arch_page.py` and `arch-template.html`)
- The `memory` card's first line becomes "prices · lessons · cases".
- In "Who calls what" (P3+):
  - the orchestrator "reads open cases (stage 2)";
  - the Specialists row adds "opens and updates cases in its own categories; code measures the move".
- The blind-first bullet adds "cases".
- New bullet "Open cases."
- The P3 phase card and the footer cite Idea 7.

**Walkthrough** (`pipeline_steps.py` and `pipeline-template.html`; still 45 steps)
- **Docstring and footer:** "Idea 7 accepted 30 Oct 2026: News opens case GEO-17 on Day 1."
- **Day 1, News deep step:**
  - text: "It opens case GEO-17; code stamps the price at open, the deadline and the event-study prior";
  - kv "Case GEO-17":
    - price at open TT Rs 422,690 · world $4,022.25 (obs ids);
    - scenarios on the TT-bar sell: disruption 20% +4% to +7%; contained 60% +1.5% to +3.5%; de-escalation 20% −1.5% to +0.5%;
    - expected +2.5% (code);
    - 12 sessions → 13 Nov (code; 9 Nov is a holiday);
    - prior: geopolitical events, association rate (proxy), n_ind 12;
  - the `event_study(...)` line becomes "Study row in its pack: median +1.9% by session 5; about half faded by session 10".
- **Day 1 cross-questioning reply and the scenario-arithmetic kv:** "TT-bar sell" instead of "world gold"; one row "Expected TT-bar move (GEO-17, code) +2.5%".
- **Day 1 stage 1:** Locked adds "open cases". **Stage 2:** add "open cases GEO-17 · developing · 0 of 12 sessions".
- **Day 1 tool proposal:** "input a case id or a prediction id · spec and 6 tests from reference.remaining_move". **Learning step:** "GEO-17's size is scored after 13 Nov".
- **Day 3 prices:** relabel the row "Parity (FX) at Rs 280.10/$: Rs 431,242" and drop "fully followed the world move".
- **Day 3 News digest note:** "story holding; no new strikes".
- **Day 3 stage 2:** add "open cases GEO-17 · fading · 2 of 12 sessions · world +2.07% · TT +2.03%" and "unlocked remaining_move_after_costs · open cases".
- **Day 3 tool rows:**
  - "Since GEO-17 opened: world +2.07% · TT +2.03% · 2 of 12 sessions";
  - "Expected now (News's case update: fading, 10/70/20) +2.2%";
  - "Already done: 2.03% of 2.2% (about 92%)";
  - "Remaining +0.17%";
  - "Round-trip cost, 1 tola: 0.74% → net −0.57%: not worth it".
- **Day 3 Telegram:** "Case GEO-17 (shipping lane): fading; about 90% of the expected move is done."

## 12. Review log

| # | Verdict | Change |
|---|---|---|
| 1 | Accepted, changed | The gap and B13 numbers never reach the orchestrator: they go to the dashboard, the opener's pack, the prior and scoring only, so no `gated` class or gate registry is needed. Specialist-derived metrics are hidden under `signals: hidden` (builder 1.2.0). The table shows status only when signals are shown, and has no gap column |
| 2 | Accepted, changed | No case-relative gap. The dashboard shows the association-rate Δ instead. The parity row is relabelled, and the "0.0%" is gone |
| 3 | Accepted, changed | P3 scores size at `deadline_at`. Range, timing and status are separate P4 rules, each with its own `resolves_at`. Status is a separate line |
| 4 | Accepted, changed | Hashed event rule, series and proxy flag, completeness rule, live runs, studies stored by the case's `as_of`, the DESIGN §6.4 types, `n_ind` ≥ 10. The purge is implied by completeness plus the gate |
| 5 | Accepted | Reweight or replace; code converts |
| 6 | Accepted, changed | `get_case` dropped; `memory_analyst` reads cases through `store_as_of` |
| 7 | Accepted | Exemption scoped to case reads; blind-view children check; test 5 fixed |
| 8 | Accepted | The window is fixed at open |
| 9 | Accepted | Holiday-aware deadline (13 Nov), stored once |
| 10 | Accepted, changed | One cost formula through B9's function, with size and bars; 1.4093 pinned |
| 11 | Accepted | Metrics 10 and 11 dropped |
| 12 | Accepted, changed | Label and id check only: the opening Report rightly states today's price, which is the anchor. New code `CASE_TEXT_LEAK`, because `LEAK_SUSPECTED` means text sent to a producer |
| 13 | Accepted | Logged ids plus the stored pack bytes |
| 14 | Accepted | Same transaction; refusals are warnings |
| 15 | Accepted | New metric `move.share_done_pct`; "about 92%"; TT-bar labels; GEO-21 numbers fixed |
| 16 | Rejected | Moot: after findings 1 and 11, all 9 metrics exist for both inputs |
| 17 | Accepted | The fold fails closed |
| 18 | Accepted, changed | Prefixes go in a new vocabulary list instead of edits to category items |
| 19 | Accepted, changed | P2 gets the specs and the descriptive B13; B12's estimation isn't moved; P3 scores size only; void waits for E2 |
| 20 | Accepted, changed | `cases_changed` dropped; description edits and the status mapping added |
