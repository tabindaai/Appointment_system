"""Single data gateway routing calls between FastAPI HTTP, Postgres DB reads, and mock store."""

import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from dental_mcp.core.config import UserRole, settings
from dental_mcp.core.context import RequestContext
from dental_mcp.core.helpers import normalize_category_filter, resolve_clinic_policies
from dental_mcp.data.db.client import db_client
from dental_mcp.data.endpoints import BackendEndpoints
from dental_mcp.data.http_client import HttpBackendClient
from dental_mcp.data.mock_store import clinical_store


class ClinicalGateway:
    """Dispatches clinical tool/resource calls to HTTP backend, direct DB reads, or mock store."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.http = HttpBackendClient(
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )
        self._timezone_cache: Dict[str, tuple[str, float]] = {}
        self._policies_cache: Dict[str, tuple[Dict[str, int], float]] = {}

    @property
    def base_url(self) -> str:
        return self.http.base_url

    @base_url.setter
    def base_url(self, value: str) -> None:
        self.http.base_url = value

    @property
    def timeout_seconds(self) -> float:
        return self.http.timeout_seconds

    @property
    def _transport(self) -> Optional[httpx.AsyncBaseTransport]:
        return self.http.transport

    def set_transport(self, transport: Optional[httpx.AsyncBaseTransport]) -> None:
        """Set or reset custom HTTP transport (for MockTransport tests)."""
        self.http.set_transport(transport)
        self._timezone_cache.clear()
        self._policies_cache.clear()

    def _use_clinical_store(self) -> bool:
        """True when running in local/demo mode without an active HTTP mock transport."""
        return self.http.transport is None and settings.use_local_clinical_store

    def _use_db_reads(
        self,
        context: Optional[RequestContext],
        clinic_id: Optional[str] = None,
    ) -> bool:
        """True when read queries can be served directly from PostgreSQL in local mode."""
        return (
            self.http.transport is None
            and settings.use_local_clinical_store
            and db_client.should_read_from_db(context, clinic_id=clinic_id)
        )

    @staticmethod
    def _resolved_clinic_id(context: Optional[RequestContext]) -> str:
        return context.clinic_id if context else settings.default_clinic_id

    async def get_clinic_timezone_name(self, context: Optional[RequestContext] = None) -> str:
        """Resolve clinic IANA timezone name (short-TTL cached from Postgres when enabled)."""
        clinic_id = self._resolved_clinic_id(context)
        now = time.monotonic()
        cached = self._timezone_cache.get(clinic_id)
        if cached is not None and (now - cached[1]) < 60.0:
            return cached[0]

        if self.http.transport is None and db_client.is_enabled():
            try:
                if db_client._clinic_uuid(clinic_id):
                    meta = await db_client.get_clinic_metadata(clinic_id)
                    if meta and meta.get("timezone"):
                        self._timezone_cache[clinic_id] = (meta["timezone"], now)
                        return meta["timezone"]
            except Exception:
                pass

        return settings.default_clinic_timezone or "Asia/Kolkata"

    async def get_clinic_policies(self, context: Optional[RequestContext] = None) -> Dict[str, int]:
        """Resolve effective per-clinic scheduling policy thresholds (60s TTL cache)."""
        clinic_id = self._resolved_clinic_id(context)
        now = time.monotonic()
        cached = self._policies_cache.get(clinic_id)
        if cached is not None and (now - cached[1]) < 60.0:
            return dict(cached[0])

        if self._use_clinical_store():
            return resolve_clinic_policies(clinical_store.policies)

        if self.http.transport is None and db_client.is_enabled():
            try:
                if db_client._clinic_uuid(clinic_id):
                    meta = await db_client.get_clinic_metadata(clinic_id)
                    if meta and meta.get("policies"):
                        policies = resolve_clinic_policies(meta["policies"])
                        self._policies_cache[clinic_id] = (policies, now)
                        return dict(policies)
            except Exception:
                pass

        return resolve_clinic_policies()

    async def get_appointment_policy_state(
        self,
        appointment_id: str,
        context: Optional[RequestContext] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fetch appointment scheduled_start + reschedule_count from local store or DB when enabled."""
        if self._use_clinical_store():
            appt = clinical_store.appointments.get(appointment_id)
            if appt is None:
                return None
            return {
                "appointment_id": appointment_id,
                "scheduled_start": appt.get("scheduled_start"),
                "status": appt.get("status"),
                "reschedule_count": int(appt.get("reschedule_count", 0)),
            }
        if self.http.transport is None and db_client.is_enabled():
            return await db_client.get_appointment_policy_state(
                clinic_id=self._resolved_clinic_id(context),
                appointment_id=appointment_id,
            )
        return None

    async def count_patient_recent_no_shows(
        self,
        patient_id: str,
        lookback_days: int = 180,
        context: Optional[RequestContext] = None,
    ) -> Optional[int]:
        """Count recent NO_SHOW visits for a patient when DB or local store is active."""
        if self._use_clinical_store():
            appt_no_shows = sum(
                1
                for a in clinical_store.appointments.values()
                if a["patient_id"] == patient_id and a["status"] == "NO_SHOW"
            )
            seeded = next(
                (
                    int(p.get("no_show_count", 0))
                    for p in clinical_store.patients.values()
                    if p.get("patient_id") == patient_id
                ),
                0,
            )
            return seeded + appt_no_shows
        if self.http.transport is None and db_client.is_enabled():
            return await db_client.count_patient_recent_no_shows(
                clinic_id=self._resolved_clinic_id(context),
                patient_id=patient_id,
                lookback_days=lookback_days,
            )
        return None

    async def _execute_with_audit(
        self,
        tool_name: str,
        input_payload: Dict[str, Any],
        context: Optional[RequestContext],
        runner: Callable[[], Awaitable[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        """Execute a tool backend call and record audit telemetry in `mcp.tool_audit_logs`."""
        start = time.perf_counter()
        try:
            result = await runner()
        except Exception as exc:
            if self.http.transport is None:
                latency_ms = int((time.perf_counter() - start) * 1000)
                await db_client.log_tool_audit(
                    tool_name=tool_name,
                    input_payload=input_payload,
                    output_payload={"error": str(exc)},
                    status="ERROR",
                    latency_ms=latency_ms,
                    context=context,
                )
            raise

        if self.http.transport is None:
            latency_ms = int((time.perf_counter() - start) * 1000)
            await db_client.log_tool_audit(
                tool_name=tool_name,
                input_payload=input_payload,
                output_payload=result,
                status="SUCCESS",
                latency_ms=latency_ms,
                context=context,
            )
        return result

    async def close(self) -> None:
        """Dispose DB resources on server shutdown."""
        await db_client.close()

    async def request(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        """Pass-through to underlying HttpBackendClient.request."""
        return await self.http.request(*args, **kwargs)

    # ========================================================================
    # Group A: Patient Lookup, Capacity & Booking
    # ========================================================================

    async def lookup_or_register_patient(
        self,
        phone: str,
        full_name: Optional[str] = None,
        notes: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"phone": phone}
        if full_name:
            payload["full_name"] = full_name
        if notes:
            payload["notes"] = notes

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.lookup_or_register_patient(
                    phone=phone, full_name=full_name, notes=notes
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.PATIENT_LOOKUP_OR_REGISTER,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit("lookup_or_register_patient", payload, context, _run)

    async def get_treatment_catalog(
        self,
        category: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        cleaned_category = normalize_category_filter(category)
        params: Dict[str, Any] = {"category": cleaned_category} if cleaned_category else {}

        async def _run() -> Dict[str, Any]:
            if self._use_db_reads(context):
                return await db_client.get_treatment_catalog(
                    clinic_id=self._resolved_clinic_id(context),
                    category=cleaned_category,
                )
            if self._use_clinical_store():
                return clinical_store.get_treatment_catalog(category=cleaned_category)
            return await self.http.request(
                method="GET",
                path=BackendEndpoints.TREATMENT_CATALOG,
                context=context,
                params=params,
            )

        return await self._execute_with_audit("get_treatment_catalog", params, context, _run)

    async def check_feasible_slots(
        self,
        date: str,
        treatment_type_id: str,
        dentist_id: Optional[str] = None,
        shift_preference: str = "ANY",
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "date": date,
            "treatment_type_id": treatment_type_id,
            "shift_preference": shift_preference,
        }
        if dentist_id:
            params["dentist_id"] = dentist_id

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.check_feasible_slots(
                    date=date,
                    treatment_type_id=treatment_type_id,
                    dentist_id=dentist_id,
                    shift_preference=shift_preference,
                )
            return await self.http.request(
                method="GET",
                path=BackendEndpoints.CAPACITY_FEASIBLE_SLOTS,
                context=context,
                params=params,
            )

        return await self._execute_with_audit("check_feasible_slots", params, context, _run)

    async def book_appointment(
        self,
        patient_id: str,
        treatment_type_id: str,
        scheduled_start: str,
        idempotency_key: str,
        dentist_id: Optional[str] = None,
        chair_id: Optional[str] = None,
        journey_id: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "patient_id": patient_id,
            "treatment_type_id": treatment_type_id,
            "scheduled_start": scheduled_start,
            "idempotency_key": idempotency_key,
        }
        if dentist_id:
            payload["dentist_id"] = dentist_id
        if chair_id:
            payload["chair_id"] = chair_id
        if journey_id:
            payload["journey_id"] = journey_id

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.book_appointment(
                    patient_id=patient_id,
                    treatment_type_id=treatment_type_id,
                    scheduled_start=scheduled_start,
                    idempotency_key=idempotency_key,
                    dentist_id=dentist_id,
                    chair_id=chair_id,
                    journey_id=journey_id,
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.BOOK_APPOINTMENT,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit("book_appointment", payload, context, _run)

    async def create_booking_request(
        self,
        patient_id: str,
        treatment_type_id: str,
        scheduled_start: str,
        idempotency_key: str,
        dentist_id: Optional[str] = None,
        notes: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "patient_id": patient_id,
            "treatment_type_id": treatment_type_id,
            "scheduled_start": scheduled_start,
            "idempotency_key": idempotency_key,
        }
        if dentist_id:
            payload["dentist_id"] = dentist_id
        if notes:
            payload["notes"] = notes

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.create_booking_request(
                    patient_id=patient_id,
                    treatment_type_id=treatment_type_id,
                    scheduled_start=scheduled_start,
                    idempotency_key=idempotency_key,
                    dentist_id=dentist_id,
                    notes=notes,
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.BOOKING_REQUESTS,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit("create_booking_request", payload, context, _run)

    async def get_clinic_info(
        self,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        clinic_id = self._resolved_clinic_id(context)
        audit_input = {"clinic_id": clinic_id}

        async def _run() -> Dict[str, Any]:
            if self._use_db_reads(context, clinic_id=clinic_id):
                return await db_client.get_clinic_info(clinic_id=clinic_id)
            if self._use_clinical_store():
                return clinical_store.get_clinic_info(clinic_id=clinic_id)

            shifts_path = BackendEndpoints.RESOURCE_SHIFTS_CONFIG.format(clinic_id=clinic_id)
            shifts_data = await self.http.request(method="GET", path=shifts_path, context=context)

            clinic_meta: Optional[Dict[str, Any]] = None
            if self.http.transport is None and db_client.is_enabled():
                try:
                    clinic_meta = await db_client.get_clinic_metadata(clinic_id)
                except Exception:
                    clinic_meta = None

            policies = resolve_clinic_policies(
                shifts_data.get("policies")
                or (clinic_meta.get("policies") if clinic_meta else None)
            )
            now = time.monotonic()
            self._policies_cache[clinic_id] = (policies, now)
            resolved_tz = (
                (clinic_meta.get("timezone") if clinic_meta else None)
                or shifts_data.get("timezone")
                or settings.default_clinic_timezone
                or "Asia/Kolkata"
            )
            self._timezone_cache[clinic_id] = (resolved_tz, now)

            return {
                "clinic_id": shifts_data.get("clinic_id", clinic_id),
                "clinic_name": clinic_meta["clinic_name"] if clinic_meta else shifts_data.get("clinic_name"),
                "timezone": resolved_tz,
                "address": clinic_meta.get("address") if clinic_meta else shifts_data.get("address"),
                "phone": clinic_meta.get("phone") if clinic_meta else shifts_data.get("phone"),
                "shifts": shifts_data.get("shifts", []),
                "blocked_slots": shifts_data.get("blocked_slots", []),
                "policies": policies,
                "active_dentists": shifts_data.get("active_dentists", []),
                "total_chairs": shifts_data.get("total_chairs", 0),
            }

        return await self._execute_with_audit("get_clinic_info", audit_input, context, _run)

    async def cancel_or_reschedule_appointment(
        self,
        appointment_id: str,
        action: str,
        reason: str,
        preferred_new_date: Optional[str] = None,
        new_start_time: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"action": action, "reason": reason}
        if preferred_new_date:
            payload["preferred_new_date"] = preferred_new_date
        if new_start_time:
            payload["new_start_time"] = new_start_time
        audit_input = {"appointment_id": appointment_id, **payload}

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.cancel_or_reschedule_appointment(
                    appointment_id=appointment_id,
                    action=action,
                    reason=reason,
                    preferred_new_date=preferred_new_date,
                    new_start_time=new_start_time,
                    is_patient_agent=(context is not None and context.role == UserRole.PATIENT_AGENT),
                )
            path = BackendEndpoints.CANCEL_OR_RESCHEDULE.format(appointment_id=appointment_id)
            return await self.http.request(
                method="POST",
                path=path,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit(
            "cancel_or_reschedule_request", audit_input, context, _run
        )

    # ========================================================================
    # Group B: Live Clinic Floor Operations
    # ========================================================================

    async def get_live_clinic_board(
        self,
        shift_id: Optional[str] = None,
        dentist_id: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if shift_id:
            params["shift_id"] = shift_id
        if dentist_id:
            params["dentist_id"] = dentist_id

        async def _run() -> Dict[str, Any]:
            if self._use_db_reads(context):
                return await db_client.get_live_clinic_board(
                    clinic_id=self._resolved_clinic_id(context),
                    shift_id=shift_id,
                    dentist_id=dentist_id,
                )
            if self._use_clinical_store():
                return clinical_store.get_live_clinic_board(
                    shift_id=shift_id, dentist_id=dentist_id
                )
            return await self.http.request(
                method="GET",
                path=BackendEndpoints.LIVE_BOARD,
                context=context,
                params=params,
            )

        return await self._execute_with_audit("get_live_clinic_board", params, context, _run)

    async def add_walk_in_patient(
        self,
        patient_id: str,
        treatment_type_id: str,
        urgency: str = "ROUTINE",
        notes: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "patient_id": patient_id,
            "treatment_type_id": treatment_type_id,
            "urgency": urgency,
        }
        if notes:
            payload["notes"] = notes

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.add_walk_in_patient(
                    patient_id=patient_id,
                    treatment_type_id=treatment_type_id,
                    urgency=urgency,
                    notes=notes,
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.WALK_IN_INTAKE,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit("add_walk_in_patient", payload, context, _run)

    async def update_appointment_status(
        self,
        appointment_id: str,
        new_status: str,
        actual_timestamp: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"new_status": new_status}
        if actual_timestamp:
            payload["actual_timestamp"] = actual_timestamp
        audit_input = {"appointment_id": appointment_id, **payload}

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.update_appointment_status(
                    appointment_id=appointment_id,
                    new_status=new_status,
                    actual_timestamp=actual_timestamp,
                )
            path = BackendEndpoints.UPDATE_APPOINTMENT_STATUS.format(appointment_id=appointment_id)
            return await self.http.request(
                method="PATCH",
                path=path,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit(
            "update_appointment_status", audit_input, context, _run
        )

    async def report_patient_running_late(
        self,
        appointment_id: str,
        expected_delay_minutes: int,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload = {"expected_delay_minutes": expected_delay_minutes}
        audit_input = {"appointment_id": appointment_id, **payload}

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.report_patient_running_late(
                    appointment_id=appointment_id,
                    expected_delay_minutes=expected_delay_minutes,
                )
            path = BackendEndpoints.REPORT_RUNNING_LATE.format(appointment_id=appointment_id)
            return await self.http.request(
                method="POST",
                path=path,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit(
            "report_patient_running_late", audit_input, context, _run
        )

    async def extend_active_treatment(
        self,
        appointment_id: str,
        extra_minutes: int,
        reason: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"extra_minutes": extra_minutes}
        if reason:
            payload["reason"] = reason
        audit_input = {"appointment_id": appointment_id, **payload}

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.extend_active_treatment(
                    appointment_id=appointment_id,
                    extra_minutes=extra_minutes,
                    reason=reason,
                )
            path = BackendEndpoints.EXTEND_TREATMENT.format(appointment_id=appointment_id)
            return await self.http.request(
                method="POST",
                path=path,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit(
            "extend_active_treatment", audit_input, context, _run
        )

    # ========================================================================
    # Group C: Emergency Triage & Recovery
    # ========================================================================

    async def simulate_emergency_triage(
        self,
        patient_id: str,
        clinical_note: str,
        est_duration_min: int,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload = {
            "patient_id": patient_id,
            "clinical_note": clinical_note,
            "est_duration_min": est_duration_min,
        }

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.simulate_emergency_triage(
                    patient_id=patient_id,
                    clinical_note=clinical_note,
                    est_duration_min=est_duration_min,
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.EMERGENCY_TRIAGE_SIMULATE,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit("simulate_emergency_triage", payload, context, _run)

    async def insert_emergency_visit(
        self,
        patient_id: str,
        clinical_note: str,
        est_duration_min: int,
        confirmed_by_staff: bool = True,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload = {
            "patient_id": patient_id,
            "clinical_note": clinical_note,
            "est_duration_min": est_duration_min,
            "confirmed_by_staff": confirmed_by_staff,
        }

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.insert_emergency_visit(
                    patient_id=patient_id,
                    clinical_note=clinical_note,
                    est_duration_min=est_duration_min,
                    confirmed_by_staff=confirmed_by_staff,
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.EMERGENCY_INSERT,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit("insert_emergency_visit", payload, context, _run)

    async def get_pending_recovery_proposals(
        self,
        shift_id: Optional[str] = None,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"shift_id": shift_id} if shift_id else {}

        async def _run() -> Dict[str, Any]:
            if self._use_db_reads(context):
                return await db_client.get_pending_recovery_proposals(
                    clinic_id=self._resolved_clinic_id(context),
                    shift_id=shift_id,
                )
            if self._use_clinical_store():
                return clinical_store.get_pending_recovery_proposals(shift_id=shift_id)
            return await self.http.request(
                method="GET",
                path=BackendEndpoints.RECOVERY_PROPOSALS,
                context=context,
                params=params,
            )

        return await self._execute_with_audit(
            "get_pending_recovery_proposals", params, context, _run
        )

    async def approve_recovery_proposal(
        self,
        proposal_id: str,
        selected_option_id: str,
        send_notifications: bool = True,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload = {
            "selected_option_id": selected_option_id,
            "send_notifications": send_notifications,
        }
        audit_input = {"proposal_id": proposal_id, **payload}

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.approve_recovery_proposal(
                    proposal_id=proposal_id,
                    selected_option_id=selected_option_id,
                    send_notifications=send_notifications,
                )
            path = BackendEndpoints.RECOVERY_APPROVE.format(proposal_id=proposal_id)
            return await self.http.request(
                method="POST",
                path=path,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit(
            "approve_recovery_proposal", audit_input, context, _run
        )

    # ========================================================================
    # Group D: Multi-Visit Journeys, Messaging & Analytics
    # ========================================================================

    async def get_patient_treatment_journeys(
        self,
        patient_id: str,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        audit_input = {"patient_id": patient_id}

        async def _run() -> Dict[str, Any]:
            if self._use_db_reads(context):
                db_result = await db_client.get_patient_treatment_journeys(
                    clinic_id=self._resolved_clinic_id(context),
                    patient_id=patient_id,
                )
                if db_result is not None:
                    return db_result
            if self._use_clinical_store():
                return clinical_store.get_patient_treatment_journeys(patient_id=patient_id)
            path = BackendEndpoints.PATIENT_JOURNEYS.format(patient_id=patient_id)
            return await self.http.request(method="GET", path=path, context=context)

        return await self._execute_with_audit(
            "get_patient_treatment_journeys", audit_input, context, _run
        )

    async def send_approved_patient_notice(
        self,
        appointment_id: str,
        template_type: str,
        idempotency_key: str,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        payload = {
            "appointment_id": appointment_id,
            "template_type": template_type,
            "idempotency_key": idempotency_key,
        }

        async def _run() -> Dict[str, Any]:
            if self._use_clinical_store():
                return clinical_store.send_approved_patient_notice(
                    appointment_id=appointment_id,
                    template_type=template_type,
                    idempotency_key=idempotency_key,
                )
            return await self.http.request(
                method="POST",
                path=BackendEndpoints.SEND_NOTICE,
                context=context,
                json_data=payload,
            )

        return await self._execute_with_audit(
            "send_approved_patient_notice", payload, context, _run
        )

    async def get_daily_operations_summary(
        self,
        date: str,
        context: Optional[RequestContext] = None,
    ) -> Dict[str, Any]:
        params = {"date": date}

        async def _run() -> Dict[str, Any]:
            if self._use_db_reads(context):
                return await db_client.get_daily_operations_summary(
                    clinic_id=self._resolved_clinic_id(context),
                    date_str=date,
                )
            if self._use_clinical_store():
                return clinical_store.get_daily_operations_summary(date=date)
            return await self.http.request(
                method="GET",
                path=BackendEndpoints.DAILY_SUMMARY,
                context=context,
                params=params,
            )

        return await self._execute_with_audit(
            "get_daily_operations_summary", params, context, _run
        )

    # ========================================================================
    # Read-Only Resource Helpers
    # ========================================================================

    async def get_clinic_shifts_config(
        self, clinic_id: str, context: Optional[RequestContext] = None
    ) -> Dict[str, Any]:
        if self._use_db_reads(context, clinic_id=clinic_id):
            return await db_client.get_clinic_shifts_config(clinic_id=clinic_id)
        if self._use_clinical_store():
            return clinical_store.get_clinic_shifts_config(clinic_id=clinic_id)
        path = BackendEndpoints.RESOURCE_SHIFTS_CONFIG.format(clinic_id=clinic_id)
        data = await self.http.request(method="GET", path=path, context=context)
        if isinstance(data, dict) and isinstance(data.get("policies"), dict):
            self._policies_cache[self._resolved_clinic_id(context)] = (
                resolve_clinic_policies(data["policies"]),
                time.monotonic(),
            )
        return data

    async def get_clinic_treatments_catalog_resource(
        self, clinic_id: str, context: Optional[RequestContext] = None
    ) -> Dict[str, Any]:
        if self._use_db_reads(context, clinic_id=clinic_id):
            return await db_client.get_clinic_treatments_catalog_resource(clinic_id=clinic_id)
        if self._use_clinical_store():
            return clinical_store.get_clinic_treatments_catalog_resource(clinic_id=clinic_id)
        path = BackendEndpoints.RESOURCE_TREATMENTS.format(clinic_id=clinic_id)
        return await self.http.request(method="GET", path=path, context=context)

    async def get_clinic_board_live_resource(
        self, clinic_id: str, context: Optional[RequestContext] = None
    ) -> Dict[str, Any]:
        if self._use_db_reads(context, clinic_id=clinic_id):
            return await db_client.get_clinic_board_live_resource(clinic_id=clinic_id)
        if self._use_clinical_store():
            return clinical_store.get_clinic_board_live_resource(clinic_id=clinic_id)
        path = BackendEndpoints.RESOURCE_LIVE_BOARD.format(clinic_id=clinic_id)
        return await self.http.request(method="GET", path=path, context=context)

    # ------------------------------------------------------------------------
    # Voice Agent Pass-Throughs
    # ------------------------------------------------------------------------

    async def get_voice_agent_config(self) -> Dict[str, Any]:
        return await self.http.get_voice_agent_config()

    async def register_partner(
        self,
        name: str,
        webhook_url: Optional[str] = None,
        allowed_origins: Optional[List[str]] = None,
        max_total_sessions: int = 5,
        max_sessions_per_partner: int = 5,
        connects_per_minute: int = 10,
    ) -> Dict[str, Any]:
        return await self.http.register_partner(
            name=name,
            webhook_url=webhook_url,
            allowed_origins=allowed_origins,
            max_total_sessions=max_total_sessions,
            max_sessions_per_partner=max_sessions_per_partner,
            connects_per_minute=connects_per_minute,
        )

    async def create_voice_session(
        self, partner_api_key: Optional[str] = None, user_jwt: Optional[str] = None
    ) -> Dict[str, Any]:
        return await self.http.create_voice_session(
            partner_api_key=partner_api_key, user_jwt=user_jwt
        )

    async def disconnect_voice_session(
        self,
        session_id: str,
        partner_api_key: Optional[str] = None,
        user_jwt: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await self.http.disconnect_voice_session(
            session_id=session_id,
            partner_api_key=partner_api_key,
            user_jwt=user_jwt,
        )


clinical_gateway = ClinicalGateway()
backend_client = clinical_gateway
