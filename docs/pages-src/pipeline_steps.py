"""The scenario: Day 1 (a simulated geopolitical shock on today's real prices) and Day 3 (the follow-up).

Tags on artifacts: real = read by your tools on 29 Oct 2026 at 22:20 PKT; computed = our code, from those numbers;
sim = simulated. Voices and outlets are fictional. Record ids and hashes are made up, in the real formats.
Design: research 10 and 11 as approved on 30 Oct 2026 (Idea 6 passes, Idea 8 memory, memory_analyst from phase 4, Idea 7 cases).
Idea 7 accepted 30 Oct 2026: News opens case GEO-17 on Day 1.
"""


def S(day, stage, mode, time, title, text, active=(), flows=(), set=None, orch=None, art=(), cam=None, dur=None):
    s = {"day": day, "stage": stage, "mode": mode, "time": time, "title": title, "text": text,
         "active": list(active), "flows": [list(f) for f in flows], "set": set or {}, "art": list(art)}
    if orch is not None:
        s["orch"] = orch
    if cam is not None:
        s["cam"] = cam
    if dur is not None:
        s["dur"] = dur
    return s


def kv(tag, title, rows):
    return {"t": "kv", "tag": tag, "title": title, "rows": [list(r) for r in rows]}


def lst(tag, title, items):
    return {"t": "list", "tag": tag, "title": title, "items": list(items)}


def msg(tag, frm, to, text, reply=False):
    return {"t": "msg", "tag": tag, "from": frm, "to": to, "text": text, "reply": reply}


def code(tag, title, text):
    return {"t": "code", "tag": tag, "title": title, "code": text}


def table(tag, title, head, rows):
    return {"t": "table", "tag": tag, "title": title, "head": list(head), "rows": [list(r) for r in rows]}


def digest(tag, producer, pas, why, view, lines, conf="moderate", vs=None):
    d = {"t": "digest", "tag": tag, "producer": producer, "pass": pas, "why": why, "view": list(view),
         "conf": conf, "lines": list(lines)}
    if vs:
        d["vs"] = vs
    return d


def board(tag, q, pro, con, unknown):
    return {"t": "board", "tag": tag, "q": q, "for": list(pro), "against": list(con), "unknown": list(unknown)}


def tg(tag, text):
    return {"t": "tg", "tag": tag, "text": text}


SPEC = ["s_news", "s_voices", "s_tech", "s_macro", "s_local"]

# Simulated ids (ULID time prefixes match the times in the story).
PRD1 = "prd_01M64CY0…"        # Day 1 BUY, written 17:57:10Z
CUT1 = "2026-10-29T17:25:00Z"
LES = "lsn_01M5C563… · lsn_01M4QJ0B…"
# Case GEO-17: opened by news.geopolitics in its Day 1 Report (stored 17:37:30Z, same transaction as the case);
# its price at open is the stored rows in force at the cutoff (TT sell and world spot, both stored 17:20:09Z).
CAS = "cas_01M64BSZ…"
GEO_RPT1 = "rpt_01M64BSZ…"
OBS_TT1, OBS_W1 = "obs_01M64AT7…K4", "obs_01M64AT7…M9"
CEV3 = "cev_01M68N3X…"         # Day 3 update, stored with news.geopolitics' Report at 09:37:10Z
GEO_RPT3 = "rpt_01M68N3X…"

DAY1 = [
    S(1, "Data", "parallel", "22:15–22:20 PKT", "Collectors fetch every source at once",
      "Every 15 minutes the collectors fetch all sources <b>in parallel</b>, each on its own timer: your live_gold_rate tool (pakgold and livepriceofgold), your sarafa.pk tool, Business Recorder and APP RSS, GDELT, the YouTube watch-list and the WhatsApp channel. Each obeys robots.txt and site terms, and a failure in one never stops the others.",
      active=["src_prices", "src_assoc", "src_news", "src_voices", "p_fetch"],
      flows=[["src_prices", "p_fetch", "", "flow"], ["src_assoc", "p_fetch", "", "flow"], ["src_news", "p_fetch", "", "flow"],
             ["src_voices", "p_fetch", "", "flow"]],
      set={"p_fetch": "4 sources"},
      art=[kv("real", "Read at 22:20 PKT today by your tools", [
          ["World gold", "$4,022.25 /oz · −$32.18 (−0.80%) today · 22:17 PKT"],
          ["TT bar (Rwp/Isb)", "buy Rs 421,490 · sell Rs 422,690"],
          ["Rawa", "buy Rs 417,283 · sell Rs 418,483"],
          ["Open-market dollar", "buy 277.50 · sell 280.00 PKR"],
          ["sarafa.pk card", "Rs 415,200 (shown as '6:20 pm', no time zone)"],
          ["Association fixing", "not read: the press reader isn't built yet"]]),
           lst("sim", "Also fetched", ["Business Recorder RSS: 14 new items", "APP RSS: 9 new items",
                                        "GDELT: 63 results for gold, Fed, conflict, oil",
                                        "YouTube watch-list: 2 new videos (transcripts)", "WhatsApp channel: 3 new posts"])]),

    S(1, "Data", "sequential", "22:20 PKT", "Check: every value is tested before it is trusted",
      "Gross-error checks, freshness and cross-checks between sources. Nothing is ever guessed: a value that fails a check is kept but marked, and a missing source is reported as missing.",
      active=["p_check"], flows=[["p_fetch", "p_check", "raw readings", "flow"]], set={"p_check": "1 missing"},
      art=[table("computed", "Checks on today's real readings", ["Check", "Result"], [
          ["World gold, two sources", "$4,022.25 vs $4,022.08 → $0.17 apart → verified"],
          ["TT sell vs world parity at Rs 280/$", "Rs 422,690 vs Rs 422,336 → +0.08% → plausible"],
          ["Day change", "TT −Rs 410, world −0.80% → within limits"],
          ["Freshness", "TT updated 22:20, local base confirmed 20:24 → fresh, provider-adjusted → unverified"],
          ["sarafa card", "Rs 7,490 under TT sell; no time zone → time stored as null, value unverified"],
          ["Association fixing", "missing → the prices report will say partial, not complete"]])]),

    S(1, "Data", "parallel", "22:20 PKT", "Normalise and filter",
      "Prices and news are normalised <b>at the same time</b>. News is then filtered: duplicate wire stories are merged and each kept item is tagged with a category by keyword rules.",
      active=["p_norm", "p_filter"], flows=[["p_check", "p_norm", "checked", "flow"], ["p_norm", "p_filter", "normalised", "flow"]],
      set={"p_norm": "UTC · Rs", "p_filter": "89 → 31"},
      art=[lst("computed", "Normalise", ["Times to UTC: Business Recorder's +05:00 becomes Z; '6:20 pm' with no zone becomes null",
                                          "Money to decimal strings ('422690.0000'), never floats",
                                          "Units to PKR per tola; per-10 g and lakh figures converted"]),
           lst("sim", "Filter (news)", ["89 items in, 31 kept", "41 copies of the same wire stories merged",
                                         "17 off-topic items (cricket, weather) dropped",
                                         "Tags: 9 geopolitics · 6 local.pk · 7 macro.us · 3 markets.crypto · 6 other"])]),

    S(1, "Data", "sequential", "22:20 PKT", "Store and index: append-only",
      "Everything is appended, never overwritten: each value with its source, its time, <b>available_at</b> (when we got it) and <b>stored_at</b> (when the store wrote it). Raw tool output and article copies are kept, so a replay months from now sees exactly what was known tonight.",
      active=["store", "index"], flows=[["p_filter", "store", "", "flow"], ["store", "index", "index", "flow"]],
      set={"store": "+64 rows", "index": "updated"},
      art=[code("real", "One stored row: today's real TT-bar sell (the store's own stamps are illustrative)",
                '{\n  "name": "gold.pk.rwp.tt_bar.tola_24k",\n  "side": "sell",\n  "value": "422690.0000",\n  "unit": "PKR/tola",\n  "observed_at": "2026-10-29T17:20:08Z",\n  "available_at": "2026-10-29T17:20:08Z",\n  "stored_at": "2026-10-29T17:20:09Z",\n  "status": "unverified",\n  "raw_ref": "raw/2026/10/29/live_gold_rate-172008.json"\n}')]),

    S(1, "Trigger", "sequential", "22:23 PKT", "The detector flags breaking news",
      "The detector reads each new batch cheaply: big price moves by rule, and a surface scan of new headlines. At 22:23 PKT three outlets carry the same story within 20 minutes.",
      active=["detector", "events"], flows=[["store", "detector", "new items", "flow"], ["detector", "events", "breaking", "flow"]],
      set={"detector": "BREAKING", "events": "fired"},
      art=[msg("sim", "Detector", "Event triggers",
               "BREAKING · geopolitics.conflict: strikes reported near a major Gulf shipping lane; two navies on alert; Brent oil +4.1% in late trade. 3 sources in 20 minutes. World gold hasn't reacted in our last reading (22:17 PKT).")]),

    S(1, "Trigger", "sequential", "22:25 PKT", "A cycle starts: cutoff fixed, guardrails on",
      "The event trigger asks the session runner for an unscheduled full review. The budget governor checks today's Max-plan budget, and the guardrails confirm paper-only mode. The cycle's information cutoff is fixed: every producer answers as of 22:25 PKT.",
      active=["events", "runner", "guard", "orch"],
      flows=[["events", "runner", "wake", "flow"], ["runner", "guard", "check", "flow"], ["guard", "orch", "start cycle", "flow"]],
      set={"runner": "budget ok", "guard": "paper only"}, orch="cycle started · cutoff 22:25 PKT",
      art=[kv("sim", "This cycle", [["Trigger", "event: breaking geopolitics"], ["Mode", "live"],
                                    ["Information cutoff", CUT1 + " (22:25 PKT)"],
                                    ["Root run", "run_01M64B33… (every Report in this cycle shares it)"],
                                    ["Budget", "full review 2 of 4 allowed today"], ["Model", "pinned version"]])]),

    S(1, "Knowledge", "parallel", "22:25 PKT", "Fact readers recall what was known at the cutoff",
      "The context builder asks the memory and fact readers, the registries and the knowledge graph <b>at the same time</b>. Every read passes the <b>time gate</b>: nothing stored after the 17:25:00Z cutoff can be read, so a replay later sees exactly what tonight's cycle saw.",
      active=["context", "memory", "registry", "graph"],
      flows=[["context", "memory", "cutoff", "flow"], ["context", "registry", "lists", "flow"], ["context", "graph", "entities", "flow"]],
      set={"memory": "gate 17:25Z", "registry": "loaded", "graph": "4 paths"},
      art=[kv("sim", "The time gate, on every read", [
          ["Cutoff", CUT1 + " (22:25 PKT)"],
          ["Readable", "live records with stored_at at or before the cutoff, plus this cycle's own Reports (same root run)"],
          ["Not readable", "the 22:30 PKT news batch (stored 17:30:11Z, while this cycle runs), replays and tests"],
          ["If asked anyway", "NOT_AVAILABLE_AT_CUTOFF"]]),
           lst("sim", "Memory & fact readers, as of the cutoff", [
               "prices() → today's TT, world and dollar readings (22:20 PKT)",
               "memory(kind=lesson) → lsn_01M5C563… (approved 20 Oct): the local rate follows world rises within about one session, at the fixing",
               "memory(kind=lesson) → lsn_01M4QJ0B… (approved 12 Oct, from an event study): after a geopolitical spike with no escalation, about half the move faded within 10 sessions",
               "memory(kind=past_prediction) → 1 resolved call, held back for stage 2",
               "The account, open calls and open cases: locked until the blind view"]),
           lst("sim", "Knowledge graph: paths from the story to gold", [
               "shipping lane → oil ↑ → inflation expectations ↑ → gold ↑",
               "conflict → safe-haven buying → gold ↑",
               "oil ↑ → Pakistan's import bill ↑ → rupee ↓ → local gold ↑",
               "conflict → dollar ↑ (sometimes) → gold ↓ (offset)"]),
           lst("computed", "Registries", ["59 categories · 24 metrics · 7 resolution rules · 11 producers",
                                           "The allowed lists are injected into every agent's output schema"])]),

    S(1, "Knowledge", "sequential", "22:25 PKT", "Stage 1 of the prompt pack: no account, no past calls",
      "Code builds the pack in <b>two stages</b>. Stage 1 holds only prices, the trigger, the specialists' digests (once they arrive), up to 3 lessons and the goal file. The account, open calls, open cases and past calls wait in stage 2, which opens only after the orchestrator writes a blind view.",
      active=["context", "orch", "store"], flows=[["store", "context", "prices digest", "flow"], ["context", "orch", "stage 1 pack", "flow"]],
      set={"context": "stage 1"}, orch="reading stage 1 of the pack",
      art=[code("sim", "Stage 1 (excerpt)",
                "goal       paper-trade 24K gold per tola · research, not advice\n"
                "cutoff     29 Oct 2026, 22:25 PKT (17:25:00Z)\n"
                "prices     TT buy 421,490 · sell 422,690\n"
                "           world $4,022.25 (−0.80%)\n"
                "           dollar 277.50 / 280.00 · real, 22:20 PKT\n"
                "trigger    breaking · geopolitics.conflict · 3 source ids\n"
                "lessons    " + LES + "\n"
                "digests    added when the five Reports return\n"
                "views on   TT-bar sell · flat band ±0.5% · 14 days\n"
                "costs      Rs 2,000 packing + Rs 1,200 spread = Rs 3,200 (0.76%)  [computed]"),
           kv("sim", "Stage 2, locked until the blind view", [
               ["Gateway answer", "RECORD_LOCKED_UNTIL_BLIND"],
               ["Locked", "the account, positions and exits · open calls · open cases · open_items · other cycles' predictor Reports · the memory analyst"],
               ["Memory section", "past calls and scores, at most 1,500 tokens"]])]),

    S(1, "Specialists", "parallel", "22:26 PKT", "The orchestrator asks all five specialists at once",
      "Every specialist is asked, with the same cutoff, so each one is scored every time and trust can be learned. News owns the breaking story, so the orchestrator asks it for a deep pass. The gateway checks each Request, logs it and counts the budget.",
      active=["orch", "gateway"] + SPEC,
      flows=[["orch", "s_news", "ask", "ask"], ["orch", "s_voices", "", "ask"], ["orch", "s_tech", "", "ask"],
             ["orch", "s_macro", "", "ask"], ["orch", "s_local", "", "ask"]],
      orch="asked 5 specialists",
      art=[code("sim", "The Request to news (the other four get the same with depth normal)",
                '{\n  "asset": "gold.pk.24k",\n  "question": "Breaking: strikes near a Gulf shipping lane. What could move gold in Pakistan over the next 14 days?",\n  "as_of": "2026-10-29T17:25:00Z",\n  "horizon_days": 14,\n  "depth": "deep"\n}')]),

    S(1, "Specialists", "parallel", "22:26 PKT", "Code picks each specialist's pass: surface or deep",
      "The runtime, not the model, picks each pass before the session starts and logs why (<b>pass_reason</b>). Deep runs when a watch test trips, the last deep pass is 7 days old, 3 surface passes since the last deep one were marked minor or major (or one was marked major), a big calendar event falls in the window, or the orchestrator asks. A deep pass is a Request with depth deep. Otherwise the pass is surface (no_trigger), and the specialist itself says how much its new items matter (<b>change_size</b>: none, minor or major). Code counts those for the next time.",
      active=SPEC + ["readers"],
      flows=[["s_news", "readers", "new titles", "flow"], ["s_tech", "readers", "", "flow"], ["s_local", "readers", "", "flow"]],
      set={"s_news": "DEEP", "s_voices": "DEEP", "s_tech": "SURFACE", "s_macro": "SURFACE", "s_local": "SURFACE"},
      art=[table("sim", "Passes picked by the runtime", ["Specialist", "New since builds_on", "Pass · pass_reason"], [
          ["News", "31 items, incl. a 3-source breaking story", "DEEP · orchestrator_asked (breaking story in its category)"],
          ["Market voices", "2 videos and 1 signal post", "DEEP · changes_built_up (3 minors since 24 Oct)"],
          ["Technicals", "today's candle −0.8%, inside the 5-day range", "SURFACE · no_trigger"],
          ["Macro", "nothing new in its categories", "SURFACE · no_trigger"],
          ["Local market", "TT −Rs 410; no fixing read", "SURFACE · no_trigger"]]),
           kv("sim", "Also filled in by code", [
               ["Request depth", "deep for news and market voices; normal for the rest"],
               ["builds_on", "each one's own Report from today's 14:30 PKT daily review"],
               ["deep_age_hours", "news 30 · voices 125 · technicals 56 · macro 80 · local 30"],
               ["new_items_seen", "news 31 · voices 3 · technicals 1 · macro 0 · local 2"],
               ["Memory", "each specialist reads its own last Report with last_run(); none reads another's"]])]),

    S(1, "Specialists", "parallel", "22:27–22:38 PKT", "News goes deep: three sub-agents in parallel",
      "News is a composite. Its geopolitics, breaking-news and crypto sub-agents run <b>in parallel</b>. The geopolitics sub-agent reads the source articles, finds one more itself (marked unverified) and checks the graph for similar past events. It owns geopolitics, so on this deep pass it opens case GEO-17; code stamps the price at open, the deadline and the event-study prior. The case stays open after tonight: quiet days update it, they don't close it. A deep pass must also settle every item on its watch list.",
      active=["s_news", "readers", "analysis", "graph"],
      flows=[["s_news", "readers", "search · documents", "ask"], ["readers", "s_news", "articles", "reply"],
             ["s_news", "graph", "similar events", "ask", {"lab": [598, 340, "end"]}]],
      set={"s_news": "DEEP · 3 sub-agents"},
      art=[lst("sim", "Geopolitics sub-agent: its tool calls and pack", [
          "news_search('shipping lane strikes', since 20:00 PKT) → 12 results",
          "get_document × 3 → stored copies of the wire stories",
          "graph.similar_events('shipping-lane escalation') → 4 past events",
          "Study row in its pack: median +1.9% by session 5; about half faded by session 10"]),
           kv("sim", "Case GEO-17 (moves on the TT-bar sell, from the price at open)", [
               ["Record", CAS + " · write-once · label GEO-17 by code"],
               ["Opened by", "news.geopolitics, the owner of geopolitics.conflict, in its deep Report " + GEO_RPT1],
               ["Price at open", "TT Rs 422,690 · world $4,022.25 (" + OBS_TT1 + " · " + OBS_W1 + "): the stored values in force at the cutoff (real prices)"],
               ["Disruption · 20%", "+4% to +7%"],
               ["Contained · 60%", "+1.5% to +3.5%"],
               ["De-escalation · 20%", "−1.5% to +0.5%"],
               ["Expected", "+2.5% (code)"],
               ["Window", "12 sessions → 13 Nov (code; 9 Nov is a holiday)"],
               ["Status at open", "developing"],
               ["Prior", "geopolitical events, association rate (proxy), n_ind 12 (code)"]]),
           table("sim", "Watch items: a deep pass sets every disposition", ["Watch item", "Test (code checks it)", "Disposition"], [
               ["Gulf tension lifts gold (from 28 Oct)", "world gold spot, pct_change over 1 day, ge +1.5", "carried: not yet"],
               ["Crypto sell-off spills into gold (from 28 Oct)", "world gold spot, pct_change over 1 day, le −1", "dropped: weak link"],
               ["Disruption scenario", "world gold spot, pct_change over 5 days, ge +4", "new"],
               ["De-escalation", "world gold spot, level, lt 4000", "new"]])]),

    S(1, "Specialists", "sequential", "22:27–22:36 PKT", "Market voices extracts other people's forecasts",
      "It reads the new transcripts and posts, takes each forecast in the forecaster's own words and units, converts the units in code, and looks up each forecaster's track record. All names are fictional.",
      active=["s_voices", "readers", "tracks"],
      flows=[["s_voices", "readers", "transcripts", "ask"], ["s_voices", "tracks", "track records", "ask", {"lab": [1232, 652, "start"]}]],
      set={"s_voices": "DEEP · 4 calls"},
      art=[table("sim", "Forecasts extracted (fictional voices)", ["Who", "Said", "Converted", "Deadline", "Record"], [
          ["Gold Desk PK (YouTube, Urdu)", "“Sona 4 lakh 40 hazar tak jayega, November ke end tak”", "Rs 440,000/tola (+4.1%)", "30 Nov · stated", "14 calls · 43% hit"],
          ["TraderAhmed_FX (Telegram)", "“XAUUSD BUY 4020, TP 4150, SL 3980”", "$4,150 (+3.2%)", "none · not scored", "31 signals · no skill"],
          ["MetalMind (YouTube)", "“Gold to $4,500 in two weeks!!”", "$4,500 (+11.9%)", "12 Nov · inferred", "9 calls · 22% hit"],
          ["Meridian Bank research", "“Q1 2027 average $4,250”", "$4,250 average", "31 Mar 2027", "6 calls · 3.1% avg error"]]),
           lst("sim", "Crowd reading", ["4 of 4 directional voices are bullish: crowded",
                                         "The two with the best records expect the smallest moves",
                                         "Karachi WhatsApp relay: jewellers buying back Rs 3,000 under the rate tonight"])]),

    S(1, "Specialists", "parallel", "22:27–22:30 PKT", "Technicals, macro and local re-issue their views",
      "The three surface passes run <b>in parallel</b> and take a few minutes. Each loads its last Report with last_run(), re-issues the view from today's price, and writes a <b>continuity block</b>: what it builds on, whether its view changed, and what it is watching. A view may be 'carried' only if the price moved less than the ±0.5% flat band; otherwise code marks it 'revised'.",
      active=["s_tech", "s_macro", "s_local", "analysis", "readers"],
      flows=[["s_tech", "analysis", "today's candle", "ask"], ["s_local", "readers", "prices", "ask", {"lab": [1032, 706, "start"]}],
             ["s_macro", "readers", "series", "ask", {"lab": [924, 706, "start"]}]],
      art=[kv("sim", "Technicals: its continuity block", [
          ["builds_on", "rpt_01M63G2V… (29 Oct, 14:30 PKT daily review, surface) · sha256:2c4e…"],
          ["view_status", "carried: TT moved −0.10% since then, inside the ±0.5% flat band"],
          ["watch wch_01M5YB5R…A1", "“World gold above $4,066” · until 12 Nov · carried"],
          ["its test", "series gold.world.spot.usd_oz · side spot · measure level · window null · op gt · threshold 4066 (code reads the latest stored price)"],
          ["watch wch_01M5YB5R…B7", "“World gold below $4,012” · until 12 Nov · carried · same test, op lt, threshold 4012"],
          ["pass", "surface · pass_reason no_trigger · change_size minor · deep_age_hours 56 · new_items_seen 1"]]),
           digest("sim", "Technicals", "SURFACE", "no_trigger · change_size minor", [0.30, 0.45, 0.25], [
               "Today's world candle: high $4,066.41, low $4,012.29, now $4,022.25, closing near its low (real)",
               "TT range today Rs 420,148–423,728 (real)",
               "RSI(14) 46, 20-day average $4,051: sideways",
               "Support $4,000–4,012 · resistance $4,066, then $4,100"], vs="carried"),
           digest("sim", "Macro", "SURFACE", "no_trigger · change_size none", [0.35, 0.40, 0.25], [
               "Builds on its 14:30 PKT Report today; TT −0.10% since, inside the band, so the view is carried",
               "Dollar firmer today; no US data until next week",
               "An oil spike can lift inflation expectations, which supports gold"], vs="carried"),
           digest("sim", "Local market", "SURFACE", "no_trigger · change_size minor", [0.40, 0.40, 0.20], [
               "TT sell Rs 422,690 vs parity Rs 422,336 at Rs 280/$: premium +0.08% (real, computed)",
               "sarafa card Rs 415,200; fixing not read today (real)",
               "Wedding season starting: demand picking up",
               "Thin buy-back reported tonight"], vs="carried")]),

    S(1, "Specialists", "parallel", "22:38 PKT", "Five Reports come back as five digests",
      "Each specialist returns the same Report shape. The gateway validates it, stamps <b>stored_at</b>, stores and hashes it, and hands the orchestrator a short <b>digest</b>. They were stored after the 17:25:00Z cutoff, but the same-root rule lets this cycle read its own Reports. The Report from News's geopolitics sub-agent also carried the new case: code stored the case in the same transaction, with a Receipt. The digest leaves it out, because cases stay locked until the blind view. Stage 1 of the pack is now complete.",
      active=SPEC + ["gateway", "orch", "chain"],
      flows=[["s_news", "orch", "Report", "reply"], ["s_voices", "orch", "", "reply"], ["s_tech", "orch", "", "reply"],
             ["s_macro", "orch", "", "reply"], ["s_local", "orch", "", "reply"], ["gateway", "chain", "stored · hashed", "flow", {"lab": [580, 642, "start"]}]],
      set={"chain": "+5 reports · 1 case"}, orch="reading 5 digests",
      art=[digest("sim", "News (composite)", "DEEP", "orchestrator_asked", [0.52, 0.31, 0.17], [
          "Strikes near a shipping lane; oil +4.1%; world gold hasn't reacted in our data yet",
          "Main risk: shipping on the lane disrupted; counter-case: a quick ceasefire",
          "Crypto sub-agent: bitcoin −6% in 24 h, risk-off; weak link to gold",
          "Watch list: 2 new · 1 carried · 1 dropped"], vs="revised"),
           table("sim", "All five views, from TT sell Rs 422,690, 14 days", ["Specialist", "Pass", "Up", "Flat", "Down", "View"], [
               ["News", "DEEP", ".52", ".31", ".17", "revised"], ["Market voices", "DEEP", ".45", ".35", ".20", "revised"],
               ["Technicals", "SURFACE", ".30", ".45", ".25", "carried"], ["Macro", "SURFACE", ".35", ".40", ".25", "carried"],
               ["Local market", "SURFACE", ".40", ".40", ".20", "carried"]]),
           code("sim", "Stored with the geopolitics Report, left out of every digest",
                "report        " + GEO_RPT1 + " · news.geopolitics · deep pass\n"
                "case_actions  open · " + CAS + " · GEO-17 · sha256:3d8a…\n"
                "receipt       rcp_01M64BSZ… · write_case · accepted\n"
                "case as_of    " + CUT1 + ", the cycle's cutoff\n"
                "text check    no case label or cas_ id in its summary, findings, view or watch text (else CASE_TEXT_LEAK) ✓\n"
                "digest        built without case_actions: cases stay locked until the blind view")]),

    S(1, "Orchestrator", "sequential", "22:39 PKT", "Blind view: first, a view without its own past",
      "From stage 1 alone, the orchestrator writes a <b>blind view</b>. Until its Receipt exists, the gateway answers RECORD_LOCKED_UNTIL_BLIND to any read of the account, positions, open calls, cases and case events, other cycles' predictor Reports or the memory analyst; resolved past calls simply wait in stage 2 of the pack. Tonight there is no open call, and the case News opened minutes ago is locked too. The rule is the same every cycle, so blind and final views can always be compared.",
      active=["orch", "chain", "gateway"],
      flows=[["orch", "chain", "blind view", "ask"], ["chain", "orch", "receipt", "reply"]],
      set={"chain": "+1 blind view"}, orch="blind view written",
      art=[code("sim", "write_opinion, stage blind",
                "report     rpt_01M64BXY… · opinion_stage blind\n"
                "read       stage 1 only: prices, trigger, 5 digests, 2 lessons\n"
                "from       TT sell Rs 422,690 · 14 days\n"
                "view       up .46 · flat .34 · down .20\n"
                "receipt    rcp_01M64BXY… · accepted\n"
                "run event  blind_view")]),

    S(1, "Knowledge", "sequential", "22:40 PKT", "Reveal: stage 2 opens after the blind Receipt",
      "With a blind Receipt in the run, the gateway logs a <b>reveal</b> and the context builder adds stage 2: the account and open calls; then the <b>open-cases table</b>, facts only, with the move since each case opened measured by code; then past calls and scores, in a memory section of at most 1,500 tokens. GEO-17 is readable because this cycle opened it (the same-root rule). Every id behind a table row is logged in read_ids. Past calls appear as records with an id and a cutoff, never as 'your view'.",
      active=["context", "memory", "orch"],
      flows=[["memory", "context", "calls · cases", "flow"], ["context", "orch", "stage 2 pack", "flow"]],
      set={"context": "stage 2", "memory": "1 past call · 1 case"}, orch="reveal · reading stage 2",
      art=[code("sim", "Stage 2 (excerpt)",
                "event       reveal · after rcp_01M64BXY…\n"
                "account     cash Rs 850,000 · no holdings\n"
                "open calls  none\n"
                "open cases  GEO-17 · opened 29 Oct · news.geopolitics\n"
                "            developing · 0 of 12 sessions\n"
                "            since open: world 0.00% · TT 0.00%\n"
                "past calls  prd_01M488RT… (cutoff 2026-10-06T09:30:00Z)\n"
                "            BUY · hit its target on 17 Oct\n"
                "scores      76 resolved calls · n_ind 6: too few to judge skill\n"
                "graph       4 paths from the story to gold\n"
                "size        memory section 640 of 1,500 tokens; the cases table sits outside it")]),

    S(1, "Specialists", "sequential", "22:40–22:44 PKT", "Cross-questioning geopolitics, in its own thread",
      "Each specialist's session stays open for this cycle, so the orchestrator can go back and push where the decision hinges. Sessions are never resumed in a later cycle: memory lives in the store. Every message, both ways, is logged; follow-up answers are never scored.",
      active=["orch", "s_news", "s_threads", "gateway"],
      flows=[["orch", "s_news", "question", "ask"], ["s_news", "orch", "answer", "reply"]],
      set={"s_threads": "4 threads"}, orch="cross-questioning geopolitics",
      art=[msg("sim", "Orchestrator", "Geopolitics", "Within 7 days, how likely is a disruption of shipping, and what would it do to gold? How fast do these spikes fade here?"),
           msg("sim", "Geopolitics", "Orchestrator", "Disruption within 7 days: about 20%; then the TT-bar sell +4% to +7% within 1–5 sessions. Contained (60%): +1.5% to +3.5%, fading after week 1. De-escalation (20%): −1.5% to +0.5%, most of it given back.", reply=True),
           msg("sim", "Orchestrator", "Geopolitics", "What would change your mind?"),
           msg("sim", "Geopolitics", "Orchestrator", "A ceasefire statement or the lane reopening. I'd cut my up-probability to about 0.35.", reply=True)]),

    S(1, "Specialists", "sequential", "22:44–22:47 PKT", "…then technicals, market voices and local",
      "Short questions, one thread each, asked one after another because each answer can change the next question.",
      active=["orch", "s_tech", "s_voices", "s_local", "s_threads"],
      flows=[["orch", "s_tech", "", "ask"], ["s_tech", "orch", "", "reply"], ["orch", "s_voices", "", "ask"],
             ["s_voices", "orch", "", "reply"], ["orch", "s_local", "", "ask"], ["s_local", "orch", "", "reply"]],
      orch="cross-questioning 3 more",
      art=[msg("sim", "Orchestrator", "Technicals", "If world gold breaks $4,066 tomorrow, does your view change?"),
           msg("sim", "Technicals", "Orchestrator", "Yes. A daily close above $4,066 turns the short-term trend up, with resistance at $4,100–4,150. It's on my watch list. A close below $4,012 opens $3,980.", reply=True),
           msg("sim", "Orchestrator", "Market voices", "Is the bullish view crowded?"),
           msg("sim", "Market voices", "Orchestrator", "Yes: 4 of 4 directional voices are bullish. The two with the best records expect only +2% to +3%. MetalMind's $4,500 call has a poor record.", reply=True),
           msg("sim", "Orchestrator", "Local market", "How fast does a world jump reach Karachi, and what does an exit cost?"),
           msg("sim", "Local market", "Orchestrator", "The TT bar moves the same evening. Tomorrow's association fixing, around 13:00 PKT, includes it at Rs 100 per $1. Buy-back is thin, so an exit could cost up to Rs 3,000 more than usual.", reply=True)]),

    S(1, "Orchestrator", "sequential", "22:48 PKT", "The orchestrator reasons: for, against, unknowns",
      "Its reasoning is a structured board, not a hunch. The question is fixed by the contract: <b>from today's price, after costs, is a gain more likely than not?</b> Code does the arithmetic.",
      active=["orch", "memory"], flows=[["memory", "orch", "lessons", "flow"]], orch="reasoning",
      art=[board("sim", "From TT sell Rs 422,690 (real), over 14 days, after Rs 3,200 round-trip costs: is a gain more likely than not?",
                 ["The shock isn't in our last world price yet (22:17 PKT, before the story)",
                  "Even the contained scenario (60%) means +1.5% to +3.5%",
                  "Open cases: GEO-17 has used 0 of 12 sessions; nothing has moved since it opened",
                  "Local follows world within about a session (approved lesson)",
                  "Wedding-season demand is starting"],
                 ["Technicals neutral; today closed near the low",
                  "The crowd is already bullish",
                  "Approved lesson: about half of such spikes faded within 10 sessions",
                  "Thin buy-back raises the exit cost",
                  "The dollar firmed today, which can offset"],
                 ["Will shipping be disrupted? (about 20%)", "Will the dollar spike too?"]),
           kv("computed", "Scenario arithmetic, done by code (simulated scenarios, real price)", [
               ["Expected TT-bar move (GEO-17, code)", "0.2 × 5.5% + 0.6 × 2.5% + 0.2 × (−0.5%) = +2.5% ≈ Rs 10,570 per tola"],
               ["Round-trip cost", "Rs 3,200 = 0.76%"],
               ["Expected net after costs", "about +1.7%, with a wide spread of outcomes"]])]),

    S(1, "Orchestrator", "sequential", "22:50 PKT", "Out of the box: it builds a tool nobody owns",
      "It will need the same sum every day while case GEO-17 or this call is open: how much of the expected move is left after costs. No specialist owns that, because it mixes a specialist's case, the Karachi price and costs. So under the split-by-owner rule the orchestrator builds it itself, in the workshop, to a fixed reference spec. The moves since the case or call come from one code function, move_since(), which no agent calls. It passes the spec's tests in the sandbox and waits for <b>your approval</b>. Tonight's decision uses only approved tools.",
      active=["orch", "workshop", "you"], flows=[["orch", "workshop", "spec + tests", "flow"], ["workshop", "you", "approve?", "flow"]],
      set={"workshop": "tests 6/6", "you": "1 to approve"}, orch="proposed a new tool",
      art=[code("sim", "Tool proposal",
                "name     remaining_move_after_costs      owner: orchestrator\n"
                "input    a case id or a prediction id (exactly one)\n"
                "tests    spec and 6 tests from reference.remaining_move · all pass\n"
                "output   a tool Report, view null, 9 metrics: move since (world, TT), sessions and window used, expected, share done, remaining, round-trip cost, net\n"
                "reads    the case and its events, or the call · prices, through the time gate\n"
                "locked   until the blind view, every cycle\n"
                "status   proposed → waiting for your approval in Telegram")]),

    S(1, "Jev", "parallel", "22:52 PKT", "Jev: the same questions under three scenarios",
      "Jev is weak at arithmetic, so code computes every number first and puts it in the state. The orchestrator sends the same questions with three versions of the state, each weighting one scenario, <b>in parallel</b>, and compares the probabilities.",
      active=["orch", "jev"], flows=[["orch", "jev", "state + questions", "ask"], ["jev", "orch", "stamps", "reply"]],
      set={"jev": "12 stamps"}, orch="asking Jev · 3 scenarios",
      art=[table("sim", "Jev's stamps (probability of yes)", ["Question", "Escalation", "Base", "De-escalation"], [
          ["Buy 1 tola now at Rs 422,690 + packing?", ".66", ".55", ".34"],
          ["Buy 2 tola now?", ".31", ".22", ".09"],
          ["Wait for a dip instead?", ".29", ".38", ".57"],
          ["Strength of the buy case, 1–5 (most likely)", "4", "3", "2"]]),
           lst("sim", "Reading the stamps", ["Base and escalation agree on a buy; de-escalation doesn't → keep the size small",
                                              "No scenario supports 2 tola"])]),

    S(1, "Orchestrator", "sequential", "22:55 PKT", "Decision: weigh by track record, then decide",
      "Specialists are weighted by their track records in this kind of situation, which are learned and gated. The orchestrator's final view can differ from the weighted average and from its own blind view. All three are recorded and scored; only the final view counts in its track record.",
      active=["orch", "trust"], flows=[["trust", "orch", "weights", "flow", {"lab": [748, 388, "start"]}]], orch="deciding",
      art=[table("sim", "Trust weights for 'conflict escalation' (learned)", ["Specialist", "Weight", "Based on"], [
          ["News", ".30", "41 scored views in conflict situations"], ["Technicals", ".20", "38 views"],
          ["Macro", ".20", "36 views"], ["Local market", ".15", "35 views"], ["Market voices", ".15", "29 views"]]),
           kv("computed", "Views side by side (up / flat / down)", [
               ["Weighted ensemble", ".41 / .38 / .21"],
               ["Blind view (stage 1)", ".46 / .34 / .20"],
               ["Final view (stage 2)", ".50 / .32 / .18"],
               ["Why final is higher", "Cross-questioning confirmed the shock isn't priced yet, and Jev's base case agrees"]])]),

    S(1, "Decision", "sequential", "22:57 PKT", "write_prediction: checked, hashed, with a snapshot",
      "The prediction is checked field by field, hashed and stored write-once before any outcome can be known. The same write stores a <b>decision snapshot</b>: exactly what the orchestrator saw, so a later review never has to guess.",
      active=["orch", "predict", "chain", "gateway"],
      flows=[["orch", "predict", "write_prediction", "ask"], ["predict", "chain", "hash + snapshot", "flow"], ["predict", "orch", "receipt", "reply"]],
      set={"predict": "BUY 1 tola", "chain": "+3 records"}, orch="prediction written",
      art=[code("sim", "The prediction (prices are real)",
                "call       BUY · one 1-tola bar\n"
                "entry      TT-bar sell now, Rs 422,690 + Rs 2,000 packing = Rs 424,690\n"
                "money      Rs 424,690 = 50% of Rs 850,000 (simulated season cash)\n"
                "target     TT-bar buy ≥ Rs 434,000 by 12 Nov\n"
                "stop       TT-bar buy ≤ Rs 418,500\n"
                "reward     9,310 : 6,190 risk = 1.5\n"
                "expected   +1.7% · confidence 0.56 · P(E) 0.54\n"
                "journal    base rate P(E) 0.41 at the cutoff → 0.54 (adjustment_reason: the shock isn't priced yet)\n"
                "signposts  world gold +4% within 5 days · world gold below $4,000 · open-market dollar +1% within 5 days\n"
                "checks     after each fixing; 2, 5, 9 and 12 Nov\n"
                "why        The shock isn't in the price yet, and even the contained scenario pays after costs. Small size because a quick de-escalation and thin buy-back cut against it.\n"
                "snapshot   snp_01M64CY0…\n"
                "receipt    " + PRD1 + " accepted · sha256:7f3c…e91a"),
           code("sim", "Its decision snapshot (snp_01M64CY0…)",
                "packs      stage 1 sha256:1b9e… · stage 2 sha256:c71d… (bytes kept at packs/<hash>)\n"
                "seen       rpt_01M64BV2… news    sha256:5a1f…\n"
                "           rpt_01M64BQV… voices  sha256:e02c…\n"
                "           rpt_01M64BBM… tech    sha256:9b3a…\n"
                "           rpt_01M64BAQ… macro   sha256:44d7…\n"
                "           rpt_01M64BC3… local   sha256:0fe8…\n"
                "           signals shown · digest_builder_version 1.2.0\n"
                "read_ids   41 record ids, logged as they were read, including the case and the 2 price ids behind its stage-2 row\n"
                "lessons    " + LES + "\n"
                "blind      rpt_01M64BXY… (up .46)\n"
                "runtime    model example-model-id · Claude Code version · prompt and code file hashes"),
           kv("sim", "Its views (write_opinion)", [["Blind, stage 1", "up .46 · flat .34 · down .20"],
                                                  ["Final, stage 2", "up .50 · flat .32 · down .18"],
                                                  ["80% range", "Rs 416,000–436,000"]])]),

    S(1, "Decision", "sequential", "22:57 PKT", "Paper ledger: guards, then a paper fill",
      "Code, not the model, makes the fill, and only after the guards pass. Nothing can place a real order.",
      active=["predict", "ledger", "guard"], flows=[["predict", "ledger", "paper order", "flow"], ["guard", "ledger", "checks", "flow"]],
      set={"ledger": "filled"},
      art=[kv("sim", "Paper fill at today's real price", [
          ["Guards", "price 2 minutes old ✓ · enough cash ✓ · paper only ✓"],
          ["Fill", "1-tola bar at TT sell Rs 422,690 + Rs 2,000 packing"],
          ["Cash", "Rs 850,000 → Rs 425,310"],
          ["Marked at TT buy Rs 421,490", "−Rs 3,200 (the round-trip cost)"],
          ["Net worth", "Rs 846,800"]])]),

    S(1, "Decision", "sequential", "22:58 PKT", "The checks engine arms the exits",
      "From now on every new price is checked against the stop and the target, and the scheduled checks are booked.",
      active=["ledger", "checks"], flows=[["ledger", "checks", "position", "flow"]], set={"checks": "armed"},
      art=[lst("sim", "Armed", ["On every new price: stop (TT buy ≤ Rs 418,500) and target (≥ Rs 434,000)",
                                 "Scheduled checks: after each fixing; 2, 5, 9 and 12 Nov",
                                 "After a sale: keep watching for 2 weeks to learn whether the exit was right"])]),

    S(1, "Records", "parallel", "22:58 PKT", "Everything was logged",
      "Every step of every agent went into the run log as it happened. These records are what the learning layer, replays and future training use.",
      active=["runlog", "chain", "archive", "health"], flows=[["orch", "runlog", "216 events", "flow"]],
      set={"runlog": "216 events", "archive": "+1 session"},
      art=[lst("sim", "Records", ["Run log: every request, Report, message, question, answer and stamp, plus the blind_view and reveal events: 216 events, hash-chained",
                                   "Reports, case GEO-17, both views, the prediction and its snapshot: write-once and hashed, with a timestamp proof at midnight",
                                   "Session transcript archived (Claude Code deletes its own after 30 days)",
                                   "Heartbeat sent; encrypted off-site backup at 23:00"])]),

    S(1, "Learning", "parallel", "22:59 PKT", "Learning registers what will be scored",
      "Nothing is scored yet; the views resolve on 12 Nov and the case after 13 Nov. What matters now is that every call, and every case's expected size, is registered before the outcome can be known.",
      active=["score", "tracks", "trust"], flows=[["chain", "score", "views to resolve", "flow"], ["s_voices", "tracks", "4 forecasts", "flow", {"lab": [1241, 652, "start"]}]],
      set={"score": "8 views · 1 case", "tracks": "3 scorable"},
      art=[lst("sim", "Registered", ["8 views to resolve on 12 Nov: the orchestrator's blind and final views, 5 specialists and the weighted ensemble",
                                      "Only the final view counts in track records and trust weights; blind vs final shows whether its memory helps",
                                      "P(E) 0.54, scored against the as-of climatology",
                                      "GEO-17's size is scored after 13 Nov: the TT-bar move from open to the deadline, against the +2.5% expected at open. Later updates are shown, never counted",
                                      "4 forecasts: 3 scorable (first seen before their deadlines); TraderAhmed's has no deadline, so context only",
                                      "Trust weights change only after outcomes, and only at the fixed check points"])]),

    S(1, "Knowledge", "parallel", "22:59 PKT", "The knowledge layer grows",
      "New facts are appended. The prediction and its snapshot become readable memory, but only for cycles whose cutoff comes after they were stored. A lesson needs repeated evidence and approval (yours until phase 5, then a grader's with your 3-day veto), so none is added tonight.",
      active=["graph", "memory", "registry"],
      flows=[["orch", "graph", "new event", "flow"], ["orch", "memory", "records", "flow", {"sa": "top", "sb": "left", "at": [640, 150], "c": 40, "lab": [626, 344, "end"]}], ["workshop", "registry", "proposed tool", "flow"]],
      set={"graph": "+1 event", "memory": "+3 records", "registry": "1 proposed"},
      art=[lst("sim", "Appended", ["Graph: event node 'Gulf shipping-lane escalation', linked to oil, inflation expectations and Pakistan's import bill",
                                    "Memory: " + PRD1 + " and snp_01M64CY0…, stored 17:57:10Z; a cycle with an earlier cutoff can never read them",
                                    "Memory: case GEO-17 (" + CAS + "), stored 17:37:30Z, open until 13 Nov. Only its owner, News's geopolitics sub-agent, updates it, and each change is a new case_event, never an edit",
                                    "Registry: remaining_move_after_costs listed as proposed (owner: orchestrator)",
                                    "Lessons: none. Until phase 5 you approve each one; then a grader approves and you have 3 days to veto"])]),

    S(1, "Output", "sequential", "23:00 PKT", "Telegram: what you see",
      "One message to your phone, with the one thing that needs you.",
      active=["tg", "you"], flows=[["orch", "tg", "message", "flow"], ["tg", "you", "", "flow"]], set={"tg": "sent"},
      art=[tg("sim", "Gold · special review 22:25 PKT, 29 Oct (paper)\n"
                     "Breaking (simulated): strikes near a Gulf shipping lane; oil +4.1%.\n"
                     "Decision: BUY 1 tola at TT Rs 422,690 + Rs 2,000 packing.\n"
                     "Target Rs 434,000 · stop Rs 418,500 · by 12 Nov · confidence 0.56\n"
                     "View: up .50 / flat .32 / down .18. The crowd is bullish; best-record voices expect +2–3%.\n"
                     "Case GEO-17 (shipping lane) opened by News: expected +2.5% on the TT bar within 12 sessions, by 13 Nov.\n"
                     "Needs you: approve tool remaining_move_after_costs?  /approve_t17  /reject_t17\n"
                     "Research, not advice: real buys are your decision.")]),
]

DAY3 = [
    S(3, "Overview", "sequential", "30 Oct", "In between: Day 2",
      "Day 2 (simulated): world gold jumps; the TT bar follows the same evening, and the association fixing the next day. The checks engine re-marks the position on every price. In the evening you approve the new tool.",
      active=["you", "workshop", "checks", "ledger", "registry"], flows=[["you", "registry", "/approve_t17", "flow"]],
      set={"you": "approved", "workshop": "approved", "checks": "watching"}, cam="all",
      art=[lst("sim", "30 Oct", ["World gold $4,022 → $4,108 intraday",
                                  "TT sell Rs 422,690 → Rs 430,900 by evening",
                                  "World gold rises above $4,066 (it closes at $4,098): technicals' watch test wch_01M5YB5R…A1 trips, and code notes it for the next cycle",
                                  "No stop or target touched",
                                  "Case GEO-17 stays open. A case changes only through its owner's next Report, as a new case_event",
                                  "20:10 PKT, you: /approve_t17 → remaining_move_after_costs is now active (owner: orchestrator)"])]),

    S(3, "Trigger", "sequential", "31 Oct, 14:30 PKT", "The scheduled daily review, after the fixing",
      "A normal day: the scheduler starts the review after the association fixing. No breaking news.",
      active=["sched", "runner", "guard", "orch"],
      flows=[["sched", "runner", "14:30", "flow"], ["runner", "guard", "check", "flow"], ["guard", "orch", "start cycle", "flow"]],
      set={"runner": "budget ok", "guard": "paper only", "detector": None, "events": None}, orch="daily review · cutoff 14:30 PKT",
      art=[kv("sim", "This cycle", [["Trigger", "scheduled daily review"], ["Information cutoff", "2026-10-31T09:30:00Z (14:30 PKT)"],
                                    ["Root run", "run_01M68MPS…"], ["Mode", "live"]])]),

    S(3, "Data", "parallel", "31 Oct, 14:15 PKT", "Collectors: prices after the jump",
      "The same pipeline as Day 1: fetch, check, normalise, filter and store, with the sources in parallel. The prices from here on are simulated.",
      active=["src_prices", "src_news", "p_fetch", "p_check", "store"],
      flows=[["src_prices", "p_fetch", "", "flow"], ["src_news", "p_fetch", "", "flow"], ["p_fetch", "p_check", "", "flow"], ["p_check", "store", "append", "flow"]],
      set={"p_fetch": "4 sources", "p_check": "verified", "p_norm": None, "p_filter": "52 → 18", "store": "+58 rows", "index": None},
      art=[kv("sim", "Read at 14:15 PKT, 31 Oct", [
          ["World gold", "$4,105.60 /oz (+2.07% since 29 Oct, 22:17 PKT)"],
          ["TT bar", "buy Rs 430,050 · sell Rs 431,250 (+2.03%)"],
          ["Open-market dollar", "277.60 / 280.10"],
          ["Parity (FX) at Rs 280.10/$", "Rs 431,242"]])]),

    S(3, "Knowledge", "sequential", "14:30 PKT", "Stage 1: today's facts, without the open call",
      "Two days ago the orchestrator bought 1 tola, and News opened case GEO-17. Stage 1 shows neither the call, the position nor the case. It must first form a fresh view from today's facts, so its old call and the old story can't anchor it.",
      active=["context", "memory", "registry", "orch"],
      flows=[["memory", "context", "prices", "flow"], ["registry", "context", "approved tool", "flow"], ["context", "orch", "stage 1 pack", "flow"]],
      set={"memory": "gate 09:30Z", "registry": "tool active", "context": "stage 1", "graph": None}, orch="reading stage 1 of the pack",
      art=[code("sim", "Stage 1 (excerpt)",
                "goal       paper-trade 24K gold per tola · research, not advice\n"
                "cutoff     31 Oct 2026, 14:30 PKT (09:30:00Z)\n"
                "prices     TT buy 430,050 · sell 431,250\n"
                "           +2.03% in 2 days · world $4,105.60\n"
                "           dollar 277.60 / 280.10\n"
                "trigger    scheduled daily review\n"
                "lessons    " + LES + "\n"
                "digests    added when the five Reports return\n"
                "views on   TT-bar sell · flat band ±0.5% · 14 days\n"
                "costs      Rs 2,000 packing + Rs 1,200 spread = Rs 3,200 (0.74%)"),
           kv("sim", "Locked until the blind view", [
               ["Gateway answer", "RECORD_LOCKED_UNTIL_BLIND"],
               ["Locked", "the open call · the position and exits · open cases and case events · open_items · remaining_move_after_costs · Day 1's predictor Reports · the memory analyst"]])]),

    S(3, "Specialists", "parallel", "14:31 PKT", "All five asked again; code picks each pass",
      "A scheduled review sends the fixed Request template, with no free text, so nothing about the open call can leak to the specialists. The runtime picks each pass before the session. Technicals goes <b>deep</b> because the watch test it set on Day 1 tripped. News's geopolitics sub-agent gets its own open case back through last_run, with the move since open measured by code; no other specialist sees it.",
      active=["orch", "gateway"] + SPEC,
      flows=[["orch", "s_news", "ask", "ask"], ["orch", "s_voices", "", "ask"], ["orch", "s_tech", "", "ask"],
             ["orch", "s_macro", "", "ask"], ["orch", "s_local", "", "ask"]],
      set={"s_news": "SURFACE", "s_voices": "SURFACE", "s_tech": "DEEP", "s_macro": "SURFACE", "s_local": "SURFACE", "s_threads": None},
      orch="asked 5 specialists",
      art=[table("sim", "Passes picked by the runtime", ["Specialist", "New since builds_on", "Pass · pass_reason"], [
          ["News", "no new strikes since Day 1; lane open", "SURFACE · no_trigger"],
          ["Market voices", "1 new call", "SURFACE · no_trigger"],
          ["Technicals", "wch_…A1 tripped: world gold $4,098 on 30 Oct, above $4,066", "DEEP · watch_tripped"],
          ["Macro", "dollar slightly softer", "SURFACE · no_trigger"],
          ["Local market", "the fixing followed the world move", "SURFACE · no_trigger"]]),
           kv("sim", "Also filled in by code", [
               ["Request depth", "deep for technicals; normal for the rest"],
               ["deep_age_hours", "news 40 · voices 40 · technicals 96 · macro 120 · local 70"],
               ["new_items_seen", "news 18 · voices 1 · technicals 2 · macro 3 · local 2"],
               ["Own open cases (last_run)", "news.geopolitics only: k1 = GEO-17, folded · since open world +2.07% · TT +2.03% · 2 of 12 sessions (move_since) · plus the study row"],
               ["Blind audit", "none today. About 1 quiet day in 10, code runs one deep pass with no continuity block, to measure how sticky a view is"]])]),

    S(3, "Specialists", "sequential", "14:31–14:37 PKT", "Technicals runs deep: the breakout",
      "The deep pass calls the analysis tools: candles, indicators and levels. It must also settle every watch item it set before.",
      active=["s_tech", "analysis"], flows=[["s_tech", "analysis", "candles · RSI · levels", "ask"], ["analysis", "s_tech", "results", "reply"]],
      set={"s_tech": "DEEP · breakout"},
      art=[digest("sim", "Technicals", "DEEP", "watch_tripped", [0.42, 0.35, 0.23], [
          "Daily close $4,098, above the $4,066 resistance: a breakout",
          "RSI(14) 66: strong, near overbought",
          "New support $4,066; next resistance $4,150",
          "If the breakout fails, back to $4,066 (−1%)"], vs="revised"),
           table("sim", "Its watch items, settled", ["Watch item", "Disposition"], [
               ["wch_01M5YB5R…A1 · world gold above $4,066", "resolved: tripped on 30 Oct"],
               ["wch_01M5YB5R…B7 · world gold below $4,012", "dropped: now 2% away"],
               ["wch_01M68N1S…C3 · world gold back below $4,066 (breakout fails)", "new"],
               ["wch_01M68N1S…D9 · world gold above $4,150", "new"]])]),

    S(3, "Specialists", "parallel", "14:38 PKT", "Digests: the story is holding, the crowd is split",
      "Surface passes keep the standing assessment but always re-state the view <b>from today's price</b>. Each says how much its new items matter (change_size, shown next to the pass). The price has moved +2.03% since their last Reports, beyond the ±0.5% flat band, so code marks all five views 'revised'. That's what stops yesterday's story being counted twice. News's geopolitics sub-agent also updated its case: code stored a <b>case_event</b>, never an edit. Like the case itself, it stays out of the digests until the blind view.",
      active=SPEC + ["orch"],
      flows=[["s_news", "orch", "Report", "reply"], ["s_voices", "orch", "", "reply"], ["s_tech", "orch", "", "reply"],
             ["s_macro", "orch", "", "reply"], ["s_local", "orch", "", "reply"]],
      orch="reading 5 digests",
      art=[table("sim", "Views from TT sell Rs 431,250, 14 days", ["Specialist", "Pass", "Up", "Flat", "Down", "Note"], [
          ["News", "SURFACE · minor", ".40", ".38", ".22", "story holding; no new strikes"],
          ["Market voices", "SURFACE · minor", ".38", ".37", ".25", "new: Gold Desk PK “sell the spike, wait for 4 lakh 20 hazar” (Rs 420,000 by 15 Nov)"],
          ["Technicals", "DEEP", ".42", ".35", ".23", "breakout, near overbought"],
          ["Macro", "SURFACE · minor", ".35", ".42", ".23", "unchanged apart from the price"],
          ["Local market", "SURFACE · minor", ".36", ".42", ".22", "demand cooling at the higher price"]]),
           code("sim", "News's case update, stored as a case_event (not in the digest)",
                "event      " + CEV3 + " · update · case GEO-17 (" + CAS + ")\n"
                "by         news.geopolitics, in its surface Report " + GEO_RPT3 + " (case_updates, ref k1)\n"
                "as_of      2026-10-31T09:30:00Z\n"
                "status     developing → fading\n"
                "reweight   disruption .20 → .10 · contained .60 → .70 · de-escalation .20; ranges unchanged\n"
                "expected   0.1 × 5.5% + 0.7 × 2.5% + 0.2 × (−0.5%) = +2.2% (code)\n"
                "anchor     TT sell Rs 431,250 · world $4,105.60, stamped at as_of\n"
                "note       \"No new strikes; the lane is open.\"\n"
                "window     unchanged: 12 sessions, deadline 13 Nov, fixed at open")]),

    S(3, "Orchestrator", "sequential", "14:39 PKT", "Blind view: a fresh view before seeing its own call",
      "From stage 1 alone (today's prices, the five digests and the lessons) the orchestrator writes its view. It doesn't know yet that it holds gold, or how case GEO-17 stands. The Receipt unlocks stage 2.",
      active=["orch", "chain", "gateway"],
      flows=[["orch", "chain", "blind view", "ask"], ["chain", "orch", "receipt", "reply"]],
      set={"chain": "+1 blind view"}, orch="blind view written",
      art=[code("sim", "write_opinion, stage blind",
                "report     rpt_01M68N7W… · opinion_stage blind\n"
                "from       TT sell Rs 431,250 · 14 days\n"
                "view       up .36 · flat .41 · down .23\n"
                "why        A breakout, but near overbought; the news is holding, not escalating; local demand is cooling.\n"
                "receipt    rcp_01M68N7W… · accepted\n"
                "run event  blind_view")]),

    S(3, "Knowledge", "sequential", "14:39 PKT", "Reveal: the open call and the open case, as records",
      "Stage 2 opens. The open call is shown by its id and cutoff, never as 'your view'. A study found that a model shown its own earlier answer changed it less than half as often, and that the effect disappeared when the answer was labelled as someone else's. The open-cases table follows, facts only: the status (signals are shown in this run), the sessions used and the move since the case opened, all from code. It has no expected or remaining move; those come only from the tool, now unlocked.",
      active=["context", "memory", "orch"],
      flows=[["memory", "context", "open call · case", "flow"], ["context", "orch", "stage 2 pack", "flow"]],
      set={"context": "stage 2", "memory": "1 call · 1 case"}, orch="reveal · reading stage 2",
      art=[code("sim", "Stage 2 (excerpt)",
                "event       reveal · after rcp_01M68N7W…\n"
                "open call   " + PRD1 + "\n"
                "            (cutoff " + CUT1 + ")\n"
                "            BUY 1 tola · TT sell Rs 422,690 + packing\n"
                "            target TT buy ≥ Rs 434,000 by 12 Nov\n"
                "            stop TT buy ≤ Rs 418,500\n"
                "            view then: up .50 · flat .32 · down .18\n"
                "position    1 tola · cost Rs 424,690 · now +Rs 5,360\n"
                "since       2 of 14 days used · no signpost tripped\n"
                "open cases  GEO-17 · opened 29 Oct · news.geopolitics\n"
                "            fading · 2 of 12 sessions\n"
                "            since open: world +2.07% · TT +2.03%\n"
                "unlocked    remaining_move_after_costs · open cases")]),

    S(3, "Orchestrator", "sequential", "14:40 PKT", "The new tool: how much of the move is left?",
      "Now unlocked, the tool you approved on Day 2 takes the case's id and does the sums in code. Its first four numbers come from move_since(), the same code function behind the open-cases table; the rest follow the fixed formulas of its spec. On a cycle with signals hidden, the digest would drop the four 'specialist' numbers, because they come from News's case. The orchestrator reasons about the <b>remaining</b> move, never the original one.",
      active=["orch", "workshop"], flows=[["orch", "workshop", "run approved tool", "ask"], ["workshop", "orch", "result", "reply"]],
      orch="remaining move after costs",
      art=[kv("computed", "remaining_move_after_costs(case_id) on Day 3's simulated prices", [
          ["Asked", "case_id " + CAS + " (GEO-17) · prediction_id null"],
          ["Since GEO-17 opened", "world +2.07% · TT +2.03% · 2 of 12 sessions"],
          ["Expected now", "+2.2% (News's case update: fading, 10/70/20)"],
          ["Already done", "2.03% of 2.2% (about 92%)"],
          ["Remaining", "+0.17%"],
          ["Round-trip cost, 1 tola", "0.74% → net −0.57%: not worth it"]]),
           table("computed", "Its stored tool Report (rpt_01M68NA0…, view null)", ["Metric", "Value · class"], [
               ["move.since.world_pct", "2.0722 · fact"],
               ["move.since.local_pct", "2.0251 · fact"],
               ["move.since.sessions_used", "2 · fact"],
               ["move.since.window_used_pct", "16.6667 · fact"],
               ["move.expected_pct", "2.2000 · specialist"],
               ["move.share_done_pct", "92.0511 · specialist"],
               ["move.remaining_pct", "0.1714 · specialist"],
               ["move.round_trip_cost_pct", "0.7420 · fact"],
               ["move.remaining_net_pct", "−0.5706 · specialist"]])]),

    S(3, "Specialists", "sequential", "14:40–14:44 PKT", "Ambiguous: the memory analyst gives context",
      "Hold or take profit? The orchestrator logs the reason <b>ambiguous</b> and asks the memory analyst. It reads only stored records and has no forecasting tools: just the fact readers and its own code tool, similar_calls. Code checks every number and id. It gives <b>no view</b>. Its answer: a coin flip, from 3 independent windows, too few to lean on.",
      active=["orch", "s_memory", "gateway"],
      flows=[["orch", "s_memory", "context · ambiguous", "ask", {"sa": "left", "sb": "left", "at": [592, 904], "c": 30, "lab": [552, 646, "end"]}],
             ["s_memory", "orch", "Report · no view", "reply", {"sa": "left", "sb": "left", "at": [916, 578], "c": 44, "lab": [552, 664, "end"]}]],
      set={"s_memory": "context ask"}, orch="asking the memory analyst",
      art=[msg("sim", "Orchestrator", "Memory analyst",
               "context: What happened after our past calls that had already reached most of their expected move within 2 sessions? Reason: ambiguous."),
           code("sim", "Its Report (view: null)",
                "report    rpt_01M68NFT… · view: null\n"
                "pattern   Past calls that had reached ≥80% of their expected move within 2 sessions: by the end of the horizon, the price rose further in 3 of 6 and fell back in 3.\n"
                "sample    n 6 · n_ind 3 · raw 0.50 · prior 0.55 · k 100\n"
                "          shrunk 0.55 · interval95 0.45–0.64\n"
                "          prior = the base rate as of the cutoff (cited, not recomputed)\n"
                "label     ANECDOTE: n_ind is below 10\n"
                "cites     the outcomes of prd_01KX0H1Z… prd_01KX33EP…\n"
                "          prd_01KXDD1J… prd_01M0F84W… prd_01M0HTHK…\n"
                "          prd_01M488RT… (6 out_ records, with hashes)\n"
                "read      memory · get_prediction · store_as_of"),
           kv("sim", "Checks and limits, by code", [
               ["Numbers", "recomputed by code: all match"],
               ["Cited ids", "all 7 resolve (6 outcomes, 1 base-rate Report); no CITATION_MISMATCH"],
               ["Budget", "context ask 1 of 2 this week (at most 4 analyst sessions); work past the budget is skipped and logged as DEFERRED_BUDGET"],
               ["A/B test", "this cycle drew the 'shown' arm; on 'withheld' cycles code holds the answer back"]])]),

    S(3, "Specialists", "sequential", "14:44 PKT", "One question: is the breakout real without the news?",
      "Only one follow-up today, because only one thing is in doubt. The question names no call and no exit level; if it did, the gateway would flag LEAK_SUSPECTED.",
      active=["orch", "s_tech", "s_threads"], flows=[["orch", "s_tech", "question", "ask"], ["s_tech", "orch", "answer", "reply"]],
      set={"s_threads": "1 follow-up"}, orch="cross-questioning technicals",
      art=[msg("sim", "Orchestrator", "Technicals", "If the shipping-lane story de-escalates, does the breakout hold?"),
           msg("sim", "Technicals", "Orchestrator", "Probably not. Without the news, a fall back to $4,066 (−1%) is likely. The breakout alone isn't a reason for a new entry.", reply=True)]),

    S(3, "Jev", "parallel", "14:46 PKT", "Jev: hold, add or take profit?",
      "Different questions today, because there's a position to manage.",
      active=["orch", "jev"], flows=[["orch", "jev", "state + questions", "ask"], ["jev", "orch", "stamps", "reply"]],
      set={"jev": "12 stamps"}, orch="asking Jev · 3 scenarios",
      art=[table("sim", "Jev's stamps (probability of yes)", ["Question", "Escalation", "Base", "De-escalation"], [
          ["Hold, with the stop raised to break-even?", ".74", ".70", ".55"],
          ["Add 1 more tola now?", ".41", ".27", ".12"],
          ["Take profit now?", ".22", ".36", ".58"],
          ["Position choice (base): HOLD / EXIT / ADD", "", ".58 / .24 / .18", ""]])]),

    S(3, "Decision", "sequential", "14:48 PKT", "Decision: hold, raise the stop, no new buy",
      "The orchestrator doesn't chase the move. It protects the gain and records a scored 'no' for a new entry. Its blind and final views are both stored; each decision writes its own snapshot.",
      active=["orch", "predict", "checks", "chain"],
      flows=[["orch", "checks", "amend stop", "flow"], ["orch", "predict", "HOLD + P(E)", "ask"], ["predict", "chain", "hash + snapshot", "flow"]],
      set={"checks": "stop → 424,700", "predict": "HOLD", "ledger": "+Rs 5,360", "chain": "+7 records"}, orch="decision written",
      art=[code("sim", "What was written",
                "HOLD       on " + PRD1 + " · position 1 tola\n"
                "amend      stop Rs 418,500 → Rs 424,700, break-even after packing; reason logged\n"
                "target     unchanged: Rs 434,000 by 12 Nov\n"
                "new entry  AVOID · P(E) for a buy today 0.42 (scored)\n"
                "blind      up .36 · flat .41 · down .23\n"
                "final      up .38 · flat .40 · down .22 (track record)\n"
                "snapshots  one per decision (snp_01M68NR6…) · both pack hashes · 7 Reports seen\n"
                "why        About 92% of the expected move has happened; the remaining +0.17% wouldn't cover a new entry's 0.74% cost.")]),

    S(3, "Learning", "parallel", "14:49 PKT", "Logged; the scoreboard will compare blind and final",
      "Nothing resolves early. When the calls resolve, the scoreboard compares each blind view with its final view. If seeing its old calls doesn't make the orchestrator more accurate, the old calls stop being shown before the decision.",
      active=["runlog", "chain", "score", "tracks"],
      flows=[["orch", "runlog", "", "flow"], ["s_voices", "tracks", "", "flow"], ["orch", "score", "blind + final", "flow", {"lab": [1140, 662, "start"]}]],
      set={"runlog": "+131 events", "score": "16 views · 1 case", "tracks": "4 scorable"},
      art=[code("sim", "The comparison it will run, once outcomes are in",
                'ask("scoreboard", {forecaster: "predictor",\n'
                '                   stage: "all"})\n'
                "→ n, n_ind, Brier: blind vs final, stickiness\n"
                "  computed on demand, as of each cutoff"),
           lst("sim", "Recorded", ["Day 1's views resolve on 12 Nov and Day 3's on 14 Nov; nothing is scored early",
                                    "Case GEO-17: today's update (fading, 10/70/20) is shown, never counted. Its size is still scored on the +2.5% expected at open, after 13 Nov, in the scoreboard's cases line for news.geopolitics (size bias and skill)",
                                    "Memory analyst A/B test: this cycle counts in the 'shown' arm",
                                    "Gold Desk PK's new 'sell the spike' call is registered (first seen before its deadline)",
                                    "Observation, not yet a lesson: 'the TT bar followed the world move within one session'"])]),

    S(3, "Output", "sequential", "14:50 PKT", "Telegram",
      "The daily message.",
      active=["tg", "you"], flows=[["orch", "tg", "message", "flow"], ["tg", "you", "", "flow"]], set={"tg": "sent", "you": None},
      art=[tg("sim", "Gold · daily review 14:30 PKT, 31 Oct (paper)\n"
                     "Holding 1 tola: +Rs 5,360 after packing.\n"
                     "Stop raised to Rs 424,700 (break-even). Target Rs 434,000 by 12 Nov.\n"
                     "No new buy: most of the expected move has happened, and a new entry wouldn't cover its costs (P(E) 0.42).\n"
                     "Case GEO-17 (shipping lane): fading; about 90% of the expected move is done.\n"
                     "Past calls in this spot: 3 of 6 rose further. Too few to rely on.\n"
                     "Research, not advice.")]),
]

STEPS = DAY1 + DAY3
