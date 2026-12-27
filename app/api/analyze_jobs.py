"""Sub-router for async ARQ background analysis job enqueueing and polling."""

from __future__ import annotations

from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.api.analyze import get_authorized_project_for_analyze
from app.logging_config import get_logger
from app.workers.arq_worker import parse_redis_settings

logger = get_logger(__name__)

router = APIRouter()


class AnalyzeJobEnqueueRequest(BaseModel):
    """Payload for enqueueing an async compliance analysis job."""

    rule_folders: Optional[list[str]] = None


class AnalyzeJobStatusResponse(BaseModel):
    """Status snapshot of an ARQ compliance analysis job."""

    job_id: str
    project_id: Optional[int] = None
    status: str
    result: Optional[dict[str, Any]] = None


@router.post(
    "/jobs/{project_id}",
    response_model=AnalyzeJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Enqueue an architectural compliance analysis job on the ARQ worker pool",
)
async def enqueue_analysis_job(
    project: Annotated[dict, Depends(get_authorized_project_for_analyze)],
    payload: Optional[AnalyzeJobEnqueueRequest] = None,
) -> AnalyzeJobStatusResponse:
    """Enqueue ``run_arch_analysis_job`` to Redis/ARQ and return the job ID."""
    from arq import create_pool

    try:
        pool = await create_pool(parse_redis_settings())
    except Exception as exc:
        logger.warning("ARQ Redis pool unavailable: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background worker queue (Redis) is unavailable.",
        ) from exc

    try:
        job = await pool.enqueue_job(
            "run_arch_analysis_job",
            project_id=int(project["id"]),
            rule_folders=payload.rule_folders if payload else None,
        )
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Failed to enqueue background analysis job.",
            )
        return AnalyzeJobStatusResponse(
            job_id=job.job_id,
            project_id=int(project["id"]),
            status="queued",
        )
    finally:
        await pool.close()


@router.get(
    "/jobs/{job_id}",
    response_model=AnalyzeJobStatusResponse,
    summary="Poll status/result of an enqueued ARQ analysis job",
)
async def get_analysis_job_status(job_id: str) -> AnalyzeJobStatusResponse:
    """Return current ARQ job status and result when completed."""
    from arq import create_pool
    from arq.jobs import Job

    try:
        pool = await create_pool(parse_redis_settings())
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background worker queue (Redis) is unavailable.",
        ) from exc

    try:
        job = Job(job_id, pool)
        job_status = await job.status()
        info = await job.info()
        result_payload = info.result if info and getattr(info, "success", False) else None
        return AnalyzeJobStatusResponse(
            job_id=job_id,
            project_id=(
                result_payload.get("project_id")
                if isinstance(result_payload, dict)
                else None
            ),
            status=str(job_status.value if hasattr(job_status, "value") else job_status),
            result=result_payload if isinstance(result_payload, dict) else None,
        )
    finally:
        await pool.close()
