"""Sub-router for async ARQ background analysis job enqueueing and polling."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.api.analyze import get_authorized_project_for_analyze
from app.api.projects import ProjectAccessChecker, get_project_access_checker
from app.auth import CurrentUser, get_current_user
from app.logging_config import get_logger
from app.workers.arq_worker import parse_redis_settings

logger = get_logger(__name__)

router = APIRouter()

_ARQ_POOL: Any = None
_ARQ_POOL_LOCK = asyncio.Lock()


async def _get_arq_pool() -> Any:
    """Return a shared ARQ Redis pool per process."""
    global _ARQ_POOL
    if _ARQ_POOL is not None:
        return _ARQ_POOL
    async with _ARQ_POOL_LOCK:
        if _ARQ_POOL is None:
            from arq import create_pool

            _ARQ_POOL = await create_pool(parse_redis_settings())
        return _ARQ_POOL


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
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    payload: Optional[AnalyzeJobEnqueueRequest] = None,
) -> AnalyzeJobStatusResponse:
    """Enqueue ``run_arch_analysis_job`` to Redis/ARQ and return the job ID."""
    try:
        pool = await _get_arq_pool()
    except Exception as exc:
        logger.warning("ARQ Redis pool unavailable: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background worker queue (Redis) is unavailable.",
        ) from exc

    job = await pool.enqueue_job(
        "run_arch_analysis_job",
        project_id=int(project["id"]),
        rule_folder=(payload.rule_folders if payload and payload.rule_folders else ""),
        created_by=current_user.id,
        created_by_email=current_user.email,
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


@router.get(
    "/jobs/{job_id}",
    response_model=AnalyzeJobStatusResponse,
    summary="Poll status/result of an enqueued ARQ analysis job",
)
async def get_analysis_job_status(
    job_id: str,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    checker: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
) -> AnalyzeJobStatusResponse:
    """Return current ARQ job status and result when authorized for the job's project."""
    from arq.jobs import Job

    try:
        pool = await _get_arq_pool()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background worker queue (Redis) is unavailable.",
        ) from exc

    job = Job(job_id, pool)
    job_status = await job.status()
    info = await job.info()
    if info is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Analysis job not found.",
        )

    result_payload = info.result if getattr(info, "success", False) else None
    job_kwargs = getattr(info, "kwargs", None) or {}
    project_id = (
        result_payload.get("project_id")
        if isinstance(result_payload, dict) and result_payload.get("project_id") is not None
        else job_kwargs.get("project_id")
    )
    if project_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Analysis job not found.",
        )

    try:
        checker.ensure(current_user, int(project_id), permission="projects.read")
    except HTTPException as exc:
        if exc.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Analysis job not found.",
            ) from exc
        raise

    return AnalyzeJobStatusResponse(
        job_id=job_id,
        project_id=int(project_id),
        status=str(job_status.value if hasattr(job_status, "value") else job_status),
        result=result_payload if isinstance(result_payload, dict) else None,
    )
