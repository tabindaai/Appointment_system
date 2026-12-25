"""Tenant-scoped (RLS) read-only PostgreSQL queries against `dental.*`."""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any, Dict, List, Optional
import uuid

from dental_mcp.core.helpers import (
    format_local_datetime,
    normalize_category_filter,
    resolve_clinic_policies,
    resolve_clinic_timezone,
)

try:
    from sqlalchemy import func, select

    import company_db.models.dental as dental_models
    from company_db.models.dental import (
        Appointment,
        AppointmentStatus,
        Chair,
        Clinic,
        Dentist,
        JourneyStep,
        OperationalAuditLog,
        Patient,
        ProposalStatus,
        ScheduleProposal,
        ShiftWindow,
        TreatmentJourney,
        TreatmentType,
        User,
    )
    from company_db.session import get_tenant_session
except ImportError:
    func = None  # type: ignore[assignment]
    select = None  # type: ignore[assignment]
    dental_models = None  # type: ignore[assignment]
    Appointment = None  # type: ignore[assignment]
    AppointmentStatus = None  # type: ignore[assignment]
    OperationalAuditLog = None  # type: ignore[assignment]


def parse_uuid(value: Optional[str]) -> Optional[uuid.UUID]:
    """Parse a UUID string safely, returning None for non-UUID dev identifiers."""
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


class DbQueriesMixin:
    """Read-only `dental.*` queries mixed onto DatabaseClient under PostgreSQL RLS."""

    async def get_clinic_metadata(self, clinic_id: str) -> Optional[Dict[str, Any]]:
        """Fetch basic clinic identity and timezone metadata from `dental.clinics`."""
        clinic_uuid = self._clinic_uuid(clinic_id)
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            clinic = await session.scalar(select(Clinic).where(Clinic.id == clinic_uuid))

        if clinic is None:
            return None

        settings_json = clinic.settings_json if isinstance(clinic.settings_json, dict) else {}
        return {
            "clinic_id": str(clinic.id),
            "clinic_name": clinic.name,
            "timezone": clinic.timezone or "Asia/Kolkata",
            "address": clinic.address,
            "phone": settings_json.get("phone") or settings_json.get("contact_phone"),
            "policies": resolve_clinic_policies(settings_json),
        }

    async def get_clinic_info(self, clinic_id: str) -> Dict[str, Any]:
        """Return clinic profile details combined with configured shifts, blocks, policies, dentists, and chairs."""
        meta = await self.get_clinic_metadata(clinic_id)
        shifts_data = await self.get_clinic_shifts_config(clinic_id)
        return {
            "clinic_id": shifts_data["clinic_id"],
            "clinic_name": meta["clinic_name"] if meta else None,
            "timezone": meta["timezone"] if meta else "Asia/Kolkata",
            "address": meta["address"] if meta else None,
            "phone": meta["phone"] if meta else None,
            "shifts": shifts_data.get("shifts", []),
            "blocked_slots": shifts_data.get("blocked_slots", []),
            "policies": (meta or shifts_data).get("policies") or resolve_clinic_policies(),
            "active_dentists": shifts_data.get("active_dentists", []),
            "total_chairs": shifts_data.get("total_chairs", 0),
        }

    async def get_appointment_policy_state(
        self,
        clinic_id: str,
        appointment_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Read scheduled_start and prior reschedule count for policy checks under RLS."""
        if not self.is_enabled() or select is None or Appointment is None:
            return None
        appt_uuid = parse_uuid(appointment_id)
        if appt_uuid is None:
            return None
        try:
            clinic_uuid = self._clinic_uuid(clinic_id)
            factory = self._get_factory()
            async for session in get_tenant_session(factory, clinic_uuid):
                appt = await session.scalar(
                    select(Appointment).where(
                        Appointment.clinic_id == clinic_uuid,
                        Appointment.id == appt_uuid,
                    )
                )
                if appt is None:
                    return None
                audit_reschedules = 0
                if OperationalAuditLog is not None and func is not None:
                    audit_reschedules = int(
                        (
                            await session.scalar(
                                select(func.count())
                                .select_from(OperationalAuditLog)
                                .where(
                                    OperationalAuditLog.clinic_id == clinic_uuid,
                                    OperationalAuditLog.entity_type == "appointment",
                                    OperationalAuditLog.entity_id == appt_uuid,
                                    OperationalAuditLog.action == "RESCHEDULE_APPOINTMENT",
                                )
                            )
                        )
                        or 0
                    )
                column_reschedules = int(getattr(appt, "reschedule_count", 0) or 0)
                return {
                    "appointment_id": str(appt.id),
                    "scheduled_start": appt.scheduled_start.isoformat(),
                    "status": appt.status.value,
                    "reschedule_count": max(audit_reschedules, column_reschedules),
                }
        except Exception:
            return None
        return None

    async def count_patient_recent_no_shows(
        self,
        clinic_id: str,
        patient_id: str,
        lookback_days: int = 180,
    ) -> int:
        """Count a patient's recent NO_SHOW appointments at the clinic under PostgreSQL RLS."""
        if not self.is_enabled() or select is None or Appointment is None or AppointmentStatus is None:
            return 0
        patient_uuid = parse_uuid(patient_id)
        if patient_uuid is None:
            return 0
        try:
            clinic_uuid = self._clinic_uuid(clinic_id)
            factory = self._get_factory()
            filters = [
                Appointment.clinic_id == clinic_uuid,
                Appointment.patient_id == patient_uuid,
                Appointment.status == AppointmentStatus.NO_SHOW,
            ]
            if lookback_days > 0:
                cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
                filters.append(Appointment.scheduled_start >= cutoff)

            async for session in get_tenant_session(factory, clinic_uuid):
                if func is not None:
                    count = await session.scalar(
                        select(func.count()).select_from(Appointment).where(*filters)
                    )
                    return int(count or 0)
                rows = (await session.scalars(select(Appointment).where(*filters))).all()
                return len(rows)
        except Exception:
            return 0
        return 0

    async def get_treatment_catalog(
        self,
        clinic_id: str,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        clinic_uuid = self._clinic_uuid(clinic_id)
        category = normalize_category_filter(category)
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            rows = (
                await session.scalars(
                    select(TreatmentType)
                    .where(TreatmentType.clinic_id == clinic_uuid)
                    .order_by(TreatmentType.name)
                )
            ).all()

        procedures: List[Dict[str, Any]] = []
        for row in rows:
            row_category = getattr(row, "category", None) or row.code or "General"
            if (
                category
                and category.lower() not in row_category.lower()
                and category.lower() not in row.name.lower()
            ):
                continue
            procedures.append(
                {
                    "treatment_type_id": str(row.id),
                    "name": row.name,
                    "category": row_category,
                    "duration_minutes": row.default_duration_min,
                    "multi_session": row.default_sessions > 1,
                    "total_sessions": row.default_sessions,
                    "description": None,
                }
            )

        return {"procedures": procedures, "total_count": len(procedures)}

    async def get_clinic_treatments_catalog_resource(self, clinic_id: str) -> Dict[str, Any]:
        catalog = await self.get_treatment_catalog(clinic_id=clinic_id)
        return {"clinic_id": clinic_id, "treatments": catalog["procedures"]}

    async def _load_upcoming_blocked_slots(
        self,
        session: Any,
        clinic_uuid: uuid.UUID,
        tz_name: Optional[str],
    ) -> List[Dict[str, Any]]:
        """Load active/upcoming `dental.blocked_slots` if the model and table exist yet."""
        blocked_model = getattr(dental_models, "BlockedSlot", None)
        if blocked_model is None or select is None:
            return []

        now_utc = datetime.now(timezone.utc)
        try:
            async with session.begin_nested():
                rows = (
                    await session.scalars(
                        select(blocked_model)
                        .where(
                            blocked_model.clinic_id == clinic_uuid,
                            blocked_model.end_at >= now_utc,
                        )
                        .order_by(blocked_model.start_at)
                    )
                ).all()
        except Exception:
            return []

        blocks: List[Dict[str, Any]] = []
        for row in rows:
            start_iso = row.start_at.isoformat() if getattr(row, "start_at", None) else None
            end_iso = row.end_at.isoformat() if getattr(row, "end_at", None) else None
            blocks.append(
                {
                    "block_id": str(row.id),
                    "dentist_id": str(row.dentist_id) if getattr(row, "dentist_id", None) else None,
                    "chair_id": str(row.chair_id) if getattr(row, "chair_id", None) else None,
                    "start_at": start_iso,
                    "end_at": end_iso,
                    "start_at_local": format_local_datetime(start_iso, tz_name, include_date=True),
                    "end_at_local": format_local_datetime(end_iso, tz_name, include_date=True),
                    "reason": getattr(row, "reason", None),
                }
            )
        return blocks

    async def get_clinic_shifts_config(self, clinic_id: str) -> Dict[str, Any]:
        clinic_uuid = self._clinic_uuid(clinic_id)
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            clinic = await session.scalar(select(Clinic).where(Clinic.id == clinic_uuid))
            tz_name = clinic.timezone if clinic and clinic.timezone else "Asia/Kolkata"
            shifts = (
                await session.scalars(
                    select(ShiftWindow)
                    .where(ShiftWindow.clinic_id == clinic_uuid)
                    .order_by(ShiftWindow.day_of_week, ShiftWindow.start_time)
                )
            ).all()
            chairs = (
                await session.scalars(
                    select(Chair)
                    .where(Chair.clinic_id == clinic_uuid, Chair.is_active.is_(True))
                    .order_by(Chair.chair_number)
                )
            ).all()
            dentist_rows = (
                await session.execute(
                    select(Dentist, User.full_name)
                    .outerjoin(User, Dentist.user_id == User.id)
                    .where(Dentist.clinic_id == clinic_uuid, Dentist.is_active.is_(True))
                )
            ).all()
            blocked_slots = await self._load_upcoming_blocked_slots(session, clinic_uuid, tz_name)

        return {
            "clinic_id": clinic_id,
            "shifts": [
                {
                    "shift_id": str(s.id),
                    "name": f"{s.window_type.value} (Day {s.day_of_week})",
                    "day_of_week": s.day_of_week,
                    "specific_date": s.specific_date.isoformat() if s.specific_date else None,
                    "start_time": s.start_time.strftime("%H:%M"),
                    "end_time": s.end_time.strftime("%H:%M"),
                    "chairs": len(chairs),
                    "buffer_mins": s.buffer_minutes,
                    "window_type": s.window_type.value,
                }
                for s in shifts
            ],
            "blocked_slots": blocked_slots,
            "policies": resolve_clinic_policies(clinic.settings_json if clinic else None),
            "active_dentists": [
                full_name or (dentist.specialty or str(dentist.id))
                for dentist, full_name in dentist_rows
            ],
            "total_chairs": len(chairs),
        }

    async def get_live_clinic_board(
        self,
        clinic_id: str,
        shift_id: Optional[str] = None,
        dentist_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clinic_uuid = self._clinic_uuid(clinic_id)
        dentist_uuid = parse_uuid(dentist_id)
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            clinic = await session.scalar(select(Clinic).where(Clinic.id == clinic_uuid))
            tz = resolve_clinic_timezone(clinic.timezone if clinic else None)
            now_local = datetime.now(tz)
            today_local = now_local.date()
            day_start_utc = datetime.combine(today_local, dt_time.min, tzinfo=tz).astimezone(
                timezone.utc
            )
            day_end_utc = day_start_utc + timedelta(days=1)

            chairs = (
                await session.scalars(
                    select(Chair)
                    .where(Chair.clinic_id == clinic_uuid, Chair.is_active.is_(True))
                    .order_by(Chair.chair_number)
                )
            ).all()
            shift_windows = (
                await session.scalars(
                    select(ShiftWindow).where(
                        ShiftWindow.clinic_id == clinic_uuid,
                        ShiftWindow.day_of_week == today_local.weekday(),
                    )
                )
            ).all()
            dentist_rows = (
                await session.execute(
                    select(Dentist.id, User.full_name)
                    .outerjoin(User, Dentist.user_id == User.id)
                    .where(Dentist.clinic_id == clinic_uuid)
                )
            ).all()
            dentist_names = {d_id: (name or "Assigned Dentist") for d_id, name in dentist_rows}

            appt_stmt = (
                select(Appointment, Patient.full_name, TreatmentType.name)
                .join(Patient, Appointment.patient_id == Patient.id)
                .join(TreatmentType, Appointment.treatment_type_id == TreatmentType.id)
                .where(
                    Appointment.clinic_id == clinic_uuid,
                    Appointment.scheduled_start >= day_start_utc,
                    Appointment.scheduled_start < day_end_utc,
                )
                .order_by(Appointment.scheduled_start)
            )
            if dentist_uuid is not None:
                appt_stmt = appt_stmt.where(Appointment.dentist_id == dentist_uuid)
            appt_rows = (await session.execute(appt_stmt)).all()

            pending_proposals = (
                await session.scalars(
                    select(ScheduleProposal).where(
                        ScheduleProposal.clinic_id == clinic_uuid,
                        ScheduleProposal.status == ProposalStatus.PENDING,
                    )
                )
            ).all()

        shift_minutes = sum(
            max(
                0,
                int(
                    (
                        datetime.combine(today_local, sw.end_time)
                        - datetime.combine(today_local, sw.start_time)
                    ).total_seconds()
                    // 60
                ),
            )
            for sw in shift_windows
        )
        total_minutes = shift_minutes or (len(chairs) * 480)
        buffer_minutes = sum(sw.buffer_minutes for sw in shift_windows)

        booked_minutes = sum(
            max(0, int((appt.scheduled_end - appt.scheduled_start).total_seconds() // 60))
            for appt, _, _ in appt_rows
            if appt.status not in (AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW)
        )
        free_minutes = max(0, total_minutes - booked_minutes - buffer_minutes)
        utilization = round((booked_minutes / total_minutes) * 100, 2) if total_minutes > 0 else 0.0

        in_treatment_by_chair: Dict[uuid.UUID, tuple[Any, str, str]] = {}
        waiting_queue: List[Dict[str, Any]] = []
        now_utc = datetime.now(timezone.utc)

        for appt, patient_name, treatment_name in appt_rows:
            if appt.status == AppointmentStatus.IN_TREATMENT:
                in_treatment_by_chair[appt.chair_id] = (appt, patient_name, treatment_name)
            elif appt.status in (AppointmentStatus.ARRIVED, AppointmentStatus.WAITING):
                ref_time = appt.actual_arrived_at or appt.scheduled_start
                elapsed_wait = (
                    max(0, int((now_utc - ref_time).total_seconds() // 60))
                    if appt.actual_arrived_at
                    else 0
                )
                waiting_queue.append(
                    {
                        "appointment_id": str(appt.id),
                        "patient_name": patient_name,
                        "scheduled_time": appt.scheduled_start.astimezone(tz).strftime("%I:%M %p"),
                        "arrival_time": (
                            appt.actual_arrived_at.astimezone(tz).strftime("%I:%M %p")
                            if appt.actual_arrived_at
                            else None
                        ),
                        "elapsed_wait_minutes": elapsed_wait,
                        "status": appt.status.value,
                    }
                )

        active_chairs: List[Dict[str, Any]] = []
        for chair in chairs:
            active_entry = in_treatment_by_chair.get(chair.id)
            if active_entry:
                appt, _, treatment_name = active_entry
                remaining = max(0, int((appt.scheduled_end - now_utc).total_seconds() // 60))
                active_chairs.append(
                    {
                        "chair_id": str(chair.id),
                        "chair_name": chair.label,
                        "dentist_name": dentist_names.get(appt.dentist_id),
                        "is_occupied": True,
                        "current_patient_id": str(appt.patient_id),
                        "active_treatment": treatment_name,
                        "remaining_treatment_minutes": remaining,
                    }
                )
            else:
                active_chairs.append(
                    {
                        "chair_id": str(chair.id),
                        "chair_name": chair.label,
                        "dentist_name": None,
                        "is_occupied": False,
                        "current_patient_id": None,
                        "active_treatment": None,
                        "remaining_treatment_minutes": None,
                    }
                )

        resolved_shift_id = shift_id or (
            str(shift_windows[0].id) if shift_windows else f"shift_{today_local.isoformat()}"
        )
        alerts = [f"Proposal {p.id}: {p.trigger_reason.value}" for p in pending_proposals]

        return {
            "shift_id": resolved_shift_id,
            "capacity_bar": {
                "total_minutes": total_minutes,
                "booked_minutes": booked_minutes,
                "buffer_minutes": buffer_minutes,
                "free_minutes": free_minutes,
                "utilization_percentage": utilization,
            },
            "active_chairs": active_chairs,
            "waiting_queue": waiting_queue,
            "pending_recovery_alerts": alerts,
        }

    async def get_clinic_board_live_resource(self, clinic_id: str) -> Dict[str, Any]:
        board = await self.get_live_clinic_board(clinic_id=clinic_id)
        return {"clinic_id": clinic_id, "live_board": board}

    async def get_pending_recovery_proposals(
        self,
        clinic_id: str,
        shift_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clinic_uuid = self._clinic_uuid(clinic_id)
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            rows = (
                await session.scalars(
                    select(ScheduleProposal).where(
                        ScheduleProposal.clinic_id == clinic_uuid,
                        ScheduleProposal.status == ProposalStatus.PENDING,
                    )
                )
            ).all()

        proposals: List[Dict[str, Any]] = []
        for row in rows:
            raw_options = (
                row.options_json
                if isinstance(row.options_json, list)
                else row.options_json.get("options", [])
            )
            created_ts = (
                row.expires_at.isoformat() if row.expires_at else datetime.now(timezone.utc).isoformat()
            )
            proposals.append(
                {
                    "proposal_id": str(row.id),
                    "trigger_reason": row.trigger_reason.value,
                    "shift_id": shift_id or "active_shift",
                    "created_at": created_ts,
                    "options": raw_options,
                }
            )

        return {"proposals": proposals, "total_pending": len(proposals)}

    async def get_patient_treatment_journeys(
        self,
        clinic_id: str,
        patient_id: str,
    ) -> Optional[Dict[str, Any]]:
        patient_uuid = parse_uuid(patient_id)
        if patient_uuid is None:
            return None

        clinic_uuid = self._clinic_uuid(clinic_id)
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            rows = (
                await session.execute(
                    select(TreatmentJourney, TreatmentType.name)
                    .join(TreatmentType, TreatmentJourney.treatment_type_id == TreatmentType.id)
                    .where(
                        TreatmentJourney.clinic_id == clinic_uuid,
                        TreatmentJourney.patient_id == patient_uuid,
                    )
                )
            ).all()
            journey_ids = [journey.id for journey, _ in rows]
            step_rows = (
                (
                    await session.scalars(
                        select(JourneyStep)
                        .where(
                            JourneyStep.clinic_id == clinic_uuid,
                            JourneyStep.journey_id.in_(journey_ids),
                        )
                        .order_by(JourneyStep.step_number)
                    )
                ).all()
                if journey_ids
                else []
            )

        steps_by_journey: Dict[uuid.UUID, List[Dict[str, Any]]] = {}
        for step in step_rows:
            steps_by_journey.setdefault(step.journey_id, []).append(
                {
                    "step_number": step.step_number,
                    "procedure_name": step.procedure_name,
                    "status": step.status,
                    "appointment_id": str(step.appointment_id) if step.appointment_id else None,
                    "completed_at": step.completed_at.isoformat() if step.completed_at else None,
                }
            )

        journeys = [
            {
                "journey_id": str(journey.id),
                "treatment_type": treatment_name,
                "status": journey.status.value,
                "total_steps": journey.total_sessions,
                "completed_steps": journey.completed_sessions,
                "steps": steps_by_journey.get(journey.id, []),
                "recommended_follow_up_window": None,
            }
            for journey, treatment_name in rows
        ]
        return {"patient_id": patient_id, "journeys": journeys}

    async def get_daily_operations_summary(self, clinic_id: str, date_str: str) -> Dict[str, Any]:
        clinic_uuid = self._clinic_uuid(clinic_id)
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        factory = self._get_factory()

        async for session in get_tenant_session(factory, clinic_uuid):
            clinic = await session.scalar(select(Clinic).where(Clinic.id == clinic_uuid))
            tz = resolve_clinic_timezone(clinic.timezone if clinic else None)
            day_start_utc = datetime.combine(target_date, dt_time.min, tzinfo=tz).astimezone(
                timezone.utc
            )
            day_end_utc = day_start_utc + timedelta(days=1)

            appointments = (
                await session.scalars(
                    select(Appointment).where(
                        Appointment.clinic_id == clinic_uuid,
                        Appointment.scheduled_start >= day_start_utc,
                        Appointment.scheduled_start < day_end_utc,
                    )
                )
            ).all()
            shift_windows = (
                await session.scalars(
                    select(ShiftWindow).where(
                        ShiftWindow.clinic_id == clinic_uuid,
                        ShiftWindow.day_of_week == target_date.weekday(),
                    )
                )
            ).all()

        wait_minutes: List[float] = []
        on_time_count = 0
        started_with_schedule = 0
        completed_count = 0
        no_show_count = 0
        cancellation_count = 0
        booked_minutes = 0

        for appt in appointments:
            if appt.status == AppointmentStatus.COMPLETED:
                completed_count += 1
            elif appt.status == AppointmentStatus.NO_SHOW:
                no_show_count += 1
            elif appt.status == AppointmentStatus.CANCELLED:
                cancellation_count += 1

            if appt.status not in (AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW):
                booked_minutes += max(
                    0, int((appt.scheduled_end - appt.scheduled_start).total_seconds() // 60)
                )

            if appt.actual_arrived_at and appt.actual_started_at:
                wait_minutes.append(
                    max(0.0, (appt.actual_started_at - appt.actual_arrived_at).total_seconds() / 60.0)
                )

            if appt.actual_started_at:
                started_with_schedule += 1
                if appt.actual_started_at <= appt.scheduled_start + timedelta(minutes=5):
                    on_time_count += 1

        total_shift_minutes = sum(
            max(
                0,
                int(
                    (
                        datetime.combine(target_date, sw.end_time)
                        - datetime.combine(target_date, sw.start_time)
                    ).total_seconds()
                    // 60
                ),
            )
            for sw in shift_windows
        )

        avg_wait = round(sum(wait_minutes) / len(wait_minutes), 2) if wait_minutes else 0.0
        on_time_pct = (
            round((on_time_count / started_with_schedule) * 100, 2)
            if started_with_schedule
            else 0.0
        )
        utilization_pct = (
            round((booked_minutes / total_shift_minutes) * 100, 2) if total_shift_minutes else 0.0
        )

        return {
            "date": date_str,
            "average_post_arrival_wait_minutes": avg_wait,
            "on_time_start_rate_percent": on_time_pct,
            "chair_utilization_percent": utilization_pct,
            "unplanned_shift_overtime_minutes": 0,
            "no_show_count": no_show_count,
            "cancellation_count": cancellation_count,
            "total_completed_appointments": completed_count,
        }
