"""FastAPI router for compliance rules, rulesets, folders, and extraction."""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)

from app.api.dependencies import (
    get_membership_service,
    get_profile_service,
    get_rule_check_category_service,
    get_rules_service,
    get_ruleset_access_service,
)
from app.api.organizations import _require_membership, _require_superadmin
from app.auth import CurrentUser, get_current_user, get_current_user_flexible
from app.logging_config import get_logger
from app.modules.contracts import (
    DocumentElementBbox,
    DocumentElementWithRules,
    RuleBulkActionResponse,
    RuleBulkCreateResponse,
    RuleBulkDeleteRequest,
    RuleBulkUpdateRequest,
    RuleCheckCategoryResponse,
    RuleCreateRequest,
    RuleExtractionResponse,
    RuleFolderResponse,
    RuleReliabilityRequest,
    RuleReliabilityResponse,
    RuleResponse,
    RuleSeedResponse,
    RulesetDocumentSourceMap,
    RulesetSourceMapResponse,
    RuleShaclShapeResponse,
    RuleSourceResponse,
    RuleSourceSummary,
    RuleUpdateRequest,
    build_rule_reliability,
)
from app.services.membership_service import MembershipService
from app.services.profile_service import ProfileService
from app.services.rule_check_category_service import RuleCheckCategoryService
from app.services.rule_extraction_service import RuleExtractionService
from app.services.rule_formatter_service import RuleFormatterService
from app.services.rules_service import RuleService
from app.services.ruleset_access_service import RulesetAccessService

logger = get_logger(__name__)

# Rules are a shared global catalog (no project_id/organization_id column),
# so unlike app.api.projects there's nothing here to filter by tenant --
# this just requires sign-in, applied once for the whole router rather than
# on every route.
router = APIRouter(dependencies=[Depends(get_current_user)])
flexible_router = APIRouter(dependencies=[Depends(get_current_user_flexible)])


def _rule_response(row: dict) -> RuleResponse:
    """Delegate to :meth:`RuleFormatterService.rule_response`."""
    return RuleFormatterService.rule_response(row)  # type: ignore[return-value]


def _require_ruleset_grant(
    ruleset_id: Optional[str],
    current_user: CurrentUser,
    memberships: MembershipService,
    ruleset_access: RulesetAccessService,
    profiles: ProfileService,
) -> None:
    """Raise 403 unless *current_user* may mutate rules in *ruleset_id*.

    Reads (``list_rules``, ``list_rule_folders``) already narrow themselves
    to an organization's grants when the caller passes one, but that filter
    was never required — nothing stopped a signed-in user from any
    organization creating, editing, deleting, or bulk-importing over any
    ruleset in the platform, including ones never granted to their org.
    Mutations go through here instead: a superadmin (authority over every
    organization) bypasses it, and everyone else needs at least one of their
    organizations to hold a grant for this exact ruleset via
    ``organization_ruleset_grants`` -- the same grant ``list_rules``'s
    ``organization_id`` filter and the org's ruleset-grants admin screen
    already read from.

    A missing ``ruleset_id`` (a rule/import call that omitted it, or a bulk
    action naming no rulesets) has nothing to check against and is let
    through -- the underlying service call is what actually enforces whether
    that is valid.
    """
    if not ruleset_id:
        return
    if profiles.is_superadmin(current_user.id):
        return
    org_ids = memberships.org_ids_for_user(current_user.id)
    for org_id in org_ids:
        if ruleset_id in ruleset_access.list_org_grants(org_id):
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Your organization has not been granted access to ruleset '{ruleset_id}'.",
    )


class RulesetAccessChecker:
    """Callable wrapper around :func:`_require_ruleset_grant`.

    ``ruleset_id`` on these routes comes from a path segment, a ``Form``
    field, a JSON body field, or a list of either -- never uniformly a path
    parameter -- so it can't be resolved as a FastAPI sub-dependency the way
    ``get_authorized_project`` resolves ``project_id`` in app/api/projects.py.
    Bundling everything *except* ruleset_id behind one dependency, and taking
    ruleset_id as a plain call argument once the handler has parsed it,
    keeps this overridable via ``app.dependency_overrides`` in tests instead
    of becoming a bare function call no override can reach.
    """

    def __init__(
        self,
        current_user: CurrentUser,
        memberships: MembershipService,
        ruleset_access: RulesetAccessService,
        profiles: ProfileService,
    ) -> None:
        """Capture the per-request identity and services this checker calls will use."""
        self._current_user = current_user
        self._memberships = memberships
        self._ruleset_access = ruleset_access
        self._profiles = profiles

    def __call__(self, ruleset_id: Optional[str]) -> None:
        """Raise 403 unless the caller may mutate rules in *ruleset_id*."""
        _require_ruleset_grant(
            ruleset_id, self._current_user, self._memberships, self._ruleset_access, self._profiles
        )


def get_ruleset_access_checker(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> RulesetAccessChecker:
    """Dependency factory for :class:`RulesetAccessChecker`."""
    return RulesetAccessChecker(current_user, memberships, ruleset_access, profiles)


def get_ruleset_access_checker_flexible(
    current_user: Annotated[CurrentUser, Depends(get_current_user_flexible)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> RulesetAccessChecker:
    """Dependency factory for :class:`RulesetAccessChecker` using flexible auth (header or ?token=)."""
    return RulesetAccessChecker(current_user, memberships, ruleset_access, profiles)


@router.get("", response_model=list[RuleResponse], summary="List rules with optional filters")
def list_rules(
    service: Annotated[RuleService, Depends(get_rules_service)],
    response: Response,
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    mechanism: Optional[str] = Query(None, description="Filter by mechanism (e.g. CODE)"),
    ruleset_id: Optional[str] = Query(None, description="Filter by ruleset identifier"),
    category: Optional[str] = Query(None, description="Filter by domain category: Arch"),
    keyword: Optional[str] = Query(None, description="Keyword search query"),
    needs_review: Optional[int] = Query(None, description="Filter by review status (1 or 0)"),
    organization_id: Optional[int] = Query(None, description="Filter by organization ID"),
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
) -> list[RuleResponse]:
    """Retrieve compliance rules with optional multi-criteria filtering."""
    response.headers["Cache-Control"] = "private, max-age=10, stale-while-revalidate=60"
    if mechanism:
        rules = service.list_by_mechanism(mechanism)
    elif ruleset_id:
        rules = service.list_by_ruleset(ruleset_id)
    elif category:
        rules = service.list_by_category(category)
    else:
        rules = service.list_rules()

    effective_org_id: Optional[int] = organization_id
    if effective_org_id is None and x_org_id and x_org_id.strip().isdigit():
        effective_org_id = int(x_org_id.strip())

    if effective_org_id is not None:
        allowed_rulesets = set(ruleset_access.list_org_grants(effective_org_id))
        rules = [r for r in rules if (r.get("ruleset_id") or "") in allowed_rulesets]

    if category and (mechanism or ruleset_id):
        norm_cat = service.normalize_category(category)
        rules = [r for r in rules if (r.get("category") == norm_cat or service.infer_category(r) == norm_cat)]

    if needs_review is not None:
        rules = [r for r in rules if r.get("needs_review") == needs_review]

    if keyword:
        kw = keyword.lower()
        rules = [
            r
            for r in rules
            if kw in (r.get("rule_id") or r.get("reference") or "").lower()
            or kw in (r.get("description") or "").lower()
            or kw in (r.get("source_text") or "").lower()
            or kw in (r.get("property_name") or "").lower()
        ]

    return [_rule_response(r) for r in rules]


@router.get(
    "/check-categories",
    response_model=list[RuleCheckCategoryResponse],
    summary="List the check categories rule results are grouped under",
)
def list_rule_check_categories(
    categories: Annotated[RuleCheckCategoryService, Depends(get_rule_check_category_service)],
) -> list[RuleCheckCategoryResponse]:
    """Return the ordered check-category list from ``rule_check_categories``.

    The analysis view groups each element type's rule results under these, in
    this order; rules with no category are shown last as "Uncategorized".
    """
    return [RuleCheckCategoryResponse(**row) for row in categories.list_categories()]


@router.get("/folders", response_model=list[RuleFolderResponse], summary="List ruleset folders")
def list_rule_folders(
    service: Annotated[RuleService, Depends(get_rules_service)],
    response: Response,
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    category: Optional[str] = Query(None, description="Filter by domain category: Arch"),
    organization_id: Optional[int] = Query(None, description="Filter by organization ID"),
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
) -> list[RuleFolderResponse]:
    """Return all rule folders along with their member rules, optionally filtered by organization grants."""
    response.headers["Cache-Control"] = "private, max-age=10, stale-while-revalidate=60"
    folders = service.list_folders_with_rules(category=category)

    effective_org_id: Optional[int] = organization_id
    if effective_org_id is None and x_org_id and x_org_id.strip().isdigit():
        effective_org_id = int(x_org_id.strip())

    if effective_org_id is not None:
        allowed_rulesets = set(ruleset_access.list_org_grants(effective_org_id))
        folders = [f for f in folders if (f.get("ruleset_id") or "") in allowed_rulesets]

    result: list[RuleFolderResponse] = []
    for f in folders:
        rules_list = [_rule_response(r) for r in f.get("rules", [])]
        result.append(
            RuleFolderResponse(
                id=f.get("id"),
                ruleset_id=f.get("ruleset_id", ""),
                display_name=f.get("display_name", ""),
                description=f.get("description", ""),
                mechanism_scope=f.get("mechanism_scope", ""),
                category=f.get("category", "Arch"),
                rules=rules_list,
            )
        )
    return result


# NOTE: every route below that has a literal single-path-segment name (like
# "/export-ids" or "/snapshots") MUST stay declared before the generic
# GET/PUT/DELETE "/{rule_id}" routes further down this file. FastAPI/
# Starlette match routes in declaration order and "/{rule_id}" has no type
# converter in the path itself (int coercion happens after routing), so it
# matches ANY single path segment at the routing level — a literal route
# declared after it gets shadowed and 422s on "invalid int" instead of ever
# running. (This previously broke GET /rules/export-ids in production; it
# broke GET /rules/drafts the same way later -- moved here 2026-09-25, see
# git history for the exact 422 it produced. Keep this comment so nobody
# reintroduces the same bug a third time.)


from app.api.rules_drafts import (  # noqa: E402
    router as _drafts_router,
)

router.include_router(_drafts_router)


@router.get(
    "/rulesets/{ruleset_id}/source-map",
    response_model=RulesetSourceMapResponse,
    summary="Every rule in this ruleset, mapped against its exact source element, across every source document",
)
def get_ruleset_source_map(
    ruleset_id: str,
    service: Annotated[RuleService, Depends(get_rules_service)],
) -> RulesetSourceMapResponse:
    """Group a ruleset's rules by source document, then by exact source element within each.

    A ruleset can draw from more than one uploaded document (`ruleset_id`
    and `source_document_id` are independent columns), so this answers
    "which documents/clauses fed this ruleset" in one call instead of
    requiring a separate `rule-source-map` lookup per document.
    """
    from app.services.documents_service import DocumentService
    from app.services.rule_source_mapping import group_rows_by_element

    rows_by_document: dict[int, list[dict]] = {}
    for row in service.list_by_ruleset(ruleset_id):
        document_id = row.get("source_document_id")
        if document_id:
            rows_by_document.setdefault(int(document_id), []).append(row)

    docs_service = DocumentService()
    documents: list[RulesetDocumentSourceMap] = []
    for document_id, rows in rows_by_document.items():
        doc = docs_service.get_document(document_id)
        if not doc:
            continue

        elements = [DocumentElementBbox(**record) for record in docs_service.get_element_bboxes(doc)]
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
        documents.append(
            RulesetDocumentSourceMap(
                document_id=document_id,
                filename=doc.get("filename", "document"),
                elements=elements_with_rules,
                unmapped_rules=[_summary(row, "unmapped") for row in unmapped],
                orphaned_rules=[_summary(row, "orphaned") for row in orphaned],
            )
        )

    return RulesetSourceMapResponse(ruleset_id=ruleset_id, documents=documents)


from app.api.rules_io import flexible_router as _io_flexible_router  # noqa: E402
from app.api.rules_io import router as _io_router

router.include_router(_io_router)
flexible_router.include_router(_io_flexible_router)


from app.api.rules_folders import (  # noqa: E402
    router as _folders_router,
)

router.include_router(_folders_router)


@router.post(
    "/bulk-update",
    response_model=RuleBulkActionResponse,
    summary="Update fields on multiple compliance rules in bulk",
)
def bulk_update_rules(
    payload: RuleBulkUpdateRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleBulkActionResponse:
    """Update ruleset folder, category, check category, mechanism, severity, property set, or review status across multiple rules."""
    affected_ruleset_ids = {
        row.get("ruleset_id") for row in (service.get_rule(rid) for rid in payload.rule_ids) if row
    }
    for ruleset_id in affected_ruleset_ids:
        ruleset_check(ruleset_id)
    if payload.ruleset_id is not None:
        # Moving rules into a different ruleset needs a grant on the
        # destination too, not just the ones they're leaving.
        ruleset_check(payload.ruleset_id)

    updates = {}
    if payload.ruleset_id is not None:
        updates["ruleset_id"] = payload.ruleset_id
    if payload.category is not None:
        updates["category"] = payload.category
    if payload.mechanism is not None:
        updates["mechanism"] = payload.mechanism
    if payload.severity is not None:
        updates["severity"] = payload.severity
    if payload.needs_review is not None:
        updates["needs_review"] = payload.needs_review
    if payload.property_set is not None:
        updates["property_set"] = payload.property_set
    if payload.check_category_id is not None:
        updates["check_category_id"] = payload.check_category_id

    try:
        updated_ids = service.bulk_update_rules(payload.rule_ids, updates)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return RuleBulkActionResponse(
        success_count=len(updated_ids),
        affected_ids=updated_ids,
    )


@router.post(
    "/bulk-delete",
    response_model=RuleBulkActionResponse,
    summary="Delete multiple compliance rules in bulk",
)
def bulk_delete_rules(
    payload: RuleBulkDeleteRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleBulkActionResponse:
    """Delete multiple compliance rules by integer primary key IDs."""
    affected_ruleset_ids = {
        row.get("ruleset_id") for row in (service.get_rule(rid) for rid in payload.rule_ids) if row
    }
    for ruleset_id in affected_ruleset_ids:
        ruleset_check(ruleset_id)
    deleted_count = service.delete_rules(payload.rule_ids)
    return RuleBulkActionResponse(
        success_count=deleted_count,
        affected_ids=payload.rule_ids,
    )


@router.get("/{rule_id}", response_model=RuleResponse, summary="Get rule by ID")
def get_rule(
    rule_id: int,
    service: Annotated[RuleService, Depends(get_rules_service)],
    response: Response,
) -> RuleResponse:
    """Retrieve a single rule by integer ID."""
    response.headers["Cache-Control"] = "private, max-age=10, stale-while-revalidate=60"
    rule = service.get_rule(rule_id)
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule with ID {rule_id} not found.",
        )
    return _rule_response(rule)


@router.get(
    "/{rule_id}/source",
    response_model=RuleSourceResponse,
    summary="Resolve a rule's source document/page for document-viewer annotation",
)
def get_rule_source(
    rule_id: int,
    service: Annotated[RuleService, Depends(get_rules_service)],
) -> RuleSourceResponse:
    """Resolve a rule's `source_document_id` + `source_text` into a viewer target.

    404s when the rule has no source document (manually-authored rules,
    or rules created before this linkage existed).
    """
    rule = service.get_rule(rule_id)
    if not rule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Rule with ID {rule_id} not found.")

    document_id = rule.get("source_document_id")
    if not document_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule {rule_id} has no source document.",
        )

    from app.services.document_pages_service import DocumentPagesService
    from app.services.documents_service import DocumentService

    doc = DocumentService().get_document(int(document_id))
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source document {document_id} for rule {rule_id} no longer exists.",
        )

    snippet = rule.get("source_text") or ""
    page_number = rule.get("source_page_number")
    if not page_number:
        pages = DocumentPagesService().get_pages(int(document_id))
        page_number = DocumentPagesService.find_best_matching_page(pages, snippet)

    return RuleSourceResponse(
        document_id=int(document_id),
        filename=doc.get("filename", "document"),
        page_number=page_number,
        snippet=snippet,
        bbox=rule.get("source_bbox"),
        source_element_id=rule.get("source_element_id") or None,
    )


@router.get(
    "/{rule_id}/shacl-shape",
    response_model=RuleShaclShapeResponse,
    summary="Compile a rule's W3C SHACL shape, for the Rule Inspection Studio",
)
def get_rule_shacl_shape(
    rule_id: int,
    service: Annotated[RuleService, Depends(get_rules_service)],
) -> RuleShaclShapeResponse:
    """Compile one rule into its SHACL shape.

    Uses the same compiler the orchestrator's SHACL side-channel
    (`_run_shacl_compliance`) runs over a whole ruleset with.

    Not every rule can be expressed as a SHACL shape (`rule_is_shacl_eligible`
    narrows this relative to the procedural comparator -- see its docstring);
    an ineligible rule 200s with `eligible=False` and a reason rather than a
    404 or an empty shape, since "not SHACL-eligible" is a legitimate,
    informative answer for the inspector to show, not an error.
    """
    from app.modules.rule_builder.shacl_generator import (
        compile_shapes,
        rule_is_shacl_eligible,
        rule_row_to_shacl_input,
    )

    row = service.get_rule(rule_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Rule with ID {rule_id} not found.")

    rule = rule_row_to_shacl_input(row)
    if not rule_is_shacl_eligible(rule):
        return RuleShaclShapeResponse(
            rule_id=rule_id,
            eligible=False,
            reason=(
                "This rule's requirement (operator, scope, or uniqueness "
                "configuration) has no faithful SHACL translation yet and "
                "stays on the procedural comparator path."
            ),
        )

    shapes = compile_shapes([rule])
    turtle = shapes.serialize(format="turtle")
    return RuleShaclShapeResponse(rule_id=rule_id, eligible=True, turtle=turtle)


@router.get(
    "/drafts/{draft_id}/source",
    response_model=RuleSourceResponse,
    summary="Resolve a rule extraction draft's source document/page for document-viewer annotation",
)
def get_rule_draft_source(draft_id: int) -> RuleSourceResponse:
    """Resolve a draft's `source_document_id` + `source_snippet` into a viewer target.

    Same shape as `GET /rules/{rule_id}/source`, but for a pre-promotion
    draft — lets a reviewer jump to and highlight the clause a candidate rule
    came from before deciding whether to accept it.
    """
    from app.services.document_pages_service import DocumentPagesService
    from app.services.documents_service import DocumentService
    from app.services.rule_draft_service import RuleDraftService

    draft = RuleDraftService().get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Draft with ID {draft_id} not found.")

    document_id = draft.get("source_document_id")
    doc = DocumentService().get_document(int(document_id)) if document_id else None
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source document {document_id} for draft {draft_id} no longer exists.",
        )

    snippet = draft.get("source_snippet") or ""
    clause_meta = draft.get("clause") or {}
    pages = DocumentPagesService().get_pages(int(document_id))
    page_number = clause_meta.get("page_number") or DocumentPagesService.find_best_matching_page(pages, snippet)
    bbox = draft.get("bbox") or clause_meta.get("bbox")

    return RuleSourceResponse(
        document_id=int(document_id),
        filename=doc.get("filename", "document"),
        page_number=page_number,
        snippet=snippet,
        bbox=bbox,
        source_element_id=draft.get("source_element_id") or None,
    )


@router.post(
    "",
    response_model=RuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new rule",
)
def create_rule(
    payload: RuleCreateRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleResponse:
    """Create a new compliance rule entry in the database."""
    ruleset_check(payload.ruleset_id)
    try:
        created = service.create_rule(
            rule_id=payload.rule_id,
            description=payload.description or "",
            source_text="",
            target_ifc_class=payload.target_ifc_class or "",
            property_set=payload.property_set or "",
            property_name=payload.property_name or "",
            operator=payload.operator or "==",
            check_value=payload.check_value,
            value_min=payload.value_min,
            value_max=payload.value_max,
            value_min_property=payload.value_min_property or "",
            value_max_property=payload.value_max_property or "",
            value_min_offset=payload.value_min_offset or 0,
            value_max_offset=payload.value_max_offset or 0,
            compare_property=payload.compare_property or "",
            name_pattern=payload.name_pattern or "",
            uniqueness_scope=payload.uniqueness_scope or "",
            unit=payload.unit or "",
            severity=payload.severity,
            mechanism=payload.mechanism or "CODE",
            ruleset_id=payload.ruleset_id,
            rule_category=payload.rule_category or "property_check",
            category=payload.category or "",
            check_category_id=payload.check_category_id,
            confidence=payload.confidence or "1.0",
            extraction_method=payload.extraction_method or "manual",
            needs_review=payload.needs_review,
            applies_when=payload.applies_when,
            exceptions=payload.exceptions,
            rase_requirement=payload.rase_requirement,
            rase_applicability=payload.rase_applicability,
            rase_selection=payload.rase_selection,
            rase_exception=payload.rase_exception,
        )
        return _rule_response(created)
    except Exception as exc:
        logger.error("Failed to create rule: %s", exc)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.put("/{rule_id}", response_model=RuleResponse, summary="Update an existing rule")
def update_rule(
    rule_id: int,
    payload: RuleUpdateRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleResponse:
    """Update fields on an existing compliance rule."""
    existing = service.get_rule(rule_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule with ID {rule_id} not found.",
        )
    # RuleUpdateRequest has no ruleset_id field -- a rule's ruleset can't be
    # changed via this endpoint, so only the existing ruleset needs a grant.
    ruleset_check(existing.get("ruleset_id"))

    updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items()}
    try:
        updated = service.update_rule(rule_id, **updates)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _rule_response(updated or service.get_rule(rule_id))


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete rule")
def delete_rule(
    rule_id: int,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> None:
    """Delete a rule by primary key ID."""
    existing = service.get_rule(rule_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Rule with ID {rule_id} not found.",
        )
    ruleset_check(existing.get("ruleset_id"))
    service.delete_rule(rule_id)


@router.post(
    "/assess-reliability",
    response_model=RuleReliabilityResponse,
    summary="Grade how reliably a rule can be checked against an IFC model",
)
def assess_rule_reliability(payload: RuleReliabilityRequest) -> RuleReliabilityResponse:
    """Grade a rule from the IFC property it reads, before it is saved.

    Lets the manual rule form show the same high/medium/low reliability that
    extracted and saved rules carry. ``reliability`` is null until a property
    name is given.
    """
    return RuleReliabilityResponse(reliability=build_rule_reliability(payload))


@router.post("/extract", response_model=RuleExtractionResponse, summary="Extract rules from document text or file")
async def extract_rules(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    memberships: Annotated[MembershipService, Depends(get_membership_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
    file: Optional[UploadFile] = File(None),
    raw_text: Optional[str] = Form(None),
    model: Optional[str] = Form(None),
    organization_id: Optional[int] = Form(None),
) -> RuleExtractionResponse:
    """Extract compliance rules from uploaded document or provided raw text via LLM."""
    if organization_id is not None:
        _require_membership(organization_id, current_user, memberships, profiles)

    text = ""
    if file is not None and file.filename:
        content_bytes = await file.read()
        lower_name = file.filename.lower()
        if lower_name.endswith(".pdf"):
            from app.services.documents_service import DocumentService
            text = DocumentService.parse_pdf_content(content_bytes)
        else:
            text = content_bytes.decode("utf-8", errors="replace")
    elif raw_text:
        text = raw_text

    if not text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No document or text content was provided for rule extraction.",
        )

    extraction_service = RuleExtractionService()
    result = await extraction_service.extract_rules_from_text(
        text, model=model, organization_id=organization_id
    )
    # Each extracted rule is a plain dict here, so attach its reliability grade the same
    # way saved rules and drafts carry one.
    graded_rules = []
    for rule in result.rules:
        reliability = build_rule_reliability(rule)
        graded_rules.append({**rule, "reliability": reliability.model_dump() if reliability else None})
    return RuleExtractionResponse(
        rules=graded_rules,
        warnings=result.warnings,
        count=len(graded_rules),
    )


@router.post("/seed", response_model=RuleSeedResponse, summary="Seed rule library with engine rulesets")
def seed_rules(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    service: Annotated[RuleService, Depends(get_rules_service)],
    profiles: Annotated[ProfileService, Depends(get_profile_service)],
) -> RuleSeedResponse:
    """Seed the architectural building-code rules into the rule library.

    Superadmin only: this reseeds the platform's built-in engine rulesets
    (shared by every organization), not a per-org content ruleset, so a
    per-org grant check doesn't apply the way it does for the routes above.
    """
    _require_superadmin(current_user, profiles)
    from app.services.ruleset_seeder import seed_engine_rulesets

    seeded = seed_engine_rulesets(service)
    total_rules = service.count()
    return RuleSeedResponse(
        success=True,
        seeded_rulesets=seeded,
        total_rules=total_rules,
    )


@router.post("/bulk", response_model=RuleBulkCreateResponse, summary="Bulk insert extracted compliance rules")
def bulk_create_rules(
    rules: list[RuleCreateRequest],
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleBulkCreateResponse:
    """Save a batch of extracted rules into the library.

    Grant-checked only for a ``ruleset_id`` that already exists -- see
    :func:`import_json_rules`; a batch that only targets brand-new rulesets
    needs no grant, the same as creating one via ``create_rule_folder``.
    """
    for ruleset_id in {r.ruleset_id for r in rules if r.ruleset_id}:
        if service.get_folder(ruleset_id):
            ruleset_check(ruleset_id)
    kwargs_list = [
        dict(
            rule_id=payload.rule_id,
            description=payload.description or "",
            source_text="",
            target_ifc_class=payload.target_ifc_class or "",
            property_set=payload.property_set or "",
            property_name=payload.property_name or "",
            operator=payload.operator or "==",
            check_value=payload.check_value,
            value_min=payload.value_min,
            value_max=payload.value_max,
            unit=payload.unit or "",
            severity=payload.severity,
            mechanism=payload.mechanism or "CODE",
            ruleset_id=payload.ruleset_id,
            rule_category=payload.rule_category or "property_check",
            check_category_id=payload.check_category_id,
            confidence=payload.confidence or "1.0",
            extraction_method=payload.extraction_method or "ai_extracted",
            needs_review=payload.needs_review,
            applies_when=payload.applies_when,
            exceptions=payload.exceptions,
            rase_requirement=payload.rase_requirement,
            rase_applicability=payload.rase_applicability,
            rase_selection=payload.rase_selection,
            rase_exception=payload.rase_exception,
        )
        for payload in rules
    ]

    try:
        created_count = len(service.create_rules_bulk(kwargs_list))
    except Exception as exc:
        # Batch insert failed outright (e.g. one bad row) — fall back to
        # inserting rules individually so valid rows still get saved.
        logger.warning("Bulk rule insert failed (%s); falling back to per-rule insert", exc)
        created_count = 0
        for payload, kwargs in zip(rules, kwargs_list):
            try:
                service.create_rule(**kwargs)
                created_count += 1
            except Exception as row_exc:
                logger.warning("Could not bulk create rule %s: %s", payload.rule_id, row_exc)

    return RuleBulkCreateResponse(
        success=True,
        created_count=created_count,
        total_requested=len(rules),
    )


