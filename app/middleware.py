"""FastAPI middleware stack and exception handlers."""

from __future__ import annotations

import logging
import os
import uuid
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from httpx import TransportError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware

from app.errors import FeatureNotAvailable, FileRejected, UploadFailed
from app.logging_config import TRACE, get_logger, reset_request_id, set_request_id
from app.seo_routing import x_robots_for_api

logger = get_logger(__name__)

_SLOW_REQUEST_MS = float(os.environ.get("BIM_GUARD_SLOW_REQUEST_MS", "2000") or 2000)
_QUIET_PATHS = frozenset({"/api/health"})


def _resolve_allowed_origins(env_str: str | None = None) -> list[str]:
    """Resolve CORS origins by unioning default local origins with any custom domains."""
    default_origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    raw = os.getenv("BIM_GUARD_ALLOWED_ORIGINS", "") if env_str is None else env_str
    custom = [o.strip() for o in raw.split(",") if o.strip()]
    if "*" in custom:
        return ["*"]
    return list(dict.fromkeys(default_origins + custom))


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add standard defense-in-depth HTTP security headers to all responses."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "img-src 'self' data: blob: https:; "
            "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' blob: https://esm.sh https://unpkg.com https://static.cloudflareinsights.com; "
            "worker-src 'self' blob:; "
            "child-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "connect-src 'self' ws: wss: https: http: blob:; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "frame-ancestors 'none'; "
            "object-src 'none';",
        )
        return response


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Tag each request with an id and log its latency."""

    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = (
            incoming if 0 < len(incoming) <= 64 and incoming.isprintable() else uuid.uuid4().hex[:12]
        )
        token = set_request_id(request_id)
        started = perf_counter()
        path = request.url.path
        try:
            try:
                response = await call_next(request)
            except Exception:
                logger.exception(
                    "Request failed method=%s path=%s duration_ms=%.1f",
                    request.method,
                    path,
                    (perf_counter() - started) * 1000,
                )
                raise
            response.headers["X-Request-ID"] = request_id
            if not path.startswith("/static/") and not path.startswith("/assets/"):
                duration_ms = (perf_counter() - started) * 1000
                if path in _QUIET_PATHS and response.status_code < 500:
                    level = TRACE
                elif response.status_code >= 500 or duration_ms >= _SLOW_REQUEST_MS:
                    level = logging.WARNING
                else:
                    level = logging.DEBUG
                logger.log(
                    level,
                    "Request method=%s path=%s status=%d duration_ms=%.1f%s",
                    request.method,
                    path,
                    response.status_code,
                    duration_ms,
                    " SLOW" if duration_ms >= _SLOW_REQUEST_MS else "",
                )
            return response
        finally:
            reset_request_id(token)


class AgentDiscoveryLinkMiddleware(BaseHTTPMiddleware):
    """Advertise API discovery docs via the Link header and keep private API paths out of indexes."""

    LINK_HEADER = (
        '</api/openapi.json>; rel="service-desc", '
        '</api/docs>; rel="service-doc", '
        '</.well-known/api-catalog>; rel="api-catalog", '
        '</auth.md>; rel="auth"'
    )

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Link", self.LINK_HEADER)
        x_robots = x_robots_for_api(request.url.path)
        if x_robots:
            response.headers.setdefault("X-Robots-Tag", x_robots)
        return response


def register_middleware(app: FastAPI) -> None:
    """Attach CORS, compression, security headers, discovery links, and request logging."""
    allowed_origins = _resolve_allowed_origins()
    allow_creds = "*" not in allowed_origins

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=allow_creds,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(AgentDiscoveryLinkMiddleware)
    app.add_middleware(RequestLoggingMiddleware)


async def supabase_transport_error_handler(
    request: Request, exc: TransportError
) -> JSONResponse:
    logger.warning("Supabase unreachable on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database temporarily unavailable. Please try again."},
    )


async def request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    parts: list[str] = []
    for err in exc.errors():
        loc = err.get("loc") or ()
        field = ".".join(str(p) for p in loc[1:])
        msg = err.get("msg", "Invalid value")
        parts.append(f"{field}: {msg}" if field else str(msg))
    detail = "; ".join(parts) or "Invalid request."
    return JSONResponse(status_code=422, content={"detail": detail})


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "Unhandled exception on %s %s", request.method, request.url.path, exc_info=exc
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


async def feature_not_available_handler(
    request: Request, exc: FeatureNotAvailable
) -> JSONResponse:
    return JSONResponse(status_code=501, content={"detail": str(exc)})


async def file_rejected_handler(request: Request, exc: FileRejected) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


async def upload_failed_handler(request: Request, exc: UploadFailed) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": str(exc)})


def register_exception_handlers(app: FastAPI) -> None:
    """Register consistent JSON exception handlers on the FastAPI application."""
    app.add_exception_handler(TransportError, supabase_transport_error_handler)
    app.add_exception_handler(RequestValidationError, request_validation_error_handler)
    app.add_exception_handler(FeatureNotAvailable, feature_not_available_handler)
    app.add_exception_handler(FileRejected, file_rejected_handler)
    app.add_exception_handler(UploadFailed, upload_failed_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
