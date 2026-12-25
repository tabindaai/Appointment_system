"""Low-level asynchronous HTTP client for FastAPI clinical & voice agent APIs."""

import logging
from typing import Any, Dict, List, Optional

import httpx

from dental_mcp.core.config import settings
from dental_mcp.core.context import RequestContext
from dental_mcp.data.endpoints import (
    BackendConflictError,
    BackendConnectionError,
    BackendEndpoints,
    BackendError,
    BackendTimeoutError,
)

logger = logging.getLogger("dental_mcp.data.http_client")


class HttpBackendClient:
    """Async HTTP transport wrapper injecting tenant headers and standardized error handling."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.base_url = (base_url or settings.clinic_backend_base_url).rstrip("/")
        self.timeout_seconds = timeout_seconds or settings.backend_timeout_seconds
        self._transport = transport

    @property
    def transport(self) -> Optional[httpx.AsyncBaseTransport]:
        return self._transport

    def set_transport(self, transport: Optional[httpx.AsyncBaseTransport]) -> None:
        """Set or reset custom transport (e.g. for testing with httpx.MockTransport)."""
        self._transport = transport

    @staticmethod
    def _build_headers(context: Optional[RequestContext]) -> Dict[str, str]:
        """Inject tenant identification and forwarded Bearer token."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if context:
            headers["X-Clinic-ID"] = context.clinic_id
            if context.raw_token:
                headers["Authorization"] = f"Bearer {context.raw_token}"
        return headers

    @staticmethod
    def _safe_json(response: httpx.Response) -> Dict[str, Any]:
        try:
            return response.json()
        except Exception:
            return {"raw_response": response.text}

    async def request(
        self,
        method: str,
        path: str,
        context: Optional[RequestContext] = None,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        payload: Optional[Dict[str, Any]] = None,
        base_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute an asynchronous HTTP request with standardized error handling."""
        req_headers = self._build_headers(context)
        if headers:
            req_headers.update(headers)

        body = payload if payload is not None else json_data
        target_base_url = (base_url or self.base_url).rstrip("/")
        is_loopback = target_base_url.startswith(
            ("http://localhost", "http://127.0.0.1", "https://localhost", "https://127.0.0.1")
        )

        try:
            async with httpx.AsyncClient(
                base_url=target_base_url,
                timeout=httpx.Timeout(self.timeout_seconds),
                transport=self._transport,
                trust_env=not is_loopback,
            ) as client:
                response = await client.request(
                    method=method,
                    url=path,
                    headers=req_headers,
                    params=params,
                    json=body,
                )
        except httpx.TimeoutException as e:
            logger.error("Backend timeout calling %s: %s", path, str(e))
            raise BackendTimeoutError(
                f"Backend call to {path} timed out after {self.timeout_seconds}s."
            ) from e
        except httpx.ConnectError as e:
            logger.error("Backend connection failed for %s: %s", path, str(e))
            raise BackendConnectionError(
                f"Cannot connect to FastAPI backend at {target_base_url}. Please ensure the backend is running."
            ) from e
        except httpx.RequestError as e:
            logger.error("HTTP request error on %s: %s", path, str(e))
            raise BackendError(f"Network error communicating with backend: {str(e)}") from e

        if response.status_code == 409:
            err_payload = self._safe_json(response)
            detail = err_payload.get("detail")
            if isinstance(detail, dict):
                conflict_msg = str(
                    detail.get("message")
                    or detail.get("detail")
                    or "Schedule conflict: Selected slot is no longer available."
                )
                normalized_payload = dict(err_payload)
                if (
                    "feasible_alternatives" not in normalized_payload
                    and "feasible_alternatives" in detail
                ):
                    normalized_payload["feasible_alternatives"] = detail["feasible_alternatives"]
            else:
                conflict_msg = (
                    str(detail)
                    if detail is not None and str(detail).strip()
                    else "Schedule conflict: Selected slot is no longer available."
                )
                normalized_payload = err_payload
            raise BackendConflictError(
                conflict_msg,
                error_payload=normalized_payload,
            )

        if response.status_code >= 400:
            err_payload = self._safe_json(response)
            detail = err_payload.get("detail", response.text)
            raise BackendError(
                message=f"Backend error ({response.status_code}): {detail}",
                status_code=response.status_code,
                error_payload=err_payload,
            )

        return self._safe_json(response)

    # ------------------------------------------------------------------------
    # Voice Agent Backend Integration Methods (Colleagues' LiveKit/Pipecat API)
    # ------------------------------------------------------------------------

    async def get_voice_agent_config(self) -> Dict[str, Any]:
        """Fetch public configuration (Supabase URL, anon key, LiveKit URL) from voice backend."""
        return await self.request(
            method="GET",
            path=BackendEndpoints.VOICE_CONFIG,
            base_url=settings.voice_agent_base_url,
        )

    async def register_partner(
        self,
        name: str,
        webhook_url: Optional[str] = None,
        allowed_origins: Optional[List[str]] = None,
        max_total_sessions: int = 5,
        max_sessions_per_partner: int = 5,
        connects_per_minute: int = 10,
    ) -> Dict[str, Any]:
        """Register the MCP server / Clinic as a partner in the Voice Agent backend."""
        payload: Dict[str, Any] = {
            "name": name,
            "max_total_sessions": max_total_sessions,
            "max_sessions_per_partner": max_sessions_per_partner,
            "connects_per_minute": connects_per_minute,
        }
        if webhook_url:
            payload["webhook_url"] = webhook_url
        if allowed_origins:
            payload["allowed_origins"] = allowed_origins

        return await self.request(
            method="POST",
            path=BackendEndpoints.VOICE_PARTNER_REGISTER,
            payload=payload,
            base_url=settings.voice_agent_base_url,
        )

    async def create_voice_session(
        self,
        partner_api_key: Optional[str] = None,
        user_jwt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Start a voice session on the colleagues' backend (mints LiveKit room and tokens)."""
        api_key = partner_api_key or settings.partner_api_key
        headers: Dict[str, str] = {}
        if api_key:
            headers["X-API-Key"] = api_key
        if user_jwt:
            headers["Authorization"] = f"Bearer {user_jwt}"

        return await self.request(
            method="POST",
            path=BackendEndpoints.VOICE_SESSIONS,
            headers=headers,
            base_url=settings.voice_agent_base_url,
        )

    async def disconnect_voice_session(
        self,
        session_id: str,
        partner_api_key: Optional[str] = None,
        user_jwt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Disconnect an active partner voice session."""
        api_key = partner_api_key or settings.partner_api_key
        headers: Dict[str, str] = {}
        if api_key:
            headers["X-API-Key"] = api_key
        if user_jwt:
            headers["Authorization"] = f"Bearer {user_jwt}"

        path = BackendEndpoints.VOICE_SESSION_DISCONNECT.format(session_id=session_id)
        return await self.request(
            method="POST",
            path=path,
            headers=headers,
            base_url=settings.voice_agent_base_url,
        )
