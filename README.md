# gold-paper-trading

Paper-trading research for physical 24K gold in Karachi (PKR per tola, 1–2 week swings).
Paper only: nothing in it can place a real order. Research, not advice.

## How it works
1. Collectors store prices (pakgold.net, livepriceofgold.com, sarafa.pk, gold-api.com) and news (Business Recorder, APP, Fed, GDELT): checked, de-duplicated, append-only. robots.txt is not checked during private paper testing; permission is sought before going public.
2. 18:00 PKT Mon–Sat: one Claude session (Agent SDK, your Max plan) reads them through a gated tool server; nothing stored after the cutoff is visible.
3. It writes a blind view, sees its open calls, then writes a final view and one BUY or AVOID call on one 2-tola bar.
4. Code checks the call, stores it write-once with a snapshot of what it saw, and settles it on the TT-bar price within 12 trading days.
5. You get an email; a scoreboard compares results with a no-skill baseline.

## Layout
| Path | Contents |
| --- | --- |
| `src/goldpaper/` | The system: data, knowledge, records, agent, decision, output, ops |
| `agent_home/` | The predictor's system prompt and its 5 skills |
| `contracts/` | Record schemas and registries |
| `deploy/` | VPS installer, systemd units, secrets ([deploy/README.md](deploy/README.md)) |
| `tests/` | Unit, integration, attack and contract tests |
| `docs/` | [PHASE1.md](docs/PHASE1.md) (plan), [ARCHITECTURE.md](docs/ARCHITECTURE.md), [DEV.md](docs/DEV.md) (rules) |

## Develop
See [docs/DEV.md](docs/DEV.md).

No secrets, email addresses or model names in the repo: they are entered on the VPS.
