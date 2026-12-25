# Dental Clinic Operations MCP Server: Reference

**Version:** 0.1.0 · **Protocol:** MCP (FastMCP v2 · Streamable HTTP) · **Entry:** `run_mcp_server.py` -> `dental_mcp.app.server:app`

## Contents

- [Base URL and Environments](#base-url-and-environments)
- [Architecture and File Map](#architecture-and-file-map)
- [Conventions](#conventions)
- [Authentication, JWT, and RBAC](#authentication-jwt-and-rbac)
- [Middleware Pipeline](#middleware-pipeline)
- [System Endpoints](#system-endpoints)
- [Group A Tools: Patient Lookup, Catalog, and Booking](#group-a-tools-patient-lookup-catalog-and-booking)
- [Group B Tools: Live Clinic Floor and Chairside Operations](#group-b-tools-live-clinic-floor-and-chairside-operations)
- [Group C Tools: Emergency Triage and Recovery](#group-c-tools-emergency-triage-and-recovery)
- [Group D Tools: Journeys, Messaging, and Analytics](#group-d-tools-journeys-messaging-and-analytics)
- [MCP Resources](#mcp-resources)
- [MCP Prompts](#mcp-prompts)
- [Voice Agent Backend Client](#voice-agent-backend-client)
- [Shared Objects](#shared-objects)
- [Enums](#enums)
- [Errors and Guardrails](#errors-and-guardrails)
- [Environment Variables](#environment-variables)

---

## Base URL and Environments

### Url

Direct Services (Local/Dev):

- `dental-clinic-mcp`: `http://localhost:8001` (Streamable HTTP MCP endpoint at `/mcp`)
- `dental-operations-backend` (`CLINIC_BACKEND_BASE_URL`): `http://localhost:8000`
- `voice-agent-backend` (`VOICE_AGENT_BASE_URL`): configured remote/ngrok or local voice agent service
- `shared_db` via PgBouncer (`MCP_DATABASE_URL`): `postgresql+asyncpg://mcp_svc:<password>@localhost:6432/shared_db`

### Data Routing Modes

How `ClinicalGateway` (`data/gateway.py`) resolves every call depends on `USE_LOCAL_CLINICAL_STORE` and `MCP_DATABASE_URL`:

| Mode | Configuration | Where Tool & Resource Calls Go | Tool Audit Logs (`mcp.tool_audit_logs`) |
| ---- | ------------- | ------------------------------ | --------------------------------------- |
| **Backend Integration (Default Prod / Staging)** | `USE_LOCAL_CLINICAL_STORE=false` | All 19 tools and 3 resources forward HTTP requests via `HttpBackendClient` to `CLINIC_BACKEND_BASE_URL` | Written directly to PostgreSQL when `MCP_DATABASE_URL` + `USE_DB_AUDIT_LOGS=true` + UUID `clinic_id` |
| **Local DB-Read + Mock-Write** | `USE_LOCAL_CLINICAL_STORE=true`, `MCP_DATABASE_URL` set, `USE_DB_READS=true`, valid UUID `clinic_id` | 6 read tools (`get_clinic_info`, `get_treatment_catalog`, `get_live_clinic_board`, `get_pending_recovery_proposals`, `get_patient_treatment_journeys` with mock fallback, `get_daily_operations_summary`) and all 3 resources read `dental.*` via `db_client` RLS; mutations run against `mock_store` | Written directly to PostgreSQL when `USE_DB_AUDIT_LOGS=true` |
| **Pure Offline Mock / Unit Test** | `USE_LOCAL_CLINICAL_STORE=true` and (`MCP_DATABASE_URL=""` or non-UUID `clinic_id`) | All 19 tools and 3 resources execute deterministically against in-memory `clinical_store` (`mock_store.py`) | Skipped cleanly |

---

## Architecture and File Map

End-to-end execution flow for an incoming MCP call:

```text
AI / Voice Client
  │  POST /mcp (Authorization: Bearer <jwt>, X-Clinic-ID: <clinic_id>)
  ▼
app/server.py + app/middleware.py
  │  1. CORSMiddleware -> 2. JWTAuthMiddleware -> 3. sync_mcp_request_context_middleware
  ▼
mcp_surface/tools/*.py (19 tools) / resources.py (3 URIs) / prompts.py (2 prompts)
  │  Validates RBAC via core/context.py::verify_tool_access() + Pydantic schemas
  ▼
data/gateway.py (ClinicalGateway)
  │  Records latency & payload to mcp.tool_audit_logs via data/db/client.py
  ├──▶ USE_LOCAL_CLINICAL_STORE=false ──▶ data/http_client.py + data/endpoints.py ──▶ FastAPI Backend
  └──▶ USE_LOCAL_CLINICAL_STORE=true  ──▶ data/db/queries.py (RLS reads) or data/mock_store.py (demo/mock)
```

### Root and Entrypoint (`mcp-tools/`)

| File / Folder | Purpose & Why You Use It |
| ------------- | ------------------------ |
| `run_mcp_server.py` | Root dev launcher: adds `apps/mcp/src` to `sys.path`, loads `apps/mcp/.env` (falling back to `.env`), and runs `dental_mcp.app.server.main()` so you can start the server with `python run_mcp_server.py` without editable-install guesswork. |
| `README.md` | Quickstart guide for setup, local/Docker startup, running tests, and high-level layout. |
| `Dockerfile` & `Dockerfile.dockerignore` | Multi-package container build (`db/` + `mcp-tools/`) and build context exclusions. |
| `apps/mcp/.env` / `.env.example` | Active runtime configuration (`.env`) and clean template (`.env.example`) loaded by `run_mcp_server.py`. |
| `apps/mcp/pyproject.toml` & `requirements.txt` | Package metadata (`dental-clinic-mcp` v0.1.0, Python `>=3.12`) and dependencies (`mcp`, `pydantic`, `httpx`, `pyjwt`, `starlette`, `fastapi`, `uvicorn`, `python-dotenv`, optional `sqlalchemy[asyncio]` + `asyncpg` + `pgvector`). |
| `apps/mcp/BACKEND_INTEGRATION_GUIDE.md` | Contract alignment notes for integrating `dental-clinic-mcp` with `dental-backend`. |

### `apps/mcp/src/dental_mcp/` — Package Layers

| Folder / File | Purpose & Why You Use It |
| ------------- | ------------------------ |
| `app/` | **HTTP & FastMCP Entrypoint Layer.** Owns process startup, transport mounting, and HTTP middleware. |
| `app/server.py` | Creates the `FastMCP` instance, registers all 19 tools, 3 resources, and 2 prompts, configures `TransportSecuritySettings` (allowing reverse proxies/ngrok unless `MCP_ALLOWED_HOSTS` is set), defines `/`, `/health`, `/info`, manages `db_client` lifespan (`init`/`close`), and starts Uvicorn. |
| `app/middleware.py` | Houses `build_cors_middleware()`, `JWTAuthMiddleware`, and `sync_mcp_request_context_middleware` so HTTP auth checks and tenant isolation execute consistently before any MCP tool runs. |
| `core/` | **Configuration, Security & Permissions.** Centralizes settings and caller identity without any transport or DB coupling. |
| `core/config.py` | Defines `UserRole`, `Settings` (all env vars & defaults), `TOOL_PERMISSIONS`, and sub-action `ACTION_PERMISSIONS` RBAC matrices. Why: single source of truth for permissions and flags. |
| `core/helpers.py` | Deterministic helpers for timezone/IST local formatting (`format_local_datetime`), `short_booking_ref`, deterministic `idempotency_key` generation, category normalization, `detect_name_mismatch`, and configurable clinic policy evaluators (`resolve_clinic_policies`, notice/limit, grace window, no-show risk). |
| `core/context.py` | Defines `RequestContext`, `_current_context` (`ContextVar`), `decode_and_validate_jwt()`, `verify_tool_access()` (including sub-action checks), and `generate_test_jwt()`. Why: isolates JWT crypto/claims logic and per-async-task identity tracking. |
| `mcp_surface/` | **AI Client Surface.** Everything directly visible to the LLM/MCP client: tools, schemas, resources, and prompts. |
| `mcp_surface/tools/booking.py` | Registers the 7 Group A tools (`get_clinic_info`, `lookup_or_register_patient` through `cancel_or_reschedule_request`). Enforces patient-agent caller phone check, `name_mismatch` warning, IST time formatting, deterministic `idempotency_key` fallback, short `booking_ref`, `ACTION_PERMISSIONS` on `CANCEL`, `403`/`429` mapping, and `409` slot conflict hints. |
| `mcp_surface/tools/live_ops.py` | Registers the 5 Group B tools (`get_live_clinic_board` through `extend_active_treatment`). |
| `mcp_surface/tools/recovery.py` | Registers the 4 Group C tools (`simulate_emergency_triage` through `approve_recovery_proposal`). Enforces `confirmed_by_staff=True` before inserting emergencies. |
| `mcp_surface/tools/analytics.py` | Registers the 3 Group D tools (`get_patient_treatment_journeys` through `get_daily_operations_summary`). |
| `mcp_surface/resources.py` | Registers the 3 read-only `clinic://{clinic_id}/...` URI resources for low-latency context loading. |
| `mcp_surface/prompts.py` | Registers the 2 reusable system prompts (`intake_booking_prompt`, `disruption_briefing_prompt`) encoding clinical conversation guardrails. |
| `mcp_surface/schemas/common.py` | Shared enums (`ShiftPreference`, `AppointmentAction`, `AppointmentStatus`, `WalkInUrgency`, `NoticeTemplateType`), `MCPToolError`, and `format_tool_error()`. |
| `mcp_surface/schemas/booking.py` | Pydantic input/output models, category normalization, optional `idempotency_key`, IST local fields, `booking_ref`, and Group A validators. |
| `mcp_surface/schemas/live_ops.py` | Pydantic input/output models (`expected_delay_minutes` 1–180, `extra_minutes` 5–60) for Group B. |
| `mcp_surface/schemas/recovery.py` | Pydantic input/output models (`est_duration_min` Literal `15`/`20`/`30` or `10`–`60`) for Group C. |
| `mcp_surface/schemas/analytics.py` | Pydantic input/output models for Group D journeys, notifications, and daily KPIs. |
| `data/` | **Backend Transport, Database & Fallback Layer.** Keeps MCP tool definitions independent of whether data comes from HTTP, Postgres, or mock store. |
| `data/gateway.py` | Exposes `ClinicalGateway` (`clinical_gateway` / `backend_client`). Single dispatcher deciding HTTP vs DB read vs mock store per call, and wrapping every tool execution in `_execute_with_audit()`. |
| `data/endpoints.py` | Central `BackendEndpoints` path table plus domain exceptions (`BackendError`, `BackendTimeoutError`, `BackendConnectionError`, `BackendConflictError`). |
| `data/http_client.py` | Low-level `HttpBackendClient` wrapping `httpx.AsyncClient`: injects `Authorization` and `X-Clinic-ID`, disables OS proxy env for loopback hosts (`trust_env=False`), enforces timeouts, and provides voice-backend helper methods. |
| `data/db/client.py` | `DatabaseClient` (`db_client`) managing the `company_db` PgBouncer `async_sessionmaker` (`pool_size=2`, `max_overflow=2`, `use_pgbouncer=True`) and writing telemetry rows to `mcp.tool_audit_logs`. |
| `data/db/queries.py` | `DbQueriesMixin`: read-only `dental.*` PostgreSQL queries wrapped in `company_db.session.get_tenant_session` for multi-tenant RLS isolation. |
| `data/mock_store.py` | Deterministic in-memory `clinical_store` fallback used when `USE_LOCAL_CLINICAL_STORE=true` without DB reads/backend. |

### `apps/mcp/scripts/` and `apps/mcp/tests/`

| Folder / File | Purpose & Why You Use It |
| ------------- | ------------------------ |
| `scripts/quick_test_tools.py` | Standalone async script invoking tools locally with `generate_test_jwt()` to smoke-test RBAC and schemas without HTTP overhead. |
| `scripts/register_partner.py` | One-off helper calling `backend_client.register_partner()` against `VOICE_AGENT_BASE_URL` to obtain partner credentials. |
| `scripts/test_voice_backend.py` | Connectivity smoke script verifying `GET /api/v1/config` and voice session APIs on `VOICE_AGENT_BASE_URL`. |
| `tests/conftest.py` | Pytest fixtures resetting `clinical_store`, transport, settings, and auth `RequestContext` across tests. |
| `tests/test_auth.py` | Verifies JWT claim extraction, expiration/signature checks, `X-Clinic-ID` mismatch (`403`), and RBAC enforcement. |
| `tests/test_booking.py` | Tests Group A schemas, E.164 phone checks, caller-phone restriction, slot conflicts (`409`), and idempotency checks. |
| `tests/test_live_ops.py` | Tests Group B board, walk-in overflow warnings, status transitions, lateness swaps, and treatment extensions. |
| `tests/test_recovery.py` | Tests Group C triage simulation, `confirmed_by_staff` guardrail, pending proposals, and approval flow. |
| `tests/test_analytics.py` | Tests Group D treatment journeys, approved notice dispatching, and daily summary metrics. |
| `tests/test_resources.py` | Tests all 3 `clinic://{clinic_id}/...` resources and backend error serialization. |
| `tests/test_server.py` | Tests Starlette `/`, `/health`, `/info`, CORS middleware headers, and Streamable HTTP context propagation. |
| `tests/test_db_integration.py` | Tests `DatabaseClient` lifecycle, UUID gating, RLS read helpers, and `mcp.tool_audit_logs` writes. |

---

## Conventions

### MCP Transport and Headers

MCP clients connect via **Streamable HTTP** at `POST /mcp` (plus `GET` / `DELETE /mcp` managed by FastMCP) with:

```http
Authorization: Bearer <jwt_token>
X-Clinic-ID: <clinic_id>
Content-Type: application/json
Accept: application/json, text/event-stream
Mcp-Session-Id: <session_id>   # Required on subsequent requests after initialize
```

### Notation

- **Role badges** show which `UserRole` values in `TOOL_PERMISSIONS` are allowed to call a tool (`verify_tool_access`).
- **`datetime` / timestamp strings** follow ISO 8601 (for example `2026-12-10T10:30:00+05:30`).
- In response tables, `?` after a type means the field may be `null` / omitted or default to `None` / `[]`.
- Every tool returns a JSON object matching either its Pydantic `*Output` model or an [`MCPToolError`](#mcptoolerror) object (`error_code`, `message`, `actionable_next_steps`, `recovery_hints`).

### Example Streamable HTTP Call

```bash
curl -X POST "http://localhost:8001/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "X-Clinic-ID: $CLINIC_ID" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0.1"}}}'
```

---

## Authentication, JWT, and RBAC

Implemented in `core/context.py` and `core/config.py`.

### Why JWT + Context Exists

AI agents (voice pipelines, WhatsApp bots, front-desk copilots) share one MCP server across clinics and user roles. Cryptographic JWT validation ensures:
1. Every call carries a verified tenant (`clinic_id`) forwarded as `X-Clinic-ID` and `Authorization: Bearer` to `dental-backend`.
2. Patient-facing voice bots (`PATIENT_AGENT`) cannot query the live clinic board, alter emergency schedules, or look up another patient's phone number.
3. Every tool call is auditable with actor (`user_id`, `role`), `clinic_id`, and `call_session_id`.

### Expected JWT Claims (`decode_and_validate_jwt`)

| Claim | Required | Target Field (`RequestContext`) | Notes |
| ----- | -------- | ------------------------------- | ----- |
| `clinic_id` | Yes | `clinic_id` | Tenant identifier. Rejects token if missing. |
| `user_id` or `sub` | Yes | `user_id` | Accepts either `user_id` or standard `sub`. |
| `role` | Yes | `role` | Must match `UserRole` enum (`PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN`). |
| `patient_phone` (fallback: `caller_phone`, `phone`) | No | `patient_phone` | Used by `lookup_or_register_patient` to lock `PATIENT_AGENT` callers to their own phone. |
| `call_session_id` (fallback: `call_sid`) | No | `call_session_id` | UUID recorded in `mcp.tool_audit_logs.call_session_id` (falls back cleanly to `call_session_id=None` if FK row is missing). |
| `exp` | Verified | — | Checked when present (`verify_exp=True`); expired tokens raise `INVALID_TOKEN`. |
| `aud` / `iss` | Conditional | — | Enforced only when `JWT_AUDIENCE` / `JWT_ISSUER` env vars are non-empty. |

Signature verification uses `JWT_SECRET_KEY` and `JWT_ALGORITHM` (default `HS256`). For local scripts and tests, `generate_test_jwt()` signs compliant tokens with `iat` and `exp` (default 24 hours).

### Tool RBAC Matrix (`TOOL_PERMISSIONS`)

`verify_tool_access(tool_name, context)` rejects missing contexts (`No authenticated context...`) or unauthorized roles with `PERMISSION_DENIED`:

| Group | Tool Name | `PATIENT_AGENT` | `RECEPTION` | `DENTIST` | `ADMIN` |
| ----- | --------- | :-------------: | :---------: | :-------: | :-----: |
| A | `get_clinic_info` | Yes | Yes | Yes | Yes |
| A | `lookup_or_register_patient` | Yes* | Yes | Yes | Yes |
| A | `get_treatment_catalog` | Yes | Yes | Yes | Yes |
| A | `check_feasible_slots` | Yes | Yes | Yes | Yes |
| A | `create_booking_request` | Yes | — | — | Yes |
| A | `book_appointment` | — | Yes | — | Yes |
| A | `cancel_or_reschedule_request` | Yes** | Yes | — | Yes |
| B | `get_live_clinic_board` | — | Yes | Yes | Yes |
| B | `add_walk_in_patient` | — | Yes | — | Yes |
| B | `update_appointment_status` | — | Yes | Yes | Yes |
| B | `report_patient_running_late` | Yes | Yes | — | Yes |
| B | `extend_active_treatment` | — | Yes | Yes | Yes |
| C | `simulate_emergency_triage` | — | Yes | Yes | Yes |
| C | `insert_emergency_visit` | — | Yes | Yes | Yes |
| C | `get_pending_recovery_proposals` | — | Yes | Yes | Yes |
| C | `approve_recovery_proposal` | — | Yes | — | Yes |
| D | `get_patient_treatment_journeys` | Yes | Yes | Yes | Yes |
| D | `send_approved_patient_notice` | — | Yes | — | Yes |
| D | `get_daily_operations_summary` | — | — | Yes | Yes |

\* `PATIENT_AGENT` is additionally restricted by `patient_phone` match in `lookup_or_register_patient`.  
\** `PATIENT_AGENT` may call `cancel_or_reschedule_request` with `action="RESCHEDULE"` only; `action="CANCEL"` is strictly restricted to `RECEPTION` and `ADMIN` via `ACTION_PERMISSIONS` (`PERMISSION_DENIED`).

---

## Middleware Pipeline

Implemented in `app/middleware.py` and attached in `app/server.py`.

### 1. `build_cors_middleware()` (`CORSMiddleware`)

- **Why:** Permits browser-based copilots, MCP Inspectors, and Studio clients to negotiate Streamable HTTP sessions across origins.
- **Configuration:** `allow_origins` from `CORS_ALLOWED_ORIGINS` (default `["*"]`), `allow_credentials=("*" not in allow_origins)`, methods `GET, POST, PUT, PATCH, DELETE, OPTIONS`, allowed headers `Authorization, X-Clinic-ID, Content-Type, Accept, Mcp-Session-Id`, and exposes `Mcp-Session-Id` so browser clients can read the session header returned by `initialize`.

### 2. `JWTAuthMiddleware` (`BaseHTTPMiddleware`)

- **Why:** Protects `/mcp` at the ASGI boundary before Streamable HTTP handling begins, enforces tenant agreement between headers and JWT claims, and clears `ContextVar` in `finally` to prevent tenant leakage across requests.
- **Behavior per request:**
  1. **Public probe bypass:** `/`, `/health`, `/info` bypass JWT checks immediately.
  2. **Missing `Authorization` header:**
     - If `ENVIRONMENT == "development"` and `DEFAULT_CLINIC_ID` is truthy: injects a dev `RequestContext` (`user_id=DEFAULT_USER_ID`, `role=UserRole.ADMIN`, `clinic_id=X-Clinic-ID or DEFAULT_CLINIC_ID`, `raw_token=None`).
     - Otherwise: returns HTTP `401` (`{"error": "UNAUTHORIZED", ...}`).
  3. **Bearer JWT validation:** Strips `Bearer `, decodes via `decode_and_validate_jwt()`. Invalid/expired tokens return HTTP `401` (`{"error": "INVALID_TOKEN", ...}`).
  4. **Tenant header cross-check:** If `X-Clinic-ID` is sent and differs from JWT `clinic_id`, returns HTTP `403` (`{"error": "TENANT_MISMATCH", ...}`).
  5. **State binding:** Writes `context` to both `_current_context` (`ContextVar`) and `request.state.auth_context`, resetting `_current_context` to `None` after the request finishes.

### 3. `sync_mcp_request_context_middleware` (FastMCP Middleware)

- **Why:** FastMCP's `StreamableHTTPSessionManager` executes JSON-RPC tool/resource calls inside separate AnyIO/asyncio worker tasks where a Starlette `BaseHTTPMiddleware` `ContextVar` can be missing or reset. Without this bridge, `get_current_context()` inside a tool would return `None` during HTTP `/mcp` calls.
- **Behavior:** Reads `ctx.request.state.auth_context`, calls `set_current_context(auth_ctx)` inside the MCP execution task before invoking `call_next(ctx)`, and resets it to `None` in `finally`.

---

## System Endpoints

Registered directly on the Starlette root app (`app/server.py`). All three routes bypass `JWTAuthMiddleware`.

### `GET /`

HTML developer dashboard (`root_dashboard`) displaying online status badge, bound port, links to `/health` and `/info`, configured MCP endpoint path (`MCP_ENDPOINT_PATH`), and connected backend URL.

### `GET /health`

Readiness and liveness JSON probe (`health_check`).

**Response 200**

| Field | Type | Description |
| ----- | ---- | ----------- |
| `status` | string | `"healthy"` |
| `service` | string | `"dental-clinic-mcp"` |
| `environment` | string | Value of `ENVIRONMENT` |
| `backend_url` | string | Value of `CLINIC_BACKEND_BASE_URL` |
| `database_enabled` | boolean | `True` when `company_db` is importable and `MCP_DATABASE_URL` is non-empty |
| `tools_count` | integer | Number of configured tools (`19`) |
| `endpoint` | string | Value of `MCP_ENDPOINT_PATH` (default `"/mcp"`) |

### `GET /info`

Returns server metadata, transport, caller role (`"UNAUTHENTICATED"` because `/info` bypasses `JWTAuthMiddleware`), and the full `TOOL_PERMISSIONS` matrix (`server_info`).

**Response 200**

| Field | Type | Description |
| ----- | ---- | ----------- |
| `server` | string | `"Dental Clinic Operations MCP Server"` |
| `transport` | string | `"Streamable HTTP (/mcp)"` |
| `current_role` | string | Active role or `"UNAUTHENTICATED"` |
| `tools` | object | Map of `<tool_name>` -> `{ allowed_roles: string[], accessible_to_current_caller: boolean }` |

---

## Group A Tools: Patient Lookup, Catalog, and Booking

Defined in `mcp_surface/tools/booking.py` and `mcp_surface/schemas/booking.py`.

### `get_clinic_info`

**Why:** Gives voice and copilot agents clinic identity (`clinic_name`, `clinic_id`, `timezone`, `address`, `phone`), shift timings, upcoming `blocked_slots`, active `policies`, active dentists, and chair counts via a callable Tool so the LLM never invents clinic metadata or offers blocked windows.

**Allowed Roles:** `PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/clinics/{clinic_id}/config/shifts` *(enriched from `dental.clinics` including `settings_json["policies"]` and `dental.blocked_slots` when `MCP_DATABASE_URL` is configured)*

**Output (`GetClinicInfoOutput`)**

| Field | Type |
| ----- | ---- |
| `clinic_id` | string |
| `clinic_name` | string? |
| `timezone` | string (default `"Asia/Kolkata"`) |
| `address` | string? |
| `phone` | string? |
| `shifts` | object[] |
| `blocked_slots` | object[] |
| `policies` | object (`min_cancel_notice_hours`, `min_reschedule_notice_hours`, `max_reschedules_per_booking`, `late_arrival_grace_minutes`, `no_show_warning_threshold`, `no_show_lookback_days`) |
| `active_dentists` | string[] |
| `total_chairs` | integer |
| `message` | string? |

### `lookup_or_register_patient`

**Why:** Voice and intake agents must identify returning patients (and see their active multi-session journeys, upcoming appointments, or repeat no-show risk) or create a lightweight record before booking, while preventing a patient caller from querying someone else's phone number and flagging name collisions.

**Allowed Roles:** `PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `POST /api/v1/patients/lookup-or-register`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `phone` | string | Yes | Phone with country code `^\+?[1-9]\d{6,14}$` (`+` prepended automatically if omitted) |
| `full_name` | string? | No | `None` |
| `notes` | string? | No | `None` |

**Guardrails:**
- If caller role is `PATIENT_AGENT` and JWT `patient_phone` is set and differs from validated `phone`, returns `CROSS_TENANT_PATIENT_ACCESS_BLOCKED`.
- If `full_name` is supplied for an existing patient (`is_new_registration=false`) and clearly differs from the stored name, sets `name_mismatch=true`, `claimed_name`, and `verification_warning`.
- Evaluates `no_show_count` against the clinic's `no_show_warning_threshold` (default `2`, `Repeat No-Show Flag` policy): when met/exceeded, sets `high_no_show_risk=true` and internal staff `policy_warning` without blocking registration or disclosing to the caller.

**Output (`LookupOrRegisterPatientOutput`)**

| Field | Type |
| ----- | ---- |
| `patient_id` | string |
| `phone` | string |
| `full_name` | string? |
| `is_new_registration` | boolean |
| `name_mismatch` | boolean |
| `claimed_name` | string? |
| `verification_warning` | string? |
| `no_show_count` | integer (default `0`) |
| `high_no_show_risk` | boolean (default `false`) |
| `policy_warning` | string? |
| `active_treatment_journeys` | [TreatmentJourneySummary](#treatmentjourneysummary)[] |
| `upcoming_appointments` | [UpcomingAppointmentSummary](#upcomingappointmentsummary)[] |

### `get_treatment_catalog`

**Why:** Prevents an AI agent from guessing procedure IDs or appointment durations; supplies canonical durations and whether a procedure requires multiple sessions.

**Allowed Roles:** `PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/treatments/catalog` *(supports `db_client` RLS reads in local mode)*

| Argument | Type | Required | Notes |
| -------- | ---- | -------- | ----- |
| `category` | string? | No | Optional filter (e.g. `General`, `Endodontics`, `Hygiene`); `"all"`, `"any"`, `""` normalize to `None` |

**Output (`GetTreatmentCatalogOutput`)**

| Field | Type |
| ----- | ---- |
| `procedures` | [ProcedureItem](#procedureitem)[] |
| `total_count` | integer |

### `check_feasible_slots`

**Why:** Forces capacity-aware scheduling against clinic shifts, dentist assignments, and chair constraints before presenting times to a patient, and returns clinic-local time strings so the LLM never misreads UTC timestamps.

**Allowed Roles:** `PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/capacity/feasible-slots`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `date` | string | Yes | Must parse as `YYYY-MM-DD` (converted internally by agent) |
| `treatment_type_id` | string | Yes | Target procedure ID |
| `dentist_id` | string? | No | `None` |
| `shift_preference` | [ShiftPreference](#enums) | No | Default `"ANY"` |

**Output (`CheckFeasibleSlotsOutput`)**

| Field | Type |
| ----- | ---- |
| `date` | string |
| `treatment_type_id` | string |
| `timezone` | string? |
| `feasible_slots` | [SlotItem](#slotitem)[] |
| `remaining_capacity_minutes` | integer |

### `create_booking_request`

**Why:** Routes customer-facing voice bookings into `dental-backend`'s staff-approval queue (`dental.booking_requests`) so reception staff approve before committing a chair, with automatic server-side `idempotency_key` generation and short `booking_ref`.

**Allowed Roles:** `PATIENT_AGENT`, `ADMIN` · **HTTP Route:** `POST /api/v1/booking-requests` *(backend requires a patient-bound `PATIENT_AGENT` session token)*

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `patient_id` | string | Yes | |
| `treatment_type_id` | string | Yes | |
| `scheduled_start` | string | Yes | ISO 8601 timestamp with timezone offset |
| `dentist_id` | string? | No | `None` |
| `notes` | string? | No | Max 500 characters |
| `idempotency_key` | string? | No | Optional; auto-generated deterministically (`mcp_req_...`) if omitted |

**Error Mapping:** HTTP `403` -> `PERMISSION_DENIED`, HTTP `409` -> `BOOKING_SLOT_CONFLICT`, HTTP `429` -> `RATE_LIMIT_EXCEEDED`.

**Output (`CreateBookingRequestOutput`)**

| Field | Type |
| ----- | ---- |
| `request_id` | string |
| `booking_ref` | string? |
| `status` | string |
| `patient_id` | string |
| `patient_name` | string? |
| `treatment_type_id` | string |
| `dentist_id` | string? |
| `requested_start` | string |
| `requested_start_local` | string? |
| `timezone` | string? |
| `expires_at` | string? |
| `expires_at_local` | string? |
| `identity_check` | string? |
| `notes` | string? |
| `policy_summary` | string? |
| `message` | string |

### `book_appointment`

**Why:** Atomically commits a slot under PostgreSQL GiST exclusion constraints with deterministic idempotency to avoid double-bookings on voice/LLM retries.

**Allowed Roles:** `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/appointments`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `patient_id` | string | Yes | |
| `treatment_type_id` | string | Yes | |
| `scheduled_start` | string | Yes | ISO 8601 timestamp |
| `idempotency_key` | string? | No | Optional (auto-generated deterministically `mcp_book_...` if omitted; min 8 chars if provided) |
| `dentist_id` | string? | No | `None` |
| `chair_id` | string? | No | `None` |
| `journey_id` | string? | No | Optional link to ongoing multi-visit journey |

**Conflict Mapping:** HTTP `409` (`BackendConflictError`) returns `MCPToolError` with `error_code="BOOKING_SLOT_CONFLICT"` and `recovery_hints=feasible_alternatives`.

**Output (`BookAppointmentOutput`)**

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `booking_ref` | string? |
| `status` | string |
| `patient_id` | string |
| `treatment_type_id` | string |
| `dentist_id` | string? |
| `chair_id` | string? |
| `scheduled_start` | string |
| `scheduled_end` | string |
| `scheduled_start_local` | string? |
| `scheduled_end_local` | string? |
| `timezone` | string? |
| `confirmation_status` | string |
| `policy_summary` | string? |

### `cancel_or_reschedule_request`

**Why:** Allows authorized staff (`RECEPTION`/`ADMIN`) to cancel an appointment (freeing capacity immediately) or lets callers reschedule an existing appointment to a confirmed slot via `new_start_time` (or ask for alternative slots via `preferred_new_date`). Direct patient-initiated cancellation (`action="CANCEL"`) is blocked by `ACTION_PERMISSIONS` so cancellations require staff/admin execution. *(When rescheduling directly to a new time, pass `new_start_time` in ISO 8601 format after checking `check_feasible_slots`; passing `new_start_time` with `action="CANCEL"` fails validation.)*

**Allowed Roles:** `PATIENT_AGENT` (`RESCHEDULE` only), `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/appointments/{appointment_id}/cancel-or-reschedule`

**Action RBAC & Policy Guardrails:** If role is not `RECEPTION` or `ADMIN` and `action="CANCEL"`, `verify_tool_access` rejects the call with `PERMISSION_DENIED` before forwarding to `dental-backend` (and backend `403 Forbidden` responses also map to `PERMISSION_DENIED`). Under the clinic Cancel & Reschedule Policy (`min_reschedule_notice_hours`, `min_cancel_notice_hours`, `max_reschedules_per_booking`), `PATIENT_AGENT` calls inside the notice window or past the reschedule cap return `POLICY_VIOLATION`, while `RECEPTION`/`ADMIN` overrides succeed with `late_change=true` and `policy_notice`. HTTP `409 Conflict` maps to `BOOKING_SLOT_CONFLICT` with `recovery_hints`.

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `appointment_id` | string | Yes | Path parameter in backend URL |
| `action` | [AppointmentAction](#enums) | Yes | `"CANCEL"` or `"RESCHEDULE"` |
| `reason` | string | Yes | Patient-supplied reason |
| `preferred_new_date` | string? | No | Optional `YYYY-MM-DD` to request alternative slots when rescheduling |
| `new_start_time` | string? | No | Optional ISO 8601 start timestamp for `RESCHEDULE` (`check_feasible_slots` first; disallowed on `CANCEL`) |

**Output (`CancelOrRescheduleOutput`)**

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `booking_ref` | string? |
| `action` | string |
| `status` | string |
| `reason` | string |
| `new_start_time` | string? |
| `new_start_time_local` | string? |
| `timezone` | string? |
| `feasible_alternative_slots` | [SlotItem](#slotitem)[]? |
| `late_change` | boolean (default `false`) |
| `policy_notice` | string? |
| `message` | string |

---

## Group B Tools: Live Clinic Floor and Chairside Operations

Defined in `mcp_surface/tools/live_ops.py` and `mcp_surface/schemas/live_ops.py`.

### `get_live_clinic_board`

**Why:** Gives receptionists and dentists a real-time view of shift utilization, occupied chairs, active queue wait times, and pending recovery alerts without polling raw database tables.

**Allowed Roles:** `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/operations/live-board` *(supports `db_client` RLS reads in local mode)*

| Argument | Type | Required | Notes |
| -------- | ---- | -------- | ----- |
| `shift_id` | string? | No | Defaults to current active shift |
| `dentist_id` | string? | No | Filter chairs by dentist |

**Output (`GetLiveClinicBoardOutput`)**

| Field | Type |
| ----- | ---- |
| `shift_id` | string |
| `capacity_bar` | [CapacityBarInfo](#capacitybarinfo) |
| `active_chairs` | [ChairStatus](#chairstatus)[] |
| `waiting_queue` | [QueueItem](#queueitem)[] |
| `pending_recovery_alerts` | string[] |

### `add_walk_in_patient`

**Why:** Allocates unscheduled walk-in patients into reserved buffer capacity or the next open gap and flags `shift_overflow_risk` immediately.

**Allowed Roles:** `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/operations/walk-in`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `patient_id` | string | Yes | |
| `treatment_type_id` | string | Yes | |
| `urgency` | [WalkInUrgency](#enums) | No | Default `"ROUTINE"` |
| `notes` | string? | No | `None` |

**Output (`AddWalkInPatientOutput`)**

| Field | Type |
| ----- | ---- |
| `walk_in_id` | string |
| `patient_id` | string |
| `estimated_start_time` | string |
| `assigned_chair_id` | string? |
| `shift_overflow_risk` | boolean |
| `warning_message` | string? |

### `update_appointment_status`

**Why:** Advances an appointment through the clinical state machine (`ARRIVED` -> `WAITING` -> `IN_TREATMENT` -> `COMPLETED` / `NO_SHOW`), keeping chair occupancy and KPIs accurate.

**Allowed Roles:** `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `PATCH /api/v1/appointments/{appointment_id}/status`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `appointment_id` | string | Yes | |
| `new_status` | [AppointmentStatus](#enums) | Yes | |
| `actual_timestamp` | string? | No | Optional ISO timestamp (defaults to UTC now) |

**Output (`UpdateAppointmentStatusOutput`)**

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `previous_status` | string |
| `current_status` | string |
| `recorded_timestamp` | string |
| `chair_id` | string? |
| `grace_period_minutes` | integer? |
| `within_grace_period` | boolean? |
| `policy_warning` | string? |

### `report_patient_running_late`

**Why:** Logs patient-reported lateness (accessible to `PATIENT_AGENT` during inbound calls), evaluates the clinic's `late_arrival_grace_minutes` policy, and returns an optional `swap_recommendation` if an arrived waiting patient can step in earlier.

**Allowed Roles:** `PATIENT_AGENT`, `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/appointments/{appointment_id}/running-late`

| Argument | Type | Required | Constraints |
| -------- | ---- | -------- | ----------- |
| `appointment_id` | string | Yes | |
| `expected_delay_minutes` | integer | Yes | `1` to `180` |

**Output (`ReportPatientRunningLateOutput`)**

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `delay_logged_minutes` | integer |
| `adjusted_expected_arrival` | string |
| `swap_recommendation` | [SwapRecommendation](#swaprecommendation)? |
| `grace_period_minutes` | integer? |
| `within_grace_period` | boolean? |
| `policy_warning` | string? |

### `extend_active_treatment`

**Why:** Powers the chairside `+10 Minutes / Report Delay` action when an active procedure runs over schedule, triggering the backend solver to count downstream conflicts.

**Allowed Roles:** `DENTIST`, `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/appointments/{appointment_id}/extend-treatment`

| Argument | Type | Required | Constraints |
| -------- | ---- | -------- | ----------- |
| `appointment_id` | string | Yes | Active in-chair appointment |
| `extra_minutes` | integer | Yes | `5` to `60` |
| `reason` | string? | No | Optional clinical reason |

**Output (`ExtendActiveTreatmentOutput`)**

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `extended_by_minutes` | integer |
| `new_expected_end_time` | string |
| `solver_triggered` | boolean |
| `conflicts_detected` | integer |
| `message` | string |

---

## Group C Tools: Emergency Triage and Recovery

Defined in `mcp_surface/tools/recovery.py` and `mcp_surface/schemas/recovery.py`. All Group C tools exclude `PATIENT_AGENT` so emergency schedule mutations remain staff-controlled.

### `simulate_emergency_triage`

**Why:** Runs a **read-only dry-run** showing earliest insertion time, buffer consumption, and downstream disruption before staff commit an emergency patient.

**Allowed Roles:** `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `POST /api/v1/recovery/simulate-triage`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `patient_id` | string | Yes | |
| `clinical_note` | string | Yes | Acute symptom note |
| `est_duration_min` | integer (`15 \| 20 \| 30`) | No | Allowed values `15`, `20`, `30`; default `20` |

**Output (`SimulateEmergencyTriageOutput`)**

| Field | Type |
| ----- | ---- |
| `patient_id` | string |
| `earliest_chair_insertion_time` | string |
| `buffer_consumed_minutes` | integer |
| `displaced_downstream_patients_count` | integer |
| `net_shift_overtime_minutes` | integer |
| `proposal_summary` | string |

### `insert_emergency_visit`

**Why:** Inserts the emergency appointment and creates a `PENDING` schedule recovery proposal rather than silently shifting other patients without review.

**Allowed Roles:** `DENTIST`, `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/recovery/insert-emergency`

| Argument | Type | Required | Constraints / Default |
| -------- | ---- | -------- | --------------------- |
| `patient_id` | string | Yes | |
| `clinical_note` | string | Yes | |
| `est_duration_min` | integer | Yes | `10` to `60` |
| `confirmed_by_staff` | boolean | No | Default `True`; fails fast with `STAFF_CONFIRMATION_REQUIRED` if `False` |

**Output (`InsertEmergencyVisitOutput`)**

| Field | Type |
| ----- | ---- |
| `emergency_appointment_id` | string |
| `inserted_at` | string |
| `chair_id` | string |
| `pending_proposal_id` | string? |
| `displaced_appointments` | string[] |

### `get_pending_recovery_proposals`

**Why:** Lists unresolved disruption proposals and ranked mitigation strategies so the Reception Copilot can summarize trade-offs (`disruption_briefing_prompt`) for human sign-off.

**Allowed Roles:** `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/recovery/proposals` *(supports `db_client` RLS reads in local mode)*

| Argument | Type | Required | Notes |
| -------- | ---- | -------- | ----- |
| `shift_id` | string? | No | Filter by shift |

**Output (`GetPendingRecoveryProposalsOutput`)**

| Field | Type |
| ----- | ---- |
| `proposals` | [RecoveryProposalItem](#recoveryproposalitem)[] |
| `total_pending` | integer |

### `approve_recovery_proposal`

**Why:** Enforces human-in-the-loop approval (notice `DENTIST` and `PATIENT_AGENT` are excluded in `TOOL_PERMISSIONS`) to atomically apply the chosen schedule recovery option and optionally enqueue patient notices.

**Allowed Roles:** `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/recovery/proposals/{proposal_id}/approve`

| Argument | Type | Required | Default |
| -------- | ---- | -------- | ------- |
| `proposal_id` | string | Yes | |
| `selected_option_id` | string | Yes | |
| `send_notifications` | boolean | No | `True` |

**Output (`ApproveRecoveryProposalOutput`)**

| Field | Type |
| ----- | ---- |
| `proposal_id` | string |
| `status` | string |
| `selected_option` | string |
| `modified_appointments_count` | integer |
| `notifications_enqueued` | integer |
| `audit_log_id` | string |

---

## Group D Tools: Journeys, Messaging, and Analytics

Defined in `mcp_surface/tools/analytics.py` and `mcp_surface/schemas/analytics.py`.

### `get_patient_treatment_journeys`

**Why:** Tracks multi-sitting treatments (e.g., 3-stage root canal) so voice agents and clinicians know completed steps, scheduled follow-ups, and recommended treatment windows.

**Allowed Roles:** `PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/patients/{patient_id}/journeys` *(supports `db_client` RLS reads with `mock_store` fallback in local mode)*

| Argument | Type | Required |
| -------- | ---- | -------- |
| `patient_id` | string | Yes |

**Output (`GetPatientTreatmentJourneysOutput`)**

| Field | Type |
| ----- | ---- |
| `patient_id` | string |
| `journeys` | [TreatmentJourneyDetail](#treatmentjourneydetail)[] |

### `send_approved_patient_notice`

**Why:** Enqueues deduplicated WhatsApp/SMS notifications restricted strictly to pre-approved utility templates (`NoticeTemplateType`), preventing free-form or duplicate automated spam.

**Allowed Roles:** `RECEPTION`, `ADMIN` · **HTTP Route:** `POST /api/v1/notifications/send-approved-notice`

| Argument | Type | Required | Constraints |
| -------- | ---- | -------- | ----------- |
| `appointment_id` | string | Yes | |
| `template_type` | [NoticeTemplateType](#enums) | Yes | `"REMINDER"`, `"DELAY_NOTICE"`, or `"SLOT_OFFER"` |
| `idempotency_key` | string | Yes | Deduplication key |

**Output (`SendApprovedPatientNoticeOutput`)**

| Field | Type |
| ----- | ---- |
| `tracking_id` | string |
| `appointment_id` | string |
| `template_type` | string |
| `channel` | string |
| `delivery_status` | string |
| `enqueued_at` | string |

### `get_daily_operations_summary`

**Why:** Aggregates shift KPIs for dentists and clinic admins (wait time, on-time start %, chair utilization %, unplanned overtime, no-shows, cancellations, completed count).

**Allowed Roles:** `DENTIST`, `ADMIN` · **HTTP Route:** `GET /api/v1/analytics/daily-summary` *(supports `db_client` RLS reads in local mode)*

| Argument | Type | Required | Constraints |
| -------- | ---- | -------- | ----------- |
| `date` | string | Yes | Must parse as `YYYY-MM-DD` |

**Output (`GetDailyOperationsSummaryOutput`)**

| Field | Type |
| ----- | ---- |
| `date` | string |
| `average_post_arrival_wait_minutes` | number |
| `on_time_start_rate_percent` | number |
| `chair_utilization_percent` | number |
| `unplanned_shift_overtime_minutes` | integer |
| `no_show_count` | integer |
| `cancellation_count` | integer |
| `total_completed_appointments` | integer |

---

## MCP Resources

Defined in `mcp_surface/resources.py`. Resources expose read-only context snapshots as pretty-printed JSON strings via `clinic://{clinic_id}/...` URIs so MCP clients can preload clinic configuration or board state without issuing write tools. *(Note: Resources still pass `JWTAuthMiddleware` + `sync_mcp_request_context_middleware` on `/mcp`, and catch `BackendError` into an error JSON payload; they do not run `verify_tool_access` or log to `mcp.tool_audit_logs`.)*

| URI Template | Function & Why You Use It | Backend HTTP Path / Local DB Method |
| ------------ | ------------------------- | ----------------------------------- |
| `clinic://{clinic_id}/config/shifts` | `get_shifts_config_resource` — Loads shift windows (continuous or split), active dentists, chairs, buffers, upcoming `blocked_slots`, and clinic `policies` once at session startup. | `GET /api/v1/clinics/{clinic_id}/config/shifts` · `db_client.get_clinic_shifts_config` |
| `clinic://{clinic_id}/treatments/catalog` | `get_treatments_catalog_resource` — Preloads clinic procedure catalog with default durations and multi-visit session rules. | `GET /api/v1/clinics/{clinic_id}/treatments/catalog` · `db_client.get_clinic_treatments_catalog_resource` |
| `clinic://{clinic_id}/board/live` | `get_board_live_resource` — Fetches a read-only live floor snapshot (capacity bar, active chairs, waiting queue) for copilot context injection. | `GET /api/v1/clinics/{clinic_id}/board/live` · `db_client.get_clinic_board_live_resource` |

---

## MCP Prompts

Defined in `mcp_surface/prompts.py`. Prompts provide standardized instruction templates that voice bots and front-desk copilots can fetch from the MCP server instead of hardcoding clinical guardrails in client prompts.

### `intake_booking_prompt`

**Why:** Keeps conversational voice/chat intake bots deterministic by instructing the LLM to: (1) use `get_clinic_info()` instead of guessing clinic details, check caller phone/name with `lookup_or_register_patient` and confirm any `name_mismatch` or handle `high_no_show_risk` quietly without mentioning no-show flags aloud, (2) screen for emergencies and call `get_treatment_catalog()`, (3) never invent slots—always query `check_feasible_slots` and speak local IST times, and (4) omit `idempotency_key` (auto-generated by MCP), prefer `create_booking_request`, share `policy_summary` upfront while confirming bookings, respect late reschedule/grace-period policies (`POLICY_VIOLATION` / `within_grace_period=false`), and speak short `booking_ref` codes instead of raw UUIDs.

| Argument | Type | Required | Default |
| -------- | ---- | -------- | ------- |
| `patient_name` | string? | No | `None` |
| `symptoms` | string? | No | `None` |

**Returns:** Formatted `str` prompt text.

### `disruption_briefing_prompt`

**Why:** Standardizes reception copilot briefings into 3 structured trade-off bullets (**Option 1: Buffer Absorption**, **Option 2: Arrival Shifting**, **Option 3: Non-Urgent Deferral**) and explicitly forbids executing `approve_recovery_proposal` without human confirmation.

| Argument | Type | Required | Description |
| -------- | ---- | -------- | ----------- |
| `proposal_id` | string | Yes | Pending `ScheduleProposal` ID |
| `trigger_reason` | string | Yes | Disruption cause (e.g. emergency insert, chair overrun) |

**Returns:** Formatted `str` prompt text.

---

## Voice Agent Backend Client

Defined in `data/http_client.py` and exposed on `ClinicalGateway` (`data/gateway.py`) and used by `scripts/register_partner.py` and `scripts/test_voice_backend.py`. These methods target `VOICE_AGENT_BASE_URL` rather than exposing MCP tools to the AI model, so partner scripts can fetch LiveKit/Supabase configuration and mint voice rooms.

| Method (`HttpBackendClient` / `ClinicalGateway`) | HTTP Method and Path | Headers Sent | Purpose |
| ------------------------------------------------ | -------------------- | ------------ | ------- |
| `get_voice_agent_config()` | `GET /api/v1/config` | Default JSON headers + `RequestContext` if passed | Fetches public voice backend config (Supabase URL, anon key, LiveKit URL). |
| `register_partner(name, webhook_url?, allowed_origins?, max_total_sessions=5, max_sessions_per_partner=5, connects_per_minute=10)` | `POST /api/v1/partners/register` | Default JSON headers | Registers the MCP server / clinic as an authorized partner (`scripts/register_partner.py`). |
| `create_voice_session(partner_api_key?, user_jwt?)` | `POST /api/v1/sessions` | `X-API-Key` (`partner_api_key` or `PARTNER_API_KEY`), optional `Authorization: Bearer <user_jwt>` | Starts a partner voice session and mints LiveKit room/tokens. |
| `disconnect_voice_session(session_id, partner_api_key?, user_jwt?)` | `POST /api/v1/sessions/{session_id}/disconnect` | `X-API-Key` (`partner_api_key` or `PARTNER_API_KEY`), optional `Authorization: Bearer <user_jwt>` | Disconnects an active partner voice session. |

---

## Shared Objects

### `CapacityBarInfo`

| Field | Type |
| ----- | ---- |
| `total_minutes` | integer |
| `booked_minutes` | integer |
| `buffer_minutes` | integer |
| `free_minutes` | integer |
| `utilization_percentage` | number |

### `ChairStatus`

| Field | Type |
| ----- | ---- |
| `chair_id` | string |
| `chair_name` | string |
| `dentist_name` | string? |
| `is_occupied` | boolean |
| `current_patient_id` | string? |
| `active_treatment` | string? |
| `remaining_treatment_minutes` | integer? |

### `JourneyStep`

| Field | Type |
| ----- | ---- |
| `step_number` | integer |
| `procedure_name` | string |
| `status` | string |
| `appointment_id` | string? |
| `completed_at` | string? |

### `MCPToolError`

| Field | Type |
| ----- | ---- |
| `error_code` | string |
| `message` | string |
| `actionable_next_steps` | string[] |
| `recovery_hints` | object? |

### `ProcedureItem`

| Field | Type |
| ----- | ---- |
| `treatment_type_id` | string |
| `name` | string |
| `category` | string |
| `duration_minutes` | integer |
| `multi_session` | boolean |
| `total_sessions` | integer (default `1`) |
| `description` | string? |

### `QueueItem`

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `patient_name` | string |
| `scheduled_time` | string |
| `arrival_time` | string? |
| `elapsed_wait_minutes` | integer |
| `status` | string |

### `RecoveryOption`

| Field | Type |
| ----- | ---- |
| `option_id` | string |
| `strategy` | string |
| `impact_summary` | string |
| `displaced_count` | integer |
| `net_overtime_minutes` | integer |

### `RecoveryProposalItem`

| Field | Type |
| ----- | ---- |
| `proposal_id` | string |
| `trigger_reason` | string |
| `shift_id` | string |
| `created_at` | string |
| `options` | [RecoveryOption](#recoveryoption)[] |

### `SlotItem`

| Field | Type |
| ----- | ---- |
| `start_time` | string |
| `end_time` | string |
| `start_time_local` | string? |
| `end_time_local` | string? |
| `display_label` | string? |
| `timezone` | string? |
| `dentist_id` | string |
| `dentist_name` | string |
| `chair_id` | string |
| `chair_name` | string |

### `SwapRecommendation`

| Field | Type |
| ----- | ---- |
| `recommended_swap_appointment_id` | string |
| `earlier_patient_name` | string |
| `time_gain_minutes` | integer |
| `message` | string |

### `TreatmentJourneyDetail`

| Field | Type |
| ----- | ---- |
| `journey_id` | string |
| `treatment_type` | string |
| `status` | string |
| `total_steps` | integer |
| `completed_steps` | integer |
| `steps` | [JourneyStep](#journeystep)[] |
| `recommended_follow_up_window` | string? |

### `TreatmentJourneySummary`

| Field | Type |
| ----- | ---- |
| `journey_id` | string |
| `treatment_type` | string |
| `current_session` | integer |
| `total_sessions` | integer |
| `status` | string |
| `next_recommended_window` | string? |

### `UpcomingAppointmentSummary`

| Field | Type |
| ----- | ---- |
| `appointment_id` | string |
| `treatment_type` | string |
| `scheduled_start` | string |
| `scheduled_start_local` | string? |
| `dentist_name` | string? |
| `chair_name` | string? |
| `status` | string |

---

## Enums

| Enum | Values |
| ---- | ------ |
| `UserRole` | `PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN` |
| `ShiftPreference` | `MORNING`, `EVENING`, `ANY` |
| `AppointmentAction` | `CANCEL`, `RESCHEDULE` |
| `AppointmentStatus` | `ARRIVED`, `WAITING`, `IN_TREATMENT`, `COMPLETED`, `NO_SHOW` |
| `WalkInUrgency` | `ROUTINE`, `PRIORITY` |
| `NoticeTemplateType` | `REMINDER`, `DELAY_NOTICE`, `SLOT_OFFER` |

---

## Errors and Guardrails

### HTTP Middleware Errors (`app/middleware.py`)

| HTTP Status | `error` Code | Trigger |
| ----------- | ------------ | ------- |
| `401` | `UNAUTHORIZED` | Missing `Authorization` header outside dev fallback (`ENVIRONMENT != "development"` or empty `DEFAULT_CLINIC_ID`). |
| `401` | `INVALID_TOKEN` | Bad signature, expired `exp`, wrong `aud`/`iss`, missing `clinic_id`/`user_id`/`role`, or unrecognized role. |
| `403` | `TENANT_MISMATCH` | `X-Clinic-ID` header value does not match `clinic_id` claim inside the verified JWT. |

### Tool-Level `MCPToolError.error_code` Values (`mcp_surface/tools/*.py`)

Tools never leak raw Python tracebacks to the LLM; they catch known failures and return `format_tool_error(...)`:

| `error_code` | Trigger | Actionable Guidance Returned |
| ------------ | ------- | ---------------------------- |
| `PERMISSION_DENIED` | `verify_tool_access` fails (missing context, caller role not in `TOOL_PERMISSIONS` / `ACTION_PERMISSIONS`, or backend `403` on protected action) | Tells client/agent which roles are permitted or to escalate. |
| `POLICY_VIOLATION` | `cancel_or_reschedule_request` violates clinic minimum notice window or max reschedule cap for `PATIENT_AGENT` | Advises connecting caller with Reception/Admin staff to review or override. |
| `VALIDATION_ERROR` | Pydantic schema or validator failure (invalid phone number, bad internal `date`, `idempotency_key` < 8 chars when supplied, out-of-range duration/delay) | Returns caller-friendly hints without leaking technical terms. |
| `CROSS_TENANT_PATIENT_ACCESS_BLOCKED` | `PATIENT_AGENT` JWT has `patient_phone` that does not match `lookup_or_register_patient(phone=...)` | Advises verifying caller identity or escalating to front desk. |
| `STAFF_CONFIRMATION_REQUIRED` | `insert_emergency_visit(..., confirmed_by_staff=False)` | Instructs agent to obtain verbal/UI staff confirmation first. |
| `BOOKING_SLOT_CONFLICT` | `book_appointment`, `create_booking_request`, or `cancel_or_reschedule_request` receives `409 Conflict` (`BackendConflictError`) | Populates `recovery_hints` with `feasible_alternatives` and instructs agent to re-query slots. |
| `RATE_LIMIT_EXCEEDED` | `create_booking_request` receives `429 Too Many Requests` (max pending requests reached for patient) | Advises waiting for staff approval of existing requests. |
| `BACKEND_TIMEOUT` | Upstream request exceeds `BACKEND_TIMEOUT_SECONDS` (default `3.0s`) -> `BackendTimeoutError` (`504`) | Advises retry (keeping the same `idempotency_key` for bookings/notices). |
| `BACKEND_UNAVAILABLE` | Connection error to backend (`BackendConnectionError`, `503`) | Instructs caller to check that the FastAPI backend is running. |
| `BACKEND_ERROR` | Any HTTP `>= 400` response (other than `409`) -> `BackendError` | Surfaces backend `detail` message safely. |

---

## Environment Variables

Defined in `core/config.py` (`Settings`) and exemplified in `apps/mcp/.env.example`.

| Variable | Default | Purpose |
| -------- | ------- | ------- |
| `MCP_SERVER_HOST` | `0.0.0.0` | Bind host for Uvicorn / FastMCP. |
| `MCP_SERVER_PORT` | `8001` | Port for Uvicorn (`http://localhost:8001`). |
| `MCP_ENDPOINT_PATH` | `/mcp` | Streamable HTTP endpoint mount path. |
| `ENVIRONMENT` | `development` | Enables dev reload, Starlette debug, and optional unauthenticated dev fallback when `DEFAULT_CLINIC_ID` is set. |
| `CORS_ALLOWED_ORIGINS` | `*` | Comma-separated origins (or `*`). |
| `MCP_ALLOWED_HOSTS` | `""` | Empty disables FastMCP DNS-rebinding host blocking (supports ngrok/reverse proxies); set comma-separated hosts to lock down. |
| `CLINIC_BACKEND_BASE_URL` | `http://localhost:8000` | Target base URL for `dental-backend` HTTP requests. |
| `BACKEND_TIMEOUT_SECONDS` | `3.0` | Hard HTTP SLA timeout for voice/clinic backend requests. |
| `USE_LOCAL_CLINICAL_STORE` | `true` | `false` forces all clinical calls over HTTP to `CLINIC_BACKEND_BASE_URL`; `true` uses `db_client` reads (if configured) + `mock_store`. |
| `MCP_DATABASE_URL` | `""` | PostgreSQL async SQLAlchemy URL via PgBouncer (`postgresql+asyncpg://mcp_svc:...@localhost:6432/shared_db`). |
| `USE_DB_READS` | `bool(MCP_DATABASE_URL)` | Enables direct RLS reads from `dental.*` when `USE_LOCAL_CLINICAL_STORE=true` and `clinic_id` is a valid UUID. |
| `USE_DB_AUDIT_LOGS` | `true` | Records every tool call in `mcp.tool_audit_logs` whenever `MCP_DATABASE_URL` is configured and `clinic_id` is a valid UUID. |
| `JWT_SECRET_KEY` | dev secret | HS256 signing/verification secret (must match issuer/backend in non-dev environments). |
| `JWT_ALGORITHM` | `HS256` | JWT verification algorithm. |
| `JWT_AUDIENCE` | `None` | Optional expected `aud` claim (`dental-clinic-mcp` in `.env.example`). |
| `JWT_ISSUER` | `None` | Optional expected `iss` claim (`dental-clinic-auth-service` in `.env.example`). |
| `DEFAULT_CLINIC_ID` | `clinic_dev_001` | Fallback tenant ID for unauthenticated requests in `development` mode and `generate_test_jwt()` (set to a seeded clinic UUID when testing with `shared_db`). |
| `DEFAULT_USER_ID` | `usr_dev_test` | Fallback actor user ID for dev unauthenticated requests and `generate_test_jwt()` (set to a seeded `dental.users` UUID when integrating with `dental-backend`). |
| `DEFAULT_CLINIC_TIMEZONE` | `Asia/Kolkata` | Fallback IANA clinic timezone used when converting UTC timestamps into local display strings (`start_time_local`, `scheduled_start_local`). |
| `VOICE_AGENT_BASE_URL` | fallback to `CLINIC_BACKEND_BASE_URL` / ngrok | Target URL for `HttpBackendClient` voice config, partner registration, and LiveKit session APIs. |
| `PARTNER_API_KEY` | `""` | `X-API-Key` credential for voice session creation/disconnect. |
| `SUPABASE_URL` | `https://uhpwjzaiawpmbgyjztuj.supabase.co` | Voice backend public Supabase URL reference. |
| `SUPABASE_ANON_KEY` | public anon key | Voice backend public anon key reference. |
| `LIVEKIT_URL` | `wss://moviq-voice-agent-r4keaj3t.livekit.cloud` | LiveKit Cloud WebSocket URL reference. |
