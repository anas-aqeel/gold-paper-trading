# Research 02: World gold, USD/PKR, macro and news feeds

> **Superseded in part by PLAN v0.3** (see [review](../review/2026-10-26-verification-and-critique.md)):
> - **Frankfurter is not used.** Its XAU/USD is a smoothed blend of central-bank fixings with stale inputs, and its "SBP" USD/PKR is the monthly-published average floating rate, not the M2M rate.
> - History comes instead from the **GLD archive** (LBMA PM implied, 2004 onward) and from **dated SBP M2M PDFs**, verified back to June 2020.
> - SBP posts the M2M file at about 15:15–16:10 PKT, and some days are missing. SBP also posts **ECAP open-market closing-rate PDFs**.
> - gold-api.com has no PKR.
> - Swissquote and World Gold Council are dropped.
> - Current list, with terms and cost: PLAN D11.

Researched Oct 26, 2026, about 19:45–20:10 UTC. [V] means fetched and seen; [U] means docs or search only. Nothing was signed up for.

## Bottom line

- **Both pre-approved sources work** (approved suggestion 9).
  - gold-api.com gives a free, keyless live world gold price. History needs a free account key.
  - The State Bank publishes a daily official USD/PKR rate as a PDF that can be fetched automatically.
- **Free daily gold history back to 2010** exists without a key (Frankfurter), so the daily-level lag study can start immediately. Intraday lag history has to be collected from day 1.
- SBP's HTML pages and EasyData returned Cloudflare 403 from this cloud container. They may work from your VPS; not tested.

## 1. World gold (USD per troy ounce)

| Source | Gives | Freshness | History | Key | Cost | Terms | |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **gold-api.com** `api.gold-api.com/price/XAU` | spot | refreshes every 30 s | `/history` and `/ohlc` need a free key, 10 requests/hour; minute data needs Premium | live: none | free; Premium $10/month | §9 "Commercial use of the API is always permitted"; §4: multiple requests per second may get the IP banned. Run by one person (Adam Fowler); data providers not named. | V |
| **Frankfurter** `api.frankfurter.dev/v2/rates?base=XAU&quotes=USD` | daily XAU/USD blended from central-bank data | daily | **2010 onward** (2010-01-04 = 1100.45) | none | free | MIT code; providers' terms apply | V |
| **SPDR GLD archive** (xlsx) | GLD close, ounces per share, **tonnes held** | daily | 2004 onward | none | free | Personal use OK; no redistribution | V |
| Swissquote public quotes | live bid/ask | live | none | none | free | Undocumented, no terms; could vanish | V |
| Yahoo / yfinance | GC=F, GLD | near live | long | none | free | **ToS bans automated collection** | V |
| Alpha Vantage | spot and daily history | — | — | free key | 25 requests/day | — | V (demo) |
| goldapi.io, metals.dev, metalpriceapi, metals-api | spot | — | limited | key | free tiers to $20/month | — | V (key walls) |
| Twelve Data | XAU/USD only on the $79/month plan | — | — | key | — | — | V (listing) |
| Kitco | — | — | — | — | — | **ToS bans robots and data mining** | V |
| LBMA / ICE IBA official price | — | — | — | licence | paid | Licence required | V |
| FRED gold | **removed in 2022** | — | — | — | — | — | V |

Samples, 26 Oct ≈19:45 UTC:
- gold-api: 4013.80, `updatedAt` 19:45:16Z
- Swissquote: bid 4012.02 / ask 4012.69
- Frankfurter daily: 4021.86
- GLD implied: about 3,999.9 on 23 Oct, with 1,041.65 tonnes held

## 2. USD/PKR

| Source | Gives | Freshness | History | Key | |
| --- | --- | --- | --- | --- | --- |
| **SBP mark-to-market (M2M) PDF** `sbp.org.pk/assets/document/mark-to-market-revaluation-exchange-rate-26-october-2026.pdf` | Official weighted-average closing interbank rate, from brokerage houses | Business days; today's file was posted about **15:47 PKT** | One PDF per day | none | V |
| Frankfurter `providers=SBP` | SBP daily rate | Updated monthly | **2013 onward** | none | V |
| open.er-api.com | daily USD/PKR | Once a day | none | none (attribution; no redistribution) | V |
| fxratesapi.com | near-live PKR | — | 366-day windows | none (terms page unreadable) | V/U |
| fawazahmed0 currency-api | daily, CC0 | Daily | Dated snapshots | none | V |
| SBP HTML pages and EasyData | — | — | long | EasyData needs an account | 403 from here (U) |
| **Open-market rate** (ECAP/FAP, forex.pk) | — | — | — | **No machine-readable source found** (sites 502/403); seen only in news | U |

Samples, 26 Oct:
- SBP M2M: **276.8118**
- open.er-api: 276.94
- fxratesapi: 276.60
- Frankfurter blended: 277.35

Sources differ by about Re 1, so **SBP is the reference**.

## 3. Macro, mood and news

| Driver (approved suggestion 6) | Source | Key | Terms | |
| --- | --- | --- | --- | --- |
| US dollar | FRED `DTWEXBGS` (broad dollar index; weekly, about 1 week behind) | CSV: none; API: free key | Personal use OK | V |
| Fed rates | NY Fed API (effective fed funds 3.88 on 23 Oct; target 3.75–4.00); FRED `DFF` | none | — | V |
| Inflation and real yields | FRED `CPIAUCSL`, `DFII10`, `T10YIE`, `DGS10` | as above | — | V |
| Volatility and mood | FRED `VIXCLS`; alternative.me Crypto Fear & Greed (history from 2018, attribution required) | none | — | V |
| Central-bank buying and ETF flows | WGC Goldhub (**login required, scraping banned**: manual download only); **GLD tonnes held** as a daily automatic proxy | — | — | V |
| Crypto | Coinbase spot; CoinGecko (keyless tier "not suitable for scheduled polling"; free Demo key) | none or free key | attribution | V |
| News | **GDELT DOC 2.0** (free, citation required, ≤1 request per 5 s); RSS from Dawn business, Business Recorder markets, Express Tribune business and Fed monetary press releases | none | Outlets' terms pages unreachable (U); Google News RSS is disallowed by robots.txt, so avoid it | V |
| State Bank decisions | SBP press-release PDFs | none | — | V |
| Calendars | Fed FOMC calendar page; FRED release calendar; BLS CPI schedule (403 from here) | none | — | V/U |
| Import rules and duties; wedding and Eid demand | **No feed.** Tagged from news. Eid dates computed locally; wedding season as a calendar feature | — | — | — |

Two notable news items while researching [V]:
- **SBP raised the policy rate by 50 bps to 12%, effective Oct 27, 2026** (SBP press release PDF, and Dawn at 17:20 PKT).
- The next FOMC meeting is **Oct 27–28**.

The system will record such events as they happen.

## Recommendations

| Need | Primary | Backup | Approval needed |
| --- | --- | --- | --- |
| Live world gold | gold-api.com, polled every 60 s, with `updatedAt` checked | Swissquote bid/ask (unofficial) | Already approved (suggestion 9) |
| Daily gold history (lag study) | Frankfurter XAU/USD from 2010 | GLD implied price from 2004 | Yes (new source) |
| Intraday gold history | Log gold-api ticks ourselves from day 1 | gold-api Premium $10/month for minute history | Premium would be paid |
| USD/PKR | SBP M2M PDF after about 16:00 PKT on business days | open.er-api daily; fxratesapi intraday | backups: yes |
| USD/PKR history | Frankfurter SBP series from 2013, then dated M2M PDFs | — | yes |
| USD/PKR open market | Manual or news-parsed | — | — |
| Macro | FRED CSV (no key) + NY Fed API | FRED API (free key) | FRED key: yes |
| Mood and crypto | Coinbase + alternative.me F&G + FRED VIX | CoinGecko Demo key | key: yes |
| News | GDELT + RSS (Dawn, Business Recorder, Tribune, Fed) + SBP press releases | — | yes |
| ETF flows | GLD tonnes daily | WGC monthly, downloaded by you manually | WGC login: yours |

**Avoid:** Yahoo/yfinance, Kitco and Google News RSS (terms or robots forbid automation); pandas-ta (research 05).
