"""Fixtures for the knowledge builder's tests: the real store and a run rig (tests/knowledge/kfixtures.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kfixtures import kclock, kstate, kstore  # noqa: E402,F401  (pytest fixtures)
