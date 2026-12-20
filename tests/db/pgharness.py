"""Disposable PostgreSQL databases for integration tests.

Settings come only from the environment (never printed):

* ``WA_TEST_PG_ADMIN_URL``  role that may create, clone and drop ``wa_test_*`` databases
  and terminate their sessions (CREATEDB + pg_signal_backend; no superuser).
* ``WA_TEST_PG_OWNER_URL``  migration owner (runs Alembic on the template).
* ``WA_TEST_PG_APP_URL``    runtime role (SELECT, INSERT only).
* ``WA_REQUIRE_PG=1``       a missing setting fails the run instead of skipping.

Destructive operations refuse any database whose name does not start with
``wa_test_``, and the settings must not name the development database.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url

from water_alloc.db.settings import make_engine

PREFIX = "wa_test_"
ENV = {
    "admin": "WA_TEST_PG_ADMIN_URL",
    "owner": "WA_TEST_PG_OWNER_URL",
    "app": "WA_TEST_PG_APP_URL",
}


class HarnessRefusedError(Exception):
    pass


def _disposable(name: str) -> str:
    if not name.startswith(PREFIX) or not name.replace("_", "").isalnum():
        raise HarnessRefusedError(f"refusing to operate on non-disposable database {name!r}")
    return name


def missing_settings() -> list[str]:
    return [name for name in ENV.values() if not os.environ.get(name, "").strip()]


@dataclass
class PgCluster:
    admin: URL
    owner: URL
    app: URL
    _admin_engine: sa.Engine | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> PgCluster:
        urls = {
            role: make_url(os.environ[name]).set(drivername="postgresql+psycopg")
            for role, name in ENV.items()
        }
        for name in ("WA_DATABASE_URL", "WA_DB_OWNER_URL"):
            value = os.environ.get(name, "").strip()
            if value:
                dev = make_url(value)
                for test_url in urls.values():
                    if (dev.host, dev.port) == (test_url.host, test_url.port) and not (
                        dev.database or ""
                    ).startswith(PREFIX):
                        raise HarnessRefusedError(
                            f"{name} points at the same server as the test settings; "
                            "use a separate disposable server for tests"
                        )
        return cls(urls["admin"], urls["owner"], urls["app"])

    def admin_engine(self) -> sa.Engine:
        if self._admin_engine is None:
            self._admin_engine = make_engine(self.admin, "walloc-test-admin").execution_options(
                isolation_level="AUTOCOMMIT"
            )
        return self._admin_engine

    def url(self, role: str, database: str) -> URL:
        base = {"admin": self.admin, "owner": self.owner, "app": self.app}[role]
        return base.set(database=database)

    def server_version(self) -> str:
        with self.admin_engine().connect() as conn:
            return str(conn.execute(sa.text("SHOW server_version")).scalar_one())

    def new_name(self, label: str) -> str:
        return _disposable(f"{PREFIX}{label}_{uuid.uuid4().hex[:10]}")

    def create_database(self, name: str, template: str | None = None) -> None:
        _disposable(name)
        clause = f" TEMPLATE {_disposable(template)}" if template else ""
        with self.admin_engine().connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"{clause}'))
            conn.execute(sa.text(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC'))
            conn.execute(sa.text(f'GRANT CONNECT ON DATABASE "{name}" TO wa_owner, wa_app'))
            conn.execute(sa.text(f'GRANT CREATE ON DATABASE "{name}" TO wa_owner'))

    def drop_database(self, name: str) -> None:
        _disposable(name)
        with self.admin_engine().connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))

    def terminate(self, pid: int) -> bool:
        """Terminate one backend, only if it is connected to a disposable database."""
        with self.admin_engine().connect() as conn:
            datname = conn.execute(
                sa.text("SELECT datname FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}
            ).scalar_one_or_none()
            if datname is None:
                return False
            _disposable(datname)
            return bool(
                conn.execute(sa.text("SELECT pg_terminate_backend(:pid)"), {"pid": pid}).scalar()
            )

    def activity(self, sql: str, **params: object) -> object:
        """Scalar query over pg_stat_activity as the test administrator."""
        with self.admin_engine().connect() as conn:
            return conn.execute(sa.text(sql), params).scalar()

    def dispose(self) -> None:
        if self._admin_engine is not None:
            self._admin_engine.dispose()
            self._admin_engine = None


@dataclass
class PgDatabase:
    cluster: PgCluster
    name: str
    _engines: list[sa.Engine] = field(default_factory=list[sa.Engine], repr=False)

    def engine(self, role: str = "app", application_name: str = "walloc-test") -> sa.Engine:
        engine = make_engine(self.cluster.url(role, self.name), application_name)
        self._engines.append(engine)
        return engine

    def url(self, role: str) -> URL:
        return self.cluster.url(role, self.name)

    def scalar(self, sql: str, **params: object) -> object:
        with self.engine("owner").connect() as conn:
            return conn.execute(sa.text(sql), params).scalar()

    def counts(self) -> dict[str, int]:
        tables = (
            "import_attempt",
            "import_attempt_artifact",
            "audit_event",
            "import_batch",
            "import_artifact",
            "import_file",
            "import_rejected_input",
            "import_record",
            "import_issue",
            "crosswalk_proposal",
        )
        with self.engine("owner").connect() as conn:
            return {
                t: int(conn.execute(sa.text(f"SELECT count(*) FROM walloc.{t}")).scalar_one())
                for t in tables
            }

    def dispose(self) -> None:
        for engine in self._engines:
            engine.dispose()
        self._engines.clear()
