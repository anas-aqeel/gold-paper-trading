# Architecture

## 1. The rule
- Stores are append-only: rows and records are never edited; corrections are new records.
- One writer service owns the store; every other job reads it read-only.
- Observations, reports and decisions carry `asset` (gold first), so other assets reuse the core.

## 2. Layers at a glance
| Layer | Parts | Module |
| --- | --- | --- |
| 0 Platform | Timers, locks, health, heartbeat, backups, installer | `ops/`, `cli.py`, `deploy/` |
| 1 Data | Collectors, history backfill, data checks, news dedupe, single writer, store | `data/` |
| 2 Tools | Readers (prices, news, macro and calendar, voices; price and news history, article text), analysis (base rates, daily range, rupee result after costs, long view, technicals), unit and currency conversion, time gate, digest, a brief per session | `knowledge/`, `units.py` |
| 3 Agents | Cycle runner (scheduled and event runs), a gateway per session, web log, session runner, the quick story check, budget governor (our own usage count), predictor and critic; with `[agent] specialists`, news, voices, macro, local and technicals as sub-agents of predictor session 1 (pass picker, frame: at most two at once) | `agent/`, `agent_home/<role>/` |
| 4 Decisions and records | Write tools in their order (reasoning, draft view, critique, final view, decision), receipts, hash chain, snapshot, run log, paper ledger, scoreboard (every view, each specialist's and their plain average, keep-or-drop lines, Gate G, the voices' track records), the hourly check | `records/`, `decision/` |
| 5 Interfaces | Messages (each run's, full or one line and a link; the Gate G report), outbox, Gmail sender; the owner's dashboard (tailnet only, read-only store) and its controls (spooled, carried out by root against a whitelist) | `output/`, `ops/control.py` |
| Shared | Rules and settings, contracts and registries, time, ids, types | `config.py`, `contracts.py`, `timeutil.py`, `ids.py`, `types.py` |

## 3. Stored records
| Record | What it is | Contract |
| --- | --- | --- |
| Observation | One price reading with source, times, status and flags | `observation` table |
| NewsItem | One version of a news item: fixed id, fingerprint, times, categories | `news_item` table |
| FetchLog | One request: outcome, HTTP status, ETag, Last-Modified, counts | `fetch_log` table |
| Report | A tool's output: status, findings, metrics, `stored_at`. Also the predictor's view (`views` for days, weeks and months; drivers; `predictor/signals@1`: levels to re-decide at with their evidence, what changed, wake-ups, proposed trade, long view, answers) and the critic's critique (objections, checklist), and a specialist's Report (views, findings, `continuity`; voices: dated calls `voice/call@1` and a digest; technicals: which of code's levels comes first, and the levels; any: a `tool_request`, stored for you, never built) | `report` |
| Decision | BUY n, SELL n or HOLD as the final view proposes, its fill at the stored TT-bar price, reason, snapshot ref, view ref, contested | `decision` |
| Reasoning | The self-questioning before the draft view: 3 to 5 scenarios with evidence (ids or URLs), a pre-mortem | `reasoning` |
| Snapshot | What the model saw at the decision: the brief's hash, seen reports, read ids, the web log, both agent homes' hashes | `snapshot` |
| Receipt | What every write returns: id, status, hash, field errors | `receipt` |

## 4. One cycle
```
collect at run start ──▶ writer (checks, dedupe) ──▶ store (append-only)
                                               │  cutoff after collection (12:00 and 18:00 PKT runs)
                                               ▼
cycle runner: data gate, budget, time budget; each session fresh, its own home, gateway and brief (code facts, ids)
   predictor session 1 ◀──▶ readers, analysis, web (logged) → reasoning → draft view
     (specialists on: first asks the five specialists, two at a time, sub-agents with their own tools and
      categories, one Report each; the predictor's readers leave their categories to them)
   critic              ◀──▶ readers, analysis, web (logged) → critique (C1–C13)
   predictor session 2 ◀──▶ the same tools → answers, final view → decision as the final proposes
   round 2 only by rule: the critic again, then a fresh predictor session; at most 2 critiques
                                               ▼
     decision + snapshot (hash chain) ──▶ paper ledger ──▶ email ──▶ encrypted backup
every step ──▶ run log

hourly check (code only) ──▶ the last final view's wake-ups; the safety net: a 2% move, a level crossed, a breaking
                            story (quick check) ──▶ event alert
                         └─▶ gate (a wake-up each check, the safety net 1 a day; 90 min from a run) ──▶ event run:
                             the cycle above, 1 critique
```
- Model-written text (views, critiques, news) reaches a session only as a quoted tool result, never in a brief.
- Each role's skills are in its system prompt, always in force; a specialist's is its sub-agent prompt.
- One flat band (TT-bar sell − buy + packing) for every view, base rate and score.
- Code checks each number a record's text claims: a brief, tool answer, web result or record read showed it (not a
  critique, not an echo of the call's own input but `remaining_move_after_costs`' and `bracket_odds`' prices), or it
  is the difference, midpoint, % change or share of found numbers written with it. A driver's or a specialist
  finding's news item must be opened with `read_news`, its page fetched with WebFetch; session 1's draft needs every
  specialist Report of the run read in full with `get_report`.
- Levels are points to re-decide, never orders, stop-losses or paper fills; wake-ups are the analyst's, checked by code.
- The dashboard never writes the store: a control is a spooled request that `control apply` (root, no network)
  checks against a fixed whitelist, carries out, records and confirms by email. The run times live in one file,
  `control/schedule.json`, which the code's run slots and the run timer's drop-in both follow.

## 5. Data sources
Keyless, each a `feeds.json` row of an active `sources.json` source (its terms and how to cite it), read at each run's
collection; a 401/403 pauses the source.

| Source | Gives |
| --- | --- |
| pakgold.net, livepriceofgold.com, sarafa.pk, gold-api.com; kitco.com's gold quote | TT-bar and Rawa prices, world spot, open-market dollar, the sarafa card; Kitco's quote, a check on world spot |
| Business Recorder (its print batch read at 04:50 PKT), APP, Dawn, The Express Tribune, BBC World, the Fed; GDELT | News |
| Saxo (Ole Hansen), CPM Group, Marc to Market, Robin Brooks, ING THINK, Zeal LLC, Kitco NEWS (podcast and articles) | Voices' notes, read only by the voices reader |
| Kalshi | Prediction-market odds: gold's next daily close and the Fed's next decision (ladders) |
| LBMA forecast survey (yearly page) | Each analyst's average, high and low for the year, and their mean |
| U.S. Treasury yield curves | 3-month, 1-year and 10-year yields, the 10-year real yield (daily) |
| ECB reference rates | The dollar index, computed with the DXY formula (daily) |
| APP's interbank post | The SBP interbank dollar close (Mon–Fri) |
| CFTC Commitments of Traders | COMEX gold managed-money longs and shorts (weekly) |
| `contracts/calendar.json` (by hand) | FOMC, US CPI and jobs, holidays and Eid; SBP MPC dates you copy in |
| NBP, Deutsche Bundesbank (`cli backfill`, once) | World gold daily from 2013 (in dollars at NBP's rate, dated the market day it prices: the business day before); the older rupee rate, twice a month |
