# deploy

Runs goldpaper on an Ubuntu 24.04 VPS with systemd. Nothing here holds a secret, an email address or a model name.

## Install and update
1. `sudo apt install python3.12 python3.12-venv git age`; clone with a read-only deploy key; check out the reviewed tag.
2. `sudo deploy/install.sh --check`, then `sudo deploy/install.sh`: users, folders, the tag read-only under
   `/opt/goldpaper`, all tests, then the timers. It asks for the two email addresses. Any failure, Ctrl-C or dropped
   SSH connection stops it and removes the half-built release. An update is the same command on a new tag: it backs
   up, verifies the chain, switches, migrates forward and restarts; a failure before the switch keeps the old release.
3. `sudo /opt/goldpaper/current/deploy/set-secret.sh NAME` for `claude_oauth_token`, `gmail_app_password` (turns email
   on; 2-Step Verification, then https://myaccount.google.com/apppasswords), `healthchecks_ping_url`,
   `backup_age_recipient` (the age public key; the private key stays off the VPS). `--addresses` re-asks the addresses.
4. Set `[agent] model` in `/etc/goldpaper/config.toml`; `sudo goldpaper token expires-on YYYY-MM-DD`.
5. Check: `sudo goldpaper health --no-alerts`, `systemctl list-timers 'goldpaper-*'`, `sudo goldpaper notify-test`.

## Units (`systemd/`)
Every service shares `goldpaper-.service.d/hardening.conf` (sandbox, group, admin config) and adds its own user,
writable folders and network. Templates: `goldpaper-prices@{live-gold-rate,sarafa}`, `goldpaper-news@SOURCE` (then
prunes article text older than 90 days) and `goldpaper-run@{daily,retry}`. Schedule (PKT): prices every 15 min
Mon–Sat 10:00–22:00 and hourly otherwise, plus 17:55; world spot every 60 s at :30; news every 15 min, GDELT hourly;
chain check 17:30; the run 18:00 Mon–Sat with retries until 21:00; resolve after each price reading and at 21:20;
health every 15 min; backup hourly; weekly summary Sunday 19:00.

## Messages
Producers queue in `/var/lib/goldpaper/outbox/queue`; only `goldpaper-notify` sends: plain-text email from the AI's
Gmail account to your one address over `smtp.gmail.com:465`. A temporary failure is retried with a pause of up to
60 min. A refusal (a wrong or revoked app password: changing the account's Google password revokes it) holds delivery
and health alerts you; fix it, then `sudo goldpaper notify-test`. One refused message: `sudo goldpaper notify skip NAME`.

## Egress
- Agent: only Anthropic, through a local filtering proxy (pending your approval). Until `agent-egress.conf` is
  installed as `/etc/systemd/system/goldpaper-run@.service.d/egress.conf` the run timers stay off (this blocks
  go-live); once it is, turn them on:
  ```sh
  sudo systemctl daemon-reload && sudo systemctl enable --now goldpaper-run-daily.timer goldpaper-run-retry.timer
  ```
- Collectors: the registry's sources; robots.txt is not checked during private paper testing; permission is sought
  before going public. Sender: `smtp.gmail.com:465`; health: healthchecks.io; writer, backup, resolve, weekly and
  alerts: no network.

## Commands
`sudo goldpaper notify list | notify-test | scoreboard | verify-chain | budget show | budget clear-stop --note "..." |
source resume SOURCE_ID`. Backups are restored daily by your private backup repo with `restore-test.sh`. It pulls
`backups/latest.tar.gz.age` as its own SSH user (here `backup-pull`), never root or a member of group goldpaper (that
group reads the admin config and can block runs); give it the backups only (package `acl`):
```sh
sudo setfacl -m u:backup-pull:x /var/lib/goldpaper
sudo setfacl -m u:backup-pull:rx -d -m u:backup-pull:r /var/lib/goldpaper/backups
```
