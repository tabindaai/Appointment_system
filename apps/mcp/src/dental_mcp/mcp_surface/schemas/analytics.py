"""Group D Pydantic schemas: Multi-Visit Journeys, Patient Messaging & Analytics."""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from dental_mcp.mcp_surface.schemas.common import NoticeTemplateType


class GetPatientTreatmentJourneysInput(BaseModel):
    patient_id: str = Field(..., description="Patient ID")


class JourneyStep(BaseModel):
    step_number: int
    procedure_name: str
    status: str  # COMPLETED, SCHEDULED, PENDING
    appointment_id: Optional[str] = None
    completed_at: Optional[str] = None


class TreatmentJourneyDetail(BaseModel):
    journey_id: str
    treatment_type: str
    status: str
    total_steps: int
    completed_steps: int
    steps: List[JourneyStep]
    recommended_follow_up_window: Optional[str] = None


class GetPatientTreatmentJourneysOutput(BaseModel):
    patient_id: str
    journeys: List[TreatmentJourneyDetail]


class SendApprovedPatientNoticeInput(BaseModel):
    appointment_id: str = Field(..., description="Target appointment ID")
    template_type: NoticeTemplateType = Field(
        ..., description="Template: REMINDER, DELAY_NOTICE, or SLOT_OFFER"
    )
    idempotency_key: str = Field(..., description="Deduplication key")


class SendApprovedPatientNoticeOutput(BaseModel):
    tracking_id: str
    appointment_id: str
    template_type: str
    channel: str
    delivery_status: str
    enqueued_at: str


class GetDailyOperationsSummaryInput(BaseModel):
    date: str = Field(
        ...,
        description="Date for daily summary converted internally to YYYY-MM-DD (do not ask caller for YYYY-MM-DD)",
    )

    @field_validator("date")
    @classmethod
    def validate_date(cls, v: str) -> str:
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"Internal date '{v}' must be converted to YYYY-MM-DD before calling."
            ) from exc
        return v


class GetDailyOperationsSummaryOutput(BaseModel):
    date: str
    average_post_arrival_wait_minutes: float
    on_time_start_rate_percent: float
    chair_utilization_percent: float
    unplanned_shift_overtime_minutes: int
    no_show_count: int
    cancellation_count: int
    total_completed_appointments: int
