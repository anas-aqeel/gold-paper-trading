"""The session runner: one locked-down Claude session per run slot. preflight refuses API keys and other providers,
bare mode, root, a missing token or model, a writable agent home and version drift; build_options gives the SDK only
the gold tools, web search and fetch, and the skills, adaptive thinking at the configured effort, a deny-by-default
hook, a hook that logs every web call, project settings, never resume."""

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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from goldpaper import RELEASE_TAG
from goldpaper.agent.budget import BudgetGovernor, _utc_from_unix
from goldpaper.agent.gateway import WEB_TOOLS, Gateway, allowed_tool_ids
from goldpaper.config import (AGENT_TOKEN_ENV, DEFAULT_EFFORT, RULES, SECRET_ENV, Settings, forbidden_agent_env,
                              is_forbidden_agent_env, read_secret, rules_hash)
from goldpaper.contracts import Registries, bytes_hash, content_hash
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter, prune_article_texts
from goldpaper.ids import new_id
from goldpaper.knowledge import context
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import predictor_tools
from goldpaper.decision import ledger
from goldpaper.output import compose
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools, decisions_on
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, karachi_date, parse_utc, slot_at, to_utc_str
from goldpaper.types import Brief, Cutoff, DataGate, NewsItem, Problem, Run, RunState, SessionResult, to_dict

NO_DECISION = {"no_decision_data": "data", "no_decision_budget": "usage budget", "no_decision_agent": "agent",
               "failed": "failed"}   # run status → the label in its email
SKILL_NAMES = ("research", "challenge-premises", "decide-trade")
DISALLOWED_TOOLS = (   # every built-in of the pinned CLI but Skill and the web tools; the hook denies anything else
    # Shell, files, notebooks (PHASE1 Guardrails)
    "Bash", "BashOutput", "KillShell", "KillBash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead",
    "Glob", "Grep", "LS", "LSP", "REPL", "JavaScript",
    # Sub-agents, tasks, plans, questions, scheduling, messaging and the other built-ins of CLI 2.1.316
    "Task", "Agent", "TaskOutput", "TaskStop", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "TodoWrite",
    "SlashCommand", "ExitPlanMode", "EnterPlanMode", "AskUserQuestion", "ToolSearch", "ListMcpResourcesTool",
    "ReadMcpResourceTool", "SendUserMessage", "SendMessage", "TeamCreate", "TeamDelete", "CronCreate", "CronDelete",
    "CronList", "ScheduleWakeup", "RemoteTrigger", "Monitor", "PushNotification", "EnterWorktree", "ExitWorktree",
    "Workflow", "Sleep", "Config", "StructuredOutput", "Artifact", "SendUserFile",
)
BUILTIN_TOOLS = ("Skill", *WEB_TOOLS)
PERMISSION_MODE = "dontAsk"
THINKING = {"type": "adaptive"}                              # ClaudeAgentOptions.thinking: --thinking adaptive
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")   # claude_agent_sdk.types.EffortLevel: --effort
SETTING_SOURCES = ("project",)
PINNED_SDK_VERSION = "0.2.176"
PINNED_CLI_VERSION = "2.1.316"
FLAG_SETTINGS = {   # passed as --settings, the highest user-controlled layer (keys checked in CLI 2.1.316)
    "autoMemoryEnabled": False,
    "disableSkillShellExecution": True,
    "permissions": {"defaultMode": PERMISSION_MODE, "disableBypassPermissionsMode": "disable"},
}
EXTRA_ARGS: dict[str, str | None] = {"no-session-persistence": None}   # nothing kept for a --resume
CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"
PASS_THROUGH_ENV = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
                    "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS")
BARE_MODE_ENV = "CLAUDE_CODE_SIMPLE"
TOOL_SEARCH_ENV, TOOL_SEARCH_OFF = "ENABLE_TOOL_SEARCH", "false"   # else MCP tools hide behind ToolSearch

# Runner refusal codes: they describe the runtime and appear in run events and alerts, never in a contract record.
P_ENV_FORBIDDEN, P_BARE_MODE, P_TOKEN_MISSING = "AGENT_ENV_FORBIDDEN", "AGENT_BARE_MODE", "AGENT_TOKEN_MISSING"
P_TOKEN_IS_API_KEY, P_MODEL_MISSING, P_ROOT = "AGENT_TOKEN_IS_API_KEY", "AGENT_MODEL_MISSING", "AGENT_RUNS_AS_ROOT"
P_HOME_MISSING, P_HOME_WRITABLE, P_VERSION = "AGENT_HOME_MISSING", "AGENT_HOME_WRITABLE", "AGENT_VERSION_MISMATCH"
P_STARTUP, P_EFFORT = "STARTUP_MISMATCH", "AGENT_EFFORT_INVALID"


def _p(code: str, message: str, field: str | None = None) -> Problem:
    return Problem(code=code, message=message, field=field, source="runner", level="error")


@dataclass(frozen=True, slots=True)
class SessionSpec:
    """Everything one session needs, whatever the backend; the callbacks feed the run log and the governor."""
    run_id: str
    prompt: str
    agent_home: Path
    model: str
    allowed_tools: tuple[str, ...]
    config_dir: Path                  # a fresh CLAUDE_CONFIG_DIR, wiped after the run is archived
    effort: str = DEFAULT_EFFORT
    max_turns: int = RULES.max_turns
    timeout_seconds: int = RULES.session_timeout_seconds
    env: Mapping[str, str] = field(default_factory=dict)
    blocked_tool_limit: int = RULES.blocked_tool_limit
    on_init: Callable[[Mapping[str, Any]], list[Problem]] | None = None
    on_message: Callable[[str, Mapping[str, Any]], None] | None = None
    on_rate_limit: Callable[[Any], None] | None = None

    def transcript_file(self) -> Path:
        return self.config_dir / "goldpaper-transcript.jsonl"


class ModelBackend(Protocol):
    async def run_session(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        """Run one session to the end; never resumes or continues one."""
        ...


def preflight(settings: Settings, environ: Mapping[str, str], *, euid: int | None = None) -> list[Problem]:
    """Every reason not to start a session, in plain English (never a secret's value)."""
    out = [_p(P_ENV_FORBIDDEN, f"{name} is set in the agent's environment. The agent runs only on your Max plan login "
              f"(CLAUDE_CODE_OAUTH_TOKEN), never on an API key or another provider: remove {name} from "
              "goldpaper-run@.service.", name) for name in forbidden_agent_env(environ)]
    if environ.get(BARE_MODE_ENV):
        out.append(_p(P_BARE_MODE, f"{BARE_MODE_ENV} is set, which switches Claude Code to bare mode; bare mode "
                                   "ignores your login token. Remove it from goldpaper-run@.service.", BARE_MODE_ENV))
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
    if settings.effort not in EFFORT_LEVELS:
        out.append(_p(P_EFFORT, f"The reasoning effort {settings.effort!r} is not one of {', '.join(EFFORT_LEVELS)}. "
                                "Fix [agent] effort in the admin config (or GOLDPAPER_EFFORT).", "effort"))
    uid = os.geteuid() if euid is None else euid
    if uid == 0:
        out.append(_p(P_ROOT, "The runner is running as root. Run it as the goldpaper-agent service user.", "euid"))
    return out + _agent_home_problems(settings, uid) + _version_problems()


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
                if (st := p.lstat()).st_uid == uid or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)]   # a symlink: 0777
    if not writable:
        return []
    return [_p(P_HOME_WRITABLE, "The agent home must be admin-owned and read-only for goldpaper-agent; these are owned "
               f"by it, group/world-writable or symlinks: {', '.join(writable[:8])}.", "agent_home")]


def _version_problems() -> list[Problem]:
    from importlib.metadata import version

    from claude_agent_sdk._cli_version import __cli_version__ as cli
    out = []
    if (sdk := version("claude-agent-sdk")) != PINNED_SDK_VERSION:
        out.append(_p(P_VERSION, f"The Claude Agent SDK is {sdk}, but the pinned version is {PINNED_SDK_VERSION}.",
                      "claude-agent-sdk"))
    if cli != PINNED_CLI_VERSION:
        out.append(_p(P_VERSION, f"The bundled Claude Code is {cli}, but the pinned version is {PINNED_CLI_VERSION}.",
                      "claude_code_version"))
    return out


def agent_env(environ: Mapping[str, str], *, config_dir: Path) -> dict[str, str]:
    """The CLI child's environment: the SDK merges the parent's into it, so every forbidden or secret name the parent
    holds is blanked here; a fresh config folder as HOME; memory, mentions, bundled skills, telemetry and tool search
    off."""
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


def tool_allowed(tool_name: str, tool_input: Mapping[str, Any], allowed: Sequence[str]) -> tuple[bool, str]:
    if tool_name == "Skill":
        name = next((v.strip().lstrip("/") for k in ("skill", "name", "command")
                     if isinstance(v := tool_input.get(k), str) and v.strip()), None)
        return (True, "") if name in SKILL_NAMES else (False, f"Only these skills are available: "
                                                               f"{', '.join(SKILL_NAMES)}.")
    if tool_name in allowed:
        return True, ""
    return False, (f"{tool_name[:80]} is not one of your tools. Use only the gold tools, WebSearch, WebFetch and your "
                   "skills; shell, files and every other tool are off for this research run.")


def _deny(why: str, stop: str | None = None) -> dict:
    out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": why}}
    if stop:
        out |= {"continue_": False, "stopReason": stop}
    return out


def make_pretool_hook(spec: SessionSpec, on_block: Callable[[str], int]) -> Callable[..., Awaitable[dict]]:
    """Deny-by-default PreToolUse hook: {} for an allowed tool (it never grants); else a deny and on_block(name), and
    at the spec's blocked-tool limit continue_=False ends the session."""

    async def deny_by_default(input_data: Mapping[str, Any], tool_use_id: str | None, ctx: Any) -> dict:
        name = str(input_data.get("tool_name") or "")
        ok, why = tool_allowed(name, input_data.get("tool_input") or {}, spec.allowed_tools)
        if ok:
            return {}
        total = on_block(name)
        return _deny(why, f"Session ended by the guardrail: {total} blocked tool attempts in this run."
                     if total >= spec.blocked_tool_limit else None)
    return deny_by_default


def make_posttool_hook(log_web: Callable[..., None]) -> Callable[..., Awaitable[dict]]:
    """PostToolUse and PostToolUseFailure for WebSearch and WebFetch: log_web(tool, input, response, error)."""

    async def log(input_data: Mapping[str, Any], tool_use_id: str | None, ctx: Any) -> dict:
        failed = input_data.get("hook_event_name") == "PostToolUseFailure"
        log_web(str(input_data.get("tool_name")), input_data.get("tool_input") or {}, input_data.get("tool_response"),
                str(input_data.get("error") or "failed") if failed else None)
        return {}
    return log


def policy_document(spec: SessionSpec) -> dict:
    return {"tools": list(BUILTIN_TOOLS), "allowed_tools": sorted(spec.allowed_tools),
            "disallowed_tools": sorted(DISALLOWED_TOOLS), "permission_mode": PERMISSION_MODE,
            "setting_sources": list(SETTING_SOURCES), "skills": list(SKILL_NAMES), "max_turns": spec.max_turns,
            "timeout_seconds": spec.timeout_seconds, "blocked_tool_limit": spec.blocked_tool_limit,
            "system_prompt": "file:CLAUDE.md", "strict_mcp_config": True, "verbatim_prompts": True,
            "thinking": THINKING, "effort": spec.effort,
            "flag_settings": FLAG_SETTINGS, "extra_args": EXTRA_ARGS, "env_keys": sorted(spec.env),
            "tool_search": spec.env.get(TOOL_SEARCH_ENV),
            "hooks": ["PreToolUse deny-by-default", "PostToolUse and PostToolUseFailure log WebSearch|WebFetch"],
            "rules_hash": rules_hash()}


def build_options(spec: SessionSpec, *, mcp_server: Any, pretool_hook: Callable[..., Awaitable[dict]],
                  posttool_hook: Callable[..., Awaitable[dict]]) -> Any:
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    web = [HookMatcher(matcher="|".join(WEB_TOOLS), hooks=[posttool_hook])]
    return ClaudeAgentOptions(
        tools=list(BUILTIN_TOOLS), allowed_tools=[t for t in spec.allowed_tools if t != "Skill"],
        disallowed_tools=list(DISALLOWED_TOOLS), permission_mode=PERMISSION_MODE,
        setting_sources=list(SETTING_SOURCES), skills=list(SKILL_NAMES),
        system_prompt={"type": "file", "path": str(Path(spec.agent_home) / "CLAUDE.md")},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pretool_hook])], "PostToolUse": web,
               "PostToolUseFailure": web}, mcp_servers={"gold": mcp_server},
        strict_mcp_config=True, max_turns=spec.max_turns, cwd=str(spec.agent_home), env=dict(spec.env),
        model=spec.model, thinking=dict(THINKING), effort=spec.effort, continue_conversation=False, resume=None,
        verbatim_prompts=True,
        settings=json.dumps(FLAG_SETTINGS, sort_keys=True), extra_args=dict(EXTRA_ARGS))


def startup_check(init: Mapping[str, Any], spec: SessionSpec) -> list[Problem]:
    """The init event against the spec; any mismatch ends the run and stops all runs until cleared."""
    out = []
    if (v := init.get("claude_code_version")) != PINNED_CLI_VERSION:
        out.append(_p(P_STARTUP, f"Claude Code reports version {v}, but {PINNED_CLI_VERSION} is pinned.",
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
    if init.get("skills") is not None and (lost := sorted(set(SKILL_NAMES) - {str(s).split(":")[-1]
                                                                               for s in init["skills"]})):
        out.append(_p(P_STARTUP, f"These skills did not load: {', '.join(lost)}.", "skills"))
    return out


_ASSISTANT_ERRORS = {"authentication_failed": "auth", "oauth_org_not_allowed": "auth", "billing_error": "billing",
                     "account_on_hold": "billing", "rate_limit": "rate_limit", "server_error": "overloaded",
                     "overloaded": "overloaded", "model_not_found": "model_not_found", "max_output_tokens": "max_turns"}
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
    """A ResultMessage → None when the session ended normally, else the error class."""
    if not is_error and subtype in (None, "success"):
        return None
    if subtype == "error_max_turns" or terminal_reason == "max_turns":
        return "max_turns"
    if api_error_status in _STATUS_CLASSES:
        return _STATUS_CLASSES[api_error_status]
    blob = " ".join([*errors, text or ""])
    return next((cls for cls, rx in _TEXT_CLASSES if rx.search(blob)),
                "crash" if subtype == "error_during_execution" else "unknown")


class Transcript:

    def __init__(self, path: Path):
        self.path, self.n = path, 0
        path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, kind: str, message: Any) -> None:
        self.n += 1
        if is_dataclass(message):
            message = {"type": type(message).__name__, **asdict(message)}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": self.n, "kind": kind, "message": message}, ensure_ascii=False, default=str)
                     + "\n")


def message_summary(message: Any) -> tuple[str, dict]:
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


class _SdkSession:

    def __init__(self, spec: SessionSpec, gateway: Gateway):
        self.spec, self.gateway = spec, gateway
        self.verified, self.ok = asyncio.Event(), False
        self.r: dict[str, Any] = {"session_id": None, "error": None, "num_turns": 0, "usage": {}, "model_usage": {},
                                  "cost": None, "model": None, "version": None, "tools": (), "resets_at": None,
                                  "result_seen": False, "init_seen": False}

    def fail(self, cls: str | None) -> None:
        self.r["error"] = self.r["error"] or cls or "unknown"

    def on_init(self, init: Mapping[str, Any]) -> bool:
        """The first init goes to spec.on_init; a later one (each turn) is checked again here."""
        first = not self.r["init_seen"]
        self.r.update(init_seen=True, session_id=init.get("session_id"), model=init.get("model"),
                      version=init.get("claude_code_version"), tools=tuple(init.get("tools") or ()))
        problems = self.spec.on_init(init) if first and self.spec.on_init else startup_check(init, self.spec)
        self.ok = not problems
        self.verified.set()
        if problems:
            self.fail("startup_check")
        return bool(problems)

    def check_effort(self, hook_input: Mapping[str, Any]) -> None:
        """The CLI reports the effort in effect on each tool call (after any downgrade for the model); any effort but
        the pinned one fails the startup check."""
        if (level := (hook_input.get("effort") or {}).get("level")) not in (None, self.spec.effort):
            self.ok = False
            self.fail("startup_check")
            self.gateway.runlog.log("error", "runner", data={"where": "effort", "reported": level,
                                                             "pinned": self.spec.effort})

    def on_rate_limit(self, info: Any) -> bool:
        """A rejected window, or extra usage about to be used, stops the session."""
        if self.spec.on_rate_limit:
            self.spec.on_rate_limit(info)
        if info.status == "rejected" or info.rate_limit_type == "overage":
            self.r["resets_at"] = _utc_from_unix(info.resets_at or info.overage_resets_at)
            self.fail("rate_limit")
            return True
        return False

    def on_assistant(self, msg: Any) -> None:
        if msg.error:
            self.fail(_ASSISTANT_ERRORS.get(msg.error, "unknown"))
        for b in msg.content:   # a tool the session does not offer: the CLI answers it before any hook
            if type(b).__name__ == "ToolUseBlock" and b.name != "Skill" and b.name not in self.spec.allowed_tools:
                self.gateway.record_block(b.name, "not a tool of this session (answered 'No such tool')")

    def on_result(self, msg: Any) -> None:
        self.r.update(result_seen=True, session_id=msg.session_id or self.r["session_id"], num_turns=msg.num_turns,
                      usage=dict(msg.usage or {}), model_usage=dict(msg.model_usage or {}), cost=msg.total_cost_usd)
        if cls := classify_result(subtype=msg.subtype, is_error=msg.is_error, api_error_status=msg.api_error_status,
                                  errors=msg.errors or (), text=msg.result if msg.is_error else None,
                                  terminal_reason=msg.terminal_reason):
            self.fail(cls)

    def result(self, transcript: Transcript) -> SessionResult:
        r, blocked = self.r, self.gateway.state.blocked_tools
        error = ("guardrail" if blocked >= self.spec.blocked_tool_limit else r["error"] or
                 ("startup_check" if not r["init_seen"] else "crash" if not r["result_seen"] else None))
        return SessionResult(session_id=r["session_id"], ok=error is None, error_class=error,
                             num_turns=r["num_turns"], usage=r["usage"], model_usage=r["model_usage"],
                             total_cost_usd=r["cost"], model=r["model"], claude_code_version=r["version"],
                             tools_seen=r["tools"], blocked_tool_attempts=blocked,
                             transcript_path=str(transcript.path), resets_at=r["resets_at"])


class SdkBackend:
    """The real backend over claude_agent_sdk.query; tests inject query_fn."""

    def __init__(self, *, query_fn: Callable[..., Any] | None = None, init_wait_seconds: float = 60.0):
        self.query_fn, self.init_wait_seconds = query_fn, init_wait_seconds

    async def run_session(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        from claude_agent_sdk import (AssistantMessage, CLINotFoundError, ProcessError, RateLimitEvent, ResultError,
                                      ResultMessage, SystemMessage, query)

        s, transcript = _SdkSession(spec, gateway), Transcript(spec.transcript_file())
        inner = make_pretool_hook(spec, gateway.record_block)

        async def hook(input_data: Mapping[str, Any], tool_use_id: str | None, ctx: Any) -> dict:
            with contextlib.suppress(asyncio.TimeoutError):   # fail closed: no tool runs before the startup check
                await asyncio.wait_for(s.verified.wait(), self.init_wait_seconds)
            s.check_effort(input_data)
            if not s.ok:
                return _deny("The session failed its startup check.", "Startup check failed.")
            return await inner(input_data, tool_use_id, ctx)

        options = build_options(spec, mcp_server=gateway.sdk_server(), pretool_hook=hook,
                                posttool_hook=make_posttool_hook(gateway.log_web))
        try:
            async with contextlib.aclosing((self.query_fn or query)(prompt=spec.prompt, options=options)) as stream:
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


class DailyRunner:
    """One run per slot (Mon–Sat 12:00 and 18:00 PKT): collect (the unit before it), then decide. A failed first
    attempt is retried once when the unit restarts it (30 min later); nothing waits and nothing is backdated."""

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

    def run(self) -> Run:
        """Runs left 'started' are closed first; a slot with a run returns it, unless its attempt 1 failed with no
        decision (then attempt 2 runs); a holiday is skipped."""
        slot = slot_at(self.clock.now(), self.rules.run_slots_pkt)
        runs = [r if r.status != "started" else self._recover_stuck(r) for r in self._recent_runs(slot)]
        attempt = 1
        if mine := [r for r in runs if r.scheduled_for == slot]:
            last = mine[-1]
            if last.status != "failed" or last.attempt > 1 or decisions_on(self.store, slot, self.rules.run_slots_pkt):
                return last     # a stored decision is never followed by a session (Q13)
            attempt = 2
        if not self.calendar.is_session(karachi_date(slot)):
            return self._closed_run(slot, "skipped_holiday", f"{karachi_date(slot):%a %d %b %Y} is not a run day "
                                                             "(Sunday or a listed holiday).")
        return self._attempt(slot, attempt)

    def _config_dir(self, run_id: str) -> Path:
        return Path(self.settings.data_dir) / "agent" / run_id

    def _log_of(self, run_id: str) -> RunLog:
        return RunLog(run_id=run_id, writer=self.writer, clock=self.clock, start_seq=len(self.store.run_events(run_id)))

    def _recover_stuck(self, run: Run) -> Run:
        shutil.rmtree(self._config_dir(run.run_id), ignore_errors=True)
        log = self._log_of(run.run_id)
        if done := [d for d in decisions_on(self.store, run.scheduled_for, self.rules.run_slots_pkt)
                    if d.run.root_run_id == run.root_run_id]:
            state = RunState(cutoff=self._cutoff(run), decision_id=done[-1].record_id)
            self._run_message(log, state, None)
            return self._finish(run, "decided", "The decision was stored; the runner stopped before its wrap-up "
                                                "(process ended), so the message was sent late.")
        text = (f"The runner stopped without finishing the run started at {fmt_pkt(run.started_at or run.as_of)} "
                "(the process ended: out of memory, the service timeout or a restart); nothing was decided.")
        self._alert(log, "agent-crashed", text)
        if run.attempt > 1:   # no retry is left: the slot's email says why
            self._no_decision_message(log, RunState(cutoff=self._cutoff(run)), "failed", text, [])
        return self._finish(run, "failed", text)

    def _recent_runs(self, slot: str) -> list[Run]:
        runs = [r for r in self.store.runs(since=to_utc_str(parse_utc(slot) - timedelta(days=3))) if r.kind == "daily"]
        return sorted(runs, key=lambda r: (r.scheduled_for, r.attempt, r.started_at or r.scheduled_for))

    def _new_run(self, slot: str, attempt: int, now: datetime) -> Run:
        run_id = new_id("run", now)
        return Run(run_id=run_id, root_run_id=run_id, mode=self.settings.mode, kind="daily", scheduled_for=slot,
                   as_of=to_utc_str(now), started_at=to_utc_str(now), status="started", attempt=attempt,
                   registry_stamp=self.registries.stamp())

    @staticmethod
    def _cutoff(run: Run) -> Cutoff:
        return Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode=run.mode, as_of=str(run.as_of),
                      slot=run.scheduled_for)

    def _closed_run(self, slot: str, status: str, reason: str) -> Run:
        now = self.clock.now()
        run = replace(self._new_run(slot, 1, now), status=status, reason=reason, finished_at=to_utc_str(now))
        self.writer.append_run(run)
        RunLog(run_id=run.run_id, writer=self.writer, clock=self.clock).log(
            "trigger", "runner", data={"slot": slot, "status": status, "reason": reason})
        return run

    def _finish(self, run: Run, status: str, reason: str) -> Run:
        done = replace(run, status=status, reason=reason[:1000], finished_at=to_utc_str(self.clock.now()))
        self.writer.append_run(done)
        return done

    def _attempt(self, slot: str, attempt: int) -> Run:
        run = self._new_run(slot, attempt, self.clock.now())
        self.writer.append_run(run)
        self._settle_cutoff(run.as_of)
        log = RunLog(run_id=run.run_id, writer=self.writer, clock=self.clock)
        log.log("trigger", "runner", data={"slot": slot, "attempt": attempt, "cutoff": run.as_of})
        state, checked = RunState(cutoff=self._cutoff(run)), None
        try:
            checked = self._prechecks(run, log, state)
            return checked if isinstance(checked, Run) else self._session(run, attempt, log, state, checked)
        except Exception as exc:  # our own code failed around the session: record it, alert, never leave 'started'
            shutil.rmtree(self._config_dir(run.run_id), ignore_errors=True)
            log.log("error", "runner", data={"where": "prechecks, session setup or wrap-up",
                                             "error": type(exc).__name__})
            if state.decision_id:   # stored: the run is decided, never 'failed' (no second decision)
                text = (f"The decision was stored; the wrap-up after it failed inside the system "
                        f"({type(exc).__name__}). The message was still sent.")
                self._alert(log, "agent-internal", text)
                self._run_message(log, state, checked)
                return self._finish(run, "decided", text)
            text = f"The run failed inside the system ({type(exc).__name__}); no decision was made."
            self._alert(log, "agent-internal", text)
            return self._finish(run, "failed", text)

    def _prechecks(self, run: Run, log: RunLog, state: RunState) -> Run | DataGate:
        problems = preflight(self.settings, self.environ, euid=self.euid)
        log.log("precheck", "runner", data={"check": "preflight", "ok": not problems,
                                            "problems": [p.contract() for p in problems]})
        if problems:
            text = "The Claude run did not start: " + " ".join(p.message for p in problems)
            self._alert(log, "agent-preflight", text)
            return self._finish(run, "aborted", text)
        if (self.store.state("chain", "verify") or {}).get("ok") is False:
            log.log("precheck", "runner", data={"check": "chain", "ok": False})
            text = ("The record chain check failed, so new decisions are paused until it is fixed (collectors and "
                    "checks keep running).")
            self._alert(log, "chain-paused", text)
            return self._finish(run, "aborted", text)
        gate = context.data_gate(state, self.store, rules=self.rules, registries=self.registries)
        log.log("precheck", "runner", data={"check": "data", "ok": gate.ok, "reasons": list(gate.reasons),
                                            "news_failed": gate.news_failed})
        if not gate.ok:
            self._no_decision_message(log, state, "no_decision_data", "The data below failed its checks, so no "
                                                                      "session was started.", list(gate.reasons))
            return self._finish(run, "no_decision_data", " ".join(gate.reasons))
        budget = self.governor.allow()
        log.log("precheck", "runner", data={"check": "budget", "ok": budget.allowed, "reason": budget.reason,
                                            "sessions_today": budget.sessions_today,
                                            "weekly_utilization_pct": budget.weekly_utilization_pct})
        if budget.allowed:
            return gate
        if self.governor.stop_all_in_force():
            self._alert(log, "agent-stopped", budget.reason)
            return self._finish(run, "aborted", budget.reason)
        self._no_decision_message(log, state, "no_decision_budget", budget.reason, [])
        return self._finish(run, "no_decision_budget", budget.reason)

    def _settle_cutoff(self, as_of: str) -> None:
        # stored_at ≤ as_of is whole seconds: wait past the cutoff second so every row stamped by then is visible
        if (precise := getattr(self.clock, "precise_now", None)) is None:
            return
        if (wait := (parse_utc(as_of) + timedelta(seconds=1) - precise()).total_seconds() + 0.05) > 0:
            self.sleep(min(wait, 2.0))

    def _setup(self, run: Run, log: RunLog, state: RunState, gate: DataGate) -> tuple[Brief, SessionSpec, Gateway]:
        s = self.settings
        brief = context.build_brief(state, self.store, registries=self.registries, rules=self.rules,
                                    goal_text=(Path(s.agent_home) / "GOAL.md").read_text(encoding="utf-8"))
        context.store_pack(brief, s)
        log.log("context", "runner", data={"pack_hash": brief.pack_hash, "token_estimate": brief.token_estimate,
                                           "news_failed": gate.news_failed},
                payload_ref=f"packs/{brief.pack_hash.split(':')[-1]}")
        config_dir = self._config_dir(run.run_id)
        (config_dir / "tmp").mkdir(parents=True, exist_ok=False)
        os.chmod(config_dir, 0o700)
        spec = SessionSpec(run_id=run.run_id, prompt=brief.text, agent_home=Path(s.agent_home), model=str(s.model),
                           allowed_tools=allowed_tool_ids(), effort=s.effort, max_turns=self.rules.max_turns,
                           timeout_seconds=self.rules.session_timeout_seconds, config_dir=config_dir,
                           env=agent_env(self.environ, config_dir=config_dir),
                           blocked_tool_limit=self.rules.blocked_tool_limit)
        prov = {"session_id": None, "model": str(s.model), "claude_code_version": PINNED_CLI_VERSION,
                "policy_hash": content_hash(policy_document(spec)), "release_tag": RELEASE_TAG}
        common = {"state": state, "store": self.store, "writer": self.writer, "registries": self.registries,
                  "clock": self.clock, "rules": self.rules}
        readers = Readers(**common, article_text=rp.article_text_loader(Path(s.articles_dir)))
        gateway = Gateway(state=state, readers=readers, runlog=log, tool_specs=predictor_tools(self.registries),
                          write_tools=WriteTools(**common, settings=s, provenance=prov, runlog=log), clock=self.clock,
                          rules=self.rules)

        def on_init(init: Mapping[str, Any]) -> list[Problem]:
            problems = startup_check(init, spec)
            log.log("session_start", "runner", data={
                "session_id": init.get("session_id"), "claude_code_version": init.get("claude_code_version"),
                "tools": sorted(map(str, init.get("tools") or ())), "permission_mode": init.get("permissionMode"),
                "api_key_source": init.get("apiKeySource"), "startup_ok": not problems,
                "extra_skills": sorted(set(map(str, init.get("skills") or ())) - set(SKILL_NAMES)),
                "problems": [p.contract() for p in problems]})
            if not problems:   # provenance is read at write time: fill in what the runtime reports
                prov.update(session_id=init.get("session_id"), model=str(init.get("model")),
                            claude_code_version=str(init.get("claude_code_version")))
            return problems

        spec = replace(spec, on_init=on_init, on_rate_limit=self.governor.record_rate_limit,
                       on_message=lambda k, summary: log.log("message", "predictor" if k == "assistant" else "system",
                                                             data={"kind": k, **summary}))
        return brief, spec, gateway

    def _session(self, run: Run, attempt: int, log: RunLog, state: RunState, gate: DataGate) -> Run:
        brief, spec, gateway = self._setup(run, log, state, gate)
        self.last_gateway, self.last_spec = gateway, spec
        self.governor.record_start(run.run_id)
        result = self._run_backend(spec, gateway)
        run = replace(run, session_id=result.session_id, model=result.model,
                      claude_code_version=result.claude_code_version)
        self._archive(run, log, spec, brief, gateway, result)
        shutil.rmtree(spec.config_dir, ignore_errors=True)
        prune_article_texts(self.settings.packs_dir, clock=self.clock, days=self.rules.article_text_days, pattern="*")
        verdict = self.governor.record_result(result)
        log.log("session_end", "runner", data={
            "ok": result.ok, "error_class": result.error_class, "num_turns": result.num_turns,
            "blocked_tool_attempts": state.blocked_tools, "gateway_failures": gateway.failures, "verdict": verdict,
            "usage": dict(result.usage), "total_cost_usd_estimate": result.total_cost_usd})
        status, reason = self._outcome(state, gateway, result, verdict)
        retry = status == "failed" and attempt == 1     # the unit starts attempt 2 30 min later (exit 75)
        reason += " No retry is left for this run." if status == "failed" and not retry else ""
        if status == "decided":
            self._run_message(log, state, gate)
        elif status == "aborted" or result.error_class == "guardrail":
            self._alert(log, f"agent-{result.error_class or status}", reason)
        if status not in ("decided", "aborted") and not retry:
            self._no_decision_message(log, state, status, reason, [])
            if status == "failed":
                self._alert(log, "agent-failed", reason)
        return self._finish(run, status, reason)

    def _run_backend(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        async def go() -> SessionResult:
            return await asyncio.wait_for(self.backend.run_session(spec, gateway), timeout=spec.timeout_seconds)
        try:
            return asyncio.run(go())
        except Exception as exc:   # TimeoutError, or the backend itself crashed
            if not (timeout := isinstance(exc, TimeoutError)):
                gateway.runlog.log("error", "runner", data={"error": type(exc).__name__, "where": "session"})
            return SessionResult(session_id=None, ok=False, error_class="timeout" if timeout else "crash",
                                 blocked_tool_attempts=gateway.state.blocked_tools,
                                 transcript_path=str(spec.transcript_file()))

    def _outcome(self, state: RunState, gateway: Gateway, result: SessionResult, verdict: str) -> tuple[str, str]:
        """(status, reason); 'failed' is the one status that is retried."""
        ec = result.error_class
        if state.decision_id:
            return "decided", "The decision was made and stored."
        if ec == "guardrail":
            return "no_decision_agent", f"The session was ended after {state.blocked_tools} blocked tool attempts."
        if ec == "startup_check" or verdict == "stop_all":
            stop = self.governor.stop_all_in_force() or {}
            return "aborted", stop.get("reason") or f"Claude stopped with a {ec} error; runs are stopped."
        if ec == "rate_limit":
            until = f" until {fmt_pkt(result.resets_at)}" if result.resets_at else ""
            return "no_decision_budget", f"Claude usage limit reached{until}; this run is skipped, with no retry."
        if exhausted := [t for t in ("write_reasoning", "write_decision")
                         if gateway.resends_left(t) == 0]:
            return "no_decision_agent", f"The writes were refused after two resends ({', '.join(exhausted)})."
        if verdict == "retry":
            return "failed", f"The Claude session ended without a decision ({ec})."
        if gateway.failures:
            return "failed", "The session hit an internal tool failure and made no decision."
        return "no_decision_agent", "The session ended without a decision."

    def _archive(self, run: Run, log: RunLog, spec: SessionSpec, brief: Brief, gateway: Gateway,
                 result: SessionResult) -> None:
        folder = Path(self.settings.runs_dir) / run.run_id
        try:
            folder.mkdir(parents=True, exist_ok=False)
            cut = NewsCutter(gateway.quoted)
            files: dict[str, bytes] = {
                "brief.txt": brief.text.encode("utf-8"),
                "calls.jsonl": _jsonl(cut.obj(c) for c in gateway.calls),
                "receipts.jsonl": _jsonl(gateway.receipts),
                "session.json": json.dumps(to_dict(result), indent=2, default=str).encode("utf-8"),
                "run.json": json.dumps(to_dict(run), indent=2, default=str).encode("utf-8"),
                "policy.json": json.dumps(policy_document(spec), indent=2, default=str).encode("utf-8"),
                "events.jsonl": _jsonl(to_dict(e) for e in self.store.run_events(run.run_id)),
            }
            if (raw := spec.transcript_file()).is_file():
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
        try:
            msg = make()
            res = self.notifier.send(msg)
            log.log("message", "notifier", data={"kind": msg.kind, "msg_id": msg.msg_id, "ok": res.ok,
                                                 "queued": res.queued})
        except Exception as exc:
            log.log("error", "notifier", data={"error": type(exc).__name__})

    def _ledger(self, state: RunState) -> list[str]:
        try:
            return ledger.lines(state, self.store, self.rules)
        except Exception:   # a broken ledger view never stops the message
            return ["Not available (the ledger could not be read)."]

    def _run_message(self, log: RunLog, state: RunState, gate: DataGate | None) -> None:
        def make() -> Any:
            quotes = (gate or context.data_gate(state, self.store, rules=self.rules, registries=self.registries)).quotes
            decision = dict(self.store.record(state.decision_id).body)
            snap = self.store.record(decision["snapshot_ref"]).body
            reasoning = dict(self.store.record(snap["reasoning_ref"]).body)
            cited = tuple(dict.fromkeys(e for s in reasoning["scenarios"] for e in s["evidence"]
                                        if e.startswith("nws_")))
            news = self.store.select(NewsItem, "news_item", [(f"item_id IN ({','.join('?' * len(cited))})", cited)],
                                     "item_id") if cited else []
            held = ledger.book_of(ledger.decisions(self.store, state.cutoff), self.rules).tolas
            return compose.run_message(decision=decision, reasoning=reasoning, prices=list(quotes),
                                       ledger_lines=self._ledger(state), slot=state.cutoff.slot, clock=self.clock,
                                       held=held, web=snap["web"], news=news)
        self._send(log, make)

    def _no_decision_message(self, log: RunLog, state: RunState, status: str, reason: str, failed: list[str]) -> None:
        self._send(log, lambda: compose.no_decision_message(
            label=NO_DECISION[status], reason=reason, failed_data=failed, slot=state.cutoff.slot,
            ledger_lines=self._ledger(state), clock=self.clock))

    def _alert(self, log: RunLog, key: str, text: str) -> None:
        self._send(log, lambda: compose.alert_message(key=key, text=text, cleared=False, clock=self.clock))


def _jsonl(items: Any) -> bytes:
    return "".join(json.dumps(i, ensure_ascii=False, default=str) + "\n" for i in items).encode("utf-8")


class NewsCutter:
    """Cuts quoted news out of archived text: each verbatim copy becomes its item marker."""

    def __init__(self, quoted: Mapping[str, str]):
        self.pairs = sorted(quoted.items(), key=lambda kv: -len(kv[0]))   # a title inside an excerpt is cut once

    def text(self, s: str) -> str:
        for needle, marker in self.pairs:
            s = s.replace(needle, marker)
        return s

    def obj(self, o: Any) -> Any:
        if isinstance(o, str):
            return self.text(o)
        if isinstance(o, Mapping):
            return {k: self.obj(v) for k, v in o.items()}
        return [self.obj(v) for v in o] if isinstance(o, (list, tuple)) else o
