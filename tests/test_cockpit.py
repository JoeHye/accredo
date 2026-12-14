"""SER Compliance Cockpit backend and page shell: standard-pack list, richer completeness, the whole-application
exhibit list, sandboxed exhibit preview, the KPI strip / binder markup and the Slate Blue palette."""
import io
import os
import re
from datetime import date

import pytest

from app import create_app, db
from app.models import (Application, ApplicationMember, Criterion, Portfolio, StandardPack, Users)

PW = "password123"
STATIC = os.path.join(os.path.dirname(__file__), "..", "app", "static")
TEMPLATES = os.path.join(os.path.dirname(__file__), "..", "app", "templates")
TEAL_HEX = {"#14b8a6", "#0d9488", "#0f766e", "#115e59", "#134e4a", "#2dd4bf", "#5eead4", "#99f6e4", "#ccfbf1",
            "#f0fdfa", "#008080", "#20b2aa", "#40e0d0", "#48d1cc", "#00ced1", "#06b6d4", "#0891b2", "#22d3ee"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("EXHIBIT_UPLOAD_DIR", str(tmp_path / "exhibits"))
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        users = {}
        for name in ("owner", "member", "outsider"):
            u = Users(email=f"{name}@example.edu")
            u.set_password(PW)
            db.session.add(u)
            users[name] = u
        db.session.add(StandardPack(id="accsc-initial", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.add(StandardPack(id="accsc-renewal", accrediting_body="ACCSC", application_type="renewal",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.flush()
        p = Portfolio(owner_user_id=users["owner"].id, name="P")
        db.session.add(p)
        db.session.flush()
        a = Application(portfolio_id=p.id, standard_pack_id="accsc-initial")
        db.session.add(a)
        db.session.flush()
        for cid, sec, sub, kind, order, required in (
                ("ii-ex", "II", "A", "exhibit", 20, True),
                ("i-ex", "I", "B", "exhibit", 5, True),
                ("i-nar", "I", "A", "narrative", 1, True),
                ("ii-opt", "II", "A", "exhibit", 21, False)):
            db.session.add(Criterion(id=cid, standard_pack_id="accsc-initial", section_code=sec, section_name=f"S{sec}",
                                     subsection_code=sub, subsection_name=f"Sub {sub}", item_number=cid,
                                     question_text=f"Question {cid}", answer_type=kind, sort_order=order,
                                     required=required))
        db.session.add(ApplicationMember(application_id=a.id, user_id=users["member"].id))
        db.session.commit()
        app_id = a.id
    return app, app_id


def login(app, who):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": f"{who}@example.edu", "password": PW}).status_code == 200
    return c


def upload(c, app_id, crit, name, data):
    resp = c.post(f"/api/applications/{app_id}/responses/{crit}/exhibit",
                  data={"file": (io.BytesIO(data), name)}, content_type="multipart/form-data")
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["id"]


def test_standard_packs_list_for_onboarding(env):
    app, _ = env
    assert app.test_client().get("/api/standard-packs").status_code == 401
    packs = login(app, "outsider").get("/api/standard-packs").get_json()
    assert [(p["id"], p["application_type"]) for p in packs] == [("accsc-initial", "initial"), ("accsc-renewal", "renewal")]


def test_completeness_lists_incomplete_in_standard_order_with_type_and_section(env):
    app, app_id = env
    body = login(app, "owner").get(f"/api/applications/{app_id}/completeness").get_json()
    inc = body["incomplete_criteria"]
    assert [c["criterion_id"] for c in inc] == ["i-nar", "i-ex", "ii-ex", "ii-opt"]
    first = inc[1]
    assert (first["section_code"], first["subsection_code"], first["answer_type"], first["required"],
            first["item_number"]) == ("I", "B", "exhibit", True, "i-ex")
    assert inc[3]["required"] is False


def test_application_exhibit_list_is_in_standard_order_and_access_checked(env):
    app, app_id = env
    c = login(app, "owner")
    upload(c, app_id, "ii-ex", "late.pdf", b"%PDF-1.4 a")
    upload(c, app_id, "i-ex", "catalog.pdf", b"%PDF-1.4 b")
    upload(c, app_id, "i-ex", "catalog2.png", b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    rows = login(app, "member").get(f"/api/applications/{app_id}/exhibits").get_json()
    assert [(r["filename"], r["section_code"], r["subsection_code"], r["item_number"]) for r in rows] == [
        ("catalog.pdf", "I", "B", "i-ex"), ("catalog2.png", "I", "B", "i-ex"), ("late.pdf", "II", "A", "ii-ex")]
    assert login(app, "outsider").get(f"/api/applications/{app_id}/exhibits").status_code == 403
    assert app.test_client().get(f"/api/applications/{app_id}/exhibits").status_code == 401


def test_exhibit_preview_is_sandboxed_inline_for_pdf_and_download_for_docx(env):
    app, app_id = env
    c = login(app, "owner")
    pdf_id = upload(c, app_id, "i-ex", "catalog.pdf", b"%PDF-1.4 preview me")
    import docx
    buf = io.BytesIO()
    d = docx.Document()
    d.add_paragraph("Admissions policy")
    d.save(buf)
    docx_id = upload(c, app_id, "i-ex", "policy.docx", buf.getvalue())
    m = login(app, "member")
    r = m.get(f"/api/applications/{app_id}/responses/i-ex/exhibit/{pdf_id}/file")
    assert r.status_code == 200 and r.data == b"%PDF-1.4 preview me"
    assert r.mimetype == "application/pdf"
    assert r.headers["Content-Disposition"].startswith("inline;")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Content-Security-Policy"].startswith("sandbox")
    assert "no-store" in r.headers["Cache-Control"]
    r = m.get(f"/api/applications/{app_id}/responses/i-ex/exhibit/{docx_id}/file")
    assert r.status_code == 200 and r.headers["Content-Disposition"].startswith("attachment;")


def test_exhibit_preview_refuses_outsiders_wrong_ids_and_missing_files(env):
    app, app_id = env
    c = login(app, "owner")
    pdf_id = upload(c, app_id, "i-ex", "catalog.pdf", b"%PDF-1.4 x")
    assert login(app, "outsider").get(f"/api/applications/{app_id}/responses/i-ex/exhibit/{pdf_id}/file").status_code == 403
    assert app.test_client().get(f"/api/applications/{app_id}/responses/i-ex/exhibit/{pdf_id}/file").status_code == 401
    # an exhibit id under the wrong criterion is not served
    assert c.get(f"/api/applications/{app_id}/responses/ii-ex/exhibit/{pdf_id}/file").status_code == 404
    with app.app_context():
        from app.models import EvidenceDocument
        os.remove(db.session.get(EvidenceDocument, pdf_id).gcs_path)
    r = c.get(f"/api/applications/{app_id}/responses/i-ex/exhibit/{pdf_id}/file")
    assert r.status_code == 404 and r.get_json()["code"] == "storage_not_found"


def test_wizard_page_has_kpi_strip_binder_button_and_stylesheet(env):
    app, _ = env
    html = login(app, "owner").get("/wizard").get_data(as_text=True)
    for marker in ('id="kpi-strip"', 'id="preview-binder-btn"', ">Preview Submission Binder<",
                   'href="/static/wizard.css"', 'id="generate-report-btn"', 'id="main-content"',
                   'id="btn-institution-profile"', 'id="modal-backdrop"'):
        assert marker in html, marker
    assert html.index('id="preview-binder-btn"') < html.index('id="generate-report-btn"')
    css = app.test_client().get("/static/wizard.css")
    assert css.status_code == 200 and "text/css" in css.content_type


def test_wizard_js_keeps_existing_selectors_and_adds_cockpit_hooks(env):
    app, _ = env
    js = app.test_client().get("/static/wizard.js").get_data(as_text=True)
    for marker in ('id="response-${crit.id}"', 'id="status-${crit.id}"', 'id="draft-btn-${crit.id}"',
                   'id="exhibit-container-${crit.id}"', 'id="table-container-${crit.id}"', 'id="na-checkbox"',
                   'id="wc-${crit.id}"', 'card.id = `criterion-card-${crit.id}`', '"Draft with Grounded Institutional Context"',
                   "Saved ✓", "/api/standard-packs", "/exhibits`", "/file`", "workspace-grid", "criterion-vault",
                   "Jump to Next Incomplete", "Step 1 · Standard &amp; due date", "Step 2 · Institutional profile",
                   "Exhibit ${e.section_code}-${counters[e.section_code]}", "Citation Guardrail"):
        assert marker in js, marker


def test_palette_is_slate_blue_with_no_teal():
    css = open(os.path.join(STATIC, "wizard.css"), encoding="utf-8").read()
    for color in ("--acc-primary: #1E3A5F", "--acc-secondary: #334E68", "--acc-surface: #F8FAFC",
                  "--acc-card: #FFFFFF", "--acc-border: #CBD5E1"):
        assert color in css, color
    sources = [css, open(os.path.join(STATIC, "wizard.js"), encoding="utf-8").read(),
               open(os.path.join(TEMPLATES, "wizard.html"), encoding="utf-8").read()]
    used = {h.lower() for src in sources for h in re.findall(r"#[0-9a-fA-F]{6}\b", src)}
    assert not (used & TEAL_HEX), used & TEAL_HEX
    assert not re.search(r"\bteal\b|\bcyan\b|turquoise|aquamarine", " ".join(sources[1:]), re.I)
