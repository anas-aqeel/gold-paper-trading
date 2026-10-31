# Review record: claims checked and plan critiqued (Oct 26, 2026)

The plan went through two rounds of independent review:

| Round | Reviewed | By | Findings |
| --- | --- | --- | --- |
| 1 | Plan v0.1 | **6 fact-checkers** (re-fetched primary sources to try to disprove key claims) and **3 critics** (requirement coverage; simulation realism; operations and security) | 66: 22 high, 39 medium, 5 low |
| 2 | Plan v0.2 | **2 re-checkers** (were the findings really fixed? are the documents consistent?) | 36 |
| 3 | Plan v0.3 | **2 final checkers** (same brief, high and medium only) | 27: 5 high, 22 medium |
| 4 | Plan v0.4 | **1 gate checker** (high severity only: contradictions, unworkable rules, wrong numbers) | 7 high, all fixed |

The full text of every finding is in [full-findings-v0.1](2026-10-26-full-findings-v0.1.md), [v0.2](2026-10-26-full-findings-v0.2.md), [v0.3](2026-10-26-full-findings-v0.3.md) and [v0.4](2026-10-26-full-findings-v0.4.md). This file says where each was resolved. **Decision numbers refer to PLAN v0.4**; D1–D28 kept their v0.3 numbers. "Design" means [DESIGN.md](../DESIGN.md) v0.4.

## 1. Fact checks (round 1)

| Claim | Verdict | What changed |
| --- | --- | --- |
| gold-api.com: live XAU price, no key, `updatedAt` | Confirmed | — |
| gold-api.com terms: commercial use permitted; IP ban for multiple requests per second | Confirmed (terms effective 10 Sep 2026) | Poll every 60 s |
| gold-api.com history and OHLC need a free key, 10 requests/hour shared; Premium $10/month | Confirmed | — |
| gold-api.com is run by one person; sources unnamed | Sources unnamed: confirmed. One person: likely, not proven. | Wording softened |
| gold-api.com supports PKR | **No** | USD/PKR comes from SBP |
| Frankfurter daily XAU/USD from 2010 | Partly. It goes back to 1999, but it's a **smoothed blend of central-bank fixings** with stale inputs. | **Not used** (Design §6) |
| Frankfurter "SBP" USD/PKR | It's SBP's average floating rate, published monthly | Dated SBP M2M PDFs used instead; **archive checked back to June 2020** (Plan 1.3) |
| SBP M2M 26 Oct = 276.8118; posted about 15:45 | Rate confirmed. Posted 15:15–16:10; some days missing; missing files return an HTML page with status 200. | D10; content-type check |
| SBP policy rate to 12% from 27 Oct 2026 | Confirmed | — |
| No machine-readable open-market USD/PKR | Partly. SBP posts **ECAP closing-rate PDFs**. | Added (D11) |
| Association rate 26 Oct Rs 423,436, once a day | Partly. Revisions within a day have happened. | The collector accepts revisions; checked 3 times a day (D10) |
| Dealer rates and timing | Partly. The rates cover small and 10-tola bars (ARY and Simba); 12:15 was an indicative repost; real changes at 14:24 and 17:59; staff set them by hand in counter hours. | Indicative entries ignored; counter-hours calendar (Design §1.3, §2.1) |
| Dealer ARY packing charges | Confirmed | Plan 1.2 |
| sarafa.pk API | Prices confirmed. The rate is **a formula** (version tag, −0.61% adjustment, no timestamp, no bid/ask). | **Dropped** (D1, D11, D13) |
| gold.pk and goldpricez forbid scraping | goldpricez confirmed; gold.pk blocks automation | Permission requests (D13) |
| TA-Lib, pandas-ta, MCP SDK, Tailscale, Telegram, OpenTimestamps | Confirmed, with caveats: TA-Lib needs Python ≥ 3.11; pandas-ta "went paid" is unconfirmed but its provenance is gone; Tailscale is free for non-commercial use. | D24 |
| Claude Code headless facts | Confirmed, with caveats on untrusted folders and silent MCP failures | Design §7 |
| WebFetch/WebSearch scoping | **WebSearch can't** be limited to domains | No open web in v1 (D21) |
| Consumer Terms financial and automation clauses | Confirmed; automated use is a grey zone outside documented script use | D20, D22 |

## 2. Round 1 critiques: resolutions

### Simulation realism

| Finding | Severity | Resolution |
| --- | --- | --- |
| Stale fills at the "latest stored rate" | High | **Rate in force confirmed by a fresh fetch after the order**, plus a next-change shadow, entry limits and a drift guard (D2, Design §2.1). The round 2 re-check showed v0.2's "next changed quote only" rule was itself wrong; see §3. |
| Your delay not modelled | High | Delay tracks; the next-day track counts (D6) |
| No "available-at" time | High | Bitemporal store; as-of reads everywhere (Design §1.1) |
| Frankfurter blend and FX definitions fake the lag | High | GLD-implied LBMA PM; dated M2M PDFs (Design §6.1) |
| Lag study confounds gold and FX; regime breaks | High | Separate gold and FX terms; break tests; pre-registration (Design §6.2) |
| Zero weight can't be enforced on an AI | High | Evidence and opinions separated; opinions hidden until earned; lag-coincident calls tagged; the residual limit put to you (D14) |
| AVOID and "no call" undefined; selective calling | High | Calls by account state, with baselines; "no call" removed (D7, D8, Design §2.4, §4) |
| Overlapping calls aren't independent | High | Independent-window counts; timeline revised (Plan §3, Design §5) |
| Shrinkage rewards drift; k too small | Medium | Shrink the excess over a baseline; k by empirical Bayes ≥ 100 (Design §5) |
| Optional stopping | Medium | Dependence-aware sequential test with false-discovery control (D15) |
| Calibration with small samples; target/stop geometry | Medium | Platt before isotonic; barrier baseline; unshrunk check for "proved" (Design §4–5) |
| Deflated Sharpe has no power | Medium | Forward live shadow tests; inconclusive → reject (D15) |
| After-sale max/min is noise | Medium | Fixed-horizon returns, compared with the random-walk expectation (Design §4) |
| Scoring of amended limits | Medium | Original terms; amendments scored against not amending (Design §4) |
| Marking basis; benchmark affordability; skill null | Medium/Low | Marked at bid; cash for one 2-tola bar; random-timing null; per-season benchmark (D5, Design §2.7) |
| Packing per bar | Medium | Least-packing split; whole bars (D4) |
| Spread from one calm-period dealer | Medium | 1.5× and 2× cost views (D3) |
| ±3% parity band | High/Medium | Replaced by gross-error checks only; parity is never a gate. **Round 2 found v0.2's replacement still gated; fixed in v0.3** (§3). |
| Gap-through; calendar horizons | Medium | Gap fills; session-based horizons (Design §1.3, §2.5) |
| Lead-selected agent samples | Medium | Every analyst runs at every daily review; leave-one-out scoring (Design §5) |
| Survivorship and splices | Medium | Missing data recorded; splices logged; instruments never pooled (Design §6.1) |
| Model and version confounds | Low | Versions in every record; model-retirement procedure (Design §3, §7.3) |

### Coverage of the requirements

| Finding | Severity | Resolution |
| --- | --- | --- |
| No source for the association rate; typed prices | High | D12; typed numbers never used (D9, D26) |
| Improvised trades and "no call" escape the record | High | D8 |
| "Came true" and "proved itself" undefined | High | D7 |
| R§5 driver learning missing | High | Driver study (Design §6.4) |
| Statuses redefine "confirmed" | Medium | D9, flagged as an exception to R§1's wording |
| Exit rules not machine-readable; early exit has no outcome | Medium | Schema (Design §2.5); outcome added (D8) |
| Follow every *signal* | Medium | Analysts' own forecasts scored at every review (Design §5) |
| Testing playbook changes | Medium | Forward-only live shadow (D15) |
| Package list incomplete | Medium | D24 table; full locked list before install |
| Missing credentials; WGC manual path | Medium | D27; WGC dropped; central-bank buying from news or IMF (D11) |
| Open web reads forbidden sites | Medium | No open web in v1 (D21) |
| "Research, not advice" presentation | Medium | D19; Usage Policy cited (Plan 1.5) |
| R§2 "24/7" runtime change not put to you | Medium | D20 |
| Decision format; hidden parameters | Medium | v0.3: full format for every decision; parameters in D15 |
| No world-gold backup, open-market source or backup destination | Low | D11, D28 |
| Asymmetry as a pass condition | Low | Reported, not required (D15) |
| Lessons for subagents; fixed workflow; model IDs | Low | Design §5, §7. The daily-review structure is put to you as a departure in D20. |

### Operations and security

| Finding | Severity | Resolution |
| --- | --- | --- |
| Machine-wide lockdown breaks your interactive Claude Code | High | Private policy view per agent unit (Design §7.2) |
| Claude's user can write the database | High | Separate ledger service; empty-environment relay (Design §3, §7.2) |
| OAuth token visible to Claude | High | Can't be hidden from Claude Code itself. Mitigated: no `/proc` or home reads; egress only to Anthropic; redaction (Design §7) |
| Web text persists, reaches private IPs or your phone | High | No open web; lessons vetoable; private ranges denied; text sanitised (Design §7.4) |
| Auth failures treated as "try later" | High | Unknown error classes are terminal; alerts; token expiry reminders (Design §7.3) |
| No outside heartbeat | High | D28 (a: the device polls; b: healthchecks.io) |
| Many writers fork the chain | High | Single writer; UNIQUE seq and prev_hash (Design §3) |
| Backups undefined | High | D28, Design §8 |
| Witness editable from the VPS | Medium | Off-box record of chain heads; OpenTimestamps (Design §3) |
| Saturday freshness; daylight saving | Medium | Per-market calendars (Design §1.3) |
| Reboot catch-up backdates | Medium | Late and missed checks recorded honestly (Design §8) |
| Hung jobs, timer drift, crash loops | Medium | Design §8 |
| Overlapping or half-finished sessions | Medium | Lock; timeouts; reconciliation (Design §7.1) |
| Governor blind to usage | Medium | Reads rate-limit events; share cap (D22) |
| Version pin not enforced; model aliases | Medium | Design §7.3 |
| Disk growth | Medium | Design §1.4 |
| Clock sync | Medium | Design §1.3 |
| Tailscale defaults; key expiry | Medium | D25, Design §8 |
| Migrations versus write-once records | Medium | Design §3, §8 |
| Supply chain; `.claude/` is executable config | Medium | D23, D24, Design §8 |
| Telegram open to anyone; typed prices | Medium | Owner's chat only; status, pause, resume, veto and start-season commands; never prices (D26) |

## 3. Re-check of v0.2 (round 2): resolutions in v0.3

| Finding | Severity | Resolution in v0.3 |
| --- | --- | --- |
| **The sanity band still gated lag events.** A 0.5–0.8% band around parity plus premium, and a parity-based stuck-quote check, made lagging quotes unverified. | High | Status now depends only on **gross errors**: a ±10% bound and a 3% change-consistency check. The parity gap and basis differences are flags only (Design §1.2, D9). |
| **The 30-result gate could never open.** Recency-weighted counts cap at about 20 with a 90-day half-life. | High | Counts are never recency-weighted; recency applies inside estimates only. A power test is added: a skilled agent must be admitted within 12 months in ≥ 50% of runs (Design §5, D15). |
| **Dealer freshness ambiguous** (manual repricing); no USD/PKR freshness; intraday FX trigger impossible | High | Freshness = fetched within 35 min and the counter open; an unchanged rate is in force. USD/PKR uses the previous day until today's is posted. Intraday FX trigger dropped (Design §1.3, D9, D15). |
| **Next-change fills changed R§3's "rate in force"** without asking; they also collapsed the delay shadows | High | New **D2**: rate in force (official) + next change (shadow). Delay shadows defined on the rate in force (Design §2.1, §2.6). |
| **D7 and D15 not in decision format; jargon; return hurdle beyond R§1 not flagged** | High | Full format with options; plain-English column; D7 option (c) flagged as adding a hurdle; glossary added |
| Fill ignores entry condition and validity; no drift guard | Medium | Design §2.1, D2 |
| Calls while fully invested conflict with mandatory BUY/AVOID | Medium | Calls by account state: HOLD/EXIT while holding; contradictions defined; unaffordable BUY = not filled (Design §2.4, D8) |
| Interim fill model underspecified | Medium | Association − Rs 1,436 / − Rs 3,936, labelled computed; source switches only when flat (D1, Design §2.2) |
| No exit-rule schema; series and side unnamed | Medium | Design §2.5 |
| Backups and heartbeat contradictions under D28(b) | Medium | Pull under (a), write-only push under (b); credentials listed (D27, D28, Design §8) |
| Association source not concrete; inconsistent permission standard | Medium | One rule for all sources (D11); named feeds and coverage rule (D12) |
| Lessons approval adds a dependency on you; no approval channel | Medium | New **D16**: grader + 3-day veto by Telegram (D26 commands) |
| Playbook A/B has no stopping rule or budget | Medium | 6–12 weeks, 80% rule, inconclusive → reject; budget in D22 |
| Model retirement and unknown errors | Medium | Unknown classes terminal; 4-week parallel shadow; segmented scores (Design §7.3, D22) |
| "Proved itself" gaps | Medium | Unshrunk calibration; came-true rates against baselines; next-day track; one-sided test (D7, Design §4) |
| Lag data availability unverified; no pre-registration | Medium | **M2M archive verified back to June 2020**; pre-registration before Season 1; earliest pass about 8–15 months (Design §6) |
| Central-bank buying uncovered | Medium | News, or IMF reserves if approved (D11) |
| Sources lack terms and cost | Medium | D11 table with terms, cost and status |
| D15 (blown account) arithmetic wrong | Medium | Corrected affordability table (D17) |
| Horizons, stress, delay track and polling inconsistent | Low | One set: 12 sessions; 1.5× total cost; next-day track counts; dealer polled every 30 min (Design §4, D10) |
| "Verified" impossible for single-source fill series | Low | "First usable quote" wording; single-source usable (D9) |
| Usage Policy not cited; D6 wording reads like an instruction | Low | Plan 1.5; D6 reworded |
| Research 05 missing packages; dashboard framework not offered | Low | D24 table and framework options; research 05 updated |
| Missing ops details (auto memory, subagent tool, egress, credential wrapper, deploy steps, retries, policy hash) | Low | Design §3, §7, §8 |
| Benchmark across seasons | Low | Resets each season; per-season and cumulative shown (D5) |
| Review-record bookkeeping | Low | This file rewritten; full findings saved; counts corrected |
| Research files contain superseded advice | Low | Superseded notes added at the top of each research file |

## 4. Final check of v0.3 (round 3): resolutions in v0.4

| Finding | Severity | Resolution in v0.4 |
| --- | --- | --- |
| **The stand-in could invent the lag edge.** The association-based "rate in force" stays fixed all afternoon while the agent watches world gold; *a* and *b* came from a 13:30-vs-17:59 snapshot. | High | Stand-in fills only at the next announcement; stops evaluated only at announcements; stand-in periods excluded from lag and gate evidence; snapshot caveat stated, with re-measurement. **And** D1 now recommends the dealer's published file under the practical rule (D11 ii), so the stand-in is a fallback only (Design §2.1–2.2, D1, D11). |
| **The 2-hour guard contradicted** queued orders, limit entries, delay tracks and the "BUY pending" state, and the 1% guard could block exits | High | Guards apply only to market buys, and the price guard is one-sided; **exits are never blocked**; buys decided off-hours become re-decisions at opening; limit entries are governed by limit and validity; delay tracks are exempt from the age guard; KEEP/CANCEL added for a pending BUY (Design §2.1, §2.4, §2.6, D2, D8) |
| **"Admitted within 12 months" was unsupported**; weight after gating and the calibration switch weren't explained | High | Research 06 simulation: about 1 year for a good edge, 1½–2 for a modest one, 3+ for a weak one. Fixed check points with alpha spending; only pre-registered forecasts tested; the effect of shrinkage stated plainly; isotonic calibration only at `n_ind` ≥ 100; phase 4 now *measures* time-to-gate rather than asserting it (Plan §3, D15, Design §5) |
| **Error checks blocked FX shocks and premium regimes** | High | Overrides: a second local source moving the same way, or a confirming re-fetch; reference parity is the nearer of interbank and open-market; "last usable value" defined; exits on flagged data still work, with an alert (Design §1.2, D9) |
| **"Proved itself" mixed tracks**: option (b) silently carried a cost and delay hurdle; no margin; criterion 3 had no test; calibration pass undefined | High | Accuracy criteria use the official track at 1× cost; only (c)'s money test uses next-day at 1.5×, with a stated margin; tests and levels given; calibration pass defined (Design §4, D6, D7) |
| Review timing at the edge of data availability; association polling vs the 15:30 cut-off | Medium | Review starts when the data are in, by 16:30 at the latest; association feeds polled every 15 min, 13:00–15:30 (Design §1.3, D10) |
| R§4 idea 2 untestable as an entry; trading test not flagged as an added hurdle | Medium | Predictive test required (R§4's own question); trading-value test optional and flagged; idea 2 tested as exit timing; lag only on dealer data (Design §6.3, D15) |
| D28 gaps: unwatched watcher; no verifier host under (b); credentials; retention; ntfy unapproved | Medium | VPS watches the device; GitHub Actions verifier; credentials listed; lifecycle rule; ntfy in D11 (Design §8, D27, D28) |
| D5(b) arithmetic wrong | Medium | Corrected: Rs 846,872 buys the 2-tola bar with Rs 372 to spare, but that's fragile |
| D11's rule contradicted the dealer's treatment | Medium | Rule put to you as (i) strict or (ii) practical; D1 follows from it |
| Playbook test bar (80%) too loose; not paired | Medium | Paired, one look at 12 weeks, ≥ 95% (Design §5, D15) |
| Lessons bypassed suggestion 5 | Medium | Provisional adoption, scored forward against "no lesson", automatic expiry, applied to both arms of any test; flagged as options (D16, Design §5) |
| Veto and season commands inconsistent | Medium | `veto <change id>` for lessons and playbooks; `start season` in Design §8 |
| R§6 call confidence not calibrated (only P(E)) | Medium | Confidence = probability the call comes true; calibrated, with a baseline (Design §3–4) |
| Prediction-record schema missing | Medium | Full field table (Design §3) |
| Phase-4 false-admission bar inconsistent with the 10% false-discovery rate | Medium | "Any random agent in ≤ 10% of runs" (Design §5) |
| `indicative` treated as a usable feature flag | Medium | Now a fault flag: never a posting, never fills (Design §1.1) |
| Decision format gaps; parameters only in DESIGN; SBP content check missing | Medium | "Now" added to D14, D16, D18 and D26; alternatives in D11 and D27; parameters moved into D15; content-type and PDF-signature check (Design §1.1) |

## 5. Gate check of v0.4 (round 4): fixes

| Finding | Fix |
| --- | --- |
| The persistence override let a repeated unit error (−14%) through | Persistence now clears only small jump failures inside ±10%. A wide-bound failure needs an independent explanation: another local source, or an FX move (Design §1.2, D9). |
| Same-day SBP FX required on Saturdays, when there's no SBP file | SBP is required only on SBP business days; otherwise the previous day's FX, flagged (Design §1.3, Plan 2.5, D10) |
| Under the stand-in, the 2-hour guard refused every market buy | The age is measured from the data the decision used; agents can't earn weight while the stand-in runs, now stated in D1(b) (Design §2.1) |
| The clock guard could block exits | Only entries are refused; exits fill flagged `clock_suspect` (Design §1.3, D15) |
| "Unverified → no new decisions" left overnight sessions unable to exit | Only new entries are barred; HOLD/EXIT are still allowed; a closed counter is `market_closed`, not a fault (Design §1.2) |
| Stale "pass rule 2" reference | Now "pass rules (i) and (ii)" (Design §6.2) |
| "1–2 years" in D15 against "1½–2 years" elsewhere | Corrected (D15) |

## 6. Your answers and new research (27 Oct): what changed

| Input | Change |
| --- | --- |
| You're in **Karachi**, where purchases are at the **association rate** about 99% of the time, plus packing. In fast markets jewellers deviate by up to about **Rs 5,000 per tola**. | The fill price is now the association rate, with a stale-rate adjustment only ever against us (capped at Rs 5,000 per tola). The cost model is back to your Rs 2,000 packing, per bar. The Islamabad dealer is reference only. The lag study runs on the association rate. (PLAN 1.1, 1.2, D1–D3, D5, D9–D13, D15, D17; DESIGN §1.3, §2.1–2.2, §6) |
| **Nobody is contacted** | All permission and export requests dropped; the practical automated-use rule (D11 ii) is the only workable one |
| **No always-on device** | D28: GitHub Actions pulls encrypted backups through Tailscale, and healthchecks.io watches both sides. $0, one new account. (Research 07, DESIGN §8) |
| Research 07 | No permitted Karachi bar-price feed exists. arygold.com is a digital product returning zeros, so it's rejected. The association rate is confirmed in Business Recorder RSS (16:01), ARY News (16:49) and APP RSS (17:36) on 27 Oct. ARY's feeds are disallowed by its robots.txt, so only its article pages are used. |
| 20x plan; full-OS VPS | Noted in 4.0. Two items are still open there. |
