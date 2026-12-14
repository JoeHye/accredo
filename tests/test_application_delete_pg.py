"""DELETE /api/applications/<id> on real PostgreSQL with FORCE row-level security (non-superuser,
NOBYPASSRLS table owner, as in production). The request runs under the signed-in tenant's context,
not the system context, so the children-first delete order must hold under the policies.
Requires pgserver."""
import os
from datetime import date

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pgserver = pytest.importorskip("pgserver", reason="pgserver not installed; PostgreSQL delete tests skipped")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.database import REPO_ROOT  # noqa: E402

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")
PW = "password123"
TABLES = ("applications", "responses", "evidence_documents", "table_row_data", "status_histories",
          "subsection_assignments", "application_members")


@pytest.fixture
def pg(tmp_path_factory, tmp_path):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("deletepg")), cleanup_mode="stop")
    admin_url = make_url(srv.get_uri()).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text("DROP DATABASE IF EXISTS accredo_delete"))
        c.execute(sa.text("DROP ROLE IF EXISTS accredo_delete_app"))
        c.execute(sa.text("CREATE ROLE accredo_delete_app LOGIN NOSUPERUSER NOBYPASSRLS"))
        c.execute(sa.text("CREATE DATABASE accredo_delete OWNER accredo_delete_app"))
    admin.dispose()
    url = admin_url.set(username="accredo_delete_app", password=None, database="accredo_delete").render_as_string(
        hide_password=False)
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", url)
    mp.setenv("SECRET_KEY", "test-only-secret")
    mp.setenv("EXHIBIT_UPLOAD_DIR", str(tmp_path / "exhibits"))
    mp.delenv("GCS_BUCKET_NAME", raising=False)
    mp.delenv("K_SERVICE", raising=False)
    command.upgrade(Config(ALEMBIC_INI), "head")
    yield url
    mp.undo()


def _seed():
    """Two tenants (a, b), each owning one application with every child row and a stored file;
    b is also a member of a's application."""
    from app import create_app, db, tenancy
    from app.models import (Application, ApplicationMember, CitationScanLog, Criterion, EvidenceDocument,
                            Portfolio, Response, StandardPack, StatusHistory, SubsectionAssignment,
                            TableRowData, Users)
    app = create_app()
    app.config["TESTING"] = True
    ids, files = {}, {}
    with app.app_context(), tenancy.system_context(db.session):
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.add(Criterion(id="c1", standard_pack_id="pk", section_code="I", section_name="S",
                                 subsection_code="A", item_number="1", question_text="Q", answer_type="narrative"))
        users = {}
        for name in ("a", "b"):
            u = Users(email=f"{name}@school.edu")
            u.set_password(PW)
            db.session.add(u)
            db.session.flush()
            users[name] = u
        for name in ("a", "b"):
            u = users[name]
            p = Portfolio(owner_user_id=u.id, name=name)
            db.session.add(p)
            db.session.flush()
            ap = Application(portfolio_id=p.id, standard_pack_id="pk")
            db.session.add(ap)
            db.session.flush()
            r = Response(application_id=ap.id, criterion_id="c1", narrative_text="x")
            db.session.add(r)
            db.session.flush()
            db.session.add(TableRowData(response_id=r.id, row_index=0, row_data={"k": "v"}))
            db.session.add(StatusHistory(application_id=ap.id, new_status="draft"))
            os.makedirs(os.environ["EXHIBIT_UPLOAD_DIR"], exist_ok=True)
            path = os.path.join(os.path.abspath(os.environ["EXHIBIT_UPLOAD_DIR"]), f"{name}.pdf")
            with open(path, "wb") as f:
                f.write(b"%PDF")
            db.session.add(EvidenceDocument(response_id=r.id, filename=f"{name}.pdf", gcs_path=path,
                                            file_size_bytes=4))
            db.session.add(CitationScanLog(tenant_id=u.id, application_id=ap.id, source="text",
                                           registry_notice="91 FR 79690", characters_scanned=1, pii_masked=0,
                                           flagged_count=0, flagged_guidance_ids=[], surviving_cfr_refs=[],
                                           semantic_status="skipped"))
            ids[name], files[name] = ap.id, path
        db.session.add(ApplicationMember(application_id=ids["a"], user_id=users["b"].id))
        db.session.add(SubsectionAssignment(application_id=ids["a"], section_code="I", subsection_code="A",
                                            assigned_user_id=users["b"].id))
        db.session.commit()
    return app, ids, files


def _counts(url, app_id):
    """Per-table row counts for one application, read in the system context (sees every tenant)."""
    e = sa.create_engine(url)
    try:
        with e.begin() as c:
            c.execute(sa.text("SELECT set_config('app.rls_system', 'on', true)"))
            resp = "SELECT id FROM responses WHERE application_id = :i"
            q = {
                "applications": "SELECT COUNT(*) FROM applications WHERE id = :i",
                "responses": "SELECT COUNT(*) FROM responses WHERE application_id = :i",
                "evidence_documents": f"SELECT COUNT(*) FROM evidence_documents WHERE response_id IN ({resp})",
                "table_row_data": f"SELECT COUNT(*) FROM table_row_data WHERE response_id IN ({resp})",
                "status_histories": "SELECT COUNT(*) FROM status_histories WHERE application_id = :i",
                "subsection_assignments": "SELECT COUNT(*) FROM subsection_assignments WHERE application_id = :i",
                "application_members": "SELECT COUNT(*) FROM application_members WHERE application_id = :i",
            }
            out = {t: c.execute(sa.text(sql), {"i": app_id}).scalar_one() for t, sql in q.items()}
            out["scan_logs_detached"] = c.execute(sa.text(
                "SELECT COUNT(*) FROM citation_scan_logs WHERE application_id IS NULL")).scalar_one()
            return out
    finally:
        e.dispose()


def _client(app, name):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": f"{name}@school.edu", "password": PW}).status_code == 200
    return c


def test_owner_deletes_under_tenant_rls_and_other_tenant_is_untouched(pg):
    app, ids, files = _seed()
    before_b = _counts(pg, ids["b"])
    assert before_b["applications"] == 1

    # b is a member of a's application, not its owner: refused, nothing changes.
    resp = _client(app, "b").delete(f"/api/applications/{ids['a']}", json={"confirm_application_id": ids["a"]})
    assert resp.status_code == 403
    assert _counts(pg, ids["a"])["applications"] == 1

    resp = _client(app, "a").delete(f"/api/applications/{ids['a']}", json={"confirm_application_id": ids["a"]})
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["rows_deleted"]["applications"] == 1
    after_a = _counts(pg, ids["a"])
    assert all(after_a[t] == 0 for t in TABLES), after_a
    assert after_a["scan_logs_detached"] == 1
    assert not os.path.exists(files["a"]) and os.path.exists(files["b"])
    after_b = _counts(pg, ids["b"])
    assert {t: after_b[t] for t in TABLES} == {t: before_b[t] for t in TABLES}


def test_other_tenant_cannot_see_or_delete_an_application(pg):
    app, ids, files = _seed()
    # a has no link to b's application: under RLS it is invisible, so the answer is 404.
    resp = _client(app, "a").delete(f"/api/applications/{ids['b']}", json={"confirm_application_id": ids["b"]})
    assert resp.status_code == 404
    assert _client(app, "a").get(f"/api/applications/{ids['b']}/delete-preview").status_code == 404
    assert _counts(pg, ids["b"])["applications"] == 1 and os.path.exists(files["b"])
