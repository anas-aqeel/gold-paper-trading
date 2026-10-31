# The output schema

Draft v0.4 · 30 Oct 2026 (open cases: §17, from [research 11](research/11-idea7-cases.md), accepted 30 Oct) · v0.3 · 30 Oct 2026 (memory: §16, from [research 10](research/10-idea8-memory.md), accepted 30 Oct) · v0.2 · 29 Oct 2026 · Turns your Idea 5 ([CONCEPT.md](CONCEPT.md)) into a contract. Based on [research 09](research/09-output-schema-way-of-working-logging.md). Revised after a five-lens adversarial review (§14).

**The rule:** every tool and every agent that gives the predictor information returns **one shape, the Report**.
- Where and how a producer reads can change as often as we like. **What comes out never changes.**
- So the predictor, later the orchestrator, is never rebuilt.

| File | What it is |
| --- | --- |
| [`contracts/report/1.0/report.schema.json`](../contracts/report/1.0/report.schema.json) | **Report**: what every reading tool and agent returns |
| [`contracts/report/1.0/llm-output.schema.json`](../contracts/report/1.0/llm-output.schema.json) | The small part a model fills in. Code fills the rest. |
| [`contracts/digest/1.0/digest.schema.json`](../contracts/digest/1.0/digest.schema.json) | **Digest**: the short view of a Report that a model actually reads |
| [`contracts/request/1.0/request.schema.json`](../contracts/request/1.0/request.schema.json) | **Request**: the one way to ask any producer |
| [`contracts/request/1.0/tool-input.schema.json`](../contracts/request/1.0/tool-input.schema.json) | The part of a Request a model types |
| [`contracts/receipt/1.0/receipt.schema.json`](../contracts/receipt/1.0/receipt.schema.json) | **Receipt**: what writing tools return |
| [`contracts/report/1.1/report.schema.json`](../contracts/report/1.1/report.schema.json) | Report 1.1: adds `stored_at`, `opinion_stage` and the continuity block (§16.1) |
| [`contracts/report/1.1/llm-output.schema.json`](../contracts/report/1.1/llm-output.schema.json) | The model's part of a 1.1 Report: adds `view_status`, `change_size` and watch items |
| [`contracts/digest/1.1/digest.schema.json`](../contracts/digest/1.1/digest.schema.json) | Digest 1.1: adds the builder version and the continuity line (§9) |
| [`contracts/records/1.0/records.schema.json`](../contracts/records/1.0/records.schema.json) | **Records**: what the exact-fact readers return (§16.5) |
| [`contracts/snapshot/1.0/snapshot.schema.json`](../contracts/snapshot/1.0/snapshot.schema.json) | **Decision snapshot**: what the model saw for a scored decision (§16.4) |
| [`contracts/prediction/1.0/prediction.schema.json`](../contracts/prediction/1.0/prediction.schema.json) | **Prediction**: a stored call, with `snapshot_ref` and journal fields (§16.4) |
| [`contracts/lesson/1.0/lesson.schema.json`](../contracts/lesson/1.0/lesson.schema.json) | **Lesson**: an approved lesson (§16.6) |
| [`contracts/invalidation/1.0/invalidation.schema.json`](../contracts/invalidation/1.0/invalidation.schema.json) | **Invalidation**: the record that withdraws a lesson (§16.6) |
| [`contracts/report/1.2/report.schema.json`](../contracts/report/1.2/report.schema.json) | Report 1.2: adds `case_actions[]`, the cases a specialist's Report opened or updated (§17) |
| [`contracts/report/1.2/llm-output.schema.json`](../contracts/report/1.2/llm-output.schema.json) | The model's part of a 1.2 Report: adds `case_opens[]` and `case_updates[]` (§17.3) |
| [`contracts/case/1.0/case.schema.json`](../contracts/case/1.0/case.schema.json) | **Case**: an open situation, written once when it opens (§17.2) |
| [`contracts/case_event/1.0/case_event.schema.json`](../contracts/case_event/1.0/case_event.schema.json) | **Case event**: an update, expiry or void of a case. Cases are never edited (§17.3) |
| [`contracts/registry/`](../contracts/registry/) | The open lists, plus `registry.schema.json` that checks them |
| [`contracts/examples/`](../contracts/examples/) | Worked examples for phases 1 to 4 |
| [`tests/contract/`](../tests/contract/) | `check_contracts.py` (all the rules) and `reference.py` (hashing, digest, schema rendering, and the memory rules of §16 and the case rules of §17 as tested functions) |

---

## 1. The idea in one picture

```
             PHASE 1                         PHASE 3                          PHASE 4
            predictor                       predictor                        predictor
          (one agent)                 (now the orchestrator)           (same name all the way)
               │                              │                                │
     ask("news", Request)           ask("news", Request)             ask("news", Request)        ← same call
               │                              │                                │
               ▼                              ▼                                ▼
      news = TOOL                      news = AGENT                    news = COMPOSITE
      stored RSS + GDELT,              one Claude session               ├── news.geopolitics (agent)
      keyword rules                    that reasons                     │       └── could itself be a composite
                                                                        └── news.crypto (agent)
               │                              │                                │
               ▼                              ▼                                ▼
     Report  ──(stored)──▶ Digest    Report ──▶ Digest                Report ──▶ Digest         ← same shapes
```

The same holds for `prices`. `memory` stays an exact-fact tool in every phase; the memory specialist is a separate producer (§16.7).

**Phase 1's predictor has these tools:**

| Tool | Returns |
| --- | --- |
| `ask("prices")`, `ask("news")`, `ask("memory")` | A Digest; the full Report is stored |
| `get_report`, `get_finding` | Drill down into a stored Report, as of the run's cutoff |
| `get_prediction` | A past call with its decision snapshot and outcome, as `records@1` (§16.5) |
| `write_opinion`, `write_prediction`, `remember` | A Receipt |

**Later**, each `ask` can be answered by a specialist agent instead of a tool. The predictor keeps its name when it becomes the orchestrator, so its own scores continue.

---

## 2. The contracts and the lists

| Contract | Direction | Who |
| --- | --- | --- |
| **Request** | Into any producer | The asker. A model types only `tool-input` (question, categories, since, depth…); the gateway stamps the ids, asset, cutoff and run. |
| **Report** | Out of any reading producer | Tools, agents, composites, a person. Stored write-once and hashed. |
| **Digest** | What a model reader sees | Built by one fixed function from the Report |
| **Receipt** | Out of any writing tool | `write_prediction`, `write_opinion`, `remember`; from phase 3 the case writer (`write_case`, `write_case_event`), which is code, in the same transaction as the Report (§17) |
| **Records** | Out of an exact-fact read tool (§16.5) | `get_prediction`, `store_as_of`, `open_items`, `last_run` (phase 3) and `similar_calls` (phase 4) |
| **Decision snapshot** | Stored with every scored decision (§16.4) | Code |
| **Lesson**, **Invalidation** | An approved lesson, and the record that withdraws one (§16.6) | `remember` proposes; approval makes it a lesson |
| **Case**, **Case event** | An open situation, and each later change to it (§17) | The specialist that owns the category, through its Report; code for expiry and void; you for void |

The lists in `contracts/registry/`. **Adding to a list is not a schema change.**

| List | Holds |
| --- | --- |
| `categories.json` | What a finding is about, as a tree: `geopolitics.conflict`, `macro.us.inflation`, `local.pk.gold_market`, `sentiment.market_voices`, `markets.crypto`… |
| `metrics.json` | Named numbers with unit, sides, schedule (continuous or daily fixing), basis (quoted, published, provider-adjusted, computed) and scale |
| `vocabularies.json` | The asset (its reference series and flat band), finding types, impact channels, evidence kinds, forecaster kinds, sides, units, scenario tags (each with its exact rule), case statuses, case label prefixes and event types |
| `producers.json` | Every producer's card. The model's tool list is built from it. |
| `resolution_rules.json` | How views, events, forecasts and cases are scored. Never edited, only added to. |
| `problems.json` | Warning and error codes. Readers branch on the code, never on the wording. |
| `sources.json` | Publishers and feeds, with what we may do with each (from research 01, 07, 08) |
| `forecasters.json` | Creators and analysts we track, keyed by the platform's own id |
| `extensions.json` | Extra data blocks and the schema each must match |

---

## 3. What's in a Report

**Who fills what.** The model only judges. Code writes every id, time, URL and number, and rejects any reference the model wasn't given.

| Part | What it says | Filled by |
| --- | --- | --- |
| Header: `report_id`, `asset`, `producer`, `request`, `run`, `created_at`, `as_of` | Who made it, about what, for which question, in which run (live, replay, backfill or test), and the **information cutoff** | Code |
| `status` + `status_reason` | `complete`, `partial`, `empty` or `failed`. **"Failed" is never "nothing found."** | Code (the model can say partial or empty) |
| `summary` | The evidence in plain words. **No direction or probability here**, so a reader can hide signals and still read the facts. | Tool: code. Agent: model. |
| `view` | The producer's **scored call** (§5). Tools leave it empty. | Model; the reference and horizon by code |
| `findings[]` | The individual pieces of information (§4) | Tool: code rules. Agent: model, with ids and times by code. |
| `metrics[]` | Exact numbers with unit, side, session, time, status and source | Code only |
| `evidence[]` | Every source behind findings and metrics, copied unchanged from the store | Code. Sources a model found itself are marked `captured_by: agent` and unverified. |
| `children[]` | For a composite: the reports it was built from, each **pinned by hash** | Code |
| `coverage`, `warnings`, `errors` | What was looked at, what failed, what's missing | Code |
| `extensions{}` | Registered extra data | Code |

---

## 4. A finding

| Field | Meaning |
| --- | --- |
| `type` | `event` (happened), `scheduled` (due on a date: FOMC, SBP, Eid, holiday), `forecast` (someone predicts), `analysis` (the producer's interpretation), `sentiment` (a group's mood), `lesson` and `record` (from memory), `pattern` (the memory analyst, §16.7) |
| `category` (+ `also_categories`) | Where it sits in the category tree |
| `title`, `statement` | What's claimed. From a tool, these are the **source's own words**, and readers treat them as quoted material. |
| `occurred_at`, `published_at`, `available_at`, `valid_until` | When it happened (only `scheduled` may be in the future); when it was published (**null if unknown, never the run time**); when we first had it; when it goes stale |
| `impact` | Direction, strength, horizon, whether it acts on the world price, the local part or both, the channels (`safe_haven`, `usd_strength`, `pkr_fx`, `local_liquidity`…), and why. An input for the reader and the decision model; **not a scored forecast** (the view is). Null when a tool doesn't judge. |
| `confidence` | How solid the basis is: low, moderate or high, with the reason |
| `importance` | 1–5, so the most important comes first. Null from tools; tools list newest first. |
| `evidence_ids`, `metric_ids`, `derived_from` | Its sources, its numbers, or the findings it was built from |
| `supersedes` + `supersede_reason` | A correction (the earlier one was wrong) or an update (the world or the forecaster changed) |
| `forecast` | Only for `type: forecast` (§6) |
| `scenario_tags` | The situation, as this producer sees it |

**Probability is not confidence.** Intelligence practice keeps these apart (ICD 203, UK PHIA), and so do we:
- **probability** is how likely the outcome is;
- **confidence** is how solid the basis is.

**Source ratings** use the Admiralty code:
- source reliability, A to F, from `sources.json`;
- item credibility, 1 to 6: null from tools, and 6 ("can't judge") for anything a model found until our code re-fetches it.

---

## 5. The view: a call that can be scored

Every producer that judges gives a view **on the same thing**, so producers can be compared and combined:
- **Reference series:** the asset's reference, stamped by code. Proposed: the **TT-bar sell price**, which is our paper fill price (PLAN D1). That's your decision 1 in §15.
- **The call:** probabilities that, at the end of the horizon, the series is **up, flat or down**.
  - "Flat" means within ±0.5% of today's value, about the Rs 2,000 packing on a tola.
  - The three probabilities add up to 1, and `direction` must be the most likely one.
  - This replaces v0.1's single "chance I'm right", which couldn't be scored for mixed calls and could be gamed.
- **Frozen at the time:** the reference value with its time and session, the flat band, and the resolution rule. A later change to the band can't silently rescore history.
- **An 80% range** (`expected_low`/`expected_high`), scored with the interval score.
- **Events:** probabilities for pre-registered events. The first is DESIGN §4's **standard event P(E)**: buy at the TT-bar sell plus packing, sell at the TT-bar buy 12 market sessions later, net above zero.
- **Drivers and counterpoints** are kept separate, never averaged away. **Change indicators** say what would change the producer's mind.

---

## 6. Other people's forecasts (YouTubers, traders, banks)

- **Who said it** is resolved by code from the platform's own id for the channel, through `forecasters.json`. It is never taken from a display name, so a renamed channel keeps its record and two channels with the same name stay apart.
- **Counted once.** The store gives each forecast an id when it is first seen, and every later sighting reuses it.
- **No survivorship.** Only forecasts **first seen before their deadline** count toward a track record, because creators re-promote their hits.
- **Units handled by code.** The model writes the number in the forecaster's own unit (`5 lakh` = 500000, per tola or per 10 g). Code converts it and keeps the original wording.
- **Deadlines:** `stated`, `inferred` ("by Eid") or `none` (stored, not scored).
- **Resolution:** a rule code from `resolution_rules.json` says how it is scored, fixed before any outcome is known.

---

## 7. How the output stays the same while everything grows

1. **Fixed core, open lists.** New categories, metrics, finding types, channels, sides, units and scenario tags are registry lines. Crypto, a new war, a new kind of source: **add a line.**
2. **Extensions for the unexpected.** Data that fits nowhere goes under a registered, versioned key such as `crypto/onchain@1`. Readers ignore keys they don't know; composites carry them forward.
3. **Producers strict, readers lenient.** What we emit must match the schema exactly. A reader:
   - ignores unknown fields;
   - ignores length and count limits;
   - reads an unknown value as null (an unknown status as `partial`) and logs it;
   - falls back to the parent of an unknown category.

   A reader never crashes on something new.
4. **Additive versions only.**
   - 1.x readers read every 1.y. A field added in 1.y has a documented default for older reports.
   - A rename, removal or change of meaning is a **2.0**. That needs a new schema folder, a converter, your approval and a decision record.
   - Readers refuse a major version they don't know.
5. **Facts in code, judgements by the model.** The model cites things by short handles (`e1`, `m1`, `c1`, `f1`…) and code maps them to ids. It can't invent a source, a price or a time.
6. **Absent is not empty.** `failed` and `partial` say what's missing.
7. **Nesting looks flat.** A composite's Report is **self-contained**:
   - every finding it keeps carries its sources' evidence, metrics and extensions;
   - its children are pinned by hash, for audit only;
   - it may not be more confident than its most confident descendant;
   - disagreements stay as counterpoints.
8. **Names are identities.** A producer's name (`predictor`, `news`, `news.geopolitics`) never changes when its insides change; its version does. A metric's name says *what* the number is, not who reads it.

---

## 8. Time

- **Every stored time is UTC, whole seconds, ending in Z**, so text order is time order, in code and in SQLite.
  - Code converts source times (Pakistani sites publish in +05:00).
  - A source time with no zone, or the wrong one, is stored as **null with a warning, never guessed**. The sarafa.pk card's "5:37 pm" is an example.
  - Summaries for you also give Karachi time.
- **`as_of` is the information cutoff.**
  - Nothing in a report was available after it.
  - A cycle can share one cutoff across its producers.
  - A replay sets a past cutoff, and then no live web search is allowed.
  - Every read, live or replay, passes the time gate (§16.2).
- **`available_at`** is when an item entered our store. It is never the time we happened to read it.
- **`stored_at`** (Report 1.1 and every record) is when our store received the record. The time gate reads `stored_at`, not `available_at` (§16.2). For a backfilled item the two differ: `available_at` is its publish time, which can be years before we stored it.
- **Daily fixings** carry the market date they belong to (`session_date`). The latest value for a session wins, so revisions resolve cleanly.

---

## 9. What the predictor reads: the Digest

Ten full Reports would flood the agent's context. A news Report with 40 items is about 75 KB, more than Claude Code shows inline. So `ask()` returns a **Digest**, built by one fixed function:
- status and its reason;
- the summary;
- the view;
- every metric;
- the top findings in the report's order, with statements cut to 300 characters;
- counts of what was left out;
- problems;
- children.

The agent drills down with `get_report` or `get_finding`.

- **Signals shown or hidden.** PLAN D14 says the lead shouldn't see analysts' directional views until they've earned weight. The Digest has a switch:
  - `signals: hidden` drops views, impacts and third-party forecasts and keeps the facts;
  - `shown` keeps everything.

  Which to use is your decision 2 in §15.
- **Quoted text is data.** Tool findings and evidence titles are other people's words. The Digest marks them `quoted`, and renderers fence them, so instructions hidden in a news article can't steer the agent.
- **Builder version.** Digest 1.1 records which version of the fixed function built it (`BUILD_DIGEST_VERSION`). A decision snapshot lists it for every Digest the model saw (§16.4).
- **Continuity line.** Digest 1.1 also carries the continuity line: `pass`, `pass_reason`, `view_status`, `change_size`, `deep_age_hours` and `new_items_seen` (§16.1). So the orchestrator sees which pass ran and whether the view was carried or revised. It is shown whatever the signals setting, because it doesn't say which way the view points. It is null for Reports without a continuity block.

---

## 10. How a model writes its part

1. The wrapper builds a **prompt pack**:
   - the request;
   - the cutoff in UTC and Karachi time;
   - the evidence, metrics, child findings and its own earlier findings, each with a short handle;
   - the registries with their meanings;
   - the reference series with its unit and current value.
2. It **renders the model schema** for this run. Every list-bound field becomes an exact enum from the active registry values, and the findings cap comes from the request.
3. `claude -p --json-schema` runs. **Claude Code validates the output and asks the model again on a mismatch.**
   - Checked: Claude Code's validator compiles the rendered schema with no warnings, accepts the example output and rejects an invented category.
   - Rules a schema can express live in the schema, so mistakes are fixed inside the session. For example: a forecast finding must have a forecast block, and any findings mean the status can't be `empty`.
4. Code maps handles to ids and converts times and units.
   - It renormalises probabilities that are off by up to 0.02.
   - It cuts over-long text at a word boundary.
   - It builds the Report and validates it against the strict schema.
   - Each fix leaves a registered warning.
5. If retries run out, the valid findings are kept as `partial` with `LLM_OUTPUT_SALVAGED`, or the report is `failed` with `LLM_OUTPUT_INVALID`. The session transcript is archived either way.

---

## 11. Walkthrough: what changes and what doesn't

| Step | What changes | What stays the same |
| --- | --- | --- |
| **Phase 1:** `news` is a tool reading stored RSS and GDELT items, categorised by keyword rules | — | Report, Digest, `ask("news", …)` |
| Better sources, smarter rules | Its internals; `producer.version` 1.0.0 → 1.1.0 | Everything the reader sees |
| **Phase 3:** `news` becomes an agent | `kind` tool → agent; it now gives a view, impacts and confidence | Name, call, shapes. Its scores continue under the same name. |
| **Phase 4:** `news` becomes a composite of `news.geopolitics` + `news.crypto` | `kind` → composite; `children` filled; findings carry `derived_from` and their sources | Name, call, shapes |
| `news.geopolitics` splits into conflict + sanctions | One more level of children | The reader still sees one `news` report |
| **Later:** crypto matters | Registry lines: `crypto.btc.usd`, `crypto.fear_greed` (already listed as planned); extension `crypto/onchain@1` | **No schema change, no reader change** |
| An agent builds its own tool | A new producer card with `owner: agent` | Shapes |
| The predictor becomes the orchestrator | Implementation and version | Name `predictor`, `kind: composite`, its children lineage, its score history |

---

## 12. How it's enforced and tested

`python tests/contract/check_contracts.py` checks:
- **every example** against its strict schema, and every registry against `registry.schema.json`;
- **time:**
  - nothing after the cutoff;
  - nothing published after it was available;
  - only `scheduled` findings in the future;
  - a report's cutoff equals the request's;
- **references:** every reference resolves, ids are unique across the store, and the same evidence id is the same record everywhere;
- **honesty:**
  - tools make no judgements (no view, confidence or importance);
  - tool documents have a stored copy;
  - model-found sources stay "can't judge" and never appear in replays;
- **status:**
  - `failed` has errors;
  - `empty` has nothing;
  - `complete` has everything on the producer's card;
  - `partial` says what's missing;
- **views:**
  - on the asset's reference;
  - probabilities sum to 1, and `direction` is the most likely;
  - `ends_at` equals cutoff plus horizon;
  - band and rule frozen;
- **forecasts:** units, sides, deadlines, a registered rule, and a known or flagged forecaster;
- **composites:**
  - children pinned by hash, linked by run, never newer than the parent, about the same asset;
  - every finding carries forward its sources' evidence, metrics and extensions;
  - no more confident than its descendants;
- **Digests:** each equals `build_digest(report)`, and "signals hidden" really hides signals;
- **the model schema:**
  - no non-standard keywords;
  - list bindings only on plain fields;
  - the rendered schema accepts the example and rejects an invented category;
- **the version promise:** a 1.0 reader reads a 1.9 report with new fields, new enum values and longer text. The strict schema rejects it, and every reader refuses a 2.0;
- **memory (§16):**
  - the time gate and the blind lock, including the order of a run's stages;
  - continuity rules: the carry band, pass and depth, deep-pass triggers, `deep_age_hours`, watch items and their tests;
  - corrections cite only evidence stored before the original's cutoff;
  - decision snapshots, predictions, receipts and `records@1` reads (including `store_as_of`'s seen flags);
  - `memory_analyst`'s numbers and citations, `n_ind` and `ANECDOTE`;
  - lessons in force, and invalidations;
  - runtime rules tested on synthetic data against `reference.py`;
- **open cases (§17):**
  - a case's opener is the category owner (`case_owner`); `opened_by` resolves and the Report's `case_actions` hash matches; `as_of`, `run` and `stored_at` equal the Report's; the reference anchor equals `view.reference_value` and the world anchor the Report's world spot; `expected_move_pct`, `deadline_at` and `prior` recompute (with a calendar, the deadline is 19:00:00Z and no earlier than the no-holiday one); the status at open is developing or escalating; the stored note is the model's;
  - a case event's writer matches its kind (producer → update; code → expire or void; user → void); it is neither dated nor stored before its case, and its `as_of` is never after its `stored_at`; nothing follows a close; no update at or after the deadline; an update comes from the category owner and its anchors equal its Report's prices; an expiry's `as_of` equals `deadline_at`; probabilities sum to 1; reweights keep the ranges and replacements convert correctly;
  - Report 1.2: `case_actions` only in agent Reports and only for their own categories, none on blind audits, no opens on surface passes, at most 5 open per owner (counted by category, not by opener), llm-output arrays that match the Report, and every open case restated on a deep pass;
  - a blind view's children never include `remaining_move_after_costs`; that tool's Report has view null and all 9 metrics, equal to `reference.remaining_move` for a case and for a call; no other Report carries a `move.*` metric, no other card lists one or commissions the tool, and each producer has one card;
  - `records@1`: a blind Receipt is the blind view's `write_opinion` Receipt; id-only items pass the blind lock too; `open_items` returns ids of open items only; every Receipt names a registered write tool; two stored versions of one id are refused;
  - no stored agent Report text names a case label or id (`case_text_leak`);
  - 1.0 and 1.1 readers read 1.2, and `CASE_SIGNAL_METRICS` equals the registry's specialist-class metrics;
  - the case functions tested on synthetic data against `reference.py` (research 11 §10).

  A record that fails its schema gets only its schema errors; the other rules assume a valid record.

**Result:**
- All 46 examples pass (19 Reports, 45 findings checked).
- **48 deliberately broken versions were all caught, each by the rule meant for it.** The broken versions include every failing case the reviewers built. These are from v0.2.
- **For memory, 61 more broken versions were each caught by the rule meant for it.**
- **An independent review then built 115 more.** The gaps it found are closed: every version that should fail now fails. Two of them made no real change, so they pass. One more, a correction of a finding that isn't among the examples, only gets a note, because the examples aren't the whole store.
- **For open cases, 100 more broken versions were each caught by the rule meant for it:** 75 that change the examples and registries and 23 that change `reference.py`, built when Idea 7 was applied, plus 2 added on review.
- **An independent review of the applied cases built 193 more** and found 26 gaps (§17, research 11 §10 "As applied"). They are closed, and 24 further broken versions test the fixes. Every version that should fail now fails. Three are correct changes that must pass (a restatement from today, one rescaled by code, and a specialist reading its own case through `last_run` before the blind view), and they do. One more, an event for a case that isn't among the examples, only gets a note, for the same reason as above.

---

## 13. Relation to the other contracts ([ARCHITECTURE.md](ARCHITECTURE.md) §3)

| Old contract | Now |
| --- | --- |
| **Document**, **Observation** | Stay as the *stored* raw data. Evidence and metrics are their read-side form, copied unchanged. |
| **Opinion** | Becomes the `view` inside the producer's Report |
| **Tool result** (your tools' envelope) | Stays the *raw* output of your price tools. An adapter turns it into a Report, and `raw_ref` points to the stored original. Your tools' warning codes pass through unchanged. |
| **Prediction** | Gets its own schema, `prediction@1`. It references the Reports it used, and adds `snapshot_ref` and the journal fields (§16.4). |
| **Judge call** (Jev) | Not a producer. Its state lists the (report_id, content_hash) pairs it was built from, so a replay rebuilds exactly the same state. |
| **Run event** | Every ask, Report, Digest and Receipt is a run event. Adds the types `blind_view` and `reveal` (§16.3). |
| **Agent spec** | `memory_scope` takes `none` or `self` (§16.7) |

---

## 14. What the review changed (v0.1 → v0.2)

Five reviewers attacked the draft, each from a different angle: building phase 1, growth over years, the Claude Code runtime, scoring and replay, and the Karachi market. A sceptic re-checked each reviewer's findings. **72 findings came back**; the sceptics judged all of them real (40) or partly real (32), and found 29 more the reviewers had missed.

**Changed now** (cheap before anything is built, breaking later):
- Times: UTC, whole seconds, Z only.
- The view: up/flat/down probabilities on one asset-wide reference series; reference, band and rule frozen; P(E) events.
- `gold_impact` renamed `impact`, and `asset` added to the Request, so PSX and US stocks can reuse the contract.
- Reader rules extended to new enum values and limits. Sides became an open list.
- Composites must be self-contained, with children pinned by hash.
- **The metric name `association` was wrong.** Your sarafa.pk tool reads sarafa's own card (Rs 418,800 on 27 Oct), not the association's published rate (Rs 422,136). It is now `gold.pk.khi.sarafa_card.tola_24k`. The association's name is reserved for a press reader.
- Metric statuses defined. The example no longer calls single-source or provider-adjusted prices "verified".
- Forecasts: code-resolved forecaster identity, store-assigned forecast ids, deadline kind, a rule code, and unit conversion by code.
- The model never copies 26-character ids; it uses short handles.
- Registry bindings use the standard `$comment` keyword. Claude Code refuses the old `x-` markers before any run.
- The Digest is now a contract. v0.1 promised the full Report via MCP while also promising a digest.
- New registries: problems, sources, forecasters, resolution rules, extensions, registry shapes.
- `run.mode` (live, replay, backfill, test) and the exact model id are recorded.

**Deferred to 1.x** (additive, no loss):
- Phase-4 links between a question and its follow-up (`revises`, `refers_to`, conditional views).
- Model-proposed new categories.
- Model-reported prices read from text (WhatsApp, counter quotes).
- Per-asset settings files when a second asset arrives.
- The situation tagger that computes scenario tags by code.

---

## 15. Your decisions

| # | Decision | Recommendation |
| --- | --- | --- |
| 1 | **Reference series for views and scoring:** TT-bar sell (the paper fill price, PLAN D1) or the association's published rate | **TT-bar sell.** Views, P(E) and the ledger are then measured on the same series. The association rate needs a press reader first (decision 3). |
| 2 | **What the predictor sees from specialists:** signals hidden until they earn weight (PLAN D14), or shown (your Ideas 2–3: the orchestrator hears and cross-questions their views) | **Shown in phases 3–4, with every view still scored.** D14 comes from the older plan and conflicts with your concept. The Digest supports both, so this can change later without rebuilding. |
| 3 | **Association rate:** keep your sarafa.pk tool (now named for what it reads), and add a small press reader for the APSGJA figure (Business Recorder/APP, checked with research 08's formula)? | Yes, as a phase-1 collector. It's what Karachi buyers pay. |
| 4 | Approve Report / Request / Digest / Receipt as the phase-1 contract (version 1.0) | Approve |
| 5 | The category tree and the other starting lists | Approve; they grow by adding lines |
| 6 | `jsonschema` (MIT) as a dependency for the checks | Yes, or pydantic (MIT) if we go that way for the code |
| 7 | Way of working: plain change folders per phase, or install OpenSpec (MIT) | Plain folders first |
| 8 | Logging: our own run archive as the record, plus an optional free viewer (LangSmith Developer with no card, or Langfuse Hobby) | Our archive only in phase 1 |

---

## 16. Memory: what Idea 8 adds (accepted 30 Oct 2026)

From [research 10](research/10-idea8-memory.md), accepted with your four decisions. Everything here is additive: a 1.0 reader reads a 1.1 Report and ignores the new fields. Idea 6 was accepted with it, so the pass fields are in. Open cases (Idea 7) were accepted the same day and are in §17.

### 16.1 Report 1.1

| Field | Meaning | Filled by |
| --- | --- | --- |
| `stored_at` | When our store received the Report. For older Reports it equals `created_at`. | Code |
| `opinion_stage` | `blind` or `final` (default `final`). Only `final` views count in track records and trust weights (§16.3). | Code, from `write_opinion(..., stage)` |
| `continuity` | A specialist's carry-forward block, from phase 3. Null for tools. | Below |

**The continuity block**

| Field | Meaning | Filled by |
| --- | --- | --- |
| `builds_on` | `{report_id, content_hash}` of its own latest live Report with `stored_at` ≤ `as_of` | Code |
| `view_status` | `new`, `carried` or `revised`. `carried` only if the reference price moved less than the flat band; otherwise code forces `revised`. | Model, checked by code |
| `reference_move_pct` | How far the reference price moved since `builds_on`, in %, signed. Code uses it to force `revised`. | Code |
| `watch[]` | At most 5 live items (new or carried). An item closed on this pass (resolved or dropped) is listed once more, so the list holds up to 10. Each has an id, a text of ≤140 characters, an end date ≤14 days away, references, a disposition (`new`, `carried`, `resolved`, `dropped`) and a structured test (series, side, `pct_change` or `level`, window, operator, threshold). The test is data; no string is ever run as code. | Model; code checks the test |
| `pass`, `pass_reason`, `deep_age_hours`, `new_items_seen` | Which pass ran (`surface` or `deep`), why, how old the last deep pass is, and how many new items it saw (Idea 6). The runtime chooses the pass before the session; deep means `request.depth` is deep. | Code |
| `change_size` | On a surface pass, how much the new items since `builds_on` matter: `none`, `minor` (the view holds) or `major` (it could change). Null on a deep pass. | Model |

**Rules**
- **No children.** `builds_on` is never a child Report. A finding's `derived_from` may point into it, and then carries that Report's evidence and metrics forward.
- **Corrections.** A finding may be a `correction` only if every piece of evidence it cites was stored by the original Report's `as_of`. Otherwise it is an `update`.
- **Tidy watch lists.** Each deep pass sets a disposition on every watch item. Code drops expired items and flags any test that never came within 50% of its threshold. Watch text is shown back as quoted data.
- **When a pass is deep.** Code runs a deep pass when a watch test trips, the last deep pass is 7 days old, 3 minor changes have built up since it (or one major), a high-impact calendar event falls in the window, or the orchestrator asks.
- **Blind audits.** On about 1 quiet day in 10, code runs a deep pass with no continuity block. Comparing its view with the carried one measures how sticky the specialist is. A carried view counts once per `n_ind` block in track records.

### 16.2 The time gate

Every read passes it, at the store gateway, from phase 1.
- A run with cutoff T may read a record only if:
  - it belongs to the same run (the same root) and its `as_of` ≤ T. This lets a cycle read its own children, which are stored a second or two after the cutoff; or
  - it is a live record and its `stored_at` ≤ T.
- A lesson counts from the time of its approval record.
- Only studies labelled `backfill` may gate on publish time (`available_at`). They never count as track record.
- Replay, test and backfill records live in a separate database file.
- Scores, weights, k and calibration are computed on demand from records that pass the gate.
- "What it saw" is rebuilt from the logged list of record ids it read, never by re-running queries.
- A read past the gate fails with `NOT_AVAILABLE_AT_CUTOFF`.

### 16.3 The two-stage pack and the blind lock

- **Stage 1** holds only prices, the trigger (category plus ids), the specialists' Digests (in phases 1–2, the source readers'), up to 3 lessons and the goal file. The orchestrator writes its blind view with `write_opinion(..., stage: blind)`. The run log records a `blind_view` event.
- **The blind lock.** Until a blind Receipt exists in the run, the gateway answers `RECORD_LOCKED_UNTIL_BLIND` for:
  - open decisions, the account, positions and exits;
  - cases and case events, `open_items` and `remaining_move_after_costs`, for every reader, with one exception: a specialist reads its own open cases through `last_run` (§17.6);
  - `predictor` Reports and Digests from other runs;
  - `memory_analyst`.
- **Stage 2** opens with a `reveal` event. Past calls are shown as "prd_… (cutoff …)", never as "your view". From phase 3 it also holds the open-cases table (§17.5). The orchestrator then writes its final view (`stage: final`). The memory analyst is asked only here.
- **The memory section** of the pack is at most 1,500 tokens, appears only in stage 2, and obeys the run's `signals` setting (§9). The analyst's output never enters a pack.
- **Measured.** The scoreboard shows blind vs final Brier, and stickiness. If final doesn't beat blind at the D15 gate, old calls stop being shown before the decision.
- **Independence.** Scheduled-review Requests come from a fixed template, with no free text from the orchestrator. Answers to stage-2 follow-ups are logged but never scored. Any text naming an open call's id or exit levels raises `LEAK_SUSPECTED`.

### 16.4 Decision snapshots and predictions

"Decision snapshot" is the name for this record. DESIGN §3's "snapshot" is something else: a read-only copy of the database.
- **`snapshot@1`** (ids `snp_`) is written with every scored decision: BUY, AVOID, HOLD, EXIT and amend. It holds:
  - the stage-1 and stage-2 pack hashes;
  - `seen[]`: `{report_id, content_hash, signals, digest_builder_version}` for every Digest the model saw;
  - `read_ids`: every record id it read;
  - the lessons in force;
  - `blind_view_ref`;
  - the model, the Claude Code version and file hashes.
- **`prediction@1`** holds the ARCHITECTURE §3 and DESIGN §3 fields, plus `snapshot_ref`. From phase 2 it adds journal fields, written before any outcome: the starting base rate, `adjustment_reason`, and up to 3 structured signposts.
- Decision hashes never change.

### 16.5 Exact-fact reads: `records@1`

The exact-fact reads return a `records@1` envelope: `as_of`, `items[]` of `{record_type, record_id, content_hash, stored_at, body}`, and problems. Source text inside it is quoted data.

| Tool | Returns | Phase |
| --- | --- | --- |
| `get_prediction(decision_id, parts)` | `call` (record, hash, receipt id, status open, resolved or void), `snapshot` (a summary of ≤1,500 tokens; the pack bytes on request), `outcome` and score (null while open). From phase 2 also `since`: days elapsed and left, signposts tripped, pinned findings superseded, and no prices. From phase 4 also `reviews` (the analyst's notes). | 1 |
| `store_as_of(decision_id, series? or categories?, limit=50)` | Items with `stored_at` ≤ that decision's `as_of`, each flagged `seen` true or false. From phase 3 these include cases and case events, locked in stage 1 | 2 |
| `open_items()` | Ids only: open calls and positions, and from phase 3 open cases (`record_type` case, `status` open, `body` null) | 2 |
| `last_run()` | The calling specialist's own carry-forward: its `builds_on` Digest, live watch items, titles of new items since then, up to 3 lessons. From phase 3 also its own open cases, folded, with handles k1… and the move since each opened | 3 |
| `similar_calls(k≤20)` | `memory_analyst` only: past decisions nearest today's frozen market values, one per 12-session block | 4 |

- **`memory` 1.1.0** (categories `memory.lesson` and `memory.past_prediction`) still returns a Digest: approved lessons and resolved predictions with outcomes, as known at the cutoff. `memory` searches; `get_prediction` drills down by id into the same records, the way `ask("news")` and `get_report` relate.
- **`scoreboard`** (a tool producer, phase 2) returns a Digest: n, `n_ind`, Brier, climatology Brier, Brier skill with an interval, raw and shrunk hit rates, and stickiness. It is computed as of the cutoff. From phase 3, `record: cases` gives each opener's case-size line (§17.7).
- **`last_run`** (phase 3) gives a specialist its own carry-forward and its own open cases, and nothing else ([TOOLS.md](TOOLS.md) §F).
- **Cases in `records@1`** (description changes only). `blind_receipt_id` covers cases and case events too. A case item's `status` is `open` while open; `resolved` once closed as resolved, expired or deadline passed; `void` if voided. There is no `get_case`.

### 16.6 Lessons

- **`lesson@1`.** A lesson needs a basis (`score_ref`, `study_ref` or `user_authored`), a forward test against "no lesson", an expiry and approval.
- **Approval** (decided 30 Oct 2026). You approve each lesson until phase 5. From phase 5 a grader approves and you have a 3-day veto (PLAN D16).
- **`invalidation@1`** (ids `inv_`) withdraws a lesson. The lesson itself is never edited.
- A lesson counts from the time of its approval record (§16.2).
- `LESSONS.md` is generated from the lesson records.

### 16.7 The memory specialist

- **`memory_analyst`** is an agent, planned for phase 4, owned by human, with category `memory.review`. That doesn't overlap `memory.lesson` or `memory.past_prediction`, so the one-owner check passes.
- **It is asked** `context(text, reason)` or `post_mortem(decision_ids)`.
- **Its Report has `view: null`.**
  - Findings are of type `pattern` or `analysis`. A `pattern` must carry the extension `memory/sample@1`: `{n, n_ind, raw, prior, k, shrunk, interval95, record_ids[]}`, where shrunk = (raw × n_ind + k × prior) / (n_ind + k) and `prior` is the base rate as of the cutoff. The records are outcomes, so code can recount n, `n_ind` and raw.
  - Evidence is of kind `memory_record`, with id and content hash.
  - Code recomputes every number and resolves every cited id. A mismatch drops the finding, marks the Report `partial` and records `CITATION_MISMATCH`.
  - A pattern below `n_ind` 10 is labelled `ANECDOTE`.
  - Work skipped for budget is logged as `DEFERRED_BUDGET`.
- **Agent spec.** `memory_scope` is `none` or `self`. With `self`, an agent gets only its own carry-forward, through `last_run`. No agent reads another's. `memory_analyst` is `none`: its continuity block is null.

### 16.8 Registry changes

- `categories.json`: `memory.review`.
- `vocabularies.json`: the finding type `pattern`; new lists `opinion_stage` [blind, final], `view_status` [new, carried, revised], `pass` [surface, deep] and `change_size` [none, minor, major]. Evidence reuses `memory_record`.
- `problems.json`: errors `NOT_AVAILABLE_AT_CUTOFF` and `RECORD_LOCKED_UNTIL_BLIND`; warnings `CITATION_MISMATCH`, `ANECDOTE`, `DEFERRED_BUDGET` and `LEAK_SUSPECTED`.
- `extensions.json`: `memory/sample@1`, owned by `memory_analyst`, on findings.
- `producers.json`: `memory` 1.1.0; `scoreboard` (tool, planned, phase 2); `memory_analyst` (agent, planned, phase 4); read tools `get_prediction` (1), `store_as_of` and `open_items` (2), `last_run` (3) and `similar_calls` (4, `memory_analyst`'s own); two new rules, "Every read passes the gate." and "No open call before the blind view."
- Idea 7's registry changes are in §17.8.

---

## 17. Open cases (Idea 7)

Accepted 30 Oct 2026. The full spec, with the review log, is [research 11](research/11-idea7-cases.md). Cases start in roadmap phase 3 ([ARCHITECTURE.md](ARCHITECTURE.md) §7); the studies in §17.7 start in phase 2. Everything is additive: a 1.0 or 1.1 reader reads a 1.2 Report and treats a missing `case_actions` as `[]`. Digest, records, snapshot and prediction keep their versions. All case numbers have 4 decimals, rounded half-even once, from unrounded inputs.

### 17.1 Who opens and updates a case

- **Only the category owner.** `case_owner(category)` is the active producer whose categories cover the category, the deepest in the name tree (`news.geopolitics` rather than `news`). There is none for `other` and `memory.*`. Update rights follow the category, not the name.
- **Opens** happen only on a deep pass of a Report answering a Request. **Updates** come on a deep or surface pass. A deep pass restates every open case its owner holds, or gets `CASE_NOT_RESTATED` (skipped on blind audits); a surface pass writes only changes.
- **Never from** the orchestrator, tools, the predictor, composites, blind audits or follow-up thread answers (`CASE_NOT_OWNED`). The orchestrator may send the owner an event check.
- **At most 5 open cases per owner** (`CASE_LIMIT`), counted after the same Report's updates.
- **A refused action** is dropped and listed in the Report's `warnings`; the Report is still stored. Every case problem is a warning.
- **Closing:** the owner sets status `resolved`; code writes `expire` at the deadline, or `void` when the opening finding is superseded as a `correction`; you write `void` once the notifier's commands (E2; 'Telegram commands' in `case_event@1`) exist.

### 17.2 The case: `case@1` (ids `cas_`, write-once)

Code writes it in the same transaction as the opening Report, with the same `run`, `as_of` and `stored_at`.

| Field | Meaning | Filled by |
| --- | --- | --- |
| `label` | `GEO-17`, `MAC-3`…: a prefix from `vocabularies.case_prefixes` for the top-level category, with a sequence per prefix | Code |
| `asset`, `category`, `title`, `opened_by`, `event_occurred_at` | Copied from the opening finding and Report. `opened_by` is {producer, version, report id, finding id}; the Report pins the case through `case_actions` | Code |
| `series`, `anchor[2]` | The TT-bar sell. The anchors are the reference series (equal to the Report's `view.reference_value`) and world spot, each the value in force at `as_of` | Code |
| `status_at_open` | `developing` or `escalating` | Model |
| `scenarios[2..4]` | {`label`, `probability`, `move_low_pct`, `move_high_pct`}: signed % on the TT-bar sell from the anchor. Probabilities within 0.02 of 1 are renormalised | Model |
| `window_sessions` | 1–24 trading sessions, fixed for the case's life | Model |
| `expected_move_pct` | Σ p × (low + high)/2 | Code |
| `deadline_at`, `calendar_ref` | 19:00:00Z on the `window_sessions`-th session after the Karachi date of `as_of`, counting Mon–Sat minus the holidays in the calendar readable at `as_of` (none: Mon–Sat only, `NO_CALENDAR`). Never recomputed | Code |
| `prior` | The event-study row for the case's window (§17.7), or null with `NO_PRIOR` | Code |
| `resolution_rule` | `res.case.v1` | Code |
| `note` | The opener's one-line reason, from `case_opens[].note`, ≤140 characters, quoted data, or null. Added on review: research 11's `case@1` had no field for it, so the model's note was stored nowhere | Model |

### 17.3 Changes: `case_event@1` (ids `cev_`, append-only)

- **`kind`** is `update`, `expire` or `void`; **`by`** is a producer, code or user. A case is never edited.
- **An update** carries a `status` from `case_status` (developing, escalating, fading, resolved), anchors stamped at its `as_of`, and its scenarios in one of three forms:
  - unchanged (`scenarios` null);
  - **reweighted:** the same labels with new probabilities, and byte-identical ranges;
  - **replaced:** ranges stated from today's price (`scenarios_from_today`), checked like an open. Code stores both forms, converting with (1 + m_open/100) = (1 + m_today/100)(1 + R/100), where R is the TT-bar move since open.
  - Either way the probabilities follow the open's rule: a sum within 0.02 of 1 is rescaled (`PROBABILITIES_RENORMALISED`), anything else is invalid output.
- There is no window field: the window and deadline are fixed at open. An update to a closed case, or at or after the deadline, is refused (`CASE_CLOSED`).
- **The model's part (llm-output 1.2)** adds `case_opens[]` {`finding_ref`, `status`, `window_sessions`, `scenarios`, `note`} and `case_updates[]` {`ref` k1…, `status`, `reweight` or `scenarios_from_today`, `note`}, at most 5 each. **Report 1.2** adds `case_actions[]` {`action`, `case_id`, `label`, `record_type`, `record_id`, `content_hash`}, filled by code; it is `[]` for tools, the predictor and composites.
- **The fold.** `fold_case(case, events, run)` applies the events that pass the gate, in (`stored_at`, `event_id`) order. It stops at `expire`, `void` or status `resolved`. An unknown kind or status stops it, closed, as `unreadable_event`. A case still open at or after its deadline closes as `deadline_passed`.

### 17.4 Measuring the move

- **`move_since(anchor, as_of)`** is a platform code function from phase 3; no agent's toolbox holds it and no model calls it. It returns the world and TT-bar move since the anchor (%), the sessions used, the share of the window used and the observation ids. A missing price gives null and a `partial` Report, never 0. It feeds the owner's pack, the stage-2 table, the tool below and scoring.
- **`remaining_move_after_costs(case_id | prediction_id)`** is a tool producer owned by the orchestrator: it builds it in the workshop to the `reference.remaining_move` spec, and you approve it before use. Phase 3, blind-locked. It is the only remaining-move tool: no other Report carries a `move.*` metric, and the `move_since` numbers a specialist gets through `last_run` are pack facts, never Report metrics. Its Report 1.2 has `view: null` and 9 metrics, plus the prices it used (today's TT-bar sell and buy and world spot; for a call, also the TT-bar sell and buy at its anchor), so every number recomputes:

| Metric | Class | What it is |
| --- | --- | --- |
| `move.since.world_pct`, `move.since.local_pct` | fact | World and TT-bar sell move since the anchor |
| `move.since.sessions_used`, `move.since.window_used_pct` | fact | Sessions since the anchor's Karachi date, and their share of the window |
| `move.expected_pct` | specialist | The folded expected move (for a call: its expected net return plus its round-trip cost at the anchor) |
| `move.share_done_pct` | specialist | TT-bar move ÷ expected × 100; null when expected is 0 |
| `move.remaining_pct` | specialist | ((1 + E/100) / (1 + R/100) − 1) × 100 |
| `move.round_trip_cost_pct` | fact | B9's cost function at today's prices: (bars × Rs 2,000 + tola × (sell − buy)) ÷ (tola × sell) × 100; 1 tola and 1 bar for a case |
| `move.remaining_net_pct` | specialist | Remaining minus round-trip cost |

**Pinned** (GEO-17, Day 3 of the walkthrough): world 2.0722, TT 2.0251, 2 sessions; expected 2.2000, share done 92.0511, remaining 0.1714; cost 0.7420, net −0.5706. For a call, the anchor is the TT-bar sell at its fill (or the one in its market conditions) and world spot from its market conditions: the 10 Feb BUY (one 2-tola bar filled at Rs 432,000, spread Rs 1,200) has E = 0.90 + 4,400 ÷ 864,000 × 100 = 1.4093.

- **The pass-through gap** is not a metric of this tool. You see the association gap on the dashboard, `association_gap_rs` = 100 × (live world $/oz − the $/oz behind the association rate in force) (DESIGN §2.1's Δ). No model sees it until the lag signal passes DESIGN §6.3.

### 17.5 The open-cases table (stage 2 only)

- The context builder calls `open_items`, then `fold_case` and `move_since` for each case. The table sits in stage 2, after the open calls and the account, outside the 1,500-token memory section, at about 400 tokens. It is not in the Digest, because Digests feed stage 1.
- **Rows:** open cases at the cutoff, ordered by deadline (then `as_of`, then `case_id`), at most 8, then "and N more". **Columns:** the case ("GEO-17 · opened 29 Oct · news.geopolitics"), its status only when `signals: shown`, sessions ("2 of 12"), and world and TT since open (2 decimals). No expected, remaining or gap column.
- Every `cas_`, `cev_` and `obs_` id behind a row goes into `read_ids`, and the pack bytes are stored.
- **Digest 1.1 is unchanged.** Its builder becomes 1.2.0: with `signals: hidden`, a Report whose Request names a `case_id` drops the four specialist-class move metrics (`CASE_SIGNAL_METRICS`). `build_digest` ignores `case_actions`.

### 17.6 Reads and guards

- **The time gate** applies unchanged: both records carry `run`, `as_of` and `stored_at`. The same-root rule lets the opening cycle read its new case in stage 2.
- **The blind lock** covers cases and case events until the blind view (§16.3), with one exception: a specialist sees its own open cases through `last_run`, with the `move_since` numbers and the matching event-study rows. `open_items`, `store_as_of` and `remaining_move_after_costs` stay locked for every reader, so no tool returns another owner's case. (Research 11's literal snippet exempted every non-orchestrator read of a case; on review it was narrowed to `last_run`, its stated intent.)
- **Other readers:** `open_items` lists case ids; `store_as_of` returns cases and case events flagged `seen`, and is `memory_analyst`'s case reader from phase 4 (a post-mortem's step 1 sees cases as they stood at `written_at`). There is no `get_case`.
- **No case text in Reports.** Model-written text in an agent Report (summary; finding titles, statements, impact rationales and confidence bases; the view's rationale, change indicators and confidence basis; watch text) must not name a case label, with any hyphen or dash, or a `cas_`/`cev_` id. Research 11 lists only the summary, finding titles and statements and watch text; the rest is model-written text a stage-1 reader also sees. A hit is invalid output: `CASE_TEXT_LEAK`, then a retry, then `LLM_OUTPUT_INVALID`. Case content goes only in `case_opens` and `case_updates`.

### 17.7 Scoring and the event study

- **Phase 3, size only** (`res.case.v1`, live cases). One `outcome` per case, stored after its deadline: e = the TT-bar move from the anchor to the last value observed at or before the deadline and **stored by it**, minus the expected move **stated at open**. Whether the case was void is also read as the store stood at the deadline, so an outcome is the same whenever it is computed. Revisions are shown but never counted. An early `resolved` doesn't stop the clock. With no value in the 3 sessions before the deadline, the case is unresolved. Void cases are counted, not scored.
- **The scoreboard** gains `record: views|cases`. Per opener: n, `n_ind` (12-session blocks of the opening `as_of`), `n_void`, `case_size_bias` (mean e) and `case_size_skill` = 1 − Σ|e| ÷ Σ|R − b|, where b is the prior's move at the window, or 0. The size line is pre-registered at open, so it can be gated (D15); it feeds trust weights only after gating.
- **Phase 4** adds `res.case_range.v1` (the 80% interval of the scenario mixture), `res.case_timing.v1` and `res.case_status.v1` (each `fading` or `escalating` event; its own scoreboard line), each with its own `resolves_at`.
- **The event study (phase 2).** The B12 and B13 specifications are hashed into the chain before Season 1 and before history is loaded. The platform tool `event_study` (owner human) runs weekly by code and stores a tool Report with one finding per event type from `vocabularies.event_types`, each carrying `study/event_profile@1`: the pre-registered event rule's hash, the series (the association rate or world spot, so `proxy` is true), n, `n_ind`, and for each session k = 1–24 the median move and the share faded. A case's `prior` is the row k = window from the latest study stored by the case's `as_of`; null with `NO_PRIOR` if there is none or `n_ind` is below 10. **Outside view only:** the dashboard, lesson bases, the opener's pack, the prior and the size-skill baseline; never the orchestrator's pack.

### 17.8 Registry changes

- `producers.json` 1.2: `event_study` (tool, phase 2, owner human) and `remaining_move_after_costs` (tool, phase 3, owner agent, the 9 metrics, params `case_id` and `prediction_id`, a child of `predictor`); `open_items` adds cases; `scoreboard` gains `record` and the two case metrics; the blind-lock rule lists cases and case events; a new rule: "Only the owner of a case's category opens or updates it, through a Report answering a Request. Cases are never edited: changes are case_event records. Code alone measures moves, closes cases at the deadline and scores them." Its `write_tools` add `write_case` and `write_case_event` (phase 3), which only code calls.
- `vocabularies.json` 1.2: `case_status`, `case_prefixes` (GEO, MAC, MKT, LOC, GLD, SEN, TEC), `event_types` (each with its categories) and the unit `sessions`. `registry.schema.json` requires the three new lists, allows `signal_class` on metrics and adds `case` as a resolution-rule kind.
- `problems.json` 1.2: warnings `CASE_NOT_OWNED`, `CASE_CLOSED`, `CASE_LIMIT`, `CASE_NOT_RESTATED`, `NO_PRIOR`, `NO_CALENDAR` and `CASE_TEXT_LEAK`; `RECORD_LOCKED_UNTIL_BLIND` also covers a case or case event, and `PROBABILITIES_RENORMALISED` also covers case scenarios.
- `metrics.json` 1.1: the 9 `move.*` metrics, planned, each with its formula and `signal_class`. `extensions.json` 1.2: `study/event_profile@1`, owned by `event_study`. `resolution_rules.json` 1.1: `res.case.v1`. `categories.json`: no change.
