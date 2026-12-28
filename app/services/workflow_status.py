"""Placeholder for a project's overall task status. See spec 07."""

from datetime import UTC, datetime
from typing import Any


def status_snapshot(project_id: int) -> dict[str, Any]:
    """Return the project's status. It is always idle until progress reporting is rebuilt."""
    return {
        "project_id": project_id,
        "status": "idle",
        "run_key": "default",
        "engines": {},
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
