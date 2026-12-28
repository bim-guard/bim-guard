"""Tests for ARQ worker job execution (F3) and job status authorization (F10)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.projects import get_project_access_checker
from app.auth import CurrentUser, get_current_user
from app.main import app
from app.workers.arq_worker import run_arch_analysis_job


def test_run_arch_analysis_job_calls_sync_run_analysis_with_rule_folder() -> None:
    """F3: run_arch_analysis_job runs synchronous run_analysis off-thread with rule_folder."""
    called: dict = {}

    def _fake_run_analysis(*, project_id: int, rule_folder="", created_by=None, created_by_email=None):
        called["project_id"] = project_id
        called["rule_folder"] = rule_folder
        called["created_by"] = created_by
        return SimpleNamespace(issues=[{"id": 1}, {"id": 2}])

    fake_container = SimpleNamespace(
        arch_analysis_service=SimpleNamespace(run_analysis=_fake_run_analysis)
    )
    with patch("app.bootstrap.get_container", return_value=fake_container):
        out = asyncio.run(
            run_arch_analysis_job(
                {},
                project_id=42,
                rule_folders=["BUILDING-CODE-PART9"],
                created_by="user-1",
            )
        )

    assert called == {
        "project_id": 42,
        "rule_folder": ["BUILDING-CODE-PART9"],
        "created_by": "user-1",
    }
    assert out == {"project_id": 42, "status": "completed", "issue_count": 2}


def test_get_analysis_job_status_requires_auth() -> None:
    """F10: GET /api/analyze/jobs/{job_id} returns 401 before touching Redis."""
    saved = app.dependency_overrides.copy()
    app.dependency_overrides.clear()
    try:
        client = TestClient(app)
        resp = client.get("/api/analyze/jobs/job-123")
        assert resp.status_code == 401
    finally:
        app.dependency_overrides.update(saved)


def test_get_analysis_job_status_hides_unauthorized_project_with_404() -> None:
    """F10 / W2: Unauthorized project returns 404; authorized project returns 200."""
    fake_user = CurrentUser(id="user-1", email="u@example.com", claims={})
    fake_checker = MagicMock(side_effect=HTTPException(status_code=403, detail="Forbidden"))

    fake_job = MagicMock()
    fake_job.status = AsyncMock(return_value="complete")
    fake_job.info = AsyncMock(
        return_value=SimpleNamespace(
            success=True,
            kwargs={"project_id": 99},
            result={"project_id": 99, "status": "completed", "issue_count": 1},
        )
    )

    saved = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_user] = lambda: fake_user
    app.dependency_overrides[get_project_access_checker] = lambda: fake_checker
    try:
        with (
            patch("app.api.analyze_jobs._get_arq_pool", new=AsyncMock(return_value=MagicMock())),
            patch("arq.jobs.Job", return_value=fake_job),
        ):
            client = TestClient(app)
            resp_denied = client.get("/api/analyze/jobs/job-99")
            assert resp_denied.status_code == 404

            fake_checker.side_effect = None
            resp_ok = client.get("/api/analyze/jobs/job-99")
            assert resp_ok.status_code == 200
            assert resp_ok.json()["project_id"] == 99
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)
