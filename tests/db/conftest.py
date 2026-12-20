"""Fixtures for PostgreSQL integration tests (marker ``pg``).

Without the WA_TEST_PG_* settings these tests are skipped with a visible
reason; with WA_REQUIRE_PG=1 a missing setting is a failure, so an acceptance
run cannot pass without a database.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from water_alloc.db import migrate

from db.pgharness import PgCluster, PgDatabase, missing_settings


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "pg" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.pg)


@pytest.fixture(scope="session")
def pg() -> Iterator[PgCluster]:
    missing = missing_settings()
    if missing:
        message = f"PostgreSQL integration settings missing: {', '.join(missing)}"
        if os.environ.get("WA_REQUIRE_PG") == "1":
            pytest.fail(message + " (WA_REQUIRE_PG=1)", pytrace=False)
        pytest.skip(message + "; set them, or WA_REQUIRE_PG=1 to make this a failure")
    cluster = PgCluster.from_env()
    yield cluster
    cluster.dispose()


@pytest.fixture(scope="session")
def template_db(pg: PgCluster) -> Iterator[str]:
    """A migrated template; each test clones it into its own database."""
    name = pg.new_name("template")
    pg.create_database(name)
    try:
        migrate.upgrade(pg.url("owner", name))
        yield name
    finally:
        pg.drop_database(name)


def _keep() -> bool:
    return os.environ.get("WA_TEST_PG_KEEP") == "1"


@pytest.fixture
def db(pg: PgCluster, template_db: str) -> Iterator[PgDatabase]:
    name = pg.new_name("t")
    pg.create_database(name, template=template_db)
    database = PgDatabase(pg, name)
    try:
        yield database
    finally:
        database.dispose()
        if not _keep():
            pg.drop_database(name)


@pytest.fixture
def empty_db(pg: PgCluster) -> Iterator[PgDatabase]:
    """A new database with no schema, for migration tests."""
    name = pg.new_name("m")
    pg.create_database(name)
    database = PgDatabase(pg, name)
    try:
        yield database
    finally:
        database.dispose()
        if not _keep():
            pg.drop_database(name)
