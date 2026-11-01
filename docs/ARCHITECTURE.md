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
| 2 Tools | Readers (with price and news history), unit and currency conversion, time gate, digest, context builder | `knowledge/`, `units.py` |
| 3 Agents | Tool gateway, web log, session runner, budget governor, predictor v1 | `agent/`, `agent_home/` |
| 4 Decisions and records | Write tools, receipts, hash chain, snapshot, run log, paper ledger | `records/`, `decision/` |
| 5 Interfaces | Messages, outbox, Gmail sender | `output/` |
| Shared | Rules and settings, contracts and registries, time, ids, types | `config.py`, `contracts.py`, `timeutil.py`, `ids.py`, `types.py` |

## 3. Stored records
| Record | What it is | Contract |
| --- | --- | --- |
| Observation | One price reading with source, times, status and flags | `observation` table |
| NewsItem | One version of a news item: fixed id, fingerprint, times, categories | `news_item` table |
| FetchLog | One request: outcome, HTTP status, ETag, Last-Modified, counts | `fetch_log` table |
| Report | A tool's output: status, findings, metrics, `stored_at` | `report` |
| Decision | BUY n, SELL n or HOLD, its fill at the stored TT-bar price, reason, snapshot ref | `decision` |
| Reasoning | The self-questioning before a decision: 3 to 5 scenarios with evidence (ids or URLs), a pre-mortem | `reasoning` |
| Snapshot | What the model saw at the decision: the brief's hash, seen reports, read ids, the web log | `snapshot` |
| Receipt | What every write returns: id, status, hash, field errors | `receipt` |

## 4. One cycle
```
collect at run start ──▶ writer (checks, dedupe) ──▶ store (append-only)
                                               │  cutoff after collection (12:00 and 18:00 PKT runs)
                                               ▼
context builder ──▶ brief (portfolio) ──▶ [ predictor session ] ◀──▶ gateway: readers (time gate), write tools
                                               │  ◀──▶ web search and fetch (logged)
                                               │  research as it judges best → reasoning → one decision
                                               ▼
     reasoning, decision + snapshot (hash chain) ──▶ paper ledger ──▶ email ──▶ encrypted backup
every step ──▶ run log
```
