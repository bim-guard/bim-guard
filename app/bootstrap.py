"""Application bootstrap module for centralized engine and repository composition.

Adheres to the Dependency Inversion Principle (DIP):
Constructs and wires all persistence adapters, object storage, and physics engines
into high-level domain services, replacing ad-hoc internal instantiation across
the codebase.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from app.bootstrap_repos import RepositoryBundle, build_repositories
from app.logging_config import get_logger
from app.modules.comparator.engine_registry import (
    RuleEngineRegistry,
    register_default_engines,
)
from app.modules.document_parsing.engines.docling_driver import (
    DoclingHostedDriver,
    DoclingLocalDriver,
)
from app.application.orchestrator import BIMGuard_App
from app.services.arch_analysis_service import ArchAnalysisService
from app.services.audit_log_service import AuditLogService
from app.services.db_adapters import DatabaseAdapter
from app.services.digital_inspector_service import DigitalInspectorService
from app.services.document_access_service import DocumentAccessService
from app.services.documents_service import DocumentService
from app.services.evaluation_service import EvaluationService
from app.services.github_repo_service import GitHubRepoService
from app.services.graph_database import GraphService
from app.services.graph_triplestore_service import GraphTriplestoreService
from app.services.ifc_pipeline_service import IFCPipelineService
from app.services.llm_call_log_service import LLMCallLogService
from app.services.llm_provider_instances_service import LLMProviderInstancesService
from app.services.llm_task_assignment_service import LLMTaskAssignmentService
from app.services.membership_service import MembershipService
from app.services.model_lineage import SupabaseModelLineageRepository
from app.services.models_service import ModelsService
from app.services.naming_config_service import (
    NamingConfigService,
)
from app.services.neo4j_provider import Neo4jDatabaseProvider
from app.services.object_storage import ObjectStorage
from app.services.parsing_engine_instances_service import ParsingEngineInstancesService
from app.services.permission_service import PermissionService
from app.services.persistence import PersistenceService
from app.services.pipeline_services import AnalysisService
from app.services.profile_service import ProfileService
from app.services.projects_service import ProjectsService
from app.services.report_artifacts import ReportArtifactService
from app.services.report_service import ReportService
from app.services.rule_check_category_service import RuleCheckCategoryService
from app.services.rules_service import RuleService
from app.services.ruleset_access_service import RulesetAccessService
from app.services.scim_service import ScimService
from app.services.scim_token_service import ScimTokenService
from app.services.settings_service import SettingsService
from app.services.static_data_service import StaticDataService
from app.services.user_admin_service import UserAdminService

logger = get_logger(__name__)


@dataclass
class ApplicationContainer:
    """Central dependency container holding wired services and repositories."""

    storage: ObjectStorage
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
    parsing_engine_instances_repo: DatabaseAdapter
    llm_provider_instances_repo: DatabaseAdapter
    llm_task_assignments_repo: DatabaseAdapter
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
    evaluation_findings_repo: DatabaseAdapter
    lineage: SupabaseModelLineageRepository
    static_data_service: StaticDataService
    projects_service: ProjectsService
    models_service: ModelsService
    rules_service: RuleService
    rule_check_category_service: RuleCheckCategoryService
    documents_service: DocumentService
    settings_service: SettingsService
    github_repo_service: GitHubRepoService
    naming_config_service: NamingConfigService
    parsing_engine_instances_service: ParsingEngineInstancesService
    llm_provider_instances_service: LLMProviderInstancesService
    llm_task_assignment_service: LLMTaskAssignmentService
    membership_service: MembershipService
    profile_service: ProfileService
    permission_service: PermissionService
    user_admin_service: UserAdminService
    audit_log_service: AuditLogService
    llm_call_log_service: LLMCallLogService
    scim_token_service: ScimTokenService
    scim_service: ScimService
    ruleset_access_service: RulesetAccessService
    document_access_service: DocumentAccessService
    analysis_service: AnalysisService
    ifc_pipeline_service: IFCPipelineService
    arch_analysis_service: ArchAnalysisService
    evaluation_service: EvaluationService
    report_service: ReportService
    digital_inspector_service: DigitalInspectorService
    graph_service: Any  # typed properly in the import if desired, but Any works for now without circular imports
    graph_triplestore_service: GraphTriplestoreService
    bimguard_app: BIMGuard_App
    engine_registry: RuleEngineRegistry = field(default_factory=RuleEngineRegistry)


_container: ApplicationContainer | None = None


def _register_llm_call_logging_callback(llm_call_log_service: LLMCallLogService) -> None:
    """Register the LLM call logger on litellm.callbacks, once per process.

    litellm.callbacks is process-wide global state, not a per-request
    dependency, so this can't go through the usual constructor-injection
    path -- it's the same trade-off every litellm observability integration
    (Langfuse, Helicone, ...) makes. Guarded by type-check so rebuilding the
    container (e.g. in tests) does not stack duplicate loggers that would
    each write their own copy of every call.
    """
    import litellm

    from app.services.llm_logging_callback import LLMCallLoggingCallback

    litellm.callbacks = [
        cb for cb in litellm.callbacks if not isinstance(cb, LLMCallLoggingCallback)
    ] + [LLMCallLoggingCallback(llm_call_log_service)]


def _build_graph_services() -> tuple[GraphService, GraphTriplestoreService | None]:
    """Initialize Neo4j/Kuzu GraphService and optional Oxigraph triplestore."""
    neo4j_uri = os.environ.get("NEO4J_URI", "").strip()
    graph_service = None
    if neo4j_uri:
        try:
            neo4j_provider = Neo4jDatabaseProvider(
                uri=neo4j_uri,
                username=os.environ.get("NEO4J_USERNAME", "neo4j"),
                password=os.environ.get("NEO4J_PASSWORD", None),
                database=os.environ.get("NEO4J_DATABASE", "neo4j"),
            )
            # Explicitly checked rather than passed as verify_connectivity=True
            # to the constructor: that flag's own check swallows a failed
            # connectivity probe into a logged warning and keeps going, so a
            # bad/unreachable NEO4J_URI would otherwise produce a GraphService
            # that only fails on its first real query instead of falling
            # through to Kùzu below, the way every other init failure here does.
            if neo4j_provider.verify_connectivity():
                graph_service = GraphService(provider=neo4j_provider)
                try:
                    neo4j_provider.ensure_vector_index("document_section_vector", "DocumentSection", "embedding", 1536)
                    neo4j_provider.ensure_fulltext_index("document_section_fulltext", "DocumentSection", ["section_number", "section_name", "summary"])
                    neo4j_provider.ensure_fulltext_index("ifc_product_fulltext", "IfcProduct", ["name", "guid", "ifc_type", "tag"])
                    neo4j_provider.ensure_index("IfcProduct", "id")
                    neo4j_provider.ensure_index("IfcProduct", "guid")
                    neo4j_provider.ensure_index("IfcProduct", "project_id")
                    neo4j_provider.ensure_index("IfcBuildingStorey", "id")
                    neo4j_provider.ensure_index("IfcBuildingStorey", "project_id")
                    neo4j_provider.ensure_index("IfcSpace", "id")
                    neo4j_provider.ensure_index("IfcSpace", "project_id")
                    # Compliance lineage ingest MATCHes these by id on every run.
                    neo4j_provider.ensure_index("ComplianceVerdict", "id")
                    neo4j_provider.ensure_index("Rule", "id")
                    neo4j_provider.ensure_index("Issue", "id")
                except Exception as index_err:
                    logger.debug("Neo4j GraphRAG index setup note: %s", index_err)
                logger.info("Initialized GraphService with Neo4jDatabaseProvider (%s)", neo4j_uri)
            else:
                logger.warning("Neo4j at %s is unreachable", neo4j_uri)
        except Exception as e:
            logger.warning("Could not initialize Neo4jDatabaseProvider: %s", e)

    if graph_service is None:
        graph_service = GraphService()

    try:
        graph_triplestore_service: GraphTriplestoreService | None = GraphTriplestoreService(
            store_path=".oxigraph_db"
        )
    except Exception as e:
        # pyoxigraph's on-disk store takes an exclusive process-level lock,
        # so a second process pointed at the same .oxigraph_db path (another
        # test worker, or another uvicorn worker in a multi-worker
        # production deployment) cannot open it and lands here. The
        # in-memory fallback keeps that process working, but its triplestore
        # is then private to this process -- SPARQL/LBD persistence in a
        # multi-worker deployment will not be consistent across workers
        # until this store is moved off a single shared on-disk path (e.g. a
        # dedicated triplestore service each worker connects to over the
        # network) rather than an embedded per-process store.
        logger.warning(f"Could not initialize GraphTriplestoreService with disk store: {e}")
        try:
            graph_triplestore_service = GraphTriplestoreService()
        except Exception as e_mem:
            logger.warning("Could not initialize in-memory GraphTriplestoreService: %s", e_mem)
            graph_triplestore_service = None

    return graph_service, graph_triplestore_service


def _start_background_prewarm() -> None:
    """Pre-warm the local bSDD ontology cache without blocking startup."""
    import threading

    from app.services.bsdd_ontology_repository import get_bsdd_ontology_repository

    def _prewarm_bsdd_cache():
        try:
            get_bsdd_ontology_repository()._refresh_if_stale()
        except Exception:
            pass

    threading.Thread(target=_prewarm_bsdd_cache, daemon=True).start()


def build_default_container() -> ApplicationContainer:
    """Compose default infrastructure repositories, engines, and domain services."""
    logger.info("Initializing ApplicationContainer with default repositories and engines")

    # 1. Object storage & persistence repositories
    storage = ObjectStorage()
    repos: RepositoryBundle = build_repositories()

    # 2. Model Lineage & Static Data
    lineage = SupabaseModelLineageRepository(lineage_repo=repos.lineage_repo)
    static_data_service = StaticDataService(
        assets_repo=repos.assets_repo,
        settings_repo=repos.settings_repo,
    )

    # 3. Domain Services
    models_service = ModelsService(
        ifc_files_repo=repos.ifc_files_repo,
        storage=storage,
        lineage=lineage,
    )

    projects_service = ProjectsService(
        projects_repo=repos.projects_repo,
        standards_repo=repos.standards_repo,
        client_documents_repo=repos.client_documents_repo,
        storage=storage,
        models_service=models_service,
        report_artifacts=ReportArtifactService(storage=storage),
    )
    models_service.bind_project_mirror(projects_service)

    documents_service = DocumentService(
        documents_repo=repos.documents_repo,
        storage=storage,
    )

    rule_check_category_service = RuleCheckCategoryService()

    rules_service = RuleService(
        rules_repo=repos.rules_repo,
        folders_repo=repos.folders_repo,
        documents_service=documents_service,
        check_categories=rule_check_category_service,
    )

    settings_service = SettingsService(
        static_data_service=static_data_service,
    )

    github_repo_service = GitHubRepoService(
        github_repos_repo=repos.github_repos_repo,
        models_service=models_service,
    )

    membership_service = MembershipService(
        memberships_repo=repos.memberships_repo,
        organizations_repo=repos.organizations_repo,
        invites_repo=repos.organization_invites_repo,
        groups_repo=repos.groups_repo,
        group_project_grants_repo=repos.group_project_grants_repo,
        organization_project_grants_repo=repos.organization_project_grants_repo,
    )

    ruleset_access_service = RulesetAccessService(
        organization_ruleset_grants_repo=repos.organization_ruleset_grants_repo,
        project_ruleset_bindings_repo=repos.project_ruleset_bindings_repo,
    )

    document_access_service = DocumentAccessService(
        organization_document_grants_repo=repos.organization_document_grants_repo,
        project_document_bindings_repo=repos.project_document_bindings_repo,
    )

    profile_service = ProfileService(profiles_repo=repos.profiles_repo)

    permission_service = PermissionService(
        role_permissions_repo=repos.role_permissions_repo,
        membership_service=membership_service,
        profile_service=profile_service,
    )

    user_admin_service = UserAdminService(PersistenceService.get_db())

    audit_log_service = AuditLogService(audit_log_repo=repos.audit_log_repo)

    llm_call_log_service = LLMCallLogService(llm_call_log_repo=repos.llm_call_log_repo)
    _register_llm_call_logging_callback(llm_call_log_service)

    scim_token_service = ScimTokenService(scim_tokens_repo=repos.scim_tokens_repo)

    scim_service = ScimService(
        membership_service=membership_service,
        profile_service=profile_service,
        db_client=PersistenceService.get_db(),
    )

    # Seed default repo if database is empty
    try:
        if not github_repo_service.list_repos():
            default_org = next(
                iter(repos.organizations_repo.rows_where("slug = ?", ["default"], limit=1)),
                None,
            )
            org_id = default_org["id"] if default_org is not None else 1
            github_repo_service.create_repo(
                url="https://github.com/bim-guard/bim-guard-test-models",
                organization_id=org_id,
                name="bim-guard-test-models",
                branch="main",
                description="Official BIM-Guard test models repository containing architectural, structural, HVAC, electrical, and plumbing IFC models.",
            )
    except Exception:
        logger.warning("Could not seed default GitHub repository; continuing startup", exc_info=True)

    naming_config_service = NamingConfigService(
        naming_repo=repos.naming_config_repo,
    )

    parsing_engine_instances_service = ParsingEngineInstancesService(
        instances_repo=repos.parsing_engine_instances_repo,
    )

    llm_provider_instances_service = LLMProviderInstancesService(
        instances_repo=repos.llm_provider_instances_repo,
    )

    llm_task_assignment_service = LLMTaskAssignmentService(
        assignments_repo=repos.llm_task_assignments_repo,
        provider_instances_service=llm_provider_instances_service,
    )

    # Seed the registry from legacy env vars on first boot, so existing
    # DOCLING_* deployments keep working without manual setup. Each named
    # instance is seeded independently (checked by name, not "table is
    # empty") so a later env var still gets picked up. Once seeded, an
    # instance's fields are the database's to own; these env vars are only
    # ever consulted to create a missing row, never to update an existing one.
    try:
        from app.modules.config import (
            DOCLING_API_KEY,
            DOCLING_LOCAL_URL,
            DOCLING_SERVICE_URL,
        )

        has_default = any(
            row.get("is_default") for row in parsing_engine_instances_service.list_instances(None)
        )

        def _seed_if_missing(name: str, **kwargs) -> None:
            nonlocal has_default
            if parsing_engine_instances_service.get_by_name(None, name):
                return
            parsing_engine_instances_service.create_instance(
                None, name=name, is_default=not has_default, **kwargs
            )
            has_default = True

        if DOCLING_SERVICE_URL and DOCLING_API_KEY:
            _seed_if_missing(
                "docling-hosted",
                kind=DoclingHostedDriver.kind,
                api_url=DOCLING_SERVICE_URL,
                api_key=DOCLING_API_KEY,
                notes="Hosted Docling Serve instance (seeded from DOCLING_SERVICE_URL/DOCLING_API_KEY).",
            )
        if DOCLING_LOCAL_URL:
            _seed_if_missing(
                "docling-local",
                kind=DoclingLocalDriver.kind,
                api_url=DOCLING_LOCAL_URL,
                notes="Self-hosted docling-serve Docker container (seeded from DOCLING_LOCAL_URL).",
            )
    except Exception:
        logger.warning(
            "Could not seed default parsing engine instances; continuing startup", exc_info=True
        )

    analysis_service = AnalysisService()
    ifc_pipeline_service = IFCPipelineService()

    # 5. Physics & Architectural Engines & Registry
    registry = RuleEngineRegistry()
    register_default_engines(registry)

    arch_analysis_service = ArchAnalysisService(
        projects_service=projects_service,
        rules_service=rules_service,
        documents_service=documents_service,
        engine_registry=registry,
        ruleset_access_service=ruleset_access_service,
        evaluation_findings_repo=repos.evaluation_findings_repo,
    )

    evaluation_service = EvaluationService(
        findings_repo=repos.evaluation_findings_repo,
        arch_analysis_service=arch_analysis_service,
    )

    report_service = ReportService(
        projects_service=projects_service,
        models_service=models_service,
        rules_service=rules_service,
    )

    digital_inspector_service = DigitalInspectorService()

    graph_service, graph_triplestore_service = _build_graph_services()

    projects_service.bind_graph_services(
        graph_service=graph_service, graph_triplestore_service=graph_triplestore_service
    )

    bimguard_app = BIMGuard_App(
        projects_service=projects_service,
        models_service=models_service,
        documents_service=documents_service,
        rules_service=rules_service,
        analysis_service=analysis_service,
        triplestore_service=graph_triplestore_service,
        graph_service=graph_service,
    )
    from app.digital_inspector.tools import register_container_provider
    from app.modules.llm_providers.key_resolver import register_provider_instances_service
    from app.modules.rule_reliability import register_bsdd_ontology_provider
    from app.services.bsdd_ontology_repository import get_bsdd_ontology_repository
    from app.services.pipeline_services import PipelineOrchestratorService

    register_container_provider(lambda: get_container())
    register_provider_instances_service(llm_provider_instances_service)
    register_bsdd_ontology_provider(get_bsdd_ontology_repository)
    PipelineOrchestratorService.register_workflow(bimguard_app)

    _start_background_prewarm()

    return ApplicationContainer(
        storage=storage,
        projects_repo=repos.projects_repo,
        standards_repo=repos.standards_repo,
        client_documents_repo=repos.client_documents_repo,
        ifc_files_repo=repos.ifc_files_repo,
        documents_repo=repos.documents_repo,
        rules_repo=repos.rules_repo,
        folders_repo=repos.folders_repo,
        lineage_repo=repos.lineage_repo,
        assets_repo=repos.assets_repo,
        settings_repo=repos.settings_repo,
        github_repos_repo=repos.github_repos_repo,
        naming_config_repo=repos.naming_config_repo,
        parsing_engine_instances_repo=repos.parsing_engine_instances_repo,
        llm_provider_instances_repo=repos.llm_provider_instances_repo,
        llm_task_assignments_repo=repos.llm_task_assignments_repo,
        organizations_repo=repos.organizations_repo,
        memberships_repo=repos.memberships_repo,
        organization_invites_repo=repos.organization_invites_repo,
        role_permissions_repo=repos.role_permissions_repo,
        groups_repo=repos.groups_repo,
        group_project_grants_repo=repos.group_project_grants_repo,
        organization_ruleset_grants_repo=repos.organization_ruleset_grants_repo,
        project_ruleset_bindings_repo=repos.project_ruleset_bindings_repo,
        organization_project_grants_repo=repos.organization_project_grants_repo,
        organization_document_grants_repo=repos.organization_document_grants_repo,
        project_document_bindings_repo=repos.project_document_bindings_repo,
        profiles_repo=repos.profiles_repo,
        audit_log_repo=repos.audit_log_repo,
        llm_call_log_repo=repos.llm_call_log_repo,
        scim_tokens_repo=repos.scim_tokens_repo,
        evaluation_findings_repo=repos.evaluation_findings_repo,
        lineage=lineage,
        static_data_service=static_data_service,
        projects_service=projects_service,
        models_service=models_service,
        rules_service=rules_service,
        rule_check_category_service=rule_check_category_service,
        documents_service=documents_service,
        settings_service=settings_service,
        github_repo_service=github_repo_service,
        naming_config_service=naming_config_service,
        parsing_engine_instances_service=parsing_engine_instances_service,
        llm_provider_instances_service=llm_provider_instances_service,
        llm_task_assignment_service=llm_task_assignment_service,
        membership_service=membership_service,
        profile_service=profile_service,
        permission_service=permission_service,
        user_admin_service=user_admin_service,
        audit_log_service=audit_log_service,
        llm_call_log_service=llm_call_log_service,
        scim_token_service=scim_token_service,
        scim_service=scim_service,
        ruleset_access_service=ruleset_access_service,
        document_access_service=document_access_service,
        analysis_service=analysis_service,
        ifc_pipeline_service=ifc_pipeline_service,
        arch_analysis_service=arch_analysis_service,
        evaluation_service=evaluation_service,
        report_service=report_service,
        digital_inspector_service=digital_inspector_service,
        graph_service=graph_service,
        graph_triplestore_service=graph_triplestore_service,
        engine_registry=registry,
        bimguard_app=bimguard_app,
    )



def get_container() -> ApplicationContainer:
    """Return the global singleton ApplicationContainer, initializing if necessary."""
    global _container
    if _container is None:
        _container = build_default_container()
    return _container


def set_container(container: ApplicationContainer) -> None:
    """Explicitly override the global application container (e.g. for testing)."""
    global _container
    _container = container


def reset_container() -> None:
    """Reset the global container singleton so the next call rebuilds defaults."""
    global _container
    _container = None
