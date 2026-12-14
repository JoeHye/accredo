"""scripts/reset_alpha_workspace.py on real PostgreSQL with FORCE row-level security (non-superuser,
NOBYPASSRLS table owner, as in production): it must see and remove every tenant's rows. Requires pgserver."""
import os
import sys
from datetime import date

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pgserver = pytest.importorskip("pgserver", reason="pgserver not installed; PostgreSQL reset tests skipped")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.database import REPO_ROOT  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import reset_alpha_workspace as reset  # noqa: E402

ALEMBIC_INI = os.path.join(REPO_ROOT, "alembic.ini")


@pytest.fixture
def pg(tmp_path_factory, tmp_path):
    srv = pgserver.get_server(str(tmp_path_factory.mktemp("resetpg")), cleanup_mode="stop")
    admin_url = make_url(srv.get_uri()).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text("DROP DATABASE IF EXISTS accredo_reset"))
        c.execute(sa.text("DROP ROLE IF EXISTS accredo_reset_app"))
        c.execute(sa.text("CREATE ROLE accredo_reset_app LOGIN NOSUPERUSER NOBYPASSRLS"))
        c.execute(sa.text("CREATE DATABASE accredo_reset OWNER accredo_reset_app"))
    admin.dispose()
    url = admin_url.set(username="accredo_reset_app", password=None, database="accredo_reset").render_as_string(
        hide_password=False)
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", url)
    mp.setenv("SECRET_KEY", "test-only-secret")
    mp.setenv("EXHIBIT_UPLOAD_DIR", str(tmp_path / "exhibits"))
    mp.delenv("GCS_BUCKET_NAME", raising=False)
    command.upgrade(Config(ALEMBIC_INI), "head")
    yield url
    mp.undo()


def _seed(pg, tmp_path):
    """Two tenants, each with an application, a response, a table row and a stored exhibit file."""
    from app import create_app, db, tenancy
    from app.models import (Application, CitationScanLog, Criterion, EvidenceDocument, Portfolio, Response,
                            StandardPack, TableRowData, Users)
    app = create_app()
    files = []
    with app.app_context(), tenancy.system_context(db.session):
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.add(Criterion(id="c1", standard_pack_id="pk", section_code="I", section_name="S",
                                 item_number="1", question_text="Q", answer_type="narrative"))
        for name in ("a", "b"):
            u = Users(email=f"{name}@school.edu")
            db.session.add(u)
            db.session.flush()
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
            os.makedirs(os.environ["EXHIBIT_UPLOAD_DIR"], exist_ok=True)
            path = os.path.join(os.path.abspath(os.environ["EXHIBIT_UPLOAD_DIR"]), f"{name}.pdf")
            with open(path, "wb") as f:
                f.write(b"%PDF")
            files.append(path)
            db.session.add(EvidenceDocument(response_id=r.id, filename=f"{name}.pdf", gcs_path=path,
                                            file_size_bytes=4))
            db.session.add(CitationScanLog(tenant_id=u.id, application_id=ap.id, source="text",
                                           registry_notice="91 FR 79690", characters_scanned=1, pii_masked=0,
                                           flagged_count=0, flagged_guidance_ids=[], surviving_cfr_refs=[],
                                           semantic_status="skipped"))
        db.session.commit()
    return files


def _count(url, table, system):
    e = sa.create_engine(url)
    try:
        with e.begin() as c:
            if system:
                c.execute(sa.text("SELECT set_config('app.rls_system', 'on', true)"))
            return c.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar_one()
    finally:
        e.dispose()


def test_reset_sees_and_removes_every_tenant_under_forced_rls(pg, tmp_path, capsys):
    files = _seed(pg, tmp_path)
    # Without the system context RLS hides every tenant row: the script must not rely on that view.
    assert _count(pg, "applications", system=False) == 0
    assert _count(pg, "applications", system=True) == 2
    kept_before = {t: _count(pg, t, system=True) for t in reset.KEPT_TABLES}

    assert reset.main([]) == 0
    out = capsys.readouterr().out
    assert "a@school.edu" in out and "b@school.edu" in out and "--expect-applications 2" in out
    assert _count(pg, "applications", system=True) == 2

    assert reset.main(["--execute", "--expect-applications", "2", "--expect-exhibits", "2"]) == 0
    assert "RESET COMPLETE" in capsys.readouterr().out
    for t in reset.REMOVED_TABLES:
        assert _count(pg, t, system=True) == 0, t
    assert {t: _count(pg, t, system=True) for t in reset.KEPT_TABLES} == kept_before
    assert kept_before["users"] == 2 and kept_before["portfolios"] == 2
    assert not any(os.path.exists(f) for f in files)
