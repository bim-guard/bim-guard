"""ARQ async worker entrypoint for BIM-Guard background compute.

Offloads CPU/memory-intensive IFC parsing, intermediate cache warming,
and architectural compliance runs from FastAPI request handlers.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from app.logging_config import get_logger
from app.services.ifc_cache import CachedEntity, IntermediateIFCCache

logger = get_logger(__name__)


def parse_redis_settings() -> Any:
    """Build ARQ RedisSettings from ``REDIS_URL`` (default ``redis://redis:6379/0``)."""
    from arq.connections import RedisSettings

    redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
    return RedisSettings.from_dsn(redis_url)


async def run_arch_analysis_job(
    ctx: dict[str, Any],
    *,
    project_id: int,
    rule_folder: str | list[str] = "",
    rule_folders: list[str] | None = None,
    created_by: str | None = None,
    created_by_email: str | None = None,
) -> dict[str, Any]:
    """Execute synchronous architectural compliance analysis off the event loop."""
    from app.bootstrap import get_container

    effective_folder: str | list[str] = (
        rule_folder if rule_folder else (rule_folders if rule_folders is not None else "")
    )
    logger.info("Starting background arch analysis job project_id=%s", project_id)
    container = get_container()
    result = await asyncio.to_thread(
        container.arch_analysis_service.run_analysis,
        project_id=project_id,
        rule_folder=effective_folder,
        created_by=created_by,
        created_by_email=created_by_email,
    )
    return {
        "project_id": project_id,
        "status": "completed",
        "issue_count": len(getattr(result, "issues", []) or []),
    }


async def warm_ifc_cache_job(
    ctx: dict[str, Any],
    *,
    model_sha256: str,
    schema_version: str,
    entities: list[dict[str, Any]],
) -> dict[str, Any]:
    """Populate the IFCX-ready intermediate DuckDB cache for a parsed model."""
    cache = IntermediateIFCCache()
    try:
        cached = [
            CachedEntity(
                guid=str(item.get("guid", "")),
                ifc_class=str(item.get("ifc_class", "")),
                name=str(item.get("name", "")),
                storey=str(item.get("storey", "")),
                components=dict(item.get("components") or {}),
            )
            for item in entities
        ]
        count = cache.put_model(model_sha256, schema_version, cached)
        return {"model_sha256": model_sha256, "cached_entities": count}
    finally:
        cache.close()


class WorkerSettings:
    """ARQ worker configuration (`arq app.workers.arq_worker.WorkerSettings`)."""

    functions = [run_arch_analysis_job, warm_ifc_cache_job]
    redis_settings = parse_redis_settings()
    max_jobs = int(os.getenv("BIM_GUARD_WORKER_MAX_JOBS", "4"))
    job_timeout = int(os.getenv("BIM_GUARD_WORKER_TIMEOUT_S", "600"))
