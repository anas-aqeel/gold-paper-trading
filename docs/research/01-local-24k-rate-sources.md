# Research 01: The Pakistani 24K per-tola rate

> **Superseded in part by PLAN v0.3** (see [review](../review/2026-10-26-verification-and-critique.md)):
> - **sarafa.pk** turned out to return a *formula* (`calculation_version`, −0.61% adjustment, no timestamp, no bid/ask), not a market quote. It is dropped as a fill price and as lag-study data.
> - The dealer's rates cover small and 10-tola bars (ARY and Simba alike). They're set by hand during counter hours (about 14:00–21:30 PKT). The 12:15 entry was an indicative repost.
> - The **±3% parity check** is replaced by gross-error checks only; parity never blocks a value (PLAN D9).
> - **Telegram "confirm a rate"** is dropped: typed numbers are never used (PLAN D9, D26).
> - The association rate can occasionally be revised within a day.
> - **Dealer rates file:** PLAN v0.4 recommends using it now, at a gentle rate with a courtesy email (D1 a), under the practical automated-use rule (D11 ii): its robots.txt explicitly allows the file and no terms were found. Under the strict rule (D11 i) it waits for written permission.
> - **arygold.com is rejected** (research 07): even during business hours it returns zeros, and it prices ARY's digital "Book Gold" product, not physical bars.
> - **27 Oct, your answer:** Karachi purchases are at the association rate, so that rate is now the fill price, with a stale-rate adjustment (PLAN D1–D3). The Islamabad dealer is reference only.
> - Current recommendations: PLAN D1, D2, D10, D11, D12, D13.

Researched Oct 26, 2026, between 19:45 and 20:10 UTC, which was around midnight in Pakistan (PKT). This answers open questions 1 and 2 in R§8.

[V] means fetched and seen. [U] means from a search snippet or a secondary source. The key values below were re-checked against the saved raw files.

## Headline: there is no single "24K rate"

On 26 Oct there were at least four different 24K per-tola numbers, about Rs 9,000 apart:

| Kind of rate | Who sets it | Value seen 26 Oct | Moves |
| --- | --- | --- | --- |
| **Association rate** | All Pakistan Sarafa Gems & Jewellers Association (APSGJA) | **Rs 423,436** [V], up Rs 1,400 on the day | **Once a day**, announced around 13:00–14:00 PKT and reported by the news. No change on Sundays or holidays. |
| **Bazaar quotes** | Karachi, Rawalpindi and other bazaars | Karachi bid 419,000 / ask 420,000 (gold.pk, 18:34) [V]; Karachi 414,400 (sarafa.pk, 20:47) [V]; Rawalpindi "Rawa" 414,924 / 413,724 (pakgold, 21:21) [V] | Through the day |
| **Dealer prices for branded bars (ARY, Simba)** | Individual dealers | One Islamabad dealer at 17:59: **small bars sell 422,000 / buy-back 419,500**; **10-tola bar sell 421,000 / buy-back 418,000** [V] | Median 3 updates a day (up to 6), mostly 13:00–21:00 PKT [V] |
| **International parity** (world $/oz × USD/PKR × 0.375) | Calculated | About Rs 416,000–417,000 at interbank USD/PKR [V] | Continuously |

**The association rate is about 1.5% above interbank parity** (+Rs 6,355 on 26 Oct, +Rs 6,505 on 21 Oct). Bazaar and dealer rates sit between −0.6% and +0.9% of parity. The association's premium matches a "$20 premium" plus an open-market dollar. [U] The figures for 21 and 24 Oct come from news reports.

There's no official feed. I found no APSGJA website or API, and no downloadable history from Kaggle, GitHub, the State Bank (SBP) or the Pakistan Bureau of Statistics (PBS). Announcements have been suspended before: in Sept 2023 [V], and [U] in June 2026.

## The real cost of ARY bars differs from the R§3 assumption

One dealer, Gold Silver Studio in Islamabad, publishes its ARY bar terms. They come from its own config file and rates JSON, fetched on 26 Oct [V]:

| Item | Value |
| --- | --- |
| Packing charge per ARY bar | **Rs 2,500** for most sizes; **Rs 2,000** for the 10 g and 1-tola bars; **Rs 0** for the 10-tola bar. Simba bars: Rs 1,200–1,600. |
| Packing on buy-back | Not refunded and not deducted again |
| Spread between sell and buy-back | Small bars Rs 2,500/tola; 10-tola bar Rs 3,000/tola. Median about **Rs 3,000/tola (≈0.7%)** |
| Bar rate versus association rate | The bar sell rate (422,000) was about Rs 1,400 *below* the association rate (423,436) |
| Sizes | ARY Millat: 1 g, 2.5 g, 5 g, half tola, 10 g, 1 tola, 20 g, 2 tola, 1 oz, 50 g, 5 tola, 100 g; plus a 10-tola bar |

**What this means:** buying two 1-tola ARY bars and selling them back at this dealer would cost about Rs 4,000 in packing plus about Rs 5,000 in spread (2 tola × Rs 2,500), roughly **Rs 9,000 per round trip, ≈1.1%**. R§3's mock charges **Rs 2,000 per round trip, ≈0.24%** on 2 tola. Swing trades need to clear the real cost to be worth copying, so decision D3 asks which cost model the mock should use.

ARY itself: arygold.com is ARY's digital "Book gold" app. Its page loads `https://arygold.com/gold_rates.php`, a public JSON file with ask/bid and buying/selling details, but **every value was 0** at about 00:50 PKT [V]. It needs re-checking during PKT business hours. I found no official ARY price list for physical bars; dealers sell the bars.

## Sources and whether automated use is allowed

| Source | Gives | Timestamp | History | Automated use | Reachable |
| --- | --- | --- | --- | --- | --- |
| **APSGJA via news** (24newshd, Business Recorder, Daily Pakistan, APP RSS feed) | Association rate, daily | Article time | News archive only | APP robots.txt allows everything and its RSS works, but the gold tag is sparse. Business Recorder, Dawn and Tribune block curl (403). | Partly |
| **sarafa.pk API** | City bazaar rates (24K, 22K…), silver | Yes | Last 30 days free; **full history only on the Enterprise plan (PKR 1,800/month)** | **The only source that openly licenses programmatic access.** Free: 100 requests/day, one city. Starter: PKR 500/month or PKR 5,000/year, 1,000 requests/day. Needs an account and an API key; payment is manual via NayaPay, SadaPay, Easypaisa or JazzCash. Appears to be run by one person. | Yes |
| **goldsilverstudio.pk** (one dealer) | ARY/Simba bar sell and buy-back, packing, raw gold, intraday history since 8 Aug 2026 | `updatedAt` | Since Aug 2026 (the 8–11 Aug values look wrong) | robots.txt explicitly allows `/api/rates.json`. No ToS found. **That's not a licence, so ask permission.** | Yes |
| **pakgold.net** | Rawalpindi/Islamabad Rawa and TT-bar buy/sell, interbank and open-market USD | Yes | Daily closes "since 2019" | Disclaimer forbids copying or republishing without permission. JSON is blocked. It offers `/llms-full.txt` for AI assistants. **Ask permission.** | Yes |
| **gold.pk** | Karachi bid/ask, citing the Karachi Sarafa Association | Yes | Date picker covering 2021–2026 | ToS: no use "without prior written consent". Blocks curl. **Don't scrape; ask permission.** | Partly |
| **goldpricez.com** | International parity only | Yes | Years | ToS: "Automated extraction, scraping… strictly prohibited." Free API needs registration. | Yes |
| hamariweb, urdupoint, forex.pk | Rate pages | — | — | Block automated requests (403). hamariweb's robots says `ai-train=no`. | No |

## Recommendations

1. **First decide which price the simulation stands for (decision D3).** You'd buy ARY bars, so the realistic price is a dealer's bar sell rate plus packing, and the realistic exit is that dealer's buy-back. The association rate is the headline figure, but nobody trades at exactly it.
2. **Sources, in order of preference:**
   - **Association rate for the record and the lag study:** read daily from news (APP RSS where permitted) or confirmed by you with a one-tap Telegram reply, about 14:30 PKT on Monday to Saturday.
   - **Licensed intraday bazaar rate:** sarafa.pk free tier (about 10–15 calls a day fits inside 100/day). Needs your yes, plus an account and API key that you create.
   - **Realistic bar prices:** ask Gold Silver Studio (or pakgold) by email for written permission to read their rates every 30–60 minutes. If they say no, use your own periodic dealer quote.
   - **Sanity check:** parity from the licensed world-gold and USD/PKR feeds. Any local value more than ±3% away is flagged `unverified`.
3. **History for the lag study:** no licensed long history exists for free. Options:
   - collect from day 1 and wait;
   - sarafa.pk Enterprise for one month (PKR 1,800) for full history;
   - ask gold.pk or pakgold for a one-time history export.
4. **How often to check:**
   - Association rate: about 14:30 and 18:00 PKT, Monday to Saturday.
   - Bazaar or dealer rates: every 30–60 minutes, 12:00–21:00 PKT.
   - Polling more often than every 15 minutes adds nothing.
   - World gold and USD/PKR are polled separately (research 02).

## Still unknown

- Whether ARY's `gold_rates.php` shows live values during PKT business hours. To check once, between 10:00 and 20:00 PKT.
- Whether other dealers charge the same packing as the one dealer seen.
- Whether APSGJA has an official channel, such as WhatsApp, and whether it revises the rate within a day.
- The June 2026 suspension.
- How deep gold.pk's and pakgold's history really goes.

## Links

- APSGJA rate, 26 Oct: https://www.24newshd.tv/26-Oct-2026/gold-price-inches-rs1-400-per-tola-pakistan · https://www.brecorder.com/news/40445978
- Dealer: https://goldsilverstudio.pk/ary-gold-bars.html · https://goldsilverstudio.pk/api/rates.json
- sarafa.pk: https://sarafa.pk/en/developers · https://sarafa.pk/en/pricing
- Others: https://gold.pk/ · https://www.pakgold.net/ · https://goldpricez.com/about/tos · https://arygold.com/gold_rates.php
- Background: https://www.dawn.com/news/1927246/transparency-in-gold-trade-sought (Karachi Bullion Exchange closed since Sept 2024; officials asked for a fixed daily 2 pm announcement) · https://www.brecorder.com/news/amp/40263829 (2023 suspension)
