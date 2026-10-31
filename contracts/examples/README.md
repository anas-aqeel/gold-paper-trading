# Contract examples

Worked examples of the contracts in [`docs/SCHEMA.md`](../../docs/SCHEMA.md). `tests/contract/check_contracts.py` checks every one of them.

**The news, forecasts, channels and later-dated prices here are invented to show the shape.** They aren't real events and don't claim to be; URLs point to `example.org`. Three things are real:
- the prices in `p1-prices` come from the sample outputs of your two price tools on 27 Oct 2026 (`src/prices/sample-output-*.json`);
- the association figure (Rs 422,136, down Rs 1,300) is the one in research 08;
- the model id is a placeholder: the runtime records the exact id it reports.

| File | Shows |
| --- | --- |
| `p1-prices.report.json` | Phase 1 `prices` tool. Metrics only, no judgement; statuses honest (single-source = unverified). The sarafa.pk time is left null because it has no time zone. Your tool's warning codes are passed through. |
| `p1-news.report.json` | Phase 1 `news` tool: stored RSS items, categorised by keyword rules, newest first, the source's own words, no judgement. `partial` because GDELT failed. |
| `p1-news.tool-input.json` → `p1-news.request.json` | What the predictor typed, and the Request the gateway stamped from it |
| `p1-news.digest.json` | What the predictor actually reads from that report |
| `p1-memory.report.json` | Phase 1 `memory` tool. Items are available from when the lesson was approved or the outcome known, not from when they were read. |
| `p1-predictor.report.json` | The predictor's own report (`write_opinion`). Kind composite: it lists the three reports it read, pinned by hash, and carries their sources forward. Its view is scored on the TT-bar sell with up/flat/down probabilities and P(E). |
| `p1-predictor.digest.json` | Its digest |
| `p1-write-prediction.receipt.json` | What `write_prediction` returns |
| `p1-news-failed.report.json` | Every source down: `failed`, which is not the same as "no news" |
| `p3-news-agent.report.json` | Phase 3: `news` is now an agent, with the same name and shape. It has a view, judged findings, a scheduled event, a YouTuber forecast with a code-resolved forecaster, and one model-found source marked unverified. |
| `p3-news-agent.llm-output.json` | The model's raw output behind it: short handles, Karachi-time dates, lakh-free digits |
| `p3-news-agent.digest-hidden.json` | The same report read with signals hidden (PLAN D14): facts only |
| `p4-news.composite.report.json` | Phase 4: `news` is a composite. One self-contained report, with children pinned by hash and every finding carrying its sources forward. |
| `p4-news.composite.digest.json` | Its digest |
| `p4-news.geopolitics.report.json`, `p4-news.crypto.report.json` | Its two children. The crypto one adds crypto metrics and an extension, with no schema change. |

## Memory (Idea 8, `docs/SCHEMA.md` §16)

These use the 1.1 Report and Digest and the new records. The older files above stay valid as they are: a 1.0 Report reads as `stored_at` = `created_at`, `opinion_stage` = `final` and no continuity block. The story runs across three daily cycles in February 2027, then a phase-4 question in April.

| File | Shows |
| --- | --- |
| `p2-lesson.lesson.json` | The lesson `p1-memory` returned on 27 Oct, as a `lesson@1` record: your own knowledge as its basis, a forward test against "no lesson", an expiry, and your approval. It counts from the approval. |
| `p2-lesson.invalidation.json` | You withdraw it on 14 Dec. The lesson isn't edited: a run before 14 Dec still sees it, a later one doesn't. |
| `p3-decision.prediction.json` | The BUY of 10 Feb, with every R§6 field, its `snapshot_ref`, the journal (starting base rate, why it moved away, two structured signposts) and its chain hash. |
| `p3-decision.snapshot.json` | Its decision snapshot: both pack hashes, the one Digest it saw (by hash, with the signals setting and the digest builder version), the ids it read, the lessons in force (none: the lesson was withdrawn), its blind view and the frozen market values. |
| `p3-write-prediction.receipt.json` | What `write_prediction` returned: the same hash as the record. |
| `p3-news-deep.report.json` | 11 Feb, a **deep pass** the orchestrator asked for. It builds on the 10 Feb news Report (pinned by hash, not a child). The price moved 0.6%, beyond the band, so the view is **revised**. It opens three watch items with structured tests, and **corrects** a figure from 10 Feb, citing the wire report that was already stored before that cutoff. |
| `p3-news-deep.llm-output.json` | The model's part of it: the continuity block holds only `view_status`, `change_size` and the watch items. Code fills `builds_on`, the pass fields and the reference move. |
| `p3-news-surface.report.json` | 12 Feb, a **surface pass**. The price moved 0.19%, inside the band, so the view is **carried** unchanged; the three watch items are carried; `change_size` is minor. The cycle shares the 05:30 UTC cutoff, and this Report was stored after it, which the same-root rule allows. |
| `p3-news-surface.digest.json` | Its Digest 1.1, with `builder_version` and the continuity line: surface pass, `no_trigger`, view carried, `change_size` minor. |
| `p3-predictor-blind.report.json` | The orchestrator's **blind** view, from the specialists' Digests only. |
| `p3-write-opinion-blind.receipt.json` | Its Receipt. This unlocks stage 2. |
| `p3-get-prediction.records.json` | Stage 2: `get_prediction` returns the open call and its snapshot as `records@1`, after the blind Receipt. |
| `p3-store-as-of.records.json` | Stage 2: `store_as_of` shows the store as it stood at the 10 Feb call's cutoff. The 10 Feb news Report is flagged `seen` (its snapshot lists it); an older news Report is flagged not seen. |
| `p3-predictor-final.report.json` | The **final** view. It names the open call as "prd_… (cutoff …)", never "your view". Only this one counts in track records. |
| `p4-similar-calls.records.json` | `similar_calls(k=10)` for the memory specialist: 10 past outcomes, one per independent 12-session window. |
| `p4-memory-analyst.report.json` | The memory specialist answers a `context` question. No view. Two `pattern` findings with `memory/sample@1` (every number recomputed by code; 6 of 10 came true, shrunk to 46% against a 45% base rate). The 5-call Fed-week pattern carries an `ANECDOTE` warning. Every claim cites a record id and its content hash. |

## Open cases (Idea 7, `docs/SCHEMA.md` §17)

These add the 1.2 Report and model output, the `case@1` and `case_event@1` records, the event study and `remaining_move_after_costs`. The story continues from 12 Feb: the talks collapse, News opens case GEO-21 on Saturday 13 Feb, the story fades by Monday, and code closes the case at its deadline. The older files above stay valid as they are: a 1.0 or 1.1 Report reads as having no `case_actions`.

| File | Shows |
| --- | --- |
| `p2-event-study.report.json` | Saturday 6 Feb: the weekly descriptive event study (tool `event_study`, run by code in mode `live`). One finding per registered event type, each with `study/event_profile@1`: the event rule's hash, the series (the association rate, so `proxy` is true), and per session k = 1..24 the number of complete events, the median move and the share that faded. The `geopolitical` row has `n_ind` 12 and a median of +0.90% at session 10. It is the outside view only: it never reaches the orchestrator. |
| `p3-case-open.report.json` | Saturday 13 Feb, cutoff 05:30 UTC. The TT-bar sell reaches Rs 432,600, which trips the watch item "Talks collapse: TT-bar sell back above Rs 432,000", so News runs a **deep pass** (`watch_tripped`), building on the 12 Feb Report. It opens one case: `case_actions` pins it by hash. No calendar Report is readable, so it carries a `NO_CALENDAR` warning. Its text never names the case. |
| `p3-case-open.llm-output.json` | The model's part: one `case_opens` entry (the finding, status `escalating`, a 10-session window, three scenarios and a one-line note). Code stamps the rest. |
| `p3-case.case.json` | Case **GEO-21** (`geopolitics.conflict`, owned by News). Price at open: TT-bar sell Rs 432,600 and world $4,151.20 (Friday's close). Scenarios on the TT-bar sell: disruption 20% +4% to +7%, contained 60% +1.5% to +3.5%, de-escalation 20% −1.5% to +0.5%, so code's expected move is +2.5000%. Deadline: 10 sessions, 25 Feb 19:00 UTC (midnight in Karachi). Prior: the event study's geopolitical row, +0.9000% at session 10. The opener's note is kept on the case. |
| `p3-case.receipt.json` | What `write_case` returned: the chain hash of the case. `write_case` and `write_case_event` are registered write tools that only code calls. |
| `p3-case-update.report.json` | Monday 15 Feb: a **surface pass**. No new strikes, ships are moving again. TT-bar Rs 441,300 sell, Rs 440,100 buy; world $4,236.80. It writes only what changed: one case update. |
| `p3-case-update.llm-output.json` | The model's part: `case_updates` with handle k1, status `fading`, and a **reweight** to 10/70/20 of the same three scenarios. There is no window field: the window is fixed at open. |
| `p3-case-fading.case_event.json` | The update as stored: never an edit to the case. The ranges are byte-identical, the prices at its cutoff are stamped, and code's expected move is now +2.2000%. |
| `p3-case-blind.receipt.json` | The 15 Feb cycle's blind Receipt (its Report isn't among the examples). Until it exists, cases, `open_items` and `remaining_move_after_costs` are locked for the orchestrator. |
| `p3-open-items.records.json` | Stage 2: `open_items` returns ids only: the 10 Feb BUY (still open; its target needs a TT-bar buy of Rs 441,000) and case GEO-21, status `open`. |
| `p3-remaining-move.report.json` | Stage 2: `remaining_move_after_costs(case_id)`. Metrics only, no view: world +2.0621%, TT-bar sell +2.0111%, 1 of 10 sessions; expected +2.2000%, 91.4134% of it done, +0.1852% remaining; a round trip for 1 tola costs 0.7251%, so the remaining move nets −0.5400%: not worth a new entry. It also shows the three prices it used, so every number recomputes. With signals hidden, its Digest drops the four numbers that rest on News's judgement. |
| `p3-remaining-move-call.report.json` | The same tool for the open 10 Feb BUY (`prediction_id`). Its anchor is the fill: TT-bar sell Rs 432,000 and buy Rs 430,800 at 06:10 UTC on 10 Feb (shown as metrics, since no fill record exists yet); world $4,140.50 comes from the call's market conditions. World +2.3258%, TT-bar sell +2.1528%, 4 of its 12 sessions; expected +1.4093% (its 0.90% net return plus the 0.5093% round trip at the fill), already 152.7595% done, −0.7278% remaining; a round trip for its 2 tola in one bar costs 0.4985% today, so −1.2264% net. |
| `p3-case-expire.case_event.json` | 25 Feb 19:00 UTC: code expires the case at its deadline. Its size is then scored against the at-open +2.5000% (`res.case.v1`). |

`p3-news-surface.digest.json` is re-stamped with builder version 1.2.0; the snapshot keeps the 1.1.0 it saw.

`tests/contract/check_contracts.py` also tests the runtime rules on synthetic data: the time gate, the blind lock and the order of a run's stages, the post-mortem's first step, scores as of a cutoff, and watch tests that are never evaluated as code. For open cases it tests who owns a case, the holiday-aware deadline, the fold of a case's events, the move since a case opened, the remaining move after costs (every pinned number, for a case and for a call), the probability rule for opens, reweights and restatements, the conversion of an update from today's price, size scoring (the same outcome whenever it is computed), the case blind lock (only a specialist's own cases through `last_run` before the blind view), the hidden-signals Digest, the text-leak rule and the association gap.
