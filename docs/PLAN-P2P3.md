# Phases 2 and 3: approved build plan (Stages 1–7 built but open cases; specialists on after Gate G)

Paper only. Research, not advice. Money in Decimal, times in UTC (shown in PKT). Every claim cites a stored id or a URL
read in the run.

## 1. Answer first

**Yes to building now; no to switching it all on at once.** Each stage is built while the one before it runs live;
only switching it on waits for the measurements and the gate before it.

**Earliest timeline** (week 1 = Phase 1's first live week on the VPS, at the earliest Mon 9 Nov 2026; a failed gate or
a late decision moves every later date):

| From | Switched on |
| --- | --- |
| Weeks 1–2 (9 Nov) | Stage 0: Phase 1 live and measured; Stage 1 built meanwhile |
| Week 3 (23 Nov) | Stage 1: the view (days, weeks, months, levels), the critic loop, base rates, long view |
| Week 5 (7 Dec) | Stage two: macro, rupee and voices data and readers |
| Week 6 (14 Dec) | Stage 3: scoreboard, event and level runs. Phase 2 complete by ~28 Dec |
| Week 8 (28 Dec) | Gate G: go or no-go for specialists, on usage and scores |
| Week 9 (4 Jan 2027) | Stage 4: news (geopolitics) and market-voices specialists |
| Week 11 (18 Jan) | Stage 5: macro, local, technicals; the predictor becomes the orchestrator. Phase 3 live |
| Week 15 (15 Feb) | Stage 6: forecaster track records, tool requests, open cases |

**Why not at once:**
- No measured live usage yet: the sandbox runs behind the 1 Nov live-run fixes used a hand-played model (usage 0).
  Phase 3 needs about 4–10× Phase 1's weekly model time on your Max plan (§8).
- Five agents are not proven to beat one agent with a good critic. Each addition has a keep-or-drop rule (§3.8).
- The SDK reports plan usage only when a limit's state changes, so our own usage count comes first (§3.5).

**Who will be heard (market voices), with the recommended defaults:**
- **Heard and scored** (text stored by our code): Reuters polls and bank targets in collected news (Business Recorder,
  APP, Dawn, Tribune); APSGJA and sarafa statements in that news; ING notes (after its terms); WhatsApp posts you
  forward; YouTube creators on your watch-list if you approve the Gemini route (D11).
- **Heard for mood only, not scored:** Kitco articles, Investing.com authors, the LBMA survey and other pages the agents
  read. Web fetch returns a summary, not the page, so a quote there can't be checked.
- **Positioning, not a voice:** CFTC COT (speculators' longs and shorts).
- **Not heard:** creators' spoken words without the Gemini route (titles only); X, TradingView, Reddit, StockTwits;
  WhatsApp channels you don't forward.

**Where this plan departs from the architecture map, and why:**
- **Critic loop added (your demand).** One model checking its own work without new input does not improve it (Huang
  2024); a fresh reader with its own tools does.
- **No first-pass view without the portfolio:** you removed it on 1 Nov (Q12). Specialists are never shown the portfolio; the critic checks position bias.
- **Levels replace entry, target and stop:** points to re-decide, never stop-losses or automatic paper fills (§3.15).
- **Event runs:** hourly checks are code only; a wake-up the analyst set starts one (after the day's first, only with
  its case for another run); the safety net one a day (§3.15).
- **Only the daily review asks every specialist;** 18:00 is a light run.
- **Scoreboard in Phase 2:** without scores nobody can tell whether the critic or a specialist helps.
- **Specialists are sub-agents of predictor session 1; the critic is a separate session.** Code builds each
  sub-agent, rewrites every Agent call to the fixed question with the shared cutoff, and refuses the draft until every
  specialist answers; each has its own tools, state and Report. The Agent/Task deny stays in every other session, and
  never-resume stays.
- **The orchestrator stays proactive:** it keeps web search and fetch (Q17, D19), and its follow-up questions are
  answered before it drafts.
- **Deferred:** chart images and candlestick patterns (until technicals shows a need); `store_as_of`, `open_items` and
  lessons (Phase 4, with the memory analyst); the 1-in-10 audit run without the memory block (until 40 scored Reports per specialist); the
  phone dashboard (until you ask; the email carries the same); crypto mood (a keyless index exists, but it has little
  bearing on PKR gold; agents may cite it).
- **Dropped:** wake-ups the agent asks for (they would add runs beyond 3 a day; the level watch and calendar shift
  cover them); Brent (weekly, up to 8 days late; oil reaches macro and local through cited news).
- **Central-bank buying** comes from cited news (WGC notes, PBoC reserve releases); WGC data needs registration. The
  paper ledger, which the map puts in Phase 2, is already built.

## 2. The run, end to end

### 2a. Full review, 12:00 PKT Mon–Sat (Phase 3)
1. **Timer → `cli run review`.** Collects prices, news, macro and voices; the writer checks, dedupes and appends.
   Stored: observations, news items, fetch log.
2. **Cycle runner (code).** Fixes the cutoff T and a root run id; runs the data gate. The governor checks fewer than 3
   runs today (retries don't count), weekly use under budget by our count and the CLI's, and the five-hour window below
   50% (§3.5). Stored: run log events.
3. **Pass picker (code), per specialist.** Deep if a watch test tripped, the last deep pass is 7+ days old, 3 minor or 1
   major change has built up, a high-impact calendar event is within 2 days, or it is the first run; else surface.
4. **Five specialists, sub-agents asked by session 1, at most 2 at a time (D18).** Each gets the fixed template, the
   cutoff and its categories, is served only its card's tools, calls `write_report` once, and sees no Report from this
   cycle (§4). Stored: 5 write-once Reports with views per horizon and a continuity block. A failed pass yields a
   `failed` Report; the cycle goes on.
5. **Code builds the orchestrator's brief, from code-built facts only** (hash in the snapshot): prices and the trigger;
   each specialist's Report id, pass, cutoff and status; the **disagreement map** from structured fields (per horizon:
   each view's chances, opposing pairs at 0.6 or above, the trimmed mean of the four all-things-considered views);
   long-view numbers; the portfolio; the last 5 decisions (action, tolas, time, id); the scoreboard line; open cases
   (Stage 6). Digests are read with `get_report` and arrive as quoted tool results, never in the brief.
6. **Orchestrator (`predictor`), session 1.** Asks each specialist first (the Agent tool), then reads Reports by id and
   searches the web where needed (D19). May ask up to 2 follow-up questions, each a deep pass of that specialist
   (≤15 min) before its reasoning, so the answers shape the draft. Then `write_reasoning` (3–5 scenarios, a
   pre-mortem) and `write_view(stage=draft)`. Stored: follow-up Reports, reasoning, draft view.
7. **Critic, fresh session.** Reads by id the draft, reasoning, this cycle's Reports, the portfolio and the brief's
   facts; never a transcript. Runs C1–C14 (§3.4, §3.15) and calls `write_critique`. Stored: the critique (a Report).
8. **Orchestrator, session 2 (fresh, never resumed).** Its prompt holds ids only ("Draft rpt_…, reasoning rsn_… and
   critique rpt_… are ready; read them with get_report"). It answers each blocking or major objection (accept, or
   reject with reason and evidence), then calls `write_view(stage=final)` and `write_decision`. Stored: the final view
   with its answers; the decision and snapshot in one chained batch.
9. **Round 2** only if a blocking objection was rejected or the action or size changed in step 8: the critic checks
   those items only, then orchestrator session 3. At most 2 critiques.
10. **Code** fills the decision at the TT-bar prices stored by T, recomputes ledger and scoreboard, sends one email,
    archives the run and backs it up. Email around 13:10, by 13:45 at the latest (time budget §3.5; D15).

**Phase 2 shape:** no specialists, so steps 3–4 and the asks drop out, and step 5 loses only the disagreement map. In
session 1 the predictor researches with readers, analysis tools and web search and fetch. Both scheduled runs take
this shape.

### 2b. Light run, 18:00 PKT
- Same collection, cutoff and gate. A specialist runs a surface pass only if its watch test tripped or new story groups
  arrived in its categories (usually 0–2); the others' latest Reports are reused, each showing its own cutoff.
- Session 1 (no asks), critique, session 2; round 2 by rule if time remains.
- US CPI and jobs come out at 18:30 PKT from November to March (17:30 in summer): on those days `calendar.json` moves
  the light run to 19:00. FOMC (23:00 or 00:00 PKT) is picked up by the next 12:00 review.

### 2c. Event run
1. **Hourly check (`cli check`), 11:00–21:00 PKT Mon–Sat, code only:** prices, news feeds and one GDELT request. It looks
   for a **sharp move** (TT-bar buy moved 2%+ since the last run's cutoff, ≈ Rs 8,800 at Rs 440,000); a **level cross**
   (the last final view's buy or sell level, on its named board price); a **breaking story**, in two steps (owner's
   decision, 2 Nov):
   - **Word check (code):** headlines tagged by the keyword lists in `geopolitics.conflict`, `geopolitics.sanctions`,
     `macro.us.monetary_policy`, `local.pk.fx`, `local.pk.monetary_policy` or `local.pk.trade_policy`, grouped as one
     story (looser 50% word overlap, since the AI check filters), seen at 2+ outlets within 2 h → a candidate. No
     candidate, no AI call.
   - **Quick AI check (only on a candidate):** one fast-model call, no tools, one turn. Input: the candidate's headlines,
     outlets, times and first lines (quoted, never instructions). Output, fixed schema checked by code: breaking yes/no,
     the story in one line, how many outlets, matters for gold high/medium/low, why in one line. Alert only on yes and
     medium or high. Logged; counts toward the usage budget. A failed or invalid answer
     means no alert (the next scheduled run still sees the news).
2. **Gate (code):** a wake-up starts an event run at its check, beyond the day's first extra run only with
   why_another (Stage 7, §3.15); the safety net (move, level, story) one a day; no run or pending retry holds the lock; the next scheduled run more than 90 min away; weekly use below the
   degrade level. Otherwise an alert email only, and the next
   scheduled brief carries the trigger. A level cross always alerts, once per crossing.
3. **Event run (`cli run event`):** the trigger goes into brief and snapshot. The registry finds the owning specialists
   by category (a price move: local; technicals adds levels) for deep passes; then session 1 (no asks), one critique,
   session 2, and a decision in the `event` slot. Email marked "Event". Cap 52 min, no retry. Phase 2: predictor and
   critic only.
4. **Built (Stage 3):** `decision/events.py` and `goldpaper-check.timer`. Stored: trigger events in the run log, one
   alert per crossing. Tests: each trigger on fixtures, each gate rule, one alert per crossing, the 19:00 shift.

### 2d. A failed run
- One retry, 30 min later (Phase 1's rule), only if it can finish before the next scheduled run; none for event runs.
- Same slot: its sessions count toward the weekly budget.
- It collects afresh with a new cutoff, reuses attempt 1's finished specialist Reports (each showing its own cutoff),
  and re-runs only the failed specialists plus every orchestrator and critic session.

## 3. Components

### 3.1 The view: the decision output (Stage 1)
- **Does:** turns "BUY/SELL/HOLD n" into a call you can act on and that can be scored.
- **Built:** `write_view(stage=draft|final)` in `records/write_tools.py`. The view is a **Report** from `predictor`
  (the one contract) with recovered 1.2 fields added, never renamed:
  - `views` for days (7 calendar days), weeks (28) and months (91): chances of up, flat, down summing to 1 (flat band =
    the Rs 3,200 round trip on the TT-bar buy), drivers, counterpoints, what would change it;
  - each driver: channel (world $ gold, USD/PKR or local premium), basis (fundamental, positioning or price), rupee
    effect a tola, the horizons it acts on, evidence; plus `opinion_stage`.
- **Extension `predictor/signals@1`:** levels on named board prices (a buy level on the TT-bar sell, what you pay plus
  Rs 2,000 packing; a sell level on the TT-bar buy, what you get), each with its action ("BUY 2", "SELL all, take
  cash"), reason and the other board price now; `proposed` (action, tolas); `long_view` (one cited line); `voices` (one
  row per specialist or tracked voice: stance, horizon, evidence, agree or disagree, why); `answers` (final only).
- **Code checks (refusal, then 2 resends):** chances sum to 1; each level on the right side of its board price, at least
  one average daily range away; every number from a tool output id, the asymmetry from `remaining_move_after_costs`;
  each horizon not called flat has a driver of basis `fundamental` whose evidence is not a price series or a technicals
  Report; evidence seen in this run; in Phase 3, a voices row for every specialist opposing at 0.6+; the final view
  answers every open blocking or major objection and cites no struck finding (§3.4).
- **Decision record unchanged:** `write_decision` must match the final `proposed`.
- **Tests:** each refusal; draft-then-final order; a decision differing from `proposed` refused; reference twins for the
  scoring rules.

### 3.2 Analysis tools and the long view (Stage 1)
- **Built:** `knowledge/analysis.py`, stdlib Decimal over `price_history`. Called by the predictor and the critic; in
  Phase 3 also by technicals. The orchestrator keeps them all, with prices, `get_report`, `scoreboard`, the conversions
  and the web: they read prices and records, not a specialist's categories.
  - `move_odds(series, days, move?)`: base rates ("TT-bar parity rose 3%+ within 7 days in 22% of windows"); the
    move by default the flat band (§3.16);
  - `daily_range(series, days)`: the average daily range, for level spacing and C4;
  - `bracket_odds(target, stop, entry?)`: if we buy now or later at `entry` (or hold) with a target above and a stop
    below on the TT-bar buy, measured from the buy that entry implies, which close came first within 7, 28 and 91
    days, with 95% ranges on the stretch's days / horizon days and the rupees a tola after costs; the TT-bar buy's own history, else parity as a proxy. The SELL levels, and a
    proposed BUY's target and stop, are checked with it (C4, C8);
  - `remaining_move_after_costs(tolas, scenarios[{price, chance}])`: rupee profit or loss per scenario after Rs 2,000
    packing and the buy-sell gap (≈ Rs 3,200 a round trip), expected value, worst case, break-even. Your asymmetry rule
    in code ("small chance of −Rs 5–10k against a big chance of +Rs 20–30k: buy").
- **Long-view facts (in the brief):** highs and lows over 30, 90 and 365 days with dates; distance from the high in
  rupees and percent; derived parity (world gold × interbank USD/PKR × 0.375 tola per ounce) and today's premium over
  it. TT-bar history before our collection exists only as cited news.
- **Backfill, one-off (`cli backfill`, D7):** world gold daily history from gold-api (3 `/history` calls for a year);
  interbank USD/PKR from the APP archive (source already active; Stage two's collector reuses the parser). Keyless
  fallback: World Bank monthly gold (CC BY 4.0), so only months base rates exist; days and weeks refuse until our own
  history is long enough, and C4 marks them n/a.
- **Tests:** each tool against hand-computed Decimal values; refusals on short history; round-trip cost equals the
  ledger's cost line; backfill parsers on recorded fixtures.

### 3.3 Your trading rules, in the predictor's skills (Stage 1)
`agent_home/predictor/`: `challenge-premises` folds into a new `view` skill; `decide-trade` is rewritten.
- Weigh days, weeks and months separately. Each driver: what it moves (world $ gold, USD/PKR or local premium), by how
  many rupees a tola, over which horizon, on what evidence. Direction rests on news, geopolitics, macro, local and
  voices; price and indicators only time the entry and set levels.
- Trade when the rupee asymmetry after costs favours it: 2–3 trades a week is fine when signals are good; hold for
  months when the long view supports it. Never sell just because of a quick rise while months is still up.
- Keep the long view (how far below the high, the room to recover). Levels on named board prices. Every claim sourced.

### 3.4 Critic loop (Stage 1; your demand)
- **Does:** an independent reviewer critiques the draft and sends feedback back to the main agent, which must answer.
- **Built:** its own session, gateway (role `critic`) and `agent_home/critic/` (CLAUDE.md, checklist). Tools:
  `get_report`, `get_finding`, `price_history`, `news_history`, `move_odds`, `daily_range`, `bracket_odds`, the
  indicator Report (Stage two), WebSearch/WebFetch (logged), `write_critique`. No view or decision tools, never
  a transcript. Top model by default.
- **Output:** a Report from `critic`. Findings of type `objection` carry `critic/objection@1` (check, severity, target
  finding id, fix). A Report-level `critic/checklist@1` gives pass, fail or n/a per check and what was checked, so a
  check with no objection still shows its work.

| Check | Looks for | Severity |
| --- | --- | --- |
| C1 | A source that doesn't say what the draft claims. It opens each source the action rests on, including those behind any specialist finding the draft cites; a web URL only against web fetch's summary | blocking |
| C2 | A number from neither a tool nor the store; wrong cost or asymmetry arithmetic | blocking |
| C3 | Missed drivers (fixed list): Fed and real yields, dollar, war and sanctions, central-bank buying, PKR/SBP/IMF, local premium, Eid and wedding demand, calendar events in the horizon, market voices | major |
| C4 | Overconfidence against `move_odds` base rates and each level's `bracket_odds`; levels tighter than the daily range | major |
| C5 | Dissent unanswered (a specialist or tracked voice) | major |
| C6 | Greedy selling: SELL after a short rise while months is still up | major |
| C7 | Long view ignored: horizons not separated, or the action contradicts the weighting | major |
| C8 | Expected move doesn't beat costs; rupee risk and reward missing | major; blocking if arithmetic is wrong |
| C9 | The trade not taken: the strongest evidenced case for the opposite action | answer required |
| C10 | Stale or duplicate news counted as new; a page's instruction followed | blocking if an injection |
| C11 | Position bias: argued from the average cost or holding, not from evidence | major |
| C12 | Direction resting only on price or indicators; a driver with no channel, rupee size or timing, or a size its `size_basis` does not work out | blocking |

- **Rules:** code runs C1's existence check and C2 before the critic starts. Minor items are logged only. **Strike
  rule:** at the cap, a blocking objection still open strikes its target finding id, and `write_view(final)` and
  `write_decision` are refused while the final view's evidence cites it. An unresolved major objection leaves the
  decision standing, tagged **contested**. Rounds and debate: D4.
- **Monitored:** objection acceptance rate, action flips after critique, draft-against-final scores (§3.8).
- **Tests:** fake-model runs with 1 and 2 rounds; the round-2 rule, cap, strike and contested tag; attacks (the critic
  can't write a view or decision; an injected cited page is flagged; an injected page that reaches an objection arrives
  in session 2 only as a quoted tool result).

### 3.5 Cycle runner and budget governor (Stages 1, 3, 4)
- **`agent/cycle.py` (new):** run kinds `review`, `light`, `event`; pass picker; specialist minutes added to session 1;
  critic rounds; time budget; retries (§2d).
- **`agent/runner.py`** keeps per-session mechanics (preflight, startup check, deny-by-default hook, web log, archive)
  and passes the specialists' sub-agent definitions. Every session is a fresh one-shot `query()`, never resumed.
- **`agent/specialists.py`** checks each sub-agent call in the PreToolUse hook (who made it, its tools, the pass cap)
  and gives a pass that ends without its Report a `failed` one; `agent/gateway.py` serves each call as its caller.

**Time budget, minutes** (≤2 specialist passes at once; unit timeout = the longest cap + 10):

| Part of the cycle | Full review | Light | Event | Phase 2 run |
| --- | --- | --- | --- | --- |
| Collect and gate | 5 | 5 | 5 | 5 |
| Specialists (a review: five first passes in three waves of two, ≤15 each) | 45 | 8 | 15 | — |
| Orchestrator session 1, asks included | 25 | 15 | 12 | 25 |
| Critic, round 1 | 12 | 12 | 10 | 12 |
| Session 2 and decision (always reserved) | 12 | 10 | 10 | 12 |
| Round 2, only if 20 min remain | 16 | 16 | — | 16 |
| **Cap** / typical | **105** / ~70 | **66** / ~45 | **52** / ~45 | **70** / ~50 |

A review's parts add up to 115: its cap stays 105, so when every wave of specialists runs long, round 2 gives way.

- **Cut first when time runs short:** (1) round 2: open blocking items are struck, majors tagged contested; (2) asks:
  the tool answers "no time left"; (3) a specialist not started by minute 50 is skipped, its last Report reused with
  its own cutoff.
- **Memory:** `OOMPolicy=continue`, so a session killed for memory fails alone and the cycle goes on.
- **Governor (`agent/budget.py`):**
  - counts runs (≤3 a day, ≤1 event; retries not counted) and sessions (≤12 a run);
  - **our own usage count is the main limit:** `ResultMessage` usage and `model_usage`, summed per role and model over
    the rolling week, against a weekly budget per model in admin config (D8). The CLI's readings (`RateLimitEvent`,
    sent only when a limit's state changes, utilization optional) count when present; the higher figure wins;
  - before the specialist phase: the latest five-hour reading (≤5 h old) below 50% and our own five-hour sum under its
    cap, otherwise degrade;
  - degrade at 60% of the weekly budget (no deep passes, no asks, 1 critique, no event runs); skip at 80% (Q9);
  - after an `allowed_warning` mid-cycle, no new specialist or ask session starts; one critique and session 2 still run.
- **Tests:** fake model per role; one cutoff for all specialists (root run id); a template with no position or open
  call; a failed specialist still lets the cycle finish; caps, degrade mode and the cut order; retry rules; the usage
  count with no `RateLimitEvent` at all; the Agent/Task deny and never-resume tests kept.

### 3.6 Data sources and collectors (Stage two)
- **Built:** `data/collectors/macro.py`, `voices.py`, an Atom branch in `news.py`, and the inbox reader if approved.
  Each endpoint gets a `feeds.json` row, each source a `sources.json` row (terms, citation text), each series a
  `metrics.json` name. Values are Decimal strings; a failed parse stores nothing; a 401/403 pauses the source.

| Keyless source (recommended now) | Gives | When |
| --- | --- | --- |
| US Treasury yield-curve CSVs (nominal and real) | Bills (rate path), 10y, 10y real (main macro driver of gold) | Daily |
| ECB reference rates | Derived "dollar index (DXY formula, ECB rates)" | Daily ~20:00 PKT |
| APP interbank post (APP already active) | SBP interbank and open-market USD/PKR, fixed pattern | Mon–Fri ~16:20 PKT |
| CFTC Commitments of Traders, COMEX gold | Managed-money longs and shorts | Weekly |
| Dawn and Tribune business RSS | Local news and voices | Each run |
| ING THINK RSS (after reading its terms) | A bank's commodities notes | Each run |

- **Calendar (`contracts/calendar.json`, by hand, fields only added):** FOMC, US CPI and jobs, SBP MPC, holidays, Eid.
  It drives the 19:00 shift and the pass picker. The SBP site blocks automation, so you copy MPC dates from a browser.
- **Kitco:** used in private testing (owner, 7 Nov 2026); Kitco's written permission before going public.
- **Need your approval:** SPDR GLD (terms bar redistribution); YouTube channel RSS and the Gemini route (D11);
  WhatsApp posts you forward to the system's Gmail, read by a stdlib IMAP reader (a second app password; lifts "only
  the sender reaches Gmail").
- **Skipped:** FRED (key, and terms bar caching; primary sources cover it); CME FedWatch, BLS and the SBP site (blocked
  or barred, never evaded); stooq, LBMA prices, TradingView, X, Reddit, StockTwits; EIA Brent (§1);
  youtube-transcript-api (its fix for blocks is rotating proxies, which is evasion).
- **Stored:** numbers as observations; text as news items (evidence kind `transcript` or `post`). YouTube and Kitco
  text kept 30 days outside the store and backups (a run archive keeps what its agent read); forwarded posts 90 days,
  like articles (Q6).
- **Tests:** each parser on a recorded fixture; the dollar index against a hand value (30 Oct ≈ 101.85); a changed APP
  post fails closed; the 30-day prune; a 403 pauses.

### 3.7 Readers (Stage two)
- **Built** in `knowledge/readers.py` and `reports.py`, same Request → Report contract as `prices` and `news`:
  `ask(producer=macro)` (latest series, calendar events in each horizon); `ask(producer=voices)` (voice items since the
  last run, no judgement); `ask(producer=technicals)` (a fixed indicator Report: 20/50/200-day averages, RSI 14, daily
  range, drawdown from the high, nearest swing highs and lows as level candidates); `prices` adds the premium over
  parity.
- **Called by** the predictor and the critic in Phase 2; in Phase 3 each moves to the specialist owning its categories.
- **Tests:** each Report on fixtures; the time gate; category scoping.

### 3.8 Scoreboard and keep-or-drop rules (Stage 3; specialists, Gate G and voices in Stage 6)
- **Built:** `decision/scoreboard.py`, recovered; code only, folded from records at each cutoff like the ledger. It
  scores every view stored since Stage 1, so nothing is lost by building it in Stage 3.
- **Scores:** every view (draft and final; predictor and specialists) at its horizon by Brier and log score under the
  recovered `res.view.dir3.v1` rule and frozen band, and as skill over the `move_odds` base rate; signals (which level
  was hit first, and when); net worth against buy-and-hold; contested decisions kept apart.
- **Keep-or-drop rules (D9):**
  - **Critic:** after 40+ scored pairs of 7-day draft and final views (~5 weeks), keep it if the final's mean Brier is
    no worse than the draft's and 20–80% of objections are accepted; otherwise rewrite it once, then retire it.
  - **Each specialist:** after 40+ scored 7-day views, rewrite or retire one with no skill over the base rate
    (technicals: judged on level hits).
  - **Phase 3 as a whole:** the orchestrator's final views must match the Phase 2 predictor's skill and beat the
    specialists' trimmed-mean baseline; otherwise fall back to the Phase 2 shape.
  - 40 pairs detect only large differences. Weeks and months scores arrive after 28 and 91 days, so early rules use
    days.
- **Gate G (before Stage 4, D16):** the critic's keep rule met, or the critic rewritten; 40+ scored 7-day final views
  as the Phase 2 baseline; Phase 2's measured weekly use × 2.5 under 60% of the weekly budget; no chain or gate failure
  in Stage 3. The gate report comes by email.
- **Track records (Stage 6):** each scorable `voice/call@1` (§3.10) is scored at `resolve_by` on direction (dead band),
  target reached and level error, per forecaster and horizon; nothing counts until n ≥ 5.
- **Built (Stage 6):** each specialist's first passes (one a run, never a follow-up's answer) and their plain average
  (the trimmed mean of news, voices, macro and local, in runs where all four answered) scored like the predictor's.
  Technicals forecasts what it is judged on: its question shows code's levels and, per horizon, the base rate of each
  reached first; its chances are resistance first, neither, support first. One keep-or-drop line each, one for Phase 3
  (on the runs it shares with the plain average); code reports, you decide, nothing is switched off by code. A rewrite
  bumps the card's version in `producers.json`: that is how the rule knows it. `cli gate-report` emails Gate G, each
  condition met or not with its numbers (weekly use: our own count against `[budget.weekly]`). Track records show in
  the `forecasters` reader and the voices digest.
- **Read by:** the predictor's `scoreboard` tool and the email (the score line every run; with specialists on, the
  week's first 12:00 review adds their count before 40 views, then their keep-or-drop lines).
- **Tests:** hand-scored fixtures; a reference twin per scoring rule (rule 10); no score before the horizon ends.

### 3.9 Specialist frame (Stage 4)
- **Specialists are Claude Code sub-agents inside predictor session 1:** code picks the pass, builds
  `<name>_surface`/`<name>_deep`, rewrites each Agent call to the fixed template and finds each tool call's caller by
  its toolUseId; one MCP server (`predictor`) serves them all.
- **Producer card (`producers.json`):** kind `agent`; owned categories; tools; model per pass (surface fast, deep top).
- **Home and gateway:** `agent_home/<name>/` with CLAUDE.md and one skill; every call is attributed by its toolUseId.
  The registry builds its tool list, lifting the `PREDICTOR_TOOLS`/`ASKABLE`/`phase ≤ 1` locks.
- **Fixed template:** "As of the cutoff: your all-things-considered chances for the TT-bar price over days, weeks and
  months, from your domain's evidence (chances, size, evidence); what changed since your last Report; who disagrees and
  why; up to 5 things to watch." Technicals answers with levels, volatility, base rates and a price-only view.
- **Sees (§4):** shared price facts, long-view numbers, the calendar, its own categories' sources, and earlier
  specialist Reports with their cutoffs. It never sees this cycle's Reports or the portfolio, contacts no one, and
  writes no decision.
- **`write_report`:** the model writes views, findings (with impact) and watch items; code fills ids, times, prices,
  `builds_on`, the pass and its reason. Evidence must have been seen in this run.
- **Continuity block:** the recovered 1.1 `continuity` field; its `watch_test`s are data (series, measure, op,
  threshold) that code evaluates at each check.
- **One owner per category:** a contract test checks that every leaf code has exactly one active owner; parent tags with
  split children (`gold`, `markets`) go to news; when a category moves to a specialist, the predictor's reader stops
  serving it.
- **Tests:** ownership; each pass-picker reason; watch tests; `builds_on` pinned by hash; the same template for all;
  attacks (no decision tool; no tool off its card; an injected page that reaches a finding arrives at the orchestrator
  only as a quoted tool result).

### 3.10 The five specialists (Stage 4: news, voices; Stage 5: macro, local, technicals)
News and voices come first: you asked above all for news, geopolitics and what traders say.

| Specialist | Owns | Tools besides prices, price_history, get_report/get_finding | Leans on |
| --- | --- | --- | --- |
| `news` (the tool becomes an agent) | `geopolitics.*`, `markets.equities.*`, `markets.crypto`, `markets.risk_sentiment`, `other`, split parent tags | own-category news since the last review, web | days, weeks |
| `voices` | `sentiment.*` | voices reader, COT, forecasters registry, `track_record` (Stage 6), web | all |
| `macro` | `macro.*`, `markets.fx.*`, `markets.rates`, `markets.commodities`, `gold.flows.*`, `gold.demand`, `gold.supply` | macro reader, calendar, own-category news, web | weeks, months |
| `local` | `local.*` | interbank and open-market USD/PKR, premium over parity, calendar (Eid, holidays, weddings), local news, web | days, weeks |
| `technicals` | `technicals.*`, `gold.world` | analysis set, `move_odds`, `daily_range`; no web | days, weeks |

- **News:** breaking events, the channel each moves and its likely duration (feeds open cases, Stage 11).
- **Voices** extracts calls as `voice/call@1` findings: who (`forecasters.json`, which you approve) and when (`said_at`,
  never the run time); the claim plus a verbatim excerpt; target, invalidation and conditions ("above $X → up");
  `resolve_by`; `price_at_claim`, stamped by code. A call is **scorable** only when our collectors or the inbox stored
  its text: at write time code checks that the excerpt is an exact substring of it and that each level appears in it. A
  call read only through web fetch is marked `unscorable`: it counts for mood, not for track records.
- **Voices digest:** consensus (Reuters poll, LBMA survey), the bank range, creators' mood, local voices (APSGJA,
  sarafa), positioning (COT), and the strongest bull and bear with their records. Whether creators' extremes are
  contrarian is tested on our own scores, never assumed.
- **Macro:** real yields, the dollar, the Fed path (bills against the target range), central-bank buying (cited news),
  calendar risk per horizon.
- **Local:** rupee outlook (interbank, open market, SBP, IMF), local premium or discount over parity, Eid and wedding
  demand, import and tax rules.
- **Technicals:** trend per horizon, volatility, base rates and level candidates the orchestrator turns into signals;
  its price-only view is scored on its own and kept out of the baseline.
- **Tests:** per specialist, a fake-model run on fixtures yields a valid Report in its own categories only; the voices
  extraction and substring rules.

### 3.11 Orchestrator, formerly the predictor (Stages 4–5)
- **Keeps the name `predictor`,** so its track record never resets.
- **Tools:** exact facts (`prices`, `price_history`, `get_report`, `get_finding`, `convert_units`,
  `convert_currency`); follow-up questions to a specialist (≤2, ≤15 min each, ≤300 characters; code refuses one that
  names the position); `scoreboard`; its own `remaining_move_after_costs`; WebSearch/WebFetch, logged (D19); writes
  `write_reasoning`, `write_view`, `write_decision`.
- **Loses,** as each specialist arrives, the readers for its categories, so no question has two readers. Its skill
  says: inside a specialist's categories, ask first; use the web to check a cited source or fill a gap no one owns.
- **How it hears every point of view:** four all-things-considered views from specialists never shown the portfolio plus technicals' levels;
  code's disagreement map; the voices digest with track records and a mandatory voices table in its view; up to 2
  follow-up asks before its draft; the critic's C5 and C9.
- **Tests:** registry test that it holds no reader for an owned category; brief contents (code-built fields only); ask
  limits and order; integration full, light and event runs.

### 3.12 Open cases (Stage 11, owner, 20 Nov)
- **What:** a specialist's file on one big ongoing story, kept across runs to a fixed deadline. Only news, macro and
  local keep cases, on findings in their own categories; the predictor and the critic never write one.
- **Storage:** no record type. Each case lives in its owner's Reports (`specialist/cases@1`: `opens`, `updates`); its
  state is a fold over the owners' Reports readable at the cutoff (`knowledge/cases.py`), closed when resolved or once
  its deadline has passed.
- **Rules:** opened only on a deep pass, at most 5 open after the same Report's updates; a deep pass restates every
  open case, else the write is refused; any pass may update. The model gives the finding, status, window (1-24 run
  days, fixed), 2-4 scenarios (signed % on the TT-bar sell, probabilities summing to 1 within 0.02, then rescaled)
  and a note; an update gives a status and either new probabilities for the same labels or scenarios from today,
  which code converts: (1 + m_open) = (1 + m_today)(1 + R_local). Code fills the label (GEO, MKT, MAC, GLD or LOC and a
  number never reused), the ids, the TT-bar sell and world spot at the cutoff, the expected move (Σ p × (low + high) /
  2) and the deadline (18:59:59Z on the window's last run day; it never moves).
- **Move since (code only):** the TT-bar sell's and world spot's % since open, run days used, the move left ((1 + E) /
  (1 + R) - 1) and that less the round trip on 1 tola, toward zero; a missing price is n/a, never 0. The owner's
  question lists its open cases with these numbers; the predictor's briefs and the critic's list up to 8 (their
  Reports in the read ids); the full email has an Open cases section, the dashboard a card in Specialists.
- **Scores:** at the deadline, R from the anchor to the last TT-bar sell stored by it (none in the last 3 run days:
  unscored); error R - E at open; per specialist n, bias and size skill 1 - Σ|e| / Σ|R| against no move. One
  scoreboard line; nothing feeds decisions.
- **Tests:** the twins (deadline, expected move, conversion, fold, scores), the write rules, a two-run case, the
  brief block, the email and dashboard lines, scoring at the deadline.

### 3.13 Tool requests (Stage 6)
- Agents have no shell or files. A specialist asks for a tool with a finding of the new type `tool_request` (name,
  purpose, inputs, outputs, test cases from stored data). The email lists new requests; you approve; a developer builds
  the tool with tests into a reviewed release, and only then does it join the specialist's card.
- **Built:** `write_report`'s `tool_requests`; code checks the shape and that each test cites what the pass saw, then
  stores it. Nothing is built or run.

### 3.14 Ledger and email
- **Ledger:** unchanged except a new `event` slot in `decisions_on`. Level crosses never fill.
- **Email (`output/compose.py`):**
  1. The three lines, as today.
  2. Levels on their board prices: "TT-bar sell (you pay) above Rs X: rise confirmed, buy n. TT-bar buy (you get) below
     Rs Y: sell, take cash", with the rupee distance to each and the other board price now.
  3. Horizons, "days ↓ 55% · weeks ↑ 60% · months ↑ 70%", each with its main driver.
  4. The long view, and the asymmetry for this size.
  5. **Points of view:** each specialist, and the top voices for and against.
  6. **Where we disagree** (at most 3), with the contested tag when it applies.
  7. Weekly use, scores, forecasters and tool requests to approve, sources.

  Event and level alerts go out at once. The phone page is deferred until you ask.
- **Tests:** compose fixtures per section; each level alert sent once.

### 3.15 Stage 7: reasoned levels and wake-ups (owner, 13 Nov)
- **Levels come from the prediction, never from arithmetic.** A level is a point to re-decide, never an order or a
  stop-loss: touching a price is never by itself a reason to sell. A view gives one only where the forecast supports
  acting there (0–4, each with its reason and evidence), else says why in `no_level`. A SELL weighs a further fall
  against a recovery after costs (60% down against 40% up with high confidence in the recovery is a weak sell).
  `daily_range`, swings and `bracket_odds` check a level, never set it; write_view no longer refuses a close one.
- **No hard rules:** the view says what `changed` since the last run's final view, which session 1's brief shows
  ("Last run": its chances, levels and wake-ups, code-built). The critic's C13 judges each level's case, each change
  and each wake-up.
- **Wake-ups:** the final view sets 0–5 conditions when the analyst senses instability (most days none; not an
  allowance): a time, a price test, a news story (categories and/or words, confirmed by the quick check), a
  forecaster's new item (its own feeds, `forecasters.json`), a calendar event; each with its reason and evidence,
  expiring within 7 days. The hourly check (11:00, 13:00–17:00, 19:00–21:00 PKT; nothing runs at night, so an
  overnight one is checked at 11:00) evaluates them in code and fires each once; the event run's brief says what
  fired, its email why. Only the latest final view's wake-ups are watched. Each level still counts as a price trigger
  through the level check. A price wake-up asks the move's specialists, a calendar one its event's owner, a news or
  voice one its items' owners, a time one none.
- **Limits:** no daily cap on extra runs (the 2 scheduled runs stay). They are bounded by one event run per check,
  the run lock, the weekly brake and the analyst's judgment, which the critic checks. Once a day has had an extra
  run, each wake-up a view sets needs `why_another` (what is still unstable, what that run found, why the next 12:00
  or 18:00 run is too late), and only such a wake-up starts another run that day; the email shows it. The safety net
  (move, level, story) keeps one event run a day. A woken run sends no alert (its email says what woke it); a firing
  the gate blocks (busy, the next run near, the weekly brake, a holiday) alerts.
- **Email:** plain instructions: what to do, who woke the run, each level as "At Rs X: we re-decide; we'd sell only
  if …" (or "No sell level: …"), why, what changed, the outlook in words ("slightly more likely down (48%) — …";
  "about even" up to 55% of up and down), what would act differently, the wake-ups watched, what selling would gain
  or lose and the break-even, then account, points of view and sources.

### 3.16 Stage 8: run quality (owner, 16 Nov; an audit of 13 live runs)
- **Skills always in force:** each predictor session's system prompt holds its skills (research, view,
  decide-trade) without frontmatter; there is no Skill tool. The critic has none; a specialist's sub-agent already
  gets its skill as its prompt.
- **One flat band:** the TT-bar sell − buy + packing, in rupees and as % of the TT-bar buy, the band every view is
  scored on. The cost line and each specialist's question state it; `move_odds` uses it when move_pct is left out.
- **Number check:** numbers in records read with `get_report` or `get_finding` count as seen (each passed the check
  when written), a critique's not; a difference, midpoint, % change or share of found numbers written with it is
  accepted; a number only typed into a call's input never becomes seen through its echo, but the analyst's own prices
  in `remaining_move_after_costs` and `bracket_odds` do, like levels.
- **Reading:** session 1's draft is refused until every specialist Report of the run (failed ones apart) was read
  in full with `get_report`. A driver's or a finding's news item must have been opened with `read_news`, a URL
  fetched with WebFetch (a search result is not the page).
- **Sizes and costs:** a driver's rupee size needs `size_basis` (a figure read that gives the rupees, converted
  where units differ; 0 when none sizes it), its numbers checked; C12 judges it. A proposed BUY or SELL needs the
  predictor's own `remaining_move_after_costs` answer for its size whose scenarios, classed up, flat or down on the
  band as views are scored, give one horizon's chances within 0.01.
- **Levels:** `bracket_odds` measures from the TT-bar buy its entry implies. At its lows, technicals' support is the
  nearest swing low below in parity's last 3 years, its day named in the question.
- **Surface passes:** a short checklist in each specialist skill, pointed to by the question; the question lists the
  producers the pass may ask; `[agent] surface_model` (default fast_model) runs them.
- **Small fixes:** an up/down tie is called flat; `news_history` says when matches are outside the caller's
  categories; refusals by the SDK's MCP server ("Input validation error:") are counted like the CLI's.

### 3.17 Stage 9: dashboard (owner, 17 Nov)
- **Where:** `goldpaper dashboard serve` on the VPS, bound to its Tailscale address (`[dashboard] bind`), its own
  user, read-only store, network limited to the tailnet; caddy keeps 80 and 443. The owner opens it on his phone
  with Tailscale on.
- **What:** the approved Gold Desk look (dark and gold, plain words, every chart titled): Now, Account, Prices,
  Specialists, Runs (and inside one run), Health, Schedule; a sidebar on wide screens, a tab bar on the phone. Every
  view is JSON built by code from the store; model text is shown as text, escaped.
- **Controls:** run a full review now, pause and resume (the stop-all), skip the next run (recorded as skipped by
  the owner), set the review and evening times (10:00–21:00, 3 hours apart, Mon–Sat, from the next day). The page
  only spools a request (per-process token, origin and host checks, a confirm step); root's `control apply` checks
  it against a fixed whitelist, carries it out, records it and confirms by a one-line email. The run times have one
  source, `control/schedule.json`: the code's run slots and the run timer's drop-in.
- **Email:** `[notifier] style = "short"`: a run, no-decision or alert is one line and the dashboard link
  (`[dashboard] url`); "full" until the owner confirms the dashboard.

### 3.18 Stage 17: scorecard, reviews and lessons (owner, approved 30 Nov)
- **Why:** scores say how often we were right, never why, and nothing counts a move we missed. No decision is ever
  undone or deleted: a review learns from it instead. Built in three steps, each reviewed before it goes live:
  scorecard first, reviews second, lessons last (owner, 30 Nov).
- **Memory, five layers** (nothing deleted; each built from those above): facts (code); run records (hash-chained);
  scores (code); reviews (new); lessons (new).
- **Step 1, scorecard and scoring:**
  - A call's test is true, false or unresolved: no reading in force at its `by` within the last 3 run days is
    unresolved, never false. Each distinct version (test, by, confidence) is scored once, tied to the decisions that
    carried it; a revision is a new version.
  - Each decision stores, when made, its frozen alternative and its tag. A HOLD while the cash buys a tola: buying
    the plan's next step (its nearest level's tolas, else 1) at that run's TT-bar sell. A BUY: the wait the run
    weighed (its nearest BUY level if the sell reaches it by that level's deadline, else that deadline's quote; with
    no level, the quote 7 days on). A HOLD the cash cannot act on: none, never a missed buy. Code scores each against
    what happened (same cash, packing and deadline): the hypothetical opportunity cost, shown apart from the
    portfolio's profit and loss; unresolved when a quote is missing. Tags: level reached, deadline buy, no-edge step,
    evidence buy, event wait, wait with edge, paced wait; each tag scored by its frozen alternatives.
  - Benchmarks from each period's start: steady weekly buying (one tola at the week's first run while the cash buys
    one) and everything on the first day, with the same cash and packing.
  - A fresh view first (owner, 30 Nov: no bias toward its own decisions): predictor session 1's brief keeps the
    facts (past fills, the portfolio, the last view's levels with what was reached or expired, which Stage 15's
    rules need) but not the last view's chances, call or reasons; write_reasoning's answer shows them, and get_report
    refuses the predictor's own past views and reasoning until then. The view then says what changed and why.
  - Test periods: `goldpaper period start <label>` opens one with its start date, release, cash and benchmarks; the
    book counts from it. The headline is continuous: every period's result summed, so a fresh start can never improve
    it. `goldpaper period add-cash <current label> --cash N` adds cash put in (owner, 12 Dec): never profit; the
    benchmarks invest it from the first decision on or after it.
- **Step 2, reviews:** started by code (a 5% move within 10 run days either way, one review per move naming its local
  quote; a call scored false; a sample of good waits and buys), by the system's own `review_if` (up to 3 a run, at
  most 30 days) or by the owner (a run's Review button, Review these dates, `goldpaper review`); at most 1 automatic
  a day. Two passes of a fresh session: A sees only what the decision saw and judges it; B sees the outcome and says
  what changed. Conclusions: sound decision and unlucky (no lesson), missed evidence (stored before the cutoff and
  absent from what the run read), misread, rule-forced, rushed or too patient, cause uncertain. Opus and Sonnet are
  compared on the same past cases, outcomes hidden, before one is chosen.
- **Step 3, lessons:** a review proposes 0 to 2, each tied to a situation from a fixed list; 3 distinct cases (one
  per market move) make a candidate; a candidate is shadow-tested (for later decisions in its situation, code scores
  what it would have done against what we did, by the frozen alternatives) and reaches the predictor's brief only
  after it does better; then a decision against it says why (the critic's C15); retired when later cases go against
  it. A lesson that would change a code rule goes to the owner; code and config never change by themselves.
- **Tests:** each rule above, its twins where reference.py defines one.

## 4. Relationship map

```
 timers: 12:00 review · 18:00 light (19:00 winter CPI/jobs days)     hourly check 11:00–21:00 (code only)
            │                                                              │
 collectors ─▶ writer ─▶ STORE (append-only) ◀──── event detector + level watch ─▶ alert email
                            │  read-only, time gate                        │ (wake-ups; safety net ≤1 event run/day)
                            ▼                                              ▼
              CYCLE RUNNER (code: cutoff, gate, budget, pass picker, time budget, rounds, retry)
        ┌────────────┬────────────┬──────┴──────┬────────────┐
        ▼            ▼            ▼             ▼            ▼        P3: sub-agents of session 1,
      news        voices        macro         local     technicals    fixed template, same cutoff
        └── own tools ─▶ readers · analysis · web (logged) ─▶ write_report ─▶ Report
                            │
        code: ids, statuses, disagreement map, long view (no model text) ─▶ brief (hashed)
                            ▼
     PREDICTOR / orchestrator, session 1: get_report · web · ask ≤2 (blocks; runner runs a deep pass)
                                          write_reasoning · write_view(draft)
                            ▼
     CRITIC, fresh session, own tools ─▶ write_critique (Report)
                            ▼
     PREDICTOR, session 2, fresh, prompt = ids only (session 3 only by rule)
                                          answers · write_view(final) · write_decision
                            ▼
     decision + snapshot (hash chain) ─▶ ledger ─▶ scoreboard ─▶ email ─▶ backup
```

**Who sees what:**

| Session | Portfolio | This cycle's other Reports | Earlier specialist Reports | Draft, critique | Transcripts | Web |
| --- | --- | --- | --- | --- | --- | --- |
| Specialist | never | never | yes, with their cutoffs | never | never | yes (technicals: no) |
| Orchestrator, session 1 | yes (Q12) | yes, by id | yes | — | never | yes, logged (D19) |
| Critic | yes (for C6, C11) | yes, by id | yes | draft and reasoning, by id | never | yes, logged |
| Orchestrator, session 2 | yes | yes, by id | yes | both, by id | never | yes, logged (D19) |

- **Untrusted text:** prompts and briefs hold only code-built fields (Decimal, enums, ids). Model-written text (digests,
  findings, objections) arrives only as tool results, treated as quoted material, as news is today.
- **One contract:** every producer is asked with a Request (`ask.schema.json`) and answers with a Report
  (`report.schema.json`): Phase 2 tools, Phase 3 specialists, the predictor's view and the critic's critique. Other
  records: `reasoning`, `decision`, `snapshot`, `receipt` (Phase 1, unchanged). Open cases live in specialist Reports
  (Stage 11).
- **Who starts what:** only code starts sessions; agents call only their own gateway. Nothing contacts a real person,
  and nothing can place an order.

## 5. What changes in today's code

**Recovered from git, not redesigned:** `git show 88459d2^:contracts/report/1.2/report.schema.json`,
`…/registry/extensions.json`, `forecasters.json`, `resolution_rules.json`, `case/1.0`, `case_event/1.0`;
`8d8dee9^:src/goldpaper/decision/scoreboard.py`.

**Changed:**

| File | Change |
| --- | --- |
| `config.py` | No runs-a-day cap (Stage 7; replacing `sessions_per_day`); sessions per run 12; per-role turns and time; phase budgets; parallel cap 2; critique and ask caps 2; event thresholds and hours; weekly budget per model; degrade 60% |
| `types.py` | RunKind adds `review\|light\|event\|specialist\|critic`; RunState gains `role` and `trigger` |
| `knowledge/registries.py` | Tool lists per card; ownership map; Phase 1 locks dropped |
| `knowledge/readers.py`, `reports.py` | Macro, voices and indicator Reports; category scoping per role; `ask` to an agent |
| `knowledge/context.py` | A brief per role from code-built fields only; the last decisions' reasons move behind their ids |
| `records/write_tools.py` | `write_view`, `write_critique`, `write_report` (one write path; checks for board-price levels, fundamental driver, excerpt substring, strike rule); `event` slot |
| `agent/gateway.py` | One Gateway per session, its MCP server named by role; each call served as its caller (toolUseId) |
| `agent/runner.py` | A SessionSpec per role; the specialists' sub-agent definitions; never-resume kept |
| `agent/budget.py` | Runs, sessions per run, our own usage count per role and model, five-hour check, degrade, `allowed_warning` stop |
| `agent/fake_model.py` | Scripted sessions per role |
| `data/collectors/news.py`, `prices` | Atom feeds; the APP interbank parser |
| `output/compose.py`, `cli.py` | New email sections; `run review\|light\|event`, `check`, `backfill` |
| `contracts/` | `report.schema.json` gains recovered `views`, `opinion_stage`, `continuity` (and `specialist/cases@1` in Stage 11), all optional (Q19); `snapshot.schema.json` gains `trigger`; rows added to `producers`, `feeds`, `sources`, `metrics`, `calendar`; finding types `objection`, `tool_request`; new refusal codes |
| `deploy/` | `run@` MemoryMax from measurement, TimeoutStartSec = cap + 10 min, `OOMPolicy=continue`; a timer per run kind (light fires at 18:00 and 19:00, the calendar picks one) |
| `agent_home/` | One folder per role; today's files move to `predictor/`; skills become `view` and `decide-trade`; `research` stays until Stage 5 is switched on |
| Docs | `ARCHITECTURE.md`, the `DEV.md` §3 map; `PHASE2.md` and `PHASE3.md` as each phase starts |

**New:** `agent/cycle.py`, `knowledge/analysis.py`, `decision/scoreboard.py`, `decision/events.py`;
`data/collectors/macro.py`, `voices.py`; `contracts/extensions.json`, `forecasters.json`, `resolution_rules.json`
(recovered) and, in Stage 6, `case.schema.json`, `case_event.schema.json`; `agent_home/critic/` and five specialist
homes; `deploy/systemd/goldpaper-check.{service,timer}`, plus `goldpaper-inbox.*` if forwarding is approved. Tests:
`tests/agent/test_cycle.py`, `tests/knowledge/test_analysis.py`, `tests/decision/test_scoreboard.py`, `test_events.py`,
`tests/data/test_macro_collectors.py`, `test_voices_collectors.py`; a fixture per source; contract tests for ownership
and extensions; injection tests for both model-text paths; integration days for review, light and event runs.

**Deleted:** `DailyRunner` (into the cycle); the hard-coded `PREDICTOR_TOOLS`, `ASKABLE` and phase lock;
`challenge-premises` (into `view`); when Stage 5 is switched on, the `research` skill (the predictor's readers already
leave owned categories);
the one-tool-set and one-gateway tests (rewritten); PHASE1.md's Q13 "no targets, stops or horizon".

**Kept:** the Agent/Task deny (lifted only for this run's specialists in session 1) and never-resume tests, the
reference twins, the single-implementation interfaces.

## 6. Build stages
Each stage is built while the one before it runs live, ships with its tests green (pytest, fixtures, fake model), and
is switched on only when the stage before it is done.

| Stage | Ships | Your decisions | Done when |
| --- | --- | --- | --- |
| 0 | Phase 1 live; usage (and which rate-limit readings arrive), time, memory, source failures measured; honest UA | D1, D2 | ~20 live runs, no chain, gate or delivery failure |
| 1 | View, analysis tools, long view and backfill, critic, rounds, fresh session 2, own usage count, email lines | D3–D9 | Every run has draft, critique and final; refusal and injection tests green; 2 live weeks within budget |
| 2 | Collectors, calendar, readers, indicator Report | D10, D11 | Each source fetched once from the VPS; readers match hand values; 1 live week |
| 3 | Scoreboard (every view since Stage 1), hourly check, event and level runs, 19:00 shift, degrade mode | D12–D15 | An event day passes integration; caps hold for 2 live weeks |
| G | Gate report by email | D16 | §3.8's gate conditions met |
| 4 | Specialist frame (sub-agents of session 1); news and voices; follow-up questions; voice-call extraction | D17–D20 | Memory and use per review measured; ownership test green; 2 live weeks within budget |
| 5 | Macro, local, technicals; the predictor becomes the orchestrator | — | Full, light and event runs live 2 weeks within budget |
| 6 | Forecaster track records, tool requests (open cases moved to Stage 11) | D21 | First voice calls scored; Phase 3 keep rule checked |
| 7 | Reasoned levels, wake-ups, the plain-instructions email (§3.15) | owner, 13 Nov | Wake-ups set and fired as the analyst judges; the critic's C13 in every critique |
| 8 | Run quality (§3.16) | owner, 16 Nov | Skills in force and every Report read in each live run; one flat band in every Report |
| 9 | The owner's dashboard and controls; one-line emails (§3.17) | owner, 17 Nov | The owner opens it on his phone over Tailscale; each control done and confirmed; style short switched on |
| 10 | History's odds on each level: how often the price got that far within 7 and 28 days, in the view, the email and the dashboard; guidance only (C13, major) | owner, 18 Nov | Every live level carries its odds; a reason departing from them says why |
| 11 | Open cases: news, macro and local keep files on big stories to a fixed deadline; code measures the move and scores it (§3.12) | owner, 20 Nov | A live case opened, restated and scored at its deadline |
| 12 | Each run's full report on the dashboard, from what the run stored: the decision and the trade weighed, prices at the cutoff, the outlook, each specialist's call and Report, the drivers, the reasoning, the critique and the sources read; no model call | owner, 20 Nov | The owner reads a live run's full report on his phone |
| 13 | Premium realism on levels: code stamps each level's premium facts (the premium now and this week, the premium it needs at today's world price, the world price that reaches it at today's premium), in write_view's answer, the briefs, the email and the dashboard; the critic's C13 (major at most) | owner, 23 Nov | Every live level names the path that gets the bar there |
| 14 | The buying-timing goal: buy n tolas now or wait with a plan, from one argued call a run (its test scored by code at its date, Brier on its confidence); code stamps the waiting cost; plan_summary in the email and the dashboard; the timing score against the average TT-bar sell since 24 Nov; the critic's C14 (major at most); the predictor at effort xhigh | owner, 23 Nov | Every live view carries a call with a test and a plan that follows from it; calls scored |
| 15 | Commitment and the edge of waiting: each BUY level has a deadline (21 days at most), the analyst's own reach chance and a fallback; code stamps history's chance and the edge (the expected entry by those odds against buying now); while the cash buys a tola, a wait without a 0.5% edge is refused, a last-run level (reached or not) is kept, bought, or lowered or dropped only on new evidence, and a level's fallback buy is owed from its deadline day (capped by cash) unless new evidence says otherwise; the brief lists both; each level's trail on the dashboard; C14 checks them (major at most) | owner, 24 Nov | No live level is lowered after being reached without new evidence; every wait carries an edge |
| 16 | The event playbook, event-aware buying and the simple Now page: each view carries 0 to 4 dated events of the next 21 days (a calendar event, or one dated from news opened in the run), each with two branches (which way gold likely goes, what we do), and the decision's reasons and biggest risk in plain words; a level may wait for an event (after); within 24 hours before a calendar one a wait needs no edge and a BUY says why it can't wait; the Now page as the owner's mockup (what we did and the plan's progress, the dates to watch with our deadlines, our view in words, prices, the account, what we watch); the short email's Next line; C14 checks the playbook | owner, 25 Nov | A live day's print is planned for before any buy; the owner reads Now without help |
| 17 | Scorecard, reviews and lessons (§3.18), in that order: honest scoring (three outcomes, the version in force, frozen alternatives, tags, benchmarks, test periods); two-pass reviews; shadow-tested lessons | D22–D25 | Step 1: every decision scored against its alternative and both benchmarks; step 2: past runs reviewed correctly; step 3: a lesson passes its shadow test |

## 7. Your decisions D1–D25 (recommended default first)
1. **Phase 1 live sign-off (Q15):** about 20 live runs over 2 weeks, with no chain, gate or delivery failure.
2. **Page-reader user agent:** the live-gold-rate reader sends `Mozilla/5.0 GoldMarketReader/3.0`
   (live_gold_rate.py:21). Switch it to the honest agent (config.py:99); resume the source only if the site accepts it.
3. **Levels and horizons (changes Q13):** yes. Buy levels on the TT-bar sell, sell levels on the TT-bar buy; signals and
   alerts, never automatic fills.
4. **Critic, rounds and debate:** you get draft → critique → answers → final, round 2 only by rule, at most 2 critiques;
   in Phase 3 also five independent views, the disagreement map and up to 2 follow-up asks before the draft. Left out:
   open bull-against-bear debate, because agents in debate flip right answers under peer pressure (Wynn 2025), debate
   doesn't reliably beat independent answers (Smit 2024), and aggregating independent views gives most of the gain
   (Choi 2025). Phase 4 adds cross-questioning, where the orchestrator goes back to a specialist in its own thread.
   Default: as described, critic on the top model.
5. **Contested trades:** flagged, not size-capped, scored separately.
6. **Where Phase 2+ formats live:** `contracts/`, add-only (changes CLAUDE.md's "Phase 1 records only").
7. **World gold history:** a gold-api free key, which you create and enter on the VPS (10 requests an hour; the backfill
   needs 3). Fallback: World Bank monthly data; days and weeks base rates wait for our own history.
8. **Usage budget:** a weekly budget per model in admin config, by default half your plan's weekly allowance, calibrated
   in Stage 0 from the readings that arrive (or your `/usage` page if none do). Degrade at 60%, skip at 80% (Q9), by our
   count or the CLI's total, whichever is higher. Weekly use in each email. If a full Phase 3 review doesn't fit, hold
   full reviews 3 days a week.
9. **Keep-or-drop rules and Gate G (§3.8):** yes.
10. **Keyless sources:** Treasury, ECB, APP interbank, CFTC, Dawn, Tribune, ING (after its terms); calendars by hand;
    Brent dropped.
11. **Voices (2 Nov; shortlist 7 Nov, `docs/VOICES.md`):** the voices sources and the voices specialist follow the
    shortlist. The options below are reference only.
    - forward WhatsApp posts to the AI's Gmail: yes (second app password, IMAP reader, guardrail change); send the
      channel's invite link;
    - YouTube: channel RSS for titles from your watch-list (grey), plus a trial of the **Gemini YouTube-URL route** on
      up to 10 channels once you've read its terms. Free during the preview (8 h of video a day); needs your Google AI
      key; a second model provider. The video URL and our prompt go to Google, and on the free tier Google may use them
      to improve its products. Its output is a machine transcript, stored and labelled as one. Without it, creators are
      heard only by title and through what you forward;
    - send your watch-list of channels (Urdu and English); Kitco podcast transcripts: ask Kitco or skip; skip GLD, X,
      Reddit, StockTwits and TradingView.
12. **Events against "twice a day, max 3":** hourly code-only checks 11:00–21:00 Mon–Sat; at most 1 event run and 3 runs
    a day; otherwise an alert only. On winter US CPI and jobs days the light run moves from 18:00 to 19:00.
13. **Event thresholds (decided 2 Nov):** a 2% TT-bar move since the last cutoff; a level cross; a breaking story by
    word check first (listed categories, 2+ outlets within 2 h), then a quick fast-model AI check that must say
    breaking and matters for gold (medium or high).
14. **Level cross:** an alert, plus an event run if allowed; no automatic paper fill.
15. **Review start:** 12:00 as now: Phase 2 email around 12:50 (by 13:10), Phase 3 around 13:10 (by 13:45). Option:
    start at 11:15 and each email lands 45 min earlier.
16. **Gate G:** you decide go or no-go on the gate report.
17. **Models (admin config):** surface passes on the fast model; deep passes, the orchestrator and the critic on the top
    model.
18. **VPS limits:** run unit memory from measurement and timeout = cap + 10 min; at most 2 specialists in parallel; a
    session killed for memory fails alone (`OOMPolicy=continue`).
19. **Orchestrator web search in Phase 3:** keep logged WebSearch and WebFetch (Q17 stands).
    - For: it can check a source a specialist cites and look up what no one owns, so it stays proactive.
    - Against: a second route into a specialist's categories, and more usage. Its skill says ask first there; the web
      log shows how it uses the web.
    - Option: remove both. It then checks specialist claims only through stored findings and the critic's C1.
20. **Forecasters:** you approve the first entries (LBMA survey analysts, Reuters poll, Goldman Sachs, JPMorgan, UBS,
    ING, APSGJA, your channels). A voice counts only after 5 scored calls.
21. **Open cases:** built in Stage 11, ahead of the planned slot (owner, 20 Nov).
22. **Review triggers:** a 5% move within 10 run days, either way, one review per move (owner, 30 Nov).
23. **Reviewer:** at most 1 automatic review a day; Opus or Sonnet chosen after both review the same past cases, outcomes hidden (owner, 30 Nov).
24. **A lesson** becomes a candidate at 3 distinct cases and is shadow-tested before the predictor sees it (owner, 30 Nov).
25. **Resets** become test periods; the continuous headline sums every period (owner, 30 Nov); no new period now: the existing portfolio continues as period 1.

**Your ongoing tasks:**
- **Calendar:** US CPI and jobs dates once a year; FOMC once a year, checked after each of its 8 meetings; SBP MPC dates
  from a browser when SBP announces them. **Holidays:** confirm each Eid after the moon sighting (2 a year).
- **Voices:** forward useful WhatsApp posts when you see them; approve or reject proposed forecasters (in the email).
- **Tool requests** (Stage 6): approve or reject them as the email lists them.
- **Keys, once each:** gold-api; Gemini and a second Gmail app password if approved. Renew the Claude login token when
  alerted (Q11).
- **Each stage, about every 2 weeks until February:** its decisions, the gate report, the release review (Q18).
- **Weekly:** glance at the usage and score lines in the email.

## 8. Risks and limits
- **Usage on Max:** estimates, not measurements. It shares your weekly window with your own use, hence the fast model,
  our own usage count, degrade mode and Stage 0 measurements.

| Setup | Sessions a run | Model time a run | Model-hours a week |
| --- | --- | --- | --- |
| Phase 1 (today) | 1 | 8–15 min | 2–3 |
| Phase 2 | 3–5 | 25–45 min | 5–9 |
| Phase 3 full review | 9–12 | 75–120 min (70–105 wall clock, 2 in parallel) | 12–20 with light and event runs |

  Anthropic's dated guidance (Aug 2025) put Max 5x at 15–35 Opus-hours a week, so an all-top-model Phase 3 could use
  most of it.
- **Run time:** a full review takes about 70 min (cap 105), a light or event run about 45. Prices move between the
  cutoff and your email: paper fills use cutoff prices; your real trades use the counter's price at the time.
- **VPS memory:** the sub-agents run inside session 1's CLI process; measure its peak with two specialists running.
- **Quality is unproven:** no study shows multi-agent setups and critics beating one agent at forecasting over long
  periods (FINSABER: LLM edges fade over 20 years). Track records take months: months views score after 91 days,
  voices after 5 calls each, and 40 scored pairs detect only large effects. Everything is judged by the keep-or-drop
  rules.
- **Data terms:** Kitco, YouTube, SPDR and Investing.com limit storing. Hourly reads raise our load on the price pages
  5×. robots.txt is unchecked in private testing (your decision); permission comes before going public. A 401/403
  pauses a source, and nothing is evaded.
- **Replay gaps:** web fetch returns a summary and the web log keeps only its hash, so a web quote can't be checked
  word for word; voice text expires at 30 days (the checked excerpt stays); TT-bar history before our collection exists
  only as cited news, so the long view uses derived parity.
- **Unverifiable offline (each gets a live smoke test in its stage):** a 15-min sub-agent pass inside session 1; at
  most two of five sub-agents running at once; that the CLI sends `_meta.claudecode/toolUseId` on every MCP call;
  which rate-limit readings a Max login actually sends; concurrency limits on a Max login; each new source from the
  VPS's IP, and the APP post format; real Report sizes; the quality of Gemini transcripts.
- **Model behaviour:** sycophancy either way between critic and drafter (monitored); specialists sticking to their last
  view (audited once track records exist); hindsight in voice extraction (`price_at_claim` stamped by code, no later
  prices shown); injected instructions, confined to quoted tool results and tested on both paths.
