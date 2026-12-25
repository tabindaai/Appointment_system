# Dental Clinic MCP Server — Client & Backend Integration Guide

This guide covers **both sides** of integrating with the **Dental Clinic Operations MCP Server** (`dental-clinic-mcp`):
1. **AI / MCP Client Integration (for `voice-exotel`, Pipecat/Groq agents, and Staff Copilots)** — how to connect to `/mcp`, authenticate with JWT + `X-Clinic-ID`, filter tools by role, call the 19 tools, read the 3 resources, load the 2 prompts, and handle `MCPToolError` responses.
2. **Backend HTTP Contract (`dental-backend` FastAPI)** — every endpoint path, request body, response payload, and env alignment rule when `USE_LOCAL_CLINICAL_STORE=false`.

---

## Part 1: Connecting Your AI as an MCP Client

### 1.1 Server Endpoints & Transport

The MCP server runs on port **`8001`** (`MCP_SERVER_PORT=8001`) using **MCP Streamable HTTP** transport:

| Route | Auth Required | Purpose |
| --- | --- | --- |
| `POST /mcp` (and `GET`/`DELETE /mcp`) | Yes (`JWT` + `X-Clinic-ID`) | Official Streamable HTTP endpoint for AI agents (`initialize`, `tools/list`, `tools/call`, `resources/read`, `prompts/get`) |
| `GET /health` | No | Readiness probe (`status`, `backend_url`, `database_enabled`, `tools_count`) |
| `GET /info` | No | Returns all 19 tools and their `allowed_roles` list (use this to filter tools per AI role before sending schemas to an LLM) |
| `GET /` | No | Browser status page |

**Base URLs:**
- Local machine: `http://127.0.0.1:8001/mcp`
- Docker container talking to host: `http://host.docker.internal:8001/mcp`
- Public tunnel (ngrok): `https://<your-domain>/mcp`

---

### 1.2 Required Headers & JWT Contract

Every request to `/mcp` must include:

| Header | Required | Value | Notes |
| --- | --- | --- | --- |
| `Authorization` | Yes (in non-dev; recommended always) | `Bearer <HS256_JWT>` | Must be signed with `JWT_SECRET_KEY` (must match `dental-backend`'s `SERVICE_JWT_SECRET`) |
| `X-Clinic-ID` | Yes (when present, must match JWT) | `<clinic_uuid>` | Verified by `JWTAuthMiddleware` against JWT `clinic_id` (`403 TENANT_MISMATCH` if different) |
| `Content-Type` | Yes | `application/json` | Handled automatically by MCP Python SDK |
| `Accept` | Yes | `application/json, text/event-stream` | Handled automatically by MCP Python SDK |
| `Mcp-Session-Id` | After `initialize` | Session ID returned by server | Handled automatically by `ClientSession` |

#### Expected JWT Claims (`HS256`)

Validated by `core/context.py::decode_and_validate_jwt()`:

| Claim | Required | Description |
| --- | --- | --- |
| `clinic_id` | Yes | Clinic tenant UUID (`401 INVALID_TOKEN` if missing) |
| `user_id` (or `sub`) | Yes | Actor / agent identifier (use `"voice-gateway"` or a real `dental.users.id` UUID) |
| `role` | Yes | One of: `"PATIENT_AGENT"`, `"RECEPTION"`, `"DENTIST"`, `"ADMIN"` |
| `patient_phone` | Recommended for `PATIENT_AGENT` | Also accepts `caller_phone` or `phone`. Locks `lookup_or_register_patient` to that patient's phone only |
| `call_session_id` (fallback: `call_sid`) | Optional | UUID recorded in PostgreSQL `mcp.tool_audit_logs.call_session_id` (falls back to saving unlinked row if missing in `voice.call_sessions`) |
| `exp` / `iat` | Yes | Expiration timestamp (`exp` verified automatically) |
| `aud` / `iss` | Conditional | Verified if `JWT_AUDIENCE` / `JWT_ISSUER` are set (`dental-clinic-mcp` / `dental-clinic-auth-service`) |

> **Ready-made Voice Bot token alignment (`dental-backend`):**
> `POST /api/v1/voice/session-token` on `dental-backend` mints an `HS256` token containing `clinic_id`, `role="PATIENT_AGENT"`, `user_id="voice-gateway"`, `patient_id`, `patient_phone`, `aud`, `iss`, `iat`, and `exp` signed with `SERVICE_JWT_SECRET`.
> - Ensure `app.include_router(voice.router)` is enabled in `dental-backend/app/main.py` and the voice settings (`VOICE_GATEWAY_SECRET`, `VOICE_TOKEN_TTL_SECS`, `VOICE_BOOKING_REQUEST_TTL_HOURS`, `VOICE_MAX_PENDING_PER_PATIENT`, `VOICE_REQUIRE_IDENTITY_CHECK`) are defined in `dental-backend/app/config.py` so `/api/v1/voice/session-token` and `/api/v1/booking-requests` do not `404` or `500`.
> - Make sure `JWT_SECRET_KEY`, `JWT_AUDIENCE`, and `JWT_ISSUER` in `mcp-tools/apps/mcp/.env` **match** `SERVICE_JWT_SECRET`, `SERVICE_JWT_AUDIENCE`, and `SERVICE_JWT_ISSUER` in `dental-backend/.env` so MCP both verifies the token and forwards it cleanly to `dental-backend`.
> *(Note: MCP currently verifies HS256 tokens via `JWT_SECRET_KEY`, not ZITADEL RS256 JWKS directly—use HS256 service tokens when calling `/mcp`.)*

---

### 1.3 Python MCP Client Example (SDK `mcp>=2.3.0`)

Use this pattern in `voice-exotel/src/mcp/moviq_mcp_client.py` (note that `mcp==2.3.0`'s `streamable_http_client` receives auth headers through `httpx2.AsyncClient`, not as a direct `headers=` argument):

```python
import json
import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def fetch_permitted_tool_names(base_url: str, role: str) -> set[str]:
    """Query /info once to filter which tools should be exposed to the LLM for this role."""
    async with httpx.AsyncClient(timeout=3.0) as client:
        resp = await client.get(f"{base_url.rstrip('/')}/info")
        resp.raise_for_status()
        catalog = resp.json()["tools"]
    return {
        name for name, meta in catalog.items() if role in meta["allowed_roles"]
    }


async def run_mcp_call(
    mcp_base_url: str,
    jwt_token: str,
    clinic_id: str,
    role: str = "PATIENT_AGENT",
) -> None:
    headers = {
        "Authorization": f"Bearer {jwt_token}",
        "X-Clinic-ID": clinic_id,
    }
    permitted_names = await fetch_permitted_tool_names(mcp_base_url, role)

    async with httpx2.AsyncClient(headers=headers, timeout=10.0) as http_client:
        async with streamable_http_client(
            f"{mcp_base_url.rstrip('/')}/mcp",
            http_client=http_client,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                # 1. List tools and keep only those allowed for the current caller role
                tools_result = await session.list_tools()
                llm_tools = [t for t in tools_result.tools if t.name in permitted_names]

                # 2. Optional: preload clinic schedule & procedures from MCP Resources
                shifts_res = await session.read_resource(f"clinic://{clinic_id}/config/shifts")
                catalog_res = await session.read_resource(f"clinic://{clinic_id}/treatments/catalog")

                # 3. Optional: fetch standardized intake guardrail prompt
                prompt_res = await session.get_prompt(
                    "intake_booking_prompt",
                    arguments={"patient_name": "Sara", "symptoms": "toothache"},
                )

                # 4. Call a tool
                tool_res = await session.call_tool(
                    "get_treatment_catalog",
                    arguments={},
                )
                payload = json.loads(tool_res.content[0].text)
                if "error_code" in payload:
                    # Handle structured MCPToolError cleanly
                    print("MCP Error:", payload["error_code"], payload["message"])
                else:
                    print("Catalog:", payload)
```

> **Important for LLM Tool Binding:**
> `session.list_tools()` returns all **19 tools** on the MCP wire, and RBAC is enforced when a tool is invoked (`PERMISSION_DENIED` if unauthorized). Filtering with `/info` (or `TOOL_PERMISSIONS` per role) ensures the Voice Bot LLM only sees the **8 patient-safe tools** instead of front-desk or emergency tools (`book_appointment` is restricted to `RECEPTION` / `ADMIN`; patient calls use `create_booking_request`).

---

### 1.4 Role Permissions & Guardrails Summary (All 19 Tools)

| Group | Tool Name | `PATIENT_AGENT` | `RECEPTION` | `DENTIST` | `ADMIN` | Key Guardrail / Constraint |
| --- | --- | :-: | :-: | :-: | :-: | --- |
| A | `get_clinic_info` | Yes | Yes | Yes | Yes | Returns clinic name, `timezone`, address, phone, shifts, dentists, chairs, upcoming `blocked_slots`, and clinic `policies` |
| A | `lookup_or_register_patient` | Yes* | Yes | Yes | Yes | *`PATIENT_AGENT` locked to `patient_phone`; flags `name_mismatch` and soft repeat `high_no_show_risk` warnings |
| A | `get_treatment_catalog` | Yes | Yes | Yes | Yes | Optional `category` filter (`"all"`/`""` treated as unfiltered) |
| A | `check_feasible_slots` | Yes | Yes | Yes | Yes | Returns `start_time_local` / `display_label` in clinic timezone alongside ISO UTC |
| A | `create_booking_request` | Yes | — | — | Yes | Submits staff-approval booking request (`POST /api/v1/booking-requests`), auto-generates `idempotency_key` & `booking_ref` |
| A | `book_appointment` | — | Yes | — | Yes | Reception/Admin direct booking (`POST /api/v1/appointments`); optional `idempotency_key` (auto-generated if omitted); returns `booking_ref` & local IST times; HTTP `409` returns `BOOKING_SLOT_CONFLICT` |
| A | `cancel_or_reschedule_request` | `RESCHEDULE` only | Yes | — | Yes | `action="CANCEL"` restricted strictly to `RECEPTION`/`ADMIN`; accepts `new_start_time` or `preferred_new_date` and enforces notice-window / reschedule-cap policies |
| B | `get_live_clinic_board` | — | Yes | Yes | Yes | Optional `shift_id`, `dentist_id` |
| B | `add_walk_in_patient` | — | Yes | — | Yes | `urgency`: `ROUTINE` or `PRIORITY` |
| B | `update_appointment_status` | — | Yes | Yes | Yes | `new_status`: `ARRIVED`, `WAITING`, `IN_TREATMENT`, `COMPLETED`, `NO_SHOW`; evaluates arrival grace period |
| B | `report_patient_running_late` | Yes | Yes | — | Yes | `expected_delay_minutes`: `1`–`180`; flags `within_grace_period` & `policy_warning` against clinic grace limit |
| B | `extend_active_treatment` | — | Yes | Yes | Yes | `extra_minutes`: `5`–`60` |
| C | `simulate_emergency_triage` | — | Yes | Yes | Yes | Non-mutating dry-run; `est_duration_min`: `15`, `20`, or `30` |
| C | `insert_emergency_visit` | — | Yes | Yes | Yes | `est_duration_min`: `10`–`60`; fails with `STAFF_CONFIRMATION_REQUIRED` if `confirmed_by_staff=False` |
| C | `get_pending_recovery_proposals` | — | Yes | Yes | Yes | Optional `shift_id` filter |
| C | `approve_recovery_proposal` | — | Yes | — | Yes | Human-only sign-off (`DENTIST` and `PATIENT_AGENT` excluded) |
| D | `get_patient_treatment_journeys` | Yes | Yes | Yes | Yes | Returns multi-session journey progress + steps |
| D | `send_approved_patient_notice` | — | Yes | — | Yes | `template_type`: `REMINDER`, `DELAY_NOTICE`, or `SLOT_OFFER` + `idempotency_key` |
| D | `get_daily_operations_summary` | — | — | Yes | Yes | `date`: `YYYY-MM-DD` |

---

### 1.5 MCP Resources & Prompts Exposed to Clients

#### 3 Read-Only URI Resources (`session.read_resource(uri)`)

| Resource URI | Purpose | `dental-backend` Route |
| --- | --- | --- |
| `clinic://{clinic_id}/config/shifts` | Current shift windows, active dentists, total chairs, buffers | `GET /api/v1/clinics/{clinic_id}/config/shifts` |
| `clinic://{clinic_id}/treatments/catalog` | Procedure list, durations, multi-session rules | `GET /api/v1/clinics/{clinic_id}/treatments/catalog` |
| `clinic://{clinic_id}/board/live` | Live capacity bar, chair occupancy, waiting queue (`ADMIN`/`DENTIST`/`RECEPTION`) | `GET /api/v1/clinics/{clinic_id}/board/live` |

#### 2 Reusable Prompts (`session.get_prompt(name, arguments)`)

| Prompt Name | Arguments | Purpose |
| --- | --- | --- |
| `intake_booking_prompt` | `patient_name?`, `symptoms?` | Instructs Voice/Intake AI: call `get_clinic_info()` if needed -> verify phone & check `name_mismatch` -> check catalog -> query `check_feasible_slots` & speak IST times -> prefer `create_booking_request` (`idempotency_key` auto-generated) and share `booking_ref` |
| `disruption_briefing_prompt` | `proposal_id`, `trigger_reason` | Instructs Reception Copilot to summarize 3 recovery options (Buffer Absorption, Arrival Shifting, Non-Urgent Deferral) and wait for human approval |

---

### 1.6 Structured Error Format (`MCPToolError`)

MCP tools catch domain/validation/network errors and return JSON in this shape instead of crashing the session:

```json
{
  "error_code": "BOOKING_SLOT_CONFLICT",
  "message": "Selected slot overlaps with existing booking.",
  "actionable_next_steps": [
    "Call check_feasible_slots to fetch current unbooked slots.",
    "Offer the caller one of the alternative times returned in hints."
  ],
  "recovery_hints": {
    "next_slots": ["2026-12-10T10:30:00Z"]
  }
}
```

**Error Codes:** `PERMISSION_DENIED`, `POLICY_VIOLATION`, `VALIDATION_ERROR`, `CROSS_TENANT_PATIENT_ACCESS_BLOCKED`, `STAFF_CONFIRMATION_REQUIRED`, `BOOKING_SLOT_CONFLICT`, `RATE_LIMIT_EXCEEDED` (`429`), `BACKEND_TIMEOUT` (`504`, SLA `3.0s`), `BACKEND_UNAVAILABLE` (`503`), `BACKEND_ERROR`.

---

## Part 2: Backend HTTP Contract (`mcp-tools` -> `dental-backend`)

### 2.1 Centralized Routing Files

All HTTP URL paths and transport logic between MCP and `dental-backend` live in `mcp-tools/apps/mcp/src/dental_mcp/data/`:

- **URL Paths & Exceptions:** [`src/dental_mcp/data/endpoints.py`](src/dental_mcp/data/endpoints.py) (`class BackendEndpoints`)
- **Mode Router + DB Audit Logs:** [`src/dental_mcp/data/gateway.py`](src/dental_mcp/data/gateway.py) (`class ClinicalGateway`)
- **HTTP Client Wrapper:** [`src/dental_mcp/data/http_client.py`](src/dental_mcp/data/http_client.py) (`class HttpBackendClient`, disables OS proxy via `trust_env=False` for `localhost`/`127.0.0.1`)

When `USE_LOCAL_CLINICAL_STORE=false`, MCP forwards every tool and resource call to `CLINIC_BACKEND_BASE_URL` with:
- `Content-Type: application/json`
- `Accept: application/json`
- `X-Clinic-ID: <clinic_id>`
- `Authorization: Bearer <token>`

### 2.2 Backend Endpoint Specifications (19 Tools + 3 Resources)

#### Group A: Clinic Info, Patient Lookup, Capacity & Booking

1. **`get_clinic_info`** -> `GET /api/v1/clinics/{clinic_id}/config/shifts` (+ `dental.clinics` / `dental.blocked_slots` metadata fallback when `MCP_DATABASE_URL` is set)
   - Response (`200`): `{"clinic_id", "clinic_name", "timezone", "address", "phone", "shifts", "blocked_slots", "policies", "active_dentists", "total_chairs"}`
   - **Backend Alignment Note:** For HTTP-only MCP mode (without `MCP_DATABASE_URL` direct DB reads), `GET /api/v1/clinics/{clinic_id}/config/shifts` in `dental-backend` should include `clinic_name`, `timezone`, `address`, `phone`, upcoming `blocked_slots`, and `policies` directly in its HTTP JSON response rather than only `shifts`, `active_dentists`, and `total_chairs`.
   - **Per-Clinic Policies (`Clinic.settings_json["policies"]`):** Defaults to `min_cancel_notice_hours=4`, `min_reschedule_notice_hours=4`, `max_reschedules_per_booking=2`, `late_arrival_grace_minutes=15`, `no_show_warning_threshold=2`, `no_show_lookback_days=180` (see Section 2.3).

2. **`lookup_or_register_patient`** -> `POST /api/v1/patients/lookup-or-register`
   - Body: `{"phone": "+919876543210", "full_name": "Jane Doe", "notes": "Prefers morning slots"}`
   - Response (`200`): `{"patient_id", "phone", "full_name", "is_new_registration", "name_mismatch", "claimed_name", "verification_warning", "no_show_count", "high_no_show_risk", "policy_warning", "active_treatment_journeys": [...], "upcoming_appointments": [...]}` (with `scheduled_start_local` added per upcoming appointment; `dental-backend` should return `no_show_count` for HTTP-only parity, or MCP queries `shared_db` when `MCP_DATABASE_URL` is set)

3. **`get_treatment_catalog`** -> `GET /api/v1/treatments/catalog` (optional `?category=...`; `"all"` / `""` normalized to unfiltered)
   - Response (`200`): `{"procedures": [{"treatment_type_id", "name", "category", "duration_minutes", "multi_session", "total_sessions", "description"}], "total_count": 1}`

4. **`check_feasible_slots`** -> `GET /api/v1/capacity/feasible-slots`
   - Query params: `date` (`YYYY-MM-DD`), `treatment_type_id`, `dentist_id?`, `shift_preference` (`MORNING` | `EVENING` | `ANY`)
   - Response (`200`): `{"date", "treatment_type_id", "timezone", "feasible_slots": [{"start_time", "end_time", "start_time_local", "end_time_local", "display_label", "timezone", "dentist_id", "dentist_name", "chair_id", "chair_name"}], "remaining_capacity_minutes"}`

5. **`create_booking_request`** -> `POST /api/v1/booking-requests`
   - Body: `{"patient_id", "treatment_type_id", "scheduled_start", "idempotency_key", "dentist_id?", "notes?"}` (`idempotency_key` auto-generated deterministically by MCP if omitted; requires `voice.router` enabled in `dental-backend/app/main.py` and a `PATIENT_AGENT` JWT carrying `patient_id`, such as one minted by `POST /api/v1/voice/session-token`)
   - Response (`200`): `{"request_id", "booking_ref", "status", "patient_id", "patient_name", "treatment_type_id", "dentist_id", "requested_start", "requested_start_local", "timezone", "expires_at", "expires_at_local", "identity_check", "notes", "policy_summary", "message"}`

6. **`book_appointment`** -> `POST /api/v1/appointments` (`RECEPTION`, `ADMIN` only; patient agents use `create_booking_request`)
   - Body: `{"patient_id", "treatment_type_id", "scheduled_start", "idempotency_key", "dentist_id?", "chair_id?", "journey_id?"}` (`idempotency_key` optional in MCP input; auto-generated deterministically if omitted)
   - Response (`200`): `{"appointment_id", "booking_ref", "status", "patient_id", "treatment_type_id", "dentist_id", "chair_id", "scheduled_start", "scheduled_end", "scheduled_start_local", "scheduled_end_local", "timezone", "confirmation_status", "policy_summary"}`
   - Conflict (`409`): `{"detail": "...", "feasible_alternatives": {...}}` -> mapped to `BOOKING_SLOT_CONFLICT`

7. **`cancel_or_reschedule_request`** -> `POST /api/v1/appointments/{appointment_id}/cancel-or-reschedule`
   - Body: `{"action": "CANCEL" | "RESCHEDULE", "reason": "...", "preferred_new_date": "YYYY-MM-DD" | null, "new_start_time": "ISO-8601" | null}` (`new_start_time` only allowed when `action == "RESCHEDULE"`)
   - Response (`200`): `{"appointment_id", "booking_ref", "action", "status", "reason", "new_start_time", "new_start_time_local", "timezone", "feasible_alternative_slots": [...] | null, "late_change", "policy_notice", "message"}`
   - Conflict (`409`): `{"detail": "...", "feasible_alternatives": [...]}` -> mapped to `BOOKING_SLOT_CONFLICT` with `recovery_hints`
   - **Backend Alignment Note:** MCP already blocks `PATIENT_AGENT` from sending `action="CANCEL"` (`PERMISSION_DENIED`) and enforces notice-window / reschedule-cap policies when appointment state is readable via DB/store. `dental-backend` must also:
     - Reject `PATIENT_AGENT` `action="CANCEL"` directly with HTTP `403` (`PERMISSION_DENIED`).
     - Enforce per-clinic `min_cancel_notice_hours`, `min_reschedule_notice_hours`, and `max_reschedules_per_booking` on API & frontend callers: when rejecting a policy violation, return HTTP `403` with `{"error_code": "POLICY_VIOLATION", "detail": "..."}` (or HTTP `422` whose `detail` mentions `"policy"`, `"notice window"`, or `"reschedule limit"`) so MCP maps it cleanly to `POLICY_VIOLATION`; on overrides/cancellations, return `late_change` and `policy_notice`.

#### Group B: Live Floor Operations

8. **`get_live_clinic_board`** -> `GET /api/v1/operations/live-board` (`?shift_id=&dentist_id=`)
9. **`add_walk_in_patient`** -> `POST /api/v1/operations/walk-in` (`{"patient_id", "treatment_type_id", "urgency", "notes?"}`)
10. **`update_appointment_status`** -> `PATCH /api/v1/appointments/{appointment_id}/status` (`{"new_status", "actual_timestamp?"}`) -> Response adds `grace_period_minutes`, `within_grace_period`, `policy_warning` on `ARRIVED` / `NO_SHOW`
11. **`report_patient_running_late`** -> `POST /api/v1/appointments/{appointment_id}/running-late` (`{"expected_delay_minutes"}`) -> Response adds `grace_period_minutes`, `within_grace_period`, `policy_warning` evaluated against clinic `late_arrival_grace_minutes`
12. **`extend_active_treatment`** -> `POST /api/v1/appointments/{appointment_id}/extend-treatment` (`{"extra_minutes", "reason?"}`)

#### Group C: Emergency & Recovery

13. **`simulate_emergency_triage`** -> `POST /api/v1/recovery/simulate-triage` (`{"patient_id", "clinical_note", "est_duration_min"}`)
14. **`insert_emergency_visit`** -> `POST /api/v1/recovery/insert-emergency` (`{"patient_id", "clinical_note", "est_duration_min", "confirmed_by_staff"}`)
15. **`get_pending_recovery_proposals`** -> `GET /api/v1/recovery/proposals` (`?shift_id=`)
16. **`approve_recovery_proposal`** -> `POST /api/v1/recovery/proposals/{proposal_id}/approve` (`{"selected_option_id", "send_notifications"}`)

#### Group D: Journeys, Messaging & Analytics

17. **`get_patient_treatment_journeys`** -> `GET /api/v1/patients/{patient_id}/journeys`
18. **`send_approved_patient_notice`** -> `POST /api/v1/notifications/send-approved-notice` (`{"appointment_id", "template_type", "idempotency_key"}`)
19. **`get_daily_operations_summary`** -> `GET /api/v1/analytics/daily-summary?date=YYYY-MM-DD`

#### Read-Only Resource Endpoints

20. `clinic://{clinic_id}/config/shifts` -> `GET /api/v1/clinics/{clinic_id}/config/shifts`
21. `clinic://{clinic_id}/treatments/catalog` -> `GET /api/v1/clinics/{clinic_id}/treatments/catalog`
22. `clinic://{clinic_id}/board/live` -> `GET /api/v1/clinics/{clinic_id}/board/live`

### 2.3 Per-Clinic Scheduling Policies Contract (`dental.clinics.settings_json["policies"]`)

MCP reads configurable per-clinic policies from `GET /api/v1/clinics/{clinic_id}/config/shifts` (`"policies"`) and `dental.clinics.settings_json["policies"]`, falling back to the defaults below:

```json
{
  "min_cancel_notice_hours": 4,
  "min_reschedule_notice_hours": 4,
  "max_reschedules_per_booking": 2,
  "late_arrival_grace_minutes": 15,
  "no_show_warning_threshold": 2,
  "no_show_lookback_days": 180
}
```

Recommended `dental-backend` endpoints for UI & HTTP parity:
- `GET /api/v1/clinics/{clinic_id}/policies` — return active `policies` object (merged with defaults above).
- `PATCH /api/v1/clinics/{clinic_id}/policies` (`ADMIN` only) — persist updated keys inside `Clinic.settings_json["policies"]`.
- `GET /api/v1/clinics/{clinic_id}/config/shifts` — include `"policies"` alongside `"clinic_name"`, `"timezone"`, `"address"`, `"phone"`, and upcoming `"blocked_slots"`.

---

## Part 3: Matching `.env` Setup & End-to-End Test Checklist

### 3.1 `mcp-tools/apps/mcp/.env` (Live Integration Mode)

```env
MCP_SERVER_HOST=0.0.0.0
MCP_SERVER_PORT=8001
MCP_ENDPOINT_PATH=/mcp
ENVIRONMENT=development

# Backend FastAPI (dental-backend)
CLINIC_BACKEND_BASE_URL=http://127.0.0.1:8000
USE_LOCAL_CLINICAL_STORE=false
BACKEND_TIMEOUT_SECONDS=3.0

# Must match dental-backend SERVICE_JWT_SECRET / SERVICE_JWT_AUDIENCE / SERVICE_JWT_ISSUER
JWT_SECRET_KEY=your-shared-production-secret-key-at-least-32-bytes
JWT_ALGORITHM=HS256
JWT_AUDIENCE=dental-clinic-mcp
JWT_ISSUER=dental-clinic-auth-service

# Shared PostgreSQL via PgBouncer (writes mcp.tool_audit_logs)
MCP_DATABASE_URL=postgresql+asyncpg://mcp_svc:<mcp_svc_password>@127.0.0.1:6432/shared_db
USE_DB_AUDIT_LOGS=true

# Seeded clinic & user UUIDs (optional dev fallback)
DEFAULT_CLINIC_ID=<seeded-clinic-uuid>
DEFAULT_USER_ID=<seeded-user-uuid>
```

### 3.2 Step-by-Step Verification

1. **Start shared Postgres + PgBouncer (`moviq-services/`):**
   ```powershell
   docker compose up -d
   ```
2. **Start `dental-backend` on port `8000` and verify:**
   ```powershell
   curl http://127.0.0.1:8000/health/ready
   ```
3. **Start Dental MCP Server on port `8001` (from `mcp-tools/`):**
   ```powershell
   python run_mcp_server.py
   ```
   Verify:
   ```powershell
   curl http://127.0.0.1:8001/health
   curl http://127.0.0.1:8001/info
   ```
4. **Connect Voice / AI MCP Client to `http://127.0.0.1:8001/mcp`** using an HS256 JWT (for example minted by `POST /api/v1/voice/session-token`) in `Authorization: Bearer <token>` + `X-Clinic-ID: <clinic_uuid>`, filter tools with `/info`, and call `session.call_tool(...)`.
