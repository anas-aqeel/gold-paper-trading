# Research 10: Idea 8, memory in the store and a memory specialist

**Status: accepted on 30 Oct 2026 with these decisions.** Your answer to §12 was "go with the recommendations and apply it":
1. **Today's sources:** from phase 3 the orchestrator does not read today's raw sources itself. It reads past cutoffs only, through `store_as_of`. Today's sources go through the specialist that owns them. In phases 1–2 the predictor still calls the source readers itself.
2. **Memory specialist:** `memory_analyst` arrives in phase 4.
3. **Idea 6:** accepted. Surface and deep passes, with the runtime (code) choosing the pass before the session, plus blind audits. The Idea-6 parts below (§5, §8, §9) are now in, not conditional.
4. **Lessons:** you approve each lesson until phase 5. From phase 5 a grader approves and you have a 3-day veto (D16).

Idea 7 (open cases) was accepted the same day; its final spec is [research 11](11-idea7-cases.md). The places this note kept for it are now filled: `case@1` and the append-only `case_event@1` exist, and the Cases row of §3 is final. §9 lists the changes to the contracts, registries, map and docs.

**How it was made (30 Oct 2026).**
1. One agent read the repo.
2. Two agents researched:
   - memory designs for LLM agents (FinMem, TradingAgents, Generative Agents, Letta, Mem0, LangMem, Reflexion and others);
   - how forecasters use their own history, and the risks of showing a model its own past calls.
3. Three agents designed independently: facts-first, memory-specialist-first, and risk-first.
4. A judge merged the three.
5. Two adversarial reviewers checked the merged design against the repo and against failure modes (42 findings).
6. A final pass accepted or rejected each finding (§11).

The two research notes are kept as Appendices A and B, with their sources.

## 1. In short

Yes to all three parts, with changes. **(1)** Each specialist keeps its memory in the store as a small "carry-forward" block inside its own write-once Reports. The block says what the specialist is watching and whether its view changed, and one shared tool reads it back. There are no editable notebooks. **(2)** The orchestrator reads the store directly in every phase, not only in phases 1–2: prices, lessons, its own scores, its past calls with a **decision snapshot** of exactly what it saw, and the store *as it stood at a past call's cutoff*, including items it was never shown. From phase 3 it still does not read *today's* raw news itself; that stays with the specialist that owns it (decision 1). **(3)** A Memory specialist, `memory_analyst`, has one job: context about previous predictions (what the circumstances were, patterns across calls, weekly post-mortems). It makes no forecast, computes no numbers itself (code does that), cites the record id behind every claim, and is switched off unless it measurably helps. Two guards matter most: nothing stored after a cycle's cutoff can be read, and on a follow-up the orchestrator writes a fresh "blind" view before it may see its old call. The reason: in one study, a model changed its answer 32.5% of the time when its earlier answer was hidden, but only 13.1% when it was shown. The effect disappeared when the same answer was labelled as another model's (Kumaran et al., Google DeepMind, 2025, https://arxiv.org/abs/2507.03120, §3.2.1 and §3.5; checked 30 Oct 2026). Those figures are for Gemma 3 12B. GPT-4o and Gemma 3 27B showed the same direction (gaps of 15.3 and 16.7 points). That is also why past calls are shown as "prd_… (cutoff …)", never as "your view".

## 2. What changes on the map

| Item | Before | After |
|---|---|---|
| `readers` card | "Store readers": prices · news · macro · calendars · voices | "Source readers": news · macro · calendars · voices |
| `memory` card | "Memory": lessons · past calls | "Memory & fact readers": prices · lessons · calls / snapshots · store as-of |
| `context` card | prompt pack · prices · memory · goal file | prompt pack · 2 stages / hashed into snapshot |
| `chain`, `predict` cards | no snapshots | add "snapshots" to both |
| Specialist cards | 6 cards, 172 wide | 7 cards, 128 wide, at x=586/718/850/982. Row y=742: News, Voices, Technicals, Macro. Row y=856: Local, **Memory analyst** (phase 4: "past-call context / post-mortems"), Threads. Card lines ≤18 characters |
| New arrow `a_facts` | none | `M660,320 V396`, main, phase 1, label "exact facts · all phases" at (652,362) anchored `end`, so it clears the `a_ctx` label |
| `a_ctx` / `a_direct` labels; toolbox strip | "context" / "…calls tools itself"; "readers prices · …" | "context (blind stage first)" / "…calls source readers itself"; prices removed from the strip |
| Template "Who calls what", P3+ | "Reads exact facts: prices, memory, its paper account… No reading or analysis tools." | "Reads exact facts directly: prices, memory, past calls and their snapshots, scores, paper account, and the store at a past cutoff. Today's sources go through specialists." |

## 3. Access matrix

R‑F = reads an exact fact (code, by id or fixed filter). R‑A = reads a model's analysis. W = writes. — = no access. **S2** = only after the blind view is stored. Every read passes the time gate (§7).

| Record | Orchestrator | Each specialist | memory_analyst | Context builder | Learning layer | User |
|---|---|---|---|---|---|---|
| Prices, observations | prices R‑F; other series treated like source documents | R‑F own series | R‑F at past cutoffs | R‑F | R‑F | R |
| Source documents | today: phases 1–2 only; past cutoffs: R‑F (`store_as_of`) | R‑F own categories | R‑F at past cutoffs | titles, phases 1–2 | R | R |
| Specialist Reports + continuity block | R‑A | own only (`last_run`); W own | R‑A, only those a snapshot pinned | latest Digests | R | R |
| Decisions + snapshots | W once; R‑F (open ones: S2) | — | R‑F | open ids, S2 | R | R |
| Outcomes, scores | R‑F (`scoreboard`) | own line | R‑F (in a post-mortem: after step 1) | one line, S2 | W (computed as of the cutoff, on demand) | R |
| Third-party forecaster records | R‑F | market_voices R‑F and W | — | — | W scores | R |
| Lessons | R‑F approved ones; W propose | R‑F if `applies_to` names it | R‑F | up to 3 | W forward-test results | approve or veto |
| memory_analyst Reports | R‑A, S2 | — | W | — (never in a pack) | R (A/B test) | R |
| Prompt packs | R‑F own, via snapshot | — | R‑F, ≤50k tokens a session | W | R | R |
| Transcripts | — | — | — | — | R (harness) | R |
| Account, positions, exits | R‑F, S2 | — | R‑F | S2 | R | R |
| Cases and case events (Idea 7, [research 11](11-idea7-cases.md)) | R‑F, S2 (the open-cases table and `remaining_move_after_costs`); no write | R‑F/W in its own categories, through its Reports and `last_run` | R‑F at past cutoffs (`store_as_of`, P4) | the S2 open-cases table | R; W expiry and scores | R; W `void` (with E2) |

Specialists never read each other's memory or the orchestrator's calls.

## 4. Memory specialist spec

- **Name:** `memory_analyst`. It is an agent, owned by human, with category `memory.review`. That category does not overlap `memory.lesson` or `memory.past_prediction`, so the one-owner check passes.
- **Job:** context about previous predictions only.
  - Market base rates stay with `base_rate` (B11) and the scoreboard; event studies stay with B13.
  - It cites those numbers and never recomputes them.
- **Questions it answers:**
  - `context(text, reason)`, for example "when did we last face a setup like this, and what happened?"
  - `post_mortem(decision_ids)`, run as a weekly batch.
- **Inputs:** the fact readers in §6, plus its own code tool `similar_calls(k≤20)`. You approve that tool first, as with every new tool.
  - It finds our past decisions whose snapshots' frozen market values are nearest to today's.
  - It keeps at most one per 12-session block and returns them whatever their outcome. The query is logged.
  - The analyst gets no transcripts and no web access.
- **Output:** `report@1` with `view: null`.
  - Findings are of type `pattern` (which must carry `memory/sample@1`) or `analysis`.
  - Evidence is of kind `memory_record`, with id and content_hash.
  - Code recomputes every number and resolves every cited id. A mismatch drops the finding, marks the Report `partial` and records `CITATION_MISMATCH`.
- **Post-mortem:**
  - Step 1 is one request per decision, oldest first, with `as_of` set to that decision's `written_at`. The time gate itself then hides the outcome. Each process note is stored (with a Receipt) before the next request opens.
  - Step 2 runs at today's cutoff. Code sets only the labels it can prove: "information not yet available" and "signposts tripped".
  - The model's note carries no grade. It never feeds scores, trust weights or lessons.
  - Scope: every BUY, EXIT and amend, plus 2 random AVOID or HOLD decisions a week.
- **When it is called:** in stage 2 only (after the blind view), and only if one of these holds:
  - a dry-run count shows more than 15 records or 20k tokens to read;
  - the orchestrator logs the reason `ambiguous`.
- **Budget:** at most 4 sessions a week.
  - 1 session for the step-1 batch.
  - 1 session for step 2 plus patterns.
  - Up to 2 `context` asks.
  - Skipped work is logged as `DEFERRED_BUDGET`.
- **Scoring:** a live A/B test.
  - On eligible cycles, code withholds the analyst's brief at random and logs which arm each cycle was in.
  - It then compares Brier(final) − Brier(blind) between the two arms, counted in independent windows (`n_ind`).
  - The test is fixed in advance and sized with the phase-4 simulator. The analyst is **retired by default** unless it passes.
- **Never:**
  - produces numbers or a view;
  - grades a call;
  - proposes lessons or trust-weight changes (`remember` and the Learning reviewer keep those jobs);
  - reads past the cutoff;
  - sees an outcome before its step-1 note is stored;
  - offers "the one best analog";
  - cites its own Reports as evidence;
  - quotes a price as current.
- **Phase:** 4 (decision 2).

## 5. Per-specialist memory spec (from P3)

`report@1.1` adds a `continuity` block (null for tools):

```
builds_on    {report_id, content_hash}  own latest live Report, stored_at ≤ as_of        code
view_status  new|carried|revised        model; "carried" only if the reference price moved
                                        less than the flat band, else code forces "revised"
watch[] ≤5 live {watch_id, text ≤140, until ≤14d, refs[], disposition new|carried|resolved|dropped,
                 test {series, side, measure: pct_change|level, window, op, threshold}}  never eval'd
# Idea 6 (accepted 30 Oct 2026):
pass surface|deep (chosen by the runtime before the session; deep = request.depth deep),
pass_reason, deep_age_hours, new_items_seen                                          code
change_size  none|minor|major           model, surface pass only; null on a deep pass
```

`change_size` says how much the new items since `builds_on` matter:
- `none`: nothing new bears on the view;
- `minor`: something new, but the view holds;
- `major`: something new could change the view.

Code counts the surface passes since the last deep pass whose `change_size` is `minor` or `major`. That count is what "3 minor changes have built up" means below. A `major` makes the next pass deep at once, and the orchestrator may ask for a deep pass straight away.

- **How it is written.** The wrapper validates the block and fills the code fields. The ledger stores it write-once and returns a Receipt. It is output, not a lesson, so it needs no approval.
- **No children.** `builds_on` is never a child Report. A finding's `derived_from` may point into the `builds_on` Report, and must carry that Report's evidence and metrics forward.
- **Reading it back.** `last_run()` loads:
  - the `builds_on` Digest;
  - the live watch items;
  - the *titles* of new items in its categories since then;
  - up to 3 lessons.

  Reports older than 90 days are not auto-loaded. That limit applies to this tool only.
- **Keeping it tidy.** Every Report is kept. Each deep pass must set a disposition on every watch item. Code drops expired items and flags any test that never came within 50% of its threshold. Watch text is shown back as quoted data, never as instructions.
- **How Idea 6 uses it (accepted 30 Oct 2026):**
  - The runtime (code) chooses the pass before the session starts. A deep pass is a Request with `depth: deep`.
  - A surface pass re-issues the view from `last_run`.
  - A deep pass runs when a watch test trips, the last deep pass is 7 days old, 3 minor changes have built up (or one major), a high-impact calendar event falls in the window, or the orchestrator asks.
  - On about 1 quiet day in 10, code runs a **blind audit**: a deep pass with no continuity block. Comparing its view with the carried one measures how "sticky" the specialist is.
  - A carried view counts once per `n_ind` block in track records.
- **Corrections.** A finding may be marked `correction` only if every piece of evidence it cites was stored before the original Report's `as_of`. Otherwise it is an `update`.
- **No memory inside sessions.**
  - Sessions are never resumed across `root_run_id`.
  - `autoMemoryEnabled` must be false at start.
  - Agent files with `memory:` frontmatter are rejected.

## 6. The orchestrator's direct memory tools

```
prices(...) -> digest@1                                                  P1, all phases
memory(query?, kind?: lesson|past_prediction, since?, max_findings=10) -> digest@1   P1, resolved only
get_prediction(decision_id, parts=[call, snapshot, since, outcome, reviews]) -> records@1
    call: record + hash + receipt_id + status open|resolved|void          P1
    snapshot: snapshot@1 summary ≤1,500 tokens; pack bytes on request    P1
    since: days elapsed/left, signposts tripped, pinned findings superseded (no prices)   P2
    outcome, score (null while open)  P1;  reviews (analyst notes)  P4
get_report(report_id, section?) / get_finding(id)   P1; NOT_AVAILABLE_AT_CUTOFF past the gate
store_as_of(decision_id, series?|categories?, limit=50) -> records@1     P2
    items with stored_at ≤ that decision's as_of, each flagged seen=true|false; text is quoted data
ask("scoreboard", {forecaster, window_days=180, stage: final|blind|all, group_by?}) -> digest@1   P2
    n, n_ind, brier, brier_climatology, bss + interval, hit_raw, hit_shrunk, stickiness
open_items() -> records@1                                                P2, ids only
write_opinion(..., stage: blind|final) -> receipt@1                      P1
write_prediction / HOLD / EXIT / amend -> receipt@1, each also writing snapshot@1   P1
remaining_move_after_costs(case_id | prediction_id) -> report@1.2        P3, tool, view null
```

`remaining_move_after_costs` is the only remaining-move tool. The move since a case or call comes from one code function, `move_since()`, which no agent calls. It fills the owner's pack, the stage-2 open-cases table, this tool's first four metrics and the case scores ([research 11](11-idea7-cases.md) §4).

`memory` searches; `get_prediction` drills down by id into the same records. The two relate the same way `ask("news")` and `get_report` do.

## 7. Guards

**Look-ahead** (store gateway, P1):
- A run with cutoff T and root ρ may read record X only if:
  - (a) X has root ρ and X.as_of ≤ T, or
  - (b) X.mode = live and X.stored_at ≤ T.
- `stored_at` is when our store received the record. A lesson counts from the time of its approval record.
- Only studies labelled `backfill` may gate on publish time (`available_at`), and they never count as track record.
- Replay, test and backfill records live in a separate database file.
- Scores, weights, k and calibration are computed on demand from records that pass the gate.
- "What it saw" is rebuilt from the logged list of record ids it read, never by re-running queries.

**Anchoring** (two-stage pack, P1):
- Stage 1 holds only prices, the trigger (category plus ids), the specialists' Digests (in phases 1–2, the source readers), up to 3 lessons and the goal file.
- Until a blind Receipt exists in the run, the gateway answers `RECORD_LOCKED_UNTIL_BLIND` for:
  - open decisions, the account, positions and exits;
  - cases and case events, `open_items` and `remaining_move_after_costs`;
  - `predictor` Reports and Digests from other runs;
  - memory_analyst.
- Both pack hashes go into the snapshot. Past calls are labelled "prd_… (cutoff …)", never "your view".
- Only `final` views count in track records and trust weights. The scoreboard shows blind vs final Brier, and stickiness.
- If final does not beat blind at the D15 gate, stop showing old calls before the decision.

**Independence:**
- Scheduled-review Requests come from a fixed template, with no free text from the orchestrator.
- Answers to stage-2 follow-up questions are logged but never scored.
- Any text naming an open call's id or exit levels raises `LEAK_SUSPECTED`.

**Noise:**
- The pack's memory section is at most 1,500 tokens, appears only in stage 2, and obeys the run's `signals` setting. That setting is recorded in the snapshot.
- At most 5 watch items per specialist.
- The analyst's output never enters a pack.

**Cost:**
- Phases 1–3 add no sessions. The blind view is one extra write inside the same session.
- Phase 4 adds at most 4 analyst sessions a week, enforced by the budget governor.

**Small samples:**
- Calls are daily with roughly 14-day horizons, so they overlap. Every count, threshold and label therefore uses `n_ind`, the count of independent windows (DESIGN §5: blocks of 12 sessions).
- Rates are shrunk as DESIGN §5 specifies: a beta prior on the base rate as of the cutoff, with k set by empirical Bayes, starting at 100 or more.
- There is one `climatology()` function and one `record()` function, used by everyone.
- A pattern below `n_ind` 10 is labelled `ANECDOTE`.

**Confirmation loops:**
- Grades come only from the scoreboard.
- A lesson needs a basis (`score_ref`, `study_ref` or `user_authored`), a forward test against "no lesson", an expiry and approval: yours until phase 5, then a grader's with your 3-day veto (decision 4).

**Training leakage:** replays dated before the model's training cutoff test plumbing only (https://arxiv.org/abs/2504.14765).

## 8. Phases

- **P1:**
  - the time gate (same-root and live-only rules);
  - `stored_at` and `opinion_stage` on Reports;
  - `snapshot@1` on every scored decision;
  - the two-stage pack and the blind lock;
  - `memory` 1.1.0;
  - `get_prediction` (call, snapshot, outcome);
  - the guarded `get_report`;
  - `records@1`;
  - a separate replay store;
  - the no-resume rule.
- **P2:**
  - `since`, `store_as_of`, `scoreboard` and `open_items`;
  - journal fields: starting base rate, `adjustment_reason`, up to 3 structured signposts;
  - `lesson@1` with invalidation records;
  - `memory/sample@1`;
  - the new vocabularies;
  - the pack's memory section;
  - the map changes;
  - `climatology()` and `record()`;
  - Idea 7: the B12 and B13 specifications, hashed; the descriptive `event_study`; the unit `sessions`; the association gap on your dashboard.
- **P3:**
  - the continuity block and `last_run`;
  - watch tests;
  - the carry and correction rules;
  - template Requests;
  - Idea 6: surface and deep passes chosen by the runtime, the fields `pass`, `pass_reason`, `deep_age_hours`, `new_items_seen` and `change_size`, and blind audits;
  - market_voices reads forecaster records;
  - Idea 7 (accepted 30 Oct 2026): `case@1`, `case_event@1` and Report 1.2; `move_since`; cases in `last_run` and `open_items`; the stage-2 open-cases table; the case blind lock; `remaining_move_after_costs`; expiry, code void and size scores.
- **P4:**
  - `memory_analyst` with `similar_calls`;
  - weekly post-mortems;
  - `context` asks;
  - the A/B test;
  - `memory_analyst` reads cases through `store_as_of`; range, timing and status scores for cases.
- **P5:**
  - the Learning reviewer: separate and optional, keeping lesson proposals and the tag vocabulary;
  - lesson approval moves to a grader, with your 3-day veto (D16); until then you approve each lesson;
  - graph nodes with `stored_at`, behind the gateway;
  - harness replays;
  - the decision to keep or retire the analyst;
  - your `void` command for cases (with E2).

## 9. Contract and registry change list

**producers.json:**

```json
{"name":"memory","version":"1.1.0","categories":["memory.lesson","memory.past_prediction"],
 "description":"Exact records only: approved lessons and resolved predictions with outcomes, as known at the cutoff.",
 "params":{"query":"optional","kind":"lesson|past_prediction","since":"UTC Z"}}
{"name":"scoreboard","kind":"tool","version":"1.0.0","status":"planned","phase":2,"owner":"human",
 "categories":[],"metrics":["n_ind","brier","brier_climatology","bss","hit_shrunk","stickiness"]}
{"name":"memory_analyst","kind":"agent","version":"1.0.0","status":"planned","phase":4,"owner":"human",
 "categories":["memory.review"],"children":[],"default_max_findings":5,
 "description":"Context about our previous predictions. Numbers by code; cites ids; no view; never grades.",
 "params":{"question":"context|post_mortem","text":"","reason":"ambiguous|volume","decision_ids":[]},
 "cost_hint":"≤4 sessions a week"}
```

- `predictor.children`: add `scoreboard` (P2) and `memory_analyst` (P4).
- `read_tools`:
  - add `get_prediction` (P1);
  - add `store_as_of` and `open_items` (P2);
  - add `last_run` (P3), owned by human; the runtime limits it to the calling specialist;
  - `get_report` and `get_finding` now read "as of the run's cutoff".
- `write_tools`: `write_opinion` gets `stage`; decision writes also write `snapshot@1`.
- The last rule's fact list becomes: "prices, memory, get_prediction, store_as_of (past cutoffs), scoreboard, open_items, its paper account".
- New rules: "Every read passes the gate." and "No open call before the blind view."

**Other registries:**
- **categories.json:** add `memory.review`.
- **vocabularies.json:**
  - add `pattern` to `finding_types`;
  - add new lists `opinion_stage` and `view_status`;
  - add `pass` [surface, deep] and `change_size` [none, minor, major] (Idea 6, accepted 30 Oct 2026);
  - reuse `memory_record` as the evidence kind;
  - extend `registry.schema.json` to cover the new lists.
- **problems.json:**
  - errors: `NOT_AVAILABLE_AT_CUTOFF`, `RECORD_LOCKED_UNTIL_BLIND`;
  - warnings: `CITATION_MISMATCH`, `ANECDOTE`, `DEFERRED_BUDGET`, `LEAK_SUSPECTED`.
- **extensions.json:** `memory/sample@1`, owned by `memory_analyst`, on findings, with fields {n, n_ind, raw, prior, k, shrunk, interval95, record_ids[]}. Here shrunk = (raw × n_ind + k × prior) / (n_ind + k), and prior is the base rate as of the cutoff (added when built, so shrunk can be recomputed).

**Schemas:**
- `report/1.1` (additive): `stored_at` (for older Reports, equal to `created_at`), `opinion_stage` (default `final`), `continuity`.
- `records/1.0`: an envelope {as_of, items[{record_type, record_id, content_hash, stored_at, body}], problems}.
- `snapshot/1.0` (ids `snp_`):
  - the stage-1 and stage-2 pack hashes;
  - `seen[{report_id, content_hash, signals, digest_builder_version}]`;
  - `read_ids`;
  - the lessons in force;
  - `blind_view_ref`;
  - the model, the Claude Code version and file hashes.
- `prediction/1.0`: the ARCH §3 and DESIGN §3 fields, plus `snapshot_ref` and the journal fields.
- Also new:
  - `lesson/1.0` and `invalidation/1.0`;
  - `digest/1.1`, with `BUILD_DIGEST_VERSION`;
  - `case/1.0` (`case@1`) and `case_event/1.0` (`case_event@1`), from Idea 7 (accepted 30 Oct 2026). Their registry, schema and test changes are listed in [research 11](11-idea7-cases.md) §10.
- Agent spec: `memory_scope` takes [none, self].
- Run events: add `blind_view` and `reveal`.

**Docs:**
- SCH §1 line 42: drop "and `memory`".
- ARCH L3: Memory P1, continuity P3, analyst P4.
- Delete "notebook across cycles" in ARCH §4.2, L3 and §7 5.3.
- DESIGN §1.1: replays gate on `stored_at`.
- Generate LESSONS.md from the lesson records.
- Use the term "decision snapshot": DESIGN §3's "snapshot" means a database copy.
- Refresh TOOLS.md.

## 10. Tests to add

**Contract tests:**
1. A same-root child Report is readable; a later cycle's Report is refused by id; a replay can read its own children.
2. A live run's read set is unchanged whether or not a replay or test ran first.
3. A backfilled row with `available_at` < T < `stored_at` is invisible at T.
4. `scoreboard` at T is unchanged when later outcomes are added.
5. Stage 1 reads no open decision, account, case or other-run `predictor` record; the blind Receipt comes before `reveal`.
6. Every scored decision has a matching `snapshot_ref`; decision hashes never change.
7. Post-mortem step 1 reads nothing stored after `written_at`; its Receipt comes before any outcome read.
8. memory_analyst:
   - has no view;
   - its numbers recompute;
   - its cited ids resolve;
   - a `pattern` without `sample` fails;
   - a `pattern` below `n_ind` 10 without `ANECDOTE` fails.
9. Agent Reports have no children; `derived_from` into `builds_on` is allowed; `carried` outside the flat band fails.
10. A `correction` without earlier evidence fails.
11. Watch tests match the schema; no string is ever evaluated.
12. No resume across runs; `autoMemoryEnabled` is false; no `memory:` frontmatter.
13. Requests match the template; naming an open call raises `LEAK_SUSPECTED`.
14. The one-owner check passes with `memory.review`.
15. Digests carry their build version; the pack obeys `signals`.

**Harness checks:**
- blind vs final Brier, and stickiness, counted by `n_ind`;
- the analyst's A/B arms;
- the replay read-set test, on fact-reader reads only;
- replays dated before the model's training cutoff are left out of skill scores.

## 11. Review log

C = consistency review, F = failure-modes review. Each finding was checked against the repo files it cites.

| Finding | Verdict | Why / change |
|---|---|---|
| C1, F1: gate blocks the cycle's own Reports | Accepted | Verified: in p1-predictor, the children were stored 1–2 s after as_of. Added the same-root rule |
| C2: a tool giving a scored view | Accepted | The analyst has no view (option b), so the composite confidence cap is unaffected |
| C3: surface Report pins a child | Accepted | Linked through `builds_on` only |
| C4: crossed-out card kept silently | Accepted | `store_as_of` for past cutoffs; today's sources → Q1 |
| C5, F5: duplicate base and hit rates | Accepted | Dropped outside_view and own_record; one function each |
| C6: not a one-job agent | Accepted | Narrowed to context; Learning reviewer kept |
| C7: read tools with no contract | Accepted | `records@1`; scores served as a Report |
| C8: market voices cut off from forecaster records | Accepted | Own row in the matrix |
| C9, F2: blind lock leaks | Accepted | Two-stage pack, wider lock |
| C10: blind and final not told apart | Accepted | `opinion_stage` |
| C11, F6: n counts overlapping calls | Accepted | `n_ind` everywhere; calls are daily (ARCH 1.4) |
| C12: base-rate series mismatch | Accepted (moot) | outside_view removed; the `base_rate` owner must use the reference series or label a proxy |
| C13: Idea 6 treated as settled | Accepted | Idea 6 fields made conditional; runtime picks the pass. Since 30 Oct they are in (decision 3) |
| C14, F14: budget doesn't add up | Accepted | 4-session plan; retired by default. Rejected F14's "few calls a month" premise: calls are daily |
| C15: LLM verdict | Accepted | Only code sets labels |
| C16: probability pushed past `signals` | Accepted | No view; the pack obeys `signals` |
| C17: lesson rules | Accepted | `inv_` records; three kinds of basis; approval → Q4 |
| C18: registry conventions | Accepted | Key pattern fixed; `memory_record` reused; digest@1.1 |
| C19: `since` duplicates a tool | Accepted | No prices in `since` |
| C20: `last_run` has many owners | Accepted | One platform tool |
| C21: small slips | Accepted | All four fixed |
| C22: map overlaps | Accepted, changed | Label anchored `end`; no analyst arrow; card is phase 4, so it isn't dimmed |
| F3: post-mortem sees the outcome | Accepted, changed | as_of = the decision's `written_at`, not its cutoff (the pinned Reports were stored after the cutoff) |
| F4: replays pollute memory | Accepted | Live-only filter, separate store |
| F7: a second decision-maker | Accepted | No view, never in a pack, no proposals |
| F8: specialists anchor on old views | Accepted | Flat-band carry rule, blind audit |
| F9: snapshot only on predictions | Accepted | Snapshot on every scored decision |
| F10: backfill publish times | Accepted | Gate on `stored_at` |
| F11: scores not as of the cutoff | Accepted | Computed on demand |
| F12: cases edited in place | Accepted, applied 30 Oct | A case is a write-once `case@1`; every later change is an append-only `case_event@1` ([research 11](11-idea7-cases.md)) |
| F13: free text leaks the open call | Accepted | Template Requests, plus a flag |
| F15: session memory | Accepted | No-resume rule |
| F16: watch formulas | Accepted | Structured tests |
| F17: own_record blocked | Accepted (moot) | own_record removed |
| F18: circular `ask` rule | Accepted | Dry-run count, `ambiguous` reason |
| F19: misses relabelled as corrections | Accepted | Cheap code check |
| F20: P1 too heavy | Accepted | Extras moved to P2 |

## 12. Open questions for the user

**Answered 30 Oct 2026:** "go with the recommendations and apply it". So 1 (a), 2 (a), 3 (a) and 4 (c). The decisions are at the top of this note. The questions are kept as they were asked.

1. **Should the orchestrator read *today's* raw sources itself from phase 3?**
   - (a) **Recommended:** no, only past cutoffs through `store_as_of`. This keeps one owner per question.
   - (b) Yes, capped per cycle.
   - (c) Neither: snapshots only, no reading of raw sources.
2. **When does the Memory specialist start?**
   - (a) **Recommended:** phase 4, so its test starts early.
   - (b) Phase 5.
   - (c) Phase 3.
3. **Do you accept Idea 6 (surface and deep passes)?**
   - (a) **Recommended:** yes, with the runtime choosing the pass, plus blind audits.
   - (b) Always deep, which costs more plan usage.
   - (c) Decide after phase 3.
4. **Who approves lessons?**
   - (a) You approve each one, as producers.json says today.
   - (b) A grader approves and you have a 3-day veto (D16).
   - (c) **Recommended:** (a) until phase 5, then (b).

---

## Appendix A: research on memory for LLM agents

#### Bottom line

- **Split the job the same way the project already splits facts from analysis.**
  - Looking up an exact past item goes **direct** to the orchestrator. Examples: prediction #N, the Reports it was pinned to (its "snapshot"), how it turned out, and the open cases. Code does this in milliseconds and it costs no plan usage.
  - Finding **patterns** across many past predictions is analysis. It goes to a **Memory specialist**: a producer that owns the existing `memory` category, only reads, and cites the record ids and hashes behind every claim.
- **Each agent writes only its own memory, and everyone can read it.** No study I found shows that one big shared memory that every agent edits works well. What does work is this: one writer per memory, readers on a filtered view, and one shared record that nobody can edit.
- **Most memory failures are about time and about storing too much.** A lesson must only become visible after its outcome was known. Wrong entries get marked invalid rather than deleted. Only entries checked against real outcomes are kept.

#### System by system

**FinMem** (Stevens, 2023)
- **What it does:** Memory in three layers, each fading at its own speed (about 14, 90 and 365 days). Items are ranked by recency + relevance + importance. Items that helped a decision move to a deeper layer and last longer.
- **Evidence:** Weak. The test was about 6 months on 5 stocks. In the ablation that varies how many memories to fetch (K = 1, 3, 5, 10), more is not steadily better: K=10 gave the highest return, K=5 the smallest drawdown. FINSABER (KDD 2026) found the advantages of FinMem-style agents shrink sharply over 20 years and wider stock sets.
- **Repo:** MIT, 968★. A `.env` file is tracked in the repo. Last activity UNVERIFIED.
- **Borrow:** Let memory fade at a speed tied to the horizon (1–2-week swings vs slow macro cases). Raise the weight of items that were actually used.
- **Avoid:** Importance scores drawn at random. Training on next-day prices.

**TradingAgents** (Tauric Research)
- **What it does:** In v0.2.4 (2026-04-25) it replaced per-agent memory with **one persistent decision log**. A later run "settles" each decision once its holding period ends: it records the realised return, alpha against a benchmark, and a one-paragraph reflection. Only the Portfolio Manager reads this memory.
- **The key fix (v0.4.0, 2026-08-31):** Memory had been returning lessons regardless of date. Now a historical run "only sees lessons resolved by the trade date".
- **Evidence:** The paper's backtest covered only 3 months (Jan–Mar 2024), with Sharpe ratios of 5.6–8.2, which the authors themselves call above the expected range. Treat it as a design pattern, not proof.
- **Repo:** Apache-2.0, about 118k★, active (v0.7.1, 2026-10-27).
- **Borrow:** Almost all of it. The log is close to our Prediction → Checks engine → reflection flow. Only the decision-maker reads memory. Lessons are filtered by when their outcome became known.

**FinCon** (NeurIPS 2024)
- **What it does:** Each analyst keeps private working and procedural memory, with a fade rate suited to its data source. The manager alone keeps episodic memory (past actions, profit and loss, beliefs). After an episode, a risk component compares a better and a worse episode, updates the "beliefs", and sends them only to the agents that need them.
- **Evidence:** In the ablation, removing belief updates on GOOG drops cumulative return from 25.1% to −11.9%. These are single runs over an 8-month test.
- **Repo:** MIT, 70★. The full system is not released.
- **Borrow:** Private analyst memory plus manager-only episodic memory. Selective distribution of lessons.
- **Avoid:** Re-running the same historical period many times. That overfits, and the LLM may already know that history from training.

**FinAgent** (2024)
- **What it does:** A separate memory for market intelligence, low-level reflection and high-level reflection. Each module writes a **dedicated retrieval query** instead of reusing its own summary. Retrieval is typed (short- vs long-term impact, bullish vs bearish, and so on).
- **Evidence:** The 92% return is the authors' own 7-month backtest. In their ablation, adding the tools *hurt* crypto results.
- **Repo:** UNVERIFIED.
- **Borrow:** Typed retrieval: "same situation", "same category", "opposite outcome".

**Generative Agents** (2023)
- **What it does:** Ranks memories by recency (decay 0.995), importance (1–10, rated by the LLM) and relevance. Reflections are triggered when importance adds up past a threshold, and they **store pointers to the memories they cite**.
- **Evidence:** The ablation (full system 29.9 vs 26.9 without reflection) measures how *believable* the agents seemed to 100 human raters, not accuracy. Failure modes seen: memories not retrieved, embellished, or replaced by the model's general world knowledge.
- **Borrow:** Every reflection must cite record ids.

**MemGPT / Letta**
- **What it does:** Memory in tiers, like an operating system: a small working context in the prompt, plus recall and archival storage the agent edits itself through function calls. Letta today keeps memory as git-tracked files ("MemFS"), and background "dreaming" subagents consolidate lessons after the work is done.
- **Shared-memory guidance:** Letta's docs say "multiple agents doing `memory_rethink` on the same block simultaneously leads to lost updates". They recommend that one agent owns heavy edits while others only append. Memory blocks are now marked legacy.
- **Repo:** Apache-2.0. letta has 25.3k★; active development moved to letta-code (3.7k★). Dates UNVERIFIED.
- **Borrow:** Do consolidation in the background, after a run, not in the middle of it. Keep memory versioned. One writer per memory.
- **Avoid:** Agents freely editing their own memory with no audit trail.

**Mem0**
- **What it does:** An LLM picks ADD, UPDATE, DELETE or NOOP for each new fact. The graph variant marks contradicted facts *invalid* instead of deleting them.
- **Evidence:** In its own paper, simply giving the model the full history scored *higher* (72.9 vs 66.9). Mem0's advantage is cost: 91% lower p95 latency and over 90% fewer tokens. Letta disputed Mem0's numbers for MemGPT and showed a plain file-search agent scoring 74.0%.
- **Since April 2026:** "ADD-only … nothing is overwritten."
- **Repo:** Apache-2.0, 68k★, active.
- **Borrow:** Append-only storage plus invalidation.
- **Avoid:** Trusting vendor benchmarks.

**LangMem / LangGraph**
- **What it does:** Splits memory into **semantic** (facts), **episodic** (past experiences with their reasoning) and **procedural** (how to behave). Memory can be written on the "hot path" (during the reply) or in the background. Namespaces scope memory per user or per agent. A "profile" holds current state; a "collection" holds an open-ended set of records.
- **Repo:** MIT, 1.7k★. Activity UNVERIFIED.
- **Borrow the mapping:**
  - semantic = the Registries and the Knowledge graph
  - episodic = past predictions, with their circumstances and outcomes
  - procedural = approved lessons and playbooks

**A-MEM** (NeurIPS 2025)
- **What it does:** Zettelkasten-style linked notes. New notes **rewrite older ones** ("memory evolution").
- **Repo:** MIT, 1.2k★. Every add costs extra LLM calls.
- **Borrow:** Links between records: case ↔ predictions ↔ reports.
- **Avoid:** Rewriting old notes. That breaks write-once.

**Reflexion** (2023)
- **What it does:** Stores spoken-style self-reflections in an episodic buffer that guides later attempts.
- **Evidence:** 91% on the HumanEval coding benchmark, where unit tests give a reliable feedback signal.
- **Borrow:** Reflect only *after* an outcome has been scored.

**Anthropic memory tool and context guidance**
- **What it is:** The memory tool is a client-side `/memories` directory with view, create, str_replace, insert, delete and rename. The API adds "ALWAYS VIEW YOUR MEMORY DIRECTORY BEFORE DOING ANYTHING ELSE" to the prompt.
- **Anthropic's own advice:** Cap file sizes, "periodically delete memory files that haven't been accessed in a long time", and guard against path traversal.
- **Evidence:** "+39%" when combined with context editing, on an *internal* agentic-search eval (not independently checked).
- **Context-engineering guidance:**
  - Fetch "just-in-time" using lightweight identifiers. A hybrid of preloading and fetching suits finance.
  - Subagents should return 1,000–2,000-token summaries.
  - Multi-agent systems use about 15× the tokens of a chat. They are a poor fit where agents need shared context.

**Claude Code subagents**
- **What they offer:** Frontmatter `memory: user|project|local` gives a subagent its own `.claude/agent-memory/<name>/` folder. The first 200 lines or 25KB of `MEMORY.md` are loaded, and the subagent is told to curate the file if it grows past that. Read, Write and Edit are enabled automatically.
- **Isolation:** Each subagent starts with a fresh context. The main conversation's memory is not loaded into it.
- **Borrow:** Give each specialist a capped `MEMORY.md` index.
- **Avoid:** Treating those files as the record. They can be edited and carry no `available_at`, so replays could see the future. Keep the canonical notebook entries in the store and regenerate the file from them.

**Other directly relevant work**
- **MIRIX:** Six memory-manager agents plus a meta-manager route *writes*. The chat agent *reads directly*. Full context still beat it (87.5 vs 85.4).
- **G-Memory** (NeurIPS 2025): A shared memory for multi-agent systems in three levels (insights, queries, interactions), with retrieval tailored to each agent's role.
- **Collaborative Memory** (ICML 2025): Private and shared memory tiers, immutable provenance on every fragment, and filtered reads per agent.
- **Memory-R1:** An "answer agent" narrows 60 retrieved memories down to the relevant one.
- **Cognition:** Summaries passed between agents lose information. Share full traces where it matters.

#### (a) Private vs shared memory

What works is **private writing and shared reading, with exactly one writer per memory**:
- Letta: one owner, others append only.
- Collaborative Memory: tiers plus provenance.
- FinCon: analysts private, episodic memory with the manager only.
- TradingAgents went the other way: from per-agent memory to **one shared decision log that only the final decision-maker reads**.

For us:
- Each specialist writes only its own notebook: its last deep Report plus its notes, which fits the one-owner-per-category rule.
- The orchestrator can read every notebook.
- The truly shared layer is the immutable record (Predictions, Reports, outcomes, cases), which no agent edits.
- Lessons become shared only after approval (D16).

#### (b) Memory agent vs direct tools

I found **no head-to-head study** (UNVERIFIED gap). The indirect evidence points one way:
- A plain agent with search tools beat purpose-built memory pipelines (Letta).
- When everything fits, the full history beats memory systems (Mem0, MIRIX).
- Subagents pay off when a lot of reading would otherwise flood the decision-maker's context, but they cost tokens and lose detail when they summarise (Anthropic, Cognition).

Recommendation:

**Direct, as code tools for the orchestrator:**
- `get_prediction(id)`
- the pinned snapshot (the Report hashes the prediction was pinned to, plus the Digest it saw)
- the outcome and its score
- open cases
- the specialists' notebooks

**Memory specialist, only when:**
- the question spans many records, or more than a set token budget;
- it is ambiguous, like "when did we last see a setup like this, and what happened?";
- it is the scheduled weekly review.

**Rules for the Memory specialist:**
- It only reads.
- It obeys `as_of`.
- It returns findings that cite prediction ids and content hashes, so the orchestrator can check any of them directly.
- It runs on deep passes, not every cycle, to save plan usage.
- The context builder's code-made memory digest covers the everyday case.

#### (c) Stale or wrong memories, and bloat

- **Time-gating:**
  - Lessons only become visible after their outcome was resolved (TradingAgents v0.4.0).
  - Zep's two timelines, "when it was true" and "when we stored it", match our `as_of` / `available_at` exactly.
  - Withdrawing a lesson means adding an invalidation record, not editing the old one.
- **Store only what was verified:** Storing every experience did *worse* than a fixed memory. Mistakes get copied forward, and errors from an LLM judge spread. Selective adding plus deleting gained about 10 points on average ("experience-following" study). So promote lessons from scored outcomes (Brier score), not from an LLM's opinion.
- **Pruning:**
  - Delete records that are rarely retrieved, and records with poor results once they have been used several times.
  - Memory fades over time (FinMem).
  - Expire files nobody reads, and cap sizes (Anthropic, Claude Code's 200 lines / 25KB).
- **Every reflection cites its evidence** (Generative Agents), so it can be checked mechanically.
- **Keep how many memories get fetched small and tuned.** More is not always better (FinMem's K ablation).
- **Measure memory on vs off** in the harness. Published gains are short-window results run by the authors themselves (FINSABER).

#### Sources
- FinMem: https://arxiv.org/html/2311.13743v2 · https://github.com/pipiku915/FinMem-LLM-StockTrading
- FINSABER: https://arxiv.org/abs/2505.07078
- TradingAgents: https://github.com/TauricResearch/TradingAgents · https://tauricresearch.github.io/TradingAgents/CHANGELOG.html · https://arxiv.org/html/2412.20138
- FinCon: https://arxiv.org/html/2407.06567v3 · https://github.com/The-FinAI/FinCon
- FinAgent: https://arxiv.org/html/2402.18485
- Generative Agents: https://arxiv.org/html/2304.03442
- MemGPT / Letta: https://arxiv.org/html/2310.08560 · https://github.com/letta-ai/letta · https://github.com/letta-ai/letta-code · https://docs.letta.com/v1-sdk/memory/shared-memory/index.md · https://docs.letta.com/guides/agents/architectures/sleeptime · https://www.letta.com/blog/benchmarking-ai-agent-memory
- Mem0: https://arxiv.org/html/2504.19413 · https://github.com/mem0ai/mem0
- LangMem: https://langchain-ai.github.io/langmem/concepts/conceptual_guide/ · https://github.com/langchain-ai/langmem
- A-MEM: https://arxiv.org/abs/2502.12110 · https://github.com/agiresearch/A-mem
- Reflexion: https://arxiv.org/abs/2303.11366
- Anthropic: https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool · https://claude.com/blog/context-management · https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents · https://www.anthropic.com/engineering/multi-agent-research-system
- Claude Code subagents: https://code.claude.com/docs/en/sub-agents
- MIRIX: https://arxiv.org/html/2507.07957v1
- G-Memory: https://arxiv.org/pdf/2506.07398
- Collaborative Memory: https://arxiv.org/abs/2505.18279v1
- Memory-R1: https://arxiv.org/html/2508.19828v5
- Experience-following study: https://arxiv.org/html/2505.16067v1
- Zep: https://arxiv.org/html/2501.13956
- Cognition: https://cognition.com/blog/dont-build-multi-agents

Project files read (read-only): /home/user/gold-paper-trading/docs/CONCEPT.md (Idea 8 placeholder at line 328), /home/user/gold-paper-trading/docs/ARCHITECTURE.md (L3 row), /home/user/gold-paper-trading/contracts/registry/producers.json (the existing `memory` tool producer and `remember`).

---

## Appendix B: research on how forecasters use their own history, and the LLM risks

#### The short answer

- **Your own track record is the smallest dataset you have.** With a few predictions a month, patterns in past calls stay statistically meaningless for years. Base rates ("how often does gold move like this?") should come from decades of market price history, worked out by code. Your own record should be used mainly to *grade* the forecaster, not to *teach* it.
- **Showing an LLM its own earlier prediction measurably makes it more stubborn.** In one experiment, models changed their mind 32.5% of the time when their first answer was hidden and only 13.1% when it was shown. The effect vanished when the same answer was labelled as coming from another model ([Kumaran et al. 2025](https://arxiv.org/html/2507.03120v1)). So the orchestrator should form its view **first**, and only then see the old one.
- **An LLM summarising its own past is a weak judge of it.** LLMs rate their own writing above others' ([Panickssery et al. 2024](https://papers.nips.cc/paper_files/paper/2024/hash/7f1f0218e45f5414c79c0679633e47bc-Abstract-Conference.html)). Without outside feedback they don't reliably fix their own reasoning, and sometimes make it worse ([Huang et al. 2023](https://arxiv.org/abs/2310.01798v1)). Grades must come from the scoreboard, which is code.
- **This supports the user's split.** Direct store reads (exact past records, snapshots, scores) are "facts" and are safe. The Memory specialist is where the risk sits, so it should be mostly code with a thin LLM narrator, and it should be **scored like any other forecaster**.

#### 1. What good forecasters do with their own history

**A decision journal, written before the outcome.** Tetlock's commandment "Learn from Failure and Success" says to "keep score with a decision journal" and to review successes too, to separate skill from luck ([fs.blog summary](https://fs.blog/ten-commandments-for-superforecasters/)). Annie Duke calls judging a decision by how it turned out "resulting". Her fix is to write down what you knew *at the time*, because memory rewrites itself after the fact (UNVERIFIED wording, from secondary sources: [coaching PDF](https://coachingforleaders.com/wp-content/uploads/free/annie-duke-how-to-decide.pdf), [Rekhi summary](https://www.sachinrekhi.com/thinking-in-bets-annie-duke)). Your write-once, hash-pinned Predictions and Reports already do the hardest part.

**Start from the outside view, then adjust.** Superforecasters ask "how often do things of this sort happen in situations of this sort?" ([fs.blog](https://fs.blog/ten-commandments-for-superforecasters/)). Reference-class forecasting means: pick a class of similar past cases, take their spread of outcomes, then place the current case inside that spread. The class must be "broad enough to be statistically meaningful but narrow enough to be truly comparable" ([Wikipedia](https://Www.Wikipedia.org/wiki/Outside_view); [PMI on Flyvbjerg](https://www.pmi.org/learning/library/nobel-project-management-reference-class-forecasting-8068)). The Good Judgment Project credited training in reference classes with better accuracy ([Mellers et al. 2014](https://escholarship.org/content/qt4rg4n9vr/qt4rg4n9vr_noSplash_4ff67e56b3dac616e0163b75090705e6.pdf)). A 2024 reanalysis questions the training and teaming effects ([Psychological Science 2024](https://www.psychologicalscience.org/journals/psychological-science/09567976241266481/)).

**Analogs ("the nearest past situations") have a known weakness.** Lorenz found "numerous mediocre analogues but no truly good ones". Most weather centres dropped pure analog forecasting and now use analogs mainly as ensembles or for downscaling ([Lorenz discussion, arXiv 1210.6758](https://arxiv.org/pdf/1210.6758)). Case-based reasoning runs a cycle of retrieve, reuse, revise, retain ([Aamodt & Plaza 1994](https://www.doi.org/10.3233/AIC-1994-7104)). The *revise* step, checking the old solution against reality, is the one that matters here. The lesson: show a **distribution** over several neighbours, never one "this is just like March" story.

**Small samples need shrinkage.** Efron and Morris showed that pulling each early-season batting average toward the group average predicted the rest of the season better than the raw averages ([1977 article](https://Www.Gwern.net/doc/statistics/bayes/1977-efron.pdf); details UNVERIFIED beyond secondary summaries). In plain terms, "3 out of 4 right" is mostly luck until proven otherwise. With a prior worth 10 calls at a 50% base rate, 3/4 becomes (3+5)/(4+10) = 57%, not 75%.

**Score against a no-skill baseline.** The Brier skill score is 1 − BS/BS_ref. The usual reference is climatology (the long-run frequency of the event), and a negative score means worse than the baseline ([Wikipedia](https://en.wikipedia.org/wiki/Brier_score); [AMS glossary](https://glossary.ametsoc.org/wiki/skill/)). Persistence (assume the recent move continues) is the other common baseline ([ForecastWatch](https://forecastwatch.com/?p=1996)). With few forecasts, the skill score itself is **biased** and needs error bars ([Bradley, Schwartz & Hashino 2008](https://iro.uiowa.edu/esploro/outputs/journalArticle/Sampling-Uncertainty-and-Confidence-Intervals-for/9983991990102771)). Your research note 06 already uses Brier improvement over the base rate with Newey-West errors, which correct for overlapping prediction windows. That note assumed one forecast per session. At a few predictions a month, detecting a real edge takes longer still.

#### 2. LLM-specific risks

**Look-ahead through the model's own training.** A model "cannot be trusted for economic forecasts during periods covered by their training data". Telling it to ignore later knowledge doesn't work, and masking names and dates fails because it rebuilds them from context. After the training cutoff, the authors saw no recall ([Lopez-Lira, Tang, Zhu 2025](https://arxiv.org/abs/2504.14765)). Gao, Jiang and Yan measure memorisation and find it inflates apparent accuracy before the cutoff but not after ([arXiv 2512.23847](https://arxiv.org/abs/2512.23847)). ForecastBench avoids this by only asking about events unresolved when the forecast is made ([ICLR 2025](https://proceedings.iclr.cc/paper_files/paper/2025/file/ea74e45a229dac70b5b63b28d8934db6-Paper-Conference.pdf)).

**Look-ahead through the memory store.** Halawi et al. treat the retrieval date as the "simulated date" of a forecast. They rejected one retrieval schedule because it "would leak information", since the retrieval date depended on when the question resolved ([arXiv 2402.18563](https://arxiv.org/html/2402.18563v1)). Overlapping outcome windows leak too. Purging and embargo, a standard fix in finance, drop training cases whose outcome windows overlap the test case ([Wikipedia: purged CV](https://en.wikipedia.org/wiki/Purged_cross-validation)). For you, this means post-mortems, lessons and case updates written *after* a cutoff must be invisible to any cycle or replay at that cutoff.

**Anchoring and self-consistency.** Beyond the 32.5% vs 13.1% result above, the same models overreact to contrary advice, which departs from normal Bayesian updating ([Kumaran et al.](https://arxiv.org/abs/2507.03120)). A single-author preprint reports that confidence drifts when a model builds on its own earlier turns, in a direction that depends on the model ([arXiv 2603.01239](https://arxiv.org/abs/2603.01239); weak evidence). Anchoring on hints persisted even with chain-of-thought and reflection ([arXiv 2412.06593](https://arxiv.org/pdf/2412.06593)).

**Confirmation loops in agent memory.** Agents copy the outputs of retrieved similar memories ("experience-following"). Errors in memory spread and grow when new outputs are stored again. The fix is "selective addition": store only quality-checked records. They also warn that a plain LLM used as the quality checker can make things worse ([Xiong et al., ACL 2026](https://aclanthology.org/2026.acl-long.27/)). Together with self-preference and failed self-correction (Panickssery; Huang), this means a Memory agent grading the orchestrator's past from its own summaries can reinforce errors.

**Protocols that reduce these risks:**
- *Independent judgments first, then combine* (Kahneman's Mediating Assessments Protocol, with "estimate-talk-estimate" and sequenced information; [summary](https://www.theuncertaintyproject.org/tools/the-mediating-assessments-protocol)).
- *Outcome masking*: hide results until the process has been judged.
- *Pre-registration*: write the rule and the test before seeing results (as ForecastBench does by construction).

#### 3. Recommendations for this system (each has a check)

1. **The store reader for the orchestrator is a fact tool, built in code.** It returns its own past Predictions by id, the Digest pinned by content_hash, and scoreboard rows, all filtered by `available_at <= as_of`. *Check:* a contract test that every item a cycle receives meets that rule, including lessons, post-mortems and case updates.
2. **Post-mortems and lessons are new write-once records, never edits to the prediction.** *Check:* a prediction's hash never changes after it is written, and a replay at as_of T never sees a post-mortem written after T.
3. **Blind first, then reveal.** On a follow-up cycle the orchestrator writes `p_blind` from today's Digest, then sees its earlier call, then writes `p_final`. *Check:* both are stored, and the scoreboard reports Brier for each. If `p_final` doesn't beat `p_blind` over time, showing the old call isn't helping.
4. **Show past calls neutrally**, as "Prediction prd_… (cutoff 2026-10-12)", not "your earlier view". That this helps here is UNVERIFIED and inferred from Kumaran et al. *Check:* an A/B test in the harness.
5. **The Memory specialist is the outside-view forecaster.** For the same event it emits a base-rate probability from **market history** (decades of daily gold and PKR data, computed by code), plus the spread of its k nearest analogs (e.g. k = 20) with their distances. It never offers "the one best analog". *Check:* it is scored as its own forecaster, and the orchestrator's adjustment is measured as Brier(orchestrator) − Brier(memory).
6. **Every rate taken from your own history is computed by code, shrunk, and shown with n.** *Check:* the output contract rejects a pattern without `n`, a raw rate, a shrunk rate and an interval. Below an agreed n (say 10 resolved calls), it may only be labelled "anecdote".
7. **Analogs are retrieved by features, not by outcome.** The k nearest are returned whether or not they worked out, so disconfirming cases appear. *Check:* retrieval is code with a logged query, and the agent cannot filter results.
8. **Grades come only from the scoreboard.** The Memory agent narrates; it never grades. Only resolved, scored records become lessons (selective addition). *Check:* a lesson needs a scoreboard reference.
9. **Pre-register patterns as lessons**, each with a rule, an expiry and a forward test against "no lesson" (you already plan this as D16). Purge overlapping windows when testing a lesson. *Check:* the lesson record holds the test rule before its first use.
10. **Post-mortem in two steps.** First, review the pinned snapshot and the pre-stated "what would prove me wrong" with the outcome hidden. Then reveal the outcome and score, and label the result: good process with bad luck, bad process, or information not yet available (the store's timestamps prove which). Do this for wins too. *Check:* the process verdict is timestamped before the outcome is attached. At a few calls a month, the cost is small.
11. **Replays before the running model's training cutoff test plumbing only.** *Check:* the harness records the model id and cutoff and leaves pre-cutoff replays out of skill scores.
12. **Add journal fields at write time:** the outside-view starting probability, the reason for adjusting away from it, and signposts that would change the call. *Check:* the Prediction schema requires them.

#### Sources
- https://arxiv.org/html/2507.03120v1 ; https://arxiv.org/abs/2507.03120
- https://papers.nips.cc/paper_files/paper/2024/hash/7f1f0218e45f5414c79c0679633e47bc-Abstract-Conference.html
- https://arxiv.org/abs/2310.01798v1
- https://fs.blog/ten-commandments-for-superforecasters/
- https://coachingforleaders.com/wp-content/uploads/free/annie-duke-how-to-decide.pdf
- https://www.sachinrekhi.com/thinking-in-bets-annie-duke
- https://Www.Wikipedia.org/wiki/Outside_view
- https://www.pmi.org/learning/library/nobel-project-management-reference-class-forecasting-8068
- https://escholarship.org/content/qt4rg4n9vr/qt4rg4n9vr_noSplash_4ff67e56b3dac616e0163b75090705e6.pdf
- https://www.psychologicalscience.org/journals/psychological-science/09567976241266481/
- https://arxiv.org/pdf/1210.6758
- https://www.doi.org/10.3233/AIC-1994-7104
- https://Www.Gwern.net/doc/statistics/bayes/1977-efron.pdf
- https://en.wikipedia.org/wiki/Brier_score
- https://glossary.ametsoc.org/wiki/skill/
- https://forecastwatch.com/?p=1996
- https://iro.uiowa.edu/esploro/outputs/journalArticle/Sampling-Uncertainty-and-Confidence-Intervals-for/9983991990102771
- https://arxiv.org/abs/2504.14765
- https://arxiv.org/abs/2512.23847
- https://proceedings.iclr.cc/paper_files/paper/2025/file/ea74e45a229dac70b5b63b28d8934db6-Paper-Conference.pdf
- https://arxiv.org/html/2402.18563v1
- https://en.wikipedia.org/wiki/Purged_cross-validation
- https://arxiv.org/abs/2603.01239
- https://arxiv.org/pdf/2412.06593
- https://aclanthology.org/2026.acl-long.27/
- https://www.theuncertaintyproject.org/tools/the-mediating-assessments-protocol

Local files read (read-only): /home/user/gold-paper-trading/docs/research/06-power-simulation.md, /home/user/gold-paper-trading/docs/PLAN.md, /home/user/gold-paper-trading/docs/SCHEMA.md, /home/user/gold-paper-trading/contracts/registry/forecasters.json, /home/user/gold-paper-trading/contracts/registry/metrics.json. No code repositories are recommended.
