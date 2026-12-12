"""Migration 0005 on real PostgreSQL: registry seeded by the migration, JSONB CHECKs, and FORCE row-level
security on citation_scan_logs (non-superuser NOBYPASSRLS role that owns the tables). Requires pgserver."""
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pgserver = pytest.importorskip("pgserver", reason="pgserver not installed; PostgreSQL scanner tests skipped")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.database import REPO_ROOT  # noqa: E402

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")
PW = "tenant password long"


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("scanpg")), cleanup_mode="stop")
    admin_url = make_url(srv.get_uri()).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text("DROP DATABASE IF EXISTS accredo_scan"))
        c.execute(sa.text("DROP ROLE IF EXISTS accredo_scan_app"))
        c.execute(sa.text("CREATE ROLE accredo_scan_app LOGIN NOSUPERUSER NOBYPASSRLS"))
        c.execute(sa.text("CREATE DATABASE accredo_scan OWNER accredo_scan_app"))
    admin.dispose()
    url = admin_url.set(username="accredo_scan_app", password=None, database="accredo_scan").render_as_string(
        hide_password=False)
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", url)
    mp.setenv("SECRET_KEY", "test-only-secret")
    command.upgrade(Config(ALEMBIC_INI), "head")
    yield url
    mp.undo()


@pytest.fixture(scope="module")
def app(pg):
    from app import create_app, db
    from app.models import Users
    a = create_app()
    a.config["TESTING"] = True
    a.config["CITATION_RETRIEVER"] = None
    with a.app_context():
        for email in ("a@school.edu", "b@school.edu"):
            u = Users(email=email)
            u.set_password(PW)
            db.session.add(u)
        db.session.commit()
    return a


def login(app, email):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": email, "password": PW}).status_code == 200
    return c


def test_migration_seeds_the_registry_and_adds_checks(pg):
    engine = sa.create_engine(pg)
    with engine.connect() as c:
        assert c.execute(sa.text("SELECT notice_document_number, citation, stated_count FROM "
                                 "rescinded_guidance_registries")).one() == ("2026-24677", "91 FR 79690", 118)
        assert c.execute(sa.text("SELECT count(*) FROM rescinded_guidance_entries")).scalar_one() == 118
        checks = set(c.execute(sa.text(
            "SELECT conname FROM pg_constraint WHERE contype = 'c' AND conrelid IN "
            "('citation_scan_logs'::regclass, 'cfr_chunks'::regclass, 'rescinded_guidance_entries'::regclass)")).scalars())
        assert {"ck_citation_scan_logs_flagged_guidance_ids_array", "ck_cfr_chunks_embedding_array",
                "ck_rescinded_guidance_entries_identifiers_array"} <= checks
        assert c.execute(sa.text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                                 "WHERE relname = 'citation_scan_logs'")).one() == (True, True)
        assert not c.execute(sa.text("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")).scalar_one()
    engine.dispose()


def test_scan_log_rows_are_tenant_isolated_by_rls(app, pg):
    a, b = login(app, "a@school.edu"), login(app, "b@school.edu")
    assert a.post("/api/v1/compliance/scan-citations", json={"text": "Per GEN-22-05."}).status_code == 200
    assert b.post("/api/v1/compliance/scan-citations", json={"text": "Per OCR-00046."}).status_code == 200
    assert [i["flagged_guidance_ids"] for i in a.get("/api/v1/compliance/scan-citations/logs").get_json()["items"]] \
        == [["GEN-22-05"]]
    assert [i["flagged_guidance_ids"] for i in b.get("/api/v1/compliance/scan-citations/logs").get_json()["items"]] \
        == [["OCR-00046"]]

    engine = sa.create_engine(pg)
    with engine.connect() as c:
        ids = dict(c.execute(sa.text("SELECT email, id FROM users")).all())
        # No tenant set: the policy shows nothing, even with no WHERE clause.
        assert c.execute(sa.text("SELECT count(*) FROM citation_scan_logs")).scalar_one() == 0
        c.rollback()  # end the autobegun transaction before the explicit ones below
        with c.begin():
            c.execute(sa.text("SELECT set_config('app.current_tenant_id', :t, true)"), {"t": str(ids["a@school.edu"])})
            rows = c.execute(sa.text("SELECT tenant_id, flagged_guidance_ids FROM citation_scan_logs")).all()
            assert rows == [(ids["a@school.edu"], ["GEN-22-05"])]
        with pytest.raises(sa.exc.ProgrammingError, match="row-level security"):
            with c.begin():
                c.execute(sa.text("SELECT set_config('app.current_tenant_id', :t, true)"),
                          {"t": str(ids["a@school.edu"])})
                c.execute(sa.text(
                    "INSERT INTO citation_scan_logs (tenant_id, source, registry_notice, characters_scanned, "
                    "pii_masked, flagged_count, flagged_guidance_ids, surviving_cfr_refs, semantic_status, created_at) "
                    "VALUES (:b, 'text', '2026-24677', 1, 0, 0, '[]', '[]', 'not_needed', now())"),
                    {"b": ids["b@school.edu"]})
        with c.begin():
            c.execute(sa.text("SELECT set_config('app.rls_system', 'on', true)"))
            assert c.execute(sa.text("SELECT count(*) FROM citation_scan_logs")).scalar_one() == 2
    engine.dispose()
