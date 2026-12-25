"""Centralized backend endpoint paths and domain exception types."""

from typing import Any, Dict, Optional


class BackendEndpoints:
    """Centralized URL paths for the FastAPI clinical & voice agent backends."""

    # Group A: Patient & Booking Endpoints
    PATIENT_LOOKUP_OR_REGISTER = "/api/v1/patients/lookup-or-register"
    TREATMENT_CATALOG = "/api/v1/treatments/catalog"
    CAPACITY_FEASIBLE_SLOTS = "/api/v1/capacity/feasible-slots"
    BOOK_APPOINTMENT = "/api/v1/appointments"
    BOOKING_REQUESTS = "/api/v1/booking-requests"
    CANCEL_OR_RESCHEDULE = "/api/v1/appointments/{appointment_id}/cancel-or-reschedule"

    # Group B: Live Floor Operations Endpoints
    LIVE_BOARD = "/api/v1/operations/live-board"
    WALK_IN_INTAKE = "/api/v1/operations/walk-in"
    UPDATE_APPOINTMENT_STATUS = "/api/v1/appointments/{appointment_id}/status"
    REPORT_RUNNING_LATE = "/api/v1/appointments/{appointment_id}/running-late"
    EXTEND_TREATMENT = "/api/v1/appointments/{appointment_id}/extend-treatment"

    # Group C: Emergency & Recovery Endpoints
    EMERGENCY_TRIAGE_SIMULATE = "/api/v1/recovery/simulate-triage"
    EMERGENCY_INSERT = "/api/v1/recovery/insert-emergency"
    RECOVERY_PROPOSALS = "/api/v1/recovery/proposals"
    RECOVERY_APPROVE = "/api/v1/recovery/proposals/{proposal_id}/approve"

    # Group D: Journeys, Messaging & Analytics Endpoints
    PATIENT_JOURNEYS = "/api/v1/patients/{patient_id}/journeys"
    SEND_NOTICE = "/api/v1/notifications/send-approved-notice"
    DAILY_SUMMARY = "/api/v1/analytics/daily-summary"

    # Voice Agent Core Platform Endpoints
    VOICE_CONFIG = "/api/v1/config"
    VOICE_PARTNER_REGISTER = "/api/v1/partners/register"
    VOICE_SESSIONS = "/api/v1/sessions"
    VOICE_SESSION_DISCONNECT = "/api/v1/sessions/{session_id}/disconnect"

    # Resources Endpoints
    RESOURCE_SHIFTS_CONFIG = "/api/v1/clinics/{clinic_id}/config/shifts"
    RESOURCE_TREATMENTS = "/api/v1/clinics/{clinic_id}/treatments/catalog"
    RESOURCE_LIVE_BOARD = "/api/v1/clinics/{clinic_id}/board/live"


class BackendError(Exception):
    """Base exception for backend communication errors."""

    def __init__(
        self,
        message: str,
        status_code: int = 500,
        error_payload: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_payload = error_payload or {}


class BackendTimeoutError(BackendError):
    """Raised when the backend fails to respond within the allowed SLA (<3s)."""

    def __init__(self, message: str = "Backend request timed out. Voice SLA exceeded."):
        super().__init__(message, status_code=504)


class BackendConnectionError(BackendError):
    """Raised when the FastAPI backend is completely unreachable."""

    def __init__(self, message: str = "Unable to connect to clinic backend server."):
        super().__init__(message, status_code=503)


class BackendConflictError(BackendError):
    """Raised on 409 Conflict (e.g. GiST slot collision or double-booking)."""

    def __init__(self, message: str, error_payload: Optional[Dict[str, Any]] = None):
        super().__init__(message, status_code=409, error_payload=error_payload)
