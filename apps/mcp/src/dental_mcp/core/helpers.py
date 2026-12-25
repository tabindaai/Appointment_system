"""Shared deterministic helpers for timezone formatting, IDs, categories, and name checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
import hashlib
import re
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

_IST_FIXED = timezone(timedelta(hours=5, minutes=30))
_EMPTY_CATEGORY_TOKENS = {"", "all", "any", "everything", "none", "null", "*"}

DEFAULT_CLINIC_POLICIES: Dict[str, int] = {
    "min_cancel_notice_hours": 4,
    "min_reschedule_notice_hours": 4,
    "max_reschedules_per_booking": 2,
    "late_arrival_grace_minutes": 15,
    "no_show_warning_threshold": 2,
    "no_show_lookback_days": 180,
}


def parse_iso_utc(iso_value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO 8601 timestamp string into a timezone-aware UTC datetime."""
    if not iso_value or not isinstance(iso_value, str):
        return None
    cleaned = iso_value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_clinic_timezone(tz_name: Optional[str] = None) -> tzinfo:
    """Resolve an IANA clinic timezone string safely on both Linux and Windows."""
    target = (tz_name or "Asia/Kolkata").strip() or "Asia/Kolkata"
    try:
        return ZoneInfo(target)
    except Exception:
        if target == "Asia/Kolkata":
            return _IST_FIXED
        return timezone.utc


def format_local_datetime(
    iso_value: Optional[str],
    tz_name: Optional[str] = None,
    *,
    include_date: bool = True,
) -> Optional[str]:
    """Convert an ISO 8601 timestamp into a clear spoken local time string (e.g. '10:30 AM IST, Wed 16 Dec 2026')."""
    parsed = parse_iso_utc(iso_value)
    if parsed is None:
        return None

    effective_tz_name = (tz_name or "Asia/Kolkata").strip() or "Asia/Kolkata"
    tz = resolve_clinic_timezone(effective_tz_name)
    local_dt = parsed.astimezone(tz)

    hour_12 = local_dt.hour % 12 or 12
    ampm = "AM" if local_dt.hour < 12 else "PM"
    abbr = local_dt.tzname()
    if not abbr or abbr.startswith(("+", "-")):
        abbr = "IST" if effective_tz_name == "Asia/Kolkata" else "LOCAL"

    time_part = f"{hour_12}:{local_dt.minute:02d} {ampm} {abbr}"
    if include_date:
        return f"{time_part}, {local_dt:%a %d %b %Y}"
    return time_part


def short_booking_ref(raw_id: Optional[str]) -> Optional[str]:
    """Return an 8-character spoken booking reference instead of a raw 36-character UUID."""
    if not raw_id or not isinstance(raw_id, str):
        return None
    compact = raw_id.strip().replace("-", "").upper()
    return compact[:8] if compact else None


def generate_idempotency_key(prefix: str, *parts: Optional[str]) -> str:
    """Create a deterministic server-side idempotency key from stable request attributes."""
    canonical = "|".join((p or "").strip() for p in parts)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}_{digest}"


def normalize_category_filter(value: Optional[str]) -> Optional[str]:
    """Treat placeholder category values like 'all' or '' as unfiltered (None)."""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.lower() in _EMPTY_CATEGORY_TOKENS:
        return None
    return cleaned


def detect_name_mismatch(claimed_name: Optional[str], stored_name: Optional[str]) -> bool:
    """Return True when a caller's stated name clearly differs from the existing patient record."""
    if not claimed_name or not stored_name:
        return False
    stored_clean = stored_name.strip().lower()
    if stored_clean in {"new patient", "guest", "unknown"}:
        return False

    claimed_tokens = set(re.findall(r"[a-z0-9]+", claimed_name.lower()))
    stored_tokens = set(re.findall(r"[a-z0-9]+", stored_clean))
    if not claimed_tokens or not stored_tokens:
        return False

    return not (claimed_tokens <= stored_tokens or stored_tokens <= claimed_tokens)


def resolve_clinic_policies(raw: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    """Merge clinic `settings_json` / `policies` payload with safe clinic policy defaults."""
    resolved = dict(DEFAULT_CLINIC_POLICIES)
    if not isinstance(raw, dict):
        return resolved

    nested = raw.get("policies")
    source = nested if isinstance(nested, dict) else raw
    for key, default_val in DEFAULT_CLINIC_POLICIES.items():
        if key in source and source[key] is not None:
            try:
                resolved[key] = max(0, int(source[key]))
            except (TypeError, ValueError):
                resolved[key] = default_val
    return resolved


def evaluate_cancel_or_reschedule_policy(
    *,
    action: str,
    scheduled_start_iso: Optional[str],
    policies: Optional[Dict[str, Any]] = None,
    reschedule_count: int = 0,
    is_patient_agent: bool = False,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Evaluate notice window and reschedule limits against clinic policies."""
    effective = resolve_clinic_policies(policies)
    current_time = now_utc or datetime.now(timezone.utc)
    start_dt = parse_iso_utc(scheduled_start_iso)
    hours_until_start: Optional[float] = (
        (start_dt - current_time).total_seconds() / 3600.0 if start_dt is not None else None
    )

    if action == "RESCHEDULE":
        max_reschedules = effective["max_reschedules_per_booking"]
        if max_reschedules > 0 and reschedule_count >= max_reschedules:
            if is_patient_agent:
                return {
                    "allowed": False,
                    "late_change": True,
                    "reason_code": "MAX_RESCHEDULES_REACHED",
                    "policy_notice": (
                        f"This appointment has already been rescheduled {reschedule_count} time(s) "
                        f"(limit: {max_reschedules}). Please ask reception staff to handle further changes."
                    ),
                }
            return {
                "allowed": True,
                "late_change": True,
                "reason_code": "MAX_RESCHEDULES_OVERRIDE",
                "policy_notice": (
                    f"Staff override: appointment exceeded the {max_reschedules}-reschedule limit "
                    f"(previous reschedules: {reschedule_count})."
                ),
            }

        min_reschedule_hours = effective["min_reschedule_notice_hours"]
        if hours_until_start is not None and hours_until_start < min_reschedule_hours:
            if is_patient_agent:
                return {
                    "allowed": False,
                    "late_change": True,
                    "reason_code": "LATE_RESCHEDULE_BLOCKED",
                    "policy_notice": (
                        f"Appointments within {min_reschedule_hours} hours of start time cannot be "
                        "self-rescheduled by callers. Please connect the caller to front-desk reception."
                    ),
                }
            return {
                "allowed": True,
                "late_change": True,
                "reason_code": "LATE_RESCHEDULE_OVERRIDE",
                "policy_notice": (
                    f"Late reschedule notice: moved less than {min_reschedule_hours} hours before "
                    "scheduled start (staff override)."
                ),
            }
        return {"allowed": True, "late_change": False, "reason_code": None, "policy_notice": None}

    if action == "CANCEL":
        min_cancel_hours = effective["min_cancel_notice_hours"]
        if hours_until_start is not None and hours_until_start < min_cancel_hours:
            return {
                "allowed": True,
                "late_change": True,
                "reason_code": "LATE_CANCELLATION",
                "policy_notice": (
                    f"Late cancellation notice: cancelled less than {min_cancel_hours} hours "
                    "before scheduled start."
                ),
            }

    return {"allowed": True, "late_change": False, "reason_code": None, "policy_notice": None}


def evaluate_late_arrival_policy(delay_minutes: int, grace_minutes: int) -> Dict[str, Any]:
    """Evaluate expected or actual arrival delay against clinic late-arrival grace period."""
    safe_grace = max(0, int(grace_minutes))
    within_grace = delay_minutes <= safe_grace
    warning = None
    if not within_grace:
        warning = (
            f"Delay of {delay_minutes} minute(s) exceeds the clinic's {safe_grace}-minute grace "
            "period. Reception or the doctor may swap or reschedule this slot."
        )
    return {
        "grace_period_minutes": safe_grace,
        "within_grace_period": within_grace,
        "policy_warning": warning,
    }


def evaluate_no_show_policy(no_show_count: int, threshold: int) -> Dict[str, Any]:
    """Flag repeat no-shows softly without blocking legitimate bookings."""
    safe_count = max(0, int(no_show_count or 0))
    safe_threshold = max(0, int(threshold or 0))
    high_risk = safe_threshold > 0 and safe_count >= safe_threshold
    warning = None
    if high_risk:
        warning = (
            f"Repeat no-show alert: this patient has {safe_count} recent missed visit(s) "
            f"(threshold: {safe_threshold}). Do not block booking, but confirm commitment clearly "
            "and highlight for Reception verification."
        )
    return {
        "no_show_count": safe_count,
        "high_no_show_risk": high_risk,
        "policy_warning": warning,
    }


def format_booking_policy_summary(policies: Optional[Dict[str, Any]] = None) -> str:
    """Build a caller-friendly policy notice shared during booking (excludes internal no-show flags)."""
    effective = resolve_clinic_policies(policies)
    reschedule_hrs = effective["min_reschedule_notice_hours"]
    cancel_hrs = effective["min_cancel_notice_hours"]
    max_reschedules = effective["max_reschedules_per_booking"]
    grace_mins = effective["late_arrival_grace_minutes"]
    if reschedule_hrs == cancel_hrs:
        notice_text = f"cancellations or reschedules require at least {reschedule_hrs} hours' notice"
    else:
        notice_text = (
            f"reschedules require at least {reschedule_hrs} hours' notice and cancellations "
            f"require at least {cancel_hrs} hours' notice"
        )
    return (
        f"Clinic policy: {notice_text} (up to {max_reschedules} reschedules per booking), "
        f"and there is a {grace_mins}-minute late-arrival grace period."
    )
