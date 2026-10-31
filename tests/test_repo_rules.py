"""Repo-wide rules (docs/DEV.md §4): no model ids or secrets, your tools unchanged, no order tool, contracts checked,
nothing needed is git-ignored, signatures resolve, dev files never ship, agent_home holds only its skills."""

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


def test_no_model_identifiers_or_secrets_and_your_tools_unchanged():
    texts = {p: p.read_text(encoding="utf-8", errors="replace") for p in repo_text_files()}
    assert [f"{p.relative_to(REPO)}: {m.group(0)}" for p, t in texts.items() for m in MODEL_ID.finditer(t)] == [], \
        "model ids belong in the admin config (GOLDPAPER_MODEL), never in the repo"
    assert [f"{p.relative_to(REPO)}: {m.group(0)[:12]}…" for p, t in texts.items() for m in SECRET.finditer(t)] == []
    for rel, digest in USER_TOOLS.items():
        assert hashlib.sha256((REPO / rel).read_bytes()).hexdigest() == digest, f"{rel} must not be rewritten"


def test_no_order_tool_anywhere():
    """Paper only: no tool, function or MCP name that places an order exists (PHASE1 Guardrails)."""
    from goldpaper.agent.gateway import allowed_tool_ids
    from goldpaper.knowledge.registries import PREDICTOR_TOOLS
    bad = re.compile(r"(paper_)?order|broker|place_|buy_now|sell_now|trade", re.I)
    assert not [n for n in PREDICTOR_TOOLS + allowed_tool_ids() if bad.search(n)]
    hits = []
    for p in (REPO / "src" / "goldpaper").rglob("*.py"):
        for m in re.finditer(r"^\s*(?:async\s+)?def\s+(\w+)|^\s*class\s+(\w+)", p.read_text(encoding="utf-8"), re.M):
            name = m.group(1) or m.group(2)
            if re.search(r"place_order|paper_order|submit_order|broker", name, re.I):
                hits.append(f"{p.relative_to(REPO)}: {name}")
    assert hits == []


def test_contract_checks_pass():
    r = subprocess.run([sys.executable, "-I", str(REPO / "tests/contract/check_contracts.py")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "all contract checks passed" in r.stdout


def test_gitignore_keeps_every_source_file():
    """An unanchored 'data/' would ignore src/goldpaper/data: checked against .gitignore in a throwaway repo."""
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
    """Every public annotation resolves in every goldpaper module (no typo'd names in signatures)."""
    for info in pkgutil.walk_packages(goldpaper.__path__, "goldpaper."):
        mod = importlib.import_module(info.name)
        for name, obj in vars(mod).items():
            if not name.startswith("_") and getattr(obj, "__module__", None) == info.name:
                for f in [obj] if inspect.isfunction(obj) else ([obj] * is_dataclass(obj) + [
                        m for m in vars(obj).values() if inspect.isfunction(m)]) if inspect.isclass(obj) else []:
                    typing.get_type_hints(f)


def test_dev_only_files_never_ship():
    """CLAUDE.md and .claude/ (the ponytail skills) stay out of every release (.gitattributes)."""
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    tar = subprocess.run(["git", "-C", str(REPO), "archive", "HEAD"], capture_output=True, check=True).stdout
    names = tarfile.open(fileobj=io.BytesIO(tar)).getnames()
    assert [n for n in names if n == "CLAUDE.md" or n.startswith(".claude/")] == []


def test_agent_home_has_only_production_skills():
    """Exactly the predictor's own skills; nothing from dev tooling (ponytail)."""
    home = REPO / "agent_home"
    assert sorted(p.name for p in (home / ".claude" / "skills").iterdir()) == sorted(SKILL_NAMES)
    for name in SKILL_NAMES:
        text = (home / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        assert front and re.search(rf"^name: {re.escape(name)}$", front.group(1), re.M), name
        assert re.search(r"^description: .{20,}$", front.group(1), re.M), name
    assert not any(re.search(r"^memory:", p.read_text(), re.M) for p in home.rglob("*.md")), \
        "agent files with memory: frontmatter are rejected"
    assert [p for p in home.rglob("*") if p.is_file() and "ponytail" in p.read_text(errors="ignore").lower()] == []
