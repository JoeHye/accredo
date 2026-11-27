"""Migration 0002 on real PostgreSQL: JSON-null normalization, JSONB CHECKs, RLS with FORCE, and the
app's per-transaction tenant setting end to end.

Requires pgserver (pip install pgserver==0.1.4), like test_backfill_table_columns_pg.py; the whole
file is skipped if it is not installed. The app role is a non-superuser without BYPASSRLS that
owns the tables, which is the case FORCE ROW LEVEL SECURITY exists for.
"""
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pgserver = pytest.importorskip("pgserver", reason="pgserver not installed; PostgreSQL RLS tests skipped")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.database import REPO_ROOT  # noqa: E402

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")
PW = "password123"


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("rlspg")), cleanup_mode="stop")
    admin_url = make_url(srv.get_uri()).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text("DROP DATABASE IF EXISTS accredo_rls"))
        c.execute(sa.text("DROP ROLE IF EXISTS accredo_app"))
        c.execute(sa.text("CREATE ROLE accredo_app LOGIN NOSUPERUSER NOBYPASSRLS"))
        c.execute(sa.text("CREATE DATABASE accredo_rls OWNER accredo_app"))
    admin.dispose()
    url = admin_url.set(username="accredo_app", password=None, database="accredo_rls")
    return url.render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def migrated(pg):
    """Upgrade to the baseline, seed two tenants plus legacy JSON values, then upgrade to head."""
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", pg)
    cfg = Config(ALEMBIC_INI)
    command.upgrade(cfg, "0001_baseline")
    from werkzeug.security import generate_password_hash
    engine = sa.create_engine(pg)
    with engine.begin() as c:
        for uid, email in ((1, "owner-a@example.edu"), (2, "owner-b@example.edu"), (3, "member@example.edu")):
            c.execute(sa.text("INSERT INTO users (id, email, password_hash) VALUES (:i, :e, :p)"),
                      {"i": uid, "e": email, "p": generate_password_hash(PW)})
        c.execute(sa.text("INSERT INTO standard_packs (id, accrediting_body, application_type, version_effective_date) "
                          "VALUES ('pk', 'ACCSC', 'initial', '2026-01-01')"))
        crit = ("INSERT INTO criteria (id, standard_pack_id, section_code, section_name, item_number, question_text, "
                "answer_type, required, sort_order, table_columns) VALUES (:id, 'pk', 'I', 'S', :id, 'Q', :t, true, 0, "
                "CAST(:cols AS jsonb))")  # ":cols::jsonb" would hide the bind from sa.text()
        c.execute(sa.text(crit), {"id": "tbl", "t": "table_rows", "cols": '[{"key": "year"}]'})
        c.execute(sa.text(crit), {"id": "legacy-null", "t": "narrative", "cols": "null"})
        c.execute(sa.text(crit), {"id": "legacy-empty", "t": "table_rows", "cols": '""'})
        for pid, owner in ((10, 1), (20, 2)):
            c.execute(sa.text("INSERT INTO portfolios (id, owner_user_id, name) VALUES (:p, :o, 'P')"),
                      {"p": pid, "o": owner})
            # created_at is filled by the ORM's Python-side default, which raw SQL doesn't run.
            c.execute(sa.text("INSERT INTO applications (id, portfolio_id, standard_pack_id, status, enforce_assignments, "
                              "created_at) VALUES (:a, :p, 'pk', 'draft', false, now())"), {"a": pid * 10, "p": pid})
            c.execute(sa.text("INSERT INTO responses (id, application_id, criterion_id, not_applicable) "
                              "VALUES (:r, :a, 'tbl', false)"), {"r": pid * 100, "a": pid * 10})
            c.execute(sa.text("INSERT INTO table_row_data (response_id, row_index, row_data) VALUES (:r, 0, :d)"),
                      {"r": pid * 100, "d": '{"year": "2025"}'})
        c.execute(sa.text("INSERT INTO application_members (application_id, user_id, role) VALUES (100, 3, 'editor')"))
    engine.dispose()
    command.upgrade(cfg, "head")
    yield pg
    mp.undo()


def _as(conn, tenant=None, system=False):
    if system:
        conn.execute(sa.text("SELECT set_config('app.rls_system', 'on', true)"))
    if tenant is not None:
        conn.execute(sa.text("SELECT set_config('app.current_tenant_id', :t, true)"), {"t": str(tenant)})


def _ids(conn, sql):
    return sorted(conn.execute(sa.text(sql)).scalars().all())


def test_legacy_json_null_and_empty_string_became_sql_null(migrated):
    engine = sa.create_engine(migrated)
    with engine.connect() as c:
        rows = dict(c.execute(sa.text("SELECT id, COALESCE(jsonb_typeof(table_columns), 'SQL NULL') FROM criteria")).all())
    engine.dispose()
    assert rows == {"tbl": "array", "legacy-null": "SQL NULL", "legacy-empty": "SQL NULL"}


def test_no_tenant_sees_nothing_and_session_reset_value_does_not_error(migrated):
    engine = sa.create_engine(migrated)
    with engine.connect() as c:
        assert _ids(c, "SELECT id FROM applications") == []
        assert _ids(c, "SELECT id FROM table_row_data") == []
        c.rollback()
        _as(c, tenant=1)
        c.rollback()                      # SET LOCAL ended: the setting is now '' in this session
        assert _ids(c, "SELECT id FROM applications") == []
    engine.dispose()


def test_tenants_see_only_their_own_or_shared_applications(migrated):
    engine = sa.create_engine(migrated)
    with engine.connect() as c:
        with c.begin():
            _as(c, tenant=1)
            assert _ids(c, "SELECT id FROM applications") == [100]
            assert _ids(c, "SELECT application_id FROM responses") == [100]
            assert len(_ids(c, "SELECT id FROM table_row_data")) == 1
        with c.begin():
            _as(c, tenant=2)
            assert _ids(c, "SELECT id FROM applications") == [200]
        with c.begin():
            _as(c, tenant=3)              # invited member of application 100
            assert _ids(c, "SELECT id FROM applications") == [100]
        with c.begin():
            _as(c, system=True)
            assert _ids(c, "SELECT id FROM applications") == [100, 200]
    engine.dispose()


def test_writes_into_another_tenant_are_rejected(migrated):
    engine = sa.create_engine(migrated)
    with engine.connect() as c:
        _as(c, tenant=1)
        with pytest.raises(sa.exc.ProgrammingError, match="row-level security"):
            c.execute(sa.text("INSERT INTO status_histories (application_id, new_status) VALUES (200, 'x')"))
        c.rollback()
        _as(c, tenant=1)
        assert c.execute(sa.text("UPDATE applications SET status = 'hijacked' WHERE id = 200")).rowcount == 0
        c.rollback()
    engine.dispose()


@pytest.mark.parametrize("sql", [
    "UPDATE criteria SET table_columns = '{\"key\": \"year\"}'::jsonb WHERE id = 'tbl'",
    "UPDATE criteria SET table_columns = 'null'::jsonb WHERE id = 'tbl'",
    "UPDATE table_row_data SET row_data = '[\"2025\"]'::jsonb",
])
def test_jsonb_checks_reject_wrong_shapes(migrated, sql):
    engine = sa.create_engine(migrated)
    with engine.connect() as c:
        _as(c, system=True)
        with pytest.raises(sa.exc.IntegrityError, match="ck_"):
            c.execute(sa.text(sql))
        c.rollback()
    engine.dispose()


def test_app_sets_tenant_per_request(migrated, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", migrated)
    monkeypatch.setenv("SECRET_KEY", "test-only")
    for var in ("GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    from app import create_app, db, tenancy
    app = create_app()                    # schema check passes: database is at head
    try:
        client = app.test_client()
        assert client.post("/api/auth/login", json={"email": "member@example.edu", "password": PW}).status_code == 200
        resp = client.get("/api/applications")
        assert resp.status_code == 200, resp.get_json()
        assert [a["id"] for a in resp.get_json()] == [100]
    finally:
        # init_tenancy listens on the process-wide db.session; don't leave it for later SQLite tests.
        if sa.event.contains(db.session, "after_begin", tenancy._after_begin):
            sa.event.remove(db.session, "after_begin", tenancy._after_begin)


def test_app_refuses_unmigrated_postgres(pg, monkeypatch, tmp_path):
    from app import create_app
    from app.schema_check import SchemaNotMigratedError
    engine = sa.create_engine(pg)
    with engine.begin() as c:
        c.execute(sa.text("CREATE SCHEMA IF NOT EXISTS empty_schema"))
    engine.dispose()
    url = make_url(pg).update_query_dict({"options": "-csearch_path=empty_schema"})
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    monkeypatch.setenv("SECRET_KEY", "test-only")
    with pytest.raises(SchemaNotMigratedError):
        create_app()
