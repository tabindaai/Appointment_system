"""Dental Clinic Operations FastMCP Server Entrypoint.

Configures the official MCP server, mounts Streamable HTTP transport at /mcp,
registers all clinical tools (Group A-D), 3 resources, and 2 prompts, and attaches
authentication and tenant isolation middleware.
"""

from contextlib import asynccontextmanager
import html
import inspect
import logging
from typing import Any, AsyncIterator, Dict, List

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
import uvicorn

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:
    from mcp.server.fastmcp import FastMCP  # type: ignore

    TransportSecuritySettings = None  # type: ignore

from dental_mcp.app.middleware import (
    JWTAuthMiddleware,
    build_cors_middleware,
    sync_mcp_request_context_middleware,
)
from dental_mcp.core.config import TOOL_PERMISSIONS, UserRole, settings
from dental_mcp.core.context import get_current_context
from dental_mcp.data.db.client import db_client
from dental_mcp.mcp_surface import (
    register_analytics_tools,
    register_booking_tools,
    register_live_ops_tools,
    register_prompts,
    register_recovery_tools,
    register_resources,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("dental_mcp.app.server")


mcp = FastMCP(
    name="Dental Clinic Operations MCP Server",
    instructions=(
        "Deterministic, schema-validated MCP tools for Dental Clinic Operations. "
        "Connects AI voice/chat agents and copilots safely to the clinic core backend."
    ),
)

register_booking_tools(mcp)
register_live_ops_tools(mcp)
register_recovery_tools(mcp)
register_analytics_tools(mcp)
register_resources(mcp)
register_prompts(mcp)

if hasattr(mcp, "middleware"):
    mcp.middleware.append(sync_mcp_request_context_middleware)


def get_permitted_tools_for_role(role: UserRole) -> List[str]:
    """Return the list of tool names permitted for the given caller role."""
    return [
        tool_name
        for tool_name, allowed_roles in TOOL_PERMISSIONS.items()
        if role in allowed_roles
    ]


async def health_check(request: Request) -> JSONResponse:
    """Readiness and liveness probe for the MCP server."""
    return JSONResponse(
        {
            "status": "healthy",
            "service": "dental-clinic-mcp",
            "environment": settings.environment,
            "backend_url": settings.clinic_backend_base_url,
            "database_enabled": db_client.is_enabled(),
            "tools_count": len(TOOL_PERMISSIONS),
            "endpoint": settings.mcp_endpoint_path,
        }
    )


async def server_info(request: Request) -> JSONResponse:
    """Return tool catalog and role permissions overview."""
    auth_ctx = get_current_context()
    role = auth_ctx.role if auth_ctx else None

    catalog = {
        tool_name: {
            "allowed_roles": [r.value for r in allowed_roles],
            "accessible_to_current_caller": (role in allowed_roles) if role else False,
        }
        for tool_name, allowed_roles in TOOL_PERMISSIONS.items()
    }

    return JSONResponse(
        {
            "server": "Dental Clinic Operations MCP Server",
            "transport": "Streamable HTTP (/mcp)",
            "current_role": role.value if role else "UNAUTHENTICATED",
            "tools": catalog,
        }
    )


async def root_dashboard(request: Request) -> HTMLResponse:
    """Friendly visual landing page for browser visits."""
    backend_label = html.escape(settings.clinic_backend_base_url)
    page = f"""<!DOCTYPE html>
<html>
<head>
    <title>Dental Clinic Operations MCP Server</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f172a; color: #f8fafc; padding: 40px; }}
        .card {{ background: #1e293b; border-radius: 12px; padding: 24px; max-width: 700px; margin: 0 auto; box-shadow: 0 4px 20px rgba(0,0,0,0.5); }}
        h1 {{ color: #38bdf8; margin-top: 0; }}
        .badge {{ background: #10b981; color: white; padding: 4px 10px; border-radius: 20px; font-size: 14px; font-weight: bold; }}
        ul {{ line-height: 1.8; }}
        a {{ color: #38bdf8; text-decoration: none; }}
        a:hover {{ text-decoration: underline; }}
        code {{ background: #334155; padding: 3px 6px; border-radius: 4px; font-family: monospace; }}
    </style>
</head>
<body>
    <div class="card">
        <h1>Dental Clinic Operations MCP Server</h1>
        <p><span class="badge">STATUS: ONLINE</span> Server is running on port {settings.mcp_server_port}</p>
        <p>This server provides the {len(TOOL_PERMISSIONS)} Model Context Protocol (MCP) tools for Dental Operations, AI Voice Agents, and Clinical Scheduling.</p>
        <hr style="border-color: #334155; margin: 20px 0;">
        <h3>Available Endpoints:</h3>
        <ul>
            <li><strong>Dashboard / Health:</strong> <a href="/health">/health</a> (JSON readiness probe)</li>
            <li><strong>Server Info &amp; Tools:</strong> <a href="/info">/info</a> (Active tools catalog &amp; RBAC matrix)</li>
            <li><strong>MCP Agent Endpoint:</strong> <code>{html.escape(settings.mcp_endpoint_path)}</code> (Streamable HTTP transport for AI agents)</li>
        </ul>
        <hr style="border-color: #334155; margin: 20px 0;">
        <p style="color: #94a3b8; font-size: 13px;">Connected Backend: {backend_label} | MCP SDK: FastMCP v2</p>
    </div>
</body>
</html>"""
    return HTMLResponse(page)


def _build_mcp_subapp() -> Starlette:
    """Create the FastMCP Streamable HTTP sub-app configured for reverse proxies and ngrok."""
    kwargs: Dict[str, Any] = {}
    sig = inspect.signature(mcp.streamable_http_app)
    if "streamable_http_path" in sig.parameters:
        kwargs["streamable_http_path"] = settings.mcp_endpoint_path
    if "host" in sig.parameters:
        kwargs["host"] = settings.mcp_server_host
    if "transport_security" in sig.parameters and TransportSecuritySettings is not None:
        if settings.mcp_allowed_hosts:
            kwargs["transport_security"] = TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=settings.mcp_allowed_hosts,
            )
        else:
            kwargs["transport_security"] = TransportSecuritySettings(
                enable_dns_rebinding_protection=False,
            )
    return mcp.streamable_http_app(**kwargs)


def create_app() -> Starlette:
    """Create and configure the Starlette application hosting the MCP server."""
    mcp_subapp = _build_mcp_subapp()

    @asynccontextmanager
    async def _app_lifespan(_app: Starlette) -> AsyncIterator[None]:
        db_client.init()
        try:
            async with mcp_subapp.router.lifespan_context(mcp_subapp):
                yield
        finally:
            await db_client.close()

    routes = [
        Route("/", root_dashboard, methods=["GET"]),
        Route("/health", health_check, methods=["GET"]),
        Route("/info", server_info, methods=["GET"]),
        Mount("/", app=mcp_subapp),
    ]

    middleware = [
        build_cors_middleware(),
        Middleware(JWTAuthMiddleware),
    ]

    return Starlette(
        debug=(settings.environment == "development"),
        routes=routes,
        middleware=middleware,
        lifespan=_app_lifespan,
    )


app = create_app()


def main() -> None:
    """CLI runner for local development or container execution."""
    logger.info(
        "Starting Dental MCP Server on http://%s:%d%s",
        settings.mcp_server_host,
        settings.mcp_server_port,
        settings.mcp_endpoint_path,
    )
    uvicorn.run(
        "dental_mcp.app.server:app",
        host=settings.mcp_server_host,
        port=settings.mcp_server_port,
        reload=(settings.environment == "development"),
        log_level="info",
    )


if __name__ == "__main__":
    main()
