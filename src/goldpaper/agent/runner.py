"""The session runner: one locked-down Claude session per trading day (PHASE1 flow 6–12, Session runner, Guardrails).
Owner: 'agent'. preflight refuses API keys and other providers, bare mode, root, a missing token or model, a writable
agent home and SDK or CLI version drift; build_options gives the SDK exactly the gold tools and the 5 skills, a
deny-by-default hook, project settings only and never resume; the startup check compares what the session reports.
Tests never run the live agent: DailyRunner takes a ModelBackend, and tests pass agent.fake_model.FakeModel.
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
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.agent.gateway import Gateway, allowed_tool_ids
from goldpaper.config import (AGENT_TOKEN_ENV, RULES, SECRET_ENV, Settings, forbidden_agent_env,
                              is_forbidden_agent_env, read_secret, rules_hash)
from goldpaper.contracts import Registries, bytes_hash, content_hash
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter, alert_state
from goldpaper.ids import new_id
from goldpaper.knowledge import context
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import predictor_tools
from goldpaper.learning.scoreboard import compute
from goldpaper.output import compose
from goldpaper.records.runlog import RunLog
from goldpaper.records.snapshot import provenance
from goldpaper.records.write_tools import WriteTools, calls_on
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, karachi_date, parse_utc, pkt_at, to_utc_str
from goldpaper.types import Brief, Cutoff, DataGate, Problem, Run, RunState, SessionResult, to_dict

SKILL_NAMES = ("read-prices", "sort-news", "form-view", "write-call", "self-check")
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
"""Every built-in of the pinned CLI, removed outright; the hook denies anything else that might appear later."""
BUILTIN_TOOLS = ("Skill",)
PERMISSION_MODE = "dontAsk"
SETTING_SOURCES = ("project",)
PINNED_SDK_VERSION = "0.2.176"
PINNED_CLI_VERSION = "2.1.316"
FLAG_SETTINGS = {   # passed as --settings, the highest user-controlled layer (keys checked in CLI 2.1.316)
    "autoMemoryEnabled": False,
    "disableSkillShellExecution": True,
    "permissions": {"defaultMode": PERMISSION_MODE, "disableBypassPermissionsMode": "disable"},
}
EXTRA_ARGS: dict[str, str | None] = {"no-session-persistence": None}
"""Nothing is written to disk for a later --resume (the runner keeps its own transcript)."""
CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"
PASS_THROUGH_ENV = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
                    "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS")
BARE_MODE_ENV = "CLAUDE_CODE_SIMPLE"
TOOL_SEARCH_ENV, TOOL_SEARCH_OFF = "ENABLE_TOOL_SEARCH", "false"
"""The pinned CLI defers MCP tools behind ToolSearch unless this is false; ToolSearch is removed, so it must be off."""
OVERLOAD_BACKOFF_MINUTES = 15
MAX_ATTEMPT_LOOPS = 6
"""A safety stop for the run loop (at most 2 sessions a day; waits for a usage reset use none)."""

# Runner refusal codes: they describe the runtime and appear in run events and alerts, never in a contract record.
P_ENV_FORBIDDEN, P_BARE_MODE, P_TOKEN_MISSING = "AGENT_ENV_FORBIDDEN", "AGENT_BARE_MODE", "AGENT_TOKEN_MISSING"
P_TOKEN_IS_API_KEY, P_MODEL_MISSING, P_ROOT = "AGENT_TOKEN_IS_API_KEY", "AGENT_MODEL_MISSING", "AGENT_RUNS_AS_ROOT"
P_HOME_MISSING, P_HOME_WRITABLE, P_VERSION = "AGENT_HOME_MISSING", "AGENT_HOME_WRITABLE", "AGENT_VERSION_MISMATCH"
P_CLI_MISSING, P_STARTUP = "AGENT_CLI_MISSING", "STARTUP_MISMATCH"
RUNNER_PROBLEM_CODES = (P_ENV_FORBIDDEN, P_BARE_MODE, P_TOKEN_MISSING, P_TOKEN_IS_API_KEY, P_MODEL_MISSING, P_ROOT,
                        P_HOME_MISSING, P_HOME_WRITABLE, P_VERSION, P_CLI_MISSING, P_STARTUP)

ToolDispatch = Callable[[str, Mapping[str, Any]], dict]


def _p(code: str, message: str, field: str | None = None) -> Problem:
    return Problem(code=code, message=message, field=field, source="runner", level="error")


@dataclass(frozen=True, slots=True)
class SessionSpec:
    """Everything one session needs, whatever the backend. on_init: the CLI's first init event → problems (empty =
    verified); on_message: (kind, summary) for the run log; on_rate_limit: each RateLimitInfo for the governor."""
    run_id: str
    prompt: str
    agent_home: Path
    model: str
    allowed_tools: tuple[str, ...]
    disallowed_tools: tuple[str, ...] = DISALLOWED_TOOLS
    skills: tuple[str, ...] = SKILL_NAMES
    max_turns: int = 30
    timeout_seconds: int = 1200
    env: Mapping[str, str] = field(default_factory=dict)
    config_dir: Path | None = None    # a fresh CLAUDE_CONFIG_DIR, wiped after the run is archived
    blocked_tool_limit: int = RULES.blocked_tool_limit
    cli_path: Path | None = None
    on_init: Callable[[Mapping[str, Any]], list[Problem]] | None = None
    on_message: Callable[[str, Mapping[str, Any]], None] | None = None
    on_rate_limit: Callable[[Any], None] | None = None

    def transcript_file(self) -> Path | None:
        return self.config_dir / "goldpaper-transcript.jsonl" if self.config_dir is not None else None


class ModelBackend(Protocol):
    async def run_session(self, spec: SessionSpec, dispatch: ToolDispatch, gateway: Gateway) -> SessionResult:
        """Run one session to the end. Never resumes or continues a session."""
        ...


# ------------------------------------------------------------------ refusal rules

def preflight(settings: Settings, environ: Mapping[str, str], *, euid: int | None = None) -> list[Problem]:
    """Every reason not to start a session, in plain English (never a secret's value); empty = may start."""
    out = [_p(P_ENV_FORBIDDEN, f"{name} is set in the agent's environment. The agent runs only on your Max plan login "
              f"(CLAUDE_CODE_OAUTH_TOKEN), never on an API key or another provider: remove {name} from the claude "
              "service.", name) for name in forbidden_agent_env(environ)]
    if environ.get(BARE_MODE_ENV):
        out.append(_p(P_BARE_MODE, f"{BARE_MODE_ENV} is set, which switches Claude Code to bare mode; bare mode "
                                   "ignores your login token. Remove it from the claude service.", BARE_MODE_ENV))
    token = read_secret("claude_oauth_token", environ)
    if not token:
        out.append(_p(P_TOKEN_MISSING, "The Claude login token is missing. Create it with `claude setup-token` on "
                                       "your own device and store it on the VPS as the claude_oauth_token credential.",
                      AGENT_TOKEN_ENV))
    elif token.startswith("sk-ant-" + "api"):
        out.append(_p(P_TOKEN_IS_API_KEY, "The stored Claude login token looks like an API key. Use the token from "
                                          "`claude setup-token` (your Max plan login) instead.", AGENT_TOKEN_ENV))
    if not settings.model:
        out.append(_p(P_MODEL_MISSING, "No model is configured. Set [agent] model in the admin config on the VPS "
                                       "(or GOLDPAPER_MODEL); the model name is never kept in the repo.", "model"))
    uid = os.geteuid() if euid is None else euid
    if uid == 0:
        out.append(_p(P_ROOT, "The runner is running as root. Run it as the 'claude' service user.", "euid"))
    return out + _agent_home_problems(settings, uid) + _version_problems(settings)


def _agent_home_problems(settings: Settings, uid: int) -> list[Problem]:
    home = Path(settings.agent_home)
    needed = ["CLAUDE.md", "GOAL.md"] + [f".claude/skills/{n}/SKILL.md" for n in SKILL_NAMES]
    missing = [n for n in needed if not (home / n).is_file()]
    if not home.is_dir() or missing:
        return [_p(P_HOME_MISSING, f"The agent home {home} is incomplete; missing: "
                                   f"{', '.join(missing) or 'the folder'}.", "agent_home")]
    if settings.mode != "live":
        return []  # development checkouts are writable; the read-only rule is for the VPS
    writable = [str(p.relative_to(home)) or "." for p in [home, *sorted(home.rglob("*"))]
                if (st := p.lstat()).st_uid == uid or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                or stat.S_ISLNK(st.st_mode)]
    return [_p(P_HOME_WRITABLE, "The agent home must be admin-owned and read-only for the claude user; these are owned "
               f"by it, group/world-writable or symlinks: {', '.join(writable[:8])}.", "agent_home")] if writable \
        else []


def _version_problems(settings: Settings) -> list[Problem]:
    from importlib.metadata import version

    from claude_agent_sdk._cli_version import __cli_version__ as cli
    out = []
    if (sdk := version("claude-agent-sdk")) != PINNED_SDK_VERSION:
        out.append(_p(P_VERSION, f"The Claude Agent SDK is {sdk}, but the pinned version is {PINNED_SDK_VERSION}.",
                      "claude-agent-sdk"))
    if settings.claude_cli_path is None and cli != PINNED_CLI_VERSION:
        out.append(_p(P_VERSION, f"The bundled Claude Code is {cli}, but the pinned version is {PINNED_CLI_VERSION}.",
                      "claude_code_version"))
    p = settings.claude_cli_path
    if p is not None and not (Path(p).is_file() and os.access(p, os.X_OK)):
        out.append(_p(P_CLI_MISSING, f"The pinned Claude Code binary {p} is missing or not executable.", "claude_cli"))
    return out


def agent_env(settings: Settings, environ: Mapping[str, str], *, config_dir: Path) -> dict[str, str]:
    """The CLI child's environment. The SDK merges the parent's environment into the child, so besides preflight's
    refusal every forbidden or secret name the parent holds is set to '' here (options.env wins). Also: the login
    token, a fresh config folder as HOME, a minimal PATH, auto-memory, CLAUDE.md-as-memory, '@file' mentions, bundled
    skills, telemetry and tool search off, and the parent's proxy settings."""
    token = read_secret("claude_oauth_token", environ)
    if not token:
        raise ValueError("the Claude login token is missing (preflight refuses this first)")
    cfg = Path(config_dir)
    env = {AGENT_TOKEN_ENV: token, "CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(cfg), "TMPDIR": str(cfg / "tmp"),
           "PATH": CHILD_PATH, "LANG": "C.UTF-8", "CLAUDE_CODE_MAX_RETRIES": "2", TOOL_SEARCH_ENV: TOOL_SEARCH_OFF}
    env |= dict.fromkeys(("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
                          "CLAUDE_CODE_DISABLE_FILE_MENTIONS", "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS",
                          "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",
                          "CLAUDE_CODE_DISABLE_CRON", "DISABLE_AUTOUPDATER", "DISABLE_TELEMETRY",
                          "DISABLE_ERROR_REPORTING"), "1")
    env |= {k: environ[k] for k in PASS_THROUGH_ENV if environ.get(k)}
    env |= {k: "" for k in environ if (k in SECRET_ENV.values() and k != AGENT_TOKEN_ENV) or k.startswith("GOLDPAPER_")
            or k == "CREDENTIALS_DIRECTORY" or is_forbidden_agent_env(k)}
    return env


# ------------------------------------------------------------------ the guardrail hook

def tool_allowed(tool_name: str, tool_input: Mapping[str, Any], allowed: Sequence[str],
                 skills: Sequence[str] = SKILL_NAMES) -> tuple[bool, str]:
    """(allowed, why not): a gold tool on the list, or 'Skill' naming a listed skill; everything else is denied."""
    if tool_name == "Skill":
        name = next((v.strip().lstrip("/") for k in ("skill", "name", "command")
                     if isinstance(v := tool_input.get(k), str) and v.strip()), None)
        return (True, "") if name in skills else (False, f"Only these skills are available: {', '.join(skills)}.")
    if tool_name in allowed:
        return True, ""
    return False, (f"{tool_name[:80]} is not one of your tools. Use only the gold tools and your skills; shell, files, "
                   "web and every other tool are off for this research run.")


def make_pretool_hook(allowed: Sequence[str], on_block: Callable[[str], int], *, skills: Sequence[str] = SKILL_NAMES,
                      limit: int = RULES.blocked_tool_limit) -> Callable[..., Awaitable[dict]]:
    """An async PreToolUse hook: an allowed tool gets {} (no decision: it never grants, the permission rules still
    apply); anything else a deny and on_block(name), which returns the run's total of blocked attempts; at `limit` the
    output also carries continue_=False, which ends the session."""
    allowed_t, skills_t = tuple(allowed), tuple(skills)

    async def deny_by_default(input_data: Mapping[str, Any], tool_use_id: str | None, ctx: Any) -> dict:
        name = str(input_data.get("tool_name") or "")
        ok, why = tool_allowed(name, input_data.get("tool_input") or {}, allowed_t, skills_t)
        if ok:
            return {}
        total = on_block(name)
        out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                      "permissionDecisionReason": why}}
        if total >= limit:
            out |= {"continue_": False, "stopReason": f"Session ended by the guardrail: {total} blocked tool "
                                                      "attempts in this run."}
        return out
    return deny_by_default


def unlisted_tool_uses(message: Any, spec: SessionSpec) -> list[str]:
    """Tools an AssistantMessage tried that the session does not offer at all. The CLI answers those 'No such tool'
    before any hook runs, so the backend counts them ('Skill' is left to the hook)."""
    return [str(b.name) for b in getattr(message, "content", None) or ()
            if type(b).__name__ == "ToolUseBlock" and b.name != "Skill" and b.name not in spec.allowed_tools]


# ------------------------------------------------------------------ SDK options and the startup check

def policy_document(spec: SessionSpec) -> dict:
    """What the agent may do, as data; its hash goes into every decision's provenance."""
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


def build_options(spec: SessionSpec, *, mcp_server: Any, pretool_hook: Callable[..., Awaitable[dict]]) -> Any:
    """The ClaudeAgentOptions: CLAUDE.md is the system prompt; tools=['Skill'] and the gold tools only; never resume;
    verbatim prompts (an '@/path' or '/command' inside quoted news does nothing)."""
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    return ClaudeAgentOptions(
        tools=list(BUILTIN_TOOLS), allowed_tools=[t for t in spec.allowed_tools if t != "Skill"],
        disallowed_tools=list(spec.disallowed_tools), permission_mode=PERMISSION_MODE,
        setting_sources=list(SETTING_SOURCES), skills=list(spec.skills),
        system_prompt={"type": "file", "path": str(Path(spec.agent_home) / "CLAUDE.md")},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pretool_hook])]}, mcp_servers={"gold": mcp_server},
        strict_mcp_config=True, max_turns=spec.max_turns, cwd=str(spec.agent_home), env=dict(spec.env),
        model=spec.model, cli_path=str(spec.cli_path) if spec.cli_path else None, continue_conversation=False,
        resume=None, verbatim_prompts=True, settings=json.dumps(FLAG_SETTINGS, sort_keys=True),
        extra_args=dict(EXTRA_ARGS))


def startup_check(init: Mapping[str, Any], spec: SessionSpec, *, expected_cli_version: str | None) -> list[Problem]:
    """The init event against the spec: tool search, version, model, tools, permission mode, MCP servers, an API key,
    the working folder, plugins, listed skills. Any mismatch ends the run and stops all runs until you clear it."""
    out = []
    if spec.env and spec.env.get(TOOL_SEARCH_ENV) != TOOL_SEARCH_OFF:
        out.append(_p(P_STARTUP, f"Tool search is not switched off ({TOOL_SEARCH_ENV}={TOOL_SEARCH_OFF} is missing), "
                                 "so the gold tools could be hidden behind a tool the agent cannot use.",
                      TOOL_SEARCH_ENV))
    if expected_cli_version and (v := init.get("claude_code_version")) != expected_cli_version:
        out.append(_p(P_STARTUP, f"Claude Code reports version {v}, but {expected_cli_version} is pinned.",
                      "claude_code_version"))
    if init.get("model") != spec.model:
        out.append(_p(P_STARTUP, f"The session runs model {init.get('model')!r}, not the configured one.", "model"))
    tools, expected = set(init.get("tools") or ()), set(spec.allowed_tools)
    if extra := sorted(tools - expected):
        out.append(_p(P_STARTUP, f"The session offers tools that are not on the list: {', '.join(extra)}.", "tools"))
    if missing := sorted(expected - tools):
        out.append(_p(P_STARTUP, f"These tools are missing from the session: {', '.join(missing)}.", "tools"))
    if init.get("permissionMode") != PERMISSION_MODE:
        out.append(_p(P_STARTUP, f"Permission mode is {init.get('permissionMode')!r}, not {PERMISSION_MODE!r}.",
                      "permissionMode"))
    servers = {s.get("name"): s.get("status") for s in init.get("mcp_servers") or ()}
    if servers.get("gold") != "connected":
        out.append(_p(P_STARTUP, f"The gold tool server is not connected (status {servers.get('gold')!r}).",
                      "mcp_servers"))
    if others := sorted(str(n) for n in servers if n != "gold"):
        out.append(_p(P_STARTUP, f"Other tool servers are loaded: {', '.join(others)}.", "mcp_servers"))
    if init.get("apiKeySource", "none") != "none":
        out.append(_p(P_STARTUP, f"An API key is in use ({init.get('apiKeySource')}); the agent must run on your Max "
                                 "plan login only.", "apiKeySource"))
    if init.get("cwd") and Path(init["cwd"]).resolve() != Path(spec.agent_home).resolve():
        out.append(_p(P_STARTUP, "The session is not working in the agent home folder.", "cwd"))
    if init.get("plugins"):
        out.append(_p(P_STARTUP, "Plugins are loaded; the agent runs without plugins.", "plugins"))
    if init.get("skills") is not None and (lost := sorted(set(spec.skills) - {str(s).split(":")[-1]
                                                                               for s in init["skills"]})):
        out.append(_p(P_STARTUP, f"These skills did not load: {', '.join(lost)}.", "skills"))
    return out


# ------------------------------------------------------------------ error classes

def classify_assistant_error(error: str | None, api_error_status: int | None = None) -> str | None:
    """AssistantMessage.error → our error class."""
    if not error:
        return None
    return {"authentication_failed": "auth", "billing_error": "billing", "rate_limit": "rate_limit",
            "server_error": "overloaded"}.get(error) or (
        "model_not_found" if error == "invalid_request" and api_error_status == 404 else "unknown")


_STATUS_CLASSES = {429: "rate_limit", 500: "overloaded", 502: "overloaded", 503: "overloaded", 504: "overloaded",
                   529: "overloaded", 401: "auth", 403: "auth", 402: "billing", 404: "model_not_found"}
_TEXT_CLASSES = (
    ("rate_limit", re.compile(r"rate.?limit|usage limit|limit reached|too many requests", re.I)),
    ("overloaded", re.compile(r"overloaded|temporarily unavailable", re.I)),
    ("model_not_found", re.compile(r"model.{0,40}(not.?found|does not exist|not available)", re.I)),
    ("auth", re.compile(r"authenticat|oauth|unauthori[sz]ed|log ?in|invalid (api )?key|token (has )?expired", re.I)),
    ("billing", re.compile(r"billing|credit balance|payment|subscription", re.I)),
)


def classify_result(*, subtype: str | None, is_error: bool, api_error_status: int | None = None,
                    errors: Sequence[str] = (), text: str | None = None,
                    terminal_reason: str | None = None) -> str | None:
    """A ResultMessage (or ResultError) → None when the session ended normally, else the error class."""
    if not is_error and subtype in (None, "success"):
        return None
    if subtype == "error_max_turns" or terminal_reason == "max_turns":
        return "max_turns"
    if api_error_status in _STATUS_CLASSES:
        return _STATUS_CLASSES[api_error_status]
    blob = " ".join([*errors, text or ""])
    return next((cls for cls, rx in _TEXT_CLASSES if rx.search(blob)),
                "crash" if subtype == "error_during_execution" else "unknown")


# ------------------------------------------------------------------ transcripts

class Transcript:
    """The raw session transcript, one JSON line per message, archived with quoted news cut to ids and hashes."""

    def __init__(self, path: Path | None):
        self.path, self.n = path, 0
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, kind: str, message: Any) -> None:
        self.n += 1
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.n, "kind": kind, "message": _jsonable(message)}, ensure_ascii=False,
                                    default=str) + "\n")


def _jsonable(obj: Any) -> Any:
    return {"type": type(obj).__name__, **asdict(obj)} if is_dataclass(obj) and not isinstance(obj, type) else obj


def message_summary(message: Any) -> tuple[str, dict]:
    """(kind, small summary) of an SDK message for a 'message' run event; the full text stays in the transcript."""
    name, blocks = type(message).__name__, getattr(message, "content", None)
    blocks = blocks if isinstance(blocks, list) else []
    if name == "AssistantMessage":
        return "assistant", {"tools": [b.name for b in blocks if type(b).__name__ == "ToolUseBlock"],
                             "text_chars": sum(len(b.text) for b in blocks if type(b).__name__ == "TextBlock"),
                             "error": message.error}
    if name == "UserMessage":
        results = [b for b in blocks if type(b).__name__ == "ToolResultBlock"]
        return "user", {"tool_results": len(results), "errors": sum(bool(b.is_error) for b in results)}
    if name == "ResultMessage":
        return "result", {"subtype": message.subtype, "is_error": message.is_error, "num_turns": message.num_turns,
                          "terminal_reason": message.terminal_reason}
    if name == "RateLimitEvent":
        info = message.rate_limit_info
        return "rate_limit", {"status": info.status, "type": info.rate_limit_type, "utilization": info.utilization}
    return ("system", {"subtype": message.subtype}) if name == "SystemMessage" else ("other", {"type": name})


# ------------------------------------------------------------------ the real backend

class _SdkSession:
    """One SDK session's bookkeeping: one handler per message type, each returning True to stop the stream."""

    def __init__(self, spec: SessionSpec, gateway: Gateway, expected_cli_version: str | None):
        self.spec, self.gateway, self.expected = spec, gateway, expected_cli_version
        self.verified, self.ok = asyncio.Event(), False
        self.r: dict[str, Any] = {"session_id": None, "error": None, "num_turns": 0, "usage": {}, "model_usage": {},
                                  "cost": None, "model": None, "version": None, "tools": (), "resets_at": None,
                                  "result_seen": False, "init_seen": False}

    def fail(self, cls: str | None) -> None:
        self.r["error"] = self.r["error"] or cls or "unknown"

    def on_init(self, init: Mapping[str, Any]) -> bool:
        """The CLI sends init at the start of each turn: the first goes to the runner (spec.on_init: the startup
        check, the session_start event, provenance); any later one is checked again here."""
        first = not self.r["init_seen"]
        self.r.update(init_seen=True, session_id=init.get("session_id"), model=init.get("model"),
                      version=init.get("claude_code_version"), tools=tuple(init.get("tools") or ()))
        problems = (self.spec.on_init(init) if first and self.spec.on_init else
                    startup_check(init, self.spec, expected_cli_version=self.expected))
        self.ok = not problems
        self.verified.set()
        if problems:
            self.fail("startup_check")
        return bool(problems)

    def on_rate_limit(self, info: Any) -> bool:
        """A rejected window, or paid extra usage about to be used, stops the session now."""
        if self.spec.on_rate_limit:
            self.spec.on_rate_limit(info)
        if info.resets_at:
            self.r["resets_at"] = to_utc_str(datetime.fromtimestamp(int(info.resets_at), tz=timezone.utc))
        if info.status == "rejected" or (info.rate_limit_type == "overage" and info.status != "rejected"):
            self.fail("rate_limit")
            return True
        return False

    def on_assistant(self, msg: Any) -> bool:
        if msg.error:
            self.fail(classify_assistant_error(msg.error))
        for name in unlisted_tool_uses(msg, self.spec):
            self.gateway.record_block(name, "not a tool of this session (answered 'No such tool')")
        return False

    def on_result(self, msg: Any) -> bool:
        self.r.update(result_seen=True, session_id=msg.session_id or self.r["session_id"], num_turns=msg.num_turns,
                      usage=dict(msg.usage or {}), model_usage=dict(msg.model_usage or {}), cost=msg.total_cost_usd)
        if cls := classify_result(subtype=msg.subtype, is_error=msg.is_error, api_error_status=msg.api_error_status,
                                  errors=msg.errors or (), text=msg.result if msg.is_error else None,
                                  terminal_reason=msg.terminal_reason):
            self.fail(cls)
        return False

    def result(self, transcript: Transcript) -> SessionResult:
        r, blocked = self.r, self.gateway.state.blocked_tools
        error = ("guardrail" if blocked >= self.spec.blocked_tool_limit else r["error"] or
                 ("startup_check" if not r["init_seen"] else "crash" if not r["result_seen"] else None))
        return SessionResult(session_id=r["session_id"], ok=error is None, error_class=error,
                             num_turns=r["num_turns"], usage=r["usage"], model_usage=r["model_usage"],
                             total_cost_usd=r["cost"], model=r["model"], claude_code_version=r["version"],
                             tools_seen=r["tools"], blocked_tool_attempts=blocked,
                             transcript_path=str(transcript.path) if transcript.path else None,
                             resets_at=r["resets_at"])


class SdkBackend:
    """The real backend over claude_agent_sdk.query. query_fn: tests inject a scripted stand-in (same keyword
    arguments, an async iterator of SDK messages)."""

    def __init__(self, *, query_fn: Callable[..., Any] | None = None,
                 expected_cli_version: str | None = PINNED_CLI_VERSION, init_wait_seconds: float = 60.0):
        self.query_fn, self.expected_cli_version, self.init_wait_seconds = query_fn, expected_cli_version, \
            init_wait_seconds
        self.last_options: Any = None

    async def run_session(self, spec: SessionSpec, dispatch: ToolDispatch, gateway: Gateway) -> SessionResult:
        from claude_agent_sdk import (AssistantMessage, CLINotFoundError, ProcessError, RateLimitEvent, ResultError,
                                      ResultMessage, SystemMessage, query)

        s, transcript = _SdkSession(spec, gateway, self.expected_cli_version), Transcript(spec.transcript_file())
        inner = make_pretool_hook(spec.allowed_tools, gateway.record_block, skills=spec.skills,
                                  limit=spec.blocked_tool_limit)

        async def hook(input_data: Mapping[str, Any], tool_use_id: str | None, ctx: Any) -> dict:
            with contextlib.suppress(asyncio.TimeoutError):   # fail closed: no tool runs before the startup check
                await asyncio.wait_for(s.verified.wait(), self.init_wait_seconds)
            if not s.ok:
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                               "permissionDecisionReason": "The session failed its startup check."},
                        "continue_": False, "stopReason": "Startup check failed."}
            return await inner(input_data, tool_use_id, ctx)

        self.last_options = build_options(spec, mcp_server=gateway.sdk_server(), pretool_hook=hook)
        try:
            async with contextlib.aclosing((self.query_fn or query)(prompt=spec.prompt,
                                                                     options=self.last_options)) as stream:
                async for msg in stream:
                    transcript.add(type(msg).__name__, msg)
                    if spec.on_message:
                        spec.on_message(*message_summary(msg))
                    stop = (s.on_init(msg.data) if isinstance(msg, SystemMessage) and msg.subtype == "init" else
                            s.on_rate_limit(msg.rate_limit_info) if isinstance(msg, RateLimitEvent) else
                            s.on_assistant(msg) if isinstance(msg, AssistantMessage) else
                            s.on_result(msg) if isinstance(msg, ResultMessage) else False)
                    if stop or gateway.state.blocked_tools >= spec.blocked_tool_limit:
                        break
        except ResultError as e:
            s.fail(classify_result(subtype=e.subtype, is_error=True, api_error_status=e.api_error_status,
                                   errors=e.errors, text=e.result, terminal_reason=e.terminal_reason))
        except CLINotFoundError:
            s.fail("unknown")       # a missing CLI does not fix itself on retry
        except ProcessError as e:
            s.fail(classify_result(subtype="error_during_execution", is_error=True, errors=[str(e.stderr or "")]))
        except Exception:
            s.fail("crash")
        finally:
            s.verified.set()        # release a hook still waiting
        return s.result(transcript)


# ------------------------------------------------------------------ the daily runner

@dataclass
class _Attempt:
    """What one attempt left: next is 'retry' (a new session now) or 'wait' (until wait_until, then again)."""
    run: Run
    next: str | None = None
    wait_until: datetime | None = None
    session_used: bool = False


class DailyRunner:
    """The daily job, idempotent per Karachi date: a second start the same day is a retry only after a failed run
    with no stored call, before 21:00 PKT, within 2 sessions. sleep: tests advance a FrozenClock."""

    def __init__(self, *, settings: Settings, clock: Clock, backend: ModelBackend, environ: Mapping[str, str],
                 store: SqliteStoreReader, writer: StoreWriter, registries: Registries, calendar: MarketCalendar,
                 notifier: Any, governor: BudgetGovernor, sleep: Callable[[float], None] | None = None,
                 euid: int | None = None):
        self.settings, self.rules, self.clock, self.backend = settings, settings.rules, clock, backend
        self.environ, self.store, self.writer, self.registries = dict(environ), store, writer, registries
        self.calendar, self.notifier, self.governor = calendar, notifier, governor
        self.sleep, self.euid = sleep or time.sleep, euid
        self.last_gateway: Gateway | None = None    # the last attempt's gateway, spec and result (tests, the CLI)
        self.last_spec: SessionSpec | None = None
        self.last_result: SessionResult | None = None

    # ------------------------------------------------------------------ the day

    def run(self, *, kind: str = "daily") -> Run:
        """Holiday or Sunday → 'skipped_holiday'; at or past 21:00 PKT → 'missed'; else one attempt, a retry after a
        crash and a wait for a usage reset when both still fit before 21:00. Nothing is backdated."""
        if kind not in ("daily", "retry"):
            raise ValueError(f"run kind must be 'daily' or 'retry', not {kind!r}")
        now = self.clock.now()
        day, attempt = karachi_date(now), 1
        if today := self._runs_today(day):
            last = today[-1] if today[-1].status != "started" else self._recover_stuck(today[-1])
            if kind == "daily" or last.status != "failed" or last.attempt >= self.rules.sessions_per_day \
                    or now >= self._deadline(day) or calls_on(self.store, to_utc_str(now)):
                return last     # the day has its run; a stored call is never followed by a session (Q13)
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
            if out.next == "wait":
                self._wait_until(out.wait_until)
            if self.clock.now() >= self._deadline(day):
                return self._too_late(out.run)   # the reset came at or after 21:00 PKT: no session starts
            if out.session_used:
                kind, attempt = "retry", attempt + 1
            out = self._attempt(kind, attempt)
        return out.run

    def _log_of(self, run_id: str) -> RunLog:
        """The run log of a run, continued after its last stored event."""
        return RunLog(run_id=run_id, writer=self.writer, clock=self.clock,
                      start_seq=len(self.store.run_events(run_id)))

    def _recover_stuck(self, run: Run) -> Run:
        """A run left 'started' by a runner that died (out of memory, the service timeout, a reboot): 'decided' if its
        call was stored (the daily message goes out now), else 'failed' with an alert."""
        shutil.rmtree(Path(self.settings.data_dir) / "agent" / run.run_id, ignore_errors=True)
        log = self._log_of(run.run_id)
        if calls := [p for p in calls_on(self.store, run.as_of) if p.run.root_run_id == run.root_run_id]:
            state = RunState(cutoff=self._cutoff(run), prediction_id=calls[-1].record_id)
            self._daily_message(log, state, None)
            return self._finish(run, "decided", "The call was stored; the runner stopped before its wrap-up "
                                                "(process ended), so the daily message was sent late.")
        text = (f"The runner stopped without finishing the run started at {fmt_pkt(run.started_at or run.as_of)} "
                "(the process ended: out of memory, the service timeout or a restart); nothing was decided.")
        self._alert(log, "agent-crashed", text)
        return self._finish(run, "failed", text)

    def _too_late(self, run: Run) -> Run:
        reason = (f"{run.reason or ''} The wait ended at {fmt_pkt(self.clock.now())}, at or after "
                  f"{self.rules.rerun_until_pkt} PKT, so no session starts today.").strip()
        self._no_decision_message(self._log_of(run.run_id), self._cutoff(run), reason if reason.startswith(
            "No decision") else f"No decision today: {reason}", [])
        return self._finish(run, run.status, reason)

    def _deadline(self, day: Any) -> datetime:
        return pkt_at(day, self.rules.rerun_until_pkt)

    def _can_continue(self, nxt: str | None, wait: datetime | None, attempt: int, session_used: bool) -> bool:
        """Crash → one retry before 21:00; usage limit → wait for a reset before 21:00; at most 2 sessions a day."""
        deadline = self._deadline(karachi_date(self.clock.now()))
        if nxt is None or (session_used and attempt >= self.rules.sessions_per_day):
            return False
        return wait is not None and wait < deadline if nxt == "wait" else self.clock.now() < deadline

    def _wait_until(self, until: datetime) -> None:
        if (seconds := (until - self.clock.now()).total_seconds() + 30) > 0:   # a little after the reset
            self.sleep(seconds)

    def _runs_today(self, day: Any) -> list[Run]:
        runs = [r for r in self.store.runs(since=to_utc_str(pkt_at(day, "00:00")))
                if r.kind in ("daily", "retry") and karachi_date(r.scheduled_for) == day]
        return sorted(runs, key=lambda r: (r.attempt, r.started_at or r.scheduled_for))

    def _new_run(self, kind: str, attempt: int, now: datetime) -> Run:
        run_id = new_id("run", now)
        return Run(run_id=run_id, root_run_id=run_id, mode=self.settings.mode, kind=kind,  # type: ignore[arg-type]
                   scheduled_for=to_utc_str(pkt_at(karachi_date(now), self.rules.daily_run_time_pkt)),
                   as_of=to_utc_str(now), started_at=to_utc_str(now), status="started", attempt=attempt,
                   registry_stamp=self.registries.stamp())

    @staticmethod
    def _cutoff(run: Run) -> Cutoff:
        return Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode=run.mode, as_of=str(run.as_of))

    def _closed_run(self, kind: str, status: str, reason: str) -> Run:
        """A run that ends before any check (holiday, missed): one row, one event."""
        now = self.clock.now()
        run = replace(self._new_run(kind, 1, now), status=status, reason=reason, finished_at=to_utc_str(now))
        self.writer.append_run(run)
        RunLog(run_id=run.run_id, writer=self.writer, clock=self.clock).log(
            "trigger", "runner", data={"kind": kind, "status": status, "reason": reason})
        return run

    def _finish(self, run: Run, status: str, reason: str) -> Run:
        done = replace(run, status=status, reason=reason[:1000], finished_at=to_utc_str(self.clock.now()))
        self.writer.append_run(done)
        return done

    # ------------------------------------------------------------------ one attempt

    def _attempt(self, kind: str, attempt: int) -> _Attempt:
        run = self._new_run(kind, attempt, self.clock.now())
        self.writer.append_run(run)
        self._settle_cutoff(run.as_of)
        log = RunLog(run_id=run.run_id, writer=self.writer, clock=self.clock)
        log.log("trigger", "runner", data={"kind": kind, "attempt": attempt, "cutoff": run.as_of})
        state = RunState(cutoff=self._cutoff(run))
        checked = self._prechecks(run, kind, attempt, log, state)
        if isinstance(checked, _Attempt):
            return checked
        try:
            return self._session(run, attempt, log, state, checked)
        except Exception as exc:  # our own code failed around the session: record it, alert, never leave 'started'
            shutil.rmtree(Path(self.settings.data_dir) / "agent" / run.run_id, ignore_errors=True)
            log.log("error", "runner", data={"where": "session setup or wrap-up", "error": type(exc).__name__})
            if state.prediction_id:   # the call is stored: the day is decided, never 'failed' (no second call)
                text = (f"The call was stored; the wrap-up after it failed inside the system ({type(exc).__name__}). "
                        "The daily message was still sent.")
                self._alert(log, "agent-internal", text)
                self._daily_message(log, state, checked)
                return _Attempt(self._finish(run, "decided", text))
            text = f"The daily run failed inside the system ({type(exc).__name__}); no call was made."
            self._alert(log, "agent-internal", text)
            return _Attempt(self._finish(run, "failed", text))

    def _prechecks(self, run: Run, kind: str, attempt: int, log: RunLog, state: RunState) -> _Attempt | DataGate:
        """Preflight, the record chain, the data gate and the budget, in that order: an _Attempt that ends here, or the
        data gate's verdict for the session."""
        problems = preflight(self.settings, self.environ, euid=self.euid)
        log.log("precheck", "runner", data={"check": "preflight", "ok": not problems,
                                            "problems": [p.contract() for p in problems]})
        if problems:
            text = "The daily Claude run did not start: " + " ".join(p.message for p in problems)
            self._alert(log, "agent-preflight", text)
            return _Attempt(self._finish(run, "aborted", text))
        if (self.store.state("chain", "verify") or {}).get("ok") is False:
            log.log("precheck", "runner", data={"check": "chain", "ok": False})
            text = ("The record chain check failed, so new calls are paused until it is fixed (collectors and checks "
                    "keep running).")
            self._alert(log, "chain-paused", text)
            return _Attempt(self._finish(run, "aborted", text))
        gate = context.data_gate(state, self.store, calendar=self.calendar, rules=self.rules,
                                 registries=self.registries)
        log.log("precheck", "runner", data={"check": "data", "ok": gate.ok, "reasons": list(gate.reasons),
                                            "news_failed": gate.news_failed})
        if not gate.ok:
            reason = "No decision today (data): " + " ".join(gate.reasons)
            self._no_decision_message(log, state.cutoff, reason, list(gate.reasons))
            return _Attempt(self._finish(run, "no_decision_data", reason))
        budget = self.governor.allow("retry" if kind == "retry" else "daily")
        log.log("precheck", "runner", data={"check": "budget", "ok": budget.allowed, "reason": budget.reason,
                                            "sessions_today": budget.sessions_today,
                                            "weekly_utilization_pct": budget.weekly_utilization_pct,
                                            "wait_until": budget.wait_until})
        if budget.allowed:
            return gate
        if self.governor.stop_all_in_force():
            self._alert(log, "agent-stopped", budget.reason)
            return _Attempt(self._finish(run, "aborted", budget.reason))
        wait = parse_utc(budget.wait_until) if budget.wait_until else None
        if not self._can_continue("wait", wait, attempt, session_used=False):
            self._no_decision_message(log, state.cutoff, f"No decision today (usage budget): {budget.reason}", [])
            return _Attempt(self._finish(run, "no_decision_budget", budget.reason))
        return _Attempt(self._finish(run, "no_decision_budget", budget.reason), "wait", wait)

    def _settle_cutoff(self, as_of: str) -> None:
        """The gate is stored_at ≤ as_of in whole seconds: wait until the clock is past the cutoff second (+50 ms), so
        the next writer round trip (the trigger event) follows every row stamped by then. Only a clock with sub-second
        time (the system clock) can race the writer; a test clock never does."""
        if (precise := getattr(self.clock, "precise_now", None)) is None:
            return
        if (wait := (parse_utc(as_of) + timedelta(seconds=1) - precise()).total_seconds() + 0.05) > 0:
            self.sleep(min(wait, 2.0))

    def _reveal(self, state: RunState) -> Brief:
        brief = context.build_stage2(state, self.store, calendar=self.calendar, rules=self.rules, clock=self.clock)
        context.store_pack(brief, self.settings)
        return brief

    def _setup(self, run: Run, log: RunLog, state: RunState, gate: DataGate) -> tuple[Brief, SessionSpec, Gateway]:
        """Stage 1, the fresh config folder, the spec, the readers, write tools and gateway."""
        s = self.settings
        article_text = rp.article_text_loader(Path(s.articles_dir))
        brief = context.build_stage1(state, self.store, registries=self.registries, calendar=self.calendar,
                                     rules=self.rules, clock=self.clock, article_text=article_text,
                                     goal_text=(Path(s.agent_home) / "GOAL.md").read_text(encoding="utf-8"))
        context.store_pack(brief, s)
        log.log("context", "runner", data={"stage": 1, "pack_hash": brief.pack_hash, "news": len(brief.news),
                                           "token_estimate": brief.token_estimate, "news_failed": gate.news_failed},
                payload_ref=f"packs/{brief.pack_hash.split(':')[-1]}")
        config_dir = Path(s.data_dir) / "agent" / run.run_id
        (config_dir / "tmp").mkdir(parents=True, exist_ok=False)
        os.chmod(config_dir, 0o700)
        spec = SessionSpec(run_id=run.run_id, prompt=brief.text, agent_home=Path(s.agent_home), model=str(s.model),
                           allowed_tools=allowed_tool_ids(), max_turns=self.rules.max_turns,
                           timeout_seconds=self.rules.session_timeout_seconds, config_dir=config_dir,
                           env=agent_env(s, self.environ, config_dir=config_dir), cli_path=s.claude_cli_path,
                           blocked_tool_limit=self.rules.blocked_tool_limit)
        prov = provenance(session_id=None, model=str(s.model), claude_code_version=PINNED_CLI_VERSION,
                          policy_hash=policy_hash(spec), release_tag=RELEASE_TAG)
        common = {"state": state, "store": self.store, "writer": self.writer, "registries": self.registries,
                  "calendar": self.calendar, "clock": self.clock, "rules": self.rules}
        gateway = Gateway(state=state, readers=Readers(**common, article_text=article_text), runlog=log,
                          write_tools=WriteTools(**common, settings=s, provenance=prov, runlog=log),
                          tool_specs=predictor_tools(self.registries), reveal=self._reveal, rules=self.rules)

        def on_init(init: Mapping[str, Any]) -> list[Problem]:
            problems = startup_check(init, spec, expected_cli_version=PINNED_CLI_VERSION)
            log.log("session_start", "runner", data={
                "session_id": init.get("session_id"), "claude_code_version": init.get("claude_code_version"),
                "tools": sorted(map(str, init.get("tools") or ())), "permission_mode": init.get("permissionMode"),
                "api_key_source": init.get("apiKeySource"), "startup_ok": not problems,
                "extra_skills": sorted(set(map(str, init.get("skills") or ())) - set(spec.skills)),
                "problems": [p.contract() for p in problems]})
            if not problems:   # provenance is read at write time: fill in what the runtime reports
                prov.update(session_id=init.get("session_id"), model=str(init.get("model")),
                            claude_code_version=str(init.get("claude_code_version")))
            return problems

        spec = replace(spec, on_init=on_init, on_rate_limit=self.governor.record_rate_limit,
                       on_message=lambda k, summary: log.log("message", "predictor" if k == "assistant" else "system",
                                                             data={"kind": k, **summary}))
        return brief, spec, gateway

    def _session(self, run: Run, attempt: int, log: RunLog, state: RunState, gate: DataGate) -> _Attempt:
        brief, spec, gateway = self._setup(run, log, state, gate)
        self.last_gateway, self.last_spec = gateway, spec
        self.governor.record_start(run.run_id)
        result = self.last_result = self._run_backend(spec, gateway)
        verdict = self.governor.record_result(result)
        log.log("session_end", "runner", data={
            "ok": result.ok, "error_class": result.error_class, "num_turns": result.num_turns,
            "blocked_tool_attempts": state.blocked_tools, "gateway_failures": gateway.failures, "verdict": verdict,
            "usage": dict(result.usage), "total_cost_usd_estimate": result.total_cost_usd})
        run = replace(run, session_id=result.session_id, model=result.model,
                      claude_code_version=result.claude_code_version)
        status, reason, nxt, wait = self._outcome(state, gateway, result, verdict)
        if not self._can_continue(nxt, wait, attempt, session_used=True):
            reason += " No retry is possible today (two sessions a day, before 21:00 PKT)." if nxt else ""
            nxt, wait = None, None
        self._archive(run, log, spec, brief, gateway, result)
        shutil.rmtree(spec.config_dir, ignore_errors=True)
        if status == "decided":
            self._daily_message(log, state, gate)
        elif status == "aborted" or result.error_class == "guardrail":
            self._alert(log, f"agent-{result.error_class or status}", reason)
        if status != "decided" and status != "aborted" and nxt is None:
            self._no_decision_message(log, state.cutoff, reason, [])
            if status == "failed":
                self._alert(log, "agent-failed", reason)
        return _Attempt(self._finish(run, status, reason), nxt, wait, session_used=True)

    def _run_backend(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        async def go() -> SessionResult:
            return await asyncio.wait_for(self.backend.run_session(spec, gateway.dispatch, gateway),
                                          timeout=spec.timeout_seconds)
        try:
            return asyncio.run(go())
        except Exception as exc:   # TimeoutError, or the backend itself crashed
            if not (timeout := isinstance(exc, TimeoutError)):
                gateway.runlog.log("error", "runner", data={"error": type(exc).__name__, "where": "session"})
            return SessionResult(session_id=None, ok=False, error_class="timeout" if timeout else "crash",
                                 blocked_tool_attempts=gateway.state.blocked_tools,
                                 transcript_path=str(spec.transcript_file()))

    def _outcome(self, state: RunState, gateway: Gateway, result: SessionResult,
                 verdict: str) -> tuple[str, str, str | None, datetime | None]:
        """(status, plain reason, next step, wait until) after a session."""
        ec = result.error_class
        if state.prediction_id:
            return "decided", "The call was made and stored.", None, None
        if ec == "guardrail":
            return ("no_decision_agent", f"No decision today (agent): the session was ended after "
                    f"{state.blocked_tools} blocked tool attempts.", None, None)
        if ec == "startup_check" or verdict == "stop_all":
            stop = self.governor.stop_all_in_force() or {}
            return "aborted", stop.get("reason") or f"Claude stopped with a {ec} error; runs are stopped.", None, None
        if verdict == "wait_reset" and result.resets_at:
            wait = parse_utc(result.resets_at)
            return "no_decision_budget", f"Claude usage limit reached; it resets at {fmt_pkt(wait)}.", "wait", wait
        if verdict == "wait_reset":
            wait = self.clock.now() + timedelta(minutes=OVERLOAD_BACKOFF_MINUTES)
            return "failed", "Claude was overloaded; the run tries again shortly.", "wait", wait
        if exhausted := [t for t in ("write_opinion", "write_prediction") if gateway.resends_left(t) == 0]:
            return ("no_decision_agent", "No decision today (agent): the writes were refused after two resends "
                    f"({', '.join(exhausted)}).", None, None)
        if verdict == "retry":
            return "failed", f"The Claude session ended without a call ({ec}).", "retry", None
        if gateway.failures:
            return "failed", "The session hit an internal tool failure and made no call.", "retry", None
        return "no_decision_agent", "No decision today (agent): the session ended without a call.", None, None

    # ------------------------------------------------------------------ archive and messages

    def _archive(self, run: Run, log: RunLog, spec: SessionSpec, brief: Brief, gateway: Gateway,
                 result: SessionResult) -> None:
        """settings.runs_dir/<run_id>/, kept forever: packs, transcript and tool calls with quoted news cut to ids and
        fingerprints, run events, receipts, the session result, the policy and a manifest of file hashes. A failure
        is alerted: PHASE1 needs every run traceable."""
        folder = Path(self.settings.runs_dir) / run.run_id
        try:
            folder.mkdir(parents=True, exist_ok=False)
            cut = NewsCutter(brief, gateway.quoted_news(), *context.quote_markers(brief.quote_nonce))
            files: dict[str, bytes] = {
                "pack-stage1.txt": cut.text(brief.text).encode("utf-8"),
                "calls.jsonl": _jsonl(cut.obj(c) for c in gateway.calls),
                "receipts.jsonl": _jsonl(gateway.receipts),
                "session.json": json.dumps(to_dict(result), indent=2, default=str).encode("utf-8"),
                "run.json": json.dumps(to_dict(run), indent=2, default=str).encode("utf-8"),
                "policy.json": json.dumps(policy_document(spec), indent=2, default=str).encode("utf-8"),
                "events.jsonl": _jsonl(to_dict(e) for e in self.store.run_events(run.run_id)),
            }
            if gateway.stage2_text is not None:
                files["pack-stage2.txt"] = cut.text(gateway.stage2_text).encode("utf-8")
            if (raw := spec.transcript_file()) and raw.is_file():
                files["transcript.jsonl"] = _jsonl(cut.obj(json.loads(x)) for x in raw.read_text("utf-8").splitlines())
            files["manifest.json"] = json.dumps({n: bytes_hash(d) for n, d in sorted(files.items())},
                                                indent=2).encode("utf-8")
            for name, data in files.items():
                (folder / name).write_bytes(data)
            log.log("archive", "runner", data={"folder": f"runs/{run.run_id}", "files": sorted(files),
                                               "manifest_hash": bytes_hash(files["manifest.json"])})
        except Exception as exc:
            log.log("error", "runner", data={"where": "archive", "error": type(exc).__name__})
            self._alert(log, "archive-failed", f"Run {run.run_id} could not be archived ({type(exc).__name__}); its "
                                               "transcript is lost when the session folder is wiped.")

    def _send(self, log: RunLog, make: Callable[[], Any]) -> None:
        """Queue one message; a failure is logged and never breaks the run."""
        try:
            msg = make()
            res = self.notifier.send(msg)
            log.log("message", "notifier", data={"kind": msg.kind, "msg_id": msg.msg_id, "ok": res.ok,
                                                 "queued": res.queued})
        except Exception as exc:
            log.log("error", "notifier", data={"error": type(exc).__name__})

    def _scoreboard(self, cutoff: Cutoff) -> list[str]:
        try:
            return list(compute(self.store, cutoff, self.rules).lines)
        except Exception:   # a broken scoreboard never stops the daily message
            return ["Scoreboard: not available today."]

    def _daily_message(self, log: RunLog, state: RunState, gate: DataGate | None) -> None:
        """The call, the prices it used, the calls resolved since the last shown run, the scoreboard."""
        def make() -> Any:
            since = self.store.last_shown_cutoff(state.cutoff.as_of)
            resolved = [dict(o.body) | {"call": p.body["call"]} for p, o in rp.resolved_calls(self.store, state)
                        if since is None or o.stored_at > since]
            quotes = (gate or context.data_gate(state, self.store, calendar=self.calendar, rules=self.rules,
                                                registries=self.registries)).quotes
            return compose.daily_message(prediction=dict(self.store.record(state.prediction_id).body),
                                         prices=list(quotes), resolved=resolved,
                                         scoreboard_lines=self._scoreboard(state.cutoff), clock=self.clock)
        self._send(log, make)

    def _no_decision_message(self, log: RunLog, cutoff: Cutoff, reason: str, failed: list[str]) -> None:
        self._send(log, lambda: compose.no_decision_message(reason=reason, failed_data=failed, clock=self.clock,
                                                            scoreboard_lines=self._scoreboard(cutoff)))

    def _alert(self, log: RunLog, key: str, text: str) -> None:
        """Open the alert row (writer.alert_state, marked notified: the health relay leaves it to us) and queue the
        message at once."""
        now = to_utc_str(self.clock.now())
        try:
            if row := alert_state(self.store, key, text, is_open=True, at=now, notified_at=now):
                self.writer.append_state(*row)
        except Exception as exc:
            log.log("error", "runner", data={"where": "alert row", "error": type(exc).__name__})
        self._send(log, lambda: compose.alert_message(key=key, text=text, cleared=False, clock=self.clock))


def _jsonl(items: Any) -> bytes:
    return "".join(json.dumps(i, ensure_ascii=False, default=str) + "\n" for i in items).encode("utf-8")


class NewsCutter:
    """Cuts quoted news out of archived text (PHASE1 Logs; Q6): each fenced block of the brief becomes
    '[news <item_id> <fingerprint>]', and any other verbatim copy of a quoted title or excerpt becomes its marker."""

    def __init__(self, brief: Brief, quoted: Mapping[str, str], quote_open: str, quote_close: str):
        self.lines = list(brief.news)
        self.block = re.compile(re.escape(quote_open) + r".*?" + re.escape(quote_close), re.S)
        pairs = dict(quoted) | {s: f"[news {n.item_id} {n.fingerprint}]" for n in self.lines
                                for s in (n.title, n.excerpt) if s and len(s) >= 12}
        self.pairs = sorted(pairs.items(), key=lambda kv: -len(kv[0]))   # a title inside an excerpt is cut once

    def _block_marker(self, m: re.Match) -> str:
        n = next((n for n in self.lines if (n.title and n.title in m.group(0))
                  or (n.excerpt and n.excerpt in m.group(0))), None)
        return f"[news {n.item_id} {n.fingerprint}]" if n else "[quoted news cut]"

    def text(self, s: str) -> str:
        s = self.block.sub(self._block_marker, s)
        for needle, marker in self.pairs:
            s = s.replace(needle, marker)
        return s

    def obj(self, o: Any) -> Any:
        if isinstance(o, str):
            return self.text(o)
        if isinstance(o, Mapping):
            return {k: self.obj(v) for k, v in o.items()}
        return [self.obj(v) for v in o] if isinstance(o, (list, tuple)) else o
