"""Context Management, JWT Decoding, and RBAC Enforcement for Dental MCP Server."""

from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import jwt
from pydantic import BaseModel, Field

from dental_mcp.core.config import ACTION_PERMISSIONS, TOOL_PERMISSIONS, UserRole, settings


class RequestContext(BaseModel):
    """Authenticated request context representing the caller."""

    clinic_id: str = Field(..., description="Clinic Tenant ID for multi-tenant isolation")
    user_id: str = Field(..., description="Authenticated user or agent ID")
    role: UserRole = Field(..., description="Verified role of the caller")
    patient_phone: Optional[str] = Field(None, description="Patient phone number (for patient agent sessions)")
    call_session_id: Optional[str] = Field(
        None, description="Optional voice call session UUID for tool audit logging"
    )
    raw_token: Optional[str] = Field(None, description="Original Bearer JWT token to forward to backend")


# Context variable holding the caller's context across asynchronous tool calls
_current_context: ContextVar[Optional[RequestContext]] = ContextVar(
    "current_request_context", default=None
)


def set_current_context(ctx: Optional[RequestContext]) -> None:
    """Set the active RequestContext for the current execution context."""
    _current_context.set(ctx)


def get_current_context() -> Optional[RequestContext]:
    """Retrieve the active RequestContext for the current execution context."""
    return _current_context.get()


def decode_and_validate_jwt(token: str) -> RequestContext:
    """Decode and validate a Bearer JWT, extracting clinic, user, and role claims."""
    if not token or not token.strip():
        raise ValueError("Missing or empty JWT token in Authorization header")

    clean_token = token.strip()
    if clean_token.lower().startswith("bearer "):
        clean_token = clean_token[7:].strip()

    decode_options = {
        "verify_signature": True,
        "verify_exp": True,
    }
    kwargs: Dict[str, Any] = {
        "key": settings.jwt_secret_key,
        "algorithms": [settings.jwt_algorithm],
        "options": decode_options,
    }
    if settings.jwt_audience:
        kwargs["audience"] = settings.jwt_audience
    if settings.jwt_issuer:
        kwargs["issuer"] = settings.jwt_issuer

    try:
        payload = jwt.decode(clean_token, **kwargs)
    except jwt.ExpiredSignatureError as e:
        raise ValueError("JWT token has expired. Please refresh your session.") from e
    except jwt.InvalidTokenError as e:
        raise ValueError(f"Invalid JWT token: {str(e)}") from e

    clinic_id = payload.get("clinic_id")
    if not clinic_id:
        raise ValueError("JWT claim 'clinic_id' is missing. Tenant isolation requires clinic_id.")

    user_id = payload.get("user_id") or payload.get("sub")
    if not user_id:
        raise ValueError("JWT claim 'user_id' (or 'sub') is missing.")

    role_str = payload.get("role")
    if not role_str:
        raise ValueError("JWT claim 'role' is missing.")

    try:
        role = UserRole(role_str)
    except ValueError as e:
        valid_roles = [r.value for r in UserRole]
        raise ValueError(f"Invalid role '{role_str}' in JWT. Allowed roles are: {valid_roles}") from e

    patient_phone = payload.get("patient_phone") or payload.get("caller_phone") or payload.get("phone")
    call_session_id = payload.get("call_session_id") or payload.get("call_sid")

    return RequestContext(
        clinic_id=clinic_id,
        user_id=user_id,
        role=role,
        patient_phone=patient_phone,
        call_session_id=call_session_id,
        raw_token=clean_token,
    )


def verify_tool_access(
    tool_name: str,
    context: Optional[RequestContext] = None,
    *,
    action: Optional[str] = None,
) -> RequestContext:
    """Verify that the caller has permission to invoke the specified tool (and optional sub-action)."""
    active_ctx = context or get_current_context()
    if active_ctx is None:
        raise PermissionError(
            f"Authentication required: No authenticated context available to run tool '{tool_name}'."
        )

    allowed_roles = TOOL_PERMISSIONS.get(tool_name)
    if allowed_roles is None:
        raise PermissionError(f"Tool '{tool_name}' is not configured in permission matrix.")

    if active_ctx.role not in allowed_roles:
        permitted_names = [r.value for r in allowed_roles]
        raise PermissionError(
            f"Access Denied: Role '{active_ctx.role.value}' is not authorized to call tool '{tool_name}'. "
            f"Permitted roles: {permitted_names}."
        )

    if action is not None:
        normalized_action = action.strip().upper()
        action_allowed_roles = ACTION_PERMISSIONS.get((tool_name, normalized_action))
        if action_allowed_roles is not None and active_ctx.role not in action_allowed_roles:
            permitted_action_names = sorted(r.value for r in action_allowed_roles)
            raise PermissionError(
                f"Access Denied: Role '{active_ctx.role.value}' is not authorized to call "
                f"'{tool_name}' with action='{normalized_action}'. "
                f"Permitted roles: {permitted_action_names}."
            )

    return active_ctx


def generate_test_jwt(
    role: UserRole = UserRole.PATIENT_AGENT,
    clinic_id: Optional[str] = None,
    user_id: Optional[str] = None,
    patient_phone: Optional[str] = None,
    expires_in_hours: int = 24,
) -> str:
    """Generate a signed test JWT for local testing and tool execution."""
    effective_phone = (
        "+15551234567"
        if patient_phone is None and role == UserRole.PATIENT_AGENT
        else patient_phone
    )
    payload: Dict[str, Any] = {
        "clinic_id": clinic_id or settings.default_clinic_id,
        "user_id": user_id or settings.default_user_id,
        "role": role.value,
        "exp": datetime.now(timezone.utc) + timedelta(hours=expires_in_hours),
        "iat": datetime.now(timezone.utc),
    }
    if effective_phone:
        payload["patient_phone"] = effective_phone
    if settings.jwt_audience:
        payload["aud"] = settings.jwt_audience
    if settings.jwt_issuer:
        payload["iss"] = settings.jwt_issuer

    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
