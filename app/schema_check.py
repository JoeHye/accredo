"""Startup check that a PostgreSQL database is at the Alembic head.

On PostgreSQL the schema (including the RLS policies and CHECK constraints) is owned by
migrations, so the app refuses to serve a database that has not been migrated. Run
`alembic upgrade head` before the rollout.
"""
import os

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from app.database import REPO_ROOT

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")


class SchemaNotMigratedError(RuntimeError):
    pass


def expected_heads():
    return set(ScriptDirectory.from_config(Config(ALEMBIC_INI)).get_heads())


def current_heads(engine):
    with engine.connect() as conn:
        return set(MigrationContext.configure(conn).get_current_heads())


def assert_schema_at_head(engine):
    expected = expected_heads()
    current = current_heads(engine)
    if current != expected:
        raise SchemaNotMigratedError(
            f"Database schema revision is {sorted(current) or 'none (never migrated)'}, expected "
            f"{sorted(expected)}. Run `alembic upgrade head` with this DATABASE_URL before starting the app.")
    return current
