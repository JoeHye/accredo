"""Migration 0004 and the invite flow on real PostgreSQL (non-superuser, NOBYPASSRLS app role, RLS forced).

Requires pgserver, like test_rls_pg.py; skipped if it is not installed.
"""
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pgserver = pytest.importorskip("pgserver", reason="pgserver not installed; PostgreSQL invite tests skipped")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.database import REPO_ROOT  # noqa: E402

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")
GOOD_PW = "correct horse battery"


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("invitepg")), cleanup_mode="stop")
    admin_url = make_url(srv.get_uri()).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text("DROP DATABASE IF EXISTS accredo_inv"))
        c.execute(sa.text("DROP ROLE IF EXISTS accredo_inv_app"))
        c.execute(sa.text("CREATE ROLE accredo_inv_app LOGIN NOSUPERUSER NOBYPASSRLS"))
        c.execute(sa.text("CREATE DATABASE accredo_inv OWNER accredo_inv_app"))
    admin.dispose()
    url = admin_url.set(username="accredo_inv_app", password=None, database="accredo_inv").render_as_string(
        hide_password=False)
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", url)
    mp.setenv("SECRET_KEY", "test-only-secret")
    cfg = Config(ALEMBIC_INI)
    command.upgrade(cfg, "head")
    # `alembic check` is not usable here: the PostgreSQL-only CHECKs of 0002/0003 are not on the models.
    engine = sa.create_engine(url)
    insp = sa.inspect(engine)
    assert {c["name"] for c in insp.get_columns("invite_tokens")} == {
        "id", "user_id", "token_hash", "created_at", "expires_at", "used_at"}
    assert [u["column_names"] for u in insp.get_unique_constraints("invite_tokens")] == [["token_hash"]]
    fk, = insp.get_foreign_keys("invite_tokens")
    assert fk["referred_table"] == "users" and fk["options"].get("ondelete") == "CASCADE"
    engine.dispose()
    from app import create_app
    application = create_app()
    application.config["TESTING"] = True
    yield application
    mp.undo()


def test_invite_flow_and_citation_check_on_postgres(app):
    from app import db
    from app.invites import create_invite
    from app.models import InviteToken, Users
    with app.app_context():
        user, url, _, created = create_invite("devon@school.edu", "https://x.test")
        uid = user.id
    token = url.rsplit("/", 1)[1]
    assert created
    c = app.test_client()
    assert c.get(f"/invite/{token}").status_code == 200
    r = c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW})
    assert r.status_code == 200 and r.get_json()["redirect"] == "/wizard"
    assert app.test_client().post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW}).status_code == 410
    check = c.post("/api/v1/compliance/citations/check", json={"text": "Per GEN-22-05 we distribute voter forms."})
    assert check.status_code == 200
    assert check.get_json()["rescinded"][0]["status"] == "RESCINDED / NON-BINDING"
    assert c.get("/api/applications").status_code == 200       # RLS-scoped listing works for the new tenant

    with app.app_context():
        # Deleting the user removes its invite rows (ON DELETE CASCADE): cleanup of a temporary account.
        db.session.delete(db.session.get(Users, uid))
        db.session.commit()
        assert InviteToken.query.count() == 0
