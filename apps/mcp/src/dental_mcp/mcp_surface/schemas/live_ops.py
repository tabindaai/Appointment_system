"""Group B Pydantic schemas: Live Clinic Floor & Chairside Operations."""

from typing import List, Optional

from pydantic import BaseModel, Field

from dental_mcp.mcp_surface.schemas.common import AppointmentStatus, WalkInUrgency


class GetLiveClinicBoardInput(BaseModel):
    shift_id: Optional[str] = Field(None, description="Filter for specific shift (default: current active shift)")
    dentist_id: Optional[str] = Field(None, description="Filter by dentist chair")


class CapacityBarInfo(BaseModel):
    total_minutes: int
    booked_minutes: int
    buffer_minutes: int
    free_minutes: int
    utilization_percentage: float


class ChairStatus(BaseModel):
    chair_id: str
    chair_name: str
    dentist_name: Optional[str] = None
    is_occupied: bool
    current_patient_id: Optional[str] = None
    active_treatment: Optional[str] = None
    remaining_treatment_minutes: Optional[int] = None


class QueueItem(BaseModel):
    appointment_id: str
    patient_name: str
    scheduled_time: str
    arrival_time: Optional[str] = None
    elapsed_wait_minutes: int
    status: str


class GetLiveClinicBoardOutput(BaseModel):
    shift_id: str
    capacity_bar: CapacityBarInfo
    active_chairs: List[ChairStatus]
    waiting_queue: List[QueueItem]
    pending_recovery_alerts: List[str] = Field(default_factory=list)


class AddWalkInPatientInput(BaseModel):
    patient_id: str = Field(..., description="Patient ID for the walk-in")
    treatment_type_id: str = Field(..., description="Requested procedure ID")
    urgency: WalkInUrgency = Field(WalkInUrgency.ROUTINE, description="Urgency level")
    notes: Optional[str] = Field(None, description="Walk-in symptoms or reason")


class AddWalkInPatientOutput(BaseModel):
    walk_in_id: str
    patient_id: str
    estimated_start_time: str
    assigned_chair_id: Optional[str] = None
    shift_overflow_risk: bool
    warning_message: Optional[str] = None


class UpdateAppointmentStatusInput(BaseModel):
    appointment_id: str = Field(..., description="Appointment ID")
    new_status: AppointmentStatus = Field(..., description="Target status transition")
    actual_timestamp: Optional[str] = Field(None, description="ISO timestamp of event (defaults to UTC now)")


class UpdateAppointmentStatusOutput(BaseModel):
    appointment_id: str
    previous_status: str
    current_status: str
    recorded_timestamp: str
    chair_id: Optional[str] = None
    grace_period_minutes: Optional[int] = None
    within_grace_period: Optional[bool] = None
    policy_warning: Optional[str] = None


class ReportPatientRunningLateInput(BaseModel):
    appointment_id: str = Field(..., description="Appointment ID")
    expected_delay_minutes: int = Field(..., ge=1, le=180, description="Expected delay in minutes")


class SwapRecommendation(BaseModel):
    recommended_swap_appointment_id: str
    earlier_patient_name: str
    time_gain_minutes: int
    message: str


class ReportPatientRunningLateOutput(BaseModel):
    appointment_id: str
    delay_logged_minutes: int
    adjusted_expected_arrival: str
    swap_recommendation: Optional[SwapRecommendation] = None
    grace_period_minutes: Optional[int] = None
    within_grace_period: Optional[bool] = None
    policy_warning: Optional[str] = None


class ExtendActiveTreatmentInput(BaseModel):
    appointment_id: str = Field(..., description="Active in-chair appointment ID")
    extra_minutes: int = Field(..., ge=5, le=60, description="Extra minutes needed (e.g. 10, 15, 30)")
    reason: Optional[str] = Field(None, description="Clinical reason for extension")


class ExtendActiveTreatmentOutput(BaseModel):
    appointment_id: str
    extended_by_minutes: int
    new_expected_end_time: str
    solver_triggered: bool
    conflicts_detected: int
    message: str
