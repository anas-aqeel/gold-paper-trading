# Market voices for gold (research, 7 Nov 2026; the owner approves the list before any collector is built)

Status: shortlist approved and Kitco used in private testing (7 Nov 2026); collectors built (the Reuters poll, BMI and
Mamsa are found by search; Kitco text kept 30 days; Polymarket dropped, see §6); call scoring comes with the voices
specialist.

**Prediction-market odds (a voice, not our `bracket_odds` tool).** Kalshi and Polymarket sell contracts that pay $1 if gold settles inside a price band (the "bracket") or above a set price. The contract's price, between 0 and 1, is the crowd's probability for that outcome. You get a bracket's odds by subtracting neighbouring "above $X" prices. Today on Kalshi, for the 9 Nov close, "above $4,075" trades at about 0.525 and "above $4,155" at about 0.10, so $4,075–4,155 has about a 42% chance. Real money is at stake and every contract settles, so the odds are honest and can be scored. The gold markets are small, though (Polymarket monthly markets trade $5–18k), so they count as one input, not the answer.

## 1. Summary
1. The most useful voices are the ones that get scored: the LBMA annual survey (28 named gold analysts, judged every January) and the Polymarket and Kalshi gold markets.
2. LBMA gives us a base rate. Its consensus is about 1% off over decades but about 9% off in a typical year, and only about a third of analysts beat it.
3. The best dated 2026 calls came from Rhona O'Connell (StoneX: about $4,000 at year-end), CPM Group (its $3,975 and $3,800 downside levels were hit), Bart Melek (TD: below $3,900, a leg that has been hit) and Adam Hamilton (called the January top; his $4,045 target was hit on 24 Jun).
4. The easiest to capture are full-text feeds: Saxo (Ole Hansen, on positioning and drivers), CPM's Substack, and Marc Chandler and Robin Brooks on the dollar and the Fed.
5. Big banks (J.P. Morgan, Goldman, UBS, ING, Citi) stayed too bullish in 2026 and cut their forecasts only after the price fell. Treat them as mood, not signals.
6. Pakistan has no credible free gold forecaster. Local voices matter for the rupee half of the tola price: BMI (forecast 278, actual 276.71), Faisal Mamsa/Tresmark, and Business Recorder for daily tola rates.
7. Crypto voices (Hayes, Woo) are mostly skipped because they focus on Bitcoin and have no gold record. The only crypto–gold link worth keeping is liquidity (McGlone, Howell), and both of those are weak or paywalled. For stocks, Yardeni gives dated gold targets but is a structural bull.
8. Kitco is the one free route to many interviewed analysts and to the weekly Wall Street/Main Street poll. Its terms (§7.2) forbid robots, so this needs your decision.
9. Not usable now: X/Twitter (login), paid Telegram/WhatsApp/Discord groups, client-only bank research, and five sites that return 403 from here.
10. The agent stores every dated call, scores it when its horizon ends, and lets the scores set each voice's weight, not its fame.

## 2. Shortlist
| Voice | Platform | Focus | Why it helps gold | Track record (evidence) | Capture route | Reachable from here | Cost / terms |
|---|---|---|---|---|---|---|---|
| LBMA Forecast Survey (28 named analysts, incl. Shiels, O'Connell, Melek, CPM, Norman) | lbma.org.uk | gold | Scored every year; the consensus is our base rate and ranks each analyst | Winners: 2022 Shiels $1,800 vs $1,800.09; 2023 Ikemizu $1,950 vs $1,940.54; 2024 Schieven $2,170 vs $2,386.20; 2025 Okui $2,925 vs $3,431.54 (lbma.org.uk/articles/…winners…). About 34% of analysts beat the median; direction was right 89% of the time in bull years and 57% in other years (https://www.lbma.org.uk/alchemist/issue-118/forecast-survey-unearthing-the-wisdom-in-the-crowd) | HTML https://www.lbma.org.uk/forecast-survey-2026/analysts-forecasts each January (1.4 MB), the August snapshot, and the January winners article | yes | free; © LBMA, "personal information only, not advice" |
| Polymarket gold markets | Polymarket gamma API | gold | Money-weighted odds on gold levels by month and year-end | Scored by settlement. 7 Nov: P(high ≥ $4,500 by 31 Dec) ≈ 0.495; P(low ≤ $3,500) ≈ 0.085; November ≥ $4,300 = 0.40. Thin volume | JSON https://gamma-api.polymarket.com/events?closed=false&tag_slug=gold (no key) | yes | free; terms not checked |
| Kalshi gold daily (KXGOLDD) | Kalshi API | gold | A ladder of "above $X" contracts gives an implied price distribution (bracket odds) | Scored by settlement. 20 strikes for 9 Nov; T4075 bid/ask 0.51/0.54. One-day horizon only | JSON https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXGOLDD&status=open | yes | free; terms not checked |
| Ole Hansen, Saxo Bank | home.saxo official RSS | gold, macro | Weekly commodities note, gold notes, COT positioning, real yields, ETF flows | Bullish lean. "$5,000 reasonable" (Jan 2026, hit); "$6,000 in coming quarters" (16 Mar, missed) (https://www.home.saxo/en-gb/content/articles/commodities/gold-update---gold-pauses-above-usd-5000-as-energy-shock--clouds-the-global-outlook-16032026). Give his targets low weight | RSS https://www.home.saxo/insights/content-hub/rss/articles (full text, filter by author; 50 items cover about 10 days) | yes | free; Saxo labels it marketing, not advice |
| CPM Group (Christian, Savant) | Substack | gold | Frequent dated support and downside levels; investment-demand data | Its $3,975 short-term target was hit in Jul 2026 (https://www.kitco.com/opinion/2026-07-17/gold-and-silver-just-hit-cpms-targets-why-further-declines-may-be-next); the Oct "$3,800 not ruled out" call was hit on 30 Oct; LBMA 2026 forecast of $4,460 is among the closest; 3rd in LBMA 2022. Long-run bull lean | RSS https://cpmgroup.substack.com/feed (full text; some posts are teasers) | yes | free; Substack terms |
| Reuters quarterly gold poll | Profit/Pakistan Today (Reuters copy) | gold | Dated consensus of about 30 analysts each quarter, which we can score | 2026 median: $4,746.50 (Feb), $4,916 (Apr), $4,509 (Jul), $4,495 (Oct). The April raise came just before the worst quarter since 2013, so it lags the price (https://www.kitco.com/news/off-the-wire/2026-07-29/gold-forecasts-fall-central-bank-buying-expected-cushion-retreat) | Public article in the last week of Jan, Apr, Jul and Oct, found by search (e.g. https://profit.pakistantoday.com.pk/2026/02/05/analysts-ramp-up-gold-forecasts-as-global-uncertainties-mount) | yes | free; Reuters syndicated copy; Profit terms not checked |
| Adam Hamilton, Zeal LLC | blog | gold | Weekly dated essays: gold vs its 200-day average, futures positioning, ETF flows, the dollar | On 29 Jan 2026 (record close) he called a "speculative mania". On 6 Feb he forecast a fall of 25% or more to about $4,045 (https://www.zealllc.com/2026/gldextdd.htm). The first close below $4,000 came on 24 Jun (https://www.thenews.pk/story/1422302-gold-falls-under-4000-on-prospect-of-higher-us-interest-rates). Sells newsletters; long-run bull | Public page https://www.zealllc.com/ (dated essay list; decode as Latin-1) | yes | free; terms not checked |
| Marc Chandler | Marc to Market blog | macro | Daily full-text notes on the dollar, the Fed and yields, gold's main near-term drivers | No scorecard; his calls are dated and can be checked. Long-term dollar bear, so discount his long-horizon dollar calls | Atom https://www.marctomarket.com/feeds/posts/default (~500 KB) | yes | free; terms not checked |
| Robin Brooks (ex-IIF chief economist) | Substack | macro | Daily notes on the dollar, emerging-market FX and yields, with gold notes | No scorecard; dated posts (e.g. "Markets After the Blue Wave", on gold's +3%) | RSS https://robinjbrooks.substack.com/feed (full text) | yes | free; Substack terms |
| Bart Melek, TD Securities | Kitco interviews; Reuters quotes | gold | Dated level-and-timing calls tied to the Fed, oil and inflation | On 29 Jun 2026, at $4,022, he said below $3,900 this year, then above $5,300 in 2027 (https://www.kitco.com/news/article/2026-06-29/gold-will-fall-below-3900-year-rallying-5300-2027-tds-bart-melek). The first leg was hit on 30 Oct ($3,875) | No route of his own (TD's insights page names no authors; its last commodities note was 15 Sep). Via Kitco, or Reuters quotes in the Business Recorder RSS | partly | free secondhand |
| Rhona O'Connell, StoneX | LBMA page; Kitco quarterly interviews | gold | Physical market and central banks; explicit year-end calls; not a perma-bull | On 10 Jul 2026 she said gold would end the year near $4,000 (https://www.kitco.com/news/article/2026-07-10/gold-likely-finishes-2026-near-4000oz-silver-between-55-60oz-stonex-q3); spot was $3,875 on 30 Oct and ~$4,088 on 5 Nov. LBMA 2026 forecast $4,380 | LBMA analyst page; Kitco. stonex.com returns a Cloudflare 403 here | retest from VPS | free; StoneX bars copying without consent |
| Kitco: weekly Wall St/Main St survey plus Kitco NEWS interview feed | kitco.com; Buzzsprout RSS | gold, mixed | Weekly direction calls from about 15 named analysts plus a retail poll; daily interviews reach McGlone, Lundin, Alden, Boockvar and others | Kitco does not score the survey. Three weeks checked pointed both ways, so no contrarian edge is shown; it needs 52 weeks of our own scoring. Guests lean bullish (dealers, miners) | Survey: the Friday article, found by search. Interviews: RSS https://rss.buzzsprout.com/2542243.rss (1.8 MB, fetch daily) | yes (terms block automation) | free; Terms §7.2 bar robots and data-mining, §8 bars copying: **owner decision** |
| ING THINK (Ewa Manthey; FX and rates teams) | think.ing.com | macro, gold | Free daily notes on the Fed, dollar and yields; monthly gold note | Its gold forecasts lag the price. May: "$5,000 within reach by year-end" (missed). On 24 Jun it cut its forecasts the same day gold broke $4,000 (https://www.kitco.com/news/article/2026-06-24/ing-cuts-gold-and-silver-forecasts-rising-yields-and-stronger-dollar-weigh) | RSS https://think.ing.com/rss/ (titles only; the article page has the text and author) | yes (503 on earlier days) | free; terms not checked |
| BMI (Fitch Solutions) rupee forecast, via Nukta | nukta.com | pakistan | The rupee is one of the two factors in the PKR-per-tola price | On 10 Sep 2026 it forecast ~278 PKR/USD through end-2026 (revised from 288); actual 276.71 on 4 Nov. The closest rupee call found | Public article pages, found by search; no RSS | yes | free; terms not checked |
| Faisal Mamsa / Tresmark | Dawn columns; The News weekly rupee outlook | pakistan | Rupee outlook and the State Bank's exchange-rate regime; weekly dated rupee direction | His 29 Dec 2025 column called a firmer rupee most likely (https://www.dawn.com/news/1963885): right (~280 to 276.71). Tresmark's numeric ranges ran too weak (282–284 by June vs ~279) | https://www.dawn.com/authors/12060/faisal-mamsa, https://www.dawn.com/feeds/business, thenews.pk print pages (found by search) | yes | free; Mamsa writes rarely (last column 2 Feb 2026); terms not checked |
| Business Recorder bullion feed | brecorder.com RSS | pakistan, gold | Daily local tola rates (Sarafa association) plus Reuters gold reports quoting Hansen, Waterer, Rodda and Kedia. The fallback if Kitco is ruled out | News only; no forecasts of its own | RSS https://www.brecorder.com/feeds/markets/bullion-rate | yes | free; terms not checked |

**Bench (mood only, biased):**
- J.P. Morgan gold page (https://www.jpmorgan.com/insights/global-research/commodities/gold-prices): the bullish bank anchor. Its 2026 average forecast was $5,243 as of 9 Jun, against spot near $4,000.
- McGlone (Bloomberg Intelligence): the bearish counterweight; reachable only through Kitco.
- Yardeni QuickTakes (https://yardeniquicktakes.com/feed/): a structural bull.
- Goldman, Citi and Macquarie, seen secondhand via https://investinglive.com/feed/: the feed covers about 17 hours, so poll it several times a day.

**Skipped (reachable but not useful):**
- Topline: its rupee calls ran too weak.
- Metals Daily as a voice: headlines have no dates, and Norman's numbers come through LBMA.
- WGC: driver data, not forecasts; move it to the news/data area.
- Incrementum: feed stale since 2018.
- Investing.com feed: titles only.
- Hayes, Woo: Bitcoin-centric, no gold record.
- Schiff, Tavi Costa: perma-bulls; Costa's feed has teasers only.

## 3. Not reachable now
- **X/Twitter accounts** (MetalsDaily, McGlone, most traders): login wall. Unlocked by: a paid X API (your decision).
- **Paid Telegram, WhatsApp groups, members-only Discord**: need membership. Unlocked by: nothing within the no-accounts rule.
- **Client research** (Citi, Macquarie, Goldman, Bloomberg Intelligence; Tresmark client notes): paid. Unlocked by: a subscription. The free secondhand routes above cover the headline calls.
- **Metals Focus Precious Metals Weekly**: email sign-up. Unlocked by: an account.
- **WGC full research text**: free registration. Unlocked by: an account. The visible part plus press releases are enough.
- **Paywalled Substacks**: Capital Wars (Howell), Tavi Costa, Yardeni webcasts. Unlocked by: subscriptions.
- **403 from this host**: StoneX, Goldman Sachs, MKS PAMP (Shiels), Lyn Alden, McClellan (mcoscillator.com), FXStreet. Unlocked by: one fetch from the VPS. If it is still 403 there, the source stays out.
- **reuters.com**: our fetch tool refused it. Not needed, because Profit and Business Recorder carry the copy.
- **Kitco**: reachable, but its terms bar robots. Unlocked by: your decision or Kitco's written permission.

## 4. Retest from the VPS
One fetch each, with our real user agent. Record the status. A 401, 403 or bot check means the source stays paused: no retries and no workarounds.

Blocked or unreliable here:
- https://www.stonex.com/en-gb/insights/
- https://www.goldmansachs.com/insights/articles/gold-forecast-to-rise-by-the-middle-of-2026
- https://www.mkspamp.com/
- https://www.lynalden.com/
- https://www.mcoscillator.com/
- https://think.ing.com/tags/tag/Gold/

Not yet tested:
- https://www.youtube.com/feeds/videos.xml?channel_id=UC_x5XG1OV2P6uZZ5FSM9Ttw: this only tests whether YouTube channel RSS works from the VPS. Do not plan on YouTube until it does. The YouTube/podcast candidates after Bloomberg Surveillance were cut from my inputs and were not reviewed.
- One `podcast:transcript` URL taken from https://rss.buzzsprout.com/2542243.rss, to check whether the cut at 99,999 bytes is our fetcher's limit or Buzzsprout's. Only if Kitco is cleared.
- https://profit.pakistantoday.com.pk/feed/: a guessed WordPress path. If it works, it replaces searching for the quarterly Reuters poll.
- https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXFED&status=open: Fed-decision odds; the ticker is from memory, so confirm it.

Already working here; confirm from the real IP:
- https://www.lbma.org.uk/forecast-survey-2026/analysts-forecasts
- https://gamma-api.polymarket.com/events?closed=false&tag_slug=gold
- https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXGOLDD&status=open
- https://www.home.saxo/insights/content-hub/rss/articles
- https://cpmgroup.substack.com/feed
- https://www.zealllc.com/
- https://www.marctomarket.com/feeds/posts/default
- https://robinjbrooks.substack.com/feed
- https://think.ing.com/rss/
- https://investinglive.com/feed/
- https://www.brecorder.com/feeds/markets/bullion-rate
- https://www.dawn.com/feeds/business

## 5. How the agent would use them
Every dated statement becomes one record with these fields:
- who said it
- when (UTC)
- the claim, quoted
- direction (up, down or flat)
- horizon (the date by which it should come true)
- level (USD/oz or PKR/USD, as Decimal)
- source URL

When the horizon passes, the agent checks the record against the actual LBMA or spot price, or the rupee close, and marks it hit or miss with its error. Each voice builds a rolling hit rate and average error, and that score sets its weight. LBMA analysts start from their multi-year LBMA error. New voices start near zero. Known perma-bulls are tagged, so a bullish call from them counts for little. Prediction-market odds are stored as probabilities and scored the same way (Brier score). The LBMA quartile rule applies only after the direction is judged right. Sources without dated calls (Chandler, Brooks, the Kitco interviews, Business Recorder quotes) feed only a daily mood count, the share of bullish, bearish and neutral voices. That count can confirm or contradict a decision but never triggers a trade on its own.

## 6. Retest from the VPS (7 Nov, one fetch each)
- Reachable from the VPS: Goldman Sachs article (403 here), ING gold tag page, LBMA survey, Kalshi KXGOLDD, Saxo RSS,
  CPM Substack, Zeal, Marc to Market, Robin Brooks, ING RSS, investinglive, Business Recorder bullion, Dawn business.
- Blocked from the VPS too (stay out): StoneX, MKS PAMP, Lyn Alden, McClellan (403 / Cloudflare / Akamai).
- Retried 08:15 UTC: Kalshi KXFED works (ticker confirmed). Polymarket's gamma API reset the connection again, so it
  is not collected. YouTube channel RSS answered 404 on a known channel and Profit has no feed (/feed is a 404 page):
  both out.
