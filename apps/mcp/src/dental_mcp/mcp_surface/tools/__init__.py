"""Dental Clinic MCP Tools Registry."""

from dental_mcp.mcp_surface.tools.analytics import register_analytics_tools
from dental_mcp.mcp_surface.tools.booking import register_booking_tools
from dental_mcp.mcp_surface.tools.live_ops import register_live_ops_tools
from dental_mcp.mcp_surface.tools.recovery import register_recovery_tools

__all__ = [
    "register_analytics_tools",
    "register_booking_tools",
    "register_live_ops_tools",
    "register_recovery_tools",
]
