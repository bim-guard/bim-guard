"""Core stage, status, and record types for the compliance engine pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any, Optional


class Stage(IntEnum):
    """One step of the pipeline, numbered as the API reports it.

    The values are the wire format's ``current_stage``: 1-based, so
    ``progress_percent`` reaches 100 only when the last stage is done rather
    than sitting a stage short of it.
    """

    VALIDATION = 1
    IFC_PARSING = 2
    ENGINE_EXECUTION = 3
    RISK_SCORING = 4
    REPORT_ASSEMBLY = 5
    EXPORT = 6

    @property
    def label(self) -> str:
        """Human-readable stage name, reported as ``stage_name``."""
        return STAGE_NAMES[self]


#: Display name per stage. Kept beside :class:`Stage` rather than derived from
#: the member name so wording can change without renaming the enum members the
#: engines reference.
STAGE_NAMES: dict["Stage", str] = {
    Stage.VALIDATION: "Validation",
    Stage.IFC_PARSING: "IFC Parsing",
    Stage.ENGINE_EXECUTION: "Engine Execution",
    Stage.RISK_SCORING: "Risk Scoring",
    Stage.REPORT_ASSEMBLY: "Report Assembly",
    Stage.EXPORT: "Export",
}

#: How many stages a run has. Reported on every engine so a client can compute
#: progress itself rather than having to trust ``progress_percent``.
TOTAL_STAGES: int = len(Stage)


class Status(str, Enum):
    """Lifecycle state of one engine within one project's run.

    A ``str`` enum so members serialise to the exact wire strings without a
    conversion step at the boundary.
    """

    PENDING = "pending"
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"
    NOT_IMPLEMENTED = "not_implemented"


@dataclass
class StageRecord:
    """A stage an engine has entered, and how long it lasted.

    Attributes:
        stage: The stage number, matching :class:`Stage`.
        name: The stage's display name.
        duration_seconds: Wall time in the stage. ``None`` while it is current.
    """

    stage: int
    name: str
    duration_seconds: Optional[float] = None

    def as_dict(self) -> dict[str, Any]:
        """Render for the API payload."""
        return {
            "stage": self.stage,
            "name": self.name,
            "duration_seconds": self.duration_seconds,
        }
