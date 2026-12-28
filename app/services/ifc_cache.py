"""IFCX-ready intermediate IFC cache backed by immutable per-model Parquet files.

Stores pre-parsed IFC entities using an Entity-Component-System (ECS) /
layered JSON representation keyed by model SHA-256 rather than STEP line
numbers. Each model is written atomically to its own ``{model_sha256}.parquet``
and ``{model_sha256}.meta.json`` file so concurrent API and ARQ worker processes
never contend on a single DuckDB write lock.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
    """Per-model immutable Parquet intermediate cache queried via ephemeral DuckDB."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        resolved = db_path or os.getenv("BIM_GUARD_IFC_CACHE_DIR") or os.getenv(
            "BIM_GUARD_IFC_CACHE_DB", "data/cache/ifc_parquet"
        )
        raw = str(resolved)
        if raw == ":memory:":
            self._temp_dir = tempfile.TemporaryDirectory(prefix="bimguard-ifc-cache-")
            self._cache_dir = Path(self._temp_dir.name)
        else:
            p = Path(raw)
            self._cache_dir = p.with_suffix("") if p.suffix == ".duckdb" else p
            self._cache_dir.mkdir(parents=True, exist_ok=True)

    def _parquet_path(self, model_sha256: str) -> Path:
        safe = Path(model_sha256).name
        return self._cache_dir / f"{safe}.parquet"

    def _meta_path(self, model_sha256: str) -> Path:
        safe = Path(model_sha256).name
        return self._cache_dir / f"{safe}.meta.json"

    def has_model(self, model_sha256: str) -> bool:
        return self._parquet_path(model_sha256).is_file()

    def put_model(
        self,
        model_sha256: str,
        schema_version: str,
        entities: list[CachedEntity],
    ) -> int:
        """Persist entity-component records for a model SHA-256 atomically."""
        parquet_dest = self._parquet_path(model_sha256)
        meta_dest = self._meta_path(model_sha256)
        tmp_parquet = parquet_dest.with_suffix(f".parquet.tmp.{os.getpid()}")
        tmp_meta = meta_dest.with_suffix(f".meta.json.tmp.{os.getpid()}")

        conn = duckdb.connect(":memory:")
        try:
            conn.execute(
                """
                CREATE TABLE entities (
                    guid VARCHAR NOT NULL,
                    ifc_class VARCHAR NOT NULL,
                    name VARCHAR NOT NULL,
                    storey VARCHAR NOT NULL,
                    components_json VARCHAR NOT NULL
                )
                """
            )
            if entities:
                rows = [
                    (
                        e.guid,
                        e.ifc_class,
                        e.name,
                        e.storey,
                        json.dumps(e.components, sort_keys=True),
                    )
                    for e in entities
                ]
                conn.executemany("INSERT INTO entities VALUES (?, ?, ?, ?, ?)", rows)
            quoted = str(tmp_parquet).replace("'", "''")
            conn.execute(f"COPY entities TO '{quoted}' (FORMAT PARQUET)")
        finally:
            conn.close()

        os.replace(tmp_parquet, parquet_dest)
        tmp_meta.write_text(
            json.dumps(
                {
                    "model_sha256": model_sha256,
                    "schema_version": schema_version,
                    "entity_count": len(entities),
                    "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            ),
            encoding="utf-8",
        )
        os.replace(tmp_meta, meta_dest)
        return len(entities)

    def query_entities(
        self,
        model_sha256: str,
        *,
        ifc_class: str | None = None,
    ) -> list[CachedEntity]:
        """Fetch cached entities for a model, optionally filtered by IFC class."""
        parquet_path = self._parquet_path(model_sha256)
        if not parquet_path.is_file():
            return []

        conn = duckdb.connect(":memory:")
        try:
            if ifc_class:
                rows = conn.execute(
                    "SELECT guid, ifc_class, name, storey, components_json "
                    "FROM read_parquet(?) WHERE ifc_class = ?",
                    [str(parquet_path), ifc_class],
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT guid, ifc_class, name, storey, components_json "
                    "FROM read_parquet(?)",
                    [str(parquet_path)],
                ).fetchall()
        finally:
            conn.close()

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
        self._parquet_path(model_sha256).unlink(missing_ok=True)
        self._meta_path(model_sha256).unlink(missing_ok=True)

    def close(self) -> None:
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None
