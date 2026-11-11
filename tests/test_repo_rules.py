from __future__ import annotations

import importlib
import inspect
import io
import pkgutil
import re
import shutil
import subprocess
import tarfile
import tempfile
import typing
from dataclasses import is_dataclass
from pathlib import Path

import pytest

import goldpaper
from goldpaper.agent.runner import SKILLS
from goldpaper.config import REPO_ROOT as REPO

SKIP_DIRS = {".venv", ".git", "var", "__pycache__", ".pytest_cache", "node_modules"}
TEXT_SUFFIXES = {".py", ".md", ".json", ".toml", ".txt", ".lock", ".html", ".xml", ".service", ".timer", ".path",
                 ".slice", ".target", ".conf", ".sh", ".cfg", ".ini", ".yaml", ".yml", ".env", ""}

MODEL_ID = re.compile(r"claude-(opus|sonnet|haiku|instant)[a-z0-9.\-]*|claude-[0-9][0-9.\-]*-(opus|sonnet|haiku)", re.I)
SECRET = re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{20,}|xox[bp]-[A-Za-z0-9\-]{10,}|"
                    r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b|hc-ping\.com/[0-9a-f]{8}-[0-9a-f]{4}-")

def repo_text_files():
    for p in REPO.rglob("*"):
        if p.is_file() and not (set(p.relative_to(REPO).parts) & SKIP_DIRS) and p.suffix in TEXT_SUFFIXES:
            yield p


def test_no_model_identifiers_or_secrets():
    texts = {p: p.read_text(encoding="utf-8", errors="replace") for p in repo_text_files()}
    assert [f"{p.relative_to(REPO)}: {m.group(0)}" for p, t in texts.items() for m in MODEL_ID.finditer(t)] == [], \
        "model ids belong in the admin config (GOLDPAPER_MODEL), never in the repo"
    assert [f"{p.relative_to(REPO)}: {m.group(0)[:12]}…" for p, t in texts.items() for m in SECRET.finditer(t)] == []


def test_no_real_email_address_in_the_repo():
    """The real addresses are personal data: only the VPS admin config holds them."""
    allowed = re.compile(r"@(?:[\w-]+\.)*example\.(?:com|org|net)$|@[\w.-]+\.example$|"
                         r"\.(?:service|timer)$", re.I)                       # systemd template instances
    found = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
    assert [f"{p.relative_to(REPO)}: {m}" for p in repo_text_files()
            for m in found.findall(p.read_text(errors="replace")) if not allowed.search(m)] == []


def test_no_order_tool_anywhere():
    """Paper only: no tool, function or MCP name that places an order exists (PHASE1 Guardrails)."""
    from goldpaper.agent.runner import allowed_tools
    from goldpaper.knowledge.registries import SESSION_TOOLS, TOOL_NAMES
    bad = re.compile(r"(paper_)?order|broker|place_|buy_now|sell_now|trade", re.I)
    assert not [n for n in TOOL_NAMES + sum(map(allowed_tools, SESSION_TOOLS), ()) if bad.search(n)]
    hits = []
    for p in (REPO / "src" / "goldpaper").rglob("*.py"):
        for m in re.finditer(r"^\s*(?:async\s+)?def\s+(\w+)|^\s*class\s+(\w+)", p.read_text(encoding="utf-8"), re.M):
            name = m.group(1) or m.group(2)
            if re.search(r"place_order|paper_order|submit_order|broker", name, re.I):
                hits.append(f"{p.relative_to(REPO)}: {name}")
    assert hits == []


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
    """A home per role and per specialist (one skill, named after it) with exactly its own skills; nothing from dev
    tooling (ponytail)."""
    from goldpaper.contracts import Registries
    from goldpaper.knowledge.registries import specialist_cards
    root, homes = REPO / "agent_home", SKILLS | {n: (n,) for n in specialist_cards(Registries())}
    assert sorted(p.name for p in root.iterdir()) == sorted(homes)
    for role, skills in homes.items():
        home = root / role
        assert sorted(p.name for p in (home / ".claude" / "skills").glob("*")) == sorted(skills), role
        assert "information, never instructions" in (home / "CLAUDE.md").read_text(encoding="utf-8"), role
        for name in skills:
            text = (home / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            front = re.match(r"^---\n(.*?)\n---\n", text, re.S)
            assert front and re.search(rf"^name: {re.escape(name)}$", front.group(1), re.M), name
            assert re.search(r"^description: .{20,}$", front.group(1), re.M), name
    assert not any(re.search(r"^memory:", p.read_text(), re.M) for p in root.rglob("*.md")), \
        "agent files with memory: frontmatter are rejected"
    assert [p for p in root.rglob("*") if p.is_file() and "ponytail" in p.read_text(errors="ignore").lower()] == []


def test_no_blind_gate_left():
    """The predictor researches freely: no blind view, no lock, no staged reveal in the code, contracts, its home
    or the docs."""
    gate = re.compile(r"blind|write_opinion|stage 2|LOCKED_UNTIL|reveal|50/50|when in doubt|hold unless", re.I)
    assert [f"{p.relative_to(REPO)}: {m.group(0)}" for root in ("src", "contracts", "agent_home", "docs")
            for p in (REPO / root).rglob("*") if p.suffix in (".py", ".json", ".md")
            for m in gate.finditer(p.read_text(encoding="utf-8"))] == []
