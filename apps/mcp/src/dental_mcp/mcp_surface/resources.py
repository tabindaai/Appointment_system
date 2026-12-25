"""Read-Only MCP Resources for Dental Clinic Operations.

Exposes low-latency clinical context via standard URI patterns:
- clinic://{clinic_id}/config/shifts
- clinic://{clinic_id}/treatments/catalog
- clinic://{clinic_id}/board/live
"""

import json
import logging
from typing import Any

from dental_mcp.core.context import get_current_context
from dental_mcp.data.endpoints import BackendError
from dental_mcp.data.gateway import backend_client

logger = logging.getLogger("dental_mcp.mcp_surface.resources")


def register_resources(mcp: Any) -> None:
    """Register all read-only clinical resources with FastMCP/MCPServer."""

    @mcp.resource("clinic://{clinic_id}/config/shifts")
    async def get_shifts_config_resource(clinic_id: str) -> str:
        """Fetch current continuous or split shift windows, active dentists, chairs, and buffers."""
        try:
            auth_ctx = get_current_context()
            data = await backend_client.get_clinic_shifts_config(clinic_id=clinic_id, context=auth_ctx)
            return json.dumps(data, indent=2)
        except BackendError as e:
            return json.dumps(
                {"error": "Failed to retrieve shift config", "clinic_id": clinic_id, "detail": str(e)}
            )

    @mcp.resource("clinic://{clinic_id}/treatments/catalog")
    async def get_treatments_catalog_resource(clinic_id: str) -> str:
        """Fetch clinic procedure list with default durations and multi-visit session rules."""
        try:
            auth_ctx = get_current_context()
            data = await backend_client.get_clinic_treatments_catalog_resource(
                clinic_id=clinic_id, context=auth_ctx
            )
            return json.dumps(data, indent=2)
        except BackendError as e:
            return json.dumps(
                {
                    "error": "Failed to retrieve treatment catalog",
                    "clinic_id": clinic_id,
                    "detail": str(e),
                }
            )

    @mcp.resource("clinic://{clinic_id}/board/live")
    async def get_board_live_resource(clinic_id: str) -> str:
        """Fetch real-time snapshot of today's waiting queue, active chairs, and capacity."""
        try:
            auth_ctx = get_current_context()
            data = await backend_client.get_clinic_board_live_resource(
                clinic_id=clinic_id, context=auth_ctx
            )
            return json.dumps(data, indent=2)
        except BackendError as e:
            return json.dumps(
                {
                    "error": "Failed to retrieve live board snapshot",
                    "clinic_id": clinic_id,
                    "detail": str(e),
                }
            )
