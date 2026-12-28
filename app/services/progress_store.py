"""Unified ProgressStore abstraction for distributed (Redis Streams) and local progress."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable


@dataclass
class ProgressEventRecord:
    """Single ordered progress event with a stream ID for Last-Event-ID replay."""

    event_id: str
    event_type: str
    source_module: str
    project_id: int
    payload: dict[str, Any]
    timestamp: str = field(
        default_factory=lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


@runtime_checkable
class ProgressStore(Protocol):
    """Unified interface for run status snapshots and ordered event streams."""

    def save_snapshot(self, project_id: int, run_key: str, snapshot: dict[str, Any]) -> None: ...

    def get_snapshot(self, project_id: int, run_key: str) -> dict[str, Any] | None: ...

    def append_event(
        self,
        *,
        event_type: str,
        source_module: str,
        project_id: int,
        payload: dict[str, Any],
    ) -> ProgressEventRecord: ...

    def replay_events(
        self,
        project_id: int,
        *,
        after_id: str | None = None,
        limit: int = 100,
    ) -> list[ProgressEventRecord]: ...


class MemoryProgressStore:
    """In-memory ProgressStore for offline tests and single-process CLI runs."""

    def __init__(self, max_events: int = 5000) -> None:
        self._snapshots: dict[tuple[int, str], dict[str, Any]] = {}
        self._events: deque[ProgressEventRecord] = deque(maxlen=max_events)
        self._seq = 0
        self._lock = threading.Lock()

    def save_snapshot(self, project_id: int, run_key: str, snapshot: dict[str, Any]) -> None:
        with self._lock:
            self._snapshots[(project_id, run_key)] = dict(snapshot)

    def get_snapshot(self, project_id: int, run_key: str) -> dict[str, Any] | None:
        with self._lock:
            snap = self._snapshots.get((project_id, run_key))
            return dict(snap) if snap is not None else None

    def append_event(
        self,
        *,
        event_type: str,
        source_module: str,
        project_id: int,
        payload: dict[str, Any],
    ) -> ProgressEventRecord:
        with self._lock:
            self._seq += 1
            rec = ProgressEventRecord(
                event_id=f"{int(time.time() * 1000)}-{self._seq}",
                event_type=event_type,
                source_module=source_module,
                project_id=project_id,
                payload=dict(payload),
            )
            self._events.append(rec)
            return rec

    def replay_events(
        self,
        project_id: int,
        *,
        after_id: str | None = None,
        limit: int = 100,
    ) -> list[ProgressEventRecord]:
        with self._lock:
            items = [e for e in self._events if e.project_id == project_id]
            if after_id is not None:
                for idx, item in enumerate(items):
                    if item.event_id == after_id:
                        items = items[idx + 1 :]
                        break
            return items[-limit:]


class RedisStreamsProgressStore:
    """Redis-backed ProgressStore using hashes for snapshots and Streams for replay."""

    def __init__(self, redis_url: str, *, maxlen: int = 5000, ttl_seconds: int = 3600) -> None:
        import redis

        self._client = redis.Redis.from_url(redis_url, decode_responses=True)
        self._client.ping()
        self._maxlen = maxlen
        self._ttl_seconds = ttl_seconds

    @staticmethod
    def _snapshot_key(project_id: int) -> str:
        return f"bimguard:progress:snapshots:{project_id}"

    @staticmethod
    def _stream_key(project_id: int) -> str:
        return f"bimguard:progress:events:{project_id}"

    def save_snapshot(self, project_id: int, run_key: str, snapshot: dict[str, Any]) -> None:
        key = self._snapshot_key(project_id)
        self._client.hset(key, run_key, json.dumps(snapshot, default=str))
        self._client.expire(key, self._ttl_seconds)

    def get_snapshot(self, project_id: int, run_key: str) -> dict[str, Any] | None:
        raw = self._client.hget(self._snapshot_key(project_id), run_key)
        if not raw:
            return None
        return json.loads(raw)

    def append_event(
        self,
        *,
        event_type: str,
        source_module: str,
        project_id: int,
        payload: dict[str, Any],
    ) -> ProgressEventRecord:
        ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        stream_key = self._stream_key(project_id)
        event_id = self._client.xadd(
            stream_key,
            {
                "event_type": event_type,
                "source_module": source_module,
                "project_id": str(project_id),
                "payload": json.dumps(payload, default=str),
                "timestamp": ts,
            },
            maxlen=self._maxlen,
            approximate=True,
        )
        self._client.expire(stream_key, self._ttl_seconds)
        return ProgressEventRecord(
            event_id=str(event_id),
            event_type=event_type,
            source_module=source_module,
            project_id=project_id,
            payload=dict(payload),
            timestamp=ts,
        )

    def replay_events(
        self,
        project_id: int,
        *,
        after_id: str | None = None,
        limit: int = 100,
    ) -> list[ProgressEventRecord]:
        min_id = f"({after_id}" if after_id else "-"
        entries = self._client.xrange(self._stream_key(project_id), min=min_id, max="+", count=limit)
        records: list[ProgressEventRecord] = []
        for entry_id, fields in entries:
            records.append(
                ProgressEventRecord(
                    event_id=str(entry_id),
                    event_type=str(fields.get("event_type") or ""),
                    source_module=str(fields.get("source_module") or ""),
                    project_id=int(fields.get("project_id") or project_id),
                    payload=json.loads(fields.get("payload") or "{}"),
                    timestamp=str(fields.get("timestamp") or ""),
                )
            )
        return records


_DEFAULT_STORE: ProgressStore | None = None
_DEFAULT_STORE_URL: str | None = None


def get_progress_store() -> ProgressStore:
    """Return the configured ProgressStore.

    Uses MemoryProgressStore when REDIS_URL is unset, and RedisStreamsProgressStore
    when REDIS_URL is set (failing loudly if Redis is unreachable, never falling back).
    """
    global _DEFAULT_STORE, _DEFAULT_STORE_URL
    redis_url = os.getenv("REDIS_URL", "").strip()
    if _DEFAULT_STORE is not None and _DEFAULT_STORE_URL == redis_url:
        return _DEFAULT_STORE
    if redis_url:
        _DEFAULT_STORE = RedisStreamsProgressStore(redis_url)
    else:
        _DEFAULT_STORE = MemoryProgressStore()
    _DEFAULT_STORE_URL = redis_url
    return _DEFAULT_STORE
