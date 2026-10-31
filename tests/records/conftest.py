"""Fixtures for the knowledge builder's records tests: shared with tests/knowledge (kfixtures.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "knowledge"))

from kfixtures import kclock, kstate, kstore  # noqa: E402,F401  (pytest fixtures)
