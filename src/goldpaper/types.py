"""Shared types for every layer, decided by the scaffolder. Builders import these; they never redefine them.

Conventions (docs/DEV.md, docs/SCHEMA.md §8):
- Every stored time is a UTC string ``YYYY-MM-DDTHH:MM:SSZ`` (``UtcStr``), whole seconds. Karachi time (PKT, +05:00)
  is for display only (``goldpaper.timeutil.fmt_pkt``).
- Money and prices are decimal strings (``DecStr``), never floats. Do arithmetic with ``decimal.Decimal`` and write
  back with ``goldpaper.contracts.dec_str``. Probabilities are floats in [0, 1], as in the JSON contracts.
- Ids are ``<prefix>_<26 Crockford base-32 chars>`` from ``goldpaper.ids.new_id`` (prefixes in ``goldpaper.ids``).
- ``to_dict`` gives the plain JSON form (tuples become lists) that ``goldpaper.contracts.content_hash`` hashes;
  ``from_dict`` is a lenient reader: unknown keys are ignored (SCHEMA §7.3).

The JSON contracts in contracts/ stay the source of truth for anything that is stored as a contract record
(Report, Receipt, records@1, snapshot@1, prediction@1). Those are passed around as plain dicts validated with
``goldpaper.contracts.validate``; the dataclasses below cover the rows and messages that have no JSON schema yet
(observations, news items, fetch logs, runs, run events, outcomes, briefs, notifications) plus the model's judgement
inputs (View, Call).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, TypeVar

UtcStr = str
"""A stored time: 'YYYY-MM-DDTHH:MM:SSZ'."""
DecStr = str
"""A decimal string such as '422136.0000'. Never a float."""
RecordId = str
"""'<prefix>_<ULID>' (goldpaper.ids)."""

RunMode = Literal["live", "replay", "backfill", "test"]
SignalsSetting = Literal["shown", "hidden"]
Stage = Literal["blind", "final"]
CallKind = Literal["BUY", "AVOID"]

ObsStatus = Literal["verified", "unverified", "stale", "suspect"]
"""PHASE1 Data checks: verified (two sources agree: world spot within 0.5%, association rate exactly), unverified
(one source, passed the checks; Q7), stale, suspect. 'market closed' is a flag, never a status."""

OBS_FLAGS = (
    "market_closed",        # its market is shut; the last close counts (PHASE1 Data checks)
    "previous_day",         # association rate: no rate today, yesterday's stays in force
    "not_confirmed_today",  # pakgold's local confirmation time is not from today (catches holidays)
    "late",                 # fetched back after downtime (APP, GDELT)
    "parity_gap",           # feature only, never a gate (DESIGN §1.2)
    "wide_bound",           # > 10% from parity: suspect, re-reading never clears it
    "change_mismatch",      # change differs from parity's change by > 3%: suspect until it holds 2 readings 30 min apart
    "no_timezone",          # the source time had no zone: stored as null, never guessed
    "future_time",          # the source time is in the future: suspect
    "clock_suspect",        # our clock was >= 2 s off internet time when read
    "formula_break",        # association rate != 100 x quoted $/oz + offset
    "chain_break",          # association rate: yesterday + stated change != today (flag only)
    "offset_rebased",       # two agreeing outlets break the formula: alert, held as one-source
)

FetchOutcome = Literal[
    "ok", "not_modified", "http_error", "network_error", "bad_content",
    "robots_disallowed", "source_inactive", "source_paused", "rate_limited", "skipped_overlap",
]
RunKind = Literal["daily", "retry", "weekly", "replay", "test"]
RunStatus = Literal[
    "started", "decided", "no_decision_data", "no_decision_agent", "no_decision_budget",
    "skipped_holiday", "missed", "aborted", "failed",
]
RunEventType = Literal[
    # ARCHITECTURE §3 Run event types; blind_view and reveal from SCHEMA §16.3
    "trigger", "context", "tool_call", "message", "question", "answer", "report", "judge_call",
    "decision", "error", "blind_view", "reveal",
    # Phase 1 runner bookkeeping (additive): checks before the session, refusals, archive
    "precheck", "refusal", "session_start", "session_end", "archive",
]
OutcomeResult = Literal["came_true", "false", "not_filled", "unresolved", "void"]
NotificationKind = Literal["daily", "weekly", "alert", "alert_cleared", "no_decision", "test"]

T = TypeVar("T")


def to_dict(obj: Any) -> Any:
    """The plain JSON form of a dataclass (recursively); tuples become lists. Use before hashing or storing."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_dict(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    return obj


def from_dict(cls: type[T], data: Mapping[str, Any]) -> T:
    """Build a dataclass from a dict, ignoring unknown keys (lenient reader). Lists for tuple fields become tuples.
    Nested dataclasses are not rebuilt automatically: a builder that nests one converts it explicitly."""
    names = {f.name: f for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    kwargs = {}
    for k, v in data.items():
        if k in names:
            kwargs[k] = tuple(v) if isinstance(v, list) and "tuple" in str(names[k].type) else v
    return cls(**kwargs)  # type: ignore[call-arg]


# ------------------------------------------------------------------ run identity and the cutoff

@dataclass(frozen=True, slots=True, kw_only=True)
class RunRef:
    """The contract `run` object of records (prediction@1, snapshot@1, records@1). root_run_id equals run_id at the top
    of a cycle. mode decides the time gate: only 'live' records are readable by another root (SCHEMA §16.2)."""
    run_id: RecordId | None
    root_run_id: RecordId | None
    mode: RunMode


@dataclass(frozen=True, slots=True, kw_only=True)
class Cutoff:
    """A run's information cutoff (PHASE1 flow step 6). Nothing stored after as_of is readable by this run.

    `gate_run()` gives the dict that tests/contract/reference.py's readable()/gateway() take, so production readers can
    be tested against the reference with the same inputs."""
    run_id: RecordId
    root_run_id: RecordId
    mode: RunMode
    as_of: UtcStr
    signals: SignalsSetting = "shown"

    def gate_run(self, blind_receipt_id: RecordId | None = None) -> dict:
        return {"run_id": self.run_id, "root_run_id": self.root_run_id, "mode": self.mode, "as_of": self.as_of,
                "blind_receipt_id": blind_receipt_id}

    def ref(self) -> RunRef:
        return RunRef(run_id=self.run_id, root_run_id=self.root_run_id, mode=self.mode)


@dataclass(frozen=True, slots=True, kw_only=True)
class Problem:
    """A warning or error. code is from contracts/registry/problems.json (or passed through verbatim from a raw tool
    named in `source`); readers branch on code, never on message. Same shape as the contracts' problem object."""
    code: str
    message: str
    field: str | None = None
    source: str | None = None
    level: Literal["error", "warning"] = "warning"

    def contract(self) -> dict:
        """The contracts' problem object: {code, message, field, source} (no level)."""
        return {"code": self.code, "message": self.message[:500], "field": self.field, "source": self.source}


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryStamp:
    """Which version of every registry list a record used (PHASE1 Registries: 'every record notes which version of the
    lists it used'). versions: {registry name: version}; hash: content_hash of all registry files' canonical bytes."""
    versions: Mapping[str, str]
    hash: str


# ------------------------------------------------------------------ data layer rows

@dataclass(frozen=True, slots=True, kw_only=True)
class Observation:
    """One measured value: one row per price and side (PHASE1 Store; ARCHITECTURE §3 Observation; DESIGN §1.1).

    name is the metric name from contracts/registry/metrics.json (ARCHITECTURE calls it `series`), e.g.
    'gold.pk.rwp.tt_bar.tola_24k' with side 'sell'. observed_at is the value's own time: the source time when it has a
    zone, else fetched_at (DESIGN §1.1 available_at for live data). source_ts is the source's own time, null when it
    had no zone (flag no_timezone). stored_at is set by the single writer, never by a collector (it is None until
    stored). Every successful reading is stored even if unchanged, so freshness counts from the last confirming read."""
    observation_id: RecordId
    asset: str | None
    name: str
    side: str
    value: DecStr
    unit: str
    source_id: str
    source_tool: str
    source_ts: UtcStr | None
    observed_at: UtcStr
    fetched_at: UtcStr
    available_at: UtcStr
    stored_at: UtcStr | None = None
    status: ObsStatus = "unverified"
    flags: tuple[str, ...] = ()
    reason: str | None = None
    session_date: str | None = None
    fetch_id: RecordId | None = None
    raw_sha256: str | None = None
    mode: RunMode = "live"
    extra: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = "1.0"


@dataclass(frozen=True, slots=True, kw_only=True)
class NewsItem:
    """One version of one news item (PHASE1 News collector; ARCHITECTURE §3 Document with kind 'news').

    fixed_id is the source's own stable id (Business Recorder article number, APP post number, Fed item id, GDELT's
    cleaned link); version 1 is the first sighting and a new fingerprint of a known fixed_id is stored as version n+1.
    fingerprint = content_hash of the normalised title and text. first_stored_at is when we first stored any version
    of this fixed_id: 'new' means first stored after the cutoff of the last run whose brief was shown, never the publish
    date. is_old: published 48 h or more before first_stored_at. text_ref points to the article text file (kept 90 days,
    never in backups or run archives; Q6); GDELT items have no text. categories come from the keyword registry;
    an item with none is stored but left out of the brief."""
    item_id: RecordId
    source_id: str
    feed_id: str
    fixed_id: str
    version: int
    fingerprint: str
    title: str
    url: str | None
    published_at: UtcStr | None
    modified_at: UtcStr | None
    fetched_at: UtcStr
    available_at: UtcStr
    first_stored_at: UtcStr | None = None
    stored_at: UtcStr | None = None
    language: str = "en"
    text_ref: str | None = None
    text_sha256: str | None = None
    categories: tuple[str, ...] = ()
    keywords_version: str | None = None
    is_old: bool = False
    late: bool = False
    fetch_id: RecordId | None = None
    mode: RunMode = "live"
    kind: Literal["news"] = "news"
    schema_version: str = "1.0"


@dataclass(frozen=True, slots=True, kw_only=True)
class FetchLog:
    """One row per request, including 'not changed' and failures (PHASE1 Logs; flow step 3). url has secrets stripped.
    late: a catch-up fetch after downtime. items_*: what the writer did with the rows this fetch produced."""
    fetch_id: RecordId
    feed_id: str
    source_id: str
    collector: str
    url: str | None
    started_at: UtcStr
    finished_at: UtcStr
    outcome: FetchOutcome
    http_status: int | None = None
    etag: str | None = None
    last_modified: str | None = None
    bytes: int | None = None
    content_sha256: str | None = None
    problem: Problem | None = None
    late: bool = False
    items_new: int = 0
    items_updated: int = 0
    items_skipped: int = 0
    stored_at: UtcStr | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpResponse:
    """What goldpaper.data.http returns. body is None for not-modified and failures; problem says why it failed."""
    url: str
    final_url: str
    status: int | None
    headers: Mapping[str, str]
    body: bytes | None
    fetched_at: UtcStr
    not_modified: bool = False
    problem: Problem | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CollectResult:
    """What one collector run hands to the store writer: rows plus one FetchLog per request."""
    observations: tuple[Observation, ...] = ()
    news: tuple[NewsItem, ...] = ()
    fetch_logs: tuple[FetchLog, ...] = ()
    problems: tuple[Problem, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteAck:
    """The single writer's answer for one row: stored (with stored_at), skipped (a repeated news item), or rejected
    (with the reason; a failing data check is NOT a rejection: the row is kept with its status and reason)."""
    record_id: RecordId
    action: Literal["stored", "skipped", "rejected"]
    stored_at: UtcStr | None = None
    status: str | None = None
    problem: Problem | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingRecord:
    """A write-once record handed to the single writer (reports, predictions, decision snapshots, receipts, outcomes,
    lesson proposals). Every record in the store's record table is in ONE hash chain (PHASE1 Write tools and record
    chain: 'each record carries the hash of the one before').

    The writer, inside one BEGIN IMMEDIATE transaction: sets body['stored_at'] to its clock if the key is present;
    sets body['prev_hash'] to the chain head if the key is present; computes hash = contracts.chain_hash(prev_hash,
    body) and sets body['hash'] if the key is present; validates the body against its contract when it has
    `contract` and `schema_version`; appends. links fill a body field from an EARLIER record in the same batch before
    hashing: {'decision_hash': (0, 'hash')} copies record 0's hash (a snapshot pinning its prediction). run and as_of
    feed the time gate (records of mode replay/test/backfill go only to the replay store)."""
    record_type: str
    record_id: RecordId
    body: Mapping[str, Any]
    run: RunRef | None
    as_of: UtcStr | None
    links: Mapping[str, tuple[int, str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredRecord:
    """A record as stored: body exactly as hashed, its chain position and the gate fields. `gate_view()` gives the dict
    reference.readable() takes."""
    seq: int
    record_type: str
    record_id: RecordId
    body: Mapping[str, Any]
    stored_at: UtcStr
    content_hash: str
    prev_hash: str | None
    hash: str
    run: RunRef | None
    as_of: UtcStr | None
    available_at: UtcStr | None = None

    def gate_view(self) -> dict:
        r = self.run
        return {"root_run_id": r.root_run_id if r else None, "mode": r.mode if r else "live",
                "as_of": self.as_of or self.stored_at, "stored_at": self.stored_at, "available_at": self.available_at}


# ------------------------------------------------------------------ prices as the readers and the brief show them

@dataclass(frozen=True, slots=True, kw_only=True)
class MarketValue:
    """The contracts' frozen market value (prediction@1 market_conditions, snapshot@1 market_values)."""
    name: str
    side: str | None
    value: DecStr
    observed_at: UtcStr | None


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceQuote:
    """The latest stored value per price and side, as the prices reader returns it (PHASE1 Readers): with source, time,
    status and flags. age_seconds is counted from observed_at to the cutoff."""
    observation_id: RecordId
    name: str
    side: str
    value: DecStr
    unit: str
    source_id: str
    observed_at: UtcStr
    stored_at: UtcStr
    status: ObsStatus
    flags: tuple[str, ...] = ()
    age_seconds: int | None = None

    def market_value(self) -> MarketValue:
        return MarketValue(name=self.name, side=self.side, value=self.value, observed_at=self.observed_at)


# ------------------------------------------------------------------ runs and the run log

@dataclass(frozen=True, slots=True, kw_only=True)
class Run:
    """One run of the daily cycle (or a retry, replay or test). PHASE1 Session runner: a missed run reruns only before
    21:00 PKT, else it is 'missed'; nothing is backdated. attempt 2 is the one retry."""
    run_id: RecordId
    root_run_id: RecordId
    mode: RunMode
    kind: RunKind
    scheduled_for: UtcStr
    as_of: UtcStr | None = None
    started_at: UtcStr | None = None
    finished_at: UtcStr | None = None
    status: RunStatus = "started"
    reason: str | None = None
    attempt: int = 1
    session_id: str | None = None
    model: str | None = None
    claude_code_version: str | None = None
    registry_stamp: RegistryStamp | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunEvent:
    """One step of a run (ARCHITECTURE §3 Run event), hash-chained per run: hash = chain_hash(prev_hash, event without
    hash). payload_ref points to stored bytes (a pack, a tool input/output, a transcript); refs are record ids."""
    run_id: RecordId
    seq: int
    ts: UtcStr
    actor: str
    type: RunEventType
    payload_ref: str | None = None
    refs: tuple[str, ...] = ()
    data: Mapping[str, Any] = field(default_factory=dict)
    prev_hash: str | None = None
    hash: str | None = None


@dataclass(slots=True, kw_only=True)
class RunState:
    """The mutable state of one run, shared by the gateway, readers, write tools and context builder (one object per
    run, never across runs). blind_receipt_id is set when write_opinion(stage='blind') is accepted: from then on the
    blind lock is off (reference.blind_locked). read_ids: every record id the model read, in order, each one past the
    gate (they go into the decision snapshot). seen: {report_id, content_hash, signals, digest_builder_version} for
    every Digest the model saw. rejected_writes counts refusals per write tool (two resends allowed). blocked_tools
    counts tool attempts the guardrail denied (3 end the session)."""
    cutoff: Cutoff
    blind_receipt_id: RecordId | None = None
    blind_report_id: RecordId | None = None
    final_report_id: RecordId | None = None
    prediction_id: RecordId | None = None
    revealed: bool = False
    stage1_pack_hash: str | None = None
    stage2_pack_hash: str | None = None
    read_ids: list[RecordId] = field(default_factory=list)
    seen: list[dict] = field(default_factory=list)
    rejected_writes: dict[str, int] = field(default_factory=dict)
    blocked_tools: int = 0

    def gate_run(self) -> dict:
        """The run dict reference.gateway() takes: cutoff fields plus blind_receipt_id."""
        return self.cutoff.gate_run(self.blind_receipt_id)


# ------------------------------------------------------------------ the brief (context pack)

@dataclass(frozen=True, slots=True, kw_only=True)
class BriefNewsLine:
    """One news item in the brief: shown as a marked quote block (quoted data, never instructions)."""
    item_id: RecordId
    fingerprint: str
    source_id: str
    title: str
    excerpt: str | None
    published_at: UtcStr | None
    first_stored_at: UtcStr
    categories: tuple[str, ...]
    is_old: bool = False
    also_reported_by: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenCallLine:
    """Stage 2 only: a still-open call as 'call of <date>' with entry, target, stop and today's price. Facts only,
    never 'your view' (PHASE1 Context builder)."""
    prediction_id: RecordId
    called_on_pkt: str
    call: CallKind
    entry: DecStr | None
    target: DecStr
    stop: DecStr
    today_tt_buy: DecStr | None
    today_tt_sell: DecStr | None
    deadline_session: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Brief:
    """A stored prompt pack (PHASE1 Context builder). stage 1: rules, goal, cutoff, prices with times and status, the
    cost line, news first stored since the last shown run (at most 20, quote-blocked), under about 12,000 tokens.
    stage 2: the open calls. text is exactly the bytes sent to the model (UTF-8); pack_hash = 'sha256:' + sha256(text
    bytes), stored under packs/<hash>. read_ids and seen go into the decision snapshot."""
    run_id: RecordId
    stage: Literal[1, 2]
    as_of: UtcStr
    text: str
    pack_hash: str
    prices: tuple[PriceQuote, ...] = ()
    cost_line: str | None = None
    news: tuple[BriefNewsLine, ...] = ()
    open_calls: tuple[OpenCallLine, ...] = ()
    read_ids: tuple[RecordId, ...] = ()
    seen: tuple[Mapping[str, Any], ...] = ()
    token_estimate: int = 0
    problems: tuple[Problem, ...] = ()
    quote_nonce: str | None = None   # this run's quote-fence code (knowledge.context.fence_nonce); None: fixed markers


@dataclass(frozen=True, slots=True, kw_only=True)
class DataGate:
    """The runner's pre-session data verdict (PHASE1 Context builder): TT-bar or world spot failed, stale or suspect →
    no session, 'no decision (data)'. 'market closed' is not stale. News failed → ok=True with news_failed=True."""
    ok: bool
    reasons: tuple[str, ...] = ()
    news_failed: bool = False
    quotes: tuple[PriceQuote, ...] = ()


# ------------------------------------------------------------------ the model's judgement (inputs to write tools)

@dataclass(frozen=True, slots=True, kw_only=True)
class View:
    """A stored view, as the checks engine resolves it (PHASE1 Predictor v1, Q12). Built by write_opinion from the
    model's llm-output: up/flat/down on the TT-bar sell 14 days after the cutoff (flat = within ±0.5%), an 80% range,
    and P(E): buying now and selling 12 trading days later makes money after costs."""
    report_id: RecordId
    run: RunRef
    stage: Stage
    as_of: UtcStr
    ends_at: UtcStr
    reference_series: str
    reference_side: str
    reference_value: DecStr
    reference_observed_at: UtcStr | None
    p_up: float
    p_flat: float
    p_down: float
    expected_low: DecStr | None
    expected_high: DecStr | None
    p_event: float | None
    flat_band_pct: DecStr
    rule: str
    stored_at: UtcStr | None = None
    content_hash: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Call:
    """The model's part of write_prediction: judgement only (PHASE1 Write tools: 'the model writes only judgement;
    code fills in every id, time and price'). BUY or AVOID one 2-tola bar at market, target and stop on the TT-bar buy
    (PKR per tola), confidence (the probability the call comes true), expected net return %, P(E), and a two-sentence
    reason. Horizon and size are fixed by code (12 trading days, one 2-tola bar)."""
    call: CallKind
    target: DecStr
    stop: DecStr
    confidence: float
    expected_net_return_pct: DecStr
    p_event: float
    rationale: str
    scenario_tags: tuple[str, ...] = ()
    strategy_tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Outcome:
    """A resolution record: written once, never edited (PHASE1 Checks engine). Same body as the outcome items in
    contracts/examples/*.records.json, plus Phase 1 fields (additive). component: 'call' (BUY/AVOID), 'view_dir3',
    'view_range', 'p_event'. resolves_at is fixed when the target is written. result 'unresolved' when no TT-bar price in
    the last 3 trading days before the deadline (never guessed)."""
    outcome_id: RecordId
    target_id: RecordId
    target_as_of: UtcStr
    component: Literal["call", "view_dir3", "view_range", "p_event"]
    rule: str
    resolves_at: UtcStr
    resolved_at: UtcStr
    result: OutcomeResult
    realized_value: DecStr | None
    baseline: float | None
    run: RunRef
    entry_observation_id: RecordId | None = None
    exit_observation_id: RecordId | None = None
    net_pkr: DecStr | None = None
    scenario_tags: tuple[str, ...] = ()
    notes: str | None = None
    stored_at: UtcStr | None = None
    prev_hash: str | None = None
    hash: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FieldError:
    """One reason a write was refused, field by field, so the model can fix it (receipt@1 errors[] item)."""
    code: str
    message: str
    field: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Receipt:
    """receipt@1 as a dataclass. `contract()` gives the dict that validates against contracts/receipt/1.0.
    status 'rejected' has record_id, hash and prev_hash null and at least one error."""
    receipt_id: RecordId
    action: str
    record_type: str
    record_id: RecordId | None
    status: Literal["accepted", "rejected"]
    hash: str | None
    prev_hash: str | None
    created_at: UtcStr
    run_id: RecordId
    errors: tuple[Problem, ...] = ()
    warnings: tuple[Problem, ...] = ()

    def contract(self) -> dict:
        return {"contract": "receipt", "schema_version": "1.0", "receipt_id": self.receipt_id, "action": self.action,
                "record_type": self.record_type, "record_id": self.record_id, "status": self.status,
                "hash": self.hash, "prev_hash": self.prev_hash, "created_at": self.created_at, "run_id": self.run_id,
                "errors": [p.contract() for p in self.errors], "warnings": [p.contract() for p in self.warnings]}


# ------------------------------------------------------------------ session results, budget, messages, health

@dataclass(frozen=True, slots=True, kw_only=True)
class SessionResult:
    """What a model backend returns for one session (real SDK or the fake model). Mirrors the SDK's ResultMessage
    fields we keep: session_id, num_turns, usage, model_usage, total_cost_usd (an estimate, not billing). error_class:
    None on success, else 'max_turns', 'timeout', 'rate_limit', 'overloaded', 'auth', 'billing', 'model_not_found',
    'guardrail' (3 blocked tool attempts) or 'unknown'. transcript_path: the raw transcript to archive."""
    session_id: str | None
    ok: bool
    error_class: str | None = None
    num_turns: int = 0
    usage: Mapping[str, Any] = field(default_factory=dict)
    model_usage: Mapping[str, Any] = field(default_factory=dict)
    total_cost_usd: float | None = None
    model: str | None = None
    claude_code_version: str | None = None
    tools_seen: tuple[str, ...] = ()
    blocked_tool_attempts: int = 0
    transcript_path: str | None = None
    resets_at: UtcStr | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BudgetDecision:
    """The budget governor's answer (PHASE1 Session runner and budget governor; ARCHITECTURE X2 allow())."""
    allowed: bool
    reason: str
    sessions_today: int
    weekly_utilization_pct: float | None = None
    wait_until: UtcStr | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Notification:
    """One plain-text message for the notifier (email through Gmail replaced Telegram; 31 Oct 2026). text is already sanitised by
    goldpaper.output.compose (links and instructions inside quoted news removed). dedupe_key stops a repeated alert;
    an 'alert_cleared' message carries the same key as the alert it clears."""
    msg_id: RecordId
    kind: NotificationKind
    created_at: UtcStr
    text: str
    dedupe_key: str | None = None
    priority: Literal["normal", "high"] = "normal"


@dataclass(frozen=True, slots=True, kw_only=True)
class SendResult:
    """A notifier adapter's answer. queued=True means it will be retried (failed sends are queued and retried)."""
    msg_id: RecordId
    ok: bool
    adapter: str
    sent_at: UtcStr | None = None
    queued: bool = False
    detail: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HealthCheck:
    """One health item (PHASE1 Logs, health and backups): data age, disk, clock, backup age, chain, token expiry."""
    name: str
    ok: bool
    value: str
    limit: str
    message: str
    checked_at: UtcStr
