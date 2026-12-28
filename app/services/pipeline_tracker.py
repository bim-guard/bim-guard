"""Placeholder for progress reporting. See spec 07.

Engines may call these functions at any time. Nothing is recorded yet.
"""

from contextlib import nullcontext
from typing import Any

GRAPH_ENGINE = "GRAPH-001"
DIGITAL_INSPECTOR_ENGINE = "DIGITAL-INSPECTOR"
INSPECTOR_RUN_KEY = "inspector"


def tracking(project_id: int, **options: Any) -> nullcontext:
    """Report on one task for the length of a ``with`` block."""
    return nullcontext()


def emit(engine: str, stage: str | None = None, **metrics: Any) -> None:
    """Report the current stage of an engine."""


def complete(engine: str, **metrics: Any) -> None:
    """Report that an engine finished."""


def fail(engine: str, reason: str) -> None:
    """Report that an engine failed."""
