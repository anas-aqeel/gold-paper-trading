from __future__ import annotations

import asyncio
import json
import os
import re
import typing
from dataclasses import replace
from pathlib import Path

import pytest

from goldpaper.agent import runner as rn
from goldpaper.agent.fake_model import default_init
from goldpaper.agent.gateway import gold_tool_ids
from goldpaper.config import EXAMPLE_MODEL_ID, REPO_ROOT, SECRET_ENV, is_forbidden_agent_env

GOLD = list(gold_tool_ids("predictor_1"))
WEB = ["WebSearch", "WebFetch"]
BUILTIN_PLUGINS = ("cc-plugin-agents-md@builtin", "cc-plugin-plugin-authoring@builtin")   # CLI 2.1.316's init


def make_spec(settings, tmp_path, token, session="predictor_1"):
    cfg = tmp_path / "cfg"
    env = rn.agent_env({"CLAUDE_CODE_OAUTH_TOKEN": token}, config_dir=cfg)
    return rn.SessionSpec(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", session=session, prompt="brief",
                          agent_home=settings.agent_home / session.split("_")[0], model=EXAMPLE_MODEL_ID,
                          allowed_tools=rn.allowed_tools(session), env=env, config_dir=cfg,
                          timeout_seconds=25 * 60)


@pytest.fixture
def spec(settings, tmp_path, agent):
    return make_spec(settings, tmp_path, agent.FAKE_TOKEN)


async def _noop_hook(i, t, c):
    return {}


async def _post_hook(i, t, c):
    return {}


def test_build_options_and_the_cli_flags_the_sdk_builds(spec, settings):
    """The options, and the exact command line the pinned SDK would start from them (built, never run)."""
    from claude_agent_sdk import HookMatcher
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    o = rn.build_options(spec, mcp_server={"type": "sdk", "name": "predictor", "instance": object()},
                         pretool_hook=_noop_hook, posttool_hook=_post_hook)
    m = o.hooks["PreToolUse"]
    assert list(o.hooks) == ["PreToolUse", "PostToolUse", "PostToolUseFailure"] and len(m) == 1
    assert isinstance(m[0], HookMatcher) and m[0].matcher is None and m[0].hooks == [_noop_hook]
    for event in ("PostToolUse", "PostToolUseFailure"):
        (post,) = o.hooks[event]
        assert (post.matcher, post.hooks) == ("WebSearch|WebFetch", [_post_hook]), "only the web tools are logged"
    assert o.cwd == str(settings.agent_home / "predictor") and o.verbatim_prompts is True and o.session_id is None
    assert o.extra_args == {"no-session-persistence": None}
    assert rn.FLAG_SETTINGS["autoMemoryEnabled"] is False and rn.FLAG_SETTINGS["disableSkillShellExecution"]
    assert rn.FLAG_SETTINGS["enabledPlugins"] == dict.fromkeys(BUILTIN_PLUGINS, False), "CLI 2.1.316 loads them"
    assert o.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1" and o.env["CLAUDE_CONFIG_DIR"] == str(spec.config_dir)
    assert o.cli_path is None and o.can_use_tool is None and o.agents is None and o.plugins == []
    t = SubprocessCLITransport(prompt="brief", options=o)
    t._cli_path = "/opt/claude-code/claude"
    cmd = t._build_command()

    def val(flag):
        return cmd[cmd.index(flag) + 1]
    assert val("--tools") == "WebSearch,WebFetch"
    allowed = val("--allowedTools").split(",")
    assert allowed == GOLD + WEB and o.skills == []   # no skill listing: they are in the system prompt
    disallowed = val("--disallowedTools").split(",")
    assert set(disallowed) == set(rn.DISALLOWED_TOOLS) and not set(WEB) & set(disallowed)
    assert {"Bash", "Write", "Edit", "NotebookEdit", "Task", "Agent", "Read", "ToolSearch"} <= set(disallowed)
    assert val("--permission-mode") == "dontAsk" and val("--max-turns") == "60"
    assert val("--model") == EXAMPLE_MODEL_ID
    assert (o.thinking, o.effort) == ({"type": "adaptive"}, "high") and o.max_thinking_tokens is None
    assert val("--thinking") == "adaptive" and val("--effort") == "high", "high reasoning effort by default"
    assert val("--system-prompt") == spec.system_text() and "--system-prompt-file" not in cmd
    assert "--setting-sources=project" in cmd and "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert json.loads(val("--mcp-config")) == {"mcpServers": {"predictor": {"type": "sdk", "name": "predictor"}}}
    assert json.loads(val("--settings")) == rn.FLAG_SETTINGS
    joined = " ".join(cmd)
    for banned in ("--bare", "--resume", "--continue", "--fork-session", "--session-id", "--dangerously",
                   "bypassPermissions", "--add-dir", "--plugin-dir"):
        assert banned not in joined


def test_the_critic_gets_its_own_server_and_home_no_skills_and_no_view_or_decision(settings, tmp_path, agent):
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    spec = make_spec(settings, tmp_path, agent.FAKE_TOKEN, "critic")
    o = rn.build_options(spec, mcp_server={"type": "sdk", "name": "critic", "instance": object()},
                         pretool_hook=_noop_hook, posttool_hook=_post_hook)
    t = SubprocessCLITransport(prompt="brief", options=o)
    t._cli_path = "/opt/claude-code/claude"
    cmd = t._build_command()

    def val(flag):
        return cmd[cmd.index(flag) + 1]
    assert val("--tools") == "WebSearch,WebFetch" and o.skills == [] and o.cwd == str(settings.agent_home / "critic")
    allowed = val("--allowedTools").split(",")
    assert allowed == list(gold_tool_ids("critic")) + WEB and "mcp__critic__write_critique" in allowed
    assert not [t for t in allowed if t.endswith(("write_view", "write_decision", "write_reasoning")) or "Skill" in t]
    assert json.loads(val("--mcp-config")) == {"mcpServers": {"critic": {"type": "sdk", "name": "critic"}}}
    assert val("--system-prompt") == (Path(settings.agent_home) / "critic" / "CLAUDE.md").read_text(encoding="utf-8")
    ok, why = rn.tool_allowed("Skill", {"skill": "research"}, spec)
    assert not ok and "skills" in why
    doc = rn.policy_document(spec)
    assert (doc["session"], doc["mcp_server"], doc["skills"], doc["tools"]) == ("critic", "critic", [], WEB)


def test_each_role_always_sees_its_skills_without_frontmatter(spec, settings, tmp_path, agent):
    """Stage 8: the skills are in the system prompt, never loaded on demand (13 live runs loaded view 3 times)."""
    home = Path(spec.agent_home)
    claude, orch = ((home / f).read_text(encoding="utf-8") for f in ("CLAUDE.md", rn.ORCHESTRATOR_FILE))
    text = spec.system_text()
    assert text.startswith(claude + "\n\n")
    for name in ("research", "view", "decide-trade"):
        head, body = (home / f".claude/skills/{name}/SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)
        assert body.strip() in text and head.split("\n")[2] not in text   # the body, not its description
    assert replace(spec, system_prompt=("CLAUDE.md", rn.ORCHESTRATOR_FILE)).system_text() == text.replace(
        claude, claude + "\n\n" + orch, 1)
    critic = make_spec(settings, tmp_path, agent.FAKE_TOKEN, "critic")
    assert critic.system_text() == (Path(critic.agent_home) / "CLAUDE.md").read_text(encoding="utf-8")
    # the review's rules, in what each role always sees: costs tied to the view, sizes with a basis, findings cited
    flat = " ".join(text.split())
    assert "(1 to wait; its chances_by_flat_band must equal that horizon's chances)" in flat
    assert "## 2. The call and the plan" in text and "Never SELL under this goal." in flat, "Stage 14's"
    assert "- C14, major at most, never blocking: the call and the plan." in critic.system_text()
    assert "This goal only buys: never SELL." in flat, "review: the hard rules offer no sell"
    assert ("reason: one to three short plain sentences a non-trader understands: what we do and why; the main risk "
            "is in biggest_risk, so leave it out." in flat), "fix 0.9.5: up to three short sentences, no risk"
    assert "prefer buying after a major print" in flat and "a playbook action that contradicts the plan" in " ".join(
        critic.system_text().split()), "Stage 16"
    assert ("Each branch's chance: how likely that outcome is, from the consensus, nowcasts, futures pricing and "
            "history; the event's evidence carries the source." in flat and "a branch with no cause, or a branch's "
            "chance with no basis." in " ".join(critic.system_text().split())), "30 Nov"
    assert ("Each level is a commitment: a deadline" in flat and "With no edge, buy a step now" in flat
            and "a BUY resting only on \"waiting has no edge\", without the call's evidence;" in " ".join(
                critic.system_text().split())), "Stage 15; owner (24 Nov): never rush"
    assert ("- C6, major: a sell under a buying goal" in critic.system_text() and "C9, major or minor, always "
            "answered: the choice not taken: the strongest evidenced case for buying now against waiting" in " ".join(
                critic.system_text().split())), "review: no check offers selling"
    assert "a new size or new chances need `remaining_move_after_costs` again" in flat
    assert "its chances_by_flat_band must equal that horizon's chances. Its waiting_cost (code stamps it" in flat
    assert "0 when no source sizes it, and say so" in flat and "a driver there cites its finding id" in " ".join(
        orch.split())
    assert "0 is right when the size_basis says no source sizes it" in " ".join(critic.system_text().split())


def test_disallowed_tools_are_unique_and_include_skill():
    assert "Skill" in rn.DISALLOWED_TOOLS and not any(t.startswith("mcp__") for t in rn.DISALLOWED_TOOLS)
    assert len(set(rn.DISALLOWED_TOOLS)) == len(rn.DISALLOWED_TOOLS)


def test_policy_hash_is_stable_and_holds_no_secret(spec, agent):
    doc = rn.policy_document(spec)
    assert agent.FAKE_TOKEN not in json.dumps(doc)
    assert "CLAUDE_CODE_OAUTH_TOKEN" in doc["env_keys"]
    assert rn.policy_document(spec) == rn.policy_document(replace(spec, prompt="another brief"))
    assert rn.policy_document(spec) != rn.policy_document(replace(spec, max_turns=31))
    assert doc["tools"] == ["WebSearch", "WebFetch"] and len(doc["hooks"]) == 2
    assert doc["skills"] == ["research", "view", "decide-trade"]
    assert (doc["thinking"], doc["effort"]) == ({"type": "adaptive"}, "high")
    assert rn.policy_document(spec) != rn.policy_document(replace(spec, effort="max")), "the effort is pinned"


def test_the_effort_levels_are_the_sdks():
    from claude_agent_sdk.types import EffortLevel
    assert rn.EFFORT_LEVELS == typing.get_args(EffortLevel) and rn.DEFAULT_EFFORT in rn.EFFORT_LEVELS


def test_agent_env_is_minimal_and_blanks_other_secrets(settings, tmp_path, agent):
    parent = {"CLAUDE_CODE_OAUTH_TOKEN": agent.FAKE_TOKEN, SECRET_ENV["gmail_app_password"]: "gmail-secret",
              "GOLDPAPER_HEALTHCHECKS_URL": "hc-secret", "GOLDPAPER_MODEL": EXAMPLE_MODEL_ID,
              "CREDENTIALS_DIRECTORY": "/run/credentials/goldpaper-run.service",
              "AWS_SECRET_ACCESS_KEY": "aws-secret", "HOME": "/root", "CLAUDE_CODE_USE_FOUNDRY": "1",
              "ANTHROPIC_FOUNDRY_API_KEY": "k", "ANTHROPIC_BASE_URL": "https://example.invalid",
              "CLAUDE_CODE_API_BASE_URL": "https://example.invalid"}
    env = rn.agent_env(parent, config_dir=tmp_path / "cfg")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == agent.FAKE_TOKEN
    assert env["CLAUDE_CONFIG_DIR"] == env["HOME"] == str(tmp_path / "cfg")
    for k in ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_CLAUDE_MDS", "CLAUDE_CODE_DISABLE_FILE_MENTIONS",
              "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER",
              "DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING"):
        assert env[k] == "1", k
    assert env["PATH"] == rn.CHILD_PATH
    assert env[SECRET_ENV["gmail_app_password"]] == env["GOLDPAPER_HEALTHCHECKS_URL"] == "" == \
        env["CREDENTIALS_DIRECTORY"]
    assert "AWS_SECRET_ACCESS_KEY" not in env and "CLAUDE_CODE_SIMPLE" not in env, "never bare mode"
    merged = {**parent, **env}   # the SDK hands the CLI {**os.environ, **options.env}: every forbidden name is blank
    assert [k for k, v in merged.items()
            if v and is_forbidden_agent_env(k)] == []
    with pytest.raises(ValueError):
        rn.agent_env({}, config_dir=tmp_path / "cfg")


def test_agent_env_reads_the_token_from_the_systemd_credential(settings, tmp_path, agent):
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "claude_oauth_token").write_text(agent.FAKE_TOKEN + "\n")
    env = rn.agent_env({"CREDENTIALS_DIRECTORY": str(creds)}, config_dir=tmp_path / "cfg")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == agent.FAKE_TOKEN and env["CREDENTIALS_DIRECTORY"] == ""


OK_ENV = {"CLAUDE_CODE_OAUTH_TOKEN": "oat-test-" + "y" * 20}


def codes(problems):
    return [p.code for p in problems]


API_LIKE = "sk-ant-" + "api03-" + "z" * 30   # built at run time: never a literal key in the repo


@pytest.mark.parametrize("change, env, euid, expected", [
    ({}, OK_ENV, 1000, []),
    ({}, OK_ENV | {"CLAUDE_CODE_SIMPLE": "1"}, 1000, [rn.P_BARE_MODE]),
    ({}, {}, 1000, [rn.P_TOKEN_MISSING]),
    ({}, {"CLAUDE_CODE_OAUTH_TOKEN": API_LIKE}, 1000, [rn.P_TOKEN_IS_API_KEY]),
    ({"model": None}, OK_ENV, 1000, [rn.P_MODEL_MISSING]),
    ({"model": None, "roles": {"predictor": {"model": "p"}, "critic": {"model": "c"}}}, OK_ENV, 1000, []),
    ({"effort": "very high"}, OK_ENV, 1000, [rn.P_EFFORT]),
    ({"roles": {"critic": {"effort": "max+"}}}, OK_ENV, 1000, [rn.P_EFFORT]),
    ({}, OK_ENV, 0, [rn.P_ROOT]),
    ({"model": None}, {"ANTHROPIC_API_KEY": "k"}, 0, [rn.P_ENV_FORBIDDEN, rn.P_TOKEN_MISSING, rn.P_MODEL_MISSING,
                                                      rn.P_ROOT]),
])
def test_preflight_refusals_in_plain_english(settings, change, env, euid, expected):
    problems = rn.preflight(replace(settings, **change), env, euid=euid)
    assert codes(problems) == expected and API_LIKE not in str(problems)
    assert all(p.level == "error" and p.source == "runner" and p.message.endswith(".") for p in problems)


@pytest.mark.parametrize("var", [
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_GATEWAY_TOKEN", "AWS_BEARER_TOKEN_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_MODEL",
    "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR", "CLAUDE_CODE_USE_SOMETHING_NEW", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"])
def test_preflight_refuses_api_keys_other_auth_and_other_providers(settings, var):
    problems = rn.preflight(settings, OK_ENV | {var: "secret-value-123"}, euid=1000)
    assert codes(problems) == [rn.P_ENV_FORBIDDEN] and problems[0].field == var
    assert "secret-value-123" not in problems[0].message and "Max plan" in problems[0].message


def test_preflight_names_each_role_missing_a_model(settings):
    (p,) = rn.preflight(replace(settings, model=None, roles={"critic": {"model": "c"}}), OK_ENV, euid=1000)
    assert p.code == rn.P_MODEL_MISSING and p.message.startswith("No model is configured for the predictor. ")


def test_preflight_refuses_an_incomplete_or_writable_agent_home(settings, tmp_path, agent_home):
    assert codes(rn.preflight(replace(settings, agent_home=tmp_path / "none"), OK_ENV, euid=1000)) == \
        [rn.P_HOME_MISSING]
    home = agent_home
    live = replace(settings, agent_home=home, mode="live")
    other_uid = os.stat(home).st_uid + 4242
    assert rn.preflight(live, OK_ENV, euid=other_uid) == []                      # admin-owned, read-only: fine
    (home / "predictor" / ".claude" / "skills" / "decide-trade" / "SKILL.md").chmod(0o666)
    assert codes(rn.preflight(live, OK_ENV, euid=other_uid)) == [rn.P_HOME_WRITABLE]
    (home / "predictor" / ".claude" / "skills" / "decide-trade" / "SKILL.md").chmod(0o644)
    (home / "link").symlink_to(home / "predictor" / "GOAL.md")             # a symlink can point anywhere: refused
    assert codes(rn.preflight(live, OK_ENV, euid=other_uid)) == [rn.P_HOME_WRITABLE]
    (home / "link").unlink()
    owner = os.stat(home).st_uid                       # files owned by the service user itself: refused
    assert rn.P_HOME_WRITABLE in codes(rn.preflight(live, OK_ENV, euid=owner))
    (home / "predictor" / ".claude" / "skills" / "research" / "SKILL.md").unlink()   # every skill the runner names
    (missing,) = rn.preflight(live, OK_ENV, euid=other_uid)
    assert missing.code == rn.P_HOME_MISSING and missing.message.endswith(
        "missing: predictor/.claude/skills/research/SKILL.md.")
    (home / "critic" / "CLAUDE.md").unlink()
    (missing,) = rn.preflight(live, OK_ENV, euid=other_uid)
    assert missing.message.endswith("missing: predictor/.claude/skills/research/SKILL.md, critic/CLAUDE.md.")


def test_preflight_refuses_another_sdk_or_cli_version(settings, monkeypatch):
    monkeypatch.setattr(rn, "PINNED_SDK_VERSION", "9.9.9")
    monkeypatch.setattr(rn, "PINNED_CLI_VERSION", "9.9.9")
    problems = rn.preflight(settings, OK_ENV, euid=1000)
    assert codes(problems) == [rn.P_VERSION, rn.P_VERSION]


def run_hook(hook, name, tool_input=None):
    return asyncio.run(hook({"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": tool_input or {},
                             "tool_use_id": "t", "session_id": "s", "transcript_path": "", "cwd": "/"}, "t",
                            {"signal": None}))


def blocker(blocked):
    return lambda name: blocked.append(name) or len(blocked)


def test_hook_allows_only_the_gold_tools_and_the_web_tools(spec):
    blocked = []
    hook = rn.make_pretool_hook(spec, blocker(blocked))
    for t in GOLD + WEB:
        assert run_hook(hook, t) == {}                       # no decision: it never grants, rules still apply
    assert blocked == []


@pytest.mark.parametrize("name,tool_input", [
    ("Bash", {"command": "cat /etc/goldpaper/config.toml"}), ("Read", {"file_path": "/proc/self/environ"}),
    ("Write", {"file_path": "/var/lib/goldpaper/store/live.sqlite3"}), ("Edit", {}), ("Task", {}), ("Agent", {}),
    ("NotebookEdit", {}), ("ToolSearch", {}), ("WebBrowser", {}), ("mcp__predictor__write_critique", {}),
    ("Skill", {"skill": "research"}),
    ("mcp__critic__ask", {}), ("mcp__gold__ask", {}), ("Skill", {"skill": "challenge-premises"}),
    ("mcp__predictor__place_order", {}), ("mcp__broker__buy", {}), ("mcp__evil__ask", {}), ("paper_order", {}),
    ("Skill", {"skill": "update-config"}), ("Skill", {}), ("", {}), ("SomethingNew", {}),
])
def test_hook_denies_everything_else(spec, name, tool_input):
    blocked = []
    hook = rn.make_pretool_hook(spec, blocker(blocked))
    out = run_hook(hook, name, tool_input)
    hso = out["hookSpecificOutput"]
    assert hso == {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                   "permissionDecisionReason": hso["permissionDecisionReason"]}
    assert hso["permissionDecisionReason"] and blocked == [name]
    assert "continue_" not in out


def test_the_post_hook_logs_each_web_search_and_fetch(spec):
    logged = []
    post = rn.make_posttool_hook(lambda *a: logged.append(a))
    search = {"query": "gold", "results": [{"tool_use_id": "s", "content": [{"title": "t", "url": "https://x.org/a"}]}]}
    for event in ({"hook_event_name": "PostToolUse", "tool_name": "WebSearch", "tool_input": {"query": "gold"},
                   "tool_response": search},
                  {"hook_event_name": "PostToolUseFailure", "tool_name": "WebFetch",
                   "tool_input": {"url": "https://x.org/b", "prompt": "p"}, "error": "HTTP 403"}):
        assert asyncio.run(post(event | {"tool_use_id": "t", "session_id": "s"}, "t", {"signal": None})) == {}
    assert logged == [("WebSearch", {"query": "gold"}, search, None),
                      ("WebFetch", {"url": "https://x.org/b", "prompt": "p"}, None, "HTTP 403")]


@pytest.mark.parametrize("change,field", [
    ({"claude_code_version": "2.2.0"}, "claude_code_version"),
    ({"model": "another-model"}, "model"),
    ({"tools": list(rn.allowed_tools("predictor_1")) + ["Bash"]}, "tools"),
    ({"tools": list(rn.allowed_tools("predictor_1"))[1:]}, "tools"),
    ({"tools": list(rn.allowed_tools("predictor_2"))}, ["tools", "tools"]),      # session 2's: extra and missing
    ({"permissionMode": "bypassPermissions"}, "permissionMode"),
    ({"mcp_servers": [{"name": "predictor", "status": "failed"}]}, "mcp_servers"),
    ({"mcp_servers": [{"name": "critic", "status": "connected"}]}, ["mcp_servers", "mcp_servers"]),
    ({"mcp_servers": [{"name": "predictor", "status": "connected"}, {"name": "github", "status": "connected"}]},
     "mcp_servers"),
    ({"apiKeySource": "ANTHROPIC_API_KEY"}, "apiKeySource"),
    ({"cwd": "/home/claude/project"}, "cwd"),
    ({"plugins": [{"name": "p", "path": "/x"}]}, "plugins"),
    ({"plugins": [{"name": p.split("@")[0], "path": "builtin", "source": p} for p in BUILTIN_PLUGINS]}, "plugins"),
])
def test_startup_check_finds_each_mismatch(spec, change, field):
    init = default_init(spec, "s1") | change
    problems = rn.startup_check(init, spec)
    assert [p.field for p in problems] == ([field] if isinstance(field, str) else field)
    assert {p.code for p in problems} == {rn.P_STARTUP}


def test_startup_check_ignores_extra_skills_but_records_them(spec):
    init = default_init(spec, "s1") | {"skills": ["research", "simplify"]}
    assert rn.startup_check(init, spec) == []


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


def test_tool_search_is_off(spec):
    """The pinned CLI defers MCP tools behind ToolSearch unless ENABLE_TOOL_SEARCH is false, and the runner removes
    ToolSearch; so tool search is switched off and written into the policy."""
    assert spec.env[rn.TOOL_SEARCH_ENV] == "false"
    assert "ToolSearch" in rn.DISALLOWED_TOOLS
    assert rn.policy_document(spec)["tool_search"] == "false"


def test_the_pins_match_dev_md_and_the_sdk_knows_dont_ask():
    import claude_agent_sdk as sdk
    from claude_agent_sdk._cli_version import __cli_version__
    from importlib.metadata import version
    dev = (REPO_ROOT / "docs" / "DEV.md").read_text(encoding="utf-8")
    assert f"`claude-agent-sdk` {rn.PINNED_SDK_VERSION} bundles CLI {rn.PINNED_CLI_VERSION}" in dev
    assert (version("claude-agent-sdk"), __cli_version__) == (rn.PINNED_SDK_VERSION, rn.PINNED_CLI_VERSION)
    hints = typing.get_type_hints(sdk.ClaudeAgentOptions)
    assert "dontAsk" in typing.get_args(typing.get_args(hints["permission_mode"])[0])
