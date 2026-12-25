"""Core configuration, authentication context, and RBAC helpers."""

from dental_mcp.core.config import ACTION_PERMISSIONS, TOOL_PERMISSIONS, Settings, UserRole, settings
from dental_mcp.core.context import (
    RequestContext,
    decode_and_validate_jwt,
    generate_test_jwt,
    get_current_context,
    set_current_context,
    verify_tool_access,
)

__all__ = [
    "ACTION_PERMISSIONS",
    "RequestContext",
    "Settings",
    "TOOL_PERMISSIONS",
    "UserRole",
    "decode_and_validate_jwt",
    "generate_test_jwt",
    "get_current_context",
    "set_current_context",
    "settings",
    "verify_tool_access",
]
