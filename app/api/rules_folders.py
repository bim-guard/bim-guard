"""Sub-router for ruleset folder CRUD and bulk folder operations."""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from app.api.dependencies import get_rules_service, get_ruleset_access_service
from app.api.rules import RulesetAccessChecker, _rule_response, get_ruleset_access_checker
from app.modules.contracts import (
    RuleFolderBulkActionResponse,
    RuleFolderBulkDeleteRequest,
    RuleFolderBulkUpdateRequest,
    RuleFolderCreateRequest,
    RuleFolderDeleteResponse,
    RuleFolderResponse,
    RuleFolderUpdateRequest,
)
from app.services.rules_service import RuleService
from app.services.ruleset_access_service import RulesetAccessService

router = APIRouter()


@router.post(
    "/folders",
    response_model=RuleFolderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new ruleset folder",
)
def create_rule_folder(
    payload: RuleFolderCreateRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_access: Annotated[RulesetAccessService, Depends(get_ruleset_access_service)],
    x_org_id: Optional[str] = Header(None, alias="X-Organization-Id"),
) -> RuleFolderResponse:
    """Create a new ruleset folder category."""
    norm_cat = service.normalize_category(payload.category)
    created = service.create_folder(
        ruleset_id=payload.ruleset_id,
        display_name=payload.display_name or payload.ruleset_id,
        description=payload.description or "",
        mechanism_scope=payload.mechanism_scope or "",
        category=norm_cat,
    )
    if not created:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Folder '{payload.ruleset_id}' already exists or has invalid ID.",
        )
    if x_org_id and x_org_id.strip().isdigit():
        ruleset_access.add_org_grant(int(x_org_id.strip()), payload.ruleset_id)
    folders = service.list_folders_with_rules()
    for f in folders:
        if service.normalize_ruleset_id(f.get("ruleset_id")) == service.normalize_ruleset_id(payload.ruleset_id):
            return RuleFolderResponse(
                id=f.get("id"),
                ruleset_id=f.get("ruleset_id", ""),
                display_name=f.get("display_name", ""),
                description=f.get("description", ""),
                mechanism_scope=f.get("mechanism_scope", ""),
                category=f.get("category", norm_cat),
                rules=[],
            )
    return RuleFolderResponse(
        ruleset_id=payload.ruleset_id,
        display_name=payload.display_name or payload.ruleset_id,
        description=payload.description or "",
        mechanism_scope=payload.mechanism_scope or "",
        category=norm_cat,
        rules=[],
    )


@router.post(
    "/folders/bulk-update",
    response_model=RuleFolderBulkActionResponse,
    summary="Update metadata for multiple ruleset folders in bulk",
)
def bulk_update_rule_folders(
    payload: RuleFolderBulkUpdateRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleFolderBulkActionResponse:
    """Update category and/or mechanism scope for multiple ruleset folders."""
    for ruleset_id in payload.ruleset_ids:
        ruleset_check(ruleset_id)
    updates = {}
    if payload.category is not None:
        updates["category"] = payload.category
    if payload.mechanism_scope is not None:
        updates["mechanism_scope"] = payload.mechanism_scope

    updated_ids = service.bulk_update_folders(payload.ruleset_ids, updates)
    return RuleFolderBulkActionResponse(
        success_count=len(updated_ids),
        affected_ruleset_ids=updated_ids,
        deleted_rules_count=0,
    )


@router.post(
    "/folders/bulk-delete",
    response_model=RuleFolderBulkActionResponse,
    summary="Delete multiple ruleset folders and member rules in bulk",
)
def bulk_delete_rule_folders(
    payload: RuleFolderBulkDeleteRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleFolderBulkActionResponse:
    """Delete multiple ruleset folders along with all member rules."""
    for ruleset_id in payload.ruleset_ids:
        ruleset_check(ruleset_id)
    deleted_ids, deleted_rules = service.bulk_delete_folders(payload.ruleset_ids)
    return RuleFolderBulkActionResponse(
        success_count=len(deleted_ids),
        affected_ruleset_ids=deleted_ids,
        deleted_rules_count=deleted_rules,
    )


@router.get(
    "/folders/{ruleset_id}",
    response_model=RuleFolderResponse,
    summary="Get a ruleset folder by ID",
)
def get_rule_folder(
    ruleset_id: str,
    service: Annotated[RuleService, Depends(get_rules_service)],
    response: Response,
) -> RuleFolderResponse:
    """Retrieve details and member rules for a single ruleset folder."""
    response.headers["Cache-Control"] = "private, max-age=10, stale-while-revalidate=60"
    folder = service.get_folder(ruleset_id)
    if not folder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ruleset folder '{ruleset_id}' not found.",
        )
    rules_list = [_rule_response(r) for r in folder.get("rules", [])]
    return RuleFolderResponse(
        id=folder.get("id"),
        ruleset_id=folder.get("ruleset_id", ""),
        display_name=folder.get("display_name", ""),
        description=folder.get("description", ""),
        mechanism_scope=folder.get("mechanism_scope", ""),
        category=folder.get("category", "Arch"),
        rules=rules_list,
    )


@router.put(
    "/folders/{ruleset_id}",
    response_model=RuleFolderResponse,
    summary="Update an existing ruleset folder",
)
def update_rule_folder(
    ruleset_id: str,
    payload: RuleFolderUpdateRequest,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleFolderResponse:
    """Update metadata and category for a ruleset folder."""
    ruleset_check(ruleset_id)
    updated = service.update_folder_metadata(
        ruleset_id=ruleset_id,
        display_name=payload.display_name,
        description=payload.description,
        mechanism_scope=payload.mechanism_scope,
        category=payload.category,
    )
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ruleset folder '{ruleset_id}' not found.",
        )
    folders = service.list_folders_with_rules()
    for f in folders:
        if service.normalize_ruleset_id(f.get("ruleset_id")) == service.normalize_ruleset_id(ruleset_id):
            rules_list = [_rule_response(r) for r in f.get("rules", [])]
            return RuleFolderResponse(
                id=f.get("id"),
                ruleset_id=f.get("ruleset_id", ""),
                display_name=f.get("display_name", ""),
                description=f.get("description", ""),
                mechanism_scope=f.get("mechanism_scope", ""),
                category=f.get("category", "Arch"),
                rules=rules_list,
            )
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found after update")


@router.delete(
    "/folders/{ruleset_id}",
    response_model=RuleFolderDeleteResponse,
    summary="Delete a ruleset folder",
)
def delete_rule_folder(
    ruleset_id: str,
    service: Annotated[RuleService, Depends(get_rules_service)],
    ruleset_check: Annotated[RulesetAccessChecker, Depends(get_ruleset_access_checker)],
) -> RuleFolderDeleteResponse:
    """Delete a ruleset folder and all of its associated member rules."""
    ruleset_check(ruleset_id)
    folder = service.get_folder(ruleset_id)
    if not folder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ruleset folder '{ruleset_id}' not found.",
        )
    deleted_rules = service.delete_folder(ruleset_id)
    return RuleFolderDeleteResponse(
        success=True,
        ruleset_id=ruleset_id,
        deleted_rules=deleted_rules,
    )
