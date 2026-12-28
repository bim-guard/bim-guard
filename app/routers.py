"""API router registration and MCP server mounting."""

from __future__ import annotations

from fastapi import FastAPI

from app.api import (
    analyze as api_analyze,
)
from app.api import (
    audit_log as api_audit_log,
)
from app.api import (
    auth as api_auth,
)
from app.api import (
    bcf_routes as api_bcf,
)
from app.api import (
    bsdd as api_bsdd,
)
from app.api import (
    cde_integration as api_cde,
)
from app.api import (
    copilot as api_copilot,
)
from app.api import (
    dashboard as api_dashboard,
)
from app.api import (
    digital_inspector as api_digital_inspector,
)
from app.api import (
    documents as api_documents,
)
from app.api import (
    evaluation as api_evaluation,
)
from app.api import (
    events as api_events,
)
from app.api import (
    graph_routes as api_graph,
)
from app.api import (
    llm_calls as api_llm_calls,
)
from app.api import (
    llm_provider_instances as api_llm_provider_instances,
)
from app.api import (
    models as api_models,
)
from app.api import (
    naming_config as api_naming_config,
)
from app.api import (
    organizations as api_organizations,
)
from app.api import (
    parsing_engine_instances as api_parsing_engine_instances,
)
from app.api import (
    parsing_engines as api_parsing_engines,
)
from app.api import (
    permissions as api_permissions,
)
from app.api import (
    projects as api_projects,
)
from app.api import (
    repositories as api_repositories,
)
from app.api import (
    rules as api_rules,
)
from app.api import (
    scim as api_scim,
)
from app.api import (
    settings as api_settings,
)
from app.api import (
    sparql_routes as api_sparql,
)
from app.mcp_server import mount_mcp


def register_routers(app: FastAPI) -> None:
    """Mount all REST API routers and the MCP server on the FastAPI app."""
    app.include_router(api_auth.router, prefix="/api/auth", tags=["Auth"])
    app.include_router(api_dashboard.router, prefix="/api/dashboard", tags=["Dashboard"])
    app.include_router(api_projects.router, prefix="/api/projects", tags=["Projects"])
    app.include_router(api_models.router, prefix="/api", tags=["Models"])
    app.include_router(
        api_organizations.router, prefix="/api/organizations", tags=["Organizations"]
    )
    app.include_router(
        api_digital_inspector.router, prefix="/api/projects", tags=["Digital Inspector"]
    )
    app.include_router(api_repositories.router, prefix="/api/repositories", tags=["Repositories"])
    app.include_router(api_rules.flexible_router, prefix="/api/rules", tags=["Rules"])
    app.include_router(api_rules.router, prefix="/api/rules", tags=["Rules"])
    app.include_router(api_analyze.router, prefix="/api/analyze", tags=["Analysis"])
    app.include_router(api_evaluation.router, prefix="/api/evaluation", tags=["Evaluation"])
    app.include_router(api_documents.router, prefix="/api/documents", tags=["Documents"])
    app.include_router(api_documents.flexible_router, prefix="/api/documents", tags=["Documents"])
    app.include_router(api_cde.router, prefix="/api/cde", tags=["OpenCDE"])
    app.include_router(api_bsdd.router, prefix="/api/bsdd", tags=["bSDD"])
    app.include_router(api_bcf.public_router, prefix="/api/bcf", tags=["BCF API"])
    app.include_router(api_bcf.router, prefix="/api/bcf", tags=["BCF API"])
    app.include_router(api_settings.router, prefix="/api/settings", tags=["Settings"])
    app.include_router(
        api_naming_config.router, prefix="/api/naming-config", tags=["ISO 19650 Naming"]
    )
    app.include_router(
        api_parsing_engines.router,
        prefix="/api/parsing-engines",
        tags=["Parsing Engines"],
    )
    app.include_router(
        api_parsing_engine_instances.router,
        prefix="/api/organizations",
        tags=["Parsing Engines"],
    )
    app.include_router(
        api_permissions.router,
        prefix="/api/permissions",
        tags=["Permissions"],
    )
    app.include_router(
        api_llm_provider_instances.router,
        prefix="/api/organizations",
        tags=["LLM Providers"],
    )
    app.include_router(api_sparql.router, prefix="/api", tags=["sparql"])
    app.include_router(api_graph.router, prefix="/api", tags=["Graph & Spatial Intelligence"])
    app.include_router(api_copilot.router, prefix="/api", tags=["Graph-RAG Copilot"])
    app.include_router(api_events.router, prefix="/api", tags=["Events"])
    app.include_router(api_audit_log.router, prefix="/api/audit-log", tags=["Audit Log"])
    app.include_router(api_llm_calls.router, prefix="/api/llm-calls", tags=["LLM Call Log"])
    app.include_router(api_scim.router, prefix="/api/scim/v2", tags=["SCIM"])

    mount_mcp(app)
