"""ops tests run on the real store (kfixtures.KStore); this adds a stand-in for the writer's socket."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest


@pytest.fixture
def writer_socket(settings):
    """A listening Unix socket at settings.writer_socket (the writer service stand-in)."""
    path = Path(settings.writer_socket)
    path.parent.mkdir(parents=True, exist_ok=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))
    s.listen(4)
    yield s
    s.close()
    path.unlink(missing_ok=True)
