"""FastAPI router for document management and text extraction."""

import hashlib
import mimetypes
from typing import Annotated, Optional

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Response,
    status,
)
from fastapi.responses import FileResponse

from app.api.dependencies import (
    get_audit_log_service,
    get_document_access_service,
    get_documents_service,
    get_membership_service,
    get_profile_service,
)
from app.auth import CurrentUser, get_current_user, get_current_user_flexible
from app.logging_config import get_logger
from app.modules.contracts import (
    CDEState,
    DocumentDetailResponse,
    DocumentResponse,
    DocumentUpdateRequest,
)
from app.services.audit_log_service import AuditLogService
from app.services.cde_state_machine import CDEStateMachine
from app.services.document_access_service import DocumentAccessService
from app.services.document_orchestrator_service import DocumentOrchestratorService
from app.services.documents_service import DocumentService
from app.services.membership_service import MembershipService
from app.services.profile_service import ProfileService

logger = get_logger(__name__)

# Documents are a shared global library gated by organization grants (see
# DocumentAccessService), the same shape as the rules catalog -- not a
# per-user or per-project owned resource. So, like app/api/rules.py, this
# requires sign-in at the router level rather than resource-by-resource
# ownership checks that don't fit the data model.
router = APIRouter(dependencies=[Depends(get_current_user)])

# A second router, mounted at the same prefix (see app/main.py), for the
# handful of routes the frontend opens via plain `<a href>`/`window.location`
# browser navigation rather than `fetch` -- those can't carry a custom
# `Authorization` header, so they need `get_current_user_flexible` (bearer
# token via header OR `?token=`) instead of `router`'s blanket
# header-only `get_current_user`.
flexible_router = APIRouter(dependencies=[Depends(get_current_user_flexible)])


def _require_document_grant(
    document_id: Optional[int],
    current_user: CurrentUser,
    memberships: MembershipService,
    document_access: DocumentAccessService,
    profiles: ProfileService,
    *,
    for_mutation: bool = False,
) -> None:
    """Raise 403 unless *current_user* may access or mutate *document_id*.

    Documents are global records whose access is gated by organization grants
    (via ``organization_document_grants``). A superadmin bypasses the check.
    For regular users, at least one of their organizations must hold a grant
    for this document.
    """
    if document_id is None:
        return
    if profiles.is_superadmin(current_user.id):
        return

    org_ids = memberships.org_ids_for_user(current_user.id)
    for org_id in org_ids:
        if document_id in document_access.list_org_grants(org_id):
            if for_mutation:
                role = memberships.role_for_user(org_id, current_user.id)
                if role not in ("owner", "admin", "member"):
                    continue
            return

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Document {document_id} not found.",
    )


class DocumentAccessChecker:
    """Callable wrapper around :func:`_require_document_grant`."""

    def __init__(
        self,
        current_user: CurrentUser,
        memberships: MembershipService,
        document_access: DocumentAccessService,
        profiles: ProfileService,
    ) -> None:
        self._current_user = current_user
        self._memberships = memberships
        self._document_access = document_access
        self._profiles = profiles

    def __call__(self, document_id: Optional[int], *, for_mutation: bool = False) -> None:
        _require_document_grant(
            document_id,
            self._current_user,
            self._memberships,
            self._document_access,
            self._profiles,
            for_mutation=for_mutation,
        )


def get_document_access_checker(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    document_access: Annotated[DocumentAccessService, Depends(get_document_access_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> DocumentAccessChecker:
    """Dependency factory for :class:`DocumentAccessChecker`."""
    return DocumentAccessChecker(current_user, memberships, document_access, profiles)


def get_document_access_checker_flexible(
    current_user: Annotated[CurrentUser, Depends(get_current_user_flexible)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    document_access: Annotated[DocumentAccessService, Depends(get_document_access_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> DocumentAccessChecker:
    """Dependency factory for :class:`DocumentAccessChecker` on flexible routes."""
    return DocumentAccessChecker(current_user, memberships, document_access, profiles)


@router.get("", response_model=list[DocumentResponse], summary="List all uploaded specification documents")
def list_documents(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    service: Annotated[DocumentService, Depends(get_documents_service)],
    response: Response,
    document_access: Annotated[DocumentAccessService, Depends(get_document_access_service)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
    organization_id: Optional[int] = Query(None, description="Filter by organization ID"),
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> list[DocumentResponse]:
    """Retrieve all specification documents, optionally filtered by organization grants."""
    response.headers["Cache-Control"] = "private, max-age=5, stale-while-revalidate=30"
    rows = service.list_documents()

    effective_org_id: Optional[int] = organization_id
    if effective_org_id is None and x_org_id and x_org_id.strip().isdigit():
        effective_org_id = int(x_org_id.strip())

    if effective_org_id is not None:
        allowed_ids = set(document_access.list_org_grants(effective_org_id))
        rows = [r for r in rows if r["id"] in allowed_ids]
    elif not profiles.is_superadmin(current_user.id):
        user_org_ids = memberships.org_ids_for_user(current_user.id)
        allowed_ids: set[int] = set()
        for oid in user_org_ids:
            allowed_ids.update(document_access.list_org_grants(oid))
        rows = [r for r in rows if r["id"] in allowed_ids]
    # `documents` rows carry no `created_at`/`updated_at` column, so the ETag
    # is derived from the rows' own content (not just their count) — otherwise
    # an edit or DocLang generation that doesn't change the row count would
    # produce an identical ETag and get cached clients stuck on a 304 forever.
    etag = f'"{hashlib.sha256(repr(rows).encode()).hexdigest()[:16]}"'
    response.headers["ETag"] = etag
    if if_none_match and if_none_match.strip() == etag:
        response.status_code = status.HTTP_304_NOT_MODIFIED
        return []
    res = []
    for r in rows:
        char_count = r.get("char_count") or 0
        # DOCUMENT_SUMMARY_COLUMNS deliberately omits the (possibly large,
        # possibly offloaded) doclang_xml column from this list scan, so
        # has_doclang/size can't be read off it directly here — char_count
        # is a reliable cheap proxy since it's derived from DocLang XML
        # only when DocLang was actually generated.
        has_doclang = char_count > 0 or bool(r.get("doclang_storage_path"))
        res.append(
            DocumentResponse(
                id=r["id"],
                filename=r.get("filename", "document"),
                doc_type=r.get("doc_type") or "Specification",
                file_path=r.get("file_path"),
                upload_date=r.get("upload_date"),
                text_preview=r.get("text_preview") or "",
                char_count=char_count,
                has_doclang=has_doclang,
                doclang_storage_path=r.get("doclang_storage_path"),
                doclang_archive_path=r.get("doclang_archive_path"),
                doclang_xml="",
                project_code=r.get("project_code", ""),
                originator=r.get("originator", ""),
                volume_system=r.get("volume_system", ""),
                level=r.get("level", ""),
                type=r.get("type", ""),
                role=r.get("role", ""),
                number=r.get("number", ""),
                suitability_code=r.get("suitability_code", "S0"),
                revision_code=r.get("revision_code", "P01.01"),
                cde_state=r.get("cde_state") or "WIP",
            )
        )
    return res


@router.get("/{document_id}", response_model=DocumentDetailResponse, summary="Get document details & DocLang-derived text")
def get_document(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    response: Response,
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DocumentDetailResponse:
    """Retrieve a document by ID including its full plain text, derived from DocLang."""
    access_checker(document_id)
    response.headers["Cache-Control"] = "private, max-age=10, stale-while-revalidate=60"
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    text = service.get_document_text(doc)
    return DocumentDetailResponse(
        id=doc["id"],
        filename=doc.get("filename", "document"),
        doc_type=doc.get("doc_type") or "Specification",
        file_path=doc.get("file_path"),
        upload_date=doc.get("upload_date"),
        text=text,
        char_count=len(text),
        doclang_storage_path=doc.get("doclang_storage_path"),
        doclang_archive_path=doc.get("doclang_archive_path"),
        doclang_xml=service.get_doclang_content(doc),
        project_code=doc.get("project_code", ""),
        originator=doc.get("originator", ""),
        volume_system=doc.get("volume_system", ""),
        level=doc.get("level", ""),
        type=doc.get("type", ""),
        role=doc.get("role", ""),
        number=doc.get("number", ""),
        suitability_code=doc.get("suitability_code", "S0"),
        revision_code=doc.get("revision_code", "P01.01"),
        cde_state=doc.get("cde_state") or "WIP",
    )


@flexible_router.get("/{document_id}/file", summary="Download/stream the original uploaded document file")
def get_document_file(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker_flexible)],
) -> FileResponse:
    """Stream the original uploaded file bytes for the document viewer.

    Resolves `documents.file_path` via `ObjectStorage.materialize_local_path`
    — the same resolution path already used for re-extraction — so this
    works whether the file lives in Supabase Storage, on disk, or at a
    cached http(s) URL.
    """
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    file_path = doc.get("file_path")
    if not file_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} has no stored file.",
        )

    local_path = service.materialize_local_path(file_path)
    if local_path is None or not local_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Stored file for document {document_id} could not be resolved.",
        )

    filename = doc.get("filename") or local_path.name
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(path=local_path, media_type=media_type, filename=filename)


def _row_to_detail_response(row: dict, service: "DocumentService") -> DocumentDetailResponse:
    """Delegate to :meth:`DocumentOrchestratorService.row_to_detail_response`."""
    return DocumentOrchestratorService.row_to_detail_response(row, service)


def _resolve_llm_organization_id(
    document_id: int,
    doc: dict,
    requested_org_id: Optional[int],
    x_org_id: Optional[str],
    current_user: CurrentUser,
    memberships: MembershipService,
    document_access: DocumentAccessService,
    profiles: ProfileService,
) -> Optional[int]:
    """Delegate to :meth:`DocumentOrchestratorService.resolve_llm_organization_id`."""
    return DocumentOrchestratorService.resolve_llm_organization_id(
        document_id=document_id,
        doc=doc,
        requested_org_id=requested_org_id,
        x_org_id=x_org_id,
        user_id=current_user.id,
        user_org_ids=memberships.org_ids_for_user(current_user.id),
        is_superadmin=profiles.is_superadmin(current_user.id),
        org_grants_fn=document_access.list_org_grants,
    )


@router.put("/{document_id}", response_model=DocumentDetailResponse, summary="Update document")
def update_document(
    document_id: int,
    payload: DocumentUpdateRequest,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DocumentDetailResponse:
    """Update specification document metadata."""
    access_checker(document_id, for_mutation=True)
    existing = service.get_document(document_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    filename = payload.filename if payload.filename is not None else existing.get("filename", "")
    doc_type = payload.doc_type if payload.doc_type is not None else existing.get("doc_type", "Specification")

    target_cde_state = payload.cde_state.value if hasattr(payload.cde_state, "value") else payload.cde_state
    current_cde_state = existing.get("cde_state") or CDEState.WIP.value
    if target_cde_state is not None and target_cde_state != current_cde_state:
        # Route every document CDE state change through the same gate logic
        # projects use, instead of writing cde_state directly -- otherwise a
        # document could jump straight to PUBLISHED with no gate check.
        result = CDEStateMachine.evaluate_transition(
            current_cde_state,
            target_cde_state,
            filename=filename.strip(),
            approved_by=payload.approved_by or "",
            is_approved=bool(payload.approved_by),
        )
        if not result.allowed:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result.reason)

    service.update_document(
        document_id,
        filename=filename.strip(),
        doc_type=doc_type,
        project_code=payload.project_code,
        originator=payload.originator,
        suitability_code=payload.suitability_code,
        revision_code=payload.revision_code,
        cde_state=target_cde_state,
    )
    updated = service.get_document(document_id) or existing
    text = service.get_document_text(updated)

    return DocumentDetailResponse(
        id=updated["id"],
        filename=updated.get("filename", filename),
        doc_type=updated.get("doc_type") or doc_type or "Specification",
        file_path=updated.get("file_path"),
        upload_date=updated.get("upload_date"),
        text=text,
        char_count=len(text),
        doclang_storage_path=updated.get("doclang_storage_path"),
        doclang_archive_path=updated.get("doclang_archive_path"),
        doclang_xml=service.get_doclang_content(updated),
        project_code=updated.get("project_code", ""),
        originator=updated.get("originator", ""),
        volume_system=updated.get("volume_system", ""),
        level=updated.get("level", ""),
        type=updated.get("type", ""),
        role=updated.get("role", ""),
        number=updated.get("number", ""),
        suitability_code=updated.get("suitability_code", "S0"),
        revision_code=updated.get("revision_code", "P01.01"),
        cde_state=updated.get("cde_state") or "WIP",
    )


@router.get("/{document_id}/doclang", summary="Retrieve raw DocLang XML content")
def get_document_doclang(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> Response:
    """Retrieve canonical DocLang XML export (including OTSL tables) for a document."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    xml_content = service.get_doclang_content(doc)
    if not xml_content.strip():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} has no DocLang XML available.",
        )
    return Response(
        content=xml_content,
        media_type="application/xml",
        headers={"Cache-Control": "private, max-age=3600, stale-while-revalidate=86400"},
    )


@flexible_router.get("/{document_id}/assets/{filename}", summary="Stream an embedded DocLang picture/asset")
def get_document_asset(
    document_id: int,
    filename: str,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker_flexible)],
) -> Response:
    """Resolve a `assets/{filename}` reference from a document's DocLang XML to bytes.

    DocLang XML embeds pictures as `src="assets/asset_N.png"` relative
    references (see `DocLangAssetManager`) rather than inline data URIs once
    offloaded; this endpoint is what the rendered-view `<img src>` points at.
    On `flexible_router` (not `router`) so it works as a bare browser-loaded
    `<img src>` via `?token=`, the same pattern as `/file` and `/export-doclang`.
    """
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    asset_bytes = service.get_asset_bytes(doc, filename)
    if asset_bytes is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Asset '{filename}' not found for document {document_id}.",
        )
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return Response(
        content=asset_bytes,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600, stale-while-revalidate=86400"},
    )


@flexible_router.get("/{document_id}/export-doclang", summary="Export document as DocLang archive (.dclx)")
def export_document_doclang_archive(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker_flexible)],
    redirect: bool = Query(
        default=False,
        description="Redirect to direct signed storage URL if archive is pre-persisted in Supabase Storage",
    ),
) -> Response:
    """Package document into a standardized DocLang archive (.dclx) zip bundle.

    Contains document.xml and manifest.json, directly loadable in the official
    DocLang Viewer (doclang-project/viewer). If redirect=true and the archive
    is pre-persisted in Supabase Storage, returns a 307 temporary redirect to the signed URL.
    """
    from fastapi.responses import RedirectResponse

    access_checker(document_id)

    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    if redirect and hasattr(service, "get_doclang_archive_signed_url"):
        signed_url = service.get_doclang_archive_signed_url(doc)
        if signed_url:
            return RedirectResponse(url=signed_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    archive_bytes = None
    if hasattr(service, "get_doclang_archive_bytes"):
        archive_bytes = service.get_doclang_archive_bytes(doc)

    if archive_bytes is None:
        xml_content = service.get_doclang_content(doc)
        if not xml_content.strip():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document {document_id} has no DocLang XML to export.",
            )
        if hasattr(service, "build_doclang_archive"):
            archive_bytes = service.build_doclang_archive(doc, xml_content)
        else:
            import io
            import json
            import zipfile

            filename = doc.get("filename") or f"document_{document_id}"
            manifest = {
                "format": "doclang-archive",
                "version": "1.0",
                "document_name": filename,
                "entrypoint": "document.xml",
                "created_by": "BIM-Guard DocLang Engine",
                "metadata": {
                    "project_code": doc.get("project_code", ""),
                    "originator": doc.get("originator", ""),
                    "cde_state": doc.get("cde_state", ""),
                    "suitability_code": doc.get("suitability_code", ""),
                    "revision_code": doc.get("revision_code", ""),
                },
            }
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("document.xml", xml_content.encode("utf-8"))
                zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
            archive_bytes = buf.getvalue()

    filename = doc.get("filename") or f"document_{document_id}"
    base_name = filename.rsplit(".", 1)[0]
    archive_name = f"{base_name}.dclx"

    headers = {
        "Content-Disposition": f'attachment; filename="{archive_name}"',
        "Cache-Control": "private, max-age=3600, stale-while-revalidate=86400",
    }
    return Response(
        content=archive_bytes,
        media_type="application/zip",
        headers=headers,
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete document")
def delete_document(
    document_id: int,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
    audit_log: Annotated[AuditLogService, Depends(get_audit_log_service)],
) -> None:
    """Delete a document record and its stored file."""
    access_checker(document_id, for_mutation=True)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    service.delete_document_with_file(document_id)
    audit_log.record(
        actor_id=current_user.id,
        actor_email=current_user.email,
        action="document.deleted",
        resource_type="document",
        resource_id=document_id,
        metadata={"filename": doc.get("filename")},
    )


from app.api.documents_extraction import (  # noqa: E402
    extract_rule_drafts,
    get_document_draft_source_map,
    get_rule_extraction_progress,
    ingest_document,
    list_rule_drafts,
    preview_rule_drafts_ids,
)
from app.api.documents_extraction import flexible_router as _extraction_flexible_router
from app.api.documents_extraction import router as _extraction_router
from app.api.documents_sections import (  # noqa: E402
    export_document_sections_tree,
    get_document_element_bboxes,
    get_document_rule_source_map,
    get_document_sections,
    get_document_sections_graph,
    get_document_sections_tree,
    import_document_sections_tree,
    regenerate_document_sections_tree,
)
from app.api.documents_sections import flexible_router as _sections_flexible_router
from app.api.documents_sections import router as _sections_router
from app.api.documents_upload import (  # noqa: E402
    _no_parsing_engine_detail,
    _resolve_parsing_instance,
    confirm_document_upload,
    generate_document_doclang,
    get_document_upload_url,
    import_from_google_drive,
)
from app.api.documents_upload import router as _upload_router

__all__ = [
    "router",
    "flexible_router",
    "_no_parsing_engine_detail",
    "_resolve_parsing_instance",
    "get_document_upload_url",
    "confirm_document_upload",
    "import_from_google_drive",
    "generate_document_doclang",
    "extract_rule_drafts",
    "ingest_document",
    "get_rule_extraction_progress",
    "list_rule_drafts",
    "get_document_draft_source_map",
    "preview_rule_drafts_ids",
    "get_document_sections",
    "get_document_sections_tree",
    "regenerate_document_sections_tree",
    "export_document_sections_tree",
    "import_document_sections_tree",
    "get_document_sections_graph",
    "get_document_element_bboxes",
    "get_document_rule_source_map",
]

router.include_router(_upload_router)
router.include_router(_extraction_router)
router.include_router(_sections_router)
flexible_router.include_router(_extraction_flexible_router)
flexible_router.include_router(_sections_flexible_router)

