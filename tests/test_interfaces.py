"""Interface pins: every module imports cleanly, every agreed name exists, and the Agent SDK names the runner relies
on exist in the pinned package. Owner: scaffolder. A builder who must change an interface changes it here too, in
the same reviewed change, and tells the other builders (docs/DEV.md "Changing an interface")."""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import re
import typing
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

INTERFACES = {
    # module: names that must exist (owner in docs/DEV.md)
    "goldpaper.types": ["Observation", "NewsItem", "FetchLog", "HttpResponse", "CollectResult", "WriteAck",
                        "PendingRecord", "StoredRecord", "MarketValue", "PriceQuote", "Run", "RunEvent", "RunState",
                        "Cutoff", "RunRef", "Brief", "BriefNewsLine", "OpenCallLine", "DataGate", "View", "Call",
                        "Outcome", "FieldError", "Receipt", "Problem", "RegistryStamp", "SessionResult",
                        "BudgetDecision", "Notification", "SendResult", "HealthCheck", "to_dict", "from_dict",
                        # type aliases used across layers (integrator, 31 Oct 2026)
                        "RecordId", "UtcStr", "RunMode", "FetchOutcome", "ObsStatus", "RunEventType",
                        "NotificationKind", "OBS_FLAGS"],
    "goldpaper.config": ["Rules", "RULES", "RULES_VERSION", "rules_hash", "Settings", "load_settings", "read_secret",
                         "forbidden_agent_env", "FORBIDDEN_AGENT_ENV", "EXAMPLE_MODEL_ID", "MODEL_ENV", "AGENT_TOKEN_ENV",
                         "SECRET_ENV", "REPO_ROOT",
                         # review fixes (31 Oct 2026)
                         "is_forbidden_agent_env", "FORBIDDEN_AGENT_ENV_PREFIXES"],
    "goldpaper.timeutil": ["Clock", "SystemClock", "FrozenClock", "to_utc_str", "parse_utc", "fmt_pkt", "karachi_date",
                           "parse_source_time", "MarketCalendar", "session_index", "count_independent",
                           "world_market_open", "world_last_close", "PKT", "UTC", "age_seconds", "is_future", "is_utc_str",
                           "pkt_at"],
    "goldpaper.contracts": ["canonical_bytes", "content_hash", "bytes_hash", "chain_hash", "validate", "assert_valid",
                            "read_lenient", "lenient", "load_schema", "Registries", "registries", "problem",
                            "render_llm_schema", "dec", "dec_str", "q4", "ContractError"],
    "goldpaper.ids": ["new_id", "is_id", "id_time", "PREFIXES"],
    "goldpaper.data.http": ["Transport", "urllib_transport", "get", "strip_secrets", "Conditional", "HostThrottle"],
    "goldpaper.data.robots": ["RobotsGuard", "RobotsVerdict"],
    "goldpaper.data.store_schema": ["SCHEMA_VERSION", "TABLES", "ddl", "create_schema", "migrate"],
    "goldpaper.data.db": ["connect_rw", "connect_ro", "StoreReader", "SqliteStoreReader", "read_article", "copy_live_rows",
                           "NEWS_USED_STATUSES", "REPLAY_SEED_TABLES", "SHOWN_CUTOFF_KIND"],
    "goldpaper.data.writer": ["StoreWriter", "LocalWriter", "WriterServer", "WriterClient", "ReadWriteStore", "WriteRefused",
                               "stage_article_text", "prune_article_texts", "WRITER_ROLES", "WriterRole",
                               "check_role", "RECORD_ID_FIELDS", "CLOCK_OFFSET_MAX_AGE"],
    "goldpaper.data.checks": ["check_observation", "parity_pkr_per_tola", "freshness", "association_formula_ok",
                              "association_chain_ok", "clock_offset_seconds", "CheckVerdict"],
    "goldpaper.data.dedupe": ["fixed_id", "clean_url", "normalise_text", "fingerprint", "tag", "title_overlap",
                              "group_stories", "is_old", "StoryGroup", "conflicting_titles", "fingerprint_text"],
    "goldpaper.data.collectors.base": ["Collector", "CollectContext", "run_collector", "backoff_until",
                                       "note_rate_limit", "retry_after_seconds", "BACKOFF_KIND"],
    "goldpaper.data.collectors.prices": ["load_user_tool", "observations_from_live_gold_rate",
                                         "observations_from_sarafa_card", "LiveGoldRateCollector", "SarafaCardCollector"],
    "goldpaper.data.collectors.gold_api": ["observation_from_gold_api", "GoldApiCollector"],
    "goldpaper.data.collectors.news": ["RawItem", "parse_rss", "parse_wp_rest", "parse_gdelt", "to_news_item",
                                       "FeedCollector"],
    "goldpaper.data.collectors.association": ["extract_association_rate", "AssociationReader", "AssociationReading"],
    "goldpaper.knowledge.registries": ["ToolSpec", "predictor_tools", "render_opinion_schema", "covers",
                                       "PREDICTOR_TOOLS", "ASKABLE", "opinion_input_schema", "REMEMBER_MAX_CHARS"],
    "goldpaper.knowledge.gate": ["gate_view", "readable", "blind_locked", "gateway", "observation_gate"],
    "goldpaper.knowledge.digest": ["build_digest", "BUILD_DIGEST_VERSION"],
    "goldpaper.knowledge.reports": ["prices_report", "news_report", "memory_report", "DEADLINE_TAG", "BASELINE_NOT_YET",
                                    "stored_baseline", "fixed_deadline", "deadline_note", "article_text_loader"],
    "goldpaper.knowledge.readers": ["Readers", "Handle", "HandleTable"],
    "goldpaper.knowledge.context": ["data_gate", "cost_line", "quote_block", "estimate_tokens", "build_stage1",
                                    "build_stage2", "store_pack", "fence_nonce", "quote_markers", "rules_text",
                                    "clock_offset_at_cutoff"],
    "goldpaper.records.chain": ["verify_chain", "expected_hash", "ChainVerdict", "metadata_problem", "ID_FIELDS"],
    "goldpaper.records.receipts": ["accepted", "rejected"],
    "goldpaper.records.snapshot": ["build_snapshot", "provenance", "file_hashes"],
    "goldpaper.records.write_tools": ["WriteTools", "parse_call", "check_call"],
    "goldpaper.records.baseline": ["buy_baseline", "avoid_baseline", "daily_closes", "BASELINE_METHOD"],
    "goldpaper.records.runlog": ["RunLog"],
    "goldpaper.agent.gateway": ["Gateway", "TOOL_NAMES", "SERVER_NAME", "tool_id", "allowed_tool_ids", "normalise_schema",
                                "COUNTED_WRITES"],
    "goldpaper.agent.runner": ["DailyRunner", "ModelBackend", "SdkBackend", "SessionSpec", "preflight", "agent_env",
                               "make_pretool_hook", "build_options", "startup_check", "SKILL_NAMES", "DISALLOWED_TOOLS",
                               "RunnerParts", "default_resolved", "default_scoreboard_lines", "unlisted_tool_uses",
                               "TOOL_SEARCH_ENV"],
    "goldpaper.agent.fake_model": ["FakeModel", "FakeStep"],
    "goldpaper.agent.budget": ["BudgetGovernor"],
    "goldpaper.decision.checks_engine": ["ChecksEngine", "entry_fill", "exit_fill", "net_pkr", "classify_dir3", "Fill",
                                         "noted_deadline", "stored_deadline", "CLOSED_FLAGS"],
    "goldpaper.learning.scoreboard": ["compute", "record", "rate", "Scoreboard", "CallLine"],
    "goldpaper.output.notifier": ["Notifier", "OutboxNotifier", "WhatsAppCloudNotifier", "ADAPTERS", "get_notifier",
                                  "check_recipient", "recipient_kind",
                                  "retry_queued", "Outbox", "NotConfigured"],
    "goldpaper.output.compose": ["sanitise", "money", "daily_message", "no_decision_message", "weekly_message",
                                 "alert_message", "DISCLAIMER"],
    "goldpaper.ops.locks": ["job_lock", "JobBusy"],
    "goldpaper.ops.health": ["run_health", "alerts_for", "heartbeat", "EGRESS_DROPINS"],
    "goldpaper.ops.backup": ["make_backup", "restore_test", "snapshot_database", "RestoreReport", "BackupError"],
    "goldpaper.cli": ["main", "build_parser", "COMMANDS"],
}


@pytest.mark.parametrize("module", sorted(INTERFACES))
def test_module_imports_and_exposes_interface(module):
    mod = importlib.import_module(module)
    missing = [n for n in INTERFACES[module] if not hasattr(mod, n)]
    assert missing == []


def test_every_module_is_pinned():
    pkg = REPO / "src" / "goldpaper"
    mods = {".".join(p.relative_to(REPO / "src").with_suffix("").parts) for p in pkg.rglob("*.py")
            if p.name != "__init__.py"}
    assert mods - set(INTERFACES) == set(), "add new modules to INTERFACES and docs/DEV.md"


def test_typed_signatures_resolve():
    """Every public function's annotations resolve (no typo'd names in the agreed signatures)."""
    for module in INTERFACES:
        mod = importlib.import_module(module)
        for name, obj in vars(mod).items():
            if name.startswith("_") or getattr(obj, "__module__", None) != module:
                continue
            if inspect.isfunction(obj):
                typing.get_type_hints(obj)
            elif inspect.isclass(obj):
                if dataclasses.is_dataclass(obj):
                    typing.get_type_hints(obj)
                for m in vars(obj).values():
                    if inspect.isfunction(m):
                        typing.get_type_hints(m)


def test_agent_home_and_skills():
    from goldpaper.agent.runner import SKILL_NAMES
    home = REPO / "agent_home"
    assert (home / "CLAUDE.md").is_file() and (home / "GOAL.md").is_file()
    for name in SKILL_NAMES:
        text = (home / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        assert front and re.search(rf"^name: {re.escape(name)}$", front.group(1), re.M), name
        assert re.search(r"^description: .{20,}$", front.group(1), re.M), name
    assert not any(re.search(r"^memory:", p.read_text(), re.M) for p in home.rglob("*.md")), \
        "agent files with memory: frontmatter are rejected (ARCHITECTURE §4.5)"


def test_runner_denies_the_dangerous_builtins():
    from goldpaper.agent.gateway import allowed_tool_ids
    from goldpaper.agent.runner import DISALLOWED_TOOLS
    assert {"Bash", "Write", "Edit", "WebSearch", "WebFetch", "NotebookEdit"} <= set(DISALLOWED_TOOLS)
    assert all(t.startswith("mcp__gold__") or t == "Skill" for t in allowed_tool_ids())


def test_agent_sdk_names_exist_in_pinned_package():
    """The names the runner and gateway rely on, checked in the installed claude-agent-sdk (0.2.176)."""
    sdk = pytest.importorskip("claude_agent_sdk")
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
