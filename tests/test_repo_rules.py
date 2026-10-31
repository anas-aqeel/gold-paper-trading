"""Repo-wide rules every builder must keep (docs/DEV.md "The rules"). Owner: scaffolder."""

from __future__ import annotations

import hashlib
import importlib
import inspect
import io
import pkgutil
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import typing
from dataclasses import is_dataclass
from pathlib import Path

import pytest

import goldpaper
from goldpaper.agent.runner import SKILL_NAMES

REPO = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", ".git", "var", "__pycache__", ".pytest_cache", "node_modules"}
TEXT_SUFFIXES = {".py", ".md", ".json", ".toml", ".txt", ".lock", ".html", ".xml", ".service", ".timer", ".sh",
                 ".cfg", ".ini", ".yaml", ".yml", ".env", ""}

MODEL_ID = re.compile(r"claude-(opus|sonnet|haiku|instant)[a-z0-9.\-]*|claude-[0-9][0-9.\-]*-(opus|sonnet|haiku)", re.I)
SECRET = re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{20,}|xox[bp]-[A-Za-z0-9\-]{10,}|"
                    r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b|hc-ping\.com/[0-9a-f]{8}-[0-9a-f]{4}-")

USER_TOOLS = {  # your own tools: wrapped, never rewritten or deleted (rule 11)
    "src/tools/live_gold_rate.py": "bc00cf4278f8ec28cdcc60ee601ca2136214e0cae7cbc62266d3f00df48109d9",
    "src/tools/association_rate.py": "3530d23d2bdea52e4af3974fd8651da2c6e996a434b755103f470bf34c3efb10",
    "src/prices/readlatestgoldprice.py": "bc00cf4278f8ec28cdcc60ee601ca2136214e0cae7cbc62266d3f00df48109d9",
    "src/prices/association_rate.py": "3530d23d2bdea52e4af3974fd8651da2c6e996a434b755103f470bf34c3efb10",
    "src/prices/old/readlatestgoldprice_v2_sarafa.py": "3530d23d2bdea52e4af3974fd8651da2c6e996a434b755103f470bf34c3efb10",
    "src/prices/sample-output-v3-2026-10-27.json": "2da638b4473b8d326d189e5dab3018712bed9e567ea75c5ffef02e0dd7b63c15",
    "src/prices/sample-output-association-2026-10-27.json": "bb04fce1153bae503ece677ed59f695643ce93233c05e4dfa1321375381d3091",
}


def repo_text_files():
    for p in REPO.rglob("*"):
        if p.is_file() and not (set(p.relative_to(REPO).parts) & SKIP_DIRS) and p.suffix in TEXT_SUFFIXES:
            yield p


def test_no_model_identifiers_in_repo():
    hits = [f"{p.relative_to(REPO)}: {m.group(0)}" for p in repo_text_files()
            for m in MODEL_ID.finditer(p.read_text(encoding="utf-8", errors="replace"))]
    assert hits == [], "model ids belong in admin config (GOLDPAPER_MODEL), never in the repo"


def test_no_secrets_in_repo():
    hits = [f"{p.relative_to(REPO)}: {m.group(0)[:12]}…" for p in repo_text_files()
            for m in SECRET.finditer(p.read_text(encoding="utf-8", errors="replace"))]
    assert hits == []


def test_user_tools_unchanged():
    for rel, digest in USER_TOOLS.items():
        assert hashlib.sha256((REPO / rel).read_bytes()).hexdigest() == digest, f"{rel} must not be rewritten"


def test_no_order_tool_anywhere():
    """Paper only: no tool, function or MCP name that places an order exists (PHASE1 Guardrails)."""
    from goldpaper.agent import gateway
    from goldpaper.knowledge import registries
    bad = re.compile(r"(paper_)?order|broker|place_|buy_now|sell_now|trade", re.I)
    assert not [n for n in gateway.TOOL_NAMES if bad.search(n)]
    assert gateway.TOOL_NAMES == registries.PREDICTOR_TOOLS
    hits = []
    for p in (REPO / "src" / "goldpaper").rglob("*.py"):
        for m in re.finditer(r"^\s*(?:async\s+)?def\s+(\w+)|^\s*class\s+(\w+)", p.read_text(encoding="utf-8"), re.M):
            name = m.group(1) or m.group(2)
            if re.search(r"place_order|paper_order|submit_order|broker", name, re.I):
                hits.append(f"{p.relative_to(REPO)}: {name}")
    assert hits == []


def test_contract_checks_pass():
    """tests/contract/check_contracts.py must keep passing (run isolated, as `python3 -I ...`)."""
    r = subprocess.run([sys.executable, "-I", str(REPO / "tests/contract/check_contracts.py")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "all contract checks passed" in r.stdout


def test_gitignore_keeps_every_source_file():
    """No file the system needs may be git-ignored (an unanchored 'data/' would ignore src/goldpaper/data). Checked
    against .gitignore in a throwaway repo, so it works whether or not this checkout is a git repo."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    tracked_roots = ("src", "tests", "agent_home", "contracts", "deploy", "docs")
    paths = [str(p.relative_to(REPO)) for root in tracked_roots for p in (REPO / root).rglob("*")
             if p.is_file() and not ({"__pycache__", ".pytest_cache"} & set(p.relative_to(REPO).parts))
             and p.suffix not in (".pyc",)]
    paths += ["README.md", "pyproject.toml", "requirements.txt", "requirements.lock"]
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", tmp], check=True, capture_output=True)
        shutil.copy(REPO / ".gitignore", Path(tmp) / ".gitignore")
        r = subprocess.run(["git", "-C", tmp, "check-ignore", "--no-index", "--stdin", "-v"], input="\n".join(paths),
                           capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    assert r.stdout.strip() == "", f"git would ignore these files:\n{r.stdout[:2000]}"
    assert "src/goldpaper/data/writer.py" in paths


def test_typed_signatures_resolve():
    """Every public function's annotations resolve in every goldpaper module (no typo'd names in signatures)."""
    for info in pkgutil.walk_packages(goldpaper.__path__, "goldpaper."):
        mod = importlib.import_module(info.name)
        for name, obj in vars(mod).items():
            if name.startswith("_") or getattr(obj, "__module__", None) != info.name:
                continue
            if inspect.isfunction(obj):
                typing.get_type_hints(obj)
            elif inspect.isclass(obj):
                if is_dataclass(obj):
                    typing.get_type_hints(obj)
                for m in vars(obj).values():
                    if inspect.isfunction(m):
                        typing.get_type_hints(m)


def test_dev_only_files_never_ship():
    """Dev tooling (CLAUDE.md, .claude/ with the ponytail skills) is kept out of every release by .gitattributes."""
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    tar = subprocess.run(["git", "-C", str(REPO), "archive", "HEAD"], capture_output=True, check=True).stdout
    names = tarfile.open(fileobj=io.BytesIO(tar)).getnames()
    assert [n for n in names if n == "CLAUDE.md" or n.startswith(".claude/")] == []


def test_agent_home_has_only_production_skills():
    """The predictor's home holds exactly its own skills; nothing from dev tooling (ponytail) leaks in."""
    home = REPO / "agent_home"
    assert sorted(p.name for p in (home / ".claude" / "skills").iterdir()) == sorted(SKILL_NAMES)
    assert [p for p in home.rglob("*") if p.is_file() and "ponytail" in p.read_text(errors="ignore").lower()] == []
