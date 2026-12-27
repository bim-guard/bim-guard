"""Tests for ActiveLearningFPClassifier, ARQ analyze job endpoints, and A2A agent card."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.ai.fp_classifier import ActiveLearningFPClassifier
from app.main import app


def test_fp_classifier_learns_per_rule_and_class_priors():
    clf = ActiveLearningFPClassifier(threshold=0.6, smoothing=1.0)
    reviewed = [
        {
            "rule_id": 10,
            "rule_snapshot": {"rule_id": "R-10", "target_ifc_class": "IfcDoor"},
            "bimguard_verdict": "FAIL",
            "human_verdict": "PASS",
        },
        {
            "rule_id": 10,
            "rule_snapshot": {"rule_id": "R-10", "target_ifc_class": "IfcDoor"},
            "bimguard_verdict": "FAIL",
            "human_verdict": "PASS",
        },
        {
            "rule_id": 20,
            "rule_snapshot": {"rule_id": "R-20", "target_ifc_class": "IfcWall"},
            "bimguard_verdict": "FAIL",
            "human_verdict": "FAIL",
        },
    ]
    clf.fit(reviewed)

    fp_pred = clf.predict(
        ActiveLearningFPClassifier.extract_features(
            {"rule_id": 10, "ifc_class": "IfcDoor", "bimguard_verdict": "FAIL"}
        )
    )
    tp_pred = clf.predict(
        ActiveLearningFPClassifier.extract_features(
            {"rule_id": 20, "ifc_class": "IfcWall", "bimguard_verdict": "FAIL"}
        )
    )
    assert fp_pred["fp_probability"] > 0.7
    assert fp_pred["is_likely_false_positive"] is True
    assert tp_pred["fp_probability"] < 0.5
    assert tp_pred["is_likely_false_positive"] is False


def test_a2a_agent_card_json_is_valid():
    card_path = Path("frontend/public/.well-known/agent-card.json")
    assert card_path.is_file()
    data = json.loads(card_path.read_text(encoding="utf-8"))
    assert data["name"] == "BIM-Guard Digital Inspector"
    assert data["url"] == "https://bim-guard.xyz"
    assert len(data["skills"]) >= 3


def test_enqueue_and_poll_analyze_job_with_mocked_arq():
    client = TestClient(app)

    create_resp = client.post(
        "/api/projects",
        json={
            "name": "ARQ Job Test Project",
            "client_name": "Test Client",
            "short_name": "ARQT",
            "project_code": "ARQ",
            "country": "Canada",
            "analysis_type": "Arch",
        },
    )
    assert create_resp.status_code == 201
    proj_id = create_resp.json()["id"]

    mock_pool = AsyncMock()
    mock_pool.enqueue_job.return_value = SimpleNamespace(job_id="arq-job-123")

    try:
        with patch("arq.create_pool", return_value=mock_pool):
            resp = client.post(f"/api/analyze/jobs/{proj_id}")
        assert resp.status_code == 202
        body = resp.json()
        assert body["job_id"] == "arq-job-123"
        assert body["project_id"] == proj_id
        assert body["status"] == "queued"
    finally:
        client.delete(f"/api/projects/{proj_id}")


def test_arch_analysis_service_annotates_issues_with_fp_scores():
    from app.services.arch_analysis_service import ArchAnalysisService

    clf = ActiveLearningFPClassifier(threshold=0.5, smoothing=1.0).fit(
        [
            {
                "rule_id": "R-DOOR",
                "rule_snapshot": {"rule_id": "R-DOOR", "target_ifc_class": "IfcDoor"},
                "bimguard_verdict": "FAIL",
                "human_verdict": "PASS",
            }
        ]
    )
    svc = ArchAnalysisService(fp_classifier=clf)
    issues = [{"rule_id": "R-DOOR", "ifc_class": "IfcDoor", "status": "FAIL"}]
    svc._annotate_false_positive_scores(issues)
    assert issues[0]["fp_probability"] > 0.5
    assert issues[0]["is_likely_false_positive"] is True
    assert issues[0]["fp_model_version"] == ActiveLearningFPClassifier.MODEL_VERSION
