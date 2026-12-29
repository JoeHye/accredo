"""GET / is the public landing page, and POST /api/auth/register needs ACCREDO_INVITE_CODE (fails closed)."""
import logging
import re

import pytest

from app import create_app, db
from app.models import Users

CODE = "test-only-invite-code"
EMAIL = "new.user@example.edu"
PW = "password123"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE", "ACCREDO_INVITE_CODE"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True
    return app


def _register(app, **body):
    return app.test_client().post("/api/auth/register", json={"email": EMAIL, "password": PW, **body})


def _user_count(app):
    with app.app_context():
        return db.session.query(Users).count()


def test_root_is_the_landing_page_when_signed_out(app):
    resp = app.test_client().get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert re.search(r'<a [^>]*href="/login"[^>]*>Sign In</a>', html)
    for text in ("@accredo", "Grounded Citations", "Multi-Tenant Isolation", "Built for Consultants",
                 "Accredo by Black Cloud Group &middot; Washington, D.C."):
        assert text in html


def test_landing_page_loads_nothing_else(app):
    html = app.test_client().get("/").get_data(as_text=True)
    assert not re.search(r"<script|<img|<link|<iframe|src=|@import|url\(|https?://", html, re.I)


def test_root_sends_a_signed_in_user_to_the_wizard(app, monkeypatch):
    monkeypatch.setenv("ACCREDO_INVITE_CODE", CODE)
    assert _register(app, invite_code=CODE).status_code == 201
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": EMAIL, "password": PW}).status_code == 200
    resp = c.get("/")
    assert (resp.status_code, resp.headers["Location"]) == (302, "/wizard")
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/").status_code == 200


@pytest.mark.parametrize("value", [None, "", "   "])
@pytest.mark.parametrize("body", [{}, {"invite_code": ""}, {"invite_code": "   "}, {"invite_code": CODE}])
def test_register_is_disabled_without_a_configured_code(app, monkeypatch, value, body):
    if value is not None:
        monkeypatch.setenv("ACCREDO_INVITE_CODE", value)
    resp = _register(app, **body)
    assert (resp.status_code, resp.get_json()) == (403, {"error": "registration_disabled"})
    assert _user_count(app) == 0


@pytest.mark.parametrize("body", [
    {}, {"invite_code": None}, {"invite_code": ""}, {"invite_code": "wrong"}, {"invite_code": CODE.upper()},
    {"invite_code": CODE[:-1]}, {"invite_code": "c\u00f3digo"}, {"invite_code": 12345}, {"invite_code": [CODE]},
])
def test_register_refuses_a_missing_or_wrong_code(app, monkeypatch, body):
    monkeypatch.setenv("ACCREDO_INVITE_CODE", CODE)
    resp = _register(app, **body)
    assert (resp.status_code, resp.get_json()) == (403, {"error": "invalid_invite_code"})
    assert _user_count(app) == 0


@pytest.mark.parametrize("kwargs", [
    {}, {"data": "not json", "content_type": "application/json"}, {"json": [CODE]}, {"data": {"invite_code": CODE}},
])
def test_register_refuses_a_body_that_is_not_a_json_object(app, monkeypatch, kwargs):
    monkeypatch.setenv("ACCREDO_INVITE_CODE", CODE)
    resp = app.test_client().post("/api/auth/register", **kwargs)
    assert (resp.status_code, resp.get_json()) == (403, {"error": "invalid_invite_code"})


# A trailing newline is common when the value comes from a secret file.
@pytest.mark.parametrize("configured", [CODE, CODE + "\n"])
def test_register_proceeds_with_the_right_code(app, monkeypatch, configured):
    monkeypatch.setenv("ACCREDO_INVITE_CODE", configured)
    assert _register(app, invite_code=CODE).status_code == 201
    login = app.test_client().post("/api/auth/login", json={"email": EMAIL, "password": PW})
    assert login.status_code == 200
    # The route's own checks still apply once the code is accepted.
    assert _register(app, invite_code=CODE).status_code == 409
    assert _register(app, invite_code=CODE, password="short").status_code == 400
    assert _user_count(app) == 1


def test_a_wrong_code_does_not_reveal_whether_an_email_exists(app, monkeypatch):
    monkeypatch.setenv("ACCREDO_INVITE_CODE", CODE)
    assert _register(app, invite_code=CODE).status_code == 201
    known = _register(app, invite_code="wrong")
    unknown = _register(app, invite_code="wrong", email="someone.else@example.edu")
    assert (known.status_code, known.get_json()) == (unknown.status_code, unknown.get_json())


def test_codes_are_never_logged(app, monkeypatch, caplog):
    monkeypatch.setenv("ACCREDO_INVITE_CODE", CODE)
    with caplog.at_level(logging.DEBUG):
        _register(app, invite_code="a-wrong-guess")
        _register(app, invite_code=CODE)
    assert "Registration refused: invalid_invite_code" in caplog.text
    assert CODE not in caplog.text and "a-wrong-guess" not in caplog.text
