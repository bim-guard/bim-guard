"""Thread-safe SSE event bus for live pipeline progress streaming."""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable

from app.logging_config import get_logger
from app.services.progress_store import get_progress_store

logger = get_logger(__name__)


@dataclass
class PipelineEvent:
    """Event payload emitted during pipeline execution."""

    event_type: str
    source_module: str
    project_id: int
    payload: dict[str, Any]
    timestamp: str = field(
        default_factory=lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    event_id: str | None = None


_EVENT_SUBSCRIBERS: list[Callable[[PipelineEvent], None]] = []
#: Bounded so a long-lived worker does not accumulate every event it has ever
#: emitted; the oldest events fall off once the cap is reached.
_EVENT_HISTORY_MAX = 5000
_EVENT_HISTORY: deque[PipelineEvent] = deque(maxlen=_EVENT_HISTORY_MAX)


def subscribe_event(handler: Callable[[PipelineEvent], None]) -> None:
    """Register a callback for pipeline events."""
    if handler not in _EVENT_SUBSCRIBERS:
        _EVENT_SUBSCRIBERS.append(handler)


def unsubscribe_event(handler: Callable[[PipelineEvent], None]) -> None:
    """Remove a registered pipeline event callback."""
    if handler in _EVENT_SUBSCRIBERS:
        _EVENT_SUBSCRIBERS.remove(handler)


def emit_event(
    event_type: str, source_module: str, project_id: int, payload: dict[str, Any]
) -> PipelineEvent:
    """Publish an event to all active pipeline subscribers."""
    record = get_progress_store().append_event(
        event_type=event_type,
        source_module=source_module,
        project_id=project_id,
        payload=payload,
    )
    event = PipelineEvent(
        event_type=event_type,
        source_module=source_module,
        project_id=project_id,
        payload=payload,
        timestamp=record.timestamp,
        event_id=record.event_id,
    )
    _EVENT_HISTORY.append(event)
    for subscriber in list(_EVENT_SUBSCRIBERS):
        try:
            subscriber(event)
        except Exception as exc:
            logger.warning("Error in event subscriber %r: %s", subscriber, exc)
    return event


def get_event_history(
    project_id: int | None = None,
    *,
    after_id: str | None = None,
) -> list[PipelineEvent]:
    """Return historical pipeline events (from ProgressStore when project_id is set)."""
    if project_id is None:
        return list(_EVENT_HISTORY)
    records = get_progress_store().replay_events(project_id, after_id=after_id, limit=5000)
    if records or after_id is not None:
        return [
            PipelineEvent(
                event_type=r.event_type,
                source_module=r.source_module,
                project_id=r.project_id,
                payload=r.payload,
                timestamp=r.timestamp,
                event_id=r.event_id,
            )
            for r in records
        ]
    return [event for event in _EVENT_HISTORY if event.project_id == project_id]


class EventBroadcaster:
    """Thread-safe bridge between synchronous engine emits and async SSE queues."""

    def __init__(self) -> None:
        # Each queue remembers the event loop that owns it: engines emit from
        # worker threads, and asyncio.Queue is not thread-safe, so a put has to
        # be scheduled onto the owning loop or the waiting reader may not wake.
        self._subscribers: dict[int, dict[asyncio.Queue, asyncio.AbstractEventLoop | None]] = {}
        self._lock = threading.Lock()

    def subscribe(self, project_id: int) -> asyncio.Queue:
        """Register an asyncio.Queue to receive events for project_id."""
        q: asyncio.Queue = asyncio.Queue()
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._lock:
            self._subscribers.setdefault(project_id, {})[q] = loop
        return q

    def unsubscribe(self, project_id: int, q: asyncio.Queue) -> None:
        """Remove a previously registered asyncio.Queue."""
        with self._lock:
            if project_id in self._subscribers:
                self._subscribers[project_id].pop(q, None)
                if not self._subscribers[project_id]:
                    del self._subscribers[project_id]

    def broadcast(self, event: PipelineEvent) -> None:
        """Forward an event to all subscribed queues for this project."""
        with self._lock:
            queues = list(self._subscribers.get(event.project_id, {}).items())
        for q, loop in queues:
            try:
                if loop is None or loop.is_closed():
                    q.put_nowait(event)
                    continue
                try:
                    on_loop = asyncio.get_running_loop() is loop
                except RuntimeError:
                    on_loop = False
                if on_loop:
                    q.put_nowait(event)
                else:
                    loop.call_soon_threadsafe(q.put_nowait, event)
            except Exception:
                pass


EVENT_BROADCASTER = EventBroadcaster()
subscribe_event(EVENT_BROADCASTER.broadcast)


def subscribe_async(project_id: int) -> asyncio.Queue:
    """Subscribe to live pipeline events for project_id using an asyncio Queue."""
    return EVENT_BROADCASTER.subscribe(project_id)


def unsubscribe_async(project_id: int, q: asyncio.Queue) -> None:
    """Unsubscribe an asyncio Queue from project_id pipeline events."""
    EVENT_BROADCASTER.unsubscribe(project_id, q)
