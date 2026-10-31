# deploy/

Owner: builder 'ops'. How goldpaper runs on the VPS (Ubuntu 24.04, PHASE1 Q10): systemd units and timers, one Linux
user per role, an installer that also updates, and the backup, restore and secret helpers. Nothing in this folder
holds a secret, a phone number or a model name: you enter those on the VPS.

| File | What it is |
| --- | --- |
| `systemd/` | One `.service` per job plus its `.timer` (or `.path`), `goldpaper.target` (all timers) and `goldpaper.slice` (shared memory and CPU limits) |
| `install.sh` | Installs or updates to the reviewed tag checked out here; stops at the first failure |
| `set-secret.sh` | Enter one secret on the VPS, root-only, never echoed |
| `goldpaper-admin.sh` | Installed as `/usr/local/sbin/goldpaper`: the CLI for you, run as a service user (never root) |
| `restore-test.sh` | The restore test, run where the age private key is (the GitHub job or your computer) |
| `config.example.toml` | The admin config, copied once to `/etc/goldpaper/config.toml` |
| `egress/agent-egress.conf` | The agent's outbound allowlist drop-in, ready for when a local proxy is approved |

## Service users and folders

Four system users, no login shell, all in group `goldpaper` (PHASE1 Install: collector, writer, claude, sender; the
`claude` role is called `goldpaper-agent` here, and every name is prefixed so it can't clash with a user you have):

| User | Runs | Writes (everything else is read-only to it) | Secret it loads |
| --- | --- | --- | --- |
| `goldpaper-collector` | price and news collectors, the checks engine, article pruning | `raw/`, `articles/` | none |
| `goldpaper-writer` | the single store writer, backups, the daily chain check, migrations | `store/`, `backups/` | `backup_age_recipient` (backup only) |
| `goldpaper-agent` | the daily predictor run and its retry | `packs/`, `runs/`, `agent/`, the outbox queue | `claude_oauth_token` |
| `goldpaper-sender` | the sender, health and heartbeat, the weekly summary, failure alerts | `outbox/` | `healthchecks_ping_url`, `whatsapp_token` |

Folders under `/var/lib/goldpaper` (created by the installer; `2xxx` = new files keep the group):

| Folder | Owner | Mode | Notes |
| --- | --- | --- | --- |
| `store/` | writer | 2750 | the live store; only the writer writes it; everyone else reads |
| `backups/` | writer | 2750 | `<UTC stamp>.tar.gz.age` hourly, `latest.tar.gz.age` (a hard link), the newest 48 kept |
| `raw/`, `articles/` | collector | 2750 | article text is kept 90 days and never backed up (Q6) |
| `packs/`, `runs/` | agent | 2750 | prompt packs by hash, one archive folder per run (kept forever) |
| `agent/` | agent | 0700 | a fresh Claude Code settings folder per run, wiped after archiving |
| `outbox/queue`, `tmp`, `alerts`, `keys` | root | 2770 | any producer queues a message here |
| `outbox/sent`, `attempts` | sender | 2750 | only the sender moves messages out of the queue |
| `locks/` | root | 3770 | one lock file per job; sticky, so no one removes another job's lock |

The writer's socket is `/run/goldpaper/writer.sock` (made by the writer unit; it accepts only the four users' uids).
The code is in `/opt/goldpaper/releases/<tag>` (root-owned, read-only), and `/opt/goldpaper/current` points at the
running one. The admin config is `/etc/goldpaper/config.toml` (root:goldpaper 0640) and secrets are in
`/etc/goldpaper/credentials/` (root 0700, each file 0600).

## Jobs and schedules (Karachi time; every stored time is UTC)

| Unit | User | When | Command |
| --- | --- | --- | --- |
| `goldpaper-writer.service` | writer | always (restarts on failure) | `writer serve` |
| `goldpaper-collect-live-gold-rate` | collector | every 15 min Mon–Sat 10:00–22:00, hourly otherwise, plus 17:55 | `collect live-gold-rate`, then `resolve` on success |
| `goldpaper-collect-sarafa` | collector | same as above | `collect sarafa` |
| `goldpaper-collect-gold-api` | collector | every 60 s | `collect gold-api` |
| `goldpaper-news@src_brecorder`, `@src_app`, `@src_fed` | collector | every 15 min | `collect source <id>` (each feed in turn, then the association-rate reader for Business Recorder and APP) |
| `goldpaper-news-gdelt.timer` → `goldpaper-news@src_gdelt` | collector | hourly at :20 | `collect source src_gdelt` (six searches, one request per 5 s) |
| `goldpaper-resolve` | collector | after every TT-bar reading, plus 21:20 nightly | `resolve` |
| `goldpaper-verify-chain` | writer | 17:30 daily | `verify-chain` (a failure pauses new calls) |
| `goldpaper-run-daily` | agent | 18:00 Mon–Sat (holidays skipped by the runner) | `run daily` |
| `goldpaper-run-retry` | agent | 18:40, 19:20, 20:00, 20:40 Mon–Sat | `run retry` (the runner decides; nothing after 21:00) |
| `goldpaper-weekly` | sender | Sunday 19:00 | `weekly` |
| `goldpaper-health` | sender | every 15 min | `health` (checks, alerts, heartbeat ping) |
| `goldpaper-backup` | writer | hourly at :07 | `backup` |
| `goldpaper-prune-articles` | collector | 03:30 daily | `prune-articles` |
| `goldpaper-notify.path` + `.timer` | sender | when a message is queued, and every 5 min | `notify retry` |
| `goldpaper-alert@<unit>` | sender | when any unit fails (`OnFailure=`) | `notify unit-failed <unit>` |

Each job takes its own lock (`goldpaper.ops.locks`): a start that overlaps a running copy exits 3 ("skipped"), which
the units treat as success. Exit codes: 0 ok, 1 failed (an alert goes out), 2 not built or not configured, 3 skipped.
`Persistent=true` is set only on idempotent jobs (backup, chain check, resolve catch-up, pruning); the daily run is
never caught up after downtime, so nothing is backdated.

## Install

1. On the VPS: `sudo apt install python3.12 python3.12-venv git age` (age is the OS package; it is never vendored).
2. Clone the private repo with the read-only deploy key and check out the tag you reviewed: `git checkout p1.0`.
3. `sudo deploy/install.sh --check`, then `sudo deploy/install.sh`. It:
   - refuses unless HEAD is exactly a tag with no local changes;
   - creates the users, group and folders above;
   - unpacks the tag (`git archive`, so only committed files) into `/opt/goldpaper/releases/<tag>`, stamps the tag in
     `goldpaper.RELEASE_TAG`, builds the venv from `requirements.lock` with `--require-hashes`;
   - runs the whole test suite and `tests/contract/check_contracts.py` as `nobody` in a throwaway venv built from
     `requirements-dev.lock`, and `systemd-analyze verify` on the units; any failure stops it and removes the half-made
     release;
   - makes the release root-owned and read-only, installs the units, migrates the store forward, starts the writer,
     checks the chain, enables and starts the timers.
4. Enter the secrets: `sudo deploy/set-secret.sh claude_oauth_token` (from `claude setup-token` on your own device),
   `healthchecks_ping_url`, `backup_age_recipient` (the age **public** key; keep the private key off the VPS).
5. Set `[agent] model` in `/etc/goldpaper/config.toml`, and record the token's expiry:
   `sudo goldpaper token expires-on YYYY-MM-DD` (alerts come 30, 14, 7 and 1 days before).
6. Check: `sudo goldpaper health --no-alerts`, `systemctl list-timers 'goldpaper-*'`, `sudo goldpaper notify test`.

## Update procedure

Same command, from a checkout of the new reviewed tag: `sudo deploy/install.sh`. On an existing install it:

1. refuses while a predictor run is in progress (update after 21:00 PKT to be safe);
2. builds and tests the new release beside the running one (nothing running is touched yet);
3. stops the timers (`systemctl stop goldpaper.target`) and waits up to 5 minutes for running jobs;
4. takes a backup and verifies the record chain with the **old** release; either failing stops the update and
   restarts the old timers;
5. installs the new units, switches `/opt/goldpaper/current` atomically, migrates the store **forward only**
   (`init-db` as the writer user), restarts the writer and verifies the chain again;
6. enables and starts the timers, keeps the newest 3 releases.

### When an update stops

Before the switch (steps 1–4) nothing changed: the old release keeps running. After the switch (step 5) the timers stay
stopped and the installer says why. Read `journalctl -u goldpaper-writer -u goldpaper-verify-chain`. A migration
is never undone in place: if the new release can't run, restore the backup taken in step 4 with the old release
(`/opt/goldpaper/releases/<old tag>`) and point `current` back at it, or fix forward with a new tag.

## Secrets

`sudo deploy/set-secret.sh NAME` writes `/etc/goldpaper/credentials/NAME` (0600 root). Each unit loads only its own
with `LoadCredential=`, and the code reads it with `goldpaper.config.read_secret`. Empty placeholder files are created
for the ones not entered yet (an empty file means "not set"). No secret goes in the repo, the config file, a command
line, a URL that is logged, or a backup.

## Messages (WhatsApp replaces Telegram)

Every producer (the runner, health, the weekly job, failure alerts) writes each message as a file in
`/var/lib/goldpaper/outbox/queue`. The sender service (`goldpaper-notify`, user `goldpaper-sender`) is the only part
that may deliver them, and the only one that will hold the WhatsApp token.

Only a private 1:1 chat to your own number meets PHASE1 (the notifier "posts only to you") and the accepted Q4
default (pakgold's numbers are "shown only to you": its footer forbids copying or republishing). A WhatsApp Channel can
be followed by anyone, and the daily message carries pakgold-derived TT-bar prices, so the notifier refuses a channel
or group recipient (`goldpaper.output.notifier.check_recipient`). If a channel is ever chosen, it must carry no
pakgold-derived prices or other restricted figures.

Until you choose the WhatsApp sender (a second account sending to your main number), the admin config
says `adapter = "outbox"`: nothing leaves the VPS, and you read the messages with `sudo goldpaper notify list`. When
the WhatsApp adapter is built: `sudo deploy/set-secret.sh whatsapp_token`, set `[notifier] adapter = "whatsapp_cloud"`
and `to = ...`, and allow the sender's outbound traffic to `graph.facebook.com` only. Messages are plain text, links
and instructions inside quoted text are removed, and each stays under WhatsApp's 4,096-character limit.

## Health and heartbeat

`goldpaper-health` (every 15 min) checks: TT-bar age in counter hours (35 min), world spot age while its market is
open (5 min; otherwise the last close), news feeds (late after 4 polling intervals), disk free (15%), clock offset
(2 s), newest backup (90 min), the daily chain check (26 h), the Claude token's expiry (30/14/7/1 days), the writer's
socket, stuck messages, a run left 'started' (session timeout + 10 min) and, on the VPS, the agent's egress
drop-in. A failing check sends one alert, and one all-clear when it passes again. It also delivers the alerts other
parts record (a source paused by robots.txt, a robots.txt that can't be read 3 times in a row, clock skew seen by a
collector, a re-based association rate). Then it pings healthchecks.io (`/fail` when any check fails); if the pings stop, healthchecks.io tells you by
its own route, so a broken sender can't hide a broken VPS.

## When runs stop, a source pauses, or the writer is down

- **Runs stopped.** A login, billing, unknown or startup-check error stops all runs and alerts you (PHASE1 Session
  runner). After fixing the cause (for example a new token from `claude setup-token`), check with
  `sudo goldpaper budget show`, then clear it with `sudo goldpaper budget clear-stop --note "new token"`.
  The admin wrapper runs `token`, `source`, `budget` and `verify-chain` as `goldpaper-writer`: the writer lets each
  service user write only its own kind of rows (collectors: prices, news, fetch logs and their pauses; the agent: its
  run, its records and the budget; the sender: alert rows), so only that user may clear a stop or resume a source.
- **Run left 'started'.** If the runner dies mid-run (out of memory, the 3h30 timeout, a reboot), the `stuck_runs`
  health check says so after 30 minutes, and the next start (the 18:40 retry slot) closes it: 'decided' if its call
  was stored (the daily message goes out then), else 'failed', and the retry rule applies. A stored call is never
  followed by a second session the same day.
- **Source paused.** robots.txt said no, or the site answered 401 or 403. Read the alert, check the site's terms, then
  run `sudo goldpaper source resume SOURCE_ID`. robots.txt is still checked before every fetch.
- **Writer down.** Every job reads the store read-only. That works only while `goldpaper-writer` runs, because the
  writer keeps SQLite's `-wal` and `-shm` files. Every unit that reads the store starts after the writer, and health
  alerts when its socket is gone.

## Backups and the restore test

Hourly, `goldpaper-backup` copies the store with SQLite's online backup API, adds `raw/`, `packs/` and `runs/` (never
`articles/`) and a manifest of SHA-256 hashes, and encrypts it with `age` to your public key. The plain archive only
ever exists in a private temp folder that is removed at the end, and a missing key stops the backup.

The off-site copy (PHASE1, Q16, DESIGN §8) lives in your separate private backup repo, not here:
- every 3 hours its GitHub job joins your tailnet and runs `ssh` with a key that the VPS's `authorized_keys` pins to
  `restrict,command="cat /var/lib/goldpaper/backups/latest.tar.gz.age"` (for a user that can read that file, e.g. a
  dedicated `goldpaper-backup-pull` in group `goldpaper`), then stores it as a release; the VPS holds no GitHub
  credential and opens no public port;
- daily, a job runs `deploy/restore-test.sh <newest backup> <private key file>` from a checkout of the same tag: it
  decrypts, runs the integrity check, checks the manifest, re-verifies the record chain, counts rows and reports the
  newest price time; exit 1 on any failure.

## Egress

- **Agent** (PHASE1 Guardrails): the predictor's service must reach only Anthropic's API host. That needs a local
  filtering proxy (a new package, so it needs your approval first). `egress/agent-egress.conf` is the drop-in that then
  locks the run units to localhost (`IPAddressDeny=any`, `IPAddressAllow=localhost`) and points Claude Code at the
  proxy; the runner already passes only the proxy settings through and turns off telemetry, error reports and other
  non-essential traffic. Until then the agent can reach the internet, and the only things that keep it in are the
  tool allowlist and the deny-by-default hook. **This is a go-live blocker:** `install.sh` leaves the daily and retry
  run timers OFF while the drop-in is missing for either run unit (pass `--allow-open-egress` only for a first run you
  watch; it then warns loudly), and the `agent_egress` health check fails on the VPS until it is installed. Claude
  Code's tool search is switched off (`ENABLE_TOOL_SEARCH=false`), so the gold tools are sent to the model up front.
- **Collectors** fetch only `feeds.json` endpoints of active sources, after robots.txt (code-enforced).
- **Writer, backup, chain check, checks engine, alerts**: `PrivateNetwork=yes` and `IPAddressDeny=any`; Unix sockets
  only.
- **Sender and health**: healthchecks.io now; the WhatsApp API host later.

## Hardening (every service)

`NoNewPrivileges`, `ProtectSystem=strict` with a minimal `ReadWritePaths=` (the folders in the table above and the
lock folder), `ProtectHome`, `PrivateTmp`, `PrivateDevices`, `ProtectKernel*`, `ProtectControlGroups`,
`ProtectClock`, `ProtectHostname`, `ProtectProc=invisible`, `RestrictNamespaces`, `RestrictRealtime`,
`RestrictSUIDSGID`, `LockPersonality`, `RemoveIPC`, no capabilities, `SystemCallFilter=@system-service`,
`RestrictAddressFamilies=` (Unix sockets only where no network is needed), `UMask=0027`, and
`MemoryDenyWriteExecute` everywhere except the agent (Claude Code's JavaScript engine needs it off). One-shot jobs have
a maximum run time (`TimeoutStartSec=`), and the run units kill the whole process group, Claude Code included.
