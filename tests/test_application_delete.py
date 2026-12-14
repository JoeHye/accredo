"""DELETE /api/applications/<id>, GET .../delete-preview and GET /api/applications ordering (SQLite).

Local exhibit storage for real uploads; the GCS sweep and storage failures use fakes patched into
app.services.application_cleanup / app.exhibit_routes, so no cloud call is ever made."""
import io
import os
from datetime import date, datetime, timedelta

import pytest

from app import create_app, db
from app.exhibit_routes import StorageError
from app.models import (Application, ApplicationMember, CitationScanLog, Criterion, EvidenceDocument,
                        Portfolio, Response, StandardPack, StatusHistory, SubsectionAssignment,
                        TableRowData, Users)
from app.services import application_cleanup, retry

PW = "password123"
LEAK_MARKERS = ["Traceback", "gs://", "accredo-test-exhibits", "postgresql", "applications/"]
CHILD_TABLES = (EvidenceDocument, TableRowData, StatusHistory, SubsectionAssignment, ApplicationMember)


def _login(app, name):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": f"{name}@example.edu", "password": PW}).status_code == 200
    return c


def _add_app(owner, created_at, member=None):
    p = Portfolio.query.filter_by(owner_user_id=owner.id).first()
    a = Application(portfolio_id=p.id, standard_pack_id="pk", created_at=created_at)
    db.session.add(a)
    db.session.flush()
    r = Response(application_id=a.id, criterion_id="nar1", narrative_text="old test text")
    db.session.add(r)
    db.session.flush()
    db.session.add(TableRowData(response_id=r.id, row_index=0, row_data={"c": "v"}))
    db.session.add(StatusHistory(application_id=a.id, new_status="draft"))
    if member is not None:
        db.session.add(ApplicationMember(application_id=a.id, user_id=member.id))
        db.session.add(SubsectionAssignment(application_id=a.id, section_code="I", subsection_code="A",
                                            assigned_user_id=member.id))
    db.session.add(CitationScanLog(tenant_id=owner.id, application_id=a.id, source="text",
                                   registry_notice="91 FR 79690", characters_scanned=10, pii_masked=0,
                                   flagged_count=0, flagged_guidance_ids=[], surviving_cfr_refs=[],
                                   semantic_status="skipped"))
    return a


@pytest.fixture
def env(tmp_path, monkeypatch):
    """alice owns old (#1, bob is a member) and new; bob owns his own; carol has nothing.
    Each application gets one real exhibit uploaded through the API."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("EXHIBIT_UPLOAD_DIR", str(tmp_path / "exhibits"))
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(retry, "delays", lambda rng=None: [0.0, 0.0, 0.0])
    monkeypatch.setattr(retry, "sleep", lambda s: None)
    app = create_app()
    app.config["TESTING"] = True
    ids = {}
    with app.app_context():
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.add(Criterion(id="ex1", standard_pack_id="pk", section_code="I", section_name="S",
                                 subsection_code="A", item_number="1", question_text="Upload.",
                                 answer_type="exhibit"))
        db.session.add(Criterion(id="nar1", standard_pack_id="pk", section_code="I", section_name="S",
                                 item_number="2", question_text="Describe.", answer_type="narrative"))
        users = {}
        for name in ("alice", "bob", "carol"):
            u = Users(email=f"{name}@example.edu")
            u.set_password(PW)
            db.session.add(u)
            db.session.flush()
            db.session.add(Portfolio(owner_user_id=u.id, name=f"{name} P", institution_name="Kept College"))
            users[name] = u
        db.session.flush()
        t0 = datetime(2026, 12, 1, 9, 0, 0)
        ids["old"] = _add_app(users["alice"], t0, member=users["bob"]).id
        ids["new"] = _add_app(users["alice"], t0 + timedelta(days=2)).id
        ids["bob"] = _add_app(users["bob"], t0 + timedelta(days=1)).id
        db.session.commit()
    for key, owner in (("old", "alice"), ("new", "alice"), ("bob", "bob")):
        c = _login(app, owner)
        resp = c.post(f"/api/applications/{ids[key]}/responses/ex1/exhibit",
                      data={"file": (io.BytesIO(b"%PDF-1.4 test"), "catalog.pdf")},
                      content_type="multipart/form-data")
        assert resp.status_code == 201, resp.get_json()
    app.ids = ids
    return app


def _exhibit_paths(app, app_id):
    with app.app_context():
        return [d.gcs_path for d in EvidenceDocument.query.join(Response).filter(
            Response.application_id == app_id).all()]


def _counts(app, app_id):
    with app.app_context():
        resp_ids = [r.id for r in Response.query.filter_by(application_id=app_id).all()]
        return {
            "applications": Application.query.filter_by(id=app_id).count(),
            "responses": len(resp_ids),
            "evidence_documents": EvidenceDocument.query.filter(EvidenceDocument.response_id.in_(resp_ids)).count(),
            "table_row_data": TableRowData.query.filter(TableRowData.response_id.in_(resp_ids)).count(),
            "status_histories": StatusHistory.query.filter_by(application_id=app_id).count(),
            "subsection_assignments": SubsectionAssignment.query.filter_by(application_id=app_id).count(),
            "application_members": ApplicationMember.query.filter_by(application_id=app_id).count(),
        }


def _delete(client, app_id, confirm="same"):
    body = {"confirm_application_id": app_id if confirm == "same" else confirm}
    if confirm is None:
        body = {}
    return client.delete(f"/api/applications/{app_id}", json=body)


def _no_leak(resp):
    text = resp.get_data(as_text=True)
    for marker in LEAK_MARKERS:
        assert marker not in text, f"{marker!r} leaked into: {text}"


# -- the owner deletes ---------------------------------------------------------------------------

def test_owner_deletes_application_rows_and_files_and_nothing_else(env):
    old, new, bob = env.ids["old"], env.ids["new"], env.ids["bob"]
    old_files, kept_files = _exhibit_paths(env, old), _exhibit_paths(env, new) + _exhibit_paths(env, bob)
    before_new, before_bob = _counts(env, new), _counts(env, bob)
    c = _login(env, "alice")
    resp = _delete(c, old)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["deleted_application_id"] == old and body["exhibit_files_deleted"] == 1
    assert body["orphan_files_swept"] == 0 and body["citation_scan_logs_detached"] == 1
    assert body["rows_deleted"] == {"evidence_documents": 1, "table_row_data": 1, "responses": 2,
                                    "status_histories": 1, "subsection_assignments": 1,
                                    "application_members": 1, "applications": 1}
    assert all(v == 0 for v in _counts(env, old).values())
    assert not any(os.path.exists(p) for p in old_files)
    assert all(os.path.exists(p) for p in kept_files)
    assert _counts(env, new) == before_new and _counts(env, bob) == before_bob
    with env.app_context():
        assert Users.query.count() == 3 and Portfolio.query.count() == 3
        assert Portfolio.query.filter_by(name="alice P").one().institution_name == "Kept College"
        assert Criterion.query.count() == 2 and StandardPack.query.count() == 1
        log = CitationScanLog.query.filter_by(tenant_id=Portfolio.query.filter_by(name="alice P").one().owner_user_id)
        assert sorted([r.application_id for r in log.all()], key=lambda v: (v is not None, v)) == [None, new]
    assert [a["id"] for a in c.get("/api/applications").get_json()] == [new]


def test_deleting_the_last_application_leaves_an_empty_list(env):
    c = _login(env, "bob")
    assert _delete(c, env.ids["bob"]).status_code == 200
    # bob is still a member of alice's old application
    assert [a["id"] for a in c.get("/api/applications").get_json()] == [env.ids["old"]]
    carol = _login(env, "carol")
    assert carol.get("/api/applications").get_json() == []


# -- who may delete --------------------------------------------------------------------------------

def test_member_stranger_unauthenticated_and_unknown_are_refused(env):
    old = env.ids["old"]
    assert _delete(_login(env, "bob"), old).status_code == 403          # member, not owner
    assert _delete(_login(env, "carol"), old).status_code == 403        # stranger
    anon = env.test_client().delete(f"/api/applications/{old}", json={"confirm_application_id": old})
    assert anon.status_code in (401, 302)
    assert _delete(_login(env, "alice"), 99999).status_code == 404
    assert _counts(env, old)["applications"] == 1 and all(os.path.exists(p) for p in _exhibit_paths(env, old))


@pytest.mark.parametrize("confirm", [None, 12345, "abc", True, ""])
def test_confirmation_must_repeat_the_id(env, confirm):
    old = env.ids["old"]
    resp = _delete(_login(env, "alice"), old, confirm=confirm)
    assert resp.status_code == 400 and resp.get_json()["error"] == "confirmation_mismatch"
    assert _counts(env, old)["applications"] == 1


def test_confirmation_accepts_the_id_as_a_string(env):
    old = env.ids["old"]
    assert _delete(_login(env, "alice"), old, confirm=f" {old} ").status_code == 200


# -- files -----------------------------------------------------------------------------------------

class FakeBucket:
    """Fake GCS: objects as gs:// paths; delete_fn/list_fn patched into the route's helpers."""

    def __init__(self, objects):
        self.objects = set(objects)
        self.deleted = []
        self.listed = []

    def delete(self, path):
        self.deleted.append(path)
        self.objects.discard(path)

    def list(self, bucket, prefix):
        self.listed.append((bucket, prefix))
        return sorted(p for p in self.objects if p.startswith(f"gs://{bucket}/{prefix}"))


def _use_gcs(env, monkeypatch, app_id, extra=()):
    """Rewrite app_id's exhibit rows to gs:// paths and patch a fake bucket in."""
    monkeypatch.setenv("GCS_BUCKET_NAME", "accredo-test-exhibits")
    recorded = []
    with env.app_context():
        for i, d in enumerate(EvidenceDocument.query.join(Response).filter(Response.application_id == app_id)):
            d.gcs_path = f"gs://accredo-test-exhibits/applications/{app_id}/exhibits/rec{i}.pdf"
            recorded.append(d.gcs_path)
        db.session.commit()
    fake = FakeBucket(recorded + list(extra))
    import app.exhibit_routes as ex
    monkeypatch.setattr(ex, "delete_file_storage", fake.delete)
    monkeypatch.setattr(application_cleanup, "list_gcs_exhibits", fake.list)
    return fake, recorded


def test_recorded_files_are_deleted_once_and_orphans_under_the_prefix_are_swept(env, monkeypatch):
    old, new = env.ids["old"], env.ids["new"]
    orphan = f"gs://accredo-test-exhibits/applications/{old}/exhibits/orphan.pdf"
    other_app = f"gs://accredo-test-exhibits/applications/{new}/exhibits/keep.pdf"
    other_prefix_lookalike = f"gs://accredo-test-exhibits/applications/{old}0/exhibits/keep.pdf"
    fake, recorded = _use_gcs(env, monkeypatch, old, extra=(orphan, other_app, other_prefix_lookalike))
    resp = _delete(_login(env, "alice"), old)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["orphan_files_swept"] == 1
    assert sorted(fake.deleted) == sorted(recorded + [orphan])
    assert len(fake.deleted) == len(set(fake.deleted))
    assert fake.listed == [("accredo-test-exhibits", f"applications/{old}/exhibits/")]
    assert other_app in fake.objects and other_prefix_lookalike in fake.objects


def test_a_file_already_missing_counts_as_deleted(env):
    old = env.ids["old"]
    os.remove(_exhibit_paths(env, old)[0])
    assert _delete(_login(env, "alice"), old).status_code == 200
    assert _counts(env, old)["applications"] == 0


def test_path_outside_the_application_folder_is_409_and_nothing_is_deleted(env, monkeypatch):
    old, new = env.ids["old"], env.ids["new"]
    fake, _ = _use_gcs(env, monkeypatch, old)
    with env.app_context():
        d = EvidenceDocument.query.join(Response).filter(Response.application_id == old).first()
        d.gcs_path = f"gs://accredo-test-exhibits/applications/{new}/exhibits/not-mine.pdf"
        db.session.commit()
    resp = _delete(_login(env, "alice"), old)
    assert resp.status_code == 409 and resp.get_json()["error"] == "exhibit_path_outside_application"
    _no_leak(resp)
    assert fake.deleted == [] and _counts(env, old)["applications"] == 1


def test_transient_storage_error_is_retried_then_succeeds(env, monkeypatch):
    old = env.ids["old"]
    fake, _ = _use_gcs(env, monkeypatch, old)
    failures = {"left": 2}
    real_delete = fake.delete

    def flaky(path):
        if failures["left"]:
            failures["left"] -= 1
            raise StorageError("storage_unavailable", 503, "File storage is temporarily unavailable.")
        real_delete(path)
    import app.exhibit_routes as ex
    monkeypatch.setattr(ex, "delete_file_storage", flaky)
    assert _delete(_login(env, "alice"), old).status_code == 200
    assert _counts(env, old)["applications"] == 0


def test_persistent_outage_is_503_keeps_rows_and_a_later_retry_succeeds(env, monkeypatch):
    old = env.ids["old"]
    fake, _ = _use_gcs(env, monkeypatch, old)
    calls = []

    def down(path):
        calls.append(path)
        raise StorageError("storage_unavailable", 503, "File storage is temporarily unavailable.")
    import app.exhibit_routes as ex
    monkeypatch.setattr(ex, "delete_file_storage", down)
    c = _login(env, "alice")
    resp = _delete(c, old)
    assert resp.status_code == 503 and resp.get_json()["error"] == "storage_unavailable"
    _no_leak(resp)
    assert len(calls) == 4  # first try + three retries
    assert _counts(env, old)["applications"] == 1 and _counts(env, old)["evidence_documents"] == 1
    monkeypatch.setattr(ex, "delete_file_storage", fake.delete)
    assert _delete(c, old).status_code == 200
    assert _counts(env, old)["applications"] == 0


def test_permanent_storage_error_is_not_retried(env, monkeypatch):
    old = env.ids["old"]
    _use_gcs(env, monkeypatch, old)
    calls = []

    def denied(path):
        calls.append(path)
        raise StorageError("storage_permission_denied", 500, "File storage rejected the request.")
    import app.exhibit_routes as ex
    monkeypatch.setattr(ex, "delete_file_storage", denied)
    resp = _delete(_login(env, "alice"), old)
    assert resp.status_code == 500 and len(calls) == 1
    _no_leak(resp)
    assert _counts(env, old)["applications"] == 1


def test_database_error_is_500_and_no_file_is_deleted(env, monkeypatch):
    old = env.ids["old"]
    fake, _ = _use_gcs(env, monkeypatch, old)
    broken = tuple((t, "DELETE FROM no_such_table WHERE 1 = :app_id" if t == "responses" else sql)
                   for t, sql in application_cleanup.APPLICATION_DELETES)
    monkeypatch.setattr(application_cleanup, "APPLICATION_DELETES", broken)
    resp = _delete(_login(env, "alice"), old)
    assert resp.status_code == 500 and resp.get_json()["error"] == "database_error"
    _no_leak(resp)
    assert fake.deleted == []
    counts = _counts(env, old)
    assert counts["applications"] == 1 and counts["evidence_documents"] == 1  # rolled back


# -- preview and ordering --------------------------------------------------------------------------

def test_delete_preview_counts_and_is_owner_only(env):
    old = env.ids["old"]
    resp = _login(env, "alice").get(f"/api/applications/{old}/delete-preview")
    assert resp.status_code == 200
    body = resp.get_json()
    assert {k: body[k] for k in ("responses", "answered", "exhibits", "table_rows", "members", "assignments")} == {
        "responses": 2, "answered": 1, "exhibits": 1, "table_rows": 1, "members": 1, "assignments": 1}
    assert _login(env, "bob").get(f"/api/applications/{old}/delete-preview").status_code == 403
    assert _login(env, "carol").get(f"/api/applications/{old}/delete-preview").status_code == 403
    assert _login(env, "alice").get("/api/applications/99999/delete-preview").status_code == 404


def test_list_is_newest_first_with_id_tiebreak_including_member_apps(env):
    old, new, bob = env.ids["old"], env.ids["new"], env.ids["bob"]
    assert [a["id"] for a in _login(env, "alice").get("/api/applications").get_json()] == [new, old]
    # bob owns one (Dec 2) and is a member of alice's old one (Dec 1)
    assert [a["id"] for a in _login(env, "bob").get("/api/applications").get_json()] == [bob, old]
    with env.app_context():
        same = db.session.get(Application, new).created_at
        db.session.get(Application, old).created_at = same
        db.session.commit()
    assert [a["id"] for a in _login(env, "alice").get("/api/applications").get_json()] == [
        max(old, new), min(old, new)]
