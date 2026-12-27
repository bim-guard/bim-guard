"""Sub-router for ruleset JSON/IDS import/export and snapshot management."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse

from app.api.dependencies import (
    get_membership_service,
    get_profile_service,
    get_rules_service,
    get_ruleset_access_service,
)
from app.api.rules import (
    RulesetAccessChecker,
    get_ruleset_access_checker,
    get_ruleset_access_checker_flexible,
)
from app.auth import CurrentUser, get_current_user
from app.logging_config import get_logger
from app.modules.contracts import (
    IdsImportResponse,
    RuleSnapshotCreateRequest,
    RuleSnapshotResponse,
)
from app.services.membership_service import MembershipService
from app.services.profile_service import ProfileService
from app.services.rule_snapshot_service import RuleSnapshotService
from app.services.rules_service import RuleService
from app.services.ruleset_access_service import RulesetAccessService

logger = get_logger(__name__)

router = APIRouter()
flexible_router = APIRouter()


@flexible_router.get("/export-ids", summary="Export active rules as buildingSMART IDS XML")
def export_all_ids_xml(
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_id: str | None = None,
):
    """Export active rules or specific ruleset into buildingSMART IDS XML format."""
    if ruleset_id:
        rules = service.list_by_ruleset(ruleset_id)
    else:
        rules = service.list_rules()
    if not rules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No rules found for IDS XML export.",
        )
    filename = f"{ruleset_id}.ids" if ruleset_id else "bimguard_rules.ids"
    try:
        xml_content = RuleService.export_ids_xml(ruleset_id or "BIMGUARD_EXPORT", rules)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return PlainTextResponse(
        xml_content,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@flexible_router.get("/export-ids/{ruleset_id}", summary="Export ruleset as IDS XML")
def export_ids_xml(
    ruleset_id: str,
    service: Annotated[RuleService, Depends(get_rules_service)],
):
    """Export a ruleset into buildingSMART IDS XML format."""
    rules = service.list_by_ruleset(ruleset_id)
    if not rules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No rules found for ruleset {ruleset_id}.",
        )
    try:
        xml_content = RuleService.export_ids_xml(ruleset_id, rules)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return PlainTextResponse(
        xml_content,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{ruleset_id}.ids"'},
    )


@flexible_router.get("/export-json", summary="Export active rules as canonical JSON")
def export_all_json(
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_id: str | None = None,
):
    """Export active rules or a specific ruleset into the canonical JSON ruleset format."""
    if ruleset_id:
        rules = service.list_by_ruleset(ruleset_id)
    else:
        rules = service.list_rules()
    if not rules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No rules found for JSON export.",
        )
    filename = f"{ruleset_id}.json" if ruleset_id else "bimguard_rules.json"
    payload = RuleService.export_ruleset(ruleset_id or "BIMGUARD_EXPORT", rules)
    return JSONResponse(
        payload,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@flexible_router.get("/export-json/{ruleset_id}", summary="Export ruleset as canonical JSON")
def export_json(
    ruleset_id: str,
    service: Annotated[RuleService, Depends(get_rules_service)],
):
    """Export a ruleset into the canonical JSON ruleset format."""
    rules = service.list_by_ruleset(ruleset_id)
    if not rules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No rules found for ruleset {ruleset_id}.",
        )
    payload = RuleService.export_ruleset(ruleset_id, rules)
    return JSONResponse(
        payload,
        headers={"Content-Disposition": f'attachment; filename="{ruleset_id}.json"'},
    )


def _check_existing_ruleset(
    service: RuleService, ruleset_check: RulesetAccessChecker, ruleset_id: str
) -> None:
    """Grant-check ``ruleset_id`` only if it already exists."""
    if service.get_folder(ruleset_id):
        ruleset_check(ruleset_id)


@router.post("/import-json", response_model=IdsImportResponse, summary="Import rules from a canonical JSON ruleset file")
async def import_json_rules(
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
    file: UploadFile = File(...),
    ruleset_id: str = Form(...),
) -> IdsImportResponse:
    """Parse an uploaded canonical JSON ruleset file and save its rules under ruleset_id."""
    await run_in_threadpool(_check_existing_ruleset, service, ruleset_check, ruleset_id)
    content_bytes = await file.read()
    try:
        json_data = json.loads(content_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid JSON file: {exc}") from exc
    if not isinstance(json_data, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="JSON ruleset must be an object.")

    json_data = {**json_data, "ruleset_id": ruleset_id}
    rules = json_data.get("rules")
    total_parsed = len(rules) if isinstance(rules, list) else 0
    if not total_parsed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No importable rules found in JSON file.",
        )

    try:
        created_count = await run_in_threadpool(service.import_ruleset, json_data)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return IdsImportResponse(
        success=True,
        created_count=created_count,
        total_parsed=total_parsed,
        ruleset_id=ruleset_id,
    )


@router.post("/import-ids", response_model=IdsImportResponse, summary="Import rules from a buildingSMART IDS XML file")
async def import_ids_rules(
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
    file: UploadFile = File(...),
    ruleset_id: str = Form(...),
) -> IdsImportResponse:
    """Parse an uploaded IDS (.ids/XML) file and save its rules under ruleset_id."""
    await run_in_threadpool(_check_existing_ruleset, service, ruleset_check, ruleset_id)
    content_bytes = await file.read()
    xml_text = content_bytes.decode("utf-8", errors="replace")
    try:
        rows = await run_in_threadpool(service.import_ids_xml, xml_text, ruleset_id=ruleset_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No importable rules found in IDS file.",
        )

    kwargs_list = [
        dict(
            reference=row.get("reference", ""),
            rule_type=row.get("rule_type", "numeric_comparison"),
            description=row.get("description", ""),
            target_ifc_class=row.get("target_ifc_class", ""),
            source_text=row.get("source_text", ""),
            property_set=row.get("property_set", ""),
            property_name=row.get("property_name", ""),
            operator=row.get("operator", "="),
            check_value=row.get("check_value"),
            value_min=row.get("value_min"),
            value_max=row.get("value_max"),
            mechanism=row.get("mechanism", "CODE"),
            ruleset_id=ruleset_id,
            rule_category=row.get("rule_category", "property_check"),
            severity=row.get("severity", "mandatory"),
            extraction_method="ids_import",
            needs_review=True,
        )
        for row in rows
    ]

    try:
        created_count = len(service.create_rules_bulk(kwargs_list))
    except Exception as exc:
        logger.warning("Bulk IDS import insert failed (%s); falling back to per-rule insert", exc)
        created_count = 0
        for row, kwargs in zip(rows, kwargs_list):
            try:
                service.create_rule(**kwargs)
                created_count += 1
            except Exception as row_exc:
                logger.warning("Could not import IDS rule %s: %s", row.get("reference"), row_exc)

    return IdsImportResponse(
        success=True,
        created_count=created_count,
        total_parsed=len(rows),
        ruleset_id=ruleset_id,
    )


@router.post(
    "/snapshots",
    response_model=RuleSnapshotResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save a named, timestamped snapshot of a ruleset's current rules",
)
def create_rule_snapshot(
    payload: RuleSnapshotCreateRequest,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleSnapshotResponse:
    """Freeze the current rules of a ruleset into a persisted, reusable snapshot."""
    ruleset_check(payload.ruleset_id)
    try:
        row = RuleSnapshotService().create_snapshot(
            ruleset_id=payload.ruleset_id,
            name=payload.name or payload.ruleset_id,
            source_mode=payload.source_mode or "manual",
            notes=payload.notes or "",
            created_by=payload.created_by or current_user.email or current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return RuleSnapshotResponse(**row)


@router.get("/snapshots", response_model=list[RuleSnapshotResponse], summary="List rule configuration snapshots")
def list_rule_snapshots(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> list[RuleSnapshotResponse]:
    """Return saved rule-configuration snapshots accessible to caller's organizations."""
    all_snapshots = RuleSnapshotService().list_snapshots()
    if profiles.is_superadmin(current_user.id):
        return [RuleSnapshotResponse(**r) for r in all_snapshots]
    org_ids = memberships.org_ids_for_user(current_user.id)
    allowed_rulesets = set()
    for org_id in org_ids:
        allowed_rulesets.update(ruleset_access.list_org_grants(org_id))
    return [
        RuleSnapshotResponse(**r)
        for r in all_snapshots
        if (r.get("source_ruleset_id") or r.get("ruleset_id") or "") in allowed_rulesets
    ]


@router.get("/snapshots/{snapshot_id}", response_model=RuleSnapshotResponse, summary="Get one rule snapshot")
def get_rule_snapshot(
    snapshot_id: int,
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleSnapshotResponse:
    """Retrieve one saved rule-configuration snapshot by ID."""
    row = RuleSnapshotService().get_snapshot(snapshot_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Snapshot {snapshot_id} not found.")
    ruleset_check(row.get("source_ruleset_id") or row.get("ruleset_id"))
    return RuleSnapshotResponse(**row)


@router.delete("/snapshots/{snapshot_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a rule snapshot")
def delete_rule_snapshot(
    snapshot_id: int,
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> None:
    """Delete a saved rule-configuration snapshot."""
    svc = RuleSnapshotService()
    existing = svc.get_snapshot(snapshot_id)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Snapshot {snapshot_id} not found.")
    ruleset_check(existing.get("source_ruleset_id") or existing.get("ruleset_id"))
    svc.delete_snapshot(snapshot_id)


@flexible_router.get("/snapshots/{snapshot_id}/pdf", summary="Download a rule snapshot as a structured PDF")
def download_rule_snapshot_pdf(
    snapshot_id: int,
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker_flexible)],
):
    """Render and return a snapshot's frozen rule configuration as a PDF spec sheet."""
    svc = RuleSnapshotService()
    snapshot = svc.get_snapshot(snapshot_id)
    if not snapshot:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Snapshot {snapshot_id} not found.")
    ruleset_check(snapshot.get("source_ruleset_id") or snapshot.get("ruleset_id"))
    rules = svc.get_snapshot_rules(snapshot_id)

    from app.services.pdf_report_service import render_snapshot_pdf

    pdf_bytes = render_snapshot_pdf(snapshot, rules)
    filename = f"{(snapshot.get('name') or 'rule_configuration').replace(' ', '_')}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
