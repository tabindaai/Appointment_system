"""Tests for MCP Clinical Resources and Workflow Prompts."""

import json
import pytest
import httpx
from dental_mcp.core.context import set_current_context
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.prompts import register_prompts


@pytest.mark.asyncio
async def test_resource_shifts_config(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/clinics/clinic_001/config/shifts" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "clinic_id": "clinic_001",
                "shifts": [
                    {"shift_id": "s1", "name": "Morning Shift", "start": "08:00", "end": "14:00"},
                    {"shift_id": "s2", "name": "Evening Shift", "start": "15:00", "end": "20:00"},
                ],
                "chairs": ["Chair 1", "Chair 2", "Chair 3"],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    content = await backend_client.get_clinic_shifts_config("clinic_001", reception_context)
    assert content["clinic_id"] == "clinic_001"
    assert len(content["shifts"]) == 2


@pytest.mark.asyncio
async def test_resource_treatment_catalog(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/clinics/clinic_001/treatments/catalog" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "clinic_id": "clinic_001",
                "treatments": [
                    {"name": "Consultation", "duration": 15},
                    {"name": "Root Canal", "duration": 60},
                ],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    content = await backend_client.get_clinic_treatments_catalog_resource("clinic_001", reception_context)
    assert content["clinic_id"] == "clinic_001"
    assert len(content["treatments"]) == 2


@pytest.mark.asyncio
async def test_resource_board_live(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/clinics/clinic_001/board/live" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "clinic_id": "clinic_001",
                "active_chairs_occupied": 2,
                "waiting_patients_count": 3,
                "status": "OPERATIONAL",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    content = await backend_client.get_clinic_board_live_resource("clinic_001", reception_context)
    assert content["active_chairs_occupied"] == 2
    assert content["status"] == "OPERATIONAL"


def test_prompts_generation():
    class DummyPromptApp:
        def __init__(self):
            self.prompts = {}
        def prompt(self):
            def decorator(fn):
                self.prompts[fn.__name__] = fn
                return fn
            return decorator

    dummy_mcp = DummyPromptApp()
    register_prompts(dummy_mcp)

    assert "intake_booking_prompt" in dummy_mcp.prompts
    assert "disruption_briefing_prompt" in dummy_mcp.prompts

    intake_text = dummy_mcp.prompts["intake_booking_prompt"](
        patient_name="John Doe",
        symptoms="severe toothache",
    )
    assert "John Doe" in intake_text
    assert "severe toothache" in intake_text
    assert "check_feasible_slots" in intake_text
    assert "idempotency_key" in intake_text

    briefing_text = dummy_mcp.prompts["disruption_briefing_prompt"](
        proposal_id="prop_101",
        trigger_reason="Emergency patient inserted",
    )
    assert "prop_101" in briefing_text
    assert "Option 1" in briefing_text
    assert "Option 2" in briefing_text
    assert "Option 3" in briefing_text
    assert "approve_recovery_proposal" in briefing_text
