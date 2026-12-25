"""Group C Tools: Emergency Triage & Human-in-the-Loop Schedule Recovery."""

import logging
from typing import Any, Dict, Literal, Optional

from dental_mcp.core.context import get_current_context, verify_tool_access
from dental_mcp.data.endpoints import BackendConnectionError, BackendError, BackendTimeoutError
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.schemas import (
    ApproveRecoveryProposalInput,
    ApproveRecoveryProposalOutput,
    GetPendingRecoveryProposalsInput,
    GetPendingRecoveryProposalsOutput,
    InsertEmergencyVisitInput,
    InsertEmergencyVisitOutput,
    SimulateEmergencyTriageInput,
    SimulateEmergencyTriageOutput,
    format_tool_error,
)

logger = logging.getLogger("dental_mcp.mcp_surface.tools.recovery")


async def simulate_emergency_triage(
    patient_id: str,
    clinical_note: str,
    est_duration_min: Literal[15, 20, 30] = 20,
) -> Dict[str, Any]:
    """Run a non-mutating simulation showing earliest chair insertion time and impact."""
    tool_name = "simulate_emergency_triage"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = SimulateEmergencyTriageInput(
            patient_id=patient_id,
            clinical_note=clinical_note,
            est_duration_min=est_duration_min,
        )
        res = await backend_client.simulate_emergency_triage(
            patient_id=validated.patient_id,
            clinical_note=validated.clinical_note,
            est_duration_min=validated.est_duration_min,
            context=auth_ctx,
        )
        return SimulateEmergencyTriageOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Patient agents cannot run emergency triage."]
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["est_duration_min must be 15, 20, or 30 minutes."]
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Simulation solver timed out. Please retry."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend API is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check emergency buffer config."])


async def insert_emergency_visit(
    patient_id: str,
    clinical_note: str,
    est_duration_min: int,
    confirmed_by_staff: bool = True,
) -> Dict[str, Any]:
    """Commit an emergency visit and generate a PENDING ScheduleProposal."""
    tool_name = "insert_emergency_visit"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())

        if not confirmed_by_staff:
            return format_tool_error(
                "STAFF_CONFIRMATION_REQUIRED",
                "Emergency insertion into active schedule requires explicit staff confirmation.",
                [
                    "Set confirmed_by_staff=True after verbal or UI confirmation from reception/dentist."
                ],
            )

        validated = InsertEmergencyVisitInput(
            patient_id=patient_id,
            clinical_note=clinical_note,
            est_duration_min=est_duration_min,
            confirmed_by_staff=confirmed_by_staff,
        )
        res = await backend_client.insert_emergency_visit(
            patient_id=validated.patient_id,
            clinical_note=validated.clinical_note,
            est_duration_min=validated.est_duration_min,
            confirmed_by_staff=validated.confirmed_by_staff,
            context=auth_ctx,
        )
        return InsertEmergencyVisitOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Emergency insertion requires staff role."]
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Duration must be between 10 and 60 minutes."]
        )
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry insertion shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check shift availability."])


async def get_pending_recovery_proposals(
    shift_id: Optional[str] = None,
) -> Dict[str, Any]:
    """List active ScheduleProposals with ranked recovery options."""
    tool_name = "get_pending_recovery_proposals"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = GetPendingRecoveryProposalsInput(shift_id=shift_id)
        res = await backend_client.get_pending_recovery_proposals(
            shift_id=validated.shift_id,
            context=auth_ctx,
        )
        return GetPendingRecoveryProposalsOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED", str(e), ["Patient agents cannot view recovery proposals."]
        )
    except ValueError as e:
        return format_tool_error("VALIDATION_ERROR", str(e), ["Check shift_id format."])
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry fetching proposals."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check recovery proposal store."])


async def approve_recovery_proposal(
    proposal_id: str,
    selected_option_id: str,
    send_notifications: bool = True,
) -> Dict[str, Any]:
    """Approve a ScheduleProposal to atomically update affected appointments."""
    tool_name = "approve_recovery_proposal"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = ApproveRecoveryProposalInput(
            proposal_id=proposal_id,
            selected_option_id=selected_option_id,
            send_notifications=send_notifications,
        )
        res = await backend_client.approve_recovery_proposal(
            proposal_id=validated.proposal_id,
            selected_option_id=validated.selected_option_id,
            send_notifications=validated.send_notifications,
            context=auth_ctx,
        )
        return ApproveRecoveryProposalOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED",
            str(e),
            ["Escalate proposal to Front-Desk Reception or Clinic Admin for human sign-off."],
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Check proposal ID and option ID."]
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Transaction timed out. Verify proposal status before retrying."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Check proposal lock or expiration."])


def register_recovery_tools(mcp: Any) -> None:
    """Register all Group C Emergency & Recovery tools with the FastMCP/MCPServer instance."""
    mcp.tool()(simulate_emergency_triage)
    mcp.tool()(insert_emergency_visit)
    mcp.tool()(get_pending_recovery_proposals)
    mcp.tool()(approve_recovery_proposal)
