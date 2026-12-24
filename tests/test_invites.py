"""Invite / password-setup flow: app/invites.py, GET /invite[/<token>], POST /api/auth/accept-invite,
scripts/create_invite.py. SQLite; no network."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app import create_app, db
from app.invites import INVITE_TTL, InviteError, accept_invite, create_invite, find_invite
from app.models import InviteToken, Users

BASE = "https://accredo.example.test"
GOOD_PW = "correct horse battery"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE", "ACCREDO_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    application = create_app()
    application.config["TESTING"] = True
    return application


def issue(app, email="Devon@School.EDU", **kw):
    with app.app_context():
        user, url, expires_at, created = create_invite(email, BASE, **kw)
        return user.id, url, url.rsplit("/", 1)[1], expires_at, created


def test_create_invite_makes_passwordless_user_and_stores_only_the_hash(app):
    uid, url, token, expires_at, created = issue(app)
    assert created and url == f"{BASE}/invite/{token}" and len(token) >= 40
    with app.app_context():
        user = db.session.get(Users, uid)
        assert user.email == "devon@school.edu" and user.password_hash is None
        rows = InviteToken.query.all()
        assert len(rows) == 1 and rows[0].token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in {rows[0].token_hash}
        stored = rows[0].expires_at.replace(tzinfo=timezone.utc)
        assert abs((stored - datetime.now(timezone.utc)) - INVITE_TTL) < timedelta(minutes=1)


def test_reissue_deletes_the_unused_link(app):
    _, _, first, _, _ = issue(app)
    uid, _, second, _, created = issue(app)
    assert not created
    with app.app_context():
        assert InviteToken.query.filter_by(user_id=uid).count() == 1
        with pytest.raises(InviteError) as e:
            find_invite(first)
        assert e.value.code == "invalid_token"
        assert find_invite(second).user_id == uid


def test_existing_user_with_password_needs_reset(app):
    with app.app_context():
        u = Users(email="priya@school.edu")
        u.set_password("old password value")
        db.session.add(u)
        db.session.commit()
    with pytest.raises(InviteError) as e:
        issue(app, "priya@school.edu")
    assert e.value.code == "has_password"
    _, _, token, _, created = issue(app, "priya@school.edu", reset=True)
    assert not created
    c = app.test_client()
    assert c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW}).status_code == 200
    assert c.post("/api/auth/login", json={"email": "priya@school.edu", "password": "old password value"}).status_code == 401


@pytest.mark.parametrize("email", ["", "no-at-sign", "a@b", "two@@x.edu"])
def test_bad_email_refused(app, email):
    with pytest.raises(InviteError) as e:
        issue(app, email)
    assert e.value.code == "bad_email"


def test_full_flow_sets_password_logs_in_and_redirects_to_wizard(app):
    uid, _, token, _, _ = issue(app)
    c = app.test_client()
    page = c.get(f"/invite/{token}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "devon@school.edu" in html and "Set password and continue" in html
    assert page.headers["Cache-Control"] == "no-store" and page.headers["Referrer-Policy"] == "no-referrer"

    r = c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW, "password_confirm": GOOD_PW})
    assert r.status_code == 200 and r.get_json()["redirect"] == "/wizard"
    assert c.get("/api/auth/me").get_json() == {"id": uid, "email": "devon@school.edu"}
    assert c.get("/wizard").status_code == 200

    fresh = app.test_client()
    assert fresh.post("/api/auth/login", json={"email": "devon@school.edu", "password": GOOD_PW}).status_code == 200


def test_link_is_single_use(app):
    _, _, token, _, _ = issue(app)
    c = app.test_client()
    assert c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW}).status_code == 200
    again = app.test_client().post("/api/auth/accept-invite", json={"token": token, "password": "another long password"})
    assert again.status_code == 410 and again.get_json()["code"] == "used"
    assert app.test_client().get(f"/invite/{token}").status_code == 410
    assert app.test_client().post("/api/auth/login", json={"email": "devon@school.edu", "password": GOOD_PW}).status_code == 200


def test_expired_link_refused(app):
    with app.app_context():
        _, url, _, _ = create_invite("lucas@school.edu", BASE, now=datetime.now(timezone.utc) - INVITE_TTL - timedelta(seconds=1))[0:4]
    token = url.rsplit("/", 1)[1]
    c = app.test_client()
    assert c.get(f"/invite/{token}").status_code == 410
    r = c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW})
    assert r.status_code == 410 and r.get_json()["code"] == "expired"
    with app.app_context():
        assert Users.query.filter_by(email="lucas@school.edu").one().password_hash is None


def test_concurrent_consumption_only_one_wins(app):
    _, _, token, _, _ = issue(app)
    with app.app_context():
        invite = find_invite(token)
        # Someone else consumes it between our lookup and our UPDATE.
        db.session.execute(db.update(InviteToken).where(InviteToken.id == invite.id)
                           .values(used_at=datetime.now(timezone.utc)))
        db.session.commit()
        db.session.expire_all()
    with app.app_context():
        with pytest.raises(InviteError) as e:
            accept_invite(token, GOOD_PW)
        assert e.value.code == "used"


@pytest.mark.parametrize("token,status", [("short", 404), ("x" * 43, 404), ("../../etc/passwd", 404)])
def test_unknown_or_malformed_tokens(app, token, status):
    c = app.test_client()
    assert c.get(f"/invite/{token}").status_code in (status, 404)
    r = c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW})
    assert r.status_code == 404 and r.get_json()["code"] == "invalid_token"


@pytest.mark.parametrize("body,code", [
    ({"password": "short"}, "weak_password"),
    ({"password": "devon@school.edu"}, "weak_password"),
    ({"password": "x" * 300}, "weak_password"),
    ({"password": GOOD_PW, "password_confirm": GOOD_PW + "!"}, "mismatch"),
])
def test_password_rules(app, body, code):
    _, _, token, _, _ = issue(app)
    r = app.test_client().post("/api/auth/accept-invite", json={"token": token, **body})
    assert r.status_code == 400 and r.get_json()["code"] == code
    with app.app_context():
        assert find_invite(token)        # still usable after a refused attempt


def test_non_json_body_is_400(app):
    r = app.test_client().post("/api/auth/accept-invite", data="token=x", content_type="application/x-www-form-urlencoded")
    assert r.status_code == 400


def test_login_page_links_to_invite_help(app):
    c = app.test_client()
    assert 'href="/invite"' in c.get("/login").get_data(as_text=True)
    help_page = c.get("/invite")
    assert help_page.status_code == 200 and "invite link" in help_page.get_data(as_text=True)


def test_accepting_replaces_another_signed_in_session(app):
    with app.app_context():
        other = Users(email="marion@school.edu")
        other.set_password("marion long password")
        db.session.add(other)
        db.session.commit()
    _, _, token, _, _ = issue(app)
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": "marion@school.edu", "password": "marion long password"}).status_code == 200
    assert c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW}).status_code == 200
    assert c.get("/api/auth/me").get_json()["email"] == "devon@school.edu"


def test_invited_user_can_run_the_citation_check(app):
    _, _, token, _, _ = issue(app)
    c = app.test_client()
    assert c.post("/api/auth/accept-invite", json={"token": token, "password": GOOD_PW}).status_code == 200
    r = c.post("/api/v1/compliance/citations/check", json={"text": "Per GEN-22-05 we distribute voter forms."})
    assert r.status_code == 200
    finding = r.get_json()["rescinded"][0]
    assert finding["guidance_id"] == "GEN-22-05" and finding["status"] == "RESCINDED / NON-BINDING"
    assert "91 FR 79690" in finding["notice"]


def test_root_goes_to_login(app):
    r = app.test_client().get("/")
    assert r.status_code == 302 and r.headers["Location"] == "/login"


def test_cli_default_link_is_on_the_public_domain(app, capsys):
    from scripts import create_invite as cli
    assert cli.main(["--email", "new@school.edu"]) == 0
    assert "INVITE new@school.edu https://accredoflow.com/invite/" in capsys.readouterr().out


def test_cli_issues_links_and_reports_refusals(app, capsys, monkeypatch):
    import importlib.util, os
    spec = importlib.util.spec_from_file_location(
        "create_invite", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "create_invite.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with app.app_context():
        u = Users(email="has@school.edu")
        u.set_password("existing long password")
        db.session.add(u)
        db.session.commit()
    rc = mod.main(["--email", "new@school.edu", "--email", "has@school.edu", "--base-url", BASE])
    out = capsys.readouterr().out
    assert rc == 1
    assert f"INVITE new@school.edu {BASE}/invite/" in out and "(new user)" in out
    assert "REFUSED has@school.edu has_password" in out
    assert "existing long password" not in out and "pbkdf2" not in out and "scrypt" not in out
