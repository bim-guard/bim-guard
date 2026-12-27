"""Sub-router for document ingestion and LlamaIndex rule-draft extraction routes."""

from __future__ import annotations

import asyncio
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse

from app.api.dependencies import (
    get_document_access_service,
    get_documents_service,
    get_membership_service,
    get_profile_service,
    get_ruleset_access_service,
)
from app.api.documents import (
    DocumentAccessChecker,
    _resolve_llm_organization_id,
    get_document_access_checker,
    get_document_access_checker_flexible,
)
from app.auth import CurrentUser, get_current_user
from app.logging_config import get_logger
from app.modules.contracts import (
    DocumentElementBbox,
    DocumentElementWithDrafts,
    DocumentIngestResponse,
    DraftSourceMapResponse,
    DraftSourceSummary,
    RuleCreateRequest,
    RuleDraftExtractionRequest,
    RuleExtractionDraft,
    RuleExtractionDraftListResponse,
    RuleExtractionProgressResponse,
)
from app.services.document_access_service import DocumentAccessService
from app.services.documents_service import DocumentService
from app.services.membership_service import MembershipService
from app.services.profile_service import ProfileService
from app.services.rule_extraction_service import (
    RuleExtractionService,
    RuleGenerationFailedError,
)
from app.services.rule_source_mapping import group_rows_by_element
from app.services.ruleset_access_service import RulesetAccessService

logger = get_logger(__name__)

router = APIRouter()
flexible_router = APIRouter()

#: Seconds between ``progress`` events on an extraction stream -- each one is
#: also what keeps the Cloudflare Tunnel from timing the connection out.
_EXTRACTION_STREAM_INTERVAL_SECONDS = 3.0

#: Extraction runs whose stream's client went away. Held so the event loop
#: doesn't garbage-collect them mid-run: the drafts still get saved, the same
#: as when a tab closed on the old blocking request.
_detached_extractions: set[asyncio.Task] = set()


def _sse(
    event: str,
    payload: RuleExtractionProgressResponse | RuleExtractionDraftListResponse,
) -> str:
    return f"event: {event}\ndata: {payload.model_dump_json()}\n\n"


def _on_detached_extraction_done(task: asyncio.Task) -> None:
    _detached_extractions.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("Detached rule-draft extraction failed: %s", task.exception())


async def _stream_rule_extraction(document_id: int, extraction):
    """Run ``extraction`` as a task, emitting SSE progress until it finishes."""
    from app.services import extraction_progress

    extraction_progress.start(document_id, total=0)
    task = asyncio.ensure_future(extraction)
    finished = False
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=_EXTRACTION_STREAM_INTERVAL_SECONDS)
            if task.done():
                break
            progress = extraction_progress.snapshot(document_id)
            yield _sse(
                "progress",
                RuleExtractionProgressResponse(
                    document_id=document_id,
                    total=progress.total if progress else 0,
                    completed=progress.completed if progress else 0,
                    status="running",
                ),
            )
        finished = True
        try:
            result = task.result()
        except Exception as exc:  # noqa: BLE001 - reported to the client as the stream's error event
            if not isinstance(exc, RuleGenerationFailedError):
                logger.exception("Rule-draft extraction failed document_id=%d", document_id)
            extraction_progress.fail(document_id, str(exc))
            yield _sse(
                "error",
                RuleExtractionProgressResponse(document_id=document_id, status="failed", error=str(exc)),
            )
            return
        yield _sse("result", result)
    finally:
        if not finished and not task.done():
            _detached_extractions.add(task)
            task.add_done_callback(_on_detached_extraction_done)


@router.post(
    "/{document_id}/ingest",
    response_model=DocumentIngestResponse,
    summary="Run LlamaIndex ingestion (clause metadata + deontic extraction) over a document",
)
async def ingest_document(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DocumentIngestResponse:
    """Ingest an already-uploaded document's DocLang-derived text via LlamaIndexIngestor."""
    access_checker(document_id, for_mutation=True)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    text = service.get_document_text(doc)
    if not text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Document has no extracted text to ingest.",
        )

    extraction_service = RuleExtractionService()
    nodes = await extraction_service.ingest_with_llamaindex(
        document_id, text, organization_id=doc.get("organization_id")
    )
    deontic_count = sum(len(node.deontic_statements) for node in nodes)

    return DocumentIngestResponse(
        document_id=document_id,
        nodes=nodes,
        deontic_statement_count=deontic_count,
    )


@router.post(
    "/{document_id}/rules/extract-drafts",
    response_model=RuleExtractionDraftListResponse,
    summary="Extract reviewable rule drafts from a document via LlamaIndex",
)
async def extract_rule_drafts(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    document_access: Annotated[DocumentAccessService, Depends(get_document_access_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    model: Optional[str] = None,
    organization_id: Optional[int] = Query(
        None, description="Organization whose LLM provider key to use; defaults to the caller's."
    ),
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
    body: Optional[RuleDraftExtractionRequest] = None,
    accept: Annotated[Optional[str], Header()] = None,
) -> RuleExtractionDraftListResponse:
    """Ingest a document and generate LlamaIndex rule drafts awaiting review."""
    access_checker(document_id, for_mutation=True)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    scoped_text = body.text if body and body.text else None
    text = scoped_text or service.get_document_text(doc)
    if not text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Document has no extracted text to extract rules from.",
        )

    llm_org_id = _resolve_llm_organization_id(
        document_id, doc, organization_id, x_org_id, current_user, memberships, document_access, profiles
    )
    extraction_service = RuleExtractionService()

    async def run_extraction() -> RuleExtractionDraftListResponse:
        drafts = await extraction_service.extract_rule_drafts(
            document_id,
            text,
            model=model,
            organization_id=llm_org_id,
            doclang_xml=None if scoped_text else service.get_doclang_content(doc),
            element_bboxes=None if scoped_text else service.get_element_bboxes(doc),
        )
        if llm_org_id is not None:
            for batch_ruleset_id in {d.proposed_rule.ruleset_id for d in drafts if d.proposed_rule.ruleset_id}:
                ruleset_access.add_org_grant(llm_org_id, batch_ruleset_id)
        return RuleExtractionDraftListResponse(drafts=drafts)

    if accept and "text/event-stream" in accept:
        return StreamingResponse(
            _stream_rule_extraction(document_id, run_extraction()),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    try:
        return await run_extraction()
    except RuleGenerationFailedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "/{document_id}/rules/extract-progress",
    response_model=RuleExtractionProgressResponse,
    summary="Poll progress of an in-flight or recent rule-draft extraction",
)
def get_rule_extraction_progress(
    document_id: int,
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> RuleExtractionProgressResponse:
    """Return how many of a document's clause-nodes have finished extraction."""
    access_checker(document_id)
    from app.services.extraction_progress import snapshot as progress_snapshot

    progress = progress_snapshot(document_id)
    if progress is None:
        return RuleExtractionProgressResponse(document_id=document_id)
    return RuleExtractionProgressResponse(
        document_id=document_id,
        total=progress.total,
        completed=progress.completed,
        status=progress.status,
        error=progress.error,
    )


@router.get(
    "/{document_id}/rules/drafts",
    response_model=RuleExtractionDraftListResponse,
    summary="List rule extraction drafts for a document",
)
def list_rule_drafts(
    document_id: int,
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> RuleExtractionDraftListResponse:
    """Return all extraction drafts for one document, newest first."""
    access_checker(document_id)
    from app.services.rule_draft_service import RuleDraftService

    rows = RuleDraftService().list_drafts(document_id)
    return RuleExtractionDraftListResponse(
        drafts=[RuleExtractionDraft.model_validate(row) for row in rows]
    )


@router.get(
    "/{document_id}/draft-source-map",
    response_model=DraftSourceMapResponse,
    summary="Every pending extraction draft for this document, mapped against its exact source element",
)
def get_document_draft_source_map(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DraftSourceMapResponse:
    """Group this document's pending drafts by the exact element each was extracted from."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    from app.services.rule_draft_service import RuleDraftService

    elements = [DocumentElementBbox(**record) for record in service.get_element_bboxes(doc)]
    rows = RuleDraftService().list_drafts(document_id)
    by_element, unmapped, orphaned = group_rows_by_element(elements, rows)

    def _summary(row: dict, match_status: str) -> DraftSourceSummary:
        proposed = row.get("proposed_rule") or {}
        clause = row.get("clause") or {}
        return DraftSourceSummary(
            id=row["id"],
            status=row.get("status") or "pending_review",
            rule_id=proposed.get("rule_id"),
            description=proposed.get("description"),
            severity=proposed.get("severity"),
            confidence=row.get("confidence") or 0.8,
            extraction_method=row.get("extraction_method") or "litellm_legacy",
            source_page_number=clause.get("page_number"),
            source_bbox=row.get("bbox") or clause.get("bbox"),
            source_element_id=row.get("source_element_id"),
            match_status=match_status,
            proposed_rule=RuleCreateRequest.model_validate(proposed) if proposed else None,
        )

    elements_with_drafts = [
        DocumentElementWithDrafts(
            **el.model_dump(),
            drafts=[_summary(row, "exact") for row in by_element.get(el.element_id, [])],
        )
        for el in elements
    ]
    return DraftSourceMapResponse(
        document_id=document_id,
        elements=elements_with_drafts,
        unmapped_drafts=[_summary(row, "unmapped") for row in unmapped],
        orphaned_drafts=[_summary(row, "orphaned") for row in orphaned],
    )


@flexible_router.get(
    "/{document_id}/rules/drafts/ids-preview",
    summary="Preview the IDS XML that would be produced by a document's rule drafts",
)
def preview_rule_drafts_ids(
    document_id: int,
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker_flexible)],
) -> Response:
    """Render an IDS preview from a document's extraction drafts, before promotion."""
    access_checker(document_id)
    from app.modules.contracts import RuleExtractionDraft as _RuleExtractionDraft
    from app.modules.rule_builder.ids_exporter import translate_rule_drafts_to_ids
    from app.services.rule_draft_service import RuleDraftService

    rows = RuleDraftService().list_drafts(document_id)
    drafts = [_RuleExtractionDraft.model_validate(row) for row in rows]
    try:
        xml_content = translate_rule_drafts_to_ids(drafts)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return Response(content=xml_content, media_type="application/xml")
