"""Dual-layer citation scanner: recall on rescinded 91 FR 79690 citations, zero flags on surviving 34 CFR /
ACCSC citations, PII masking, the semantic surviving-authority layer, exhibits, the API schemas, audit logs
and tenant isolation of those logs. SQLite, no network (PostgreSQL RLS: test_citation_scanner_pg.py)."""
import io
import json
import logging
import os
from datetime import date

import pytest

from app import create_app, db
from app.models import (Application, CitationScanLog, Criterion, EvidenceDocument, Portfolio, RescindedGuidanceEntry,
                        RescindedGuidanceRegistry, Response, StandardPack, Users)
from app.services import pii, registry
from app.services.cfr_ingestor import EcfrClient, ingest
from app.services.citation_scanner import SurvivingAuthorityRetriever, scan
from app.services.embeddings import EmbeddingError
from tests._fakes import FailingEmbedder, HashingEmbedder

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ecfr")
PW = "tenant password long"

# ---------- synthetic career-college SER corpus ----------

RESCINDED_CORPUS = [
    ("Consistent with Dear Colleague Letter GEN-22-05, the Registrar distributes voter registration forms to "
     "every enrolled student each fall term.", {"GEN-22-05"}),
    ("Voter registration forms are emailed at orientation as described in DCL 22-05.", {"GEN-22-05"}),
    ("Our adult education bridge program budgets participant child care under OCTAE Program Memo 24-3.",
     {"OCTAE-PM-24-3"}),
    ("The correctional education partnership with the county follows Program Memorandum 24-6.", {"OCTAE-PM-24-6"}),
    ("Admissions review weighs applicant background as permitted by the 2008 Dear Colleague Letter: Guidance on the "
     "use of Race in Postsecondary Student Admissions.", {"OCR-00046"}),
    ("We cite OCR-00046 in the admissions handbook.", {"OCR-00046"}),
    ("The Title IX Coordinator's procedures were drafted from the Title IX Regulations: Resource for Drafting "
     "Nondiscrimination Policies, Notices of Nondiscrimination, and Grievance Procedures.", {"FR-2026-24677-033"}),
    ("Pregnancy accommodations follow Title IX Regulations: Nondiscrimination Based on Pregnancy or Related "
     "Conditions & Parental, Family, or Marital Status.", {"FR-2026-24677-036"}),
    ("Our policy also tracks the Title IX Regulations: Pointers for Implementation and the Title IX Regulations: "
     "Impact on Title IX Coordinator Duties.", {"FR-2026-24677-034", "FR-2026-24677-037"}),
    ("Student-success analytics were reviewed against the Department's guide Avoiding the Discriminatory Use of "
     "Artificial Intelligence.", {"FR-2026-24677-039"}),
    ("The OCR AI discrimination guide informs our chatbot advising pilot.", {"FR-2026-24677-039"}),
    ("During the pandemic we relied on the Invitation to Waive Certain Fiscal Requirements due to COVID-19 for the "
     "2020-2021 School Year.", {"FR-2026-24677-040"}),
    ("Clinical externship attendance rules still reference the Guidance on Flexibility and Waivers for SEAs, LEAs, "
     "Postsecondary Institutions, and Other Grantee and Program Participants in Responding to Pandemic Influenza "
     "(H1N1 Virus).", {"FR-2026-24677-055"}),
    ("Program memo 24-3 and OCTAE Program Memo 24-6 are both cited in the Section VII exhibit index.",
     {"OCTAE-PM-24-3", "OCTAE-PM-24-6"}),
    ("Title VI compliance follows the final policy guidance at 59 FR 8756.", {"FR-2026-24677-013"}),
    ("The pregnant student handbook adapts Supporting the Academic Success of Pregnant and Parenting Students "
     "Under Title IX of the Education Amendments of 1972.", {"OCR-00069"}),
]

VALID_CORPUS = [
    "Under 34 CFR § 602.22, ACCSC must approve a substantive change, such as a new branch campus, before it is "
    "included in the institution's grant of accreditation.",
    "34 C.F.R. 602.20 limits the time an accreditor may allow to come into compliance.",
    "The consumer information page meets 34 CFR 668.43 and 34 CFR § 668.41.",
    "Our program participation agreement (34 CFR 668.14) includes the HEA voter registration requirement, "
    "20 U.S.C. 1094(a)(23).",
    "ACCSC Standards of Accreditation, Section VII (B)(1)(b), sets the graduation benchmark we report against.",
    "We follow Dear Colleague Letter GEN-25-05, which replaced the earlier voter registration letter.",
    "Title IX of the Education Amendments of 1972, 20 U.S.C. 1681, and 34 CFR part 106 govern our grievance process.",
    "Pregnancy accommodations follow 34 CFR 106.40.",
    "Title VI of the Civil Rights Act of 1964, 42 U.S.C. 2000d, and 34 CFR part 100 apply to all programs.",
    "The Part 602 final rule at 91 FR 68626 takes effect on July 1, 2027.",
    "OCTAE Program Memo 25-4 is the current adult education guidance we follow.",
    "Our COVID-19 campus safety plan and pandemic attendance policy were updated in 2025.",
    "We distribute voter registration forms each term and keep a log for the Title IV compliance file.",
    "Students may contact the registrar at registrar@careercollege.edu or 555-201-4477 with questions.",
    "Faculty credential files follow ACCSC Standards Section III (A)(1) and our institutional policy 22-05-A.",
    "Our AI tutoring pilot is reviewed by the academic committee for fairness and accuracy.",
    "The advisory board call ended at 5 PM 24/3/2026 and resumed at 9 AM.",
    "Student file 22-05 and catalog page 24-6 were updated.",
]


# ---------- fixtures ----------

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    for var in ("SECRET_KEY", "GCS_BUCKET_NAME", "K_SERVICE", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION"):
        monkeypatch.delenv(var, raising=False)
    a = create_app()
    a.config["TESTING"] = True
    a.config["CITATION_RETRIEVER"] = None
    return a


@pytest.fixture
def indexed(app):
    emb = HashingEmbedder()
    with app.app_context():
        ingest(["600", "602", "668", "106", "100"], EcfrClient(fixtures_dir=FIXTURES), embedder=emb)
    app.config["CITATION_RETRIEVER"] = SurvivingAuthorityRetriever(emb)
    return app


@pytest.fixture
def tenants(app, tmp_path):
    """Tenant A owns an application with one narrative and three exhibits; tenant B owns nothing of A's."""
    from docx import Document
    from reportlab.pdfgen import canvas
    with app.app_context():
        a, b = Users(email="a@school.edu"), Users(email="b@school.edu")
        a.set_password(PW)
        b.set_password(PW)
        db.session.add_all([a, b, StandardPack(id="pk", accrediting_body="ACCSC", application_type="initial",
                                               version_effective_date=date(2026, 1, 1))])
        db.session.flush()
        portfolio = Portfolio(owner_user_id=a.id, name="A")
        db.session.add(portfolio)
        db.session.flush()
        application = Application(portfolio_id=portfolio.id, standard_pack_id="pk")
        db.session.add(application)
        db.session.flush()
        db.session.add(Criterion(id="VII.B.1", standard_pack_id="pk", section_code="VII", section_name="S",
                                 subsection_code="B", item_number="1", question_text="Describe.",
                                 answer_type="narrative"))
        db.session.flush()
        response = Response(application_id=application.id, criterion_id="VII.B.1",
                            narrative_text="Voter forms follow GEN-22-05.")
        db.session.add(response)
        db.session.flush()

        docx_path = tmp_path / "policy.docx"
        d = Document()
        d.add_paragraph("Admissions policy: we rely on OCR-00046 and on 34 CFR 668.43.")
        d.save(docx_path)
        pdf_path = tmp_path / "handbook.pdf"
        c = canvas.Canvas(str(pdf_path))
        c.drawString(72, 720, "Handbook: voter registration per Dear Colleague Letter GEN-22-05.")
        c.save()
        png_path = tmp_path / "scan.png"
        png_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        ids = {}
        for name, path in (("docx", docx_path), ("pdf", pdf_path), ("png", png_path)):
            ev = EvidenceDocument(response_id=response.id, filename=path.name, gcs_path=str(path),
                                  file_size_bytes=path.stat().st_size)
            db.session.add(ev)
            db.session.flush()
            ids[name] = ev.id
        db.session.commit()
        return {"a": a.id, "b": b.id, "app": application.id, "exhibits": ids}


def login(app, email):
    c = app.test_client()
    assert c.post("/api/auth/login", json={"email": email, "password": PW}).status_code == 200
    return c


# ---------- registry ----------

def test_registry_is_seeded_with_all_118_documents(app):
    with app.app_context():
        reg = RescindedGuidanceRegistry.query.one()
        assert (reg.notice_document_number, reg.citation, reg.stated_count) == ("2026-24677", "91 FR 79690", 118)
        assert reg.publication_date == date(2026, 12, 4) and reg.status_label == "RESCINDED / NON-BINDING"
        assert RescindedGuidanceEntry.query.count() == 118
        assert RescindedGuidanceEntry.query.filter_by(notice_table=1).count() == 10
        assert RescindedGuidanceEntry.query.filter_by(notice_table=2).count() == 108
        notice, entries = registry.active_registry()
        seed = registry.load_seed()
        assert [e["id"] for e in entries] == [e["id"] for e in seed["entries"]]
        assert all(e["reason"] for e in entries)
        assert not registry.seed_if_empty()            # idempotent


def test_registry_seed_hash_is_pinned_in_the_migration_too():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "migrations", "versions",
                        "0005_cfr_scanner.py")
    spec = importlib.util.spec_from_file_location("m0005", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.SEED_SHA256 == registry.SEED_SHA256
    assert len(mod.load_seed()["entries"]) == 118


def test_incomplete_registry_is_refused(app):
    with app.app_context():
        RescindedGuidanceEntry.query.filter_by(guidance_id="GEN-22-05").delete()
        db.session.commit()
        with pytest.raises(registry.RegistryError, match="117 entries"):
            registry.active_registry()


# ---------- layer A: recall and false positives ----------

def test_recall_is_100_percent_on_the_rescinded_corpus(app):
    missed = []
    with app.app_context():
        for text, expected in RESCINDED_CORPUS:
            out = scan(text)
            got = set(out.flagged_ids)
            if not expected <= got:
                missed.append((text, expected - got))
            for f in out.findings:
                assert text[f["start"]:f["end"]] == f["matched_text"]
                assert f["status"] == "RESCINDED / NON-BINDING" and "91 FR 79690" in f["notice"]
                assert f["rescission_rationale"] and f["notice_named_authority"]
    expected_total = sum(len(e) for _, e in RESCINDED_CORPUS)
    recall = 1 - sum(len(m[1]) for m in missed) / expected_total
    assert missed == [] and recall == 1.0


def test_zero_false_positives_on_valid_citations(app):
    with app.app_context():
        flagged = [(t, scan(t).flagged_ids) for t in VALID_CORPUS]
    assert [f for f in flagged if f[1]] == []


def test_findings_carry_rescission_metadata(app):
    with app.app_context():
        f = scan("Consistent with GEN-22-05 we distribute forms.").findings[0]
    assert f["guidance_id"] == "GEN-22-05" and f["match_type"] == "identifier"
    assert f["superseded_by"] == ["GEN-25-05"]
    assert f["notice_named_authority"][0].startswith("Dear Colleague Letter GEN-25-05")
    assert f["notice_url"].startswith("https://www.federalregister.gov/documents/2026/12/04/2026-24677")


# ---------- PII ----------

def test_pii_is_masked_same_length_and_citations_survive():
    text = ("Jane's SSN 123-45-6789, DOB: 04/12/1999, phone (555) 201-4477, email jane.doe@example.edu, card "
            "4111 1111 1111 1111. Cites GEN-22-05, OCR-00046, 91 FR 79690, 34 CFR 668.43, 20 U.S.C. 1094(a)(23).")
    s = pii.sanitize(text)
    assert len(s.text) == len(text)
    assert s.counts == {"email": 1, "ssn": 1, "phone": 1, "dob": 1, "card": 1}
    for secret in ("123-45-6789", "04/12/1999", "201-4477", "jane.doe@example.edu", "4111 1111 1111 1111"):
        assert secret not in s.text
    for keep in ("GEN-22-05", "OCR-00046", "91 FR 79690", "34 CFR 668.43", "20 U.S.C. 1094(a)(23)"):
        assert keep in s.text


def test_scan_spans_point_into_the_original_text_after_masking(app):
    text = "Call 555-201-4477 or mail x@y.edu about GEN-22-05."
    with app.app_context():
        out = scan(text)
    f = out.findings[0]
    assert text[f["start"]:f["end"]] == "GEN-22-05" and out.pii_masked == {"phone": 1, "email": 1}


# ---------- layer B: semantic surviving authority ----------

def test_semantic_layer_recommends_surviving_34_cfr_provisions(indexed):
    with indexed.app_context():
        out = scan("Consistent with Dear Colleague Letter GEN-22-05, the Registrar distributes voter registration "
                   "forms to students.", retriever=indexed.config["CITATION_RETRIEVER"], top_k=3)
        assert out.semantic.status == "ok" and out.semantic.ecfr_snapshot_date == "2026-12-08"
        hits = out.semantic.hits["GEN-22-05"]
        assert len(hits) == 3 and all(h["part"] in ("600", "602", "668") for h in hits)
        assert "34 CFR § 668.14" in [h["citation"] for h in hits]
        assert hits == sorted(hits, key=lambda h: -h["score"])
        t9 = scan("Accommodations follow the Supporting the Academic Success of Pregnant and Parenting Students "
                  "Under Title IX of the Education Amendments of 1972 pamphlet.",
                  retriever=indexed.config["CITATION_RETRIEVER"]).semantic.hits["OCR-00069"]
        assert all(h["part"] in ("100", "106") for h in t9)
        assert "34 CFR § 106.40" in [h["citation"] for h in t9]


def test_semantic_layer_states_why_it_did_not_run(app, indexed):
    with indexed.app_context():
        assert scan("Nothing rescinded here; see 34 CFR 602.22.",
                    retriever=indexed.config["CITATION_RETRIEVER"]).semantic.status == "not_needed"
        assert scan("Per GEN-22-05.").semantic.status == "not_configured"
        failing = SurvivingAuthorityRetriever(FailingEmbedder(EmbeddingError("timeout", "timed out")))
        out = scan("Per GEN-22-05.", retriever=failing)
        assert out.semantic.status == "error" and "timeout" in out.semantic.reason
        assert out.flagged_ids == ["GEN-22-05"]          # layer A stands


def test_semantic_layer_reports_an_empty_index(app):
    with app.app_context():
        out = scan("Per GEN-22-05.", retriever=SurvivingAuthorityRetriever(HashingEmbedder()))
    assert out.semantic.status == "index_empty" and "ingest_cfr" in out.semantic.reason


def test_vectors_from_another_model_are_not_compared(indexed):
    with indexed.app_context():
        out = scan("Per GEN-22-05.", retriever=SurvivingAuthorityRetriever(HashingEmbedder(model="other-model")))
    assert out.semantic.status == "index_empty"


# ---------- API ----------

def test_api_scan_text_returns_schema_and_writes_audit(indexed, tenants, caplog):
    c = login(indexed, "a@school.edu")
    with caplog.at_level(logging.INFO, logger="accredo.audit"):
        r = c.post("/api/v1/compliance/scan-citations",
                   json={"text": "Voter registration forms follow GEN-22-05. Contact 555-201-4477.",
                         "application_id": tenants["app"], "criterion_id": "VII.B.1"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["flagged_count"] == 1 and body["flagged_guidance_ids"] == ["GEN-22-05"]
    assert body["findings"][0]["surviving_cfr"] and body["semantic"]["status"] == "ok"
    assert body["surviving_cfr_refs"] and body["pii_masked"] == {"phone": 1}
    assert body["notice"]["citation"] == "91 FR 79690"
    audit = [json.loads(rec.getMessage()) for rec in caplog.records if rec.name == "accredo.audit"]
    assert len(audit) == 1
    assert {k: audit[0][k] for k in ("event", "tenant_id", "criterion_id", "flagged_count")} == {
        "event": "citation_scan", "tenant_id": tenants["a"], "criterion_id": "VII.B.1", "flagged_count": 1}
    assert audit[0]["surviving_cfr_refs"] == body["surviving_cfr_refs"] and "timestamp" in audit[0]
    assert "555-201-4477" not in caplog.text and "Voter registration forms follow" not in caplog.text
    with indexed.app_context():
        row = CitationScanLog.query.one()
        assert (row.tenant_id, row.application_id, row.criterion_id, row.flagged_count) == (
            tenants["a"], tenants["app"], "VII.B.1", 1)
        assert row.pii_masked == 1 and row.semantic_status == "ok"


@pytest.mark.parametrize("payload,code", [
    ({}, "invalid_request"),
    ({"text": "x", "exhibit_id": 1}, "invalid_request"),
    ({"text": ""}, "invalid_request"),
    ({"text": "x", "criterion_id": "VII.B.1"}, "invalid_request"),
    ({"text": "x", "top_k": 50}, "invalid_request"),
    ({"text": "x", "unknown": 1}, "invalid_request"),
    ({"text": "x" * 200_001}, "invalid_request"),
])
def test_api_rejects_bad_requests(app, tenants, payload, code):
    r = login(app, "a@school.edu").post("/api/v1/compliance/scan-citations", json=payload)
    assert r.status_code == 400 and r.get_json()["code"] == code


def test_api_requires_login(app):
    assert app.test_client().post("/api/v1/compliance/scan-citations", json={"text": "GEN-22-05"}).status_code == 401
    assert app.test_client().get("/api/v1/compliance/scan-citations/logs").status_code == 401


def test_api_scans_docx_and_pdf_exhibits(app, tenants):
    c = login(app, "a@school.edu")
    r = c.post("/api/v1/compliance/scan-citations", json={"exhibit_id": tenants["exhibits"]["docx"]})
    assert r.status_code == 200
    body = r.get_json()
    assert body["source"] == "exhibit" and body["flagged_guidance_ids"] == ["OCR-00046"]
    assert body["application_id"] == tenants["app"] and body["criterion_id"] == "VII.B.1"
    r = c.post("/api/v1/compliance/scan-citations", json={"exhibit_id": tenants["exhibits"]["pdf"]})
    assert r.status_code == 200 and r.get_json()["flagged_guidance_ids"] == ["GEN-22-05"]
    r = c.post("/api/v1/compliance/scan-citations", json={"exhibit_id": tenants["exhibits"]["png"]})
    assert r.status_code == 422 and r.get_json()["code"] == "unsupported_type"


def test_tenant_b_cannot_scan_a_application_or_exhibit(app, tenants):
    c = login(app, "b@school.edu")
    r = c.post("/api/v1/compliance/scan-citations", json={"text": "GEN-22-05", "application_id": tenants["app"]})
    assert r.status_code == 403
    r = c.post("/api/v1/compliance/scan-citations", json={"exhibit_id": tenants["exhibits"]["docx"]})
    assert r.status_code == 403
    with app.app_context():
        assert CitationScanLog.query.count() == 0


def test_tenant_a_cannot_list_tenant_b_scan_logs(app, tenants):
    a, b = login(app, "a@school.edu"), login(app, "b@school.edu")
    assert a.post("/api/v1/compliance/scan-citations", json={"text": "GEN-22-05"}).status_code == 200
    assert a.post("/api/v1/compliance/scan-citations", json={"text": "OCR-00046"}).status_code == 200
    assert b.post("/api/v1/compliance/scan-citations", json={"text": "DCL 22-05 and OCTAE Memo 24-6"}).status_code == 200
    a_items = a.get("/api/v1/compliance/scan-citations/logs").get_json()["items"]
    b_items = b.get("/api/v1/compliance/scan-citations/logs").get_json()["items"]
    assert [i["flagged_guidance_ids"] for i in a_items] == [["OCR-00046"], ["GEN-22-05"]]
    assert [i["flagged_guidance_ids"] for i in b_items] == [["GEN-22-05", "OCTAE-PM-24-6"]]
    assert not {i["id"] for i in a_items} & {i["id"] for i in b_items}


def test_audit_write_failure_withholds_the_result(app, tenants, monkeypatch):
    from sqlalchemy.exc import OperationalError
    c = login(app, "a@school.edu")

    def boom(*a, **k):
        raise OperationalError("INSERT", {}, Exception("disk full"))
    monkeypatch.setattr(db.session, "commit", boom)
    r = c.post("/api/v1/compliance/scan-citations", json={"text": "GEN-22-05"})
    assert r.status_code == 500 and r.get_json()["code"] == "audit_write_failed"
    assert "findings" not in r.get_json()


def test_registry_missing_is_503(app, tenants):
    with app.app_context():
        RescindedGuidanceRegistry.query.update({"active": False})
        db.session.commit()
    r = login(app, "a@school.edu").post("/api/v1/compliance/scan-citations", json={"text": "GEN-22-05"})
    assert r.status_code == 503 and r.get_json()["code"] == "registry_unavailable"


# ---------- high-risk index, rescission date, loader ----------

def test_high_risk_index_covers_named_categories_and_ids_exist():
    from app.guidance import HIGH_RISK
    seed_ids = {e["id"] for e in registry.load_seed()["entries"]}
    assert set(HIGH_RISK) <= seed_ids
    assert set(HIGH_RISK.values()) == {
        "career_college_title_iv", "pandemic_waiver", "octae_program_memo", "title_ix_2024_enjoined",
        "race_conscious_aid_admissions", "english_learner", "ai_discrimination"}


@pytest.mark.parametrize("text,gid,risk,table", [
    ("Per GEN-22-05.", "GEN-22-05", "career_college_title_iv", 1),          # rescinded earlier by GEN-25-05
    ("Per the 2009 H1N1 guidance: Family Educational Rights and Privacy Act (FERPA) and H1N1.", "FR-2026-24677-053",
     "pandemic_waiver", 2),
    ("ESL staff use the English Learner Toolkit.", "FR-2026-24677-060", "english_learner", 2),
    ("ESL staff use the EL Toolkit.", "FR-2026-24677-060", "english_learner", 2),
    ("Our plan cites OCTAE Memo 24-3.", "OCTAE-PM-24-3", "octae_program_memo", 1),
    ("Avoiding the Discriminatory Use of Artificial Intelligence", "FR-2026-24677-039", "ai_discrimination", 2),
])
def test_findings_carry_rescission_date_and_risk(app, text, gid, risk, table):
    with app.app_context():
        f = next(x for x in scan(text).findings if x["guidance_id"] == gid)
    assert f["risk_category"] == risk and f["notice_table"] == table
    assert f["notice_citation"] == "91 FR 79690" and f["notice_publication_date"] == "2026-12-04"
    # Table 2 is rescinded by the notice on 2026-12-04; Table 1 was rescinded earlier and is only listed.
    assert f["rescission_date"] == ("2026-12-04" if table == 2 else None)


def _loader():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts",
                        "load_rescinded_registry.py")
    spec = importlib.util.spec_from_file_location("load_rescinded_registry", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_loader_verifies_offline_against_the_federal_register_fixture(app):
    mod = _loader()
    meta, raw = mod.fetch_notice("2026-24677", offline=True)
    assert mod.compare(registry.load_seed(), meta, raw) == []
    with app.app_context():
        assert mod.verify_db() == []


def test_loader_reports_differences(app):
    mod = _loader()
    meta, raw = mod.fetch_notice("2026-24677", offline=True)
    bad = dict(meta, citation="91 FR 79691", agencies=[{"name": "Labor Department"}])
    problems = mod.compare(registry.load_seed(), bad, raw + "x")
    assert any(p.startswith("citation") for p in problems) and any(p.startswith("agency") for p in problems)
    assert any("SHA-256" in p for p in problems)
    with app.app_context():
        RescindedGuidanceEntry.query.filter_by(guidance_id="OCR-00046").update({"title": "edited"})
        db.session.commit()
        assert mod.verify_db() == ["OCR-00046.title differs from the seed"]


class _Resp:
    def __init__(self, status, payload=None, text="", headers=None):
        self.status_code, self._payload, self.text, self.headers = status, payload, text, headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _Session:
    def __init__(self, responses):
        self.responses, self.urls = list(responses), []

    def get(self, url, **kw):
        self.urls.append(url)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_loader_retries_429_and_503_then_succeeds():
    import requests
    mod = _loader()
    waits = []
    s = _Session([_Resp(429, headers={"Retry-After": "7"}), _Resp(503), requests.ConnectionError("reset"),
                  _Resp(200, {"raw_text_url": "https://fr.example/raw.txt"}), _Resp(200, text="RAW")])
    meta, raw = mod.fetch_notice("2026-24677", session=s, rng=lambda: 0.5, sleep=waits.append)
    assert raw == "RAW" and waits == [7.0, 4.0, 8.0]        # Retry-After honored, then the 2/4/8 s schedule
    assert s.urls[-1] == "https://fr.example/raw.txt"


def test_loader_gives_up_after_three_retries_and_caps_retry_after():
    mod = _loader()
    waits = []
    with pytest.raises(mod.FederalRegisterError) as exc:
        mod.fetch_notice("2026-24677", session=_Session([_Resp(503)] * 4), rng=lambda: 0.5, sleep=waits.append)
    assert exc.value.code == "unavailable" and waits == [2.0, 4.0, 8.0]
    waits.clear()
    s = _Session([_Resp(429, headers={"Retry-After": "999"}), _Resp(200, {"raw_text_url": "u"}), _Resp(200, text="R")])
    mod.fetch_notice("2026-24677", session=s, rng=lambda: 0.5, sleep=waits.append)
    assert waits == [60.0]


def test_loader_definite_and_malformed_responses():
    mod = _loader()
    with pytest.raises(mod.FederalRegisterError) as exc:
        mod.fetch_notice("2026-24677", session=_Session([_Resp(404)]), sleep=lambda s: None)
    assert exc.value.code == "http_error"
    with pytest.raises(mod.FederalRegisterError) as exc:
        mod.fetch_notice("2026-24677", session=_Session([_Resp(200, {"no": "url"})]), sleep=lambda s: None)
    assert exc.value.code == "bad_response"
