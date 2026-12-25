# Dental Clinic Operations MCP Server (FastMCP)

A production-ready, schema-validated Model Context Protocol (MCP) server connecting conversational AI agents (Voice, Phone, Web Chat, and Reception Copilot) to the core FastAPI Dental Clinic Operations backend.

Built using the **Official MCP Python SDK (FastMCP)**, **Streamable HTTP transport (`/mcp`)**, **Pydantic v2**, **Asynchronous HTTPX**, and **PyJWT**.

---

## 1. Project Overview

The Dental MCP Server acts as a deterministic, safe gateway between LLM-driven agents and the transactional clinic backend. Rather than allowing conversational models to directly query SQL databases or invent appointment times, the MCP server enforces strict domain boundaries:

- **Thin MCP Adapter Architecture:** No duplicated booking algorithms or capacity calculations. Write operations delegate to the local `ClinicalStore` (`data/mock_store.py`) or the FastAPI domain service (`USE_LOCAL_CLINICAL_STORE=false`) through `ClinicalGateway` (`data/gateway.py`).
- **Shared PostgreSQL Integration (`company_db` + PgBouncer):** `DatabaseClient` (`data/db/client.py` + `data/db/queries.py`) automatically logs every tool invocation into `mcp.tool_audit_logs` and performs tenant-scoped (RLS) read-only queries on `dental.*` when `MCP_DATABASE_URL` and `USE_DB_READS=true` are configured.
- **Auto-Switching Data Store:** Uses local mock store (`data/mock_store.py`) and optional `db_client` RLS reads when `USE_LOCAL_CLINICAL_STORE=true`. Set `USE_LOCAL_CLINICAL_STORE=false` to route domain API calls to the FastAPI `dental-backend`.
- **Tenant Isolation & CORS:** Enforces multi-tenant data isolation by validating `clinic_id` in signed JWT claims, checking `X-Clinic-ID` on every tool call, scoping PostgreSQL sessions via `get_tenant_session`, and configuring CORS via `CORS_ALLOWED_ORIGINS`.
- **Role-Based Access Control (RBAC):** Dynamically restricts tool execution according to caller role (`PATIENT_AGENT`, `RECEPTION`, `DENTIST`, `ADMIN`).
- **Human-in-the-Loop Guardrails:** High-impact scheduling operations (e.g. schedule recovery proposals or emergency insertions) require explicit human confirmation from authorized clinic staff.
- **Voice-Latency Guardrails:** Enforces a strict 3-second backend execution timeout so conversational voice phone agents (Exotel PSTN / WebRTC) never stall.

---

## 2. System Architecture

```
  AI AGENT CLIENTS (MCP Hosts)
  +-------------------------------+   +-------------------------------+   +-------------------------------+
  |  Patient Voice / Phone Agent  |   |   Front-Desk Staff Copilot    |   |  Dentist Chairside Assistant  |
  | (Exotel PSTN / WebRTC Voice)  |   |    (Reception Next.js UI)     |   |      (Tablet Voice/Chat)      |
  +-------------------------------+   +-------------------------------+   +-------------------------------+
                 |                                    |                                    |
                 +------------------------------------+------------------------------------+
                                                      |
                                 MCP Streamable HTTP (POST /mcp)
                                 Headers: Authorization: Bearer <JWT>, X-Clinic-ID
                                                      v
  +-------------------------------------------------------------------------------------------------------+
  |                               DENTAL MCP SERVER (FastMCP / Starlette)                                 |
  |  +-------------------------------------------------------------------------------------------------+  |
  |  | 1. JWT Authentication & Tenant Isolation Middleware (PyJWT)                                     |  |
  |  |    - Validates JWT signature, expiration, and extracts: clinic_id, user_id, role                |  |
  |  |    - Enforces tenant isolation: X-Clinic-ID cross-check                                         |  |
  |  |    - Dynamic Tool Filtering via get_permitted_tools_for_role()                                  |  |
  |  +-------------------------------------------------------------------------------------------------+  |
  |  +-----------------------+  +----------------------+  +---------------------+  +-------------------+  |
  |  | Group A: Booking (7)  |  | Group B: LiveOps (5) |  | Group C: Recov (4)  |  | Group D: Comms (3)|  |
  |  +-----------------------+  +----------------------+  +---------------------+  +-------------------+  |
  |  +-------------------------------------------------------------------------------------------------+  |
  |  | 2. Auto-Switching Gateway & DB Client (data/gateway.py / data/db/)                                |  |
  |  |    - MCP_DATABASE_URL set            → audit logs in mcp.tool_audit_logs + RLS reads on dental.* |  |
  |  |    - USE_LOCAL_CLINICAL_STORE=true  → built-in in-memory store (mock_store.py) for dev writes  |  |
  |  |    - USE_LOCAL_CLINICAL_STORE=false → real HTTP calls to FastAPI backend (data/http_client.py)|  |
  |  +-------------------------------------------------------------------------------------------------+  |
  |  +-------------------------------------------------------------------------------------------------+  |
  |  | 3. Read-Only Clinical Resources & Prompts                                                       |  |
  |  |    - clinic://{clinic_id}/config/shifts    clinic://{clinic_id}/treatments/catalog              |  |
  |  |    - clinic://{clinic_id}/board/live       intake_booking_prompt / disruption_briefing_prompt    |  |
  |  +-------------------------------------------------------------------------------------------------+  |
  +-------------------------------------------------------------------------------------------------------+
                                                      |
                                Domain Calls over Internal HTTP / Private Network
                                                      v
  +-------------------------------------------------------------------------------------------------------+
  |                                  FASTAPI CLINIC OPERATIONS BACKEND                                    |
  |                   - OR-Tools CP-SAT Solver (Conflict-Free Capacity Engine)                            |
  |                   - PostgreSQL 16 (GiST Range Constraints, Schedules, Audit Logs)                     |
  |                   - Redis 7 & Celery (WhatsApp Outbox & Idempotency Store)                             |
  +-------------------------------------------------------------------------------------------------------+
                                                      |
  +-------------------------------------------------------------------------------------------------------+
  |                           VOICE AGENT BACKEND (Colleagues' Service)                                   |
  |                   - Pipecat + LiveKit + Sarvam STT/TTS + Groq LLM + Exotel                           |
  |                   - Supabase Auth + Partner Registration                                               |
  +-------------------------------------------------------------------------------------------------------+
```

---

## 3. Technology Stack

- **Python 3.12+** (developed on 3.13)
- **MCP Python SDK (`mcp` 2.x / FastMCP)**: Implements Model Context Protocol tools, resources, and prompts.
- **Streamable HTTP Transport**: Modern SSE/POST transport exposed at `/mcp`.
- **Pydantic v2 (`pydantic>=2.9`)**: Strict typing, input validation, and structured error responses.
- **HTTPX (`httpx>=0.28`)**: Non-blocking asynchronous HTTP client with timeout handling.
- **PyJWT (`pyjwt>=2.10`)**: Cryptographic validation of Bearer JWT tokens.
- **Starlette / FastAPI / Uvicorn:** High-performance ASGI web framework and server (with `CORSMiddleware` support).
- **Shared PostgreSQL (`company-db` / SQLAlchemy Async + asyncpg + pgvector):** PgBouncer-compatible async DB layer for `mcp.tool_audit_logs` and RLS-scoped `dental.*` reads.
- **Pytest (`pytest>=8.0`, `pytest-asyncio>=0.24`):** Comprehensive automated test suite (82 tests).

---

## 4. Directory Structure

```
mcp-tools/
├── run_mcp_server.py                  # Quick-start: run MCP server from mcp-tools/
├── Dockerfile                         # Container image build (copies ../db + mcp-tools/)
├── Dockerfile.dockerignore            # Docker build context exclusions
│
├── apps/mcp/
│   ├── pyproject.toml                 # Dependencies and pytest configuration
│   ├── requirements.txt               # Pip requirements
│   ├── .env                           # Active local environment variables (gitignored)
│   ├── .env.example                   # MCP environment template
│   ├── BACKEND_INTEGRATION_GUIDE.md   # Exact backend endpoints, schemas, and integration contract
│   ├── MCP_REFERENCE.md               # Complete API-style MCP reference (tools, resources, prompts, schemas)
│   │
│   ├── scripts/
│   │   ├── quick_test_tools.py        # Quick local tool verification with test JWTs
│   │   ├── test_voice_backend.py      # Connectivity test to colleague's voice backend
│   │   └── register_partner.py        # Register as partner on Voice Agent backend
│   │
│   ├── src/
│   │   └── dental_mcp/
│   │       ├── __init__.py            # Package metadata
│   │       ├── app/                   # HTTP & FastMCP entrypoint layer
│   │       │   ├── server.py          # Creates FastMCP + Starlette app (/health, /info, /mcp)
│   │       │   └── middleware.py      # JWTAuthMiddleware, CORS & MCP context sync
│   │       ├── core/                  # Configuration, security & RBAC permissions
│   │       │   ├── config.py          # Settings, UserRole, TOOL_PERMISSIONS & ACTION_PERMISSIONS
│   │       │   └── context.py         # RequestContext, JWT decode/mint, verify_tool_access
│   │       ├── mcp_surface/           # Everything exposed to the AI client
│   │       │   ├── resources.py       # 3 Clinical URI resources
│   │       │   ├── prompts.py         # 2 Reusable workflow prompt templates
│   │       │   ├── schemas/           # Domain-split Pydantic models (common, booking, live_ops, recovery, analytics)
│   │       │   └── tools/             # 17 tools grouped across 4 modules (booking, live_ops, recovery, analytics)
│   │       └── data/                  # Storage, HTTP backend & DB routing layer
│   │           ├── gateway.py         # ClinicalGateway router (HTTP vs DB vs Mock) + audit logs
│   │           ├── endpoints.py       # BackendEndpoints routes + BackendError exceptions
│   │           ├── http_client.py     # Async httpx client + voice agent endpoints
│   │           ├── db/                # Shared Postgres (client.py session/audit + queries.py RLS reads)
│   │           └── mock_store.py      # In-memory clinical fallback (dev/demo mode)
│   │
│   └── tests/
│       ├── __init__.py                # Test suite package
│       ├── conftest.py                # JWT minting fixtures and mock transports
│       ├── test_server.py             # Server startup, health check, CORS, Streamable HTTP E2E
│       ├── test_auth.py               # JWT validation, claims, expiration, action & role RBAC
│       ├── test_booking.py            # Group A tool tests (policies, conflicts, reschedule/cancel RBAC, clinic info)
│       ├── test_db_integration.py     # Shared DB routing, policy helpers, fallback, and audit logging tests
│       ├── test_live_ops.py           # Group B tool tests (floor board, walk-in, grace period policy, status)
│       ├── test_recovery.py           # Group C tool tests (human-in-the-loop approval, triage)
│       ├── test_analytics.py          # Group D tool tests (journeys, notices, daily KPIs)
│       └── test_resources.py          # Clinical resources & prompts tests
```

---

## 5. Complete Catalog of 19 MCP Tools

| #           | Tool Name                                | Allowed Roles                                       | Description                                                                                                                                                                                                |
| ----------- | ---------------------------------------- | --------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Group A** | **Patient Lookup, Capacity & Booking**   |                                                     |                                                                                                                                                                                                            |
| 1           | `get_clinic_info`                        | PATIENT_AGENT, RECEPTION, DENTIST, ADMIN            | Returns clinic metadata, shifts, `blocked_slots`, active dentists, chairs, and `policies`.                                                                                                                 |
| 2           | `lookup_or_register_patient`             | PATIENT_AGENT, RECEPTION, DENTIST, ADMIN            | Finds/registers patient by phone; checks journeys, `name_mismatch`, and repeat `NO_SHOW` risk flags.                                                                                                       |
| 3           | `get_treatment_catalog`                  | ALL                                                 | Returns procedures, durations, and multi-session rules.                                                                                                                                                    |
| 4           | `check_feasible_slots`                   | ALL                                                 | Queries Capacity Engine for conflict-free start slots in clinic timezone.                                                                                                                                  |
| 5           | `create_booking_request`                 | PATIENT_AGENT, ADMIN                                | Submits staff-approval booking request (`POST /api/v1/booking-requests`) with `booking_ref` & `policy_summary` to share while booking.                                                                     |
| 6           | `book_appointment`                       | RECEPTION, ADMIN                                    | Atomically books slot under GiST constraints with auto idempotency key & `policy_summary`.                                                                                                                 |
| 7           | `cancel_or_reschedule_request`           | PATIENT_AGENT (`RESCHEDULE` only), RECEPTION, ADMIN | Direct `CANCEL` allowed only for `RECEPTION`/`ADMIN`; `RESCHEDULE` supports `new_start_time` or `preferred_new_date`, enforcing notice window & reschedule cap (`POLICY_VIOLATION` / staff `late_change`). |
| **Group B** | **Live Clinic Floor Operations**         |                                                     |                                                                                                                                                                                                            |
| 8           | `get_live_clinic_board`                  | RECEPTION, DENTIST, ADMIN                           | Real-time capacity bar, active chair timers, and waiting queue.                                                                                                                                            |
| 9           | `add_walk_in_patient`                    | RECEPTION, ADMIN                                    | Places walk-in into buffer capacity; flags shift overflow risk.                                                                                                                                            |
| 10          | `update_appointment_status`              | RECEPTION, DENTIST, ADMIN                           | Transitions status (`ARRIVED`, `WAITING`, `IN_TREATMENT`, `COMPLETED`, `NO_SHOW`) and evaluates arrival grace period.                                                                                      |
| 11          | `report_patient_running_late`            | PATIENT_AGENT, RECEPTION, ADMIN                     | Logs delay, evaluates clinic `late_arrival_grace_minutes`, and surfaces swap recommendation.                                                                                                               |
| 12          | `extend_active_treatment`                | DENTIST, RECEPTION, ADMIN                           | Chairside '+10 Minutes'; invokes recovery solver if collision occurs.                                                                                                                                      |
| **Group C** | **Emergency Triage & Schedule Recovery** |                                                     |                                                                                                                                                                                                            |
| 13          | `simulate_emergency_triage`              | RECEPTION, DENTIST, ADMIN                           | Non-mutating simulation of chair insertion and downstream shift impact.                                                                                                                                    |
| 14          | `insert_emergency_visit`                 | DENTIST, RECEPTION, ADMIN                           | Commits emergency visit; generates PENDING ScheduleProposal.                                                                                                                                               |
| 15          | `get_pending_recovery_proposals`         | RECEPTION, DENTIST, ADMIN                           | Lists recovery proposals with ranked options (Buffer, Shift, Defer).                                                                                                                                       |
| 16          | `approve_recovery_proposal`              | RECEPTION, ADMIN _(Human-only)_                     | Atomic sign-off; applies schedule diffs, audit log, and notices.                                                                                                                                           |
| **Group D** | **Journeys, Messaging & Analytics**      |                                                     |                                                                                                                                                                                                            |
| 17          | `get_patient_treatment_journeys`         | PATIENT_AGENT, RECEPTION, DENTIST, ADMIN            | Multi-sitting treatment progress (e.g. Root Canal Visit 2 of 3).                                                                                                                                           |
| 18          | `send_approved_patient_notice`           | RECEPTION, ADMIN                                    | Deduplicated WhatsApp/SMS notice using pre-approved templates.                                                                                                                                             |
| 19          | `get_daily_operations_summary`           | DENTIST, ADMIN                                      | Aggregates daily KPIs: wait times, on-time %, utilization, overtime.                                                                                                                                       |

---

## 6. Resources and Prompt Templates

### Clinical URI Resources

1. `clinic://{clinic_id}/config/shifts`: Continuous or split shift windows, active dentists, chairs, and buffer allocations.
2. `clinic://{clinic_id}/treatments/catalog`: Clinic procedure list with default durations and multi-session rules.
3. `clinic://{clinic_id}/board/live`: Real-time snapshot of today's waiting queue, occupied chairs, and remaining capacity.

### Reusable Workflow Prompts

1. `intake_booking_prompt`: Guides conversational agents to verify caller identity, check feasible slots before offering times, never hallucinate slots, and book atomically.
2. `disruption_briefing_prompt`: Formats schedule disruption proposals into a rapid 3-bullet comparison for front-desk staff to review and approve.

---

## 7. Installation and Setup

### Prerequisites

- Python 3.12 or newer
- Virtual environment tool (`venv` or `uv`)
- ngrok (for public URL tunneling)

### 1. Create Virtual Environment & Install Dependencies

```bash
python -m venv .venv

# Windows
.\.venv\Scripts\activate

# Linux/Mac
source .venv/bin/activate

pip install --no-deps -e ../db   # Install shared company_db package (run from mcp-tools/)
pip install -e "apps/mcp[db,dev]"
pip install -r apps/mcp/requirements.txt
```

### 2. Configure Environment Variables
Copy `apps/mcp/.env.example` to `apps/mcp/.env` (which `run_mcp_server.py` loads automatically):
```bash
cp apps/mcp/.env.example apps/mcp/.env
```

Edit `apps/mcp/.env` to configure:

```env
# Server & CORS
MCP_SERVER_HOST=0.0.0.0
MCP_SERVER_PORT=8001
MCP_ENDPOINT_PATH=/mcp
ENVIRONMENT=development
CORS_ALLOWED_ORIGINS=*

# Backend (set to your dental-backend URL)
CLINIC_BACKEND_BASE_URL=http://localhost:8000
BACKEND_TIMEOUT_SECONDS=3.0

# Clinical Store Mode
# false = forward clinical calls to dental-backend via HTTP (live integration)
# true  = use db_client RLS reads + built-in in-memory mock data (offline dev/demo)
USE_LOCAL_CLINICAL_STORE=false

# Shared PostgreSQL via PgBouncer (optional; enables audit logs & RLS reads)
MCP_DATABASE_URL=postgresql+asyncpg://mcp_svc:<mcp_svc_password>@localhost:6432/shared_db
USE_DB_READS=true
USE_DB_AUDIT_LOGS=true
DEFAULT_CLINIC_ID=<seeded-clinic-uuid>
DEFAULT_USER_ID=<seeded-user-uuid>

# JWT Authentication
JWT_SECRET_KEY=your-secure-secret-key-at-least-32-bytes
JWT_ALGORITHM=HS256
JWT_AUDIENCE=dental-clinic-mcp
JWT_ISSUER=dental-clinic-auth-service

# Voice Agent Backend (Colleagues' Service)
VOICE_AGENT_BASE_URL=https://freely-neatness-haziness.ngrok-free.dev
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_ANON_KEY=your-supabase-anon-key
LIVEKIT_URL=wss://your-livekit-url.livekit.cloud
PARTNER_API_KEY=your-partner-key
```

---

## 8. Running the Server

### Quick Start (from `mcp-tools/`)

```powershell
python run_mcp_server.py
```

### Alternative Module Launch (from `mcp-tools/apps/mcp/`)

```bash
cd apps/mcp
python -m dental_mcp.app.server
```

### Docker Build & Run (from `moviq-services/` repo root)

```powershell
docker build -f mcp-tools/Dockerfile -t dental-clinic-mcp .
docker run --rm -p 8001:8001 --add-host=host.docker.internal:host-gateway --env-file mcp-tools/apps/mcp/.env -e CLINIC_BACKEND_BASE_URL=http://host.docker.internal:8000 -e MCP_DATABASE_URL=postgresql+asyncpg://mcp_svc:<password>@host.docker.internal:6432/shared_db dental-clinic-mcp
```

The server starts on `http://0.0.0.0:8001`:

| Endpoint                       | Description                                  |
| ------------------------------ | -------------------------------------------- |
| `http://localhost:8001/`       | Visual dashboard (open in browser)           |
| `http://localhost:8001/health` | JSON health/readiness probe                  |
| `http://localhost:8001/info`   | Tool catalog & RBAC matrix                   |
| `http://localhost:8001/mcp`    | MCP Streamable HTTP endpoint (for AI agents) |

---

## 9. Public URL with ngrok

The MCP server runs locally on port 8001. To expose it publicly for your backend/frontend teammates or voice agents:

### One-Time Setup

1. Install ngrok: `winget install --id Ngrok.Ngrok -s winget`
2. Create a free account at [dashboard.ngrok.com](https://dashboard.ngrok.com/signup)
3. Add your auth token: `ngrok config add-authtoken YOUR_TOKEN`
4. Claim a free static domain at [dashboard.ngrok.com/domains](https://dashboard.ngrok.com/domains)

### Start Tunnel (after starting server)

```powershell
# With fixed domain (URL never changes):
.\.venv\Scripts\ngrok.exe http 8001 --domain=your-domain.ngrok-free.app

# Without fixed domain (random URL each time):
.\.venv\Scripts\ngrok.exe http 8001
```

Your teammates access the MCP server at:

```
https://your-domain.ngrok-free.app/mcp      ← MCP endpoint
https://your-domain.ngrok-free.app/health    ← Health check
https://your-domain.ngrok-free.app/          ← Dashboard
```

> **Note:** The ngrok process must be running for the tunnel to work. If you close it, the URL goes offline. When you restart with the same `--domain`, the same URL comes back.

---

## 10. Running Tests

The test suite covers server initialization, authentication, tenant isolation, booking conflicts, human-in-the-loop approvals, and all 19 tools:

```powershell
# From mcp-tools/ (works with both USE_LOCAL_CLINICAL_STORE=true and false)
python -m pytest apps/mcp/tests -v
```

**Results:** 82 tests passed.

---

## 11. Clinical Store & Shared DB Mode

When `MCP_DATABASE_URL` is configured (and `company_db` is installed), the MCP server connects through PgBouncer (`6432`) using the `mcp_svc` role to record all tool calls in `mcp.tool_audit_logs` and read clinic catalog, shifts, live board, recovery proposals, journeys, and daily KPIs from `dental.*` under PostgreSQL Row-Level Security.

When `USE_LOCAL_CLINICAL_STORE=true`, write operations and unconfigured environments use `data/mock_store.py` — a built-in in-memory data store with:

- **5 pre-seeded treatments:** Cleaning, Filling, Root Canal, Extraction, Whitening
- **3 operatory chairs:** CHAIR-1, CHAIR-2, CHAIR-3
- **1 demo patient:** Priya Sharma (P001)
- **Slot collision prevention:** GiST-like simulation ensures no double-bookings
- **Seed journey data:** Sample treatment journey for testing

This means you can run and test the full MCP server **without any external backend**. When the production backend is ready, set `USE_LOCAL_CLINICAL_STORE=false` and all 19 tools will route calls over HTTP instead.

---

## 12. Connecting an MCP Host Client

### For Backend Teammates (Integrating with Voice Agent)

**Option A — MCP Client Library (recommended):**

```python
from mcp.client.session import ClientSession

async with ClientSession(read_stream, write_stream) as session:
    await session.initialize()
    tools = await session.list_tools()          # Discovers all 19 tools
    result = await session.call_tool(
        "create_booking_request",
        {
            "patient_id": "<patient_uuid>",
            "treatment_type_id": "<treatment_uuid>",
            "scheduled_start": "2026-12-10T10:30:00+05:30",
        },
    )
```

**Option B — Direct HTTP POST:**

```python
import httpx

response = await httpx.post(
    "https://your-domain.ngrok-free.app/mcp",
    json={
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "check_feasible_slots",
            "arguments": {
                "date": "2026-12-10",
                "treatment_type_id": "<treatment_uuid>",
                "shift_preference": "MORNING",
            },
        },
    },
    headers={
        "Authorization": "Bearer <JWT_TOKEN>",
        "X-Clinic-ID": "<clinic_uuid>",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
)
```

### Required Headers

| Header                        | Description                                              |
| ----------------------------- | -------------------------------------------------------- |
| `Authorization: Bearer <JWT>` | Signed JWT with `clinic_id`, `user_id`, `role` claims    |
| `X-Clinic-ID`                 | Must match the `clinic_id` in the JWT (tenant isolation) |

### Dynamic Tool Filtering by Role

AI voice agents minted with role `PATIENT_AGENT` automatically see only patient-safe tools:

```python
from dental_mcp.app.server import get_permitted_tools_for_role
from dental_mcp.core.config import UserRole

patient_tools = get_permitted_tools_for_role(UserRole.PATIENT_AGENT)  # 8 tools (direct booking & CANCEL action blocked)
reception_tools = get_permitted_tools_for_role(UserRole.RECEPTION)    # 17 tools
dentist_tools = get_permitted_tools_for_role(UserRole.DENTIST)        # 12 tools
admin_tools = get_permitted_tools_for_role(UserRole.ADMIN)            # 19 tools (all)
```

---

## 13. Helper Scripts

| Script                          | Purpose                                          | Run Command                                     |
| ------------------------------- | ------------------------------------------------ | ----------------------------------------------- |
| `scripts/quick_test_tools.py`   | Test tools locally with auto-generated JWTs      | `python apps/mcp/scripts/quick_test_tools.py`   |
| `scripts/test_voice_backend.py` | Verify connectivity to colleague's voice backend | `python apps/mcp/scripts/test_voice_backend.py` |
| `scripts/register_partner.py`   | Register as a partner on the voice agent backend | `python apps/mcp/scripts/register_partner.py`   |

---

For complete backend endpoint details and schemas, see [BACKEND_INTEGRATION_GUIDE.md](apps/mcp/BACKEND_INTEGRATION_GUIDE.md) and [MCP_REFERENCE.md](apps/mcp/MCP_REFERENCE.md).
#   A p p o i n t m e n t _ s y s t e m  
 