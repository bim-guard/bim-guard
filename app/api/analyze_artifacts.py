"""Sub-router for BCF and persisted PDF/CSV/Excel report artifact endpoints."""

from __future__ import annotations

from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query, status

from app.api.analyze import (
    get_authorized_project_for_analyze_flexible,
)
from app.api.dependencies import (
    get_arch_analysis_service,
    get_membership_service,
    get_profile_service,
    get_projects_service,
    get_report_service,
)
from app.api.projects import (
    ProjectAccessChecker,
    _can_access_project,
    get_project_access_checker,
    get_project_access_checker_flexible,
    visible_project_rows,
)
from app.auth import CurrentUser, get_current_user
from app.services.arch_analysis_service import ArchAnalysisService
from app.services.membership_service import MembershipService
from app.services.profile_service import ProfileService
from app.services.projects_service import ProjectsService
from app.services.report_csv import render_report_csv
from app.services.report_service import ReportService
from app.services.rules_service import RuleService

router = APIRouter()

_PERSISTABLE_ARTIFACT_TYPES = {"pdf", "csv", "xlsx"}
_REPORT_ARTIFACT_TYPES = {"bcf", "pdf", "csv", "xlsx"}


@router.get("/bcf/artifacts/{artifact_id}", summary="Download BCF artifact by ID")
def download_bcf_artifact(
    artifact_id: int,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker_flexible)],
):
    """Download a stored BCF 2.1 report archive by artifact primary key."""
    from fastapi.responses import FileResponse

    from app.services.report_artifacts import ReportArtifactService

    report_svc = ReportArtifactService()
    artifact = report_svc.get_bcf(artifact_id)
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"BCF artifact {artifact_id} not found.",
        )
    project_access(artifact["project_id"])

    bcf_path = report_svc.materialize(artifact)
    if bcf_path is None or not bcf_path.exists():
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not retrieve the BCF file from storage.",
        )

    filename = artifact.get("filename") or f"compliance_artifact_{artifact_id}.bcf"
    return FileResponse(
        str(bcf_path),
        media_type=artifact.get("content_type") or "application/octet-stream",
        filename=filename,
    )


@router.get("/bcf/latest/{project_id}", summary="Download latest BCF for a project")
def download_latest_bcf(
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project_for_analyze_flexible)],
):
    """Retrieve the latest BCF 2.1 archive generated for a project."""
    from fastapi.responses import FileResponse

    from app.services.report_artifacts import ReportArtifactService

    report_svc = ReportArtifactService()
    artifact = report_svc.latest_bcf(project_id)
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No BCF artifacts found for project {project_id}.",
        )

    bcf_path = report_svc.materialize(artifact)
    if bcf_path is None or not bcf_path.exists():
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not retrieve the BCF file from storage.",
        )

    filename = artifact.get("filename") or f"compliance_project_{project_id}.bcf"
    return FileResponse(
        str(bcf_path),
        media_type=artifact.get("content_type") or "application/octet-stream",
        filename=filename,
    )


def _visible_report_artifacts(
    artifacts: list[dict[str, Any]],
    *,
    current_user: CurrentUser,
    projects_service: ProjectsService,
    memberships: MembershipService,
    profiles: ProfileService,
    organization_id: Optional[int],
    x_org_id: Optional[str],
) -> list[dict[str, Any]]:
    """Narrow *artifacts* to the ones whose project the caller may see."""
    effective_org_id: Optional[int] = organization_id
    if effective_org_id is None and x_org_id and x_org_id.strip().isdigit():
        effective_org_id = int(x_org_id.strip())

    if effective_org_id is not None:
        visible_ids = {
            row.get("id")
            for row in visible_project_rows(
                projects_service.list_projects(),
                user_id=current_user.id,
                organization_id=effective_org_id,
                memberships=memberships,
                profiles=profiles,
            )
        }
        return [a for a in artifacts if a.get("project_id") in visible_ids]

    if profiles.is_superadmin(current_user.id):
        return artifacts

    accessible_projects: dict[int, bool] = {}

    def _is_accessible(pid: int | None) -> bool:
        if pid is None:
            return False
        if pid not in accessible_projects:
            project = projects_service.get_project(pid)
            accessible_projects[pid] = bool(
                project and _can_access_project(project, current_user.id, memberships)
            )
        return accessible_projects[pid]

    return [a for a in artifacts if _is_accessible(a.get("project_id"))]


@router.get("/bcf/list", response_model=list[dict[str, Any]], summary="List all persisted BCF artifacts")
def list_bcf_artifacts(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    projects_service: Annotated[ProjectsService, Depends(get_projects_service)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
    organization_id: Optional[int] = Query(None, description="Filter by organization ID"),
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
) -> list[dict[str, Any]]:
    """List persisted BCF report artifacts ordered newest first."""
    from app.services.report_artifacts import ReportArtifactService

    artifacts = ReportArtifactService().list_bcf()
    return _visible_report_artifacts(
        artifacts,
        current_user=current_user,
        projects_service=projects_service,
        memberships=memberships,
        profiles=profiles,
        organization_id=organization_id,
        x_org_id=x_org_id,
    )


@router.delete("/bcf/artifacts/{artifact_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete BCF artifact by ID")
def delete_bcf_artifact(
    artifact_id: int,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
) -> None:
    """Delete a persisted BCF report artifact."""
    from app.services.report_artifacts import ReportArtifactService

    report_svc = ReportArtifactService()
    artifact = report_svc.get_bcf(artifact_id)
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"BCF artifact {artifact_id} not found.",
        )
    project_access(artifact["project_id"])

    deleted = report_svc.delete_bcf(artifact_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"BCF artifact {artifact_id} not found.",
        )


@router.post("/report-artifacts/{artifact_type}", summary="Save a ruleset-scoped PDF, CSV or Excel report")
def persist_report_artifact(
    artifact_type: str,
    project_id: Annotated[int, Form(...)],
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    rule_folder: Annotated[str, Form()] = "",
    rule_folders: Annotated[list[str] | None, Form()] = None,
    arch_service: ArchAnalysisService = Depends(get_arch_analysis_service),
    report_service: ReportService = Depends(get_report_service),
) -> dict[str, Any]:
    """Render and persist a ruleset-scoped PDF, CSV or Excel report."""
    if artifact_type not in _PERSISTABLE_ARTIFACT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported artifact type {artifact_type!r}; expected pdf, csv or xlsx.",
        )
    project_access(project_id)

    from app.services.report_artifacts import ReportArtifactService

    selected_folders = RuleService.normalize_ruleset_ids([rule_folder, *(rule_folders or [])])
    rule_folder = ", ".join(selected_folders)
    try:
        rule_compliance, rule_compliance_summary = arch_service.compute_rule_compliance(
            project_id, selected_folders
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    model = report_service.build_report_model_from_run(
        project_id, rule_compliance, rule_compliance_summary
    )
    ruleset_name = arch_service.resolve_ruleset_name(selected_folders)
    issue_count = model.executive_summary.failed
    report_svc = ReportArtifactService()

    if artifact_type == "pdf":
        try:
            from app.services.report_rendering import render_report_pdf
        except ImportError as exc:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="PDF export requires the optional 'reports' dependency group.",
            ) from exc
        content = render_report_pdf(model)
        filename = f"bimguard-report-project-{project_id}.pdf"
        artifact = report_svc.persist_pdf(
            project_id,
            content,
            filename,
            issue_count=issue_count,
            rule_folder=rule_folder,
            ruleset_name=ruleset_name,
            created_by=current_user.id,
            created_by_email=current_user.email,
        )
    elif artifact_type == "xlsx":
        try:
            from app.services.report_excel import render_report_excel
        except ImportError as exc:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="Excel export requires the optional 'reports' dependency group.",
            ) from exc
        content = render_report_excel(model)
        filename = f"bimguard-report-project-{project_id}.xlsx"
        artifact = report_svc.persist_xlsx(
            project_id,
            content,
            filename,
            issue_count=issue_count,
            rule_folder=rule_folder,
            ruleset_name=ruleset_name,
            created_by=current_user.id,
            created_by_email=current_user.email,
        )
    else:
        content = render_report_csv(model)
        filename = f"bimguard-report-project-{project_id}.csv"
        artifact = report_svc.persist_csv(
            project_id,
            content,
            filename,
            issue_count=issue_count,
            rule_folder=rule_folder,
            ruleset_name=ruleset_name,
            created_by=current_user.id,
            created_by_email=current_user.email,
        )

    return artifact


@router.get(
    "/report-artifacts/{artifact_type}/{artifact_id}",
    summary="Download a BCF/PDF/CSV/Excel report artifact by ID",
)
def download_report_artifact(
    artifact_type: str,
    artifact_id: int,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker_flexible)],
):
    """Download a persisted BCF, PDF or CSV report archive by artifact primary key."""
    if artifact_type not in _REPORT_ARTIFACT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown artifact type {artifact_type!r}."
        )

    from fastapi.responses import FileResponse

    from app.services.report_artifacts import ReportArtifactService

    report_svc = ReportArtifactService()
    artifact = report_svc.get(artifact_id, artifact_type)
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{artifact_type.upper()} artifact {artifact_id} not found.",
        )
    project_access(artifact["project_id"])

    file_path = report_svc.materialize(artifact)
    if file_path is None or not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not retrieve the report file from storage.",
        )

    filename = artifact.get("filename") or f"compliance_artifact_{artifact_id}.{artifact_type}"
    return FileResponse(
        str(file_path),
        media_type=artifact.get("content_type") or "application/octet-stream",
        filename=filename,
    )


@router.get(
    "/report-artifacts/{artifact_type}",
    response_model=list[dict[str, Any]],
    summary="List persisted report artifacts by type",
)
def list_report_artifacts(
    artifact_type: str,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    projects_service: Annotated[ProjectsService, Depends(get_projects_service)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
    organization_id: Optional[int] = Query(None, description="Filter by organization ID"),
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
) -> list[dict[str, Any]]:
    """List persisted report artifacts of one type, newest first."""
    if artifact_type not in _REPORT_ARTIFACT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown artifact type {artifact_type!r}."
        )

    from app.services.report_artifacts import ReportArtifactService

    artifacts = ReportArtifactService().list_by_type(artifact_type)
    return _visible_report_artifacts(
        artifacts,
        current_user=current_user,
        projects_service=projects_service,
        memberships=memberships,
        profiles=profiles,
        organization_id=organization_id,
        x_org_id=x_org_id,
    )


@router.delete(
    "/report-artifacts/{artifact_type}/{artifact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a report artifact by ID",
)
def delete_report_artifact(
    artifact_type: str,
    artifact_id: int,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
) -> None:
    """Delete a persisted BCF, PDF or CSV report artifact."""
    if artifact_type not in _REPORT_ARTIFACT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown artifact type {artifact_type!r}."
        )

    from app.services.report_artifacts import ReportArtifactService

    report_svc = ReportArtifactService()
    artifact = report_svc.get(artifact_id, artifact_type)
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{artifact_type.upper()} artifact {artifact_id} not found.",
        )
    project_access(artifact["project_id"])

    deleted = report_svc.delete(artifact_id, artifact_type)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{artifact_type.upper()} artifact {artifact_id} not found.",
        )
