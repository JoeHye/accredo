"""A portfolio is one school: a user can own several, and creating or cloning an application never mixes
one school's profile or answers into another's."""
from datetime import date

import pytest

from app import create_app, db
from app.models import Criterion, Portfolio, Response, StandardPack, Users

PW = "password123"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        for name in ("consultant", "member", "outsider"):
            u = Users(email=f"{name}@example.edu")
            u.set_password(PW)
            db.session.add(u)
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.add(Criterion(id="q1", standard_pack_id="pk", section_code="I", section_name="S", subsection_code="A",
                                 subsection_name="Sub", item_number="1", question_text="Describe the mission.",
                                 answer_type="narrative"))
        db.session.commit()
    return app


def login(app, who="consultant"):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": f"{who}@example.edu", "password": PW}).status_code == 200
    return c


def create(c, name=None, **body):
    if name:
        body["onboarding"] = {"institution_name": name, "founding_year": 1999, "mission_statement": f"{name} mission"}
    return c.post("/api/applications", json=body)


def names(c):
    return {a["id"]: a["institution_name"] for a in c.get("/api/applications").get_json()}


def test_first_application_creates_the_first_school(env):
    c = login(env)
    assert c.get("/api/schools").get_json() == []
    r = create(c, "Alpha College")
    assert r.status_code == 201 and r.get_json()["institution_name"] == "Alpha College"
    schools = c.get("/api/schools").get_json()
    assert [(s["institution_name"], s["name"], s["has_profile"], s["application_count"]) for s in schools] == [
        ("Alpha College", "Alpha College", True, 1)]


def test_second_school_never_overwrites_the_first(env):
    c = login(env)
    first = create(c, "Alpha College").get_json()
    second = create(c, "Beta Institute", new_school=True)
    assert second.status_code == 201
    second = second.get_json()
    assert second["portfolio_id"] != first["portfolio_id"]
    assert names(c) == {first["id"]: "Alpha College", second["id"]: "Beta Institute"}
    profiles = {i: c.get(f"/api/applications/{i}/grounding").get_json()["profile"] for i in (first["id"], second["id"])}
    assert profiles[first["id"]]["mission_statement"] == "Alpha College mission"
    # Editing one school's profile leaves the other alone.
    assert c.put(f"/api/applications/{second['id']}/grounding",
                 json={"profile": {"institution_name": "Beta Renamed"}}).status_code == 200
    assert names(c) == {first["id"]: "Alpha College", second["id"]: "Beta Renamed"}


def test_without_a_choice_the_request_is_refused_and_nothing_is_created(env):
    c = login(env)
    create(c, "Alpha College")
    r = create(c, "Beta Institute")
    assert r.status_code == 409 and r.get_json()["error"] == "school_choice_required"
    assert [s["institution_name"] for s in r.get_json()["available_schools"]] == ["Alpha College"]
    assert list(names(c).values()) == ["Alpha College"]


def test_second_application_for_a_school_shares_its_profile(env):
    c = login(env)
    first = create(c, "Alpha College").get_json()
    r = create(c, portfolio_id=first["portfolio_id"], onboarding={"offers_esl": False})
    assert r.status_code == 201
    assert r.get_json()["portfolio_id"] == first["portfolio_id"]
    assert set(names(c).values()) == {"Alpha College"} and len(names(c)) == 2


def test_a_saved_profile_is_not_replaced_from_onboarding(env):
    c = login(env)
    first = create(c, "Alpha College").get_json()
    r = create(c, "Beta Institute", portfolio_id=first["portfolio_id"])
    assert r.status_code == 409 and r.get_json()["error"] == "school_profile_exists"
    assert names(c) == {first["id"]: "Alpha College"}


def test_school_is_kept_after_its_application_is_deleted_and_can_be_reused(env):
    c = login(env)
    first = create(c, "Alpha College").get_json()
    assert c.delete(f"/api/applications/{first['id']}", json={"confirm_application_id": first["id"]}).status_code == 200
    schools = c.get("/api/schools").get_json()
    assert [(s["institution_name"], s["application_count"]) for s in schools] == [("Alpha College", 0)]
    # A named school is never filled in with another school's details by default.
    assert create(c, "Beta Institute").status_code == 409
    r = create(c, portfolio_id=schools[0]["id"])
    assert r.status_code == 201 and r.get_json()["institution_name"] == "Alpha College"


def test_single_blank_school_is_reused_for_the_first_application(env):
    """The one live account that has a portfolio with no application and no profile."""
    with env.app_context():
        u = Users.query.filter_by(email="consultant@example.edu").one()
        db.session.add(Portfolio(owner_user_id=u.id, name="Old default"))
        db.session.commit()
    c = login(env)
    r = create(c, "Alpha College")
    assert r.status_code == 201 and r.get_json()["institution_name"] == "Alpha College"
    assert len(c.get("/api/schools").get_json()) == 1


def test_another_users_school_cannot_be_used_or_seen(env):
    owner, outsider = login(env), login(env, "outsider")
    pid = create(owner, "Alpha College").get_json()["portfolio_id"]
    theirs, missing = create(outsider, portfolio_id=pid), create(outsider, portfolio_id=99999)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.get_json() == missing.get_json()
    assert outsider.get("/api/schools").get_json() == [] and names(outsider) == {}
    assert env.test_client().get("/api/schools").status_code == 401


def test_a_member_can_start_their_own_school(env):
    owner, member = login(env), login(env, "member")
    shared = create(owner, "Alpha College").get_json()
    assert owner.post(f"/api/applications/{shared['id']}/share", json={"email": "member@example.edu"}).status_code == 201
    assert member.get("/api/schools").get_json() == []          # shared with them, not theirs
    assert create(member, portfolio_id=shared["portfolio_id"]).status_code == 404
    mine = create(member, "Member School", new_school=True).get_json()
    assert names(member) == {shared["id"]: "Alpha College", mine["id"]: "Member School"}


@pytest.mark.parametrize("body", [
    {"portfolio_id": 1, "new_school": True}, {"portfolio_id": "1"}, {"portfolio_id": True}, {"new_school": "yes"},
    {"onboarding": ["x"]}])
def test_malformed_school_choice_is_refused(env, body):
    c = login(env)
    assert c.post("/api/applications", json=body).status_code == 400
    assert names(c) == {} and c.get("/api/schools").get_json() == []


def test_clone_is_limited_to_the_same_school(env):
    c = login(env)
    alpha = create(c, "Alpha College").get_json()
    renewal = create(c, portfolio_id=alpha["portfolio_id"]).get_json()
    beta = create(c, "Beta Institute", new_school=True).get_json()
    assert c.put(f"/api/applications/{alpha['id']}/responses/q1", json={"narrative_text": "Alpha answer"}).status_code == 200
    r = c.post(f"/api/applications/{beta['id']}/clone-from/{alpha['id']}")
    assert r.status_code == 409 and r.get_json()["error"] == "different_school"
    with env.app_context():
        assert Response.query.filter_by(application_id=beta["id"]).filter(Response.narrative_text.isnot(None)).count() == 0
    r = c.post(f"/api/applications/{renewal['id']}/clone-from/{alpha['id']}")
    assert r.status_code == 200 and r.get_json()["total_cloned"] == 1
