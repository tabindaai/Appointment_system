"""In-Memory Deterministic Clinical Domain Store (local/demo fallback).

Used only when `USE_LOCAL_CLINICAL_STORE=true` and no external FastAPI backend is connected.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set
import uuid

from dental_mcp.core.helpers import (
    DEFAULT_CLINIC_POLICIES,
    evaluate_cancel_or_reschedule_policy,
    evaluate_late_arrival_policy,
    evaluate_no_show_policy,
    normalize_category_filter,
    parse_iso_utc,
    resolve_clinic_policies,
)

DEFAULT_TREATMENTS: List[Dict[str, Any]] = [
    {
        "treatment_type_id": "proc_consult",
        "name": "General Dental Consultation & Exam",
        "category": "General",
        "duration_minutes": 15,
        "multi_session": False,
        "total_sessions": 1,
        "description": "Routine dental examination and diagnostic assessment.",
    },
    {
        "treatment_type_id": "proc_clean",
        "name": "Standard Dental Cleaning (Prophylaxis)",
        "category": "Hygiene",
        "duration_minutes": 45,
        "multi_session": False,
        "total_sessions": 1,
        "description": "Ultrasonic scaling and polishing to remove plaque and tartar.",
    },
    {
        "treatment_type_id": "proc_fill",
        "name": "Composite Tooth-Colored Filling",
        "category": "Restorative",
        "duration_minutes": 30,
        "multi_session": False,
        "total_sessions": 1,
        "description": "Restoration of decayed or chipped tooth structure.",
    },
    {
        "treatment_type_id": "proc_rootcanal",
        "name": "Molar Endodontic Therapy (Root Canal)",
        "category": "Endodontics",
        "duration_minutes": 60,
        "multi_session": True,
        "total_sessions": 3,
        "description": "Three-stage pulpal debridement, shaping, and obturation.",
    },
    {
        "treatment_type_id": "proc_crown",
        "name": "Ceramic Crown Preparation & Placement",
        "category": "Prosthodontics",
        "duration_minutes": 45,
        "multi_session": True,
        "total_sessions": 2,
        "description": "Full-coverage crown restoration for structurally compromised teeth.",
    },
]

DEFAULT_CHAIRS = [
    {
        "chair_id": "chr_1",
        "chair_name": "Operatory 1 (General & Restorative)",
        "dentist_name": "Dr. Sarah Adams",
        "is_occupied": True,
    },
    {
        "chair_id": "chr_2",
        "chair_name": "Operatory 2 (Endodontics & Surgery)",
        "dentist_name": "Dr. Michael Chen",
        "is_occupied": False,
    },
    {
        "chair_id": "chr_3",
        "chair_name": "Operatory 3 (Hygiene & Cleanings)",
        "dentist_name": "Jessica Lee, RDH",
        "is_occupied": True,
    },
]


class ClinicalStore:
    """Thread-safe, stateful in-memory clinical store for local/demo mode."""

    def __init__(self) -> None:
        self.patients: Dict[str, Dict[str, Any]] = {}
        self.appointments: Dict[str, Dict[str, Any]] = {}
        self.booking_requests: Dict[str, Dict[str, Any]] = {}
        self.blocked_slots: List[Dict[str, Any]] = []
        self.policies: Dict[str, int] = dict(DEFAULT_CLINIC_POLICIES)
        self.journeys: Dict[str, List[Dict[str, Any]]] = {}
        self.treatments: List[Dict[str, Any]] = list(DEFAULT_TREATMENTS)
        self.chairs: List[Dict[str, Any]] = list(DEFAULT_CHAIRS)
        self.waiting_queue: List[Dict[str, Any]] = []
        self.recovery_proposals: Dict[str, Dict[str, Any]] = {}
        self.idempotency_keys: Set[str] = set()
        self._seed_initial_data()

    def _seed_initial_data(self) -> None:
        demo_patient_id = "pt_demo_001"
        self.patients["+14155552671"] = {
            "patient_id": demo_patient_id,
            "phone": "+14155552671",
            "full_name": "Sarah Connor",
            "is_new_registration": False,
            "notes": "Prefers morning appointments.",
        }
        self.journeys[demo_patient_id] = [
            {
                "journey_id": "jrn_rc_01",
                "treatment_type": "Molar Endodontics (Root Canal)",
                "status": "IN_PROGRESS",
                "total_steps": 3,
                "completed_steps": 1,
                "steps": [
                    {
                        "step_number": 1,
                        "procedure_name": "Pulpectomy",
                        "status": "COMPLETED",
                        "appointment_id": "apt_01",
                        "completed_at": "2026-11-20T10:00:00Z",
                    },
                    {
                        "step_number": 2,
                        "procedure_name": "Canal Shaping & Obturation",
                        "status": "SCHEDULED",
                        "appointment_id": "apt_02",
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
                "recommended_follow_up_window": "Schedule step 2 within 7 to 10 days of step 1",
            }
        ]

    # --- Group A Operations ---
    def lookup_or_register_patient(
        self, phone: str, full_name: Optional[str] = None, notes: Optional[str] = None
    ) -> Dict[str, Any]:
        clean_phone = phone.strip()
        if clean_phone in self.patients:
            patient = self.patients[clean_phone]
            p_id = patient["patient_id"]
            appt_no_shows = sum(
                1
                for a in self.appointments.values()
                if a["patient_id"] == p_id and a["status"] == "NO_SHOW"
            )
            no_show_count = int(patient.get("no_show_count", 0)) + appt_no_shows
            no_show_eval = evaluate_no_show_policy(
                no_show_count, self.policies.get("no_show_warning_threshold", 2)
            )
            return {
                "patient_id": p_id,
                "phone": clean_phone,
                "full_name": patient.get("full_name"),
                "is_new_registration": False,
                **no_show_eval,
                "active_treatment_journeys": [
                    {
                        "journey_id": j["journey_id"],
                        "treatment_type": j["treatment_type"],
                        "current_session": j["completed_steps"] + 1,
                        "total_sessions": j["total_steps"],
                        "status": j["status"],
                        "next_recommended_window": j.get("recommended_follow_up_window"),
                    }
                    for j in self.journeys.get(p_id, [])
                ],
                "upcoming_appointments": [
                    {
                        "appointment_id": a["appointment_id"],
                        "treatment_type": a["treatment_type_id"],
                        "scheduled_start": a["scheduled_start"],
                        "dentist_name": a.get("dentist_name", "Assigned Doctor"),
                        "chair_name": a.get("chair_name", "Operatory 1"),
                        "status": a["status"],
                    }
                    for a in self.appointments.values()
                    if a["patient_id"] == p_id and a["status"] not in ["COMPLETED", "CANCELLED"]
                ],
            }

        new_id = f"pt_{uuid.uuid4().hex[:8]}"
        new_patient = {
            "patient_id": new_id,
            "phone": clean_phone,
            "full_name": full_name or "New Patient",
            "is_new_registration": True,
            "notes": notes,
        }
        self.patients[clean_phone] = new_patient
        return {
            "patient_id": new_id,
            "phone": clean_phone,
            "full_name": new_patient["full_name"],
            "is_new_registration": True,
            "active_treatment_journeys": [],
            "upcoming_appointments": [],
        }

    def get_treatment_catalog(self, category: Optional[str] = None) -> Dict[str, Any]:
        procs = self.treatments
        clean_category = normalize_category_filter(category)
        if clean_category:
            procs = [p for p in procs if p["category"].lower() == clean_category.lower()]
        return {"procedures": procs, "total_count": len(procs)}

    def check_feasible_slots(
        self,
        date: str,
        treatment_type_id: str,
        dentist_id: Optional[str] = None,
        shift_preference: str = "ANY",
    ) -> Dict[str, Any]:
        morning_hours = ["09:00", "09:45", "10:30", "11:15"]
        evening_hours = ["14:00", "14:45", "15:30", "16:15"]

        if shift_preference == "MORNING":
            target_hours = morning_hours
        elif shift_preference == "EVENING":
            target_hours = evening_hours
        else:
            target_hours = morning_hours + evening_hours

        slots = [
            {
                "start_time": f"{date}T{h}:00Z",
                "end_time": f"{date}T{h[:2]}:45:00Z",
                "dentist_id": dentist_id or "dnt_adams",
                "dentist_name": "Dr. Sarah Adams",
                "chair_id": "chr_1",
                "chair_name": "Operatory 1",
            }
            for h in target_hours
        ]
        return {
            "date": date,
            "treatment_type_id": treatment_type_id,
            "feasible_slots": slots,
            "remaining_capacity_minutes": len(slots) * 45,
        }

    def book_appointment(
        self,
        patient_id: str,
        treatment_type_id: str,
        scheduled_start: str,
        idempotency_key: str,
        dentist_id: Optional[str] = None,
        chair_id: Optional[str] = None,
        journey_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        for existing in self.appointments.values():
            if existing["scheduled_start"] == scheduled_start and existing.get("chair_id") == (
                chair_id or "chr_1"
            ):
                raise ValueError("Selected slot is already reserved. Please choose another slot.")

        apt_id = f"apt_{uuid.uuid4().hex[:8]}"
        new_apt = {
            "appointment_id": apt_id,
            "status": "CONFIRMED",
            "patient_id": patient_id,
            "treatment_type_id": treatment_type_id,
            "dentist_id": dentist_id or "dnt_adams",
            "dentist_name": "Dr. Sarah Adams",
            "chair_id": chair_id or "chr_1",
            "chair_name": "Operatory 1",
            "scheduled_start": scheduled_start,
            "scheduled_end": scheduled_start,
            "reschedule_count": 0,
            "idempotency_key": idempotency_key,
            "confirmation_status": "QUEUED_WHATSAPP",
        }
        self.appointments[apt_id] = new_apt
        return new_apt

    def create_booking_request(
        self,
        patient_id: str,
        treatment_type_id: str,
        scheduled_start: str,
        idempotency_key: str,
        dentist_id: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        if idempotency_key in self.booking_requests:
            return self.booking_requests[idempotency_key]

        req_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        patient_name = next(
            (p.get("full_name") for p in self.patients.values() if p.get("patient_id") == patient_id),
            None,
        )
        record = {
            "id": req_id,
            "request_id": req_id,
            "status": "PENDING",
            "patient_id": patient_id,
            "patient_name": patient_name,
            "treatment_type_id": treatment_type_id,
            "dentist_id": dentist_id,
            "requested_start": scheduled_start,
            "expires_at": (now + timedelta(hours=24)).isoformat(),
            "created_at": now.isoformat(),
            "source": "VOICE",
            "identity_check": "NAME_MATCHED",
            "notes": notes,
            "message": "Booking request submitted for clinic staff confirmation.",
        }
        self.booking_requests[idempotency_key] = record
        return record

    def cancel_or_reschedule_appointment(
        self,
        appointment_id: str,
        action: str,
        reason: str,
        preferred_new_date: Optional[str] = None,
        new_start_time: Optional[str] = None,
        is_patient_agent: bool = False,
    ) -> Dict[str, Any]:
        appt = self.appointments.get(appointment_id)
        policy_result = evaluate_cancel_or_reschedule_policy(
            action=action,
            scheduled_start_iso=appt.get("scheduled_start") if appt else None,
            policies=self.policies,
            reschedule_count=int(appt.get("reschedule_count", 0)) if appt else 0,
            is_patient_agent=is_patient_agent,
        )
        if not policy_result["allowed"]:
            raise PermissionError(policy_result["policy_notice"])

        if appt is not None:
            if action == "CANCEL":
                appt["status"] = "CANCELLED"
            elif new_start_time:
                appt["scheduled_start"] = new_start_time
                appt["scheduled_end"] = new_start_time
                appt["status"] = "CONFIRMED"
                appt["reschedule_count"] = int(appt.get("reschedule_count", 0)) + 1
            else:
                appt["status"] = "RESCHEDULED"
                appt["reschedule_count"] = int(appt.get("reschedule_count", 0)) + 1

        if action == "RESCHEDULE" and new_start_time:
            return {
                "appointment_id": appointment_id,
                "action": action,
                "status": "CONFIRMED",
                "reason": reason,
                "new_start_time": new_start_time,
                "feasible_alternative_slots": None,
                "late_change": policy_result["late_change"],
                "policy_notice": policy_result["policy_notice"],
                "message": f"Appointment moved to {new_start_time}.",
            }

        alt_slots = None
        if action == "RESCHEDULE" and preferred_new_date:
            alt_slots = self.check_feasible_slots(preferred_new_date, "proc_clean")["feasible_slots"]

        return {
            "appointment_id": appointment_id,
            "action": action,
            "status": "CANCELLED" if action == "CANCEL" else "RESCHEDULED",
            "reason": reason,
            "feasible_alternative_slots": alt_slots,
            "late_change": policy_result["late_change"],
            "policy_notice": policy_result["policy_notice"],
            "message": f"Appointment {appointment_id} successfully {action.lower()}ed.",
        }

    # --- Group B Operations ---
    def get_live_clinic_board(
        self, shift_id: Optional[str] = None, dentist_id: Optional[str] = None
    ) -> Dict[str, Any]:
        return {
            "shift_id": shift_id or "shift_today_main",
            "capacity_bar": {
                "total_minutes": 480,
                "booked_minutes": 330,
                "buffer_minutes": 60,
                "free_minutes": 90,
                "utilization_percentage": 68.75,
            },
            "active_chairs": [
                {
                    "chair_id": c["chair_id"],
                    "chair_name": c["chair_name"],
                    "dentist_name": c["dentist_name"],
                    "is_occupied": c["is_occupied"],
                    "current_patient_id": "pt_active_1" if c["is_occupied"] else None,
                    "active_treatment": "Root Canal Cleaning" if c["is_occupied"] else None,
                    "remaining_treatment_minutes": 20 if c["is_occupied"] else None,
                }
                for c in self.chairs
            ],
            "waiting_queue": [
                {
                    "appointment_id": "apt_q1",
                    "patient_name": "Robert Davis",
                    "scheduled_time": "10:00 AM",
                    "arrival_time": "09:55 AM",
                    "elapsed_wait_minutes": 5,
                    "status": "WAITING",
                }
            ],
            "pending_recovery_alerts": [],
        }

    def add_walk_in_patient(
        self,
        patient_id: str,
        treatment_type_id: str,
        urgency: str = "ROUTINE",
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "walk_in_id": f"wlk_{uuid.uuid4().hex[:6]}",
            "patient_id": patient_id,
            "estimated_start_time": datetime.now(timezone.utc).isoformat(),
            "assigned_chair_id": "chr_2",
            "shift_overflow_risk": False,
            "warning_message": None,
        }

    def update_appointment_status(
        self, appointment_id: str, new_status: str, actual_timestamp: Optional[str] = None
    ) -> Dict[str, Any]:
        recorded_ts = actual_timestamp or datetime.now(timezone.utc).isoformat()
        grace_minutes = int(self.policies.get("late_arrival_grace_minutes", 15))
        policy_fields: Dict[str, Any] = {}
        appt = self.appointments.get(appointment_id)
        if appt is not None:
            appt["status"] = new_status
            if new_status in ("ARRIVED", "NO_SHOW") and appt.get("scheduled_start"):
                start_dt = parse_iso_utc(appt.get("scheduled_start"))
                event_dt = parse_iso_utc(recorded_ts)
                if start_dt is not None and event_dt is not None:
                    delay_mins = max(0, int((event_dt - start_dt).total_seconds() // 60))
                    policy_fields = evaluate_late_arrival_policy(delay_mins, grace_minutes)
        if new_status in ("ARRIVED", "NO_SHOW") and not policy_fields:
            policy_fields = {"grace_period_minutes": grace_minutes}
        return {
            "appointment_id": appointment_id,
            "previous_status": "WAITING",
            "current_status": new_status,
            "recorded_timestamp": recorded_ts,
            "chair_id": "chr_1",
            **policy_fields,
        }

    def report_patient_running_late(
        self, appointment_id: str, expected_delay_minutes: int
    ) -> Dict[str, Any]:
        grace_minutes = int(self.policies.get("late_arrival_grace_minutes", 15))
        policy_fields = evaluate_late_arrival_policy(expected_delay_minutes, grace_minutes)
        return {
            "appointment_id": appointment_id,
            "delay_logged_minutes": expected_delay_minutes,
            "adjusted_expected_arrival": (
                datetime.now(timezone.utc) + timedelta(minutes=expected_delay_minutes)
            ).isoformat(),
            "swap_recommendation": {
                "recommended_swap_appointment_id": "apt_swap_01",
                "earlier_patient_name": "David Wilson",
                "time_gain_minutes": expected_delay_minutes,
                "message": "David Wilson arrived early and can swap into Chair 1 while patient travels.",
            },
            **policy_fields,
        }

    def extend_active_treatment(
        self, appointment_id: str, extra_minutes: int, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        return {
            "appointment_id": appointment_id,
            "extended_by_minutes": extra_minutes,
            "new_expected_end_time": (
                datetime.now(timezone.utc) + timedelta(minutes=extra_minutes)
            ).isoformat(),
            "solver_triggered": True,
            "conflicts_detected": 1 if extra_minutes >= 15 else 0,
            "message": f"Added +{extra_minutes} minutes. Downstream schedule evaluated.",
        }

    # --- Group C Operations ---
    def simulate_emergency_triage(
        self, patient_id: str, clinical_note: str, est_duration_min: int
    ) -> Dict[str, Any]:
        return {
            "patient_id": patient_id,
            "earliest_chair_insertion_time": (
                datetime.now(timezone.utc) + timedelta(minutes=10)
            ).isoformat(),
            "buffer_consumed_minutes": min(est_duration_min, 15),
            "displaced_downstream_patients_count": 1 if est_duration_min > 15 else 0,
            "net_shift_overtime_minutes": max(0, est_duration_min - 20),
            "proposal_summary": (
                f"Emergency can insert into Chair 1. Buffer absorbs 15m; "
                f"shifts Patient Mark by +{max(0, est_duration_min - 15)}m."
            ),
        }

    def insert_emergency_visit(
        self,
        patient_id: str,
        clinical_note: str,
        est_duration_min: int,
        confirmed_by_staff: bool = True,
    ) -> Dict[str, Any]:
        prop_id = f"prop_{uuid.uuid4().hex[:6]}"
        self.recovery_proposals[prop_id] = {
            "proposal_id": prop_id,
            "trigger_reason": f"Emergency Insertion for patient {patient_id}",
            "shift_id": "shift_today",
            "created_at": datetime.now(timezone.utc).isoformat(),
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
                    "impact_summary": "Shift 1 patient by +15 min",
                    "displaced_count": 1,
                    "net_overtime_minutes": 5,
                },
            ],
        }
        return {
            "emergency_appointment_id": f"apt_emg_{uuid.uuid4().hex[:6]}",
            "inserted_at": datetime.now(timezone.utc).isoformat(),
            "chair_id": "chr_1",
            "pending_proposal_id": prop_id,
            "displaced_appointments": ["apt_displaced_01"],
        }

    def get_pending_recovery_proposals(self, shift_id: Optional[str] = None) -> Dict[str, Any]:
        return {
            "proposals": list(self.recovery_proposals.values()),
            "total_pending": len(self.recovery_proposals),
        }

    def approve_recovery_proposal(
        self, proposal_id: str, selected_option_id: str, send_notifications: bool = True
    ) -> Dict[str, Any]:
        if proposal_id in self.recovery_proposals:
            del self.recovery_proposals[proposal_id]
        return {
            "proposal_id": proposal_id,
            "status": "APPROVED",
            "selected_option": selected_option_id,
            "modified_appointments_count": 1,
            "notifications_enqueued": 1 if send_notifications else 0,
            "audit_log_id": f"audit_{uuid.uuid4().hex[:8]}",
        }

    # --- Group D Operations ---
    def get_patient_treatment_journeys(self, patient_id: str) -> Dict[str, Any]:
        return {
            "patient_id": patient_id,
            "journeys": self.journeys.get(patient_id, []),
        }

    def send_approved_patient_notice(
        self, appointment_id: str, template_type: str, idempotency_key: str
    ) -> Dict[str, Any]:
        return {
            "tracking_id": f"msg_trk_{uuid.uuid4().hex[:8]}",
            "appointment_id": appointment_id,
            "template_type": template_type,
            "channel": "WHATSAPP_BUSINESS",
            "delivery_status": "ENQUEUED",
            "enqueued_at": datetime.now(timezone.utc).isoformat(),
        }

    def get_daily_operations_summary(self, date: str) -> Dict[str, Any]:
        return {
            "date": date,
            "average_post_arrival_wait_minutes": 6.8,
            "on_time_start_rate_percent": 94.2,
            "chair_utilization_percent": 86.5,
            "unplanned_shift_overtime_minutes": 10,
            "no_show_count": 1,
            "cancellation_count": 2,
            "total_completed_appointments": 28,
        }

    # --- Resources ---
    def get_clinic_shifts_config(self, clinic_id: str) -> Dict[str, Any]:
        return {
            "clinic_id": clinic_id,
            "shifts": [
                {
                    "shift_id": "shf_morn",
                    "name": "Morning Shift",
                    "start_time": "08:30",
                    "end_time": "13:30",
                    "chairs": 3,
                    "buffer_mins": 30,
                },
                {
                    "shift_id": "shf_eve",
                    "name": "Evening Shift",
                    "start_time": "14:30",
                    "end_time": "19:30",
                    "chairs": 3,
                    "buffer_mins": 30,
                },
            ],
            "active_dentists": ["Dr. Sarah Adams", "Dr. Michael Chen"],
            "blocked_slots": list(self.blocked_slots),
            "policies": resolve_clinic_policies(self.policies),
            "total_chairs": 3,
        }

    def get_clinic_info(self, clinic_id: str) -> Dict[str, Any]:
        shifts_cfg = self.get_clinic_shifts_config(clinic_id)
        return {
            "clinic_id": clinic_id,
            "clinic_name": "Moviq Dental Clinic (Demo)",
            "timezone": "Asia/Kolkata",
            "address": "Demo Clinic Floor 1",
            "phone": "+919999900000",
            "shifts": shifts_cfg["shifts"],
            "blocked_slots": shifts_cfg["blocked_slots"],
            "policies": shifts_cfg["policies"],
            "active_dentists": shifts_cfg["active_dentists"],
            "total_chairs": shifts_cfg["total_chairs"],
        }

    def get_clinic_treatments_catalog_resource(self, clinic_id: str) -> Dict[str, Any]:
        return {"clinic_id": clinic_id, "treatments": self.treatments}

    def get_clinic_board_live_resource(self, clinic_id: str) -> Dict[str, Any]:
        return {"clinic_id": clinic_id, "live_board": self.get_live_clinic_board()}


# Global singleton instance of the clinical store
clinical_store = ClinicalStore()
