"""FastAPI router for compliance analysis, IFC upload, and report exports."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    get_arch_analysis_service,
    get_ifc_pipeline_service,
    get_membership_service,
    get_models_service,
    get_profile_service,
    get_projects_service,
    get_report_service,
)
from app.api.projects import (
    ProjectAccessChecker,
    get_project_access_checker,
    get_project_access_checker_flexible,
    require_project_access,
)
from app.auth import CurrentUser, get_current_user, get_current_user_flexible
from app.logging_config import get_logger
from app.modules.contracts import (
    AnalysisQueuedResponse,
    AnalysisResultContract,
    AnalysisRunRequest,
    ArchAnalysisResponse,
    IfcUploadAttachResponse,
    RevitRuleResult,
    RevitSyncRequest,
    RevitSyncResponse,
    WorkflowStatusContract,
)
from app.modules.pipeline_io.analysis_result_exporter import export
from app.services.analysis_result_service import AnalysisResultService
from app.services.analysis_runner import RUNNABLE_SLUGS, run_analysis
from app.services.arch_analysis_service import ArchAnalysisService
from app.services.ifc_pipeline_service import IFCPipelineService
from app.services.membership_service import MembershipService
from app.services.models_service import ModelsService
from app.services.profile_service import ProfileService
from app.services.projects_service import ProjectsService
from app.services.report_service import ReportService
from app.services.workflow_status import status_snapshot

logger = get_logger(__name__)

router = APIRouter()


def get_authorized_project_for_analyze(
    project_id: int,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    service: Annotated[ProjectsService, Depends(get_projects_service)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> dict:
    """Path-param project authorization for this router's own GET routes.

    Behaviourally identical to app.api.projects.get_authorized_project (same
    require_project_access call), but a distinct function object so tests can
    override it independently -- see tests/conftest.py's note on why this
    router's pagination/status routes need a permissive override that
    app.api.projects's own 404-for-a-nonexistent-project tests must not get.
    """
    return require_project_access(project_id, current_user, service, memberships, profiles)


def get_authorized_project_for_analyze_flexible(
    project_id: int,
    current_user: Annotated[CurrentUser, Depends(get_current_user_flexible)],
    service: Annotated[ProjectsService, Depends(get_projects_service)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> dict:
    """Like :func:`get_authorized_project_for_analyze`, but also accepts a query token.

    For the ``download_latest_bcf`` link, which the frontend opens via a
    plain ``<a href>`` rather than an authenticated ``fetch``.
    """
    return require_project_access(project_id, current_user, service, memberships, profiles)


@router.post("/upload", response_model=IfcUploadAttachResponse, summary="Attach an IFC model to a project")
async def analyze_upload_ifc(
    project_id: Annotated[int, Form(...)],
    ifc_file: Annotated[UploadFile, File(...)],
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
    models_service: Annotated[ModelsService, Depends(get_models_service)],
    ifc_pipeline_service: Annotated[IFCPipelineService, Depends(get_ifc_pipeline_service)],
) -> IfcUploadAttachResponse:
    """Upload and attach an IFC model to a project."""
    # Checked before the body is read so a caller without access never gets
    # their upload buffered.
    await run_in_threadpool(project_access, project_id)
    content = await ifc_file.read()
    # Pre-flight validation (decodes and regex-scans the whole
    # file), the storage upload and the model summary parse are all blocking.
    # Run them off the event loop so one upload does not stall every other
    # request, SSE streams included, on this worker.
    return await run_in_threadpool(
        _attach_uploaded_ifc,
        project_id,
        ifc_file.filename,
        content,
        models_service,
        ifc_pipeline_service,
    )


def _attach_uploaded_ifc(
    project_id: int,
    filename: str | None,
    content: bytes,
    models_service: ModelsService,
    ifc_pipeline_service: IFCPipelineService,
) -> IfcUploadAttachResponse:
    """Synchronous body of :func:`analyze_upload_ifc`."""
    if not filename or not filename.lower().endswith((".ifc", ".ifczip", ".zip")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid .ifc, .ifczip, or .zip file is required.",
        )

    response = ifc_pipeline_service.upload_service.upload(
        filename, content, project_id=project_id, kind="ifc"
    )
    if not response.success:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=response.error or "Upload failed."
        )

    models_service.attach_model(
        project_id,
        file_path=response.ref.storage_ref,
        file_name=response.ref.filename,
        is_primary=True,
    )
    return IfcUploadAttachResponse(
        success=True,
        filename=response.ref.filename,
        size_bytes=response.ref.size_bytes,
        sha256=response.ref.file_hash_sha256,
    )


@router.post(
    "/run",
    response_model=AnalysisResultContract | AnalysisQueuedResponse,
    summary="Trigger compliance analysis",
)
def run_analysis_endpoint(
    payload: AnalysisRunRequest,
    background_tasks: BackgroundTasks,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
    background: bool = Query(False, description="Run in background task if true"),
) -> AnalysisResultContract | AnalysisQueuedResponse:
    """Execute architectural compliance analysis for a project."""
    project_access(payload.project_id)
    slug = payload.slug.lower()
    if slug not in RUNNABLE_SLUGS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown analysis slug {slug!r}. Supported: {RUNNABLE_SLUGS}",
        )

    if background:
        background_tasks.add_task(
            run_analysis,
            slug,
            payload.project_id,
            use_cache=payload.use_cache,
            enable_shacl=payload.enable_shacl,
        )
        return AnalysisQueuedResponse(
            status="queued",
            project_id=payload.project_id,
            slug=slug,
            message="Analysis started in background.",
        )

    raw_result = run_analysis(
        slug,
        payload.project_id,
        use_cache=payload.use_cache,
        enable_shacl=payload.enable_shacl,
    )
    if raw_result.get("compliance_error"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=raw_result["compliance_error"],
        )
    return AnalysisResultService.format_result(slug, payload.project_id, raw_result)


@router.post("/lbd/{project_id}", summary="Persist BOT graph and SHACL evaluation to triplestore")
def run_lbd_persistence(
    project_id: int,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
) -> dict[str, Any]:
    """Execute SHACL compliance and persist the BOT graph to the triplestore."""
    project_access(project_id)

    # We call run_analysis for 'architecture' with enable_shacl=True. The
    # orchestrator is wired with the triplestore service, and saves the graph
    # during the SHACL step -- but only when that step actually runs.
    # use_cache is forced off: `enable_shacl` is part of the cache key
    # (analysis_cache.CacheKey), so a prior cached run with SHACL enabled
    # (e.g. from the "SHACL (preview)" toggle) would otherwise short-circuit
    # orchestrate_workflow entirely and skip the persistence side effect,
    # while this endpoint still reported success.
    raw_result = run_analysis("architecture", project_id, use_cache=False, enable_shacl=True)

    if raw_result.get("compliance_error"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=raw_result["compliance_error"],
        )
        
    return {
        "success": True,
        "message": "BOT graph successfully persisted to triplestore.",
        "project_id": project_id,
        "shacl_issues": raw_result.get("shacl_issues", []),
    }


@router.get("/results/{project_id}/{slug}", response_model=AnalysisResultContract)
def get_analysis_results(
    project_id: int,
    slug: str,
    project: Annotated[dict, Depends(get_authorized_project_for_analyze)],
    use_cache: bool = Query(True, description="Whether to read from cache"),
    enable_shacl: bool = Query(False, description="Enable SHACL validation side-channel"),
) -> AnalysisResultContract:
    """Run the analysis and return every finding. Paging is part of spec 11."""
    if slug not in RUNNABLE_SLUGS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown analysis slug {slug!r}.",
        )
    raw_result = run_analysis(slug, project_id, use_cache=use_cache, enable_shacl=enable_shacl)
    if raw_result.get("compliance_error"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=raw_result["compliance_error"],
        )

    return AnalysisResultService.format_result(slug, project_id, raw_result)


@router.get("/status/{project_id}", response_model=WorkflowStatusContract)
def get_workflow_status(
    project_id: int, project: Annotated[dict, Depends(get_authorized_project_for_analyze)]
) -> WorkflowStatusContract:
    """Return the state of a project's running tasks."""
    return WorkflowStatusContract(**status_snapshot(project_id))



@router.get("/export", summary="Export analysis report as BCF, CSV or JSON")
def export_analysis_report(
    project_id: Annotated[int, Query(...)],
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker_flexible)],
    slug: str = Query("architecture"),
    fmt: str = Query("bcf", description="Export format: bcf, csv or json."),
):
    """Download a project's findings as a file."""
    if slug not in RUNNABLE_SLUGS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"There is no analysis called {slug!r}."
        )
    content, media_type, extension = export({}, fmt)
    disposition = f'attachment; filename="bim-guard-{project_id}.{extension}"'
    return Response(content, media_type=media_type, headers={"Content-Disposition": disposition})


@router.get("/report/{project_id}", summary="Render a compliance report as PDF, HTML or Excel")
def get_analysis_report(
    project_id: int,
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker_flexible)],
    slug: str = Query("architecture"),
    format: str = Query(
        "pdf", description="Output format: pdf (download), html (in-app preview) or xlsx (working punch-list)."
    ),
    report_service: ReportService = Depends(get_report_service),
):
    """Render the project's latest compliance analysis as a formatted report.

    Built from ``rule_compliance``/``rule_compliance_summary`` (see
    ``ReportService``), not from ``audit_issues`` -- the only source in this
    run that records a rule having *passed*, which the report's executive
    summary and pass-rate figures depend on. Deterministic: no LLM, every
    number and sentence comes from the analysis run and a fixed template.

    The PDF caps its findings register (see
    ``ReportModel.findings_register_truncated``); ``xlsx`` is the uncapped,
    filterable counterpart with blank Status/Assigned To/Resolved
    Date/Notes columns for the user's own remediation tracking.
    """
    project_access(project_id)
    if slug not in RUNNABLE_SLUGS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown slug {slug!r}")

    try:
        model = report_service.build_report_model(project_id, slug)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    fmt = format.strip().lower()
    if fmt == "html":
        from app.services.report_rendering import render_report_html

        return Response(content=render_report_html(model, render_target="full"), media_type="text/html")
    if fmt == "xlsx":
        try:
            from app.services.report_excel import render_report_excel
        except ImportError as exc:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="Excel export requires the optional 'reports' dependency group.",
            ) from exc

        filename = f"bimguard-report-{slug}-project-{project_id}.xlsx"
        return Response(
            content=render_report_excel(model),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    if fmt != "pdf":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported report format {format!r}; expected pdf, html or xlsx.",
        )

    try:
        from app.services.report_rendering import render_report_pdf
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="PDF export requires the optional 'reports' dependency group.",
        ) from exc

    try:
        pdf_bytes = render_report_pdf(model)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

    filename = f"bimguard-report-{slug}-project-{project_id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/arch", response_model=ArchAnalysisResponse, summary="Run architectural compliance analysis")
def run_arch_analysis(
    project_id: Annotated[int, Form(...)],
    project_access: Annotated[ProjectAccessChecker, Depends(get_project_access_checker)],
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    rule_folder: Annotated[str, Form()] = "",
    rule_folders: Annotated[list[str] | None, Form()] = None,
    arch_service: ArchAnalysisService = Depends(get_arch_analysis_service),
) -> ArchAnalysisResponse:
    """Run architectural compliance checks against the selected ruleset(s).

    ``rule_folders`` (repeatable) selects several rulesets for one run; the
    single ``rule_folder`` field is still accepted. Selecting none runs all rules.
    """
    project_access(project_id)
    try:
        return arch_service.run_analysis(
            project_id=project_id,
            rule_folder=[rule_folder, *(rule_folders or [])],
            created_by=current_user.id,
            created_by_email=current_user.email,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )


@router.get("/arch/{project_id}", response_model=ArchAnalysisResponse, summary="Get architectural compliance results")
def get_arch_analysis(
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project_for_analyze)],
    arch_service: ArchAnalysisService = Depends(get_arch_analysis_service),
) -> ArchAnalysisResponse:
    """Retrieve architectural compliance findings for a project."""
    try:
        return arch_service.run_analysis(project_id=project_id, rule_folder="")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Revit Direct Sync Endpoint
# ---------------------------------------------------------------------------


@router.post("/revit-sync", response_model=RevitSyncResponse, summary="Direct Revit pyRevit synchronization")
def sync_revit_elements(
    payload: RevitSyncRequest,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> RevitSyncResponse:
    """Accept element data pushed directly from Revit/pyRevit, run compliance checks, and return verdicts.

    Not project-scoped: the payload is ad-hoc element data validated against
    the active ruleset, not read from or written to a stored project, so
    there is nothing beyond "is this a signed-in caller" to check.
    """
    from app.services.pipeline_services import PipelineOrchestratorService
    from app.services.revit_sync_service import RevitSyncService

    sync_service = RevitSyncService()
    elements = [el.model_dump() for el in payload.elements]
    theme = payload.theme or "Architecture"

    extraction = sync_service.build_extraction_results(elements, theme)
    compliance = PipelineOrchestratorService.validate_metadata(extraction)
    summary = PipelineOrchestratorService.render_visual_report(compliance)

    results: list[RevitRuleResult] = []
    for r in compliance:
        results.append(
            RevitRuleResult(
                rule_ref=r.get("rule_ref"),
                rule_desc=r.get("rule_desc"),
                target=r.get("target"),
                property_name=r.get("property_name"),
                status=r.get("status"),
                pass_count=r.get("pass_count", 0),
                fail_count=r.get("fail_count", 0),
                missing_count=r.get("missing_count", 0),
                failures=r.get("failures", []) or [],
            )
        )

    return RevitSyncResponse(
        element_count=len(elements),
        theme=theme,
        summary=summary if isinstance(summary, dict) else {},
        results=results,
    )


from app.api.analyze_artifacts import (  # noqa: E402
    router as _analyze_artifacts_router,
)
from app.api.analyze_jobs import router as _analyze_jobs_router  # noqa: E402

router.include_router(_analyze_artifacts_router)
router.include_router(_analyze_jobs_router)



