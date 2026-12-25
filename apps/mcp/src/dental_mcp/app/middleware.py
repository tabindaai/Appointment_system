"""HTTP middleware: JWT authentication, tenant isolation, CORS, and MCP context propagation."""

import logging
from typing import Any

from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from dental_mcp.core.config import UserRole, settings
from dental_mcp.core.context import RequestContext, decode_and_validate_jwt, set_current_context

logger = logging.getLogger("dental_mcp.app.middleware")


async def sync_mcp_request_context_middleware(ctx: Any, call_next: Any) -> Any:
    """Propagate verified Starlette RequestContext into the MCP execution task."""
    req = getattr(ctx, "request", None)
    auth_ctx = getattr(getattr(req, "state", None), "auth_context", None) if req is not None else None
    if auth_ctx is not None:
        set_current_context(auth_ctx)
    try:
        return await call_next(ctx)
    finally:
        if auth_ctx is not None:
            set_current_context(None)


class JWTAuthMiddleware(BaseHTTPMiddleware):
    """Inspects incoming requests, extracts and verifies JWT, and sets RequestContext."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path in ["/health", "/", "/info"]:
            return await call_next(request)

        auth_header = request.headers.get("Authorization")
        x_clinic_id = request.headers.get("X-Clinic-ID")

        if not auth_header or not auth_header.strip():
            if settings.environment == "development" and settings.default_clinic_id:
                logger.debug("Development mode: using default dev context for unauthenticated request")
                dev_ctx = RequestContext(
                    clinic_id=x_clinic_id or settings.default_clinic_id,
                    user_id=settings.default_user_id,
                    role=UserRole.ADMIN,
                    raw_token=None,
                )
                set_current_context(dev_ctx)
                request.state.auth_context = dev_ctx
                try:
                    return await call_next(request)
                finally:
                    set_current_context(None)

            return JSONResponse(
                status_code=401,
                content={
                    "error": "UNAUTHORIZED",
                    "detail": "Missing Authorization header with Bearer JWT token.",
                    "required_header": "Authorization: Bearer <token>",
                },
            )

        try:
            token = auth_header.strip()
            if token.lower().startswith("bearer "):
                token = token[7:].strip()

            context = decode_and_validate_jwt(token)

            if x_clinic_id and x_clinic_id != context.clinic_id:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": "TENANT_MISMATCH",
                        "detail": (
                            f"Header X-Clinic-ID '{x_clinic_id}' does not match "
                            f"JWT clinic_id '{context.clinic_id}'."
                        ),
                    },
                )

            set_current_context(context)
            request.state.auth_context = context

        except ValueError as e:
            logger.warning("JWT validation failed: %s", str(e))
            return JSONResponse(
                status_code=401,
                content={"error": "INVALID_TOKEN", "detail": str(e)},
            )

        try:
            return await call_next(request)
        finally:
            set_current_context(None)


def build_cors_middleware() -> Middleware:
    """Create configured CORSMiddleware for browser and MCP clients."""
    allow_origins = settings.cors_allowed_origins or ["*"]
    return Middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=("*" not in allow_origins),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "X-Clinic-ID",
            "Content-Type",
            "Accept",
            "Mcp-Session-Id",
        ],
        expose_headers=["Mcp-Session-Id"],
    )
