"""Alembic environment for the walloc schema (online mode only)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import context

from water_alloc.db.schema import SCHEMA, metadata
from water_alloc.db.settings import OWNER_URL_ENV, make_engine, url_from_env

config = context.config


def _include_name(name: str | None, type_: str, parent_names: Any) -> bool:
    if type_ == "schema":
        return name == SCHEMA
    return True


def run_migrations_online() -> None:
    url = config.attributes.get("url") or url_from_env(OWNER_URL_ENV)
    engine = make_engine(url, "walloc-migrate")
    try:
        with engine.connect() as connection:
            connection.execute(sa.text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
            connection.commit()
            context.configure(
                connection=connection,
                target_metadata=metadata,
                version_table_schema=SCHEMA,
                include_schemas=True,
                include_name=_include_name,
                transaction_per_migration=True,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("walloc migrations run online only")
run_migrations_online()
