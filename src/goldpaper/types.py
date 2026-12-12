"""Shared types. Stored times are UTC strings (rule 7); money is a decimal string, never a float (rule 8). Contract
records travel as dicts validated against contracts/; these dataclasses cover rows and messages."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Mapping, TypeVar

UtcStr = str
DecStr = str
RecordId = str

RunMode = Literal["live", "replay", "backfill", "test"]
ObsStatus = Literal["verified", "unverified", "suspect", "failed"]   # failed: not read by this run's collection
OBS_FLAGS = (
    "market_closed",        # its market is shut; the last close counts
    "not_confirmed_today",  # pakgold's confirmation time is not from today
    "wide_bound",           # > 10% from parity: suspect (a wrong number)
    "no_timezone",          # the source time had no zone: stored as null, never guessed
    "future_time",          # the source time is in the future: suspect
    "clock_suspect",        # our clock was >= 2 s off internet time when read
)
FetchOutcome = Literal["ok", "not_modified", "http_error", "network_error", "bad_content", "source_inactive",
                       "source_paused", "rate_limited"]
RunKind = Literal["daily", "event", "check", "replay", "test", "review"]
RunStatus = Literal["started", "decided", "no_decision_data", "no_decision_agent", "no_decision_budget",
                    "skipped_holiday", "skipped_owner", "aborted", "failed", "checked", "not_due", "reviewed"]
RunEventType = Literal["trigger", "context", "tool_call", "message", "report", "reasoning", "decision", "error",
                       "web", "precheck", "refusal", "session_start", "session_end", "archive", "review"]
NotificationKind = Literal["run", "no_decision", "alert", "alert_cleared", "event", "test", "report"]

T = TypeVar("T")


def to_dict(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_dict(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    return obj


_NESTED = ("Problem", "RegistryStamp", "RunRef")


def from_plain(cls: type[T], data: Mapping[str, Any]) -> T:
    """A dataclass from a store row or its JSON wire form; unknown keys ignored."""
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


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRef:
    run_id: RecordId | None
    root_run_id: RecordId | None
    mode: RunMode


@dataclass(frozen=True, slots=True, kw_only=True)
class Cutoff:
    """Nothing stored after as_of is readable by this run; slot is the run's start time (its collection began then)."""
    run_id: RecordId
    root_run_id: RecordId
    mode: RunMode
    as_of: UtcStr
    slot: UtcStr
    signals: Literal["shown", "hidden"] = "shown"

    def gate_run(self) -> dict:
        return {"run_id": self.run_id, "root_run_id": self.root_run_id, "mode": self.mode, "as_of": self.as_of}

    def ref(self) -> RunRef:
        return RunRef(run_id=self.run_id, root_run_id=self.root_run_id, mode=self.mode)


@dataclass(frozen=True, slots=True, kw_only=True)
class Problem:
    """Code from contracts/problems.json; readers branch on code, never on message."""
    code: str
    message: str
    field: str | None = None
    source: str | None = None
    level: Literal["error", "warning"] = "warning"

    def contract(self) -> dict:
        return {"code": self.code, "message": self.message[:500], "field": self.field, "source": self.source}


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryStamp:
    versions: Mapping[str, str]
    hash: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Observation:
    """One price and side; observed_at is the source time when it has a zone, else the fetch time."""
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
    """One version of one news item; a new fingerprint for a known fixed_id is a new version."""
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
    fetch_id: RecordId | None = None
    mode: RunMode = "live"
    kind: Literal["news"] = "news"
    schema_version: str = "1.0"


@dataclass(frozen=True, slots=True, kw_only=True)
class FetchLog:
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
    items_new: int = 0
    items_updated: int = 0
    items_skipped: int = 0
    stored_at: UtcStr | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpResponse:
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
    """A failing data check is not a rejection: the row keeps its status."""
    record_id: RecordId
    action: Literal["stored", "skipped", "rejected"]
    stored_at: UtcStr | None = None
    status: str | None = None
    problem: Problem | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingRecord:
    """A write-once record; the writer fills stored_at, prev_hash, hash and links (index of an earlier record of the
    batch, its field) in one transaction."""
    record_type: str
    record_id: RecordId
    body: Mapping[str, Any]
    run: RunRef | None
    as_of: UtcStr | None
    links: Mapping[str, tuple[int, str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredRecord:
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


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceQuote:
    observation_id: RecordId
    name: str
    side: str
    value: DecStr
    unit: str
    source_id: str
    observed_at: UtcStr
    status: ObsStatus
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Run:
    """One run of a slot (scheduled_for); a missed slot is never backdated."""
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
    """One run's mutable state, shared by every session of the run (the gateways, readers, write tools and context
    builder); the cycle sets role before each session. A specialist's calls have a state of their own (role: its name)
    sharing picks and passes."""
    cutoff: Cutoff
    role: str = "predictor"                            # predictor, critic or a specialist
    critique_cap: int = 2                              # the cycle lowers it to 1 in degrade mode or when time is short
    reasoning_id: RecordId | None = None
    decision_id: RecordId | None = None
    writes: list[dict] = field(default_factory=list)   # accepted writes in order: {tool, record_id, stage?, round2?}
    brief_hash: str | None = None
    read_ids: list[RecordId] = field(default_factory=list)
    opened: set[str] = field(default_factory=set)       # news items read with read_news, Reports read in full with
    #                                                     get_report: what was read, not only listed
    seen: list[dict] = field(default_factory=list)
    web: list[dict] = field(default_factory=list)      # every web search and fetch, as the hook logged it
    numbers: set[str] = field(default_factory=set)     # every number in the briefs, tool answers and web results
    shown_ids: set[str] = field(default_factory=set)   # every record id in a reader's answer: citable, not read
    refused_claims: set[Decimal] = field(default_factory=set)   # numbers the number check refused in this run
    after_costs: list[dict] = field(default_factory=list)   # each answer: tolas, horizon, up, flat, down, waiting_cost
    tag: str | None = None                             # the latest view's situation, for its decision (Stage 17)
    held_back: str | None = None                       # the last view's chances and call, after the reasoning
    rejected_writes: dict[str, int] = field(default_factory=dict)
    blocked_tools: int = 0
    trigger: dict | None = None                        # an event run's trigger, code-built (brief and snapshot)
    review: dict | None = None                         # a review pass: its run, the decision, what that run read
    picks: dict[str, dict] = field(default_factory=dict)   # specialist → {pass, reason, last}; empty: Phase 2
    passes: list[dict] = field(default_factory=list)   # each specialist pass this run, as it started and ended
    failed_tools: list[str] = field(default_factory=list)   # tools whose call failed inside (a pass's Report: partial)

    def gate_run(self) -> dict:
        return self.cutoff.gate_run()


@dataclass(frozen=True, slots=True, kw_only=True)
class Brief:
    """A stored prompt pack: text is exactly what the model gets."""
    text: str
    pack_hash: str
    token_estimate: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class DataGate:
    ok: bool
    reasons: tuple[str, ...] = ()
    news_failed: bool = False
    quotes: tuple[PriceQuote, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Receipt:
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
    """One session's result; error_class None on success."""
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
    runs_today: int
    weekly_utilization_pct: float | None = None   # the higher of our own count and the plan's reading
    degrade: bool = False                          # one critique, no round 2


@dataclass(frozen=True, slots=True, kw_only=True)
class Notification:
    """One plain-text message, built by output.compose."""
    msg_id: RecordId
    kind: NotificationKind
    created_at: UtcStr
    text: str
    dedupe_key: str | None = None
    priority: Literal["normal", "high"] = "normal"


@dataclass(frozen=True, slots=True, kw_only=True)
class SendResult:
    """queued=True means it is retried."""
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
