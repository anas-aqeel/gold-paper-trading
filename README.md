# gold-paper-trading

Paper-trading research for physical 24K gold in Karachi (PKR per tola, 1–2 week swings).
Paper only: nothing in it can place a real order. Research, not advice.

## How it works
1. 12:00 and 18:00 PKT Mon–Sat, each run first collects prices (pakgold.net, livepriceofgold.com, gold-api.com, sarafa.pk) and news (Business Recorder, APP, Fed, GDELT): checked, de-duplicated, append-only.
2. Then one Claude session (Agent SDK, your Max plan) reads them through a gated tool server; nothing stored after the cutoff is visible.
3. It sees its paper portfolio, researches as it judges best (stored prices and news and their history, web search and fetch), argues against its own case (3 to 5 scenarios checked against what it read, a pre-mortem), then makes one decision: BUY n, SELL n or HOLD (whole tolas).
4. Code fills it at the stored TT-bar prices and stores it write-once with a snapshot of what it saw; the paper ledger (Rs 1,000,000 to start) is recomputed from these records.
5. After each run you get an email: three plain lines (the decision, why, what would change its mind), then the trade, the balance sheet against buy-and-hold, the reasoning and the sources it read.

## Layout
| Path | Contents |
| --- | --- |
| `src/goldpaper/` | The system: data, knowledge, records, agent, decision, output, ops |
| `agent_home/` | The predictor's system prompt and its 3 skills |
| `contracts/` | Record schemas and registries |
| `deploy/` | VPS installer, systemd units, secrets ([deploy/README.md](deploy/README.md)) |
| `tests/` | Unit, integration, attack and contract tests |
| `docs/` | [PHASE1.md](docs/PHASE1.md) (plan), [ARCHITECTURE.md](docs/ARCHITECTURE.md), [DEV.md](docs/DEV.md) (rules) |

## Develop
See [docs/DEV.md](docs/DEV.md).

No secrets, email addresses or model names in the repo: they are entered on the VPS.
