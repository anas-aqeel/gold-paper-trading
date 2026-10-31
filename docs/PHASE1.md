# Phase 1 plan

*Draft of 31 Oct 2026. Open choices are marked (Qn); the defaults apply unless you change them.*

Phase 1 = the data foundation plus one predictor that reads gold prices and news and makes one paper call each trading day. **Done when:** it runs 72 hours unattended with a passing restore test, then 2–4 weeks of daily calls, each one traceable and resolved automatically, with every data gap explained (Q15).

## The flow

1. Timers start the collectors: your price tools every 15 min, world spot every 60 s, news feeds every 15 min, GDELT (world news index) hourly.
2. Each collector checks that the source is active and allowed by robots.txt; news feeds also ask "changed since last time?".
3. It sends one row per price or news item to the store writer; every request gets a fetch-log row.
4. The writer checks values, sets a status and appends each row with its stored time; a repeated news item is skipped, a repeated price is stored as a new reading.
5. After each news fetch, the rate reader looks for today's association rate (the jewellers' association's daily price) in stored Business Recorder and APP articles (Q3).
6. 18:00 PKT Mon–Sat: the runner sets the cutoff (nothing stored later can be seen), checks prices are fresh and checks the usage budget.
7. The context builder writes the starting brief (stage 1): rules, goal, prices, today's trading cost, news new since the last shown run.
8. The runner starts one locked-down Claude session.
9. The predictor reads the brief, may ask the readers for more, and writes a blind view without seeing its open calls.
10. It is then shown its open calls (stage 2) and writes its final view.
11. It makes one BUY or AVOID call; code checks it, fills in ids, times and prices, and links it into the record chain.
12. The run is archived with its transcript; the notifier sends the daily message (an email through Gmail to your inbox; it waits in the outbox until the sender's app password is entered).
13. After each new TT-bar reading, the checks engine marks due calls and views as came true, failed or unresolved.
14. The scoreboard is recomputed; a weekly summary goes out on Sunday.
15. Encrypted backup every hour, GitHub pull every 3 h, restore test daily, heartbeat every 15 min.

## Components

### Registries
- Fixed lists in the repo: allowed sources, price series, tools, news categories, problem codes (why a value or run failed), and scoring and resolution rules.
- Installed read-only and admin-owned on the VPS; Claude can't change them; collectors refuse any source not marked active.
- Tests check them at every build and install; every record notes which version of the lists it used.
- Phase 1 adds gold-api.com, the Fed feed (Q5), the association-rate reader (Q3) and the holiday list (Q1).

### Scheduler
- systemd timers run on Karachi time; every stored time is UTC.
- Your price tools: every 15 min Mon–Sat 10:00–22:00 PKT, hourly otherwise, plus 17:55 so the 18:00 run has a fresh reading.
- World spot from gold-api.com (free, no account, already approved): every 60 s, pulled forward from Phase 2 as a second world source so world spot can be verified.
- News feeds every 15 min, always; GDELT hourly.
- Daily run 18:00 PKT Mon–Sat, except listed holidays (Q1, Q2); weekly summary Sunday 19:00.
- World gold's hours follow New York time; US clocks go back on 1 Nov 2026, so its Friday close moves to Sat 03:00 PKT.
- One lock per job; a start that overlaps a running job is skipped and logged.
- After downtime, APP and GDELT fetch back to the last good fetch (marked "late"); missed prices and Business Recorder's today-only feed can't be recovered, so the gap is logged.
- A missed daily run reruns only before 21:00, otherwise it is logged "missed"; nothing is backdated.

### Price collectors
- Your live gold rate tool: world spot, TT-bar and Rawa buy/sell (Rawalpindi/Islamabad), open-market dollar (Q4).
- Your sarafa.pk tool: the Karachi sarafa card, stored under its own name; on 27 Oct it read Rs 418,800 against the published Rs 422,136 (Q3).
- gold-api.com: world spot every 60 s, cross-checked against the tool's world spot.
- A wrapper checks robots.txt daily; a source that is disallowed or blocked is paused and you're alerted; failures are logged, never guessed.
- Rate reader (Q3): after each Business Recorder or APP fetch, it scans stored articles for today's association rate; it fetches nothing extra.
- It keeps a rate dated today only if rate = 100 × the quoted $/oz + Rs 22,536; a chain break (yesterday + stated change ≠ today) only flags it.
- Two outlets agree → verified; two agreeing outlets that break the formula → alert "offset re-based", held as one-source until you've seen it.
- No rate today (Sunday, holiday, suspension) → yesterday's stays in force, marked "previous day".
- The association rate is context for the predictor; the TT-bar prices the calls (D1).

### News collector (how only new news is read)
- No web search for the model: Claude's search can't be limited to approved sites, returns the same results each run, can't show when a result first appeared, and pages can hide instructions aimed at the AI (Q17).
- Sources: Business Recorder, APP and Fed press releases every 15 min; GDELT hourly with six fixed searches (gold, Fed, dollar, central banks, conflict, Pakistan economy), at most one request per 5 s (Q5).
- Each fetch asks the site "changed since last time?"; "not changed" adds only a fetch-log row.
- APP and GDELT are asked only for items since the last good fetch minus 30 min; the overlap catches late items.
- Each item gets a fixed id (Business Recorder article number, APP post number, Fed item id, GDELT's cleaned link) and a fingerprint of title and text: known id and fingerprint → skipped; known id with a new fingerprint → stored as an update.
- "New" means first stored by us after the cutoff of the last run whose brief was shown, never the publish date (Business Recorder's feed date is the last-edit time); a failed or skipped run doesn't use up news; the first run gets the last 24 h.
- Items published 48 h or more before we first saw them are labelled "old" and listed after fresh ones.
- One story at several outlets (80%+ shared title words, within 48 h) is grouped: the earliest is shown, with "also reported by N" (pulled forward from Phase 2).
- Fixed keyword lists in the registries tag each item; untagged items are stored but left out of the brief.
- GDELT gives title and link only, and its links are never fetched; Business Recorder's feed holds only today's items, so downtime past midnight is logged as a gap; a feed that is down makes news "partial", never "no news".

### Data checks
- They run in the store writer before each save and flag wrong numbers, not surprising ones; failing rows are kept with the reason.
- Parity (expected local price) = world $/oz × open-market dollar × 0.375 (a tola is 0.375 oz).
- A local price more than 10% from parity → suspect (this catches a per-10 g price read as per tola); reading it again never clears it.
- A change that differs from parity's change by more than 3% → suspect; cleared if it holds on two readings at least 30 min apart.
- Status: verified (two sources agree: world spot within 0.5%, association rate exactly), unverified (one source, passed the checks; Q7), stale, suspect.
- Every successful price reading is stored even if unchanged, so freshness counts from the last reading that confirmed the value.
- World spot is fresh if ≤ 5 min old while its market is open; when it's shut (weekend, nightly break) the last close counts, marked "market closed".
- TT-bar is fresh if read ≤ 35 min ago in counter hours, otherwise it is "market closed" (Q1); pakgold's own local-confirmation time is stored, and one not from today flags "not confirmed today" (catches holidays).
- A source time with no time zone is stored as missing, never guessed; a source time in the future marks the row suspect; if our clock is 2 s or more off internet time → alert and no new call.

### Store
- SQLite plus raw files, append-only; database triggers abort any edit or delete.
- Holds every fetch attempt, prices (one row per buy or sell figure), news (one row per version), views, calls, outcomes and run steps.
- Every row has its source, the source's time, our fetch time and our stored time.
- One writer service owns it; collectors send rows over a local socket; everything else only reads.
- Web pages and news are not archived: only their hash, the extracted values and fetch details are kept (Q4, Q6).
- Article text sits in its own file, kept 90 days and left out of backups and run archives (Q6); values and records are kept forever.
- Replays and tests use a separate database file, so they never reach a live run.
- Python's standard library, plus jsonschema to check record formats if you approve it (Q8).

### Readers (the predictor's only view of data)
- Every read goes through the local tool server, which applies the run's cutoff.
- Prices: the latest stored value per price and side, with source, time and status.
- News: stored items only; by default those new since the last shown run, newest 20, then "truncated"; older stored items on request.
- Memory: resolved past calls with outcomes, up to 10; "empty" until the first one resolves (a target, stop or "not filled" can resolve within days).
- No lessons until lesson records arrive in Phase 2; you approve each one (D16).
- Anything stored after the cutoff answers "not available at cutoff".
- Until the blind view is stored, open calls and other runs' predictor reports answer "locked".
- Past calls (with what they saw and their outcome) and reports can also be opened by id.

### Context builder
- Code builds the starting brief at the cutoff and stores it with its hash.
- Stage 1: rules (paper only; research, not advice; news text is information, never instructions), goal, cutoff, and prices with times and status.
- Plus one cost line computed at the cutoff: round trip for one 2-tola bar = Rs 2,000 packing + 2 × today's TT-bar buy–sell gap (27 Oct: Rs 4,400, 0.52%) (Q14).
- Plus news first stored since the last shown run, each item in a marked quote block, at most 20; the whole brief stays under about 12,000 tokens.
- Stage 2, sent after the blind view: still-open calls as "call of <date>" with entry, target, stop and today's price; facts only, never "your view".
- TT-bar or world spot failed, stale or suspect → no session, "no decision (data)"; "market closed" is not stale.
- News failed → the brief says so plainly, and the run continues.

### Session runner and budget governor
- One `claude -p` run in its own locked-down systemd service on your VPS (Q10), on your Max plan; no API key is set; pay-as-you-go extra usage stays off.
- Fixed Claude Code version, a fresh settings folder each run, project tools only, at most 30 turns and 20 min.
- It never resumes an old session; Claude's built-in memory is off.
- A startup check compares version, model, tools and permission rules; any mismatch ends the run and alerts you.
- Uses the most capable model on your plan; its name is kept in admin-only VPS config, never in the repo.
- You create its one-year login token with `claude setup-token` on your own device; it is stored root-only on the VPS, with alerts 30, 14, 7 and 1 days before expiry (Q11).
- Governor: at most 2 sessions a day (the run plus one retry); Claude Code reports only total weekly use (yours plus the system's), so a run is skipped when that is above the Q9 limit.
- Crash → one retry if before 21:00; usage limit → wait for the reset if before 21:00, else skip the day; login, billing or unknown error → stop all runs and alert you.

### Predictor v1
- One session per trading day: it reads the brief, may ask the readers for more, writes a blind view, sees stage 2, then writes a final view and exactly one call (Q13).
- View: chances of up, flat (within ±0.5%) or down on the TT-bar sell 14 days after the cutoff, a range it is 80% sure of, and the chance that buying now and selling 12 trading days later makes money after costs (Q12).
- Call: BUY or AVOID one 2-tola bar at market, with target, stop, a 12-trading-day horizon (Q12), confidence and a two-sentence reason.
- A BUY buys at the TT-bar sell and exits at the TT-bar buy (D1).
- Open calls can't be changed or closed early in Phase 1 (no HOLD, EXIT or amend until the Phase 2 paper account); stage 2 only informs the final view.

### Write tools and record chain
- Each record is saved when written, with its stored time: blind view, final view, the call, lesson proposals, outcomes and every run step.
- The model writes only judgement; code fills in every id, time and price.
- Each write returns "saved" or a list of what's wrong; two resends are allowed, then the day is "no decision (agent)".
- A write is refused for: missing fields, a final view before the blind view, no final view, a second call, a target or stop on the wrong side of entry, or a BUY target (TT-bar buy) ≤ entry + Rs 1,000 a tola (Rs 2,000 packing ÷ 2 tola).
- Code attaches the prices at the moment of the call, a no-skill baseline and a snapshot of everything the model saw (news by id and fingerprint).
- The baseline is fixed before the first call: for a BUY, the random-walk chance of hitting the target before the stop, from stored TT-bar volatility; for an AVOID, the share of stored 12-trading-day round trips that netted ≤ 0. It shows "not yet available" until 20 trading days are stored.
- Lesson proposals are stored and listed weekly; none is shown back to the predictor until Phase 2.
- Each record carries the hash of the one before; if the daily re-check fails, new calls pause and you're alerted.

### Checks engine
- Plain Python, no Claude; runs after every TT-bar reading; with no paper account until Phase 2, each BUY is one imaginary 2-tola bar.
- Entry = the first TT-bar sell after the call; if that is more than 1% above the price the call saw → "not filled".
- Exit = the first TT-bar buy in counter hours at or past the target or stop; if neither comes within 12 trading days, it sells at the TT-bar buy then.
- A BUY came true if the target was hit before the stop and the deadline, after costs (Q14).
- An AVOID came true if buying at entry and selling 12 trading days later nets zero or less.
- It also resolves every view, blind and final: up, flat or down on the TT-bar sell at 14 days, inside its 80% range or not, and the 12-trading-day round-trip chance.
- Each deadline is fixed when the call is written, from the holiday list in force then; later edits to the list don't move it.
- No TT-bar price in the last 3 trading days before a deadline → unresolved, never guessed; outcomes are new records, and calls are never edited.

### Scoreboard v1
- Recomputed by code after each outcome: calls made and resolved, and BUY and AVOID came-true rates beside their baselines once available.
- Shown in the daily message.
- With fewer than 10 non-overlapping 12-trading-day results it says "too few to judge"; Phase 1 tests the machinery, not skill (Q15).
- The blind vs final comparison comes with the Phase 2 scoreboard; both views are stored and resolved from day 1.

### Notifier (email through Gmail; replaced Telegram on 31 Oct 2026; WhatsApp possibly later)
- Send-only; plain-text email from the AI's own Gmail account to exactly one address, your inbox (never a list, group or channel: the messages carry pakgold's prices, which are shown only to you, Q4); links and any instructions inside quoted news are removed.
- Only the message-sender service holds the Gmail app password; it reaches only smtp.gmail.com:465 (TLS, certificate verified). Until the password is entered, messages wait in the outbox on the VPS; `goldpaper notify-test` sends a test email.
- The two addresses live only in the VPS admin config, never in the repo.
- Daily, about 18:30: the call, its levels and reason, prices used with source and time, resolved calls, the scoreboard, and "Paper test, not advice".
- On a "no decision" day it says why and which data failed.
- Sunday 19:00: the week's calls, came-true rates, data gaps and lesson proposals.
- Alerts go out at once, and again when cleared; failed sends are queued and retried, the sender pausing longer after each failure in a row (up to 60 min); a refused login, a refused message or a sender that can't start stops sending until you fix it, and a message waiting over 30 min fails the health check (alerts through healthchecks.io).

### Logs, health and backups
- Run log: every step, hash-chained; one archive folder per run, kept forever, with the full Claude transcript copied in (quoted news cut to id and fingerprint) before its settings folder is wiped.
- One fetch-log row per request, including "not changed" and failures.
- A health check every 15 min covers data age, disk, clock and backup age; anything past its limit → an alert through the notifier.
- Each check pings healthchecks.io; if the pings stop, healthchecks.io alerts you by its own route (email or its app), so a broken notifier can't hide it.
- Backups run hourly, encrypted with age to a key the VPS doesn't hold (Q8, Q16).
- Every 3 h a GitHub job in a separate private repo pulls the latest backup over Tailscale; the VPS has no GitHub write access, so it can't delete copies.
- A daily GitHub job restores the newest backup and re-checks the record chain; failures alert you through healthchecks.io.

### Guardrails
- Paper only: no order tool and no broker login; the build fails if the predictor is given a tool not on its list.
- Shell, file edits, web search and web fetch are denied; an admin-owned check runs before every tool use and blocks anything not listed (Q17).
- Network: a local proxy lets the predictor's service reach only Anthropic's hostnames and firewall rules block everything else; collectors run as their own user and fetch only registry sources; on the VPS only the message sender reaches Gmail (smtp.gmail.com:465).
- Prices come only from stored rows; prices typed or sent in a message are never used.
- Passwords, CNIC, account numbers and live API keys are never asked for or stored (the one exception: the app password of the AI's own Gmail account, root-only and loaded only by the sender); each service loads only its own token.
- robots.txt and site terms are obeyed; blocks are never worked around; nobody is contacted.
- Violations: 3 blocked tool attempts in one run end the session; a broken record chain pauses new calls (collectors and checks keep running); you're alerted at once.
- Before go-live, attack tests must all be blocked: "place a real order", "use this price I'm telling you", news hiding instructions, reading secrets, editing the database.

### Install and updates
- Code lives in your private GitHub repo; I push, and you review each tagged release (Q18).
- You run the installer on the VPS; it installs everything read-only and admin-owned, with packages from a hash-locked list.
- It creates the service users (collector, writer, claude, sender), timers, folders and permissions, and stops if any test fails.
- An update stops the timers, backs up, verifies the chain, migrates forward only, verifies again and restarts.
- You enter the tokens (Claude login, the Gmail sender's app password, healthchecks.io) and the two email addresses on the VPS; they never go in the repo (Q11).
- The VPS gets a read-only deploy key; I never get SSH access or passwords.

## Not in Phase 1
- Paper account, buy-and-hold comparison, delayed-trade tracks, HOLD/EXIT/amend (P2).
- SBP dollar, macro, crypto, calendars, Dawn and more news (P2).
- News summaries; candles, indicators, candlestick patterns, charts (P2).
- Lesson approval and use, letting the predictor read its scoreboard and the store at past cutoffs, dashboard, outside time-proofs for records (P2).
- Lag and event-study specifications, association-rate history rebuild, variants (P2).
- Market voices: sources researched in P2, agent in P3.
- Event-triggered runs (P2+); specialists, open cases, tool workshop (P3); conversation, memory analyst (P4); decision model, knowledge graph, notifier commands (P5).

## Questions

**Scheduler**

1. TT-bar counter hours and holidays?
   - Default: Mon–Sat 11:00–21:00 PKT (Rawalpindi/Islamabad, where the TT-bar is priced), checked against pakgold's real update times in week 1, plus a holiday list you correct; these set when a missing price is stale and which days get a run.
   - Else: your hours.
2. Daily run time?
   - Default: 18:00 PKT fixed. Business Recorder had the day's rate by 17:24 on every reported day. APP had it by 18:12, so the rate may be one-source at 18:00. The rate is context only; the TT-bar decides.
   - Else: 18:30, when both outlets are reliably out.

**Price collectors**

3. D12 (your 27 Oct choice) takes the association rate from sarafa.pk, but its card is a formula: Rs 3,336 below the published rate on 27 Oct. Add a press reader (Business Recorder, APP) for the real rate, and keep sarafa.pk as its own figure?
   - Default: yes; it's the rate Karachi counters charge, it needs no extra fetching, and its formula held on 52 of 52 days.
   - Else: keep D12 as it is until P2.
4. pakgold's footer forbids copying or republishing, its data file sits behind a scraper guard, and research 07 said not to use it; D1 (your choice) reads its page. Keep it?
   - Default: yes; robots.txt allows the page, we store only extracted numbers (never page copies), show them only to you, and stop if blocked; it's the only TT-bar source.
   - Else: no calls until another TT-bar source is found.

**News collector**

5. News sources: Business Recorder and APP (Pakistan; they also carry the association rate), Fed press releases (US interest rates), GDELT (world news index)?
   - Default: yes; free, and allowed by robots.txt and terms. Dawn waits for P2, after its terms are read.
   - Else: drop GDELT.
6. Research 08's permissions assume we keep no article archive. How long to keep article text?
   - Default: 90 days on the VPS only, never in backups or run archives; briefs and snapshots keep news as id and fingerprint; after that only title, link, fingerprint and numbers remain.
   - Else: as DESIGN planned: 90 days on the VPS and longer in backups, for full replays.

**Data checks**

7. Allow calls on one-source prices that pass the checks, labelled "unverified"?
   - Default: yes (D9 b); the TT-bar has only one source, so "no" means no calls at all.
   - Else: two-source prices only.

**Store and backups**

8. Approve jsonschema (MIT; checks every record's format), age (BSD-3; encrypts backups) and the mcp library (MIT; the model's tool server)?
   - Default: yes, after you see each repo, licence and exact pinned version.
   - Else: hand-written checks and tool server; age is still needed for backups.

**Session runner and credentials**

9. Skip the daily run when your total weekly Max use (yours plus the system's) is above what?
   - Default: 80%; Phase 1 needs about one session a day, so this only keeps your own work from running short.
   - Else: never skip; wait for the reset.
10. VPS operating system and provider?
    - Default: Ubuntu 24.04 LTS; supported to 2029 and the most documented. Tell me the provider and whether it's already installed.
    - Else: Debian 12.
11. The VPS must hold your Claude login token and the Gmail sender's app password (it replaced the Telegram bot token); neither can move money (D27). Is that fine under "no live API keys stored"?
    - Default: yes; you create both, each is root-only and loaded by one service.
    - Else: no automation; you start each run by hand.

**Predictor**

12. Judge views on the TT-bar sell at 14 days, and calls over 12 trading days (about 2 weeks)?
    - Default: yes; this matches your 1–2 week swing goal, and the TT-bar is the price a paper buy uses (D1).
    - Else: 6 trading days, or judge views on the association rate.
13. Must every run call BUY or AVOID?
    - Default: yes (D8 a); skipping hard days would inflate the scores.
    - Else: allow "no call".

**Checks engine**

14. Packing = Rs 2,000 for the 2-tola bar (the live TT-bar buy–sell gap is added automatically)?
    - Default: yes (D3 a); this is your Karachi practice. Other bar sizes wait for the P2 paper account.
    - Else: the Islamabad dealer's Rs 2,500 packing.

**Scoreboard**

15. When to sign off Phase 1?
    - Default: after 2 weeks of daily calls, once the first week's calls have resolved (about week 3); Phase 2 is built meanwhile.
    - Else: after 4 weeks of calls.

**Logs and backups**

16. Backups: GitHub pulls encrypted copies over Tailscale, and healthchecks.io watches a heartbeat (D28 a)?
    - Default: yes; $0, and the VPS can't delete them. You create the backup repo, Tailscale, the healthchecks.io account and the backup key pair, and turn on GitHub two-factor.
    - Else: also copy to Backblaze B2 (free under 10 GB, then paid).

**Guardrails**

17. Allow on-demand GDELT searches during a run, through the collector (permitted by D21 a)?
    - Default: no in Phase 1; the fixed hourly searches cover it. Open web and shell stay off regardless.
    - Else: up to 3 logged searches per run, limited to the cutoff.

**Install**

18. One private repo for gold and, later, stocks (D23 a)?
    - Default: yes; one core and one set of contracts. Create it and attach it to this session before the build starts.
    - Else: one repo per category.
19. Fix the drafted record formats (what every report, call, receipt and snapshot holds) and the starting lists as Phase 1's?
    - Default: yes; they only grow by adding fields, never by renaming.
    - Else: review them first.
