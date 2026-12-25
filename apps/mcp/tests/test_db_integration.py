"""Tests for PostgreSQL (`company_db`) integration, audit logging, and graceful fallback."""

from unittest.mock import AsyncMock
import uuid
import pytest

from dental_mcp.core.config import UserRole, settings
from dental_mcp.core.context import RequestContext, set_current_context
from dental_mcp.data.db import db_client, parse_uuid
from dental_mcp.data.gateway import backend_client
from dental_mcp.mcp_surface.tools.analytics import (
    get_daily_operations_summary,
    get_patient_treatment_journeys,
)
from dental_mcp.mcp_surface.tools.booking import book_appointment, get_treatment_catalog
from dental_mcp.mcp_surface.tools.live_ops import get_live_clinic_board
from dental_mcp.mcp_surface.tools.recovery import get_pending_recovery_proposals


def test_parse_uuid_handles_valid_and_dev_ids():
    valid = str(uuid.uuid4())
    assert parse_uuid(valid) == uuid.UUID(valid)
    assert parse_uuid("clinic_001") is None
    assert parse_uuid(None) is None
    assert parse_uuid("") is None


def test_db_client_disabled_without_database_url(monkeypatch):
    monkeypatch.setattr(settings, "mcp_database_url", "")
    assert db_client.is_enabled() is False
    ctx = RequestContext(
        clinic_id=str(uuid.uuid4()),
        user_id="usr_1",
        role=UserRole.ADMIN,
    )
    assert db_client.should_read_from_db(ctx) is False
    assert db_client.should_audit(ctx) is False


def test_db_client_skips_non_uuid_clinic(monkeypatch):
    monkeypatch.setattr(settings, "mcp_database_url", "postgresql+asyncpg://mcp_svc:pw@localhost:6432/shared_db")
    monkeypatch.setattr(settings, "use_db_reads", True)
    monkeypatch.setattr(settings, "use_db_audit_logs", True)

    dev_ctx = RequestContext(clinic_id="clinic_001", user_id="usr_1", role=UserRole.ADMIN)
    uuid_ctx = RequestContext(clinic_id=str(uuid.uuid4()), user_id="usr_1", role=UserRole.ADMIN)

    assert db_client.should_read_from_db(dev_ctx) is False
    assert db_client.should_audit(dev_ctx) is False

    # Only expected True when company_db is importable in the environment
    expected = db_client.is_enabled()
    assert db_client.should_read_from_db(uuid_ctx) is expected
    assert db_client.should_audit(uuid_ctx) is expected


@pytest.mark.asyncio
async def test_backend_client_reads_from_db_and_logs_audit(monkeypatch):
    clinic_uuid = str(uuid.uuid4())
    ctx = RequestContext(clinic_id=clinic_uuid, user_id="staff_1", role=UserRole.ADMIN)
    set_current_context(ctx)

    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    monkeypatch.setattr(db_client, "should_read_from_db", lambda context, clinic_id=None: True)
    audit_mock = AsyncMock()
    monkeypatch.setattr(db_client, "log_tool_audit", audit_mock)

    monkeypatch.setattr(
        db_client,
        "get_treatment_catalog",
        AsyncMock(
            return_value={
                "procedures": [
                    {
                        "treatment_type_id": str(uuid.uuid4()),
                        "name": "Root Canal Treatment (RCT)",
                        "category": "RCT",
                        "duration_minutes": 45,
                        "multi_session": True,
                        "total_sessions": 3,
                        "description": None,
                    }
                ],
                "total_count": 1,
            }
        ),
    )

    result = await get_treatment_catalog(category="RCT")
    assert result["total_count"] == 1
    assert result["procedures"][0]["name"] == "Root Canal Treatment (RCT)"

    audit_mock.assert_awaited_once()
    audit_kwargs = audit_mock.await_args.kwargs
    assert audit_kwargs["tool_name"] == "get_treatment_catalog"
    assert audit_kwargs["status"] == "SUCCESS"
    assert audit_kwargs["context"].clinic_id == clinic_uuid


@pytest.mark.asyncio
async def test_backend_client_routes_other_reads_and_resources_to_db(monkeypatch):
    clinic_uuid = str(uuid.uuid4())
    ctx = RequestContext(clinic_id=clinic_uuid, user_id="staff_1", role=UserRole.ADMIN)
    set_current_context(ctx)

    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    monkeypatch.setattr(db_client, "should_read_from_db", lambda context, clinic_id=None: True)
    audit_mock = AsyncMock()
    monkeypatch.setattr(db_client, "log_tool_audit", audit_mock)

    monkeypatch.setattr(
        db_client,
        "get_live_clinic_board",
        AsyncMock(
            return_value={
                "shift_id": str(uuid.uuid4()),
                "capacity_bar": {
                    "total_minutes": 180,
                    "booked_minutes": 45,
                    "buffer_minutes": 15,
                    "free_minutes": 120,
                    "utilization_percentage": 25.0,
                },
                "active_chairs": [],
                "waiting_queue": [],
                "pending_recovery_alerts": [],
            }
        ),
    )
    monkeypatch.setattr(
        db_client,
        "get_pending_recovery_proposals",
        AsyncMock(return_value={"proposals": [], "total_pending": 0}),
    )
    monkeypatch.setattr(
        db_client,
        "get_daily_operations_summary",
        AsyncMock(
            return_value={
                "date": "2026-11-28",
                "average_post_arrival_wait_minutes": 4.0,
                "on_time_start_rate_percent": 100.0,
                "chair_utilization_percent": 50.0,
                "unplanned_shift_overtime_minutes": 0,
                "no_show_count": 0,
                "cancellation_count": 0,
                "total_completed_appointments": 2,
            }
        ),
    )
    monkeypatch.setattr(
        db_client,
        "get_clinic_shifts_config",
        AsyncMock(return_value={"clinic_id": clinic_uuid, "shifts": [], "active_dentists": [], "total_chairs": 2}),
    )

    board = await get_live_clinic_board()
    assert board["capacity_bar"]["total_minutes"] == 180

    proposals = await get_pending_recovery_proposals()
    assert proposals["total_pending"] == 0

    summary = await get_daily_operations_summary(date="2026-11-28")
    assert summary["total_completed_appointments"] == 2

    shifts_res = await backend_client.get_clinic_shifts_config(clinic_uuid, ctx)
    assert shifts_res["total_chairs"] == 2
    assert audit_mock.await_count == 3


@pytest.mark.asyncio
async def test_journeys_falls_back_to_clinical_store_for_non_uuid_patient(monkeypatch):
    clinic_uuid = str(uuid.uuid4())
    ctx = RequestContext(clinic_id=clinic_uuid, user_id="staff_1", role=UserRole.ADMIN)
    set_current_context(ctx)

    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    monkeypatch.setattr(db_client, "should_read_from_db", lambda context, clinic_id=None: True)
    monkeypatch.setattr(db_client, "get_patient_treatment_journeys", AsyncMock(return_value=None))
    audit_mock = AsyncMock()
    monkeypatch.setattr(db_client, "log_tool_audit", audit_mock)

    result = await get_patient_treatment_journeys(patient_id="pt_demo_001")
    assert result["patient_id"] == "pt_demo_001"
    assert len(result["journeys"]) == 1
    audit_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_backend_client_audits_errors_and_writes(monkeypatch):
    clinic_uuid = str(uuid.uuid4())
    ctx = RequestContext(clinic_id=clinic_uuid, user_id="rec_1", role=UserRole.RECEPTION)
    set_current_context(ctx)

    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    audit_mock = AsyncMock()
    monkeypatch.setattr(db_client, "log_tool_audit", audit_mock)

    res = await book_appointment(
        patient_id="pt_demo_001",
        treatment_type_id="proc_clean",
        scheduled_start="2026-12-05T10:00:00Z",
        idempotency_key="idem_test_audit_1234",
    )
    assert res["status"] == "CONFIRMED"
    assert audit_mock.await_args.kwargs["tool_name"] == "book_appointment"
    assert audit_mock.await_args.kwargs["status"] == "SUCCESS"


@pytest.mark.asyncio
async def test_log_tool_audit_retries_without_call_session_fk_on_integrity_error(monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy.exc import IntegrityError
    from dental_mcp.data.db import client as db_client_mod

    clinic_uuid = str(uuid.uuid4())
    missing_call_session_uuid = str(uuid.uuid4())
    ctx = RequestContext(
        clinic_id=clinic_uuid,
        user_id="voice-gateway",
        role=UserRole.PATIENT_AGENT,
        call_session_id=missing_call_session_uuid,
    )

    added_rows = []

    class FakeSession:
        def __init__(self):
            self.pending = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def add(self, row):
            self.pending = row

        async def commit(self):
            if self.pending.call_session_id is not None:
                raise IntegrityError("INSERT", {}, Exception("violates fk tool_audit_logs_call_session_id_fkey"))
            added_rows.append(self.pending)

    monkeypatch.setattr(db_client_mod, "_COMPANY_DB_AVAILABLE", True)
    monkeypatch.setattr(db_client_mod, "ToolAuditLog", lambda **kwargs: SimpleNamespace(**kwargs), raising=False)
    monkeypatch.setattr(settings, "mcp_database_url", "postgresql+asyncpg://mcp_svc:pw@localhost:6432/shared_db")
    monkeypatch.setattr(settings, "use_db_audit_logs", True)
    monkeypatch.setattr(db_client, "_get_factory", lambda: FakeSession)

    await db_client.log_tool_audit(
        tool_name="get_clinic_info",
        input_payload={"clinic_id": clinic_uuid},
        output_payload={"clinic_id": clinic_uuid},
        status="SUCCESS",
        latency_ms=12,
        context=ctx,
    )

    assert len(added_rows) == 1
    assert added_rows[0].call_session_id is None
    assert added_rows[0].input_payload["_actor"]["unlinked_call_session_id"] == missing_call_session_uuid


@pytest.mark.asyncio
async def test_load_upcoming_blocked_slots_absent_and_present(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from dental_mcp.data.db import queries as db_queries

    clinic_uuid = uuid.uuid4()

    class _NestedTx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeScalarResult:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

    class _FakeSession:
        def __init__(self, rows=None):
            self._rows = rows or []

        def begin_nested(self):
            return _NestedTx()

        async def execute(self, stmt):
            return _FakeScalarResult(self._rows)

        async def scalars(self, stmt):
            return _FakeScalarResult(self._rows)

    # 1. When dental_models.BlockedSlot does not exist yet (CI / pre-migration)
    fake_models_without = SimpleNamespace()
    monkeypatch.setattr(db_queries, "dental_models", fake_models_without, raising=False)
    assert await db_client._load_upcoming_blocked_slots(_FakeSession(), clinic_uuid, "Asia/Kolkata") == []

    # 2. When dental_models.BlockedSlot exists and returns upcoming rows
    class _Col:
        def __eq__(self, other):
            return self

        def __ge__(self, other):
            return self

        def asc(self):
            return self

    class _FakeBlockedSlotModel:
        clinic_id = _Col()
        end_at = _Col()
        start_at = _Col()

    blocked_row = SimpleNamespace(
        id=uuid.uuid4(),
        clinic_id=clinic_uuid,
        dentist_id=None,
        chair_id=None,
        start_at=datetime(2026, 4, 20, 7, 30, tzinfo=timezone.utc),
        end_at=datetime(2026, 4, 20, 8, 30, tzinfo=timezone.utc),
        reason="Doctor Lunch Break",
    )
    monkeypatch.setattr(db_queries, "dental_models", SimpleNamespace(BlockedSlot=_FakeBlockedSlotModel), raising=False)
    monkeypatch.setattr(
        db_queries,
        "select",
        lambda *args, **kwargs: SimpleNamespace(
            where=lambda *a, **kw: SimpleNamespace(order_by=lambda *oa, **okw: SimpleNamespace())
        ),
        raising=False,
    )

    slots = await db_client._load_upcoming_blocked_slots(_FakeSession([blocked_row]), clinic_uuid, "Asia/Kolkata")
    assert len(slots) == 1
    assert slots[0]["reason"] == "Doctor Lunch Break"
    assert "1:00 PM IST" in slots[0]["start_at_local"]
    assert "2:00 PM IST" in slots[0]["end_at_local"]


@pytest.mark.asyncio
async def test_db_client_policy_helpers_work_in_ci_and_with_db_rows(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from dental_mcp.core.helpers import resolve_clinic_policies
    from dental_mcp.data.db import queries as db_queries

    resolved = resolve_clinic_policies({"policies": {"min_reschedule_notice_hours": 8, "late_arrival_grace_minutes": 10}})
    assert resolved["min_reschedule_notice_hours"] == 8
    assert resolved["late_arrival_grace_minutes"] == 10
    assert resolved["max_reschedules_per_booking"] == 2

    # 1. CI fallback: when select/Appointment are unavailable, return safe defaults
    monkeypatch.setattr(db_queries, "select", None, raising=False)
    monkeypatch.setattr(db_queries, "Appointment", None, raising=False)
    assert await db_client.count_patient_recent_no_shows(str(uuid.uuid4()), str(uuid.uuid4())) == 0
    assert await db_client.get_appointment_policy_state(str(uuid.uuid4()), str(uuid.uuid4())) is None

    # 2. Stubbed DB queries return accurate counts and appointment policy state
    clinic_uuid = uuid.uuid4()
    patient_uuid = uuid.uuid4()
    appt_uuid = uuid.uuid4()

    class _Col:
        def __eq__(self, other):
            return self

        def __ge__(self, other):
            return self

    fake_appt = SimpleNamespace(
        id=appt_uuid,
        scheduled_start=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
        status=SimpleNamespace(value="CONFIRMED"),
        reschedule_count=1,
    )

    class _Session:
        def __init__(self, scalar_values):
            self._values = list(scalar_values)

        async def scalar(self, stmt):
            return self._values.pop(0)

    monkeypatch.setattr(db_client, "is_enabled", lambda: True)
    monkeypatch.setattr(db_queries, "select", lambda *a, **kw: SimpleNamespace(select_from=lambda *sa, **skw: SimpleNamespace(where=lambda *wa, **wkw: SimpleNamespace()), where=lambda *wa, **wkw: SimpleNamespace()), raising=False)
    monkeypatch.setattr(db_queries, "func", SimpleNamespace(count=lambda: SimpleNamespace()), raising=False)
    monkeypatch.setattr(db_queries, "Appointment", SimpleNamespace(clinic_id=_Col(), patient_id=_Col(), status=_Col(), scheduled_start=_Col(), id=_Col()), raising=False)
    monkeypatch.setattr(db_queries, "AppointmentStatus", SimpleNamespace(NO_SHOW="NO_SHOW"), raising=False)
    monkeypatch.setattr(db_queries, "OperationalAuditLog", SimpleNamespace(clinic_id=_Col(), entity_type=_Col(), entity_id=_Col(), action=_Col()), raising=False)

    async def _fake_tenant_session(factory, cid):
        yield _Session([3])

    monkeypatch.setattr(db_client, "_get_factory", lambda: lambda: None)
    monkeypatch.setattr(db_queries, "get_tenant_session", _fake_tenant_session, raising=False)
    assert await db_client.count_patient_recent_no_shows(str(clinic_uuid), str(patient_uuid)) == 3

    async def _fake_tenant_session_appt(factory, cid):
        yield _Session([fake_appt, 2])

    monkeypatch.setattr(db_queries, "get_tenant_session", _fake_tenant_session_appt, raising=False)
    state = await db_client.get_appointment_policy_state(str(clinic_uuid), str(appt_uuid))
    assert state["reschedule_count"] == 2
    assert state["status"] == "CONFIRMED"
