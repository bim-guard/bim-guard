"""Analysis problems reach the caller as a message, not as an exception."""

import pytest

from app.services import analysis_runner
from app.services.pipeline_services import PipelineOrchestratorService


def _orchestrator(monkeypatch, outcome):
    def orchestrate(**_options):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(PipelineOrchestratorService, "orchestrate_workflow", orchestrate)


def test_unexpected_error_is_reported_without_details(monkeypatch):
    _orchestrator(monkeypatch, RuntimeError("secret internals"))
    result = analysis_runner.run_analysis("architecture", 1)
    assert result["compliance_error"] == "The analysis could not be completed."


@pytest.mark.parametrize("reason", ["Project 1 not found.", "This project has no IFC model attached."])
def test_expected_error_is_passed_on(monkeypatch, reason):
    _orchestrator(monkeypatch, {"error": reason})
    assert analysis_runner.run_analysis("architecture", 1)["compliance_error"] == reason


def test_findings_are_converted(monkeypatch):
    finding = {"id": "A-1", "element_id": "guid", "band": "high", "details": {"actual": 700}}
    _orchestrator(monkeypatch, {"audit_issues": [finding]})
    (issue,) = analysis_runner.run_analysis("architecture", 1)["audit_issues"]
    assert (issue.id, issue.band, issue.metadata) == ("A-1", "high", {"actual": 700})


def test_unknown_analysis_is_refused():
    assert "piping" in analysis_runner.run_analysis("piping", 1)["compliance_error"]
