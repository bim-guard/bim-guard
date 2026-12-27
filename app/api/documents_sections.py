"""Sub-router for document sections, Smart TOC, Graph RAG, element bboxes, and rule source map."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile, status

from app.api.dependencies import (
    get_documents_service,
    get_graph_service,
    get_rules_service,
)
from app.api.documents import (
    DocumentAccessChecker,
    get_document_access_checker,
    get_document_access_checker_flexible,
)
from app.logging_config import get_logger
from app.modules.contracts import (
    DocumentElementBbox,
    DocumentElementBboxesResponse,
    DocumentElementWithRules,
    DocumentSection,
    DocumentSectionsResponse,
    DocumentSectionTreeResponse,
    RuleSourceMapResponse,
    RuleSourceSummary,
    SectionGraphResponse,
)
from app.modules.document_parsing.doclang_chunker import DocLangChunker
from app.modules.document_parsing.smart_toc_generator import build_smart_toc
from app.services.cache import cache_service
from app.services.document_graph_service import DocumentGraphService
from app.services.document_orchestrator_service import DocumentOrchestratorService
from app.services.documents_service import DocumentService
from app.services.graph_database import GraphService
from app.services.rule_source_mapping import group_rows_by_element
from app.services.rules_service import RuleService

logger = get_logger(__name__)

router = APIRouter()
flexible_router = APIRouter()


@router.get(
    "/{document_id}/sections",
    response_model=DocumentSectionsResponse,
    summary="List heading-delimited sections/paragraphs, for scoping rule extraction",
)
def get_document_sections(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DocumentSectionsResponse:
    """Split a document's DocLang XML into sections for scoped rule extraction."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    doclang_xml = service.get_doclang_content(doc).strip()
    chunks = DocLangChunker().chunk(doclang_xml) if doclang_xml else []
    sections = [
        DocumentSection(
            section_number=chunk.get("section_number"),
            section_name=chunk.get("section_name"),
            text=chunk.get("text", ""),
            char_count=chunk.get("char_count", 0),
        )
        for chunk in chunks
    ]
    return DocumentSectionsResponse(document_id=document_id, sections=sections)


async def _build_and_persist_smart_toc(
    document_id: int,
    doc: dict,
    service: DocumentService,
    graph_service: GraphService,
) -> DocumentSectionTreeResponse:
    """Delegate to :meth:`DocumentOrchestratorService.build_and_persist_smart_toc`."""
    return await DocumentOrchestratorService.build_and_persist_smart_toc(
        document_id, doc, service, graph_service
    )


@router.get(
    "/{document_id}/sections-tree",
    response_model=DocumentSectionTreeResponse,
    summary="Hierarchical, AI-arranged view of a document's sections, for scoping rule extraction",
)
async def get_document_sections_tree(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
    graph_service: Annotated[GraphService, Depends(get_graph_service)],
    regenerate: bool = Query(
        default=False,
        description="Force rebuild of TOC from DocLang XML, replacing the persisted DB and Graph records",
    ),
) -> DocumentSectionTreeResponse:
    """Nest a document's detected sections into a tree for the scope picker."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    cache_key = f"section_tree:{document_id}"
    if not regenerate:
        cached = cache_service.get(cache_key)
        if cached is not None:
            return DocumentSectionTreeResponse.model_validate(cached)

        saved_toc = service.get_toc_tree(doc)
        if saved_toc:
            cache_service.set(cache_key, saved_toc)
            return DocumentSectionTreeResponse.model_validate(saved_toc)

    return await _build_and_persist_smart_toc(document_id, doc, service, graph_service)


@router.post(
    "/{document_id}/sections-tree/regenerate",
    response_model=DocumentSectionTreeResponse,
    summary="Regenerate Smart TOC from DocLang XML and replace the persisted DB and Graph records",
)
async def regenerate_document_sections_tree(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
    graph_service: Annotated[GraphService, Depends(get_graph_service)],
) -> DocumentSectionTreeResponse:
    """Force re-extracting and rebuilding the Smart TOC, replacing the DB and Graph records."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    return await _build_and_persist_smart_toc(document_id, doc, service, graph_service)


@flexible_router.get(
    "/{document_id}/sections-tree/export",
    summary="Export document TOC as JSON or CSV",
)
async def export_document_sections_tree(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker_flexible)],
    graph_service: Annotated[GraphService, Depends(get_graph_service)],
    format: str = Query(
        default="json",
        pattern="^(json|csv)$",
        description="Export format: 'json' or 'csv'",
    ),
) -> Response:
    """Export the document's Table of Contents (TOC) as a downloadable JSON or CSV file."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    saved_toc = service.get_toc_tree(doc)
    if saved_toc:
        toc_resp = DocumentSectionTreeResponse.model_validate(saved_toc)
    else:
        toc_resp = await _build_and_persist_smart_toc(document_id, doc, service, graph_service)

    raw_filename = doc.get("filename") or f"document_{document_id}"
    base_name = raw_filename.rsplit(".", 1)[0]

    if format.lower() == "json":
        export_payload = {
            "document_id": document_id,
            "filename": raw_filename,
            "tree": [node.model_dump() for node in toc_resp.tree],
            "sections": [sec.model_dump() for sec in toc_resp.sections],
            "enhanced": toc_resp.enhanced,
        }
        json_content = json.dumps(export_payload, indent=2, ensure_ascii=False)
        return Response(
            content=json_content.encode("utf-8"),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{base_name}_toc.json"',
            },
        )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "id",
        "section_number",
        "section_name",
        "page_number",
        "end_page_number",
        "target_ifc_classes",
        "citations",
        "key_topics",
        "char_count",
        "summary",
    ])
    for s in toc_resp.sections:
        writer.writerow([
            s.id,
            s.section_number or "",
            s.section_name or "",
            s.page_number or "",
            s.end_page_number or "",
            "; ".join(s.target_ifc_classes or []),
            "; ".join(s.citations or []),
            "; ".join(s.key_topics or []),
            s.char_count,
            s.summary or "",
        ])
    csv_content = output.getvalue()
    return Response(
        content=csv_content.encode("utf-8"),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{base_name}_toc.csv"',
        },
    )


@router.post(
    "/{document_id}/sections-tree/import",
    response_model=DocumentSectionTreeResponse,
    summary="Import document TOC from an uploaded JSON or CSV file, replacing DB and Graph records",
)
async def import_document_sections_tree(
    document_id: int,
    file: UploadFile,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
    graph_service: Annotated[GraphService, Depends(get_graph_service)],
) -> DocumentSectionTreeResponse:
    """Import a customized or corrected TOC from JSON or CSV, updating DB and Graph records."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    fname = (file.filename or "").lower()
    sections_list: list[dict] = []
    provided_tree: list[dict] | None = None

    if fname.endswith(".json"):
        try:
            data = json.loads(file_bytes.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid JSON file format: {exc}",
            )

        if isinstance(data, dict):
            if "tree" in data and "sections" in data:
                provided_tree = data["tree"]
                sections_list = data["sections"]
            elif "sections" in data and isinstance(data["sections"], list):
                sections_list = data["sections"]
            elif "tree" in data and isinstance(data["tree"], list):
                provided_tree = data["tree"]

                def _collect(nodes: list[dict]):
                    for n in nodes:
                        c_copy = dict(n)
                        c_copy.pop("children", None)
                        sections_list.append(c_copy)
                        if n.get("children"):
                            _collect(n["children"])

                _collect(provided_tree)
        elif isinstance(data, list):
            sections_list = data

    elif fname.endswith(".csv"):
        try:
            text = file_bytes.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            for i, row in enumerate(reader):
                sec_id = row.get("id") or f"s{i}"
                sec_num = row.get("section_number") or None
                sec_name = row.get("section_name") or None
                p_start = int(row["page_number"]) if row.get("page_number", "").strip().isdigit() else None
                p_end = int(row["end_page_number"]) if row.get("end_page_number", "").strip().isdigit() else None
                ifc_raw = row.get("target_ifc_classes") or ""
                ifc_classes = [c.strip() for c in ifc_raw.replace(";", ",").split(",") if c.strip()]
                cit_raw = row.get("citations") or ""
                citations = [c.strip() for c in cit_raw.replace(";", ",").split(",") if c.strip()]
                top_raw = row.get("key_topics") or ""
                topics = [t.strip() for t in top_raw.replace(";", ",").split(",") if t.strip()]
                char_c = int(row["char_count"]) if row.get("char_count", "").strip().isdigit() else 0
                summary = row.get("summary") or ""
                sections_list.append({
                    "id": sec_id,
                    "section_number": sec_num,
                    "section_name": sec_name,
                    "page_number": p_start,
                    "end_page_number": p_end,
                    "target_ifc_classes": ifc_classes,
                    "citations": citations,
                    "key_topics": topics,
                    "char_count": char_c,
                    "summary": summary,
                    "text": row.get("text", ""),
                })
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to parse CSV file: {exc}",
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file format. Please upload a .json or .csv file.",
        )

    if not sections_list and not provided_tree:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No valid sections found in the uploaded file.",
        )

    if provided_tree:
        tree = provided_tree
        flat = sections_list
    else:
        tree, flat = build_smart_toc(sections_list)

    if graph_service:
        try:
            doc_title = getattr(doc, "name", None) or getattr(doc, "title", None) or f"Document {document_id}"
            await asyncio.to_thread(
                DocumentGraphService(graph_service).ingest_document_tree,
                document_id,
                tree,
                flat,
                document_title=doc_title,
            )
        except Exception as exc:
            logger.warning("Graph RAG tree ingestion failed on import for doc %d: %s", document_id, exc)

    response = DocumentSectionTreeResponse(
        document_id=document_id,
        tree=tree,
        sections=[DocumentSection(**chunk) for chunk in flat],
        enhanced=True,
    )
    service.save_toc_tree(document_id, response.model_dump())
    cache_key = f"section_tree:{document_id}"
    cache_service.set(cache_key, response.model_dump())
    return response


@router.get(
    "/{document_id}/sections-graph",
    response_model=SectionGraphResponse,
    summary="Graph RAG context (hierarchy, citations, IFC mapping) for a document's sections",
)
def get_document_sections_graph(
    document_id: int,
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
    graph_service: Annotated[GraphService, Depends(get_graph_service)],
    section_id: Optional[str] = None,
) -> SectionGraphResponse:
    """Retrieve Graph RAG context for a document's sections."""
    access_checker(document_id)
    doc_graph = DocumentGraphService(graph_service)
    if not doc_graph.is_available():
        return SectionGraphResponse(document_id=document_id, section_id=section_id, available=False)

    if section_id:
        subgraph = doc_graph.get_section_subgraph(document_id, section_id)
        records = subgraph.get("records", [])
    else:
        cypher = """
        MATCH (s:DocumentSection {document_id: $doc_id})
        OPTIONAL MATCH (s)-[:CITES]->(cited:DocumentSection)
        OPTIONAL MATCH (s)-[:APPLIES_TO]->(ifc:IfcClass)
        RETURN s.id as section_id, s.section_number as number, s.section_name as name,
               s.summary as summary, collect(DISTINCT cited.id) as citations,
               collect(DISTINCT ifc.id) as ifc_classes
        LIMIT 200
        """
        try:
            records = graph_service.execute(cypher, {"doc_id": document_id})
        except Exception as exc:
            logger.warning("sections-graph query failed: %s", exc)
            records = []

    return SectionGraphResponse(
        document_id=document_id,
        section_id=section_id,
        records=records,
        available=True,
    )


@router.get(
    "/{document_id}/element-bboxes",
    response_model=DocumentElementBboxesResponse,
    summary="Per-rendered-block bounding boxes, for the PDF page overlay and reading-order arrows",
)
def get_document_element_bboxes(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> DocumentElementBboxesResponse:
    """Return one bbox per rendered block (heading/paragraph/table/picture), keyed by element id."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )
    elements = [DocumentElementBbox(**record) for record in service.get_element_bboxes(doc)]
    return DocumentElementBboxesResponse(document_id=document_id, elements=elements)


@router.get(
    "/{document_id}/rule-source-map",
    response_model=RuleSourceMapResponse,
    summary="Every rule extracted from this document, mapped against its exact source element",
)
def get_document_rule_source_map(
    document_id: int,
    service: Annotated[DocumentService, Depends(get_documents_service)],
    rules_service: Annotated[RuleService, Depends(get_rules_service)],
    access_checker: Annotated[DocumentAccessChecker, Depends(get_document_access_checker)],
) -> RuleSourceMapResponse:
    """Group this document's rules by the exact element (`source_element_id`) each was extracted from."""
    access_checker(document_id)
    doc = service.get_document(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document with ID {document_id} not found.",
        )

    elements = [DocumentElementBbox(**record) for record in service.get_element_bboxes(doc)]
    rows = rules_service.list_by_document(document_id)
    by_element, unmapped, orphaned = group_rows_by_element(elements, rows)

    def _summary(row: dict, match_status: str) -> RuleSourceSummary:
        return RuleSourceSummary(
            id=row["id"],
            rule_id=row.get("reference"),
            description=row.get("description"),
            severity=row.get("severity"),
            category=row.get("category"),
            source_page_number=row.get("source_page_number"),
            source_bbox=row.get("source_bbox"),
            source_element_id=row.get("source_element_id"),
            match_status=match_status,
        )

    elements_with_rules = [
        DocumentElementWithRules(
            **el.model_dump(),
            rules=[_summary(row, "exact") for row in by_element.get(el.element_id, [])],
        )
        for el in elements
    ]
    return RuleSourceMapResponse(
        document_id=document_id,
        elements=elements_with_rules,
        unmapped_rules=[_summary(row, "unmapped") for row in unmapped],
        orphaned_rules=[_summary(row, "orphaned") for row in orphaned],
    )
