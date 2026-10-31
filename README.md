# goldpaper

Phase 1 of a **paper-trading research system** for physical 24K gold in Karachi (PKR per tola).
Paper only: no order tool exists anywhere, and nothing here is advice.

Every trading day at 18:00 PKT one locked-down Claude session (Claude Agent SDK, on your own Max plan) does the
following:
- reads stored gold prices and news through a gated tool server;
- writes a blind view, then sees its open calls and writes a final view;
- makes one BUY or AVOID call on one 2-tola bar.

Code then:
- checks the call and fills in every id, time and price;
- chains it into a write-once record;
- resolves it automatically after 12 trading days;
- sends you a plain-English message.

Messages go through a pluggable notifier. Today that is a file outbox on the VPS; the WhatsApp sender comes once you
choose it. Only a second WhatsApp account sending to **your own number in a private chat** meets PHASE1 ("posts only
to you") and Q4 (pakgold's prices are shown only to you): a WhatsApp Channel can be followed by anyone and would
republish pakgold-derived prices, so the notifier refuses a channel or group recipient.

**Status (31 Oct 2026, after the review fixes):** every Phase 1 part is built and integrated, and the 31 review
findings are fixed or answered (docs/DEV.md §12). The whole cycle runs end to end in the tests, from recorded fixtures
to the outbox, with a scripted stand-in for the model; the contract checks pass. Still to do:
- run the live agent for the first time (it needs your token on the VPS);
- choose the WhatsApp sender (your own number, private chat);
- approve the agent's egress proxy (a go-live blocker: until its drop-in is installed the installer leaves the run
  timers off);
- correct the holiday list.

Open items are listed in [docs/DEV.md §11](docs/DEV.md#11-integration-31-oct-2026).

- Plan: [docs/PHASE1.md](docs/PHASE1.md) · Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
  Contracts: [docs/SCHEMA.md](docs/SCHEMA.md) and [contracts/](contracts/)
- Developer guide, module map, rules, the full interface listing and the integration notes:
  [docs/DEV.md](docs/DEV.md)
- Installing on the VPS (users, timers, secrets, backups): [deploy/README.md](deploy/README.md)

Quick start (development):

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements-dev.lock
.venv/bin/python -m pytest                        # all tests; tests/integration runs the whole daily cycle
python3 -I tests/contract/check_contracts.py
.venv/bin/python -m goldpaper.cli version
```

Day-to-day commands on the VPS (as `python -I -m goldpaper.cli …`, or `goldpaper …` once installed):
- `notify list`: read the messages waiting in the outbox;
- `run daily`: the 18:00 run (systemd starts it);
- `resolve`: the checks engine;
- `scoreboard`: the current scoreboard;
- `verify-chain`: re-check the record chain;
- `source resume SOURCE_ID`: clear a paused source after you have checked it;
- `budget show` and `budget clear-stop`: see or clear a stop on all runs after a login or billing problem;
- `token expires-on YYYY-MM-DD`: record when your Claude login token expires.

No secrets, tokens, phone numbers or model names belong in this repo. You enter the model name and tokens on the VPS.
