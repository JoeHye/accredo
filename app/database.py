"""Database URL resolution shared by the app factory and the Alembic environment.

Both must point at the same database, so neither carries its own copy of the fallback rule.
"""
import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LOCAL_SQLITE_PATH = os.path.join(REPO_ROOT, "instance", "accredo_local.db")


def resolve_database_url():
    """Return (url, is_fallback). DATABASE_URL wins; unset means the local SQLite dev database."""
    url = os.environ.get("DATABASE_URL")
    if url:
        return url, False
    os.makedirs(os.path.dirname(LOCAL_SQLITE_PATH), exist_ok=True)
    return f"sqlite:///{LOCAL_SQLITE_PATH}", True


def is_sqlite(url):
    return url.startswith("sqlite")
