"""Tests for Group A: Clinic Info, Patient Lookup, Treatment Catalog, Capacity & Booking Tools."""

import json
import pytest
import httpx
from dental_mcp.core.context import set_current_context
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.tools.booking import (
    book_appointment,
    cancel_or_reschedule_request,
    check_feasible_slots,
    create_booking_request,
    get_clinic_info,
    get_treatment_catalog,
    lookup_or_register_patient,
)


@pytest.mark.asyncio
async def test_lookup_or_register_patient_success(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/patients/lookup-or-register"
        assert request.headers["X-Clinic-ID"] == "clinic_001"
        return httpx.Response(
            status_code=200,
            json={
                "patient_id": "pt_101",
                "phone": "+14155552671",
                "full_name": "Jane Doe",
                "is_new_registration": False,
                "active_treatment_journeys": [
                    {
                        "journey_id": "jrn_99",
                        "treatment_type": "Root Canal",
                        "current_session": 2,
                        "total_sessions": 3,
                        "status": "IN_PROGRESS",
                        "next_recommended_window": "Within 7 days",
                    }
                ],
                "upcoming_appointments": [],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await lookup_or_register_patient(phone="+14155552671")
    assert result["patient_id"] == "pt_101"
    assert result["is_new_registration"] is False
    assert len(result["active_treatment_journeys"]) == 1


@pytest.mark.asyncio
async def test_lookup_patient_cross_phone_blocked_for_patient_agent(patient_context):
    set_current_context(patient_context)
    result = await lookup_or_register_patient(phone="+14155559999")
    assert result["error_code"] == "CROSS_TENANT_PATIENT_ACCESS_BLOCKED"


@pytest.mark.asyncio
async def test_get_treatment_catalog_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/treatments/catalog"
        return httpx.Response(
            status_code=200,
            json={
                "procedures": [
                    {
                        "treatment_type_id": "proc_clean",
                        "name": "Standard Dental Cleaning",
                        "category": "Hygiene",
                        "duration_minutes": 45,
                        "multi_session": False,
                        "total_sessions": 1,
                    }
                ],
                "total_count": 1,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_treatment_catalog(category="Hygiene")
    assert result["total_count"] == 1
    assert result["procedures"][0]["name"] == "Standard Dental Cleaning"


@pytest.mark.asyncio
async def test_check_feasible_slots_success(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/capacity/feasible-slots"
        assert request.url.params["date"] == "2026-12-01"
        return httpx.Response(
            status_code=200,
            json={
                "date": "2026-12-01",
                "treatment_type_id": "proc_clean",
                "feasible_slots": [
                    {
                        "start_time": "2026-12-01T09:00:00Z",
                        "end_time": "2026-12-01T09:45:00Z",
                        "dentist_id": "dnt_1",
                        "dentist_name": "Dr. Sarah Adams",
                        "chair_id": "chr_1",
                        "chair_name": "Operatory 1",
                    }
                ],
                "remaining_capacity_minutes": 180,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await check_feasible_slots(
        date="2026-12-01",
        treatment_type_id="proc_clean",
        shift_preference="MORNING",
    )
    assert len(result["feasible_slots"]) == 1
    assert result["remaining_capacity_minutes"] == 180


@pytest.mark.asyncio
async def test_check_feasible_slots_invalid_date(patient_context):
    set_current_context(patient_context)
    result = await check_feasible_slots(date="01-12-2026", treatment_type_id="proc_clean")
    assert result["error_code"] == "VALIDATION_ERROR"
    assert "YYYY-MM-DD" in result["message"]


@pytest.mark.asyncio
async def test_book_appointment_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/appointments"
        body = request.read().decode()
        assert "idem_booking_key_12345" in body
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_777",
                "status": "CONFIRMED",
                "patient_id": "pt_101",
                "treatment_type_id": "proc_clean",
                "dentist_id": "dnt_1",
                "chair_id": "chr_1",
                "scheduled_start": "2026-12-01T09:00:00Z",
                "scheduled_end": "2026-12-01T09:45:00Z",
                "confirmation_status": "QUEUED_WHATSAPP",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await book_appointment(
        patient_id="pt_101",
        treatment_type_id="proc_clean",
        scheduled_start="2026-12-01T09:00:00Z",
        idempotency_key="idem_booking_key_12345",
    )
    assert result["appointment_id"] == "apt_777"
    assert result["status"] == "CONFIRMED"


@pytest.mark.asyncio
async def test_book_appointment_short_idempotency_key(reception_context):
    set_current_context(reception_context)
    result = await book_appointment(
        patient_id="pt_101",
        treatment_type_id="proc_clean",
        scheduled_start="2026-12-01T09:00:00Z",
        idempotency_key="short",  # < 8 chars
    )
    assert result["error_code"] == "VALIDATION_ERROR"
    assert "idempotency_key" in result["message"]


@pytest.mark.asyncio
async def test_book_appointment_blocked_for_patient_agent(patient_context):
    set_current_context(patient_context)
    result = await book_appointment(
        patient_id="pt_101",
        treatment_type_id="proc_clean",
        scheduled_start="2026-12-01T09:00:00Z",
    )
    assert result["error_code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_book_appointment_conflict_recovery_hints(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        return httpx.Response(
            status_code=409,
            json={
                "detail": "Selected slot overlaps with existing booking.",
                "feasible_alternatives": {
                    "next_slots": ["2026-12-01T10:00:00Z", "2026-12-01T11:15:00Z"]
                },
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await book_appointment(
        patient_id="pt_101",
        treatment_type_id="proc_clean",
        scheduled_start="2026-12-01T09:00:00Z",
        idempotency_key="idem_key_for_conflict_test",
    )
    assert result["error_code"] == "BOOKING_SLOT_CONFLICT"
    assert result["recovery_hints"]["next_slots"] == ["2026-12-01T10:00:00Z", "2026-12-01T11:15:00Z"]


@pytest.mark.asyncio
async def test_cancel_or_reschedule_success(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/appointments/apt_777/cancel-or-reschedule" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_777",
                "action": "CANCEL",
                "status": "CANCELLED",
                "reason": "Patient feeling unwell",
                "feasible_alternative_slots": None,
                "message": "Appointment cancelled. Slot freed for clinic queue.",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await cancel_or_reschedule_request(
        appointment_id="apt_777",
        action="CANCEL",
        reason="Patient feeling unwell",
    )
    assert result["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_cancel_blocked_for_patient_agent(patient_context):
    set_current_context(patient_context)
    backend_called = False

    def mock_handler(request: httpx.Request):
        nonlocal backend_called
        backend_called = True
        return httpx.Response(status_code=200, json={})

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await cancel_or_reschedule_request(
        appointment_id="apt_777",
        action="CANCEL",
        reason="Cannot make it",
    )
    assert result["error_code"] == "PERMISSION_DENIED"
    assert backend_called is False


@pytest.mark.asyncio
async def test_reschedule_allowed_for_patient_agent(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert "/api/v1/appointments/apt_777/cancel-or-reschedule" in request.url.path
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "apt_777",
                "action": "RESCHEDULE",
                "status": "CONFIRMED",
                "reason": "Need a later slot",
                "feasible_alternative_slots": [],
                "message": "Select an alternative slot to reschedule.",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await cancel_or_reschedule_request(
        appointment_id="apt_777",
        action="RESCHEDULE",
        reason="Need a later slot",
        preferred_new_date="2026-12-02",
    )
    assert result["action"] == "RESCHEDULE"
    assert result["status"] == "CONFIRMED"


@pytest.mark.asyncio
async def test_cancel_backend_403_maps_to_permission_denied(reception_context):
    set_current_context(reception_context)

    def mock_handler(request: httpx.Request):
        return httpx.Response(status_code=403, json={"detail": "Requires ADMIN or RECEPTION"})

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await cancel_or_reschedule_request(
        appointment_id="apt_777",
        action="CANCEL",
        reason="Patient requested",
    )
    assert result["error_code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_lookup_or_register_patient_flags_name_mismatch(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        return httpx.Response(
            status_code=200,
            json={
                "patient_id": "pt_101",
                "phone": "+14155552671",
                "full_name": "M U K A R A M A Mukarama",
                "is_new_registration": False,
                "active_treatment_journeys": [],
                "upcoming_appointments": [
                    {
                        "appointment_id": "apt_1",
                        "treatment_type": "RCT",
                        "scheduled_start": "2026-12-16T05:00:00+00:00",
                        "status": "CONFIRMED",
                    }
                ],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    mismatch = await lookup_or_register_patient(phone="+14155552671", full_name="Farheen")
    assert mismatch["name_mismatch"] is True
    assert mismatch["claimed_name"] == "Farheen"
    assert "Mukarama" in mismatch["verification_warning"]
    assert "10:30 AM IST" in mismatch["upcoming_appointments"][0]["scheduled_start_local"]

    partial_ok = await lookup_or_register_patient(phone="+14155552671", full_name="Mukarama")
    assert partial_ok["name_mismatch"] is False


@pytest.mark.asyncio
async def test_lookup_patient_invalid_phone_avoids_technical_jargon(patient_context):
    set_current_context(patient_context)
    result = await lookup_or_register_patient(phone="12")
    assert result["error_code"] == "VALIDATION_ERROR"
    assert "E.164" not in result["message"]


@pytest.mark.asyncio
async def test_get_treatment_catalog_normalizes_all_category(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert "category" not in request.url.params
        return httpx.Response(
            status_code=200,
            json={
                "procedures": [
                    {
                        "treatment_type_id": "proc_clean",
                        "name": "Scaling",
                        "category": "General",
                        "duration_minutes": 30,
                        "multi_session": False,
                        "total_sessions": 1,
                    }
                ],
                "total_count": 1,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_treatment_catalog(category="all")
    assert result["total_count"] == 1


@pytest.mark.asyncio
async def test_check_feasible_slots_formats_ist_local_times(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        return httpx.Response(
            status_code=200,
            json={
                "date": "2026-12-16",
                "treatment_type_id": "proc_rct",
                "feasible_slots": [
                    {
                        "start_time": "2026-12-16T05:00:00+00:00",
                        "end_time": "2026-12-16T05:45:00+00:00",
                        "dentist_id": "dnt_1",
                        "dentist_name": "Dr. Ayesha",
                        "chair_id": "chr_1",
                        "chair_name": "Chair 1",
                    }
                ],
                "remaining_capacity_minutes": 90,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await check_feasible_slots(date="2026-12-16", treatment_type_id="proc_rct")
    slot = result["feasible_slots"][0]
    assert result["timezone"] == "Asia/Kolkata"
    assert slot["start_time_local"].startswith("10:30 AM IST")
    assert slot["end_time_local"] == "11:15 AM IST"
    assert "10:30 AM IST - 11:15 AM IST" in slot["display_label"]


@pytest.mark.asyncio
async def test_book_appointment_auto_generates_idempotency_key_and_booking_ref(reception_context):
    set_current_context(reception_context)
    seen_keys = []

    def mock_handler(request: httpx.Request):
        body = json.loads(request.read().decode())
        seen_keys.append(body["idempotency_key"])
        return httpx.Response(
            status_code=200,
            json={
                "appointment_id": "5092b887-99ca-494d-8651-9b41d7c2473a",
                "status": "CONFIRMED",
                "patient_id": "pt_101",
                "treatment_type_id": "proc_rct",
                "scheduled_start": "2026-12-16T06:15:00+00:00",
                "scheduled_end": "2026-12-16T07:00:00+00:00",
                "confirmation_status": "QUEUED_WHATSAPP",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    res1 = await book_appointment(
        patient_id="pt_101",
        treatment_type_id="proc_rct",
        scheduled_start="2026-12-16T06:15:00+00:00",
    )
    res2 = await book_appointment(
        patient_id="pt_101",
        treatment_type_id="proc_rct",
        scheduled_start="2026-12-16T06:15:00+00:00",
    )
    assert seen_keys[0].startswith("mcp_book_")
    assert seen_keys[0] == seen_keys[1]
    assert res1["booking_ref"] == "5092B887"
    assert res1["scheduled_start_local"].startswith("11:45 AM IST")


@pytest.mark.asyncio
async def test_create_booking_request_success_and_error_mapping(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/booking-requests"
        body = json.loads(request.read().decode())
        assert body["idempotency_key"].startswith("mcp_req_")
        return httpx.Response(
            status_code=200,
            json={
                "id": "b1f62e10-aaaa-4444-bbbb-1234567890ab",
                "status": "PENDING",
                "patient_id": "pt_101",
                "patient_name": "Farheen",
                "treatment_type_id": "proc_rct",
                "requested_start": "2026-12-16T05:00:00+00:00",
                "expires_at": "2026-12-17T05:00:00+00:00",
                "source": "VOICE",
                "identity_check": "NAME_MATCHED",
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await create_booking_request(
        patient_id="pt_101",
        treatment_type_id="proc_rct",
        scheduled_start="2026-12-16T05:00:00+00:00",
        notes="Caller prefers morning slot",
    )
    assert result["request_id"] == "b1f62e10-aaaa-4444-bbbb-1234567890ab"
    assert result["booking_ref"] == "B1F62E10"
    assert result["status"] == "PENDING"
    assert result["requested_start_local"].startswith("10:30 AM IST")

    backend_client.set_transport(
        httpx.MockTransport(lambda _r: httpx.Response(status_code=429, json={"detail": "Too many pending"}))
    )
    limited = await create_booking_request(
        patient_id="pt_101",
        treatment_type_id="proc_rct",
        scheduled_start="2026-12-16T05:00:00+00:00",
    )
    assert limited["error_code"] == "RATE_LIMIT_EXCEEDED"


@pytest.mark.asyncio
async def test_get_clinic_info_success(patient_context):
    set_current_context(patient_context)

    def mock_handler(request: httpx.Request):
        assert request.url.path == "/api/v1/clinics/clinic_001/config/shifts"
        return httpx.Response(
            status_code=200,
            json={
                "clinic_id": "clinic_001",
                "shifts": [{"shift_id": "s1", "name": "Morning", "start_time": "10:00", "end_time": "14:00"}],
                "active_dentists": ["Dr. Sarah"],
                "total_chairs": 2,
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_clinic_info()
    assert result["clinic_id"] == "clinic_001"
    assert result["timezone"] == "Asia/Kolkata"
    assert result["total_chairs"] == 2
    assert len(result["shifts"]) == 1
    assert result["blocked_slots"] == []


@pytest.mark.asyncio
async def test_cancel_or_reschedule_forwards_new_start_time_and_ist_local(monkeypatch):
    import json
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.mcp_surface.tools.booking import cancel_or_reschedule_request

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_sync_001",
        )
    )

    captured_payload = {}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/config/shifts"):
            return httpx.Response(
                200,
                json={
                    "clinic_id": "clinic_001",
                    "timezone": "Asia/Kolkata",
                    "total_chairs": 2,
                    "shifts": [],
                    "blocked_slots": [],
                },
            )
        if request.url.path.endswith("/cancel-or-reschedule"):
            captured_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "appointment_id": "apt_101",
                    "booking_ref": "APT-0101",
                    "action": "RESCHEDULE",
                    "status": "RESCHEDULED",
                    "reason": "Caller wants afternoon",
                    "feasible_alternative_slots": None,
                    "message": "Appointment moved to 2026-04-20T10:00:00+00:00.",
                },
            )
        return httpx.Response(404, json={"detail": "Not found"})

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await cancel_or_reschedule_request(
        appointment_id="apt_101",
        action="RESCHEDULE",
        reason="Caller wants afternoon",
        new_start_time="2026-04-20T15:30:00+05:30",
    )
    assert captured_payload["action"] == "RESCHEDULE"
    assert captured_payload["new_start_time"] == "2026-04-20T15:30:00+05:30"
    assert result["booking_ref"] == "APT-0101"
    assert result["timezone"] == "Asia/Kolkata"
    assert result["new_start_time"] is not None
    assert "3:30 PM IST" in result["new_start_time_local"]
    assert "3:30 PM IST" in result["message"]


@pytest.mark.asyncio
async def test_cancel_or_reschedule_rejects_new_start_time_on_cancel(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.mcp_surface.tools.booking import cancel_or_reschedule_request

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="rec_001",
            role=UserRole.RECEPTION,
            call_session_id="call_sync_002",
        )
    )
    result = await cancel_or_reschedule_request(
        appointment_id="apt_101",
        action="CANCEL",
        reason="Patient requested cancel",
        new_start_time="2026-04-20T15:30:00+05:30",
    )
    assert result["error_code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_cancel_or_reschedule_conflict_maps_to_booking_slot_conflict(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.mcp_surface.tools.booking import cancel_or_reschedule_request

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_sync_003",
        )
    )

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/config/shifts"):
            return httpx.Response(
                200,
                json={
                    "clinic_id": "clinic_001",
                    "timezone": "Asia/Kolkata",
                    "total_chairs": 2,
                    "shifts": [],
                },
            )
        if request.url.path.endswith("/cancel-or-reschedule"):
            return httpx.Response(
                409,
                json={
                    "detail": "Requested slot conflicts with blocked time",
                    "feasible_alternatives": {
                        "feasible_slots": [
                            {"start_time": "2026-04-20T11:00:00+00:00", "end_time": "2026-04-20T11:30:00+00:00"}
                        ]
                    },
                },
            )
        return httpx.Response(404, json={"detail": "Not found"})

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await cancel_or_reschedule_request(
        appointment_id="apt_101",
        action="RESCHEDULE",
        reason="Conflict slot check",
        new_start_time="2026-04-20T16:00:00+05:30",
    )
    assert result["error_code"] == "BOOKING_SLOT_CONFLICT"
    assert "feasible_slots" in result["recovery_hints"]


@pytest.mark.asyncio
async def test_get_clinic_info_forwards_blocked_slots(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_sync_004",
        )
    )

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "clinic_id": "clinic_001",
                "timezone": "Asia/Kolkata",
                "total_chairs": 2,
                "shifts": [{"day_of_week": "MONDAY", "start_time": "09:00", "end_time": "17:00"}],
                "blocked_slots": [
                    {
                        "id": "blk_1",
                        "start_at": "2026-04-20T07:30:00+00:00",
                        "end_at": "2026-04-20T08:30:00+00:00",
                        "reason": "Lunch Break",
                    }
                ],
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_clinic_info()
    assert len(result["blocked_slots"]) == 1
    assert result["blocked_slots"][0]["reason"] == "Lunch Break"


@pytest.mark.asyncio
async def test_live_catalog_and_slots_reflect_admin_updates_without_stale_cache(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.mcp_surface.tools.booking import check_feasible_slots, get_treatment_catalog

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_sync_005",
        )
    )

    state = {"duration": 60, "unblocked": False}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/config/shifts"):
            return httpx.Response(
                200,
                json={"clinic_id": "clinic_001", "timezone": "Asia/Kolkata", "total_chairs": 2, "shifts": [], "blocked_slots": []},
            )
        if path.endswith("/treatments/catalog"):
            return httpx.Response(
                200,
                json={
                    "procedures": [
                        {
                            "treatment_type_id": "trt_001",
                            "name": "Scaling",
                            "category": "Hygiene",
                            "duration_minutes": state["duration"],
                            "multi_session": False,
                            "total_sessions": 1,
                        }
                    ],
                    "total_count": 1,
                },
            )
        if path.endswith("/capacity/feasible-slots"):
            slots = [
                {
                    "start_time": "2026-04-20T04:30:00+00:00",
                    "end_time": "2026-04-20T05:30:00+00:00",
                    "dentist_id": "doc_1",
                    "dentist_name": "Dr. Mehta",
                    "chair_id": "chair_1",
                    "chair_name": "Chair 1",
                }
            ]
            if state["unblocked"]:
                slots.append(
                    {
                        "start_time": "2026-04-20T08:30:00+00:00",
                        "end_time": "2026-04-20T09:15:00+00:00",
                        "dentist_id": "doc_1",
                        "dentist_name": "Dr. Mehta",
                        "chair_id": "chair_1",
                        "chair_name": "Chair 1",
                    }
                )
            return httpx.Response(
                200,
                json={
                    "date": "2026-04-20",
                    "treatment_type_id": "trt_001",
                    "feasible_slots": slots,
                    "remaining_capacity_minutes": 180,
                },
            )
        return httpx.Response(404, json={"detail": "Not found"})

    backend_client.set_transport(httpx.MockTransport(mock_handler))

    cat1 = await get_treatment_catalog()
    slots1 = await check_feasible_slots(treatment_type_id="trt_001", date="2026-04-20")
    assert cat1["procedures"][0]["duration_minutes"] == 60
    assert len(slots1["feasible_slots"]) == 1

    # Simulate Admin changing duration from 60 -> 45 and unblocking afternoon slot
    state["duration"] = 45
    state["unblocked"] = True

    cat2 = await get_treatment_catalog()
    slots2 = await check_feasible_slots(treatment_type_id="trt_001", date="2026-04-20")
    assert cat2["procedures"][0]["duration_minutes"] == 45
    assert len(slots2["feasible_slots"]) == 2
    assert "2:00 PM IST" in slots2["feasible_slots"][1]["start_time_local"]


@pytest.mark.asyncio
async def test_lookup_or_register_patient_flags_repeat_no_shows(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.data.mock_store import clinical_store

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_policy_001",
        )
    )

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/lookup-or-register"):
            return httpx.Response(
                200,
                json={
                    "patient_id": "pt_noshow_1",
                    "phone": "+919876543210",
                    "full_name": "Aarav Sharma",
                    "is_new_registration": False,
                    "no_show_count": 3,
                    "active_treatment_journeys": [],
                    "upcoming_appointments": [],
                },
            )
        return httpx.Response(404, json={"detail": "Not found"})

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await lookup_or_register_patient(phone="+919876543210", full_name="Aarav Sharma")
    assert result["patient_id"] == "pt_noshow_1"
    assert result["no_show_count"] == 3
    assert result["high_no_show_risk"] is True
    assert "Repeat no-show alert" in result["policy_warning"]

    # Verify local store counts NO_SHOW appointments and flags softly at threshold 2 without blocking
    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    backend_client.set_transport(None)
    clinical_store.appointments["apt_ns_1"] = {
        "appointment_id": "apt_ns_1",
        "patient_id": "pt_demo_001",
        "treatment_type_id": "proc_clean",
        "scheduled_start": "2026-04-01T10:00:00Z",
        "status": "NO_SHOW",
    }
    clinical_store.appointments["apt_ns_2"] = {
        "appointment_id": "apt_ns_2",
        "patient_id": "pt_demo_001",
        "treatment_type_id": "proc_clean",
        "scheduled_start": "2026-04-05T10:00:00Z",
        "status": "NO_SHOW",
    }
    try:
        local_res = await lookup_or_register_patient(phone="+14155552671", full_name="Sarah Connor")
        assert local_res["no_show_count"] >= 2
        assert local_res["high_no_show_risk"] is True
        assert local_res["policy_warning"] is not None
    finally:
        clinical_store.appointments.pop("apt_ns_1", None)
        clinical_store.appointments.pop("apt_ns_2", None)


@pytest.mark.asyncio
async def test_cancel_or_reschedule_notice_window_and_reschedule_limit_policies(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.data.mock_store import clinical_store
    from dental_mcp.mcp_surface.tools.booking import cancel_or_reschedule_request

    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    backend_client.set_transport(None)

    soon_start = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    later_slot = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    far_start = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()

    clinical_store.appointments["apt_soon"] = {
        "appointment_id": "apt_soon",
        "patient_id": "pt_demo_001",
        "treatment_type_id": "proc_clean",
        "scheduled_start": soon_start,
        "scheduled_end": soon_start,
        "reschedule_count": 0,
        "status": "CONFIRMED",
    }
    clinical_store.appointments["apt_capped"] = {
        "appointment_id": "apt_capped",
        "patient_id": "pt_demo_001",
        "treatment_type_id": "proc_clean",
        "scheduled_start": far_start,
        "scheduled_end": far_start,
        "reschedule_count": 2,
        "status": "CONFIRMED",
    }
    try:
        # 1. PATIENT_AGENT blocked inside 4h reschedule notice window
        set_current_context(
            RequestContext(
                clinic_id="clinic_dev_001",
                user_id="agent_001",
                role=UserRole.PATIENT_AGENT,
                call_session_id="call_policy_002",
            )
        )
        blocked_late = await cancel_or_reschedule_request(
            appointment_id="apt_soon",
            action="RESCHEDULE",
            reason="Running late",
            new_start_time=later_slot,
        )
        assert blocked_late["error_code"] == "POLICY_VIOLATION"

        # 2. PATIENT_AGENT blocked once max_reschedules_per_booking (2) is reached
        blocked_cap = await cancel_or_reschedule_request(
            appointment_id="apt_capped",
            action="RESCHEDULE",
            reason="Another date change",
            new_start_time=later_slot,
        )
        assert blocked_cap["error_code"] == "POLICY_VIOLATION"

        # 3. RECEPTION can override late reschedule and receives late_change notice
        set_current_context(
            RequestContext(
                clinic_id="clinic_dev_001",
                user_id="rec_001",
                role=UserRole.RECEPTION,
                call_session_id="call_policy_003",
            )
        )
        staff_override = await cancel_or_reschedule_request(
            appointment_id="apt_soon",
            action="RESCHEDULE",
            reason="Front desk approved move",
            new_start_time=later_slot,
        )
        assert staff_override["status"] == "CONFIRMED"
        assert staff_override["late_change"] is True
        assert "Late reschedule notice" in staff_override["policy_notice"]

        # 4. RECEPTION late cancellation flags late_change notice
        clinical_store.appointments["apt_soon"]["scheduled_start"] = soon_start
        late_cancel = await cancel_or_reschedule_request(
            appointment_id="apt_soon",
            action="CANCEL",
            reason="Patient unable to make it",
        )
        assert late_cancel["status"] == "CANCELLED"
        assert late_cancel["late_change"] is True
        assert "Late cancellation notice" in late_cancel["policy_notice"]
    finally:
        clinical_store.appointments.pop("apt_soon", None)
        clinical_store.appointments.pop("apt_capped", None)


@pytest.mark.asyncio
async def test_get_clinic_info_returns_policies(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context

    monkeypatch.setattr(settings, "use_local_clinical_store", False)
    set_current_context(
        RequestContext(
            clinic_id="clinic_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_policy_004",
        )
    )

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "clinic_id": "clinic_001",
                "timezone": "Asia/Kolkata",
                "total_chairs": 2,
                "shifts": [],
                "blocked_slots": [],
                "policies": {
                    "min_cancel_notice_hours": 6,
                    "min_reschedule_notice_hours": 6,
                    "max_reschedules_per_booking": 3,
                    "late_arrival_grace_minutes": 10,
                    "no_show_warning_threshold": 2,
                },
            },
        )

    backend_client.set_transport(httpx.MockTransport(mock_handler))
    result = await get_clinic_info()
    assert result["policies"]["min_reschedule_notice_hours"] == 6
    assert result["policies"]["late_arrival_grace_minutes"] == 10


@pytest.mark.asyncio
async def test_booking_tools_include_patient_policy_summary_without_no_show_disclosure(monkeypatch):
    from dental_mcp.core.config import UserRole, settings
    from dental_mcp.core.context import RequestContext, set_current_context
    from dental_mcp.data.mock_store import clinical_store
    from dental_mcp.mcp_surface.tools.booking import book_appointment, create_booking_request

    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    backend_client.set_transport(None)
    set_current_context(
        RequestContext(
            clinic_id="clinic_dev_001",
            user_id="agent_001",
            role=UserRole.PATIENT_AGENT,
            call_session_id="call_policy_summary_01",
        )
    )

    try:
        req_res = await create_booking_request(
            patient_id="pt_demo_001",
            treatment_type_id="proc_clean",
            scheduled_start="2026-12-28T05:00:00+00:00",
        )
        assert "4 hours' notice" in req_res["policy_summary"]
        assert "up to 2 reschedules" in req_res["policy_summary"]
        assert "15-minute late-arrival grace period" in req_res["policy_summary"]
        assert "no-show" not in req_res["policy_summary"].lower()

        set_current_context(
            RequestContext(
                clinic_id="clinic_dev_001",
                user_id="rec_001",
                role=UserRole.RECEPTION,
                call_session_id="call_policy_summary_02",
            )
        )
        book_res = await book_appointment(
            patient_id="pt_demo_001",
            treatment_type_id="proc_clean",
            scheduled_start="2026-12-29T05:00:00+00:00",
        )
        assert "4 hours' notice" in book_res["policy_summary"]
        assert "15-minute late-arrival grace period" in book_res["policy_summary"]
        assert "no-show" not in book_res["policy_summary"].lower()
    finally:
        clinical_store.booking_requests.clear()
        clinical_store.appointments.clear()
