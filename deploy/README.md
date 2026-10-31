# deploy

Runs goldpaper on an Ubuntu 24.04 VPS with systemd. Nothing in this folder holds a secret, an email address or a model name.

## Install

1. `sudo apt install python3.12 python3.12-venv git age`
2. Clone the repo with a read-only deploy key and check out the tag you reviewed.
3. `sudo deploy/install.sh --check`, then `sudo deploy/install.sh`.
   - It creates the users and folders, installs the tag read-only under `/opt/goldpaper`, runs all tests and starts the timers.
   - It asks for the email sender and recipient addresses.
   - Any failure, Ctrl-C or dropped SSH connection stops it and removes the half-built release.
4. Enter each secret with `sudo /opt/goldpaper/current/deploy/set-secret.sh NAME`:
   - `claude_oauth_token`: from `claude setup-token` on your own device
   - `gmail_app_password`: the AI's Gmail app password; this turns email on
   - `healthchecks_ping_url`
   - `backup_age_recipient`: the age public key; keep the private key off the VPS
5. Set `[agent] model` in `/etc/goldpaper/config.toml`, then `sudo goldpaper token expires-on YYYY-MM-DD`.
6. Check: `sudo goldpaper health --no-alerts`, `systemctl list-timers 'goldpaper-*'`, `sudo goldpaper notify-test`.

The daily run timers stay off until the agent egress drop-in is installed (see Egress).

## Update

Check out the new tag and run `sudo deploy/install.sh`. It builds and tests the new release beside the running one, stops the timers, backs up, verifies the record chain, switches, migrates forward and restarts. A failure before the switch leaves the old release running.

## Schedule (PKT)

| Job | When |
| --- | --- |
| Price collectors | Every 15 min Mon–Sat 10:00–22:00, hourly otherwise; world spot every 60 s |
| News | Every 15 min; GDELT hourly |
| Daily run | 18:00 Mon–Sat; retries until 21:00 |
| Settle calls | After each TT-bar reading |
| Health | Every 15 min |
| Backup | Hourly |
| Weekly summary | Sunday 19:00 |

## Commands

- `sudo goldpaper notify list`: messages waiting to be sent
- `sudo goldpaper notify-test`: send a test email
- `sudo goldpaper scoreboard`
- `sudo goldpaper verify-chain`
- `sudo goldpaper budget show`, then `budget clear-stop --note "..."` after a login or billing stop
- `sudo goldpaper source resume SOURCE_ID` after checking a paused source's terms

## Messages

Every message is queued in `/var/lib/goldpaper/outbox/queue`. Only the sender service sends them: plain-text email from the AI's Gmail account to one address, via `smtp.gmail.com:465`. Both addresses live only in `/etc/goldpaper/config.toml`.

- **App password:** 2-Step Verification on, then https://myaccount.google.com/apppasswords, then `sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password`.
- **Temporary failure:** the message stays queued and is retried, waiting up to 60 min.
- **Permanent refusal** (wrong or revoked app password): delivery goes on hold and health alerts you. Changing the AI account's Google password revokes its app passwords. Fix it, then run `sudo goldpaper notify-test`.
- **One message refused:** `sudo goldpaper notify skip NAME`.
- **Email turned off** (`adapter = "outbox"`): any hold is lifted; messages wait in the outbox.

## Health and heartbeat

Every 15 min, health checks:
- price and news age;
- disk, clock and backup age;
- the record chain;
- the Claude token's expiry;
- the writer;
- message delivery.

A failure sends one alert, and one when it clears. It then pings healthchecks.io, which alerts you if the pings stop.

## Egress

- **Agent:** must reach only Anthropic. That needs a local filtering proxy, which is pending your approval; `egress/agent-egress.conf` then locks the run units to it. This blocks go-live.
- **Collectors:** only the sources listed in the registry, after robots.txt.
- **Sender:** `smtp.gmail.com:465` only (fixed in code).
- **Health:** healthchecks.io only.
- **Writer, backup and checks:** no network.

## Hardening

- **Users:** one Linux user per role (collector, writer, agent, sender). Only the writer writes the store, and each service loads only its own secret.
- **Code:** `/opt/goldpaper`, read-only.
- **Data:** `/var/lib/goldpaper`.
- **Secrets:** `/etc/goldpaper/credentials`, root 0600.
- **Services:** systemd sandboxing on every service.
- **Backups:** hourly, age-encrypted. Your private backup repo pulls them and runs `restore-test.sh` daily.
