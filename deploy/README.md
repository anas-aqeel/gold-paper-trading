# deploy

Runs goldpaper on an Ubuntu 22.04 or 24.04 VPS with systemd. Nothing here holds a secret, an email address or a model name.

## Install and update
1. `sudo apt install python3.12 python3.12-venv git age`; clone with a read-only deploy key; check out the reviewed tag.
2. `sudo deploy/install.sh --check`, then `sudo deploy/install.sh`: users, folders, the tag read-only under
   `/opt/goldpaper`, all tests, then the timers. It asks for the two email addresses. Any failure, Ctrl-C or dropped
   SSH connection stops it and removes the half-built release. An update is the same command on a new tag: it backs
   up, verifies the chain, switches, migrates forward and restarts; a failure before the switch keeps the old release.
3. `sudo /opt/goldpaper/current/deploy/set-secret.sh NAME` for `claude_oauth_token`, `gmail_app_password` (turns email
   on; 2-Step Verification, then https://myaccount.google.com/apppasswords), `healthchecks_ping_url`,
   `backup_age_recipient` (the age public key; the private key stays off the VPS), optionally `gold_api_key`.
   `--addresses` re-asks the addresses.
4. Set `[agent] model` (and `[agent.critic]`, `[budget.weekly]`) in `/etc/goldpaper/config.toml`;
   `sudo goldpaper token expires-on YYYY-MM-DD`; once, `sudo systemctl start goldpaper-backfill` (price history;
   world gold and silver history need `gold_api_key`, and it says when they are skipped),
   and `sudo goldpaper backfill app-gold` (the sarafa association's daily gold rate from APP's archive; a re-run adds
   only new days, and a 401, 403 or 429 stops it: it reports, never retries).
5. Check: `sudo goldpaper health --no-alerts`, `systemctl list-timers 'goldpaper-*'`, `sudo goldpaper notify-test`.

## Units (`systemd/`)
Every service shares `goldpaper-.service.d/hardening.conf` (sandbox, group, admin config) and adds its own user
(root only for `goldpaper-control`, which calls systemctl), writable folders and network. `goldpaper-run@daily` (the cycle: predictor, critic, decision; timeout its 70-minute cap
plus 10) first starts `goldpaper-collect` (prices and news as the collector user, then prunes article text older than
90 days) and waits for it. Schedule (PKT): runs Mon–Sat 12:00 and 18:00, a failed run retried once 30 min later
(`Restart=`), an encrypted backup after each run (`OnSuccess=`); chain check 11:30; health every 15 min.
`goldpaper-backfill` runs only when you start it.

## Dashboard
`goldpaper-dashboard` serves the owner's dashboard on the tailnet only (its own user, the store read-only, no internet;
caddy keeps 80 and 443). To open it:
1. Install Tailscale on the VPS and sign in (`sudo tailscale up`); `tailscale ip -4` gives its address.
2. Set `[dashboard] bind = "<that address>:8787"` and `url = "http://<that address>:8787/"` in
   `/etc/goldpaper/config.toml`, then `sudo systemctl restart goldpaper-dashboard`.
3. On your phone, install the Tailscale app, sign in with the same account and keep it on; open the url in the
   browser (add it to the home screen). Nothing is reachable from outside the tailnet.
4. Once it works for you, set `[notifier] style = "short"`: each email is then one line and the link.

Its buttons only drop a request in `/var/lib/goldpaper/control/spool`; `goldpaper-control.path` starts root's
`goldpaper control apply`, which checks it against a fixed list (run now, pause, resume, skip the next run, run
times), carries it out, records it and emails you one line. New run times start the next day; they are kept in
`/var/lib/goldpaper/control/schedule.json` and the run timer's drop-in follows them.

## Messages
Producers queue in `/var/lib/goldpaper/outbox/queue`; only `goldpaper-notify` sends: plain-text email from the AI's
Gmail account to your one address over `smtp.gmail.com:465`. A temporary failure is retried with a pause of up to
60 min. A refusal (a wrong or revoked app password: changing the account's Google password revokes it) holds delivery
and health alerts you; fix it, then `sudo goldpaper notify-test`. One refused message: `sudo goldpaper notify skip NAME`.

## Egress
- Agent: public internet only (Anthropic, web search and fetch), never local or private ranges
  (`IPAddressDeny=` in `goldpaper-run@.service`).
- Collectors: the registry's sources; sender: `smtp.gmail.com:465`; health: healthchecks.io; dashboard: the tailnet
  only; writer, backup, control and alerts: no network.

## Commands
`sudo goldpaper notify list | notify-test | verify-chain | budget show | budget clear-stop --note "..." |
source resume SOURCE_ID | period start LABEL [--cash N] | period add-cash CURRENT_LABEL --cash N |
gate-report` (Gate G's conditions by email). Backups are
restored daily by your private backup repo with `restore-test.sh`. It pulls `backups/latest.tar.gz.age` after the
runs (about 14:30 and 20:30 PKT Mon–Sat) as its own SSH user (here `backup-pull`), never root or a member of group
goldpaper (that group reads the admin config and can block runs); give it the backups only (package `acl`):
```sh
sudo setfacl -m u:backup-pull:x /var/lib/goldpaper
sudo setfacl -m u:backup-pull:rx -d -m u:backup-pull:r /var/lib/goldpaper/backups
```
