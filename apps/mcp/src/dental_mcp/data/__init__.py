"""Data access layer: HTTP backend, PostgreSQL (`company_db`), and mock store."""

from dental_mcp.data.db.client import DatabaseClient, db_client
from dental_mcp.data.endpoints import (
    BackendConflictError,
    BackendConnectionError,
    BackendEndpoints,
    BackendError,
    BackendTimeoutError,
)
from dental_mcp.data.gateway import ClinicalGateway, backend_client, clinical_gateway
from dental_mcp.data.http_client import HttpBackendClient
from dental_mcp.data.mock_store import ClinicalStore, clinical_store

__all__ = [
    "BackendConflictError",
    "BackendConnectionError",
    "BackendEndpoints",
    "BackendError",
    "BackendTimeoutError",
    "ClinicalGateway",
    "ClinicalStore",
    "DatabaseClient",
    "HttpBackendClient",
    "backend_client",
    "clinical_gateway",
    "clinical_store",
    "db_client",
]
