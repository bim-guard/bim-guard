"""Tests for W6 atomic CDE governance, approver identity, and strict audit logging."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.dependencies import get_audit_log_service, get_permission_service, get_projects_service
from app.api.projects import get_authorized_project
from app.auth import CurrentUser, get_current_user
from app.main import app
from app.services.audit_log_service import AuditLogService
from app.services.cde_state_machine import CDEStateMachine


def test_forced_audit_failure_leaves_cde_state_unchanged() -> None:
    """W6: A strict governance audit failure must abort before mutating CDE state."""
    project_row = {
        "id": 10,
        "cde_state": "WIP",
        "ifc_file_path": "PRJ-ORG-XX-XX-M3-AR-0001.ifc",
        "organization_id": 1,
    }
    projects_table = MagicMock()
    projects_table._client = None
    projects_svc = MagicMock()
    projects_svc.get_project.return_value = project_row
    projects_svc._projects = projects_table

    failing_audit_repo = MagicMock()
    failing_audit_repo.insert.side_effect = RuntimeError("audit DB down")
    audit_svc = AuditLogService(failing_audit_repo)

    sm = CDEStateMachine(
        projects_service=projects_svc,
        lineage_repo=MagicMock(),
        audit_log_service=audit_svc,
    )

    with pytest.raises(RuntimeError, match="audit DB down"):
        sm.transition_project(10, "SHARED", actor_id="u-1")

    projects_table.update.assert_not_called()


def test_expected_state_conflict_raises_value_error() -> None:
    """W6: Simultaneous CDE transitions fail on expected_state mismatch."""
    projects_svc = MagicMock()
    projects_svc.get_project.return_value = {"id": 11, "cde_state": "SHARED"}
    sm = CDEStateMachine(projects_service=projects_svc, lineage_repo=MagicMock())

    with pytest.raises(ValueError, match="CDE state conflict"):
        sm.transition_project(11, "PUBLISHED", expected_state="WIP", approved_by="u-1")


def test_approve_cde_requires_permission_and_uses_authenticated_user() -> None:
    """W6: Under-privileged user gets 403; authorized approver is stamped from CurrentUser."""
    project = {
        "id": 22,
        "name": "Tower",
        "organization_id": 5,
        "cde_state": "SHARED",
        "ifc_file_path": "PRJ-ORG-XX-XX-M3-AR-0001.ifc",
        "cde_approved_by": "",
    }
    fake_user = CurrentUser(id="user-approver", email="approver@bim-guard.xyz", claims={})
    fake_perms = MagicMock()
    fake_perms.require.side_effect = HTTPException(status_code=403, detail="Forbidden")

    fake_projects_table = MagicMock()
    fake_projects_table._client = None

    def _update(updates, pk_values):
        project.update(updates)

    fake_projects_table.update.side_effect = _update
    fake_projects_svc = MagicMock()
    fake_projects_svc.get_project.return_value = project
    fake_projects_svc._projects = fake_projects_table

    fake_audit_repo = MagicMock()
    audit_svc = AuditLogService(fake_audit_repo)

    saved = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_user] = lambda: fake_user
    app.dependency_overrides[get_authorized_project] = lambda: project
    app.dependency_overrides[get_permission_service] = lambda: fake_perms
    app.dependency_overrides[get_projects_service] = lambda: fake_projects_svc
    app.dependency_overrides[get_audit_log_service] = lambda: audit_svc

    try:
        client = TestClient(app)
        denied = client.post("/api/projects/22/cde/approve", json={"approved_by": "Spoofed Name"})
        assert denied.status_code == 403

        fake_perms.require.side_effect = None
        ok = client.post("/api/projects/22/cde/approve", json={"approved_by": "Typed Label"})
        assert ok.status_code == 200
        assert project["cde_approved_by"] == "approver@bim-guard.xyz"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


def test_a_conflict_reported_by_the_database_reaches_the_caller():
    from postgrest.exceptions import APIError

    class Client:
        def rpc(self, name, arguments):
            return self

        def execute(self):
            raise APIError({"code": "PT409", "message": "conflict"})

    machine = CDEStateMachine.__new__(CDEStateMachine)
    machine._projects = type("Service", (), {"_projects": type("Repo", (), {"_client": Client()})()})()

    with pytest.raises(ValueError, match="no longer WIP"):
        machine._try_atomic_rpc(
            entity_type="project", entity_id=1, expected_state="WIP", target_state="SHARED", actor_id="u",
            actor_email=None, approved_by="", organization_id=None, metadata={},
        )


def test_new_migrations_avoid_two_ways_to_take_the_database_down():
    """Both happened on 2026-12-28; the migrations that fixed them say why."""
    from pathlib import Path

    folder = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    for path in folder.glob("*.sql"):
        if path.name.split("_")[0] <= "20261228000004":
            continue
        code = "\n".join(line.split("--")[0] for line in path.read_text().upper().splitlines())
        assert "REVOKE EXECUTE" not in code, f"{path.name}: calling a denied function crashes the server"
        assert "40001" not in code, f"{path.name}: PostgREST retries this code forever"
