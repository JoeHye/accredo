"""Migration 0006 and the grounding profile on real PostgreSQL (non-superuser, NOBYPASSRLS table owner, as
in production): JSONB column, the object-only CHECK, the API round trip, and a clean downgrade. Requires
pgserver."""
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pgserver = pytest.importorskip("pgserver", reason="pgserver not installed; PostgreSQL grounding tests skipped")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.database import REPO_ROOT  # noqa: E402

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")
PW = "owner password long"


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("groundpg")), cleanup_mode="stop")
    admin_url = make_url(srv.get_uri()).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text("DROP DATABASE IF EXISTS accredo_ground"))
        c.execute(sa.text("DROP ROLE IF EXISTS accredo_ground_app"))
        c.execute(sa.text("CREATE ROLE accredo_ground_app LOGIN NOSUPERUSER NOBYPASSRLS"))
        c.execute(sa.text("CREATE DATABASE accredo_ground OWNER accredo_ground_app"))
    admin.dispose()
    url = admin_url.set(username="accredo_ground_app", password=None, database="accredo_ground").render_as_string(
        hide_password=False)
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", url)
    mp.setenv("SECRET_KEY", "test-only-secret")
    command.upgrade(Config(ALEMBIC_INI), "head")
    yield url
    mp.undo()


def test_column_is_jsonb_with_object_check(pg):
    e = sa.create_engine(pg)
    try:
        with e.begin() as c:
            assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == "0007_portfolio_rls"
            assert c.execute(sa.text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = 'portfolios' AND column_name = 'grounding_profile'")).scalar_one() == "jsonb"
            c.execute(sa.text("SELECT set_config('app.rls_system', 'on', true)"))   # portfolios has RLS since 0007
            uid = c.execute(sa.text("INSERT INTO users (email) VALUES ('pg@school.edu') RETURNING id")).scalar_one()
            c.execute(sa.text("INSERT INTO portfolios (owner_user_id, name, grounding_profile) "
                              "VALUES (:u, 'ok', '{\"programs\": []}'::jsonb)"), {"u": uid})
            c.execute(sa.text("INSERT INTO portfolios (owner_user_id, name) VALUES (:u, 'null ok')"), {"u": uid})
        with pytest.raises(sa.exc.IntegrityError, match="ck_portfolios_grounding_profile_object"):
            with e.begin() as c:
                c.execute(sa.text("SELECT set_config('app.rls_system', 'on', true)"))
                c.execute(sa.text("INSERT INTO portfolios (owner_user_id, name, grounding_profile) "
                                  "VALUES ((SELECT id FROM users LIMIT 1), 'bad', '[]'::jsonb)"))
    finally:
        e.dispose()


def test_api_round_trip_on_postgres(pg):
    from datetime import date
    from app import create_app, db, tenancy
    from app.models import Application, Portfolio, StandardPack, Users
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context(), tenancy.system_context(db.session):
        u = Users(email="owner@school.edu")
        u.set_password(PW)
        db.session.add(u)
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.flush()
        p = Portfolio(owner_user_id=u.id, name="P")
        db.session.add(p)
        db.session.flush()
        a = Application(portfolio_id=p.id, standard_pack_id="pk")
        db.session.add(a)
        db.session.commit()
        app_id = a.id
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": "owner@school.edu", "password": PW}).status_code == 200
    profile = {"institution_name": "PG Institute", "programs": [{"name": "Welding", "clock_hours": 720}],
               "campus_locations": [{"city": "Tulsa", "state": "OK"}], "accreditation_type": "Initial"}
    resp = c.put(f"/api/applications/{app_id}/grounding", json={"profile": profile})
    assert resp.status_code == 200, resp.get_json()
    got = c.get(f"/api/applications/{app_id}/grounding").get_json()["profile"]
    assert got["institution_name"] == "PG Institute" and got["programs"][0]["clock_hours"] == 720
    assert got["campus_locations"] == [{"city": "Tulsa", "state": "OK"}]


def test_downgrade_removes_column_and_upgrade_restores_it(pg):
    cfg = Config(ALEMBIC_INI)
    command.downgrade(cfg, "0005_cfr_scanner")
    e = sa.create_engine(pg)
    try:
        cols = {c["name"] for c in sa.inspect(e).get_columns("portfolios")}
        assert "grounding_profile" not in cols
    finally:
        e.dispose()
    command.upgrade(cfg, "head")
    e = sa.create_engine(pg)
    try:
        assert "grounding_profile" in {c["name"] for c in sa.inspect(e).get_columns("portfolios")}
    finally:
        e.dispose()
