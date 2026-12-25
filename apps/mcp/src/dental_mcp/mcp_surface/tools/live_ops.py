"""Group B Tools: Live Clinic Floor & Chairside Operations."""

import logging
from typing import Any, Dict, Literal, Optional

from dental_mcp.core.context import get_current_context, verify_tool_access
from dental_mcp.core.helpers import evaluate_late_arrival_policy, parse_iso_utc
from dental_mcp.data.endpoints import BackendConnectionError, BackendError, BackendTimeoutError
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.schemas import (
    AddWalkInPatientInput,
    AddWalkInPatientOutput,
    AppointmentStatus,
    ExtendActiveTreatmentInput,
    ExtendActiveTreatmentOutput,
    GetLiveClinicBoardInput,
    GetLiveClinicBoardOutput,
    ReportPatientRunningLateInput,
    ReportPatientRunningLateOutput,
    UpdateAppointmentStatusInput,
    UpdateAppointmentStatusOutput,
    WalkInUrgency,
    format_tool_error,
)

logger = logging.getLogger("dental_mcp.mcp_surface.tools.live_ops")


async def get_live_clinic_board(
    shift_id: Optional[str] = None,
    dentist_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return real-time shift capacity bar, chair timers, and waiting queue."""
    tool_name = "get_live_clinic_board"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = GetLiveClinicBoardInput(shift_id=shift_id, dentist_id=dentist_id)
        res = await backend_client.get_live_clinic_board(
            shift_id=validated.shift_id,
            dentist_id=validated.dentist_id,
            context=auth_ctx,
        )
        return GetLiveClinicBoardOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Patient agents cannot view the clinic floor board."]
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Check shift_id or dentist_id parameters."]
        )
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry board refresh shortly."])
    except BackendConnectionError as e:
        return format_tool_error(
            "BACKEND_UNAVAILABLE", str(e), ["Ensure backend API service is running."]
        )
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check clinic live queue service."])


async def add_walk_in_patient(
    patient_id: str,
    treatment_type_id: str,
    urgency: Literal["ROUTINE", "PRIORITY"] = "ROUTINE",
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """Place a walk-in patient into reserved walk-in buffer capacity or next open gap."""
    tool_name = "add_walk_in_patient"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = AddWalkInPatientInput(
            patient_id=patient_id,
            treatment_type_id=treatment_type_id,
            urgency=WalkInUrgency(urgency),
            notes=notes,
        )
        res = await backend_client.add_walk_in_patient(
            patient_id=validated.patient_id,
            treatment_type_id=validated.treatment_type_id,
            urgency=validated.urgency.value,
            notes=validated.notes,
            context=auth_ctx,
        )
        return AddWalkInPatientOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Walk-in intake requires RECEPTION or ADMIN role."]
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Verify patient ID and procedure ID."]
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Capacity engine timed out. Please retry."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check shift buffer allocations."])


async def update_appointment_status(
    appointment_id: str,
    new_status: Literal["ARRIVED", "WAITING", "IN_TREATMENT", "COMPLETED", "NO_SHOW"],
    actual_timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """Transition patient workflow state, update chair occupancy, and push live state changes."""
    tool_name = "update_appointment_status"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = UpdateAppointmentStatusInput(
            appointment_id=appointment_id,
            new_status=AppointmentStatus(new_status),
            actual_timestamp=actual_timestamp,
        )
        res = await backend_client.update_appointment_status(
            appointment_id=validated.appointment_id,
            new_status=validated.new_status.value,
            actual_timestamp=validated.actual_timestamp,
            context=auth_ctx,
        )
        enriched = dict(res)
        if validated.new_status in (AppointmentStatus.ARRIVED, AppointmentStatus.NO_SHOW):
            policies = await backend_client.get_clinic_policies(auth_ctx)
            grace_minutes = policies["late_arrival_grace_minutes"]
            enriched.setdefault("grace_period_minutes", grace_minutes)
            if enriched.get("within_grace_period") is None:
                appt_state = await backend_client.get_appointment_policy_state(
                    validated.appointment_id, context=auth_ctx
                )
                start_dt = parse_iso_utc(appt_state.get("scheduled_start") if appt_state else None)
                event_dt = parse_iso_utc(enriched.get("recorded_timestamp"))
                if start_dt is not None and event_dt is not None:
                    delay_mins = max(0, int((event_dt - start_dt).total_seconds() // 60))
                    late_eval = evaluate_late_arrival_policy(delay_mins, grace_minutes)
                    enriched["within_grace_period"] = late_eval["within_grace_period"]
                    if late_eval["policy_warning"]:
                        enriched.setdefault("policy_warning", late_eval["policy_warning"])
        return UpdateAppointmentStatusOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Status transitions require staff role."]
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR",
            str(e),
            ["Valid statuses: ARRIVED, WAITING, IN_TREATMENT, COMPLETED, NO_SHOW."],
        )
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry updating status shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check appointment ID."])


async def report_patient_running_late(
    appointment_id: str,
    expected_delay_minutes: int,
) -> Dict[str, Any]:
    """Log patient-reported lateness and surface 'Swap with Arrived Patient' recommendation."""
    tool_name = "report_patient_running_late"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = ReportPatientRunningLateInput(
            appointment_id=appointment_id,
            expected_delay_minutes=expected_delay_minutes,
        )
        res = await backend_client.report_patient_running_late(
            appointment_id=validated.appointment_id,
            expected_delay_minutes=validated.expected_delay_minutes,
            context=auth_ctx,
        )
        policies = await backend_client.get_clinic_policies(auth_ctx)
        late_eval = evaluate_late_arrival_policy(
            validated.expected_delay_minutes, policies["late_arrival_grace_minutes"]
        )
        enriched = dict(res)
        enriched.setdefault("grace_period_minutes", late_eval["grace_period_minutes"])
        enriched.setdefault("within_grace_period", late_eval["within_grace_period"])
        if late_eval["policy_warning"]:
            enriched.setdefault("policy_warning", late_eval["policy_warning"])
        return ReportPatientRunningLateOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error("PERMISSION_DENIED", str(e), ["Check JWT permissions."])
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Delay minutes must be between 1 and 180."]
        )
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry reporting delay shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check appointment ID."])


async def extend_active_treatment(
    appointment_id: str,
    extra_minutes: int,
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Implements chairside '+10 Minutes / Report Delay' button."""
    tool_name = "extend_active_treatment"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = ExtendActiveTreatmentInput(
            appointment_id=appointment_id,
            extra_minutes=extra_minutes,
            reason=reason,
        )
        res = await backend_client.extend_active_treatment(
            appointment_id=validated.appointment_id,
            extra_minutes=validated.extra_minutes,
            reason=validated.reason,
            context=auth_ctx,
        )
        return ExtendActiveTreatmentOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED",
            str(e),
            ["Only DENTIST, RECEPTION, or ADMIN can extend active treatments."],
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Extra minutes must be between 5 and 60 minutes."]
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Solver timed out. Please retry extension."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check active appointment state."])


def register_live_ops_tools(mcp: Any) -> None:
    """Register all Group B Live Ops tools with the FastMCP/MCPServer instance."""
    mcp.tool()(get_live_clinic_board)
    mcp.tool()(add_walk_in_patient)
    mcp.tool()(update_appointment_status)
    mcp.tool()(report_patient_running_late)
    mcp.tool()(extend_active_treatment)
