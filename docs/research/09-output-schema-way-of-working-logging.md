# Research 09: one output schema, a day-one way of working, and LangSmith

Researched 29 Oct 2026. There were six research tracks, each re-checked by an independent fact-checker. Together they re-checked about 160 claims against primary sources: code read from shallow clones, spec files, official pricing pages and docs.
- Star counts come from ungh.cc and ecosyste.ms and can lag a few days.
- Anything marked *unverified* rests on search snippets only.

Answers to your three questions:
1. Is there a repo that teaches the right architecture from day one?
2. What does prior art say about one output schema?
3. Is LangSmith's free tier enough?

---

## 1. "The repo I'm missing": a way of working for building the right architecture from day one

**Short answer: no single repo does this.** There are two kinds of thing:
- *Spec-driven development* (SDD) frameworks teach Claude Code how to build software step by step: spec, then plan, then tasks, then code.
- None of them tells you what shape a multi-agent system's contracts should take. That comes from agent-architecture principles and from contract standards (section 2).

| Repo / method | What it is | Licence · activity | Fit for us |
| --- | --- | --- | --- |
| **[OpenSpec](https://github.com/Fission-AI/OpenSpec)** (Fission-AI) | Light SDD layer. It keeps living specs per capability, and each change is a folder holding `proposal.md`, delta `specs/`, `design.md` and `tasks.md`. Deltas are marked `ADDED / MODIFIED / REMOVED / RENAMED`, and breaking changes are flagged `**BREAKING**`. | MIT · v1.15.0, pushed 28 Oct 2026 | **Best fit.** About 350 lines of templates, against Spec Kit's ~3,000. "Add crypto later" is an `ADDED` delta. It has no approval gates of its own; a Claude Code hook would add them. It sends anonymous telemetry by default (opt out with `OPENSPEC_TELEMETRY=0`). The core profile has six commands; `/opsx:new` and `/opsx:continue` need the expanded profile. |
| **[GitHub Spec Kit](https://github.com/github/spec-kit)** | Constitution → spec → plan (with `contracts/` and `data-model.md`) → tasks → implement. Article IX: "Contracts defined? Contract tests written?" It has a *Contract-Driven Development* guide and a *Living Spec* model. | MIT · 143k stars, v1.2.5 (28 Oct 2026) | Most contracts-first, but heavy and verbose. **Borrow its ideas, don't install it:** a one-page versioned constitution, a "constitution check" gate, and contracts plus contract tests before code. |
| [BMAD-METHOD](https://github.com/bmad-code-org/BMAD-METHOD) | Agile "AI team" (analyst, PM, architect…) with an architecture "spine" | MIT + trademark · ~55k stars, v7 overdue | Too much ceremony. Borrow two things: the spine format, and its test for what belongs in the shared contract ("could two producers, built independently, choose incompatibly?"). |
| [12-Factor Agents](https://github.com/humanlayer/12-factor-agents) | Principles for reliable LLM apps | Apache-2.0 / CC BY-SA · stable | Use factors 3, 4, 5, 8 and 10 as a checklist: own your context window, tools are structured outputs, unify execution and business state, own your control flow, small focused agents. |
| [Anthropic: multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) | How Anthropic built orchestrator plus sub-agents | Article | Each sub-agent gets an objective, an **output format**, tools/sources and boundaries. Sub-agents store their work and pass back light references. Multi-agent runs use ~15× chat tokens, which is ~3.75× a single tool-using agent. |
| ADRs ([MADR](https://github.com/adr/madr)), [arc42](https://arc42.org/overview), [C4](https://c4model.com/) | Architecture decision records, a doc template, diagrams | MADR MIT/CC0; arc42 CC BY-SA; C4 CC BY | Write a few short ADRs by hand. Use arc42 only as a checklist. Draw two C4 diagrams (context and containers). |
| Others checked | cc-sdd (Kiro-style; MIT), GSD Core (MIT), Superpowers (MIT), Agent OS (MIT), PRPs (MIT), Task Master (MIT + Commons Clause), RPI plugin (Apache-2.0), Archon (MIT) | | Each has one idea worth taking (for example cc-sdd's `approvals` JSON; GSD's requirement IDs). None is needed whole. |

**What critics say** ([Böckeler on martinfowler.com](https://martinfowler.com/articles/exploring-gen-ai/sdd-3-tools.html), [Thoughtworks Radar Apr 2026](https://www.thoughtworks.com/radar/languages-and-frameworks/github-spec-kit)):
- SDD tools produce verbose documents that are tedious to review.
- Agents still ignore specs.
- Growing instructions cause "context rot".

Their advice: **keep documents few and short, and enforce the important rules with code** (schemas plus tests plus hooks), not prose.

**Recommended way of working** (only a proposal; nothing installed):
1. A **one-page constitution**: paper only, prices from tools, one output contract, append-only logs, nothing built without approval.
2. **Contracts as files plus contract tests** before any code. This is what `contracts/` and `tests/contract/` now hold.
3. **One change folder per phase** (OpenSpec-style: proposal, spec delta, design, tasks), approved by you before building. OpenSpec itself is optional: the same thing works with plain folders, or we install it with your yes.
4. **Short ADRs** for the big decisions (one output contract; append-only log as the system of record; `claude -p` runtime; logging choice).
5. **Gates as hooks, not prompts.** For example, a Claude Code hook that blocks edits to `src/` until a phase is approved, and a hook that runs the contract tests.
   - Hooks run under `claude -p` today.
   - `--bare` mode skips hooks and doesn't use the Max login, and the docs say it "will become the default for -p in a future release". **Pin the Claude Code version.**

---

## 2. Prior art for "one output schema, producers swap behind it"

**Short answer: it's a solved problem in other fields.** Mature systems use the same few mechanisms:

| Mechanism | Where it comes from | What we took |
| --- | --- | --- |
| Small fixed core plus a status that can't be misread | [CloudEvents](https://github.com/cloudevents/spec) (required: id, source, specversion, type); MCP `resultType` | Report header; `status` = complete / partial / empty / failed, with "absent is not empty" (TradingAgents' `report_or_absent`) |
| Open, registered vocabularies instead of closed lists | [STIX 2.1](https://docs.oasis-open.org/cti/stix/v2.1/os/stix-v2.1-os.html) open vocabularies; [IPTC Media Topics](https://iptc.org/standards/media-topics/) (stable codes, broader/narrower, retire-never-delete) | Dotted category codes in a registry; new categories are a registry edit, not a schema change |
| Namespaced, versioned extensions | A2A `extensions`, OpenLineage facets, STIX extension definitions | `extensions` keyed `namespace/name@major` |
| Provenance by id | [W3C PROV-O](https://www.w3.org/TR/prov-o/) (`wasDerivedFrom`), OpenLineage ParentRunFacet | `derived_from`, `children`, `parent_run_id` / `root_run_id` |
| Producers strict, consumers lenient | Confluent schema-registry practice; Yokota's robustness principle | Strict schema for what we emit; consumers ignore unknown fields; majors refused |
| Facts in code, judgements by the model | FinRobot's news classifier: the model supplies only category, sentiment and importance, while title, URL and dates are copied in code | The model writes only `llm-output`; code stamps ids, URLs, times and metrics, and rejects any id it didn't issue |
| One contract plus a registry | [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund): an LLM persona and a maths model both return the same `Signal`; a new analyst is one class plus one registry line | `producers.json`; the consumer iterates over a list of Reports and never names a producer's fields |
| Probability separate from confidence | ICD 203, UK PHIA, Admiralty code | `view.probability` vs `confidence.level`; evidence `reliability` A–F and `credibility` 1–6 |
| A third-party forecast stored as who + what + by when, scored later | I/B/E/S, Philadelphia Fed SPF, LBMA survey, ForecastBench | The `forecast` block with our own `forecaster_id` |

**What went wrong elsewhere** (from reading the code):
- **[TradingAgents](https://github.com/TauricResearch/TradingAgents)** (Apache-2.0, ~118k stars) gives each analyst its own free-text state key. Adding an analyst touches about a dozen files.
- **TradingGoose:** downstream agents read a `summary` field that most analysts never write, so they silently received `{}`.
- **FinMem** turns a validation failure into a "hold".
- **ContestTrade** stamps undated news with the decision time.
- **OpenBB** allows provider-specific fields flat in the standard object, so consumers can come to depend on one provider. Its 2.0 major release also stranded old provider plugins.

**Runtime facts that shape the schema:**
- `claude -p --output-format json --json-schema '<schema>'` returns the result in `structured_output`. The SDK validates with a **draft-07** validator and **re-prompts on mismatch** through an injected `StructuredOutput` tool. If retries run out, the result is `error_max_structured_output_retries`. `format` is only an annotation.
- So the model-facing schema is **draft-07 and closed**, and code validates again afterwards.
- MCP tools can declare an `outputSchema` and return `structuredContent` (spec revision 2026-07-28). That is the standard way for a phase-1 tool and a later agent to sit behind the same tool interface.

---

## 3. LangSmith: is the free tier enough?

**Short answer:**
- **The free Developer plan covers our volume**, but only as a **14-day debugging window**.
- **No LangSmith plan can be our long-term log.** Our own append-only run log is the record.
- LangSmith is for **logging and tracing, not memory.**

| Item | Fact (checked on [langchain.com/pricing](https://www.langchain.com/pricing) and the [LangSmith docs](https://docs.langchain.com/langsmith/usage-and-billing.md), 29 Oct 2026) |
| --- | --- |
| Developer plan | **$0**, 1 seat, **5,000 base traces/month**. It's an ongoing free plan, not a trial. |
| With no card on file | LangSmith **stops accepting traces at 5,000** (HTTP 429) instead of billing |
| With a card | Extra base traces cost 0.005 LSU each (**$5 per 1,000**), plus **$2.50 per 1,000** to upgrade a trace to extended retention |
| Plus | **$39/seat/month**, 10,000 traces included |
| Retention | **Base traces 14 days. Extended traces 180 days at most**, even when paid (cut from 400 days on 14 Sep 2026). Only self-hosted Enterprise escapes the cap, and it is still billed per trace. |
| Export | For sign-ups after 3 Aug 2026, **bulk export is Enterprise-only**. The free tier has **no data-retention or post-termination export rights** (Terms §2.5, §9). |
| Your data | The terms say LangChain won't train on customer data (§4.2) |
| Tracing `claude -p` | The official plugin is [`langsmith-tracing`](https://github.com/langchain-ai/langsmith-claude-code-plugins) (MIT, v0.6.1). It sends one trace per prompt and can nest headless runs under a parent through `CC_LANGSMITH_PARENT_DOTTED_ORDER`. It needs **Node 20+** on Linux and doesn't run in `--bare` mode. |
| Memory | Not a LangSmith feature. LangChain's memory tools (LangGraph stores, LangMem) assume a LangGraph runtime, not Claude Code. LangMem is still 0.0.30 (Oct 2025). |

**Our volume:**

| Phase | Traces a month | Notes |
| --- | --- | --- |
| Phase 1 | ~30–100 | One predictor run a day |
| Phases 4–5, without nesting | ~180–2,700 | Orchestrator plus 4–8 specialists, 1–3 cycles a day |
| Phases 4–5, with each cycle nested under one parent | ~30–90 | |

All of these fit in 5,000, on two conditions:
- **Don't trace the collectors** that run every 15–30 minutes. One collector alone is ~1,400–3,000 traces a month.
- **Don't push backtests into LangSmith.**

**Things that matter more than LangSmith:**
- **Claude Code deletes its own session transcripts after 30 days by default** (`cleanupPeriodDays`, silently).
  - Set it to 3650.
  - Have the run wrapper copy each session's whole folder into our run archive.
  - Tee `claude -p --output-format stream-json --verbose` into the run folder.
- Claude Code has **native OpenTelemetry** (`CLAUDE_CODE_ENABLE_TELEMETRY=1`; traces in beta with `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1`). It also has `OTEL_LOG_RAW_API_BODIES=file:<dir>`, which writes every exact model request and response to disk. That works with no vendor at all.
- **Other viewers** (all optional, all replaceable because the archive is ours):

| Viewer | Licence | Cost | Retention / notes |
| --- | --- | --- | --- |
| Langfuse Cloud Hobby | — | $0 | 30 days; Pro: 3 years, $199/month |
| Arize Phoenix, self-hosted | ELv2 | $0 | Keeps data if `PHOENIX_WORKING_DIR` is persistent |
| MLflow | Apache-2.0 | $0 | Accepts OTLP |
| Datasette over our SQLite index | Apache-2.0 | $0 | Lightest of all |
| Langfuse, Opik, Weave self-hosted | — | — | Too heavy for a small VPS |
| Helicone | — | — | In maintenance mode |

**Recommendation:**
- Phase 1 logging is our own run archive (files) plus a SQLite index rebuilt from it, at $0.
- If you want a UI to browse runs, LangSmith Developer **with no card**, or Langfuse Hobby, is fine as a 14–30-day viewer.
- Both need an account you create, so they wait for your yes under R§1.

---

## Sources (main)

- OpenSpec README and `schemas/spec-driven/schema.yaml`; Spec Kit README, `spec-driven.md`, `docs/guides/contract-driven-development.md`; BMAD; 12-factor-agents; MADR; arc42; C4. All read from clones or raw files.
- TradingAgents, ai-hedge-fund, FinRobot, FinMem, ContestTrade, TradingGoose and Vibe-Trading: code read from clones at the commits in the research log.
- CloudEvents 1.0; A2A; MCP `server/tools` (2026-07-28); OpenLineage; OpenAI Agents SDK; LangGraph; Pydantic AI; Confluent compatibility docs; Claude Code [headless](https://code.claude.com/docs/en/headless) and [CLI reference](https://code.claude.com/docs/en/cli-reference); Agent SDK structured outputs.
- STIX 2.1; ICD 203; UK PHIA; IPTC Media Topics and Genre; GDELT codebooks (any use needs a citation and link); schema.org Claim/ClaimReview; W3C PROV-O; I/B/E/S; SPF; LBMA; ForecastBench; Caldara & Iacoviello GPR index.
- LangSmith pricing, usage-and-billing, billing, data-export, regions FAQ, changelog and terms of service; the langsmith-claude-code-plugins README and ADVANCED; Claude Code [monitoring-usage](https://code.claude.com/docs/en/monitoring-usage) and settings reference; Langfuse pricing; Phoenix configuration.
- Full structured results with every claim and its source: kept in the session's research log (not committed).
