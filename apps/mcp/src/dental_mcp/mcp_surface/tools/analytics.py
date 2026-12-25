"""Group D Tools: Multi-Visit Treatment Journeys, Patient Messaging & Operations Analytics."""

import logging
from typing import Any, Dict, Literal

from dental_mcp.core.context import get_current_context, verify_tool_access
from dental_mcp.data.endpoints import BackendConnectionError, BackendError, BackendTimeoutError
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.schemas import (
    GetDailyOperationsSummaryInput,
    GetDailyOperationsSummaryOutput,
    GetPatientTreatmentJourneysInput,
    GetPatientTreatmentJourneysOutput,
    NoticeTemplateType,
    SendApprovedPatientNoticeInput,
    SendApprovedPatientNoticeOutput,
    format_tool_error,
)

logger = logging.getLogger("dental_mcp.mcp_surface.tools.analytics")


async def get_patient_treatment_journeys(
    patient_id: str,
) -> Dict[str, Any]:
    """Retrieve multi-sitting treatment progress and recommended follow-up window."""
    tool_name = "get_patient_treatment_journeys"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = GetPatientTreatmentJourneysInput(patient_id=patient_id)
        res = await backend_client.get_patient_treatment_journeys(
            patient_id=validated.patient_id,
            context=auth_ctx,
        )
        return GetPatientTreatmentJourneysOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error("PERMISSION_DENIED", str(e), ["Check JWT permissions."])
    except ValueError as e:
        return format_tool_error("VALIDATION_ERROR", str(e), ["Check patient ID."])
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry fetching journeys shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend API is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check patient journey database."])


async def send_approved_patient_notice(
    appointment_id: str,
    template_type: Literal["REMINDER", "DELAY_NOTICE", "SLOT_OFFER"],
    idempotency_key: str,
) -> Dict[str, Any]:
    """Enqueue a deduplicated WhatsApp Business notice using pre-approved utility templates."""
    tool_name = "send_approved_patient_notice"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = SendApprovedPatientNoticeInput(
            appointment_id=appointment_id,
            template_type=NoticeTemplateType(template_type),
            idempotency_key=idempotency_key,
        )
        res = await backend_client.send_approved_patient_notice(
            appointment_id=validated.appointment_id,
            template_type=validated.template_type.value,
            idempotency_key=validated.idempotency_key,
            context=auth_ctx,
        )
        return SendApprovedPatientNoticeOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Only RECEPTION or ADMIN can dispatch patient notices."]
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Templates allowed: REMINDER, DELAY_NOTICE, SLOT_OFFER."]
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Retry notification with the same idempotency_key."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend API is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check messaging outbox service."])


async def get_daily_operations_summary(
    date: str,
) -> Dict[str, Any]:
    """Aggregate shift KPIs: wait time, on-time start %, chair utilization %, and overtime."""
    tool_name = "get_daily_operations_summary"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = GetDailyOperationsSummaryInput(date=date)
        res = await backend_client.get_daily_operations_summary(
            date=validated.date,
            context=auth_ctx,
        )
        return GetDailyOperationsSummaryOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED",
            str(e),
            ["Operational summaries are restricted to DENTIST and ADMIN roles."],
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR",
            str(e),
            ["Convert the requested date internally before retrying."],
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Analytics aggregation timed out. Please retry."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check analytics warehouse service."])


def register_analytics_tools(mcp: Any) -> None:
    """Register all Group D tools with the FastMCP/MCPServer instance."""
    mcp.tool()(get_patient_treatment_journeys)
    mcp.tool()(send_approved_patient_notice)
    mcp.tool()(get_daily_operations_summary)
