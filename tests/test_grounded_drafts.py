"""Institution profile API (GET/PUT /grounding), the grounded Draft-Assist prompt, and the wizard's new
toolbar/modals. SQLite, local exhibit storage, Gemini and the 34 CFR retriever replaced by fakes."""
import io
import types
from datetime import date

import pytest

from app import create_app, db
from app.models import (Application, ApplicationMember, Criterion, Portfolio, Response, StandardPack, Users)
from app.services.citation_scanner import SemanticResult
from app.services.embeddings import EmbeddingError

PW = "password123"
SSN = "123-45-6789"

FULL_PROFILE = {
    "institution_name": "Lakeside Technical Institute",
    "founding_year": 2009,
    "mission_statement": "Hands-on career training for the Gulf Coast workforce.",
    "campus_locations": [{"city": "Mobile", "state": "AL"}, {"city": "Pensacola", "state": "FL"}],
    "state_licensing_agency": "Alabama Community College System - Private School Licensure",
    "accreditation_type": "Renewal",
    "programs": [{"name": "HVAC Technician", "credential": "Diploma", "clock_hours": 900, "credit_hours": None,
                  "delivery_mode": "Residential"},
                 {"name": "Medical Assistant", "credential": "AOS", "clock_hours": None, "credit_hours": 62.5,
                  "delivery_mode": "Blended"}],
    "key_leadership": {"alo": {"name": "Dana Whitfield", "email": "dana@lakeside.edu"},
                       "campus_director": {"name": "Marcus Lee", "email": None},
                       "academic_dean": {"name": None, "email": None},
                       "financial_aid": {"name": "Priya Shah", "email": None},
                       "career_services": {"name": None, "email": None}},
    "institutional_notes": "Two campuses share one catalog.",
}


class FakeRetriever:
    def __init__(self, error=None):
        self.error = error
        self.queries = []
        self.embedder = types.SimpleNamespace(model="text-embedding-005")

    def search(self, queries, top_k):
        self.queries.append((queries, top_k))
        if self.error:
            raise self.error
        hit = {"citation": "34 CFR § 668.43", "heading": "Institutional and programmatic information.",
               "part": "668", "subpart": "D", "score": 0.81, "effective_date": "2024-07-01",
               "ecfr_snapshot_date": "2026-12-08", "pending_amendments": [],
               "excerpt": "An institution must make available to any enrolled student or prospective student..."}
        return SemanticResult(status="ok", ecfr_snapshot_date="2026-12-08", embedding_model="text-embedding-005",
                              hits={"q": [hit]})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("EXHIBIT_UPLOAD_DIR", str(tmp_path / "exhibits"))
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE"):
        monkeypatch.delenv(var, raising=False)
    app = create_app()
    app.config["TESTING"] = True
    app.config["CITATION_RETRIEVER"] = FakeRetriever()
    with app.app_context():
        users = {}
        for name in ("owner", "member", "outsider"):
            u = Users(email=f"{name}@example.edu")
            u.set_password(PW)
            db.session.add(u)
            users[name] = u
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.flush()
        portfolio = Portfolio(owner_user_id=users["owner"].id, name="P", institution_name="Guided Name",
                              founding_year=2001, mission_statement="Guided mission.")
        db.session.add(portfolio)
        db.session.flush()
        application = Application(portfolio_id=portfolio.id, standard_pack_id="pk")
        db.session.add(application)
        db.session.flush()
        crits = [
            ("i1", "I", "A", "narrative", "Describe the institution's history and ownership.", 1),
            ("v1", "V", "B", "narrative", "Describe how admissions decisions are documented.", 10),
            ("v2", "V", "B", "narrative", "Describe the admissions interview process.", 11),
            ("v3", "V", "B", "exhibit", "Upload the admissions policy.", 12),
            ("v4", "V", "B", "narrative", "Cite the state law and regulation that governs enrollment agreements.", 13),
        ]
        for cid, sec, sub, kind, text, order in crits:
            db.session.add(Criterion(id=cid, standard_pack_id="pk", section_code=sec, section_name=f"Section {sec}",
                                     subsection_code=sub, subsection_name="Admissions" if sec == "V" else "History",
                                     item_number=cid, question_text=text, answer_type=kind, sort_order=order))
        db.session.flush()
        db.session.add(Response(application_id=application.id, criterion_id="i1",
                                narrative_text="Founded by two HVAC contractors; family-owned since. " + "x" * 600))
        db.session.add(Response(application_id=application.id, criterion_id="v2",
                                narrative_text="Every applicant meets an admissions representative in person."))
        db.session.add(ApplicationMember(application_id=application.id, user_id=users["member"].id))
        db.session.commit()
        app_id = application.id
    return app, app_id


def login(app, who):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": f"{who}@example.edu", "password": PW}).status_code == 200
    return c


def fake_gemini(monkeypatch, text="Draft text."):
    import app.wizard_routes as wr
    prompts = []

    class FakeModels:
        def generate_content(self, **kwargs):
            prompts.append(kwargs["contents"])
            candidate = types.SimpleNamespace(finish_reason=wr.genai_types.FinishReason.STOP)
            return types.SimpleNamespace(candidates=[candidate], text=text, prompt_feedback=None)

    monkeypatch.setattr(wr.genai, "Client", lambda **kwargs: types.SimpleNamespace(models=FakeModels()))
    return prompts


def docx_bytes(text):
    import docx
    d = docx.Document()
    for line in text.split("\n"):
        d.add_paragraph(line)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ---------- GET / PUT /grounding ----------

def test_get_grounding_reads_guided_setup_columns(env):
    app, app_id = env
    body = login(app, "owner").get(f"/api/applications/{app_id}/grounding").get_json()
    assert body["can_edit"] is True
    p = body["profile"]
    assert (p["institution_name"], p["founding_year"], p["mission_statement"]) == ("Guided Name", 2001, "Guided mission.")
    assert p["programs"] == [] and p["campus_locations"] == [] and p["accreditation_type"] is None
    assert set(p["key_leadership"]) == {"alo", "campus_director", "academic_dean", "financial_aid", "career_services"}


def test_owner_put_saves_profile_and_syncs_portfolio_columns(env):
    app, app_id = env
    c = login(app, "owner")
    resp = c.put(f"/api/applications/{app_id}/grounding", json={"profile": FULL_PROFILE})
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["profile"] == FULL_PROFILE
    assert c.get(f"/api/applications/{app_id}/grounding").get_json()["profile"] == FULL_PROFILE
    with app.app_context():
        p = db.session.get(Application, app_id).portfolio
        assert (p.institution_name, p.founding_year, p.mission_statement) == (
            "Lakeside Technical Institute", 2009, "Hands-on career training for the Gulf Coast workforce.")
        assert p.grounding_profile["programs"][0]["clock_hours"] == 900
    # The cover-page fields in the application list follow the profile too.
    apps = c.get("/api/applications").get_json()
    assert apps[0]["institution_name"] == "Lakeside Technical Institute"


def test_put_blank_strings_clear_fields(env):
    app, app_id = env
    c = login(app, "owner")
    resp = c.put(f"/api/applications/{app_id}/grounding",
                 json={"profile": {"institution_name": "  ", "mission_statement": "", "founding_year": None}})
    assert resp.status_code == 200, resp.get_json()
    with app.app_context():
        p = db.session.get(Application, app_id).portfolio
        assert (p.institution_name, p.founding_year, p.mission_statement) == (None, None, None)


@pytest.mark.parametrize("profile,loc", [
    ({"accreditation_type": "Provisional"}, "accreditation_type"),
    ({"founding_year": 1700}, "founding_year"),
    ({"programs": [{"name": "X", "clock_hours": -5}]}, "programs"),
    ({"programs": [{"name": "X", "delivery_mode": "Online"}]}, "programs"),
    ({"campus_locations": [{"city": "Mobile"}]}, "campus_locations"),
    ({"unknown_field": 1}, "unknown_field"),
    ({"institutional_notes": "x" * 4001}, "institutional_notes"),
])
def test_put_rejects_invalid_profiles_and_saves_nothing(env, profile, loc):
    app, app_id = env
    c = login(app, "owner")
    resp = c.put(f"/api/applications/{app_id}/grounding", json={"profile": profile})
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "invalid_profile" and any(d["loc"][0] == loc for d in body["details"])
    assert c.get(f"/api/applications/{app_id}/grounding").get_json()["profile"]["institution_name"] == "Guided Name"


def test_member_reads_but_cannot_edit_and_outsider_gets_nothing(env):
    app, app_id = env
    m = login(app, "member")
    body = m.get(f"/api/applications/{app_id}/grounding").get_json()
    assert body["can_edit"] is False and body["profile"]["institution_name"] == "Guided Name"
    resp = m.put(f"/api/applications/{app_id}/grounding", json={"profile": FULL_PROFILE})
    assert resp.status_code == 403 and resp.get_json()["code"] == "owner_only"
    o = login(app, "outsider")
    assert o.get(f"/api/applications/{app_id}/grounding").status_code == 403
    assert o.put(f"/api/applications/{app_id}/grounding", json={"profile": FULL_PROFILE}).status_code == 403
    assert app.test_client().get(f"/api/applications/{app_id}/grounding").status_code == 401


def test_put_rejects_non_object_body(env):
    app, app_id = env
    resp = login(app, "owner").put(f"/api/applications/{app_id}/grounding", data="[]",
                                   content_type="application/json")
    assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_json"


# ---------- grounded Draft-Assist ----------

def test_draft_prompt_carries_profile_exhibits_answers_cfr_and_prohibitions(env, monkeypatch):
    app, app_id = env
    prompts = fake_gemini(monkeypatch)
    c = login(app, "owner")
    assert c.put(f"/api/applications/{app_id}/grounding", json={"profile": FULL_PROFILE}).status_code == 200
    up = c.post(f"/api/applications/{app_id}/responses/v3/exhibit",
                data={"file": (io.BytesIO(docx_bytes(f"Admissions Policy 2026\nApplicant SSN {SSN} is never stored.")),
                               "admissions_policy.docx")}, content_type="multipart/form-data")
    assert up.status_code == 201, up.get_json()
    c.post(f"/api/applications/{app_id}/responses/v3/exhibit",
           data={"file": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 64), "org_chart.png")},
           content_type="multipart/form-data")

    resp = c.post(f"/api/applications/{app_id}/responses/v1/draft")
    assert resp.status_code == 200, resp.get_json()
    prompt = prompts[-1]
    # 1. profile facts
    for fact in ("Institution name: Lakeside Technical Institute", "Founded: 2009", "ACCSC application type: Renewal",
                 "Campus locations: Mobile, AL; Pensacola, FL", "State licensing agency: Alabama Community College System",
                 "Program: HVAC Technician, Diploma, 900 clock hours, Residential delivery",
                 "Program: Medical Assistant, AOS, 62.5 credit hours, Blended delivery",
                 "Accreditation Liaison Officer (ALO): Dana Whitfield", "Financial Aid Director: Priya Shah",
                 "Mission statement: Hands-on career training", "Additional institutional notes: Two campuses"):
        assert fact in prompt, fact
    assert "dana@lakeside.edu" not in prompt          # emails are kept out of the model prompt
    # 2. exhibits: filename + masked excerpt for DOCX, metadata only for an image
    assert "admissions_policy.docx" in prompt and "Admissions Policy 2026" in prompt
    assert SSN not in prompt
    assert "org_chart.png" in prompt
    # 3. related answers: same subsection and Section I, cut to 400 characters
    assert "Every applicant meets an admissions representative in person." in prompt
    assert "Founded by two HVAC contractors" in prompt
    assert "x" * 400 not in prompt and "x" * 300 in prompt
    # 4. binding 34 CFR and the 91 FR 79690 prohibitions
    assert "34 CFR § 668.43 Institutional and programmatic information." in prompt
    assert "eCFR as of 2026-12-08" in prompt
    assert "91 FR 79690" in prompt and "GEN-22-05" in prompt and "Dear Colleague Letters" in prompt
    ctx = resp.get_json()["context"]
    assert ctx["profile_facts"] >= 10
    assert ctx["exhibits"] == [{"filename": "org_chart.png", "text": "metadata_only"},
                               {"filename": "admissions_policy.docx", "text": "excerpt"}]
    assert ctx["related_answers"] == {"same_subsection": 1, "section_i": 1}
    assert ctx["cfr"] == {"status": "ok", "reason": None, "citations": ["34 CFR § 668.43"]}
    assert ctx["rescinded_guidance_notice"] == "91 FR 79690" and ctx["registry"] == "ok"
    assert "GEN-22-05" in ctx["prohibited_guidance_ids"]
    query = app.config["CITATION_RETRIEVER"].queries[-1][0][0][1]
    assert "admissions decisions" in query


def test_draft_without_profile_says_so(env, monkeypatch):
    app, app_id = env
    prompts = fake_gemini(monkeypatch)
    with app.app_context():
        p = db.session.get(Application, app_id).portfolio
        p.institution_name = p.founding_year = p.mission_statement = None
        db.session.commit()
    resp = login(app, "owner").post(f"/api/applications/{app_id}/responses/v1/draft")
    assert resp.status_code == 200
    assert "INSTITUTION PROFILE: none supplied yet" in prompts[-1]
    assert resp.get_json()["context"]["profile_facts"] == 0


def test_cfr_lookup_failure_is_reported_and_draft_still_returns(env, monkeypatch):
    app, app_id = env
    prompts = fake_gemini(monkeypatch)
    app.config["CITATION_RETRIEVER"] = FakeRetriever(error=EmbeddingError("upstream_error", "Vertex said 503"))
    resp = login(app, "owner").post(f"/api/applications/{app_id}/responses/v1/draft")
    assert resp.status_code == 200
    assert resp.get_json()["context"]["cfr"] == {"status": "error", "reason": "upstream_error: Vertex said 503",
                                                 "citations": []}
    assert "BINDING FEDERAL REGULATIONS" not in prompts[-1]
    assert "91 FR 79690" in prompts[-1]


def test_no_embedding_service_is_reported(env, monkeypatch):
    app, app_id = env
    fake_gemini(monkeypatch)
    app.config["CITATION_RETRIEVER"] = None
    resp = login(app, "owner").post(f"/api/applications/{app_id}/responses/v1/draft")
    assert resp.get_json()["context"]["cfr"]["status"] == "not_configured"


def test_unreadable_exhibit_is_named_not_hidden(env, monkeypatch):
    app, app_id = env
    prompts = fake_gemini(monkeypatch)
    c = login(app, "owner")
    c.post(f"/api/applications/{app_id}/responses/v3/exhibit",
           data={"file": (io.BytesIO(b"%PDF-1.4 not really a pdf"), "broken.pdf")}, content_type="multipart/form-data")
    resp = c.post(f"/api/applications/{app_id}/responses/v1/draft")
    assert resp.status_code == 200
    ex = resp.get_json()["context"]["exhibits"]
    assert ex[0]["filename"] == "broken.pdf" and ex[0]["text"].startswith("unavailable: ")
    assert "broken.pdf" in prompts[-1] and "text not available" in prompts[-1]


def test_guidance_mode_still_asks_for_research_list(env, monkeypatch):
    app, app_id = env
    prompts = fake_gemini(monkeypatch, text="- Find the state statute.")
    resp = login(app, "owner").post(f"/api/applications/{app_id}/responses/v4/draft")
    assert resp.status_code == 200
    assert resp.get_json()["draft_text"].startswith("GUIDANCE")
    assert "Do not attempt to draft an answer" in prompts[-1] and "34 CFR § 668.43" in prompts[-1]


def test_draft_returns_citation_warnings_for_rescinded_guidance(env, monkeypatch):
    app, app_id = env
    fake_gemini(monkeypatch, text="Per GEN-22-05, students may be paid for voter registration work.")
    body = login(app, "owner").post(f"/api/applications/{app_id}/responses/v1/draft").get_json()
    assert [w["guidance_id"] for w in body["citation_warnings"]] == ["GEN-22-05"]
    assert body["citation_warnings"][0]["rely_instead_on"]


def test_prompt_builder_is_pure_and_orders_blocks():
    from app.services import draft_context as dc
    crit = types.SimpleNamespace(section_code="II", subsection_code="A", item_number="3",
                                 question_text="Describe program advisory committees.")
    ctx = dc.DraftContext(facts=["Institution name: X"], notice={"citation": "91 FR 79690", "document_number": "2026-24677",
                                                                 "publication_date": "2026-12-04", "stated_count": 118},
                          prohibited=[{"id": "GEN-22-05", "title": "Voter registration", "office": "OUS",
                                       "identifiers": ["GEN-22-05"], "superseded_by": []}])
    prompt = dc.build_prompt(crit, [], ctx, "Be clear.", guidance_mode=False)
    assert prompt.index("INSTITUTION PROFILE") < prompt.index("RESCINDED GUIDANCE") < prompt.index("Tone guidance")
    assert "rescinded 118 guidance documents in 91 FR 79690 (FR Doc. 2026-24677, 2026-12-04)" in prompt
    assert "Criterion (II.A item 3)" in prompt


# ---------- wizard page: toolbar and modals ----------

def test_wizard_page_has_toolbar_and_modal_shell(env):
    app, _ = env
    html = login(app, "owner").get("/wizard").get_data(as_text=True)
    for marker in ('id="btn-institution-profile"', ">Institution Profile<", 'id="btn-scan-citations"', ">Scan Citations<",
                   'id="btn-scan-full-ser"', ">Scan Full SER<", 'id="btn-team-assignments"', ">Team &amp; Assignments<",
                   'id="modal-backdrop"', 'role="dialog"', 'id="modal-body"'):
        assert marker in html, marker


def test_wizard_js_wires_the_backend_routes(env):
    app, _ = env
    js = app.test_client().get("/static/wizard.js").get_data(as_text=True)
    for marker in ("/grounding`", "/api/v1/compliance/scan-citations", "/citation-check`", "/members`", "/share`",
                   "/members/${userId}`", "/assignments`", "/assignments/${assignmentId}`", "/assignment-mode`",
                   "renderDraftNotes(criterionId, result);", "await saveResponse(criterionId);"):
        assert marker in js, marker


def test_application_list_reports_owner_and_assignment_mode(env):
    app, app_id = env
    owner_view = login(app, "owner").get("/api/applications").get_json()[0]
    member_view = login(app, "member").get("/api/applications").get_json()[0]
    assert owner_view["is_owner"] is True and member_view["is_owner"] is False
    assert owner_view["enforce_assignments"] is False


def test_exhibits_from_other_subsections_stay_out(env, monkeypatch):
    app, app_id = env
    prompts = fake_gemini(monkeypatch)
    with app.app_context():
        db.session.add(Criterion(id="i9", standard_pack_id="pk", section_code="I", section_name="Section I",
                                 subsection_code="A", item_number="i9", question_text="Upload the org chart.",
                                 answer_type="exhibit", sort_order=2))
        db.session.commit()
    c = login(app, "owner")
    assert c.post(f"/api/applications/{app_id}/responses/i9/exhibit",
                  data={"file": (io.BytesIO(docx_bytes("Org chart")), "section_one_org.docx")},
                  content_type="multipart/form-data").status_code == 201
    body = c.post(f"/api/applications/{app_id}/responses/v1/draft").get_json()
    assert body["context"]["exhibits"] == []
    assert "section_one_org.docx" not in prompts[-1]
