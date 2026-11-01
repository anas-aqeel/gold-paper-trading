# Architecture

## 1. The rule
- Stores are append-only: rows and records are never edited; corrections are new records.
- One writer service owns the store; every other job reads it read-only.
- Observations, reports and decisions carry `asset` (gold first), so other assets reuse the core.

## 2. Layers at a glance
| Layer | Phase 1 parts | Module |
| --- | --- | --- |
| 0 Platform | Timers, locks, health, heartbeat, backups, installer | `ops/`, `cli.py`, `deploy/` |
| 1 Data | Collectors, data checks, news dedupe, single writer, store | `data/` |
| 2 Tools | Readers, unit and currency conversion, time gate, blind lock, digest, context builder | `knowledge/`, `units.py` |
| 3 Agents | Tool gateway, session runner, budget governor, predictor v1 | `agent/`, `agent_home/` |
| 4 Decisions and records | Write tools, receipts, hash chain, snapshot, run log, paper ledger | `records/`, `decision/` |
| 5 Interfaces | Messages, outbox, Gmail sender | `output/` |
| Shared | Rules and settings, contracts and registries, time, ids, types | `config.py`, `contracts.py`, `timeutil.py`, `ids.py`, `types.py` |

## 3. Stored records
| Record | What it is | Contract |
| --- | --- | --- |
| Observation | One price reading with source, times, status and flags | `observation` table |
| NewsItem | One version of a news item: fixed id, fingerprint, times, categories | `news_item` table |
| FetchLog | One request: outcome, HTTP status, ETag, Last-Modified, counts | `fetch_log` table |
| Report | A tool's or the predictor's output: status, view, findings, metrics, `stored_at`, `opinion_stage` | `report` |
| Decision | BUY n, SELL n or HOLD, its fill at the stored TT-bar price, reason, snapshot ref | `decision` |
| Snapshot | What the model saw at the decision: pack hashes, seen reports, read ids | `snapshot` |
| Receipt | What every write returns: id, status, hash, field errors | `receipt` |

## 4. One cycle
```
collect at run start ──▶ writer (checks, dedupe) ──▶ store (append-only)
                                               │  cutoff after collection (12:00 and 18:00 PKT runs)
                                               ▼
context builder ──▶ stage-1 brief ──▶ [ predictor session ] ◀──▶ gateway: readers (gate, blind lock), write tools
                                               │  blind view → stage 2 (portfolio) → reasoning → one decision
                                               ▼
     reasoning, decision + snapshot (hash chain) ──▶ paper ledger ──▶ email ──▶ encrypted backup
every step ──▶ run log
```
