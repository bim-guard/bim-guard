"""Tests for W2 ProgressStore (Memory + fail-loud Redis selection + Last-Event-ID replay)."""

from __future__ import annotations

import pytest

from app.services import progress_store
from app.services.progress_store import MemoryProgressStore, get_progress_store


def test_memory_progress_store_snapshot_and_last_event_id_replay() -> None:
    """MemoryProgressStore supports snapshot persistence and Last-Event-ID replay."""
    store = MemoryProgressStore()
    store.save_snapshot(7, "default", {"status": "running", "percent": 40})
    assert store.get_snapshot(7, "default") == {"status": "running", "percent": 40}

    e1 = store.append_event(
        event_type="stage_transition",
        source_module="GRAPH-001",
        project_id=7,
        payload={"stage": 1},
    )
    e2 = store.append_event(
        event_type="stage_transition",
        source_module="GRAPH-001",
        project_id=7,
        payload={"stage": 2},
    )
    e3 = store.append_event(
        event_type="engine_complete",
        source_module="GRAPH-001",
        project_id=7,
        payload={"status": "complete"},
    )

    replayed = store.replay_events(7, after_id=e1.event_id)
    assert [e.event_id for e in replayed] == [e2.event_id, e3.event_id]


def test_get_progress_store_fails_loudly_when_redis_unreachable(monkeypatch) -> None:
    """W2: When REDIS_URL is set but unreachable, raise instead of falling back."""
    monkeypatch.setattr(progress_store, "_DEFAULT_STORE", None)
    monkeypatch.setattr(progress_store, "_DEFAULT_STORE_URL", None)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:63999/0")

    with pytest.raises(Exception):
        get_progress_store()
