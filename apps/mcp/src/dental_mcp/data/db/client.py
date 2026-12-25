"""PgBouncer session manager and `mcp.tool_audit_logs` writer."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional
import uuid

from dental_mcp.core.config import settings
from dental_mcp.core.context import RequestContext
from dental_mcp.data.db.queries import DbQueriesMixin, parse_uuid

logger = logging.getLogger("dental_mcp.data.db")

try:
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
except ImportError:
    IntegrityError = Exception  # type: ignore[misc,assignment]
    AsyncSession = Any  # type: ignore[misc,assignment]
    async_sessionmaker = Any  # type: ignore[misc,assignment]

try:
    from company_db.models.mcp import ToolAuditLog
    from company_db.session import create_session_factory

    _COMPANY_DB_AVAILABLE = True
except ImportError:
    ToolAuditLog = None  # type: ignore[assignment]
    create_session_factory = None  # type: ignore[assignment]
    _COMPANY_DB_AVAILABLE = False


class DatabaseClient(DbQueriesMixin):
    """Async PostgreSQL client backed by `company_db` and PgBouncer."""

    def __init__(self) -> None:
        self._session_factory: Optional[async_sessionmaker[AsyncSession]] = None
        self._bound_url: Optional[str] = None
        self._bound_loop: Optional[asyncio.AbstractEventLoop] = None
        self._warned_audit_disabled: bool = False

    def is_enabled(self) -> bool:
        """Return True when `company_db` is installed and `MCP_DATABASE_URL` is set."""
        return _COMPANY_DB_AVAILABLE and bool(settings.mcp_database_url.strip())

    def should_read_from_db(
        self,
        context: Optional[RequestContext],
        clinic_id: Optional[str] = None,
    ) -> bool:
        """Return True when read queries should hit PostgreSQL for this request."""
        if not (self.is_enabled() and settings.use_db_reads):
            return False
        effective_clinic_id = clinic_id or (context.clinic_id if context else settings.default_clinic_id)
        return parse_uuid(effective_clinic_id) is not None

    def should_audit(self, context: Optional[RequestContext]) -> bool:
        """Return True when tool executions should be logged to `mcp.tool_audit_logs`."""
        if not (self.is_enabled() and settings.use_db_audit_logs):
            return False
        clinic_id = context.clinic_id if context else settings.default_clinic_id
        return parse_uuid(clinic_id) is not None

    def init(self) -> Optional[async_sessionmaker[AsyncSession]]:
        """Initialize (or reuse) the startup async session factory."""
        if not self.is_enabled():
            if settings.use_db_audit_logs:
                reason = (
                    "company_db package is not installed"
                    if not _COMPANY_DB_AVAILABLE
                    else "MCP_DATABASE_URL is empty"
                )
                logger.warning(
                    "DatabaseClient disabled (%s); mcp.tool_audit_logs writes will be skipped.",
                    reason,
                )
            return None

        db_url = settings.mcp_database_url.strip()
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if (
            self._session_factory is not None
            and self._bound_url == db_url
            and (running_loop is None or self._bound_loop is running_loop)
        ):
            return self._session_factory

        self._session_factory = create_session_factory(
            db_url,
            pool_size=2,
            max_overflow=2,
            use_pgbouncer=True,
        )
        self._bound_url = db_url
        self._bound_loop = running_loop
        logger.info("Initialized shared PostgreSQL session factory (PgBouncer mode)")
        return self._session_factory

    async def close(self) -> None:
        """Dispose the SQLAlchemy engine cleanly on server shutdown."""
        if self._session_factory is None:
            return
        try:
            engine = self._session_factory.kw.get("bind")
            if engine is not None:
                await engine.dispose()
        except Exception as exc:
            logger.debug("Error disposing DB engine: %s", exc)
        finally:
            self._session_factory = None
            self._bound_url = None
            self._bound_loop = None

    def _get_factory(self) -> async_sessionmaker[AsyncSession]:
        factory = self.init()
        if factory is None:
            raise RuntimeError("DatabaseClient is not enabled (check company_db and MCP_DATABASE_URL).")
        return factory

    @staticmethod
    def _clinic_uuid(clinic_id: Optional[str]) -> uuid.UUID:
        cid = parse_uuid(clinic_id or settings.default_clinic_id)
        if cid is None:
            raise ValueError(f"clinic_id '{clinic_id}' is not a valid UUID for PostgreSQL RLS.")
        return cid

    async def log_tool_audit(
        self,
        *,
        tool_name: str,
        input_payload: Dict[str, Any],
        output_payload: Optional[Dict[str, Any]],
        status: str,
        latency_ms: int,
        context: Optional[RequestContext],
    ) -> None:
        """Persist a tool invocation record in `mcp.tool_audit_logs` without failing the caller."""
        if not self.should_audit(context):
            if not self.is_enabled() and settings.use_db_audit_logs and not self._warned_audit_disabled:
                self._warned_audit_disabled = True
                logger.warning(
                    "Skipping mcp.tool_audit_logs writes because DatabaseClient is disabled "
                    "(company_db_available=%s, mcp_database_url_set=%s).",
                    _COMPANY_DB_AVAILABLE,
                    bool(settings.mcp_database_url.strip()),
                )
            elif self.is_enabled() and settings.use_db_audit_logs:
                logger.warning(
                    "Skipped mcp.tool_audit_logs write for %s: clinic_id '%s' is not a valid UUID.",
                    tool_name,
                    context.clinic_id if context else settings.default_clinic_id,
                )
            return

        clinic_uuid = parse_uuid(context.clinic_id if context else settings.default_clinic_id)
        if clinic_uuid is None:
            return

        call_session_uuid = parse_uuid(context.call_session_id if context else None)
        payload_with_actor: Dict[str, Any] = dict(input_payload)
        if context is not None:
            payload_with_actor["_actor"] = {
                "user_id": context.user_id,
                "role": context.role.value,
            }
            if context.call_session_id and call_session_uuid is None:
                payload_with_actor["_actor"]["raw_call_session_id"] = context.call_session_id

        async def _insert_row(session_uuid: Optional[uuid.UUID]) -> None:
            factory = self._get_factory()
            async with factory() as session:
                session.add(
                    ToolAuditLog(
                        clinic_id=clinic_uuid,
                        call_session_id=session_uuid,
                        mcp_server_name="dental-clinic-mcp",
                        tool_name=tool_name,
                        input_payload=payload_with_actor,
                        output_payload=output_payload,
                        status=status,
                        latency_ms=latency_ms,
                    )
                )
                await session.commit()

        try:
            await _insert_row(call_session_uuid)
        except IntegrityError as exc:
            # Voice sessions may not exist in voice.call_sessions yet (e.g. standalone/E2E runs);
            # retry with call_session_id=None so tool audit telemetry is never lost silently.
            if call_session_uuid is not None:
                logger.warning(
                    "Audit call_session_id '%s' failed FK check (%s); saving %s audit row without FK link.",
                    call_session_uuid,
                    exc,
                    tool_name,
                )
                payload_with_actor.setdefault("_actor", {})["unlinked_call_session_id"] = str(
                    call_session_uuid
                )
                try:
                    await _insert_row(None)
                except Exception as retry_exc:
                    logger.warning(
                        "Failed to write mcp.tool_audit_logs retry for %s: %s", tool_name, retry_exc
                    )
            else:
                logger.warning("Failed to write mcp.tool_audit_logs for %s: %s", tool_name, exc)
        except Exception as exc:
            logger.warning("Failed to write mcp.tool_audit_logs for %s: %s", tool_name, exc)


db_client = DatabaseClient()
