"""BIM Guard Application Entrypoint — FastAPI Gateway & Svelte 5 SPA."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.projects import get_authorized_project
from app.environment import load_env_file
from app.lifespan import (
    _apply_persisted_log_level as _apply_persisted_log_level,
)
from app.lifespan import (
    _backfill_code_metadata as _backfill_code_metadata,
)
from app.lifespan import (
    _schedule_seed_library_once_per_host as _schedule_seed_library_once_per_host,
)
from app.lifespan import (
    _seed_library as _seed_library,
)
from app.lifespan import (
    _seed_library_once_per_host as _seed_library_once_per_host,
)
from app.lifespan import (
    lifespan,
)
from app.logging_config import configure_logging, get_logger
from app.middleware import (
    AgentDiscoveryLinkMiddleware as AgentDiscoveryLinkMiddleware,
)
from app.middleware import (
    RequestLoggingMiddleware as RequestLoggingMiddleware,
)
from app.middleware import (
    SecurityHeadersMiddleware as SecurityHeadersMiddleware,
)
from app.middleware import (
    _resolve_allowed_origins as _resolve_allowed_origins,
)
from app.middleware import (
    register_exception_handlers,
    register_middleware,
)
from app.middleware import (
    request_validation_error_handler as request_validation_error_handler,
)
from app.middleware import (
    supabase_transport_error_handler as supabase_transport_error_handler,
)
from app.middleware import (
    unhandled_exception_handler as unhandled_exception_handler,
)
from app.modules.contracts import HealthCheckResponse
from app.routers import register_routers
from app.seo_routing import (
    SUFFIX_MEDIA_TYPES,
    WELL_KNOWN_MEDIA_TYPES,
    canonical_redirect,
    is_spa_path,
    prefers_markdown,
)

load_env_file()
configure_logging()
logger = get_logger(__name__)


# ==============================================================================
# Main FastAPI Gateway & Routing
# ==============================================================================
#
# OpenAPI tag catalog -- every tag passed to include_router()/a route decorator
# below is registered here with a description, so /api/docs groups routes with
# real explanations instead of bare names. "Public" marks routes that
# deliberately carry no auth dependency (see docs/CONVENTIONS.md's API
# Standards section) -- tests/test_api_contracts.py enforces that every route
# either depends on one of app.auth's CurrentUser dependencies or carries this
# tag, so an unauthenticated route is always a declared decision, not a gap.
TAGS_METADATA = [
    {"name": "Health", "description": "Liveness/readiness probe for the API gateway."},
    {"name": "Auth", "description": "The authenticated caller's own identity and profile."},
    {"name": "Dashboard", "description": "System-level compliance dashboard statistics."},
    {"name": "Projects", "description": "Project lifecycle and ISO 19650 CDE state."},
    {"name": "Models", "description": "IFC model attachment, replacement, and lifecycle for a project's models."},
    {"name": "Organizations", "description": "Organizations, membership, groups, and cross-tenant grants."},
    {"name": "Digital Inspector", "description": "Natural-language Q&A agent over one project's analysis results."},
    {"name": "Repositories", "description": "Registered GitHub repositories used as IFC model sources."},
    {"name": "Rules", "description": "The compliance rule library: CRUD, rulesets, extraction, import/export."},
    {"name": "Analysis", "description": "Triggering and retrieving architectural compliance runs."},
    {"name": "Documents", "description": "Uploaded specification documents and LLM-driven rule extraction."},
    {"name": "OpenCDE", "description": "buildingSMART OpenCDE Documents API compatibility surface."},
    {"name": "OpenCDE Foundation", "description": "buildingSMART OpenCDE Foundation API: versions, user, OAuth2."},
    {"name": "OpenCDE Documents", "description": "buildingSMART OpenCDE Documents API: document sync & listing."},
    {"name": "bSDD", "description": "buildingSMART Data Dictionary lookups (public reference data, proxied and cached)."},
    {"name": "BCF API", "description": "BCF 2.1 topics, comments, and viewpoints for a project."},
    {"name": "BCF API v2.1", "description": "BCF 2.1 viewpoint snapshot/bitmap image retrieval."},
    {"name": "Settings", "description": "Application-wide runtime configuration."},
    {"name": "ISO 19650 Naming", "description": "ISO 19650 information-container naming catalog and per-project config."},
    {"name": "Parsing Engines", "description": "Configured external IFC parsing engine instances."},
    {"name": "LLM Providers", "description": "Per-organization configured LLM provider instances and their models."},
    {"name": "Events", "description": "Server-Sent Events streaming of pipeline/engine progress."},
    {"name": "Audit Log", "description": "Superadmin-only read access to the sensitive-mutation audit trail."},
    {
        "name": "SCIM",
        "description": "SCIM 2.0 (RFC 7644) user/group provisioning for external IdPs (Okta, Azure AD, ...), "
        "authenticated by a per-organization bearer token rather than Supabase JWT.",
    },
    {
        "name": "Graph-RAG Copilot",
        "description": "Conversational Graph-RAG AI assistant and persistent thread management.",
    },
    {
        "name": "Public",
        "description": "Routes that intentionally require no authentication -- public reference "
        "data, static catalogs, or an OAuth2 handshake step that necessarily precedes "
        "having a token.",
    },
]

app = FastAPI(
    title="BIM Guard",
    summary="OpenBIM compliance gateway: IFC code checking, BCF issues and ISO 19650 CDE governance.",
    description=(
        "REST API behind the BIM Guard app: projects, IFC models, specification documents, rules, "
        "compliance analysis, BCF/IDS export and the project knowledge graph.\n\n"
        "**Authentication:** every `/api` route except `/api/health` needs a Supabase-issued JWT as "
        "`Authorization: Bearer <token>`; see [/auth.md](/auth.md). "
        "An MCP server exposing the same capabilities is available at `/mcp/` "
        "([server card](/.well-known/mcp/server-card.json)). "
        "A markdown index of the site for agents is at [/llms.txt](/llms.txt)."
    ),
    version="1.0.0",
    terms_of_service="https://bim-guard.xyz/terms",
    contact={"name": "BIM Guard", "url": "https://github.com/bim-guard/bim-guard"},
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    openapi_tags=TAGS_METADATA,
    lifespan=lifespan,
)

register_middleware(app)
register_exception_handlers(app)
register_routers(app)



@app.get(
    "/api/health",
    response_model=HealthCheckResponse,
    tags=["Health", "Public"],
    summary="API Gateway Health Check",
)
def health_check() -> HealthCheckResponse:
    """Return API gateway operational status, including which graph backend is live."""
    from app.bootstrap import get_container
    from app.services.neo4j_provider import Neo4jDatabaseProvider

    graph_backend = "none"
    try:
        provider = get_container().graph_service.provider
        if isinstance(provider, Neo4jDatabaseProvider):
            graph_backend = "neo4j"
    except Exception:
        pass

    return HealthCheckResponse(
        status="ok", service="bim-guard-api", version="1.0.0", graph_backend=graph_backend
    )


@app.get("/download/{fmt}/{project_id}", tags=["Analysis"], summary="Download report endpoint alias")
def download_report_alias(
    fmt: str,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    slug: str = "architecture",
):
    """Download analysis report in CSV, JSON, or BCF format."""
    from fastapi import Response

    from app.modules.pipeline_io.analysis_result_exporter import export
    from app.services.analysis_runner import RUNNABLE_SLUGS, run_analysis

    if project_id <= 0:
        raise HTTPException(status_code=400, detail="project_id must be a positive integer")

    if fmt not in ("csv", "json", "bcf"):
        raise HTTPException(status_code=404, detail=f"Unsupported export format '{fmt}'")

    if slug not in RUNNABLE_SLUGS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown slug '{slug}'. Must be one of: {', '.join(RUNNABLE_SLUGS)}",
        )

    result = run_analysis(slug, project_id)
    if result.get("compliance_error"):
        raise HTTPException(status_code=409, detail=result["compliance_error"])

    content, media_type, extension = export(result, fmt)
    filename = f"bimguard-{slug}-project-{project_id}.{extension}"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "Content-Length": str(len(content)),
        },
    )


# Mount static assets directory
static_dir = Path("static")
if static_dir.exists():
    app.mount("/static", StaticFiles(directory="static"), name="static")

def _resolve_public_html(filename: str) -> Path | None:
    """Resolve a public static HTML document across dist, public, or static folders."""
    for candidate in [
        Path("frontend/dist") / filename,
        Path("frontend/public") / filename,
        Path("static") / filename,
    ]:
        if candidate.is_file():
            return candidate
    return None


@app.get("/privacy.html", include_in_schema=False)
async def privacy_html_redirect():
    """301 the duplicate ``.html`` URL to the canonical clean path."""
    return RedirectResponse("/privacy", status_code=301)


@app.get("/terms.html", include_in_schema=False)
async def terms_html_redirect():
    """301 the duplicate ``.html`` URL to the canonical clean path."""
    return RedirectResponse("/terms", status_code=301)


@app.get("/privacy", response_class=FileResponse, include_in_schema=False)
async def privacy_page():
    """Serve standalone privacy policy for Google OAuth branding compliance and public access."""
    target = _resolve_public_html("privacy.html")
    if target:
        return FileResponse(target, media_type="text/html")
    raise HTTPException(status_code=404, detail="Privacy policy not found.")


@app.get("/terms", response_class=FileResponse, include_in_schema=False)
async def terms_page():
    """Serve standalone terms of service for Google OAuth branding compliance and public access."""
    target = _resolve_public_html("terms.html")
    if target:
        return FileResponse(target, media_type="text/html")
    raise HTTPException(status_code=404, detail="Terms of service not found.")


@app.get("/sitemap.xml", response_class=FileResponse, include_in_schema=False)
async def sitemap_xml():
    """Serve sitemap.xml for search engine indexing."""
    target = _resolve_public_html("sitemap.xml")
    if target:
        return FileResponse(target, media_type="application/xml")
    raise HTTPException(status_code=404, detail="Sitemap not found.")


@app.get("/robots.txt", response_class=FileResponse, include_in_schema=False)
async def robots_txt():
    """Serve robots.txt for search engine crawler governance."""
    target = _resolve_public_html("robots.txt")
    if target:
        return FileResponse(target, media_type="text/plain")
    raise HTTPException(status_code=404, detail="Robots.txt not found.")


_PUBLIC_CACHE_CONTROL = "public, max-age=3600"


def _public_text_file(filename: str, media_type: str) -> FileResponse:
    """Serve a generated agent-facing text file, or 404 if it has not been generated."""
    target = _resolve_public_html(filename)
    if not target:
        raise HTTPException(status_code=404, detail=f"{filename} not found.")
    return FileResponse(target, media_type=media_type, headers={"Cache-Control": _PUBLIC_CACHE_CONTROL})


@app.get("/llms.txt", include_in_schema=False)
async def llms_txt():
    """Serve llms.txt: a curated, LLM-readable index of the site (llmstxt.org)."""
    return _public_text_file("llms.txt", SUFFIX_MEDIA_TYPES[".txt"])


@app.get("/llms-full.txt", include_in_schema=False)
async def llms_full_txt():
    """Serve llms-full.txt: all public page copy and manual text in one markdown document."""
    return _public_text_file("llms-full.txt", SUFFIX_MEDIA_TYPES[".txt"])


@app.get("/og-image.png", response_class=FileResponse, include_in_schema=False)
async def og_image():
    """Serve Open Graph social sharing preview image."""
    target = _resolve_public_html("og-image.png")
    if target:
        return FileResponse(target, media_type="image/png")
    raise HTTPException(status_code=404, detail="Open Graph image not found.")


# Production SPA Client Serving & Fallback
frontend_dist = Path("frontend/dist")

_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
_REVALIDATE_CACHE_CONTROL = "no-cache"


class ImmutableStaticFiles(StaticFiles):
    """Serve Vite's content-hashed bundles with a one-year immutable cache policy.

    Every file under ``/assets`` carries a content hash in its name, so a changed
    file always gets a new URL and the old one can be cached forever.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = _IMMUTABLE_CACHE_CONTROL
        return response


if (frontend_dist / "index.html").exists():
    assets_dir = frontend_dist / "assets"
    if assets_dir.exists():
        app.mount("/assets", ImmutableStaticFiles(directory=str(assets_dir)), name="frontend-assets")

    def _public_file_response(path: Path, full_path: str) -> FileResponse:
        """Serve a file from dist with the right type, and markdown twins on request."""
        media_type = WELL_KNOWN_MEDIA_TYPES.get(full_path) or SUFFIX_MEDIA_TYPES.get(path.suffix)
        headers = {"Cache-Control": _PUBLIC_CACHE_CONTROL} if media_type else None
        return FileResponse(path, media_type=media_type, headers=headers)

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_spa(full_path: str, request: Request):
        """Serve the Svelte 5 SPA, public pages, and agent-friendly variants of them.

        Unknown paths get a real 404 (with the SPA shell so people still land in
        the app): returning 200 for everything made ``/llms.txt``-style probes
        look like success and let crawlers index junk URLs as duplicates of "/".
        """
        if full_path.startswith("api/") or full_path.startswith("static/") or full_path.startswith("download/"):
            raise HTTPException(status_code=404, detail="Endpoint not found.")
        dist_resolved = frontend_dist.resolve()
        if full_path:
            redirect = canonical_redirect(full_path)
            if redirect and (frontend_dist / f"{redirect.lstrip('/')}.html").is_file():
                return RedirectResponse(redirect, status_code=301)

            file_candidate = (frontend_dist / full_path).resolve()
            if not file_candidate.is_relative_to(dist_resolved):
                raise HTTPException(status_code=404, detail="Endpoint not found.")
            if file_candidate.is_file():
                return _public_file_response(file_candidate, full_path)

            html_candidate = (frontend_dist / f"{full_path}.html").resolve()
            if not html_candidate.is_relative_to(dist_resolved):
                raise HTTPException(status_code=404, detail="Endpoint not found.")
            if html_candidate.is_file():
                # Content negotiation: agents sending Accept: text/markdown get the
                # generated twin (scripts/generate_public_pages.py); browsers never do.
                md_candidate = (frontend_dist / f"{full_path}.md").resolve()
                if md_candidate.is_file() and prefers_markdown(request.headers.get("accept", "")):
                    return FileResponse(
                        md_candidate,
                        media_type=SUFFIX_MEDIA_TYPES[".md"],
                        headers={"Vary": "Accept", "Cache-Control": _PUBLIC_CACHE_CONTROL},
                    )
                return FileResponse(html_candidate, headers={"Vary": "Accept"})
        # index.html names the current hashed bundles, so it must revalidate.
        if is_spa_path(full_path):
            return FileResponse(
                frontend_dist / "index.html",
                headers={"Cache-Control": _REVALIDATE_CACHE_CONTROL},
            )
        return FileResponse(
            frontend_dist / "index.html",
            status_code=404,
            headers={"Cache-Control": _REVALIDATE_CACHE_CONTROL, "X-Robots-Tag": "noindex"},
        )
else:
    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def root_dev():
        """Development fallback when frontend is not built."""
        return {
            "name": "BIM Guard API Gateway",
            "version": "1.0.0",
            "docs": "/api/docs",
            "frontend_dev_server": "http://localhost:5173",
            "status": "ready",
        }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
