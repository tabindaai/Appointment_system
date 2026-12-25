"""Tests for Group D: Multi-Visit Journeys, Messaging & Analytics Tools."""

import pytest
import httpx
from dental_mcp.core.context import set_current_context
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.tools.analytics import (
    get_patient_treatment_journeys,
    send_approved_patient_notice,
    get_daily_operations_summary,
)


@pytest.mark.asyncio
async def test_get_patient_treatment_journeys_success(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/patients/pt_101/journeys" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "patient_id": "pt_101",
                "journeys": [
                    {
                        "journey_id": "jrn_rc_01",
                        "treatment_type": "Molar Endodontics (Root Canal)",
                        "status": "IN_PROGRESS",
                        "total_steps": 3,
                        "completed_steps": 1,
                        "steps": [
                            {
                                "step_number": 1,
                                "procedure_name": "Pulpectomy & Canal Shaping",
                                "status": "COMPLETED",
                                "appointment_id": "apt_11",
                                "completed_at": "2026-11-20T10:00:00Z",
                            },
                            {
                                "step_number": 2,
                                "procedure_name": "Obturation (Filling)",
                                "status": "SCHEDULED",
                                "appointment_id": "apt_12",
                                "completed_at": None,
                            },
                            {
                                "step_number": 3,
                                "procedure_name": "Permanent Crown Placement",
                                "status": "PENDING",
                                "appointment_id": None,
                                "completed_at": None,
                            },
                        ],
                        "recommended_follow_up_window": "Schedule step 3 within 14 days of step 2",
                    }
                ],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_patient_treatment_journeys(patient_id="pt_101")
    assert result["patient_id"] == "pt_101"
    assert len(result["journeys"]) == 1
    assert result["journeys"][0]["completed_steps"] == 1


@pytest.mark.asyncio
async def test_send_approved_patient_notice_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/notifications/send-approved-notice"
        return httpx.Response(
            status_code=200,
            json={
                "tracking_id": "msg_trk_9999",
                "appointment_id": "apt_777",
                "template_type": "DELAY_NOTICE",
                "channel": "WHATSAPP_BUSINESS",
                "delivery_status": "ENQUEUED",
                "enqueued_at": "2026-12-01T09:10:00Z",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await send_approved_patient_notice(
        appointment_id="apt_777",
        template_type="DELAY_NOTICE",
        idempotency_key="msg_idem_key_112233",
    )
    assert result["tracking_id"] == "msg_trk_9999"
    assert result["delivery_status"] == "ENQUEUED"


@pytest.mark.asyncio
async def test_send_approved_patient_notice_blocked_for_patient(patient_context):
    set_current_context(patient_context)
    result = await send_approved_patient_notice(
        appointment_id="apt_777",
        template_type="REMINDER",
        idempotency_key="msg_key_12345",
    )
    assert result["error_code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_get_daily_operations_summary_success(dentist_context):
    set_current_context(dentist_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/analytics/daily-summary"
        assert request.url.params["date"] == "2026-11-24"
        return httpx.Response(
            status_code=200,
            json={
                "date": "2026-11-24",
                "average_post_arrival_wait_minutes": 7.4,
                "on_time_start_rate_percent": 92.5,
                "chair_utilization_percent": 88.0,
                "unplanned_shift_overtime_minutes": 15,
                "no_show_count": 1,
                "cancellation_count": 2,
                "total_completed_appointments": 24,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_daily_operations_summary(date="2026-11-24")
    assert result["date"] == "2026-11-24"
    assert result["average_post_arrival_wait_minutes"] == 7.4
    assert result["on_time_start_rate_percent"] == 92.5
    assert result["total_completed_appointments"] == 24


@pytest.mark.asyncio
async def test_get_daily_operations_summary_blocked_for_patient(patient_context):
    set_current_context(patient_context)
    result = await get_daily_operations_summary(date="2026-11-24")
    assert result["error_code"] == "PERMISSION_DENIED"
