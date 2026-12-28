"""Progress of the background job that attaches a project's uploaded models.

Kept in the shared progress store, because production runs several workers and the
one that answers a progress request is rarely the one that runs the job. With a
store per worker, a rejected upload looked like a finished one.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from app.services.progress_store import get_progress_store

_RUN_KEY = "model-attach"


@dataclass
class AttachStatus:
    """Progress of one project's running, or last finished, attach job."""

    total: int
    attached: int = 0
    done: bool = False
    error: str | None = None
    warning: str | None = None


def start(project_id: int, total: int) -> None:
    """Record that a new job began. It replaces the project's previous one."""
    _save(project_id, AttachStatus(total=total))


def update(project_id: int, **changes: object) -> None:
    """Change some fields of the project's current job."""
    job = get(project_id)
    if job is not None:
        _save(project_id, AttachStatus(**(asdict(job) | changes)))


def get(project_id: int) -> AttachStatus | None:
    """Return the project's last job, or ``None`` if none is on record."""
    snapshot = get_progress_store().get_snapshot(project_id, _RUN_KEY)
    return AttachStatus(**snapshot) if snapshot else None


def _save(project_id: int, job: AttachStatus) -> None:
    get_progress_store().save_snapshot(project_id, _RUN_KEY, asdict(job))
