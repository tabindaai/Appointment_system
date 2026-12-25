"""Tests for Group B: Live Clinic Floor & Chairside Operations Tools."""

import pytest
import httpx
from dental_mcp.core.context import set_current_context
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.tools.live_ops import (
    get_live_clinic_board,
    add_walk_in_patient,
    update_appointment_status,
    report_patient_running_late,
    extend_active_treatment,
)


@pytest.mark.asyncio
async def test_get_live_clinic_board_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/operations/live-board"
        return httpx.Response(
            status_code=200,
            json={
                "shift_id": "shf_morning_1",
                "capacity_bar": {
                    "total_minutes": 480,
                    "booked_minutes": 360,
                    "buffer_minutes": 60,
                    "free_minutes": 60,
                    "utilization_percentage": 75.0,
                },
                "active_chairs": [
                    {
                        "chair_id": "chr_1",
                        "chair_name": "Operatory 1",
                        "dentist_name": "Dr. Sarah Adams",
                        "is_occupied": True,
                        "current_patient_id": "pt_101",
                        "active_treatment": "Root Canal",
                        "remaining_treatment_minutes": 25,
                    }
                ],
                "waiting_queue": [],
                "pending_recovery_alerts": [],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_live_clinic_board()
    assert result["shift_id"] == "shf_morning_1"
    assert result["capacity_bar"]["utilization_percentage"] == 75.0
    assert len(result["active_chairs"]) == 1


@pytest.mark.asyncio
async def test_get_live_clinic_board_blocked_for_patient(patient_context):
    set_current_context(patient_context)
    result = await get_live_clinic_board()
    assert result["error_code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_add_walk_in_patient_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/operations/walk-in"
        return httpx.Response(
            status_code=200,
            json={
                "walk_in_id": "wlk_505",
                "patient_id": "pt_999",
                "estimated_start_time": "2026-12-01T11:30:00Z",
                "assigned_chair_id": "chr_2",
                "shift_overflow_risk": True,
                "warning_message": "Walk-in intake risks overflowing shift buffer by 10 minutes.",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await add_walk_in_patient(
        patient_id="pt_999",
        treatment_type_id="proc_fill",
        urgency="PRIORITY",
    )
    assert result["walk_in_id"] == "wlk_505"
    assert result["shift_overflow_risk"] is True


@pytest.mark.asyncio
async def test_update_appointment_status_success(dentist_context):
    set_current_context(dentist_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/appointments/apt_777/status" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_777",
                "previous_status": "WAITING",
                "current_status": "IN_TREATMENT",
                "recorded_timestamp": "2026-12-01T09:05:00Z",
                "chair_id": "chr_1",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await update_appointment_status(
        appointment_id="apt_777",
        new_status="IN_TREATMENT",
    )
    assert result["current_status"] == "IN_TREATMENT"


@pytest.mark.asyncio
async def test_report_patient_running_late_success(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/appointments/apt_777/running-late" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_777",
                "delay_logged_minutes": 15,
                "adjusted_expected_arrival": "2026-12-01T09:15:00Z",
                "swap_recommendation": {
                    "recommended_swap_appointment_id": "apt_778",
                    "earlier_patient_name": "Bob Taylor",
                    "time_gain_minutes": 15,
                    "message": "Bob Taylor has arrived early and can swap into Chair 1.",
                },
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await report_patient_running_late(
        appointment_id="apt_777",
        expected_delay_minutes=15,
    )
    assert result["delay_logged_minutes"] == 15
    assert result["swap_recommendation"]["time_gain_minutes"] == 15


@pytest.mark.asyncio
async def test_extend_active_treatment_success(dentist_context):
    set_current_context(dentist_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/appointments/apt_777/extend-treatment" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_777",
                "extended_by_minutes": 15,
                "new_expected_end_time": "2026-12-01T10:00:00Z",
                "solver_triggered": True,
                "conflicts_detected": 1,
                "message": "Treatment extended. Schedule recovery proposal generated for downstream slot.",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await extend_active_treatment(
        appointment_id="apt_777",
        extra_minutes=15,
        reason="Complex root canal canal calcification",
    )
    assert result["extended_by_minutes"] == 15
    assert result["solver_triggered"] is True


@pytest.mark.asyncio
async def test_report_patient_running_late_grace_period_policy(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_888",
                "delay_logged_minutes": 25,
                "adjusted_expected_arrival": "2026-12-01T09:25:00Z",
                "swap_recommendation": None,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    exceeded = await report_patient_running_late(
        appointment_id="apt_888",
        expected_delay_minutes=25,
    )
    assert exceeded["grace_period_minutes"] == 15
    assert exceeded["within_grace_period"] is False
    assert "grace period" in exceeded["policy_warning"]


@pytest.mark.asyncio
async def test_update_appointment_status_arrived_grace_policy(monkeypatch, reception_context):
    from datetime import datetime, timedelta, timezone
    from dental_mcp.core.config import settings
    from dental_mcp.data.mock_store import clinical_store

    set_current_context(reception_context)
    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    backend_client.set_transport(None)

    start_ts = (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat()
    clinical_store.appointments["apt_late_arrived"] = {
        "appointment_id": "apt_late_arrived",
        "patient_id": "pt_demo_001",
        "treatment_type_id": "proc_clean",
        "scheduled_start": start_ts,
        "scheduled_end": start_ts,
        "status": "WAITING",
    }
    try:
        res = await update_appointment_status(
            appointment_id="apt_late_arrived",
            new_status="ARRIVED",
            actual_timestamp=datetime.now(timezone.utc).isoformat(),
        )
        assert res["current_status"] == "ARRIVED"
        assert res["grace_period_minutes"] == 15
        assert res["within_grace_period"] is False
        assert "grace" in res["policy_warning"]
    finally:
        clinical_store.appointments.pop("apt_late_arrived", None)
