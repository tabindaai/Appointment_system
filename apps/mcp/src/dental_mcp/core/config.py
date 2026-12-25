"""Configuration and Role Permissions for Dental Clinic MCP Server."""

import os
from enum import Enum
from typing import Dict, List, Set

from pydantic import BaseModel, Field


class UserRole(str, Enum):
    """Allowed caller roles in the Dental Clinic Operations platform."""

    PATIENT_AGENT = "PATIENT_AGENT"
    RECEPTION = "RECEPTION"
    DENTIST = "DENTIST"
    ADMIN = "ADMIN"


class Settings(BaseModel):
    """Application settings loaded from environment variables."""

    # Server settings
    mcp_server_host: str = Field(default_factory=lambda: os.getenv("MCP_SERVER_HOST", "0.0.0.0"))
    mcp_server_port: int = Field(default_factory=lambda: int(os.getenv("MCP_SERVER_PORT", "8001")))
    mcp_endpoint_path: str = Field(default_factory=lambda: os.getenv("MCP_ENDPOINT_PATH", "/mcp"))
    environment: str = Field(default_factory=lambda: os.getenv("ENVIRONMENT", "development"))
    cors_allowed_origins: List[str] = Field(
        default_factory=lambda: [
            origin.strip()
            for origin in os.getenv("CORS_ALLOWED_ORIGINS", "*").split(",")
            if origin.strip()
        ]
    )
    mcp_allowed_hosts: List[str] = Field(
        default_factory=lambda: [
            host.strip()
            for host in os.getenv("MCP_ALLOWED_HOSTS", "").split(",")
            if host.strip()
        ]
    )

    # Backend integration settings
    clinic_backend_base_url: str = Field(
        default_factory=lambda: os.getenv("CLINIC_BACKEND_BASE_URL", "http://localhost:8000")
    )
    backend_timeout_seconds: float = Field(
        default_factory=lambda: float(os.getenv("BACKEND_TIMEOUT_SECONDS", "3.0"))
    )

    # Voice Agent Backend Integration (Colleagues' FastAPI + Pipecat + LiveKit)
    voice_agent_base_url: str = Field(
        default_factory=lambda: os.getenv(
            "VOICE_AGENT_BASE_URL",
            os.getenv("CLINIC_BACKEND_BASE_URL", "https://freely-neatness-haziness.ngrok-free.dev"),
        )
    )
    supabase_url: str = Field(
        default_factory=lambda: os.getenv("SUPABASE_URL", "https://uhpwjzaiawpmbgyjztuj.supabase.co")
    )
    supabase_anon_key: str = Field(
        default_factory=lambda: os.getenv(
            "SUPABASE_ANON_KEY", "sb_publishable_jeq-ULjBoONjowGmp17R5g_WuP69Kt1"
        )
    )
    livekit_url: str = Field(
        default_factory=lambda: os.getenv("LIVEKIT_URL", "wss://moviq-voice-agent-r4keaj3t.livekit.cloud")
    )
    partner_api_key: str = Field(default_factory=lambda: os.getenv("PARTNER_API_KEY", ""))

    # Clinical domain data store mode:
    # When True, uses built-in clinical store (and direct DB reads when enabled).
    # When False, sends HTTP calls to the FastAPI clinical backend.
    use_local_clinical_store: bool = Field(
        default_factory=lambda: os.getenv("USE_LOCAL_CLINICAL_STORE", "true").lower()
        in ("true", "1", "yes")
    )

    # Shared PostgreSQL / PgBouncer integration (company-db package)
    mcp_database_url: str = Field(default_factory=lambda: os.getenv("MCP_DATABASE_URL", ""))
    use_db_reads: bool = Field(
        default_factory=lambda: (
            os.getenv("USE_DB_READS", "").lower() in ("true", "1", "yes")
            if os.getenv("USE_DB_READS") is not None
            else bool(os.getenv("MCP_DATABASE_URL", "").strip())
        )
    )
    use_db_audit_logs: bool = Field(
        default_factory=lambda: os.getenv("USE_DB_AUDIT_LOGS", "true").lower() in ("true", "1", "yes")
    )

    # JWT Authentication settings
    jwt_secret_key: str = Field(
        default_factory=lambda: os.getenv(
            "JWT_SECRET_KEY", "dental-clinic-mcp-insecure-dev-secret-change-in-production"
        )
    )
    jwt_algorithm: str = Field(default_factory=lambda: os.getenv("JWT_ALGORITHM", "HS256"))
    jwt_audience: str | None = Field(default_factory=lambda: os.getenv("JWT_AUDIENCE", None))
    jwt_issuer: str | None = Field(default_factory=lambda: os.getenv("JWT_ISSUER", None))

    # Tenant and actor fallbacks (testing / dev unauthenticated mode)
    default_clinic_id: str = Field(default_factory=lambda: os.getenv("DEFAULT_CLINIC_ID", "clinic_dev_001"))
    default_user_id: str = Field(default_factory=lambda: os.getenv("DEFAULT_USER_ID", "usr_dev_test"))
    default_clinic_timezone: str = Field(
        default_factory=lambda: os.getenv("DEFAULT_CLINIC_TIMEZONE", "Asia/Kolkata")
    )


# Singleton settings instance
settings = Settings()


# Tool Role-Based Access Control (RBAC) Matrix
# Strictly maps tool names to the set of roles authorized to invoke them.
TOOL_PERMISSIONS: Dict[str, Set[UserRole]] = {
    # Group A: Patient Lookup, Clinic Info, Capacity & Booking
    "get_clinic_info": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "lookup_or_register_patient": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "get_treatment_catalog": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "check_feasible_slots": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "create_booking_request": {
        UserRole.PATIENT_AGENT,
        UserRole.ADMIN,
    },
    "book_appointment": {
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    "cancel_or_reschedule_request": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    # Group B: Live Clinic Operations
    "get_live_clinic_board": {
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "add_walk_in_patient": {
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    "update_appointment_status": {
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "report_patient_running_late": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    "extend_active_treatment": {
        UserRole.DENTIST,
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    # Group C: Emergency Triage and Recovery
    "simulate_emergency_triage": {
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "insert_emergency_visit": {
        UserRole.DENTIST,
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    "get_pending_recovery_proposals": {
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "approve_recovery_proposal": {
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    # Group D: Treatment Journeys, Messaging and Analytics
    "get_patient_treatment_journeys": {
        UserRole.PATIENT_AGENT,
        UserRole.RECEPTION,
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
    "send_approved_patient_notice": {
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
    "get_daily_operations_summary": {
        UserRole.DENTIST,
        UserRole.ADMIN,
    },
}

# Sub-action RBAC overrides for multi-action tools.
# Direct CANCEL must only be executed by RECEPTION or ADMIN; PATIENT_AGENT cannot cancel directly.
ACTION_PERMISSIONS: Dict[tuple[str, str], Set[UserRole]] = {
    ("cancel_or_reschedule_request", "CANCEL"): {
        UserRole.RECEPTION,
        UserRole.ADMIN,
    },
}
