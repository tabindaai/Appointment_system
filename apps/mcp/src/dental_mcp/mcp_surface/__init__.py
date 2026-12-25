"""MCP protocol surface: tools, read-only resources, prompt templates, and schemas."""

from dental_mcp.mcp_surface.prompts import register_prompts
from dental_mcp.mcp_surface.resources import register_resources
from dental_mcp.mcp_surface.tools import (
    register_analytics_tools,
    register_booking_tools,
    register_live_ops_tools,
    register_recovery_tools,
)

__all__ = [
    "register_analytics_tools",
    "register_booking_tools",
    "register_live_ops_tools",
    "register_prompts",
    "register_recovery_tools",
    "register_resources",
]
