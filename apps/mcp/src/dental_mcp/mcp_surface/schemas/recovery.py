"""Group C Pydantic schemas: Emergency Triage & Human-in-the-Loop Schedule Recovery."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class SimulateEmergencyTriageInput(BaseModel):
    patient_id: str = Field(..., description="Patient presenting with acute emergency")
    clinical_note: str = Field(..., description="Brief symptom note (e.g. trauma, severe pulpitis)")
    est_duration_min: Literal[15, 20, 30] = Field(
        20, description="Estimated duration in minutes (15, 20, or 30)"
    )


class SimulateEmergencyTriageOutput(BaseModel):
    patient_id: str
    earliest_chair_insertion_time: str
    buffer_consumed_minutes: int
    displaced_downstream_patients_count: int
    net_shift_overtime_minutes: int
    proposal_summary: str


class InsertEmergencyVisitInput(BaseModel):
    patient_id: str = Field(..., description="Emergency patient ID")
    clinical_note: str = Field(..., description="Clinical triage notes")
    est_duration_min: int = Field(..., ge=10, le=60, description="Estimated duration in minutes")
    confirmed_by_staff: bool = Field(True, description="Human confirmation flag")


class InsertEmergencyVisitOutput(BaseModel):
    emergency_appointment_id: str
    inserted_at: str
    chair_id: str
    pending_proposal_id: Optional[str] = None
    displaced_appointments: List[str] = Field(default_factory=list)


class RecoveryOption(BaseModel):
    option_id: str
    strategy: str
    impact_summary: str
    displaced_count: int
    net_overtime_minutes: int


class RecoveryProposalItem(BaseModel):
    proposal_id: str
    trigger_reason: str
    shift_id: str
    created_at: str
    options: List[RecoveryOption]


class GetPendingRecoveryProposalsInput(BaseModel):
    shift_id: Optional[str] = Field(None, description="Filter for specific shift")


class GetPendingRecoveryProposalsOutput(BaseModel):
    proposals: List[RecoveryProposalItem]
    total_pending: int


class ApproveRecoveryProposalInput(BaseModel):
    proposal_id: str = Field(..., description="ID of pending ScheduleProposal")
    selected_option_id: str = Field(..., description="Chosen recovery option ID")
    send_notifications: bool = Field(
        True, description="Whether to enqueue WhatsApp/SMS updates to affected patients"
    )


class ApproveRecoveryProposalOutput(BaseModel):
    proposal_id: str
    status: str
    selected_option: str
    modified_appointments_count: int
    notifications_enqueued: int
    audit_log_id: str
