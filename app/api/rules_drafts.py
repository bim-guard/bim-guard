"""Sub-router for rule extraction draft listing, conflict detection, review, and promotion."""

from __future__ import annotations

from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies import get_rules_service
from app.api.rules import RulesetAccessChecker, get_ruleset_access_checker
from app.auth import CurrentUser, get_current_user
from app.modules.contracts import (
    DraftRelinkRequest,
    RuleDraftConflictDetectionRequest,
    RuleDraftConflictDetectionResponse,
    RuleDraftReviewRequest,
    RuleExtractionDraft,
    RuleExtractionDraftListResponse,
    RulePromotionResponse,
)
from app.services.rules_service import RuleService

router = APIRouter()


@router.get(
    "/drafts",
    response_model=RuleExtractionDraftListResponse,
    summary="List rule extraction drafts across every document",
)
def list_all_rule_drafts(
    status_filter: Annotated[Optional[str], Query(alias="status")] = None,
    ruleset_id: Annotated[Optional[str], Query()] = None,
) -> RuleExtractionDraftListResponse:
    """Return extraction drafts system-wide, newest first."""
    from app.services.rule_draft_service import RuleDraftService

    rows = RuleDraftService().list_all_drafts(status=status_filter, ruleset_id=ruleset_id)
    return RuleExtractionDraftListResponse(
        drafts=[RuleExtractionDraft.model_validate(row) for row in rows]
    )


@router.post(
    "/drafts/detect-conflicts",
    response_model=RuleDraftConflictDetectionResponse,
    summary="Detect cross-rule and cross-draft conflicts for extraction candidates",
)
def detect_draft_conflicts(
    payload: RuleDraftConflictDetectionRequest,
    rules_service: Annotated[RuleService, Depends(get_rules_service)],
) -> RuleDraftConflictDetectionResponse:
    """Analyze a batch of drafts for mutually exclusive bounds or threshold discrepancies."""
    from app.services.rule_draft_service import RuleDraftService
    from app.services.rule_semantic_alignment_service import RuleSemanticAlignmentService

    draft_service = RuleDraftService(rule_service=rules_service)
    alignment_service = RuleSemanticAlignmentService(rule_service=rules_service)

    rows: list[dict[str, Any]] = []
    if payload.draft_ids:
        for did in payload.draft_ids:
            row = draft_service.get_draft(did)
            if row:
                rows.append(row)
    elif payload.document_id:
        rows = draft_service.list_drafts(payload.document_id)
    else:
        rows = draft_service.list_all_drafts(ruleset_id=payload.ruleset_id)

    try:
        existing_rules = (
            rules_service.rows_for_ruleset(payload.ruleset_id)
            if payload.ruleset_id
            else rules_service.list_rules()
        )
    except Exception:
        existing_rules = []

    enriched = alignment_service.detect_conflicts_batch(
        rows,
        existing_rules=existing_rules,
        include_threshold_discrepancies=payload.include_threshold_discrepancies,
    )

    validated_drafts = [RuleExtractionDraft.model_validate(r) for r in enriched]
    drafts_with_conflicts = [d for d in validated_drafts if d.conflicts]
    total_conflicts = sum(len(d.conflicts) for d in drafts_with_conflicts)

    return RuleDraftConflictDetectionResponse(
        total_drafts_analyzed=len(validated_drafts),
        total_conflicts_found=total_conflicts,
        drafts_with_conflicts=drafts_with_conflicts,
    )


@router.patch(
    "/drafts/{draft_id}",
    response_model=RuleExtractionDraft,
    summary="Review (accept/reject/edit) one rule extraction draft",
)
def review_rule_draft(
    draft_id: int,
    payload: RuleDraftReviewRequest,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleExtractionDraft:
    """Record a review decision on one extraction draft."""
    from app.services.rule_draft_service import RuleDraftService

    svc = RuleDraftService()
    draft = svc.get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Draft {draft_id} not found.")
    prop_rule = draft.get("proposed_rule") or {}
    ruleset_check(prop_rule.get("ruleset_id"))
    try:
        row = svc.review_draft(draft_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return RuleExtractionDraft.model_validate(row)


@router.post(
    "/drafts/{draft_id}/promote",
    response_model=RulePromotionResponse,
    summary="Promote an accepted/edited rule extraction draft into the rule library",
)
def promote_rule_draft(
    draft_id: int,
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> dict:
    """Insert an accepted/edited draft's proposed rule into `public.rules`."""
    from app.services.rule_draft_service import RuleDraftService

    svc = RuleDraftService()
    draft = svc.get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Draft {draft_id} not found.")
    prop_rule = draft.get("proposed_rule") or {}
    ruleset_check(prop_rule.get("ruleset_id"))
    try:
        created = svc.promote_draft(draft_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return created


@router.patch(
    "/drafts/{draft_id}/source-element",
    response_model=RuleExtractionDraft,
    summary="Correct which document element an extraction draft is linked to",
)
def relink_rule_draft_source_element(
    draft_id: int,
    payload: DraftRelinkRequest,
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleExtractionDraft:
    """Relink a draft to a different element, e.g. when the LLM mis-localized it."""
    from app.services.rule_draft_service import RuleDraftService

    svc = RuleDraftService()
    draft = svc.get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Draft {draft_id} not found.")
    prop_rule = draft.get("proposed_rule") or {}
    ruleset_check(prop_rule.get("ruleset_id"))
    try:
        row = svc.relink_source_element(draft_id, payload.element_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return RuleExtractionDraft.model_validate(row)
