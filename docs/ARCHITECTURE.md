# Architecture and roadmap

Draft v0.4 · 30 Oct 2026 (open cases, from [research 11](research/11-idea7-cases.md), accepted 30 Oct: §2, §3, §4, §5, §7) · v0.3 · 30 Oct 2026 (memory and its two guards, from [research 10](research/10-idea8-memory.md), accepted 30 Oct: §2, §3, §4, §5, §7) · v0.2 · 29 Oct 2026 (§3 updated for the output schema, [SCHEMA.md](SCHEMA.md)) · Built from your requirements, [CONCEPT.md](CONCEPT.md) (Ideas 1–8, and your phased roadmap), your two price tools, and the research in [research/](research/).

This document is the **master plan for building incrementally**. Where it differs from [PLAN.md](PLAN.md), this one wins. PLAN's decisions (D1–D28) are pulled in phase by phase as each phase needs them.

---

## 0. The rule that prevents a rebuild

> **Fix the contracts in phase 1. Grow the components behind them.**

A rebuild happens when later features need data that was never recorded, or when parts are wired together so tightly that adding one breaks another. This design avoids both:

1. **Stable contracts from day 1.** These are the shapes of the things that flow through the system: requests and reports (every tool and agent returns the same Report), prices, news, predictions, decision-model calls, run logs, tool specs and agent specs (§3). Phase 1 uses them in their simplest form, and later phases fill in more fields. Each carries a `schema_version`, so changes are additive.
2. **Everything is a component behind an interface** (§2). Phase 1's single predictor and phase 4's orchestrator-plus-specialists both produce the *same* Prediction record. The ledger, the scoring and the dashboard never notice the difference.
3. **Append-only stores.** Raw data, records and run logs are never overwritten. Anything derived, such as scores, weights and summaries, can be recomputed later with better methods. That's how phase 5 can learn from phase 1's logs.
4. **The final logging format from day 1.** Even when there's only one agent, every run is logged in the full run-event format that phase 5 needs for learning and training data.
5. **Configuration over code.** Which agents exist, their prompts, tools and models, the schedules and the weights all live in versioned config, so adding a specialist is a config entry plus a prompt.
6. **Asset-agnostic core.** Every record carries `asset`. Gold is the first asset; Shariah PSX and US stocks (category 1) reuse the same core later.
7. **Measure before adding.** Every phase ends with measured results compared against the previous phase on the same days. A component stays only if it earns its place.

---

## 1. The big picture

```
┌───────────────────────────────────────────────────────────────────────────────┐
│ 6. INTERFACES        Notifier (email) · Dashboard · Reports                    │
├───────────────────────────────────────────────────────────────────────────────┤
│ 5. LEARNING          Evaluator · Scoreboard · Scenario weights · Calibration · │
│                      Lessons · Training-data export                            │
├───────────────────────────────────────────────────────────────────────────────┤
│ 4. DECISIONS &       Prediction registry (write-once) · Paper ledger ·         │
│    RECORDS           Checks engine (outcomes, stops/targets, after-sale watch) │
├───────────────────────────────────────────────────────────────────────────────┤
│ 3. AGENTS            Orchestrator ⇄ Specialists (persistent threads) ·         │
│                      Decision model (Jev, "stamps") · Tool workshop            │
├───────────────────────────────────────────────────────────────────────────────┤
│ 2. TOOLS             Tool registry: readers · analysis · agent-made tools      │
│                      (one contract; exposed to agents via MCP)                 │
├───────────────────────────────────────────────────────────────────────────────┤
│ 1. DATA              Collectors → Store: Observations (prices, FX, macro) and  │
│                      Documents (news, videos, posts), with provenance          │
├───────────────────────────────────────────────────────────────────────────────┤
│ 0. PLATFORM          VPS · Scheduler · Storage · Secrets · Backups · Heartbeat │
└───────────────────────────────────────────────────────────────────────────────┘
  Cross-cutting: RUN LOG (every layer writes) · CONFIG & VERSIONS · GUARDRAILS · BUDGET
```

**The flow of one cycle.** It's the same in every phase; only the box in the middle grows:

```
 data ──▶ store ──▶ context pack ──▶ [ PREDICTOR ] ──▶ Prediction (write-once) ──▶ ledger / checks ──▶ outcome
                                          │                                                            │
                                          └──────────────── every step ──▶ RUN LOG ◀────────────────────┘
                                                                              │
                                                                              ▼
                                                                   learning: scores, weights, lessons

 Phase 1:  [ PREDICTOR ] = one agent
 Phase 3:  [ PREDICTOR ] = orchestrator + specialists (one pass)
 Phase 4:  [ PREDICTOR ] = orchestrator ⇄ specialists (back-and-forth)
 Phase 5:  [ PREDICTOR ] = orchestrator ⇄ specialists ⇄ decision model (scenario stamps)
```

---

## 2. Components

Each component has one job and one interface. "First version" is what gets built in the phase it's introduced; "Grows into" is how it evolves without being replaced.

| # | Component | Job | Interface (stable) | Phase | First version → grows into |
| --- | --- | --- | --- | --- | --- |
| P1 | **Platform** | Run everything 24/7 on the VPS | systemd units, config files | 1 | Timers, backups, heartbeat → hardened isolation (DESIGN §7–8) |
| P2 | **Scheduler and triggers** | Start collectors, cycles and checks; detect events | `trigger(kind, payload)` | 1 | Fixed times → event triggers (sharp moves, news) and agent-requested wake-ups |
| P3 | **Store** | Keep observations, documents, records and logs; every record gets `stored_at` (when our store received it) | Repository functions per contract | 1 | SQLite + raw files, with replay, test and backfill records in a separate database file → partitioned or Postgres if needed (same functions) |
| P4 | **Run log** | Record every step of every run | `log_event(RunEvent)` | 1 | Single-agent traces → multi-agent conversations, decision-model calls; export to training data |
| P5 | **Config and versions** | Agents, prompts, tools, schedules, weights | Versioned YAML/JSON + hashes | 1 | Grows with every agent and tool |
| D1 | **Collectors** | Fetch data and store it with provenance | `collect() → [Observation \| Document]` | 1 | Gold price and news → FX, macro, crypto, calendars, creators' predictions… |
| D2 | **Document processor** | Clean, deduplicate, summarise and tag news and other documents | `process(Document) → Document` | 2 | Dedupe and keywords → entities, topics, relevance to gold, sentiment |
| T1 | **Tool registry** | One catalogue of callable tools; each tool has one owner. **Source readers** (news, macro, calendars, voices) belong to the predictor in phases 1–2 and to the owning specialist from phase 3. **Memory & fact readers** (prices, `memory`, `get_prediction`, `store_as_of`, `scoreboard`, `open_items`) stay with the orchestrator in every phase. | `call(tool, input) → output` per tool contract | 1 | Source readers and memory & fact readers → analysis tools → **specialist-made tools** |
| T2 | **MCP gateway** | Carries every call (orchestrator → producers, specialist → its tools): checks the contract, permissions and budget, applies the time gate and the blind lock (§4.5), logs the call. Plumbing, not a choice. | MCP tool list per agent | 1 | Predictor's tools → each agent gets only its own |
| T3 | **Tool workshop** | Specialists write, test and register tools for their own categories; the orchestrator builds only cross-specialist tools nobody else owns. Sandbox, tests, your approval (Idea 1) | `propose_tool(code, spec, tests)` | 3 | Sandbox + tests + your review → the owner's toolbox, with usage scoring |
| A1 | **Agent runtime** | Run agents as persistent conversation threads | `ask(agent, thread, message) → reply` | 1 | One agent → many, with persistent threads (§4) |
| A2 | **Predictor / Orchestrator** | Turn context into a Prediction | `run(trigger) → Prediction` | 1 | Single predictor → orchestrator that reasons, cross-questions and calls the decision model |
| A3 | **Specialists** | Produce Reports in their domain, with a view and a carry-forward block (§4.5) | Request → Report | 3 | 4 specialists (§4) → more, configured |
| A4 | **Decision model (Judge)** | Calibrated yes/no, choice and score "stamps" | `judge(state, questions) → probabilities` | 5 | Jev adapter; same interface for any later model |
| R1 | **Prediction registry** | Write-once, hash-chained predictions and events; every scored decision with its decision snapshot | Prediction and snapshot contracts | 1 | Fields fill out as phases add views, journal fields and stamps |
| R2 | **Checks engine** | Resolve outcomes: came true or not, stops and targets, after-sale watch; from phase 3, close open cases at their deadline and score them | `resolve(now) → [Outcome]` | 1 | Prediction outcomes → trades, shadows, delay tracks → case expiry and size scores (3) → case range, timing and status scores (4) |
| R3 | **Paper ledger** | Cash, bars, fills, costs, net worth (R§3, R§6) | `order(...)`, `state()` | 2 | Ledger + costs → benchmark, seasons, tax fields |
| L1 | **Evaluator and scoreboard** | Score predictions, views, third-party forecasts, agents, tools and stamps against baselines, as of the cutoff | `score(window) → Scores`; from phase 2 the `scoreboard` producer | 1 | Hit rate and baseline → `scoreboard` (phase 2: counts by `n_ind`, blind vs final Brier, stickiness) → calibration, per-agent, **per-scenario** |
| L2 | **Scenario weights** | Learn which agent to trust in which situation (Idea 2) | `weights(scenario) → {agent: w}` | 5 | — → learned from logs, statistically gated |
| L3 | **Memory and lessons** | Memory lives in the store, write-once (§4.5): the orchestrator's exact past records, each specialist's carry-forward block, and lessons with evidence and expiry | `memory`, `get_prediction`, `store_as_of`, `open_items`, `last_run`, `remember`; `memory_analyst` through Request → Report | Memory 1, continuity 3, analyst 4 | `memory` 1.1.0, `get_prediction`, decision snapshots → `store_as_of`, `open_items`, lesson records (2) → specialists' continuity blocks and `last_run` (3) → `memory_analyst` (4) → keep or retire the analyst (5) |
| L4 | **Knowledge graph** | Entities and relations: countries, conflicts, central banks, drivers → gold | `graph.query/update` | 5 | — → maintained by agents, queried by the orchestrator |
| L5 | **Harness** | Replay past cycles, regression-test agents, compare variants, export training data | `replay(run_id, variant)` | 5 | — → evaluation harness for every change |
| I1 | **Notifier** (email through Gmail; replaced Telegram on 31 Oct 2026; WhatsApp possibly later) | Daily and weekly messages and alerts to your own inbox only; commands later | `send(Notification)` (`goldpaper.output.notifier`: the outbox, and the `gmail_smtp` sender once its app password is entered) | 1 | Daily prediction message → reports, alerts, vetoes |
| I2 | **Dashboard** | Private phone page | Read-only over the store | 2 | Prediction log and scores → full R§6 dashboard |
| X1 | **Guardrails** | Paper only; prices only from tools; write-once records; agent sandbox | Policy and enforcement | 1 | Grows with agent powers |
| X2 | **Budget governor** | Keep Claude usage within your Max plan | `allow(session_kind) → yes/no` | 1 | Daily cap → per-agent and per-conversation budgets |

---

## 3. Contracts: the part that must be right in phase 1

These are the shapes everything is built on. Field lists grow additively. **No field is ever removed or renamed** without a new major version. The Observation and Document rows give the names phase 1 implemented and froze (31 Oct 2026 review, finding 11): an earlier draft said `series`, `instrument`, `source`, `raw_ref` and `content_hash`; the stored names are `name`, `side`, `source_id`, `raw_sha256` and `fingerprint`, and phases 2–5 use these. The read side (Request, Report, Digest, Receipt) is specified in full in [SCHEMA.md](SCHEMA.md) and [`contracts/`](../contracts/), with tests.

| Contract | What it is | Key fields | First used |
| --- | --- | --- | --- |
| **Request → Report** | The one input and the one output of every information producer: tool, agent or composite ([SCHEMA.md](SCHEMA.md)) | Report: header, `status`, `summary`, `view` (the scored call), `findings[]`, `metrics[]`, `evidence[]`, `children[]`, `coverage`, problems, `extensions`. Report 1.1 adds `stored_at`, `opinion_stage` (blind or final) and `continuity` (a specialist's carry-forward block, phase 3). Report 1.2 adds `case_actions[]`: the cases a specialist's Report opened or updated (phase 3) | 1 |
| **Digest** | What a model reads of a Report | status, summary, view, metrics, top findings, problems. Digest 1.1 records the builder version (`BUILD_DIGEST_VERSION`) and also carries the continuity line: `pass`, `pass_reason`, `view_status`, `change_size`, `deep_age_hours`, `new_items_seen` | 1 |
| **Receipt** | What every write tool returns | record id, status, hash, field-level errors | 1 |
| **Records** (`records@1`) | What an exact-fact read returns (`get_prediction`, `store_as_of`, `open_items`, `last_run` (phase 3) and `similar_calls` (phase 4)) | `as_of`, `items[]` (`record_type, record_id, content_hash, stored_at, body`), problems | 1 |
| **Decision snapshot** (`snapshot@1`, ids `snp_`) | Exactly what the model saw when it made a scored decision. Written with every BUY, AVOID, HOLD, EXIT and amend. | stage-1 and stage-2 pack hashes, `seen[]` (report id, hash, `signals`, digest builder version), `read_ids`, lessons in force, `blind_view_ref`, model, Claude Code version, file hashes | 1 |
| **Lesson** (`lesson@1`) and **Invalidation** (`invalidation@1`) | An approved lesson, and the record that withdraws one. Lessons are never edited. | basis (`score_ref`, `study_ref` or `user_authored`), forward test against "no lesson", expiry, approval | 2 |
| **Case** (`case@1`, ids `cas_`) | An open situation that a specialist expects to move the price over several sessions (Idea 7). Opened by the owner of its category on a deep pass; written once, in the same transaction as the opening Report. | `label` (GEO-17…), `category`, `opened_by`, `run`, `as_of`, `stored_at`, `anchor` (TT-bar sell and world spot in force at `as_of`), `status_at_open`, `scenarios[2..4]`, `expected_move_pct`, `window_sessions` (1–24, fixed), `deadline_at` (holiday-aware, never moved), `calendar_ref`, `prior`, `resolution_rule`, `note` (the opener's one-line reason) | 3 |
| **Case event** (`case_event@1`, ids `cev_`) | Every later change to a case; cases are never edited. Updates come from the owner's Reports; code writes expiry and void; you write void. | `kind` (update\|expire\|void), `by`, `as_of`, `stored_at`, `status`, `anchor`, `scenarios` (reweighted or restated from today, converted by code), `expected_move_pct`, `note` | 3 |
| **Observation** | One measured value (stored; a Report's metrics are its read-side form) | `observation_id, asset, name` (the series: a metric name from `metrics.json`), `side` (buy, sell, spot, level…: the instrument's side), `value` (decimal string), `unit, source_id, source_tool, source_ts, observed_at, fetched_at, available_at, stored_at, status, flags[], reason, session_date, fetch_id, raw_sha256` (the raw reference), `mode, extra, schema_version` | 1 |
| **Document** | One piece of text or media: news, video, post, report (stored; a Report's evidence points to it). Phase 1 stores kind `news` only, as `NewsItem` in the `news_item` table; later kinds are rows of the same table with another `kind` and the same field names | `item_id, kind (news\|video\|post\|report\|transcript), source_id, feed_id, fixed_id, version, fingerprint` (the content hash: title and text), `title, url, published_at, modified_at, fetched_at, available_at, first_stored_at, stored_at, language, text_ref, text_sha256, categories[], keywords_version, is_old, late, fetch_id, mode, schema_version`. Added in phase 2/3 (new nullable columns, nothing renamed): `author_or_channel, summary, entities[], topics[]` | 1 |
| **Tool spec** | How a tool plugs in (your style) | `name, version, description, input_schema, output_schema, owner (human\|agent), tests_ref, status (draft\|approved\|retired)` | 1 |
| **Tool result** | The raw output of low-level readers such as your price tools; an adapter turns it into a Report | `schema_version, status (success\|partial\|error), retrieved_at, sources[], data, warnings[], errors[]` | 1 |
| **Agent spec** | One agent's definition | `name, role, version, prompt_ref, model, allowed_tools[], memory_scope (none\|self), output_contract, budget` | 1 |
| **Prediction** (`prediction@1`) | The call (R§6) | All R§6 fields (`entry, target, stop, horizon, size, confidence, rationale, sources, …`) + `origin, predictor_version, report_refs[], judge_call_refs[], scenario_tags[], snapshot_ref, prev_hash, hash`. Journal fields from phase 2: the starting base rate, `adjustment_reason`, up to 3 structured signposts | 1 |
| **Judge call** | One decision-model call | `id, run_id, model, model_version, scenario (weights), state_refs [(report_id, content_hash)], questions[], answers (probabilities)` | 5 (contract defined in 1) |
| **Run event** | One step in a run | `run_id, seq, ts, actor (agent/tool/system), type (trigger\|context\|tool_call\|message\|question\|answer\|report\|judge_call\|decision\|error\|blind_view\|reveal), payload_ref, refs[], prev_hash` | 1 |
| **Outcome** | What actually happened to a prediction, a view or a third-party forecast | `target_id, resolved_at, result (came_true\|false\|not_filled\|…), realized_value, baseline, notes` | 1 |

Why these matter:
- **One Report from day 1:** phase 1's tools and the predictor's own view already use the Report. When specialists arrive in phase 3, nothing downstream changes, and phase 1's views are already in the history the learning uses.
- **Run event from day 1:** phase 4's cross-questioning is just more `question` and `answer` events. Phase 5's training data is an export of these events.
- **`scenario_tags` from day 1:** situation-based trust (Idea 2) needs every view and outcome tagged with its situation, for example "conflict", "Fed week", "calm trend" or "post-Eid". Tagging starts early, so the data exists when the learning arrives.
- **`stored_at` and the decision snapshot from day 1:** memory is only safe if every read can be limited to what was stored by the cutoff, and if every past call can be shown with exactly what it saw (§4.5). Neither can be added to old records later.

---

## 4. Agents

### 4.1 Roster by phase

| Agent | Role | From phase |
| --- | --- | --- |
| **Predictor** | A single agent: reads prices, news and memory, writes its own Report (with a view) and a Prediction | 1 (becomes the orchestrator in 3) |
| **Orchestrator** ("the brain") | Hears all specialists, reasons, decides whom to question and when, calls the decision model with scenarios, writes the final Prediction. Its process isn't a fixed workflow (Ideas 1–3). | 3 |
| **Market voices** | What well-known YouTubers, content creators and signal-givers predict for gold; their track records | 3 (data sources researched in 2) |
| **Geopolitics and broad factors** | Wars, conflicts, sanctions, country reactions; scenarios with likelihood, timing, scale and after-effects | 3 |
| **Short-term technicals** | Recent candlesticks and chart patterns, local and world | 3 |
| **Long-term macro** | US inflation, the Fed, the dollar, stock markets, crypto, wars, over months | 3 |
| **Memory analyst** (`memory_analyst`) | Context about previous predictions only: the circumstances of past calls, similar past calls, weekly post-mortems. No view, never grades, cites a record for every claim; code computes every number. Asked only after the blind view. Kept only if a random A/B test shows it helps. | 4 |
| **Decision model (Jev)** | Calibrated stamps: hold/buy/sell, yes/no answers, scores. Not an LLM. | 5 |
| **Learning reviewer** (optional) | Weekly: reads the scoreboard and logs, proposes lessons and weight changes, keeps the tag vocabulary, graded by the harness, never by itself. Separate from the memory analyst. | 5 |

### 4.2 How agents talk: persistent threads, not one-time spawns (Idea 2)

- Each specialist has a **thread**: a persistent conversation with its own history for the cycle. Across cycles, its memory is the carry-forward block in its own stored Reports (from phase 3, §4.5). A session is never resumed across runs.
- The orchestrator talks to a specialist with **`ask_specialist(name, message)`**. The runtime resumes that specialist's thread within the run, so the specialist remembers what it said and can be cross-questioned. Concretely, with Claude Code headless on your Max plan: a stored session ID, resumed with `claude -p --resume`. That's to be confirmed in phase 3; the `ask(agent, thread, message)` interface hides the mechanism, so it can change later.
- **Every message, both ways, is a run event** (§3). Phase 4's back-and-forth needs no new storage.
- **The decision model is called like a specialist** (`ask_judge(scenario, questions)`), but returns probabilities instead of text (Ideas 3–4).

### 4.3 What stays fixed even for a free-thinking orchestrator

- **Paper only.** No broker, no real money.
- **Prices come from tools**, never from memory.
- **Predictions are write-once.**
- **Every step is logged.**
- **The budget is respected.**
- **Every read passes the time gate**, and **no open call is shown before the blind view** (§4.5).

Everything else is the orchestrator's choice: what to ask, whom, how often, and which tools to build.

### 4.4 Who calls what (no tool and specialist answering the same question)

- **Facts direct, analysis delegated.** The orchestrator keeps only tools that return facts it must quote exactly: prices, memory, `get_prediction`, `store_as_of` (past cutoffs only), `scoreboard`, `open_items` and its paper account. It also keeps drill-down into stored Reports, Jev (phase 5) and the write tools. These memory & fact readers stay with it in every phase. Source readers (today's news, macro, calendars, voices) and analysis tools belong to specialists from phase 3, so today's sources reach the orchestrator only through the specialist that owns them. In phases 1–2, when there are no specialists, the predictor calls them itself.
- **Blind first, then reveal.** On a follow-up, the orchestrator first writes a blind view from the stage-1 pack, without its open calls. Only then does the runtime reveal stage 2 and let it write its final view (§4.5). `memory_analyst` is asked only in stage 2.
- **One owner per category.** Each category in the registry has exactly one active producer (checked by the contract tests). When `news` becomes an agent, the news tool leaves the orchestrator's list and becomes that agent's own tool.
- **Scheduled reviews ask every specialist**, with the same cutoff, so each is scored every time. The orchestrator's judgement goes into follow-ups: whom to cross-question, about what, when to ask Jev.
- **Event checks ask the owner** of the triggering category, found from the registry.
- **Every tool has exactly one owner (split by owner).** A specialist builds the tools for its own categories. The orchestrator builds only cross-specialist tools that no specialist owns, such as `remaining_move_after_costs`, which mixes the news story, the Karachi lag and costs. If it needs something inside a specialist's domain, it files a request and that specialist builds it. You approve every new tool before it is used.

### 4.5 Memory and the two guards (Idea 8, accepted 30 Oct 2026)

Full design: [research 10](research/10-idea8-memory.md).

- **Memory lives in the store, write-once.** There are no editable notebooks and no session memory: `autoMemoryEnabled` is off, agent files with `memory:` frontmatter are rejected, and no session is resumed across runs (`root_run_id`).
- **The orchestrator's memory (every phase).** Code tools return exact records: its past calls with outcomes and their **decision snapshots** (`get_prediction`), approved lessons and resolved past calls (`memory`), its scores (`scoreboard`), its open items (`open_items`), and the store as it stood at a past call's cutoff, including items it was never shown (`store_as_of`). The by-id tools return `records@1`; `memory` and `scoreboard` return a Digest.
- **Each specialist's memory (phase 3).** A short carry-forward block, `continuity`, inside its own Reports: what it builds on, whether its view is new, carried or revised, and up to 5 watch items, each with a structured test. It reads its own back with `last_run`; no one else's.
- **Surface and deep passes (Idea 6, phase 3).** Code chooses the pass before the session. A surface pass re-issues the view from `last_run`. A deep pass runs when a watch test trips, the last deep pass is 7 days old, 3 minor changes have built up (or one major), a high-impact calendar event is due, or the orchestrator asks. On about 1 quiet day in 10, a **blind audit** runs a deep pass with no carry-forward block, to measure how sticky the specialist is.
- **The memory analyst (phase 4).** Context about previous predictions, asked only in stage 2, at most 4 sessions a week, retired by default unless its A/B test passes (§4.1).
- **Guard 1, the time gate.** A run with cutoff T reads a record only if it belongs to the same run (same root) with `as_of` ≤ T, or it is a live record with `stored_at` ≤ T. `stored_at` is when our store received it. Replays, tests and backfills live in a separate database file, so they never reach a live run. A read past the gate gets `NOT_AVAILABLE_AT_CUTOFF`.
- **Guard 2, blind first.** The context comes in two stages. Stage 1 holds prices, the trigger, the specialists' Digests (the source readers' in phases 1–2), up to 3 lessons and the goal file. Until the blind view is stored (run event `blind_view`), the gateway answers `RECORD_LOCKED_UNTIL_BLIND` for open calls, the account, positions and exits, open cases and case events, `open_items`, `remaining_move_after_costs`, other runs' `predictor` Reports and Digests, and the memory analyst. Then a `reveal` event opens stage 2 and the orchestrator writes its final view. Past calls are shown as "prd_… (cutoff …)", never as "your view". Only final views count in track records; the scoreboard shows blind vs final, and if final doesn't beat blind at the D15 gate, old calls stop being shown before the decision.
- **Lessons.** Each needs a basis, a forward test against "no lesson", an expiry and approval. **You approve each lesson until phase 5; from phase 5 a grader approves and you have a 3-day veto** (PLAN D16). A lesson is withdrawn by an invalidation record, never edited. `LESSONS.md` is generated from the lesson records.

---

## 5. Tools

**One contract for every tool**: every reading tool returns a Report ([SCHEMA.md](SCHEMA.md)), except the exact-fact readers by id (`get_prediction`, `store_as_of`, `open_items`, `last_run` (phase 3) and `similar_calls` (phase 4)), which return `records@1`; every writing tool returns a Receipt. Low-level readers such as your price tools keep their own raw output in your style (fixed output, fail closed, decimal strings, timestamps with a zone, robots.txt and terms respected), and an adapter maps it into a Report.

| Group | Tools | Phase |
| --- | --- | --- |
| Prices | `live_gold_rate` ✅, `association_rate` ✅ | 1 |
| News | `news_feeds` (Pakistani and Fed RSS), `news_search` (GDELT) | 1 |
| Agent essentials | `ask(prices\|news\|memory)`, `get_report` and `get_finding` (as of the run's cutoff), `get_prediction`, `write_opinion` (stage blind or final), `write_prediction` (also writes the decision snapshot), `remember` | 1 |
| Memory & fact readers | `store_as_of`, `open_items`, `ask("scoreboard")` (2) · `last_run`, each specialist's own (3) · `remaining_move_after_costs`, the orchestrator's own cross-specialist tool, built in the workshop with your approval (3) · `similar_calls`, the memory analyst's own (4). The move since a case or call comes from one code function, `move_since`, which no agent calls. Owners and details: [TOOLS.md](TOOLS.md) §F | 2–4 |
| More data | `usdpkr_interbank`, `macro_series`, `fed_funds_rate`, `crypto_mood`, `pakistan_calendar`, `economic_calendar` | 2 |
| Market voices | Creators' predictions (YouTube and others): **sources and permissions researched first** (YouTube's terms and API, transcripts) | 2 (research), 3 (agent) |
| Analysis | `build_candles`, `indicators`, `candlestick_patterns`, `support_resistance`, `render_chart` (image for agents), `volatility`, `trend_regime`, `cost_calculator`, `base_rate`, `event_study` (TOOLS B13's descriptive part, run weekly by code; outside view only) | 2 |
| Paper trading | `paper_order`, `amend_limits`, `ledger_state` | 2 |
| Conversation | `ask_specialist`, `schedule_wakeup` | 4 |
| Decision model | `ask_judge` (Jev adapter) | 5 |
| Self-made | Anything an agent builds in the tool workshop, after tests and review | 3 onward |

**Who builds tools.** I build the platform tools a phase needs, following your 7-step method. From phase 3, **agents can build their own** in the tool workshop: sandboxed code, a spec, tests, then registration. Their usefulness is scored like everything else (Idea 1).

---

## 6. Runtime and deployment

| Part | Choice | Why |
| --- | --- | --- |
| Language | Python | Your tools, the analysis ecosystem |
| Agents | Claude Code headless on your Max plan (R§2); persistent sessions for threads | Decided runtime; no API key |
| Agent ↔ tools | A local MCP server exposing the tool registry | Claude Code's standard tool route; one permission point |
| Storage | SQLite with a single-writer service, raw files on disk, everything append-only | Simple now; same repository interface if it grows to Postgres |
| Scheduling | systemd timers, plus a trigger queue | Reliable, catches up after reboots |
| Decision model | HTTP adapter to Jev (route and key from you, phase 5) | Interface already fixed in phase 1 |
| Messages | The notifier: plain-text email through Gmail (the AI's own account, an app password over SMTP/TLS) to your one inbox; WhatsApp possibly later | Reaches your phone; standard library only |
| Backups and watchdog | GitHub pull of encrypted backups + healthchecks.io (D28) | Survives a VPS failure |
| Code home | Private GitHub repo (to be attached) | History, review, deploy |

---

## 7. Roadmap

Each phase:
- starts with you choosing **what to build and how deep**;
- ends with a **measured result**;
- adds components behind existing contracts, so **earlier phases are extended, never rebuilt**.

### Phase 1: Foundation and a working predictor ("reads the gold price, reads the news, gives a prediction")

| Build | Notes |
| --- | --- |
| 1.1 **Skeleton and contracts** | Repo layout; the §3 contracts in code with validation ([`contracts/`](../contracts/) is drafted, with tests); config |
| 1.2 **Platform minimum** | Store, run log, scheduler, notifier send (outbox, then email through Gmail), backup, heartbeat |
| 1.3 **Collectors** | Your `live_gold_rate` and `association_rate` (every 15–30 min); news feeds and news search (every 15–60 min) |
| 1.4 **Predictor v1** | One Claude agent, once a day after the association rate: reads a context pack (prices + news), writes its own **Report** (a scored view) and a **Prediction** (R§6 fields) |
| 1.5 **Prediction registry + checks** | Write-once, hash-chained; resolves came-true when the horizon ends |
| 1.6 **Scoreboard v1** | Hit rate against the no-skill baseline, shown in the daily message |
| 1.7 **Memory guards** | The time gate (same-root and live-only `stored_at` rules); `stored_at` and `opinion_stage` on Reports; a decision snapshot on every scored decision; the two-stage pack and the blind lock; `memory` 1.1.0; `get_prediction` (call, snapshot, outcome); the guarded `get_report`; `records@1`; a separate replay store; no session resumed across runs (§4.5) |

**Done when:** 2–4 weeks of daily predictions, each traceable in the run log and resolved automatically. Data gaps are explained.

### Phase 2: More information, better predictions

| Build | Notes |
| --- | --- |
| 2.1 **More collectors** | USD/PKR (SBP), macro, crypto, calendars, more permitted news |
| 2.2 **Document processor** | Deduplicate, summarise, tag entities, topics and relevance; scenario tags |
| 2.3 **Analysis tools** | Candles, indicators, candlestick patterns, chart images, volatility, cost calculator |
| 2.4 **Context builder v2** | A richer evidence pack for the predictor |
| 2.5 **Paper ledger** | Costs, bars, benchmark (holding 2 tola), after-sale watch |
| 2.6 **Variants** | Prompt and strategy versions run side by side on the same days |
| 2.7 **Dashboard v1** | Predictions, outcomes, scores |
| 2.8 **Market-voices research** | Which creator and signal sources can be read, legally and reliably |
| 2.9 **Memory reads and the journal** | `since` in `get_prediction`; `store_as_of`, `scoreboard` and `open_items`; journal fields on predictions (starting base rate, `adjustment_reason`, up to 3 signposts); lesson and invalidation records; `memory/sample@1`; the new vocabularies; the pack's memory section; one `climatology()` and one `record()` function |
| 2.10 **Studies and specifications** (Idea 7) | The lag-model and event-study specifications (TOOLS B12, B13) written and hashed into the chain before Season 1 and before any history is loaded (DESIGN §6.2); the descriptive `event_study` (B13), run weekly by code, outside view only; the unit `sessions`; the association gap on your dashboard, for you only. B12's estimation and its pass test (DESIGN §6.3) keep their place |

**Done when:** the phase 2 predictor beats phase 1 on the same days (paired comparison), with calibration shown.

### Phase 3: Specialists and reasoning

| Build | Notes |
| --- | --- |
| 3.1 **Agent runtime** | Roles from config; threads |
| 3.2 **Four specialists** | Market voices, geopolitics, short-term technicals, long-term macro. Each returns Reports. |
| 3.3 **Orchestrator v1** | Reasons over the specialists' Reports in one pass and writes the Prediction |
| 3.4 **Per-agent scoring** | Every specialist's views scored separately |
| 3.5 **Tool workshop** | Agents create, test and register tools in a sandbox (Idea 1) |
| 3.6 **Specialist memory** | The continuity block and `last_run`; watch tests; the carry and correction rules; template Requests for scheduled reviews; surface and deep passes chosen by code, with blind audits (Idea 6); market voices reads forecaster records |
| 3.7 **Open cases** (Idea 7) | The owner of an event's category opens a case on a deep pass and updates it through its Reports: `case@1` and `case_event@1`, Report and llm-output 1.2, the case writer with Receipts. Code measures the move since open (`move_since`), adds cases to `last_run` and `open_items`, builds the stage-2 open-cases table (facts only), locks cases until the blind view, refuses case labels in Report text (`CASE_TEXT_LEAK`), expires and voids cases, and scores their expected size (the scoreboard's `cases` line). The orchestrator builds `remaining_move_after_costs` in the workshop, and you approve it before use. Phase 4 adds range, timing and status scores and `memory_analyst`'s case reads; phase 5 your `void` command (with the notifier's commands; E2, named Telegram commands in `case_event@1`) ([research 11](research/11-idea7-cases.md)) |

**Done when:** the orchestrator is at least as good as phase 2, and each specialist has its own track record.

### Phase 4: Conversation, the orchestrator talking back

| Build | Notes |
| --- | --- |
| 4.1 **Persistent specialist threads** | `ask_specialist` |
| 4.2 **Cross-questioning** | Likelihood, timing, scale, counter-evidence, after-effects (Idea 2) |
| 4.3 **Disagreement detection** | Up versus down; majority versus minority |
| 4.4 **Budget per conversation** | Keeps the Max plan in bounds |
| 4.5 **Memory analyst** | `memory_analyst` with its `similar_calls` tool; weekly post-mortems; `context` asks; the A/B test that keeps it only if it helps |

**Done when:** conversations are fully logged, and their effect on prediction quality is measured.

### Phase 5: Judgement, learning, memory, graph, harness

| Build | Notes |
| --- | --- |
| 5.1 **Decision model** | Jev adapter; scenario calls with different weights; yes/no stamps; going back to specialists when a stamp disagrees (Ideas 3–4) |
| 5.2 **Scenario voting rights** | Learn which agent to trust in which situation from the logged outcomes, with statistical gates so luck isn't mistaken for skill (Idea 2) |
| 5.3 **Memory: lessons and review** | Lesson approval moves to a grader, with your 3-day veto (D16); until now you approve each lesson. The Learning reviewer (optional, separate from the memory analyst) proposes lessons and keeps the tag vocabulary. Keep or retire the memory analyst on its A/B result. |
| 5.4 **Knowledge graph** | Entities and relations behind gold moves; nodes carry `stored_at` and are read through the gateway |
| 5.5 **Harness engineering** | Replay past cycles, regression tests for agents, variant comparison, export of training data from the logs. Replays obey the time gate; replays dated before the model's training cutoff test plumbing only. |

**Done when:** each part is measured against the version without it.

### Later

- **Category 1:** Shariah PSX and US stocks on the same core.
- **Training our own models** on the accumulated logs.

---

## 8. What earlier phases must already do, so later phases don't force a rebuild

| Later need | What phase 1 already does |
| --- | --- |
| Specialists (phase 3) | Phase 1's tools and predictor already return the same **Report** a specialist will |
| Cross-questioning (phase 4) | The run log already has `question` and `answer` event types |
| Decision model (phase 5) | The **Judge call** contract and `judge_call_refs` in Prediction exist, unused at first |
| Scenario voting rights (phase 5) | **`scenario_tags`** are recorded on views, findings and predictions from the first day |
| Training from logs (phase 5) | The run log stores full inputs and outputs (by reference), with hashes |
| Memory and post-mortems (phases 2–5) | Every record has `stored_at`; every scored decision has a decision snapshot; the time gate and the blind lock work from the first cycle |
| Agent-made tools (phase 3) | Tools already follow one spec and registry, with `owner = human \| agent` |
| More assets (later) | `asset` is on every record |
| Better storage (any time) | Everything goes through repository functions, not raw SQL scattered around |

---

## 9. Decisions at the start of phase 1 (your call when we start)

| # | Decision | Recommendation |
| --- | --- | --- |
| 1 | Repo: create the private GitHub repo and attach it to the session | Needed before any build |
| 2 | Contracts as in §3 and [SCHEMA.md](SCHEMA.md) (its §15 lists the open choices) | Approve; they grow additively |
| 3 | Predictor v1 schedule and horizon | Once a day after the association rate; horizon about 2 weeks (R§3) |
| 4 | News sources for phase 1 | Business Recorder and APP RSS, plus GDELT search |
| 5 | Storage | SQLite + raw files (from PLAN D7/D24) |
| 6 | Packages | Standard library to start; any package listed with its licence for your yes |
| 7 | Messages (email through Gmail; it replaced Telegram) | Decided 31 Oct 2026: the AI's own Gmail account emails your one inbox (a list, group or channel would republish pakgold's prices, so it is refused); WhatsApp possibly later |
