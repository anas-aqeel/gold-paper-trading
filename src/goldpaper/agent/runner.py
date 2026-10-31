"""The session runner: one locked-down Claude session per trading day. Owner: builder 'agent'.

PHASE1 flow steps 6–12 and the Session runner bullets: at 18:00 PKT Mon–Sat the runner sets the cutoff, checks prices
are fresh (goldpaper.knowledge.context.data_gate) and checks the usage budget (goldpaper.agent.budget); the context
builder writes stage 1; the runner starts one session; it never resumes an old session; Claude's built-in memory is
off; at most 30 turns and 20 min; a startup check compares version, model, tools and permission rules (any mismatch
ends the run and alerts you); the run is archived with its transcript and the notifier sends the daily message.
Crash → one retry if before 21:00; usage limit → wait for the reset if before 21:00, else skip the day; login,
billing or unknown error → stop all runs and alert you. Nothing is backdated.

The 31 Oct decisions: the Claude Agent SDK on your own Max plan, authenticated ONLY by CLAUDE_CODE_OAUTH_TOKEN (from
`claude setup-token`); never an API key. So, before anything starts (``preflight``):
- refuse if any forbidden variable is set (config.forbidden_agent_env: ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN and
  ANTHROPIC_BASE_URL outrank the OAuth token, and in -p mode an API key is always used when present; also every other
  ANTHROPIC_* name, every CLAUDE_CODE_USE_* provider switch, key file descriptors, gateways and CLAUDE_*_BASE_URL), or
  if bare mode is switched on in the environment (CLAUDE_CODE_SIMPLE; bare mode ignores CLAUDE_CODE_OAUTH_TOKEN);
- refuse if the token is missing (or looks like an API key), if no model is configured (GOLDPAPER_MODEL / admin
  config; no model id in the repo), if running as root (bypassPermissions refuses root and the service user is
  'claude'), if the agent home is missing or (live mode) writable by the service user, or if the installed SDK or its
  bundled CLI is not the pinned version;
- never pass --bare (bare mode ignores CLAUDE_CODE_OAUTH_TOKEN).

Agent SDK options (``build_options``; names checked in claude-agent-sdk 0.2.176, bundled CLI 2.1.316):
  cwd = settings.agent_home (admin-owned, read-only: agent_home/CLAUDE.md and agent_home/.claude/skills/*);
  system_prompt = {'type': 'file', 'path': agent_home/CLAUDE.md}: CLAUDE.md IS the system prompt (it replaces Claude
    Code's default prompt), and CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 stops the CLI loading it a second time as project
    memory (the scaffold note: one or the other, not both);
  setting_sources = ['project'] only (skills load from agent_home/.claude/skills); skills = SKILL_NAMES (the SDK adds
    Skill(<name>) to allowed_tools); tools = ['Skill'] (the only built-in tool available);
  allowed_tools = the gold tool ids (auto-approved; Skill is approved per listed skill by the SDK);
  disallowed_tools = DISALLOWED_TOOLS; permission_mode = 'dontAsk'; mcp_servers = {'gold': gateway.sdk_server()};
  strict_mcp_config = True; hooks = {'PreToolUse': [HookMatcher(hooks=[deny_by_default_hook])]};
  max_turns = rules.max_turns; model = settings.model; env = agent_env(...) with CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 and
  a fresh CLAUDE_CONFIG_DIR per run (wiped after archiving); continue_conversation False; resume None;
  verbatim_prompts = True (the brief carries quoted news: an '@/path' or '/command' inside it must not make Claude Code
    read a file or run a command); settings = FLAG_SETTINGS (auto-memory off, bypass mode disabled, no shell lines in
    skills); extra_args = {'no-session-persistence': None} (nothing on disk to resume);
  cli_path = settings.claude_cli_path (a pinned binary) or the SDK's bundled CLI.
Note: allowed_tools only auto-approves; it does not restrict. Restriction comes from tools=['Skill'],
disallowed_tools and the PreToolUse hook, which denies anything not in the allowlist (deny by default) and counts
blocked attempts; 3 in one run end the session (PHASE1 Guardrails). The hook never grants: an allowed tool gets no
decision, so the permission rules still apply.

Tests never run the live agent: ``DailyRunner`` takes a ``ModelBackend``; tests pass goldpaper.agent.fake_model.FakeModel.
The functions the runner wires together (data gate, briefs, readers, write tools, run log, messages) come through
``RunnerParts``: the real ones by default, doubles in unit tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import stat
import time
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from goldpaper import RELEASE_TAG
from goldpaper.config import (AGENT_TOKEN_ENV, RULES, SECRET_ENV, Rules, Settings, forbidden_agent_env,
                              is_forbidden_agent_env, read_secret, rules_hash)
from goldpaper.contracts import bytes_hash, content_hash
from goldpaper.ids import new_id
from goldpaper.knowledge import context as _context
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import predictor_tools
from goldpaper.output import compose as _compose
from goldpaper.records import snapshot as _snapshot
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools
from goldpaper.timeutil import Clock, fmt_pkt, karachi_date, parse_utc, pkt_at, to_utc_str
from goldpaper.types import Brief, Cutoff, DataGate, Problem, Run, RunState, SessionResult, to_dict

SKILL_NAMES = ("read-prices", "sort-news", "form-view", "write-call", "self-check")
"""The predictor's SKILL.md files: agent_home/.claude/skills/<name>/SKILL.md."""

DISALLOWED_TOOLS = (
    # Shell, files, notebooks, web (PHASE1 Guardrails, Q17)
    "Bash", "BashOutput", "KillShell", "KillBash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead",
    "WebSearch", "WebFetch", "Glob", "Grep", "LS", "LSP", "REPL", "JavaScript",
    # Sub-agents, tasks, plans, questions, scheduling, messaging and the other built-ins of CLI 2.1.316
    "Task", "Agent", "TaskOutput", "TaskStop", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "TodoWrite",
    "SlashCommand", "ExitPlanMode", "EnterPlanMode", "AskUserQuestion", "ToolSearch", "ListMcpResourcesTool",
    "ReadMcpResourceTool", "SendUserMessage", "SendMessage", "TeamCreate", "TeamDelete", "CronCreate", "CronDelete",
    "CronList", "ScheduleWakeup", "RemoteTrigger", "Monitor", "PushNotification", "EnterWorktree", "ExitWorktree",
    "Workflow", "Sleep", "Config", "StructuredOutput", "Artifact", "SendUserFile",
)
"""Built-in tools removed outright (bare names). Shell, file edits, web search and web fetch are denied (Q17). The
list names every built-in found in the pinned CLI; the hook denies anything else that might appear later."""

BUILTIN_TOOLS = ("Skill",)
"""ClaudeAgentOptions.tools: the only built-in tool the predictor has (its SKILL.md files)."""
PERMISSION_MODE = "dontAsk"
SETTING_SOURCES = ("project",)
PINNED_SDK_VERSION = "0.2.176"
PINNED_CLI_VERSION = "2.1.316"
FLAG_SETTINGS = {
    # Passed as --settings (the flag layer, the highest user-controlled layer). Keys checked in CLI 2.1.316.
    "autoMemoryEnabled": False,                   # ARCHITECTURE §4.5: no session memory
    "disableSkillShellExecution": True,           # a SKILL.md can never run a shell line
    "permissions": {"defaultMode": PERMISSION_MODE, "disableBypassPermissionsMode": "disable"},
}
EXTRA_ARGS: dict[str, str | None] = {"no-session-persistence": None}
"""Nothing is written to disk for a later --resume (the runner keeps its own transcript of the stream)."""
CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"
PASS_THROUGH_ENV = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
                    "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS")
"""Only network settings reach the CLI from the parent (the local egress proxy for Anthropic's hostnames)."""
BARE_MODE_ENV = "CLAUDE_CODE_SIMPLE"
TOOL_SEARCH_ENV, TOOL_SEARCH_OFF = "ENABLE_TOOL_SEARCH", "false"
"""The pinned CLI defers MCP tools behind ToolSearch unless this is false; ToolSearch is removed, so it must be off."""
OVERLOAD_BACKOFF_MINUTES = 15

# Runner refusal codes. They describe the runtime, not data: they appear in run events, the run's reason and alerts,
# never in a contract record, so they are not in contracts/registry/problems.json (listed here instead).
P_ENV_FORBIDDEN = "AGENT_ENV_FORBIDDEN"
P_BARE_MODE = "AGENT_BARE_MODE"
P_TOKEN_MISSING = "AGENT_TOKEN_MISSING"
P_TOKEN_IS_API_KEY = "AGENT_TOKEN_IS_API_KEY"
P_MODEL_MISSING = "AGENT_MODEL_MISSING"
P_ROOT = "AGENT_RUNS_AS_ROOT"
P_HOME_MISSING = "AGENT_HOME_MISSING"
P_HOME_WRITABLE = "AGENT_HOME_WRITABLE"
P_VERSION = "AGENT_VERSION_MISMATCH"
P_CLI_MISSING = "AGENT_CLI_MISSING"
P_STARTUP = "STARTUP_MISMATCH"
RUNNER_PROBLEM_CODES = (P_ENV_FORBIDDEN, P_BARE_MODE, P_TOKEN_MISSING, P_TOKEN_IS_API_KEY, P_MODEL_MISSING, P_ROOT,
                        P_HOME_MISSING, P_HOME_WRITABLE, P_VERSION, P_CLI_MISSING, P_STARTUP)

ToolDispatch = Callable[[str, Mapping[str, Any]], dict]
"""goldpaper.agent.gateway.Gateway.dispatch: (bare tool name, input) → JSON-ready dict."""


def _p(code: str, message: str, *, field: str | None = None) -> Problem:
    return Problem(code=code, message=message, field=field, source="runner", level="error")


@dataclass(frozen=True, slots=True)
class SessionSpec:
    """Everything one session needs, independent of the backend.

    Additive to the agreed fields (all optional): the callbacks the runner uses to see the session as it happens
    (on_init: the CLI's init event → problems, empty = verified; on_message: (kind, summary) for the run log;
    on_rate_limit: each RateLimitInfo for the budget governor), the guardrail limit, where to write the raw
    transcript and the pinned CLI binary."""
    run_id: str
    prompt: str                       # the stage-1 brief text
    agent_home: Path
    model: str
    allowed_tools: tuple[str, ...]
    disallowed_tools: tuple[str, ...] = DISALLOWED_TOOLS
    skills: tuple[str, ...] = SKILL_NAMES
    max_turns: int = 30
    timeout_seconds: int = 1200
    env: Mapping[str, str] = field(default_factory=dict)
    config_dir: Path | None = None    # fresh CLAUDE_CONFIG_DIR, wiped after the run is archived
    blocked_tool_limit: int = RULES.blocked_tool_limit
    transcript_path: Path | None = None
    cli_path: Path | None = None
    on_init: Callable[[Mapping[str, Any]], list[Problem]] | None = None
    on_message: Callable[[str, Mapping[str, Any]], None] | None = None
    on_rate_limit: Callable[[Any], None] | None = None

    def transcript_file(self) -> Path | None:
        if self.transcript_path is not None:
            return self.transcript_path
        return self.config_dir / "goldpaper-transcript.jsonl" if self.config_dir is not None else None


class ModelBackend(Protocol):
    async def run_session(self, spec: SessionSpec, dispatch: ToolDispatch, gateway: Any) -> SessionResult:
        """Run one session to the end and return its result. Must never resume or continue a session."""
        ...


# ------------------------------------------------------------------ refusal rules

def preflight(settings: Settings, environ: Mapping[str, str], *, euid: int | None = None) -> list[Problem]:
    """Refusal rules checked before any session (see module doc). Empty list = may start. Plain-English messages;
    never includes a secret's value."""
    out: list[Problem] = []
    for name in forbidden_agent_env(environ):
        out.append(_p(P_ENV_FORBIDDEN, f"{name} is set in the agent's environment. The agent runs only on your Max "
                                       f"plan login (CLAUDE_CODE_OAUTH_TOKEN), never on an API key or another "
                                       f"provider: remove {name} from the claude service.", field=name))
    if environ.get(BARE_MODE_ENV):
        out.append(_p(P_BARE_MODE, f"{BARE_MODE_ENV} is set, which switches Claude Code to bare mode; bare mode "
                                   f"ignores your login token. Remove it from the claude service.", field=BARE_MODE_ENV))
    token = read_secret("claude_oauth_token", environ)
    if not token:
        out.append(_p(P_TOKEN_MISSING, "The Claude login token is missing. Create it with `claude setup-token` on "
                                       "your own device and store it on the VPS as the claude_oauth_token credential.",
                      field=AGENT_TOKEN_ENV))
    elif token.startswith("sk-ant-" + "api"):
        out.append(_p(P_TOKEN_IS_API_KEY, "The stored Claude login token looks like an API key. Use the token from "
                                          "`claude setup-token` (your Max plan login) instead.", field=AGENT_TOKEN_ENV))
    if not settings.model:
        out.append(_p(P_MODEL_MISSING, "No model is configured. Set [agent] model in the admin config on the VPS "
                                       "(or GOLDPAPER_MODEL); the model name is never kept in the repo.", field="model"))
    uid = os.geteuid() if euid is None else euid
    if uid == 0:
        out.append(_p(P_ROOT, "The runner is running as root. Run it as the 'claude' service user.", field="euid"))
    out += _agent_home_problems(settings, uid)
    out += _version_problems(settings)
    return out


def _agent_home_problems(settings: Settings, uid: int) -> list[Problem]:
    home = Path(settings.agent_home)
    needed = [home / "CLAUDE.md", home / "GOAL.md"] + [home / ".claude" / "skills" / n / "SKILL.md" for n in SKILL_NAMES]
    missing = [str(p.relative_to(home)) for p in needed if not p.is_file()]
    if not home.is_dir() or missing:
        return [_p(P_HOME_MISSING, f"The agent home {home} is incomplete; missing: {', '.join(missing) or 'the folder'}.",
                   field="agent_home")]
    if settings.mode != "live":
        return []  # development checkouts are writable; the read-only rule is for the VPS
    writable = []
    for p in [home, *sorted(home.rglob("*"))]:
        st = p.lstat()
        if st.st_uid == uid or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or stat.S_ISLNK(st.st_mode):
            writable.append(str(p.relative_to(home)) or ".")
    if writable:
        return [_p(P_HOME_WRITABLE, "The agent home must be admin-owned and read-only for the claude user; these are "
                                    f"owned by it, group/world-writable or symlinks: {', '.join(writable[:8])}.",
                   field="agent_home")]
    return []


def _version_problems(settings: Settings) -> list[Problem]:
    out = []
    try:
        from importlib.metadata import version
        sdk = version("claude-agent-sdk")
        from claude_agent_sdk._cli_version import __cli_version__ as cli
    except Exception:
        return [_p(P_VERSION, "The Claude Agent SDK is not installed in this environment.", field="claude-agent-sdk")]
    if sdk != PINNED_SDK_VERSION:
        out.append(_p(P_VERSION, f"The Claude Agent SDK is {sdk}, but the pinned version is {PINNED_SDK_VERSION}.",
                      field="claude-agent-sdk"))
    if settings.claude_cli_path is None and cli != PINNED_CLI_VERSION:
        out.append(_p(P_VERSION, f"The bundled Claude Code is {cli}, but the pinned version is {PINNED_CLI_VERSION}.",
                      field="claude_code_version"))
    if settings.claude_cli_path is not None:
        p = Path(settings.claude_cli_path)
        if not (p.is_file() and os.access(p, os.X_OK)):
            out.append(_p(P_CLI_MISSING, f"The pinned Claude Code binary {p} is missing or not executable.",
                          field="claude_cli"))
    return out


def agent_env(settings: Settings, environ: Mapping[str, str], *, config_dir: Path) -> dict[str, str]:
    """The environment the CLI subprocess gets: CLAUDE_CODE_OAUTH_TOKEN (read via config.read_secret),
    CLAUDE_CODE_DISABLE_AUTO_MEMORY=1, CLAUDE_CONFIG_DIR=config_dir, DISABLE_AUTOUPDATER=1, HOME=config_dir, a minimal
    PATH, LANG, ENABLE_TOOL_SEARCH=false. The SDK merges the parent's os.environ into the child ({**os.environ,
    **options.env} in the pinned SDK), so this is not "nothing else from the parent": what keeps an API key or another
    provider out is preflight's refusal (config.forbidden_agent_env) AND this function setting every forbidden name the
    parent holds to '' (options.env wins over the inherited value).

    Tool search is off (ENABLE_TOOL_SEARCH=false): the pinned CLI defers MCP tools behind ToolSearch by default, and
    ToolSearch is removed here, so the gold tools must be sent up front (review finding 6).

    Also: CLAUDE.md is not loaded a second time as project memory (CLAUDE_CODE_DISABLE_CLAUDE_MDS; it is the system
    prompt file), no '@file' mentions, no bundled skills, no telemetry or error reports, few API retries; the
    parent's proxy settings pass through; other services' secrets and the credentials folder that the parent may hold
    are blanked for the child (each service loads only its own token)."""
    token = read_secret("claude_oauth_token", environ)
    if not token:
        raise ValueError("the Claude login token is missing (preflight refuses this first)")
    cfg = Path(config_dir)
    env = {
        AGENT_TOKEN_ENV: token,
        "CLAUDE_CONFIG_DIR": str(cfg),
        "HOME": str(cfg),
        "TMPDIR": str(cfg / "tmp"),
        "PATH": CHILD_PATH,
        "LANG": "C.UTF-8",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1",
        "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        "CLAUDE_CODE_DISABLE_CRON": "1",
        "CLAUDE_CODE_MAX_RETRIES": "2",
        TOOL_SEARCH_ENV: TOOL_SEARCH_OFF,
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }
    for k in PASS_THROUGH_ENV:
        if environ.get(k):
            env[k] = environ[k]
    for var in SECRET_ENV.values():
        if var != AGENT_TOKEN_ENV and environ.get(var):
            env[var] = ""
    for k in environ:
        if k.startswith("GOLDPAPER_") or k == "CREDENTIALS_DIRECTORY" or is_forbidden_agent_env(k):
            env[k] = ""   # the SDK copies the parent's environment: blank what the child must never inherit
    return env


# ------------------------------------------------------------------ the guardrail hook

def _skill_name(tool_input: Mapping[str, Any]) -> str | None:
    for key in ("skill", "name", "command"):
        v = tool_input.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip().lstrip("/")
    return None


def tool_allowed(tool_name: str, tool_input: Mapping[str, Any], allowed: Sequence[str],
                 skills: Sequence[str] = SKILL_NAMES) -> tuple[bool, str]:
    """The allowlist rule, shared by the hook and the tests: a gold tool on the list, or 'Skill' naming a listed
    skill. Everything else is denied (deny by default). Returns (allowed, reason when denied)."""
    allowed_set = set(allowed)
    if tool_name == "Skill":
        if "Skill" not in allowed_set and not any(a.startswith("Skill(") for a in allowed_set):
            return False, "Skills are not available in this session."
        name = _skill_name(tool_input if isinstance(tool_input, Mapping) else {})
        if name in skills or f"Skill({name})" in allowed_set:
            return True, ""
        return False, f"Only these skills are available: {', '.join(skills)}."
    if tool_name in allowed_set and not tool_name.startswith("Skill"):
        return True, ""
    return False, (f"{tool_name[:80]} is not one of your tools. Use only the gold tools and your skills; shell, files, "
                   "web and every other tool are off for this research run.")


def make_pretool_hook(allowed: Sequence[str], on_block: Callable[[str], Any], *, skills: Sequence[str] = SKILL_NAMES,
                      limit: int = RULES.blocked_tool_limit) -> Callable[..., Awaitable[dict]]:
    """An async PreToolUse hook (input, tool_use_id, context) → hook output. Allows only tool names in `allowed`
    (including 'Skill' with a listed skill); everything else gets {'hookSpecificOutput': {'hookEventName':
    'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': ...}} and on_block(tool_name).

    An allowed tool gets {} (no decision): the hook never grants, so the permission rules still apply. on_block may
    return the run's total of blocked attempts (Gateway.record_block does); at `limit` the output also carries
    continue_=False with a stopReason, which ends the session (PHASE1 Guardrails: 3 blocked attempts)."""
    allowed_t = tuple(allowed)
    skills_t = tuple(skills)
    count = {"n": 0}

    async def deny_by_default(input_data: Mapping[str, Any], tool_use_id: str | None, context: Any) -> dict:
        name = str(input_data.get("tool_name") or "")
        tool_input = input_data.get("tool_input") or {}
        ok, why = tool_allowed(name, tool_input, allowed_t, skills_t)
        if ok:
            return {}
        count["n"] += 1
        total = on_block(name)
        total = total if isinstance(total, int) else count["n"]
        out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                      "permissionDecisionReason": why}}
        if total >= limit:
            out["continue_"] = False
            out["stopReason"] = f"Session ended by the guardrail: {total} blocked tool attempts in this run."
        return out

    deny_by_default.blocked = lambda: count["n"]  # type: ignore[attr-defined]
    return deny_by_default


def unlisted_tool_uses(message: Any, spec: SessionSpec) -> list[str]:
    """The tool names an AssistantMessage tried that the session does not offer at all (anything but 'Skill' and the
    allowlisted gold tools: Bash, Read, WebFetch, another MCP server's tool...). The CLI answers those 'No such tool'
    before any hook runs, so the PreToolUse hook never counts them; the backend counts them instead, so the
    'three blocked attempts end the session' guardrail sees every attempt (review finding 10). 'Skill' is left to the
    hook, which sees it (an unlisted skill is denied and counted there)."""
    out = []
    for b in getattr(message, "content", None) or ():
        if type(b).__name__ != "ToolUseBlock":
            continue
        name = str(getattr(b, "name", "") or "")
        if name != "Skill" and name not in spec.allowed_tools:
            out.append(name)
    return out


# ------------------------------------------------------------------ SDK options and the startup check

def policy_document(spec: SessionSpec) -> dict:
    """What the agent may do, as data: its hash (policy_hash) goes into every decision's provenance."""
    return {"tools": list(BUILTIN_TOOLS), "allowed_tools": sorted(spec.allowed_tools),
            "disallowed_tools": sorted(spec.disallowed_tools), "permission_mode": PERMISSION_MODE,
            "setting_sources": list(SETTING_SOURCES), "skills": list(spec.skills), "max_turns": spec.max_turns,
            "timeout_seconds": spec.timeout_seconds, "blocked_tool_limit": spec.blocked_tool_limit,
            "system_prompt": "file:CLAUDE.md", "strict_mcp_config": True, "verbatim_prompts": True,
            "flag_settings": FLAG_SETTINGS, "extra_args": EXTRA_ARGS, "env_keys": sorted(spec.env),
            "tool_search": spec.env.get(TOOL_SEARCH_ENV), "hook": "PreToolUse deny-by-default",
            "rules_hash": rules_hash()}


def policy_hash(spec: SessionSpec) -> str:
    return content_hash(policy_document(spec))


def build_options(spec: SessionSpec, *, mcp_server: Any, pretool_hook: Callable[..., Awaitable[dict]],
                  cli_path: Path | None = None) -> Any:
    """The claude_agent_sdk.ClaudeAgentOptions for one session, exactly as the module doc lists."""
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    home = Path(spec.agent_home)
    gold_ids = [t for t in spec.allowed_tools if t != "Skill"]
    cli = cli_path if cli_path is not None else spec.cli_path
    return ClaudeAgentOptions(
        tools=list(BUILTIN_TOOLS),
        allowed_tools=gold_ids,
        disallowed_tools=list(spec.disallowed_tools),
        permission_mode=PERMISSION_MODE,
        setting_sources=list(SETTING_SOURCES),
        skills=list(spec.skills),
        system_prompt={"type": "file", "path": str(home / "CLAUDE.md")},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pretool_hook])]},
        mcp_servers={"gold": mcp_server},
        strict_mcp_config=True,
        max_turns=spec.max_turns,
        cwd=str(home),
        env=dict(spec.env),
        model=spec.model,
        cli_path=str(cli) if cli is not None else None,
        continue_conversation=False,
        resume=None,
        verbatim_prompts=True,
        settings=json.dumps(FLAG_SETTINGS, sort_keys=True),
        extra_args=dict(EXTRA_ARGS),
    )


def startup_check(result_init: Mapping[str, Any], spec: SessionSpec, *, expected_cli_version: str | None) -> list[Problem]:
    """Compare the session's init event (tools, model, Claude Code version, permission mode, MCP servers) with spec:
    any extra tool, a missing gold tool, another model or version → problems (the run ends and you're alerted).

    Also: an API key in use (apiKeySource other than 'none'), another working folder, a plugin, or a listed skill
    missing. Extra skills are not a problem by themselves (the skills filter and the hook refuse them); they are
    recorded in the session_start event."""
    init = dict(result_init)
    out: list[Problem] = []
    if spec.env and spec.env.get(TOOL_SEARCH_ENV) != TOOL_SEARCH_OFF:
        out.append(_p(P_STARTUP, f"Tool search is not switched off ({TOOL_SEARCH_ENV}={TOOL_SEARCH_OFF} is missing), "
                                 "so the gold tools could be hidden behind a tool the agent cannot use.",
                      field=TOOL_SEARCH_ENV))
    version = init.get("claude_code_version")
    if expected_cli_version and version != expected_cli_version:
        out.append(_p(P_STARTUP, f"Claude Code reports version {version}, but {expected_cli_version} is pinned.",
                      field="claude_code_version"))
    if init.get("model") != spec.model:
        out.append(_p(P_STARTUP, f"The session runs model {init.get('model')!r}, not the configured one.",
                      field="model"))
    tools = set(init.get("tools") or ())
    expected = set(spec.allowed_tools)
    extra, missing = sorted(tools - expected), sorted(expected - tools)
    if extra:
        out.append(_p(P_STARTUP, f"The session offers tools that are not on the list: {', '.join(extra)}.",
                      field="tools"))
    if missing:
        out.append(_p(P_STARTUP, f"These tools are missing from the session: {', '.join(missing)}.", field="tools"))
    if init.get("permissionMode") != PERMISSION_MODE:
        out.append(_p(P_STARTUP, f"Permission mode is {init.get('permissionMode')!r}, not {PERMISSION_MODE!r}.",
                      field="permissionMode"))
    servers = {s.get("name"): s.get("status") for s in init.get("mcp_servers") or () if isinstance(s, Mapping)}
    if servers.get("gold") != "connected":
        out.append(_p(P_STARTUP, f"The gold tool server is not connected (status {servers.get('gold')!r}).",
                      field="mcp_servers"))
    others = sorted(str(n) for n in servers if n != "gold")
    if others:
        out.append(_p(P_STARTUP, f"Other tool servers are loaded: {', '.join(others)}.", field="mcp_servers"))
    if init.get("apiKeySource", "none") != "none":
        out.append(_p(P_STARTUP, f"An API key is in use ({init.get('apiKeySource')}); the agent must run on your Max "
                                 "plan login only.", field="apiKeySource"))
    cwd = init.get("cwd")
    if cwd and Path(cwd).resolve() != Path(spec.agent_home).resolve():
        out.append(_p(P_STARTUP, "The session is not working in the agent home folder.", field="cwd"))
    if init.get("plugins"):
        out.append(_p(P_STARTUP, "Plugins are loaded; the agent runs without plugins.", field="plugins"))
    skills = init.get("skills")
    if skills is not None:
        lost = sorted(set(spec.skills) - {str(s).split(":")[-1] for s in skills})
        if lost:
            out.append(_p(P_STARTUP, f"These skills did not load: {', '.join(lost)}.", field="skills"))
    return out


# ------------------------------------------------------------------ error classes

def classify_assistant_error(error: str | None, api_error_status: int | None = None) -> str | None:
    """AssistantMessage.error ('authentication_failed', 'billing_error', 'rate_limit', 'invalid_request',
    'server_error', 'unknown') → our error class."""
    if not error:
        return None
    return {"authentication_failed": "auth", "billing_error": "billing", "rate_limit": "rate_limit",
            "server_error": "overloaded"}.get(error) or (
        "model_not_found" if error == "invalid_request" and api_error_status == 404 else "unknown")


_TEXT_CLASSES = (
    ("rate_limit", re.compile(r"rate.?limit|usage limit|limit reached|too many requests", re.I)),
    ("overloaded", re.compile(r"overloaded|temporarily unavailable", re.I)),
    ("model_not_found", re.compile(r"model.{0,40}(not.?found|does not exist|not available)", re.I)),
    ("auth", re.compile(r"authenticat|oauth|unauthori[sz]ed|log ?in|invalid (api )?key|token (has )?expired", re.I)),
    ("billing", re.compile(r"billing|credit balance|payment|subscription", re.I)),
)


def classify_result(*, subtype: str | None, is_error: bool, api_error_status: int | None = None,
                    errors: Sequence[str] = (), text: str | None = None, terminal_reason: str | None = None) -> str | None:
    """A ResultMessage (or ResultError) → None when the session ended normally, else the error class."""
    if not is_error and subtype in (None, "success"):
        return None
    if subtype == "error_max_turns" or terminal_reason == "max_turns":
        return "max_turns"
    status = api_error_status
    if status == 429:
        return "rate_limit"
    if status in (500, 502, 503, 504, 529):
        return "overloaded"
    if status in (401, 403):
        return "auth"
    if status == 402:
        return "billing"
    if status == 404:
        return "model_not_found"
    blob = " ".join([*errors, text or ""])
    for cls, rx in _TEXT_CLASSES:
        if rx.search(blob):
            return cls
    if subtype == "error_during_execution":
        return "crash"
    return "unknown"


# ------------------------------------------------------------------ transcripts

class Transcript:
    """The raw session transcript: one JSON line per message, written as the session goes (archived by the runner
    with quoted news cut to ids and hashes, before the config folder is wiped)."""

    def __init__(self, path: Path | None):
        self.path = path
        self.n = 0
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, kind: str, message: Any) -> None:
        self.n += 1
        if self.path is None:
            return
        line = {"seq": self.n, "kind": kind, "message": _jsonable(message)}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")


def _jsonable(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        try:
            return {"type": type(obj).__name__, **asdict(obj)}
        except TypeError:
            return {"type": type(obj).__name__, "repr": repr(obj)}
    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    return obj


def message_summary(message: Any) -> tuple[str, dict]:
    """(kind, small summary) of an SDK message for a 'message' run event; the full text stays in the transcript."""
    name = type(message).__name__
    if name == "AssistantMessage":
        blocks = getattr(message, "content", []) or []
        return "assistant", {"tools": [getattr(b, "name", "") for b in blocks if type(b).__name__ == "ToolUseBlock"],
                             "text_chars": sum(len(getattr(b, "text", "")) for b in blocks
                                               if type(b).__name__ == "TextBlock"),
                             "error": getattr(message, "error", None)}
    if name == "UserMessage":
        content = getattr(message, "content", None)
        blocks = content if isinstance(content, list) else []
        results = [b for b in blocks if type(b).__name__ == "ToolResultBlock"]
        return "user", {"tool_results": len(results), "errors": sum(1 for b in results if getattr(b, "is_error", False))}
    if name == "ResultMessage":
        return "result", {"subtype": message.subtype, "is_error": message.is_error, "num_turns": message.num_turns,
                          "terminal_reason": getattr(message, "terminal_reason", None)}
    if name == "RateLimitEvent":
        info = message.rate_limit_info
        return "rate_limit", {"status": info.status, "type": info.rate_limit_type, "utilization": info.utilization}
    if name == "SystemMessage" or isinstance(getattr(message, "subtype", None), str):
        return "system", {"subtype": getattr(message, "subtype", None)}
    return "other", {"type": name}


# ------------------------------------------------------------------ the real backend

class SdkBackend:
    """The real backend: claude_agent_sdk.query(prompt=spec.prompt, options=build_options(...)). Reads the init
    system message (tools, model, Claude Code version) for the startup check, RateLimitEvents for the governor, and the
    ResultMessage for SessionResult. Classifies errors (rate_limit, overloaded, auth, billing, model_not_found, unknown).

    query_fn: tests inject a scripted stand-in for claude_agent_sdk.query (same keyword arguments, an async iterator
    of SDK message objects); in production it is None and the SDK's own query is used."""

    def __init__(self, *, query_fn: Callable[..., Any] | None = None,
                 expected_cli_version: str | None = PINNED_CLI_VERSION, init_wait_seconds: float = 60.0):
        self.query_fn = query_fn
        self.expected_cli_version = expected_cli_version
        self.init_wait_seconds = init_wait_seconds
        self.last_options: Any = None

    async def run_session(self, spec: SessionSpec, dispatch: ToolDispatch, gateway: Any) -> SessionResult:
        from claude_agent_sdk import (AssistantMessage, CLINotFoundError, ProcessError, RateLimitEvent, ResultError,
                                      ResultMessage, SystemMessage)

        query_fn = self.query_fn
        if query_fn is None:
            from claude_agent_sdk import query as query_fn  # type: ignore[no-redef]
        transcript = Transcript(spec.transcript_file())
        verified = asyncio.Event()
        status = {"ok": False}
        inner = make_pretool_hook(spec.allowed_tools, gateway.record_block, skills=spec.skills,
                                  limit=spec.blocked_tool_limit)

        async def hook(input_data: Mapping[str, Any], tool_use_id: str | None, context: Any) -> dict:
            # Fail closed: no tool runs before the startup check has passed.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(verified.wait(), self.init_wait_seconds)
            if not status["ok"]:
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                               "permissionDecisionReason": "The session failed its startup check."},
                        "continue_": False, "stopReason": "Startup check failed."}
            return await inner(input_data, tool_use_id, context)

        options = build_options(spec, mcp_server=gateway.sdk_server(), pretool_hook=hook)
        self.last_options = options
        r: dict[str, Any] = {"session_id": None, "error": None, "num_turns": 0, "usage": {}, "model_usage": {},
                             "cost": None, "model": None, "version": None, "tools": (), "resets_at": None,
                             "result_seen": False, "init_seen": False}

        def fail(cls: str) -> None:
            if r["error"] is None:
                r["error"] = cls

        try:
            async with contextlib.aclosing(query_fn(prompt=spec.prompt, options=options)) as stream:
                async for msg in stream:
                    transcript.add(type(msg).__name__, msg)
                    kind, summary = message_summary(msg)
                    if spec.on_message:
                        spec.on_message(kind, summary)
                    if isinstance(msg, SystemMessage) and msg.subtype == "init":
                        # The CLI sends init at the start of each turn: the first goes to the runner (on_init: the
                        # startup check, the session_start event, provenance); any later one is re-checked here.
                        init = dict(msg.data)
                        first = not r["init_seen"]
                        r.update(init_seen=True, session_id=init.get("session_id"), model=init.get("model"),
                                 version=init.get("claude_code_version"), tools=tuple(init.get("tools") or ()))
                        problems = (spec.on_init(init) if first and spec.on_init else
                                    startup_check(init, spec, expected_cli_version=self.expected_cli_version))
                        status["ok"] = not problems
                        verified.set()
                        if problems:
                            fail("startup_check")
                            break
                    elif isinstance(msg, RateLimitEvent):
                        info = msg.rate_limit_info
                        if spec.on_rate_limit:
                            spec.on_rate_limit(info)
                        if info.resets_at:
                            r["resets_at"] = to_utc_str(datetime.fromtimestamp(int(info.resets_at), tz=timezone.utc))
                        overage = (info.rate_limit_type == "overage" and info.status != "rejected") or \
                            (info.status == "rejected" and info.overage_status in ("allowed", "allowed_warning"))
                        if info.status == "rejected" or overage:
                            fail("rate_limit")  # a rejected window, or paid extra usage about to be used: stop now
                            break
                    elif isinstance(msg, AssistantMessage):
                        if msg.error:
                            fail(classify_assistant_error(msg.error) or "unknown")
                        for name in unlisted_tool_uses(msg, spec):
                            gateway.record_block(name, "not a tool of this session (answered 'No such tool')")
                    elif isinstance(msg, ResultMessage):
                        r.update(result_seen=True, session_id=msg.session_id or r["session_id"],
                                 num_turns=msg.num_turns, usage=dict(msg.usage or {}),
                                 model_usage=dict(msg.model_usage or {}), cost=msg.total_cost_usd)
                        cls = classify_result(subtype=msg.subtype, is_error=msg.is_error,
                                              api_error_status=msg.api_error_status, errors=msg.errors or (),
                                              text=msg.result if msg.is_error else None,
                                              terminal_reason=msg.terminal_reason)
                        if cls:
                            fail(cls)
                    if gateway.state.blocked_tools >= spec.blocked_tool_limit:
                        fail("guardrail")
                        break
        except ResultError as e:
            fail(classify_result(subtype=e.subtype, is_error=True, api_error_status=e.api_error_status,
                                 errors=e.errors, text=e.result, terminal_reason=e.terminal_reason) or "unknown")
        except CLINotFoundError:
            fail("unknown")       # a missing CLI does not fix itself on retry
        except ProcessError as e:
            fail(classify_result(subtype="error_during_execution", is_error=True, errors=[str(e.stderr or "")])
                 or "crash")
        except asyncio.CancelledError:
            raise
        except Exception:
            fail("crash")
        finally:
            verified.set()        # release a hook still waiting, so nothing hangs
        if gateway.state.blocked_tools >= spec.blocked_tool_limit:
            r["error"] = "guardrail"
        if r["error"] is None and not r["init_seen"]:
            r["error"] = "startup_check"  # no init event: the session was never verified
        if r["error"] is None and not r["result_seen"]:
            r["error"] = "crash"  # the stream ended without a result
        return SessionResult(
            session_id=r["session_id"], ok=r["error"] is None, error_class=r["error"], num_turns=r["num_turns"],
            usage=r["usage"], model_usage=r["model_usage"], total_cost_usd=r["cost"], model=r["model"],
            claude_code_version=r["version"], tools_seen=r["tools"], blocked_tool_attempts=gateway.state.blocked_tools,
            transcript_path=str(transcript.path) if transcript.path else None, resets_at=r["resets_at"])


# ------------------------------------------------------------------ the daily runner

def default_scoreboard_lines(store: Any, cutoff: Cutoff, rules: Rules) -> list[str]:
    """Plain lines for messages: the decision builder's own Scoreboard.lines (learning.scoreboard.compute), or the
    counts when it gives none."""
    from goldpaper.learning.scoreboard import compute
    sb = compute(store, cutoff, rules)
    lines = [str(x) for x in getattr(sb, "lines", ()) or ()]
    if lines:
        return lines
    out = [f"Calls made: {sb.calls_made}; resolved: {sb.calls_resolved}."]
    if getattr(sb, "too_few_to_judge", False):
        out.append("Too few resolved calls to judge yet.")
    return out


def default_resolved(store: Any, cutoff: Cutoff) -> list[dict]:
    """Outcomes stored since the last shown run (the 'resolved calls' part of the daily message), each call outcome
    with its call kind ('call': BUY or AVOID, from the prediction it resolves) so the message can name it."""
    since = store.last_shown_cutoff(cutoff.as_of)
    out = []
    for rec in store.records("outcome", stored_by=cutoff.as_of):
        if since is None or rec.stored_at > since:
            body = dict(rec.body)
            if body.get("component", "call") == "call" and "call" not in body and body.get("target_id"):
                with contextlib.suppress(Exception):
                    target = store.record(body["target_id"])
                    if target is not None and target.body.get("call") in ("BUY", "AVOID"):
                        body["call"] = target.body["call"]
            out.append(body)
    return out


@dataclass(frozen=True)
class RunnerParts:
    """The functions DailyRunner wires together: the real ones by default (knowledge, records, output, learning).
    Unit tests swap in doubles; nothing else changes."""
    data_gate: Callable[..., DataGate] = _context.data_gate
    build_stage1: Callable[..., Brief] = _context.build_stage1
    build_stage2: Callable[..., Brief] = _context.build_stage2
    store_pack: Callable[[Brief, Settings], Path] = _context.store_pack
    readers: Callable[..., Any] = Readers
    write_tools: Callable[..., Any] = WriteTools
    runlog: Callable[..., Any] = RunLog
    tool_specs: Callable[..., Sequence[Any]] = predictor_tools
    provenance: Callable[..., dict] = _snapshot.provenance
    compose: Any = _compose
    scoreboard_lines: Callable[[Any, Cutoff, Rules], list[str]] = default_scoreboard_lines
    resolved: Callable[[Any, Cutoff], list[dict]] = default_resolved
    quote_open: str = _context.QUOTE_OPEN
    quote_close: str = _context.QUOTE_CLOSE


@dataclass
class _Attempt:
    """What one attempt left behind, for the loop in DailyRunner.run. next is only set when it can happen
    (DailyRunner._can_continue said yes): 'retry' (a new session now) or 'wait' (until wait_until, then again)."""
    run: Run
    next: str | None = None
    wait_until: datetime | None = None
    session_used: bool = False

MAX_ATTEMPT_LOOPS = 6
"""A safety stop for the run loop (at most 2 sessions a day; waits for a usage reset do not use one)."""


class DailyRunner:
    """The daily job (PHASE1 flow 6–12). One instance per process; `run()` is idempotent per Karachi date (a second
    start the same day is a retry only when allowed).

    Additive keyword arguments: parts (RunnerParts), sleep (seconds → None; tests advance a FrozenClock), euid (for
    preflight; default os.geteuid())."""

    def __init__(self, *, settings: Settings, clock: Clock, backend: ModelBackend, environ: Mapping[str, str],
                 store: Any, writer: Any, registries: Any, calendar: Any, notifier: Any, governor: Any,
                 parts: RunnerParts | None = None, sleep: Callable[[float], None] | None = None,
                 euid: int | None = None):
        self.settings = settings
        self.rules = settings.rules
        self.clock = clock
        self.backend = backend
        self.environ = dict(environ)
        self.store = store
        self.writer = writer
        self.registries = registries
        self.calendar = calendar
        self.notifier = notifier
        self.governor = governor
        self.parts = parts or RunnerParts()
        self.sleep = sleep or time.sleep
        self.euid = euid
        self.last_gateway: Any = None       # the last attempt's gateway, spec and session result (for tests and the CLI)
        self.last_spec: SessionSpec | None = None
        self.last_result: SessionResult | None = None

    # ------------------------------------------------------------------ the day

    def run(self, *, kind: str = "daily") -> Run:
        """Holiday or Sunday → 'skipped_holiday'; past 21:00 PKT → 'missed'; preflight refusal → 'aborted' + alert;
        data gate failed → 'no_decision_data' + message; budget refused → 'no_decision_budget'; else the session:
        decided, 'no_decision_agent' (writes refused twice, no call, guardrail stop) or failed (crash: one retry before
        21:00). Archives the run folder (settings.runs_dir/<run_id>/: packs, transcript with quoted news cut to id and
        fingerprint, run events, receipts) and queues the daily message."""
        if kind not in ("daily", "retry"):
            raise ValueError(f"run kind must be 'daily' or 'retry', not {kind!r}")
        now = self.clock.now()
        day = karachi_date(now)
        today = self._runs_today(day)
        attempt = 1
        if today:
            last = today[-1]
            if last.status == "started":
                # The runner that started it is gone (OOM kill, the service timeout, a reboot): cmd_run holds the
                # 'run' lock, so no other runner is alive. Close it, then the normal retry rule applies (finding 17).
                last = self._recover_stuck(last)
            if kind == "daily" or last.status != "failed" or last.attempt >= self.rules.sessions_per_day \
                    or now >= self._deadline(day):
                return last  # idempotent: the day already has its run (a retry only after a failed one)
            if self._calls_on(day):
                return last  # exactly one call per trading day (Q13): a stored call is never followed by a session
            attempt = last.attempt + 1
        if not self.calendar.run_day(day):
            return self._closed_run(kind, "skipped_holiday", f"{day:%a %d %b %Y} is not a run day (Sunday or a "
                                                             "listed holiday).")
        if now >= self._deadline(day):
            return self._closed_run(kind, "missed", f"Started at {fmt_pkt(now)}, after {self.rules.rerun_until_pkt} "
                                                    "PKT: a missed run is not rerun, and nothing is backdated.")
        out = self._attempt(kind, attempt)
        for _ in range(MAX_ATTEMPT_LOOPS):
            if out.next is None:
                break
            if out.next == "wait" and out.wait_until is not None:
                self._wait_until(out.wait_until)
            if self.clock.now() >= self._deadline(day):
                # The reset (plus the margin) came at or after 21:00 PKT: no session starts after the rerun
                # deadline (finding 30). The last attempt's run stands, and the no-decision message goes out now.
                return self._too_late(out.run)
            if out.session_used:
                kind, attempt = "retry", attempt + 1
            out = self._attempt(kind, attempt)
        return out.run

    def _calls_on(self, day: Any) -> list[Any]:
        """The calls (prediction records) of this runner's mode whose cutoff falls on Karachi date `day`."""
        mode = self._mode()
        out = []
        for rec in self.store.records("prediction"):
            as_of = rec.as_of or (rec.body or {}).get("as_of")
            rec_mode = rec.run.mode if rec.run is not None else ((rec.body or {}).get("run") or {}).get("mode")
            if as_of and (rec_mode or "live") == mode and karachi_date(as_of) == day:
                out.append(rec)
        return out

    def _recover_stuck(self, run: Run) -> Run:
        """A run left 'started' by a runner that died. If its call was stored it is 'decided' (and the daily message
        goes out now); otherwise it is 'failed', with an alert. Its config folder is removed."""
        with contextlib.suppress(Exception):
            shutil.rmtree(Path(self.settings.data_dir) / "agent" / run.run_id)
        log = _ResumedLog(self.parts.runlog, run.run_id, self.writer, self.clock, self.store)
        calls = [r for r in self._calls_on(karachi_date(run.as_of))
                 if r.run is not None and r.run.root_run_id == run.root_run_id]
        if calls:
            done = self._finish(run, "decided", "The call was stored; the runner stopped before its wrap-up "
                                                "(process ended), so the daily message was sent late.")
            self._late_daily_message(log, run, calls[-1].record_id)
            return done
        text = (f"The runner stopped without finishing the run started at {fmt_pkt(run.started_at or run.as_of)} "
                "(the process ended: out of memory, the service timeout or a restart); nothing was decided.")
        self._alert(log, "agent-crashed", text)
        return self._finish(run, "failed", text)

    def _late_daily_message(self, log: Any, run: Run, prediction_id: str) -> None:
        """The daily message for a call whose run could not send it (the prices are re-read at the run's cutoff,
        which gives the same rows: nothing stored after the cutoff is readable)."""
        with contextlib.suppress(Exception):
            cutoff = Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode=run.mode,  # type: ignore[arg-type]
                            as_of=str(run.as_of))
            state = RunState(cutoff=cutoff)
            state.prediction_id = prediction_id
            gate = self.parts.data_gate(state, self.store, calendar=self.calendar, rules=self.rules,
                                        registries=self.registries)
            self._daily_message(log, cutoff, state, gate)

    def _too_late(self, run: Run) -> Run:
        log = _ResumedLog(self.parts.runlog, run.run_id, self.writer, self.clock, self.store)
        reason = (f"{run.reason or ''} The wait ended at {fmt_pkt(self.clock.now())}, at or after "
                  f"{self.rules.rerun_until_pkt} PKT, so no session starts today.").strip()
        cutoff = Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode=run.mode,  # type: ignore[arg-type]
                        as_of=str(run.as_of))
        self._no_decision_message(log, cutoff, reason if reason.startswith("No decision") else
                                  f"No decision today: {reason}", [])
        return self._finish(run, run.status, reason)

    def _deadline(self, day: Any) -> datetime:
        return pkt_at(day, self.rules.rerun_until_pkt)

    def _can_continue(self, nxt: str | None, wait: datetime | None, attempt: int, session_used: bool) -> bool:
        """PHASE1: crash → one retry if before 21:00; usage limit → wait for the reset if before 21:00, else skip the
        day. A new session needs a session left today (2: the run plus one retry)."""
        if nxt is None:
            return False
        deadline = self._deadline(karachi_date(self.clock.now()))
        if session_used and attempt >= self.rules.sessions_per_day:
            return False
        if nxt == "wait":
            return wait is not None and wait < deadline
        return self.clock.now() < deadline

    def _wait_until(self, until: datetime) -> None:
        seconds = (until - self.clock.now()).total_seconds() + 30   # a little after the reset
        if seconds > 0:
            self.sleep(seconds)

    def _runs_today(self, day: Any) -> list[Run]:
        since = to_utc_str(pkt_at(day, "00:00"))
        latest: dict[str, Run] = {}
        for run in self.store.runs(since=since):
            if run.kind in ("daily", "retry") and karachi_date(run.scheduled_for) == day:
                latest[run.run_id] = run
        # the latest attempt last; ties keep the store's order (stable sort), never the random part of an id
        return sorted(latest.values(), key=lambda r: (r.attempt, r.started_at or r.scheduled_for))

    def _scheduled_for(self, day: Any) -> str:
        return to_utc_str(pkt_at(day, self.rules.daily_run_time_pkt))

    def _new_run(self, kind: str, attempt: int, now: datetime) -> Run:
        run_id = new_id("run", now)
        stamp = None
        with contextlib.suppress(Exception):
            stamp = self.registries.stamp()
        return Run(run_id=run_id, root_run_id=run_id, mode=self._mode(), kind=kind,  # type: ignore[arg-type]
                   scheduled_for=self._scheduled_for(karachi_date(now)), as_of=to_utc_str(now),
                   started_at=to_utc_str(now), status="started", attempt=attempt, registry_stamp=stamp)

    def _mode(self) -> str:
        return self.settings.mode if self.settings.mode in ("live", "replay", "backfill", "test") else "live"

    def _closed_run(self, kind: str, status: str, reason: str) -> Run:
        """A run that ends before any check (holiday, missed): one row, one event, nothing else."""
        now = self.clock.now()
        run = replace(self._new_run(kind, 1, now), status=status, reason=reason, finished_at=to_utc_str(now))
        self.writer.append_run(run)
        log = self.parts.runlog(run_id=run.run_id, writer=self.writer, clock=self.clock)
        log.log("trigger", "runner", data={"kind": kind, "status": status, "reason": reason})
        return run

    # ------------------------------------------------------------------ one attempt

    def _attempt(self, kind: str, attempt: int) -> _Attempt:
        now = self.clock.now()
        run = self._new_run(kind, attempt, now)
        self.writer.append_run(run)
        # The cutoff barrier (finding 20): stored_at has whole seconds and is stamped when a write transaction starts,
        # and the gate is stored_at <= as_of. Wait until the writer's clock is past the cutoff second, then make one
        # writer round trip (the trigger event): the single writer serialises transactions, so every row stamped at
        # or before the cutoff is committed before anything is read.
        self._settle_cutoff(run.as_of)
        log = self.parts.runlog(run_id=run.run_id, writer=self.writer, clock=self.clock)
        log.log("trigger", "runner", data={"kind": kind, "attempt": attempt, "cutoff": run.as_of})

        problems = preflight(self.settings, self.environ, euid=self.euid)
        if problems:
            log.log("precheck", "runner", data={"check": "preflight", "ok": False,
                                                "problems": [p.contract() for p in problems]})
            text = "The daily Claude run did not start: " + " ".join(p.message for p in problems)
            self._alert(log, "agent-preflight", text)
            return _Attempt(self._finish(run, "aborted", text))
        log.log("precheck", "runner", data={"check": "preflight", "ok": True})

        chain = self.store.state("chain", "verify")
        if chain is not None and chain.get("ok") is False:
            text = ("The record chain check failed, so new calls are paused until it is fixed (collectors and checks "
                    "keep running).")
            log.log("precheck", "runner", data={"check": "chain", "ok": False})
            self._alert(log, "chain-paused", text)
            return _Attempt(self._finish(run, "aborted", text))

        cutoff = Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode=run.mode,  # type: ignore[arg-type]
                        as_of=str(run.as_of))
        state = RunState(cutoff=cutoff)
        gate = self.parts.data_gate(state, self.store, calendar=self.calendar, rules=self.rules,
                                    registries=self.registries)
        log.log("precheck", "runner", data={"check": "data", "ok": gate.ok, "reasons": list(gate.reasons),
                                            "news_failed": gate.news_failed})
        if not gate.ok:
            reason = "No decision today (data): " + " ".join(gate.reasons)   # each reason is a full sentence
            self._no_decision_message(log, cutoff, reason, list(gate.reasons))
            return _Attempt(self._finish(run, "no_decision_data", reason))

        budget = self.governor.allow("retry" if kind == "retry" else "daily")
        log.log("precheck", "runner", data={"check": "budget", "ok": budget.allowed, "reason": budget.reason,
                                            "sessions_today": budget.sessions_today,
                                            "weekly_utilization_pct": budget.weekly_utilization_pct,
                                            "wait_until": budget.wait_until})
        if not budget.allowed:
            stopped = getattr(self.governor, "stop_all_in_force", lambda: None)()
            if stopped:
                self._alert(log, "agent-stopped", budget.reason)
                return _Attempt(self._finish(run, "aborted", budget.reason))
            wait = parse_utc(budget.wait_until) if budget.wait_until else None
            nxt = "wait" if self._can_continue("wait", wait, attempt, session_used=False) else None
            if nxt is None:
                self._no_decision_message(log, cutoff, f"No decision today (usage budget): {budget.reason}", [])
            return _Attempt(self._finish(run, "no_decision_budget", budget.reason), nxt, wait if nxt else None)

        try:
            return self._session(run, kind, attempt, log, state, gate)
        except Exception as exc:  # our own code failed around the session: record it, alert, never leave 'started'
            with contextlib.suppress(Exception):
                shutil.rmtree(Path(self.settings.data_dir) / "agent" / run.run_id)   # never leave a config folder
            with contextlib.suppress(Exception):
                log.log("error", "runner", data={"where": "session setup or wrap-up", "error": type(exc).__name__})
            if state.prediction_id:
                # The call is stored: the day is decided, whatever failed afterwards (finding 2/18). Never 'failed',
                # which would start a retry session and a second call.
                text = (f"The call was stored; the wrap-up after it failed inside the system ({type(exc).__name__}). "
                        "The daily message was still sent.")
                self._alert(log, "agent-internal", text)
                with contextlib.suppress(Exception):
                    self._daily_message(log, state.cutoff, state, gate)
                return _Attempt(self._finish(run, "decided", text))
            text = f"The daily run failed inside the system ({type(exc).__name__}); no call was made."
            self._alert(log, "agent-internal", text)
            return _Attempt(self._finish(run, "failed", text))

    def _settle_cutoff(self, as_of: str) -> None:
        """Sleep until the clock is past the cutoff second (plus 50 ms). Only a clock with sub-second time
        (precise_now(): the system clock) can race the writer; a test clock never does."""
        precise = getattr(self.clock, "precise_now", None)
        if precise is None:
            return
        wait = (parse_utc(as_of) + timedelta(seconds=1) - precise()).total_seconds() + 0.05
        if wait > 0:
            self.sleep(min(wait, 2.0))

    def _session(self, run: Run, kind: str, attempt: int, log: Any, state: RunState, gate: DataGate) -> _Attempt:
        s, parts = self.settings, self.parts
        goal = (Path(s.agent_home) / "GOAL.md").read_text(encoding="utf-8")
        article_text = self._article_text()
        brief = parts.build_stage1(state, self.store, registries=self.registries, calendar=self.calendar,
                                   rules=self.rules, clock=self.clock, goal_text=goal, article_text=article_text)
        parts.store_pack(brief, s)
        log.log("context", "runner", data={"stage": 1, "pack_hash": brief.pack_hash,
                                           "token_estimate": brief.token_estimate, "news": len(brief.news),
                                           "news_failed": gate.news_failed},
                payload_ref=f"packs/{brief.pack_hash.split(':')[-1]}")

        config_dir = Path(s.data_dir) / "agent" / run.run_id
        (config_dir / "tmp").mkdir(parents=True, exist_ok=False)
        os.chmod(config_dir, 0o700)
        from goldpaper.agent.gateway import Gateway, allowed_tool_ids

        spec = SessionSpec(run_id=run.run_id, prompt=brief.text, agent_home=Path(s.agent_home), model=str(s.model),
                           allowed_tools=allowed_tool_ids(), max_turns=self.rules.max_turns,
                           timeout_seconds=self.rules.session_timeout_seconds,
                           env=agent_env(s, self.environ, config_dir=config_dir), config_dir=config_dir,
                           blocked_tool_limit=self.rules.blocked_tool_limit,
                           transcript_path=config_dir / "goldpaper-transcript.jsonl", cli_path=s.claude_cli_path)
        prov = dict(parts.provenance(session_id=None, model=str(s.model), claude_code_version=PINNED_CLI_VERSION,
                                     policy_hash=policy_hash(spec), release_tag=RELEASE_TAG))
        readers = parts.readers(state=state, store=self.store, writer=self.writer, registries=self.registries,
                                calendar=self.calendar, clock=self.clock, rules=self.rules, article_text=article_text)
        tools = parts.write_tools(state=state, store=self.store, writer=self.writer, registries=self.registries,
                                  calendar=self.calendar, rules=self.rules, settings=s, clock=self.clock,
                                  provenance=prov, runlog=log)

        def reveal(st: RunState) -> Brief:
            b2 = parts.build_stage2(st, self.store, calendar=self.calendar, rules=self.rules, clock=self.clock)
            parts.store_pack(b2, s)
            return b2

        gateway = Gateway(state=state, readers=readers, write_tools=tools, runlog=log,
                          tool_specs=parts.tool_specs(self.registries), reveal=reveal)
        seen: dict[str, Any] = {}

        def on_init(init: Mapping[str, Any]) -> list[Problem]:
            problems = startup_check(init, spec, expected_cli_version=PINNED_CLI_VERSION)
            seen.update(session_id=init.get("session_id"), model=init.get("model"),
                        version=init.get("claude_code_version"))
            extra_skills = sorted(set(map(str, init.get("skills") or ())) - set(spec.skills))
            log.log("session_start", "runner", data={
                "session_id": init.get("session_id"), "claude_code_version": init.get("claude_code_version"),
                "tools": sorted(map(str, init.get("tools") or ())), "permission_mode": init.get("permissionMode"),
                "api_key_source": init.get("apiKeySource"), "extra_skills": extra_skills,
                "startup_ok": not problems, "problems": [p.contract() for p in problems]})
            if not problems:  # provenance is read at write time: fill in what the runtime reports
                prov.update(parts.provenance(session_id=init.get("session_id"), model=str(init.get("model")),
                                             claude_code_version=str(init.get("claude_code_version")),
                                             policy_hash=policy_hash(spec), release_tag=RELEASE_TAG))
            seen["problems"] = problems
            return problems

        def on_message(kind_: str, summary: Mapping[str, Any]) -> None:
            log.log("message", "predictor" if kind_ == "assistant" else "system", data={"kind": kind_, **summary})

        spec = replace(spec, on_init=on_init, on_message=on_message, on_rate_limit=self.governor.record_rate_limit)
        self.last_gateway, self.last_spec = gateway, spec
        self.governor.record_start(run.run_id)
        result = self._run_backend(spec, gateway)
        self.last_result = result
        verdict = self.governor.record_result(result)
        log.log("session_end", "runner", data={
            "ok": result.ok, "error_class": result.error_class, "num_turns": result.num_turns,
            "blocked_tool_attempts": state.blocked_tools, "gateway_failures": gateway.failures, "verdict": verdict,
            "usage": dict(result.usage or {}), "total_cost_usd_estimate": result.total_cost_usd})

        run = replace(run, session_id=result.session_id or seen.get("session_id"),
                      model=result.model or seen.get("model"),
                      claude_code_version=result.claude_code_version or seen.get("version"))
        status, reason, nxt, wait = self._outcome(state, tools, gateway, result, verdict)
        if not self._can_continue(nxt, wait, attempt, session_used=True):
            if nxt is not None:
                reason += " No retry is possible today (two sessions a day, before 21:00 PKT)."
            nxt, wait = None, None
        self._archive(run, log, spec, brief, gateway, result)
        with contextlib.suppress(Exception):
            shutil.rmtree(config_dir)
        cutoff = state.cutoff
        if status == "decided":
            self._daily_message(log, cutoff, state, gate)
        elif status == "aborted" or (status == "no_decision_agent" and result.error_class == "guardrail"):
            self._alert(log, f"agent-{result.error_class or status}", reason)
            if status == "no_decision_agent":
                self._no_decision_message(log, cutoff, reason, [])
        elif nxt is None:
            self._no_decision_message(log, cutoff, reason, [])
            if status == "failed":
                self._alert(log, "agent-failed", reason)
        return _Attempt(self._finish(run, status, reason), nxt, wait, session_used=True)

    def _article_text(self) -> Any:
        """The stored-article loader the brief and the news reader use for excerpts (knowledge.reports); None if it
        can't be made (the brief then shows titles only)."""
        try:
            from goldpaper.knowledge.reports import article_text_loader
            return article_text_loader(Path(self.settings.articles_dir))
        except Exception:
            return None

    def _run_backend(self, spec: SessionSpec, gateway: Any) -> SessionResult:
        async def go() -> SessionResult:
            return await asyncio.wait_for(self.backend.run_session(spec, gateway.dispatch, gateway),
                                          timeout=spec.timeout_seconds)
        try:
            return asyncio.run(go())
        except (asyncio.TimeoutError, TimeoutError):
            return SessionResult(session_id=None, ok=False, error_class="timeout",
                                 blocked_tool_attempts=gateway.state.blocked_tools,
                                 transcript_path=str(spec.transcript_file()) if spec.transcript_file() else None)
        except Exception as exc:
            with contextlib.suppress(Exception):
                gateway.runlog.log("error", "runner", data={"error": type(exc).__name__, "where": "session"})
            return SessionResult(session_id=None, ok=False, error_class="crash",
                                 blocked_tool_attempts=gateway.state.blocked_tools,
                                 transcript_path=str(spec.transcript_file()) if spec.transcript_file() else None)

    def _outcome(self, state: RunState, tools: Any, gateway: Any, result: SessionResult,
                 verdict: str) -> tuple[str, str, str | None, datetime | None]:
        """(status, plain reason, next step, wait until) after a session."""
        ec = result.error_class
        if state.prediction_id:
            return "decided", "The call was made and stored.", None, None
        if ec == "guardrail":
            return ("no_decision_agent", f"No decision today (agent): the session was ended after "
                    f"{state.blocked_tools} blocked tool attempts.", None, None)
        if ec == "startup_check" or verdict == "stop_all":
            stop = getattr(self.governor, "stop_all_in_force", lambda: None)() or {}
            return "aborted", stop.get("reason") or f"Claude stopped with a {ec} error; runs are stopped.", None, None
        if verdict == "wait_reset":
            if result.resets_at:
                wait = parse_utc(result.resets_at)
                return ("no_decision_budget", f"Claude usage limit reached; it resets at {fmt_pkt(wait)}.",
                        "wait", wait)
            wait = self.clock.now() + timedelta(minutes=OVERLOAD_BACKOFF_MINUTES)
            return "failed", "Claude was overloaded; the run tries again shortly.", "wait", wait
        exhausted = [t for t in ("write_opinion", "write_prediction") if _resends_left(tools, t) == 0]
        if exhausted:
            return ("no_decision_agent", "No decision today (agent): the writes were refused after two resends "
                    f"({', '.join(exhausted)}).", None, None)
        if verdict == "retry":
            return "failed", f"The Claude session ended without a call ({ec}).", "retry", None
        if gateway.failures:
            return "failed", "The session hit an internal tool failure and made no call.", "retry", None
        return "no_decision_agent", "No decision today (agent): the session ended without a call.", None, None

    def _finish(self, run: Run, status: str, reason: str) -> Run:
        done = replace(run, status=status, reason=reason[:1000],  # type: ignore[arg-type]
                       finished_at=to_utc_str(self.clock.now()))
        self.writer.append_run(done)
        return done

    # ------------------------------------------------------------------ archive

    def _archive(self, run: Run, log: Any, spec: SessionSpec, brief: Brief, gateway: Any,
                 result: SessionResult) -> None:
        """settings.runs_dir/<run_id>/ (kept forever): packs, transcript and tool calls with quoted news cut to ids
        and hashes, run events, receipts, the session result, and a manifest of file hashes."""
        folder = Path(self.settings.runs_dir) / run.run_id
        try:
            folder.mkdir(parents=True, exist_ok=False)
            opener, closer = (_context.quote_markers(brief.quote_nonce) if getattr(brief, "quote_nonce", None)
                              else (self.parts.quote_open, self.parts.quote_close))
            cut = NewsCutter(brief, gateway.quoted_news(), opener, closer)
            files: dict[str, bytes] = {
                "pack-stage1.txt": cut.text(brief.text).encode("utf-8"),
                "calls.jsonl": _jsonl(cut.obj(c) for c in gateway.calls),
                "receipts.jsonl": _jsonl(gateway.receipts),
                "session.json": json.dumps(to_dict(result), indent=2, default=str).encode("utf-8"),
                "run.json": json.dumps(to_dict(run), indent=2, default=str).encode("utf-8"),
                "policy.json": json.dumps(policy_document(spec), indent=2, default=str).encode("utf-8"),
            }
            if gateway.stage2_text is not None:
                files["pack-stage2.txt"] = cut.text(gateway.stage2_text).encode("utf-8")
            raw = spec.transcript_file()
            if raw is not None and raw.is_file():
                lines = []
                for line in raw.read_text(encoding="utf-8").splitlines():
                    with contextlib.suppress(ValueError):
                        lines.append(cut.obj(json.loads(line)))
                files["transcript.jsonl"] = _jsonl(lines)
            with contextlib.suppress(Exception):
                files["events.jsonl"] = _jsonl(to_dict(e) for e in self.store.run_events(run.run_id))
            manifest = {name: bytes_hash(data) for name, data in sorted(files.items())}
            files["manifest.json"] = json.dumps(manifest, indent=2).encode("utf-8")
            for name, data in files.items():
                (folder / name).write_bytes(data)
            log.log("archive", "runner", data={"folder": f"runs/{run.run_id}", "manifest_hash":
                                               bytes_hash(files["manifest.json"]), "files": sorted(files)})
        except Exception as exc:
            with contextlib.suppress(Exception):
                log.log("error", "runner", data={"where": "archive", "error": type(exc).__name__})

    # ------------------------------------------------------------------ messages

    def _scoreboard(self, cutoff: Cutoff) -> list[str]:
        try:
            return list(self.parts.scoreboard_lines(self.store, cutoff, self.rules))
        except Exception:
            return ["Scoreboard: not available today."]

    def _send(self, log: Any, make: Callable[[], Any]) -> None:
        try:
            msg = make()
            res = self.notifier.send(msg)
            log.log("message", "notifier", data={"kind": getattr(msg, "kind", None), "msg_id": getattr(msg, "msg_id",
                                                 None), "ok": getattr(res, "ok", None),
                                                 "queued": getattr(res, "queued", None)})
        except Exception as exc:
            with contextlib.suppress(Exception):
                log.log("error", "notifier", data={"error": type(exc).__name__})

    def _daily_message(self, log: Any, cutoff: Cutoff, state: RunState, gate: DataGate) -> None:
        c = self.parts.compose

        def make() -> Any:
            rec = self.store.record(state.prediction_id)
            try:
                resolved = list(self.parts.resolved(self.store, cutoff))
            except Exception:
                resolved = []
            return c.daily_message(prediction=dict(rec.body) if rec else {"prediction_id": state.prediction_id},
                                   prices=list(gate.quotes), resolved=resolved,
                                   scoreboard_lines=self._scoreboard(cutoff), clock=self.clock)
        self._send(log, make)

    def _no_decision_message(self, log: Any, cutoff: Cutoff, reason: str, failed: list[str]) -> None:
        c = self.parts.compose
        self._send(log, lambda: c.no_decision_message(reason=reason, failed_data=failed,
                                                      scoreboard_lines=self._scoreboard(cutoff), clock=self.clock))

    def _alert(self, log: Any, key: str, text: str) -> None:
        c = self.parts.compose
        self._send(log, lambda: c.alert_message(key=key, text=text, cleared=False, clock=self.clock))


class _ResumedLog:
    """The run log of an earlier run, continued after its last stored event (used when a later start closes a run
    its own runner could not finish). Falls back to a fresh RunLog when the events can't be read."""

    def __init__(self, runlog: Callable[..., Any], run_id: str, writer: Any, clock: Clock, store: Any):
        self._log = runlog(run_id=run_id, writer=writer, clock=clock)
        with contextlib.suppress(Exception):
            events = store.run_events(run_id)
            if events and hasattr(self._log, "seq"):
                self._log.seq = max(e.seq for e in events)

    def log(self, *args: Any, **kwargs: Any) -> Any:
        with contextlib.suppress(Exception):
            return self._log.log(*args, **kwargs)
        return None


def _resends_left(tools: Any, tool: str) -> int | None:
    try:
        return int(tools.resends_left(tool))
    except Exception:
        return None


def _jsonl(items: Any) -> bytes:
    return "".join(json.dumps(i, ensure_ascii=False, default=str) + "\n" for i in items).encode("utf-8")


class NewsCutter:
    """Cuts quoted news out of archived text (PHASE1 Logs: "quoted news cut to id and fingerprint"; Q6: article text
    is never in run archives): each quote block of the brief becomes '[news <item_id> <fingerprint>]', and any other
    verbatim copy of a quoted title or excerpt (in the transcript, in tool answers) becomes its marker too."""

    def __init__(self, brief: Brief, quoted: Mapping[str, str], quote_open: str, quote_close: str):
        self.lines = list(brief.news)
        self.block = re.compile(re.escape(quote_open) + r".*?" + re.escape(quote_close), re.S)
        pairs: dict[str, str] = dict(quoted)
        for n in self.lines:
            marker = f"[news {n.item_id} {n.fingerprint}]"
            for s in (n.title, n.excerpt):
                if s and len(s) >= 12:
                    pairs[s] = marker
        # longest first, so a title inside a longer excerpt is not cut twice
        self.pairs = sorted(pairs.items(), key=lambda kv: -len(kv[0]))

    def _block_marker(self, m: re.Match) -> str:
        block = m.group(0)
        for n in self.lines:
            if (n.title and n.title in block) or (n.excerpt and n.excerpt in block):
                return f"[news {n.item_id} {n.fingerprint}]"
        return "[quoted news cut]"

    def text(self, s: str) -> str:
        s = self.block.sub(self._block_marker, s)
        for needle, marker in self.pairs:
            if needle in s:
                s = s.replace(needle, marker)
        return s

    def obj(self, o: Any) -> Any:
        if isinstance(o, str):
            return self.text(o)
        if isinstance(o, Mapping):
            return {k: self.obj(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [self.obj(v) for v in o]
        return o
