"""Group A Pydantic schemas: Patient Lookup, Treatment Catalog, Capacity & Booking."""

from datetime import datetime
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from dental_mcp.core.helpers import normalize_category_filter
from dental_mcp.mcp_surface.schemas.common import AppointmentAction, ShiftPreference


class LookupOrRegisterPatientInput(BaseModel):
    phone: str = Field(
        ...,
        description=(
            "Patient phone number with country code (for example +919876543210). "
            "Ask the caller naturally; do not mention technical format terms."
        ),
    )
    full_name: Optional[str] = Field(None, description="Patient's full name")
    notes: Optional[str] = Field(None, description="Optional clinical notes or caller context")

    @field_validator("phone")
    @classmethod
    def validate_e164_phone(cls, v: str) -> str:
        clean = v.strip()
        if not re.match(r"^\+?[1-9]\d{6,14}$", clean):
            raise ValueError(
                f"The phone number '{v}' looks incomplete or invalid. Please ask the caller "
                "for their mobile number including country code (for example +91 for India)."
            )
        return clean if clean.startswith("+") else f"+{clean}"


class UpcomingAppointmentSummary(BaseModel):
    appointment_id: str
    treatment_type: str
    scheduled_start: str
    scheduled_start_local: Optional[str] = Field(
        None, description="Start time formatted in clinic local timezone (read this aloud)"
    )
    dentist_name: Optional[str] = None
    chair_name: Optional[str] = None
    status: str


class TreatmentJourneySummary(BaseModel):
    journey_id: str
    treatment_type: str
    current_session: int
    total_sessions: int
    status: str
    next_recommended_window: Optional[str] = None


class LookupOrRegisterPatientOutput(BaseModel):
    patient_id: str
    phone: str
    full_name: Optional[str] = None
    is_new_registration: bool
    name_mismatch: bool = Field(
        False,
        description="True when caller's spoken name does not match the saved patient name for this phone",
    )
    claimed_name: Optional[str] = Field(
        None, description="Caller-provided name when a mismatch was detected"
    )
    verification_warning: Optional[str] = Field(
        None, description="Warning prompt if identity confirmation is needed before booking"
    )
    no_show_count: int = Field(0, description="Recent NO_SHOW visit count for this patient at the clinic")
    high_no_show_risk: bool = Field(
        False, description="True when no_show_count meets or exceeds the clinic's repeat no-show threshold"
    )
    policy_warning: Optional[str] = Field(
        None, description="Soft confirmation warning when repeat no-show threshold is reached"
    )
    active_treatment_journeys: List[TreatmentJourneySummary] = Field(default_factory=list)
    upcoming_appointments: List[UpcomingAppointmentSummary] = Field(default_factory=list)


class GetTreatmentCatalogInput(BaseModel):
    category: Optional[str] = Field(
        None,
        description="Optional category filter (e.g., General, Endodontics, Hygiene). Omit or pass 'all' for all procedures.",
    )

    @field_validator("category")
    @classmethod
    def clean_category(cls, v: Optional[str]) -> Optional[str]:
        return normalize_category_filter(v)


class ProcedureItem(BaseModel):
    treatment_type_id: str
    name: str
    category: str
    duration_minutes: int
    multi_session: bool
    total_sessions: int = 1
    description: Optional[str] = None


class GetTreatmentCatalogOutput(BaseModel):
    procedures: List[ProcedureItem]
    total_count: int


class CheckFeasibleSlotsInput(BaseModel):
    date: str = Field(
        ...,
        description="Target appointment date formatted internally as YYYY-MM-DD (convert caller's spoken date silently)",
    )
    treatment_type_id: str = Field(..., description="Target procedure identifier")
    dentist_id: Optional[str] = Field(None, description="Specific dentist ID requested by patient")
    shift_preference: ShiftPreference = Field(ShiftPreference.ANY, description="Preferred shift window")

    @field_validator("date")
    @classmethod
    def validate_date(cls, v: str) -> str:
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"Internal date '{v}' must be converted to YYYY-MM-DD before calling (do not say YYYY-MM-DD aloud)."
            ) from exc
        return v


class SlotItem(BaseModel):
    start_time: str = Field(..., description="Slot start time in ISO 8601 format (for backend booking calls)")
    end_time: str = Field(..., description="Slot end time in ISO 8601 format")
    start_time_local: Optional[str] = Field(
        None, description="Slot start formatted in clinic local timezone (speak this to caller)"
    )
    end_time_local: Optional[str] = Field(
        None, description="Slot end formatted in clinic local timezone"
    )
    display_label: Optional[str] = Field(
        None, description="Combined clinic local time window ready to read aloud"
    )
    timezone: Optional[str] = Field(None, description="Clinic IANA timezone name (e.g. Asia/Kolkata)")
    dentist_id: str
    dentist_name: str
    chair_id: str
    chair_name: str


class CheckFeasibleSlotsOutput(BaseModel):
    date: str
    treatment_type_id: str
    timezone: Optional[str] = None
    feasible_slots: List[SlotItem]
    remaining_capacity_minutes: int


def _validate_optional_idempotency_key(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    cleaned = v.strip()
    if not cleaned:
        return None
    if len(cleaned) < 8:
        raise ValueError(
            "idempotency_key must be at least 8 characters long if provided (or omit it to auto-generate)."
        )
    return cleaned


class BookAppointmentInput(BaseModel):
    patient_id: str = Field(..., description="Target patient ID")
    treatment_type_id: str = Field(..., description="Treatment identifier")
    scheduled_start: str = Field(..., description="Chosen slot start timestamp from check_feasible_slots (ISO 8601)")
    dentist_id: Optional[str] = Field(None, description="Specific dentist ID")
    chair_id: Optional[str] = Field(None, description="Assigned chair ID")
    journey_id: Optional[str] = Field(None, description="Link to ongoing multi-visit journey")
    idempotency_key: Optional[str] = Field(
        None,
        description="Optional deduplication key. Omit this so the MCP server generates a safe deterministic key.",
    )

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_idempotency_key(v)


class BookAppointmentOutput(BaseModel):
    appointment_id: str
    booking_ref: Optional[str] = Field(
        None, description="Short reference code (share this aloud instead of raw UUIDs)"
    )
    status: str
    patient_id: str
    treatment_type_id: str
    dentist_id: Optional[str] = None
    chair_id: Optional[str] = None
    scheduled_start: str
    scheduled_end: str
    scheduled_start_local: Optional[str] = Field(
        None, description="Confirmed start time in clinic local timezone (speak this to caller)"
    )
    scheduled_end_local: Optional[str] = Field(
        None, description="Confirmed end time in clinic local timezone"
    )
    timezone: Optional[str] = None
    confirmation_status: str
    policy_summary: Optional[str] = Field(
        None,
        description="Patient-friendly summary of reschedule/cancel notice, limit, and late grace policies to mention while confirming",
    )


class CreateBookingRequestInput(BaseModel):
    patient_id: str = Field(..., description="Target patient ID")
    treatment_type_id: str = Field(..., description="Treatment identifier")
    scheduled_start: str = Field(..., description="Chosen slot start timestamp from check_feasible_slots (ISO 8601 with timezone offset)")
    dentist_id: Optional[str] = Field(None, description="Specific dentist ID")
    notes: Optional[str] = Field(None, max_length=500, description="Optional caller notes for reception staff")
    idempotency_key: Optional[str] = Field(
        None,
        description="Optional deduplication key. Omit this so the MCP server generates a safe deterministic key.",
    )

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_idempotency_key(v)


class CreateBookingRequestOutput(BaseModel):
    request_id: str
    booking_ref: Optional[str] = Field(
        None, description="Short reference code (share this aloud instead of raw UUIDs)"
    )
    status: str
    patient_id: str
    patient_name: Optional[str] = None
    treatment_type_id: str
    dentist_id: Optional[str] = None
    requested_start: str
    requested_start_local: Optional[str] = Field(
        None, description="Requested slot time in clinic local timezone (speak this to caller)"
    )
    timezone: Optional[str] = None
    expires_at: Optional[str] = None
    expires_at_local: Optional[str] = None
    identity_check: Optional[str] = None
    notes: Optional[str] = None
    policy_summary: Optional[str] = Field(
        None,
        description="Patient-friendly summary of reschedule/cancel notice, limit, and late grace policies to mention while booking",
    )
    message: str = "Booking request submitted for clinic staff confirmation."

    @model_validator(mode="before")
    @classmethod
    def normalize_request_id(cls, data: Any) -> Any:
        if isinstance(data, dict) and "request_id" not in data and "id" in data:
            return {**data, "request_id": data["id"]}
        return data


class GetClinicInfoOutput(BaseModel):
    clinic_id: str
    clinic_name: Optional[str] = None
    timezone: str = "Asia/Kolkata"
    address: Optional[str] = None
    phone: Optional[str] = None
    shifts: List[Dict[str, Any]] = Field(default_factory=list)
    blocked_slots: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Upcoming blocked time slots or holidays excluded from availability",
    )
    policies: Dict[str, Any] = Field(
        default_factory=dict,
        description="Per-clinic scheduling policy thresholds (notice hours, reschedule cap, grace period, no-show threshold)",
    )
    active_dentists: List[str] = Field(default_factory=list)
    total_chairs: int = 0
    message: Optional[str] = None


class CancelOrRescheduleInput(BaseModel):
    appointment_id: str = Field(..., description="ID of the appointment to cancel or reschedule")
    action: AppointmentAction = Field(..., description="Action: CANCEL or RESCHEDULE")
    preferred_new_date: Optional[str] = Field(
        None, description="Preferred new date converted internally to YYYY-MM-DD (if browsing alternative slots)"
    )
    new_start_time: Optional[str] = Field(
        None,
        description="Chosen slot start timestamp from check_feasible_slots (ISO 8601) to move the appointment immediately",
    )
    reason: str = Field(..., description="Patient-supplied reason for cancellation or reschedule")

    @field_validator("preferred_new_date")
    @classmethod
    def validate_preferred_new_date(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        cleaned = v.strip()
        try:
            datetime.strptime(cleaned, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"Internal date '{v}' must be converted to YYYY-MM-DD before calling (do not say YYYY-MM-DD aloud)."
            ) from exc
        return cleaned

    @field_validator("new_start_time")
    @classmethod
    def validate_new_start_time(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        cleaned = v.strip()
        normalized = f"{cleaned[:-1]}+00:00" if cleaned.endswith("Z") else cleaned
        try:
            datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(
                "Invalid slot start time. Pass the exact ISO 8601 start_time returned by check_feasible_slots."
            ) from exc
        return cleaned

    @model_validator(mode="after")
    def validate_action_with_new_start_time(self) -> "CancelOrRescheduleInput":
        if self.new_start_time is not None and self.action != AppointmentAction.RESCHEDULE:
            raise ValueError("new_start_time can only be provided when action is RESCHEDULE.")
        return self


class CancelOrRescheduleOutput(BaseModel):
    appointment_id: str
    booking_ref: Optional[str] = Field(
        None, description="Short reference code (share this aloud instead of raw UUIDs)"
    )
    action: str
    status: str
    reason: str
    new_start_time: Optional[str] = None
    new_start_time_local: Optional[str] = Field(
        None, description="Rescheduled start time in clinic local timezone (speak this to caller)"
    )
    timezone: Optional[str] = None
    feasible_alternative_slots: Optional[List[SlotItem]] = None
    late_change: bool = Field(
        False, description="True when cancelled/rescheduled inside notice window or past reschedule cap"
    )
    policy_notice: Optional[str] = Field(
        None, description="Clinic policy note or late-change notice to share clearly"
    )
    message: str
