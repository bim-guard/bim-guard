from contextlib import nullcontext
from typing import Any

GRAPH_ENGINE = "GRAPH-001"


def tracking(project_id: int, **options: Any) -> nullcontext:
    """Report on one task for the length of a ``with`` block."""
    return nullcontext()


def emit(engine: str, stage: str | None = None, **metrics: Any) -> None:
    """Report the current stage of an engine."""


def complete(engine: str, **metrics: Any) -> None:
    """Report that an engine finished."""


def fail(engine: str, reason: str) -> None:
    """Report that an engine failed."""
