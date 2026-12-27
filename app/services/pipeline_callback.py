"""Explicit progress callback adapter for decoupled compliance engines and workers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from app.services.pipeline_types import STAGE_NAMES, TOTAL_STAGES, Stage
from app.services.sse_bus import emit_event

if TYPE_CHECKING:
    from app.services.pipeline_tracker import EngineRun, PipelineTracker

DEFAULT_CALLBACK_RUN_KEY = "default"


class PipelineProgressCallback:
    """Explicit, thread-safe progress reporter bound to a specific project and engine.

    Enables decoupled compute kernels, services, and background workers to report
    progress without relying on ambient `contextvars`.
    """

    def __init__(
        self,
        project_id: int,
        code: str,
        *,
        run_key: str = DEFAULT_CALLBACK_RUN_KEY,
        label: str | None = None,
        total_stages: int = TOTAL_STAGES,
        auto_register: bool = True,
    ) -> None:
        from app.services.pipeline_tracker import ENGINES, register_engine

        self.project_id = project_id
        self.code = code
        self.run_key = run_key
        self.total_stages = total_stages
        if auto_register and code not in ENGINES:
            register_engine(code, label=label, run_key=run_key, total_stages=total_stages)

    def _get_run(self, tracker: "PipelineTracker") -> "EngineRun":
        run = tracker.run(self.code, auto_register=True)
        if self.total_stages != TOTAL_STAGES:
            run.total_stages = self.total_stages
        return run

    def stage(self, stage: Stage | int, name: Optional[str] = None, **metrics: Any) -> None:
        """Record stage transition and optional metrics."""
        from app.services.pipeline_tracker import tracker_for

        tracker = tracker_for(self.project_id, self.run_key)
        run = self._get_run(tracker)
        if isinstance(stage, Stage):
            run.stage(stage, **metrics)
            stage_val = stage.value
            stage_name = stage.label
        else:
            run.stage_custom(stage, name=name, **metrics)
            stage_val = int(stage)
            stage_name = name or STAGE_NAMES.get(stage_val, f"Stage {stage_val}")
        emit_event(
            event_type="stage_transition",
            source_module=self.code,
            project_id=self.project_id,
            payload={
                "stage": stage_val,
                "stage_name": stage_name,
                "metrics": metrics,
            },
        )

    def record(self, **metrics: Any) -> None:
        """Merge metric key-values."""
        from app.services.pipeline_tracker import tracker_for

        tracker = tracker_for(self.project_id, self.run_key)
        run = self._get_run(tracker)
        run.record(**metrics)
        emit_event(
            event_type="metric_increment",
            source_module=self.code,
            project_id=self.project_id,
            payload={"metrics": metrics},
        )

    def increment(self, **counters: int) -> None:
        """Increment integer counters atomically."""
        from app.services.pipeline_tracker import tracker_for

        tracker = tracker_for(self.project_id, self.run_key)
        run = self._get_run(tracker)
        run.increment(**counters)

    def complete(self, **metrics: Any) -> None:
        """Mark engine execution complete."""
        from app.services.pipeline_tracker import tracker_for

        tracker = tracker_for(self.project_id, self.run_key)
        run = self._get_run(tracker)
        run.complete(**metrics)
        emit_event(
            event_type="engine_complete",
            source_module=self.code,
            project_id=self.project_id,
            payload={"status": "complete", "metrics": metrics},
        )

    def fail(self, reason: str) -> None:
        """Mark engine execution failed with a reason."""
        from app.services.pipeline_tracker import tracker_for

        tracker = tracker_for(self.project_id, self.run_key)
        run = self._get_run(tracker)
        run.fail(reason)
        emit_event(
            event_type="engine_failed",
            source_module=self.code,
            project_id=self.project_id,
            payload={"status": "failed", "reason": reason},
        )

    def set_progress(self, percent: int, **metrics: Any) -> None:
        """Directly set progress percentage (0-100) and optional metrics."""
        from app.services.pipeline_tracker import tracker_for

        tracker = tracker_for(self.project_id, self.run_key)
        run = self._get_run(tracker)
        run.set_progress_percent(percent, **metrics)
        emit_event(
            event_type="progress_update",
            source_module=self.code,
            project_id=self.project_id,
            payload={"progress_percent": percent, "metrics": metrics},
        )

    def __call__(
        self,
        stage: Stage | int | None = None,
        *,
        progress_percent: int | None = None,
        error: str | None = None,
        complete: bool = False,
        **metrics: Any,
    ) -> None:
        """Unified callable adapter protocol for clean dependency injection."""
        if error is not None:
            self.fail(error)
        elif complete:
            self.complete(**metrics)
        else:
            if stage is not None:
                self.stage(stage, **metrics)
            elif metrics:
                self.record(**metrics)
            if progress_percent is not None:
                self.set_progress(progress_percent)


def create_progress_callback(
    project_id: int,
    code: str,
    *,
    run_key: str = DEFAULT_CALLBACK_RUN_KEY,
    label: str | None = None,
    total_stages: int = TOTAL_STAGES,
    auto_register: bool = True,
) -> PipelineProgressCallback:
    """Create an explicit PipelineProgressCallback for a project and engine."""
    return PipelineProgressCallback(
        project_id=project_id,
        code=code,
        run_key=run_key,
        label=label,
        total_stages=total_stages,
        auto_register=auto_register,
    )
