# Brief for the next session (handover, 7 Nov 2026)

Read with CLAUDE.md (binding rules), docs/PLAN-P2P3.md (approved plan), docs/EVALUATIONS.md (tool tests) and docs/DEV.md.

## 1. What the owner is building, and why
- A private, **paper-only** research system for **physical 24K gold in Pakistan**: TT-bar price in PKR per tola
  (Rawalpindi/Islamabad board via pakgold.net; Karachi sarafa card as context). Paper account starts at Rs 1,000,000;
  decisions BUY n / SELL n / HOLD in whole 1-tola bars; BUY at TT-bar sell + Rs 2,000 packing, SELL at TT-bar buy
  (round trip about Rs 3,200 a tola, 0.75-0.78%).
- His dream is an agent that trades like a thoughtful analyst, "**not another bot in the market**": proactive (it picks
  its own tools), reads news and geopolitics, the Fed and the dollar, the rupee and local demand, and later **market
  voices** (what popular traders say); it **reasons back and forth** with a critic; analysis is deep, precise,
  sourced ("authentic, no speculation"). Possibly a B2B signal service one day.
- Ultimate architecture (5 phases, his artifact "Gold Paper-Trading Architecture"): P1 one agent; P2 more data,
  analysis tools, events, ledger, scoreboard; P3 five specialists (news/geopolitics, market voices, technicals, macro,
  local) under an orchestrator; P4 persistent threads, cross-questioning, memory analyst; P5 decision model "Jev",
  knowledge graph, trust weights, replay harness.

## 2. How he trades (the agent must follow this)
- **Goal (owner, 23 Nov):** he will buy gold; the system decides **when and how much** (buy n tolas now, or wait with
  a plan), from one argued call a run. Buying costs are paid whenever he buys, so they are never a reason to wait; the
  cost of waiting counts. No sells under this goal; the lines below on selling apply to earlier runs.
- No fixed holding period: about one trade a day, 3-4 a week when signals are strong; hold for weeks or months when
  the long view supports it. Weigh **days, weeks and months** separately.
- Decide on **rupee asymmetry after costs** (small chance of -Rs 5-10k against a big chance of +Rs 20-30k = buy).
- **Never sell just because of a quick rise**; remember the long view (e.g. fell from Rs 560k, now Rs 440k: room to
  recover). Cash is not neutral (the benchmark is buy-and-hold).
- He wants **price levels he can act on himself**, but a level is **a point to re-decide, never a stop-loss**: sell
  only when a further fall is likely and bigger than buying back would cost, and the recovery case is weaker. Levels
  come from the prediction, never from arithmetic (13 Nov).
- For gold, technical tools must look at **daily candles**, not minutes or hours.

## 3. How he wants us to work
- Claude is the **orchestrator**: sub-agents build (a builder agent), test (evaluators) and check (skeptics); Claude
  relays his feedback and reports results in short, plain English. Restate your understanding before big changes and
  **ask before launching builds or large workflows**. Replies executive and precise; he reacts strongly to padding,
  wrong assumptions and work he did not ask for.
- **Use what already exists in the market**: test outside tools hands-on, at their full potential, on the job they
  were built for; never dismiss without running them ("never directly say it won't work").
- Rules that bite (all in CLAUDE.md): paper only; prices only from feeds with source and time; no accounts or paid
  services until he has seen repo, licence and cost; never evade a block (401/403/429: stop and report); Max plan
  only (OAuth token, never an API key); no secrets, emails or model ids in the repo; minimal code; Decimal money; UTC;
  /ponytail-review before each commit; commit trailers as in the session instructions.
- The GitHub account `cedarmark` exists only for Claude (full access is fine there).

## 4. Where the system is (main)
- **Phase 1** (built, never run live): collectors (pakgold TT-bar, Rawa, open-market USD; gold-api world spot;
  sarafa.pk; Business Recorder, APP, Fed RSS; GDELT), append-only SQLite store with one writer, write-once hash-chained
  records, MCP gateway, paper ledger, Gmail notifier (from the AI's account to his inbox; addresses only in the VPS
  admin config), systemd deploy for Ubuntu 24.04.
- **Stage 1**: view with chances for days/weeks/months, drivers with rupee effect and sources, at least one price level,
  trade sized with `remaining_move_after_costs`; **critic loop** (separate session, checks C1-C12, at most 2 rounds,
  strike rule, "contested" tag); cycle runner; own usage budget; `read_news`; analysis tools; long view; backfill.
- **Stage two**: US Treasury yields, ECB-based dollar index, APP interbank USD/PKR, CFTC positioning, Dawn/Tribune/ING
  RSS, event calendar, macro and technicals readers, premium over parity.
- **Stage 3**: hourly code-only checks (2% move, level cross, breaking story by word check then a quick fast-model
  check), event runs (max 1 a day, 3 runs a day in all), 19:00 light run on US CPI/jobs days, scoreboard,
  `strategy_signals` and rule benchmark, NBP/Bundesbank daily history backfill.
- Since: `bracket_odds`; market voices (docs/VOICES.md); Kitco public data and full article text (ING, APP); NBP
  history dated at the market day it prices; the CLI's built-in plugins switched off (they blocked every live session);
  the reasoning's numbers checked like the view's; SBP FY27 MPC dates in contracts/calendar.json.
- 1113 tests pass (x86 and the VPS's ARM). First real run on the VPS (9 Nov, lab config): three sessions in 7.4 min,
  HOLD with two BUY levels, critic 9 objections (8 accepted). Branches: `main` (current), `phase-1` (old Phase 1 code), `stage-1..3`
  (merged), `design-history`.
- **Stage 0 is live** on the VPS since 9 Nov (local tags there: this session cannot push tags; secrets, backfill,
  Gmail, age backup key, the alert check; the owner's email layout since 12 Nov; Business Recorder's print feed read
  at 04:50 PKT, kept after its 7-day review on 20 Nov: it alone stores ~95 night items a week that BR's 30-item latest
  feed drops before the next read; no print batch missed). ~20 runs over 2 weeks (usage, memory, failures, Kalshi's
  failure rate), then /ponytail-audit and Gate G.
- **Stage 4 is built and merged, switched off** (`[agent] specialists = []`): news and voices specialists as Claude
  sub-agents in the orchestrator's session (owner, 11 Nov), each with its skill, tools and categories; code's fixed
  task text; follow-ups that never carry the position; voice calls scorable only on stored text. Smoke-tested on the
  real CLI on a live copy (12 Nov): three decided runs, 322 MCP calls all attributed, 373 MB peak, $2.05-5.75 a run.
  It is switched on only after Gate G, before a 12:00 review.
- **Stage 5 is built and merged, switched off:** macro, local and technicals specialists; the predictor orchestrates
  all five, at most two at a time; one owner per category; technicals price-only, its levels code-filled (parity
  proxy until the TT-bar has history). Smoke-tested twice on the real CLI (12-13 Nov): all runs decided; a full
  review with five deep passes about $9 at API prices (3.5x a Phase 2 run).
- **Stage 6 is built and merged, switched off:** each specialist scored like the predictor (technicals on which of
  code's levels is reached first, the levels and base rate shown in its question), keep-or-drop lines, `cli gate-report`
  (Gate G by email), forecaster track records (a voice is weighed only after 5 scored calls in a horizon, D20 read
  literally), tool requests emailed once. Open cases wait for 4 live weeks of specialists (D21). The weekly-use
  condition needs `[budget.weekly]` in the live config, still unset (the plan never reports its weekly use).
- **Stage 7 is built** (branch `stage-7`, owner's 13 Nov request): levels from reasoning (0–4, each with its case and
  evidence, or why none), what changed since the last run, wake-ups the analyst sets itself (time, price, news, voice,
  calendar; code checks them hourly; no daily cap, `why_another` after a day's first extra run), critic check C13,
  and an email of plain instructions.
- **Stage 8 is built** (branch `stage-8`, owner-approved fixes from an audit of 13 live runs; PLAN-P2P3 §3.16): skills
  always in the predictor's prompt; one flat band everywhere; numbers from records read and simple arithmetic
  accepted, input echoes not; every Report and cited item read before use; driver sizes with a basis; costs tied to
  the view's chances; `bracket_odds` from its entry; technicals' support from parity's 3 years at the lows; surface
  passes with a checklist and `[agent] surface_model`.
- **Stage 9 is live (16 Nov; 9.1 fixes after):** the owner's dashboard at http://<VPS MagicDNS name>:8787/ over
  Tailscale only (Now, Account, Prices, Specialists, Runs, Health, Schedule; PLAN-P2P3 §3.17), controls carried out
  by root from a spool (run now, pause, skip the next run, run times), tested live except run now and skip. The
  emails stay full until the owner confirms the dashboard; then `[notifier] style = "short"`. Surface passes on the
  mid-tier model since Stage 8 (`surface_model` in the VPS config). Stage 10: each level carries history's odds
  of reaching it within 7 and 28 days (the analogs tested worse than the base rate, docs/EVALUATIONS.md). Stage 11:
  open cases, the news, macro and local specialists' files on big stories to a fixed deadline, measured and scored by
  code (PLAN-P2P3 §3.12). Stage 12: each run's full report on the dashboard, from what the run stored. Stage 13:
  each level carries code's premium facts, since the bar has followed falls only partly and the premium has widened
  (owner, 23 Nov). Local history (owner, 23 Nov): `goldpaper backfill app-gold` stores APP's daily association
  rate (daily from 2023, a few posts a year before); APP's two gold news feeds retired (its business feed has their
  posts). Next: the odds and the first cases watched in live runs.
- **Phase 3 switched on live (owner, 13 Nov), before Gate G, to measure its usage:** all five specialists from the
  Sat 14 Nov 12:00 review. The VPS reports each run's cost; the owner compares it with his plan's weekly %. Then set
  `[budget.weekly]`. Off again = an empty `specialists` list. Open cases stay on the plan (owner, 13 Nov).
- **Fresh start (owner, 13 Nov):** every past view, Report, critique, decision and run archived on the VPS
  (/var/lib/goldpaper/store-archive/pre-phase3-reset-20261114/, plus an encrypted backup); prices, news and usage kept.
  The paper account restarts at Rs 1,000,000 with Sat 14 Nov 12:00, the first run on Stage 7 (reasoned levels,
  wake-ups, plain email). First 7-day scores from Sat 21 Nov.

## 5. Decisions
- In force: levels are points to re-decide, never automatic fills or stop-losses; critic on the top model; hourly
  checks with the quick AI check; event runs; strategy tool; `bracket_odds`; market voices: shortlist in
  docs/VOICES.md approved and collected (7 Nov), Kitco used during private testing only.
- Waiting on him: nothing for Stage 0; healthchecks.io stays off until he wants an account.
- The lead's: set the Eid dates active in contracts/calendar.json once Pakistan's Ruet-e-Hilal announces them
  (estimates: Eid ul Fitr about 10 Mar 2027, Eid ul Adha about 17 May 2027).

## 6. Tools tested (details in docs/EVALUATIONS.md)
- Strategy-from-Claude + 10-year backtest + refine (gold): process works; no rule beat holding after costs; refining
  overfits. Kept as `strategy_signals` and a benchmark.
- day-trader-skill (his GitHub share), on US stocks as designed: workflow safe and works; setups lose after costs over
  16 years; 7 pre-registered refinements failed out of sample.
- Instagram @safucryptoo (his share): blocked by Instagram from servers (and from a headless browser, HTTP 429 before
  login); needs Claude in Chrome on his own computer or pasted captions.
- backtesting.py, vectorbt, nautilus_trader, LEAN: each reproduced our gold backtest exactly (LEAN after leaving Auto
  mode). freqtrade only after workarounds.
- Kronos (candlestick foundation model): first test wrongly fed flat single-price candles (owner was right to object);
  on real candles (gold ETFs GLD/IAU 5-minute, US stocks 5-minute and 3 years daily) no reliable edge; 20 days ahead it
  misses 2-3x more than "price stays the same".
- Full-potential round (VPS, 7-9 Nov): freqtrade on crypto, vectorbt, nautilus_trader, LEAN Python: each correct,
  none with an edge after costs. Kronos on GLD daily: worse than "price stays the same". GLD gold-rules screen (1,064
  rules in PKR): none beats holding; selling 5-25% below the high costs return and does not cut the worst falls.
- Scrapling and Firecrawl (his shares), on real sites: same reach and data as our collectors, no gain; ideas reused
  (Kitco's public JSON, per-site article bodies). A site that blocks us is never forced open (his rule, CLAUDE.md).
- Lesson: test each tool on its own job and on the timeframe the owner trades; chart rules alone have not beaten
  holding after costs, so the edge must come from information.

## 7. Why the VPS
- The cloud session was temporary, blocked by several sites (Yahoo, Instagram, Stooq) and by Auto-mode safety checks
  on outside code, and could not keep long runs (2-hour limit) or run the live system.
- The VPS: Oracle Cloud, **ARM (aarch64), Ubuntu 22.04** (the installer targets 24.04: check before installing; he
  said not to upgrade the OS yet), 2 CPUs, 11 GB RAM, 150 GB free, SSH over Tailscale only (ssh.service waits for
  tailscaled). It also runs Docker (caddy on 80/443, code-server on 8080) and "hermes" services: do not disturb them.
- Setup checks: Python 3.12 from deadsnakes; `requirements-dev.txt` (the hash lock is x86 only); confirm the
  claude-agent-sdk wheel and its bundled CLI 2.1.316 work on ARM (the runner refuses any other CLI version).

## 8. Team: two Claude sessions (the owner can talk to either)
- **Lead (cloud session "System planning and research")**: owns development (src, tests, contracts, agent_home,
  docs) and is the only one that merges into `main`; writes a test brief for each tool or idea the owner shares;
  reviews results; keeps this brief, the plan and docs/EVALUATIONS.md current; reports to the owner.
- **Lab and ops (VPS session)**: runs everything that needs the real machine: hands-on tool tests at full potential
  (in `/home/ubuntu/eval/<tool>`, one heavy job at a time, each re-checked by a second agent), Stage 0 install and
  live runs (the owner types every secret himself), logs and monitoring, ARM and Ubuntu 22.04 checks. Code changes it
  needs go to a branch `vps/<topic>` for the lead to review and merge.
- **Sync**: messages between the two sessions; both `git pull` before starting work. A request that belongs to the
  other session is passed on, not done twice. Results of a test go to its REPORT.md on the VPS and, as a verdict,
  into docs/EVALUATIONS.md through a branch.
