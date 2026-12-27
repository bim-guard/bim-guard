"""Repository schema registration and bundle construction for application bootstrap."""

from __future__ import annotations

from dataclasses import dataclass

from app.services.db_adapters import DatabaseAdapter
from app.services.naming_config_service import _SCHEMA as _NAMING_CONFIG_SCHEMA
from app.services.persistence import PersistenceService
from app.services.rules_service import _FOLDER_COLUMNS, _META_COLUMNS, _RICH_COLUMNS
from app.services.static_data_service import _SETTINGS_SCHEMA, _STATIC_ASSET_SCHEMA


@dataclass(slots=True)
class RepositoryBundle:
    """All persistence table adapters wired during application bootstrap."""

    projects_repo: DatabaseAdapter
    standards_repo: DatabaseAdapter
    client_documents_repo: DatabaseAdapter
    ifc_files_repo: DatabaseAdapter
    documents_repo: DatabaseAdapter
    rules_repo: DatabaseAdapter
    folders_repo: DatabaseAdapter
    lineage_repo: DatabaseAdapter
    assets_repo: DatabaseAdapter
    settings_repo: DatabaseAdapter
    github_repos_repo: DatabaseAdapter
    naming_config_repo: DatabaseAdapter
    evaluation_findings_repo: DatabaseAdapter
    organizations_repo: DatabaseAdapter
    memberships_repo: DatabaseAdapter
    organization_invites_repo: DatabaseAdapter
    role_permissions_repo: DatabaseAdapter
    groups_repo: DatabaseAdapter
    group_project_grants_repo: DatabaseAdapter
    organization_ruleset_grants_repo: DatabaseAdapter
    project_ruleset_bindings_repo: DatabaseAdapter
    organization_project_grants_repo: DatabaseAdapter
    organization_document_grants_repo: DatabaseAdapter
    project_document_bindings_repo: DatabaseAdapter
    profiles_repo: DatabaseAdapter
    audit_log_repo: DatabaseAdapter
    llm_call_log_repo: DatabaseAdapter
    scim_tokens_repo: DatabaseAdapter
    parsing_engine_instances_repo: DatabaseAdapter
    llm_provider_instances_repo: DatabaseAdapter
    llm_task_assignments_repo: DatabaseAdapter


def build_repositories() -> RepositoryBundle:
    """Instantiate all Supabase/in-memory table adapters."""
    all_rule_columns = {**_RICH_COLUMNS, **_META_COLUMNS}
    return RepositoryBundle(
        projects_repo=PersistenceService.get_table(
            "projects",
            {
                "id": int,
                "name": str,
                "description": str,
                "status": str,
                "country": str,
                "analysis_type": str,
                "ifc_file_path": str,
                "ifc_md5_hash": str,
                "created_at": str,
                "updated_at": str,
            },
            required_columns={"ifc_file_path": str, "ifc_md5_hash": str},
        ),
        standards_repo=PersistenceService.get_table(
            "standards_by_project",
            {
                "id": int,
                "project_id": int,
                "standard_id": str,
                "source": str,
                "file_path": str,
                "created_at": str,
                "updated_at": str,
            },
        ),
        client_documents_repo=PersistenceService.get_table(
            "client_documents",
            {
                "id": int,
                "project_id": int,
                "filename": str,
                "file_path": str,
                "file_type": str,
                "category": str,
                "description": str,
                "tags": str,
                "upload_date": str,
                "updated_at": str,
            },
        ),
        ifc_files_repo=PersistenceService.get_table(
            "project_ifc_files",
            {
                "id": int,
                "project_id": int,
                "file_path": str,
                "file_name": str,
                "is_primary": bool,
                "role": str,
                "uploaded_at": str,
                "project_code": str,
                "originator": str,
                "volume_system": str,
                "level": str,
                "type": str,
                "number": str,
                "suitability_code": str,
                "revision_code": str,
                "cde_state": str,
                "cde_approved_by": str,
                "cde_approved_at": str,
            },
        ),
        documents_repo=PersistenceService.get_table(
            "documents",
            {
                "id": int,
                "md5_hash": str,
                "filename": str,
                "file_path": str,
                "upload_date": str,
            },
        ),
        rules_repo=PersistenceService.get_table(
            "rules",
            {
                "id": int,
                "reference": str,
                "rule_type": str,
                "description": str,
                "target_ifc_class": str,
                "parameters": str,
                "created_at": str,
                "updated_at": str,
            },
            required_columns=all_rule_columns,
        ),
        folders_repo=PersistenceService.get_table(
            "rule_folders",
            _FOLDER_COLUMNS,
        ),
        lineage_repo=PersistenceService.get_table(
            "model_enhancement_lineage",
            {
                "id": int,
                "project_id": int,
                "source_reference": str,
                "source_sha256": str,
                "source_version": int,
                "output_reference": str,
                "version": int,
                "summary": dict,
                "created_at": str,
            },
        ),
        assets_repo=PersistenceService.get_table(
            "static_data_assets",
            _STATIC_ASSET_SCHEMA,
        ),
        settings_repo=PersistenceService.get_table(
            "app_settings",
            _SETTINGS_SCHEMA,
            pk="key",
        ),
        github_repos_repo=PersistenceService.get_table(
            "github_repositories",
            {
                "id": int,
                "name": str,
                "owner": str,
                "url": str,
                "branch": str,
                "description": str,
                "is_active": bool,
                "created_at": str,
                "updated_at": str,
            },
        ),
        naming_config_repo=PersistenceService.get_table(
            "project_naming_config",
            _NAMING_CONFIG_SCHEMA,
        ),
        evaluation_findings_repo=PersistenceService.get_table(
            "evaluation_findings",
            {
                "id": int,
                "project_id": int,
                "ifc_file_id": int,
                "rule_id": int,
                "rule_snapshot": dict,
                "element_global_id": str,
                "element_name": str,
                "storey": str,
                "space": str,
                "bimguard_verdict": str,
                "bimguard_reason": str,
                "captured_by_email": str,
                "captured_at": str,
                "human_verdict": str,
                "reviewer_email": str,
                "reviewed_at": str,
                "review_notes": str,
                "created_at": str,
            },
        ),
        organizations_repo=PersistenceService.get_table(
            "organizations",
            {
                "id": int,
                "name": str,
                "slug": str,
                "org_code": str,
                "created_at": str,
                "updated_at": str,
            },
        ),
        memberships_repo=PersistenceService.get_table(
            "memberships",
            {
                "id": int,
                "organization_id": int,
                "user_id": str,
                "role": str,
                "group_id": int,
                "created_at": str,
            },
        ),
        organization_invites_repo=PersistenceService.get_table(
            "organization_invites",
            {
                "id": int,
                "organization_id": int,
                "email": str,
                "role": str,
                "created_at": str,
                "accepted_at": str,
            },
        ),
        role_permissions_repo=PersistenceService.get_table(
            "role_permissions",
            {
                "id": int,
                "organization_id": int,
                "action": str,
                "min_role": str,
                "updated_at": str,
            },
        ),
        groups_repo=PersistenceService.get_table(
            "groups",
            {
                "id": int,
                "organization_id": int,
                "name": str,
                "created_at": str,
            },
        ),
        group_project_grants_repo=PersistenceService.get_table(
            "group_project_grants",
            {
                "id": int,
                "group_id": int,
                "project_id": int,
                "created_at": str,
            },
        ),
        organization_ruleset_grants_repo=PersistenceService.get_table(
            "organization_ruleset_grants",
            {
                "id": int,
                "organization_id": int,
                "ruleset_id": str,
                "created_at": str,
            },
        ),
        project_ruleset_bindings_repo=PersistenceService.get_table(
            "project_ruleset_bindings",
            {
                "id": int,
                "project_id": int,
                "ruleset_id": str,
                "created_at": str,
            },
        ),
        organization_project_grants_repo=PersistenceService.get_table(
            "organization_project_grants",
            {
                "id": int,
                "organization_id": int,
                "project_id": int,
                "created_at": str,
            },
        ),
        organization_document_grants_repo=PersistenceService.get_table(
            "organization_document_grants",
            {
                "id": int,
                "organization_id": int,
                "document_id": int,
                "created_at": str,
            },
        ),
        project_document_bindings_repo=PersistenceService.get_table(
            "project_document_bindings",
            {
                "id": int,
                "project_id": int,
                "document_id": int,
                "created_at": str,
            },
        ),
        profiles_repo=PersistenceService.get_table(
            "profiles",
            {
                "id": str,
                "full_name": str,
                "avatar_url": str,
                "title": str,
                "default_organization_id": int,
                "preferences": dict,
                "created_at": str,
                "updated_at": str,
            },
            pk="id",
        ),
        audit_log_repo=PersistenceService.get_table(
            "audit_log",
            {
                "id": int,
                "occurred_at": str,
                "actor_id": str,
                "actor_email": str,
                "organization_id": int,
                "action": str,
                "resource_type": str,
                "resource_id": str,
                "metadata": dict,
            },
        ),
        llm_call_log_repo=PersistenceService.get_table(
            "llm_calls",
            {
                "id": int,
                "occurred_at": str,
                "organization_id": int,
                "project_id": int,
                "run_key": str,
                "context": str,
                "provider": str,
                "model": str,
                "input": list,
                "output": str,
                "status": str,
                "error": str,
                "input_tokens": int,
                "output_tokens": int,
                "total_tokens": int,
                "cost": float,
                "latency_ms": int,
                "metadata": dict,
            },
        ),
        scim_tokens_repo=PersistenceService.get_table(
            "scim_tokens",
            {
                "id": int,
                "organization_id": int,
                "token_hash": str,
                "created_at": str,
                "last_used_at": str,
                "revoked_at": str,
            },
        ),
        parsing_engine_instances_repo=PersistenceService.get_table(
            "parsing_engine_instances",
            {
                "id": int,
                "name": str,
                "kind": str,
                "api_url": str,
                "api_key": str,
                "strategy": str,
                "is_default": bool,
                "is_enabled": bool,
                "notes": str,
                "created_at": str,
                "updated_at": str,
            },
        ),
        llm_provider_instances_repo=PersistenceService.get_table(
            "llm_provider_instances",
            {
                "id": int,
                "organization_id": int,
                "name": str,
                "kind": str,
                "api_key": str,
                "api_base": str,
                "is_default": bool,
                "is_enabled": bool,
                "notes": str,
                "created_at": str,
                "updated_at": str,
            },
        ),
        llm_task_assignments_repo=PersistenceService.get_table(
            "llm_task_model_assignments",
            {
                "id": int,
                "organization_id": int,
                "task_key": str,
                "provider_instance_id": int,
                "model_id": str,
                "model_name": str,
                "context_length": int,
                "input_price_per_million": float,
                "output_price_per_million": float,
                "is_default": bool,
                "created_at": str,
            },
        ),
    )
