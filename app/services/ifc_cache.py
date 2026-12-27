"""IFCX-ready intermediate IFC cache backed by DuckDB.

Stores pre-parsed IFC entities using an Entity-Component-System (ECS) /
layered JSON representation keyed by model SHA-256 rather than STEP line
numbers, so subsequent compliance re-runs execute in milliseconds and the
cache schema remains compatible with buildingSMART IFCX (IFC5).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb


@dataclass(frozen=True)
class CachedEntity:
    """One entity-component record independent of STEP line numbers."""

    guid: str
    ifc_class: str
    name: str = ""
    storey: str = ""
    components: dict[str, Any] = field(default_factory=dict)


class IntermediateIFCCache:
    """DuckDB-backed intermediate representation cache for parsed IFC/IFCX models."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        resolved = db_path or os.getenv("BIM_GUARD_IFC_CACHE_DB", "data/cache/ifc_cache.duckdb")
        self._db_path = str(resolved)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = duckdb.connect(self._db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ifc_model_snapshots (
                model_sha256 VARCHAR PRIMARY KEY,
                schema_version VARCHAR NOT NULL,
                entity_count INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ifc_entity_components (
                model_sha256 VARCHAR NOT NULL,
                guid VARCHAR NOT NULL,
                ifc_class VARCHAR NOT NULL,
                name VARCHAR NOT NULL DEFAULT '',
                storey VARCHAR NOT NULL DEFAULT '',
                components_json VARCHAR NOT NULL,
                PRIMARY KEY (model_sha256, guid)
            )
            """
        )

    def has_model(self, model_sha256: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM ifc_model_snapshots WHERE model_sha256 = ?",
            [model_sha256],
        ).fetchone()
        return row is not None

    def put_model(
        self,
        model_sha256: str,
        schema_version: str,
        entities: list[CachedEntity],
    ) -> int:
        """Persist entity-component records for a model SHA-256 (idempotent replace)."""
        self._conn.execute("BEGIN TRANSACTION")
        try:
            self._conn.execute(
                "DELETE FROM ifc_entity_components WHERE model_sha256 = ?",
                [model_sha256],
            )
            self._conn.execute(
                "DELETE FROM ifc_model_snapshots WHERE model_sha256 = ?",
                [model_sha256],
            )
            self._conn.execute(
                "INSERT INTO ifc_model_snapshots (model_sha256, schema_version, entity_count) VALUES (?, ?, ?)",
                [model_sha256, schema_version, len(entities)],
            )
            if entities:
                rows = [
                    (
                        model_sha256,
                        e.guid,
                        e.ifc_class,
                        e.name,
                        e.storey,
                        json.dumps(e.components, sort_keys=True),
                    )
                    for e in entities
                ]
                self._conn.executemany(
                    "INSERT INTO ifc_entity_components (model_sha256, guid, ifc_class, name, storey, components_json) VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return len(entities)

    def query_entities(
        self,
        model_sha256: str,
        *,
        ifc_class: str | None = None,
    ) -> list[CachedEntity]:
        """Fetch cached entities for a model, optionally filtered by IFC class."""
        if ifc_class:
            rows = self._conn.execute(
                "SELECT guid, ifc_class, name, storey, components_json FROM ifc_entity_components WHERE model_sha256 = ? AND ifc_class = ?",
                [model_sha256, ifc_class],
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT guid, ifc_class, name, storey, components_json FROM ifc_entity_components WHERE model_sha256 = ?",
                [model_sha256],
            ).fetchall()

        return [
            CachedEntity(
                guid=r[0],
                ifc_class=r[1],
                name=r[2],
                storey=r[3],
                components=json.loads(r[4]),
            )
            for r in rows
        ]

    def invalidate(self, model_sha256: str) -> None:
        self._conn.execute("DELETE FROM ifc_entity_components WHERE model_sha256 = ?", [model_sha256])
        self._conn.execute("DELETE FROM ifc_model_snapshots WHERE model_sha256 = ?", [model_sha256])

    def close(self) -> None:
        self._conn.close()
