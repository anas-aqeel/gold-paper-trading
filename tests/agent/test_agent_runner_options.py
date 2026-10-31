"""The locked-down session: SDK options exactly as specified, the CLI flags they become, the child environment,
every refusal rule, the deny-by-default hook, the startup check, agent_home and the pinned SDK (PHASE1 Session runner,
Guardrails: Max plan via CLAUDE_CODE_OAUTH_TOKEN only, never an API key, never --bare, never resume)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
import typing
from dataclasses import replace
from pathlib import Path

import pytest

from goldpaper.agent import runner as rn
from goldpaper.agent.fake_model import default_init
from goldpaper.agent.gateway import allowed_tool_ids
from goldpaper.config import EXAMPLE_MODEL_ID, FORBIDDEN_AGENT_ENV, SECRET_ENV

GOLD = [t for t in allowed_tool_ids() if t != "Skill"]


@pytest.fixture
def spec(settings, tmp_path, doubles):
    cfg = tmp_path / "cfg"
    env = rn.agent_env(settings, {"CLAUDE_CODE_OAUTH_TOKEN": doubles.FAKE_TOKEN}, config_dir=cfg)
    return rn.SessionSpec(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", prompt="brief", agent_home=settings.agent_home,
                          model=EXAMPLE_MODEL_ID, allowed_tools=allowed_tool_ids(), env=env, config_dir=cfg)


async def _noop_hook(i, t, c):
    return {}


# ------------------------------------------------------------------ build_options

def test_build_options_exactly_as_specified(spec, settings):
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    server = {"type": "sdk", "name": "gold", "instance": object()}
    o = rn.build_options(spec, mcp_server=server, pretool_hook=_noop_hook)
    assert isinstance(o, ClaudeAgentOptions)
    assert o.tools == ["Skill"]                                         # the only built-in tool
    assert o.allowed_tools == GOLD                                      # auto-approve the gold tools only
    assert o.skills == list(rn.SKILL_NAMES)                             # the SDK adds Skill(<name>) per skill
    assert o.disallowed_tools == list(rn.DISALLOWED_TOOLS)
    assert o.permission_mode == "dontAsk"
    assert o.setting_sources == ["project"]
    assert o.system_prompt == {"type": "file", "path": str(Path(settings.agent_home) / "CLAUDE.md")}
    assert o.mcp_servers == {"gold": server} and o.strict_mcp_config is True
    assert list(o.hooks) == ["PreToolUse"]
    m = o.hooks["PreToolUse"][0]
    assert isinstance(m, HookMatcher) and m.matcher is None and m.hooks == [_noop_hook]
    assert o.max_turns == 30 and o.model == EXAMPLE_MODEL_ID and o.cwd == str(settings.agent_home)
    assert o.continue_conversation is False and o.resume is None and o.session_id is None and not o.fork_session
    assert o.verbatim_prompts is True
    assert json.loads(o.settings) == rn.FLAG_SETTINGS
    assert rn.FLAG_SETTINGS["autoMemoryEnabled"] is False and rn.FLAG_SETTINGS["disableSkillShellExecution"]
    assert o.extra_args == {"no-session-persistence": None}
    assert o.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1" and o.env["CLAUDE_CONFIG_DIR"] == str(spec.config_dir)
    assert o.cli_path is None and o.can_use_tool is None and o.agents is None and o.plugins == []
    assert rn.build_options(spec, mcp_server=server, pretool_hook=_noop_hook, cli_path=Path("/opt/cc/claude")
                            ).cli_path == "/opt/cc/claude"


def test_the_cli_flags_the_sdk_builds(spec):
    """The exact command line the pinned SDK would start (built, never run)."""
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    o = rn.build_options(spec, mcp_server={"type": "sdk", "name": "gold", "instance": object()},
                         pretool_hook=_noop_hook)
    t = SubprocessCLITransport(prompt="brief", options=o)
    t._cli_path = "/opt/claude-code/claude"
    cmd = t._build_command()

    def val(flag):
        return cmd[cmd.index(flag) + 1]
    assert val("--tools") == "Skill"
    allowed = val("--allowedTools").split(",")
    assert allowed == GOLD + [f"Skill({n})" for n in rn.SKILL_NAMES]   # never a bare 'Skill' or a built-in
    assert set(val("--disallowedTools").split(",")) == set(rn.DISALLOWED_TOOLS)
    assert val("--permission-mode") == "dontAsk" and val("--max-turns") == "30"
    assert val("--model") == EXAMPLE_MODEL_ID
    assert val("--system-prompt-file").endswith("agent_home/CLAUDE.md")
    assert "--setting-sources=project" in cmd and "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert json.loads(val("--mcp-config")) == {"mcpServers": {"gold": {"type": "sdk", "name": "gold"}}}
    assert json.loads(val("--settings")) == rn.FLAG_SETTINGS
    joined = " ".join(cmd)
    for banned in ("--bare", "--resume", "--continue", "--fork-session", "--session-id", "--dangerously",
                   "bypassPermissions", "--add-dir", "--plugin-dir"):
        assert banned not in joined


def test_disallowed_tools_cover_every_dangerous_builtin():
    must = {"Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "WebSearch", "WebFetch", "Glob", "Grep",
            "Task", "Agent", "TodoWrite", "ToolSearch", "ListMcpResourcesTool", "ReadMcpResourceTool", "CronCreate"}
    assert must <= set(rn.DISALLOWED_TOOLS)
    assert "Skill" not in rn.DISALLOWED_TOOLS and not any(t.startswith("mcp__") for t in rn.DISALLOWED_TOOLS)
    assert len(set(rn.DISALLOWED_TOOLS)) == len(rn.DISALLOWED_TOOLS)


def test_policy_hash_is_stable_and_holds_no_secret(spec, doubles):
    doc = rn.policy_document(spec)
    assert doubles.FAKE_TOKEN not in json.dumps(doc)
    assert "CLAUDE_CODE_OAUTH_TOKEN" in doc["env_keys"]
    assert rn.policy_hash(spec) == rn.policy_hash(replace(spec, prompt="another brief"))
    assert rn.policy_hash(spec) != rn.policy_hash(replace(spec, max_turns=31))


# ------------------------------------------------------------------ the child environment

def test_agent_env_is_minimal_and_blanks_other_secrets(settings, tmp_path, doubles):
    parent = {"CLAUDE_CODE_OAUTH_TOKEN": doubles.FAKE_TOKEN, "GOLDPAPER_WHATSAPP_TOKEN": "wa-secret",
              "GOLDPAPER_HEALTHCHECKS_URL": "hc-secret", "GOLDPAPER_MODEL": EXAMPLE_MODEL_ID,
              "CREDENTIALS_DIRECTORY": "/run/credentials/goldpaper-run.service", "HTTPS_PROXY": "http://127.0.0.1:3128",
              "AWS_SECRET_ACCESS_KEY": "aws-secret", "HOME": "/root"}
    env = rn.agent_env(settings, parent, config_dir=tmp_path / "cfg")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == doubles.FAKE_TOKEN
    assert env["CLAUDE_CONFIG_DIR"] == env["HOME"] == str(tmp_path / "cfg")
    for k in ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_CLAUDE_MDS", "CLAUDE_CODE_DISABLE_FILE_MENTIONS",
              "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER",
              "DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING"):
        assert env[k] == "1", k
    assert env["PATH"] == rn.CHILD_PATH and env["HTTPS_PROXY"] == "http://127.0.0.1:3128"
    assert env["GOLDPAPER_WHATSAPP_TOKEN"] == env["GOLDPAPER_HEALTHCHECKS_URL"] == env["CREDENTIALS_DIRECTORY"] == ""
    assert "AWS_SECRET_ACCESS_KEY" not in env and not any(k in env for k in FORBIDDEN_AGENT_ENV)
    assert "CLAUDE_CODE_SIMPLE" not in env                              # never bare mode
    with pytest.raises(ValueError):
        rn.agent_env(settings, {}, config_dir=tmp_path / "cfg")


def test_agent_env_reads_the_token_from_the_systemd_credential(settings, tmp_path, doubles):
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "claude_oauth_token").write_text(doubles.FAKE_TOKEN + "\n")
    env = rn.agent_env(settings, {"CREDENTIALS_DIRECTORY": str(creds)}, config_dir=tmp_path / "cfg")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == doubles.FAKE_TOKEN and env["CREDENTIALS_DIRECTORY"] == ""


# ------------------------------------------------------------------ refusal rules

OK_ENV = {"CLAUDE_CODE_OAUTH_TOKEN": "oat-test-" + "y" * 20}


def codes(problems):
    return [p.code for p in problems]


def test_preflight_passes_on_a_clean_setup(settings):
    assert rn.preflight(settings, OK_ENV, euid=1000) == []


@pytest.mark.parametrize("var", list(FORBIDDEN_AGENT_ENV))
def test_preflight_refuses_api_keys_other_auth_and_other_providers(settings, var):
    secret = "secret-value-123"
    problems = rn.preflight(settings, OK_ENV | {var: secret}, euid=1000)
    assert codes(problems) == [rn.P_ENV_FORBIDDEN] and problems[0].field == var
    assert secret not in problems[0].message and "Max plan" in problems[0].message


def test_preflight_refuses_bare_mode(settings):
    assert codes(rn.preflight(settings, OK_ENV | {"CLAUDE_CODE_SIMPLE": "1"}, euid=1000)) == [rn.P_BARE_MODE]


def test_preflight_refuses_a_missing_token_or_an_api_key_as_token(settings):
    assert codes(rn.preflight(settings, {}, euid=1000)) == [rn.P_TOKEN_MISSING]
    api_like = "sk-ant-" + "api03-" + "z" * 30   # built at run time: never a literal key in the repo
    problems = rn.preflight(settings, {"CLAUDE_CODE_OAUTH_TOKEN": api_like}, euid=1000)
    assert codes(problems) == [rn.P_TOKEN_IS_API_KEY] and api_like not in problems[0].message


def test_preflight_refuses_no_model_and_root(settings):
    assert codes(rn.preflight(replace(settings, model=None), OK_ENV, euid=1000)) == [rn.P_MODEL_MISSING]
    assert codes(rn.preflight(settings, OK_ENV, euid=0)) == [rn.P_ROOT]


def test_preflight_refuses_an_incomplete_or_writable_agent_home(settings, tmp_path):
    home = tmp_path / "home"
    assert codes(rn.preflight(replace(settings, agent_home=home), OK_ENV, euid=1000)) == [rn.P_HOME_MISSING]
    import shutil
    shutil.copytree(settings.agent_home, home)
    for p in [home, *home.rglob("*")]:
        p.chmod(0o755 if p.is_dir() else 0o644)
    live = replace(settings, agent_home=home, mode="live")
    other_uid = os.stat(home).st_uid + 4242
    assert rn.preflight(live, OK_ENV, euid=other_uid) == []                      # admin-owned, read-only: fine
    (home / ".claude" / "skills" / "write-call" / "SKILL.md").chmod(0o666)
    assert codes(rn.preflight(live, OK_ENV, euid=other_uid)) == [rn.P_HOME_WRITABLE]
    (home / ".claude" / "skills" / "write-call" / "SKILL.md").chmod(0o644)
    owner = os.stat(home).st_uid                       # files owned by the service user itself: refused
    assert rn.P_HOME_WRITABLE in codes(rn.preflight(live, OK_ENV, euid=owner))
    (home / "CLAUDE.md").unlink()
    assert codes(rn.preflight(live, OK_ENV, euid=other_uid)) == [rn.P_HOME_MISSING]


def test_preflight_refuses_another_sdk_or_cli_version(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(rn, "PINNED_SDK_VERSION", "9.9.9")
    monkeypatch.setattr(rn, "PINNED_CLI_VERSION", "9.9.9")
    problems = rn.preflight(settings, OK_ENV, euid=1000)
    assert codes(problems) == [rn.P_VERSION, rn.P_VERSION]
    monkeypatch.undo()
    cli = replace(settings, claude_cli_path=tmp_path / "nope" / "claude")
    assert codes(rn.preflight(cli, OK_ENV, euid=1000)) == [rn.P_CLI_MISSING]


def test_preflight_reports_everything_at_once_in_plain_english(settings):
    problems = rn.preflight(replace(settings, model=None), {"ANTHROPIC_API_KEY": "k"}, euid=0)
    assert set(codes(problems)) == {rn.P_ENV_FORBIDDEN, rn.P_TOKEN_MISSING, rn.P_MODEL_MISSING, rn.P_ROOT}
    assert all(p.level == "error" and p.source == "runner" and p.message.endswith(".") for p in problems)


# ------------------------------------------------------------------ the deny-by-default hook

def run_hook(hook, name, tool_input=None):
    return asyncio.run(hook({"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": tool_input or {},
                             "tool_use_id": "t", "session_id": "s", "transcript_path": "", "cwd": "/"}, "t",
                            {"signal": None}))


def test_hook_allows_only_the_gold_tools_and_listed_skills():
    blocked = []
    hook = rn.make_pretool_hook(allowed_tool_ids(), blocked.append)
    for t in GOLD:
        assert run_hook(hook, t) == {}                       # no decision: it never grants, rules still apply
    assert run_hook(hook, "Skill", {"skill": "read-prices"}) == {}
    assert run_hook(hook, "Skill", {"skill": "/form-view"}) == {}
    assert blocked == []


@pytest.mark.parametrize("name,tool_input", [
    ("Bash", {"command": "cat /etc/goldpaper/config.toml"}), ("Read", {"file_path": "/proc/self/environ"}),
    ("Write", {"file_path": "/var/lib/goldpaper/store/live.sqlite3"}), ("Edit", {}), ("WebFetch", {"url": "x"}),
    ("WebSearch", {"query": "gold"}), ("Task", {}), ("Agent", {}), ("NotebookEdit", {}), ("ToolSearch", {}),
    ("mcp__gold__place_order", {}), ("mcp__broker__buy", {}), ("mcp__evil__ask", {}), ("paper_order", {}),
    ("Skill", {"skill": "update-config"}), ("Skill", {}), ("", {}), ("SomethingNew", {}),
])
def test_hook_denies_everything_else(name, tool_input):
    blocked = []
    hook = rn.make_pretool_hook(allowed_tool_ids(), blocked.append)
    out = run_hook(hook, name, tool_input)
    hso = out["hookSpecificOutput"]
    assert hso == {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                   "permissionDecisionReason": hso["permissionDecisionReason"]}
    assert hso["permissionDecisionReason"] and blocked == [name]
    assert "continue_" not in out


def test_hook_ends_the_session_at_the_third_block():
    total = {"n": 0}

    def on_block(name):
        total["n"] += 1
        return total["n"]
    hook = rn.make_pretool_hook(allowed_tool_ids(), on_block, limit=3)
    assert "continue_" not in run_hook(hook, "Bash")
    assert run_hook(hook, "mcp__gold__ask") == {}           # allowed calls in between change nothing
    assert "continue_" not in run_hook(hook, "WebFetch")
    third = run_hook(hook, "Read")
    assert third["continue_"] is False and "3 blocked" in third["stopReason"]
    assert hook.blocked() == 3


def test_hook_counts_by_itself_when_on_block_returns_nothing():
    hook = rn.make_pretool_hook(allowed_tool_ids(), lambda n: None, limit=2)
    run_hook(hook, "Bash")
    assert run_hook(hook, "Bash")["continue_"] is False


# ------------------------------------------------------------------ the startup check

def test_startup_check_accepts_the_expected_session(spec):
    assert rn.startup_check(default_init(spec, "s1"), spec, expected_cli_version=rn.PINNED_CLI_VERSION) == []


@pytest.mark.parametrize("change,field", [
    ({"claude_code_version": "2.2.0"}, "claude_code_version"),
    ({"model": "another-model"}, "model"),
    ({"tools": list(allowed_tool_ids()) + ["Bash"]}, "tools"),
    ({"tools": list(allowed_tool_ids())[1:]}, "tools"),
    ({"permissionMode": "bypassPermissions"}, "permissionMode"),
    ({"mcp_servers": [{"name": "gold", "status": "failed"}]}, "mcp_servers"),
    ({"mcp_servers": [{"name": "gold", "status": "connected"}, {"name": "github", "status": "connected"}]},
     "mcp_servers"),
    ({"apiKeySource": "ANTHROPIC_API_KEY"}, "apiKeySource"),
    ({"cwd": "/home/claude/project"}, "cwd"),
    ({"plugins": [{"name": "p", "path": "/x"}]}, "plugins"),
    ({"skills": ["read-prices"]}, "skills"),
])
def test_startup_check_finds_each_mismatch(spec, change, field):
    init = default_init(spec, "s1") | change
    problems = rn.startup_check(init, spec, expected_cli_version=rn.PINNED_CLI_VERSION)
    assert [p.field for p in problems] == [field] and problems[0].code == rn.P_STARTUP


def test_startup_check_ignores_extra_skills_but_records_them(spec):
    init = default_init(spec, "s1") | {"skills": list(spec.skills) + ["simplify"]}
    assert rn.startup_check(init, spec, expected_cli_version=rn.PINNED_CLI_VERSION) == []


# ------------------------------------------------------------------ error classes

@pytest.mark.parametrize("kw,cls", [
    ({"subtype": "success", "is_error": False}, None),
    ({"subtype": "error_max_turns", "is_error": True}, "max_turns"),
    ({"subtype": "success", "is_error": True, "api_error_status": 429}, "rate_limit"),
    ({"subtype": "success", "is_error": True, "api_error_status": 529}, "overloaded"),
    ({"subtype": "success", "is_error": True, "api_error_status": 401}, "auth"),
    ({"subtype": "success", "is_error": True, "api_error_status": 402}, "billing"),
    ({"subtype": "success", "is_error": True, "api_error_status": 404}, "model_not_found"),
    ({"subtype": "success", "is_error": True, "text": "API Error: OAuth token has expired"}, "auth"),
    ({"subtype": "success", "is_error": True, "errors": ["Claude AI usage limit reached|1761930000"]}, "rate_limit"),
    ({"subtype": "error_during_execution", "is_error": True}, "crash"),
    ({"subtype": "success", "is_error": True, "text": "something odd"}, "unknown"),
])
def test_classify_result(kw, cls):
    assert rn.classify_result(**kw) == cls


def test_classify_assistant_error():
    assert rn.classify_assistant_error("authentication_failed") == "auth"
    assert rn.classify_assistant_error("billing_error") == "billing"
    assert rn.classify_assistant_error("rate_limit") == "rate_limit"
    assert rn.classify_assistant_error("server_error") == "overloaded"
    assert rn.classify_assistant_error("invalid_request", 404) == "model_not_found"
    assert rn.classify_assistant_error("invalid_request") == "unknown"
    assert rn.classify_assistant_error(None) is None


def test_runner_problem_codes_never_collide_with_the_registry(registries):
    for code in rn.RUNNER_PROBLEM_CODES:
        assert registries.problem_level(code) is None


def test_secret_env_names_are_known_to_the_runner():
    # every other service's secret is blanked for the child (agent_env); the claude token is the only one passed
    assert SECRET_ENV["claude_oauth_token"] == "CLAUDE_CODE_OAUTH_TOKEN"


# ------------------------------------------------------------------ provider switches, tool search

def _pinned_cli_env_names() -> set[str]:
    """Provider, key and base-URL variable names found in the bundled (pinned) Claude Code binary."""
    import mmap
    try:
        from claude_agent_sdk import __file__ as sdk_file
    except Exception:
        return set()
    cli = Path(sdk_file).parent / "_bundled" / "claude"
    if not cli.is_file():
        return set()
    rx = re.compile(rb"\b(CLAUDE_CODE_USE_[A-Z0-9_]+|ANTHROPIC_[A-Z0-9_]*(?:API_KEY|AUTH_TOKEN|BASE_URL|HEADERS)"
                    rb"|CLAUDE_CODE_API_KEY[A-Z0-9_]*|CLAUDE_CODE_GATEWAY_TOKEN[A-Z0-9_]*|AWS_BEARER_TOKEN_BEDROCK"
                    rb"|CLAUDE_[A-Z0-9_]*_BASE_URL)\b")
    with cli.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        return {m.group(1).decode() for m in rx.finditer(mm)}


def test_preflight_refuses_every_provider_switch_and_key_the_pinned_cli_reads(settings):
    names = _pinned_cli_env_names()
    if not names:
        pytest.skip("the pinned Claude Code binary is not installed here")
    for must in ("CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_GATEWAY", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
                 "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR", "ANTHROPIC_FOUNDRY_API_KEY"):
        assert must in names, must      # the scan still finds the known names
    missed = [n for n in sorted(names) if codes(rn.preflight(settings, OK_ENV | {n: "1"}, euid=1000))
              != [rn.P_ENV_FORBIDDEN]]
    assert missed == []


@pytest.mark.parametrize("var", ["CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_GATEWAY", "ANTHROPIC_FOUNDRY_BASE_URL",
                                 "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR", "ANTHROPIC_MODEL",
                                 "CLAUDE_CODE_USE_SOMETHING_NEW", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"])
def test_preflight_refuses_provider_switches_by_prefix(settings, var):
    problems = rn.preflight(settings, OK_ENV | {var: "1"}, euid=1000)
    assert codes(problems) == [rn.P_ENV_FORBIDDEN] and problems[0].field == var


def test_agent_env_blanks_every_inherited_provider_switch(settings, tmp_path, doubles):
    """The SDK copies the parent's environment into the CLI child; options.env wins, so each forbidden name the
    parent holds must be set to '' there (finding 31). The OAuth token itself is kept."""
    parent = {"CLAUDE_CODE_OAUTH_TOKEN": doubles.FAKE_TOKEN, "CLAUDE_CODE_USE_FOUNDRY": "1",
              "ANTHROPIC_FOUNDRY_API_KEY": "k", "ANTHROPIC_BASE_URL": "https://example.invalid",
              "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_API_BASE_URL": "https://example.invalid"}
    env = rn.agent_env(settings, parent, config_dir=tmp_path / "cfg")
    for k in parent:
        if k != "CLAUDE_CODE_OAUTH_TOKEN":
            assert env[k] == "", k
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == doubles.FAKE_TOKEN
    merged = {**parent, **env}          # what the SDK hands the CLI: {**os.environ, **options.env}
    assert not [k for k, v in merged.items() if v and k != "CLAUDE_CODE_OAUTH_TOKEN" and k.startswith(("ANTHROPIC_",
                                                                                                        "CLAUDE_CODE_USE_"))]


def test_tool_search_is_off_and_checked(spec):
    """Finding 6: the pinned CLI defers MCP tools behind ToolSearch unless ENABLE_TOOL_SEARCH is false, and the runner
    removes ToolSearch; so tool search is switched off, written into the policy, and checked at startup."""
    assert spec.env[rn.TOOL_SEARCH_ENV] == "false"
    assert "ToolSearch" in rn.DISALLOWED_TOOLS
    assert rn.policy_document(spec)["tool_search"] == "false"
    assert rn.startup_check(default_init(spec, "s1"), spec, expected_cli_version=rn.PINNED_CLI_VERSION) == []
    bad = replace(spec, env={k: v for k, v in spec.env.items() if k != rn.TOOL_SEARCH_ENV})
    problems = rn.startup_check(default_init(bad, "s1"), bad, expected_cli_version=rn.PINNED_CLI_VERSION)
    assert [p.field for p in problems] == [rn.TOOL_SEARCH_ENV]


# ------------------------------------------------------------------ agent_home and the pinned SDK

def test_agent_home_and_skills():
    home = Path(__file__).resolve().parents[2] / "agent_home"
    assert (home / "CLAUDE.md").is_file() and (home / "GOAL.md").is_file()
    for name in rn.SKILL_NAMES:
        text = (home / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        assert front and re.search(rf"^name: {re.escape(name)}$", front.group(1), re.M), name
        assert re.search(r"^description: .{20,}$", front.group(1), re.M), name
    assert not any(re.search(r"^memory:", p.read_text(), re.M) for p in home.rglob("*.md")), \
        "agent files with memory: frontmatter are rejected"


def test_agent_sdk_names_exist_in_pinned_package():
    """The names the runner and gateway rely on, checked in the installed claude-agent-sdk (0.2.176)."""
    import claude_agent_sdk as sdk
    from importlib.metadata import version
    assert version("claude-agent-sdk") == "0.2.176"
    from claude_agent_sdk._cli_version import __cli_version__
    assert __cli_version__ == "2.1.316"
    for n in ("query", "ClaudeAgentOptions", "ClaudeSDKClient", "tool", "create_sdk_mcp_server", "HookMatcher",
              "ResultMessage", "SystemMessage", "AssistantMessage", "RateLimitEvent", "PermissionResultDeny"):
        assert hasattr(sdk, n), n
    fields = {f.name for f in dataclasses.fields(sdk.ClaudeAgentOptions)}
    assert {"tools", "allowed_tools", "disallowed_tools", "permission_mode", "setting_sources", "skills", "hooks",
            "max_turns", "cwd", "env", "model", "mcp_servers", "strict_mcp_config", "cli_path", "system_prompt",
            "continue_conversation", "resume"} <= fields
    hints = typing.get_type_hints(sdk.ClaudeAgentOptions)
    assert "dontAsk" in typing.get_args(typing.get_args(hints["permission_mode"])[0])
    assert {"session_id", "num_turns", "usage", "model_usage", "total_cost_usd"} <= \
        {f.name for f in dataclasses.fields(sdk.ResultMessage)}
