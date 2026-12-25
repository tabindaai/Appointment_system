"""Tests for Group C: Emergency Triage & Human-in-the-Loop Schedule Recovery Tools."""

import pytest
import httpx
from dental_mcp.core.context import set_current_context
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.tools.recovery import (
    simulate_emergency_triage,
    insert_emergency_visit,
    get_pending_recovery_proposals,
    approve_recovery_proposal,
)


@pytest.mark.asyncio
async def test_simulate_emergency_triage_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/recovery/simulate-triage"
        return httpx.Response(
            status_code=200,
            json={
                "patient_id": "pt_emg_1",
                "earliest_chair_insertion_time": "2026-12-01T10:15:00Z",
                "buffer_consumed_minutes": 20,
                "displaced_downstream_patients_count": 1,
                "net_shift_overtime_minutes": 5,
                "proposal_summary": "Can insert into Chair 1. Buffer absorbs 15m; shifts Patient Mark by +5m.",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await simulate_emergency_triage(
        patient_id="pt_emg_1",
        clinical_note="Acute facial swelling and throbbing pain",
        est_duration_min=20,
    )
    assert result["patient_id"] == "pt_emg_1"
    assert result["buffer_consumed_minutes"] == 20
    assert result["displaced_downstream_patients_count"] == 1


@pytest.mark.asyncio
async def test_insert_emergency_requires_staff_confirmation(dentist_context):
    set_current_context(dentist_context)
    result = await insert_emergency_visit(
        patient_id="pt_emg_1",
        clinical_note="Severe pulpitis",
        est_duration_min=20,
        confirmed_by_staff=False,
    )
    assert result["error_code"] == "STAFF_CONFIRMATION_REQUIRED"


@pytest.mark.asyncio
async def test_insert_emergency_visit_success(dentist_context):
    set_current_context(dentist_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/recovery/insert-emergency"
        return httpx.Response(
            status_code=200,
            json={
                "emergency_appointment_id": "apt_emg_888",
                "inserted_at": "2026-12-01T10:15:00Z",
                "chair_id": "chr_1",
                "pending_proposal_id": "prop_909",
                "displaced_appointments": ["apt_779"],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await insert_emergency_visit(
        patient_id="pt_emg_1",
        clinical_note="Severe pulpitis",
        est_duration_min=20,
        confirmed_by_staff=True,
    )
    assert result["emergency_appointment_id"] == "apt_emg_888"
    assert result["pending_proposal_id"] == "prop_909"


@pytest.mark.asyncio
async def test_get_pending_recovery_proposals_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/recovery/proposals"
        return httpx.Response(
            status_code=200,
            json={
                "proposals": [
                    {
                        "proposal_id": "prop_909",
                        "trigger_reason": "Emergency Insertion pt_emg_1",
                        "shift_id": "shf_1",
                        "created_at": "2026-12-01T10:16:00Z",
                        "options": [
                            {
                                "option_id": "opt_absorb",
                                "strategy": "Absorb via Buffer",
                                "impact_summary": "Zero patient delays",
                                "displaced_count": 0,
                                "net_overtime_minutes": 0,
                            },
                            {
                                "option_id": "opt_shift_15",
                                "strategy": "Shift Downstream Arrivals +15m",
                                "impact_summary": "Shift 2 patients by +15 min",
                                "displaced_count": 2,
                                "net_overtime_minutes": 10,
                            },
                        ],
                    }
                ],
                "total_pending": 1,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_pending_recovery_proposals()
    assert result["total_pending"] == 1
    assert len(result["proposals"][0]["options"]) == 2


@pytest.mark.asyncio
async def test_approve_recovery_proposal_human_in_the_loop_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/recovery/proposals/prop_909/approve" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "proposal_id": "prop_909",
                "status": "APPROVED",
                "selected_option": "Shift Downstream Arrivals +15m",
                "modified_appointments_count": 2,
                "notifications_enqueued": 2,
                "audit_log_id": "audit_rec_4567",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await approve_recovery_proposal(
        proposal_id="prop_909",
        selected_option_id="opt_shift_15",
        send_notifications=True,
    )
    assert result["status"] == "APPROVED"
    assert result["audit_log_id"] == "audit_rec_4567"


@pytest.mark.asyncio
async def test_approve_recovery_proposal_denied_for_dentist_and_patient(dentist_context, patient_context):
    set_current_context(dentist_context)
    result = await approve_recovery_proposal(proposal_id="prop_909", selected_option_id="opt_1")
    assert result["error_code"] == "PERMISSION_DENIED"

    set_current_context(patient_context)
    result = await approve_recovery_proposal(proposal_id="prop_909", selected_option_id="opt_1")
    assert result["error_code"] == "PERMISSION_DENIED"
