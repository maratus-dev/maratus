"""What one client of the endpoint may take, so that no client, with or without a password, holds the others up:
PostgreSQL's own defaults where it has one (docs/design/pgwire.md compares them with other servers'), far past what a
BI tool's driver sends."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Limits:
    """`connections`: open at once (PostgreSQL's max_connections); one more is refused with SQLSTATE 53300.
    `auth_timeout`: seconds from the connection to its password checked (PostgreSQL's authentication_timeout).
    `startup_message`, `auth_message`: bytes of the first message and of the password (PostgreSQL's
    MAX_STARTUP_PACKET_LENGTH, PG_MAX_AUTH_TOKEN_LENGTH); `message`: bytes of any message after them.
    `message_timeout`: seconds for the rest of a message once its first byte came; `idle_timeout`: seconds between two
    messages (None: no limit, as PostgreSQL's idle_session_timeout of 0, since tools keep connections in a pool).
    `catalog_timeout`: seconds a query over pg_catalog or information_schema may run (57014 when cut); `catalog_rows`,
    `catalog_bytes`: the size of its answer (54000 past it)."""
    connections: int = 100
    auth_timeout: float = 60.0
    startup_message: int = 10_000
    auth_message: int = 65_535
    message: int = 16 * 1024 * 1024
    message_timeout: float = 60.0
    idle_timeout: float | None = None
    catalog_timeout: float = 10.0
    catalog_rows: int = 100_000
    catalog_bytes: int = 64 * 1024 * 1024
