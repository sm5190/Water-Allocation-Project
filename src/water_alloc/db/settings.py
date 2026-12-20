"""Database connection settings.

Connection URLs are read from environment variables, never from command-line
arguments or tracked files, and are never printed: output uses
:func:`describe` which omits credentials.

Roles (see docs/m1a-storage.md):

* ``WA_DB_OWNER_URL``   migration owner; owns schema ``walloc``.
* ``WA_DATABASE_URL``   runtime loader; member of ``walloc_runtime`` (SELECT, INSERT).
* ``WA_TEST_PG_*``      separate, explicitly disposable test settings (tests only).
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool

from water_alloc.canonical import canonical_json

RUNTIME_URL_ENV = "WA_DATABASE_URL"
OWNER_URL_ENV = "WA_DB_OWNER_URL"


class DatabaseConfigError(Exception):
    """A database setting is missing or unsafe. The message never contains secrets."""


def url_from_env(name: str) -> URL:
    value = os.environ.get(name, "").strip()
    if not value:
        raise DatabaseConfigError(f"environment variable {name} is not set")
    try:
        url = make_url(value)
    except Exception as exc:
        raise DatabaseConfigError(f"environment variable {name} is not a database URL") from exc
    if url.get_backend_name() != "postgresql":
        raise DatabaseConfigError(f"{name} must point at PostgreSQL")
    return url.set(drivername="postgresql+psycopg")


def describe(url: URL) -> str:
    """host:port/database for messages; never the user's password."""
    return f"{url.host or 'localhost'}:{url.port or 5432}/{url.database}"


def make_engine(url: URL, application_name: str = "walloc") -> sa.Engine:
    """An engine without pooling: every unit of work gets a fresh connection, so a
    connection lost in one transaction is never reused by recovery."""
    return sa.create_engine(
        url,
        poolclass=NullPool,
        json_serializer=canonical_json,
        connect_args={"application_name": application_name, "client_encoding": "UTF8"},
    )
