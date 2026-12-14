"""scripts/reset_alpha_workspace.py on SQLite with local exhibit storage (GCS paths use a fake delete)."""
import io
import os
import sys
from datetime import date, datetime

import pytest

from app import create_app, db
from app.exhibit_routes import StorageError
from app.models import (Application, ApplicationMember, CitationScanLog, Criterion, EvidenceDocument,
                        Portfolio, Response, StandardPack, StatusHistory, SubsectionAssignment,
                        TableRowData, Users)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import reset_alpha_workspace as reset  # noqa: E402

PW = "password123"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("EXHIBIT_UPLOAD_DIR", str(tmp_path / "exhibits"))
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.add(Criterion(id="ex1", standard_pack_id="pk", section_code="I", section_name="S",
                                 subsection_code="A", item_number="1", question_text="Upload.",
                                 answer_type="exhibit"))
        db.session.add(Criterion(id="nar1", standard_pack_id="pk", section_code="I", section_name="S",
                                 item_number="2", question_text="Describe.", answer_type="narrative"))
        users = []
        for name in ("alice", "bob"):
            u = Users(email=f"{name}@example.edu")
            u.set_password(PW)
            db.session.add(u)
            users.append(u)
        db.session.flush()
        for u in users:
            p = Portfolio(owner_user_id=u.id, name=f"{u.email} P", institution_name="Kept College")
            db.session.add(p)
            db.session.flush()
            a = Application(portfolio_id=p.id, standard_pack_id="pk")
            db.session.add(a)
            db.session.flush()
            r = Response(application_id=a.id, criterion_id="nar1", narrative_text="old test text")
            db.session.add(r)
            db.session.flush()
            db.session.add(TableRowData(response_id=r.id, row_index=0, row_data={"c": "v"}))
            db.session.add(StatusHistory(application_id=a.id, new_status="draft"))
            other = users[1] if u is users[0] else users[0]
            db.session.add(ApplicationMember(application_id=a.id, user_id=other.id))
            db.session.add(SubsectionAssignment(application_id=a.id, section_code="I", subsection_code="A",
                                                assigned_user_id=other.id))
            db.session.add(CitationScanLog(tenant_id=u.id, application_id=a.id, source="text",
                                           registry_notice="91 FR 79690", characters_scanned=10, pii_masked=0,
                                           flagged_count=0, flagged_guidance_ids=[], surviving_cfr_refs=[],
                                           semantic_status="skipped"))
        db.session.commit()
    # One real exhibit per application, uploaded through the API so the stored path is the app's own.
    for name in ("alice", "bob"):
        c = app.test_client()
        assert c.post("/api/auth/login", json={"email": f"{name}@example.edu", "password": PW}).status_code == 200
        app_id = next(a["id"] for a in c.get("/api/applications").get_json() if a["is_owner"])
        resp = c.post(f"/api/applications/{app_id}/responses/ex1/exhibit",
                      data={"file": (io.BytesIO(b"%PDF-1.4 test"), "catalog.pdf")},
                      content_type="multipart/form-data")
        assert resp.status_code == 201, resp.get_json()
    return app


def _paths(app):
    with app.app_context():
        return [d.gcs_path for d in EvidenceDocument.query.order_by(EvidenceDocument.id).all()]


def _run(app, execute, **kw):
    from app.exhibit_routes import delete_file_storage
    lines = []
    kw.setdefault("delete_fn", delete_file_storage)
    kw.setdefault("delays_fn", lambda: [0.0, 0.0, 0.0])
    kw.setdefault("sleep_fn", lambda s: None)
    with app.app_context():
        result = reset.run(db.session, execute, out=lines.append, **kw)
    return result, "\n".join(lines)


def test_dry_run_reports_and_deletes_nothing(env):
    paths = _paths(env)
    (before, after), text = _run(env, execute=False)
    assert after is None
    assert len(before["applications"]) == 2 and len(before["exhibits"]) == 2
    assert before["removed_counts"]["responses"] == 4  # narrative + exhibit response per application
    assert "alice@example.edu" in text and "DRY RUN" in text and "--expect-applications 2" in text
    assert all(os.path.exists(p) for p in paths)
    with env.app_context():
        assert Application.query.count() == 2 and EvidenceDocument.query.count() == 2


def test_execute_removes_applications_files_and_keeps_accounts(env):
    paths = _paths(env)
    (before, after), text = _run(env, execute=True, expect_applications=2, expect_exhibits=2)
    assert "RESET COMPLETE" in text
    assert not any(os.path.exists(p) for p in paths)
    assert all(n == 0 for n in after["removed_counts"].values())
    assert after["kept_counts"] == before["kept_counts"]
    with env.app_context():
        assert Users.query.count() == 2 and Portfolio.query.count() == 2
        assert Portfolio.query.first().institution_name == "Kept College"
        assert StandardPack.query.count() == 1 and Criterion.query.count() == 2
    c = env.test_client()
    assert c.post("/api/auth/login", json={"email": "alice@example.edu", "password": PW}).status_code == 200
    assert c.get("/api/applications").get_json() == []


def test_execute_treats_missing_file_as_deleted(env):
    os.remove(_paths(env)[0])
    (_, after), _ = _run(env, execute=True, expect_applications=2)
    assert after["removed_counts"]["evidence_documents"] == 0


def test_execute_needs_expected_count_and_aborts_on_mismatch(env):
    with pytest.raises(reset.ResetAborted, match="expect-applications"):
        _run(env, execute=True)
    with pytest.raises(reset.ResetAborted, match="expected 3 applications, found 2"):
        _run(env, execute=True, expect_applications=3)
    with pytest.raises(reset.ResetAborted, match="expected 5 exhibits, found 2"):
        _run(env, execute=True, expect_applications=2, expect_exhibits=5)
    assert all(os.path.exists(p) for p in _paths(env))
    with env.app_context():
        assert Application.query.count() == 2


def test_path_outside_exhibit_storage_aborts_before_any_file_is_deleted(env):
    with env.app_context():
        doc = EvidenceDocument.query.order_by(EvidenceDocument.id.desc()).first()
        doc.gcs_path = "gs://accredo-test-exhibits/other/thing.pdf"
        db.session.commit()
    deleted = []
    with pytest.raises(reset.ResetAborted, match="outside their application's exhibit storage"):
        _run(env, execute=True, expect_applications=2, delete_fn=deleted.append)
    assert deleted == []
    with env.app_context():
        assert Application.query.count() == 2


def test_gs_path_of_another_application_aborts(env):
    with env.app_context():
        docs = EvidenceDocument.query.order_by(EvidenceDocument.id).all()
        other_app = docs[1].response.application_id
        docs[0].gcs_path = f"gs://b/applications/{other_app}/exhibits/x.pdf"
        docs[1].gcs_path = f"gs://b/applications/{other_app}/exhibits/y.pdf"
        db.session.commit()
    with pytest.raises(reset.ResetAborted, match="evidence"):
        _run(env, execute=True, expect_applications=2, delete_fn=lambda p: None)


def test_transient_storage_error_is_retried(env):
    calls, waits = [], []

    def flaky(path):
        calls.append(path)
        if len(calls) <= 2:
            raise StorageError("storage_unavailable", 503, "try again")

    (_, after), text = _run(env, execute=True, expect_applications=2, delete_fn=flaky, sleep_fn=waits.append)
    assert len(calls) == 4 and len(waits) == 2
    assert after["removed_counts"]["applications"] == 0


def test_permanent_storage_error_stops_before_rows_are_deleted(env):
    def denied(path):
        raise StorageError("storage_permission_denied", 500, "no")

    with pytest.raises(reset.ResetAborted, match="storage_permission_denied"):
        _run(env, execute=True, expect_applications=2, delete_fn=denied)
    with env.app_context():
        db.session.rollback()
        assert Application.query.count() == 2 and EvidenceDocument.query.count() == 2


def test_retries_exhausted_stops_before_rows_are_deleted(env):
    def down(path):
        raise StorageError("storage_unavailable", 503, "down")

    with pytest.raises(reset.ResetAborted, match="storage_unavailable"):
        _run(env, execute=True, expect_applications=2, delete_fn=down)
    with env.app_context():
        db.session.rollback()
        assert Application.query.count() == 2


def test_cli_defaults_to_dry_run_and_execute_without_count_exits_1(env, capsys):
    assert reset.main([]) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert reset.main(["--execute"]) == 1
    assert "ABORTED" in capsys.readouterr().out
    with env.app_context():
        assert Application.query.count() == 2
    assert reset.main(["--execute", "--expect-applications", "2", "--expect-exhibits", "2"]) == 0
    with env.app_context():
        assert Application.query.count() == 0 and Users.query.count() == 2
