# Research 08: Reading the association rate accurately and for free

Researched 27 Oct 2026 by a 6-agent workflow (about 435 polite, robots-checked fetches; no accounts, no contact). Data: 105 rate reports covering 54 dates, 24 Aug – 27 Oct 2026.

## Answer

**Read the association rate from Business Recorder and APP automatically, then check every number with the association's own formula.**

| Step | How | Evidence |
| --- | --- | --- |
| 1. Read | **Business Recorder** RSS (`/feeds/latest-news`, `/feeds/markets`, full text) and **APP**'s WordPress REST API (`/wp-json/wp/v2/posts?search=tola`, full text, robots-allowed). **Pakistan Observer** and Aaj English as extra cross-checks. | BR was first on 42 of 52 days (median 14:59 PKT); APP median 16:09. **Together same-day on 94.5% of market days**, rising to 98% with BR's next-day restatements. |
| 2. Check: two sources agree | The rate is `verified` when BR and APP (or another permitted source) give the same number | They agreed on **all 31 overlap days**. The one conflict (12 Sep) was an APP stale repost, which the formula check caught. |
| 3. Check: the formula | **Rate per tola = 100 × (the international $/oz the association quotes) + 22,536** | Held on **52 of 52 sessions, no exceptions**. Every rate ends in "36", and every change is a multiple of Rs 100. |
| 4. Check: the chain | Yesterday's rate + the stated change = today's rate | 52 of 53 steps reconcile. The one break exposed an unreported Saturday (29 Aug). |
| 5. Check: 10 g | 10 g = floor(tola × 10 / 11.664) | Holds on 50 of 52 sessions (two ±Rs 1 typos in the sources) |

If the formula check ever fails on two agreeing sources, the association has **re-based** its offset: the system flags it and alerts you, and never silently accepts it.

## Between announcements (fast markets)

The live "fair" association rate can be computed from the free live world price (gold-api.com, already approved):

- **Estimated rate now = 100 × (live $/oz) + 22,536.**
- So the stale gap is **Δ = Rs 100 × (live $/oz − the $/oz behind the rate in force)**. A $10 move is Rs 1,000 per tola.
- Predicting the day's rate before it's published, from the 09:00 PKT spot: mean error **Rs 1,537**; within Rs 2,000 on 68% of days; always within Rs 5,000 (n = 47).
- A model built from the previous day's world close and the USD/PKR rate did **worse than assuming no change** (mean error Rs 4,587). The association uses a fixed Rs 100 per $1, so **USD/PKR doesn't move the daily rate** (unless the offset is re-based).

## Permissions (independent re-check)

| Source | Verdict |
| --- | --- |
| Business Recorder | **Permitted.** Terms allow "your own non-commercial use"; robots allows feeds and articles. |
| Pakistan Observer | **Permitted.** Terms allow "your very own, non-business use". |
| APP | **Permitted, weak.** robots allows all; no terms page; "All Rights Reserved". |
| Aaj English, Dunya, Mettis Global, Abb Takk, MM News | **Permitted, weak.** Backups only. |
| Daily Pakistan (English and Urdu), Express Urdu, Samaa | Unclear, leaning no. Samaa blocked the re-check. |
| **ARY News** | **Not permitted.** robots.txt header: "Automated scraping, text/data mining … is not permitted without prior written permission". Its terms forbid it too. |
| Express Tribune, Investify | Not permitted |
| gold.pk, hamariweb, ProPakistani, Jang, PTV | Blocked |
| PMEX, PBS, SBP, RapidAPI, BaKhabar, other "gold APIs" | Blocked, sign-up needed, not the association rate, or not daily. BaKhabar's "verified" series is a different number. |

Conditions for every permitted source:
- the use stays personal and non-commercial;
- only the extracted numbers, URL and timestamp are stored, not article archives;
- requests stay gentle.

## Gaps and quirks

- No rate on Sundays.
- Saturdays are covered less well: BR and APP same-day on 5 of 9.
- 26 Aug had no session (likely a holiday).
- Some outlets post a morning piece repeating yesterday's rate under today's date, so those are ignored.
- BR's RSS `pubDate` is the article's last-modified time, not its publish time.

Files: `/tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/` (per-agent folders, fetch logs, scripts, data).

---

## Appendix A: the rates gathered (from BR and APP)

| Date | Source | Published | 24K tola | 10 g | Change | $/oz |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-08-24 | Business Recorder article | 2026-08-24 16:05:09+05:00 | 487,136 | 417,640 | 4,200 | 4646 |
| 2026-08-25 | Business Recorder article | 2026-08-25 16:28:52+05:00 | 486,536 | 417,126 | -600 | 4640 |
| 2026-08-27 | APP article | 2026-08-27T14:53:55+05:00 | 483,036 | 414,125 | -3,500 | 4605 |
| 2026-08-28 | APP article | 2026-08-28T15:34:03+05:00 | 483,036 | 414,125 | 0 | 4605 |
| 2026-08-31 | APP article | 2026-08-31T16:24:06+05:00 | 466,136 | 399,636 | -1,800 | 4436 |
| 2026-08-31 | Business Recorder article (prior-session mention) | 2026-09-01 12:06:24+05:00 | 466,136 |  | -1,800 |  |
| 2026-09-01 | APP article | 2026-09-01T13:16:23+05:00 | 465,336 | 398,950 | -800 | 4428 |
| 2026-09-01 | Business Recorder article | 2026-09-01 12:06:24+05:00 | 465,336 | 398,950 | -800 | 4428 |
| 2026-09-02 | APP article | 2026-09-02T18:10:29+05:00 | 454,036 | 389,262 | -11,300 | 4315 |
| 2026-09-02 | Business Recorder article | 2026-09-02 14:10:54+05:00 | 454,036 | 389,262 | -11,300 | 4315 |
| 2026-09-03 | Business Recorder article | 2026-09-03 16:19:17+05:00 | 465,236 | 398,864 | 11,200 | 4427 |
| 2026-09-04 | Business Recorder article | 2026-09-04 14:59:26+05:00 | 469,136 | 402,208 | 3,900 | 4466 |
| 2026-09-05 | APP article | 2026-09-05T14:11:34+05:00 | 465,536 | 399,122 | -3,600 | 4430 |
| 2026-09-05 | Business Recorder article | 2026-09-06 02:30:08+05:00 | 465,536 | 399,122 | -3,600 | 4430 |
| 2026-09-07 | APP article | 2026-09-07T16:07:31+05:00 | 463,136 | 397,064 | -2,400 | 4406 |
| 2026-09-07 | Business Recorder article | 2026-09-07 15:22:36+05:00 | 463,136 | 397,064 | -2,400 | 4406 |
| 2026-09-08 | APP article | 2026-09-08T14:56:04+05:00 | 462,136 | 396,207 | -1,000 | 4396 |
| 2026-09-08 | Business Recorder article | 2026-09-08 14:43:49+05:00 | 462,136 | 396,207 | -1,000 | 4396 |
| 2026-09-09 | APP article | 2026-09-09T15:42:49+05:00 | 462,936 | 396,893 | 800 | 4404 |
| 2026-09-09 | Business Recorder article | 2026-09-09 14:00:18+05:00 | 462,936 | 396,893 | 800 | 4404 |
| 2026-09-10 | APP article | 2026-09-10T15:50:18+05:00 | 462,336 | 396,378 | -600 | 4398 |
| 2026-09-10 | Business Recorder article | 2026-09-10 15:38:58+05:00 | 462,336 | 396,378 | -600 | 4398 |
| 2026-09-11 | APP article | 2026-09-11T15:04:04+05:00 | 456,736 | 391,577 | -5,600 | 4342 |
| 2026-09-11 | Business Recorder article | 2026-09-11 14:56:38+05:00 | 456,736 | 391,577 | -5,600 | 4342 |
| 2026-09-12 | APP article | 2026-09-12T15:44:30+05:00 | 456,736 | 391,577 | -5,600 | 4342 |
| 2026-09-12 | Business Recorder article (prior-session mention) | 2026-09-14 14:39:22+05:00 | 457,136 |  | 400 |  |
| 2026-09-14 | APP article | 2026-09-14T15:50:14+05:00 | 453,336 | 388,662 | -3,800 | 4308 |
| 2026-09-14 | APP article | 2026-09-14T17:49:11+05:00 | 453,336 | 388,672 | -3,800 | 4308 |
| 2026-09-14 | Business Recorder article | 2026-09-14 14:39:22+05:00 | 453,336 | 388,662 | -3,800 | 4308 |
| 2026-09-15 | APP article | 2026-09-15T15:54:23+05:00 | 449,336 | 385,233 | -4,000 | 4268 |
| 2026-09-15 | Business Recorder article | 2026-09-15 15:21:49+05:00 | 449,336 | 385,233 | -4,000 | 4268 |
| 2026-09-16 | APP article | 2026-09-16T23:39:05+05:00 | 457,236 | 392,006 | 7,900 | 4347 |
| 2026-09-16 | Business Recorder article | 2026-09-16 16:14:00+05:00 | 457,236 | 392,006 | 7,900 | 4347 |
| 2026-09-17 | APP article | 2026-09-17T17:46:23+05:00 | 453,436 | 388,749 | -3,800 | 4309 |
| 2026-09-17 | Business Recorder article | 2026-09-17 16:05:53+05:00 | 453,436 | 388,749 | -3,800 | 4309 |
| 2026-09-18 | APP article | 2026-09-18T17:58:56+05:00 | 460,336 | 394,663 | 6,900 | 4378 |
| 2026-09-18 | Business Recorder article | 2026-09-18 15:51:20+05:00 | 460,336 | 394,663 | 6,900 | 4378 |
| 2026-09-19 | APP article | 2026-09-19T18:12:16+05:00 | 460,236 | 394,578 | -100 | 4377 |
| 2026-09-19 | Business Recorder article | 2026-09-19 17:24:22+05:00 | 460,236 | 394,578 | -100 | 4377 |
| 2026-09-21 | APP article | 2026-09-21T17:32:58+05:00 | 457,536 | 392,263 | -2,700 | 4350 |
| 2026-09-21 | Business Recorder article | 2026-09-21 15:00:33+05:00 | 457,536 | 392,263 | -2,700 | 4350 |
| 2026-09-22 | APP article | 2026-09-22T17:01:54+05:00 | 455,736 | 390,720 | -1,800 | 4332 |
| 2026-09-22 | Business Recorder article | 2026-09-22 16:06:09+05:00 | 455,736 | 390,720 | -1,800 | 4332 |
| 2026-09-23 | APP article | 2026-09-23T17:33:16+05:00 | 453,936 | 389,176 | -1,800 | 4314 |
| 2026-09-23 | Business Recorder article | 2026-09-23 14:50:29+05:00 | 453,936 | 389,176 | -1,800 | 4314 |
| 2026-09-24 | APP article | 2026-09-24T16:11:54+05:00 | 448,336 | 384,375 | -5,600 | 4258 |
| 2026-09-24 | Business Recorder article | 2026-09-24 14:57:33+05:00 | 448,336 | 384,375 | -5,600 | 4258 |
| 2026-09-25 | APP article | 2026-09-25T15:42:30+05:00 | 453,036 | 388,404 | 4,700 | 4305 |
| 2026-09-26 | Business Recorder article (prior-session mention) | 2026-09-28 13:55:52+05:00 | 450,936 |  | -2,100 |  |
| 2026-09-28 | Business Recorder article | 2026-09-28 13:55:52+05:00 | 438,136 | 375,631 | -12,800 | 4156 |
| 2026-09-29 | APP article | 2026-09-29T16:00:02+05:00 | 437,336 | 374,945 | -800 | 4148 |
| 2026-09-29 | Business Recorder article | 2026-09-29 15:40:04+05:00 | 437,336 | 374,945 | -800 | 4148 |
| 2026-09-30 | APP article | 2026-09-30T15:19:13+05:00 | 441,636 | 378,631 | 4,300 | 4191 |
| 2026-09-30 | Business Recorder article | 2026-09-30 14:33:08+05:00 | 441,636 | 378,631 | 4,300 | 4191 |
| 2026-10-01 | APP article | 2026-10-01T16:17:48+05:00 | 438,636 | 376,059 | -3,000 | 4161 |
| 2026-10-01 | Business Recorder article (prior-session mention) | 2026-10-02 12:37:37+05:00 | 438,636 |  | -3,000 |  |
| 2026-10-02 | Business Recorder article | 2026-10-02 12:37:37+05:00 | 440,636 | 377,774 | 2,000 | 4181 |
| 2026-10-03 | APP article | 2026-10-03T14:30:41+05:00 | 436,336 | 374,087 | -4,300 | 4138 |
| 2026-10-03 | Business Recorder article | 2026-10-03 11:41:20+05:00 | 436,336 | 374,087 | -4,300 | 4138 |
| 2026-10-05 | APP article | 2026-10-05T13:20:54+05:00 | 437,536 | 375,116 | 1,200 | 4150 |
| 2026-10-05 | Business Recorder article | 2026-10-05 13:05:23+05:00 | 437,536 | 375,116 | 1,200 | 4150 |
| 2026-10-06 | APP article | 2026-10-06T16:16:43+05:00 | 437,536 | 375,116 | 0 | 4150 |
| 2026-10-06 | Business Recorder article | 2026-10-06 15:24:01+05:00 | 437,536 | 375,116 | 0 | 4150 |
| 2026-10-07 | APP article | 2026-10-07T16:09:01+05:00 | 434,436 | 372,458 | -3,100 | 4119 |
| 2026-10-07 | Business Recorder article | 2026-10-07 14:56:16+05:00 | 434,436 | 372,458 | -3,100 | 4119 |
| 2026-10-08 | Business Recorder article | 2026-10-08 14:51:26+05:00 | 435,036 | 372,973 | 600 | 4125 |
| 2026-10-09 | Business Recorder article | 2026-10-09 15:07:58+05:00 | 440,936 | 378,031 | 5,900 | 4184 |
| 2026-10-10 | Business Recorder article | 2026-10-10 14:55:10+05:00 | 442,036 | 378,974 | 1,100 | 4195 |
| 2026-10-10 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 442,036 |  |  |  |
| 2026-10-12 | APP article | 2026-10-12T16:23:02+05:00 | 439,936 | 377,174 | -2,100 | 4174 |
| 2026-10-12 | Business Recorder article | 2026-10-12 14:09:02+05:00 | 439,936 | 377,174 | -2,100 | 4174 |
| 2026-10-13 | APP article | 2026-10-13T17:15:40+05:00 | 440,836 | 377,945 | 900 | 4183 |
| 2026-10-13 | Business Recorder article | 2026-10-13 14:48:49+05:00 | 440,836 | 377,945 | 900 | 4183 |
| 2026-10-13 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 440,836 |  |  |  |
| 2026-10-14 | APP article | 2026-10-14T17:03:31+05:00 | 437,836 | 375,373 | -3,000 | 4153 |
| 2026-10-14 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 437,836 |  |  |  |
| 2026-10-15 | APP article | 2026-10-15T17:06:17+05:00 | 437,836 | 375,373 | 0 | 4153 |
| 2026-10-15 | Business Recorder article (prior-session mention) | 2026-10-16 16:17:51+05:00 | 437,836 |  | 0 |  |
| 2026-10-16 | Business Recorder article | 2026-10-16 16:17:51+05:00 | 440,636 | 377,774 | 2,800 | 4181 |
| 2026-10-16 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 440,636 |  |  |  |
| 2026-10-17 | Business Recorder article | 2026-10-17 16:03:06+05:00 | 439,036 | 376,402 | -1,600 | 4165 |
| 2026-10-17 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 439,036 |  |  |  |
| 2026-10-19 | APP article | 2026-10-19T17:33:20+05:00 | 439,036 | 376,402 | 0 | 4165 |
| 2026-10-19 | Business Recorder article | 2026-10-19 15:35:33+05:00 | 439,036 | 376,402 | 0 | 4165 |
| 2026-10-19 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 439,036 |  |  |  |
| 2026-10-20 | APP article | 2026-10-20T13:56:06+05:00 | 435,436 | 373,316 | -3,600 | 4129 |
| 2026-10-20 | Business Recorder article | 2026-10-20 12:34:54+05:00 | 435,436 | 373,316 | -3,600 | 4129 |
| 2026-10-20 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 435,436 |  |  |  |
| 2026-10-21 | APP article | 2026-10-21T15:43:57+05:00 | 434,536 | 372,544 | -900 | 4120 |
| 2026-10-21 | Business Recorder article | 2026-10-21 15:15:19+05:00 | 434,536 | 372,544 | -900 | 4120 |
| 2026-10-21 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 434,536 |  |  |  |
| 2026-10-22 | APP article | 2026-10-22T16:14:39+05:00 | 431,536 | 369,972 | -3,000 | 4090 |
| 2026-10-22 | APP article | 2026-10-22T22:51:55+05:00 | 431,536 | 369,972 | -3,000 | 4090 |
| 2026-10-22 | Business Recorder article | 2026-10-22 16:31:21+05:00 | 431,536 | 369,972 | -3,000 | 4090 |
| 2026-10-22 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 431,536 |  |  |  |
| 2026-10-23 | Business Recorder article | 2026-10-23 16:10:38+05:00 | 424,536 | 363,971 | -7,000 | 4020 |
| 2026-10-24 | Business Recorder article | 2026-10-24 14:50:14+05:00 | 422,036 | 361,827 | -2,500 | 3995 |
| 2026-10-24 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 422,036 |  |  |  |
| 2026-10-26 | APP article | 2026-10-26T13:07:03+05:00 | 423,436 | 363,028 | 1,400 | 4009 |
| 2026-10-26 | Business Recorder article | 2026-10-26 13:43:31+05:00 | 423,436 | 363,028 | 1,400 | 4009 |
| 2026-10-26 | Business Recorder evergreen page table (last 10 sessions) | 2026-10-27 18:45:13+05:00 | 423,436 |  |  |  |
| 2026-10-27 | APP article | 2026-10-27T17:36:39+05:00 | 422,136 | 361,913 | -1,300 | 3996 |
| 2026-10-27 | Business Recorder RSS (/feeds/markets and /feeds/latest-news) | Tue, 27 Oct 2026 18:41:06 +0500 | 422,136 | 361,913 | -1,300 | 3996 |
| 2026-10-27 | Business Recorder article | 2026-10-27 16:01:02+05:00 | 422,136 | 361,913 | -1,300 | 3996 |
| 2026-10-27 | Business Recorder evergreen page text (40261593) | 2026-10-27 18:45:13+05:00 | 422,136 | 361,913 | -1,300 | 3996 |

## Appendix B: accuracy report (verbatim)

accuracy-measure: report (paper trading, read-only; all files are under /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/accuracy-measure/)

== MAIN FINDING: the APSGJA rate is a fixed formula of the $/oz figure it quotes ==
On all 52 sessions where an international $/oz figure was quoted (89 rows), with no exceptions:
  tola_24k = 100 x intl_usd_oz + 22,536
For example, 27 Oct: 100 x 3,996 + 22,536 = 422,136. 24 Aug: 100 x 4,646 + 22,536 = 487,136.
- Because of this, every tola rate ends in "36" (105/105 rows) and every daily change is a multiple of Rs 100 (105/105).
- The daily change is exactly Rs 100 for each $1/oz move. True parity moves about Rs 103.9 per $1 (0.375 x 277.1).
- So reading the rate accurately comes down to reading the whole-dollar $/oz figure the association uses.
- The offset (22,536) could be re-based without notice. Check R - 100*I every day and flag any change.
- The quoted $/oz is plain spot, not spot + $20. Against a 09:00 PKT spot snapshot the gap averages -$1.0 (sd $19.3, n=52). So the "premium of $20" wording does not describe the number quoted.

== (1) Do the sources agree? ==
Tola rate: the sources agree on every date except one.
- 12 Sep (Sat): APP says 456,736 (-5,600), https://www.app.com.pk/business/gold-prices-fall-by-rs5600-per-tola-2/ . BR's next-day restatement says 457,136 (+400), https://www.brecorder.com/news/40439414/gold-price-drops-by-rs2700-per-tola-in-pakistan .
  - The APP story is a stale repost of the 11 Sep story: every figure is identical.
  - BR's 457,136 is correct. It fits the chain (14 Sep -3,800 = 453,336), and the formula-implied $4,346 matches the independent snapshot of $4,348.37.

10g rate:
- 14 Sep: APP Lahore story https://www.app.com.pk/business/gold-price-drops/ says 388,672. APP Islamabad and BR say 388,662. 388,672 is a typo; the formula gives 388,662.

$/oz direction words (wrong in the text, but the values agree):
- APP Lahore 14 Sep says "rose by $38". It actually fell, from 4,346 to 4,308.
- BR evergreen page 27 Oct says "increased by $13". It actually fell, from 4,009 to 3,996.

10g rounding:
- The association uses 11.664 g per tola and truncates: 10g = floor(tola x 10/11.664).
  - This matches 50 of 52 sessions.
  - 17 Sep is off by +1: reported 388,749 by both APP and BR, formula gives 388,748.
  - 25 Sep is off by -1: APP reports 388,404, formula gives 388,405.
- round(tola x 0.857353), which uses 11.6638 g, matches 0 of 48 distinct pairs. It comes out about Rs 6-7 too high. Example, 27 Oct: 361,919.6 vs the reported 361,913.

Prev + change = today:
- 52 of 53 session-to-session steps reconcile exactly.
- The one break: 31 Aug (-1,800, giving 466,136) needs a previous value of 467,936, but the last reported value is 483,036 on Fri 28 Aug.
  - This means Sat 29 Aug was a session (about -15,100) that no source reported. Record it as MISSING.
  - The implied $4,454 is consistent with the independent 29 Aug snapshot of $4,458.76.
- 26 Aug (Wed) has no rate. The 27 Aug change reconciles to 25 Aug, so there was no session that day (probably the 12 Rabi-ul-Awal holiday; not verified).

Coverage (55 market days: Mon-Sat, 24 Aug-27 Oct, excluding 26 Aug; publish times in PKT):

| Source | Same-day days | Share | Median time | Range |
|---|---|---|---|---|
| APP | 39 | 70.9% | 16:09 | 13:07-23:39 |
| BR article | 44 | 80.0% | 14:59 | 11:41-17:24 |
| BR RSS | 1 (27 Oct) | - | 18:41 | - |
| BR evergreen text | 1 (27 Oct) | - | 18:45 | - |
| APP or BR, same day | 52 | 94.5% | 15:11 (earliest of the two) | 11:41-17:24 |
| Any source, any time | 54 | 98.2% | - | - |

- BR article gets 45 (81.8%) if you count the 5 Sep print edition, which went up at 02:30 the next day.
- BR RSS pubDate is the article's last-modified time (18:41); the article itself went up at 16:01.
- APP or BR same-day misses three Saturdays: 29 Aug, 12 Sep and 26 Sep.
- Counting any time adds BR next-day restatements (5 dates) and the BR 10-session table (11 dates). Only 29 Aug stays missing.
- The BR 10-session table is not a complete history: it skips 12, 15 and 23 Oct.
- Earliest of APP/BR was out by 15:00 on 46% of days, by 16:00 on 69%, by 17:00 on 94%.
- Saturdays: 9 in the window; APP published same-day on 3, BR on 5.

Which source is first:
- BR is first on 42 of 52 days, APP on 10 (8 days APP alone, plus 22 Oct and 26 Oct).
- On the 31 days both published, BR was first on 29, with a median lead of 71 min (range 7-445).

== (2) Parity model ==
Neither of the specified data sources could be used:
- GLD: api.spdrgoldshares.com/robots.txt is "User-agent: * Disallow: /", so the archive was not fetched. The www site only links to the api host.
- SBP: www.sbp.org.pk/robots.txt returned 403 "Access Denied" (firewall). I stopped and fetched no PDFs.

Free substitutes used (no keys; robots checked):
- NBP gold (api.nbp.pl): PLN/g x 31.1035 / NBP USD/PLN. www.nbp.pl showed an Incapsula challenge, so it was not used.
- Bundesbank PKR/USD middle rate, published only twice a month: 13 Aug 277.80, 31 Aug 277.65, 15 Sep 277.45, 30 Sep 277.25, 15 Oct 277.10. I interpolated linearly between these and held the last value flat after 15 Oct.
- currency-api daily snapshots (jsdelivr, @fawazahmed0/currency-api@YYYY-MM-DD), giving XAU and PKR.
  - Per npm, the snapshots are published at a median of 04:10 UTC (09:10 PKT). The range is 01:35-19:52 UTC; 27 and 28 Aug and 20 Oct came late.
  - Its USD/PKR is within 0.3 of Bundesbank on the 4 overlapping dates.

Timing check: NBP's figure dated d behaves like the previous day's London afternoon price. Its daily changes correlate 0.16 with the association's same day and 0.74 with the next NBP date. So NBP same-day is the closest stand-in for "previous trading day's GLD".

Results. Parity = gold x FX x 0.375; premium = rate/parity - 1; prediction = yesterday's rate + change in parity. Baseline: assuming no change gives MAE Rs 3,340 (n=53). AC1 is the lag-1 autocorrelation of the premium.

| Model | Premium mean | sd | min (date) | max (date) | AC1 | MAE (Rs) | within 1k / 2k / 5k |
|---|---|---|---|---|---|---|---|
| B: NBP same-day (≈ previous-day close, like GLD) | 1.17% | 1.03% | -2.45% (31 Aug) | 3.08% (3 Sep) | 0.10 | 4,587 | 17% / 26% / 72% |
| A: NBP previous fixing (~2 days stale) | 0.96% | 1.48% | -2.61% (1 Sep) | 4.06% (24 Aug) | 0.43 | 5,124 | 13% / 26% / 60% |
| D: currency-api 09:00 PKT snapshot | 1.27% | 0.53% | 0.06% (8 Sep) | 2.35% (6 Oct) | 0.11 | 2,366 | 34% / 62% / 87% |
| G: association's own $/oz x Bundesbank FX | 1.24% | 0.26% | 0.68% (24 Aug) | 1.66% (24 Oct) | 0.90 | 137 | 100% / 100% / 100% |

- B: median error 3,525, max 16,640 (31 Aug). It is worse than assuming no change.
- D: median error 1,511, max 8,365 (9 Sep).
- G: max error 739 (31 Aug, which spans two sessions). The exact formula has zero error.
- The G premium drifts mechanically with gold: 22,536/(0.375 x FX x I) - 0.038. Parity and rate would be equal at about $5,760/oz.

Best real-time estimate before publication:
- R_hat = 100 x (09:00 PKT spot + b) + 22,536, with b ≈ -1.
- Using a trailing 10-session bias: MAE Rs 1,537; 45% within 1k, 68% within 2k, 100% within 5k; max 4,303 (n=47).
- In-sample: MAE 1,431, max 4,137.

Conclusion: a parity model built on the previous day's close (as with GLD) does not predict the association's rate; it is worse than assuming no change. The rate follows the spot price around Karachi morning time through the Rs 100 per $1 formula. The reliable free reading is still the published BR or APP article, usually out by about 15:00-17:00 PKT.

Files are in /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/accuracy-measure/:
- out/t1_agreement.txt
- out/t1_timing_coverage.txt
- out/t2_parity.txt
- out/parity.json (series and daily prediction records)
- out/fetch_log.txt (every host, response status and request count; at most 70 requests on any one host)
- scripts/t1.py, scripts/t1b.py, scripts/t2.py
- data/rows.json
- raw downloads in dl/

## Appendix C: permission re-check (verbatim)

PERMISSION RE-CHECK (label: permission-recheck). Checked 27 Oct 2026, 14:44–14:52 UTC.

METHOD
- Plain curl/8.5.0 with its default User-Agent. No UA changes, proxies, caches or archives.
- 88 requests across 17 hosts, at most 7 per host. The smallest gap between two requests to the same host was 20 s.
- I fetched no disallowed path. Robots rules were evaluated with a wildcard-aware matcher for three agents (curl/'*', Claude-User, ClaudeBot) on the exact paths the system would fetch. Output: robots_eval.txt.
- I found no meta noai/noimageai/tdm-reservation tags on any page. No site served a /.well-known/tdmrep.json file: 404s or soft errors, except en.dailypakistan, where nginx returned 403 for that path only.
- WebSearch was used only to find the URL of BR's terms page. I then fetched that page myself.
- One mistake: after the first Samaa 403 I sent one more request to samaa.tv/robots.txt (same UA, about 4 min later). It also returned 403, and I made no further Samaa requests.

SUMMARY VERDICTS
- PERMITTED, written terms allow own non-commercial use: Business Recorder, Pakistan Observer.
- PERMITTED, weak (no terms exist, only an "All Rights Reserved" line): APP, Aaj English, Mettis Global, Dunya News, Abb Takk, MM News.
- UNCLEAR: Daily Pakistan Urdu and Daily Pakistan English (both lean not permitted), Express Urdu (express.pk), Samaa (blocked for me).
- NOT PERMITTED: ARY News, Express Tribune, Pakistan Times.

All "permitted" verdicts depend on two things: the use stays personal and non-commercial (paper trading, nothing published or resold), and the system stores only the extracted numbers, URL and timestamp, not an archive of article HTML.

PER SOURCE

1) Business Recorder: PERMITTED (own non-commercial use).
(a) robots.txt has one group, "User-agent: *", with Disallow */print, */authors/*/1* … */authors/*/9* and /search, plus "Sitemap: https://www.brecorder.com/feeds/sitemap". There is no Claude group. /feeds/latest-news, /feeds/markets, /feeds/sitemap and /news/40446128/gold-price-per-tola-falls-rs1300-in-pakistan are all allowed.
(b) Correction to the BR/APP gatherer, who said BR's terms could not be read: they are readable at https://www.brecorder.com/term-of-use/ (HTTP 200). The gatherer only tried /disclaimer. Quotes:
- "You may not modify, copy, reproduce, republish, upload, post, transmit, or distribute, in any manner, the material on Business Recorder"
- "You may print and download portions of material from the different areas of Business Recorder solely for your own non-commercial use provided that you agree not to change or delete any copyright or proprietary notices from the materials."
- "Any commercial use of Business Recorder content is strictly prohibited without express permission from Business Recorder."
- There is no clause on bots or scraping. A liability clause disclaims "speculation conducted, or investments made on the basis of the rates".
(c) Technical: /feeds/latest-news and the slugged article both returned 200. /disclaimer and /privacy-policy returned 403 with "cf-mitigated: challenge", which I recorded and did not retry. The feed's <link> gives the slugged URL, so using it is not a workaround. Building slugs for IDs that are only known in slugless form (the gatherer's four rows: 30 Sep, 12, 13 and 16 Oct) is arguably a workaround of the challenge, and I recommend dropping those rows.

2) APP (app.com.pk): PERMITTED, weak.
(a) robots.txt: "User-agent: * / Allow: /" and a second "User-agent: * / Disallow: /wp-content/uploads/wp-import-export-lite/". The tag feed, the ?s=…&feed=rss2 search feed, /wp-json/wp/v2/posts?search=tola and article pages are all allowed.
(b) No terms page exists. The REST pages list has About Us, Privacy Policy, and "Policies Rules and Memorandums", which only lists the APPC Ordinance and MoUs. Footer: "©2026 - All Rights Reserved." RSS items end with "This post … first appeared on Associated Press Of Pakistan and owns the property." About Us says: "APP releases its news, photos and videos to subscribers through FTP … Its web portal and social media platforms provide select news for the masses." The privacy policy covers only the app.
(c) Technical: tag feed, REST (with the default WordPress "X-Robots-Tag: noindex") and the article all returned 200.
- Reason for caution: APP sells its wire to subscribers, so its content is a paid product, although nothing written forbids reading the public site.

3) Pakistan Observer: PERMITTED (own non-business use).
(a) robots.txt "User-agent: *": Disallow /wp-admin/, /?s=*, /?search, /search/*, */trackback, */comments, /wp-json/, /tag/. The sitemaps, post-sitemap270.xml, articles and /feed/ are allowed. /tag/… and /wp-json/ are disallowed, so the system must not use them.
(b) https://pakobserver.net/term-and-conditions/: "You will not duplicate, replicate, republish, dismantle, decompile, figure out, download, post, broadcast, send, make accessible to people in general, or in any case utilize the substance of this site in any capacity aside from your very own, non-business use." Also: "You will utilize this site just for legitimate purposes, and in a way that doesn't … limit or hinder any other person's utilization". There is no bot clause.
(c) Technical: none (all 200).

4) Aaj English: PERMITTED, weak.
(a) robots.txt "*": Disallow */print, */authors/*/[1-9]*, /search. /feeds/sitemap, /feeds/latest-news and /news/<id> are allowed.
(b) No terms: /term-of-use/ returns 404 on both english.aaj.tv and www.aaj.tv, and the privacy page has no reuse clause. Footer: "2026 © AAJ NEWS. All Rights Reserved." It belongs to the same group as BR, whose terms only allow own non-commercial use.
(c) Technical: none.

5) Mettis Global (mettisglobal.news): PERMITTED, weak.
(a) robots.txt: "User-agent: * / Disallow: /admin/ / Disallow: /private/ / Allow: /".
(b) No terms page. Footer: "© Copyrights Mettis Link News. All Rights Reserved." The /OurEditorialPolicy page has no reuse clause. mettisglobal.net is only a login page (its robots.txt returns 404).
(c) Technical: none (IIS, 200).
- Reason for caution: Mettis sells market data ("MG – APIs" and "MG – Rate Sheet" are in its menu), so scraping its free news overlaps with its paid product.

6) Dunya News: PERMITTED, weak.
(a) robots.txt: "User-agent: * / Disallow: /newsite/ / Disallow: /cwc2023/". /en/Business and articles, including the /index.php/en/… form, are allowed.
(b) /en/terms is an empty shell with navigation only. /en/privacy has no reuse clause. Footer: "Copyright © 2026. All Rights Reserved. A National Communications Services Company."
(c) Technical: none.

7) Abb Takk: PERMITTED, weak.
(a) robots.txt: "User-agent: * / Disallow:" (empty).
(b) No terms page. page-sitemap.xml lists only /privacypolicy/ (an app privacy policy that says nothing on reuse) and /contact-us/. Article metadata: copyrightHolder "Abb Takk News".
(c) Technical: none.

8) MM News: PERMITTED, weak.
(a) robots.txt: "User-agent: * / Disallow:".
(b) No terms page in page-sitemap.xml, which has shop, cart, checkout and my-account pages but no terms. The privacy page says only "© Copyright 2024 MMNews - All Rights Reserved."
(c) Technical: none.

9) Daily Pakistan Urdu: UNCLEAR, leans not permitted.
(a) robots.txt: "User-agent: * / Allow: /", and also "User-agent: ClaudeBot / Allow: /". The Disallow lines belong only to the Yandex group.
(b) https://dailypakistan.com.pk/terms-of-service:
- "Permission is granted to temporarily download one copy of the materials … for personal, non-commercial transitory viewing only … you may not: modify or copy the materials; use the materials for any commercial purpose…"
- "Upon terminating your viewing of these materials … you must destroy any downloaded materials in your possession"
- Footer: "Reproduction of this website's content without express written permission from 'Daily Pakistan' is strictly prohibited."
- An automated reader is not "transitory viewing". Archiving raw HTML would breach the destroy clause.
(c) Technical: none.

10) Daily Pakistan English: UNCLEAR, leans not permitted.
(a) robots.txt "*": Disallow /wp-json/, /?s=*, /search/*, */trackback, */comments. GPTBot and SEO bots are banned. There is no Claude group. The news sitemap, articles and /feed are allowed.
(b) The en site links no terms page; its page-sitemap has about-us, privacy-policy, complaints, submissions and contact-us. Footer: "Copyright ©2026. Reproduction of this website's content without express written permission from 'Daily Pakistan' is strictly prohibited." The Daily Pakistan terms above are scoped to "https://dailypakistan.com.pk" but come from the same publisher.
(c) Technical: none on the content paths.

11) Express Urdu (express.pk): UNCLEAR.
(a) robots.txt: "User-agent: * / Disallow:" and "User-agent: * / Disallow: /Out-Stream/".
(b) No terms page; the privacy page covers the app only. Footer: "اس ویب سائٹ پر شائع شدہ تمام مواد کے جملہ حقوق بحق ایکسپریس میڈیا گروپ محفوظ ہیں۔" (all rights in all published material are reserved to Express Media Group). Its sister paper, Express Tribune, bans re-use (see 13).
(c) Technical: the feed returned 200; the article returned a 301 to the URL without the trailing slash, then 200.

12) Samaa TV: UNCLEAR (I could not verify it).
(c) https://www.samaa.tv/robots.txt returned 403 "Request blocked … Generated by cloudfront" at 14:44:55Z and again at 14:49:19Z. I stopped there.
- The other-outlets agent got 200 at 14:17–14:41Z using the UA "Mozilla/5.0 (compatible; gold-rate-research/0.1; …)". I cannot tell whether the block depends on the UA or on rate/IP.
(a) From that agent's saved copy (/tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/other-outlets/raw/robots_www.samaa.tv.txt): "User-Agent: * / Allow: / … Disallow: /admin/ /api/ /private/ /temp/". On that copy, the news sitemap and articles evaluate as allowed.
(b) Their saved terms and privacy pages contain only "Copyright © 2026 SAMAA TV. All Rights Reserved."
- Any design that relies on a particular UA to get past this WAF is fragile.

13) Express Tribune: NOT PERMITTED.
(a) robots.txt: "User-agent: * / Disallow:".
(c) /feed/business returned 200. The article /story/2637073/… returned 403 "Forbidden" with "Vary: User-Agent", so the block targets curl. I stopped there.
(b) From the other agent's saved copy of https://tribune.com.pk/copyrights: "Re-use of The Express Tribune content is NOT permitted without prior written consent" and "This material may not be published, broadcast, rewritten, redistributed or derived from."

14) Pakistan Times: NOT PERMITTED (technical block).
(a) robots.txt: "User-agent: * / Disallow: /wp-admin/ / Allow: /wp-admin/admin-ajax.php".
(c) /sitemap_index.xml returned 406: "Generally a 406 error is caused because a request has been blocked by Mod Security." I stopped there.
(b) Terms were not read.

15) ARY News (article pages and sitemaps): NOT PERMITTED.
(a) robots.txt header comment: "# Automated scraping, text/data mining, and use for AI/LLM training # is not permitted without prior written permission. # Contact: info@aryservices.com".
- For "*": "Allow: /" with Disallow /feed/, /*/feed/, /*/feed$, /api/, /*.json$, /_next/ and more. /sitemap/news_sitemap.xml and article paths are allowed; /feed/ and /api/download-terms (the "Terms & Conditions" footer link) are disallowed.
- The Claude-User and Claude-SearchBot groups have "Allow: /". ClaudeBot, Claude-Web and anthropic-ai have "Disallow: /".
(b) https://arynews.tv/privacy-policy (this page holds the full Terms of Use; I verified it myself):
- "The user agrees not to copy, reproduce, duplicate, stream, capture, access through technology or means other than those provided on the site, … archive … or otherwise use or exploit the site"
- "You can access, view and otherwise use the website … for your personal, non-commercial and legal use only."
- "A user/visitor/reader is advised not to use bots, spiders, offline readers or other automated systems to access or use the Site in a manner that sends more request messages … than a human can reasonably produce…"
- "ARY reserves the right to initiate legal proceedings".
(c) Technical: none. The news sitemap, one article, privacy-policy and about-us all returned 200. The written notice in robots.txt is decisive: automated reading needs ARY's written permission.

FILES (all under /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/permission-recheck/)
- requests.log: every request, with time, HTTP code and sha256 prefix.
- raw/<host>/: robots.txt, terms and privacy HTML plus .txt extracts, and the response headers for each fetch.
- robots_eval.txt: rule matching for every path, for curl, Claude-User and ClaudeBot.
- scripts/fetch.py, scripts/robots_eval.py, scripts/paths.json, scripts/txt.py.

## Appendix D: other outlets

Several outlets other than BR, ARY and APP carry the exact APSGJA numbers and can be read automatically under their robots.txt rules. All of them matched Rs423,436 / 10g Rs363,028 on 26 Oct and Rs422,136 / 10g Rs361,913 on 27 Oct, exactly.

**Best routes:**
1. **Samaa English.** Sitemap https://www.samaa.tv/sitemap-news.xml has exact UTC timestamps; 26 Oct at 15:10 PKT, 27 Oct at 15:54 PKT. No restrictive terms found.
2. **Daily Pakistan English.** Sitemap https://en.dailypakistan.com.pk/news-sitemap.xml; 26 Oct at 14:05 PKT, 27 Oct at 15:49:59 PKT, the earliest seen on 27 Oct (BR RSS was 16:01).
3. **Daily Pakistan Urdu.** Sitemap https://dailypakistan.com.pk/sitemap_news_google.xml has Urdu titles; 26 Oct at 13:33 PKT (the earliest seen on 26 Oct), 27 Oct at 16:06 PKT.

**Cross-checks** (all exact on both days unless noted):
- Mettis Global: homepage HTML only; 14:18 / 16:16 PKT.
- Pakistan Observer: terms allow 'your very own, non-business use'; 16:08 / 16:11 PKT.
- Dunya: Business-page HTML; its 'UTC' labels are really PKT; about 15:52 / 17:24 PKT.
- Abb Takk: 15:37 / 18:39 PKT.
- Express Urdu: 27 Oct only, about 17:03 PKT; numbers are written in lakh/hazar words and the feed times are about 5 h off.
- Aaj English: 26 Oct at 14:38 PKT; on 27 Oct only a video with no numbers, so that value is missing.
- Express Tribune RSS: next-day print story, e.g. the 26 Oct rate at 21:18 PKT.

**Pitfalls:**
- Daily Pakistan (and probably Pakistan Observer) post a morning piece around 08:20 PKT that repeats yesterday's rate under today's date. Investify creates its page at 13:00 with yesterday's value in the slug.
- Daily Pakistan also prints a separate 'Karachi' local quote: Rs419,000 on 26 Oct and Rs418,500 on 27 Oct, which is Rs3,636 to Rs4,436 below APSGJA. Its source is not named; it is not the APSGJA rate, but it may reflect the market deviation the user mentioned.
- Minute Mirror (Rs419,000 on 27 Oct) and UrduPoint (Rs419,500 per search) publish non-APSGJA numbers.
- Profit has no numbers in its HTML.

**Terms:** Investify's terms forbid bots and storing the data. Daily Pakistan allows only 'personal, non-commercial transitory viewing'. The Tribune and Express group say re-use needs written consent.

**Blocked or skipped:**
- Cloudflare: Dawn HTML, Jang, ProPakistani, PTV.
- Connection reset: The Nation, Nawa-i-Waqt.
- robots.txt disallows Claude: The News; also ClaudeBot on Daily Times, Bloom Pakistan, UrduPoint.
- robots.txt returned 403: 24NewsHD.
- No daily rate: Geo, Radio Pakistan, BOL, Hum.

**Association channels:** APSGJA has no website, API or machine-readable channel that I could find. The only social page found is an unverified Facebook page, and Facebook and X robots both disallow everything.

**Suggested setup:** poll the Samaa and Daily Pakistan English sitemaps every 15–30 minutes from about 13:00 PKT. Accept a value only from an afternoon story dated today that names the association, and require two outlets to agree; Mettis or Dunya can serve as the second.

All requests were throttled to 3.5 s or more, with at most 9 per site. Raw files are in /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/other-outlets/raw (fetch.log lists every request).

- **Samaa TV (English)** [usable]: News sitemap https://www.samaa.tv/sitemap-news.xml (77 items, about 2 days, exact UTC publication_date such as 2026-10-27T10:54:24.000Z) plus the article HTML with JSON-LD datePublished. No RSS link found. The /api/ path is disallowed. | robots: User-Agent: * Allow: / ; Disallow: /admin/ /api/ /private/ /temp/. No Claude-specific group. Sitemaps are listed. | terms: No terms-of-use page found: /terms-and-conditions is an empty category page. The privacy page only says 'Copyright © 2026 SAMAA TV. All Rights Reserved.' (https://www.samaa.tv/privacy-policy). | 26/27 Oct: 26 Oct: Rs423,436 (+1,400), 10g Rs363,028 (+1,201), 22K 10g Rs332,787, $4,009, published 2026-10-26T10:10:41Z = 15:10 PKT. 27 Oct: Rs422,136 (-1,300), 10g Rs361,913 (-1,115), 22K 10g Rs331,765, silver Rs5,793, $3,996, published 2026-10-27T10:54:24Z = 15:54 PKT. Both days match exactly. | Exact APSGJA values on both days, published early (before BR RSS on 27 Oct), with precise UTC timestamps in an allowed news sitemap and no restrictive terms found. Slugs and wording vary (rises/drop/sees), so match 'gold' plus 'pakistan' plus the date. Poll at least daily.
- **Daily Pakistan English** [usable-with-caveats]: News sitemap https://en.dailypakistan.com.pk/news-sitemap.xml (67 items, about 2 days, timestamps such as 2026-10-27T10:49:59+00:00). RSS https://en.dailypakistan.com.pk/feed holds only 10 items (about 3 h). /wp-json/ is disallowed. | robots: User-agent: * Disallow: /wp-json/, /?s=*, /search/*, */trackback, */comments. Sitemap https://en.dailypakistan.com.pk/sitemap_index.xml. GPTBot and some SEO bots are banned. No Claude rule. | terms: https://dailypakistan.com.pk/terms-of-service: 'Permission is granted to temporarily download one copy of the materials ... for personal, non-commercial transitory viewing only ... you may not: modify or copy the materials; use the materials for any commercial purpose'. Footer: 'Reproduction of this website's content without express written permission from 'Daily Pakistan' is strictly prohibited.' | 26/27 Oct: 26 Oct: Rs423,436 (+1,400), 10g Rs363,028 (+1,201), $4,009, published 2026-10-26T09:05:34Z = 14:05 PKT; it also lists Karachi Rs419,000. 27 Oct: Rs422,136 (-1,300), 10g Rs361,913 (-1,115), $3,996, silver Rs5,793, published 2026-10-27T10:49:59Z = 15:49:59 PKT (the earliest seen on 27 Oct); it also lists 'Karachi Gold Selling Price Rs418,500'. The morning post of 27 Oct (03:20:51Z) still showed Rs423,436, the previous day's rate. | Fastest on 27 Oct with exact values and an allowed sitemap. However, the terms only allow personal, non-commercial transitory viewing. The morning post carries yesterday's rate under today's date, so a parser must use only the afternoon post. Its 'Karachi selling price' (Rs419,000 and Rs418,500, which is Rs3,636 to Rs4,436 below APSGJA, source not named) is a separate local quote and must not be mistaken for the APSGJA rate.
- **Daily Pakistan Urdu (روزنامہ پاکستان)** [usable-with-caveats]: Sitemap https://dailypakistan.com.pk/sitemap_news_google.xml (454 items, about 2 days, Urdu titles, lastmod with +05:00). It is better than sitemap_news.xml, which has only numeric URLs and no titles. https://dailypakistan.com.pk/rss returns an HTML page, not a feed. | robots: User-agent: * Allow: /. ClaudeBot and GPTBot are explicitly allowed. The Disallow lines apply only to the Yandex group. Sitemaps are listed. | terms: The same Daily Pakistan terms of service: 'personal, non-commercial transitory viewing only ... you may not: modify or copy the materials' (https://dailypakistan.com.pk/terms-of-service). | 26/27 Oct: 26 Oct: 423436 (+1400), 10g 363028 (+1201), silver 5878, $4009, published 2026-10-26T13:33:00+05:00, the earliest seen on 26 Oct. 27 Oct: 422136 (-1300), 10g 361913 (-1115), silver 5793, $3996, published 2026-10-27T16:06:24+05:00. | Exact values and the earliest publisher on 26 Oct. Titles are in Urdu, so match 'سونے کی قیمت' plus 'تولہ'. The same restrictive Daily Pakistan terms apply.
- **Mettis Global (MLN)** [usable-with-caveats]: HTML only. The homepage https://mettisglobal.news/ links today's story. The sitemap https://mettisglobal.news/sitemap_index.xml is stale for articles: post-sitemap.xml only lists articles from Oct–Dec 2025. No RSS found. | robots: User-agent: * Disallow: /admin/ /private/ ; Allow: /. | terms: No terms page found. The footer says '© Copyrights', and an editorial policy page exists at /OurEditorialPolicy. | 26/27 Oct: 26 Oct: Rs423,436 (+1,400), 10g Rs363,028, 22K 10g Rs332,787, shown as 'October 26, 2026 at 02:18 PM GMT+05:00'. 27 Oct: Rs422,136 (-1,300), 10g Rs361,913, 22K Rs331,765, shown as 'October 27, 2026 at 04:16 PM GMT+05:00' (JSON-LD says 2026-10-27T16:16:16Z, which is a mislabelled zone because it is really PKT). | Exact values, a consistent title pattern and a DoD table. The only discovery route is scraping homepage HTML, and the JSON-LD timezone is wrong.
- **Dunya News (English)** [usable-with-caveats]: HTML only. The category page https://dunyanews.tv/en/Business lists links such as /en/Business/979880-gold-price-falls-by-rs1300-per-tola-in-pakistan. https://dunyanews.tv/sitemap.xml is stale (15–22 Aug 2026). No RSS found. The Urdu sitemap https://urdu.dunyanews.tv/sitemap.xml lists only the homepage. | robots: User-agent: * Disallow: /newsite/ /cwc2023/. The Urdu site allows everything. | terms: No terms found: /en/terms is an empty shell and /en/privacy has no reuse clause. The footer says 'Copyright © 2026. All Rights Reserved.' | 26/27 Oct: 26 Oct: Rs423,436 (+1,400), 10g Rs363,028, $4,009, silver Rs5,878, page shows 'Updated on 26 Oct 26, 15:52:37 UTC'. 27 Oct: Rs422,136 (-1,300), 10g Rs361,913, $3,996, page shows 'Updated on 27 Oct 26, 17:24:39 UTC'. That time was in the future when fetched at 14:25Z, so the label is really PKT, giving about 17:24 PKT. | Exact values, but the only route is scraping category HTML, the timestamps are mislabelled and it publishes later than Samaa or Daily Pakistan. Good as a cross-check.
- **Pakistan Observer** [usable-with-caveats]: WordPress sitemap https://pakobserver.net/sitemap_index.xml. The newest numbered file was post-sitemap270.xml (the number rotates, and post-sitemap.xml holds the oldest posts from 2019). Article meta has article:published_time. The /feed route was not checked. | robots: User-agent: * Disallow: /wp-admin/, /?s=*, /search/*, /tag/, /wp-json/, */comments ; SEO bots banned. Sitemap listed. | terms: https://pakobserver.net/term-and-conditions/: 'You will not duplicate, replicate, republish ... or in any case utilize the substance of this site in any capacity aside from your very own, non-business use.' | 26/27 Oct: 26 Oct: Rs423,436, 10g Rs363,028, $4,009, published 2026-10-26T11:08:44Z = 16:08 PKT. 27 Oct: Rs422,136, 10g Rs361,913, silver Rs5,793, published 2026-10-27T11:11:52Z = 16:11 PKT. | Exact values, and the terms explicitly allow your own non-business use. The sitemap file number rotates, and the stale morning posts must be skipped.
- **Abb Takk News** [usable-with-caveats]: Sitemap https://abbtakk.tv/sitemap_index.xml. The newest file was post-sitemap45.xml (it rotates). Article meta has article:published_time. | robots: User-agent: * Disallow: (empty), so everything is allowed. | terms: No terms page found. | 26/27 Oct: 26 Oct: Rs423,436, 10g Rs363,028, 22K Rs332,787, published 2026-10-26T10:37:52Z = 15:37 PKT. 27 Oct: Rs422,136, 10g Rs361,913, silver Rs5,793, $3,996, published 2026-10-27T13:39:33Z = 18:39 PKT. | Exact values, but it was late on 27 Oct and the sitemap file rotates. Backup only.
- **Express News Urdu (express.pk)** [usable-with-caveats]: RSS https://www.express.pk/feed (50 items). Its pubDates are about 5 h off (mixed +0000/+0500 labels). Sitemaps https://www.express.pk/sitemap.xml and posts-1.xml are stale (they end March 2026) even though the index lastmod says 2026-10-27. The article JSON-LD gives a datePublished. | robots: User-agent: * Disallow: (empty), plus Disallow: /Out-Stream/. | terms: No terms found on express.pk. The sister paper Express Tribune states 'Re-use of The Express Tribune content is NOT permitted without prior written consent' (https://tribune.com.pk/copyrights). | 26/27 Oct: 27 Oct: 422,136 (-1,300), 10g 361,913 (-1,115), silver 5,793, $3,996. JSON-LD gives 2026-10-27T12:03:46+00:00 = about 17:03 PKT. The RSS pubDate '06:58:14 +0000' is unreliable: calibrating against other stories shows the feed runs about 5 h behind. 26 Oct: not checked (missing). | Values are correct, but a lakh/hazar word parser is needed, the feed timestamps are wrong, the sitemaps are stale and the reuse stance is restrictive. Low priority.
- **Aaj English TV (and Aaj Urdu)** [usable-with-caveats]: News sitemap https://english.aaj.tv/feeds/sitemap (127 URLs, date-only, mostly the last day). RSS https://english.aaj.tv/feeds/latest-news (30 items, about 10 h). Each article also has its own feed, /feeds/news/<id>. The Urdu sitemap is https://www.aaj.tv/feeds/sitemap. | robots: User-agent: * Disallow: */print, */authors/*/<digits>*, /search. Sitemap listed. The Urdu site has the same rules. | terms: No terms page found. The privacy page (https://english.aaj.tv/privacy-policy/) has no reuse clause. The owner is Recorder Television Network, the same group as Business Recorder. | 26/27 Oct: 26 Oct: Rs423,436 (+1,400), 10g Rs363,028, $4,009, silver Rs5,878, published 2026-10-26 14:38:03+05:00 ('Gold prices rise per tola in Pakistan', news/330478042). 27 Oct: no text story by 19:39 PKT, only a video 'Gold Rate Today ... 4PM HEADLINES 27 OCT 2026' (16:25:12+05:00) with no numbers in the text, so the value is missing. Aaj Urdu on 27 Oct also had only that video. | Values are correct when it publishes, but it is not daily and the sitemap window is short. Use as a backup cross-check only.
- **Express Tribune** [usable-with-caveats]: RSS https://tribune.com.pk/feed/business (the full list is at https://tribune.com.pk/rss) and sitemap https://tribune.com.pk/sitemap/latest-1.xml. | robots: User-agent: * Disallow: (empty), so everything is allowed. Sitemaps listed. | terms: https://tribune.com.pk/copyrights: 'Re-use of The Express Tribune content is NOT permitted without prior written consent'. | 26/27 Oct: The 26 Oct rate (Rs423,436, 10g Rs363,028, plus 'Saturday Rs422,036') appeared in 'Gold prices recover ahead of Fed decision'. Its RSS pubDate is Mon 26 Oct 21:18:44 +0500, and the JSON-LD says 2026-10-27T10:21:49+05:00. The 27 Oct rate had not appeared yet, as it is expected in the 28 Oct print edition (missing). | Accurate but late (evening or next day), and the reuse terms are restrictive. Only useful as a late confirmation.
- **MM News / Pakistan Times (late aggregators)** [usable-with-caveats]: WordPress sitemaps https://mmnews.tv/sitemap_index.xml and https://www.pakistantimes.com/sitemap_index.xml (not parsed). Articles have article:published_time. | robots: mmnews: User-agent: * Disallow: (empty). pakistantimes: Disallow /wp-admin/ only. | terms: Not checked. | 26/27 Oct: 27 Oct: MM News Rs422,136, 10g Rs361,913, published 2026-10-27T12:31:10Z = 17:31 PKT. Pakistan Times Rs422,136, published 2026-10-27T19:09:33+05:00. 26 Oct: not checked (missing). | Correct values but late. Terms and daily coverage were not verified, so low priority.
- **Investify.pk** [not-usable]: News sitemap https://www.investify.pk/sitemaps/news.xml (43 items, with titles). /api/v1/ is disallowed. | robots: User-agent: * Allow: / ; Disallow: /api/account/ /api/auth/ /api/community/ /api/health /api/v1/ /settings. | terms: https://www.investify.pk/terms: 'The Services may not be used or accessed by any automated machine, bot, spider, or such other automated feature or service' and 'you shall not: (i) copy, store ... any Market Information'. | 26/27 Oct: 26 Oct: Rs423,436, 10g Rs363,028, published 14:00 PKT and updated 21:25 PKT. 27 Oct: Rs422,136, 10g Rs361,913, 22K Rs331,765. The page was created at 13:00 PKT (its slug still says 'rs423-436', the old rate), and the new rate was added at 16:30 PKT. | The terms explicitly forbid bots and storing the data. The page also exists with the old rate before it is updated.
- **Profit / Pakistan Today** [not-usable]: Sitemap https://profit.pakistantoday.com.pk/sitemap.xml. The rate table is filled in by JavaScript: the static HTML has no numbers, and /api/ is disallowed. | robots: User-Agent: * Allow: / ; Disallow: /admin/ /api/ /login. | terms: Not found. | 26/27 Oct: Pages published 2026-10-26T04:00:00Z and 2026-10-27T04:30:00Z (09:00 and 09:30 PKT, before APSGJA). The static HTML has no rate values (missing). | There are no numbers in the HTML, the API is disallowed, the source is not APSGJA-specific and it is published before the rate exists.
- **Minute Mirror** [not-usable]: News sitemap https://minutemirror.com.pk/news-sitemap.xml. /feed/ and /story/ are disallowed. | robots: User-agent: * Disallow: /feed/, /*/feed/, /story/, /?p=*, /tag/, /page/ and more. | terms: Not checked. | 26/27 Oct: 27 Oct page (published 2026-10-26T19:39:08Z = 00:39 PKT): 24K Rs419,000 per tola, 10g Rs359,230. These do not match APSGJA's Rs422,136 and Rs361,913. | Wrong or unknown source (Rs419,000 vs Rs422,136), posted before market hours.
- **Geo News (English and Urdu)** [not-usable]: English news sitemap https://www.geo.tv/assets/uploads/google_news_latest.xml works (100 items) but has no gold rate. The Urdu robots sitemap line is broken (it ends with a backslash). https://urdu.geo.tv/assets/uploads/google_news_latest.xml is stale (Feb 2023), Urdu category pages redirect to the homepage, and the homepage is JS-rendered. | robots: English: User-agent: * Disallow: (empty). Urdu: User-agent: * Allow: /. | terms: https://www.geo.tv/privacy-policy-and-tos exists but was not read. | 26/27 Oct: None. The only gold item on 27 Oct was a powerlifting gold medal story. | Did not publish the APSGJA rate on 26 or 27 Oct, and the Urdu site has no working machine-readable route.
- **Dawn** [not-usable]: Sitemap https://www.dawn.com/feeds/sitemap returned 200 (147 URLs, no gold rate on 26 or 27 Oct). https://www.dawn.com/business returned 403 with a Cloudflare 'Just a moment...' challenge, so I stopped. | robots: User-agent: * Disallow: */print, */authors/*/<digit>*, /newspaper/*/20*, /archive/*, /obituary, /search. | terms: Not read (blocked). | 26/27 Oct: None found. | Cloudflare challenge on HTML pages, and no rate articles in the sitemap.
- **The News International** [not-usable]: Sitemap https://www.thenews.com.pk/assets/uploads/google_news_latest.xml (not fetched). | robots: Claude-User, Claude-Web and ClaudeBot (and many other AI agents) are listed with Disallow: /. The '*' group disallows only /cdn-cgi/. | terms: Not fetched (robots). | 26/27 Oct: Not fetched. | robots.txt disallows Claude agents, so nothing was fetched.
- **Daily Jang** [not-usable]: Sitemap https://jang.com.pk/en/sitemap/google_eng_latest.xml returned 403 with a Cloudflare 'Just a moment...' challenge. | robots: User-agent: * Disallow: (empty). | terms: Not read (blocked). | 26/27 Oct: Not fetched. | Cloudflare challenge, so I stopped.
- **ProPakistani** [not-usable]: https://propakistani.pk/sitemap_index.xml returned 403 with a Cloudflare 'Just a moment...' challenge. | robots: User-agent: * Disallow: /*?q=*, /wp-admin/. | terms: Not read (blocked). | 26/27 Oct: Not fetched. | Cloudflare challenge, so I stopped.
- **The Nation / Nawa-i-Waqt** [not-usable]: Unknown. | robots: robots.txt was unreachable: 'Connection reset by peer' on two attempts each. | terms: Unreachable. | 26/27 Oct: Not fetched. | Connections were reset (likely blocked), so I stopped.
- **PTV News** [not-usable]: Unknown. | robots: robots.txt itself returned a Cloudflare 403 'Sorry, you have been blocked'. | terms: Blocked. | 26/27 Oct: Not fetched. | Blocked by Cloudflare.
- **Radio Pakistan** [not-usable]: Sitemap https://radio.gov.pk/sitemap.xml returns 404. No RSS found. | robots: Only 'Sitemap: https://radio.gov.pk/sitemap.xml', with no rules. | terms: Not found. | 26/27 Oct: None. | Does not publish the daily rate.
- **BOL News** [not-usable]: https://bolnews.com/news-sitemap.xml and https://bolnews.com/sitemap-articles.xml (8.8 MB). | robots: User-agent: * Allow: / ; Disallow: (empty). | terms: Not checked. | 26/27 Oct: None on 26 or 27 Oct (missing). | Not daily.
- **Hum News** [not-usable]: https://humnews.pk/sitemap_index.xml, newest file post-sitemap145.xml (716 posts from 4–27 Oct, none on gold rates). | robots: User-agent: * Disallow: /wp-admin/ /wp-includes/ /cdn-cgi/. | terms: Not checked. | 26/27 Oct: None. | No gold-rate coverage.
- **24NewsHD / Daily Times / Bloom Pakistan / UrduPoint** [not-usable]: Not evaluated. | robots: 24NewsHD: robots.txt returned 403 Forbidden. Daily Times, Bloom Pakistan and UrduPoint: 'User-agent: ClaudeBot Disallow: /', while '*' is allowed. | terms: Not fetched. | 26/27 Oct: Not fetched. | Blocked, or robots disallow Claude, so nothing was fetched. Also redundant with the usable outlets above.
- **APSGJA official channels (website, Facebook, X, YouTube, WhatsApp)** [not-usable]: None. | robots: facebook.com/robots.txt: 'User-agent: * Disallow: /', ClaudeBot Disallow: /, with the notice 'Collection of data on Facebook through automated means is prohibited unless you have express written permission'. x.com: 'User-agent: * Disallow: /'. youtube.com: /feeds/videos.xml and /results are disallowed. | terms: Facebook robots notice as quoted above. Meta automated-data-collection terms: https://www.facebook.com/legal/automated_data_collection_terms | 26/27 Oct: None (the Facebook page was not fetched because robots disallow it). | The association has no website or API, and its social channels forbid automated access. The press is the only automatable route.

## Appendix E: APIs, PMEX, official data

Verdict: no free API, exchange feed or government publication gives the APSGJA 24K rate every day. Every option checked is blocked, needs sign-up, publishes too rarely, or carries a different series.

Exchange data:
- PMEX (pmex.com.pk) could not be read. robots.txt returned a Cloudflare 403 challenge on 27 Oct 14:16 UTC, so I stopped.
- Its contract specs (seen only as search snippets) say tola gold is quoted in Rs/tola, ex-Karachi, and can settle on a 'theoretical futures price based on international gold spot and PKR/USD rate'.
- So PMEX is an international-parity proxy, not the APSGJA rate. On 27 Oct, simple parity was 3996 x 0.375 x 276.63 = Rs 414,530/tola against APSGJA Rs 422,136, a gap of Rs 7,606 (+1.83%).
- Business Recorder's 'PMEX daily trading report' gives traded values only, no prices.
- BR's /live/gold-rates and /markets/commodities pages are also behind a Cloudflare 403. BR article pages and RSS still work.

'Pakistan gold rate' APIs:
- RapidAPI 'Gold Prices Pakistan' needs an account and key; its free BASIC plan is 120 requests/month. It has no terms of service and an undisclosed source. Its README examples are round values (e.g. 22 Jun 448,100) that don't match APSGJA (22 Jun 442,636, as reported by Daily Times).
- BaKhabar Pakistan has a keyless JSON API (https://bakhabarpakistan.com/en/finance/gold-rates/api/), allowed by robots. Its terms say content 'may not be reproduced without permission'.
- BaKhabar claims 'verified against APGJSA' but returned 419,500 on 27 Oct and 419,000 on 26 Oct. APSGJA was 422,136 and 423,436, and on 27 Oct the two moved in opposite directions. 419,500 is a separate rounded open-market series that also appears in Investify's sidebar.
- MetalCharts, Metals-API and the other international metals APIs give parity only, and most need sign-up. MetalCharts' robots.txt also disallows /api/.
- Capital Stake (csapis.com) needs a bearer token and has no gold item.
- Zyla API Hub returned 403.
- No GitHub project serves the APSGJA rate. gh search was refused by the session, so I used web search only.

Government:
- PBS weekly SPI has 51 items and no gold (I checked the Annex_22.10.2026.xlsx item list).
- PBS monthly CPI collects item 12.3.1.01 'GOLD TEZABI 24 CARAT, 10 gm' under Personal effects, but publishes only indices. The Sep 2026 release says 'Personal Effects (1.24%)'; no rupee price is published.
- SBP (sbp.org.pk) returned 403 'Access Denied'. Search snippets show only a historical annual Handbook table (Chap 2.9, Rs per 10 g, Karachi/Lahore).

Extra finding: Investify.pk publishes exact APSGJA figures, both in a Google-News sitemap (https://www.investify.pk/sitemaps/news.xml) and in articles.
- 26 Oct: 423,436 per tola / 363,028 per 10g, published 14:00 PKT.
- 27 Oct: 422,136 / 361,913, posted at 13:00 PKT with the previous day's value in the slug and updated to the new rate at 16:30 PKT.
- Its terms forbid access by 'any automated machine, bot, spider' and storing market information. Manual cross-check only.

Recommendation:
- Keep the already-allowed news routes (Business Recorder RSS, APP RSS, ARY news sitemap) as the main automated APSGJA source.
- Use international parity (spot x USD/PKR x 0.375) only as a sanity check or fast-market signal. The APSGJA premium over interbank parity was about +1.8% on 27 Oct, and it varies.
- Reject series with round-hundred values (419,500-style). APSGJA per-tola values in 2026 typically end in ...36 (423,436, 422,136, 442,636), which is a useful plausibility check.

Raw downloads (untrusted data) are under /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/. Key files:
- /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/pmex_robots.txt (Cloudflare challenge page)
- /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/bakhabar/api.json
- /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/rapid_goldpk.html
- /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/pbs/annex_22.10.txt
- /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/pbs/cpi_manual.txt
- /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/apis-pmex/dl/investify/news_26oct.html and news_27oct.html in the same folder.

Request counts per site were all well under the limits, with at least 3 seconds between requests.

- **Pakistan Mercantile Exchange (PMEX) – gold futures incl. One Tola / Milli Tola / 50 & 100 Tola gold, daily statistical reports** [not-usable]: Blocked by a Cloudflare challenge, so robots and terms can't be read. Even if reachable, PMEX tola gold is designed to track international parity (spot x USD/PKR), not the APSGJA announcement. On 27 Oct, simple interbank parity 3996 x 0.375 x 276.63 = Rs 414,530/tola versus APSGJA Rs 422,136, a gap of Rs 7,606 (+1.83%). A PMEX price would be a parity proxy at best.
- **Business Recorder live gold-rates / commodities data pages** [not-usable]: Cloudflare challenge on the data pages; stopped. The already-known BR RSS/article route is unaffected and stays the BR option.
- **RapidAPI 'Gold Prices Pakistan' (provider daniyaldssb / Daniyal Hassan)** [not-usable]: Needs sign-up and a key (not allowed here). No terms of service. The source is undisclosed and its rounded values do not match APSGJA figures (APSGJA per-tola values in 2026 typically end in ...36, e.g. 423,436, 422,136, 442,636).
- **BaKhabar Pakistan gold-rates JSON API (used by the 'BaKhabar Gold Rates' WordPress plugin)** [not-usable]: Free, keyless and robots-allowed, but it is not the APSGJA rate even though it claims 'verified against APGJSA'. Its round-hundred series (419,500 on 27 Oct) matches the 'Gold, per tola 419,500 +0.12%' snapshot on Investify (and HamariWeb's 419,500 per search snippet), so it is a different open-market/aggregator series. The terms also bar reproduction without permission.
- **MetalCharts (metalcharts.org) – gold in PKR / per tola + Metals API** [not-usable]: International parity only, not the local APSGJA rate. The API needs sign-up and robots disallows /api/ and *.json.
- **Generic international gold APIs (Metals-API, MetalpriceAPI, Metals.Dev, API Ninjas, FreeGoldAPI, apiverve)** [not-usable]: They return international parity, not the Karachi APSGJA rate. APSGJA ran about Rs 7,606/tola (+1.83%) above interbank parity on 27 Oct, and that premium moves, so parity can only be a sanity check. Most also need sign-up.
- **Capital Stake / csapis.com (PSX-authorised data vendor) – Forex & Local Commodities API** [not-usable]: Needs an account or token, and has no gold rate. Its commodity data mirrors PBS SPI, which has no gold either.
- **PBS Weekly Sensitive Price Indicator (SPI)** [not-usable]: The SPI basket contains no gold.
- **PBS Consumer Price Index (monthly) – item 'GOLD TEZABI 24 CARAT, 10 gm'** [not-usable]: Monthly, and only an index, never a published per-tola or per-10g price.
- **State Bank of Pakistan (sbp.org.pk) – Handbook of Statistics gold table / EasyData** [not-usable]: Blocked, and the only gold table found is a historical annual series.
- **Investify.pk – gold news articles + Google-News sitemap (APSGJA figures in titles)** [not-usable]: The data matches APSGJA exactly, but the terms explicitly forbid automated/bot access and storing market information. It also publishes at 13:00-14:00 PKT, sometimes with the previous day's value, before updating (~16:30 on 27 Oct). Manual cross-check only.
- **Zyla API Hub (zylalabs.com) – marketplace gold-rate APIs** [not-usable]: Blocked (403), and marketplace APIs need sign-up.
- **GitHub / open-source 'Pakistan gold rate' projects** [not-usable]: No open project gives the APSGJA rate. Those that exist scrape sites that are blocked or forbid scraping (gold.pk, hamariweb, goldpricez).

## Appendix F: source access notes

**ARY:** I stopped before building the history. ARY says in writing that automated scraping and text/data mining are not allowed without its prior written permission, and crawling sitemaps to pull rates from about 60 articles is exactly that. Under the workflow's rule ("terms forbid, do not use"), ARY cannot be an automated source unless the user gets that permission. I did not contact ARY.

Requests sent to arynews.tv: 4 in total, at least 3 seconds apart, using plain curl with its default User-Agent. None was blocked and none hit a /feed/ or other disallowed path.
1. https://arynews.tv/robots.txt (200)
2. https://arynews.tv/sitemap_custom_pages.xml (200), fetched only to look for a terms page. It lists /, /gold-rates-today-in-pakistan, /dollar-rate-today-in-pakistan-live and two football pages.
3. https://arynews.tv/ (200), fetched only to find the footer links to the terms. It shows no gold numbers.
4. https://arynews.tv/privacy-policy (200), which holds the full Terms of Use text.

I did not fetch news_sitemap.xml or any article page.

robots.txt, fetched 27 Oct 2026 at 14:17 UTC (sha256 50147028c474...f45e). Exact header comments:
"# Content usage notice:
# ARY News content is protected by applicable copyright laws.
# Automated scraping, text/data mining, and use for AI/LLM training
# is not permitted without prior written permission.
# Contact: info@aryservices.com
# Preferred Content Signals (not a standard robots.txt directive):
# ai-train=no, search=yes, ai-input=yes"

Directives in robots.txt:
- For User-agent *: Allow: /, plus Disallow /feed/, /*/feed/, /api/, /*.json$, /_next/, AMP paths, /search and others.
- Claude-User and Claude-SearchBot: Allow: /.
- ClaudeBot, anthropic-ai and Claude-Web: Disallow: /.
- No Crawl-delay.

The footer link "Terms & Conditions" points to https://arynews.tv/api/download-terms. That path falls under Disallow: /api/, so I did not fetch it. The same terms text appears on https://arynews.tv/privacy-policy. Exact quotes from that page:
- USAGE LIMITS: "The user agrees not to copy, reproduce, duplicate, stream, capture, access through technology or means other than those provided on the site, perform, transfer, sell, resell, download, upload, archive, license to others, edit, modify, manipulate, create derivative works from or based upon site content, publish, republish, post, transmit, publicly display, frame, link from or to, distribute, share, embed, translate, decompile, reverse engineer, translate, incorporate into any hardware or software application use for commercial purposes, or otherwise use or exploit the site or any portion/ part of the site content thereof."
- LICENSES GRANTED TO YOU, item 1: "You can access, view and otherwise use the website ... for your personal, non-commercial and legal use only."
- USER'S RESPONSIBILTY, item 6: "A user/visitor/reader is advised not to use bots, spiders, offline readers or other automated systems to access or use the Site in a manner that sends more request messages to the site's servers in a given period of time than a human can reasonably produce in the same period by using a conventional Web browser, unless you are a lawfully operating a public search engine."
- "ARY reserves the right to initiate legal proceedings against the offender under applicable laws."

My reading: robots.txt allows article paths to be fetched, but the written policy rules out an automated daily reader or a historical scrape without written permission. The only route is for the user to request that permission themselves (contact named in robots.txt: info@aryservices.com).

Raw files saved in /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/ary-history/raw/: robots.txt, sitemap_custom_pages.xml, home.html, privacy.html.

**BR/APP:** ROBOTS (fetched first, 27 Oct 2026 ~14:16 UTC):
- brecorder.com/robots.txt: "User-agent: *" / "Disallow: */print" / "Disallow: */authors/*/1*" ... "*/authors/*/9*" / "Disallow: /search" / "Sitemap: https://www.brecorder.com/feeds/sitemap". There is no Crawl-delay. I fetched no disallowed path.
- app.com.pk/robots.txt: "User-agent: * Allow: /" and "Disallow: /wp-content/uploads/wp-import-export-lite/". There is no Crawl-delay.

METHOD: curl through the session proxy, read-only, with User-Agent "Mozilla/5.0 (compatible; research-readonly; curl)". It names itself as a research curl client. The "Mozilla/5.0 (compatible; ...)" token is the standard bot prefix and is not a browser imitation. I kept at least 3.5 s between requests to each site. Totals: BR 65 requests (57x200, 6x403, 2x404) and APP 57 requests (all 200). I did no sign-ups, forms, API keys or contact, and installed nothing. Every number in the rows comes from pages I fetched myself. WebSearch (limited to brecorder.com) was used only to find article URLs; I never used search-snippet numbers as data.

BUSINESS RECORDER:
- Feeds work (200): https://www.brecorder.com/feeds/latest-news and https://www.brecorder.com/feeds/markets. They carry the full article text in <description> and <content:encoded>, but only the current day's items (27 Oct, 07:58-19:15 PKT). "?page=2" returns the same feed, and /feeds/markets/2 and /feeds/trends/pakistan-gold-rates return 404. /feeds/sitemap is a news sitemap of the current day only, and its ?date= and /2026-09-01 variants return the same file. RSS pubDate is the article's dateModified (18:41:06), not datePublished (16:01:02).
- BLOCKED: these returned a Cloudflare managed challenge (HTTP 403, "Just a moment...", cType 'managed'), recorded and not retried: /gold-prices-in-pakistan-today, /archive, /trends/pakistan-gold-rates, /disclaimer, /live/gold-rates, and slugless article URLs such as /news/40445628. I did not try to get around any of them: no UA change, proxy, cache or archive service.
- NOT BLOCKED: article pages in the /news/<id>/<slug> form returned 200 (47 article pages fetched). Each article's <link rel=canonical> is the slugless /news/<id>, which is the challenged form. BR serves an article under any slug; search results show several slugs per ID, and many IDs carry the stale slug "gold-price-drops-by-rs2700-per-tola-in-pakistan". For four IDs (40441981, 40443810, 40443993, 40444541) search returned only the slugless URL, so I built the slug from the published headline. All four returned 200 as normal article pages. If the orchestrator counts that as working around the slugless-URL challenge, drop those four rows (30 Sep, 12, 13 and 16 Oct). APP covers all four dates except 16 Oct, which the BR 10-session table also covers.
- URL discovery: in-body "On <weekday>" links to the previous day's article (present only sometimes, so the chain breaks), sidebar links on fetched articles, and WebSearch.
- BR TERMS: I could not read them. /disclaimer is behind the Cloudflare challenge, and the footer links //www.brecorder.com/disclaimer and //www.brecorder.com/privacy-policy are the only policy links. Article pages carry the footer "2026 © Business Recorder. All Rights Reserved." The RSS channel has <copyright>Copyright 2026</copyright>. I could not re-check the earlier-round quote that the terms allow "your own non-commercial use".

APP (Associated Press of Pakistan, WordPress):
- Tag feed https://www.app.com.pk/tag/gold-prices/feed/ (?paged=2,3 work, 10 items per page). It misses about half of the daily stories because many are untagged.
- Search feed https://www.app.com.pk/?s=per+tola&feed=rss2&paged=1..5 found them all.
- Best for automation: the WP REST API (robots-allowed). https://www.app.com.pk/wp-json/wp/v2/posts?search=tola&after=2026-08-25T00:00:00&per_page=100&_fields=id,date,modified,link,title,content returned all 45 matching posts with full HTML content in one request. A cross-check with search=gold (2 pages, 141 posts) found no further rate stories.
- The RSS description is a truncated excerpt that ends "while..." and lacks the international price. Full text needs the article page or the REST API.
- APP TERMS: no Terms of Use page exists. The WP pages list (/wp-json/wp/v2/pages) has only About Us, About Us 2, Privacy Policy and "Policies Rules and Memorandums". Site footer: "©2026 - All Rights Reserved." Every RSS item ends: "This post <title> first appeared on Associated Press Of Pakistan and owns the property." https://www.app.com.pk/about-us/: "APP releases its news, photos and videos to subscribers through FTP ...". https://www.app.com.pk/privacy-policy/ covers only app and user data and says nothing on automated access or reuse.

FILES (all under /tmp/claude-0/-home-user/123d4641-3ae4-5178-a36a-cba33a0534d0/scratchpad/round6/br-app-history/): rows_final.json, rows_final.csv, rows_all.json (includes every prior-session restatement), br/articles/*.html, app/articles/*.html, br/requests.log, app/requests.log, scripts/*.py.

**Coverage:** WINDOW 24 Aug-27 Oct 2026 (PKT): there is a quoted APSGJA 24K tola rate for every calendar day except these:
- All Sundays (30 Aug; 6, 13, 20, 27 Sep; 4, 11, 18, 25 Oct). Neither source published a rate on any Sunday, so the association appears not to issue one.
- Wed 26 Aug: MISSING. No BR or APP item. APP 27 Aug gives -3,500 to 483,036, so the base was 486,536, the same as the 25 Aug level.
- Sat 29 Aug: MISSING. APP 28 Aug says "unchanged at Rs483,036". APP 31 Aug and BR 1 Sep say 31 Aug was -1,800 to 466,136, which implies an unreported 29 Aug level of 467,936. No source states it, so it is not entered.

CONSISTENCY: on every date where BR and APP overlap (31 days), tola, 10 g, change and $/oz are identical. From 31 Aug to 27 Oct the series reconciles exactly (previous level + stated change = new level), with two exceptions:
(a) The APP 12 Sep story repeats the 11 Sep figures word for word (-5,600 to 456,736, $4,342) although it says "Saturday". BR's 14 Sep article gives Saturday as 457,136 (+400), and only that value reconciles with 14 Sep (-3,800 to 453,336). Treat APP 12 Sep as stale.
(b) The 28-to-31 Aug gap described above.
Other quirks:
- The APP LAHORE variant on 14 Sep says intl gold "rose by $38" and 10 g Rs388,672; the ISLAMABAD story says fell, and 388,662.
- The BR evergreen page 40261593 (rewritten daily, slug changes daily) says intl "increased by $13 to $3,996" on 27 Oct, while the article says declined.
- BR intl prices from 24 Aug to 4 Sep carry "(with a premium of $20)".
- BR's "last 10 sessions" table leaves out 12, 15 and 23 Oct even though rates were published on those days, so do not rely on it alone.
- APP posted 22 Oct twice (16:14 and 22:51).
- The 10 g figure is about tola x 0.857353 to within a few rupees (422,136 gives 361,920 computed vs 361,913 published).

SOURCES PER DAY:
- BR article and APP article: 31 days.
- BR article only: 24, 25 Aug; 3, 4 Sep; 28 Sep; 2, 8, 9, 10, 16, 17, 23, 24 Oct.
- APP only: 27, 28 Aug; 25 Sep (no BR article found).
- APP plus a BR prior-session restatement: 31 Aug, 1 Oct, 15 Oct.
- APP plus the BR table: 14 Oct.
- BR prior-session restatement only: 12 Sep (APP conflicting) and 26 Sep.
- 46 BR rate articles and 42 APP rate stories were parsed. Prior-session restatements whose date is already covered by a BR article were left out of the rows (all of them matched) and are kept in rows_all.json.

PUBLISH TIMES (PKT, datePublished):
- BR articles: 11:41-17:24, median about 14:56. One print-edition copy was published at 02:30 the next day. dateModified is often hours later, and RSS pubDate shows the modified time.
- APP: 13:07-18:12, median about 16:09, plus late reposts at 22:51 and 23:39.
- BR published earlier than APP on 29 of 31 overlap days; the exceptions were 22 Oct and 26 Oct.
- So the day's rate is usually online from about 13:00-15:00 PKT, and reliably by about 18:30.

RATE DATE: I took the rate date as the weekday named in the story ("on Tuesday"), matched to the publication date. It matched the publication date in every case except BR print story 40438088, published Sun 6 Sep 02:30 about Saturday's (5 Sep) rate.

PARSING PROBLEMS: wording varies across stories: "reached", "rose to", "remained at ... with zero change" and "clocked in at" in BR; "falling by", "decreased by ... settling at", "per 10 grams" and "holding steady" in APP. Some BR 10-gram figures have no "Rs". APP 29 Sep has the typo "Rs,800". BR reuses stale slugs, so the slug is not a reliable title. Every parsed value was checked by eye against the article text.
