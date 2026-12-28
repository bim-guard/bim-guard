from typing import Any

from app.logging_config import get_logger
from app.modules.comparator.issue_schema import Issue

logger = get_logger(__name__)

RUNNABLE_SLUGS = ("architecture",)

#: Parts of the orchestrator's output that reports and the API read.
_RESULT_KEYS = (
    "data_quality_issues",
    "source_files",
    "issue_stats",
    "cost_impact",
    "compliance_error",
    "shacl_issues",
    "shacl_error",
    "rule_compliance",
    "rule_compliance_summary",
)


def run_analysis(
    slug: str, project_id: int, *, use_cache: bool = True, enable_shacl: bool = False
) -> dict[str, Any]:
    """Analyse a project's model. Problems are returned in ``compliance_error``."""
    from app.services.pipeline_services import PipelineOrchestratorService

    if slug not in RUNNABLE_SLUGS:
        return _failed(f"There is no analysis called {slug!r}.")
    try:
        output = PipelineOrchestratorService.orchestrate_workflow(
            project_id=project_id,
            doc_ids=[],
            analysis_theme="Architecture",
            rule_folder="",
            include_openings=True,
            include_spaces=True,
            include_type_definitions=False,
            enable_shacl=enable_shacl,
        )
    except Exception:
        logger.exception("Analysis failed project_id=%d", project_id)
        return _failed("The analysis could not be completed.")
    if output.get("error"):
        return _failed(str(output["error"]))
    if output.get("compliance_is_demo"):
        return _failed("This project has no IFC model attached.")
    # These two would otherwise look like an analysis without findings.
    if output.get("ifc_error"):
        return _failed("The IFC model could not be read.")
    if output.get("rule_compliance_error"):
        return _failed("The rules could not be checked.")
    return {
        **{key: output.get(key) for key in _RESULT_KEYS},
        "project_id": project_id,
        "audit_issues": [Issue.from_mapping(row) for row in output.get("audit_issues", [])],
        "compliance_is_demo": False,
        "cached": False,
    }


def _failed(reason: str) -> dict[str, Any]:
    return {"compliance_error": reason, "audit_issues": [], "issue_stats": {}, "cached": False}
