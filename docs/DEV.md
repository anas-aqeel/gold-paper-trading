# Developer guide

How to set up, test and change the system ([PHASE1.md](PHASE1.md) and the critic loop); layers in
[ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Set up
```sh
python3.12 -m venv .venv                                                   # >= 3.11
.venv/bin/pip install --require-hashes --no-deps -r requirements-dev.lock  # Linux x86_64, CPython 3.12
```
Other platforms: `pip install -r requirements-dev.txt` (same pins, no hashes). The package runs from `src/` without
installing (pytest's `pythonpath`, or `PYTHONPATH=src`): `python -m goldpaper.cli`.

| Package | Version | Licence | Why |
| --- | --- | --- | --- |
| claude-agent-sdk | 0.2.176 | MIT | Agent runtime; bundles the Claude Code CLI 2.1.316 |
| jsonschema | 4.26.0 | MIT | Record formats (`contracts/`) |
| pytest (dev) | 9.2.0 | MIT | Tests |

The SDK's own dependencies are pinned with hashes in `requirements.lock`; never import them.

Ponytail (dev only): three instruction files in `.claude/skills/` (MIT, commit 96608e0; licence in `.claude/PONYTAIL-LICENSE`), no code, plugin or hook.
They run only when typed: `/ponytail` (full or lite, never ultra), `/ponytail-review` before each commit, `/ponytail-audit` before each release tag; this guide wins where they differ.
`.gitattributes` keeps `.claude/` and `CLAUDE.md` out of every release; nothing ponytail goes in `agent_home/` (both tested).

## 2. Tests
```sh
.venv/bin/python -m pytest -q
```
- `tests/integration/test_cycle.py` runs the cycle end to end on the real parts, from recorded fixtures to the outbox;
  only the network, the page readers (their sample outputs) and the model (`FakeCycle`, a scripted `FakeModel` per
  session) are replaced. After the keyless backfill, three days of 12:00 and 18:00 runs:
  - BUY 2 with levels, after session 2 accepts a blocking objection; HOLD;
  - a crash and its retry: a draft refused for cash, a decision unlike the final view refused, HOLD;
  - a suspect TT-bar (no session); SELL 1 through round 2 (a struck target, contested); SELL the rest.
  Each session 1 reads an article, the analysis tools, a simulated web search and fetch; every email and the final
  books are checked. Then a run with pakgold down, and news feeds down then partial.
- The page readers' samples were read on 27 Oct 2026; `retime` shifts every timestamp in a copy of a sample by the same
  amount. The macro, Dawn, Tribune and ING fixtures were recorded on 5 Nov 2026, the voices fixtures on 7 Nov 2026,
  Kitco's news and price pages, its article JSON and ING's article page on 8 Nov 2026, trimmed; APP's gold-rate posts
  of 2019-2026 (`backfill/app-gold.json`) on 23 Nov 2026, cut to their first paragraphs.
- Never run a file in `src/goldpaper/` as a script: `types.py` would shadow the standard library. Use `python -m goldpaper.<module>`.

## 3. Module map
**Owner** = the only one who edits the file; anyone else goes through §6.

| Path | Does | Owner | PHASE1 section |
| --- | --- | --- | --- |
| `src/goldpaper/types.py` | Shared dataclasses | scaffolder | — |
| `src/goldpaper/config.py` | Rules (the numbers, the time budget), Settings (models per role, weekly budget, `[agent] specialists`), secrets | scaffolder | all |
| `src/goldpaper/timeutil.py` | UTC/PKT, clocks, run slots, run days, holidays, counter and world market hours | scaffolder | Scheduler, Data checks |
| `src/goldpaper/units.py` | Gold units, USD↔PKR, the dollar mid, parity (the price check and the conversion tools) | scaffolder | Data checks |
| `src/goldpaper/contracts.py` | Registries, schema validation, canonical bytes, hashes, decimals | scaffolder | Registries, Store |
| `src/goldpaper/ids.py` | Record ids | scaffolder | Write tools and record chain |
| `src/goldpaper/data/http.py` | HTTP helper | data | Price collectors, News collector, Guardrails |
| `src/goldpaper/data/db.py`, `writer.py` | Schema and triggers, row mapper and read repository (a state key's history too); single writer, its socket roles, alert rows (`alert_state`) | data | Store |
| `src/goldpaper/data/checks.py` | Data checks and statuses (local silver: within `Rules.silver_parity_wide_pct` of world silver's parity) | data | Data checks |
| `src/goldpaper/data/dedupe.py` | Fixed ids, fingerprints, keyword tags, story groups | data | News collector |
| `src/goldpaper/data/collectors/*` | Page readers (pakgold/livepriceofgold, pakgold's silver page, sarafa.pk), gold-api (gold; XAG: world silver), news feeds (RSS, Atom, Zeal's essay list, Kitco's news page; ING's and Kitco's new items read once on their own page; the voices' text feeds by category), macro feeds (Treasury yields, the dollar index from ECB rates, APP interbank, CFTC positioning), voices (Kalshi odds, the LBMA survey; Kitco's gold quote, a check on world spot), source pausing | data | Price collectors, News collector |
| `src/goldpaper/data/backfill.py` | `cli backfill`, once: world gold (gold-api daily with its key, NBP daily from 2013), world silver (gold-api daily with its key) and the interbank dollar (APP's archive, then the Bundesbank's twice-monthly rate); `backfill app-gold`: the sarafa association's 24-karat tola rate from APP's gold-rate posts | data | — |
| `contracts/feeds.json`, `sources.json`, `categories.json` | Feed endpoints, sources, categories and their keyword lists | data | Registries |
| `src/goldpaper/knowledge/registries.py` | Each session's tool specs (predictor 1 and 2, critic) from `producers.json` (an input's unknown key passes only as null and an id list may repeat: `strict` drops and dedupes them before the handler; the records stay strict); the readers each role may ask; the specialists' cards (owned categories and parent tags, one owner per category) | knowledge | Registries, Readers |
| `src/goldpaper/knowledge/gate.py`, `digest.py` | Time gate, digest (twins of `reference.py`) | knowledge | Readers |
| `src/goldpaper/knowledge/reports.py`, `readers.py` | prices (with the premium over parity), news, macro (series, calendar events by horizon) and voices (notes with bias, odds as bands, the LBMA consensus) Reports; `ask` (kept to the reader's categories), `price_history`, `news_history`, `read_news`, `get_report` (a Report or a reasoning), `get_finding`, `move_odds`, `daily_range`, `bracket_odds`, `remaining_move_after_costs`, `strategy_signals`, `scoreboard`, `convert_units`, `convert_currency`, `disagreement_map` (with the trimmed mean of the all-things-considered views, technicals apart), `forecasters` (each with its track record); each caller's `Scope` (a specialist's categories, the predictor's unowned ones); watch tests | knowledge | Readers |
| `src/goldpaper/knowledge/cases.py` | Open cases (§3.12 of PLAN-P2P3): the deadline, expected move, conversion and fold over the owners' Reports; the move since open; the briefs' block, the question's list, the email line; scores at the deadline | knowledge | — |
| `src/goldpaper/knowledge/strategy.py` | The price rules (S1 MA 50/200, S4 volatility trend, the Dec-Jan season) over parity: states, the close that flips each, base rates on non-overlapping windows | knowledge | — |
| `src/goldpaper/knowledge/analysis.py` | Daily closes, base rates, daily range, bracket odds (target or stop first), the rupee result after costs, the long view, the technicals Report (averages, RSI, drawdown, swing levels); Decimal | knowledge | — |
| `src/goldpaper/knowledge/context.py` | A brief per session from code-built fields (session 1: rules, goal and trading style, prices, costs, long view, portfolio, last decisions, the last final view's levels and wake-ups (code-built), its levels reached or expired since (its chances and call held back for write_reasoning's answer, and get_report refuses its own past views until then: a fresh view first, Stage 17), and news by id; the critic and session 2: ids, pre-checks, portfolio, the last final view), cost line, data gate | knowledge | Context builder |
| `src/goldpaper/records/*` | Write tools (`write_reasoning`, `write_view`: levels, each with its evidence, only where the forecast supports acting, else `no_level`; `changed`; wake-ups code can check, why_another once the day has had an extra run; each BUY level's deadline, own odds, fallback, edge and trail, and the levels reached or expired since the last final view (`levels_since`); `write_critique`, `write_decision`) in their order, a specialist's `write_report` (voices: dated calls, `voice/call@1`, scorable only from stored text, and its digest; technicals: level candidates code fills once a pass from the tt_bar_buy swings, or parity's scaled by today's premium while the TT-bar's closes are too few, as its question showed them; tool requests, checked and stored, never built; a failed one when a pass ends without it), the view's voices table (specialists on), receipts, chain verify, snapshot (the web log, every agent home's hashes), run log | knowledge | Write tools and record chain |
| `contracts/producers.json`, `metrics.json`, `forecasters.json` | Producer cards (the tools; the specialists news and voices) and tools, metrics (a `display_only` one, silver, is the dashboard's: never in an agent's tools, brief or email); the forecasters you approved (D20) | knowledge | Registries |
| `src/goldpaper/agent/gateway.py` | One Gateway per session, its SDK MCP server named by the role (`predictor`, `critic`); each call's caller by its `_meta` toolUseId when specialists are on; the web log; every id in a reader's answer is citable (`RunState.shown_ids`), never read for it | agent | Readers, Guardrails |
| `src/goldpaper/agent/specialists.py` | Specialists (news, voices, macro, local, technicals) as sub-agents of predictor session 1: the pass picker (review, light, event: the trigger's owners, a price move local's and technicals', a level cross technicals'; deep passes first; one wave of two outside a review), one definition per specialist and pass, code's fixed question (technicals': code's levels and their base rates per horizon), the `Frame` (who made each call, Agent-call rewrite and limits, at most two passes at once, a late start a plain deny, a sub-agent's blocked attempts its pass's (three end it), each caller's tools, scope and state, failed Reports) | agent | — |
| `src/goldpaper/agent/cycle.py` | The run: cutoff, gate, governor, the sessions in order with their time budget, round 2 by rule, retry, email, archive; the light run moved to 19:00 on US CPI and jobs days (`due`); event runs (one critique, no retry, their own slot) | agent | Session runner and budget governor |
| `src/goldpaper/agent/runner.py`, `fake_model.py` | One session: `SessionSpec` per role, SDK options (sub-agents when specialists are picked), guardrail hook, web log hook, archive; the quick check (one turn, no tools); fake model with scripted sessions per role, Agent steps that play a sub-agent and batches of Agent calls sent together | agent | Session runner and budget governor, Guardrails |
| `src/goldpaper/agent/review.py`, `decision/reviews.py` | Reviews (Stage 17 step 2): requests as `review` state rows, never deleted (a 5% move within 10 run days, one per move; a call scored false; a weekly good wait or buy; a view's optional `review_if`, queued by the hourly check; the owner's, first and never dropped); `review next` at 22:30 PKT runs up to 3 of his and 1 automatic, each two fresh reviewer sessions with no web, the budget checked before each: pass A through the reviewed run's own time gate, never told why it was chosen nor shown its view's `review_if`, pass B after the outcome; model text reaches a session only as a quoted tool result; `review compare` (`--cases` 1 to 8, `--models` given) runs once, pass A with two models into a test-mode store before `[agent.reviewer] model` is set | agent | Reviews |
| `src/goldpaper/agent/budget.py` | Budget governor: runs a day (counted, never capped), our own usage count per role and model over the week | agent | Session runner and budget governor |
| `agent_home/<role>/` | Predictor: system prompt, goal and trading style, skills `research`, `view`, `decide-trade`. `ORCHESTRATOR.md`: added to its system prompt when specialists are on. Critic: system prompt with checks C1 to C14. Reviewer: system prompt with passes A and B and the conclusions. `news/`, `voices/`, `macro/`, `local/`, `technicals/`: CLAUDE.md and one skill named after it | agent | Predictor v1 |
| `src/goldpaper/decision/ledger.py` | Paper ledger from the decision records: cash, tolas, average cost, P&L, net worth, buy-and-hold; `timing`: our buys' average against the average TT-bar sell since `Rules.goal_since`; test periods (`periods`, `period`, `book`: the current period's book with its cash; `headline`: every period's result summed; `weekly`: steady weekly buying), Stage 17 | decision | Paper ledger |
| `src/goldpaper/decision/scoreboard.py` | Every view scored at its horizon (Brier, log score, skill over the base rate; twins of `reference.py`), contested apart, levels hit, the critic's keep-or-drop line, the rules' benchmark; each specialist's first passes (technicals on which of its levels was reached first, against `level_base`), their plain average (trimmed mean), a keep-or-drop line each and one for Phase 3 (code reports, you decide); Gate G's conditions; the voices' track records (calls scored at `resolve_by`); Stage 17, on usable readings only: `call_scores` (each call version once: true, false, or unresolved without a reading in force in the last 3 run days), `alternatives` (each decision's frozen alternative against what happened), `calls` and `against` (their tallies), `scorecard` (the Account page's) | decision | — |
| `src/goldpaper/decision/events.py` | The hourly check: the last final view's wake-ups (time, price, news with the quick check, voice, calendar; each once while live), and as the safety net a 2% move, a level crossed (after its `after`, Stage 16), a breaking story (word check, then the quick check); the event gate (the day's first event run as briefed; after it, only a wake-up with why_another; the safety net one a day), the alert (none when a wake-up starts a run), the hand-over to `run event` | decision | — |
| `src/goldpaper/output/notifier.py`, `compose.py` | Outbox, Gmail sender, recipient rule; messages (a run's, as plain instructions: what to do, who woke it, the levels to re-decide at or why none, why, what changed, the outlook in words, each specialist's chances when specialists are on, what would act differently, the wake-ups watched, what selling would gain or lose, account, the score (the specialists' keep-or-drop lines in the week's first review), new tool requests, a footer a cut keeps; an event run marked EVENT; a run's and a no-decision's first line is its subject), the event alert, the Gate G report, a control's one-line confirmation; `[notifier] style` short (`compose.short`): the subject, one line, the dashboard link and the disclaimer | ops | Notifier |
| `src/goldpaper/output/dashboard.py`, `dashboard.html` | The owner's dashboard: GET JSON views built from the store (now: the simple page, Stage 16; account, prices with silver, runs and one run's inside, scores, health, schedule), one static page (hash routes, no external script), POST `/api/control` that only spools; the host, origin and per-process token checks | ops | — |
| `src/goldpaper/ops/*` | Health checks, the one alert `relay`, heartbeat; backup, restore test; the owner's controls (`control.py`: the whitelist, the spool, `control apply`, the run times' one source `control/schedule.json`) | ops | Scheduler; Logs, health and backups |
| `src/goldpaper/cli.py`, `deploy/` | Job commands and their locks (`gate-report` emails Gate G); units, templates and the shared hardening drop-in; installer, `set-secret.sh` | ops | Scheduler, Install and updates |
| `contracts/calendar.json` | Holidays, counter hours, FOMC and US CPI and jobs dates; SBP MPC dates (copied from a browser) | you | Q1 |
| `contracts/*.schema.json`, `vocabularies.json`, `problems.json`, `tests/contract/*` | Record schemas, vocabularies, problem codes; contract tests and the reference twins | scaffolder | Q19 |
| `tests/conftest.py`, `tests/fixtures/`, `tests/test_*.py` | Shared fixtures, repo-wide tests | scaffolder | — |
| `tests/kfixtures.py` | Real-store test rig (`KStore`; `make_rig`, `seeded_rig`: readers, write tools, gateway; `brief`, `view`, `costed` (the after-costs read), `critique`, `answer`, `stage_events`, `must`), fixtures `kstore`, `rig` | knowledge | — |
| `tests/<area>/` | Each owner's tests | that owner | — |
| `tests/integration/` | The cycle end to end | integrator | The flow |
| `pyproject.toml`, `requirements*` | Pins, pytest settings | scaffolder | — |

Test folders: data → `tests/data`; knowledge → `tests/knowledge`, `tests/records`; agent → `tests/agent`; decision →
`tests/decision`; ops → `tests/ops`, `tests/output`. Test file names are unique across folders.

## 4. The rules
1. **Paper only.** No order, broker or trade tool exists anywhere (`tests/test_repo_rules.py`).
2. **No network in tests.** Sockets other than Unix sockets raise. Pass the `fake_transport` fixture wherever code
   takes a `Transport`; add a URL to `tests/fixtures/http_map.json` with a small fixture file.
3. **Fixtures only.** Prices come from the page readers' sample outputs (`tests/fixtures/`), news from hand-made
   RSS/JSON files. Invented items say "(Illustrative)" and link to example.org.
4. **No secrets** in the repo, logs, URLs or test data. Secrets come from `config.read_secret()` (systemd
   `LoadCredential=`), one per service.
5. **No model identifiers** in the repo. The model comes from `GOLDPAPER_MODEL` or the admin TOML; tests use
   `config.EXAMPLE_MODEL_ID`.
6. **Never run the live agent** in tests. The runner takes a `ModelBackend`; tests pass `agent.fake_model.FakeModel`.
   The real backend authenticates only with `CLAUDE_CODE_OAUTH_TOKEN`; the runner refuses to start if
   `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_BASE_URL` is set, never uses `--bare`, never resumes.
7. **Time.** Store UTC `YYYY-MM-DDTHH:MM:SSZ` (`timeutil.to_utc_str`); show PKT (`timeutil.fmt_pkt`). Never call
   `datetime.now()`: take a `Clock` (tests: `frozen_clock`, 18:00 PKT on 27 Oct 2026). A source time without a zone
   is null with `NO_TIMEZONE`, never guessed.
8. **Money is never a float.** Decimal strings in records; `contracts.dec()` refuses floats.
9. **Write-once.** Rows and records are appended, never edited; corrections are new records. Every record goes through
   the single writer and the one hash chain (`contracts.chain_hash`).
10. **Same rules as the reference.** Where `tests/contract/reference.py` defines a rule (hashing, the gate, the digest,
    the order of a run's writes, the latest observation), production code gives the same answer and is tested against it.
11. **Plain English** in every message, refusal and problem text.
12. **Blocks are never worked around.** A 401/403 pauses the source until you resume it. Collectors fetch only
    `feeds.json` endpoints of active `sources.json` sources, and a new item's own page on its feed's host. robots.txt is
    not checked during private paper testing; permission is sought before going public.
13. **Standard library first.** Third-party: claude-agent-sdk, jsonschema, pytest only. Anything else needs your
    approval first.

## 5. How the parts fit
1. Each run first starts `cli collect all` → `Collector.collect(CollectContext)` → `CollectResult` → `run_collector`
   hands rows to a `StoreWriter` (`WriterClient` over the Unix socket in production, `LocalWriter` in tests).
2. The writer runs `data.checks.check_observation`, dedupes news (`data.dedupe`), sets `stored_at`, appends.
3. At the owner's run times (`control.scheduled()`): `cli run daily` → `cycle.Cycle.run()`: `preflight` → `RunState(cutoff)` →
   `context.data_gate` → `BudgetGovernor.allow` → the sessions in order, each fresh with its own brief, minutes,
   `agent_home/<role>/`, gateway and archive (`runner.run_session(SessionSpec, ...)`):
   - predictor session 1 (`context.build_brief`): research, `write_reasoning`, `write_view` (draft);
   - the critic (`context.critic_brief`): `write_critique`;
   - predictor session 2 (`context.answer_brief`): `write_view` (final), `write_decision`;
   - round 2 only when the final calls for it (`ROUND_TWO`) and 20 minutes remain: the critic again, then a fresh
     predictor session. Cut first when time is short or the round-2 critic writes nothing (a fresh predictor
     session then writes the final again): open blocking objections are struck, with a driver's evidence, and open
     majors tag the decision contested.
4. The model calls `mcp__<role>__<tool>` → `Gateway.dispatch` (the one input check against the tool's schema; refused
   writes counted, two resends) → `Readers` (time gate first) or `WriteTools`. WebSearch and WebFetch run in the CLI;
   the PostToolUse hook logs each one (`Gateway.log_web` → `RunState.web` and a `web` run event).
5. `WriteTools` takes each write only in its order (`write_tools.next_stage`, the twin of `reference.next_stage`):
   reasoning → draft → critique → final → decision, at most 2 critiques. Evidence is ids the run showed or URLs in
   `RunState.web`; a driver's or a finding's news item must be in `RunState.opened` (`read_news`), its URL fetched.
   Numbers are ones a brief, read (records read with `get_report` or `get_finding` too, never a critique) or web
   result showed (`RunState.numbers`; never a write's receipt, nor `gateway.typed` input echoed back, but
   `remaining_move_after_costs`' and `bracket_odds`' prices), or one step (difference, midpoint, % change, share) from
   two numbers written with it, each shown or itself such a step (`write_tools.chained`: up to 3 rounds; a worked
   number seeds a further step only when written to 4 or more significant figures). A driver's rupee size is sourced through its `size_basis`; every
   view needs one of the predictor's own `RunState.after_costs` answers (in call order: a BUY's for its size, a
   HOLD's any) whose chances are those of the horizon it was priced for; code stamps its waiting cost on `proposed`.
   From `Rules.goal_since` a SELL is refused, and (Stage 15), while the cash buys a tola: a HOLD without a level edge
   of `Rules.wait_edge_pct`, counting a level's chance at most `Rules.reach_gap` above history's for its own days
   (`write_tools.history_at`, between the 7- and 28-day odds) unless its `reach_because` cites news opened or pages
   fetched this run, which a wait's level so far above needs; a level of the last final view,
   reached since (`write_tools.levels_since`, counter-hours readings through the gate) or not yet due, dropped or
   lowered without `lowered_because`; a due level's fallback buy (owed from its deadline day, capped at what the cash
   buys) skipped without `fallback_skipped` (both on news opened or pages fetched this run that the last view did not
   cite). A new level carries an old one (`write_tools.carried`: within 3%, each once); a carried level keeps its
   first deadline. Code stamps `history_chance`, `edge` (its waiting cost from the horizon nearest the deadline) and
   the trail (`set_on`, `first_price`, `first_deadline`). Stage 16: the `playbook` (a calendar event by name, or
   {name, at} dated by news opened this run, within `Rules.playbook_days`; each branch's `chance`, the two summing to
   1 within 0.02, stored rescaled to exactly 1), `why_lines` and `biggest_risk` are always required (the input
   schema); a level's `after` (a playbook event or a zoned time, by its deadline day) holds
   off reaching, the hourly check's crossing and its fallback until then; within `Rules.event_quiet_hours` before a
   calendar event in the playbook a HOLD needs no edge, no fallback is owed, and a BUY needs `why_before` on evidence
   opened this run. The call (`thesis`) needs a stored series and side and a
   real `by` within 91 days; a draft with specialists on needs every Report of the run read in full
   (`RunState.opened`). A horizon called up or
   down needs a fundamental driver citing news or a web page. `write_decision`
   (one per run slot, `write_tools.decisions_on`) must match the final view's proposed trade (from the goal's start
   it stores its tag and frozen alternative, Stage 17); it is filled at the
   TT-bar prices stored by the cutoff and stored with its snapshot in one writer batch (`PendingRecord.links`).
6. After the sessions: archive the run; one message per run slot (`compose.run_message` or `no_decision_message`)
   via `output.notifier`. The cycle queues its alerts directly; the alert rows of other parts and the health checks
   go out through `ops.health.relay`. A run that ends well starts `backup` (`OnSuccess=`).
7. Ops: `health` (also pings the heartbeat), `verify-chain` (no new decision while not ok), `notify retry`.
   `dashboard serve` (its own user, tailnet only) reads the store; a control is a file in `control/spool`, and the
   root oneshot `control apply` (from `goldpaper-control.path`) checks it with `control.check`, carries it out
   (`systemctl start goldpaper-run@owner`, the stop-all, state `schedule` skip or times), records state `control`
   and emails one line. Every job's run slots come from `control.scheduled()` (`control/schedule.json`, new times from
   the next day, `Rules.slots_on`); the run timer's drop-in is written and reloaded first, then the file.
8. Every hour 11:00–21:00 PKT Mon–Sat, its gate clear of the runs (`goldpaper-check.service`, the agent's user): `collect hourly`
   (its own unit), then `cli check` → `events.run_check`: the triggers, an alert (none when only wake-ups fired and their run starts), the quick check on a story
   candidate (counted in the weekly use); when the gate allows, the trigger goes to state `('event', 'check')` and
   `cli check --then-run` runs it in the same process (cap 52 min, never retried; one ExecStart, as a second one
   loses LoadCredential on systemd 249). The light run's timer fires at 18:00 and 19:00; `cli due`, the
   collection's `ExecCondition`, lets only the one the calendar picks collect and run. `cli run owner` (the owner's
   `systemctl start goldpaper-run@owner`, after `goldpaper-collect-hourly`): a full review now, in the day's event slot.

**CLI wiring.** `collect all|hourly|live-gold-rate|gold-api|sarafa|SOURCE_ID` (a source: its active feeds in turn)
→ the collector plus `run_collector`, with `HostThrottle(state_dir=settings.locks_dir)`; `writer serve` →
`WriterServer`; `run daily|event` → `Cycle(..., backend=SdkBackend())` (exit 75: the unit retries a daily run in 30 min);
`check` → `events.run_check`; `due`; `backfill`
(once) → `data.backfill` collectors;
`notify retry|list|unit-failed|skip` and `notify-test` → the outbox and sender; `health`, `backup`, `restore-test`, `verify-chain`, `prune-articles` (after each collection); admin: `token`, `period start` (a test period) and `period add-cash` (cash put in, never profit), each confirmed by email, `source resume`, `budget`, `gate-report` → `scoreboard.gate_g`, then the outbox.

**Read-only store access.** Every job but the writer opens the store with `db.connect_ro` as a user that cannot write
its folder; this needs the writer's `-wal`/`-shm` files, so every reading unit has `Wants=`/`After=` the writer.

## 6. Changing an interface
- A change to a name another module imports, or to a file you don't own, is one commit: the change, every caller,
  their tests and §3.
- A private helper inside your own module needs no coordination.
- `contracts/` holds Phase 1 records only; once Phase 1 is live, record fields are only added, never renamed (Q19).

## 7. Agent SDK facts
- `claude-agent-sdk` 0.2.176 bundles CLI 2.1.316 (`claude_agent_sdk/_bundled/claude`); the runner refuses any other.
- `ClaudeAgentOptions` used: `tools`, `allowed_tools`, `disallowed_tools`, `permission_mode` (`'dontAsk'`),
  `setting_sources` (`['project']`), `skills`, `hooks`, `max_turns`, `cwd`, `env`, `model`, `mcp_servers`,
  `strict_mcp_config`, `system_prompt`, `verbatim_prompts`, `settings`, `extra_args`, `thinking` (`{'type':
  'adaptive'}`), `effort` (`[agent] effort`, default `'high'`; the hook input's `effort.level` must match), `agents`
  (specialists only); never `continue_conversation` or `resume`.
- `skills=[]` hides every skill from the CLI's listing, and `Skill` is in `disallowed_tools`. The pinned CLI defers
  MCP tools behind ToolSearch unless `ENABLE_TOOL_SEARCH=false`; it answers tools the session doesn't offer "No such
  tool" before any hook.
- Web tools: `WebSearch` and `WebFetch` are in `tools` (the CLI's base set), in `allowed_tools` and the hook's
  allowlist, and off `disallowed_tools`; like MCP tools they are deferred unless `ENABLE_TOOL_SEARCH=false`.
  WebSearch runs on Anthropic's side; WebFetch fetches from the VPS after Anthropic's domain check and has a small
  model summarise the page. Inputs: `{query, allowed_domains?, blocked_domains?}` and `{url, prompt}`.
- PostToolUse input: `tool_name`, `tool_input`, `tool_response` (WebSearch `{query, results: [{tool_use_id, content:
  [{title, url}]} | text], durationSeconds}`; WebFetch `{bytes, code, codeText, result, durationMs, url}`);
  PostToolUseFailure carries `error` instead. Both use `HookMatcher(matcher='WebSearch|WebFetch')` and return `{}`.
- Every session is a fresh one-shot `query()` with `cwd` its role's home. Its system prompt (`system_prompt`, text) is
  `agent_home/<role>/CLAUDE.md`, then `ORCHESTRATOR.md` (specialists on), then the role's skills without frontmatter,
  so skills are always in force; `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` stops CLAUDE.md also loading as project memory.
  Only the predictor has skills; a specialist's sub-agent gets its CLAUDE.md and its skill as its `AgentDefinition`
  prompt.
- Each session's MCP server is named by its role (`create_sdk_mcp_server('predictor' | 'critic', ...)`), so tools are
  `mcp__predictor__<tool>` or `mcp__critic__<tool>` and every call is attributed; with specialists on, the
  specialists share `predictor`, and each call is attributed by its toolUseId (`_meta['claudecode/toolUseId']`).
- The child inherits the parent's environment (`options.env` only adds or overrides), so the runner refuses provider
  and key variables in the parent and blanks them in the child.
- An input that fails a tool's schema is answered before our handler: `<tool_use_error>InputValidationError` by the
  CLI (before any hook), or `Input validation error: ...` by the SDK's in-process MCP server (`create_sdk_mcp_server`
  validates first); the runner finds both on the message stream, where a sub-agent's messages carry
  `parent_tool_use_id`, its Agent call's id.
- `ResultMessage`: `session_id`, `num_turns`, `usage`, `model_usage`, `total_cost_usd`; `RateLimitEvent.rate_limit_info`:
  `status`, `resets_at`, `rate_limit_type`, `utilization` (sent only when a limit's state changes, utilization
  optional). The governor's weekly count sums `model_usage` per role and model (a session cut off before its
  `ResultMessage` counts as that model's costliest session of the week); a CLI reading counts when present and the
  higher figure wins. A PreToolUse deny is `{'hookSpecificOutput':
  {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': ...}}`.
