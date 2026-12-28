"""Verify entrypoints open no network sockets at import time (F8 / W3)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

_PROBE = """
import socket

def _blocked(*args, **kwargs):
    raise AssertionError(f"Network connection attempted at import time: {{args!r}}")

socket.socket.connect = _blocked
socket.socket.connect_ex = _blocked
socket.create_connection = _blocked

import {module}  # noqa: E402, F401
print("OK")
"""


@pytest.mark.parametrize(
    "module_name",
    [
        "app.main",
        "app.workers.arq_worker",
        "app.mcp_server",
    ],
)
def test_entrypoint_import_opens_no_sockets(module_name: str) -> None:
    """Importing API, worker, and MCP entrypoints must not attempt network I/O."""
    env = os.environ.copy()
    env["SUPABASE_URL"] = ""
    env["SUPABASE_KEY"] = ""
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE.format(module=module_name)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"{module_name} failed:\n{proc.stderr}\n{proc.stdout}"
    assert "OK" in proc.stdout
