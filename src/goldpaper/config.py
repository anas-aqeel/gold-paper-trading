"""Settings, business rules and secrets. Implemented by the scaffolder.

Three kinds of configuration, kept apart on purpose:

1. ``Rules``: the Phase 1 numbers from docs/PHASE1.md (costs, horizons, freshness limits, check thresholds, budgets).
   They live in the repo, are versioned (``RULES_VERSION``) and hashed (``rules_hash``) so every record can say which
   rules it ran under. Changing one is a reviewed release, never a runtime setting.
2. ``Settings``: paths and run options. Loaded from the environment (``GOLDPAPER_*``), then an admin-only TOML file
   (``GOLDPAPER_CONFIG``, default ``/etc/goldpaper/config.toml`` when it exists), then defaults. The model name is
   ONLY ever read from there (``GOLDPAPER_MODEL`` or ``[agent] model``): no model identifier is stored in the repo.
3. Secrets: never in the repo, never in Settings. ``read_secret(name)`` reads a systemd credential
   (``$CREDENTIALS_DIRECTORY/<name>``, from ``LoadCredential=``) or the one environment variable mapped to it. Each
   service loads only its own (PHASE1 Guardrails).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ADMIN_CONFIG = Path("/etc/goldpaper/config.toml")

MODEL_ENV = "GOLDPAPER_MODEL"
EXAMPLE_MODEL_ID = "example-model-id"
"""The only model string allowed in the repo: a placeholder for examples and tests."""

FORBIDDEN_AGENT_ENV = (
    # The runner refuses to start the agent if any of these is set (PHASE1 Session runner; 31 Oct decision: the
    # user's Max plan via CLAUDE_CODE_OAUTH_TOKEN only, never an API key). The first three outrank the OAuth token.
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    # Routing to a cloud provider or a gateway would bill somewhere else: refused too (names found in the pinned
    # Claude Code 2.1.316). The prefix rules below catch every other ANTHROPIC_* and CLAUDE_CODE_USE_* name as well.
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_GATEWAY",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
    "CLAUDE_CODE_GATEWAY_TOKEN",
    "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_FOUNDRY_AUTH_TOKEN",
    "ANTHROPIC_CUSTOM_HEADERS",
    "AWS_BEARER_TOKEN_BEDROCK",
)
FORBIDDEN_AGENT_ENV_PREFIXES = (
    # Refused by prefix, so a provider switch or credential the CLI adds later is caught without a code change
    # (review finding 3): no ANTHROPIC_* variable at all (keys, tokens, base URLs, custom headers, model overrides),
    # every CLAUDE_CODE_USE_* switch, and the CLI's other ways to bring a key, a gateway or another login.
    "ANTHROPIC_",
    "CLAUDE_CODE_USE_",
    "CLAUDE_CODE_API_KEY",
    "CLAUDE_CODE_GATEWAY_",
    "CLAUDE_CODE_PROVIDER_",
    "CLAUDE_CODE_HOST_AUTH",
    "CLAUDE_CODE_CUSTOM_OAUTH",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE",
    "CLAUDE_CODE_SESSION_ACCESS_TOKEN",
    "CLAUDE_CODE_SESSIONS_OAUTH",
    "AWS_BEARER_TOKEN_BEDROCK",
)
FORBIDDEN_AGENT_ENV_SUFFIXES = ("_BASE_URL",)
"""...and any CLAUDE_* name ending in _BASE_URL (another API host)."""
AGENT_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"

SECRET_ENV = {
    # secret name (systemd credential file name) -> the one environment variable that may carry it instead
    "claude_oauth_token": AGENT_TOKEN_ENV,      # from `claude setup-token` on your device; claude service only
    "healthchecks_ping_url": "GOLDPAPER_HEALTHCHECKS_URL",  # treat check UUIDs as secrets (research 07)
    "gmail_app_password": "GOLDPAPER_GMAIL_APP_PASSWORD",   # the sender's Google app password; sender only
    "whatsapp_token": "GOLDPAPER_WHATSAPP_TOKEN",           # maybe later: a WhatsApp adapter; sender only
    "backup_age_recipient": "GOLDPAPER_BACKUP_RECIPIENT",   # an age PUBLIC key; the VPS never holds the private one
}

RULES_VERSION = "p1.2"   # p1.2 (integration): + source_future_tolerance_seconds, news_late_intervals


@dataclass(frozen=True, slots=True)
class Rules:
    """The Phase 1 numbers. Each field cites the PHASE1.md bullet (or question default) it comes from."""
    # Costs and sizes (Q14, D1, D3)
    packing_per_bar_pkr: Decimal = Decimal("2000")         # Rs 2,000 packing per 2-tola bar
    bar_tola: Decimal = Decimal("2")                       # one 2-tola bar per BUY (Phase 1, no paper account)
    buy_min_target_margin_per_tola: Decimal = Decimal("1000")  # BUY target (TT-bar buy) must be > entry + Rs 1,000/tola
    tola_in_oz: Decimal = Decimal("0.375")                 # parity = world $/oz × open-market $ × 0.375
    association_offset_pkr: Decimal = Decimal("22536")     # rate = 100 × quoted $/oz + Rs 22,536 (research 08)
    # Horizons (Q12)
    call_horizon_sessions: int = 12                        # calls judged over 12 trading days
    view_horizon_days: int = 14                            # views judged on the TT-bar sell 14 days after the cutoff
    view_range_pct: int = 80                               # the view's range is an 80% range
    # Data checks (PHASE1 Data checks)
    parity_wide_pct: Decimal = Decimal("10")               # > 10% from parity → suspect; re-reading never clears it
    parity_change_pct: Decimal = Decimal("3")              # change differs from parity's change by > 3% → suspect
    change_hold_minutes: int = 30                          # ...cleared if it holds on two readings ≥ 30 min apart
    world_verify_pct: Decimal = Decimal("0.5")             # world spot verified when two sources agree within 0.5%
    world_fresh_seconds: int = 300                         # world spot fresh if ≤ 5 min old while its market is open
    tt_fresh_seconds: int = 35 * 60                        # TT-bar fresh if read ≤ 35 min ago in counter hours
    clock_skew_alert_seconds: int = 2                      # ≥ 2 s off internet time → alert and no new call
    source_future_tolerance_seconds: int = 60              # a source time > 60 s ahead of our clock is 'in the future'
                                                           # → suspect (data builder's choice; yours to confirm)
    # News (PHASE1 News collector)
    news_overlap_minutes: int = 30                         # APP and GDELT asked since last good fetch minus 30 min
    news_old_hours: int = 48                               # published ≥ 48 h before first seen → 'old'
    story_title_overlap: Decimal = Decimal("0.8")          # one story: 80%+ shared title words...
    story_window_hours: int = 48                           # ...within 48 h
    first_run_news_hours: int = 24                         # the first run gets the last 24 h
    gdelt_min_interval_seconds: int = 5                    # at most one GDELT request per 5 s
    article_text_days: int = 90                            # article text kept 90 days, never backed up (Q6)
    news_late_intervals: int = 4                           # health: a feed is late after 4 polling intervals (a
                                                           # reminder only; late news never stops a run)
    # Brief and readers (PHASE1 Context builder, Readers)
    brief_max_news: int = 20
    brief_max_tokens: int = 12000
    reader_news_default: int = 20
    memory_max_items: int = 10
    # Write tools (PHASE1 Write tools and record chain)
    write_resends: int = 2                                 # two resends, then 'no decision (agent)'
    baseline_min_sessions: int = 20                        # baseline 'not yet available' until 20 trading days stored
    # Checks engine (PHASE1 Checks engine)
    fill_guard_pct: Decimal = Decimal("1")                 # first TT-bar sell > 1% above the call's price → not filled
    unresolved_window_sessions: int = 3                    # no TT-bar price in the last 3 trading days → unresolved
    # Scoreboard (PHASE1 Scoreboard v1, Q15)
    scoreboard_min_independent: int = 10                  # < 10 non-overlapping results → 'too few to judge'
    # Session runner and budget governor (PHASE1, Q9, Q10)
    max_turns: int = 30
    session_timeout_seconds: int = 20 * 60
    sessions_per_day: int = 2                              # the run plus one retry
    weekly_usage_skip_pct: int = 80                        # skip when total weekly Max use is above 80% (Q9)
    blocked_tool_limit: int = 3                            # 3 blocked tool attempts end the session
    daily_run_time_pkt: str = "18:00"                      # Mon–Sat except holidays (Q2)
    rerun_until_pkt: str = "21:00"                         # a missed run reruns only before 21:00
    weekly_summary_weekday: int = 6                        # Sunday (Monday = 0)
    weekly_summary_time_pkt: str = "19:00"
    token_expiry_alert_days: tuple[int, ...] = (30, 14, 7, 1)
    # Operations (PHASE1 Logs, health and backups)
    heartbeat_minutes: int = 15
    backup_minutes: int = 60
    disk_free_min_pct: int = 15
    backup_max_age_minutes: int = 90

    def as_dict(self) -> dict[str, Any]:
        """Plain JSON form: Decimals as strings, tuples as lists (for hashing and records)."""
        out = {}
        for k, v in asdict(self).items():
            out[k] = str(v) if isinstance(v, Decimal) else (list(v) if isinstance(v, tuple) else v)
        return out


RULES = Rules()


def rules_hash(rules: Rules = RULES) -> str:
    """content_hash of the rules with their version; stored in every run record and decision snapshot."""
    from goldpaper.contracts import content_hash  # local import: contracts imports config
    return content_hash({"rules_version": RULES_VERSION, "rules": rules.as_dict()})


@dataclass(frozen=True, slots=True)
class Settings:
    """Paths and run options. Build with ``load_settings()``; tests use the ``settings`` fixture (tests/conftest.py),
    which points every path into a temporary directory and sets mode 'test'."""
    repo_root: Path
    contracts_dir: Path
    registry_dir: Path
    tools_dir: Path                 # your own price tools (src/tools), wrapped, never rewritten
    agent_home: Path                # the agent's read-only home: CLAUDE.md and .claude/skills/*
    data_dir: Path
    db_path: Path                   # the live store (SQLite); one writer service owns it
    replay_db_path: Path            # replays, tests and backfills: a separate file, never read by a live run
    raw_dir: Path                   # raw response hashes and extracted values (pages are not archived; Q4, Q6)
    articles_dir: Path              # article text, kept 90 days, left out of backups and run archives (Q6)
    packs_dir: Path                 # prompt packs by hash (packs/<hash>)
    runs_dir: Path                  # one archive folder per run, kept forever
    outbox_dir: Path                # the file outbox every producer writes; the sender delivers it by email
    locks_dir: Path
    backups_dir: Path
    writer_socket: Path             # the single writer's Unix socket
    mode: str = "live"              # 'live' or 'test'; replays get their own Settings with mode 'replay'
    model: str | None = None        # from GOLDPAPER_MODEL or the admin config; None → the runner refuses to start
    claude_cli_path: Path | None = None  # a pinned Claude Code binary; None → the SDK's bundled CLI
    notifier: str = "outbox"        # notifier adapter name (goldpaper.output.notifier.ADAPTERS)
    notify_to: str | None = None    # the recipient: your own inbox, exactly one plain address (a list, a display
                                    # name or a channel is refused by notifier.check_recipient); admin config only
    notify_from: str | None = None  # the sender: the AI's own Gmail address (its app password is the secret
                                    # 'gmail_app_password'); admin config only. Neither address is ever in the repo
    user_agent: str = "goldpaper/0.1 (personal non-commercial research; paper trading only)"
    rules: Rules = field(default_factory=Rules)

    def ensure_dirs(self) -> None:
        """Create the data folders (not the repo ones). Safe to call twice."""
        for p in (self.data_dir, self.raw_dir, self.articles_dir, self.packs_dir, self.runs_dir, self.outbox_dir,
                  self.locks_dir, self.backups_dir, self.db_path.parent, self.replay_db_path.parent,
                  self.writer_socket.parent):
            p.mkdir(parents=True, exist_ok=True)

    def for_replay(self) -> "Settings":
        """The same settings pointed at the separate replay store (PHASE1 Store: replays and tests use a separate
        database file, so they never reach a live run). A replay's prompt packs, run archives and messages go to
        their own folders under data_dir/replay, so they never mix with the live ones and the sender (which reads
        only the live outbox) never delivers a replay's message."""
        base = self.data_dir / "replay"
        return replace(self, db_path=self.replay_db_path, mode="replay", packs_dir=base / "packs",
                       runs_dir=base / "runs", outbox_dir=base / "outbox")


def _admin_config(environ: Mapping[str, str]) -> dict[str, Any]:
    path = Path(environ.get("GOLDPAPER_CONFIG") or DEFAULT_ADMIN_CONFIG)
    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_settings(environ: Mapping[str, str] | None = None, *, repo_root: Path | None = None) -> Settings:
    """Settings from the environment, then the admin TOML file, then defaults.

    Environment: GOLDPAPER_DATA_DIR, GOLDPAPER_DB, GOLDPAPER_REPLAY_DB, GOLDPAPER_MODE, GOLDPAPER_MODEL,
    GOLDPAPER_CLAUDE_CLI, GOLDPAPER_NOTIFIER, GOLDPAPER_NOTIFY_TO, GOLDPAPER_NOTIFY_FROM, GOLDPAPER_AGENT_HOME,
    GOLDPAPER_TOOLS_DIR, GOLDPAPER_WRITER_SOCKET, GOLDPAPER_CONFIG (the TOML path).
    TOML: [paths] data_dir, db, replay_db, agent_home, tools_dir, writer_socket; [agent] model, claude_cli;
    [notifier] adapter, from, to; [run] mode.
    Default data_dir is <repo>/var (git-ignored) for development; the installer sets /var/lib/goldpaper."""
    env = os.environ if environ is None else environ
    root = (repo_root or REPO_ROOT).resolve()
    cfg = _admin_config(env)
    paths, agent, notif, run = (cfg.get(k, {}) for k in ("paths", "agent", "notifier", "run"))

    def pick(env_key: str, section: Mapping[str, Any], key: str, default: Any) -> Any:
        v = env.get(env_key)
        if v not in (None, ""):
            return v
        v = section.get(key)
        return default if v in (None, "") else v

    data_dir = Path(pick("GOLDPAPER_DATA_DIR", paths, "data_dir", root / "var"))
    model = pick("GOLDPAPER_MODEL", agent, "model", None)
    cli = pick("GOLDPAPER_CLAUDE_CLI", agent, "claude_cli", None)
    contracts_dir = root / "contracts"
    return Settings(
        repo_root=root,
        contracts_dir=contracts_dir,
        registry_dir=contracts_dir / "registry",
        tools_dir=Path(pick("GOLDPAPER_TOOLS_DIR", paths, "tools_dir", root / "src" / "tools")),
        agent_home=Path(pick("GOLDPAPER_AGENT_HOME", paths, "agent_home", root / "agent_home")),
        data_dir=data_dir,
        db_path=Path(pick("GOLDPAPER_DB", paths, "db", data_dir / "store" / "live.sqlite3")),
        replay_db_path=Path(pick("GOLDPAPER_REPLAY_DB", paths, "replay_db", data_dir / "store" / "replay.sqlite3")),
        raw_dir=data_dir / "raw",
        articles_dir=data_dir / "articles",
        packs_dir=data_dir / "packs",
        runs_dir=data_dir / "runs",
        outbox_dir=data_dir / "outbox",
        locks_dir=data_dir / "locks",
        backups_dir=data_dir / "backups",
        writer_socket=Path(pick("GOLDPAPER_WRITER_SOCKET", paths, "writer_socket", data_dir / "run" / "writer.sock")),
        mode=str(pick("GOLDPAPER_MODE", run, "mode", "live")),
        model=str(model) if model else None,
        claude_cli_path=Path(cli) if cli else None,
        notifier=str(pick("GOLDPAPER_NOTIFIER", notif, "adapter", "outbox")),
        notify_to=_text_or_none(pick("GOLDPAPER_NOTIFY_TO", notif, "to", None)),
        notify_from=_text_or_none(pick("GOLDPAPER_NOTIFY_FROM", notif, "from", None)),
    )


def _text_or_none(value: Any) -> str | None:
    """A recipient or sender as text (TOML could hold a bare number); None when unset."""
    return None if value is None else str(value)


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    """A secret by name: the systemd credential file $CREDENTIALS_DIRECTORY/<name> first, then the one environment
    variable mapped in SECRET_ENV. None when absent. Never log or store the value; never put it in a URL that is
    logged (goldpaper.data.http strips secrets from logged URLs)."""
    if name not in SECRET_ENV:
        raise KeyError(f"unknown secret {name!r}; add it to goldpaper.config.SECRET_ENV")
    env = os.environ if environ is None else environ
    cred_dir = env.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        p = Path(cred_dir) / name
        if p.is_file():
            return p.read_text(encoding="utf-8").strip() or None
    v = env.get(SECRET_ENV[name])
    return v.strip() if v else None


def is_forbidden_agent_env(name: str) -> bool:
    """True when this variable may route the agent to an API key, another provider, a gateway or another host."""
    if name == AGENT_TOKEN_ENV:
        return False
    return (name in FORBIDDEN_AGENT_ENV or name.startswith(FORBIDDEN_AGENT_ENV_PREFIXES)
            or (name.startswith("CLAUDE_") and name.endswith(FORBIDDEN_AGENT_ENV_SUFFIXES)))


def forbidden_agent_env(environ: Mapping[str, str] | None = None) -> list[str]:
    """The forbidden names that are set (non-empty): every FORBIDDEN_AGENT_ENV name, and any name the prefix or
    suffix rules catch, sorted. The runner refuses to start when this is not empty."""
    env = os.environ if environ is None else environ
    return sorted(k for k, v in env.items() if v and is_forbidden_agent_env(k))
