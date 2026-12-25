"""Dental Clinic Operations MCP Server.

Organized into four clean layers:
- app/: Starlette ASGI server, middleware, and /mcp Streamable HTTP mount
- core/: .env settings, JWT decoding, RequestContext, and RBAC rules
- mcp_surface/: 17 tools, 3 URI resources, 2 prompts, and Pydantic schemas
- data/: Clinical gateway, HTTP client, shared PostgreSQL DB layer, and mock store
"""

__version__ = "0.1.0"
