"""Shared types for every layer.

- Stored times are UTC strings 'YYYY-MM-DDTHH:MM:SSZ' (UtcStr); Karachi time is for display only (rule 7).
- Money and prices are decimal strings (DecStr), never floats (rule 8); probabilities are floats in [0, 1].
- Ids are '<prefix>_<ULID>' (goldpaper.ids). ``to_dict`` gives the plain JSON form that gets hashed; ``from_plain``
  reads it back (unknown keys ignored).
Contract records (Report, Receipt, prediction@1, snapshot@1) travel as dicts validated against contracts/; these
dataclasses cover the rows and messages without a JSON schema.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, TypeVar

UtcStr = str
DecStr = str
RecordId = str

RunMode = Literal["live", "replay", "backfill", "test"]
Stage = Literal["blind", "final"]
CallKind = Literal["BUY", "AVOID"]
ObsStatus = Literal["verified", "unverified", "stale", "suspect"]
"""PHASE1 Data checks; 'market closed' is a flag, never a status."""
OBS_FLAGS = (
    "market_closed",        # its market is shut; the last close counts
    "previous_day",         # association rate: yesterday's stays in force
    "not_confirmed_today",  # pakgold's confirmation time is not from today
    "late",                 # fetched back after downtime
    "parity_gap",           # feature only, never a gate
    "wide_bound",           # > 10% from parity: suspect, re-reading never clears it
    "change_mismatch",      # change apart from parity's by > 3%: suspect until it holds on 2 readings 30 min apart
    "no_timezone",          # the source time had no zone: stored as null, never guessed
    "future_time",          # the source time is in the future: suspect
    "clock_suspect",        # our clock was >= 2 s off internet time when read
    "formula_break",        # association rate != 100 x quoted $/oz + offset
    "chain_break",          # association rate: yesterday + stated change != today (flag only)
    "offset_rebased",       # two agreeing outlets break the formula: alert, held as one-source
)
FetchOutcome = Literal["ok", "not_modified", "http_error", "network_error", "bad_content", "robots_disallowed",
                       "source_inactive", "source_paused", "rate_limited", "skipped_overlap"]
RunKind = Literal["daily", "retry", "weekly", "replay", "test"]
RunStatus = Literal["started", "decided", "no_decision_data", "no_decision_agent", "no_decision_budget",
                    "skipped_holiday", "missed", "aborted", "failed"]
RunEventType = Literal["trigger", "context", "tool_call", "message", "report", "decision", "error", "blind_view",
                       "reveal", "precheck", "refusal", "session_start", "session_end", "archive"]
OutcomeResult = Literal["came_true", "false", "not_filled", "unresolved", "void"]
NotificationKind = Literal["daily", "weekly", "alert", "alert_cleared", "no_decision", "test"]

T = TypeVar("T")


def to_dict(obj: Any) -> Any:
    """The plain JSON form of a dataclass (recursively); tuples become lists."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_dict(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    return obj


_NESTED = ("Problem", "RegistryStamp", "RunRef")


def from_plain(cls: type[T], data: Mapping[str, Any]) -> T:
    """A dataclass from a store row or its JSON wire form: JSON text columns parsed, tuples, bools and nested
    dataclasses (Problem, RegistryStamp, RunRef) rebuilt, unknown keys ignored."""
    out = {}
    for f in dataclasses.fields(cls):  # type: ignore[arg-type]
        if f.name not in data.keys():
            continue
        v, tp = data[f.name], str(f.type)
        if isinstance(v, str) and tp.startswith(("tuple", "Mapping", *_NESTED)):
            v = json.loads(v)
        if v is not None and tp.startswith("tuple"):
            v = tuple(v)
        elif v is not None and tp.startswith("bool"):
            v = bool(v)
        elif isinstance(v, Mapping) and tp.split(" ")[0] in _NESTED:
            v = from_plain(globals()[tp.split(" ")[0]], v)
        out[f.name] = v
    return cls(**out)


# ------------------------------------------------------------------ run identity and the cutoff

@dataclass(frozen=True, slots=True, kw_only=True)
class RunRef:
    """The contracts' `run` object. Only 'live' records are readable by another root (the time gate)."""
    run_id: RecordId | None
    root_run_id: RecordId | None
    mode: RunMode


@dataclass(frozen=True, slots=True, kw_only=True)
class Cutoff:
    """A run's information cutoff (PHASE1 flow 6): nothing stored after as_of is readable by this run."""
    run_id: RecordId
    root_run_id: RecordId
    mode: RunMode
    as_of: UtcStr
    signals: Literal["shown", "hidden"] = "shown"

    def gate_run(self, blind_receipt_id: RecordId | None = None) -> dict:
        """The run dict reference.readable()/gateway() take."""
        return {"run_id": self.run_id, "root_run_id": self.root_run_id, "mode": self.mode, "as_of": self.as_of,
                "blind_receipt_id": blind_receipt_id}

    def ref(self) -> RunRef:
        return RunRef(run_id=self.run_id, root_run_id=self.root_run_id, mode=self.mode)


@dataclass(frozen=True, slots=True, kw_only=True)
class Problem:
    """A warning or error; code from contracts/registry/problems.json. Readers branch on code, never on message."""
    code: str
    message: str
    field: str | None = None
    source: str | None = None
    level: Literal["error", "warning"] = "warning"

    def contract(self) -> dict:
        """The contracts' problem object (no level)."""
        return {"code": self.code, "message": self.message[:500], "field": self.field, "source": self.source}


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryStamp:
    """Which version of every registry list a record used, and the hash of all of them."""
    versions: Mapping[str, str]
    hash: str


# ------------------------------------------------------------------ data layer rows

@dataclass(frozen=True, slots=True, kw_only=True)
class Observation:
    """One price and side (PHASE1 Store). name is a metrics.json name. observed_at is the source time when it has a
    zone, else fetched_at; source_ts is null without a zone (no_timezone). stored_at is set by the single writer."""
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
    """One version of one news item (PHASE1 News collector). fixed_id is the source's stable id; a new fingerprint of a
    known fixed_id is version n+1. first_stored_at decides 'new since the last shown cutoff', never the publish date;
    is_old: published 48 h or more before it. text_ref: the article text file (90 days; Q6)."""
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
    """One row per request, 'not changed' and failures included. late: a catch-up after downtime."""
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
    """What data.http returns; body is None for not-modified and failures (problem says why)."""
    url: str
    status: int | None
    headers: Mapping[str, str]
    body: bytes | None
    fetched_at: UtcStr
    not_modified: bool = False
    problem: Problem | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CollectResult:
    observations: tuple[Observation, ...] = ()
    news: tuple[NewsItem, ...] = ()
    fetch_logs: tuple[FetchLog, ...] = ()
    problems: tuple[Problem, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteAck:
    """The writer's answer for one row; a failing data check is not a rejection (the row keeps its status)."""
    record_id: RecordId
    action: Literal["stored", "skipped", "rejected"]
    stored_at: UtcStr | None = None
    status: str | None = None
    problem: Problem | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingRecord:
    """A write-once record for the single writer, which (in one transaction) fills body stored_at, prev_hash and hash
    when the keys are present, validates bodies with `contract` and `schema_version`, and appends to the one chain.
    links fill a field from an EARLIER record of the batch before hashing: {'decision_hash': (0, 'hash')}."""
    record_type: str
    record_id: RecordId
    body: Mapping[str, Any]
    run: RunRef | None
    as_of: UtcStr | None
    links: Mapping[str, tuple[int, str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredRecord:
    """A record as stored: body exactly as hashed, its chain position and the gate fields."""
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
        """The dict reference.readable() takes."""
        r = self.run
        return {"root_run_id": r.root_run_id if r else None, "mode": r.mode if r else "live",
                "as_of": self.as_of or self.stored_at, "stored_at": self.stored_at, "available_at": self.available_at}


# ------------------------------------------------------------------ prices, runs, the brief

@dataclass(frozen=True, slots=True, kw_only=True)
class MarketValue:
    """prediction@1 market_conditions / snapshot@1 market_values item."""
    name: str
    side: str | None
    value: DecStr
    observed_at: UtcStr | None


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceQuote:
    """The latest stored value of a price and side, with source, time, status and flags (age to the cutoff)."""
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


@dataclass(frozen=True, slots=True, kw_only=True)
class Run:
    """One run of the daily cycle (attempt 2 is the one retry); a missed run is never backdated."""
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
    """One step of a run, hash-chained per run; payload_ref points to stored bytes, refs are record ids."""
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
    """One run's mutable state, shared by the gateway, readers, write tools and context builder. blind_receipt_id is
    set by the accepted blind view (the blind lock lifts); read_ids and seen go into the decision snapshot;
    rejected_writes counts refusals per tool; blocked_tools counts guardrail denials."""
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
        return self.cutoff.gate_run(self.blind_receipt_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class BriefNewsLine:
    """One news item in the brief: a marked quote block (quoted data, never instructions)."""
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
class Brief:
    """A stored prompt pack (PHASE1 Context builder): text is exactly what the model gets; pack_hash = 'sha256:' +
    sha256(text) under packs/<hash>."""
    run_id: RecordId
    stage: Literal[1, 2]
    as_of: UtcStr
    text: str
    pack_hash: str
    prices: tuple[PriceQuote, ...] = ()
    cost_line: str | None = None
    news: tuple[BriefNewsLine, ...] = ()
    open_calls: tuple[RecordId, ...] = ()   # stage 2: the open calls shown, by prediction id
    read_ids: tuple[RecordId, ...] = ()
    token_estimate: int = 0
    problems: tuple[Problem, ...] = ()
    quote_nonce: str | None = None   # this run's quote-fence code (knowledge.context.fence_nonce)


@dataclass(frozen=True, slots=True, kw_only=True)
class DataGate:
    """The pre-session data verdict: TT-bar or world spot failed, stale or suspect → no session; news failed → ok,
    news_failed (the brief says partial)."""
    ok: bool
    reasons: tuple[str, ...] = ()
    news_failed: bool = False
    quotes: tuple[PriceQuote, ...] = ()


# ------------------------------------------------------------------ judgement, outcomes, messages, health

@dataclass(frozen=True, slots=True, kw_only=True)
class Call:
    """The model's part of write_prediction (judgement only; code fills every id, time and price)."""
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
    """A resolution, written once (PHASE1 Checks engine). component: call, view_dir3, view_range or p_event."""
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
class Receipt:
    """receipt@1; a rejected one has record_id, hash and prev_hash null and at least one error."""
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


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionResult:
    """One session's result from a model backend (the SDK or FakeModel). error_class None on success, else
    'max_turns', 'timeout', 'rate_limit', 'overloaded', 'auth', 'billing', 'model_not_found', 'guardrail', 'unknown'."""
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
    allowed: bool
    reason: str
    sessions_today: int
    weekly_utilization_pct: float | None = None
    wait_until: UtcStr | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Notification:
    """One plain-text message, already sanitised by output.compose; an 'alert_cleared' carries its alert's key."""
    msg_id: RecordId
    kind: NotificationKind
    created_at: UtcStr
    text: str
    dedupe_key: str | None = None
    priority: Literal["normal", "high"] = "normal"


@dataclass(frozen=True, slots=True, kw_only=True)
class SendResult:
    """An adapter's answer; queued=True means it is retried."""
    msg_id: RecordId
    ok: bool
    adapter: str
    sent_at: UtcStr | None = None
    queued: bool = False
    detail: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HealthCheck:
    name: str
    ok: bool
    value: str
    limit: str
    message: str
    checked_at: UtcStr
