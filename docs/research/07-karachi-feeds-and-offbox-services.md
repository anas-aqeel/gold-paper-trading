# Research 07: Karachi price feeds and off-box backup services

Researched 27 Oct 2026, 12:44–13:00 UTC (17:44–18:00 PKT), read-only, with no accounts made and no one contacted. Two reports from independent research agents are kept below as written. Their conclusions as adopted in PLAN:

**Karachi price**
- No permitted, machine-readable Karachi source of bar prices was found.
- The agent's suggestion to fill at the Islamabad dealer's 10-tola rate is **superseded by your first-hand information**: Karachi purchases are at the association rate about 99% of the time, with a stale-rate adjustment of up to Rs 5,000 per tola (PLAN 1.1, D1–D3).
- The Islamabad dealer stays as an optional reference only.
- **arygold.com is rejected.** It returns zeros even in business hours, and it prices ARY's digital "Book Gold" product, not physical bars.

**Association rate on 27 Oct (Rs 422,136, −1,300)**

| Source | Published (PKT) | Automated reading | Terms | Coverage |
| --- | --- | --- | --- | --- |
| Business Recorder RSS (`/feeds/markets`, `/feeds/latest-news`) | 16:01 | robots.txt allows `/feeds` | "solely for your own non-commercial use" | — |
| ARY News | 16:49 | robots.txt allows article pages and lists a news sitemap; **feeds disallowed** | — | — |
| APP RSS (`/tag/gold-prices/feed/`) | 17:36 | robots.txt allows all | Terms page unreadable | Not every day: 27, 22, 20, 12, 7, 6 and 5 Oct |

**Islamabad dealer versus the association rate:** within −0.4% to +0.9% on 6 days checked (not Karachi).

**Off-box services:** design (C) is adopted for D28:
- GitHub Actions *pulls* encrypted backups from the VPS into a separate private repo, as immutable releases;
- a daily restore check runs there;
- healthchecks.io (free, one account, Telegram alerts) and the Actions jobs watch each other.

Change from the agent's design: the runner connects through Tailscale (tailscale/github-action), so **the VPS needs no public SSH port**. B2 Object Lock remains an optional second copy.

---

## Report A: Karachi rate sources

## Bottom line
**I found no permitted, machine-readable Karachi source of bar sell/buy-back prices.** Every Karachi-specific page I found is either a plain HTML web page, blocked to automated access, or a formula-based aggregator. Recommendation: use **Gold Silver Studio's JSON (Islamabad)** as the fill proxy, labelled as "Islamabad proxy". Use the **association (APSGJA) rate from RSS** as a once-a-day sanity check. **Reject arygold.com.**

All fetches were on 27 Oct 2026. Files are in `/tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round5/karachi-fill/`.

## 1. arygold.com/gold_rates.php — VERIFIED
- **Fetches:** 12:44:14, 12:49:44 and 12:56:46 UTC (17:44, 17:49 and 17:56 PKT). Each returned HTTP 200 JSON, and all three bodies were byte-identical (md5 f9e1c247…).
- **Values:** Three regions are present: USD (regionID 3), Pakistan/PKR (1) and UAE/AED (2). Each has `success:true` but `askRate=bidRate=0`. All 21 `rate` fields are 0. That covers rateTypes Ounce, Gram, MilliGram, Tola and 10 Tola, plus MilliGram in buying/sellingDetails. The only non-zero fields are the transaction limits (PKR 100–100,000; AED 100–10,000).
- **Timestamps:** There is no timestamp field and no Last-Modified header, and the price did not move between fetches.
- **Homepage behaviour:** The page script uses only the "Gram" rate and multiplies it by 11.664 to get tola. The text "AED 452.33 | PKR 34825.84 … in Ounce" is hardcoded placeholder HTML, not a live price.
- **What the price is for:** a digital **"Book Gold"** app, not physical bars. The site describes KYC, a vault balance, and payment by Sahulat Wallet card (Pakistan) or PayPro (UAE). The T&C call it "a secure digital platform that enables users to book and sell gold". Limits are PKR 500 minimum and **PKR 100,000 per day maximum** (well under one tola). Nothing mentions bar delivery.
- **App listing:** The homepage store links point only to the generic Play Store and App Store home pages. I could not find an actual app listing (UNVERIFIED that the app exists).
- **Access rules:** robots.txt returns **404**. /terms-and-conditions/ and /privacy-policy/ are the same page and say nothing about automated use.
- **Verdict:** reject. It returns zeros in business hours and prices a digital product, not physical bars.

## 2. Gold Silver Studio, Islamabad — https://goldsilverstudio.pk/api/rates.json — VERIFIED
Fetched at 12:44:16, 12:52:40 and 12:56:54 UTC. `updatedAt`/`confirmedAt` was 16:03:49 PKT every time, so the data was about 1h53m old at 17:56 PKT.

Today's entries (PKR per tola, sell/buy-back):

| PKT | 10-tola ARY/Simba bar | Small bars | Raw gold |
|---|---|---|---|
| 12:45:17 | 419,000 / 417,000 | 420,000 / 418,000 | 415,500 / 412,500 |
| 14:12:15 | 420,500 / 418,000 | **419,500** / 417,000 (small bar below 10-tola: a bad tick) | 416,000 / 413,000 |
| 14:13:48 | 419,500 / 417,000 | 420,500 / 418,000 | 416,000 / 413,000 |
| 16:03:49 | **420,500 / 418,000** | 421,500 / 419,000 | 416,500 / 413,500 |

- **Update pattern:** The history holds 200 entries from 8 Aug to 27 Oct. Updates fall on 73 days, with a median of 3 per day (maximum 6). The first update is typically around 14:17 PKT and the last around 17:49 PKT. On 8 days there were no updates, 7 of them Sundays.
- **Spread:** The 10-tola bar spread ranges from 1,500 to 4,000, median 3,000.
- **Data quality:** There are typing errors in the small-bar fields, for example `bss` 4,560,000 on 15 Aug and `bsb` 458,000 on 20 Aug. The 10-tola fields were clean in every case I found.
- **Packing charges:** not in the JSON.
- **Access rules:** robots.txt has `Allow: /api/rates.json`. Its 45-URL sitemap contains no terms page. The shop is in F-7 Markaz, Islamabad, and its bar page says ARY and Simba 10-tola bars use the 10-tola rate with no packing charge.

## 3. Karachi candidates
| Source | Result |
|---|---|
| aryjewellers.com.pk | Store locator only; lists Karachi outlets including "ARY Gold Street – Lucky One Mall". No rates. robots allows all. VERIFIED |
| aryjewellers.com | "Under Construction / domain for sale". VERIFIED |
| arysahulatbazar.pk ("Book Gold" product) | Cloudflare "you have been blocked" (403), including robots.txt. Not pursued |
| Business Recorder /markets/karachi-bullion-rates, /markets/bullion-rate, /markets/pmex-rates, /live/gold-rates | Exist (linked from its footer) but return a 403 Cloudflare challenge. Content unknown. Not circumvented |
| gold.pk | robots.txt 403 (12:48:47). Blocked |
| hamariweb.com/finance/gold_rate/karachi | 403 Cloudflare challenge (robots itself allows it) |
| pmex.com.pk | 403 challenge on robots.txt. Also these are futures prices, not bar prices |
| abbasiandcompany.com (PMEX broker) | HTML shows one price, 426,500 for every city. Its per-ounce figure is inconsistent with its tola figure. Its internal /gold/live endpoint returns a 403 challenge. Does not qualify |
| goldstarjewellers.pk | 403 "checking your browser". A search snippet claims ARY 10-tola bar 420,500 and ARY Millat 422,500/419,500 at 4:28 PM (UNVERIFIED) |
| goldz.pk, goldpricelive.pk, todaygoldrate.pk | HTML aggregators driven by formulas, and they disagree. "Karachi" prices: 415,173 (marked updated 11:00 AM); bid 418,380.64 / ask 419,301.08; 419,000/420,000 (5:30 PM). todaygoldrate gives yesterday's APSGJA as 424,392, which contradicts the APSGJA's actual 423,436. Not dealer quotes |
| pakgold.net | Its Karachi page shows the *Rawalpindi–Islamabad* benchmark. Its live JSON (/v2/sarafa) is behind a "scraper guard" and disallowed for named bots. The footer says copying or republishing without permission is prohibited. `/llms-full.txt` (17:47 PKT) gives TT-bar buy 417,908 / sell 419,108. Not Karachi |
| ARY News RSS | robots.txt has `Disallow: /feed/`. Not permitted |
| Oraan (Karachi) | Instalment plans for ARY coins; no rates |
| Karachi Sarafa / All Sindh association | No website found (UNVERIFIED) |

## 4. Association rate (APSGJA) via RSS — VERIFIED
- **Business Recorder** (https://www.brecorder.com/feeds/markets and /feeds/latest-news, fetched 12:45:13 and 12:54:26 UTC):
  - Item "Gold prices in Pakistan fall by Rs1,300 per tola", pubDate **16:01:02 PKT**.
  - Text: "gold price per tola reached Rs422,136 after a decline of Rs1,300 … 10-gram gold was sold at Rs361,913 … according to rates shared by the All-Pakistan Gems and Jewellers Sarafa Association (APGJSA). On Monday … Rs423,436 … international rate … $3,996 per ounce."
  - robots.txt allows /feeds.
  - Terms (https://www.brecorder.com/term-of-use/, 12:56:06 UTC): "You may print and download portions of material … solely for your own non-commercial use" and "Any commercial use … strictly prohibited". Nothing specifically about automated access. My earlier guessed terms URLs and the disclaimer page returned 403 challenges.
- **APP** (main feed, /business/feed/ and /tag/gold-prices/feed/):
  - Item at **17:36:39 PKT**: "ISLAMABAD, Oct 27 (APP): … 24-karat gold per tola falling by Rs1,300 to Rs422,136, according to rates issued by the All Pakistan Sarafa Gems and Jewellers Association … 10 grams … Rs361,913."
  - The feed named in the task, **/tag/gold/feed/, did NOT include today's item** (its latest is 15 Oct). Use /tag/gold-prices/feed/ instead.
  - APP does not cover the rate every day (recent items: 27, 22, 20, 12, 7, 6 and 5 Oct).
  - robots.txt has `Allow: /`. Terms URLs redirect to the homepage. The site says "©2026 All Rights Reserved", and feed items end "…first appeared on Associated Press Of Pakistan".
- **Other feeds:** As of 12:50 UTC, the ProPakistani, Tribune and Dawn business feeds had no association item for today.

## 5. How close is the Islamabad dealer to the association rate? (computed from fetched data)
Comparing the APSGJA rate with Gold Silver Studio's last 10-tola sell price before each APP/BR publication:

| Date | APSGJA minus GSS 10-tola sell (PKR/tola) |
|---|---|
| 27 Oct | +1,636 |
| 22 Oct | +2,536 |
| 12 Oct | +3,936 |
| 6 Oct | +536 |
| 30 Sep | −864 |
| 29 Sep | −1,664 |

That is a range of **−0.4% to +0.9%**. Today, Gold Silver Studio's buy-back price was 4,136 below the association rate.

A rough check against import parity: $3,996–4,024/oz × PKR 277.43–280 (rates as quoted on pakgold) gives about **415.7k–422.5k per tola**. Both sources sit inside that band.

I have **no verified Karachi bar quote** to measure the Karachi–Islamabad gap. Claims that cities differ by "a few hundred rupees" come from aggregator sites and are UNVERIFIED.

## Recommendation
- **Primary fill source: GSS `bar.tenTola`.** Sell is the buy fill; buy-back is the sell fill. Store `updatedAt` with every fill.
  - Why: it is a real dealer quote for ARY/Simba 10-tola bars with bid and ask, published as JSON, and robots.txt explicitly allows it.
  - Risks:
    - It is Islamabad, not Karachi.
    - It is one small dealer, and it publishes no terms. Permission rests only on robots.txt.
    - Quotes go stale: about 3 updates a day, none on Sundays.
    - The history contains bad ticks.
    - The feed could disappear without notice.
  - Mitigations:
    - Accept only entries with kind=update or confirm.
    - Reject entries where sell < buy, where a price jumps more than 2% between ticks, or where the small-bar price is below the 10-tola price.
    - Refuse to fill on quotes older than a set age.
    - Add a Karachi-basis slippage of about 0.5% each way. This is an assumption, not a measurement.
- **Backup / daily guard: APSGJA from the Business Recorder markets RSS, with APP's /tag/gold-prices/feed/ as fallback.**
  - It is a single daily reference, not a bid/ask quote.
  - Use it to halt fills if Gold Silver Studio deviates from it by more than about 1.5%.
  - Do not use it as the fill price itself, since it sits about 0.4–0.9% above the dealer's sell price.
- **Do not use:** arygold JSON (zeros; digital product), pakgold (data protected; Islamabad), the aggregators, or any of the blocked sites.

---

## Report B: Off-box backups and dead-man's switch

## Off-box backups and dead-man's switch: research for a Karachi VPS (fetched Tue 27 Oct 2026, 12:44–12:50 UTC)

All research was read-only. I made no accounts and contacted no one. Raw copies of every page are in `/tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round5/backup-heartbeat/dl/` (53 files).

**Blocked and not worked around:**
- `backblaze.com/sign-up/cloud-storage` returned **HTTP 403**.
- The GitHub API repo-metadata call for healthchecks was refused by this session's proxy. I used the raw LICENSE file instead.
- All robots.txt files I checked allow these doc pages.

### 1. healthchecks.io (VERIFIED, 12:44–12:45 UTC)
- **Free plan** (https://healthchecks.io/pricing/): "Hobbyist $0 / month Monitor 20 jobs 100 log entries per job".
  - SMS, WhatsApp and phone credits come only with Business ($20) and Business Plus ($80).
  - "Please do not use multiple accounts to get around the limits of the Hobbyist plan."
- **An account is needed:** "Create Your Account Enter your email address. We will email you a magic log in link."
- **Telegram works** (https://healthchecks.io/integrations/telegram/): it can "post status updates directly to an appropriate Telegram user, group or channel" through HealthchecksBot after you send it `/start`. Neither page says Telegram is limited to paid plans, but that is my inference.
- **Ping URLs** (https://healthchecks.io/docs/): `https://hc-ping.com/<uuid>`, plus "/start, /fail or /<exitcode>". The docs say to "treat check UUIDs … as secrets."
- **Licence of the self-hostable version:**
  - The healthchecks/healthchecks LICENSE file is BSD 3-clause text, "Copyright (c) 2015, Pēteris Caune".
  - The self-hosting docs say it "is licensed under the BSD 3-clause license" and needs "Python 3.12+ Django 6.0 PostgreSQL or MySQL".

### 2. Object storage

**Backblaze B2 (VERIFIED, 12:44–12:45 UTC)**
- **Price** (https://www.backblaze.com/cloud-storage/pricing): "$6.95 / TB / mo", which works out to about $0.00695 per GB (my arithmetic).
- **Free allowance:** "First 10GB storage is always free."
- **Egress:** "Free 3x monthly egress … otherwise, overage is billed at $0.01 per GB."
- **API calls:** "Class A, B, and C API calls are free."
- **Object Lock** (docs/cloud-storage-object-lock):
  - "after you enable Object Lock on a bucket, you cannot disable this setting".
  - Retention can be 1 to 3,000 days.
  - Compliance-mode settings "cannot be removed by any user".
  - "There is no extra cost".
- **Keys that cannot delete:**
  - `writeFiles` and `deleteFiles` are separate capabilities (docs/cloud-storage-application-keys).
  - `b2_delete_file_version` says "The token must have the deleteFiles capability."
  - `b2_hide_file` only needs `writeFiles`. So a write-only key can hide files but cannot delete versions.
- **Lifecycle rules:** "if the file version … has Object Lock enabled, then the deletion does not occur."
- **Spending limits:** Caps & Alerts let you "limit the charges that occur per day."
- **UNVERIFIED:** that sign-up needs no credit card. I only have search snippets; the sign-up page returned 403.

**Cloudflare R2 (VERIFIED, 12:45–12:46 UTC)**
- **Price:** "$0.015 / GB-month".
- **Free tier:** 10 GB-month, 1M Class A operations and 10M Class B operations per month. Egress is free, and `DeleteObject` is a free operation.
- **Bucket locks:** they "prevent the deletion and overwriting of objects … for a specified period — or indefinitely". But anyone with admin rights can remove the rules: "To remove bucket lock rules via API, exclude them…"
- **Tokens:**
  - "Object Read & Write … read, write, and list objects". There is no separate delete permission.
  - So a token that can write can probably delete too. That is my inference and is UNVERIFIED.
- **Account:** R2 needs a "R2 subscription" checkout. That this requires a payment method is UNVERIFIED.

**AWS S3 (VERIFIED, 12:46 UTC)**
- In compliance mode an object "can't be overwritten or deleted by any user, including the root user".
- "Object Lock works only in buckets that have S3 Versioning enabled."
- I did not check S3 prices (UNVERIFIED).

### 3. GitHub (VERIFIED, 12:46–12:50 UTC, docs.github.com)

**Actions minutes**
- GitHub Free includes "500 MB" artifact storage and "2,000" minutes per month for private repos.
- "If your account does not have a valid payment method on file, usage is blocked once you use up your quota."
- "GitHub rounds the minutes … each job uses up to the nearest whole minute."

**Scheduled workflows**
- "The shortest interval … is once every 5 minutes."
- They "can be delayed … High load times include the start of every hour. If the load is sufficiently high enough, some queued jobs may be dropped."
- The 60-day shutoff applies only "In a public repository", so a private repo is not covered by that rule.
- Schedules accept an IANA `timezone` (for example Asia/Karachi).

**Size limits**
- Releases: "Up to 1000 release assets … Each file … under 2 GiB. There is no limit on the total size of a release, nor bandwidth usage."
- Repos: "ideally less than 1 GB, and less than 5 GB is strongly recommended". Single files are rejected above 100 MB.

**Terms**
- I searched the ToS, Acceptable Use Policies and Additional Product Terms for "backup", "file storage" and "CDN". **No clause forbids encrypted backups in a private repo or in release assets.**
- The relevant clauses are:
  - **AUP §9:** "If we determine your bandwidth usage to be significantly excessive … we reserve the right to suspend your Account, throttle your file hosting… delete repositories that we determine to be placing undue strain on our infrastructure."
  - **AUP §4:** "using our servers for any form of excessive automated bulk activity".
  - **Actions terms:** "don't use Actions as a content delivery network or as part of a serverless application, but a low benefit Action could be ok if it's also low burden".
  - **Actions terms:** "If using GitHub-hosted runners, any other activity unrelated to the production, testing, deployment, or publication of the software project associated with the repository".
- My reading (not legal advice): small, infrequent restore tests of the project's own data fit "testing/deployment". Large or general-purpose storage would be risky.

**Tokens and protection**
- Fine-grained tokens "can be further limited to only access specific repositories."
- Create release, delete release and delete asset all need "Contents" repository permissions (write). **So there is no token that can upload without also being able to delete.**
- The upload-asset section of the docs names no permission (UNVERIFIED, but it implies the same Contents write).
- Rulesets and protected branches on private repos need Pro or Team, not Free. So on Free, nothing stops a force-push.
- Immutable releases:
  - "Release assets cannot be modified or deleted", but "If you delete the immutable release, you can delete the tag". **The whole release can still be deleted.**
  - It "will only apply to future releases".
  - The page names no plan restriction.

**Telegram Bot API** (https://core.telegram.org/bots/api, VERIFIED): requests take the form `https://api.telegram.org/bot<token>/METHOD_NAME`, and `sendMessage` needs a `chat_id`.

### 4. Design options (data is small, under 1 GB assumed; minute counts are my estimates)

**(A) GitHub-only, VPS pushes**
- **Accounts and cost:** no new accounts, $0.
- **Credential on the VPS:** a fine-grained token with Contents write on the backup repo.
- **If the VPS is compromised:** the attacker can delete every release and force-push away the history. Free private repos have no rulesets, and immutable releases can still be deleted.
- **Alerts:** a scheduled Actions job sends a Telegram message, but scheduled jobs may be dropped.
- **Verdict:** it does **not** survive a compromised VPS.

**(B) healthchecks.io + B2 Object Lock (compliance mode, default retention such as 90 days) + GitHub Actions verifier**
- **Accounts and cost:** two new accounts (healthchecks with an email address, and Backblaze). $0 while under 10 GB.
- **Credential on the VPS:** a B2 key limited to one bucket with `listFiles, readFiles, writeFiles` only. It has no `deleteFiles`, `writeBuckets`, `writeFileRetentions` or `bypassGovernance`.
- **If the VPS is compromised:** the attacker can stop backups, upload junk (locked junk still costs money, so set Caps & Alerts) and hide files. They cannot delete locked versions.
- **Alerts:** HealthchecksBot sends Telegram alerts. A daily Actions job downloads, decrypts, restores and checks the backup, then messages your own bot.
- **Advantage:** it also survives losing the GitHub account.

**(C) Recommended: GitHub pull model + healthchecks.io (one new account, $0)**

How the pull works:
- A scheduled workflow in a **separate private backup repo** runs at odd minutes, for example `17 */3 * * *` with timezone Asia/Karachi.
- It SSHes into the VPS with a key stored as a repo secret.
- On the VPS, `authorized_keys` pins that key to one command: `restrict,command="cat /var/backups/latest.tar.zst.age"`. OpenSSH documents both: command= means "The command supplied by the user (if any) is ignored", and restrict means "disable port, agent and X11 forwarding … PTY".
- The workflow publishes the file as an **immutable release** using `GITHUB_TOKEN` (contents: write).

**The VPS holds no GitHub write credential.** A compromise can stop new backups or feed bad ones, and both get caught. It cannot touch the backups already stored.

Daily verify job:
- Download the latest asset and decrypt it with the age private key kept in secrets. The VPS only has the public recipient key.
- Run `sqlite3 PRAGMA integrity_check`, compare row counts, and check the age of the newest price row.
- On failure, `curl sendMessage` using the `TELEGRAM_BOT_TOKEN` and `CHAT_ID` secrets.

The two watchers watch each other through healthchecks checks:
- "vps-backup": the VPS pings after each backup.
- "vps-alive": VPS cron pings every 15 minutes.
- "gh-pull" and "gh-verify": the Actions jobs ping on success.
- If GitHub drops schedules or runs out of minutes, healthchecks alerts you on Telegram. If healthchecks fails, the Actions job still alerts.

Cost and limits:
- About 240 + 30–60 jobs, roughly 300 of the 2,000 free minutes a month (my estimate).

Trade-offs:
- The VPS must accept SSH from GitHub runners. There is no stable IP allowlist, so it has to be key-only.
- The GitHub account becomes the main point of failure. Use strong 2FA (not verified here).
- Keep it low-burden to stay inside the Actions terms.
- For provider diversity later, add (B)'s B2 Object Lock as a second copy. That is one more account, still $0.

**Recommendation:** use (C). It meets the "survive a compromised VPS" goal with one new free account and no cost, uses the user's existing GitHub and Telegram, and has two independent dead-man's switches. Add B2 Object Lock only if losing the GitHub account is a concern.
