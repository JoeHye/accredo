"""Per-transaction tenant context for PostgreSQL row-level security (migration 0002).

The tenant key is the signed-in user's users.id: access is anchored at portfolios.owner_user_id
and application_members. Each database transaction that begins inside a request with a known
user gets `set_config('app.current_tenant_id', <id>, true)`. The setting is transaction-local
(is_local = true), so a pooled connection never carries one request's tenant into another.

With FORCE ROW LEVEL SECURITY and no setting, the protected tables return no rows and reject
writes. That is deliberate (fail closed): anonymous requests and the Pub/Sub ingest route see no
tenant data. Cross-tenant batch jobs use system_context().

On SQLite (local runs, tests) nothing is registered: there is no RLS there.
"""
import logging
from contextlib import contextmanager

from flask import g, has_app_context
from sqlalchemy import event, text

logger = logging.getLogger(__name__)

TENANT_SETTING = "app.current_tenant_id"
SYSTEM_SETTING = "app.rls_system"
_SET_TENANT_SQL = text(f"SELECT set_config('{TENANT_SETTING}', :tenant_id, true)")
_SET_SYSTEM_SQL = text(f"SELECT set_config('{SYSTEM_SETTING}', 'on', true)")

_G_TENANT = "accredo_tenant_id"
_G_SYSTEM = "accredo_rls_system"


def current_tenant_id():
    if not has_app_context():
        return None
    return g.get(_G_TENANT)


def _apply(connection):
    if not has_app_context():
        return
    if g.get(_G_SYSTEM):
        connection.execute(_SET_SYSTEM_SQL)
        return
    tenant_id = g.get(_G_TENANT)
    if tenant_id is not None:
        connection.execute(_SET_TENANT_SQL, {"tenant_id": str(int(tenant_id))})


def _after_begin(session, transaction, connection):
    # The hook sits on the process-wide db.session; a transaction on another database (a second
    # app, or tests that mix SQLite and PostgreSQL in one run) must not get set_config().
    if connection.dialect.name != "postgresql":
        return
    _apply(connection)


def _in_transaction(session):
    """Session.in_transaction() for a plain Session or Flask-SQLAlchemy's scoped_session (db.session),
    which doesn't proxy in_transaction(): calling it there raises AttributeError."""
    target = session() if hasattr(session, "registry") else session
    return target.in_transaction()


def set_tenant(session, user_id):
    """Record the request's tenant and apply it to the transaction that is already open.

    Called when Flask-Login loads or logs in the user. The user lookup itself has usually just
    begun a transaction (users is not RLS-protected), so after_begin already ran without a
    tenant; set it on that transaction too.
    """
    setattr(g, _G_TENANT, int(user_id))
    if session.get_bind().dialect.name != "postgresql":
        return
    if _in_transaction(session):
        _apply(session.connection())


@contextmanager
def system_context(session):
    """Cross-tenant access for batch jobs (scripts/send_digest.py). Logged on entry.

    Every transaction begun inside the block sets app.rls_system = 'on'; the transaction open
    on entry (if any) gets it too.
    """
    logger.info("Entering RLS system context (cross-tenant read) for a batch job.")
    previous = g.get(_G_SYSTEM)
    setattr(g, _G_SYSTEM, True)
    try:
        if session.get_bind().dialect.name == "postgresql" and _in_transaction(session):
            _apply(session.connection())
        yield
    finally:
        setattr(g, _G_SYSTEM, previous)


def init_tenancy(app, db):
    """Register the per-transaction hook on PostgreSQL; no-op elsewhere."""
    with app.app_context():
        dialect = db.engine.dialect.name
    if dialect != "postgresql":
        logger.info("Tenant RLS context not registered (%s database has no row-level security).", dialect)
        return
    if not event.contains(db.session, "after_begin", _after_begin):
        event.listen(db.session, "after_begin", _after_begin)
    logger.info("Tenant RLS context registered: %s is set per transaction from the signed-in user.",
                TENANT_SETTING)
