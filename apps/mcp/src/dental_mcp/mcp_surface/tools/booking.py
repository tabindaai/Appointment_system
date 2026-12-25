"""Group A Tools: Clinic Info, Patient Lookup, Treatment Catalog, Capacity & Booking."""

import logging
from typing import Any, Dict, Literal, Optional

from dental_mcp.core.config import UserRole
from dental_mcp.core.context import RequestContext, get_current_context, verify_tool_access
from dental_mcp.core.helpers import (
    detect_name_mismatch,
    evaluate_cancel_or_reschedule_policy,
    evaluate_no_show_policy,
    format_booking_policy_summary,
    format_local_datetime,
    generate_idempotency_key,
    short_booking_ref,
)
from dental_mcp.data.endpoints import (
    BackendConflictError,
    BackendConnectionError,
    BackendError,
    BackendTimeoutError,
)
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.schemas import (
    AppointmentAction,
    BookAppointmentInput,
    BookAppointmentOutput,
    CancelOrRescheduleInput,
    CancelOrRescheduleOutput,
    CheckFeasibleSlotsInput,
    CheckFeasibleSlotsOutput,
    CreateBookingRequestInput,
    CreateBookingRequestOutput,
    GetClinicInfoOutput,
    GetTreatmentCatalogInput,
    GetTreatmentCatalogOutput,
    LookupOrRegisterPatientInput,
    LookupOrRegisterPatientOutput,
    ShiftPreference,
    format_tool_error,
)

logger = logging.getLogger("dental_mcp.mcp_surface.tools.booking")


def _enrich_slot(slot: Dict[str, Any], tz_name: str) -> Dict[str, Any]:
    """Attach clinic-local human-readable timestamps to a slot payload."""
    enriched = dict(slot)
    start_local = enriched.get("start_time_local") or format_local_datetime(
        enriched.get("start_time"), tz_name, include_date=True
    )
    end_local = enriched.get("end_time_local") or format_local_datetime(
        enriched.get("end_time"), tz_name, include_date=False
    )
    if start_local:
        enriched["start_time_local"] = start_local
    if end_local:
        enriched["end_time_local"] = end_local
    if not enriched.get("display_label") and start_local:
        if end_local and "," in start_local:
            time_only, date_part = start_local.split(",", 1)
            enriched["display_label"] = f"{time_only.strip()} - {end_local} ({date_part.strip()})"
        else:
            enriched["display_label"] = start_local
    enriched.setdefault("timezone", tz_name)
    return enriched


async def _clinic_timezone(auth_ctx: RequestContext) -> str:
    return await backend_client.get_clinic_timezone_name(auth_ctx)


async def get_clinic_info() -> Dict[str, Any]:
    """Return clinic name, local timezone, address, phone, shift timings, and active dentists."""
    tool_name = "get_clinic_info"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        res = await backend_client.get_clinic_info(context=auth_ctx)
        return GetClinicInfoOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error("PERMISSION_DENIED", str(e), ["Check JWT role permissions."])
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry fetching clinic details shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend API service is running."])
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Verify clinic configuration."])


async def lookup_or_register_patient(
    phone: str,
    full_name: Optional[str] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """Find an existing patient by phone within clinic_id or create a lightweight profile."""
    tool_name = "lookup_or_register_patient"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = LookupOrRegisterPatientInput(phone=phone, full_name=full_name, notes=notes)

        if (
            auth_ctx.role == UserRole.PATIENT_AGENT
            and auth_ctx.patient_phone
            and auth_ctx.patient_phone != validated.phone
        ):
            return format_tool_error(
                "CROSS_TENANT_PATIENT_ACCESS_BLOCKED",
                f"Patient caller is restricted to their own verified phone {auth_ctx.patient_phone}.",
                ["Verify caller identity or escalate to front-desk reception staff."],
            )

        res = await backend_client.lookup_or_register_patient(
            phone=validated.phone,
            full_name=validated.full_name,
            notes=validated.notes,
            context=auth_ctx,
        )

        enriched = dict(res)
        tz_name = await _clinic_timezone(auth_ctx)
        enriched["upcoming_appointments"] = [
            {
                **appt,
                "scheduled_start_local": appt.get("scheduled_start_local")
                or format_local_datetime(appt.get("scheduled_start"), tz_name, include_date=True),
            }
            for appt in enriched.get("upcoming_appointments", [])
        ]

        stored_name = enriched.get("full_name")
        if (
            not enriched.get("is_new_registration", False)
            and validated.full_name
            and detect_name_mismatch(validated.full_name, stored_name)
        ):
            enriched["name_mismatch"] = True
            enriched["claimed_name"] = validated.full_name.strip()
            enriched["verification_warning"] = (
                f"This phone number is already registered under '{stored_name}', "
                f"while the caller gave the name '{validated.full_name.strip()}'. "
                "Please confirm who the appointment is for before proceeding."
            )

        policies = await backend_client.get_clinic_policies(auth_ctx)
        raw_no_shows = enriched.get("no_show_count")
        if raw_no_shows is None and not enriched.get("is_new_registration", False) and enriched.get("patient_id"):
            raw_no_shows = await backend_client.count_patient_recent_no_shows(
                enriched["patient_id"],
                lookback_days=policies["no_show_lookback_days"],
                context=auth_ctx,
            )
        no_show_eval = evaluate_no_show_policy(
            int(raw_no_shows or 0),
            policies["no_show_warning_threshold"],
        )
        enriched.setdefault("no_show_count", no_show_eval["no_show_count"])
        enriched.setdefault("high_no_show_risk", no_show_eval["high_no_show_risk"])
        if no_show_eval["policy_warning"]:
            enriched.setdefault("policy_warning", no_show_eval["policy_warning"])

        return LookupOrRegisterPatientOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error("PERMISSION_DENIED", str(e), ["Check JWT role permissions."])
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR",
            str(e),
            [
                "Ask the caller naturally for their mobile number including country code (like +91 for India). "
                "Do not mention technical terms like E.164."
            ],
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Retry shortly; backend capacity engine is busy."]
        )
    except BackendConnectionError as e:
        return format_tool_error(
            "BACKEND_UNAVAILABLE", str(e), ["Check that FastAPI backend is running."]
        )
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Contact clinic tech support."])


async def get_treatment_catalog(
    category: Optional[str] = None,
) -> Dict[str, Any]:
    """Return configured dental procedures, expected durations in minutes, and multi-session counts."""
    tool_name = "get_treatment_catalog"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = GetTreatmentCatalogInput(category=category)
        res = await backend_client.get_treatment_catalog(
            category=validated.category,
            context=auth_ctx,
        )
        return GetTreatmentCatalogOutput.model_validate(res).model_dump()

    except PermissionError as e:
        return format_tool_error("PERMISSION_DENIED", str(e), ["Check JWT role permissions."])
    except ValueError as e:
        return format_tool_error("VALIDATION_ERROR", str(e), ["Verify requested category."])
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry request shortly."])
    except BackendConnectionError as e:
        return format_tool_error(
            "BACKEND_UNAVAILABLE", str(e), ["Ensure backend API service is active."]
        )
    except BackendError as e:
        return format_tool_error("BACKEND_ERROR", e.message, ["Verify treatment database config."])


async def check_feasible_slots(
    date: str,
    treatment_type_id: str,
    dentist_id: Optional[str] = None,
    shift_preference: Literal["MORNING", "EVENING", "ANY"] = "ANY",
) -> Dict[str, Any]:
    """Query the Capacity Engine against continuous/split shift windows and chair availability."""
    tool_name = "check_feasible_slots"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = CheckFeasibleSlotsInput(
            date=date,
            treatment_type_id=treatment_type_id,
            dentist_id=dentist_id,
            shift_preference=ShiftPreference(shift_preference),
        )
        res = await backend_client.check_feasible_slots(
            date=validated.date,
            treatment_type_id=validated.treatment_type_id,
            dentist_id=validated.dentist_id,
            shift_preference=validated.shift_preference.value,
            context=auth_ctx,
        )
        tz_name = await _clinic_timezone(auth_ctx)
        enriched = dict(res)
        enriched.setdefault("timezone", tz_name)
        enriched["feasible_slots"] = [
            _enrich_slot(slot, tz_name) for slot in enriched.get("feasible_slots", [])
        ]
        return CheckFeasibleSlotsOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error("PERMISSION_DENIED", str(e), ["Check JWT role permissions."])
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR",
            str(e),
            ["Convert the caller's spoken date silently before retrying. Never say YYYY-MM-DD aloud."],
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Solver timed out. Try a more constrained query."]
        )
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend service is running."])
    except BackendError as e:
        return format_tool_error(
            "BACKEND_ERROR", e.message, ["Verify clinic shifts and chair config."]
        )


async def create_booking_request(
    patient_id: str,
    treatment_type_id: str,
    scheduled_start: str,
    dentist_id: Optional[str] = None,
    notes: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Submit a patient booking request into the clinic staff-approval queue (/api/v1/booking-requests)."""
    tool_name = "create_booking_request"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = CreateBookingRequestInput(
            patient_id=patient_id,
            treatment_type_id=treatment_type_id,
            scheduled_start=scheduled_start,
            dentist_id=dentist_id,
            notes=notes,
            idempotency_key=idempotency_key,
        )
        effective_idem_key = validated.idempotency_key or generate_idempotency_key(
            "mcp_req",
            auth_ctx.clinic_id,
            validated.patient_id,
            validated.treatment_type_id,
            validated.scheduled_start,
        )
        res = await backend_client.create_booking_request(
            patient_id=validated.patient_id,
            treatment_type_id=validated.treatment_type_id,
            scheduled_start=validated.scheduled_start,
            idempotency_key=effective_idem_key,
            dentist_id=validated.dentist_id,
            notes=validated.notes,
            context=auth_ctx,
        )
        tz_name = await _clinic_timezone(auth_ctx)
        enriched = dict(res)
        req_id = str(enriched.get("request_id") or enriched.get("id") or "")
        enriched["request_id"] = req_id
        enriched.setdefault("booking_ref", short_booking_ref(req_id))
        enriched.setdefault("timezone", tz_name)
        enriched.setdefault(
            "requested_start_local",
            format_local_datetime(enriched.get("requested_start"), tz_name, include_date=True),
        )
        if enriched.get("expires_at"):
            enriched.setdefault(
                "expires_at_local",
                format_local_datetime(enriched.get("expires_at"), tz_name, include_date=True),
            )
        policies = await backend_client.get_clinic_policies(auth_ctx)
        enriched.setdefault("policy_summary", format_booking_policy_summary(policies))
        return CreateBookingRequestOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED",
            str(e),
            ["Voice booking requests require a PATIENT_AGENT session token."],
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR",
            str(e),
            ["Pass the exact slot start timestamp returned by check_feasible_slots."],
        )
    except BackendConflictError as e:
        return format_tool_error(
            "BOOKING_SLOT_CONFLICT",
            e.message,
            ["Call check_feasible_slots to offer another available time."],
            hints=e.error_payload.get("feasible_alternatives"),
        )
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry submitting booking request shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend API service is running."])
    except BackendError as e:
        if e.status_code == 403:
            return format_tool_error(
                "PERMISSION_DENIED",
                e.message,
                [
                    "Use a patient-bound voice session token (/api/v1/voice/session-token), "
                    "or have reception/admin staff book directly."
                ],
            )
        if e.status_code == 429:
            return format_tool_error(
                "RATE_LIMIT_EXCEEDED",
                e.message,
                ["Patient already has pending booking requests awaiting staff confirmation."],
            )
        return format_tool_error("BACKEND_ERROR", e.message, ["Verify patient and treatment details."])


async def book_appointment(
    patient_id: str,
    treatment_type_id: str,
    scheduled_start: str,
    idempotency_key: Optional[str] = None,
    dentist_id: Optional[str] = None,
    chair_id: Optional[str] = None,
    journey_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically book an appointment slot under PostgreSQL GiST exclusion constraints."""
    tool_name = "book_appointment"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = BookAppointmentInput(
            patient_id=patient_id,
            treatment_type_id=treatment_type_id,
            scheduled_start=scheduled_start,
            dentist_id=dentist_id,
            chair_id=chair_id,
            journey_id=journey_id,
            idempotency_key=idempotency_key,
        )
        effective_idem_key = validated.idempotency_key or generate_idempotency_key(
            "mcp_book",
            auth_ctx.clinic_id,
            validated.patient_id,
            validated.treatment_type_id,
            validated.scheduled_start,
        )
        res = await backend_client.book_appointment(
            patient_id=validated.patient_id,
            treatment_type_id=validated.treatment_type_id,
            scheduled_start=validated.scheduled_start,
            idempotency_key=effective_idem_key,
            dentist_id=validated.dentist_id,
            chair_id=validated.chair_id,
            journey_id=validated.journey_id,
            context=auth_ctx,
        )
        tz_name = await _clinic_timezone(auth_ctx)
        enriched = dict(res)
        enriched.setdefault("booking_ref", short_booking_ref(enriched.get("appointment_id")))
        enriched.setdefault("timezone", tz_name)
        enriched.setdefault(
            "scheduled_start_local",
            format_local_datetime(enriched.get("scheduled_start"), tz_name, include_date=True),
        )
        enriched.setdefault(
            "scheduled_end_local",
            format_local_datetime(enriched.get("scheduled_end"), tz_name, include_date=False),
        )
        policies = await backend_client.get_clinic_policies(auth_ctx)
        enriched.setdefault("policy_summary", format_booking_policy_summary(policies))
        return BookAppointmentOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED",
            str(e),
            ["Only RECEPTION or ADMIN can directly book appointments. Patient agents must use create_booking_request."],
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR",
            str(e),
            ["Pass the exact slot start timestamp returned by check_feasible_slots."],
        )
    except BackendConflictError as e:
        return format_tool_error(
            "BOOKING_SLOT_CONFLICT",
            e.message,
            [
                "Call check_feasible_slots to fetch current unbooked slots.",
                "Offer the caller one of the alternative times returned in hints.",
            ],
            hints=e.error_payload.get("feasible_alternatives"),
        )
    except BackendTimeoutError as e:
        return format_tool_error(
            "BACKEND_TIMEOUT", str(e), ["Retry with the SAME idempotency_key."]
        )
    except BackendConnectionError as e:
        return format_tool_error(
            "BACKEND_UNAVAILABLE", str(e), ["Ensure backend API service is running."]
        )
    except BackendError as e:
        return format_tool_error(
            "BACKEND_ERROR", e.message, ["Check patient ID and treatment ID validity."]
        )


async def cancel_or_reschedule_request(
    appointment_id: str,
    action: Literal["CANCEL", "RESCHEDULE"],
    reason: str,
    preferred_new_date: Optional[str] = None,
    new_start_time: Optional[str] = None,
) -> Dict[str, Any]:
    """Cancel (RECEPTION/ADMIN only), browse reschedule options, or move an appointment to new_start_time."""
    tool_name = "cancel_or_reschedule_request"
    try:
        auth_ctx = verify_tool_access(tool_name, get_current_context())
        validated = CancelOrRescheduleInput(
            appointment_id=appointment_id,
            action=AppointmentAction(action),
            reason=reason,
            preferred_new_date=preferred_new_date,
            new_start_time=new_start_time,
        )
        auth_ctx = verify_tool_access(
            tool_name,
            auth_ctx,
            action=validated.action.value,
        )
        policies = await backend_client.get_clinic_policies(auth_ctx)
        appt_state = await backend_client.get_appointment_policy_state(
            validated.appointment_id, context=auth_ctx
        )
        policy_eval = evaluate_cancel_or_reschedule_policy(
            action=validated.action.value,
            scheduled_start_iso=appt_state.get("scheduled_start") if appt_state else None,
            policies=policies,
            reschedule_count=int(appt_state.get("reschedule_count", 0)) if appt_state else 0,
            is_patient_agent=(auth_ctx.role == UserRole.PATIENT_AGENT),
        )
        if not policy_eval["allowed"]:
            return format_tool_error(
                "POLICY_VIOLATION",
                policy_eval["policy_notice"],
                [
                    "Rescheduling inside the clinic notice window or past the reschedule limit requires RECEPTION or ADMIN staff.",
                    "Politely inform the caller and connect or escalate the request to reception staff.",
                ],
            )

        res = await backend_client.cancel_or_reschedule_appointment(
            appointment_id=validated.appointment_id,
            action=validated.action.value,
            reason=validated.reason,
            preferred_new_date=validated.preferred_new_date,
            new_start_time=validated.new_start_time,
            context=auth_ctx,
        )
        enriched = dict(res)
        enriched.setdefault("booking_ref", short_booking_ref(enriched.get("appointment_id") or validated.appointment_id))
        enriched.setdefault("late_change", policy_eval["late_change"])
        if policy_eval["policy_notice"]:
            enriched.setdefault("policy_notice", policy_eval["policy_notice"])
        if enriched.get("feasible_alternative_slots") or validated.new_start_time:
            tz_name = await _clinic_timezone(auth_ctx)
            enriched.setdefault("timezone", tz_name)
            if enriched.get("feasible_alternative_slots"):
                enriched["feasible_alternative_slots"] = [
                    _enrich_slot(slot, tz_name) for slot in enriched["feasible_alternative_slots"]
                ]
            if validated.new_start_time:
                local_new_start = format_local_datetime(
                    validated.new_start_time, tz_name, include_date=True
                )
                enriched.setdefault("new_start_time", validated.new_start_time)
                enriched.setdefault("new_start_time_local", local_new_start)
                if local_new_start and str(enriched.get("message", "")).startswith("Appointment moved to "):
                    enriched["message"] = (
                        f"Appointment moved to {local_new_start} (Ref: {enriched['booking_ref']})."
                    )
        return CancelOrRescheduleOutput.model_validate(enriched).model_dump()

    except PermissionError as e:
        return format_tool_error(
            "PERMISSION_DENIED",
            str(e),
            [
                "Direct cancellation (action='CANCEL') requires RECEPTION or ADMIN role.",
                "Use action='RESCHEDULE' to find alternative slots, or escalate the cancellation request to front-desk reception/admin.",
            ],
        )
    except ValueError as e:
        return format_tool_error(
            "VALIDATION_ERROR", str(e), ["Ensure action is CANCEL or RESCHEDULE and timestamps are valid."]
        )
    except BackendConflictError as e:
        return format_tool_error(
            "BOOKING_SLOT_CONFLICT",
            e.message,
            [
                "Call check_feasible_slots to fetch open slots for rescheduling.",
                "Offer the caller one of the alternative times returned in hints.",
            ],
            hints=e.error_payload.get("feasible_alternatives"),
        )
    except BackendTimeoutError as e:
        return format_tool_error("BACKEND_TIMEOUT", str(e), ["Retry cancellation shortly."])
    except BackendConnectionError as e:
        return format_tool_error("BACKEND_UNAVAILABLE", str(e), ["Ensure backend is running."])
    except BackendError as e:
        if e.status_code == 403:
            if e.error_payload.get("error_code") == "POLICY_VIOLATION":
                return format_tool_error(
                    "POLICY_VIOLATION",
                    e.message,
                    [
                        "Clinic policy restricts this change for callers; escalate to front-desk reception/admin.",
                    ],
                )
            return format_tool_error(
                "PERMISSION_DENIED",
                e.message,
                [
                    "Direct cancellation (action='CANCEL') requires RECEPTION or ADMIN role.",
                    "Escalate patient-initiated cancellations or restricted changes to front-desk reception/admin.",
                ],
            )
        if e.status_code == 422 and any(
            token in e.message.lower() for token in ("policy", "notice window", "reschedule limit")
        ):
            return format_tool_error(
                "POLICY_VIOLATION",
                e.message,
                ["Check clinic cancel/reschedule policy settings or escalate to reception staff."],
            )
        return format_tool_error("BACKEND_ERROR", e.message, ["Verify appointment ID."])


def register_booking_tools(mcp: Any) -> None:
    """Register all Group A booking and clinic-info tools with the FastMCP/MCPServer instance."""
    mcp.tool()(get_clinic_info)
    mcp.tool()(lookup_or_register_patient)
    mcp.tool()(get_treatment_catalog)
    mcp.tool()(check_feasible_slots)
    mcp.tool()(create_booking_request)
    mcp.tool()(book_appointment)
    mcp.tool()(cancel_or_reschedule_request)
