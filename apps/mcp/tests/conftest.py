"""Pytest configuration and shared fixtures for Dental MCP Server tests."""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Any, Callable
import jwt
import pytest
import httpx

# Add src directory to python search path
src_path = Path(__file__).resolve().parent.parent / "src"
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

from dental_mcp.core.config import settings, UserRole
from dental_mcp.core.context import RequestContext, set_current_context
from dental_mcp.data.gateway import backend_client


@pytest.fixture(autouse=True)
def reset_context():
    """Ensure context and backend transport are reset before and after every test."""
    set_current_context(None)
    backend_client.set_transport(None)
    yield
    set_current_context(None)
    backend_client.set_transport(None)


@pytest.fixture
def make_jwt_token() -> Callable[..., str]:
    """Helper to mint test JWT tokens with specific roles and claims."""
    def _generator(
        role: UserRole = UserRole.ADMIN,
        clinic_id: str = "clinic_001",
        user_id: str = "usr_test_123",
        patient_phone: str | None = None,
        expired: bool = False,
        secret: str | None = None,
    ) -> str:
        exp_time = (
            datetime.now(timezone.utc) - timedelta(hours=1)
            if expired
            else datetime.now(timezone.utc) + timedelta(hours=2)
        )
        payload = {
            "clinic_id": clinic_id,
            "user_id": user_id,
            "role": role.value,
            "exp": exp_time,
            "iat": datetime.now(timezone.utc),
        }
        if patient_phone:
            payload["patient_phone"] = patient_phone

        return jwt.encode(
            payload,
            secret or settings.jwt_secret_key,
            algorithm=settings.jwt_algorithm,
        )

    return _generator


@pytest.fixture
def patient_context() -> RequestContext:
    return RequestContext(
        clinic_id="clinic_001",
        user_id="patient_agent_session_1",
        role=UserRole.PATIENT_AGENT,
        patient_phone="+14155552671",
        raw_token="mock_patient_jwt",
    )


@pytest.fixture
def reception_context() -> RequestContext:
    return RequestContext(
        clinic_id="clinic_001",
        user_id="receptionist_sarah",
        role=UserRole.RECEPTION,
        raw_token="mock_reception_jwt",
    )


@pytest.fixture
def dentist_context() -> RequestContext:
    return RequestContext(
        clinic_id="clinic_001",
        user_id="dentist_dr_smith",
        role=UserRole.DENTIST,
        raw_token="mock_dentist_jwt",
    )


@pytest.fixture
def admin_context() -> RequestContext:
    return RequestContext(
        clinic_id="clinic_001",
        user_id="admin_user_main",
        role=UserRole.ADMIN,
        raw_token="mock_admin_jwt",
    )
