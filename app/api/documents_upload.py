"""Sub-router for document upload URLs, upload confirmation, Google Drive import, and DocLang generation."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.api.dependencies import (
    get_document_access_service,
    get_documents_service,
    get_membership_service,
    get_parsing_engine_instances_service,
    get_permission_service,
    get_profile_service,
)
from app.api import documents as _documents_api
from app.api.documents import (
    DocumentAccessChecker,
    get_document_access_checker,
)
from app.auth import CurrentUser, get_current_user
from app.document_upload_validation import safe_upload_name, validate_document_upload
from app.logging_config import get_logger
from app.modules.contracts import (
    DocumentConfirmRequest,
    DocumentDetailResponse,
    GenerateDoclangRequest,
    GoogleDriveImportRequest,
    GoogleDriveImportResponse,
    GoogleDriveImportResult,
    UploadUrlRequest,
    UploadUrlResponse,
)
from app.modules.document_parsing.document_extractor import NoParsingEngineConfiguredError
from app.modules.permissions import Action
from app.services.document_access_service import DocumentAccessService
from app.services.documents_service import DocumentService
from app.services.membership_service import MembershipService
from app.services.parsing_engine_instances_service import ParsingEngineInstancesService
from app.services.permission_service import PermissionService
from app.services.profile_service import ProfileService

logger = get_logger(__name__)

router = APIRouter()


def _resolve_parsing_instance(
    engine_instance: str,
    organization_id: int | None,
    instances_service: ParsingEngineInstancesService,
) -> dict | None:
    """Resolve which parsing engine instance an upload should use."""
    clean_instance_name = (engine_instance or "").strip()
    if clean_instance_name:
        resolved = None
        if organization_id is not None:
            resolved = instances_service.get_by_name(organization_id, clean_instance_name)
        if not resolved:
            resolved = instances_service.get_by_name(None, clean_instance_name)
        if not resolved:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Parsing engine instance '{clean_instance_name}' is not configured.",
            )
        return resolved
    if organization_id is not None:
        return instances_service.get_effective_default(organization_id)
    return instances_service.get_default(None)


def _no_parsing_engine_detail(
    organization_id: int | None,
    current_user: CurrentUser,
    permissions: PermissionService,
) -> str:
    """Build a permission-aware error message for a failed upload with no parsing engine."""
    can_self_serve = (
        organization_id is not None
        and permissions.can(organization_id, current_user.id, Action.MANAGE_PARSING_ENGINES)
    )
    if can_self_serve:
        return (
            "No document parsing engine is configured. Add a Docling instance under "
            "Admin → External Providers → Document Parsing."
        )
    return (
        "No document parsing engine is configured for this organization. "
        "Ask an organization owner or admin to configure one."
    )


@router.post(
    "/upload-url",
    response_model=UploadUrlResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Get a short-lived presigned URL to upload a document directly to storage",
)
def get_document_upload_url(
    payload: UploadUrlRequest,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    service: Annotated[DocumentService, Depends(get_documents_service)],
) -> UploadUrlResponse:
    """Generate a direct-to-cloud upload URL for a document."""
    if payload.md5_hash:
        existing_doc = service.find_by_md5(payload.md5_hash)
        if existing_doc and existing_doc.get("storage_reference"):
            return UploadUrlResponse(
                signed_url=None,
                storage_reference=existing_doc["storage_reference"],
                token="",
                already_exists=True,
            )

    from app.services.object_storage import ObjectStorage

    storage = ObjectStorage()
    try:
        res = storage.create_presigned_upload_url(payload.file_name, "docs")
        return UploadUrlResponse(
            signed_url=res["signed_url"],
            storage_reference=res["storage_reference"],
            token=res["token"],
            already_exists=False,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to generate upload URL: {exc}",
        )


@router.post(
    "/confirm",
    response_model=DocumentDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Confirm document upload",
)
def confirm_document_upload(
    payload: DocumentConfirmRequest,
    background_tasks: BackgroundTasks,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    instances_service: Annotated[ParsingEngineInstancesService, Depends(get_parsing_engine_instances_service)],
    document_access: Annotated[DocumentAccessService, Depends(get_document_access_service)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
    permissions: Annotated[PermissionService, Depends(get_permission_service)],
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> DocumentDetailResponse:
    """Confirm a direct-to-cloud document upload."""
    target_org_id = payload.organization_id
    if current_user is not None and not profiles.is_superadmin(current_user.id):
        user_orgs = memberships.org_ids_for_user(current_user.id) if memberships else []
        if target_org_id is not None:
            if target_org_id not in user_orgs:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"You do not belong to organization {target_org_id}.",
                )
        elif user_orgs:
            target_org_id = next(iter(user_orgs))

    try:
        resolved_instance = (
            _resolve_parsing_instance(payload.engine_instance, target_org_id, instances_service)
            if payload.generate_doclang
            else None
        )

        row, _created = service.register_pending_document(
            filename=payload.file_name,
            storage_reference=payload.storage_reference,
            md5_hash=payload.md5_hash,
            doc_type=payload.doc_type,
            project_code=payload.project_code,
            originator=payload.originator or "",
            suitability_code=payload.suitability_code,
            revision_code=payload.revision_code,
        )

        has_text = bool(row.get("doclang_xml") or row.get("doclang_storage_path"))
        if _created or not has_text:
            background_tasks.add_task(
                service.process_pending_document_background,
                document_id=row["id"],
                filename=payload.file_name,
                storage_reference=row.get("file_path") or payload.storage_reference,
                parser=payload.parser,
                instance=resolved_instance if payload.generate_doclang else None,
            )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except NoParsingEngineConfiguredError as exc:
        if exc.had_instance:
            logger.warning("Parsing engine failed during upload: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"{exc} Check that the parsing service is running, or choose a different instance.",
            ) from exc
        detail = _no_parsing_engine_detail(payload.organization_id, current_user, permissions)
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail) from exc

    if target_org_id is not None:
        document_access.add_org_grant(target_org_id, row["id"])

    return _documents_api._row_to_detail_response(row, service)


@router.post(
    "/import/google-drive",
    response_model=GoogleDriveImportResponse,
    summary="Import one or more documents from Google Drive share links",
)
async def import_from_google_drive(
    payload: GoogleDriveImportRequest,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    instances_service: Annotated[
        ParsingEngineInstancesService, Depends(get_parsing_engine_instances_service)
    ],
) -> GoogleDriveImportResponse:
    """Fetch one or more publicly link-shared Google Drive files and ingest them."""
    from app.services.google_drive_service import GoogleDriveError, GoogleDriveService

    resolved_instance = _resolve_parsing_instance(payload.engine_instance or "", None, instances_service)
    drive = GoogleDriveService()

    results: list[GoogleDriveImportResult] = []
    for url in payload.urls:
        try:
            filename, _mimetype, content = await run_in_threadpool(drive.fetch, url)
            clean_filename = safe_upload_name(filename)
            error_msg = validate_document_upload(clean_filename, _mimetype, content)
            if error_msg:
                results.append(GoogleDriveImportResult(url=url, ok=False, error=error_msg))
                continue

            row, _created = await run_in_threadpool(
                service.ingest_uploaded_bytes,
                clean_filename,
                content,
                doc_type=payload.doc_type or "Specification",
                project_code=payload.project_code or "",
                originator=payload.originator or "",
                suitability_code=payload.suitability_code or "S0",
                revision_code=payload.revision_code or "P01.01",
                parser=(payload.parser or "auto").strip().lower(),
                instance=resolved_instance,
            )
            results.append(GoogleDriveImportResult(url=url, ok=True, document=_documents_api._row_to_detail_response(row, service)))
        except (GoogleDriveError, ValueError, RuntimeError) as exc:
            logger.warning("Google Drive import failed url=%s error=%s", url, exc)
            results.append(GoogleDriveImportResult(url=url, ok=False, error=str(exc)))
        except Exception as exc:  # noqa: BLE001 - one bad link must not abort the batch
            logger.exception("Google Drive import failed unexpectedly url=%s", url)
            results.append(GoogleDriveImportResult(url=url, ok=False, error=str(exc)))

    return GoogleDriveImportResponse(results=results)


@router.post(
    "/{document_id}/generate-doclang",
    response_model=DocumentDetailResponse,
    summary="Generate and persist DocLang XML for a document whose generation was deferred",
)
async def generate_document_doclang(
    document_id: int,
    payload: GenerateDoclangRequest,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    instances_service: Annotated[
        ParsingEngineInstancesService, Depends(get_parsing_engine_instances_service)
    ],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DocumentDetailResponse:
    """Run extraction against an already-stored file and persist its DocLang XML."""
    access_checker(document_id, for_mutation=True)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    if payload.start_page is not None or payload.end_page is not None:
        if payload.start_page is None or payload.end_page is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Both start_page and end_page are required to limit extraction to a page range.",
            )
        filename = doc.get("filename", "")
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A page range can only be applied to PDF documents.",
            )
        if payload.start_page < 1 or payload.end_page < payload.start_page:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="start_page must be 1 or greater and end_page must be >= start_page.",
            )

    resolved_instance = _resolve_parsing_instance(payload.engine_instance or "", None, instances_service)
    clean_parser = (payload.parser or "auto").strip().lower()
    try:
        updated = await asyncio.wait_for(
            run_in_threadpool(
                service.generate_doclang_for_existing,
                document_id,
                clean_parser,
                resolved_instance,
                start_page=payload.start_page,
                end_page=payload.end_page,
            ),
            timeout=75.0,
        )
    except asyncio.TimeoutError as exc:
        logger.warning("DocLang generation for document %d timed out after 75s", document_id)
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=(
                "DocLang conversion for this document timed out (exceeded 75s). "
                "Large documents like complete building codes or specifications can take "
                "several minutes on CPU; consider extracting smaller sections or uploading with a page range."
            ),
        ) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _documents_api._row_to_detail_response(updated, service)
