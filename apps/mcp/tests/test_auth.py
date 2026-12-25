"""Tests for JWT Authentication, Role Resolution, and Access Control."""

import pytest
from dental_mcp.core.config import TOOL_PERMISSIONS, UserRole, settings
from dental_mcp.core.context import (
    decode_and_validate_jwt,
    verify_tool_access,
    RequestContext,
    set_current_context,
)


def test_valid_jwt_decoding(make_jwt_token):
    token = make_jwt_token(
        role=UserRole.RECEPTION,
        clinic_id="clinic_456",
        user_id="staff_123",
        patient_phone="+14155551234",
    )
    ctx = decode_and_validate_jwt(token)
    assert ctx.clinic_id == "clinic_456"
    assert ctx.user_id == "staff_123"
    assert ctx.role == UserRole.RECEPTION
    assert ctx.patient_phone == "+14155551234"
    assert ctx.raw_token == token


def test_jwt_with_bearer_prefix(make_jwt_token):
    token = make_jwt_token(role=UserRole.ADMIN)
    ctx = decode_and_validate_jwt(f"Bearer {token}")
    assert ctx.role == UserRole.ADMIN


def test_expired_jwt_raises_error(make_jwt_token):
    expired_token = make_jwt_token(role=UserRole.DENTIST, expired=True)
    with pytest.raises(ValueError, match="expired"):
        decode_and_validate_jwt(expired_token)


def test_invalid_signature_raises_error(make_jwt_token):
    token = make_jwt_token(role=UserRole.DENTIST, secret="wrong-secret-key-at-least-32-bytes-long!")
    with pytest.raises(ValueError, match="Invalid JWT token"):
        decode_and_validate_jwt(token)


def test_empty_token_raises_error():
    with pytest.raises(ValueError, match="Missing or empty"):
        decode_and_validate_jwt("")


def test_missing_clinic_id(make_jwt_token):
    import jwt
    from dental_mcp.core.config import settings
    # Mint token without clinic_id
    payload = {"user_id": "usr_1", "role": "ADMIN"}
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")
    with pytest.raises(ValueError, match="clinic_id"):
        decode_and_validate_jwt(token)


def test_missing_role(make_jwt_token):
    import jwt
    from dental_mcp.core.config import settings
    payload = {"clinic_id": "c1", "user_id": "usr_1"}
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")
    with pytest.raises(ValueError, match="role"):
        decode_and_validate_jwt(token)


def test_invalid_role_enum():
    import jwt
    from dental_mcp.core.config import settings
    payload = {"clinic_id": "c1", "user_id": "usr_1", "role": "SUPER_HACKER"}
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")
    with pytest.raises(ValueError, match="Invalid role"):
        decode_and_validate_jwt(token)


def test_verify_tool_access_success(patient_context, reception_context, admin_context):
    # check_feasible_slots allows PATIENT_AGENT
    ctx = verify_tool_access("check_feasible_slots", patient_context)
    assert ctx.role == UserRole.PATIENT_AGENT

    # approve_recovery_proposal allows RECEPTION
    ctx = verify_tool_access("approve_recovery_proposal", reception_context)
    assert ctx.role == UserRole.RECEPTION

    # ADMIN has access to all tools
    for tool_name in TOOL_PERMISSIONS.keys():
        ctx = verify_tool_access(tool_name, admin_context)
        assert ctx.role == UserRole.ADMIN


def test_verify_tool_access_denied_for_patient_on_staff_tools(patient_context):
    # Patient Agent attempting to approve recovery proposals
    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("approve_recovery_proposal", patient_context)

    # Patient Agent attempting to view live clinic board
    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("get_live_clinic_board", patient_context)

    # Patient Agent attempting to extend active treatment
    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("extend_active_treatment", patient_context)


def test_verify_tool_access_denied_for_dentist_on_booking(dentist_context, patient_context):
    # Direct booking is restricted strictly to RECEPTION and ADMIN
    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("book_appointment", dentist_context)
    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("book_appointment", patient_context)


def test_verify_tool_access_no_context():
    set_current_context(None)
    with pytest.raises(PermissionError, match="Authentication required"):
        verify_tool_access("check_feasible_slots", None)


def test_cancel_or_reschedule_action_permissions(
    patient_context, reception_context, dentist_context, admin_context
):
    # Direct CANCEL is strictly restricted to RECEPTION and ADMIN
    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("cancel_or_reschedule_request", patient_context, action="CANCEL")

    with pytest.raises(PermissionError, match="Access Denied"):
        verify_tool_access("cancel_or_reschedule_request", dentist_context, action="CANCEL")

    assert (
        verify_tool_access("cancel_or_reschedule_request", reception_context, action="CANCEL").role
        == UserRole.RECEPTION
    )
    assert (
        verify_tool_access("cancel_or_reschedule_request", admin_context, action="CANCEL").role
        == UserRole.ADMIN
    )

    # RESCHEDULE option lookup remains allowed for PATIENT_AGENT
    assert (
        verify_tool_access("cancel_or_reschedule_request", patient_context, action="RESCHEDULE").role
        == UserRole.PATIENT_AGENT
    )


def test_jwt_accepts_call_sid_fallback():
    import jwt

    call_sid = "11111111-2222-3333-4444-555555555555"
    payload = {
        "clinic_id": "clinic_456",
        "user_id": "voice-gateway",
        "role": "PATIENT_AGENT",
        "call_sid": call_sid,
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")
    ctx = decode_and_validate_jwt(token)
    assert ctx.call_session_id == call_sid
