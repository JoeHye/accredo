"""PostgreSQL only: JSONB shape CHECKs on the dynamic-table columns, and tenant row-level security.

JSONB CHECKs (SQL NULL passes a CHECK, so nullable columns stay optional):
  criteria.table_columns   jsonb_typeof = 'array'   (column definitions: [{"key", "label", ...}])
  table_row_data.row_data  jsonb_typeof = 'object'  (one row: {"<column key>": value}; the app
                                                     writes and reads dicts, so 'array' would
                                                     reject every row it saves)
  Before the CHECKs, criteria.table_columns stored as JSON null or "" (both mean "no columns" to
  the app and to scripts/backfill_table_columns.py) becomes SQL NULL. Any other non-array value
  stops the migration with a count; nothing else is rewritten.

Row-level security, ENABLE + FORCE (FORCE because the app's database user owns the tables):
  Tenant key: there is no tenant column. Access is anchored at portfolios.owner_user_id, plus
  application_members for invited users, so app.current_tenant_id holds the signed-in user's
  users.id (set per transaction by app/tenancy.py). Unset or empty means no rows.
  applications           owner of its portfolio, or an application member
  responses, subsection_assignments, status_histories
                         the parent application is visible (its own policy decides)
  table_row_data, evidence_documents
                         the parent response is visible
  app.rls_system = 'on' (app.tenancy.system_context(), for cross-tenant batch jobs) sees all rows.
  users, portfolios and application_members are the access-control data the policies read, so
  they are not protected (protecting them would make the policies recursive); standard_packs and
  criteria are shared reference data.

On SQLite this revision does nothing.

Revision ID: 0002_jsonb_checks_rls
Revises: 0001_baseline
Create Date: 2026-11-26
"""
import logging

from alembic import op
import sqlalchemy as sa

revision = "0002_jsonb_checks_rls"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

JSON_CHECKS = (
    ("criteria", "table_columns", "array", "ck_criteria_table_columns_array"),
    ("table_row_data", "row_data", "object", "ck_table_row_data_row_data_object"),
)

# (table, USING / WITH CHECK expression)
RLS_POLICIES = (
    ("applications", "accredo_application_acl(id, portfolio_id)"),
    ("responses", "accredo_application_visible(application_id)"),
    ("subsection_assignments", "accredo_application_visible(application_id)"),
    ("status_histories", "accredo_application_visible(application_id)"),
    ("table_row_data", "accredo_response_visible(response_id)"),
    ("evidence_documents", "accredo_response_visible(response_id)"),
)
POLICY_NAME = "tenant_isolation"

FUNCTIONS_SQL = """
CREATE FUNCTION accredo_current_tenant_id() RETURNS integer
    LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::integer $$;

CREATE FUNCTION accredo_rls_system() RETURNS boolean
    LANGUAGE sql STABLE
    AS $$ SELECT COALESCE(current_setting('app.rls_system', true), '') = 'on' $$;

CREATE FUNCTION accredo_application_acl(app_id integer, app_portfolio_id integer) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
    SELECT accredo_rls_system()
        OR EXISTS (SELECT 1 FROM portfolios p
                   WHERE p.id = app_portfolio_id AND p.owner_user_id = accredo_current_tenant_id())
        OR EXISTS (SELECT 1 FROM application_members m
                   WHERE m.application_id = app_id AND m.user_id = accredo_current_tenant_id())
    $$;

CREATE FUNCTION accredo_application_visible(app_id integer) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$ SELECT EXISTS (SELECT 1 FROM applications a WHERE a.id = app_id) $$;

CREATE FUNCTION accredo_response_visible(resp_id integer) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$ SELECT EXISTS (SELECT 1 FROM responses r WHERE r.id = resp_id) $$;
"""
FUNCTION_SIGNATURES = (
    "accredo_response_visible(integer)",
    "accredo_application_visible(integer)",
    "accredo_application_acl(integer, integer)",
    "accredo_rls_system()",
    "accredo_current_tenant_id()",
)


def _postgres():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        log.info("0002_jsonb_checks_rls: %s database; PostgreSQL-only DDL skipped.", bind.dialect.name)
        return None
    return bind


def upgrade():
    bind = _postgres()
    if bind is None:
        return

    normalized = bind.execute(sa.text(
        "UPDATE criteria SET table_columns = NULL "
        "WHERE jsonb_typeof(table_columns) = 'null' OR table_columns = '\"\"'::jsonb")).rowcount
    log.info("0002_jsonb_checks_rls: %d criteria.table_columns values (JSON null or \"\") set to SQL NULL.",
             normalized)

    for table, column, json_type, name in JSON_CHECKS:
        bad = bind.execute(sa.text(
            f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL "
            f"AND jsonb_typeof({column}) <> '{json_type}'")).scalar_one()
        if bad:
            raise RuntimeError(
                f"0002_jsonb_checks_rls: {bad} row(s) in {table}.{column} are not a JSON {json_type}; "
                f"fix them, then re-run. Inspect with: SELECT id, jsonb_typeof({column}) FROM {table} "
                f"WHERE jsonb_typeof({column}) <> '{json_type}';")
        op.create_check_constraint(name, table, f"jsonb_typeof({column}) = '{json_type}'")

    bind.execute(sa.text(FUNCTIONS_SQL))
    for table, expr in RLS_POLICIES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {POLICY_NAME} ON {table} FOR ALL USING ({expr}) WITH CHECK ({expr})")


def downgrade():
    bind = _postgres()
    if bind is None:
        return
    for table, _expr in reversed(RLS_POLICIES):
        op.execute(f"DROP POLICY {POLICY_NAME} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    for signature in FUNCTION_SIGNATURES:
        op.execute(f"DROP FUNCTION {signature}")
    for table, _column, _json_type, name in reversed(JSON_CHECKS):
        op.drop_constraint(name, table, type_="check")
    # The JSON null / "" -> SQL NULL normalization is not reversed: the app reads both the same way.
