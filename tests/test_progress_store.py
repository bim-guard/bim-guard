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



@pytest.mark.skip(reason="Waiting for spec 07")
def test_sse_bus_and_tracker_use_progress_store_replay() -> None:
    from app.services import pipeline_tracker as pt
    from app.services import sse_bus

    store = get_progress_store()
    ev1 = sse_bus.emit_event("stage_transition", "ARCH-001", 8101, {"stage": 1})
    ev2 = sse_bus.emit_event("engine_complete", "ARCH-001", 8101, {"status": "complete"})
    assert ev1.event_id is not None
    assert ev2.event_id is not None

    replayed = sse_bus.get_event_history(8101, after_id=ev1.event_id)
    assert [e.event_id for e in replayed] == [ev2.event_id]

    store.save_snapshot(
        8102,
        "merged",
        {
            "project_id": 8102,
            "run_key": "default",
            "timestamp": "2026-12-28T00:00:00Z",
            "engines": {"ARCH-001": {"status": "running", "progress_percent": 50}},
        },
    )
    snap = pt.merged_snapshot(8102)
    assert snap["engines"]["ARCH-001"]["progress_percent"] == 50


def test_sse_endpoint_replays_after_last_event_id(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app.api import events as events_api
    from app.main import app
    from app.services import sse_bus

    monkeypatch.setattr(
        events_api,
        "require_project_access",
        lambda project_id, *_args, **_kwargs: {"id": project_id, "name": "Demo"},
    )

    ev1 = sse_bus.emit_event("stage_transition", "ARCH-001", 8103, {"stage": 1})
    ev2 = sse_bus.emit_event("engine_complete", "ARCH-001", 8103, {"status": "complete"})
    assert ev1.event_id and ev2.event_id

    client = TestClient(app)
    resp = client.get(
        "/api/events/8103?max_events=2",
        headers={"Last-Event-ID": ev1.event_id},
    )
    assert resp.status_code == 200
    assert f"id: {ev2.event_id}" in resp.text
    assert '"engine_complete"' in resp.text
