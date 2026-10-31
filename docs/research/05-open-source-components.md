# Research 05: Open-source building blocks

> **Updated for PLAN v0.3:**
> - The ledger's cost model is now dealer-realistic, with the Rs 2,000 rule as a shadow (D3). It's no longer a fixed Rs 2,000.
> - TA-Lib 0.8.x needs **Python ≥ 3.11** for its bundled wheels.
> - The package table at the end now covers every direct package (D24). The full hash-locked list, including indirect packages, is shown before anything is installed.

Researched Oct 26, 2026. Nothing has been installed.

Repository metadata comes from repos.ecosyste.ms, a GitHub mirror, as of Oct 25, 2026; the GitHub API itself was blocked from the research container. Releases and licences come from PyPI and CRAN, and the licences were checked against the LICENSE files.

## 1. Backtesting and paper engines: write our own small ledger

| Engine | Licence | Latest | Verdict |
| --- | --- | --- | --- |
| backtrader (mementum/backtrader) | GPL-3.0 | 2023 | Effectively unmaintained |
| vectorbt (polakowo/vectorbt) | Apache-2.0 + Commons Clause | Oct 2026 | Good for parameter sweeps, but not OSI-approved, and the PRO version is $25/month |
| nautilus_trader | LGPL-3.0 | Aug 2026 | Production engine; overkill |
| backtesting.py (kernc) | AGPL-3.0 | Jul 2026 | Simplest single-asset API; fine for private research only |
| bt, zipline-reloaded, LEAN | MIT / Apache-2.0 | 2026 | Wrong abstraction or too heavy |

**Verdict.** One asset, long-only spot, a fixed Rs 2,000 per round trip: our own ledger is about 200 lines. It's also easier to make exact (decimals) and hash-chained. A backtest engine could be added later as a research tool only, never as the record.

## 2. Technical analysis and candlesticks

| Library | Licence | Latest | Note |
| --- | --- | --- | --- |
| **TA-Lib** (TA-Lib/ta-lib-python + C library) | BSD-2 / BSD-3 | 0.8.2, Oct 2026 | Reference implementation with 61 candlestick patterns. Linux wheels now bundle the C library. **Recommended.** |
| pandas-ta-classic (xgboosted) | MIT | Sep 2026 | Fork with 62 candlestick patterns; single maintainer. Fallback. |
| **pandas-ta** (twopirllc) | — | — | **Avoid.** Went closed-source in 2025, the repo is gone, and the PyPI owner changed: a supply-chain risk. |
| ta (bukosabino) | MIT | 2023 | Stalled, no candlesticks |
| finta, tulipy | LGPL | dead or archived | No |

Candlesticks need open, high, low and close prices. If the local rate is published once or a few times a day, candlesticks apply mainly to world gold (XAU/USD), with daily local "candles" built from our own intraday observations.

## 3. Econometrics and forecasting

| Library | Licence | Latest | Use |
| --- | --- | --- | --- |
| statsmodels | BSD-3 | 0.15.0, Aug 2026 | VECM, Johansen, ARDL in error-correction form with the bounds test, Wald tests |
| arch | NCSA (permissive) | 8.0.0, Oct 2025 | GARCH (including asymmetric GJR/EGARCH), Engle–Granger cointegration, bootstraps, SPA/StepM multiple-testing |
| statsforecast (Nixtla) | Apache-2.0 | Jul 2026 | Fast AutoARIMA/ETS baselines; optional |
| Prophet, sktime, darts | MIT / BSD / Apache | 2026 | Overkill or weak for prices; skip |
| R packages `apt` (Enders–Siklos asymmetric price transmission) and `kardl` (NARDL) | GPL | 2024–26 | Optional one-off cross-check only; needs R |

**There's no mature Python NARDL package.** Build it on statsmodels in about 150 lines:
1. Split the parity change into cumulative rises and falls.
2. Fit the error-correction model.
3. Run Wald tests for asymmetry.
4. Compute the cumulative pass-through curves.

Enders–Siklos threshold cointegration is about the same size, using arch.

## 4. Evaluation and learning

- scikit-learn (BSD-3, 1.9.1): Brier score, isotonic calibration and reliability curves.
- scipy: beta-binomial shrinkage of hit rates. No library is needed for that.
- Deflated and probabilistic Sharpe: about 20 lines (Bailey & López de Prado, 2014).
- arch SPA/StepM, or statsmodels Holm/BH corrections, for "every variant tried is counted".
- **Avoid:** mlfinlab (commercial, paid), properscoring (archived), pypbo (AGPL, unpackaged).

## 5. Storage and tamper evidence

| Option | Licence | Note |
| --- | --- | --- |
| **SQLite (WAL mode)** | public domain, in Python | Nothing to run. All writes go through one process. **Recommended.** |
| DuckDB | MIT | Optional for analytics; can read SQLite |
| Postgres + TimescaleDB | Apache + source-available | Overkill |
| **SHA-256 hash chain** | Python standard library | Proves the records weren't edited. It doesn't prove *when* they were written, which needs an outside witness. |
| OpenTimestamps client | LGPL-3.0 | Free Bitcoin-anchored timestamps; proofs take hours to confirm; public calendars are best-effort |
| RFC 3161 timestamp (`openssl ts` + FreeTSA) | OS tool, free | You trust the timestamp authority |
| Daily chain hash in your Telegram message | free | A simple outside witness you control |
| immudb | BSL | Not open-source; avoid |

## 6. Private phone dashboard and access

| Option | Licence | Note |
| --- | --- | --- |
| **Streamlit** | Apache-2.0 | Fastest to build; works on a phone |
| FastAPI + htmx + uPlot or Chart.js | MIT / 0BSD / MIT | Leanest, with full control; more hand-written code |
| NiceGUI | MIT | Built on FastAPI, mobile-friendly |
| Grafana / Metabase | AGPL | Another service to run; overkill |
| Lightweight Charts (TradingView) | Apache-2.0 + NOTICE | Native candlestick charts; **must show the attribution and link** |
| **Tailscale** | client BSD-3; coordination service proprietary | Free Personal plan: 6 users, unlimited devices. No public port. `tailscale serve` gives HTTPS. Self-hosted alternative: headscale (BSD-3). |
| Cloudflare Tunnel + Access | Apache-2.0 client | Free up to 50 users; needs a domain on Cloudflare; Cloudflare sees the traffic |
| Caddy + basic auth | Apache-2.0 | Public port, open to brute-force attempts |

## 7. Phone notifications

| Channel | Cost | Note |
| --- | --- | --- |
| **Telegram Bot API** (a plain HTTPS POST, no library needed) | free | Text and chart images on iOS and Android. Telegram can read the content. |
| ntfy (self-hosted) | free; ntfy.sh plans $5–20/month | Instant iOS push needs relaying through ntfy.sh |
| Pushover | $4.99 one-time per platform | Reliable closed service |
| Gotify | free | Android only |
| Apprise (caronc/apprise) | free, BSD-2 | One API for 100+ channels; optional |
| Email (SMTP) | provider-dependent | Mail from a VPS IP often lands in spam |
| WhatsApp (Meta Cloud API or Twilio) | per message | Needs business verification and approved templates; skip |

## 8. Scheduling

- **systemd timers** are recommended. `Persistent=true` catches up on runs missed during a reboot, logs go to journald, and `OnFailure=` can trigger an alert.
- cron is simpler but has no catch-up.
- APScheduler 4 is still alpha.
- Prefect and Dagster are overkill.

## 9. Prior art: LLM-agent traders (inspiration)

| Project | Licence | What to take |
| --- | --- | --- |
| TradingAgents (TauricResearch, 112k★, Oct 2026) | Apache-2.0 | Analysts run in parallel. **Bull and Bear researchers debate**, a manager judges, a risk debate follows, and a final approver decides. A memory log settles past calls and writes reflections. Take the debate pattern (with attribution); its data tools are for US equities. |
| ai-hedge-fund (virattt, 64k★) | MIT | Paper mode keeps an **append-only hash-chained ledger**, a pattern worth copying. Persona agents plus hard risk limits. |
| FinRobot (AI4Finance) | Apache-2.0 | Bull ↔ Bear plus Judge. Principle: "models reason, software computes", the same as our clockwork/judgement split. |
| FinGPT | MIT + Llama licence | Needs a GPU; not a fit |

## Packages that would need your approval

The LLM runtime is **Claude Code itself** on your Max plan, so no Anthropic SDK or API key is needed.

| Package | Repo | Licence | Cost | Purpose |
| --- | --- | --- | --- | --- |
| numpy, pandas, scipy | numpy/numpy, pandas-dev/pandas, scipy/scipy | BSD-3 | free | Data handling and maths |
| statsmodels | statsmodels/statsmodels | BSD-3 | free | Lag model, ARDL/ECM, forecasts |
| arch | bashtage/arch | NCSA | free | Volatility, cointegration, multiple-testing |
| scikit-learn | scikit-learn/scikit-learn | BSD-3 | free | Calibration, Brier score |
| TA-Lib | TA-Lib/ta-lib-python | BSD-2 (+ C lib BSD-3) | free | Indicators and candlesticks |
| httpx | encode/httpx | BSD-3 | free | Fetching data feeds |
| pydantic | pydantic/pydantic | MIT | free | Validating every record and tool input |
| mcp (Python SDK) | modelcontextprotocol/python-sdk | MIT | free | The project's own tool server for Claude Code (checked on PyPI: v2.3.0) |
| feedparser | kurtmckee/feedparser | BSD-2 | free | Reading news RSS feeds |
| pdfplumber | jsvine/pdfplumber | MIT (PyPI classifier checked) | free | Reading the State Bank's PDF rate sheets |
| opentimestamps-client | opentimestamps/opentimestamps-client | LGPL-3.0-or-later | free | External timestamp proof |
| pip-tools | jazzband/pip-tools | BSD-3 | free | Producing the hash-locked dependency list |
| zstandard (only if Python < 3.14) | indygreg/python-zstandard | BSD-3 | free | Compressing raw responses |
| **Dashboard (a), recommended:** fastapi + uvicorn + jinja2 (starlette comes with fastapi) | fastapi/fastapi, encode/uvicorn, pallets/jinja, encode/starlette | MIT / BSD-3 / BSD-3 / BSD-3 (PyPI checked) | free | Phone dashboard, server side |
| … with htmx and uPlot (JavaScript, stored in the repo) | bigskysoftware/htmx, leeoniya/uPlot | 0BSD / MIT | free | Phone dashboard, browser side |
| *Dashboard (b):* streamlit | streamlit/streamlit | Apache-2.0 | free | Alternative |
| *Dashboard (c):* nicegui | zauberzeug/nicegui | MIT | free | Alternative |

**Services (free tiers):** Tailscale Personal and a Telegram bot.
