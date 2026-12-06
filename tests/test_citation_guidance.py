"""Rescinded-guidance registry (91 FR 79690) and dead-citation flagging: the checker, the API
endpoints, the per-application SER scan, and the AI-draft post-processor. SQLite; no network."""
import importlib.util
import json
import os
import types
from datetime import date

import pytest

from app import create_app, db
from app.guidance import ANCHORS, ENTRIES, NOTICE, STATUS_LABEL, check_citations, surviving_authority
from app.models import Application, ApplicationMember, Criterion, Portfolio, Response, StandardPack, Users

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PW = "password123"
SAMPLE_QUERY = ("Our SER says the new satellite campus was added under GEN-22-05 guidance, so does "
                "34 C.F.R. § 602.22 still require ACCSC's prior approval?")


def _builder():
    spec = importlib.util.spec_from_file_location("build_rescinded", os.path.join(REPO, "scripts", "build_rescinded_guidance.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def by_id(guidance_id):
    return next(e for e in ENTRIES if e["id"] == guidance_id)


def ids(text):
    return [f["guidance_id"] for f in check_citations(text)["rescinded"]]


# ---------- registry ----------

def test_registry_has_all_118_documents_from_the_notice():
    assert NOTICE["document_number"] == "2026-24677" and NOTICE["citation"] == "91 FR 79690"
    assert NOTICE["publication_date"] == "2026-12-04"
    assert len(ENTRIES) == 118 == NOTICE["stated_count"]
    assert sum(e["table"] == 1 for e in ENTRIES) == 10 and sum(e["table"] == 2 for e in ENTRIES) == 108
    assert len({e["id"] for e in ENTRIES}) == 118


def test_registry_json_is_a_fresh_build_of_the_federal_register_text():
    builder = _builder()
    with open(builder.SOURCE, encoding="utf-8") as f:
        fresh = builder.build(f.read())
    with open(builder.OUTPUT, encoding="utf-8") as f:
        assert json.load(f) == fresh


def test_builder_refuses_a_partial_parse():
    builder = _builder()
    with open(builder.SOURCE, encoding="utf-8") as f:
        text = f.read()
    truncated = text[: text.index("Table 2--")]
    with pytest.raises(builder.ParseError, match="parsed 10 rows; the notice lists 118"):
        builder.build(truncated)


@pytest.mark.parametrize("guidance_id,title_start,table", [
    ("GEN-22-05", "GEN-22-05 Requirements for Distribution of Voter Registration Forms", 1),
    ("OCTAE-PM-24-3", "Program Memo 24-3: Use of Adult Education and Family Literacy Act Funds", 1),
    ("OCTAE-PM-24-6", "Program Memo 24-6: Supporting Investments in Correctional Education", 1),
])
def test_named_documents_are_in_the_registry(guidance_id, title_start, table):
    entry = by_id(guidance_id)
    assert entry["title"].startswith(title_start) and entry["table"] == table


def test_superseding_and_earlier_rescissions_come_from_the_notice():
    assert by_id("GEN-22-05")["superseded_by"] == ["GEN-25-05"]
    assert by_id("GEN-22-10")["superseded_by"] == ["GEN-25-03"]
    assert by_id("OCTAE-PM-24-3")["previously_rescinded_by"] == "OCTAE Program Memorandum 25-4"
    assert by_id("OCTAE-PM-24-6")["previously_rescinded_by"] == "OCTAE Program Memorandum 25-4"


def test_2024_title_ix_and_legacy_title_vi_documents_are_listed():
    titles = [e["title"] for e in ENTRIES]
    assert sum(t.startswith("2024 Title IX Regulations:") for t in titles) == 5
    assert any(t.startswith("1979 Federal Register Notice: Nondiscrimination in Federally Assisted Programs; Title VI")
               for t in titles)
    assert any(t == "2023 Fact Sheet: Diversity and Inclusion Activities Under Title VI" for t in titles)


# ---------- checker ----------

@pytest.mark.parametrize("text,expected", [
    ("Per GEN-22-05, FWS may pay voter registration work.", ["GEN-22-05"]),
    ("per Gen 22-05 and DCL GEN‑22‑05", ["GEN-22-05", "GEN-22-05"]),
    ("OCTAE Program Memo 24-3 allows child care costs.", ["OCTAE-PM-24-3"]),
    ("See Program Memorandum 24-6 on Pell for incarcerated students.", ["OCTAE-PM-24-6"]),
    ("Admissions follow OCR-00046.", ["OCR-00046"]),
    ("as interpreted at 44 FR 58509", ["FR-2026-24677-011"]),
    ("Our policy follows the 2024 Title IX Regulations: Pointers for Implementation.", None),
])
def test_rescinded_references_are_flagged(text, expected):
    found = check_citations(text)["rescinded"]
    if expected is None:
        assert [f["title"] for f in found] == ["2024 Title IX Regulations: Pointers for Implementation"]
    else:
        assert [f["guidance_id"] for f in found] == expected
    assert all(f["status"] == STATUS_LABEL == "RESCINDED / NON-BINDING" for f in found)
    assert all("91 FR 79690" in f["notice"] and f["message"].startswith("Dead citation:") for f in found)


@pytest.mark.parametrize("text", [
    "GEN-25-05 explains the voter registration duty.",          # the replacement, still current
    "OCTAE Program Memorandum 25-4 rescinded several memos.",   # the rescinding memo itself
    "GEN-22-06 is unrelated.",
    "We follow good jobs principles.",                          # too generic to match a short title
    "The 2024 Title IX guidance was confusing.",                # vague: not guessed
    "Program Memo 24-35",
])
def test_current_or_vague_references_are_not_flagged(text):
    assert check_citations(text)["rescinded"] == []


def test_surviving_authority_points_back_to_cfr_and_accsc():
    gen = surviving_authority(by_id("GEN-22-05"))
    assert gen[0].startswith("Dear Colleague Letter GEN-25-05")
    assert any("20 U.S.C. 1094(a)(23)" in a for a in gen)
    assert gen[-1] == "the governing statute and regulations (Title 34 CFR) and the current ACCSC Standards of Accreditation"
    accred = surviving_authority(by_id("GEN-22-10"))
    assert any(a.startswith("34 CFR 600.11") for a in accred)
    title_ix = next(e for e in ENTRIES if e["title"] == "2024 Title IX Regulations: Pointers for Implementation")
    assert "34 CFR part 106" in surviving_authority(title_ix)


def test_esea_title_vi_is_not_mistaken_for_civil_rights_title_vi():
    """'2020 OIE Title VI Flexibilities' is ESEA Title VI (Indian Education), not the Civil Rights Act."""
    oie = next(e for e in ENTRIES if e["title"] == "2020 OIE Title VI Flexibilities")
    assert oie["office"] == "OESE"
    assert not any("2000d" in a or "part 100" in a for a in surviving_authority(oie))


def test_cfr_anchors_report_text_in_force_and_the_2027_amendment():
    result = check_citations("Prior approval: 34 C.F.R. § 602.22(a); deferrals: 34 CFR 602.20.")
    assert [a["citation"] for a in result["anchors"]] == ["34 CFR 602.22", "34 CFR 602.20"]
    for a in result["anchors"]:
        assert a["status"] == "in force"
        assert "91 FR 68626" in a["pending_change"] and "2027-07-01" in a["pending_change"]
    assert check_citations("34 CFR 602.201 and 34 CFR 602.2")["anchors"] == []


def test_unverified_accsc_items_are_marked_and_assert_nothing():
    assert ANCHORS["ACCSC Standards of Accreditation"]["verified"].startswith("NOT VERIFIED")
    sdo = ANCHORS["ACCSC SDO decision letter (2026-10-21)"]
    assert sdo["verified"].startswith("NOT VERIFIED") and sdo["summary"] is None


def test_sample_query_flags_gen_22_05_and_anchors_602_22():
    result = check_citations(SAMPLE_QUERY)
    assert [f["guidance_id"] for f in result["rescinded"]] == ["GEN-22-05"]
    assert [a["citation"] for a in result["anchors"]] == ["34 CFR 602.22"]


# ---------- endpoints ----------

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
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
        db.session.add(StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                    version_effective_date=date(2026, 1, 1)))
        db.session.flush()
        portfolio = Portfolio(owner_user_id=users["owner"].id, name="P")
        db.session.add(portfolio)
        db.session.flush()
        application = Application(portfolio_id=portfolio.id, standard_pack_id="pk")
        db.session.add(application)
        db.session.flush()
        for cid, text in (("n1", "Voter forms are distributed as GEN-22-05 describes."),
                          ("n2", "Locations are approved under 34 CFR 602.22 before enrollment."),
                          ("n3", "Nothing to flag here.")):
            db.session.add(Criterion(id=cid, standard_pack_id="pk", section_code="I", section_name="S",
                                     subsection_code="A", item_number=cid, question_text="Describe.",
                                     answer_type="narrative"))
            db.session.flush()
            db.session.add(Response(application_id=application.id, criterion_id=cid, narrative_text=text))
        db.session.add(ApplicationMember(application_id=application.id, user_id=users["member"].id))
        db.session.commit()
        app_id = application.id
    return app, app_id


def login(app, who):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": f"{who}@example.edu", "password": PW}).status_code == 200
    return c


def test_check_endpoint_runs_the_sample_query_end_to_end(env):
    app, _ = env
    resp = login(app, "owner").post("/api/v1/compliance/citations/check", json={"text": SAMPLE_QUERY})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["notice"] == {"citation": "91 FR 79690", "document_number": "2026-24677",
                              "publication_date": "2026-12-04", "url": NOTICE["url"], "documents_rescinded": 118}
    [dead] = body["rescinded"]
    assert dead["guidance_id"] == "GEN-22-05" and dead["status"] == "RESCINDED / NON-BINDING"
    assert dead["superseded_by"] == ["GEN-25-05"]
    assert body["anchors"][0]["citation"] == "34 CFR 602.22"
    assert body["accsc_anchor"]["verified"].startswith("NOT VERIFIED")


def test_check_endpoint_requires_sign_in(env):
    app, _ = env
    resp = app.test_client().post("/api/v1/compliance/citations/check", json={"text": SAMPLE_QUERY})
    assert resp.status_code == 401


@pytest.mark.parametrize("body", [None, {}, {"text": ""}, {"text": 5}, {"text": "x" * 200_001}])
def test_check_endpoint_rejects_bad_input(env, body):
    app, _ = env
    c = login(app, "owner")
    resp = c.post("/api/v1/compliance/citations/check", json=body) if body is not None else \
        c.post("/api/v1/compliance/citations/check", data="nope", content_type="text/plain")
    assert resp.status_code == 400


@pytest.mark.parametrize("who", ["owner", "member"])
def test_application_scan_flags_ser_narratives(env, who):
    app, app_id = env
    resp = login(app, who).get(f"/api/applications/{app_id}/citation-check")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["narratives_checked"] == 3 and body["dead_citations"] == 1
    assert [(i["criterion_id"], [f["guidance_id"] for f in i["rescinded"]], [a["citation"] for a in i["anchors"]])
            for i in body["items"]] == [("n1", ["GEN-22-05"], []), ("n2", [], ["34 CFR 602.22"])]


def test_application_scan_is_closed_to_other_tenants(env):
    app, app_id = env
    assert login(app, "outsider").get(f"/api/applications/{app_id}/citation-check").status_code == 403
    assert app.test_client().get(f"/api/applications/{app_id}/citation-check").status_code == 401


def test_ai_draft_is_post_processed_for_dead_citations(env, monkeypatch):
    import app.wizard_routes as wr
    app, app_id = env
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    draft = "Students may be paid from FWS for voter registration work under GEN-22-05."

    class FakeModels:
        def generate_content(self, **kwargs):
            candidate = types.SimpleNamespace(finish_reason=wr.genai_types.FinishReason.STOP)
            return types.SimpleNamespace(candidates=[candidate], text=draft, prompt_feedback=None)

    monkeypatch.setattr(wr.genai, "Client", lambda **kwargs: types.SimpleNamespace(models=FakeModels()))
    resp = login(app, "owner").post(f"/api/applications/{app_id}/responses/n3/draft")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["draft_text"].endswith(draft)
    assert [w["guidance_id"] for w in body["citation_warnings"]] == ["GEN-22-05"]
