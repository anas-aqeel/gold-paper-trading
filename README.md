# gold-paper-trading

Paper-trading research for physical 24K gold in Karachi (PKR per tola).
Paper only: nothing in it can place a real order. Research, not advice.

## How it works
1. At the owner's run times (two a day, Mon–Sat, set from the dashboard), each run first collects prices (pakgold.net, livepriceofgold.com, gold-api.com, sarafa.pk), news (Business Recorder, APP, Dawn, The Express Tribune, ING THINK, Fed, GDELT) and macro data (US Treasury yields, ECB rates, the interbank dollar, CFTC positioning): checked, de-duplicated, append-only.
2. Then Claude sessions (Agent SDK, your Max plan), each fresh, read them through a gated tool server; nothing stored after the cutoff is visible.
3. The predictor sees its paper portfolio, researches as it judges best (stored prices, news and articles, base rates, web search and fetch), argues against its own case (3 to 5 scenarios, a pre-mortem) and drafts a view: one argued call (what will happen, why, by when, how sure, what proves it wrong, and a test code scores at its date), chances for days, weeks and months, the drivers, what changed since the last run, BUY levels (only where the forecast supports buying there), wake-ups for code to watch and the proposed buy or wait, with code's cost of waiting.
4. A separate critic checks the draft (C1 to C14); a fresh predictor session answers each objection in its final view and makes one decision as it proposes: BUY n whole tolas now, or wait (HOLD) with a plan. No sells under the goal. A second round only when the rules call for it.
5. Code fills the decision at the stored TT-bar prices and stores it write-once with a snapshot of what it saw; the paper ledger (Rs 1,000,000 to start) is recomputed from these records.
6. Every hour from 11:00 to 21:00 PKT (clear of the runs), code checks the wake-ups the last final view set and, as a safety net, a 2% move, a level crossed or a breaking story (the fast model confirms a story). A wake-up starts an event run; after a day's first one, only a wake-up with its case for another run does. The safety net alerts at once and starts at most one event run a day.
7. After each run you get an email of plain instructions: what to do and the plan, our call, the levels to re-decide at (or why none), why, what changed, the outlook in words, what would act differently, the wake-ups watched, what selling would gain or lose, the account against buy-and-hold and the sources read.

## Layout
| Path | Contents |
| --- | --- |
| `src/goldpaper/` | The system: data, knowledge, records, agent, decision, output, ops |
| `agent_home/` | The predictor's and the critic's system prompts; the predictor's goal and 3 skills |
| `contracts/` | Record schemas and registries |
| `deploy/` | VPS installer, systemd units, secrets ([deploy/README.md](deploy/README.md)) |
| `tests/` | Unit, integration, attack and contract tests |
| `docs/` | [PHASE1.md](docs/PHASE1.md) (plan), [ARCHITECTURE.md](docs/ARCHITECTURE.md), [DEV.md](docs/DEV.md) (rules) |

## Develop
See [docs/DEV.md](docs/DEV.md).

No secrets, email addresses or model names in the repo: they are entered on the VPS.
