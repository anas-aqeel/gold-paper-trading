# Architecture

## 1. The rule
- Stores are append-only: rows and records are never edited; outcomes and corrections are new records.
- One writer service owns the store; every other job reads it read-only.
- Observations, reports, predictions and requests carry `asset` (gold first), so other assets reuse the core.
- Record fields are only added, never renamed or removed (PHASE1 Q19).

## 2. Layers at a glance
| Layer | Phase 1 parts | Module |
| --- | --- | --- |
| 0 Platform | Timers, locks, health, heartbeat, backups, installer | `ops/`, `cli.py`, `deploy/` |
| 1 Data | Collectors, data checks, news dedupe, single writer, store | `data/` |
| 2 Tools | Readers, time gate, blind lock, digest, context builder | `knowledge/` |
| 3 Agents | Tool gateway, session runner, budget governor, predictor v1 | `agent/`, `agent_home/` |
| 4 Decisions and records | Write tools, receipts, hash chain, snapshot, baseline, run log, checks engine | `records/`, `decision/` |
| 5 Learning | Scoreboard v1 | `decision/scoreboard.py` |
| 6 Interfaces | Messages, outbox, Gmail sender | `output/` |
| Shared | Rules and settings, contracts and registries, time, ids, types | `config.py`, `contracts.py`, `timeutil.py`, `ids.py`, `types.py` |

## 3. Stored records
| Record | What it is | Contract |
| --- | --- | --- |
| Observation | One price reading with source, times, status and flags | `observation` table |
| NewsItem | One version of a news item: fixed id, fingerprint, times, categories | `news_item` table |
| FetchLog | One request: outcome, HTTP status, ETag, Last-Modified, counts | `fetch_log` table |
| Report 1.1 | A tool's or the predictor's output: status, view, findings, metrics, `stored_at`, `opinion_stage` | `report` |
| Prediction | The call: BUY or AVOID, entry, target, stop, horizon, baseline, snapshot ref | `prediction` |
| Snapshot | What the model saw at the call: pack hashes, seen reports, read ids | `snapshot` |
| Receipt | What every write returns: id, status, hash, field errors | `receipt` |
| Outcome | How a call or view resolved: result, values, baseline | `outcome` record |
| lesson_proposal | A lesson the predictor proposes with `remember`; listed weekly, never shown back | `lesson_proposal` record |

## 4. One cycle
```
collectors ──▶ writer (checks, dedupe) ──▶ store (append-only)
                                               │  cutoff 18:00 PKT
                                               ▼
context builder ──▶ stage-1 brief ──▶ [ predictor session ] ◀──▶ gateway: readers (gate, blind lock), write tools
                                               │  blind view → stage 2 → final view → one call
                                               ▼
                 records + snapshot (hash chain) ──▶ checks engine ──▶ outcomes ──▶ scoreboard ──▶ email
every step ──▶ run log
```

## 5. Later phases
- **P2:** more data and news, summaries, analysis tools, paper account, variants, dashboard, lessons in use.
- **P3:** four specialists and an orchestrator, per-agent scoring, tool workshop, open cases.
- **P4:** persistent specialist threads, cross-questioning, memory analyst.
- **P5:** decision model, scenario voting rights, knowledge graph, replay harness, training-data export.
- **Later:** Shariah PSX and US stocks on the same core.

Full design: branch design-history
