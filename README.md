# gold-paper-trading

Paper-trading research system for physical 24K gold in Karachi (PKR per tola, 1–2 week swings).
Paper only: nothing in it can place a real order. Research, not advice.

## How it works

1. Collectors store prices (your two price tools, gold-api.com) and news (Business Recorder, APP, Fed, GDELT) every 15 min: checked, de-duplicated, append-only.
2. 18:00 PKT Mon–Sat: one Claude session (Agent SDK on your Max plan) reads them through a gated tool server. Nothing stored after the cutoff is visible.
3. It writes a blind view, then sees its open calls, then writes a final view and one BUY or AVOID call on one 2-tola bar.
4. Code validates the call, stores it write-once with a snapshot of what it saw, and settles it on the TT-bar price within 12 trading days.
5. You get an email. A scoreboard compares results with a no-skill baseline.

## Layout

| Path | Contents |
| --- | --- |
| `src/goldpaper/` | The system: data, knowledge, records, agent, decision, learning, output, ops |
| `agent_home/` | The predictor's system prompt and its 5 skills |
| `contracts/` | Record schemas, registries, examples |
| `deploy/` | VPS install, systemd units, secrets ([deploy/README.md](deploy/README.md)) |
| `tests/` | Unit, integration, attack and contract tests |
| `docs/` | [PHASE1.md](docs/PHASE1.md) (plan), [ARCHITECTURE.md](docs/ARCHITECTURE.md), [DEV.md](docs/DEV.md) (developer rules) |

## Develop

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements-dev.lock
.venv/bin/python -m pytest -q
python3 -I tests/contract/check_contracts.py
```

No secrets, email addresses or model names in the repo: they are entered on the VPS.

## Status

Phase 1 is built and passes all tests on recorded data. It has not run live yet. Go-live needs:
- the VPS and your Claude token (`claude setup-token`);
- approval of the agent's egress proxy;
- your corrections to the holiday list.
