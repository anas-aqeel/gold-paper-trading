"""Rules (the Phase 1 numbers), Settings (paths and options) and secrets (systemd credentials), kept apart."""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ADMIN_CONFIG = Path("/etc/goldpaper/config.toml")
EXAMPLE_MODEL_ID = "example-model-id"
DEFAULT_EFFORT = "high"         # the session's reasoning effort, [agent] effort (agent.runner.EFFORT_LEVELS)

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
    "gold_api_key": "GOLDPAPER_GOLD_API_KEY",               # optional: daily world gold history (cli backfill)
}
RUN_ROLES = ("predictor", "critic")   # a run's sessions
ROLES = (*RUN_ROLES, "reviewer")   # each its own home, gateway, sessions, model and effort ([agent.<role>])
RULES_VERSION = "p2.0"


@dataclass(frozen=True, slots=True)
class Rules:
    # Paper ledger (Q14): 1-tola bars, bought at the TT-bar sell plus packing, sold at the TT-bar buy
    start_cash_pkr: Decimal = Decimal("1000000")
    packing_per_tola_pkr: Decimal = Decimal("2000")
    goal_since: str = "2026-11-24"   # the buying goal from the install date (Stage 14): no sells; the timing score
    level_deadline_max_days: int = 21    # a BUY level stands at most this long (Stage 15)
    reach_gap: Decimal = Decimal("0.10")   # a level's own chance this far above history's needs reach_because
    wait_edge_pct: Decimal = Decimal("0.5")   # a wait needs a level this much cheaper by its odds, or dearer waiting
    step_gap_days: int = 3   # after a buy, a wait needs no edge this long: steps are paced, never rushed (owner)
    event_quiet_hours: int = 24   # before a playbook event a wait needs no edge, a BUY its why_before (Stage 16)
    playbook_days: int = 21   # the playbook's events fall within this many days (Stage 16)
    # Reviews (Stage 17 step 2, plan §3.18)
    review_move_pct: Decimal = Decimal("5")   # the TT-bar buy this far from a decision's...
    review_move_days: int = 10                # ...within this many run days: one review per move
    review_if_days: int = 30                  # a view's review_if lasts at most this many days
    review_minutes: tuple[int, int] = (15, 10)   # pass A (the decision's cutoff), pass B (the outcome)
    reviews_a_day: tuple[int, int] = (3, 1)      # the owner's, then automatic ones; the owner's wait, never dropped
    review_expiry_days: int = 30              # an automatic request not run by then expires (kept, marked)
    # Data checks
    parity_wide_pct: Decimal = Decimal("10")                # > 10% from parity (world × dollar mid) → suspect
    silver_parity_wide_pct: Decimal = Decimal("40")         # silver's: its local premium runs 12-16% (30 Nov 2026)
    world_verify_pct: Decimal = Decimal("0.5")              # two world sources within 0.5%...
    world_fresh_seconds: int = 300                          # ...read within 5 min of each other → verified
    clock_skew_alert_seconds: int = 2
    tt_grace_minutes: int = 60      # a run whose own TT-bar read failed takes one this recent (24 Nov: one 503)
    source_future_tolerance_seconds: int = 60
    # News
    news_overlap_minutes: int = 30
    news_old_hours: int = 48
    story_title_overlap: Decimal = Decimal("0.8")
    story_window_hours: int = 48
    first_run_news_hours: int = 24
    gdelt_min_interval_seconds: int = 5
    article_text_days: int = 90                             # never backed up (Q6)
    # Brief and readers
    recent_decisions_shown: int = 5                         # in the brief
    reader_news_default: int = 20
    # Write tools
    write_resends: int = 2
    # Cycle runner and budget governor (Q2, Q9, Q10; plan §3.5): minutes from the slot; the run unit's timeout is
    # run_cap_minutes plus 10 minutes
    max_turns: int = 60                                     # per session
    cycle_cap_minutes: int = 70
    collect_minutes: int = 5
    predictor_1_minutes: int = 25                           # research, reasoning, draft
    critic_minutes: int = 12
    predictor_2_minutes: int = 12                           # answers, final, decision: always reserved
    round2_minutes: int = 16                                # the critic and the predictor again, half each...
    round2_left_minutes: int = 20                           # ...only if this much is left after session 2
    weekly_usage_degrade_pct: int = 60                      # one critique, no round 2
    weekly_usage_skip_pct: int = 80
    blocked_tool_limit: int = 3
    run_slots_pkt: tuple[str, ...] = ("12:00", "18:00")     # Mon–Sat; a failed run is retried 30 min later
    run_slots_later: tuple[str, ...] = ()                   # the owner's new times (control.scheduled)...
    run_slots_from: str = ""                                # ...from this Karachi day (YYYY-MM-DD)
    token_expiry_alert_days: tuple[int, ...] = (30, 14, 7, 1)
    light_run_moved_pkt: str = "19:00"                      # the 18:00 run on a US CPI or jobs day (out at 18:30)
    # The hourly check and event runs (plan §2c; decided 2 Nov): code only, a quick check by the fast model on a story
    event_move_pct: Decimal = Decimal("2")                  # the TT-bar buy since the last run's cutoff
    story_outlets: int = 2                                  # a breaking story: this many outlets...
    story_check_hours: int = 2                              # ...within 2 hours...
    story_check_overlap: Decimal = Decimal("0.5")           # ...at a looser word overlap (the quick check filters)
    event_gap_minutes: int = 90                             # no event run this close to a scheduled one
    event_cap_minutes: int = 52                             # no retry
    event_session_minutes: tuple[int, int, int] = (12, 10, 10)   # session 1, the one critique, session 2
    # Specialists (plan §3.5, §3.9; [agent] specialists): sub-agents inside predictor session 1, which gets these
    # minutes more in a review, a light and an event run when a pass is picked. A review's 45 fit five first passes,
    # two at a time, in three waves of up to 15; its cap stays 105: when every wave runs long, round 2 gives way first.
    # A light run with specialists has its own session minutes and cap (§3.5); the event cap holds them.
    specialist_minutes: tuple[int, int, int] = (45, 8, 15)
    specialist_pass_minutes: int = 15                       # each pass
    specialist_parallel: int = 2                            # passes running at once (D18)
    specialist_max_turns: int = 30                          # each pass's sub-agent
    asks_per_run: int = 2                                   # follow-up questions after the first passes; reviews only
    light_session_minutes: tuple[int, int, int] = (15, 12, 10)   # session 1, the critic, session 2
    light_cap_minutes: int = 66
    review_cap_minutes: int = 105
    # Scoreboard (plan §3.8, D9)
    log_score_floor: Decimal = Decimal("0.01")              # a chance of 0 for what happened scores as 1%
    keep_min_pairs: int = 40                                # scored 7-day draft-final pairs before the critic's rule
    critic_accept_pct: tuple[int, int] = (20, 80)
    track_min_calls: int = 5                                # a voice's record counts from this many calls a horizon
    call_dead_band_pct: Decimal = Decimal("1")              # a call's direction: a smaller move is flat
    gate_use_factor: Decimal = Decimal("2.5")               # Gate G: Phase 2's weekly use × this, under the degrade %
    # Operations
    disk_free_min_pct: int = 15
    backup_max_age_minutes: int = 46 * 60                   # one after each run: Sat 18:00 to Mon 12:00 + retry

    def slots_on(self, day: date) -> tuple[str, ...]:
        """The run slots on a Karachi day from today on."""
        return self.run_slots_later if self.run_slots_later and day.isoformat() >= self.run_slots_from \
            else self.run_slots_pkt

    @property
    def run_cap_minutes(self) -> int:
        """The longest run's cap: a review with specialists (the run unit's timeout is this plus 10 minutes)."""
        return max(self.review_cap_minutes, self.light_cap_minutes, self.event_cap_minutes)


RULES = Rules()


def rules_hash(rules: Rules = RULES) -> str:
    from goldpaper.contracts import content_hash  # local import: contracts imports config
    plain = {k: str(v) if isinstance(v, Decimal) else list(v) if isinstance(v, tuple) else v
             for k, v in asdict(rules).items()}
    return content_hash({"rules_version": RULES_VERSION, "rules": plain})


@dataclass(frozen=True, slots=True)
class Settings:
    agent_home: Path                # the agent's read-only home: CLAUDE.md and .claude/skills/*
    data_dir: Path
    db_path: Path                   # the live store; one writer service owns it
    articles_dir: Path              # article text, 90 days, never in backups or run archives (Q6)
    packs_dir: Path                 # prompt packs by hash
    runs_dir: Path                  # one archive folder per run, kept forever
    outbox_dir: Path                # every producer queues here; the sender delivers
    locks_dir: Path
    backups_dir: Path
    writer_socket: Path
    mode: str = "live"              # 'live' or 'test'
    model: str | None = None        # None → the runner refuses to start
    fast_model: str | None = None   # [agent] fast_model: the hourly check's quick story check; None → no quick check
    surface_model: str | None = None   # [agent] surface_model: specialists' surface passes; None → fast_model
    effort: str = DEFAULT_EFFORT
    notifier: str = "outbox"        # notifier.ADAPTERS
    notify_style: str = "full"      # [notifier] style: "short" is one line and the dashboard link ([dashboard] url)
    dashboard_bind: str = "127.0.0.1:8787"   # [dashboard] bind: host:port, the VPS's Tailscale address
    dashboard_url: str | None = None         # [dashboard] url: the link short emails carry
    notify_to: str | None = None    # your inbox, one plain address; admin config only
    notify_from: str | None = None  # the AI's own Gmail address; admin config only
    user_agent: str = "goldpaper/0.1 (personal non-commercial research; paper trading only)"
    roles: Mapping[str, Mapping[str, str]] = field(default_factory=dict)   # [agent.<role>] model or effort
    specialists: tuple[str, ...] = ()   # [agent] specialists: producers.json agent cards; empty is the Phase 2 shape
    weekly_budget: Mapping[str, Decimal] = field(default_factory=dict)     # [budget.weekly] model → API-price USD
    rules: Rules = field(default_factory=Rules)

    def model_for(self, role: str) -> str | None:
        return self.roles.get(role, {}).get("model") or self.model

    def effort_for(self, role: str) -> str:
        return self.roles.get(role, {}).get("effort") or self.effort


def load_settings(environ: Mapping[str, str] | None = None, *, repo_root: Path | None = None) -> Settings:
    """Environment, then the admin TOML, then defaults."""
    env = os.environ if environ is None else environ
    root = (repo_root or REPO_ROOT).resolve()
    path = Path(env.get("GOLDPAPER_CONFIG") or DEFAULT_ADMIN_CONFIG)
    cfg = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    paths, agent, notif, run, dash = (cfg.get(k, {}) for k in ("paths", "agent", "notifier", "run", "dashboard"))

    def pick(env_key: str, section: Mapping[str, Any], key: str, default: Any) -> Any:
        for v in (env.get(env_key), section.get(key)):
            if v not in (None, ""):
                return v
        return default

    data = Path(pick("GOLDPAPER_DATA_DIR", paths, "data_dir", root / "var"))
    model = pick("GOLDPAPER_MODEL", agent, "model", None)
    to, sender = pick("GOLDPAPER_NOTIFY_TO", notif, "to", None), pick("GOLDPAPER_NOTIFY_FROM", notif, "from", None)
    return Settings(
        agent_home=Path(pick("GOLDPAPER_AGENT_HOME", paths, "agent_home", root / "agent_home")),
        data_dir=data,
        db_path=Path(pick("GOLDPAPER_DB", paths, "db", data / "store" / "live.sqlite3")),
        articles_dir=data / "articles", packs_dir=data / "packs", runs_dir=data / "runs",
        outbox_dir=data / "outbox", locks_dir=data / "locks", backups_dir=data / "backups",
        writer_socket=Path(pick("GOLDPAPER_WRITER_SOCKET", paths, "writer_socket", data / "run" / "writer.sock")),
        mode=str(pick("GOLDPAPER_MODE", run, "mode", "live")),
        model=str(model) if model else None,
        fast_model=(str(fast) if (fast := pick("GOLDPAPER_FAST_MODEL", agent, "fast_model", None)) else None),
        surface_model=(str(m) if (m := pick("GOLDPAPER_SURFACE_MODEL", agent, "surface_model", None)) else None),
        effort=str(pick("GOLDPAPER_EFFORT", agent, "effort", DEFAULT_EFFORT)),
        notifier=str(pick("GOLDPAPER_NOTIFIER", notif, "adapter", "outbox")),
        notify_style=str(notif.get("style") or "full"), dashboard_bind=str(dash.get("bind") or "127.0.0.1:8787"),
        dashboard_url=str(dash["url"]) if dash.get("url") else None,
        notify_to=None if to is None else str(to),            # TOML could hold a bare number
        notify_from=None if sender is None else str(sender),
        roles={r: {k: str(v) for k, v in agent[r].items() if k in ("model", "effort") and v not in (None, "")}
               for r in ROLES if isinstance(agent.get(r), Mapping)},
        specialists=tuple(map(str, agent.get("specialists") or ())),
        weekly_budget={str(m): Decimal(str(v)) for m, v in cfg.get("budget", {}).get("weekly", {}).items()},
    )


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    """The systemd credential $CREDENTIALS_DIRECTORY/<name>, else its environment variable."""
    if name not in SECRET_ENV:
        raise KeyError(f"unknown secret {name!r}; add it to goldpaper.config.SECRET_ENV")
    env = os.environ if environ is None else environ
    if env.get("CREDENTIALS_DIRECTORY") and (p := Path(env["CREDENTIALS_DIRECTORY"]) / name).is_file():
        return p.read_text(encoding="utf-8").strip() or None
    v = env.get(SECRET_ENV[name])
    return v.strip() if v else None


def is_forbidden_agent_env(name: str) -> bool:
    """A variable that may route the agent to an API key, another provider or host."""
    return name != AGENT_TOKEN_ENV and (name.startswith(FORBIDDEN_AGENT_ENV_PREFIXES)
                                        or (name.startswith("CLAUDE_") and name.endswith("_BASE_URL")))


def forbidden_agent_env(environ: Mapping[str, str] | None = None) -> list[str]:
    return sorted(k for k, v in (os.environ if environ is None else environ).items() if v and is_forbidden_agent_env(k))
