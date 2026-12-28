"""Tests for /api/projects endpoints."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.main import app

client = TestClient(app)
NONEXISTENT_ID = 999_999_999


def test_list_projects():
    """Verify /api/projects lists projects with total count."""
    response = client.get("/api/projects")
    assert response.status_code == 200
    data = response.json()
    assert "total" in data
    assert isinstance(data["projects"], list)


def test_get_project_not_found():
    """Verify requesting a non-existent project returns 404."""
    response = client.get(f"/api/projects/{NONEXISTENT_ID}")
    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()


def test_create_project_validation_failure():
    """Verify creating a project with empty name fails with 422 Unprocessable Entity."""
    response = client.post("/api/projects", json={"name": "", "description": "test"})
    assert response.status_code == 422


def test_download_ifc_not_found():
    """Verify IFC download for non-existent project returns 404."""
    response = client.get(f"/api/projects/{NONEXISTENT_ID}/ifc")
    assert response.status_code == 404













def test_create_project_persists_classification_standard():
    """Verify a bSDD classification standard choice round-trips onto the created project."""
    from app.services.projects_service import ProjectsService

    response = client.post(
        "/api/projects",
        json={
            "name": "Classification standard round-trip",
            "client_name": "Test Client",
            "short_name": "ClassStd",
            "project_code": "CLS",
            "country": "Canada",
            "analysis_type": "Arch",
            "classification_standard": "uniclass_2015",
        },
    )
    assert response.status_code == 201
    created = response.json()
    try:
        assert created["classification_standard"] == "uniclass_2015"
    finally:
        ProjectsService().delete_project(created["id"])


@pytest.mark.live_supabase
def test_update_project_classification_standard():
    """Verify PUT /api/projects/{id} can change the classification standard."""
    from app.services.projects_service import ProjectsService

    create_resp = client.post(
        "/api/projects",
        json={
            "name": "Classification update target",
            "client_name": "Test Client",
            "short_name": "ClassUpd",
            "project_code": "CLU",
            "country": "US",
            "analysis_type": "Arch",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    try:
        response = client.put(
            f"/api/projects/{created['id']}",
            json={"classification_standard": "omniclass_2020"},
        )
        assert response.status_code == 200
        assert response.json()["classification_standard"] == "omniclass_2020"
    finally:
        ProjectsService().delete_project(created["id"])


@pytest.mark.slow
def test_bulk_update_projects():
    """Verify POST /api/projects/bulk-update updates multiple projects in batch."""
    from app.services.projects_service import ProjectsService

    svc = ProjectsService()
    p1 = svc.create_project(name="Bulk Update 1", status="Draft", country="US", analysis_type="Arch")
    p2 = svc.create_project(name="Bulk Update 2", status="Draft", country="US", analysis_type="Arch")
    p1_id, p2_id = p1["id"], p2["id"]

    try:
        res = client.post(
            "/api/projects/bulk-update",
            json={
                "project_ids": [p1_id, p2_id],
                "status": "Active",
                "country": "UK",
                "analysis_type": "Arch",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["success_count"] == 2
        assert set(data["affected_ids"]) == {p1_id, p2_id}

        up1 = svc.get_project(p1_id)
        up2 = svc.get_project(p2_id)
        assert up1["status"] == "Active" and up1["country"] == "UK" and up1["analysis_type"] == "Arch"
        assert up2["status"] == "Active" and up2["country"] == "UK" and up2["analysis_type"] == "Arch"
    finally:
        svc.delete_project(p1_id)
        svc.delete_project(p2_id)


@pytest.mark.slow
def test_bulk_delete_projects():
    """Verify POST /api/projects/bulk-delete deletes multiple projects in batch."""
    from app.services.projects_service import ProjectsService

    svc = ProjectsService()
    p1 = svc.create_project(name="Bulk Delete 1", status="Draft", country="US", analysis_type="Arch")
    p2 = svc.create_project(name="Bulk Delete 2", status="Draft", country="US", analysis_type="Arch")
    p1_id, p2_id = p1["id"], p2["id"]

    res = client.post(
        "/api/projects/bulk-delete",
        json={"project_ids": [p1_id, p2_id]},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["success_count"] == 2
    assert set(data["affected_ids"]) == {p1_id, p2_id}

    assert svc.get_project(p1_id) is None
    assert svc.get_project(p2_id) is None
