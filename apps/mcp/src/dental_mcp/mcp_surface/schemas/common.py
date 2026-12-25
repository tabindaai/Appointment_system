"""Shared enums, error schemas, and tool error formatting helper."""

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ShiftPreference(str, Enum):
    MORNING = "MORNING"
    EVENING = "EVENING"
    ANY = "ANY"


class AppointmentAction(str, Enum):
    CANCEL = "CANCEL"
    RESCHEDULE = "RESCHEDULE"


class AppointmentStatus(str, Enum):
    ARRIVED = "ARRIVED"
    WAITING = "WAITING"
    IN_TREATMENT = "IN_TREATMENT"
    COMPLETED = "COMPLETED"
    NO_SHOW = "NO_SHOW"


class WalkInUrgency(str, Enum):
    ROUTINE = "ROUTINE"
    PRIORITY = "PRIORITY"


class NoticeTemplateType(str, Enum):
    REMINDER = "REMINDER"
    DELAY_NOTICE = "DELAY_NOTICE"
    SLOT_OFFER = "SLOT_OFFER"


class MCPToolError(BaseModel):
    """Deterministic, structured error response format for LLMs."""

    error_code: str
    message: str
    actionable_next_steps: List[str] = Field(default_factory=list)
    recovery_hints: Optional[Dict[str, Any]] = None


def format_tool_error(
    code: str,
    message: str,
    next_steps: List[str],
    hints: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a consistent structured MCPToolError payload for tool responses."""
    return MCPToolError(
        error_code=code,
        message=message,
        actionable_next_steps=next_steps,
        recovery_hints=hints,
    ).model_dump()
