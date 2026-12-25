"""FastMCP + Starlette ASGI application layer."""

from dental_mcp.app.middleware import JWTAuthMiddleware, sync_mcp_request_context_middleware
from dental_mcp.app.server import app, create_app, get_permitted_tools_for_role, main, mcp

__all__ = [
    "JWTAuthMiddleware",
    "app",
    "create_app",
    "get_permitted_tools_for_role",
    "main",
    "mcp",
    "sync_mcp_request_context_middleware",
]
