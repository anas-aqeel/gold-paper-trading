"""Rules, settings and secrets, kept apart:

1. ``Rules``: the Phase 1 numbers (docs/PHASE1.md), versioned and hashed so every record says which rules it ran under.
   Changing one is a reviewed release, never a runtime setting.
2. ``Settings``: paths and run options from GOLDPAPER_* variables, then the admin TOML (GOLDPAPER_CONFIG, default
   /etc/goldpaper/config.toml), then defaults. The model name comes only from there: never from the repo.
3. Secrets: never in the repo or Settings. ``read_secret(name)`` reads the systemd credential
   ($CREDENTIALS_DIRECTORY/<name>, LoadCredential=) or its one environment variable; each service loads only its own.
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
EXAMPLE_MODEL_ID = "example-model-id"
"""The only model string allowed in the repo: a placeholder for examples and tests."""

AGENT_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
FORBIDDEN_AGENT_ENV_PREFIXES = (
    # The runner refuses to start while any is set: only your Max plan's OAuth token, never an API key, another
    # provider, a gateway or another login (names from the pinned Claude Code 2.1.316).
    "ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_API_KEY", "CLAUDE_CODE_GATEWAY_", "CLAUDE_CODE_PROVIDER_",
    "CLAUDE_CODE_HOST_AUTH", "CLAUDE_CODE_CUSTOM_OAUTH", "CLAUDE_CODE_OAUTH_TOKEN_FILE",
    "CLAUDE_CODE_SESSION_ACCESS_TOKEN", "CLAUDE_CODE_SESSIONS_OAUTH", "AWS_BEARER_TOKEN_BEDROCK",
)
SECRET_ENV = {   # secret name (systemd credential file) → the one environment variable that may carry it instead
    "claude_oauth_token": AGENT_TOKEN_ENV,                  # from `claude setup-token`; the run service only
    "healthchecks_ping_url": "GOLDPAPER_HEALTHCHECKS_URL",  # check UUIDs are secrets
    "gmail_app_password": "GOLDPAPER_GMAIL_APP_PASSWORD",   # the sender only
    "backup_age_recipient": "GOLDPAPER_BACKUP_RECIPIENT",   # an age PUBLIC key; the VPS never holds the private one
}
RULES_VERSION = "p1.3"


@dataclass(frozen=True, slots=True)
class Rules:
    """The Phase 1 numbers, each from a PHASE1.md bullet or question default."""
    # Costs and sizes (Q14)
    packing_per_bar_pkr: Decimal = Decimal("2000")          # Rs 2,000 packing per 2-tola bar
    bar_tola: Decimal = Decimal("2")                        # one 2-tola bar per BUY
    buy_min_target_margin_per_tola: Decimal = Decimal("1000")  # BUY target > entry + Rs 1,000 a tola
    tola_in_oz: Decimal = Decimal("0.375")                  # parity = world $/oz × open-market $ × 0.375
    association_offset_pkr: Decimal = Decimal("22536")      # rate = 100 × quoted $/oz + Rs 22,536 (Q3)
    # Horizons (Q12)
    call_horizon_sessions: int = 12
    view_horizon_days: int = 14
    view_range_pct: int = 80
    # Data checks
    parity_wide_pct: Decimal = Decimal("10")                # > 10% from parity → suspect
    parity_change_pct: Decimal = Decimal("3")               # change apart from parity's by > 3% → suspect...
    change_hold_minutes: int = 30                           # ...unless it holds on two readings ≥ 30 min apart
    world_verify_pct: Decimal = Decimal("0.5")              # two world sources within 0.5% → verified
    world_fresh_seconds: int = 300
    tt_fresh_seconds: int = 35 * 60                         # in counter hours
    clock_skew_alert_seconds: int = 2
    source_future_tolerance_seconds: int = 60
    # News
    news_overlap_minutes: int = 30
    news_old_hours: int = 48
    story_title_overlap: Decimal = Decimal("0.8")
    story_window_hours: int = 48
    first_run_news_hours: int = 24
    gdelt_min_interval_seconds: int = 5
    article_text_days: int = 90                             # never backed up (Q6)
    news_late_intervals: int = 4                            # health reminder only
    # Brief and readers
    brief_max_news: int = 20
    brief_max_tokens: int = 12000
    reader_news_default: int = 20
    memory_max_items: int = 10
    # Write tools
    write_resends: int = 2
    baseline_min_sessions: int = 20
    # Checks engine and scoreboard (Q15)
    fill_guard_pct: Decimal = Decimal("1")
    unresolved_window_sessions: int = 3
    scoreboard_min_independent: int = 10
    # Session runner and budget governor (Q2, Q9, Q10)
    max_turns: int = 30
    session_timeout_seconds: int = 20 * 60
    sessions_per_day: int = 2                               # the run plus one retry
    weekly_usage_skip_pct: int = 80
    blocked_tool_limit: int = 3
    daily_run_time_pkt: str = "18:00"
    rerun_until_pkt: str = "21:00"
    token_expiry_alert_days: tuple[int, ...] = (30, 14, 7, 1)
    # Operations
    disk_free_min_pct: int = 15
    backup_max_age_minutes: int = 90

    def as_dict(self) -> dict[str, Any]:
        """Plain JSON form: Decimals as strings, tuples as lists."""
        return {k: str(v) if isinstance(v, Decimal) else list(v) if isinstance(v, tuple) else v
                for k, v in asdict(self).items()}


RULES = Rules()


def rules_hash(rules: Rules = RULES) -> str:
    """content_hash of the rules with their version; stored in every run record and decision snapshot."""
    from goldpaper.contracts import content_hash  # local import: contracts imports config
    return content_hash({"rules_version": RULES_VERSION, "rules": rules.as_dict()})


@dataclass(frozen=True, slots=True)
class Settings:
    """Paths and run options (``load_settings()``; tests: the ``settings`` fixture, mode 'test')."""
    repo_root: Path
    tools_dir: Path                 # your price tools (src/tools), wrapped, never rewritten
    agent_home: Path                # the agent's read-only home: CLAUDE.md and .claude/skills/*
    data_dir: Path
    db_path: Path                   # the live store; one writer service owns it
    replay_db_path: Path            # replays and tests: a separate file, never read by a live run
    raw_dir: Path
    articles_dir: Path              # article text, 90 days, never in backups or run archives (Q6)
    packs_dir: Path                 # prompt packs by hash
    runs_dir: Path                  # one archive folder per run, kept forever
    outbox_dir: Path                # every producer queues here; the sender delivers
    locks_dir: Path
    backups_dir: Path
    writer_socket: Path
    mode: str = "live"              # 'live' or 'test'; a replay gets mode 'replay' (for_replay)
    model: str | None = None        # None → the runner refuses to start
    claude_cli_path: Path | None = None  # None → the SDK's bundled CLI
    notifier: str = "outbox"        # notifier.ADAPTERS
    notify_to: str | None = None    # your inbox, one plain address; admin config only
    notify_from: str | None = None  # the AI's own Gmail address; admin config only
    user_agent: str = "goldpaper/0.1 (personal non-commercial research; paper trading only)"
    rules: Rules = field(default_factory=Rules)

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.raw_dir, self.articles_dir, self.packs_dir, self.runs_dir, self.outbox_dir,
                  self.locks_dir, self.backups_dir, self.db_path.parent, self.replay_db_path.parent,
                  self.writer_socket.parent):
            p.mkdir(parents=True, exist_ok=True)

    def for_replay(self) -> "Settings":
        """The replay store and its own packs, runs and outbox under data_dir/replay (PHASE1 Store): never mixed with
        the live ones, and the sender (live outbox only) never delivers a replay's message."""
        base = self.data_dir / "replay"
        return replace(self, db_path=self.replay_db_path, mode="replay", packs_dir=base / "packs",
                       runs_dir=base / "runs", outbox_dir=base / "outbox")


def load_settings(environ: Mapping[str, str] | None = None, *, repo_root: Path | None = None) -> Settings:
    """Environment (GOLDPAPER_DATA_DIR, _DB, _REPLAY_DB, _MODE, _MODEL, _CLAUDE_CLI, _NOTIFIER, _NOTIFY_TO,
    _NOTIFY_FROM, _AGENT_HOME, _TOOLS_DIR, _WRITER_SOCKET, _CONFIG), then the admin TOML ([paths], [agent], [notifier], [run]), then
    defaults (data_dir <repo>/var; the installer sets /var/lib/goldpaper)."""
    env = os.environ if environ is None else environ
    root = (repo_root or REPO_ROOT).resolve()
    path = Path(env.get("GOLDPAPER_CONFIG") or DEFAULT_ADMIN_CONFIG)
    cfg = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    paths, agent, notif, run = (cfg.get(k, {}) for k in ("paths", "agent", "notifier", "run"))

    def pick(env_key: str, section: Mapping[str, Any], key: str, default: Any) -> Any:
        for v in (env.get(env_key), section.get(key)):
            if v not in (None, ""):
                return v
        return default

    data = Path(pick("GOLDPAPER_DATA_DIR", paths, "data_dir", root / "var"))
    model, cli = pick("GOLDPAPER_MODEL", agent, "model", None), pick("GOLDPAPER_CLAUDE_CLI", agent, "claude_cli", None)
    to, sender = pick("GOLDPAPER_NOTIFY_TO", notif, "to", None), pick("GOLDPAPER_NOTIFY_FROM", notif, "from", None)
    return Settings(
        repo_root=root,
        tools_dir=Path(pick("GOLDPAPER_TOOLS_DIR", paths, "tools_dir", root / "src" / "tools")),
        agent_home=Path(pick("GOLDPAPER_AGENT_HOME", paths, "agent_home", root / "agent_home")),
        data_dir=data,
        db_path=Path(pick("GOLDPAPER_DB", paths, "db", data / "store" / "live.sqlite3")),
        replay_db_path=Path(pick("GOLDPAPER_REPLAY_DB", paths, "replay_db", data / "store" / "replay.sqlite3")),
        raw_dir=data / "raw", articles_dir=data / "articles", packs_dir=data / "packs", runs_dir=data / "runs",
        outbox_dir=data / "outbox", locks_dir=data / "locks", backups_dir=data / "backups",
        writer_socket=Path(pick("GOLDPAPER_WRITER_SOCKET", paths, "writer_socket", data / "run" / "writer.sock")),
        mode=str(pick("GOLDPAPER_MODE", run, "mode", "live")),
        model=str(model) if model else None,
        claude_cli_path=Path(cli) if cli else None,
        notifier=str(pick("GOLDPAPER_NOTIFIER", notif, "adapter", "outbox")),
        notify_to=None if to is None else str(to),            # TOML could hold a bare number
        notify_from=None if sender is None else str(sender),
    )


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    """The systemd credential $CREDENTIALS_DIRECTORY/<name>, else its environment variable; None when absent. Never
    log or store the value."""
    if name not in SECRET_ENV:
        raise KeyError(f"unknown secret {name!r}; add it to goldpaper.config.SECRET_ENV")
    env = os.environ if environ is None else environ
    if env.get("CREDENTIALS_DIRECTORY") and (p := Path(env["CREDENTIALS_DIRECTORY"]) / name).is_file():
        return p.read_text(encoding="utf-8").strip() or None
    v = env.get(SECRET_ENV[name])
    return v.strip() if v else None


def is_forbidden_agent_env(name: str) -> bool:
    """True when this variable may route the agent to an API key, another provider, a gateway or another host (any
    CLAUDE_* name ending in _BASE_URL too)."""
    return name != AGENT_TOKEN_ENV and (name.startswith(FORBIDDEN_AGENT_ENV_PREFIXES)
                                        or (name.startswith("CLAUDE_") and name.endswith("_BASE_URL")))


def forbidden_agent_env(environ: Mapping[str, str] | None = None) -> list[str]:
    """The forbidden names that are set (non-empty), sorted. The runner refuses to start when this is not empty."""
    return sorted(k for k, v in (os.environ if environ is None else environ).items() if v and is_forbidden_agent_env(k))
