"""Tenant context for RLS (app/tenancy.py). SQLite has no RLS, so the PostgreSQL statements are
checked against a recording connection; tests/test_rls_pg.py runs them for real when pgserver is
installed."""
import pytest
from flask import g
from flask_login import login_required
from sqlalchemy import event

from app import create_app, db, tenancy
from app.models import Users


class RecordingConnection:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True

    @app.route("/_test/tenant")
    @login_required
    def _tenant():
        return {"tenant": tenancy.current_tenant_id()}

    with app.app_context():
        u = Users(email="t@example.edu")
        u.set_password("password123")
        db.session.add(u)
        db.session.commit()
        app.config["_uid"] = u.id
    return app


def test_signed_in_request_records_its_user_as_tenant(app):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": "t@example.edu", "password": "password123"}).status_code == 200
    assert c.get("/_test/tenant").get_json() == {"tenant": app.config["_uid"]}


def test_anonymous_request_has_no_tenant(app):
    with app.test_request_context("/"):
        assert tenancy.current_tenant_id() is None


def test_after_begin_sets_transaction_local_tenant(app):
    conn = RecordingConnection()
    with app.test_request_context("/"):
        g.accredo_tenant_id = 42
        tenancy._apply(conn)
    [(sql, params)] = conn.calls
    assert sql == "SELECT set_config('app.current_tenant_id', :tenant_id, true)"   # is_local = true
    assert params == {"tenant_id": "42"}


def test_no_tenant_sets_nothing_so_rls_hides_rows(app):
    conn = RecordingConnection()
    with app.test_request_context("/"):
        tenancy._apply(conn)
    assert conn.calls == []


def test_system_context_sets_rls_system_and_restores(app):
    conn = RecordingConnection()
    with app.app_context():
        with tenancy.system_context(db.session):
            tenancy._apply(conn)
        tenancy._apply(conn)
    assert conn.calls == [("SELECT set_config('app.rls_system', 'on', true)", None)]


def test_sqlite_registers_no_hook(app):
    assert not event.contains(db.session, "after_begin", tenancy._after_begin)


def test_in_transaction_accepts_flask_sqlalchemy_scoped_session(app):
    """db.session is a scoped_session, which has no in_transaction(); calling it directly made every
    PostgreSQL login answer 500 (set_tenant runs on login; caught by tests/test_rls_pg.py)."""
    with app.app_context():
        assert not hasattr(db.session, "in_transaction")
        assert tenancy._in_transaction(db.session) is False
        db.session.get(Users, 1)  # begins a transaction
        assert tenancy._in_transaction(db.session) is True
        assert tenancy._in_transaction(db.session()) is True  # a plain Session works too
        db.session.rollback()
