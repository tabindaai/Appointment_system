"""Tests for MCP Server Initialization, Middleware, Health Check, and Role Filtering."""

import json
import pytest
import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from dental_mcp.app.server import app, create_app, mcp, get_permitted_tools_for_role
from dental_mcp.core.config import settings, UserRole, TOOL_PERMISSIONS


def test_mcp_server_initialization():
    assert mcp.name == "Dental Clinic Operations MCP Server"
    assert len(TOOL_PERMISSIONS) == 19


def test_dynamic_role_tool_visibility():
    patient_tools = get_permitted_tools_for_role(UserRole.PATIENT_AGENT)
    # Check that patient tools include safe booking tools
    assert "get_clinic_info" in patient_tools
    assert "lookup_or_register_patient" in patient_tools
    assert "check_feasible_slots" in patient_tools
    assert "create_booking_request" in patient_tools
    assert "book_appointment" not in patient_tools
    assert "cancel_or_reschedule_request" in patient_tools
    assert "report_patient_running_late" in patient_tools
    assert "get_patient_treatment_journeys" in patient_tools
    assert len(patient_tools) == 8

    # Confirm sensitive staff tools are EXCLUDED from patient view
    assert "get_live_clinic_board" not in patient_tools
    assert "add_walk_in_patient" not in patient_tools
    assert "approve_recovery_proposal" not in patient_tools
    assert "simulate_emergency_triage" not in patient_tools
    assert "insert_emergency_visit" not in patient_tools

    # Reception should have direct booking and recovery approval
    reception_tools = get_permitted_tools_for_role(UserRole.RECEPTION)
    assert "book_appointment" in reception_tools
    assert "approve_recovery_proposal" in reception_tools
    assert "add_walk_in_patient" in reception_tools

    # Admin has all 19 tools
    admin_tools = get_permitted_tools_for_role(UserRole.ADMIN)
    assert len(admin_tools) == 19


@pytest.mark.asyncio
async def test_health_check_endpoint():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["tools_count"] == 19


@pytest.mark.asyncio
async def test_info_endpoint():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/info")
        assert response.status_code == 200
        data = response.json()
        assert "tools" in data
        assert len(data["tools"]) == 19


@pytest.mark.asyncio
async def test_auth_middleware_tenant_mismatch(make_jwt_token):
    token = make_jwt_token(clinic_id="clinic_alpha", role=UserRole.ADMIN)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Clinic-ID": "clinic_beta",  # Mismatch!
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/mcp", headers=headers)
        assert response.status_code == 403
        data = response.json()
        assert data["error"] == "TENANT_MISMATCH"


@pytest.mark.asyncio
async def test_cors_preflight_allows_browser_headers():
    headers = {
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Authorization, X-Clinic-ID, Content-Type",
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.options("/mcp", headers=headers)
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == "*"
        allowed_headers = response.headers.get("access-control-allow-headers", "").lower()
        assert "authorization" in allowed_headers
        assert "x-clinic-id" in allowed_headers


@pytest.mark.asyncio
async def test_streamable_http_end_to_end_initialize_list_and_call(make_jwt_token, monkeypatch):
    monkeypatch.setattr(settings, "use_local_clinical_store", True)
    test_app = create_app()
    token = make_jwt_token(clinic_id="clinic_e2e_001", user_id="voice_llm_1", role=UserRole.PATIENT_AGENT)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Clinic-ID": "clinic_e2e_001",
    }

    async with test_app.router.lifespan_context(test_app):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=test_app),
            base_url="https://demo.ngrok-free.dev",
            headers=headers,
        ) as http_client:
            async with streamable_http_client(
                "https://demo.ngrok-free.dev/mcp",
                http_client=http_client,
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()

                    tools_result = await session.list_tools()
                    tool_names = [t.name for t in tools_result.tools]
                    assert len(tool_names) == 19
                    assert "get_treatment_catalog" in tool_names
                    assert "get_clinic_info" in tool_names
                    assert "create_booking_request" in tool_names

                    # Allowed tool for PATIENT_AGENT succeeds over live HTTP /mcp
                    catalog_call = await session.call_tool("get_treatment_catalog", {})
                    catalog_payload = json.loads(catalog_call.content[0].text)
                    assert catalog_payload["total_count"] >= 1

                    # Staff-only tool enforces RBAC using JWT context propagated across MCP session
                    denied_call = await session.call_tool("get_live_clinic_board", {})
                    denied_payload = json.loads(denied_call.content[0].text)
                    assert denied_payload["error_code"] == "PERMISSION_DENIED"
